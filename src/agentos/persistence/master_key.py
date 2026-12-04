"""Protected master key storage for Fernet provider encryption (DPAPI on Windows, keyring/0600 on POSIX) (R-63)."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import UTC, datetime
import os
from pathlib import Path
import shutil
from typing import Any, Mapping

from cryptography.fernet import Fernet

_KEYRING_SERVICE = "orin.master_key"
_KEYRING_ACCOUNT = "AGENTOS_PROVIDER_ENCRYPTION_KEY"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def protect_dpapi(data: bytes) -> bytes:
    """Encrypt ``data`` for the current Windows user via CryptProtectData."""
    if os.name != "nt":
        raise RuntimeError("DPAPI is only available on Windows")
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("data must be bytes")
    buf = ctypes.create_string_buffer(bytes(data), len(data))
    in_blob = _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "Orin Master Key",
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("CryptProtectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)


def unprotect_dpapi(blob: bytes) -> bytes:
    """Decrypt ``blob`` encrypted for the current Windows user via CryptUnprotectData."""
    if os.name != "nt":
        raise RuntimeError("DPAPI is only available on Windows")
    if not isinstance(blob, (bytes, bytearray)):
        raise TypeError("blob must be bytes")
    buf = ctypes.create_string_buffer(bytes(blob), len(blob))
    in_blob = _DATA_BLOB(len(blob), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("CryptUnprotectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)


def _resolve_data_dir(data_dir: Path | None = None) -> Path | None:
    if data_dir is not None:
        return Path(data_dir)
    env_dir = str(os.environ.get("ORIN_DATA_DIR") or "").strip()
    if env_dir:
        return Path(env_dir)
    return None


def master_key_path(data_dir: Path) -> Path:
    filename = "master.key.dpapi" if os.name == "nt" else "master.key"
    return Path(data_dir) / filename


def _try_keyring_get() -> str | None:
    try:
        import keyring  # type: ignore[import-not-found]
    except ImportError:
        return None
    try:
        value = keyring.get_password(_KEYRING_SERVICE, _KEYRING_ACCOUNT)
        return str(value).strip() if value and str(value).strip() else None
    except Exception:
        return None


def _try_keyring_set(key: str) -> bool:
    try:
        import keyring  # type: ignore[import-not-found]
    except ImportError:
        return False
    try:
        keyring.set_password(_KEYRING_SERVICE, _KEYRING_ACCOUNT, key)
        return True
    except Exception:
        return False


def save_master_key(key: str, *, data_dir: Path) -> Path:
    """Persist ``key`` using DPAPI on Windows or keyring + 0o600 fallback file on POSIX."""
    clean = str(key or "").strip()
    if not clean:
        raise ValueError("master key must not be empty")
    target = master_key_path(data_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        encrypted = protect_dpapi(clean.encode("utf-8"))
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_bytes(encrypted)
        os.replace(tmp, target)
        return target
    _try_keyring_set(clean)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(clean + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)
    os.chmod(target, 0o600)
    return target


def load_master_key(*, data_dir: Path | None = None) -> str | None:
    """Load the persisted master key if present, else return None."""
    resolved_dir = _resolve_data_dir(data_dir)
    if resolved_dir is not None:
        target = master_key_path(resolved_dir)
        if target.is_file():
            if os.name == "nt":
                return unprotect_dpapi(target.read_bytes()).decode("utf-8").strip() or None
            return target.read_text(encoding="utf-8").strip() or None
    if os.name != "nt":
        return _try_keyring_get()
    return None


def _strip_key_from_env_file(env_path: Path) -> Path | None:
    """Backup ``env_path`` to ``orin.env.bak.<ts>`` and remove plaintext AGENTOS_PROVIDER_ENCRYPTION_KEY."""
    if not env_path.is_file():
        return None
    raw_lines = env_path.read_text(encoding="utf-8").splitlines(keepends=True)
    has_key = any(
        line.lstrip().startswith("AGENTOS_PROVIDER_ENCRYPTION_KEY=")
        for line in raw_lines
    )
    if not has_key:
        return None
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup = env_path.with_name(f"{env_path.name}.bak.{stamp}")
    counter = 1
    while backup.exists():
        backup = env_path.with_name(f"{env_path.name}.bak.{stamp}.{counter}")
        counter += 1
    shutil.copy2(env_path, backup)
    filtered = [
        line
        for line in raw_lines
        if not line.lstrip().startswith("AGENTOS_PROVIDER_ENCRYPTION_KEY=")
    ]
    tmp = env_path.with_suffix(env_path.suffix + ".tmp")
    tmp.write_text("".join(filtered), encoding="utf-8")
    os.replace(tmp, env_path)
    if os.name != "nt":
        os.chmod(env_path, 0o600)
        os.chmod(backup, 0o600)
    return backup


def load_or_migrate_master_key(
    paths: Any,
    values: Mapping[str, str],
    *,
    env_files: tuple[Path, ...] = (),
    generate_if_missing: bool = True,
) -> str | None:
    """Resolve the master Fernet key: explicit env > protected store > migrate from orin.env > generate."""
    explicit_env = str(os.environ.get("AGENTOS_PROVIDER_ENCRYPTION_KEY") or "").strip()
    if explicit_env:
        return explicit_env

    data_dir = Path(getattr(paths, "data"))
    file_key = str(values.get("AGENTOS_PROVIDER_ENCRYPTION_KEY") or "").strip()
    stored = load_master_key(data_dir=data_dir)

    if file_key:
        effective = stored or file_key
        if not stored:
            save_master_key(file_key, data_dir=data_dir)
        for env_file in env_files:
            if env_file.name == "orin.env":
                _strip_key_from_env_file(env_file)
        return effective

    if stored:
        return stored

    if not generate_if_missing:
        return None

    generated = Fernet.generate_key().decode("ascii")
    save_master_key(generated, data_dir=data_dir)
    return generated


def resolve_instance_master_secret(
    *,
    required: bool = False,
    data_dir: Path | None = None,
) -> str | None:
    """Resolve the unified instance master secret in precedence order:
    ``AGENTOS_PROVIDER_ENCRYPTION_KEY`` -> ``APP_MASTER_KEY`` -> ``ORIN_MASTER_KEY`` -> ``load_master_key()``.
    """
    for env_name in ("AGENTOS_PROVIDER_ENCRYPTION_KEY", "APP_MASTER_KEY", "ORIN_MASTER_KEY"):
        candidate = str(os.environ.get(env_name) or "").strip()
        if candidate:
            return candidate
    try:
        stored = load_master_key(data_dir=data_dir)
    except Exception:
        stored = None
    if stored and str(stored).strip():
        return str(stored).strip()
    if required:
        raise ValueError(
            "instance master key is required (set AGENTOS_PROVIDER_ENCRYPTION_KEY, "
            "APP_MASTER_KEY, ORIN_MASTER_KEY, or provision master.key)"
        )
    return None


__all__ = [
    "load_master_key",
    "load_or_migrate_master_key",
    "master_key_path",
    "protect_dpapi",
    "resolve_instance_master_secret",
    "save_master_key",
    "unprotect_dpapi",
]
