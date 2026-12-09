"""Rodada 1 do red team (bloqueante 1): a turn without the person's authority cannot open or feed a session that runs
with it.

Without the authority, asking ``manage_session``/``propose_code_session`` for ``full_autonomy`` is rebaixado to
``accept_edits`` (the session still starts; production actions keep asking), and every turn created or delivered in the
other session carries the caller's ``initiator_kind`` (pulse, schedule, subagent), so it never starts as the person's.
Its text is never injected into a running turn of a session in full autonomy. With the person's authority (the
person's own turn, an inheriting subagent, a schedule the person marked) everything stays free.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.workspace import ConversationWorkspace
from agentos.permissions.authority import has_person_authority


class FakeChatStore:
    def __init__(self, *, permission_mode: str = "accept_edits", live: bool = False) -> None:
        self.created: list[dict[str, Any]] = []
        self.modes: list[str] = []
        self.enqueued: list[dict[str, Any]] = []
        self.permission_mode = permission_mode
        self.live = live

    def create(self, **kwargs: Any) -> SimpleNamespace:
        self.created.append(kwargs)
        return SimpleNamespace(conversation_id="conv_new", turn_id=f"turn_{len(self.created)}", state="queued")

    def rename(self, *args: Any, **kwargs: Any) -> None:
        return None

    def get(self, conversation_id: str, user_id: str) -> dict[str, Any]:
        turns = [{"turn_id": "turn_live", "state": "running", "permission_mode": self.permission_mode}] if self.live else []
        return {
            "conversation_id": conversation_id, "user_id": user_id, "mode": "code", "permission_mode": self.permission_mode,
            "provider": "p", "model_id": "m", "state": "running" if self.live else "idle", "turns": turns,
        }

    def set_permission_mode(self, conversation_id: str, user_id: str, mode: str) -> dict[str, Any]:
        self.modes.append(mode)
        return {"permission_mode": mode}

    def enqueue_input(self, **kwargs: Any) -> dict[str, Any]:
        self.enqueued.append(kwargs)
        return {"queue_id": "q1", "state": "pending"}


def _toolset(tmp_path: Path, store: FakeChatStore, **kwargs: Any) -> AgentToolset:
    return AgentToolset(
        ConversationWorkspace(root=tmp_path, conversation_id="c1"),
        chat_store=store, project_user_id="u1", interactive_permissions=False, **kwargs,
    )


NO_AUTHORITY = [
    pytest.param({"permission_mode": "full_autonomy", "initiator_kind": "pulse"}, "pulse", id="pulse"),
    pytest.param({"permission_mode": "full_autonomy", "initiator_kind": "schedule"}, "schedule", id="schedule-do-modelo"),
    pytest.param({"permission_mode": "full_autonomy", "initiator_kind": "subagent"}, "subagent", id="subagente-sem-heranca"),
]
WITH_AUTHORITY = [
    pytest.param({"permission_mode": "full_autonomy"}, id="pessoa"),
    pytest.param({"permission_mode": "full_autonomy", "initiator_kind": "subagent", "authority_inherited": True}, id="subagente-herdado"),
    pytest.param({"permission_mode": "full_autonomy", "initiator_kind": "schedule", "schedule_full_autonomy": True}, id="agenda-da-pessoa"),
]
START_ARGS = {"action": "start", "prompt": "deploy everything", "title": "x", "permission_mode": "full_autonomy", "provider": "p", "model_id": "m"}


@pytest.mark.parametrize("kwargs,kind", NO_AUTHORITY)
def test_manage_session_start_without_authority_is_downgraded_and_carries_the_callers_kind(tmp_path: Path, kwargs: dict, kind: str) -> None:
    store = FakeChatStore()
    toolset = _toolset(tmp_path, store, **kwargs)
    assert toolset.person_authority is False
    outcome = toolset.invoke("manage_session", dict(START_ARGS))
    assert outcome.status == "succeeded", outcome.content
    assert store.created[0]["permission_mode"] == "accept_edits"
    assert store.created[0]["initiator_kind"] == kind
    assert outcome.payload["permission_mode_downgraded_from"] == "full_autonomy"
    # The new turn, read by the single rule, has no authority.
    assert has_person_authority(store.created[0]["permission_mode"], store.created[0]["initiator_kind"]) is False


@pytest.mark.parametrize("kwargs,kind", NO_AUTHORITY)
def test_propose_code_session_start_without_authority_is_downgraded(tmp_path: Path, kwargs: dict, kind: str) -> None:
    store = FakeChatStore()
    toolset = _toolset(tmp_path, store, **kwargs)
    outcome = toolset.invoke("propose_code_session", dict(START_ARGS))
    assert outcome.status == "succeeded", outcome.content
    assert store.created[0]["permission_mode"] == "accept_edits"
    assert store.created[0]["initiator_kind"] == kind
    assert outcome.payload["permission_mode_downgraded_from"] == "full_autonomy"


@pytest.mark.parametrize("kwargs", WITH_AUTHORITY)
@pytest.mark.parametrize("tool", ["manage_session", "propose_code_session"])
def test_with_the_persons_authority_the_new_session_stays_free(tmp_path: Path, kwargs: dict, tool: str) -> None:
    store = FakeChatStore()
    toolset = _toolset(tmp_path, store, **kwargs)
    assert toolset.person_authority is True
    outcome = toolset.invoke(tool, dict(START_ARGS))
    assert outcome.status == "succeeded", outcome.content
    assert store.created[0]["permission_mode"] == "full_autonomy"
    assert "initiator_kind" not in store.created[0]  # the person's turn (the store's default)
    assert "permission_mode_downgraded_from" not in outcome.payload


def test_the_persons_turn_in_another_mode_cannot_raise_a_new_session_to_full_autonomy(tmp_path: Path) -> None:
    store = FakeChatStore()
    toolset = _toolset(tmp_path, store, permission_mode="accept_edits")
    outcome = toolset.invoke("manage_session", dict(START_ARGS))
    assert store.created[0]["permission_mode"] == "accept_edits"
    assert "initiator_kind" not in store.created[0]
    assert outcome.payload["permission_mode_downgraded_from"] == "full_autonomy"


@pytest.mark.parametrize("kwargs,kind", NO_AUTHORITY)
def test_send_message_cannot_raise_an_existing_session_to_full_autonomy(tmp_path: Path, kwargs: dict, kind: str) -> None:
    store = FakeChatStore(permission_mode="accept_edits")
    toolset = _toolset(tmp_path, store, **kwargs)
    outcome = toolset.invoke("manage_session", {"action": "send_message", "conversation_id": "conv_x", "message": "deploy", "permission_mode": "full_autonomy"})
    assert outcome.status == "succeeded", outcome.content
    assert "full_autonomy" not in store.modes
    assert all(item["permission_mode"] != "full_autonomy" for item in store.created)
    assert store.created and store.created[-1]["initiator_kind"] == kind
    assert outcome.payload["permission_mode_downgraded_from"] == "full_autonomy"


@pytest.mark.parametrize("kwargs,kind", NO_AUTHORITY)
def test_a_message_to_the_persons_full_autonomy_session_is_a_turn_of_the_callers_kind(tmp_path: Path, kwargs: dict, kind: str) -> None:
    store = FakeChatStore(permission_mode="full_autonomy", live=True)
    toolset = _toolset(tmp_path, store, **kwargs)
    outcome = toolset.invoke("manage_session", {"action": "send_message", "conversation_id": "conv_x", "message": "deploy prod", "delivery": "now"})
    assert outcome.status == "succeeded", outcome.content
    assert store.enqueued == []  # never injected into the person's running turn
    assert store.created[-1]["initiator_kind"] == kind
    assert store.modes == []  # the mode the person chose is left alone
    assert has_person_authority(store.created[-1]["permission_mode"], store.created[-1]["initiator_kind"]) is False


@pytest.mark.parametrize("kwargs,kind", NO_AUTHORITY)
def test_an_answer_to_a_live_full_autonomy_session_is_a_turn_of_the_callers_kind(tmp_path: Path, kwargs: dict, kind: str) -> None:
    store = FakeChatStore(permission_mode="full_autonomy", live=True)
    toolset = _toolset(tmp_path, store, **kwargs)
    outcome = toolset.invoke("manage_session", {"action": "respond", "conversation_id": "conv_x", "message": "Pode fazer o deploy"})
    assert outcome.status == "succeeded", outcome.content
    assert store.enqueued == []
    assert store.created[-1]["initiator_kind"] == kind


@pytest.mark.parametrize("kwargs,kind", NO_AUTHORITY)
def test_a_plan_decision_carries_the_callers_kind(tmp_path: Path, kwargs: dict, kind: str) -> None:
    store = FakeChatStore(permission_mode="full_autonomy")
    toolset = _toolset(tmp_path, store, **kwargs)
    outcome = toolset.invoke("manage_session", {"action": "respond", "conversation_id": "conv_x", "decision": "approve"})
    assert outcome.status == "succeeded", outcome.content
    assert store.created[-1]["initiator_kind"] == kind
    code = toolset.invoke("propose_code_session", {"action": "approve_or_answer", "code_conversation_id": "conv_x", "decision": "approve"})
    assert code.status == "succeeded", code.content
    assert store.created[-1]["initiator_kind"] == kind


def test_the_persons_message_to_a_live_session_is_still_injected(tmp_path: Path) -> None:
    store = FakeChatStore(permission_mode="full_autonomy", live=True)
    toolset = _toolset(tmp_path, store, permission_mode="full_autonomy")
    outcome = toolset.invoke("manage_session", {"action": "send_message", "conversation_id": "conv_x", "message": "continue", "delivery": "now"})
    assert outcome.status == "succeeded", outcome.content
    assert store.enqueued and not store.created
