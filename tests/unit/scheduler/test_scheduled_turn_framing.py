"""Tests for R-08: scheduled turn prompt framing and unsupervised mode."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, insert, select

from agentos.agentic.session import _MainAgentStore
from agentos.conversations.chat import PostgresChatStore
from agentos.persistence.postgres.schema import (
    conversation_messages,
    conversation_turns,
    metadata,
    pipeline_runs,
    provider_configurations,
    provider_model_catalog,
)
from agentos.scheduler.framing import (
    FRAMED_SCHEDULE_SOURCES,
    SCHEDULED_FIRING_PREFIX,
    frame_scheduled_turn_history,
)
from agentos.scheduler.scheduled_chats import ScheduledChatInput, ScheduledChatService
from agentos.workers import chat as chat_module
from agentos.workers.chat import ChatWorker


def test_frame_scheduled_turn_history_golden_for_user_and_cron() -> None:
    expected_prefix = (
        "Esta é uma execução agendada acontecendo agora.\n"
        "Execute a instrução abaixo neste turno.\n"
        "Não crie, liste nem altere agendamentos a menos que a instrução peça.\n"
        "\n"
        "Ninguém está acompanhando esta execução ao vivo: não faça perguntas no meio do trabalho. "
        "Ao final, entregue um relatório objetivo com: resultado obtido, o que não pôde ser confirmado, "
        "perguntas abertas (se houver) e alterações realizadas.\n"
        "\n"
        "Instrução agendada:"
    )
    assert SCHEDULED_FIRING_PREFIX == expected_prefix
    assert FRAMED_SCHEDULE_SOURCES == frozenset({"user", "cron"})

    for source in ("user", "cron"):
        original_history = [
            {"role": "user", "content": "Turno anterior"},
            {"role": "assistant", "content": "Resposta anterior"},
            {"role": "user", "content": "Gere o resumo de vendas de hoje."},
        ]
        framed = frame_scheduled_turn_history(
            original_history,
            schedule_id="schedule_123",
            schedule_source=source,
            is_goal_turn=False,
        )
        # Does not mutate input list or dicts.
        assert original_history[-1]["content"] == "Gere o resumo de vendas de hoje."
        assert framed is not original_history
        assert framed[0] is original_history[0]
        assert framed[1] is original_history[1]
        assert framed[2] is not original_history[2]
        assert framed[2]["content"] == f"{expected_prefix}\nGere o resumo de vendas de hoje."
        assert "Esta é uma execução agendada acontecendo agora." in framed[2]["content"]
        assert "Execute a instrução abaixo neste turno." in framed[2]["content"]
        assert "Não crie, liste nem altere agendamentos a menos que a instrução peça." in framed[2]["content"]
        assert "Ninguém está acompanhando esta execução ao vivo" in framed[2]["content"]
        # Idempotent if applied twice.
        assert frame_scheduled_turn_history(
            framed,
            schedule_id="schedule_123",
            schedule_source=source,
            is_goal_turn=False,
        ) == framed


def test_frame_scheduled_turn_history_supports_multimodal_block_content() -> None:
    original_history = [
        {
            "role": "user",
            "content": [
                {"type": "image", "url": "https://example.com/a.png"},
                {"type": "text", "text": "Analise este gráfico."},
            ],
        }
    ]
    framed = frame_scheduled_turn_history(
        original_history,
        schedule_id="schedule_mm",
        schedule_source="user",
    )
    assert original_history[0]["content"][1]["text"] == "Analise este gráfico."
    assert framed[0]["content"][0] == {"type": "image", "url": "https://example.com/a.png"}
    assert framed[0]["content"][1]["text"] == f"{SCHEDULED_FIRING_PREFIX}\nAnalise este gráfico."


@pytest.mark.parametrize(
    ("schedule_id", "source", "is_goal"),
    [
        (None, "user", False),
        ("schedule_goal", "user", True),
        ("schedule_goal_cron", "cron", True),
        ("schedule_wake", "wakeup", False),
        ("schedule_mon", "monitor", False),
        ("schedule_sub", "subagent", False),
    ],
)
def test_frame_scheduled_turn_history_skips_goal_ephemeral_and_normal_turns(
    schedule_id: str | None,
    source: str,
    is_goal: bool,
) -> None:
    history = [{"role": "user", "content": "Texto original"}]
    result = frame_scheduled_turn_history(
        history,
        schedule_id=schedule_id,
        schedule_source=source,
        is_goal_turn=is_goal,
    )
    assert result is history
    assert result[0]["content"] == "Texto original"


def _setup_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(chat_module, "ExecutionApplicationAdapter", lambda engine: object())
    monkeypatch.setattr(chat_module, "ExecutionQueryAdapter", lambda engine: object())
    now = datetime.now(UTC)
    engine = create_engine("sqlite://", future=True)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(insert(provider_model_catalog).values(
            user_id="user-1", provider="anthropic", model_id="claude-sonnet-4-6", display_name="Model",
            capabilities=[], input_modalities=[], output_modalities=[], refreshed_at=now, created_at=now, updated_at=now,
        ))
        connection.execute(insert(provider_configurations).values(
            user_id="user-1", provider="anthropic", enabled=True, model=None,
            base_url=None, secret_ref="test", key_cooldown_seconds=60, catalog_refreshed_at=now, created_at=now, updated_at=now,
        ))
    store = PostgresChatStore(engine)
    return engine, store, ChatWorker(store, workspace_root=str(tmp_path)), now


@pytest.mark.parametrize("mode", ["chat", "code"])
def test_hydrate_scheduled_turn_works_in_chat_and_code_and_preserves_db_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    engine, store, worker, now = _setup_worker(tmp_path, monkeypatch)
    first = store.create(
        user_id="user-1",
        message="Oi",
        provider="anthropic",
        model_id="claude-sonnet-4-6",
        idempotency_key=f"init-{mode}",
        code_mode="code" if mode == "code" else None,
    )
    store.finish(store.claim(first.turn_id))

    clock = {"now": now}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])
    prompt_text = "Verifique as métricas de hoje sem fazer push"
    receipt = service.create(
        "user-1",
        ScheduledChatInput(
            prompt_text,
            "anthropic",
            "claude-sonnet-4-6",
            "UTC",
            "once",
            fire_at=clock["now"] + timedelta(minutes=1),
            conversation_id=first.conversation_id,
            source="user",
        ),
        idempotency_key=f"sched-{mode}",
    )
    clock["now"] += timedelta(minutes=2)
    assert service.run_due(worker_id="w", due_before=clock["now"])

    with engine.connect() as connection:
        turn_id = connection.execute(
            select(conversation_turns.c.turn_id).where(
                conversation_turns.c.scheduled_by_schedule_id == receipt["schedule_id"],
            )
        ).scalar_one()

    claimed = store.claim(turn_id)
    hydrated = worker._hydrate_scheduled_turn(claimed)
    assert hydrated["scheduled_source"] == "user"
    assert hydrated["is_goal_turn"] is False

    # Exercise _MainAgentStore.history_for_turn (the session turn store) directly.
    class _DummySession:
        model_calls_tools = True
        turn_attachments: list = []
        workspace = None
        _read_file_state = None

    session_store = _MainAgentStore(_DummySession(), store, None)
    prompt_history = session_store.history_for_turn(hydrated)
    assert prompt_history[-1]["role"] == "user"
    assert prompt_history[-1]["content"].startswith(SCHEDULED_FIRING_PREFIX)
    assert prompt_history[-1]["content"].endswith(prompt_text)

    # Stored message in conversation_messages must remain untouched!
    with engine.connect() as connection:
        stored_text = connection.execute(
            select(conversation_messages.c.content).where(
                conversation_messages.c.turn_id == turn_id,
                conversation_messages.c.role == "user",
            )
        ).scalar_one()
    assert stored_text == prompt_text


def test_hydrate_scheduled_turn_marks_goal_pipeline_turn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, store, worker, now = _setup_worker(tmp_path, monkeypatch)
    clock = {"now": now}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])
    receipt = service.create(
        "user-1",
        ScheduledChatInput(
            "Continue o objetivo",
            "anthropic",
            "claude-sonnet-4-6",
            "UTC",
            "once",
            fire_at=clock["now"] + timedelta(minutes=1),
            source="cron",
        ),
        idempotency_key="sched-goal",
    )
    clock["now"] += timedelta(minutes=2)
    assert service.run_due(worker_id="w", due_before=clock["now"])

    with engine.connect() as connection:
        turn_row = connection.execute(
            select(conversation_turns.c.turn_id, conversation_turns.c.conversation_id).where(
                conversation_turns.c.scheduled_by_schedule_id == receipt["schedule_id"],
            )
        ).mappings().one()

    with engine.begin() as connection:
        connection.execute(insert(pipeline_runs).values(
            run_id="run_goal_1",
            user_id="user-1",
            conversation_id=turn_row["conversation_id"],
            workspace_root=str(tmp_path),
            pipeline_id="goal",
            definition_hash="hash-1",
            source="builtin",
            inputs={},
            state="running",
            started_at=now,
            turn_id=turn_row["turn_id"],
        ))

    claimed = store.claim(turn_row["turn_id"])
    hydrated = worker._hydrate_scheduled_turn(claimed)
    assert hydrated["scheduled_source"] == "cron"
    assert hydrated["is_goal_turn"] is True

    class _DummySession:
        model_calls_tools = True
        turn_attachments: list = []
        workspace = None
        _read_file_state = None

    session_store = _MainAgentStore(_DummySession(), store, None)
    prompt_history = session_store.history_for_turn(hydrated)
    assert prompt_history[-1]["content"] == "Continue o objetivo"


def test_build_session_for_frames_scheduled_turn_and_keeps_followup_human_turn_clean(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, store, worker, now = _setup_worker(tmp_path, monkeypatch)
    first = store.create(
        user_id="user-1",
        message="Oi, prepare o contexto.",
        provider="anthropic",
        model_id="claude-sonnet-4-6",
        idempotency_key="integ-init",
    )
    store.finish(store.claim(first.turn_id))

    clock = {"now": now}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])
    scheduled_prompt = "Revise as pendências do dia e traga o resumo."
    receipt = service.create(
        "user-1",
        ScheduledChatInput(
            scheduled_prompt,
            "anthropic",
            "claude-sonnet-4-6",
            "UTC",
            "once",
            fire_at=clock["now"] + timedelta(minutes=1),
            conversation_id=first.conversation_id,
            source="user",
        ),
        idempotency_key="integ-sched",
    )
    clock["now"] += timedelta(minutes=2)
    assert service.run_due(worker_id="w", due_before=clock["now"])

    with engine.connect() as connection:
        scheduled_turn_id = connection.execute(
            select(conversation_turns.c.turn_id).where(
                conversation_turns.c.scheduled_by_schedule_id == receipt["schedule_id"],
            )
        ).scalar_one()

    claimed_scheduled = store.claim(scheduled_turn_id)
    scheduled_session = worker._build_session_for(claimed_scheduled)
    assert scheduled_session.turn["scheduled_source"] == "user"
    assert scheduled_session.turn["is_goal_turn"] is False
    scheduled_runtime = scheduled_session.build_runtime()
    scheduled_history = scheduled_runtime.store.history_for_turn(scheduled_session.turn)
    assert scheduled_history[-1]["role"] == "user"
    assert scheduled_history[-1]["content"].startswith(SCHEDULED_FIRING_PREFIX)
    assert scheduled_history[-1]["content"].endswith(scheduled_prompt)

    # DB message remains raw (no prefix persisted).
    with engine.connect() as connection:
        stored_text = connection.execute(
            select(conversation_messages.c.content).where(
                conversation_messages.c.turn_id == scheduled_turn_id,
                conversation_messages.c.role == "user",
            )
        ).scalar_one()
    assert stored_text == scheduled_prompt

    # Complete the scheduled turn and send a subsequent human turn in the same conversation.
    store.reset_assistant_message(claimed_scheduled, content="Resumo concluído sem pendências críticas.")
    store.finish(claimed_scheduled)

    human_prompt = "Obrigado, agora detalhe apenas o item 2."
    followup = store.create(
        user_id="user-1",
        message=human_prompt,
        provider="anthropic",
        model_id="claude-sonnet-4-6",
        idempotency_key="integ-human-followup",
        conversation_id=first.conversation_id,
    )
    claimed_human = store.claim(followup.turn_id)
    human_session = worker._build_session_for(claimed_human)
    assert human_session.turn.get("scheduled_by_schedule_id") is None
    assert human_session.turn.get("scheduled_source") is None
    human_runtime = human_session.build_runtime()
    human_history = human_runtime.store.history_for_turn(human_session.turn)
    assert human_history[-1]["role"] == "user"
    assert human_history[-1]["content"] == human_prompt
    assert any(msg["role"] == "user" and msg["content"] == scheduled_prompt for msg in human_history)
    assert all(
        SCHEDULED_FIRING_PREFIX not in str(msg.get("content") or "")
        for msg in human_history
    )
