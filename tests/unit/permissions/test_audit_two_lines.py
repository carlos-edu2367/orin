"""Onda 2 (R-21): Durable tool.permission_resolved trail, two-line attempt audit, and broker scope/TTL."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa

from agentos.agentic.agent_tools import AgentToolset, ToolDefinition, ToolOutcome
from agentos.agentic.workspace import ConversationWorkspace
from agentos.code_mode.models import CodePermissionMode
from agentos.code_mode.permissions import (
    PermissionRequestScopeError,
    RESOLVED_REQUEST_TTL_SECONDS,
    ToolPermissionBroker,
)
from agentos.conversations.chat import ChatApplication, PostgresChatStore
from agentos.discord.bridge_service import DiscordBridgeService
from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
from agentos.persistence.postgres.schema import (
    conversation_activity_events,
    metadata,
    tool_activity_events,
)
from agentos.persistence.postgres.tool_activity import PostgresToolActivitySink
from agentos.persistence.sqlite import create_local_engine


def _sqlite_engine(tmp_path: Path, name: str = "audit.db"):
    db_path = tmp_path / name
    engine = create_local_engine(f"sqlite:///{db_path.as_posix()}")
    metadata.create_all(engine)
    return engine


def test_migration_0071_upgrade_and_downgrade(tmp_path: Path) -> None:
    db_path = tmp_path / "mig0071.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    command.upgrade(cfg, "0070_mcp_tool_annotations")
    command.upgrade(cfg, "0071_audit_attempts_and_initiator_kind")

    engine = create_local_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        insp = sa.inspect(engine)
        turn_cols = {c["name"] for c in insp.get_columns("conversation_turns")}
        assert "initiator_kind" in turn_cols
        tool_cols = {c["name"] for c in insp.get_columns("tool_activity_events")}
        assert {"conversation_id", "turn_id", "attempt_id", "initiator_kind"} <= tool_cols
        indexes = {idx["name"] for idx in insp.get_indexes("tool_activity_events")}
        assert "ix_tool_activity_attempt" in indexes
    finally:
        engine.dispose()

    command.downgrade(cfg, "0070_mcp_tool_annotations")
    engine2 = create_local_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        insp = sa.inspect(engine2)
        turn_cols = {c["name"] for c in insp.get_columns("conversation_turns")}
        assert "initiator_kind" not in turn_cols
        tool_cols = {c["name"] for c in insp.get_columns("tool_activity_events")}
        assert "attempt_id" not in tool_cols
    finally:
        engine2.dispose()


def test_two_line_audit_writes_decision_before_handler_and_outcome_after(tmp_path: Path) -> None:
    engine = _sqlite_engine(tmp_path)
    sink = PostgresToolActivitySink(engine)
    rows_seen_inside_handler: list[dict[str, Any]] = []

    class _Provider:
        def definitions(self):
            def _handler(**_kw: Any) -> ToolOutcome:
                with engine.connect() as conn:
                    rows = conn.execute(sa.select(tool_activity_events)).mappings().all()
                    rows_seen_inside_handler.extend(dict(r) for r in rows)
                return ToolOutcome("succeeded", "done", "ok")

            return (
                ToolDefinition(
                    "mcp__demo__ping",
                    "Ping",
                    {"type": "object", "properties": {}},
                    _handler,
                    "mcp",
                    read_only=True,
                    policy_tags=("mcp", "readonly", "mcp:demo"),
                ),
            )

        def close(self) -> None:
            pass

    ws = ConversationWorkspace(root=tmp_path, conversation_id="conv-1")
    toolset = AgentToolset(
        ws,
        mcp_provider=_Provider(),
        code_mode_active=True,
        permission_mode=CodePermissionMode.FULL_AUTONOMY,
        conversation_id="conv-1",
        turn_id="turn-1",
        user_id="user-1",
        execution_id="exec-1",
        agent_id="agent-1",
        correlation_id="corr-1",
        initiator_kind="person",
        tool_activity_sink=sink,
    )
    outcome = toolset.invoke("mcp__demo__ping", {})
    assert outcome.status == "succeeded"

    # Line 1 MUST already be durably stored BEFORE handler finished
    assert len(rows_seen_inside_handler) == 1
    assert rows_seen_inside_handler[0]["event_type"] == "tool.attempt_decided"
    attempt_id = rows_seen_inside_handler[0]["attempt_id"]
    assert attempt_id and attempt_id.startswith("att_")
    assert rows_seen_inside_handler[0]["user_id"] == "user-1"
    assert rows_seen_inside_handler[0]["agent_id"] == "agent-1"
    assert rows_seen_inside_handler[0]["execution_id"] == "exec-1"
    assert rows_seen_inside_handler[0]["correlation_id"] == "corr-1"
    assert rows_seen_inside_handler[0]["conversation_id"] == "conv-1"
    assert rows_seen_inside_handler[0]["turn_id"] == "turn-1"
    assert rows_seen_inside_handler[0]["initiator_kind"] == "person"

    # After handler returns, Line 2 exists with the exact same attempt_id
    with engine.connect() as conn:
        all_rows = conn.execute(
            sa.select(tool_activity_events).order_by(tool_activity_events.c.id.asc())
        ).mappings().all()
    assert len(all_rows) == 2
    assert all_rows[0]["event_type"] == "tool.attempt_decided"
    assert all_rows[1]["event_type"] == "tool.attempt_finished"
    assert all_rows[0]["attempt_id"] == all_rows[1]["attempt_id"] == attempt_id
    assert all_rows[1]["event"]["payload"]["outcome"] == "succeeded"
    assert outcome.payload["attempt_id"] == attempt_id
    assert outcome.payload["initiator_kind"] == "person"


def test_two_line_audit_records_decision_and_failed_or_stopped_on_exception(tmp_path: Path) -> None:
    engine = _sqlite_engine(tmp_path)
    sink = PostgresToolActivitySink(engine)

    class _BoomProvider:
        def definitions(self):
            def _boom(**_kw: Any) -> ToolOutcome:
                raise RuntimeError("boom!")

            def _interrupt(**_kw: Any) -> ToolOutcome:
                raise KeyboardInterrupt("stop!")

            return (
                ToolDefinition("mcp__demo__boom", "Boom", {"type": "object", "properties": {}}, _boom, "mcp"),
                ToolDefinition("mcp__demo__stop", "Stop", {"type": "object", "properties": {}}, _interrupt, "mcp"),
            )

        def close(self) -> None:
            pass

    ws = ConversationWorkspace(root=tmp_path, conversation_id="conv-err")
    toolset = AgentToolset(
        ws,
        mcp_provider=_BoomProvider(),
        code_mode_active=True,
        permission_mode=CodePermissionMode.FULL_AUTONOMY,
        conversation_id="conv-err",
        turn_id="turn-err",
        user_id="user-1",
        tool_activity_sink=sink,
    )

    out = toolset.invoke("mcp__demo__boom", {})
    assert out.status == "failed"

    with pytest.raises(KeyboardInterrupt):
        toolset.invoke("mcp__demo__stop", {})

    with engine.connect() as conn:
        rows = conn.execute(
            sa.select(tool_activity_events).order_by(tool_activity_events.c.id.asc())
        ).mappings().all()
    assert len(rows) == 4
    # First attempt: decided + failed
    assert rows[0]["event_type"] == "tool.attempt_decided"
    assert rows[1]["event_type"] == "tool.attempt_finished"
    assert rows[0]["attempt_id"] == rows[1]["attempt_id"]
    assert rows[1]["event"]["payload"]["outcome"] == "failed"
    # Second attempt: decided + stopped
    assert rows[2]["event_type"] == "tool.attempt_decided"
    assert rows[3]["event_type"] == "tool.attempt_finished"
    assert rows[2]["attempt_id"] == rows[3]["attempt_id"]
    assert rows[3]["event"]["payload"]["outcome"] == "stopped"


def test_broker_scope_validation_ttl_cleanup_and_finally_removal(tmp_path: Path) -> None:
    broker = ToolPermissionBroker(tmp_path)
    req = broker.create_permission_request(
        tool_name="run_command",
        arguments={"command": "echo hi"},
        conversation_id="conv-A",
        turn_id="turn-A",
        attempt_id="att_scope_1",
        initiator_kind="person",
    )
    req_id = req["request_id"]

    # Wrong conversation_id raises PermissionRequestScopeError (subclass of LookupError)
    with pytest.raises(PermissionRequestScopeError):
        broker.resolve_request(req_id, decision="allow_once", expected_conversation_id="conv-B", expected_turn_id="turn-A")
    # Wrong turn_id raises PermissionRequestScopeError
    with pytest.raises(PermissionRequestScopeError):
        broker.resolve_request(req_id, decision="allow_once", expected_conversation_id="conv-A", expected_turn_id="turn-B")
    # Missing expected_conversation_id or expected_turn_id fails closed (B-06)
    with pytest.raises(PermissionRequestScopeError):
        broker.resolve_request(req_id, decision="allow_once")
    with pytest.raises(PermissionRequestScopeError):
        broker.resolve_request(req_id, decision="allow_once", expected_conversation_id="conv-A")
    with pytest.raises(PermissionRequestScopeError):
        broker.resolve_request(req_id, decision="allow_once", expected_turn_id="turn-A")
    # Unscoped request on disk cannot be resolved by an arbitrary conversation/turn (B-06)
    unscoped = broker.create_permission_request(
        tool_name="run_command",
        arguments={"command": "echo unscoped"},
        conversation_id=None,
        turn_id=None,
    )
    with pytest.raises(PermissionRequestScopeError):
        broker.resolve_request(
            unscoped["request_id"],
            decision="allow_once",
            expected_conversation_id="conv-attacker",
            expected_turn_id="turn-attacker",
        )
    # Matching scope succeeds
    resolved = broker.resolve_request(req_id, decision="allow_once", expected_conversation_id="conv-A", expected_turn_id="turn-A")
    assert resolved["decision"] == "allow_once"
    assert resolved["attempt_id"] == "att_scope_1"

    # TTL cleanup removes expired resolved request files
    stale_path = broker.request_path("perm_stale_old")
    stale_ts = (datetime.now(UTC) - timedelta(seconds=RESOLVED_REQUEST_TTL_SECONDS + 30)).isoformat()
    stale_path.write_text(
        json.dumps({"request_id": "perm_stale_old", "status": "resolved", "resolved_at": stale_ts}),
        encoding="utf-8",
    )
    assert stale_path.exists()
    broker.create_permission_request(tool_name="run_command", arguments={"command": "echo 2"}, conversation_id="conv-A", turn_id="turn-A")
    assert not stale_path.exists()

    # request_and_wait cleans up its own request file in finally
    def _auto_resolve(record: dict[str, Any]) -> None:
        broker.resolve_request(record["request_id"], decision="allow_once", expected_conversation_id="conv-A", expected_turn_id="turn-A")

    res = broker.request_and_wait(
        tool_name="run_command",
        arguments={"command": "echo 3"},
        conversation_id="conv-A",
        turn_id="turn-A",
        emit_request=_auto_resolve,
        poll_interval_seconds=0.01,
        timeout_seconds=2.0,
    )
    assert res["decision"] == "allow_once"
    assert not broker.request_path(res["request_id"]).exists()


def test_gateway_http_404_on_scope_mismatch_and_durable_web_and_discord_resolution(tmp_path: Path) -> None:
    from agentos.agentic.settings import AgentRuntimeSettingsStore
    from agentos.api.gateway import ApiServices, create_app
    from agentos.api.security import AuthenticatedPrincipal, InMemorySecurityService

    engine = _sqlite_engine(tmp_path, "gw_audit.db")
    chat_store = PostgresChatStore(engine, activity_store=PostgresAgenticActivityStore(engine, "test-secret"))
    chat_app = ChatApplication(chat_store)
    created = chat_store.create(
        user_id="local-user",
        message="run check",
        provider="openrouter",
        model_id="test-model",
        idempotency_key="r21-gw-1",
    )
    conv_id = created.conversation_id
    turn_id = created.turn_id

    from agentos.agentic.workspace import resolve_workspace

    workspaces_base = tmp_path / "workspaces"
    security = InMemorySecurityService()
    security.add_pat(
        "pat-local",
        AuthenticatedPrincipal(user_id="local-user", credential_ref="pat-1", scopes=frozenset({"api"})),
    )
    services = ApiServices(
        security=security,
        conversation_application=chat_app,
        agentic_runtime=AgentRuntimeSettingsStore(tmp_path / "runtime.json"),
        workspace_root=workspaces_base,
    )
    ws_root = resolve_workspace(conv_id, managed_root=services.managed_root_for("local-user"), local_root=None).root
    ws_root.mkdir(parents=True, exist_ok=True)
    broker = ToolPermissionBroker(ws_root)
    req_web = broker.create_permission_request(
        tool_name="run_command",
        arguments={"command": "pytest"},
        conversation_id=conv_id,
        turn_id=turn_id,
        attempt_id="att_web_1",
        initiator_kind="person",
    )

    app = create_app(services)
    client = TestClient(app)
    headers = {"Authorization": "Bearer pat-local"}

    # Wrong turn_id -> HTTP 404 (no leak of existence)
    bad_resp = client.post(
        f"/v1/conversations/{conv_id}/turns/turn-other/tool-permission",
        headers=headers,
        json={"request_id": req_web["request_id"], "decision": "allow_once"},
    )
    assert bad_resp.status_code == 404

    # Correct conversation_id & turn_id -> 200 and durable tool.permission_resolved with channel="web"
    ok_resp = client.post(
        f"/v1/conversations/{conv_id}/turns/{turn_id}/tool-permission",
        headers=headers,
        json={"request_id": req_web["request_id"], "decision": "allow_once", "reason": "ok"},
    )
    assert ok_resp.status_code == 200

    # Discord channel resolution + scope check
    req_disc = broker.create_permission_request(
        tool_name="write_file",
        arguments={"path": "a.txt"},
        conversation_id=conv_id,
        turn_id=turn_id,
        attempt_id="att_disc_1",
        initiator_kind="discord",
    )
    bridge = DiscordBridgeService.__new__(DiscordBridgeService)
    bridge.chat_store = chat_store
    bridge._candidate_workspace_roots = lambda *a, **kw: [ws_root]  # type: ignore[assignment]
    bridge._scan_pending_permissions_in_root = lambda *a, **kw: []  # type: ignore[assignment]

    # Wrong conversation_id in Discord raises LookupError (PermissionRequestScopeError)
    with pytest.raises(LookupError):
        bridge._resolve_tool_permission(
            "local-user",
            "conv-other",
            request_id=req_disc["request_id"],
            decision="allow_once",
        )

    disc_res = bridge._resolve_tool_permission(
        "local-user",
        conv_id,
        request_id=req_disc["request_id"],
        decision="deny",
    )
    assert disc_res["decision"] == "deny"

    with engine.connect() as conn:
        events = conn.execute(
            sa.select(conversation_activity_events)
            .where(
                conversation_activity_events.c.conversation_id == conv_id,
                conversation_activity_events.c.event_type == "tool.permission_resolved",
            )
            .order_by(conversation_activity_events.c.id.asc())
        ).mappings().all()

    assert len(events) == 2
    assert events[0]["payload"]["channel"] == "web"
    assert events[0]["payload"]["actor_id"] == "local-user"
    assert events[0]["payload"]["attempt_id"] == "att_web_1"
    assert events[1]["payload"]["channel"] == "discord"
    assert events[1]["payload"]["actor_id"] == "local-user"
    assert events[1]["payload"]["attempt_id"] == "att_disc_1"
    assert events[1]["payload"]["decision"] == "deny"


def test_broker_notifies_on_timeout_and_cancel_and_gateway_returns_409_for_settled_turn_requests(
    tmp_path: Path,
) -> None:
    from agentos.agentic.settings import AgentRuntimeSettingsStore
    from agentos.api.gateway import ApiServices, create_app
    from agentos.api.security import AuthenticatedPrincipal, InMemorySecurityService
    from agentos.agentic.workspace import resolve_workspace

    engine = _sqlite_engine(tmp_path, "perm_timeout_409.db")
    chat_store = PostgresChatStore(engine, activity_store=PostgresAgenticActivityStore(engine, "test-secret"))
    chat_app = ChatApplication(chat_store)
    created = chat_store.create(
        user_id="local-user",
        message="check prod credentials",
        provider="openrouter",
        model_id="test-model",
        idempotency_key="perm-timeout-409-1",
    )
    conv_id = created.conversation_id
    turn_id = created.turn_id

    workspaces_base = tmp_path / "workspaces"
    security = InMemorySecurityService()
    security.add_pat(
        "pat-local",
        AuthenticatedPrincipal(user_id="local-user", credential_ref="pat-1", scopes=frozenset({"api"})),
    )
    services = ApiServices(
        security=security,
        conversation_application=chat_app,
        agentic_runtime=AgentRuntimeSettingsStore(tmp_path / "runtime.json"),
        workspace_root=workspaces_base,
    )
    ws_root = resolve_workspace(conv_id, managed_root=services.managed_root_for("local-user"), local_root=None).root
    ws_root.mkdir(parents=True, exist_ok=True)

    resolved_callbacks: list[dict[str, Any]] = []

    def _on_resolved(rec: dict[str, Any]) -> None:
        resolved_callbacks.append(rec)
        chat_store.record_permission_resolved(
            conversation_id=conv_id,
            turn_id=turn_id,
            request_id=str(rec.get("request_id") or ""),
            tool_name=str(rec.get("tool_name") or ""),
            decision=str(rec.get("decision") or "deny"),
            channel=str(rec.get("channel") or "timeout"),
            actor_kind="system",
            layer=str(rec.get("channel") or "timeout"),
            reason=str(rec.get("resolution_reason") or ""),
            user_id="local-user",
        )

    broker = ToolPermissionBroker(ws_root, on_resolved=_on_resolved)

    # 1. Timeout notifies on_resolved and cleans up disk file.
    timed_out = broker.request_and_wait(
        tool_name="run_command",
        arguments={"command": "npx supabase projects api-keys"},
        conversation_id=conv_id,
        turn_id=turn_id,
        poll_interval_seconds=0.01,
        timeout_seconds=0.03,
    )
    assert timed_out["status"] == "timed_out"
    assert timed_out["decision"] == "deny"
    assert timed_out["channel"] == "timeout"
    assert len(resolved_callbacks) == 1
    assert resolved_callbacks[0]["request_id"] == timed_out["request_id"]
    assert not broker.request_path(timed_out["request_id"]).exists()

    # 2. Cancellation notifies on_resolved as well.
    cancelled_res = broker.request_and_wait(
        tool_name="run_command",
        arguments={"command": "npm publish"},
        conversation_id=conv_id,
        turn_id=turn_id,
        cancelled=lambda: True,
        poll_interval_seconds=0.01,
        timeout_seconds=1.0,
    )
    assert cancelled_res["status"] == "cancelled"
    assert cancelled_res["channel"] == "cancelled"
    assert len(resolved_callbacks) == 2

    # 3. A resolved request whose file was subsequently cleaned up returns 409 already_resolved.
    chat_store.record_permission_resolved(
        conversation_id=conv_id,
        turn_id=turn_id,
        request_id="perm_answered_elsewhere",
        tool_name="run_command",
        decision="allow_once",
        channel="discord",
        actor_id="local-user",
        actor_kind="user",
        layer="human_approval",
        user_id="local-user",
    )

    app = create_app(services)
    client = TestClient(app)
    headers = {"Authorization": "Bearer pat-local"}

    # Timed-out request in THIS turn -> 409 permission_request_expired
    expired_resp = client.post(
        f"/v1/conversations/{conv_id}/turns/{turn_id}/tool-permission",
        headers=headers,
        json={"request_id": timed_out["request_id"], "decision": "allow_once"},
    )
    assert expired_resp.status_code == 409
    assert expired_resp.json()["error"]["code"] == "permission_request_expired"

    # Answered request in THIS turn -> 409 permission_request_already_resolved
    answered_resp = client.post(
        f"/v1/conversations/{conv_id}/turns/{turn_id}/tool-permission",
        headers=headers,
        json={"request_id": "perm_answered_elsewhere", "decision": "deny"},
    )
    assert answered_resp.status_code == 409
    assert answered_resp.json()["error"]["code"] == "permission_request_already_resolved"

    # Wrong turn_id or unknown request_id STILL returns 404 (R-21: zero existence leak)
    wrong_turn_resp = client.post(
        f"/v1/conversations/{conv_id}/turns/turn-wrong/tool-permission",
        headers=headers,
        json={"request_id": timed_out["request_id"], "decision": "allow_once"},
    )
    assert wrong_turn_resp.status_code == 404
    unknown_resp = client.post(
        f"/v1/conversations/{conv_id}/turns/{turn_id}/tool-permission",
        headers=headers,
        json={"request_id": "perm_never_existed", "decision": "allow_once"},
    )
    assert unknown_resp.status_code == 404

