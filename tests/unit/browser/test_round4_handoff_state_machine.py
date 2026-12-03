"""Regression & concurrency tests for Round 4 blockers R4-B02, R4-B03 and R4-B04."""
from __future__ import annotations

import http.server
import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import insert, select

from agentos.agentic.agent_tools import ToolOutcome
from agentos.agentic.tools.browser_control import await_browser_handoff_if_needed
from agentos.api.browser_control_routes import register_browser_control_routes
from agentos.browser.handoff_store import (
    ACTIVE_HANDOFF_STATUSES,
    TERMINAL_HANDOFF_STATUSES,
    PostgresBrowserHandoffStore,
    is_human_holding_handoff,
    is_secret_handoff_active,
    normalize_handoff_status,
)
from agentos.browser.secret_filler import (
    BrowserSnapshotRegistry,
    SecretFiller,
    WorkerControlServer,
)
from agentos.persistence.postgres.migrate import upgrade
from agentos.persistence.postgres.schema import browser_handoff_requests, conversations
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.persistence.sqlite import create_local_engine


@pytest.fixture(autouse=True)
def _enable_browser_human_handoff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "orin_cfg_handoff"
    cfg.mkdir(exist_ok=True)
    (cfg / "settings.json").write_text(
        json.dumps({"browser": {"humanHandoff": {"enabled": True}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ORIN_USER_DIR", str(cfg))


def _seed_conv(engine: Any, conversation_id: str, user_id: str = "u1") -> None:
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(conversations).values(
                conversation_id=conversation_id,
                user_id=user_id,
                title="Test Conv",
                provider="openai",
                model_id="gpt-5",
                state="active",
                created_at=now,
                updated_at=now,
            )
        )


def _make_app(engine: Any, store: PostgresBrowserHandoffStore, cipher: ProviderSecretCipher) -> FastAPI:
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
        principal_for=lambda _req, mutable=False: SimpleNamespace(user_id="u1"),
    )
    return app


def test_r4_b03_canonical_vocabulary_legacy_read_aliases_and_kind_guards(tmp_path: Path) -> None:
    """R4-B03: single canonical vocabulary, read-only legacy alias normalization, per-kind transition guards."""
    engine = create_local_engine(f"sqlite+pysqlite:///{(tmp_path / 'sm.db').as_posix()}")
    cipher = ProviderSecretCipher(key=Fernet.generate_key().decode("ascii"))
    try:
        upgrade(engine)
        store = PostgresBrowserHandoffStore(engine, cipher=cipher)
        _seed_conv(engine, "conv-sm", "u1")

        # 1. Canonical status sets
        assert ACTIVE_HANDOFF_STATUSES == frozenset({"pending", "taken", "submitting"})
        assert TERMINAL_HANDOFF_STATUSES == frozenset({"completed", "cancelled", "expired", "interrupted"})
        assert normalize_handoff_status("human") == "taken"
        assert normalize_handoff_status("released") == "completed"
        assert normalize_handoff_status("secret_submitted") == "completed"

        # 2. create_request rejects any initial status != 'pending'
        for bad_status in ("human", "taken", "submitting", "completed", "released", "invalid_xyz"):
            with pytest.raises(ValueError):
                store.create_request(
                    conversation_id="conv-sm",
                    turn_id="t-bad",
                    user_id="u1",
                    kind="help",
                    reason="test",
                    status=bad_status,
                )

        # 3. Legacy rows written directly in DB are normalized on read, and new writes use ONLY canonical names
        now = datetime.now(UTC)
        with engine.begin() as conn:
            conn.execute(
                insert(browser_handoff_requests).values(
                    request_id="bhr_legacy_human",
                    conversation_id="conv-sm",
                    turn_id="t-leg",
                    user_id="u1",
                    kind="help",
                    status="human",
                    source="model",
                    reason="Legacy row",
                    held_by="u1",
                    created_at=now,
                    updated_at=now,
                )
            )
        legacy_row = store.get_request("bhr_legacy_human")
        assert legacy_row is not None
        assert legacy_row["status"] == "taken"
        assert is_human_holding_handoff(legacy_row, user_id="u1") is True

        # Releasing the legacy 'human' row writes canonical 'completed' to DB
        rel_leg = store.release_control("conv-sm", "u1", request_id="bhr_legacy_human")
        assert rel_leg is not None and rel_leg["status"] == "completed"
        with engine.connect() as conn:
            raw_db_status = conn.execute(
                select(browser_handoff_requests.c.status).where(
                    browser_handoff_requests.c.request_id == "bhr_legacy_human"
                )
            ).scalar_one()
        assert raw_db_status == "completed"

        # 4. Help lifecycle writes canonical 'taken' and 'completed'
        help_req = store.create_request(
            conversation_id="conv-sm",
            turn_id="t-help",
            user_id="u1",
            kind="help",
            reason="CAPTCHA",
        )
        taken = store.take_control("conv-sm", "u1", request_id=help_req["request_id"])
        assert taken["status"] == "taken"
        assert is_human_holding_handoff(taken, user_id="u1") is True
        # mark_secret_submitted on kind='help' is refused
        assert store.mark_secret_submitted("conv-sm", "u1", request_id=help_req["request_id"]) is None
        assert store.get_request(help_req["request_id"])["status"] == "taken"
        # release_control completes kind='help'
        done_help = store.release_control("conv-sm", "u1", request_id=help_req["request_id"])
        assert done_help is not None and done_help["status"] == "completed"

        # 5. Cross-kind guards on kind='secret'
        app = _make_app(engine, store, cipher)
        client = TestClient(app)

        sec_req = store.create_request(
            conversation_id="conv-sm",
            turn_id="t-sec-1",
            user_id="u1",
            kind="secret",
            reason="Senha",
            field_label="Senha",
            field_ref="e1",
            snapshot_id="s1",
        )
        # take_control on kind='secret' is refused (HTTP 409, holder='agent', status remains 'pending')
        take_resp = client.post(
            "/v1/conversations/conv-sm/browser/control/take",
            json={"request_id": sec_req["request_id"]},
        )
        assert take_resp.status_code == 409
        assert take_resp.json()["holder"] == "agent"
        assert store.get_request(sec_req["request_id"])["status"] == "pending"
        assert client.get("/v1/conversations/conv-sm/browser/control").json()["holder"] == "agent"

        # mark_secret_submitted directly from 'pending' (without submitting) is refused
        assert store.mark_secret_submitted("conv-sm", "u1", request_id=sec_req["request_id"]) is None
        assert store.get_request(sec_req["request_id"])["status"] == "pending"

        # release_control on kind='secret' transitions to 'cancelled' and await_browser_handoff_if_needed FAILS
        rel_resp = client.post(
            "/v1/conversations/conv-sm/browser/control/release",
            json={"request_id": sec_req["request_id"]},
        )
        assert rel_resp.status_code == 200
        assert rel_resp.json()["request"]["status"] == "cancelled"
        fake_out = ToolOutcome(
            "succeeded",
            "wait",
            "{}",
            {"waiting_human_handoff": True, "handoff_request_id": sec_req["request_id"], "handoff_kind": "secret"},
        )
        awaited = await_browser_handoff_if_needed(fake_out, handoff_store=store, timeout=0.2)
        assert awaited.status == "failed"
        assert awaited.error_code == "BROWSER_HANDOFF_CANCELLED"
        assert awaited.payload["handoff_status"] == "cancelled"

        # 6. Active request includes 'submitting' and pauses secret screencast (R4-B02)
        sec_req2 = store.create_request(
            conversation_id="conv-sm",
            turn_id="t-sec-2",
            user_id="u1",
            kind="secret",
            reason="2FA",
            field_label="2FA",
            field_ref="e2",
            snapshot_id="s2",
        )
        claimed = store.claim_pending_secret_request(
            "conv-sm", "u1", request_id=sec_req2["request_id"], field_ref="e2", snapshot_id="s2"
        )
        assert claimed is not None and claimed["status"] == "submitting"
        active_now = store.get_active_request("conv-sm", user_id="u1")
        assert active_now is not None and active_now["request_id"] == sec_req2["request_id"]
        assert active_now["status"] == "submitting"
        assert is_secret_handoff_active(active_now) is True
    finally:
        engine.dispose()


def test_r4_b04_submit_vs_close_turn_handoffs_50_iterations_concurrency(tmp_path: Path) -> None:
    """R4-B04: 50 concurrent iterations of POST /browser/control/secret vs close_turn_handoffs.

    Guarantees:
    - ZERO HTTP 200 responses when the DB final status is cancelled/expired/interrupted
    - ZERO CDP injections when cancellation happened before the worker CDP pre-check
    """
    engine = create_local_engine(f"sqlite+pysqlite:///{(tmp_path / 'race50.db').as_posix()}")
    cipher = ProviderSecretCipher(key=Fernet.generate_key().decode("ascii"))
    try:
        upgrade(engine)
        store = PostgresBrowserHandoffStore(engine, cipher=cipher)
        _seed_conv(engine, "conv-race50", "u1")

        # Part A: 50 iterations of threaded race between POST /secret and close_turn_handoffs
        injections_after_cancel: list[int] = []
        http200_on_cancelled: list[tuple[int, dict[str, Any], str]] = []

        registry = BrowserSnapshotRegistry()
        snap_rec = registry.record_snapshot("conv-race50", '- textbox "Senha" [ref=e1]\n')
        snap_id = snap_rec.snapshot_id

        class _RaceAwareCdp:
            def __init__(self) -> None:
                self.current_request_id: str | None = None
                self.injected_count = 0

            def send(self, _target_id: str | None, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
                if method == "Accessibility.getFullAXTree":
                    return {"nodes": [{"role": {"value": "textbox"}, "name": {"value": "Senha"}, "backendDOMNodeId": 11}]}
                if method == "DOM.describeNode":
                    return {"node": {"nodeName": "INPUT", "attributes": ["type", "password"]}}
                if method == "Input.insertText":
                    self.injected_count += 1
                    time.sleep(0.002)
                    return {}
                return {}

            def close(self) -> None:
                return None

        cdp = _RaceAwareCdp()
        filler = SecretFiller(registry=registry, cdp_caller=cdp.send)
        ctrl = WorkerControlServer(
            conversation_id="conv-race50",
            user_id="u1",
            secret_filler=filler,
            handoff_store=store,
        )
        worker_port = ctrl.start()
        store.upsert_cdp_session(
            conversation_id="conv-race50",
            user_id="u1",
            cdp_port=9222,
            proxy_port=9223,
            worker_control_port=worker_port,
            control_token=ctrl.control_token,
            latest_snapshot_id=snap_id,
        )
        app = _make_app(engine, store, cipher)
        client = TestClient(app)

        try:
            for i in range(50):
                turn_id = f"turn-race-{i}"
                req = store.create_request(
                    conversation_id="conv-race50",
                    turn_id=turn_id,
                    user_id="u1",
                    kind="secret",
                    reason=f"Race {i}",
                    field_label="Senha",
                    field_ref="e1",
                    snapshot_id=snap_id,
                )
                rid = req["request_id"]
                barrier = threading.Barrier(2)
                submit_out: list[tuple[int, dict[str, Any]]] = []

                def _do_submit(
                    _rid=rid,
                    _barrier=barrier,
                    _out=submit_out,
                    _idx=i,
                ) -> None:
                    _barrier.wait()
                    r = client.post(
                        "/v1/conversations/conv-race50/browser/control/secret",
                        json={
                            "request_id": _rid,
                            "field_ref": "e1",
                            "snapshot_id": snap_id,
                            "secret_value": f"SecretValue#{_idx}",
                        },
                    )
                    _out.append((r.status_code, r.json()))

                def _do_cancel(_tid=turn_id, _idx=i, _barrier=barrier) -> None:
                    _barrier.wait()
                    if _idx % 3 == 1:
                        time.sleep(0.002)
                    elif _idx % 3 == 2:
                        time.sleep(0.015)
                    store.close_turn_handoffs(turn_id=_tid, conversation_id="conv-race50", new_status="cancelled")

                t_sub = threading.Thread(target=_do_submit)
                t_can = threading.Thread(target=_do_cancel)
                t_sub.start()
                t_can.start()
                t_sub.join(timeout=10.0)
                t_can.join(timeout=10.0)

                assert len(submit_out) == 1
                code, body = submit_out[0]
                final_row = store.get_request(rid)
                assert final_row is not None
                final_status = final_row["status"]
                assert final_status in {"completed", "cancelled"}
                if code == 200:
                    if final_status != "completed" or body.get("status") != "completed":
                        http200_on_cancelled.append((i, body, final_status))
                else:
                    assert code == 409
                    assert body.get("ok") is False
                    if final_status == "completed":
                        http200_on_cancelled.append((i, body, final_status))

            # Part B: Explicit deterministic mid-CDP cancellation -> MUST return HTTP 409 with status='cancelled'
            worker_entered = threading.Event()
            worker_release = threading.Event()

            class _SlowWorker(http.server.BaseHTTPRequestHandler):
                def log_message(self, format, *args):
                    return None

                def do_POST(self):
                    length = int(self.headers.get("Content-Length", "0"))
                    _ = self.rfile.read(length)
                    worker_entered.set()
                    worker_release.wait(timeout=5.0)
                    raw = json.dumps({"ok": True, "status": "filled", "secret_ending": "••99"}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SlowWorker)
            slow_port = httpd.server_address[1]
            t_srv = threading.Thread(target=httpd.serve_forever, daemon=True)
            t_srv.start()
            try:
                store.upsert_cdp_session(
                    conversation_id="conv-race50",
                    user_id="u1",
                    cdp_port=9222,
                    proxy_port=9223,
                    worker_control_port=slow_port,
                    control_token="slow-tok",
                    latest_snapshot_id=snap_id,
                )
                req_det = store.create_request(
                    conversation_id="conv-race50",
                    turn_id="turn-det-cancel",
                    user_id="u1",
                    kind="secret",
                    reason="Det cancel",
                    field_label="Senha",
                    field_ref="e1",
                    snapshot_id=snap_id,
                )
                det_out: list[tuple[int, dict[str, Any]]] = []

                def _det_submit():
                    r = client.post(
                        "/v1/conversations/conv-race50/browser/control/secret",
                        json={
                            "request_id": req_det["request_id"],
                            "field_ref": "e1",
                            "snapshot_id": snap_id,
                            "secret_value": "DetSecret#99",
                        },
                    )
                    det_out.append((r.status_code, r.json()))

                t_det = threading.Thread(target=_det_submit)
                t_det.start()
                assert worker_entered.wait(timeout=5.0)
                closed = store.close_turn_handoffs(
                    turn_id="turn-det-cancel", conversation_id="conv-race50", new_status="cancelled"
                )
                assert closed == 1
                worker_release.set()
                t_det.join(timeout=5.0)

                assert len(det_out) == 1
                det_code, det_body = det_out[0]
                assert det_code == 409
                assert det_body["ok"] is False
                assert det_body["status"] == "cancelled"
                assert store.get_request(req_det["request_id"])["status"] == "cancelled"
            finally:
                httpd.shutdown()
                httpd.server_close()

            # Part C: Cancelled before WorkerControlServer pre-check -> ZERO CDP injection!
            store.upsert_cdp_session(
                conversation_id="conv-race50",
                user_id="u1",
                cdp_port=9222,
                proxy_port=9223,
                worker_control_port=worker_port,
                control_token=ctrl.control_token,
                latest_snapshot_id=snap_id,
            )
            req_pre = store.create_request(
                conversation_id="conv-race50",
                turn_id="turn-pre-cancel",
                user_id="u1",
                kind="secret",
                reason="Pre cancel",
                field_label="Senha",
                field_ref="e1",
                snapshot_id=snap_id,
            )
            claimed_pre = store.claim_pending_secret_request(
                "conv-race50", "u1", request_id=req_pre["request_id"], field_ref="e1", snapshot_id=snap_id
            )
            assert claimed_pre is not None
            store.close_turn_handoffs(turn_id="turn-pre-cancel", conversation_id="conv-race50", new_status="cancelled")
            before_inj = cdp.injected_count
            from agentos.api.browser_control_routes import _forward_secret_to_worker

            st_pre, resp_pre = _forward_secret_to_worker(
                worker_control_port=worker_port,
                control_token=ctrl.control_token,
                request_id=req_pre["request_id"],
                field_ref="e1",
                snapshot_id=snap_id,
                secret_value="NeverInjected#1",
            )
            assert st_pre == 409
            assert resp_pre["error"] == "HANDOFF_CLOSED_DURING_SUBMIT"
            assert cdp.injected_count == before_inj, "Worker injected secret into CDP after turn cancellation!"

            assert not http200_on_cancelled, f"Found HTTP 200/DB mismatches: {http200_on_cancelled[:5]}"
            assert not injections_after_cancel
        finally:
            ctrl.stop()
    finally:
        engine.dispose()
