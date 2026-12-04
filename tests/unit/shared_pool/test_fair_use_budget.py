"""Unit tests for Instance Shared AI Pool store and fair_use_budget enforcement."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import insert, select

from agentos.persistence.postgres.migrate import upgrade
from agentos.persistence.postgres.schema import instance_shared_providers, security_invites, users
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.persistence.sqlite import create_local_engine
from agentos.shared_pool import (
    BudgetAllowance,
    SharedPoolBudgetService,
    SharedPoolDailyLimitReached,
    SharedPoolStore,
)

TEST_MASTER_KEY = "wYIYy1yzr2r_LRw2P0FE8zpO6zRQmYtP6cn0FdOtBOA="


def _make_engine(tmp_path):
    engine = create_local_engine(f"sqlite:///{tmp_path / 'shared_pool_budget.db'}")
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
                password_hash="not-used-in-unit-test",
                role=role,
                active=True,
                must_change_password=False,
                password_changed_at=now,
                created_at=now,
                updated_at=now,
            )
        )


def _seed_invite(
    engine,
    *,
    invite_id: str,
    accepted_user_id: str,
    use_shared_ai_pool: bool = True,
    daily_budget_usd: float | None = None,
) -> None:
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(security_invites).values(
                invite_id=invite_id,
                created_by_user_id="admin-1",
                token_digest=f"digest-{invite_id}",
                suggested_display_name="Guest",
                role="member",
                default_ui_locale="en",
                default_preferred_language="auto",
                use_shared_ai_pool=use_shared_ai_pool,
                daily_budget_usd=Decimal(str(daily_budget_usd)) if daily_budget_usd is not None else None,
                max_uses=1,
                uses_count=1,
                expires_at=now + timedelta(days=7),
                revoked=False,
                accepted_user_id=accepted_user_id,
                created_at=now,
            )
        )


def test_store_encrypts_under_instance_shared_scope_and_never_leaks_plaintext(tmp_path) -> None:
    engine = _make_engine(tmp_path)
    cipher = ProviderSecretCipher(TEST_MASTER_KEY, allow_ephemeral=False)
    store = SharedPoolStore(engine, cipher=cipher)
    secret_key = "sk-shared-super-secret-value-999"

    saved = store.upsert_provider(
        "openai",
        updated_by_user_id="admin-1",
        enabled=True,
        api_key=secret_key,
        default_fast_model="gpt-4o-mini",
        default_smart_model="gpt-4o",
        default_vision_model="gpt-4o",
        member_daily_token_limit=200_000,
        member_daily_cost_limit_usd=1.5,
    )
    assert saved.provider == "openai"
    assert saved.enabled is True
    assert saved.has_key is True
    assert saved.default_smart_model == "gpt-4o"

    # Public serialization and get/list never contain secret or ciphertext.
    public_payload = saved.public()
    assert secret_key not in str(public_payload)
    assert "api_key_ciphertext" not in public_payload
    assert "api_key" not in public_payload
    assert public_payload["has_key"] is True

    fetched = store.get_provider("openai")
    assert fetched is not None
    assert secret_key not in str(fetched.public())

    listed = store.list_providers()
    assert len(listed) == 1
    assert secret_key not in str(listed[0].public())

    # Stored ciphertext uses HKDF enc:v2: under scope "instance:shared".
    with engine.connect() as conn:
        raw_ct = conn.execute(
            select(instance_shared_providers.c.api_key_ciphertext).where(
                instance_shared_providers.c.provider == "openai"
            )
        ).scalar_one()
    assert isinstance(raw_ct, str)
    assert raw_ct.startswith("enc:v2:")
    assert secret_key not in raw_ct
    assert cipher.for_instance().decrypt(raw_ct) == secret_key
    with pytest.raises(ValueError):
        cipher.for_user("member-1").decrypt(raw_ct)

    # Updating models/limits without sending api_key preserves the existing key.
    updated = store.upsert_provider(
        "openai",
        updated_by_user_id="admin-1",
        default_fast_model="gpt-4.1-nano",
        member_daily_token_limit=300_000,
    )
    assert updated.has_key is True
    assert updated.default_fast_model == "gpt-4.1-nano"
    assert updated.member_daily_token_limit == 300_000
    resolved = store.resolve_secret("openai")
    assert resolved is not None
    assert resolved[0] == secret_key

    assert store.delete_provider("openai") is True
    assert store.get_provider("openai") is None
    assert store.resolve_secret("openai") is None


def test_fair_use_budget_tracks_daily_usage_and_blocks_at_100_percent(tmp_path) -> None:
    engine = _make_engine(tmp_path)
    _seed_user(engine, "admin-1", "admin", role="admin")
    _seed_user(engine, "member-1", "guest", role="member")

    cipher = ProviderSecretCipher(TEST_MASTER_KEY, allow_ephemeral=False)
    store = SharedPoolStore(engine, cipher=cipher)
    store.upsert_provider(
        "openai",
        updated_by_user_id="admin-1",
        enabled=True,
        api_key="sk-shared-openai",
        default_smart_model="gpt-4o",
        member_daily_token_limit=10_000,
        member_daily_cost_limit_usd=1.0,
    )
    budget = SharedPoolBudgetService(engine, store=store)
    day = "2026-12-03"

    initial = budget.check_allowance("member-1", provider="openai", usage_date=day)
    assert isinstance(initial, BudgetAllowance)
    assert initial.allowed is True
    assert initial.remaining_percent == 100
    assert initial.tokens_used == 0

    budget.record_usage("member-1", input_tokens=3_000, output_tokens=2_000, cost_usd=0.25, usage_date=day)
    mid = budget.check_allowance("member-1", provider="openai", usage_date=day)
    assert mid.allowed is True
    assert mid.tokens_used == 5_000
    assert mid.cost_used_usd == pytest.approx(0.25)
    assert mid.remaining_percent == 50

    status = budget.member_status("member-1", usage_date=day)
    assert status["ready"] is True
    assert status["voice_ready"] is True
    assert status["search_ready"] is False
    assert status["remaining_percent"] == 50
    assert status["providers_count"] == 1
    assert "sk-shared-openai" not in str(status)

    # Hit 100% of daily token limit.
    budget.record_usage("member-1", input_tokens=4_000, output_tokens=1_000, cost_usd=0.10, usage_date=day)
    with pytest.raises(SharedPoolDailyLimitReached) as exc_info:
        budget.check_allowance("member-1", provider="openai", usage_date=day)
    assert exc_info.value.code == "shared_pool_daily_limit_reached"
    assert "sk-shared-openai" not in str(exc_info.value)

    exhausted_status = budget.member_status("member-1", usage_date=day)
    assert exhausted_status["ready"] is False
    assert exhausted_status["remaining_percent"] == 0

    # Usage summary for admin reports aggregated daily counters.
    summary = store.list_usage_summary(usage_date=day)
    assert len(summary) == 1
    assert summary[0].user_id == "member-1"
    assert summary[0].tokens_used == 10_000
    assert summary[0].request_count == 2


def test_invite_daily_budget_override_and_admin_unlimited(tmp_path) -> None:
    engine = _make_engine(tmp_path)
    _seed_user(engine, "admin-1", "admin", role="admin")
    _seed_user(engine, "member-vip", "vip", role="member")
    _seed_user(engine, "member-capped", "capped", role="member")
    _seed_invite(engine, invite_id="inv-vip", accepted_user_id="member-vip", daily_budget_usd=5.0)
    _seed_invite(engine, invite_id="inv-capped", accepted_user_id="member-capped", daily_budget_usd=0.20)

    cipher = ProviderSecretCipher(TEST_MASTER_KEY, allow_ephemeral=False)
    store = SharedPoolStore(engine, cipher=cipher)
    store.upsert_provider(
        "openrouter",
        updated_by_user_id="admin-1",
        enabled=True,
        api_key="sk-shared-or",
        default_smart_model="anthropic/claude-sonnet-4",
        member_daily_token_limit=500_000,
        member_daily_cost_limit_usd=1.0,
    )
    budget = SharedPoolBudgetService(engine, store=store)
    day = "2026-12-03"

    # Capped member hits 0.20 USD override even though provider default is 1.00 USD.
    budget.record_usage("member-capped", input_tokens=1_000, output_tokens=500, cost_usd=0.20, usage_date=day)
    with pytest.raises(SharedPoolDailyLimitReached) as exc_info:
        budget.check_allowance("member-capped", provider="openrouter", usage_date=day)
    assert exc_info.value.code == "shared_pool_daily_limit_reached"

    # VIP member has 5.00 USD override, so 2.50 USD is only 50% used.
    budget.record_usage("member-vip", input_tokens=10_000, output_tokens=5_000, cost_usd=2.50, usage_date=day)
    vip_allowance = budget.check_allowance("member-vip", provider="openrouter", usage_date=day)
    assert vip_allowance.allowed is True
    assert vip_allowance.cost_limit_usd == pytest.approx(5.0)
    assert vip_allowance.remaining_percent == 50

    # Admin is never blocked by fair_use_budget even when consuming above member caps.
    budget.record_usage("admin-1", input_tokens=900_000, output_tokens=200_000, cost_usd=25.0, usage_date=day)
    admin_allowance = budget.check_allowance("admin-1", provider="openrouter", usage_date=day)
    assert admin_allowance.allowed is True
    assert admin_allowance.is_unlimited is True
    assert admin_allowance.remaining_percent == 100


def test_rt1_06_multi_use_invite_preserves_shared_pool_policy_for_all_invitees(tmp_path) -> None:
    from agentos.accounts.invites import InviteStore
    from agentos.accounts.store import UserStore

    engine = _make_engine(tmp_path)
    users = UserStore(engine)
    invites = InviteStore(engine)
    admin = users.create(username="alice", password="a long password", role="admin")

    cipher = ProviderSecretCipher(TEST_MASTER_KEY, allow_ephemeral=False)
    store = SharedPoolStore(engine, cipher=cipher)
    store.upsert_provider(
        "openai",
        updated_by_user_id=admin.user_id,
        enabled=True,
        api_key="sk-shared-multi",
        default_smart_model="gpt-4o",
        member_daily_token_limit=500_000,
        member_daily_cost_limit_usd=2.0,
    )
    budget = SharedPoolBudgetService(engine, store=store)
    day = "2026-12-03"

    # Multi-use invite with use_shared_ai_pool=False: BOTH guests must stay denied.
    no_pool_invite = invites.create(
        created_by_user_id=admin.user_id,
        role="member",
        use_shared_ai_pool=False,
        max_uses=5,
    )
    guest_a, _ = invites.accept(no_pool_invite.token, username="guest_a", password="a long password", users=users)
    guest_b, _ = invites.accept(no_pool_invite.token, username="guest_b", password="a long password", users=users)

    for guest in (guest_a, guest_b):
        allowance = budget.check_allowance(guest.user_id, provider="openai", usage_date=day, raise_on_exceeded=False)
        assert allowance.allowed is False
        with pytest.raises(SharedPoolDailyLimitReached) as exc_info:
            budget.check_allowance(guest.user_id, provider="openai", usage_date=day)
        assert exc_info.value.reason == "pool_disabled"

    # Multi-use invite with custom daily_budget_usd=0.25: BOTH guests keep 0.25 cap.
    capped_invite = invites.create(
        created_by_user_id=admin.user_id,
        role="member",
        use_shared_ai_pool=True,
        daily_budget_usd=0.25,
        max_uses=5,
    )
    guest_c, _ = invites.accept(capped_invite.token, username="guest_c", password="a long password", users=users)
    guest_d, _ = invites.accept(capped_invite.token, username="guest_d", password="a long password", users=users)

    for guest in (guest_c, guest_d):
        before = budget.check_allowance(guest.user_id, provider="openai", usage_date=day)
        assert before.allowed is True
        assert before.cost_limit_usd == pytest.approx(0.25)
        budget.record_usage(guest.user_id, input_tokens=500, output_tokens=500, cost_usd=0.25, usage_date=day)
        with pytest.raises(SharedPoolDailyLimitReached):
            budget.check_allowance(guest.user_id, provider="openai", usage_date=day)


def test_rt1_07_live_voice_shared_pool_stt_and_tts_accounting_and_quota_block(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from agentos.conversations.chat import PostgresChatStore
    from agentos.live_voice import session as live_voice_session
    from agentos.live_voice.credentials import (
        clear_credential_cache,
        record_cloud_voice_usage,
        resolve_cloud_credential,
    )
    from agentos.live_voice.engines import CloudCredential
    from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore

    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", TEST_MASTER_KEY)
    clear_credential_cache()

    engine = _make_engine(tmp_path)
    _seed_user(engine, "admin-1", "admin", role="admin")
    _seed_user(engine, "member-voice", "voice_guest", role="member")
    chat = PostgresChatStore(engine, PostgresAgenticActivityStore(engine, "voice-test-secret"))
    conv = chat.create(
        user_id="member-voice",
        message="hello voice",
        provider="openai",
        model_id="gpt-4o-mini",
        idempotency_key="voice-shared-pool-conv",
    )

    cipher = ProviderSecretCipher(TEST_MASTER_KEY, allow_ephemeral=False)
    store = SharedPoolStore(engine, cipher=cipher)
    # Tight daily cost cap (0.0010 USD) so 2 voice operations (>= 0.0005 USD each) hit 100% cap.
    store.upsert_provider(
        "openai",
        updated_by_user_id="admin-1",
        enabled=True,
        api_key="sk-shared-voice-secret",
        default_stt_model="gpt-4o-mini-transcribe",
        default_tts_model="gpt-4o-mini-tts",
        member_daily_token_limit=500_000,
        member_daily_cost_limit_usd=0.0010,
    )
    services = SimpleNamespace(engine=engine)

    # 1. Credential resolved from Shared Pool carries source="shared_pool".
    cred = resolve_cloud_credential(services, "member-voice", "openai")
    assert cred is not None
    assert cred.source == "shared_pool"

    # User-owned credentials are NOT charged to instance_shared_usage_daily.
    own_cred = CloudCredential("openai", "https://api.openai.com/v1", "sk-user-own", source="user")
    record_cloud_voice_usage(services, "member-voice", own_cred, kind="tts", text_chars=120, audio_bytes=4096)
    assert store.list_usage_summary() == []

    # 2. End-to-end Live Voice WS STT + TTS via Shared Pool accounts usage and evicts cache at cap.
    monkeypatch.setattr(
        live_voice_session,
        "transcribe_openai_compatible",
        lambda credential, pcm, **kwargs: "Oi Orin, tudo bem?",
    )
    monkeypatch.setattr(
        live_voice_session,
        "synthesize_openai_speech",
        lambda credential, text, **kwargs: b"\x00\x01" * 400,
    )

    app = FastAPI()
    principal = SimpleNamespace(user_id="member-voice")
    live_voice_session.register_live_voice_routes(
        app,
        services,
        principal_for=lambda _req, **_kw: principal,
        principal_for_websocket=lambda _ws, **_kw: (principal, None),
    )

    with TestClient(app) as client:
        with client.websocket_connect(f"/v1/conversations/{conv.conversation_id}/live") as ws:
            ready = ws.receive_json()
            assert ready["type"] == "session.ready"
            ws.send_json({"type": "config", "stt_provider": "openai", "tts_provider": "openai"})
            assert ws.receive_json()["type"] == "config.updated"

            # Trigger cloud STT (1st shared-pool voice call -> >= $0.0005).
            ws.send_bytes(b"\x10\x00" * 16000)
            assert ws.receive_json()["type"] == "vad.frame"
            ws.send_json({"type": "audio_speech_end", "sample_rate": 16000, "silence_ms": 1500})
            assert ws.receive_json()["type"] == "stt.processing"
            transcript_evt = ws.receive_json()
            assert transcript_evt["type"] == "stt.transcript"
            assert transcript_evt["text"] == "Oi Orin, tudo bem?"

            summary_after_stt = store.list_usage_summary()
            assert len(summary_after_stt) == 1
            assert summary_after_stt[0].user_id == "member-voice"
            assert summary_after_stt[0].request_count == 1
            assert summary_after_stt[0].estimated_cost_usd >= 0.0005

            # Trigger cloud TTS (2nd shared-pool voice call -> hits $0.0010 cap and evicts cache).
            ws.send_json({"type": "speak_text", "text": "Tudo ótimo por aqui!"})
            tts_evt = ws.receive_json()
            assert tts_evt["type"] == "tts.chunk", f"unexpected tts event: {tts_evt}"

    summary_after_tts = store.list_usage_summary()
    assert len(summary_after_tts) == 1
    assert summary_after_tts[0].request_count == 2
    assert summary_after_tts[0].estimated_cost_usd >= 0.0010

    # Quota is now exhausted and cache invalidated -> next credential resolution is blocked (None).
    assert resolve_cloud_credential(services, "member-voice", "openai") is None
    clear_credential_cache()
