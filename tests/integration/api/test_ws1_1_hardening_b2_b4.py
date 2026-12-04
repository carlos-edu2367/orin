"""TDD tests for WS1.1 security hardening: B2 (live voice WS ownership) and B4 (CSRF master key)."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert
from starlette.websockets import WebSocketDisconnect

from agentos.accounts.session_security import derive_csrf_secret
from agentos.api.gateway import create_app
from agentos.bootstrap.production import compose_production_services
from agentos.configuration.capabilities import RuntimeMode
from agentos.persistence.master_key import save_master_key
from agentos.persistence.postgres.schema import conversations, metadata


def _build_live_voice_app(tmp_path: Path, *, public_origin: str | None = None):
    db_file = tmp_path / "live_voice_b2.db"
    engine = create_engine(f"sqlite+pysqlite:///{db_file.as_posix()}", future=True)
    metadata.create_all(engine)
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(conversations).values(
                conversation_id="conv-owner-a",
                user_id="user-a",
                title="Conv A",
                provider="anthropic",
                model_id="claude-sonnet-4-5",
                state="active",
                created_at=now,
                updated_at=now,
            )
        )

    tokens = {
        "tok-a": SimpleNamespace(
            user_id="user-a",
            scopes=frozenset({"api"}),
            credential_ref="cred-a",
            credential_kind="pat",
            session_id=None,
        ),
        "tok-b": SimpleNamespace(
            user_id="user-b",
            scopes=frozenset({"api"}),
            credential_ref="cred-b",
            credential_kind="pat",
            session_id=None,
        ),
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
        public_origin=public_origin,
        execution_application=None,
        conversation_application=None,
    )
    return create_app(services), engine


@pytest.mark.parametrize("suffix", ["live", "live-voice"])
def test_b2_live_voice_websocket_enforces_ownership_and_origin(tmp_path: Path, suffix: str) -> None:
    app, engine = _build_live_voice_app(tmp_path)
    client = TestClient(app)
    try:
        # 1) Cross-user access MUST be rejected with 4404 before accept
        with pytest.raises(WebSocketDisconnect) as exc_other:
            with client.websocket_connect(
                f"/v1/conversations/conv-owner-a/{suffix}",
                headers={"Origin": "http://testserver", "Authorization": "Bearer tok-b"},
            ):
                pass
        assert exc_other.value.code == 4404

        # 2) Missing conversation MUST be rejected with 4404
        with pytest.raises(WebSocketDisconnect) as exc_missing:
            with client.websocket_connect(
                f"/v1/conversations/conv-does-not-exist/{suffix}",
                headers={"Origin": "http://testserver", "Authorization": "Bearer tok-a"},
            ):
                pass
        assert exc_missing.value.code == 4404

        # 3) Malicious Origin MUST be rejected with 4403
        with pytest.raises(WebSocketDisconnect) as exc_origin:
            with client.websocket_connect(
                f"/v1/conversations/conv-owner-a/{suffix}",
                headers={"Origin": "https://evil.example", "Authorization": "Bearer tok-a"},
            ):
                pass
        assert exc_origin.value.code == 4403

        # 4) Unauthenticated MUST be rejected with 4401
        with pytest.raises(WebSocketDisconnect) as exc_unauth:
            with client.websocket_connect(
                f"/v1/conversations/conv-owner-a/{suffix}",
                headers={"Origin": "http://testserver"},
            ):
                pass
        assert exc_unauth.value.code == 4401

        # 5) Owner via subprotocol orin.bearer.<token> succeeds and receives session.ready
        with client.websocket_connect(
            f"/v1/conversations/conv-owner-a/{suffix}",
            headers={"Origin": "http://testserver"},
            subprotocols=["orin.bearer.tok-a"],
        ) as ws:
            ready = ws.receive_json()
            assert ready["type"] == "session.ready"
    finally:
        engine.dispose()


def test_b4_server_mode_derives_csrf_secret_from_master_key_file_never_empty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in (
        "AGENTOS_PROVIDER_ENCRYPTION_KEY",
        "APP_MASTER_KEY",
        "ORIN_MASTER_KEY",
        "AGENTOS_TEST_POSTGRES_DSN",
    ):
        monkeypatch.delenv(var, raising=False)

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ORIN_DATA_DIR", str(data_dir))
    disk_key = Fernet.generate_key().decode()
    save_master_key(disk_key, data_dir=data_dir)

    engine = create_engine(f"sqlite+pysqlite:///{(tmp_path / 'server_b4.db').as_posix()}", future=True)
    metadata.create_all(engine)
    try:
        services = compose_production_services(
            engine,
            mode=RuntimeMode.SERVER,
            public_origin="https://orin.example.com",
        )
        assert services.accounts is not None
        csrf_secret = services.accounts.sessions._csrf_secret
        assert csrf_secret == derive_csrf_secret(disk_key)
        assert csrf_secret != derive_csrf_secret("")
    finally:
        engine.dispose()


def test_b4_server_mode_fails_closed_when_no_master_key_exists(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in (
        "AGENTOS_PROVIDER_ENCRYPTION_KEY",
        "APP_MASTER_KEY",
        "ORIN_MASTER_KEY",
        "ORIN_DATA_DIR",
        "AGENTOS_TEST_POSTGRES_DSN",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("agentos.persistence.master_key.load_master_key", lambda **_kw: None)

    engine = create_engine(f"sqlite+pysqlite:///{(tmp_path / 'server_b4_fail.db').as_posix()}", future=True)
    metadata.create_all(engine)
    try:
        with pytest.raises(ValueError):
            compose_production_services(
                engine,
                mode=RuntimeMode.SERVER,
                public_origin="https://orin.example.com",
            )
    finally:
        engine.dispose()
