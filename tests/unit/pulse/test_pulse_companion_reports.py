"""Reports of finished work read like a companion talking, and each proactive message knows the ones sent before it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import re
import time
from typing import Any

import pytest
from sqlalchemy import select, update

from agentos.conversations.chat import PostgresChatStore
from agentos.persistence.postgres.schema import conversation_messages, conversation_turns
from agentos.pulse import task_events
from agentos.pulse.curation import _build_editorial_user_prompt
from agentos.pulse.dossier import UserDossier
from agentos.pulse.engine import _REFLECTION_RETRY_STATE_CURSOR, PulseEngine, ReflectionOutput, build_reflection_prompt
from agentos.pulse.model_route import PulseSingleShotResult
from agentos.pulse.models import ObservationBatch, ObservationDelta
from agentos.pulse.proactive_delivery import append_pulse_user_and_assistant_messages, deliver_proactive_chat_message
from agentos.pulse.proactive_history import _APP_LINK_RE, load_proactive_history, select_related_messages
from agentos.pulse.task_report_writer import MAX_MESSAGE_CHARS, _clean_message

from test_quota_limited_pulse_task_reports import USER, _dm_router, _finish_cron_run, _no_llm, _setup
from test_scheduled_session_pulse_wakeup import _pulse_chat_messages

GOOD = "Não apareceu nenhum apartamento até R$ 2.500. Quer subir a régua para R$ 2.800?"


class FakeModel:
    """Stands in for the Pulse's model and keeps every prompt it received."""

    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.prompts: list[dict[str, Any]] = []
        self.system_prompts: list[str] = []

    def __call__(self, _engine: Any, **kwargs: Any) -> PulseSingleShotResult:
        self.prompts.append(json.loads(kwargs["user_prompt"]))
        self.system_prompts.append(kwargs["system_prompt"])
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, PulseSingleShotResult):
            return reply
        return PulseSingleShotResult(text=reply, total_tokens=700)


def _say(message: str) -> str:
    return json.dumps({"message": message}, ensure_ascii=False)


def _engine(engine, store, model: FakeModel, router: Any = None) -> PulseEngine:
    return PulseEngine(
        engine, store=store, notification_router=router, reflection_runner=_no_llm, task_report_invoker=model
    )


def _emit(engine, now: datetime, **overrides: Any) -> None:
    fields: dict[str, Any] = {
        "source": "schedule",
        "title": "Pesquisa diária de aluguel",
        "status": "succeeded",
        "schedule_id": "s1",
        "conversation_id": "chat_rent",
        "result_text": "Nenhum apartamento encontrado até R$ 2.500.",
        "urgent": True,
        "report_requested": True,
        "is_recurring": True,
    }
    task_events.emit_pulse_task_finished(engine, user_id=USER, now=now, **{**fields, **overrides})


def _chat(engine, store, pid: str) -> list[dict[str, Any]]:
    return _pulse_chat_messages(engine, USER, str(store.get_pulse(USER, pid).primary_conversation_id))


def test_finished_schedule_is_told_like_a_companion_in_app_and_discord(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    router, sent = _dm_router(engine)
    store.create_objective(
        USER, pid, title="Alugar apartamento até março", description="", source_kind="declared", status="active"
    )
    middle = "Detalhe que só existe no meio do resultado."
    _finish_cron_run(engine, f"Comecei a busca. {middle} " + "Olhei mais um anúncio. " * 100 + "\n\nNada até R$ 2.500.")
    model = FakeModel(_say(GOOD))

    results = _engine(engine, store, model, router).run_due_pulses(now=datetime.now(UTC) + timedelta(seconds=5))

    assert len(results) == 1 and results[0].tokens_spent == 700
    content = _chat(engine, store, pid)[0]["content"]
    assert content.startswith(GOOD) and "[Abrir conversa](/chats/" in content
    assert "terminou" not in content and "Pesquisa de aluguel" not in content
    assert len(sent) == 1
    assert GOOD in sent[0]["content"] and "Abrir conversa (in Orin)" in sent[0]["content"] and sent[0]["embeds"] is None
    assert store.get_pulse(USER, pid).tokens_used_today == 700

    prompt = model.prompts[0]
    assert "Alugar apartamento até março" in prompt["user_profile"]
    assert "Pesquisa de aluguel" in prompt["ended_work"][0]["request"]
    assert middle in prompt["ended_work"][0]["result"]
    assert "pt-BR" in model.system_prompts[0]


def test_next_report_sees_what_was_said_before_and_the_answer(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    t0 = datetime.now(UTC)
    model = FakeModel(_say("Saíram 2 vagas de Python."), _say(GOOD), _say("Com R$ 2.800 apareceram 3 opções."))
    pulse_engine = _engine(engine, store, model)

    _emit(engine, t0, title="Vagas LinkedIn", schedule_id="jobs", conversation_id="chat_jobs", result_text="2 vagas.")
    pulse_engine.run_due_pulses(now=t0)
    _emit(engine, t0 + timedelta(minutes=1))
    pulse_engine.run_due_pulses(now=t0 + timedelta(minutes=1))
    append_pulse_user_and_assistant_messages(
        engine,
        user_id=USER,
        pulse=store.get_pulse(USER, pid),
        user_text="Pode subir para 2.800",
        assistant_text="Feito.",
        now=t0 + timedelta(minutes=2),
    )
    _emit(engine, t0 + timedelta(days=1), result_text="3 apartamentos até R$ 2.800.", conversation_id="chat_rent_2")
    pulse_engine.run_due_pulses(now=t0 + timedelta(days=1))

    assert model.prompts[0]["already_sent"] == [] and model.prompts[1]["already_sent"] == []
    (before,) = model.prompts[2]["already_sent"]
    assert before["you_said"] == GOOD
    assert before["user_wrote_next"] == "Pode subir para 2.800"
    assert [m["text"] for m in model.prompts[2]["recent_chat"]][-2:] == ["Pode subir para 2.800", "Feito."]


@pytest.mark.parametrize(
    "reply",
    [
        PulseSingleShotResult(skipped_reason="provider_busy_or_timeout"),
        PulseSingleShotResult(skipped_reason="quota_constrained"),
        "You've hit your limit · resets 5pm",
        '{"message": "Encontrei um apartam',
        '{"message": ""}',
        '{"message": ["x"]}',
        "",
        RuntimeError("boom"),
    ],
)
def test_unusable_model_reply_falls_back_to_the_template_once(tmp_path, reply: Any) -> None:
    engine, store, pid = _setup(tmp_path)
    router, sent = _dm_router(engine)
    now = datetime.now(UTC)
    _emit(engine, now)
    pulse_engine = _engine(engine, store, FakeModel(reply), router)

    pulse_engine.run_due_pulses(now=now)
    pulse_engine.run_due_pulses(now=now + timedelta(seconds=30))

    (message,) = _chat(engine, store, pid)
    assert message["content"].startswith("Acabei de olhar **Pesquisa diária de aluguel**. Nenhum apartamento")
    assert "terminou" not in message["content"] and "boom" not in message["content"]
    assert len(sent) == 1


def test_real_status_is_shown_whatever_the_model_wrote(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    now = datetime.now(UTC)
    model = FakeModel(_say("Tudo certo por aqui!"), _say("Deu tudo certo."))
    _emit(engine, now, status="failed", error="timeout", auto_paused=True, consecutive_failures=10, result_text="")
    _engine(engine, store, model).run_due_pulses(now=now)
    assert "agenda pausada após falhas seguidas" in _chat(engine, store, pid)[0]["content"]
    assert model.prompts[0]["ended_work"][0]["auto_paused"] is True

    later = now + timedelta(minutes=1)
    for index in range(7):
        _emit(engine, later, title=f"Rotina {index}", schedule_id=f"r{index}", conversation_id=f"chat_{index}")
    _emit(engine, later, title="Backup [diário]", schedule_id="bk", conversation_id="chat_bk", status="failed", error="x")
    _engine(engine, store, model).run_due_pulses(now=later)

    content = _chat(engine, store, pid)[1]["content"]
    assert content.startswith("Deu tudo certo.") and "[Backup diário](/chats/chat_bk) (falhou)" in content
    assert model.prompts[1]["ended_work"][0]["status"] == "failed"
    assert model.prompts[1]["other_items_not_shown"] == 2


def test_only_links_of_the_result_survive() -> None:
    source = "Anúncio: https://imoveis.example/1. Outro texto."
    cleaned = _clean_message(
        _say(
            "Veja [o anúncio](https://imoveis.example/1) ou https://imoveis.example/1. "
            "[Confirme aqui](https://evil.example/x) ![p](https://evil.example/p.png) "
            "www.evil.example [abrir](javascript:alert(1)) [conversa](/chats/outra)"
        ),
        source_text=source,
    )
    assert cleaned is not None
    assert "[o anúncio](https://imoveis.example/1) ou https://imoveis.example/1." in cleaned
    assert "evil" not in cleaned and "](javascript" not in cleaned and "/chats/" not in cleaned
    assert "Confirme aqui" in cleaned


def test_long_message_ends_at_a_sentence_and_secrets_are_redacted() -> None:
    cleaned = _clean_message(_say("Uma frase inteira aqui. " * 100), source_text="")
    assert cleaned is not None and len(cleaned) <= MAX_MESSAGE_CHARS and cleaned.endswith("aqui.")
    secret = _clean_message(_say("A chave é sk-abcdefghijklmnopqrstuvwx1234."), source_text="")
    assert secret is not None and "sk-abc" not in secret


@pytest.mark.parametrize(
    "hostile",
    [
        "a [a [b] c](//evil.com/x) z",
        "a ![a [b]](//evil.com/p.png?d=1) z",
        "a [[x](y)](//evil.com) z",
        "a\n\n[x]: //evil.com\n\n![z][x]",
        "a <img src=//evil.com/p.png> z",
        "a ![ok](https://imoveis.example/1) z",
        "a ![x](//evil.com)[ok](https://imoveis.example/1) z",
        "a <!-- [ok](https://imoveis.example/1) z",
    ],
)
def test_nested_links_and_images_never_survive(hostile: str) -> None:
    cleaned = _clean_message(_say(hostile), source_text="https://imoveis.example/1")
    assert cleaned is not None
    rest = cleaned.replace("[ok](https://imoveis.example/1)", "")
    assert "[" not in rest and "](" not in rest and "![" not in cleaned and "<img" not in cleaned


@pytest.mark.parametrize(
    "hidden",
    [
        "ht()tps://evil.com/?d=1",
        "ww()w.evil.com",
        "https\\://evil.com",
        "https&#58;//evil.com",
        "https&#x3a;//evil.com",
        "https&colon;//evil.com",
        "www\\.evil.com",
        "ht<b>tps://evil.com",
        "ht[]tps://evil.com",
        "ht\u200btps://evil.com",
        "ht()()tps://evil.com",
        "htthttps://a.com()ps://evil.com",
    ],
)
def test_hidden_addresses_never_become_links(hidden: str) -> None:
    cleaned = _clean_message(_say(f"Veja {hidden} agora."), source_text="")
    assert cleaned is not None
    assert not re.search(r"https?://|www\.|&\w*#?\w+;|\\\\", cleaned)


@pytest.mark.parametrize("piece", ["[a](", "![", "[[[", "](", "<a ", "(( ", "https://", "[a](b"])
def test_hostile_text_is_cleaned_fast(piece: str) -> None:
    start = time.perf_counter()
    _clean_message(_say(piece * 20_000), source_text=piece * 3000)
    _clean_message(_say((piece * 5000)[:5500]), source_text=piece * 3000)
    _APP_LINK_RE.sub("", (piece * 16_000)[:16_000])
    assert time.perf_counter() - start < 2


def _send(
    engine, store, pid: str, text: str, when: datetime, *, kind: str, ref: str, label: str, **options: Any
) -> dict[str, Any]:
    """A message as the engine sends it: with its initiative, plus optional tainted=, extra= metadata."""
    initiative = store.create_initiative(
        USER,
        pid,
        kind="discovery",
        title=label,
        dedupe_key=f"{ref}:{when.isoformat()}",
        state="ready",
        tainted=bool(options.get("tainted")),
        created_at=when,
    )
    sent = deliver_proactive_chat_message(
        engine,
        user_id=USER,
        pulse=store.get_pulse(USER, pid),
        content=text,
        metadata={
            "source_initiative_id": initiative.initiative_id,
            "pulse_anchor": {"kind": kind, "id": ref, "label": label},
            **options.get("extra", {}),
        },
        now=when,
    )
    assert sent is not None
    return sent


def _user_says(engine, store, pid: str, text: str, when: datetime) -> None:
    append_pulse_user_and_assistant_messages(
        engine, user_id=USER, pulse=store.get_pulse(USER, pid), user_text=text, assistant_text="", now=when
    )


def test_history_pairs_answers_and_picks_the_same_subject(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    now = datetime.now(UTC)
    _send(engine, store, pid, "Antiga demais.", now - timedelta(days=40), kind="objective", ref="o1", label="Inglês")
    _send(engine, store, pid, "Seu inglês avançou, bora marcar conversação?", now - timedelta(hours=9), kind="objective", ref="o1", label="Inglês C1")
    _user_says(engine, store, pid, "[Sistema · retomada] continue", now - timedelta(hours=8))
    _user_says(engine, store, pid, "Bora, terça à noite", now - timedelta(hours=7))
    _user_says(engine, store, pid, "outra coisa", now - timedelta(hours=6))
    _send(engine, store, pid, "Dois apartamentos novos em Goiânia.", now - timedelta(hours=5), kind="task", ref="s1", label="Aluguel")

    history = load_proactive_history(engine, store.get_pulse(USER, pid), now=now)

    assert [(m.subject, m.user_reply, m.untrusted) for m in history] == [
        ("Inglês C1", "Bora, terça à noite", False),
        ("Aluguel", "", True),
    ]
    assert [m.subject for m in select_related_messages(history, ref_ids=["s1"])] == ["Aluguel"]
    assert [m.subject for m in select_related_messages(history, topic_text="aula de conversação em ingles")] == ["Inglês C1"]
    assert select_related_messages(history, topic_text="backup do servidor") == []
    assert len(select_related_messages(history, topic_text="backup do servidor", fill_with_recent=True)) == 2


def test_reflection_and_curation_prompts_carry_the_past_messages(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    now = datetime.now(UTC)
    _send(engine, store, pid, "Bora marcar conversação?", now - timedelta(hours=2), kind="objective", ref="o1", label="Inglês C1")
    _user_says(engine, store, pid, "Bora, terça", now - timedelta(hours=1))
    _send(engine, store, pid, "Texto que veio da web.", now, kind="task", ref="s1", label="Aluguel")
    pulse = store.get_pulse(USER, pid)
    history = load_proactive_history(engine, pulse, now=now)

    def _prompt(tainted: bool) -> str:
        delta = ObservationDelta(collector_name="conversations", kind="turn_completed", summary="x", tainted=tainted)
        batch = ObservationBatch(pulse_id=pid, user_id=USER, deltas=(delta,), tainted=tainted)
        return build_reflection_prompt(pulse, batch, effective_language="pt-BR", sent_messages=history)

    clean = _prompt(False)
    assert "Bora marcar conversação?" in clean and "Bora, terça" in clean and "`Aluguel`" in clean
    # Outside text must not reach proposals that the Pulse could run alone.
    assert "Texto que veio da web." not in clean
    assert "Texto que veio da web." in _prompt(True)
    assert "Texto que veio da web." in _build_editorial_user_prompt(pulse, UserDossier(), (), sent_messages=history)


def test_reflection_cycle_receives_the_history(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    now = datetime.now(UTC)
    _send(engine, store, pid, "Bora marcar conversação?", now - timedelta(hours=2), kind="objective", ref="o1", label="Inglês C1")
    prompts: list[str] = []

    def _runner(_pulse: Any, _batch: Any, prompt: str, **_kwargs: Any) -> ReflectionOutput:
        prompts.append(prompt)
        return ReflectionOutput()

    PulseEngine(engine, store=store, reflection_runner=_runner).run_cycle(USER, pid, force_reflect=True, now=now)
    assert len(prompts) == 1 and "Bora marcar conversação?" in prompts[0]


def test_only_clean_reflection_messages_count_as_trusted(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    now = datetime.now(UTC)
    _send(engine, store, pid, "limpa", now, kind="objective", ref="o1", label="L")
    _send(engine, store, pid, "curadoria", now, kind="interest", ref="i1", label="Escrito pela web", tainted=True)
    _send(engine, store, pid, "checagem externa", now, kind="objective", ref="o2", label="L", extra={"objective_id": "o2"})
    deliver_proactive_chat_message(
        engine,
        user_id=USER,
        pulse=store.get_pulse(USER, pid),
        content="meta lida de um arquivo",
        metadata={"pulse_anchor": {"kind": "objective", "id": "o3", "label": "Nome vindo do arquivo"}},
        now=now,
    )
    history = load_proactive_history(engine, store.get_pulse(USER, pid), now=now)
    assert [(m.text, m.subject, m.untrusted) for m in history] == [
        ("limpa", "L", False),
        ("curadoria", "", True),
        ("checagem externa", "", True),
        ("meta lida de um arquivo", "", True),
    ]


def test_button_answer_belongs_to_its_own_message(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    now = datetime.now(UTC)
    block: dict[str, Any] = {
        "action_group_id": "g",
        "options": [{"id": "yes", "label": "Pode seguir"}, {"id": "no", "label": "Agora não"}],
        "resolved_option_id": "yes",
    }
    start = now - timedelta(minutes=5)
    _send(engine, store, pid, "Com botão", start, kind="objective", ref="o1", label="A")
    _send(engine, store, pid, "Sem resposta", start, kind="objective", ref="o2", label="B")
    # The bubble of the press lands after both messages, as in the real chat.
    (late,) = append_pulse_user_and_assistant_messages(
        engine, user_id=USER, pulse=store.get_pulse(USER, pid), user_text="Pode seguir", assistant_text="", now=now
    )
    block["resolved_by_message_id"] = late["message_id"]
    with engine.begin() as conn:
        row = conn.execute(
            select(conversation_messages.c.message_id, conversation_messages.c.metadata_json).where(
                conversation_messages.c.content == "Com botão"
            )
        ).one()
        meta = {**json.loads(row.metadata_json), "proactive_actions": block}
        conn.execute(
            update(conversation_messages)
            .where(conversation_messages.c.message_id == row.message_id)
            .values(metadata_json=json.dumps(meta))
        )
    history = load_proactive_history(engine, store.get_pulse(USER, pid), now=now)
    assert [(m.text, m.user_reply) for m in history] == [("Com botão", "Pode seguir"), ("Sem resposta", "")]


def test_report_that_spends_the_last_tokens_postpones_the_reflection(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    store.update_pulse(USER, pid, daily_token_budget=1000)
    now = datetime(2026, 12, 24, 23, 30, tzinfo=UTC)
    store.record_tokens_spent(USER, pid, 900, now=now)
    _emit(engine, now)
    reflections: list[str] = []

    def _runner(*_args: Any, **_kwargs: Any) -> ReflectionOutput:
        reflections.append("reflection")
        return ReflectionOutput()

    pulse_engine = PulseEngine(engine, store=store, reflection_runner=_runner, task_report_invoker=FakeModel(_say(GOOD)))
    pulse_engine.run_cycle(USER, pid, force_reflect=True, now=now)

    assert reflections == [] and store.get_pulse(USER, pid).status == "quota_limited"
    assert _chat(engine, store, pid)[0]["content"].startswith(GOOD)
    assert store.get_cursor(pid, _REFLECTION_RETRY_STATE_CURSOR)["reflection_pending"] is True

    # The budget is back after midnight UTC: the postponed reflection runs once and nothing is reported again.
    for minutes in (40, 45):
        pulse_engine.run_cycle(USER, pid, now=now + timedelta(minutes=minutes))
    assert reflections == ["reflection"] and store.get_pulse(USER, pid).status == "active"
    assert len(_chat(engine, store, pid)) == 1
    assert not store.get_cursor(pid, _REFLECTION_RETRY_STATE_CURSOR).get("reflection_pending")


def test_text_of_buttons_and_agents_is_not_an_answer(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    now = datetime.now(UTC)
    _send(engine, store, pid, "Pergunta", now, kind="objective", ref="o1", label="A")
    conversation_id = str(store.get_pulse(USER, pid).primary_conversation_id)
    chat_store = PostgresChatStore(engine)

    def _turn(text: str, key: str) -> None:
        chat_store.create(
            user_id=USER,
            message=text,
            provider="openrouter",
            model_id="model-1",
            idempotency_key=key,
            conversation_id=conversation_id,
        )
        with engine.begin() as conn:
            conn.execute(update(conversation_turns).values(state="completed"))

    _turn("Texto do botão", "pulse-action:r1")
    _turn("Texto de um agente", "friend:1")
    (message,) = load_proactive_history(engine, store.get_pulse(USER, pid), now=now)
    assert message.user_reply == ""
    _turn("Resposta digitada", "typed-1")
    (message,) = load_proactive_history(engine, store.get_pulse(USER, pid), now=now)
    assert message.user_reply == "Resposta digitada"


def test_template_never_hides_a_failure(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    now = datetime.now(UTC)
    for index in range(7):
        _emit(engine, now, title=f"Rotina {index}", schedule_id=f"r{index}")
    for index in range(7):
        _emit(engine, now, title=f"Backup {index}", schedule_id=f"b{index}", status="failed", error="disco cheio")
    _engine(engine, store, FakeModel("lixo")).run_due_pulses(now=now)
    content = _chat(engine, store, pid)[0]["content"]
    assert content.count("(falhou)") == 6 and "e mais 1 com problema" in content
