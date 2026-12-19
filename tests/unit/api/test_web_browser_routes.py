"""API tests for /v1/settings/web-search* and /v1/settings/browser/profiles* (Onda 2 / R-38, R-39)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
import sqlalchemy as sa

from agentos.api.security import AuthenticatedPrincipal
from agentos.api.web_browser_routes import register_web_browser_routes
from agentos.configuration.capabilities import CapabilityUnavailable, InstanceCapabilities
from agentos.configuration.mode import RuntimeMode
from agentos.installation import reset_cached_paths
from agentos.mcp.toolset import PLAYWRIGHT_MCP_PACKAGE, _acquire_profile_lock, _release_profile_lock, browser_profiles_dir
from agentos.persistence.postgres.schema import metadata
from fastapi.responses import JSONResponse


def _build_app(tmp_path: Path, *, host_folders: bool, user_id: str = "user-a") -> tuple[TestClient, sa.Engine]:
    engine = sa.create_engine(f"sqlite:///{(tmp_path / 'api.db').as_posix()}", future=True)
    metadata.create_all(engine)

    class _Sec:
        def authorize(self, *args, **kwargs) -> None:
            return None

    services = SimpleNamespace(
        engine=engine,
        capabilities=InstanceCapabilities.for_mode(RuntimeMode.LOCAL if host_folders else RuntimeMode.SERVER),
        security=_Sec(),
    )
    app = FastAPI()

    @app.exception_handler(CapabilityUnavailable)
    async def _cap_handler(_req, exc: CapabilityUnavailable):
        return JSONResponse({"error": {"code": "capability_unavailable", "message": str(exc)}}, status_code=404)

    def principal_for(request, *, mutable: bool = False) -> AuthenticatedPrincipal:
        uid = request.headers.get("x-test-user", user_id)
        return AuthenticatedPrincipal(
            user_id=uid,
            credential_kind="session",
            credential_ref=f"sess:{uid}",
            scopes=frozenset({"*"}),
        )

    def error_response(status: int, category: str, code: str, *, retryable: bool = False, details=None):
        return JSONResponse(
            {"error": {"category": category, "code": code, "retryable": retryable, "details": details or {}}},
            status_code=status,
        )

    register_web_browser_routes(app, services, principal_for, error_response)
    return TestClient(app), engine


def test_web_search_settings_routes_encrypt_key_and_isolate_users(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("AGENTOS_SEARCH_API_KEY", raising=False)
    monkeypatch.delenv("AGENTOS_SEARXNG_URL", raising=False)
    client, engine = _build_app(tmp_path, host_folders=True)
    try:
        r0 = client.get("/v1/settings/web-search", headers={"x-test-user": "alice"})
        assert r0.status_code == 200
        body0 = r0.json()
        assert body0["provider"] == "native"
        assert body0["enabled"] is True
        assert body0["has_stored_key"] is False
        assert body0["effective_active"] is True
        assert body0["available_providers"] == ["brave", "native", "searxng"]

        r1 = client.put(
            "/v1/settings/web-search",
            json={"provider": "brave", "enabled": True, "api_key": "bsa-alice-secret"},
            headers={"x-test-user": "alice"},
        )
        assert r1.status_code == 200
        body1 = r1.json()
        assert body1["enabled"] is True
        assert body1["has_stored_key"] is True
        assert body1["effective_active"] is True
        assert "bsa-alice-secret" not in r1.text

        # Bob does not see Alice's key
        r_bob = client.get("/v1/settings/web-search", headers={"x-test-user": "bob"})
        assert r_bob.status_code == 200
        assert r_bob.json()["has_stored_key"] is False

        # Delete key keeps env fallback if set
        monkeypatch.setenv("AGENTOS_SEARCH_API_KEY", "env-fallback")
        r_del = client.delete("/v1/settings/web-search/key", headers={"x-test-user": "alice"})
        assert r_del.status_code == 200
        assert r_del.json()["has_stored_key"] is False
        assert r_del.json()["has_env_fallback"] is True
        assert r_del.json()["effective_active"] is True
    finally:
        engine.dispose()


def test_browser_profile_routes_404_in_server_mode_and_enforce_locks_and_isolation_locally(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("ORIN_DATA_DIR", str(tmp_path / "orin-data"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    reset_cached_paths()
    try:
        server_dir = tmp_path / "srv"
        server_dir.mkdir(exist_ok=True)
        server_client, server_engine = _build_app(server_dir, host_folders=False)
        try:
            assert server_client.get("/v1/settings/browser/profiles").status_code == 404
            assert server_client.put("/v1/settings/browser/profiles/mode", json={"mode": "persistent"}).status_code == 404
            assert server_client.delete("/v1/settings/browser/profiles/proj_alpha").status_code == 404
        finally:
            server_engine.dispose()

        local_dir = tmp_path / "local"
        local_dir.mkdir()
        local_client, local_engine = _build_app(local_dir, host_folders=True)
        try:
            p_alice = browser_profiles_dir("alice") / "proj_alpha"
            p_alice.mkdir(parents=True)
            (p_alice / "cookies.bin").write_bytes(b"12345678")

            p_bob = browser_profiles_dir("bob") / "proj_bob"
            p_bob.mkdir(parents=True)

            res_a = local_client.get("/v1/settings/browser/profiles", headers={"x-test-user": "alice"})
            assert res_a.status_code == 200
            data_a = res_a.json()
            assert data_a["playwright_package"] == PLAYWRIGHT_MCP_PACKAGE
            assert data_a["default_mode"] == "isolated"
            assert [p["profile_id"] for p in data_a["profiles"]] == ["proj_alpha"]
            assert data_a["profiles"][0]["size_bytes"] == 8

            # Switch default mode to persistent
            res_mode = local_client.put(
                "/v1/settings/browser/profiles/mode",
                json={"mode": "persistent"},
                headers={"x-test-user": "alice"},
            )
            assert res_mode.status_code == 200
            assert res_mode.json()["default_mode"] == "persistent"

            # Locked profile cannot be deleted (409)
            lock_key = _acquire_profile_lock("alice", "proj_alpha")
            try:
                res_locked = local_client.delete(
                    "/v1/settings/browser/profiles/proj_alpha",
                    headers={"x-test-user": "alice"},
                )
                assert res_locked.status_code == 409
            finally:
                _release_profile_lock(lock_key)

            # Invalid profile_id rejected (422)
            assert local_client.delete("/v1/settings/browser/profiles/bad!id", headers={"x-test-user": "alice"}).status_code == 422

            # Alice cannot delete Bob's profile (404)
            assert local_client.delete("/v1/settings/browser/profiles/proj_bob", headers={"x-test-user": "alice"}).status_code == 404
            assert p_bob.exists()

            # Once unlocked, Alice can delete her own profile
            res_del = local_client.delete("/v1/settings/browser/profiles/proj_alpha", headers={"x-test-user": "alice"})
            assert res_del.status_code == 200
            assert not p_alice.exists()
        finally:
            local_engine.dispose()
    finally:
        reset_cached_paths()


def test_migration_0074_upgrade_and_downgrade(tmp_path: Path) -> None:
    db_path = tmp_path / "mig_0074.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    command.upgrade(cfg, "0073_schedule_fatigue_and_runs")
    command.upgrade(cfg, "0074_web_search_settings")

    engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    try:
        assert sa.inspect(engine).has_table("web_search_settings")
        cols = {c["name"] for c in sa.inspect(engine).get_columns("web_search_settings")}
        assert {"user_id", "provider", "enabled", "api_key_ciphertext", "updated_at"} <= cols
    finally:
        engine.dispose()

    command.downgrade(cfg, "0073_schedule_fatigue_and_runs")
    engine2 = sa.create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    try:
        assert not sa.inspect(engine2).has_table("web_search_settings")
    finally:
        engine2.dispose()


def test_web_search_routes_enforce_authorize_and_reject_cli_token(tmp_path: Path) -> None:
    """B-04: /v1/settings/web-search* must enforce authorize() and reject cli_token mutations like neighbor routes."""
    from agentos.api.gateway import create_app
    from agentos.api.security import InMemorySecurityService
    from agentos.bootstrap.production import compose_production_services
    from agentos.persistence.sqlite import create_local_engine

    db_url = f"sqlite+pysqlite:///{(tmp_path / 'auth_ws.db').as_posix()}"
    engine = create_local_engine(db_url)
    try:
        metadata.create_all(engine)
        services = compose_production_services(engine, localhost_trust_enabled=False)
        sec = InMemorySecurityService()
        sec.add_pat(
            "pat-conv-readonly",
            AuthenticatedPrincipal(
                user_id="local-user",
                credential_kind="pat",
                credential_ref="pat:ro",
                scopes=frozenset({"conversation.read"}),
            ),
        )
        sec.add_pat(
            "pat-cli-token",
            AuthenticatedPrincipal(
                user_id="local-user",
                credential_kind="cli_token",
                credential_ref="cli:1",
                scopes=frozenset({"*"}),
            ),
        )
        sec.add_pat(
            "pat-full-api",
            AuthenticatedPrincipal(
                user_id="local-user",
                credential_kind="pat",
                credential_ref="pat:full",
                scopes=frozenset({"api"}),
            ),
        )
        services.security = sec
        app = create_app(services)
        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            ro_headers = {"Authorization": "Bearer pat-conv-readonly"}
            assert client.get("/v1/settings/web-search", headers=ro_headers).status_code == 403
            assert (
                client.put(
                    "/v1/settings/web-search",
                    headers=ro_headers,
                    json={"provider": "brave", "enabled": True, "api_key": "BSA_123456"},
                ).status_code
                == 403
            )
            assert client.delete("/v1/settings/web-search/key", headers=ro_headers).status_code == 403

            cli_headers = {"Authorization": "Bearer pat-cli-token"}
            assert client.get("/v1/settings/web-search", headers=cli_headers).status_code == 403
            assert (
                client.put(
                    "/v1/settings/web-search",
                    headers=cli_headers,
                    json={"provider": "brave", "enabled": True, "api_key": "BSA_123456"},
                ).status_code
                == 403
            )
            assert client.delete("/v1/settings/web-search/key", headers=cli_headers).status_code == 403

            ok_headers = {"Authorization": "Bearer pat-full-api"}
            assert client.get("/v1/settings/web-search", headers=ok_headers).status_code == 200
    finally:
        engine.dispose()
