"""Red team of Fase 1, round 4 (approved), the two cheap fixes.

1. A claim of the tick dated more than ``CLAIM_TTL`` in the future (the clock went back after a crash) is stale too.
2. The fatal texts: the model failure is anchored on the API's ``"message":"model: ..."``, so a file or a route that
   merely mentions "model" stays transient; an expired token followed by "refresh" stays transient, unless the refresh
   is the "obtain a new token or refresh" advice of the real OAuth message.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update

from agentos.persistence.postgres.schema import pipeline_runs
from agentos.pipelines.goal import CLAIM_TTL, _claim_token
from agentos.pipelines.goal_errors import classify

from .test_goal_red_team_round2 import (
    _age_everything,
    _end,
    _live,
    _start,
    _state,
    world,  # noqa: F401 - the fixture
)
from .test_goal_red_team_round3 import _bound


@pytest.mark.parametrize("ahead", [timedelta(days=1), CLAIM_TTL + timedelta(seconds=5)])
def test_a_claim_dated_in_the_future_is_stale(world, ahead: timedelta) -> None:  # noqa: ANN001, F811
    started = _start(world)
    first = f"goal:{started.run_id}:0"
    _end(world, first, "failed")
    _age_everything(world, 600)
    future = _claim_token(first, datetime.now(UTC) + ahead)
    with world.engine.begin() as c:
        c.execute(update(pipeline_runs).values(turn_id=future))
    actions = [world.controller.heal() for _ in range(3)]
    assert any(actions), actions
    assert _state(world)[0] == "running"
    assert len(_live(world)) == 1, _live(world)
    assert not str(_bound(world)).startswith("heal:")


def test_a_claim_slightly_in_the_future_is_left_to_its_owner(world) -> None:  # noqa: ANN001, F811
    started = _start(world)
    _end(world, f"goal:{started.run_id}:0", "failed")
    _age_everything(world, 600)
    near = _claim_token(f"goal:{started.run_id}:0", datetime.now(UTC) + timedelta(minutes=1))
    with world.engine.begin() as c:
        c.execute(update(pipeline_runs).values(turn_id=near))
    assert world.controller.heal() == []
    assert _bound(world) == near


_NOW = datetime(2026, 12, 9, 12, tzinfo=UTC)


@pytest.mark.parametrize(
    "message",
    [
        '{"type":"not_found_error","message":"File not found: src/model.py"}',
        'API Error: 404 {"type":"error","error":{"type":"not_found_error","message":"file_011 not found"}} (model claude-opus)',
        "not_found_error: route /v1/files/abc not found while the model was streaming",
        "access token expired, refresh in progress",
        "token expired; will refresh",
    ],
)
@pytest.mark.parametrize("code", ["PROVIDER_FAILED", "", "CLI_EXIT"])
def test_round_four_false_fatals_are_transient(code: str, message: str) -> None:
    assert classify(code, message, now=_NOW).kind != "fatal"


@pytest.mark.parametrize(
    "message",
    [
        'API Error: 404 {"type":"error","error":{"type":"not_found_error","message":"model: claude-xyz"}}',
        '{\\"type\\":\\"not_found_error\\",\\"message\\":\\"model: claude-xyz\\"}',
        "OAuth token has expired. Please obtain a new token or refresh your existing token.",
    ],
)
def test_the_real_model_and_oauth_failures_stay_fatal(message: str) -> None:
    assert classify("PROVIDER_FAILED", message, now=_NOW).kind == "fatal"
