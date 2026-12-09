"""Durable sink and global query helpers for ``tool_activity_events`` (R-21, R-65, R-66).

``ToolRuntimeService.outbox`` is (and stays) an in-process list; this sink is
the optional, additive durability path (``ToolRuntimeService(..., sink=...)``,
see ``agentos.tool_runtime.runtime``) that writes every entry to
``tool_activity_events`` so a Tool fact survives past the process that ran
the invocation.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Mapping
from uuid import uuid4

from sqlalchemy import and_, desc, insert, select
from sqlalchemy.engine import Engine

from agentos.redaction import redact_value
from agentos.tool_runtime.models import ToolOutboxEntry

from .query_hints import owner_eq
from .schema import conversation_activity_events, conversations, tool_activity_events

GLOBAL_ACTIVITY_EVENT_TYPES = ("tool.attempt_decided", "tool.attempt_finished")


def _parse_datetime(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _format_ts(value: Any) -> str | None:
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return dt.isoformat()
    if value is None:
        return None
    return str(value)


def _extract_payload(event_blob: Any) -> dict[str, Any]:
    if isinstance(event_blob, Mapping):
        inner = event_blob.get("payload")
        if isinstance(inner, Mapping):
            return dict(inner)
        return dict(event_blob)
    return {}


def _row_to_activity_item(row: Mapping[str, Any]) -> dict[str, Any]:
    raw_event = row.get("event") if isinstance(row.get("event"), Mapping) else {}
    payload = redact_value(_extract_payload(raw_event))
    if not isinstance(payload, dict):
        payload = {}
    tool_name = str(payload.get("tool_name") or payload.get("tool_kind") or "").strip() or None
    decision = str(payload.get("decision") or "").strip() or None
    outcome = str(payload.get("outcome") or "").strip() or None
    layer = str(payload.get("layer") or "").strip() or None
    rule = str(payload.get("rule") or "").strip() or None
    reason = str(payload.get("reason") or "").strip() or None
    channel = str(payload.get("channel") or "").strip() or None
    summary = str(payload.get("summary") or reason or "").strip() or None
    initiator_kind = str(row.get("initiator_kind") or payload.get("initiator_kind") or "person")
    return {
        "id": int(row["id"]),
        "event_id": str(row["event_id"]),
        "event_type": str(row["event_type"]),
        "attempt_id": row.get("attempt_id") or payload.get("attempt_id"),
        "conversation_id": row.get("conversation_id"),
        "turn_id": row.get("turn_id"),
        "initiator_kind": initiator_kind,
        "tool_name": tool_name,
        "decision": decision,
        "outcome": outcome,
        "layer": layer,
        "rule": rule,
        "reason": reason,
        "channel": channel,
        "summary": summary,
        "error_code": payload.get("error_code"),
        "duration_ms": payload.get("duration_ms"),
        "payload": payload,
        "created_at": _format_ts(row.get("created_at")),
    }


def list_global_activity(
    engine: Engine,
    user_id: str,
    *,
    since: datetime | str | None = None,
    until: datetime | str | None = None,
    conversation_id: str | None = None,
    tool_name: str | None = None,
    outcome: str | None = None,
    decision: str | None = None,
    initiator_kind: str | None = None,
    include_resolutions: bool = False,
    cursor: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Query global tool activity for ``user_id`` with R-20 redaction and filters."""
    safe_limit = max(1, min(int(limit), 500))
    since_dt = _parse_datetime(since)
    until_dt = _parse_datetime(until)

    # With a conversation filter the conversation index is the selective key; ``owner_eq`` keeps the
    # owner filter but stops SQLite from choosing the (user_id, created_at) index (4.5 s on the live DB).
    # Without it the user index is exactly what the ``ORDER BY created_at`` listing wants.
    owner_filter = (
        owner_eq(tool_activity_events.c.user_id, user_id)
        if conversation_id
        else tool_activity_events.c.user_id == user_id
    )
    conditions = [
        owner_filter,
        tool_activity_events.c.event_type.in_(GLOBAL_ACTIVITY_EVENT_TYPES),
    ]
    if since_dt is not None:
        conditions.append(tool_activity_events.c.created_at >= since_dt)
    if until_dt is not None:
        conditions.append(tool_activity_events.c.created_at <= until_dt)
    if conversation_id:
        conditions.append(tool_activity_events.c.conversation_id == conversation_id)
    if initiator_kind:
        conditions.append(tool_activity_events.c.initiator_kind == initiator_kind)
    if cursor is not None and str(cursor).strip():
        try:
            cursor_id = int(str(cursor).strip())
        except ValueError as exc:
            raise ValueError("invalid cursor") from exc
        conditions.append(tool_activity_events.c.id < cursor_id)

    # Fetch a slightly larger batch when JSON-level filters are present so pagination stays full.
    has_json_filters = bool(tool_name or outcome or decision)
    fetch_limit = min(5000, max(safe_limit + 1, safe_limit * 5)) if has_json_filters else safe_limit + 1

    stmt = (
        select(tool_activity_events)
        .where(and_(*conditions))
        .order_by(desc(tool_activity_events.c.created_at), desc(tool_activity_events.c.id))
        .limit(fetch_limit)
    )
    with engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(stmt).mappings().all()]

    items: list[dict[str, Any]] = []
    tool_filter = tool_name.strip().lower() if tool_name else None
    outcome_filter = outcome.strip().lower() if outcome else None
    decision_filter = decision.strip().lower() if decision else None

    for row in rows:
        item = _row_to_activity_item(row)
        if tool_filter and (item["tool_name"] or "").lower() != tool_filter:
            continue
        if outcome_filter and (item["outcome"] or "").lower() != outcome_filter:
            continue
        if decision_filter and (item["decision"] or "").lower() != decision_filter:
            continue
        items.append(item)

    if include_resolutions:
        res_conditions = [
            conversations.c.user_id == user_id,
            conversation_activity_events.c.event_type == "tool.permission_resolved",
        ]
        if since_dt is not None:
            res_conditions.append(conversation_activity_events.c.created_at >= since_dt)
        if until_dt is not None:
            res_conditions.append(conversation_activity_events.c.created_at <= until_dt)
        if conversation_id:
            res_conditions.append(conversation_activity_events.c.conversation_id == conversation_id)
        res_stmt = (
            select(
                conversation_activity_events.c.id,
                conversation_activity_events.c.event_id,
                conversation_activity_events.c.conversation_id,
                conversation_activity_events.c.turn_id,
                conversation_activity_events.c.event_type,
                conversation_activity_events.c.summary,
                conversation_activity_events.c.payload,
                conversation_activity_events.c.created_at,
            )
            .select_from(
                conversation_activity_events.join(
                    conversations,
                    conversation_activity_events.c.conversation_id == conversations.c.conversation_id,
                )
            )
            .where(and_(*res_conditions))
            .order_by(desc(conversation_activity_events.c.created_at))
            .limit(safe_limit)
        )
        with engine.connect() as conn:
            res_rows = [dict(r) for r in conn.execute(res_stmt).mappings().all()]
        for res in res_rows:
            payload = redact_value(dict(res.get("payload") or {}))
            if not isinstance(payload, dict):
                payload = {}
            res_tool = str(payload.get("tool_name") or "").strip() or None
            res_dec = str(payload.get("decision") or "").strip() or None
            res_init = str(payload.get("initiator_kind") or "person")
            if tool_filter and (res_tool or "").lower() != tool_filter:
                continue
            if decision_filter and (res_dec or "").lower() != decision_filter:
                continue
            if initiator_kind and res_init != initiator_kind:
                continue
            if outcome_filter:
                continue
            items.append({
                "id": -int(res["id"]),
                "event_id": str(res["event_id"]),
                "event_type": "tool.permission_resolved",
                "attempt_id": payload.get("attempt_id"),
                "conversation_id": res.get("conversation_id"),
                "turn_id": res.get("turn_id"),
                "initiator_kind": res_init,
                "tool_name": res_tool,
                "decision": res_dec,
                "outcome": None,
                "layer": "human_resolution",
                "rule": payload.get("rule"),
                "reason": res.get("summary") or payload.get("reason"),
                "channel": payload.get("channel") or "ui",
                "summary": res.get("summary"),
                "error_code": None,
                "duration_ms": None,
                "payload": payload,
                "created_at": _format_ts(res.get("created_at")),
            })
        items.sort(key=lambda entry: str(entry.get("created_at") or ""), reverse=True)

    has_more = len(items) > safe_limit
    page = items[:safe_limit]
    positive_ids = [item["id"] for item in page if isinstance(item.get("id"), int) and item["id"] > 0]
    next_cursor = str(min(positive_ids)) if (has_more and positive_ids) else None
    return {
        "items": page,
        "next_cursor": next_cursor,
        "has_more": has_more,
    }


def get_activity_event(engine: Engine, user_id: str, event_id: str) -> dict[str, Any] | None:
    """Fetch a single activity row scoped strictly to ``user_id``."""
    stmt = (
        select(tool_activity_events)
        .where(
            and_(
                tool_activity_events.c.user_id == user_id,
                tool_activity_events.c.event_id == event_id,
            )
        )
        .limit(1)
    )
    with engine.connect() as conn:
        row = conn.execute(stmt).mappings().first()
    if row is None:
        return None
    return _row_to_activity_item(dict(row))


def list_attempts_for_backtest(
    engine: Engine,
    user_id: str,
    *,
    days: int = 30,
    limit: int = 5000,
) -> list[dict[str, Any]]:
    """Read historical ``tool.attempt_decided`` rows from the last ``days`` days for backtest."""
    safe_days = max(1, min(int(days), 365))
    safe_limit = max(1, min(int(limit), 5000))
    cutoff = datetime.now(UTC) - timedelta(days=safe_days)
    stmt = (
        select(tool_activity_events)
        .where(
            and_(
                tool_activity_events.c.user_id == user_id,
                tool_activity_events.c.event_type == "tool.attempt_decided",
                tool_activity_events.c.created_at >= cutoff,
            )
        )
        .order_by(desc(tool_activity_events.c.created_at), desc(tool_activity_events.c.id))
        .limit(safe_limit)
    )
    with engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(stmt).mappings().all()]

    attempts: list[dict[str, Any]] = []
    for row in rows:
        item = _row_to_activity_item(row)
        payload = item["payload"]
        raw_args = payload.get("arguments")
        if not isinstance(raw_args, Mapping):
            raw_args = payload.get("input") if isinstance(payload.get("input"), Mapping) else {}
        if not raw_args and payload.get("command"):
            raw_args = {"command": payload.get("command")}
        if not raw_args and payload.get("path"):
            raw_args = {"path": payload.get("path")}
        attempts.append({
            "event_id": item["event_id"],
            "attempt_id": item["attempt_id"],
            "conversation_id": item["conversation_id"],
            "created_at": item["created_at"],
            "tool_name": item["tool_name"] or "",
            "arguments": dict(raw_args),
            "permission_mode": str(payload.get("permission_mode") or "ask_permissions"),
            "initiator_kind": item["initiator_kind"],
            "decision": item["decision"] or "",
            "layer": item["layer"] or "",
            "rule": item["rule"],
            "reason": item["reason"] or "",
        })
    return attempts


def record_activity_exported(
    engine: Engine,
    user_id: str,
    *,
    export_id: str,
    filters: Mapping[str, Any],
    row_count: int,
) -> str:
    """Audit a CSV export directly in ``tool_activity_events`` without touching conversation tables."""
    clean_export_id = str(export_id or uuid4().hex)
    event_id = f"activity.exported:{clean_export_id}"
    now = datetime.now(UTC)
    redacted_filters = redact_value(dict(filters))
    with engine.begin() as connection:
        connection.execute(
            insert(tool_activity_events).values(
                event_id=event_id,
                event_type="activity.exported",
                user_id=str(user_id),
                workspace_id=None,
                agent_id="system",
                execution_id="global",
                correlation_id=clean_export_id,
                invocation_id=clean_export_id,
                conversation_id=None,
                turn_id=None,
                attempt_id=None,
                initiator_kind="person",
                event={
                    "filters": redacted_filters,
                    "row_count": int(row_count),
                },
                created_at=now,
            )
        )
    try:
        from agentos.events.signal_bus import get_activity_signal_bus

        get_activity_signal_bus().notify(f"user:{user_id}")
    except Exception:
        pass
    return event_id


class PostgresToolActivitySink:
    """Production sink adapter satisfying ``Callable[[ToolOutboxEntry], None]``."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    @property
    def engine(self) -> Engine:
        return self._engine

    def __call__(self, entry: ToolOutboxEntry) -> None:
        context = entry.context
        payload = dict(entry.payload)
        payload.setdefault("invocation_id", entry.invocation_id)
        payload.setdefault("tool_kind", entry.tool_ref.tool_id)
        with self._engine.begin() as connection:
            connection.execute(
                insert(tool_activity_events).values(
                    event_id=f"tool:{entry.invocation_id}:{entry.event_type}:{uuid4().hex}",
                    event_type=entry.event_type,
                    user_id=context.user_id,
                    workspace_id=context.workspace_id,
                    agent_id=context.agent_id,
                    execution_id=context.execution_id,
                    correlation_id=entry.correlation_id,
                    invocation_id=entry.invocation_id,
                    event={
                        "event_type": entry.event_type,
                        "occurred_at": entry.occurred_at.isoformat(),
                        "payload": payload,
                    },
                    created_at=datetime.now(UTC),
                )
            )
        if context.user_id:
            try:
                from agentos.events.signal_bus import get_activity_signal_bus

                get_activity_signal_bus().notify(f"user:{context.user_id}")
            except Exception:
                pass

    def _insert_attempt_row(
        self,
        *,
        event_type: str,
        attempt_id: str,
        conversation_id: str | None,
        turn_id: str | None,
        initiator_kind: str | None,
        user_id: str | None,
        workspace_id: str | None,
        agent_id: str | None,
        execution_id: str | None,
        correlation_id: str | None,
        invocation_id: str | None,
        payload: Mapping[str, Any],
    ) -> str:
        event_id = f"tae_{uuid4().hex}"
        now = datetime.now(UTC)
        clean_attempt = str(attempt_id or f"att_{uuid4().hex[:16]}")
        clean_turn = str(turn_id) if turn_id else None
        clean_conv = str(conversation_id) if conversation_id else None
        clean_init = str(initiator_kind or "person")
        redacted_payload = redact_value(dict(payload))
        with self._engine.begin() as connection:
            connection.execute(
                insert(tool_activity_events).values(
                    event_id=event_id,
                    event_type=event_type,
                    user_id=str(user_id or "local-user"),
                    workspace_id=str(workspace_id) if workspace_id else None,
                    agent_id=str(agent_id or "main"),
                    execution_id=str(execution_id or clean_turn or clean_attempt),
                    correlation_id=str(correlation_id or clean_turn or clean_attempt),
                    invocation_id=str(invocation_id or clean_attempt),
                    conversation_id=clean_conv,
                    turn_id=clean_turn,
                    attempt_id=clean_attempt,
                    initiator_kind=clean_init,
                    event={
                        "event_type": event_type,
                        "occurred_at": now.isoformat(),
                        "attempt_id": clean_attempt,
                        "initiator_kind": clean_init,
                        "payload": redacted_payload,
                    },
                    created_at=now,
                )
            )
        uid = str(user_id or "local-user")
        try:
            from agentos.events.signal_bus import get_activity_signal_bus

            get_activity_signal_bus().notify(f"user:{uid}")
        except Exception:
            pass
        return event_id

    def record_attempt_decision(
        self,
        *,
        attempt_id: str,
        tool_name: str,
        decision: str,
        layer: str = "",
        rule: str | None = None,
        reason: str = "",
        channel: str | None = None,
        actor_id: str | None = None,
        actor_kind: str | None = None,
        request_id: str | None = None,
        conversation_id: str | None = None,
        turn_id: str | None = None,
        initiator_kind: str | None = "person",
        user_id: str | None = None,
        workspace_id: str | None = None,
        agent_id: str | None = None,
        execution_id: str | None = None,
        correlation_id: str | None = None,
        invocation_id: str | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> str:
        payload: dict[str, Any] = {
            "attempt_id": attempt_id,
            "phase": "decision",
            "tool_name": tool_name,
            "decision": decision,
            "layer": layer,
            "rule": rule,
            "reason": reason,
            "channel": channel,
            "actor_id": actor_id,
            "actor_kind": actor_kind,
            "request_id": request_id,
            "initiator_kind": initiator_kind or "person",
        }
        if extra:
            for k, v in extra.items():
                payload.setdefault(str(k), v)
        return self._insert_attempt_row(
            event_type="tool.attempt_decided",
            attempt_id=attempt_id,
            conversation_id=conversation_id,
            turn_id=turn_id,
            initiator_kind=initiator_kind,
            user_id=user_id,
            workspace_id=workspace_id,
            agent_id=agent_id,
            execution_id=execution_id,
            correlation_id=correlation_id,
            invocation_id=invocation_id,
            payload=payload,
        )

    def record_attempt_outcome(
        self,
        *,
        attempt_id: str,
        tool_name: str,
        outcome: str,
        error_code: str | None = None,
        summary: str | None = None,
        duration_ms: int | None = None,
        conversation_id: str | None = None,
        turn_id: str | None = None,
        initiator_kind: str | None = "person",
        user_id: str | None = None,
        workspace_id: str | None = None,
        agent_id: str | None = None,
        execution_id: str | None = None,
        correlation_id: str | None = None,
        invocation_id: str | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> str:
        payload: dict[str, Any] = {
            "attempt_id": attempt_id,
            "phase": "outcome",
            "tool_name": tool_name,
            "outcome": outcome,
            "error_code": error_code,
            "summary": summary,
            "duration_ms": duration_ms,
            "initiator_kind": initiator_kind or "person",
        }
        if extra:
            for k, v in extra.items():
                payload.setdefault(str(k), v)
        return self._insert_attempt_row(
            event_type="tool.attempt_finished",
            attempt_id=attempt_id,
            conversation_id=conversation_id,
            turn_id=turn_id,
            initiator_kind=initiator_kind,
            user_id=user_id,
            workspace_id=workspace_id,
            agent_id=agent_id,
            execution_id=execution_id,
            correlation_id=correlation_id,
            invocation_id=invocation_id,
            payload=payload,
        )

    def list_global_activity(self, user_id: str, **kwargs: Any) -> dict[str, Any]:
        return list_global_activity(self._engine, user_id, **kwargs)

    def get_activity_event(self, user_id: str, event_id: str) -> dict[str, Any] | None:
        return get_activity_event(self._engine, user_id, event_id)

    def list_attempts_for_backtest(self, user_id: str, *, days: int = 30, limit: int = 5000) -> list[dict[str, Any]]:
        return list_attempts_for_backtest(self._engine, user_id, days=days, limit=limit)

    def record_activity_exported(
        self,
        user_id: str,
        *,
        export_id: str,
        filters: Mapping[str, Any],
        row_count: int,
    ) -> str:
        return record_activity_exported(
            self._engine,
            user_id,
            export_id=export_id,
            filters=filters,
            row_count=row_count,
        )


__all__ = [
    "GLOBAL_ACTIVITY_EVENT_TYPES",
    "PostgresToolActivitySink",
    "get_activity_event",
    "list_attempts_for_backtest",
    "list_global_activity",
    "record_activity_exported",
]
