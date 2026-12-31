"""Unit tests for subagent mode, health check, paginated transcript, background tasks, and enriched agent-runs routes."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import event, insert, text

from agentos.agentic.agent_run_persistence import AgentRunRecorder
from agentos.agentic.background_agents import BACKGROUND_AGENTS, BackgroundAgentEntry
from agentos.agentic.background_watchdog import (
    clear_for_tests as clear_watchdog_for_tests,
)
from agentos.agentic.settings import AgentRuntimeSettingsStore
from agentos.agentic.workspace import _directory_name
from agentos.api.gateway import ApiServices, create_app
from agentos.api.security import AuthenticatedPrincipal, InMemorySecurityService
from agentos.conversations.chat import ChatApplication, PostgresChatStore
from agentos.conversations.subagent_views import (
    _build_transcript_events_query,
    _read_prompt_from_history_file,
)
from agentos.persistence.postgres.conversation_agents import ConversationAgentStore
from agentos.persistence.postgres.schema import conversation_activity_events, metadata
from agentos.persistence.sqlite import create_local_engine
from agentos.process_identity import process_created


@pytest.fixture(autouse=True)
def _clean_state():
    BACKGROUND_AGENTS.clear_for_tests()
    clear_watchdog_for_tests()
    yield
    BACKGROUND_AGENTS.clear_for_tests()
    clear_watchdog_for_tests()


def _setup_api(tmp_path: Path):
    db_path = tmp_path / "subagent_routes.db"
    engine = create_local_engine(f"sqlite:///{db_path.as_posix()}")
    metadata.create_all(engine)
    store = PostgresChatStore(engine)
    chat_app = ChatApplication(store)
    security = InMemorySecurityService()
    security.add_pat(
        "pat-u1",
        AuthenticatedPrincipal(user_id="user-1", credential_ref="pat-1", scopes=frozenset({"api"})),
    )
    security.add_pat(
        "pat-u2",
        AuthenticatedPrincipal(user_id="user-2", credential_ref="pat-2", scopes=frozenset({"api"})),
    )
    ws_root = tmp_path / "workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    app = create_app(
        ApiServices(
            security=security,
            conversation_application=chat_app,
            agentic_runtime=AgentRuntimeSettingsStore(tmp_path / "runtime.json"),
            workspace_root=ws_root,
        )
    )
    return engine, store, chat_app, ws_root, TestClient(app)


def test_subagents_mode_get_put_release_and_isolation(tmp_path: Path) -> None:
    engine, _store, chat_app, _ws_root, client = _setup_api(tmp_path)
    try:
        c1 = chat_app.create(
            user_id="user-1",
            message="test mode",
            provider="openai",
            model_id="gpt-4o",
            idempotency_key="idem-mode-1",
        )
        conv1 = c1.conversation_id

        # GET default mode -> exact ConversationSubagentModeResponse contract
        res_get = client.get(f"/v1/conversations/{conv1}/subagents/mode", headers={"Authorization": "Bearer pat-u1"})
        assert res_get.status_code == 200, res_get.text
        body = res_get.json()
        assert set(body.keys()) == {
            "conversation_id",
            "mode",
            "default_mode",
            "has_active_wait",
            "running_subagents",
            "stalled_subagents",
            "failed_subagents",
            "watchdog_active",
            "last_watchdog_check_at",
        }
        assert body["conversation_id"] == conv1
        assert body["mode"] == "background"
        assert body["default_mode"] == "background"
        assert body["has_active_wait"] is False
        assert body["running_subagents"] == 0
        assert body["stalled_subagents"] == 0
        assert body["failed_subagents"] == 0
        assert isinstance(body["watchdog_active"], bool)
        assert body["last_watchdog_check_at"] is None

        # PUT background when NO turn or waiter is active must NOT leave stale release flag
        res_bg_idle = client.put(
            f"/v1/conversations/{conv1}/subagents/mode",
            json={"mode": "background"},
            headers={"Authorization": "Bearer pat-u1"},
        )
        assert res_bg_idle.status_code == 200, res_bg_idle.text
        bg_idle_body = res_bg_idle.json()
        assert bg_idle_body["released_wait"] is False
        assert BACKGROUND_AGENTS.is_release_requested(conv1) is False

        # When a turn is active, switching to background sets release flag, and switching back to inline clears it
        BACKGROUND_AGENTS.begin_turn(conv1)
        try:
            res_bg_active = client.put(
                f"/v1/conversations/{conv1}/subagents/mode",
                json={"mode": "background"},
                headers={"Authorization": "Bearer pat-u1"},
            )
            assert res_bg_active.status_code == 200
            assert BACKGROUND_AGENTS.is_release_requested(conv1) is True

            res_inline = client.put(
                f"/v1/conversations/{conv1}/subagents/mode",
                json={"mode": "inline"},
                headers={"Authorization": "Bearer pat-u1"},
            )
            assert res_inline.status_code == 200, res_inline.text
            inline_body = res_inline.json()
            assert inline_body["mode"] == "inline"
            assert inline_body["released_wait"] is False
            assert BACKGROUND_AGENTS.is_release_requested(conv1) is False
        finally:
            BACKGROUND_AGENTS.end_turn(conv1)

        # Start an active wait thread to prove PUT with release_waiting=True wakes it immediately
        BACKGROUND_AGENTS.register(
            BackgroundAgentEntry(
                agent_id="agent:wait-1",
                conversation_id=conv1,
                name="waiter",
                output_file="",
                status="running",
                started_at=time.monotonic(),
                finished_at=None,
                summary="",
                cancel=threading.Event(),
                future=None,
            )
        )
        wait_done = threading.Event()

        def _waiter() -> None:
            BACKGROUND_AGENTS.wait_any(conv1, timeout=5.0, cancelled=lambda: False)
            wait_done.set()

        wt = threading.Thread(target=_waiter, daemon=True)
        wt.start()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not BACKGROUND_AGENTS.has_active_wait(conv1):
            time.sleep(0.01)
        assert BACKGROUND_AGENTS.has_active_wait(conv1) is True

        res_bg = client.put(
            f"/v1/conversations/{conv1}/subagents/mode",
            json={"mode": "background", "release_waiting": True},
            headers={"Authorization": "Bearer pat-u1"},
        )
        assert res_bg.status_code == 200, res_bg.text
        res_bg_body = res_bg.json()
        assert res_bg_body["mode"] == "background"
        assert res_bg_body["released_wait"] is True
        assert res_bg_body["running_subagents"] == 1
        assert wait_done.wait(timeout=2.0)
        wt.join(timeout=1.0)

        # Invalid mode -> 422
        bad = client.put(
            f"/v1/conversations/{conv1}/subagents/mode",
            json={"mode": "bogus"},
            headers={"Authorization": "Bearer pat-u1"},
        )
        assert bad.status_code == 422

        # Other user -> 404 on GET and PUT
        assert client.get(f"/v1/conversations/{conv1}/subagents/mode", headers={"Authorization": "Bearer pat-u2"}).status_code == 404
        assert client.put(
            f"/v1/conversations/{conv1}/subagents/mode",
            json={"mode": "background"},
            headers={"Authorization": "Bearer pat-u2"},
        ).status_code == 404
    finally:
        engine.dispose()


def test_check_health_route_and_enriched_agent_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runs_dir = tmp_path / "agent-runs"
    monkeypatch.setenv("ORIN_AGENT_RUNS_DIR", str(runs_dir))
    monkeypatch.setenv("ORIN_SUBAGENT_STALL_SECONDS", "1.0")

    engine, _store, chat_app, _ws_root, client = _setup_api(tmp_path)
    try:
        c1 = chat_app.create(
            user_id="user-1",
            message="check health",
            provider="openai",
            model_id="gpt-4o",
            idempotency_key="idem-health-1",
        )
        conv1 = c1.conversation_id
        agents = ConversationAgentStore(engine, conversation_id=conv1, user_id="user-1")
        rec = agents.create("auditor-neon", "Revisor técnico", parent_agent_id=f"agent:{conv1}:main")
        aid = str(rec["agent_id"])

        recorder = AgentRunRecorder(engine, runs_dir=runs_dir)
        recorder.start(
            agent_id=aid,
            user_id="user-1",
            conversation_id=conv1,
            turn_id=c1.turn_id,
            parent_agent_id=f"agent:{conv1}:main",
            subagent_type="general",
            provider="openai",
            model_id="gpt-4o",
            task="Revisar código",
            state="running",
        )

        # Register an idle entry older than threshold (1.0s) AND a dead_worker entry
        BACKGROUND_AGENTS.register(
            BackgroundAgentEntry(
                agent_id=aid,
                conversation_id=conv1,
                name="auditor-neon",
                output_file="",
                status="running",
                started_at=time.monotonic() - 5.0,
                finished_at=None,
                summary="",
                cancel=threading.Event(),
                future=None,
            )
        )
        from concurrent.futures import Future

        crashed_future: Future[object] = Future()
        crashed_future.set_exception(RuntimeError("boom"))
        dead_id = f"agent:{conv1}:dead-1"
        BACKGROUND_AGENTS.register(
            BackgroundAgentEntry(
                agent_id=dead_id,
                conversation_id=conv1,
                name="dead-neon",
                output_file="",
                status="running",
                started_at=time.monotonic(),
                finished_at=None,
                summary="",
                cancel=threading.Event(),
                future=crashed_future,
            )
        )

        # POST check-health -> matches SubagentHealthCheckResponse contract
        res = client.post(
            f"/v1/conversations/{conv1}/subagents/check-health",
            headers={"Authorization": "Bearer pat-u1"},
        )
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["conversation_id"] == conv1
        assert data["checked"] == 2
        assert data["stalled"] == [aid]
        assert data["dead"] == [dead_id]
        assert data["alerts_triggered"] == 2
        assert len(data["alerts_sent"]) == 2

        # GET /subagents/mode now reports stalled=1, failed=1, watchdog_active=True and last_watchdog_check_at
        mode_after = client.get(
            f"/v1/conversations/{conv1}/subagents/mode",
            headers={"Authorization": "Bearer pat-u1"},
        ).json()
        assert mode_after["stalled_subagents"] == 1
        assert mode_after["failed_subagents"] == 1
        assert mode_after["running_subagents"] == 0
        assert mode_after["watchdog_active"] is True
        assert isinstance(mode_after["last_watchdog_check_at"], str) and mode_after["last_watchdog_check_at"]

        # Enriched GET /agent-runs includes health, idle_seconds, name, description, last_watchdog_alert_at
        runs_res = client.get(
            f"/v1/conversations/{conv1}/agent-runs",
            headers={"Authorization": "Bearer pat-u1"},
        )
        assert runs_res.status_code == 200, runs_res.text
        runs = runs_res.json()["runs"]
        assert len(runs) == 1
        item = runs[0]
        assert item["agent_id"] == aid
        assert item["name"] == "auditor-neon"
        assert item["description"] == "Revisor técnico"
        assert item["health"] == "stalled"
        assert isinstance(item["idle_seconds"], float)
        assert item["last_watchdog_alert_at"] is not None

        # Other user -> 404
        assert client.post(
            f"/v1/conversations/{conv1}/subagents/check-health",
            headers={"Authorization": "Bearer pat-u2"},
        ).status_code == 404
    finally:
        engine.dispose()


def test_agent_transcript_pagination_filtering_grouping_and_full_event(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runs_dir = tmp_path / "agent-runs"
    monkeypatch.setenv("ORIN_AGENT_RUNS_DIR", str(runs_dir))

    engine, _store, chat_app, ws_root, client = _setup_api(tmp_path)
    try:
        c1 = chat_app.create(
            user_id="user-1",
            message="transcript test",
            provider="openai",
            model_id="gpt-4o",
            idempotency_key="idem-transcript-1",
        )
        conv1 = c1.conversation_id
        agents = ConversationAgentStore(engine, conversation_id=conv1, user_id="user-1")
        rec = agents.create("coder-1", "Implementador", parent_agent_id=f"agent:{conv1}:main")
        aid = str(rec["agent_id"])

        # Write output report file inside the conversation workspace
        conv_dir = ws_root / _directory_name(conv1)
        out_rel = f".orin/agent-outputs/{aid.replace(':', '_')}.md"
        out_file = conv_dir / out_rel
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text("# Relatório Final\nTudo implementado com sucesso.", encoding="utf-8")

        recorder = AgentRunRecorder(engine, runs_dir=runs_dir)
        recorder.start(
            agent_id=aid,
            user_id="user-1",
            conversation_id=conv1,
            turn_id=c1.turn_id,
            parent_agent_id=f"agent:{conv1}:main",
            subagent_type="general",
            provider="openai",
            model_id="gpt-4o",
            task="Implementar API",
            state="completed",
            result_ref=out_rel,
        )

        huge_output = "LINE_DATA_" + ("X" * 5000)
        base_ts = datetime.now(UTC) - timedelta(minutes=2)
        seq = 1

        def _insert_evt(etype: str, summary: str, payload: dict) -> int:
            nonlocal seq
            with engine.begin() as conn:
                res = conn.execute(
                    insert(conversation_activity_events).values(
                        event_id=f"evt-{seq}",
                        conversation_id=conv1,
                        user_id="user-1",
                        workspace_id=conv1,
                        turn_id=c1.turn_id,
                        execution_id="exec-1",
                        agent_id=aid,
                        parent_agent_id=f"agent:{conv1}:main",
                        event_type=etype,
                        sequence=seq,
                        summary=summary,
                        payload=payload,
                        visibility="public",
                        created_at=base_ts + timedelta(seconds=seq),
                    )
                )
                row_id = int(res.inserted_primary_key[0])
            seq += 1
            return row_id

        _insert_evt("agent.message_sent", "Tarefa enviada", {"task": "Implementar feature X"})
        _insert_evt("agent.message_delivered", "Mensagem entregue", {"message": "Foque nos testes"})
        # Noise events that MUST be excluded
        _insert_evt("tool.requested", "req", {"tool_name": "read_file"})
        _insert_evt("tool.progressed", "prog", {"output_tail": "noise"})
        _insert_evt("context.updated", "ctx", {"tokens": 100})
        _insert_evt("agent.progress", "p", {"tool_calls": 1})
        _insert_evt("artifact.created", "art", {"path": "x.png"})

        # Consecutive thought deltas (must coalesce into 1 block)
        _insert_evt("agent.thought_delta", "Pensando", {"delta": "Analisando "})
        _insert_evt("agent.thought_delta", "Pensando", {"delta": "arquitetura."})

        # Tool started + tool finished with huge output
        _insert_evt("tool.started", "Rodando pytest", {"tool_name": "run_command", "command": "pytest -q"})
        tool_fin_id = _insert_evt(
            "tool.finished",
            "pytest concluído",
            {
                "tool_name": "run_command",
                "status": "succeeded",
                "duration_ms": 1234,
                "tool_arguments": {"command": "pytest -q", "note": "A" * 600},
                "output": huge_output,
            },
        )
        _insert_evt("agent.stalled", "Sem atividade", {"kind": "stalled", "reason": "Idle 185s", "current_tool": "run_command"})
        _insert_evt("turn.failed", "Falha transitória", {"error": "Timeout temporário"})

        # Consecutive assistant deltas (must coalesce into 1 block)
        _insert_evt("assistant.delta", "Delta", {"delta": "Tudo "})
        _insert_evt("assistant.delta", "Delta", {"delta": "pronto!"})
        _insert_evt("agent.message_received", "Relatório recebido", {"content": "Entrega concluída"})
        _insert_evt("turn.completed", "Concluído", {"status": "completed"})

        # 1) Full transcript (exact SubagentTranscriptResponse & SubagentTranscriptEntry contract)
        res = client.get(
            f"/v1/conversations/{conv1}/agents/{aid}/transcript",
            params={"limit": 60},
            headers={"Authorization": "Bearer pat-u1"},
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert set(body.keys()) == {
            "conversation_id",
            "agent_id",
            "name",
            "subagent_type",
            "state",
            "health",
            "idle_seconds",
            "current_tool",
            "last_activity_at",
            "tool_calls",
            "input_tokens",
            "output_tokens",
            "model_id",
            "provider",
            "prompt",
            "result_text",
            "output_file",
            "entries",
            "has_more",
            "oldest_id",
            "newest_id",
        }
        assert body["name"] == "coder-1"
        assert body["subagent_type"] == "general"
        assert body["state"] == "completed"
        assert body["health"] == "completed"
        assert body["provider"] == "openai"
        assert body["model_id"] == "gpt-4o"
        assert body["prompt"] == "Implementar feature X"
        assert "Tudo implementado com sucesso." in body["result_text"]
        assert body["output_file"] == out_rel

        entries = body["entries"]
        allowed_kinds = {"prompt", "thought", "text", "tool", "status", "alert", "result"}
        expected_entry_keys = {
            "id",
            "event_type",
            "kind",
            "created_at",
            "title",
            "tool_name",
            "status",
            "duration_ms",
            "input_preview",
            "output_preview",
            "output_truncated",
            "error",
        }
        for item in entries:
            assert set(item.keys()) == expected_entry_keys
            assert item["kind"] in allowed_kinds

        etypes = [(e["event_type"], e["kind"]) for e in entries]
        assert etypes == [
            ("agent.message_sent", "prompt"),
            ("agent.message_delivered", "prompt"),
            ("agent.thought_delta", "thought"),
            ("tool.started", "tool"),
            ("tool.finished", "tool"),
            ("agent.stalled", "alert"),
            ("turn.failed", "alert"),
            ("assistant.delta", "text"),
            ("agent.message_received", "result"),
            ("turn.completed", "status"),
        ]
        # Verify coalescing uses output_preview + title matching frontend contract
        thought_entry = entries[2]
        assert thought_entry["title"] == "Pensamento"
        assert thought_entry["output_preview"] == "Analisando arquitetura."
        assert thought_entry["output_truncated"] is False
        assistant_entry = entries[7]
        assert assistant_entry["title"] == "Resposta"
        assert assistant_entry["output_preview"] == "Tudo pronto!"
        assert assistant_entry["output_truncated"] is False
        # Verify alert & result mappings
        stalled_entry = entries[5]
        assert stalled_entry["kind"] == "alert"
        assert stalled_entry["error"] == "Idle 185s"
        assert stalled_entry["output_preview"] == "Idle 185s"
        failed_entry = entries[6]
        assert failed_entry["kind"] == "alert"
        assert failed_entry["error"] == "Timeout temporário"
        result_entry = entries[8]
        assert result_entry["kind"] == "result"
        assert result_entry["output_preview"] == "Entrega concluída"
        # Verify tool preview truncation
        tool_entry = entries[4]
        assert tool_entry["tool_name"] == "run_command"
        assert tool_entry["duration_ms"] == 1234
        assert len(tool_entry["input_preview"]) <= 400
        assert len(tool_entry["output_preview"]) == 2400
        assert tool_entry["output_truncated"] is True

        # 2) Pagination with limit=2 and before_id
        page_latest = client.get(
            f"/v1/conversations/{conv1}/agents/{aid}/transcript",
            params={"limit": 2},
            headers={"Authorization": "Bearer pat-u1"},
        ).json()
        assert len(page_latest["entries"]) == 2
        assert page_latest["has_more"] is True
        assert [e["event_type"] for e in page_latest["entries"]] == ["agent.message_received", "turn.completed"]

        page_older = client.get(
            f"/v1/conversations/{conv1}/agents/{aid}/transcript",
            params={"limit": 2, "before_id": page_latest["oldest_id"]},
            headers={"Authorization": "Bearer pat-u1"},
        ).json()
        assert [e["event_type"] for e in page_older["entries"]] == ["turn.failed", "assistant.delta"]
        assert page_older["has_more"] is True

        # 3) Incremental polling with after_id skips sent_evt/recv_evt SQL queries and returns str prompt
        executed_sql: list[str] = []

        def _capture_sql(_conn, _cursor, statement, _parameters, _context, _executemany):
            executed_sql.append(str(statement))

        event.listen(engine, "before_cursor_execute", _capture_sql)
        try:
            page_after = client.get(
                f"/v1/conversations/{conv1}/agents/{aid}/transcript",
                params={"limit": 10, "after_id": tool_fin_id},
                headers={"Authorization": "Bearer pat-u1"},
            ).json()
        finally:
            event.remove(engine, "before_cursor_execute", _capture_sql)
        assert [e["event_type"] for e in page_after["entries"]] == [
            "agent.stalled",
            "turn.failed",
            "assistant.delta",
            "agent.message_received",
            "turn.completed",
        ]
        assert page_after["prompt"] == ""
        assert not any("agent.message_sent" in sql or "agent.message_received" in sql for sql in executed_sql)
        # Ensure we didn't run extra queries looking up single event_type = 'agent.message_sent'/'agent.message_received'
        assert sum(1 for sql in executed_sql if "conversation_activity_events" in sql) == 1

        # 4) Single event full output lookup via event_id skips sent_evt, recv_evt, history_path AND output_file
        executed_sql.clear()
        event.listen(engine, "before_cursor_execute", _capture_sql)
        try:
            full_evt_res = client.get(
                f"/v1/conversations/{conv1}/agents/{aid}/transcript",
                params={"event_id": tool_fin_id},
                headers={"Authorization": "Bearer pat-u1"},
            )
        finally:
            event.remove(engine, "before_cursor_execute", _capture_sql)
        assert full_evt_res.status_code == 200, full_evt_res.text
        full_body = full_evt_res.json()
        assert full_body["prompt"] == ""
        assert full_body["result_text"] == ""
        assert sum(1 for sql in executed_sql if "conversation_activity_events" in sql) == 1
        full_entry = full_body["entries"][0]
        assert full_entry["id"] == tool_fin_id
        assert full_entry["output_preview"] == huge_output
        assert full_entry["output_truncated"] is False

        # 5) Containment check in _read_prompt_from_history_file (blocks paths outside agent-runs/orin data)
        outside_file = tmp_path / "outside-secret.json"
        outside_file.write_text(json.dumps({"metadata": {"task": "SECRET"}}), encoding="utf-8")
        assert _read_prompt_from_history_file(str(outside_file)) is None

        inside_file = runs_dir / "valid-run.json"
        inside_file.parent.mkdir(parents=True, exist_ok=True)
        inside_file.write_text(json.dumps({"metadata": {"task": "Tarefa contida"}}), encoding="utf-8")
        assert _read_prompt_from_history_file(str(inside_file)) == "Tarefa contida"

        # 6) Empty prompt/result_text always return "" (never None)
        rec_empty = agents.create("empty-agent", "", parent_agent_id=f"agent:{conv1}:main")
        empty_res = client.get(
            f"/v1/conversations/{conv1}/agents/{rec_empty['agent_id']}/transcript",
            headers={"Authorization": "Bearer pat-u1"},
        )
        assert empty_res.status_code == 200
        assert empty_res.json()["prompt"] == ""
        assert empty_res.json()["result_text"] == ""

        # 7) Isolation: other user gets 404
        assert client.get(
            f"/v1/conversations/{conv1}/agents/{aid}/transcript",
            headers={"Authorization": "Bearer pat-u2"},
        ).status_code == 404
    finally:
        engine.dispose()


def test_transcript_sqlite_query_plan_uses_conversation_cursor_without_temp_btree(tmp_path: Path) -> None:
    db_path = tmp_path / "plan.db"
    engine = create_local_engine(f"sqlite:///{db_path.as_posix()}")
    metadata.create_all(engine)
    try:
        for label, stmt in [
            (
                "latest",
                _build_transcript_events_query(
                    conversation_id="conv-1",
                    user_id="user-1",
                    agent_id="agent:conv-1:a",
                    scan_limit=120,
                ),
            ),
            (
                "before_id",
                _build_transcript_events_query(
                    conversation_id="conv-1",
                    user_id="user-1",
                    agent_id="agent:conv-1:a",
                    scan_limit=120,
                    before_id=500,
                ),
            ),
            (
                "after_id",
                _build_transcript_events_query(
                    conversation_id="conv-1",
                    user_id="user-1",
                    agent_id="agent:conv-1:a",
                    scan_limit=120,
                    after_id=100,
                ),
            ),
        ]:
            compiled = stmt.compile(dialect=engine.dialect, compile_kwargs={"literal_binds": True})
            sql = str(compiled)
            assert "+conversation_activity_events.event_type" in sql, f"{label}: missing +event_type hint in {sql}"
            with engine.connect() as conn:
                plan_rows = conn.execute(text(f"EXPLAIN QUERY PLAN {sql}")).fetchall()
            plan_text = " | ".join(str(r[-1]) for r in plan_rows)
            assert "TEMP B-TREE" not in plan_text.upper(), f"{label}: unexpected TEMP B-TREE in plan: {plan_text}"
            assert "ix_conversation_activity_conversation_cursor" in plan_text, (
                f"{label}: expected ix_conversation_activity_conversation_cursor, got: {plan_text}"
            )
    finally:
        engine.dispose()


def test_background_tasks_list_stop_manifest_only_pid_reuse_and_isolation(tmp_path: Path) -> None:
    engine, _store, chat_app, ws_root, client = _setup_api(tmp_path)
    proc: subprocess.Popen[bytes] | None = None
    recycled_proc: subprocess.Popen[bytes] | None = None
    unverified_proc: subprocess.Popen[bytes] | None = None
    try:
        c1 = chat_app.create(
            user_id="user-1",
            message="bg tasks test",
            provider="openai",
            model_id="gpt-4o",
            idempotency_key="idem-bgtask-1",
        )
        conv1 = c1.conversation_id
        conv_dir = ws_root / _directory_name(conv1)
        logs_dir = conv_dir / ".orin" / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)

        # Spawn real lightweight sleeper child processes:
        # 1) proc: valid creation token -> running and stoppable
        # 2) recycled_proc: mismatched "created" token -> simulates PID reuse (must be fail-closed!)
        # 3) unverified_proc: missing "created" token -> stop must refuse to kill bare PID!
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        recycled_proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        unverified_proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        proc_created_token = process_created(proc.pid)
        assert proc_created_token is not None

        log_file = logs_dir / f"proc-{proc.pid}.log"
        log_file.write_text("\n".join(f"line {i}" for i in range(1, 45)), encoding="utf-8")

        manifest = {
            str(proc.pid): {
                "pid": proc.pid,
                "conversation_id": conv1,
                "command": "python -c sleep",
                "description": "sleeper job",
                "log_path": f".orin/logs/proc-{proc.pid}.log",
                "started_at": datetime.now(UTC).isoformat(),
                "created": proc_created_token,
            },
            str(recycled_proc.pid): {
                "pid": recycled_proc.pid,
                "conversation_id": conv1,
                "command": "old job whose pid was reused",
                "description": "recycled pid job",
                "started_at": (datetime.now(UTC) - timedelta(minutes=2)).isoformat(),
                "created": -999999999,
            },
            str(unverified_proc.pid): {
                "pid": unverified_proc.pid,
                "conversation_id": conv1,
                "command": "legacy record without created token",
                "description": "legacy bare pid",
                "started_at": (datetime.now(UTC) - timedelta(minutes=3)).isoformat(),
            },
            "999991": {
                "pid": 999991,
                "conversation_id": "other-conversation",
                "command": "other conv job",
                "description": "must be hidden",
                "started_at": datetime.now(UTC).isoformat(),
            },
            "999992": {
                "pid": 999992,
                "conversation_id": conv1,
                "command": "traversal log attempt",
                "description": "dead task",
                "log_path": "../../outside-secret.txt",
                "status": "completed",
                "exit_code": 0,
                "started_at": (datetime.now(UTC) - timedelta(minutes=5)).isoformat(),
                "stopped_at": (datetime.now(UTC) - timedelta(minutes=4)).isoformat(),
            },
        }
        (logs_dir / "processes.json").write_text(json.dumps(manifest), encoding="utf-8")

        # 1) GET /background-tasks returns exact ConversationBackgroundTasksResponse ("processes", not "tasks")
        list_res = client.get(
            f"/v1/conversations/{conv1}/background-tasks",
            headers={"Authorization": "Bearer pat-u1"},
        )
        assert list_res.status_code == 200, list_res.text
        list_body = list_res.json()
        assert set(list_body.keys()) == {"conversation_id", "processes"}
        processes = list_body["processes"]
        expected_proc_keys = {
            "pid",
            "command",
            "label",
            "status",
            "exit_code",
            "started_at",
            "finished_at",
            "log_path",
            "tail",
        }
        for item in processes:
            assert set(item.keys()) == expected_proc_keys
            assert item["status"] in {"running", "exited", "stopped"}

        pids = [t["pid"] for t in processes]
        assert proc.pid in pids
        assert recycled_proc.pid in pids
        assert 999992 in pids
        assert 999991 not in pids  # other conversation excluded

        live_task = next(t for t in processes if t["pid"] == proc.pid)
        assert live_task["status"] == "running"
        assert live_task["label"] == "sleeper job"
        tail_lines = (live_task["tail"] or "").splitlines()
        assert len(tail_lines) == 30
        assert tail_lines[-1] == "line 44"

        # Fail-closed liveness on PID reuse: mismatched "created" MUST report "exited", never "running"
        recycled_task = next(t for t in processes if t["pid"] == recycled_proc.pid)
        assert recycled_task["status"] == "exited"

        # Status "completed" maps to "exited", stopped_at maps to finished_at, traversal log is refused
        dead_task = next(t for t in processes if t["pid"] == 999992)
        assert dead_task["status"] == "exited"
        assert dead_task["finished_at"] is not None
        assert dead_task["tail"] is None

        # 2) Security: refusing to stop arbitrary PID not in manifest (e.g. current pytest PID!)
        arbitrary = client.post(
            f"/v1/conversations/{conv1}/background-tasks/{os.getpid()}/stop",
            headers={"Authorization": "Bearer pat-u1"},
        )
        assert arbitrary.status_code == 404

        # Refusing to stop PID belonging to another conversation in the same manifest
        other_conv_pid = client.post(
            f"/v1/conversations/{conv1}/background-tasks/999991/stop",
            headers={"Authorization": "Bearer pat-u1"},
        )
        assert other_conv_pid.status_code == 404

        # 3) Security fail-closed: stopping recycled PID or bare PID without created MUST NOT kill the live process!
        recycled_stop = client.post(
            f"/v1/conversations/{conv1}/background-tasks/{recycled_proc.pid}/stop",
            headers={"Authorization": "Bearer pat-u1"},
        )
        assert recycled_stop.status_code == 200, recycled_stop.text
        assert recycled_stop.json() == {"pid": recycled_proc.pid, "stopped": False, "status": "exited"}
        assert recycled_proc.poll() is None  # still alive — never killed!

        unverified_stop = client.post(
            f"/v1/conversations/{conv1}/background-tasks/{unverified_proc.pid}/stop",
            headers={"Authorization": "Bearer pat-u1"},
        )
        assert unverified_stop.status_code == 200, unverified_stop.text
        assert unverified_stop.json() == {"pid": unverified_proc.pid, "stopped": False, "status": "exited"}
        assert unverified_proc.poll() is None  # still alive — never killed bare PID!

        # 4) Stopping the verified tracked PID works and updates manifest status to "stopped"
        stop_res = client.post(
            f"/v1/conversations/{conv1}/background-tasks/{proc.pid}/stop",
            headers={"Authorization": "Bearer pat-u1"},
        )
        assert stop_res.status_code == 200, stop_res.text
        stop_body = stop_res.json()
        assert stop_body == {"pid": proc.pid, "stopped": True, "status": "stopped"}
        proc.wait(timeout=5.0)

        saved_manifest = json.loads((logs_dir / "processes.json").read_text(encoding="utf-8"))
        assert saved_manifest[str(proc.pid)]["status"] == "stopped"
        assert saved_manifest[str(proc.pid)].get("finished_at") is not None

        # 5) Isolation: other user gets 404 on GET and POST stop
        assert client.get(
            f"/v1/conversations/{conv1}/background-tasks",
            headers={"Authorization": "Bearer pat-u2"},
        ).status_code == 404
        assert client.post(
            f"/v1/conversations/{conv1}/background-tasks/{proc.pid}/stop",
            headers={"Authorization": "Bearer pat-u2"},
        ).status_code == 404
    finally:
        for p in (proc, recycled_proc, unverified_proc):
            if p is not None and p.poll() is None:
                p.kill()
                p.wait(timeout=5.0)
        engine.dispose()


def test_background_tasks_include_tails_false_skips_log_disk_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agentos.conversations import subagent_views

    engine, _store, chat_app, ws_root, client = _setup_api(tmp_path)
    proc = None
    try:
        c1 = chat_app.create(
            user_id="user-1",
            message="background tasks light poll",
            provider="openai",
            model_id="gpt-4o",
            idempotency_key="idem-bg-tasks-light",
        )
        conv1 = c1.conversation_id
        conv_ws = ws_root / _directory_name(conv1)
        logs_dir = conv_ws / ".orin" / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)

        live_log = logs_dir / "live.log"
        live_log.write_text("line 1\nline 2\nfinal live line\n", encoding="utf-8")
        done_log = logs_dir / "done.log"
        done_log.write_text("done line 1\ndone line 2\n", encoding="utf-8")

        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        proc_created = process_created(proc.pid)
        assert proc_created is not None

        now_iso = datetime.now(UTC).isoformat()
        manifest = {
            str(proc.pid): {
                "pid": proc.pid,
                "conversation_id": conv1,
                "command": "python sleeper",
                "description": "active watcher job",
                "log_path": ".orin/logs/live.log",
                "started_at": now_iso,
                "created": proc_created,
            },
            "888881": {
                "pid": 888881,
                "conversation_id": conv1,
                "command": "python finished",
                "description": "completed job",
                "log_path": ".orin/logs/done.log",
                "status": "completed",
                "exit_code": 0,
                "started_at": (datetime.now(UTC) - timedelta(minutes=2)).isoformat(),
                "finished_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
                "created": 123456789,
            },
        }
        (logs_dir / "processes.json").write_text(json.dumps(manifest), encoding="utf-8")

        # Default (include_tails omitted / True) reads bounded tails from disk normally
        res_default = client.get(
            f"/v1/conversations/{conv1}/background-tasks",
            headers={"Authorization": "Bearer pat-u1"},
        )
        assert res_default.status_code == 200, res_default.text
        default_by_pid = {item["pid"]: item for item in res_default.json()["processes"]}
        assert default_by_pid[proc.pid]["status"] == "running"
        assert "final live line" in (default_by_pid[proc.pid]["tail"] or "")
        assert default_by_pid[888881]["status"] == "exited"
        assert "done line 2" in (default_by_pid[888881]["tail"] or "")

        # With include_tails=false, log files MUST NOT be read and terminal finished tasks skip OS liveness checks
        def _fail_read_tail(*_args, **_kwargs):
            raise AssertionError("_read_bounded_log_tail must not be called when include_tails=false")

        liveness_pids: list[int] = []
        orig_liveness = subagent_views._task_liveness

        def _spy_liveness(pid: int, info: dict):
            liveness_pids.append(pid)
            return orig_liveness(pid, info)

        monkeypatch.setattr(subagent_views, "_read_bounded_log_tail", _fail_read_tail)
        monkeypatch.setattr(subagent_views, "_task_liveness", _spy_liveness)

        res_light = client.get(
            f"/v1/conversations/{conv1}/background-tasks?include_tails=false",
            headers={"Authorization": "Bearer pat-u1"},
        )
        assert res_light.status_code == 200, res_light.text
        light_by_pid = {item["pid"]: item for item in res_light.json()["processes"]}
        assert light_by_pid[proc.pid]["status"] == "running"
        assert light_by_pid[proc.pid]["tail"] is None
        assert light_by_pid[888881]["status"] == "exited"
        assert light_by_pid[888881]["exit_code"] == 0
        assert light_by_pid[888881]["tail"] is None
        assert proc.pid in liveness_pids
        assert 888881 not in liveness_pids
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
        engine.dispose()
