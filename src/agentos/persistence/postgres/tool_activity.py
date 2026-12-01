"""Durable sink for ``tool_runtime.ToolOutboxEntry`` (frontend Fase B.2).

``ToolRuntimeService.outbox`` is (and stays) an in-process list; this sink is
the optional, additive durability path (``ToolRuntimeService(..., sink=...)``,
see ``agentos.tool_runtime.runtime``) that writes every entry to
``tool_activity_events`` so a Tool fact survives past the process that ran
the invocation. There is deliberately no idempotency dedup here: the
in-memory outbox it mirrors has none either (each ``_entry()`` call is one
``list.append``), so a duplicate write is not a contract this sink needs to
prevent — ``event_id`` only needs to be unique per row, not stable across
retries.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Mapping
from uuid import uuid4

from sqlalchemy import insert
from sqlalchemy.engine import Engine

from agentos.redaction import redact_value
from agentos.tool_runtime.models import ToolOutboxEntry

from .schema import tool_activity_events


class PostgresToolActivitySink:
    """Production sink adapter satisfying ``Callable[[ToolOutboxEntry], None]``."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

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


__all__ = ["PostgresToolActivitySink"]
