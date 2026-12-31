"""VS Code-style background subagent mode persistence and zero-LLM health watchdog.

This module provides:
1. Lightweight per-conversation subagent display mode persistence
   (``"background"`` by default, or ``"inline"``) stored in memory + atomic
   JSON (``subagent_modes.json``) with zero database schema changes.
2. Pure subagent health classification (``compute_subagent_health``) that maps
   runtime/persisted state + inactivity duration to
   ``healthy | slow | stalled | failed | completed | stopped | idle``.
3. ``BackgroundAgentWatchdog``, a lightweight daemon thread that periodically
   inspects in-memory ``BACKGROUND_AGENTS`` + ``ProgressTracker`` state at zero
   LLM token cost, detects silent worker crashes (``dead_worker``) and stalls
   (``stalled`` / ``stalled_critical``) with anti-spam escalation and automatic
   recovery, and wakes the main agent immediately only when an issue occurs.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import select, update
from sqlalchemy.engine import Engine

from agentos.persistence.postgres.schema import agent_runs, conversation_agents

if TYPE_CHECKING:
    from .background_agents import BackgroundAgentRegistry

logger = logging.getLogger("agentos.agentic.background_watchdog")

SubagentDisplayMode = Literal["background", "inline"]
SubagentHealthStatus = Literal["healthy", "slow", "stalled", "failed", "completed", "stopped", "idle"]

VALID_SUBAGENT_MODES: frozenset[str] = frozenset({"background", "inline"})
DEFAULT_WATCHDOG_POLL_SECONDS = 15.0
DEFAULT_STALL_SECONDS = 180.0
DEFAULT_TOOL_STALL_SECONDS = 360.0
SLOW_THRESHOLD_RATIO = 0.6

LONG_RUNNING_TOOLS: frozenset[str] = frozenset({
    "run_command",
    "bash",
    "verify_project",
    "exec",
    "powershell",
    "terminal",
})

# What to pass as the current tool when the caller cannot see it (another process runs the subagent): a long command
# is not a stalled subagent, so the patient threshold applies.
UNKNOWN_TOOL = "run_command"

_MODES_LOCK = threading.Lock()
_MODES_CACHE: dict[str, SubagentDisplayMode] = {}
_MODES_LOADED_PATH: Path | None = None
_MODES_LOADED_STAMP: tuple[int, int] | None = None
_MODES_STORAGE_OVERRIDE: Path | None = None
_MODES_MEMORY_ONLY_OVERRIDE: bool = False


def _env_float(name: str, default: float, *, minimum: float = 0.05) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if value <= 0 or value != value:  # reject non-positive or NaN
        return default
    return max(minimum, value)


def default_subagent_mode() -> SubagentDisplayMode:
    """Global default display mode, configurable via ``ORIN_DEFAULT_SUBAGENT_MODE``."""
    raw = os.getenv("ORIN_DEFAULT_SUBAGENT_MODE", "background").strip().lower()
    if raw == "inline":
        return "inline"
    return "background"


def _is_memory_engine(engine: Engine | None) -> bool:
    if engine is None:
        return False
    url = getattr(engine, "url", None)
    if url is None:
        return False
    raw = str(url).lower()
    if ":memory:" in raw or "mode=memory" in raw:
        return True
    driver = str(getattr(url, "drivername", "") or "").lower()
    database = getattr(url, "database", None)
    if driver.startswith("sqlite") and (not database or str(database).strip() == ":memory:"):
        return True
    return False


def _resolve_modes_file_path(engine: Engine | None = None) -> Path | None:
    """Resolve the ``subagent_modes.json`` path, returning ``None`` for in-memory-only runs."""
    if _MODES_MEMORY_ONLY_OVERRIDE:
        return None
    if _MODES_STORAGE_OVERRIDE is not None:
        return _MODES_STORAGE_OVERRIDE

    explicit_file = os.getenv("ORIN_SUBAGENT_MODES_PATH", "").strip()
    if explicit_file:
        if explicit_file.lower() in {"memory", ":memory:", "none"}:
            return None
        return Path(explicit_file).expanduser()

    if _is_memory_engine(engine):
        return None

    env_data = os.getenv("ORIN_DATA_DIR", "").strip()
    if env_data:
        return Path(env_data).expanduser() / "subagent_modes.json"

    if engine is not None:
        url = getattr(engine, "url", None)
        driver = str(getattr(url, "drivername", "") or "").lower()
        database = getattr(url, "database", None)
        if driver.startswith("sqlite") and isinstance(database, str) and database.strip():
            try:
                return Path(database).resolve().parent / "subagent_modes.json"
            except OSError:
                return None

    # Never pollute the user's or repository's disk during pytest runs unless explicitly configured.
    if os.getenv("PYTEST_CURRENT_TEST"):
        return None

    try:
        from agentos.installation import orin_paths

        return orin_paths().data / "subagent_modes.json"
    except Exception:  # noqa: BLE001
        return None


def _modes_file_stamp(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def _ensure_modes_loaded_locked(path: Path | None) -> None:
    """Read the file again whenever it changed: the API writes it and the agent's process reads it."""
    global _MODES_LOADED_PATH, _MODES_LOADED_STAMP
    if path is None:
        return
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    stamp = _modes_file_stamp(resolved)
    if _MODES_LOADED_PATH == resolved and _MODES_LOADED_STAMP == stamp:
        return
    _MODES_LOADED_PATH = resolved
    _MODES_LOADED_STAMP = stamp
    if stamp is None:
        return
    try:
        raw = resolved.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        logger.debug("could not read subagent_modes.json at %s", resolved, exc_info=True)
        return
    if not isinstance(data, dict):
        return
    for cid, mode in data.items():
        clean_cid = str(cid or "").strip()
        clean_mode = str(mode or "").strip().lower()
        if clean_cid and clean_mode in VALID_SUBAGENT_MODES:
            _MODES_CACHE[clean_cid] = clean_mode  # type: ignore[assignment]


def _persist_modes_atomic_locked(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        payload = json.dumps(_MODES_CACHE, ensure_ascii=False, indent=2, sort_keys=True)
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, path)
    except OSError:
        logger.warning("could not persist subagent modes to %s", path, exc_info=True)


def set_modes_storage_path_for_tests(path: Path | None, *, memory_only: bool = False) -> None:
    """Configure an isolated storage file (or memory-only mode) for deterministic tests."""
    global _MODES_STORAGE_OVERRIDE, _MODES_MEMORY_ONLY_OVERRIDE, _MODES_LOADED_PATH, _MODES_LOADED_STAMP
    with _MODES_LOCK:
        _MODES_STORAGE_OVERRIDE = path
        _MODES_MEMORY_ONLY_OVERRIDE = bool(memory_only)
        _MODES_LOADED_PATH = None
        _MODES_LOADED_STAMP = None
        _MODES_CACHE.clear()


def get_subagent_mode(
    conversation_id: str,
    *,
    engine: Engine | None = None,
) -> SubagentDisplayMode:
    """Return the subagent display mode (``"background"`` or ``"inline"``) for ``conversation_id``."""
    conv_id = str(conversation_id or "").strip()
    if not conv_id:
        return default_subagent_mode()
    path = _resolve_modes_file_path(engine)
    with _MODES_LOCK:
        _ensure_modes_loaded_locked(path)
        stored = _MODES_CACHE.get(conv_id)
        if stored in VALID_SUBAGENT_MODES:
            return stored
    return default_subagent_mode()


def set_subagent_mode(
    conversation_id: str,
    mode: str,
    *,
    engine: Engine | None = None,
) -> SubagentDisplayMode:
    """Set and atomically persist the subagent display mode for ``conversation_id``."""
    conv_id = str(conversation_id or "").strip()
    if not conv_id:
        raise ValueError("conversation_id is required")
    clean_mode = str(mode or "").strip().lower()
    if clean_mode not in VALID_SUBAGENT_MODES:
        raise ValueError(f"invalid subagent mode: {mode!r}; expected 'background' or 'inline'")
    typed_mode: SubagentDisplayMode = "inline" if clean_mode == "inline" else "background"
    path = _resolve_modes_file_path(engine)
    with _MODES_LOCK:
        _ensure_modes_loaded_locked(path)
        _MODES_CACHE[conv_id] = typed_mode
        _persist_modes_atomic_locked(path)
    return typed_mode


def _is_long_running_tool(tool_name: str | None) -> bool:
    if not tool_name:
        return False
    clean = str(tool_name).strip().lower()
    if not clean:
        return False
    if clean in LONG_RUNNING_TOOLS:
        return True
    tail = clean.rsplit(".", 1)[-1].rsplit("__", 1)[-1]
    return tail in LONG_RUNNING_TOOLS


def stall_threshold_for_tool(
    current_tool: str | None,
    *,
    stall_seconds: float | None = None,
    tool_stall_seconds: float | None = None,
) -> float:
    """Return the inactivity threshold in seconds given the currently active tool."""
    general = (
        max(0.05, float(stall_seconds))
        if stall_seconds is not None
        else _env_float("ORIN_SUBAGENT_STALL_SECONDS", DEFAULT_STALL_SECONDS)
    )
    long_tool = (
        max(0.05, float(tool_stall_seconds))
        if tool_stall_seconds is not None
        else _env_float("ORIN_SUBAGENT_TOOL_STALL_SECONDS", DEFAULT_TOOL_STALL_SECONDS)
    )
    return long_tool if _is_long_running_tool(current_tool) else general


def compute_subagent_health(
    state: str,
    *,
    idle_seconds: float | None = None,
    current_tool: str | None = None,
    stall_seconds: float | None = None,
    tool_stall_seconds: float | None = None,
) -> tuple[SubagentHealthStatus, float | None]:
    """Pure classification of a subagent run into a health label and normalized ``idle_seconds``."""
    raw = str(state or "").strip().lower()
    clean_idle = round(max(0.0, float(idle_seconds)), 3) if idle_seconds is not None else None
    if raw in {"completed", "succeeded", "success"}:
        return "completed", clean_idle
    if raw in {"failed", "error", "interrupted"}:
        return "failed", clean_idle
    if raw in {"stopped", "cancelled", "canceled"}:
        return "stopped", clean_idle
    if raw == "idle":
        return "idle", clean_idle
    if raw == "stalled":
        return "stalled", clean_idle
    if raw in {"running", "working", "queued", "starting"}:
        if clean_idle is None:
            return "healthy", None
        threshold = stall_threshold_for_tool(
            current_tool,
            stall_seconds=stall_seconds,
            tool_stall_seconds=tool_stall_seconds,
        )
        if clean_idle >= threshold:
            return "stalled", clean_idle
        if clean_idle >= threshold * SLOW_THRESHOLD_RATIO:
            return "slow", clean_idle
        return "healthy", clean_idle
    return "idle", clean_idle


def _sync_agent_db_state(
    engine: Engine | None,
    *,
    agent_id: str,
    conversation_id: str,
    run_state: str,
    conv_agent_state: str,
    now_wall: datetime,
    finished: bool = False,
) -> None:
    if engine is None:
        return
    try:
        with engine.begin() as conn:
            run_values: dict[str, Any] = {
                "state": run_state,
                "last_activity_at": now_wall,
            }
            if finished:
                run_values["finished_at"] = now_wall
            conn.execute(
                update(agent_runs)
                .where(
                    agent_runs.c.agent_id == agent_id,
                    agent_runs.c.conversation_id == conversation_id,
                )
                .values(**run_values)
            )
            conn.execute(
                update(conversation_agents)
                .where(
                    conversation_agents.c.agent_id == agent_id,
                    conversation_agents.c.conversation_id == conversation_id,
                )
                .values(state=conv_agent_state, updated_at=now_wall)
            )
    except Exception:  # noqa: BLE001 - DB sync must never crash the watchdog sweep
        logger.debug("watchdog could not update DB state for %s", agent_id, exc_info=True)


def _read_tracker_telemetry(
    tracker: Any,
    agent_id: str,
    *,
    now_wall: datetime,
    now_mono: float,
) -> tuple[float | None, str | None, int]:
    """Read ``(last_activity_mono, current_tool, tool_calls)`` from a ProgressTracker safely."""
    if tracker is None:
        return None, None, 0
    lock = getattr(tracker, "_lock", None)
    entries = getattr(tracker, "_entries", None)
    if lock is not None and isinstance(entries, dict):
        try:
            with lock:
                pentry = entries.get(agent_id)
                if pentry is not None:
                    return (
                        float(pentry.last_activity_mono),
                        pentry.current_tool,
                        int(pentry.tool_calls),
                    )
        except Exception:  # noqa: BLE001
            pass
    try:
        snap = tracker.snapshot(agent_id)
    except Exception:  # noqa: BLE001
        snap = None
    if snap is None:
        return None, None, 0
    # Approximate monotonic timestamp from wall-clock last_activity_at when internal map is unavailable.
    idle_wall = max(0.0, (now_wall - snap.last_activity_at).total_seconds())
    return now_mono - idle_wall, snap.current_tool, int(snap.tool_calls)


def _mark_tracker_stalled(tracker: Any, agent_id: str, *, stalled: bool) -> None:
    if tracker is None:
        return
    lock = getattr(tracker, "_lock", None)
    entries = getattr(tracker, "_entries", None)
    if lock is None or not isinstance(entries, dict):
        return
    try:
        with lock:
            pentry = entries.get(agent_id)
            if pentry is None or pentry.finished_mono is not None:
                return
            if stalled:
                pentry.stalled = True
                pentry.state = "stalled"
            else:
                pentry.stalled = False
                pentry.stall_notified = False
                if pentry.state == "stalled":
                    pentry.state = "running"
    except Exception:  # noqa: BLE001
        pass


class BackgroundAgentWatchdog:
    """Periodic in-memory health watchdog for background subagents (zero LLM cost when healthy)."""

    def __init__(
        self,
        *,
        registry: BackgroundAgentRegistry | None = None,
        clock: Callable[[], float] | None = None,
        wall_clock: Callable[[], datetime] | None = None,
        poll_seconds: float | None = None,
        stall_seconds: float | None = None,
        tool_stall_seconds: float | None = None,
        engine_provider: Callable[[], Engine | None] | None = None,
    ) -> None:
        self._registry_override = registry
        self._clock = clock or time.monotonic
        self._wall_clock = wall_clock or (lambda: datetime.now(UTC))
        self._poll_seconds_override = poll_seconds
        self._stall_seconds_override = stall_seconds
        self._tool_stall_seconds_override = tool_stall_seconds
        self._engine_provider = engine_provider
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_check_at: datetime | None = None

    def _registry(self) -> BackgroundAgentRegistry:
        if self._registry_override is not None:
            return self._registry_override
        from .background_agents import BACKGROUND_AGENTS

        return BACKGROUND_AGENTS

    def _engine(self) -> Engine | None:
        if self._engine_provider is not None:
            try:
                eng = self._engine_provider()
                if eng is not None:
                    return eng
            except Exception:  # noqa: BLE001
                pass
        return getattr(self._registry(), "_pulse_engine", None)

    def _poll_interval(self) -> float:
        if self._poll_seconds_override is not None:
            return max(0.05, float(self._poll_seconds_override))
        return _env_float("ORIN_SUBAGENT_WATCHDOG_POLL_SECONDS", DEFAULT_WATCHDOG_POLL_SECONDS)

    def _now_mono(self) -> float:
        return float(self._clock())

    def _now_wall(self) -> datetime:
        dt = self._wall_clock()
        if dt.tzinfo is None:
            return dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    @property
    def last_check_at(self) -> datetime | None:
        with self._lock:
            return self._last_check_at

    @property
    def last_check_at_iso(self) -> str | None:
        ts = self.last_check_at
        return ts.isoformat() if ts is not None else None

    def ensure_started(self) -> None:
        """Start the lightweight daemon sweep thread if not already running."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            thread = threading.Thread(
                target=self._run_loop,
                name="orin-bg-watchdog",
                daemon=True,
            )
            self._thread = thread
            thread.start()

    def stop(self, *, timeout: float = 2.0) -> None:
        """Stop the background sweep thread cleanly (safe to call multiple times)."""
        with self._lock:
            self._stop_event.set()
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=max(0.05, float(timeout)))

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            interval = self._poll_interval()
            if self._stop_event.wait(timeout=interval):
                break
            try:
                self.check_once()
            except Exception:  # noqa: BLE001 - never terminate watchdog loop on transient errors
                logger.debug("background watchdog sweep raised an exception", exc_info=True)

    def check_once(
        self,
        *,
        conversation_id: str | None = None,
        stall_seconds: float | None = None,
        tool_stall_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Run one deterministic health sweep over active background subagents."""
        from .background_agents import extract_report_summary

        registry = self._registry()
        engine = self._engine()
        now_m = self._now_mono()
        now_w = self._now_wall()
        now_epoch = now_w.timestamp()
        with self._lock:
            self._last_check_at = now_w
        eff_stall = stall_seconds if stall_seconds is not None else self._stall_seconds_override
        eff_tool_stall = (
            tool_stall_seconds if tool_stall_seconds is not None else self._tool_stall_seconds_override
        )

        active_entries = registry.active_entries(conversation_id=conversation_id)
        alerts_sent: list[dict[str, Any]] = []
        recovered: list[str] = []
        stalled_ids: list[str] = []
        dead_ids: list[str] = []
        agent_statuses: list[dict[str, Any]] = []

        for entry in active_entries:
            conv_id = entry.conversation_id
            agent_id = entry.agent_id
            tracker = registry.get_progress_tracker(conv_id)
            tracker_mono, current_tool, tool_calls = _read_tracker_telemetry(
                tracker, agent_id, now_wall=now_w, now_mono=now_m
            )

            # 1) Silent crash detection (dead_worker)
            fut = entry.future
            if fut is not None and fut.done() and entry.status in {"running", "stalled"}:
                if fut.cancelled():
                    reason = "A thread do subagente foi cancelada inesperadamente sem concluir o relatório."
                else:
                    try:
                        exc = fut.exception()
                    except Exception as read_exc:  # noqa: BLE001
                        exc = read_exc
                    if exc is not None:
                        reason = f"Falha silenciosa na thread do subagente ({type(exc).__name__}: {exc})."
                    else:
                        reason = "A thread do subagente encerrou sem reportar conclusão (dead_worker)."

                with registry._cond:
                    if entry.status not in {"running", "stalled"}:
                        continue
                    entry.status = "failed"
                    entry.finished_at = now_m
                    entry.summary = extract_report_summary(reason)
                    entry.watchdog_alert_count += 1
                    entry.last_watchdog_alert_at = now_epoch
                    alert_count = entry.watchdog_alert_count
                    registry._cond.notify_all()

                if tracker is not None:
                    try:
                        tracker.finish(agent_id, state="failed")
                    except Exception:  # noqa: BLE001
                        pass

                _sync_agent_db_state(
                    engine,
                    agent_id=agent_id,
                    conversation_id=conv_id,
                    run_state="failed",
                    conv_agent_state="failed",
                    now_wall=now_w,
                    finished=True,
                )

                idle_seconds = max(0.0, now_m - max(entry.started_at, entry.last_activity_at))
                alert_payload: dict[str, Any] = {
                    "agent_id": agent_id,
                    "name": entry.name,
                    "kind": "dead_worker",
                    "idle_seconds": round(idle_seconds, 3),
                    "current_tool": current_tool,
                    "tool_calls": tool_calls,
                    "alert_count": alert_count,
                    "reason": reason,
                    "checked_at": now_w.isoformat(),
                }
                registry.emit_activity(
                    conv_id,
                    agent_id,
                    f"Subagente {entry.name or agent_id} morreu silenciosamente (dead_worker)",
                    alert_payload,
                )
                woke = registry.notify_health_alert(entry, alert_payload)
                alerts_sent.append({**alert_payload, "woke_main": woke})
                dead_ids.append(agent_id)
                agent_statuses.append({
                    "agent_id": agent_id,
                    "conversation_id": conv_id,
                    "name": entry.name,
                    "status": "failed",
                    "health": "failed",
                    "idle_seconds": round(idle_seconds, 3),
                    "current_tool": current_tool,
                    "tool_calls": tool_calls,
                    "alert_count": alert_count,
                    "last_watchdog_alert_at": now_w.isoformat(),
                })
                continue

            # 2) Inactivity calculation & threshold evaluation
            last_mono = max(float(entry.started_at), float(entry.last_activity_at))
            if tracker_mono is not None and tracker_mono > last_mono:
                last_mono = tracker_mono
            idle_seconds = max(0.0, now_m - last_mono)
            threshold = stall_threshold_for_tool(
                current_tool,
                stall_seconds=eff_stall,
                tool_stall_seconds=eff_tool_stall,
            )

            # 3) Automatic recovery when activity resumed after a previous stall
            if idle_seconds < threshold and entry.status == "stalled":
                with registry._cond:
                    if entry.status == "stalled":
                        entry.status = "running"
                        entry.watchdog_alert_count = 0
                        entry.last_watchdog_alert_at = None
                        registry._cond.notify_all()
                _mark_tracker_stalled(tracker, agent_id, stalled=False)
                _sync_agent_db_state(
                    engine,
                    agent_id=agent_id,
                    conversation_id=conv_id,
                    run_state="running",
                    conv_agent_state="working",
                    now_wall=now_w,
                    finished=False,
                )
                recovered.append(agent_id)
                health, clean_idle = compute_subagent_health(
                    "running",
                    idle_seconds=idle_seconds,
                    current_tool=current_tool,
                    stall_seconds=eff_stall,
                    tool_stall_seconds=eff_tool_stall,
                )
                agent_statuses.append({
                    "agent_id": agent_id,
                    "conversation_id": conv_id,
                    "name": entry.name,
                    "status": "running",
                    "health": health,
                    "idle_seconds": clean_idle,
                    "threshold_seconds": round(threshold, 3),
                    "current_tool": current_tool,
                    "tool_calls": tool_calls,
                    "alert_count": 0,
                    "recovered": True,
                    "last_watchdog_alert_at": None,
                })
                continue

            # 4) Stall detection with anti-spam escalation (max 2 alerts: stalled -> stalled_critical)
            if idle_seconds >= threshold:
                alert_kind: str | None = None
                new_alert_count = entry.watchdog_alert_count
                with registry._cond:
                    if entry.status not in {"running", "stalled"}:
                        continue
                    if entry.watchdog_alert_count == 0:
                        alert_kind = "stalled"
                        entry.status = "stalled"
                        entry.watchdog_alert_count = 1
                        entry.last_watchdog_alert_at = now_epoch
                        new_alert_count = 1
                        registry._cond.notify_all()
                    elif entry.watchdog_alert_count == 1 and idle_seconds >= (2.0 * threshold):
                        alert_kind = "stalled_critical"
                        entry.status = "stalled"
                        entry.watchdog_alert_count = 2
                        entry.last_watchdog_alert_at = now_epoch
                        new_alert_count = 2
                        registry._cond.notify_all()
                    else:
                        entry.status = "stalled"

                if alert_kind is not None:
                    _mark_tracker_stalled(tracker, agent_id, stalled=True)
                    _sync_agent_db_state(
                        engine,
                        agent_id=agent_id,
                        conversation_id=conv_id,
                        run_state="stalled",
                        conv_agent_state="stalled",
                        now_wall=now_w,
                        finished=False,
                    )
                    tool_desc = f" durante a ferramenta '{current_tool}'" if current_tool else ""
                    if alert_kind == "stalled_critical":
                        reason = (
                            f"Subagente '{entry.name or agent_id}' continua sem atividade há "
                            f"{int(round(idle_seconds))}s{tool_desc} (acima de 2× o limite de "
                            f"{int(round(threshold))}s)."
                        )
                    else:
                        reason = (
                            f"Subagente '{entry.name or agent_id}' está sem atividade há "
                            f"{int(round(idle_seconds))}s{tool_desc} (limite: {int(round(threshold))}s)."
                        )
                    alert_payload = {
                        "agent_id": agent_id,
                        "name": entry.name,
                        "kind": alert_kind,
                        "idle_seconds": round(idle_seconds, 3),
                        "threshold_seconds": round(threshold, 3),
                        "current_tool": current_tool,
                        "tool_calls": tool_calls,
                        "alert_count": new_alert_count,
                        "reason": reason,
                        "checked_at": now_w.isoformat(),
                    }
                    registry.emit_activity(
                        conv_id,
                        agent_id,
                        f"Subagente {entry.name or agent_id} sem atividade ({alert_kind})",
                        alert_payload,
                    )
                    woke = registry.notify_health_alert(entry, alert_payload)
                    alerts_sent.append({**alert_payload, "woke_main": woke})

                alert_ts = entry.last_watchdog_alert_at
                stalled_ids.append(agent_id)
                agent_statuses.append({
                    "agent_id": agent_id,
                    "conversation_id": conv_id,
                    "name": entry.name,
                    "status": "stalled",
                    "health": "stalled",
                    "idle_seconds": round(idle_seconds, 3),
                    "threshold_seconds": round(threshold, 3),
                    "current_tool": current_tool,
                    "tool_calls": tool_calls,
                    "alert_count": new_alert_count,
                    "last_watchdog_alert_at": (
                        datetime.fromtimestamp(alert_ts, tz=UTC).isoformat() if alert_ts is not None else None
                    ),
                })
                continue

            # 5) Healthy or slow
            health, clean_idle = compute_subagent_health(
                entry.status,
                idle_seconds=idle_seconds,
                current_tool=current_tool,
                stall_seconds=eff_stall,
                tool_stall_seconds=eff_tool_stall,
            )
            alert_ts = entry.last_watchdog_alert_at
            agent_statuses.append({
                "agent_id": agent_id,
                "conversation_id": conv_id,
                "name": entry.name,
                "status": entry.status,
                "health": health,
                "idle_seconds": clean_idle,
                "threshold_seconds": round(threshold, 3),
                "current_tool": current_tool,
                "tool_calls": tool_calls,
                "alert_count": entry.watchdog_alert_count,
                "last_watchdog_alert_at": (
                    datetime.fromtimestamp(alert_ts, tz=UTC).isoformat() if alert_ts is not None else None
                ),
            })

        return {
            "checked": len(active_entries),
            "checked_at": now_w.isoformat(),
            "stalled": stalled_ids,
            "dead": dead_ids,
            "alerts_triggered": len(alerts_sent),
            "alerts_sent": alerts_sent,
            "recovered": recovered,
            "agents": agent_statuses,
        }

    def check_conversation_now(
        self,
        conversation_id: str,
        *,
        stall_seconds: float | None = None,
        tool_stall_seconds: float | None = None,
        engine: Engine | None = None,
    ) -> dict[str, Any]:
        """Run an immediate health check scoped to a single conversation."""
        conv_id = str(conversation_id or "").strip()
        report = self.check_once(
            conversation_id=conv_id,
            stall_seconds=stall_seconds,
            tool_stall_seconds=tool_stall_seconds,
        )
        return {
            "conversation_id": conv_id,
            "mode": get_subagent_mode(conv_id, engine=engine),
            **report,
        }


BACKGROUND_WATCHDOG = BackgroundAgentWatchdog()


def _status_counts_from_database(engine: Engine, conversation_id: str) -> dict[str, int]:
    """Counts for a process that does not run the subagents itself (the API)."""
    counts = {"running": 0, "stalled": 0, "failed": 0}
    try:
        with engine.connect() as connection:
            rows = connection.execute(
                select(agent_runs.c.state, agent_runs.c.last_activity_at).where(
                    agent_runs.c.conversation_id == str(conversation_id),
                    agent_runs.c.state.in_(("queued", "running", "stalled")),
                )
            ).all()
    except Exception:  # noqa: BLE001 - tolerate legacy schemas without agent_runs
        logger.debug("could not count subagents of %s", conversation_id, exc_info=True)
        return counts
    now = datetime.now(UTC)
    for state, last_activity in rows:
        idle = None
        if isinstance(last_activity, datetime):
            seen = last_activity.replace(tzinfo=UTC) if last_activity.tzinfo is None else last_activity.astimezone(UTC)
            idle = max(0.0, (now - seen).total_seconds())
        health, _ = compute_subagent_health(state, idle_seconds=idle, current_tool=UNKNOWN_TOOL)
        counts["stalled" if health == "stalled" else "running"] += 1
    return counts


def build_subagent_mode_status(
    conversation_id: str,
    *,
    mode: SubagentDisplayMode,
    released_wait: bool | None = None,
    engine: Engine | None = None,
) -> dict[str, Any]:
    """Build the canonical ``GET/PUT /v1/conversations/{id}/subagents/mode`` payload."""
    from .background_agents import BACKGROUND_AGENTS

    counts = BACKGROUND_AGENTS.status_counts(conversation_id)
    if engine is not None and not any(counts.values()):
        counts = _status_counts_from_database(engine, conversation_id)
    payload: dict[str, Any] = {
        "conversation_id": conversation_id,
        "mode": mode,
        "default_mode": default_subagent_mode(),
        "has_active_wait": BACKGROUND_AGENTS.has_active_wait(conversation_id),
        "running_subagents": counts["running"],
        "stalled_subagents": counts["stalled"],
        "failed_subagents": counts["failed"],
        "watchdog_active": BACKGROUND_WATCHDOG.is_running,
        "last_watchdog_check_at": BACKGROUND_WATCHDOG.last_check_at_iso,
    }
    if released_wait is not None:
        payload["released_wait"] = bool(released_wait)
    return payload


def get_background_watchdog() -> BackgroundAgentWatchdog:
    return BACKGROUND_WATCHDOG


def ensure_watchdog_started() -> BackgroundAgentWatchdog:
    BACKGROUND_WATCHDOG.ensure_started()
    return BACKGROUND_WATCHDOG


def check_conversation_now(
    conversation_id: str,
    *,
    stall_seconds: float | None = None,
    tool_stall_seconds: float | None = None,
    engine: Engine | None = None,
) -> dict[str, Any]:
    return BACKGROUND_WATCHDOG.check_conversation_now(
        conversation_id,
        stall_seconds=stall_seconds,
        tool_stall_seconds=tool_stall_seconds,
        engine=engine,
    )


def clear_for_tests() -> None:
    """Stop the global watchdog thread and reset in-memory mode caches for clean test isolation."""
    global _MODES_LOADED_PATH, _MODES_STORAGE_OVERRIDE, _MODES_MEMORY_ONLY_OVERRIDE
    BACKGROUND_WATCHDOG.stop(timeout=1.5)
    with BACKGROUND_WATCHDOG._lock:
        BACKGROUND_WATCHDOG._last_check_at = None
    with _MODES_LOCK:
        _MODES_CACHE.clear()
        _MODES_LOADED_PATH = None
        _MODES_STORAGE_OVERRIDE = None
        _MODES_MEMORY_ONLY_OVERRIDE = False


__all__ = [
    "BACKGROUND_WATCHDOG",
    "BackgroundAgentWatchdog",
    "DEFAULT_STALL_SECONDS",
    "DEFAULT_TOOL_STALL_SECONDS",
    "DEFAULT_WATCHDOG_POLL_SECONDS",
    "LONG_RUNNING_TOOLS",
    "SubagentDisplayMode",
    "SubagentHealthStatus",
    "VALID_SUBAGENT_MODES",
    "build_subagent_mode_status",
    "check_conversation_now",
    "clear_for_tests",
    "compute_subagent_health",
    "default_subagent_mode",
    "ensure_watchdog_started",
    "get_background_watchdog",
    "get_subagent_mode",
    "set_modes_storage_path_for_tests",
    "set_subagent_mode",
    "stall_threshold_for_tool",
]
