"""End-of-turn wait for background work: subagents and this turn's background jobs, together.

When the model answers while a job it started is still running (a 400 s TTS render that outgrew one
tool call, say), the turn does not end on a promise. It waits, the way it already waits for background
subagents, and hands the model how the job ended so the model can finish the work.
Servers and watchers are never waited for: they are meant to outlive the turn.
"""
from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any, Callable

from . import subagent_bridge
from .background_agents import BACKGROUND_AGENTS, format_subagent_notifications

PROCESS_POLL_SECONDS = 0.25
# Explicit `background=True` processes have no watchdog timeout; bound end-of-turn waits so an
# unrecognized interactive/daemon process can never stall a turn until TURN_DEADLINE.
EXPLICIT_BG_PROCESS_WAIT_SECONDS = 30.0
# Auto-backgrounded foreground commands carry a watchdog (<= 600s); add brief grace for exit delivery.
AUTO_BG_PROCESS_WAIT_SECONDS = 605.0
# Reserve headroom before TURN_DEADLINE so process-only waits complete cleanly instead of failing.
PROCESS_ONLY_DEADLINE_HEADROOM_SECONDS = 15.0


def awaited_processes(toolset: Any) -> list[dict[str, Any]]:
    probe = getattr(toolset, "awaited_background_processes", None)
    if not callable(probe):
        return []
    try:
        return list(probe())
    except Exception:  # noqa: BLE001 - a broken probe never holds a turn open
        return []


def _process_finished(toolset: Any) -> bool:
    probe = getattr(toolset, "has_finished_background_process", None)
    try:
        return bool(callable(probe) and probe())
    except Exception:  # noqa: BLE001
        return False


def has_pending_awaited_processes(toolset: Any) -> bool:
    """Whether this turn has synchronous awaited shell jobs still running or newly finished."""
    return bool(awaited_processes(toolset)) or _process_finished(toolset)


def has_pending_background_work(conversation_id: str, toolset: Any, *, since_monotonic: float | None) -> bool:
    """Something the turn should wait for or report before it ends."""
    if conversation_id and (
        BACKGROUND_AGENTS.running(conversation_id)
        or BACKGROUND_AGENTS.has_unnotified(conversation_id, since_monotonic=since_monotonic)
    ):
        return True
    return has_pending_awaited_processes(toolset)


def waiting_labels(conversation_id: str, toolset: Any) -> list[str]:
    names = [entry.name for entry in BACKGROUND_AGENTS.running(conversation_id)] if conversation_id else []
    names += [f"processo {row['pid']} ({row['label']})" if row.get("label") else f"processo {row['pid']}" for row in awaited_processes(toolset)]
    return names


def background_wait_timeout(
    conversation_id: str,
    toolset: Any,
    *,
    remaining_deadline_seconds: float,
) -> float:
    """Compute a safe end-of-turn wait timeout that never stalls a turn on shell processes until TURN_DEADLINE."""
    remaining = max(0.0, float(remaining_deadline_seconds))
    if conversation_id and BACKGROUND_AGENTS.running(conversation_id):
        return max(0.1, remaining)
    headroom = min(PROCESS_ONLY_DEADLINE_HEADROOM_SECONDS, remaining * 0.25)
    safe_remaining = max(0.0, remaining - headroom)
    procs = awaited_processes(toolset)
    if not procs:
        return max(0.1, min(safe_remaining, EXPLICIT_BG_PROCESS_WAIT_SECONDS))
    cap = (
        EXPLICIT_BG_PROCESS_WAIT_SECONDS
        if all(not row.get("auto_backgrounded") for row in procs)
        else AUTO_BG_PROCESS_WAIT_SECONDS
    )
    return min(safe_remaining, cap)


def has_queued_conversation_turn(store: Any, turn: Mapping[str, Any]) -> bool:
    """Return True when another turn is queued for the same conversation in ``conversation_turns``."""
    if store is None or not isinstance(turn, Mapping):
        return False
    checker = getattr(store, "has_queued_turns", None)
    if callable(checker):
        try:
            result = checker(turn)
        except Exception:  # noqa: BLE001
            return False
        if isinstance(result, bool):
            return result
    conv_id = str(turn.get("conversation_id") or "").strip()
    turn_id = str(turn.get("turn_id") or "").strip()
    if not conv_id:
        return False
    inner = getattr(store, "_store", store)
    engine = getattr(inner, "_engine", None)
    if engine is None:
        return False
    try:
        from sqlalchemy import func, select
        from sqlalchemy.engine import Engine
        from agentos.persistence.postgres.schema import conversation_turns

        if not isinstance(engine, Engine):
            return False
        conditions = [
            conversation_turns.c.conversation_id == conv_id,
            conversation_turns.c.state == "queued",
        ]
        if turn_id:
            conditions.append(conversation_turns.c.turn_id != turn_id)
        with engine.connect() as conn:
            queued = int(
                conn.execute(
                    select(func.count()).select_from(conversation_turns).where(*conditions)
                ).scalar()
                or 0
            )
        return queued > 0
    except Exception:  # noqa: BLE001
        return False


def should_wake_for_queued_turn(conversation_id: str, store: Any, turn: Mapping[str, Any]) -> bool:
    """Wake a process-only post-reply wait immediately when another turn is queued in the conversation."""
    if conversation_id and BACKGROUND_AGENTS.running(conversation_id):
        return False
    return has_queued_conversation_turn(store, turn)


def wait_for_background_work(
    conversation_id: str,
    toolset: Any,
    *,
    timeout: float,
    cancelled: Callable[[], bool],
    extra_wake: Callable[[], bool] | None = None,
) -> None:
    """Return when a subagent or awaited job finishes, on cancel or a queued message, or at the deadline."""
    with subagent_bridge.waiting(str(conversation_id or "")):
        _wait_for_background_work(conversation_id, toolset, timeout=timeout, cancelled=cancelled, extra_wake=extra_wake)


def _wait_for_background_work(
    conversation_id: str,
    toolset: Any,
    *,
    timeout: float,
    cancelled: Callable[[], bool],
    extra_wake: Callable[[], bool] | None,
) -> None:
    effective_timeout = max(0.0, float(timeout))
    if not (conversation_id and BACKGROUND_AGENTS.running(conversation_id)):
        procs = awaited_processes(toolset)
        if procs:
            cap = (
                EXPLICIT_BG_PROCESS_WAIT_SECONDS
                if all(not row.get("auto_backgrounded") for row in procs)
                else AUTO_BG_PROCESS_WAIT_SECONDS
            )
            effective_timeout = min(effective_timeout, cap)
    deadline = time.monotonic() + effective_timeout

    def wake() -> bool:
        return (
            bool(extra_wake is not None and extra_wake())
            or bool(conversation_id and BACKGROUND_AGENTS.is_release_requested(conversation_id))
            or _process_finished(toolset)
        )

    while True:
        if cancelled() or wake():
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        if conversation_id and BACKGROUND_AGENTS.running(conversation_id):
            # Returns when an agent finishes, on cancel, or as soon as wake() (a job ended) is true.
            BACKGROUND_AGENTS.wait_any(conversation_id, timeout=remaining, cancelled=cancelled, extra_wake=wake)
            return
        if not awaited_processes(toolset):
            return
        time.sleep(min(PROCESS_POLL_SECONDS, remaining))


def take_background_notifications(conversation_id: str, toolset: Any, *, since_monotonic: float | None) -> str:
    """What finished, for the model: subagent reports first, then the jobs, then what is still running."""
    parts: list[str] = []
    if conversation_id:
        unnotified = BACKGROUND_AGENTS.take_unnotified(conversation_id, since_monotonic=since_monotonic)
        body = format_subagent_notifications(unnotified, still_running=BACKGROUND_AGENTS.running(conversation_id))
        if body:
            parts.append(body)
    take = getattr(toolset, "take_finished_process_notices", None)
    if callable(take):
        try:
            notices = str(take() or "").strip()
        except Exception:  # noqa: BLE001
            notices = ""
        if notices:
            parts.append(notices)
    if parts:
        still = awaited_processes(toolset)
        if still:
            parts.append(
                "Still running in the background: "
                + ", ".join(f"pid {row['pid']} ({row['label']})" for row in still)
                + ". Wait for it with read_process_output(pid=..., block=true) or end your answer to keep waiting."
            )
    return "\n\n".join(parts)
