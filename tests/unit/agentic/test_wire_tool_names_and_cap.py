from __future__ import annotations

import json
from typing import Any

from agentos.agentic.events import AgentActivityEventType
from agentos.agentic.provider_stream import HTTPProviderStreamTransport, NormalizedStreamItem, StreamKind
from agentos.agentic.tool_deferral import (
    DEFAULT_PROVIDER_MAX_TOOLS,
    resolve_provider_tool_cap,
    select_tools_for_request,
)
from agentos.agentic.tool_wire_names import MAX_WIRE_TOOL_NAME_LEN, WireToolNameMap, wire_tool_name
from agentos.settings.loader import load_effective_settings


def test_wire_tool_name_short_valid_names_unchanged_and_long_names_collision_free() -> None:
    assert wire_tool_name("read_file") == "read_file"
    long_a = "mcp__super_long_enterprise_connector_server__" + ("a" * 35) + "_create_record"
    long_b = "mcp__super_long_enterprise_connector_server__" + ("a" * 35) + "_delete_record"
    wire_a = wire_tool_name(long_a)
    wire_b = wire_tool_name(long_b)
    assert len(wire_a) <= MAX_WIRE_TOOL_NAME_LEN
    assert len(wire_b) <= MAX_WIRE_TOOL_NAME_LEN
    assert wire_a != wire_b

    # Invalid characters are sanitized and hashed
    weird = wire_tool_name("mcp.server/tool:v1")
    assert len(weird) <= MAX_WIRE_TOOL_NAME_LEN
    assert "/" not in weird and ":" not in weird and "." not in weird


def test_provider_stream_translates_tools_history_tool_choice_and_preserves_dict_choice() -> None:
    long_active = "mcp__enterprise_crm_connector__" + ("x" * 40) + "_list"
    long_pruned_history = "mcp__enterprise_crm_connector__" + ("y" * 40) + "_old"

    transport = HTTPProviderStreamTransport(
        provider="openai",
        base_url="https://api.openai.com/v1",
        model="gpt-4o",
        api_key="test-key",
    )
    tools = [
        {"type": "function", "function": {"name": long_active, "description": "List", "parameters": {"type": "object"}}},
    ]
    messages = [
        {"role": "user", "content": "run it"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "call_old", "type": "function", "function": {"name": long_pruned_history, "arguments": "{}"}},
            ],
        },
        {"role": "tool", "tool_call_id": "call_old", "name": long_pruned_history, "content": "done"},
    ]
    tool_choice = {"type": "function", "function": {"name": long_active}}

    wire_map = WireToolNameMap()
    _endpoint, _headers, payload = transport._request_for(
        messages,
        tools,
        tool_choice,
        requested=None,
        wire_map=wire_map,
    )

    sent_tool_name = payload["tools"][0]["function"]["name"]  # type: ignore[index]
    assert len(sent_tool_name) <= MAX_WIRE_TOOL_NAME_LEN
    assert wire_map.to_internal(sent_tool_name) == long_active

    # Dict tool_choice is preserved (never stringified with str(...)) and translated to wire name
    sent_choice = payload["tool_choice"]
    assert isinstance(sent_choice, dict)
    assert sent_choice["function"]["name"] == sent_tool_name

    # Historical tool_calls and tool message names are translated consistently even if tool is no longer in tools list
    sent_messages = payload["messages"]
    assert isinstance(sent_messages, list)
    hist_wire_name = sent_messages[1]["tool_calls"][0]["function"]["name"]
    assert len(hist_wire_name) <= MAX_WIRE_TOOL_NAME_LEN
    assert hist_wire_name == wire_map.to_wire(long_pruned_history)
    assert sent_messages[2]["name"] == hist_wire_name


def test_provider_stream_anthropic_tool_choice_and_response_reverse_translation() -> None:
    long_name = "mcp__analytics_warehouse_prod__" + ("z" * 40) + "_query"
    transport = HTTPProviderStreamTransport(
        provider="anthropic",
        base_url="https://api.anthropic.com/v1",
        model="claude-sonnet-4-6",
        api_key="test-key",
    )
    tools = [
        {"type": "function", "function": {"name": long_name, "description": "Query", "parameters": {"type": "object"}}},
    ]
    wire_map = WireToolNameMap()
    _ep, _hdr, payload = transport._request_for(
        [{"role": "user", "content": "hi"}],
        tools,
        {"type": "tool", "name": long_name},
        requested=1024,
        wire_map=wire_map,
    )
    wire_name = payload["tools"][0]["name"]  # type: ignore[index]
    assert len(wire_name) <= MAX_WIRE_TOOL_NAME_LEN
    assert payload["tool_choice"] == {"type": "tool", "name": wire_name}
    assert wire_map.to_internal(wire_name) == long_name


def test_provider_tool_cap_resolution_and_pruning(tmp_path) -> None:
    assert resolve_provider_tool_cap("ollama", env={}) == DEFAULT_PROVIDER_MAX_TOOLS["ollama"]
    assert resolve_provider_tool_cap("openai", env={}) == 128
    assert resolve_provider_tool_cap("anthropic", env={}) == 256
    assert resolve_provider_tool_cap("custom_openai_compat", env={}) == 128
    assert resolve_provider_tool_cap("openai", env={"ORIN_MAX_TOOLS_BY_PROVIDER": '{"openai": 20}'}) == 20

    settings = load_effective_settings(
        tmp_path,
        cli={"tools": {"maxPerRequestByProvider": {"openai": 12}}},
        sources=("cli",),
        trusted=True,
    )
    assert resolve_provider_tool_cap("openai", settings=settings, env={}) == 12

    schemas = [
        {"type": "function", "function": {"name": f"extra_tool_{i}"}}
        for i in range(10)
    ] + [
        {"type": "function", "function": {"name": "read_file"}},
        {"type": "function", "function": {"name": "mcp__github__search"}},
        {"type": "function", "function": {"name": "recent_tool"}},
    ]
    kept, pruned = select_tools_for_request(
        schemas,
        cap=4,
        core_tools=frozenset({"read_file"}),
        active_tools=frozenset({"mcp__github__search"}),
        recent_tools=("recent_tool",),
    )
    kept_names = [s["function"]["name"] for s in kept]
    assert len(kept) == 4
    assert "read_file" in kept_names
    assert "mcp__github__search" in kept_names
    assert "recent_tool" in kept_names
    assert len(pruned) == 9
    assert AgentActivityEventType.TOOLS_PRUNED_TO_CAP.value == "tools.pruned_to_cap"


def test_split_sse_wire_tool_name_reassembled_before_reverse_lookup() -> None:
    """NB-01: OpenAI-compatible SSE streams splitting wire_tool_name across chunks must still reverse-map."""
    import json
    from agentos.agentic.provider_stream import StreamKind

    long_name = "mcp__super_long_enterprise_server_name_with_lots_of_chars__action_alpha"
    w_full = wire_tool_name(long_name)
    assert w_full != long_name
    part1, part2 = w_full[:20], w_full[20:]

    class _FakeResp:
        status_code = 200
        headers: dict[str, str] = {}

        def __init__(self, lines: list[str]) -> None:
            self._lines = lines

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def raise_for_status(self) -> None:
            pass

        def iter_lines(self):
            yield from self._lines

    class _FakeClient:
        def __init__(self, lines: list[str]) -> None:
            self._lines = lines

        def stream(self, method: str, url: str, **kw: object):
            return _FakeResp(self._lines)

    sse_lines = [
        f'data: {json.dumps({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call_1", "function": {"name": part1, "arguments": ""}}]}}]})}',
        "",
        f'data: {json.dumps({"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": part2, "arguments": "{}"}}]}}]})}',
        "",
        'data: {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}',
        "",
        "data: [DONE]",
        "",
    ]
    transport = HTTPProviderStreamTransport(
        provider="openai",
        model="gpt-5",
        api_key="k",
        base_url="https://api.openai.com/v1",
        client=_FakeClient(sse_lines),  # type: ignore[arg-type]
    )
    items = list(
        transport.stream(
            {
                "messages": [{"role": "user", "content": "hi"}],
                "tools": [
                    {
                        "type": "function",
                        "function": {
                            "name": long_name,
                            "description": "d",
                            "parameters": {"type": "object"},
                        },
                    }
                ],
            }
        )
    )
    assembled = "".join(it.tool_name or "" for it in items if it.kind is StreamKind.TOOL_CALL)
    args = "".join(it.arguments_delta or "" for it in items if it.kind is StreamKind.TOOL_CALL)
    assert assembled == long_name
    assert args == "{}"
