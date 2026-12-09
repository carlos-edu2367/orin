"""Red team of Fase 1, round 3, reproduced against the real chat store and fixed.

Blocking 1 (D4): the Stop button ends the goal, also when it hits the person's turn the goal had given way to; only a
Stop that reached ``/compact``/``!shell``/``/pipeline`` turns alone leaves it running, and "send now" still gives way.
Blocking 2: a claim of the tick that is never released (a busy database, a crash between claim and send) no longer
leaves the goal ``running`` with nobody to continue it: the release is retried, and a stale claim is taken back.
Plus: real auth/model failures of the Anthropic API and the Claude CLI are fatal again.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from agentos.persistence.postgres.schema import pipeline_runs
from agentos.pipelines import goal as goal_module
from agentos.pipelines.goal import CLAIM_TTL, _claim_token, _parse_claim
from agentos.pipelines.goal_errors import classify

from .test_goal_red_team_round2 import (
    USER,
    _age_everything,
    _end,
    _live,
    _make_retry_due,
    _set_turn,
    _start,
    _state,
    _turn,
    world,  # noqa: F401 - the fixture
)


def _bound(w) -> str | None:  # noqa: ANN001
    with w.engine.connect() as c:
        return c.execute(select(pipeline_runs.c.turn_id)).scalar()


# ------------------------------------------------------------------------- blocking 1: Stop ends the goal (D4)
def test_send_now_then_stop_on_the_persons_turn_stops_the_goal(world) -> None:  # noqa: ANN001, F811
    started = _start(world)
    world.app.cancel(world.conversation_id, USER, keep_subagents=True)
    world.app.send(USER, world.conversation_id, "PERSON: switch to B", "sn-1")
    assert world.controller.after_turn(_turn(world, f"goal:{started.run_id}:0"), "cancelled") == "deferred"
    _set_turn(world, "sn-1", state="running", started_at=datetime.now(UTC))

    world.store.request_cancel(world.conversation_id, USER)  # Stop, no keep_subagents
    assert _state(world) == ("interrupted", "turn_cancelled")
    assert world.controller.after_turn(_turn(world, "sn-1"), "cancelled") == "no_goal"
    assert _live(world) == []
    _age_everything(world)
    assert world.controller.heal() == []
    assert _live(world) == []


def test_stop_on_the_promoted_persons_turn_stops_the_goal(world) -> None:  # noqa: ANN001, F811
    started = _start(world)
    world.store.enqueue_input(user_id=USER, conversation_id=world.conversation_id, content="PERSON: and X?", idempotency_key="q1")
    assert world.controller.after_turn(_end(world, f"goal:{started.run_id}:0"), "completed") == "deferred"
    assert world.controller.deps.promote_queue(world.conversation_id, USER)
    person = _live(world)[0][1]
    _set_turn(world, person, state="running", started_at=datetime.now(UTC))

    world.store.request_cancel(world.conversation_id, USER)
    assert _state(world) == ("interrupted", "turn_cancelled")
    assert world.controller.after_turn(_turn(world, person), "cancelled") == "no_goal"
    assert _live(world) == []


def test_stop_on_a_compact_turn_still_keeps_the_goal(world) -> None:  # noqa: ANN001, F811
    started = _start(world)
    first = f"goal:{started.run_id}:0"
    _end(world, first)
    world.app.request_compaction(USER, world.conversation_id, "", "cmp-1")
    assert world.controller.after_turn(_turn(world, first), "completed") == "deferred"
    world.store.request_cancel(world.conversation_id, USER)
    assert _state(world) == ("running", None)
    assert world.controller.after_turn(_turn(world, "cmp-1"), "cancelled") == "continued"
    assert len(_live(world)) == 1


def test_send_now_still_gives_way(world) -> None:  # noqa: ANN001, F811
    started = _start(world)
    world.app.cancel(world.conversation_id, USER, keep_subagents=True)
    world.app.send(USER, world.conversation_id, "PERSON", "sn-1")
    assert _state(world) == ("running", None)
    assert world.controller.after_turn(_turn(world, f"goal:{started.run_id}:0"), "cancelled") == "deferred"
    assert world.controller.after_turn(_end(world, "sn-1"), "completed") == "continued"
    assert _state(world) == ("running", None)


def test_stop_naming_an_unknown_turn_stops_the_goal(world) -> None:  # noqa: ANN001, F811
    _start(world)
    assert world.controller.on_cancel(world.conversation_id, USER, ["no-such-turn"]) == "stopped"
    assert _state(world) == ("interrupted", "turn_cancelled")


# --------------------------------------------------------------- blocking 2: a claim that is never released
def test_the_claim_token_carries_when_it_was_taken_and_what_it_replaced() -> None:
    now = datetime(2026, 12, 9, 12, tzinfo=UTC)
    token = _claim_token("goal:run-1:2:0", now)
    assert token.startswith("heal:")
    assert _parse_claim(token) == (now, "goal:run-1:2:0")
    assert _parse_claim(_claim_token(None, now)) == (now, None)
    assert _parse_claim("heal:deadbeef") == (None, None)
    assert len(_claim_token("x" * 300, now)) <= 255


def test_a_release_that_fails_is_retried_on_the_next_tick(world, monkeypatch) -> None:  # noqa: ANN001, F811
    """Reproduction A: the send fails and the release raises "database is locked"; the next tick still continues."""
    started = _start(world)
    first = f"goal:{started.run_id}:0"
    _end(world, first, "failed")  # its hook was lost
    _age_everything(world, 3)
    runs = world.controller._runs
    real = runs.claim_turn

    def flaky(run_id, expected, turn_id):  # noqa: ANN001, ANN202
        if str(expected or "").startswith("heal:"):
            raise RuntimeError("database is locked")
        return real(run_id, expected, turn_id)

    monkeypatch.setattr(runs, "claim_turn", flaky)
    monkeypatch.setattr(world.controller.deps, "send", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    world.controller.heal()
    monkeypatch.undo()
    assert str(_bound(world)).startswith("heal:")

    world.controller.heal()  # the leftover claim is released first
    assert not str(_bound(world)).startswith("heal:")
    _age_everything(world, 120)
    _make_retry_due(world)
    world.controller.heal()
    assert _state(world)[0] == "running"
    assert len(_live(world)) == 1, _live(world)
    assert goal_module._UNRELEASED_CLAIMS == {}


def test_a_stale_claim_after_a_crash_is_taken_back(world) -> None:  # noqa: ANN001, F811
    """Reproduction B: the process died between claim and send; the turn_id stayed a claim for hours."""
    started = _start(world)
    _end(world, f"goal:{started.run_id}:0", "failed")
    _age_everything(world, 600)
    with world.engine.begin() as c:
        c.execute(update(pipeline_runs).values(turn_id="heal:deadbeef"))  # a token this format cannot even read
    actions = world.controller.heal()
    assert actions == [f"{started.run_id}:recovered"], actions
    assert len(_live(world)) == 1
    assert not str(_bound(world)).startswith("heal:")


def test_a_stale_claim_restores_the_turn_it_replaced(world) -> None:  # noqa: ANN001, F811
    started = _start(world)
    first = f"goal:{started.run_id}:0"
    failed = {**_end(world, first, "failed"), "error_code": "PROVIDER_STREAM_FAILED"}
    assert world.controller.after_turn(failed, "failed") == "retry_scheduled"
    _make_retry_due(world)
    _age_everything(world, 3)
    old = _claim_token(first, datetime.now(UTC) - CLAIM_TTL - timedelta(seconds=1))
    with world.engine.begin() as c:
        c.execute(update(pipeline_runs).values(turn_id=old))
    assert world.controller.heal() == [f"{started.run_id}:retry_sent"]  # the scheduled retry, not "Orin restarted"
    assert len(_live(world)) == 1
    assert world.discord == []


def test_a_fresh_claim_is_left_to_its_owner(world) -> None:  # noqa: ANN001, F811
    started = _start(world)
    _end(world, f"goal:{started.run_id}:0", "failed")
    _age_everything(world, 600)
    fresh = _claim_token(f"goal:{started.run_id}:0", datetime.now(UTC) - timedelta(minutes=1))
    with world.engine.begin() as c:
        c.execute(update(pipeline_runs).values(turn_id=fresh))
    assert world.controller.heal() == []
    assert _bound(world) == fresh


# --------------------------------------------------------------------------- non-blocking 1: fatal texts
_NOW = datetime(2026, 12, 9, 12, tzinfo=UTC)


@pytest.mark.parametrize("code", ["PROVIDER_FAILED", "", "CLI_EXIT"])
@pytest.mark.parametrize(
    "message",
    [
        "OAuth token has expired. Please obtain a new token or refresh your existing token.",
        'API Error: 404 {"type":"error","error":{"type":"not_found_error","message":"model: claude-xyz"}}',
        "There's an issue with the selected model (claude-xyz). It may not exist or you may not have access to it.",
        "401 Unauthorized", "Please run /login", "invalid x-api-key", "Credit balance is too low", "model claude-xyz not found",
        "model_not_found", "Not logged in · Please run /login", "HTTP 401", "status code 401", "Error: 401",
    ],
)
def test_real_auth_and_model_failures_are_fatal(code: str, message: str) -> None:
    assert classify(code, message, now=_NOW).kind == "fatal"


@pytest.mark.parametrize(
    "message",
    [
        "see https://github.com/x/y/issues/401", "Request to http://localhost:3000/login timed out", "GET /login 500",
        "stream closed after 401 events", "process exited 1 after 401 seconds", "Session token expired, refreshing",
        "The model produced an invalid tool call: tool 'Foo' not found", "npm ERR! 404 model not found in registry",
        "model is overloaded", "the model's response was cut", "Overloaded: model claude-sonnet is temporarily unavailable",
        'API Error: 404 {"type":"not_found_error","message":"file: /tmp/x"}',
    ],
)
def test_round_two_transients_stay_transient(message: str) -> None:
    assert classify("PROVIDER_FAILED", message, now=_NOW).kind != "fatal"
