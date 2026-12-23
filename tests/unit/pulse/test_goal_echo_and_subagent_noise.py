"""Subagent failures stay out of Pulse alerts, and a goal is asked for once and confirmed by a typed "sim".

Reproduces 2026-12-22: "antigravity-3 falhou" reached the person; a typed "sim" left the goal ``suggested`` and the
prompt of a scheduled session was then mined as a second, reworded copy of the same goal.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import insert, select, update

from agentos.api.gateway import deliver_to_waiting_question
from agentos.conversations.chat import ChatApplication, PostgresChatStore
from agentos.persistence.postgres.schema import (
    agent_memories,
    conversation_activity_events,
    conversation_messages,
    conversation_turns,
    pulse_events,
)
from agentos.pulse.engine import PulseEngine, ReflectionOutput
from agentos.pulse.goal_confirmation import is_plain_confirmation
from agentos.pulse.goal_miner import ExtractedGoal, GoalMiner, find_restated_objective
from agentos.pulse.proactive_delivery import deliver_proactive_chat_message
from agentos.pulse.store import PulseStore
from agentos.pulse.task_events import TaskFinishedCollector, emit_pulse_task_finished
from test_scheduled_session_pulse_wakeup import _make_engine, _pulse_chat_messages, _seed_model

USER = "carlos"
MEMORY_FACT = (
    "Meta do Carlos: alugar um apartamento perto do Parque Flamboyant em Goiânia (GO), com 2 quartos ou mais e elevador."
)
MEMORY_GOAL = {
    "title": "Alugar apartamento perto do Parque Flamboyant em Goiânia (GO) com 2+ quartos e elevador",
    "target": "Apartamento perto do Parque Flamboyant em Goiânia (GO), 2+ quartos, com elevador",
    "evidence_quote": MEMORY_FACT,
}
SCHEDULE_PROMPT = (
    "Pesquisa diária de apartamentos para alugar em Goiânia-GO para o Carlos.\nObjetivo:\n"
    "1. Ler o perfil\n2. Buscar apartamentos perto do Parque Flamboyant"
)
SCHEDULE_GOAL = {
    "title": "Pesquisa diária de apartamentos para alugar perto do Parque Flamboyant (Goiânia-GO)",
    "target": "Apartamento 2+ quartos com elevador perto do Parque Flamboyant",
    "evidence_quote": "Pesquisa diária de apartamentos para alugar em Goiânia-GO para o Carlos",
}


def _setup(tmp_path):
    engine = _make_engine(tmp_path, "goal_echo.db")
    _seed_model(engine, USER)
    store = PulseStore(engine)
    pulse = store.ensure_primary(USER)
    store.update_pulse(USER, pulse.pulse_id, quiet_hours={"enabled": False}, response_language="pt-BR")
    return engine, store, pulse.pulse_id


def _add_goal_memory(engine) -> None:
    now = datetime.now(UTC)
    values = {
        "memory_id": "mem_goal", "user_id": USER, "fact": MEMORY_FACT, "kind": "fact", "tags": ["meta", "aluguel"],
        "source_kind": "agent", "trust": 1, "status": "active", "created_at": now, "updated_at": now,
    }
    with engine.begin() as conn:
        conn.execute(insert(agent_memories).values(**{k: v for k, v in values.items() if k in agent_memories.c}))


def _extractor(_pulse, *, origin, **_kwargs):
    return {"goals": [MEMORY_GOAL if origin == "memory" else SCHEDULE_GOAL]}


def _mine(engine, store, pulse_id):
    miner = GoalMiner(engine, store, extractor_runner=_extractor, include_global_files=False)
    return miner.mine_all(store.get_pulse(USER, pulse_id))


def _say(engine, store, pulse_id, text, key="msg-1"):
    pulse = store.get_pulse(USER, pulse_id)
    return PostgresChatStore(engine).create(
        user_id=USER, message=text, provider="openrouter", model_id="model-1",
        idempotency_key=key, conversation_id=pulse.primary_conversation_id,
    )


def _statuses(store, pulse_id):
    return [o.status for o in store.list_objectives(USER, pulse_id=pulse_id)]


def test_typed_yes_activates_the_goal_and_the_scheduled_prompt_does_not_ask_again(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    _add_goal_memory(engine)
    assert len(_mine(engine, store, pid).delivered_message_ids) == 1
    assert _statuses(store, pid) == ["suggested"]

    receipt = _say(engine, store, pid, "sim")
    assert _statuses(store, pid) == ["active"]
    conversation_id = store.get_pulse(USER, pid).primary_conversation_id
    with engine.connect() as conn:
        rows = conn.execute(
            select(conversation_messages)
            .where(conversation_messages.c.conversation_id == conversation_id)
            .order_by(conversation_messages.c.sequence)
        ).mappings().all()
    # The person's own message answers it: no extra bubbles next to the model's reply.
    assert [r["role"] for r in rows if r["content"]] == ["assistant", "user"]
    block = json.loads(rows[0]["metadata_json"])["proactive_actions"]
    assert block["resolved_option_id"] == "confirm_all"
    assert block["resolved_by_message_id"] == next(r["message_id"] for r in rows if r["turn_id"] == receipt.turn_id)

    PostgresChatStore(engine).create(
        user_id=USER, message=SCHEDULE_PROMPT, provider="openrouter", model_id="model-1",
        idempotency_key="schedule:s1", scheduled_by_schedule_id="s1",
    )
    again = _mine(engine, store, pid)
    assert again.delivered_message_ids == () and again.suggested_objectives == ()
    assert _statuses(store, pid) == ["active"]


def test_the_same_goal_in_other_words_from_the_person_is_not_suggested_twice(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    _add_goal_memory(engine)
    _mine(engine, store, pid)
    PostgresChatStore(engine).create(
        user_id=USER, message=SCHEDULE_PROMPT, provider="openrouter", model_id="model-1", idempotency_key="typed",
    )
    again = _mine(engine, store, pid)
    assert again.sources_changed == 1  # really mined, unlike an agent's prompt
    assert again.skipped_existing == 1 and again.delivered_message_ids == ()


@pytest.mark.parametrize(
    ("key", "extra", "text"),
    [
        ("schedule:x", {"scheduled_by_schedule_id": "x"}, SCHEDULE_PROMPT),
        ("pulse-run", {"initiator_kind": "pulse"}, SCHEDULE_PROMPT),
        ("sess_start_ab12", {}, SCHEDULE_PROMPT),
        ("friend:chat_1:turn_1:call", {}, SCHEDULE_PROMPT),
        ("queued", {}, "Mensagem enviada pelo Orin Friend em nome do usuário:\n" + SCHEDULE_PROMPT),
        ("wakeup", {}, "[SISTEMA · WAKEUP DE SESSÃO SUPERVISIONADA]\n" + SCHEDULE_PROMPT),
    ],
)
def test_prompts_not_written_by_the_person_are_never_mined(tmp_path, key, extra, text) -> None:
    engine, store, pid = _setup(tmp_path)
    PostgresChatStore(engine).create(
        user_id=USER, message=text, provider="openrouter", model_id="model-1", idempotency_key=key, **extra,
    )
    assert _mine(engine, store, pid).sources_scanned == 0


def test_yes_only_counts_right_after_the_question_and_only_from_the_person(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    _add_goal_memory(engine)
    _mine(engine, store, pid)
    # An agent cannot confirm a goal for the person.
    _say(engine, store, pid, "sim", key="friend:chat_9:turn_9:call")
    assert _statuses(store, pid) == ["suggested"]
    # Another message came in between, so this "sim" answers that one.
    deliver_proactive_chat_message(engine, user_id=USER, pulse=store.get_pulse(USER, pid), content="Posso atualizar o Orin?")
    with engine.begin() as conn:
        conn.execute(update(conversation_turns).values(state="completed"))
    _say(engine, store, pid, "sim", key="msg-2")
    assert _statuses(store, pid) == ["suggested"]


@pytest.mark.parametrize("text", ["sim", "Sim!", "pode confirmar", "ok, pode acompanhar essa meta", "isso aí", "com certeza", "confirme", "yes, go ahead"])
def test_plain_confirmations(text) -> None:
    assert is_plain_confirmation(text)


@pytest.mark.parametrize(
    "text",
    ["", "não", "não pode", "uai, dnv?", "sim?", "sim, e atualizar o orin atual aí", "sim, mas muda o prazo", "essa meta", "ainda não confirmo"],
)
def test_other_replies_are_left_to_the_model(text) -> None:
    assert not is_plain_confirmation(text)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Reduzir churn mensal dos clientes para 3%", "Reduzir churn mensal dos clientes para 5%"),
        ("Fazer curso completo de inglês na escola Wizard", "Fazer curso completo de espanhol na escola Wizard"),
        ("Correr maratona", "Correr maratona de São Paulo em 2027 abaixo de 4 horas"),
        ("Fazer curso completo de inglês na escola Wizard", "Não fazer curso completo de inglês na escola Wizard"),
        ("Fazer curso completo de inglês na escola Wizard", "Evite fazer curso completo de inglês na escola Wizard"),
        ("Fazer curso de inglês na escola Wizard Goiânia", "Fazer curso de inglês na escola Wizard Goiânia apenas aos sábados"),
        ("Fazer curso completo de inglês na escola Wizard", "Jamais fazer curso completo de inglês na escola Wizard"),
        ("Correr maratona oficial de rua este ano", "Correr maratona oficial de rua este ano abaixo de 4 horas"),
    ],
)
def test_similar_but_different_goals_are_both_kept(tmp_path, first, second) -> None:
    _engine, store, pid = _setup(tmp_path)
    known = store.create_objective(USER, pid, title=first, description="", source_kind="inferred", status="active")
    assert find_restated_objective(ExtractedGoal(title=second), None, [known]) is None


def test_goals_of_the_same_sentence_and_completed_goals_do_not_hide_a_new_one(tmp_path) -> None:
    _engine, store, pid = _setup(tmp_path)
    quote = "Quero ler vinte livros clássicos brasileiros e aprender receitas italianas de massa fresca caseira"
    first = store.create_objective(
        USER, pid, title="Ler vinte livros clássicos brasileiros", description=quote, evidence_quote=quote,
        source_kind="inferred", status="active",
    )
    other = ExtractedGoal(title="Aprender receitas italianas de massa fresca caseira", evidence_quote=quote)
    same = ExtractedGoal(title="Ler vinte livros clássicos brasileiros este ano", evidence_quote=quote)
    assert find_restated_objective(other, None, [first]) is None
    assert find_restated_objective(same, None, [first]) is first
    done = store.update_objective(USER, first.objective_id, status="completed")
    assert find_restated_objective(same, None, [done]) is None


def test_yes_queued_during_a_turn_answers_only_the_question_already_on_screen(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    _add_goal_memory(engine)
    pulse = store.get_pulse(USER, pid)
    deliver_proactive_chat_message(engine, user_id=USER, pulse=pulse, content="Oi")
    _say(engine, store, pid, "faz uma pesquisa", key="running")
    app = ChatApplication(PostgresChatStore(engine))
    conversation_id = str(store.get_pulse(USER, pid).primary_conversation_id)

    # Queued before the question existed; promoted to a turn after it: not an answer to it.
    app.store.enqueue_input(user_id=USER, conversation_id=conversation_id, content="ok", idempotency_key="early")
    _mine(engine, store, pid)
    with engine.begin() as conn:
        conn.execute(update(conversation_turns).values(state="completed"))
    app.promote_queued_inputs(conversation_id, USER)
    assert _statuses(store, pid) == ["suggested"]


def test_yes_queued_after_the_question_confirms_even_when_the_running_turn_reads_it(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    _add_goal_memory(engine)
    deliver_proactive_chat_message(engine, user_id=USER, pulse=store.get_pulse(USER, pid), content="Oi")
    _say(engine, store, pid, "faz uma pesquisa", key="running")
    _mine(engine, store, pid)
    PostgresChatStore(engine).enqueue_input(
        user_id=USER, conversation_id=str(store.get_pulse(USER, pid).primary_conversation_id), content="sim",
        idempotency_key="late",
    )
    assert _statuses(store, pid) == ["active"]


@pytest.mark.parametrize("ambiguity", ["other_queued_text", "open_question_of_the_turn", "sent_by_an_agent"])
def test_queued_yes_that_may_answer_something_else_does_not_confirm(tmp_path, ambiguity) -> None:
    engine, store, pid = _setup(tmp_path)
    _add_goal_memory(engine)
    deliver_proactive_chat_message(engine, user_id=USER, pulse=store.get_pulse(USER, pid), content="Oi")
    _say(engine, store, pid, "faz uma pesquisa", key="running")
    _mine(engine, store, pid)
    chat, conversation_id = PostgresChatStore(engine), str(store.get_pulse(USER, pid).primary_conversation_id)
    if ambiguity == "other_queued_text":
        chat.enqueue_input(user_id=USER, conversation_id=conversation_id, content="posso apagar os arquivos?")
    if ambiguity == "open_question_of_the_turn":
        with engine.begin() as conn:
            conn.execute(update(conversation_turns).values(state="waiting_user"))
    key = "sess_ans_1" if ambiguity == "sent_by_an_agent" else "late"
    chat.enqueue_input(user_id=USER, conversation_id=conversation_id, content="sim", idempotency_key=key)
    assert _statuses(store, pid) == ["suggested"]


def test_yes_to_a_question_the_running_turn_asked_does_not_confirm_the_goal(tmp_path) -> None:
    """ask_user keeps the turn "running": only its activity event tells that it waits for the answer."""
    engine, store, pid = _setup(tmp_path)
    _add_goal_memory(engine)
    deliver_proactive_chat_message(engine, user_id=USER, pulse=store.get_pulse(USER, pid), content="Oi")
    _say(engine, store, pid, "faz uma pesquisa", key="running")
    _mine(engine, store, pid)
    conversation_id = str(store.get_pulse(USER, pid).primary_conversation_id)
    with engine.begin() as conn:
        turn_id = conn.execute(
            select(conversation_turns.c.turn_id).where(conversation_turns.c.idempotency_key == "running")
        ).scalar_one()
        conn.execute(update(conversation_turns).values(state="running"))
        conn.execute(insert(conversation_activity_events).values(
            event_id="evt_ask", conversation_id=conversation_id, user_id=USER, turn_id=turn_id,
            execution_id="exec_1", agent_id="main", sequence=1, event_type="turn.waiting_user", summary="?",
            payload={"in_turn": True}, visibility="public", created_at=datetime.now(UTC),
        ))
    answer = SimpleNamespace(message="sim", attachments=None, cli=None)
    app = ChatApplication(PostgresChatStore(engine))
    sent = deliver_to_waiting_question(app, USER, conversation_id, answer, "ans-1")
    assert sent is not None and sent["queued"] is True
    assert _statuses(store, pid) == ["suggested"]


def test_agent_text_promoted_from_the_queue_does_not_hide_what_the_person_wrote(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    deliver_proactive_chat_message(engine, user_id=USER, pulse=store.get_pulse(USER, pid), content="Oi")
    app = ChatApplication(PostgresChatStore(engine))
    conversation_id = str(store.get_pulse(USER, pid).primary_conversation_id)
    app.store.enqueue_input(
        user_id=USER, conversation_id=conversation_id, content="sim", idempotency_key="friend:1",
        origin="friend", origin_conversation_id="chat_other", person_authority=True,
    )
    app.promote_queued_inputs(conversation_id, USER)
    with engine.begin() as conn:
        conn.execute(update(conversation_turns).values(state="completed"))
    goals = "Minhas metas:\n1. Comprar um carro simples\n2. Viajar"
    _say(engine, store, pid, goals, key="typed")
    app.store.enqueue_input(user_id=USER, conversation_id=conversation_id, content=goals + "\n3. Ler", idempotency_key="q")
    with engine.begin() as conn:
        conn.execute(update(conversation_turns).values(state="completed"))
    app.promote_queued_inputs(conversation_id, USER)
    assert _mine(engine, store, pid).sources_scanned == 2


def test_agent_text_promoted_from_the_queue_neither_confirms_nor_is_mined(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    _add_goal_memory(engine)
    _mine(engine, store, pid)
    app = ChatApplication(PostgresChatStore(engine))
    conversation_id = str(store.get_pulse(USER, pid).primary_conversation_id)
    for content, expected_sources in (("sim", 1), (SCHEDULE_PROMPT, 1)):
        app.store.enqueue_input(
            user_id=USER, conversation_id=conversation_id, content=content, idempotency_key=f"friend:{content[:9]}",
            origin="friend", origin_conversation_id="chat_other", person_authority=True,
        )
        app.promote_queued_inputs(conversation_id, USER)
        assert _statuses(store, pid) == ["suggested"]
        assert _mine(engine, store, pid).sources_scanned == expected_sources  # only the memory
        with engine.begin() as conn:
            conn.execute(update(conversation_turns).values(state="completed"))
    with engine.connect() as conn:
        keys = conn.execute(select(conversation_turns.c.idempotency_key)).scalars().all()
    assert len(keys) == 2 and all(k.startswith("queue:") for k in keys)


def _emit(engine, now, **kwargs):
    emit_pulse_task_finished(
        engine,
        **{
            "user_id": USER, "source": "subagent", "title": "antigravity-3", "status": "failed", "agent_id": "ag_3",
            "error": "Subagent 'antigravity-3' did not finish (PROVIDER_STREAM_INTERRUPTED).",
            "conversation_id": "chat_x", "now": now, **kwargs,
        },
    )


@pytest.mark.parametrize("status", ["failed", "interrupted", "budget_exceeded"])
def test_subagent_failure_never_reaches_the_person_but_the_session_failure_does(tmp_path, status) -> None:
    engine, store, pid = _setup(tmp_path)
    now = datetime.now(UTC)
    pulse_engine = PulseEngine(engine, store=store, reflection_runner=lambda *a, **k: ReflectionOutput())
    _emit(engine, now, status=status, consecutive_failures=5)
    pulse_engine.run_due_pulses(now=now + timedelta(minutes=11))
    conversation_id = str(store.get_pulse(USER, pid).primary_conversation_id or "")
    assert _pulse_chat_messages(engine, USER, conversation_id) == []

    later = now + timedelta(minutes=30)
    _emit(engine, later, source="schedule", schedule_id="s1", title="Backup diário", agent_id=None, error="disco cheio")
    pulse_engine.run_due_pulses(now=later + timedelta(minutes=11))
    conversation_id = str(store.get_pulse(USER, pid).primary_conversation_id)
    messages = [m["content"] for m in _pulse_chat_messages(engine, USER, conversation_id)]
    assert len(messages) == 1 and "Backup diário" in messages[0] and "antigravity-3" not in messages[0]


def test_subagent_failure_buffered_by_an_older_version_is_dropped(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    now = datetime.now(UTC)
    _emit(engine, now)
    with engine.connect() as conn:
        buffered = json.loads(conn.execute(select(pulse_events.c.payload_json)
                                           .where(pulse_events.c.event_type == "pulse.task.finished")).scalar_one())
    cursor = {
        "last_event_id": 10_000,
        "pending_window_events": [buffered],
        "deferred_events": [buffered],
        "window_flush_at": now.isoformat(),
    }
    deltas, following = TaskFinishedCollector().collect(
        engine, store.get_pulse(USER, pid), cursor, now=now + timedelta(minutes=11)
    )
    assert deltas == [] and not following.get("pending_window_events") and not following.get("deferred_events")
