"""Tests for @research/* skill role resolution (Onda 2 / R-38)."""
from __future__ import annotations

from pathlib import Path

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.workspace import ConversationWorkspace
from agentos.skills.disk import DiskSkill, DiskSkillCatalog
from agentos.skills.research_roles import (
    RESEARCH_ROLES,
    RESEARCH_ROLE_PREFIX,
    resolve_research_role,
    resolve_skill_allowed_tools,
)


def test_resolve_research_roles_prefers_native_tools_and_falls_back_to_mcp() -> None:
    assert RESEARCH_ROLE_PREFIX == "@research"
    assert RESEARCH_ROLES == ("search", "fetch")

    assert resolve_research_role("@research/search", ["read_file", "web_search", "mcp__tavily__search"]) == "web_search"
    assert resolve_research_role("@research/fetch", ["fetch_url", "mcp__web__fetch_page"]) == "fetch_url"

    # Fallback to MCP when native tool is absent
    assert resolve_research_role("@research/search", ["read_file", "mcp__brave__web_search"]) == "mcp__brave__web_search"
    assert resolve_research_role("@research/fetch", ["read_file", "mcp__firecrawl__scrape_url"]) == "mcp__firecrawl__scrape_url"

    # Returns None when unavailable or unknown role
    assert resolve_research_role("@research/search", ["read_file"]) is None
    assert resolve_research_role("@research/unknown", ["web_search"]) is None
    assert resolve_research_role("web_search", ["web_search"]) is None


def test_research_role_declaration_grants_no_extra_permissions(tmp_path: Path) -> None:
    ws = ConversationWorkspace(root=tmp_path, conversation_id="conv-1")
    skill = DiskSkill(
        name="researcher",
        description="Research helper",
        body="Use search when available.",
        path=tmp_path / "SKILL.md",
        origin="user",
        kind="skill",
        allowed_tools=("@research/search", "@research/fetch", "Read"),
    )
    catalog = DiskSkillCatalog(skills={"researcher": skill})

    # Without search_client, @research/search resolves to nothing; fetch_url is native
    toolset = AgentToolset(ws, search_client=None)
    toolset._disk_skills = catalog

    concrete, resolved = resolve_skill_allowed_tools(skill.allowed_tools, [d.name for d in toolset.definitions()])
    assert concrete == ("Read",)
    assert "@research/search" not in resolved
    assert resolved.get("@research/fetch") == "fetch_url"

    outcome = toolset.invoke("use_skill", {"skill_id": "researcher"})
    assert outcome.status == "succeeded", outcome.content
    # Role declarations never generate permission allow rules
    grants = [rule.raw for rule in toolset.skill_grants()]
    assert "Read" in grants
    assert all("@research" not in g and "web_search" not in g and "fetch_url" not in g for g in grants)
    assert outcome.payload.get("resolved_roles") == {"@research/fetch": "fetch_url"}
