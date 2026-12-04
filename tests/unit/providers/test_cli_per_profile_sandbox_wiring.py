"""TDD tests for WS1.5: per-profile sandbox wiring across executors, CLIs, MCP stdio, hooks, and bootstrap fail-closed."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import timedelta
import io
import json
from pathlib import Path
import subprocess
from typing import Any

import pytest

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.lifecycle import HookEvent
from agentos.agentic.workspace import ConversationWorkspace
from agentos.bootstrap.production import compose_production_services
from agentos.configuration.mode import RuntimeMode
from agentos.hooks.config import HookSpec
from agentos.hooks.runners import CommandHookRunner
from agentos.installation import OrinPaths, reset_cached_paths
from agentos.mcp.transport_stdio import StdioTransport
from agentos.persistence.postgres.migrate import upgrade
from agentos.persistence.sqlite import create_local_engine
from agentos.providers.antigravity_cli.adapter import AntigravityCliAdapter
from agentos.providers.claude_cli.adapter import ClaudeCliAdapter
from agentos.providers.claude_cli.native_loop import NativeTurnRequest, start_native_turn_for_provider
from agentos.providers.cli_tools_mcp import McpToolSpec, ToolCallRequest, ToolCallResult
from agentos.providers.codex_cli.adapter import CodexCliAdapter
from agentos.sandbox import (
    NetworkBackend,
    SANDBOX_CLI_CWD,
    SANDBOX_HOME,
    SandboxMode,
    SandboxProfileLayout,
    SandboxSelfTestResult,
    SandboxSpawnSpec,
    SandboxVerificationError,
    build_sandbox_env,
    host_to_sandbox_path,
    provision_profile_layout,
)
from agentos.terminal.local import LocalTerminalAdapter
from agentos.terminal.models import (
    CreateTerminalSession,
    ExecuteTerminalCommand,
    NetworkPolicyRef,
    TerminalCommand,
    TerminalLimits,
    TerminalOperationContext,
    WorkspacePath,
)


class _FakeProcess:
    """Minimal subprocess.Popen substitute that records spawn details without running host commands."""

    def __init__(
        self,
        *,
        stdout_data: bytes | str = b"ok\n",
        stderr_data: bytes | str = b"",
        returncode: int = 0,
        text: bool = False,
        pid: int = 42424,
    ) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self._final_rc = returncode
        self._text = text
        if text:
            s_out = stdout_data.decode("utf-8", errors="replace") if isinstance(stdout_data, bytes) else str(stdout_data)
            s_err = stderr_data.decode("utf-8", errors="replace") if isinstance(stderr_data, bytes) else str(stderr_data)
            self.stdin = io.StringIO()
            self.stdout = io.StringIO(s_out)
            self.stderr = io.StringIO(s_err)
        else:
            b_out = stdout_data if isinstance(stdout_data, bytes) else str(stdout_data).encode("utf-8")
            b_err = stderr_data if isinstance(stderr_data, bytes) else str(stderr_data).encode("utf-8")
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b_out)
            self.stderr = io.BytesIO(b_err)
        self._done = False

    def poll(self) -> int | None:
        if self.returncode is None:
            self.returncode = self._final_rc
            self._done = True
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        self.returncode = self._final_rc
        self._done = True
        return self._final_rc

    def communicate(self, input: Any = None, timeout: float | None = None) -> tuple[Any, Any]:
        self.returncode = self._final_rc
        self._done = True
        return self.stdout.read(), self.stderr.read()

    def terminate(self) -> None:
        self.returncode = -15
        self._done = True

    def kill(self) -> None:
        self.returncode = -9
        self._done = True


class FakeSandboxRunner:
    """Captures every SandboxSpawnSpec launched for a specific profile."""

    def __init__(
        self,
        user_id: str,
        paths: OrinPaths,
        *,
        stdout_factory: Any = None,
        returncode: int = 0,
    ) -> None:
        self.user_id = user_id
        self.layout: SandboxProfileLayout = provision_profile_layout(user_id, paths=paths)
        self.calls: list[dict[str, Any]] = []
        self._stdout_factory = stdout_factory
        self._returncode = returncode

    def host_to_sandbox_path(self, host_path: Path | str) -> str:
        return host_to_sandbox_path(self.layout, host_path)

    def spawn(
        self,
        argv_or_spec: SandboxSpawnSpec | Sequence[str],
        *,
        cwd_host: Path | None = None,
        env: Mapping[str, str] | None = None,
        limits: Any = None,
        mount_mcp_socket_host: Path | None = None,
        readonly_binds: tuple[tuple[Path, str], ...] = (),
        writable_binds: tuple[tuple[Path, str], ...] = (),
        allow_network: bool = True,
        extra_blocked_ports: tuple[int, ...] = (),
        **popen_kwargs: Any,
    ) -> _FakeProcess:
        if isinstance(argv_or_spec, SandboxSpawnSpec):
            spec = argv_or_spec
        else:
            spec = SandboxSpawnSpec(
                user_id=self.user_id,
                argv=tuple(argv_or_spec),
                cwd_host=cwd_host,
                env=dict(env or {}),
                mount_mcp_socket_host=mount_mcp_socket_host,
                readonly_binds=readonly_binds,
                writable_binds=writable_binds,
                allow_network=allow_network,
                extra_blocked_ports=extra_blocked_ports,
            )
        sanitized_env = build_sandbox_env(spec.env)
        cwd_sandbox = (
            host_to_sandbox_path(self.layout, spec.cwd_host)
            if spec.cwd_host is not None
            else "/workspaces"
        )
        record = {
            "spec": spec,
            "sanitized_env": sanitized_env,
            "cwd_sandbox": cwd_sandbox,
            "popen_kwargs": dict(popen_kwargs),
        }
        self.calls.append(record)
        text_mode = bool(popen_kwargs.get("text", False))
        out = self._stdout_factory(spec, popen_kwargs) if callable(self._stdout_factory) else (
            "sandbox-ok\n" if text_mode else b"sandbox-ok\n"
        )
        return _FakeProcess(stdout_data=out, returncode=self._returncode, text=text_mode)


class _DummyExecutor:
    def list_tools(self) -> Sequence[McpToolSpec]:
        return (
            McpToolSpec(
                name="Read",
                description="Read file",
                input_schema={"type": "object", "properties": {}},
            ),
        )

    def call_tool(self, request: ToolCallRequest) -> ToolCallResult:
        return ToolCallResult(content="ok", is_error=False)


class _FakeCliProvider:
    def __init__(self, adapter: Any, *, model: str, binary: str, env: Mapping[str, str] | None = None) -> None:
        self.adapter = adapter
        self.model = model
        self._binary = binary
        self._env = dict(env or {})
        self._popen_factory = None
        self._clock = __import__("time").monotonic
        self._slots = __import__("agentos.providers.cli_queue", fromlist=["CliSlotQueue"]).CliSlotQueue(limit=4)

    def _resolve_binary(self) -> str:
        return self._binary

    def _effective_slots(self) -> Any:
        return self._slots


def _make_paths(tmp_path: Path) -> OrinPaths:
    return OrinPaths(
        config=tmp_path / "config",
        data=tmp_path / "data",
        logs=tmp_path / "logs",
        cache=tmp_path / "cache",
        run=tmp_path / "data" / "run",
    ).ensure()


def test_bash_tools_delegates_to_profile_sandbox_runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = _make_paths(tmp_path)
    runner = FakeSandboxRunner("alice", paths)
    ws_root = runner.layout.workspaces / "proj"
    ws_root.mkdir(parents=True, exist_ok=True)
    ws = ConversationWorkspace(ws_root)

    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", "SUPER_SECRET_HOST_KEY")
    monkeypatch.setenv("HOST_LEAK_TOKEN", "MUST_NOT_LEAK")

    def _forbid_host_popen(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("BashTools must not call host subprocess.Popen when sandbox_runner is active")

    monkeypatch.setattr(subprocess, "Popen", _forbid_host_popen)

    toolset = AgentToolset(ws, user_id="alice", sandbox_runner=runner)
    result = toolset.run_command("echo hello")
    assert result["ok"] is True
    assert len(runner.calls) == 1
    call = runner.calls[0]
    spec: SandboxSpawnSpec = call["spec"]
    assert spec.user_id == "alice"
    assert spec.argv == ("/bin/sh", "-lc", "echo hello")
    assert spec.cwd_host == ws_root
    assert call["sanitized_env"]["HOME"] == SANDBOX_HOME
    assert "AGENTOS_PROVIDER_ENCRYPTION_KEY" not in call["sanitized_env"]
    assert "HOST_LEAK_TOKEN" not in call["sanitized_env"]


def test_verify_tools_delegates_to_profile_sandbox_runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = _make_paths(tmp_path)
    runner = FakeSandboxRunner("alice", paths)
    ws_root = runner.layout.workspaces / "pyproj"
    ws_root.mkdir(parents=True, exist_ok=True)
    (ws_root / "pyproject.toml").write_text("[project]\nname='demo'\nversion='0.1.0'\n[tool.pytest.ini_options]\ntestpaths=['tests']\n", encoding="utf-8")
    (ws_root / "tests").mkdir(exist_ok=True)
    (ws_root / "tests" / "test_demo.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    ws = ConversationWorkspace(ws_root)

    def _forbid_host_popen(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("VerifyTools must not spawn host subprocess.Popen when sandbox_runner is active")

    monkeypatch.setattr(subprocess, "Popen", _forbid_host_popen)

    toolset = AgentToolset(ws, user_id="alice", sandbox_runner=runner)
    res = toolset.verify_project(steps=["test"])
    assert res["payload"]["recipe"] == "python"
    assert len(runner.calls) >= 1
    spec: SandboxSpawnSpec = runner.calls[0]["spec"]
    assert spec.user_id == "alice"
    assert spec.argv[:2] == ("/bin/sh", "-lc")
    assert spec.cwd_host == ws_root


def test_stdio_transport_delegates_to_profile_sandbox_runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = _make_paths(tmp_path)
    runner = FakeSandboxRunner(
        "alice",
        paths,
        stdout_factory=lambda spec, kwargs: b'{"jsonrpc":"2.0","id":1,"result":{"ok":true}}\n',
    )
    ws_root = runner.layout.workspaces / "mcp-app"
    ws_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", "SECRET_MASTER_KEY")

    def _forbid_host_popen(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("StdioTransport must not call host subprocess.Popen when sandbox_runner is active")

    monkeypatch.setattr(subprocess, "Popen", _forbid_host_popen)

    transport = StdioTransport(
        command="python3",
        args=("-m", "my_mcp_server"),
        env={"MCP_ALLOWED_TOKEN": "tok-123"},
        cwd=str(ws_root),
        sandbox_runner=runner,
    )
    transport.open()
    try:
        assert len(runner.calls) == 1
        call = runner.calls[0]
        spec: SandboxSpawnSpec = call["spec"]
        assert spec.user_id == "alice"
        assert spec.argv == ("python3", "-m", "my_mcp_server")
        assert spec.cwd_host == ws_root
        assert call["popen_kwargs"]["stdin"] is subprocess.PIPE
        assert call["popen_kwargs"]["stdout"] is subprocess.PIPE
        assert call["sanitized_env"]["HOME"] == SANDBOX_HOME
        assert "AGENTOS_PROVIDER_ENCRYPTION_KEY" not in call["sanitized_env"]
    finally:
        transport.close()


def test_command_hook_runner_delegates_to_profile_sandbox_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _make_paths(tmp_path)
    runner = FakeSandboxRunner("alice", paths)
    ws_root = runner.layout.workspaces / "hook-proj"
    ws_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("OPENAI_API_KEY", "sk-host-leak")

    def _forbid_host_popen(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("CommandHookRunner must not call host subprocess.Popen when sandbox_runner is active")

    monkeypatch.setattr(subprocess, "Popen", _forbid_host_popen)

    hook_runner = CommandHookRunner(ws_root, sandbox_runner=runner)
    spec_hook = HookSpec(
        event=HookEvent.PRE_TOOL_USE,
        matcher="*",
        type="command",
        source="project",
        timeout=5.0,
        command="echo hook-ran",
    )
    outcome = hook_runner.run(spec_hook, {"tool_name": "Read"})
    assert outcome.exit_code == 0
    assert "sandbox-ok" in outcome.stdout
    assert len(runner.calls) == 1
    call = runner.calls[0]
    assert call["spec"].user_id == "alice"
    assert call["spec"].argv == ("/bin/sh", "-lc", "echo hook-ran")
    assert call["sanitized_env"]["HOME"] == SANDBOX_HOME
    assert "OPENAI_API_KEY" not in call["sanitized_env"]


def test_local_terminal_adapter_delegates_to_sandbox_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _make_paths(tmp_path)
    runner = FakeSandboxRunner("alice", paths)
    ws_root = runner.layout.workspaces / "term-proj"
    ws_root.mkdir(parents=True, exist_ok=True)

    class _Resolver:
        def resolve(self, context: Any, path: WorkspacePath) -> str | None:
            return str(ws_root)

        def revalidate(self, context: Any, path: WorkspacePath) -> bool:
            return True

    def _forbid_host_popen(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("LocalTerminalAdapter must not call host subprocess.Popen when sandbox_runner is active")

    monkeypatch.setattr(subprocess, "Popen", _forbid_host_popen)

    adapter = LocalTerminalAdapter(_Resolver(), sandbox_runner=runner)
    ctx = TerminalOperationContext("alice", "ws-1", "agent-1", "exec-1", "corr-1", "terminal.exec", "user")
    limits = TerminalLimits(
        session_ttl=timedelta(minutes=5),
        command_timeout=timedelta(seconds=30),
        maximum_processes=8,
        maximum_memory_bytes=64 * 1024 * 1024,
        maximum_cpu_time=timedelta(seconds=30),
        maximum_output_bytes=64 * 1024,
        maximum_input_bytes=16 * 1024,
        maximum_buffer_bytes=64 * 1024,
        network_policy_ref=NetworkPolicyRef("none"),
    )
    created = adapter.create_session(
        CreateTerminalSession("req-1", ctx, "lease-1", WorkspacePath.root(), "default", (), limits, "idem-1")
    )
    session_id = created.snapshot.id
    cmd = TerminalCommand(
        "cmd-1",
        session_id,
        ctx,
        "echo hi",
        WorkspacePath.root(),
        (),
        timedelta(seconds=10),
        64 * 1024,
        "idem-cmd-1",
    )
    adapter.execute(ExecuteTerminalCommand(cmd))
    assert len(runner.calls) == 1
    assert runner.calls[0]["spec"].user_id == "alice"
    assert runner.calls[0]["spec"].argv == ("echo", "hi")
    assert runner.calls[0]["spec"].cwd_host == ws_root


@pytest.mark.parametrize(
    ("adapter_cls", "model_id", "binary_name"),
    [
        (ClaudeCliAdapter, "claude-sonnet-4-6", "/usr/bin/claude"),
        (CodexCliAdapter, "gpt-6.1-sol", "/usr/bin/codex"),
        (AntigravityCliAdapter, "gemini-4-argon-medium", "/usr/bin/agy"),
    ],
)
def test_all_three_clis_receive_isolated_home_cwd_and_mcp_bridge_in_server_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    adapter_cls: type[Any],
    model_id: str,
    binary_name: str,
) -> None:
    paths = _make_paths(tmp_path)
    runner = FakeSandboxRunner(
        "alice",
        paths,
        stdout_factory=lambda spec, kwargs: "",
    )
    ws_root = runner.layout.workspaces / "repo"
    ws_root.mkdir(parents=True, exist_ok=True)

    # Plant host secrets in os.environ to prove zero leakage into sandboxed CLIs.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-host-leak")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-host-leak")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-host-leak")
    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", "host-master-key-leak")
    monkeypatch.setenv("HOME", "/real/host/home/should-never-leak")

    # Prevent real version checks and host subprocess spawning.
    adapter = adapter_cls()
    monkeypatch.setattr(adapter, "resolve_binary", lambda env=None: (binary_name, (9, 9, 9)))
    monkeypatch.setattr(adapter, "version_supported", lambda ver: True)

    def _forbid_host_popen(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Sandboxed native CLI turn must never call host subprocess.Popen")

    monkeypatch.setattr(subprocess, "Popen", _forbid_host_popen)

    provider = _FakeCliProvider(adapter, model=model_id, binary=binary_name)
    request = NativeTurnRequest(
        model=model_id,
        system_prompt="You are a helpful assistant.",
        user_content=[{"type": "text", "text": "hello"}],
        executor=_DummyExecutor(),
        cancel_check=lambda: False,
        deadline_monotonic=__import__("time").monotonic() + 30.0,
        max_turns=1,
        cwd=tmp_path / "global-shared-cwd-should-not-be-used",
        workspace_root=ws_root,
        conversation_id="conv-sbx-1",
        user_id="alice",
        sandbox_runner=runner,
    )

    handle = start_native_turn_for_provider(provider, request)
    try:
        assert len(runner.calls) == 1
        call = runner.calls[0]
        spec: SandboxSpawnSpec = call["spec"]

        # 1. Profile isolation: user_id & cwd strictly under users/<user_id>/cli-cwd/run-...
        assert spec.user_id == "alice"
        assert spec.cwd_host is not None
        assert spec.cwd_host.resolve().is_relative_to(runner.layout.cli_cwd.resolve())
        assert call["cwd_sandbox"].startswith(SANDBOX_CLI_CWD)

        # 2. HOME=/home/orin and ZERO host env / secret leakage.
        assert spec.env.get("HOME") == SANDBOX_HOME
        assert call["sanitized_env"]["HOME"] == SANDBOX_HOME
        for forbidden in (
            "ANTHROPIC_API_KEY",
            "OPENAI_API_KEY",
            "GEMINI_API_KEY",
            "AGENTOS_PROVIDER_ENCRYPTION_KEY",
        ):
            assert forbidden not in spec.env
            assert forbidden not in call["sanitized_env"]
        assert "/real/host/home/should-never-leak" not in json.dumps(spec.env)

        # 3. SandboxMcpBridge is active and wired to the turn's TurnToolServer.
        bridge = getattr(handle, "_mcp_bridge", None)
        assert bridge is not None
        assert bridge.uses_uds or bridge.listen_port > 0
        if bridge.uses_uds:
            assert spec.mount_mcp_socket_host == bridge.socket_path
        # The launched command uses the 100% stdlib in-sandbox forwarder wrapper around the CLI binary.
        from agentos.providers.claude_cli.native_loop import _SANDBOX_MCP_WRAPPER_SCRIPT

        assert "agentos" not in _SANDBOX_MCP_WRAPPER_SCRIPT
        assert _SANDBOX_MCP_WRAPPER_SCRIPT in spec.argv
        assert "--port" in spec.argv
        assert binary_name in spec.argv
    finally:
        handle.close()

    # After close(), SandboxMcpBridge must be stopped and its socket cleaned up.
    bridge = getattr(handle, "_mcp_bridge", None)
    assert bridge is not None
    assert bridge.listen_port == 0
    if bridge.socket_path is not None:
        assert not bridge.socket_path.exists()


def test_bootstrap_server_mode_require_sandbox_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "orin-home"
    monkeypatch.setenv("ORIN_HOME", str(home))
    monkeypatch.setenv("ORIN_MODE", "server")
    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", "wYIYy1yzr2r_LRw2P0FE8zpO6zRQmYtP6cn0FdOtBOA=")
    reset_cached_paths()

    engine = create_local_engine(f"sqlite:///{tmp_path / 'orin.db'}")
    upgrade(engine)

    class _FailingSandboxManager:
        def self_test(self, *, backend_port: int = 49200, timeout_seconds: float = 15.0) -> SandboxSelfTestResult:
            return SandboxSelfTestResult(
                ok=False,
                mode=SandboxMode.NONE,
                network_backend=NetworkBackend.DISABLED,
                diagnostics=["bwrap not found"],
                remediation="Install bubblewrap (`apt install bubblewrap passt`).",
            )

    class _PassingSandboxManager:
        def self_test(self, *, backend_port: int = 49200, timeout_seconds: float = 15.0) -> SandboxSelfTestResult:
            return SandboxSelfTestResult(
                ok=True,
                mode=SandboxMode.BWRAP,
                network_backend=NetworkBackend.PASTA,
                checks={
                    "sentinel_isolated": True,
                    "host_loopback_blocked": True,
                    "metadata_blocked": True,
                    "workspace_rw": True,
                },
            )

    # 1. ORIN_REQUIRE_SANDBOX=1 + failed self_test => raises SandboxVerificationError with remediation.
    monkeypatch.setenv("ORIN_REQUIRE_SANDBOX", "1")
    with pytest.raises(SandboxVerificationError) as exc_info:
        compose_production_services(
            engine,
            mode=RuntimeMode.SERVER,
            public_origin="https://orin.test",
            sandbox_manager=_FailingSandboxManager(),
        )
    assert "bwrap not found" in str(exc_info.value)
    assert "bubblewrap" in str(exc_info.value)

    # 2. ORIN_REQUIRE_SANDBOX=0 + failed self_test => fallback fail-closed (shell=False, mcp_stdio=False)
    #    and RT2-1: unverified sandbox_manager MUST NOT be injected into services or PulseEngine.
    monkeypatch.setenv("ORIN_REQUIRE_SANDBOX", "0")
    services_closed = compose_production_services(
        engine,
        mode=RuntimeMode.SERVER,
        public_origin="https://orin.test",
        sandbox_manager=_FailingSandboxManager(),
    )
    assert services_closed.capabilities.shell is False
    assert services_closed.capabilities.mcp_stdio is False
    assert getattr(services_closed, "sandbox_manager", None) is None
    assert services_closed.pulse_engine._sandbox_manager is None

    # 3. Passing self_test => unlocks shell=True and mcp_stdio=True while keeping host_folders=False.
    monkeypatch.setenv("ORIN_REQUIRE_SANDBOX", "1")
    passing_mgr = _PassingSandboxManager()
    services_open = compose_production_services(
        engine,
        mode=RuntimeMode.SERVER,
        public_origin="https://orin.test",
        sandbox_manager=passing_mgr,
    )
    assert services_open.capabilities.shell is True
    assert services_open.capabilities.mcp_stdio is True
    assert services_open.capabilities.host_folders is False
    assert getattr(services_open, "sandbox_manager", None) is passing_mgr


def test_sandbox_mcp_wrapper_script_runs_in_isolated_python_without_agentos() -> None:
    """RT1-02: _SANDBOX_MCP_WRAPPER_SCRIPT must run with python -I without agentos importable."""
    import socket
    import sys
    import threading

    from agentos.providers.claude_cli.native_loop import _SANDBOX_MCP_WRAPPER_SCRIPT

    assert "agentos" not in _SANDBOX_MCP_WRAPPER_SCRIPT

    # Start a tiny upstream echo server simulating the host MCP TurnToolServer endpoint.
    upstream_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    upstream_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    upstream_sock.bind(("127.0.0.1", 0))
    upstream_sock.listen(4)
    upstream_port = int(upstream_sock.getsockname()[1])

    stop_upstream = threading.Event()

    def _serve_upstream() -> None:
        upstream_sock.settimeout(0.2)
        while not stop_upstream.is_set():
            try:
                conn, _ = upstream_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                data = conn.recv(4096)
                if data:
                    conn.sendall(b"ECHO:" + data)

    t = threading.Thread(target=_serve_upstream, daemon=True)
    t.start()

    # Reserve a free loopback port for the wrapper listener.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        wrapper_port = int(probe.getsockname()[1])

    child_script = (
        "import json, socket, sys\n"
        "try:\n"
        "    import agentos  # noqa: F401\n"
        "    has_agentos = True\n"
        "except ModuleNotFoundError:\n"
        "    has_agentos = False\n"
        "port = int(sys.argv[1])\n"
        "with socket.create_connection(('127.0.0.1', port), timeout=5) as s:\n"
        "    s.sendall(b'mcp-ping')\n"
        "    s.shutdown(socket.SHUT_WR)\n"
        "    reply = s.recv(4096).decode('utf-8')\n"
        "print(json.dumps({'has_agentos': has_agentos, 'reply': reply}))\n"
    )

    try:
        completed = subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-c",
                _SANDBOX_MCP_WRAPPER_SCRIPT,
                "--target-tcp",
                f"127.0.0.1:{upstream_port}",
                "--port",
                str(wrapper_port),
                "--",
                sys.executable,
                "-I",
                "-S",
                "-c",
                child_script,
                str(wrapper_port),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    finally:
        stop_upstream.set()
        upstream_sock.close()
        t.join(timeout=3)

    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout.strip())
    assert payload["has_agentos"] is False
    assert payload["reply"] == "ECHO:mcp-ping"

