"""Multi-tab and multi-surface presence heartbeat store backed by ``user_presence_heartbeats``."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, insert, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from agentos.accounts.clock import aware, utcnow
from agentos.persistence.postgres.schema import user_presence_heartbeats

VALID_PRESENCE_SURFACES: frozenset[str] = frozenset({"web", "desktop", "mobile", "discord"})


def _normalize_surface(raw: str) -> str:
    clean = str(raw or "").strip().lower()
    if clean not in VALID_PRESENCE_SURFACES:
        raise ValueError(
            f"surface must be one of: {', '.join(sorted(VALID_PRESENCE_SURFACES))}"
        )
    return clean


def _normalize_client_id(raw: str) -> str:
    clean = str(raw or "").strip()
    if not clean or len(clean) > 64:
        raise ValueError("client_id must be between 1 and 64 characters")
    return clean


def _utc(value: datetime) -> datetime:
    return aware(value).astimezone(UTC)


class PresenceStore:
    """Tracks per-tab/per-surface user focus heartbeats for smart notification routing."""

    def __init__(
        self,
        engine: Engine,
        *,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._engine = engine
        self._clock = clock

    def record_heartbeat(
        self,
        user_id: str,
        *,
        surface: str = "web",
        client_id: str,
        window_focused: bool = True,
        active_conversation_id: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        clean_uid = str(user_id or "").strip()
        if not clean_uid:
            raise ValueError("user_id is required")
        clean_surface = _normalize_surface(surface)
        clean_client = _normalize_client_id(client_id)
        clean_conv = str(active_conversation_id).strip()[:255] if active_conversation_id else None
        focused = bool(window_focused)
        ts = _utc(now) if now is not None else _utc(self._clock())

        values = {
            "active_conversation_id": clean_conv,
            "window_focused": focused,
            "last_seen_at": ts,
            "updated_at": ts,
        }

        with self._engine.begin() as connection:
            updated = connection.execute(
                update(user_presence_heartbeats)
                .where(
                    user_presence_heartbeats.c.user_id == clean_uid,
                    user_presence_heartbeats.c.surface == clean_surface,
                    user_presence_heartbeats.c.client_id == clean_client,
                )
                .values(**values)
            )
            if updated.rowcount == 0:
                try:
                    connection.execute(
                        insert(user_presence_heartbeats).values(
                            user_id=clean_uid,
                            surface=clean_surface,
                            client_id=clean_client,
                            **values,
                        )
                    )
                except IntegrityError:
                    connection.execute(
                        update(user_presence_heartbeats)
                        .where(
                            user_presence_heartbeats.c.user_id == clean_uid,
                            user_presence_heartbeats.c.surface == clean_surface,
                            user_presence_heartbeats.c.client_id == clean_client,
                        )
                        .values(**values)
                    )

        return {
            "user_id": clean_uid,
            "surface": clean_surface,
            "client_id": clean_client,
            "window_focused": focused,
            "active_conversation_id": clean_conv,
            "last_seen_at": ts.isoformat(),
            "updated_at": ts.isoformat(),
        }

    def is_user_actively_present(
        self,
        user_id: str,
        *,
        surfaces: Sequence[str] = ("web", "desktop"),
        window_seconds: int = 45,
        now: datetime | None = None,
    ) -> bool:
        clean_uid = str(user_id or "").strip()
        if not clean_uid:
            return False
        clean_surfaces = tuple(_normalize_surface(s) for s in surfaces)
        if not clean_surfaces:
            return False
        ts = _utc(now) if now is not None else _utc(self._clock())
        cutoff = ts - timedelta(seconds=max(0, int(window_seconds)))

        with self._engine.connect() as connection:
            rows = connection.execute(
                select(user_presence_heartbeats.c.last_seen_at).where(
                    user_presence_heartbeats.c.user_id == clean_uid,
                    user_presence_heartbeats.c.surface.in_(clean_surfaces),
                    user_presence_heartbeats.c.window_focused.is_(True),
                    user_presence_heartbeats.c.last_seen_at >= cutoff,
                )
            ).all()

        return any(_utc(row[0]) >= cutoff for row in rows if row[0] is not None)

    def prune_stale_heartbeats(
        self,
        *,
        max_age_hours: int = 24,
        now: datetime | None = None,
    ) -> int:
        ts = _utc(now) if now is not None else _utc(self._clock())
        cutoff = ts - timedelta(hours=max(1, int(max_age_hours)))
        with self._engine.begin() as connection:
            result = connection.execute(
                delete(user_presence_heartbeats).where(
                    user_presence_heartbeats.c.last_seen_at < cutoff
                )
            )
        return int(result.rowcount or 0)


__all__ = [
    "PresenceStore",
    "VALID_PRESENCE_SURFACES",
]
