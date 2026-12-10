"""The /goal controller (D3, D4): no ceilings, internal continuations, retry with backoff, limits that wait, evidence to finish."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agentos.persistence.postgres.schema import metadata
from agentos.persistence.sqlite import create_local_engine, sqlite_url
from agentos.pipelines.goal import GoalController, GoalDeps, GoalError, TurnEvidence
from agentos.pipelines.goal_directive import is_goal_continuation
from agentos.pipelines.store import PipelineStore

CONV = "conv-1"
USER = "user-1"


@dataclass
class Receipt:
    turn_id: str


class FakeChat:
    """Idempotent on the key, like ``ChatApplication.send``."""

    def __init__(self) -> None:
        self.by_key: dict[str, Receipt] = {}
        self.sent: list[tuple[str, str, dict]] = []

    def send(self, user_id, conversation_id, message, key, **kwargs):  # noqa: ANN001, ANN201
        if key not in self.by_key:
            self.by_key[key] = Receipt(f"turn-{len(self.by_key) + 1}")
            self.sent.append((key, message, kwargs))
        return self.by_key[key]


class FakeEvidence:
    def __init__(self) -> None:
        self.usage = (0, 0)
        self.pending = False
        self.live = False
        self.evidence = TurnEvidence(1, 0)

    def turn_evidence(self, turn):  # noqa: ANN001, ANN201
        return self.evidence

    def usage_total(self, conversation_id):  # noqa: ANN001, ANN201
        return self.usage

    def has_pending_work(self, turn):  # noqa: ANN001, ANN201
        return self.pending


@pytest.fixture()
def engine(tmp_path: Path):
    eng = create_local_engine(sqlite_url(tmp_path / "orin.db"))
    metadata.create_all(eng)
    yield eng
    eng.dispose()


class Rig:
    def __init__(self, engine) -> None:  # noqa: ANN001
        self.runs = PipelineStore(engine)
        self.chat = FakeChat()
        self.evidence = FakeEvidence()
        self.events: list = []
        self.clock = datetime.now(UTC)  # the run is stamped with the real clock: the rig clock moves from there
        self.quota_reset: datetime | None = None
        self.controller = GoalController(GoalDeps(
            runs=self.runs, evidence=self.evidence, send=self.chat.send,
            emit=lambda turn, event: self.events.append((turn["turn_id"], event.type.value, event.payload)),
            live_turn=lambda conversation_id: self.evidence.live,
            load_turn=lambda turn_id: {"turn_id": turn_id},
            now=lambda: self.clock, quota_reset=lambda turn: self.quota_reset,
        ))
        self.counter = 0

    def start(self, **kwargs):  # noqa: ANN003, ANN201
        values = dict(user_id=USER, conversation_id=CONV, objective="create x.txt with hello")
        values.update(kwargs)
        return self.controller.start(**values)

    def end_turn(self, state: str = "completed", *, tokens: int = 1000, kind: str | None = None, code: str = "", message: str = "", tools: int = 1, files: int = 0):  # noqa: ANN201
        """A turn of the conversation ends having spent ``tokens`` more; returns what the controller did."""
        self.counter += 1
        self.evidence.usage = (self.evidence.usage[0] + tokens, self.evidence.usage[1])
        self.evidence.evidence = TurnEvidence(tools, files)
        # A cancelled turn is the goal's own one (the one the run is bound to), as the worker delivers it: cancelling
        # another turn (a /compact, the person's own) no longer parks the goal.
        bound = self.run().turn_id if state == "cancelled" else None
        turn = {
            "turn_id": bound or f"t{self.counter}", "conversation_id": CONV, "user_id": USER, "provider": "anthropic",
            "model_id": "claude-sonnet-5-5", "turn_kind": kind, "effort": "high", "error_code": code, "error_message": message,
        }
        return self.controller.after_turn(turn, state)

    def run(self):  # noqa: ANN201
        return self.runs.list_runs(CONV)[0]

    def steps(self, step_id: str):  # noqa: ANN201
        return [s for s in self.runs.steps_of(self.run().run_id) if s.step_id == step_id]

    def due_in(self) -> timedelta:
        """How far the last scheduled attempt is from the rig clock."""
        return datetime.fromisoformat(self.steps("retomada_agendada")[-1].output["next_attempt_at"]) - self.clock

    def event_types(self) -> list[str]:
        return [e[1] for e in self.events]


# --------------------------------------------------------------------------------------------- start
def test_start_creates_the_goal_run_and_sends_the_objective_alone_as_message_zero(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    started = rig.start(workspace_root="/ws")
    run = rig.run()
    assert (run.pipeline_id, run.source, run.state, run.workspace_root) == ("goal", "builtin", "running", "/ws")
    assert run.inputs["objetivo"] == "create x.txt with hello" and run.inputs["max_tokens"] is None
    assert run.inputs["usage_baseline"] == {"input": 0, "output": 0}
    assert rig.chat.sent[0][0] == f"goal:{run.run_id}:0"
    assert rig.chat.sent[0][1] == "create x.txt with hello"  # what the person typed, with no directive glued to it
    assert (started.run_id, started.turn_id, run.turn_id) == (run.run_id, "turn-1", "turn-1")
    assert rig.event_types() == ["goal.started"]


def test_a_second_goal_in_the_same_conversation_is_refused_with_goal_active(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    with pytest.raises(GoalError) as refused:
        rig.start(objective="another")
    assert (refused.value.code, refused.value.status) == ("GOAL_ACTIVE", 409)
    assert len(rig.chat.sent) == 1


@pytest.mark.parametrize("kwargs", [{"objective": "   "}, {"objective": "x" * 100_001}, {"max_tokens": 999}])
def test_start_validates_the_objective_and_the_token_budget(engine, kwargs) -> None:  # noqa: ANN001
    with pytest.raises(GoalError) as refused:
        Rig(engine).start(**kwargs)
    assert refused.value.status == 422


def test_there_is_no_ceiling_by_default_and_a_huge_budget_is_accepted(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    status = rig.controller.status(CONV)
    assert (status.max_tokens, status.remaining_tokens) == (None, None)
    assert rig.end_turn(tokens=900_000_000) == "continued"  # nothing to exceed
    other = Rig(engine)
    other.controller.start(user_id=USER, conversation_id="conv-2", objective="g", max_tokens=50_000_000)
    assert other.controller.status("conv-2").max_tokens == 50_000_000


def test_the_budget_defaults_to_the_configured_value_with_a_floor(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.controller.deps.default_max_tokens = 250_000
    rig.controller.start(user_id=USER, conversation_id=CONV, objective="g")
    assert rig.run().inputs["max_tokens"] == 250_000
    low = Rig(engine)
    low.controller.deps.default_max_tokens = 10
    low.controller.start(user_id=USER, conversation_id="conv-2", objective="g")
    assert low.controller.status("conv-2").max_tokens == 1_000


def test_a_failed_send_does_not_leave_an_active_goal(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.controller.deps.send = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down"))
    with pytest.raises(RuntimeError):
        rig.start()
    assert rig.run().state == "cancelled"
    rig.controller.deps.send = rig.chat.send
    rig.start()  # not blocked by the failed attempt


def test_the_baseline_keeps_earlier_conversation_usage_out_of_the_goal(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.evidence.usage = (5000, 0)
    rig.start()
    rig.end_turn(tokens=800)
    assert rig.run().used_tokens == 800


# ------------------------------------------------------------------- continue: no evaluator, no ceilings
def test_a_finished_turn_sends_an_internal_continuation_with_the_directive(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    run_id = rig.start().run_id
    rig.clock = rig.run().started_at + timedelta(minutes=65)
    assert rig.end_turn() == "continued"
    key, message, kwargs = rig.chat.sent[1]
    assert key == f"goal:{run_id}:1:0" and kwargs == {"effort": "high"}
    assert is_goal_continuation(message)  # the chat draws it as a system chip, never as a message of the person
    assert "Continuation 1" in message and "1h 5min elapsed" in message
    assert "create x.txt with hello" in message  # the objective, intact
    assert "UpdateGoal" in message and "evidence" in message and "without asking the person" in message
    assert "change your strategy" not in message  # the turn used a tool
    assert rig.run().turn_id == "turn-2" and rig.run().state == "running"
    assert rig.event_types() == ["goal.started", "goal.continued"]
    assert rig.events[1][2]["turn_index"] == 1


def test_the_continuation_speaks_the_language_of_the_turn(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    turn = {"turn_id": "t1", "conversation_id": CONV, "user_id": USER, "effective_response_language": "pt-BR"}
    rig.controller.after_turn(turn, "completed")
    message = rig.chat.sent[1][1]
    assert message.startswith("[Sistema · Goal]") and is_goal_continuation(message)
    assert "Continuação 1" in message and "auditoria" in message


def test_a_turn_without_tools_asks_to_change_the_strategy_and_never_stops_the_goal(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    assert [rig.end_turn(tools=0) for _ in range(6)] == ["continued"] * 6
    assert "change your strategy" in rig.chat.sent[1][1]
    assert rig.end_turn(tools=2) == "continued" and "change your strategy" not in rig.chat.sent[-1][1]
    assert rig.run().state == "running"


def test_there_is_no_turn_ceiling(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    assert {rig.end_turn(tokens=10) for _ in range(120)} == {"continued"}
    assert rig.run().state == "running" and rig.controller.status(CONV).turns == 120


def test_the_same_hook_delivered_twice_does_not_duplicate_the_turn_or_the_message(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    turn = {"turn_id": "t1", "conversation_id": CONV, "user_id": USER}
    rig.evidence.usage = (1000, 0)
    rig.controller.after_turn(turn, "completed")
    rig.controller.after_turn(turn, "completed")
    assert len(rig.chat.sent) == 2 and len(rig.steps("turno")) == 1


def test_queued_text_or_a_live_turn_defers_to_the_next_turn_end(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    rig.evidence.pending = True
    assert rig.end_turn() == "deferred" and len(rig.chat.sent) == 1 and rig.steps("turno") == []
    rig.evidence.pending = False
    assert rig.end_turn() == "continued"


def test_the_tokens_of_a_turn_are_the_real_ones_and_total_the_journal(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    rig.end_turn(tokens=700)
    rig.end_turn(tokens=300)
    rows = rig.runs.steps_of(rig.run().run_id)
    assert rig.run().used_tokens == sum(s.input_tokens + s.output_tokens for s in rows) == 1000


# ------------------------------------------------------------------------------------ the person's budget
def test_a_budget_the_person_set_ends_the_goal_as_resumable_and_notifies(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start(max_tokens=1000)
    assert rig.end_turn(tokens=1500) == "budget"
    run = rig.run()
    assert (run.state, run.stop_reason) == ("budget_exceeded", "budget") and len(rig.chat.sent) == 1
    assert rig.event_types()[-2:] == ["goal.finished", "notification.pushed"]
    status = rig.controller.resume(user_id=USER, conversation_id=CONV, max_tokens=50_000)
    assert (status.state, status.max_tokens, status.window_used_tokens, status.remaining_tokens) == ("running", 50_000, 0, 50_000)
    assert status.used_tokens == 1500  # the journal total keeps counting
    assert rig.end_turn(tokens=500) == "continued"


# ------------------------------------------------------------------------- failures: retry, wait, stop
@pytest.mark.parametrize(
    "code", ["PROVIDER_RETRY_EXHAUSTED", "PROVIDER_STREAM_FAILED", "TURN_DEADLINE_EXCEEDED", "REPEATED_TOOL_FAILURE", "ITERATION_LIMIT",
             "MAX_TURNS", "provider_unavailable", "SOMETHING_NEW"],
)
def test_a_transient_failure_keeps_the_goal_running_and_schedules_a_retry(engine, code: str) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    assert rig.end_turn("failed", code=code) == "retry_scheduled"
    run = rig.run()
    assert (run.state, run.stop_reason) == ("running", None)
    assert rig.due_in() == timedelta(minutes=1) and rig.steps("retomada_agendada")[-1].output["error_code"] == code
    assert len(rig.chat.sent) == 1  # the tick of the worker sends it, not the hook
    status = rig.controller.status(CONV)
    assert status.next_attempt["kind"] == "backoff" and status.next_attempt["attempt"] == 1
    assert "goal.retry_scheduled" in rig.event_types()


def test_the_backoff_is_1_5_15_30_60_then_60_and_the_eighth_failure_in_a_row_stops_with_a_notice(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    waits = []
    for _ in range(7):
        assert rig.end_turn("failed", code="PROVIDER_STREAM_FAILED") == "retry_scheduled"
        waits.append(int(rig.due_in().total_seconds() // 60))
    assert waits == [1, 5, 15, 30, 60, 60, 60]
    assert rig.end_turn("failed", code="PROVIDER_STREAM_FAILED") == "retry_exhausted"
    run = rig.run()
    assert (run.state, run.stop_reason) == ("interrupted", "retry_exhausted")
    assert rig.controller.status(CONV).resumable is True
    assert "notification.pushed" in rig.event_types()


def test_a_finished_turn_resets_the_count_of_failures(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    for _ in range(3):
        rig.end_turn("failed", code="PROVIDER_STREAM_FAILED")
    assert rig.end_turn() == "continued"
    rig.end_turn("failed", code="PROVIDER_STREAM_FAILED")
    assert rig.due_in() == timedelta(minutes=1)  # the next failure starts the schedule again
    assert rig.controller.status(CONV).next_attempt["attempt"] == 1


def test_the_same_failed_turn_delivered_twice_schedules_once(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    turn = {"turn_id": "t1", "conversation_id": CONV, "user_id": USER, "error_code": "PROVIDER_STREAM_FAILED"}
    rig.controller.after_turn(turn, "failed")
    rig.controller.after_turn(turn, "failed")
    assert len(rig.steps("retomada_agendada")) == 1


def test_a_usage_limit_waits_for_the_reset_the_error_names_and_never_gives_up(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    reset = (rig.clock + timedelta(hours=3)).isoformat()
    assert rig.end_turn("failed", code="PROVIDER_RATE_LIMITED", message=f"Usage limit reached, resets at {reset}") == "quota_wait"
    assert timedelta(hours=3) < rig.due_in() < timedelta(hours=3, minutes=2)
    assert rig.run().state == "running" and rig.controller.status(CONV).next_attempt["kind"] == "quota"
    for _ in range(20):  # no attempt ceiling for limits
        assert rig.end_turn("failed", code="QUOTA_EXCEEDED") == "quota_wait"
    assert rig.run().state == "running"
    assert rig.event_types().count("notification.pushed") == 1  # told once, not on every wait


def test_a_usage_limit_without_a_reset_uses_the_quota_module_and_then_30_minutes(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    rig.quota_reset = rig.clock + timedelta(hours=2)
    rig.end_turn("failed", code="QUOTA_EXCEEDED")
    assert timedelta(hours=2) < rig.due_in() < timedelta(hours=2, minutes=2)
    rig.quota_reset = None
    rig.end_turn("failed", code="QUOTA_EXCEEDED")
    assert rig.due_in() == timedelta(minutes=30)


@pytest.mark.parametrize("code", ["PROVIDER_AUTHENTICATION_FAILED", "MODEL_NOT_FOUND", "owner_inactive"])
def test_an_unrecoverable_error_stops_the_goal_with_a_notice(engine, code: str) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    assert rig.end_turn("failed", code=code) == "unrecoverable"
    run = rig.run()
    assert (run.state, run.stop_reason) == ("interrupted", "unrecoverable") and rig.controller.status(CONV).resumable is True
    assert "notification.pushed" in rig.event_types()


def test_a_failed_continuation_send_is_retried_like_any_transient_failure(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    rig.controller.deps.send = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db locked"))
    assert rig.end_turn() == "send_failed"
    assert rig.run().state == "running" and rig.steps("retomada_agendada")[-1].output["error_code"] == "send_failed"


# --------------------------------------------------------------------------- the person and the questions
@pytest.mark.parametrize(("state", "reason"), [("cancelled", "turn_cancelled"), ("waiting_user", "waiting_user"), ("reconciliation_required", "reconciliation")])
def test_a_turn_the_person_stopped_or_a_question_parks_the_goal(engine, state: str, reason: str) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    assert rig.end_turn(state) == "parked"
    run = rig.run()
    assert (run.state, run.stop_reason) == ("interrupted", reason) and len(rig.chat.sent) == 1
    assert rig.events[-1][1] == "goal.finished" and rig.events[-1][2]["state"] == "interrupted"


def test_the_tool_round_ceiling_is_not_a_question_and_the_goal_carries_on(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    assert rig.end_turn("waiting_user", code="SAFETY_TOOL_ROUNDS") == "continued"
    assert rig.run().state == "running" and len(rig.chat.sent) == 2


# ----------------------------------------------------------------------------- resume, clear, ignore
def test_resume_brings_a_parked_goal_back_and_sends_the_next_message(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    run_id = rig.start().run_id
    rig.end_turn("cancelled")
    status = rig.controller.resume(user_id=USER, conversation_id=CONV)
    assert (status.state, status.stop_reason) == ("running", None)
    key, message, _ = rig.chat.sent[1]
    assert key == f"goal:{run_id}:r1" and "The person resumed this goal" in message and is_goal_continuation(message)
    assert rig.end_turn() == "continued"


def test_resume_with_a_live_turn_only_reopens_the_goal(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    rig.end_turn("cancelled")
    rig.evidence.live = True
    rig.controller.resume(user_id=USER, conversation_id=CONV)
    assert len(rig.chat.sent) == 1 and rig.run().state == "running"


def test_resume_refuses_what_cannot_be_resumed(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    with pytest.raises(GoalError) as none:
        rig.controller.resume(user_id=USER, conversation_id=CONV)
    assert (none.value.code, none.value.status) == ("GOAL_NOT_FOUND", 404)
    rig.start()
    with pytest.raises(GoalError) as active:
        rig.controller.resume(user_id=USER, conversation_id=CONV)
    assert active.value.code == "GOAL_ACTIVE"
    rig.controller.clear(CONV)
    with pytest.raises(GoalError) as cleared:
        rig.controller.resume(user_id=USER, conversation_id=CONV)
    assert cleared.value.code == "GOAL_NOT_RESUMABLE"


def test_clear_cancels_the_goal_and_a_later_turn_end_does_nothing(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    status = rig.controller.clear(CONV)
    assert (status.state, status.stop_reason) == ("cancelled", "cleared")
    assert rig.end_turn() == "no_goal" and rig.controller.clear(CONV) is None


def test_starting_a_goal_replaces_a_parked_one(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    first = rig.start().run_id
    rig.end_turn("cancelled")
    second = rig.start(objective="new one").run_id
    assert rig.runs.get_run(first).state == "cancelled" and rig.runs.get_run(second).state == "running"


def test_a_conversation_without_a_goal_and_the_turns_orin_runs_by_itself_are_ignored(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    assert rig.end_turn() == "no_goal" and rig.chat.sent == []
    rig.start()
    for kind in ("compact", "shell", "pipeline"):
        assert rig.end_turn(kind=kind) == "ignored" and rig.end_turn("failed", kind=kind) == "ignored"
    assert rig.run().state == "running"


def test_a_goal_of_another_user_is_invisible(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start()
    assert rig.controller.status(CONV, "someone-else") is None and rig.controller.clear(CONV, "someone-else") is None


def test_status_reports_the_window_the_last_update_and_the_pending_retry(engine) -> None:  # noqa: ANN001
    rig = Rig(engine)
    rig.start(max_tokens=10_000)
    rig.end_turn(tokens=900)
    data = rig.controller.status(CONV).to_dict()
    assert data["state"] == "running" and data["objective"] == "create x.txt with hello"
    assert (data["turns"], data["max_tokens"], data["used_tokens"], data["remaining_tokens"]) == (1, 10_000, 900, 9_100)
    assert data["last_update"] is None and data["next_attempt"] is None and data["resumable"] is False
    assert "max_turns" not in data and "evaluator_model" not in data and "last_evaluation" not in data


# ------------------------------------------------------------------------ no model entry point
def test_no_tool_can_start_or_touch_a_goal() -> None:
    """P4: a goal exists only because the person typed ``/goal``. The only goal tools read it and close it."""
    from agentos.agentic.tools.registry import default_registry

    goal_tools = {spec.key: spec for spec in default_registry().specs() if "goal" in " ".join(spec.names()).lower()}
    assert set(goal_tools) == {"get_goal", "update_goal"}
    assert goal_tools["update_goal"].input_model.model_json_schema()["properties"]["status"]["enum"] == ["complete", "blocked"]


# ------------------------------------------------------------- through the real store and the worker
def _real_world():  # noqa: ANN202
    from sqlalchemy import create_engine

    from agentos.conversations.chat import PostgresChatStore
    from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore

    eng = create_engine("sqlite://", future=True)
    metadata.create_all(eng)
    store = PostgresChatStore(eng, activity_store=PostgresAgenticActivityStore(eng, cursor_secret="test-secret"))
    first = store.create(user_id=USER, message="oi", provider="anthropic", model_id="claude-sonnet-5-5", idempotency_key="k0")
    return eng, store, first


def _worker(store, result_state: str = "completed", error_code: str | None = None):  # noqa: ANN001, ANN202
    from agentos.agentic.runtime import AgenticRunResult
    from agentos.workers.chat import ChatWorker

    class Runtime:
        def run(self, turn_id):  # noqa: ANN001, ANN201
            return AgenticRunResult(result_state, error_code=error_code)

        def close(self):  # noqa: ANN201
            return None

    worker = ChatWorker(store)
    worker._runtime_for = lambda turn: Runtime()  # type: ignore[method-assign]
    return worker


def _turns(eng):  # noqa: ANN001, ANN202
    from agentos.persistence.postgres.schema import conversation_turns

    with eng.connect() as connection:
        return connection.execute(conversation_turns.select().order_by(conversation_turns.c.id)).mappings().all()


def _first_message(eng, message_id: str) -> str:  # noqa: ANN001
    from agentos.persistence.postgres.schema import conversation_messages

    with eng.connect() as connection:
        return str(connection.execute(conversation_messages.select().where(conversation_messages.c.message_id == message_id)).mappings().first()["content"])


def test_the_real_worker_continues_a_goal_until_the_agent_closes_it_with_evidence() -> None:
    from agentos.pipelines import after_turn

    after_turn.clear_handlers()
    after_turn.install_default_handlers()
    eng, store, first = _real_world()
    try:
        worker = _worker(store)
        worker.run(first.turn_id)
        controller = GoalController.from_store(store)
        run_id = controller.start(user_id=USER, conversation_id=first.conversation_id, objective="make the file").run_id
        rows = _turns(eng)
        assert [row["idempotency_key"] for row in rows] == ["k0", f"goal:{run_id}:0"]
        for expected in (1, 2):  # three turns of the goal, no message of the person in between
            worker.run(_turns(eng)[-1]["turn_id"])
            rows = _turns(eng)
            assert rows[-1]["idempotency_key"].startswith(f"goal:{run_id}:{expected}")
            assert rows[-1]["initiator_kind"] == "person"  # the autonomy of the conversation applies to the goal's turns
            assert is_goal_continuation(_first_message(eng, rows[-1]["user_message_id"]))
        decision = controller.declare_complete(
            user_id=USER, conversation_id=first.conversation_id, turn_id=rows[-1]["turn_id"],
            checklist=[{"requirement": "file exists", "evidence": "read_file returned hello"}], summary="done",
        )
        assert decision.accepted
        worker.run(rows[-1]["turn_id"])
        status = GoalController.from_store(store).status(first.conversation_id)
        assert (status.state, status.stop_reason) == ("succeeded", "done")
        assert len(_turns(eng)) == len(rows)  # no turn after the goal closed
    finally:
        after_turn.clear_handlers()


def test_a_failed_turn_schedules_a_retry_through_the_real_worker() -> None:
    from agentos.pipelines import after_turn

    after_turn.clear_handlers()
    after_turn.install_default_handlers()
    eng, store, first = _real_world()
    try:
        _worker(store).run(first.turn_id)
        GoalController.from_store(store).start(user_id=USER, conversation_id=first.conversation_id, objective="make the file")
        _worker(store, "failed", "PROVIDER_RETRY_EXHAUSTED").run(_turns(eng)[-1]["turn_id"])
        status = GoalController.from_store(store).status(first.conversation_id)
        assert status.state == "running" and status.next_attempt["error_code"] == "PROVIDER_RETRY_EXHAUSTED"
    finally:
        after_turn.clear_handlers()


def test_the_store_evidence_counts_tools_and_files_and_reads_usage_and_pending_work() -> None:
    from sqlalchemy import insert

    from agentos.persistence.postgres.schema import conversation_activity_events, conversation_agent_usage, conversation_turns
    from agentos.pipelines.goal import StoreGoalEvidence

    eng, store, first = _real_world()
    now = datetime.now(UTC)
    with eng.begin() as connection:
        row = connection.execute(conversation_turns.select().where(conversation_turns.c.turn_id == first.turn_id)).mappings().one()
        for sequence, event_type in enumerate(["tool.finished", "filesystem.write", "tool.finished", "tool.requested"], start=100):
            connection.execute(insert(conversation_activity_events).values(
                event_id=f"e{sequence}", conversation_id=first.conversation_id, user_id=USER, turn_id=first.turn_id,
                execution_id=row["execution_id"], agent_id="main", event_type=event_type, sequence=sequence,
                summary=event_type, payload={"tool_name": "Bash"}, visibility="user", created_at=now,
            ))
        for agent, tokens in (("main", (100, 40)), ("child", (10, 5))):
            connection.execute(insert(conversation_agent_usage).values(
                conversation_id=first.conversation_id, agent_id=agent, user_id=USER, provider="anthropic", model_id="m",
                input_tokens=tokens[0], output_tokens=tokens[1], total_tokens=sum(tokens), usage_reported=True, updated_at=now,
            ))
    evidence = StoreGoalEvidence(store)
    turn = dict(row)
    seen = evidence.turn_evidence(turn)
    assert (seen.tool_calls, seen.files_changed, seen.made_progress) == (2, 1, True)
    assert evidence.usage_total(first.conversation_id) == (110, 45)
    assert evidence.has_pending_work(turn) is False
    store.create(user_id=USER, message="more", provider="", model_id="", idempotency_key="k1", conversation_id=first.conversation_id)
    assert evidence.has_pending_work(turn) is True  # another turn of the conversation is live
    assert evidence.live_turn(first.conversation_id) is True


def test_the_turn_context_carries_the_directive_for_the_first_turn_and_the_persons_turns_only() -> None:
    from agentos.pipelines.goal import goal_turn_context

    _, store, first = _real_world()
    turn = {"turn_id": "t", "conversation_id": first.conversation_id, "user_id": USER, "idempotency_key": "client-key-1"}
    assert goal_turn_context(store, turn) is None  # no goal yet
    run_id = GoalController.from_store(store).start(user_id=USER, conversation_id=first.conversation_id, objective="ship it").run_id
    text = goal_turn_context(store, {**turn, "idempotency_key": f"goal:{run_id}:0"})
    assert text is not None and "ship it" in text and "UpdateGoal" in text
    assert "ship it" in (goal_turn_context(store, turn) or "")  # a message the person writes while the goal runs
    assert goal_turn_context(store, {**turn, "idempotency_key": f"goal:{run_id}:1:0"}) is None  # the continuation carries its own
    assert goal_turn_context(store, {**turn, "turn_kind": "compact"}) is None
    assert goal_turn_context(store, {**turn, "user_id": "someone-else"}) is None


# ------------------------------------------------------------------------------------------ long objective
def test_a_long_objective_is_accepted_and_kept_whole_while_every_message_fits_in_one_message(engine) -> None:  # noqa: ANN001
    """A detailed brief (well over the old 4,000 limit, even over one message) is a normal /goal."""
    objective = "Implemente a entrega 0b do plano. " + "Requisito detalhado com contexto. " * 1_400  # ~49k chars
    rig = Rig(engine)
    rig.start(objective=objective)
    run = rig.run()
    assert run.inputs["objetivo"] == objective.strip()  # stored whole: GetGoal returns it
    first = rig.chat.sent[0][1]
    assert len(first) <= 16_000 and first.startswith("Implemente a entrega 0b") and "GetGoal" in first
    assert rig.end_turn() == "continued"
    continuation = rig.chat.sent[-1][1]
    assert is_goal_continuation(continuation) and len(continuation) <= 16_000
    assert "Implemente a entrega 0b" in continuation and str(len(objective.strip())) in continuation
    assert rig.controller.status(CONV).objective == objective.strip()


def test_an_objective_that_fits_in_one_message_is_sent_and_quoted_whole(engine) -> None:  # noqa: ANN001
    objective = "Faça a v0.2.17. " + "Detalhe. " * 900  # ~8k chars: over the old limit, under one message
    rig = Rig(engine)
    rig.start(objective=objective)
    assert rig.chat.sent[0][1] == objective.strip()
    assert rig.end_turn() == "continued"
    assert len(rig.chat.sent[-1][1]) <= 16_000
