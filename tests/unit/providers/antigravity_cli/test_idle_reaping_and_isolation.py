"""Tests for Antigravity CLI idle-reaping (300s/450s), isolated ANTIGRAVITY_CLI_HOME and in-flight safety (R-41)."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any, Mapping, Sequence

import pytest

from agentos.providers.antigravity_cli.adapter import AntigravityCliAdapter
from agentos.providers.antigravity_cli.command import (
    build_antigravity_command,
    prepare_isolated_antigravity_home,
)
from agentos.providers.claude_cli.errors import ProviderTransportError
from agentos.providers.claude_cli.native_loop import NativeTurnRequest
from agentos.providers.claude_cli.provider import ClaudeCliProvider
from agentos.providers.cli_adapter import CliTurnRequest
from agentos.providers.cli_queue import CliSlotQueue
from agentos.providers.cli_tools_mcp import McpToolSpec, ToolCallRequest, ToolCallResult


FAKE_CLAUDE_SCRIPT = str(
    (Path(__file__).resolve().parents[1] / "claude_cli" / "fake_claude.py")
)


class _FakeToolServerHandle:
    url = "http://127.0.0.1:43210/mcp"
    token = "tok-secret-123"
    server_name = "orin"
    tool_timeout_ms = 120_000


class _RecordingSink:
    def __init__(self) -> None:
        self.waiting_models: list[tuple[int, bool]] = []

    def on_init(self, init: Any) -> None:
        pass

    def on_text_delta(self, text: str) -> None:
        pass

    def on_thinking_delta(self, text: str) -> None:
        pass

    def on_tool_use_started(self, tool_use_id: str, tool_name: str) -> None:
        pass

    def on_tool_input_progress(self, tool_use_id: str, tool_name: str, bytes_received: int) -> None:
        pass

    def on_tool_use_complete(self, tool_use_id: str, tool_name: str, tool_input: Mapping[str, Any]) -> None:
        pass

    def on_assistant_usage(self, message_id: str, usage: Any) -> None:
        pass

    def on_compacted(self) -> None:
        pass

    def on_rate_limit(self, state: Any) -> None:
        pass

    def on_waiting_model(self, seconds: int, *, extended: bool = False) -> None:
        self.waiting_models.append((seconds, extended))


class _DummyExecutor:
    def list_tools(self) -> Sequence[McpToolSpec]:
        return (
            McpToolSpec(
                name="echo",
                description="Echo",
                input_schema={"type": "object", "properties": {}},
            ),
        )

    def call_tool(self, req: ToolCallRequest) -> ToolCallResult:
        return ToolCallResult(text="ok", is_error=False)


def test_prepare_isolated_home_copies_only_auth_files_and_writes_empty_mcp_config(
    tmp_path: Path,
) -> None:
    real_home = tmp_path / "real_agy_home"
    real_home.mkdir()
    (real_home / "oauth_creds.json").write_text('{"access_token":"tok-1"}', encoding="utf-8")
    (real_home / "google_accounts.json").write_text('{"active":"user@example.com"}', encoding="utf-8")
    (real_home / "auth_session.json").write_text('{"session":"abc"}', encoding="utf-8")
    (real_home / "credentials_v2.json").write_text('{"refresh":"xyz"}', encoding="utf-8")
    # Global MCP and settings files MUST NOT be copied into the isolated home
    (real_home / "mcp_config.json").write_text(
        json.dumps({"mcpServers": {"rea": {"command": "node", "args": ["rea.mjs"]}}}),
        encoding="utf-8",
    )
    (real_home / "settings.json").write_text(
        json.dumps({"mcpServers": {"playwright": {"command": "npx"}}}),
        encoding="utf-8",
    )

    workdir = tmp_path / "turn_workdir"
    workdir.mkdir()

    isolated_home, created_files = prepare_isolated_antigravity_home(
        workdir,
        source_env={"ANTIGRAVITY_CLI_HOME": str(real_home)},
    )
    assert isolated_home == workdir / ".agy_home"
    assert (isolated_home / "oauth_creds.json").read_text(encoding="utf-8") == '{"access_token":"tok-1"}'
    assert (isolated_home / "google_accounts.json").read_text(encoding="utf-8") == '{"active":"user@example.com"}'
    assert (isolated_home / "auth_session.json").read_text(encoding="utf-8") == '{"session":"abc"}'
    assert (isolated_home / "credentials_v2.json").read_text(encoding="utf-8") == '{"refresh":"xyz"}'
    assert not (isolated_home / "settings.json").exists()

    mcp_data = json.loads((isolated_home / "mcp_config.json").read_text(encoding="utf-8"))
    assert mcp_data == {"mcpServers": {}}
    assert set(created_files) == {
        isolated_home / "oauth_creds.json",
        isolated_home / "google_accounts.json",
        isolated_home / "auth_session.json",
        isolated_home / "credentials_v2.json",
        isolated_home / "mcp_config.json",
    }


def test_adapter_wire_tool_server_propagates_source_env_and_build_command_updates_only_agents_mcp_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host_home = tmp_path / "host_home"
    host_home.mkdir()
    (host_home / "oauth_creds.json").write_text('{"owner":"host"}', encoding="utf-8")
    monkeypatch.setenv("ANTIGRAVITY_CLI_HOME", str(host_home))

    custom_home = tmp_path / "custom_home"
    custom_home.mkdir()
    (custom_home / "oauth_creds.json").write_text('{"owner":"custom"}', encoding="utf-8")
    (custom_home / "mcp_config.json").write_text(
        json.dumps({"mcpServers": {"global_heavy": {"command": "node"}}}),
        encoding="utf-8",
    )

    workdir = tmp_path / "turn_dir"
    adapter = AntigravityCliAdapter(
        binary=str(tmp_path / "agy.exe"),
        env={"ANTIGRAVITY_CLI_HOME": str(custom_home)},
    )
    wiring = adapter.wire_tool_server(_FakeToolServerHandle(), workdir)

    # .agents/* files stay first; .agy_home/* files are appended at the tail for turn cleanup
    assert wiring.files[0] == workdir / ".agents" / "agents" / "orin.md"
    assert wiring.files[1] == workdir / ".agents" / "mcp_config.json"
    assert wiring.files[2] == workdir / ".agents" / "orin_settings.json"
    assert (workdir / ".agy_home" / "oauth_creds.json") in wiring.files[3:]
    assert (workdir / ".agy_home" / "mcp_config.json") in wiring.files[3:]
    assert wiring.env == {"ANTIGRAVITY_CLI_HOME": str(workdir / ".agy_home")}
    assert "USERPROFILE" not in wiring.env
    assert "HOME" not in wiring.env
    # Must copy custom_home credentials, never host os.environ credentials
    assert (workdir / ".agy_home" / "oauth_creds.json").read_text(encoding="utf-8") == '{"owner":"custom"}'

    # build_antigravity_command must update timeoutSeconds ONLY in .agents/mcp_config.json
    sys_file = tmp_path / "sys_prompt.txt"
    sys_file.write_text("System instructions", encoding="utf-8")
    req = CliTurnRequest(
        binary=str(tmp_path / "agy.exe"),
        system_prompt_file=sys_file,
        model="gemini-4-argon-medium",
        tool_server_wiring=wiring,
        tool_timeout_ms=270_000,
    )
    build_antigravity_command(req, wiring=wiring)

    agents_mcp = json.loads((workdir / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))
    home_mcp = json.loads((workdir / ".agy_home" / "mcp_config.json").read_text(encoding="utf-8"))
    assert agents_mcp["mcpServers"]["orin"]["timeoutSeconds"] == 270
    assert home_mcp == {"mcpServers": {}}


def test_idle_reaping_kills_idle_in_flight_zero_and_protects_in_flight_nonzero(
    tmp_path: Path,
) -> None:
    assert AntigravityCliAdapter.capabilities.idle_timeout_seconds == 300

    # 1) in_flight == 0 -> reaped at 300s + 150s = 450s and queue records reaped telemetry
    from agentos.providers.cli_queue import set_cli_slot_queue

    q = CliSlotQueue(limit=8, memory_probe=lambda: 16_000)
    set_cli_slot_queue(q)
    provider = ClaudeCliProvider(
        binary=FAKE_CLAUDE_SCRIPT,
        env={"FAKE_CLAUDE_MODE": "silent_hang"},
    )
    req = NativeTurnRequest(
        model="claude-opus-5-5",
        system_prompt="You are a test agent.",
        user_content=[{"type": "text", "text": "hi"}],
        executor=_DummyExecutor(),
        cancel_check=lambda: False,
        deadline_monotonic=time.monotonic() + 3600.0,
        max_turns=5,
        cwd=tmp_path,
    )
    handle = provider.start_native_turn(req)
    handle._adapter = SimpleNamespace(  # type: ignore[assignment]
        name="antigravity",
        capabilities=replace(
            AntigravityCliAdapter.capabilities,
            forbidden_item_kinds=frozenset(),
        ),
    )
    sink = _RecordingSink()
    t0 = 2000.0
    offsets = [299.0, 300.0, 449.0, 450.0]
    idx = [0]

    def _clock() -> float:
        if not handle._non_json_stdout_lines:
            return t0
        pos = min(idx[0], len(offsets) - 1)
        idx[0] += 1
        return t0 + offsets[pos]

    handle._clock = _clock
    handle._deadline_monotonic = t0 + 3600.0

    try:
        with pytest.raises(ProviderTransportError) as exc_info:
            handle.run_until_result(sink)
        assert exc_info.value.end_reason == "idle_timeout"
        assert "450s" in str(exc_info.value)
        assert sink.waiting_models == [(300, True)]
        assert handle.is_process_alive() is False
        assert q.telemetry()["reaped_total"] == 1
    finally:
        handle.close()
        set_cli_slot_queue(None)

    # 2) in_flight > 0 -> NEVER killed by idle timeout even past 600s; stops only on cancel
    cancelled = [False]
    provider2 = ClaudeCliProvider(
        binary=FAKE_CLAUDE_SCRIPT,
        env={"FAKE_CLAUDE_MODE": "silent_hang"},
    )
    req2 = NativeTurnRequest(
        model="claude-opus-5-5",
        system_prompt="You are a test agent.",
        user_content=[{"type": "text", "text": "hi"}],
        executor=_DummyExecutor(),
        cancel_check=lambda: cancelled[0],
        deadline_monotonic=time.monotonic() + 36000.0,
        max_turns=5,
        cwd=tmp_path,
    )
    handle2 = provider2.start_native_turn(req2)
    handle2._adapter = SimpleNamespace(  # type: ignore[assignment]
        name="antigravity",
        capabilities=replace(
            AntigravityCliAdapter.capabilities,
            forbidden_item_kinds=frozenset(),
        ),
    )
    handle2._active_tool_calls = 1
    assert handle2.in_flight == 1
    ticks = [0]

    def _clock_long_tool() -> float:
        ticks[0] += 1
        if ticks[0] >= 5:
            cancelled[0] = True
        return t0 + ticks[0] * 300.0  # jumps +300s per tick (up to +1500s)

    handle2._clock = _clock_long_tool
    handle2._deadline_monotonic = t0 + 36000.0
    sink2 = _RecordingSink()

    try:
        outcome = handle2.run_until_result(sink2)
        assert outcome.end_reason == "cancelled"
        assert sink2.waiting_models == []
    finally:
        handle2.close()
