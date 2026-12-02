"""Durable store for browser human handoffs and active CDP sessions (R-42 / Etapa 3.13)."""
from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any, Callable, Collection, Mapping
from uuid import uuid4

from sqlalchemy import desc, insert, select, update
from sqlalchemy.engine import Engine

from agentos.persistence.postgres.schema import browser_cdp_sessions, browser_handoff_requests
from agentos.persistence.provider_secrets import ProviderSecretCipher

# Single state machine for ``browser_handoff_requests`` (R3-B01/R3-B02/R3-B03):
#   pending -> human/taken -> submitting -> released | secret_submitted | completed | cancelled | expired | interrupted
# Every transition goes through ``transition_request`` (or ``close_turn_handoffs``) with a conditional
# ``WHERE status IN (...)`` clause; terminal states NEVER transition back.
ACTIVE_HANDOFF_STATUSES: frozenset[str] = frozenset({"pending", "human", "taken"})
IN_FLIGHT_HANDOFF_STATUSES: frozenset[str] = frozenset({"pending", "human", "taken", "submitting"})
TERMINAL_HANDOFF_STATUSES: frozenset[str] = frozenset(
    {"released", "secret_submitted", "completed", "cancelled", "expired", "interrupted"}
)
ALLOWED_HANDOFF_TRANSITIONS: Mapping[str, frozenset[str]] = {
    "pending": frozenset(
        {"human", "taken", "submitting", "released", "secret_submitted", "completed", "cancelled", "expired", "interrupted"}
    ),
    "human": frozenset(
        {"human", "taken", "submitting", "released", "secret_submitted", "completed", "cancelled", "expired", "interrupted"}
    ),
    "taken": frozenset(
        {"human", "taken", "submitting", "released", "secret_submitted", "completed", "cancelled", "expired", "interrupted"}
    ),
    "submitting": frozenset({"secret_submitted", "completed", "cancelled", "expired", "interrupted"}),
    "released": frozenset(),
    "secret_submitted": frozenset(),
    "completed": frozenset(),
    "cancelled": frozenset(),
    "expired": frozenset(),
    "interrupted": frozenset(),
}
VALID_HANDOFF_KINDS: frozenset[str] = frozenset({"help", "secret"})
VALID_HANDOFF_SOURCES: frozenset[str] = frozenset({"model", "manual", "challenge"})


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _row_to_dict(row: Any) -> dict[str, Any]:
    if row is None:
        return {}
    mapping = dict(row._mapping)
    for key in ("created_at", "updated_at", "resolved_at"):
        val = mapping.get(key)
        if isinstance(val, datetime):
            mapping[key] = val.isoformat()
    return mapping


class PostgresBrowserHandoffStore:
    """Persistence for ``browser_handoff_requests`` and ``browser_cdp_sessions``."""

    def __init__(self, engine: Engine, *, cipher: ProviderSecretCipher | None = None) -> None:
        self._engine = engine
        self._cipher = cipher

    def _get_cipher(self) -> ProviderSecretCipher:
        if self._cipher is not None:
            return self._cipher
        return ProviderSecretCipher.from_environment(required=True)

    # -- Handoff requests ---------------------------------------------------

    def create_request(
        self,
        *,
        conversation_id: str,
        turn_id: str,
        user_id: str,
        kind: str,
        reason: str,
        source: str = "model",
        field_label: str | None = None,
        field_ref: str | None = None,
        snapshot_id: str | None = None,
        status: str = "pending",
        held_by: str | None = None,
    ) -> dict[str, Any]:
        clean_kind = str(kind or "help").strip().lower()
        if clean_kind not in VALID_HANDOFF_KINDS:
            raise ValueError(f"invalid handoff kind: {kind!r}")
        clean_source = str(source or "model").strip().lower()
        if clean_source not in VALID_HANDOFF_SOURCES:
            clean_source = "model"
        now = _utc_now()
        request_id = f"bhr_{uuid4().hex[:20]}"
        row_values = {
            "request_id": request_id,
            "conversation_id": str(conversation_id),
            "turn_id": str(turn_id or ""),
            "user_id": str(user_id),
            "kind": clean_kind,
            "status": str(status),
            "source": clean_source,
            "reason": str(reason or "").strip()[:2000],
            "field_label": (str(field_label).strip()[:255] if field_label else None),
            "field_ref": (str(field_ref).strip()[:128] if field_ref else None),
            "snapshot_id": (str(snapshot_id).strip()[:64] if snapshot_id else None),
            "secret_ending": None,
            "held_by": (str(held_by) if held_by else None),
            "created_at": now,
            "updated_at": now,
            "resolved_at": None,
        }
        with self._engine.begin() as conn:
            conn.execute(insert(browser_handoff_requests).values(**row_values))
        return self.get_request(request_id) or {**row_values, "created_at": now.isoformat(), "updated_at": now.isoformat()}

    def get_request(self, request_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        stmt = select(browser_handoff_requests).where(browser_handoff_requests.c.request_id == str(request_id))
        if user_id is not None:
            stmt = stmt.where(browser_handoff_requests.c.user_id == str(user_id))
        with self._engine.connect() as conn:
            row = conn.execute(stmt).first()
        return _row_to_dict(row) if row is not None else None

    def get_active_request(self, conversation_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        stmt = (
            select(browser_handoff_requests)
            .where(browser_handoff_requests.c.conversation_id == str(conversation_id))
            .where(browser_handoff_requests.c.status.in_(tuple(ACTIVE_HANDOFF_STATUSES)))
            .order_by(desc(browser_handoff_requests.c.created_at))
            .limit(1)
        )
        if user_id is not None:
            stmt = stmt.where(browser_handoff_requests.c.user_id == str(user_id))
        with self._engine.connect() as conn:
            row = conn.execute(stmt).first()
        return _row_to_dict(row) if row is not None else None

    def list_requests(self, conversation_id: str, *, user_id: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        stmt = (
            select(browser_handoff_requests)
            .where(browser_handoff_requests.c.conversation_id == str(conversation_id))
            .order_by(desc(browser_handoff_requests.c.created_at))
            .limit(max(1, min(int(limit), 100)))
        )
        if user_id is not None:
            stmt = stmt.where(browser_handoff_requests.c.user_id == str(user_id))
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).all()
        return [_row_to_dict(r) for r in rows]

    def transition_request(
        self,
        request_id: str,
        to_status: str,
        *,
        from_statuses: Collection[str] | None = None,
        user_id: str | None = None,
        conversation_id: str | None = None,
        kind: str | None = None,
        held_by: str | None = None,
        secret_ending: str | None = None,
    ) -> tuple[bool, dict[str, Any] | None]:
        """Single guarded state transition on ``browser_handoff_requests``.

        Enforces ``ALLOWED_HANDOFF_TRANSITIONS`` with a conditional ``WHERE status IN (...)``
        SQL update so terminal states can never transition back or be overwritten by races.
        """
        target_status = str(to_status or "").strip()
        if target_status not in ALLOWED_HANDOFF_TRANSITIONS:
            raise ValueError(f"invalid handoff target status: {to_status!r}")
        valid_from = {
            src
            for src, allowed in ALLOWED_HANDOFF_TRANSITIONS.items()
            if target_status in allowed
        }
        if from_statuses is not None:
            valid_from &= {str(s) for s in from_statuses}
        if not valid_from:
            return False, self.get_request(request_id, user_id=user_id)

        now = _utc_now()
        values: dict[str, Any] = {
            "status": target_status,
            "updated_at": now,
        }
        if target_status in TERMINAL_HANDOFF_STATUSES:
            values["resolved_at"] = now
        if held_by is not None:
            values["held_by"] = str(held_by)
        if secret_ending is not None:
            values["secret_ending"] = str(secret_ending).strip()[:32]

        stmt = (
            update(browser_handoff_requests)
            .where(browser_handoff_requests.c.request_id == str(request_id))
            .where(browser_handoff_requests.c.status.in_(tuple(sorted(valid_from))))
        )
        if user_id is not None:
            stmt = stmt.where(browser_handoff_requests.c.user_id == str(user_id))
        if conversation_id is not None:
            stmt = stmt.where(browser_handoff_requests.c.conversation_id == str(conversation_id))
        if kind is not None:
            stmt = stmt.where(browser_handoff_requests.c.kind == str(kind))

        with self._engine.begin() as conn:
            res = conn.execute(stmt.values(**values))
            transitioned = int(getattr(res, "rowcount", 0) or 0) == 1
        return transitioned, self.get_request(request_id, user_id=user_id)

    def close_turn_handoffs(
        self,
        *,
        turn_id: str,
        conversation_id: str | None = None,
        new_status: str = "interrupted",
    ) -> int:
        """Close any non-terminal handoff belonging to ``turn_id`` on turn cancel/failure/exit."""
        clean_turn = str(turn_id or "").strip()
        if not clean_turn:
            return 0
        target_status = str(new_status or "interrupted").strip()
        if target_status not in {"cancelled", "interrupted", "expired"}:
            raise ValueError(f"invalid turn-close handoff status: {new_status!r}")
        now = _utc_now()
        stmt = (
            update(browser_handoff_requests)
            .where(browser_handoff_requests.c.turn_id == clean_turn)
            .where(browser_handoff_requests.c.status.in_(tuple(sorted(IN_FLIGHT_HANDOFF_STATUSES))))
        )
        if conversation_id:
            stmt = stmt.where(browser_handoff_requests.c.conversation_id == str(conversation_id))
        with self._engine.begin() as conn:
            res = conn.execute(
                stmt.values(status=target_status, updated_at=now, resolved_at=now)
            )
            return int(getattr(res, "rowcount", 0) or 0)

    def cancel_request_by_id(
        self,
        request_id: str,
        *,
        new_status: str = "cancelled",
    ) -> dict[str, Any] | None:
        """Atomically mark a non-terminal handoff as ``cancelled`` or ``interrupted``."""
        target_status = "interrupted" if str(new_status) == "interrupted" else "cancelled"
        _, row = self.transition_request(
            request_id,
            target_status,
            from_statuses=IN_FLIGHT_HANDOFF_STATUSES,
        )
        return row

    def expire_request(self, request_id: str) -> dict[str, Any] | None:
        """Atomically mark a non-terminal handoff as ``expired``."""
        _, row = self.transition_request(
            request_id,
            "expired",
            from_statuses=IN_FLIGHT_HANDOFF_STATUSES,
        )
        return row

    def take_control(
        self,
        conversation_id: str,
        user_id: str,
        *,
        request_id: str | None = None,
        reason: str = "Controle manual assumido pelo usuário.",
    ) -> dict[str, Any]:
        target = (
            self.get_request(request_id, user_id=user_id)
            if request_id
            else self.get_active_request(conversation_id, user_id=user_id)
        )
        if target is None or target.get("conversation_id") != str(conversation_id):
            return self.create_request(
                conversation_id=conversation_id,
                turn_id="",
                user_id=user_id,
                kind="help",
                source="manual",
                reason=reason,
                status="human",
                held_by=user_id,
            )
        # Terminal requests NEVER transition back to active/human.
        if str(target.get("status") or "") in TERMINAL_HANDOFF_STATUSES:
            return target
        _, updated = self.transition_request(
            str(target["request_id"]),
            "human",
            from_statuses=ACTIVE_HANDOFF_STATUSES,
            user_id=user_id,
            conversation_id=conversation_id,
            held_by=user_id,
        )
        return updated or target

    def release_control(
        self,
        conversation_id: str,
        user_id: str,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any] | None:
        return self._resolve(conversation_id, user_id, new_status="released", request_id=request_id)

    def cancel_request(
        self,
        conversation_id: str,
        user_id: str,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any] | None:
        return self._resolve(conversation_id, user_id, new_status="cancelled", request_id=request_id)

    def claim_pending_secret_request(
        self,
        conversation_id: str,
        user_id: str,
        *,
        request_id: str | None = None,
        field_ref: str | None = None,
        snapshot_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Atomically claim a pending kind='secret' handoff for single-use submission (B-08)."""
        clean_conv = str(conversation_id)
        clean_user = str(user_id)
        clean_req = str(request_id).strip() if request_id else None
        clean_field = str(field_ref).strip() if field_ref else None
        clean_snap = str(snapshot_id).strip() if snapshot_id else None

        with self._engine.connect() as conn:
            stmt = (
                select(browser_handoff_requests)
                .where(browser_handoff_requests.c.conversation_id == clean_conv)
                .where(browser_handoff_requests.c.user_id == clean_user)
                .where(browser_handoff_requests.c.kind == "secret")
                .where(browser_handoff_requests.c.status.in_(tuple(sorted(ACTIVE_HANDOFF_STATUSES))))
                .order_by(desc(browser_handoff_requests.c.created_at))
                .limit(1)
            )
            if clean_req:
                stmt = stmt.where(browser_handoff_requests.c.request_id == clean_req)
            row = conn.execute(stmt).first()
        if row is None:
            return None
        item = _row_to_dict(row)
        expected_field = str(item.get("field_ref") or "").strip()
        expected_snap = str(item.get("snapshot_id") or "").strip()
        if expected_field and clean_field and expected_field != clean_field:
            return None
        if expected_snap and clean_snap and expected_snap != clean_snap:
            return None
        target_id = str(item["request_id"])
        transitioned, claimed = self.transition_request(
            target_id,
            "submitting",
            from_statuses=ACTIVE_HANDOFF_STATUSES,
            user_id=clean_user,
            conversation_id=clean_conv,
            kind="secret",
        )
        return claimed if transitioned else None

    def mark_secret_submitted(
        self,
        conversation_id: str,
        user_id: str,
        *,
        request_id: str | None = None,
        secret_ending: str | None = None,
    ) -> dict[str, Any] | None:
        # Never persist the secret value itself; only an optional safe non-sensitive ending mask.
        safe_ending = str(secret_ending).strip()[:32] if secret_ending else None
        return self._resolve(
            conversation_id,
            user_id,
            new_status="secret_submitted",
            request_id=request_id,
            secret_ending=safe_ending,
        )

    def _resolve(
        self,
        conversation_id: str,
        user_id: str,
        *,
        new_status: str,
        request_id: str | None = None,
        secret_ending: str | None = None,
    ) -> dict[str, Any] | None:
        target = (
            self.get_request(request_id, user_id=user_id)
            if request_id
            else self.get_active_request(conversation_id, user_id=user_id)
        )
        if target is None or target.get("conversation_id") != str(conversation_id):
            return None
        _, updated = self.transition_request(
            str(target["request_id"]),
            str(new_status),
            from_statuses=IN_FLIGHT_HANDOFF_STATUSES,
            user_id=user_id,
            conversation_id=conversation_id,
            secret_ending=secret_ending,
        )
        return updated

    def wait_for_resolution(
        self,
        request_id: str,
        *,
        poll_interval: float = 0.25,
        timeout: float = 600.0,
        is_cancelled: Callable[[], bool] | None = None,
        on_heartbeat: Callable[[], None] | None = None,
    ) -> dict[str, Any] | None:
        """Cooperatively poll until ``request_id`` reaches a terminal status or cancellation."""
        deadline = time.monotonic() + max(0.05, float(timeout))
        sleep_step = max(0.01, min(float(poll_interval), 1.0))
        while True:
            if callable(on_heartbeat):
                try:
                    on_heartbeat()
                except Exception:
                    pass
            if callable(is_cancelled) and is_cancelled():
                return self.cancel_request_by_id(request_id, new_status="cancelled")
            row = self.get_request(request_id)
            if row is None or str(row.get("status") or "") in TERMINAL_HANDOFF_STATUSES:
                return row
            if time.monotonic() >= deadline:
                return self.expire_request(request_id)
            time.sleep(sleep_step)

    # -- Active CDP sessions ------------------------------------------------

    def upsert_cdp_session(
        self,
        *,
        conversation_id: str,
        user_id: str,
        cdp_port: int,
        proxy_port: int,
        worker_control_port: int,
        control_token: str,
        pid: int,
        status: str = "active",
        latest_snapshot_id: str | None = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        cipher = self._get_cipher()
        ciphertext = cipher.encrypt(str(control_token))
        existing = self.get_cdp_session(conversation_id)
        with self._engine.begin() as conn:
            if existing is None:
                conn.execute(
                    insert(browser_cdp_sessions).values(
                        conversation_id=str(conversation_id),
                        user_id=str(user_id),
                        cdp_port=int(cdp_port),
                        proxy_port=int(proxy_port),
                        worker_control_port=int(worker_control_port),
                        control_token_ciphertext=ciphertext,
                        latest_snapshot_id=latest_snapshot_id,
                        pid=int(pid),
                        status=str(status),
                        updated_at=now,
                    )
                )
            else:
                values: dict[str, Any] = {
                    "user_id": str(user_id),
                    "cdp_port": int(cdp_port),
                    "proxy_port": int(proxy_port),
                    "worker_control_port": int(worker_control_port),
                    "control_token_ciphertext": ciphertext,
                    "pid": int(pid),
                    "status": str(status),
                    "updated_at": now,
                }
                if latest_snapshot_id is not None:
                    values["latest_snapshot_id"] = latest_snapshot_id
                conn.execute(
                    update(browser_cdp_sessions)
                    .where(browser_cdp_sessions.c.conversation_id == str(conversation_id))
                    .values(**values)
                )
        return self.get_cdp_session(conversation_id) or {}

    def get_cdp_session(
        self,
        conversation_id: str,
        *,
        user_id: str | None = None,
        decrypt_token: bool = False,
    ) -> dict[str, Any] | None:
        stmt = select(browser_cdp_sessions).where(
            browser_cdp_sessions.c.conversation_id == str(conversation_id)
        )
        if user_id is not None:
            stmt = stmt.where(browser_cdp_sessions.c.user_id == str(user_id))
        with self._engine.connect() as conn:
            row = conn.execute(stmt).first()
        if row is None:
            return None
        data = _row_to_dict(row)
        if decrypt_token:
            raw_ct = str(data.get("control_token_ciphertext") or "")
            data["control_token"] = self._get_cipher().decrypt(raw_ct) if raw_ct else ""
        return data

    def update_latest_snapshot_id(self, conversation_id: str, snapshot_id: str) -> None:
        now = _utc_now()
        with self._engine.begin() as conn:
            conn.execute(
                update(browser_cdp_sessions)
                .where(browser_cdp_sessions.c.conversation_id == str(conversation_id))
                .values(latest_snapshot_id=str(snapshot_id)[:64], updated_at=now)
            )

    def close_cdp_session(self, conversation_id: str) -> None:
        now = _utc_now()
        with self._engine.begin() as conn:
            conn.execute(
                update(browser_cdp_sessions)
                .where(browser_cdp_sessions.c.conversation_id == str(conversation_id))
                .values(status="closed", updated_at=now)
            )


__all__ = [
    "ACTIVE_HANDOFF_STATUSES",
    "PostgresBrowserHandoffStore",
    "TERMINAL_HANDOFF_STATUSES",
    "VALID_HANDOFF_KINDS",
    "VALID_HANDOFF_SOURCES",
]
