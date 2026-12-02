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
    mcp_servers,
    provider_configurations,
    provider_model_catalog,
)
from agentos.persistence.sqlite import create_local_engine
from agentos.workers.chat import ChatWorker
import pytest


@pytest.fixture(autouse=True)
def _enable_browser_human_handoff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "orin_cfg_handoff"
    cfg.mkdir(exist_ok=True)
    (cfg / "settings.json").write_text(
        json.dumps({"browser": {"humanHandoff": {"enabled": True}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ORIN_USER_DIR", str(cfg))


def _seed_provider(engine: Any, *, user_id: str = "u1", include_browser_server: bool = True) -> None:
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
        if include_browser_server:
            conn.execute(
                insert(mcp_servers).values(
                    server_id=f"srv_pw_{user_id}",
                    user_id=user_id,
                    slug="playwright",
                    display_name="Playwright",
                    transport="stdio",
                    command="npx",
                    args=["-y", "@playwright/mcp@0.0.28"],
                    secret_names=[],
                    auth_kind="none",
                    state="active",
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

        # Resolve secret handoff (blind fill simulated via canonical pending -> submitting -> completed)
        claimed_sec = hstore.claim_pending_secret_request(
            receipt.conversation_id,
            "u1",
            request_id=secret_req["request_id"],
            field_ref="e42",
            snapshot_id="snap_r2_1",
        )
        assert claimed_sec is not None and claimed_sec["status"] == "submitting"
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

        # NB-01 & R3-B03: Chat mode (PhaseController=ORIENT) MUST publish browser_request_help and browser_request_secret in req["tools"]
        first_tools = provider.requests[0].get("tools") or []
        published_names = {
            (t.get("function") or {}).get("name") or t.get("name")
            for t in first_tools
            if isinstance(t, dict)
        }
        assert "browser_request_help" in published_names
        assert "browser_request_secret" in published_names

        # R3-B02: real persisted tool.finished events MUST reflect final terminal status in both top-level and browser_handoff
        acts = snap["activities"]
        help_tf = [
            a for a in acts
            if a.get("event_type") == "tool.finished"
            and (a.get("payload") or {}).get("tool_name") == "browser_request_help"
        ]
        assert help_tf
        help_tf_payload = help_tf[-1]["payload"]
        assert help_tf_payload.get("waiting_human_handoff") is False
        assert help_tf_payload.get("handoff_status") == "completed"
        assert (help_tf_payload.get("browser_handoff") or {}).get("status") == "completed"

        secret_tf = [
            a for a in acts
            if a.get("event_type") == "tool.finished"
            and (a.get("payload") or {}).get("tool_name") == "browser_request_secret"
        ]
        assert secret_tf
        secret_tf_payload = secret_tf[-1]["payload"]
        assert secret_tf_payload.get("waiting_human_handoff") is False
        assert secret_tf_payload.get("handoff_status") == "completed"
        assert (secret_tf_payload.get("browser_handoff") or {}).get("status") == "completed"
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


def test_handoff_state_machine_terminal_states_never_revert(tmp_path: Path) -> None:
    """R3-B01: state transitions only happen through conditional UPDATE; terminal states never go back."""
    from agentos.browser.handoff_store import TERMINAL_HANDOFF_STATUSES

    db_path = tmp_path / "sm.db"
    engine = create_local_engine(f"sqlite+pysqlite:///{db_path.as_posix()}")
    try:
        upgrade(engine)
        store = PostgresBrowserHandoffStore(engine)
        for terminal in ("completed", "cancelled", "expired", "interrupted"):
            row = store.create_request(
                conversation_id="conv-sm",
                turn_id=f"turn-{terminal}",
                user_id="u1",
                kind="help",
                reason=f"Test {terminal}",
            )
            req_id = row["request_id"]
            ok, updated = store.transition_request(req_id, terminal)
            assert ok is True
            assert updated is not None and updated["status"] == terminal
            assert updated["resolved_at"] is not None
            assert terminal in TERMINAL_HANDOFF_STATUSES

            # Attempting to revert or overwrite a terminal state MUST fail and preserve original terminal status
            ok_back, after_back = store.transition_request(req_id, "pending")
            assert ok_back is False
            assert after_back is not None and after_back["status"] == terminal

            after_take = store.take_control("conv-sm", "u1", request_id=req_id)
            assert after_take["status"] == terminal

            after_rel = store.release_control("conv-sm", "u1", request_id=req_id)
            assert after_rel is not None and after_rel["status"] == terminal

            after_cancel = store.cancel_request("conv-sm", "u1", request_id=req_id)
            assert after_cancel is not None and after_cancel["status"] == terminal

            assert store.claim_pending_secret_request("conv-sm", "u1", request_id=req_id) is None
    finally:
        engine.dispose()


def test_real_chat_worker_http_handoff_four_outcomes_e2e(tmp_path: Path, monkeypatch) -> None:
    """R3-B01/R3-B02: real ChatWorker.run() HTTP path across user-cancelled, turn-cancelled (with secret endpoint refusal), and expired."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from agentos.api.browser_control_routes import register_browser_control_routes
    from agentos.persistence.provider_secrets import ProviderSecretCipher
    import agentos.agentic.tools.browser_control as bc_mod

    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    cipher = ProviderSecretCipher(key=Fernet.generate_key().decode("ascii"))

    def _run_case(case_name: str):
        db_path = tmp_path / f"http_{case_name}.db"
        engine = create_local_engine(f"sqlite+pysqlite:///{db_path.as_posix()}")
        upgrade(engine)
        _seed_provider(engine, user_id="u1")
        chat_store = PostgresChatStore(engine)
        hstore = PostgresBrowserHandoffStore(engine, cipher=cipher)
        receipt = chat_store.create(
            user_id="u1",
            message=f"Caso {case_name}",
            provider="openai",
            model_id="gpt-5",
            idempotency_key=f"r3-http-{case_name}",
        )

        class _Prov:
            def __init__(self) -> None:
                self.calls = 0

            def stream(self, req: Any, **kw: Any):
                self.calls += 1
                if self.calls == 1:
                    yield NormalizedStreamItem(
                        kind=StreamKind.TOOL_CALL,
                        sequence=1,
                        tool_call_id=f"call_{case_name}",
                        tool_name="browser_request_secret",
                        arguments_delta=json.dumps(
                            {
                                "field_label": "Senha",
                                "ref": "e5",
                                "snapshot_id": "snap1",
                                "reason": f"Login {case_name}",
                            }
                        ),
                    )
                    yield NormalizedStreamItem(kind=StreamKind.FINISH, sequence=2, finish_reason=FinishReason.TOOL_CALLS)
                    return
                yield NormalizedStreamItem(kind=StreamKind.TEXT, sequence=1, text=f"Fim {case_name}")
                yield NormalizedStreamItem(kind=StreamKind.FINISH, sequence=2, finish_reason=FinishReason.STOP)

        worker = ChatWorker(chat_store, workspace_root=str(tmp_path / f"ws_{case_name}"))
        worker._provider_transport = lambda _t: _Prov()  # type: ignore[method-assign]
        errs: list[BaseException] = []

        def _target():
            try:
                worker.run(receipt.turn_id)
            except BaseException as exc:  # noqa: BLE001
                errs.append(exc)

        t = threading.Thread(target=_target, daemon=True)
        t.start()
        req = None
        for _ in range(120):
            req = hstore.get_active_request(receipt.conversation_id, user_id="u1")
            if req is not None or not t.is_alive():
                break
            time.sleep(0.05)
        return engine, chat_store, hstore, receipt, req, t, errs

    # 1) User explicitly cancels the handoff
    eng1, cs1, hs1, r1, req1, t1, errs1 = _run_case("user_cancelled")
    try:
        assert req1 is not None
        hs1.cancel_request(r1.conversation_id, "u1", request_id=req1["request_id"])
        t1.join(timeout=15.0)
        assert not t1.is_alive() and not errs1
        row1 = hs1.get_request(req1["request_id"])
        assert row1 is not None and row1["status"] == "cancelled" and row1["resolved_at"] is not None
        snap1 = cs1.get(r1.conversation_id, "u1")
        tf1 = [a for a in snap1["activities"] if a.get("event_type") == "tool.finished" and (a.get("payload") or {}).get("tool_name") == "browser_request_secret"]
        assert tf1
        p1 = tf1[-1]["payload"]
        assert p1.get("handoff_status") == "cancelled"
        assert (p1.get("browser_handoff") or {}).get("status") == "cancelled"
        assert p1.get("error_code") == "BROWSER_HANDOFF_CANCELLED"
    finally:
        eng1.dispose()

    # 2) Turn cancelled during wait -> DB marked cancelled, secret endpoint refuses with 409, error_code=BROWSER_HANDOFF_CANCELLED
    eng2, cs2, hs2, r2, req2, t2, errs2 = _run_case("turn_cancelled")
    try:
        assert req2 is not None
        hs2.upsert_cdp_session(
            conversation_id=r2.conversation_id,
            user_id="u1",
            cdp_port=9222,
            proxy_port=9223,
            worker_control_port=9224,
            control_token="tok-r3",
            pid=999,
            status="active",
        )
        cs2.request_cancel(r2.conversation_id, "u1")
        t2.join(timeout=15.0)
        assert not t2.is_alive() and not errs2
        row2 = hs2.get_request(req2["request_id"])
        assert row2 is not None and row2["status"] == "cancelled" and row2["resolved_at"] is not None
        assert hs2.get_active_request(r2.conversation_id, user_id="u1") is None

        # Secret submission endpoint MUST refuse after turn cancel
        app = FastAPI()
        services = SimpleNamespace(
            engine=eng2,
            provider_cipher=cipher,
            browser_handoff_store=hs2,
            security=SimpleNamespace(authorize=lambda *a, **k: None),
        )
        register_browser_control_routes(app, services, principal_for=lambda _req, mutable=False: SimpleNamespace(user_id="u1"))
        client = TestClient(app)
        resp = client.post(
            f"/v1/conversations/{r2.conversation_id}/browser/control/secret",
            json={
                "request_id": req2["request_id"],
                "field_ref": "e5",
                "snapshot_id": "snap1",
                "secret_value": "LateSecretAfterCancel!",
            },
        )
        assert resp.status_code == 409
        assert resp.json()["error"] == "NO_PENDING_SECRET_HANDOFF"

        snap2 = cs2.get(r2.conversation_id, "u1")
        tf2 = [a for a in snap2["activities"] if a.get("event_type") == "tool.finished" and (a.get("payload") or {}).get("tool_name") == "browser_request_secret"]
        assert tf2
        p2 = tf2[-1]["payload"]
        assert p2.get("handoff_status") == "cancelled"
        assert (p2.get("browser_handoff") or {}).get("status") == "cancelled"
        assert p2.get("error_code") == "BROWSER_HANDOFF_CANCELLED"
    finally:
        eng2.dispose()

    # 3) Expired (short timeout) -> DB marked expired, error_code=BROWSER_HANDOFF_EXPIRED
    orig_await = bc_mod.await_browser_handoff_if_needed

    def _short_timeout_await(*args: Any, **kwargs: Any):
        kwargs["timeout"] = 0.15
        kwargs["poll_interval"] = 0.02
        return orig_await(*args, **kwargs)

    monkeypatch.setattr(bc_mod, "await_browser_handoff_if_needed", _short_timeout_await)
    eng3, cs3, hs3, r3, req3, t3, errs3 = _run_case("expired")
    try:
        t3.join(timeout=15.0)
        assert not t3.is_alive() and not errs3
        all_reqs = hs3.list_requests(r3.conversation_id, user_id="u1")
        assert all_reqs and all_reqs[0]["status"] == "expired"
        snap3 = cs3.get(r3.conversation_id, "u1")
        tf3 = [a for a in snap3["activities"] if a.get("event_type") == "tool.finished" and (a.get("payload") or {}).get("tool_name") == "browser_request_secret"]
        assert tf3
        p3 = tf3[-1]["payload"]
        assert p3.get("handoff_status") == "expired"
        assert (p3.get("browser_handoff") or {}).get("status") == "expired"
        assert p3.get("error_code") == "BROWSER_HANDOFF_EXPIRED"
    finally:
        eng3.dispose()


def test_real_native_chat_mode_handoff_four_outcomes_e2e(tmp_path: Path, monkeypatch) -> None:
    """R3-B03: real native RuntimeToolExecutor in Chat mode (PhaseController=ORIENT) publishes handoff tools and handles all 4 outcomes cleanly."""
    from agentos.agentic.native_turn import RuntimeToolExecutor
    from agentos.providers.cli_tools_mcp.types import ToolCallRequest
    import agentos.agentic.tools.browser_control as bc_mod

    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    orig_await = bc_mod.await_browser_handoff_if_needed

    for outcome_mode in ("completed", "user_cancelled", "turn_cancelled", "expired"):
        db_path = tmp_path / f"native_{outcome_mode}.db"
        engine = create_local_engine(f"sqlite+pysqlite:///{db_path.as_posix()}")
        try:
            upgrade(engine)
            _seed_provider(engine, user_id="u1")
            chat_store = PostgresChatStore(engine)
            hstore = PostgresBrowserHandoffStore(engine)
            receipt = chat_store.create(
                user_id="u1",
                message=f"Native {outcome_mode}",
                provider="openai",
                model_id="gpt-5",
                idempotency_key=f"r3-native-{outcome_mode}",
            )
            worker = ChatWorker(chat_store, workspace_root=str(tmp_path / f"ws_n_{outcome_mode}"))
            turn = chat_store.claim(receipt.turn_id)
            assert turn is not None
            worker._kernel_turns.add(str(turn["turn_id"]))
            sess = worker._build_session_for(turn)
            rt = sess.build_runtime()
            rt._pending_verification = None
            rt._phase_transition_note = None
            assert rt.phases is not None
            executor = RuntimeToolExecutor(runtime=rt, turn=sess.turn)

            # Must expose browser_request_help and browser_request_secret in Chat mode (ORIENT phase)
            spec_names = {s.name for s in executor.list_tools()}
            assert "BrowserRequestHelp" in spec_names or "browser_request_help" in spec_names
            assert "BrowserRequestSecret" in spec_names or "browser_request_secret" in spec_names

            if outcome_mode == "expired":
                monkeypatch.setattr(
                    bc_mod,
                    "await_browser_handoff_if_needed",
                    lambda *a, **k: orig_await(*a, **{**k, "timeout": 0.15, "poll_interval": 0.02}),
                )
            else:
                monkeypatch.setattr(bc_mod, "await_browser_handoff_if_needed", orig_await)

            res_holder: list[Any] = []
            err_holder: list[BaseException] = []

            def _run_call(
                _exec=executor,
                _mode=outcome_mode,
                _res=res_holder,
                _err=err_holder,
            ):
                try:
                    _res.append(
                        _exec.call_tool(
                            ToolCallRequest(
                                name="browser_request_help",
                                arguments={"reason": f"Native {_mode}"},
                            )
                        )
                    )
                except BaseException as exc:  # noqa: BLE001
                    _err.append(exc)

            t = threading.Thread(target=_run_call, daemon=True)
            t.start()

            req = None
            for _ in range(120):
                req = hstore.get_active_request(receipt.conversation_id, user_id="u1")
                if req is not None or not t.is_alive():
                    break
                time.sleep(0.05)

            if outcome_mode == "completed":
                assert req is not None
                hstore.release_control(receipt.conversation_id, "u1", request_id=req["request_id"])
            elif outcome_mode == "user_cancelled":
                assert req is not None
                hstore.cancel_request(receipt.conversation_id, "u1", request_id=req["request_id"])
            elif outcome_mode == "turn_cancelled":
                assert req is not None
                chat_store.request_cancel(receipt.conversation_id, "u1")

            t.join(timeout=10.0)
            executor.close()
            assert not t.is_alive()
            assert not err_holder, f"Native executor raised in {outcome_mode}: {err_holder}"
            assert len(res_holder) == 1

            expected_status = {
                "completed": "completed",
                "user_cancelled": "cancelled",
                "turn_cancelled": "cancelled",
                "expired": "expired",
            }[outcome_mode]

            all_reqs = hstore.list_requests(receipt.conversation_id, user_id="u1")
            assert all_reqs and all_reqs[0]["status"] == expected_status

            snap = chat_store.get(receipt.conversation_id, "u1")
            acts = snap["activities"]
            req_events = [a for a in acts if a.get("event_type") == "browser.handoff.requested"]
            tf_events = [
                a
                for a in acts
                if a.get("event_type") == "tool.finished"
                and (a.get("payload") or {}).get("tool_name") == "browser_request_help"
            ]
            assert len(req_events) == 1
            assert len(tf_events) == 1, f"Expected exactly 1 terminal tool.finished in native {outcome_mode}, got {len(tf_events)}"
            tf_p = tf_events[0]["payload"]
            assert tf_p.get("waiting_human_handoff") is False
            assert tf_p.get("handoff_status") == expected_status
            assert (tf_p.get("browser_handoff") or {}).get("status") == expected_status
        finally:
            engine.dispose()


def test_r3_b04_backend_handoff_payload_sanitization_and_r20_redaction(tmp_path: Path, monkeypatch) -> None:
    """R3-B04 defense-in-depth: backend strips secret/token/password keys and applies R-20 redaction before persisting activity events."""
    from agentos.agentic.tools.browser_control import sanitize_browser_handoff_payload

    malicious = {
        "waiting_human_handoff": True,
        "handoff_request_id": "bhr_sec_1",
        "handoff_kind": "secret",
        "reason": "Login usando sk-proj-1234567890abcdefghijklmnop",
        "field_label": "Senha",
        "field_ref": "e1",
        "snapshot_id": "snap_1",
        "secret_value": "TOP_SECRET_ROOT",
        "password": "ROOT_PASSWORD",
        "control_token": "CTRL_TOK_ROOT",
        "browser_handoff": {
            "handoff_request_id": "bhr_sec_1",
            "kind": "secret",
            "status": "pending",
            "secret_value": "TOP_SECRET_BH",
            "token": "TOK_BH",
            "control_token": "CTRL_BH",
        },
        "tool_payload": {
            "handoff_request_id": "bhr_sec_1",
            "secret": "TOP_SECRET_TP",
            "api_key": "ghp_123456789012345678901234567890123456",
        },
    }
    cleaned = sanitize_browser_handoff_payload(malicious)
    dumped = json.dumps(cleaned)
    for forbidden in (
        "TOP_SECRET_ROOT",
        "ROOT_PASSWORD",
        "CTRL_TOK_ROOT",
        "TOP_SECRET_BH",
        "TOK_BH",
        "CTRL_BH",
        "TOP_SECRET_TP",
        "ghp_123456789012345678901234567890123456",
        "sk-proj-1234567890abcdefghijklmnop",
    ):
        assert forbidden not in dumped
    assert cleaned["handoff_request_id"] == "bhr_sec_1"
    assert cleaned["field_label"] == "Senha"
    assert cleaned["browser_handoff"]["status"] == "pending"

    # Verify session.emit_lifecycle also enforces allowlist on both waiting_browser_handoff and tool_finished
    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    db_path = tmp_path / "b04_sess.db"
    engine = create_local_engine(f"sqlite+pysqlite:///{db_path.as_posix()}")
    try:
        upgrade(engine)
        _seed_provider(engine, user_id="u1")
        chat_store = PostgresChatStore(engine)
        worker = ChatWorker(chat_store, workspace_root=str(tmp_path / "ws_b04"))
        receipt = chat_store.create(
            user_id="u1",
            message="Teste b04",
            provider="openai",
            model_id="gpt-5",
            idempotency_key="r3-b04-sess",
        )
        turn = chat_store.claim(receipt.turn_id)
        assert turn is not None
        sess = worker._build_session_for(turn)
        sess.emit_lifecycle(
            sess.turn,
            "waiting_browser_handoff",
            tool_name="browser_request_secret",
            invocation_id="inv_b04",
            tool_payload=malicious,
        )
        sess.emit_lifecycle(
            sess.turn,
            "tool_finished",
            tool_name="browser_request_secret",
            invocation_id="inv_b04",
            status="succeeded",
            summary="ok",
            tool_payload={**malicious, "waiting_human_handoff": False, "handoff_status": "secret_submitted"},
        )
        snap = chat_store.get(receipt.conversation_id, "u1")
        raw_acts = json.dumps(snap["activities"])
        for forbidden in (
            "TOP_SECRET_ROOT",
            "ROOT_PASSWORD",
            "CTRL_TOK_ROOT",
            "TOP_SECRET_BH",
            "TOK_BH",
            "CTRL_BH",
            "TOP_SECRET_TP",
            "sk-proj-1234567890abcdefghijklmnop",
        ):
            assert forbidden not in raw_acts
    finally:
        engine.dispose()


def test_r4_b01_browser_handoff_tools_require_active_browser_server_and_respect_phases(
    tmp_path: Path, monkeypatch
) -> None:
    """R4-B01 & NB-02: browser_request_* are NOT in static PHASE_TOOLS; published dynamically
    only in ORIENT/EXECUTE when both browser_handoff_store and an active browser MCP server exist.
    """
    from agentos.agentic.native_turn import RuntimeToolExecutor
    from agentos.agentic.phases import PHASE_TOOLS, Phase
    from agentos.agentic.tools.mcp.admin import check_phase_tool_allowed

    # 1. Static PHASE_TOOLS stays clean (no browser* in ORIENT/EXECUTE)
    assert "browser_request_help" not in PHASE_TOOLS[Phase.ORIENT]
    assert "browser_request_secret" not in PHASE_TOOLS[Phase.ORIENT]
    assert "browser_request_help" not in PHASE_TOOLS[Phase.EXECUTE]
    assert "browser_request_secret" not in PHASE_TOOLS[Phase.EXECUTE]

    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))

    # 2. Without active browser MCP server -> NOT published even with browser_handoff_store
    db_no_pw = tmp_path / "r4_b01_no_pw.db"
    eng_no_pw = create_local_engine(f"sqlite+pysqlite:///{db_no_pw.as_posix()}")
    try:
        upgrade(eng_no_pw)
        _seed_provider(eng_no_pw, user_id="u1", include_browser_server=False)
        cs = PostgresChatStore(eng_no_pw)
        w = ChatWorker(cs, workspace_root=str(tmp_path / "ws_no_pw"))
        rec = cs.create(user_id="u1", message="Oi", provider="openai", model_id="gpt-5", idempotency_key="r4-b01-no-pw")
        turn = cs.claim(rec.turn_id)
        assert turn is not None
        sess = w._build_session_for(turn)
        rt = sess.build_runtime()
        assert rt.phases is not None
        assert rt._pending_verification is None  # NB-02 initialized in __init__
        assert rt._verify_repair_rounds == 0
        for ph in (Phase.ORIENT, Phase.EXECUTE):
            rt.phases.current = ph
            names = {(s.get("function") or s).get("name") for s in rt._tool_schemas(turn) if isinstance(s, dict)}
            assert "browser_request_help" not in names
            assert "browser_request_secret" not in names
            assert check_phase_tool_allowed(rt, turn, "browser_request_help", "browser_request_help") is not None
            assert check_phase_tool_allowed(rt, turn, "browser_request_secret", "browser_request_secret") is not None
        ex_no_pw = RuntimeToolExecutor(runtime=rt, turn=turn, tool_schemas=rt._tool_schemas(turn))
        ex_no_pw_names = {sp.name for sp in ex_no_pw.list_tools()}
        assert "BrowserRequestHelp" not in ex_no_pw_names and "browser_request_help" not in ex_no_pw_names
        assert "BrowserRequestSecret" not in ex_no_pw_names and "browser_request_secret" not in ex_no_pw_names
    finally:
        eng_no_pw.dispose()

    # 3. With active browser MCP server + browser_handoff_store -> published ONLY in ORIENT/EXECUTE
    db_pw = tmp_path / "r4_b01_pw.db"
    eng_pw = create_local_engine(f"sqlite+pysqlite:///{db_pw.as_posix()}")
    try:
        upgrade(eng_pw)
        _seed_provider(eng_pw, user_id="u1", include_browser_server=True)
        cs2 = PostgresChatStore(eng_pw)
        w2 = ChatWorker(cs2, workspace_root=str(tmp_path / "ws_pw"))
        rec2 = cs2.create(user_id="u1", message="Abra o portal", provider="openai", model_id="gpt-5", idempotency_key="r4-b01-pw")
        turn2 = cs2.claim(rec2.turn_id)
        assert turn2 is not None
        sess2 = w2._build_session_for(turn2)
        rt2 = sess2.build_runtime()
        assert rt2.phases is not None
        for ph in (Phase.ORIENT, Phase.EXECUTE):
            rt2.phases.current = ph
            names = {(s.get("function") or s).get("name") for s in rt2._tool_schemas(turn2) if isinstance(s, dict)}
            assert "browser_request_help" in names
            assert "browser_request_secret" in names
            assert check_phase_tool_allowed(rt2, turn2, "browser_request_help", "browser_request_help") is None
            assert check_phase_tool_allowed(rt2, turn2, "browser_request_secret", "browser_request_secret") is None
        for ph in (Phase.PLAN, Phase.VERIFY, Phase.RESPOND):
            rt2.phases.current = ph
            names = {(s.get("function") or s).get("name") for s in rt2._tool_schemas(turn2) if isinstance(s, dict)}
            assert "browser_request_help" not in names
            assert "browser_request_secret" not in names
            assert check_phase_tool_allowed(rt2, turn2, "browser_request_help", "browser_request_help") is not None
            assert check_phase_tool_allowed(rt2, turn2, "browser_request_secret", "browser_request_secret") is not None
    finally:
        eng_pw.dispose()




