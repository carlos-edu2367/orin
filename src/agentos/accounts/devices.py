"""Mobile and client device sessions, ephemeral QR pairing codes, and refresh rotation with replay detection."""
from __future__ import annotations

import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Callable
from urllib.parse import quote
from uuid import uuid4

from sqlalchemy import insert, or_, select, update
from sqlalchemy.engine import Engine

from agentos.persistence.postgres.schema import security_devices, security_pairing_codes
from agentos.persistence.provider_secrets import ProviderSecretCipher

from .clock import aware, utcnow
from .errors import AccountError, InvalidCredentials
from .passwords import burn_password_check, verify_password
from .pats import enforce_scope_delegation, validate_scopes
from .store import UserStore

PAIRING_CODE_TTL = timedelta(seconds=120)
ACCESS_TOKEN_TTL = timedelta(minutes=15)
REFRESH_TOKEN_TTL = timedelta(days=90)
DEVICE_TOUCH_INTERVAL = timedelta(minutes=5)
DEVICE_ACCESS_PREFIX = "orin_dev_"
DEVICE_REFRESH_PREFIX = "orin_ref_"
DEFAULT_DEVICE_SCOPES: tuple[str, ...] = ("api", "pulse:read", "pulse:interact", "pulse:approve")
VALID_PLATFORMS: frozenset[str] = frozenset({"android", "ios", "desktop", "cli"})


def _digest(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


def _clean_platform(raw: str) -> str:
    platform = str(raw or "").strip().lower()
    if platform not in VALID_PLATFORMS:
        raise AccountError("platform must be one of: android, ios, desktop, cli")
    return platform


def _clean_device_name(raw: str) -> str:
    name = str(raw or "").strip()[:128]
    if not name:
        raise AccountError("device_name is required")
    return name


def _format_qr_payload(server_url: str, code: str) -> str:
    clean_server = str(server_url or "").strip().rstrip("/")
    encoded_server = quote(clean_server, safe=":/.-_")
    encoded_code = quote(code, safe="-_")
    return f"orin://pair?server={encoded_server}&code={encoded_code}"


@dataclass(frozen=True, slots=True)
class PairingCodeIssued:
    pairing_id: str
    pairing_code: str
    expires_at: datetime
    scopes: tuple[str, ...]
    qr_payload: str

    def public(self) -> dict[str, object]:
        return {
            "pairing_id": self.pairing_id,
            "pairing_code": self.pairing_code,
            "expires_at": self.expires_at.isoformat(),
            "scopes": list(self.scopes),
            "qr_payload": self.qr_payload,
        }


@dataclass(frozen=True, slots=True)
class DeviceRecord:
    device_id: str
    user_id: str
    device_name: str
    platform: str
    scopes: tuple[str, ...]
    has_public_key: bool
    has_push_token: bool
    last_ip: str | None
    last_seen_at: datetime
    revoked: bool
    created_at: datetime
    access_expires_at: datetime
    refresh_expires_at: datetime

    def public(self) -> dict[str, object]:
        return {
            "device_id": self.device_id,
            "device_name": self.device_name,
            "platform": self.platform,
            "scopes": list(self.scopes),
            "has_public_key": self.has_public_key,
            "has_push_token": self.has_push_token,
            "last_ip": self.last_ip,
            "last_seen_at": self.last_seen_at.isoformat(),
            "revoked": self.revoked,
            "created_at": self.created_at.isoformat(),
            "access_expires_at": self.access_expires_at.isoformat(),
            "refresh_expires_at": self.refresh_expires_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class DeviceTokenPair:
    device: DeviceRecord
    access_token: str
    refresh_token: str
    access_expires_at: datetime
    refresh_expires_at: datetime

    def public(self) -> dict[str, object]:
        return {
            "device": self.device.public(),
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "token_type": "Bearer",
            "access_expires_at": self.access_expires_at.isoformat(),
            "refresh_expires_at": self.refresh_expires_at.isoformat(),
        }


def _record(row) -> DeviceRecord:
    return DeviceRecord(
        device_id=str(row["device_id"]),
        user_id=str(row["user_id"]),
        device_name=str(row["device_name"]),
        platform=str(row["platform"]),
        scopes=tuple(sorted(str(s) for s in (row["scopes"] or []))),
        has_public_key=bool(row.get("public_key_pem")),
        has_push_token=bool(row.get("push_token_ciphertext")),
        last_ip=str(row["last_ip"]) if row.get("last_ip") else None,
        last_seen_at=aware(row["last_seen_at"]),
        revoked=bool(row["revoked"]),
        created_at=aware(row["created_at"]),
        access_expires_at=aware(row["access_expires_at"]),
        refresh_expires_at=aware(row["refresh_expires_at"]),
    )


class DeviceSessionStore:
    """Durable store for QR pairing codes and rotating mobile/client device sessions."""

    def __init__(
        self,
        engine: Engine,
        *,
        cipher: ProviderSecretCipher | None = None,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._engine = engine
        self._cipher = cipher
        self._clock = clock

    def _encrypt_push_token(self, user_id: str, push_token: str | None) -> str | None:
        clean = str(push_token or "").strip()
        if not clean:
            return None
        cipher = self._cipher or ProviderSecretCipher()
        return cipher.for_user(user_id).encrypt(clean)

    def create_pairing_code(
        self,
        user_id: str,
        *,
        server_url: str,
        scopes: Sequence[str] | None = None,
        is_admin: bool = False,
        caller_scopes: frozenset[str] | Sequence[str] | None = None,
    ) -> PairingCodeIssued:
        if caller_scopes is not None:
            resolved_scopes = enforce_scope_delegation(
                scopes,
                caller_scopes=caller_scopes,
                is_admin=is_admin,
                default_scopes=DEFAULT_DEVICE_SCOPES,
            )
        else:
            resolved_scopes = validate_scopes(
                scopes if scopes is not None else DEFAULT_DEVICE_SCOPES,
                allow_admin=is_admin,
            )
        now = self._clock()
        expires_at = now + PAIRING_CODE_TTL
        pairing_id = f"pair_{uuid4().hex}"
        pairing_code = secrets.token_urlsafe(24)

        with self._engine.begin() as connection:
            connection.execute(
                insert(security_pairing_codes).values(
                    pairing_id=pairing_id,
                    user_id=user_id,
                    code_digest=_digest(pairing_code),
                    scopes=list(resolved_scopes),
                    expires_at=expires_at,
                    consumed_at=None,
                    created_at=now,
                )
            )
        return PairingCodeIssued(
            pairing_id=pairing_id,
            pairing_code=pairing_code,
            expires_at=expires_at,
            scopes=resolved_scopes,
            qr_payload=_format_qr_payload(server_url, pairing_code),
        )

    def _issue_device(
        self,
        connection,
        *,
        user_id: str,
        device_name: str,
        platform: str,
        scopes: Sequence[str],
        public_key_pem: str | None,
        push_token: str | None,
        ip: str | None,
        now: datetime,
    ) -> DeviceTokenPair:
        clean_name = _clean_device_name(device_name)
        clean_platform = _clean_platform(platform)
        device_id = f"dev_{uuid4().hex}"
        token_family_id = f"fam_{uuid4().hex}"
        access_token = f"{DEVICE_ACCESS_PREFIX}{secrets.token_urlsafe(32)}"
        refresh_token = f"{DEVICE_REFRESH_PREFIX}{secrets.token_urlsafe(32)}"
        access_expires_at = now + ACCESS_TOKEN_TTL
        refresh_expires_at = now + REFRESH_TOKEN_TTL
        push_ciphertext = self._encrypt_push_token(user_id, push_token)
        clean_pubkey = str(public_key_pem).strip() if public_key_pem and str(public_key_pem).strip() else None
        clean_ip = str(ip).strip()[:64] if ip else None

        connection.execute(
            insert(security_devices).values(
                device_id=device_id,
                user_id=user_id,
                device_name=clean_name,
                platform=clean_platform,
                public_key_pem=clean_pubkey,
                token_family_id=token_family_id,
                current_refresh_digest=_digest(refresh_token),
                previous_refresh_digest=None,
                access_token_digest=_digest(access_token),
                access_expires_at=access_expires_at,
                refresh_expires_at=refresh_expires_at,
                scopes=sorted(set(scopes)),
                push_token_ciphertext=push_ciphertext,
                last_ip=clean_ip,
                last_seen_at=now,
                revoked=False,
                created_at=now,
            )
        )
        row = connection.execute(
            select(security_devices).where(security_devices.c.device_id == device_id)
        ).mappings().first()
        assert row is not None
        return DeviceTokenPair(
            device=_record(row),
            access_token=access_token,
            refresh_token=refresh_token,
            access_expires_at=access_expires_at,
            refresh_expires_at=refresh_expires_at,
        )

    def pair_with_code(
        self,
        pairing_code: str,
        *,
        device_name: str,
        platform: str,
        public_key_pem: str | None = None,
        push_token: str | None = None,
        ip: str | None = None,
        users: UserStore | None = None,
    ) -> DeviceTokenPair:
        clean_code = str(pairing_code or "").strip()
        if not clean_code:
            raise InvalidCredentials("pairing code is invalid")
        _clean_device_name(device_name)
        _clean_platform(platform)
        now = self._clock()
        digest = _digest(clean_code)

        with self._engine.begin() as connection:
            consumed = connection.execute(
                update(security_pairing_codes)
                .where(
                    security_pairing_codes.c.code_digest == digest,
                    security_pairing_codes.c.consumed_at.is_(None),
                    security_pairing_codes.c.expires_at > now,
                )
                .values(consumed_at=now)
            )
            if consumed.rowcount != 1:
                raise InvalidCredentials("pairing code is invalid or expired")
            row = connection.execute(
                select(security_pairing_codes).where(security_pairing_codes.c.code_digest == digest)
            ).mappings().first()
            assert row is not None
            user_id = str(row["user_id"])
            scopes = [str(s) for s in (row["scopes"] or DEFAULT_DEVICE_SCOPES)]
            if users is not None:
                user = users.get(user_id)
                if user is None or not user.active or user.must_change_password:
                    raise InvalidCredentials("account is not eligible for device pairing")
                if not user.is_admin:
                    scopes = [s for s in scopes if s != "admin"]
            return self._issue_device(
                connection,
                user_id=user_id,
                device_name=device_name,
                platform=platform,
                scopes=scopes,
                public_key_pem=public_key_pem,
                push_token=push_token,
                ip=ip,
                now=now,
            )

    def pair_with_password(
        self,
        *,
        username: str,
        password: str,
        device_name: str,
        platform: str,
        users: UserStore,
        scopes: Sequence[str] | None = None,
        public_key_pem: str | None = None,
        push_token: str | None = None,
        ip: str | None = None,
    ) -> DeviceTokenPair:
        _clean_device_name(device_name)
        _clean_platform(platform)
        found = users.find_for_login(username)
        if found is None:
            burn_password_check(password)
            raise InvalidCredentials("invalid username or password")
        user, password_hash = found
        if not verify_password(password, password_hash) or not user.active or user.must_change_password:
            raise InvalidCredentials("invalid username or password")
        resolved_scopes = validate_scopes(
            scopes if scopes is not None else DEFAULT_DEVICE_SCOPES,
            allow_admin=user.is_admin,
        )
        now = self._clock()
        with self._engine.begin() as connection:
            return self._issue_device(
                connection,
                user_id=user.user_id,
                device_name=device_name,
                platform=platform,
                scopes=resolved_scopes,
                public_key_pem=public_key_pem,
                push_token=push_token,
                ip=ip,
                now=now,
            )

    def refresh(
        self,
        refresh_token: str,
        *,
        ip: str | None = None,
        users: UserStore | None = None,
    ) -> DeviceTokenPair:
        clean_token = str(refresh_token or "").strip()
        if not clean_token:
            raise InvalidCredentials("refresh token is invalid")
        now = self._clock()
        digest = _digest(clean_token)
        replay_detected = False
        new_pair: DeviceTokenPair | None = None

        with self._engine.begin() as connection:
            row = connection.execute(
                select(security_devices).where(
                    or_(
                        security_devices.c.current_refresh_digest == digest,
                        security_devices.c.previous_refresh_digest == digest,
                    )
                )
            ).mappings().first()
            if row is None:
                raise InvalidCredentials("refresh token is invalid")

            user_id = str(row["user_id"])
            family_id = str(row["token_family_id"])
            is_previous = row["previous_refresh_digest"] == digest
            if is_previous or bool(row["revoked"]):
                # Replay or reuse of a revoked refresh token: atomically revoke the entire token family.
                connection.execute(
                    update(security_devices)
                    .where(
                        security_devices.c.user_id == user_id,
                        security_devices.c.token_family_id == family_id,
                    )
                    .values(revoked=True)
                )
                replay_detected = True
            else:
                if aware(row["refresh_expires_at"]) <= now:
                    raise InvalidCredentials("refresh token expired")
                if users is not None:
                    user = users.get(user_id)
                    if user is None or not user.active or user.must_change_password:
                        raise InvalidCredentials("account is not active")

                new_access = f"{DEVICE_ACCESS_PREFIX}{secrets.token_urlsafe(32)}"
                new_refresh = f"{DEVICE_REFRESH_PREFIX}{secrets.token_urlsafe(32)}"
                access_expires_at = now + ACCESS_TOKEN_TTL
                refresh_expires_at = now + REFRESH_TOKEN_TTL
                clean_ip = str(ip).strip()[:64] if ip else row.get("last_ip")

                rotated = connection.execute(
                    update(security_devices)
                    .where(
                        security_devices.c.device_id == row["device_id"],
                        security_devices.c.current_refresh_digest == digest,
                        security_devices.c.revoked.is_(False),
                    )
                    .values(
                        previous_refresh_digest=digest,
                        current_refresh_digest=_digest(new_refresh),
                        access_token_digest=_digest(new_access),
                        access_expires_at=access_expires_at,
                        refresh_expires_at=refresh_expires_at,
                        last_seen_at=now,
                        last_ip=clean_ip,
                    )
                )
                if rotated.rowcount != 1:
                    connection.execute(
                        update(security_devices)
                        .where(
                            security_devices.c.user_id == user_id,
                            security_devices.c.token_family_id == family_id,
                        )
                        .values(revoked=True)
                    )
                    replay_detected = True
                else:
                    updated_row = connection.execute(
                        select(security_devices).where(security_devices.c.device_id == row["device_id"])
                    ).mappings().first()
                    assert updated_row is not None
                    new_pair = DeviceTokenPair(
                        device=_record(updated_row),
                        access_token=new_access,
                        refresh_token=new_refresh,
                        access_expires_at=access_expires_at,
                        refresh_expires_at=refresh_expires_at,
                    )

        if replay_detected:
            raise InvalidCredentials("refresh token reuse detected; token family revoked")
        assert new_pair is not None
        return new_pair

    def authenticate_access_token(self, token: str, *, ip: str | None = None) -> DeviceRecord | None:
        clean_token = str(token or "").strip()
        if not clean_token:
            return None
        now = self._clock()
        digest = _digest(clean_token)
        with self._engine.connect() as connection:
            row = connection.execute(
                select(security_devices).where(security_devices.c.access_token_digest == digest)
            ).mappings().first()
        if row is None or bool(row["revoked"]) or aware(row["access_expires_at"]) <= now:
            return None
        last_seen = aware(row["last_seen_at"])
        if now - last_seen >= DEVICE_TOUCH_INTERVAL:
            values: dict[str, object] = {"last_seen_at": now}
            if ip:
                values["last_ip"] = str(ip).strip()[:64]
            with self._engine.begin() as connection:
                connection.execute(
                    update(security_devices)
                    .where(security_devices.c.device_id == row["device_id"])
                    .values(**values)
                )
        return _record(row)

    def is_revoked(self, device_id: str) -> bool:
        with self._engine.connect() as connection:
            revoked = connection.execute(
                select(security_devices.c.revoked).where(security_devices.c.device_id == device_id)
            ).scalar_one_or_none()
        return revoked is None or bool(revoked)

    def list_for_user(self, user_id: str, *, include_revoked: bool = False) -> list[DeviceRecord]:
        condition = security_devices.c.user_id == user_id
        if not include_revoked:
            condition = condition & security_devices.c.revoked.is_(False)
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(security_devices).where(condition).order_by(security_devices.c.created_at.desc())
            ).mappings().all()
        return [_record(row) for row in rows]

    def revoke_device(self, user_id: str, device_id: str) -> bool:
        with self._engine.begin() as connection:
            result = connection.execute(
                update(security_devices)
                .where(
                    security_devices.c.device_id == device_id,
                    security_devices.c.user_id == user_id,
                    security_devices.c.revoked.is_(False),
                )
                .values(revoked=True)
            )
        return result.rowcount == 1

    def revoke_user_devices(self, user_id: str) -> int:
        with self._engine.begin() as connection:
            result = connection.execute(
                update(security_devices)
                .where(
                    security_devices.c.user_id == user_id,
                    security_devices.c.revoked.is_(False),
                )
                .values(revoked=True)
            )
        return int(result.rowcount or 0)


__all__ = [
    "ACCESS_TOKEN_TTL",
    "DEFAULT_DEVICE_SCOPES",
    "DEVICE_ACCESS_PREFIX",
    "DEVICE_REFRESH_PREFIX",
    "DEVICE_TOUCH_INTERVAL",
    "DeviceRecord",
    "DeviceSessionStore",
    "DeviceTokenPair",
    "PAIRING_CODE_TTL",
    "PairingCodeIssued",
    "REFRESH_TOKEN_TTL",
    "VALID_PLATFORMS",
]
