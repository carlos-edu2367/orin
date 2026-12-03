"""Integration tests for authenticated browser screencast WebSocket isolation & secret pause (Onda 3 / Etapa 3.14 / R-42, R-43)."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert
from starlette.websockets import WebSocketDisconnect

from agentos.api.gateway import create_app
from agentos.browser.handoff_store import PostgresBrowserHandoffStore
from agentos.persistence.postgres.schema import conversations, metadata
from agentos.persistence.provider_secrets import ProviderSecretCipher


@pytest.fixture(autouse=True)
def _enable_browser_human_handoff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    cfg = tmp_path / "orin_cfg_handoff"
    cfg.mkdir(exist_ok=True)
    (cfg / "settings.json").write_text(
        json.dumps({"browser": {"humanHandoff": {"enabled": True}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ORIN_USER_DIR", str(cfg))


class _FakeScreencastBridge:
    def __init__(self) -> None:
        self.started_count = 0
        self.stopped_count = 0
        self.dispatched_inputs: list[dict[str, Any]] = []
        self._frame_sent = False

    async def connect(self) -> bool:
        return True

    async def start_screencast(self) -> None:
        self.started_count += 1

    async def stop_screencast(self) -> None:
        self.stopped_count += 1

    async def next_frame(self, *, timeout: float = 0.1) -> dict[str, Any] | None:
        if not self._frame_sent:
            self._frame_sent = True
            return {"type": "frame", "data": "ZmFrZS1qcGVn", "metadata": {"deviceWidth": 1280, "deviceHeight": 720}}
        return None

    async def dispatch_input(self, event: dict[str, Any]) -> None:
        self.dispatched_inputs.append(event)

    async def close(self) -> None:
        return None


def _build_ws_test_app(
    tmp_path: Path,
    *,
    public_origin: str | None = None,
):
    db_file = tmp_path / "ws_iso.db"
    engine = create_engine(f"sqlite+pysqlite:///{db_file}", future=True)
    metadata.create_all(engine)
    cipher = ProviderSecretCipher(key="test-key-ws-314")
    store = PostgresBrowserHandoffStore(engine, cipher=cipher)
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(conversations).values(
                conversation_id="conv-a",
                user_id="user-a",
                title="Conv A",
                provider="anthropic",
                model_id="claude-sonnet-4-5",
                state="active",
                created_at=now,
                updated_at=now,
            )
        )

    bridges: list[_FakeScreencastBridge] = []

    def _factory(**_kw: Any) -> _FakeScreencastBridge:
        b = _FakeScreencastBridge()
        bridges.append(b)
        return b

    tokens = {
        "tok-a": SimpleNamespace(user_id="user-a", scopes=frozenset({"api"}), credential_ref="cred-a"),
        "tok-b": SimpleNamespace(user_id="user-b", scopes=frozenset({"api"}), credential_ref="cred-b"),
    }

    class _Security:
        requires_loopback_client = False

        def authenticate(self, *, bearer_token=None, session_id=None):
            key = bearer_token or session_id
            if key in tokens:
                return tokens[key]
            raise PermissionError("bad token")

        def authorize(self, *args, **kwargs):
            return None

        def validate_csrf(self, *args, **kwargs):
            return None

    services = SimpleNamespace(
        engine=engine,
        security=_Security(),
        capabilities=SimpleNamespace(require=lambda _name: None, host_folders=False, profile_files=False),
        browser_handoff_store=store,
        provider_cipher=cipher,
        public_origin=public_origin,
        cdp_screencast_factory=_factory,
        execution_application=None,
        conversation_application=None,
    )
    app = create_app(services)
    return app, store, bridges, engine


def test_ws_rejects_malicious_origin_and_cross_profile_user_b(tmp_path: Path) -> None:
    app, _store, _bridges, engine = _build_ws_test_app(tmp_path)
    client = TestClient(app)
    try:
        # 1) Malicious Origin -> 4403
        with pytest.raises(WebSocketDisconnect) as exc_origin:
            with client.websocket_connect(
                "/v1/conversations/conv-a/browser/screen",
                headers={"Origin": "https://evil.attacker.example", "Authorization": "Bearer tok-a"},
            ):
                pass
        assert exc_origin.value.code == 4403

        # 2) Unauthenticated (same exact origin) -> 4401
        with pytest.raises(WebSocketDisconnect) as exc_unauth:
            with client.websocket_connect(
                "/v1/conversations/conv-a/browser/screen",
                headers={"Origin": "http://testserver"},
            ):
                pass
        assert exc_unauth.value.code == 4401

        # 3) Profile B trying to open Profile A's conversation (same exact origin) -> 4404
        with pytest.raises(WebSocketDisconnect) as exc_cross:
            with client.websocket_connect(
                "/v1/conversations/conv-a/browser/screen",
                headers={"Origin": "http://testserver", "Authorization": "Bearer tok-b"},
            ):
                pass
        assert exc_cross.value.code == 4404

        # 4) B-09: Cross-port localhost CSWSH & unpackaged app:// MUST be rejected with 4403
        for bad_local_origin in (
            "http://localhost:3000",
            "http://127.0.0.1:5173",
            "app://orin",
        ):
            with pytest.raises(WebSocketDisconnect) as exc_cswsh:
                with client.websocket_connect(
                    "/v1/conversations/conv-a/browser/screen",
                    headers={"Origin": bad_local_origin, "Authorization": "Bearer tok-a"},
                ):
                    pass
            assert exc_cswsh.value.code == 4403, f"expected 4403 for {bad_local_origin}"
    finally:
        engine.dispose()


def test_ws_server_mode_rejects_localhost_and_app_origins(tmp_path: Path, monkeypatch) -> None:
    """B-09: In RuntimeMode.SERVER / with public_origin, localhost and app:// MUST be rejected."""
    monkeypatch.setenv("ORIN_ELECTRON_PACKAGED", "1")
    app, _store, _bridges, engine = _build_ws_test_app(tmp_path, public_origin="https://orin.example.com")
    client = TestClient(app)
    try:
        for bad_origin in (
            "http://localhost:3000",
            "http://127.0.0.1:49200",
            "app://orin",
            "https://evil.example",
        ):
            with pytest.raises(WebSocketDisconnect) as exc:
                with client.websocket_connect(
                    "/v1/conversations/conv-a/browser/screen",
                    headers={"Origin": bad_origin, "Authorization": "Bearer tok-a"},
                ):
                    pass
            assert exc.value.code == 4403, f"SERVER mode must reject {bad_origin}"
    finally:
        engine.dispose()


def test_ws_local_mode_accepts_app_origin_only_when_electron_packaged(tmp_path: Path, monkeypatch) -> None:
    """B-09: app:// origin is only accepted in local mode when running inside packaged Electron."""
    app, _store, _bridges, engine = _build_ws_test_app(tmp_path)
    client = TestClient(app)
    try:
        monkeypatch.delenv("ORIN_ELECTRON_PACKAGED", raising=False)
        monkeypatch.delenv("ORIN_DESKTOP_PACKAGED", raising=False)
        with pytest.raises(WebSocketDisconnect) as exc_unpacked:
            with client.websocket_connect(
                "/v1/conversations/conv-a/browser/screen",
                headers={"Origin": "app://orin", "Authorization": "Bearer tok-a"},
            ):
                pass
        assert exc_unpacked.value.code == 4403

        monkeypatch.setenv("ORIN_ELECTRON_PACKAGED", "1")
        with client.websocket_connect(
            "/v1/conversations/conv-a/browser/screen",
            headers={"Origin": "app://orin", "Authorization": "Bearer tok-a"},
        ) as ws:
            msg = ws.receive_json()
            assert msg["type"] == "control_state"
    finally:
        engine.dispose()


def test_ws_server_mode_accepts_public_origin_blocks_input_without_takeover_and_pauses_on_secret(
    tmp_path: Path,
) -> None:
    app, store, bridges, engine = _build_ws_test_app(tmp_path, public_origin="https://orin.example.com")
    client = TestClient(app)
    try:
        # Accepted under ORIN_PUBLIC_URL with bearer subprotocol
        with client.websocket_connect(
            "/v1/conversations/conv-a/browser/screen",
            headers={"Origin": "https://orin.example.com"},
            subprotocols=["orin.bearer.tok-a"],
        ) as ws:
            initial = ws.receive_json()
            assert initial["type"] == "control_state"
            assert initial["holder"] == "agent"
            assert initial["secret_paused"] is False

            # Input MUST be rejected while agent holds control
            ws.send_json({"type": "mouse", "eventType": "mousePressed", "x": 100, "y": 200})
            resp = ws.receive_json()
            if resp["type"] == "frame":
                resp = ws.receive_json()
            assert resp["type"] == "input_rejected"
            assert resp["reason"] == "human_control_required"
            assert bridges[0].dispatched_inputs == []

            # Take human control -> input is accepted and dispatched to CDP
            store.take_control("conv-a", "user-a")
            ws.send_json({"type": "mouse", "eventType": "mousePressed", "x": 120, "y": 240})
            resp2 = ws.receive_json()
            if resp2["type"] == "frame":
                resp2 = ws.receive_json()
            assert resp2["type"] == "input_accepted"
            assert len(bridges[0].dispatched_inputs) == 1

            # Create pending secret request -> screencast MUST stop and send screencast_paused
            store.release_control("conv-a", "user-a")
            store.create_request(
                conversation_id="conv-a",
                turn_id="t1",
                user_id="user-a",
                kind="secret",
                source="model",
                reason="Digite sua senha",
                field_label="Senha",
                field_ref="e5",
                snapshot_id="snap_1",
            )
            ws.send_json({"type": "sync"})
            seen_types: list[dict[str, Any]] = []
            for _ in range(3):
                pkt = ws.receive_json()
                seen_types.append(pkt)
                if pkt.get("type") == "control_state":
                    break
            assert any(p.get("type") == "screencast_paused" and p.get("reason") == "secret_entry" for p in seen_types)
            assert bridges[0].stopped_count >= 1
    finally:
        engine.dispose()


def test_r2_b04_ws_rejects_missing_or_blank_origin_with_cookie_and_server_without_public_origin(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """R2-B04:
    - Cookie auth with missing, empty or whitespace-only Origin MUST be rejected (4403) in LOCAL and SERVER.
    - Real ApiServices with InstanceCapabilities.for_mode(RuntimeMode.SERVER) and public_origin=None
      MUST fail closed (4403) without reading ORIN_MODE env.
    - Malformed Origin with path and untrusted app:// host MUST be rejected (4403).
    - Desktop/PAT bearer auth without Origin still works in LOCAL mode.
    """
    from agentos.api.gateway import ApiServices
    from agentos.api.security import AuthenticatedPrincipal, InMemorySecurityService
    from agentos.configuration.capabilities import InstanceCapabilities
    from agentos.configuration.mode import RuntimeMode

    monkeypatch.delenv("ORIN_MODE", raising=False)
    monkeypatch.delenv("ORIN_PUBLIC_URL", raising=False)

    def _make_real_app(sub: Path, *, mode: RuntimeMode, public_origin: str | None = None):
        sub.mkdir(parents=True, exist_ok=True)
        eng = create_engine(f"sqlite+pysqlite:///{sub / 'ws_r2.db'}", future=True)
        metadata.create_all(eng)
        cipher = ProviderSecretCipher(key="test-key-ws-r2-b04")
        store = PostgresBrowserHandoffStore(eng, cipher=cipher)
        now = datetime.now(UTC)
        with eng.begin() as conn:
            conn.execute(
                insert(conversations).values(
                    conversation_id="conv-a",
                    user_id="user-a",
                    title="Conv A",
                    provider="openai",
                    model_id="gpt-5",
                    state="active",
                    created_at=now,
                    updated_at=now,
                )
            )
        sec = InMemorySecurityService()
        pa = AuthenticatedPrincipal("user-a", "cred-a", frozenset({"api"}), "pat")
        sec.add_pat("tok-a", pa)
        sec.add_session("sess-a", pa, csrf_token="csrf-a")
        svc = ApiServices(
            security=sec,
            capabilities=InstanceCapabilities.for_mode(mode),
            public_origin=public_origin,
        )
        svc.engine = eng  # type: ignore[attr-defined]
        svc.browser_handoff_store = store  # type: ignore[attr-defined]
        svc.provider_cipher = cipher  # type: ignore[attr-defined]
        svc.cdp_screencast_factory = lambda **_kw: _FakeScreencastBridge()  # type: ignore[attr-defined]
        return create_app(svc), eng

    # 1. LOCAL mode: cookie without Origin, empty Origin, whitespace Origin, path-in-Origin, untrusted app:// -> 4403
    app_local, eng_local = _make_real_app(tmp_path / "local", mode=RuntimeMode.LOCAL, public_origin=None)
    try:
        client_local = TestClient(app_local)
        client_local.cookies.set("agentos_session", "sess-a")
        for bad_headers in (
            {},
            {"Origin": ""},
            {"Origin": "   "},
            {"Origin": "http://testserver/evil/path"},
        ):
            with pytest.raises(WebSocketDisconnect) as exc:
                with client_local.websocket_connect("/v1/conversations/conv-a/browser/screen", headers=bad_headers):
                    pass
            assert exc.value.code == 4403, f"LOCAL cookie must reject {bad_headers}"

        # Packaged Electron: app://evil.attacker rejected, app://orin accepted
        monkeypatch.setenv("ORIN_ELECTRON_PACKAGED", "1")
        with pytest.raises(WebSocketDisconnect) as exc_app_evil:
            with client_local.websocket_connect(
                "/v1/conversations/conv-a/browser/screen",
                headers={"Origin": "app://evil.attacker", "Authorization": "Bearer tok-a"},
            ):
                pass
        assert exc_app_evil.value.code == 4403

        # Desktop/PAT Bearer token without Origin is still accepted in LOCAL mode
        client_local.cookies.clear()
        with client_local.websocket_connect(
            "/v1/conversations/conv-a/browser/screen",
            headers={"Authorization": "Bearer tok-a"},
        ) as ws:
            assert ws.receive_json()["type"] == "control_state"
    finally:
        eng_local.dispose()

    # 2. SERVER mode WITH public_origin: cookie with missing/blank Origin MUST be rejected (4403)
    app_srv, eng_srv = _make_real_app(
        tmp_path / "srv",
        mode=RuntimeMode.SERVER,
        public_origin="https://orin.example.com",
    )
    try:
        client_srv = TestClient(app_srv)
        client_srv.cookies.set("agentos_session", "sess-a")
        for bad_headers in ({}, {"Origin": ""}, {"Origin": "   "}, {"Origin": "https://orin.example.com/evil"}):
            with pytest.raises(WebSocketDisconnect) as exc:
                with client_srv.websocket_connect("/v1/conversations/conv-a/browser/screen", headers=bad_headers):
                    pass
            assert exc.value.code == 4403, f"SERVER cookie must reject {bad_headers}"

        # Valid exact public_origin with cookie works
        with client_srv.websocket_connect(
            "/v1/conversations/conv-a/browser/screen",
            headers={"Origin": "https://orin.example.com"},
        ) as ws:
            assert ws.receive_json()["type"] == "control_state"
    finally:
        eng_srv.dispose()

    # 3. Real ApiServices(capabilities=for_mode(SERVER)) WITHOUT public_origin and WITHOUT ORIN_MODE env -> fail closed (4403)
    app_srv_nopub, eng_srv_nopub = _make_real_app(
        tmp_path / "srv_nopub",
        mode=RuntimeMode.SERVER,
        public_origin=None,
    )
    try:
        client_nopub = TestClient(app_srv_nopub)
        for headers in (
            {"Origin": "http://testserver", "Authorization": "Bearer tok-a"},
            {"Authorization": "Bearer tok-a"},
        ):
            with pytest.raises(WebSocketDisconnect) as exc:
                with client_nopub.websocket_connect("/v1/conversations/conv-a/browser/screen", headers=headers):
                    pass
            assert exc.value.code == 4403, f"SERVER without public_origin must fail closed for {headers}"
    finally:
        eng_srv_nopub.dispose()


def test_r4_b02_b03_ws_stays_paused_during_submitting_and_accepts_canonical_taken(tmp_path: Path) -> None:
    """R4-B02 & R4-B03: screencast stays paused during status='submitting' with zero frames leaked,
    and canonical status='taken' behaves identically to legacy 'human' on REST and WS.
    """
    app, store, bridges, engine = _build_ws_test_app(tmp_path)
    client = TestClient(app)
    try:
        # 1. Secret handoff: pending -> submitting MUST keep screencast paused and emit zero frames
        sec = store.create_request(
            conversation_id="conv-a",
            turn_id="t-sub",
            user_id="user-a",
            kind="secret",
            reason="Senha",
            field_label="Senha",
            field_ref="e1",
            snapshot_id="s1",
        )
        with client.websocket_connect(
            "/v1/conversations/conv-a/browser/screen",
            headers={"Authorization": "Bearer tok-a", "Origin": "http://testserver"},
        ) as ws:
            m1 = ws.receive_json()
            m2 = ws.receive_json()
            assert m1["type"] == "screencast_paused"
            assert m2["type"] == "control_state" and m2["secret_paused"] is True

            claimed = store.claim_pending_secret_request(
                "conv-a", "user-a", request_id=sec["request_id"], field_ref="e1", snapshot_id="s1"
            )
            assert claimed is not None and claimed["status"] == "submitting"

            g_sub = client.get(
                "/v1/conversations/conv-a/browser/control",
                headers={"Authorization": "Bearer tok-a"},
            ).json()
            assert g_sub["active_request"] is not None
            assert g_sub["active_request"]["status"] == "submitting"

            ws.send_json({"type": "sync"})
            sync_msg = ws.receive_json()
            assert sync_msg["type"] == "control_state"
            assert sync_msg["secret_paused"] is True
            assert sync_msg["holder"] == "agent"
            assert bridges and bridges[-1].started_count == 0

            # Complete secret -> now screencast resumes
            transitioned, done = store.complete_secret_request(
                "conv-a", "user-a", request_id=sec["request_id"], secret_ending="••42"
            )
            assert transitioned is True and done is not None and done["status"] == "completed"

        # 2. Canonical 'taken' status matches REST holder='human' and WS input_accepted
        help_req = store.create_request(
            conversation_id="conv-a",
            turn_id="t-taken",
            user_id="user-a",
            kind="help",
            reason="CAPTCHA",
        )
        moved, after_taken = store.transition_request(
            help_req["request_id"], "taken", held_by="user-a", user_id="user-a"
        )
        assert moved is True and after_taken is not None and after_taken["status"] == "taken"
        g_taken = client.get(
            "/v1/conversations/conv-a/browser/control",
            headers={"Authorization": "Bearer tok-a"},
        ).json()
        assert g_taken["holder"] == "human"

        with client.websocket_connect(
            "/v1/conversations/conv-a/browser/screen",
            headers={"Authorization": "Bearer tok-a", "Origin": "http://testserver"},
        ) as ws:
            ctrl = ws.receive_json()
            assert ctrl["type"] == "control_state"
            assert ctrl["holder"] == "human"
            assert ctrl["secret_paused"] is False
            ws.send_json({"type": "mouse", "eventType": "mousePressed", "x": 10, "y": 20})
            # Next message may be a frame or input_accepted; drain up to 3 messages
            replies = [ws.receive_json()]
            if replies[0]["type"] == "frame":
                replies.append(ws.receive_json())
            assert any(r.get("type") == "input_accepted" for r in replies), f"Expected input_accepted, got {replies}"
    finally:
        engine.dispose()


