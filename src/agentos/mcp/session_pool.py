"""Exclusive-checkout pool and idle reaper for stdio MCP client sessions (R-41).

A stdio MCP server speaks line-delimited JSON-RPC over a single stdin/stdout pipe, so two
concurrent tool calls must NEVER share the same ``McpClient`` instance. This pool lends
idle sessions exclusively (checkout/release), isolates them by
``(user_id, server_id, normalized_workspace_root, config_fingerprint)``, rebinds/clears
``elicitation_handler`` on every checkout and release so callbacks never leak across turns,
evicts the least-recently-used idle session at ``MAX_STDIO_MCP_SESSIONS``, and reaps idle
sessions past ``MCP_IDLE_TTL_SECONDS``.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable, Mapping

from .models import McpServerConfig

MCP_IDLE_TTL_SECONDS: float = 300.0
MCP_REAP_INTERVAL_SECONDS: float = 30.0
MAX_STDIO_MCP_SESSIONS: int = 12

PoolKey = tuple[str, str, str, str]


def normalize_workspace_root(workspace_root: str | os.PathLike[str] | None) -> str:
    if not workspace_root:
        return ""
    raw = os.fspath(workspace_root).strip()
    if not raw:
        return ""
    try:
        resolved = str(Path(raw).resolve())
    except OSError:
        resolved = os.path.abspath(raw)
    return os.path.normcase(os.path.normpath(resolved))


def compute_config_fingerprint(
    config: McpServerConfig,
    secrets: Mapping[str, str] | None = None,
) -> str:
    """Canonical SHA-256 fingerprint of command, args, cwd, transport/url and secrets."""
    secret_items = sorted(
        ((str(k), str(v)) for k, v in (secrets or {}).items()),
        key=lambda item: item[0],
    )
    payload = {
        "transport": config.transport.value,
        "command": str(config.command or ""),
        "args": [str(arg) for arg in (config.args or ())],
        "cwd": str(config.cwd or ""),
        "url": str(config.url or ""),
        "secrets": secret_items,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def make_pool_key(
    *,
    user_id: str | None,
    config: McpServerConfig,
    workspace_root: str | os.PathLike[str] | None,
    secrets: Mapping[str, str] | None = None,
) -> PoolKey:
    owner = str(user_id or config.user_id or "local").strip() or "local"
    norm_ws = normalize_workspace_root(workspace_root or config.cwd)
    fingerprint = compute_config_fingerprint(config, secrets)
    return (owner, str(config.server_id), norm_ws, fingerprint)


def _is_client_alive(client: Any) -> bool:
    if client is None:
        return False
    if getattr(client, "is_closed", False):
        return False
    transport = getattr(client, "_transport", None)
    if transport is not None:
        if getattr(transport, "closed", False):
            return False
        if hasattr(transport, "_process"):
            proc = getattr(transport, "_process", None)
            if proc is None:
                return False
            poll = getattr(proc, "poll", None)
            if callable(poll):
                try:
                    if poll() is not None:
                        return False
                except Exception:
                    return False
    return True


def _bind_elicitation(
    client: Any,
    elicitation_handler: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None,
) -> None:
    setter = getattr(client, "set_elicitation_handler", None)
    if callable(setter):
        try:
            setter(elicitation_handler)
        except Exception:
            pass


def _close_quietly(client: Any) -> None:
    _bind_elicitation(client, None)
    close_fn = getattr(client, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:
            pass


@dataclass(eq=False)
class _PooledSession:
    key: PoolKey
    client: Any
    poolable: bool
    last_used_at: float
    created_at: float
    reused_count: int = 0


class McpSessionPool:
    """Exclusive-checkout pool for MCP sessions with LRU cap and idle reaping."""

    def __init__(
        self,
        *,
        idle_ttl_seconds: float = MCP_IDLE_TTL_SECONDS,
        reap_interval_seconds: float = MCP_REAP_INTERVAL_SECONDS,
        max_sessions: int = MAX_STDIO_MCP_SESSIONS,
        clock: Callable[[], float] = time.monotonic,
        start_reaper: bool = True,
    ) -> None:
        self._idle_ttl_seconds = max(0.0, float(idle_ttl_seconds))
        self._reap_interval_seconds = max(0.05, float(reap_interval_seconds))
        self._max_sessions = max(1, int(max_sessions))
        self._clock = clock
        self._lock = threading.Lock()
        self._idle: dict[PoolKey, list[_PooledSession]] = {}
        self._checked_out: set[_PooledSession] = set()
        self._closed = False
        self._reaped_total = 0
        self._evicted_total = 0
        self._stop_event = threading.Event()
        self._reaper_thread: threading.Thread | None = None
        if start_reaper:
            self._reaper_thread = threading.Thread(
                target=self._reaper_loop,
                name="orin-mcp-session-reaper",
                daemon=True,
            )
            self._reaper_thread.start()

    def _total_sessions_locked(self) -> int:
        return len(self._checked_out) + sum(len(bucket) for bucket in self._idle.values())

    def _evict_lru_idle_locked(self) -> _PooledSession | None:
        oldest_key: PoolKey | None = None
        oldest_idx: int = -1
        oldest_ts: float = float("inf")
        for key, bucket in self._idle.items():
            for idx, session in enumerate(bucket):
                if session.last_used_at < oldest_ts:
                    oldest_ts = session.last_used_at
                    oldest_key = key
                    oldest_idx = idx
        if oldest_key is None or oldest_idx < 0:
            return None
        bucket = self._idle[oldest_key]
        evicted = bucket.pop(oldest_idx)
        if not bucket:
            self._idle.pop(oldest_key, None)
        self._evicted_total += 1
        return evicted

    def acquire(
        self,
        key: PoolKey,
        factory: Callable[[], Any],
        *,
        poolable: bool = True,
        elicitation_handler: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
    ) -> _PooledSession:
        to_close: list[Any] = []
        reused: _PooledSession | None = None
        effective_poolable = bool(poolable)

        with self._lock:
            if self._closed:
                raise RuntimeError("McpSessionPool is closed")

            if effective_poolable:
                bucket = self._idle.get(key)
                while bucket:
                    candidate = bucket.pop()
                    if not bucket:
                        self._idle.pop(key, None)
                    if _is_client_alive(candidate.client):
                        reused = candidate
                        reused.reused_count += 1
                        self._checked_out.add(reused)
                        break
                    to_close.append(candidate.client)

            if reused is None:
                while self._total_sessions_locked() >= self._max_sessions:
                    evicted = self._evict_lru_idle_locked()
                    if evicted is None:
                        # All sessions are actively checked out: create an ephemeral session closed on release.
                        effective_poolable = False
                        break
                    to_close.append(evicted.client)

        for stale_client in to_close:
            _close_quietly(stale_client)

        if reused is not None:
            _bind_elicitation(reused.client, elicitation_handler)
            return reused

        client = factory()
        _bind_elicitation(client, elicitation_handler)
        now = self._clock()
        session = _PooledSession(
            key=key,
            client=client,
            poolable=effective_poolable,
            last_used_at=now,
            created_at=now,
        )
        with self._lock:
            if self._closed:
                _close_quietly(client)
                raise RuntimeError("McpSessionPool is closed")
            self._checked_out.add(session)
        return session

    def release(self, session: _PooledSession, *, broken: bool = False) -> None:
        _bind_elicitation(session.client, None)
        to_close: list[Any] = []
        now = self._clock()
        with self._lock:
            self._checked_out.discard(session)
            if self._closed or broken or not session.poolable or not _is_client_alive(session.client):
                to_close.append(session.client)
            else:
                while self._total_sessions_locked() >= self._max_sessions:
                    evicted = self._evict_lru_idle_locked()
                    if evicted is None:
                        to_close.append(session.client)
                        break
                    to_close.append(evicted.client)
                else:
                    session.last_used_at = now
                    self._idle.setdefault(session.key, []).append(session)
        for client in to_close:
            _close_quietly(client)

    def reap_idle(self) -> int:
        now = self._clock()
        expired: list[_PooledSession] = []
        with self._lock:
            for key in list(self._idle.keys()):
                bucket = self._idle[key]
                survivors: list[_PooledSession] = []
                for session in bucket:
                    idle_age = now - session.last_used_at
                    if idle_age > self._idle_ttl_seconds or not _is_client_alive(session.client):
                        expired.append(session)
                    else:
                        survivors.append(session)
                if survivors:
                    self._idle[key] = survivors
                else:
                    self._idle.pop(key, None)
            self._reaped_total += len(expired)
        for session in expired:
            _close_quietly(session.client)
        return len(expired)

    def _reaper_loop(self) -> None:
        while not self._stop_event.wait(self._reap_interval_seconds):
            try:
                self.reap_idle()
            except Exception:
                pass

    def stats(self) -> dict[str, int]:
        with self._lock:
            idle_count = sum(len(bucket) for bucket in self._idle.values())
            checked_out_count = len(self._checked_out)
            return {
                "idle": idle_count,
                "checked_out": checked_out_count,
                "total": idle_count + checked_out_count,
                "reaped": self._reaped_total,
                "evicted": self._evicted_total,
                "max_sessions": self._max_sessions,
            }

    def close(self) -> None:
        self._stop_event.set()
        clients: list[Any] = []
        with self._lock:
            self._closed = True
            for bucket in self._idle.values():
                for session in bucket:
                    clients.append(session.client)
            self._idle.clear()
            for session in self._checked_out:
                clients.append(session.client)
            self._checked_out.clear()
        for client in clients:
            _close_quietly(client)
        thread = self._reaper_thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)


__all__ = [
    "MAX_STDIO_MCP_SESSIONS",
    "MCP_IDLE_TTL_SECONDS",
    "MCP_REAP_INTERVAL_SECONDS",
    "McpSessionPool",
    "PoolKey",
    "compute_config_fingerprint",
    "make_pool_key",
    "normalize_workspace_root",
]
