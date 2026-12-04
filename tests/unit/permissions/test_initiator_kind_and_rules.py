"""Onda 2 (R-23): initiator_kind grammar (`when initiator ==/!= <kind>`), PermissionEngine, and settings round-trip."""
from __future__ import annotations

import json
from pathlib import Path

from agentos.code_mode.models import CodePermissionMode
from agentos.permissions.engine import PermissionEngine
from agentos.permissions.rules import parse_rule
from agentos.settings import load_effective_settings
from agentos.settings.paths import orin_user_dir
from agentos.settings.writer import add_permission_rule


def test_parse_rule_when_initiator_clause_and_fail_closed_invalid_syntax() -> None:
    r1 = parse_rule("Bash(git push*) when initiator != person", kind="deny", source="user")
    assert r1 is not None
    assert r1.tool == "run_command"
    assert r1.specifier == "git push*"
    assert r1.initiator_op == "!="
    assert r1.initiator_value == "person"

    r2 = parse_rule("Write(.env*) when initiator == schedule", kind="deny", source="user")
    assert r2 is not None
    assert r2.tool == "write_file"
    assert r2.specifier == ".env*"
    assert r2.initiator_op == "=="
    assert r2.initiator_value == "schedule"

    # Invalid initiator kind or malformed `when` fails closed (returns None)
    assert parse_rule("Bash(git push*) when initiator == robot", kind="deny", source="user") is None
    assert parse_rule("Bash(git push*) when actor != person", kind="deny", source="user") is None
    assert parse_rule("Bash(git push*) when initiator ~= person", kind="deny", source="user") is None


def test_permission_engine_evaluates_initiator_rules_across_kinds(tmp_path: Path) -> None:
    orin_user_dir().mkdir(parents=True, exist_ok=True)
    (orin_user_dir() / "settings.json").write_text(
        json.dumps({
            "permissions": {
                "deny": [
                    "Bash(git push*) when initiator != person",
                    "Write(.env*) when initiator == schedule",
                ],
                "allow": [
                    "Bash(pytest*) when initiator == subagent",
                ],
            }
        }),
        encoding="utf-8",
    )
    settings = load_effective_settings(tmp_path, trusted=False)
    engine = PermissionEngine(tmp_path, settings, shell="posix")

    # Bash(git push*) when initiator != person
    for non_person in ("schedule", "subagent", "discord", "pipeline", "handoff", "memory"):
        d = engine.decide("run_command", {"command": "git push origin main"}, CodePermissionMode.FULL_AUTONOMY, initiator_kind=non_person)
        assert d.behavior == "deny", f"expected deny for {non_person}"
        assert d.layer == "deny"

    d_person = engine.decide("run_command", {"command": "git push origin main"}, CodePermissionMode.FULL_AUTONOMY, initiator_kind="person")
    assert d_person.behavior == "allow"

    # Write(.env*) when initiator == schedule
    d_sched_env = engine.decide("write_file", {"path": ".env.local", "content": "A=1"}, CodePermissionMode.FULL_AUTONOMY, initiator_kind="schedule")
    assert d_sched_env.behavior == "deny"
    d_person_env = engine.decide("write_file", {"path": ".env.local", "content": "A=1"}, CodePermissionMode.FULL_AUTONOMY, initiator_kind="person")
    assert d_person_env.behavior == "allow"

    # Allow rule scoped to subagent
    d_sub_pytest = engine.decide("run_command", {"command": "pytest -q"}, CodePermissionMode.ASK_PERMISSIONS, initiator_kind="subagent")
    assert d_sub_pytest.behavior == "allow"
    assert d_sub_pytest.layer == "allow"
    d_sched_pytest = engine.decide("run_command", {"command": "pytest -q"}, CodePermissionMode.ASK_PERMISSIONS, initiator_kind="schedule")
    assert d_sched_pytest.behavior == "ask"


def test_settings_writer_and_loader_round_trip_when_initiator_rules(tmp_path: Path) -> None:
    rules = [
        "Bash(git push*) when initiator != person",
        "Write(.env*) when initiator == schedule",
    ]
    user_settings = orin_user_dir() / "settings.json"
    for rule in rules:
        assert add_permission_rule(user_settings, "deny", rule) is True
    loaded = load_effective_settings(tmp_path, trusted=False)
    loaded_deny = [raw for raw, _src in loaded.permission_rules("deny")]
    assert "Bash(git push*) when initiator != person" in loaded_deny
    assert "Write(.env*) when initiator == schedule" in loaded_deny


def test_pulse_and_unknown_initiator_kinds_are_fail_closed(tmp_path: Path) -> None:
    """B1: pulse is a first-class InitiatorKind and unknown initiators never fall back to person."""
    parsed_pulse = parse_rule("Bash when initiator == pulse", kind="deny", source="user")
    assert parsed_pulse is not None
    assert parsed_pulse.tool == "run_command"
    assert parsed_pulse.initiator_op == "=="
    assert parsed_pulse.initiator_value == "pulse"

    orin_user_dir().mkdir(parents=True, exist_ok=True)
    (orin_user_dir() / "settings.json").write_text(
        json.dumps(
            {
                "permissions": {
                    "deny": [
                        "Bash(git push*) when initiator != person",
                        "Bash(rm -rf*) when initiator == pulse",
                    ],
                    "allow": [
                        "Bash(echo*) when initiator == person",
                    ],
                }
            }
        ),
        encoding="utf-8",
    )
    settings = load_effective_settings(tmp_path, trusted=False)
    engine = PermissionEngine(tmp_path, settings, shell="posix")

    # 1) deny Bash when initiator != person blocks both pulse and unknown_bot
    for non_person in ("pulse", "unknown_bot"):
        d_push = engine.decide(
            "run_command",
            {"command": "git push origin main"},
            CodePermissionMode.FULL_AUTONOMY,
            initiator_kind=non_person,
        )
        assert d_push.behavior == "deny", f"expected deny for {non_person}"
        assert d_push.layer == "deny"

    # 2) deny Bash when initiator == pulse specifically blocks pulse, not person or unknown_bot
    d_rm_pulse = engine.decide(
        "run_command",
        {"command": "rm -rf build"},
        CodePermissionMode.FULL_AUTONOMY,
        initiator_kind="pulse",
    )
    assert d_rm_pulse.behavior == "deny"
    assert d_rm_pulse.layer == "deny"

    # 3) allow Bash when initiator == person matches person (and exempts taint under user source),
    #    but NEVER matches pulse or unknown_bot (so tainted enforce hardens them to ask/deny).
    d_person_tainted = engine.decide(
        "run_command",
        {"command": "echo hi"},
        CodePermissionMode.FULL_AUTONOMY,
        initiator_kind="person",
        turn_tainted=True,
        taint_policy="enforce",
    )
    assert d_person_tainted.behavior == "allow"
    assert d_person_tainted.source == "user"

    for non_person in ("pulse", "unknown_bot"):
        d_ask_mode = engine.decide(
            "run_command",
            {"command": "echo hi"},
            CodePermissionMode.ASK_PERMISSIONS,
            initiator_kind=non_person,
        )
        assert d_ask_mode.behavior == "ask", f"allow when initiator == person must not match {non_person}"

        d_tainted_full = engine.decide(
            "run_command",
            {"command": "echo hi"},
            CodePermissionMode.FULL_AUTONOMY,
            initiator_kind=non_person,
            turn_tainted=True,
            taint_policy="enforce",
        )
        assert d_tainted_full.behavior == "ask", f"tainted enforce must not exempt {non_person}"
        assert d_tainted_full.taint_hardened is True
        assert d_tainted_full.layer == "taint"

        d_tainted_dont_ask = engine.decide(
            "run_command",
            {"command": "echo hi"},
            CodePermissionMode.DONT_ASK,
            initiator_kind=non_person,
            turn_tainted=True,
            taint_policy="enforce",
        )
        assert d_tainted_dont_ask.behavior == "deny"
        assert d_tainted_dont_ask.source != "user"

