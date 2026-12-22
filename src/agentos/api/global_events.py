"""High-water-cursor global SSE event queries for GET /v1/events/global (Etapa 3.20 / R-72).

All queries operate strictly on indexed user-scoped high-water cursors:
- ``last_activity_id`` on ``conversation_activity_events.id`` (PK + ``user_id``)
- ``last_schedule_updated_at`` on ``scheduled_chat_tasks.updated_at`` (``ix_scheduled_chat_user``)
- ``last_lint_report_id`` on ``instruction_lint_reports.id`` (PK + ``user_id``)
- ``last_pulse_event_id`` on ``pulse_events.id`` (PK + ``user_id``)
- ``last_theme_revision`` on ``user_theme_state.revision`` (PK ``user_id``)

This guarantees zero full-table scans on SQLite or PostgreSQL and strict
per-user isolation.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import json
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from agentos.persistence.postgres.schema import (
    conversation_activity_events,
    instruction_lint_reports,
    pulse_events,
    scheduled_chat_tasks,
    user_theme_state,
)

_APPROVAL_EVENT_TYPES = frozenset({
    "tool.permission.requested",
    "tool.permission_required",
    "tool.approval.requested",
    "plan.approval.requested",
    "code_mode.plan_ready",
    "workspace.trust.requested",
    "workspace.trust_required",
    "mcp.approval.requested",
    "mcp.approval_required",
    "plugin.approval.requested",
    "plugin.approval_required",
    "browser.handoff.requested",
    "browser.handoff_required",
    "user.question.requested",
    "user.question_required",
    "user.question_asked",
})

_NOTIFICATION_EVENT_TYPES = frozenset({
    "notification.pushed",
    "friend.delivery",
    "turn.completed",
    "turn.failed",
    "turn.cancelled",
    "code.session.completed",
})

# High-frequency per-conversation streaming/tool events that belong exclusively to the
# conversation-scoped SSE stream (/v1/conversations/{id}/events), not the global shell SSE.
# Filtering them out prevents refresh storms across OrinActivityCenter while advancing the
# high-water cursor past them in O(log N) via ix_conversation_activity_user_id_cursor.
_GLOBAL_NOISY_EVENT_TYPES = frozenset({
    "assistant.delta",
    "agent.thought_delta",
    "agent.progress",
    "tool.requested",
    "tool.started",
    "tool.progressed",
    "tool.finished",
    "tool.completed",
    "tool.failed",
    "context.updated",
    "context.compacted",
    "artifact.created",
    "code_mode.stage_changed",
    "code_mode.validation_started",
    "code_mode.validation_finished",
    "speak.block_started",
    "speak.delta",
    "speak.chunk_ready",
    "speak.filler_triggered",
    "speak.interrupted",
    "speak.finished",
})


@dataclass
class GlobalEventCursors:
    last_activity_id: int = 0
    last_schedule_updated_at: datetime | None = None
    last_lint_report_id: int = 0
    last_pulse_event_id: int = 0
    last_theme_revision: int = 0


def initial_global_cursors(
    engine: Engine,
    user_id: str,
    *,
    last_activity_id: int | None = None,
    last_schedule_updated_at: datetime | None = None,
    last_lint_report_id: int | None = None,
    last_pulse_event_id: int | None = None,
    last_theme_revision: int | None = None,
) -> GlobalEventCursors:
    """Resolve starting high-water cursors for ``user_id`` without scanning full tables."""
    with engine.connect() as conn:
        if last_activity_id is None:
            row = conn.execute(
                select(func.max(conversation_activity_events.c.id)).where(
                    conversation_activity_events.c.user_id == user_id
                )
            ).scalar()
            act_id = int(row or 0)
        else:
            act_id = max(0, int(last_activity_id))

        if last_schedule_updated_at is None:
            sched_ts = conn.execute(
                select(func.max(scheduled_chat_tasks.c.updated_at)).where(
                    scheduled_chat_tasks.c.user_id == user_id
                )
            ).scalar()
        else:
            sched_ts = last_schedule_updated_at

        if last_lint_report_id is None:
            lint_row = conn.execute(
                select(func.max(instruction_lint_reports.c.id)).where(
                    instruction_lint_reports.c.user_id == user_id
                )
            ).scalar()
            lint_id = int(lint_row or 0)
        else:
            lint_id = max(0, int(last_lint_report_id))

        if last_pulse_event_id is None:
            pulse_row = conn.execute(
                select(func.max(pulse_events.c.id)).where(
                    pulse_events.c.user_id == user_id
                )
            ).scalar()
            pulse_ev_id = int(pulse_row or 0)
        else:
            pulse_ev_id = max(0, int(last_pulse_event_id))

        if last_theme_revision is None:
            theme_row = conn.execute(
                select(user_theme_state.c.revision).where(
                    user_theme_state.c.user_id == user_id
                )
            ).scalar()
            theme_rev = int(theme_row or 0)
        else:
            theme_rev = max(0, int(last_theme_revision))

    return GlobalEventCursors(
        last_activity_id=act_id,
        last_schedule_updated_at=_aware_or_none(sched_ts),
        last_lint_report_id=lint_id,
        last_pulse_event_id=pulse_ev_id,
        last_theme_revision=theme_rev,
    )


def _aware_or_none(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    return None


def _iso(value: Any) -> str | None:
    dt = _aware_or_none(value)
    return dt.isoformat() if dt is not None else None


def _classify_activity_event(event_type: str) -> str:
    lowered = event_type.strip().lower()
    if (
        lowered in _APPROVAL_EVENT_TYPES
        or "approval" in lowered
        or "permission" in lowered
        or "trust_required" in lowered
        or "plan_ready" in lowered
        or "handoff_required" in lowered
        or "question_required" in lowered
        or "question_asked" in lowered
    ):
        return "approval.pending"
    if lowered in _NOTIFICATION_EVENT_TYPES:
        return "notification.pushed"
    if lowered.startswith("execution."):
        return "execution.event"
    return "activity.updated"


def poll_global_events_batch(
    engine: Engine,
    user_id: str,
    cursors: GlobalEventCursors,
    *,
    activity_limit: int = 50,
    schedule_limit: int = 25,
    lint_limit: int = 10,
    pulse_limit: int = 100,
) -> list[dict[str, Any]]:
    """Fetch new user-scoped global events strictly beyond the high-water cursors."""
    emitted: list[dict[str, Any]] = []
    effective_activity_limit = max(1, min(activity_limit, 200))
    with engine.connect() as conn:
        # 1. Indexed high-water query on conversation_activity_events (user_id, id).
        # First check MAX(id) in O(log N) so idle/noisy-only bursts advance the cursor without
        # re-scanning or broadcasting per-token/per-tool streaming chatter globally.
        latest_act_id = conn.execute(
            select(func.max(conversation_activity_events.c.id)).where(
                conversation_activity_events.c.user_id == user_id
            )
        ).scalar()
        max_act_id = int(latest_act_id or 0)
        if max_act_id > cursors.last_activity_id:
            act_rows = conn.execute(
                select(
                    conversation_activity_events.c.id,
                    conversation_activity_events.c.event_id,
                    conversation_activity_events.c.conversation_id,
                    conversation_activity_events.c.execution_id,
                    conversation_activity_events.c.event_type,
                    conversation_activity_events.c.summary,
                    conversation_activity_events.c.created_at,
                )
                .where(
                    conversation_activity_events.c.user_id == user_id,
                    conversation_activity_events.c.id > cursors.last_activity_id,
                    conversation_activity_events.c.id <= max_act_id,
                    conversation_activity_events.c.event_type.notin_(_GLOBAL_NOISY_EVENT_TYPES),
                )
                .order_by(conversation_activity_events.c.id.asc())
                .limit(effective_activity_limit)
            ).mappings().all()

            for row in act_rows:
                row_id = int(row["id"])
                if row_id > cursors.last_activity_id:
                    cursors.last_activity_id = row_id
                ev_type = str(row["event_type"] or "")
                sse_event = _classify_activity_event(ev_type)
                emitted.append({
                    "id": f"act:{row_id}",
                    "event": sse_event,
                    "data": {
                        "kind": sse_event,
                        "activity_id": row_id,
                        "event_id": str(row["event_id"] or ""),
                        "conversation_id": str(row["conversation_id"] or ""),
                        "execution_id": str(row["execution_id"] or ""),
                        "event_type": ev_type,
                        "summary": str(row["summary"] or ""),
                        "created_at": _iso(row["created_at"]),
                    },
                })
            if len(act_rows) < effective_activity_limit and max_act_id > cursors.last_activity_id:
                cursors.last_activity_id = max_act_id

        # 2. Indexed high-water query on scheduled_chat_tasks.updated_at (user-scoped)
        sched_stmt = (
            select(
                scheduled_chat_tasks.c.task_id,
                scheduled_chat_tasks.c.schedule_id,
                scheduled_chat_tasks.c.conversation_id,
                scheduled_chat_tasks.c.project_id,
                scheduled_chat_tasks.c.updated_at,
            )
            .where(scheduled_chat_tasks.c.user_id == user_id)
            .order_by(scheduled_chat_tasks.c.updated_at.asc())
            .limit(max(1, min(schedule_limit, 100)))
        )
        if cursors.last_schedule_updated_at is not None:
            sched_stmt = sched_stmt.where(
                scheduled_chat_tasks.c.updated_at > cursors.last_schedule_updated_at
            )
        sched_rows = conn.execute(sched_stmt).mappings().all()
        for row in sched_rows:
            row_ts = _aware_or_none(row["updated_at"])
            if row_ts is not None and (
                cursors.last_schedule_updated_at is None
                or row_ts > cursors.last_schedule_updated_at
            ):
                cursors.last_schedule_updated_at = row_ts
            emitted.append({
                "id": f"sched:{row['task_id']}:{_iso(row_ts) or ''}",
                "event": "schedule.alert",
                "data": {
                    "kind": "schedule.alert",
                    "task_id": str(row["task_id"] or ""),
                    "schedule_id": str(row["schedule_id"] or ""),
                    "conversation_id": row["conversation_id"],
                    "project_id": row["project_id"],
                    "updated_at": _iso(row_ts),
                },
            })

        # 3. Indexed high-water query on instruction_lint_reports.id (user-scoped)
        lint_rows = conn.execute(
            select(
                instruction_lint_reports.c.id,
                instruction_lint_reports.c.workspace_key,
                instruction_lint_reports.c.contradiction_count,
                instruction_lint_reports.c.created_at,
            )
            .where(
                instruction_lint_reports.c.user_id == user_id,
                instruction_lint_reports.c.id > cursors.last_lint_report_id,
            )
            .order_by(instruction_lint_reports.c.id.asc())
            .limit(max(1, min(lint_limit, 50)))
        ).mappings().all()
        for row in lint_rows:
            lint_id = int(row["id"])
            if lint_id > cursors.last_lint_report_id:
                cursors.last_lint_report_id = lint_id
            emitted.append({
                "id": f"lint:{lint_id}",
                "event": "notification.pushed",
                "data": {
                    "kind": "instruction_lint",
                    "lint_report_id": lint_id,
                    "workspace_key": str(row["workspace_key"] or ""),
                    "contradiction_count": int(row["contradiction_count"] or 0),
                    "created_at": _iso(row["created_at"]),
                },
            })

        # 4. Indexed high-water query on pulse_events.id (user-scoped; exclude internal audit/queue events)
        pulse_rows = conn.execute(
            select(
                pulse_events.c.id,
                pulse_events.c.pulse_id,
                pulse_events.c.event_type,
                pulse_events.c.payload_json,
                pulse_events.c.created_at,
            )
            .where(
                pulse_events.c.user_id == user_id,
                pulse_events.c.id > cursors.last_pulse_event_id,
                pulse_events.c.event_type.notin_(("pulse.cycle.skipped", "pulse.task.finished")),
            )
            .order_by(pulse_events.c.id.asc())
            .limit(max(1, min(pulse_limit, 100)))
        ).mappings().all()
        for row in pulse_rows:
            pulse_ev_id = int(row["id"])
            if pulse_ev_id > cursors.last_pulse_event_id:
                cursors.last_pulse_event_id = pulse_ev_id
            ev_type = str(row["event_type"] or "pulse.status.changed")
            raw_payload = row.get("payload_json")
            payload_data: dict[str, Any] = {}
            if isinstance(raw_payload, dict):
                payload_data = dict(raw_payload)
            elif isinstance(raw_payload, str) and raw_payload.strip():
                try:
                    loaded = json.loads(raw_payload)
                    if isinstance(loaded, dict):
                        payload_data = loaded
                except ValueError:
                    payload_data = {}
            emitted.append({
                "id": f"pulse:{pulse_ev_id}",
                "event": ev_type,
                "data": {
                    "kind": ev_type,
                    "pulse_event_id": pulse_ev_id,
                    "pulse_id": str(row["pulse_id"] or ""),
                    "event_type": ev_type,
                    "payload": payload_data,
                    "created_at": _iso(row["created_at"]),
                },
            })

        # 5. Primary-key point lookup on user_theme_state.revision (user-scoped)
        theme_rev_row = conn.execute(
            select(user_theme_state.c.revision).where(
                user_theme_state.c.user_id == user_id
            )
        ).scalar()
        current_theme_rev = int(theme_rev_row or 0)
        if current_theme_rev > cursors.last_theme_revision:
            cursors.last_theme_revision = current_theme_rev
            emitted.append({
                "id": f"theme:{current_theme_rev}",
                "event": "theme.changed",
                "data": {
                    "revision": current_theme_rev,
                },
            })

    return emitted
