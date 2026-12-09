"""Fase 2, etapa 3: the engine lifts ``destructiveHint`` and ``requires_human`` only for the person's authority."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentos.agentic.tools._shared import ToolPolicyHints
from agentos.code_mode.models import CodePermissionMode as M
from agentos.permissions.engine import PermissionEngine
from agentos.settings import load_effective_settings
from agentos.settings.paths import orin_managed_dir, orin_user_dir

DESTRUCTIVE = ToolPolicyHints(read_only=False, destructive=True, mcp_trusted=True)
TOOL = "mcp__billing__delete_account"


def _engine(root: Path, user: dict | None = None, managed: dict | None = None) -> PermissionEngine:
    if user is not None:
        orin_user_dir().mkdir(parents=True, exist_ok=True)
        (orin_user_dir() / "settings.json").write_text(json.dumps(user), encoding="utf-8")
    if managed is not None:
        orin_managed_dir().mkdir(parents=True, exist_ok=True)
        (orin_managed_dir() / "managed-settings.json").write_text(json.dumps(managed), encoding="utf-8")
    return PermissionEngine(root, load_effective_settings(root, trusted=False), shell="posix", home=root.parent / "home")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "ws"
    path.mkdir()
    return path


def test_the_lifted_gate_is_an_allow_in_the_full_autonomy_layer_with_an_audit_note(root: Path) -> None:
    decision = _engine(root).decide(TOOL, {"id": "1"}, M.FULL_AUTONOMY, tool_hints=DESTRUCTIVE)
    assert (decision.behavior, decision.layer, decision.authority_note) == ("allow", "full_autonomy", "destructive_hint")
    human = _engine(root).decide("forget_memory", {"memory_id": "m"}, M.FULL_AUTONOMY, requires_human=True)
    assert (human.behavior, human.layer, human.authority_note) == ("allow", "full_autonomy", "requires_human")


def test_an_ordinary_allow_carries_no_note(root: Path) -> None:
    decision = _engine(root).decide("edit_file", {"path": "a.py"}, M.FULL_AUTONOMY)
    assert decision.behavior == "allow" and decision.authority_note is None


def test_an_explicit_deny_rule_still_wins(root: Path) -> None:
    engine = _engine(root, user={"permissions": {"deny": [f"{TOOL}"]}})
    decision = engine.decide(TOOL, {"id": "1"}, M.FULL_AUTONOMY, tool_hints=DESTRUCTIVE)
    assert decision.behavior == "deny" and decision.layer == "deny"
    managed = _engine(root, managed={"permissions": {"deny": [f"{TOOL}"]}})
    assert managed.decide(TOOL, {"id": "1"}, M.FULL_AUTONOMY, tool_hints=DESTRUCTIVE).source == "managed"


def test_an_explicit_ask_rule_still_asks(root: Path) -> None:
    engine = _engine(root, user={"permissions": {"ask": [TOOL], "allow": [TOOL]}})
    decision = engine.decide(TOOL, {"id": "1"}, M.FULL_AUTONOMY, tool_hints=DESTRUCTIVE)
    assert decision.behavior == "ask" and decision.requires_human is True and decision.layer == "ask"
    assert decision.authority_note is None


@pytest.mark.parametrize("initiator", ["pulse", "schedule", "subagent", "unknown", "discord"])
def test_no_other_initiator_lifts_the_gates(root: Path, initiator: str) -> None:
    engine = _engine(root)
    destructive = engine.decide(TOOL, {"id": "1"}, M.FULL_AUTONOMY, tool_hints=DESTRUCTIVE, initiator_kind=initiator)
    human = engine.decide("forget_memory", {"memory_id": "m"}, M.FULL_AUTONOMY, requires_human=True, initiator_kind=initiator)
    assert (destructive.behavior, human.behavior) == ("ask", "ask")
    assert destructive.requires_human and human.requires_human


def test_an_explicit_authority_flag_decides_over_the_initiator(root: Path) -> None:
    engine = _engine(root)
    inherited = engine.decide(TOOL, {"id": "1"}, M.FULL_AUTONOMY, tool_hints=DESTRUCTIVE, initiator_kind="subagent", person_authority=True)
    revoked = engine.decide(TOOL, {"id": "1"}, M.FULL_AUTONOMY, tool_hints=DESTRUCTIVE, initiator_kind="person", person_authority=False)
    assert (inherited.behavior, revoked.behavior) == ("allow", "ask")


@pytest.mark.parametrize("mode", [M.ASK_PERMISSIONS, M.ACCEPT_EDITS, M.AUTO])
def test_the_other_modes_keep_asking_even_if_authority_is_claimed(root: Path, mode: M) -> None:
    engine = _engine(root)
    assert engine.decide(TOOL, {"id": "1"}, mode, tool_hints=DESTRUCTIVE, person_authority=True).behavior == "ask"
    assert engine.decide("forget_memory", {"memory_id": "m"}, mode, requires_human=True, person_authority=True).behavior == "ask"


def test_dont_ask_and_plan_mode_are_unchanged(root: Path) -> None:
    engine = _engine(root)
    assert engine.decide(TOOL, {"id": "1"}, M.DONT_ASK, tool_hints=DESTRUCTIVE, person_authority=True).behavior == "deny"
    assert engine.decide(TOOL, {"id": "1"}, M.PLAN_MODE, tool_hints=DESTRUCTIVE, person_authority=True).behavior == "deny"


def test_the_taint_policy_still_hardens_a_lifted_gate(root: Path) -> None:
    """A contaminated turn under ``enforce`` asks again even for the person's authority."""
    engine = _engine(root)
    decision = engine.decide(
        TOOL, {"id": "1"}, M.FULL_AUTONOMY, tool_hints=DESTRUCTIVE, turn_tainted=True, taint_policy="enforce",
    )
    assert decision.behavior == "ask" and decision.layer == "taint" and decision.requires_human
    audited = engine.decide(
        TOOL, {"id": "1"}, M.FULL_AUTONOMY, tool_hints=DESTRUCTIVE, turn_tainted=True, taint_policy="audit",
    )
    assert audited.behavior == "allow" and audited.taint_audit_note == "tainted_turn_would_ask"
