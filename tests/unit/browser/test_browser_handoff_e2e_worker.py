"""End-to-end tests through real ChatWorker.run() for browser handoff (R2-B01, R2-B02).

Uses a real SQLite DB, real PostgresChatStore, real TurnSession, real AgentToolset,
real PostgresBrowserHandoffStore and real /v1/events/global query/SSE path — only the
LLM provider transport is faked so it requests ``browser_request_help`` and
``browser_request_secret``.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet
from sqlalchemy import insert, select

from agentos.agentic.provider_stream import FinishReason, NormalizedStreamItem, StreamKind
from agentos.api.global_events import GlobalEventCursors, initial_global_cursors, poll_global_events_batch
from agentos.browser.handoff_store import PostgresBrowserHandoffStore
from agentos.conversations.chat import PostgresChatStore
from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
from agentos.persistence.postgres.migrate import upgrade
from agentos.persistence.postgres.schema import (
    conversation_activity_events,
    provider_configurations,
    provider_model_catalog,
)
from agentos.persistence.sqlite import create_local_engine
from agentos.workers.chat import ChatWorker


def _seed_provider(engine: Any, *, user_id: str = "u1") -> None:
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(provider_configurations).values(
                user_id=user_id,
                provider="openai",
                secret_ref="enc:v1:dummy",
                enabled=True,
                created_at=now,
                updated_at=now,
            )
        )
        conn.execute(
            insert(provider_model_catalog).values(
                user_id=user_id,
                provider="openai",
                model_id="gpt-5",
                display_name="GPT-5",
                capabilities=["tools"],
                input_modalities=["text"],
                output_modalities=["text"],
                refreshed_at=now,
                created_at=now,
                updated_at=now,
            )
        )


def test_real_chat_worker_browser_handoff_help_and_secret_e2e(tmp_path: Path, monkeypatch) -> None:
    """Real ChatWorker.run() requesting browser_request_help and browser_request_secret:
    - Creates requests in browser_handoff_requests with matching conversation_id & turn_id
    - Returns non-empty handoff_request_id
    - Pauses the turn while waiting_browser_handoff is active
    - Persists browser.handoff.requested row in conversation_activity_events during the wait
    - Emits approval.pending on /v1/events/global while waiting
    - Resumes and completes the turn cleanly once resolved
    """
    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    db_path = tmp_path / "e2e_handoff.db"
    engine = create_local_engine(f"sqlite+pysqlite:///{db_path.as_posix()}")
    try:
        upgrade(engine)
        _seed_provider(engine, user_id="u1")
        activity_store = PostgresAgenticActivityStore(engine, "test-secret")
        chat_store = PostgresChatStore(engine, activity_store=activity_store)
        hstore = PostgresBrowserHandoffStore(engine)
        cursors: GlobalEventCursors = initial_global_cursors(engine, "u1")

        receipt = chat_store.create(
            user_id="u1",
            message="Acesse o portal, resolva o CAPTCHA e preencha minha senha",
            provider="openai",
            model_id="gpt-5",
            idempotency_key="r2-e2e-help-secret",
        )

        class _FakeProvider:
            def __init__(self) -> None:
                self.calls = 0
                self.requests: list[Any] = []

            def stream(self, req: Any, **kwargs: Any):
                self.calls += 1
                self.requests.append(req)
                if self.calls == 1:
                    yield NormalizedStreamItem(
                        kind=StreamKind.TOOL_CALL,
                        sequence=1,
                        tool_call_id="call_help_1",
                        tool_name="browser_request_help",
                        arguments_delta=json.dumps({"reason": "Resolva o CAPTCHA do portal"}),
                    )
                    yield NormalizedStreamItem(
                        kind=StreamKind.FINISH,
                        sequence=2,
                        finish_reason=FinishReason.TOOL_CALLS,
                    )
                    return
                if self.calls == 2:
                    yield NormalizedStreamItem(
                        kind=StreamKind.TOOL_CALL,
                        sequence=1,
                        tool_call_id="call_secret_1",
                        tool_name="browser_request_secret",
                        arguments_delta=json.dumps(
                            {
                                "field_label": "Senha da conta",
                                "ref": "e42",
                                "snapshot_id": "snap_r2_1",
                                "reason": "Preencher senha no formulario",
                            }
                        ),
                    )
                    yield NormalizedStreamItem(
                        kind=StreamKind.FINISH,
                        sequence=2,
                        finish_reason=FinishReason.TOOL_CALLS,
                    )
                    return
                yield NormalizedStreamItem(
                    kind=StreamKind.TEXT,
                    sequence=1,
                    text="Login concluido com sucesso apos ajuda e senha.",
                )
                yield NormalizedStreamItem(
                    kind=StreamKind.FINISH,
                    sequence=2,
                    finish_reason=FinishReason.STOP,
                )

        provider = _FakeProvider()
        worker = ChatWorker(chat_store, workspace_root=str(tmp_path / "ws"))
        worker._provider_transport = lambda _t: provider  # type: ignore[method-assign]

        worker_errors: list[BaseException] = []

        def _run() -> None:
            try:
                worker.run(receipt.turn_id)
            except BaseException as exc:  # pragma: no cover - surfaced by assertion
                worker_errors.append(exc)

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()

        # --- Phase 1: wait for browser_request_help ---
        help_req = None
        for _ in range(120):
            help_req = hstore.get_active_request(receipt.conversation_id, user_id="u1")
            if help_req is not None:
                break
            if not thread.is_alive():
                break
            time.sleep(0.05)

        assert not worker_errors, f"Worker raised: {worker_errors}"
        assert help_req is not None, "browser_request_help did not create a pending request in store"
        assert help_req["request_id"], "handoff_request_id must be non-empty"
        assert help_req["conversation_id"] == receipt.conversation_id
        assert help_req["turn_id"] == receipt.turn_id
        assert help_req["kind"] == "help"
        # Turn must still be paused waiting for resolution
        assert thread.is_alive(), "Turn did not pause while waiting for browser help handoff"

        # Activity row must already exist in conversation_activity_events during the wait
        help_activity_row = None
        for _ in range(40):
            with engine.connect() as conn:
                rows = conn.execute(
                    select(
                        conversation_activity_events.c.event_type,
                        conversation_activity_events.c.payload,
                    ).where(
                        conversation_activity_events.c.conversation_id == receipt.conversation_id,
                        conversation_activity_events.c.event_type == "browser.handoff.requested",
                    )
                ).mappings().all()
            if rows:
                help_activity_row = dict(rows[-1])
                break
            time.sleep(0.05)

        assert help_activity_row is not None, "No browser.handoff.requested activity row persisted while waiting"
        help_payload = help_activity_row["payload"] or {}
        tp = help_payload.get("tool_payload") if isinstance(help_payload.get("tool_payload"), dict) else help_payload
        assert tp.get("waiting_human_handoff") is True
        assert tp.get("handoff_request_id") == help_req["request_id"]
        assert tp.get("handoff_kind") == "help"

        # /v1/events/global must report approval.pending
        global_events_1 = poll_global_events_batch(engine, "u1", cursors)
        approval_events_1 = [e for e in global_events_1 if e.get("event") == "approval.pending"]
        assert approval_events_1, f"Expected approval.pending on /v1/events/global, got {global_events_1}"

        # Release help control -> worker should resume and invoke browser_request_secret
        hstore.release_control(receipt.conversation_id, "u1", request_id=help_req["request_id"])

        # --- Phase 2: wait for browser_request_secret ---
        secret_req = None
        for _ in range(120):
            cand = hstore.get_active_request(receipt.conversation_id, user_id="u1")
            if cand is not None and cand["request_id"] != help_req["request_id"]:
                secret_req = cand
                break
            if not thread.is_alive():
                break
            time.sleep(0.05)

        assert not worker_errors, f"Worker raised in phase 2: {worker_errors}"
        assert secret_req is not None, "browser_request_secret did not create a pending request in store"
        assert secret_req["request_id"], "secret handoff_request_id must be non-empty"
        assert secret_req["conversation_id"] == receipt.conversation_id
        assert secret_req["turn_id"] == receipt.turn_id
        assert secret_req["kind"] == "secret"
        assert secret_req["field_label"] == "Senha da conta"
        assert secret_req["field_ref"] == "e42"
        assert secret_req["snapshot_id"] == "snap_r2_1"
        assert thread.is_alive(), "Turn did not pause while waiting for browser secret handoff"

        # /v1/events/global must emit a second approval.pending for the secret handoff
        global_events_2 = []
        for _ in range(40):
            global_events_2.extend(poll_global_events_batch(engine, "u1", cursors))
            if any(e.get("event") == "approval.pending" for e in global_events_2):
                break
            time.sleep(0.05)
        assert any(
            e.get("event") == "approval.pending" for e in global_events_2
        ), f"Expected approval.pending for secret handoff, got {global_events_2}"

        # Resolve secret handoff (blind fill simulated via store) -> worker must resume & finish
        hstore.mark_secret_submitted(
            receipt.conversation_id,
            "u1",
            request_id=secret_req["request_id"],
            secret_ending="••99",
        )
        thread.join(timeout=15.0)
        assert not thread.is_alive(), "Worker thread did not finish after secret handoff resolution"
        assert not worker_errors, f"Worker raised: {worker_errors}"
        assert provider.calls == 3

        # Verify turn completed and assistant final message saved
        snap = chat_store.get(receipt.conversation_id, "u1")
        assert snap["state"] == "completed"
        assistant_msgs = [m for m in snap["messages"] if m["role"] == "assistant"]
        assert any("Login concluido com sucesso" in (m.get("content") or "") for m in assistant_msgs)
    finally:
        engine.dispose()


def test_browser_handoff_refuses_without_conversation_id(tmp_path: Path, monkeypatch) -> None:
    """R2-B01: without conversation_id, browser_request_help/secret refuse explicitly (never conv_id='')."""
    from agentos.agentic.agent_tools import AgentToolset
    from agentos.agentic.workspace import ConversationWorkspace
    from agentos.browser.handoff_store import PostgresBrowserHandoffStore

    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    db_path = tmp_path / "no_conv.db"
    engine = create_local_engine(f"sqlite+pysqlite:///{db_path.as_posix()}")
    try:
        upgrade(engine)
        hstore = PostgresBrowserHandoffStore(engine)
        ts = AgentToolset(
            ConversationWorkspace(tmp_path),
            browser_handoff_store=hstore,
            conversation_id=None,
            turn_id=None,
        )

        out_help = ts._browser_request_help("Precisa resolver CAPTCHA")
        assert out_help.status == "failed"
        assert out_help.error_code == "BROWSER_HANDOFF_UNAVAILABLE"

        out_secret = ts._browser_request_secret("Senha", "e10", "snap1", "Login")
        assert out_secret.status == "failed"
        assert out_secret.error_code == "BROWSER_HANDOFF_UNAVAILABLE"
    finally:
        engine.dispose()


def test_waiting_browser_handoff_lifecycle_clears_on_resume(tmp_path: Path, monkeypatch) -> None:
    """R2-B02: emit_lifecycle('waiting_browser_handoff') writes browser.handoff.requested and clears on 'running'."""
    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    db_path = tmp_path / "lifecycle.db"
    engine = create_local_engine(f"sqlite+pysqlite:///{db_path.as_posix()}")
    try:
        upgrade(engine)
        _seed_provider(engine, user_id="u1")
        # Also verifies ChatWorker attaches default PostgresAgenticActivityStore even if caller omits it
        chat_store = PostgresChatStore(engine)
        worker = ChatWorker(chat_store, workspace_root=str(tmp_path / "ws"))
        receipt = chat_store.create(
            user_id="u1",
            message="Teste lifecycle",
            provider="openai",
            model_id="gpt-5",
            idempotency_key="r2-life-1",
        )
        sess = worker._build_session_for(
            {
                "turn_id": receipt.turn_id,
                "conversation_id": receipt.conversation_id,
                "user_id": "u1",
                "execution_id": f"exec_{receipt.turn_id}",
                "provider": "openai",
                "model_id": "gpt-5",
                "user_message": "probe",
                "conversation_mode": "chat",
            }
        )
        sess.emit_lifecycle(
            sess.turn,
            "waiting_browser_handoff",
            tool_name="browser_request_secret",
            invocation_id="inv_native_1",
            tool_payload={
                "waiting_human_handoff": True,
                "handoff_request_id": "req_native_1",
                "handoff_kind": "secret",
                "field_label": "Codigo 2FA",
                "field_ref": "e9",
                "snapshot_id": "snap_9",
                "reason": "Confirmar 2FA",
            },
        )
        assert sess._actor_lifecycle_state.get(sess.main_agent_id) == "waiting_browser_handoff"

        with engine.connect() as conn:
            rows = conn.execute(
                select(
                    conversation_activity_events.c.event_type,
                    conversation_activity_events.c.payload,
                ).where(
                    conversation_activity_events.c.conversation_id == receipt.conversation_id,
                    conversation_activity_events.c.event_type == "browser.handoff.requested",
                )
            ).mappings().all()
        assert len(rows) == 1
        p = rows[0]["payload"]
        assert p["waiting_human_handoff"] is True
        assert p["handoff_request_id"] == "req_native_1"
        assert p["handoff_kind"] == "secret"
        assert p["tool_payload"]["field_label"] == "Codigo 2FA"

        sess.emit_lifecycle(sess.turn, "running")
        assert sess._actor_lifecycle_state.get(sess.main_agent_id) == "running"
    finally:
        engine.dispose()

