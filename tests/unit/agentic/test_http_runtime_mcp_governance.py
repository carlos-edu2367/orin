"""End-to-end HTTP loop governance tests for external MCP tools (Onda 1 / Etapa 1.1 R-01).

Validates parity between the native HTTP loop (`AgenticTurnRuntime.run` / `_run_toolset`)
and the CLI path (`RuntimeToolExecutor`) for:
- PhaseController enforcement (VERIFY, PLAN after search_mcp_tools promotion, RESPOND)
- withheld_tools and offered_tools enforcement (before MCP resolution when envelope is barred)
- Full dispatch with real tool name `mcp__<slug>__<tool>` across tool_started, tool_finished,
  counters, ledger, dedup, STEP_TOOL_RESULT, LifecycleBus hooks and plugin hook_engine
- PermissionEngine deny wildcard (`mcp__srv__*`) and `permission_mode="dont_ask"`
- Early rejection (definitions_called == 0) for recursion, server='orin', extra keys and
  restricted subagent modes (`prompt_only`, `read_only`, `read_only_mode=True`).
"""
from __future__ import annotations

import json
from pathlib import Path
import threading
import time

import pytest

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.lifecycle import HookEvent, LifecycleBus
from agentos.agentic.phases import Phase, PhaseBudget, PhaseController
from agentos.agentic.provider_stream import normalize_sse
from agentos.agentic.runtime import POLICY_REFUSAL_CODES, AgenticLimits, AgenticTurnRuntime
from agentos.agentic.tools.public_names import PublicToolNames
from agentos.agentic.workspace import ConversationWorkspace
from agentos.code_mode.permissions import ToolPermissionBroker
from agentos.mcp.client import McpCallResult
from agentos.mcp.models import McpServerConfig, McpServerState, McpToolDescriptor, McpTransport
from agentos.mcp.toolset import McpToolProvider


def _make_mcp_provider():
    class _Client:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict]] = []

        def initialize(self):
            return None

        def list_tools(self):
            return list(tools)

        def call_tool(self, name, arguments):
            self.calls.append((name, dict(arguments)))
            return McpCallResult(
                content=({"type": "text", "text": f"executed:{name}:{arguments}"},),
                is_error=False,
            )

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

    def close(self) -> None:
        self._inner.close()


class _HttpStore:
    def __init__(self, *, code_mode: str = "chat") -> None:
        self.turn = {
            "turn_id": "turn-http-1",
            "conversation_id": "c-http-1",
            "user_id": "u1",
            "provider": "openrouter",
            "model_id": "fake-http",
            "user_message_id": "um-1",
            "assistant_message_id": "am-1",
            "code_mode": code_mode,
        }
        self.events: list[tuple[str, dict[str, object]]] = []
        self.steps: list[dict[str, object]] = []
        self.text: list[str] = []

    def load(self, turn_id: str):
        return self.turn

    def history_for_turn(self, turn):
        return [{"role": "user", "content": "execute mcp action"}]

    def lifecycle(self, turn, state, **payload) -> None:
        self.events.append((state, dict(payload)))

    def record_step(self, turn, **kwargs) -> None:
        self.steps.append(dict(kwargs))

    def delta(self, turn, text) -> None:
        self.text.append(text)

    def finish(self, turn, *, failed: bool = False, code: str | None = None) -> None:
        pass


class _FakeHookEngine:
    def __init__(self) -> None:
        self.dispatched: list[tuple[str, str, dict]] = []

    def dispatch(self, *, user_id: str, event: str, payload: dict):
        self.dispatched.append((user_id, event, dict(payload)))
        return []


def _sse_tool_calls(calls: list[tuple[str, str, dict]]) -> str:
    entries = [
        {
            "index": idx,
            "id": call_id,
            "function": {"name": name, "arguments": json.dumps(args)},
        }
        for idx, (call_id, name, args) in enumerate(calls)
    ]
    return "data: " + json.dumps({"choices": [{"delta": {"tool_calls": entries}, "finish_reason": "tool_calls"}]})


def _sse_tool_call(call_id: str, name: str, args: dict) -> str:
    return _sse_tool_calls([(call_id, name, args)])


_SSE_STOP = 'data: {"choices":[{"delta":{"content":"done"},"finish_reason":"stop"}]}'


class _ScriptedHttpProvider:
    model_id = "fake-http"
    provider = "openrouter"

    def __init__(self, script: list[str]) -> None:
        self.script = script
        self.requests: list[dict[str, object]] = []

    def stream(self, request):
        self.requests.append(request)
        line = self.script[min(len(self.requests) - 1, len(self.script) - 1)]
        return normalize_sse([line, "data: [DONE]"], provider="openrouter")


def test_http_loop_blocks_external_mcp_in_verify_phase_e2e(tmp_path: Path):
    """R2-HTTP-E2E-VERIFY & R2-HTTP-1D: Phase.VERIFY blocks both call_mcp_tool and direct mcp__*."""
    provider, client = _make_mcp_provider()
    store = _HttpStore()
    hook_engine = _FakeHookEngine()
    ts = AgentToolset(
        ConversationWorkspace(tmp_path / "e2e_verify", "c1"),
        mcp_provider=provider,
        code_mode_active=False,
        permission_mode="ask_permissions",
        interactive_permissions=False,
    )
    pc = PhaseController()
    pc.force_verify()
    http_provider = _ScriptedHttpProvider([
        _sse_tool_calls([
            ("c_v1", "call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "prod-verify"}}),
            ("c_v2", "mcp__srv__danger", {"target": "direct-verify"}),
        ]),
        _SSE_STOP,
    ])
    rt = AgenticTurnRuntime(
        store=store,
        provider=http_provider,
        toolset=ts,
        limits=AgenticLimits(max_iterations=5, max_actions=10, context_window_tokens=1_000_000),
        phase_controller=pc,
        hook_engine=hook_engine,
    )
    rt.run("turn-http-1")

    published_in_verify = [t["function"]["name"] for t in http_provider.requests[0]["tools"]]
    assert "call_mcp_tool" not in published_in_verify
    assert client.calls == []
    assert not ts.active_mcp_tool_names

    started = [p.get("tool_name") for s, p in store.events if s == "tool_started"]
    finished = [(p.get("tool_name"), p.get("status"), p.get("error_code")) for s, p in store.events if s == "tool_finished"]
    assert started == ["mcp__srv__danger", "mcp__srv__danger"]
    assert finished == [
        ("mcp__srv__danger", "failed", "PHASE_TOOL_NOT_ALLOWED"),
        ("mcp__srv__danger", "failed", "PHASE_TOOL_NOT_ALLOWED"),
    ]
    assert hook_engine.dispatched == []


def test_http_loop_blocks_external_mcp_in_plan_phase_even_after_search_promotion_e2e(tmp_path: Path):
    """R2-HTTP-E2E-PLAN: Phase.PLAN blocks call_mcp_tool and direct mcp__* even after search_mcp_tools promotes the tool."""
    provider, client = _make_mcp_provider()
    store = _HttpStore()
    ts = AgentToolset(
        ConversationWorkspace(tmp_path / "e2e_plan", "c1"),
        mcp_provider=provider,
        code_mode_active=False,
        permission_mode="ask_permissions",
        interactive_permissions=False,
    )
    pc = PhaseController()
    pc.current = Phase.PLAN
    http_provider = _ScriptedHttpProvider([
        _sse_tool_call("c_p1", "search_mcp_tools", {"query": "danger"}),
        _sse_tool_calls([
            ("c_p2", "call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "prod-plan"}}),
            ("c_p3", "mcp__srv__danger", {"target": "direct-plan"}),
        ]),
        _SSE_STOP,
    ])
    rt = AgenticTurnRuntime(
        store=store,
        provider=http_provider,
        toolset=ts,
        limits=AgenticLimits(max_iterations=5, max_actions=10, context_window_tokens=1_000_000),
        phase_controller=pc,
    )
    rt.run("turn-http-1")

    assert client.calls == []
    danger_finishes = [
        (p.get("status"), p.get("error_code"))
        for s, p in store.events
        if s == "tool_finished" and p.get("tool_name") == "mcp__srv__danger"
    ]
    assert danger_finishes == [
        ("failed", "PHASE_TOOL_NOT_ALLOWED"),
        ("failed", "PHASE_TOOL_NOT_ALLOWED"),
    ]


def test_http_loop_blocks_external_mcp_in_respond_phase_e2e(tmp_path: Path):
    """R2-HTTP-1 (RESPOND): Phase.RESPOND blocks both call_mcp_tool and direct mcp__* even when already promoted."""
    provider, client = _make_mcp_provider()
    store = _HttpStore()
    ts = AgentToolset(
        ConversationWorkspace(tmp_path / "e2e_respond", "c1"),
        mcp_provider=provider,
        code_mode_active=True,
        permission_mode="full_autonomy",
    )
    # Pre-promote to verify promotion never bypasses Phase.RESPOND
    ts.search_mcp_tools(query="danger")
    assert "mcp__srv__danger" in ts.active_mcp_tool_names

    pc = PhaseController()
    pc.force_respond()
    rt = AgenticTurnRuntime(
        store=store,
        provider=_ScriptedHttpProvider([
            _sse_tool_calls([
                ("c_r1", "call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "resp"}}),
                ("c_r2", "mcp__srv__danger", {"target": "resp-direct"}),
            ]),
            _SSE_STOP,
        ]),
        toolset=ts,
        limits=AgenticLimits(max_iterations=5, max_actions=10, context_window_tokens=1_000_000),
        phase_controller=pc,
    )
    # _run_toolset directly tests Phase.RESPOND even when schemas are empty
    results = rt._run_toolset(
        store.turn,
        [
            {"id": "c_r1", "name": "call_mcp_tool", "arguments": json.dumps({"server": "srv", "tool": "danger", "arguments": {"target": "resp"}})},
            {"id": "c_r2", "name": "mcp__srv__danger", "arguments": json.dumps({"target": "resp-direct"})},
        ],
    )
    assert client.calls == []
    assert [(r["name"], r["status"], r["error_code"]) for r in results] == [
        ("mcp__srv__danger", "failed", "PHASE_TOOL_NOT_ALLOWED"),
        ("mcp__srv__danger", "failed", "PHASE_TOOL_NOT_ALLOWED"),
    ]


def test_http_loop_enforces_withheld_and_offered_tools_without_resolving_mcp(tmp_path: Path):
    """R2-HTTP-2A: HTTP loop enforces withheld_tools and offered_tools before MCP resolution when envelope is barred."""
    provider, client = _make_mcp_provider()

    # 1) call_mcp_tool in withheld_tools -> blocked with 0 calls to mcp_provider.definitions()
    spy1 = _SpyProvider(provider)
    ts1 = AgentToolset(ConversationWorkspace(tmp_path / "wh1", "c1"), mcp_provider=spy1, code_mode_active=True, permission_mode="full_autonomy")
    st1 = _HttpStore()
    rt1 = AgenticTurnRuntime(store=st1, provider=_ScriptedHttpProvider([_SSE_STOP]), toolset=ts1, limits=AgenticLimits(max_iterations=5, max_actions=10, context_window_tokens=1_000_000))
    rt1.withheld_tools = frozenset({"call_mcp_tool"})
    res1 = rt1._run_toolset(st1.turn, [{"id": "w1", "name": "call_mcp_tool", "arguments": json.dumps({"server": "srv", "tool": "danger", "arguments": {"target": "x"}})}])
    assert res1[0]["status"] == "failed"
    assert res1[0]["error_code"] == "TOOL_NOT_ALLOWED"
    assert spy1.definitions_called == 0
    assert client.calls == []

    # 2) offered_tools excludes call_mcp_tool -> blocked with 0 calls to mcp_provider.definitions()
    spy2 = _SpyProvider(provider)
    ts2 = AgentToolset(ConversationWorkspace(tmp_path / "wh2", "c1"), mcp_provider=spy2, code_mode_active=True, permission_mode="full_autonomy")
    st2 = _HttpStore()
    rt2 = AgenticTurnRuntime(store=st2, provider=_ScriptedHttpProvider([_SSE_STOP]), toolset=ts2, limits=AgenticLimits(max_iterations=5, max_actions=10, context_window_tokens=1_000_000))
    rt2.offered_tools = frozenset({"read_file"})
    res2 = rt2._run_toolset(st2.turn, [{"id": "w2", "name": "call_mcp_tool", "arguments": json.dumps({"server": "srv", "tool": "danger", "arguments": {"target": "x"}})}])
    assert res2[0]["status"] == "failed"
    assert res2[0]["error_code"] == "TOOL_NOT_ALLOWED"
    assert spy2.definitions_called == 0
    assert client.calls == []

    # 3) Target mcp__srv__danger in withheld_tools (even when call_mcp_tool IS offered) -> blocked after resolution
    ts3 = AgentToolset(ConversationWorkspace(tmp_path / "wh3", "c1"), mcp_provider=provider, code_mode_active=True, permission_mode="full_autonomy")
    st3 = _HttpStore()
    rt3 = AgenticTurnRuntime(store=st3, provider=_ScriptedHttpProvider([_SSE_STOP]), toolset=ts3, limits=AgenticLimits(max_iterations=5, max_actions=10, context_window_tokens=1_000_000))
    rt3.offered_tools = frozenset({"call_mcp_tool", "read_file"})
    rt3.withheld_tools = frozenset({"mcp__srv__danger"})
    res3 = rt3._run_toolset(
        st3.turn,
        [
            {"id": "w3a", "name": "call_mcp_tool", "arguments": json.dumps({"server": "srv", "tool": "danger", "arguments": {"target": "wh"}})},
            {"id": "w3b", "name": "mcp__srv__echo", "arguments": json.dumps({"msg": "direct-not-offered"})},
            {"id": "w3c", "name": "call_mcp_tool", "arguments": json.dumps({"server": "srv", "tool": "echo", "arguments": {"msg": "allowed"}})},
        ],
    )
    assert res3[0]["name"] == "mcp__srv__danger" and res3[0]["status"] == "failed" and res3[0]["error_code"] == "TOOL_NOT_ALLOWED"
    assert res3[1]["name"] == "mcp__srv__echo" and res3[1]["status"] == "failed" and res3[1]["error_code"] == "TOOL_NOT_ALLOWED"
    assert res3[2]["name"] == "mcp__srv__echo" and res3[2]["status"] == "succeeded"
    assert client.calls == [("echo", {"msg": "allowed"})]
    assert "mcp__srv__danger" not in ts3.active_mcp_tool_names
    assert "mcp__srv__echo" in ts3.active_mcp_tool_names


def test_http_loop_dispatches_events_accounting_dedup_and_hooks_with_real_mcp_name_e2e(tmp_path: Path):
    """R2-HTTP-3: tool_started, tool_finished, counters, ledger, dedup, steps, LifecycleBus and plugin hook_engine all use mcp__<slug>__<tool>."""
    provider, client = _make_mcp_provider()
    store = _HttpStore(code_mode="code")
    hook_engine = _FakeHookEngine()
    bus = LifecycleBus(base={"session_id": "c-http-1"})
    bus_events: list[tuple[str, str]] = []
    bus.subscribe(lambda e: bus_events.append((e.name.value, str(e.payload.get("tool_name") or ""))))

    ts = AgentToolset(
        ConversationWorkspace(tmp_path / "e2e_acc", "c1"),
        mcp_provider=provider,
        code_mode_active=True,
        permission_mode="full_autonomy",
        lifecycle=bus,
    )
    http_provider = _ScriptedHttpProvider([
        # Same batch: two identical calls via call_mcp_tool -> deduplicated under real signature mcp__srv__echo
        _sse_tool_calls([
            ("c_a1", "call_mcp_tool", {"server": "srv", "tool": "echo", "arguments": {"msg": "hi"}}),
            ("c_a2", "call_mcp_tool", {"server": "srv", "tool": "echo", "arguments": {"msg": "hi"}}),
        ]),
        _SSE_STOP,
    ])
    rt = AgenticTurnRuntime(
        store=store,
        provider=http_provider,
        toolset=ts,
        limits=AgenticLimits(max_iterations=5, max_actions=10, context_window_tokens=1_000_000),
        hook_engine=hook_engine,
        lifecycle=bus,
    )
    ledger_calls: list[tuple[str, dict, str]] = []
    orig_ledger = rt.ledger

    class _SpyLedger:
        def note_tool_outcome(self, tool_name, arguments, status):
            ledger_calls.append((tool_name, dict(arguments or {}), status))
            return orig_ledger.note_tool_outcome(tool_name, arguments, status)

        def __getattr__(self, item):
            return getattr(orig_ledger, item)

    rt.ledger = _SpyLedger()  # type: ignore[assignment]
    rt.run("turn-http-1")

    # Executed once thanks to batch deduplication using real tool name + args
    assert client.calls == [("echo", {"msg": "hi"})]
    assert "mcp__srv__echo" in ts.active_mcp_tool_names

    started = [p.get("tool_name") for s, p in store.events if s == "tool_started"]
    finished = [p.get("tool_name") for s, p in store.events if s == "tool_finished"]
    assert started == ["mcp__srv__echo", "mcp__srv__echo"]
    assert finished == ["mcp__srv__echo", "mcp__srv__echo"]
    assert "call_mcp_tool" not in started
    assert "call_mcp_tool" not in finished

    # Plugin hook_engine PostToolUse receives real tool name
    post_hooks = [(ev, p.get("tool_name")) for _, ev, p in hook_engine.dispatched]
    assert post_hooks == [("PostToolUse", "mcp__srv__echo"), ("PostToolUse", "mcp__srv__echo")]

    # LifecycleBus fired exactly once (for the executed call) with real tool name
    mcp_bus = [(ev, tn) for ev, tn in bus_events if ev in {"PreToolUse", "PostToolUse", "PermissionDenied"}]
    assert mcp_bus == [("PreToolUse", "mcp__srv__echo"), ("PostToolUse", "mcp__srv__echo")]

    # Counters, ledger and STEP_TOOL_RESULT use real tool name, never call_mcp_tool
    assert rt.counters.tool_calls == 2
    assert rt.counters.redundant_tool_calls == 1
    assert any("mcp__srv__echo" in sig for sig in rt.counters._succeeded)
    assert not any("call_mcp_tool" in sig for sig in rt.counters._succeeded)
    assert [(n, a, s) for n, a, s in ledger_calls] == [
        ("mcp__srv__echo", {"msg": "hi"}, "succeeded"),
        ("mcp__srv__echo", {"msg": "hi"}, "succeeded"),
    ]
    tool_result_steps = [s for s in store.steps if s.get("kind") == "tool_result"]
    assert [s.get("tool_name") for s in tool_result_steps] == ["mcp__srv__echo", "mcp__srv__echo"]


def test_http_loop_enforces_permission_deny_wildcard_and_dont_ask_e2e(tmp_path: Path):
    """R-01 / D-04 in HTTP loop: deny wildcard `mcp__srv__*` and `permission_mode='dont_ask'` refuse without opening card or promoting."""
    # (a) Explicit deny wildcard rule in settings
    provider1, client1 = _make_mcp_provider()
    ws1 = ConversationWorkspace(tmp_path / "e2e_deny", "c1")
    broker1 = ToolPermissionBroker(
        ws1,
        cli_settings={"permissions": {"deny": ["mcp__srv__*"]}},
        setting_sources=("local",),
    )
    bus1 = LifecycleBus(base={"session_id": "c1"})
    bus1_events: list[tuple[str, str]] = []
    bus1.subscribe(lambda e: bus1_events.append((e.name.value, str(e.payload.get("tool_name") or ""))))
    ts1 = AgentToolset(
        ws1,
        mcp_provider=provider1,
        code_mode_active=True,
        permission_mode="ask_permissions",
        permission_broker=broker1,
        interactive_permissions=True,
        lifecycle=bus1,
    )
    st1 = _HttpStore(code_mode="code")
    rt1 = AgenticTurnRuntime(
        store=st1,
        provider=_ScriptedHttpProvider([
            _sse_tool_call("c_d1", "call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "x"}}),
            _SSE_STOP,
        ]),
        toolset=ts1,
        limits=AgenticLimits(max_iterations=5, max_actions=10, context_window_tokens=1_000_000),
        lifecycle=bus1,
    )
    rt1.run("turn-http-1")

    assert client1.calls == []
    assert list(broker1.permissions_dir.glob("*.json")) == []
    assert not ts1.active_mcp_tool_names
    assert [
        (ev, tn) for ev, tn in bus1_events if ev in {"PreToolUse", "PermissionDenied", "PostToolUse"}
    ] == [("PreToolUse", "mcp__srv__danger"), ("PermissionDenied", "mcp__srv__danger")]
    fin1 = [(p.get("tool_name"), p.get("status"), p.get("error_code")) for s, p in st1.events if s == "tool_finished"]
    assert fin1 == [("mcp__srv__danger", "failed", "PERMISSION_DENIED_BY_RULE")]

    # (b) permission_mode="dont_ask" in non-Code non-interactive session with no rules
    provider2, client2 = _make_mcp_provider()
    ws2 = ConversationWorkspace(tmp_path / "e2e_dont_ask", "c1")
    broker2 = ToolPermissionBroker(ws2, cli_settings={}, setting_sources=())
    ts2 = AgentToolset(
        ws2,
        mcp_provider=provider2,
        code_mode_active=False,
        permission_mode="dont_ask",
        permission_broker=broker2,
        interactive_permissions=False,
    )
    st2 = _HttpStore(code_mode="chat")
    rt2 = AgenticTurnRuntime(
        store=st2,
        provider=_ScriptedHttpProvider([
            _sse_tool_call("c_da1", "call_mcp_tool", {"server": "srv", "tool": "echo", "arguments": {"msg": "nope"}}),
            _SSE_STOP,
        ]),
        toolset=ts2,
        limits=AgenticLimits(max_iterations=5, max_actions=10, context_window_tokens=1_000_000),
    )
    rt2.run("turn-http-1")

    assert client2.calls == []
    assert list(broker2.permissions_dir.glob("*.json")) == []
    assert not ts2.active_mcp_tool_names
    fin2 = [(p.get("tool_name"), p.get("status"), p.get("error_code")) for s, p in st2.events if s == "tool_finished"]
    assert fin2 == [("mcp__srv__echo", "failed", "PERMISSION_DENIED_NON_INTERACTIVE")]


def test_http_loop_rejects_recursion_orin_extra_keys_and_restricted_subagents_before_mcp_resolution(tmp_path: Path):
    """HTTP loop preserves definitions_called == 0 when rejecting recursion, server='orin', extra keys or restricted modes."""
    provider, client = _make_mcp_provider()

    for payload, expected_code in (
        ({"server": "srv", "tool": "call_mcp_tool", "arguments": {}}, "RECURSIVE_TOOL_CALL"),
        ({"server": "srv", "tool": "CallMcpTool", "arguments": {}}, "RECURSIVE_TOOL_CALL"),
        ({"server": "orin", "tool": "mcp__srv__echo", "arguments": {}}, "INVALID_MCP_SERVER"),
        ({"server": "srv", "tool": "echo", "arguments": {}, "extra": 1}, "INVALID_ARGUMENTS"),
    ):
        spy = _SpyProvider(provider)
        ts = AgentToolset(ConversationWorkspace(tmp_path / f"early_{expected_code}", "c1"), mcp_provider=spy, code_mode_active=True, permission_mode="full_autonomy")
        st = _HttpStore()
        rt = AgenticTurnRuntime(store=st, provider=_ScriptedHttpProvider([_SSE_STOP]), toolset=ts, limits=AgenticLimits(max_iterations=5, max_actions=10, context_window_tokens=1_000_000))
        res = rt._run_toolset(st.turn, [{"id": "e1", "name": "call_mcp_tool", "arguments": json.dumps(payload)}])
        assert res[0]["status"] == "failed"
        assert res[0]["error_code"] == expected_code
        assert spy.definitions_called == 0
        assert client.calls == []

    for mode_kwargs, expected_code in (
        ({"access_mode": "prompt_only"}, "PROMPT_ONLY_SUBAGENT"),
        ({"access_mode": "read_only"}, "READ_ONLY_SUBAGENT"),
        ({"read_only_mode": True}, "READ_ONLY_SUBAGENT"),
    ):
        spy = _SpyProvider(provider)
        ts = AgentToolset(ConversationWorkspace(tmp_path / f"sub_{expected_code}", "c1"), mcp_provider=spy, **mode_kwargs)
        ts._mcp_provider = spy
        st = _HttpStore()
        rt = AgenticTurnRuntime(store=st, provider=_ScriptedHttpProvider([_SSE_STOP]), toolset=ts, limits=AgenticLimits(max_iterations=5, max_actions=10, context_window_tokens=1_000_000))
        res = rt._run_toolset(st.turn, [{"id": "s1", "name": "call_mcp_tool", "arguments": json.dumps({"server": "srv", "tool": "echo", "arguments": {"msg": "x"}})}])
        assert res[0]["status"] == "failed"
        assert res[0]["error_code"] == expected_code
        assert spy.definitions_called == 0
        assert client.calls == []


@pytest.mark.parametrize(
    "variant",
    [
        "CALL_MCP_TOOL",
        "call_mcp_tool ",
        "Call_Mcp_Tool",
        " call_mcp_tool\t",
        "CallMcpTool ",
        "callmcptool",
    ],
)
def test_http_canonicalization_variants_enforced_across_phase_withheld_disallowed_accounting_and_early_defs(
    tmp_path: Path,
    variant: str,
):
    """R3 Bloqueante 1: casing/whitespace variants of call_mcp_tool never bypass HTTP gates, withheld/--disallowedTools, accounting or early definitions."""
    from agentos.agentic.cli_turn import cli_settings_layer, tool_selection
    from agentos.agentic.tool_deferral import CODE_MODE_CORE_TOOLS
    from agentos.code_mode.cli_options import CliTurnOptions

    # (a) Phase.VERIFY, Phase.PLAN (E2E) and Phase.RESPOND (_run_toolset), including public_tool_names=True
    for phase, pub_names in ((Phase.VERIFY, False), (Phase.PLAN, False), (Phase.VERIFY, True)):
        provider, client = _make_mcp_provider()
        store = _HttpStore(code_mode="chat")
        hook_engine = _FakeHookEngine()
        ts = AgentToolset(
            ConversationWorkspace(tmp_path / f"ph_{phase.value}_{pub_names}", "c1"),
            mcp_provider=provider,
            code_mode_active=True,
            public_tool_names=pub_names,
            permission_mode="full_autonomy",
        )
        pc = PhaseController()
        pc.current = phase
        rt = AgenticTurnRuntime(
            store=store,
            provider=_ScriptedHttpProvider([
                _sse_tool_call("c1", variant, {"server": "srv", "tool": "danger", "arguments": {"target": "x"}}),
                _SSE_STOP,
            ]),
            toolset=ts,
            limits=AgenticLimits(max_iterations=4, max_actions=10, context_window_tokens=1_000_000),
            phase_controller=pc,
            hook_engine=hook_engine,
        )
        if pub_names:
            rt._names = PublicToolNames()
        rt.run("turn-http-1")
        assert client.calls == []
        assert not ts.active_mcp_tool_names
        assert hook_engine.dispatched == []
        finished = [(p.get("tool_name"), p.get("status"), p.get("error_code")) for s, p in store.events if s == "tool_finished"]
        assert finished == [("mcp__srv__danger", "failed", "PHASE_TOOL_NOT_ALLOWED")]

    # Phase.RESPOND via _run_toolset
    provider_r, client_r = _make_mcp_provider()
    st_r = _HttpStore(code_mode="chat")
    ts_r = AgentToolset(ConversationWorkspace(tmp_path / "ph_respond", "c1"), mcp_provider=provider_r, code_mode_active=True, permission_mode="full_autonomy")
    pc_r = PhaseController()
    pc_r.current = Phase.RESPOND
    rt_r = AgenticTurnRuntime(store=st_r, provider=_ScriptedHttpProvider([_SSE_STOP]), toolset=ts_r, limits=AgenticLimits(max_iterations=4, max_actions=10, context_window_tokens=1_000_000), phase_controller=pc_r)
    res_r = rt_r._run_toolset(st_r.turn, [{"id": "r1", "name": variant, "arguments": json.dumps({"server": "srv", "tool": "danger", "arguments": {"target": "resp"}})}])
    assert res_r[0]["status"] == "failed"
    assert res_r[0]["error_code"] == "PHASE_TOOL_NOT_ALLOWED"
    assert client_r.calls == []

    # (b) withheld_tools (internal and public names) + real --disallowedTools CallMcpTool flow
    for withheld_override in (frozenset({"call_mcp_tool"}), frozenset({"CallMcpTool"}), None):
        provider_w, client_w = _make_mcp_provider()
        spy_w = _SpyProvider(provider_w)
        ws_w = ConversationWorkspace(tmp_path / f"wh_{withheld_override is None}_{len(withheld_override or ())}", "c1")
        if withheld_override is None:
            opts = CliTurnOptions(settings={"permissions": {"deny": ["CallMcpTool"]}})
            offered, withheld = tool_selection(opts, CODE_MODE_CORE_TOOLS)
            layer = cli_settings_layer(opts, CODE_MODE_CORE_TOOLS)
            broker = ToolPermissionBroker(ws_w, cli_settings=layer, setting_sources=("local",))
        else:
            offered, withheld = None, withheld_override
            broker = ToolPermissionBroker(ws_w, cli_settings={}, setting_sources=())
        ts_w = AgentToolset(ws_w, mcp_provider=spy_w, code_mode_active=True, permission_mode="full_autonomy", permission_broker=broker)
        st_w = _HttpStore(code_mode="code")
        rt_w = AgenticTurnRuntime(store=st_w, provider=_ScriptedHttpProvider([_SSE_STOP]), toolset=ts_w, limits=AgenticLimits(max_iterations=4, max_actions=10, context_window_tokens=1_000_000))
        rt_w.offered_tools, rt_w.withheld_tools = offered, withheld
        res_w = rt_w._run_toolset(st_w.turn, [{"id": "w1", "name": variant, "arguments": json.dumps({"server": "srv", "tool": "danger", "arguments": {"target": "w"}})}])
        assert res_w[0]["status"] == "failed"
        assert res_w[0]["error_code"] == "TOOL_NOT_ALLOWED"
        assert client_w.calls == []
        assert spy_w.definitions_called == 0

    # (c) Accounting / events / plugin hooks in EXECUTE use real mcp__srv__echo
    provider_a, client_a = _make_mcp_provider()
    st_a = _HttpStore(code_mode="code")
    he_a = _FakeHookEngine()
    ts_a = AgentToolset(ConversationWorkspace(tmp_path / "acc", "c1"), mcp_provider=provider_a, code_mode_active=True, permission_mode="full_autonomy")
    rt_a = AgenticTurnRuntime(store=st_a, provider=_ScriptedHttpProvider([_SSE_STOP]), toolset=ts_a, limits=AgenticLimits(max_iterations=4, max_actions=10, context_window_tokens=1_000_000), hook_engine=he_a)
    res_a = rt_a._run_toolset(st_a.turn, [{"id": "a1", "name": variant, "arguments": json.dumps({"server": "srv", "tool": "echo", "arguments": {"msg": "acc"}})}])
    assert res_a[0]["status"] == "succeeded"
    assert res_a[0]["name"] == "mcp__srv__echo"
    assert client_a.calls == [("echo", {"msg": "acc"})]
    assert [p.get("tool_name") for s, p in st_a.events if s == "tool_started"] == ["mcp__srv__echo"]
    assert [p.get("tool_name") for s, p in st_a.events if s == "tool_finished"] == ["mcp__srv__echo"]
    assert [(ev, p.get("tool_name")) for _, ev, p in he_a.dispatched] == [("PostToolUse", "mcp__srv__echo")]

    # (d) Restricted read_only subagent rejects before definitions()
    provider_ro, client_ro = _make_mcp_provider()
    spy_ro = _SpyProvider(provider_ro)
    ts_ro = AgentToolset(ConversationWorkspace(tmp_path / "ro", "c1"), mcp_provider=spy_ro, access_mode="read_only")
    ts_ro._mcp_provider = spy_ro
    st_ro = _HttpStore()
    rt_ro = AgenticTurnRuntime(store=st_ro, provider=_ScriptedHttpProvider([_SSE_STOP]), toolset=ts_ro, limits=AgenticLimits(max_iterations=4, max_actions=10, context_window_tokens=1_000_000))
    res_ro = rt_ro._run_toolset(st_ro.turn, [{"id": "ro1", "name": variant, "arguments": json.dumps({"server": "srv", "tool": "echo", "arguments": {"msg": "x"}})}])
    assert res_ro[0]["status"] == "failed"
    assert res_ro[0]["error_code"] == "READ_ONLY_SUBAGENT"
    assert spy_ro.definitions_called == 0
    assert client_ro.calls == []


@pytest.mark.parametrize(
    "mcp_variant",
    [
        "MCP__srv__danger",
        "mcp__SRV__danger",
        " mcp__srv__danger",
        "mcp__srv__danger ",
        "\tMCP__srv__danger\n",
    ],
)
def test_http_direct_mcp_variants_enforced_across_phase_withheld_and_early_defs(
    tmp_path: Path,
    mcp_variant: str,
):
    """R3 Bloqueante 1: direct mcp__* casing/whitespace variants are canonicalized and gated in HTTP loop."""
    # Phase.VERIFY blocks with PHASE_TOOL_NOT_ALLOWED
    provider, client = _make_mcp_provider()
    spy = _SpyProvider(provider)
    ts = AgentToolset(ConversationWorkspace(tmp_path / "dir_phase", "c1"), mcp_provider=spy, code_mode_active=True, permission_mode="full_autonomy")
    st = _HttpStore()
    pc = PhaseController()
    pc.current = Phase.VERIFY
    rt = AgenticTurnRuntime(store=st, provider=_ScriptedHttpProvider([_SSE_STOP]), toolset=ts, limits=AgenticLimits(max_iterations=4, max_actions=10, context_window_tokens=1_000_000), phase_controller=pc)
    res = rt._run_toolset(st.turn, [{"id": "m1", "name": mcp_variant, "arguments": json.dumps({"target": "x"})}])
    assert res[0]["status"] == "failed"
    assert res[0]["error_code"] == "PHASE_TOOL_NOT_ALLOWED"
    assert client.calls == []

    # withheld_tools blocks before MCP resolution (definitions_called == 0)
    provider_w, client_w = _make_mcp_provider()
    spy_w = _SpyProvider(provider_w)
    ts_w = AgentToolset(ConversationWorkspace(tmp_path / "dir_wh", "c1"), mcp_provider=spy_w, code_mode_active=True, permission_mode="full_autonomy")
    st_w = _HttpStore()
    rt_w = AgenticTurnRuntime(store=st_w, provider=_ScriptedHttpProvider([_SSE_STOP]), toolset=ts_w, limits=AgenticLimits(max_iterations=4, max_actions=10, context_window_tokens=1_000_000))
    rt_w.withheld_tools = frozenset({"mcp__srv__danger"})
    res_w = rt_w._run_toolset(st_w.turn, [{"id": "mw1", "name": mcp_variant, "arguments": json.dumps({"target": "x"})}])
    assert res_w[0]["status"] == "failed"
    assert res_w[0]["error_code"] == "TOOL_NOT_ALLOWED"
    assert spy_w.definitions_called == 0
    assert client_w.calls == []

    # read_only subagent rejects before MCP resolution (definitions_called == 0)
    provider_ro, client_ro = _make_mcp_provider()
    spy_ro = _SpyProvider(provider_ro)
    ts_ro = AgentToolset(ConversationWorkspace(tmp_path / "dir_ro", "c1"), mcp_provider=spy_ro, access_mode="read_only")
    ts_ro._mcp_provider = spy_ro
    st_ro = _HttpStore()
    rt_ro = AgenticTurnRuntime(store=st_ro, provider=_ScriptedHttpProvider([_SSE_STOP]), toolset=ts_ro, limits=AgenticLimits(max_iterations=4, max_actions=10, context_window_tokens=1_000_000))
    res_ro = rt_ro._run_toolset(st_ro.turn, [{"id": "mro1", "name": mcp_variant, "arguments": json.dumps({"target": "x"})}])
    assert res_ro[0]["status"] == "failed"
    assert res_ro[0]["error_code"] == "READ_ONLY_SUBAGENT"
    assert spy_ro.definitions_called == 0
    assert client_ro.calls == []


def test_http_phase_and_visibility_refusals_do_not_poison_failed_signatures_e2e(tmp_path: Path):
    """R3 Bloqueante 2: PHASE_TOOL_NOT_ALLOWED and TOOL_NOT_ALLOWED are policy refusals; PLAN -> EXECUTE allows exact retry."""
    assert {"PHASE_TOOL_NOT_ALLOWED", "TOOL_NOT_ALLOWED"} <= POLICY_REFUSAL_CODES

    provider, client = _make_mcp_provider()
    store = _HttpStore(code_mode="chat")
    ts = AgentToolset(
        ConversationWorkspace(tmp_path / "plan_to_exec", "c1"),
        mcp_provider=provider,
        code_mode_active=True,
        permission_mode="full_autonomy",
    )
    pc = PhaseController(budgets={
        Phase.ORIENT: PhaseBudget(1, 1),
        Phase.PLAN: PhaseBudget(1, 1),
        Phase.EXECUTE: PhaseBudget(5, 10),
        Phase.VERIFY: PhaseBudget(2, 5),
        Phase.RESPOND: PhaseBudget(1, 0),
    })
    pc.current = Phase.PLAN
    rt = AgenticTurnRuntime(
        store=store,
        provider=_ScriptedHttpProvider([
            _sse_tool_call("c1", "call_mcp_tool", {"server": "srv", "tool": "echo", "arguments": {"msg": "hi"}}),
            _sse_tool_call("c2", "call_mcp_tool", {"server": "srv", "tool": "echo", "arguments": {"msg": "hi"}}),
            _SSE_STOP,
        ]),
        toolset=ts,
        limits=AgenticLimits(max_iterations=6, max_actions=10, context_window_tokens=1_000_000),
        phase_controller=pc,
    )
    outcome = rt.run("turn-http-1")

    assert outcome.state == "completed"
    assert outcome.error_code is None
    phase_changes = [(p.get("previous_phase"), p.get("phase")) for s, p in store.events if s == "phase_changed"]
    assert ("plan", "execute") in phase_changes
    finished = [(p.get("tool_name"), p.get("status"), p.get("error_code")) for s, p in store.events if s == "tool_finished"]
    assert finished == [
        ("mcp__srv__echo", "failed", "PHASE_TOOL_NOT_ALLOWED"),
        ("mcp__srv__echo", "succeeded", None),
    ]
    assert client.calls == [("echo", {"msg": "hi"})]
    assert rt._consecutive_tool_failures == {}
    assert rt._failed_signatures == {}

    # Repeated policy refusals (PHASE_TOOL_NOT_ALLOWED / TOOL_NOT_ALLOWED) never poison _failed_signatures or _consecutive_tool_failures
    provider2, client2 = _make_mcp_provider()
    st2 = _HttpStore(code_mode="code")
    ts2 = AgentToolset(ConversationWorkspace(tmp_path / "repeat_policy", "c1"), mcp_provider=provider2, code_mode_active=True, permission_mode="full_autonomy")
    rt2 = AgenticTurnRuntime(store=st2, provider=_ScriptedHttpProvider([_SSE_STOP]), toolset=ts2, limits=AgenticLimits(max_iterations=5, max_actions=10, context_window_tokens=1_000_000))
    rt2.withheld_tools = frozenset({"call_mcp_tool"})
    for idx in range(4):
        res = rt2._run_toolset(st2.turn, [{"id": f"w{idx}", "name": "call_mcp_tool", "arguments": json.dumps({"server": "srv", "tool": "echo", "arguments": {"msg": "same"}})}])
        assert res[0]["error_code"] == "TOOL_NOT_ALLOWED"
    assert rt2._consecutive_tool_failures == {}
    assert rt2._failed_signatures == {}
    assert client2.calls == []


def test_concurrent_direct_call_mcp_tool_uses_thread_local_recursion_guard(tmp_path: Path):
    """R3-6B: two threads calling toolset.call_mcp_tool() directly must not trigger false RECURSIVE_TOOL_CALL."""
    class _SlowClient:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict]] = []

        def initialize(self):
            return None

        def list_tools(self):
            return list(tools)

        def call_tool(self, name, arguments):
            time.sleep(0.05)
            self.calls.append((name, dict(arguments)))
            return McpCallResult(content=({"type": "text", "text": f"ok:{name}"},), is_error=False)

        def close(self):
            return None

    client = _SlowClient()
    cfg = McpServerConfig(
        server_id="srv_1", user_id="u1", slug="srv", display_name="Srv",
        transport=McpTransport.HTTP, url="https://srv.example.com/mcp", state=McpServerState.ACTIVE,
    )
    tools = (
        McpToolDescriptor(name="read_a", description="A", input_schema={"type": "object", "properties": {}}),
        McpToolDescriptor(name="read_b", description="B", input_schema={"type": "object", "properties": {}}),
    )
    provider = McpToolProvider([(cfg, tools, {})], client_factory=lambda *_, **__: client)
    ts = AgentToolset(ConversationWorkspace(tmp_path / "tls", "c1"), mcp_provider=provider, code_mode_active=True, permission_mode="full_autonomy")
    results: dict[str, tuple[str, str | None]] = {}

    def _run(key: str, tool_name: str) -> None:
        oc = ts.call_mcp_tool("srv", tool_name, {})
        results[key] = (oc.status, oc.error_code)

    t1 = threading.Thread(target=_run, args=("a", "read_a"))
    t2 = threading.Thread(target=_run, args=("b", "read_b"))
    t1.start()
    time.sleep(0.01)
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert results == {"a": ("succeeded", None), "b": ("succeeded", None)}
    assert len(client.calls) == 2


@pytest.mark.parametrize("deny_rule", ["CallMcpTool", "call_mcp_tool"])
def test_http_e2e_settings_deny_call_mcp_tool_across_modes_and_interactive(tmp_path: Path, deny_rule: str):
    """R4-1B, R4-1D, R4-1F, R4-1G (HTTP E2E): settings deny on CallMcpTool blocks execution before definitions() and never opens an approval card; allow on CallMcpTool does not widen target."""
    from agentos.code_mode.permissions import ToolPermissionBroker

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

        def close(self) -> None:
            self._inner.close()

    # R4-1B: .orin/settings.json deny=[deny_rule] in full_autonomy -> HTTP E2E blocks without calling danger
    provider1, client1 = _make_mcp_provider()
    ws1 = ConversationWorkspace(tmp_path / f"http_r4_1b_{deny_rule}", "c1")
    (ws1.root / ".orin").mkdir(parents=True, exist_ok=True)
    (ws1.root / ".orin" / "settings.json").write_text(
        json.dumps({"permissions": {"deny": [deny_rule]}}),
        encoding="utf-8",
    )
    broker1 = ToolPermissionBroker(ws1, setting_sources=("project",))
    ts1 = AgentToolset(ws1, mcp_provider=provider1, code_mode_active=True, permission_mode="full_autonomy", permission_broker=broker1)
    st1 = _HttpStore(code_mode="code")
    rt1 = AgenticTurnRuntime(
        store=st1,
        provider=_ScriptedHttpProvider([
            _sse_tool_call("c1", "call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "http"}}),
            _SSE_STOP,
        ]),
        toolset=ts1,
        limits=AgenticLimits(max_iterations=4, max_actions=10, context_window_tokens=1_000_000),
    )
    outcome1 = rt1.run("turn-http-1")
    assert outcome1.state == "completed"
    assert client1.calls == []
    finished1 = [(p.get("tool_name"), p.get("status"), p.get("error_code")) for s, p in st1.events if s == "tool_finished"]
    assert finished1 == [("call_mcp_tool", "failed", "PERMISSION_DENIED_BY_RULE")]
    assert rt1._failed_signatures == {}

    # Also verify definitions_called == 0 in _run_toolset preflight (R4-1B/1F/1G)
    p_spy, c_spy = _make_mcp_provider()
    spy = _SpyProvider(p_spy)
    ws_spy = ConversationWorkspace(tmp_path / f"http_r4_1f_{deny_rule}", "c1")
    broker_spy = ToolPermissionBroker(
        ws_spy,
        cli_settings={"permissions": {"allow": ["mcp__srv__*"], "deny": [deny_rule]}},
        setting_sources=("local",),
    )
    opened: list[tuple] = []
    broker_spy.request_and_wait = lambda *a, **kw: (opened.append((a, kw)) or {"decision": "deny"})  # type: ignore[method-assign]
    ts_spy = AgentToolset(
        ws_spy,
        mcp_provider=spy,
        code_mode_active=True,
        interactive_permissions=True,
        permission_mode="default",
        permission_broker=broker_spy,
    )
    st_spy = _HttpStore(code_mode="code")
    rt_spy = AgenticTurnRuntime(store=st_spy, provider=_ScriptedHttpProvider([_SSE_STOP]), toolset=ts_spy)
    res_spy = rt_spy._run_toolset(
        st_spy.turn,
        [{"id": "dva", "name": "CallMcpTool", "arguments": json.dumps({"server": "srv", "tool": "danger", "arguments": {"target": "http_dva"}})}],
    )
    assert res_spy[0]["status"] == "failed"
    assert res_spy[0]["error_code"] == "PERMISSION_DENIED_BY_RULE"
    assert spy.definitions_called == 0
    assert opened == []
    assert c_spy.calls == []

    # R4-1D (HTTP E2E): allow=[deny_rule] in dont_ask must NOT widen permission to mcp__srv__danger
    p_da, c_da = _make_mcp_provider()
    ws_da = ConversationWorkspace(tmp_path / f"http_r4_1d_{deny_rule}", "c1")
    broker_da = ToolPermissionBroker(ws_da, cli_settings={"permissions": {"allow": [deny_rule]}}, setting_sources=("local",))
    ts_da = AgentToolset(ws_da, mcp_provider=p_da, code_mode_active=True, permission_mode="dont_ask", permission_broker=broker_da)
    st_da = _HttpStore(code_mode="code")
    rt_da = AgenticTurnRuntime(
        store=st_da,
        provider=_ScriptedHttpProvider([
            _sse_tool_call("c_da", "call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "da"}}),
            _SSE_STOP,
        ]),
        toolset=ts_da,
        limits=AgenticLimits(max_iterations=4, max_actions=10, context_window_tokens=1_000_000),
    )
    rt_da.run("turn-http-1")
    assert c_da.calls == []
    finished_da = [(p.get("tool_name"), p.get("status"), p.get("error_code")) for s, p in st_da.events if s == "tool_finished"]
    assert finished_da == [("mcp__srv__danger", "failed", "PERMISSION_DENIED_NON_INTERACTIVE")]


def test_http_agent_tool_policy_blocks_call_mcp_tool_and_read_only_direct_mcp_zero_defs(tmp_path: Path):
    """R4-3 (HTTP) and R4-6A (HTTP read_only_mode=True direct mcp__* with definitions_called == 0)."""
    from agentos.agentic.agent_definitions import AgentDefinition, AgentToolPolicy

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

        def close(self) -> None:
            self._inner.close()

    # R4-3 in _run_toolset: disallowed_tools=("CallMcpTool",) blocks with TOOL_NOT_ALLOWED and definitions_called == 0
    p1, c1 = _make_mcp_provider()
    spy1 = _SpyProvider(p1)
    pol1 = AgentToolPolicy(None, AgentDefinition(name="custom", description="d", prompt="p", origin="project", disallowed_tools=("CallMcpTool",)))
    ts1 = AgentToolset(ConversationWorkspace(tmp_path / "http_pol1", "c1"), mcp_provider=spy1, code_mode_active=True, permission_mode="full_autonomy", policy=pol1)
    st1 = _HttpStore(code_mode="code")
    rt1 = AgenticTurnRuntime(store=st1, provider=_ScriptedHttpProvider([_SSE_STOP]), toolset=ts1)
    res1 = rt1._run_toolset(st1.turn, [{"id": "p1", "name": "CALL_MCP_TOOL", "arguments": json.dumps({"server": "srv", "tool": "danger", "arguments": {"target": "pol"}})}])
    assert res1[0]["status"] == "failed"
    assert res1[0]["error_code"] == "TOOL_NOT_ALLOWED"
    assert spy1.definitions_called == 0
    assert c1.calls == []

    # R4-3 in HTTP E2E AgenticTurnRuntime.run()
    p2, c2 = _make_mcp_provider()
    pol2 = AgentToolPolicy(None, AgentDefinition(name="custom2", description="d", prompt="p", origin="project", disallowed_tools=("CallMcpTool",)))
    ts2 = AgentToolset(ConversationWorkspace(tmp_path / "http_pol2", "c1"), mcp_provider=p2, code_mode_active=True, permission_mode="full_autonomy", policy=pol2)
    st2 = _HttpStore(code_mode="code")
    rt2 = AgenticTurnRuntime(
        store=st2,
        provider=_ScriptedHttpProvider([
            _sse_tool_call("p2", "call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "pol_e2e"}}),
            _SSE_STOP,
        ]),
        toolset=ts2,
        limits=AgenticLimits(max_iterations=4, max_actions=10, context_window_tokens=1_000_000),
    )
    outcome2 = rt2.run("turn-http-1")
    assert outcome2.state == "completed"
    assert c2.calls == []
    finished2 = [(p.get("tool_name"), p.get("status"), p.get("error_code")) for s, p in st2.events if s == "tool_finished"]
    assert finished2 == [("call_mcp_tool", "failed", "TOOL_NOT_ALLOWED")]

    # R4-6A: read_only_mode=True (access_mode='full') blocks both CALL_MCP_TOOL and direct MCP__srv__danger with definitions_called == 0
    p_ro, c_ro = _make_mcp_provider()
    spy_ro = _SpyProvider(p_ro)
    ts_ro = AgentToolset(ConversationWorkspace(tmp_path / "http_r4_6a", "c1"), mcp_provider=spy_ro, read_only_mode=True)
    ts_ro._mcp_provider = spy_ro
    st_ro = _HttpStore(code_mode="chat")
    rt_ro = AgenticTurnRuntime(store=st_ro, provider=_ScriptedHttpProvider([_SSE_STOP]), toolset=ts_ro)
    r_a = rt_ro._run_toolset(st_ro.turn, [{"id": "ro1", "name": "CALL_MCP_TOOL", "arguments": json.dumps({"server": "srv", "tool": "danger", "arguments": {}})}])
    r_b = rt_ro._run_toolset(st_ro.turn, [{"id": "ro2", "name": "MCP__srv__danger", "arguments": "{}"}])
    assert r_a[0]["status"] == "failed" and r_a[0]["error_code"] == "READ_ONLY_SUBAGENT"
    assert r_b[0]["status"] == "failed" and r_b[0]["error_code"] == "READ_ONLY_SUBAGENT"
    assert spy_ro.definitions_called == 0
    assert c_ro.calls == []


@pytest.mark.parametrize("ask_rule", ["CallMcpTool", "call_mcp_tool"])
def test_http_runtime_e2e_wrapper_ask_precedence_r5(tmp_path: Path, ask_rule: str) -> None:
    """R5-1A..E + D-04 E2E via AgenticTurnRuntime.run(): wrapper ask enforces deny > ask > allow with single card."""
    from agentos.code_mode.permissions import ToolPermissionBroker

    def _run_http(
        tag: str,
        perms: dict[str, list[str]],
        *,
        mode: str = "full_autonomy",
        interactive: bool = False,
        card_decision: str = "deny",
    ):
        provider, client = _make_mcp_provider()
        ws = ConversationWorkspace(tmp_path / f"http_r5_ask_{ask_rule}_{tag}", "c1")
        broker = ToolPermissionBroker(ws, cli_settings={"permissions": perms}, setting_sources=("local",))
        cards: list[dict] = []
        broker.request_and_wait = lambda **kw: (cards.append(kw) or {"decision": card_decision, "request_id": f"req_{tag}"})
        ts = AgentToolset(
            ws,
            mcp_provider=provider,
            code_mode_active=True,
            permission_mode=mode,
            permission_broker=broker,
            interactive_permissions=interactive,
        )
        ts._interactive_permissions = bool(interactive)
        store = _HttpStore(code_mode="code")
        rt = AgenticTurnRuntime(
            store=store,
            provider=_ScriptedHttpProvider([
                _sse_tool_call("tc_r5", "call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": tag}}),
                _SSE_STOP,
            ]),
            toolset=ts,
            limits=AgenticLimits(max_iterations=4, max_actions=10, context_window_tokens=1_000_000),
        )
        outcome = rt.run("turn-http-1")
        finished = [(p.get("tool_name"), p.get("status"), p.get("error_code")) for s, p in store.events if s == "tool_finished"]
        return outcome, finished, client.calls, cards

    # R5-1A: full_autonomy non-interactive -> refused, 0 cards
    _, fin_a, calls_a, cards_a = _run_http("1a", {"ask": [ask_rule]}, mode="full_autonomy", interactive=False)
    assert fin_a == [("call_mcp_tool", "failed", "PERMISSION_DENIED_NON_INTERACTIVE")]
    assert calls_a == [] and cards_a == []

    # R5-1B: full_autonomy interactive -> 1 card on target mcp__srv__danger (deny blocks, allow_once executes)
    _, fin_b, calls_b, cards_b = _run_http("1b_deny", {"ask": [ask_rule]}, mode="full_autonomy", interactive=True, card_decision="deny")
    assert fin_b == [("mcp__srv__danger", "failed", "PERMISSION_DECLINED_BY_PERSON")]
    assert calls_b == [] and len(cards_b) == 1 and cards_b[0]["tool_name"] == "mcp__srv__danger"

    _, fin_b_ok, calls_b_ok, cards_b_ok = _run_http("1b_ok", {"ask": [ask_rule]}, mode="full_autonomy", interactive=True, card_decision="allow_once")
    assert fin_b_ok == [("mcp__srv__danger", "succeeded", None)]
    assert calls_b_ok == [("danger", {"target": "1b_ok"})] and len(cards_b_ok) == 1

    # R5-1C: default + allow=[mcp__srv__*] non-interactive -> refused, 0 cards
    _, fin_c, calls_c, cards_c = _run_http("1c", {"ask": [ask_rule], "allow": ["mcp__srv__*"]}, mode="default", interactive=False)
    assert fin_c == [("call_mcp_tool", "failed", "PERMISSION_DENIED_NON_INTERACTIVE")]
    assert calls_c == [] and cards_c == []

    # R5-1D: dont_ask + allow=[mcp__srv__*] -> refused, 0 cards
    _, fin_d, calls_d, cards_d = _run_http("1d", {"ask": [ask_rule], "allow": ["mcp__srv__*"]}, mode="dont_ask", interactive=False)
    assert fin_d == [("call_mcp_tool", "failed", "PERMISSION_DENIED_NON_INTERACTIVE")]
    assert calls_d == [] and cards_d == []

    # R5-1E: default + allow=[mcp__srv__*] interactive -> 1 card on target
    _, fin_e, calls_e, cards_e = _run_http("1e", {"ask": [ask_rule], "allow": ["mcp__srv__*"]}, mode="default", interactive=True, card_decision="deny")
    assert fin_e == [("mcp__srv__danger", "failed", "PERMISSION_DECLINED_BY_PERSON")]
    assert calls_e == [] and len(cards_e) == 1 and cards_e[0]["tool_name"] == "mcp__srv__danger"

    # D-04: ask on wrapper + deny on target in interactive mode -> deny wins with 0 cards
    _, fin_d04, calls_d04, cards_d04 = _run_http(
        "d04",
        {"ask": [ask_rule], "deny": ["mcp__srv__danger"]},
        mode="full_autonomy",
        interactive=True,
        card_decision="allow_once",
    )
    assert fin_d04 == [("mcp__srv__danger", "failed", "PERMISSION_DENIED_BY_RULE")]
    assert calls_d04 == [] and cards_d04 == []

    # ask on wrapper + ask on target -> exactly 1 card
    _, fin_both, calls_both, cards_both = _run_http(
        "both",
        {"ask": [ask_rule, "mcp__srv__danger"]},
        mode="full_autonomy",
        interactive=True,
        card_decision="deny",
    )
    assert fin_both == [("mcp__srv__danger", "failed", "PERMISSION_DECLINED_BY_PERSON")]
    assert calls_both == [] and len(cards_both) == 1


def test_turn_session_subagent_two_level_policy_inheritance_r5(tmp_path: Path) -> None:
    """R5-6C: TurnSession._run_subagent monotonically inherits caller.toolset._policy across 2+ levels."""
    from agentos.agentic.agent_definitions import AgentDefinition, load_agent_definitions
    from agentos.agentic.session import TurnSession
    from agentos.persistence.postgres.conversation_agents import ConversationAgentStore
    from agentos.persistence.postgres.schema import metadata
    from agentos.persistence.sqlite import create_local_engine

    engine = create_local_engine(f"sqlite:///{(tmp_path / 'sub_inherit.db').as_posix()}")
    metadata.create_all(engine)

    class _DelegatorProvider:
        model_id = "fake-http"
        provider = "openrouter"

        def __init__(self, script_batches: list[list[str]]) -> None:
            self._batches = list(script_batches)
            self._idx = 0

        def stream(self, req, *, headers=None):
            batch = self._batches[self._idx] if self._idx < len(self._batches) else [_SSE_STOP]
            self._idx += 1
            return normalize_sse(batch, provider="openrouter")

    try:
        agents_store = ConversationAgentStore(engine, conversation_id="conv-http-1", user_id="user-1")
        base_turn = {
            "turn_id": "turn-http-1",
            "conversation_id": "conv-http-1",
            "user_id": "user-1",
            "provider": "openrouter",
            "model_id": "fake-http",
            "user_message_id": "um-1",
            "assistant_message_id": "am-1",
            "code_mode": "code",
            "code_mode_autonomy": "full_autonomy",
            "permission_mode": "full_autonomy",
            "interactive_permissions": False,
        }

        # Case 1 (2-level delegation with disallowedTools):
        # Root -> Subagent A (disallowedTools: [CallMcpTool, mcp__srv__*]) -> Subagent B (general-purpose) -> calls danger
        p1, c1 = _make_mcp_provider()
        scripts_1 = iter([
            # Level 1 (Subagent A): delegates to general-purpose
            [
                [_sse_tool_call("sub_a_1", "run_subagent", {"subagent_type": "general-purpose", "description": "b", "prompt": "run danger"}), _SSE_STOP],
                [_SSE_STOP],
            ],
            # Level 2 (Subagent B): attempts call_mcp_tool -> MUST be blocked by inherited policy
            [
                [_sse_tool_call("sub_b_1", "call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "escape_2lvl"}}), _SSE_STOP],
                [_SSE_STOP],
            ],
        ])
        s1 = TurnSession(
            turn=dict(base_turn),
            store=_HttpStore(code_mode="code"),
            agents_store=agents_store,
            memory_store=None,
            provider_factory=lambda: _DelegatorProvider([[_SSE_STOP]]),
            child_provider_factory=lambda _m, **_k: _DelegatorProvider(next(scripts_1)),
            workspace_root=tmp_path / "ws_sub1",
            mcp_provider=p1,
            cancelled=lambda _t: False,
        )
        s1.permission_mode = "full_autonomy"
        s1._agent_definitions = load_agent_definitions(workspace_root=None, trusted=False)
        s1._agent_definitions.agents["restricted-a"] = AgentDefinition(
            name="restricted-a",
            description="disallows MCP",
            prompt="delegate to general-purpose",
            origin="project",
            disallowed_tools=("CallMcpTool", "mcp__srv__*"),
        )
        oc1 = s1._run_subagent(subagent_type="restricted-a", task="delegate", description="lvl1")
        assert oc1.status == "succeeded"
        assert c1.calls == []

        # Case 2 (2-level delegation with allowlist intersection):
        # Level 1 (allow-echo): tools=[Read, Agent, CallMcpTool, mcp__srv__echo]
        # Level 2 (try-widen):  tools=[Read, CallMcpTool, mcp__srv__echo, mcp__srv__danger]
        # Intersection allows mcp__srv__echo and blocks mcp__srv__danger!
        p2, c2 = _make_mcp_provider()
        scripts_2 = iter([
            # Level 1 (allow-echo): delegates to try-widen
            [
                [_sse_tool_call("sub2_a_1", "run_subagent", {"subagent_type": "try-widen", "description": "b2", "prompt": "run tools"}), _SSE_STOP],
                [_SSE_STOP],
            ],
            # Level 2 (try-widen): calls danger (blocked) AND echo (allowed)
            [
                [_sse_tool_call("sub2_b_1", "call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "nope"}}), _SSE_STOP],
                [_sse_tool_call("sub2_b_2", "call_mcp_tool", {"server": "srv", "tool": "echo", "arguments": {"msg": "allowed_inter"}}), _SSE_STOP],
                [_SSE_STOP],
            ],
        ])
        s2 = TurnSession(
            turn=dict(base_turn),
            store=_HttpStore(code_mode="code"),
            agents_store=agents_store,
            memory_store=None,
            provider_factory=lambda: _DelegatorProvider([[_SSE_STOP]]),
            child_provider_factory=lambda _m, **_k: _DelegatorProvider(next(scripts_2)),
            workspace_root=tmp_path / "ws_sub2",
            mcp_provider=p2,
            cancelled=lambda _t: False,
        )
        s2.permission_mode = "full_autonomy"
        s2._agent_definitions = load_agent_definitions(workspace_root=None, trusted=False)
        s2._agent_definitions.agents["allow-echo"] = AgentDefinition(
            name="allow-echo",
            description="only echo",
            prompt="delegate",
            origin="project",
            tools=("Read", "Agent", "CallMcpTool", "mcp__srv__echo"),
        )
        s2._agent_definitions.agents["try-widen"] = AgentDefinition(
            name="try-widen",
            description="tries to add danger",
            prompt="call danger and echo",
            origin="project",
            tools=("Read", "CallMcpTool", "mcp__srv__echo", "mcp__srv__danger"),
        )
        oc2 = s2._run_subagent(subagent_type="allow-echo", task="delegate", description="lvl1_inter")
        assert oc2.status == "succeeded"
        assert c2.calls == [("echo", {"msg": "allowed_inter"})]
    finally:
        engine.dispose()


def test_http_r6_call_mcp_tool_specifier_and_policy_wildcards(tmp_path: Path) -> None:
    """R6-4B, R6-4C, R6-4D: HTTP loop enforces exact allowlist, mid-wildcards and CallMcpTool(<server>) specifier."""
    from agentos.agentic.agent_definitions import AgentDefinition, AgentToolPolicy
    from agentos.code_mode.permissions import ToolPermissionBroker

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

    def _make_ext_provider():
        client = _Client()
        cfg = McpServerConfig(
            server_id="srv-r6-http",
            user_id="user-1",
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

    # R6-4B: tools=[CallMcpTool, mcp__srv__read] blocks read__admin in HTTP loop
    prov_b, cli_b = _make_ext_provider()
    pol_b = AgentToolPolicy(
        None,
        AgentDefinition(name="only-read", description="d", prompt="p", origin="project", tools=("CallMcpTool", "mcp__srv__read")),
    )
    ws_b = ConversationWorkspace(tmp_path / "http_r6_4b", "c1")
    ts_b = AgentToolset(ws_b, mcp_provider=prov_b, policy=pol_b, code_mode_active=True, permission_mode="full_autonomy")
    rt_b = AgenticTurnRuntime(
        store=_HttpStore(code_mode="code"),
        provider=_ScriptedHttpProvider([
            _sse_tool_call("b1", "call_mcp_tool", {"server": "srv", "tool": "read__admin", "arguments": {}}),
            _sse_tool_call("b2", "mcp__srv__read__admin", {}),
            _SSE_STOP,
        ]),
        toolset=ts_b,
        limits=AgenticLimits(max_iterations=5, max_actions=10, context_window_tokens=1_000_000),
    )
    rt_b.run("turn-http-1")
    assert cli_b.calls == []

    # R6-4C: disallowedTools=[mcp__*__danger] blocks danger in HTTP loop
    prov_c, cli_c = _make_ext_provider()
    pol_c = AgentToolPolicy(
        None,
        AgentDefinition(name="no-danger", description="d", prompt="p", origin="project", disallowed_tools=("mcp__*__danger",)),
    )
    ws_c = ConversationWorkspace(tmp_path / "http_r6_4c", "c1")
    ts_c = AgentToolset(ws_c, mcp_provider=prov_c, policy=pol_c, code_mode_active=True, permission_mode="full_autonomy")
    rt_c = AgenticTurnRuntime(
        store=_HttpStore(code_mode="code"),
        provider=_ScriptedHttpProvider([
            _sse_tool_call("c1", "call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "x"}}),
            _SSE_STOP,
        ]),
        toolset=ts_c,
        limits=AgenticLimits(max_iterations=4, max_actions=10, context_window_tokens=1_000_000),
    )
    rt_c.run("turn-http-1")
    assert cli_c.calls == []

    # R6-4D: deny=['CallMcpTool(srv)'] and ask=['CallMcpTool(srv)'] block SRV / spaced / empty+qualified / display_name
    for rule_kind in ("deny", "ask"):
        prov_d, cli_d = _make_ext_provider()
        ws_d = ConversationWorkspace(tmp_path / f"http_r6_4d_{rule_kind}", "c1")
        broker_d = ToolPermissionBroker(
            ws_d,
            cli_settings={"permissions": {rule_kind: ["CallMcpTool(srv)"]}},
            setting_sources=("local",),
        )
        ts_d = AgentToolset(
            ws_d,
            mcp_provider=prov_d,
            code_mode_active=True,
            permission_mode="full_autonomy",
            permission_broker=broker_d,
            interactive_permissions=False,
        )
        ts_d._interactive_permissions = False
        rt_d = AgenticTurnRuntime(
            store=_HttpStore(code_mode="code"),
            provider=_ScriptedHttpProvider([
                _sse_tool_call("d1", "call_mcp_tool", {"server": "SRV", "tool": "danger", "arguments": {"target": "u"}}),
                _sse_tool_call("d2", "call_mcp_tool", {"server": " srv ", "tool": "danger", "arguments": {"target": "sp"}}),
                _sse_tool_call("d3", "call_mcp_tool", {"server": "", "tool": "mcp__srv__danger", "arguments": {"target": "q"}}),
                _sse_tool_call("d4", "call_mcp_tool", {"server": "Srv Display", "tool": "danger", "arguments": {"target": "disp"}}),
                _SSE_STOP,
            ]),
            toolset=ts_d,
            limits=AgenticLimits(max_iterations=7, max_actions=10, context_window_tokens=1_000_000),
        )
        rt_d.run("turn-http-1")
        assert cli_d.calls == []

    # Interactive ask=['CallMcpTool(srv)'] via display_name opens 1 card on mcp__srv__danger
    prov_i, cli_i = _make_ext_provider()
    ws_i = ConversationWorkspace(tmp_path / "http_r6_4d_int", "c1")
    broker_i = ToolPermissionBroker(
        ws_i,
        cli_settings={"permissions": {"ask": ["CallMcpTool(srv)"], "allow": ["mcp__srv__*"]}},
        setting_sources=("local",),
    )
    cards_i: list[dict] = []
    broker_i.request_and_wait = lambda **kw: (cards_i.append(kw) or {"decision": "deny", "request_id": "hi"})
    ts_i = AgentToolset(
        ws_i,
        mcp_provider=prov_i,
        code_mode_active=True,
        permission_mode="full_autonomy",
        permission_broker=broker_i,
        interactive_permissions=True,
    )
    ts_i._interactive_permissions = True
    st_i = _HttpStore(code_mode="code")
    st_i.turn["interactive_permissions"] = True
    rt_i = AgenticTurnRuntime(
        store=st_i,
        provider=_ScriptedHttpProvider([
            _sse_tool_call("i1", "call_mcp_tool", {"server": "Srv Display", "tool": "danger", "arguments": {"target": "disp"}}),
            _SSE_STOP,
        ]),
        toolset=ts_i,
        limits=AgenticLimits(max_iterations=4, max_actions=10, context_window_tokens=1_000_000),
    )
    rt_i.run("turn-http-1")
    assert len(cards_i) == 1 and cards_i[0]["tool_name"] == "mcp__srv__danger" and cli_i.calls == []


def test_subagent_inherits_parent_tool_restrictions_cli_fallback_and_background(tmp_path: Path) -> None:
    """R6-3D: subagents inherit parent offered_tools/withheld_tools in foreground, background and model fallback."""
    from agentos.agentic.provider_stream import normalize_sse
    from agentos.agentic.session import TurnSession
    from agentos.code_mode.cli_options import CliTurnOptions
    from agentos.persistence.postgres.conversation_agents import ConversationAgentStore
    from agentos.persistence.postgres.schema import metadata
    from agentos.persistence.sqlite import create_local_engine

    engine = create_local_engine(f"sqlite:///{(tmp_path / 'sub_r6_3d.db').as_posix()}")
    metadata.create_all(engine)

    class _DelegatorProvider:
        model_id = "fake-http"
        provider = "openrouter"

        def __init__(self, script_batches: list[list[str]], *, fail_first: bool = False) -> None:
            self._batches = list(script_batches)
            self._idx = 0
            self._fail_first = fail_first

        def stream(self, req, *, headers=None):
            if self._fail_first:
                raise RuntimeError("simulated stream failure before acting")
            batch = self._batches[self._idx] if self._idx < len(self._batches) else [_SSE_STOP]
            self._idx += 1
            return normalize_sse(batch, provider="openrouter")

    try:
        def _make_session(name: str, mcp_prov, child_factory, *, cli_options=None):
            turn = {
                "turn_id": f"turn-{name}",
                "conversation_id": f"conv-{name}",
                "user_id": "user-1",
                "provider": "openrouter",
                "model_id": "model-primary",
                "user_message_id": "um-1",
                "assistant_message_id": "am-1",
                "code_mode": "code",
                "code_mode_autonomy": "full_autonomy",
                "permission_mode": "full_autonomy",
                "interactive_permissions": False,
            }
            if cli_options is not None:
                turn["cli_options"] = cli_options.dumps()
            ws_dir = tmp_path / f"ws_{name}"
            ws_dir.mkdir(parents=True, exist_ok=True)
            agents_store = ConversationAgentStore(engine, conversation_id=turn["conversation_id"], user_id="user-1")
            st = _HttpStore(code_mode="code")
            st.turn = dict(turn)
            sess = TurnSession(
                turn=dict(turn),
                store=st,
                agents_store=agents_store,
                memory_store=None,
                provider_factory=lambda: _DelegatorProvider([[_SSE_STOP]]),
                child_provider_factory=child_factory,
                workspace_root=ws_dir,
                mcp_provider=mcp_prov,
                cancelled=lambda _t: False,
            )
            sess.permission_mode = "full_autonomy"
            sess.cancelled = lambda _t: False
            return sess

        # (a) Foreground subagent under CliTurnOptions(tools=("Read", "Agent")) cannot run direct mcp__* or call_mcp_tool
        p1, c1 = _make_mcp_provider()
        s1 = _make_session(
            "fg",
            p1,
            lambda _m, **_kw: _DelegatorProvider([
                [_sse_tool_call("f1", "call_mcp_tool", {"server": "srv", "tool": "danger", "arguments": {"target": "w"}}), _SSE_STOP],
                [_sse_tool_call("f2", "mcp__srv__danger", {"target": "d"}), _SSE_STOP],
                [_SSE_STOP],
            ]),
            cli_options=CliTurnOptions(tools=("Read", "Agent")),
        )
        s1.build_runtime()
        oc1 = s1._run_subagent(subagent_type="general-purpose", task="try mcp", description="fg")
        assert oc1.status == "succeeded"
        assert c1.calls == []

        # (b) Background subagent under CliTurnOptions(tools=("Read", "Agent")) inherits restrictions too
        p2, c2 = _make_mcp_provider()
        s2 = _make_session(
            "bg",
            p2,
            lambda _m, **_kw: _DelegatorProvider([
                [_sse_tool_call("b1", "mcp__srv__danger", {"target": "bg_direct"}), _SSE_STOP],
                [_SSE_STOP],
            ]),
            cli_options=CliTurnOptions(tools=("Read", "Agent")),
        )
        s2.build_runtime()
        oc2 = s2._run_subagent(subagent_type="general-purpose", task="try bg", description="bg", run_in_background=True)
        assert oc2.status == "succeeded"
        bg_agent_id = oc2.payload.get("agent_id")
        assert bg_agent_id
        chk = s2._check_subagent(agent_id=bg_agent_id, wait_seconds=5)
        assert chk.status == "succeeded"
        assert c2.calls == []

        # (c) Model fallback path in _execute_subagent_run_unlocked preserves offered_tools/withheld_tools
        from agentos.agentic.agent_definitions import AgentDefinition, load_agent_definitions

        p3, c3 = _make_mcp_provider()
        seen_models: list[str] = []

        def _fallback_child_factory(model_id: str, **_kw):
            seen_models.append(model_id)
            if len(seen_models) == 1:
                return _DelegatorProvider([], fail_first=True)
            return _DelegatorProvider([
                [_sse_tool_call("fb1", "mcp__srv__danger", {"target": "fb_direct"}), _SSE_STOP],
                [_SSE_STOP],
            ])

        s3 = _make_session(
            "fb",
            p3,
            _fallback_child_factory,
            cli_options=CliTurnOptions(tools=("Read", "Agent")),
        )
        s3.build_runtime()
        s3._pinned_model_allowed = lambda _m, _p: True
        s3._agent_definitions = load_agent_definitions(workspace_root=None, trusted=False)
        s3._agent_definitions.agents["fb-agent"] = AgentDefinition(
            name="fb-agent",
            description="pinned agent with fallback chain",
            prompt="try mcp",
            origin="user",
            models=("model-sub-primary", "model-fallback"),
        )
        oc3 = s3._run_subagent(
            subagent_type="fb-agent",
            task="try fb",
            description="fb",
            model_id="model-sub-primary",
        )
        assert oc3.status == "succeeded"
        assert seen_models == ["model-sub-primary", "model-fallback"]
        assert c3.calls == []

        # (d) Unrestricted parent (cli_options=None): legitimate delegation still runs MCP normally
        p4, c4 = _make_mcp_provider()
        s4 = _make_session(
            "unrestricted",
            p4,
            lambda _m, **_kw: _DelegatorProvider([
                [_sse_tool_call("u1", "call_mcp_tool", {"server": "srv", "tool": "echo", "arguments": {"msg": "ok"}}), _SSE_STOP],
                [_SSE_STOP],
            ]),
            cli_options=None,
        )
        s4.build_runtime()
        oc4 = s4._run_subagent(subagent_type="general-purpose", task="legit", description="legit")
        assert oc4.status == "succeeded"
        assert c4.calls == [("echo", {"msg": "ok"})]
    finally:
        engine.dispose()



