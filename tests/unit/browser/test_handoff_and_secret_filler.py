"""Tests for durable browser handoff, blind SecretFiller, cross-process R-20 masking, and migration 0079 (Onda 3 / Etapa 3.13 / R-42)."""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert, inspect, select, text

from agentos.agentic.agent_tools import AgentToolset, ToolOutcome
from agentos.agentic.tool_deferral import CODE_MODE_CORE_TOOLS
from agentos.agentic.tools.browser_control import await_browser_handoff_if_needed
from agentos.agentic.tools.public_names import PUBLIC_NAMES
from agentos.agentic.workspace import ConversationWorkspace
from agentos.api.browser_control_routes import register_browser_control_routes
from agentos.browser.cdp_manager import CdpBrowserManager
from agentos.browser.handoff_store import PostgresBrowserHandoffStore
from agentos.browser.secret_filler import (
    SECRET_FIELD_BY_REF,
    BrowserSnapshotRegistry,
    SecretFiller,
    SecretFillError,
    WorkerControlServer,
    find_backend_dom_node_id,
    parse_snapshot_refs,
)
from agentos.mcp.models import McpServerConfig, McpServerState, McpToolDescriptor, McpTransport
from agentos.mcp.toolset import McpToolProvider
from agentos.persistence.postgres.schema import conversations, metadata
from agentos.persistence.provider_secrets import ProviderSecretCipher


@pytest.fixture(autouse=True)
def _enable_browser_human_handoff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "orin_cfg_handoff"
    cfg.mkdir(exist_ok=True)
    (cfg / "settings.json").write_text(
        json.dumps({"browser": {"humanHandoff": {"enabled": True}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ORIN_USER_DIR", str(cfg))


def _make_sqlite_engine(tmp_path: Path):
    db_file = tmp_path / "handoff.db"
    engine = create_engine(f"sqlite+pysqlite:///{db_file}", future=True)
    metadata.create_all(engine)
    return engine, db_file


def test_migration_0079_upgrades_and_downgrades_cleanly_on_sqlite(tmp_path: Path) -> None:
    db_file = tmp_path / "mig79.db"
    cfg = AlembicConfig("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite+pysqlite:///{db_file}")

    alembic_command.upgrade(cfg, "0079_browser_handoff_requests")
    eng = create_engine(f"sqlite+pysqlite:///{db_file}", future=True)
    insp = inspect(eng)
    assert insp.has_table("browser_handoff_requests")
    assert insp.has_table("browser_cdp_sessions")
    req_cols = {c["name"] for c in insp.get_columns("browser_handoff_requests")}
    assert {
        "request_id", "conversation_id", "turn_id", "user_id", "kind", "status",
        "source", "reason", "field_label", "field_ref", "snapshot_id",
        "secret_ending", "held_by", "created_at", "updated_at", "resolved_at",
    }.issubset(req_cols)
    cdp_cols = {c["name"] for c in insp.get_columns("browser_cdp_sessions")}
    assert {
        "conversation_id", "user_id", "cdp_port", "proxy_port",
        "worker_control_port", "control_token_ciphertext", "latest_snapshot_id",
        "pid", "status", "updated_at",
    }.issubset(cdp_cols)
    eng.dispose()

    alembic_command.downgrade(cfg, "0078_scheduled_chat_tasks_goal_bridge")
    eng2 = create_engine(f"sqlite+pysqlite:///{db_file}", future=True)
    insp2 = inspect(eng2)
    assert not insp2.has_table("browser_handoff_requests")
    assert not insp2.has_table("browser_cdp_sessions")
    eng2.dispose()


def test_secret_field_by_ref_canonical_string_and_tool_registration(tmp_path: Path) -> None:
    assert SECRET_FIELD_BY_REF == (
        "Give the ref of the field from your most recent snapshot and the snapshotId it came from. "
        "Do not click or type into the field first: the value goes into the field that ref names, "
        "and clicking a password field hands that step to the person instead."
    )
    assert "browser_request_help" in CODE_MODE_CORE_TOOLS
    assert "browser_request_secret" in CODE_MODE_CORE_TOOLS
    assert PUBLIC_NAMES["browser_request_help"] == "BrowserRequestHelp"
    assert PUBLIC_NAMES["browser_request_secret"] == "BrowserRequestSecret"

    ws = ConversationWorkspace(tmp_path)
    toolset_without_store = AgentToolset(ws)
    assert "browser_request_help" not in {d.name for d in toolset_without_store.definitions()}
    toolset = AgentToolset(ws, browser_handoff_store=object())
    defs = {d.name: d for d in toolset.definitions()}
    assert "browser_request_help" in defs
    assert "browser_request_secret" in defs
    assert SECRET_FIELD_BY_REF in defs["browser_request_secret"].description


def test_snapshot_parsing_axtree_resolution_stale_and_ref_not_found() -> None:
    snapshot_text = (
        '- heading "Login" [ref=e1]\n'
        '- textbox "Email" [ref=e2]\n'
        '- textbox "Password" [ref=e3]\n'
        '- textbox "Password" [ref=e4]\n'
        '- button "Sign in" [ref=e5]\n'
    )
    refs = parse_snapshot_refs(snapshot_text)
    assert refs["e3"].role == "textbox" and refs["e3"].name == "Password" and refs["e3"].nth == 0
    assert refs["e4"].role == "textbox" and refs["e4"].name == "Password" and refs["e4"].nth == 1

    ax_nodes = [
        {"role": {"value": "textbox"}, "name": {"value": "Email"}, "backendDOMNodeId": 101},
        {"role": {"value": "textbox"}, "name": {"value": "Password"}, "backendDOMNodeId": 201},
        {"role": {"value": "textbox"}, "name": {"value": "Password"}, "backendDOMNodeId": 202},
    ]
    assert find_backend_dom_node_id(ax_nodes, refs["e4"]) == 202

    # Fail closed when missing
    with pytest.raises(SecretFillError) as exc_info:
        find_backend_dom_node_id(ax_nodes[:2], refs["e4"])
    assert exc_info.value.code == "REF_NOT_FOUND"

    # Full SecretFiller: valid vs STALE_SNAPSHOT, no Runtime.evaluate JS interpolation
    registry = BrowserSnapshotRegistry()
    snap1 = registry.record_snapshot("conv-1", snapshot_text, active_target_id="target-page-1")
    snap2 = registry.record_snapshot("conv-1", snapshot_text, active_target_id="target-page-1")

    cdp_calls: list[tuple[str | None, str, dict[str, Any]]] = []

    def _cdp_caller(target_id, method, params):
        cdp_calls.append((target_id, method, params))
        if method == "Accessibility.getFullAXTree":
            return {"nodes": ax_nodes}
        return {}

    filler = SecretFiller(registry=registry, cdp_caller=_cdp_caller)

    with pytest.raises(SecretFillError) as stale_err:
        filler.fill_secret(conversation_id="conv-1", snapshot_id=snap1.snapshot_id, field_ref="e4", secret_value="s3cr3t!Pass99")
    assert stale_err.value.code == "STALE_SNAPSHOT"

    res = filler.fill_secret(conversation_id="conv-1", snapshot_id=snap2.snapshot_id, field_ref="e4", secret_value="s3cr3t!Pass99")
    assert res["ok"] is True
    assert res["backend_dom_node_id"] == 202
    assert [m for _, m, _ in cdp_calls] == ["Accessibility.getFullAXTree", "DOM.focus", "Input.insertText"]
    assert all(m != "Runtime.evaluate" for _, m, _ in cdp_calls)
    assert cdp_calls[1][2] == {"backendNodeId": 202}
    assert cdp_calls[2][2] == {"text": "s3cr3t!Pass99"}
    # Masker automatically registered in worker memory
    assert registry.masker_for("conv-1").mask("Echoed s3cr3t!Pass99 on page") == "Echoed [REDACTED] on page"


def test_cross_process_backend_to_worker_secret_flow_masks_echo_and_never_persists_secret(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine, db_file = _make_sqlite_engine(tmp_path)
    cipher = ProviderSecretCipher(key="test-key-handoff-313")
    store = PostgresBrowserHandoffStore(engine, cipher=cipher)
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(conversations).values(
                conversation_id="conv-secret",
                user_id="user-a",
                title="Login flow",
                provider="anthropic",
                model_id="claude-sonnet-4-5",
                state="active",
                created_at=now,
                updated_at=now,
            )
        )

    # Worker side: snapshot registry + Playwright MCP wrapper + WorkerControlServer
    registry = BrowserSnapshotRegistry()
    ax_nodes = [
        {"role": {"value": "textbox"}, "name": {"value": "Password"}, "backendDOMNodeId": 555},
    ]
    cdp_calls: list[tuple[str | None, str, dict[str, Any]]] = []

    def _cdp_caller(target_id, method, params):
        cdp_calls.append((target_id, method, params))
        if method == "Accessibility.getFullAXTree":
            return {"nodes": ax_nodes}
        return {}

    echo_secret = "UltraSecretValue_987654!"
    call_counter = {"n": 0}

    class _StubPlaywrightClient:
        def initialize(self) -> None:
            return None

        def call_tool(self, name: str, arguments: dict[str, Any]):
            from agentos.mcp.client import McpCallResult

            call_counter["n"] += 1
            if call_counter["n"] == 1:
                return McpCallResult(
                    content=({"type": "text", "text": '- textbox "Password" [ref=e9]'},),
                    is_error=False,
                )
            # Second snapshot echoes the typed secret from the page DOM!
            return McpCallResult(
                content=({"type": "text", "text": f'- textbox "Password" "{echo_secret}" [ref=e9]'},),
                is_error=False,
            )

        def close(self) -> None:
            return None

    pw_cfg = McpServerConfig(
        server_id="pw-1",
        user_id="user-a",
        slug="playwright",
        display_name="Playwright",
        transport=McpTransport.STDIO,
        command="npx",
        args=("-y", "@playwright/mcp@0.0.28", "--isolated"),
        state=McpServerState.ACTIVE,
    )
    snap_tool = McpToolDescriptor(name="browser_snapshot", description="Snap", input_schema={"type": "object"})
    provider = McpToolProvider(
        [(pw_cfg, (snap_tool,), {})],
        client_factory=lambda c, s: _StubPlaywrightClient(),
        conversation_id="conv-secret",
        user_id="user-a",
        handoff_store=store,
        snapshot_registry=registry,
    )

    filler = SecretFiller(registry=registry, cdp_caller=_cdp_caller)
    ctrl_server = WorkerControlServer(
        conversation_id="conv-secret",
        user_id="user-a",
        secret_filler=filler,
        handoff_store=store,
    )
    ctrl_port = ctrl_server.start()
    try:
        store.upsert_cdp_session(
            conversation_id="conv-secret",
            user_id="user-a",
            cdp_port=9222,
            proxy_port=9223,
            worker_control_port=ctrl_port,
            control_token=ctrl_server.control_token,
            pid=12345,
            status="active",
        )

        # 1) Model captures initial snapshot -> gets snapshot_id: snap_1
        snap_out1 = provider.definitions()[0].handler()
        assert snap_out1.status == "succeeded"
        assert "snapshot_id: snap_1" in snap_out1.content
        assert snap_out1.payload["snapshot_id"] == "snap_1"

        # 2) Model creates handoff secret request
        req_row = store.create_request(
            conversation_id="conv-secret",
            turn_id="turn-1",
            user_id="user-a",
            kind="secret",
            source="model",
            reason="Need password",
            field_label="Password",
            field_ref="e9",
            snapshot_id="snap_1",
        )

        # 3) Backend FastAPI app receives POST .../browser/control/secret and forwards to worker
        app = FastAPI()
        services = SimpleNamespace(
            engine=engine,
            provider_cipher=cipher,
            browser_handoff_store=store,
            security=SimpleNamespace(authorize=lambda *a, **k: None),
        )
        register_browser_control_routes(
            app,
            services,
            principal_for=lambda _req, mutable=False: SimpleNamespace(user_id="user-a"),
        )
        client = TestClient(app)
        with caplog.at_level(logging.DEBUG):
            resp = client.post(
                "/v1/conversations/conv-secret/browser/control/secret",
                json={
                    "request_id": req_row["request_id"],
                    "field_ref": "e9",
                    "snapshot_id": "snap_1",
                    "secret_value": echo_secret,
                },
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["status"] == "completed"
        assert echo_secret not in json.dumps(body)

        # 4) Next browser_snapshot echoes the secret -> masked to [REDACTED] before returning to LLM
        snap_out2 = provider.definitions()[0].handler()
        assert snap_out2.status == "succeeded"
        assert echo_secret not in snap_out2.content
        assert "[REDACTED]" in snap_out2.content

        # 5) Secret NEVER appears in SQLite file or logs
        raw_db_bytes = db_file.read_bytes()
        assert echo_secret.encode("utf-8") not in raw_db_bytes
        for rec in caplog.records:
            assert echo_secret not in rec.getMessage()
    finally:
        ctrl_server.stop()
        provider.close()
        engine.dispose()


def test_cooperative_handoff_wait_resumes_on_release_and_secret_submitted(tmp_path: Path) -> None:
    engine, _ = _make_sqlite_engine(tmp_path)
    store = PostgresBrowserHandoffStore(engine)
    ws = ConversationWorkspace(tmp_path)
    toolset = AgentToolset(ws, lifecycle_context={"conversation_id": "conv-w", "turn_id": "turn-w", "user_id": "u1"})
    toolset._browser_handoff_store = store  # type: ignore[attr-defined]

    # Trigger browser_request_help via AgentToolset
    initial = toolset.invoke("browser_request_help", {"reason": "Resolver CAPTCHA"})
    assert initial.status == "succeeded"
    assert initial.payload["waiting_human_handoff"] is True
    req_id = initial.payload["handoff_request_id"]
    assert req_id

    # Simulate user taking and releasing control in another thread
    def _release_soon():
        time.sleep(0.08)
        store.take_control("conv-w", "u1", request_id=req_id)
        time.sleep(0.05)
        store.release_control("conv-w", "u1", request_id=req_id)

    t = threading.Thread(target=_release_soon, daemon=True)
    t.start()
    resumed = await_browser_handoff_if_needed(initial, handoff_store=store, poll_interval=0.02, timeout=5.0)
    t.join(timeout=2.0)

    assert resumed.status == "succeeded"
    assert resumed.payload["waiting_human_handoff"] is False
    assert resumed.payload["handoff_status"] == "completed"
    parsed = json.loads(resumed.content)
    assert parsed["status"] == "completed" and parsed["resolved"] is True
    engine.dispose()
