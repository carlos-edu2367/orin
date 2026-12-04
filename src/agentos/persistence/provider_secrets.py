"""Field-level encryption for provider credentials (MultiFernet + HKDF v2 scoping + 64 KiB UTF-8 cap + protected master key).

Scoped secrets are stored as ``enc:v2:...`` using per-scope HKDF-SHA256 keys
derived from each configured master key (supporting ``MultiFernet`` rotation).
Legacy ``enc:v1:...`` values remain decryptable for zero-downtime upgrades and
are re-encrypted as ``enc:v2:`` on the next write.
"""
from __future__ import annotations

import base64
import hashlib
import secrets

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_EPHEMERAL_KEY = secrets.token_urlsafe(32)
MAX_PLAINTEXT_BYTES = 65_536
_HKDF_V2_SALT = b"orin-provider-secret-hkdf-v2"
INSTANCE_SHARED_SCOPE = "instance:shared"


def _normalize_fernet_key(raw: str | bytes) -> bytes:
    """Normalize a single Fernet key or passphrase to a valid 44-byte urlsafe base64 Fernet key."""
    if isinstance(raw, str):
        raw_bytes = raw.strip().encode("utf-8")
    elif isinstance(raw, (bytes, bytearray)):
        raw_bytes = bytes(raw).strip()
    else:
        raise ValueError("provider encryption key is invalid")
    if not raw_bytes:
        raise ValueError("provider encryption key is invalid")
    if len(raw_bytes) != 44:
        raw_bytes = base64.urlsafe_b64encode(hashlib.sha256(raw_bytes).digest())
    return raw_bytes


def _split_keys(raw: str | bytes) -> list[bytes]:
    if isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("utf-8", errors="strict")
    elif isinstance(raw, str):
        text = raw
    else:
        raise ValueError("provider encryption key is invalid")
    if not text or not text.strip():
        raise ValueError("provider encryption key is invalid")
    parts = text.split(",")
    keys: list[bytes] = []
    for part in parts:
        cleaned = part.strip()
        if not cleaned:
            raise ValueError("provider encryption key contains an empty segment")
        keys.append(_normalize_fernet_key(cleaned))
    return keys


def _derive_hkdf_fernet_key(fernet_key: bytes, scope: str) -> bytes:
    try:
        ikm = base64.urlsafe_b64decode(fernet_key)
    except Exception:
        ikm = fernet_key
    derived = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_HKDF_V2_SALT,
        info=scope.encode("utf-8"),
    ).derive(ikm)
    return base64.urlsafe_b64encode(derived)


class ScopedSecretCipher:
    """Profile- or instance-scoped view over ``ProviderSecretCipher`` using HKDF ``enc:v2:``."""

    __slots__ = ("_cipher", "_scope")

    def __init__(self, cipher: "ProviderSecretCipher", scope: str) -> None:
        clean_scope = str(scope or "").strip()
        if not clean_scope:
            raise ValueError("secret cipher scope must not be empty")
        self._cipher = cipher
        self._scope = clean_scope

    @property
    def scope(self) -> str:
        return self._scope

    def encrypt(self, value: str, *, allow_empty: bool = False) -> str:
        return self._cipher.encrypt(value, allow_empty=allow_empty, scope=self._scope)

    def decrypt(self, value: str) -> str:
        return self._cipher.decrypt(value, scope=self._scope)


class ProviderSecretCipher:
    def __init__(self, key: str | bytes | None = None, *, allow_ephemeral: bool = True) -> None:
        raw = key
        if raw is None:
            from agentos.persistence.master_key import resolve_instance_master_secret

            raw = resolve_instance_master_secret(required=False)
        if raw is None:
            if not allow_ephemeral:
                raise ValueError("AGENTOS_PROVIDER_ENCRYPTION_KEY is required")
            raw = _EPHEMERAL_KEY
        try:
            key_list = _split_keys(raw)
            fernets = [Fernet(k) for k in key_list]
            self._key_list: tuple[bytes, ...] = tuple(key_list)
            self._fernet: Fernet | MultiFernet = fernets[0] if len(fernets) == 1 else MultiFernet(fernets)
            self._scoped_fernets: dict[str, Fernet | MultiFernet] = {}
        except (ValueError, TypeError, UnicodeDecodeError) as exc:
            raise ValueError("provider encryption key is invalid") from exc

    @classmethod
    def from_environment(cls, *, required: bool = True) -> "ProviderSecretCipher":
        return cls(allow_ephemeral=not required)

    def _fernet_for_scope(self, scope: str) -> Fernet | MultiFernet:
        clean_scope = str(scope or "").strip()
        if not clean_scope:
            raise ValueError("secret cipher scope must not be empty")
        cached = self._scoped_fernets.get(clean_scope)
        if cached is not None:
            return cached
        fernets = [Fernet(_derive_hkdf_fernet_key(k, clean_scope)) for k in self._key_list]
        resolved: Fernet | MultiFernet = fernets[0] if len(fernets) == 1 else MultiFernet(fernets)
        self._scoped_fernets[clean_scope] = resolved
        return resolved

    def for_scope(self, scope: str) -> ScopedSecretCipher:
        return ScopedSecretCipher(self, scope)

    def for_user(self, user_id: str) -> ScopedSecretCipher:
        clean = str(user_id or "").strip()
        if not clean:
            raise ValueError("user_id must not be empty")
        return self.for_scope(f"user:{clean}")

    def for_instance(self) -> ScopedSecretCipher:
        return self.for_scope(INSTANCE_SHARED_SCOPE)

    def encrypt(self, value: str, *, allow_empty: bool = False, scope: str | None = None) -> str:
        if not isinstance(value, str) or (not allow_empty and not value.strip()):
            raise ValueError("provider credential is invalid")
        encoded = value.encode("utf-8")
        if len(encoded) > MAX_PLAINTEXT_BYTES:
            raise ValueError("provider credential is invalid")
        if scope is not None:
            scoped_fernet = self._fernet_for_scope(scope)
            return "enc:v2:" + scoped_fernet.encrypt(encoded).decode()
        return "enc:v1:" + self._fernet.encrypt(encoded).decode()

    def decrypt(self, value: str, *, scope: str | None = None) -> str:
        if not isinstance(value, str):
            raise ValueError("legacy plaintext provider credential requires rotation")
        if value.startswith("enc:v2:"):
            if scope is None or not str(scope).strip():
                raise ValueError("provider credential cannot be decrypted")
            try:
                scoped_fernet = self._fernet_for_scope(scope)
                return scoped_fernet.decrypt(value[7:].encode()).decode("utf-8")
            except (InvalidToken, UnicodeDecodeError, ValueError) as exc:
                raise ValueError("provider credential cannot be decrypted") from exc
        if value.startswith("enc:v1:"):
            try:
                return self._fernet.decrypt(value[7:].encode()).decode("utf-8")
            except (InvalidToken, UnicodeDecodeError) as exc:
                raise ValueError("provider credential cannot be decrypted") from exc
        raise ValueError("legacy plaintext provider credential requires rotation")


__all__ = [
    "INSTANCE_SHARED_SCOPE",
    "MAX_PLAINTEXT_BYTES",
    "ProviderSecretCipher",
    "ScopedSecretCipher",
    "_normalize_fernet_key",
]
