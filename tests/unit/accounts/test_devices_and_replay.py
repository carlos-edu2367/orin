"""Unit tests for DeviceSessionStore (QR pairing, refresh rotation, replay family revocation) and B3 PAT hardening."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, select, update

from agentos.accounts.devices import (
    ACCESS_TOKEN_TTL,
    DEVICE_ACCESS_PREFIX,
    DEVICE_REFRESH_PREFIX,
    PAIRING_CODE_TTL,
    REFRESH_TOKEN_TTL,
    DeviceSessionStore,
)
from agentos.accounts.errors import InvalidCredentials
from agentos.accounts.pats import PatManagementService
from agentos.accounts.session_security import SessionSecurityService, derive_csrf_secret
from agentos.accounts.store import UserStore
from agentos.api.security import AdminRequiredError, AuthenticationError
from agentos.persistence.postgres.schema import metadata, security_devices, security_pairing_codes, security_pats
from agentos.persistence.provider_secrets import ProviderSecretCipher

ORIGIN = "https://orin.example.com"


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture()
def env(tmp_path):
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'devices.db'}", future=True)
    metadata.create_all(engine)
    clock = FakeClock()
    cipher = ProviderSecretCipher(key="test-master-key-for-devices-ws12")
    users = UserStore(engine)
    devices = DeviceSessionStore(engine, cipher=cipher, clock=clock)
    pats = PatManagementService(engine, clock=clock)
    sessions = SessionSecurityService(
        engine,
        users=users,
        public_origin=ORIGIN,
        csrf_secret=derive_csrf_secret("k" * 44),
        clock=clock,
        devices=devices,
    )
    admin = users.create(username="alice", password="a long password", role="admin")
    member = users.create(username="bruno", password="a long password", role="member")
    yield engine, clock, cipher, users, devices, pats, sessions, admin, member
    engine.dispose()


def test_qr_pairing_code_ttl_single_use_and_digest_only(env) -> None:
    engine, clock, cipher, users, devices, _pats, _sessions, admin, _member = env
    issued = devices.create_pairing_code(admin.user_id, server_url=ORIGIN, is_admin=True)
    assert issued.qr_payload == f"orin://pair?server={ORIGIN}&code={issued.pairing_code}"
    assert issued.expires_at == clock.now + PAIRING_CODE_TTL

    # Raw pairing code must never be stored in plaintext.
    with engine.connect() as conn:
        row = conn.execute(
            select(security_pairing_codes).where(security_pairing_codes.c.pairing_id == issued.pairing_id)
        ).mappings().first()
    assert row is not None
    assert row["code_digest"] != issued.pairing_code
    assert len(row["code_digest"]) == 64

    paired = devices.pair_with_code(
        issued.pairing_code,
        device_name="Pixel 9 Pro",
        platform="android",
        public_key_pem="-----BEGIN PUBLIC KEY-----\nTEST\n-----END PUBLIC KEY-----",
        push_token="fcm-secret-token-123",
        ip="203.0.113.10",
        users=users,
    )
    assert paired.device.device_id.startswith("dev_")
    assert paired.access_token.startswith(DEVICE_ACCESS_PREFIX)
    assert paired.refresh_token.startswith(DEVICE_REFRESH_PREFIX)
    assert paired.access_expires_at == clock.now + ACCESS_TOKEN_TTL
    assert paired.refresh_expires_at == clock.now + REFRESH_TOKEN_TTL
    assert paired.device.has_public_key is True
    assert paired.device.has_push_token is True

    # push_token is encrypted via HKDF enc:v2: bound to admin.user_id.
    with engine.connect() as conn:
        dev_row = conn.execute(
            select(security_devices).where(security_devices.c.device_id == paired.device.device_id)
        ).mappings().first()
    assert dev_row is not None
    ct = str(dev_row["push_token_ciphertext"])
    assert ct.startswith("enc:v2:")
    assert cipher.for_user(admin.user_id).decrypt(ct) == "fcm-secret-token-123"
    with pytest.raises(ValueError, match="cannot be decrypted"):
        cipher.for_user("other-user").decrypt(ct)

    # Second use of the same QR code MUST fail.
    with pytest.raises(InvalidCredentials):
        devices.pair_with_code(
            issued.pairing_code,
            device_name="Replay Phone",
            platform="android",
            users=users,
        )

    # Expired QR code (>120s) MUST fail.
    expired_code = devices.create_pairing_code(admin.user_id, server_url=ORIGIN, is_admin=True)
    clock.now += timedelta(seconds=121)
    with pytest.raises(InvalidCredentials):
        devices.pair_with_code(
            expired_code.pairing_code,
            device_name="Late Phone",
            platform="android",
            users=users,
        )


def test_refresh_rotation_and_replay_revokes_entire_token_family(env) -> None:
    engine, clock, _cipher, users, devices, _pats, sessions, _admin, member = env
    paired = devices.pair_with_password(
        username=member.username,
        password="a long password",
        device_name="Pixel 9",
        platform="android",
        users=users,
        ip="198.51.100.5",
    )
    # Create a second device row sharing the same token_family_id to prove family-wide revocation.
    with engine.connect() as conn:
        orig = conn.execute(
            select(security_devices).where(security_devices.c.device_id == paired.device.device_id)
        ).mappings().first()
    assert orig is not None
    sibling = devices.pair_with_password(
        username=member.username,
        password="a long password",
        device_name="Pixel Tablet",
        platform="android",
        users=users,
    )
    with engine.begin() as conn:
        conn.execute(
            update(security_devices)
            .where(security_devices.c.device_id == sibling.device.device_id)
            .values(token_family_id=orig["token_family_id"])
        )

    # Normal rotation succeeds and issues fresh access + refresh tokens.
    clock.now += timedelta(minutes=10)
    rotated = devices.refresh(paired.refresh_token, ip="198.51.100.6", users=users)
    assert rotated.access_token != paired.access_token
    assert rotated.refresh_token != paired.refresh_token
    assert rotated.refresh_expires_at == clock.now + REFRESH_TOKEN_TTL

    # Old access token no longer authenticates; new access token authenticates.
    assert devices.authenticate_access_token(paired.access_token) is None
    authed = sessions.authenticate(bearer_token=rotated.access_token, session_id=None)
    assert authed.user_id == member.user_id
    assert authed.credential_kind == "device"

    # REPLAY ATTACK: attacker reuses the previous refresh token.
    with pytest.raises(InvalidCredentials) as exc_info:
        devices.refresh(paired.refresh_token, ip="203.0.113.99", users=users)
    assert exc_info.value.status == 401

    # Entire token family (both original device and sibling) MUST now be revoked!
    assert devices.is_revoked(paired.device.device_id) is True
    assert devices.is_revoked(sibling.device.device_id) is True

    # Neither the rotated access token nor the rotated refresh token may work anymore.
    with pytest.raises(AuthenticationError):
        sessions.authenticate(bearer_token=rotated.access_token, session_id=None)
    with pytest.raises(InvalidCredentials):
        devices.refresh(rotated.refresh_token, users=users)


def test_device_access_token_expiration_and_revocation_ownership(env) -> None:
    _engine, clock, _cipher, users, devices, _pats, sessions, admin, member = env
    paired = devices.pair_with_password(
        username=admin.username,
        password="a long password",
        device_name="Laptop CLI",
        platform="cli",
        users=users,
    )

    # Member cannot revoke admin's device.
    assert devices.revoke_device(member.user_id, paired.device.device_id) is False
    assert len(devices.list_for_user(admin.user_id)) == 1
    assert len(devices.list_for_user(member.user_id)) == 0

    # Access token expires after 15 minutes.
    clock.now += ACCESS_TOKEN_TTL + timedelta(seconds=1)
    with pytest.raises(AuthenticationError):
        sessions.authenticate(bearer_token=paired.access_token, session_id=None)

    # Refresh re-mints valid access token; revoking device immediately invalidates it.
    refreshed = devices.refresh(paired.refresh_token, users=users)
    assert sessions.authenticate(bearer_token=refreshed.access_token, session_id=None).user_id == admin.user_id
    assert devices.revoke_device(admin.user_id, paired.device.device_id) is True
    with pytest.raises(AuthenticationError):
        sessions.authenticate(bearer_token=refreshed.access_token, session_id=None)


def test_b3_pat_rejects_deactivated_must_change_password_expired_and_demoted_admin(env) -> None:
    engine, clock, _cipher, users, _devices, pats, sessions, admin, member = env
    # Create an active second admin so we can demote or deactivate the first one.
    second_admin = users.create(username="carla", password="a long password", role="admin")
    assert second_admin.is_admin

    admin_pat = pats.create(admin.user_id, name="Admin CLI", scopes=["api", "admin"], is_admin=True)
    member_pat = pats.create(
        member.user_id,
        name="Expiring Key",
        scopes=["pulse:read"],
        expires_in_days=2,
        is_admin=False,
    )

    # Active admin PAT authenticates with admin scope and updates last_used_at.
    p_admin = sessions.authenticate(bearer_token=admin_pat.token, session_id=None)
    assert "admin" in p_admin.scopes
    with engine.connect() as conn:
        first_used = conn.execute(
            select(security_pats.c.last_used_at).where(security_pats.c.credential_ref == admin_pat.pat.credential_ref)
        ).scalar_one()
    assert first_used is not None

    # Demoting admin to member immediately strips "admin" scope from existing PAT.
    users.update(admin.user_id, role="member")
    p_demoted = sessions.authenticate(bearer_token=admin_pat.token, session_id=None)
    assert "admin" not in p_demoted.scopes
    with pytest.raises(AdminRequiredError):
        sessions.authorize(p_demoted, action="admin.users", resource_id=None, purpose="admin.users.list")

    # Deactivating user rejects PAT immediately (B3).
    users.update(admin.user_id, active=False)
    with pytest.raises(AuthenticationError):
        sessions.authenticate(bearer_token=admin_pat.token, session_id=None)

    # Setting temporary password (must_change_password=True) rejects PAT immediately (B3).
    p_member = sessions.authenticate(bearer_token=member_pat.token, session_id=None)
    assert p_member.user_id == member.user_id
    users.set_password(member.user_id, "temp-pass-12345", temporary=True)
    with pytest.raises(AuthenticationError):
        sessions.authenticate(bearer_token=member_pat.token, session_id=None)

    # Clear temporary password, then expire the PAT -> rejected.
    users.set_password(member.user_id, "new-strong-password", temporary=False)
    assert sessions.authenticate(bearer_token=member_pat.token, session_id=None).user_id == member.user_id
    clock.now += timedelta(days=2, seconds=1)
    with pytest.raises(AuthenticationError):
        sessions.authenticate(bearer_token=member_pat.token, session_id=None)


def test_device_push_config_crud_encryption_eligibility_and_principal_device_id(env) -> None:
    engine, _clock, cipher, users, devices, _pats, sessions, admin, member = env
    paired = devices.pair_with_password(
        username=admin.username,
        password="a long password",
        device_name="Pixel 9 Pro",
        platform="android",
        users=users,
    )
    second = devices.pair_with_password(
        username=admin.username,
        password="a long password",
        device_name="Tablet SSE",
        platform="android",
        users=users,
    )

    # Device authentication populates principal.device_id
    principal = sessions.authenticate(bearer_token=paired.access_token, session_id=None)
    assert principal.credential_kind == "device"
    assert principal.device_id == paired.device.device_id

    # Cross-user lookup returns None
    assert devices.get_device_for_user(member.user_id, paired.device.device_id) is None
    fetched = devices.get_device_for_user(admin.user_id, paired.device.device_id)
    assert fetched is not None
    assert fetched.push_mode == "relay"
    assert fetched.has_push_token is False
    # Unconfigured relay device (no token) is not push-eligible
    assert devices.list_push_eligible_devices(admin.user_id) == []

    # Update device 1 to relay with FCM token (encrypted HKDF per user)
    updated_relay = devices.update_push_config(
        admin.user_id,
        paired.device.device_id,
        push_mode="relay",
        push_token="fcm-live-token-xyz",
        push_urgency_policy="approvals_only",
        push_locale="pt-BR",
    )
    assert updated_relay is not None
    assert updated_relay.push_mode == "relay"
    assert updated_relay.has_push_token is True
    assert updated_relay.push_urgency_policy == "approvals_only"
    assert updated_relay.push_locale == "pt-BR"
    assert updated_relay.push_updated_at is not None
    pub = updated_relay.public()
    assert "fcm-live-token-xyz" not in str(pub)
    assert pub["push_mode"] == "relay"
    assert pub["has_push_endpoint"] is False
    assert devices.get_decrypted_push_token(admin.user_id, paired.device.device_id) == "fcm-live-token-xyz"
    assert devices.get_decrypted_push_token(member.user_id, paired.device.device_id) is None

    # Verify HKDF ciphertext cannot be decrypted under another user
    with engine.connect() as conn:
        raw_ct = conn.execute(
            select(security_devices.c.push_token_ciphertext).where(
                security_devices.c.device_id == paired.device.device_id
            )
        ).scalar_one()
    assert str(raw_ct).startswith("enc:v2:")
    with pytest.raises(ValueError, match="cannot be decrypted"):
        cipher.for_user(member.user_id).decrypt(str(raw_ct))

    # Update device 2 to unified_push with endpoint URL (public() exposes host only, never secret path)
    updated_up = devices.update_push_config(
        admin.user_id,
        second.device.device_id,
        push_mode="unified_push",
        push_endpoint_url="https://ntfy.example.com/up_secret_topic_999",
        push_urgency_policy="all",
    )
    assert updated_up is not None
    assert updated_up.has_push_endpoint is True
    assert updated_up.push_endpoint_host == "ntfy.example.com"
    assert "up_secret_topic_999" not in str(updated_up.public())
    assert (
        devices.get_push_endpoint_url(admin.user_id, second.device.device_id)
        == "https://ntfy.example.com/up_secret_topic_999"
    )

    eligible_ids = {d.device_id for d in devices.list_push_eligible_devices(admin.user_id)}
    assert eligible_ids == {paired.device.device_id, second.device.device_id}

    # Muted policy excludes device from eligible list
    devices.update_push_config(
        admin.user_id,
        second.device.device_id,
        push_mode="unified_push",
        push_urgency_policy="muted",
    )
    assert [d.device_id for d in devices.list_push_eligible_devices(admin.user_id)] == [paired.device.device_id]

    # Direct SSE mode is eligible without token or endpoint
    devices.update_push_config(
        admin.user_id,
        second.device.device_id,
        push_mode="direct_sse",
        push_urgency_policy="all",
    )
    assert {d.device_id for d in devices.list_push_eligible_devices(admin.user_id)} == {
        paired.device.device_id,
        second.device.device_id,
    }

    # clear_push_config disables push and wipes token & endpoint
    cleared = devices.clear_push_config(admin.user_id, paired.device.device_id)
    assert cleared is not None
    assert cleared.push_mode == "disabled"
    assert cleared.has_push_token is False
    assert cleared.has_push_endpoint is False
    assert devices.get_decrypted_push_token(admin.user_id, paired.device.device_id) is None
    assert [d.device_id for d in devices.list_push_eligible_devices(admin.user_id)] == [second.device.device_id]

