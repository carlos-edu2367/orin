"""Classification of internal system/wakeup prompts stored as ``role='user'`` rows.

Wakeups (supervised-session wakeups, ``ScheduleWakeup`` turns, process-exit wakeups,
monitor wakes, and internal pulse/subagent triggers) are persisted as ``user`` messages
so the LLM runtime sees them in prompt history. They are *not* messages typed by the
human user and must be flagged ``internal=True`` when serialized so Web/Desktop/Mobile
UIs never render them as human user bubbles.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Connection

from agentos.persistence.postgres.schema import schedules

INTERNAL_SCHEDULE_SOURCES = frozenset({"wakeup", "monitor", "subagent"})
INTERNAL_INITIATOR_KINDS = frozenset({"pulse", "subagent"})

_INTERNAL_SYSTEM_PREFIXES = (
    "[sistema ·",
    "[sistema:",
    "[sistema]",
    "[system ·",
    "[system:",
    "[system]",
    "[wakeup",
    "[internal",
    "[background process ",
    "[pulse initiative dispatch",
    "[contexto anterior da conversa]",
    "<system-reminder>",
    "esta é uma execução agendada acontecendo agora.",
)

# Idempotency keys of turns an agent starts in another session with its own tools (agentic/tools/orin). They are
# stored with ``initiator_kind="person"``, but the text was written by the agent.
# A Pulse suggestion sent to run (pulse/orchestrator.py), whether the person approved it or the Pulse started it.
PULSE_DISPATCH_KEY_PREFIX = "pulse-init:"
AGENT_DISPATCH_KEY_PREFIXES = (
    "friend:", "sess_start_", "sess_msg_", "sess_plan_", "sess_ans_", "code_start_", "code_decision_",
    PULSE_DISPATCH_KEY_PREFIX,
)

_INTERNAL_BRACKET_RE = re.compile(
    r"^\[\s*(?:sistema|system)\s*[·:\-—|]",
    re.IGNORECASE,
)


def is_internal_system_user_message(
    role: object,
    content: object,
    *,
    schedule_source: str | None = None,
    initiator_kind: str | None = None,
) -> bool:
    """Return True when a ``role='user'`` message is an internal system/wakeup injection."""
    if str(role or "").strip().lower() != "user":
        return False

    norm_source = str(schedule_source or "").strip().lower()
    if norm_source in INTERNAL_SCHEDULE_SOURCES:
        return True

    norm_initiator = str(initiator_kind or "").strip().lower()
    if norm_initiator in INTERNAL_INITIATOR_KINDS:
        return True

    text = str(content or "").lstrip()
    if not text:
        return False
    lowered = text.lower()
    if any(lowered.startswith(prefix) for prefix in _INTERNAL_SYSTEM_PREFIXES):
        return True
    if _INTERNAL_BRACKET_RE.match(text):
        return True
    return False


def load_schedule_sources_by_id(
    connection: Connection,
    turns: Sequence[Mapping[str, Any]],
) -> dict[str, str]:
    """Batch-resolve ``schedule_id -> rule.source`` for scheduled turns."""
    schedule_ids = sorted(
        {
            str(t["scheduled_by_schedule_id"])
            for t in turns
            if t.get("scheduled_by_schedule_id")
        }
    )
    if not schedule_ids:
        return {}
    rows = connection.execute(
        select(schedules.c.schedule_id, schedules.c.rule).where(
            schedules.c.schedule_id.in_(schedule_ids)
        )
    ).mappings().all()
    out: dict[str, str] = {}
    for row in rows:
        rule = row.get("rule")
        source = str(rule.get("source") or "user") if isinstance(rule, Mapping) else "user"
        out[str(row["schedule_id"])] = source
    return out


__all__ = [
    "AGENT_DISPATCH_KEY_PREFIXES",
    "PULSE_DISPATCH_KEY_PREFIX",
    "INTERNAL_INITIATOR_KINDS",
    "INTERNAL_SCHEDULE_SOURCES",
    "is_internal_system_user_message",
    "load_schedule_sources_by_id",
]
