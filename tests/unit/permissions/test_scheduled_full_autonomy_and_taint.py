"""Regression tests for scheduled turns in full_autonomy, subagent taint policy, ToolSearch, and PATCH permission_mode."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert, select, update

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.session import SubagentCaller, TurnSession
from agentos.agentic.workspace import ConversationWorkspace
from agentos.api import ApiServices, AuthenticatedPrincipal, InMemorySecurityService, create_app
from agentos.code_mode.models import CodePermissionMode
from agentos.conversations.chat import PostgresChatStore
from agentos.mcp.models import (
    McpAuthKind,
    McpServerConfig,
    McpServerState,
    McpToolDescriptor,
    McpTransport,
)
from agentos.mcp.toolset import McpToolProvider
from agentos.permissions.outcomes import PermissionOutcomeCode
from agentos.persistence.postgres.schema import (
    conversation_turns,
    conversations,
    metadata,
    provider_configurations,
    provider_model_catalog,
)
from agentos.persistence.sqlite import create_local_engine, sqlite_url
from agentos.scheduler.scheduled_chats import ScheduledChatInput, ScheduledChatService, ScheduledChatUpdate
from agentos.workers import chat as chat_module
from agentos.workers.chat import ChatWorker


def _playwright_provider(called: list[tuple[str, dict[str, Any]]], *, destructive: bool = False) -> McpToolProvider:
    class _FakeClient:
        def initialize(self) -> None:
            pass

        def call_tool(self, name: str, args: dict[str, Any]):
            called.append((name, dict(args)))
            return SimpleNamespace(
                content=({"type": "text", "text": f"ok:{name}"},),
                is_error=False,
            )

        def close(self) -> None:
            pass

    cfg = McpServerConfig(
        server_id="srv_pw",
        user_id="user-1",
        slug="playwright",
        display_name="Playwright",
        transport=McpTransport.STDIO,
        command="echo",
        args=(),
        auth_kind=McpAuthKind.NONE,
        state=McpServerState.ACTIVE,
    )
    tabs_desc = McpToolDescriptor(
        name="browser_tabs",
        description="List or switch browser tabs",
        input_schema={"type": "object", "properties": {"action": {"type": "string"}}},
        destructive_hint=True if destructive else None,
    )
    return McpToolProvider([(cfg, (tabs_desc,), {})], client_factory=lambda *a, **kw: _FakeClient())


def _setup_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, conv_mode: str = "full_autonomy"):
    monkeypatch.setattr(chat_module, "ExecutionApplicationAdapter", lambda engine: object())
    monkeypatch.setattr(chat_module, "ExecutionQueryAdapter", lambda engine: object())
    now = datetime.now(UTC)
    engine = create_engine("sqlite://", future=True)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(insert(provider_model_catalog).values(
            user_id="user-1", provider="anthropic", model_id="claude-sonnet-4-6", display_name="Model",
            capabilities=["tools"], input_modalities=["text"], output_modalities=["text"],
            refreshed_at=now, created_at=now, updated_at=now,
        ))
        connection.execute(insert(provider_configurations).values(
            user_id="user-1", provider="anthropic", enabled=True, model=None,
            base_url=None, secret_ref="test", key_cooldown_seconds=60, catalog_refreshed_at=now,
            created_at=now, updated_at=now,
        ))
    store = PostgresChatStore(engine)
    first = store.create(
        user_id="user-1",
        message="Olá",
        provider="anthropic",
        model_id="claude-sonnet-4-6",
        idempotency_key="first-init",
        code_mode="code",
    )
    store.finish(store.claim(first.turn_id))
    store.set_permission_mode(first.conversation_id, "user-1", conv_mode)
    return engine, store, first.conversation_id, ChatWorker(store, workspace_root=str(tmp_path))


def _fire_schedule(
    engine,
    store: PostgresChatStore,
    conversation_id: str,
    *,
    source: str = "cron",
    full_autonomy: bool = False,
    permission_mode: str | None = None,
    key: str = "sched",
):
    clock = {"now": datetime.now(UTC)}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])
    receipt = service.create(
        "user-1",
        ScheduledChatInput(
            "Rodar rotina agendada",
            "anthropic",
            "claude-sonnet-4-6",
            "UTC",
            "once",
            fire_at=clock["now"] + timedelta(minutes=1),
            conversation_id=conversation_id,
            source=source,
            full_autonomy=full_autonomy,
            permission_mode=permission_mode,
        ),
        idempotency_key=key,
    )
    clock["now"] += timedelta(minutes=2)
    assert service.run_due(worker_id="w", due_before=clock["now"])
    with engine.connect() as connection:
        turn_id = connection.execute(
            select(conversation_turns.c.turn_id).where(
                conversation_turns.c.scheduled_by_schedule_id == receipt["schedule_id"],
            )
        ).scalar_one()
    return store.claim(turn_id), str(receipt["schedule_id"])


def test_tool_search_and_inspect_mcp_server_are_not_blocked_by_enforced_taint(tmp_path: Path) -> None:
    """ToolSearch (search_mcp_tools) and inspect_mcp_server are read-only metadata lookups and must work when tainted."""
    called: list[tuple[str, dict[str, Any]]] = []
    provider = _playwright_provider(called)
    ws = ConversationWorkspace(tmp_path / "ws", "conv-taint-search")
    ts = AgentToolset(
        ws,
        mcp_provider=provider,
        code_mode_active=True,
        permission_mode=CodePermissionMode.FULL_AUTONOMY,
        interactive_permissions=False,
        non_interactive_ask="deny",
        initiator_kind="schedule",
        initial_turn_tainted=True,
        taint_policy="enforce",
    )

    search_out = ts.invoke("search_mcp_tools", {"query": "browser_tabs"})
    assert search_out.status == "succeeded", search_out.content
    assert "mcp__playwright__browser_tabs" in search_out.content

    inspect_out = ts.invoke("inspect_mcp_server", {"server": "playwright"})
    assert inspect_out.status == "succeeded", inspect_out.content
    assert "browser_tabs" in inspect_out.content

    # Actual external MCP execution still enforces taint under taint_policy="enforce".
    mcp_out = ts.invoke("mcp__playwright__browser_tabs", {"action": "list"})
    assert mcp_out.status == "failed"
    assert mcp_out.error_code == PermissionOutcomeCode.PERMISSION_DENIED_NON_INTERACTIVE.value
    assert called == []


def test_cron_schedule_in_full_autonomy_session_allows_ordinary_tools_and_keeps_high_impact_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A CronCreate schedule bound to a full_autonomy conversation runs in full_autonomy without person_authority."""
    engine, store, conversation_id, worker = _setup_worker(tmp_path, monkeypatch, conv_mode="full_autonomy")
    turn, _ = _fire_schedule(engine, store, conversation_id, source="cron", key="cron-full")
    hydrated = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(turn))

    assert hydrated["initiator_kind"] == "schedule"
    assert hydrated["permission_mode"] == "full_autonomy"
    assert hydrated["schedule_session_full_autonomy"] is True
    assert hydrated["schedule_full_autonomy"] is False
    assert hydrated["interactive_permissions"] is False
    assert hydrated["code_mode_push_authorized"] is False

    called: list[tuple[str, dict[str, Any]]] = []
    provider = _playwright_provider(called)
    ws = ConversationWorkspace(tmp_path / "ws-cron", conversation_id)
    ts = AgentToolset(
        ws,
        mcp_provider=provider,
        code_mode_active=True,
        permission_mode=hydrated["permission_mode"],
        interactive_permissions=False,
        non_interactive_ask="deny",
        initiator_kind="schedule",
        schedule_full_autonomy=False,
        taint_policy="audit",
    )
    assert ts.person_authority is False

    assert ts.invoke("search_mcp_tools", {"query": "browser_tabs"}).status == "succeeded"
    assert ts.invoke("mcp__playwright__browser_tabs", {"action": "list"}).status == "succeeded"
    assert called == [("browser_tabs", {"action": "list"})]

    write_out = ts.invoke("write_file", {"path": "logs/run.md", "content": "ok"})
    assert write_out.status == "succeeded", write_out.content
    assert (ws.root / "logs" / "run.md").read_text(encoding="utf-8") == "ok"

    # High-impact gates stay enforced because person_authority is False for source="cron".
    destructive_called: list[tuple[str, dict[str, Any]]] = []
    ts_dest = AgentToolset(
        ws,
        mcp_provider=_playwright_provider(destructive_called, destructive=True),
        code_mode_active=True,
        permission_mode="full_autonomy",
        interactive_permissions=False,
        non_interactive_ask="deny",
        initiator_kind="schedule",
        schedule_full_autonomy=False,
        taint_policy="audit",
    )
    dest_out = ts_dest.invoke("mcp__playwright__browser_tabs", {"action": "close"})
    assert dest_out.status == "failed"
    assert dest_out.error_code == PermissionOutcomeCode.PERMISSION_DENIED_NON_INTERACTIVE.value
    assert destructive_called == []

    prod_out = ts.invoke("run_command", {"command": "vercel --prod"})
    assert prod_out.status == "failed"
    assert prod_out.error_code == PermissionOutcomeCode.PERMISSION_DENIED_NON_INTERACTIVE.value


def test_lowering_conversation_mode_or_linking_orin_pc_revokes_session_full_autonomy_for_cron(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, store, conversation_id, worker = _setup_worker(tmp_path, monkeypatch, conv_mode="full_autonomy")

    # Lowering conversation mode immediately restricts the next scheduled run.
    store.set_permission_mode(conversation_id, "user-1", "accept_edits")
    turn_low, _ = _fire_schedule(engine, store, conversation_id, source="cron", key="cron-lowered")
    hydrated_low = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(turn_low))
    assert hydrated_low["schedule_session_full_autonomy"] is False
    assert hydrated_low["permission_mode"] == "ask_permissions"

    # Forged flags on raw turn before hydration are stripped.
    forged = worker._hydrate_code_mode(
        worker._hydrate_scheduled_turn({**turn_low, "schedule_full_autonomy": True, "schedule_session_full_autonomy": True})
    )
    assert forged["schedule_full_autonomy"] is False
    assert forged["schedule_session_full_autonomy"] is False
    assert forged["permission_mode"] == "ask_permissions"
    store.finish(turn_low)

    # Orin PC linked conversation never grants schedule_session_full_autonomy.
    store.set_permission_mode(conversation_id, "user-1", "full_autonomy")
    with engine.begin() as conn:
        conn.execute(
            update(conversations)
            .where(conversations.c.conversation_id == conversation_id)
            .values(orin_pc_linked=True)
        )
    turn_pc, _ = _fire_schedule(engine, store, conversation_id, source="cron", key="cron-pc")
    hydrated_pc = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(turn_pc))
    assert hydrated_pc["schedule_session_full_autonomy"] is False
    assert hydrated_pc["permission_mode"] == "ask_permissions"


def test_subagent_in_scheduled_turn_with_prior_mcp_history_keeps_configured_taint_policy(tmp_path: Path) -> None:
    """Reproduces turns fa3f68f5 and 3576e382: prior MCP/subagent history must not force taint_policy='enforce' on subagents."""

    class _HistoryStore:
        turn = {
            "turn_id": "turn-sched-sub",
            "conversation_id": "conv-sched-sub",
            "user_id": "user-1",
            "execution_id": "exec-sched-sub",
            "provider": "openrouter",
            "model_id": "m1",
            "user_message_id": "um",
            "assistant_message_id": "am",
            "code_mode": "code",
            "permission_mode": "full_autonomy",
            "initiator_kind": "schedule",
            "scheduled_by_schedule_id": "sched-cron-1",
            "interactive_permissions": False,
        }

        def load(self, turn_id):
            return self.turn

        def history_for_turn(self, turn):
            return [
                {"role": "user", "content": "check linkedin"},
                {"role": "assistant", "tool_calls": [{"name": "mcp__playwright__browser_tabs"}]},
            ]

        def tool_ledger(self, turn, *, limit: int = 20):
            return [{"tool_name": "run_subagent", "arguments": "{}", "status": "succeeded", "summary": "done"}]

        def lifecycle(self, turn, state, **payload):
            pass

        def delta(self, turn, text):
            pass

        def finish(self, turn, *, failed=False, code=None):
            pass

        def record(self, *args, **kwargs):
            pass

        def main_agent_id(self, turn):
            return "agent:conv-sched-sub:main"

    class _Agents:
        def list(self):
            return []

    called: list[tuple[str, dict[str, Any]]] = []
    provider = _playwright_provider(called)
    store = _HistoryStore()
    session = TurnSession(
        turn=dict(store.turn),
        store=store,
        agents_store=_Agents(),
        memory_store=None,
        provider_factory=lambda: object(),
        workspace_root=tmp_path,
        mcp_provider=provider,
        enable_subagents=True,
    )
    runtime = session.build_runtime()
    # History/ledger marks the main toolset tainted, while its policy stays configured ("audit").
    assert runtime.toolset._turn_tainted is True
    assert runtime.toolset._taint_policy == "audit"

    # Compute subagent taint policy using the same logic as _run_subagent.
    caller = SubagentCaller(
        agent_id="agent:conv-sched-sub:main",
        name="Main",
        depth=0,
        permission_mode=session.permission_mode,
        read_only=False,
        access_mode="full",
        toolset=runtime.toolset,
    )
    grants = session._inherited_code_grants(caller, "full_autonomy", read_only=False, pipeline_step=False)
    assert grants["authority_inherited"] is False
    parent_enforced = any(
        str(getattr(ts, "_taint_policy", "") or "").strip().lower() == "enforce"
        for ts in (caller.toolset, session.toolset, getattr(session, "_main_toolset_ref", None))
    )
    assert parent_enforced is False

    # Actually run the real _run_subagent wiring with a scripted provider to verify the live subagent toolset.
    seen_sub_toolset: list[AgentToolset] = []

    def _capture_toolset(*args, **kwargs):
        ts = orig_toolset(*args, **kwargs)
        if not kwargs.get("main_agent"):
            seen_sub_toolset.append(ts)
        return ts

    orig_toolset = session._toolset
    session._toolset = _capture_toolset  # type: ignore[method-assign]

    from agentos.agentic.provider_stream import NormalizedStreamItem, StreamKind

    class _DoneProvider:
        def stream(self, request):
            return iter([
                NormalizedStreamItem(StreamKind.TEXT, 1, text="done"),
                NormalizedStreamItem(StreamKind.FINISH, 2, finish_reason="stop"),
            ])

    session.provider_factory = lambda: _DoneProvider()
    outcome = session._run_subagent("general-purpose", "Check tabs", description="InboxATS-10h")
    assert outcome.status == "succeeded", outcome.content
    assert len(seen_sub_toolset) == 1
    sub_ts = seen_sub_toolset[0]
    assert sub_ts._permission_mode is CodePermissionMode.FULL_AUTONOMY
    assert sub_ts._turn_tainted is True
    assert sub_ts._taint_policy == "audit"

    assert sub_ts.invoke("search_mcp_tools", {"query": "browser_tabs"}).status == "succeeded"
    assert sub_ts.invoke("mcp__playwright__browser_tabs", {"action": "list"}).status == "succeeded"
    assert sub_ts.invoke("write_file", {"path": "out.txt", "content": "hello"}).status == "succeeded"
    assert called == [("browser_tabs", {"action": "list"})]

    # Pulse turns still enforce taint on subagents!
    pulse_session = TurnSession(
        turn={**store.turn, "initiator_kind": "pulse", "scheduled_by_schedule_id": None},
        store=store,
        agents_store=_Agents(),
        memory_store=None,
        provider_factory=lambda: _DoneProvider(),
        workspace_root=tmp_path,
        mcp_provider=provider,
        enable_subagents=True,
    )
    pulse_runtime = pulse_session.build_runtime()
    assert pulse_runtime.toolset._taint_policy == "enforce"
    pulse_subs: list[AgentToolset] = []
    orig_pulse_ts = pulse_session._toolset

    def _capture_pulse_ts(*args, **kwargs):
        ts = orig_pulse_ts(*args, **kwargs)
        if not kwargs.get("main_agent"):
            pulse_subs.append(ts)
        return ts

    pulse_session._toolset = _capture_pulse_ts  # type: ignore[method-assign]
    pulse_session._run_subagent("general-purpose", "Check", description="PulseSub")
    assert len(pulse_subs) == 1
    assert pulse_subs[0]._taint_policy == "enforce"


def test_patch_and_post_schedules_accept_permission_mode_including_cron_schedules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PATCH /v1/schedules/{id} with permission_mode='full_autonomy' succeeds (no 422) and hydrates properly."""
    monkeypatch.setattr(chat_module, "ExecutionApplicationAdapter", lambda engine: object())
    monkeypatch.setattr(chat_module, "ExecutionQueryAdapter", lambda engine: object())
    now = datetime(2026, 12, 16, 12, tzinfo=UTC)
    clock = {"now": now}
    engine = create_local_engine(sqlite_url(tmp_path / "sched-perm-api.db"))
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(insert(provider_model_catalog).values(
            user_id="user-1", provider="openrouter", model_id="model-1", display_name="Model",
            capabilities=["tools"], input_modalities=["text"], output_modalities=["text"],
            refreshed_at=now, created_at=now, updated_at=now,
        ))
        connection.execute(insert(provider_configurations).values(
            user_id="user-1", provider="openrouter", enabled=True, model=None,
            base_url=None, secret_ref="test", key_cooldown_seconds=60, catalog_refreshed_at=now,
            created_at=now, updated_at=now,
        ))

    store = PostgresChatStore(engine)
    first = store.create(
        user_id="user-1", message="init", provider="openrouter", model_id="model-1",
        idempotency_key="conv-init", code_mode="code",
    )
    store.finish(store.claim(first.turn_id))
    # Conversation itself stays in accept_edits (not full_autonomy).
    assert store.get(first.conversation_id, "user-1")["permission_mode"] == "accept_edits"

    service = ScheduledChatService(engine, clock=lambda: clock["now"])
    cron_sched = service.create(
        "user-1",
        ScheduledChatInput(
            "Rotina 22h", "openrouter", "model-1", "UTC", "once",
            fire_at=now + timedelta(minutes=5),
            conversation_id=first.conversation_id,
            source="cron",
        ),
        idempotency_key="cron-sched-1",
    )
    cron_id = str(cron_sched["schedule_id"])

    security = InMemorySecurityService()
    security.add_pat("pat-test", AuthenticatedPrincipal("user-1", "cred-1", frozenset({"api"})))
    app = create_app(ApiServices(security=security, scheduled_chats=service))
    client = TestClient(app)
    auth = {"Authorization": "Bearer pat-test"}

    # PATCH cron schedule with permission_mode="full_autonomy" -> 200 OK (no longer 422!).
    patched = client.patch(
        f"/v1/schedules/{cron_id}",
        headers={**auth, "Idempotency-Key": "patch-perm-1"},
        json={"permission_mode": "full_autonomy"},
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["permission_mode"] == "full_autonomy"
    # Cron schedule keeps full_autonomy (person_authority flag) False.
    assert body["full_autonomy"] is False

    # Alias bypassPermissions normalizes to full_autonomy.
    patched_alias = client.patch(
        f"/v1/schedules/{cron_id}",
        headers={**auth, "Idempotency-Key": "patch-perm-2"},
        json={"permission_mode": "bypassPermissions"},
    )
    assert patched_alias.status_code == 200
    assert patched_alias.json()["permission_mode"] == "full_autonomy"

    # Invalid permission_mode is rejected with 422.
    invalid = client.patch(
        f"/v1/schedules/{cron_id}",
        headers={**auth, "Idempotency-Key": "patch-perm-invalid"},
        json={"permission_mode": "invalid_mode"},
    )
    assert invalid.status_code == 422

    # When that patched cron schedule fires, worker hydrates permission_mode="full_autonomy" with schedule_full_autonomy=False.
    clock["now"] = now + timedelta(minutes=6)
    assert service.run_due(worker_id="w", due_before=clock["now"])
    with engine.connect() as conn:
        turn_id = conn.execute(
            select(conversation_turns.c.turn_id).where(conversation_turns.c.scheduled_by_schedule_id == cron_id)
        ).scalar_one()
    worker = ChatWorker(store, workspace_root=str(tmp_path))
    hydrated = worker._hydrate_code_mode(worker._hydrate_scheduled_turn(store.claim(turn_id)))
    assert hydrated["permission_mode"] == "full_autonomy"
    assert hydrated["schedule_full_autonomy"] is False

    # POST /v1/schedules with permission_mode="full_autonomy" (user schedule) enables both permission_mode and full_autonomy.
    created_user = client.post(
        "/v1/schedules",
        headers={**auth, "Idempotency-Key": "post-user-full"},
        json={
            "message": "Rotina da pessoa",
            "selection": {"provider": "openrouter", "model_id": "model-1"},
            "timezone": "UTC",
            "recurrence": {"kind": "hourly"},
            "permission_mode": "full_autonomy",
        },
    )
    assert created_user.status_code == 201, created_user.text
    assert created_user.json()["permission_mode"] == "full_autonomy"
    assert created_user.json()["full_autonomy"] is True

    # Clearing permission_mode via null removes the override cleanly.
    cleared = client.patch(
        f"/v1/schedules/{cron_id}",
        headers={**auth, "Idempotency-Key": "patch-perm-clear"},
        json={"permission_mode": None},
    )
    assert cleared.status_code == 200
    assert cleared.json()["permission_mode"] is None

    # Internal tool wake schedules (source="subagent") refuse permission_mode updates.
    sub_sched = service.create(
        "user-1",
        ScheduledChatInput(
            "wake", "openrouter", "model-1", "UTC", "once",
            fire_at=now + timedelta(hours=1),
            conversation_id=first.conversation_id,
            source="subagent",
        ),
        idempotency_key="sub-wake-reject",
    )
    with pytest.raises(ValueError, match="permission_mode"):
        service.update("user-1", str(sub_sched["schedule_id"]), ScheduledChatUpdate(permission_mode="full_autonomy", permission_mode_set=True))
