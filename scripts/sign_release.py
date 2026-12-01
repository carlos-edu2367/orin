"""CLI to generate Ed25519 keys, sign release.json & archives, and verify signatures (Onda 2 / R-28).

Usage:
  python scripts/sign_release.py --keygen [--key-id release-2026-q4]
  PYTHONPATH=src uv run --with cryptography python scripts/sign_release.py \
      --manifest dist/release.json \
      --archive dist/windows/Orin-1.0.0-windows-x64.zip \
      --archive dist/linux/Orin-1.0.0-linux-x64.tar.gz \
      --key-id release-v1 --verify
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from agentos.installation.signing import (  # noqa: E402
    RELEASE_SIGNING_PUBLIC_KEYS,
    ReleasePublicKey,
    archive_signing_payload,
    generate_keypair,
    sign_bytes,
    verify_signature_bytes,
)


def _sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            hasher.update(chunk)
    return hasher.hexdigest()


def sign_release_artifacts(
    *,
    manifest_path: Path,
    archive_paths: list[Path],
    private_key_raw: str,
    key_id: str = "release-v1",
    verify: bool = False,
    public_keys: tuple[ReleasePublicKey, ...] | None = None,
) -> list[Path]:
    created: list[Path] = []
    manifest_bytes = manifest_path.read_bytes()
    manifest_sig = sign_bytes(manifest_bytes, private_key_raw, key_id=key_id)
    manifest_sig_path = Path(f"{manifest_path}.sig")
    manifest_sig_path.write_text(manifest_sig + "\n", encoding="ascii")
    created.append(manifest_sig_path)

    archive_sigs: list[tuple[Path, bytes, str]] = []
    for archive in archive_paths:
        digest = _sha256_file(archive)
        payload = archive_signing_payload(archive.name, digest)
        sig = sign_bytes(payload, private_key_raw, key_id=key_id)
        sig_path = Path(f"{archive}.sig")
        sig_path.write_text(sig + "\n", encoding="ascii")
        created.append(sig_path)
        archive_sigs.append((sig_path, payload, sig))

    if verify:
        keys = public_keys if public_keys is not None else RELEASE_SIGNING_PUBLIC_KEYS
        verify_signature_bytes(manifest_bytes, manifest_sig_path.read_text(encoding="ascii"), public_keys=keys)
        for _sig_path, payload, sig in archive_sigs:
            verify_signature_bytes(payload, sig, public_keys=keys)
    return created


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sign and verify Orin release artifacts with Ed25519.")
    parser.add_argument("--keygen", action="store_true", help="Generate a new Ed25519 keypair and print instructions")
    parser.add_argument("--key-id", default=os.getenv("ORIN_RELEASE_KEY_ID", "release-v1"), help="Key identifier")
    parser.add_argument("--manifest", type=Path, default=None, help="Path to release.json")
    parser.add_argument("--archive", type=Path, action="append", default=[], help="Path to a release archive (repeatable)")
    parser.add_argument("--verify", action="store_true", help="Verify generated signatures against embedded public keys")
    parser.add_argument("--public-key-b64", default=None, help="Override public key base64 when using --verify in tests")
    args = parser.parse_args(argv)

    if args.keygen:
        private_b64, pub = generate_keypair(args.key_id)
        print("# 1) Save this value in GitHub Environment 'release' secret ORIN_RELEASE_ED25519_PRIVATE_KEY:")
        print(private_b64)
        print()
        print("# 2) Add this entry to RELEASE_SIGNING_PUBLIC_KEYS in src/agentos/installation/signing.py:")
        print(f'ReleasePublicKey(key_id="{pub.key_id}", public_key_b64="{pub.public_key_b64}"),')
        return 0

    if args.manifest is None:
        parser.error("--manifest is required unless --keygen is passed")

    private_key_raw = os.getenv("ORIN_RELEASE_ED25519_PRIVATE_KEY", "").strip()
    if not private_key_raw:
        sys.stderr.write("error: ORIN_RELEASE_ED25519_PRIVATE_KEY environment variable is required\n")
        return 2

    public_keys = (
        (ReleasePublicKey(key_id=args.key_id, public_key_b64=args.public_key_b64),)
        if args.public_key_b64
        else None
    )
    created = sign_release_artifacts(
        manifest_path=args.manifest,
        archive_paths=list(args.archive),
        private_key_raw=private_key_raw,
        key_id=args.key_id,
        verify=bool(args.verify),
        public_keys=public_keys,
    )
    for item in created:
        print(f"signed: {item}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
