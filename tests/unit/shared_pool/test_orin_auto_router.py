"""Unit tests for Orin Auto router (`resolve_orin_auto`)."""
from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import insert

from agentos.persistence.postgres.migrate import upgrade
from agentos.persistence.postgres.provider_api_keys import PostgresProviderApiKeyAdapter
from agentos.persistence.postgres.schema import (
    provider_configurations,
    provider_model_catalog,
    provider_model_favorites,
    users,
)
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.persistence.sqlite import create_local_engine
from agentos.shared_pool import (
    AutoRouteResolution,
    SharedPoolBudgetService,
    SharedPoolDailyLimitReached,
    SharedPoolStore,
    resolve_orin_auto,
)

TEST_MASTER_KEY = "wYIYy1yzr2r_LRw2P0FE8zpO6zRQmYtP6cn0FdOtBOA="


def _make_engine(tmp_path):
    engine = create_local_engine(f"sqlite:///{tmp_path / 'orin_auto.db'}")
    upgrade(engine)
    return engine


def _seed_user(engine, user_id: str, username: str, *, role: str = "member") -> None:
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(users).values(
                user_id=user_id,
                username=username,
                display_name=username.title(),
                password_hash="not-used",
                role=role,
                active=True,
                must_change_password=False,
                password_changed_at=now,
                created_at=now,
                updated_at=now,
            )
        )


def _seed_user_provider(
    engine,
    cipher: ProviderSecretCipher,
    *,
    user_id: str,
    provider: str,
    api_key: str | None = None,
    base_url: str | None = None,
    enabled: bool = True,
    models: list[tuple[str, list[str], bool]] = (),
) -> None:
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(provider_configurations).values(
                user_id=user_id,
                provider=provider,
                enabled=enabled,
                base_url=base_url,
                secret_ref=f"secret:{user_id}:{provider}",
                created_at=now,
                updated_at=now,
            )
        )
        for model_id, caps, is_favorite in models:
            input_mods = ["text", "image"] if "vision" in caps else ["text"]
            conn.execute(
                insert(provider_model_catalog).values(
                    user_id=user_id,
                    provider=provider,
                    model_id=model_id,
                    display_name=model_id,
                    capabilities=caps,
                    input_modalities=input_mods,
                    output_modalities=["text"],
                    is_custom=False,
                    refreshed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            if is_favorite:
                conn.execute(
                    insert(provider_model_favorites).values(
                        user_id=user_id,
                        provider=provider,
                        model_id=model_id,
                        created_at=now,
                    )
                )
    if api_key:
        keys = PostgresProviderApiKeyAdapter(engine, cipher=cipher)
        keys.add_key({"user_id": user_id, "provider": provider, "api_key": api_key, "label": "personal"})


def test_user_own_provider_has_strict_priority_over_shared_pool(tmp_path) -> None:
    engine = _make_engine(tmp_path)
    cipher = ProviderSecretCipher(TEST_MASTER_KEY, allow_ephemeral=False)
    _seed_user(engine, "admin-1", "admin", role="admin")
    _seed_user(engine, "user-1", "alice", role="member")

    # Configure both shared pool (openai) AND user's own anthropic provider.
    store = SharedPoolStore(engine, cipher=cipher)
    store.upsert_provider(
        "openai",
        updated_by_user_id="admin-1",
        enabled=True,
        api_key="sk-shared-openai",
        default_fast_model="gpt-4o-mini",
        default_smart_model="gpt-4o",
        default_vision_model="gpt-4o",
    )
    _seed_user_provider(
        engine,
        cipher,
        user_id="user-1",
        provider="anthropic",
        api_key="sk-ant-personal",
        models=[
            ("claude-3-5-haiku-latest", ["text", "tools"], True),
            ("claude-sonnet-4-5", ["text", "tools", "vision"], True),
        ],
    )

    smart = resolve_orin_auto(engine, user_id="user-1", task_tier="smart", cipher=cipher)
    assert isinstance(smart, AutoRouteResolution)
    assert smart.source == "user"
    assert smart.provider == "anthropic"
    assert smart.model_id == "claude-sonnet-4-5"

    fast = resolve_orin_auto(engine, user_id="user-1", task_tier="fast", cipher=cipher)
    assert fast.source == "user"
    assert fast.provider == "anthropic"
    assert fast.model_id == "claude-3-5-haiku-latest"

    vision = resolve_orin_auto(engine, user_id="user-1", task_tier="vision", cipher=cipher)
    assert vision.source == "user"
    assert vision.provider == "anthropic"
    assert vision.model_id == "claude-sonnet-4-5"


def test_shared_pool_fallback_selects_tier_models_with_smart_fallback(tmp_path) -> None:
    engine = _make_engine(tmp_path)
    cipher = ProviderSecretCipher(TEST_MASTER_KEY, allow_ephemeral=False)
    _seed_user(engine, "admin-1", "admin", role="admin")
    _seed_user(engine, "guest-1", "bob", role="member")

    store = SharedPoolStore(engine, cipher=cipher)
    store.upsert_provider(
        "openrouter",
        updated_by_user_id="admin-1",
        enabled=True,
        api_key="sk-or-shared-pool",
        default_fast_model="openai/gpt-4o-mini",
        default_smart_model="anthropic/claude-sonnet-4",
        default_vision_model=None,  # Should intelligently fall back to default_smart_model
    )

    fast = resolve_orin_auto(engine, user_id="guest-1", task_tier="fast", cipher=cipher)
    assert fast.source == "shared_pool"
    assert fast.provider == "openrouter"
    assert fast.model_id == "openai/gpt-4o-mini"

    smart = resolve_orin_auto(engine, user_id="guest-1", task_tier="smart", cipher=cipher)
    assert smart.source == "shared_pool"
    assert smart.provider == "openrouter"
    assert smart.model_id == "anthropic/claude-sonnet-4"

    vision = resolve_orin_auto(engine, user_id="guest-1", task_tier="vision", cipher=cipher)
    assert vision.source == "shared_pool"
    assert vision.provider == "openrouter"
    assert vision.model_id == "anthropic/claude-sonnet-4"


def test_auto_router_raises_no_provider_available_when_empty(tmp_path) -> None:
    engine = _make_engine(tmp_path)
    cipher = ProviderSecretCipher(TEST_MASTER_KEY, allow_ephemeral=False)
    _seed_user(engine, "lonely-1", "lonely", role="member")

    with pytest.raises(ValueError, match="no_provider_available"):
        resolve_orin_auto(engine, user_id="lonely-1", task_tier="smart", cipher=cipher)


def test_auto_router_raises_daily_limit_when_shared_pool_budget_exhausted(tmp_path) -> None:
    engine = _make_engine(tmp_path)
    cipher = ProviderSecretCipher(TEST_MASTER_KEY, allow_ephemeral=False)
    _seed_user(engine, "admin-1", "admin", role="admin")
    _seed_user(engine, "guest-2", "charlie", role="member")

    store = SharedPoolStore(engine, cipher=cipher)
    store.upsert_provider(
        "openai",
        updated_by_user_id="admin-1",
        enabled=True,
        api_key="sk-shared-openai",
        default_smart_model="gpt-4o",
        member_daily_token_limit=1_000,
        member_daily_cost_limit_usd=1.0,
    )
    budget = SharedPoolBudgetService(engine, store=store)
    budget.record_usage("guest-2", input_tokens=700, output_tokens=300, cost_usd=0.05)

    with pytest.raises(SharedPoolDailyLimitReached) as exc_info:
        resolve_orin_auto(engine, user_id="guest-2", task_tier="smart", cipher=cipher)
    assert exc_info.value.code == "shared_pool_daily_limit_reached"
