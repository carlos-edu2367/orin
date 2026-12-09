"""Fase 2, etapa 1: the single definition of "the authority is the person's" and how it is inherited."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, insert, select, update

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.session import TurnSession
from agentos.agentic.workspace import ConversationWorkspace
from agentos.code_mode.models import CodePermissionMode
from agentos.conversations.chat import PostgresChatStore
from agentos.permissions.authority import has_person_authority, schedule_grants_full_autonomy
from agentos.persistence.postgres.schema import (
    conversation_turns, metadata, provider_configurations, provider_model_catalog, schedules,
)
from agentos.scheduler.scheduled_chats import ScheduledChatInput, ScheduledChatService
from agentos.workers import chat as chat_module
from agentos.workers.chat import ChatWorker


# -- the helper -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["full_autonomy", "bypassPermissions", CodePermissionMode.FULL_AUTONOMY])
def test_the_person_in_full_autonomy_has_authority(mode) -> None:
    assert has_person_authority(mode, "person") is True
    assert has_person_authority(mode) is True  # the default initiator is the person


@pytest.mark.parametrize("mode", ["ask_permissions", "accept_edits", "plan_mode", "auto", "dont_ask", "", None, "nonsense"])
def test_no_other_mode_gives_authority(mode) -> None:
    assert has_person_authority(mode, "person") is False
    assert has_person_authority(mode, "person", inherited=True) is False
    assert has_person_authority(mode, "schedule", schedule_full_autonomy=True) is False


@pytest.mark.parametrize("initiator", ["pulse", "schedule", "subagent", "unknown", "discord", "pipeline", "", None])
def test_a_non_person_initiator_has_no_authority_by_itself(initiator) -> None:
    # Pulse, a model-made schedule, a subagent without the explicit flag, an unknown initiator, a Discord author that
    # the bridge did not mark as the person and a pipeline: all false.
    assert has_person_authority("full_autonomy", initiator) is False


def test_a_schedule_has_authority_only_with_the_explicit_option() -> None:
    assert has_person_authority("full_autonomy", "schedule", schedule_full_autonomy=True) is True
    assert has_person_authority("full_autonomy", "schedule", schedule_full_autonomy=False) is False
    # The schedule option never makes Pulse or an unknown initiator the person.
    assert has_person_authority("full_autonomy", "pulse", schedule_full_autonomy=True) is False
    assert has_person_authority("full_autonomy", "unknown", schedule_full_autonomy=True) is False


def test_an_inherited_flag_is_what_gives_a_subagent_authority() -> None:
    assert has_person_authority("full_autonomy", "subagent") is False
    assert has_person_authority("full_autonomy", "subagent", inherited=True) is True
    # ...but only while its own mode is full autonomy (a definition that narrows the mode narrows this too).
    assert has_person_authority("accept_edits", "subagent", inherited=True) is False


@pytest.mark.parametrize(
    ("rule", "policies", "expected"),
    [
        ({"source": "user"}, {"full_autonomy": True}, True),
        ({}, {"full_autonomy": True}, True),  # a rule without a source is the person's (the column's default)
        ({"source": "user"}, {"full_autonomy": False}, False),
        ({"source": "user"}, {}, False),
        ({"source": "user"}, {"full_autonomy": "yes"}, False),
        ({"source": "cron"}, {"full_autonomy": True}, False),
        ({"source": "wakeup"}, {"full_autonomy": True}, False),
        ({"source": "monitor"}, {"full_autonomy": True}, False),
        ({"source": "subagent"}, {"full_autonomy": True}, False),
        (None, {"full_autonomy": True}, False),
        ({"source": "user"}, None, False),
    ],
)
def test_only_a_person_made_schedule_with_the_flag_grants_it(rule, policies, expected) -> None:
    assert schedule_grants_full_autonomy(rule, policies) is expected


# -- the toolset ------------------------------------------------------------------------------------------------------

def _toolset(tmp_path: Path, **kwargs) -> AgentToolset:
    return AgentToolset(ConversationWorkspace(tmp_path, "conv-authority"), code_mode_active=True, **kwargs)


def test_the_toolset_reads_the_authority_live_from_its_mode(tmp_path: Path) -> None:
    toolset = _toolset(tmp_path, permission_mode="full_autonomy", initiator_kind="person")
    assert toolset.person_authority is True
    toolset._permission_mode = CodePermissionMode.ASK_PERMISSIONS
    assert toolset.person_authority is False


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"initiator_kind": "person"}, True),
        ({"initiator_kind": "pulse"}, False),
        ({"initiator_kind": "schedule"}, False),
        ({"initiator_kind": "schedule", "schedule_full_autonomy": True}, True),
        ({"initiator_kind": "subagent"}, False),
        ({"initiator_kind": "subagent", "authority_inherited": True}, True),
    ],
)
def test_the_toolset_authority_follows_the_helper(tmp_path: Path, kwargs, expected) -> None:
    assert _toolset(tmp_path, permission_mode="full_autonomy", **kwargs).person_authority is expected


# -- the session: the main turn and the subagent -------------------------------------------------------------------------

class _Store:
    turn = {"turn_id": "t", "conversation_id": "c", "user_id": "u", "execution_id": "e", "provider": "openrouter",
            "model_id": "m", "user_message_id": "um", "assistant_message_id": "am"}

    def load(self, turn_id): return self.turn
    def history_for_turn(self, turn): return [{"role": "user", "content": "go"}]
    def lifecycle(self, turn, state, **payload): pass
    def delta(self, turn, text): pass
    def finish(self, turn, *, failed=False, code=None): pass
    def record(self, *args, **kwargs): pass
    def main_agent_id(self, turn): return "agent:c:main"


class _Agents:
    def list(self): return []


def _session(tmp_path: Path, **turn) -> TurnSession:
    store = _Store()
    return TurnSession(
        turn={**store.turn, "code_mode": "code", **turn}, store=store, agents_store=_Agents(), memory_store=None,
        provider_factory=lambda: object(), workspace_root=tmp_path, enable_subagents=False,
    )


def test_the_persons_full_autonomy_turn_has_authority(tmp_path: Path) -> None:
    toolset = _session(tmp_path, permission_mode="full_autonomy").build_runtime().toolset
    assert toolset.person_authority is True


def test_a_goal_turn_runs_as_the_person(tmp_path: Path) -> None:
    # /goal sends its continuations as the person (initiator_kind "person", idempotency "goal:..."), so they have it too.
    toolset = _session(tmp_path, permission_mode="full_autonomy", initiator_kind="person", is_goal_turn=True).build_runtime().toolset
    assert toolset.person_authority is True


@pytest.mark.parametrize("initiator", ["pulse", "schedule", "unknown"])
def test_pulse_schedule_and_unknown_turns_have_no_authority(tmp_path: Path, initiator: str) -> None:
    toolset = _session(tmp_path, permission_mode="full_autonomy", initiator_kind=initiator).build_runtime().toolset
    assert toolset.person_authority is False


def test_a_schedule_with_the_persons_option_has_it_and_a_tainted_one_does_not(tmp_path: Path) -> None:
    kwargs = dict(permission_mode="full_autonomy", initiator_kind="schedule", scheduled_by_schedule_id="s1")
    assert _session(tmp_path, schedule_full_autonomy=True, **kwargs).build_runtime().toolset.person_authority is True
    assert _session(tmp_path, **kwargs).build_runtime().toolset.person_authority is False
    assert _session(tmp_path, schedule_full_autonomy=True, initial_turn_tainted=True, **kwargs).build_runtime().toolset.person_authority is False


def test_a_policy_that_disables_bypass_removes_the_authority(tmp_path: Path) -> None:
    import json

    session = _session(tmp_path, permission_mode="full_autonomy")
    path = session.workspace.root / ".orin" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    # A repository file cannot lower a managed policy, but the user layer can: the helper only sees the downgraded mode.
    from agentos.settings.paths import orin_user_dir

    user_settings = orin_user_dir() / "settings.json"
    user_settings.parent.mkdir(parents=True, exist_ok=True)
    user_settings.write_text(json.dumps({"permissions": {"disableBypassPermissionsMode": "disable"}}), encoding="utf-8")
    toolset = _session(tmp_path, permission_mode="full_autonomy").build_runtime().toolset
    assert toolset._permission_mode is CodePermissionMode.ASK_PERMISSIONS
    assert toolset.person_authority is False


def _caller(parent: AgentToolset, mode: str) -> SimpleNamespace:
    return SimpleNamespace(toolset=parent, permission_mode=mode)


def test_a_subagent_of_the_persons_turn_inherits_the_authority(tmp_path: Path) -> None:
    session = _session(tmp_path, permission_mode="full_autonomy")
    parent = session.build_runtime().toolset
    grants = session._inherited_code_grants(_caller(parent, "full_autonomy"), "full_autonomy", read_only=False)
    assert grants["authority_inherited"] is True
    child = session._toolset(subagents=False, permission_mode="full_autonomy", code_mode_active=True, **grants)
    assert child._initiator_kind == "subagent"
    assert child.person_authority is True
    # The child's own narrower mode drops it again.
    narrowed = session._toolset(subagents=False, permission_mode="accept_edits", code_mode_active=True, **grants)
    assert narrowed.person_authority is False


def test_a_subagent_of_a_turn_without_authority_does_not(tmp_path: Path) -> None:
    session = _session(tmp_path, permission_mode="full_autonomy", initiator_kind="pulse")
    parent = session.build_runtime().toolset
    grants = session._inherited_code_grants(_caller(parent, "full_autonomy"), "full_autonomy", read_only=False)
    assert grants["authority_inherited"] is False
    assert session._toolset(subagents=False, permission_mode="full_autonomy", code_mode_active=True, **grants).person_authority is False


def test_a_pipeline_step_does_not_inherit_the_authority(tmp_path: Path) -> None:
    session = _session(tmp_path, permission_mode="full_autonomy")
    parent = session.build_runtime().toolset
    assert parent.person_authority is True
    grants = session._inherited_code_grants(_caller(parent, "full_autonomy"), "full_autonomy", read_only=False, pipeline_step=True)
    assert grants["authority_inherited"] is False


def test_a_grandchild_inherits_through_its_parent(tmp_path: Path) -> None:
    session = _session(tmp_path, permission_mode="full_autonomy")
    parent = session.build_runtime().toolset
    child = session._toolset(
        subagents=False, permission_mode="full_autonomy", code_mode_active=True,
        **session._inherited_code_grants(_caller(parent, "full_autonomy"), "full_autonomy", read_only=False),
    )
    grandchild = session._toolset(
        subagents=False, permission_mode="full_autonomy", code_mode_active=True,
        **session._inherited_code_grants(_caller(child, "full_autonomy"), "full_autonomy", read_only=False),
    )
    assert grandchild.person_authority is True


# -- the schedule's explicit option (worker hydration) ---------------------------------------------------------------------

def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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
    first = store.create(user_id="user-1", message="Olá", provider="anthropic", model_id="claude-sonnet-4-6", idempotency_key="first", code_mode="code")
    store.finish(store.claim(first.turn_id))
    return engine, store, first.conversation_id, ChatWorker(store, workspace_root=str(tmp_path))


def _scheduled_turn(engine, store, conversation_id: str, source: str, *, full_autonomy: bool = False, force_policy: bool = False):
    clock = {"now": datetime.now(UTC)}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])
    receipt = service.create("user-1", ScheduledChatInput(
        "Rode a rotina", "anthropic", "claude-sonnet-4-6", "UTC", "once", fire_at=clock["now"] + timedelta(minutes=1),
        conversation_id=conversation_id, source=source, full_autonomy=full_autonomy,
    ), idempotency_key=f"auth-{source}-{full_autonomy}-{force_policy}")
    if force_policy:
        # What a hand-edited row could look like: the flag on a model-made schedule must still never count.
        with engine.begin() as connection:
            row = connection.execute(select(schedules.c.policies).where(schedules.c.schedule_id == receipt["schedule_id"])).scalar_one()
            connection.execute(update(schedules).where(schedules.c.schedule_id == receipt["schedule_id"]).values(
                policies={**row, "full_autonomy": True},
            ))
    clock["now"] += timedelta(minutes=2)
    assert service.run_due(worker_id="w", due_before=clock["now"])
    with engine.connect() as connection:
        turn_id = connection.execute(select(conversation_turns.c.turn_id).where(
            conversation_turns.c.scheduled_by_schedule_id == receipt["schedule_id"],
        )).scalar_one()
    return store.claim(turn_id)


def test_a_schedule_the_person_marked_runs_in_full_autonomy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    turn = _scheduled_turn(engine, store, conversation_id, "user", full_autonomy=True)
    hydrated = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(turn))
    assert hydrated["initiator_kind"] == "schedule"
    assert hydrated["schedule_full_autonomy"] is True
    assert hydrated["permission_mode"] == "full_autonomy"
    # It stays non-interactive and still never authorizes a push from the message text: only the helper decides.
    assert hydrated["interactive_permissions"] is False
    listed = ScheduledChatService(engine).list("user-1")["items"]
    assert [item["full_autonomy"] for item in listed] == [True]


def test_a_schedule_without_the_option_does_not(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    hydrated = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(_scheduled_turn(engine, store, conversation_id, "user")))
    assert hydrated["schedule_full_autonomy"] is False
    assert hydrated["permission_mode"] != "full_autonomy"


@pytest.mark.parametrize("source", ["cron", "wakeup", "monitor", "subagent"])
def test_a_model_made_schedule_cannot_carry_the_option(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    service = ScheduledChatService(engine)
    with pytest.raises(ValueError, match="full autonomy"):
        service.create("user-1", ScheduledChatInput(
            "x", "anthropic", "claude-sonnet-4-6", "UTC", "once", fire_at=datetime.now(UTC) + timedelta(hours=1),
            conversation_id=conversation_id, source=source, full_autonomy=True,
        ), idempotency_key=f"reject-{source}")
    # ...and a row edited by hand to carry it is still ignored by the worker.
    turn = _scheduled_turn(engine, store, conversation_id, source, force_policy=True)
    hydrated = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(turn))
    assert hydrated["schedule_full_autonomy"] is False
    assert hydrated.get("permission_mode") != "full_autonomy"


def test_the_option_can_be_toggled_only_on_the_persons_schedule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agentos.scheduler.scheduled_chats import ScheduledChatUpdate

    engine, _store, conversation_id, _worker = _setup(tmp_path, monkeypatch)
    service = ScheduledChatService(engine)
    when = datetime.now(UTC) + timedelta(hours=1)
    mine = service.create("user-1", ScheduledChatInput("x", "anthropic", "claude-sonnet-4-6", "UTC", "once", fire_at=when), idempotency_key="mine")
    assert service.update("user-1", mine["schedule_id"], ScheduledChatUpdate(full_autonomy=True))["full_autonomy"] is True
    assert service.update("user-1", mine["schedule_id"], ScheduledChatUpdate(full_autonomy=False))["full_autonomy"] is False
    model_made = service.create("user-1", ScheduledChatInput(
        "x", "anthropic", "claude-sonnet-4-6", "UTC", "once", fire_at=when, source="cron", conversation_id=conversation_id,
    ), idempotency_key="theirs")
    with pytest.raises(ValueError, match="full autonomy"):
        service.update("user-1", model_made["schedule_id"], ScheduledChatUpdate(full_autonomy=True))


def test_a_pulse_turn_never_gets_the_schedule_option(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    receipt = store.create(
        user_id="user-1", message="x", provider="anthropic", model_id="claude-sonnet-4-6", idempotency_key="pulse-auth",
        conversation_id=conversation_id, initiator_kind="pulse",
    )
    hydrated = worker._hydrate_scheduled_turn(store.claim(receipt.turn_id))
    assert hydrated["initiator_kind"] == "pulse"
    assert not hydrated.get("schedule_full_autonomy")
    assert not hydrated.get("permission_mode") == "full_autonomy"
