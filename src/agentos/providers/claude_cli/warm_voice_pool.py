"""Warm persistent CLI process pool for active live voice calls.

CLI providers with ``persistent_stdin=True`` (such as ``google-antigravity`` and
``claude_cli``) pay 3.5–5.5 seconds of cold subprocess boot, MCP SSE server
initialization, and uncached prompt prefill whenever a fresh process is spawned.

During a live voice call (``is_voice_call_turn``), keeping the live
``NativeTurnHandle`` parked briefly between consecutive utterances eliminates
subprocess startup, MCP handshake, and prompt-cache misses on turns 2..N while
keeping the full agent (memories, tools, sessions) intact.

Safety invariants:
- Idle handles release their CLI concurrency slot while parked (never starving
  other conversations or subagents) and reacquire a slot on checkout.
- The loopback MCP server refuses tool calls while idle and rebinds to the new
  turn's ``RuntimeToolExecutor`` on checkout.
- Any non-voice turn on the same conversation, any provider/model/effort/mode/
  workspace/tool-inventory change, any turn cancellation/error, idle TTL expiry
  (default 180 s), max reused-turn cap (default 12), WebSocket disconnect, or
  worker shutdown immediately closes and evicts the parked handle.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import logging
import threading
import time
from typing import Any, Callable, Sequence

_LOGGER = logging.getLogger(__name__)

DEFAULT_WARM_VOICE_IDLE_TTL_SECONDS: float = 180.0
DEFAULT_WARM_VOICE_MAX_REUSED_TURNS: int = 12
DEFAULT_WARM_VOICE_MAX_POOL_SIZE: int = 4


@dataclass(frozen=True, slots=True)
class WarmVoiceSessionKey:
    conversation_id: str
    provider: str
    model_id: str
    effort: str
    permission_mode: str
    access_mode: str
    workspace_root: str
    tools_fingerprint: str = ""


def fingerprint_tool_names(tool_names: Sequence[str]) -> str:
    joined = "\n".join(sorted(str(name) for name in tool_names if name))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


def fingerprint_text(text: str) -> str:
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16]


@dataclass(slots=True)
class _WarmVoiceEntry:
    key: WarmVoiceSessionKey
    handle: Any
    parked_at: float
    reused_turns: int
    last_memory_fingerprint: str


def _safe_close_handle(handle: Any) -> None:
    if handle is None:
        return
    try:
        handle.close()
    except Exception:  # noqa: BLE001
        _LOGGER.debug("warm voice CLI handle close failed", exc_info=True)


class WarmVoiceCliPool:
    """Thread-safe pool of parked ``NativeTurnHandle`` instances keyed by conversation."""

    def __init__(
        self,
        *,
        idle_ttl_seconds: float = DEFAULT_WARM_VOICE_IDLE_TTL_SECONDS,
        max_reused_turns: int = DEFAULT_WARM_VOICE_MAX_REUSED_TURNS,
        max_pool_size: int = DEFAULT_WARM_VOICE_MAX_POOL_SIZE,
        clock: Callable[[], float] = time.monotonic,
        enable_reaper_timer: bool = True,
    ) -> None:
        self._idle_ttl_seconds = max(5.0, float(idle_ttl_seconds))
        self._max_reused_turns = max(1, int(max_reused_turns))
        self._max_pool_size = max(1, int(max_pool_size))
        self._clock = clock
        self._enable_reaper_timer = bool(enable_reaper_timer)
        self._lock = threading.Lock()
        self._entries: dict[str, _WarmVoiceEntry] = {}
        self._reaper_timer: threading.Timer | None = None

    def _schedule_reaper_unlocked(self) -> None:
        if not self._enable_reaper_timer or not self._entries:
            return
        if self._reaper_timer is not None and self._reaper_timer.is_alive():
            return
        interval = min(30.0, max(5.0, self._idle_ttl_seconds / 3.0))
        timer = threading.Timer(interval, self._reap_timer_cb)
        timer.daemon = True
        timer.name = "orin-warm-voice-reaper"
        self._reaper_timer = timer
        timer.start()

    def _reap_timer_cb(self) -> None:
        self.reap_expired()
        with self._lock:
            self._reaper_timer = None
            if self._entries:
                self._schedule_reaper_unlocked()

    def _collect_expired_unlocked(self, now: float) -> list[Any]:
        expired_handles: list[Any] = []
        for conv_id in list(self._entries.keys()):
            entry = self._entries[conv_id]
            alive_fn = getattr(entry.handle, "is_alive", None)
            is_alive = bool(alive_fn()) if callable(alive_fn) else True
            if (now - entry.parked_at) >= self._idle_ttl_seconds or not is_alive:
                self._entries.pop(conv_id, None)
                expired_handles.append(entry.handle)
        return expired_handles

    def reap_expired(self) -> int:
        now = self._clock()
        with self._lock:
            to_close = self._collect_expired_unlocked(now)
        for handle in to_close:
            _safe_close_handle(handle)
        return len(to_close)

    def checkout(
        self,
        key: WarmVoiceSessionKey,
        *,
        executor: Any,
        cancel_check: Callable[[], bool],
        deadline_monotonic: float,
        on_waiting_slot: Callable[..., None] | None = None,
    ) -> tuple[Any, int, str] | None:
        """Check out a matching warm handle and rebind it for the next voice turn.

        Returns ``(handle, next_reused_turns, last_memory_fingerprint)`` or ``None``.
        """
        conv_id = str(key.conversation_id or "").strip()
        if not conv_id:
            return None

        now = self._clock()
        stale_handles: list[Any] = []
        entry: _WarmVoiceEntry | None = None
        with self._lock:
            stale_handles.extend(self._collect_expired_unlocked(now))
            existing = self._entries.pop(conv_id, None)
            if existing is not None:
                if existing.key != key or existing.reused_turns >= self._max_reused_turns:
                    stale_handles.append(existing.handle)
                else:
                    entry = existing

        for stale in stale_handles:
            _safe_close_handle(stale)

        if entry is None:
            return None

        rebind_fn = getattr(entry.handle, "rebind_for_next_turn", None)
        if not callable(rebind_fn):
            _safe_close_handle(entry.handle)
            return None

        try:
            ok = bool(
                rebind_fn(
                    executor=executor,
                    cancel_check=cancel_check,
                    deadline_monotonic=deadline_monotonic,
                    on_waiting_slot=on_waiting_slot,
                )
            )
        except Exception:  # noqa: BLE001
            _LOGGER.debug("warm voice CLI rebind failed for %s", conv_id, exc_info=True)
            ok = False

        if not ok:
            _safe_close_handle(entry.handle)
            return None

        return entry.handle, entry.reused_turns + 1, entry.last_memory_fingerprint

    def park(
        self,
        key: WarmVoiceSessionKey,
        handle: Any,
        *,
        reused_turns: int = 0,
        last_memory_fingerprint: str = "",
    ) -> bool:
        """Park a live ``NativeTurnHandle`` after a clean voice turn completes."""
        conv_id = str(key.conversation_id or "").strip()
        if not conv_id or handle is None:
            return False
        if reused_turns >= self._max_reused_turns:
            return False

        park_fn = getattr(handle, "park_for_reuse", None)
        if not callable(park_fn):
            return False
        try:
            if not bool(park_fn()):
                return False
        except Exception:  # noqa: BLE001
            _LOGGER.debug("warm voice CLI park_for_reuse failed for %s", conv_id, exc_info=True)
            return False

        now = self._clock()
        evicted: list[Any] = []
        with self._lock:
            evicted.extend(self._collect_expired_unlocked(now))
            prev = self._entries.pop(conv_id, None)
            if prev is not None and prev.handle is not handle:
                evicted.append(prev.handle)
            while len(self._entries) >= self._max_pool_size:
                oldest_cid = min(
                    self._entries,
                    key=lambda cid: self._entries[cid].parked_at,
                )
                old_entry = self._entries.pop(oldest_cid)
                evicted.append(old_entry.handle)
            self._entries[conv_id] = _WarmVoiceEntry(
                key=key,
                handle=handle,
                parked_at=now,
                reused_turns=int(reused_turns),
                last_memory_fingerprint=str(last_memory_fingerprint or ""),
            )
            self._schedule_reaper_unlocked()

        for old_handle in evicted:
            _safe_close_handle(old_handle)
        return True

    def invalidate_conversation(self, conversation_id: str) -> bool:
        """Close and evict any parked handle for ``conversation_id``."""
        conv_id = str(conversation_id or "").strip()
        if not conv_id:
            return False
        with self._lock:
            entry = self._entries.pop(conv_id, None)
        if entry is None:
            return False
        _safe_close_handle(entry.handle)
        return True

    def close_all(self) -> int:
        """Close all parked handles (called on worker shutdown or test teardown)."""
        with self._lock:
            entries = list(self._entries.values())
            self._entries.clear()
            timer = self._reaper_timer
            self._reaper_timer = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:  # noqa: BLE001
                pass
        for entry in entries:
            _safe_close_handle(entry.handle)
        return len(entries)

    def size(self) -> int:
        with self._lock:
            return len(self._entries)


WARM_VOICE_CLI_POOL = WarmVoiceCliPool()

__all__ = [
    "DEFAULT_WARM_VOICE_IDLE_TTL_SECONDS",
    "DEFAULT_WARM_VOICE_MAX_POOL_SIZE",
    "DEFAULT_WARM_VOICE_MAX_REUSED_TURNS",
    "WARM_VOICE_CLI_POOL",
    "WarmVoiceCliPool",
    "WarmVoiceSessionKey",
    "fingerprint_text",
    "fingerprint_tool_names",
]
