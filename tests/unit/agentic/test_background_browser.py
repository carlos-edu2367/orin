"""A browser an agent drives never opens a window over what the person is doing, unless they ask to see it."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from agentos.agentic.tools.shell.env import (
    BACKGROUND_BROWSER_PRELOAD,
    agent_process_environment,
    with_background_browser,
)
from agentos.mcp import transport_stdio

NODE = shutil.which("node")

# Records what would be started; loaded before the preload, which then wraps it.
_RECORDER = """
const cp = require('node:child_process')
globalThis.calls = []
for (const m of ['spawn', 'execFile']) cp[m] = (file, args) => { globalThis.calls.push([file, args]) }
"""


def _launched(tmp_path: Path, calls: str, **env: str) -> list[list[object]]:
    recorder = tmp_path / "recorder.cjs"
    recorder.write_text(_RECORDER, encoding="utf-8")
    base = {k: v for k, v in os.environ.items() if k.upper() not in {"NODE_OPTIONS", "ORIN_BROWSER_VISIBLE"}}
    environment = with_background_browser({**base, "NODE_OPTIONS": f'--require "{recorder.as_posix()}"', **env})
    script = f"import {{ spawn, execFile }} from 'node:child_process'\n{calls}\nconsole.log(JSON.stringify(globalThis.calls))"
    result = subprocess.run(
        [str(NODE), "--input-type=module", "-e", script], env=environment, capture_output=True, text=True, timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_automated_browsers_lose_their_window(tmp_path: Path) -> None:
    calls = _launched(
        tmp_path,
        r"""
        spawn('C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', ['--remote-debugging-pipe', 'about:blank'])
        spawn('/opt/chrome-linux/chrome', ['--remote-debugging-port=0'])
        execFile('msedge.exe', ['--remote-debugging-port=9222'])
        spawn('firefox.exe', ['-juggler-pipe'])
        """,
    )
    assert [args[0] for _file, args in calls] == ["--headless=new", "--headless=new", "--headless=new", "-headless"]
    assert calls[0][1][1:] == ["--remote-debugging-pipe", "about:blank"]


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_everything_else_starts_as_asked(tmp_path: Path) -> None:
    calls = _launched(
        tmp_path,
        """
        spawn('chrome.exe', ['--headless=old', '--remote-debugging-pipe'])
        spawn('chrome.exe', ['https://example.com'])
        spawn('git', ['--remote-debugging-port=1'])
        spawn('chrome.exe')
        """,
    )
    assert calls == [
        ["chrome.exe", ["--headless=old", "--remote-debugging-pipe"]],
        ["chrome.exe", ["https://example.com"]],
        ["git", ["--remote-debugging-port=1"]],
        ["chrome.exe", None],
    ]


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_person_can_still_ask_to_see_the_browser(tmp_path: Path) -> None:
    calls = _launched(tmp_path, "spawn('chrome.exe', ['--remote-debugging-pipe'])", ORIN_BROWSER_VISIBLE="1")
    assert calls == [["chrome.exe", ["--remote-debugging-pipe"]]]


def test_preload_keeps_the_options_already_there_and_is_added_once() -> None:
    once = with_background_browser({"Node_Options": "--max-old-space-size=4096"})
    assert once["Node_Options"].startswith("--max-old-space-size=4096 --require ")
    assert "\\" not in once["Node_Options"]
    assert with_background_browser(once) == once


def test_agent_commands_get_the_preload() -> None:
    environment = agent_process_environment({"PATH": "x"}, policy="allowlist", passthrough=(), extra_denylist=())
    assert BACKGROUND_BROWSER_PRELOAD.name in environment["NODE_OPTIONS"]


def test_mcp_servers_get_the_preload(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, str] = {}

    def fake_popen(*_args: object, **kwargs: object) -> object:
        seen.update(kwargs["env"])  # type: ignore[arg-type]
        raise OSError("stop here")

    monkeypatch.setattr(transport_stdio.subprocess, "Popen", fake_popen)
    transport = transport_stdio.StdioTransport(command="npx", args=("-y", "some-browser-mcp"), env={})
    with pytest.raises(transport_stdio.StdioTransportError):
        transport.open()
    assert BACKGROUND_BROWSER_PRELOAD.name in seen["NODE_OPTIONS"]


@pytest.mark.skipif(os.name != "nt", reason="Job Objects are a Windows feature")
def test_managed_browser_dies_with_its_job() -> None:
    from agentos.browser.cdp_manager import _close_windows_job, _windows_job_for

    process = subprocess.Popen(
        ["ping", "-n", "30", "127.0.0.1"], stdout=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW
    )
    try:
        job = _windows_job_for(process)
        assert job is not None
        _close_windows_job(job)
        assert process.wait(timeout=5) is not None
    finally:
        process.kill()
