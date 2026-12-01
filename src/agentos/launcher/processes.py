"""Child process supervision, with no orphans as a hard requirement.

Two independent mechanisms, because on Windows one is not enough:

* **Graceful** — each child is created in its own process group, so it can be
  sent a console break and shut itself down properly while the launcher's own
  Ctrl+C stays under the launcher's control.
* **Guaranteed** — every child is assigned to a job object created with
  ``KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK``. The kernel closes that handle when the launcher exits,
  by any route including a hard kill, and everything inside the job dies with
  it. Grandchildren count: a process spawned by a child inherits the job unless its creator explicitly passes ``CREATE_BREAKAWAY_FROM_JOB`` (used only by ``orin update --apply --detach``), which
  is what stops an npm shim or a gateway from surviving its parent.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import signal
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic, sleep
from typing import Sequence

from .log_rotation import PipeLogPump, RotatingByteLogWriter, tail_file

_WINDOWS = os.name == "nt"


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_ulonglong)
        for name in (
            "ReadOperationCount",
            "WriteOperationCount",
            "OtherOperationCount",
            "ReadTransferCount",
            "WriteTransferCount",
            "OtherTransferCount",
        )
    ]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _win32_kernel32():  # noqa: ANN202 - ctypes handle
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.TerminateJobObject.restype = wintypes.BOOL
    kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.GetConsoleProcessList.restype = wintypes.DWORD
    kernel32.GetConsoleProcessList.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]
    return kernel32


class ProcessGroup:
    """Owns every process the launcher starts.

    On non-Windows platforms this degrades to per-process session groups, which
    is the established way to terminate a tree there.
    """

    def __init__(self, *, allow_breakaway: bool = True) -> None:
        self._allow_breakaway = allow_breakaway
        self._job = self._create_job(allow_breakaway=allow_breakaway) if _WINDOWS else None

    @staticmethod
    def _create_job(*, allow_breakaway: bool = True) -> int | None:
        try:
            kernel32 = _win32_kernel32()
            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                return None
            try:
                information = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
                flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                if allow_breakaway:
                    flags |= 0x0800  # JOB_OBJECT_LIMIT_BREAKAWAY_OK
                information.BasicLimitInformation.LimitFlags = flags
                if not kernel32.SetInformationJobObject(
                    job, 9, ctypes.byref(information), ctypes.sizeof(information)
                ):
                    kernel32.CloseHandle(job)
                    return None
                return int(job)
            except Exception:
                kernel32.CloseHandle(job)
                raise
        except Exception:
            # Losing the job object costs the guarantee, not the launcher. The
            # graceful path still terminates every child it knows about.
            return None

    def adopt(self, pid: int, *, root_handle: int | None = None) -> bool:
        if self._job is None:
            return False
        try:
            kernel32 = _win32_kernel32()
            assigned = False
            # PROCESS_SET_QUOTA | PROCESS_TERMINATE
            handle = kernel32.OpenProcess(0x0100 | 0x0001, False, pid)
            if handle:
                try:
                    assigned = bool(kernel32.AssignProcessToJobObject(self._job, handle))
                finally:
                    kernel32.CloseHandle(handle)
            descendants_assigned = 0
            try:
                from agentos.hooks.processes import _assign_descendants_to_job

                descendants_assigned = _assign_descendants_to_job(
                    kernel32, self._job, pid, root_handle=root_handle
                )
            except Exception:
                descendants_assigned = 0
            return bool(assigned or descendants_assigned > 0)
        except Exception:
            return False

    def terminate_all(self) -> None:
        """Kill anything still inside the job. Used only as a backstop."""
        if self._job is None:
            return
        try:
            _win32_kernel32().TerminateJobObject(self._job, 1)
        except Exception:
            pass

    def close(self) -> None:
        if self._job is None:
            return
        try:
            _win32_kernel32().CloseHandle(self._job)
        except Exception:
            pass
        finally:
            self._job = None


def _attached_to_console() -> bool:
    """Whether this process has a console, visible or the hidden one CREATE_NO_WINDOW gives it.

    A child that inherits that console opens no window of its own, and a Ctrl+Break from this process reaches it.
    A process with no console at all (a GUI interpreter) must keep CREATE_NO_WINDOW, or the child would open a window.
    Any failure answers False, which keeps the flag.
    """
    try:
        attached = (wintypes.DWORD * 2)()
        return _win32_kernel32().GetConsoleProcessList(attached, 2) > 0
    except Exception:
        return False


@dataclass
class SupervisedProcess:
    """One child, its log file, and the last thing it said before dying."""

    name: str
    command: tuple[str, ...]
    log_path: Path
    process: subprocess.Popen[bytes] | None = None
    log_max_bytes: int | None = field(default=None, repr=False)
    log_backup_count: int | None = field(default=None, repr=False)
    _log_writer: RotatingByteLogWriter | None = field(default=None, repr=False)
    _log_pump: PipeLogPump | None = field(default=None, repr=False)

    @property
    def pid(self) -> int | None:
        return self.process.pid if self.process is not None else None

    def start(self, *, environment: dict[str, str], cwd: Path, group: ProcessGroup) -> None:
        self._close_log()
        writer = RotatingByteLogWriter(
            self.log_path,
            max_bytes=self.log_max_bytes,
            backup_count=self.log_backup_count,
        )
        spawned: subprocess.Popen[bytes] | None = None
        try:
            writer.write(f"\n--- {self.name} started ---\n".encode())
            creation_flags = 0
            if _WINDOWS:
                creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP
                if not _attached_to_console():
                    creation_flags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
            spawned = subprocess.Popen(  # noqa: S603 - command comes from the runtime profile, never from user input
                list(self.command),
                cwd=str(cwd),
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=creation_flags,
                start_new_session=not _WINDOWS,
                close_fds=True,
            )
            self.process = spawned
            stdout = getattr(spawned, "stdout", None)
            if stdout is not None:
                pump = PipeLogPump(stdout, writer, name=self.name)
                self._log_writer = writer
                self._log_pump = pump
            else:
                writer.close()
                self._log_writer = None
                self._log_pump = None
        except Exception:
            if spawned is not None:
                _cleanup_aborted_process(spawned)
                self.process = None
            writer.close()
            raise
        try:
            group.adopt(self.process.pid, root_handle=getattr(self.process, "_handle", None))
        except TypeError:
            group.adopt(self.process.pid)

    def exited(self) -> int | None:
        if self.process is None:
            return None
        return self.process.poll()

    def is_running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def tail(self, lines: int = 12) -> str:
        """The end of this child's log, for an error message worth reading."""
        pump = self._log_pump
        if self.exited() is not None and pump is not None:
            pump.join(timeout=2.0)
        return "\n".join(tail_file(self.log_path, lines))

    def stop(self, *, grace: float = 8.0) -> None:
        process = self.process
        if process is None:
            self._close_log()
            return
        if process.poll() is None:
            self._interrupt(process)
            if not self._wait(process, grace):
                process.terminate()
                if not self._wait(process, 3.0):
                    process.kill()
                    self._wait(process, 2.0)
        self._close_log()

    @staticmethod
    def _interrupt(process: subprocess.Popen[bytes]) -> None:
        try:
            if _WINDOWS:
                os.kill(process.pid, signal.CTRL_BREAK_EVENT)
            else:
                process.send_signal(signal.SIGTERM)
        except (OSError, ValueError):
            pass

    @staticmethod
    def _wait(process: subprocess.Popen[bytes], timeout: float) -> bool:
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            if process.poll() is not None:
                return True
            sleep(0.1)
        return process.poll() is not None

    def _close_log(self) -> None:
        pump, self._log_pump = self._log_pump, None
        writer, self._log_writer = self._log_writer, None
        if pump is not None:
            pump.join(timeout=2.0)
        if writer is not None:
            writer.close()


def _cleanup_aborted_process(process: subprocess.Popen[bytes]) -> None:
    """Terminate a freshly spawned process when log pump setup fails after Popen."""
    stdout = getattr(process, "stdout", None)
    if stdout is not None:
        try:
            stdout.close()
        except (OSError, ValueError):
            pass
    try:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                process.kill()
                try:
                    process.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
    except (OSError, ValueError):
        pass


def child_environment(base: dict[str, str] | None, overrides: dict[str, str]) -> dict[str, str]:
    """Environment for a child, built from the launcher's own.

    Secrets travel here and only here — never on a command line, where any other
    user on the machine can read them out of the process table.
    """
    environment = dict(base if base is not None else os.environ)
    environment.update(overrides)
    environment.setdefault("PYTHONIOENCODING", "utf-8")
    environment.setdefault("PYTHONUNBUFFERED", "1")
    return environment


def running_under_frozen_build() -> bool:
    return bool(getattr(sys, "frozen", False))


def format_command(command: Sequence[str]) -> str:
    return " ".join(command)


__all__ = [
    "IO_COUNTERS",
    "JOBOBJECT_BASIC_LIMIT_INFORMATION",
    "JOBOBJECT_EXTENDED_LIMIT_INFORMATION",
    "ProcessGroup",
    "SupervisedProcess",
    "child_environment",
    "format_command",
    "running_under_frozen_build",
]
