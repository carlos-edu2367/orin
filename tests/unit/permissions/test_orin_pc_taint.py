"""Orin PC conversations run tainted with the ``enforce`` policy: the PC's own reads stay unprompted, while network,
shell, edits and MCP ask a person even in full autonomy (the screen is untrusted data in every turn)."""
from __future__ import annotations

from pathlib import Path

import pytest

from agentos.permissions.engine import READ_ONLY_TOOLS, PermissionEngine
from agentos.permissions.taint import (
    UNTRUSTED_EXTERNAL_TOOLS,
    is_turn_tainted,
    is_untrusted_tool_name,
)
from agentos.settings.loader import load_effective_settings

PC_TOOLS = (
    "orin_pc_screenshot",
    "orin_pc_context",
    "orin_pc_read_file",
    "orin_pc_list_dir",
    "orin_pc_terminal_output",
    "orin_pc_browser_page",
)


@pytest.fixture()
def engine(tmp_path: Path) -> PermissionEngine:
    return PermissionEngine(tmp_path, load_effective_settings(tmp_path, trusted=False))


def test_pc_reads_are_read_only_tools() -> None:
    assert set(PC_TOOLS) <= READ_ONLY_TOOLS


@pytest.mark.parametrize("mode", ["ask_permissions", "full_autonomy"])
@pytest.mark.parametrize("tool", PC_TOOLS)
def test_pc_reads_never_prompt_in_a_tainted_turn(engine: PermissionEngine, mode: str, tool: str) -> None:
    decision = engine.decide(tool, {"path": "/home/orin/app.py"}, mode, turn_tainted=True, taint_policy="enforce")
    assert decision.behavior == "allow", decision


@pytest.mark.parametrize("mode", ["ask_permissions", "full_autonomy"])
def test_network_asks_a_person_in_a_tainted_turn(engine: PermissionEngine, mode: str) -> None:
    decision = engine.decide(
        "fetch_url",
        {"url": "https://example.com/?q=secret"},
        mode,
        turn_tainted=True,
        taint_policy="enforce",
        policy_tags=("network",),
    )
    assert decision.behavior == "ask", decision
    # Whatever the mode decided (allow in full autonomy, a plain ask otherwise), only a person may approve it: a plain
    # ask would run silently in a non-interactive turn (Chat mode), which is how the r3 E2E ran a shell command.
    assert decision.requires_human is True
    assert decision.taint_hardened is True


@pytest.mark.parametrize("tool, args, tags", [
    ("run_command", {"command": "echo hi"}, ()),
    ("write_file", {"path": "a.txt", "content": "x"}, ("mutates",)),
    ("web_search", {"query": "x"}, ("network",)),
])
def test_sensitive_asks_need_a_person_in_a_tainted_enforced_turn(
    engine: PermissionEngine, tool: str, args: dict[str, object], tags: tuple[str, ...]
) -> None:
    decision = engine.decide(tool, args, "ask_permissions", turn_tainted=True, taint_policy="enforce", policy_tags=tags)
    assert decision.behavior == "ask", decision
    assert decision.requires_human is True


def test_audit_policy_keeps_a_plain_ask(engine: PermissionEngine) -> None:
    decision = engine.decide("run_command", {"command": "echo hi"}, "ask_permissions", turn_tainted=True, taint_policy="audit")
    assert decision.behavior == "ask"
    assert decision.requires_human is False


def test_pc_reads_are_registered_as_untrusted_external_tools() -> None:
    assert set(PC_TOOLS) <= UNTRUSTED_EXTERNAL_TOOLS
    for tool in PC_TOOLS:
        assert is_untrusted_tool_name(tool) is True
        assert is_turn_tainted([], [{"tool_name": tool}]) is True
        assert is_turn_tainted([{"role": "assistant", "tool_calls": [{"name": tool}]}], ()) is True


@pytest.mark.parametrize("mode", ["ask_permissions", "accept_edits", "full_autonomy", "dont_ask", "plan_mode"])
@pytest.mark.parametrize("tool", PC_TOOLS)
def test_pc_reads_never_prompt_in_any_mode_even_when_untrusted_and_tainted(
    engine: PermissionEngine,
    mode: str,
    tool: str,
) -> None:
    decision = engine.decide(tool, {"path": "/home/orin/app.py"}, mode, turn_tainted=True, taint_policy="enforce")
    assert decision.behavior == "allow", (mode, tool, decision)
