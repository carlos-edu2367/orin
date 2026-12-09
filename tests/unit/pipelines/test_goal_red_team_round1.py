"""Red team of Fase 1, round 1: the blocking findings, reproduced against the real chat store and fixed.

1. a nudge left in the queue froze the goal; 2. the Stop button did not stop it (and the tick brought it back);
3. a replayed create request and a deleted conversation left ghost goals retrying for hours; 4. ``blocked`` was never
accepted outside the Latin alphabet. Plus the cheap non-blocking ones: weak evidence, the quota reset, the error
classification, a skipped turn during the goal and the idle watch after the third nudge.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update

from agentos.conversations.chat import ChatApplication, PostgresChatStore
from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
from agentos.persistence.postgres.schema import (
    conversation_input_queue,
    conversation_turns,
    conversations,
    metadata,
    pipeline_runs,
    pipeline_step_runs,
)
from agentos.persistence.sqlite import create_local_engine, sqlite_url
from agentos.pipelines.goal import GoalController, Idleness, _normalize_blocker
from agentos.pipelines.goal_errors import classify

USER = "user-1"


@pytest.fixture()
def world(tmp_path: Path):  # noqa: ANN201
    engine = create_local_engine(sqlite_url(tmp_path / "orin.db"))
    metadata.create_all(engine)
    store = PostgresChatStore(engine, activity_store=PostgresAgenticActivityStore(engine, cursor_secret="test-secret"))
    receipt = ChatApplication(store).create(
        user_id=USER, message="oi", provider="anthropic", model_id="claude-sonnet-5-5", idempotency_key="k-first"
    )
    controller = GoalController.from_store(store)
    discord: list[str] = []
    controller.deps.discord = lambda uid, text: discord.append(text)
    w = SimpleNamespace(engine=engine, store=store, app=ChatApplication(store), conversation_id=receipt.conversation_id,
                        controller=controller, discord=discord)
    yield w
    engine.dispose()


def _turn(w, key: str) -> dict:  # noqa: ANN001
    with w.engine.connect() as c:
        return dict(c.execute(select(conversation_turns).where(conversation_turns.c.idempotency_key == key)).mappings().one())


def _turns(w) -> list[tuple[str, str]]:  # noqa: ANN001
    with w.engine.connect() as c:
        rows = c.execute(select(conversation_turns).order_by(conversation_turns.c.id)).mappings().all()
    return [(str(r["state"]), str(r["idempotency_key"])) for r in rows]


def _queue(w) -> list[tuple[str, str]]:  # noqa: ANN001
    with w.engine.connect() as c:
        return [(str(r["origin"]), str(r["state"])) for r in c.execute(select(conversation_input_queue)).mappings()]


def _set_turn(w, key: str, **values) -> None:  # noqa: ANN001, ANN003
    with w.engine.begin() as c:
        c.execute(update(conversation_turns).where(conversation_turns.c.idempotency_key == key).values(**values))


def _age_everything(w, minutes: int = 5) -> None:  # noqa: ANN001
    old = datetime.now(UTC) - timedelta(minutes=minutes)
    with w.engine.begin() as c:
        c.execute(update(pipeline_runs).values(started_at=old - timedelta(minutes=5)))
        c.execute(update(conversation_turns).values(finished_at=old, updated_at=old))


def _make_retry_due(w) -> None:  # noqa: ANN001
    with w.engine.begin() as c:
        for row in c.execute(select(pipeline_step_runs).where(pipeline_step_runs.c.step_id == "retomada_agendada")).mappings().all():
            out = dict(row["output"])
            out["next_attempt_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
            c.execute(update(pipeline_step_runs).where(
                pipeline_step_runs.c.run_id == row["run_id"], pipeline_step_runs.c.step_id == row["step_id"],
                pipeline_step_runs.c.attempt == row["attempt"],
            ).values(output=out))


def _start(w):  # noqa: ANN001, ANN202
    started = w.controller.start(user_id=USER, conversation_id=w.conversation_id, objective="do a thing")
    _set_turn(w, "k-first", state="completed", finished_at=datetime.now(UTC))
    return started


def _state(w) -> tuple[str, str | None]:  # noqa: ANN001
    status = w.controller.status(w.conversation_id, USER)
    return status.state, status.stop_reason


# ------------------------------------------------------------------------------- 1. the nudge stuck in the queue
def test_a_nudge_left_in_the_queue_does_not_freeze_the_goal_after_the_turn_fails(world) -> None:  # noqa: ANN001
    started = _start(world)
    first = f"goal:{started.run_id}:0"
    old = datetime.now(UTC) - timedelta(minutes=40)
    _set_turn(world, first, state="running", started_at=old, updated_at=old)
    with world.engine.begin() as c:
        c.execute(update(pipeline_runs).values(started_at=old))
    assert world.controller.heal() == [f"{started.run_id}:nudged"]
    assert _queue(world) == [("goal", "pending")]

    _set_turn(world, first, state="failed", finished_at=datetime.now(UTC), updated_at=datetime.now(UTC))
    failed = {**_turn(world, first), "error_code": "PROVIDER_STREAM_FAILED"}
    assert world.controller.after_turn(failed, "failed") == "retry_scheduled"
    assert _queue(world) == [("goal", "cancelled")]  # the stale nudge is gone

    _make_retry_due(world)
    assert world.controller.heal() == [f"{started.run_id}:retry_sent"]
    assert _turns(world)[-1][0] == "queued"
    assert _state(world) == ("running", None)


def test_a_pending_nudge_does_not_count_as_the_persons_text(world) -> None:  # noqa: ANN001
    _start(world)
    world.store.enqueue_input(user_id=USER, conversation_id=world.conversation_id, content="nudge", idempotency_key="n-1", origin="goal")
    from agentos.pipelines.goal import StoreGoalEvidence

    assert StoreGoalEvidence(world.store).queued_input(world.conversation_id, USER) is False
    world.store.enqueue_input(user_id=USER, conversation_id=world.conversation_id, content="my text", idempotency_key="u-1")
    assert StoreGoalEvidence(world.store).queued_input(world.conversation_id, USER) is True


def test_the_persons_text_left_after_a_failed_turn_is_promoted_by_the_tick(world) -> None:  # noqa: ANN001
    started = _start(world)
    first = f"goal:{started.run_id}:0"
    _set_turn(world, first, state="failed", finished_at=datetime.now(UTC))
    world.controller.after_turn({**_turn(world, first), "error_code": "PROVIDER_STREAM_FAILED"}, "failed")
    world.store.enqueue_input(user_id=USER, conversation_id=world.conversation_id, content="also check the docs", idempotency_key="u-1")
    _age_everything(world)
    _make_retry_due(world)

    assert world.controller.heal() == [f"{started.run_id}:queue_promoted"]
    assert _queue(world) == [("user", "promoted")]
    assert _turns(world)[-1] == ("queued", f"queue:{_queue_id(world)}")
    assert _state(world) == ("running", None)  # the goal continues when the person's turn ends


def _queue_id(w) -> str:  # noqa: ANN001
    with w.engine.connect() as c:
        return str(c.execute(select(conversation_input_queue.c.queue_id)).scalar_one())


def test_the_worker_drops_a_nudge_the_ended_turn_never_read(world) -> None:  # noqa: ANN001
    from agentos.workers.chat import ChatWorker

    _start(world)
    world.store.enqueue_input(user_id=USER, conversation_id=world.conversation_id, content="nudge", idempotency_key="n-1", origin="goal")
    worker = ChatWorker.__new__(ChatWorker)
    worker.store = world.store
    worker._promote_queued_inputs({"conversation_id": world.conversation_id, "user_id": USER, "turn_id": "t"}, "completed")
    assert _queue(world) == [("goal", "cancelled")]  # never promoted as a turn of its own


# ------------------------------------------------------------------------------------- 2. the Stop button
def test_stop_with_the_continuation_queued_stops_the_goal_and_the_tick_leaves_it(world) -> None:  # noqa: ANN001
    started = _start(world)
    first = f"goal:{started.run_id}:0"
    _set_turn(world, first, state="completed", finished_at=datetime.now(UTC))
    assert world.controller.after_turn(_turn(world, first), "completed") == "continued"

    world.app.cancel(world.conversation_id, USER)
    assert _state(world) == ("interrupted", "turn_cancelled")
    _age_everything(world)
    assert world.controller.heal() == []
    assert [state for state, _ in _turns(world)] == ["completed", "completed", "cancelled"]


def test_stop_while_the_worker_is_still_blocked_stops_the_goal_at_once(world) -> None:  # noqa: ANN001
    started = _start(world)
    first = f"goal:{started.run_id}:0"
    old = datetime.now(UTC) - timedelta(minutes=3)
    _set_turn(world, first, state="running", started_at=old, updated_at=old)

    world.app.cancel(world.conversation_id, USER)  # the provider call has not returned: no hook ran
    assert _state(world) == ("interrupted", "turn_cancelled")
    _age_everything(world, minutes=2)
    assert world.controller.heal() == []
    assert len(_turns(world)) == 2
    # When the worker finally returns, the hook finds no running goal.
    assert world.controller.after_turn(_turn(world, first), "cancelled") == "no_goal"


@pytest.mark.parametrize("state", ["cancelled", "waiting_user"])
def test_the_tick_takes_a_cancelled_or_waiting_turn_for_a_stop_not_a_lost_turn(world, state: str) -> None:  # noqa: ANN001
    started = _start(world)
    _set_turn(world, f"goal:{started.run_id}:0", state=state, finished_at=datetime.now(UTC))  # the hook never ran
    _age_everything(world)
    assert world.controller.heal() == [f"{started.run_id}:parked"]
    assert _state(world) == ("interrupted", "turn_cancelled" if state == "cancelled" else "waiting_user")
    assert len(_turns(world)) == 2
    assert world.discord == []  # no "Orin restarted" notice


# ------------------------------------------------------------------- 3. a ghost goal on a missing conversation
def test_a_continuation_to_a_missing_conversation_ends_the_goal(world) -> None:  # noqa: ANN001
    run_id, _ = world.controller.open_run(user_id=USER, conversation_id="chat_never_created", objective="ghost")
    with world.engine.begin() as c:
        c.execute(update(pipeline_runs).where(pipeline_runs.c.run_id == run_id).values(started_at=datetime.now(UTC) - timedelta(minutes=10)))
    assert world.controller.heal() == [f"{run_id}:conversation_missing"]
    with world.engine.connect() as c:
        row = c.execute(select(pipeline_runs.c.state, pipeline_runs.c.stop_reason).where(pipeline_runs.c.run_id == run_id)).one()
    assert tuple(row) == ("cancelled", "conversation_deleted")
    assert world.discord == []


def test_deleting_the_conversation_ends_its_goal(world) -> None:  # noqa: ANN001
    _start(world)
    with world.engine.begin() as c:
        c.execute(update(conversation_turns).values(state="completed", finished_at=datetime.now(UTC)))
        c.execute(update(conversations).values(state="completed"))
    world.app.delete(world.conversation_id, USER)
    with world.engine.connect() as c:
        rows = c.execute(select(pipeline_runs.c.state, pipeline_runs.c.stop_reason)).all()
    assert [tuple(r) for r in rows] == [("cancelled", "conversation_deleted")]
    assert world.controller.heal() == []


# ----------------------------------------------------------------------- 4. blockers in any script
@pytest.mark.parametrize("text", [
    "Нужен пароль от сервера", "需要服务器密码", "パスワードが必要です", "كلمة المرور مطلوبة", "Preciso da senha do servidor",
])
def test_the_same_blocker_in_any_script_is_accepted_on_the_third_turn(world, text: str) -> None:  # noqa: ANN001
    assert _normalize_blocker(text)
    started = _start(world)
    turns = [f"goal:{started.run_id}:0"]
    codes = []
    for index in range(3):
        turn_id = _turn(world, turns[-1])["turn_id"]
        codes.append(world.controller.declare_blocked(
            user_id=USER, conversation_id=world.conversation_id, turn_id=turn_id, blocker=text,
        ).code)
        if index < 2:
            _set_turn(world, turns[-1], state="completed", finished_at=datetime.now(UTC))
            world.controller.after_turn(_turn(world, turns[-1]), "completed")
            turns.append(_turns(world)[-1][1])
    assert codes == ["recorded", "recorded", "accepted"]
    assert _state(world) == ("failed", "blocked")


def test_blocker_normalization_keeps_letters_and_drops_accents_and_punctuation() -> None:
    assert _normalize_blocker("Não  há SENHA!!") == "nao ha senha"
    assert _normalize_blocker("Ёлка, ёлка") == "елка елка"
    assert _normalize_blocker("​*** ---") == ""


def test_the_recorded_message_asks_for_the_same_blocker_text(world) -> None:  # noqa: ANN001
    started = _start(world)
    turn_id = _turn(world, f"goal:{started.run_id}:0")["turn_id"]
    answer = world.controller.declare_blocked(user_id=USER, conversation_id=world.conversation_id, turn_id=turn_id, blocker="need the key")
    assert answer.code == "recorded"
    assert "exactly the same `blocker` text" in answer.message


# ------------------------------------------------------------------------------------- weak evidence
def _complete(world, checklist):  # noqa: ANN001, ANN202
    started = _start(world)
    turn_id = _turn(world, f"goal:{started.run_id}:0")["turn_id"]
    return world.controller.declare_complete(
        user_id=USER, conversation_id=world.conversation_id, turn_id=turn_id, checklist=checklist, summary="done"
    )


@pytest.mark.parametrize("evidence", ["x", ".", "n/a", "TODO", "-", "​", "﻿", "​​ ok", "none", "tbd"])
def test_evidence_that_proves_nothing_is_refused(world, evidence: str) -> None:  # noqa: ANN001
    answer = _complete(world, [{"requirement": "tests pass", "evidence": evidence}])
    assert (answer.accepted, answer.code) == (False, "evidence_required")
    assert _state(world) == ("running", None)


def test_evidence_equal_to_the_requirement_is_refused(world) -> None:  # noqa: ANN001
    answer = _complete(world, [{"requirement": "All tests pass", "evidence": "all tests pass."}])
    assert answer.code == "evidence_required"


def test_an_item_without_a_requirement_is_refused(world) -> None:  # noqa: ANN001
    answer = _complete(world, [{"requirement": " ​ ", "evidence": "pytest: 12 passed"}])
    assert answer.code == "requirement_required"


def test_a_checklist_above_the_limit_is_refused_not_truncated(world) -> None:  # noqa: ANN001
    items = [{"requirement": f"req {i}", "evidence": f"file src/m{i}.py read back"} for i in range(60)]
    items.append({"requirement": "req 61", "evidence": ""})
    answer = _complete(world, items)
    assert answer.code == "checklist_too_long"
    assert _state(world) == ("running", None)


def test_real_evidence_in_any_script_is_accepted(world) -> None:  # noqa: ANN001
    answer = _complete(world, [{"requirement": "测试通过", "evidence": "pytest 运行结果 12 通过"}])
    assert (answer.accepted, answer.code) == (True, "accepted")


# ------------------------------------------------------------------------------------- the quota reset
def test_the_quota_reset_is_read_from_the_quota_module(world) -> None:  # noqa: ANN001
    from agentos.persistence.postgres.quota import QuotaSnapshotStore
    from agentos.quota.models import QuotaSnapshot
    from agentos.quota.normalize import normalize_provider_name

    turn = _turn(world, "k-first")
    assert world.controller.deps.quota_reset(turn) is None  # no snapshot: no reset, and no ImportError swallowed
    reset = (datetime.now(UTC) + timedelta(hours=2)).replace(microsecond=0)
    QuotaSnapshotStore(world.engine).add(USER, QuotaSnapshot(
        provider=normalize_provider_name(str(turn["provider"])), window_kind="five_hour", used_percent=100.0,
        status="rejected", resets_at=reset, source="test", observed_at=datetime.now(UTC),
    ))
    assert world.controller.deps.quota_reset(turn) == reset


def test_the_publisher_quota_policy_builds_with_the_real_store() -> None:
    from agentos.persistence.postgres.quota import QuotaSnapshotStore  # the name publisher.py imports
    from agentos.workers import publisher

    source = Path(publisher.__file__).read_text(encoding="utf-8")
    assert "import QuotaStore\n" not in source.replace("\r\n", "\n")
    assert QuotaSnapshotStore.__name__ in source


# --------------------------------------------------------------------------------- error classification
@pytest.mark.parametrize(("code", "message"), [
    ("PROVIDER_FAILED", "401 Unauthorized invalid x-api-key"),
    ("PROVIDER_FAILED", "authentication_error: OAuth token has expired"),
    ("PROVIDER_FAILED", "Please run /login"),
    ("PROVIDER_STREAM_FAILED", "Your credit balance is too low to access the Anthropic API"),
    ("", "insufficient_quota: You exceeded your current quota"),
    ("PROVIDER_FAILED", "model not found: gpt-9"),
    ("provider_unavailable", "The model `x` does not exist"),
])
def test_auth_credit_and_unknown_model_are_unrecoverable_even_with_a_generic_code(code: str, message: str) -> None:
    assert classify(code, message).kind == "fatal"


def test_quota_needs_the_whole_word() -> None:
    assert classify("provider_unavailable", "unexpected quotation mark").kind == "transient"
    assert classify("PROVIDER_FAILED", "quota exceeded for this window").kind == "quota"


def test_an_auth_failure_stops_the_goal_with_an_immediate_notice(world) -> None:  # noqa: ANN001
    started = _start(world)
    first = f"goal:{started.run_id}:0"
    _set_turn(world, first, state="failed", finished_at=datetime.now(UTC))
    failed = {**_turn(world, first), "error_code": "PROVIDER_FAILED", "error_message": "Please run /login"}
    assert world.controller.after_turn(failed, "failed") == "unrecoverable"
    assert _state(world) == ("interrupted", "unrecoverable")
    assert len(world.discord) == 1


# ------------------------------------------------------------------------- a skipped turn during the goal
def test_a_compact_turn_during_the_goal_continues_it_without_a_false_notice(world) -> None:  # noqa: ANN001
    started = _start(world)
    first = f"goal:{started.run_id}:0"
    _set_turn(world, first, state="completed", finished_at=datetime.now(UTC))
    compact = world.app.request_compaction(USER, world.conversation_id, "", "cmp-1")
    assert world.controller.after_turn(_turn(world, first), "completed") == "deferred"

    _set_turn(world, "cmp-1", state="completed", finished_at=datetime.now(UTC))
    with world.engine.connect() as c:
        row = dict(c.execute(select(conversation_turns).where(conversation_turns.c.turn_id == compact.turn_id)).mappings().one())
    assert world.controller.after_turn(row, "completed") == "continued"
    _age_everything(world)
    assert world.controller.heal() == []
    assert world.discord == []


def test_the_tick_continues_a_deferred_goal_without_the_recovered_notice(world) -> None:  # noqa: ANN001
    started = _start(world)
    first = f"goal:{started.run_id}:0"
    _set_turn(world, first, state="completed", finished_at=datetime.now(UTC))
    world.app.request_compaction(USER, world.conversation_id, "", "cmp-1")
    assert world.controller.after_turn(_turn(world, first), "completed") == "deferred"
    _set_turn(world, "cmp-1", state="completed", finished_at=datetime.now(UTC))  # its hook was lost
    _age_everything(world)
    assert world.controller.heal() == [f"{started.run_id}:continued"]
    assert world.discord == []


# --------------------------------------------------------------------------- the idle watch, after the 3rd nudge
def test_after_the_third_nudge_the_watch_notifies_once_until_there_is_activity(world) -> None:  # noqa: ANN001
    started = _start(world)
    first = f"goal:{started.run_id}:0"
    base = datetime.now(UTC) - timedelta(hours=3)
    _set_turn(world, first, state="running", started_at=base, updated_at=base)
    clock = {"now": base + timedelta(minutes=11)}
    world.controller.deps.now = lambda: clock["now"]
    world.controller.deps.idleness = lambda turn: Idleness(base, False, False, False)
    actions = []
    for _ in range(7):
        actions.extend(action.split(":")[1] for action in world.controller.heal())
        clock["now"] += timedelta(minutes=11)
    assert actions == ["nudged", "nudged", "nudged", "idle_notified"]
    assert len(world.discord) == 4  # three nudges and one "still stuck" notice, then silence

    # The agent acted after the notice, then went quiet again for a whole window: the count starts over with a nudge.
    clock["now"] += timedelta(minutes=11)
    acted = clock["now"] - timedelta(minutes=12)
    world.controller.deps.idleness = lambda turn: Idleness(acted, False, False, False)
    assert [a.split(":")[1] for a in world.controller.heal()] == ["nudged"]
