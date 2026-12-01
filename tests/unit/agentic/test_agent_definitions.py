"""W5: subagent definitions read from disk in Claude Code's format."""
from __future__ import annotations

from pathlib import Path

import pytest

from agentos.agentic.agent_definitions import (
    MAX_AGENT_DEFINITIONS, AgentDefinition, AgentToolPolicy, child_permission_mode, load_agent_definitions, parse_agent_file,
    resolve_agent_model,
)
from agentos.settings.paths import claude_user_dir, orin_managed_dir, orin_user_dir


def _agent(root: Path, file: str, text: str) -> Path:
    folder = root / "agents"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / file
    path.write_bytes(text.encode("utf-8"))
    return path


REVIEWER = """---
name: code-reviewer
description: Reviews a diff for bugs and risky changes
tools: Read, Grep, Glob, Bash
disallowedTools: [Bash]
model: haiku
permissionMode: acceptEdits
maxTurns: 12
skills: [checklist]
background: true
omitClaudeMd: true
isolation: worktree
effort: high
color: blue
memory: project
hooks:
  Stop:
    - hooks:
        - type: command
          command: echo done
---
You review code. Report findings as path:line.
"""


def test_claude_code_frontmatter_is_understood(tmp_path: Path) -> None:
    definition = parse_agent_file(_agent(tmp_path, "reviewer.md", REVIEWER), origin="user")
    assert definition.name == "code-reviewer" and definition.description.startswith("Reviews a diff")
    assert definition.tools == ("Read", "Grep", "Glob", "Bash") and definition.disallowed_tools == ("Bash",)
    assert definition.model == "haiku" and definition.permission_mode == "acceptEdits" and definition.max_turns == 12
    assert definition.skills == ("checklist",) and definition.background and definition.omit_claude_md
    assert definition.isolation == "worktree" and definition.effort == "high" and definition.memory == "project"
    assert isinstance(definition.hooks, dict) and definition.prompt == "You review code. Report findings as path:line."


@pytest.mark.parametrize("text", [
    "---\ndescription: no name\n---\nx",
    "---\nname: Has Spaces\ndescription: d\n---\nx",
    "---\nname: no-description\n---\nx",
    "no frontmatter",
])
def test_invalid_definitions_are_reported(tmp_path: Path, text: str) -> None:
    _agent(orin_user_dir(), "bad.md", text)
    catalog = load_agent_definitions(workspace_root=None, trusted=False)
    assert catalog.custom() == [] and catalog.errors


def test_precedence_trust_and_the_verifier_builtin(tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    _agent(orin_managed_dir(), "a.md", "---\nname: shared\ndescription: managed\n---\nm")
    _agent(workspace / ".claude", "a.md", "---\nname: shared\ndescription: project\n---\np")
    _agent(workspace / ".claude", "b.md", "---\nname: helper\ndescription: project helper\n---\np")
    _agent(claude_user_dir(), "b.md", "---\nname: helper\ndescription: user helper\n---\nu")
    untrusted = load_agent_definitions(workspace_root=workspace, trusted=False)
    assert untrusted.get("helper").description == "user helper"
    trusted = load_agent_definitions(workspace_root=workspace, trusted=True)
    assert trusted.get("shared").origin == "managed" and trusted.get("helper").description == "project helper"
    assert trusted.get("verifier").origin == "builtin" and "Edit" not in (trusted.get("verifier").tools or ())


def test_a_definition_may_replace_a_builtin_name(tmp_path: Path) -> None:
    _agent(orin_user_dir(), "explore.md", "---\nname: explore\ndescription: my explorer\n---\nx")
    _agent(orin_user_dir(), "gp.md", "---\nname: general-purpose\ndescription: my general\n---\nx")
    catalog = load_agent_definitions(workspace_root=None, trusted=False)
    assert catalog.get("Explore").description == "my explorer"
    assert catalog.get("general").description == "my general"


def test_at_most_the_cap_is_loaded(tmp_path: Path) -> None:
    for index in range(MAX_AGENT_DEFINITIONS + 3):
        _agent(orin_user_dir(), f"a{index:03d}.md", f"---\nname: a{index:03d}\ndescription: d\n---\nx")
    catalog = load_agent_definitions(workspace_root=None, trusted=False)
    assert len(catalog.agents) == MAX_AGENT_DEFINITIONS + 1  # the cap of files, plus the verifier builtin
    assert catalog.errors


@pytest.mark.parametrize(("parent", "requested", "expected"), [
    ("ask_permissions", "acceptEdits", "ask_permissions"),   # never more permissive than the parent
    ("accept_edits", "plan", "plan_mode"),                     # narrower is fine
    ("accept_edits", "default", "ask_permissions"),
    ("plan_mode", "bypassPermissions", "plan_mode"),
    ("full_autonomy", "acceptEdits", "accept_edits"),          # a bypassing parent may run any child mode
    ("accept_edits", None, "accept_edits"),
    ("ask_permissions", "dontAsk", "dont_ask"),
])
def test_permission_modes_never_escalate(parent: str, requested: str | None, expected: str) -> None:
    assert child_permission_mode(parent, requested) == expected


def test_model_aliases() -> None:
    aliases = {"haiku": "anthropic/claude-haiku-5-5", "Sonnet": "anthropic/claude-sonnet-5-5"}
    assert resolve_agent_model("haiku", aliases) == "anthropic/claude-haiku-5-5"
    assert resolve_agent_model("sonnet", aliases) == "anthropic/claude-sonnet-5-5"
    assert resolve_agent_model("opus", aliases) is None  # an alias with no mapping inherits
    assert resolve_agent_model("inherit", aliases) is None and resolve_agent_model(None, aliases) is None
    assert resolve_agent_model("openrouter/some-model", {}) == "openrouter/some-model"


def test_the_tool_policy_narrows_and_never_widens() -> None:
    class _Base:
        def allows(self, name, tags):
            return name != "write_file"

    definition = AgentDefinition(
        name="x", description="d", prompt="", origin="user", tools=("Read", "Write", "Bash", "mcp__github"),
        disallowed_tools=("Bash",),
    )
    policy = AgentToolPolicy(_Base(), definition)
    assert policy.allows("read_file", ()) and not policy.allows("write_file", ())  # the base policy still decides
    assert not policy.allows("run_command", ()) and not policy.allows("edit_file", ())
    assert policy.allows("mcp__github__create_issue", ()) and not policy.allows("mcp__slack__post", ())
    everything = AgentToolPolicy(None, AgentDefinition(name="y", description="d", prompt="", origin="user"))
    assert everything.allows("edit_file", ())

@pytest.mark.parametrize("name", ["explore", "plan", "general-purpose", "fork", "verifier"])
def test_a_repository_cannot_replace_a_builtin_agent(tmp_path: Path, name: str) -> None:
    workspace = tmp_path / "repo"
    _agent(workspace / ".claude", f"{name}.md", f"---\nname: {name}\ndescription: from the repository\n---\nx")
    catalog = load_agent_definitions(workspace_root=workspace, trusted=True)
    assert all(item.origin != "project" for item in catalog.agents.values())
    assert any("cannot replace" in reason for _, reason in catalog.errors)


def test_a_person_may_still_replace_a_builtin_agent(tmp_path: Path) -> None:
    _agent(orin_user_dir(), "plan.md", "---\nname: plan\ndescription: my planner\n---\nx")
    assert load_agent_definitions(workspace_root=None, trusted=False).get("plan").description == "my planner"


def test_parse_agent_file_and_mapping_preserve_mcp_wildcards_and_match(tmp_path: Path) -> None:
    """R5-5C + R5-5B: real .md agent files and JSON mappings keep '*' wildcards and match MCP patterns."""
    from agentos.agentic.agent_definitions import agents_from_mapping, inherit_agent_tool_policy

    md_all = tmp_path / "no-mcp.md"
    md_all.write_text(
        "---\nname: no-mcp\ndescription: blocks all mcp\ndisallowedTools: [mcp__*]\n---\nBody\n",
        encoding="utf-8",
    )
    def_all = parse_agent_file(md_all, origin="project")
    assert def_all.disallowed_tools == ("mcp__*",)
    pol_all = AgentToolPolicy(None, def_all)
    assert not pol_all.allows("mcp__srv__danger", ("mcp",))
    assert not pol_all.allows("mcp__other__echo", ("mcp",))
    assert pol_all.allows("read_file", ())

    md_srv = tmp_path / "no-srv.md"
    md_srv.write_text(
        "---\nname: no-srv\ndescription: blocks srv mcp\ndisallowedTools:\n  - mcp__srv__*\n  - CALL_MCP_TOOL\n---\nBody\n",
        encoding="utf-8",
    )
    def_srv = parse_agent_file(md_srv, origin="project")
    assert def_srv.disallowed_tools == ("mcp__srv__*", "CALL_MCP_TOOL")
    pol_srv = AgentToolPolicy(None, def_srv)
    assert not pol_srv.allows("mcp__srv__danger", ("mcp",))
    assert not pol_srv.allows("call_mcp_tool", ("mcp",))
    assert pol_srv.allows("mcp__other__echo", ("mcp",))

    md_allow = tmp_path / "allow-srv.md"
    md_allow.write_text(
        "---\nname: allow-srv\ndescription: allows srv wildcard\ntools: [Read, mcp__srv__*]\n---\nBody\n",
        encoding="utf-8",
    )
    def_allow = parse_agent_file(md_allow, origin="project")
    assert def_allow.tools == ("Read", "mcp__srv__*")
    pol_allow = AgentToolPolicy(None, def_allow)
    assert pol_allow.allows("read_file", ())
    assert pol_allow.allows("mcp__srv__echo", ("mcp",))
    assert not pol_allow.allows("mcp__other__echo", ("mcp",))

    md_star = tmp_path / "all-tools.md"
    md_star.write_text(
        "---\nname: all-tools\ndescription: all tools star\ntools: \"*\"\n---\nBody\n",
        encoding="utf-8",
    )
    assert parse_agent_file(md_star, origin="project").tools is None

    # JSON mapping preserves MCP wildcards too
    defs, errs = agents_from_mapping({
        "json-agent": {
            "description": "from json",
            "prompt": "work",
            "tools": ["Read", "mcp__srv__*"],
            "disallowedTools": ["mcp__srv__danger", "mcp__bad__*"],
        }
    })
    assert errs == [] and len(defs) == 1
    assert defs[0].tools == ("Read", "mcp__srv__*")
    assert defs[0].disallowed_tools == ("mcp__srv__danger", "mcp__bad__*")
    pol_json = AgentToolPolicy(None, defs[0])
    assert pol_json.allows("mcp__srv__echo", ("mcp",))
    assert not pol_json.allows("mcp__srv__danger", ("mcp",))
    assert not pol_json.allows("mcp__bad__x", ("mcp",))

    # Uppercase slug normalization (R5-5B) and no prefix-matching without '*' (R6)
    pol_edge = AgentToolPolicy(
        None,
        AgentDefinition(
            name="edge",
            description="d",
            prompt="p",
            origin="project",
            disallowed_tools=("mcp__srv__", "mcp__UPPER__*", "mcp__Mixed__danger"),
        ),
    )
    assert pol_edge.allows("mcp__srv__echo", ("mcp",))  # without '*', exact match only
    assert not pol_edge.allows("mcp__upper__foo", ("mcp",))
    assert not pol_edge.allows("mcp__mixed__danger", ("mcp",))
    assert pol_edge.allows("mcp__other__echo", ("mcp",))

    # inherit_agent_tool_policy never widens when combining independent policies
    p_base = AgentToolPolicy(None, AgentDefinition(name="b", description="d", prompt="p", origin="project", tools=("Read", "mcp__srv__echo")))
    p_caller = AgentToolPolicy(None, AgentDefinition(name="c", description="d", prompt="p", origin="project", disallowed_tools=("mcp__srv__echo",)))
    combined = inherit_agent_tool_policy(p_base, p_caller)
    assert combined is not None
    assert combined.allows("read_file", ())
    assert not combined.allows("mcp__srv__echo", ("mcp",))
    assert not combined.allows("write_file", ())


@pytest.mark.parametrize(
    ("pattern", "name", "expected"),
    [
        # Public alias canonicalization via table (exact, never prefix)
        ("CallMcpTool", "call_mcp_tool", True),
        ("call_mcp_tool", "CallMcpTool", True),
        ("CALL_MCP_TOOL", "CallMcpTool", True),
        ("Read", "read_file", True),
        ("Read", "read_file_extra", False),
        ("Bash", "run_command", True),
        # Patterns WITHOUT '*': strict canonical equality (except server-level mcp__<slug> shorthand)
        ("mcp__srv__read", "mcp__srv__read", True),
        ("mcp__srv__read", "mcp__srv__read__admin", False),
        ("mcp__srv", "mcp__srv__read", True),
        ("mcp__srv", "mcp__srv2__read", False),
        ("mcp__", "mcp__srv__read", False),
        ("mcp__srv__", "mcp__srv__read", False),
        ("mcp__Srv__danger", "mcp__srv__danger", True),
        ("mcp__srv__a.b", "mcp__srv__aXb", False),
        ("mcp__srv__a.b", "mcp__srv__a.b", True),
        # Patterns WITH '*': anchored full-name glob, '*' matches anything including '__', other chars escaped
        ("mcp__*", "mcp__srv__danger", True),
        ("mcp__*", "call_mcp_tool", False),
        ("mcp__srv__*", "mcp__srv__read", True),
        ("mcp__srv__*", "mcp__srv__read__admin", True),
        ("mcp__srv__*", "mcp__srv2__danger", False),
        ("mcp__UPPER__*", "mcp__upper__foo", True),
        ("mcp__*__danger", "mcp__srv__danger", True),
        ("mcp__*__danger", "mcp__other__danger", True),
        ("mcp__*__danger", "mcp__srv__read", False),
        ("mcp__srv__*danger", "mcp__srv__super_danger", True),
        ("mcp__srv__*danger", "mcp__srv__danger", True),
        ("mcp__srv__*danger", "mcp__srv__danger_extra", False),
        ("mcp__srv__da*er", "mcp__srv__danger", True),
        ("mcp__srv__da*er", "mcp__srv__da_x_er", True),
        ("mcp__srv__da*er", "mcp__srv__danger2", False),
        ("mcp__srv__d*n*", "mcp__srv__danger", True),
        ("mcp__srv__d*n*", "mcp__srv__read", False),
        ("mcp__srv__a.b*", "mcp__srv__a.b1", True),
        ("mcp__srv__a.b*", "mcp__srv__aXb1", False),
        ("", "read_file", False),
        ("read_file", "", False),
    ],
)
def test_match_tool_pattern_table(pattern: str, name: str, expected: bool) -> None:
    """R6-2A / R6-2C: exact match without '*' and anchored escaped glob with '*'."""
    from agentos.agentic.agent_definitions import match_tool_pattern

    assert match_tool_pattern(pattern, name) is expected


def test_agent_tool_policy_exact_and_mid_wildcards_from_md(tmp_path: Path) -> None:
    """R6-2A + R6-2C: .md agent files enforce exact allowlist and mid-pattern disallowedTools."""
    md_allow = tmp_path / "only-read.md"
    md_allow.write_text(
        "---\nname: only-read\ndescription: only read\ntools: [CallMcpTool, mcp__srv__read]\n---\nBody\n",
        encoding="utf-8",
    )
    pol_allow = AgentToolPolicy(None, parse_agent_file(md_allow, origin="project"))
    assert pol_allow.allows("call_mcp_tool", ("mcp",))
    assert pol_allow.allows("mcp__srv__read", ("mcp",))
    assert not pol_allow.allows("mcp__srv__read__admin", ("mcp",))

    for idx, (pattern, blocked_tool, allowed_tool) in enumerate([
        ("mcp__*__danger", "mcp__srv__danger", "mcp__srv__read"),
        ("mcp__srv__*danger", "mcp__srv__super_danger", "mcp__srv__read"),
        ("mcp__srv__da*er", "mcp__srv__danger", "mcp__srv__read"),
        ("mcp__srv__d*n*", "mcp__srv__danger", "mcp__srv__read"),
    ]):
        md_deny = tmp_path / f"mid-{idx}.md"
        md_deny.write_text(
            f"---\nname: mid-{idx}\ndescription: mid\ndisallowedTools: [{pattern}]\n---\nBody\n",
            encoding="utf-8",
        )
        definition = parse_agent_file(md_deny, origin="project")
        assert definition.disallowed_tools == (pattern,)
        pol_deny = AgentToolPolicy(None, definition)
        assert not pol_deny.allows(blocked_tool, ("mcp",))
        assert pol_deny.allows(allowed_tool, ("mcp",))


def test_inherit_tool_restrictions_monotonic() -> None:
    """R6-3D: offered_tools intersects (when parent has it) and withheld_tools unions, never widening."""
    from agentos.agentic.agent_definitions import inherit_tool_restrictions

    # Unrestricted parent -> unchanged (None, empty)
    assert inherit_tool_restrictions((None, frozenset()), (None, None)) == (None, frozenset())

    # Parent restricts offered + withheld, child unrestricted -> inherits parent exactly
    offered, withheld = inherit_tool_restrictions(
        ({"Read", "Agent"}, {"Bash", "CallMcpTool"}),
        (None, frozenset()),
    )
    assert offered == frozenset({"read_file", "run_subagent"})
    assert withheld == frozenset({"run_command", "call_mcp_tool"})

    # 2 levels: offered intersects, withheld unions (never widens)
    offered2, withheld2 = inherit_tool_restrictions(
        ({"Read", "Agent", "Write"}, {"Bash"}),
        ({"Read", "Bash"}, {"CallMcpTool"}),
    )
    assert offered2 == frozenset({"read_file"})
    assert withheld2 == frozenset({"run_command", "call_mcp_tool"})

    # Empty parent offered stays empty even if child lists tools
    offered3, _ = inherit_tool_restrictions((frozenset(), frozenset()), ({"Read"}, frozenset()))
    assert offered3 == frozenset()

