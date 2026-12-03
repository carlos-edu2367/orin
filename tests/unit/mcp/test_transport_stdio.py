import os
import sys
import time

import pytest

from agentos.mcp.transport_stdio import (
    PLATFORM_ENVIRONMENT_PASSTHROUGH,
    StdioTransport,
    StdioTransportError,
    StdioTransportRefused,
)

ECHO_SERVER = """
import json, sys
for line in sys.stdin:
    frame = json.loads(line)
    if "id" not in frame:
        continue
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": frame["id"], "result": {"echo": frame["method"]}}) + "\\n")
    sys.stdout.flush()
"""

SLEEPY_SERVER = """
import json, sys, time
for line in sys.stdin:
    frame = json.loads(line)
    if "id" not in frame:
        continue
    time.sleep(10)
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": frame["id"], "result": {}}) + "\\n")
    sys.stdout.flush()
"""


def test_a_command_outside_the_allowlist_is_refused():
    with pytest.raises(StdioTransportRefused):
        StdioTransport(command="curl", args=("https://example.com",), env={})


def test_a_command_carrying_shell_metacharacters_is_refused():
    with pytest.raises(StdioTransportRefused):
        StdioTransport(command="npx", args=("thing; rm -rf /",), env={})


def test_an_argument_carrying_a_percent_or_caret_is_refused():
    # On Windows, npx/uvx resolve to .cmd/.bat shims that the OS loader
    # re-invokes through cmd.exe even with shell=False, so a literal %VAR%
    # placeholder or a ^ escape in an argument is not inert.
    with pytest.raises(StdioTransportRefused):
        StdioTransport(command="npx", args=("%SOME_VAR%",), env={})
    with pytest.raises(StdioTransportRefused):
        StdioTransport(command="npx", args=("a^&b",), env={})


def test_a_version_pin_argument_on_a_native_launcher_is_not_refused():
    # `uv` ships as a native Windows PE binary (like python/node/deno/bun) -
    # the OS never re-invokes it through cmd.exe, so a literal '<' in a
    # pinned dependency spec such as '--with mcp<2' (see
    # test_mcp_launch_pins_the_mcp_dependency in the plugins suite, which
    # requires exactly this pin syntax) cannot be reinterpreted as
    # redirection. Only npm's own cmd-shim launchers (npx) carry that risk on
    # Windows. Reproduces a live bug: installing obsidian-second-brain's
    # vault MCP server (command uv, args ...--with mcp<2...) was refused with
    # "the command line carries shell metacharacters" even after the
    # ${CLAUDE_PLUGIN_ROOT} substitution fix, because '<' was forbidden for
    # every launcher regardless of shim risk.
    StdioTransport(command="uv", args=("run", "--with", "mcp<2", "python", "server.py"), env={})


def test_a_percent_or_caret_argument_on_a_native_launcher_is_not_refused():
    StdioTransport(command="uv", args=("%SOME_VAR%",), env={})
    StdioTransport(command="node", args=("a^b",), env={})


def test_a_credential_value_carrying_a_shell_metacharacter_is_refused():
    # The proven attack: a secret value containing '&' combined with a '%VAR%'
    # placeholder argument lets cmd.exe expand-then-reparse into a second
    # command once an npx/uvx shim runs. Blocking it here means the malicious
    # value never reaches a process environment in the first place.
    with pytest.raises(StdioTransportRefused):
        StdioTransport(command="npx", args=("run",), env={"TOKEN": "abc&echo INJECTED>marker.txt&xyz"})


def test_open_forwards_the_temp_and_profile_variables_real_launchers_need(tmp_path):
    # Reproduces a live bug: obsidian-second-brain's vault MCP server
    # (`uv run --with mcp<2 python server.py`) launched fine after the
    # shell-metacharacter and ${CLAUDE_PLUGIN_ROOT} fixes, but exited
    # instantly with no output every time - StdioTransport.send() raised
    # "the MCP server closed before answering". Root cause: open() built the
    # child environment from only PATH/SystemRoot, and uv needs a writable
    # temp directory; without TEMP/TMP it falls back to a location under
    # C:\Windows a normal user cannot write to ("Acesso negado ... at path
    # C:\WINDOWS\.tmpXXXX"), so uv exited before ever reaching the server
    # script. Real launchers on Windows also expect USERPROFILE/APPDATA/
    # LOCALAPPDATA to be set (uv/npm/node cache and config locations).
    script = tmp_path / "env_probe.py"
    script.write_text(
        "import json, os, sys\n"
        "for line in sys.stdin:\n"
        "    frame = json.loads(line)\n"
        "    if 'id' not in frame:\n"
        "        continue\n"
        f"    names = {tuple(PLATFORM_ENVIRONMENT_PASSTHROUGH)!r}\n"
        "    present = {name: bool(os.environ.get(name)) for name in names}\n"
        "    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': frame['id'], 'result': present}) + '\\n')\n"
        "    sys.stdout.flush()\n",
        encoding="utf-8",
    )
    transport = StdioTransport(command=sys.executable, args=(str(script),), env={}, allow_any_command=True)
    transport.open()
    try:
        reply = transport.send({"jsonrpc": "2.0", "id": 1, "method": "probe"})
    finally:
        transport.close()
    assert reply is not None
    present = reply["result"]
    # open() forwards a passthrough variable only when the parent actually has
    # one, so the contract under test is "everything set here reaches the
    # child" -- not "all of them are set". TMPDIR is optional under POSIX
    # (unset on a stock GitHub ubuntu runner, where a blanket assertion fails
    # even though forwarding works correctly).
    expected = [name for name in PLATFORM_ENVIRONMENT_PASSTHROUGH if os.environ.get(name)]
    assert expected, "no platform variable was set in the parent, so this proves nothing"
    missing = [name for name in expected if not present.get(name)]
    assert not missing, f"set in this process but never reached the child: {missing} (child saw {present})"


@pytest.mark.skipif(os.name != "nt", reason="Windows program locations")
def test_windows_program_locations_reach_a_stdio_server_without_any_secret(tmp_path, monkeypatch):
    """Playwright's MCP finds an installed Chrome through %ProgramFiles%; without it the 'chrome' channel
    was only looked up under %LOCALAPPDATA% and failed although Chrome was in C:\\Program Files."""
    wanted = {
        "ProgramFiles": r"C:\Program Files",
        "ProgramFiles(x86)": r"C:\Program Files (x86)",
        "ProgramW6432": r"C:\Program Files",
        "HOMEDRIVE": "C:",
        "HOMEPATH": r"\Users\probe",
        "PATHEXT": ".COM;.EXE;.BAT;.CMD",
        "COMSPEC": r"C:\Windows\system32\cmd.exe",
    }
    secrets = {"GITHUB_TOKEN": "ghp_probe", "OPENAI_API_KEY": "sk-probe", "AWS_SECRET_ACCESS_KEY": "aws-probe"}
    for name, value in {**wanted, **secrets}.items():
        monkeypatch.setenv(name, value)
    script = tmp_path / "env_probe.py"
    script.write_text(
        "import json, os, sys\n"
        "for line in sys.stdin:\n"
        "    frame = json.loads(line)\n"
        "    if 'id' not in frame:\n"
        "        continue\n"
        "    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': frame['id'], 'result': dict(os.environ)}) + '\\n')\n"
        "    sys.stdout.flush()\n",
        encoding="utf-8",
    )
    transport = StdioTransport(command=sys.executable, args=(str(script),), env={}, allow_any_command=True)
    transport.open()
    try:
        reply = transport.send({"jsonrpc": "2.0", "id": 1, "method": "probe"})
    finally:
        transport.close()
    child = {name.upper(): value for name, value in reply["result"].items()}
    for name, value in wanted.items():
        assert child.get(name.upper()) == value, f"{name} never reached the server"
    assert not {name.upper() for name in secrets} & set(child)


def test_the_transport_round_trips_a_frame(tmp_path):
    script = tmp_path / "echo_server.py"
    script.write_text(ECHO_SERVER, encoding="utf-8")
    transport = StdioTransport(command=sys.executable, args=(str(script),), env={}, allow_any_command=True)
    transport.open()
    try:
        assert transport.send({"jsonrpc": "2.0", "id": 1, "method": "ping"}) == {
            "jsonrpc": "2.0", "id": 1, "result": {"echo": "ping"},
        }
    finally:
        transport.close()


def test_close_is_idempotent(tmp_path):
    script = tmp_path / "echo_server.py"
    script.write_text(ECHO_SERVER, encoding="utf-8")
    transport = StdioTransport(command=sys.executable, args=(str(script),), env={}, allow_any_command=True)
    transport.open()
    transport.close()
    transport.close()


def test_send_times_out_and_kills_a_server_that_never_answers(tmp_path):
    script = tmp_path / "sleepy_server.py"
    script.write_text(SLEEPY_SERVER, encoding="utf-8")
    transport = StdioTransport(
        command=sys.executable, args=(str(script),), env={}, allow_any_command=True, timeout=0.5,
    )
    transport.open()
    started = time.monotonic()
    try:
        with pytest.raises(StdioTransportError):
            transport.send({"jsonrpc": "2.0", "id": 1, "method": "ping"})
    finally:
        transport.close()
    elapsed = time.monotonic() - started
    assert elapsed < 5, "send() should raise around the configured timeout, not wait for the 10s reply"

POLITE_SERVER = """
import sys
print("ready", flush=True)
for line in sys.stdin:
    pass
"""

STUBBORN_SERVER = """
import time
print("ready", flush=True)
while True:
    time.sleep(1)
"""


def _closing(tmp_path, monkeypatch, source):
    import agentos.mcp.transport_stdio as module

    killed: list[int] = []
    original = module._terminate_process_tree
    monkeypatch.setattr(module, "_terminate_process_tree", lambda process: killed.append(process.pid) or original(process))
    script = tmp_path / "server.py"
    script.write_text(source, encoding="utf-8")
    transport = StdioTransport(command=sys.executable, args=(str(script),), env={}, allow_any_command=True)
    transport.open()
    assert transport._replies.get(timeout=20).strip() == b"ready"  # the server is running before it is closed
    process = transport._process
    started = time.monotonic()
    transport.close()
    return killed, process, time.monotonic() - started


def test_a_server_that_exits_when_its_input_closes_is_not_killed(tmp_path, monkeypatch):
    killed, process, _ = _closing(tmp_path, monkeypatch, POLITE_SERVER)
    assert killed == [] and process.poll() is not None


def test_a_server_that_ignores_its_closed_input_is_killed_after_a_short_wait(tmp_path, monkeypatch):
    killed, process, elapsed = _closing(tmp_path, monkeypatch, STUBBORN_SERVER)
    assert killed == [process.pid] and 0.25 <= elapsed < 5


def test_stdio_transport_merges_env_case_insensitively_on_windows(monkeypatch):
    import agentos.mcp.transport_stdio as module

    captured_env: dict[str, str] = {}

    class _FakePipe:
        def readline(self, size: int = -1) -> bytes:
            return b""

        def close(self) -> None:
            pass

    class _FakeProc:
        pid = 999999
        stdin = _FakePipe()
        stdout = _FakePipe()

        def poll(self) -> int:
            return 0

    def _fake_popen(*args, **kwargs):
        captured_env.update(kwargs["env"])
        return _FakeProc()

    monkeypatch.setattr(module, "platform_environment", lambda: {"PATH": r"C:\Base", "SYSTEMROOT": r"C:\Windows"})
    monkeypatch.setattr(module.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(module.os, "name", "nt")
    monkeypatch.setattr(module.StdioTransport, "_contain", lambda self, proc: None)

    transport = StdioTransport(
        command="python",
        args=(),
        env={"Path": r"C:\Custom", "API_TOKEN": "tok-1"},
        allow_any_command=True,
    )
    transport.open()
    try:
        path_keys = [k for k in captured_env if k.upper() == "PATH"]
        assert path_keys == ["PATH"]
        assert captured_env["PATH"] == r"C:\Custom"
        assert captured_env["API_TOKEN"] == "tok-1"
    finally:
        if transport._reader_thread is not None:
            transport._reader_thread.join(timeout=2)
        transport._process = None
