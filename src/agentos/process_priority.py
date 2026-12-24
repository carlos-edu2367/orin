"""Optional low priority for everything the agents run (``performance.lowPriority.enabled``).

Only the services that run agents (the worker and the scheduler) lower themselves; the API that serves the interface
stays as it is. Windows gives a child the priority class of a BELOW_NORMAL parent, and POSIX children inherit the nice
value, so shell commands, model CLIs, MCP servers, hooks and whatever they start follow without each launch site having
to ask for it. BELOW_NORMAL and not IDLE: an agent still gets every cycle nobody else wants, and a model turn does not
starve into a timeout while a game holds the CPU.
"""
from __future__ import annotations

import logging
import os
import threading
from types import SimpleNamespace
from typing import Any

from agentos.settings.keys_performance import is_low_priority_enabled
from agentos.settings.paths import SettingsPaths

_LOGGER = logging.getLogger(__name__)

NORMAL_PRIORITY_CLASS = 0x00000020
IDLE_PRIORITY_CLASS = 0x00000040
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
_PROCESS_SET_INFORMATION = 0x0200
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
POSIX_LOW_NICE = 10
POLL_SECONDS = 2.0


def _kernel32() -> Any:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.GetPriorityClass.restype = wintypes.DWORD
    kernel32.GetPriorityClass.argtypes = [wintypes.HANDLE]
    kernel32.SetPriorityClass.restype = wintypes.BOOL
    kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    return kernel32


def _apply_windows(low: bool) -> bool:
    from agentos.hooks.processes import _close_handles, _windows_descendants

    kernel32 = _kernel32()
    wanted, replaced = (
        (BELOW_NORMAL_PRIORITY_CLASS, NORMAL_PRIORITY_CLASS)
        if low
        else (NORMAL_PRIORITY_CLASS, BELOW_NORMAL_PRIORITY_CLASS)
    )
    applied = bool(kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), wanted))
    # What is already running follows too: the person turns this on because something is slow right now.
    descendants = _windows_descendants(
        SimpleNamespace(pid=os.getpid()),
        access=_PROCESS_SET_INFORMATION | _PROCESS_QUERY_LIMITED_INFORMATION,
    )
    try:
        for handle in descendants.values():
            # A program that chose another priority for itself (a browser's background tab) keeps it.
            if kernel32.GetPriorityClass(handle) == replaced:
                kernel32.SetPriorityClass(handle, wanted)
    finally:
        _close_handles(descendants)
    return applied


def _apply_posix(low: bool) -> bool:
    try:
        os.setpriority(os.PRIO_PROCESS, 0, POSIX_LOW_NICE if low else 0)
    except PermissionError:
        # POSIX lets a process lower itself but not come back; the next start of Orin is back to normal.
        _LOGGER.info("the normal priority returns when Orin restarts")
        return False
    return True


def set_low_priority(low: bool) -> bool:
    """Put this process and the programs it started in low priority, or back to normal. Never raises."""
    try:
        return _apply_windows(low) if os.name == "nt" else _apply_posix(low)
    except Exception:  # noqa: BLE001 - priority is a comfort: it must never stop an agent from working
        _LOGGER.warning("could not change the process priority", exc_info=True)
        return False


class LowPriorityGovernor:
    """Follows the setting while the service runs, so turning it on or off needs no restart."""

    def __init__(self) -> None:
        self._stamp: tuple[object, ...] | None = None
        self._low = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @staticmethod
    def _settings_stamp() -> tuple[object, ...]:
        paths = SettingsPaths(None)
        stamps: list[object] = []
        for layer in ("user", "managed"):
            for path in paths.files_for(layer):
                try:
                    stat = path.stat()
                    stamps.append((str(path), stat.st_mtime_ns, stat.st_size))
                except OSError:
                    stamps.append((str(path), None))
        return tuple(stamps)

    def refresh(self) -> None:
        stamp = self._settings_stamp()
        if stamp == self._stamp:
            return
        self._stamp = stamp
        low = is_low_priority_enabled()
        if low != self._low:
            self._low = low
            set_low_priority(low)
            _LOGGER.info("agents now run with %s priority", "low" if low else "normal")

    def start(self) -> None:
        """Apply the setting before the first agent runs, then keep following it."""
        self._safe_refresh()
        self._thread = threading.Thread(target=self._run, name="orin-low-priority", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(POLL_SECONDS):
            self._safe_refresh()

    def _safe_refresh(self) -> None:
        try:
            self.refresh()
        except Exception:  # noqa: BLE001
            _LOGGER.debug("could not read the low priority setting", exc_info=True)


def follow_low_priority_setting() -> LowPriorityGovernor:
    governor = LowPriorityGovernor()
    governor.start()
    return governor


__all__ = ["LowPriorityGovernor", "follow_low_priority_setting", "set_low_priority"]
