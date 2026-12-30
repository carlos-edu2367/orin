"""Regression tests for Bug B: explicit background interactive/auth commands and bounded end-of-turn waits."""
from __future__ import annotations

import json
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import create_engine

from agentos.agentic import background_wait
from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.background_agents import BACKGROUND_AGENTS
from agentos.agentic.provider_stream import normalize_sse
from agentos.agentic.runtime import AgenticLimits, AgenticTurnRuntime
from agentos.agentic.tools.shell.tasks import ShellTaskTools
from agentos.agentic.workspace import ConversationWorkspace
from agentos.persistence.postgres.schema import conversation_turns
from agentos.providers.claude_cli.native_loop import NativeTurnOutcome, NativeTurnRequest
from agentos.providers.claude_cli.stream import CliInit, CliResult, CliUsage

PY = f'"{sys.executable}"'


class _DummyTasks(ShellTaskTools):
    def _background_log_text(self, _path: str) -> str:
        return ""


class _FakeStore:
    def __init__(self, *, engine: Any = None, conv_id: str = "chat_bg_wait", turn_id: str = "turn_bg_wait") -> None:
        self._engine = engine
        self.turn: dict[str, Any] = {
            "turn_id": turn_id,
            "conversation_id": conv_id,
            "user_id": "local-user",
            "workspace_id": "workspace-1",
            "agent_id": "agent-1",
            "execution_id": f"exec_{turn_id}",
            "provider": "openrouter",
            "model_id": "local-model",
            "user_message_id": "user-msg-1",
            "assistant_message_id": "assistant-msg-1",
        }
        self.events: list[tuple[str, dict[str, object]]] = []
        self.deltas: list[str] = []
        self.finished: list[tuple[bool, str | None]] = []

    def load(self, turn_id: str) -> dict[str, Any]:
        assert turn_id == self.turn["turn_id"]
        return self.turn

    def history_for_turn(self, _turn: dict[str, Any]) -> list[dict[str, str]]:
        return [{"role": "user", "content": "Faça login no Claude CLI"}]

    def lifecycle(self, _turn: dict[str, Any], state: str, **payload: object) -> None:
        self.events.append((state, payload))

    def delta(self, _turn: dict[str, Any], text: str) -> None:
        self.deltas.append(text)

    def record_usage(
        self,
        _turn: dict[str, Any],
        *,
        input_tokens: int | None,
        output_tokens: int | None,
        total_tokens: int | None,
    ) -> None:
        return None

    def finish(self, _turn: dict[str, Any], *, failed: bool = False, code: str | None = None) -> None:
        self.finished.append((failed, code))


class _ScriptedHandle:
    def __init__(self, req: NativeTurnRequest, round_fn: Any) -> None:
        self._req = req
        self._round_fn = round_fn
        self.closed = False

    def run_until_result(self, sink: Any) -> NativeTurnOutcome:
        return self._round_fn(self._req, sink, self)

    def send_user(self, _blocks: Any) -> None:
        raise AssertionError("Turn should not continue when process is long-lived or wait cap expires")

    def close(self) -> None:
        self.closed = True


class _FakeNativeProvider:
    def __init__(self, round_fn: Any) -> None:
        self._round_fn = round_fn
        self.adapter = SimpleNamespace(
            name="claude-code",
            capabilities=SimpleNamespace(
                native_tool_loop=True,
                tool_list_changed=False,
                persistent_stdin=False,
                supports_session_resume=False,
                max_tool_call_seconds=None,
                offload_tool_images=False,
            ),
        )

    def native_turn_available(self, _turn: Any) -> bool:
        return True

    def start_native_turn(self, req: NativeTurnRequest) -> _ScriptedHandle:
        return _ScriptedHandle(req, self._round_fn)


class _SingleReplyStreamProvider:
    def __init__(self, reply: str, on_stream: Any = None) -> None:
        self._reply = reply
        self._on_stream = on_stream
        self.calls = 0

    def stream(self, _request: dict[str, Any]):  # noqa: ANN201
        self.calls += 1
        if callable(self._on_stream):
            self._on_stream()
        payload = json.dumps({"choices": [{"delta": {"content": self._reply}, "finish_reason": "stop"}]})
        return normalize_sse([f"data: {payload}", "data: [DONE]"], provider="openrouter")


def _make_init(model: str) -> CliInit:
    return CliInit(
        session_id="sess-bg-1",
        model=model,
        api_key_source="none",
        mcp_servers={"orin": "connected"},
        tools=("mcp__orin__Read", "mcp__orin__Bash"),
    )


def _make_result(text: str) -> CliResult:
    usage = CliUsage(input_tokens=10, output_tokens=10)
    return CliResult(
        subtype="success",
        is_error=False,
        result_text=text,
        stop_reason="end_turn",
        num_turns=1,
        duration_ms=10,
        session_id="sess-bg-1",
        api_error_status=None,
        usage=usage,
        model_usage={"local-model": usage},
    )


@pytest.mark.parametrize(
    ("command", "description"),
    [
        (
            "mkdir -p .orin/tmp && rm -f .orin/tmp/claude_login.log && "
            "BROWSER=true claude auth login --claudeai --email mineracaopesada@gmail.com "
            "> .orin/tmp/claude_login.log 2>&1",
            "Start Claude CLI login flow in background",
        ),
        ("gh auth login --web", ""),
        ("gcloud auth login", ""),
        ("gcloud auth application-default login", ""),
        ("az login --use-device-code", ""),
        ("aws sso login --profile prod", ""),
        ("codex login", ""),
        ("agy login", ""),
        ("npm login", ""),
        ("docker login", ""),
        ("vercel login", ""),
        ("firebase login --no-localhost", ""),
        ("ssh -N -L 5432:localhost:5432 user@bastion", ""),
        ("ssh -L8080:127.0.0.1:80 user@host", ""),
        ("ssh -fNR 9000:localhost:3000 user@host", ""),
        ("ssh -D 1080 user@host", ""),
        ("kubectl port-forward svc/api 8080:80", ""),
        ("ngrok http 3000", ""),
        ("cloudflared tunnel --url http://localhost:3000", ""),
        ("tailscale funnel 3000", ""),
        ("docker compose up", ""),
        ("docker-compose up --build", ""),
        ("docker compose logs -f api", ""),
        ("kubectl logs -f deploy/api", ""),
        ("bash .orin/tmp/start_auth.sh", "Start Claude CLI login flow in background"),
        ("bash .orin/tmp/start_auth.sh", "OAuth login waiting for user"),
    ],
)
def test_interactive_auth_login_and_tunnel_commands_are_long_lived_when_explicit_bg(
    tmp_path: Path, command: str, description: str
) -> None:
    dummy = _DummyTasks()
    entry = {
        "pid": 991_001,
        "command": command,
        "description": description,
        "auto_backgrounded": False,
        "status": "running",
    }
    assert dummy._is_long_lived(entry) is True

    toolset = AgentToolset(ConversationWorkspace(tmp_path / "w", "c-auth"), code_mode_active=True)

    class _Running:
        def poll(self) -> None:
            return None

    toolset._background_shells["bash_991001"] = {**entry, "process": _Running()}
    toolset._turn_background_pids.add(991_001)
    assert toolset.awaited_background_processes() == []


@pytest.mark.parametrize(
    ("entry",),
    [
        ({"command": "pytest test_login.py", "auto_backgrounded": False},),
        ({"command": "pytest test_login.py", "description": "Run login flow tests", "auto_backgrounded": False},),
        ({"command": "pytest tests/test_oauth.py", "description": "OAuth test suite", "auto_backgrounded": False},),
        ({"command": "python render.py", "auto_backgrounded": True},),
        ({"command": "python render.py", "auto_backgrounded": False},),
        ({"command": f'{PY} -c "import time; time.sleep(30)"', "description": "render", "auto_backgrounded": False},),
        ({"command": "docker compose up -d", "auto_backgrounded": False},),
        ({"command": "docker compose up --detach", "auto_backgrounded": False},),
        ({"command": 'ssh user@host "ls -la"', "auto_backgrounded": False},),
        ({"command": 'ssh user@host "grep -L foo bar"', "auto_backgrounded": False},),
        (
            {
                "command": "claude auth login --claudeai",
                "auto_backgrounded": True,
                "backgrounded_by_time": True,
            },
        ),
    ],
)
def test_no_false_positives_for_tests_detached_compose_or_auto_backgrounded_jobs(entry: dict[str, Any]) -> None:
    dummy = _DummyTasks()
    assert dummy._is_long_lived(entry) is False


def test_explicit_background_run_command_sets_auto_backgrounded_false(tmp_path: Path) -> None:
    toolset = AgentToolset(ConversationWorkspace(tmp_path / "w", "c-flag"), code_mode_active=True)
    res = toolset.run_command(f'{PY} -c "import time; time.sleep(30)"', background=True, description="render job")
    pid = int(res["pid"])
    try:
        shell_entry = toolset._background_shells[f"bash_{pid}"]
        assert shell_entry["auto_backgrounded"] is False
        awaited = toolset.awaited_background_processes()
        assert len(awaited) == 1
        assert awaited[0]["pid"] == pid
        assert awaited[0]["auto_backgrounded"] is False
    finally:
        toolset.stop_process(pid)


def test_background_wait_timeout_bounds_process_only_waits() -> None:
    BACKGROUND_AGENTS.clear_for_tests()
    explicit_toolset = SimpleNamespace(
        awaited_background_processes=lambda: [{"pid": 1, "label": "worker", "auto_backgrounded": False}]
    )
    auto_toolset = SimpleNamespace(
        awaited_background_processes=lambda: [{"pid": 2, "label": "render", "auto_backgrounded": True}]
    )

    assert background_wait.background_wait_timeout(
        "c-cap", explicit_toolset, remaining_deadline_seconds=3600.0
    ) == pytest.approx(background_wait.EXPLICIT_BG_PROCESS_WAIT_SECONDS)

    assert background_wait.background_wait_timeout(
        "c-cap", auto_toolset, remaining_deadline_seconds=3600.0
    ) == pytest.approx(background_wait.AUTO_BG_PROCESS_WAIT_SECONDS)

    # Always reserves headroom below the turn deadline for process-only waits.
    assert background_wait.background_wait_timeout(
        "c-cap", explicit_toolset, remaining_deadline_seconds=20.0
    ) < 20.0


def test_native_turn_completes_immediately_with_claude_auth_login_in_background(tmp_path: Path) -> None:
    BACKGROUND_AGENTS.clear_for_tests()
    store = _FakeStore(conv_id="chat_claude_login", turn_id="turn_claude_login")
    workspace = ConversationWorkspace(tmp_path / "w", "chat_claude_login")
    toolset = AgentToolset(workspace, code_mode_active=True)
    started_pid: dict[str, int] = {}

    def _round(req: NativeTurnRequest, sink: Any, _handle: _ScriptedHandle) -> NativeTurnOutcome:
        init = _make_init(req.model)
        sink.on_init(init)
        # Launch a real live subprocess whose command carries the exact auth login flow pattern.
        cmd = (
            f'{PY} -c "import time; time.sleep(30)" '
            "# BROWSER=true claude auth login --claudeai --email mineracaopesada@gmail.com"
        )
        started = toolset.run_command(
            cmd,
            background=True,
            description="Start Claude CLI login flow in background",
        )
        started_pid["pid"] = int(started["pid"])
        reply = "Iniciei o login do Claude CLI. Por favor, envie o código OTP recebido por e-mail."
        sink.on_text(reply)
        return NativeTurnOutcome(result=_make_result(reply), init=init, final_text=reply, exit_code=0)

    runtime = AgenticTurnRuntime(
        store=store,
        provider=_FakeNativeProvider(_round),
        toolset=toolset,
        limits=AgenticLimits(
            max_iterations=10,
            max_actions=10,
            deadline=timedelta(hours=1),
            context_window_tokens=1_000_000,
        ),
    )

    try:
        started_at = time.monotonic()
        outcome = runtime.run(store.turn["turn_id"], turn=store.turn)
        elapsed = time.monotonic() - started_at

        assert outcome.state == "completed"
        assert elapsed < 5.0
        assert not any(state == "waiting_subagents" for state, _ in store.events)
        assert toolset.awaited_background_processes() == []
        running, _ = toolset._background_status(started_pid["pid"])
        assert running is True
    finally:
        if "pid" in started_pid:
            toolset.stop_process(started_pid["pid"])
        BACKGROUND_AGENTS.clear_for_tests()


def test_native_turn_does_not_stall_on_unrecognized_explicit_bg_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    BACKGROUND_AGENTS.clear_for_tests()
    monkeypatch.setattr(background_wait, "EXPLICIT_BG_PROCESS_WAIT_SECONDS", 0.5)

    store = _FakeStore(conv_id="chat_unrec_native", turn_id="turn_unrec_native")
    workspace = ConversationWorkspace(tmp_path / "w", "chat_unrec_native")
    toolset = AgentToolset(workspace, code_mode_active=True)
    started_pid: dict[str, int] = {}

    def _round(req: NativeTurnRequest, sink: Any, _handle: _ScriptedHandle) -> NativeTurnOutcome:
        init = _make_init(req.model)
        sink.on_init(init)
        started = toolset.run_command(
            f'{PY} -c "import time; time.sleep(30)"',
            background=True,
            description="custom external wait",
        )
        started_pid["pid"] = int(started["pid"])
        reply = "Processo iniciado em segundo plano; pode seguir quando estiver pronto."
        sink.on_text(reply)
        return NativeTurnOutcome(result=_make_result(reply), init=init, final_text=reply, exit_code=0)

    runtime = AgenticTurnRuntime(
        store=store,
        provider=_FakeNativeProvider(_round),
        toolset=toolset,
        limits=AgenticLimits(
            max_iterations=10,
            max_actions=10,
            deadline=timedelta(hours=1),
            context_window_tokens=1_000_000,
        ),
    )

    try:
        started_at = time.monotonic()
        outcome = runtime.run(store.turn["turn_id"], turn=store.turn)
        elapsed = time.monotonic() - started_at

        assert outcome.state == "completed"
        assert elapsed < 5.0
        running, _ = toolset._background_status(started_pid["pid"])
        assert running is True
    finally:
        if "pid" in started_pid:
            toolset.stop_process(started_pid["pid"])
        BACKGROUND_AGENTS.clear_for_tests()


def test_stream_runtime_does_not_stall_on_unrecognized_explicit_bg_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    BACKGROUND_AGENTS.clear_for_tests()
    monkeypatch.setattr(background_wait, "EXPLICIT_BG_PROCESS_WAIT_SECONDS", 0.5)

    store = _FakeStore(conv_id="chat_unrec_stream", turn_id="turn_unrec_stream")
    workspace = ConversationWorkspace(tmp_path / "w", "chat_unrec_stream")
    toolset = AgentToolset(workspace, code_mode_active=True)
    started_pid: dict[str, int] = {}

    def _spawn_during_turn() -> None:
        if "pid" not in started_pid:
            started = toolset.run_command(
                f'{PY} -c "import time; time.sleep(30)"',
                background=True,
                description="unrecognized interactive worker",
            )
            started_pid["pid"] = int(started["pid"])

    provider = _SingleReplyStreamProvider("Iniciado em segundo plano.", on_stream=_spawn_during_turn)
    runtime = AgenticTurnRuntime(
        store=store,
        provider=provider,
        toolset=toolset,
        limits=AgenticLimits(
            max_iterations=10,
            max_actions=10,
            deadline=timedelta(hours=1),
            context_window_tokens=1_000_000,
        ),
    )

    try:
        started_at = time.monotonic()
        outcome = runtime.run(store.turn["turn_id"], turn=store.turn)
        elapsed = time.monotonic() - started_at

        assert outcome.state == "completed"
        assert elapsed < 5.0
        assert provider.calls == 1
        running, _ = toolset._background_status(started_pid["pid"])
        assert running is True
    finally:
        if "pid" in started_pid:
            toolset.stop_process(started_pid["pid"])
        BACKGROUND_AGENTS.clear_for_tests()


def test_queued_conversation_turn_wakes_process_only_wait_immediately(tmp_path: Path) -> None:
    BACKGROUND_AGENTS.clear_for_tests()
    engine = create_engine("sqlite:///:memory:")
    conversation_turns.create(engine)

    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            conversation_turns.insert(),
            [
                {
                    "turn_id": "turn_current",
                    "conversation_id": "chat_queued_wake",
                    "user_id": "local-user",
                    "execution_id": "exec_current",
                    "user_message_id": "u1",
                    "assistant_message_id": "a1",
                    "provider": "openrouter",
                    "model_id": "local-model",
                    "state": "running",
                    "idempotency_key": "idem-1",
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "turn_id": "turn_next_otp",
                    "conversation_id": "chat_queued_wake",
                    "user_id": "local-user",
                    "execution_id": "exec_next_otp",
                    "user_message_id": "u2",
                    "assistant_message_id": "a2",
                    "provider": "openrouter",
                    "model_id": "local-model",
                    "state": "queued",
                    "idempotency_key": "idem-2",
                    "created_at": now,
                    "updated_at": now,
                },
            ],
        )

    store = _FakeStore(engine=engine, conv_id="chat_queued_wake", turn_id="turn_current")
    assert background_wait.has_queued_conversation_turn(store, store.turn) is True
    assert background_wait.has_queued_conversation_turn(
        store, {"conversation_id": "other_conv", "turn_id": "t_other"}
    ) is False

    workspace = ConversationWorkspace(tmp_path / "w", "chat_queued_wake")
    toolset = AgentToolset(workspace, code_mode_active=True)
    started_pid: dict[str, int] = {}

    def _round(req: NativeTurnRequest, sink: Any, _handle: _ScriptedHandle) -> NativeTurnOutcome:
        init = _make_init(req.model)
        sink.on_init(init)
        started = toolset.run_command(
            f'{PY} -c "import time; time.sleep(30)"',
            background=True,
            description="custom external wait",
        )
        started_pid["pid"] = int(started["pid"])
        reply = "Envie o código."
        sink.on_text(reply)
        return NativeTurnOutcome(result=_make_result(reply), init=init, final_text=reply, exit_code=0)

    runtime = AgenticTurnRuntime(
        store=store,
        provider=_FakeNativeProvider(_round),
        toolset=toolset,
        limits=AgenticLimits(
            max_iterations=10,
            max_actions=10,
            deadline=timedelta(hours=1),
            context_window_tokens=1_000_000,
        ),
    )

    try:
        started_at = time.monotonic()
        outcome = runtime.run(store.turn["turn_id"], turn=store.turn)
        elapsed = time.monotonic() - started_at

        assert outcome.state == "completed"
        # Wakes immediately due to queued turn, well below the 30s explicit-bg cap.
        assert elapsed < 3.0
        running, _ = toolset._background_status(started_pid["pid"])
        assert running is True
    finally:
        if "pid" in started_pid:
            toolset.stop_process(started_pid["pid"])
        BACKGROUND_AGENTS.clear_for_tests()
        engine.dispose()


@pytest.mark.parametrize(
    "command",
    [
        "ssh -N -L 6094:127.0.0.1:6094 host",
        "ssh -o ExitOnForwardFailure=yes -N -L 6094:127.0.0.1:6094 host",
        'ssh -i "C:/keys/my key" -o "ServerAliveInterval=30" -NL 6094:127.0.0.1:6094 host',
        "ssh -fN host",
        "ssh -NfL 6094:127.0.0.1:6094 host",
        "ssh -CNL 6094:127.0.0.1:6094 host",
        "ssh -R 9000:localhost:3000 user@host",
        "ssh -D 1080 user@host",
        "ssh.exe -N -L 5900:127.0.0.1:5900 user@host",
        r"C:\Windows\System32\OpenSSH\ssh.exe -NL 5900:127.0.0.1:5900 host",
        "autossh -M 0 -o ServerAliveInterval=30 -N -L 6094:127.0.0.1:6094 host",
        "nohup ssh -o ServerAliveInterval=30 -N -R 8080:localhost:8080 user@host > tunnel.log 2>&1 &",
        "bash -c 'ssh -N -L 6094:127.0.0.1:6094 host'",
        "websockify 6080 localhost:5900",
        "python -m websockify 6080 localhost:5900",
        "novnc --vnc localhost:5900 --listen 6080",
        "novnc_proxy --vnc localhost:5900",
        "x11vnc -display :99 -forever -nopw",
        "vncserver :1 -geometry 1280x720",
        "tigervnc :1",
        "xtigervnc :1 -rfbport 5901",
        "Xvfb :99 -screen 0 1280x720x24",
        "sshuttle -r user@bastion 10.0.0.0/8",
        "cloudflared --no-autoupdate tunnel --url http://localhost:3000",
        "cloudflared tunnel run my-tunnel",
        "ngrok http 3000",
        "ngrok.exe tcp 22",
        "npx localtunnel --port 3000",
        "lt --port 3000",
        "chisel client https://example.com R:8080:localhost:8080",
        "frpc -c frpc.toml",
    ],
)
def test_ssh_tunnels_and_remote_display_commands_are_long_lived(command: str) -> None:
    dummy = _DummyTasks()
    assert dummy._is_long_lived({"command": command, "auto_backgrounded": False, "status": "running"}) is True
    assert dummy._is_long_lived({"command": command, "status": "running"}) is True


@pytest.mark.parametrize(
    "entry",
    [
        {"command": 'ssh host "echo ok"', "auto_backgrounded": False},
        {"command": 'ssh host "pytest"', "auto_backgrounded": False},
        {"command": 'ssh user@host "grep -L foo bar"', "auto_backgrounded": False},
        {"command": 'ssh -p 2222 -l admin -o LogLevel=ERROR host "ls -la"', "auto_backgrounded": False},
        {"command": 'ssh -oLogLevel=ERROR -i /tmp/Nkey host "pytest -q"', "auto_backgrounded": False},
        {"command": 'ssh.exe user@host "echo -N -L"', "auto_backgrounded": False},
        {"command": "autossh -V", "auto_backgrounded": False},
        {"command": 'echo "ssh -N -L 6094:127.0.0.1:6094 host"', "auto_backgrounded": False},
        {"command": "xvfb-run pytest tests/ui", "auto_backgrounded": False},
        {"command": "cloudflared tunnel list", "auto_backgrounded": False},
        {"command": "ngrok --version", "auto_backgrounded": False},
        {"command": "pytest tests/test_websockify.py", "auto_backgrounded": False},
        {
            "command": "ssh -N -L 6094:127.0.0.1:6094 host",
            "auto_backgrounded": True,
            "backgrounded_by_time": True,
        },
        {
            "command": "websockify 6080 localhost:5900",
            "auto_backgrounded": True,
            "backgrounded_by_tool_cap": True,
        },
    ],
)
def test_ssh_non_tunnel_and_capped_commands_are_not_long_lived(entry: dict[str, Any]) -> None:
    dummy = _DummyTasks()
    assert dummy._is_long_lived(entry) is False
