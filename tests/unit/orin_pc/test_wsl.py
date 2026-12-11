"""Unit tests for Orin PC WSL runner and output parsers."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agentos.orin_pc.models import OrinPcWslError
from agentos.orin_pc.wsl import (
    WslRunner,
    decode_wsl_output,
    is_wsl_version_supported,
    parse_wsl_list,
    parse_wsl_status,
    parse_wsl_version,
    read_wsl_networking_mode,
    wsl_environment,
)


def test_wsl_environment_sets_utf8_and_strips_wslenv() -> None:
    source = {
        "PATH": "C:\\Windows\\System32",
        "TEMP": "C:\\Temp",
        "WSLENV": "SECRET_TOKEN/u",
        "wslenv": "OTHER/p",
        "API_SECRET": "do-not-leak",
    }
    env = wsl_environment(source)
    assert env["WSL_UTF8"] == "1"
    assert all(key.upper() != "WSLENV" for key in env)
    assert "API_SECRET" not in env


def test_parse_wsl_version_pt_br_and_en_us_and_utf16() -> None:
    pt_br = (
        "Versão do WSL: 2.6.3.0\r\n"
        "Versão do kernel: 6.6.87.2-1\r\n"
        "Versão do WSLg: 1.0.71\r\n"
        "Versão do Windows: 10.0.26300.9974\r\n"
    )
    info = parse_wsl_version(pt_br)
    assert info.wsl_version == "2.6.3.0"
    assert info.version_tuple == (2, 6, 3, 0)
    assert info.kernel_version == "6.6.87.2"
    assert info.wslg_version == "1.0.71"
    assert info.windows_version == "10.0.26300.9974"
    assert is_wsl_version_supported(info.version_tuple) is True

    en_us = "WSL version: 2.4.4.0\nKernel version: 5.15.167.4-1\nWSLg version: 1.0.65\n"
    en_info = parse_wsl_version(en_us)
    assert en_info.wsl_version == "2.4.4.0"
    assert en_info.version_tuple == (2, 4, 4, 0)
    assert is_wsl_version_supported(en_info.version_tuple) is True

    utf16_bytes = "\ufeffWSL version: 2.3.26.0\r\n".encode("utf-16-le")
    old_info = parse_wsl_version(decode_wsl_output(utf16_bytes))
    assert old_info.wsl_version == "2.3.26.0"
    assert old_info.version_tuple == (2, 3, 26, 0)
    assert is_wsl_version_supported(old_info.version_tuple) is False
    assert is_wsl_version_supported(None) is False


def test_parse_wsl_status_pt_br_and_en_us() -> None:
    pt = parse_wsl_status("Distribuição Padrão: Ubuntu\r\nVersão Padrão: 2\r\n")
    assert pt.default_distro == "Ubuntu"
    assert pt.default_version == 2

    en = parse_wsl_status("Default Distribution: Debian\nDefault Version: 2\n")
    assert en.default_distro == "Debian"
    assert en.default_version == 2


def test_parse_wsl_list_handles_states_default_and_empty() -> None:
    output = (
        "  NAME              STATE           VERSION\r\n"
        "* Ubuntu            Stopped         2\r\n"
        "  orin-pc           Running         2\r\n"
        "  docker-desktop    Installing      2\r\n"
        "  legacy-box        Converting      1\r\n"
    )
    distros = parse_wsl_list(output)
    assert [(d.name, d.state, d.version, d.is_default) for d in distros] == [
        ("Ubuntu", "Stopped", 2, True),
        ("orin-pc", "Running", 2, False),
        ("docker-desktop", "Installing", 2, False),
        ("legacy-box", "Converting", 1, False),
    ]
    assert parse_wsl_list("Windows Subsystem for Linux has no installed distributions.\n") == []


def test_read_wsl_networking_mode(tmp_path: Path) -> None:
    missing = tmp_path / ".wslconfig"
    assert read_wsl_networking_mode(missing) == "nat"

    missing.write_text("[experimental]\nnetworkingMode=mirrored\n[wsl2]\nmemory=4GB\n", encoding="utf-8")
    assert read_wsl_networking_mode(missing) == "nat"

    missing.write_text("[wsl2]\n# comment\nnetworkingMode = mirrored ; inline\n", encoding="utf-8")
    assert read_wsl_networking_mode(missing) == "mirrored"


def test_wsl_runner_enforces_shell_false_env_and_error_mapping(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: dict[str, Any] = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(cmd, 0, b"Vers\xc3\xa3o do WSL: 2.6.3.0\n", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    runner = WslRunner(wslconfig_path=tmp_path / ".wslconfig")
    info = runner.get_version()
    assert info.wsl_version == "2.6.3.0"
    assert captured["cmd"] == ["wsl.exe", "--version"]
    assert captured["kwargs"]["shell"] is False
    assert captured["kwargs"]["env"]["WSL_UTF8"] == "1"
    assert all(k.upper() != "WSLENV" for k in captured["kwargs"]["env"])
    if os.name == "nt":
        assert captured["kwargs"]["creationflags"] == subprocess.CREATE_NO_WINDOW

    def raise_not_found(cmd, **kwargs):
        raise FileNotFoundError("wsl.exe")

    monkeypatch.setattr(subprocess, "run", raise_not_found)
    with pytest.raises(OrinPcWslError) as exc_missing:
        runner.run(["--version"])
    assert exc_missing.value.code == "wsl_missing"

    def raise_timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 5.0)

    monkeypatch.setattr(subprocess, "run", raise_timeout)
    with pytest.raises(OrinPcWslError) as exc_timeout:
        runner.run(["--version"], timeout=5.0)
    assert exc_timeout.value.code == "wsl_timeout"


def test_wsl_runner_spawn_defaults_stderr_to_devnull(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: dict[str, Any] = {}

    class _DummyPopen:
        pass

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return _DummyPopen()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    runner = WslRunner(wslconfig_path=tmp_path / ".wslconfig")
    runner.spawn(["-d", "orin-pc", "--exec", "/bin/true"])
    assert captured["kwargs"]["shell"] is False
    assert captured["kwargs"]["stderr"] is subprocess.DEVNULL


def test_detached_keep_alive_leaves_the_parent_pid_tree_through_a_cmd_start() -> None:
    """``taskkill /T`` on Orin's launcher walks the parent-PID tree: the keep-alive must not be a descendant."""
    from agentos.orin_pc.wsl import _detached_start_command

    line = _detached_start_command("wsl.exe", ["-d", "orin-pc", "-u", "orin", "--exec", "/bin/sleep", "infinity"])
    parts = line.split(" ")
    assert parts[0].lower().endswith("\\system32\\cmd.exe")
    assert parts[1:6] == ["/d", "/c", "start", '""', "/b"]
    assert parts[6].lower().endswith("\\system32\\wsl.exe")
    assert parts[7:] == ["-d", "orin-pc", "-u", "orin", "--exec", "/bin/sleep", "infinity"]


@pytest.mark.parametrize("bad", ["orin-pc&calc", "a|b", "x>y", '"q"', "a b", "%PATH%", "^x"])
def test_detached_keep_alive_refuses_cmd_metacharacters(bad: str) -> None:
    from agentos.orin_pc.wsl import _detached_start_command

    with pytest.raises(OrinPcWslError):
        _detached_start_command("wsl.exe", ["-d", bad])
