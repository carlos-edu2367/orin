"""Unified server-mode authentication & granular scope authorization.

Supports four credential mechanisms on top of the durable security adapter:
1. Browser session cookies (``agentos_session`` + CSRF + Origin check), 30-day sliding TTL.
2. Mobile/client device access tokens (``orin_dev_...``) backed by ``security_devices``.
3. Personal Access Tokens (``orin_pat_...`` / legacy PATs) backed by ``security_pats``.
4. Ephemeral single-use 30-second stream tickets (``orin_st_...``) for SSE and WebSockets.

On every authenticated request (including PATs and Device tokens — fixing B3), the live
``users`` table is checked for ``active=True`` and ``must_change_password=False`` (except
session cookies in ``password_change`` mode), and ``"admin"`` is never granted when the
user is no longer an active admin.
"""
from __future__ import annotations

import hmac
import secrets
from datetime import datetime, timedelta
from hashlib import sha256
from hmac import compare_digest
from typing import Callable

from sqlalchemy import select, update
from sqlalchemy.engine import Engine

from agentos.api.security import (
    AdminRequiredError,
    AuthenticatedPrincipal,
    AuthenticationError,
    AuthorizationError,
    PasswordChangeRequiredError,
)
from agentos.persistence.postgres.schema import security_devices, security_pats, security_sessions
from agentos.persistence.postgres.security import PostgresSecurityService

from .clock import aware, utcnow
from .devices import DEVICE_ACCESS_PREFIX, DeviceSessionStore
from .errors import InvalidStreamTicket
from .pats import effective_scopes_for, enforce_scope_delegation
from .store import UserRecord, UserStore
from .stream_tickets import StreamTicketStore

SESSION_COOKIE = "agentos_session"
SESSION_TTL = timedelta(days=30)
TOUCH_INTERVAL = timedelta(minutes=5)

# Scope matrix (Section 4.1 of Onda 1 plan & W2-D4 of Onda 2 plan):
#
# Action/purpose -> acceptable granular scopes (effective_scopes must intersect):
# - ``admin.*`` (or purpose ``admin.*``) -> ``{"admin"}`` (raises AdminRequiredError)
# - ``conversation.send`` with purpose in ``{"pulse.interact", "friend.send", "friend.delivery"}``
#   -> ``{"pulse:interact", "code:full"}`` (MUST precede ``purp.startswith("pulse.interact")``!)
# - ``pulse.approve*`` / ``pulse.autonomy.elevate*`` / ``pulse.*.approve``
#   -> ``{"pulse:approve"}``
# - ``pulse.interact*`` / ``pulse.write`` / ``pulse.create`` / ``pulse.delete``
#   / ``pulse.reject`` / ``pulse.snooze`` / ``pulse.cancel`` / ``pulse.feedback``
#   / ``pulse.goal.*`` / ``pulse.message*`` / ``pulse.send*`` / ``pulse.voice*`` / ``pulse.chat*``
#   -> ``{"pulse:interact"}``
# - ``friend.interact`` -> ``{"pulse:interact", "code:full"}``
# - ``purpose == "conversation.live_voice"`` or ``"ws.live_voice"``
#   -> ``{"pulse:interact", "code:full"}``
# - ``pulse.read*`` / ``pulse.list`` / ``pulse.get`` / ``pulse.feed`` / ``pulse.status``
#   -> ``{"pulse:read"}``
# - Shared read actions (``events.read``, ``conversation.read``, ``conversation.list``,
#   ``conversations.list``, ``activity.read``, ``profile.read``, ``auth.read``,
#   ``memory.list``, ``memory.read``, ``quota.read``, ``friend.read``)
#   -> ``{"pulse:read", "code:full"}``
# - Self-profile preferences write (``auth.preferences.write``)
#   -> ``{"pulse:interact", "code:full"}``
# - Everything else (``execution.*``, ``files.*``, ``conversation.create/send/write/delete``,
#   ``project.*``, ``mcp.*``, ``plugins.*``, ``skills.*``, ``pipelines.*``, ``browser.*``,
#   ``schedule.*``, ``settings.*``, ``provider.*``, ``code.*``, etc.)
#   -> ``{"code:full"}``
#
# Compatibility rule:
# A principal holding ``"api"`` with NO granular scope specified (e.g. web session cookies
# ``{"api"}`` / ``{"api", "admin"}`` or legacy PATs ``{"api"}``) expands to full non-admin
# granular scopes (``pulse:read``, ``pulse:interact``, ``pulse:approve``, ``code:full``),
# plus ``"admin"`` if present. When ANY granular scope is present (e.g. a mobile device with
# ``{"api", "pulse:read", "pulse:interact", "pulse:approve"}`` or a PAT with ``{"pulse:read"}``),
# ONLY the explicitly listed granular scopes (plus ``"admin"`` if present) apply.

_SHARED_READ_ACTIONS: frozenset[str] = frozenset(
    {
        "events.read",
        "events.stream",
        "events.global",
        "conversation.read",
        "conversation.list",
        "conversations.list",
        "activity.read",
        "profile.read",
        "auth.read",
        "auth.me",
        "memory.list",
        "memory.read",
        "quota.read",
        "friend.read",
        "mobile.notifications.read",
    }
)

_PULSE_READ_ACTIONS: frozenset[str] = frozenset(
    {
        "pulse.read",
        "pulse.list",
        "pulse.get",
        "pulse.feed",
        "pulse.status",
        "pulse.events",
    }
)

_PULSE_INTERACT_ACTIONS: frozenset[str] = frozenset(
    {
        "pulse.interact",
        "pulse.write",
        "pulse.create",
        "pulse.delete",
        "pulse.reject",
        "pulse.snooze",
        "pulse.cancel",
        "pulse.feedback",
        "pulse.message",
        "pulse.send",
        "pulse.voice",
        "pulse.chat",
    }
)


def required_scopes_for(action: str, purpose: str = "") -> frozenset[str]:
    """Map an authorization ``(action, purpose)`` pair to the set of acceptable scopes."""
    act = str(action or "").strip().lower()
    purp = str(purpose or "").strip().lower()

    if act.startswith("admin.") or purp.startswith("admin."):
        return frozenset({"admin"})

    # W2-D4: MUST precede the ``purp.startswith("pulse.interact")`` check below so that
    # both ``pulse:interact`` credentials and ``code:full`` PATs can message Pulse/Friend chats
    # and upload files for Pulse conversations without requiring ``code:full``.
    if act == "conversation.send" and purp in {"pulse.interact", "friend.send", "friend.delivery", "conversation.upload"}:
        return frozenset({"pulse:interact", "code:full"})

    if (
        act.startswith("pulse.approve")
        or purp.startswith("pulse.approve")
        or act == "pulse.autonomy.elevate"
        or purp == "pulse.autonomy.elevate"
        or (act.startswith("pulse.") and "approve" in act)
    ):
        return frozenset({"pulse:approve"})

    if (
        act in _PULSE_INTERACT_ACTIONS
        or act.startswith("pulse.interact")
        or act.startswith("pulse.goal.")
        or act.startswith("pulse.message")
        or act.startswith("pulse.voice")
        or purp.startswith("pulse.interact")
    ):
        return frozenset({"pulse:interact"})

    if act == "friend.interact":
        return frozenset({"pulse:interact", "code:full"})

    if purp in {"conversation.live_voice", "ws.live_voice"}:
        return frozenset({"pulse:interact", "code:full"})

    if act in _PULSE_READ_ACTIONS or act.startswith("pulse.read"):
        return frozenset({"pulse:read"})

    if act == "discord.read":
        return frozenset({"pulse:read", "code:full"})

    if act in {"discord.write", "mobile.push.write", "presence.write"}:
        return frozenset({"pulse:interact", "code:full"})

    if act == "auth.stream_ticket":
        if purp in {"sse.global", "sse.stream", "sse.mobile"}:
            return frozenset({"pulse:read", "pulse:interact", "code:full"})
        if purp == "ws.live_voice":
            return frozenset({"pulse:interact", "code:full"})
        if purp in {"ws.browser", "ws.orin_pc"}:
            return frozenset({"code:full"})
        return frozenset({"code:full"})

    if act == "auth.preferences.read":
        return frozenset({"pulse:read", "pulse:interact", "code:full"})

    if act == "auth.preferences.write":
        return frozenset({"pulse:interact", "code:full"})

    if act in _SHARED_READ_ACTIONS:
        return frozenset({"pulse:read", "code:full"})

    return frozenset({"code:full"})


def derive_csrf_secret(encryption_key: str) -> bytes:
    return sha256(b"orin-session-csrf:" + encryption_key.encode("utf-8")).digest()


def revoke_user_sessions(engine: Engine, user_id: str, *, keep_session_id: str | None = None) -> None:
    condition = security_sessions.c.user_id == user_id
    if keep_session_id is not None:
        condition = condition & (security_sessions.c.session_id != keep_session_id)
    with engine.begin() as connection:
        connection.execute(update(security_sessions).where(condition).values(revoked=True))


class SessionSecurityService(PostgresSecurityService):
    requires_loopback_client = False

    def __init__(
        self,
        engine: Engine,
        *,
        users: UserStore,
        public_origin: str,
        csrf_secret: bytes,
        public_origin_provider: Callable[[], str | None] | None = None,
        clock: Callable[[], datetime] = utcnow,
        maximum_requests: int = 120,
        devices: DeviceSessionStore | None = None,
        stream_tickets: StreamTicketStore | None = None,
    ) -> None:
        super().__init__(engine, maximum_requests=maximum_requests)
        self._users = users
        self.public_origin = public_origin
        self._public_origin_provider = public_origin_provider
        self._csrf_secret = csrf_secret
        self._clock = clock
        self._devices = devices or DeviceSessionStore(engine, clock=clock)
        self._stream_tickets = stream_tickets or StreamTicketStore(engine, clock=clock)

    def csrf_for(self, session_id: str) -> str:
        return hmac.new(self._csrf_secret, session_id.encode("utf-8"), sha256).hexdigest()

    def open_session(self, user: UserRecord) -> tuple[str, str]:
        from sqlalchemy import insert

        session_id = secrets.token_urlsafe(32)
        csrf = self.csrf_for(session_id)
        now = self._clock()
        with self._engine.begin() as connection:
            connection.execute(
                insert(security_sessions).values(
                    session_id=session_id,
                    user_id=user.user_id,
                    credential_ref=f"session:{session_id}",
                    csrf_digest=self._digest(csrf),
                    scopes=["api"],
                    revoked=False,
                    created_at=now,
                    expires_at=now + SESSION_TTL,
                    last_seen_at=now,
                )
            )
        return session_id, csrf

    def close_session(self, session_id: str) -> None:
        with self._engine.begin() as connection:
            connection.execute(
                update(security_sessions)
                .where(security_sessions.c.session_id == session_id)
                .values(revoked=True)
            )

    def revoke_user(self, user_id: str, *, keep_session_id: str | None = None) -> None:
        revoke_user_sessions(self._engine, user_id, keep_session_id=keep_session_id)

    @staticmethod
    def _intersect_role_scopes(raw_scopes, user: UserRecord) -> frozenset[str]:
        return frozenset(
            str(scope) for scope in (raw_scopes or []) if str(scope) != "admin" or user.is_admin
        )

    def _authenticate_device_token(self, bearer_token: str) -> AuthenticatedPrincipal | None:
        device = self._devices.authenticate_access_token(bearer_token)
        if device is None:
            if bearer_token.startswith(DEVICE_ACCESS_PREFIX):
                raise AuthenticationError("credential is invalid")
            return None
        user = self._users.get(device.user_id)
        if user is None or not user.active or user.must_change_password:
            raise AuthenticationError("credential is invalid")
        scopes = self._intersect_role_scopes(device.scopes, user)
        return AuthenticatedPrincipal(
            user.user_id,
            f"device:{device.device_id}",
            scopes,
            "device",
            False,
            device_id=device.device_id,
        )

    def _authenticate_pat(self, bearer_token: str) -> AuthenticatedPrincipal:
        now = self._clock()
        with self._engine.connect() as connection:
            row = connection.execute(
                select(security_pats).where(security_pats.c.token_digest == self._digest(bearer_token))
            ).mappings().first()
        if row is None or bool(row["revoked"]):
            raise AuthenticationError("credential is invalid")
        expires_at = row.get("expires_at")
        if expires_at is not None and aware(expires_at) <= now:
            raise AuthenticationError("credential is invalid")
        user = self._users.get(str(row["user_id"]))
        if user is None or not user.active or user.must_change_password:
            raise AuthenticationError("credential is invalid")
        last_used = aware(row["last_used_at"]) if row.get("last_used_at") is not None else None
        if last_used is None or now - last_used >= TOUCH_INTERVAL:
            with self._engine.begin() as connection:
                connection.execute(
                    update(security_pats)
                    .where(security_pats.c.credential_ref == row["credential_ref"])
                    .values(last_used_at=now)
                )
        scopes = self._intersect_role_scopes(row["scopes"], user)
        return AuthenticatedPrincipal(
            user.user_id,
            str(row["credential_ref"]),
            scopes,
            "pat",
            False,
        )

    def authenticate(self, *, bearer_token: str | None, session_id: str | None) -> AuthenticatedPrincipal:
        if bearer_token:
            device_principal = self._authenticate_device_token(bearer_token)
            if device_principal is not None:
                return device_principal
            return self._authenticate_pat(bearer_token)
        if not session_id:
            raise AuthenticationError("credential is required")
        now = self._clock()
        with self._engine.connect() as connection:
            row = connection.execute(
                select(security_sessions).where(security_sessions.c.session_id == session_id)
            ).mappings().first()
        if row is None or row["revoked"] or row["expires_at"] is None or aware(row["expires_at"]) <= now:
            raise AuthenticationError("session is invalid")
        user = self._users.get(str(row["user_id"]))
        if user is None or not user.active:
            raise AuthenticationError("session is invalid")
        last_seen = aware(row["last_seen_at"]) if row["last_seen_at"] is not None else None
        if last_seen is None or now - last_seen >= TOUCH_INTERVAL:
            with self._engine.begin() as connection:
                connection.execute(
                    update(security_sessions)
                    .where(security_sessions.c.session_id == session_id)
                    .values(last_seen_at=now, expires_at=now + SESSION_TTL)
                )
        if user.must_change_password:
            scopes = frozenset({"password_change"})
        else:
            scopes = frozenset({"api", "admin"} if user.is_admin else {"api"})
        return AuthenticatedPrincipal(
            user.user_id,
            str(row["credential_ref"]),
            scopes,
            "session",
            False,
            session_id=session_id,
        )

    def _is_underlying_credential_active(self, user_id: str, cred_ref: str) -> bool:
        now = self._clock()
        with self._engine.connect() as connection:
            if cred_ref.startswith("session:"):
                sid = cred_ref[len("session:") :]
                row = connection.execute(
                    select(
                        security_sessions.c.user_id,
                        security_sessions.c.revoked,
                        security_sessions.c.expires_at,
                    ).where(security_sessions.c.session_id == sid)
                ).mappings().first()
                if row is None or str(row["user_id"]) != user_id or bool(row["revoked"]):
                    return False
                if row["expires_at"] is None or aware(row["expires_at"]) <= now:
                    return False
                return True
            if cred_ref.startswith("device:"):
                did = cred_ref[len("device:") :]
                row = connection.execute(
                    select(
                        security_devices.c.user_id,
                        security_devices.c.revoked,
                        security_devices.c.access_expires_at,
                        security_devices.c.refresh_expires_at,
                    ).where(security_devices.c.device_id == did)
                ).mappings().first()
                if row is None or str(row["user_id"]) != user_id or bool(row["revoked"]):
                    return False
                if row["access_expires_at"] is not None and aware(row["access_expires_at"]) <= now:
                    return False
                if row["refresh_expires_at"] is not None and aware(row["refresh_expires_at"]) <= now:
                    return False
                return True
            pat_row = connection.execute(
                select(
                    security_pats.c.user_id,
                    security_pats.c.revoked,
                    security_pats.c.expires_at,
                ).where(security_pats.c.credential_ref == cred_ref)
            ).mappings().first()
            if pat_row is None or str(pat_row["user_id"]) != user_id or bool(pat_row["revoked"]):
                return False
            if pat_row["expires_at"] is not None and aware(pat_row["expires_at"]) <= now:
                return False
            return True

    def is_credential_active(self, principal: AuthenticatedPrincipal) -> bool:
        if principal.revoked:
            return False
        user = self._users.get(principal.user_id)
        if user is None or not user.active or user.must_change_password:
            return False
        return self._is_underlying_credential_active(user.user_id, principal.credential_ref)

    def authenticate_stream_ticket(self, ticket: str, *, expected_purpose: str) -> AuthenticatedPrincipal:
        try:
            consumed = self._stream_tickets.consume(ticket, expected_purpose=expected_purpose)
        except InvalidStreamTicket as exc:
            raise AuthenticationError("stream ticket is invalid") from exc

        user = self._users.get(consumed.user_id)
        if user is None or not user.active or user.must_change_password:
            raise AuthenticationError("stream ticket is invalid")

        # Verify the underlying credential was not revoked or expired after the ticket was issued.
        cred_ref = consumed.credential_ref
        if not self._is_underlying_credential_active(user.user_id, cred_ref):
            raise AuthenticationError("stream ticket is invalid")

        scopes = self._intersect_role_scopes(consumed.scopes, user)
        return AuthenticatedPrincipal(
            user.user_id,
            cred_ref,
            scopes,
            "stream_ticket",
            False,
        )

    def validate_csrf(self, principal: AuthenticatedPrincipal, token: str | None, origin: str | None) -> None:
        if principal.credential_kind != "session":
            return
        expected_origin = (
            (self._public_origin_provider() or "").rstrip("/")
            if self._public_origin_provider is not None
            else self.public_origin
        )
        if not expected_origin or origin != expected_origin or not token or not compare_digest(token, self.csrf_for(principal.session_id or "")):
            raise AuthorizationError("csrf validation failed")

    def authorize(
        self,
        principal: AuthenticatedPrincipal,
        *,
        action: str,
        resource_id: str | None,
        purpose: str,
    ) -> None:
        if "password_change" in principal.scopes and "api" not in principal.scopes:
            raise PasswordChangeRequiredError("password change required")
        if principal.revoked or not purpose.strip():
            raise AuthorizationError("action is not authorized")
        required = required_scopes_for(action, purpose)
        effective = effective_scopes_for(principal.scopes)
        if required == frozenset({"admin"}):
            if "admin" not in effective:
                raise AdminRequiredError("admin required")
            return
        if not (effective & required):
            raise AuthorizationError(f"action '{action}' requires one of {sorted(required)}")


__all__ = [
    "SESSION_COOKIE",
    "SESSION_TTL",
    "SessionSecurityService",
    "TOUCH_INTERVAL",
    "derive_csrf_secret",
    "effective_scopes_for",
    "enforce_scope_delegation",
    "required_scopes_for",
    "revoke_user_sessions",
]
