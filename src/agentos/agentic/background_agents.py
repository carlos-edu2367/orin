"""Per-conversation registry of background subagents (T3).

Survives across turns within the same Orin process so the leader can wait for
background subagents in the same turn (T4), receive a continuation turn when one
finishes after the turn closed (T5), or inspect its result in a later turn via
``check_subagent`` even after the originating ``TurnSession`` has closed.
"""
from __future__ import annotations

from collections.abc import Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
import logging
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Literal
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.engine import Engine

from agentos.persistence.postgres.schema import agent_runs, conversation_agents, conversations

from . import subagent_bridge

logger = logging.getLogger("agentos.agentic.background_agents")

BackgroundAgentStatus = Literal["running", "stalled", "interrupted", "completed", "failed", "stopped"]

POLL_WAIT_SECONDS = 0.2


def extract_report_summary(text: str) -> str:
    """First useful non-empty line of a subagent report, capped at 300 characters."""
    for raw_line in str(text or "").splitlines():
        cleaned = raw_line.strip().lstrip("#").strip()
        if not cleaned:
            continue
        if re.fullmatch(r"[\w ._-]+ reported:", cleaned, flags=re.IGNORECASE):
            continue
        return cleaned[:300]
    return ""


def _escape_attr(value: str) -> str:
    return (
        str(value or "")
        .replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def format_subagent_notifications(
    finished: Sequence[BackgroundAgentEntry],
    *,
    still_running: Sequence[BackgroundAgentEntry] = (),
) -> str:
    blocks: list[str] = []
    for entry in finished:
        summary_line = (entry.summary or f"Status: {entry.status}").replace(
            "</subagent-finished>", "<\\/subagent-finished>"
        )
        aid = _escape_attr(entry.agent_id)
        name = _escape_attr(entry.name)
        status = _escape_attr(entry.status)
        blocks.append(
            f'<subagent-finished agent_id="{aid}" name="{name}" status="{status}">'
            f"{summary_line}\nRelatório: {entry.output_file}</subagent-finished>"
        )
    if still_running:
        names = ", ".join(f"{e.name} ({e.agent_id})" for e in still_running)
        blocks.append(f"Subagents still running in the background: {names}.")
    return "\n\n".join(blocks)


def format_subagent_health_alert(
    entry: BackgroundAgentEntry,
    *,
    kind: str,
    idle_seconds: float,
    current_tool: str | None = None,
    tool_calls: int = 0,
    reason: str = "",
) -> str:
    """Format a structured health alert XML block to wake the main agent immediately."""
    aid = _escape_attr(entry.agent_id)
    name = _escape_attr(entry.name or entry.agent_id)
    kind_attr = _escape_attr(kind or "stalled")
    idle_attr = _escape_attr(str(int(round(max(0.0, float(idle_seconds))))))
    tool_attr = _escape_attr(current_tool or "")
    calls_attr = _escape_attr(str(max(0, int(tool_calls))))
    safe_reason = (
        str(reason or f"Alerta de saúde ({kind}) para o subagente {entry.name or entry.agent_id}.")
        .replace("</subagent-health-alert>", "<\\/subagent-health-alert>")
    )
    guidance = (
        f'Inspecione com check_subagent(agent_id="{entry.agent_id}"), '
        f"envie orientação com send_message, pare e retome com "
        f'run_subagent(agent_id="{entry.agent_id}", ...), ou informe a pessoa sobre o ocorrido.'
    )
    return (
        f'<subagent-health-alert agent_id="{aid}" name="{name}" kind="{kind_attr}" '
        f'idle_seconds="{idle_attr}" current_tool="{tool_attr}" tool_calls="{calls_attr}">'
        f"\n{safe_reason}\n{guidance}\n</subagent-health-alert>"
    )


def _normalize_status(status: str) -> BackgroundAgentStatus:
    raw = str(status or "").strip().lower()
    if raw in {"completed", "succeeded", "success", "idle"}:
        return "completed"
    if raw in {"stopped", "cancelled", "canceled"}:
        return "stopped"
    if raw == "running":
        return "running"
    if raw == "stalled":
        return "stalled"
    if raw == "interrupted":
        return "interrupted"
    return "failed"


@dataclass
class BackgroundAgentEntry:
    agent_id: str
    conversation_id: str
    name: str
    output_file: str
    status: BackgroundAgentStatus
    started_at: float
    finished_at: float | None
    summary: str
    cancel: threading.Event
    future: Future | None
    notified: bool = False
    callback_fired: bool = field(default=False, repr=False)
    run_id: str = field(default_factory=lambda: uuid4().hex[:12], repr=False)
    worktree_path: str | None = None
    # Whether it started with the person's authority (its parent had it and it is no pipeline step): its wake turn
    # inherits the authority only then (permissions/wake_origin.py).
    person_authority: bool = field(default=False, repr=False)
    last_activity_at: float = -1.0
    watchdog_alert_count: int = 0
    last_watchdog_alert_at: float | None = None

    def __post_init__(self) -> None:
        if self.last_activity_at < 0.0:
            self.last_activity_at = float(self.started_at)


class BackgroundAgentRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._by_conv: dict[str, dict[str, BackgroundAgentEntry]] = {}
        self._by_id: dict[str, BackgroundAgentEntry] = {}
        self._callbacks: dict[str, list[Callable[[BackgroundAgentEntry], None]]] = {}
        self._health_callbacks: dict[str, list[Callable[[BackgroundAgentEntry, dict[str, Any]], None]]] = {}
        self._activity_recorders: dict[str, Callable[[str, str, dict[str, Any]], None]] = {}
        self._release_requested: set[str] = set()
        self._active_waiters: dict[str, int] = {}
        self._active_turns: dict[str, int] = {}
        self._histories: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self._executors: dict[str, ThreadPoolExecutor] = {}
        self._progress_trackers: dict[str, Any] = {}
        self._pulse_engine: Engine | None = None
        # Conversations whose last answer waits for the person: reports stay unnotified until their next turn.
        self._held_for_person: set[str] = set()

    def hold_for_person(self, conversation_id: str, *, held: bool = True) -> None:
        """The turn ended on a question: normal completions wait for the next turn, while failures still alert immediately.

        ``held=False`` undoes it when the turn went on (a hook, a check) and then ended without needing the person.
        """
        conv_id = str(conversation_id or "")
        if not conv_id:
            return
        with self._cond:
            if held:
                self._held_for_person.add(conv_id)
            else:
                self._held_for_person.discard(conv_id)

    def held_for_person(self, conversation_id: str) -> bool:
        with self._cond:
            return str(conversation_id or "") in self._held_for_person

    def set_pulse_engine(self, engine: Engine | None) -> None:
        """Register the DB engine so finished background subagents can emit ``pulse.task.finished``."""
        with self._lock:
            self._pulse_engine = engine

    def get_or_create_progress_tracker(self, conversation_id: str, factory: Callable[[], Any]) -> Any:
        """Share a live ``ProgressTracker`` across turns for the same ``conversation_id`` (RT-B-06)."""
        conv_key = str(conversation_id or "").strip()
        if not conv_key:
            return factory()
        with self._lock:
            existing = self._progress_trackers.get(conv_key)
            if existing is not None:
                return existing
            created = factory()
            self._progress_trackers[conv_key] = created
            return created

    def get_progress_tracker(self, conversation_id: str) -> Any | None:
        conv_key = str(conversation_id or "").strip()
        if not conv_key:
            return None
        with self._lock:
            return self._progress_trackers.get(conv_key)

    def executor_for(self, conversation_id: str, *, max_workers: int = 32) -> ThreadPoolExecutor:
        conv_key = str(conversation_id or "_default")
        with self._lock:
            pool = self._executors.get(conv_key)
            if pool is None or getattr(pool, "_shutdown", False):
                pool = ThreadPoolExecutor(
                    max_workers=max(4, int(max_workers)),
                    thread_name_prefix=f"orin-bg-{conv_key[:12]}",
                )
                self._executors[conv_key] = pool
            return pool

    def submit_for(
        self,
        conversation_id: str,
        fn: Callable[..., Any],
        /,
        *args: Any,
        max_workers: int = 32,
        **kwargs: Any,
    ) -> tuple[ThreadPoolExecutor, Future]:
        conv_key = str(conversation_id or "_default")
        with self._lock:
            pool = self._executors.get(conv_key)
            if pool is None or getattr(pool, "_shutdown", False):
                pool = ThreadPoolExecutor(
                    max_workers=max(4, int(max_workers)),
                    thread_name_prefix=f"orin-bg-{conv_key[:12]}",
                )
                self._executors[conv_key] = pool
            return pool, pool.submit(fn, *args, **kwargs)

    def begin_turn(self, conversation_id: str) -> None:
        conv_id = str(conversation_id or "")
        if not conv_id:
            return
        with self._cond:
            self._active_turns[conv_id] = self._active_turns.get(conv_id, 0) + 1
            self._callbacks.pop(conv_id, None)
            self._held_for_person.discard(conv_id)
            self._release_requested.discard(conv_id)

    def _maybe_retire_executor_locked(self, conv_id: str) -> ThreadPoolExecutor | None:
        if not conv_id:
            return None
        if self._active_turns.get(conv_id, 0) > 0:
            return None
        conv_map = self._by_conv.get(conv_id)
        if conv_map and any(entry.status in {"running", "stalled"} for entry in conv_map.values()):
            return None
        return self._executors.pop(conv_id, None)

    def end_turn(self, conversation_id: str) -> None:
        conv_id = str(conversation_id or "")
        if not conv_id:
            return
        retired: ThreadPoolExecutor | None = None
        with self._cond:
            cur = self._active_turns.get(conv_id, 0)
            if cur <= 1:
                self._active_turns.pop(conv_id, None)
                retired = self._maybe_retire_executor_locked(conv_id)
            else:
                self._active_turns[conv_id] = cur - 1
        if retired is not None:
            retired.shutdown(wait=False)

    def remove_conversation(self, conversation_id: str) -> None:
        conv_id = str(conversation_id or "")
        if not conv_id:
            return
        self.cancel_conversation(conv_id)
        retired: ThreadPoolExecutor | None = None
        with self._cond:
            self._active_turns.pop(conv_id, None)
            self._held_for_person.discard(conv_id)
            self._callbacks.pop(conv_id, None)
            self._health_callbacks.pop(conv_id, None)
            self._activity_recorders.pop(conv_id, None)
            self._release_requested.discard(conv_id)
            self._active_waiters.pop(conv_id, None)
            entries = self._by_conv.pop(conv_id, {})
            for aid in entries:
                self._by_id.pop(aid, None)
                self._histories.pop((conv_id, aid), None)
            retired = self._executors.pop(conv_id, None)
        if retired is not None:
            retired.shutdown(wait=False)

    def turn_active(self, conversation_id: str) -> bool:
        """Whether a leader turn of this conversation is running now (between begin_turn and end_turn)."""
        with self._cond:
            return self._active_turns.get(str(conversation_id or ""), 0) > 0

    def save_history(self, conversation_id: str, agent_id: str, history: list[dict[str, Any]]) -> None:
        conv_id = str(conversation_id or "")
        clean_id = str(agent_id or "")
        if not conv_id or not clean_id:
            return
        with self._lock:
            self._histories[(conv_id, clean_id)] = [dict(item) for item in history]

    def get_history(self, conversation_id: str, agent_id: str) -> list[dict[str, Any]] | None:
        conv_id = str(conversation_id or "")
        clean_id = str(agent_id or "")
        if not conv_id or not clean_id:
            return None
        with self._lock:
            saved = self._histories.get((conv_id, clean_id))
            return [dict(item) for item in saved] if saved else None

    def register(self, entry: BackgroundAgentEntry) -> None:
        conv_id = str(entry.conversation_id or "")
        agent_id = str(entry.agent_id or "")
        if not conv_id or not agent_id:
            return
        if entry.last_activity_at < 0.0:
            entry.last_activity_at = float(entry.started_at)
        should_start_watchdog = False
        with self._cond:
            self._by_conv.setdefault(conv_id, {})[agent_id] = entry
            self._by_id[agent_id] = entry
            should_start_watchdog = self is BACKGROUND_AGENTS and entry.status in {"running", "stalled"}
            self._cond.notify_all()
        if should_start_watchdog:
            try:
                from .background_watchdog import ensure_watchdog_started

                ensure_watchdog_started()
            except Exception:  # noqa: BLE001
                logger.debug("could not start background agent watchdog", exc_info=True)

    def touch_activity(
        self,
        conversation_id: str,
        agent_id: str,
        *,
        now_monotonic: float | None = None,
    ) -> None:
        """Record live progress/stream activity for a background subagent (prevents false stalls)."""
        conv_id = str(conversation_id or "")
        clean_id = str(agent_id or "")
        if not clean_id:
            return
        stamp = float(now_monotonic) if now_monotonic is not None else time.monotonic()
        with self._cond:
            entry = self._by_conv.get(conv_id, {}).get(clean_id) if conv_id else None
            if entry is None:
                entry = self._by_id.get(clean_id)
            if entry is None:
                return
            entry.last_activity_at = stamp
            if entry.status == "stalled":
                entry.status = "running"
                entry.watchdog_alert_count = 0
                entry.last_watchdog_alert_at = None
                self._cond.notify_all()

    def request_release_to_background(self, conversation_id: str) -> bool:
        """Release any waiting/active main turn in ``conversation_id`` to background without cancelling subagents."""
        conv_id = str(conversation_id or "")
        if not conv_id:
            return False
        with self._cond:
            had_waiter = self._active_waiters.get(conv_id, 0) > 0
            has_active_turn = self._active_turns.get(conv_id, 0) > 0
            if had_waiter or has_active_turn:
                self._release_requested.add(conv_id)
                self._cond.notify_all()
        # The turn usually waits in another process (the API and the agent do not share memory).
        return subagent_bridge.ask_release(conv_id) or had_waiter

    def clear_release_request(self, conversation_id: str) -> None:
        """Clear any pending release-to-background flag for ``conversation_id`` (e.g. when switching to inline)."""
        conv_id = str(conversation_id or "")
        if not conv_id:
            return
        with self._cond:
            self._release_requested.discard(conv_id)
        subagent_bridge.take_release(conv_id)

    def status_counts(self, conversation_id: str) -> dict[str, int]:
        """Count background subagents in ``conversation_id`` by live status."""
        conv_id = str(conversation_id or "")
        counts = {"running": 0, "stalled": 0, "failed": 0}
        if not conv_id:
            return counts
        with self._lock:
            for entry in self._by_conv.get(conv_id, {}).values():
                if entry.status in counts:
                    counts[entry.status] += 1
        return counts

    def has_active_wait(self, conversation_id: str) -> bool:
        """Whether a main turn is currently blocked in ``wait_any`` for ``conversation_id``."""
        conv_id = str(conversation_id or "")
        with self._cond:
            if self._active_waiters.get(conv_id, 0) > 0:
                return True
        return subagent_bridge.someone_waits(conv_id)

    def is_release_requested(self, conversation_id: str) -> bool:
        conv_id = str(conversation_id or "")
        with self._cond:
            if conv_id in self._release_requested:
                return True
        return subagent_bridge.release_asked(conv_id)

    def consume_release_to_background(self, conversation_id: str) -> bool:
        """Consume a pending release-to-background request for ``conversation_id``."""
        conv_id = str(conversation_id or "")
        if not conv_id:
            return False
        asked_elsewhere = subagent_bridge.take_release(conv_id)
        with self._cond:
            asked_here = conv_id in self._release_requested
            self._release_requested.discard(conv_id)
        return asked_here or asked_elsewhere

    def active_entries(self, conversation_id: str | None = None) -> list[BackgroundAgentEntry]:
        """Return active (running or stalled) background subagent entries."""
        with self._lock:
            if conversation_id is not None:
                conv_map = self._by_conv.get(str(conversation_id or ""), {})
                return [entry for entry in conv_map.values() if entry.status in {"running", "stalled"}]
            out: list[BackgroundAgentEntry] = []
            for conv_map in self._by_conv.values():
                for entry in conv_map.values():
                    if entry.status in {"running", "stalled"}:
                        out.append(entry)
            return out

    def on_health_alert(
        self,
        conversation_id: str,
        callback: Callable[[BackgroundAgentEntry, dict[str, Any]], None],
    ) -> None:
        """Register the immediate wake callback invoked on watchdog health alerts (stalled/dead_worker)."""
        conv_id = str(conversation_id or "")
        if not conv_id:
            return
        with self._cond:
            self._health_callbacks[conv_id] = [callback]

    def notify_health_alert(
        self,
        entry: BackgroundAgentEntry,
        alert_info: dict[str, Any],
    ) -> bool:
        """Invoke registered health-alert callbacks immediately, even if ``held_for_person`` is set."""
        conv_id = str(entry.conversation_id or "")
        if not conv_id:
            return False
        with self._cond:
            callbacks = list(self._health_callbacks.get(conv_id, ()))
        if not callbacks:
            return False
        woke = False
        for cb in callbacks:
            try:
                cb(entry, dict(alert_info))
                woke = True
            except Exception:  # noqa: BLE001
                logger.warning("background agent health alert callback failed for %s", entry.agent_id, exc_info=True)
        return woke

    def register_activity_recorder(
        self,
        conversation_id: str,
        recorder: Callable[[str, str, dict[str, Any]], None],
    ) -> None:
        """Register a best-effort callback for the watchdog to record ``agent.stalled`` activity events."""
        conv_id = str(conversation_id or "")
        if not conv_id:
            return
        with self._cond:
            self._activity_recorders[conv_id] = recorder

    def emit_activity(
        self,
        conversation_id: str,
        agent_id: str,
        summary: str,
        payload: dict[str, Any],
    ) -> None:
        conv_id = str(conversation_id or "")
        if not conv_id:
            return
        with self._cond:
            recorder = self._activity_recorders.get(conv_id)
        if recorder is None:
            return
        try:
            recorder(agent_id, summary, dict(payload))
        except Exception:  # noqa: BLE001
            logger.debug("watchdog activity recorder failed for %s", agent_id, exc_info=True)

    def finish(self, agent_id: str, status: str, summary: str, *, conversation_id: str | None = None) -> None:
        clean_id = str(agent_id or "")
        callbacks_to_run: list[Callable[[BackgroundAgentEntry], None]] = []
        entry: BackgroundAgentEntry | None = None
        with self._cond:
            if conversation_id:
                entry = self._by_conv.get(str(conversation_id), {}).get(clean_id)
            if entry is None:
                entry = self._by_id.get(clean_id)
            if entry is None:
                return
            entry.status = _normalize_status(status)
            entry.finished_at = time.monotonic()
            entry.summary = extract_report_summary(summary)
            retired_pool = self._maybe_retire_executor_locked(entry.conversation_id)
            is_problem = entry.status in {"failed", "interrupted"}
            held = entry.conversation_id in self._held_for_person
            if (
                not entry.callback_fired
                and not entry.notified
                and self._active_waiters.get(entry.conversation_id, 0) <= 0
                and self._active_turns.get(entry.conversation_id, 0) <= 0
                and (not held or is_problem)
            ):
                callbacks_to_run = list(self._callbacks.get(entry.conversation_id, ()))
                if callbacks_to_run:
                    entry.callback_fired = True
                    entry.notified = True
            self._cond.notify_all()
        if retired_pool is not None:
            retired_pool.shutdown(wait=False)
        for cb in callbacks_to_run:
            try:
                cb(entry)
            except Exception:  # noqa: BLE001
                logger.warning("background agent on_finish callback failed for %s", clean_id, exc_info=True)
        # Emit structured pulse.task.finished for Pulse (never alerts the person unless a report was requested).
        pulse_eng = self._pulse_engine
        if pulse_eng is not None and entry is not None and entry.conversation_id:
            try:
                with pulse_eng.connect() as conn:
                    crow = (
                        conn.execute(
                            select(conversations.c.user_id).where(
                                conversations.c.conversation_id == entry.conversation_id
                            )
                        )
                        .mappings()
                        .first()
                    )
                uid = str(crow["user_id"]) if crow and crow.get("user_id") else ""
                if uid:
                    from agentos.pulse.task_events import emit_pulse_task_finished

                    emit_pulse_task_finished(
                        pulse_eng,
                        user_id=uid,
                        source="subagent",
                        title=str(entry.name or entry.agent_id)[:140],
                        status="succeeded" if entry.status == "completed" else entry.status,
                        conversation_id=entry.conversation_id,
                        agent_id=entry.agent_id,
                        error=entry.summary[:240] if entry.status in {"failed", "interrupted"} else None,
                        result_text=entry.summary or None,
                        report_requested=False,
                    )
            except Exception:
                logger.debug("could not emit pulse.task.finished for background subagent %s", clean_id, exc_info=True)

    def cancel_conversation(self, conversation_id: str) -> list[str]:
        conv_id = str(conversation_id or "")
        if not conv_id:
            return []
        cancelled_ids: list[str] = []
        with self._cond:
            self._callbacks.pop(conv_id, None)
            self._health_callbacks.pop(conv_id, None)
            self._release_requested.discard(conv_id)
            conv_map = self._by_conv.get(conv_id, {})
            for entry in conv_map.values():
                if entry.status in {"running", "stalled"}:
                    try:
                        entry.cancel.set()
                    except Exception:
                        pass
                    if entry.future is not None:
                        try:
                            entry.future.cancel()
                        except Exception:
                            pass
                    entry.status = "stopped"
                    entry.finished_at = time.monotonic()
                    entry.summary = entry.summary or "Cancelled"
                    entry.notified = True
                    cancelled_ids.append(entry.agent_id)
            self._cond.notify_all()
        return cancelled_ids

    def get(self, conversation_id: str, agent_id: str) -> BackgroundAgentEntry | None:
        conv_id = str(conversation_id or "")
        clean_id = str(agent_id or "")
        with self._lock:
            conv_map = self._by_conv.get(conv_id)
            if not conv_map:
                return None
            return conv_map.get(clean_id)

    def running(self, conversation_id: str) -> list[BackgroundAgentEntry]:
        conv_id = str(conversation_id or "")
        with self._lock:
            conv_map = self._by_conv.get(conv_id, {})
            return [entry for entry in conv_map.values() if entry.status in {"running", "stalled"}]

    def take_unnotified(
        self,
        conversation_id: str,
        *,
        since_monotonic: float | None = None,
    ) -> list[BackgroundAgentEntry]:
        conv_id = str(conversation_id or "")
        with self._lock:
            conv_map = self._by_conv.get(conv_id, {})
            taken: list[BackgroundAgentEntry] = []
            for entry in conv_map.values():
                if entry.status not in {"running", "stalled"} and not entry.notified:
                    if (
                        since_monotonic is None
                        or entry.started_at >= since_monotonic
                        or (entry.finished_at is not None and entry.finished_at >= since_monotonic)
                    ):
                        entry.notified = True
                        taken.append(entry)
            return taken

    def has_unnotified(
        self,
        conversation_id: str,
        *,
        since_monotonic: float | None = None,
    ) -> bool:
        conv_id = str(conversation_id or "")
        with self._lock:
            conv_map = self._by_conv.get(conv_id, {})
            return any(
                entry.status not in {"running", "stalled"}
                and not entry.notified
                and (
                    since_monotonic is None
                    or entry.started_at >= since_monotonic
                    or (entry.finished_at is not None and entry.finished_at >= since_monotonic)
                )
                for entry in conv_map.values()
            )

    def mark_notified(self, conversation_id: str, agent_id: str) -> None:
        conv_id = str(conversation_id or "")
        clean_id = str(agent_id or "")
        with self._lock:
            conv_map = self._by_conv.get(conv_id)
            if not conv_map:
                return
            entry = conv_map.get(clean_id)
            if entry is not None:
                entry.notified = True

    def wait_any(
        self,
        conversation_id: str,
        timeout: float,
        cancelled: Callable[[], bool],
        extra_wake: Callable[[], bool] | None = None,
    ) -> bool:
        conv_id = str(conversation_id or "")
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._cond:
            self._active_waiters[conv_id] = self._active_waiters.get(conv_id, 0) + 1
        try:
            while True:
                if cancelled() or (extra_wake is not None and extra_wake()):
                    return True
                with self._cond:
                    if conv_id in self._release_requested:
                        return True
                    conv_map = self._by_conv.get(conv_id, {})
                    if any(e.status not in {"running", "stalled"} and not e.notified for e in conv_map.values()):
                        return True
                    if not any(e.status in {"running", "stalled"} for e in conv_map.values()):
                        return True
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return False
                    self._cond.wait(timeout=min(POLL_WAIT_SECONDS, remaining))
        finally:
            with self._cond:
                cur = self._active_waiters.get(conv_id, 0)
                if cur <= 1:
                    self._active_waiters.pop(conv_id, None)
                else:
                    self._active_waiters[conv_id] = cur - 1

    def on_finish(
        self,
        conversation_id: str,
        callback: Callable[[BackgroundAgentEntry], None],
    ) -> None:
        conv_id = str(conversation_id or "")
        if not conv_id:
            return
        pending_entries: list[BackgroundAgentEntry] = []
        with self._cond:
            self._callbacks[conv_id] = [callback]
            held = conv_id in self._held_for_person
            if self._active_waiters.get(conv_id, 0) <= 0 and self._active_turns.get(conv_id, 0) <= 0:
                conv_map = self._by_conv.get(conv_id, {})
                for entry in conv_map.values():
                    if entry.status not in {"running", "stalled"} and not entry.notified and not entry.callback_fired:
                        if held and entry.status not in {"failed", "interrupted"}:
                            continue
                        entry.callback_fired = True
                        entry.notified = True
                        pending_entries.append(entry)
        for entry in pending_entries:
            try:
                callback(entry)
            except Exception:  # noqa: BLE001
                logger.warning("background agent on_finish callback failed for %s", entry.agent_id, exc_info=True)

    def clear_for_tests(self) -> None:
        with self._cond:
            self._by_conv.clear()
            self._by_id.clear()
            self._callbacks.clear()
            self._health_callbacks.clear()
            self._activity_recorders.clear()
            self._release_requested.clear()
            self._held_for_person.clear()
            self._active_waiters.clear()
            self._active_turns.clear()
            self._histories.clear()
            self._progress_trackers.clear()
            pools = list(self._executors.values())
            self._executors.clear()
            self._cond.notify_all()
        try:
            from agentos.agentic.background_watchdog import clear_for_tests as clear_watchdog_for_tests

            clear_watchdog_for_tests()
        except Exception:  # noqa: BLE001
            pass
        try:
            from agentos.agentic.agent_progress import clear_shared_progress_for_tests

            clear_shared_progress_for_tests()
        except Exception:  # noqa: BLE001
            pass
        for pool in pools:
            pool.shutdown(wait=False)


BACKGROUND_AGENTS = BackgroundAgentRegistry()


def get_background_agent_registry() -> BackgroundAgentRegistry:
    return BACKGROUND_AGENTS


DEFAULT_INTERRUPTED_REPORT = (
    "Execução interrompida pelo reinício do Orin. "
    "Este subagente ficou no estado interrompido (interrupted) e é retomável a partir do último histórico salvo."
)


def fail_orphaned_running_agents(
    engine: Engine,
    *,
    workspace_root_resolver: Callable[[str], Path] | None = None,
    reason: str = DEFAULT_INTERRUPTED_REPORT,
) -> list[str]:
    """Mark database agent records left in ``running``/``working``/``stalled`` state without an active in-process entry as ``interrupted`` (B-RF4)."""
    swept: list[str] = []
    swept_set: set[str] = set()
    now = datetime.now(UTC)
    with engine.begin() as connection:
        rows = connection.execute(
            select(
                conversation_agents.c.agent_id,
                conversation_agents.c.conversation_id,
            ).where(conversation_agents.c.state.in_(("running", "working", "stalled", "queued")))
        ).mappings().all()
        for row in rows:
            agent_id = str(row["agent_id"] or "")
            conv_id = str(row["conversation_id"] or "")
            if not agent_id:
                continue
            live = BACKGROUND_AGENTS.get(conv_id, agent_id)
            if live is not None and live.status in {"running", "stalled"}:
                continue
            connection.execute(
                update(conversation_agents)
                .where(conversation_agents.c.agent_id == agent_id)
                .values(state="interrupted", updated_at=now)
            )
            if agent_id not in swept_set:
                swept_set.add(agent_id)
                swept.append(agent_id)
            if workspace_root_resolver is not None and conv_id:
                try:
                    ws_root = workspace_root_resolver(conv_id)
                    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", agent_id)[:120] or "agent"
                    report_file = Path(ws_root) / ".orin" / "agent-outputs" / f"{safe}.md"
                    if not report_file.exists():
                        report_file.parent.mkdir(parents=True, exist_ok=True)
                        report_file.write_text(reason, encoding="utf-8")
                except Exception:  # noqa: BLE001
                    logger.debug("could not write orphan report for %s", agent_id, exc_info=True)

        # Also sweep orphaned rows in agent_runs (WS-B4 source of truth).
        try:
            run_rows = connection.execute(
                select(
                    agent_runs.c.agent_id,
                    agent_runs.c.conversation_id,
                ).where(agent_runs.c.state.in_(("running", "stalled", "queued")))
            ).mappings().all()
            for rrow in run_rows:
                raid = str(rrow["agent_id"] or "")
                rcid = str(rrow["conversation_id"] or "")
                if not raid:
                    continue
                live = BACKGROUND_AGENTS.get(rcid, raid)
                if live is not None and live.status in {"running", "stalled"}:
                    continue
                connection.execute(
                    update(agent_runs)
                    .where(agent_runs.c.agent_id == raid)
                    .values(state="interrupted", finished_at=now)
                )
                if raid not in swept_set:
                    swept_set.add(raid)
                    swept.append(raid)
        except Exception:  # noqa: BLE001 - tolerate legacy schemas without agent_runs
            logger.debug("could not sweep orphaned agent_runs rows", exc_info=True)
    return swept
