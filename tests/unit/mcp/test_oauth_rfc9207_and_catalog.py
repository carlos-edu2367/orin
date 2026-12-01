from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from agentos.api.gateway import _oauth_redirect_uri
from agentos.mcp.auth import McpOAuth, McpOAuthCallbackError, McpOAuthClientIdRequired
from agentos.mcp.catalog import find_catalog_entry
from agentos.mcp.models import McpAuthKind, McpServerState, McpTransport
from agentos.mcp.service import McpServerService
from agentos.persistence.postgres.schema import mcp_servers, metadata
from agentos.persistence.sqlite import create_local_engine


def _setup_engine(tmp_path: Path):
    db = tmp_path / "oauth_r62.db"
    engine = create_local_engine(f"sqlite:///{db.as_posix()}")
    metadata.create_all(engine)
    return engine, db


def _seed_oauth_server(engine, *, server_id: str = "srv-1", user_id: str = "user-1", url: str = "https://mcp.example.com/mcp", catalog_id: str | None = None):
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            sa.insert(mcp_servers).values(
                server_id=server_id,
                user_id=user_id,
                slug="example",
                display_name="Example MCP",
                transport=McpTransport.HTTP.value,
                args=[],
                secret_names=[],
                url=url,
                auth_kind=McpAuthKind.OAUTH.value,
                state=McpServerState.PENDING_APPROVAL.value,
                state_reason="",
                protocol_version="",
                catalog_id=catalog_id,
                created_at=now,
                updated_at=now,
            )
        )


def test_migration_0075_upgrade_and_downgrade(tmp_path: Path) -> None:
    db = tmp_path / "mig0075.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db.as_posix()}")
    command.upgrade(cfg, "0075_mcp_oauth_iss_required")
    engine = create_local_engine(f"sqlite:///{db.as_posix()}")
    cols = {c["name"] for c in sa.inspect(engine).get_columns("mcp_oauth_clients")}
    assert "iss_required" in cols
    command.downgrade(cfg, "0074_web_search_settings")
    cols_after = {c["name"] for c in sa.inspect(engine).get_columns("mcp_oauth_clients")}
    assert "iss_required" not in cols_after
    command.upgrade(cfg, "0075_mcp_oauth_iss_required")


def test_rfc9207_iss_validation_and_manual_client_id_without_dcr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr("agentos.oauth.discovery.public_https", lambda url: url)
    monkeypatch.setattr("agentos.mcp.auth.public_https", lambda url: url)
    monkeypatch.setattr("agentos.oauth.flow.public_https", lambda url: url)

    engine, _ = _setup_engine(tmp_path)
    _seed_oauth_server(engine)

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and str(request.url) == "https://mcp.example.com/mcp":
            return httpx.Response(401, headers={"www-authenticate": 'Bearer scope="read"'})
        if str(request.url).endswith("/.well-known/oauth-protected-resource/mcp"):
            return httpx.Response(
                200,
                json={
                    "resource": "https://mcp.example.com/mcp",
                    "authorization_servers": ["https://auth.example.com"],
                },
            )
        if str(request.url) == "https://auth.example.com/.well-known/oauth-authorization-server":
            return httpx.Response(
                200,
                json={
                    "issuer": "https://auth.example.com",
                    "authorization_endpoint": "https://auth.example.com/authorize",
                    "token_endpoint": "https://auth.example.com/token",
                    "code_challenge_methods_supported": ["S256"],
                    "authorization_response_iss_parameter_supported": True,
                },
            )
        if str(request.url) == "https://auth.example.com/token":
            return httpx.Response(200, json={"access_token": "tok-ok", "token_type": "Bearer", "expires_in": 3600})
        return httpx.Response(404)

    oauth = McpOAuth(engine, http_client_factory=lambda: httpx.Client(transport=httpx.MockTransport(_handler)))

    # Without DCR and without manual client_id -> McpOAuthClientIdRequired
    with pytest.raises(McpOAuthClientIdRequired):
        oauth.start(user_id="user-1", server_id="srv-1", redirect_uri="http://127.0.0.1:49200/v1/mcp/oauth/callback")

    # With manual client_id -> succeeds and stores iss_required=True
    started = oauth.start(
        user_id="user-1",
        server_id="srv-1",
        redirect_uri="http://127.0.0.1:49200/v1/mcp/oauth/callback",
        client_id="manual-cid-123",
    )
    state = parse_qs(urlparse(started.authorization_url).query)["state"][0]
    assert oauth._records.client("srv-1").iss_required is True  # type: ignore[union-attr]

    # Missing iss when iss_required=True -> McpOAuthCallbackError
    with pytest.raises(McpOAuthCallbackError):
        oauth.complete(user_id="user-1", state=state, code="abc", error="", iss="")

    # Mismatched iss -> McpOAuthCallbackError
    started2 = oauth.start(
        user_id="user-1",
        server_id="srv-1",
        redirect_uri="http://127.0.0.1:49200/v1/mcp/oauth/callback",
        client_id="manual-cid-123",
    )
    state2 = parse_qs(urlparse(started2.authorization_url).query)["state"][0]
    with pytest.raises(McpOAuthCallbackError):
        oauth.complete(user_id="user-1", state=state2, code="abc", error="", iss="https://evil.example.com")

    # Matching iss -> completes cleanly
    started3 = oauth.start(
        user_id="user-1",
        server_id="srv-1",
        redirect_uri="http://127.0.0.1:49200/v1/mcp/oauth/callback",
        client_id="manual-cid-123",
    )
    state3 = parse_qs(urlparse(started3.authorization_url).query)["state"][0]
    sid = oauth.complete(user_id="user-1", state=state3, code="abc", error="", iss="https://auth.example.com")
    assert sid == "srv-1"


def test_oauth_redirect_uri_supports_https_public_origin_and_catalog_google_drive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    req = SimpleNamespace(base_url=SimpleNamespace(scheme="http", hostname="127.0.0.1", port=49200))
    assert _oauth_redirect_uri(req, public_origin="https://orin.example.com/") == "https://orin.example.com/v1/mcp/oauth/callback"

    with pytest.raises(Exception):
        _oauth_redirect_uri(req, public_origin="http://insecure.example.com")

    # Google Drive catalog entry works with fixed OAuth endpoints + env client_id
    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("AGENTOS_OAUTH_GOOGLE_CLIENT_ID", "google-cid-99")
    engine, _ = _setup_engine(tmp_path)
    gd = find_catalog_entry("google-drive")
    assert gd is not None and gd.url and gd.oauth is not None
    _seed_oauth_server(engine, server_id="srv-gd", url=gd.url, catalog_id="google-drive")
    oauth = McpOAuth(engine)
    started = oauth.start(
        user_id="user-1",
        server_id="srv-gd",
        redirect_uri="https://orin.example.com/v1/mcp/oauth/callback",
        allowed_public_origin="https://orin.example.com",
    )
    assert "accounts.google.com/o/oauth2/v2/auth" in started.authorization_url
    assert "google-cid-99" in started.authorization_url
