"""Mobile and client device sessions, ephemeral QR pairing codes, and refresh rotation with replay detection."""
from __future__ import annotations

import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any, Callable
from urllib.parse import quote, urlparse
from uuid import uuid4

from sqlalchemy import and_, insert, or_, select, update
from sqlalchemy.engine import Connection, Engine

from agentos.persistence.postgres.schema import security_devices, security_pairing_codes
from agentos.persistence.provider_secrets import ProviderSecretCipher

from .clock import aware, utcnow
from .errors import AccountError, InvalidCredentials
from .passwords import burn_password_check, verify_password
from .pats import enforce_scope_delegation, validate_scopes
from .store import UserRecord, UserStore

PAIRING_CODE_TTL = timedelta(seconds=120)
ACCESS_TOKEN_TTL = timedelta(minutes=15)
REFRESH_TOKEN_TTL = timedelta(days=90)
DEVICE_TOUCH_INTERVAL = timedelta(minutes=5)
DEVICE_ACCESS_PREFIX = "orin_dev_"
DEVICE_REFRESH_PREFIX = "orin_ref_"
DEFAULT_DEVICE_SCOPES: tuple[str, ...] = ("api", "pulse:read", "pulse:interact", "pulse:approve")
VALID_PLATFORMS: frozenset[str] = frozenset({"android", "ios", "desktop", "cli"})
VALID_PUSH_MODES: frozenset[str] = frozenset({"relay", "unified_push", "direct_sse", "disabled"})
VALID_PUSH_URGENCY_POLICIES: frozenset[str] = frozenset({"all", "approvals_only", "urgent_only", "muted"})

_UNSET: Any = object()


def _extract_endpoint_host(url: str | None) -> str | None:
    clean = str(url or "").strip()
    if not clean:
        return None
    try:
        parsed = urlparse(clean)
        return parsed.hostname or None
    except ValueError:
        return None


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
    push_mode: str = "relay"
    has_push_endpoint: bool = False
    push_endpoint_host: str | None = None
    push_urgency_policy: str = "all"
    push_locale: str | None = None
    push_updated_at: datetime | None = None

    def public(self) -> dict[str, object]:
        return {
            "device_id": self.device_id,
            "device_name": self.device_name,
            "platform": self.platform,
            "scopes": list(self.scopes),
            "has_public_key": self.has_public_key,
            "has_push_token": self.has_push_token,
            "push_mode": self.push_mode,
            "has_push_endpoint": self.has_push_endpoint,
            "push_endpoint_host": self.push_endpoint_host,
            "push_urgency_policy": self.push_urgency_policy,
            "push_locale": self.push_locale,
            "push_updated_at": self.push_updated_at.isoformat() if self.push_updated_at else None,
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
    raw_endpoint = row.get("push_endpoint_url")
    clean_endpoint = str(raw_endpoint).strip() if raw_endpoint else ""
    raw_push_updated = row.get("push_updated_at")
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
        push_mode=str(row.get("push_mode") or "relay"),
        has_push_endpoint=bool(clean_endpoint),
        push_endpoint_host=_extract_endpoint_host(clean_endpoint),
        push_urgency_policy=str(row.get("push_urgency_policy") or "all"),
        push_locale=str(row["push_locale"]).strip() if row.get("push_locale") else None,
        push_updated_at=aware(raw_push_updated) if raw_push_updated is not None else None,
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

    def _get_cipher(self) -> ProviderSecretCipher:
        return self._cipher or ProviderSecretCipher()

    def _encrypt_push_token(self, user_id: str, push_token: str | None) -> str | None:
        clean = str(push_token or "").strip()
        if not clean:
            return None
        return self._get_cipher().for_user(user_id).encrypt(clean)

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

    def issue_for_user_in_connection(
        self,
        connection: Connection,
        user: UserRecord,
        *,
        device_name: str,
        platform: str,
        scopes: Sequence[str] | None = None,
        public_key_pem: str | None = None,
        push_token: str | None = None,
        ip: str | None = None,
        allow_admin: bool = False,
    ) -> DeviceTokenPair:
        if not user.active:
            raise InvalidCredentials("account is disabled")
        resolved_scopes = validate_scopes(
            scopes if scopes is not None else DEFAULT_DEVICE_SCOPES,
            allow_admin=allow_admin,
        )
        return self._issue_device(
            connection,
            user_id=user.user_id,
            device_name=device_name,
            platform=platform,
            scopes=resolved_scopes,
            public_key_pem=public_key_pem,
            push_token=push_token,
            ip=ip,
            now=self._clock(),
        )

    def issue_for_user(
        self,
        user: UserRecord,
        *,
        device_name: str,
        platform: str,
        scopes: Sequence[str] | None = None,
        public_key_pem: str | None = None,
        push_token: str | None = None,
        ip: str | None = None,
        allow_admin: bool = False,
    ) -> DeviceTokenPair:
        with self._engine.begin() as connection:
            return self.issue_for_user_in_connection(
                connection,
                user,
                device_name=device_name,
                platform=platform,
                scopes=scopes,
                public_key_pem=public_key_pem,
                push_token=push_token,
                ip=ip,
                allow_admin=allow_admin,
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

    def get_device_for_user(
        self,
        user_id: str,
        device_id: str,
        *,
        include_revoked: bool = False,
    ) -> DeviceRecord | None:
        clean_uid = str(user_id or "").strip()
        clean_did = str(device_id or "").strip()
        if not clean_uid or not clean_did:
            return None
        condition = (security_devices.c.user_id == clean_uid) & (security_devices.c.device_id == clean_did)
        if not include_revoked:
            condition = condition & security_devices.c.revoked.is_(False)
        with self._engine.connect() as connection:
            row = connection.execute(select(security_devices).where(condition)).mappings().first()
        return _record(row) if row is not None else None

    def update_push_config(
        self,
        user_id: str,
        device_id: str,
        *,
        push_mode: str,
        push_token: Any = _UNSET,
        push_endpoint_url: Any = _UNSET,
        push_urgency_policy: Any = _UNSET,
        push_locale: Any = _UNSET,
    ) -> DeviceRecord | None:
        clean_uid = str(user_id or "").strip()
        clean_did = str(device_id or "").strip()
        if not clean_uid or not clean_did:
            return None
        clean_mode = str(push_mode or "").strip().lower()
        if clean_mode not in VALID_PUSH_MODES:
            raise AccountError(
                f"push_mode must be one of: {', '.join(sorted(VALID_PUSH_MODES))}"
            )
        now = self._clock()
        values: dict[str, object] = {
            "push_mode": clean_mode,
            "push_updated_at": now,
        }
        if push_token is not _UNSET:
            values["push_token_ciphertext"] = self._encrypt_push_token(clean_uid, push_token)
        if push_endpoint_url is not _UNSET:
            clean_endpoint = str(push_endpoint_url or "").strip()
            values["push_endpoint_url"] = clean_endpoint or None
        if push_urgency_policy is not _UNSET and push_urgency_policy is not None:
            clean_policy = str(push_urgency_policy).strip().lower()
            if clean_policy not in VALID_PUSH_URGENCY_POLICIES:
                raise AccountError(
                    f"push_urgency_policy must be one of: {', '.join(sorted(VALID_PUSH_URGENCY_POLICIES))}"
                )
            values["push_urgency_policy"] = clean_policy
        if push_locale is not _UNSET:
            clean_locale = str(push_locale or "").strip()[:16]
            values["push_locale"] = clean_locale or None

        with self._engine.begin() as connection:
            result = connection.execute(
                update(security_devices)
                .where(
                    security_devices.c.device_id == clean_did,
                    security_devices.c.user_id == clean_uid,
                    security_devices.c.revoked.is_(False),
                )
                .values(**values)
            )
            if result.rowcount != 1:
                return None
            row = connection.execute(
                select(security_devices).where(
                    security_devices.c.device_id == clean_did,
                    security_devices.c.user_id == clean_uid,
                )
            ).mappings().first()
        return _record(row) if row is not None else None

    def clear_push_config(self, user_id: str, device_id: str) -> DeviceRecord | None:
        clean_uid = str(user_id or "").strip()
        clean_did = str(device_id or "").strip()
        if not clean_uid or not clean_did:
            return None
        now = self._clock()
        with self._engine.begin() as connection:
            result = connection.execute(
                update(security_devices)
                .where(
                    security_devices.c.device_id == clean_did,
                    security_devices.c.user_id == clean_uid,
                    security_devices.c.revoked.is_(False),
                )
                .values(
                    push_mode="disabled",
                    push_token_ciphertext=None,
                    push_endpoint_url=None,
                    push_updated_at=now,
                )
            )
            if result.rowcount != 1:
                return None
            row = connection.execute(
                select(security_devices).where(
                    security_devices.c.device_id == clean_did,
                    security_devices.c.user_id == clean_uid,
                )
            ).mappings().first()
        return _record(row) if row is not None else None

    def list_push_eligible_devices(self, user_id: str) -> list[DeviceRecord]:
        clean_uid = str(user_id or "").strip()
        if not clean_uid:
            return []
        now = self._clock()
        has_delivery_target = or_(
            security_devices.c.push_mode == "direct_sse",
            and_(
                security_devices.c.push_mode == "relay",
                security_devices.c.push_token_ciphertext.is_not(None),
            ),
            and_(
                security_devices.c.push_mode == "unified_push",
                security_devices.c.push_endpoint_url.is_not(None),
            ),
        )
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(security_devices)
                .where(
                    security_devices.c.user_id == clean_uid,
                    security_devices.c.revoked.is_(False),
                    security_devices.c.refresh_expires_at > now,
                    security_devices.c.push_mode != "disabled",
                    security_devices.c.push_urgency_policy != "muted",
                    has_delivery_target,
                )
                .order_by(security_devices.c.last_seen_at.desc())
            ).mappings().all()
        return [_record(row) for row in rows]

    def get_decrypted_push_token(self, user_id: str, device_id: str) -> str | None:
        clean_uid = str(user_id or "").strip()
        clean_did = str(device_id or "").strip()
        if not clean_uid or not clean_did:
            return None
        with self._engine.connect() as connection:
            ciphertext = connection.execute(
                select(security_devices.c.push_token_ciphertext).where(
                    security_devices.c.device_id == clean_did,
                    security_devices.c.user_id == clean_uid,
                    security_devices.c.revoked.is_(False),
                )
            ).scalar_one_or_none()
        if not ciphertext:
            return None
        return self._get_cipher().for_user(clean_uid).decrypt(str(ciphertext))

    def get_push_endpoint_url(self, user_id: str, device_id: str) -> str | None:
        clean_uid = str(user_id or "").strip()
        clean_did = str(device_id or "").strip()
        if not clean_uid or not clean_did:
            return None
        with self._engine.connect() as connection:
            endpoint = connection.execute(
                select(security_devices.c.push_endpoint_url).where(
                    security_devices.c.device_id == clean_did,
                    security_devices.c.user_id == clean_uid,
                    security_devices.c.revoked.is_(False),
                )
            ).scalar_one_or_none()
        clean = str(endpoint or "").strip()
        return clean or None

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
    "VALID_PUSH_MODES",
    "VALID_PUSH_URGENCY_POLICIES",
]
