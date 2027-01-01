"""Indexed, non-blocking pruning of transient streaming activity events."""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.engine import Engine

from agentos.conversations.sequence import is_sqlite_lock_error, sqlite_immediate_begin
from agentos.persistence.postgres.schema import conversation_activity_events, conversation_turns

_LOGGER = logging.getLogger("agentos.conversations.chat")

TRANSIENT_SETTLED_EVENT_TYPES: tuple[str, ...] = (
    "assistant.delta",
    "agent.thought_delta",
    "tool.progressed",
    "tool.requested",
    "code_mode.validation_started",
    "code_mode.validation_finished",
    "code_mode.stage_changed",
    "speak.block_started",
    "speak.delta",
    "speak.chunk_ready",
    "speak.filler_triggered",
    "speak.interrupted",
    "speak.finished",
)

PRUNE_DELETE_MICRO_BATCH_SIZE = 500
PRUNE_SQLITE_BUSY_TIMEOUT_MS = 5000
PRUNE_SQLITE_YIELD_SECONDS = 0.02
PRUNE_WINDOW_MIN_LIMIT = 500
PRUNE_EARLY_STOP_GRACE = timedelta(hours=24)


def _coerce_utc_datetime(value: object) -> datetime | None:
    """Normalize naive/aware datetime or ISO-8601 string to timezone-aware UTC."""
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return None


def prune_transient_activity_events(
    engine: Engine,
    *,
    older_than_days: int = 7,
    batch_size: int = 2000,
    max_batches: int = 10,
    event_types: Sequence[str] = TRANSIENT_SETTLED_EVENT_TYPES,
) -> int:
    """Delete strictly transient streaming activity rows from settled turns older than ``older_than_days``.

    ``tool.started`` and ``tool.finished`` are intentionally preserved so
    ``_compact_snapshot_activities`` can continue enriching ``tool.finished``
    rows with ``command`` / ``path`` metadata from ``tool.started``.

    Phase 1 reads candidate IDs outside any write transaction via the
    ``ix_conversation_activity_conv_type_id (conversation_id, event_type, id)``
    index. Phase 2 deletes only the collected primary-key IDs in short
    micro-batches (<= 500 rows) with brief yields on SQLite so heartbeats and
    workers are never starved by a long write lock.
    """
    effective_days = max(1, int(older_than_days))
    effective_batch = max(1, int(batch_size))
    effective_max_batches = max(1, int(max_batches))
    resolved_event_types = tuple(event_types)
    if not resolved_event_types:
        return 0

    cutoff = datetime.now(UTC) - timedelta(days=effective_days)
    early_stop_cutoff = cutoff + PRUNE_EARLY_STOP_GRACE
    is_sqlite = engine.dialect.name == "sqlite"

    # Phase 1a (pure read): find settled turns older than cutoff grouped by conversation.
    try:
        with engine.connect() as c:
            turn_rows = c.execute(
                select(
                    conversation_turns.c.turn_id,
                    conversation_turns.c.conversation_id,
                ).where(
                    conversation_turns.c.state.in_(("completed", "failed", "cancelled")),
                    conversation_turns.c.finished_at.is_not(None),
                    conversation_turns.c.finished_at < cutoff,
                )
            ).all()
    except Exception as exc:
        if is_sqlite_lock_error(exc):
            _LOGGER.warning("Skipping activity event prune due to transient SQLite lock: %s", exc)
            return 0
        raise

    if not turn_rows:
        return 0

    turns_by_conv: dict[str, set[str]] = {}
    for turn_id, conv_id in turn_rows:
        if conv_id is None or turn_id is None:
            continue
        turns_by_conv.setdefault(str(conv_id), set()).add(str(turn_id))
    if not turns_by_conv:
        return 0

    conv_ids = sorted(turns_by_conv)
    probe_limit = max(effective_batch, PRUNE_WINDOW_MIN_LIMIT)
    conv_idx = 0
    type_idx = 0
    cursor_id: int | None = None
    total_deleted = 0

    def _advance_pair() -> None:
        nonlocal conv_idx, type_idx, cursor_id
        cursor_id = None
        type_idx += 1
        if type_idx >= len(resolved_event_types):
            type_idx = 0
            conv_idx += 1

    for batch_idx in range(effective_max_batches):
        if conv_idx >= len(conv_ids):
            break

        # Phase 1b (pure read): collect up to effective_batch candidate IDs using the index.
        ids_to_delete: list[int] = []
        try:
            with engine.connect() as c:
                while conv_idx < len(conv_ids) and len(ids_to_delete) < effective_batch:
                    conv_id = conv_ids[conv_idx]
                    eligible_turns = turns_by_conv[conv_id]
                    event_type = resolved_event_types[type_idx]

                    stmt = select(
                        conversation_activity_events.c.id,
                        conversation_activity_events.c.turn_id,
                        conversation_activity_events.c.created_at,
                    ).where(
                        conversation_activity_events.c.conversation_id == conv_id,
                        conversation_activity_events.c.event_type == event_type,
                    )
                    if cursor_id is not None:
                        stmt = stmt.where(conversation_activity_events.c.id > cursor_id)
                    stmt = stmt.order_by(conversation_activity_events.c.id.asc()).limit(probe_limit)

                    rows = c.execute(stmt).all()
                    if not rows:
                        _advance_pair()
                        continue

                    window_matched = False
                    all_newer_than_early_stop = True
                    batch_full = False

                    for row_id, row_turn_id, row_created_at in rows:
                        cursor_id = int(row_id)
                        if str(row_turn_id) in eligible_turns:
                            window_matched = True
                            ids_to_delete.append(cursor_id)
                            if len(ids_to_delete) >= effective_batch:
                                batch_full = True
                                break
                        elif all_newer_than_early_stop:
                            created_dt = _coerce_utc_datetime(row_created_at)
                            if created_dt is None or created_dt <= early_stop_cutoff:
                                all_newer_than_early_stop = False

                    if batch_full:
                        break

                    if len(rows) < probe_limit or (not window_matched and all_newer_than_early_stop):
                        _advance_pair()
        except Exception as exc:
            if is_sqlite_lock_error(exc):
                _LOGGER.warning(
                    "Stopping activity event prune read phase due to transient SQLite lock: %s",
                    exc,
                )
                return total_deleted
            raise

        if not ids_to_delete:
            break

        # Phase 2 (short write micro-batches): delete collected IDs outside the scan.
        for start in range(0, len(ids_to_delete), PRUNE_DELETE_MICRO_BATCH_SIZE):
            chunk = ids_to_delete[start : start + PRUNE_DELETE_MICRO_BATCH_SIZE]
            try:
                tx_ctx = (
                    sqlite_immediate_begin(
                        engine,
                        busy_timeout_ms=PRUNE_SQLITE_BUSY_TIMEOUT_MS,
                    )
                    if is_sqlite
                    else engine.begin()
                )
                with tx_ctx as c:
                    result = c.execute(
                        delete(conversation_activity_events).where(
                            conversation_activity_events.c.id.in_(chunk)
                        )
                    )
                    total_deleted += int(result.rowcount or 0)
            except Exception as exc:
                if is_sqlite_lock_error(exc):
                    _LOGGER.warning(
                        "Stopping activity event prune delete phase due to transient SQLite lock: %s",
                        exc,
                    )
                    return total_deleted
                raise

            has_more_chunks = start + PRUNE_DELETE_MICRO_BATCH_SIZE < len(ids_to_delete)
            has_more_batches = (
                batch_idx + 1 < effective_max_batches
                and len(ids_to_delete) >= effective_batch
                and conv_idx < len(conv_ids)
            )
            if is_sqlite and (has_more_chunks or has_more_batches):
                time.sleep(PRUNE_SQLITE_YIELD_SECONDS)

        if len(ids_to_delete) < effective_batch:
            break

    return total_deleted
