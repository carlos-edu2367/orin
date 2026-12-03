from __future__ import annotations

import os
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from agentos.installation.paths import OrinPaths
from agentos.installation.profile import RuntimeProfile
from agentos.launcher.environment import load_environment, write_default_configuration
from agentos.persistence.master_key import (
    load_master_key,
    load_or_migrate_master_key,
    master_key_path,
    protect_dpapi,
    save_master_key,
    unprotect_dpapi,
)
from agentos.persistence.provider_secrets import MAX_PLAINTEXT_BYTES, ProviderSecretCipher


def _paths(tmp_path: Path) -> OrinPaths:
    return OrinPaths(
        tmp_path / "config",
        tmp_path / "data",
        tmp_path / "logs",
        tmp_path / "cache",
        tmp_path / "run",
    ).ensure()


def _profile(tmp_path: Path) -> RuntimeProfile:
    root = tmp_path / "install"
    (root / "web").mkdir(parents=True)
    (root / "web" / "index.html").write_text('<div id="root"></div>', encoding="utf-8")
    return RuntimeProfile("installed", root, "9.9.9", None)


@pytest.mark.skipif(os.name != "nt", reason="DPAPI só existe no Windows")
def test_dpapi_roundtrip_on_windows() -> None:
    secret = Fernet.generate_key()
    blob = protect_dpapi(secret)
    assert blob != secret
    assert unprotect_dpapi(blob) == secret


def test_write_default_configuration_never_writes_plaintext_key_and_boot_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("APP_MASTER_KEY", raising=False)
    paths, profile = _paths(tmp_path), _profile(tmp_path)

    env_path = write_default_configuration(paths.config / "orin.env")
    content = env_path.read_text(encoding="utf-8")
    assert "AGENTOS_PROVIDER_ENCRYPTION_KEY=" not in content

    loaded = load_environment(paths, profile)
    assert loaded.values["AGENTOS_PROVIDER_ENCRYPTION_KEY"]
    assert master_key_path(paths.data).is_file()
    assert load_master_key(data_dir=paths.data) == loaded.values["AGENTOS_PROVIDER_ENCRYPTION_KEY"]


def test_legacy_orin_env_key_migrates_with_backup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", raising=False)
    paths, profile = _paths(tmp_path), _profile(tmp_path)
    legacy_key = Fernet.generate_key().decode()
    env_file = paths.config / "orin.env"
    env_file.write_text(
        f"DATABASE_URL=sqlite+pysqlite:///orin.db\nAGENTOS_ENV=local\nLOCALHOST_TRUST_ENABLED=true\nAGENTOS_PROVIDER_ENCRYPTION_KEY={legacy_key}\n",
        encoding="utf-8",
    )

    loaded = load_environment(paths, profile)
    assert loaded.values["AGENTOS_PROVIDER_ENCRYPTION_KEY"] == legacy_key
    assert "AGENTOS_PROVIDER_ENCRYPTION_KEY=" not in env_file.read_text(encoding="utf-8")
    backups = list(paths.config.glob("orin.env.bak.*"))
    assert len(backups) == 1
    assert legacy_key in backups[0].read_text(encoding="utf-8")
    assert load_master_key(data_dir=paths.data) == legacy_key


def test_multifernet_rotation_passphrases_empty_segments_and_64k_utf8_cap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    k_old = Fernet.generate_key().decode()
    k_new = Fernet.generate_key().decode()
    c_old = ProviderSecretCipher(k_old)
    ct_old = c_old.encrypt("secret-v1")

    # MultiFernet with comma-separated keys decrypts old ciphertext and encrypts with new key
    c_rot = ProviderSecretCipher(f"{k_new},{k_old}")
    assert c_rot.decrypt(ct_old) == "secret-v1"
    ct_new = c_rot.encrypt("secret-v2")
    assert ProviderSecretCipher(k_new).decrypt(ct_new) == "secret-v2"

    # Passphrase != 44 bytes normalized via SHA-256 works in MultiFernet
    c_pass = ProviderSecretCipher("my-short-passphrase,second-passphrase")
    assert c_pass.decrypt(c_pass.encrypt("ok")) == "ok"

    # Empty segments are rejected
    for bad in ("", "   ", f",{k_new}", f"{k_new},", f"{k_new},,{k_old}"):
        with pytest.raises(ValueError):
            ProviderSecretCipher(bad, allow_ephemeral=False)

    # 64 KiB cap measured in UTF-8 bytes (multibyte chars count as > 1 byte)
    ok_64k = "a" * MAX_PLAINTEXT_BYTES
    assert c_rot.decrypt(c_rot.encrypt(ok_64k)) == ok_64k
    over_64k_ascii = "a" * (MAX_PLAINTEXT_BYTES + 1)
    with pytest.raises(ValueError):
        c_rot.encrypt(over_64k_ascii)
    # 32769 two-byte UTF-8 chars = 65538 bytes > 65536
    over_64k_utf8 = "é" * ((MAX_PLAINTEXT_BYTES // 2) + 1)
    assert len(over_64k_utf8) < MAX_PLAINTEXT_BYTES
    assert len(over_64k_utf8.encode("utf-8")) > MAX_PLAINTEXT_BYTES
    with pytest.raises(ValueError):
        c_rot.encrypt(over_64k_utf8)

    # required=True fails closed without env or stored master key
    monkeypatch.delenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("APP_MASTER_KEY", raising=False)
    monkeypatch.setenv("ORIN_DATA_DIR", str(tmp_path / "empty-data"))
    with pytest.raises(ValueError):
        ProviderSecretCipher.from_environment(required=True)

    # Saving master key allows from_environment(required=True) to recover it automatically
    save_master_key(k_new, data_dir=tmp_path / "empty-data")
    recovered = ProviderSecretCipher.from_environment(required=True)
    assert recovered.decrypt(ct_new) == "secret-v2"
