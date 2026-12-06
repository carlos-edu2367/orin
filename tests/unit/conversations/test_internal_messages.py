"""Unit tests for internal system/wakeup user-message classification and snapshot tagging."""
from __future__ import annotations

from pathlib import Path

from agentos.conversations.chat import PostgresChatStore
from agentos.conversations.internal_messages import is_internal_system_user_message
from agentos.persistence.postgres.schema import metadata
from agentos.persistence.sqlite import create_local_engine


def test_is_internal_system_user_message_classifies_wakeups_and_preserves_humans() -> None:
    wakeup_text = (
        "[SISTEMA · WAKEUP DE SESSÃO SUPERVISIONADA]\n"
        "A sessão que você estava acompanhando atingiu um estado final."
    )
    assert is_internal_system_user_message("user", wakeup_text) is True
    assert is_internal_system_user_message("user", "[Background process 1234 exited (exit 0)]") is True
    assert is_internal_system_user_message("user", "continue", schedule_source="wakeup") is True
    assert is_internal_system_user_message("user", "poll", schedule_source="monitor") is True
    assert is_internal_system_user_message("user", "ping", initiator_kind="pulse") is True

    # Human messages and user-created scheduled tasks remain visible
    assert is_internal_system_user_message("user", "Oi Orin, tudo bem?") is False
    assert is_internal_system_user_message("user", "Me lembre de revisar o PR", schedule_source="user") is False

    # Assistant messages are NEVER classified as internal user prompts
    assert is_internal_system_user_message("assistant", wakeup_text, schedule_source="wakeup", initiator_kind="pulse") is False


def test_snapshot_annotates_wakeup_user_message_as_internal(tmp_path: Path) -> None:
    engine = create_local_engine(f"sqlite:///{tmp_path / 'internal_msgs.db'}")
    metadata.create_all(engine)
    store = PostgresChatStore(engine)

    user_id = "user-wakeup-test"
    r1 = store.create(
        user_id=user_id,
        message="Rode os testes no projeto",
        provider="openai",
        model_id="gpt-4o-mini",
        idempotency_key="human-1",
    )
    t1 = store.claim(r1.turn_id)
    assert t1 is not None
    store.delta(t1, "Beleza, acompanhando a execução.")
    store.finish(t1)

    r2 = store.create(
        user_id=user_id,
        conversation_id=r1.conversation_id,
        message="[SISTEMA · WAKEUP DE SESSÃO SUPERVISIONADA]\nSessão concluída.",
        provider="openai",
        model_id="gpt-4o-mini",
        idempotency_key="wakeup-1",
        initiator_kind="pulse",
    )
    t2 = store.claim(r2.turn_id)
    assert t2 is not None
    store.delta(t2, "Todos os testes passaram!")
    store.finish(t2)

    snap = store.get(r1.conversation_id, user_id)
    msgs = snap["messages"]
    assert isinstance(msgs, list)
    assert len(msgs) == 4

    assert msgs[0]["role"] == "user"
    assert msgs[0].get("internal") is None

    assert msgs[1]["role"] == "assistant"
    assert msgs[1].get("internal") is None

    assert msgs[2]["role"] == "user"
    assert msgs[2].get("internal") is True

    assert msgs[3]["role"] == "assistant"
    assert msgs[3]["content"] == "Todos os testes passaram!"
    assert msgs[3].get("internal") is None
