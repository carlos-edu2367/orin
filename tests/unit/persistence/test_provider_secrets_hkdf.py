"""TDD tests for ProviderSecretCipher HKDF v2 scoping, master key resolution and 8 consumer adapters."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, select, update

from agentos.agentic.web_search import PostgresWebSearchSettingsStore
from agentos.browser.handoff_store import PostgresBrowserHandoffStore
from agentos.discord.store import PostgresDiscordStore
from agentos.mcp.oauth_records import McpOAuthClient, McpOAuthRecords
from agentos.mcp.service import McpServerService
from agentos.oauth.flow import OAuthTokens
from agentos.oauth.token_store import OAuthTokenStore
from agentos.persistence.master_key import resolve_instance_master_secret, save_master_key
from agentos.persistence.postgres.provider_api_keys import PostgresProviderApiKeyAdapter
from agentos.persistence.postgres.schema import (
    browser_cdp_sessions,
    discord_bot_configs,
    mcp_oauth_clients,
    mcp_servers,
    metadata,
    oauth_pending_authorizations,
    oauth_tokens,
    plugin_settings,
    provider_api_keys,
    web_search_settings,
)
from agentos.persistence.provider_secrets import ProviderSecretCipher, ScopedSecretCipher
from agentos.plugins.user_config import PluginConfigStore


def test_resolve_instance_master_secret_precedence_and_required(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("AGENTOS_PROVIDER_ENCRYPTION_KEY", "APP_MASTER_KEY", "ORIN_MASTER_KEY", "ORIN_DATA_DIR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("agentos.persistence.master_key.load_master_key", lambda **_kw: None)

    assert resolve_instance_master_secret(required=False) is None
    with pytest.raises(ValueError):
        resolve_instance_master_secret(required=True)

    # Fallback to load_master_key() via ORIN_DATA_DIR
    monkeypatch.undo()
    for var in ("AGENTOS_PROVIDER_ENCRYPTION_KEY", "APP_MASTER_KEY", "ORIN_MASTER_KEY"):
        monkeypatch.delenv(var, raising=False)
    save_master_key("disk-master-key", data_dir=tmp_path)
    monkeypatch.setenv("ORIN_DATA_DIR", str(tmp_path))
    assert resolve_instance_master_secret(required=True) == "disk-master-key"

    # ORIN_MASTER_KEY overrides disk
    monkeypatch.setenv("ORIN_MASTER_KEY", "orin-env-key")
    assert resolve_instance_master_secret(required=True) == "orin-env-key"

    # APP_MASTER_KEY overrides ORIN_MASTER_KEY
    monkeypatch.setenv("APP_MASTER_KEY", "app-env-key")
    assert resolve_instance_master_secret(required=True) == "app-env-key"

    # AGENTOS_PROVIDER_ENCRYPTION_KEY wins over everything
    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", "agentos-env-key")
    assert resolve_instance_master_secret(required=True) == "agentos-env-key"


def test_hkdf_v2_user_isolation_instance_scope_rotation_and_legacy_v1() -> None:
    k_old = Fernet.generate_key().decode()
    k_new = Fernet.generate_key().decode()
    cipher_old = ProviderSecretCipher(k_old)

    user_a = cipher_old.for_user("user_a")
    user_b = cipher_old.for_user("user_b")
    shared = cipher_old.for_instance()
    assert isinstance(user_a, ScopedSecretCipher)
    assert isinstance(shared, ScopedSecretCipher)

    ct_a = user_a.encrypt("sk-secret-user-a")
    assert ct_a.startswith("enc:v2:")
    assert user_a.decrypt(ct_a) == "sk-secret-user-a"
    assert cipher_old.decrypt(ct_a, scope="user:user_a") == "sk-secret-user-a"

    # Cross-user decryption MUST fail cryptographically
    with pytest.raises(ValueError, match="cannot be decrypted"):
        user_b.decrypt(ct_a)
    with pytest.raises(ValueError, match="cannot be decrypted"):
        shared.decrypt(ct_a)
    with pytest.raises(ValueError, match="cannot be decrypted"):
        cipher_old.decrypt(ct_a)  # no scope cannot decrypt enc:v2:

    # Instance shared scope isolated from users
    ct_shared = shared.encrypt("sk-instance-pool-key")
    assert ct_shared.startswith("enc:v2:")
    assert shared.decrypt(ct_shared) == "sk-instance-pool-key"
    with pytest.raises(ValueError, match="cannot be decrypted"):
        user_a.decrypt(ct_shared)

    # Legacy enc:v1: remains decryptable via scoped cipher for zero-downtime upgrade
    legacy_v1 = cipher_old.encrypt("sk-legacy-v1")
    assert legacy_v1.startswith("enc:v1:")
    assert user_a.decrypt(legacy_v1) == "sk-legacy-v1"
    assert shared.decrypt(legacy_v1) == "sk-legacy-v1"

    # MultiFernet rotation works with HKDF v2 AND legacy v1
    rotated = ProviderSecretCipher(f"{k_new},{k_old}")
    assert rotated.for_user("user_a").decrypt(ct_a) == "sk-secret-user-a"
    assert rotated.for_user("user_a").decrypt(legacy_v1) == "sk-legacy-v1"
    with pytest.raises(ValueError, match="cannot be decrypted"):
        rotated.for_user("user_b").decrypt(ct_a)

    ct_a_new = rotated.for_user("user_a").encrypt("sk-rotated-v2")
    assert ct_a_new.startswith("enc:v2:")
    assert ProviderSecretCipher(k_new).for_user("user_a").decrypt(ct_a_new) == "sk-rotated-v2"


def test_eight_consumer_adapters_encrypt_with_per_user_hkdf_v2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", key)
    cipher = ProviderSecretCipher(key)
    engine = create_engine(f"sqlite+pysqlite:///{(tmp_path / 'adapters.db').as_posix()}", future=True)
    metadata.create_all(engine)

    try:
        # 1. PostgresProviderApiKeyAdapter
        api_keys = PostgresProviderApiKeyAdapter(engine, cipher=cipher)
        api_keys.add_key({"user_id": "user_a", "provider": "openai", "api_key": "sk-openai-a"})
        with engine.connect() as conn:
            ct = conn.execute(select(provider_api_keys.c.api_key_ciphertext)).scalar_one()
        assert str(ct).startswith("enc:v2:")
        assert api_keys.next_available_key("user_a", "openai").plaintext == "sk-openai-a"  # type: ignore[union-attr]
        with pytest.raises(ValueError):
            cipher.for_user("user_b").decrypt(str(ct))

        # 2. PostgresWebSearchSettingsStore
        web_search = PostgresWebSearchSettingsStore(engine, cipher=cipher)
        web_search.save("user_a", provider="brave", enabled=True, api_key="brave-key-a")
        with engine.connect() as conn:
            ct = conn.execute(select(web_search_settings.c.api_key_ciphertext)).scalar_one()
        assert str(ct).startswith("enc:v2:")
        assert web_search.resolve_credentials("user_a") == ("brave", "brave-key-a")
        with pytest.raises(ValueError):
            cipher.for_user("user_b").decrypt(str(ct))

        # 3. PostgresDiscordStore
        discord_store = PostgresDiscordStore(engine, cipher)
        discord_store.save_config(
            "user_a",
            enabled=True,
            bot_token="discord-bot-token-a",
            allowed_discord_user_ids=["123456789012345678"],
        )
        with engine.connect() as conn:
            ct = conn.execute(select(discord_bot_configs.c.bot_token_ciphertext)).scalar_one()
        assert str(ct).startswith("enc:v2:")
        assert discord_store.get_decrypted_bot_token("user_a") == "discord-bot-token-a"
        with pytest.raises(ValueError):
            cipher.for_user("user_b").decrypt(str(ct))

        # 4. OAuthTokenStore
        oauth_store = OAuthTokenStore(engine)
        oauth_store.save(
            user_id="user_a",
            provider_id="github",
            tokens=OAuthTokens(access_token="gho_access_a", refresh_token="ghr_refresh_a", expires_in=3600, scope="repo"),
        )
        with engine.connect() as conn:
            row = conn.execute(select(oauth_tokens)).mappings().one()
        assert str(row["access_token_ciphertext"]).startswith("enc:v2:")
        assert str(row["refresh_token_ciphertext"]).startswith("enc:v2:")
        loaded_tok = oauth_store.get(user_id="user_a", provider_id="github")
        assert loaded_tok is not None and loaded_tok.access_token == "gho_access_a"
        with pytest.raises(ValueError):
            cipher.for_user("user_b").decrypt(str(row["access_token_ciphertext"]))

        # 5. McpServerService
        mcp_svc = McpServerService(engine)
        proposed = mcp_svc.propose(
            {
                "user_id": "user_a",
                "display_name": "Test MCP",
                "transport": "http",
                "url": "https://mcp.example.com",
                "secret_names": ["Authorization"],
            }
        )
        srv_id = str(proposed["server_id"])
        mcp_svc.approve(
            user_id="user_a",
            server_id=srv_id,
            secrets={"Authorization": "Bearer mcp-secret-a"},
            connect=lambda _cfg, _sec: ("2025-03-26", ()),
        )
        with engine.connect() as conn:
            ct = conn.execute(select(mcp_servers.c.secrets_ciphertext).where(mcp_servers.c.server_id == srv_id)).scalar_one()
        assert str(ct).startswith("enc:v2:")
        active = mcp_svc.active_servers("user_a")
        assert active[0][2] == {"Authorization": "Bearer mcp-secret-a"}
        with pytest.raises(ValueError):
            cipher.for_user("user_b").decrypt(str(ct))

        # 6. McpOAuthRecords
        oauth_records = McpOAuthRecords(engine)
        oauth_records.save_client(
            McpOAuthClient(
                server_id=srv_id,
                issuer="https://auth.example.com",
                authorization_endpoint="https://auth.example.com/authorize",
                token_endpoint="https://auth.example.com/token",
                revocation_endpoint=None,
                resource="https://mcp.example.com",
                scope="read",
                client_id="cid-1",
                client_secret="csec-user-a",
                token_endpoint_auth_method="client_secret_post",
                redirect_uri="http://127.0.0.1/cb",
            )
        )
        with engine.connect() as conn:
            ct = conn.execute(select(mcp_oauth_clients.c.client_secret_ciphertext)).scalar_one()
        assert str(ct).startswith("enc:v2:")
        loaded_client = oauth_records.client(srv_id)
        assert loaded_client is not None and loaded_client.client_secret == "csec-user-a"
        with pytest.raises(ValueError):
            cipher.for_user("user_b").decrypt(str(ct))

        oauth_records.add_pending(
            state="st_1",
            user_id="user_a",
            server_id=srv_id,
            code_verifier="pkce-verifier-a",
            redirect_uri="http://127.0.0.1/cb",
            ttl=timedelta(minutes=5),
        )
        with engine.connect() as conn:
            ct_pkce = conn.execute(select(oauth_pending_authorizations.c.code_verifier_ciphertext)).scalar_one()
        assert str(ct_pkce).startswith("enc:v2:")
        with pytest.raises(ValueError):
            cipher.for_user("user_b").decrypt(str(ct_pkce))
        pending = oauth_records.take_pending("st_1", user_id="user_a")
        assert pending is not None and pending.code_verifier == "pkce-verifier-a"

        # 7. PluginConfigStore
        plugin_cfg = PluginConfigStore(engine)
        plugin_cfg.update("user_a", "plug_1", {"api_token": "plug-secret-a"}, {"api_token": object()})
        with engine.connect() as conn:
            ct = conn.execute(select(plugin_settings.c.values_ciphertext)).scalar_one()
        assert str(ct).startswith("enc:v2:")
        assert plugin_cfg.values("user_a", "plug_1") == {"api_token": "plug-secret-a"}
        with pytest.raises(ValueError):
            cipher.for_user("user_b").decrypt(str(ct))

        # 8. PostgresBrowserHandoffStore
        handoff_store = PostgresBrowserHandoffStore(engine, cipher=cipher)
        handoff_store.upsert_cdp_session(
            conversation_id="conv_a",
            user_id="user_a",
            cdp_port=9222,
            proxy_port=9223,
            worker_control_port=9224,
            control_token="ctrl-token-a",
            pid=1234,
        )
        with engine.connect() as conn:
            ct = conn.execute(select(browser_cdp_sessions.c.control_token_ciphertext)).scalar_one()
        assert str(ct).startswith("enc:v2:")
        session = handoff_store.get_cdp_session("conv_a", user_id="user_a", decrypt_token=True)
        assert session is not None and session["control_token"] == "ctrl-token-a"
        with pytest.raises(ValueError):
            cipher.for_user("user_b").decrypt(str(ct))

        # Verify tampering user_id in DB breaks decryption (HKDF isolation proof)
        with engine.begin() as conn:
            conn.execute(update(browser_cdp_sessions).where(browser_cdp_sessions.c.conversation_id == "conv_a").values(user_id="user_b"))
        with pytest.raises(ValueError, match="cannot be decrypted"):
            handoff_store.get_cdp_session("conv_a", user_id="user_b", decrypt_token=True)
    finally:
        engine.dispose()
