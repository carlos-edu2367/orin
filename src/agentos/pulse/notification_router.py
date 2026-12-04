"""Cross-channel Pulse Notification Router, Grace Delay, Quiet Hours Digest, and Delivery Store."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import json
import logging
import secrets
from typing import Any

from sqlalchemy import delete, insert, or_, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from agentos.accounts.clock import aware, utcnow
from agentos.accounts.devices import DeviceRecord, DeviceSessionStore
from agentos.discord.formatter import build_pulse_daily_digest_embed
from agentos.discord.pulse_handlers import (
    edit_pulse_initiative_card_resolved,
    publish_pulse_initiative_card,
    resolve_discord_target_for_pulse,
)
from agentos.discord.rest_client import DiscordRestClient
from agentos.discord.store import PostgresDiscordStore
from agentos.i18n.messages import translate
from agentos.i18n.store import UserLanguageStore
from agentos.mobile_push.dispatcher import MobilePushDispatcher, should_deliver_for_policy
from agentos.mobile_push.presence import PresenceStore
from agentos.persistence.postgres.schema import pulse_notification_deliveries
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.pulse.decision import is_in_quiet_hours
from agentos.pulse.models import PulseInitiative, PulseInstance, PulseNotFoundError
from agentos.pulse.store import PulseStore

_LOGGER = logging.getLogger("agentos.pulse.notification_router")

TERMINAL_INITIATIVE_STATES: frozenset[str] = frozenset(
    {"approved", "rejected", "cancelled", "completed", "failed", "snoozed"}
)
TERMINAL_DELIVERY_STATUSES: tuple[str, ...] = ("sent", "resolved", "failed", "suppressed")
PENDING_DELIVERY_STATUSES: tuple[str, ...] = ("pending", "grace_delayed", "queued_digest")


def _utc(value: datetime | None = None, *, clock: Callable[[], datetime] = utcnow) -> datetime:
    if value is None:
        return aware(clock()).astimezone(UTC)
    return aware(value).astimezone(UTC)


def _db_dt(engine: Engine, value: datetime | None) -> datetime | None:
    if value is None:
        return None
    dt = aware(value).astimezone(UTC)
    if engine.dialect.name == "sqlite":
        return dt.replace(tzinfo=None)
    return dt


def _parse_json(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                return loaded
        except ValueError:
            return {}
    return {}


def _item_field(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


def _row_to_delivery(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "delivery_id": str(row["delivery_id"]),
        "user_id": str(row["user_id"]),
        "pulse_id": str(row["pulse_id"]),
        "initiative_id": str(row["initiative_id"]) if row.get("initiative_id") else None,
        "event_id": str(row["event_id"]),
        "channel_kind": str(row["channel_kind"]),
        "urgency": str(row["urgency"]),
        "target_ref": str(row["target_ref"]),
        "status": str(row["status"]),
        "external_channel_id": str(row["external_channel_id"]) if row.get("external_channel_id") else None,
        "external_message_id": str(row["external_message_id"]) if row.get("external_message_id") else None,
        "payload_summary": _parse_json(row.get("payload_summary_json")),
        "payload_summary_json": row.get("payload_summary_json"),
        "scheduled_after": aware(row["scheduled_after"]).astimezone(UTC) if row.get("scheduled_after") else None,
        "sent_at": aware(row["sent_at"]).astimezone(UTC) if row.get("sent_at") else None,
        "resolved_at": aware(row["resolved_at"]).astimezone(UTC) if row.get("resolved_at") else None,
        "resolved_via": str(row["resolved_via"]) if row.get("resolved_via") else None,
        "last_error": str(row["last_error"]) if row.get("last_error") else None,
        "created_at": aware(row["created_at"]).astimezone(UTC) if row.get("created_at") else None,
        "updated_at": aware(row["updated_at"]).astimezone(UTC) if row.get("updated_at") else None,
    }


class NotificationDeliveryStore:
    """Durable store for ``pulse_notification_deliveries`` with atomic claim transitions."""

    def __init__(
        self,
        engine: Engine,
        *,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._engine = engine
        self._clock = clock

    def create_delivery(
        self,
        *,
        user_id: str,
        pulse_id: str,
        channel_kind: str,
        target_ref: str,
        initiative_id: str | None = None,
        urgency: str = "normal",
        status: str = "pending",
        payload_summary: Mapping[str, Any] | None = None,
        scheduled_after: datetime | None = None,
        external_channel_id: str | None = None,
        external_message_id: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ts = _utc(now, clock=self._clock)
        ts_db = _db_dt(self._engine, ts)
        sched_db = _db_dt(self._engine, scheduled_after)
        clean_uid = str(user_id).strip()
        clean_pid = str(pulse_id).strip()
        clean_iid = str(initiative_id).strip() if initiative_id else None
        clean_channel = str(channel_kind).strip().lower()
        clean_target = str(target_ref).strip()[:128]
        clean_urgency = str(urgency or "normal").strip().lower()
        clean_status = str(status or "pending").strip().lower()
        summary_json = (
            json.dumps(dict(payload_summary), ensure_ascii=False, sort_keys=True)
            if payload_summary is not None
            else None
        )

        # Idempotent check on partial unique (user_id, initiative_id, channel_kind, target_ref).
        if clean_iid is not None:
            existing = self._find_by_initiative_target(clean_uid, clean_iid, clean_channel, clean_target)
            if existing is not None:
                return existing

        delivery_id = f"pnd_{secrets.token_hex(12)}"
        event_id = f"ev_{secrets.token_urlsafe(24)}"
        values = {
            "delivery_id": delivery_id,
            "user_id": clean_uid,
            "pulse_id": clean_pid,
            "initiative_id": clean_iid,
            "event_id": event_id,
            "channel_kind": clean_channel,
            "urgency": clean_urgency,
            "target_ref": clean_target,
            "status": clean_status,
            "external_channel_id": external_channel_id,
            "external_message_id": external_message_id,
            "payload_summary_json": summary_json,
            "scheduled_after": sched_db,
            "sent_at": None,
            "resolved_at": None,
            "resolved_via": None,
            "last_error": None,
            "created_at": ts_db,
            "updated_at": ts_db,
        }
        try:
            with self._engine.begin() as conn:
                conn.execute(insert(pulse_notification_deliveries).values(**values))
                row = (
                    conn.execute(
                        select(pulse_notification_deliveries).where(
                            pulse_notification_deliveries.c.delivery_id == delivery_id
                        )
                    )
                    .mappings()
                    .one()
                )
            return _row_to_delivery(row)
        except IntegrityError:
            if clean_iid is not None:
                existing = self._find_by_initiative_target(clean_uid, clean_iid, clean_channel, clean_target)
                if existing is not None:
                    return existing
            raise

    def _find_by_initiative_target(
        self,
        user_id: str,
        initiative_id: str,
        channel_kind: str,
        target_ref: str,
    ) -> dict[str, Any] | None:
        with self._engine.connect() as conn:
            row = (
                conn.execute(
                    select(pulse_notification_deliveries).where(
                        pulse_notification_deliveries.c.user_id == user_id,
                        pulse_notification_deliveries.c.initiative_id == initiative_id,
                        pulse_notification_deliveries.c.channel_kind == channel_kind,
                        pulse_notification_deliveries.c.target_ref == target_ref,
                    )
                )
                .mappings()
                .first()
            )
        return _row_to_delivery(row) if row is not None else None

    def get_delivery(self, delivery_id: str) -> dict[str, Any] | None:
        with self._engine.connect() as conn:
            row = (
                conn.execute(
                    select(pulse_notification_deliveries).where(
                        pulse_notification_deliveries.c.delivery_id == delivery_id
                    )
                )
                .mappings()
                .first()
            )
        return _row_to_delivery(row) if row is not None else None

    def get_delivery_by_event_id(self, user_id: str, event_id: str) -> dict[str, Any] | None:
        with self._engine.connect() as conn:
            row = (
                conn.execute(
                    select(pulse_notification_deliveries).where(
                        pulse_notification_deliveries.c.user_id == user_id,
                        pulse_notification_deliveries.c.event_id == event_id,
                    )
                )
                .mappings()
                .first()
            )
        return _row_to_delivery(row) if row is not None else None

    def list_deliveries_for_initiative(self, user_id: str, initiative_id: str) -> list[dict[str, Any]]:
        with self._engine.connect() as conn:
            rows = (
                conn.execute(
                    select(pulse_notification_deliveries)
                    .where(
                        pulse_notification_deliveries.c.user_id == user_id,
                        pulse_notification_deliveries.c.initiative_id == initiative_id,
                    )
                    .order_by(pulse_notification_deliveries.c.created_at.asc())
                )
                .mappings()
                .all()
            )
        return [_row_to_delivery(r) for r in rows]

    def claim_delivery(
        self,
        delivery_id: str,
        *,
        allowed_statuses: Sequence[str] = PENDING_DELIVERY_STATUSES,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        """Atomically transition a single delivery into ``sending`` iff its status is in ``allowed_statuses``."""
        ts_db = _db_dt(self._engine, _utc(now, clock=self._clock))
        with self._engine.begin() as conn:
            result = conn.execute(
                update(pulse_notification_deliveries)
                .where(
                    pulse_notification_deliveries.c.delivery_id == delivery_id,
                    pulse_notification_deliveries.c.status.in_(tuple(allowed_statuses)),
                )
                .values(status="sending", updated_at=ts_db)
            )
            if int(result.rowcount or 0) != 1:
                return None
            row = (
                conn.execute(
                    select(pulse_notification_deliveries).where(
                        pulse_notification_deliveries.c.delivery_id == delivery_id
                    )
                )
                .mappings()
                .one()
            )
        return _row_to_delivery(row)

    def claim_due_deliveries(
        self,
        now: datetime | None = None,
        *,
        limit: int = 50,
        statuses: Sequence[str] = ("grace_delayed",),
    ) -> list[dict[str, Any]]:
        """Atomically claim due deliveries into ``sending`` so concurrent workers never double-send (M3)."""
        ts = _utc(now, clock=self._clock)
        ts_db = _db_dt(self._engine, ts)
        page_limit = max(1, int(limit))
        with self._engine.connect() as conn:
            candidate_ids = (
                conn.execute(
                    select(pulse_notification_deliveries.c.delivery_id)
                    .where(
                        pulse_notification_deliveries.c.status.in_(tuple(statuses)),
                        or_(
                            pulse_notification_deliveries.c.scheduled_after.is_(None),
                            pulse_notification_deliveries.c.scheduled_after <= ts_db,
                        ),
                    )
                    .order_by(
                        pulse_notification_deliveries.c.scheduled_after.asc(),
                        pulse_notification_deliveries.c.created_at.asc(),
                    )
                    .limit(page_limit)
                )
                .scalars()
                .all()
            )

        claimed: list[dict[str, Any]] = []
        for did in candidate_ids:
            row = self.claim_delivery(
                str(did),
                allowed_statuses=("grace_delayed", "queued_digest"),
                now=ts,
            )
            if row is not None:
                claimed.append(row)
        return claimed

    def update_payload_summary(
        self,
        delivery_id: str,
        payload_summary: Mapping[str, Any],
        *,
        now: datetime | None = None,
    ) -> None:
        ts_db = _db_dt(self._engine, _utc(now, clock=self._clock))
        summary_json = json.dumps(dict(payload_summary), ensure_ascii=False, sort_keys=True)
        with self._engine.begin() as conn:
            conn.execute(
                update(pulse_notification_deliveries)
                .where(pulse_notification_deliveries.c.delivery_id == delivery_id)
                .values(payload_summary_json=summary_json, updated_at=ts_db)
            )

    def set_external_message(
        self,
        delivery_id: str,
        *,
        external_channel_id: str | None,
        external_message_id: str | None,
        now: datetime | None = None,
    ) -> None:
        ts_db = _db_dt(self._engine, _utc(now, clock=self._clock))
        with self._engine.begin() as conn:
            conn.execute(
                update(pulse_notification_deliveries)
                .where(pulse_notification_deliveries.c.delivery_id == delivery_id)
                .values(
                    external_channel_id=external_channel_id,
                    external_message_id=external_message_id,
                    updated_at=ts_db,
                )
            )

    def mark_sent(
        self,
        delivery_id: str,
        *,
        external_channel_id: str | None = None,
        external_message_id: str | None = None,
        sent_at: datetime | None = None,
    ) -> None:
        ts = _utc(sent_at, clock=self._clock)
        ts_db = _db_dt(self._engine, ts)
        values: dict[str, Any] = {
            "status": "sent",
            "sent_at": ts_db,
            "last_error": None,
            "updated_at": ts_db,
        }
        if external_channel_id is not None:
            values["external_channel_id"] = external_channel_id
        if external_message_id is not None:
            values["external_message_id"] = external_message_id
        with self._engine.begin() as conn:
            conn.execute(
                update(pulse_notification_deliveries)
                .where(pulse_notification_deliveries.c.delivery_id == delivery_id)
                .values(**values)
            )

    def mark_failed(
        self,
        delivery_id: str,
        error: str,
        *,
        now: datetime | None = None,
    ) -> None:
        ts_db = _db_dt(self._engine, _utc(now, clock=self._clock))
        with self._engine.begin() as conn:
            conn.execute(
                update(pulse_notification_deliveries)
                .where(pulse_notification_deliveries.c.delivery_id == delivery_id)
                .values(
                    status="failed",
                    last_error=str(error or "unknown_error")[:1000],
                    updated_at=ts_db,
                )
            )

    def mark_suppressed(
        self,
        delivery_id: str,
        *,
        resolved_via: str | None = None,
        resolved_at: datetime | None = None,
        now: datetime | None = None,
    ) -> None:
        ts = _utc(now or resolved_at, clock=self._clock)
        ts_db = _db_dt(self._engine, ts)
        values: dict[str, Any] = {
            "status": "suppressed",
            "updated_at": ts_db,
        }
        if resolved_via is not None:
            values["resolved_via"] = str(resolved_via).strip()[:24]
        if resolved_at is not None:
            values["resolved_at"] = _db_dt(self._engine, resolved_at)
        with self._engine.begin() as conn:
            conn.execute(
                update(pulse_notification_deliveries)
                .where(pulse_notification_deliveries.c.delivery_id == delivery_id)
                .values(**values)
            )

    def suppress_pending_for_initiative(
        self,
        user_id: str,
        initiative_id: str,
        *,
        resolved_via: str,
        resolved_at: datetime | None = None,
    ) -> int:
        ts = _utc(resolved_at, clock=self._clock)
        ts_db = _db_dt(self._engine, ts)
        with self._engine.begin() as conn:
            result = conn.execute(
                update(pulse_notification_deliveries)
                .where(
                    pulse_notification_deliveries.c.user_id == user_id,
                    pulse_notification_deliveries.c.initiative_id == initiative_id,
                    pulse_notification_deliveries.c.status.in_(PENDING_DELIVERY_STATUSES),
                )
                .values(
                    status="suppressed",
                    resolved_via=str(resolved_via).strip()[:24],
                    resolved_at=ts_db,
                    updated_at=ts_db,
                )
            )
        return int(result.rowcount or 0)

    def list_discord_sent_deliveries(
        self,
        user_id: str,
        initiative_id: str,
    ) -> list[dict[str, Any]]:
        with self._engine.connect() as conn:
            rows = (
                conn.execute(
                    select(pulse_notification_deliveries)
                    .where(
                        pulse_notification_deliveries.c.user_id == user_id,
                        pulse_notification_deliveries.c.initiative_id == initiative_id,
                        pulse_notification_deliveries.c.channel_kind == "discord",
                        pulse_notification_deliveries.c.urgency != "digest",
                        pulse_notification_deliveries.c.status.in_(("sent", "sending")),
                        pulse_notification_deliveries.c.external_channel_id.is_not(None),
                        pulse_notification_deliveries.c.external_message_id.is_not(None),
                    )
                    .order_by(pulse_notification_deliveries.c.created_at.asc())
                )
                .mappings()
                .all()
            )
        return [_row_to_delivery(r) for r in rows]

    def mark_resolved(
        self,
        delivery_id: str,
        *,
        resolved_via: str,
        resolved_at: datetime | None = None,
    ) -> None:
        ts = _utc(resolved_at, clock=self._clock)
        ts_db = _db_dt(self._engine, ts)
        with self._engine.begin() as conn:
            conn.execute(
                update(pulse_notification_deliveries)
                .where(pulse_notification_deliveries.c.delivery_id == delivery_id)
                .values(
                    status="resolved",
                    resolved_via=str(resolved_via).strip()[:24],
                    resolved_at=ts_db,
                    updated_at=ts_db,
                )
            )

    def list_queued_digest_by_pulse(
        self,
        user_id: str | None = None,
    ) -> dict[tuple[str, str], list[dict[str, Any]]]:
        stmt = select(pulse_notification_deliveries).where(
            pulse_notification_deliveries.c.status == "queued_digest"
        )
        if user_id is not None:
            stmt = stmt.where(pulse_notification_deliveries.c.user_id == user_id)
        stmt = stmt.order_by(pulse_notification_deliveries.c.created_at.asc())
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).mappings().all()
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in rows:
            delivery = _row_to_delivery(row)
            key = (delivery["user_id"], delivery["pulse_id"])
            grouped.setdefault(key, []).append(delivery)
        return grouped

    def prune_old_deliveries(
        self,
        *,
        max_age_days: int = 30,
        now: datetime | None = None,
    ) -> int:
        ts = _utc(now, clock=self._clock)
        cutoff_db = _db_dt(self._engine, ts - timedelta(days=max(1, int(max_age_days))))
        with self._engine.begin() as conn:
            result = conn.execute(
                delete(pulse_notification_deliveries).where(
                    pulse_notification_deliveries.c.status.in_(TERMINAL_DELIVERY_STATUSES),
                    pulse_notification_deliveries.c.updated_at < cutoff_db,
                )
            )
        return int(result.rowcount or 0)


class PulseNotificationRouter:
    """Routes Pulse initiatives across Web/Desktop, Discord 2.0, and Zero-Knowledge Mobile Push."""

    def __init__(
        self,
        engine: Engine,
        *,
        discord_store: PostgresDiscordStore | None = None,
        discord_bridge: Any | None = None,
        push_dispatcher: MobilePushDispatcher | None = None,
        presence_store: PresenceStore | None = None,
        pulse_store: PulseStore | None = None,
        cipher: ProviderSecretCipher | None = None,
        clock: Callable[[], datetime] = utcnow,
        grace_delay_seconds: int = 45,
        rest_client_factory: Callable[[str], DiscordRestClient] | None = None,
    ) -> None:
        self._engine = engine
        self._clock = clock
        self._grace_delay_seconds = max(0, int(grace_delay_seconds))
        self._cipher = cipher
        self._delivery_store = NotificationDeliveryStore(engine, clock=clock)
        self._presence_store = presence_store or PresenceStore(engine, clock=clock)
        self._pulse_store = pulse_store or PulseStore(engine)
        self._discord_bridge = discord_bridge
        self._discord_store = discord_store or (
            getattr(discord_bridge, "discord_store", None) if discord_bridge is not None else None
        )
        self._push_dispatcher = push_dispatcher
        self._rest_client_factory = rest_client_factory or (
            getattr(discord_bridge, "_rest_client_factory", None) if discord_bridge is not None else None
        ) or (lambda token: DiscordRestClient(token))

    @property
    def delivery_store(self) -> NotificationDeliveryStore:
        return self._delivery_store

    def _get_cipher(self) -> ProviderSecretCipher | None:
        if self._cipher is not None:
            return self._cipher
        try:
            self._cipher = ProviderSecretCipher.from_environment(required=False)
        except Exception:
            self._cipher = None
        return self._cipher

    def _get_discord_store(self) -> PostgresDiscordStore:
        if self._discord_store is not None:
            return self._discord_store
        self._discord_store = PostgresDiscordStore(self._engine, self._get_cipher())
        return self._discord_store

    def _get_push_dispatcher(self) -> MobilePushDispatcher:
        if self._push_dispatcher is not None:
            return self._push_dispatcher
        device_store = DeviceSessionStore(self._engine, cipher=self._get_cipher())
        self._push_dispatcher = MobilePushDispatcher(
            self._engine,
            device_store=device_store,
            cipher=self._get_cipher(),
            clock=self._clock,
        )
        return self._push_dispatcher

    def _ui_locale_for(self, user_id: str) -> str:
        try:
            return UserLanguageStore(self._engine).get(user_id).ui_locale
        except Exception:
            return "en"

    @staticmethod
    def _resolve_urgency(initiative: PulseInitiative) -> str:
        raw_urgency = str(getattr(initiative, "urgency", "") or "").strip().lower()
        kind = str(getattr(initiative, "kind", "") or "").strip().lower()
        priority_score = getattr(initiative, "priority_score", None)
        if raw_urgency == "immediate":
            return "immediate"
        if kind in {"alert", "blocker"}:
            return "immediate"
        if isinstance(priority_score, (int, float)) and not isinstance(priority_score, bool) and priority_score >= 0.85:
            return "immediate"
        if kind in {"digest", "daily_digest"} or raw_urgency == "digest":
            return "digest"
        return "normal"

    @staticmethod
    def _build_payload_summary(
        pulse: PulseInstance,
        initiative: PulseInitiative,
    ) -> dict[str, Any]:
        actions = (
            ["approve", "reject", "snooze", "open"]
            if initiative.state == "awaiting_approval"
            else ["open"]
        )
        return {
            "title": initiative.title,
            "summary": initiative.summary_markdown,
            "why_now": initiative.why_now,
            "pulse_id": pulse.pulse_id,
            "pulse_name": pulse.display_name,
            "initiative_id": initiative.initiative_id,
            "kind": initiative.kind,
            "tainted": bool(initiative.tainted),
            "worktree_branch": initiative.worktree_branch,
            "actions": actions,
        }

    # ------------------------------------------------------------------
    # Dual-topology Discord async execution (B4)
    # ------------------------------------------------------------------

    def _run_async(self, coro_factory: Callable[[], Any]) -> Any:
        bridge_loop = getattr(self._discord_bridge, "_loop", None) if self._discord_bridge is not None else None
        if bridge_loop is not None and bridge_loop.is_running():
            try:
                current_loop = asyncio.get_running_loop()
            except RuntimeError:
                current_loop = None
            if current_loop is not bridge_loop:
                future = asyncio.run_coroutine_threadsafe(coro_factory(), bridge_loop)
                return future.result(timeout=20.0)

        try:
            asyncio.get_running_loop()
            in_running_loop = True
        except RuntimeError:
            in_running_loop = False

        if not in_running_loop:
            return asyncio.run(coro_factory())

        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="orin-notif-discord") as pool:
            return pool.submit(lambda: asyncio.run(coro_factory())).result(timeout=20.0)

    def _live_bridge_rest_client(
        self,
        user_id: str,
        pulse_id: str | None,
        *,
        dedicated_token: str | None,
    ) -> DiscordRestClient | None:
        bridge = self._discord_bridge
        if bridge is None:
            return None
        if dedicated_token and pulse_id:
            pulse_runners = getattr(bridge, "_pulse_runners", None)
            if isinstance(pulse_runners, Mapping):
                runner = pulse_runners.get((user_id, pulse_id))
                if runner is not None and getattr(runner, "rest_client", None) is not None:
                    return runner.rest_client
            return None
        getter = getattr(bridge, "_get_rest_client", None)
        if callable(getter):
            return getter(user_id)
        return None

    async def _acquire_discord_client_and_channel(
        self,
        user_id: str,
        pulse_id: str,
        *,
        channel_override: str | None = None,
    ) -> tuple[DiscordRestClient | None, bool, str | None]:
        """Return ``(rest_client, should_close, resolved_channel_id)``."""
        dstore = self._get_discord_store()
        target_channel, dedicated_token, use_dm, _voice_enabled = resolve_discord_target_for_pulse(
            dstore,
            user_id,
            pulse_id,
        )
        resolved_channel = channel_override or target_channel
        if not resolved_channel and not use_dm:
            return None, False, None

        live_client = self._live_bridge_rest_client(
            user_id,
            pulse_id,
            dedicated_token=dedicated_token,
        )
        should_close = False
        rest_client = live_client
        if rest_client is None:
            token = dedicated_token or dstore.get_decrypted_bot_token(user_id)
            if not token:
                return None, False, None
            rest_client = self._rest_client_factory(token)
            should_close = True

        if not resolved_channel and use_dm:
            config = dstore.get_config(user_id)
            if config is not None and config.allowed_discord_user_ids:
                try:
                    dm = await rest_client.open_dm(config.allowed_discord_user_ids[0])
                    resolved_channel = str(dm.get("id") or "").strip() or None
                except Exception:
                    _LOGGER.warning("Could not open Discord DM for user=%s", user_id, exc_info=True)
            if not resolved_channel and config is not None and config.default_notify_channel_id:
                resolved_channel = config.default_notify_channel_id

        if not resolved_channel:
            if should_close:
                await rest_client.aclose()
            return None, False, None

        return rest_client, should_close, resolved_channel

    def _collect_discord_target_ref(self, user_id: str, pulse_id: str) -> str | None:
        dstore = self._get_discord_store()
        target_channel, dedicated_token, use_dm, _voice_enabled = resolve_discord_target_for_pulse(
            dstore,
            user_id,
            pulse_id,
        )
        if not target_channel and not use_dm:
            return None
        if not dedicated_token:
            cfg = dstore.get_config(user_id)
            if cfg is None or not cfg.enabled or not cfg.has_bot_token:
                return None
        return f"discord:{target_channel}" if target_channel else f"discord:dm:{pulse_id}"

    def _collect_eligible_mobile_devices(
        self,
        user_id: str,
        *,
        urgency: str,
        requires_approval: bool,
    ) -> list[DeviceRecord]:
        dispatcher = self._get_push_dispatcher()
        device_store = getattr(dispatcher, "_device_store", None)
        if device_store is None:
            return []
        try:
            devices = device_store.list_push_eligible_devices(user_id)
        except Exception:
            _LOGGER.debug("Could not query push-eligible devices for user=%s", user_id, exc_info=True)
            return []
        eligible: list[DeviceRecord] = []
        for dev in devices:
            if should_deliver_for_policy(
                dev.push_urgency_policy,
                urgency,
                requires_approval=requires_approval,
            ):
                eligible.append(dev)
        return eligible

    # ------------------------------------------------------------------
    # Single-delivery executors
    # ------------------------------------------------------------------

    def _deliver_discord_initiative(
        self,
        delivery: dict[str, Any],
        pulse: PulseInstance,
        initiative: PulseInitiative,
        *,
        now: datetime,
    ) -> dict[str, Any]:
        user_id = delivery["user_id"]
        locale = self._ui_locale_for(user_id)
        dstore = self._get_discord_store()

        async def _send() -> tuple[str | None, str | None]:
            rest_client, should_close, channel_id = await self._acquire_discord_client_and_channel(
                user_id,
                pulse.pulse_id,
            )
            if rest_client is None or not channel_id:
                return None, None
            try:
                msg_id, _binding_ids = await publish_pulse_initiative_card(
                    rest_client,
                    dstore,
                    user_id=user_id,
                    pulse=pulse,
                    initiative=initiative,
                    channel_id=channel_id,
                    locale=locale,
                )
                return channel_id, msg_id or None
            finally:
                if should_close:
                    await rest_client.aclose()

        try:
            ext_channel_id, ext_message_id = self._run_async(_send)
        except Exception as exc:
            _LOGGER.warning("Discord delivery failed for delivery_id=%s: %s", delivery["delivery_id"], exc)
            self._delivery_store.mark_failed(delivery["delivery_id"], str(exc), now=now)
            return self._delivery_store.get_delivery(delivery["delivery_id"]) or delivery

        if not ext_channel_id or not ext_message_id:
            self._delivery_store.mark_failed(delivery["delivery_id"], "discord_target_unavailable", now=now)
            return self._delivery_store.get_delivery(delivery["delivery_id"]) or delivery

        # Persist external_message_id BEFORE re-checking initiative state (M3 in-flight race protection).
        self._delivery_store.set_external_message(
            delivery["delivery_id"],
            external_channel_id=ext_channel_id,
            external_message_id=ext_message_id,
            now=now,
        )

        try:
            refreshed = self._pulse_store.get_initiative(user_id, initiative.initiative_id)
        except PulseNotFoundError:
            refreshed = None

        if refreshed is not None and refreshed.state in TERMINAL_INITIATIVE_STATES:
            resolved_via = refreshed.resolved_via or "api"
            resolved_at = refreshed.resolved_at or now
            decision = refreshed.state
            self._edit_single_discord_card(
                user_id=user_id,
                pulse_id=pulse.pulse_id,
                channel_id=ext_channel_id,
                message_id=ext_message_id,
                decision=decision,
                resolved_via=resolved_via,
                resolved_at=resolved_at,
                locale=locale,
            )
            self._delivery_store.mark_resolved(
                delivery["delivery_id"],
                resolved_via=resolved_via,
                resolved_at=resolved_at,
            )
            return self._delivery_store.get_delivery(delivery["delivery_id"]) or delivery

        self._delivery_store.mark_sent(
            delivery["delivery_id"],
            external_channel_id=ext_channel_id,
            external_message_id=ext_message_id,
            sent_at=now,
        )
        return self._delivery_store.get_delivery(delivery["delivery_id"]) or delivery

    def _deliver_mobile_push_row(
        self,
        delivery: dict[str, Any],
        device: DeviceRecord | None,
        *,
        urgency: str,
        requires_approval: bool,
        now: datetime,
    ) -> dict[str, Any]:
        user_id = delivery["user_id"]
        dispatcher = self._get_push_dispatcher()
        target_device = device
        if target_device is None and delivery["target_ref"].startswith("device:"):
            device_id = delivery["target_ref"][len("device:") :]
            device_store = getattr(dispatcher, "_device_store", None)
            if device_store is not None:
                target_device = device_store.get_device_for_user(user_id, device_id)

        if target_device is None:
            self._delivery_store.mark_suppressed(delivery["delivery_id"], now=now)
            return self._delivery_store.get_delivery(delivery["delivery_id"]) or delivery

        result = dispatcher.send_wake_to_device(
            user_id,
            target_device,
            event_id=delivery["event_id"],
            urgency=urgency,  # type: ignore[arg-type]
            kind="wake",
            requires_approval=requires_approval,
            sent_at=now.isoformat(),
        )
        if result.status in {"sent", "queued_sse"}:
            self._delivery_store.mark_sent(delivery["delivery_id"], sent_at=now)
        elif result.status == "suppressed":
            self._delivery_store.mark_suppressed(delivery["delivery_id"], now=now)
        else:
            self._delivery_store.mark_failed(
                delivery["delivery_id"],
                result.error or result.status,
                now=now,
            )
        return self._delivery_store.get_delivery(delivery["delivery_id"]) or delivery

    def _edit_single_discord_card(
        self,
        *,
        user_id: str,
        pulse_id: str,
        channel_id: str,
        message_id: str,
        decision: str,
        resolved_via: str,
        resolved_at: datetime | str | None,
        locale: str,
    ) -> bool:
        dstore = self._get_discord_store()

        async def _edit() -> bool:
            rest_client, should_close, resolved_channel = await self._acquire_discord_client_and_channel(
                user_id,
                pulse_id,
                channel_override=channel_id,
            )
            if rest_client is None or not resolved_channel:
                return False
            try:
                return await edit_pulse_initiative_card_resolved(
                    rest_client,
                    dstore,
                    user_id=user_id,
                    channel_id=resolved_channel,
                    message_id=message_id,
                    decision=decision,
                    resolved_via=resolved_via,
                    resolved_at=resolved_at,
                    locale=locale,
                )
            finally:
                if should_close:
                    await rest_client.aclose()

        try:
            return bool(self._run_async(_edit))
        except Exception:
            _LOGGER.warning(
                "Could not edit Discord message %s in channel %s for user=%s",
                message_id,
                channel_id,
                user_id,
                exc_info=True,
            )
            return False

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def dispatch_initiative(
        self,
        user_id: str,
        pulse: PulseInstance,
        initiative: PulseInitiative,
        *,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Route a newly created Pulse initiative respecting Quiet Hours, Grace Delay, and Urgency."""
        ts = _utc(now, clock=self._clock)
        urgency = self._resolve_urgency(initiative)
        requires_approval = initiative.state == "awaiting_approval"
        payload_summary = self._build_payload_summary(pulse, initiative)

        discord_target_ref = self._collect_discord_target_ref(user_id, pulse.pulse_id)
        mobile_devices = self._collect_eligible_mobile_devices(
            user_id,
            urgency=urgency,
            requires_approval=requires_approval,
        )

        in_quiet = is_in_quiet_hours(pulse.quiet_hours, ts)
        actively_present = False
        if urgency != "immediate" and not in_quiet:
            actively_present = self._presence_store.is_user_actively_present(
                user_id,
                surfaces=("web", "desktop"),
                window_seconds=self._grace_delay_seconds,
                now=ts,
            )

        results: list[dict[str, Any]] = []

        if (in_quiet or urgency == "digest") and urgency != "immediate":
            # Queue for consolidated digest on wake (zero immediate outbound push/Discord).
            if discord_target_ref is not None:
                results.append(
                    self._delivery_store.create_delivery(
                        user_id=user_id,
                        pulse_id=pulse.pulse_id,
                        initiative_id=initiative.initiative_id,
                        channel_kind="discord",
                        target_ref=discord_target_ref,
                        urgency=urgency,
                        status="queued_digest",
                        payload_summary=payload_summary,
                        now=ts,
                    )
                )
            for dev in mobile_devices:
                results.append(
                    self._delivery_store.create_delivery(
                        user_id=user_id,
                        pulse_id=pulse.pulse_id,
                        initiative_id=initiative.initiative_id,
                        channel_kind="mobile_push",
                        target_ref=f"device:{dev.device_id}",
                        urgency=urgency,
                        status="queued_digest",
                        payload_summary=payload_summary,
                        now=ts,
                    )
                )
            return results

        if actively_present and urgency != "immediate":
            # User is actively looking at Web/Desktop: hold in grace_delayed for grace_delay_seconds.
            scheduled_after = ts + timedelta(seconds=self._grace_delay_seconds)
            if discord_target_ref is not None:
                results.append(
                    self._delivery_store.create_delivery(
                        user_id=user_id,
                        pulse_id=pulse.pulse_id,
                        initiative_id=initiative.initiative_id,
                        channel_kind="discord",
                        target_ref=discord_target_ref,
                        urgency=urgency,
                        status="grace_delayed",
                        payload_summary=payload_summary,
                        scheduled_after=scheduled_after,
                        now=ts,
                    )
                )
            for dev in mobile_devices:
                results.append(
                    self._delivery_store.create_delivery(
                        user_id=user_id,
                        pulse_id=pulse.pulse_id,
                        initiative_id=initiative.initiative_id,
                        channel_kind="mobile_push",
                        target_ref=f"device:{dev.device_id}",
                        urgency=urgency,
                        status="grace_delayed",
                        payload_summary=payload_summary,
                        scheduled_after=scheduled_after,
                        now=ts,
                    )
                )
            return results

        # Dispatch immediately!
        if discord_target_ref is not None:
            row = self._delivery_store.create_delivery(
                user_id=user_id,
                pulse_id=pulse.pulse_id,
                initiative_id=initiative.initiative_id,
                channel_kind="discord",
                target_ref=discord_target_ref,
                urgency=urgency,
                status="pending",
                payload_summary=payload_summary,
                now=ts,
            )
            claimed = self._delivery_store.claim_delivery(
                row["delivery_id"],
                allowed_statuses=("pending",),
                now=ts,
            )
            if claimed is not None:
                results.append(self._deliver_discord_initiative(claimed, pulse, initiative, now=ts))
            else:
                results.append(row)

        for dev in mobile_devices:
            row = self._delivery_store.create_delivery(
                user_id=user_id,
                pulse_id=pulse.pulse_id,
                initiative_id=initiative.initiative_id,
                channel_kind="mobile_push",
                target_ref=f"device:{dev.device_id}",
                urgency=urgency,
                status="pending",
                payload_summary=payload_summary,
                now=ts,
            )
            claimed = self._delivery_store.claim_delivery(
                row["delivery_id"],
                allowed_statuses=("pending",),
                now=ts,
            )
            if claimed is not None:
                results.append(
                    self._deliver_mobile_push_row(
                        claimed,
                        dev,
                        urgency=urgency,
                        requires_approval=requires_approval,
                        now=ts,
                    )
                )
            else:
                results.append(row)

        return results

    def flush_due_deliveries(
        self,
        *,
        now: datetime | None = None,
        limit: int = 50,
    ) -> dict[str, int]:
        """Drain expired ``grace_delayed`` deliveries and consolidate ``queued_digest`` after quiet hours."""
        ts = _utc(now, clock=self._clock)
        stats: dict[str, int] = {
            "grace_sent": 0,
            "grace_suppressed": 0,
            "grace_failed": 0,
            "digest_pulses_sent": 0,
            "digest_items_sent": 0,
        }

        # 1. Drain expired grace_delayed deliveries atomically.
        due_rows = self._delivery_store.claim_due_deliveries(
            now=ts,
            limit=limit,
            statuses=("grace_delayed",),
        )
        for row in due_rows:
            user_id = row["user_id"]
            pulse_id = row["pulse_id"]
            init_id = row["initiative_id"]
            if not init_id:
                self._delivery_store.mark_suppressed(row["delivery_id"], now=ts)
                stats["grace_suppressed"] += 1
                continue
            try:
                initiative = self._pulse_store.get_initiative(user_id, init_id)
                pulse = self._pulse_store.get_pulse(user_id, pulse_id)
            except PulseNotFoundError:
                self._delivery_store.mark_suppressed(row["delivery_id"], now=ts)
                stats["grace_suppressed"] += 1
                continue

            if initiative.state in TERMINAL_INITIATIVE_STATES:
                self._delivery_store.mark_suppressed(
                    row["delivery_id"],
                    resolved_via=initiative.resolved_via,
                    resolved_at=initiative.resolved_at or ts,
                    now=ts,
                )
                stats["grace_suppressed"] += 1
                continue

            if row["channel_kind"] == "discord":
                outcome = self._deliver_discord_initiative(row, pulse, initiative, now=ts)
            elif row["channel_kind"] == "mobile_push":
                outcome = self._deliver_mobile_push_row(
                    row,
                    None,
                    urgency=row["urgency"],
                    requires_approval=initiative.state == "awaiting_approval",
                    now=ts,
                )
            else:
                self._delivery_store.mark_suppressed(row["delivery_id"], now=ts)
                stats["grace_suppressed"] += 1
                continue

            final_status = outcome.get("status")
            if final_status in {"sent", "resolved"}:
                stats["grace_sent"] += 1
            elif final_status == "suppressed":
                stats["grace_suppressed"] += 1
            else:
                stats["grace_failed"] += 1

        # 2. Consolidate queued_digest items per (user_id, pulse_id) once outside quiet_hours.
        queued_groups = self._delivery_store.list_queued_digest_by_pulse()
        for (user_id, pulse_id), rows in queued_groups.items():
            try:
                pulse = self._pulse_store.get_pulse(user_id, pulse_id)
            except PulseNotFoundError:
                for row in rows:
                    claimed = self._delivery_store.claim_delivery(
                        row["delivery_id"],
                        allowed_statuses=("queued_digest",),
                        now=ts,
                    )
                    if claimed is not None:
                        self._delivery_store.mark_suppressed(claimed["delivery_id"], now=ts)
                continue

            if is_in_quiet_hours(pulse.quiet_hours, ts):
                continue

            claimed_rows: list[dict[str, Any]] = []
            for row in rows:
                claimed = self._delivery_store.claim_delivery(
                    row["delivery_id"],
                    allowed_statuses=("queued_digest",),
                    now=ts,
                )
                if claimed is not None:
                    claimed_rows.append(claimed)

            if not claimed_rows:
                continue

            open_rows: list[dict[str, Any]] = []
            items_by_id: dict[str, PulseInitiative] = {}
            for row in claimed_rows:
                init_id = row["initiative_id"]
                if not init_id:
                    self._delivery_store.mark_suppressed(row["delivery_id"], now=ts)
                    continue
                try:
                    init_obj = self._pulse_store.get_initiative(user_id, init_id)
                except PulseNotFoundError:
                    self._delivery_store.mark_suppressed(row["delivery_id"], now=ts)
                    continue
                if init_obj.state in TERMINAL_INITIATIVE_STATES:
                    self._delivery_store.mark_suppressed(
                        row["delivery_id"],
                        resolved_via=init_obj.resolved_via,
                        resolved_at=init_obj.resolved_at or ts,
                        now=ts,
                    )
                    continue
                open_rows.append(row)
                items_by_id.setdefault(init_id, init_obj)

            if not open_rows:
                continue

            items = list(items_by_id.values())
            digest_result = self.dispatch_daily_digest(
                user_id,
                pulse,
                items,
                now=ts,
                queued_rows=open_rows,
            )
            if digest_result.get("discord_sent") or digest_result.get("mobile_sent", 0) > 0:
                stats["digest_pulses_sent"] += 1
                stats["digest_items_sent"] += len(items)

        return stats

    def dispatch_daily_digest(
        self,
        user_id: str,
        pulse: PulseInstance,
        items: Sequence[Any],
        *,
        now: datetime | None = None,
        queued_rows: Sequence[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Send 1 consolidated daily digest embed to Discord + 1 digest wake push per eligible mobile device."""
        ts = _utc(now, clock=self._clock)
        item_list = list(items or [])
        locale = self._ui_locale_for(user_id)

        discord_rows = [r for r in (queued_rows or ()) if r["channel_kind"] == "discord"]
        mobile_rows = [r for r in (queued_rows or ()) if r["channel_kind"] == "mobile_push"]

        digest_title = translate("discord.pulse.digest.header", locale=locale, count=len(item_list))
        bullet_lines = [
            f"- {str(_item_field(item, 'title', '') or str(item)).strip()}"
            for item in item_list[:15]
        ]
        digest_summary = {
            "title": digest_title,
            "summary": "\n".join(bullet_lines),
            "pulse_id": pulse.pulse_id,
            "pulse_name": pulse.display_name,
            "initiative_id": None,
            "kind": "daily_digest",
            "tainted": any(bool(_item_field(item, "tainted", False)) for item in item_list),
            "actions": ["open"],
            "item_count": len(item_list),
        }

        # 1. Discord consolidated digest embed (exactly 1 message per pulse)
        discord_sent = False
        ext_channel_id: str | None = None
        ext_message_id: str | None = None
        should_send_discord = bool(discord_rows) or (
            queued_rows is None and self._collect_discord_target_ref(user_id, pulse.pulse_id) is not None
        )
        if should_send_discord and item_list:
            embeds = build_pulse_daily_digest_embed(pulse, item_list, locale=locale)

            async def _send_digest() -> tuple[str | None, str | None]:
                rest_client, should_close, channel_id = await self._acquire_discord_client_and_channel(
                    user_id,
                    pulse.pulse_id,
                )
                if rest_client is None or not channel_id:
                    return None, None
                try:
                    sent = await rest_client.send_message(channel_id, embeds=embeds)
                    return channel_id, str(sent.get("id") or "").strip() or None
                finally:
                    if should_close:
                        await rest_client.aclose()

            discord_error_recorded = False
            try:
                ext_channel_id, ext_message_id = self._run_async(_send_digest)
                discord_sent = bool(ext_channel_id and ext_message_id)
            except Exception as exc:
                _LOGGER.warning("Digest Discord send failed for pulse=%s: %s", pulse.pulse_id, exc)
                discord_error_recorded = True
                for row in discord_rows:
                    self._delivery_store.mark_failed(row["delivery_id"], str(exc), now=ts)

            if discord_sent:
                created = self._delivery_store.create_delivery(
                    user_id=user_id,
                    pulse_id=pulse.pulse_id,
                    initiative_id=None,
                    channel_kind="discord",
                    target_ref=f"discord:{ext_channel_id}",
                    urgency="digest",
                    status="sending",
                    payload_summary=digest_summary,
                    now=ts,
                )
                self._delivery_store.mark_sent(
                    created["delivery_id"],
                    external_channel_id=ext_channel_id,
                    external_message_id=ext_message_id,
                    sent_at=ts,
                )
                for row in discord_rows:
                    self._delivery_store.mark_sent(
                        row["delivery_id"],
                        external_channel_id=None,
                        external_message_id=None,
                        sent_at=ts,
                    )
            elif discord_rows and not discord_error_recorded:
                for row in discord_rows:
                    self._delivery_store.mark_failed(row["delivery_id"], "discord_target_unavailable", now=ts)

        # 2. Mobile Push consolidated digest wake (exactly 1 wake per device)
        mobile_sent = 0
        if item_list:
            if mobile_rows:
                rows_by_target: dict[str, list[dict[str, Any]]] = {}
                for row in mobile_rows:
                    rows_by_target.setdefault(row["target_ref"], []).append(row)
                for _target_ref, target_rows in rows_by_target.items():
                    lead = target_rows[0]
                    self._delivery_store.update_payload_summary(lead["delivery_id"], digest_summary, now=ts)
                    outcome = self._deliver_mobile_push_row(
                        lead,
                        None,
                        urgency="digest",
                        requires_approval=False,
                        now=ts,
                    )
                    if outcome.get("status") == "sent":
                        mobile_sent += 1
                        for extra in target_rows[1:]:
                            self._delivery_store.mark_sent(extra["delivery_id"], sent_at=ts)
                    elif outcome.get("status") == "suppressed":
                        for extra in target_rows[1:]:
                            self._delivery_store.mark_suppressed(
                                extra["delivery_id"],
                                resolved_via=outcome.get("resolved_via"),
                                resolved_at=outcome.get("resolved_at"),
                                now=ts,
                            )
                    else:
                        for extra in target_rows[1:]:
                            self._delivery_store.mark_failed(
                                extra["delivery_id"],
                                str(outcome.get("last_error") or "digest_push_failed"),
                                now=ts,
                            )
            elif queued_rows is None:
                devices = self._collect_eligible_mobile_devices(
                    user_id,
                    urgency="digest",
                    requires_approval=False,
                )
                for dev in devices:
                    created = self._delivery_store.create_delivery(
                        user_id=user_id,
                        pulse_id=pulse.pulse_id,
                        initiative_id=None,
                        channel_kind="mobile_push",
                        target_ref=f"device:{dev.device_id}",
                        urgency="digest",
                        status="sending",
                        payload_summary=digest_summary,
                        now=ts,
                    )
                    outcome = self._deliver_mobile_push_row(
                        created,
                        dev,
                        urgency="digest",
                        requires_approval=False,
                        now=ts,
                    )
                    if outcome.get("status") == "sent":
                        mobile_sent += 1

        # 3. Emit pulse.digest.ready event for Web/Mobile SSE
        try:
            self._pulse_store.emit_event(
                user_id,
                pulse.pulse_id,
                "pulse.digest.ready",
                {
                    "pulse_id": pulse.pulse_id,
                    "item_count": len(item_list),
                    "discord_sent": discord_sent,
                    "mobile_sent": mobile_sent,
                },
                created_at=ts,
            )
        except Exception:
            _LOGGER.warning("Could not emit pulse.digest.ready for pulse=%s", pulse.pulse_id, exc_info=True)

        return {
            "pulse_id": pulse.pulse_id,
            "item_count": len(item_list),
            "discord_sent": discord_sent,
            "mobile_sent": mobile_sent,
            "external_channel_id": ext_channel_id,
            "external_message_id": ext_message_id,
        }

    def dispatch_resolution_side_effects(
        self,
        user_id: str,
        pulse: PulseInstance,
        initiative: PulseInitiative,
        *,
        decision: str,
        resolved_via: str,
        resolved_at: datetime | None = None,
        skip_message_ids: set[str] | None = None,
    ) -> dict[str, int]:
        """Run outbound resolution side effects: edit sent Discord cards and dispatch mobile dismiss wake."""
        ts = _utc(resolved_at, clock=self._clock)
        clean_via = str(resolved_via or "api").strip().lower()[:24]

        # 3. Edit all sent Discord cards & consume their open bindings.
        discord_deliveries = self._delivery_store.list_discord_sent_deliveries(
            user_id,
            initiative.initiative_id,
        )
        locale = self._ui_locale_for(user_id)
        discord_edited = 0
        skip_set = skip_message_ids or set()
        for delivery in discord_deliveries:
            ext_ch = delivery.get("external_channel_id")
            ext_msg = delivery.get("external_message_id")
            if ext_ch and ext_msg:
                if ext_msg in skip_set:
                    self._delivery_store.mark_resolved(
                        delivery["delivery_id"],
                        resolved_via=clean_via,
                        resolved_at=ts,
                    )
                    continue
                edited = self._edit_single_discord_card(
                    user_id=user_id,
                    pulse_id=pulse.pulse_id,
                    channel_id=ext_ch,
                    message_id=ext_msg,
                    decision=decision,
                    resolved_via=clean_via,
                    resolved_at=ts,
                    locale=locale,
                )
                if edited:
                    discord_edited += 1
            self._delivery_store.mark_resolved(
                delivery["delivery_id"],
                resolved_via=clean_via,
                resolved_at=ts,
            )

        # 4. Send silent kind="dismiss" wake push to mobile devices when resolved outside Mobile.
        mobile_dismissed = 0
        if clean_via not in {"android", "mobile"}:
            try:
                dispatcher = self._get_push_dispatcher()
                results = dispatcher.dispatch_wake_for_user(
                    user_id,
                    event_id_factory=lambda _dev: f"ev_dismiss_{secrets.token_urlsafe(16)}",
                    urgency="normal",
                    kind="dismiss",
                    requires_approval=False,
                    sent_at=ts.isoformat(),
                )
                mobile_dismissed = sum(1 for r in results if r.status in {"sent", "queued_sse"})
            except Exception:
                _LOGGER.warning("Could not dispatch mobile dismiss wake for user=%s", user_id, exc_info=True)

        return {
            "discord_edited": discord_edited,
            "mobile_dismissed": mobile_dismissed,
        }

    def on_initiative_resolved(
        self,
        user_id: str,
        pulse: PulseInstance,
        initiative: PulseInitiative,
        *,
        decision: str,
        resolved_via: str,
        resolved_at: datetime | None = None,
        emit_event: bool = True,
        skip_message_ids: set[str] | None = None,
        dispatch_external: bool = True,
    ) -> dict[str, Any]:
        """Synchronize resolution across all channels: suppress pending, emit SSE dismiss, edit Discord cards, dismiss mobile tray."""
        ts = _utc(resolved_at, clock=self._clock)
        clean_via = str(resolved_via or "api").strip().lower()[:24]

        # 1. Suppress pending / grace_delayed / queued_digest deliveries.
        suppressed = self._delivery_store.suppress_pending_for_initiative(
            user_id,
            initiative.initiative_id,
            resolved_via=clean_via,
            resolved_at=ts,
        )

        # 2. Emit pulse.initiative.resolved (optional) and notification.dismiss in pulse_events.
        if emit_event:
            try:
                self._pulse_store.emit_event(
                    user_id,
                    pulse.pulse_id,
                    "pulse.initiative.resolved",
                    {
                        "initiative_id": initiative.initiative_id,
                        "decision": decision,
                        "state": initiative.state,
                        "resolved_via": clean_via,
                        "tainted": initiative.tainted,
                    },
                    created_at=ts,
                )
            except Exception:
                _LOGGER.warning("Could not emit pulse.initiative.resolved", exc_info=True)

        try:
            self._pulse_store.emit_event(
                user_id,
                pulse.pulse_id,
                "notification.dismiss",
                {
                    "initiative_id": initiative.initiative_id,
                    "pulse_id": pulse.pulse_id,
                    "decision": decision,
                    "resolved_via": clean_via,
                    "resolved_at": ts.isoformat(),
                },
                created_at=ts,
            )
        except Exception:
            _LOGGER.warning("Could not emit notification.dismiss", exc_info=True)

        discord_edited = 0
        mobile_dismissed = 0
        if dispatch_external:
            side_effects = self.dispatch_resolution_side_effects(
                user_id,
                pulse,
                initiative,
                decision=decision,
                resolved_via=clean_via,
                resolved_at=ts,
                skip_message_ids=skip_message_ids,
            )
            discord_edited = side_effects["discord_edited"]
            mobile_dismissed = side_effects["mobile_dismissed"]

        return {
            "suppressed": suppressed,
            "discord_edited": discord_edited,
            "mobile_dismissed": mobile_dismissed,
        }

    def prune_stale_data(
        self,
        *,
        max_delivery_age_days: int = 30,
        max_presence_age_hours: int = 24,
        now: datetime | None = None,
    ) -> dict[str, int]:
        """Prune old terminal notification deliveries, stale presence heartbeats, and expired Discord bindings."""
        ts = _utc(now, clock=self._clock)
        deliveries_pruned = self._delivery_store.prune_old_deliveries(
            max_age_days=max_delivery_age_days,
            now=ts,
        )
        heartbeats_pruned = self._presence_store.prune_stale_heartbeats(
            max_age_hours=max_presence_age_hours,
            now=ts,
        )
        bindings_pruned = self._get_discord_store().purge_expired_bindings(now=ts)
        return {
            "deliveries_pruned": deliveries_pruned,
            "heartbeats_pruned": heartbeats_pruned,
            "bindings_pruned": bindings_pruned,
        }


__all__ = [
    "NotificationDeliveryStore",
    "PENDING_DELIVERY_STATUSES",
    "PulseNotificationRouter",
    "TERMINAL_DELIVERY_STATUSES",
    "TERMINAL_INITIATIVE_STATES",
]
