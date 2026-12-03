from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine, insert

from agentos.persistence.postgres.schema import metadata, tool_activity_events
from agentos.persistence.postgres.tool_activity import (
    PostgresToolActivitySink,
    list_attempts_for_backtest,
)
from agentos.permissions.engine import PermissionDecision, PermissionEngine
from agentos.permissions.simulator import (
    explain_activity_event,
    run_rule_backtest,
    simulate_what_if,
    validate_candidate_rules,
)
from agentos.settings.loader import EffectiveSettings, SettingsLayer


def _make_engine(tmp_path: Path, *, allow=(), ask=(), deny=(), classifier=None) -> PermissionEngine:
    perms: dict[str, list[str]] = {}
    if allow:
        perms["allow"] = list(allow)
    if ask:
        perms["ask"] = list(ask)
    if deny:
        perms["deny"] = list(deny)
    layer = SettingsLayer(name="user", path=None, data={"permissions": perms}) if perms else SettingsLayer(name="user", path=None, data={})
    settings = EffectiveSettings(
        data={"permissions": perms},
        provenance={},
        layers=(layer,),
        trusted=True,
        errors=(),
        untrusted_ignored=(),
    )
    return PermissionEngine(tmp_path, settings, classifier=classifier)


def test_simulate_what_if_is_deterministic_and_never_calls_llm_classifier(tmp_path: Path):
    called = []

    def boom_classifier(_tool, _args):
        called.append(True)
        return PermissionDecision("allow", "from llm")

    engine = _make_engine(tmp_path, deny=["Bash(rm -rf *)"], classifier=boom_classifier)

    res1 = simulate_what_if(
        engine,
        tool_name="run_command",
        arguments={"command": "rm -rf /tmp/x"},
        mode="auto",
    )
    res2 = simulate_what_if(
        engine,
        tool_name="run_command",
        arguments={"command": "rm -rf /tmp/x"},
        mode="auto",
    )
    assert res1 == res2
    assert res1["behavior"] == "deny"
    assert res1["layer"] == "deny"
    assert res1["matched_rule"] == "Bash(rm -rf *)"
    assert res1["rule_source"] == "user"
    assert called == []

    # Candidate rule in what-if changes outcome without mutating base engine
    res_cand = simulate_what_if(
        engine,
        tool_name="run_command",
        arguments={"command": "git status"},
        mode="ask_permissions",
        candidate_rules={"allow": ["Bash(git status)"]},
    )
    assert res_cand["behavior"] == "allow"
    assert res_cand["rule_source"] == "candidate"
    # Base engine still asks
    res_base = simulate_what_if(
        engine,
        tool_name="run_command",
        arguments={"command": "git status"},
        mode="ask_permissions",
    )
    assert res_base["behavior"] == "ask"


def test_simulate_what_if_taint_hardening(tmp_path: Path):
    engine = _make_engine(tmp_path)
    res = simulate_what_if(
        engine,
        tool_name="run_command",
        arguments={"command": "echo hi"},
        mode="full_autonomy",
        turn_tainted=True,
        taint_policy="enforce",
    )
    assert res["behavior"] == "ask"
    assert res["taint_hardened"] is True
    assert res["person_label"]


def test_backtest_over_tool_activity_events_30_days(tmp_path: Path):
    db = create_engine(f"sqlite:///{tmp_path / 'bt.db'}")
    metadata.create_all(db)
    sink = PostgresToolActivitySink(db)

    sink.record_attempt_decision(
        attempt_id="att_1",
        tool_name="run_command",
        decision="ask",
        layer="default_ask",
        user_id="user_a",
        conversation_id="conv_1",
        initiator_kind="person",
        extra={"arguments": {"command": "git status"}, "permission_mode": "ask_permissions"},
    )
    sink.record_attempt_decision(
        attempt_id="att_2",
        tool_name="run_command",
        decision="ask",
        layer="default_ask",
        user_id="user_a",
        conversation_id="conv_1",
        initiator_kind="schedule",
        extra={"arguments": {"command": "npm test"}, "permission_mode": "ask_permissions"},
    )
    # Different user row must never appear
    sink.record_attempt_decision(
        attempt_id="att_other",
        tool_name="run_command",
        decision="ask",
        layer="default_ask",
        user_id="user_b",
        conversation_id="conv_b",
        extra={"arguments": {"command": "git status"}},
    )
    # Older than 30 days row must be ignored
    old_ts = datetime.now(UTC) - timedelta(days=45)
    with db.begin() as conn:
        conn.execute(insert(tool_activity_events).values(
            event_id="tae_old",
            event_type="tool.attempt_decided",
            user_id="user_a",
            agent_id="main",
            execution_id="exec_old",
            correlation_id="corr_old",
            invocation_id="inv_old",
            event={"payload": {"tool_name": "run_command", "decision": "ask", "arguments": {"command": "git status"}}},
            created_at=old_ts,
        ))

    attempts = list_attempts_for_backtest(db, "user_a", days=30)
    assert len(attempts) == 2

    perm_engine = _make_engine(tmp_path)
    report = run_rule_backtest(
        perm_engine,
        {"allow": ["Bash(git status)"], "deny": ["Bash(npm *)"]},
        attempts,
    )
    assert report["total_evaluated"] == 2
    assert report["newly_allowed"] == 1
    assert report["newly_denied"] == 1
    assert report["newly_asked"] == 0
    assert report["unchanged"] == 0
    assert len(report["changes"]) == 2


def test_explain_activity_event_scoped_by_user(tmp_path: Path):
    db = create_engine(f"sqlite:///{tmp_path / 'exp.db'}")
    metadata.create_all(db)
    sink = PostgresToolActivitySink(db)

    event_id = sink.record_attempt_decision(
        attempt_id="att_explain",
        tool_name="edit_file",
        decision="deny",
        layer="deny",
        rule="Edit(.env)",
        reason="denied by rule Edit(.env)",
        user_id="user_a",
        conversation_id="conv_a",
        initiator_kind="subagent",
    )

    found = explain_activity_event(sink, "user_a", event_id)
    assert found is not None
    assert found["event_id"] == event_id
    assert found["decision"] == "deny"
    assert found["layer"] == "deny"
    assert found["matched_rule"] == "Edit(.env)"
    assert found["initiator_kind"] == "subagent"
    assert found["person_label"]

    # Profile B cannot read A's explanation
    assert explain_activity_event(sink, "user_b", event_id) is None
    assert validate_candidate_rules({"allow": ["Bash(git status)"]}) == []
    assert validate_candidate_rules({"allow": ["???invalid???"]}) != []
