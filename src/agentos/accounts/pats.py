"""Personal Access Token (API Key) lifecycle with granular scopes."""
from __future__ import annotations

import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Callable
from uuid import uuid4

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Engine

from agentos.api.security import AdminRequiredError, AuthorizationError
from agentos.persistence.postgres.schema import security_pats, security_revocations, security_sessions

from .clock import aware, utcnow
from .errors import AccountError, InvalidScope

PAT_PREFIX = "orin_pat_"
ALLOWED_PAT_SCOPES: frozenset[str] = frozenset(
    {
        "api",
        "pulse:read",
        "pulse:interact",
        "pulse:approve",
        "code:full",
        "admin",
    }
)
GRANULAR_SCOPES: frozenset[str] = frozenset(
    {
        "pulse:read",
        "pulse:interact",
        "pulse:approve",
        "code:full",
    }
)


def _digest(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


def validate_scopes(scopes: Sequence[str], *, allow_admin: bool = True) -> tuple[str, ...]:
    if not scopes:
        raise InvalidScope("at least one scope is required")
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in scopes:
        scope = str(raw or "").strip()
        if scope not in ALLOWED_PAT_SCOPES:
            raise InvalidScope(f"unsupported scope: {scope!r}")
        if scope == "admin" and not allow_admin:
            raise AdminRequiredError("admin scope requires an admin profile")
        if scope not in seen:
            seen.add(scope)
            cleaned.append(scope)
    if not cleaned:
        raise InvalidScope("at least one scope is required")
    return tuple(sorted(cleaned))


def effective_scopes_for(scopes: frozenset[str] | Sequence[str]) -> frozenset[str]:
    """Expand unrestricted ``api`` scopes while preserving explicit granular restrictions."""
    scope_set = frozenset(scopes)
    granular = scope_set & GRANULAR_SCOPES
    admin = frozenset({"admin"}) if "admin" in scope_set else frozenset()
    if granular:
        return granular | admin
    if "api" in scope_set:
        return GRANULAR_SCOPES | admin
    return admin


def enforce_scope_delegation(
    requested_scopes: Sequence[str] | None,
    *,
    caller_scopes: frozenset[str] | Sequence[str],
    is_admin: bool,
    default_scopes: Sequence[str] | None = None,
) -> tuple[str, ...]:
    """Ensure issued credentials never exceed the caller's effective scopes."""
    effective_caller = effective_scopes_for(caller_scopes)
    allowed_effective = effective_caller if is_admin else (effective_caller - frozenset({"admin"}))

    if requested_scopes is None:
        if default_scopes is None:
            raise AuthorizationError("scopes are required")
        valid_default = validate_scopes(
            default_scopes,
            allow_admin=(is_admin and "admin" in allowed_effective),
        )
        default_effective = effective_scopes_for(valid_default)
        if default_effective and default_effective <= allowed_effective:
            return valid_default
        intersected = tuple(sorted(s for s in default_effective if s in allowed_effective))
        if not intersected:
            raise AuthorizationError("caller scopes cannot delegate default scopes")
        return intersected

    valid_requested = validate_scopes(requested_scopes, allow_admin=True)
    if "admin" in valid_requested and (not is_admin or "admin" not in allowed_effective):
        raise AdminRequiredError("admin scope requires an admin credential")
    requested_effective = effective_scopes_for(valid_requested)
    if not requested_effective or not (requested_effective <= allowed_effective):
        raise AuthorizationError("requested scopes exceed caller permissions")
    return valid_requested


@dataclass(frozen=True, slots=True)
class PatRecord:
    credential_ref: str
    user_id: str
    name: str
    token_prefix: str
    scopes: tuple[str, ...]
    revoked: bool
    created_at: datetime
    last_used_at: datetime | None = None
    expires_at: datetime | None = None

    def public(self) -> dict[str, object]:
        return {
            "credential_ref": self.credential_ref,
            "name": self.name,
            "token_prefix": self.token_prefix,
            "scopes": list(self.scopes),
            "revoked": self.revoked,
            "created_at": self.created_at.isoformat(),
            "last_used_at": self.last_used_at.isoformat() if self.last_used_at is not None else None,
            "expires_at": self.expires_at.isoformat() if self.expires_at is not None else None,
        }


@dataclass(frozen=True, slots=True)
class PatCreated:
    pat: PatRecord
    token: str

    def public(self) -> dict[str, object]:
        payload = self.pat.public()
        payload["token"] = self.token
        return payload


def _record(row) -> PatRecord:
    raw_scopes = row["scopes"] or []
    return PatRecord(
        credential_ref=str(row["credential_ref"]),
        user_id=str(row["user_id"]),
        name=str(row.get("name") or "API Key"),
        token_prefix=str(row.get("token_prefix") or PAT_PREFIX),
        scopes=tuple(sorted(str(s) for s in raw_scopes)),
        revoked=bool(row["revoked"]),
        created_at=aware(row["created_at"]),
        last_used_at=aware(row["last_used_at"]) if row.get("last_used_at") is not None else None,
        expires_at=aware(row["expires_at"]) if row.get("expires_at") is not None else None,
    )


class PatManagementService:
    """Create, list and revoke Personal Access Tokens scoped to a single profile."""

    def __init__(self, engine: Engine, *, clock: Callable[[], datetime] = utcnow) -> None:
        self._engine = engine
        self._clock = clock

    def create(
        self,
        user_id: str,
        *,
        name: str,
        scopes: Sequence[str],
        expires_at: datetime | None = None,
        expires_in_days: int | None = None,
        is_admin: bool = False,
        caller_scopes: frozenset[str] | Sequence[str] | None = None,
    ) -> PatCreated:
        clean_name = str(name or "").strip()[:128]
        if not clean_name:
            raise AccountError("token name is required")
        if caller_scopes is not None:
            valid_scopes = enforce_scope_delegation(
                scopes,
                caller_scopes=caller_scopes,
                is_admin=is_admin,
            )
        else:
            valid_scopes = validate_scopes(scopes, allow_admin=is_admin)
        now = self._clock()
        resolved_expires: datetime | None = None
        if expires_at is not None:
            resolved_expires = aware(expires_at)
            if resolved_expires <= now:
                raise AccountError("expires_at must be in the future")
        elif expires_in_days is not None:
            if expires_in_days < 1 or expires_in_days > 3650:
                raise AccountError("expires_in_days must be between 1 and 3650")
            resolved_expires = now + timedelta(days=int(expires_in_days))

        credential_ref = f"pat_{uuid4().hex}"
        token = f"{PAT_PREFIX}{secrets.token_urlsafe(32)}"
        token_prefix = f"{token[:14]}..."

        with self._engine.begin() as connection:
            connection.execute(
                insert(security_pats).values(
                    credential_ref=credential_ref,
                    user_id=user_id,
                    token_digest=_digest(token),
                    scopes=list(valid_scopes),
                    revoked=False,
                    created_at=now,
                    name=clean_name,
                    token_prefix=token_prefix,
                    last_used_at=None,
                    expires_at=resolved_expires,
                )
            )
            row = connection.execute(
                select(security_pats).where(security_pats.c.credential_ref == credential_ref)
            ).mappings().first()
        assert row is not None
        return PatCreated(pat=_record(row), token=token)

    def list_for_user(self, user_id: str, *, include_revoked: bool = False) -> list[PatRecord]:
        condition = security_pats.c.user_id == user_id
        if not include_revoked:
            condition = condition & security_pats.c.revoked.is_(False)
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(security_pats).where(condition).order_by(security_pats.c.created_at.desc())
            ).mappings().all()
        return [_record(row) for row in rows]

    def revoke(self, user_id: str, credential_ref: str) -> bool:
        with self._engine.begin() as connection:
            result = connection.execute(
                update(security_pats)
                .where(
                    security_pats.c.user_id == user_id,
                    security_pats.c.credential_ref == credential_ref,
                    security_pats.c.revoked.is_(False),
                )
                .values(revoked=True)
            )
            if result.rowcount != 1:
                return False
            connection.execute(
                update(security_sessions)
                .where(security_sessions.c.credential_ref == credential_ref)
                .values(revoked=True)
            )
            existing = connection.execute(
                select(security_revocations.c.epoch).where(
                    security_revocations.c.credential_ref == credential_ref
                )
            ).scalar_one_or_none()
            if existing is None:
                connection.execute(
                    insert(security_revocations).values(credential_ref=credential_ref, epoch=1)
                )
            else:
                connection.execute(
                    update(security_revocations)
                    .where(security_revocations.c.credential_ref == credential_ref)
                    .values(epoch=int(existing) + 1)
                )
        return True


__all__ = [
    "ALLOWED_PAT_SCOPES",
    "GRANULAR_SCOPES",
    "PAT_PREFIX",
    "PatCreated",
    "PatManagementService",
    "PatRecord",
    "effective_scopes_for",
    "enforce_scope_delegation",
    "validate_scopes",
]
