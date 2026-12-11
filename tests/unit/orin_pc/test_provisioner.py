"""Unit tests for Orin PC Provisioner (assets tar, progress, watchdog, cancel, owner marker, order, wsl.conf)."""
from __future__ import annotations

import hashlib
import io
import subprocess
import tarfile
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from agentos.orin_pc.models import (
    OWNER_FILE,
    PROVISION_VERSION_FILE,
    STAGING_DIR,
    OrinPcError,
    OrinPcWslError,
    PcInstallProgress,
    PcUnavailableReason,
)
from agentos.orin_pc import provisioner as provisioner_mod
from agentos.orin_pc.provisioner import (
    HEARTBEAT_LINE,
    INITIAL_OWNER_WRITE_TIMEOUT,
    Provisioner,
    _kill_process_tree,
    _taskkill_executable,
    build_assets_tar,
    expected_wsl_conf_sha256,
    parse_progress_line,
)
from agentos.orin_pc.wsl import WslCommandResult, WslDistroInfo, WslRunner


def _make_fake_assets(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    # Include CRLF deliberately to verify LF normalization.
    (root / "provision.sh").write_bytes(b"#!/bin/sh\r\necho ORIN_PC_PROGRESS 50 packages\r\n")
    (root / "wsl.conf").write_bytes(b"[boot]\r\nsystemd=false\r\n[automount]\r\nenabled=false\r\n")
    (root / "orin-pc-agent").write_bytes(b"#!/usr/bin/env python3\r\nprint('ok')\r\n")
    (root / "orin-pc-chromium").write_bytes(b"#!/usr/bin/env python3\r\nprint('chrome')\r\n")
    (root / "terminal-log.sh").write_bytes(b"# shell hook\r\n")
    ext_dir = root / "vscode-extension"
    ext_dir.mkdir(parents=True, exist_ok=True)
    (ext_dir / "package.json").write_bytes(b'{"name":"orin-pc-context"}\r\n')
    pycache = root / "__pycache__"
    pycache.mkdir(parents=True, exist_ok=True)
    (pycache / "ignored.pyc").write_bytes(b"junk")
    return root


class _FakePipeProcess:
    def __init__(self, stdout_lines: list[bytes], stderr_bytes: bytes = b"", returncode: int = 0) -> None:
        self.stdin = io.BytesIO()
        self.stdout = io.BytesIO(b"".join(stdout_lines))
        self.stderr = io.BytesIO(stderr_bytes)
        self._returncode = returncode
        self.killed = False

    def wait(self, timeout: float | None = None) -> int:
        return self._returncode

    def poll(self) -> int | None:
        return self._returncode

    def kill(self) -> None:
        self.killed = True


class _HangingStream:
    """Blocking iterator that yields lines from a queue until closed/killed."""

    def __init__(self, initial_lines: list[bytes] | None = None) -> None:
        self._lines = list(initial_lines or [])
        self._event = threading.Event()
        self._closed = False

    def __iter__(self):
        for line in self._lines:
            yield line
        self._event.wait(timeout=10.0)

    def close(self) -> None:
        self._closed = True
        self._event.set()


class _SlowPipeProcess:
    def __init__(self, initial_lines: list[bytes] | None = None) -> None:
        self.stdin = None
        self.stdout = _HangingStream(initial_lines)
        self.stderr = io.BytesIO()
        self.killed = False
        self._rc: int | None = None

    def poll(self) -> int | None:
        return self._rc

    def wait(self, timeout: float | None = None) -> int:
        return self._rc if self._rc is not None else 0

    def kill(self) -> None:
        self.killed = True
        self._rc = 9
        self.stdout.close()


class _BlockingInstallProcess:
    """Fake wsl.exe --install process that stays running until killed."""

    def __init__(self) -> None:
        self.stdin = None
        self.stdout = io.BytesIO()
        self.stderr = io.BytesIO()
        self.killed = False
        self._done = threading.Event()
        self._rc: int | None = None

    def poll(self) -> int | None:
        return self._rc

    def wait(self, timeout: float | None = None) -> int:
        if self._done.wait(timeout=timeout):
            return self._rc if self._rc is not None else 0
        raise subprocess.TimeoutExpired(cmd="wsl.exe", timeout=timeout or 0.0)

    def kill(self) -> None:
        self.killed = True
        self._rc = 9
        self._done.set()


class _FakeWslRunner(WslRunner):
    def __init__(
        self,
        *,
        version_text: str = "WSL version: 2.6.3.0\n",
        version_error: OrinPcWslError | None = None,
        distros: list[WslDistroInfo] | None = None,
        wsl_conf_sha: str | None = None,
        provision_stdout: list[bytes] | None = None,
        provision_rc: int = 0,
        chpasswd_rc: int = 0,
        owner_marker: str | None = None,
        provision_version: str | None = None,
        owner_read_error: OrinPcWslError | None = None,
        owner_write_outcomes: list[int | OrinPcWslError] | None = None,
        terminate_error: Exception | None = None,
        custom_proc: Any = None,
        custom_install_proc: Any = None,
    ) -> None:
        super().__init__(executable="wsl.exe")
        self.version_text = version_text
        self.version_error = version_error
        self.distros = list(distros or [])
        self.wsl_conf_sha = wsl_conf_sha
        self.provision_stdout = provision_stdout or [
            b"ORIN_PC_PROGRESS 20 apt\n",
            b"ORIN_PC_PROGRESS 60 packages Instalando XFCE\n",
            b"ORIN_PC_PROGRESS 90 xfce\n",
        ]
        self.provision_rc = provision_rc
        self.chpasswd_rc = chpasswd_rc
        self.owner_marker = owner_marker
        self.provision_version = provision_version
        self.owner_read_error = owner_read_error
        self.owner_write_outcomes = list(owner_write_outcomes or [])
        self.terminate_error = terminate_error
        self.custom_proc = custom_proc
        self.custom_install_proc = custom_install_proc
        self.run_calls: list[tuple[list[str], bytes | None]] = []
        self.run_timeouts: list[tuple[list[str], float]] = []
        self.spawn_calls: list[tuple[list[str], dict[str, Any]]] = []

    def run(self, args, *, input=None, timeout=30.0) -> WslCommandResult:  # noqa: A002
        argv = list(args)
        raw_input = input.encode("utf-8") if isinstance(input, str) else input
        self.run_calls.append((argv, raw_input))
        self.run_timeouts.append((argv, float(timeout)))

        if argv == ["--version"]:
            if self.version_error is not None:
                raise self.version_error
            return WslCommandResult(0, self.version_text, "")
        if argv == ["-l", "-v"]:
            lines = ["  NAME STATE VERSION"]
            for d in self.distros:
                lines.append(f"  {d.name} {d.state} {d.version}")
            return WslCommandResult(0, "\n".join(lines) + "\n", "")
        if argv[:2] == ["--install", "Debian"]:
            name_idx = argv.index("--name") + 1
            self.distros.append(WslDistroInfo(argv[name_idx], "Stopped", 2))
            return WslCommandResult(0, "installed\n", "")
        if argv[:1] == ["--terminate"]:
            if self.terminate_error is not None:
                raise self.terminate_error
            return WslCommandResult(0, "", "")
        if OWNER_FILE in argv and "/bin/cat" in argv:
            if self.owner_read_error is not None:
                raise self.owner_read_error
            if self.owner_marker is None:
                return WslCommandResult(1, "", "No such file")
            return WslCommandResult(0, self.owner_marker + "\n", "")
        if any(f"> {OWNER_FILE}" in a for a in argv) and raw_input is not None:
            if self.owner_write_outcomes:
                outcome = self.owner_write_outcomes.pop(0)
                if isinstance(outcome, Exception):
                    raise outcome
                if outcome != 0:
                    return WslCommandResult(outcome, "", "write failed")
            self.owner_marker = raw_input.decode("utf-8").strip()
            return WslCommandResult(0, "", "")
        if PROVISION_VERSION_FILE in argv and "/bin/cat" in argv:
            if self.provision_version is None:
                return WslCommandResult(1, "", "No such file")
            return WslCommandResult(0, self.provision_version + "\n", "")
        if any(f"> {PROVISION_VERSION_FILE}" in a for a in argv) and raw_input is not None:
            self.provision_version = raw_input.decode("utf-8").strip()
            return WslCommandResult(0, "", "")
        if "/usr/sbin/chpasswd" in argv:
            return WslCommandResult(self.chpasswd_rc, "", "bad" if self.chpasswd_rc else "")
        if "/usr/bin/sha256sum" in argv:
            if self.wsl_conf_sha is None:
                return WslCommandResult(1, "", "No such file")
            return WslCommandResult(0, f"{self.wsl_conf_sha}  /etc/wsl.conf\n", "")
        return WslCommandResult(0, "", "")

    def spawn(self, args, **kwargs) -> Any:
        argv = list(args)
        self.spawn_calls.append((argv, dict(kwargs)))
        if argv[:2] == ["--install", "Debian"]:
            if self.custom_install_proc is not None:
                return self.custom_install_proc
            name_idx = argv.index("--name") + 1
            self.distros.append(WslDistroInfo(argv[name_idx], "Stopped", 2))
            return _FakePipeProcess([b"installed\n"], returncode=0)
        if self.custom_proc is not None:
            return self.custom_proc
        return _FakePipeProcess(self.provision_stdout, returncode=self.provision_rc)


def test_build_assets_tar_preserves_lf_and_executable_modes(tmp_path: Path) -> None:
    assets_dir = _make_fake_assets(tmp_path / "assets")
    tar_bytes = build_assets_tar(assets_dir)

    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r") as archive:
        members = {m.name: m for m in archive.getmembers()}
        assert "provision.sh" in members
        assert "orin-pc-agent" in members
        assert "orin-pc-chromium" in members
        assert "wsl.conf" in members
        assert "vscode-extension/package.json" in members
        assert all("__pycache__" not in name for name in members)

        assert members["orin-pc-agent"].mode == 0o755
        assert members["orin-pc-chromium"].mode == 0o755
        assert members["provision.sh"].mode == 0o755
        assert members["wsl.conf"].mode == 0o644

        for name, member in members.items():
            if member.isfile():
                extracted = archive.extractfile(member)
                assert extracted is not None
                content = extracted.read()
                assert b"\r\n" not in content, f"CRLF leaked into {name}"


def test_parse_progress_line() -> None:
    p1 = parse_progress_line("ORIN_PC_PROGRESS 42 packages")
    assert p1 is not None
    assert abs(p1.progress - 0.42) < 1e-6
    assert p1.phase == "packages"
    assert p1.message

    p2 = parse_progress_line("ORIN_PC_PROGRESS 100 done Tudo pronto")
    assert p2 == PcInstallProgress(progress=1.0, phase="done", message="Tudo pronto")

    assert parse_progress_line("regular stdout log line") is None


def test_check_wsl_maps_missing_outdated_timeout_and_unavailable_distinctly(tmp_path: Path) -> None:
    assets_dir = _make_fake_assets(tmp_path / "assets")

    missing_runner = _FakeWslRunner(version_error=OrinPcWslError("wsl_missing", "missing"))
    _, reason = Provisioner(missing_runner, assets_dir=assets_dir).check_wsl()
    assert reason is PcUnavailableReason.WSL_MISSING

    timeout_runner = _FakeWslRunner(version_error=OrinPcWslError("wsl_timeout", "timed out", status_code=504))
    _, reason = Provisioner(timeout_runner, assets_dir=assets_dir).check_wsl()
    assert reason is PcUnavailableReason.WSL_TIMEOUT

    exec_err_runner = _FakeWslRunner(version_error=OrinPcWslError("wsl_exec_failed", "os error"))
    _, reason = Provisioner(exec_err_runner, assets_dir=assets_dir).check_wsl()
    assert reason is PcUnavailableReason.WSL_UNAVAILABLE

    ver_failed_runner = _FakeWslRunner(version_error=OrinPcWslError("wsl_version_failed", "old wsl"))
    _, reason = Provisioner(ver_failed_runner, assets_dir=assets_dir).check_wsl()
    assert reason is PcUnavailableReason.WSL_OUTDATED

    old_runner = _FakeWslRunner(version_text="WSL version: 2.3.26.0\n")
    info, reason = Provisioner(old_runner, assets_dir=assets_dir).check_wsl()
    assert info.wsl_version == "2.3.26.0"
    assert reason is PcUnavailableReason.WSL_OUTDATED

    ok_runner = _FakeWslRunner(version_text="WSL version: 2.4.4.0\n")
    info, reason = Provisioner(ok_runner, assets_dir=assets_dir).check_wsl()
    assert info.wsl_version == "2.4.4.0"
    assert reason is None


def test_install_flow_order_staging_devnull_owner_and_password_stdin(tmp_path: Path) -> None:
    assets_dir = _make_fake_assets(tmp_path / "assets")
    disk_dir = tmp_path / "orin-pc" / "disk"
    runner = _FakeWslRunner()
    provisioner = Provisioner(
        runner,
        distro="orin-pc-test",
        disk_dir=disk_dir,
        data_dir=tmp_path / "orin-pc",
        assets_dir=assets_dir,
    )

    seen_progress: list[PcInstallProgress] = []
    secret = "Sup3rS3cret!Pass"
    ver = provisioner.install(secret, progress_cb=seen_progress.append)

    assert ver == 1
    assert disk_dir.is_dir()
    assert runner.owner_marker == provisioner.get_owner_id()
    assert runner.provision_version == "1"

    # Both wsl --install (N4) and staged provision.sh run via spawn with stdin=/dev/null.
    assert len(runner.spawn_calls) == 2
    install_argv, install_kwargs = runner.spawn_calls[0]
    assert install_argv[:4] == ["--install", "Debian", "--name", "orin-pc-test"]
    assert install_kwargs.get("stdin") is subprocess.DEVNULL
    assert install_kwargs.get("stderr") is subprocess.PIPE

    spawn_argv, spawn_kwargs = runner.spawn_calls[1]
    assert spawn_argv == [
        "-d", "orin-pc-test", "-u", "root", "--exec", "/bin/sh", f"{STAGING_DIR}/provision.sh",
    ]
    assert spawn_kwargs.get("stdin") is subprocess.DEVNULL
    assert spawn_kwargs.get("stderr") is subprocess.PIPE

    # Strict order: chpasswd -> PROVISION_VERSION -> terminate.
    run_argvs = [argv for argv, _ in runner.run_calls]
    chpasswd_idx = next(i for i, a in enumerate(run_argvs) if "/usr/sbin/chpasswd" in a)
    version_idx = next(i for i, a in enumerate(run_argvs) if any(f"> {PROVISION_VERSION_FILE}" in x for x in a))
    term_idx = next(i for i, a in enumerate(run_argvs) if a == ["--terminate", "orin-pc-test"])
    assert chpasswd_idx < version_idx < term_idx

    # Password must NEVER appear in any argv of run() or spawn()
    for argv, _ in runner.run_calls:
        assert all(secret not in arg for arg in argv)
    for argv, _ in runner.spawn_calls:
        assert all(secret not in arg for arg in argv)

    # Password MUST be passed strictly on stdin to /usr/sbin/chpasswd as "orin:<password>\n"
    chpasswd_calls = [(argv, data) for argv, data in runner.run_calls if "/usr/sbin/chpasswd" in argv]
    assert len(chpasswd_calls) == 1
    assert chpasswd_calls[0][1] == f"orin:{secret}\n".encode("utf-8")

    # Every --exec invocation must use an absolute Linux path
    for argv, _ in runner.run_calls:
        if "--exec" in argv:
            cmd = argv[argv.index("--exec") + 1]
            assert cmd.startswith("/"), argv
    for argv, _ in runner.spawn_calls:
        if "--exec" in argv:
            cmd = argv[argv.index("--exec") + 1]
            assert cmd.startswith("/"), argv


def test_install_refuses_to_reuse_distro_not_owned(tmp_path: Path) -> None:
    assets_dir = _make_fake_assets(tmp_path / "assets")
    runner = _FakeWslRunner(
        distros=[WslDistroInfo("orin-pc-test", "Stopped", 2)],
        owner_marker="some-other-installation-id",
    )
    prov = Provisioner(runner, distro="orin-pc-test", data_dir=tmp_path / "orin-pc", assets_dir=assets_dir)

    with pytest.raises(OrinPcError) as exc:
        prov.install("ValidPassword123")
    assert exc.value.code == "distro_not_owned"
    assert exc.value.status_code == 409
    assert runner.spawn_calls == []


def test_install_watchdog_idle_timeout_and_cancel(tmp_path: Path) -> None:
    assets_dir = _make_fake_assets(tmp_path / "assets")

    # 1. Idle timeout kills process and raises install_timeout
    hanging_proc = _SlowPipeProcess(initial_lines=[b"ORIN_PC_PROGRESS 10 update\n"])
    runner_idle = _FakeWslRunner(custom_proc=hanging_proc)
    prov_idle = Provisioner(
        runner_idle,
        distro="orin-pc-test",
        data_dir=tmp_path / "idle",
        assets_dir=assets_dir,
        provision_idle_timeout=0.15,
        provision_total_timeout=5.0,
    )
    with pytest.raises(OrinPcError) as exc_idle:
        prov_idle.install("ValidPassword123")
    assert exc_idle.value.code == "install_timeout"
    assert hanging_proc.killed is True
    assert any(argv == ["--terminate", "orin-pc-test"] for argv, _ in runner_idle.run_calls)

    # 2. Cancel event kills process, calls --terminate, and raises install_cancelled
    cancel_proc = _SlowPipeProcess(initial_lines=[b"ORIN_PC_PROGRESS 10 update\n"])
    runner_cancel = _FakeWslRunner(custom_proc=cancel_proc)
    prov_cancel = Provisioner(
        runner_cancel,
        distro="orin-pc-test",
        data_dir=tmp_path / "cancel",
        assets_dir=assets_dir,
        provision_idle_timeout=10.0,
        provision_total_timeout=30.0,
    )
    cancel_event = threading.Event()

    def _trigger_cancel() -> None:
        # Cancel once provision.sh is actually running (a fixed sleep raced the earlier phases under pytest -n auto).
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not any(
            argv[:2] != ["--install", "Debian"] for argv, _ in runner_cancel.spawn_calls
        ):
            time.sleep(0.01)
        time.sleep(0.05)
        cancel_event.set()
        prov_cancel.cancel()

    t = threading.Thread(target=_trigger_cancel, daemon=True)
    t.start()
    with pytest.raises(OrinPcError) as exc_cancel:
        prov_cancel.install("ValidPassword123", cancel_event=cancel_event)
    t.join(timeout=2.0)
    assert exc_cancel.value.code == "install_cancelled"
    assert cancel_proc.killed is True
    assert any(argv == ["--terminate", "orin-pc-test"] for argv, _ in runner_cancel.run_calls)


def test_ensure_wsl_conf_restores_with_optional_terminate(tmp_path: Path) -> None:
    assets_dir = _make_fake_assets(tmp_path / "assets")
    expected_hash = expected_wsl_conf_sha256(assets_dir)

    # Matching hash -> no rewrite, no terminate
    runner_ok = _FakeWslRunner(wsl_conf_sha=expected_hash)
    prov_ok = Provisioner(runner_ok, distro="orin-pc-test", assets_dir=assets_dir)
    assert prov_ok.ensure_wsl_conf() is False
    assert not any("--terminate" in argv for argv, _ in runner_ok.run_calls)

    # Altered hash with terminate_on_restore=True -> rewrites /etc/wsl.conf and terminates distro
    runner_bad = _FakeWslRunner(wsl_conf_sha="0" * 64)
    prov_bad = Provisioner(runner_bad, distro="orin-pc-test", assets_dir=assets_dir)
    assert prov_bad.ensure_wsl_conf(terminate_on_restore=True) is True
    rewrite_calls = [(argv, data) for argv, data in runner_bad.run_calls if data is not None]
    assert len(rewrite_calls) == 1
    assert hashlib.sha256(rewrite_calls[0][1]).hexdigest() == expected_hash
    assert any(argv == ["--terminate", "orin-pc-test"] for argv, _ in runner_bad.run_calls)

    # Altered hash with terminate_on_restore=False (reattach) -> rewrites WITHOUT terminate
    runner_reattach = _FakeWslRunner(wsl_conf_sha="0" * 64)
    prov_reattach = Provisioner(runner_reattach, distro="orin-pc-test", assets_dir=assets_dir)
    assert prov_reattach.ensure_wsl_conf(terminate_on_restore=False) is True
    assert not any("--terminate" in argv for argv, _ in runner_reattach.run_calls)


def test_set_password_failure_does_not_leak_password(tmp_path: Path) -> None:
    assets_dir = _make_fake_assets(tmp_path / "assets")
    runner = _FakeWslRunner(chpasswd_rc=1)
    prov = Provisioner(runner, distro="orin-pc-test", assets_dir=assets_dir)
    secret = "NeverLeakThisPwd99"
    with pytest.raises(OrinPcError) as exc:
        prov.set_password(secret)
    assert exc.value.code == "password_update_failed"
    assert secret not in str(exc.value)
    assert secret not in exc.value.message


def test_n3_heartbeat_keeps_idle_watchdog_alive_without_changing_progress(tmp_path: Path) -> None:
    """N3: Periodic ORIN_PC_HEARTBEAT lines reset idle timeout without emitting progress updates."""
    assets_dir = _make_fake_assets(tmp_path / "assets")

    class _HeartbeatStream:
        def __init__(self) -> None:
            self.closed = False

        def __iter__(self):
            yield b"ORIN_PC_PROGRESS 20 update\n"
            # Emit 5 heartbeats spaced 0.08s apart (~0.40s > 0.22s idle timeout).
            for _ in range(5):
                time.sleep(0.08)
                yield f"{HEARTBEAT_LINE}\n".encode("utf-8")
            yield b"ORIN_PC_PROGRESS 100 done\n"

        def close(self) -> None:
            self.closed = True

    class _HeartbeatProc:
        def __init__(self) -> None:
            self.stdin = None
            self.stdout = _HeartbeatStream()
            self.stderr = io.BytesIO()
            self.killed = False

        def poll(self) -> int:
            return 0

        def wait(self, timeout: float | None = None) -> int:
            return 0

        def kill(self) -> None:
            self.killed = True

    proc = _HeartbeatProc()
    runner = _FakeWslRunner(custom_proc=proc)
    prov = Provisioner(
        runner,
        distro="orin-pc-test",
        data_dir=tmp_path / "hb",
        assets_dir=assets_dir,
        provision_idle_timeout=0.22,
        provision_total_timeout=5.0,
    )
    seen: list[PcInstallProgress] = []
    ver = prov.install("ValidPassword123", progress_cb=seen.append)
    assert ver == 1
    assert proc.killed is False
    # Heartbeats must not emit extra progress events or appear as phases.
    phases = [p.phase for p in seen]
    assert "update" in phases
    assert "done" in phases
    assert phases.count("update") == 1
    assert all(HEARTBEAT_LINE not in p.message and HEARTBEAT_LINE not in p.phase for p in seen)


def test_n3_terminate_is_best_effort_on_timeout(tmp_path: Path) -> None:
    """N3: If best-effort --terminate fails after timeout, install_timeout still propagates."""
    assets_dir = _make_fake_assets(tmp_path / "assets")
    hanging_proc = _SlowPipeProcess(initial_lines=[b"ORIN_PC_PROGRESS 10 update\n"])
    runner = _FakeWslRunner(
        custom_proc=hanging_proc,
        terminate_error=OrinPcWslError("wsl_timeout", "terminate timed out", status_code=504),
    )
    prov = Provisioner(
        runner,
        distro="orin-pc-test",
        data_dir=tmp_path / "hb_term",
        assets_dir=assets_dir,
        provision_idle_timeout=0.12,
        provision_total_timeout=5.0,
    )
    with pytest.raises(OrinPcError) as exc:
        prov.install("ValidPassword123")
    assert exc.value.code == "install_timeout"
    assert any(argv == ["--terminate", "orin-pc-test"] for argv, _ in runner.run_calls)


def test_n4_wsl_install_phase_is_cancellable_and_kills_proc(tmp_path: Path) -> None:
    """N4: Cancelling during wsl --install kills the spawned install process and calls --terminate."""
    assets_dir = _make_fake_assets(tmp_path / "assets")
    blocking_install = _BlockingInstallProcess()
    runner = _FakeWslRunner(custom_install_proc=blocking_install)
    prov = Provisioner(
        runner,
        distro="orin-pc-test",
        data_dir=tmp_path / "n4",
        assets_dir=assets_dir,
    )
    cancel_event = threading.Event()

    def _cancel_once_spawned() -> None:
        deadline = time.monotonic() + 5.0
        while not runner.spawn_calls and time.monotonic() < deadline:
            time.sleep(0.01)
        cancel_event.set()
        prov.cancel()

    t = threading.Thread(target=_cancel_once_spawned, daemon=True)
    t.start()
    with pytest.raises(OrinPcError) as exc:
        prov.install("ValidPassword123", cancel_event=cancel_event)
    t.join(timeout=2.0)

    assert exc.value.code == "install_cancelled"
    assert exc.value.status_code == 409
    assert blocking_install.killed is True
    # Must never proceed to staging/provision.sh after --install is cancelled.
    assert len(runner.spawn_calls) == 1
    assert runner.spawn_calls[0][0][:2] == ["--install", "Debian"]
    assert any(argv == ["--terminate", "orin-pc-test"] for argv, _ in runner.run_calls)


def test_n5_get_owner_id_only_generates_on_file_not_found_and_raises_on_other_oserror(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """N5: Non-FileNotFoundError OSError reading owner_id must propagate as owner_marker_failed."""
    assets_dir = _make_fake_assets(tmp_path / "assets")
    runner = _FakeWslRunner()
    data_dir = tmp_path / "orin-pc"
    prov = Provisioner(runner, distro="orin-pc-test", data_dir=data_dir, assets_dir=assets_dir)

    # First call (FileNotFoundError) generates and persists an ID.
    oid = prov.get_owner_id()
    assert oid
    assert prov.owner_id_path.read_text(encoding="utf-8").strip() == oid

    # PermissionError on read must raise owner_marker_failed and NEVER overwrite the existing file.
    orig_read_text = Path.read_text

    def _deny_owner_read(self_path: Path, *args: Any, **kwargs: Any) -> str:
        if self_path == prov.owner_id_path:
            raise PermissionError("access denied")
        return orig_read_text(self_path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _deny_owner_read)
    with pytest.raises(OrinPcError) as exc:
        prov.get_owner_id()
    assert exc.value.code == "owner_marker_failed"
    assert exc.value.status_code == 500
    monkeypatch.undo()
    assert prov.owner_id_path.read_text(encoding="utf-8").strip() == oid


def test_n5_read_owner_id_propagates_wsl_timeout(tmp_path: Path) -> None:
    """N5: WSL timeout reading /etc/orin-pc/owner must propagate, not turn into distro_not_owned."""
    assets_dir = _make_fake_assets(tmp_path / "assets")
    runner = _FakeWslRunner(
        distros=[WslDistroInfo("orin-pc-test", "Stopped", 2)],
        owner_read_error=OrinPcWslError("wsl_timeout", "timed out", status_code=504),
    )
    prov = Provisioner(runner, distro="orin-pc-test", data_dir=tmp_path / "orin-pc", assets_dir=assets_dir)

    with pytest.raises(OrinPcWslError) as exc_read:
        prov.read_owner_id()
    assert exc_read.value.code == "wsl_timeout"

    with pytest.raises(OrinPcWslError) as exc_verify:
        prov.verify_ownership()
    assert exc_verify.value.code == "wsl_timeout"


def test_n5_verify_ownership_adopts_provisioned_and_rejects_unrecognized_and_foreign(tmp_path: Path) -> None:
    """N5: Adoption when PROVISION_VERSION exists; 409 distro_unrecognized when neither exists; 409 distro_not_owned when foreign."""
    assets_dir = _make_fake_assets(tmp_path / "assets")

    # 1. No owner marker, PROVISION_VERSION exists -> adopts by writing owner marker.
    runner_adopt = _FakeWslRunner(
        distros=[WslDistroInfo("orin-pc-test", "Stopped", 2)],
        owner_marker=None,
        provision_version="1",
    )
    prov_adopt = Provisioner(
        runner_adopt,
        distro="orin-pc-test",
        data_dir=tmp_path / "adopt",
        assets_dir=assets_dir,
        owner_id="owner-adopt-1",
    )
    prov_adopt.verify_ownership()
    assert runner_adopt.owner_marker == "owner-adopt-1"

    # 2. No owner marker, no PROVISION_VERSION -> 409 distro_unrecognized (unless allow_unrecognized=True).
    runner_unrec = _FakeWslRunner(
        distros=[WslDistroInfo("orin-pc-test", "Stopped", 2)],
        owner_marker=None,
        provision_version=None,
    )
    prov_unrec = Provisioner(
        runner_unrec,
        distro="orin-pc-test",
        data_dir=tmp_path / "unrec",
        assets_dir=assets_dir,
        owner_id="owner-unrec-1",
    )
    with pytest.raises(OrinPcError) as exc_unrec:
        prov_unrec.verify_ownership()
    assert exc_unrec.value.code == "distro_unrecognized"
    assert exc_unrec.value.status_code == 409
    assert runner_unrec.owner_marker is None
    # Explicit allow_unrecognized=True passes without writing marker.
    prov_unrec.verify_ownership(allow_unrecognized=True)
    assert runner_unrec.owner_marker is None

    # 3. Different owner marker -> ALWAYS 409 distro_not_owned, even with allow_unrecognized=True.
    runner_foreign = _FakeWslRunner(
        distros=[WslDistroInfo("orin-pc-test", "Stopped", 2)],
        owner_marker="foreign-id",
        provision_version="1",
    )
    prov_foreign = Provisioner(
        runner_foreign,
        distro="orin-pc-test",
        data_dir=tmp_path / "foreign",
        assets_dir=assets_dir,
        owner_id="my-id",
    )
    with pytest.raises(OrinPcError) as exc_foreign:
        prov_foreign.verify_ownership(allow_unrecognized=True)
    assert exc_foreign.value.code == "distro_not_owned"
    assert exc_foreign.value.status_code == 409


def test_n5_initial_write_owner_id_uses_60s_timeout_and_retries_3_times(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """N5: Initial write_owner_id after wsl --install uses 60s timeout and retries up to 3 attempts."""
    monkeypatch.setattr(provisioner_mod, "INITIAL_OWNER_RETRY_DELAY", 0.0)
    assets_dir = _make_fake_assets(tmp_path / "assets")
    runner = _FakeWslRunner(
        owner_write_outcomes=[
            OrinPcWslError("wsl_timeout", "cold boot slow", status_code=504),
            1,
            0,  # 3rd attempt succeeds
        ],
    )
    prov = Provisioner(
        runner,
        distro="orin-pc-test",
        data_dir=tmp_path / "retry",
        assets_dir=assets_dir,
        owner_id="retry-owner",
    )
    ver = prov.install("ValidPassword123")
    assert ver == 1
    assert runner.owner_marker == "retry-owner"

    owner_write_timeouts = [
        timeout
        for argv, timeout in runner.run_timeouts
        if any(f"> {OWNER_FILE}" in a for a in argv)
    ]
    # 3 initial attempts (all 60s) + 1 final write after password (15s).
    assert len(owner_write_timeouts) == 4
    assert owner_write_timeouts[:3] == [INITIAL_OWNER_WRITE_TIMEOUT] * 3
    assert INITIAL_OWNER_WRITE_TIMEOUT == 60.0


def test_b1_taskkill_uses_absolute_systemroot_never_shutil_which(monkeypatch: pytest.MonkeyPatch) -> None:
    """B1: taskkill.exe is always resolved from %SystemRoot%\\System32\\taskkill.exe."""
    monkeypatch.setenv("SystemRoot", r"D:\CustomWin")
    assert _taskkill_executable() == r"D:\CustomWin\System32\taskkill.exe"

    monkeypatch.delenv("SystemRoot", raising=False)
    monkeypatch.delenv("SYSTEMROOT", raising=False)
    assert _taskkill_executable() == r"C:\Windows\System32\taskkill.exe"

    # Verify _kill_process_tree invokes the resolved absolute path on win32 real Popen.
    called_cmds: list[list[str]] = []

    class _FakeRealPopen(subprocess.Popen):  # type: ignore[type-arg]
        def __init__(self) -> None:
            self.pid = 42424
            self.killed = False

        def kill(self) -> None:
            self.killed = True

    monkeypatch.setenv("SystemRoot", r"E:\WinSys")
    monkeypatch.setattr(provisioner_mod.sys, "platform", "win32")
    monkeypatch.setattr(
        provisioner_mod.subprocess,
        "run",
        lambda cmd, **_kw: called_cmds.append(list(cmd)),
    )
    fake_popen = _FakeRealPopen()
    _kill_process_tree(fake_popen)
    assert fake_popen.killed is True
    assert called_cmds == [[r"E:\WinSys\System32\taskkill.exe", "/PID", "42424", "/T", "/F"]]


def test_b2_kill_process_tree_does_not_close_stdout_or_stderr() -> None:
    """B2: _kill_process_tree kills the process and leaves pipe closing to reader threads."""

    class _NoCloseStream:
        def __init__(self) -> None:
            self.close_called = False

        def close(self) -> None:
            self.close_called = True
            raise AssertionError("stream.close() must not be called by _kill_process_tree")

    class _SpyProc:
        def __init__(self) -> None:
            self.stdin = _NoCloseStream()
            self.stdout = _NoCloseStream()
            self.stderr = _NoCloseStream()
            self.killed = False

        def kill(self) -> None:
            self.killed = True

    proc = _SpyProc()
    _kill_process_tree(proc)
    assert proc.killed is True
    assert proc.stdout.close_called is False
    assert proc.stderr.close_called is False
    assert proc.stdin.close_called is False
