"""Unit tests for Orin Auto proactive Pulse tiers, QuotaSnapshotStore awareness, and voice tiers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import insert

from agentos.persistence.postgres.migrate import upgrade
from agentos.persistence.postgres.provider_api_keys import PostgresProviderApiKeyAdapter
from agentos.persistence.postgres.quota import QuotaSnapshotStore
from agentos.persistence.postgres.schema import (
    provider_configurations,
    provider_model_catalog,
    provider_model_favorites,
    users,
)
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.persistence.sqlite import create_local_engine
from agentos.quota.models import QuotaSnapshot
from agentos.shared_pool import (
    SHARED_VOICE_PROVIDERS,
    SUPPORTED_SHARED_POOL_PROVIDERS,
    VALID_TASK_TIERS,
    SharedPoolBudgetService,
    SharedPoolDailyLimitReached,
    SharedPoolStore,
    resolve_orin_auto,
)

TEST_MASTER_KEY = "wYIYy1yzr2r_LRw2P0FE8zpO6zRQmYtP6cn0FdOtBOA="


def _make_engine(tmp_path):
    engine = create_local_engine(f"sqlite:///{tmp_path / 'orin_auto_proactive.db'}")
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
            conn.execute(
                insert(provider_model_catalog).values(
                    user_id=user_id,
                    provider=provider,
                    model_id=model_id,
                    display_name=model_id,
                    capabilities=caps,
                    input_modalities=["text"],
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


def test_supported_tiers_and_voice_providers_constants() -> None:
    assert {"fast", "smart", "vision", "pulse_reflect", "pulse_deep", "voice_stt", "voice_tts"} <= VALID_TASK_TIERS
    assert {"elevenlabs", "cartesia"} <= SUPPORTED_SHARED_POOL_PROVIDERS
    assert {"openai", "openrouter", "groq", "elevenlabs", "cartesia"} == SHARED_VOICE_PROVIDERS


def test_pulse_reflect_prioritizes_local_ollama_over_cloud_and_falls_back_to_shared_pool(tmp_path) -> None:
    engine = _make_engine(tmp_path)
    cipher = ProviderSecretCipher(TEST_MASTER_KEY, allow_ephemeral=False)
    _seed_user(engine, "admin-1", "admin", role="admin")
    _seed_user(engine, "user-1", "alice")
    _seed_user(engine, "user-2", "bob")

    # user-1 has both anthropic and local ollama -> pulse_reflect must prefer ollama
    _seed_user_provider(engine, cipher, user_id="user-1", provider="anthropic", api_key="sk-ant-1")
    _seed_user_provider(
        engine,
        cipher,
        user_id="user-1",
        provider="ollama",
        base_url="http://127.0.0.1:11434",
        models=[("llama3.2-fast", ["text"], True)],
    )
    res = resolve_orin_auto(engine, user_id="user-1", task_tier="pulse_reflect", cipher=cipher)
    assert res.source == "user"
    assert res.provider == "ollama"
    assert res.model_id == "llama3.2-fast"
    assert res.task_tier == "pulse_reflect"

    # user-2 has no own providers -> falls back to Shared Pool default_fast_model
    store = SharedPoolStore(engine, cipher=cipher)
    store.upsert_provider(
        "openrouter",
        updated_by_user_id="admin-1",
        enabled=True,
        api_key="sk-or-shared",
        default_fast_model="openai/gpt-4o-mini",
        default_smart_model="anthropic/claude-sonnet-4",
    )
    res_shared = resolve_orin_auto(engine, user_id="user-2", task_tier="pulse_reflect", cipher=cipher)
    assert res_shared.source == "shared_pool"
    assert res_shared.provider == "openrouter"
    assert res_shared.model_id == "openai/gpt-4o-mini"
    assert res_shared.task_tier == "pulse_reflect"


def test_pulse_quota_awareness_skips_constrained_provider_and_raises_when_none_left(tmp_path) -> None:
    engine = _make_engine(tmp_path)
    cipher = ProviderSecretCipher(TEST_MASTER_KEY, allow_ephemeral=False)
    _seed_user(engine, "user-1", "alice")

    _seed_user_provider(
        engine,
        cipher,
        user_id="user-1",
        provider="anthropic",
        api_key="sk-ant-1",
        models=[("claude-sonnet-4-5", ["text"], True)],
    )
    now = datetime.now(UTC)
    quota_store = QuotaSnapshotStore(engine)
    quota_store.add(
        "user-1",
        QuotaSnapshot(
            provider="anthropic",
            window_kind="five_hour",
            used_percent=91.0,
            status="near_limit",
            resets_at=now + timedelta(hours=2),
            source="test",
            observed_at=now,
        ),
    )

    # No alternative user provider and no Shared Pool -> raises pulse_quota_constrained
    with pytest.raises(ValueError, match="pulse_quota_constrained"):
        resolve_orin_auto(engine, user_id="user-1", task_tier="pulse_deep", cipher=cipher, now=now)

    # Interactive "smart" tier is NOT blocked by Pulse quota guard
    interactive = resolve_orin_auto(engine, user_id="user-1", task_tier="smart", cipher=cipher, now=now)
    assert interactive.provider == "anthropic"

    # Once resets_at is in the past, the provider becomes eligible again for pulse_deep
    past_reset_now = now + timedelta(hours=3)
    recovered = resolve_orin_auto(
        engine,
        user_id="user-1",
        task_tier="pulse_deep",
        preferred_provider="anthropic",
        preferred_model_id="claude-opus-4",
        cipher=cipher,
        now=past_reset_now,
    )
    assert recovered.provider == "anthropic"
    assert recovered.model_id == "claude-opus-4"

    # Adding a second non-constrained provider lets pulse_deep fail over cleanly while anthropic is >= 85%
    _seed_user_provider(
        engine,
        cipher,
        user_id="user-1",
        provider="openai",
        api_key="sk-openai-1",
        models=[("gpt-4o", ["text"], True)],
    )
    failover = resolve_orin_auto(
        engine,
        user_id="user-1",
        task_tier="pulse_deep",
        preferred_provider="anthropic",
        preferred_model_id="claude-opus-4",
        cipher=cipher,
        now=now,
    )
    assert failover.source == "user"
    assert failover.provider == "openai"
    assert failover.model_id == "gpt-4o"


def test_voice_stt_and_tts_tiers_user_and_shared_pool_with_budget_guard(tmp_path) -> None:
    engine = _make_engine(tmp_path)
    cipher = ProviderSecretCipher(TEST_MASTER_KEY, allow_ephemeral=False)
    _seed_user(engine, "admin-1", "admin", role="admin")
    _seed_user(engine, "user-1", "alice")
    _seed_user(engine, "user-2", "bob")

    store = SharedPoolStore(engine, cipher=cipher)
    store.upsert_provider(
        "groq",
        updated_by_user_id="admin-1",
        enabled=True,
        api_key="gsk-shared",
        default_stt_model="whisper-large-v3-turbo",
        member_daily_token_limit=100,
    )
    store.upsert_provider(
        "elevenlabs",
        updated_by_user_id="admin-1",
        enabled=True,
        api_key="el-shared",
        default_tts_model="eleven_multilingual_v2",
        member_daily_token_limit=100,
    )
    store.upsert_provider(
        "cartesia",
        updated_by_user_id="admin-1",
        enabled=True,
        api_key="cart-shared",
        default_tts_model="sonic-2",
        member_daily_token_limit=100,
    )

    # user-1 has no own voice keys -> resolves from Shared Pool
    stt_shared = resolve_orin_auto(engine, user_id="user-1", task_tier="voice_stt", cipher=cipher)
    assert stt_shared.source == "shared_pool"
    assert stt_shared.provider == "groq"
    assert stt_shared.model_id == "whisper-large-v3-turbo"

    tts_shared = resolve_orin_auto(engine, user_id="user-1", task_tier="voice_tts", cipher=cipher)
    assert tts_shared.source == "shared_pool"
    assert tts_shared.provider == "elevenlabs"
    assert tts_shared.model_id == "eleven_multilingual_v2"

    tts_cartesia = resolve_orin_auto(
        engine, user_id="user-1", task_tier="voice_tts", preferred_provider="cartesia", cipher=cipher
    )
    assert tts_cartesia.source == "shared_pool"
    assert tts_cartesia.provider == "cartesia"
    assert tts_cartesia.model_id == "sonic-2"

    # Exhausting fair-use budget blocks shared voice access
    budget = SharedPoolBudgetService(engine, store=store)
    budget.record_usage("user-1", input_tokens=150, output_tokens=0, cost_usd=0.0)
    with pytest.raises(SharedPoolDailyLimitReached):
        resolve_orin_auto(engine, user_id="user-1", task_tier="voice_tts", cipher=cipher)

    # user-2 with own OpenAI key resolves from user source directly
    _seed_user_provider(engine, cipher, user_id="user-2", provider="openai", api_key="sk-openai-user")
    user_stt = resolve_orin_auto(engine, user_id="user-2", task_tier="voice_stt", cipher=cipher)
    assert user_stt.source == "user"
    assert user_stt.provider == "openai"
    assert user_stt.model_id == "gpt-4o-mini-transcribe"

    user_tts = resolve_orin_auto(engine, user_id="user-2", task_tier="voice_tts", cipher=cipher)
    assert user_tts.source == "user"
    assert user_tts.provider == "openai"
    assert user_tts.model_id == "gpt-4o-mini-tts"
