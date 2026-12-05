"""Unit tests for InviteStore (atomic max_uses, expiration, revocation) and granular scope matrix."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from agentos.accounts.devices import DEFAULT_DEVICE_SCOPES, DeviceSessionStore
from agentos.accounts.errors import (
    InvalidCredentials,
    InvalidScope,
    InviteNotFound,
    InviteUnavailable,
    UsernameTaken,
    WeakPassword,
)
from agentos.accounts.invites import DEFAULT_INVITE_TTL, INVITE_TOKEN_PREFIX, InviteStore
from agentos.accounts.pats import PatManagementService, effective_scopes_for, enforce_scope_delegation
from agentos.accounts.session_security import SessionSecurityService, derive_csrf_secret
from agentos.accounts.store import UserStore
from agentos.api.security import AdminRequiredError, AuthorizationError
from agentos.persistence.postgres.schema import (
    metadata,
    security_invite_acceptances,
    security_invites,
    security_revocations,
)
from agentos.persistence.sqlite import create_local_engine

ORIGIN = "https://orin.example.com"


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture()
def world(tmp_path):
    engine = create_local_engine(f"sqlite:///{tmp_path / 'invites.db'}")
    metadata.create_all(engine)
    clock = FakeClock()
    users = UserStore(engine)
    invites = InviteStore(engine, clock=clock)
    pats = PatManagementService(engine, clock=clock)
    sessions = SessionSecurityService(
        engine,
        users=users,
        public_origin=ORIGIN,
        csrf_secret=derive_csrf_secret("k" * 44),
        clock=clock,
    )
    admin = users.create(username="alice", password="a long password", role="admin")
    yield engine, clock, users, invites, pats, sessions, admin
    engine.dispose()


def test_magic_invite_inspect_accept_expiration_and_revocation(world) -> None:
    engine, clock, users, invites, _pats, _sessions, admin = world
    created = invites.create(
        created_by_user_id=admin.user_id,
        suggested_display_name="Maria Silva",
        role="member",
        default_ui_locale="pt-BR",
        default_preferred_language="pt-BR",
        use_shared_ai_pool=True,
        daily_budget_usd=1.5,
        max_uses=1,
        server_url=ORIGIN,
    )
    assert created.token.startswith(INVITE_TOKEN_PREFIX)
    assert created.invite.expires_at == clock.now + DEFAULT_INVITE_TTL
    assert created.invite_url == f"{ORIGIN}/invite/{created.token}"
    assert created.qr_payload is not None and created.token in created.qr_payload

    # Token is stored only as SHA-256 digest.
    with engine.connect() as conn:
        row = conn.execute(
            select(security_invites).where(security_invites.c.invite_id == created.invite.invite_id)
        ).mappings().first()
    assert row is not None
    assert row["token_digest"] != created.token
    assert len(row["token_digest"]) == 64

    # inspect_public returns safe metadata without token_digest or created_by_user_id.
    preview = invites.inspect_public(created.token, server_url=ORIGIN)
    assert preview["suggested_display_name"] == "Maria Silva"
    assert preview["default_ui_locale"] == "pt-BR"
    assert preview["default_preferred_language"] == "pt-BR"
    assert preview["remaining_uses"] == 1
    assert "token_digest" not in preview
    assert "created_by_user_id" not in preview

    # Weak password or duplicate username MUST NOT burn the invite use.
    with pytest.raises(WeakPassword):
        invites.accept(created.token, username="maria", password="short", users=users)
    with pytest.raises(UsernameTaken):
        invites.accept(created.token, username="alice", password="a long password", users=users)
    assert invites.inspect_public(created.token)["remaining_uses"] == 1

    # Valid acceptance creates the profile with chosen language/locale and must_change_password=False.
    user, updated_invite = invites.accept(
        created.token,
        username="maria",
        password="a long password",
        display_name="Maria",
        ui_locale="en",
        preferred_language="es",
        users=users,
    )
    assert user.username == "maria"
    assert user.display_name == "Maria"
    assert user.ui_locale == "en"
    assert user.preferred_language == "es"
    assert user.must_change_password is False
    assert updated_invite.uses_count == 1
    assert updated_invite.accepted_user_id == user.user_id

    # Exhausted invite fails both inspect and accept.
    with pytest.raises(InviteUnavailable):
        invites.inspect_public(created.token)
    with pytest.raises(InviteUnavailable):
        invites.accept(created.token, username="maria2", password="a long password", users=users)

    # Unknown invite raises InviteNotFound.
    with pytest.raises(InviteNotFound):
        invites.inspect_public("orin_inv_does_not_exist")

    # Revoked invite fails.
    rev_inv = invites.create(created_by_user_id=admin.user_id, max_uses=3)
    assert invites.revoke(rev_inv.invite.invite_id) is True
    assert invites.revoke(rev_inv.invite.invite_id) is False
    with pytest.raises(InviteUnavailable):
        invites.inspect_public(rev_inv.token)

    # Expired invite fails.
    exp_inv = invites.create(created_by_user_id=admin.user_id, expires_in_hours=2)
    clock.now += timedelta(hours=2, seconds=1)
    with pytest.raises(InviteUnavailable):
        invites.accept(exp_inv.token, username="late_user", password="a long password", users=users)


def test_magic_invite_atomic_max_uses_under_concurrency(world) -> None:
    _engine, _clock, users, invites, _pats, _sessions, admin = world
    created = invites.create(created_by_user_id=admin.user_id, max_uses=2)

    def _attempt(idx: int) -> bool:
        try:
            invites.accept(
                created.token,
                username=f"guest_{idx}",
                password="a long password",
                users=users,
            )
            return True
        except InviteUnavailable:
            return False

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_attempt, range(6)))

    assert results.count(True) == 2
    assert results.count(False) == 4


def test_granular_scope_matrix_and_pat_management(world) -> None:
    engine, _clock, users, _invites, pats, sessions, admin = world
    member = users.create(username="bruno", password="a long password", role="member")

    # Non-admin cannot mint an admin PAT; invalid scopes are rejected.
    with pytest.raises(AdminRequiredError):
        pats.create(member.user_id, name="Bad Admin Key", scopes=["admin"], is_admin=False)
    with pytest.raises(InvalidScope):
        pats.create(member.user_id, name="Unknown Scope", scopes=["super:root"], is_admin=True)

    # Create PATs with distinct granular scopes.
    p_read = pats.create(member.user_id, name="Read Key", scopes=["pulse:read"])
    p_interact = pats.create(member.user_id, name="Interact Key", scopes=["pulse:interact"])
    p_approve = pats.create(member.user_id, name="Approve Key", scopes=["pulse:approve"])
    p_code = pats.create(member.user_id, name="Code Key", scopes=["code:full"])
    p_mobile = pats.create(
        member.user_id,
        name="Mobile Default",
        scopes=["api", "pulse:read", "pulse:interact", "pulse:approve"],
    )
    p_legacy = pats.create(member.user_id, name="Legacy API", scopes=["api"])
    p_admin = pats.create(admin.user_id, name="Admin Key", scopes=["api", "admin"], is_admin=True)

    assert p_read.token.startswith("orin_pat_")
    assert p_read.pat.token_prefix == f"{p_read.token[:14]}..."
    listed = pats.list_for_user(member.user_id)
    assert all("token" not in item.public() and "token_digest" not in item.public() for item in listed)

    pr_read = sessions.authenticate(bearer_token=p_read.token, session_id=None)
    pr_interact = sessions.authenticate(bearer_token=p_interact.token, session_id=None)
    pr_approve = sessions.authenticate(bearer_token=p_approve.token, session_id=None)
    pr_code = sessions.authenticate(bearer_token=p_code.token, session_id=None)
    pr_mobile = sessions.authenticate(bearer_token=p_mobile.token, session_id=None)
    pr_legacy = sessions.authenticate(bearer_token=p_legacy.token, session_id=None)
    pr_admin = sessions.authenticate(bearer_token=p_admin.token, session_id=None)

    # 1. pulse:read
    sessions.authorize(pr_read, action="pulse.read", resource_id=None, purpose="pulse.feed")
    sessions.authorize(pr_read, action="events.read", resource_id=None, purpose="events.global")
    sessions.authorize(pr_read, action="conversation.list", resource_id=None, purpose="conversation.read")
    for act, purp in (
        ("pulse.interact", "pulse.interact"),
        ("pulse.approve", "pulse.approve"),
        ("execution.create", "execution.create"),
        ("files.write", "files.write"),
        ("conversation.send", "conversation.shell"),
    ):
        with pytest.raises(AuthorizationError):
            sessions.authorize(pr_read, action=act, resource_id=None, purpose=purp)
    with pytest.raises(AdminRequiredError):
        sessions.authorize(pr_read, action="admin.users", resource_id=None, purpose="admin.users.list")

    # 2. pulse:interact
    sessions.authorize(pr_interact, action="pulse.interact", resource_id=None, purpose="pulse.interact")
    sessions.authorize(pr_interact, action="pulse.create", resource_id=None, purpose="pulse.create")
    sessions.authorize(pr_interact, action="pulse.write", resource_id="p1", purpose="pulse.write")
    sessions.authorize(pr_interact, action="pulse.delete", resource_id="p1", purpose="pulse.delete")
    sessions.authorize(pr_interact, action="pulse.reject", resource_id="init-1", purpose="pulse.reject")
    sessions.authorize(pr_interact, action="pulse.snooze", resource_id="init-1", purpose="pulse.snooze")
    sessions.authorize(pr_interact, action="pulse.cancel", resource_id="init-1", purpose="pulse.cancel")
    sessions.authorize(pr_interact, action="pulse.feedback", resource_id="init-1", purpose="pulse.feedback")
    sessions.authorize(pr_interact, action="pulse.goal.create", resource_id=None, purpose="pulse.goal")
    sessions.authorize(pr_interact, action="friend.interact", resource_id=None, purpose="friend.persona.update")
    sessions.authorize(pr_interact, action="conversation.send", resource_id="c1", purpose="pulse.interact")
    sessions.authorize(pr_interact, action="conversation.list", resource_id="c1", purpose="conversation.live_voice")
    for act, purp in (
        ("pulse.approve", "pulse.approve"),
        ("pulse.autonomy.elevate", "pulse.autonomy.elevate"),
        ("execution.create", "execution.create"),
        ("files.write", "files.write"),
        ("conversation.send", "conversation.send"),
    ):
        with pytest.raises(AuthorizationError):
            sessions.authorize(pr_interact, action=act, resource_id=None, purpose=purp)
    with pytest.raises(AdminRequiredError):
        sessions.authorize(pr_interact, action="admin.users", resource_id=None, purpose="admin.users.list")

    # 3. pulse:approve
    sessions.authorize(pr_approve, action="pulse.approve", resource_id="init-1", purpose="pulse.approve")
    sessions.authorize(pr_approve, action="pulse.autonomy.elevate", resource_id="p1", purpose="pulse.autonomy.elevate")
    for act, purp in (
        ("pulse.reject", "pulse.reject"),
        ("pulse.interact", "pulse.interact"),
        ("execution.create", "execution.create"),
    ):
        with pytest.raises(AuthorizationError):
            sessions.authorize(pr_approve, action=act, resource_id=None, purpose=purp)

    # 4. code:full
    sessions.authorize(pr_code, action="execution.create", resource_id=None, purpose="execution.create")
    sessions.authorize(pr_code, action="files.write", resource_id=None, purpose="files.write")
    sessions.authorize(pr_code, action="browser.screen", resource_id="c1", purpose="ws.browser")
    sessions.authorize(pr_code, action="events.read", resource_id=None, purpose="events.global")
    # W2-D4: code:full PAT MUST still be allowed on conversation.send(pulse.interact) and /v1/friend/* aliases.
    sessions.authorize(pr_code, action="conversation.send", resource_id="c1", purpose="pulse.interact")
    sessions.authorize(pr_code, action="friend.read", resource_id=None, purpose="friend.persona.read")
    sessions.authorize(pr_code, action="friend.interact", resource_id=None, purpose="friend.persona.update")
    with pytest.raises(AuthorizationError):
        sessions.authorize(pr_code, action="pulse.approve", resource_id=None, purpose="pulse.approve")
    with pytest.raises(AuthorizationError):
        sessions.authorize(pr_code, action="pulse.autonomy.elevate", resource_id=None, purpose="pulse.autonomy.elevate")
    with pytest.raises(AdminRequiredError):
        sessions.authorize(pr_code, action="admin.users", resource_id=None, purpose="admin.users.list")

    # 5. Default mobile scopes (api + pulse:* without code:full) -> Pulse allowed, code:full blocked!
    sessions.authorize(pr_mobile, action="pulse.read", resource_id=None, purpose="pulse.feed")
    sessions.authorize(pr_mobile, action="pulse.interact", resource_id=None, purpose="pulse.interact")
    sessions.authorize(pr_mobile, action="pulse.approve", resource_id=None, purpose="pulse.approve")
    with pytest.raises(AuthorizationError):
        sessions.authorize(pr_mobile, action="files.write", resource_id=None, purpose="files.write")
    with pytest.raises(AuthorizationError):
        sessions.authorize(pr_mobile, action="execution.create", resource_id=None, purpose="execution.create")

    # 6. Legacy {"api"} and admin {"api", "admin"} keep full compatibility.
    sessions.authorize(pr_legacy, action="execution.create", resource_id=None, purpose="execution.create")
    sessions.authorize(pr_legacy, action="pulse.approve", resource_id=None, purpose="pulse.approve")
    with pytest.raises(AdminRequiredError):
        sessions.authorize(pr_legacy, action="admin.users", resource_id=None, purpose="admin.users.list")
    sessions.authorize(pr_admin, action="admin.users", resource_id=None, purpose="admin.users.list")

    # 7. PAT revocation increments security_revocations epoch and blocks other users.
    assert pats.revoke(admin.user_id, p_read.pat.credential_ref) is False
    assert pats.revoke(member.user_id, p_read.pat.credential_ref) is True
    with engine.connect() as conn:
        epoch = conn.execute(
            select(security_revocations.c.epoch).where(
                security_revocations.c.credential_ref == p_read.pat.credential_ref
            )
        ).scalar_one()
    assert epoch == 1


def test_rt1_01_scope_delegation_prevents_privilege_escalation(world) -> None:
    engine, clock, users, _invites, pats, _sessions, admin = world
    member = users.create(username="diego", password="a long password", role="member")
    devices = DeviceSessionStore(engine, clock=clock)

    # PAT ["pulse:interact"] cannot delegate code:full, pulse:approve, admin, or unrestricted api.
    interact_scopes = effective_scopes_for(frozenset({"pulse:interact"}))
    for escalated in (["code:full"], ["admin"], ["pulse:approve"], ["api"]):
        with pytest.raises(AuthorizationError):
            devices.create_pairing_code(
                member.user_id,
                server_url=ORIGIN,
                scopes=escalated,
                is_admin=False,
                caller_scopes=interact_scopes,
            )

    # Default scopes (None) intersect with caller_scopes -> strictly ["pulse:interact"].
    narrowed = devices.create_pairing_code(
        member.user_id,
        server_url=ORIGIN,
        scopes=None,
        is_admin=False,
        caller_scopes=interact_scopes,
    )
    assert narrowed.scopes == ("pulse:interact",)

    # Empty intersection between DEFAULT_DEVICE_SCOPES and caller_scopes -> AuthorizationError.
    code_only_scopes = effective_scopes_for(frozenset({"code:full"}))
    with pytest.raises(AuthorizationError):
        devices.create_pairing_code(
            admin.user_id,
            server_url=ORIGIN,
            scopes=None,
            is_admin=False,
            caller_scopes=code_only_scopes,
        )

    # Admin PAT holding only ["code:full"] (no "admin") cannot mint an ["admin"] PAT.
    with pytest.raises(AdminRequiredError):
        pats.create(
            admin.user_id,
            name="Escalated Admin PAT",
            scopes=["admin"],
            is_admin=False,
            caller_scopes=code_only_scopes,
        )
    with pytest.raises(AuthorizationError):
        pats.create(
            admin.user_id,
            name="Escalated API PAT",
            scopes=["api"],
            is_admin=False,
            caller_scopes=code_only_scopes,
        )

    # Admin session holding {"api", "admin"} can mint ["admin"] PAT.
    admin_session_scopes = effective_scopes_for(frozenset({"api", "admin"}))
    created_admin = pats.create(
        admin.user_id,
        name="Legit Admin PAT",
        scopes=["admin"],
        is_admin=True,
        caller_scopes=admin_session_scopes,
    )
    assert created_admin.pat.scopes == ("admin",)
    assert enforce_scope_delegation(["code:full"], caller_scopes=code_only_scopes, is_admin=False) == ("code:full",)


def test_wave5_discord_mobile_push_presence_and_sse_mobile_scopes(world) -> None:
    from agentos.accounts.session_security import required_scopes_for
    from agentos.accounts.stream_tickets import StreamTicketStore
    from agentos.api.auth_routes import StreamTicketRequest

    engine, clock, users, _invites, pats, sessions, _admin = world
    member = users.create(username="elena", password="a long password", role="member")

    p_read = pats.create(member.user_id, name="ReadOnly", scopes=["pulse:read"], is_admin=False)
    p_interact = pats.create(member.user_id, name="Interact", scopes=["pulse:interact"], is_admin=False)
    p_code = pats.create(member.user_id, name="CodeFull", scopes=["code:full"], is_admin=False)

    pr_read = sessions.authenticate(bearer_token=p_read.token, session_id=None)
    pr_interact = sessions.authenticate(bearer_token=p_interact.token, session_id=None)
    pr_code = sessions.authenticate(bearer_token=p_code.token, session_id=None)

    # Exact scope mappings
    assert required_scopes_for("discord.read") == frozenset({"pulse:read", "code:full"})
    assert required_scopes_for("discord.write") == frozenset({"pulse:interact", "code:full"})
    assert required_scopes_for("mobile.push.write") == frozenset({"pulse:interact", "code:full"})
    assert required_scopes_for("presence.write") == frozenset({"pulse:interact", "code:full"})
    assert required_scopes_for("mobile.notifications.read") == frozenset({"pulse:read", "code:full"})
    assert required_scopes_for("pulse.read") == frozenset({"pulse:read"})
    assert required_scopes_for("auth.stream_ticket", "sse.mobile") == frozenset(
        {"pulse:read", "pulse:interact", "code:full"}
    )

    # pulse:read allowed on discord.read, mobile.notifications.read, sse.mobile ticket
    sessions.authorize(pr_read, action="discord.read", resource_id=None, purpose="discord.guilds")
    sessions.authorize(pr_read, action="mobile.notifications.read", resource_id="ev_1", purpose="mobile.notif")
    sessions.authorize(pr_read, action="auth.stream_ticket", resource_id=None, purpose="sse.mobile")

    # pulse:read MUST BE BLOCKED on discord.write, mobile.push.write, presence.write
    for action in ("discord.write", "mobile.push.write", "presence.write"):
        with pytest.raises(AuthorizationError):
            sessions.authorize(pr_read, action=action, resource_id=None, purpose=action)

    # pulse:interact allowed on discord.write, mobile.push.write, presence.write, sse.mobile
    for action, purp in (
        ("discord.write", "discord.pulse_route"),
        ("mobile.push.write", "mobile.push.register"),
        ("presence.write", "presence.heartbeat"),
        ("auth.stream_ticket", "sse.mobile"),
    ):
        sessions.authorize(pr_interact, action=action, resource_id=None, purpose=purp)

    # code:full allowed on all Wave 5 actions, but pulse.read stays strictly pulse:read
    for action, purp in (
        ("discord.read", "discord.guilds"),
        ("discord.write", "discord.pulse_route"),
        ("mobile.push.write", "mobile.push.register"),
        ("presence.write", "presence.heartbeat"),
        ("mobile.notifications.read", "mobile.notif"),
        ("auth.stream_ticket", "sse.mobile"),
    ):
        sessions.authorize(pr_code, action=action, resource_id=None, purpose=purp)
    with pytest.raises(AuthorizationError):
        sessions.authorize(pr_code, action="pulse.read", resource_id=None, purpose="pulse.feed")

    # StreamTicketStore & StreamTicketRequest accept sse.mobile
    req = StreamTicketRequest(purpose="sse.mobile")
    assert req.purpose == "sse.mobile"
    tickets = StreamTicketStore(engine, clock=clock)
    issued = tickets.issue(pr_read, purpose="sse.mobile")
    consumed = tickets.consume(issued.ticket, expected_purpose="sse.mobile")
    assert consumed.user_id == member.user_id
    assert consumed.purpose == "sse.mobile"


def test_invite_accept_on_user_created_is_atomic_and_rolls_back_on_error(world) -> None:
    engine, clock, users, invites, _pats, _sessions, admin = world
    devices = DeviceSessionStore(engine, clock=clock)
    created = invites.create(
        created_by_user_id=admin.user_id,
        suggested_display_name="Carla Mobile",
        role="member",
        max_uses=1,
        server_url=ORIGIN,
    )

    def _boom(connection, created_user, updated_invite) -> None:
        assert updated_invite.uses_count == 1
        assert updated_invite.accepted_user_id == created_user.user_id
        # Also test that an earlier insert on the same connection is rolled back.
        devices.issue_for_user_in_connection(
            connection,
            created_user,
            device_name="Pixel 9",
            platform="android",
            scopes=DEFAULT_DEVICE_SCOPES,
            allow_admin=False,
        )
        raise RuntimeError("simulated device issuance failure")

    with pytest.raises(RuntimeError, match="simulated device issuance failure"):
        invites.accept(
            created.token,
            username="carla_mobile",
            password="a long password",
            users=users,
            on_user_created=_boom,
        )

    # Invite was NOT consumed and user was NOT created.
    assert invites.inspect_public(created.token)["remaining_uses"] == 1
    assert users.find_for_login("carla_mobile") is None
    with engine.connect() as conn:
        invite_row = conn.execute(
            select(security_invites).where(security_invites.c.invite_id == created.invite.invite_id)
        ).mappings().first()
        acceptances = conn.execute(
            select(security_invite_acceptances).where(
                security_invite_acceptances.c.invite_id == created.invite.invite_id
            )
        ).all()
    assert invite_row is not None
    assert invite_row["uses_count"] == 0
    assert invite_row["accepted_user_id"] is None
    assert acceptances == []

    # Now succeed atomically with device issuance inside the same transaction.
    issued_pairs = []

    def _issue(connection, created_user, updated_invite) -> None:
        assert updated_invite.uses_count == 1
        assert updated_invite.accepted_user_id == created_user.user_id
        issued_pairs.append(
            devices.issue_for_user_in_connection(
                connection,
                created_user,
                device_name="Pixel 9",
                platform="android",
                scopes=DEFAULT_DEVICE_SCOPES,
                allow_admin=False,
            )
        )

    user, updated_invite = invites.accept(
        created.token,
        username="carla_mobile",
        password="a long password",
        users=users,
        on_user_created=_issue,
    )
    assert updated_invite.uses_count == 1
    assert updated_invite.accepted_user_id == user.user_id
    assert len(issued_pairs) == 1
    pair = issued_pairs[0]
    assert set(pair.device.scopes) == set(DEFAULT_DEVICE_SCOPES)
    authed = devices.authenticate_access_token(pair.access_token)
    assert authed is not None
    assert authed.device_id == pair.device.device_id
    assert authed.user_id == user.user_id


def test_device_issue_for_user_enforces_active_and_allow_admin_flag(world) -> None:
    engine, clock, users, _invites, _pats, _sessions, admin = world
    devices = DeviceSessionStore(engine, clock=clock)

    # allow_admin=False blocks admin scope even for an admin user.
    with pytest.raises(AdminRequiredError):
        devices.issue_for_user(
            admin,
            device_name="Admin Phone",
            platform="android",
            scopes=("api", "admin"),
            allow_admin=False,
        )

    # Default scopes succeed with allow_admin=False.
    pair = devices.issue_for_user(
        admin,
        device_name="Admin Phone",
        platform="android",
        allow_admin=False,
    )
    assert set(pair.device.scopes) == set(DEFAULT_DEVICE_SCOPES)
    assert "admin" not in pair.device.scopes

    # allow_admin=True permits admin scope when explicitly enabled.
    admin_pair = devices.issue_for_user(
        admin,
        device_name="Admin CLI",
        platform="cli",
        scopes=("api", "admin"),
        allow_admin=True,
    )
    assert "admin" in admin_pair.device.scopes

    # Disabled user is rejected with InvalidCredentials.
    member = users.create(username="disabled_user", password="a long password", role="member")
    disabled = users.update(member.user_id, active=False)
    assert disabled is not None and not disabled.active
    with pytest.raises(InvalidCredentials, match="disabled"):
        devices.issue_for_user(
            disabled,
            device_name="Blocked Phone",
            platform="android",
        )
    assert devices.list_for_user(disabled.user_id) == []


