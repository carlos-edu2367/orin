"""Cross-channel Pulse Notification Router, Grace Delay, Quiet Hours Digest, and Delivery Store."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import hashlib
import json
import logging
import re
import secrets
import time
from typing import Any

from sqlalchemy import and_, delete, func, insert, or_, select, update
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
from agentos.persistence.postgres.schema import (
    conversation_messages,
    pulse_events,
    pulse_instances,
    pulse_notification_deliveries,
)
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.pulse.decision import is_in_quiet_hours
from agentos.pulse.models import PulseInitiative, PulseInstance, PulseNotFoundError
from agentos.pulse.store import PulseStore
from agentos.redaction import redact_text

_LOGGER = logging.getLogger("agentos.pulse.notification_router")

TERMINAL_INITIATIVE_STATES: frozenset[str] = frozenset(
    {"approved", "rejected", "cancelled", "completed", "failed", "snoozed"}
)
TERMINAL_DELIVERY_STATUSES: tuple[str, ...] = ("sent", "resolved", "failed", "suppressed")
PENDING_DELIVERY_STATUSES: tuple[str, ...] = ("pending", "grace_delayed", "queued_digest")
DISCORD_CHAT_MIRROR_CURSOR = "discord_chat_mirror"
CHAT_MIRROR_EVENT_PREFIX = "chatmsg:"
DISCORD_MAX_CONTENT_CHARS = 2000
CHAT_MIRROR_MAX_RETRIES = 3
CHAT_MIRROR_RETRY_BACKOFF_SECONDS: tuple[int, ...] = (60, 300)
CHAT_MIRROR_TIMEOUT_SECONDS = 10.0
CHAT_MIRROR_MIN_EVENT_AGE_SECONDS = 60
CHAT_MIRROR_RUN_BUDGET_SECONDS = 20.0
CHAT_MIRROR_STALE_SENDING_MINUTES = 10
CHAT_MIRROR_MAX_EVENT_ERRORS = 3

_SECRET_TOKEN_RE = re.compile(
    r"(?:(?:Bot|Bearer)\s+[A-Za-z0-9._\-]{12,}|[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{4,}\.[A-Za-z0-9_\-]{10,})"
)
_RELATIVE_APP_MARKDOWN_LINK_RE = re.compile(
    r"\[([^\]]+)\]\((/(?:chats|pulse|conversations|projects|objectives)[^)\s]*)\)"
)


def _sanitize_error_message(exc: BaseException | str) -> str:
    if isinstance(exc, BaseException):
        raw = f"{type(exc).__name__}: {exc}"
    else:
        raw = str(exc or "unknown_error")
    sanitized = _SECRET_TOKEN_RE.sub("[REDACTED]", raw)
    return sanitized.strip()[:300] or "unknown_error"


def _rewrite_relative_app_links(text: str, *, locale: str = "pt-BR") -> str:
    suffix = "(in Orin)" if str(locale or "").strip().lower().startswith("en") else "(no Orin)"

    def _replace(match: re.Match[str]) -> str:
        label = " ".join(match.group(1).split()).strip()
        return f"{label} {suffix}" if label else suffix

    return _RELATIVE_APP_MARKDOWN_LINK_RE.sub(_replace, text)


def _format_discord_chat_mirror_content(
    pulse_name: str,
    content: str,
    *,
    locale: str = "pt-BR",
) -> str:
    clean_body = _rewrite_relative_app_links(str(content or "").strip(), locale=locale)
    if not clean_body:
        return ""
    clean_name = " ".join(str(pulse_name or "").split()).strip()
    if clean_name and not clean_body.startswith(f"**{clean_name}**"):
        formatted = f"**{clean_name}**\n{clean_body}"
    else:
        formatted = clean_body
    if len(formatted) <= DISCORD_MAX_CONTENT_CHARS:
        return formatted
    return formatted[: DISCORD_MAX_CONTENT_CHARS - 1].rstrip() + "…"


def _chat_mirror_event_id(message_id: str) -> str:
    clean_mid = str(message_id or "").strip()
    candidate = f"{CHAT_MIRROR_EVENT_PREFIX}{clean_mid}"
    if len(candidate) <= 64:
        return candidate
    digest = hashlib.sha256(clean_mid.encode("utf-8")).hexdigest()[:48]
    return f"{CHAT_MIRROR_EVENT_PREFIX}{digest}"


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
        event_id: str | None = None,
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

        explicit_event_id = str(event_id).strip()[:64] if event_id and str(event_id).strip() else None
        if explicit_event_id is not None:
            existing_by_ev = self.get_delivery_by_event_id(clean_uid, explicit_event_id)
            if existing_by_ev is not None:
                return existing_by_ev

        # Idempotent check on partial unique (user_id, initiative_id, channel_kind, target_ref).
        if clean_iid is not None:
            existing = self._find_by_initiative_target(clean_uid, clean_iid, clean_channel, clean_target)
            if existing is not None:
                return existing

        delivery_id = f"pnd_{secrets.token_hex(12)}"
        resolved_event_id = explicit_event_id or f"ev_{secrets.token_urlsafe(24)}"
        values = {
            "delivery_id": delivery_id,
            "user_id": clean_uid,
            "pulse_id": clean_pid,
            "initiative_id": clean_iid,
            "event_id": resolved_event_id,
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
            if explicit_event_id is not None:
                existing_by_ev = self.get_delivery_by_event_id(clean_uid, explicit_event_id)
                if existing_by_ev is not None:
                    return existing_by_ev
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

    def mark_failed_with_retry(
        self,
        delivery_id: str,
        error: str,
        *,
        payload_summary: Mapping[str, Any],
        scheduled_after: datetime | None,
        now: datetime | None = None,
    ) -> None:
        ts_db = _db_dt(self._engine, _utc(now, clock=self._clock))
        sched_db = _db_dt(self._engine, scheduled_after)
        summary_json = json.dumps(dict(payload_summary), ensure_ascii=False, sort_keys=True)
        with self._engine.begin() as conn:
            conn.execute(
                update(pulse_notification_deliveries)
                .where(pulse_notification_deliveries.c.delivery_id == delivery_id)
                .values(
                    status="failed",
                    last_error=str(error or "unknown_error")[:1000],
                    payload_summary_json=summary_json,
                    scheduled_after=sched_db,
                    updated_at=ts_db,
                )
            )

    def has_discord_delivery_for_initiative(self, user_id: str, initiative_id: str) -> bool:
        clean_uid = str(user_id or "").strip()
        clean_iid = str(initiative_id or "").strip()
        if not clean_uid or not clean_iid:
            return False
        with self._engine.connect() as conn:
            found = conn.execute(
                select(pulse_notification_deliveries.c.delivery_id)
                .where(
                    pulse_notification_deliveries.c.user_id == clean_uid,
                    pulse_notification_deliveries.c.initiative_id == clean_iid,
                    pulse_notification_deliveries.c.channel_kind == "discord",
                    pulse_notification_deliveries.c.status.in_(
                        ("sent", "resolved", "suppressed", "pending", "sending", "grace_delayed", "queued_digest")
                    ),
                )
                .limit(1)
            ).scalar()
        return found is not None

    def requeue_stale_sending_chat_mirrors(
        self,
        *,
        stale_minutes: int = CHAT_MIRROR_STALE_SENDING_MINUTES,
        now: datetime | None = None,
    ) -> int:
        """Recover chat-mirror deliveries stuck in ``sending`` beyond ``stale_minutes``."""
        ts = _utc(now, clock=self._clock)
        cutoff = _db_dt(self._engine, ts - timedelta(minutes=max(1, int(stale_minutes))))
        ts_db = _db_dt(self._engine, ts)
        recovered = 0
        with self._engine.begin() as conn:
            stuck_rows = (
                conn.execute(
                    select(
                        pulse_notification_deliveries.c.delivery_id,
                        pulse_notification_deliveries.c.payload_summary_json,
                    ).where(
                        pulse_notification_deliveries.c.channel_kind == "discord",
                        pulse_notification_deliveries.c.initiative_id.is_(None),
                        pulse_notification_deliveries.c.event_id.like(f"{CHAT_MIRROR_EVENT_PREFIX}%"),
                        pulse_notification_deliveries.c.status == "sending",
                        pulse_notification_deliveries.c.updated_at <= cutoff,
                    )
                )
                .mappings()
                .all()
            )
            for row in stuck_rows:
                summary = _parse_json(row.get("payload_summary_json"))
                attempts = int(summary.get("attempts") or 0) + 1
                summary["attempts"] = attempts
                next_sched = ts_db if attempts < CHAT_MIRROR_MAX_RETRIES else None
                err = "stale_sending_recovered" if next_sched is not None else "stale_sending_exhausted"
                res = conn.execute(
                    update(pulse_notification_deliveries)
                    .where(
                        pulse_notification_deliveries.c.delivery_id == row["delivery_id"],
                        pulse_notification_deliveries.c.status == "sending",
                    )
                    .values(
                        status="failed",
                        last_error=err,
                        payload_summary_json=json.dumps(summary, ensure_ascii=False, sort_keys=True),
                        scheduled_after=next_sched,
                        updated_at=ts_db,
                    )
                )
                if res.rowcount:
                    recovered += 1
        return recovered

    def list_due_chat_mirror_deliveries(
        self,
        *,
        now: datetime | None = None,
        limit: int = 50,
        after_created_at: datetime | None = None,
        after_delivery_id: str | None = None,
    ) -> list[dict[str, Any]]:
        ts_db = _db_dt(self._engine, _utc(now, clock=self._clock))
        stmt = select(pulse_notification_deliveries).where(
            pulse_notification_deliveries.c.channel_kind == "discord",
            pulse_notification_deliveries.c.initiative_id.is_(None),
            pulse_notification_deliveries.c.event_id.like(f"{CHAT_MIRROR_EVENT_PREFIX}%"),
            or_(
                pulse_notification_deliveries.c.status == "pending",
                and_(
                    pulse_notification_deliveries.c.status == "failed",
                    pulse_notification_deliveries.c.scheduled_after.is_not(None),
                    pulse_notification_deliveries.c.scheduled_after <= ts_db,
                ),
            ),
        )
        if after_created_at is not None and after_delivery_id:
            after_ts_db = _db_dt(self._engine, after_created_at)
            stmt = stmt.where(
                or_(
                    pulse_notification_deliveries.c.created_at > after_ts_db,
                    and_(
                        pulse_notification_deliveries.c.created_at == after_ts_db,
                        pulse_notification_deliveries.c.delivery_id > str(after_delivery_id),
                    ),
                )
            )
        with self._engine.connect() as conn:
            rows = (
                conn.execute(
                    stmt.order_by(
                        pulse_notification_deliveries.c.created_at.asc(),
                        pulse_notification_deliveries.c.delivery_id.asc(),
                    ).limit(max(1, min(200, int(limit))))
                )
                .mappings()
                .all()
            )
        return [_row_to_delivery(r) for r in rows]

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

    def _run_async(self, coro_factory: Callable[[], Any], *, timeout: float = 20.0) -> Any:
        effective_timeout = max(0.1, float(timeout))

        async def _bounded() -> Any:
            return await asyncio.wait_for(coro_factory(), timeout=effective_timeout)

        bridge_loop = getattr(self._discord_bridge, "_loop", None) if self._discord_bridge is not None else None
        if bridge_loop is not None and bridge_loop.is_running():
            try:
                current_loop = asyncio.get_running_loop()
            except RuntimeError:
                current_loop = None
            if current_loop is not bridge_loop:
                future = asyncio.run_coroutine_threadsafe(_bounded(), bridge_loop)
                try:
                    return future.result(timeout=effective_timeout + 1.0)
                except BaseException:
                    future.cancel()
                    raise

        try:
            asyncio.get_running_loop()
            in_running_loop = True
        except RuntimeError:
            in_running_loop = False

        if not in_running_loop:
            return asyncio.run(_bounded())

        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="orin-notif-discord") as pool:
            return pool.submit(lambda: asyncio.run(_bounded())).result(timeout=effective_timeout + 1.0)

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

        init_meta = initiative.metadata if isinstance(initiative.metadata, Mapping) else {}
        is_informational_task_report = (
            init_meta.get("task_report") is True
            and init_meta.get("informational_only") is True
            and str(initiative.state or "").strip().lower() == "ready"
        )

        async def _send() -> tuple[str | None, str | None]:
            rest_client, should_close, channel_id = await self._acquire_discord_client_and_channel(
                user_id,
                pulse.pulse_id,
            )
            if rest_client is None or not channel_id:
                return None, None
            try:
                if is_informational_task_report:
                    raw_body = str(initiative.summary_markdown or initiative.title or "").strip()
                    formatted = _format_discord_chat_mirror_content(
                        pulse.display_name,
                        raw_body,
                        locale=locale,
                    )
                    if formatted:
                        sent = await rest_client.send_message(channel_id, content=formatted)
                        return channel_id, str(sent.get("id") or "").strip() or None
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
            safe_err = _sanitize_error_message(exc)
            _LOGGER.warning("Discord delivery failed for delivery_id=%s: %s", delivery["delivery_id"], safe_err)
            self._delivery_store.mark_failed(delivery["delivery_id"], safe_err, now=now)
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

    def _load_chat_message_row(self, user_id: str, message_id: str) -> Mapping[str, Any] | None:
        clean_mid = str(message_id or "").strip()
        if not clean_mid:
            return None
        with self._engine.connect() as conn:
            return (
                conn.execute(
                    select(
                        conversation_messages.c.message_id,
                        conversation_messages.c.conversation_id,
                        conversation_messages.c.content,
                        conversation_messages.c.metadata_json,
                    ).where(
                        conversation_messages.c.message_id == clean_mid,
                        conversation_messages.c.user_id == user_id,
                    )
                )
                .mappings()
                .first()
            )

    def _deliver_discord_chat_mirror_row(
        self,
        delivery: dict[str, Any],
        pulse: PulseInstance,
        *,
        content: str,
        now: datetime,
        timeout: float = CHAT_MIRROR_TIMEOUT_SECONDS,
    ) -> str:
        user_id = delivery["user_id"]
        locale = (
            "en"
            if str(pulse.response_language or "").strip().lower().startswith("en")
            else "pt-BR"
        )
        formatted = _format_discord_chat_mirror_content(pulse.display_name, content, locale=locale)
        if not formatted:
            self._delivery_store.mark_suppressed(delivery["delivery_id"], now=now)
            return "suppressed"

        async def _send() -> tuple[str | None, str | None]:
            rest_client, should_close, channel_id = await self._acquire_discord_client_and_channel(
                user_id,
                pulse.pulse_id,
            )
            if rest_client is None or not channel_id:
                return None, None
            try:
                sent = await rest_client.send_message(channel_id, content=formatted)
                return channel_id, str(sent.get("id") or "").strip() or None
            finally:
                if should_close:
                    await rest_client.aclose()

        summary = dict(delivery.get("payload_summary") or {})
        try:
            ext_channel_id, ext_message_id = self._run_async(_send, timeout=max(0.2, float(timeout)))
        except Exception as exc:
            safe_err = _sanitize_error_message(exc)
            attempts = int(summary.get("attempts") or 0) + 1
            summary["attempts"] = attempts
            next_sched: datetime | None = None
            if attempts < CHAT_MIRROR_MAX_RETRIES:
                backoff_idx = min(attempts - 1, len(CHAT_MIRROR_RETRY_BACKOFF_SECONDS) - 1)
                next_sched = now + timedelta(seconds=CHAT_MIRROR_RETRY_BACKOFF_SECONDS[backoff_idx])
            _LOGGER.warning(
                "Discord chat mirror failed for user=%s pulse=%s delivery_id=%s attempt=%d/%d: %s",
                user_id,
                pulse.pulse_id,
                delivery["delivery_id"],
                attempts,
                CHAT_MIRROR_MAX_RETRIES,
                safe_err,
            )
            self._delivery_store.mark_failed_with_retry(
                delivery["delivery_id"],
                safe_err,
                payload_summary=summary,
                scheduled_after=next_sched,
                now=now,
            )
            return "failed"

        if not ext_channel_id or not ext_message_id:
            attempts = int(summary.get("attempts") or 0) + 1
            summary["attempts"] = attempts
            next_sched = None
            if attempts < CHAT_MIRROR_MAX_RETRIES:
                backoff_idx = min(attempts - 1, len(CHAT_MIRROR_RETRY_BACKOFF_SECONDS) - 1)
                next_sched = now + timedelta(seconds=CHAT_MIRROR_RETRY_BACKOFF_SECONDS[backoff_idx])
            self._delivery_store.mark_failed_with_retry(
                delivery["delivery_id"],
                "discord_target_unavailable",
                payload_summary=summary,
                scheduled_after=next_sched,
                now=now,
            )
            return "failed"

        self._delivery_store.mark_sent(
            delivery["delivery_id"],
            external_channel_id=ext_channel_id,
            external_message_id=ext_message_id,
            sent_at=now,
        )
        return "sent"

    def mirror_chat_messages(
        self,
        *,
        now: datetime | None = None,
        limit: int = 50,
        min_event_age_seconds: float = CHAT_MIRROR_MIN_EVENT_AGE_SECONDS,
        budget_seconds: float = CHAT_MIRROR_RUN_BUDGET_SECONDS,
    ) -> dict[str, int]:
        """Mirror proactive Pulse chat messages (``pulse.message.delivered``) to connected Discord targets.

        Cross-process, idempotent via ``pulse_notification_deliveries.event_id = 'chatmsg:<message_id>'``,
        deduplicated against Discord initiative cards (holding events < 60s to close Stage 5 races),
        cursor-initialized without dumping historical backlog, bounded by a per-run time budget,
        aborting a pulse on first transport failure, and isolating per-pulse/per-event failures.
        """
        ts = _utc(now, clock=self._clock)
        deadline = time.monotonic() + max(0.5, float(budget_seconds))
        age_gate = max(0.0, float(min_event_age_seconds))
        stats: dict[str, int] = {
            "sent": 0,
            "queued": 0,
            "skipped": 0,
            "failed": 0,
            "initialized": 0,
            "recovered": 0,
        }

        # Phase 0: Recover chat-mirror deliveries stuck in `sending` > 10 minutes.
        try:
            stats["recovered"] = self._delivery_store.requeue_stale_sending_chat_mirrors(now=ts)
        except Exception:
            _LOGGER.warning("Failed to recover stale sending chat mirror deliveries", exc_info=True)

        transport_failed_pulses: set[tuple[str, str]] = set()
        batch_limit = max(1, min(200, int(limit)))

        # Phase 1: Drain queued quiet-hours or retry-due chat mirror deliveries in paginated batches
        # ordered by (created_at ASC, delivery_id ASC) so >50 queued rows never starve newer entries.
        after_created_at: datetime | None = None
        after_delivery_id: str | None = None
        while time.monotonic() < deadline:
            due_rows = self._delivery_store.list_due_chat_mirror_deliveries(
                now=ts,
                limit=batch_limit,
                after_created_at=after_created_at,
                after_delivery_id=after_delivery_id,
            )
            if not due_rows:
                break
            for row in due_rows:
                if time.monotonic() >= deadline:
                    break
                try:
                    user_id = row["user_id"]
                    pulse_id = row["pulse_id"]
                    if (user_id, pulse_id) in transport_failed_pulses:
                        continue
                    try:
                        pulse = self._pulse_store.get_pulse(user_id, pulse_id)
                    except PulseNotFoundError:
                        self._delivery_store.mark_suppressed(row["delivery_id"], now=ts)
                        stats["skipped"] += 1
                        continue

                    if (
                        bool(pulse.quiet_hours)
                        and is_in_quiet_hours(pulse.quiet_hours, ts)
                        and str(row.get("urgency") or "normal").lower() != "immediate"
                    ):
                        continue

                    if self._collect_discord_target_ref(user_id, pulse_id) is None:
                        self._delivery_store.mark_suppressed(row["delivery_id"], now=ts)
                        stats["skipped"] += 1
                        continue

                    summary = dict(row.get("payload_summary") or {})
                    if int(summary.get("attempts") or 0) >= CHAT_MIRROR_MAX_RETRIES:
                        continue

                    msg_id = str(summary.get("message_id") or "").strip()
                    msg_row = self._load_chat_message_row(user_id, msg_id) if msg_id else None
                    msg_meta = _parse_json(msg_row.get("metadata_json")) if msg_row is not None else {}
                    msg_role = str(
                        summary.get("pulse_message_role") or msg_meta.get("pulse_message_role") or ""
                    ).strip().lower()
                    source_init_id = (
                        str(summary.get("source_initiative_id") or msg_meta.get("source_initiative_id") or "").strip()
                        or None
                    )
                    if source_init_id:
                        try:
                            linked_init = self._pulse_store.get_initiative(user_id, source_init_id)
                        except PulseNotFoundError:
                            linked_init = None
                        if linked_init is not None and linked_init.state in TERMINAL_INITIATIVE_STATES:
                            self._delivery_store.mark_suppressed(
                                row["delivery_id"],
                                resolved_via=linked_init.resolved_via,
                                resolved_at=linked_init.resolved_at or ts,
                                now=ts,
                            )
                            stats["skipped"] += 1
                            continue
                        if msg_role != "result" and self._delivery_store.has_discord_delivery_for_initiative(
                            user_id,
                            source_init_id,
                        ):
                            self._delivery_store.mark_suppressed(row["delivery_id"], now=ts)
                            stats["skipped"] += 1
                            continue

                    claimed = self._delivery_store.claim_delivery(
                        row["delivery_id"],
                        allowed_statuses=("pending", "failed"),
                        now=ts,
                    )
                    if claimed is None:
                        continue

                    content = (
                        str(msg_row.get("content") or "").strip()
                        if msg_row is not None
                        else str(summary.get("preview") or "").strip()
                    )
                    if not content:
                        self._delivery_store.mark_suppressed(claimed["delivery_id"], now=ts)
                        stats["skipped"] += 1
                        continue

                    remaining_budget = max(0.2, deadline - time.monotonic())
                    outcome = self._deliver_discord_chat_mirror_row(
                        claimed,
                        pulse,
                        content=content,
                        now=ts,
                        timeout=min(CHAT_MIRROR_TIMEOUT_SECONDS, remaining_budget),
                    )
                    if outcome == "sent":
                        stats["sent"] += 1
                    elif outcome == "failed":
                        stats["failed"] += 1
                        transport_failed_pulses.add((user_id, pulse_id))
                    else:
                        stats["skipped"] += 1
                except Exception:
                    _LOGGER.warning(
                        "Phase 1 Discord chat mirror failed for delivery=%s pulse=%s",
                        row.get("delivery_id"),
                        row.get("pulse_id"),
                        exc_info=True,
                    )
                    stats["failed"] += 1

            if len(due_rows) < batch_limit or time.monotonic() >= deadline:
                break
            last_row = due_rows[-1]
            after_created_at = last_row.get("created_at")
            after_delivery_id = last_row.get("delivery_id")
            if after_created_at is None or not after_delivery_id:
                break

        # Phase 2: Consume new pulse.message.delivered events per pulse via cursor (isolated per pulse).
        with self._engine.connect() as conn:
            pulse_pairs = conn.execute(
                select(pulse_instances.c.user_id, pulse_instances.c.pulse_id)
            ).all()

        for raw_uid, raw_pid in pulse_pairs:
            if time.monotonic() >= deadline:
                break
            user_id = str(raw_uid)
            pulse_id = str(raw_pid)
            if (user_id, pulse_id) in transport_failed_pulses:
                continue
            try:
                self._mirror_pulse_chat_events(
                    user_id=user_id,
                    pulse_id=pulse_id,
                    ts=ts,
                    deadline=deadline,
                    batch_limit=batch_limit,
                    age_gate=age_gate,
                    stats=stats,
                    transport_failed_pulses=transport_failed_pulses,
                )
            except Exception:
                _LOGGER.warning(
                    "Discord chat mirror pulse iteration failed for user=%s pulse=%s",
                    user_id,
                    pulse_id,
                    exc_info=True,
                )

        return stats

    def _mirror_pulse_chat_events(
        self,
        *,
        user_id: str,
        pulse_id: str,
        ts: datetime,
        deadline: float,
        batch_limit: int,
        age_gate: float,
        stats: dict[str, int],
        transport_failed_pulses: set[tuple[str, str]],
    ) -> None:
        cursor = dict(self._pulse_store.get_cursor(pulse_id, DISCORD_CHAT_MIRROR_CURSOR) or {})
        if "last_event_id" not in cursor:
            with self._engine.connect() as conn:
                max_id = conn.execute(
                    select(func.coalesce(func.max(pulse_events.c.id), 0)).where(
                        pulse_events.c.user_id == user_id,
                        pulse_events.c.pulse_id == pulse_id,
                    )
                ).scalar()
            self._pulse_store.set_cursor(
                user_id,
                pulse_id,
                DISCORD_CHAT_MIRROR_CURSOR,
                {"last_event_id": int(max_id or 0), "initialized_at": ts.isoformat()},
                last_delta_count=0,
            )
            stats["initialized"] += 1
            return

        last_event_id = int(cursor.get("last_event_id") or 0)
        with self._engine.connect() as conn:
            event_rows = (
                conn.execute(
                    select(
                        pulse_events.c.id,
                        pulse_events.c.payload_json,
                        pulse_events.c.created_at,
                    )
                    .where(
                        pulse_events.c.user_id == user_id,
                        pulse_events.c.pulse_id == pulse_id,
                        pulse_events.c.event_type == "pulse.message.delivered",
                        pulse_events.c.id > last_event_id,
                    )
                    .order_by(pulse_events.c.id.asc())
                    .limit(batch_limit)
                )
                .mappings()
                .all()
            )
        if not event_rows:
            return

        target_ref = self._collect_discord_target_ref(user_id, pulse_id)
        if target_ref is None:
            max_seen_id = int(event_rows[-1]["id"])
            self._pulse_store.set_cursor(
                user_id,
                pulse_id,
                DISCORD_CHAT_MIRROR_CURSOR,
                {"last_event_id": max_seen_id, "updated_at": ts.isoformat()},
                last_delta_count=0,
            )
            stats["skipped"] += len(event_rows)
            return

        try:
            pulse = self._pulse_store.get_pulse(user_id, pulse_id)
        except PulseNotFoundError:
            return

        in_quiet = bool(pulse.quiet_hours) and is_in_quiet_hours(pulse.quiet_hours, ts)
        highest_id = last_event_id
        failed_event_id = cursor.get("failed_event_id")
        failed_event_attempts = int(cursor.get("failed_event_attempts") or 0)
        cursor_error_dirty = False

        for ev in event_rows:
            if time.monotonic() >= deadline:
                break
            ev_id = int(ev["id"])
            payload = _parse_json(ev.get("payload_json"))

            # M1: Do not process or advance cursor past events younger than age_gate (60s)
            # so Stage 5 can finish dispatch_initiative before the mirror inspects the event.
            raw_ev_ts = ev.get("created_at")
            ev_ts: datetime | None = None
            if isinstance(raw_ev_ts, datetime):
                ev_ts = aware(raw_ev_ts).astimezone(UTC)
            else:
                raw_occ = payload.get("occurred_at")
                if isinstance(raw_occ, str) and raw_occ.strip():
                    try:
                        ev_ts = aware(datetime.fromisoformat(raw_occ.strip())).astimezone(UTC)
                    except ValueError:
                        ev_ts = None
            if age_gate > 0 and ev_ts is not None and (ts - ev_ts).total_seconds() < age_gate:
                break

            try:
                msg_id = str(payload.get("message_id") or "").strip()
                if not msg_id:
                    highest_id = max(highest_id, ev_id)
                    stats["skipped"] += 1
                    continue

                msg_row = self._load_chat_message_row(user_id, msg_id)
                content = (
                    str(msg_row.get("content") or "").strip()
                    if msg_row is not None
                    else str(payload.get("preview") or "").strip()
                )
                msg_meta = _parse_json(msg_row.get("metadata_json")) if msg_row is not None else {}
                if not content:
                    highest_id = max(highest_id, ev_id)
                    stats["skipped"] += 1
                    continue

                if msg_meta.get("discord_already_dispatched") is True:
                    highest_id = max(highest_id, ev_id)
                    stats["skipped"] += 1
                    continue

                msg_role = str(msg_meta.get("pulse_message_role") or "").strip().lower()
                source_init_id = str(msg_meta.get("source_initiative_id") or "").strip() or None
                linked_init: PulseInitiative | None = None
                if source_init_id:
                    try:
                        linked_init = self._pulse_store.get_initiative(user_id, source_init_id)
                    except PulseNotFoundError:
                        linked_init = None

                if msg_role != "result" and source_init_id:
                    if linked_init is not None and linked_init.state in TERMINAL_INITIATIVE_STATES:
                        highest_id = max(highest_id, ev_id)
                        stats["skipped"] += 1
                        continue
                    if self._delivery_store.has_discord_delivery_for_initiative(
                        user_id,
                        source_init_id,
                    ):
                        highest_id = max(highest_id, ev_id)
                        stats["skipped"] += 1
                        continue
                    # M1 defense-in-depth: if initiative was just created in Stage 5 and dispatch_initiative
                    # may still be in flight, wait without advancing cursor.
                    if (
                        age_gate > 0
                        and linked_init is not None
                        and linked_init.created_at is not None
                        and (ts - aware(linked_init.created_at).astimezone(UTC)).total_seconds() < age_gate
                    ):
                        break

                raw_multi = msg_meta.get("source_initiative_ids")
                source_init_ids = (
                    [str(x).strip() for x in raw_multi if isinstance(x, str) and x.strip()]
                    if isinstance(raw_multi, list)
                    else []
                )
                if source_init_ids and all(
                    self._delivery_store.has_discord_delivery_for_initiative(user_id, iid)
                    for iid in source_init_ids
                ):
                    highest_id = max(highest_id, ev_id)
                    stats["skipped"] += 1
                    continue

                event_key = _chat_mirror_event_id(msg_id)
                if self._delivery_store.get_delivery_by_event_id(user_id, event_key) is not None:
                    highest_id = max(highest_id, ev_id)
                    stats["skipped"] += 1
                    continue

                msg_kind = str(payload.get("kind") or "proactive").strip().lower()
                is_immediate = (
                    msg_kind == "system_alert"
                    or str(msg_meta.get("urgency") or "").strip().lower() == "immediate"
                )
                if (
                    not is_immediate
                    and linked_init is not None
                    and str(linked_init.urgency or "").strip().lower() == "immediate"
                ):
                    is_immediate = True
                urgency = "immediate" if is_immediate else "normal"

                summary: dict[str, Any] = {
                    "kind": "chat_mirror",
                    "message_id": msg_id,
                    "conversation_id": str(payload.get("conversation_id") or ""),
                    "message_kind": msg_kind,
                    "pulse_id": pulse.pulse_id,
                    "pulse_name": pulse.display_name,
                    "preview": redact_text(content)[:280],
                    "attempts": 0,
                }
                if source_init_id:
                    summary["source_initiative_id"] = source_init_id
                if msg_role:
                    summary["pulse_message_role"] = msg_role

                created = self._delivery_store.create_delivery(
                    user_id=user_id,
                    pulse_id=pulse.pulse_id,
                    initiative_id=None,
                    event_id=event_key,
                    channel_kind="discord",
                    target_ref=target_ref,
                    urgency=urgency,
                    status="pending",
                    payload_summary=summary,
                    now=ts,
                )
                highest_id = max(highest_id, ev_id)

                if in_quiet and urgency != "immediate":
                    stats["queued"] += 1
                    continue

                claimed = self._delivery_store.claim_delivery(
                    created["delivery_id"],
                    allowed_statuses=("pending",),
                    now=ts,
                )
                if claimed is None:
                    stats["skipped"] += 1
                    continue

                remaining_budget = max(0.2, deadline - time.monotonic())
                outcome = self._deliver_discord_chat_mirror_row(
                    claimed,
                    pulse,
                    content=content,
                    now=ts,
                    timeout=min(CHAT_MIRROR_TIMEOUT_SECONDS, remaining_budget),
                )
                if outcome == "sent":
                    stats["sent"] += 1
                elif outcome == "failed":
                    stats["failed"] += 1
                    transport_failed_pulses.add((user_id, pulse_id))
                    break
                else:
                    stats["skipped"] += 1
            except Exception as exc:
                safe_err = _sanitize_error_message(exc)
                if failed_event_id == ev_id:
                    failed_event_attempts += 1
                else:
                    failed_event_id = ev_id
                    failed_event_attempts = 1
                cursor_error_dirty = True
                if failed_event_attempts >= CHAT_MIRROR_MAX_EVENT_ERRORS:
                    _LOGGER.warning(
                        "Skipping poisoned pulse_event id=%s for user=%s pulse=%s after %d errors: %s",
                        ev_id,
                        user_id,
                        pulse_id,
                        failed_event_attempts,
                        safe_err,
                    )
                    highest_id = max(highest_id, ev_id)
                    failed_event_id = None
                    failed_event_attempts = 0
                    stats["skipped"] += 1
                    continue
                _LOGGER.warning(
                    "Discord chat mirror error on pulse_event id=%s for user=%s pulse=%s (%d/%d): %s",
                    ev_id,
                    user_id,
                    pulse_id,
                    failed_event_attempts,
                    CHAT_MIRROR_MAX_EVENT_ERRORS,
                    safe_err,
                )
                break

        if highest_id > last_event_id or cursor_error_dirty:
            new_cursor: dict[str, Any] = {
                "last_event_id": highest_id,
                "updated_at": ts.isoformat(),
            }
            if failed_event_id is not None and failed_event_attempts > 0 and failed_event_id > highest_id:
                new_cursor["failed_event_id"] = failed_event_id
                new_cursor["failed_event_attempts"] = failed_event_attempts
            self._pulse_store.set_cursor(
                user_id,
                pulse_id,
                DISCORD_CHAT_MIRROR_CURSOR,
                new_cursor,
                last_delta_count=len(event_rows),
            )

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
    "CHAT_MIRROR_EVENT_PREFIX",
    "CHAT_MIRROR_MAX_RETRIES",
    "DISCORD_CHAT_MIRROR_CURSOR",
    "DISCORD_MAX_CONTENT_CHARS",
    "NotificationDeliveryStore",
    "PENDING_DELIVERY_STATUSES",
    "PulseNotificationRouter",
    "TERMINAL_DELIVERY_STATUSES",
    "TERMINAL_INITIATIVE_STATES",
]
