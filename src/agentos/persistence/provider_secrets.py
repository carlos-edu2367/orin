"""Field-level encryption for provider credentials (MultiFernet + 64 KiB UTF-8 cap + protected master key) (R-63).

The database stores only ``enc:v1:...`` values. Deployments must provide a
stable ``AGENTOS_PROVIDER_ENCRYPTION_KEY`` (or ``APP_MASTER_KEY``) or a
protected master key in ``master_key.py`` so a worker restart can decrypt the
credential; callers never receive the plaintext.
"""
from __future__ import annotations

import base64
import hashlib
import os
import secrets

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

_EPHEMERAL_KEY = secrets.token_urlsafe(32)
MAX_PLAINTEXT_BYTES = 65_536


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


class ProviderSecretCipher:
    def __init__(self, key: str | bytes | None = None, *, allow_ephemeral: bool = True) -> None:
        raw = key
        if raw is None:
            raw = os.getenv("AGENTOS_PROVIDER_ENCRYPTION_KEY") or os.getenv("APP_MASTER_KEY")
        if raw is None:
            try:
                from agentos.persistence.master_key import load_master_key

                raw = load_master_key()
            except Exception:
                raw = None
        if raw is None:
            if not allow_ephemeral:
                raise ValueError("AGENTOS_PROVIDER_ENCRYPTION_KEY is required")
            raw = _EPHEMERAL_KEY
        try:
            key_list = _split_keys(raw)
            fernets = [Fernet(k) for k in key_list]
            self._fernet: Fernet | MultiFernet = fernets[0] if len(fernets) == 1 else MultiFernet(fernets)
        except (ValueError, TypeError, UnicodeDecodeError) as exc:
            raise ValueError("provider encryption key is invalid") from exc

    @classmethod
    def from_environment(cls, *, required: bool = True) -> "ProviderSecretCipher":
        return cls(allow_ephemeral=not required)

    def encrypt(self, value: str, *, allow_empty: bool = False) -> str:
        if not isinstance(value, str) or (not allow_empty and not value.strip()):
            raise ValueError("provider credential is invalid")
        encoded = value.encode("utf-8")
        if len(encoded) > MAX_PLAINTEXT_BYTES:
            raise ValueError("provider credential is invalid")
        return "enc:v1:" + self._fernet.encrypt(encoded).decode()

    def decrypt(self, value: str) -> str:
        if not isinstance(value, str) or not value.startswith("enc:v1:"):
            raise ValueError("legacy plaintext provider credential requires rotation")
        try:
            return self._fernet.decrypt(value[7:].encode()).decode("utf-8")
        except (InvalidToken, UnicodeDecodeError) as exc:
            raise ValueError("provider credential cannot be decrypted") from exc


__all__ = ["MAX_PLAINTEXT_BYTES", "ProviderSecretCipher", "_normalize_fernet_key"]
