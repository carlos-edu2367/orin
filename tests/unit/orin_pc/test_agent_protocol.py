"""Unit tests for orin-pc-agent protocol (`serve`, `call`, dispatch, session/screen ops)."""

from __future__ import annotations

import base64
import importlib.machinery
import importlib.util
import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import threading
import time
from typing import Any

import pytest

ASSETS_DIR = Path(__file__).resolve().parents[3] / "src" / "agentos" / "orin_pc" / "assets"
AGENT_PATH = ASSETS_DIR / "orin-pc-agent"


def _load_agent_module():
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        loader = importlib.machinery.SourceFileLoader("orin_pc_agent_mod", str(AGENT_PATH))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        return module
    finally:
        sys.dont_write_bytecode = prev


@pytest.fixture(scope="module")
def agent():
    return _load_agent_module()


def _make_fake_png(width: int = 320, height: int = 240) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", len(ihdr)) + b"IHDR" + ihdr + b"\x00\x00\x00\x00"


def test_agent_imports_cleanly_and_hello(agent, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ver_file = tmp_path / "PROVISION_VERSION"
    ver_file.write_text("3\n", encoding="utf-8")
    monkeypatch.setattr(agent, "PROVISION_VERSION_PATH", str(ver_file))

    resp = agent.dispatch_request({"id": "h1", "op": "hello", "args": {}})
    assert resp == {
        "id": "h1",
        "ok": True,
        "result": {
            "protocol": 1,
            "agent_version": agent.AGENT_VERSION,
            "provision_version": 3,
        },
    }


def test_dispatch_request_errors(agent):
    assert agent.dispatch_request("not-a-dict") == {
        "id": None,
        "ok": False,
        "error": {"code": "invalid_request", "message": "Request must be a JSON object"},
    }

    unknown = agent.dispatch_request({"id": "r2", "op": "nonexistent_op", "args": {}})
    assert unknown["id"] == "r2"
    assert unknown["ok"] is False
    assert unknown["error"]["code"] == "unknown_op"

    bad_args = agent.dispatch_request({"id": "r3", "op": "hello", "args": ["not-an-object"]})
    assert bad_args["id"] == "r3"
    assert bad_args["ok"] is False
    assert bad_args["error"]["code"] == "invalid_args"

    missing_op = agent.dispatch_request({"id": "r4"})
    assert missing_op["id"] == "r4"
    assert missing_op["ok"] is False
    assert missing_op["error"]["code"] == "invalid_request"


def test_run_serve_handles_ids_invalid_json_and_parallelism(agent, monkeypatch: pytest.MonkeyPatch):
    gate = threading.Event()
    order: list[str] = []

    def slow_op(_args: dict[str, Any]) -> dict[str, Any]:
        gate.wait(timeout=2.0)
        order.append("slow")
        return {"which": "slow"}

    def fast_op(_args: dict[str, Any]) -> dict[str, Any]:
        order.append("fast")
        gate.set()
        return {"which": "fast"}

    monkeypatch.setitem(agent.OPS, "_test_slow", slow_op)
    monkeypatch.setitem(agent.OPS, "_test_fast", fast_op)

    lines = "\n".join([
        json.dumps({"id": "slow-1", "op": "_test_slow", "args": {}}),
        json.dumps({"id": "fast-1", "op": "_test_fast", "args": {}}),
        "{invalid json",
        "",
        json.dumps({"id": "bad-1", "op": "nope", "args": {}}),
    ]) + "\n"

    stdout = io.StringIO()
    rc = agent.run_serve(io.StringIO(lines), stdout, max_workers=4)
    assert rc == 0

    responses = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
    by_id = {r["id"]: r for r in responses}

    assert by_id["slow-1"] == {"id": "slow-1", "ok": True, "result": {"which": "slow"}}
    assert by_id["fast-1"] == {"id": "fast-1", "ok": True, "result": {"which": "fast"}}
    assert by_id[None]["ok"] is False
    assert by_id[None]["error"]["code"] == "invalid_request"
    assert by_id["bad-1"]["ok"] is False
    assert by_id["bad-1"]["error"]["code"] == "unknown_op"
    assert order == ["fast", "slow"]


def test_run_call_success_and_operational_error_return_zero(
    agent, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    ver_file = tmp_path / "PROVISION_VERSION"
    ver_file.write_text("1\n", encoding="utf-8")
    monkeypatch.setattr(agent, "PROVISION_VERSION_PATH", str(ver_file))

    out = io.StringIO()
    err = io.StringIO()
    rc = agent.run_call("hello", io.StringIO("{}"), out, err)
    assert rc == 0
    assert err.getvalue() == ""
    payload = json.loads(out.getvalue())
    assert "id" not in payload
    assert payload["ok"] is True
    assert payload["result"]["protocol"] == 1
    assert payload["result"]["provision_version"] == 1

    # Operational error (unknown op) still exits with 0 and ok=False without 'id'
    out2 = io.StringIO()
    err2 = io.StringIO()
    rc2 = agent.run_call("does_not_exist", io.StringIO("{}"), out2, err2)
    assert rc2 == 0
    payload2 = json.loads(out2.getvalue())
    assert "id" not in payload2
    assert payload2["ok"] is False
    assert payload2["error"]["code"] == "unknown_op"

    # Empty stdin defaults to {}
    out3 = io.StringIO()
    err3 = io.StringIO()
    rc3 = agent.run_call("hello", io.StringIO("  \n"), out3, err3)
    assert rc3 == 0
    assert json.loads(out3.getvalue())["ok"] is True


def test_run_call_usage_errors_return_two(agent):
    # Missing op
    out = io.StringIO()
    err = io.StringIO()
    assert agent.run_call("", io.StringIO("{}"), out, err) == 2
    assert out.getvalue() == ""
    assert err.getvalue()

    # Invalid JSON on stdin
    out2 = io.StringIO()
    err2 = io.StringIO()
    assert agent.run_call("hello", io.StringIO("{not-json"), out2, err2) == 2
    assert out2.getvalue() == ""
    assert err2.getvalue()

    # Non-object JSON on stdin
    out3 = io.StringIO()
    err3 = io.StringIO()
    assert agent.run_call("hello", io.StringIO("[1, 2, 3]"), out3, err3) == 2
    assert out3.getvalue() == ""
    assert err3.getvalue()

    # CLI missing <op> argument
    assert agent.main(["call"]) == 2
    assert agent.main([]) == 2


def test_screenshot_and_set_resolution_with_fake_subprocess(agent, monkeypatch: pytest.MonkeyPatch):
    calls: list[list[str]] = []
    png_bytes = _make_fake_png(1280, 720)

    def fake_run(cmd: list[str], *, env: dict[str, str] | None = None, timeout: float = 5.0):
        calls.append(list(cmd))
        if cmd[0] == "maim":
            return subprocess.CompletedProcess(cmd, 0, png_bytes, b"")
        if cmd[0] == "xrandr" and "--current" in cmd:
            out = (
                "Screen 0: minimum 32 x 32, current 1600 x 900, maximum 32768 x 32768\n"
                "VNC-0 connected primary 1600x900+0+0 0mm x 0mm\n"
                "   1600x900      60.00*+\n"
            ).encode()
            return subprocess.CompletedProcess(cmd, 0, out, b"")
        if cmd[0] == "cvt":
            out = (
                '# 1280x720 59.86 Hz (CVT)\n'
                'Modeline "1280x720_60.00"   74.50  1280 1344 1472 1664  720 723 728 748 -hsync +vsync\n'
            ).encode()
            return subprocess.CompletedProcess(cmd, 0, out, b"")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(agent, "_run_cmd", fake_run)
    monkeypatch.setattr(agent, "_pgrep_exact", lambda _name: [])

    shot = agent.op_screenshot({"format": "png"})
    assert shot["media_type"] == "image/png"
    assert shot["width"] == 1280
    assert shot["height"] == 720
    assert base64.b64decode(shot["data_b64"]) == png_bytes

    res = agent.op_set_resolution({"width": 1280, "height": 720})
    assert res == {"geometry": "1280x720"}
    assert any(c[:2] == ["xrandr", "--newmode"] for c in calls)
    assert any(c[:3] == ["xrandr", "--addmode", "VNC-0"] for c in calls)
    assert any(c == ["xrandr", "--output", "VNC-0", "--mode", "1280x720"] for c in calls)


def test_session_start_idempotent_and_status(agent, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(agent, "_home_dir", lambda: str(tmp_path))
    monkeypatch.setattr(agent, "_pgrep_exact", lambda name: [101] if name == "Xvnc" else [202])
    monkeypatch.setattr(agent, "_is_unix_socket", lambda _p: True)
    monkeypatch.setattr(agent, "_query_geometry", lambda _env: (1600, 900))

    res = agent.op_session_start({"width": 1600, "height": 900})
    assert res["started"] is False
    assert res["geometry"] == "1600x900"
    assert res["vnc_socket"].endswith("vnc.sock")

    status = agent.op_session_status({})
    assert status == {
        "running": True,
        "geometry": "1600x900",
        "xvnc_pid": 101,
        "xfce": True,
    }


def test_health_reports_vscode_age(agent, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    state_dir = tmp_path / ".orin-pc" / "state"
    state_dir.mkdir(parents=True)
    vscode_file = state_dir / "vscode.json"
    vscode_file.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(agent, "_pgrep_exact", lambda name: [50] if name in {"Xvnc", "xfce4-session"} else [])
    monkeypatch.setattr(agent, "_is_unix_socket", lambda _p: True)
    monkeypatch.setattr(agent, "_socket_connectable", lambda _p: False)

    res = agent.op_health({}, home_dir=str(tmp_path))
    assert res["xvnc"] is True
    assert res["xfce"] is True
    assert res["cdp"] is False
    assert isinstance(res["vscode_state_age_s"], float)
    assert 0.0 <= res["vscode_state_age_s"] <= max(5.0, time.time())
