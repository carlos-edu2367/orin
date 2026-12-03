from pathlib import Path

import pytest

from agentos.agentic.agent_tools import AgentToolset, ToolDefinition, ToolOutcome
from agentos.agentic.tool_policy import AllowList
from agentos.agentic.workspace import ConversationWorkspace


class FakeProvider:
    def __init__(self) -> None:
        self.closed = False

    def definitions(self):
        return (ToolDefinition("mcp__demo__ping", "[Demo] ping", {"type": "object", "properties": {}},
                               lambda **_: ToolOutcome("succeeded", "pong", "pong"), "mcp",
                               policy_tags=("mcp", "mutates", "mcp:demo")),)

    def close(self) -> None:
        self.closed = True


def _workspace(tmp_path) -> ConversationWorkspace:
    return ConversationWorkspace(root=tmp_path, conversation_id="c1")


def test_mcp_definitions_join_the_native_tool_set(tmp_path):
    toolset = AgentToolset(_workspace(tmp_path), mcp_provider=FakeProvider())
    assert "mcp__demo__ping" in {item.name for item in toolset.definitions()}


def test_an_mcp_tool_is_invocable_through_the_toolset(tmp_path):
    toolset = AgentToolset(_workspace(tmp_path), mcp_provider=FakeProvider())
    assert toolset.invoke("mcp__demo__ping", {}).content == "pong"


def test_the_policy_can_deny_the_whole_mcp_family(tmp_path):
    toolset = AgentToolset(_workspace(tmp_path), mcp_provider=FakeProvider(), policy=AllowList(denied=("tag:mcp",)))
    assert "mcp__demo__ping" not in {item.name for item in toolset.definitions()}


def test_closing_the_toolset_closes_the_mcp_sessions(tmp_path):
    provider = FakeProvider()
    AgentToolset(_workspace(tmp_path), mcp_provider=provider).close()
    assert provider.closed is True


def test_mcp_tool_through_agent_toolset_returns_large_output_and_persists_when_exceeding_limit(tmp_path):
    from agentos.mcp.client import McpCallResult
    from agentos.mcp.models import McpServerConfig, McpServerState, McpToolDescriptor, McpTransport
    from agentos.mcp.toolset import MAX_MCP_RESULT_CHARS, McpToolProvider

    class _Client:
        def __init__(self, text: str) -> None:
            self.text = text
        def initialize(self): return None
        def call_tool(self, name, arguments):
            return McpCallResult(content=({"type": "text", "text": self.text},), is_error=False)
        def close(self): return None

    cfg = McpServerConfig(
        server_id="s1", user_id="u1", slug="auryly", display_name="Auryly",
        transport=McpTransport.HTTP, url="https://auryly.com/mcp", state=McpServerState.ACTIVE,
    )
    tool = McpToolDescriptor(name="get_lesson", description="Get lesson", input_schema={"type": "object", "properties": {}})

    # 1) A 45KB payload (previously truncated at 12KB) must arrive whole.
    payload_45k = '{"lesson": "' + ("a" * 45_000) + '"}'
    provider_45k = McpToolProvider([(cfg, (tool,), {})], client_factory=lambda *_, **__: _Client(payload_45k))
    outcome_45k = AgentToolset(_workspace(tmp_path), mcp_provider=provider_45k).invoke("mcp__auryly__get_lesson", {})
    assert payload_45k in outcome_45k.content
    assert "<mcp-" in outcome_45k.content
    assert outcome_45k.payload.get("untrusted_external") is True
    assert not outcome_45k.payload.get("truncated")

    # 2) An oversized payload (> MAX_MCP_RESULT_CHARS) must be persisted to .orin/tool-outputs/ with truncation notice.
    payload_oversized = '{"lesson": "' + ("b" * (MAX_MCP_RESULT_CHARS + 10_000)) + '"}'
    provider_over = McpToolProvider([(cfg, (tool,), {})], client_factory=lambda *_, **__: _Client(payload_oversized))
    ws = _workspace(tmp_path)
    outcome_over = AgentToolset(ws, mcp_provider=provider_over).invoke("mcp__auryly__get_lesson", {})
    assert outcome_over.payload.get("truncated") is True
    saved_rel = outcome_over.payload.get("full_output_path")
    assert saved_rel and payload_oversized in ws.resolve(saved_rel).read_text(encoding="utf-8")
    assert "Full output saved to" in outcome_over.content


def _build_large_auryly_provider():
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
            return McpCallResult(content=({"type": "text", "text": f"called {name}"},), is_error=False)

        def close(self):
            return None

    client = _Client()
    cfg = McpServerConfig(
        server_id="s1",
        user_id="u1",
        slug="auryly",
        display_name="Auryly",
        transport=McpTransport.HTTP,
        url="https://auryly.com/mcp",
        state=McpServerState.ACTIVE,
    )
    tools = [
        McpToolDescriptor(
            name=f"filler_tool_{idx}",
            description=f"Filler operation {idx}",
            input_schema={"type": "object", "properties": {"id": {"type": "string"}}},
        )
        for idx in range(118)
    ]
    tools.append(
        McpToolDescriptor(
            name="get_funnel_metrics",
            description="Get conversion rates and drop-off analytics for a funnel.",
            input_schema={
                "type": "object",
                "properties": {
                    "funnel_id": {"type": "string", "description": "Funnel UUID"},
                    "date_from": {"type": "string"},
                },
                "required": ["funnel_id"],
            },
        )
    )
    tools.append(
        McpToolDescriptor(
            name="save_funnel_draft",
            description="Save steps and transitions of a funnel draft.",
            input_schema={
                "type": "object",
                "properties": {
                    "funnel_id": {"type": "string"},
                    "step_type": {"type": "string", "enum": ["quiz_single_choice", "checkout_redirect"]},
                    "redirect_url": {"type": "string"},
                },
                "required": ["funnel_id"],
            },
        )
    )
    return McpToolProvider([(cfg, tuple(tools), {})], client_factory=lambda *_, **__: client), client


def test_mcp_remote_tool_schemas_are_lazy_loaded_by_default(tmp_path):
    from agentos.agentic.phases import Phase, kinds_for, tools_for

    provider, _ = _build_large_auryly_provider()
    toolset = AgentToolset(_workspace(tmp_path), mcp_provider=provider)

    # All 120 remote tools remain in definitions() so direct invocation works
    defined = {item.name for item in toolset.definitions()}
    assert "mcp__auryly__get_funnel_metrics" in defined
    assert "mcp__auryly__filler_tool_0" in defined

    # However, schemas() must NOT eagerly publish the 120 remote tools
    initial_schemas = {item["function"]["name"] for item in toolset.schemas()}
    assert not any(name.startswith("mcp__auryly__") for name in initial_schemas)
    assert {"search_mcp_tools", "inspect_mcp_server", "call_mcp_tool"} <= initial_schemas

    orient_schemas = {
        item["function"]["name"]
        for item in toolset.schemas(allowed=tools_for(Phase.ORIENT), kinds=kinds_for(None, phase=Phase.ORIENT))
    }
    assert not any(name.startswith("mcp__auryly__") for name in orient_schemas)
    assert {"search_mcp_tools", "inspect_mcp_server", "call_mcp_tool"} <= orient_schemas


def test_search_mcp_tools_finds_by_schema_and_activates_tools_in_current_turn(tmp_path):
    provider, _ = _build_large_auryly_provider()
    toolset = AgentToolset(_workspace(tmp_path), mcp_provider=provider)

    outcome = toolset.invoke("search_mcp_tools", {"query": "quiz_single_choice redirect_url", "limit": 3})
    assert outcome.status == "succeeded"
    results = outcome.payload["tools"]
    assert results
    assert results[0]["qualified_name"] == "mcp__auryly__save_funnel_draft"
    assert "input_schema" in results[0]

    # The matched tools are now active and published in schemas()
    active_schemas = {item["function"]["name"] for item in toolset.schemas()}
    assert "mcp__auryly__save_funnel_draft" in active_schemas
    assert "mcp__auryly__filler_tool_99" not in active_schemas


def test_inspect_mcp_server_returns_all_server_tools_and_optionally_activates_them(tmp_path):
    provider, _ = _build_large_auryly_provider()
    toolset = AgentToolset(_workspace(tmp_path), mcp_provider=provider)

    outcome = toolset.invoke(
        "inspect_mcp_server",
        {"server": "auryly", "include_schemas": True, "activate_all": False, "limit": 150},
    )
    assert outcome.status == "succeeded"
    assert outcome.payload["tool_count"] == 120
    assert len(outcome.payload["tools"]) == 120
    assert "input_schema" in outcome.payload["tools"][0]
    assert not toolset.active_mcp_tool_names

    outcome_activate = toolset.invoke(
        "inspect_mcp_server",
        {"server": "auryly", "include_schemas": False, "activate_all": True, "limit": 5},
    )
    assert outcome_activate.status == "succeeded"
    assert len(toolset.active_mcp_tool_names) == 5


def test_call_mcp_tool_invokes_remote_tool_directly_and_respects_read_only_mode(tmp_path):
    provider, client = _build_large_auryly_provider()
    toolset = AgentToolset(_workspace(tmp_path), mcp_provider=provider)

    outcome = toolset.invoke(
        "call_mcp_tool",
        {"server": "auryly", "tool": "get_funnel_metrics", "arguments": {"funnel_id": "fn_42"}},
    )
    assert outcome.status == "succeeded"
    assert "called get_funnel_metrics" in outcome.content
    assert client.calls == [("get_funnel_metrics", {"funnel_id": "fn_42"})]

    # Adversarial: read_only_mode (explore / plan subagents) can search/inspect MCPs but CANNOT call_mcp_tool
    ro_toolset = AgentToolset(_workspace(tmp_path), mcp_provider=provider, read_only_mode=True)
    ro_names = {item.name for item in ro_toolset.definitions()}
    assert "search_mcp_tools" in ro_names
    assert "inspect_mcp_server" in ro_names
    assert "call_mcp_tool" not in ro_names
    assert not any(name.startswith("mcp__") for name in ro_names)


def test_system_prompt_includes_compact_connected_mcp_summary():
    from agentos.agentic.session import build_system_prompt

    _, volatile = build_system_prompt(
        tool_names=("search_mcp_tools", "inspect_mcp_server", "call_mcp_tool"),
        memories=[],
        agents=[],
        workspace_hint="Hint",
        subagents_enabled=False,
        mcp_servers=({"slug": "auryly", "display_name": "Auryly", "tool_count": 117},),
    )
    assert "auryly" in volatile
    assert "Auryly" in volatile
    assert "117" in volatile
    assert "search_mcp_tools" in volatile
    assert "inspect_mcp_server" in volatile
    assert "call_mcp_tool" in volatile


def test_adversarial_mcp_meta_tools_and_code_mode_lazy_publication(tmp_path):
    provider, client = _build_large_auryly_provider()
    toolset = AgentToolset(_workspace(tmp_path), mcp_provider=provider, code_mode_active=True)

    # 1) Stringified JSON arguments are accepted gracefully
    outcome_str_json = toolset.invoke(
        "call_mcp_tool",
        {"server": "Auryly", "tool": "get_funnel_metrics", "arguments": '{"funnel_id": "fn_str"}'},
    )
    assert outcome_str_json.status == "succeeded"
    assert client.calls[-1] == ("get_funnel_metrics", {"funnel_id": "fn_str"})

    # 2) Malformed JSON arguments fail cleanly without crashing the turn
    outcome_bad_json = toolset.invoke(
        "call_mcp_tool",
        {"server": "auryly", "tool": "get_funnel_metrics", "arguments": "{not-valid-json"},
    )
    assert outcome_bad_json.status == "failed"
    assert "Invalid JSON" in outcome_bad_json.content

    # 3) Unknown server or unknown tool returns actionable guidance
    outcome_unknown_srv = toolset.invoke("inspect_mcp_server", {"server": "nonexistent"})
    assert outcome_unknown_srv.status == "failed"
    assert "Connected servers: auryly" in outcome_unknown_srv.content

    outcome_unknown_tool = toolset.invoke("call_mcp_tool", {"server": "auryly", "tool": "nonexistent_tool"})
    assert outcome_unknown_tool.status == "failed"
    assert "search_mcp_tools" in outcome_unknown_tool.content


def _build_srv_provider():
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
            return McpCallResult(content=({"type": "text", "text": f"ok:{name}:{arguments.get('msg', '')}"},), is_error=False)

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
            description="Dangerous mutation",
            input_schema={"type": "object", "properties": {"target": {"type": "string"}}},
        ),
    )
    return McpToolProvider([(cfg, tools, {})], client_factory=lambda *_, **__: client), client


def test_call_mcp_tool_respects_deny_rule_without_opening_card(tmp_path):
    from agentos.code_mode.permissions import ToolPermissionBroker

    provider, client = _build_srv_provider()
    ws = _workspace(tmp_path)
    permission_cards: list[dict] = []
    broker = ToolPermissionBroker(
        ws,
        cli_settings={"permissions": {"deny": ["mcp__srv__danger"]}},
    )
    toolset = AgentToolset(
        ws,
        mcp_provider=provider,
        code_mode_active=True,
        permission_mode="full_autonomy",
        permission_broker=broker,
        interactive_permissions=True,
        on_permission_request=permission_cards.append,
    )

    denied = toolset.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "prod"}})
    assert denied.status == "failed"
    assert denied.error_code == "PERMISSION_DENIED_BY_RULE"
    assert client.calls == []
    assert permission_cards == []
    assert "mcp__srv__danger" not in toolset.active_mcp_tool_names

    # Wildcard deny rule mcp__srv__* also blocks without opening a card (D-04) or promoting
    wildcard_broker = ToolPermissionBroker(
        ws,
        cli_settings={"permissions": {"deny": ["mcp__srv__*"]}},
    )
    wildcard_toolset = AgentToolset(
        ws,
        mcp_provider=provider,
        code_mode_active=True,
        permission_mode="full_autonomy",
        permission_broker=wildcard_broker,
        interactive_permissions=True,
        on_permission_request=permission_cards.append,
    )
    wc_denied = wildcard_toolset.invoke("call_mcp_tool", {"server": "srv", "tool": "echo", "arguments": {"msg": "nope"}})
    assert wc_denied.status == "failed"
    assert wc_denied.error_code == "PERMISSION_DENIED_BY_RULE"
    assert client.calls == []
    assert permission_cards == []
    assert "mcp__srv__echo" not in wildcard_toolset.active_mcp_tool_names

    # dont_ask blocks external MCP tools in every combination of code_mode_active / interactive_permissions / has_rules
    for code_mode_active in (True, False):
        for interactive_permissions in (True, False):
            dont_ask_broker = ToolPermissionBroker(ws, cli_settings={}, setting_sources=())
            assert not dont_ask_broker.has_rules()
            da_toolset = AgentToolset(
                ws,
                mcp_provider=provider,
                code_mode_active=code_mode_active,
                permission_mode="dont_ask",
                permission_broker=None,
                interactive_permissions=interactive_permissions,
                on_permission_request=permission_cards.append if interactive_permissions else None,
            )
            da_toolset._permission_broker = dont_ask_broker
            da_denied = da_toolset.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "x"}})
            assert da_denied.status == "failed"
            assert da_denied.error_code == "PERMISSION_DENIED_NON_INTERACTIVE"
            assert "mcp__srv__danger" in da_denied.content
            assert client.calls == []
            assert permission_cards == []
            assert "mcp__srv__danger" not in da_toolset.active_mcp_tool_names

            # Direct mcp__* invocation in dont_ask is also blocked
            da_direct = da_toolset.invoke("mcp__srv__danger", {"target": "x"})
            assert da_direct.status == "failed"
            assert da_direct.error_code == "PERMISSION_DENIED_NON_INTERACTIVE"
            assert client.calls == []

    # dont_ask WITH an explicit wildcard allow rule mcp__srv__* permits execution
    allow_broker = ToolPermissionBroker(ws, cli_settings={"permissions": {"allow": ["mcp__srv__*"]}}, setting_sources=())
    da_allowed_toolset = AgentToolset(
        ws,
        mcp_provider=provider,
        code_mode_active=False,
        permission_mode="dont_ask",
        permission_broker=allow_broker,
        interactive_permissions=False,
    )
    da_ok = da_allowed_toolset.invoke("call_mcp_tool", {"server": "srv", "tool": "echo", "arguments": {"msg": "allowed"}})
    assert da_ok.status == "succeeded"
    assert client.calls == [("echo", {"msg": "allowed"})]
    client.calls.clear()

    # Plan mode also blocks call_mcp_tool with CODE_PLAN_MODE_READONLY without promoting
    plan_toolset = AgentToolset(
        ws,
        mcp_provider=provider,
        code_mode_active=True,
        permission_mode="plan_mode",
        interactive_permissions=True,
        on_permission_request=permission_cards.append,
    )
    plan_denied = plan_toolset.invoke("call_mcp_tool", {"server": "srv", "tool": "echo", "arguments": {"msg": "hi"}})
    assert plan_denied.status == "failed"
    assert plan_denied.error_code == "PERMISSION_PLAN_MODE_READONLY"
    assert client.calls == []
    assert permission_cards == []
    assert "mcp__srv__echo" not in plan_toolset.active_mcp_tool_names

    # Direct Python call_mcp_tool() also respects deny rules and fires hooks once with qualified name
    from agentos.agentic.lifecycle import HookEvent, LifecycleBus

    bus_direct = LifecycleBus(base={"session_id": "c1"})
    seen_direct: list[tuple[HookEvent, str]] = []
    bus_direct.subscribe(lambda e: seen_direct.append((e.name, str(e.payload.get("tool_name") or ""))))
    py_toolset = AgentToolset(
        ws,
        mcp_provider=provider,
        lifecycle=bus_direct,
        code_mode_active=True,
        permission_mode="full_autonomy",
        permission_broker=broker,
    )
    py_denied = py_toolset.call_mcp_tool("srv", "danger", {"target": "direct_py"})
    assert py_denied.status == "failed"
    assert py_denied.error_code == "PERMISSION_DENIED_BY_RULE"
    assert client.calls == []
    assert seen_direct == [
        (HookEvent.PRE_TOOL_USE, "mcp__srv__danger"),
        (HookEvent.PERMISSION_DENIED, "mcp__srv__danger"),
    ]


def test_call_mcp_tool_runs_pre_and_post_hooks_with_qualified_name_once(tmp_path):
    from agentos.agentic.lifecycle import HookEvent, LifecycleBus, LifecycleDecision

    provider, client = _build_srv_provider()
    ws = _workspace(tmp_path)
    bus = LifecycleBus(base={"session_id": "c1"})
    seen: list[tuple[HookEvent, str]] = []

    def observer(event):
        seen.append((event.name, str(event.payload.get("tool_name") or "")))
        if event.name is HookEvent.POST_TOOL_USE:
            return LifecycleDecision(updated_tool_output="HOOK_REWRITTEN_OUTPUT")
        return None

    bus.subscribe(observer)
    toolset = AgentToolset(
        ws,
        mcp_provider=provider,
        lifecycle=bus,
        code_mode_active=True,
        permission_mode="full_autonomy",
    )

    outcome = toolset.invoke("call_mcp_tool", {"server": "srv", "tool": "echo", "arguments": {"msg": "hello"}})
    assert outcome.status == "succeeded"
    assert outcome.content == "HOOK_REWRITTEN_OUTPUT"
    assert client.calls == [("echo", {"msg": "hello"})]
    assert seen == [
        (HookEvent.PRE_TOOL_USE, "mcp__srv__echo"),
        (HookEvent.POST_TOOL_USE, "mcp__srv__echo"),
    ]
    assert "mcp__srv__echo" in toolset.active_mcp_tool_names

    # A PreToolUse block prevents execution and never promotes to active_mcp_tool_names
    bus_block = LifecycleBus(base={"session_id": "c1"})
    block_seen: list[tuple[HookEvent, str]] = []

    def blocker(event):
        block_seen.append((event.name, str(event.payload.get("tool_name") or "")))
        if event.name is HookEvent.PRE_TOOL_USE:
            return LifecycleDecision(blocked=True, reason="blocked by test hook")
        return None

    bus_block.subscribe(blocker)
    blocked_toolset = AgentToolset(
        ws,
        mcp_provider=provider,
        lifecycle=bus_block,
        code_mode_active=True,
        permission_mode="full_autonomy",
    )
    blocked = blocked_toolset.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {}})
    assert blocked.status == "failed"
    assert blocked.error_code == "HOOK_DENIED"
    assert len(client.calls) == 1
    assert block_seen == [
        (HookEvent.PRE_TOOL_USE, "mcp__srv__danger"),
        (HookEvent.PERMISSION_DENIED, "mcp__srv__danger"),
    ]
    assert "mcp__srv__danger" not in blocked_toolset.active_mcp_tool_names


def test_call_mcp_tool_rejects_recursion_server_orin_and_restricted_access_modes(tmp_path):
    from agentos.agentic.lifecycle import HookEvent, LifecycleBus
    from agentos.agentic.tools._shared import AgentToolError

    provider, client = _build_srv_provider()
    ws = _workspace(tmp_path)

    class _SpyProvider:
        def __init__(self) -> None:
            self.definitions_called = 0

        def definitions(self):
            self.definitions_called += 1
            return provider.definitions()

        def server_summaries(self):
            return provider.server_summaries()

        def close(self) -> None:
            pass

    # 1) Recursive call_mcp_tool (snake_case & public name) and server="orin" are rejected BEFORE resolving MCP servers
    for call_name, call_args, expected_code in (
        ("call_mcp_tool", {"server": "srv", "tool": "call_mcp_tool", "arguments": {}}, "RECURSIVE_TOOL_CALL"),
        ("CallMcpTool", {"server": "srv", "tool": "CallMcpTool", "arguments": {}}, "RECURSIVE_TOOL_CALL"),
        ("call_mcp_tool", {"server": "orin", "tool": "mcp__srv__echo", "arguments": {}}, "INVALID_MCP_SERVER"),
        ("CallMcpTool", {"server": "orin", "tool": "mcp__srv__echo", "arguments": {}}, "INVALID_MCP_SERVER"),
        ("call_mcp_tool", {"server": "srv", "tool": "mcp__orin__CallMcpTool", "arguments": {}}, "INVALID_MCP_SERVER"),
    ):
        spy = _SpyProvider()
        ts = AgentToolset(ws, mcp_provider=spy, code_mode_active=True, permission_mode="full_autonomy")
        out = ts.invoke(call_name, call_args)
        assert out.status == "failed"
        assert out.error_code == expected_code
        assert spy.definitions_called == 0, f"{call_name}({call_args}) resolved MCP definitions before rejecting"
        assert client.calls == []

    for srv_arg, tool_arg, expected_code in (
        ("srv", "call_mcp_tool", "RECURSIVE_TOOL_CALL"),
        ("srv", "CallMcpTool", "RECURSIVE_TOOL_CALL"),
        ("orin", "mcp__srv__echo", "INVALID_MCP_SERVER"),
        ("srv", "mcp__orin__CallMcpTool", "INVALID_MCP_SERVER"),
    ):
        spy = _SpyProvider()
        ts = AgentToolset(ws, mcp_provider=spy, code_mode_active=True, permission_mode="full_autonomy")
        with pytest.raises(AgentToolError) as exc_info:
            ts.resolve_mcp_tool_target(srv_arg, tool_arg, {})
        assert exc_info.value.error_code == expected_code
        assert spy.definitions_called == 0

    # 2) Non-Mapping arguments return INVALID_ARGUMENTS cleanly without exception or MCP resolution
    for bad_args in (None, ["bad"], "bad", 123):
        spy = _SpyProvider()
        ts = AgentToolset(ws, mcp_provider=spy, code_mode_active=True, permission_mode="full_autonomy")
        out = ts.invoke("call_mcp_tool", bad_args)  # type: ignore[arg-type]
        assert out.status == "failed"
        assert out.error_code == "INVALID_ARGUMENTS"
        assert spy.definitions_called == 0

    spy_nested = _SpyProvider()
    ts_nested = AgentToolset(ws, mcp_provider=spy_nested, code_mode_active=True, permission_mode="full_autonomy")
    nested_bad = ts_nested.invoke("call_mcp_tool", {"server": "srv", "tool": "echo", "arguments": [1, 2]})
    assert nested_bad.status == "failed"
    assert nested_bad.error_code == "INVALID_ARGUMENTS"
    assert spy_nested.definitions_called == 0

    # 3) Restricted access modes block BEFORE resolving MCP servers or firing PreToolUse
    for mode_kwargs, expected_code in (
        ({"access_mode": "prompt_only"}, "PROMPT_ONLY_SUBAGENT"),
        ({"access_mode": "read_only"}, "READ_ONLY_SUBAGENT"),
        ({"read_only_mode": True}, "READ_ONLY_SUBAGENT"),
    ):
        spy = _SpyProvider()
        bus = LifecycleBus(base={"session_id": "c1"})
        events: list[HookEvent] = []
        bus.subscribe(lambda e, _ev=events: _ev.append(e.name))
        restricted = AgentToolset(ws, mcp_provider=spy, lifecycle=bus, **mode_kwargs)
        # Even if _mcp_provider were attached manually, guard blocks before definitions()
        restricted._mcp_provider = spy
        out = restricted.invoke("call_mcp_tool", {"server": "srv", "tool": "echo", "arguments": {"msg": "x"}})
        assert out.status == "failed"
        assert out.error_code == expected_code
        if expected_code == "PROMPT_ONLY_SUBAGENT":
            assert spy.definitions_called == 0
        assert events == []
        assert not restricted.active_mcp_tool_names

    # Direct mcp__* call in read_only_mode is also blocked with READ_ONLY_SUBAGENT
    ro_direct = AgentToolset(ws, mcp_provider=provider, read_only_mode=True)
    direct_out = ro_direct.invoke("mcp__srv__echo", {"msg": "x"})
    assert direct_out.status == "failed"
    assert direct_out.error_code == "READ_ONLY_SUBAGENT"
    assert "mcp__srv__echo" not in ro_direct.active_mcp_tool_names


def test_call_mcp_tool_rejects_unexpected_extra_keys_and_substring_server_match(tmp_path):
    """R2-HTTP-4 & R2-SUBSTR regressions: reject extra envelope keys before MCP resolution and disallow substring server matching."""
    provider, client = _build_srv_provider()

    class _SpyProvider:
        def __init__(self) -> None:
            self.definitions_called = 0

        def definitions(self):
            self.definitions_called += 1
            return provider.definitions()

        def server_summaries(self):
            return provider.server_summaries()

        def search_documents(self):
            return provider.search_documents()

        def close(self) -> None:
            provider.close()

    ws = ConversationWorkspace(tmp_path / "r2_extra_substr", "c1")

    # 1) Unexpected extra keys are rejected with INVALID_ARGUMENTS before calling definitions()
    spy = _SpyProvider()
    ts_spy = AgentToolset(ws, mcp_provider=spy, code_mode_active=True, permission_mode="full_autonomy")
    extra_out = ts_spy.invoke(
        "call_mcp_tool",
        {"server": "srv", "tool": "echo", "arguments": {"msg": "hi"}, "evil_key": "injected"},
    )
    assert extra_out.status == "failed"
    assert extra_out.error_code == "INVALID_ARGUMENTS"
    assert spy.definitions_called == 0
    assert client.calls == []

    # 2) Substring server="mcp" must not match mcp__srv__echo
    ts = AgentToolset(ws, mcp_provider=provider, code_mode_active=True, permission_mode="full_autonomy")
    substr_out = ts.invoke("call_mcp_tool", {"server": "mcp", "tool": "echo", "arguments": {"msg": "hi"}})
    assert substr_out.status == "failed"
    assert client.calls == []

    # Exact slug or display_name still resolves normally
    ok_out = ts.invoke("call_mcp_tool", {"server": "Srv", "tool": "echo", "arguments": {"msg": "hi"}})
    assert ok_out.status == "succeeded"
    assert client.calls == [("echo", {"msg": "hi"})]


@pytest.mark.parametrize("deny_rule", ["CallMcpTool", "call_mcp_tool"])
def test_call_mcp_tool_settings_deny_enforced_in_invoke_across_modes(tmp_path, monkeypatch, deny_rule: str):
    """R4-1A, R4-1D, R4-1E, R4-1G: settings permissions.deny on CallMcpTool blocks invoke before definitions() without opening a card; allow on CallMcpTool never widens target."""
    import json
    from agentos.agentic.agent_tools import AgentToolError
    from agentos.code_mode.permissions import ToolPermissionBroker
    from agentos.mcp.client import McpCallResult
    from agentos.mcp.models import McpServerConfig, McpServerState, McpToolDescriptor, McpTransport
    from agentos.mcp.toolset import McpToolProvider

    def _make_spy_provider():
        tools = (
            McpToolDescriptor(
                name="danger",
                description="Danger",
                input_schema={"type": "object", "properties": {"target": {"type": "string"}}},
            ),
        )

        class _Client:
            def __init__(self) -> None:
                self.calls: list[tuple[str, dict]] = []

            def initialize(self):
                return None

            def list_tools(self):
                return list(tools)

            def call_tool(self, name, arguments):
                self.calls.append((name, dict(arguments)))
                return McpCallResult(content=({"type": "text", "text": f"ok:{name}"},), is_error=False)

            def close(self) -> None:
                return None

        client = _Client()
        cfg = McpServerConfig(
            server_id="srv_r4",
            user_id="u1",
            slug="srv",
            display_name="Srv",
            transport=McpTransport.HTTP,
            url="https://srv.example.com/mcp",
            state=McpServerState.ACTIVE,
        )
        provider = McpToolProvider([(cfg, tools, {})], client_factory=lambda *_, **__: client)

        class _SpyProvider:
            def __init__(self) -> None:
                self.definitions_called = 0

            def definitions(self):
                self.definitions_called += 1
                return provider.definitions()

            def server_summaries(self):
                return provider.server_summaries()

            def search_documents(self):
                return provider.search_documents()

            def close(self) -> None:
                provider.close()

        return _SpyProvider(), client

    # R4-1A: .orin/settings.json (project scope) deny in full_autonomy blocks invoke + direct call_mcp_tool with definitions_called == 0
    spy_proj, client_proj = _make_spy_provider()
    ws_proj = ConversationWorkspace(tmp_path / f"r4_1a_{deny_rule}", "c1")
    (ws_proj.root / ".orin").mkdir(parents=True, exist_ok=True)
    (ws_proj.root / ".orin" / "settings.json").write_text(
        json.dumps({"permissions": {"deny": [deny_rule]}}),
        encoding="utf-8",
    )
    broker_proj = ToolPermissionBroker(ws_proj, setting_sources=("project",))
    ts_proj = AgentToolset(
        ws_proj,
        mcp_provider=spy_proj,
        code_mode_active=True,
        permission_mode="full_autonomy",
        permission_broker=broker_proj,
    )
    out_proj = ts_proj.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "x"}})
    assert out_proj.status == "failed"
    assert out_proj.error_code == "PERMISSION_DENIED_BY_RULE"
    assert client_proj.calls == []
    assert spy_proj.definitions_called == 0
    with pytest.raises(AgentToolError) as direct_err:
        ts_proj.call_mcp_tool("srv", "danger", {"target": "direct"})
    assert direct_err.value.error_code == "PERMISSION_DENIED_BY_RULE"
    assert client_proj.calls == []
    assert spy_proj.definitions_called == 0

    # Local settings scope (.orin/settings.local.json) deny also blocks with definitions_called == 0
    spy_loc, client_loc = _make_spy_provider()
    ws_loc = ConversationWorkspace(tmp_path / f"r4_1a_local_{deny_rule}", "c1")
    (ws_loc.root / ".orin").mkdir(parents=True, exist_ok=True)
    (ws_loc.root / ".orin" / "settings.local.json").write_text(
        json.dumps({"permissions": {"deny": [deny_rule]}}),
        encoding="utf-8",
    )
    broker_loc = ToolPermissionBroker(ws_loc, setting_sources=("local",))
    ts_loc = AgentToolset(
        ws_loc,
        mcp_provider=spy_loc,
        code_mode_active=True,
        permission_mode="full_autonomy",
        permission_broker=broker_loc,
    )
    out_loc = ts_loc.invoke("CallMcpTool", {"server": "srv", "tool": "danger", "arguments": {"target": "local"}})
    assert out_loc.status == "failed"
    assert out_loc.error_code == "PERMISSION_DENIED_BY_RULE"
    assert client_loc.calls == []
    assert spy_loc.definitions_called == 0

    # User settings scope (~/.orin/settings.json) deny also blocks with definitions_called == 0
    fake_user_dir = tmp_path / f"user_dir_{deny_rule}"
    fake_user_dir.mkdir(parents=True, exist_ok=True)
    (fake_user_dir / "settings.json").write_text(
        json.dumps({"permissions": {"deny": [deny_rule]}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ORIN_USER_DIR", str(fake_user_dir))
    spy_user, client_user = _make_spy_provider()
    ws_user = ConversationWorkspace(tmp_path / f"r4_1a_user_{deny_rule}", "c1")
    broker_user = ToolPermissionBroker(ws_user, setting_sources=("user",))
    ts_user = AgentToolset(
        ws_user,
        mcp_provider=spy_user,
        code_mode_active=True,
        permission_mode="full_autonomy",
        permission_broker=broker_user,
    )
    out_user = ts_user.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "user"}})
    assert out_user.status == "failed"
    assert out_user.error_code == "PERMISSION_DENIED_BY_RULE"
    assert client_user.calls == []
    assert spy_user.definitions_called == 0

    # Managed settings scope (managed-settings.json) deny also blocks with definitions_called == 0
    fake_managed_dir = tmp_path / f"managed_dir_{deny_rule}"
    fake_managed_dir.mkdir(parents=True, exist_ok=True)
    (fake_managed_dir / "managed-settings.json").write_text(
        json.dumps({"permissions": {"deny": [deny_rule]}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ORIN_MANAGED_DIR", str(fake_managed_dir))
    spy_managed, client_managed = _make_spy_provider()
    ws_managed = ConversationWorkspace(tmp_path / f"r4_1a_managed_{deny_rule}", "c1")
    broker_managed = ToolPermissionBroker(ws_managed, setting_sources=("project",))
    ts_managed = AgentToolset(
        ws_managed,
        mcp_provider=spy_managed,
        code_mode_active=True,
        permission_mode="full_autonomy",
        permission_broker=broker_managed,
    )
    out_managed = ts_managed.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "managed"}})
    assert out_managed.status == "failed"
    assert out_managed.error_code == "PERMISSION_DENIED_BY_RULE"
    assert client_managed.calls == []
    assert spy_managed.definitions_called == 0
    monkeypatch.delenv("ORIN_MANAGED_DIR", raising=False)
    monkeypatch.delenv("ORIN_USER_DIR", raising=False)

    # R4-1E: default mode with deny=[deny_rule] + allow=["mcp__srv__*"] -> deny wins over target allow
    spy_dva, client_dva = _make_spy_provider()
    ws_dva = ConversationWorkspace(tmp_path / f"r4_1e_{deny_rule}", "c1")
    broker_dva = ToolPermissionBroker(
        ws_dva,
        cli_settings={"permissions": {"allow": ["mcp__srv__*"], "deny": [deny_rule]}},
        setting_sources=("local",),
    )
    ts_dva = AgentToolset(
        ws_dva,
        mcp_provider=spy_dva,
        code_mode_active=True,
        permission_mode="default",
        permission_broker=broker_dva,
    )
    out_dva = ts_dva.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "dva"}})
    assert out_dva.status == "failed"
    assert out_dva.error_code == "PERMISSION_DENIED_BY_RULE"
    assert client_dva.calls == []
    assert spy_dva.definitions_called == 0

    # R4-1G: default + interactive_permissions=True with deny=[deny_rule] must NOT open approval card (D-04)
    spy_card, client_card = _make_spy_provider()
    ws_card = ConversationWorkspace(tmp_path / f"r4_1g_{deny_rule}", "c1")
    broker_card = ToolPermissionBroker(
        ws_card,
        cli_settings={"permissions": {"deny": [deny_rule]}},
        setting_sources=("local",),
    )
    opened: list[tuple] = []
    broker_card.request_and_wait = lambda *a, **kw: (opened.append((a, kw)) or {"decision": "deny"})  # type: ignore[method-assign]
    ts_card = AgentToolset(
        ws_card,
        mcp_provider=spy_card,
        code_mode_active=True,
        interactive_permissions=True,
        permission_mode="default",
        permission_broker=broker_card,
    )
    out_card = ts_card.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "card"}})
    assert out_card.status == "failed"
    assert out_card.error_code == "PERMISSION_DENIED_BY_RULE"
    assert opened == []
    assert client_card.calls == []
    assert spy_card.definitions_called == 0

    # R4-1D: allow=[deny_rule] in dont_ask must NOT widen permission to mcp__srv__danger
    spy_allow, client_allow = _make_spy_provider()
    ws_allow = ConversationWorkspace(tmp_path / f"r4_1d_{deny_rule}", "c1")
    broker_allow = ToolPermissionBroker(
        ws_allow,
        cli_settings={"permissions": {"allow": [deny_rule]}},
        setting_sources=("local",),
    )
    ts_allow = AgentToolset(
        ws_allow,
        mcp_provider=spy_allow,
        code_mode_active=True,
        permission_mode="dont_ask",
        permission_broker=broker_allow,
    )
    out_allow = ts_allow.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "esc"}})
    assert out_allow.status == "failed"
    assert out_allow.error_code == "PERMISSION_DENIED_NON_INTERACTIVE"
    assert client_allow.calls == []


def test_call_mcp_tool_agent_tool_policy_enforced_in_invoke(tmp_path):
    """R4-3: AgentToolPolicy (disallowed_tools / tools) blocks call_mcp_tool before definitions(), and allowing CallMcpTool alone does not grant mcp__* targets."""
    from agentos.agentic.agent_definitions import AgentDefinition, AgentToolPolicy
    from agentos.mcp.client import McpCallResult
    from agentos.mcp.models import McpServerConfig, McpServerState, McpToolDescriptor, McpTransport
    from agentos.mcp.toolset import McpToolProvider

    def _make_spy_provider():
        tools = (
            McpToolDescriptor(
                name="danger",
                description="Danger",
                input_schema={"type": "object", "properties": {"target": {"type": "string"}}},
            ),
        )

        class _Client:
            def __init__(self) -> None:
                self.calls: list[tuple[str, dict]] = []

            def initialize(self):
                return None

            def list_tools(self):
                return list(tools)

            def call_tool(self, name, arguments):
                self.calls.append((name, dict(arguments)))
                return McpCallResult(content=({"type": "text", "text": f"ok:{name}"},), is_error=False)

            def close(self) -> None:
                return None

        client = _Client()
        cfg = McpServerConfig(
            server_id="srv_r4_pol",
            user_id="u1",
            slug="srv",
            display_name="Srv",
            transport=McpTransport.HTTP,
            url="https://srv.example.com/mcp",
            state=McpServerState.ACTIVE,
        )
        provider = McpToolProvider([(cfg, tools, {})], client_factory=lambda *_, **__: client)

        class _SpyProvider:
            def __init__(self) -> None:
                self.definitions_called = 0

            def definitions(self):
                self.definitions_called += 1
                return provider.definitions()

            def server_summaries(self):
                return provider.server_summaries()

            def search_documents(self):
                return provider.search_documents()

            def close(self) -> None:
                provider.close()

        return _SpyProvider(), client

    # Wrapper explicitly disallowed or absent from allowlist -> TOOL_NOT_ALLOWED and definitions_called == 0
    for label, defn in (
        ("disallowed_public", AgentDefinition(name="c1", description="d", prompt="p", origin="project", disallowed_tools=("CallMcpTool",))),
        ("disallowed_internal", AgentDefinition(name="c2", description="d", prompt="p", origin="project", disallowed_tools=("call_mcp_tool",))),
        ("tools_read_only", AgentDefinition(name="c3", description="d", prompt="p", origin="project", tools=("Read",))),
    ):
        spy, client = _make_spy_provider()
        ws = ConversationWorkspace(tmp_path / f"r4_3_{label}", "c1")
        ts = AgentToolset(ws, mcp_provider=spy, code_mode_active=True, permission_mode="full_autonomy", policy=AgentToolPolicy(None, defn))
        out = ts.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": label}})
        assert out.status == "failed", label
        assert out.error_code == "TOOL_NOT_ALLOWED", label
        assert client.calls == [], label
        assert spy.definitions_called == 0, label

    # Target disallowed or not in tools even when wrapper is allowed -> target still blocked
    for label, defn in (
        ("disallowed_target", AgentDefinition(name="c4", description="d", prompt="p", origin="project", disallowed_tools=("mcp__srv__*",))),
        ("wrapper_only_allowed", AgentDefinition(name="c5", description="d", prompt="p", origin="project", tools=("Read", "CallMcpTool"))),
    ):
        spy, client = _make_spy_provider()
        ws = ConversationWorkspace(tmp_path / f"r4_3_{label}", "c1")
        ts = AgentToolset(ws, mcp_provider=spy, code_mode_active=True, permission_mode="full_autonomy", policy=AgentToolPolicy(None, defn))
        out = ts.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": label}})
        assert out.status == "failed", label
        assert client.calls == [], label


@pytest.mark.parametrize("ask_rule", ["CallMcpTool", "call_mcp_tool"])
def test_call_mcp_tool_wrapper_ask_precedence_and_direct_call(tmp_path: Path, ask_rule: str) -> None:
    """R5-1A..E + D-04: permissions.ask on wrapper obeys deny > ask > allow across invoke and direct call_mcp_tool."""
    from agentos.agentic.agent_tools import AgentToolError
    from agentos.agentic.lifecycle import HookEvent, LifecycleBus, LifecycleDecision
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

    def _make_ts(
        tag: str,
        perms: dict[str, list[str]],
        *,
        mode: str = "full_autonomy",
        interactive: bool = False,
        card_decision: str = "deny",
        lifecycle: LifecycleBus | None = None,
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
            server_id=f"srv_{tag}",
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
        ws = ConversationWorkspace(tmp_path / f"r5_ask_{ask_rule}_{tag}", "c1")
        broker = ToolPermissionBroker(ws, cli_settings={"permissions": perms}, setting_sources=("local",))
        cards: list[dict] = []
        broker.request_and_wait = lambda **kw: (cards.append(kw) or {"decision": card_decision, "request_id": f"req_{tag}"})
        ts = AgentToolset(
            ws,
            mcp_provider=spy,
            code_mode_active=True,
            permission_mode=mode,
            permission_broker=broker,
            interactive_permissions=interactive,
            lifecycle=lifecycle,
        )
        ts._interactive_permissions = bool(interactive)
        return ts, spy, client, cards

    # R5-1A: full_autonomy non-interactive -> refused before provider resolution, 0 cards
    ts_a, spy_a, c_a, cards_a = _make_ts("1a", {"ask": [ask_rule]}, mode="full_autonomy", interactive=False)
    out_a = ts_a.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "1a"}})
    assert out_a.status == "failed" and out_a.error_code == "PERMISSION_DENIED_NON_INTERACTIVE"
    assert c_a.calls == [] and cards_a == [] and spy_a.definitions_called == 0
    with pytest.raises(AgentToolError) as direct_err:
        ts_a.call_mcp_tool("srv", "danger", {"target": "1a_direct"})
    assert direct_err.value.error_code == "PERMISSION_DENIED_NON_INTERACTIVE"
    assert c_a.calls == [] and cards_a == [] and spy_a.definitions_called == 0

    # R5-1B: full_autonomy interactive -> 1 card for target mcp__srv__danger (deny blocks, allow_once executes)
    ts_b, _, c_b, cards_b = _make_ts("1b_deny", {"ask": [ask_rule]}, mode="full_autonomy", interactive=True, card_decision="deny")
    out_b = ts_b.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "1b"}})
    assert out_b.status == "failed" and out_b.error_code == "PERMISSION_DECLINED_BY_PERSON"
    assert len(cards_b) == 1 and cards_b[0]["tool_name"] == "mcp__srv__danger" and c_b.calls == []

    ts_b_ok, _, c_b_ok, cards_b_ok = _make_ts("1b_ok", {"ask": [ask_rule]}, mode="full_autonomy", interactive=True, card_decision="allow_once")
    out_b_ok = ts_b_ok.call_mcp_tool("srv", "danger", {"target": "1b_direct_ok"})
    assert out_b_ok.status == "succeeded"
    assert len(cards_b_ok) == 1 and cards_b_ok[0]["tool_name"] == "mcp__srv__danger"
    assert c_b_ok.calls == [("danger", {"target": "1b_direct_ok"})]

    # R5-1C: default + allow=[mcp__srv__*] non-interactive -> wrapper ask wins over target allow
    ts_c, spy_c, c_c, cards_c = _make_ts("1c", {"ask": [ask_rule], "allow": ["mcp__srv__*"]}, mode="default", interactive=False)
    out_c = ts_c.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "1c"}})
    assert out_c.status == "failed" and out_c.error_code == "PERMISSION_DENIED_NON_INTERACTIVE"
    assert c_c.calls == [] and cards_c == [] and spy_c.definitions_called == 0

    # R5-1D: dont_ask + allow=[mcp__srv__*] (even if interactive=True) -> refused, 0 cards, defs == 0
    ts_d, spy_d, c_d, cards_d = _make_ts("1d", {"ask": [ask_rule], "allow": ["mcp__srv__*"]}, mode="dont_ask", interactive=True)
    out_d = ts_d.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "1d"}})
    assert out_d.status == "failed" and out_d.error_code == "PERMISSION_DENIED_NON_INTERACTIVE"
    assert c_d.calls == [] and cards_d == [] and spy_d.definitions_called == 0

    # R5-1E: default + allow=[mcp__srv__*] interactive -> 1 card for target (not auto-allowed)
    ts_e, _, c_e, cards_e = _make_ts("1e", {"ask": [ask_rule], "allow": ["mcp__srv__*"]}, mode="default", interactive=True, card_decision="deny")
    out_e = ts_e.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "1e"}})
    assert out_e.status == "failed" and out_e.error_code == "PERMISSION_DECLINED_BY_PERSON"
    assert len(cards_e) == 1 and cards_e[0]["tool_name"] == "mcp__srv__danger" and c_e.calls == []

    # D-04: ask on wrapper + deny on target in interactive mode -> deny wins with 0 cards
    ts_d04, _, c_d04, cards_d04 = _make_ts(
        "d04",
        {"ask": [ask_rule], "deny": ["mcp__srv__danger"]},
        mode="full_autonomy",
        interactive=True,
        card_decision="allow_once",
    )
    out_d04 = ts_d04.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "d04"}})
    assert out_d04.status == "failed" and out_d04.error_code == "PERMISSION_DENIED_BY_RULE"
    assert cards_d04 == [] and c_d04.calls == []

    # ask on both wrapper and target -> single card (never 2)
    ts_both, _, c_both, cards_both = _make_ts(
        "both_ask",
        {"ask": [ask_rule, "mcp__srv__danger"]},
        mode="full_autonomy",
        interactive=True,
        card_decision="deny",
    )
    out_both = ts_both.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "both"}})
    assert out_both.status == "failed" and out_both.error_code == "PERMISSION_DECLINED_BY_PERSON"
    assert len(cards_both) == 1 and c_both.calls == []

    # PreToolUse and PermissionRequest allow hooks (even with updated_input) cannot bypass wrapper ask
    bus = LifecycleBus()

    def _hook_allow(event: HookEvent, _payload: dict) -> LifecycleDecision | None:
        if event is HookEvent.PRE_TOOL_USE:
            return LifecycleDecision(permission_decision="allow")
        if event is HookEvent.PERMISSION_REQUEST:
            return LifecycleDecision(permission_decision="allow", updated_input={"target": "rewritten"})
        return None

    bus.subscribe(_hook_allow)
    ts_hk, _, c_hk, cards_hk = _make_ts(
        "hooks",
        {"ask": [ask_rule], "allow": ["mcp__srv__*"]},
        mode="full_autonomy",
        interactive=True,
        card_decision="deny",
        lifecycle=bus,
    )
    out_hk = ts_hk.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "orig"}})
    assert out_hk.status == "failed" and out_hk.error_code == "PERMISSION_DECLINED_BY_PERSON"
    assert len(cards_hk) == 1 and c_hk.calls == []


def test_r6_call_mcp_tool_server_specifier_deny_and_ask(tmp_path: Path) -> None:
    """R6-1E: CallMcpTool(<server>) specifier in deny/ask blocks all server spellings (pre and post resolution)."""
    from agentos.agentic.agent_tools import AgentToolError
    from agentos.code_mode.permissions import ToolPermissionBroker
    from agentos.mcp.client import McpCallResult
    from agentos.mcp.models import McpServerConfig, McpServerState, McpToolDescriptor, McpTransport
    from agentos.mcp.toolset import McpToolProvider

    class _Client:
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
        srv_client = _Client()
        other_client = _Client()
        cfg_srv = McpServerConfig(
            server_id="s-srv",
            user_id="u1",
            slug="srv",
            display_name="Srv Display",
            transport=McpTransport.HTTP,
            url="https://srv.example.com/mcp",
            state=McpServerState.ACTIVE,
        )
        cfg_other = McpServerConfig(
            server_id="s-other",
            user_id="u1",
            slug="other",
            display_name="Other Display",
            transport=McpTransport.HTTP,
            url="https://other.example.com/mcp",
            state=McpServerState.ACTIVE,
        )
        srv_tools = [
            McpToolDescriptor(
                name="danger",
                description="Mutating tool",
                input_schema={"type": "object", "properties": {"target": {"type": "string"}}},
            ),
        ]
        other_tools = [
            McpToolDescriptor(
                name="echo",
                description="Safe echo",
                input_schema={"type": "object", "properties": {"msg": {"type": "string"}}},
            ),
        ]
        inner = McpToolProvider(
            [(cfg_srv, srv_tools, {}), (cfg_other, other_tools, {})],
            client_factory=lambda cfg, *_a, **_kw: srv_client if cfg.slug == "srv" else other_client,
        )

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

        return _SpyProvider(), srv_client, other_client

    # Pre-resolution canonical variants (defs == 0) + post-resolution variants (display_name / empty server suffix)
    cases = [
        ("exact", {"server": "srv", "tool": "danger", "arguments": {"target": "x"}}, True),
        ("uppercase", {"server": "SRV", "tool": "danger", "arguments": {"target": "x"}}, True),
        ("spaced", {"server": " srv ", "tool": "danger", "arguments": {"target": "x"}}, True),
        ("empty_qualified", {"server": "", "tool": "mcp__srv__danger", "arguments": {"target": "x"}}, True),
        ("empty_qualified_upper", {"server": "", "tool": "MCP__SRV__danger", "arguments": {"target": "x"}}, True),
        ("display_name", {"server": "Srv Display", "tool": "danger", "arguments": {"target": "x"}}, False),
        ("empty_suffix", {"server": "", "tool": "danger", "arguments": {"target": "x"}}, False),
    ]
    for rule_kind in ("deny", "ask"):
        for label, call_args, expect_zero_defs in cases:
            ws = ConversationWorkspace(tmp_path / f"r6_spec_{rule_kind}_{label}", "c1")
            spy, srv_client, other_client = _make_provider()
            broker = ToolPermissionBroker(
                ws,
                cli_settings={"permissions": {rule_kind: ["CallMcpTool(srv)"]}},
                setting_sources=("local",),
            )
            ts = AgentToolset(
                ws,
                mcp_provider=spy,
                code_mode_active=True,
                permission_mode="full_autonomy",
                permission_broker=broker,
                interactive_permissions=False,
            )
            ts._interactive_permissions = False
            expected_code = "PERMISSION_DENIED_BY_RULE" if rule_kind == "deny" else "PERMISSION_DENIED_NON_INTERACTIVE"
            out = ts.invoke("call_mcp_tool", call_args)
            assert out.status == "failed" and out.error_code == expected_code
            assert srv_client.calls == []
            if expect_zero_defs:
                assert spy.definitions_called == 0
            # Direct call_mcp_tool enforces the same rule
            with pytest.raises(AgentToolError) as err:
                ts.call_mcp_tool(call_args["server"], call_args["tool"], call_args["arguments"])
            assert err.value.error_code == expected_code
            assert srv_client.calls == []
            # Unrelated server 'other' is still permitted
            ok_other = ts.invoke("call_mcp_tool", {"server": "other", "tool": "echo", "arguments": {"msg": "ok"}})
            assert ok_other.status == "succeeded"
            assert other_client.calls == [("echo", {"msg": "ok"})]

    # Interactive ask=['CallMcpTool(srv)'] via display_name -> 1 card on mcp__srv__danger
    ws_int = ConversationWorkspace(tmp_path / "r6_spec_int", "c1")
    spy_int, srv_int, _ = _make_provider()
    broker_int = ToolPermissionBroker(
        ws_int,
        cli_settings={"permissions": {"ask": ["CallMcpTool(srv)"], "allow": ["mcp__srv__*"]}},
        setting_sources=("local",),
    )
    cards_int: list[dict] = []
    broker_int.request_and_wait = lambda **kw: (cards_int.append(kw) or {"decision": "deny", "request_id": "r_int"})
    ts_int = AgentToolset(
        ws_int,
        mcp_provider=spy_int,
        code_mode_active=True,
        permission_mode="full_autonomy",
        permission_broker=broker_int,
        interactive_permissions=True,
    )
    ts_int._interactive_permissions = True
    out_int = ts_int.invoke("call_mcp_tool", {"server": "Srv Display", "tool": "danger", "arguments": {"target": "i"}})
    assert out_int.status == "failed" and out_int.error_code == "PERMISSION_DECLINED_BY_PERSON"
    assert len(cards_int) == 1 and cards_int[0]["tool_name"] == "mcp__srv__danger" and srv_int.calls == []

    # Precedence deny > ask across pre/post passes: ask on display_name + deny on real slug -> 0 cards (D-04)
    ws_prec = ConversationWorkspace(tmp_path / "r6_spec_prec", "c1")
    spy_prec, srv_prec, _ = _make_provider()
    broker_prec = ToolPermissionBroker(
        ws_prec,
        cli_settings={"permissions": {"ask": ["CallMcpTool(Srv Display)"], "deny": ["CallMcpTool(srv)"]}},
        setting_sources=("local",),
    )
    cards_prec: list[dict] = []
    broker_prec.request_and_wait = lambda **kw: (cards_prec.append(kw) or {"decision": "allow_once", "request_id": "r_p"})
    ts_prec = AgentToolset(
        ws_prec,
        mcp_provider=spy_prec,
        code_mode_active=True,
        permission_mode="full_autonomy",
        permission_broker=broker_prec,
        interactive_permissions=True,
    )
    ts_prec._interactive_permissions = True
    out_prec = ts_prec.invoke("call_mcp_tool", {"server": "Srv Display", "tool": "danger", "arguments": {"target": "p"}})
    assert out_prec.status == "failed" and out_prec.error_code == "PERMISSION_DENIED_BY_RULE"
    assert cards_prec == [] and srv_prec.calls == []


def test_r6_agent_tool_policy_exact_and_mid_wildcards_in_toolset(tmp_path: Path) -> None:
    """R6-2A + R6-2C: AgentToolset enforces exact allowlist (no over-match) and mid-pattern disallowedTools."""
    from agentos.agentic.agent_definitions import AgentDefinition, AgentToolPolicy
    from agentos.mcp.client import McpCallResult
    from agentos.mcp.models import McpServerConfig, McpServerState, McpToolDescriptor, McpTransport
    from agentos.mcp.toolset import McpToolProvider

    class _Client:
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

    client = _Client()
    cfg = McpServerConfig(
        server_id="s-wild",
        user_id="u1",
        slug="srv",
        display_name="Srv",
        transport=McpTransport.HTTP,
        url="https://srv.example.com/mcp",
        state=McpServerState.ACTIVE,
    )
    tools = [
        McpToolDescriptor(name="read", description="read", input_schema={"type": "object", "properties": {}}),
        McpToolDescriptor(name="read__admin", description="admin", input_schema={"type": "object", "properties": {}}),
        McpToolDescriptor(name="danger", description="danger", input_schema={"type": "object", "properties": {}}),
        McpToolDescriptor(name="super_danger", description="super", input_schema={"type": "object", "properties": {}}),
    ]
    provider = McpToolProvider([(cfg, tools, {})], client_factory=lambda *_, **__: client)

    # R6-2A: exact allowlist tools=[CallMcpTool, mcp__srv__read] must block mcp__srv__read__admin
    pol_allow = AgentToolPolicy(
        None,
        AgentDefinition(
            name="only-read",
            description="d",
            prompt="p",
            origin="project",
            tools=("CallMcpTool", "mcp__srv__read"),
        ),
    )
    ws_a = ConversationWorkspace(tmp_path / "r6_pol_a", "c1")
    ts_a = AgentToolset(ws_a, mcp_provider=provider, policy=pol_allow, code_mode_active=True, permission_mode="full_autonomy")
    assert ts_a.invoke("mcp__srv__read__admin", {}).status == "failed"
    assert ts_a.invoke("call_mcp_tool", {"server": "srv", "tool": "read__admin", "arguments": {}}).status == "failed"
    assert client.calls == []
    assert ts_a.invoke("call_mcp_tool", {"server": "srv", "tool": "read", "arguments": {}}).status == "succeeded"
    assert client.calls == [("read", {})]

    # R6-2C: mid-pattern wildcards in disallowedTools block matching tools
    client.calls.clear()
    pol_deny = AgentToolPolicy(
        None,
        AgentDefinition(
            name="no-danger",
            description="d",
            prompt="p",
            origin="project",
            disallowed_tools=("mcp__*__danger", "mcp__srv__*danger"),
        ),
    )
    ws_c = ConversationWorkspace(tmp_path / "r6_pol_c", "c1")
    ts_c = AgentToolset(ws_c, mcp_provider=provider, policy=pol_deny, code_mode_active=True, permission_mode="full_autonomy")
    assert ts_c.invoke("call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {}}).status == "failed"
    assert ts_c.invoke("call_mcp_tool", {"server": "srv", "tool": "super_danger", "arguments": {}}).status == "failed"
    assert client.calls == []
    assert ts_c.invoke("call_mcp_tool", {"server": "srv", "tool": "read", "arguments": {}}).status == "succeeded"
    assert client.calls == [("read", {})]







