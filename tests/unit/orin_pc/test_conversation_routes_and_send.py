"""Tests for Orin PC conversation routes and per-message capture in gateway send/queue handlers."""
from __future__ import annotations

import base64
from io import BytesIO
import os
from pathlib import Path
import time
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image
import sqlalchemy as sa

from agentos.api import ApiServices, AuthenticatedPrincipal, InMemorySecurityService, create_app
from agentos.configuration.capabilities import InstanceCapabilities
from agentos.configuration.mode import RuntimeMode
from agentos.conversations.chat import ChatApplication, PostgresChatStore
from agentos.orin_pc.capture import consume_queued_context
from agentos.orin_pc.models import PcSettings
from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
from agentos.persistence.postgres.schema import (
    conversation_activity_events,
    conversation_message_attachments,
    conversation_messages,
    conversation_turns,
    metadata,
)
from agentos.persistence.sqlite import create_local_engine
from agentos.remote_access import RemoteBoundaryApp
from agentos.uploads.staging import UploadStaging


def _png_b64(width: int = 640, height: int = 360) -> str:
    img = Image.new("RGB", (width, height), color=(50, 90, 150))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


class _FakeOrinPcClient:
    def __init__(
        self,
        *,
        running: bool = True,
        context_sharing: bool = True,
        fail: bool = False,
    ) -> None:
        self.running = running
        self.context_sharing = context_sharing
        self.fail = fail
        self.screenshot_calls = 0
        self.snapshot_calls = 0

    def is_running(self) -> bool:
        return self.running

    def settings(self) -> PcSettings:
        return PcSettings(context_sharing=self.context_sharing)

    def screenshot(self, *, fmt: str = "jpeg", quality: int = 80) -> dict[str, Any]:
        self.screenshot_calls += 1
        if self.fail:
            raise RuntimeError("screenshot unavailable")
        return {"media_type": "image/png", "width": 640, "height": 360, "data_b64": _png_b64()}

    def snapshot(self, *, max_chars: int = 6000) -> dict[str, Any]:
        self.snapshot_calls += 1
        if self.fail:
            raise RuntimeError("snapshot unavailable")
        return {
            "captured_at": "2026-12-10T16:15:00Z",
            "screen": {"width": 1600, "height": 900},
            "active_window": {"title": "index.ts - VS Code", "app": "code"},
            "windows": [{"title": "index.ts - VS Code", "app": "code"}],
            "selection": "",
            "editor": None,
            "terminal": {"log": "/home/orin/.orin-pc/term/1.log", "tail": "$ npm test\nok"},
            "browser": None,
        }


def _build_env(
    tmp_path: Path,
    *,
    pc_client: _FakeOrinPcClient | None = None,
    server_mode: bool = False,
) -> tuple[TestClient, Any, PostgresChatStore, sa.Engine, UploadStaging]:
    engine = create_local_engine(f"sqlite:///{(tmp_path / 'gw.db').as_posix()}")
    metadata.create_all(engine)
    store = PostgresChatStore(engine, activity_store=PostgresAgenticActivityStore(engine, cursor_secret="test-secret"))
    conv_app = ChatApplication(store)
    uploads = UploadStaging(tmp_path / "staged")
    security = InMemorySecurityService()
    security.add_pat("tok-a", AuthenticatedPrincipal(user_id="user-a", credential_ref="pat-a", scopes=frozenset({"api"})))
    security.add_pat("tok-b", AuthenticatedPrincipal(user_id="user-b", credential_ref="pat-b", scopes=frozenset({"api"})))
    caps = InstanceCapabilities.for_mode(RuntimeMode.SERVER if server_mode else RuntimeMode.LOCAL)
    services = ApiServices(
        security=security,
        conversation_application=conv_app,
        uploads=uploads,
        workspace_root=tmp_path / "workspaces",
        capabilities=caps,
    )
    if pc_client is not None:
        services.orin_pc_client = pc_client  # type: ignore[attr-defined]
    app = create_app(services)
    return TestClient(app, base_url="http://127.0.0.1"), app, store, engine, uploads


def test_orin_pc_conversation_routes_create_list_isolation_and_boundaries(tmp_path: Path) -> None:
    client, app, store, engine, _ = _build_env(tmp_path)
    try:
        h_a = {"Authorization": "Bearer tok-a", "X-Orin-Request": "1"}
        h_b = {"Authorization": "Bearer tok-b", "X-Orin-Request": "1"}

        # Create two linked conversations for user-a and one for user-b.
        r1 = client.post("/v1/orin-pc/conversations", headers=h_a, json={"title": "Primeiro PC"})
        assert r1.status_code == 201
        cid1 = r1.json()["conversation_id"]
        assert r1.headers.get("cache-control") == "no-store"

        r2 = client.post("/v1/orin-pc/conversations", headers=h_a)
        assert r2.status_code == 201
        cid2 = r2.json()["conversation_id"]

        r_b = client.post("/v1/orin-pc/conversations", headers=h_b, json={"title": "PC do B"})
        assert r_b.status_code == 201
        cid_b = r_b.json()["conversation_id"]

        # Create a regular (non-linked) conversation for user-a.
        normal = store.create(
            user_id="user-a",
            message="oi",
            provider="openai",
            model_id="gpt-4o",
            idempotency_key="norm-1",
        )

        # GET /v1/orin-pc/conversations lists only caller's linked conversations, newest first.
        listed = client.get("/v1/orin-pc/conversations", headers=h_a)
        assert listed.status_code == 200
        convs = listed.json()["conversations"]
        assert [c["id"] for c in convs] == [cid2, cid1]
        assert all(set(c.keys()) == {"id", "title", "updated_at"} for c in convs)
        assert cid_b not in [c["id"] for c in convs]
        assert normal.conversation_id not in [c["id"] for c in convs]

        # Standard list, header, and detail payloads expose orin_pc_linked accurately.
        all_list = client.get("/v1/conversations", headers=h_a).json()["items"]
        by_id = {item["conversation_id"]: item for item in all_list}
        assert by_id[cid1]["orin_pc_linked"] is True
        assert by_id[normal.conversation_id]["orin_pc_linked"] is False

        detail = client.get(f"/v1/conversations/{cid1}", headers=h_a).json()
        assert detail["orin_pc_linked"] is True
        assert detail["mode"] == "chat"

        header = store.get_header(cid1, "user-a")
        assert header["orin_pc_linked"] is True

        # Remote boundary must reject both routes.
        remote_client = TestClient(RemoteBoundaryApp(app))
        assert remote_client.post("/v1/orin-pc/conversations", headers=h_a, json={}).status_code == 403
        assert remote_client.get("/v1/orin-pc/conversations", headers=h_a).status_code == 403
    finally:
        engine.dispose()


def test_orin_pc_conversation_routes_refused_in_server_mode(tmp_path: Path) -> None:
    client, _app, _store, engine, _ = _build_env(tmp_path, server_mode=True)
    try:
        headers = {"Authorization": "Bearer tok-a", "X-Orin-Request": "1"}
        assert client.post("/v1/orin-pc/conversations", headers=headers, json={}).status_code == 404
        assert client.get("/v1/orin-pc/conversations", headers=headers).status_code == 404
    finally:
        engine.dispose()


def test_orin_pc_create_conversation_enforces_csrf_headers(tmp_path: Path) -> None:
    """M9: POST /v1/orin-pc/conversations requires X-Orin-Request: 1 and valid Origin/Sec-Fetch-Site."""
    client, _app, _store, engine, _ = _build_env(tmp_path)
    try:
        base_auth = {"Authorization": "Bearer tok-a"}

        # Missing X-Orin-Request -> 403 csrf_required.
        r_missing = client.post("/v1/orin-pc/conversations", headers=base_auth, json={})
        assert r_missing.status_code == 403
        assert r_missing.json()["error"]["code"] == "csrf_required"

        # Wrong X-Orin-Request value -> 403 csrf_required.
        r_bad_val = client.post(
            "/v1/orin-pc/conversations",
            headers={**base_auth, "X-Orin-Request": "0"},
            json={},
        )
        assert r_bad_val.status_code == 403
        assert r_bad_val.json()["error"]["code"] == "csrf_required"

        # Cross-origin Origin header -> 403 csrf_required.
        r_bad_origin = client.post(
            "/v1/orin-pc/conversations",
            headers={**base_auth, "X-Orin-Request": "1", "Origin": "https://evil.example"},
            json={},
        )
        assert r_bad_origin.status_code == 403
        assert r_bad_origin.json()["error"]["code"] == "csrf_required"

        # Cross-site Sec-Fetch-Site -> 403 csrf_required.
        r_cross_site = client.post(
            "/v1/orin-pc/conversations",
            headers={**base_auth, "X-Orin-Request": "1", "Sec-Fetch-Site": "cross-site"},
            json={},
        )
        assert r_cross_site.status_code == 403
        assert r_cross_site.json()["error"]["code"] == "csrf_required"

        # Valid same-origin Origin + Sec-Fetch-Site -> 201.
        r_ok_same = client.post(
            "/v1/orin-pc/conversations",
            headers={
                **base_auth,
                "X-Orin-Request": "1",
                "Origin": "http://127.0.0.1",
                "Sec-Fetch-Site": "same-origin",
            },
            json={"title": "OK same-origin"},
        )
        assert r_ok_same.status_code == 201

        # Valid Sec-Fetch-Site: none -> 201.
        r_ok_none = client.post(
            "/v1/orin-pc/conversations",
            headers={**base_auth, "X-Orin-Request": "1", "Sec-Fetch-Site": "none"},
            json={"title": "OK none"},
        )
        assert r_ok_none.status_code == 201
    finally:
        engine.dispose()


def test_send_message_captures_screenshot_and_context_and_never_blocks_on_failure(tmp_path: Path) -> None:
    pc = _FakeOrinPcClient(running=True, context_sharing=True)
    client, _app, store, engine, uploads = _build_env(tmp_path, pc_client=pc)
    try:
        headers = {"Authorization": "Bearer tok-a", "Idempotency-Key": "send-1"}
        cid = client.post(
            "/v1/orin-pc/conversations",
            headers={"Authorization": "Bearer tok-a", "X-Orin-Request": "1"},
            json={"title": "Dev"},
        ).json()["conversation_id"]

        # Also attach a user file to ensure screenshot is appended alongside user attachments.
        user_up = uploads.store("user-a", "notes.txt", b"hello notes")
        resp = client.post(
            f"/v1/conversations/{cid}/messages",
            headers=headers,
            json={"message": "olha o erro", "attachments": [user_up.upload_id]},
        )
        assert resp.status_code == 201
        turn_id = resp.json()["turn_id"]
        assert pc.screenshot_calls == 1
        assert pc.snapshot_calls == 1

        with engine.connect() as conn:
            msg_id = conn.execute(
                sa.select(conversation_turns.c.user_message_id).where(conversation_turns.c.turn_id == turn_id)
            ).scalar_one()
            ctx_val = conn.execute(
                sa.select(conversation_messages.c.orin_pc_context).where(conversation_messages.c.message_id == msg_id)
            ).scalar_one()
            att_rows = conn.execute(
                sa.select(conversation_message_attachments).where(
                    conversation_message_attachments.c.message_id == msg_id
                )
            ).mappings().all()

        assert isinstance(ctx_val, str) and "<orin_pc_context " in ctx_val
        assert "index.ts - VS Code" in ctx_val
        names = [str(row["original_name"]) for row in att_rows]
        assert "notes.txt" in names
        assert any(name.startswith("orin-pc-tela-") and name.endswith(".jpg") for name in names)

        # Capture failure must NEVER block sending a message and records skipped event.
        pc.fail = True
        resp_fail = client.post(
            f"/v1/conversations/{cid}/messages",
            headers={"Authorization": "Bearer tok-a", "Idempotency-Key": "send-2"},
            json={"message": "continua mesmo sem captura"},
        )
        assert resp_fail.status_code == 201
        turn_id_2 = resp_fail.json()["turn_id"]
        with engine.connect() as conn:
            skipped_events = conn.execute(
                sa.select(conversation_activity_events).where(
                    conversation_activity_events.c.turn_id == turn_id_2,
                    conversation_activity_events.c.event_type == "orin_pc.capture",
                )
            ).mappings().all()
        assert len(skipped_events) == 1
        assert "skipped" in str(skipped_events[0]["payload"])

        # Attachment cap (10 files already attached): screenshot is skipped without blocking.
        pc.fail = False
        ten_ids = [uploads.store("user-a", f"f{i}.txt", b"x").upload_id for i in range(10)]
        resp_cap = client.post(
            f"/v1/conversations/{cid}/messages",
            headers={"Authorization": "Bearer tok-a", "Idempotency-Key": "send-3"},
            json={"message": "dez anexos", "attachments": ten_ids},
        )
        assert resp_cap.status_code == 201
        turn_id_3 = resp_cap.json()["turn_id"]
        with engine.connect() as conn:
            msg_id_3 = conn.execute(
                sa.select(conversation_turns.c.user_message_id).where(conversation_turns.c.turn_id == turn_id_3)
            ).scalar_one()
            att_count_3 = conn.execute(
                sa.select(sa.func.count()).select_from(conversation_message_attachments).where(
                    conversation_message_attachments.c.message_id == msg_id_3
                )
            ).scalar_one()
            cap_events = conn.execute(
                sa.select(conversation_activity_events).where(
                    conversation_activity_events.c.turn_id == turn_id_3,
                    conversation_activity_events.c.event_type == "orin_pc.capture",
                )
            ).mappings().all()
        assert att_count_3 == 10
        assert any("attachment_limit_exceeded" in str(ev["payload"]) for ev in cap_events)

        # Unlinked conversation never calls OrinPcClient.
        calls_before = (pc.screenshot_calls, pc.snapshot_calls)
        plain = store.create(
            user_id="user-a",
            message="normal",
            provider="openai",
            model_id="gpt-4o",
            idempotency_key="plain-1",
        )
        r_plain = client.post(
            f"/v1/conversations/{plain.conversation_id}/messages",
            headers={"Authorization": "Bearer tok-a", "Idempotency-Key": "plain-2"},
            json={"message": "segunda normal"},
        )
        assert r_plain.status_code == 201
        assert (pc.screenshot_calls, pc.snapshot_calls) == calls_before
    finally:
        engine.dispose()


def test_queue_input_during_live_turn_attaches_screenshot_and_persists_context(tmp_path: Path) -> None:
    pc = _FakeOrinPcClient(running=True, context_sharing=True)
    client, _app, store, engine, _uploads = _build_env(tmp_path, pc_client=pc)
    try:
        h_a = {"Authorization": "Bearer tok-a", "X-Orin-Request": "1"}
        cid = client.post("/v1/orin-pc/conversations", headers=h_a, json={"title": "Fila PC"}).json()["conversation_id"]

        # Start an active (queued) turn so the next /queue call lands in conversation_input_queue.
        r_turn = client.post(
            f"/v1/conversations/{cid}/messages",
            headers={**h_a, "Idempotency-Key": "live-1"},
            json={"message": "primeiro turno"},
        )
        assert r_turn.status_code == 201

        r_q = client.post(
            f"/v1/conversations/{cid}/queue",
            headers={**h_a, "Idempotency-Key": "queue-1"},
            json={"message": "mensagem na fila"},
        )
        assert r_q.status_code == 201
        body = r_q.json()
        assert body["queued"] is True
        queue_id = str(body["queue_id"])
        attachments = body.get("attachments") or []
        assert any(str(a.get("original_name", "")).startswith("orin-pc-tela-") for a in attachments)

        # Queued Orin PC context file is saved in the conversation workspace and consumable once.
        ws_root = tmp_path / "workspaces" / cid
        ctx = consume_queued_context(ws_root, queue_id)
        assert ctx is not None
        assert "<orin_pc_context " in ctx
        assert "index.ts - VS Code" in ctx

        # Cancelling a queued input deletes its persisted Orin PC context file (M6).
        r_q2 = client.post(
            f"/v1/conversations/{cid}/queue",
            headers={**h_a, "Idempotency-Key": "queue-2"},
            json={"message": "vai cancelar"},
        )
        assert r_q2.status_code == 201
        queue_id_2 = str(r_q2.json()["queue_id"])
        q2_file = ws_root / ".orin" / "orin-pc-queue" / f"{queue_id_2}.txt"
        assert q2_file.is_file()

        r_del = client.delete(f"/v1/conversations/{cid}/queue/{queue_id_2}", headers=h_a)
        assert r_del.status_code == 200
        assert not q2_file.exists()
    finally:
        engine.dispose()


def test_persisted_orin_pc_context_is_redacted_and_old_screenshots_purged(tmp_path: Path) -> None:
    """M6: secrets are redacted before DB/queue persistence and old screenshots (>7d) are purged on capture."""

    class _SecretPcClient(_FakeOrinPcClient):
        def snapshot(self, *, max_chars: int = 6000) -> dict[str, Any]:
            snap = super().snapshot(max_chars=max_chars)
            snap["terminal"] = {
                "log": "/home/orin/.orin-pc/term/1.log",
                "tail": "export GITHUB_TOKEN=ghp_1234567890abcdefghij1234567890",
            }
            return snap

    pc = _SecretPcClient(running=True, context_sharing=True)
    client, _app, _store, engine, _uploads = _build_env(tmp_path, pc_client=pc)
    try:
        h_a = {"Authorization": "Bearer tok-a", "X-Orin-Request": "1"}
        cid = client.post("/v1/orin-pc/conversations", headers=h_a, json={"title": "M6"}).json()["conversation_id"]

        # Seed a stale Orin PC screenshot (>7 days old) in the conversation workspace.
        ws_uploads = tmp_path / "workspaces" / cid / ".orin" / "uploads"
        ws_uploads.mkdir(parents=True)
        stale_shot = ws_uploads / "orin-pc-tela-000001.jpg"
        stale_shot.write_bytes(b"stale")
        old_ts = time.time() - (8 * 86_400)
        os.utime(stale_shot, (old_ts, old_ts))

        resp = client.post(
            f"/v1/conversations/{cid}/messages",
            headers={**h_a, "Idempotency-Key": "m6-send-1"},
            json={"message": "checa o terminal"},
        )
        assert resp.status_code == 201
        turn_id = resp.json()["turn_id"]
        assert not stale_shot.exists()

        with engine.connect() as conn:
            msg_id = conn.execute(
                sa.select(conversation_turns.c.user_message_id).where(conversation_turns.c.turn_id == turn_id)
            ).scalar_one()
            ctx_val = conn.execute(
                sa.select(conversation_messages.c.orin_pc_context).where(conversation_messages.c.message_id == msg_id)
            ).scalar_one()
        assert isinstance(ctx_val, str)
        assert "ghp_1234567890abcdefghij1234567890" not in ctx_val
        assert "[REDACTED]" in ctx_val

        # Queued message also redacts before writing to .orin/orin-pc-queue/<queue_id>.txt.
        r_q = client.post(
            f"/v1/conversations/{cid}/queue",
            headers={**h_a, "Idempotency-Key": "m6-queue-1"},
            json={"message": "enfileirada"},
        )
        assert r_q.status_code == 201
        q_id = str(r_q.json()["queue_id"])
        q_file = tmp_path / "workspaces" / cid / ".orin" / "orin-pc-queue" / f"{q_id}.txt"
        assert q_file.is_file()
        q_text = q_file.read_text(encoding="utf-8")
        assert "ghp_1234567890abcdefghij1234567890" not in q_text
        assert "[REDACTED]" in q_text
    finally:
        engine.dispose()
