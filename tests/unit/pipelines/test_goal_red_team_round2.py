"""Red team of Fase 1, round 2, reproduced against the real chat store and fixed.

Blocking: any cancel stopped the goal. Only ``/goal clear`` and the Stop button (a cancel without ``keep_subagents`` that
hits the goal's turn, or that found nothing alive) end it now; cancelling a ``/compact`` leaves it alone, and "send now"
(cancel with ``keep_subagents`` + send) makes the goal give way to the person and continue afterwards.
Plus the cheap ones: concurrent ticks, a lost hook after ``waiting_user`` with queued text, false fatal errors, near-miss
blockers, short but real evidence, and an agent stopping its own conversation through the projects tool.
"""

from __future__ import annotations

import threading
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
from agentos.pipelines.goal import GoalController, _claim_token, _normalize_blocker, _same_blocker, _visible, _weak_evidence
from agentos.pipelines.goal_errors import classify
from agentos.pipelines.store import PipelineStore

USER = "user-1"
_LIVE = {"queued", "starting", "running", "cancelling"}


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
                        controller=controller, discord=discord, tmp=tmp_path)
    yield w
    engine.dispose()


def _turn(w, key: str) -> dict:  # noqa: ANN001
    with w.engine.connect() as c:
        return dict(c.execute(select(conversation_turns).where(conversation_turns.c.idempotency_key == key)).mappings().one())


def _turns(w) -> list[tuple[str, str]]:  # noqa: ANN001
    with w.engine.connect() as c:
        rows = c.execute(select(conversation_turns).order_by(conversation_turns.c.id)).mappings().all()
    return [(str(r["state"]), str(r["idempotency_key"])) for r in rows]


def _live(w) -> list[tuple[str, str]]:  # noqa: ANN001
    return [row for row in _turns(w) if row[0] in _LIVE]


def _queue(w) -> list[tuple[str, str]]:  # noqa: ANN001
    with w.engine.connect() as c:
        return [(str(r["origin"]), str(r["state"])) for r in c.execute(select(conversation_input_queue)).mappings()]


def _set_turn(w, key: str, **values) -> None:  # noqa: ANN001, ANN003
    with w.engine.begin() as c:
        c.execute(update(conversation_turns).where(conversation_turns.c.idempotency_key == key).values(**values))


def _end(w, key: str, state: str = "completed") -> dict:  # noqa: ANN001
    now = datetime.now(UTC)
    _set_turn(w, key, state=state, finished_at=now, updated_at=now)
    return _turn(w, key)


def _age_everything(w, minutes: int = 5) -> None:  # noqa: ANN001
    old = datetime.now(UTC) - timedelta(minutes=minutes)
    with w.engine.begin() as c:
        c.execute(update(pipeline_runs).values(started_at=old - timedelta(minutes=5)))
        c.execute(update(conversation_turns).where(conversation_turns.c.finished_at.is_not(None)).values(finished_at=old, updated_at=old))


def _make_retry_due(w) -> None:  # noqa: ANN001
    with w.engine.begin() as c:
        for row in c.execute(select(pipeline_step_runs).where(pipeline_step_runs.c.step_id == "retomada_agendada")).mappings().all():
            out = dict(row["output"])
            out["next_attempt_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
            c.execute(update(pipeline_step_runs).where(
                pipeline_step_runs.c.run_id == row["run_id"], pipeline_step_runs.c.step_id == row["step_id"],
                pipeline_step_runs.c.attempt == row["attempt"],
            ).values(output=out))


def _start(w, *, running: bool = True):  # noqa: ANN001, ANN202
    started = w.controller.start(user_id=USER, conversation_id=w.conversation_id, objective="do a thing")
    _end(w, "k-first")
    if running:
        now = datetime.now(UTC)
        _set_turn(w, f"goal:{started.run_id}:0", state="running", started_at=now, updated_at=now)
    return started


def _state(w) -> tuple[str, str | None]:  # noqa: ANN001
    status = w.controller.status(w.conversation_id, USER)
    return status.state, status.stop_reason


# ----------------------------------------------------------------------------- blocking: which cancel stops the goal
def test_stopping_a_compact_turn_does_not_stop_the_goal(world) -> None:  # noqa: ANN001
    started = _start(world)
    first = f"goal:{started.run_id}:0"
    _end(world, first)
    world.app.request_compaction(USER, world.conversation_id, "", "cmp-1")
    assert world.controller.after_turn(_turn(world, first), "completed") == "deferred"  # gives way to the /compact

    world.app.cancel(world.conversation_id, USER)  # Stop on the /compact
    assert _state(world) == ("running", None)
    assert world.controller.after_turn(_turn(world, "cmp-1"), "cancelled") == "continued"
    assert len(_live(world)) == 1 and _live(world)[0][1].startswith(f"goal:{started.run_id}:")


def test_send_now_makes_the_goal_give_way_and_continue_after_the_persons_turn(world) -> None:  # noqa: ANN001
    started = _start(world)
    first = f"goal:{started.run_id}:0"
    world.app.cancel(world.conversation_id, USER, keep_subagents=True)  # what ChatPage.sendNow does first
    assert _state(world) == ("running", None)
    world.app.send(USER, world.conversation_id, "PERSON: switch to approach B", "send-now-1")

    # The worker returns late from the cancelled goal turn: it gave way, nothing to do yet.
    assert world.controller.after_turn(_turn(world, first), "cancelled") == "deferred"
    assert _live(world) == [("queued", "send-now-1")]

    assert world.controller.after_turn(_end(world, "send-now-1"), "completed") == "continued"
    assert _state(world) == ("running", None)
    live = _live(world)
    assert len(live) == 1 and live[0][1].startswith(f"goal:{started.run_id}:")


def test_send_now_with_the_hook_arriving_after_the_persons_turn_started(world) -> None:  # noqa: ANN001
    """The worker is slow: the person's turn is already running when the cancelled goal turn's hook arrives."""
    started = _start(world)
    first = f"goal:{started.run_id}:0"
    world.app.cancel(world.conversation_id, USER, keep_subagents=True)
    world.app.send(USER, world.conversation_id, "PERSON: now", "send-now-1")
    _set_turn(world, "send-now-1", state="running", started_at=datetime.now(UTC))
    assert world.controller.after_turn(_turn(world, first), "cancelled") == "deferred"
    _age_everything(world)
    assert world.controller.heal() == []  # the person's turn is alive: no goal turn on top of it
    assert _live(world) == [("running", "send-now-1")]


def test_send_now_without_a_message_never_leaves_the_goal_stuck(world) -> None:  # noqa: ANN001
    started = _start(world)
    first = f"goal:{started.run_id}:0"
    world.app.cancel(world.conversation_id, USER, keep_subagents=True)
    assert world.controller.after_turn(_turn(world, first), "cancelled") == "deferred"
    assert world.controller.heal() == []  # inside the grace period: the person may still be typing
    _age_everything(world)
    assert world.controller.heal() == [f"{started.run_id}:continued"]  # not parked, not "Orin restarted"
    assert _state(world) == ("running", None)
    assert len(_live(world)) == 1
    assert world.discord == []


def test_the_stop_button_still_stops_the_goal_at_once(world) -> None:  # noqa: ANN001
    started = _start(world)
    world.app.cancel(world.conversation_id, USER)
    assert _state(world) == ("interrupted", "turn_cancelled")
    _age_everything(world)
    assert world.controller.heal() == []
    assert world.controller.after_turn(_turn(world, f"goal:{started.run_id}:0"), "cancelled") == "no_goal"


def test_stop_with_nothing_alive_stops_the_goal(world) -> None:  # noqa: ANN001
    started = _start(world)
    first = f"goal:{started.run_id}:0"
    failed = {**_end(world, first, "failed"), "error_code": "PROVIDER_STREAM_FAILED"}
    assert world.controller.after_turn(failed, "failed") == "retry_scheduled"
    world.app.cancel(world.conversation_id, USER)  # waiting for the retry, no turn alive
    assert _state(world) == ("interrupted", "turn_cancelled")
    _make_retry_due(world)
    _age_everything(world)
    assert world.controller.heal() == []


def test_stopping_the_persons_own_turn_while_the_goal_waits_for_it_stops_the_goal(world) -> None:  # noqa: ANN001
    """D4 (round 3): the Stop button ends the goal, also when it hits the person's turn the goal was waiting for."""
    started = _start(world)
    first = f"goal:{started.run_id}:0"
    world.store.enqueue_input(user_id=USER, conversation_id=world.conversation_id, content="PERSON text", idempotency_key="u-1")
    assert world.controller.after_turn(_end(world, first), "completed") == "deferred"
    assert world.controller.deps.promote_queue(world.conversation_id, USER)
    person = _live(world)[0][1]

    world.app.cancel(world.conversation_id, USER)
    assert _state(world) == ("interrupted", "turn_cancelled")
    assert world.controller.after_turn(_turn(world, person), "cancelled") == "no_goal"
    assert _live(world) == []


def test_a_send_now_that_does_not_hit_the_goals_turn_records_nothing(world) -> None:  # noqa: ANN001
    started = _start(world)
    _end(world, f"goal:{started.run_id}:0")
    assert world.controller.on_cancel(world.conversation_id, USER, ["other-turn"], keep_subagents=True) == "ignored"
    assert _state(world) == ("running", None)


# ------------------------------------------------------------------------------- 1. concurrent ticks
def test_concurrent_ticks_create_a_single_turn(world) -> None:  # noqa: ANN001
    started = _start(world)
    world.store.enqueue_input(user_id=USER, conversation_id=world.conversation_id, content="PERSON: use dev", idempotency_key="q1")
    failed = {**_end(world, f"goal:{started.run_id}:0", "failed"), "error_code": "PROVIDER_STREAM_FAILED"}
    world.controller.after_turn(failed, "failed")
    _age_everything(world, 2)
    _make_retry_due(world)
    results: list[list[str]] = []
    threads = [threading.Thread(target=lambda: results.append(GoalController.from_store(world.store).heal())) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(len(r) for r in results) == 1, results
    assert len(_live(world)) == 1


def test_the_claim_on_the_run_is_a_compare_and_set(world) -> None:  # noqa: ANN001
    started = _start(world)
    runs = PipelineStore(world.engine)
    bound = runs.get_run(started.run_id).turn_id
    token = _claim_token(bound, datetime.now(UTC))
    assert runs.claim_turn(started.run_id, "someone-else", token) is False
    assert runs.claim_turn(started.run_id, bound, token) is True
    assert runs.claim_turn(started.run_id, bound, "heal:y") is False  # another tick already holds it
    _end(world, f"goal:{started.run_id}:0", "failed")
    _age_everything(world)
    assert world.controller.heal() == []  # a fresh claim is left to its owner
    assert runs.claim_turn(started.run_id, token, bound) is True


# ------------------------------------------------------------------- 2. lost hook after waiting_user, text queued
def test_a_lost_hook_after_a_question_parks_before_promoting_the_queue(world) -> None:  # noqa: ANN001
    started = _start(world)
    world.store.enqueue_input(user_id=USER, conversation_id=world.conversation_id, content="written before", idempotency_key="q1")
    _end(world, f"goal:{started.run_id}:0", "waiting_user")
    _age_everything(world, 3)
    assert world.controller.heal() == [f"{started.run_id}:parked"]
    assert _state(world) == ("interrupted", "waiting_user")
    assert _queue(world) == [("user", "pending")]  # the text does not answer the question on its own


# ----------------------------------------------------------------------------- 3. false fatal errors
_NOW = datetime(2026, 12, 9, 12, tzinfo=UTC)


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("PROVIDER_STREAM_FAILED", "Connection reset while fetching https://api.github.com/repos/x/y/issues/401"),
        ("PROVIDER_FAILED", "Request to http://localhost:3000/login timed out after 30s"),
        ("PROVIDER_FAILED", "claude exited with code 1: stderr: GET /login 500 Internal Server Error"),
        ("PROVIDER_STREAM_INTERRUPTED", "stream closed after 401 events"),
        ("PROVIDER_FAILED", "process exited 1 after 401 seconds"),
        ("PROVIDER_FAILED", "Session token expired, refreshing"),
        ("PROVIDER_FAILED", "The model produced an invalid tool call: tool 'Foo' not found"),
        ("PROVIDER_FAILED", "Error: Bash tool: npm ERR! 404 Not Found - GET https://registry.npmjs.org/x - model not found in registry"),
        ("CLI_IDLE_TIMEOUT", "no output for 600s; last line: redirect to /login"),
        ("PROVIDER_FAILED", "overloaded_error: the model is overloaded, please retry"),
        ("PROVIDER_FAILED", "upstream error from /v1/models: model gateway timeout"),
        ("PROVIDER_FAILED", "socket hang up (request id req_401abc)"),
        ("PROVIDER_FAILED", "500 Internal Server Error: the model's response stream was cut"),
        ("provider_unavailable", "Antigravity: model 'gemini-4' is temporarily unavailable"),
    ],
)
def test_texts_that_only_look_fatal_stay_transient(code: str, message: str) -> None:
    assert classify(code, message, now=_NOW).kind == "transient"


@pytest.mark.parametrize(
    "message",
    [
        "HTTP 401: request failed", "status 401 from api.anthropic.com", "401 Unauthorized", "Error: 401 - unauthorized",
        "Invalid API key · Please run /login", "please /login again", "OAuth token has expired", "model 'claude-x' not found",
        "The model `gpt-9` does not exist", "Your credit balance is too low", "insufficient_quota",
    ],
)
def test_real_auth_credit_and_model_failures_stay_fatal(message: str) -> None:
    assert classify("PROVIDER_FAILED", message, now=_NOW).kind == "fatal"


def test_rate_limits_are_still_quota() -> None:
    assert classify("PROVIDER_FAILED", "rate limit exceeded for model claude; quota resets in 5m", now=_NOW).kind == "quota"
    assert classify("PROVIDER_FAILED", "429 Too Many Requests", now=_NOW).kind == "quota"


# ------------------------------------------------------------------------------ 4. near-miss blockers
@pytest.mark.parametrize(
    ("left", "right", "same"),
    [
        ("Preciso da senha do servidor A", "Preciso da senha do servidor B", False),
        ("Aguardando aprovação do PR #12", "Aguardando aprovação do PR #13", False),
        ("Need the v2 credentials", "Need the v3 credentials", False),
        ("preciso do token", "preciso do token!", True),
        ("Need password", "need PASSWORD.", True),
        ("Aguardando aprovação do PR #12", "aguardando aprovacao do PR 12", True),
        ("Не хватает пароля от сервера", "не хватает пароля от сервера.", True),
    ],
)
def test_blockers_that_name_different_things_are_different(left: str, right: str, same: bool) -> None:
    assert _same_blocker(_normalize_blocker(left), _normalize_blocker(right)) is same


def test_three_different_servers_never_add_up_to_an_accepted_blocker(world) -> None:  # noqa: ANN001
    started = _start(world, running=False)
    outcomes = []
    for index, server in enumerate("ABC"):
        turn_id = f"turn-blk-{index}"
        declared = world.controller.declare_blocked(
            conversation_id=world.conversation_id, user_id=USER, turn_id=turn_id,
            blocker=f"Preciso da senha do servidor {server} para continuar o deploy", summary="s",
        )
        outcomes.append((declared.code, declared.streak))
        world.controller._write_step(
            started.run_id, "turno", f"{started.run_id}:turn:{turn_id}", state="succeeded",
            output={"turn_id": turn_id, "turn_index": index + 1},
        )
    assert outcomes == [("recorded", 1)] * 3
    assert _state(world) == ("running", None)


# ----------------------------------------------------------------------------------- 5. short real evidence
@pytest.mark.parametrize("evidence", ["#42", "v2", "42", "/a.b", "完成", "見た", "OK: 12 passed", "a1b2c3d", "HTTP 200", "C:/x/y.ts"])
def test_short_but_specific_evidence_is_accepted(evidence: str) -> None:
    assert _weak_evidence(_visible(evidence), "Os testes passam") is False


@pytest.mark.parametrize("evidence", ["ok", "Ok.", "Done", "n/a", "-", "x", "1", "TODO", "none", "\u200b\u200b", "\ufeff", "ab"])
def test_evidence_that_says_nothing_is_still_refused(evidence: str) -> None:
    assert _weak_evidence(_visible(evidence), "Os testes passam") is True


# ------------------------------------------------------------------- 6. the agent stopping its own conversation
def test_the_projects_tool_refuses_to_stop_its_own_conversation(world) -> None:  # noqa: ANN001
    from agentos.agentic.agent_tools import AgentToolError, AgentToolset
    from agentos.agentic.workspace import ConversationWorkspace

    _start(world)
    with world.engine.begin() as c:
        c.execute(update(conversations).where(conversations.c.conversation_id == world.conversation_id).values(mode="code"))
    workspace = world.tmp / "ws"
    workspace.mkdir()
    toolset = AgentToolset(
        ConversationWorkspace(workspace, "chat_rt"), chat_store=world.store, project_user_id=USER, turn_id="t",
        conversation_id=world.conversation_id, initiator_kind="person",
    )
    with pytest.raises(AgentToolError, match="recursively"):
        toolset.control_code_session(action="stop", code_conversation_id=world.conversation_id)
    assert _state(world) == ("running", None)
