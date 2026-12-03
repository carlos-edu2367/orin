"""Tests for MCP server tool_allowlist enforcement and enabled-toggle preservation (R-03)."""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine, update

from agentos.mcp.models import McpServerConfig, McpServerState, McpToolDescriptor, McpTransport
from agentos.mcp.service import McpServerService, McpServiceError
from agentos.mcp.toolset import McpToolProvider
from agentos.persistence.postgres.schema import mcp_server_tools, metadata


@pytest.fixture()
def service(monkeypatch: pytest.MonkeyPatch) -> McpServerService:
    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", "wYIYy1yzr2r_LRw2P0FE8zpO6zRQmYtP6cn0FdOtBOA=")
    engine = create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(engine)
    return McpServerService(engine)


def _proposal(**overrides):
    return {
        "user_id": "u1",
        "display_name": "Demo MCP",
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", "@example/demo-mcp"],
        "secret_names": ["DEMO_TOKEN"],
        **overrides,
    }


def _tools(*names: str) -> tuple[McpToolDescriptor, ...]:
    return tuple(
        McpToolDescriptor(name=name, description=f"Tool {name}", input_schema={"type": "object"})
        for name in names
    )


def test_active_servers_enforces_tool_allowlist_including_empty(service: McpServerService) -> None:
    discovered = _tools("read_only", "write_data", "delete_all")

    # 1) Server with non-empty tool_allowlist exposes only listed tools
    restricted = service.propose(_proposal(display_name="Restricted", tool_allowlist=["read_only"]))
    assert restricted["tool_allowlist"] == ["read_only"]
    service.approve(
        user_id="u1",
        server_id=restricted["server_id"],
        secrets={"DEMO_TOKEN": "tok1"},
        connect=lambda _cfg, _sec: ("2025-06-18", discovered),
    )

    # 2) Server with empty tool_allowlist=() exposes 0 tools (distinct from None)
    empty_allow = service.propose(_proposal(display_name="EmptyAllow", tool_allowlist=[]))
    assert empty_allow["tool_allowlist"] == []
    service.approve(
        user_id="u1",
        server_id=empty_allow["server_id"],
        secrets={"DEMO_TOKEN": "tok2"},
        connect=lambda _cfg, _sec: ("2025-06-18", discovered),
    )

    # 3) Server with tool_allowlist=None exposes all enabled tools
    unrestricted = service.propose(_proposal(display_name="Unrestricted"))
    assert unrestricted["tool_allowlist"] is None
    service.approve(
        user_id="u1",
        server_id=unrestricted["server_id"],
        secrets={"DEMO_TOKEN": "tok3"},
        connect=lambda _cfg, _sec: ("2025-06-18", discovered),
    )

    # set_tool_enabled rejects enabling a tool outside tool_allowlist
    with pytest.raises(McpServiceError, match="tool_allowlist"):
        service.set_tool_enabled("u1", restricted["server_id"], "delete_all", enabled=True)
    with pytest.raises(McpServiceError, match="tool_allowlist"):
        service.set_tool_enabled("u1", empty_allow["server_id"], "read_only", enabled=True)

    # Even if a legacy DB row has enabled=True for a tool outside tool_allowlist,
    # active_servers() still enforces tool_allowlist
    with service.engine.begin() as conn:
        conn.execute(
            update(mcp_server_tools)
            .where(mcp_server_tools.c.server_id == restricted["server_id"], mcp_server_tools.c.name == "delete_all")
            .values(enabled=True)
        )
        conn.execute(
            update(mcp_server_tools)
            .where(mcp_server_tools.c.server_id == empty_allow["server_id"], mcp_server_tools.c.name == "read_only")
            .values(enabled=True)
        )

    active_by_slug = {cfg.slug: [t.name for t in tools] for cfg, tools, _sec in service.active_servers("u1")}
    assert active_by_slug["restricted"] == ["read_only"]
    assert active_by_slug["emptyallow"] == []
    assert active_by_slug["unrestricted"] == ["read_only", "write_data", "delete_all"]

    # Rediscovery via _replace_tools also clamps legacy enabled=True rows outside tool_allowlist back to False
    service.test(
        user_id="u1",
        slug=restricted["slug"],
        connect=lambda _cfg, _sec: ("2025-06-18", discovered),
    )
    clamped = {t["name"]: t["enabled"] for t in service.get("u1", restricted["server_id"])["tools"]}
    assert clamped == {"read_only": True, "write_data": False, "delete_all": False}

    # propose() rejects non-list tool_allowlist (such as str) instead of splitting characters
    with pytest.raises(McpServiceError, match="tool_allowlist"):
        service.propose(_proposal(display_name="BadAllow", tool_allowlist="read_only"))

    # Defense in depth: McpToolProvider enforces config.tool_allowlist even when constructed directly
    direct_cfg = McpServerConfig(
        server_id="sdirect",
        user_id="u1",
        slug="sdirect",
        display_name="DirectSrv",
        transport=McpTransport.HTTP,
        url="https://direct.example.com/mcp",
        state=McpServerState.ACTIVE,
        tool_allowlist=("read_only",),
    )
    direct_provider = McpToolProvider([(direct_cfg, discovered, {})])
    assert [d.name for d in direct_provider.definitions()] == ["mcp__sdirect__read_only"]
    assert direct_provider.server_summaries()[0]["tool_count"] == 1
    assert [doc.tool_name for doc in direct_provider.search_documents()] == ["read_only"]
    inspected = direct_provider.inspect_server("sdirect")
    assert inspected is not None and [t["name"] for t in inspected["tools"]] == ["read_only"]

    # public_summary (via list and get) propagates tool_allowlist faithfully
    listed_by_slug = {item["slug"]: item["tool_allowlist"] for item in service.list("u1")}
    assert listed_by_slug == {
        "restricted": ["read_only"],
        "emptyallow": [],
        "unrestricted": None,
    }
    assert service.get("u1", restricted["server_id"])["tool_allowlist"] == ["read_only"]
    assert service.get("u1", empty_allow["server_id"])["tool_allowlist"] == []
    assert service.get("u1", unrestricted["server_id"])["tool_allowlist"] is None


def test_replace_tools_preserves_disabled_toggle_across_test_and_activate(service: McpServerService) -> None:
    initial = _tools("keep_on", "turn_off")
    rec = service.propose(_proposal(display_name="ToggleSrv"))
    service.approve(
        user_id="u1",
        server_id=rec["server_id"],
        secrets={"DEMO_TOKEN": "tok"},
        connect=lambda _cfg, _sec: ("2025-06-18", initial),
    )

    # User disables "turn_off"
    service.set_tool_enabled("u1", rec["server_id"], "turn_off", enabled=False)
    before = {t["name"]: t["enabled"] for t in service.get("u1", rec["server_id"])["tools"]}
    assert before == {"keep_on": True, "turn_off": False}

    # Rediscovery via test() adds a new tool while preserving disabled state of "turn_off"
    expanded = _tools("keep_on", "turn_off", "newly_added")
    test_result = service.test(
        user_id="u1",
        slug=rec["slug"],
        connect=lambda _cfg, _sec: ("2025-06-18", expanded),
    )
    assert test_result["connected"] is True
    after_test = {t["name"]: t["enabled"] for t in service.get("u1", rec["server_id"])["tools"]}
    assert after_test == {"keep_on": True, "turn_off": False, "newly_added": True}

    # Rediscovery via activate_after_authorization() also preserves disabled state and enables new tools
    expanded_more = _tools("keep_on", "turn_off", "newly_added", "oauth_new")
    activated = service.activate_after_authorization(
        user_id="u1",
        server_id=rec["server_id"],
        connect=lambda _cfg, _sec: ("2025-06-18", expanded_more),
    )
    after_activate = {t["name"]: t["enabled"] for t in activated["tools"]}
    assert after_activate == {
        "keep_on": True,
        "turn_off": False,
        "newly_added": True,
        "oauth_new": True,
    }

    # For a server with tool_allowlist, newly discovered tools respect tool_allowlist while prior toggles persist
    allow_rec = service.propose(_proposal(display_name="AllowToggle", tool_allowlist=["allowed_a", "allowed_b"]))
    service.approve(
        user_id="u1",
        server_id=allow_rec["server_id"],
        secrets={"DEMO_TOKEN": "tok"},
        connect=lambda _cfg, _sec: ("2025-06-18", _tools("allowed_a", "not_allowed")),
    )
    initial_allow = {t["name"]: t["enabled"] for t in service.get("u1", allow_rec["server_id"])["tools"]}
    assert initial_allow == {"allowed_a": True, "not_allowed": False}

    service.set_tool_enabled("u1", allow_rec["server_id"], "allowed_a", enabled=False)
    service.test(
        user_id="u1",
        slug=allow_rec["slug"],
        connect=lambda _cfg, _sec: ("2025-06-18", _tools("allowed_a", "allowed_b", "not_allowed", "also_not_allowed")),
    )
    after_allow_test = {t["name"]: t["enabled"] for t in service.get("u1", allow_rec["server_id"])["tools"]}
    assert after_allow_test == {
        "allowed_a": False,
        "allowed_b": True,
        "not_allowed": False,
        "also_not_allowed": False,
    }
