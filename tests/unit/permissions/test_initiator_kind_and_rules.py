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
