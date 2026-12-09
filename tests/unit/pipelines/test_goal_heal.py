"""D4 + plan 5.10: the worker's tick sends due retries, picks up lost goals and nudges an idle agent (and tells the person)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agentos.persistence.postgres.schema import metadata
from agentos.persistence.sqlite import create_local_engine, sqlite_url
from agentos.pipelines.goal import GoalController, GoalDeps, Idleness, TurnEvidence
from agentos.pipelines.goal_directive import is_goal_continuation
from agentos.pipelines.store import PipelineStore

CONV = "conv-1"
USER = "user-1"


@dataclass
class Receipt:
    turn_id: str


class Fakes:
    """The world around the controller, with every fact the tick reads settable."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.nudges: list[tuple[str, str]] = []
        self.discord: list[str] = []
        self.events: list[tuple[str, dict]] = []
        self.live: dict | None = None
        self.queued = False
        self.last_end: datetime | None = None
        self.idleness: Idleness | None = None
        self.minutes = 10

    def send(self, user_id, conversation_id, message, key, **kwargs):  # noqa: ANN001, ANN201
        self.sent.append((key, message))
        return Receipt(f"turn-{len(self.sent) + 1}")


class Evidence:
    def turn_evidence(self, turn):  # noqa: ANN001, ANN201
        return TurnEvidence(1, 0)

    def usage_total(self, conversation_id):  # noqa: ANN001, ANN201
        return (0, 0)

    def has_pending_work(self, turn):  # noqa: ANN001, ANN201
        return False


@pytest.fixture()
def rig(tmp_path: Path):  # noqa: ANN201
    engine = create_local_engine(sqlite_url(tmp_path / "orin.db"))
    metadata.create_all(engine)
    fakes = Fakes()
    clock = {"now": datetime.now(UTC)}
    runs = PipelineStore(engine)
    controller = GoalController(GoalDeps(
        runs=runs, evidence=Evidence(), send=fakes.send,
        emit=lambda turn, event: fakes.events.append((event.type.value, dict(event.payload))),
        live_turn=lambda conversation_id: fakes.live is not None, load_turn=lambda turn_id: {"turn_id": turn_id, "user_id": USER},
        now=lambda: clock["now"], queued_input=lambda conversation_id, user_id: fakes.queued,
        last_turn_end=lambda conversation_id: fakes.last_end, live_turn_row=lambda conversation_id: fakes.live,
        idleness=lambda turn: fakes.idleness, nudge=lambda user, conv, text, key: fakes.nudges.append((key, text)),
        idle_minutes=lambda: fakes.minutes, discord=lambda user, text: fakes.discord.append(text),
    ))
    controller.start(user_id=USER, conversation_id=CONV, objective="ship the release")
    fakes.sent.clear()  # the first message is not what these tests are about
    fakes.events.clear()

    class Rig:
        pass

    r = Rig()
    r.engine, r.fakes, r.clock, r.runs, r.controller = engine, fakes, clock, runs, controller
    r.run = lambda: runs.list_runs(CONV)[0]
    r.advance = lambda **kwargs: clock.__setitem__("now", clock["now"] + timedelta(**kwargs))
    r.fail = lambda code="PROVIDER_STREAM_FAILED", message="": controller.after_turn(
        {"turn_id": f"f{len(runs.steps_of(r.run().run_id))}", "conversation_id": CONV, "user_id": USER, "error_code": code, "error_message": message},
        "failed",
    )
    return r


def kinds(rig) -> list[str]:  # noqa: ANN001
    return [kind for kind, _ in rig.fakes.events]


# ------------------------------------------------------------------------------------------------ retries
def test_a_retry_that_is_not_due_yet_is_left_alone_and_a_due_one_is_sent(rig) -> None:  # noqa: ANN001
    assert rig.fail() == "retry_scheduled"
    assert rig.controller.heal() == [] and rig.fakes.sent == []
    rig.advance(seconds=61)
    actions = rig.controller.heal()
    assert actions == [f"{rig.run().run_id}:retry_sent"]
    key, message = rig.fakes.sent[0]
    assert is_goal_continuation(message) and "ship the release" in message and "PROVIDER_STREAM_FAILED" in message
    assert rig.controller.status(CONV).next_attempt is None  # the scheduled attempt was sent: nothing is pending
    rig.fakes.live = {"turn_id": "turn-2", "user_id": USER, "conversation_id": CONV}  # the attempt is now a live turn
    assert rig.controller.heal() == [] and len(rig.fakes.sent) == 1  # a second pass does not send it again


def test_a_usage_limit_retry_waits_for_the_reset_then_continues_without_a_retry_note(rig) -> None:  # noqa: ANN001
    reset = (rig.clock["now"] + timedelta(hours=2)).isoformat()
    assert rig.fail("QUOTA_EXCEEDED", f"limit reached, resets at {reset}") == "quota_wait"
    rig.advance(hours=1, minutes=59)
    assert rig.controller.heal() == []
    rig.advance(minutes=3)
    assert rig.controller.heal() == [f"{rig.run().run_id}:retry_sent"]
    assert "temporary failure" not in rig.fakes.sent[0][1]


def test_a_retry_waits_while_the_person_has_text_queued_or_a_turn_is_queued(rig) -> None:  # noqa: ANN001
    rig.fail()
    rig.advance(minutes=2)
    rig.fakes.queued = True
    assert rig.controller.heal() == [] and rig.fakes.sent == []
    rig.fakes.queued = False
    rig.fakes.live = None
    assert len(rig.controller.heal()) == 1


# ---------------------------------------------------------------------------------- lost turns, restarts
def test_a_goal_without_a_live_turn_or_a_scheduled_retry_is_picked_up_after_60_seconds(rig) -> None:  # noqa: ANN001
    rig.advance(seconds=30)
    rig.fakes.last_end = rig.clock["now"] - timedelta(seconds=30)
    assert rig.controller.heal() == []  # just ended: after_turn is about to continue it
    rig.advance(seconds=45)
    actions = rig.controller.heal()
    assert actions == [f"{rig.run().run_id}:recovered"]
    assert "was lost" in rig.fakes.sent[0][1] and is_goal_continuation(rig.fakes.sent[0][1])
    assert "notification.pushed" in kinds(rig) and rig.fakes.discord  # the person is told, Discord included when on


def test_the_goal_is_not_picked_up_while_the_person_has_queued_text_or_a_turn_is_live(rig) -> None:  # noqa: ANN001
    rig.advance(minutes=5)
    rig.fakes.queued = True
    assert rig.controller.heal() == []
    rig.fakes.queued = False
    rig.fakes.live = {"turn_id": "t-live", "user_id": USER, "conversation_id": CONV}
    rig.fakes.idleness = Idleness(rig.clock["now"], False, False, False)
    assert rig.controller.heal() == []  # a live turn is the idle watch's business, and it is active
    assert rig.fakes.sent == []


def test_parked_cancelled_or_succeeded_goals_are_not_touched(rig) -> None:  # noqa: ANN001
    rig.controller.after_turn({"turn_id": rig.run().turn_id, "conversation_id": CONV, "user_id": USER}, "cancelled")
    rig.advance(hours=3)
    assert rig.controller.heal() == [] and rig.fakes.sent == []


def test_the_tick_never_raises(rig) -> None:  # noqa: ANN001
    rig.controller.deps.runs = type("Broken", (), {"list_running": lambda self, pipeline_id: (_ for _ in ()).throw(RuntimeError("db"))})()
    assert rig.controller.heal() == []
    rig.controller.deps.runs = rig.runs
    rig.controller.deps.queued_input = lambda c, u: (_ for _ in ()).throw(RuntimeError("queue"))
    rig.advance(minutes=5)
    assert rig.controller.heal() == []  # one broken goal is logged, the pass goes on


# ------------------------------------------------------------------------------------------- idle watch
def live_turn(rig, idle_for_minutes: float, **flags):  # noqa: ANN001, ANN201
    rig.fakes.live = {"turn_id": "t-live", "user_id": USER, "conversation_id": CONV, "turn_kind": None}
    rig.fakes.idleness = Idleness(rig.clock["now"] - timedelta(minutes=idle_for_minutes), **{"tool_in_flight": False, "input_pending": False, "subagent_running": False, **flags})


def test_a_quiet_live_turn_is_nudged_through_the_queue_and_the_person_is_told(rig) -> None:  # noqa: ANN001
    live_turn(rig, 11)
    assert rig.controller.heal() == [f"{rig.run().run_id}:nudged"]
    (key, text), = rig.fakes.nudges
    assert key.startswith(f"goal-nudge:{rig.run().run_id}:") and is_goal_continuation(text) and "11 minutes" in text
    assert kinds(rig) == ["goal.idle_nudged", "notification.pushed"]
    assert rig.fakes.discord and "nudged" in rig.fakes.discord[0]
    assert rig.controller.status(CONV).idle_nudges == 1 and rig.run().state == "running"  # the goal keeps going


def test_no_nudge_before_the_window_and_at_most_one_per_window(rig) -> None:  # noqa: ANN001
    live_turn(rig, 9)
    assert rig.controller.heal() == []
    live_turn(rig, 12)
    assert len(rig.controller.heal()) == 1
    rig.advance(minutes=4)
    live_turn(rig, 16)
    assert rig.controller.heal() == [] and len(rig.fakes.nudges) == 1
    rig.advance(minutes=7)
    live_turn(rig, 23)
    assert len(rig.controller.heal()) == 1 and len(rig.fakes.nudges) == 2


@pytest.mark.parametrize("flags", [{"tool_in_flight": True}, {"input_pending": True}, {"subagent_running": True}])
def test_a_tool_in_flight_a_pending_question_or_a_running_subagent_is_not_idleness(rig, flags) -> None:  # noqa: ANN001
    live_turn(rig, 60, **flags)
    assert rig.controller.heal() == [] and rig.fakes.nudges == []


def test_the_window_is_the_setting_with_a_floor_of_two_minutes(rig) -> None:  # noqa: ANN001
    rig.fakes.minutes = 1
    live_turn(rig, 1.5)
    assert rig.controller.heal() == []
    live_turn(rig, 2.5)
    assert len(rig.controller.heal()) == 1


def test_after_three_nudges_without_any_action_it_only_notifies_until_there_is_activity(rig) -> None:  # noqa: ANN001
    for round_number in range(1, 4):
        live_turn(rig, 10 * round_number + 1)
        rig.advance(minutes=10)
        assert rig.controller.heal()[0].endswith(":nudged")
    assert len(rig.fakes.nudges) == 3
    rig.advance(minutes=10)
    live_turn(rig, 45)
    assert rig.controller.heal()[0].endswith(":idle_notified")
    assert len(rig.fakes.nudges) == 3  # nothing more is injected
    assert rig.fakes.discord[-1].count("3 nudges") == 1 and rig.run().state == "running"
    # the agent acts again: the count starts over
    rig.advance(minutes=20)
    live_turn(rig, 11)
    assert rig.controller.heal()[0].endswith(":nudged") and len(rig.fakes.nudges) == 4


def test_the_turns_orin_runs_by_itself_are_not_nudged(rig) -> None:  # noqa: ANN001
    live_turn(rig, 30)
    rig.fakes.live["turn_kind"] = "compact"
    assert rig.controller.heal() == []


# ------------------------------------------------------------- real store: the queries behind the tick
def _real_world():  # noqa: ANN202
    from sqlalchemy import create_engine

    from agentos.conversations.chat import PostgresChatStore
    from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore

    eng = create_engine("sqlite://", future=True)
    metadata.create_all(eng)
    store = PostgresChatStore(eng, activity_store=PostgresAgenticActivityStore(eng, cursor_secret="test-secret"))
    first = store.create(user_id=USER, message="oi", provider="anthropic", model_id="claude-sonnet-5-5", idempotency_key="k0")
    return eng, store, first


def _event(eng, first, turn_id: str, kind: str, minutes_ago: float, n: int) -> None:  # noqa: ANN001
    from sqlalchemy import insert

    from agentos.persistence.postgres.schema import conversation_activity_events

    with eng.begin() as connection:
        connection.execute(insert(conversation_activity_events).values(
            event_id=f"e{n}", conversation_id=first.conversation_id, user_id=USER, turn_id=turn_id, execution_id="x", agent_id="main",
            event_type=kind, sequence=1000 + n, summary=kind, payload={}, visibility="user",
            created_at=datetime.now(UTC) - timedelta(minutes=minutes_ago),
        ))


def test_the_store_tells_idleness_apart_from_a_tool_in_flight_and_a_pending_approval() -> None:
    from agentos.pipelines.goal import StoreGoalEvidence

    eng, store, first = _real_world()
    evidence = StoreGoalEvidence(store)
    claimed = store.claim(first.turn_id)
    turn = dict(claimed)
    turn["started_at"] = datetime.now(UTC) - timedelta(minutes=40)  # the events below happen inside the turn
    quiet = evidence.idleness(turn)
    assert timedelta(minutes=39) < datetime.now(UTC) - quiet.last_activity < timedelta(minutes=41)  # no event: the start is the floor
    assert (quiet.tool_in_flight, quiet.input_pending, quiet.subagent_running) == (False, False, False)
    _event(eng, first, first.turn_id, "assistant.delta", 30, 1)
    _event(eng, first, first.turn_id, "goal.continued", 0, 2)  # the goal's own events are not signs of life
    _event(eng, first, first.turn_id, "notification.pushed", 0, 3)
    seen = evidence.idleness(turn)
    assert timedelta(minutes=29) < datetime.now(UTC) - seen.last_activity < timedelta(minutes=31)
    _event(eng, first, first.turn_id, "tool.requested", 20, 4)
    assert evidence.idleness(turn).tool_in_flight is True
    _event(eng, first, first.turn_id, "tool.finished", 19, 5)
    assert evidence.idleness(turn).tool_in_flight is False
    _event(eng, first, first.turn_id, "tool.permission_required", 18, 6)
    assert evidence.idleness(turn).input_pending is True
    _event(eng, first, first.turn_id, "tool.permission_resolved", 17, 7)
    assert evidence.idleness(turn).input_pending is False
    assert evidence.live_turn_row(first.conversation_id)["turn_id"] == first.turn_id
    assert evidence.queued_input(first.conversation_id, USER) is False
    store.enqueue_input(user_id=USER, conversation_id=first.conversation_id, content="oi de novo")
    assert evidence.queued_input(first.conversation_id, USER) is True


def test_the_workers_recovery_pass_runs_the_goal_tick_and_a_lost_goal_gets_its_next_turn() -> None:
    from sqlalchemy import update

    from agentos.persistence.postgres.schema import conversation_turns, pipeline_runs
    from agentos.workers.publisher import heal_goals

    eng, store, first = _real_world()
    controller = GoalController.from_store(store)
    started = controller.start(user_id=USER, conversation_id=first.conversation_id, objective="ship the release")
    old = datetime.now(UTC) - timedelta(hours=1)
    with eng.begin() as connection:  # the turns ended an hour ago and nobody reacted (Orin was closed)
        connection.execute(update(conversation_turns).where(conversation_turns.c.conversation_id == first.conversation_id).values(
            state="completed", finished_at=old, updated_at=old, started_at=old,
        ))
        connection.execute(update(pipeline_runs).where(pipeline_runs.c.run_id == started.run_id).values(started_at=old))
    actions = heal_goals(store)
    # The goal's turn completed and only its hook was lost: the tick does what the hook would have done (counts the
    # turn and continues), without the "a turn was lost" notice (red team, round 1).
    assert actions == [f"{started.run_id}:continued"]
    assert controller.status(first.conversation_id, USER).turns == 1
    rows = eng.connect().execute(conversation_turns.select().order_by(conversation_turns.c.id)).mappings().all()
    assert len(rows) == 3 and rows[-1]["initiator_kind"] == "person"
    assert heal_goals(store) == []  # the new turn is live: nothing to do
    assert heal_goals(object()) == []  # a store without a database has no goals
