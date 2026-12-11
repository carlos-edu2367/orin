"""Unit tests for stateless cross-process OrinPcClient (M8 WSL state guard)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentos.orin_pc.client import OrinPcClient
from agentos.orin_pc.models import OrinPcAgentError, PcSettings
from agentos.orin_pc.settings import OrinPcSettingsStore, OrinPcStateStore
from agentos.orin_pc.wsl import WslCommandResult, WslRunner


class _OneShotRunner(WslRunner):
    def __init__(self, handler, *, distro_state: str | None = "Running", distro: str = "orin-pc-test") -> None:
        super().__init__(executable="wsl.exe")
        self._handler = handler
        self.distro_state = distro_state
        self.distro = distro
        self.calls: list[tuple[list[str], bytes | None, float | None]] = []

    def run(self, args, *, input=None, timeout=30.0) -> WslCommandResult:  # noqa: A002
        argv = list(args)
        raw_input = input.encode("utf-8") if isinstance(input, str) else input
        self.calls.append((argv, raw_input, timeout))
        if argv == ["-l", "-v"]:
            if self.distro_state is None:
                return WslCommandResult(0, "  NAME STATE VERSION\n", "")
            return WslCommandResult(0, f"  NAME STATE VERSION\n  {self.distro} {self.distro_state} 2\n", "")
        return self._handler(argv, raw_input)


def test_client_reads_state_and_settings_and_requires_running_wsl_distro(tmp_path: Path) -> None:
    data_dir = tmp_path / "orin-pc"
    runner = _OneShotRunner(lambda _a, _i: WslCommandResult(0, "", ""), distro_state="Running")
    client = OrinPcClient(distro="orin-pc-test", data_dir=data_dir, runner=runner)

    assert client.state() is None
    assert client.is_running() is False
    assert client.settings() == PcSettings()

    OrinPcStateStore(data_dir / "state.json").write(state="running", geometry="1600x900", provision_version=1)
    OrinPcSettingsStore(data_dir / "settings.json").update(resolution="1280x720", context_sharing=False)

    # Both state.json == running AND WSL distro == Running -> True
    assert client.is_running() is True
    assert client.state()["geometry"] == "1600x900"  # type: ignore[index]
    assert client.settings().resolution == "1280x720"
    assert client.settings().context_sharing is False

    # Stale state.json == running when WSL distro is actually Stopped -> False (M8)
    runner.distro_state = "Stopped"
    assert client.is_running() is False

    # Distro absent in WSL -> False
    runner.distro_state = None
    assert client.is_running() is False

    # Running in WSL, but state.json says stopped -> False
    runner.distro_state = "Running"
    OrinPcStateStore(data_dir / "state.json").write(state="stopped", geometry=None, provision_version=1)
    assert client.is_running() is False


def test_client_call_refuses_when_distro_not_running_without_starting_it(tmp_path: Path) -> None:
    runner = _OneShotRunner(lambda _a, _i: WslCommandResult(0, "", ""), distro_state="Stopped")
    client = OrinPcClient(distro="orin-pc-test", data_dir=tmp_path / "orin-pc", runner=runner)

    with pytest.raises(OrinPcAgentError) as exc:
        client.snapshot()
    assert exc.value.code == "not_running"
    assert exc.value.status_code == 409
    # Only ran `wsl -l -v`; NEVER ran `wsl -d orin-pc-test ...` (which would boot the distro).
    assert [argv for argv, _, _ in runner.calls] == [["-l", "-v"]]


def test_client_call_passes_json_stdin_and_parses_result_and_errors(tmp_path: Path) -> None:
    def handler(argv: list[str], raw_input: bytes | None) -> WslCommandResult:
        op = argv[-1]
        args = json.loads((raw_input or b"{}").decode("utf-8"))
        if op == "snapshot":
            return WslCommandResult(
                0,
                json.dumps({"ok": True, "result": {"max": args["max_chars"], "active_window": None}}) + "\n",
                "",
            )
        if op == "read_file":
            # Agent exits 0 even when ok=false
            return WslCommandResult(
                0,
                json.dumps({"ok": False, "error": {"code": "denied", "message": "Acesso negado"}}) + "\n",
                "",
            )
        if op == "bad_op":
            return WslCommandResult(2, "", "usage: orin-pc-agent call <op>")
        if op == "crash":
            return WslCommandResult(1, "", "Traceback: boom")
        return WslCommandResult(0, "not-json", "")

    runner = _OneShotRunner(handler, distro_state="Running")
    client = OrinPcClient(distro="orin-pc-test", data_dir=tmp_path / "orin-pc", runner=runner)

    snap = client.snapshot(max_chars=4500)
    assert snap == {"max": 4500, "active_window": None}
    # First call is `-l -v` (liveness check), second call is the agent invocation.
    assert runner.calls[0][0] == ["-l", "-v"]
    argv, raw_in, timeout = runner.calls[1]
    assert argv == [
        "-d", "orin-pc-test", "-u", "orin", "--exec", "/usr/bin/python3", "/opt/orin-pc/bin/orin-pc-agent", "call", "snapshot",
    ]
    assert json.loads(raw_in.decode("utf-8")) == {"max_chars": 4500}  # type: ignore[union-attr]
    assert timeout == 15.0

    with pytest.raises(OrinPcAgentError) as exc_denied:
        client.read_file("/home/orin/.ssh/id_rsa")
    assert exc_denied.value.code == "denied"
    assert "negado" in exc_denied.value.message.lower()

    with pytest.raises(OrinPcAgentError) as exc_usage:
        client.call("bad_op", {})
    assert exc_usage.value.code == "invalid_usage"

    with pytest.raises(OrinPcAgentError) as exc_crash:
        client.call("crash", {})
    assert exc_crash.value.code == "agent_failed"

    with pytest.raises(OrinPcAgentError) as exc_bad_json:
        client.call("broken_json", {})
    assert exc_bad_json.value.code == "invalid_response"
