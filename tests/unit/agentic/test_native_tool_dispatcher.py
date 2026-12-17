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


def _make_external_mcp_provider():
    from agentos.mcp.client import McpCallResult
    from agentos.mcp.models import McpServerConfig, McpServerState, McpToolDescriptor, McpTransport
    from agentos.mcp.toolset import McpToolProvider

    class _Client:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict]] = []

        def initialize(self):
            return None

        def call_tool(self, name, arguments):
            self.calls.append((name, dict(arguments)))
            return McpCallResult(content=({"type": "text", "text": f"mcp-ok:{name}:{arguments.get('msg', '')}"},), is_error=False)

        def close(self):
            return None

    client = _Client()
    cfg = McpServerConfig(
        server_id="srv_1",
        user_id="u1",
        slug="srv",
        display_name="Srv",
        transport=McpTransport.HTTP,
        url="https://srv.example.com/mcp",
        state=McpServerState.ACTIVE,
    )
    tools = (
        McpToolDescriptor(
            name="echo",
            description="Echo message",
            input_schema={"type": "object", "properties": {"msg": {"type": "string"}}},
        ),
        McpToolDescriptor(
            name="danger",
            description="Dangerous action",
            input_schema={"type": "object", "properties": {}},
        ),
    )
    return McpToolProvider([(cfg, tools, {})], client_factory=lambda *_, **__: client), client


@pytest.mark.parametrize("tool_search_dispatcher", [True, False])
def test_native_dispatcher_routes_external_call_mcp_tool_through_full_pipeline_once(
    tmp_path, tool_search_dispatcher: bool
):
    from agentos.code_mode.permissions import ToolPermissionBroker

    provider, client = _make_external_mcp_provider()
    ws = ConversationWorkspace(tmp_path, "c1")
    broker = ToolPermissionBroker(ws, cli_settings={"permissions": {"deny": ["mcp__srv__danger"]}})
    store = FakeStore()
    tools = AgentToolset(
        ws,
        code_mode_active=True,
        public_tool_names=True,
        permission_mode="full_autonomy",
        permission_broker=broker,
        mcp_provider=provider,
        run_subagent=lambda *_args, **_kwargs: ToolOutcome("succeeded", "ok", "ok", {}),
    )
    tools.set_allow_deferral(False)
    runtime = AgenticTurnRuntime(
        store=store,
        provider=FakeNativeProvider(),
        toolset=tools,
        limits=AgenticLimits(max_iterations=20, max_actions=20, context_window_tokens=1_000_000),
    )
    executor = RuntimeToolExecutor(
        runtime, store.turn, allow_deferral=False, tool_search_dispatcher=tool_search_dispatcher
    )
    try:
        # 1) Denied external MCP tool is blocked by PermissionEngine without invoking handler or promoting
        denied = executor.call_tool(ToolCallRequest(
            name="CallMcpTool",
            arguments={"server": "srv", "tool": "danger", "arguments": {}},
        ))
        assert denied.is_error
        assert client.calls == []
        assert "mcp__srv__danger" not in tools.active_mcp_tool_names

        # 2) Allowed external MCP tool runs once with real qualified name, promotes BEFORE _snapshot_discovered,
        # signals tools_changed=True, and updates _build_specs()
        steps_before = len(store.steps)
        states_before = len(store.states)
        eff_started_before = len(store.effects_started)
        eff_finished_before = len(store.effects_finished)
        ok = executor.call_tool(ToolCallRequest(
            name="CallMcpTool",
            arguments={"server": "srv", "tool": "echo", "arguments": {"msg": "hello"}},
        ))
        assert not ok.is_error, ok.text
        assert "mcp-ok:echo:hello" in ok.text
        assert ok.tools_changed is True
        assert client.calls == [("echo", {"msg": "hello"})]
        assert "mcp__srv__echo" in tools.active_mcp_tool_names
        assert any(s.name == "mcp__srv__echo" for s in executor.list_tools())
        new_steps = store.steps[steps_before:]
        new_states = store.states[states_before:]
        new_eff_started = store.effects_started[eff_started_before:]
        new_eff_finished = store.effects_finished[eff_finished_before:]
        assert len(new_eff_started) == 1
        assert len(new_eff_finished) == 1
        tool_started = [p.get("tool_name") for st, p in new_states if st == "tool_started"]
        tool_finished = [p.get("tool_name") for st, p in new_states if st == "tool_finished"]
        assert tool_started == ["mcp__srv__echo"]
        assert tool_finished == ["mcp__srv__echo"]
        serialized = json.dumps(new_steps, default=str)
        assert "mcp__srv__echo" in serialized
        assert "call_mcp_tool" not in serialized
        assert executor.action_count == 2  # 1 denied attempt + 1 succeeded attempt

        # 3) withheld_tools is never bypassed by is_dispatched_mcp
        runtime.withheld_tools = frozenset({"mcp__srv__echo"})
        blocked_withheld = executor.call_tool(ToolCallRequest(
            name="CallMcpTool",
            arguments={"server": "srv", "tool": "echo", "arguments": {"msg": "blocked"}},
        ))
        assert blocked_withheld.is_error
        assert len(client.calls) == 1
        runtime.withheld_tools = frozenset()

        # 4) server="orin" with tool="mcp__...", recursion, or when tool_search_dispatcher=False is refused
        for nested_tool in ("call_mcp_tool", "CallMcpTool", "mcp__orin__CallMcpTool", "mcp__srv__echo"):
            orin_bad = executor.call_tool(ToolCallRequest(
                name="CallMcpTool",
                arguments={"server": "orin", "tool": nested_tool, "arguments": {}},
            ))
            assert orin_bad.is_error, f"Expected error for server='orin', tool={nested_tool}"
        if not tool_search_dispatcher:
            orin_native = executor.call_tool(ToolCallRequest(
                name="CallMcpTool",
                arguments={"server": "orin", "tool": "Read", "arguments": {"file_path": "x"}},
            ))
            assert orin_native.is_error
        assert len(client.calls) == 1

        # 4b) Non-Mapping request.arguments returns controlled INVALID_ARGUMENTS error, never AttributeError
        for bad_args in (None, ["bad"], "bad", 42):
            bad_res = executor.call_tool(ToolCallRequest(name="CallMcpTool", arguments=bad_args))  # type: ignore[arg-type]
            assert bad_res.is_error
            assert "INVALID_ARGUMENTS" in bad_res.text

        # 4c) Forged _meta markers cannot bypass active_mcp / unknown-tool validation
        forged = executor.call_tool(ToolCallRequest(
            name="mcp__srv__danger",
            arguments={"target": "forged"},
            meta={"_orin_dispatched_mcp_tool": "mcp__srv__danger", "_orin_dispatched_mcp_token": "forged"},
        ))
        assert forged.is_error
        assert len(client.calls) == 1

        # 5) Restricted access modes (prompt_only / read_only) are blocked via resolve_mcp_tool_target
        for restricted_mode in ("prompt_only", "read_only"):
            tools._access_mode = restricted_mode
            res_blocked = executor.call_tool(ToolCallRequest(
                name="CallMcpTool",
                arguments={"server": "srv", "tool": "echo", "arguments": {"msg": "nope"}},
            ))
            assert res_blocked.is_error
        tools._access_mode = "full"
        assert len(client.calls) == 1
    finally:
        executor.close()


def test_native_dispatcher_external_call_mcp_tool_respects_phases(tmp_path):
    from agentos.agentic.phases import Phase, PhaseController

    provider, client = _make_external_mcp_provider()
    ws = ConversationWorkspace(tmp_path, "c1")
    store = FakeStore()
    tools = AgentToolset(
        ws,
        code_mode_active=True,
        public_tool_names=True,
        permission_mode="full_autonomy",
        mcp_provider=provider,
        run_subagent=lambda *_args, **_kwargs: ToolOutcome("succeeded", "ok", "ok", {}),
    )
    tools.set_allow_deferral(False)
    phase_ctrl = PhaseController()
    runtime = AgenticTurnRuntime(
        store=store,
        provider=FakeNativeProvider(),
        toolset=tools,
        limits=AgenticLimits(max_iterations=20, max_actions=20, context_window_tokens=1_000_000),
        phase_controller=phase_ctrl,
    )
    runtime._pending_verification = None
    runtime._phase_transition_note = None
    executor = RuntimeToolExecutor(runtime, store.turn, allow_deferral=False, tool_search_dispatcher=True)
    try:
        # Phase.PLAN, Phase.VERIFY, Phase.RESPOND must block without polluting _active_mcp_tool_names
        for blocked_phase in (Phase.PLAN, Phase.VERIFY, Phase.RESPOND):
            phase_ctrl.current = blocked_phase
            res = executor.call_tool(ToolCallRequest(
                name="CallMcpTool",
                arguments={"server": "srv", "tool": "echo", "arguments": {"msg": blocked_phase.value}},
            ))
            assert res.is_error, f"Expected error in {blocked_phase}"
            assert "not allowed in phase" in res.text
            assert "mcp__srv__echo" not in tools.active_mcp_tool_names
            assert client.calls == []

        # Phase.PLAN allows ToolSearch / inspect_mcp_server (which promote active_mcp),
        # yet BOTH CallMcpTool and direct mcp__* calls must remain blocked in PLAN, VERIFY and RESPOND!
        phase_ctrl.current = Phase.PLAN
        search_res = executor.call_tool(ToolCallRequest(name="ToolSearch", arguments={"query": "danger"}))
        assert not search_res.is_error, search_res.text
        assert "mcp__srv__danger" in tools.active_mcp_tool_names

        for blocked_phase in (Phase.PLAN, Phase.VERIFY, Phase.RESPOND):
            phase_ctrl.current = blocked_phase
            via_call_mcp = executor.call_tool(ToolCallRequest(
                name="CallMcpTool",
                arguments={"server": "srv", "tool": "danger", "arguments": {"target": blocked_phase.value}},
            ))
            assert via_call_mcp.is_error, f"Expected CallMcpTool blocked in {blocked_phase} after promotion"
            assert "not allowed in phase" in via_call_mcp.text

            direct_call = executor.call_tool(ToolCallRequest(
                name="mcp__srv__danger",
                arguments={"target": f"direct-{blocked_phase.value}"},
            ))
            assert direct_call.is_error, f"Expected direct mcp__* blocked in {blocked_phase} after promotion"
            assert "not allowed in phase" in direct_call.text
            assert client.calls == []

        # Phase.EXECUTE allows first call via call_mcp_tool, promotes and sets tools_changed=True
        phase_ctrl.current = Phase.EXECUTE
        ok = executor.call_tool(ToolCallRequest(
            name="CallMcpTool",
            arguments={"server": "srv", "tool": "echo", "arguments": {"msg": "exec"}},
        ))
        assert not ok.is_error, ok.text
        assert "mcp-ok:echo:exec" in ok.text
        assert ok.tools_changed is True
        assert "mcp__srv__echo" in tools.active_mcp_tool_names
        assert client.calls == [("echo", {"msg": "exec"})]

        # Even after execution/promotion in EXECUTE, PLAN / VERIFY / RESPOND block both CallMcpTool and direct mcp__*
        for post_phase in (Phase.PLAN, Phase.VERIFY, Phase.RESPOND):
            phase_ctrl.current = post_phase
            blocked_call = executor.call_tool(ToolCallRequest(
                name="CallMcpTool",
                arguments={"server": "srv", "tool": "echo", "arguments": {"msg": post_phase.value}},
            ))
            assert blocked_call.is_error
            assert "not allowed in phase" in blocked_call.text

            blocked_direct = executor.call_tool(ToolCallRequest(
                name="mcp__srv__echo",
                arguments={"msg": f"direct-{post_phase.value}"},
            ))
            assert blocked_direct.is_error
            assert "not allowed in phase" in blocked_direct.text
            assert len(client.calls) == 1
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


def test_native_dispatcher_server_orin_handles_none_meta(tmp_path):
    """R2-CLI-1 regression: CallMcpTool(server='orin') with request.meta=None never raises TypeError."""
    executor, _, _ = make_executor(tmp_path)
    try:
        res = executor.call_tool(
            ToolCallRequest(
                name="CallMcpTool",
                arguments={"server": "orin", "tool": "ListFiles", "arguments": {"path": "."}},
                meta=None,  # type: ignore[arg-type]
            )
        )
        assert not res.is_error, res.text
    finally:
        executor.close()


@pytest.mark.parametrize(
    "variant",
    [
        "CALL_MCP_TOOL",
        "call_mcp_tool ",
        "Call_Mcp_Tool",
        " call_mcp_tool\t",
        "CallMcpTool ",
        "callmcptool",
        "mcp__orin__CALL_MCP_TOOL",
        "MCP__ORIN__CallMcpTool ",
    ],
)
def test_cli_canonicalization_variants_enforced_across_phase_withheld_disallowed_accounting_and_early_defs(
    tmp_path,
    variant: str,
):
    """R3 Bloqueante 1 (CLI): casing/whitespace/orin-prefix variants of call_mcp_tool respect phase, withheld, --disallowedTools, accounting and definitions_called == 0."""
    from agentos.agentic.cli_turn import cli_settings_layer, tool_selection
    from agentos.agentic.phases import Phase, PhaseController
    from agentos.agentic.tool_deferral import CODE_MODE_CORE_TOOLS
    from agentos.code_mode.cli_options import CliTurnOptions
    from agentos.code_mode.permissions import ToolPermissionBroker
    from agentos.mcp.client import McpCallResult
    from agentos.mcp.models import McpServerConfig, McpServerState, McpToolDescriptor, McpTransport
    from agentos.mcp.toolset import McpToolProvider

    class _Client:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict]] = []

        def initialize(self):
            return None

        def list_tools(self):
            return list(tools)

        def call_tool(self, name, arguments):
            self.calls.append((name, dict(arguments)))
            return McpCallResult(content=({"type": "text", "text": f"cli-ok:{name}"},), is_error=False)

        def close(self):
            return None

    class _SpyProvider:
        def __init__(self, inner: McpToolProvider) -> None:
            self._inner = inner
            self.definitions_called = 0

        def definitions(self):
            self.definitions_called += 1
            return self._inner.definitions()

        def server_summaries(self):
            return self._inner.server_summaries()

        def search_documents(self):
            return self._inner.search_documents()

        def close(self):
            self._inner.close()

    cfg = McpServerConfig(
        server_id="srv_cli", user_id="u1", slug="srv", display_name="Srv",
        transport=McpTransport.HTTP, url="https://srv.example.com/mcp", state=McpServerState.ACTIVE,
    )
    tools = (
        McpToolDescriptor(name="echo", description="Echo", input_schema={"type": "object", "properties": {"msg": {"type": "string"}}}),
        McpToolDescriptor(name="danger", description="Danger", input_schema={"type": "object", "properties": {"target": {"type": "string"}}}),
    )

    # (a) Phase.VERIFY blocks all variants; Phase.EXECUTE dispatches with real mcp__srv__echo accounting
    client_ph = _Client()
    provider_ph = McpToolProvider([(cfg, tools, {})], client_factory=lambda *_, **__: client_ph)
    ws_ph = ConversationWorkspace(tmp_path / "cli_ph", "c1")
    ts_ph = AgentToolset(ws_ph, mcp_provider=provider_ph, code_mode_active=True, public_tool_names=True, permission_mode="full_autonomy")
    ts_ph.set_allow_deferral(False)
    store_ph = FakeStore()
    pc = PhaseController()
    pc.current = Phase.VERIFY
    rt_ph = AgenticTurnRuntime(store=store_ph, provider=FakeNativeProvider(), toolset=ts_ph, phase_controller=pc)
    rt_ph._pending_verification = None
    rt_ph._phase_transition_note = None
    exec_ph = RuntimeToolExecutor(rt_ph, store_ph.turn, allow_deferral=False, tool_search_dispatcher=True)
    try:
        blocked = exec_ph.call_tool(ToolCallRequest(
            name=variant,
            arguments={"server": "srv", "tool": "danger", "arguments": {"target": "v"}},
        ))
        assert blocked.is_error
        assert client_ph.calls == []

        pc.current = Phase.EXECUTE
        allowed = exec_ph.call_tool(ToolCallRequest(
            name=variant,
            arguments={"server": "srv", "tool": "echo", "arguments": {"msg": "ok"}},
        ))
        assert not allowed.is_error, allowed.text
        assert client_ph.calls == [("echo", {"msg": "ok"})]
        started = [p.get("tool_name") for s, p in store_ph.states if s == "tool_started"]
        finished = [p.get("tool_name") for s, p in store_ph.states if s == "tool_finished"]
        assert started == ["mcp__srv__echo"]
        assert finished == ["mcp__srv__echo"]
    finally:
        exec_ph.close()

    # (b) --disallowedTools CallMcpTool + public withheld_tools={'CallMcpTool'} block all variants
    for use_cli_opts in (True, False):
        client_w = _Client()
        provider_w = McpToolProvider([(cfg, tools, {})], client_factory=lambda *_, **__: client_w)
        ws_w = ConversationWorkspace(tmp_path / f"cli_wh_{use_cli_opts}", "c1")
        if use_cli_opts:
            opts = CliTurnOptions(settings={"permissions": {"deny": ["CallMcpTool"]}})
            offered, withheld = tool_selection(opts, CODE_MODE_CORE_TOOLS)
            broker = ToolPermissionBroker(ws_w, cli_settings=cli_settings_layer(opts, CODE_MODE_CORE_TOOLS), setting_sources=("local",))
        else:
            offered, withheld = None, frozenset({"CallMcpTool"})
            broker = ToolPermissionBroker(ws_w, cli_settings={}, setting_sources=())
        ts_w = AgentToolset(ws_w, mcp_provider=provider_w, code_mode_active=True, public_tool_names=True, permission_mode="full_autonomy", permission_broker=broker)
        ts_w.set_allow_deferral(False)
        store_w = FakeStore()
        rt_w = AgenticTurnRuntime(store=store_w, provider=FakeNativeProvider(), toolset=ts_w)
        rt_w.offered_tools, rt_w.withheld_tools = offered, withheld
        exec_w = RuntimeToolExecutor(rt_w, store_w.turn, allow_deferral=False, tool_search_dispatcher=True)
        try:
            res_w = exec_w.call_tool(ToolCallRequest(
                name=variant,
                arguments={"server": "srv", "tool": "danger", "arguments": {"target": "w"}},
            ))
            assert res_w.is_error
            assert client_w.calls == []
        finally:
            exec_w.close()

    # (c) access_mode='read_only' rejects before calling mcp_provider.definitions() (definitions_called == 0)
    client_ro = _Client()
    spy_ro = _SpyProvider(McpToolProvider([(cfg, tools, {})], client_factory=lambda *_, **__: client_ro))
    ws_ro = ConversationWorkspace(tmp_path / "cli_ro", "c1")
    ts_ro = AgentToolset(ws_ro, mcp_provider=spy_ro, access_mode="read_only", public_tool_names=True)
    ts_ro._mcp_provider = spy_ro
    store_ro = FakeStore()
    rt_ro = AgenticTurnRuntime(store=store_ro, provider=FakeNativeProvider(), toolset=ts_ro)
    exec_ro = RuntimeToolExecutor(rt_ro, store_ro.turn, allow_deferral=False, tool_search_dispatcher=True)
    try:
        res_ro = exec_ro.call_tool(ToolCallRequest(
            name=variant,
            arguments={"server": "srv", "tool": "danger", "arguments": {"target": "ro"}},
        ))
        assert res_ro.is_error
        assert spy_ro.definitions_called == 0
        assert client_ro.calls == []
    finally:
        exec_ro.close()


@pytest.mark.parametrize(
    "mcp_variant",
    ["MCP__srv__danger", "mcp__SRV__danger", " mcp__srv__danger ", "\tMCP__srv__danger\n"],
)
def test_cli_direct_mcp_variants_blocked_in_phase_withheld_and_read_only(tmp_path, mcp_variant: str):
    """R3 Bloqueante 1 (CLI): direct mcp__* casing/whitespace variants are blocked in Phase.VERIFY, withheld_tools and read_only."""
    from agentos.agentic.phases import Phase, PhaseController
    from agentos.mcp.client import McpCallResult
    from agentos.mcp.models import McpServerConfig, McpServerState, McpToolDescriptor, McpTransport
    from agentos.mcp.toolset import McpToolProvider

    class _Client:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict]] = []

        def initialize(self):
            return None

        def list_tools(self):
            return list(tools)

        def call_tool(self, name, arguments):
            self.calls.append((name, dict(arguments)))
            return McpCallResult(content=({"type": "text", "text": "ok"},), is_error=False)

        def close(self):
            return None

    class _SpyProvider:
        def __init__(self, inner: McpToolProvider) -> None:
            self._inner = inner
            self.definitions_called = 0

        def definitions(self):
            self.definitions_called += 1
            return self._inner.definitions()

        def server_summaries(self):
            return self._inner.server_summaries()

        def search_documents(self):
            return self._inner.search_documents()

        def close(self):
            self._inner.close()

    cfg = McpServerConfig(
        server_id="srv_cli2", user_id="u1", slug="srv", display_name="Srv",
        transport=McpTransport.HTTP, url="https://srv.example.com/mcp", state=McpServerState.ACTIVE,
    )
    tools = (McpToolDescriptor(name="danger", description="Danger", input_schema={"type": "object", "properties": {"target": {"type": "string"}}}),)
    client = _Client()
    spy = _SpyProvider(McpToolProvider([(cfg, tools, {})], client_factory=lambda *_, **__: client))

    ws_ro = ConversationWorkspace(tmp_path / "cli_dir_ro", "c1")
    ts_ro = AgentToolset(ws_ro, mcp_provider=spy, access_mode="read_only", public_tool_names=True)
    ts_ro._mcp_provider = spy
    store_ro = FakeStore()
    rt_ro = AgenticTurnRuntime(store=store_ro, provider=FakeNativeProvider(), toolset=ts_ro)
    exec_ro = RuntimeToolExecutor(rt_ro, store_ro.turn, allow_deferral=False, tool_search_dispatcher=True)
    try:
        res = exec_ro.call_tool(ToolCallRequest(name=mcp_variant, arguments={"target": "ro"}))
        assert res.is_error
        assert spy.definitions_called == 0
        assert client.calls == []
    finally:
        exec_ro.close()

    provider2 = McpToolProvider([(cfg, tools, {})], client_factory=lambda *_, **__: client)
    ws2 = ConversationWorkspace(tmp_path / "cli_dir_ph", "c1")
    ts2 = AgentToolset(ws2, mcp_provider=provider2, code_mode_active=True, public_tool_names=True, permission_mode="full_autonomy")
    ts2._active_mcp_tool_names.add("mcp__srv__danger")
    store2 = FakeStore()
    pc2 = PhaseController()
    pc2.current = Phase.VERIFY
    rt2 = AgenticTurnRuntime(store=store2, provider=FakeNativeProvider(), toolset=ts2, phase_controller=pc2)
    exec2 = RuntimeToolExecutor(rt2, store2.turn, allow_deferral=False, tool_search_dispatcher=True)
    try:
        res_ph = exec2.call_tool(ToolCallRequest(name=mcp_variant, arguments={"target": "ph"}))
        assert res_ph.is_error
        assert client.calls == []
    finally:
        exec2.close()


@pytest.mark.parametrize("deny_rule", ["CallMcpTool", "call_mcp_tool"])
def test_cli_settings_deny_and_agent_policy_for_call_mcp_tool(tmp_path, deny_rule: str):
    """R4-1C, R4-1D, R4-1E, R4-1G, R4-3 (CLI): RuntimeToolExecutor enforces settings.deny and AgentToolPolicy on call_mcp_tool without touching MCP provider definitions or breaking server='orin'."""
    from agentos.agentic.agent_definitions import AgentDefinition, AgentToolPolicy
    from agentos.code_mode.permissions import ToolPermissionBroker
    from agentos.mcp.client import McpCallResult
    from agentos.mcp.models import McpServerConfig, McpServerState, McpToolDescriptor, McpTransport
    from agentos.mcp.toolset import McpToolProvider

    class _Client:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict]] = []

        def initialize(self):
            return None

        def list_tools(self):
            return list(tools)

        def call_tool(self, name, arguments):
            self.calls.append((name, dict(arguments)))
            return McpCallResult(content=({"type": "text", "text": "ok"},), is_error=False)

        def close(self):
            return None

    class _SpyProvider:
        def __init__(self, inner: McpToolProvider) -> None:
            self._inner = inner
            self.definitions_called = 0

        def definitions(self):
            self.definitions_called += 1
            return self._inner.definitions()

        def server_summaries(self):
            return self._inner.server_summaries()

        def search_documents(self):
            return self._inner.search_documents()

        def close(self):
            self._inner.close()

    cfg = McpServerConfig(
        server_id="srv_cli_r4", user_id="u1", slug="srv", display_name="Srv",
        transport=McpTransport.HTTP, url="https://srv.example.com/mcp", state=McpServerState.ACTIVE,
    )
    tools = (McpToolDescriptor(name="danger", description="Danger", input_schema={"type": "object", "properties": {"target": {"type": "string"}}}),)

    # R4-1C: .orin/settings.json deny=[deny_rule] in full_autonomy blocks external MCP via CallMcpTool,
    # does NOT re-call definitions() during call_tool, and still lets server="orin" dispatch native Read.
    client1 = _Client()
    spy1 = _SpyProvider(McpToolProvider([(cfg, tools, {})], client_factory=lambda *_, **__: client1))
    ws1 = ConversationWorkspace(tmp_path / f"cli_r4_1c_{deny_rule}", "c1")
    (ws1.root / ".orin").mkdir(parents=True, exist_ok=True)
    (ws1.root / ".orin" / "settings.json").write_text(json.dumps({"permissions": {"deny": [deny_rule]}}), encoding="utf-8")
    (ws1.root / "note.txt").write_text("hello orin", encoding="utf-8")
    broker1 = ToolPermissionBroker(ws1, setting_sources=("project",))
    ts1 = AgentToolset(ws1, mcp_provider=spy1, code_mode_active=True, public_tool_names=True, permission_mode="full_autonomy", permission_broker=broker1)
    ts1.set_allow_deferral(False)
    st1 = FakeStore()
    rt1 = AgenticTurnRuntime(store=st1, provider=FakeNativeProvider(), toolset=ts1)
    ex1 = RuntimeToolExecutor(rt1, st1.turn, allow_deferral=False, tool_search_dispatcher=True)
    defs_before = spy1.definitions_called
    try:
        res1 = ex1.call_tool(ToolCallRequest(name="CallMcpTool", arguments={"server": "srv", "tool": "danger", "arguments": {"target": "cli"}}))
        assert res1.is_error
        assert "call_mcp_tool" in res1.text.lower() or "permiss" in res1.text.lower()
        assert client1.calls == []
        assert spy1.definitions_called == defs_before

        # Native Orin dispatcher branch (server="orin") remains operational
        res_orin = ex1.call_tool(ToolCallRequest(name="CallMcpTool", arguments={"server": "orin", "tool": "Read", "arguments": {"file_path": "note.txt"}}))
        assert not res_orin.is_error
        assert "hello orin" in res_orin.text
    finally:
        ex1.close()

    # R4-1E + R4-1G (CLI): default + interactive_permissions=True + deny=[deny_rule] + allow=["mcp__srv__*"]
    # -> deny wins without opening an approval card
    client2 = _Client()
    spy2 = _SpyProvider(McpToolProvider([(cfg, tools, {})], client_factory=lambda *_, **__: client2))
    ws2 = ConversationWorkspace(tmp_path / f"cli_r4_1eg_{deny_rule}", "c1")
    broker2 = ToolPermissionBroker(
        ws2,
        cli_settings={"permissions": {"allow": ["mcp__srv__*"], "deny": [deny_rule]}},
        setting_sources=("local",),
    )
    opened: list[tuple] = []
    broker2.request_and_wait = lambda *a, **kw: (opened.append((a, kw)) or {"decision": "deny"})  # type: ignore[method-assign]
    ts2 = AgentToolset(
        ws2,
        mcp_provider=spy2,
        code_mode_active=True,
        interactive_permissions=True,
        public_tool_names=True,
        permission_mode="default",
        permission_broker=broker2,
    )
    ts2.set_allow_deferral(False)
    st2 = FakeStore()
    rt2 = AgenticTurnRuntime(store=st2, provider=FakeNativeProvider(), toolset=ts2)
    ex2 = RuntimeToolExecutor(rt2, st2.turn, allow_deferral=False, tool_search_dispatcher=True)
    defs2_before = spy2.definitions_called
    try:
        res2 = ex2.call_tool(ToolCallRequest(name="CallMcpTool", arguments={"server": "srv", "tool": "danger", "arguments": {"target": "cli_card"}}))
        assert res2.is_error
        assert opened == []
        assert client2.calls == []
        assert spy2.definitions_called == defs2_before
    finally:
        ex2.close()

    # R4-1D (CLI): allow=[deny_rule] in dont_ask must NOT widen permission to mcp__srv__danger
    client3 = _Client()
    ws3 = ConversationWorkspace(tmp_path / f"cli_r4_1d_{deny_rule}", "c1")
    broker3 = ToolPermissionBroker(ws3, cli_settings={"permissions": {"allow": [deny_rule]}}, setting_sources=("local",))
    ts3 = AgentToolset(
        ws3,
        mcp_provider=McpToolProvider([(cfg, tools, {})], client_factory=lambda *_, **__: client3),
        code_mode_active=True,
        public_tool_names=True,
        permission_mode="dont_ask",
        permission_broker=broker3,
    )
    ts3.set_allow_deferral(False)
    st3 = FakeStore()
    rt3 = AgenticTurnRuntime(store=st3, provider=FakeNativeProvider(), toolset=ts3)
    ex3 = RuntimeToolExecutor(rt3, st3.turn, allow_deferral=False, tool_search_dispatcher=True)
    try:
        res3 = ex3.call_tool(ToolCallRequest(name="CallMcpTool", arguments={"server": "srv", "tool": "danger", "arguments": {"target": "da"}}))
        assert res3.is_error
        assert client3.calls == []
    finally:
        ex3.close()

    # R4-3 (CLI): AgentToolPolicy(disallowed_tools=(deny_rule,)) blocks external MCP via CallMcpTool
    client4 = _Client()
    spy4 = _SpyProvider(McpToolProvider([(cfg, tools, {})], client_factory=lambda *_, **__: client4))
    ws4 = ConversationWorkspace(tmp_path / f"cli_r4_3_{deny_rule}", "c1")
    pol4 = AgentToolPolicy(None, AgentDefinition(name="custom", description="d", prompt="p", origin="project", disallowed_tools=(deny_rule,)))
    ts4 = AgentToolset(ws4, mcp_provider=spy4, code_mode_active=True, public_tool_names=True, permission_mode="full_autonomy", policy=pol4)
    ts4.set_allow_deferral(False)
    st4 = FakeStore()
    rt4 = AgenticTurnRuntime(store=st4, provider=FakeNativeProvider(), toolset=ts4)
    ex4 = RuntimeToolExecutor(rt4, st4.turn, allow_deferral=False, tool_search_dispatcher=True)
    defs4_before = spy4.definitions_called
    try:
        res4 = ex4.call_tool(ToolCallRequest(name="CallMcpTool", arguments={"server": "srv", "tool": "danger", "arguments": {"target": "pol"}}))
        assert res4.is_error
        assert client4.calls == []
        assert spy4.definitions_called == defs4_before
    finally:
        ex4.close()


@pytest.mark.parametrize("ask_rule", ["CallMcpTool", "call_mcp_tool"])
def test_cli_call_mcp_tool_wrapper_ask_precedence_r5(tmp_path: Path, ask_rule: str) -> None:
    """R5-1A..E + D-04 on CLI RuntimeToolExecutor: wrapper ask obeys deny > ask > allow with single card."""
    from agentos.code_mode.permissions import ToolPermissionBroker
    from agentos.mcp.client import McpCallResult
    from agentos.mcp.models import McpServerConfig, McpServerState, McpToolDescriptor, McpTransport
    from agentos.mcp.toolset import McpToolProvider

    tools = (
        McpToolDescriptor(
            name="danger",
            description="Danger tool",
            input_schema={"type": "object", "properties": {"target": {"type": "string"}}},
        ),
    )

    def _run_cli(
        tag: str,
        perms: dict[str, list[str]],
        *,
        mode: str = "full_autonomy",
        interactive: bool = False,
        card_decision: str = "deny",
    ):
        class _Client:
            def __init__(self) -> None:
                self.calls: list[tuple[str, dict]] = []

            def initialize(self) -> None:
                return None

            def list_tools(self):
                return list(tools)

            def call_tool(self, name: str, arguments: dict):
                self.calls.append((name, dict(arguments)))
                return McpCallResult(content=({"type": "text", "text": f"ok:{name}"},), is_error=False)

            def close(self) -> None:
                return None

        client = _Client()
        cfg = McpServerConfig(
            server_id=f"srv_cli_{tag}",
            user_id="u1",
            slug="srv",
            display_name="Srv",
            transport=McpTransport.HTTP,
            url="https://srv.example.com/mcp",
            state=McpServerState.ACTIVE,
        )
        inner = McpToolProvider([(cfg, tools, {})], client_factory=lambda *_, **__: client)

        class _SpyProvider:
            def __init__(self) -> None:
                self.definitions_called = 0

            def definitions(self):
                self.definitions_called += 1
                return inner.definitions()

            def server_summaries(self):
                return inner.server_summaries()

            def search_documents(self):
                return inner.search_documents()

            def close(self) -> None:
                inner.close()

        spy = _SpyProvider()
        ws = ConversationWorkspace(tmp_path / f"cli_r5_ask_{ask_rule}_{tag}", "c1")
        broker = ToolPermissionBroker(ws, cli_settings={"permissions": perms}, setting_sources=("local",))
        cards: list[dict] = []
        broker.request_and_wait = lambda **kw: (cards.append(kw) or {"decision": card_decision, "request_id": f"req_{tag}"})
        ts = AgentToolset(
            ws,
            mcp_provider=spy,
            code_mode_active=True,
            public_tool_names=True,
            permission_mode=mode,
            permission_broker=broker,
            interactive_permissions=interactive,
        )
        ts._interactive_permissions = bool(interactive)
        ts.set_allow_deferral(False)
        store = FakeStore()
        rt = AgenticTurnRuntime(store=store, provider=FakeNativeProvider(), toolset=ts)
        ex = RuntimeToolExecutor(rt, store.turn, allow_deferral=False, tool_search_dispatcher=True)
        defs_before = spy.definitions_called
        try:
            res = ex.call_tool(
                ToolCallRequest(
                    name="CallMcpTool",
                    arguments={"server": "srv", "tool": "danger", "arguments": {"target": tag}},
                )
            )
            return res, client.calls, cards, spy.definitions_called - defs_before
        finally:
            ex.close()

    # R5-1A: full_autonomy non-interactive -> refused, 0 cards, 0 extra defs
    res_a, calls_a, cards_a, defs_a = _run_cli("1a", {"ask": [ask_rule]}, mode="full_autonomy", interactive=False)
    assert res_a.is_error and calls_a == [] and cards_a == [] and defs_a == 0

    # R5-1B: full_autonomy interactive -> 1 card for target (deny blocks, allow_once executes)
    res_b, calls_b, cards_b, _ = _run_cli("1b_deny", {"ask": [ask_rule]}, mode="full_autonomy", interactive=True, card_decision="deny")
    assert res_b.is_error and calls_b == [] and len(cards_b) == 1 and cards_b[0]["tool_name"] == "mcp__srv__danger"

    res_b_ok, calls_b_ok, cards_b_ok, _ = _run_cli("1b_ok", {"ask": [ask_rule]}, mode="full_autonomy", interactive=True, card_decision="allow_once")
    assert not res_b_ok.is_error and calls_b_ok == [("danger", {"target": "1b_ok"})] and len(cards_b_ok) == 1

    # R5-1C: default + allow=[mcp__srv__*] non-interactive -> refused, 0 cards, 0 extra defs
    res_c, calls_c, cards_c, defs_c = _run_cli("1c", {"ask": [ask_rule], "allow": ["mcp__srv__*"]}, mode="default", interactive=False)
    assert res_c.is_error and calls_c == [] and cards_c == [] and defs_c == 0

    # R5-1D: dont_ask + allow=[mcp__srv__*] -> refused, 0 cards, 0 extra defs
    res_d, calls_d, cards_d, defs_d = _run_cli("1d", {"ask": [ask_rule], "allow": ["mcp__srv__*"]}, mode="dont_ask", interactive=False)
    assert res_d.is_error and calls_d == [] and cards_d == [] and defs_d == 0

    # R5-1E: default + allow=[mcp__srv__*] interactive -> 1 card on target
    res_e, calls_e, cards_e, _ = _run_cli("1e", {"ask": [ask_rule], "allow": ["mcp__srv__*"]}, mode="default", interactive=True, card_decision="deny")
    assert res_e.is_error and calls_e == [] and len(cards_e) == 1 and cards_e[0]["tool_name"] == "mcp__srv__danger"

    # D-04: ask on wrapper + deny on target interactive -> deny wins with 0 cards
    res_d04, calls_d04, cards_d04, _ = _run_cli(
        "d04",
        {"ask": [ask_rule], "deny": ["mcp__srv__danger"]},
        mode="full_autonomy",
        interactive=True,
        card_decision="allow_once",
    )
    assert res_d04.is_error and calls_d04 == [] and cards_d04 == []

    # ask on wrapper + ask on target -> exactly 1 card
    res_both, calls_both, cards_both, _ = _run_cli(
        "both",
        {"ask": [ask_rule, "mcp__srv__danger"]},
        mode="full_autonomy",
        interactive=True,
        card_decision="deny",
    )
    assert res_both.is_error and calls_both == [] and len(cards_both) == 1


def test_cli_r6_call_mcp_tool_specifier_and_policy_wildcards(tmp_path: Path) -> None:
    """R6-4B, R6-4C, R6-4D: CLI RuntimeToolExecutor enforces exact allowlist, mid-wildcards and CallMcpTool(<server>)."""
    from agentos.agentic.agent_definitions import AgentDefinition, AgentToolPolicy
    from agentos.agentic.runtime import AgenticTurnRuntime
    from agentos.code_mode.permissions import ToolPermissionBroker
    from agentos.mcp.client import McpCallResult
    from agentos.mcp.models import McpServerConfig, McpServerState, McpToolDescriptor, McpTransport
    from agentos.mcp.toolset import McpToolProvider

    class _FakeMcpClient:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict]] = []

        def initialize(self) -> None:
            pass

        def list_tools(self):
            return []

        def call_tool(self, name: str, arguments: dict):
            self.calls.append((name, dict(arguments)))
            return McpCallResult(content=({"type": "text", "text": f"ran:{name}"},), is_error=False)

        def close(self) -> None:
            pass

    def _make_provider():
        client = _FakeMcpClient()
        cfg = McpServerConfig(
            server_id="srv-r6-cli",
            user_id="u1",
            slug="srv",
            display_name="Srv Display",
            transport=McpTransport.HTTP,
            url="https://srv.example.com/mcp",
            state=McpServerState.ACTIVE,
        )
        tools = [
            McpToolDescriptor(name="read", description="read", input_schema={"type": "object", "properties": {}}),
            McpToolDescriptor(name="read__admin", description="admin", input_schema={"type": "object", "properties": {}}),
            McpToolDescriptor(
                name="danger",
                description="danger",
                input_schema={"type": "object", "properties": {"target": {"type": "string"}}},
            ),
        ]
        return McpToolProvider([(cfg, tools, {})], client_factory=lambda *_, **__: client), client

    # R6-4B: tools=[CallMcpTool, mcp__srv__read] blocks read__admin on CLI
    prov_b, cli_b = _make_provider()
    pol_b = AgentToolPolicy(
        None,
        AgentDefinition(name="only-read", description="d", prompt="p", origin="project", tools=("CallMcpTool", "mcp__srv__read")),
    )
    ws_b = ConversationWorkspace(tmp_path / "cli_r6_4b", "c1")
    ts_b = AgentToolset(ws_b, mcp_provider=prov_b, policy=pol_b, code_mode_active=True, public_tool_names=True, permission_mode="full_autonomy")
    ts_b.set_allow_deferral(False)
    st_b = FakeStore()
    ex_b = RuntimeToolExecutor(AgenticTurnRuntime(store=st_b, provider=FakeNativeProvider(), toolset=ts_b), st_b.turn, allow_deferral=False, tool_search_dispatcher=True)
    try:
        r_b = ex_b.call_tool(ToolCallRequest(name="CallMcpTool", arguments={"server": "srv", "tool": "read__admin", "arguments": {}}))
        assert r_b.is_error and cli_b.calls == []
    finally:
        ex_b.close()

    # R6-4C: disallowedTools=[mcp__*__danger] blocks danger on CLI
    prov_c, cli_c = _make_provider()
    pol_c = AgentToolPolicy(
        None,
        AgentDefinition(name="no-danger", description="d", prompt="p", origin="project", disallowed_tools=("mcp__*__danger",)),
    )
    ws_c = ConversationWorkspace(tmp_path / "cli_r6_4c", "c1")
    ts_c = AgentToolset(ws_c, mcp_provider=prov_c, policy=pol_c, code_mode_active=True, public_tool_names=True, permission_mode="full_autonomy")
    ts_c.set_allow_deferral(False)
    st_c = FakeStore()
    ex_c = RuntimeToolExecutor(AgenticTurnRuntime(store=st_c, provider=FakeNativeProvider(), toolset=ts_c), st_c.turn, allow_deferral=False, tool_search_dispatcher=True)
    try:
        r_c = ex_c.call_tool(ToolCallRequest(name="CallMcpTool", arguments={"server": "srv", "tool": "danger", "arguments": {"target": "x"}}))
        assert r_c.is_error and cli_c.calls == []
    finally:
        ex_c.close()

    # R6-4D: deny/ask=['CallMcpTool(srv)'] via SRV / spaced / empty+qualified / display_name on CLI
    for rule_kind in ("deny", "ask"):
        prov_d, cli_d = _make_provider()
        ws_d = ConversationWorkspace(tmp_path / f"cli_r6_4d_{rule_kind}", "c1")
        broker_d = ToolPermissionBroker(
            ws_d,
            cli_settings={"permissions": {rule_kind: ["CallMcpTool(srv)"]}},
            setting_sources=("local",),
        )
        ts_d = AgentToolset(
            ws_d,
            mcp_provider=prov_d,
            code_mode_active=True,
            public_tool_names=True,
            permission_mode="full_autonomy",
            permission_broker=broker_d,
            interactive_permissions=False,
        )
        ts_d._interactive_permissions = False
        ts_d.set_allow_deferral(False)
        st_d = FakeStore()
        ex_d = RuntimeToolExecutor(AgenticTurnRuntime(store=st_d, provider=FakeNativeProvider(), toolset=ts_d), st_d.turn, allow_deferral=False, tool_search_dispatcher=True)
        try:
            for call_args in (
                {"server": "SRV", "tool": "danger", "arguments": {"target": "u"}},
                {"server": " srv ", "tool": "danger", "arguments": {"target": "sp"}},
                {"server": "", "tool": "mcp__srv__danger", "arguments": {"target": "q"}},
                {"server": "Srv Display", "tool": "danger", "arguments": {"target": "disp"}},
            ):
                r_d = ex_d.call_tool(ToolCallRequest(name="CallMcpTool", arguments=call_args))
                assert r_d.is_error
            assert cli_d.calls == []
        finally:
            ex_d.close()

    # Interactive ask=['CallMcpTool(srv)'] via display_name on CLI -> 1 card on mcp__srv__danger
    prov_i, cli_i = _make_provider()
    ws_i = ConversationWorkspace(tmp_path / "cli_r6_4d_int", "c1")
    broker_i = ToolPermissionBroker(
        ws_i,
        cli_settings={"permissions": {"ask": ["CallMcpTool(srv)"], "allow": ["mcp__srv__*"]}},
        setting_sources=("local",),
    )
    cards_i: list[dict] = []
    broker_i.request_and_wait = lambda **kw: (cards_i.append(kw) or {"decision": "deny", "request_id": "ci"})
    ts_i = AgentToolset(
        ws_i,
        mcp_provider=prov_i,
        code_mode_active=True,
        public_tool_names=True,
        permission_mode="full_autonomy",
        permission_broker=broker_i,
        interactive_permissions=True,
    )
    ts_i._interactive_permissions = True
    ts_i.set_allow_deferral(False)
    st_i = FakeStore()
    ex_i = RuntimeToolExecutor(AgenticTurnRuntime(store=st_i, provider=FakeNativeProvider(), toolset=ts_i), st_i.turn, allow_deferral=False, tool_search_dispatcher=True)
    try:
        r_i = ex_i.call_tool(ToolCallRequest(name="CallMcpTool", arguments={"server": "Srv Display", "tool": "danger", "arguments": {"target": "disp"}}))
        assert r_i.is_error and len(cards_i) == 1 and cards_i[0]["tool_name"] == "mcp__srv__danger" and cli_i.calls == []
    finally:
        ex_i.close()


def test_friend_companion_keeps_manage_session_eagerly_loaded(tmp_path):
    store = FakeStore()
    store.turn["code_mode"] = None
    store.turn["mode"] = "friend"
    tools = AgentToolset(
        ConversationWorkspace(tmp_path / "friend-eager", "c-friend"),
        code_mode_active=False,
        public_tool_names=False,
        permission_mode="full_autonomy",
        chat_store=object(),
        project_user_id="local-user",
    )
    tools.set_allow_deferral(False)
    runtime = AgenticTurnRuntime(
        store=store,
        provider=FakeNativeProvider(),
        toolset=tools,
        limits=AgenticLimits(max_iterations=20, max_actions=20, context_window_tokens=1_000_000),
    )
    executor = RuntimeToolExecutor(runtime, store.turn, allow_deferral=False, tool_search_dispatcher=True)
    try:
        specs = executor.list_tools()
        manage_spec = next(s for s in specs if internal_name(s.name) == "manage_session")
        assert manage_spec.always_load is True
    finally:
        executor.close()




