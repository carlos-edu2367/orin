"""Thread-safe signal bus bridging synchronous persistence writers and async stream loops (Etapa 3.20 / R-72).

Synchronous storage writes in Orin often execute inside threadpools or
background worker threads, whereas stream subscribers run on asyncio event loops.
Never call ``asyncio.Event.set()`` directly across threads; ``ActivitySignalBus``
records ``(loop, event)`` pairs under a ``threading.Lock`` and wakes each loop
via ``loop.call_soon_threadsafe(event.set)``.

For multi-process deployments (API + background worker processes), ``notify``
also touches ``data/run/activity.pulse`` on a best-effort basis, explicitly
tolerating transient ``PermissionError`` / ``OSError`` on Windows (DT-07).
"""
from __future__ import annotations

import asyncio
import os
import threading
import time
from pathlib import Path
from typing import Iterable


def _default_pulse_path() -> Path:
    data_dir = os.getenv("ORIN_DATA_DIR", "").strip()
    base = Path(data_dir) if data_dir else Path("data")
    return base / "run" / "activity.pulse"


class ActivitySignalBus:
    """In-process thread-safe wakeups + best-effort cross-process pulse file."""

    def __init__(self, *, pulse_path: Path | None = None, poll_interval_seconds: float = 0.35) -> None:
        self._lock = threading.Lock()
        self._waiters: dict[str, set[tuple[asyncio.AbstractEventLoop, asyncio.Event]]] = {}
        self._generations: dict[str, int] = {}
        self._consumed_generations: dict[str, int] = {}
        self._pulse_path: Path | None = pulse_path if pulse_path is not None else _default_pulse_path()
        self._poll_interval = max(0.02, float(poll_interval_seconds))

    def generation(self, key: str) -> int:
        """Return the current monotonic notification generation for ``key``."""
        with self._lock:
            return self._generations.get(key, 0)

    @property
    def pulse_path(self) -> Path | None:
        return self._pulse_path

    def _read_pulse_mtime(self) -> int:
        if self._pulse_path is None:
            return 0
        try:
            return self._pulse_path.stat().st_mtime_ns
        except OSError:
            return 0

    def _touch_pulse(self) -> None:
        if self._pulse_path is None:
            return
        try:
            self._pulse_path.parent.mkdir(parents=True, exist_ok=True)
            with self._pulse_path.open("a", encoding="utf-8") as fh:
                fh.flush()
            now_ns = time.time_ns()
            os.utime(self._pulse_path, ns=(now_ns, now_ns))
        except (PermissionError, OSError):
            # DT-07: Windows Defender or concurrent writers may momentarily lock the pulse file.
            # Never fail a DB commit or activity write because of the pulse hint.
            return

    def notify(
        self,
        key: str,
        *,
        extra_keys: Iterable[str] = (),
        touch_pulse: bool = True,
    ) -> int:
        """Wake all waiters registered for ``key`` (and ``extra_keys``) from any thread."""
        keys = [key, *extra_keys]
        targets: list[tuple[str, asyncio.AbstractEventLoop, asyncio.Event]] = []
        with self._lock:
            for k in keys:
                if not k:
                    continue
                self._generations[k] = self._generations.get(k, 0) + 1
                bucket = self._waiters.get(k)
                if bucket:
                    for loop, evt in list(bucket):
                        targets.append((k, loop, evt))

        woken = 0
        dead: list[tuple[str, asyncio.AbstractEventLoop, asyncio.Event]] = []
        for k, loop, evt in targets:
            try:
                if loop.is_closed():
                    dead.append((k, loop, evt))
                    continue
                loop.call_soon_threadsafe(evt.set)
                woken += 1
            except RuntimeError:
                dead.append((k, loop, evt))

        if dead:
            with self._lock:
                for k, loop, evt in dead:
                    bucket = self._waiters.get(k)
                    if bucket is not None:
                        bucket.discard((loop, evt))
                        if not bucket:
                            self._waiters.pop(k, None)

        if touch_pulse:
            self._touch_pulse()
        return woken

    async def wait(
        self,
        key: str,
        *,
        timeout: float = 15.0,
        poll_interval_seconds: float | None = None,
        since_generation: int | None = None,
    ) -> bool:
        """Wait until ``notify(key)`` is called, pulse mtime advances, or ``timeout`` expires.

        When ``since_generation`` is supplied (or a notification arrived after the
        previous wait completed), returns immediately to eliminate missed-wakeup races.
        """
        loop = asyncio.get_running_loop()
        event = asyncio.Event()
        entry = (loop, event)
        with self._lock:
            current_gen = self._generations.get(key, 0)
            if since_generation is not None:
                if current_gen > since_generation:
                    self._consumed_generations[key] = max(self._consumed_generations.get(key, 0), current_gen)
                    return True
            else:
                consumed = self._consumed_generations.get(key, 0)
                if current_gen > consumed:
                    self._consumed_generations[key] = current_gen
                    return True
            self._waiters.setdefault(key, set()).add(entry)

        step = self._poll_interval if poll_interval_seconds is None else max(0.01, float(poll_interval_seconds))
        deadline = time.monotonic() + max(0.0, float(timeout))
        initial_mtime = self._read_pulse_mtime()
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                wait_slice = min(remaining, step)
                try:
                    await asyncio.wait_for(event.wait(), timeout=wait_slice)
                    with self._lock:
                        self._consumed_generations[key] = max(
                            self._consumed_generations.get(key, 0),
                            self._generations.get(key, 0),
                        )
                    return True
                except asyncio.TimeoutError:
                    current_mtime = self._read_pulse_mtime()
                    if current_mtime and current_mtime != initial_mtime:
                        return True
        finally:
            with self._lock:
                bucket = self._waiters.get(key)
                if bucket is not None:
                    bucket.discard(entry)
                    if not bucket:
                        self._waiters.pop(key, None)


_DEFAULT_BUS_LOCK = threading.Lock()
_DEFAULT_BUS: ActivitySignalBus | None = None


def get_activity_signal_bus() -> ActivitySignalBus:
    global _DEFAULT_BUS
    with _DEFAULT_BUS_LOCK:
        if _DEFAULT_BUS is None:
            _DEFAULT_BUS = ActivitySignalBus()
        return _DEFAULT_BUS


def set_activity_signal_bus(bus: ActivitySignalBus | None) -> ActivitySignalBus | None:
    global _DEFAULT_BUS
    with _DEFAULT_BUS_LOCK:
        previous = _DEFAULT_BUS
        _DEFAULT_BUS = bus
        return previous
