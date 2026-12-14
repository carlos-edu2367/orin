"""Unit tests for OrinPcManager lifecycle, M2 cancel/shutdown, M3 _op_lock/UNINSTALLING, M7 mirrored, M8, owner, cache."""
from __future__ import annotations

import hashlib
import io
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from agentos.orin_pc.client import OrinPcClient
from agentos.orin_pc.manager import OrinPcManager
from agentos.orin_pc.models import OWNER_FILE, PROVISION_VERSION_FILE, OrinPcError, PcState
from agentos.orin_pc.provisioner import Provisioner, expected_wsl_conf_sha256
from agentos.orin_pc.settings import OrinPcStateStore
from agentos.orin_pc.wsl import WslCommandResult, WslDistroInfo, WslRunner


def _make_assets(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "provision.sh").write_bytes(b"#!/bin/sh\necho ORIN_PC_PROGRESS 50 packages\n")
    (root / "wsl.conf").write_bytes(b"[boot]\nsystemd=false\n[automount]\nenabled=false\n")
    (root / "orin-pc-agent").write_bytes(b"#!/usr/bin/env python3\n")
    (root / "orin-pc-chromium").write_bytes(b"#!/usr/bin/env python3\n")
    return root


class _FakeRelayProc:
    def __init__(self) -> None:
        self.stdin = io.BytesIO()
        self.stdout = io.BytesIO(b"RFB 003.008\n")
        self.stderr = io.BytesIO()
        self._rc: int | None = None

    def poll(self) -> int | None:
        return self._rc

    def terminate(self) -> None:
        self._rc = 0

    def kill(self) -> None:
        self._rc = 9

    def wait(self, timeout: float | None = None) -> int:
        if self._rc is None:
            self._rc = 0
        return self._rc


class _FakeProvisionProc:
    def __init__(self, lines: list[bytes], rc: int = 0, stderr: bytes = b"") -> None:
        self.stdin = io.BytesIO()
        self.stdout = io.BytesIO(b"".join(lines))
        self.stderr = io.BytesIO(stderr)
        self._rc = rc
        self.killed = False

    def poll(self) -> int | None:
        return self._rc

    def wait(self, timeout: float | None = None) -> int:
        return self._rc

    def kill(self) -> None:
        self.killed = True
        self._rc = 9


class _BlockingStdout:
    def __init__(self) -> None:
        self._gate = threading.Event()

    def __iter__(self):
        yield b"ORIN_PC_PROGRESS 15 update\n"
        self._gate.wait(timeout=10.0)

    def close(self) -> None:
        self._gate.set()


def _wait_until(predicate: Any, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        time.sleep(0.01)


class _BlockingProvisionProc:
    def __init__(self) -> None:
        self.stdin = None
        self.stdout = _BlockingStdout()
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


class _FakeAgentClient:
    def __init__(self, *, provision_version: int = 1, start_gate: threading.Event | None = None) -> None:
        self.provision_version = provision_version
        self.start_gate = start_gate
        self.connected = False
        self.closed = False
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.in_session_start = threading.Event()

    def is_alive(self) -> bool:
        return self.connected and not self.closed

    def connect(self) -> None:
        self.connected = True
        self.closed = False

    def close(self) -> None:
        self.closed = True
        self.connected = False

    def hello(self) -> dict[str, Any]:
        self.calls.append(("hello", {}))
        return {"protocol": 1, "agent_version": "1.0.0", "provision_version": self.provision_version}

    def session_start(self, width: int, height: int) -> dict[str, Any]:
        self.calls.append(("session_start", {"width": width, "height": height}))
        self.in_session_start.set()
        if self.start_gate is not None:
            self.start_gate.wait(timeout=5.0)
        return {"started": True, "geometry": f"{width}x{height}", "vnc_socket": "/home/orin/.orin-pc/run/vnc.sock"}

    def session_stop(self, timeout: float | None = None) -> dict[str, Any]:
        self.calls.append(("session_stop", {}))
        return {"stopped": True}

    def set_resolution(self, width: int, height: int) -> dict[str, Any]:
        self.calls.append(("set_resolution", {"width": width, "height": height}))
        return {"geometry": f"{width}x{height}"}

    def snapshot(self, *, max_chars: int = 6000) -> dict[str, Any]:
        self.calls.append(("snapshot", {"max_chars": max_chars}))
        return {"captured_at": "2026-12-10T16:00:00Z", "active_window": {"title": "Terminal"}}


class _FakeRunner(WslRunner):
    def __init__(
        self,
        *,
        wslconfig_path: Path,
        wsl_conf_sha: str,
        provision_rc: int = 0,
        provision_stderr: bytes = b"",
        owner_marker: str | None = None,
        custom_provision_proc: Any = None,
        custom_install_proc: Any = None,
        on_unregister: Any = None,
    ) -> None:
        super().__init__(executable="wsl.exe", wslconfig_path=wslconfig_path)
        self.distros: dict[str, WslDistroInfo] = {}
        self.wsl_conf_sha = wsl_conf_sha
        self.provision_rc = provision_rc
        self.provision_stderr = provision_stderr
        self.owner_marker = owner_marker
        self.custom_provision_proc = custom_provision_proc
        self.custom_install_proc = custom_install_proc
        self.on_unregister = on_unregister
        self.run_log: list[tuple[list[str], bytes | None]] = []
        self.spawn_log: list[list[str]] = []
        self.relays_spawned: list[_FakeRelayProc] = []
        # What /opt/orin-pc/PROVISION_VERSION holds inside the distro (None = provisioning never finished).
        self.installed_provision_version: int | None = 1

    def run(self, args, *, input=None, timeout=30.0) -> WslCommandResult:  # noqa: A002
        argv = list(args)
        raw_in = input.encode("utf-8") if isinstance(input, str) else input
        self.run_log.append((argv, raw_in))

        if OWNER_FILE in argv and "/bin/cat" in argv:
            if self.owner_marker is None:
                return WslCommandResult(1, "", "/bin/cat: /etc/orin-pc/owner: No such file or directory\n")
            return WslCommandResult(0, f"{self.owner_marker}\n", "")
        if any(f"> {OWNER_FILE}" in a for a in argv) and raw_in is not None:
            self.owner_marker = raw_in.decode("utf-8").strip()
            return WslCommandResult(0, "", "")
        if PROVISION_VERSION_FILE in argv and "/bin/cat" in argv:
            if self.installed_provision_version is None:
                return WslCommandResult(1, "", "/bin/cat: /opt/orin-pc/PROVISION_VERSION: No such file or directory\n")
            return WslCommandResult(0, f"{self.installed_provision_version}\n", "")
        if any(f"> {PROVISION_VERSION_FILE}" in a for a in argv) and raw_in is not None:
            self.installed_provision_version = int(raw_in.decode("utf-8").strip())
            return WslCommandResult(0, "", "")
        if argv == ["--version"]:
            return WslCommandResult(0, "Versão do WSL: 2.6.3.0\n", "")
        if argv == ["-l", "-v"]:
            lines = ["  NAME STATE VERSION"]
            for d in self.distros.values():
                lines.append(f"  {d.name} {d.state} {d.version}")
            return WslCommandResult(0, "\n".join(lines) + "\n", "")
        if argv[:2] == ["--install", "Debian"]:
            name = argv[argv.index("--name") + 1]
            self.distros[name] = WslDistroInfo(name, "Stopped", 2)
            return WslCommandResult(0, "", "")
        if argv[:1] == ["--terminate"]:
            name = argv[1]
            if name in self.distros:
                self.distros[name] = WslDistroInfo(name, "Stopped", 2)
            return WslCommandResult(0, "", "")
        if argv[:1] == ["--unregister"]:
            if callable(self.on_unregister):
                self.on_unregister()
            self.distros.pop(argv[1], None)
            return WslCommandResult(0, "", "")
        if "/usr/bin/sha256sum" in argv:
            return WslCommandResult(0, f"{self.wsl_conf_sha}  /etc/wsl.conf\n", "")
        if any("/bin/cat > /etc/wsl.conf" in a for a in argv) and raw_in is not None:
            self.wsl_conf_sha = hashlib.sha256(raw_in).hexdigest()
            return WslCommandResult(0, "", "")
        if any("/bin/chmod 1777 /tmp/.X11-unix" in a for a in argv):
            if len(argv) >= 2 and argv[0] == "-d" and argv[1] in self.distros:
                self.distros[argv[1]] = WslDistroInfo(argv[1], "Running", 2)
            return WslCommandResult(0, "", "")
        return WslCommandResult(0, "", "")

    def spawn(self, args, **kwargs) -> Any:
        argv = list(args)
        self.spawn_log.append(argv)
        if argv[:2] == ["--install", "Debian"]:
            if self.custom_install_proc is not None:
                return self.custom_install_proc
            name = argv[argv.index("--name") + 1]
            self.distros[name] = WslDistroInfo(name, "Stopped", 2)
            return _FakeProvisionProc([b"installed\n"], rc=0)
        if "/usr/bin/socat" in argv:
            proc = _FakeRelayProc()
            self.relays_spawned.append(proc)
            return proc
        if self.custom_provision_proc is not None:
            return self.custom_provision_proc
        return _FakeProvisionProc(
            [b"ORIN_PC_PROGRESS 35 apt\n", b"ORIN_PC_PROGRESS 75 packages\n"],
            rc=self.provision_rc,
            stderr=self.provision_stderr,
        )


def test_manager_full_lifecycle_state_json_mirrored_guard_wsl_conf_restore_and_viewers(tmp_path: Path) -> None:
    assets_dir = _make_assets(tmp_path / "assets")
    expected_sha = expected_wsl_conf_sha256(assets_dir)
    wslconfig = tmp_path / ".wslconfig"
    wslconfig.write_text("[wsl2]\nnetworkingMode=mirrored\n", encoding="utf-8")

    # Start with tampered wsl.conf sha to verify start() restores it + calls --terminate
    runner = _FakeRunner(wslconfig_path=wslconfig, wsl_conf_sha="deadbeef" * 8)
    agents: list[_FakeAgentClient] = []

    def agent_factory(_r, _d):
        a = _FakeAgentClient(provision_version=1)
        agents.append(a)
        return a

    data_dir = tmp_path / "orin-pc"
    disk_dir = data_dir / "disk"
    manager = OrinPcManager(
        distro="orin-pc-test",
        data_dir=data_dir,
        disk_dir=disk_dir,
        runner=runner,
        assets_dir=assets_dir,
        agent_client_factory=agent_factory,
    )
    client = OrinPcClient(distro="orin-pc-test", data_dir=data_dir, runner=runner)

    st0 = manager.status()
    assert st0["available"] is True
    assert st0["state"] == PcState.NOT_INSTALLED.value
    assert st0["wsl"] == {"version": "2.6.3.0", "networking_mode": "mirrored"}
    assert st0["settings"]["allow_mirrored_networking"] is False
    assert client.is_running() is False

    # Install in background
    st_inst = manager.install("MyStrongPwd123")
    assert st_inst["state"] in {PcState.INSTALLING.value, PcState.STOPPED.value}
    manager.wait_for_install(timeout=5.0)

    st_stopped = manager.status()
    assert st_stopped["state"] == PcState.STOPPED.value
    assert st_stopped["provision_version"] == 1
    assert st_stopped["needs_reprovision"] is False
    assert st_stopped["needs_restart"] is False

    # M7: mirrored networking blocks start() and restart() until explicitly allowed in settings
    with pytest.raises(OrinPcError) as exc_mirrored:
        manager.start()
    assert exc_mirrored.value.code == "networking_mirrored"
    assert exc_mirrored.value.status_code == 409

    with pytest.raises(OrinPcError) as exc_mirrored_restart:
        manager.restart()
    assert exc_mirrored_restart.value.code == "networking_mirrored"
    assert exc_mirrored_restart.value.status_code == 409

    # Opt-in to mirrored networking
    st_opt = manager.update_settings(allow_mirrored_networking=True)
    assert st_opt["settings"]["allow_mirrored_networking"] is True

    # Start restores tampered wsl.conf, terminates, prepares /tmp/.X11-unix, hello, session_start(1600, 900)
    st_run = manager.start()
    assert st_run["state"] == PcState.RUNNING.value
    assert st_run["needs_restart"] is False
    assert st_run["session"]["geometry"] == "1600x900"
    assert runner.wsl_conf_sha == expected_sha
    assert any(argv == ["--terminate", "orin-pc-test"] for argv, _ in runner.run_log)
    assert any("/bin/chmod 1777 /tmp/.X11-unix" in " ".join(argv) for argv, _ in runner.run_log)
    assert ("session_start", {"width": 1600, "height": 900}) in agents[-1].calls
    assert client.is_running() is True
    assert client.state()["geometry"] == "1600x900"  # type: ignore[index]

    # Update fixed resolution while running triggers set_resolution and updates state.json
    st_res = manager.update_settings(resolution="1920x1080")
    assert st_res["session"]["geometry"] == "1920x1080"
    assert ("set_resolution", {"width": 1920, "height": 1080}) in agents[-1].calls
    assert client.state()["geometry"] == "1920x1080"  # type: ignore[index]

    # VNC relays: max 4 concurrent viewers
    relays = [manager.open_vnc_relay() for _ in range(4)]
    assert manager.status()["viewers"] == 4
    with pytest.raises(OrinPcError) as exc_many:
        manager.open_vnc_relay()
    assert exc_many.value.code == "too_many_viewers"
    assert exc_many.value.status_code == 429

    # Closing one frees a slot
    relays[0].close()
    assert manager.status()["viewers"] == 3
    extra = manager.open_vnc_relay()
    assert manager.status()["viewers"] == 4
    extra.close()
    for r in relays[1:]:
        r.close()
    assert manager.status()["viewers"] == 0

    # Stop transitions to stopped and updates state.json
    st_after_stop = manager.stop()
    assert st_after_stop["state"] == PcState.STOPPED.value
    assert client.is_running() is False

    # Uninstall requires exact distro confirmation
    with pytest.raises(OrinPcError) as exc_conf:
        manager.uninstall("wrong")
    assert exc_conf.value.code == "confirmation_mismatch"

    st_uninst = manager.uninstall("orin-pc-test")
    assert st_uninst["state"] == PcState.NOT_INSTALLED.value
    assert not disk_dir.exists()
    assert client.state()["state"] == "not_installed"  # type: ignore[index]


def test_manager_install_error_never_leaks_password_in_logs_status_or_disk(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assets_dir = _make_assets(tmp_path / "assets")
    expected_sha = expected_wsl_conf_sha256(assets_dir)
    secret = "UltraSecretPass!9876"
    runner = _FakeRunner(
        wslconfig_path=tmp_path / ".wslconfig",
        wsl_conf_sha=expected_sha,
        provision_rc=1,
        provision_stderr=f"fatal error near {secret}\n".encode("utf-8"),
    )
    data_dir = tmp_path / "orin-pc"
    manager = OrinPcManager(
        distro="orin-pc-test",
        data_dir=data_dir,
        runner=runner,
        assets_dir=assets_dir,
    )

    with caplog.at_level(logging.DEBUG):
        manager.install(secret)
        manager.wait_for_install(timeout=5.0)

    st = manager.status()
    assert st["state"] == PcState.ERROR.value
    assert st["error"] is not None
    assert st["error"]["code"] == "provision_failed"
    assert secret not in json.dumps(st)
    assert secret not in caplog.text

    for file_path in data_dir.rglob("*"):
        if file_path.is_file():
            assert secret not in file_path.read_text(encoding="utf-8", errors="replace")

    for argv, _ in runner.run_log:
        assert all(secret not in arg for arg in argv)


def test_manager_reports_interrupted_install_and_allows_reinstall_when_owned(tmp_path: Path) -> None:
    """A distro whose provisioning never finished must not look installed; owned distro can be resumed."""
    assets_dir = _make_assets(tmp_path / "assets")
    owner = "owned-by-this-orin-install"
    runner = _FakeRunner(
        wslconfig_path=tmp_path / ".wslconfig",
        wsl_conf_sha=expected_wsl_conf_sha256(assets_dir),
        owner_marker=owner,
    )
    runner.distros["orin-pc-test"] = WslDistroInfo("orin-pc-test", "Stopped", 2)
    runner.installed_provision_version = None
    agents: list[_FakeAgentClient] = []
    manager = OrinPcManager(
        distro="orin-pc-test",
        data_dir=tmp_path / "orin-pc",
        runner=runner,
        assets_dir=assets_dir,
        owner_id=owner,
        agent_client_factory=lambda _r, _d: agents.append(_FakeAgentClient()) or agents[-1],
    )

    status = manager.status()
    assert status["state"] == "error"
    assert status["error"]["code"] == "install_incomplete"

    with pytest.raises(OrinPcError) as excinfo:
        manager.start()
    assert excinfo.value.code == "install_incomplete"
    assert agents == []

    # Installing again re-provisions the owned existing distro and leaves it ready.
    manager.install("Outra-Senha-123")
    manager.wait_for_install(timeout=10)
    assert manager.status()["state"] == "stopped"
    assert not any(argv[:2] == ["--install", "Debian"] for argv, _ in runner.run_log)


def test_manager_refuses_uninstall_and_reinstall_when_distro_not_owned(tmp_path: Path) -> None:
    assets_dir = _make_assets(tmp_path / "assets")
    runner = _FakeRunner(
        wslconfig_path=tmp_path / ".wslconfig",
        wsl_conf_sha=expected_wsl_conf_sha256(assets_dir),
        owner_marker="foreign-owner-id",
    )
    runner.distros["orin-pc-test"] = WslDistroInfo("orin-pc-test", "Stopped", 2)
    data_dir = tmp_path / "orin-pc"
    disk_dir = data_dir / "disk"
    disk_dir.mkdir(parents=True)
    (disk_dir / "sentinel.txt").write_text("keep", encoding="utf-8")

    manager = OrinPcManager(
        distro="orin-pc-test",
        data_dir=data_dir,
        disk_dir=disk_dir,
        runner=runner,
        assets_dir=assets_dir,
        owner_id="my-owner-id",
    )

    with pytest.raises(OrinPcError) as exc_uninst:
        manager.uninstall("orin-pc-test")
    assert exc_uninst.value.code == "distro_not_owned"
    assert exc_uninst.value.status_code == 409
    assert "orin-pc-test" in runner.distros
    assert (disk_dir / "sentinel.txt").exists()


def test_manager_adopts_finished_install_without_state_json(tmp_path: Path) -> None:
    assets_dir = _make_assets(tmp_path / "assets")
    runner = _FakeRunner(wslconfig_path=tmp_path / ".wslconfig", wsl_conf_sha=expected_wsl_conf_sha256(assets_dir))
    runner.distros["orin-pc-test"] = WslDistroInfo("orin-pc-test", "Stopped", 2)
    manager = OrinPcManager(distro="orin-pc-test", data_dir=tmp_path / "orin-pc", runner=runner, assets_dir=assets_dir)

    status = manager.status()
    assert status["state"] == "stopped"
    assert status["provision_version"] == 1


def _wait_for_reattach(manager: OrinPcManager, timeout: float = 5.0) -> None:
    """Wait until the background reattach finished: RUNNING and the operation lock released.

    The reattach thread sets RUNNING before it releases ``_op_lock``; an operation called in between gets 409
    ``operation_in_progress`` (raced under pytest -n auto and on the slower Linux CI runner).
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and (manager.status()["state"] != "running" or manager._op_lock.locked()):
        time.sleep(0.02)


def test_manager_b3_preserves_live_running_state_json_and_reattach_sets_needs_restart(tmp_path: Path) -> None:
    """B3 + M8: __init__ preserves state.json='running' when WSL distro is Running; reattach restores wsl.conf without terminate."""
    assets_dir = _make_assets(tmp_path / "assets")
    expected_sha = expected_wsl_conf_sha256(assets_dir)
    data_dir = tmp_path / "orin-pc"
    OrinPcStateStore(data_dir / "state.json").write(state="running", geometry="1600x900", provision_version=1)

    # Distro is truly Running in WSL, and /etc/wsl.conf diverged.
    runner = _FakeRunner(wslconfig_path=tmp_path / ".wslconfig", wsl_conf_sha="bad" * 21 + "b")
    runner.distros["orin-pc-test"] = WslDistroInfo("orin-pc-test", "Running", 2)
    agents: list[_FakeAgentClient] = []

    manager = OrinPcManager(
        distro="orin-pc-test",
        data_dir=data_dir,
        runner=runner,
        assets_dir=assets_dir,
        agent_client_factory=lambda _r, _d: agents.append(_FakeAgentClient()) or agents[-1],
    )
    # B3: Constructing a manager (e.g. launcher self-check) MUST NOT clobber state.json of a running PC.
    persisted = OrinPcStateStore(data_dir / "state.json").load()
    assert persisted is not None
    assert persisted["state"] == "running"
    assert persisted["geometry"] == "1600x900"

    # Calling status() triggers one-time background reattach.
    manager.status()
    _wait_for_reattach(manager)

    st = manager.status()
    assert st["state"] == "running"
    assert st["needs_restart"] is True
    assert runner.wsl_conf_sha == expected_sha
    # Crucial M8 invariant: reattach restored /etc/wsl.conf WITHOUT terminating the live desktop!
    assert not any("--terminate" in argv for argv, _ in runner.run_log)

    # Restart clears needs_restart.
    st_restarted = manager.restart()
    assert st_restarted["state"] == "running"
    assert st_restarted["needs_restart"] is False


def test_manager_b3_init_overwrites_stale_running_state_json_when_distro_diverges(tmp_path: Path) -> None:
    """B3 + M8: When state.json says 'running' but WSL shows Stopped or absent, __init__ fixes state.json."""
    assets_dir = _make_assets(tmp_path / "assets")
    expected_sha = expected_wsl_conf_sha256(assets_dir)

    # 1. Distro is Stopped -> state.json rewritten to "stopped".
    data_stopped = tmp_path / "stopped"
    OrinPcStateStore(data_stopped / "state.json").write(state="running", geometry="1600x900", provision_version=1)
    runner_stopped = _FakeRunner(wslconfig_path=tmp_path / ".wslconfig", wsl_conf_sha=expected_sha)
    runner_stopped.distros["orin-pc-test"] = WslDistroInfo("orin-pc-test", "Stopped", 2)
    OrinPcManager(distro="orin-pc-test", data_dir=data_stopped, runner=runner_stopped, assets_dir=assets_dir)
    persisted_stopped = OrinPcStateStore(data_stopped / "state.json").load()
    assert persisted_stopped is not None
    assert persisted_stopped["state"] == "stopped"

    # 2. Distro does not exist -> state.json rewritten to "not_installed".
    data_missing = tmp_path / "missing"
    OrinPcStateStore(data_missing / "state.json").write(state="running", geometry="1600x900", provision_version=1)
    runner_missing = _FakeRunner(wslconfig_path=tmp_path / ".wslconfig", wsl_conf_sha=expected_sha)
    OrinPcManager(distro="orin-pc-test", data_dir=data_missing, runner=runner_missing, assets_dir=assets_dir)
    persisted_missing = OrinPcStateStore(data_missing / "state.json").load()
    assert persisted_missing is not None
    assert persisted_missing["state"] == "not_installed"


def test_manager_m2_cancel_install_and_shutdown_cancels_active_install(tmp_path: Path) -> None:
    assets_dir = _make_assets(tmp_path / "assets")
    blocking1 = _BlockingProvisionProc()
    runner1 = _FakeRunner(
        wslconfig_path=tmp_path / ".wslconfig",
        wsl_conf_sha=expected_wsl_conf_sha256(assets_dir),
        custom_provision_proc=blocking1,
    )
    prov1 = Provisioner(
        runner1,
        distro="orin-pc-test",
        data_dir=tmp_path / "m1",
        assets_dir=assets_dir,
        provision_idle_timeout=30.0,
        provision_total_timeout=60.0,
    )
    manager1 = OrinPcManager(
        distro="orin-pc-test",
        data_dir=tmp_path / "m1",
        runner=runner1,
        provisioner=prov1,
        assets_dir=assets_dir,
    )

    with pytest.raises(OrinPcError) as exc_not_inst:
        manager1.cancel_install()
    assert exc_not_inst.value.code == "not_installing"

    manager1.install("MyStrongPwd123")
    # Cancel once provisioning is actually running (a fixed sleep raced the install thread under pytest -n auto).
    _wait_until(lambda: any("provision.sh" in " ".join(argv) for argv in runner1.spawn_log))
    st_cancelled = manager1.cancel_install()
    assert blocking1.killed is True
    assert st_cancelled["state"] == PcState.ERROR.value
    assert st_cancelled["error"]["code"] == "install_cancelled"

    # Shutdown also cancels an active install.
    blocking2 = _BlockingProvisionProc()
    runner2 = _FakeRunner(
        wslconfig_path=tmp_path / ".wslconfig",
        wsl_conf_sha=expected_wsl_conf_sha256(assets_dir),
        custom_provision_proc=blocking2,
    )
    prov2 = Provisioner(
        runner2,
        distro="orin-pc-test",
        data_dir=tmp_path / "m2",
        assets_dir=assets_dir,
    )
    manager2 = OrinPcManager(
        distro="orin-pc-test",
        data_dir=tmp_path / "m2",
        runner=runner2,
        provisioner=prov2,
        assets_dir=assets_dir,
    )
    manager2.install("MyStrongPwd123")
    _wait_until(lambda: any("provision.sh" in " ".join(argv) for argv in runner2.spawn_log))
    manager2.shutdown()
    assert blocking2.killed is True
    assert manager2.status()["state"] == PcState.ERROR.value
    assert manager2.status()["error"]["code"] == "install_cancelled"


def test_manager_m3_op_lock_blocks_concurrent_ops_and_uninstall_transitions_through_uninstalling(
    tmp_path: Path,
) -> None:
    assets_dir = _make_assets(tmp_path / "assets")
    owner = "owner-m3"
    start_gate = threading.Event()
    observed_states_during_unregister: list[str] = []

    runner = _FakeRunner(
        wslconfig_path=tmp_path / ".wslconfig",
        wsl_conf_sha=expected_wsl_conf_sha256(assets_dir),
        owner_marker=owner,
    )
    runner.distros["orin-pc-test"] = WslDistroInfo("orin-pc-test", "Stopped", 2)
    agent = _FakeAgentClient(start_gate=start_gate)

    manager = OrinPcManager(
        distro="orin-pc-test",
        data_dir=tmp_path / "orin-pc",
        runner=runner,
        assets_dir=assets_dir,
        owner_id=owner,
        agent_client_factory=lambda _r, _d: agent,
    )
    runner.on_unregister = lambda: observed_states_during_unregister.append(manager.status()["state"])

    # Start in a worker thread and pause inside session_start (state == STARTING, _op_lock held).
    start_result: dict[str, Any] = {}

    def _do_start() -> None:
        start_result["status"] = manager.start()

    t = threading.Thread(target=_do_start, daemon=True)
    t.start()
    assert agent.in_session_start.wait(timeout=5.0)
    assert manager.status()["state"] == PcState.STARTING.value

    # Concurrent start, stop, and uninstall must all be rejected immediately with 409 starting.
    for call in (manager.start, manager.stop, lambda: manager.uninstall("orin-pc-test")):
        with pytest.raises(OrinPcError) as exc:
            call()
        assert exc.value.code == "starting"
        assert exc.value.status_code == 409

    start_gate.set()
    t.join(timeout=5.0)
    assert start_result["status"]["state"] == PcState.RUNNING.value

    # Uninstall transitions through UNINSTALLING while running wsl --unregister.
    final = manager.uninstall("orin-pc-test")
    assert observed_states_during_unregister == [PcState.UNINSTALLING.value]
    assert final["state"] == PcState.NOT_INSTALLED.value


def test_manager_status_caches_wsl_queries_for_ttl_and_invalidates_on_mutation(tmp_path: Path) -> None:
    assets_dir = _make_assets(tmp_path / "assets")
    runner = _FakeRunner(wslconfig_path=tmp_path / ".wslconfig", wsl_conf_sha=expected_wsl_conf_sha256(assets_dir))
    runner.distros["orin-pc-test"] = WslDistroInfo("orin-pc-test", "Stopped", 2)
    manager = OrinPcManager(
        distro="orin-pc-test",
        data_dir=tmp_path / "orin-pc",
        runner=runner,
        assets_dir=assets_dir,
        agent_client_factory=lambda _r, _d: _FakeAgentClient(),
        status_cache_ttl=2.0,
    )

    manager.status()
    count_after_first = len(runner.run_log)
    # Rapid consecutive status() calls within the 2s TTL hit the cache (zero extra wsl.exe invocations).
    for _ in range(5):
        manager.status()
    assert len(runner.run_log) == count_after_first

    # Mutation invalidates the cache immediately.
    manager.start()
    assert len(runner.run_log) > count_after_first


def test_manager_reattaches_once_to_a_desktop_left_running(tmp_path: Path) -> None:
    """keep_running_on_exit leaves the distro running; a new Orin process reconnects without a click."""
    assets_dir = _make_assets(tmp_path / "assets")
    runner = _FakeRunner(wslconfig_path=tmp_path / ".wslconfig", wsl_conf_sha=expected_wsl_conf_sha256(assets_dir))
    runner.distros["orin-pc-test"] = WslDistroInfo("orin-pc-test", "Running", 2)
    agents: list[_FakeAgentClient] = []
    manager = OrinPcManager(
        distro="orin-pc-test",
        data_dir=tmp_path / "orin-pc",
        runner=runner,
        assets_dir=assets_dir,
        agent_client_factory=lambda _r, _d: agents.append(_FakeAgentClient()) or agents[-1],
    )

    manager.status()
    _wait_for_reattach(manager)
    assert manager.status()["state"] == "running"
    assert len(agents) == 1
    assert manager.is_running() is True
    assert manager.settings().context_sharing is True

    # A stopped distro is never started behind the person's back.
    manager.stop()
    for _ in range(3):
        manager.status()
    assert manager.status()["state"] == "stopped"
    assert len(agents) == 1


class _KeepAliveRunner(_FakeRunner):
    """Records the detached keep-alive client and answers pgrep/pkill for it."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.detached: list[list[str]] = []
        self.keeper_alive = False

    def run(self, args, *, input=None, timeout=30.0) -> WslCommandResult:  # noqa: A002
        argv = list(args)
        if "/usr/bin/pgrep" in argv:
            return WslCommandResult(0 if self.keeper_alive else 1, "", "")
        if "/usr/bin/pkill" in argv:
            was_alive, self.keeper_alive = self.keeper_alive, False
            return WslCommandResult(0 if was_alive else 1, "", "")
        if "--terminate" in argv:
            self.keeper_alive = False
        return super().run(argv, input=input, timeout=timeout)

    def spawn_detached(self, args) -> int:
        self.detached.append(list(args))
        self.keeper_alive = True
        return 4242


def test_manager_keep_alive_client_follows_keep_running_on_exit(tmp_path: Path) -> None:
    """WSL stops an instance with no wsl.exe client: a detached one holds the PC after Orin closes, only when asked."""
    assets_dir = _make_assets(tmp_path / "assets")
    runner = _KeepAliveRunner(wslconfig_path=tmp_path / ".wslconfig", wsl_conf_sha=expected_wsl_conf_sha256(assets_dir))
    runner.distros["orin-pc-test"] = WslDistroInfo("orin-pc-test", "Stopped", 2)
    manager = OrinPcManager(
        distro="orin-pc-test",
        data_dir=tmp_path / "orin-pc",
        runner=runner,
        assets_dir=assets_dir,
        agent_client_factory=lambda _r, _d: _FakeAgentClient(),
        keep_alive_client=True,
    )

    assert manager.start()["state"] == "running"
    keeper = ["-d", "orin-pc-test", "-u", "orin", "--exec", "/bin/sleep", "infinity"]
    assert runner.detached == [keeper]

    # Already held: a second start-path call does not stack another client.
    manager._sync_keep_alive(True)
    assert runner.detached == [keeper]

    # Turning the option off releases the distro; turning it on again holds it.
    manager.update_settings(keep_running_on_exit=False)
    assert runner.keeper_alive is False
    manager.update_settings(keep_running_on_exit=True)
    assert runner.keeper_alive is True
    assert len(runner.detached) == 2


def test_manager_without_keep_alive_never_spawns_detached(tmp_path: Path) -> None:
    assets_dir = _make_assets(tmp_path / "assets")
    runner = _KeepAliveRunner(wslconfig_path=tmp_path / ".wslconfig", wsl_conf_sha=expected_wsl_conf_sha256(assets_dir))
    runner.distros["orin-pc-test"] = WslDistroInfo("orin-pc-test", "Stopped", 2)
    manager = OrinPcManager(
        distro="orin-pc-test",
        data_dir=tmp_path / "orin-pc",
        runner=runner,
        assets_dir=assets_dir,
        agent_client_factory=lambda _r, _d: _FakeAgentClient(),
    )
    assert manager.start()["state"] == "running"
    assert runner.detached == []


def test_manager_shutdown_respects_keep_running_on_exit(tmp_path: Path) -> None:
    assets_dir = _make_assets(tmp_path / "assets")
    expected_sha = expected_wsl_conf_sha256(assets_dir)
    runner = _FakeRunner(wslconfig_path=tmp_path / ".wslconfig", wsl_conf_sha=expected_sha)
    runner.distros["orin-pc-test"] = WslDistroInfo("orin-pc-test", "Stopped", 2)

    agents: list[_FakeAgentClient] = []
    manager = OrinPcManager(
        distro="orin-pc-test",
        data_dir=tmp_path / "orin-pc",
        runner=runner,
        assets_dir=assets_dir,
        agent_client_factory=lambda _r, _d: agents.append(_FakeAgentClient()) or agents[-1],
    )

    manager.start()
    runner.run_log.clear()

    # Default keep_running_on_exit=True: closes agent but does NOT terminate distro
    manager.shutdown()
    assert agents[-1].closed is True
    assert not any("--terminate" in argv for argv, _ in runner.run_log)

    # With keep_running_on_exit=False: closes agent AND terminates distro
    manager.start()
    manager.update_settings(keep_running_on_exit=False)
    runner.run_log.clear()
    manager.shutdown()
    assert agents[-1].closed is True
    assert any(argv == ["--terminate", "orin-pc-test"] for argv, _ in runner.run_log)


def test_manager_stop_and_restart_refuse_before_any_effect_while_a_cancelled_install_finishes(tmp_path: Path) -> None:
    """r4 6.1: restart() used to terminate the distro and only then refuse; stop() let the old worker flip the state."""
    assets_dir = _make_assets(tmp_path / "assets")
    runner = _FakeRunner(wslconfig_path=tmp_path / ".wslconfig", wsl_conf_sha=expected_wsl_conf_sha256(assets_dir))
    runner.distros["orin-pc-test"] = WslDistroInfo("orin-pc-test", "Stopped", 2)
    manager = OrinPcManager(
        distro="orin-pc-test",
        data_dir=tmp_path / "orin-pc",
        runner=runner,
        assets_dir=assets_dir,
        agent_client_factory=lambda _r, _d: _FakeAgentClient(),
    )
    manager.start()
    release = threading.Event()
    lingering = threading.Thread(target=release.wait, daemon=True)
    lingering.start()
    manager._install_thread = lingering  # a cancelled install's worker still finishing
    runner.run_log.clear()
    try:
        for operation in (manager.stop, manager.restart):
            with pytest.raises(OrinPcError) as exc:
                operation()
            assert exc.value.code == "install_cancelling"
        assert not any("--terminate" in argv for argv, _ in runner.run_log)
        assert manager.status()["state"] == "running"
    finally:
        release.set()
        lingering.join(timeout=2)


def test_manager_n4_install_cancelling_and_old_worker_never_overwrites_state(tmp_path: Path) -> None:
    """N4: install() returns 409 install_cancelling while old worker is alive; old worker never overwrites state."""
    assets_dir = _make_assets(tmp_path / "assets")
    expected_sha = expected_wsl_conf_sha256(assets_dir)
    runner = _FakeRunner(wslconfig_path=tmp_path / ".wslconfig", wsl_conf_sha=expected_sha)

    release_worker = threading.Event()
    worker_started = threading.Event()

    class _StubbornProvisioner(Provisioner):
        def install(self, password: str, progress_cb=None, *, cancel_event=None) -> int:
            worker_started.set()
            release_worker.wait(timeout=10.0)
            raise OrinPcError("install_cancelled", "A instalação do Orin PC foi cancelada.", status_code=409)

    prov = _StubbornProvisioner(runner, distro="orin-pc-test", data_dir=tmp_path / "n4", assets_dir=assets_dir)
    manager = OrinPcManager(
        distro="orin-pc-test",
        data_dir=tmp_path / "n4",
        runner=runner,
        provisioner=prov,
        assets_dir=assets_dir,
    )

    # 1. Start install, force state to ERROR while worker thread is STILL alive (simulating cancel_install timeout).
    manager.install("ValidPassword123")
    assert worker_started.wait(timeout=5.0)
    old_cancel_event = manager._install_cancel_event
    assert old_cancel_event is not None
    old_cancel_event.set()
    with manager._lock:
        manager._state = PcState.ERROR

    # New install() MUST be refused with 409 install_cancelling while the old thread is alive.
    with pytest.raises(OrinPcError) as exc_cancelling:
        manager.install("ValidPassword123")
    assert exc_cancelling.value.code == "install_cancelling"
    assert exc_cancelling.value.status_code == 409

    # 2. If a newer cancel_event is installed, the finishing old worker MUST NOT overwrite state/progress.
    newer_event = threading.Event()
    with manager._lock:
        manager._install_cancel_event = newer_event
        manager._state = PcState.INSTALLING
        manager._error = None

    release_worker.set()
    manager.wait_for_install(timeout=5.0)

    with manager._lock:
        assert manager._state is PcState.INSTALLING
        assert manager._error is None


def test_manager_n5_adoption_unrecognized_and_remove_unrecognized(tmp_path: Path) -> None:
    """N5: Adopt provisioned distro in start/uninstall/install; reject unrecognized unless remove_unrecognized=True."""
    assets_dir = _make_assets(tmp_path / "assets")
    expected_sha = expected_wsl_conf_sha256(assets_dir)

    # 1. Start adopts a distro without owner marker when PROVISION_VERSION exists.
    runner_start = _FakeRunner(
        wslconfig_path=tmp_path / ".wslconfig",
        wsl_conf_sha=expected_sha,
        owner_marker=None,
    )
    runner_start.distros["orin-pc-test"] = WslDistroInfo("orin-pc-test", "Stopped", 2)
    runner_start.installed_provision_version = 1
    mgr_start = OrinPcManager(
        distro="orin-pc-test",
        data_dir=tmp_path / "adopt-start",
        runner=runner_start,
        assets_dir=assets_dir,
        owner_id="owner-adopt-start",
        agent_client_factory=lambda _r, _d: _FakeAgentClient(),
    )
    st_running = mgr_start.start()
    assert st_running["state"] == PcState.RUNNING.value
    assert runner_start.owner_marker == "owner-adopt-start"

    # 2. Uninstall adopts a distro without owner marker when PROVISION_VERSION exists.
    runner_uninst = _FakeRunner(
        wslconfig_path=tmp_path / ".wslconfig",
        wsl_conf_sha=expected_sha,
        owner_marker=None,
    )
    runner_uninst.distros["orin-pc-test"] = WslDistroInfo("orin-pc-test", "Stopped", 2)
    runner_uninst.installed_provision_version = 1
    mgr_uninst = OrinPcManager(
        distro="orin-pc-test",
        data_dir=tmp_path / "adopt-uninst",
        runner=runner_uninst,
        assets_dir=assets_dir,
        owner_id="owner-adopt-uninst",
    )
    st_gone = mgr_uninst.uninstall("orin-pc-test")
    assert st_gone["state"] == PcState.NOT_INSTALLED.value
    assert runner_uninst.owner_marker == "owner-adopt-uninst"
    assert "orin-pc-test" not in runner_uninst.distros

    # 3. Install adopts a distro without owner marker when PROVISION_VERSION exists (resuming from ERROR).
    runner_inst = _FakeRunner(
        wslconfig_path=tmp_path / ".wslconfig",
        wsl_conf_sha=expected_sha,
        owner_marker=None,
    )
    runner_inst.distros["orin-pc-test"] = WslDistroInfo("orin-pc-test", "Stopped", 2)
    runner_inst.installed_provision_version = 1
    mgr_inst = OrinPcManager(
        distro="orin-pc-test",
        data_dir=tmp_path / "adopt-inst",
        runner=runner_inst,
        assets_dir=assets_dir,
        owner_id="owner-adopt-inst",
    )
    with mgr_inst._lock:
        mgr_inst._state = PcState.ERROR
    mgr_inst.install("ValidPassword123")
    mgr_inst.wait_for_install(timeout=5.0)
    assert mgr_inst.status()["state"] == PcState.STOPPED.value
    assert runner_inst.owner_marker == "owner-adopt-inst"

    # 4. Unrecognized distro (no owner marker AND no PROVISION_VERSION):
    #    - install() -> 409 distro_unrecognized
    #    - uninstall() -> 409 distro_unrecognized
    #    - uninstall(..., remove_unrecognized=True) -> removes distro
    runner_unrec = _FakeRunner(
        wslconfig_path=tmp_path / ".wslconfig",
        wsl_conf_sha=expected_sha,
        owner_marker=None,
    )
    runner_unrec.distros["orin-pc-test"] = WslDistroInfo("orin-pc-test", "Stopped", 2)
    runner_unrec.installed_provision_version = None
    mgr_unrec = OrinPcManager(
        distro="orin-pc-test",
        data_dir=tmp_path / "unrec",
        runner=runner_unrec,
        assets_dir=assets_dir,
        owner_id="owner-unrec",
    )
    with pytest.raises(OrinPcError) as exc_inst_unrec:
        mgr_unrec.install("ValidPassword123")
    assert exc_inst_unrec.value.code == "distro_unrecognized"
    assert exc_inst_unrec.value.status_code == 409

    with pytest.raises(OrinPcError) as exc_uninst_unrec:
        mgr_unrec.uninstall("orin-pc-test")
    assert exc_uninst_unrec.value.code == "distro_unrecognized"
    assert exc_uninst_unrec.value.status_code == 409
    assert "orin-pc-test" in runner_unrec.distros

    st_removed = mgr_unrec.uninstall("orin-pc-test", remove_unrecognized=True)
    assert st_removed["state"] == PcState.NOT_INSTALLED.value
    assert "orin-pc-test" not in runner_unrec.distros

    # 5. Foreign owner marker -> ALWAYS 409 distro_not_owned, even with remove_unrecognized=True.
    runner_foreign = _FakeRunner(
        wslconfig_path=tmp_path / ".wslconfig",
        wsl_conf_sha=expected_sha,
        owner_marker="some-other-owner",
    )
    runner_foreign.distros["orin-pc-test"] = WslDistroInfo("orin-pc-test", "Stopped", 2)
    runner_foreign.installed_provision_version = 1
    mgr_foreign = OrinPcManager(
        distro="orin-pc-test",
        data_dir=tmp_path / "foreign",
        runner=runner_foreign,
        assets_dir=assets_dir,
        owner_id="my-owner",
        agent_client_factory=lambda _r, _d: _FakeAgentClient(),
    )
    with pytest.raises(OrinPcError) as exc_foreign_start:
        mgr_foreign.start()
    assert exc_foreign_start.value.code == "distro_not_owned"
    assert exc_foreign_start.value.status_code == 409

    with pytest.raises(OrinPcError) as exc_foreign_uninst:
        mgr_foreign.uninstall("orin-pc-test", remove_unrecognized=True)
    assert exc_foreign_uninst.value.code == "distro_not_owned"
    assert exc_foreign_uninst.value.status_code == 409
    assert "orin-pc-test" in runner_foreign.distros
