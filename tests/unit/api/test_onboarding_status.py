"""Onda 2 (R-37): GET /v1/onboarding/status endpoint tests."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient
import sqlalchemy as sa

from agentos.api import (
    ApiServices,
    AuthenticatedPrincipal,
    InMemoryClientEventStream,
    InMemorySecurityService,
    create_app,
)
from agentos.api.onboarding_routes import _reset_cli_cache_for_tests
from agentos.conversations.chat import PostgresChatStore
from agentos.persistence.postgres.migrate import upgrade
from agentos.persistence.postgres.schema import provider_configurations
from agentos.persistence.sqlite import create_local_engine

AUTH_U1 = {"Authorization": "Bearer pat-u1"}


def _build_client(tmp_path: Path, *, cli_probe=None):
    engine = create_local_engine(f"sqlite:///{(tmp_path / 'onb.db').as_posix()}")
    upgrade(engine, "head")
    security = InMemorySecurityService()
    security.add_pat("pat-u1", AuthenticatedPrincipal("user-1", "cred-1", frozenset({"api"})))
    chat_store = PostgresChatStore(engine)
    services = ApiServices(
        security=security,
        events=InMemoryClientEventStream(),
        conversation_application=chat_store,
    )
    if cli_probe is not None:
        services.onboarding_cli_probe = cli_probe  # type: ignore[attr-defined]
    return engine, TestClient(create_app(services))


def test_onboarding_status_without_provider_with_cli_and_with_api_provider(tmp_path: Path) -> None:
    _reset_cli_cache_for_tests()
    # 1) Neither API provider nor CLI -> has_configured_provider = False
    engine, client = _build_client(tmp_path, cli_probe=lambda: [])
    res = client.get("/v1/onboarding/status", headers=AUTH_U1)
    assert res.status_code == 200
    assert res.json() == {
        "has_configured_provider": False,
        "configured_providers": [],
        "available_clis": [],
        "shared_pool_available": False,
    }

    # 2) Authenticated native CLI present -> has_configured_provider = True
    _, client_cli = _build_client(tmp_path / "c2" if False else tmp_path, cli_probe=lambda: ["claude-cli"])
    res_cli = client_cli.get("/v1/onboarding/status", headers=AUTH_U1)
    assert res_cli.status_code == 200
    assert res_cli.json() == {
        "has_configured_provider": True,
        "configured_providers": [],
        "available_clis": ["claude-cli"],
        "shared_pool_available": False,
    }

    # 3) Enabled API provider in DB -> has_configured_provider = True without invoking CLI probe
    probe_called = False

    def _never_probe():
        nonlocal probe_called
        probe_called = True
        return []

    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            sa.insert(provider_configurations).values(
                user_id="user-1",
                provider="openrouter",
                secret_ref="sec:u1:openrouter",
                enabled=True,
                created_at=now,
                updated_at=now,
            )
        )
    security = InMemorySecurityService()
    security.add_pat("pat-u1", AuthenticatedPrincipal("user-1", "cred-1", frozenset({"api"})))
    services = ApiServices(
        security=security,
        events=InMemoryClientEventStream(),
        conversation_application=PostgresChatStore(engine),
    )
    services.onboarding_cli_probe = _never_probe  # type: ignore[attr-defined]
    client_api = TestClient(create_app(services))
    res_api = client_api.get("/v1/onboarding/status", headers=AUTH_U1)
    assert res_api.status_code == 200
    assert res_api.json() == {
        "has_configured_provider": True,
        "configured_providers": ["openrouter"],
        "available_clis": [],
        "shared_pool_available": False,
    }
    assert probe_called is False


def test_onboarding_status_with_usable_shared_pool(tmp_path: Path) -> None:
    _reset_cli_cache_for_tests()
    from agentos.persistence.provider_secrets import ProviderSecretCipher
    from agentos.shared_pool.store import SharedPoolStore

    engine, client = _build_client(tmp_path, cli_probe=lambda: [])
    cipher = ProviderSecretCipher("test-shared-pool-key")
    SharedPoolStore(engine, cipher=cipher).upsert_provider(
        "openrouter",
        updated_by_user_id="admin-1",
        api_key="sk-or-test-key-123456",
        enabled=True,
        default_smart_model="anthropic/claude-sonnet-4",
    )

    res = client.get("/v1/onboarding/status", headers=AUTH_U1)
    assert res.status_code == 200
    assert res.json() == {
        "has_configured_provider": True,
        "configured_providers": [],
        "available_clis": [],
        "shared_pool_available": True,
    }
