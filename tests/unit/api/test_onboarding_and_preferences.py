"""Onda 3 (WS3.1): Unit & integration tests for GET /v1/onboarding/status and GET/PATCH /v1/auth/preferences."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient
import sqlalchemy as sa

from agentos.accounts.invites import InviteStore
from agentos.accounts.pats import PatManagementService
from agentos.api import (
    ApiServices,
    AuthenticatedPrincipal,
    InMemoryClientEventStream,
    InMemorySecurityService,
    create_app,
)
from agentos.api.onboarding_routes import _reset_cli_cache_for_tests
from agentos.conversations.chat import PostgresChatStore
from agentos.installation import reset_cached_paths
from agentos.persistence.postgres.migrate import upgrade
from agentos.persistence.postgres.schema import instance_shared_providers, provider_configurations
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.persistence.sqlite import create_local_engine
from agentos.pulse.store import PulseStore
from agentos.shared_pool.store import SharedPoolStore
from tests.integration.server_world import ORIGIN, PASSWORD, build_server_world

AUTH_LOCAL = {"Authorization": "Bearer pat-local"}


def _build_local_client(tmp_path: Path, *, with_db: bool = True, cli_probe=None):
    security = InMemorySecurityService()
    security.add_pat("pat-local", AuthenticatedPrincipal("local-user", "cred-local", frozenset({"api"})))
    engine = None
    chat_store = None
    if with_db:
        engine = create_local_engine(f"sqlite:///{(tmp_path / 'local_prefs.db').as_posix()}")
        upgrade(engine, "head")
        chat_store = PostgresChatStore(engine)
    services = ApiServices(
        security=security,
        events=InMemoryClientEventStream(),
        conversation_application=chat_store,
    )
    if cli_probe is not None:
        services.onboarding_cli_probe = cli_probe  # type: ignore[attr-defined]
    return engine, TestClient(create_app(services))


def test_onboarding_status_shared_pool_voice_only_keyless_and_usable(tmp_path: Path) -> None:
    _reset_cli_cache_for_tests()
    engine, client = _build_local_client(tmp_path, with_db=True, cli_probe=lambda: [])
    assert engine is not None
    cipher = ProviderSecretCipher("unit-test-shared-key")
    pool_store = SharedPoolStore(engine, cipher=cipher)

    # 1) Voice-only shared provider -> shared_pool_available MUST be False for chat onboarding.
    pool_store.upsert_provider(
        "elevenlabs",
        updated_by_user_id="admin-1",
        api_key="xi-test-voice-key",
        enabled=True,
    )
    res_voice = client.get("/v1/onboarding/status", headers=AUTH_LOCAL)
    assert res_voice.status_code == 200
    assert res_voice.json() == {
        "has_configured_provider": False,
        "configured_providers": [],
        "available_clis": [],
        "shared_pool_available": False,
    }

    # 2) Chat provider enabled WITHOUT an API key -> is_usable() is False -> shared_pool_available False.
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            sa.insert(instance_shared_providers).values(
                provider="openrouter",
                enabled=True,
                api_key_ciphertext=None,
                member_daily_token_limit=500_000,
                member_daily_cost_limit_usd=2.0,
                updated_by_user_id="admin-1",
                updated_at=now,
            )
        )
    res_nokey = client.get("/v1/onboarding/status", headers=AUTH_LOCAL)
    assert res_nokey.status_code == 200
    assert res_nokey.json()["shared_pool_available"] is False
    assert res_nokey.json()["has_configured_provider"] is False

    # 3) Chat provider with valid API key -> shared_pool_available True & has_configured_provider True.
    pool_store.upsert_provider(
        "openrouter",
        updated_by_user_id="admin-1",
        api_key="sk-or-usable-shared-key",
        enabled=True,
    )
    res_usable = client.get("/v1/onboarding/status", headers=AUTH_LOCAL)
    assert res_usable.status_code == 200
    assert res_usable.json() == {
        "has_configured_provider": True,
        "configured_providers": [],
        "available_clis": [],
        "shared_pool_available": True,
    }

    # 4) User also has a personal provider -> early-return path MUST still report shared_pool_available=True.
    with engine.begin() as conn:
        conn.execute(
            sa.insert(provider_configurations).values(
                user_id="local-user",
                provider="openai",
                secret_ref="sec:local-user:openai",
                enabled=True,
                created_at=now,
                updated_at=now,
            )
        )
    res_both = client.get("/v1/onboarding/status", headers=AUTH_LOCAL)
    assert res_both.status_code == 200
    assert res_both.json() == {
        "has_configured_provider": True,
        "configured_providers": ["openai"],
        "available_clis": [],
        "shared_pool_available": True,
    }


def test_onboarding_status_respects_invite_pool_policy_and_admin_override(tmp_path: Path, monkeypatch) -> None:
    _reset_cli_cache_for_tests()
    try:
        world = build_server_world(tmp_path, monkeypatch)
        world.services.onboarding_cli_probe = lambda: []  # type: ignore[attr-defined]
        admin = world.admin("alice")

        # Configure usable shared chat provider.
        cipher = ProviderSecretCipher("server-world-shared-key")
        SharedPoolStore(world.engine, cipher=cipher).upsert_provider(
            "openrouter",
            updated_by_user_id=admin.user_id,
            api_key="sk-or-server-shared-key",
            enabled=True,
        )

        # Admin always gets shared_pool_available=True.
        res_admin = admin.api.get("/v1/onboarding/status", headers=admin.headers())
        assert res_admin.status_code == 200
        assert res_admin.json()["shared_pool_available"] is True
        assert res_admin.json()["has_configured_provider"] is True

        # Member invited with use_shared_ai_pool=False -> shared_pool_available=False.
        invites = InviteStore(world.engine)
        created_invite = invites.create(
            created_by_user_id=admin.user_id,
            suggested_display_name="No Pool Member",
            role="member",
            use_shared_ai_pool=False,
        )
        member_no_pool, _ = invites.accept(
            created_invite.token,
            username="nopool",
            password=PASSWORD,
            users=world.services.accounts.users,
        )
        member_api = world.client()
        login_resp = member_api.post(
            "/v1/auth/login",
            json={"username": "nopool", "password": PASSWORD},
            headers={"Origin": ORIGIN},
        )
        assert login_resp.status_code == 200, login_resp.text
        res_no_pool = member_api.get("/v1/onboarding/status", headers={"Origin": ORIGIN})
        assert res_no_pool.status_code == 200
        assert res_no_pool.json()["shared_pool_available"] is False
        assert res_no_pool.json()["has_configured_provider"] is False
        assert member_no_pool.user_id == login_resp.json()["user"]["user_id"]
    finally:
        reset_cached_paths()


def test_preferences_server_mode_and_pat_scopes(tmp_path: Path, monkeypatch) -> None:
    try:
        world = build_server_world(tmp_path, monkeypatch)
        admin = world.admin("alice")
        anon = world.client()

        # Default GET via browser session returns both preferences and user.
        get_initial = admin.api.get("/v1/auth/preferences", headers=admin.headers())
        assert get_initial.status_code == 200, get_initial.text
        assert get_initial.headers.get("cache-control") == "no-store"
        body_initial = get_initial.json()
        assert body_initial["user"]["user_id"] == admin.user_id
        assert body_initial["preferences"] == {
            "display_name": body_initial["user"]["display_name"],
            "ui_locale": "en",
            "preferred_language": "auto",
            "experience_mode": "auto",
        }

        # PATCH via session returns both user (backward compatible) and preferences.
        patch_resp = admin.api.patch(
            "/v1/auth/preferences",
            json={
                "display_name": "Alice Builder",
                "ui_locale": "pt-BR",
                "preferred_language": "es",
                "experience_mode": "developer",
            },
            headers=admin.headers(),
        )
        assert patch_resp.status_code == 200, patch_resp.text
        patched = patch_resp.json()
        assert patched["user"]["display_name"] == "Alice Builder"
        assert patched["user"]["ui_locale"] == "pt-BR"
        assert patched["user"]["preferred_language"] == "es"
        assert patched["user"]["experience_mode"] == "developer"
        assert patched["preferences"] == {
            "display_name": "Alice Builder",
            "ui_locale": "pt-BR",
            "preferred_language": "es",
            "experience_mode": "developer",
        }

        # Granular PAT scopes:
        # - pulse:read -> GET 200, PATCH 403
        # - pulse:interact -> GET 200, PATCH 200
        # - code:full -> GET 200, PATCH 200
        pats = PatManagementService(world.engine)
        pat_read = pats.create(admin.user_id, name="read-only", scopes=["pulse:read"])
        pat_interact = pats.create(admin.user_id, name="interact-only", scopes=["pulse:interact"])
        pat_code = pats.create(admin.user_id, name="code-full", scopes=["code:full"])

        r_get_read = anon.get("/v1/auth/preferences", headers={"Authorization": f"Bearer {pat_read.token}"})
        assert r_get_read.status_code == 200, r_get_read.text
        assert r_get_read.json()["preferences"]["ui_locale"] == "pt-BR"

        r_patch_read = anon.patch(
            "/v1/auth/preferences",
            json={"ui_locale": "en"},
            headers={"Authorization": f"Bearer {pat_read.token}"},
        )
        assert r_patch_read.status_code == 403

        r_get_interact = anon.get("/v1/auth/preferences", headers={"Authorization": f"Bearer {pat_interact.token}"})
        assert r_get_interact.status_code == 200, r_get_interact.text

        r_patch_interact = anon.patch(
            "/v1/auth/preferences",
            json={"ui_locale": "en", "preferred_language": "ja"},
            headers={"Authorization": f"Bearer {pat_interact.token}"},
        )
        assert r_patch_interact.status_code == 200, r_patch_interact.text
        assert r_patch_interact.json()["preferences"]["ui_locale"] == "en"
        assert r_patch_interact.json()["preferences"]["preferred_language"] == "ja"

        r_get_code = anon.get("/v1/auth/preferences", headers={"Authorization": f"Bearer {pat_code.token}"})
        assert r_get_code.status_code == 200, r_get_code.text
        assert r_get_code.json()["preferences"]["preferred_language"] == "ja"

        r_patch_code = anon.patch(
            "/v1/auth/preferences",
            json={"experience_mode": "standard"},
            headers={"Authorization": f"Bearer {pat_code.token}"},
        )
        assert r_patch_code.status_code == 200, r_patch_code.text
        assert r_patch_code.json()["preferences"]["experience_mode"] == "standard"
    finally:
        reset_cached_paths()


def test_preferences_local_mode_sqlite_and_engine_none(tmp_path: Path) -> None:
    # 1) Local mode backed by SQLite + primary Pulse instance.
    engine, client = _build_local_client(tmp_path, with_db=True)
    assert engine is not None
    PulseStore(engine).ensure_primary("local-user")

    get_before = client.get("/v1/auth/preferences", headers=AUTH_LOCAL)
    assert get_before.status_code == 200
    assert get_before.headers.get("cache-control") == "no-store"
    assert get_before.json() == {
        "preferences": {
            "display_name": None,
            "ui_locale": "en",
            "preferred_language": "auto",
            "experience_mode": None,
        },
        "user": None,
    }

    patch_local = client.patch(
        "/v1/auth/preferences",
        json={
            "display_name": "Carlos",
            "ui_locale": "pt-BR",
            "preferred_language": "pt-BR",
            "experience_mode": "developer",
        },
        headers=AUTH_LOCAL,
    )
    assert patch_local.status_code == 200
    assert patch_local.json() == {
        "preferences": {
            "display_name": "Carlos",
            "ui_locale": "pt-BR",
            "preferred_language": "pt-BR",
            "experience_mode": "developer",
        },
        "user": None,
    }

    # Subsequent GET reflects persisted ui_locale, preferred_language, pulse user_nickname,
    # while keeping experience_mode=None in local mode so localStorage is never clobbered.
    get_after = client.get("/v1/auth/preferences", headers=AUTH_LOCAL)
    assert get_after.status_code == 200
    assert get_after.json() == {
        "preferences": {
            "display_name": "Carlos",
            "ui_locale": "pt-BR",
            "preferred_language": "pt-BR",
            "experience_mode": None,
        },
        "user": None,
    }

    # 2) Local mode with engine=None (minimal fixture without DB) must never raise AttributeError.
    _, client_no_db = _build_local_client(tmp_path, with_db=False)
    res_get_nodb = client_no_db.get("/v1/auth/preferences", headers=AUTH_LOCAL)
    assert res_get_nodb.status_code == 200
    assert res_get_nodb.json() == {
        "preferences": {
            "display_name": None,
            "ui_locale": "en",
            "preferred_language": "auto",
            "experience_mode": None,
        },
        "user": None,
    }

    res_patch_nodb = client_no_db.patch(
        "/v1/auth/preferences",
        json={
            "display_name": "  Maria  ",
            "ui_locale": "pt_br",
            "preferred_language": "  Japanese ",
            "experience_mode": "standard",
        },
        headers=AUTH_LOCAL,
    )
    assert res_patch_nodb.status_code == 200
    assert res_patch_nodb.json() == {
        "preferences": {
            "display_name": "Maria",
            "ui_locale": "pt-BR",
            "preferred_language": "Japanese",
            "experience_mode": "standard",
        },
        "user": None,
    }


def test_preferences_local_mode_persists_display_name_before_pulse_exists(tmp_path: Path) -> None:
    """PATCH /v1/auth/preferences with display_name in local mode bootstraps primary pulse if absent."""
    engine, client = _build_local_client(tmp_path, with_db=True)
    assert engine is not None
    # Confirm no primary pulse row exists yet before PATCH.
    assert PulseStore(engine).get_primary("local-user") is None

    res_patch = client.patch(
        "/v1/auth/preferences",
        json={"display_name": "Ana Clara"},
        headers=AUTH_LOCAL,
    )
    assert res_patch.status_code == 200
    assert res_patch.json()["preferences"]["display_name"] == "Ana Clara"

    res_get = client.get("/v1/auth/preferences", headers=AUTH_LOCAL)
    assert res_get.status_code == 200
    assert res_get.json()["preferences"]["display_name"] == "Ana Clara"

    primary = PulseStore(engine).get_primary("local-user")
    assert primary is not None
    assert primary.user_nickname == "Ana Clara"


def test_onboarding_status_ignores_personal_non_chat_providers(tmp_path: Path) -> None:
    """Personal voice/search providers alone must not mark has_configured_provider=True."""
    _reset_cli_cache_for_tests()
    engine, client = _build_local_client(tmp_path, with_db=True, cli_probe=lambda: [])
    assert engine is not None
    now = datetime.now(UTC)

    with engine.begin() as conn:
        for provider_name in ("elevenlabs", "brave", "brave_search", "cartesia", "groq_stt"):
            conn.execute(
                sa.insert(provider_configurations).values(
                    user_id="local-user",
                    provider=provider_name,
                    secret_ref=f"sec:local-user:{provider_name}",
                    enabled=True,
                    created_at=now,
                    updated_at=now,
                )
            )

    res_non_chat = client.get("/v1/onboarding/status", headers=AUTH_LOCAL)
    assert res_non_chat.status_code == 200
    assert res_non_chat.json() == {
        "has_configured_provider": False,
        "configured_providers": [],
        "available_clis": [],
        "shared_pool_available": False,
    }

    # Adding a real chat provider flips has_configured_provider to True and lists only chat providers.
    with engine.begin() as conn:
        conn.execute(
            sa.insert(provider_configurations).values(
                user_id="local-user",
                provider="anthropic",
                secret_ref="sec:local-user:anthropic",
                enabled=True,
                created_at=now,
                updated_at=now,
            )
        )

    res_with_chat = client.get("/v1/onboarding/status", headers=AUTH_LOCAL)
    assert res_with_chat.status_code == 200
    assert res_with_chat.json() == {
        "has_configured_provider": True,
        "configured_providers": ["anthropic"],
        "available_clis": [],
        "shared_pool_available": False,
    }
