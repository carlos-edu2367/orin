"""Magic invite links and QR payloads for one-step profile onboarding."""
from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from typing import Any, Callable
from urllib.parse import quote
from uuid import uuid4

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Connection, Engine

from agentos.persistence.postgres.schema import security_invite_acceptances, security_invites

from .clock import aware, utcnow
from .errors import AccountError, InviteNotFound, InviteUnavailable
from .passwords import validate_password
from .store import (
    DEFAULT_EXPERIENCE_MODE,
    DEFAULT_PREFERRED_LANGUAGE,
    DEFAULT_UI_LOCALE,
    ROLES,
    UserRecord,
    UserStore,
    normalize_username,
)

INVITE_TOKEN_PREFIX = "orin_inv_"
DEFAULT_INVITE_TTL = timedelta(days=7)


def _digest(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class InviteRecord:
    invite_id: str
    created_by_user_id: str
    suggested_display_name: str | None
    role: str
    default_ui_locale: str
    default_preferred_language: str
    use_shared_ai_pool: bool
    daily_budget_usd: float | None
    max_uses: int
    uses_count: int
    expires_at: datetime
    revoked: bool
    accepted_user_id: str | None
    created_at: datetime

    @property
    def remaining_uses(self) -> int:
        return max(0, self.max_uses - self.uses_count)

    def admin_public(self) -> dict[str, object]:
        return {
            "invite_id": self.invite_id,
            "created_by_user_id": self.created_by_user_id,
            "suggested_display_name": self.suggested_display_name,
            "role": self.role,
            "default_ui_locale": self.default_ui_locale,
            "default_preferred_language": self.default_preferred_language,
            "use_shared_ai_pool": self.use_shared_ai_pool,
            "daily_budget_usd": self.daily_budget_usd,
            "max_uses": self.max_uses,
            "uses_count": self.uses_count,
            "remaining_uses": self.remaining_uses,
            "expires_at": self.expires_at.isoformat(),
            "revoked": self.revoked,
            "accepted_user_id": self.accepted_user_id,
            "created_at": self.created_at.isoformat(),
        }

    def public_preview(self, *, server_url: str | None = None) -> dict[str, object]:
        payload: dict[str, object] = {
            "invite_id": self.invite_id,
            "suggested_display_name": self.suggested_display_name,
            "role": self.role,
            "default_ui_locale": self.default_ui_locale,
            "default_preferred_language": self.default_preferred_language,
            "use_shared_ai_pool": self.use_shared_ai_pool,
            "remaining_uses": self.remaining_uses,
            "expires_at": self.expires_at.isoformat(),
        }
        if server_url:
            payload["server_url"] = server_url.rstrip("/")
        return payload


@dataclass(frozen=True, slots=True)
class InviteCreated:
    invite: InviteRecord
    token: str
    invite_url: str | None = None
    qr_payload: str | None = None

    def public(self) -> dict[str, object]:
        return {
            "invite": self.invite.admin_public(),
            "token": self.token,
            "invite_url": self.invite_url,
            "qr_payload": self.qr_payload,
        }


def _record(row) -> InviteRecord:
    budget_raw = row.get("daily_budget_usd")
    return InviteRecord(
        invite_id=str(row["invite_id"]),
        created_by_user_id=str(row["created_by_user_id"]),
        suggested_display_name=str(row["suggested_display_name"]) if row.get("suggested_display_name") else None,
        role=str(row["role"]),
        default_ui_locale=str(row.get("default_ui_locale") or DEFAULT_UI_LOCALE),
        default_preferred_language=str(row.get("default_preferred_language") or DEFAULT_PREFERRED_LANGUAGE),
        use_shared_ai_pool=bool(row["use_shared_ai_pool"]),
        daily_budget_usd=float(budget_raw) if budget_raw is not None else None,
        max_uses=int(row["max_uses"]),
        uses_count=int(row["uses_count"]),
        expires_at=aware(row["expires_at"]),
        revoked=bool(row["revoked"]),
        accepted_user_id=str(row["accepted_user_id"]) if row.get("accepted_user_id") else None,
        created_at=aware(row["created_at"]),
    )


class InviteStore:
    """Durable store for magic onboarding invites with atomic max_uses consumption."""

    def __init__(self, engine: Engine, *, clock: Callable[[], datetime] = utcnow) -> None:
        self._engine = engine
        self._clock = clock

    def create(
        self,
        *,
        created_by_user_id: str,
        suggested_display_name: str | None = None,
        role: str = "member",
        default_ui_locale: str = DEFAULT_UI_LOCALE,
        default_preferred_language: str = DEFAULT_PREFERRED_LANGUAGE,
        use_shared_ai_pool: bool = True,
        daily_budget_usd: float | Decimal | None = None,
        max_uses: int = 1,
        expires_in_hours: int | None = None,
        expires_at: datetime | None = None,
        server_url: str | None = None,
    ) -> InviteCreated:
        if role not in ROLES:
            raise AccountError("role must be admin or member")
        if max_uses < 1 or max_uses > 1000:
            raise AccountError("max_uses must be between 1 and 1000")
        if daily_budget_usd is not None and Decimal(str(daily_budget_usd)) < 0:
            raise AccountError("daily_budget_usd must be non-negative")

        now = self._clock()
        if expires_at is not None:
            resolved_expires = aware(expires_at)
            if resolved_expires <= now:
                raise AccountError("expires_at must be in the future")
        elif expires_in_hours is not None:
            if expires_in_hours < 1 or expires_in_hours > 24 * 365:
                raise AccountError("expires_in_hours must be between 1 and 8760")
            resolved_expires = now + timedelta(hours=int(expires_in_hours))
        else:
            resolved_expires = now + DEFAULT_INVITE_TTL

        invite_id = f"inv_{uuid4().hex}"
        token = f"{INVITE_TOKEN_PREFIX}{secrets.token_urlsafe(24)}"
        clean_name = (suggested_display_name or "").strip()[:128] or None
        clean_locale = (default_ui_locale or DEFAULT_UI_LOCALE).strip()[:16] or DEFAULT_UI_LOCALE
        clean_lang = (default_preferred_language or DEFAULT_PREFERRED_LANGUAGE).strip()[:32] or DEFAULT_PREFERRED_LANGUAGE
        budget_value = Decimal(str(daily_budget_usd)) if daily_budget_usd is not None else None

        with self._engine.begin() as connection:
            connection.execute(
                insert(security_invites).values(
                    invite_id=invite_id,
                    created_by_user_id=created_by_user_id,
                    token_digest=_digest(token),
                    suggested_display_name=clean_name,
                    role=role,
                    default_ui_locale=clean_locale,
                    default_preferred_language=clean_lang,
                    use_shared_ai_pool=bool(use_shared_ai_pool),
                    daily_budget_usd=budget_value,
                    max_uses=int(max_uses),
                    uses_count=0,
                    expires_at=resolved_expires,
                    revoked=False,
                    accepted_user_id=None,
                    created_at=now,
                )
            )
            row = connection.execute(
                select(security_invites).where(security_invites.c.invite_id == invite_id)
            ).mappings().first()
        assert row is not None

        clean_server = (server_url or "").strip().rstrip("/") or None
        invite_url = f"{clean_server}/invite/{token}" if clean_server else None
        qr_payload = (
            f"orin://invite?server={quote(clean_server, safe=':/.-_')}&token={quote(token, safe='-_')}"
            if clean_server
            else None
        )
        return InviteCreated(
            invite=_record(row),
            token=token,
            invite_url=invite_url,
            qr_payload=qr_payload,
        )

    def inspect_public(self, token: str, *, server_url: str | None = None) -> dict[str, object]:
        clean_token = str(token or "").strip()
        if not clean_token:
            raise InviteNotFound("invite not found")
        now = self._clock()
        with self._engine.connect() as connection:
            row = connection.execute(
                select(security_invites).where(security_invites.c.token_digest == _digest(clean_token))
            ).mappings().first()
        if row is None:
            raise InviteNotFound("invite not found")
        record = _record(row)
        if record.revoked or record.expires_at <= now or record.uses_count >= record.max_uses:
            raise InviteUnavailable("invite is expired, revoked, or already used")
        return record.public_preview(server_url=server_url)

    def accept(
        self,
        token: str,
        *,
        username: str,
        password: str,
        users: UserStore,
        display_name: str | None = None,
        preferred_language: str | None = None,
        ui_locale: str | None = None,
        experience_mode: str = DEFAULT_EXPERIENCE_MODE,
        on_user_created: Callable[[Connection, UserRecord, InviteRecord], Any] | None = None,
    ) -> tuple[UserRecord, InviteRecord]:
        clean_token = str(token or "").strip()
        if not clean_token:
            raise InviteNotFound("invite not found")
        # Validate credentials before claiming a use so typos do not consume the invite.
        normalize_username(username)
        validate_password(password)
        now = self._clock()
        digest = _digest(clean_token)

        with self._engine.begin() as connection:
            claimed = connection.execute(
                update(security_invites)
                .where(
                    security_invites.c.token_digest == digest,
                    security_invites.c.revoked.is_(False),
                    security_invites.c.expires_at > now,
                    security_invites.c.uses_count < security_invites.c.max_uses,
                )
                .values(uses_count=security_invites.c.uses_count + 1)
            )
            if claimed.rowcount != 1:
                exists = connection.execute(
                    select(security_invites.c.invite_id).where(security_invites.c.token_digest == digest)
                ).scalar_one_or_none()
                if exists is None:
                    raise InviteNotFound("invite not found")
                raise InviteUnavailable("invite is expired, revoked, or already used")

            row = connection.execute(
                select(security_invites).where(security_invites.c.token_digest == digest)
            ).mappings().first()
            assert row is not None
            invite = _record(row)

            resolved_display = (display_name or "").strip() or invite.suggested_display_name
            resolved_locale = (ui_locale or "").strip() or invite.default_ui_locale
            resolved_lang = (preferred_language or "").strip() or invite.default_preferred_language

            created_user = users.create_in_connection(
                connection,
                username=username,
                password=password,
                role=invite.role,
                must_change_password=False,
                display_name=resolved_display,
                ui_locale=resolved_locale,
                preferred_language=resolved_lang,
                experience_mode=experience_mode,
            )
            connection.execute(
                insert(security_invite_acceptances).values(
                    invite_id=invite.invite_id,
                    user_id=created_user.user_id,
                    use_shared_ai_pool=invite.use_shared_ai_pool,
                    daily_budget_usd=row["daily_budget_usd"],
                    accepted_at=now,
                )
            )
            connection.execute(
                update(security_invites)
                .where(security_invites.c.invite_id == invite.invite_id)
                .values(accepted_user_id=created_user.user_id)
            )
            updated_row = connection.execute(
                select(security_invites).where(security_invites.c.invite_id == invite.invite_id)
            ).mappings().first()
            assert updated_row is not None
            updated_invite = _record(updated_row)
            if on_user_created is not None:
                on_user_created(connection, created_user, updated_invite)
            return created_user, updated_invite

    def list_all(self) -> list[InviteRecord]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(security_invites).order_by(security_invites.c.created_at.desc())
            ).mappings().all()
        return [_record(row) for row in rows]

    def revoke(self, invite_id: str) -> bool:
        with self._engine.begin() as connection:
            result = connection.execute(
                update(security_invites)
                .where(
                    security_invites.c.invite_id == invite_id,
                    security_invites.c.revoked.is_(False),
                )
                .values(revoked=True)
            )
        return result.rowcount == 1


__all__ = [
    "DEFAULT_INVITE_TTL",
    "INVITE_TOKEN_PREFIX",
    "InviteCreated",
    "InviteRecord",
    "InviteStore",
]
