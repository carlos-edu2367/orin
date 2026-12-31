"""Regression tests for multi-wave background subagent wakes in full_autonomy conversations.

Wave 1 carries ``wake_person_authority=True`` (one generation only). Wave 2, Wave 3, ... keep
``permission_mode="full_autonomy"`` for ordinary tools (edits, writes, shell, non-destructive MCP,
and child subagents) while keeping ``person_authority=False`` so high-impact gates remain enforced.
Lowering the conversation mode, linking Orin PC, Pulse, pipeline steps, CronCreate, edited schedules,
and forged turn flags never gain this autonomy.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import select, update

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.background_agents import BackgroundAgentEntry
from agentos.agentic.provider_stream import NormalizedStreamItem, StreamKind
from agentos.agentic.session import TurnSession
from agentos.api.schedule_routes import CreateScheduledChatRequest, UpdateScheduledChatRequest
from agentos.code_mode.models import CodePermissionMode
from agentos.permissions.outcomes import PermissionOutcomeCode
from agentos.permissions.wake_origin import is_subagent_session_autonomy_wake, turn_acts_for_person
from agentos.persistence.postgres.schema import conversation_turns, conversations, schedules
from agentos.scheduler.scheduled_chats import ScheduledChatInput, ScheduledChatService, ScheduledChatUpdate

from tests.unit.permissions.test_person_authority import _session, _setup
from tests.unit.permissions.test_scheduled_full_autonomy_and_taint import _playwright_provider
from tests.unit.permissions.test_subagent_wake_authority import _FULL, _wired


def _bg_entry(
    *,
    agent_id: str = "agent-wave",
    person_authority: bool = False,
    session_full_autonomy: bool = False,
) -> BackgroundAgentEntry:
    return BackgroundAgentEntry(
        agent_id=agent_id,
        conversation_id="c",
        name="worker",
        output_file="",
        status="completed",
        started_at=0.0,
        finished_at=1.0,
        summary="Report: done.",
        cancel=threading.Event(),
        future=None,
        person_authority=person_authority,
        session_full_autonomy=session_full_autonomy,
    )


def _fire_request(engine, store, request: ScheduledChatInput, *, key: str, edit: bool = False):
    clock = {"now": datetime.now(UTC)}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])
    receipt = service.create("user-1", request, idempotency_key=key)
    if edit:
        service.update("user-1", receipt["schedule_id"], ScheduledChatUpdate(message="Edited wake text"))
    clock["now"] += timedelta(minutes=1)
    assert service.run_due(worker_id="w", due_before=clock["now"])
    with engine.connect() as conn:
        turn_id = conn.execute(
            select(conversation_turns.c.turn_id).where(
                conversation_turns.c.scheduled_by_schedule_id == receipt["schedule_id"],
            )
        ).scalar_one()
    return store.claim(turn_id), str(receipt["schedule_id"])


def _hydrated_session_kwargs(hydrated: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "permission_mode",
        "code_mode_permission_mode",
        "code_mode_autonomy",
        "initiator_kind",
        "interactive_permissions",
        "wake_person_authority",
        "subagent_session_full_autonomy",
        "schedule_session_full_autonomy",
        "scheduled_by_schedule_id",
        "scheduled_source",
        "initial_turn_tainted",
        "code_mode_push_authorized",
        "code_mode_permits_pr",
    )
    return {key: hydrated[key] for key in keys if key in hydrated}


def _make_session_with_subagents(
    tmp_path: Path,
    hydrated: dict[str, Any],
    *,
    mcp_provider: Any = None,
) -> TurnSession:
    class _DoneProvider:
        def stream(self, _request):
            return iter([
                NormalizedStreamItem(StreamKind.TEXT, 1, text="child done"),
                NormalizedStreamItem(StreamKind.FINISH, 2, finish_reason="stop"),
            ])

    session = _session(
        tmp_path,
        user_id="user-1",
        provider="anthropic",
        model_id="claude-sonnet-4-6",
        **_hydrated_session_kwargs(hydrated),
    )
    session.enable_subagents = True
    session.mcp_provider = mcp_provider
    session.provider_factory = lambda: _DoneProvider()
    return session


def test_wave1_wave2_and_wave3_preserve_full_autonomy_for_ordinary_tools_and_child_subagents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    store.set_permission_mode(conversation_id, "user-1", "full_autonomy")

    # -- Wave 0 (person turn in full_autonomy) -> launches background subagent #1 --
    wave0, sched0 = _wired(
        tmp_path,
        user_id="user-1",
        provider="anthropic",
        model_id="claude-sonnet-4-6",
        conversation_id=conversation_id,
        permission_mode="full_autonomy",
    )
    wave0_caller = SimpleNamespace(toolset=wave0.toolset, permission_mode="full_autonomy")
    assert wave0._background_authority(wave0_caller, None) is True
    assert wave0._background_session_full_autonomy(wave0_caller, None) is True
    wave0._subagent_waker(conversation_id)(
        _bg_entry(agent_id="wave-1-sub", person_authority=True, session_full_autonomy=True)
    )
    (req1,) = sched0.requests
    assert req1.wake_origin is not None
    assert req1.wake_origin["kind"] == "subagent_finished"
    assert req1.wake_origin["person_authority"] is True
    assert req1.subagent_session_full_autonomy is False

    # -- Wave 1 (1st wake generation) keeps wake_person_authority=True and full_autonomy --
    turn1, _ = _fire_request(engine, store, req1, key="wave-1")
    hydrated1 = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(turn1))
    assert hydrated1["wake_person_authority"] is True
    assert hydrated1["permission_mode"] == "full_autonomy"
    assert hydrated1["interactive_permissions"] is True
    assert turn_acts_for_person(hydrated1) is True
    store.finish(turn1)

    # Wave 1 launches background subagent #2.
    wave1, sched1 = _wired(
        tmp_path,
        user_id="user-1",
        provider="anthropic",
        model_id="claude-sonnet-4-6",
        conversation_id=conversation_id,
        **_hydrated_session_kwargs(hydrated1),
    )
    wave1_caller = SimpleNamespace(toolset=wave1.toolset, permission_mode="full_autonomy")
    assert wave1.toolset.person_authority is True
    assert wave1._background_authority(wave1_caller, None) is True
    assert wave1._background_session_full_autonomy(wave1_caller, None) is True
    wave1._subagent_waker(conversation_id)(
        _bg_entry(agent_id="wave-2-sub", person_authority=True, session_full_autonomy=True)
    )
    (req2,) = sched1.requests
    # One-generation rule still holds: wake_origin is None, while session autonomy carries over.
    assert req2.wake_origin is None
    assert req2.subagent_session_full_autonomy is True

    # -- Wave 2 (2nd wake generation) keeps full_autonomy for ordinary tools without person_authority --
    turn2, _ = _fire_request(engine, store, req2, key="wave-2")
    hydrated2 = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(turn2))
    assert hydrated2.get("wake_person_authority") is not True
    assert hydrated2["subagent_session_full_autonomy"] is True
    assert hydrated2["schedule_session_full_autonomy"] is True
    assert hydrated2["permission_mode"] == "full_autonomy"
    assert hydrated2["interactive_permissions"] is False
    assert hydrated2["initial_turn_tainted"] is True
    assert turn_acts_for_person(hydrated2) is False
    assert is_subagent_session_autonomy_wake(hydrated2) is True
    store.finish(turn2)

    mcp_calls: list[tuple[str, dict[str, Any]]] = []
    dest_calls: list[tuple[str, dict[str, Any]]] = []
    wave2 = _make_session_with_subagents(
        tmp_path, hydrated2, mcp_provider=_playwright_provider(mcp_calls, destructive=False)
    )
    rt2 = wave2.build_runtime()
    ts2 = rt2.toolset
    assert ts2._permission_mode is CodePermissionMode.FULL_AUTONOMY
    assert ts2.person_authority is False
    assert ts2._turn_tainted is True
    assert ts2._taint_policy == "audit"

    # Ordinary tools work cleanly on Wave 2 without falling back to ask_permissions.
    w_out = ts2.invoke("write_file", {"path": "wave2.txt", "content": "hello\n"})
    assert w_out.status == "succeeded", w_out.content
    assert ts2.invoke("read_file", {"path": "wave2.txt"}).status == "succeeded"
    e_out = ts2.invoke("edit_file", {"path": "wave2.txt", "old_text": "hello", "new_text": "wave2-ok"})
    assert e_out.status == "succeeded", e_out.content
    cmd_out = ts2.invoke("run_command", {"command": "echo wave2-cmd"})
    assert cmd_out.status == "succeeded", cmd_out.content
    assert "wave2-cmd" in (cmd_out.content or "")

    # High-impact gates remain enforced because person_authority is False.
    prod_out = ts2.invoke("run_command", {"command": "vercel --prod"})
    assert prod_out.status == "failed"
    assert prod_out.error_code == PermissionOutcomeCode.PERMISSION_DENIED_NON_INTERACTIVE.value

    wave2_dest = _make_session_with_subagents(
        tmp_path, hydrated2, mcp_provider=_playwright_provider(dest_calls, destructive=True)
    ).build_runtime().toolset
    dest_out = wave2_dest.invoke("mcp__playwright__browser_tabs", {"action": "close"})
    assert dest_out.status == "failed"
    assert dest_out.error_code == PermissionOutcomeCode.PERMISSION_DENIED_NON_INTERACTIVE.value
    assert dest_calls == []

    # Child subagent launched during Wave 2 also gets full_autonomy + audit taint and can edit/write/run commands.
    seen_child: list[AgentToolset] = []
    orig_toolset = wave2._toolset

    def _capture_child(*args, **kwargs):
        ts = orig_toolset(*args, **kwargs)
        if not kwargs.get("main_agent"):
            seen_child.append(ts)
        return ts

    wave2._toolset = _capture_child  # type: ignore[method-assign]
    sub_out = wave2._run_subagent("general-purpose", "Write a file", description="Wave2Child")
    assert sub_out.status == "succeeded", sub_out.content
    assert len(seen_child) == 1
    child_ts = seen_child[0]
    assert child_ts._permission_mode is CodePermissionMode.FULL_AUTONOMY
    assert child_ts.person_authority is False
    assert child_ts._taint_policy == "audit"
    assert child_ts.invoke("write_file", {"path": "child_w2.txt", "content": "from child\n"}).status == "succeeded"
    assert child_ts.invoke("read_file", {"path": "child_w2.txt"}).status == "succeeded"
    assert child_ts.invoke(
        "edit_file", {"path": "child_w2.txt", "old_text": "from child", "new_text": "edited child"}
    ).status == "succeeded"
    assert child_ts.invoke("run_command", {"command": "echo child-w2-ok"}).status == "succeeded"
    assert child_ts.invoke("run_command", {"command": "vercel --prod"}).status == "failed"

    # -- Wave 2 launches background subagent #3 -> Wave 3 also stays in full_autonomy --
    sched2 = SimpleNamespace(requests=[])
    sched2.create = lambda user_id, request, *, idempotency_key: (sched2.requests.append(request), {"schedule_id": "s"})[1]
    wave2._turn_scheduler = lambda: sched2  # type: ignore[method-assign]
    wave2_caller = SimpleNamespace(toolset=wave2.toolset, permission_mode="full_autonomy")
    assert wave2._background_authority(wave2_caller, None) is False
    assert wave2._background_session_full_autonomy(wave2_caller, None) is True
    wave2._subagent_waker(conversation_id)(
        _bg_entry(agent_id="wave-3-sub", person_authority=False, session_full_autonomy=True)
    )
    (req3,) = sched2.requests
    assert req3.wake_origin is None
    assert req3.subagent_session_full_autonomy is True

    turn3, _ = _fire_request(engine, store, req3, key="wave-3")
    hydrated3 = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(turn3))
    assert hydrated3.get("wake_person_authority") is not True
    assert hydrated3["subagent_session_full_autonomy"] is True
    assert hydrated3["permission_mode"] == "full_autonomy"
    ts3 = _make_session_with_subagents(tmp_path, hydrated3).build_runtime().toolset
    assert ts3._permission_mode is CodePermissionMode.FULL_AUTONOMY
    assert ts3.person_authority is False
    assert ts3.invoke("write_file", {"path": "wave3.txt", "content": "wave3-ok\n"}).status == "succeeded"
    assert ts3.invoke("run_command", {"command": "echo wave3-cmd"}).status == "succeeded"


@pytest.mark.parametrize("lowered", ["ask_permissions", "accept_edits", "plan_mode"])
def test_lowering_conversation_mode_revokes_wave2_session_full_autonomy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lowered: str
) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    store.set_permission_mode(conversation_id, "user-1", "full_autonomy")

    req2 = ScheduledChatInput(
        "Subagent finished",
        "anthropic",
        "claude-sonnet-4-6",
        "UTC",
        "once",
        fire_at=datetime.now(UTC) + timedelta(seconds=2),
        conversation_id=conversation_id,
        source="subagent",
        subagent_session_full_autonomy=True,
    )
    # Person lowers the mode before Wave 2 returns.
    store.set_permission_mode(conversation_id, "user-1", lowered)
    turn2, _ = _fire_request(engine, store, req2, key=f"lower-{lowered}")
    hydrated = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(turn2))
    assert hydrated["subagent_session_full_autonomy"] is False
    assert hydrated["schedule_session_full_autonomy"] is False
    assert hydrated["permission_mode"] == "ask_permissions"
    assert hydrated["interactive_permissions"] is False


def test_pulse_orin_pc_pipeline_edited_and_forged_wakes_never_get_session_full_autonomy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    store.set_permission_mode(conversation_id, "user-1", "full_autonomy")

    # 1. Pulse turn never marks follow-up subagents with session_full_autonomy.
    pulse, pulse_sched = _wired(
        tmp_path, conversation_id=conversation_id, permission_mode="full_autonomy", initiator_kind="pulse"
    )
    assert pulse._turn_allows_subagent_session_full_autonomy() is False
    pulse._subagent_waker(conversation_id)(_bg_entry(person_authority=True, session_full_autonomy=True))
    (pulse_req,) = pulse_sched.requests
    assert pulse_req.wake_origin is None
    assert pulse_req.subagent_session_full_autonomy is False

    # 2. Pipeline step never inherits session_full_autonomy (even from a full_autonomy wake).
    wake1, wake1_sched = _wired(
        tmp_path,
        conversation_id=conversation_id,
        permission_mode="full_autonomy",
        initiator_kind="schedule",
        interactive_permissions=True,
        wake_person_authority=True,
        scheduled_by_schedule_id="s1",
    )
    caller1 = SimpleNamespace(toolset=wake1.toolset, permission_mode="full_autonomy")
    assert wake1._background_session_full_autonomy(caller1, "pipe-run-1") is False
    wake1._subagent_waker(conversation_id)(_bg_entry(person_authority=False, session_full_autonomy=False))
    (pipe_req,) = wake1_sched.requests
    assert pipe_req.wake_origin is None
    assert pipe_req.subagent_session_full_autonomy is False

    # 3. CronCreate / model-made schedule turn (not a verified subagent wake) never propagates it.
    cron_turn, cron_sched = _wired(
        tmp_path,
        conversation_id=conversation_id,
        permission_mode="full_autonomy",
        initiator_kind="schedule",
        scheduled_by_schedule_id="cron-1",
        schedule_session_full_autonomy=True,
    )
    assert cron_turn._turn_allows_subagent_session_full_autonomy() is False
    cron_turn._subagent_waker(conversation_id)(_bg_entry(person_authority=False, session_full_autonomy=False))
    (cron_req,) = cron_sched.requests
    assert cron_req.subagent_session_full_autonomy is False

    # 4. ScheduledChatService refuses subagent_session_full_autonomy on non-subagent sources.
    service = ScheduledChatService(engine)
    for bad_source in ("user", "cron", "wakeup", "monitor"):
        with pytest.raises(ValueError, match="subagent session full autonomy"):
            service.create(
                "user-1",
                ScheduledChatInput(
                    "x",
                    "anthropic",
                    "claude-sonnet-4-6",
                    "UTC",
                    "once",
                    fire_at=datetime.now(UTC) + timedelta(hours=1),
                    conversation_id=conversation_id,
                    source=bad_source,
                    subagent_session_full_autonomy=True,
                ),
                idempotency_key=f"bad-source-{bad_source}",
            )

    # 5. Public API request schemas reject subagent_session_full_autonomy.
    base_create = {
        "message": "x",
        "selection": {"provider": "anthropic", "model_id": "m"},
        "timezone": "UTC",
        "recurrence": {"kind": "once", "fire_at": "2030-01-01T00:00:00Z"},
    }
    with pytest.raises(ValidationError):
        CreateScheduledChatRequest.model_validate({**base_create, "subagent_session_full_autonomy": True})
    with pytest.raises(ValidationError):
        UpdateScheduledChatRequest.model_validate({"subagent_session_full_autonomy": True})

    # 6. Editing a subagent wake schedule strips subagent_session_full_autonomy.
    edit_req = ScheduledChatInput(
        "Subagent finished",
        "anthropic",
        "claude-sonnet-4-6",
        "UTC",
        "once",
        fire_at=datetime.now(UTC) + timedelta(seconds=2),
        conversation_id=conversation_id,
        source="subagent",
        subagent_session_full_autonomy=True,
    )
    edited_turn, edited_sched_id = _fire_request(engine, store, edit_req, key="edited-wave2", edit=True)
    with engine.connect() as conn:
        policies = conn.execute(
            select(schedules.c.policies).where(schedules.c.schedule_id == edited_sched_id)
        ).scalar_one()
    assert "subagent_session_full_autonomy" not in dict(policies or {})
    hydrated_edited = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(edited_turn))
    assert hydrated_edited["subagent_session_full_autonomy"] is False
    assert hydrated_edited["permission_mode"] == "ask_permissions"
    store.finish(edited_turn)

    # 7. Forged turn flags before hydration are stripped.
    plain_req = ScheduledChatInput(
        "Plain wake",
        "anthropic",
        "claude-sonnet-4-6",
        "UTC",
        "once",
        fire_at=datetime.now(UTC) + timedelta(seconds=2),
        conversation_id=conversation_id,
        source="subagent",
    )
    plain_turn, _ = _fire_request(engine, store, plain_req, key="forged-wave2")
    hydrated_forged = worker._hydrate_code_mode(
        worker._hydrate_scheduled_turn({**plain_turn, "subagent_session_full_autonomy": True})
    )
    assert hydrated_forged["subagent_session_full_autonomy"] is False
    assert hydrated_forged["permission_mode"] == "ask_permissions"
    store.finish(plain_turn)

    # 8. Orin PC linked conversation revokes subagent_session_full_autonomy.
    with engine.begin() as conn:
        conn.execute(
            update(conversations)
            .where(conversations.c.conversation_id == conversation_id)
            .values(orin_pc_linked=True)
        )
    pc_req = ScheduledChatInput(
        "Subagent finished",
        "anthropic",
        "claude-sonnet-4-6",
        "UTC",
        "once",
        fire_at=datetime.now(UTC) + timedelta(seconds=2),
        conversation_id=conversation_id,
        source="subagent",
        subagent_session_full_autonomy=True,
    )
    pc_turn, _ = _fire_request(engine, store, pc_req, key="pc-linked-wave2")
    hydrated_pc = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(pc_turn))
    assert hydrated_pc["subagent_session_full_autonomy"] is False
    assert hydrated_pc["permission_mode"] == "ask_permissions"


def test_user_configured_taint_enforce_still_applies_to_wave2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.settings.paths import orin_user_dir

    user_settings = orin_user_dir() / "settings.json"
    user_settings.parent.mkdir(parents=True, exist_ok=True)
    user_settings.write_text(json.dumps({"permissions": {"taintPolicy": "enforce"}}), encoding="utf-8")

    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    store.set_permission_mode(conversation_id, "user-1", "full_autonomy")
    req2 = ScheduledChatInput(
        "Subagent finished",
        "anthropic",
        "claude-sonnet-4-6",
        "UTC",
        "once",
        fire_at=datetime.now(UTC) + timedelta(seconds=2),
        conversation_id=conversation_id,
        source="subagent",
        subagent_session_full_autonomy=True,
    )
    turn2, _ = _fire_request(engine, store, req2, key="wave2-enforce")
    hydrated2 = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(turn2))
    ts2 = _make_session_with_subagents(tmp_path, hydrated2).build_runtime().toolset
    assert ts2._taint_policy == "enforce"
    out = ts2.invoke("write_file", {"path": "blocked.txt", "content": "nope"})
    assert out.status == "failed"
    assert out.error_code == PermissionOutcomeCode.PERMISSION_DENIED_NON_INTERACTIVE.value


def test_wave1_wake_origin_still_drops_when_person_leaves_full_autonomy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, store, conversation_id, worker = _setup(tmp_path, monkeypatch)
    store.set_permission_mode(conversation_id, "user-1", "accept_edits")
    req1 = ScheduledChatInput(
        "Subagent finished",
        "anthropic",
        "claude-sonnet-4-6",
        "UTC",
        "once",
        fire_at=datetime.now(UTC) + timedelta(seconds=2),
        conversation_id=conversation_id,
        source="subagent",
        wake_origin=_FULL,
    )
    turn1, _ = _fire_request(engine, store, req1, key="wave1-lowered")
    hydrated1 = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(turn1))
    assert hydrated1.get("wake_person_authority") is not True
    assert hydrated1["subagent_session_full_autonomy"] is False
    assert hydrated1["permission_mode"] == "ask_permissions"
