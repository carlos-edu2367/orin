from __future__ import annotations

import io
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from agentos.installation import OrinPaths, RuntimeProfile
from agentos.launcher import cli, desktop, log_rotation, processes
from agentos.launcher.desktop import DesktopProcess, launch_desktop
from agentos.launcher.desktop_status import DesktopStatusWriter
from agentos.launcher.log_rotation import (
    LOG_BACKUP_COUNT,
    LOG_MAX_BYTES,
    PipeLogPump,
    RotatingByteLogWriter,
    follow_file,
    tail_file,
)
from agentos.launcher.processes import ProcessGroup, SupervisedProcess
from agentos.launcher.supervisor import LaunchOptions, Supervisor
from agentos.launcher.ui import Console


def _make_paths_and_profile(tmp_path: Path) -> tuple[OrinPaths, RuntimeProfile]:
    paths = OrinPaths(
        tmp_path / "config",
        tmp_path / "data",
        tmp_path / "logs",
        tmp_path / "cache",
        tmp_path / "run",
    ).ensure()
    (tmp_path / "desktop").mkdir(exist_ok=True)
    profile = RuntimeProfile(kind="development", root=tmp_path, repository=tmp_path, version="0.12.28")
    return paths, profile


def _wait_for(predicate, *, timeout: float = 5.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def test_default_rotation_constants() -> None:
    assert LOG_MAX_BYTES == 5 * 1024 * 1024
    assert LOG_BACKUP_COUNT == 4


def test_rotating_writer_enforces_max_bytes_and_backup_count(tmp_path: Path) -> None:
    log_path = tmp_path / "test.log"
    max_bytes = 1024
    backup_count = 4

    with RotatingByteLogWriter(log_path, max_bytes=max_bytes, backup_count=backup_count) as writer:
        # Write > 6x max_bytes across chunks that fit inside max_bytes.
        for idx in range(100):
            line = f"entry-{idx:04d}-" + ("x" * 60) + "\n"
            writer.write(line.encode("utf-8"))

    created = sorted(
        p.name for p in tmp_path.iterdir() if p.name.startswith("test.log") and not p.name.endswith(".lock")
    )
    expected_names = ["test.log", "test.log.1", "test.log.2", "test.log.3", "test.log.4"]
    assert created == expected_names
    assert (tmp_path / "test.log.lock").is_file()
    assert not (tmp_path / "test.log.5").exists()

    for name in expected_names:
        size = (tmp_path / name).stat().st_size
        assert 0 < size <= max_bytes

    latest_text = log_path.read_text(encoding="utf-8")
    assert "entry-0099-" in latest_text
    assert "entry-0000-" not in latest_text


def test_rotating_writer_rotates_oversized_existing_log_on_open(tmp_path: Path) -> None:
    log_path = tmp_path / "existing.log"
    log_path.write_bytes(b"old-data-" * 200)  # 1800 bytes > 512

    with RotatingByteLogWriter(log_path, max_bytes=512, backup_count=2) as writer:
        writer.write(b"fresh-entry\n")

    assert (tmp_path / "existing.log.1").is_file()
    assert (tmp_path / "existing.log.1").stat().st_size == 1800
    assert log_path.read_bytes() == b"fresh-entry\n"


def test_rotating_writer_keeps_appending_without_truncating_when_rename_denied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_path = tmp_path / "no_trunc.log"

    def deny_rename(_src, _dst):
        raise PermissionError(13, "rename blocked")

    monkeypatch.setattr(log_rotation.os, "rename", deny_rename)

    with RotatingByteLogWriter(log_path, max_bytes=64, backup_count=2) as writer:
        writer.write(b"x" * 50 + b"\n")
        writer.write(b"after-rename-denied\n")

    assert not (tmp_path / "no_trunc.log.1").exists()
    content = log_path.read_bytes()
    assert b"x" * 50 + b"\n" in content
    assert b"after-rename-denied\n" in content


def test_rotating_writer_survives_permission_error_with_cooldown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_path = tmp_path / "locked.log"
    rename_attempts = 0

    def failing_rename(_src, _dst):
        nonlocal rename_attempts
        rename_attempts += 1
        raise PermissionError(13, "locked by external reader")

    fake_clock = [100.0]
    monkeypatch.setattr(log_rotation.os, "rename", failing_rename)
    monkeypatch.setattr(log_rotation.time, "monotonic", lambda: fake_clock[0])

    with RotatingByteLogWriter(log_path, max_bytes=64, backup_count=2) as writer:
        writer.write(b"a" * 50 + b"\n")
        # Exceeds max_bytes -> triggers rotation attempt, fails rename, enters cooldown without truncating.
        writer.write(b"b" * 30 + b"\n")
        assert rename_attempts == 1

        # Within cooldown window: keeps writing without retrying rotation.
        fake_clock[0] += 1.0
        writer.write(b"c" * 30 + b"\n")
        assert rename_attempts == 1

        # After cooldown expires: retries rotation, still survives without raising or truncating.
        fake_clock[0] += log_rotation.ROTATION_RETRY_COOLDOWN_SECONDS + 0.5
        writer.write(b"d" * 30 + b"\n")
        assert rename_attempts == 2

    content = log_path.read_bytes()
    assert b"a" * 50 in content
    assert b"b" * 30 in content
    assert b"c" * 30 in content
    assert b"d" * 30 in content


def test_pipe_log_pump_works_with_bytesio_stub(tmp_path: Path) -> None:
    log_path = tmp_path / "stub.log"
    stream = io.BytesIO(b"line-1\nline-2\nline-3\n")
    with pytest.raises(io.UnsupportedOperation):
        stream.fileno()

    writer = RotatingByteLogWriter(log_path, max_bytes=4096, backup_count=2)
    pump = PipeLogPump(stream, writer, name="stub")
    pump.join(timeout=2.0)

    assert not pump.is_alive()
    assert writer.closed is True
    assert stream.closed is True
    assert log_path.read_text(encoding="utf-8") == "line-1\nline-2\nline-3\n"

    # Also prove the fallback to .read() when the stream has neither .read1 nor .fileno.
    class _ReadOnlyStream:
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = list(chunks)
            self.closed = False

        def read(self, _size: int = -1) -> bytes:
            return self._chunks.pop(0) if self._chunks else b""

        def close(self) -> None:
            self.closed = True

    fallback_log = tmp_path / "fallback.log"
    fallback_stream = _ReadOnlyStream([b"alpha\n", b"beta\n"])
    assert not hasattr(fallback_stream, "read1")
    assert not hasattr(fallback_stream, "fileno")
    fallback_writer = RotatingByteLogWriter(fallback_log, max_bytes=4096, backup_count=2)
    fallback_pump = PipeLogPump(fallback_stream, fallback_writer, name="fallback")  # type: ignore[arg-type]
    fallback_pump.join(timeout=2.0)

    assert not fallback_pump.is_alive()
    assert fallback_writer.closed is True
    assert fallback_stream.closed is True
    assert fallback_log.read_text(encoding="utf-8") == "alpha\nbeta\n"


def test_supervised_process_closes_writer_when_popen_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_path = tmp_path / "broken.log"
    created_writers: list[RotatingByteLogWriter] = []
    real_writer_cls = processes.RotatingByteLogWriter

    def tracking_writer(*args, **kwargs):
        writer = real_writer_cls(*args, **kwargs)
        created_writers.append(writer)
        return writer

    def failing_popen(*_args, **_kwargs):
        raise OSError("executable not found")

    monkeypatch.setattr(processes, "RotatingByteLogWriter", tracking_writer)
    monkeypatch.setattr(processes.subprocess, "Popen", failing_popen)

    class _FakeGroup:
        def adopt(self, pid: int, **_kwargs) -> bool:
            return True

    child = SupervisedProcess("backend", ("nonexistent-binary",), log_path)
    with pytest.raises(OSError, match="executable not found"):
        child.start(environment={}, cwd=tmp_path, group=_FakeGroup())  # type: ignore[arg-type]

    assert len(created_writers) == 1
    assert created_writers[0].closed is True
    assert child._log_writer is None
    assert child._log_pump is None


def test_supervised_process_rotates_live_child_output_on_windows(tmp_path: Path) -> None:
    log_path = tmp_path / "live.log"
    max_bytes = 16384  # > PIPE_READ_CHUNK_BYTES (8192), matching production invariant
    script = (
        "import sys, time\n"
        "for i in range(1500):\n"
        "    sys.stdout.write(f'live-line-{i:04d}-' + ('z' * 60) + '\\n')\n"
        "sys.stdout.flush()\n"
        "time.sleep(0.05)\n"
        "sys.stdout.write('live-line-final-complete\\n')\n"
        "sys.stdout.flush()\n"
    )
    group = ProcessGroup()
    child = SupervisedProcess(
        "live-test",
        (sys.executable, "-c", script),
        log_path,
        log_max_bytes=max_bytes,
        log_backup_count=4,
    )
    try:
        child.start(environment=dict(os.environ), cwd=tmp_path, group=group)
        assert _wait_for(lambda: child.exited() is not None, timeout=10.0)
        assert child.exited() == 0
        child.stop()
    finally:
        child.stop()
        group.close()

    files = sorted(
        p.name for p in tmp_path.iterdir() if p.name.startswith("live.log") and not p.name.endswith(".lock")
    )
    assert files == ["live.log", "live.log.1", "live.log.2", "live.log.3", "live.log.4"]
    assert (tmp_path / "live.log.lock").is_file()
    assert not (tmp_path / "live.log.5").exists()
    for name in files:
        size = (tmp_path / name).stat().st_size
        assert 0 < size <= max_bytes

    tail_text = child.tail(lines=5)
    assert "live-line-final-complete" in tail_text


def test_tail_file_reads_from_end_with_seek(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log_path = tmp_path / "large.log"
    # Build a ~2 MiB file whose final lines include multibyte UTF-8 characters
    # deliberately positioned across small chunk_size boundaries.
    filler_line = ("A" * 1023) + "\n"  # 1024 bytes per line
    prefix = filler_line * 2048  # 2 MiB
    final_lines = [
        f"última-{i:02d}-ação-🚀-日本語-fim-{i:02d}"
        for i in range(10)
    ]
    with open(log_path, "wb") as handle:
        handle.write(prefix.encode("utf-8"))
        handle.write(("\n".join(final_lines) + "\n").encode("utf-8"))

    file_size = log_path.stat().st_size
    assert file_size > 2 * 1024 * 1024

    bytes_read = 0
    real_open = open

    class _CountingHandle:
        def __init__(self, inner):
            self._inner = inner

        def seek(self, *args, **kwargs):
            return self._inner.seek(*args, **kwargs)

        def tell(self):
            return self._inner.tell()

        def read(self, size=-1):
            nonlocal bytes_read
            data = self._inner.read(size)
            bytes_read += len(data)
            return data

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._inner.close()

    monkeypatch.setattr("builtins.open", lambda p, *a, **kw: _CountingHandle(real_open(p, *a, **kw)))

    # Default chunk size (8192): reads only the tail chunk(s), nowhere near the 2 MiB file size.
    assert tail_file(log_path, 10) == final_lines
    assert 0 < bytes_read <= 16384

    # Small odd chunk size forces chunk splits right in the middle of 3- and 4-byte UTF-8 sequences.
    assert tail_file(log_path, 10, chunk_size=17) == final_lines
    assert tail_file(tmp_path / "missing.log", 10) == []

    monkeypatch.undo()
    empty_path = tmp_path / "empty.log"
    empty_path.write_bytes(b"")
    assert tail_file(empty_path, 5) == []

    no_nl_path = tmp_path / "no_nl.log"
    no_nl_path.write_bytes(b"single-line-without-newline")
    assert tail_file(no_nl_path, 5) == ["single-line-without-newline"]


def test_follow_file_recovers_after_truncation_and_rotation_on_windows(tmp_path: Path) -> None:
    log_path = tmp_path / "follow.log"
    log_path.write_text("before-start\n", encoding="utf-8")

    received: list[str] = []
    stop_event = threading.Event()
    worker = threading.Thread(
        target=follow_file,
        args=(log_path, received.append),
        kwargs={"poll_interval": 0.02, "stop_event": stop_event},
        daemon=True,
    )
    worker.start()
    try:
        # follow_file skips whatever exists when it takes its first stat; under load the thread
        # can start after our first append. Append sync lines until one arrives: it is now live.
        def _follower_is_live() -> bool:
            with open(log_path, "ab") as handle:
                handle.write(b"sync\n")
            return _wait_for(lambda: "sync" in received, timeout=0.2)

        assert _wait_for(_follower_is_live)

        # 1. Normal append (including split partial line)
        with open(log_path, "ab") as handle:
            handle.write(b"first-line\npart-")
        assert _wait_for(lambda: "first-line" in received)
        assert "part-" not in received

        with open(log_path, "ab") as handle:
            handle.write(b"complete\n")
        assert _wait_for(lambda: "part-complete" in received)

        # 2. In-place truncation (size drops below offset)
        with open(log_path, "wb") as handle:
            handle.write(b"after-truncate\n")
        assert _wait_for(lambda: "after-truncate" in received)

        # 3. Live rotation via os.replace while follow_file is actively polling (no WinError 32)
        rotated = tmp_path / "follow.log.1"
        os.replace(log_path, rotated)
        log_path.write_text("after-rotation-1\nafter-rotation-2\n", encoding="utf-8")
        assert _wait_for(lambda: "after-rotation-2" in received)
    finally:
        stop_event.set()
        worker.join(timeout=2.0)

    assert not worker.is_alive()
    assert "before-start" not in received
    assert [line for line in received if line != "sync"] == [
        "first-line",
        "part-complete",
        "after-truncate",
        "after-rotation-1",
        "after-rotation-2",
    ]


def test_launch_desktop_uses_pipe_for_normal_and_devnull_for_focus_only(tmp_path: Path) -> None:
    paths, profile = _make_paths_and_profile(tmp_path)
    exe = tmp_path / "OrinFakeElectron.exe"
    exe.write_bytes(b"MZ")
    status = DesktopStatusWriter(paths, restart_command=("orin",))

    captured: list[dict[str, object]] = []

    def fake_popen(_cmd, **kwargs):
        captured.append(kwargs)
        proc = MagicMock()
        proc.stdout = io.BytesIO(b"desktop-ready\n") if kwargs.get("stdout") == subprocess.PIPE else None
        proc.poll.return_value = 0
        return proc

    with (
        patch.dict("os.environ", {"ORIN_ELECTRON_EXECUTABLE": str(exe)}),
        patch("subprocess.Popen", side_effect=fake_popen),
    ):
        normal = launch_desktop(paths, profile, status, focus_only=False)
        normal.close_logs(timeout=2.0)

        focus = launch_desktop(paths, profile, status, focus_only=True)
        focus.close_logs(timeout=2.0)

    assert captured[0]["stdout"] == subprocess.PIPE
    assert captured[0]["stderr"] == subprocess.STDOUT
    assert (paths.logs / "desktop.log").read_text(encoding="utf-8") == "desktop-ready\n"

    assert captured[1]["stdout"] == subprocess.DEVNULL
    assert captured[1]["stderr"] == subprocess.DEVNULL


def test_launch_desktop_closes_writer_when_popen_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, profile = _make_paths_and_profile(tmp_path)
    exe = tmp_path / "OrinFakeElectron.exe"
    exe.write_bytes(b"MZ")
    status = DesktopStatusWriter(paths, restart_command=("orin",))

    created_writers: list[RotatingByteLogWriter] = []
    real_writer_cls = desktop.RotatingByteLogWriter

    def tracking_writer(*args, **kwargs):
        writer = real_writer_cls(*args, **kwargs)
        created_writers.append(writer)
        return writer

    monkeypatch.setattr(desktop, "RotatingByteLogWriter", tracking_writer)

    with (
        patch.dict("os.environ", {"ORIN_ELECTRON_EXECUTABLE": str(exe)}),
        patch("subprocess.Popen", side_effect=OSError("spawn failed")),
        pytest.raises(OSError, match="spawn failed"),
    ):
        launch_desktop(paths, profile, status)

    assert len(created_writers) == 1
    assert created_writers[0].closed is True


def test_supervisor_shutdown_and_rollback_close_desktop_logs(tmp_path: Path) -> None:
    paths, profile = _make_paths_and_profile(tmp_path)
    console = Console(io.StringIO(), quiet=True, colour=False)

    # 1. shutdown() closes desktop logs cleanly
    sup = Supervisor(paths, profile, console, options=LaunchOptions(open_browser=False))
    writer_a = RotatingByteLogWriter(paths.logs / "desktop.log", max_bytes=4096, backup_count=2)
    pump_a = PipeLogPump(io.BytesIO(b"shutdown-log\n"), writer_a, name="desktop-shutdown")
    fake_proc_a = MagicMock()
    fake_proc_a.poll.return_value = 0
    sup.desktop_process = DesktopProcess(fake_proc_a, paths.logs / "desktop.log", _log_pump=pump_a, _log_writer=writer_a)
    sup.shutdown()
    assert writer_a.closed is True
    assert not pump_a.is_alive()

    # 2. _rollback() closes desktop logs cleanly even when no children were spawned yet
    sup2 = Supervisor(paths, profile, console, options=LaunchOptions(open_browser=False))
    writer_b = RotatingByteLogWriter(paths.logs / "desktop.log", max_bytes=4096, backup_count=2)
    pump_b = PipeLogPump(io.BytesIO(b"rollback-log\n"), writer_b, name="desktop-rollback")
    fake_proc_b = MagicMock()
    fake_proc_b.poll.return_value = 0
    sup2.desktop_process = DesktopProcess(fake_proc_b, paths.logs / "desktop.log", _log_pump=pump_b, _log_writer=writer_b)
    sup2._rollback()
    assert writer_b.closed is True
    assert not pump_b.is_alive()


def test_cli_tail_and_follow_delegate_to_log_rotation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log_path = tmp_path / "cli.log"
    log_path.write_text("one\ntwo\nthree\n", encoding="utf-8")
    assert cli._tail(log_path, 2) == ["two", "three"]

    calls: list[tuple[Path, object]] = []
    monkeypatch.setattr(cli, "follow_file", lambda path, on_line: calls.append((path, on_line)))
    console = Console(io.StringIO(), colour=False)
    cli._follow(log_path, console)
    assert calls == [(log_path, console.line)]


def test_rotating_writer_survives_reopen_failure_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_path = tmp_path / "reopen_fail.log"
    real_open = open
    real_rename = os.rename
    blocked = {"active": False}

    def guarded_rename(src, dst):
        if blocked["active"]:
            raise PermissionError(32, "locked rename")
        return real_rename(src, dst)

    def guarded_open(file, mode="r", *args, **kwargs):
        if blocked["active"] and Path(file) == log_path and "ab" in mode:
            raise PermissionError(32, "locked open")
        return real_open(file, mode, *args, **kwargs)

    fake_clock = [100.0]
    monkeypatch.setattr(log_rotation.os, "rename", guarded_rename)
    monkeypatch.setattr("builtins.open", guarded_open)
    monkeypatch.setattr(log_rotation.time, "monotonic", lambda: fake_clock[0])

    with RotatingByteLogWriter(log_path, max_bytes=64, backup_count=2) as writer:
        assert writer.write(b"a" * 50 + b"\n") == 51

        # Block rename and append reopen during rotation -> leaves _stream = None.
        blocked["active"] = True
        assert writer.write(b"b" * 30 + b"\n") == 0
        assert writer._stream is None

        # Subsequent write while still locked must NOT raise PermissionError/OSError.
        fake_clock[0] += 1.0
        assert writer.write(b"still-locked\n") == 0
        assert writer._stream is None

        # Once unlocked, writing resumes cleanly and persists data.
        blocked["active"] = False
        fake_clock[0] += log_rotation.ROTATION_RETRY_COOLDOWN_SECONDS + 1.0
        assert writer.write(b"recovered-after-unlock\n") == len(b"recovered-after-unlock\n")

    assert log_path.read_bytes() == b"recovered-after-unlock\n"
    assert (tmp_path / "reopen_fail.log.1").read_bytes() == b"a" * 50 + b"\n"


def test_rotating_writer_survives_stream_write_oserror_with_partial_accounting(tmp_path: Path) -> None:
    log_path = tmp_path / "partial_oserror.log"

    class _PartialFailingStream:
        def __init__(self) -> None:
            self.calls = 0
            self.closed = False

        def write(self, data: memoryview) -> int:
            self.calls += 1
            if self.calls == 1:
                return min(5, len(data))
            raise OSError(28, "No space left on device")

        def close(self) -> None:
            self.closed = True

    with RotatingByteLogWriter(log_path, max_bytes=1024, backup_count=2) as writer:
        writer.write(b"header\n")
        initial_size = writer._current_size
        assert writer._stream is not None
        writer._stream.close()
        writer._stream = _PartialFailingStream()  # type: ignore[assignment]

        written = writer.write(b"0123456789")
        assert written == 5
        assert writer._current_size == initial_size + 5


def test_rotating_writer_preserves_backup_chain_when_active_file_locked_on_windows(tmp_path: Path) -> None:
    log_path = tmp_path / "locked_rot.log"
    b1 = tmp_path / "locked_rot.log.1"
    b2 = tmp_path / "locked_rot.log.2"
    b3 = tmp_path / "locked_rot.log.3"
    b4 = tmp_path / "locked_rot.log.4"

    initial_active = b"active-before-lock-" + b"x" * 35 + b"\n"
    log_path.write_bytes(initial_active)
    b1.write_bytes(b"backup-1-original\n")
    b2.write_bytes(b"backup-2-original\n")
    b3.write_bytes(b"backup-3-original\n")
    b4.write_bytes(b"backup-4-original\n")

    with RotatingByteLogWriter(log_path, max_bytes=64, backup_count=4) as writer:
        with open(log_path, "rb"):
            writer.write(b"new-after-locked-rotation\n")

    # On Windows, WinError 32 prevents renaming log_path -> .1; rollback restores .1..4
    # completely and the writer keeps appending to log_path without truncating.
    # On POSIX (where open("rb") does not block rename), normal rotation succeeds cleanly.
    if os.name == "nt":
        assert b1.is_file() and b1.read_bytes() == b"backup-1-original\n"
        assert b2.is_file() and b2.read_bytes() == b"backup-2-original\n"
        assert b3.is_file() and b3.read_bytes() == b"backup-3-original\n"
        assert b4.is_file() and b4.read_bytes() == b"backup-4-original\n"
        assert log_path.read_bytes() == initial_active + b"new-after-locked-rotation\n"
    else:
        assert b1.is_file() and b2.is_file() and b3.is_file() and b4.is_file()
    leftovers = [p.name for p in tmp_path.iterdir() if ".discard-" in p.name or p.name.endswith(".rotating")]
    assert leftovers == []


def test_rotating_writer_restores_active_file_when_backup_shift_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_path = tmp_path / "restore.log"
    b1 = tmp_path / "restore.log.1"
    b2 = tmp_path / "restore.log.2"
    b3 = tmp_path / "restore.log.3"
    b4 = tmp_path / "restore.log.4"

    initial_active = b"active-initial-" + b"a" * 40 + b"\n"
    log_path.write_bytes(initial_active)
    b1.write_bytes(b"backup-1-data\n")
    b2.write_bytes(b"backup-2-data\n")
    b3.write_bytes(b"backup-3-data\n")
    b4.write_bytes(b"backup-4-data\n")

    real_rename = os.rename

    def fail_on_backup_shift(src, dst):
        if Path(src) == b1 and Path(dst) == b2:
            raise PermissionError(32, "backup locked")
        return real_rename(src, dst)

    monkeypatch.setattr(log_rotation.os, "rename", fail_on_backup_shift)

    with RotatingByteLogWriter(log_path, max_bytes=64, backup_count=4) as writer:
        writer.write(b"after-shift-failure\n")

    leftovers = [p.name for p in tmp_path.iterdir() if ".discard-" in p.name or p.name.endswith(".rotating")]
    assert leftovers == []
    assert log_path.is_file()
    assert log_path.read_bytes() == initial_active + b"after-shift-failure\n"
    assert b1.read_bytes() == b"backup-1-data\n"
    assert b2.read_bytes() == b"backup-2-data\n"
    assert b3.read_bytes() == b"backup-3-data\n"
    assert b4.read_bytes() == b"backup-4-data\n"


def test_supervised_process_tail_waits_for_pump_drain_immediately_after_crash(tmp_path: Path) -> None:
    script = (
        "import sys\n"
        "for i in range(60):\n"
        "    print(f'crash-line-{i:03d}-' + ('Z' * 40))\n"
        "print('RuntimeError: FINAL_CRASH_REASON', flush=True)\n"
        "sys.exit(1)\n"
    )
    group = ProcessGroup()
    try:
        for attempt in range(5):
            log_path = tmp_path / f"crash_{attempt}.log"
            child = SupervisedProcess(
                name=f"crash-{attempt}",
                command=[sys.executable, "-u", "-c", script],
                log_path=log_path,
                log_max_bytes=1024,
                log_backup_count=4,
            )
            child.start(cwd=tmp_path, environment=dict(os.environ), group=group)
            assert _wait_for(lambda c=child: c.exited() is not None, timeout=10.0)
            assert child.exited() == 1
            # Call tail() immediately after exited() BEFORE stop() — matches Supervisor._child_failure().
            tail_output = child.tail(20)
            child.stop()
            assert "RuntimeError: FINAL_CRASH_REASON" in tail_output

        # While a child is still running, tail() must NOT block waiting for the pump to exit.
        live_log = tmp_path / "live_tail.log"
        live_child = SupervisedProcess(
            name="live-tail",
            command=[
                sys.executable,
                "-u",
                "-c",
                "import time; print('alive-ready', flush=True); time.sleep(10)",
            ],
            log_path=live_log,
            log_max_bytes=4096,
            log_backup_count=2,
        )
        live_child.start(cwd=tmp_path, environment=dict(os.environ), group=group)
        try:
            assert _wait_for(lambda: "alive-ready" in live_child.tail(5), timeout=5.0)
            assert live_child.exited() is None
            started = time.monotonic()
            snapshot = live_child.tail(5)
            elapsed = time.monotonic() - started
            assert "alive-ready" in snapshot
            assert elapsed < 0.5
        finally:
            live_child.stop(grace=1.0)
    finally:
        group.close()


def test_supervised_process_closes_writer_when_pre_popen_or_pump_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _FakeGroup:
        def adopt(self, pid: int, **_kwargs) -> bool:
            return True

    # Case 1: writer.write() of header fails before Popen.
    created_a: list[RotatingByteLogWriter] = []
    real_writer_cls = processes.RotatingByteLogWriter

    def failing_header_writer(*args, **kwargs):
        writer = real_writer_cls(*args, **kwargs)
        created_a.append(writer)

        def boom(_data):
            raise OSError(28, "No space left on device")

        writer.write = boom  # type: ignore[method-assign]
        return writer

    monkeypatch.setattr(processes, "RotatingByteLogWriter", failing_header_writer)
    child_a = SupervisedProcess(name="pre-popen-fail", command=["ignored"], log_path=tmp_path / "a.log")
    with pytest.raises(OSError, match="No space left on device"):
        child_a.start(cwd=tmp_path, environment={}, group=_FakeGroup())  # type: ignore[arg-type]
    assert len(created_a) == 1
    assert created_a[0].closed is True

    # Case 2: PipeLogPump raises after Popen succeeded.
    created_b: list[RotatingByteLogWriter] = []

    def tracking_writer(*args, **kwargs):
        writer = real_writer_cls(*args, **kwargs)
        created_b.append(writer)
        return writer

    fake_proc = MagicMock()
    fake_proc.stdout = io.BytesIO(b"hello\n")
    fake_proc.pid = 99999

    monkeypatch.setattr(processes, "RotatingByteLogWriter", tracking_writer)
    monkeypatch.setattr(processes.subprocess, "Popen", lambda *_a, **_kw: fake_proc)
    monkeypatch.setattr(
        processes,
        "PipeLogPump",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("cannot start thread")),
    )

    child_b = SupervisedProcess(name="pump-fail", command=["ignored"], log_path=tmp_path / "b.log")
    with pytest.raises(RuntimeError, match="cannot start thread"):
        child_b.start(cwd=tmp_path, environment={}, group=_FakeGroup())  # type: ignore[arg-type]
    assert len(created_b) == 1
    assert created_b[0].closed is True
    assert child_b._log_writer is None
    assert child_b._log_pump is None


def test_supervisor_close_desktop_logs_does_not_block_or_deadlock_live_child(tmp_path: Path) -> None:
    paths, profile = _make_paths_and_profile(tmp_path)
    console = Console(io.StringIO(), quiet=True, colour=False)
    sup = Supervisor(paths, profile, console, options=LaunchOptions(open_browser=False))

    # Live child waits briefly, then writes 200 KiB to stdout (> OS pipe buffer) and exits 0.
    script = (
        "import sys, time\n"
        "print('desktop-boot', flush=True)\n"
        "time.sleep(0.3)\n"
        "chunk = ('D' * 1023 + '\\n').encode('ascii')\n"
        "for _ in range(200):\n"
        "    sys.stdout.buffer.write(chunk)\n"
        "sys.stdout.buffer.flush()\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-u", "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
    )
    log_path = paths.logs / "desktop.log"
    writer = RotatingByteLogWriter(log_path, max_bytes=4096, backup_count=2)
    assert proc.stdout is not None
    pump = PipeLogPump(proc.stdout, writer, name="desktop-live")
    sup.desktop_process = DesktopProcess(proc, log_path, _log_pump=pump, _log_writer=writer)

    try:
        assert _wait_for(lambda: log_path.is_file() and b"desktop-boot" in log_path.read_bytes(), timeout=5.0)
        assert proc.poll() is None

        started = time.monotonic()
        sup._close_desktop_logs()
        elapsed = time.monotonic() - started

        assert elapsed < 0.8
        assert writer.closed is True

        # PipeLogPump keeps draining the pipe even after writer.close(), so the child finishes cleanly.
        exit_code = proc.wait(timeout=5.0)
        assert exit_code == 0
        pump.join(timeout=2.0)
        assert not pump.is_alive()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2.0)
        writer.close()


def test_follow_file_handles_late_creation_recreation_crlf_split_utf8_and_large_deltas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Shrink read chunk size so multi-chunk deltas and single lines > chunk are exercised quickly.
    monkeypatch.setattr(log_rotation, "FOLLOW_READ_CHUNK_BYTES", 128)
    log_path = tmp_path / "late_follow.log"

    # follow_file skips whatever exists at its first stat. Its first poll wait means it has
    # already seen the file missing, so only then is the creation below really "late".
    polling = threading.Event()
    original_wait_poll = log_rotation._wait_poll

    def _signalling_wait_poll(*args, **kwargs):
        polling.set()
        return original_wait_poll(*args, **kwargs)

    monkeypatch.setattr(log_rotation, "_wait_poll", _signalling_wait_poll)

    received: list[str] = []
    stop_event = threading.Event()
    worker = threading.Thread(
        target=follow_file,
        args=(log_path, received.append),
        kwargs={"poll_interval": 0.02, "stop_event": stop_event},
        daemon=True,
    )
    worker.start()
    try:
        assert polling.wait(timeout=5.0)

        # 1. Late creation with CRLF
        log_path.write_bytes(b"first-crlf\r\n")
        assert _wait_for(lambda: "first-crlf" in received)

        # 2. 4-byte UTF-8 character split across two writes + CRLF
        with open(log_path, "ab") as handle:
            handle.write(b"emoji-\xf0\x9f")
        time.sleep(0.05)
        with open(log_path, "ab") as handle:
            handle.write(b"\x9a\x80\r\n")
        assert _wait_for(lambda: "emoji-🚀" in received)

        # 3. File deletion (FileNotFoundError resets offset/id) followed by recreation
        log_path.unlink()
        time.sleep(0.06)
        log_path.write_bytes(b"recreated\n")
        assert _wait_for(lambda: "recreated" in received)

        # 4. Large delta exceeding FOLLOW_READ_CHUNK_BYTES including a single line > chunk size
        long_line = "L" * 300
        batch = "".join(f"bulk-{i:02d}-" + ("x" * 20) + "\n" for i in range(10)) + long_line + "\nafter-long\n"
        with open(log_path, "ab") as handle:
            handle.write(batch.encode("utf-8"))
        assert _wait_for(lambda: "after-long" in received)
    finally:
        stop_event.set()
        worker.join(timeout=2.0)

    assert not worker.is_alive()
    assert received[0] == "first-crlf"
    assert "emoji-🚀" in received
    assert "recreated" in received
    assert long_line in received
    assert received[-1] == "after-long"


def test_tail_file_handles_crlf_invalid_utf8_and_zero_lines(tmp_path: Path) -> None:
    log_path = tmp_path / "edge_tail.log"
    log_path.write_bytes(b"line-1\r\nbad-\xff\xfe\x80-bytes\r\nline-3\r\n")

    assert tail_file(log_path, 3) == ["line-1", "bad-\ufffd\ufffd\ufffd-bytes", "line-3"]
    assert tail_file(log_path, 0) == ["line-3"]


@pytest.mark.parametrize("locked_index", [1, 2])
def test_rotating_writer_preserves_chain_and_active_when_backup_locked_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, locked_index: int
) -> None:
    """Round 2 regression: holding .1 or .2 open on Windows with backup_count=4 must never
    destroy .4/.3, create holes, leave discard files, or truncate the active file."""
    log_path = tmp_path / f"b2_lock_{locked_index}.log"
    backups = {i: tmp_path / f"{log_path.name}.{i}" for i in range(1, 5)}

    active_initial = b"ACTIVE_0_" + (b"x" * 45) + b"\n"
    log_path.write_bytes(active_initial)
    for idx, bpath in backups.items():
        bpath.write_bytes(f"ORIG_B{idx}\n".encode())

    fake_clock = [100.0]
    monkeypatch.setattr(log_rotation.time, "monotonic", lambda: fake_clock[0])

    with RotatingByteLogWriter(log_path, max_bytes=64, backup_count=4) as writer:
        with open(backups[locked_index], "rb"):
            # Attempt 1: triggers rotation -> fails on locked backup -> full rollback, no truncation.
            writer.write(b"WHILE_LOCKED_1_" + (b"y" * 20) + b"\n")

            # Attempt 2 after cooldown expires: still locked -> must STILL keep all 4 backups intact.
            fake_clock[0] += log_rotation.ROTATION_RETRY_COOLDOWN_SECONDS + 1.0
            writer.write(b"WHILE_LOCKED_2_" + (b"z" * 20) + b"\n")

            # Attempt 3 after another cooldown: must STILL leave zero holes and zero truncation.
            fake_clock[0] += log_rotation.ROTATION_RETRY_COOLDOWN_SECONDS + 1.0
            writer.write(b"WHILE_LOCKED_3\n")

        if os.name == "nt":
            for idx, bpath in backups.items():
                assert bpath.is_file(), f"backup .{idx} missing"
                assert bpath.read_bytes() == f"ORIG_B{idx}\n".encode()
            expected_accumulated = (
                active_initial
                + b"WHILE_LOCKED_1_"
                + (b"y" * 20)
                + b"\n"
                + b"WHILE_LOCKED_2_"
                + (b"z" * 20)
                + b"\n"
                + b"WHILE_LOCKED_3\n"
            )
            assert log_path.read_bytes() == expected_accumulated
            leftovers = [
                p.name for p in tmp_path.iterdir() if ".discard-" in p.name or p.name.endswith(".rotating")
            ]
            assert leftovers == []

            # Once reader releases lock and cooldown passes, rotation succeeds cleanly and moves
            # the full accumulated active log to .1.
            fake_clock[0] += log_rotation.ROTATION_RETRY_COOLDOWN_SECONDS + 1.0
            writer.write(b"POST_UNLOCK_FRESH\n")

            assert log_path.read_bytes() == b"POST_UNLOCK_FRESH\n"
            assert backups[1].read_bytes() == expected_accumulated
            assert backups[2].read_bytes() == b"ORIG_B1\n"
            assert backups[3].read_bytes() == b"ORIG_B2\n"
            assert backups[4].read_bytes() == b"ORIG_B3\n"
        else:
            for bpath in backups.values():
                assert bpath.is_file()

    leftovers = [p.name for p in tmp_path.iterdir() if ".discard-" in p.name or p.name.endswith(".rotating")]
    assert leftovers == []


@pytest.mark.parametrize("crash_after_renames", [1, 2, 3, 4, 5])
def test_rotating_writer_recovers_from_simulated_crash_between_every_rotation_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, crash_after_renames: int
) -> None:
    """Round 2 regression: abrupt crash between any two rotation steps (without rollback)
    must be recovered deterministically by the next RotatingByteLogWriter with zero data loss."""
    log_path = tmp_path / f"crash_step_{crash_after_renames}.log"
    backups = {i: tmp_path / f"{log_path.name}.{i}" for i in range(1, 5)}

    active_payload = b"ACTIVE_PAYLOAD_" + (b"A" * 40) + b"\n"
    log_path.write_bytes(active_payload)
    for idx, bpath in backups.items():
        bpath.write_bytes(f"BACKUP_{idx}_PAYLOAD\n".encode())

    real_rename = os.rename
    real_unlink = Path.unlink
    rename_count = 0

    def crashing_rename(src, dst):
        nonlocal rename_count
        real_rename(src, dst)
        rename_count += 1
        if crash_after_renames < 5 and rename_count == crash_after_renames:
            # Non-OSError simulates abrupt process death (TerminateProcess) skipping rollback.
            raise RuntimeError(f"simulated crash after rename #{rename_count}")

    def crashing_unlink(self_path: Path, *args, **kwargs):
        if crash_after_renames == 5 and ".discard-" in self_path.name:
            raise RuntimeError("simulated crash before discard unlink")
        return real_unlink(self_path, *args, **kwargs)

    monkeypatch.setattr(log_rotation.os, "rename", crashing_rename)
    if crash_after_renames == 5:
        monkeypatch.setattr(Path, "unlink", crashing_unlink)

    with pytest.raises(RuntimeError, match="simulated crash"):
        with RotatingByteLogWriter(log_path, max_bytes=64, backup_count=4) as writer:
            writer.write(b"trigger-rotation-overflow\n")

    # Restore real filesystem calls and start a fresh writer (simulating process restart).
    monkeypatch.setattr(log_rotation.os, "rename", real_rename)
    monkeypatch.setattr(Path, "unlink", real_unlink)

    with RotatingByteLogWriter(log_path, max_bytes=64, backup_count=4) as recovered:
        recovered.write(b"POST_CRASH_ENTRY\n")

    # Zero auxiliary files left behind and zero holes in .1..4.
    leftovers = [p.name for p in tmp_path.iterdir() if ".discard-" in p.name or p.name.endswith(".rotating")]
    assert leftovers == []
    for idx in range(1, 5):
        assert backups[idx].is_file(), f"hole at backup .{idx} after step {crash_after_renames}"

    if crash_after_renames < 5:
        # Crash happened before active -> .1: recovery restored active + .1..4 intact (0 bytes lost).
        # Because active_payload is 56 bytes < 64, writing POST_CRASH_ENTRY (17 bytes -> 73 > 64)
        # then triggers a clean rotation moving active_payload -> .1, B1 -> .2, B2 -> .3, B3 -> .4.
        assert log_path.read_bytes() == b"POST_CRASH_ENTRY\n"
        assert backups[1].read_bytes() == active_payload
        assert backups[2].read_bytes() == b"BACKUP_1_PAYLOAD\n"
        assert backups[3].read_bytes() == b"BACKUP_2_PAYLOAD\n"
        assert backups[4].read_bytes() == b"BACKUP_3_PAYLOAD\n"
    else:
        # Crash happened after active -> .1 and before discard unlink: rotation was already complete;
        # recovery cleaned up the orphan discard and preserved active_payload in .1.
        assert log_path.read_bytes() == b"POST_CRASH_ENTRY\n"
        assert backups[1].read_bytes() == active_payload
        assert backups[2].read_bytes() == b"BACKUP_1_PAYLOAD\n"
        assert backups[3].read_bytes() == b"BACKUP_2_PAYLOAD\n"
        assert backups[4].read_bytes() == b"BACKUP_3_PAYLOAD\n"


def test_rotating_writer_recovers_from_failed_rollback_on_startup_and_next_rotation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If both a mid-rotation rename and its rollback fail transiently, recovery restores the
    backup chain without losing data either on next rotation (after cooldown) or on restart."""
    log_path = tmp_path / "rollback_fail.log"
    backups = {i: tmp_path / f"{log_path.name}.{i}" for i in range(1, 5)}

    active_initial = b"ACTIVE_INITIAL_" + (b"x" * 40) + b"\n"
    log_path.write_bytes(active_initial)
    for idx, bpath in backups.items():
        bpath.write_bytes(f"B{idx}_CONTENT\n".encode())

    real_rename = os.rename
    inject_faults = {"enabled": True}

    def fault_rename(src, dst):
        if inject_faults["enabled"]:
            src_p, dst_p = Path(src), Path(dst)
            # Fail .2 -> .3 during forward rotation AND fail .4 -> .3 during rollback.
            if (src_p == backups[2] and dst_p == backups[3]) or (src_p == backups[4] and dst_p == backups[3]):
                raise PermissionError(32, "transient lock on shift and rollback")
        return real_rename(src, dst)

    fake_clock = [200.0]
    monkeypatch.setattr(log_rotation.os, "rename", fault_rename)
    monkeypatch.setattr(log_rotation.time, "monotonic", lambda: fake_clock[0])

    with RotatingByteLogWriter(log_path, max_bytes=64, backup_count=4) as writer:
        # Triggers rotation -> .4->discard, .3->.4 succeed; .2->.3 fails; rollback .4->.3 fails.
        # Writer must NOT raise and must keep appending to active without truncating.
        writer.write(b"DURING_BROKEN_ROLLBACK\n")

        # Confirm intermediate state currently exists on disk (.3 missing, discard present).
        assert not backups[3].exists()
        assert any(".discard-" in p.name for p in tmp_path.iterdir())

        # Release faults and expire cooldown -> next write recovers chain first, then rotates cleanly.
        inject_faults["enabled"] = False
        fake_clock[0] += log_rotation.ROTATION_RETRY_COOLDOWN_SECONDS + 1.0
        writer.write(b"AFTER_RECOVERY_ROTATION\n")

    leftovers = [p.name for p in tmp_path.iterdir() if ".discard-" in p.name or p.name.endswith(".rotating")]
    assert leftovers == []
    assert log_path.read_bytes() == b"AFTER_RECOVERY_ROTATION\n"
    assert backups[1].read_bytes() == active_initial + b"DURING_BROKEN_ROLLBACK\n"
    assert backups[2].read_bytes() == b"B1_CONTENT\n"
    assert backups[3].read_bytes() == b"B2_CONTENT\n"
    assert backups[4].read_bytes() == b"B3_CONTENT\n"


def test_rotating_writer_recovers_orphan_rotating_and_discard_files_on_startup(tmp_path: Path) -> None:
    """Round 2 regression: legacy/orphan *.rotating and *.discard-* files are recovered
    deterministically in __init__ with zero bytes lost across subsequent rotations."""
    # Case A: active file missing, *.rotating orphan holds critical pre-crash logs.
    case_a = tmp_path / "case_a.log"
    (tmp_path / "case_a.log.rotating").write_bytes(b"CRITICAL_LOGS_BEFORE_CRASH\n")
    (tmp_path / "case_a.log.1").write_bytes(b"B1_A\n")

    with RotatingByteLogWriter(case_a, max_bytes=64, backup_count=4) as writer:
        assert not (tmp_path / "case_a.log.rotating").exists()
        assert b"CRITICAL_LOGS_BEFORE_CRASH\n" in case_a.read_bytes()
        writer.write(b"restarted-a\n")
        # Force two subsequent rotations (without slicing: first moves active -> .1 and writes
        # the 71-byte block intact; second moves that block -> .1 and shifts pre-crash logs to .2).
        writer.write(b"Z" * 70 + b"\n")
        writer.write(b"W" * 10 + b"\n")

    assert not (tmp_path / "case_a.log.rotating").exists()
    assert b"CRITICAL_LOGS_BEFORE_CRASH\n" in (tmp_path / "case_a.log.2").read_bytes()
    assert b"restarted-a\n" in (tmp_path / "case_a.log.2").read_bytes()
    assert (tmp_path / "case_a.log.3").read_bytes() == b"B1_A\n"

    # Case B: both active file and *.rotating exist, free backup slot available.
    case_b = tmp_path / "case_b.log"
    case_b.write_bytes(b"NEW_ACTIVE_B\n")
    (tmp_path / "case_b.log.rotating").write_bytes(b"ORPHAN_ROTATING_B\n")
    (tmp_path / "case_b.log.1").write_bytes(b"B1_B\n")

    with RotatingByteLogWriter(case_b, max_bytes=64, backup_count=4):
        pass

    assert not (tmp_path / "case_b.log.rotating").exists()
    assert case_b.read_bytes() == b"NEW_ACTIVE_B\n"
    assert (tmp_path / "case_b.log.1").read_bytes() == b"ORPHAN_ROTATING_B\n"
    assert (tmp_path / "case_b.log.2").read_bytes() == b"B1_B\n"

    # Case C: both active file and *.rotating exist, all backup slots .1..4 already occupied.
    case_c = tmp_path / "case_c.log"
    case_c.write_bytes(b"NEW_ACTIVE_C\n")
    (tmp_path / "case_c.log.rotating").write_bytes(b"ORPHAN_ROTATING_C\n")
    for idx in range(1, 5):
        (tmp_path / f"case_c.log.{idx}").write_bytes(f"B{idx}_C\n".encode())
    (tmp_path / "case_c.log.4.discard-99999").write_bytes(b"STALE_DISCARD_C\n")

    with RotatingByteLogWriter(case_c, max_bytes=64, backup_count=4):
        pass

    assert not (tmp_path / "case_c.log.rotating").exists()
    assert not (tmp_path / "case_c.log.4.discard-99999").exists()
    assert case_c.read_bytes() == b"NEW_ACTIVE_C\n"
    assert (tmp_path / "case_c.log.1").read_bytes() == b"B1_C\nORPHAN_ROTATING_C\n"
    assert (tmp_path / "case_c.log.2").read_bytes() == b"B2_C\n"
    assert (tmp_path / "case_c.log.3").read_bytes() == b"B3_C\n"
    assert (tmp_path / "case_c.log.4").read_bytes() == b"B4_C\n"


def test_supervised_process_and_desktop_terminate_spawned_child_when_pump_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 2 suggestion 1: if PipeLogPump raises after Popen started a real child process,
    the child must be terminated (not leaked as an orphan) and the writer closed."""
    spawned_procs: list[subprocess.Popen[bytes]] = []
    real_popen = subprocess.Popen

    def tracking_popen(*args, **kwargs):
        proc = real_popen(*args, **kwargs)
        spawned_procs.append(proc)
        return proc

    class _FakeGroup:
        def adopt(self, pid: int, **_kwargs) -> bool:
            return True

    # 1. SupervisedProcess.start()
    monkeypatch.setattr(processes.subprocess, "Popen", tracking_popen)
    monkeypatch.setattr(
        processes,
        "PipeLogPump",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("pump boom")),
    )
    child = SupervisedProcess(
        name="abort-test",
        command=(sys.executable, "-c", "import time; time.sleep(30)"),
        log_path=tmp_path / "abort_child.log",
    )
    with pytest.raises(RuntimeError, match="pump boom"):
        child.start(cwd=tmp_path, environment=dict(os.environ), group=_FakeGroup())  # type: ignore[arg-type]

    assert len(spawned_procs) == 1
    assert spawned_procs[0].poll() is not None
    assert child.process is None
    assert child._log_writer is None
    assert child._log_pump is None

    # 2. launch_desktop()
    paths, profile = _make_paths_and_profile(tmp_path)
    status = DesktopStatusWriter(paths, restart_command=("orin", "up"))
    monkeypatch.setattr(
        desktop,
        "_electron_command",
        lambda _p: (sys.executable, "-c", "import time; time.sleep(30)"),
    )
    monkeypatch.setattr(desktop.subprocess, "Popen", tracking_popen)
    monkeypatch.setattr(
        desktop,
        "PipeLogPump",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("desktop pump boom")),
    )
    with pytest.raises(RuntimeError, match="desktop pump boom"):
        launch_desktop(paths, profile, status, focus_only=False)

    assert len(spawned_procs) == 2
    assert spawned_procs[1].poll() is not None


def test_rotating_writer_preserves_discard_on_failed_rollback_while_lock_persists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 3 blocker scenario 1: shift fails at .2->.3 while a real Windows read handle
    holds .4 open (blocking rollback .4->.3). Subsequent retries after cooldown while the
    lock is STILL held must preserve .4.discard-* intact, and releasing the lock must
    restore ORIG_B4 to .4 cleanly."""
    log_path = tmp_path / "rb_persist.log"
    backups = {i: tmp_path / f"{log_path.name}.{i}" for i in range(1, 5)}

    active_initial = b"ACTIVE_INITIAL_" + (b"a" * 40) + b"\n"
    log_path.write_bytes(active_initial)
    for idx, bpath in backups.items():
        bpath.write_bytes(f"ORIG_B{idx}\n".encode())

    real_rename = os.rename
    lock_holder: list[io.BufferedReader] = []
    fail_step_2_to_3 = {"enabled": True}

    def injected_rename(src, dst):
        src_path = Path(src)
        dst_path = Path(dst)
        if fail_step_2_to_3["enabled"] and src_path == backups[2] and dst_path == backups[3]:
            # Open a real read handle on .4 right before rollback tries .4 -> .3.
            if not lock_holder and backups[4].exists():
                lock_holder.append(open(backups[4], "rb"))  # noqa: SIM115
            raise PermissionError(13, "simulated failure on .2 -> .3")
        real_rename(src, dst)

    fake_clock = [100.0]
    monkeypatch.setattr(log_rotation.os, "rename", injected_rename)
    monkeypatch.setattr(log_rotation.time, "monotonic", lambda: fake_clock[0])

    try:
        with RotatingByteLogWriter(log_path, max_bytes=64, backup_count=4) as writer:
            # First rotation: .4 -> .4.discard, .3 -> .4 succeed; .2 -> .3 fails;
            # rollback .4 -> .3 fails on Windows because lock_holder holds .4 open.
            writer.write(b"WHILE_LOCKED_A\n")

            if os.name == "nt":
                assert not backups[3].exists()
                assert backups[4].read_bytes() == b"ORIG_B3\n"
                discards = [p for p in tmp_path.iterdir() if ".discard-" in p.name]
                assert len(discards) == 1
                assert discards[0].read_bytes() == b"ORIG_B4\n"

                # Disable the .2->.3 fault, but KEEP the real .4 read lock open.
                # Advance cooldown twice and trigger retries: .4.discard-* MUST NOT be deleted!
                fail_step_2_to_3["enabled"] = False
                for step in range(2):
                    fake_clock[0] += log_rotation.ROTATION_RETRY_COOLDOWN_SECONDS + 1.0
                    writer.write(f"RETRY_STILL_LOCKED_{step}\n".encode())
                    discards_now = [p for p in tmp_path.iterdir() if ".discard-" in p.name]
                    assert len(discards_now) == 1, f"discard deleted while .4 lock still active (step {step})"
                    assert discards_now[0].read_bytes() == b"ORIG_B4\n"
                    assert not backups[3].exists()
                    assert backups[4].read_bytes() == b"ORIG_B3\n"
    finally:
        for handle in lock_holder:
            handle.close()

    if os.name == "nt":
        # Open with a large max_bytes so __init__ runs recovery WITHOUT triggering a new rotation.
        with RotatingByteLogWriter(log_path, max_bytes=4096, backup_count=4):
            pass

        leftovers = [p.name for p in tmp_path.iterdir() if ".discard-" in p.name or p.name.endswith(".rotating")]
        assert leftovers == []
        assert backups[1].read_bytes() == b"ORIG_B1\n"
        assert backups[2].read_bytes() == b"ORIG_B2\n"
        assert backups[3].read_bytes() == b"ORIG_B3\n"
        assert backups[4].read_bytes() == b"ORIG_B4\n"
        active_now = log_path.read_bytes()
        assert active_initial in active_now
        assert b"WHILE_LOCKED_A\n" in active_now
        assert b"RETRY_STILL_LOCKED_0\n" in active_now
        assert b"RETRY_STILL_LOCKED_1\n" in active_now


@pytest.mark.parametrize(
    ("crash_after_renames", "locked_index"),
    [
        (2, 4),  # Crash after .3 -> .4; reader holds .4 during restart.
        (4, 2),  # Crash after .1 -> .2; reader holds .2 during restart.
    ],
)
def test_rotating_writer_preserves_discard_on_crash_restart_while_backup_locked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    crash_after_renames: int,
    locked_index: int,
) -> None:
    """Round 3 blocker scenario 2: abrupt crash mid-rotation followed by restart while a
    real Windows reader holds .4 or .2 open must preserve .4.discard-* during __init__ and
    restore ORIG_B4 to .4 once the reader closes."""
    log_path = tmp_path / f"crash_lock_{crash_after_renames}_{locked_index}.log"
    backups = {i: tmp_path / f"{log_path.name}.{i}" for i in range(1, 5)}

    active_payload = b"ACTIVE_CRASH_" + (b"X" * 45) + b"\n"
    log_path.write_bytes(active_payload)
    for idx, bpath in backups.items():
        bpath.write_bytes(f"ORIG_B{idx}\n".encode())

    real_rename = os.rename
    rename_count = 0

    def crashing_rename(src, dst):
        nonlocal rename_count
        real_rename(src, dst)
        rename_count += 1
        if rename_count == crash_after_renames:
            raise RuntimeError(f"simulated abrupt crash after step {rename_count}")

    monkeypatch.setattr(log_rotation.os, "rename", crashing_rename)
    with pytest.raises(RuntimeError, match="simulated abrupt crash"):
        with RotatingByteLogWriter(log_path, max_bytes=64, backup_count=4) as crashing_writer:
            crashing_writer.write(b"TRIGGER_CRASH_ROTATION\n")
    monkeypatch.setattr(log_rotation.os, "rename", real_rename)

    # Confirm discard exists after simulated crash.
    discards_after_crash = [p for p in tmp_path.iterdir() if ".discard-" in p.name]
    assert len(discards_after_crash) == 1
    assert discards_after_crash[0].read_bytes() == b"ORIG_B4\n"

    # Restart while a real reader holds backups[locked_index] open.
    with open(backups[locked_index], "rb"):
        with RotatingByteLogWriter(log_path, max_bytes=64, backup_count=4) as restarted:
            restarted.write(b"AFTER_RESTART_LOCKED\n")
            if os.name == "nt":
                discards_during_lock = [p for p in tmp_path.iterdir() if ".discard-" in p.name]
                assert len(discards_during_lock) == 1, "discard was prematurely deleted during locked restart"
                assert discards_during_lock[0].read_bytes() == b"ORIG_B4\n"

    # Reader closed: recover without triggering a new rotation and verify ORIG_B4 is back in .4.
    with RotatingByteLogWriter(log_path, max_bytes=4096, backup_count=4):
        pass

    leftovers = [p.name for p in tmp_path.iterdir() if ".discard-" in p.name or p.name.endswith(".rotating")]
    assert leftovers == []
    if os.name == "nt":
        assert backups[1].read_bytes() == b"ORIG_B1\n"
        assert backups[2].read_bytes() == b"ORIG_B2\n"
        assert backups[3].read_bytes() == b"ORIG_B3\n"
        assert backups[4].read_bytes() == b"ORIG_B4\n"
        active_now = log_path.read_bytes()
        assert active_payload in active_now
        assert b"AFTER_RESTART_LOCKED\n" in active_now
    else:
        for idx in range(1, 5):
            assert backups[idx].is_file()


def test_concurrent_writers_never_shrink_backup_chain(tmp_path: Path) -> None:
    """Round 3 blocker scenario 3: two concurrent RotatingByteLogWriter instances targeting
    the same pre-populated log (both same-process threads and separate OS processes, without
    mocks) must never shrink the 4-backup chain or leave unrecovered holes."""
    # Part A: same-process concurrent writers across 10 runs without mocks.
    for run in range(10):
        log_path = tmp_path / f"concurrent_threads_{run}.log"
        log_path.write_bytes(b"INIT_" + (b"0" * 50) + b"\n")
        for idx in range(1, 5):
            (tmp_path / f"{log_path.name}.{idx}").write_bytes(f"PRE_B{idx}\n".encode())

        barrier = threading.Barrier(2)
        errors: list[Exception] = []

        def worker(worker_id: int, target: Path = log_path) -> None:
            try:
                barrier.wait(timeout=5.0)
                for step in range(12):
                    with RotatingByteLogWriter(target, max_bytes=64, backup_count=4) as writer:
                        writer.write(f"w{worker_id}-s{step}-".encode() + (b"x" * 55) + b"\n")
            except Exception as exc:  # pragma: no cover - defensive assertion capture
                errors.append(exc)

        t1 = threading.Thread(target=worker, args=(1,))
        t2 = threading.Thread(target=worker, args=(2,))
        t1.start()
        t2.start()
        t1.join(timeout=15.0)
        t2.join(timeout=15.0)
        assert not errors

        # Final recovery pass after concurrent writers finish.
        with RotatingByteLogWriter(log_path, max_bytes=4096, backup_count=4):
            pass

        for idx in range(1, 5):
            bpath = tmp_path / f"{log_path.name}.{idx}"
            assert bpath.is_file(), f"run {run}: backup .{idx} lost under concurrent threads"
            assert bpath.stat().st_size > 0

    # Part B: two separate OS processes writing/rotating the same pre-populated log concurrently.
    proc_log = tmp_path / "concurrent_procs.log"
    proc_log.write_bytes(b"PROC_INIT_" + (b"0" * 50) + b"\n")
    for idx in range(1, 5):
        (tmp_path / f"{proc_log.name}.{idx}").write_bytes(f"PROC_PRE_B{idx}\n".encode())

    worker_script = (
        "import sys; from pathlib import Path; "
        "from agentos.launcher.log_rotation import RotatingByteLogWriter; "
        "p = Path(sys.argv[1]); wid = sys.argv[2]; "
        "\nfor i in range(15):\n"
        "    with RotatingByteLogWriter(p, max_bytes=64, backup_count=4) as w:\n"
        "        w.write(f'p{wid}-{i}-'.encode() + b'y' * 55 + b'\\n')\n"
    )
    src_root = str(Path(log_rotation.__file__).resolve().parents[2])
    env = dict(os.environ)
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_root}{os.pathsep}{existing_pp}" if existing_pp else src_root

    p1 = subprocess.Popen([sys.executable, "-c", worker_script, str(proc_log), "1"], env=env)
    p2 = subprocess.Popen([sys.executable, "-c", worker_script, str(proc_log), "2"], env=env)
    try:
        assert p1.wait(timeout=20.0) == 0
        assert p2.wait(timeout=20.0) == 0
    finally:
        for proc in (p1, p2):
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5.0)

    # Recovery after both processes have exited.
    with RotatingByteLogWriter(proc_log, max_bytes=4096, backup_count=4):
        pass

    for idx in range(1, 5):
        bpath = tmp_path / f"{proc_log.name}.{idx}"
        assert bpath.is_file(), f"backup .{idx} lost under concurrent OS processes"
        assert bpath.stat().st_size > 0
    leftovers = [
        p.name for p in tmp_path.iterdir() if p.name.startswith(proc_log.name) and ".discard-" in p.name
    ]
    assert leftovers == []


def test_lock_contention_switches_second_writer_to_append_only_with_single_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Round 4: OS lock on <log>.lock enforces single rotating writer across both threads
    and OS processes. A second writer that cannot acquire the lock emits one warning, runs
    in append-only mode without recovery or rotation, and destroys nothing."""
    log_path = tmp_path / "contended.log"
    log_path.write_bytes(b"INIT_ACTIVE\n")
    for idx in range(1, 5):
        (tmp_path / f"{log_path.name}.{idx}").write_bytes(f"CONTENDED_B{idx}\n".encode())

    with RotatingByteLogWriter(log_path, max_bytes=64, backup_count=4) as primary:
        assert primary.has_lock is True

        # Place an orphan discard while primary is alive to verify the second writer does not touch it.
        orphan_discard = tmp_path / f"{log_path.name}.4.discard-1"
        orphan_discard.write_bytes(b"SHOULD_NOT_BE_TOUCHED_BY_SECONDARY\n")

        with caplog.at_level(logging.WARNING, logger="orin.launcher.log_rotation"):
            with RotatingByteLogWriter(log_path, max_bytes=32, backup_count=4) as secondary:
                assert secondary.has_lock is False
                # Write several oversized chunks: secondary must NOT rotate and must NOT emit extra warnings.
                assert secondary.write(b"SEC_CHUNK_1_" + (b"a" * 40) + b"\n") > 0
                assert secondary.write(b"SEC_CHUNK_2_" + (b"b" * 40) + b"\n") > 0

        warning_records = [
            rec for rec in caplog.records if rec.name == "orin.launcher.log_rotation" and rec.levelno == logging.WARNING
        ]
        assert len(warning_records) == 1
        assert "append-only" in warning_records[0].getMessage()

        # Secondary never ran recovery or rotation: orphan and all 4 backups remain untouched.
        assert orphan_discard.is_file()
        for idx in range(1, 5):
            assert (tmp_path / f"{log_path.name}.{idx}").read_bytes() == f"CONTENDED_B{idx}\n".encode()
        active_bytes = log_path.read_bytes()
        assert b"SEC_CHUNK_1_" in active_bytes
        assert b"SEC_CHUNK_2_" in active_bytes

        # Also verify cross-process OS lock contention: a child OS process must see has_lock=False.
        child_code = (
            "import sys; from pathlib import Path; "
            "from agentos.launcher.log_rotation import RotatingByteLogWriter; "
            "p = Path(sys.argv[1]); "
            "w = RotatingByteLogWriter(p, max_bytes=32, backup_count=4); "
            "assert w.has_lock is False, 'child unexpectedly acquired held OS lock'; "
            "written = w.write(b'FROM_SECOND_OS_PROCESS\\n'); "
            "w.close(); "
            "assert written > 0"
        )
        src_root = str(Path(log_rotation.__file__).resolve().parents[2])
        env = dict(os.environ)
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{src_root}{os.pathsep}{existing_pp}" if existing_pp else src_root
        proc = subprocess.run(
            [sys.executable, "-c", child_code, str(log_path)],
            env=env,
            capture_output=True,
            text=True,
            timeout=15.0,
        )
        assert proc.returncode == 0, proc.stderr
        assert orphan_discard.is_file()
        assert b"FROM_SECOND_OS_PROCESS\n" in log_path.read_bytes()

    # Once primary closes, <log>.lock is released; a new writer acquires it, cleans the orphan,
    # and rotates the oversized active log cleanly.
    with RotatingByteLogWriter(log_path, max_bytes=64, backup_count=4) as successor:
        assert successor.has_lock is True
        successor.write(b"AFTER_LOCK_RELEASED\n")

    assert not orphan_discard.exists()
    assert log_path.read_bytes() == b"AFTER_LOCK_RELEASED\n"
    assert b"FROM_SECOND_OS_PROCESS\n" in (tmp_path / f"{log_path.name}.1").read_bytes()
    assert (tmp_path / f"{log_path.name}.2").read_bytes() == b"CONTENDED_B1\n"
    assert (tmp_path / f"{log_path.name}.3").read_bytes() == b"CONTENDED_B2\n"
    assert (tmp_path / f"{log_path.name}.4").read_bytes() == b"CONTENDED_B3\n"


def test_multiple_discards_cleaned_with_lock_even_with_live_pid_names_and_unicode_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 4: holding <log>.lock guarantees no other writer exists, so all stale discards
    (including recycled-PID legacy names and leftovers from transient unlink failures) are
    cleaned when the backup chain is complete, newest locked discard blocks fallback to older
    discards, and non-ASCII Unicode digits never raise ValueError."""
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    live_pid = sleeper.pid
    try:
        # Subcase A: full chain .1..4 + multiple discards (including live PID legacy name) +
        # transient unlink failures followed by normal rotations -> zero discard accumulation.
        log_path = tmp_path / "multi_discard.log"
        log_path.write_bytes(b"ACTIVE_MD\n")
        for idx in range(1, 5):
            (tmp_path / f"{log_path.name}.{idx}").write_bytes(f"MD_B{idx}\n".encode())
        d_live_pid = tmp_path / f"{log_path.name}.4.discard-{live_pid}-1700000000000000001"
        d_dead_pid = tmp_path / f"{log_path.name}.4.discard-99999"
        d_counter1 = tmp_path / f"{log_path.name}.4.discard-1"
        d_counter2 = tmp_path / f"{log_path.name}.4.discard-2"
        # Non-ASCII Unicode digits must be ignored without raising ValueError.
        d_unicode_idx = tmp_path / f"{log_path.name}.\u00b2.discard-1"
        d_unicode_suf = tmp_path / f"{log_path.name}.4.discard-\u00b2"
        for p in (d_live_pid, d_dead_pid, d_counter1, d_counter2, d_unicode_idx, d_unicode_suf):
            p.write_bytes(b"EXTRA\n")

        real_unlink = Path.unlink
        fail_unlink = {"enabled": False}

        def flaky_unlink(self_path: Path, *args, **kwargs):
            if fail_unlink["enabled"] and ".discard-" in self_path.name:
                raise PermissionError(13, "transient AV lock on unlink")
            return real_unlink(self_path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", flaky_unlink)

        with RotatingByteLogWriter(log_path, max_bytes=32, backup_count=4) as writer:
            assert writer.has_lock is True
            # All valid discards cleaned on startup; non-ASCII foreign files untouched.
            for p in (d_live_pid, d_dead_pid, d_counter1, d_counter2):
                assert not p.exists()
            assert d_unicode_idx.is_file()
            assert d_unicode_suf.is_file()

            # Simulate 3 rotations whose post-commit unlink fails transiently -> accumulates 3 discards.
            fail_unlink["enabled"] = True
            for step in range(3):
                writer.write(f"FLAKY-{step}-".encode() + (b"x" * 30) + b"\n")
            accumulated = [
                p
                for p in tmp_path.iterdir()
                if p.name.startswith(f"{log_path.name}.4.discard-") and p != d_unicode_suf
            ]
            assert len(accumulated) == 3

            # Once unlink recovers, the very next rotation cleans ALL accumulated discards.
            fail_unlink["enabled"] = False
            writer.write(b"CLEANUP_NOW_" + (b"y" * 30) + b"\n")
            remaining = [
                p
                for p in tmp_path.iterdir()
                if p.name.startswith(f"{log_path.name}.4.discard-") and p != d_unicode_suf
            ]
            assert remaining == []

        # Subcase B (Round 4 suggestion #3): missing .4 with two discards where the newest is
        # held open on Windows must NOT fall back to restoring the older discard.
        prio_log = tmp_path / "prio_discard.log"
        prio_log.write_bytes(b"ACTIVE_PRIO\n")
        for idx in range(1, 4):
            (tmp_path / f"{prio_log.name}.{idx}").write_bytes(f"PRIO_B{idx}\n".encode())
        older = tmp_path / f"{prio_log.name}.4.discard-1"
        newer = tmp_path / f"{prio_log.name}.4.discard-2"
        older.write_bytes(b"OLDER_DISCARD\n")
        newer.write_bytes(b"NEWER_DISCARD\n")
        os.utime(older, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
        os.utime(newer, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))

        with open(newer, "rb"):
            with RotatingByteLogWriter(prio_log, max_bytes=4096, backup_count=4):
                pass
            if os.name == "nt":
                assert not (tmp_path / f"{prio_log.name}.4").exists()
                assert older.is_file()
                assert newer.is_file()

        with RotatingByteLogWriter(prio_log, max_bytes=4096, backup_count=4):
            pass
        assert (tmp_path / f"{prio_log.name}.4").read_bytes() == b"NEWER_DISCARD\n"
        assert not older.exists()
        assert not newer.exists()
    finally:
        sleeper.terminate()
        sleeper.wait(timeout=5.0)


def test_large_single_block_is_never_sliced_and_preserves_lines_and_utf8(tmp_path: Path) -> None:
    """Round 4 blocker 2: RotatingFileHandler block semantics — a single block larger than
    max_bytes is written intact without slicing mid-line or mid-UTF-8; non-empty active files
    rotate before the oversized block, and the next write rotates the oversized block into .1."""
    log_path = tmp_path / "big_block.log"
    max_bytes = 1024

    # Build a single ~8 KiB block with multibyte UTF-8 characters.
    lines = [f"utf8-line-{idx:04d}-café-🚀-" + ("m" * 40) for idx in range(120)]
    big_block = ("\n".join(lines) + "\n").encode("utf-8")
    assert len(big_block) > 4 * max_bytes

    # Case 1: active file starts empty -> no empty .1 created; whole block written intact.
    with RotatingByteLogWriter(log_path, max_bytes=max_bytes, backup_count=4) as writer:
        written = writer.write(big_block)
        assert written == len(big_block)
        assert not (tmp_path / f"{log_path.name}.1").exists()
        assert log_path.read_bytes() == big_block
        assert tail_file(log_path, lines=3) == lines[-3:]

        # Case 2: next write sees current_size > 0 and current_size + len > max_bytes ->
        # rotates the intact oversized block into .1 and writes the new chunk into fresh active.
        follow_up = b"after-big-block-line\n"
        assert writer.write(follow_up) == len(follow_up)
        assert (tmp_path / f"{log_path.name}.1").read_bytes() == big_block
        assert log_path.read_bytes() == follow_up

        # Case 3: writing another oversized block into non-empty active rotates follow_up -> .1
        # first, then writes the entire second oversized block intact into active.
        second_block = ("\n".join(f"second-{i:04d}-ação-🔥" for i in range(80)) + "\n").encode("utf-8")
        assert len(second_block) > max_bytes
        assert writer.write(second_block) == len(second_block)

    assert log_path.read_bytes() == second_block
    assert (tmp_path / f"{log_path.name}.1").read_bytes() == follow_up
    assert (tmp_path / f"{log_path.name}.2").read_bytes() == big_block
    assert tail_file(log_path, lines=2) == ["second-0078-ação-🔥", "second-0079-ação-🔥"]


def test_discard_preserved_when_chain_incomplete_restore_locked_or_unknown_format(
    tmp_path: Path,
) -> None:
    """Round 3 rule: whenever the chain is incomplete, restoration fails, or the discard
    format is ambiguous, preserve the discard file rather than deleting potential log data."""
    # Subcase A: incomplete chain (.1 and .2 exist, .3 and .4 missing) -> preserve discard.
    inc_log = tmp_path / "incomplete.log"
    inc_log.write_bytes(b"ACTIVE_INC\n")
    (tmp_path / f"{inc_log.name}.1").write_bytes(b"INC_B1\n")
    (tmp_path / f"{inc_log.name}.2").write_bytes(b"INC_B2\n")
    inc_discard = tmp_path / f"{inc_log.name}.4.discard-99999"
    inc_discard.write_bytes(b"PRESERVE_ME_INC\n")

    with RotatingByteLogWriter(inc_log, max_bytes=4096, backup_count=4):
        pass

    assert inc_discard.is_file()
    assert inc_discard.read_bytes() == b"PRESERVE_ME_INC\n"

    # Subcase B: .1..3 exist, .4 missing, discard held open on Windows -> restore fails -> preserve.
    lock_log = tmp_path / "restore_locked.log"
    lock_log.write_bytes(b"ACTIVE_RL\n")
    for idx in range(1, 4):
        (tmp_path / f"{lock_log.name}.{idx}").write_bytes(f"RL_B{idx}\n".encode())
    lock_discard = tmp_path / f"{lock_log.name}.4.discard-99999"
    lock_discard.write_bytes(b"PRESERVE_ME_RL\n")

    with open(lock_discard, "rb"):
        with RotatingByteLogWriter(lock_log, max_bytes=4096, backup_count=4):
            pass
        if os.name == "nt":
            assert lock_discard.is_file()
            assert not (tmp_path / f"{lock_log.name}.4").exists()

    with RotatingByteLogWriter(lock_log, max_bytes=4096, backup_count=4):
        pass
    assert not lock_discard.exists()
    assert (tmp_path / f"{lock_log.name}.4").read_bytes() == b"PRESERVE_ME_RL\n"

    # Subcase C: unknown discard suffix format -> preserve even with full chain.
    unk_log = tmp_path / "unknown_fmt.log"
    unk_log.write_bytes(b"ACTIVE_UNK\n")
    for idx in range(1, 5):
        (tmp_path / f"{unk_log.name}.{idx}").write_bytes(f"UNK_B{idx}\n".encode())
    unk_discard = tmp_path / f"{unk_log.name}.4.discard-notapid"
    unk_discard.write_bytes(b"PRESERVE_ME_UNK\n")

    with RotatingByteLogWriter(unk_log, max_bytes=4096, backup_count=4):
        pass
    assert unk_discard.is_file()


def test_multiple_discards_deterministic_tiebreak_and_legacy_rotating_no_duplication(
    tmp_path: Path,
) -> None:
    """Round 3 non-blocking suggestions 1 and 2:
    - Equal st_mtime_ns across multiple *.discard-* files breaks ties deterministically in
      favor of the newest timestamp/counter.
    - A legacy *.rotating file held open for reading on Windows does not get repeatedly
      duplicated into .1 across restarts."""
    # Suggestion 2A: new timestamped format with equal st_mtime_ns.
    ts_log = tmp_path / "tie_ts.log"
    ts_log.write_bytes(b"ACTIVE_TS\n")
    for idx in range(1, 4):
        (tmp_path / f"{ts_log.name}.{idx}").write_bytes(f"TS_B{idx}\n".encode())
    older_ts = tmp_path / f"{ts_log.name}.4.discard-99999-1700000000000000001"
    newer_ts = tmp_path / f"{ts_log.name}.4.discard-99999-1700000000000000002"
    older_ts.write_bytes(b"OLDER_TS_DISCARD\n")
    newer_ts.write_bytes(b"NEWER_TS_DISCARD\n")
    os.utime(older_ts, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    os.utime(newer_ts, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))

    with RotatingByteLogWriter(ts_log, max_bytes=4096, backup_count=4):
        pass
    assert (tmp_path / f"{ts_log.name}.4").read_bytes() == b"NEWER_TS_DISCARD\n"
    assert not older_ts.exists()
    assert not newer_ts.exists()

    # Suggestion 2B: legacy <pid> vs <pid>-1 with equal st_mtime_ns.
    leg_log = tmp_path / "tie_legacy.log"
    leg_log.write_bytes(b"ACTIVE_LEG\n")
    for idx in range(1, 4):
        (tmp_path / f"{leg_log.name}.{idx}").write_bytes(f"LEG_B{idx}\n".encode())
    older_leg = tmp_path / f"{leg_log.name}.4.discard-99999"
    newer_leg = tmp_path / f"{leg_log.name}.4.discard-99999-1"
    older_leg.write_bytes(b"OLDER_LEG_DISCARD\n")
    newer_leg.write_bytes(b"NEWER_LEG_DISCARD\n")
    os.utime(older_leg, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    os.utime(newer_leg, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))

    with RotatingByteLogWriter(leg_log, max_bytes=4096, backup_count=4):
        pass
    assert (tmp_path / f"{leg_log.name}.4").read_bytes() == b"NEWER_LEG_DISCARD\n"
    assert not older_leg.exists()
    assert not newer_leg.exists()

    # Suggestion 1: legacy *.rotating held open on Windows must not duplicate into .1.
    rot_log = tmp_path / "legacy_rot_lock.log"
    rot_log.write_bytes(b"ACTIVE_ROT\n")
    for idx in range(1, 5):
        (tmp_path / f"{rot_log.name}.{idx}").write_bytes(f"ROT_B{idx}\n".encode())
    staging = tmp_path / f"{rot_log.name}.rotating"
    staging.write_bytes(b"LEGACY_ROTATING_PAYLOAD\n")

    with open(staging, "rb"):
        for _ in range(3):
            with RotatingByteLogWriter(rot_log, max_bytes=4096, backup_count=4):
                pass
        if os.name == "nt":
            # Claim rename fails before copying any bytes -> zero duplication.
            assert (tmp_path / f"{rot_log.name}.1").read_bytes() == b"ROT_B1\n"
            assert staging.is_file()

    # Once reader closes, payload is appended exactly once and staging is removed.
    with RotatingByteLogWriter(rot_log, max_bytes=4096, backup_count=4):
        pass
    assert not staging.exists()
    assert (tmp_path / f"{rot_log.name}.1").read_bytes() == b"ROT_B1\nLEGACY_ROTATING_PAYLOAD\n"
