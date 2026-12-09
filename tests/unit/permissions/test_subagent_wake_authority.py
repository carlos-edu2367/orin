"""Fase 2, avisos de subagente: the wake turn of a background subagent keeps the person's authority only when its
turn had it; the person's own text never joins an automatic turn (permissions/wake_origin.py)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.background_agents import BackgroundAgentEntry
from agentos.agentic.workspace import ConversationWorkspace
from agentos.api.schedule_routes import CreateScheduledChatRequest, UpdateScheduledChatRequest
from agentos.conversations.chat import ChatApplication
from agentos.permissions.wake_origin import clean_wake_origin, turn_acts_for_person
from agentos.persistence.postgres.schema import conversation_messages, conversation_turns, schedules
from agentos.scheduler.scheduled_chats import ScheduledChatInput, ScheduledChatService, ScheduledChatUpdate

from tests.unit.permissions.test_person_authority import _session, _setup


# -- the session's wakers: what they write ------------------------------------------------------------------------------

class _FakeScheduler:
    def __init__(self) -> None:
        self.requests: list[ScheduledChatInput] = []

    def create(self, user_id, request, *, idempotency_key):
        self.requests.append(request)
        return {"schedule_id": "s"}


def _entry(*, person_authority: bool) -> BackgroundAgentEntry:
    return BackgroundAgentEntry(
        agent_id="agent-1", conversation_id="c", name="worker", output_file="", status="completed",
        started_at=0.0, finished_at=1.0, summary="Relatório: pronto.", cancel=threading.Event(), future=None,
        person_authority=person_authority,
    )


def _wired(tmp_path: Path, **turn):
    session = _session(tmp_path, **turn)
    session.build_runtime()
    scheduler = _FakeScheduler()
    session._turn_scheduler = lambda: scheduler  # type: ignore[method-assign]
    return session, scheduler


def test_a_subagent_of_the_persons_full_autonomy_turn_wakes_with_the_authority(tmp_path: Path) -> None:
    session, scheduler = _wired(tmp_path, permission_mode="full_autonomy")
    session._subagent_waker("c")(_entry(person_authority=True))
    (request,) = scheduler.requests
    assert request.source == "subagent"
    assert request.wake_origin is not None
    assert request.wake_origin["kind"] == "subagent_finished"
    assert request.wake_origin["permission_mode"] == "full_autonomy"
    assert request.wake_origin["person_authority"] is True


@pytest.mark.parametrize(
    ("turn", "entry_authority"),
    [
        ({"permission_mode": "full_autonomy", "initiator_kind": "pulse"}, True),  # Pulse
        ({"permission_mode": "full_autonomy", "initiator_kind": "schedule", "scheduled_by_schedule_id": "s1"}, True),  # model schedule
        ({"permission_mode": "full_autonomy"}, False),  # a pipeline step / a subagent without the authority
        ({"permission_mode": "accept_edits"}, True),  # other modes: unchanged
        ({"permission_mode": "ask_permissions"}, True),
    ],
)
def test_every_other_wake_stays_restricted(tmp_path: Path, turn: dict, entry_authority: bool) -> None:
    session, scheduler = _wired(tmp_path, **turn)
    session._subagent_waker("c")(_entry(person_authority=entry_authority))
    (request,) = scheduler.requests
    assert request.source == "subagent"
    assert request.wake_origin is None


def test_a_background_subagent_has_the_authority_only_from_its_parent_and_never_as_a_pipeline_step(tmp_path: Path) -> None:
    session = _session(tmp_path, permission_mode="full_autonomy")
    parent = session.build_runtime().toolset
    caller = SimpleNamespace(toolset=parent)
    assert session._background_authority(caller, None) is True
    assert session._background_authority(caller, "run-1") is False
    pulse = _session(tmp_path, permission_mode="full_autonomy", initiator_kind="pulse")
    assert pulse._background_authority(SimpleNamespace(toolset=pulse.build_runtime().toolset), None) is False


def test_the_persons_message_to_a_finished_subagent_wakes_as_the_person(tmp_path: Path) -> None:
    session, scheduler = _wired(tmp_path, permission_mode="full_autonomy")
    waker = session._user_message_waker("c")
    waker("The user sent this to subagent worker: continue", "ctrl-1", "user")
    waker("Parent agent x sent this to subagent worker: continue", "ctrl-2", "parent")
    waker("legacy caller without a sender", "ctrl-3")
    person, parent, legacy = scheduler.requests
    assert person.wake_origin == {
        "kind": "person_message", "permission_mode": "full_autonomy", "person_authority": True, "push_authorized": False,
    }
    assert parent.wake_origin is None and legacy.wake_origin is None


def test_a_person_message_from_a_turn_without_authority_does_not_open_full_autonomy() -> None:
    cleaned = clean_wake_origin({"kind": "person_message", "permission_mode": "full_autonomy", "person_authority": False})
    assert cleaned is not None and cleaned["permission_mode"] == "accept_edits"
    assert clean_wake_origin({"kind": "subagent_finished", "permission_mode": "full_autonomy", "person_authority": False}) is None
    assert clean_wake_origin({"kind": "subagent_finished", "permission_mode": "accept_edits", "person_authority": True}) is None
    assert clean_wake_origin({"kind": "other", "permission_mode": "full_autonomy", "person_authority": True}) is None
    assert clean_wake_origin("full_autonomy") is None


# -- the worker: what the wake turn becomes ---------------------------------------------------------------------------

def _wake_turn(engine, store, conversation_id: str, wake_origin, *, edit: bool = False, key: str = "wake"):
    clock = {"now": datetime.now(UTC)}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])
    receipt = service.create("user-1", ScheduledChatInput(
        "Subagent worker finished:\nRelatório: pronto.", "anthropic", "claude-sonnet-4-6", "UTC", "once",
        fire_at=clock["now"] + timedelta(seconds=2), conversation_id=conversation_id, source="subagent",
        wake_origin=wake_origin,
    ), idempotency_key=key)
    if edit:
        service.update("user-1", receipt["schedule_id"], ScheduledChatUpdate(message="Edited text"))
    clock["now"] += timedelta(minutes=1)
    assert service.run_due(worker_id="w", due_before=clock["now"])
    with engine.connect() as connection:
        turn_id = connection.execute(select(conversation_turns.c.turn_id).where(
            conversation_turns.c.scheduled_by_schedule_id == receipt["schedule_id"],
        )).scalar_one()
    return store.claim(turn_id), receipt["schedule_id"]


_FULL = {"kind": "subagent_finished", "permission_mode": "full_autonomy", "person_authority": True}


def test_the_wake_of_the_persons_subagent_runs_in_full_autonomy_and_interactive(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    store.set_permission_mode(conversation_id, "user-1", "full_autonomy")  # still the person's mode when it wakes
    turn, _ = _wake_turn(engine, store, conversation_id, _FULL)
    hydrated = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(turn))
    assert hydrated["permission_mode"] == "full_autonomy"
    assert hydrated["interactive_permissions"] is True
    assert hydrated["wake_person_authority"] is True
    # It is still recorded as a schedule-started turn; its authority comes from the flag, not from a fake initiator.
    assert hydrated["initiator_kind"] == "schedule"
    assert turn_acts_for_person(hydrated) is True
    session = _session(tmp_path, **{key: hydrated[key] for key in (
        "permission_mode", "initiator_kind", "interactive_permissions", "wake_person_authority", "scheduled_by_schedule_id",
    )})
    toolset = session.build_runtime().toolset
    assert toolset.person_authority is True
    assert toolset._interactive_permissions is True
    # The report is data: the taint policy is the configured one (audit by default), as in the person's own turn.
    assert toolset._taint_policy != "enforce"


def test_a_wake_without_the_marker_stays_as_before(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    turn, _ = _wake_turn(engine, store, conversation_id, None)
    hydrated = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(turn))
    assert hydrated["permission_mode"] == "ask_permissions"
    assert hydrated["interactive_permissions"] is False
    assert not hydrated.get("wake_person_authority")
    assert turn_acts_for_person(hydrated) is False


def test_an_edited_wake_loses_the_marker(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    turn, schedule_id = _wake_turn(engine, store, conversation_id, _FULL, edit=True)
    with engine.connect() as connection:
        policies = connection.execute(select(schedules.c.policies).where(schedules.c.schedule_id == schedule_id)).scalar_one()
    assert "wake_origin" not in policies
    hydrated = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(turn))
    assert hydrated["permission_mode"] == "ask_permissions" and hydrated["interactive_permissions"] is False


def test_the_persons_message_wake_is_the_persons_turn(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    store.set_permission_mode(conversation_id, "user-1", "full_autonomy")
    turn, _ = _wake_turn(engine, store, conversation_id, {
        "kind": "person_message", "permission_mode": "full_autonomy", "person_authority": True,
    })
    hydrated = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(turn))
    assert hydrated["initiator_kind"] == "person"
    assert hydrated["permission_mode"] == "full_autonomy"
    assert hydrated["interactive_permissions"] is True
    assert turn_acts_for_person(hydrated) is True


def test_a_forged_turn_flag_is_stripped_by_the_hydration(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    turn, _ = _wake_turn(engine, store, conversation_id, None)
    hydrated = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(
        {**turn, "wake_person_authority": True, "wake_person_message": True, "initiator_kind": "person"},
    ))
    assert "wake_person_authority" not in hydrated and "wake_person_message" not in hydrated
    assert hydrated["initiator_kind"] == "schedule"
    assert hydrated["interactive_permissions"] is False


# -- forgery: the API and CronCreate cannot write the source or the marker ------------------------------------------------

@pytest.mark.parametrize("source", ["user", "cron", "wakeup", "monitor"])
def test_the_service_refuses_a_wake_origin_on_any_other_source(tmp_path: Path, monkeypatch, source: str) -> None:
    engine, _store, conversation_id, _worker = _setup(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="wake origin"):
        ScheduledChatService(engine).create("user-1", ScheduledChatInput(
            "x", "anthropic", "claude-sonnet-4-6", "UTC", "once", fire_at=datetime.now(UTC) + timedelta(hours=1),
            conversation_id=conversation_id, source=source, wake_origin=_FULL,
        ), idempotency_key=f"forge-{source}")


def test_the_service_refuses_an_invalid_wake_origin(tmp_path: Path, monkeypatch) -> None:
    engine, _store, conversation_id, _worker = _setup(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="wake origin"):
        ScheduledChatService(engine).create("user-1", ScheduledChatInput(
            "x", "anthropic", "claude-sonnet-4-6", "UTC", "once", fire_at=datetime.now(UTC) + timedelta(hours=1),
            conversation_id=conversation_id, source="subagent",
            wake_origin={"kind": "subagent_finished", "permission_mode": "full_autonomy", "person_authority": False},
        ), idempotency_key="forge-invalid")


_BASE_CREATE = {
    "message": "x", "selection": {"provider": "anthropic", "model_id": "m"}, "timezone": "UTC",
    "recurrence": {"kind": "once", "fire_at": "2030-01-01T00:00:00Z"},
}


@pytest.mark.parametrize("extra", [{"source": "subagent"}, {"wake_origin": _FULL}, {"policies": {"wake_origin": _FULL}}])
def test_the_public_routes_cannot_carry_the_source_or_the_marker(extra: dict) -> None:
    with pytest.raises(ValidationError):
        CreateScheduledChatRequest.model_validate({**_BASE_CREATE, **extra})
    with pytest.raises(ValidationError):
        UpdateScheduledChatRequest.model_validate(extra)


def test_cron_create_cannot_carry_the_source_or_the_marker(tmp_path: Path, monkeypatch) -> None:
    engine, _store, conversation_id, _worker = _setup(tmp_path, monkeypatch)
    toolset = AgentToolset(
        ConversationWorkspace(tmp_path, "c1"), conversation_id=conversation_id, scheduler=ScheduledChatService(engine),
        schedule_context={"user_id": "user-1", "provider": "anthropic", "model_id": "claude-sonnet-4-6", "timezone": "UTC"},
        public_tool_names=True,
    )
    forged = toolset.invoke("CronCreate", {
        "cron": "0 9 * * 1", "prompt": "deploy", "source": "subagent", "wake_origin": _FULL,
    })
    assert forged.status != "succeeded"
    made = toolset.invoke("CronCreate", {"cron": "0 9 * * 1", "prompt": "deploy"})
    assert made.status == "succeeded", made.content
    with engine.connect() as connection:
        row = connection.execute(select(schedules).where(
            schedules.c.schedule_id == made.data["tool_output"]["id"],
        )).mappings().one()
    assert row["rule"]["source"] == "cron"
    assert "wake_origin" not in dict(row["policies"] or {})


# -- BUG B: the person's text never joins an automatic turn -----------------------------------------------------------------

def test_the_persons_text_is_not_absorbed_by_an_automatic_turn(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    turn, _ = _wake_turn(engine, store, conversation_id, None)
    hydrated = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(turn))
    store.enqueue_input(user_id="user-1", conversation_id=conversation_id, content="faça o deploy agora")
    assert store.has_queued_inputs(hydrated) is False
    assert store.claim_queued_inputs(hydrated) == []
    # The text stays pending and becomes the person's own turn when the automatic one ends, even if it failed.
    worker._promote_queued_inputs(hydrated, "failed")
    with engine.connect() as connection:
        rows = connection.execute(
            select(conversation_turns.c.turn_id, conversation_turns.c.initiator_kind, conversation_turns.c.scheduled_by_schedule_id,
                   conversation_messages.c.content)
            .select_from(conversation_turns.join(
                conversation_messages, conversation_messages.c.message_id == conversation_turns.c.user_message_id,
            ))
            .where(conversation_turns.c.conversation_id == conversation_id, conversation_messages.c.content == "faça o deploy agora")
        ).mappings().all()
    assert len(rows) == 1
    assert (rows[0]["initiator_kind"] or "person") == "person"
    assert rows[0]["scheduled_by_schedule_id"] is None


def test_an_automatic_turn_still_takes_non_person_deliveries(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    turn, _ = _wake_turn(engine, store, conversation_id, None)
    hydrated = worker._hydrate_scheduled_turn(turn)
    store.enqueue_input(user_id="user-1", conversation_id=conversation_id, content="person text")
    store.enqueue_input(user_id="user-1", conversation_id=conversation_id, content="friend text", origin="friend")
    assert store.has_queued_inputs(hydrated) is True
    assert [item["content"] for item in store.claim_queued_inputs(hydrated, notify_friend=False)] == ["friend text"]
    assert [item["content"] for item in store.queued_inputs(conversation_id, "user-1")] == ["person text"]


@pytest.mark.parametrize("wake_origin", [_FULL, {"kind": "person_message", "permission_mode": "accept_edits"}])
def test_a_turn_that_acts_for_the_person_takes_the_persons_text(tmp_path: Path, monkeypatch, wake_origin) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    store.set_permission_mode(conversation_id, "user-1", "full_autonomy")
    turn, _ = _wake_turn(engine, store, conversation_id, wake_origin)
    hydrated = worker._hydrate_scheduled_turn(turn)
    store.enqueue_input(user_id="user-1", conversation_id=conversation_id, content="person text")
    assert [item["content"] for item in store.claim_queued_inputs(hydrated, notify_friend=False)] == ["person text"]


def test_the_persons_own_turn_still_takes_the_text(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, _worker = _setup(tmp_path, monkeypatch)
    receipt = store.create(
        user_id="user-1", message="go", provider="anthropic", model_id="claude-sonnet-4-6", idempotency_key="own",
        conversation_id=conversation_id,
    )
    turn = store.claim(receipt.turn_id)
    store.enqueue_input(user_id="user-1", conversation_id=conversation_id, content="more")
    assert store.has_queued_inputs(turn) is True
    assert ChatApplication(store).has_queued_inputs(turn) is True
    assert [item["content"] for item in store.claim_queued_inputs(turn, notify_friend=False)] == ["more"]


def test_a_person_turn_ending_waiting_user_still_leaves_the_queue_to_the_person(tmp_path: Path, monkeypatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    receipt = store.create(
        user_id="user-1", message="go", provider="anthropic", model_id="claude-sonnet-4-6", idempotency_key="own-wait",
        conversation_id=conversation_id,
    )
    turn = store.claim(receipt.turn_id)
    store.enqueue_input(user_id="user-1", conversation_id=conversation_id, content="later")
    worker._promote_queued_inputs(turn, "waiting_user")
    assert [item["content"] for item in store.queued_inputs(conversation_id, "user-1")] == ["later"]


def test_the_persons_message_wake_ending_waiting_user_also_leaves_the_queue(tmp_path: Path, monkeypatch) -> None:
    # The worker passes the claimed (raw) row to the promotion; it must still see that this wake is the person's.
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    turn, _ = _wake_turn(engine, store, conversation_id, {"kind": "person_message", "permission_mode": "accept_edits"})
    store.enqueue_input(user_id="user-1", conversation_id=conversation_id, content="later")
    worker._promote_queued_inputs(turn, "waiting_user")
    assert [item["content"] for item in store.queued_inputs(conversation_id, "user-1")] == ["later"]


def test_session_queue_watch_ignores_the_persons_text_in_an_automatic_turn(tmp_path: Path) -> None:
    class _Queue:
        def queued_inputs(self, conversation_id, user_id):
            return [{"queue_id": "q", "content": "x", "origin": "user"}]

        def claim_queued_inputs(self, turn, **kwargs):
            return []

    automatic = _session(tmp_path, permission_mode="full_autonomy", initiator_kind="schedule", scheduled_by_schedule_id="s1")
    automatic.store = _Queue()
    automatic.chat_store = None
    assert automatic._has_queued_user_input() is False
    person = _session(tmp_path, permission_mode="full_autonomy")
    person.store = _Queue()
    person.chat_store = None
    assert person._has_queued_user_input() is True


def test_the_origin_is_compared_case_insensitively(tmp_path: Path, monkeypatch) -> None:
    # The filter reads only the turn the worker hydrated; the row's spelling of its origin cannot slip past it.
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    turn, _ = _wake_turn(engine, store, conversation_id, None)
    hydrated = worker._hydrate_scheduled_turn(turn)
    store.enqueue_input(user_id="user-1", conversation_id=conversation_id, content="x", origin="USER")
    assert store.claim_queued_inputs(hydrated, notify_friend=False) == []
