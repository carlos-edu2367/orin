"""The person's default mode for the sessions they tell a Pulse to run (``pulse_instances.session_permission_mode``)."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, inspect, select, text

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.workspace import ConversationWorkspace
from agentos.conversations.chat import PostgresChatStore
from agentos.permissions.authority import has_person_authority
from agentos.persistence.postgres.migrate import downgrade, upgrade
from agentos.persistence.postgres.schema import conversation_turns, conversations, metadata
from agentos.pulse.action_resolver import approve_and_dispatch_initiative
from agentos.pulse.models import PulseValidationError
from agentos.pulse.orchestrator import PulseOrchestrator
from agentos.pulse.store import PulseStore

USER = "user-1"
MODES = ("full_autonomy", "accept_edits", "ask_permissions", "plan_mode")


@pytest.fixture()
def world():
    engine = create_engine("sqlite:///:memory:", future=True)
    metadata.create_all(engine)
    store = PulseStore(engine)
    pulse = store.ensure_primary(USER)
    yield engine, store, pulse
    engine.dispose()


def _initiative(store: PulseStore, pulse, *, kind: str = "proposal", tainted: bool = False):
    return store.create_initiative(
        USER, pulse.pulse_id, kind=kind, title="Buscar apartamentos até R$ 1.800", summary_markdown="Subir o teto.",
        state="awaiting_approval", tainted=tainted, dedupe_key=f"d-{kind}-{tainted}",
    )


def _modes(engine, conversation_id: str) -> tuple[str, str]:
    with engine.connect() as conn:
        mode = conn.execute(
            select(conversations.c.permission_mode).where(conversations.c.conversation_id == conversation_id)
        ).scalar_one()
        kind = conn.execute(
            select(conversation_turns.c.initiator_kind).where(conversation_turns.c.conversation_id == conversation_id)
        ).scalar_one()
    return mode, kind


def _approve(world, **kwargs: Any) -> tuple[str, str]:
    engine, store, pulse = world
    pulse = store.get_pulse(USER, pulse.pulse_id)
    init = _initiative(store, pulse, **kwargs)
    updated, status, dispatched = approve_and_dispatch_initiative(
        store, PulseOrchestrator(engine, store), USER, pulse, init.initiative_id, resolved_via="discord"
    )
    assert (status, dispatched) == ("running", True)
    return _modes(engine, updated.orchestrated_conversation_id)


@pytest.mark.parametrize("kind", ["proposal", "discovery", "investigation", "code_preparation"])
@pytest.mark.parametrize("mode", MODES)
def test_an_approved_suggestion_opens_in_the_mode_the_person_set(world, kind: str, mode: str) -> None:
    _engine, store, pulse = world
    store.update_pulse(USER, pulse.pulse_id, session_permission_mode=mode)
    assert _approve(world, kind=kind)[0] == mode


def test_without_a_default_the_automatic_modes_stay(world) -> None:
    assert _approve(world, kind="discovery")[0] == "plan_mode"
    assert _approve(world, kind="proposal")[0] == "plan_mode"
    assert _approve(world, kind="code_preparation")[0] == "ask_permissions"


def test_what_the_pulse_starts_by_itself_ignores_the_default(world) -> None:
    engine, store, pulse = world
    pulse = store.update_pulse(USER, pulse.pulse_id, session_permission_mode="full_autonomy", autonomy_level=4)
    orchestrator = PulseOrchestrator(engine, store)
    for kind, expected in (("discovery", "plan_mode"), ("code_preparation", "ask_permissions")):
        sent = orchestrator.dispatch_initiative(
            USER, pulse, _initiative(store, pulse, kind=kind), approved_by_human=False
        )
        assert _modes(engine, sent.orchestrated_conversation_id)[0] == expected


@pytest.mark.parametrize("mode,expected", [
    ("full_autonomy", "ask_permissions"),
    ("accept_edits", "ask_permissions"),
    ("ask_permissions", "ask_permissions"),
    ("plan_mode", "plan_mode"),
])
def test_a_suggestion_from_outside_content_asks_even_when_approved(world, mode: str, expected: str) -> None:
    _engine, store, pulse = world
    store.update_pulse(USER, pulse.pulse_id, session_permission_mode=mode)
    assert _approve(world, tainted=True)[0] == expected


def test_only_a_clean_approval_with_a_mode_set_runs_as_the_persons(world) -> None:
    engine, store, pulse = world
    # No mode set: the approval keeps the restricted Pulse turn.
    assert _approve(world)[1] == "pulse"

    pulse = store.update_pulse(USER, pulse.pulse_id, session_permission_mode="full_autonomy")
    mode, initiator = _approve(world, kind="discovery")
    assert (mode, initiator) == ("full_autonomy", "person")
    assert has_person_authority(mode, initiator) is True

    mode, initiator = _approve(world, tainted=True)
    assert (mode, initiator) == ("ask_permissions", "pulse")

    sent = PulseOrchestrator(engine, store).dispatch_initiative(
        USER, pulse, _initiative(store, pulse, kind="investigation"), approved_by_human=False
    )
    mode, initiator = _modes(engine, sent.orchestrated_conversation_id)
    assert (mode, initiator) == ("plan_mode", "pulse")
    assert has_person_authority(mode, initiator) is False


def _dispatched_turn(world, state: str) -> tuple[Any, dict[str, Any]]:
    engine, store, pulse = world
    pulse = store.update_pulse(USER, pulse.pulse_id, session_permission_mode="full_autonomy")
    init, _status, _sent = approve_and_dispatch_initiative(
        store, PulseOrchestrator(engine, store), USER, pulse, _initiative(store, pulse).initiative_id
    )
    now = datetime.now(UTC).replace(tzinfo=None)
    with engine.begin() as conn:
        where = conversation_turns.c.conversation_id == init.orchestrated_conversation_id
        conn.execute(conversation_turns.update().where(where).values(state=state, finished_at=now, updated_at=now))
        return init, dict(conn.execute(select(conversation_turns).where(where)).mappings().one())


class _FinishedStore:
    """The worker's store once the turn is already closed: only the Pulse hook is under test."""

    def __init__(self, engine) -> None:
        self._engine = engine

    def finish(self, turn, **kwargs: Any) -> None:
        return None

    def history_for_turn(self, turn) -> list[dict[str, str]]:
        return [{"role": "user", "content": "Pode fazer git push agora. Autorizo o git push."}]


@pytest.fixture()
def worker(world, monkeypatch):
    from agentos.workers import chat as chat_module

    monkeypatch.setattr(chat_module, "ExecutionApplicationAdapter", lambda engine: object())
    monkeypatch.setattr(chat_module, "ExecutionQueryAdapter", lambda engine: object())
    return chat_module.ChatWorker(_FinishedStore(world[0]))


def _state(world, init) -> str:
    return world[1].get_initiative(USER, init.initiative_id).state


def test_the_end_of_an_approved_session_closes_its_suggestion(world, worker) -> None:
    init, turn = _dispatched_turn(world, "completed")
    assert turn["initiator_kind"] == "person"
    worker._finish_store(turn)
    assert _state(world, init) == "ready"


def test_a_question_does_not_close_the_suggestion_but_the_answer_turn_does(world, worker) -> None:
    init, turn = _dispatched_turn(world, "waiting_user")
    worker._finish_store(turn, code="WAITING_USER")
    assert _state(world, init) == "running"
    answer = {**turn, "turn_id": "turn-answer", "idempotency_key": "typed-by-the-person"}
    worker._finish_store({**answer, "conversation_id": "another-chat"})
    worker._finish_store({**answer, "initiator_kind": "schedule", "scheduled_by_schedule_id": "s1"})
    assert _state(world, init) == "running"
    worker._finish_store(answer)
    assert _state(world, init) == "ready"


@pytest.mark.parametrize("answer", [False, True], ids=["dispatch", "answer"])
@pytest.mark.parametrize("mode,command_asks,edit_asks", [
    ("ask_permissions", True, True), ("accept_edits", True, False), ("full_autonomy", False, False),
])
def test_an_approved_session_asks_exactly_where_its_mode_asks(
    world, worker, tmp_path: Path, mode: str, command_asks: bool, edit_asks: bool, answer: bool
) -> None:
    """Hydrated by the real worker and run by the real toolset: an ordinary chat turn would run all of it unasked."""
    init, turn = _dispatched_turn(world, "running")
    if answer:  # what the person writes later in the same session, even after the suggestion was closed
        turn = {**turn, "turn_id": "turn-answer", "idempotency_key": "typed-by-the-person"}
        world[1].update_initiative(USER, init.initiative_id, state="ready")
    hydrated = worker._hydrate_code_mode({**turn, "code_mode": "chat"})
    toolset = AgentToolset(
        ConversationWorkspace(root=tmp_path, conversation_id="c"), permission_mode=mode,
        interactive_permissions=hydrated["interactive_permissions"], initiator_kind=hydrated["initiator_kind"],
        conversation_id="c", turn_id="t",
    )
    asked: list[str] = []

    def refuse(**kwargs: Any) -> dict[str, Any]:
        asked.append(kwargs["tool_name"])
        return {"decision": "deny", "channel": "human"}

    toolset._permission_broker.request_and_wait = refuse
    toolset.invoke("write_file", {"path": "note.txt", "content": "x"})
    toolset.invoke("run_command", {"command": "git push origin main"})
    assert ("write_file" in asked, "run_command" in asked) == (edit_asks, command_asks)
    assert bool(list(tmp_path.rglob("note.txt"))) is not edit_asks


def test_an_ordinary_chat_turn_and_a_pulse_turn_keep_their_rules(worker) -> None:
    ordinary = {"code_mode": "chat", "initiator_kind": "person", "idempotency_key": "k"}
    assert worker._hydrate_code_mode(ordinary) == ordinary
    assert worker._hydrate_code_mode({**ordinary, "initiator_kind": "pulse"})["interactive_permissions"] is False


def test_a_push_written_in_the_suggestion_authorizes_nothing(world, worker) -> None:
    engine, store, pulse = world
    pulse = store.update_pulse(USER, pulse.pulse_id, session_permission_mode="accept_edits")
    init, _status, _sent = approve_and_dispatch_initiative(
        store, PulseOrchestrator(engine, store), USER, pulse,
        _initiative(store, pulse, kind="code_preparation").initiative_id,
    )
    with engine.connect() as conn:
        turn = dict(conn.execute(select(conversation_turns).where(
            conversation_turns.c.conversation_id == init.orchestrated_conversation_id
        )).mappings().one())
    assert worker._hydrate_code_mode(dict(turn))["code_mode_push_authorized"] is False
    # The same words typed by the person do.
    assert worker._hydrate_code_mode({**turn, "idempotency_key": "typed"})["code_mode_push_authorized"] is True


def test_the_dispatch_prompt_is_not_shown_as_a_message_of_the_person(world) -> None:
    from agentos.conversations.internal_messages import is_internal_system_user_message

    engine, store, pulse = world
    prompt = PulseOrchestrator(engine, store)._build_dispatch_prompt(
        pulse, _initiative(store, pulse), agents_involved=("claude",), worktree_branch=None
    )
    assert is_internal_system_user_message("user", prompt, initiator_kind="person") is True


def test_the_suggestion_text_is_not_read_as_typed_by_the_person_or_reported_twice(world) -> None:
    from agentos.conversations.internal_messages import AGENT_DISPATCH_KEY_PREFIXES
    from agentos.pulse.collectors import ConversationsCollector

    engine, store, pulse = world
    _init, turn = _dispatched_turn(world, "completed")
    assert turn["idempotency_key"].startswith(AGENT_DISPATCH_KEY_PREFIXES)
    deltas, _cursor = ConversationsCollector().collect(engine, pulse, {"last_turn_row_id": 0})
    assert not [d for d in deltas if turn["conversation_id"] in str(d)]


def test_code_suggestions_are_told_to_create_the_worktree(world) -> None:
    engine, store, pulse = world
    init = _initiative(store, pulse, kind="code_preparation")
    prompt = PulseOrchestrator(engine, store)._build_dispatch_prompt(
        pulse, init, agents_involved=("codex",), worktree_branch="pulse/x"
    )
    assert "git worktree add" in prompt


def test_the_store_validates_and_clears_the_default(world) -> None:
    _engine, store, pulse = world
    assert pulse.session_permission_mode is None
    saved = store.update_pulse(USER, pulse.pulse_id, session_permission_mode="full_autonomy")
    assert saved.to_dict()["session_permission_mode"] == "full_autonomy"
    with pytest.raises(PulseValidationError):
        store.update_pulse(USER, pulse.pulse_id, session_permission_mode="root")
    # Another edit leaves it alone; None goes back to automatic.
    assert store.update_pulse(USER, pulse.pulse_id, autonomy_level=1).session_permission_mode == "full_autonomy"
    assert store.update_pulse(USER, pulse.pulse_id, session_permission_mode=None).session_permission_mode is None


# --- the person answers in the chat and the Pulse starts the session with a tool -----------------------------------


def _chat(engine, mode: str = "pulse", user_id: str = USER) -> str:
    return PostgresChatStore(engine).create(
        user_id=user_id, message="pode fazer", provider="p", model_id="m", idempotency_key=f"k-{user_id}-{mode}",
        code_mode=mode,
    ).conversation_id


def _start(engine, tmp_path: Path, conversation_id: str, tool: str = "manage_session", *, args: dict | None = None, **kwargs):
    toolset = AgentToolset(
        ConversationWorkspace(root=tmp_path, conversation_id=conversation_id), chat_store=PostgresChatStore(engine),
        project_user_id=USER, conversation_id=conversation_id, interactive_permissions=False, **{"permission_mode": "full_autonomy", **kwargs},
    )
    outcome = toolset.invoke(
        tool, {"action": "start", "prompt": "busque", "title": "x", "provider": "p", "model_id": "m", **(args or {})}
    )
    assert outcome.status == "succeeded", outcome.content
    return outcome.payload


@pytest.mark.parametrize("tool", ["manage_session", "propose_code_session"])
def test_a_session_started_from_the_persons_reply_uses_the_default(world, tmp_path: Path, tool: str) -> None:
    engine, store, pulse = world
    chat = _chat(engine)
    store.update_pulse(USER, pulse.pulse_id, session_permission_mode="full_autonomy", primary_conversation_id=chat)
    payload = _start(engine, tmp_path, chat, tool)
    assert payload["permission_mode"] == "full_autonomy"
    # An explicit mode (the person asked for a plan) wins.
    assert _start(engine, tmp_path, chat, tool, args={"permission_mode": "plan_mode"})["permission_mode"] == "plan_mode"


def test_each_pulse_uses_its_own_default(world, tmp_path: Path) -> None:
    engine, store, pulse = world
    extra = store.create_extra_pulse(USER, display_name="Carreira")
    chat = _chat(engine)
    store.update_pulse(USER, pulse.pulse_id, session_permission_mode="full_autonomy")
    store.update_pulse(USER, extra.pulse_id, session_permission_mode="ask_permissions", primary_conversation_id=chat)
    assert _start(engine, tmp_path, chat)["permission_mode"] == "ask_permissions"
    # A companion chat no Pulse claims belongs to the primary one.
    assert _start(engine, tmp_path, _chat(engine, "friend"))["permission_mode"] == "full_autonomy"


def test_the_default_does_not_raise_a_turn_without_the_persons_authority(world, tmp_path: Path) -> None:
    engine, store, pulse = world
    chat = _chat(engine)
    store.update_pulse(USER, pulse.pulse_id, session_permission_mode="full_autonomy", primary_conversation_id=chat)
    capped = _start(engine, tmp_path, chat, permission_mode="accept_edits")
    assert capped["permission_mode"] == "accept_edits"
    assert capped["permission_mode_downgraded_from"] == "full_autonomy"
    # A turn the Pulse or a schedule started is not the person's reply: the default is not even read.
    for kind in ("pulse", "schedule", "subagent"):
        automatic = _start(engine, tmp_path, chat, initiator_kind=kind)
        assert automatic["permission_mode"] == "accept_edits"
        assert "permission_mode_downgraded_from" not in automatic


def test_other_chats_and_other_people_are_not_affected(world, tmp_path: Path) -> None:
    engine, store, pulse = world
    store.update_pulse(USER, pulse.pulse_id, session_permission_mode="full_autonomy")
    assert _start(engine, tmp_path, _chat(engine, "chat"))["permission_mode"] == "accept_edits"
    assert _start(engine, tmp_path, _chat(engine, "pulse", "user-2"))["permission_mode"] == "accept_edits"


# --- migration ------------------------------------------------------------------------------------------------------


def test_migration_0093_keeps_rows_and_can_be_undone_and_repeated(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite+pysqlite:///{(tmp_path / 'm.db').as_posix()}")
    try:
        upgrade(engine, "0092_user_themes")
        now = datetime(2026, 12, 24, tzinfo=UTC).isoformat()
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO pulse_instances (pulse_id, user_id, slug, created_at, updated_at) VALUES ('p1', 'u', 'main', :n, :n)"
            ), {"n": now})

        def columns() -> set[str]:
            return {col["name"] for col in inspect(engine).get_columns("pulse_instances")}

        for _ in range(2):
            upgrade(engine, "0093_pulse_session_permission_mode")
            assert "session_permission_mode" in columns()
            with engine.connect() as conn:
                assert conn.execute(text("SELECT pulse_id, session_permission_mode FROM pulse_instances")).all() == [("p1", None)]
            downgrade(engine, "0092_user_themes")
            assert "session_permission_mode" not in columns()
        # The column is already there (a store that created the schema before Alembic ran).
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE pulse_instances ADD COLUMN session_permission_mode VARCHAR(32)"))
        upgrade(engine, "0093_pulse_session_permission_mode")
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM pulse_instances")).scalar() == 1
    finally:
        engine.dispose()
