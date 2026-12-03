"""Tests for Ed25519 release signing, Updater enforcement and fail-closed defaults (Onda 2 / R-28)."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from urllib.error import HTTPError

import pytest

from agentos.installation.signing import (
    RELEASE_SIGNING_PUBLIC_KEYS,
    ReleasePublicKey,
    SignatureVerificationError,
    archive_signing_payload,
    generate_keypair,
    sign_bytes,
    verify_signature_bytes,
)
from agentos.installation.updater import SELF_CHECK_SMOKE_TIMEOUT, SMOKE_TIMEOUT, UpdateError, Updater
from scripts.sign_release import sign_release_artifacts

BASE = "https://example.test/releases"


def _fake_opener(files: dict[str, bytes]):
    def open_url(request, timeout=None):
        if request.full_url not in files:
            raise HTTPError(request.full_url, 404, "not found", None, None)  # type: ignore[arg-type]
        data = files[request.full_url]

        class _Resp(io.BytesIO):
            headers = {"Content-Length": str(len(data))}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        return _Resp(data)

    return open_url


def test_ed25519_sign_verify_tamper_rotation_and_fail_closed() -> None:
    priv_old, pub_old = generate_keypair("key-2026-a")
    priv_new, pub_new = generate_keypair("key-2026-b")
    priv_rogue, _pub_rogue = generate_keypair("key-2026-a")

    manifest_bytes = b'{"version":"0.14.0","archive_url":"https://example.test/releases/download/v0.14.0/Orin.zip"}'
    sig_old = sign_bytes(manifest_bytes, priv_old, key_id=pub_old.key_id)
    sig_new = sign_bytes(manifest_bytes, priv_new, key_id=pub_new.key_id)
    sig_rogue = sign_bytes(manifest_bytes, priv_rogue, key_id=pub_old.key_id)

    # Rotation list accepts both old and new trusted keys, rejects rogue/unknown keys
    ring = (pub_old, pub_new)
    assert verify_signature_bytes(manifest_bytes, sig_old, public_keys=ring) == pub_old
    assert verify_signature_bytes(manifest_bytes, sig_new, public_keys=ring) == pub_new

    with pytest.raises(SignatureVerificationError):
        verify_signature_bytes(manifest_bytes, sig_rogue, public_keys=ring)

    # Single-byte tamper in manifest fails verification
    tampered = manifest_bytes[:-1] + b" "
    with pytest.raises(SignatureVerificationError):
        verify_signature_bytes(tampered, sig_new, public_keys=ring)

    # Archive canonical payload catches archive filename tampering
    sha = hashlib.sha256(b"payload").hexdigest()
    payload = archive_signing_payload("Orin-0.14.0-windows-x64.zip", sha)
    sig_arch = sign_bytes(payload, priv_new, key_id=pub_new.key_id)
    assert verify_signature_bytes(payload, sig_arch, public_keys=ring) == pub_new

    wrong_name_payload = archive_signing_payload("Orin-0.14.0-evil.zip", sha)
    with pytest.raises(SignatureVerificationError):
        verify_signature_bytes(wrong_name_payload, sig_arch, public_keys=ring)

    # The official keyring holds the production key used by release.yml (default key_id release-v1)
    # and rejects signatures from any other key.
    assert [key.key_id for key in RELEASE_SIGNING_PUBLIC_KEYS] == ["release-v1"]
    for key in RELEASE_SIGNING_PUBLIC_KEYS:
        key.as_public_key()
    with pytest.raises(SignatureVerificationError):
        verify_signature_bytes(manifest_bytes, sig_new, public_keys=RELEASE_SIGNING_PUBLIC_KEYS)

    # Fail-closed when public key list is empty (D-01)
    with pytest.raises(SignatureVerificationError, match="não configurada"):
        verify_signature_bytes(manifest_bytes, sig_new, public_keys=())


def test_sign_release_script_signs_and_verifies_artifacts(tmp_path: Path) -> None:
    priv, pub = generate_keypair("release-test")
    manifest = tmp_path / "release.json"
    archive = tmp_path / "Orin-0.14.0-windows-x64.zip"
    manifest.write_bytes(b'{"version":"0.14.0"}\n')
    archive.write_bytes(b"zip-bytes")

    created = sign_release_artifacts(
        manifest_path=manifest,
        archive_paths=[archive],
        private_key_raw=priv,
        key_id=pub.key_id,
        verify=True,
        public_keys=(pub,),
    )
    assert len(created) == 2
    assert (tmp_path / "release.json.sig").is_file()
    assert (tmp_path / "Orin-0.14.0-windows-x64.zip.sig").is_file()


def test_updater_enforces_https_validates_sig_urls_and_distinguishes_sha_vs_ed25519(tmp_path: Path) -> None:
    # 1. HTTP base_url rejected outside test opt-in
    with pytest.raises(UpdateError, match="HTTPS"):
        Updater(versions_root=tmp_path, current_version="0.13.0", base_url="http://example.test/releases")

    # Localhost HTTP allowed only with explicit allow_insecure_http_for_tests=True
    ok_local = Updater(
        versions_root=tmp_path,
        current_version="0.13.0",
        base_url="http://127.0.0.1:9999/releases",
        allow_insecure_http_for_tests=True,
    )
    assert ok_local._base_url == "http://127.0.0.1:9999/releases"

    priv, pub = generate_keypair("release-test")
    archive_bytes = b"not-a-real-zip-but-has-hash"
    archive_sha = hashlib.sha256(archive_bytes).hexdigest()
    archive_name = "Orin-0.14.0-windows-x64.zip"
    archive_url = f"{BASE}/download/v0.14.0/{archive_name}"
    sig_url = f"{archive_url}.sig"
    manifest = {
        "version": "0.14.0",
        "archive_url": archive_url,
        "archive_sha256": archive_sha,
        "archive_sig_url": sig_url,
        "release_url": f"{BASE}/tag/v0.14.0",
    }
    manifest_bytes = json.dumps(manifest).encode("utf-8")
    manifest_sig = sign_bytes(manifest_bytes, priv, key_id=pub.key_id).encode("ascii")
    archive_sig = sign_bytes(archive_signing_payload(archive_name, archive_sha), priv, key_id=pub.key_id).encode("ascii")

    # 2. Missing release.json.sig fails closed (no downgrade)
    updater_missing = Updater(
        versions_root=tmp_path,
        current_version="0.13.0",
        base_url=BASE,
        platform="windows-x64",
        opener=_fake_opener({f"{BASE}/latest/download/release.json": manifest_bytes}),
        signing_keys=(pub,),
    )
    with pytest.raises(UpdateError, match="Ed25519"):
        updater_missing.check()

    # 3. archive_sig_url pointing outside release base_url is rejected
    evil_manifest = {**manifest, "archive_sig_url": "https://evil.test/download/fake.sig"}
    evil_bytes = json.dumps(evil_manifest).encode("utf-8")
    evil_sig = sign_bytes(evil_bytes, priv, key_id=pub.key_id).encode("ascii")
    updater_evil = Updater(
        versions_root=tmp_path,
        current_version="0.13.0",
        base_url=BASE,
        platform="windows-x64",
        opener=_fake_opener(
            {
                f"{BASE}/latest/download/release.json": evil_bytes,
                f"{BASE}/latest/download/release.json.sig": evil_sig,
            }
        ),
        signing_keys=(pub,),
    )
    with pytest.raises(UpdateError, match="não pertence"):
        updater_evil.check()

    # 4. Bad SHA-256 error message says "hash SHA-256", never "assinatura"
    bad_sha_manifest = {**manifest, "archive_sha256": "not-a-sha"}
    bad_sha_bytes = json.dumps(bad_sha_manifest).encode("utf-8")
    bad_sha_sig = sign_bytes(bad_sha_bytes, priv, key_id=pub.key_id).encode("ascii")
    updater_bad_sha = Updater(
        versions_root=tmp_path,
        current_version="0.13.0",
        base_url=BASE,
        platform="windows-x64",
        opener=_fake_opener(
            {
                f"{BASE}/latest/download/release.json": bad_sha_bytes,
                f"{BASE}/latest/download/release.json.sig": bad_sha_sig,
            }
        ),
        signing_keys=(pub,),
    )
    with pytest.raises(UpdateError) as exc_sha:
        updater_bad_sha.check()
    assert "hash SHA-256" in exc_sha.value.message
    assert "assinatura" not in exc_sha.value.message.lower()

    # 5. Tampered archive .sig discards downloaded file and fails with Ed25519 error
    dest = tmp_path / "dl.zip"
    updater_bad_arch_sig = Updater(
        versions_root=tmp_path,
        current_version="0.13.0",
        base_url=BASE,
        platform="windows-x64",
        opener=_fake_opener(
            {
                f"{BASE}/latest/download/release.json": manifest_bytes,
                f"{BASE}/latest/download/release.json.sig": manifest_sig,
                archive_url: archive_bytes,
                sig_url: b"v1:release-test:" + b"A" * 88,
            }
        ),
        signing_keys=(pub,),
    )
    rel = updater_bad_arch_sig.check()
    with pytest.raises(UpdateError, match="Ed25519"):
        updater_bad_arch_sig._download(rel, dest)
    assert not dest.exists()

    # 6. Valid manifest + archive + sig succeeds download verification
    updater_ok = Updater(
        versions_root=tmp_path,
        current_version="0.13.0",
        base_url=BASE,
        platform="windows-x64",
        opener=_fake_opener(
            {
                f"{BASE}/latest/download/release.json": manifest_bytes,
                f"{BASE}/latest/download/release.json.sig": manifest_sig,
                archive_url: archive_bytes,
                sig_url: archive_sig,
            }
        ),
        signing_keys=(pub,),
    )
    rel_ok = updater_ok.check()
    size = updater_ok._download(rel_ok, dest)
    assert size == len(archive_bytes)
    assert dest.is_file()


def test_updater_smoke_runs_self_check_in_isolated_temp_dir_without_database_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert SMOKE_TIMEOUT == 30.0
    assert SELF_CHECK_SMOKE_TIMEOUT == 45.0

    monkeypatch.setenv("DATABASE_URL", "sqlite+pysqlite:///C:/real-user-db/orin.db")
    captured_calls: list[tuple[list[str], dict[str, str] | None, float | None]] = []

    class _Completed:
        def __init__(self, stdout: str = "") -> None:
            self.returncode = 0
            self.stdout = stdout
            self.stderr = ""

    def _fake_run(cmd, **kwargs):
        captured_calls.append((list(cmd), kwargs.get("env"), kwargs.get("timeout")))
        if "--version" in cmd:
            return _Completed("orin 0.14.0 (installed)\n")
        return _Completed("backend self-check ok\n")

    monkeypatch.setattr("agentos.installation.updater.subprocess.run", _fake_run)
    version_dir = tmp_path / "0.14.0"
    (version_dir / "resources" / "runtime").mkdir(parents=True)
    updater = Updater(versions_root=tmp_path, current_version="0.13.0", platform="windows-x64")
    updater._smoke(version_dir, expected="0.14.0")

    assert len(captured_calls) == 2
    assert captured_calls[0][0][-1] == "--version"
    assert captured_calls[0][2] == SMOKE_TIMEOUT
    assert captured_calls[1][0][-3:] == ["internal-service", "backend", "--self-check"]
    assert captured_calls[1][2] == SELF_CHECK_SMOKE_TIMEOUT
    self_check_env = captured_calls[1][1]
    assert self_check_env is not None
    assert "DATABASE_URL" not in self_check_env
    assert "ORIN_DATA_DIR" in self_check_env
