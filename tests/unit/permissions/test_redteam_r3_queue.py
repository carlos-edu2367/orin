"""Rodada 3 do red team (fase 2), R3-B1: text Pulse or a Friend turn without the person's authority queued never runs
with the person's authority, however the conversation's mode changes; reproduced on the real PostgresChatStore over a
SQLite database migrated by Alembic (not a fake store)."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, insert, select

from agentos.agentic.tools.orin.projects import ProjectTools
from agentos.agentic.tools.orin.session_delivery import FRIEND_MESSAGE_PREFIX, deliver_to_session
from agentos.conversations.chat import ChatApplication, PostgresChatStore
from agentos.persistence.postgres.migrate import upgrade
from agentos.persistence.postgres.schema import (
    conversation_input_queue,
    conversation_messages,
    conversation_turns,
    provider_configurations,
    provider_model_catalog,
)
from agentos.workers import chat as chat_module
from agentos.workers.chat import ChatWorker

_NO_AUTHORITY = SimpleNamespace(person_authority=False)


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(chat_module, "ExecutionApplicationAdapter", lambda engine: object())
    monkeypatch.setattr(chat_module, "ExecutionQueryAdapter", lambda engine: object())
    engine = create_engine(f"sqlite:///{(tmp_path / 'orin.db').as_posix()}", future=True)
    upgrade(engine)
    now = datetime.now(UTC)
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
    first = store.create(user_id="user-1", message="Olá", provider="anthropic", model_id="claude-sonnet-4-6", idempotency_key="first", code_mode="code")
    store.finish(store.claim(first.turn_id))
    return engine, store, first.conversation_id, ChatWorker(store, workspace_root=str(tmp_path))


def _running_person_turn(store, conversation_id: str, key: str):
    receipt = store.create(user_id="user-1", message="trabalhe", provider="anthropic", model_id="claude-sonnet-4-6",
                           idempotency_key=key, conversation_id=conversation_id, code_mode="code")
    return store.claim(receipt.turn_id)


def _deliver(store, conversation_id: str, text: str, *, origin: str = "pulse", authority: bool = False, conv=None):
    conv = conv if conv is not None else store.get(conversation_id, "user-1")
    gate = SimpleNamespace(person_authority=authority, _chat_store=store)
    allow = not ProjectTools._no_injection_into_full_autonomy(gate, conv)
    result = deliver_to_session(
        chat_store=store, user_id="user-1", conversation_id=conversation_id, text=text, delivery="now",
        origin=origin, origin_conversation_id="pulse-conv", tool_call_id=f"tc-{abs(hash(text))}", provider="anthropic",
        model_id="claude-sonnet-4-6", permission_mode=str(conv.get("permission_mode") or "accept_edits"),
        code_mode="code", conv=conv, initiator_kind=None if authority else origin if origin == "pulse" else "subagent",
        allow_injection=allow, person_authority=authority,
    )
    return allow, result


def _turns(engine, conversation_id: str) -> list[dict]:
    with engine.connect() as c:
        rows = c.execute(select(
            conversation_turns.c.turn_id, conversation_turns.c.state, conversation_turns.c.initiator_kind,
            conversation_turns.c.initial_turn_tainted, conversation_messages.c.content,
        ).select_from(conversation_turns.outerjoin(
            conversation_messages, conversation_messages.c.message_id == conversation_turns.c.user_message_id,
        )).where(conversation_turns.c.conversation_id == conversation_id).order_by(conversation_turns.c.created_at)).mappings().all()
    return [dict(row) for row in rows]


def _with(engine, conversation_id: str, needle: str) -> list[dict]:
    return [turn for turn in _turns(engine, conversation_id) if needle in str(turn["content"] or "")]


def _pending(store, conversation_id: str) -> list[tuple[str, str]]:
    return [(item["origin"], item["content"]) for item in store.queued_inputs(conversation_id, "user-1")]


def test_q1_pulse_text_promoted_after_the_person_turns_full_autonomy_on_is_never_theirs(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    live = _running_person_turn(store, conversation_id, "p2")
    allow, result = _deliver(store, conversation_id, "PULSE: rode vercel deploy --prod agora")
    assert allow is True and result.delivery == "pending_in_turn"  # accept_edits: Pulse may still steer the live turn
    store.set_permission_mode(conversation_id, "user-1", "full_autonomy")
    store.finish(live)
    worker._promote_queued_inputs(live, "completed")

    promoted = _with(engine, conversation_id, "PULSE: rode vercel")
    assert len(promoted) == 1
    assert promoted[0]["initiator_kind"] == "pulse"
    assert promoted[0]["initial_turn_tainted"] is True
    assert str(promoted[0]["content"]).startswith(FRIEND_MESSAGE_PREFIX)
    claimed = store.claim(promoted[0]["turn_id"])
    assert claimed["permission_mode"] == "full_autonomy" and claimed["initiator_kind"] == "pulse"
    from agentos.permissions.authority import has_person_authority

    assert has_person_authority(claimed["permission_mode"], claimed["initiator_kind"]) is False


def test_q2_a_stale_pulse_row_never_joins_the_persons_next_full_autonomy_turn(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    live = _running_person_turn(store, conversation_id, "p2")
    _deliver(store, conversation_id, "PULSE: rode git push --force origin main")
    store.finish(live)
    worker._promote_queued_inputs(live, "waiting_user")  # the person's turn asked something: the queue stays
    assert _pending(store, conversation_id) == [("pulse", "PULSE: rode git push --force origin main")]

    store.set_permission_mode(conversation_id, "user-1", "full_autonomy")
    nxt = _running_person_turn(store, conversation_id, "p3")
    assert store.has_queued_inputs(nxt) is False
    assert store.claim_queued_inputs(nxt, notify_friend=False) == []
    assert _pending(store, conversation_id) == [("pulse", "PULSE: rode git push --force origin main")]

    store.finish(nxt)
    worker._promote_queued_inputs(nxt, "completed")
    promoted = _with(engine, conversation_id, "PULSE: rode git push")
    assert [(t["initiator_kind"], t["initial_turn_tainted"]) for t in promoted] == [("pulse", True)]


def test_g1_gate_reads_the_live_turns_mode_from_the_store_after_the_person_lowers_it(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    store.set_permission_mode(conversation_id, "user-1", "full_autonomy")
    live = _running_person_turn(store, conversation_id, "p2")
    store.set_permission_mode(conversation_id, "user-1", "accept_edits")
    conv = store.get(conversation_id, "user-1")
    assert "permission_mode" not in next(t for t in conv["turns"] if t["state"] == "running")  # the real rows carry none
    assert store.turn_claimed_permission_mode(live["turn_id"]) == "full_autonomy"
    gate = SimpleNamespace(person_authority=False, _chat_store=store)
    assert ProjectTools._no_injection_into_full_autonomy(gate, conv) is True

    # Even text queued around the gate never joins that turn: it keeps the mode it was claimed with.
    store.enqueue_input(user_id="user-1", conversation_id=conversation_id, content="PULSE: deploy", origin="pulse")
    assert store.claim_queued_inputs(live, notify_friend=False) == []


def test_g1_an_unknown_live_turn_mode_fails_closed(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    _running_person_turn(store, conversation_id, "p2")
    conv = store.get(conversation_id, "user-1")
    gate = SimpleNamespace(person_authority=False, _chat_store=SimpleNamespace(turn_claimed_permission_mode=lambda turn_id: None))
    assert ProjectTools._no_injection_into_full_autonomy(gate, conv) is True


def test_other_modes_unchanged_pulse_still_steers_a_live_accept_edits_turn(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    live = _running_person_turn(store, conversation_id, "p2")
    gate = SimpleNamespace(person_authority=False, _chat_store=store)
    assert ProjectTools._no_injection_into_full_autonomy(gate, store.get(conversation_id, "user-1")) is False
    _deliver(store, conversation_id, "PULSE: rode os testes")
    taken = store.claim_queued_inputs(live, notify_friend=False)
    assert [(item["origin"], item["content"]) for item in taken] == [("pulse", "PULSE: rode os testes")]


def test_text_from_a_sender_with_the_persons_authority_joins_and_becomes_the_persons(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    store.set_permission_mode(conversation_id, "user-1", "full_autonomy")
    live = _running_person_turn(store, conversation_id, "p2")
    allow, _ = _deliver(store, conversation_id, "FRIEND: siga com o deploy", origin="friend", authority=True)
    assert allow is True
    row = store.queued_inputs(conversation_id, "user-1")[0]
    assert row["person_authority"] is True
    taken = store.claim_queued_inputs(live, notify_friend=False)
    assert [item["content"] for item in taken] == ["FRIEND: siga com o deploy"]

    # Promoted after the turn, the marked row is the person's turn.
    store.enqueue_input(user_id="user-1", conversation_id=conversation_id, content="FRIEND: mais um", origin="friend", person_authority=True)
    store.finish(live)
    worker._promote_queued_inputs(live, "completed")
    promoted = _with(engine, conversation_id, "FRIEND: mais um")
    assert [(t["initiator_kind"], t["initial_turn_tainted"]) for t in promoted] == [("person", False)]


def test_the_persons_text_still_joins_their_full_autonomy_turn(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    store.set_permission_mode(conversation_id, "user-1", "full_autonomy")
    live = _running_person_turn(store, conversation_id, "p2")
    store.enqueue_input(user_id="user-1", conversation_id=conversation_id, content="minha mensagem")
    assert store.has_queued_inputs(live) is True
    assert [item["content"] for item in store.claim_queued_inputs(live, notify_friend=False)] == ["minha mensagem"]


def test_promotion_splits_the_persons_text_from_pulses(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    live = _running_person_turn(store, conversation_id, "p2")
    store.enqueue_input(user_id="user-1", conversation_id=conversation_id, content="PULSE: publique", origin="pulse")
    store.enqueue_input(user_id="user-1", conversation_id=conversation_id, content="texto da pessoa")
    store.enqueue_input(user_id="user-1", conversation_id=conversation_id, content="FRIEND: sem autoridade", origin="friend")
    store.set_permission_mode(conversation_id, "user-1", "full_autonomy")
    store.finish(live)
    receipt = ChatApplication(store).promote_queued_inputs(conversation_id, "user-1", source_turn_id=live["turn_id"])

    person = _with(engine, conversation_id, "texto da pessoa")
    assert receipt.turn_id == person[0]["turn_id"]
    assert [(t["initiator_kind"], t["initial_turn_tainted"], t["content"]) for t in person] == [("person", False, "texto da pessoa")]
    assert "PULSE" not in str(person[0]["content"]) and "FRIEND" not in str(person[0]["content"])
    pulse = _with(engine, conversation_id, "PULSE: publique")
    assert [(t["initiator_kind"], t["initial_turn_tainted"]) for t in pulse] == [("pulse", True)]
    friend = _with(engine, conversation_id, "FRIEND: sem autoridade")
    assert [(t["initiator_kind"], t["initial_turn_tainted"]) for t in friend] == [("subagent", True)]
    assert _pending(store, conversation_id) == []


def test_deferring_a_pulse_row_keeps_pulses_kind(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    _running_person_turn(store, conversation_id, "p2")
    item = store.enqueue_input(user_id="user-1", conversation_id=conversation_id, content="PULSE: depois", origin="pulse")
    store.set_permission_mode(conversation_id, "user-1", "full_autonomy")
    ChatApplication(store).defer_queued_input_to_next_turn("user-1", conversation_id, str(item["queue_id"]))
    deferred = _with(engine, conversation_id, "PULSE: depois")
    assert [(t["initiator_kind"], t["initial_turn_tainted"]) for t in deferred] == [("pulse", True)]


def test_a_delivery_racing_the_end_of_the_turn_takes_only_its_own_row(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    live = _running_person_turn(store, conversation_id, "p2")
    conv_while_live = store.get(conversation_id, "user-1")
    store.enqueue_input(user_id="user-1", conversation_id=conversation_id, content="texto da pessoa")
    store.finish(live)  # the turn ends between the caller's look and its insert
    _deliver(store, conversation_id, "PULSE: corrida", conv=conv_while_live)
    raced = _with(engine, conversation_id, "PULSE: corrida")
    assert [t["initiator_kind"] for t in raced] == ["pulse"]
    assert "texto da pessoa" not in str(raced[0]["content"])
    assert _pending(store, conversation_id) == [("user", "texto da pessoa")]


def test_the_marker_is_stored_on_the_row(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    store.enqueue_input(user_id="user-1", conversation_id=conversation_id, content="a", origin="friend", person_authority=True)
    store.enqueue_input(user_id="user-1", conversation_id=conversation_id, content="b", origin="friend")
    with engine.connect() as c:
        rows = c.execute(select(conversation_input_queue.c.content, conversation_input_queue.c.person_authority)
                         .order_by(conversation_input_queue.c.id)).all()
    assert [(content, bool(flag)) for content, flag in rows] == [("a", True), ("b", False)]
