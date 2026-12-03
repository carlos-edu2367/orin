from __future__ import annotations

import json
import io
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agentos.installation.paths import OrinPaths
from agentos.installation.profile import RuntimeProfile
from agentos.launcher.cli import build_parser
from agentos.launcher.desktop import _desktop_working_directory, _electron_command
from agentos.launcher.desktop_status import DesktopStatusWriter, SERVICE_ORDER
from agentos.launcher import supervisor as supervisor_module
from agentos.launcher.environment import RuntimeEnvironment
from agentos.launcher.supervisor import StartupFailed, Supervisor
from agentos.launcher.ui import Console


def _paths(tmp_path: Path) -> OrinPaths:
    return OrinPaths(tmp_path / "config", tmp_path / "data", tmp_path / "logs", tmp_path / "cache", tmp_path / "run").ensure()


def test_desktop_status_snapshot_is_complete_and_atomic(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    writer = DesktopStatusWriter(paths, restart_command=(sys.executable, "-m", "agentos.launcher"))

    writer.set_url("http://127.0.0.1:49200")
    writer.service("docker", "ready", "Docker Desktop disponível")
    writer.failed("backend", "A API não respondeu")

    payload = json.loads(writer.path.read_text(encoding="utf-8"))
    assert tuple(payload["services"]) == SERVICE_ORDER
    assert payload["mode"] == "error"
    assert payload["url"] == "http://127.0.0.1:49200"
    assert payload["services"]["database"]["state"] == "ready"
    assert payload["services"]["backend"]["state"] == "error"
    assert not writer.path.with_suffix(".tmp").exists()

    writer.ready("http://127.0.0.1:49200")
    assert json.loads(writer.path.read_text(encoding="utf-8"))["mode"] == "ready"


def test_desktop_flags_are_accepted_without_changing_the_default_command() -> None:
    parser = build_parser()

    normal = parser.parse_args([])
    desktop = parser.parse_args(["--desktop", "--desktop-devtools"])

    assert normal.desktop is False
    assert normal.no_browser is False
    assert desktop.desktop is True
    assert desktop.desktop_devtools is True


def test_development_profile_uses_the_local_electron_package(tmp_path: Path) -> None:
    desktop = tmp_path / "desktop"
    executable = desktop / "node_modules" / ".bin" / ("electron.cmd" if sys.platform == "win32" else "electron")
    executable.parent.mkdir(parents=True)
    executable.write_text("", encoding="utf-8")
    profile = RuntimeProfile("development", tmp_path, "1", tmp_path)

    command = _electron_command(profile)

    assert command == (str(executable), str(desktop))


def test_frozen_profile_finds_electron_host_above_resources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = tmp_path / "win-unpacked" / "resources" / "runtime"
    runtime.mkdir(parents=True)
    host = tmp_path / "win-unpacked" / ("Orin Desktop.exe" if sys.platform == "win32" else "Orin Desktop")
    host.write_text("", encoding="utf-8")
    profile = RuntimeProfile("installed", runtime, "1", None)
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    assert _electron_command(profile) == (str(host),)
    assert _desktop_working_directory(profile) == host.parent


def test_update_flag_is_an_alias_for_the_update_command() -> None:
    parser = build_parser()

    arguments = parser.parse_args(["--update"])

    assert arguments.update is True


def test_uninstall_flag_is_accepted_by_the_public_launcher() -> None:
    parser = build_parser()

    arguments = parser.parse_args(["--uninstall"])

    assert arguments.uninstall is True


class _Cp1252Stream(io.StringIO):
    encoding = "cp1252"

    def write(self, value: str) -> int:
        value.encode(self.encoding)
        return super().write(value)


def test_console_degrades_symbols_for_a_legacy_windows_encoding() -> None:
    stream = _Cp1252Stream()

    Console(stream, colour=False).step("Services")

    assert "? Services" in stream.getvalue()


def test_datastore_failure_is_published_to_the_desktop_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = _paths(tmp_path)
    supervisor = Supervisor(
        paths=paths,
        profile=RuntimeProfile("installed", tmp_path / "install", "1", None),
        console=Console(io.StringIO(), colour=False),
    )
    supervisor.environment = RuntimeEnvironment({"DATABASE_URL": "sqlite:///orin.db"}, (), None)
    supervisor.desktop_status = DesktopStatusWriter(paths, restart_command=(sys.executable, "-m", "agentos.launcher"))
    monkeypatch.setattr(
        supervisor_module,
        "ensure_datastores",
        lambda *_, **__: (_ for _ in ()).throw(RuntimeError("SQLite database is unavailable")),
    )

    with pytest.raises(StartupFailed):
        supervisor._step_services()

    assert supervisor.desktop_status.snapshot.mode == "error"
    assert supervisor.desktop_status.snapshot.services["database"].state == "error"
    assert "SQLite database" in supervisor.desktop_status.snapshot.message


def test_electron_main_and_preload_support_background_wake_live_voice() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    main_cjs = (repo_root / "desktop" / "electron" / "main.cjs").read_text(encoding="utf-8")
    preload_cjs = (repo_root / "desktop" / "electron" / "preload.cjs").read_text(encoding="utf-8")
    voice_owners_cjs = repo_root / "desktop" / "electron" / "voice_owners.cjs"

    assert voice_owners_cjs.exists()
    assert "backgroundThrottling: true" in main_cjs
    assert "require('./voice_owners.cjs')" in main_cjs
    assert "'desktop:set-voice-active'" in main_cjs
    assert "setBackgroundThrottling(shouldThrottleBackground)" in main_cjs
    assert "'desktop:wake-live-voice'" in main_cjs
    assert "wakeWindowToForeground" in main_cjs
    assert "wakeToLiveFriend" in preload_cjs
    assert "setVoiceActive" in preload_cjs
    assert "'desktop:set-voice-active'" in preload_cjs
    assert "onToggleLiveVoice" in preload_cjs
    assert "'desktop:toggle-live-voice'" in preload_cjs

    node = shutil.which("node")
    assert node is not None, "node is required to verify Electron voice owner behavior"

    # Prove pure voice owner refcount behavior: throttling stays OFF while any owner
    # (wake-word, live-voice, chat) holds it, and only turns back ON when the last releases.
    probe = subprocess.run(
        [
            node,
            "-e",
            (
                "const { createVoiceOwnerTracker } = require(process.argv[1]);"
                "const t = createVoiceOwnerTracker();"
                "const steps = ["
                "  t.setActive(true, 'global-wake-word'),"
                "  t.setActive(false, 'chat-voice:c1'),"
                "  t.setActive(true, 'live-voice'),"
                "  t.setActive(false, 'global-wake-word'),"
                "  t.setActive(false, 'live-voice'),"
                "];"
                "console.log(JSON.stringify(steps));"
            ),
            str(voice_owners_cjs),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    steps = json.loads(probe.stdout)
    assert [s["shouldThrottleBackground"] for s in steps] == [False, False, False, False, True]
    assert [s["activeCount"] for s in steps] == [1, 1, 2, 1, 0]

    # Prove the real Electron main.cjs IPC handler wires voiceOwners to webContents.setBackgroundThrottling.
    ipc_test = subprocess.run(
        [node, "--test", "--test-name-pattern=B-12", str(repo_root / "desktop" / "tests" / "main.test.cjs")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ipc_test.returncode == 0, f"desktop B-12 IPC test failed:\n{ipc_test.stdout}\n{ipc_test.stderr}"


def test_electron_main_and_preload_support_deep_link_and_renderer_recovery() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    main_cjs = (repo_root / "desktop" / "electron" / "main.cjs").read_text(encoding="utf-8")
    preload_cjs = (repo_root / "desktop" / "electron" / "preload.cjs").read_text(encoding="utf-8")
    recovery_cjs = repo_root / "desktop" / "electron" / "recovery.cjs"

    assert recovery_cjs.exists()
    assert "require('./recovery.cjs')" in main_cjs
    assert "activeNotificationsByTag" in main_cjs
    assert "'desktop:open-conversation'" in main_cjs
    assert "if (!fromSplash(event) && !fromApp(event)) return ''" in main_cjs
    assert "'render-process-gone'" in main_cjs
    assert "'did-fail-load'" in main_cjs
    assert "'unresponsive'" in main_cjs
    assert "'responsive'" in main_cjs
    assert "onOpenConversation" in preload_cjs
    assert "'desktop:open-conversation'" in preload_cjs


def test_electron_preserves_error_mode_and_supports_offline_diagnostics_export() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    main_cjs = (repo_root / "desktop" / "electron" / "main.cjs").read_text(encoding="utf-8")
    preload_cjs = (repo_root / "desktop" / "electron" / "preload.cjs").read_text(encoding="utf-8")
    splash_html = (repo_root / "desktop" / "electron" / "splash.html").read_text(encoding="utf-8")
    splash_js = (repo_root / "desktop" / "electron" / "splash.js").read_text(encoding="utf-8")

    assert "status.mode === 'error'" in main_cjs
    assert "'desktop:export-diagnostics'" in main_cjs
    assert "'doctor', '--output', destPath" in main_cjs
    assert "exportDiagnostics" in preload_cjs
    assert "'desktop:export-diagnostics'" in preload_cjs
    assert 'id="export-diagnostics"' in splash_html
    assert "window.orinDesktop.exportDiagnostics()" in splash_js





def test_desktop_status_survives_a_locked_snapshot_on_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Electron polls desktop-startup.json; on Windows replacing it while it is
    # open raises WinError 5. A status write must retry and never abort startup.
    paths = _paths(tmp_path)
    writer = DesktopStatusWriter(paths, restart_command=(sys.executable, "-m", "agentos.launcher"))
    original_replace = Path.replace
    failures = {"left": 2}

    def flaky_replace(self: Path, target):
        if failures["left"] > 0:
            failures["left"] -= 1
            raise PermissionError(5, "Acesso negado")
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky_replace)
    writer.service("migrations", "starting", "backup 50%")
    assert json.loads(writer.path.read_text(encoding="utf-8"))["services"]["migrations"]["detail"] == "backup 50%"

    def locked_replace(self: Path, target):
        raise PermissionError(5, "Acesso negado")

    monkeypatch.setattr(Path, "replace", locked_replace)
    writer.service("migrations", "starting", "backup 90%")
    assert writer.snapshot.services["migrations"].detail == "backup 90%"
