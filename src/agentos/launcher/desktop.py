"""Launching the Electron shell without moving launcher ownership into Node."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from agentos.installation import OrinPaths, RuntimeProfile

from .desktop_status import DesktopStatusWriter
from .log_rotation import PipeLogPump, RotatingByteLogWriter


class DesktopUnavailable(RuntimeError):
    """Electron has not been installed or its packaged executable is missing."""


@dataclass(slots=True)
class DesktopProcess:
    process: subprocess.Popen[bytes]
    log_path: Path
    _log_pump: PipeLogPump | None = None
    _log_writer: RotatingByteLogWriter | None = None

    def close_logs(self, timeout: float = 2.0) -> None:
        pump, self._log_pump = self._log_pump, None
        writer, self._log_writer = self._log_writer, None
        if pump is not None:
            pump.join(timeout=timeout)
        if writer is not None:
            writer.close()


def launch_desktop(
    paths: OrinPaths,
    profile: RuntimeProfile,
    status: DesktopStatusWriter,
    *,
    devtools: bool = False,
    focus_only: bool = False,
    background: bool = False,
    capture_logs: bool = True,
) -> DesktopProcess:
    """Start Electron with a status file it can read, never through a shell."""
    command = list(_electron_command(profile))
    command.extend(["--status-file", str(status.path)])
    if devtools:
        command.append("--devtools")
    if focus_only:
        command.append("--focus-only")
    if background:
        command.append("--background")

    log_path = paths.logs / "desktop.log"
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    if focus_only or not capture_logs:
        process = subprocess.Popen(  # noqa: S603 - paths come from this installation, never a renderer or CLI string
            command,
            cwd=str(_desktop_working_directory(profile)),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=creationflags,
        )
        return DesktopProcess(process, log_path)

    writer = RotatingByteLogWriter(log_path)
    process: subprocess.Popen[bytes] | None = None
    try:
        process = subprocess.Popen(  # noqa: S603 - paths come from this installation, never a renderer or CLI string
            command,
            cwd=str(_desktop_working_directory(profile)),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            close_fds=True,
            creationflags=creationflags,
        )
        stdout = getattr(process, "stdout", None)
        if stdout is not None:
            pump = PipeLogPump(stdout, writer, name="desktop")
            return DesktopProcess(process, log_path, _log_pump=pump, _log_writer=writer)
    except Exception:
        if process is not None:
            _cleanup_aborted_process(process)
        writer.close()
        raise

    writer.close()
    return DesktopProcess(process, log_path)


def _cleanup_aborted_process(process: subprocess.Popen[bytes]) -> None:
    """Terminate a freshly spawned process if pump setup fails right after Popen."""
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


def focus_desktop(paths: OrinPaths, profile: RuntimeProfile) -> bool:
    """Ask Electron's single-instance handler to restore its existing window."""
    status_path = paths.run / DesktopStatusWriter.filename
    if not status_path.is_file():
        return False
    try:
        launch_desktop(paths, profile, _StatusPath(status_path), focus_only=True)
    except DesktopUnavailable:
        return False
    return True


def open_or_focus_desktop(
    paths: OrinPaths,
    profile: RuntimeProfile,
    *,
    url: str | None = None,
    devtools: bool = False,
) -> bool:
    """Restore an existing Electron window or open a new one attached to the running server.

    Unlike ``--focus-only`` (which silently exits if Electron was previously
    closed while the backend kept running), launching Electron without
    ``--focus-only`` focuses the existing window via ``second-instance`` when
    Electron is alive, or opens a fresh window immediately when it is not.
    """
    status_path = paths.run / DesktopStatusWriter.filename
    if url:
        status_path = DesktopStatusWriter.write_ready_snapshot(
            paths,
            url=url,
            restart_command=profile.launcher_command(),
        )
    elif not status_path.is_file():
        return False
    try:
        launch_desktop(
            paths,
            profile,
            _StatusPath(status_path),
            devtools=devtools,
            focus_only=False,
            capture_logs=False,
        )
    except DesktopUnavailable:
        return False
    return True


class _StatusPath:
    """Only the path is needed when requesting focus from a second CLI call."""

    def __init__(self, path: Path) -> None:
        self.path = path


def _desktop_root(profile: RuntimeProfile) -> Path:
    return (profile.repository or profile.root) / "desktop"


def _desktop_working_directory(profile: RuntimeProfile) -> Path:
    """Return an existing directory owned by the Electron host.

    A frozen launcher is placed in ``resources/runtime`` while Electron Builder
    puts ``Orin Desktop.exe`` in the ``win-unpacked`` root.  The development
    package, in contrast, needs its ``desktop`` directory for Electron's app
    entrypoint.  Using the development path for both made ``subprocess.Popen``
    fail with WinError 267 before Electron could show its startup window.
    """
    if profile.repository is not None:
        return _desktop_root(profile)
    if getattr(__import__("sys"), "frozen", False):
        return profile.root.parent.parent
    return profile.root


def _electron_command(profile: RuntimeProfile) -> tuple[str, ...]:
    configured = os.getenv("ORIN_ELECTRON_EXECUTABLE")
    if configured:
        executable = Path(configured).expanduser()
        if executable.is_file():
            return (str(executable),)
        raise DesktopUnavailable(f"ORIN_ELECTRON_EXECUTABLE does not exist: {executable}")

    root = _desktop_root(profile)
    if profile.repository is not None:
        executable = root / "node_modules" / ".bin" / ("electron.cmd" if os.name == "nt" else "electron")
        if executable.is_file():
            return (str(executable), str(root))
        raise DesktopUnavailable(
            "Electron is not installed. Run 'npm --prefix desktop install' once, then run 'orin --desktop' again."
        )

    # In the packaged Electron layout, ``orin.exe`` lives in
    # ``resources/runtime`` while the host executable is one level above in
    # ``resources``. Electron Builder keeps ``Orin Desktop.exe`` at the root of
    # ``win-unpacked``, two levels above the frozen runtime. Development keeps
    # using the local Electron binary above.
    host_root = profile.root.parent.parent if getattr(__import__("sys"), "frozen", False) else profile.root
    executable = host_root / "Orin Desktop.exe" if os.name == "nt" else host_root / "Orin Desktop"
    if executable.is_file():
        return (str(executable),)
    raise DesktopUnavailable(
        f"The Orin Desktop shell is missing ({executable}). Reinstall Orin Desktop or set ORIN_ELECTRON_EXECUTABLE."
    )


__all__ = ["DesktopProcess", "DesktopUnavailable", "focus_desktop", "launch_desktop", "open_or_focus_desktop"]
