"""Ed25519 release manifest and archive signature verification (Onda 2 / R-28).

Fail-closed by design (D-01): when ``RELEASE_SIGNING_PUBLIC_KEYS`` is empty,
verification raises ``SignatureVerificationError`` rather than silently passing.
Real production public keys are added by the product owner after generating the
offline Ed25519 keypair via ``python scripts/sign_release.py --keygen``.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import re
from typing import Sequence

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

SIGNATURE_FORMAT_VERSION = "v1"
ARCHIVE_PAYLOAD_HEADER = "orin-archive-sha256-v1"
_KEY_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_SHA256_RE = re.compile(r"^[A-Fa-f0-9]{64}$")


class SignatureVerificationError(ValueError):
    """Raised when a release manifest or archive signature is missing, malformed or invalid."""


@dataclass(frozen=True, slots=True)
class ReleasePublicKey:
    key_id: str
    public_key_b64: str

    def as_public_key(self) -> Ed25519PublicKey:
        try:
            raw = base64.b64decode(self.public_key_b64.strip(), validate=True)
        except Exception as exc:
            raise SignatureVerificationError(f"Chave pública '{self.key_id}' inválida.") from exc
        if len(raw) == 32:
            return Ed25519PublicKey.from_public_bytes(raw)
        try:
            loaded = serialization.load_pem_public_key(raw)
        except Exception as exc:
            raise SignatureVerificationError(f"Chave pública '{self.key_id}' inválida.") from exc
        if not isinstance(loaded, Ed25519PublicKey):
            raise SignatureVerificationError(f"Chave pública '{self.key_id}' não é Ed25519.")
        return loaded


# Rotatable list of trusted Ed25519 public keys for official Orin releases.
# Populated by the product owner per docs/releases/SIGNING-RUNBOOK.md (D-01).
RELEASE_SIGNING_PUBLIC_KEYS: tuple[ReleasePublicKey, ...] = (
    ReleasePublicKey(key_id="release-v1", public_key_b64="N0MMcEMbFvByPSKL1AmQJ1D0+bWcKntxdjjGPhruMec="),
)


def archive_signing_payload(archive_name: str, sha256_hex: str) -> bytes:
    """Canonical ASCII payload signed for each platform release archive."""
    name = str(archive_name or "").strip()
    if not name or "/" in name or "\\" in name or "\n" in name or "\r" in name or not name.isascii():
        raise ValueError(f"invalid archive name for signing payload: {archive_name!r}")
    digest = str(sha256_hex or "").strip().lower()
    if _SHA256_RE.fullmatch(digest) is None:
        raise ValueError("invalid sha256 hex digest for signing payload")
    return f"{ARCHIVE_PAYLOAD_HEADER}\n{name}\n{digest}\n".encode("ascii")


def generate_keypair(key_id: str = "release-v1") -> tuple[str, ReleasePublicKey]:
    """Generate a new Ed25519 keypair: returns ``(private_key_pem_b64, ReleasePublicKey)``."""
    if _KEY_ID_RE.fullmatch(key_id) is None:
        raise ValueError(f"invalid key_id: {key_id!r}")
    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_raw = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return (
        base64.b64encode(private_pem).decode("ascii"),
        ReleasePublicKey(key_id=key_id, public_key_b64=base64.b64encode(public_raw).decode("ascii")),
    )


def load_private_key(raw: str | bytes | Ed25519PrivateKey) -> Ed25519PrivateKey:
    """Load an Ed25519 private key from raw bytes, PEM, base64-encoded PEM, or base64-encoded 32-byte seed."""
    if isinstance(raw, Ed25519PrivateKey):
        return raw
    data = raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)
    stripped = data.strip()
    if not stripped:
        raise ValueError("Ed25519 private key is empty")
    if stripped.startswith(b"-----BEGIN "):
        loaded = serialization.load_pem_private_key(stripped, password=None)
        if not isinstance(loaded, Ed25519PrivateKey):
            raise ValueError("PEM key is not an Ed25519 private key")
        return loaded
    try:
        decoded = base64.b64decode(stripped, validate=True)
    except Exception as exc:
        raise ValueError("invalid base64 Ed25519 private key") from exc
    if len(decoded) == 32:
        return Ed25519PrivateKey.from_private_bytes(decoded)
    loaded = serialization.load_pem_private_key(decoded, password=None)
    if not isinstance(loaded, Ed25519PrivateKey):
        raise ValueError("decoded key is not an Ed25519 private key")
    return loaded


def sign_bytes(
    payload: bytes,
    private_key: Ed25519PrivateKey | str | bytes,
    *,
    key_id: str = "release-v1",
) -> str:
    """Sign exact ``payload`` bytes with Ed25519 and return ``v1:<key_id>:<base64_sig>``."""
    if _KEY_ID_RE.fullmatch(key_id) is None:
        raise ValueError(f"invalid key_id: {key_id!r}")
    key = load_private_key(private_key)
    signature = key.sign(bytes(payload))
    encoded = base64.b64encode(signature).decode("ascii")
    return f"{SIGNATURE_FORMAT_VERSION}:{key_id}:{encoded}"


def parse_signature_text(signature_text: str | bytes) -> tuple[str, str, bytes]:
    """Parse ``v1:<key_id>:<base64_sig>`` into ``(version, key_id, raw_64_byte_sig)``."""
    if isinstance(signature_text, bytes):
        try:
            text = signature_text.decode("ascii").strip()
        except UnicodeDecodeError as exc:
            raise SignatureVerificationError("Assinatura criptográfica Ed25519 corrompida (não ASCII).") from exc
    else:
        text = str(signature_text or "").strip()
    parts = text.split(":")
    if len(parts) != 3:
        raise SignatureVerificationError("Formato de assinatura criptográfica Ed25519 inválido.")
    version, key_id, sig_b64 = parts
    if version != SIGNATURE_FORMAT_VERSION or _KEY_ID_RE.fullmatch(key_id) is None:
        raise SignatureVerificationError("Versão ou identificador de chave da assinatura Ed25519 inválido.")
    try:
        sig_bytes = base64.b64decode(sig_b64, validate=True)
    except Exception as exc:
        raise SignatureVerificationError("Codificação base64 da assinatura Ed25519 inválida.") from exc
    if len(sig_bytes) != 64:
        raise SignatureVerificationError("Tamanho da assinatura Ed25519 inválido.")
    return version, key_id, sig_bytes


def verify_signature_bytes(
    payload: bytes,
    signature_text: str | bytes,
    *,
    public_keys: Sequence[ReleasePublicKey] = RELEASE_SIGNING_PUBLIC_KEYS,
) -> ReleasePublicKey:
    """Verify Ed25519 ``signature_text`` over exact ``payload`` bytes against ``public_keys``."""
    keys = tuple(public_keys)
    if not keys:
        raise SignatureVerificationError("Chave pública de release não configurada.")
    _version, key_id, sig_bytes = parse_signature_text(signature_text)
    candidates = [item for item in keys if item.key_id == key_id]
    if not candidates:
        raise SignatureVerificationError(f"Chave pública '{key_id}' não reconhecida pela lista confiável.")
    data = bytes(payload)
    for item in candidates:
        pub = item.as_public_key()
        try:
            pub.verify(sig_bytes, data)
            return item
        except InvalidSignature:
            continue
    raise SignatureVerificationError("A assinatura criptográfica Ed25519 é inválida.")


__all__ = [
    "ARCHIVE_PAYLOAD_HEADER",
    "RELEASE_SIGNING_PUBLIC_KEYS",
    "ReleasePublicKey",
    "SIGNATURE_FORMAT_VERSION",
    "SignatureVerificationError",
    "archive_signing_payload",
    "generate_keypair",
    "load_private_key",
    "parse_signature_text",
    "sign_bytes",
    "verify_signature_bytes",
]
