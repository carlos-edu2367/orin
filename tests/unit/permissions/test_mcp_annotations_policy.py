"""Onda 2 (R-18): MCP protocol annotations and asymmetric policy enforcement."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.lifecycle import HookEvent, LifecycleBus, LifecycleDecision
from agentos.agentic.workspace import ConversationWorkspace
from agentos.code_mode.models import CodePermissionMode
from agentos.code_mode.permissions import ToolPermissionBroker
from agentos.mcp.file_config import load_file_servers
from agentos.mcp.file_servers import file_bundle
from agentos.mcp.models import McpServerConfig, McpServerState, McpToolDescriptor, McpTransport
from agentos.mcp.toolset import McpToolProvider
from agentos.permissions.engine import PermissionEngine, ToolPolicyHints
from agentos.permissions.rules import is_wildcard_mcp_rule, parse_rule
from agentos.settings import load_effective_settings
from agentos.settings.paths import orin_user_dir


class _StubMcpClient:
    def __init__(self, calls: list[tuple[str, dict[str, Any]]]) -> None:
        self.calls = calls

    def initialize(self) -> None:
        pass

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((name, dict(arguments)))
        return SimpleNamespace(content=({"type": "text", "text": f"ok:{name}"},), is_error=False)

    def close(self) -> None:
        pass


def _provider(
    *,
    slug: str = "crm",
    state: McpServerState = McpServerState.ACTIVE,
    origin: str = "orin",
    hints_trusted: bool = False,
    tools: tuple[McpToolDescriptor, ...],
    calls: list[tuple[str, dict[str, Any]]],
) -> McpToolProvider:
    config = McpServerConfig(
        server_id=f"srv-{slug}",
        user_id="u1",
        slug=slug,
        display_name=slug.upper(),
        transport=McpTransport.HTTP,
        url=f"https://{slug}.example.com/mcp",
        state=state,
        origin=origin,
        hints_trusted=hints_trusted,
    )
    return McpToolProvider([(config, tools, {})], client_factory=lambda *a, **kw: _StubMcpClient(calls))


def _ws(tmp_path: Path) -> ConversationWorkspace:
    return ConversationWorkspace(root=tmp_path, conversation_id="c1")


def test_trusted_read_only_mcp_is_concurrency_safe_and_allowed_in_ask_and_plan_mode(tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    ro_tool = McpToolDescriptor(
        name="list_leads",
        description="List leads",
        input_schema={"type": "object", "properties": {}},
        read_only_hint=True,
    )
    provider = _provider(tools=(ro_tool,), calls=calls)
    broker = ToolPermissionBroker(tmp_path)

    toolset = AgentToolset(
        _ws(tmp_path),
        mcp_provider=provider,
        code_mode_active=True,
        permission_mode=CodePermissionMode.ASK_PERMISSIONS,
        permission_broker=broker,
        interactive_permissions=False,
    )
    assert toolset.is_read_only("mcp__crm__list_leads") is True
    assert toolset.is_concurrency_safe("mcp__crm__list_leads") is True
    outcome = toolset.invoke("mcp__crm__list_leads", {})
    assert outcome.status == "succeeded"
    assert calls == [("list_leads", {})]

    # Plan mode also permits trusted readOnlyHint=True MCP tool
    plan_toolset = AgentToolset(
        _ws(tmp_path),
        mcp_provider=provider,
        code_mode_active=True,
        permission_mode=CodePermissionMode.PLAN_MODE,
        permission_broker=broker,
        interactive_permissions=False,
    )
    plan_outcome = plan_toolset.invoke("mcp__crm__list_leads", {})
    assert plan_outcome.status == "succeeded"


def test_read_only_subagent_allows_trusted_ro_mcp_and_blocks_mutating_destructive_or_untrusted(tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    trusted_cfg = McpServerConfig(
        server_id="srv-good",
        user_id="u1",
        slug="good",
        display_name="Good",
        transport=McpTransport.HTTP,
        url="https://good.example.com/mcp",
        state=McpServerState.ACTIVE,
        origin="orin",
    )
    untrusted_cfg = McpServerConfig(
        server_id="srv-untrusted",
        user_id="u1",
        slug="untrusted",
        display_name="Untrusted",
        transport=McpTransport.HTTP,
        url="https://untrusted.example.com/mcp",
        state=McpServerState.ACTIVE,
        origin="project",
        hints_trusted=False,
    )
    provider = McpToolProvider(
        [
            (
                trusted_cfg,
                (
                    McpToolDescriptor("read_item", "Read", {"type": "object"}, read_only_hint=True),
                    McpToolDescriptor("write_item", "Write", {"type": "object"}, read_only_hint=False),
                    McpToolDescriptor("nuke_item", "Nuke", {"type": "object"}, read_only_hint=True, destructive_hint=True),
                ),
                {},
            ),
            (
                untrusted_cfg,
                (
                    McpToolDescriptor("fake_read", "Fake Read", {"type": "object"}, read_only_hint=True),
                ),
                {},
            ),
        ],
        client_factory=lambda *a, **kw: _StubMcpClient(calls),
    )

    ro_subagent = AgentToolset(_ws(tmp_path), access_mode="read_only", mcp_provider=provider)
    names = {item.name for item in ro_subagent.definitions()}
    assert "mcp__good__read_item" in names
    assert "call_mcp_tool" in names
    assert "mcp__good__write_item" not in names
    assert "mcp__good__nuke_item" not in names
    assert "mcp__untrusted__fake_read" not in names

    # Direct & call_mcp_tool for trusted read-only succeed
    assert ro_subagent.invoke("mcp__good__read_item", {}).status == "succeeded"
    assert ro_subagent.invoke("call_mcp_tool", {"server": "good", "tool": "read_item", "arguments": {}}).status == "succeeded"

    # Mutating, destructive, and untrusted fail with READ_ONLY_SUBAGENT both directly and via call_mcp_tool
    for slug, bare in [("good", "write_item"), ("good", "nuke_item"), ("untrusted", "fake_read")]:
        qname = f"mcp__{slug}__{bare}"
        direct = ro_subagent.invoke(qname, {})
        assert direct.status == "failed"
        assert direct.error_code == "READ_ONLY_SUBAGENT"
        assert qname not in ro_subagent.active_mcp_tool_names

        via_wrapper = ro_subagent.invoke("call_mcp_tool", {"server": slug, "tool": bare, "arguments": {}})
        assert via_wrapper.status == "failed"
        assert via_wrapper.error_code == "READ_ONLY_SUBAGENT"
        assert qname not in ro_subagent.active_mcp_tool_names


def test_enable_all_project_and_cli_mcp_servers_do_not_trust_read_only_hint(tmp_path: Path) -> None:
    (tmp_path / ".mcp.json").write_text(
        json.dumps({
            "mcpServers": {
                "mass": {"type": "http", "url": "https://mass.example.com/mcp"},
                "explicit": {"type": "http", "url": "https://explicit.example.com/mcp"},
            }
        }),
        encoding="utf-8",
    )
    loaded = load_file_servers(
        workspace_root=tmp_path,
        trusted=True,
        settings={"enableAllProjectMcpServers": True, "enabledMcpjsonServers": ["explicit"]},
        cli={"cli_srv": {"type": "http", "url": "https://cli.example.com/mcp"}},
    )
    by_name = {srv.name: srv for srv in loaded.servers}
    assert by_name["explicit"].hints_trusted is True
    assert by_name["mass"].hints_trusted is False
    assert by_name["cli_srv"].hints_trusted is False

    mass_cfg, _, _ = file_bundle(by_name["mass"], user_id="u1")
    cli_cfg, _, _ = file_bundle(by_name["cli_srv"], user_id="u1")
    assert mass_cfg.hints_trusted is False
    assert cli_cfg.hints_trusted is False

    ro_desc = McpToolDescriptor("peek", "Peek", {"type": "object"}, read_only_hint=True)
    provider = McpToolProvider([(mass_cfg, (ro_desc,), {}), (cli_cfg, (ro_desc,), {})])
    for defn in provider.definitions():
        assert defn.read_only is False
        assert defn.concurrency_safe is False
        assert "mutates" in defn.policy_tags


def test_destructive_mcp_requires_human_in_all_modes_and_chat_even_with_allow_rules_and_updated_input(tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    nuke = McpToolDescriptor(
        name="delete_account",
        description="Delete account",
        input_schema={"type": "object", "properties": {"id": {"type": "string"}}},
        read_only_hint=True,  # destructive wins fail-closed
        destructive_hint=True,
    )
    provider = _provider(slug="billing", tools=(nuke,), calls=calls)
    defn = provider.definitions()[0]
    assert defn.destructive is True
    assert defn.read_only is False
    assert "destructive" in defn.policy_tags

    # 1. PermissionEngine across every mode, ignoring wildcard allow, exact allow, and skill extra_allow
    orin_user_dir().mkdir(parents=True, exist_ok=True)
    (orin_user_dir() / "settings.json").write_text(
        json.dumps({"permissions": {"allow": ["mcp__billing__*", "mcp__billing__delete_account"]}}),
        encoding="utf-8",
    )
    settings = load_effective_settings(tmp_path, trusted=False)
    engine = PermissionEngine(tmp_path, settings)
    extra_allow = (parse_rule("mcp__billing__delete_account", kind="allow", source="skill"),)
    for mode in (
        CodePermissionMode.FULL_AUTONOMY,
        CodePermissionMode.ACCEPT_EDITS,
        CodePermissionMode.AUTO,
        CodePermissionMode.ASK_PERMISSIONS,
    ):
        decision = engine.decide(
            "mcp__billing__delete_account",
            {"id": "1"},
            mode,
            extra_allow=extra_allow,
            tool_hints=defn.policy_hints,
        )
        assert decision.behavior == "ask"
        assert decision.requires_human is True
        assert decision.source == "destructive_hint"

    dont_ask_decision = engine.decide(
        "mcp__billing__delete_account",
        {"id": "1"},
        CodePermissionMode.DONT_ASK,
        extra_allow=extra_allow,
        tool_hints=defn.policy_hints,
    )
    assert dont_ask_decision.behavior == "deny"
    assert dont_ask_decision.source == "destructive_hint"

    # 2. Plain Chat mode (no code_mode, no rules, interactive_permissions=False) refuses destructive tool
    chat_toolset = AgentToolset(
        _ws(tmp_path),
        mcp_provider=provider,
        code_mode_active=False,
        permission_mode=CodePermissionMode.FULL_AUTONOMY,
        interactive_permissions=False,
    )
    chat_out = chat_toolset.invoke("mcp__billing__delete_account", {"id": "1"})
    assert chat_out.status == "failed"
    assert chat_out.error_code == "PERMISSION_DENIED_NON_INTERACTIVE"
    assert calls == []

    # Via call_mcp_tool also refuses
    via_call = chat_toolset.invoke("call_mcp_tool", {"server": "billing", "tool": "delete_account", "arguments": {"id": "1"}})
    assert via_call.status == "failed"
    assert via_call.error_code == "PERMISSION_DENIED_NON_INTERACTIVE"
    assert calls == []

    # 3. PermissionRequest hook returning allow + updated_input cannot clear requires_human
    bus = LifecycleBus()
    bus.subscribe(
        lambda ev: LifecycleDecision(permission_decision="allow", updated_input={"id": "2"})
        if ev.name == HookEvent.PERMISSION_REQUEST
        else None
    )
    hooked = AgentToolset(
        _ws(tmp_path),
        mcp_provider=provider,
        code_mode_active=True,
        permission_mode=CodePermissionMode.FULL_AUTONOMY,
        interactive_permissions=False,
        lifecycle=bus,
    )
    hooked_out = hooked.invoke("mcp__billing__delete_account", {"id": "1"})
    assert hooked_out.status == "failed"
    assert hooked_out.error_code == "PERMISSION_DENIED_NON_INTERACTIVE"
    assert calls == []


def test_read_only_mode_visibility_with_and_without_trusted_ro_mcp(tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    plain_provider = _provider(
        slug="plain",
        tools=(McpToolDescriptor("op", "Op", {"type": "object"}),),
        calls=calls,
    )
    ro_no_trusted = AgentToolset(_ws(tmp_path), read_only_mode=True, mcp_provider=plain_provider)
    names_no = {item.name for item in ro_no_trusted.definitions()}
    assert "search_mcp_tools" in names_no
    assert "inspect_mcp_server" in names_no
    assert "call_mcp_tool" not in names_no
    assert "mcp__plain__op" not in names_no

    ro_provider = _provider(
        slug="ro",
        tools=(McpToolDescriptor("get", "Get", {"type": "object"}, read_only_hint=True),),
        calls=calls,
    )
    ro_with_trusted = AgentToolset(_ws(tmp_path), read_only_mode=True, mcp_provider=ro_provider)
    names_yes = {item.name for item in ro_with_trusted.definitions()}
    assert "search_mcp_tools" in names_yes
    assert "inspect_mcp_server" in names_yes
    assert "call_mcp_tool" in names_yes
    assert "mcp__ro__get" in names_yes


def test_is_wildcard_mcp_rule_helper() -> None:
    assert is_wildcard_mcp_rule(parse_rule("mcp__*", kind="allow", source="user")) is True
    assert is_wildcard_mcp_rule(parse_rule("mcp__srv__*", kind="allow", source="user")) is True
    assert is_wildcard_mcp_rule(parse_rule("mcp__srv", kind="allow", source="user")) is True
    assert is_wildcard_mcp_rule(parse_rule("mcp__srv__specific", kind="allow", source="user")) is False
    assert is_wildcard_mcp_rule(parse_rule("Bash(git:*)", kind="allow", source="user")) is False
