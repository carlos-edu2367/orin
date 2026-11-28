"""A stable transport envelope must execute the real tool, never bypass its runtime."""
from __future__ import annotations

import json

import pytest

from agentos.agentic.agent_tools import AgentToolset, ToolOutcome
from agentos.agentic.native_turn import RuntimeToolExecutor
from agentos.agentic.runtime import AgenticLimits, AgenticTurnRuntime
from agentos.agentic.tool_deferral import ALWAYS_LOADED_CODE_TOOLS
from agentos.agentic.tools.public_names import internal_name
from agentos.agentic.workspace import ConversationWorkspace
from agentos.providers.antigravity_cli import AntigravityCliAdapter
from agentos.providers.cli_tools_mcp import ToolCallRequest
from tests.unit.agentic.test_native_turn import FakeNativeProvider, FakeStore


def make_executor(tmp_path, **runtime_options):
    store = FakeStore()
    tools = AgentToolset(
        ConversationWorkspace(tmp_path, "c1"), code_mode_active=True,
        public_tool_names=True, permission_mode="full_autonomy",
        run_subagent=lambda *_args, **_kwargs: ToolOutcome("succeeded", "ok", "ok", {}),
    )
    tools.set_allow_deferral(False)
    runtime = AgenticTurnRuntime(
        store=store, provider=FakeNativeProvider(), toolset=tools,
        limits=AgenticLimits(max_iterations=20, max_actions=20, context_window_tokens=1_000_000),
        **runtime_options,
    )
    executor = RuntimeToolExecutor(runtime, store.turn, allow_deferral=False, tool_search_dispatcher=True)
    return executor, tools, store


def dispatch(executor, tool, arguments=None):
    return executor.call_tool(ToolCallRequest(
        name="CallMcpTool", arguments={"server": "orin", "tool": tool, "arguments": arguments or {}},
    ))


def test_small_eager_core_and_searchable_native_catalog_without_external_mcp(tmp_path):
    executor, tools, _ = make_executor(tmp_path)
    try:
        specs = executor.list_tools()
        eager = {internal_name(s.name) for s in specs if s.always_load}
        assert {"read_file", "edit_file", "search_files", "run_command", "run_subagent", "call_mcp_tool", "search_mcp_tools"} <= eager
        assert eager <= ALWAYS_LOADED_CODE_TOOLS | {"call_mcp_tool"}
        assert not next(s for s in specs if internal_name(s.name) == "list_files").always_load
        result = executor.call_tool(ToolCallRequest("ToolSearch", {"query": "list files"}))
        assert not result.is_error
        payload = json.loads(result.text)
        assert any(t["name"] == "ListFiles" for t in payload["tools"])
        assert 'server="orin"' in payload["note"]
        assert tools._mcp_provider is None
        assert AntigravityCliAdapter.capabilities.tool_search_dispatcher
        assert not AntigravityCliAdapter.capabilities.tool_list_changed
    finally:
        executor.close()


def test_dispatch_preserves_read_state_edits_accounting_and_actual_tool_events(tmp_path):
    executor, tools, store = make_executor(tmp_path)
    path = tools.workspace.root / "probe.txt"
    path.write_text("before\n", encoding="utf-8")
    try:
        read = dispatch(executor, "Read", {"file_path": "probe.txt"})
        assert not read.is_error, read.text
        assert "before" in read.text
        edit = dispatch(executor, "Edit", {"file_path": "probe.txt", "old_string": "before", "new_string": "after"})
        assert not edit.is_error, edit.text
        assert path.read_text(encoding="utf-8") == "after\n"
        assert executor.action_count == 2
        serialized = json.dumps(store.steps, default=str)
        assert "read_file" in serialized and "edit_file" in serialized
        assert "call_mcp_tool" not in serialized
    finally:
        executor.close()


def test_dispatch_does_not_allow_blind_edit_or_withheld_target(tmp_path):
    executor, tools, _ = make_executor(tmp_path)
    path = tools.workspace.root / "probe.txt"
    path.write_text("before", encoding="utf-8")
    try:
        blind = dispatch(executor, "Edit", {"file_path": "probe.txt", "old_string": "before", "new_string": "after"})
        assert blind.is_error
        assert path.read_text(encoding="utf-8") == "before"
        executor.runtime.withheld_tools = frozenset({"read_file"})
        denied = dispatch(executor, "Read", {"file_path": "probe.txt"})
        assert denied.is_error
        assert executor.action_count == 1  # refused blind edit, not a second target execution
    finally:
        executor.close()


@pytest.mark.parametrize("target,args", [
    ("CallMcpTool", {}), ("mcp__external__write", {}),
    ("Read", "[]"), ("Read", "{invalid"),
])
def test_dispatch_rejects_recursive_external_and_malformed_envelopes(tmp_path, target, args):
    executor, _, _ = make_executor(tmp_path)
    try:
        result = executor.call_tool(ToolCallRequest(
            "CallMcpTool", {"server": "orin", "tool": target, "arguments": args},
        ))
        assert result.is_error
        assert executor.action_count == 0
    finally:
        executor.close()


def test_http_transport_preserves_eager_flags_and_dispatches_real_target(tmp_path):
    import httpx
    from agentos.providers.cli_tools_mcp import BackgroundTurnToolServer, TurnToolServer

    executor, tools, _ = make_executor(tmp_path)
    (tools.workspace.root / "probe.txt").write_text("HTTP_ORIN_OK", encoding="utf-8")
    server = BackgroundTurnToolServer.start(TurnToolServer(executor))
    try:
        headers = {"Authorization": f"Bearer {server.handle.token}"}
        listed = httpx.post(server.handle.url, headers=headers, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/list",
        }).json()["result"]["tools"]
        by_name = {item["name"]: item for item in listed}
        assert by_name["Read"]["_meta"]["antigravity/alwaysLoad"] is True
        assert by_name["CallMcpTool"]["_meta"]["antigravity/alwaysLoad"] is True
        assert by_name["ListFiles"]["_meta"]["antigravity/alwaysLoad"] is False
        result = httpx.post(server.handle.url, headers=headers, json={
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "CallMcpTool", "arguments": {
                "server": "orin", "tool": "Read", "arguments": {"file_path": "probe.txt"},
            }},
        }).json()["result"]
        assert not result["isError"]
        assert "HTTP_ORIN_OK" in result["content"][0]["text"]
    finally:
        server.close()
        executor.close()


def test_dispatch_respects_offered_tools_and_wrapper_restrictions(tmp_path):
    executor, _, _ = make_executor(tmp_path)
    try:
        executor.runtime.offered_tools = frozenset({"call_mcp_tool", "search_mcp_tools"})
        assert dispatch(executor, "Read", {"file_path": "probe.txt"}).is_error
        executor.runtime.offered_tools = None
        executor.runtime.withheld_tools = frozenset({"call_mcp_tool"})
        assert dispatch(executor, "ListFiles", {"path": "."}).is_error
        assert executor.action_count == 0
    finally:
        executor.close()


def test_dispatcher_is_available_when_prompt_cached_definitions_before_runner(tmp_path):
    executor, tools, _ = make_executor(tmp_path)
    executor.close()
    tools.set_native_tool_dispatcher(False)
    assert "call_mcp_tool" not in {d.name for d in tools.definitions()}
    runtime = executor.runtime
    executor = RuntimeToolExecutor(runtime, runtime.store.turn, allow_deferral=False, tool_search_dispatcher=True)
    try:
        assert "call_mcp_tool" in {internal_name(s.name) for s in executor.list_tools()}
        assert not dispatch(executor, "ListFiles", {"path": "."}).is_error
    finally:
        executor.close()
