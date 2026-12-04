"""``orin server`` — VPS initialization, status, diagnostics, backup/restore, and terminal QR rendering."""
from __future__ import annotations

import argparse
from collections.abc import Mapping
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import sys
from typing import Any
from urllib.parse import urlparse

from agentos.accounts.setup import SetupTokens
from agentos.accounts.store import UserStore
from agentos.installation import OrinPaths
from agentos.persistence.master_key import (
    load_master_key,
    load_or_migrate_master_key,
    master_key_path,
)
from agentos.persistence.postgres.migrate import upgrade
from agentos.persistence.sqlite import create_local_engine, sqlite_url
from agentos.sandbox.manager import ProfileSandboxManager

from .db_backup import (
    BackupIntegrityError,
    DatabaseBackupError,
    backups_dir_for,
    check_free_space,
    current_alembic_revision,
    database_total_bytes,
    restore_verified_backup,
    sqlite_path_from_url,
    verify_sqlite_integrity,
)
from .environment import ConfigurationError, parse_env_file
from .probes import http_probe
from .ui import Console

SANDBOX_CHECK_BINARIES: tuple[str, ...] = (
    "bwrap",
    "podman",
    "pasta",
    "slirp4netns",
    "systemd-run",
    "prlimit",
)

# ---------------------------------------------------------------------------
# Compact pure-Python ISO/IEC 18004 QR Code encoder (Byte mode, ECC Level L,
# Versions 1-10, up to 271 UTF-8 bytes) + terminal ASCII/Unicode renderer.
# ---------------------------------------------------------------------------

# (version, total_data_codewords, ecc_per_block, [(count, data_cw), ...], align_centers)
_QR_VERSIONS_L: tuple[tuple[int, int, int, tuple[tuple[int, int], ...], tuple[int, ...]], ...] = (
    (1, 19, 7, ((1, 19),), ()),
    (2, 34, 10, ((1, 34),), (6, 18)),
    (3, 55, 15, ((1, 55),), (6, 22)),
    (4, 80, 20, ((1, 80),), (6, 26)),
    (5, 108, 26, ((1, 108),), (6, 30)),
    (6, 136, 18, ((2, 68),), (6, 34)),
    (7, 156, 20, ((2, 78),), (6, 22, 38)),
    (8, 194, 24, ((2, 97),), (6, 24, 42)),
    (9, 232, 30, ((2, 116),), (6, 26, 46)),
    (10, 274, 18, ((2, 68), (2, 69)), (6, 28, 50)),
)

_QR_VERSION_BITS: dict[int, int] = {
    7: 0x07C94,
    8: 0x085BC,
    9: 0x09A99,
    10: 0x0A4D3,
}


def _gf_mul(x: int, y: int) -> int:
    z = 0
    for i in range(7, -1, -1):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        if (y >> i) & 1:
            z ^= x
    return z


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    root = 1
    for _ in range(degree):
        nxt = [0] * (len(poly) + 1)
        for idx, coeff in enumerate(poly):
            nxt[idx] ^= coeff
            nxt[idx + 1] ^= _gf_mul(coeff, root)
        poly = nxt
        root = _gf_mul(root, 2)
    return poly[1:]


def _rs_remainder(data: list[int], degree: int) -> list[int]:
    gen = _rs_generator(degree)
    rem = [0] * degree
    for byte in data:
        factor = byte ^ rem.pop(0)
        rem.append(0)
        if factor:
            for idx, coeff in enumerate(gen):
                rem[idx] ^= _gf_mul(coeff, factor)
    return rem


def _qr_format_bits(mask: int) -> int:
    # ECC Level L = 0b01
    data = (0b01 << 3) | (mask & 0x7)
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return ((data << 10) | rem) ^ 0x5412


def _select_qr_version(byte_len: int) -> tuple[int, int, int, tuple[tuple[int, int], ...], tuple[int, ...]] | None:
    for entry in _QR_VERSIONS_L:
        version, total_data, _, _, _ = entry
        header_bits = 4 + (8 if version <= 9 else 16)
        max_bytes = (total_data * 8 - header_bits) // 8
        if byte_len <= max_bytes:
            return entry
    return None


def _build_qr_matrix(text: str) -> list[list[bool]] | None:
    raw = text.encode("utf-8")
    spec = _select_qr_version(len(raw))
    if spec is None:
        return None
    version, total_data, ecc_len, block_groups, align_centers = spec
    size = 17 + 4 * version

    # Encode bit stream: mode 0100 (byte), length, payload, terminator, pad bytes.
    bits: list[int] = []

    def _append_bits(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    _append_bits(0b0100, 4)
    _append_bits(len(raw), 8 if version <= 9 else 16)
    for byte in raw:
        _append_bits(byte, 8)
    capacity_bits = total_data * 8
    terminator = min(4, capacity_bits - len(bits))
    _append_bits(0, terminator)
    while len(bits) % 8 != 0:
        bits.append(0)

    data_codewords: list[int] = []
    for idx in range(0, len(bits), 8):
        val = 0
        for bit in bits[idx : idx + 8]:
            val = (val << 1) | bit
        data_codewords.append(val)

    pad_cycle = (0xEC, 0x11)
    pad_idx = 0
    while len(data_codewords) < total_data:
        data_codewords.append(pad_cycle[pad_idx])
        pad_idx ^= 1

    # Split into RS blocks and interleave data + ECC codewords.
    data_blocks: list[list[int]] = []
    ecc_blocks: list[list[int]] = []
    cursor = 0
    for count, block_len in block_groups:
        for _ in range(count):
            chunk = data_codewords[cursor : cursor + block_len]
            cursor += block_len
            data_blocks.append(chunk)
            ecc_blocks.append(_rs_remainder(chunk, ecc_len))

    interleaved: list[int] = []
    max_data_len = max(len(b) for b in data_blocks)
    for idx in range(max_data_len):
        for block in data_blocks:
            if idx < len(block):
                interleaved.append(block[idx])
    for idx in range(ecc_len):
        for block in ecc_blocks:
            interleaved.append(block[idx])

    code_bits: list[int] = []
    for cw in interleaved:
        for shift in range(7, -1, -1):
            code_bits.append((cw >> shift) & 1)

    # Prepare function pattern matrix.
    modules: list[list[bool]] = [[False] * size for _ in range(size)]
    is_function: list[list[bool]] = [[False] * size for _ in range(size)]

    def _set_func(x: int, y: int, dark: bool) -> None:
        if 0 <= x < size and 0 <= y < size:
            modules[y][x] = dark
            is_function[y][x] = True

    def _draw_finder(cx: int, cy: int) -> None:
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                dist = max(abs(dx), abs(dy))
                _set_func(cx + dx, cy + dy, dist != 2 and dist != 4)

    _draw_finder(3, 3)
    _draw_finder(size - 4, 3)
    _draw_finder(3, size - 4)

    for i in range(size):
        if not is_function[6][i]:
            _set_func(i, 6, i % 2 == 0)
        if not is_function[i][6]:
            _set_func(6, i, i % 2 == 0)

    for cy in align_centers:
        for cx in align_centers:
            if (cx == 6 and cy == 6) or (cx == 6 and cy == align_centers[-1]) or (cx == align_centers[-1] and cy == 6):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    _set_func(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)

    # Reserve format info cells + dark module.
    for i in range(9):
        if i != 6:
            _set_func(8, i, False)
            _set_func(i, 8, False)
    for i in range(8):
        _set_func(size - 1 - i, 8, False)
        _set_func(8, size - 1 - i, False)
    _set_func(8, size - 8, True)

    if version in _QR_VERSION_BITS:
        vbits = _QR_VERSION_BITS[version]
        for i in range(18):
            dark = bool((vbits >> i) & 1)
            a = size - 11 + (i % 3)
            b = i // 3
            _set_func(a, b, dark)
            _set_func(b, a, dark)

    # Place data bits in zigzag columns right-to-left.
    bit_idx = 0
    upward = True
    col = size - 1
    while col >= 1:
        if col == 6:
            col -= 1
        row_range = range(size - 1, -1, -1) if upward else range(size)
        for row in row_range:
            for dx in (0, -1):
                x = col + dx
                if not is_function[row][x]:
                    modules[row][x] = bool(code_bits[bit_idx]) if bit_idx < len(code_bits) else False
                    bit_idx += 1
        col -= 2
        upward = not upward

    def _mask_bit(mask_id: int, x: int, y: int) -> bool:
        if mask_id == 0:
            return (x + y) % 2 == 0
        if mask_id == 1:
            return y % 2 == 0
        if mask_id == 2:
            return x % 3 == 0
        if mask_id == 3:
            return (x + y) % 3 == 0
        if mask_id == 4:
            return (y // 2 + x // 3) % 2 == 0
        if mask_id == 5:
            return (x * y) % 2 + (x * y) % 3 == 0
        if mask_id == 6:
            return ((x * y) % 2 + (x * y) % 3) % 2 == 0
        return ((x + y) % 2 + (x * y) % 3) % 2 == 0

    def _apply_format(grid: list[list[bool]], mask_id: int) -> None:
        fbits = _qr_format_bits(mask_id)
        for i in range(6):
            grid[i][8] = bool((fbits >> i) & 1)
        grid[7][8] = bool((fbits >> 6) & 1)
        grid[8][8] = bool((fbits >> 7) & 1)
        grid[8][7] = bool((fbits >> 8) & 1)
        for i in range(9, 15):
            grid[8][14 - i] = bool((fbits >> i) & 1)
        for i in range(8):
            grid[8][size - 1 - i] = bool((fbits >> i) & 1)
        for i in range(8, 15):
            grid[size - 15 + i][8] = bool((fbits >> i) & 1)
        grid[size - 8][8] = True

    def _penalty(grid: list[list[bool]]) -> int:
        score = 0
        for row in grid:
            run = 1
            for idx in range(1, size):
                if row[idx] == row[idx - 1]:
                    run += 1
                else:
                    if run >= 5:
                        score += run - 2
                    run = 1
            if run >= 5:
                score += run - 2
        for x in range(size):
            run = 1
            for y in range(1, size):
                if grid[y][x] == grid[y - 1][x]:
                    run += 1
                else:
                    if run >= 5:
                        score += run - 2
                    run = 1
            if run >= 5:
                score += run - 2
        for y in range(size - 1):
            for x in range(size - 1):
                color = grid[y][x]
                if color == grid[y][x + 1] == grid[y + 1][x] == grid[y + 1][x + 1]:
                    score += 3
        dark = sum(1 for row in grid for cell in row if cell)
        ratio = abs(dark * 100 // (size * size) - 50) // 5
        score += ratio * 10
        return score

    best_grid: list[list[bool]] | None = None
    best_score = 10**9
    for mask_id in range(8):
        candidate = [
            [
                (not modules[y][x] if (not is_function[y][x] and _mask_bit(mask_id, x, y)) else modules[y][x])
                for x in range(size)
            ]
            for y in range(size)
        ]
        _apply_format(candidate, mask_id)
        score = _penalty(candidate)
        if score < best_score:
            best_score = score
            best_grid = candidate
    return best_grid


def _stdout_supports_unicode() -> bool:
    encoding = str(getattr(sys.stdout, "encoding", "") or "").lower()
    return "utf" in encoding


def render_qr_ascii(
    payload: str,
    *,
    use_unicode: bool | None = None,
    border: int = 2,
) -> str:
    """Render ``payload`` as a scannable terminal QR code (pure Python, zero deps).

    Uses Unicode half-blocks (``█``, ``▀``, ``▄``, space) when UTF-8 is available,
    ASCII ``##``/``  `` otherwise, and falls back to a clean bordered box for
    payloads exceeding Version 10 capacity (>271 UTF-8 bytes).
    """
    clean = str(payload or "").strip()
    if not clean:
        return ""
    matrix = _build_qr_matrix(clean)
    if matrix is None:
        inner = f" {clean} "
        bar = "+" + "-" * len(inner) + "+"
        return "\n".join((bar, f"|{inner}|", bar))

    pad = max(1, int(border))
    size = len(matrix)
    padded: list[list[bool]] = []
    blank_row = [False] * (size + 2 * pad)
    for _ in range(pad):
        padded.append(list(blank_row))
    for row in matrix:
        padded.append([False] * pad + list(row) + [False] * pad)
    for _ in range(pad):
        padded.append(list(blank_row))

    unicode_mode = _stdout_supports_unicode() if use_unicode is None else bool(use_unicode)
    lines: list[str] = []
    if unicode_mode:
        if len(padded) % 2 == 1:
            padded.append(list(blank_row))
        for y in range(0, len(padded), 2):
            top = padded[y]
            bot = padded[y + 1]
            chars: list[str] = []
            for t, b in zip(top, bot, strict=True):
                if t and b:
                    chars.append("\u2588")
                elif t and not b:
                    chars.append("\u2580")
                elif not t and b:
                    chars.append("\u2584")
                else:
                    chars.append(" ")
            lines.append("".join(chars))
    else:
        for row in padded:
            lines.append("".join("##" if cell else "  " for cell in row))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Environment / DB helpers for server operations
# ---------------------------------------------------------------------------

def _server_env_file(paths: OrinPaths) -> Path:
    return paths.config / "orin.env"


def _load_effective_server_values(paths: OrinPaths) -> dict[str, str]:
    values: dict[str, str] = {}
    env_file = _server_env_file(paths)
    if env_file.is_file():
        try:
            values.update(parse_env_file(env_file))
        except ConfigurationError:
            pass
    values.update(os.environ)
    return values


def _write_server_env(path: Path, updates: Mapping[str, str]) -> Path:
    """Create or update ``orin.env`` preserving extra user keys and never writing master keys."""
    existing_lines: list[str] = []
    if path.is_file():
        existing_lines = path.read_text(encoding="utf-8-sig").splitlines()

    filtered_updates = {
        str(k).strip(): str(v).strip()
        for k, v in updates.items()
        if str(k).strip() and str(k).strip() != "AGENTOS_PROVIDER_ENCRYPTION_KEY"
    }
    written_keys: set[str] = set()
    output_lines: list[str] = []

    if not existing_lines:
        output_lines.extend(
            [
                "# Orin server configuration. Managed by `orin server init`.",
                "# Master encryption keys are stored separately in master.key (0600) or keyring.",
            ]
        )

    for line in existing_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            output_lines.append(line)
            continue
        key, _, _val = stripped.partition("=")
        clean_key = key.strip()
        if clean_key == "AGENTOS_PROVIDER_ENCRYPTION_KEY":
            # Never keep plaintext master key inside orin.env.
            continue
        if clean_key in filtered_updates:
            output_lines.append(f"{clean_key}={filtered_updates[clean_key]}")
            written_keys.add(clean_key)
        else:
            output_lines.append(line)

    for key, val in filtered_updates.items():
        if key not in written_keys:
            output_lines.append(f"{key}={val}")

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text("\n".join(output_lines) + "\n", encoding="utf-8")
    if os.name != "nt":
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    if os.name != "nt":
        os.chmod(path, 0o600)
    return path


def _resolve_db_url_and_path(paths: OrinPaths, values: Mapping[str, str] | None = None) -> tuple[str, Path]:
    env_values = _load_effective_server_values(paths) if values is None else values
    raw_url = str(env_values.get("DATABASE_URL") or "").strip()
    if raw_url:
        parsed = sqlite_path_from_url(raw_url)
        if parsed is not None:
            return raw_url, parsed
    default_path = paths.data / "orin.db"
    return sqlite_url(default_path), default_path


def _quick_check_sqlite(db_path: Path) -> tuple[str, str]:
    if not db_path.is_file():
        return "missing", "database file does not exist yet"
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        try:
            rows = conn.execute("PRAGMA quick_check").fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return "error", str(exc)
    if rows == [("ok",)]:
        return "ok", "ok"
    return "error", "; ".join(str(r[0]) for r in rows)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Core operations: init, status, doctor, backup
# ---------------------------------------------------------------------------

def server_init(
    paths: OrinPaths,
    *,
    public_url: str | None = None,
    host: str = "127.0.0.1",
    port: int = 49200,
    trusted_proxies: str = "127.0.0.1",
    sandbox_mode: str = "auto",
    non_interactive: bool = False,
) -> dict[str, Any]:
    """Provision server paths, master key, ``orin.env``, migrations, and initial setup token."""
    paths.ensure()
    env_file = _server_env_file(paths)
    existing_values = parse_env_file(env_file) if env_file.is_file() else {}

    resolved_url = (public_url or "").strip()
    if not resolved_url:
        resolved_url = str(os.environ.get("ORIN_PUBLIC_URL") or existing_values.get("ORIN_PUBLIC_URL") or "").strip()
    if not resolved_url and not non_interactive and sys.stdin.isatty():
        try:
            entered = input(f"Public URL [http://{host}:{port}]: ").strip()
            resolved_url = entered
        except EOFError:
            resolved_url = ""
    if not resolved_url:
        resolved_url = f"http://{host}:{port}"
    resolved_url = resolved_url.rstrip("/")

    # Ensure persistent master key (DPAPI on Windows, 0600 master.key on POSIX).
    load_or_migrate_master_key(
        paths,
        existing_values,
        env_files=(env_file,) if env_file.is_file() else (),
        generate_if_missing=True,
    )

    db_url = str(os.environ.get("DATABASE_URL") or existing_values.get("DATABASE_URL") or "").strip()
    if not db_url:
        db_url = sqlite_url(paths.data / "orin.db")

    _write_server_env(
        env_file,
        {
            "DATABASE_URL": db_url,
            "AGENTOS_ENV": "production",
            "ORIN_MODE": "server",
            "ORIN_PUBLIC_URL": resolved_url,
            "ORIN_BACKEND_HOST": str(host),
            "ORIN_BACKEND_PORT": str(int(port)),
            "ORIN_TRUSTED_PROXIES": str(trusted_proxies),
            "ORIN_SANDBOX_MODE": str(sandbox_mode),
            "ORIN_REQUIRE_SANDBOX": "1",
            "LOCALHOST_TRUST_ENABLED": "false",
        },
    )

    engine = create_local_engine(db_url)
    try:
        upgrade(engine)
        users = UserStore(engine)
        setup_token = SetupTokens(engine).issue_if_needed(users)
        user_count = users.count()
    finally:
        engine.dispose()

    _, db_path = _resolve_db_url_and_path(paths, {"DATABASE_URL": db_url})
    setup_url = f"{resolved_url}/setup?token={setup_token}" if setup_token else None
    qr_ascii = render_qr_ascii(setup_url) if setup_url else None

    return {
        "ok": True,
        "env_file": str(env_file),
        "data_dir": str(paths.data),
        "database_path": str(db_path),
        "master_key_path": str(master_key_path(paths.data)),
        "public_url": resolved_url,
        "host": str(host),
        "port": int(port),
        "trusted_proxies": str(trusted_proxies),
        "sandbox_mode": str(sandbox_mode),
        "alembic_revision": current_alembic_revision(db_path),
        "users_count": user_count,
        "setup_required": setup_token is not None,
        "setup_token": setup_token,
        "setup_url": setup_url,
        "qr_ascii": qr_ascii,
    }


def _sandbox_summary(paths: OrinPaths, values: Mapping[str, str]) -> dict[str, Any]:
    requested_mode = str(values.get("ORIN_SANDBOX_MODE") or "auto").strip()
    try:
        manager = ProfileSandboxManager(mode=requested_mode, paths=paths, env=values)
        result = manager.self_test()
        return {
            "ok": bool(result.ok),
            "mode": result.mode.value,
            "network_backend": result.network_backend.value,
            "checks": dict(result.checks),
            "diagnostics": list(result.diagnostics),
            "remediation": result.remediation,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "mode": requested_mode,
            "network_backend": "disabled",
            "checks": {},
            "diagnostics": [f"sandbox probe failed: {exc}"],
            "remediation": "Verify bubblewrap/podman installation and kernel unprivileged user namespaces.",
        }


def server_status(paths: OrinPaths, *, probe_health: bool = True) -> dict[str, Any]:
    """Collect a structured health and state snapshot of the Orin server installation."""
    values = _load_effective_server_values(paths)
    env_file = _server_env_file(paths)
    db_url, db_path = _resolve_db_url_and_path(paths, values)
    integrity_status, integrity_detail = _quick_check_sqlite(db_path)
    alembic_rev = current_alembic_revision(db_path)

    users_summary = {"total": 0, "active": 0, "admins": 0}
    if db_path.is_file() and integrity_status == "ok":
        engine = create_local_engine(db_url)
        try:
            all_users = UserStore(engine).list()
            users_summary = {
                "total": len(all_users),
                "active": sum(1 for u in all_users if u.active),
                "admins": sum(1 for u in all_users if u.active and u.is_admin),
            }
        except Exception:
            pass
        finally:
            engine.dispose()

    host = str(values.get("ORIN_BACKEND_HOST") or "127.0.0.1").strip()
    port = int(str(values.get("ORIN_BACKEND_PORT") or "49200").strip() or 49200)
    probe_host = "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host
    health_url = f"http://{probe_host}:{port}/healthz"
    if probe_health:
        probe = http_probe(health_url, timeout=1.5)
        health_info = {"reachable": bool(probe.ok), "url": health_url, "detail": probe.detail}
    else:
        health_info = {"reachable": False, "url": health_url, "detail": "skipped"}

    sandbox_info = _sandbox_summary(paths, values)

    return {
        "mode": str(values.get("ORIN_MODE") or "local").strip().lower(),
        "public_url": str(values.get("ORIN_PUBLIC_URL") or "").strip() or None,
        "listen": f"{host}:{port}",
        "data_dir": str(paths.data),
        "config_file": str(env_file),
        "config_exists": env_file.is_file(),
        "alembic_revision": alembic_rev,
        "users": users_summary,
        "database": {
            "path": str(db_path),
            "exists": db_path.is_file(),
            "size_bytes": database_total_bytes(db_path) if db_path.is_file() else 0,
            "integrity": integrity_status,
            "detail": integrity_detail,
        },
        "sandbox": {
            "ok": sandbox_info["ok"],
            "mode": sandbox_info["mode"],
            "network_backend": sandbox_info["network_backend"],
            "checks": sandbox_info["checks"],
            "remediation": sandbox_info["remediation"],
        },
        "health_probe": health_info,
    }


def server_doctor(paths: OrinPaths) -> dict[str, Any]:
    """Run actionable server readiness and security checks."""
    values = _load_effective_server_values(paths)
    env_file = _server_env_file(paths)
    checks: list[dict[str, Any]] = []

    # 1. Master key presence & permissions
    key_file = master_key_path(paths.data)
    env_key = str(values.get("AGENTOS_PROVIDER_ENCRYPTION_KEY") or values.get("ORIN_MASTER_KEY") or "").strip()
    stored_key = None
    try:
        stored_key = load_master_key(data_dir=paths.data)
    except Exception:
        stored_key = None

    if key_file.is_file():
        if os.name != "nt":
            mode = stat.S_IMODE(key_file.stat().st_mode)
            if mode & 0o077:
                checks.append(
                    {
                        "name": "master_key",
                        "status": "fail",
                        "detail": f"{key_file} permissions are {oct(mode)} (too permissive)",
                        "remediation": f"Run: chmod 600 {key_file}",
                    }
                )
            else:
                checks.append(
                    {
                        "name": "master_key",
                        "status": "ok",
                        "detail": f"{key_file} present with permissions {oct(mode)}",
                        "remediation": None,
                    }
                )
        else:
            checks.append(
                {
                    "name": "master_key",
                    "status": "ok",
                    "detail": f"{key_file} present (DPAPI protected)",
                    "remediation": None,
                }
            )
    elif env_key or stored_key:
        checks.append(
            {
                "name": "master_key",
                "status": "ok",
                "detail": "master key available via environment/keyring",
                "remediation": None,
            }
        )
    else:
        checks.append(
            {
                "name": "master_key",
                "status": "fail",
                "detail": f"master key not found at {key_file}",
                "remediation": "Run `orin server init` to provision a protected master key.",
            }
        )

    # 2. Disk space
    target_for_disk = paths.data if paths.data.exists() else paths.data.parent
    try:
        usage = shutil.disk_usage(target_for_disk if target_for_disk.exists() else Path.cwd())
        free_gb = usage.free / (1024**3)
        if usage.free < 512 * 1024 * 1024:
            disk_status = "fail"
            disk_remediation = "Free disk space on the Orin data volume (at least 2 GB recommended)."
        elif usage.free < 2 * 1024**3:
            disk_status = "warn"
            disk_remediation = "Low disk space (< 2 GB free); consider expanding the VPS volume."
        else:
            disk_status = "ok"
            disk_remediation = None
        checks.append(
            {
                "name": "disk_space",
                "status": disk_status,
                "detail": f"{free_gb:.2f} GB free on {paths.data}",
                "free_bytes": usage.free,
                "remediation": disk_remediation,
            }
        )
    except OSError as exc:
        checks.append(
            {
                "name": "disk_space",
                "status": "warn",
                "detail": f"unable to inspect disk usage: {exc}",
                "remediation": f"Ensure {paths.data} exists and is readable.",
            }
        )

    # 3. ORIN_PUBLIC_URL HTTPS check
    public_url = str(values.get("ORIN_PUBLIC_URL") or "").strip()
    if not public_url:
        checks.append(
            {
                "name": "public_url",
                "status": "fail",
                "detail": "ORIN_PUBLIC_URL is not configured",
                "remediation": "Run `orin server init --public-url https://orin.yourdomain.com`.",
            }
        )
    else:
        parsed_url = urlparse(public_url)
        if parsed_url.scheme == "https" and parsed_url.netloc:
            checks.append(
                {
                    "name": "public_url",
                    "status": "ok",
                    "detail": f"HTTPS enabled ({public_url})",
                    "remediation": None,
                }
            )
        else:
            checks.append(
                {
                    "name": "public_url",
                    "status": "warn",
                    "detail": f"ORIN_PUBLIC_URL is not HTTPS ({public_url})",
                    "remediation": "Put Orin behind Caddy/TLS and set ORIN_PUBLIC_URL=https://<domain>.",
                }
            )

    # 4. Server env hardening
    trust_val = str(values.get("LOCALHOST_TRUST_ENABLED") or "").strip().lower()
    if not env_file.is_file():
        checks.append(
            {
                "name": "env_config",
                "status": "warn",
                "detail": f"{env_file} does not exist yet",
                "remediation": "Run `orin server init` to generate server configuration.",
            }
        )
    elif trust_val in {"1", "true", "yes", "on"}:
        checks.append(
            {
                "name": "env_config",
                "status": "fail",
                "detail": "LOCALHOST_TRUST_ENABLED is enabled in server configuration",
                "remediation": "Set LOCALHOST_TRUST_ENABLED=false in orin.env.",
            }
        )
    else:
        checks.append(
            {
                "name": "env_config",
                "status": "ok",
                "detail": f"{env_file} configured with LOCALHOST_TRUST_ENABLED=false",
                "remediation": None,
            }
        )

    # 5. Database integrity & Alembic revision
    _, db_path = _resolve_db_url_and_path(paths, values)
    db_status, db_detail = _quick_check_sqlite(db_path)
    alembic_rev = current_alembic_revision(db_path)
    if db_status == "ok":
        checks.append(
            {
                "name": "database",
                "status": "ok",
                "detail": f"SQLite quick_check ok (revision={alembic_rev or 'unknown'}, bytes={database_total_bytes(db_path)})",
                "remediation": None,
            }
        )
    elif db_status == "missing":
        checks.append(
            {
                "name": "database",
                "status": "warn",
                "detail": f"database file not created yet ({db_path})",
                "remediation": "Run `orin server init` to initialize and migrate the database.",
            }
        )
    else:
        checks.append(
            {
                "name": "database",
                "status": "fail",
                "detail": f"SQLite integrity check failed: {db_detail}",
                "remediation": "Restore from a verified backup using `orin server backup --restore <path> --yes`.",
            }
        )

    # 6. Sandbox binaries inventory
    binaries = {name: shutil.which(name) for name in SANDBOX_CHECK_BINARIES}
    has_isolator = bool(binaries["bwrap"] or binaries["podman"])
    has_net_backend = bool(binaries["pasta"] or binaries["slirp4netns"])
    if sys.platform != "linux":
        checks.append(
            {
                "name": "sandbox_binaries",
                "status": "warn",
                "detail": f"host platform is {sys.platform}; Linux sandbox binaries are required on VPS",
                "binaries": binaries,
                "remediation": "Deploy on Linux (Ubuntu 22.04/24.04 or Debian 12+) with bubblewrap and passt/slirp4netns.",
            }
        )
    elif has_isolator and has_net_backend:
        checks.append(
            {
                "name": "sandbox_binaries",
                "status": "ok",
                "detail": "sandbox isolator and user-mode network binaries found",
                "binaries": binaries,
                "remediation": None,
            }
        )
    else:
        missing = []
        if not has_isolator:
            missing.append("bubblewrap (bwrap) or podman")
        if not has_net_backend:
            missing.append("passt (pasta) or slirp4netns")
        checks.append(
            {
                "name": "sandbox_binaries",
                "status": "fail",
                "detail": f"missing sandbox binaries: {', '.join(missing)}",
                "binaries": binaries,
                "remediation": "Install with: sudo apt-get install -y bubblewrap passt slirp4netns uidmap",
            }
        )

    # 7. ProfileSandboxManager.self_test()
    sandbox_res = _sandbox_summary(paths, values)
    if sandbox_res["ok"]:
        checks.append(
            {
                "name": "sandbox_selftest",
                "status": "ok",
                "detail": f"self-test passed (mode={sandbox_res['mode']}, network={sandbox_res['network_backend']})",
                "sandbox": sandbox_res,
                "remediation": None,
            }
        )
    else:
        st_status = "warn" if sys.platform != "linux" else "fail"
        checks.append(
            {
                "name": "sandbox_selftest",
                "status": st_status,
                "detail": "; ".join(sandbox_res["diagnostics"]) or "sandbox self-test failed",
                "sandbox": sandbox_res,
                "remediation": sandbox_res["remediation"],
            }
        )

    has_fail = any(item["status"] == "fail" for item in checks)
    return {
        "ok": not has_fail,
        "platform": sys.platform,
        "data_dir": str(paths.data),
        "checks": checks,
    }


def _manifest_path_for(backup_path: Path) -> Path:
    return backup_path.with_name(f"{backup_path.name}.manifest.json")


def server_backup_now(paths: OrinPaths, *, output: Path | None = None) -> dict[str, Any]:
    """Create a WAL-consistent verified SQLite backup with a JSON manifest."""
    paths.ensure()
    values = _load_effective_server_values(paths)
    _, db_path = _resolve_db_url_and_path(paths, values)
    if not db_path.is_file():
        raise DatabaseBackupError(f"SQLite database not found at {db_path}")

    now = datetime.now(UTC)
    stamp = now.strftime("%Y%m%dT%H%M%S") + f"-{now.microsecond:06d}Z"
    if output is not None:
        final_path = Path(output).expanduser().resolve()
        target_dir = final_path.parent
    else:
        target_dir = backups_dir_for(db_path)
        final_path = target_dir / f"orin-server-{stamp}.sqlite"

    target_dir.mkdir(parents=True, exist_ok=True)
    check_free_space(target_dir, database_total_bytes(db_path))

    part_path = final_path.with_name(f".{final_path.name}.{os.getpid()}.part")
    try:
        src = sqlite3.connect(str(db_path))
        try:
            dst = sqlite3.connect(str(part_path))
            try:
                src.backup(dst, pages=256)
            finally:
                dst.close()
        finally:
            src.close()
        verify_sqlite_integrity(part_path)
        os.replace(part_path, final_path)
    except Exception as exc:
        part_path.unlink(missing_ok=True)
        if isinstance(exc, (DatabaseBackupError, BackupIntegrityError)):
            raise
        raise DatabaseBackupError(f"Failed to create SQLite backup: {exc}") from exc

    manifest = {
        "backup_path": str(final_path),
        "name": final_path.name,
        "created_at": now.isoformat(),
        "alembic_revision": current_alembic_revision(final_path),
        "size_bytes": final_path.stat().st_size,
        "integrity": "ok",
        "sha256": _sha256_file(final_path),
    }
    manifest_file = _manifest_path_for(final_path)
    manifest_tmp = manifest_file.with_name(f".{manifest_file.name}.{os.getpid()}.tmp")
    manifest_tmp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    os.replace(manifest_tmp, manifest_file)
    manifest["manifest_path"] = str(manifest_file)
    return manifest


def server_backup_list(paths: OrinPaths) -> list[dict[str, Any]]:
    """List verified SQLite backups inside ``<data>/backups`` newest first."""
    values = _load_effective_server_values(paths)
    _, db_path = _resolve_db_url_and_path(paths, values)
    target_dir = backups_dir_for(db_path)
    if not target_dir.is_dir():
        return []

    candidates = [
        item
        for item in target_dir.iterdir()
        if item.is_file() and item.suffix == ".sqlite" and not item.name.startswith(".")
    ]
    candidates.sort(key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)
    entries: list[dict[str, Any]] = []
    for item in candidates:
        meta: dict[str, Any] = {}
        for sidecar in (_manifest_path_for(item), item.with_name(f"{item.name}.meta.json")):
            if sidecar.is_file():
                try:
                    parsed = json.loads(sidecar.read_text(encoding="utf-8"))
                    if isinstance(parsed, dict):
                        meta = parsed
                        break
                except (OSError, ValueError):
                    continue
        entries.append(
            {
                "path": str(item),
                "name": item.name,
                "created_at": meta.get("created_at") or datetime.fromtimestamp(item.stat().st_mtime, tz=UTC).isoformat(),
                "alembic_revision": meta.get("alembic_revision") or current_alembic_revision(item),
                "size_bytes": int(meta.get("size_bytes") or item.stat().st_size),
                "integrity": meta.get("integrity") or "unknown",
                "sha256": meta.get("sha256"),
            }
        )
    return entries


def server_backup_restore(paths: OrinPaths, backup_path: Path, *, yes: bool = False) -> dict[str, Any]:
    """Safely restore a verified SQLite backup, creating a pre-restore snapshot first."""
    if not yes:
        raise ValueError("Refusing to restore database without --yes confirmation.")
    resolved_backup = Path(backup_path).expanduser().resolve()
    if not resolved_backup.is_file():
        raise DatabaseBackupError(f"Backup file not found: {resolved_backup}")
    verify_sqlite_integrity(resolved_backup)

    paths.ensure()
    values = _load_effective_server_values(paths)
    _, db_path = _resolve_db_url_and_path(paths, values)

    pre_restore_snapshot: str | None = None
    if db_path.is_file():
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S-%fZ")
        snap_target = backups_dir_for(db_path) / f"orin-pre-restore-{stamp}.sqlite"
        snap_info = server_backup_now(paths, output=snap_target)
        pre_restore_snapshot = str(snap_info["backup_path"])

    restore_verified_backup(db_path, resolved_backup, keep_pre_restore=False)
    return {
        "ok": True,
        "restored_from": str(resolved_backup),
        "database_path": str(db_path),
        "pre_restore_backup": pre_restore_snapshot,
        "alembic_revision": current_alembic_revision(db_path),
    }


# ---------------------------------------------------------------------------
# Argparse wiring + CLI entrypoint
# ---------------------------------------------------------------------------

def add_server_parser(commands: argparse._SubParsersAction) -> None:
    server = commands.add_parser("server", help="provision, inspect, diagnose, and back up an Orin VPS server")
    sub = server.add_subparsers(dest="server_command", metavar="action", required=True)

    init_p = sub.add_parser("init", help="initialize server configuration, master key, migrations, and setup link")
    init_p.add_argument("--public-url", default=None, help="public HTTPS URL (e.g. https://orin.example.com)")
    init_p.add_argument("--host", default="127.0.0.1", help="bind host (default 127.0.0.1)")
    init_p.add_argument("--port", type=int, default=49200, help="bind port (default 49200)")
    init_p.add_argument("--trusted-proxies", default="127.0.0.1", help="trusted reverse-proxy IPs (default 127.0.0.1)")
    init_p.add_argument("--sandbox-mode", choices=("auto", "bwrap", "podman"), default="auto", help="per-profile sandbox backend")
    init_p.add_argument("--non-interactive", action="store_true", help="do not prompt on stdin")
    init_p.add_argument("--json", action="store_true", help="print structured JSON")

    status_p = sub.add_parser("status", help="show server mode, database, users, sandbox, and health probe")
    status_p.add_argument("--json", action="store_true", help="print structured JSON")

    doctor_p = sub.add_parser("doctor", help="run server security, disk, HTTPS, and sandbox diagnostics")
    doctor_p.add_argument("--json", action="store_true", help="print structured JSON")

    backup_p = sub.add_parser("backup", help="create, list, or restore verified SQLite backups")
    backup_p.add_argument("--now", action="store_true", help="create a consistent online SQLite backup now")
    backup_p.add_argument("--output", default=None, help="destination file path when using --now")
    backup_p.add_argument("--list", dest="list_backups", action="store_true", help="list available backups")
    backup_p.add_argument("--restore", metavar="PATH", default=None, help="restore database from backup PATH")
    backup_p.add_argument("--yes", action="store_true", help="confirm destructive restore operation")
    backup_p.add_argument("--json", action="store_true", help="print structured JSON")


def _emit_json(payload: object) -> None:
    sys.stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


def command_server(arguments: argparse.Namespace, paths: OrinPaths, console: Console) -> int:
    action = getattr(arguments, "server_command", None)
    as_json = bool(getattr(arguments, "json", False))

    if action == "init":
        result = server_init(
            paths,
            public_url=getattr(arguments, "public_url", None),
            host=str(getattr(arguments, "host", "127.0.0.1")),
            port=int(getattr(arguments, "port", 49200)),
            trusted_proxies=str(getattr(arguments, "trusted_proxies", "127.0.0.1")),
            sandbox_mode=str(getattr(arguments, "sandbox_mode", "auto")),
            non_interactive=bool(getattr(arguments, "non_interactive", False)),
        )
        if as_json:
            _emit_json(result)
            return 0
        console.line(f"Orin server initialized ({result['env_file']})")
        console.line(f"  Public URL:  {result['public_url']}")
        console.line(f"  Listen:      {result['host']}:{result['port']}")
        console.line(f"  Sandbox:     {result['sandbox_mode']}")
        console.line(f"  Alembic:     {result['alembic_revision'] or 'unknown'}")
        if result["setup_required"] and result["setup_url"]:
            console.line("")
            console.line("Open this one-time setup link to create the first admin profile:")
            console.line(f"  {result['setup_url']}")
            if result["qr_ascii"]:
                console.line("")
                console.line(str(result["qr_ascii"]))
        else:
            console.line("  Setup:       already completed")
        return 0

    if action == "status":
        result = server_status(paths)
        if as_json:
            _emit_json(result)
            return 0
        console.line(f"Mode:       {result['mode']}")
        console.line(f"Public URL: {result['public_url'] or '(not set)'}")
        console.line(f"Listen:     {result['listen']}")
        console.line(f"Data dir:   {result['data_dir']}")
        console.line(f"Alembic:    {result['alembic_revision'] or '(uninitialized)'}")
        users = result["users"]
        console.line(f"Users:      {users['active']} active / {users['total']} total ({users['admins']} admin)")
        db = result["database"]
        console.line(f"Database:   {db['integrity']} ({db['size_bytes']} bytes)")
        sb = result["sandbox"]
        console.line(f"Sandbox:    {'ok' if sb['ok'] else 'unavailable'} (mode={sb['mode']}, net={sb['network_backend']})")
        hp = result["health_probe"]
        console.line(f"Health:     {'reachable' if hp['reachable'] else 'not responding'} ({hp['url']})")
        return 0

    if action == "doctor":
        result = server_doctor(paths)
        if as_json:
            _emit_json(result)
            return 0 if result["ok"] else 1
        for item in result["checks"]:
            tag = str(item["status"]).upper().ljust(4)
            console.line(f"[{tag}] {item['name']}: {item['detail']}")
            if item.get("remediation"):
                console.line(f"       -> {item['remediation']}")
        return 0 if result["ok"] else 1

    if action == "backup":
        try:
            if getattr(arguments, "now", False):
                out = Path(arguments.output) if getattr(arguments, "output", None) else None
                result = server_backup_now(paths, output=out)
                if as_json:
                    _emit_json(result)
                else:
                    console.line(f"Backup created: {result['backup_path']} ({result['size_bytes']} bytes, integrity=ok)")
                return 0
            if getattr(arguments, "list_backups", False):
                entries = server_backup_list(paths)
                if as_json:
                    _emit_json({"backups": entries})
                elif not entries:
                    console.line("No backups found.")
                else:
                    for entry in entries:
                        console.line(
                            f"{entry['created_at']}  {entry['size_bytes']:>10} B  "
                            f"{entry['alembic_revision'] or '-':<20}  {entry['path']}"
                        )
                return 0
            restore_target = getattr(arguments, "restore", None)
            if restore_target:
                result = server_backup_restore(
                    paths,
                    Path(restore_target),
                    yes=bool(getattr(arguments, "yes", False)),
                )
                if as_json:
                    _emit_json(result)
                else:
                    console.line(f"Database restored from {result['restored_from']}")
                    if result["pre_restore_backup"]:
                        console.line(f"Pre-restore snapshot saved at {result['pre_restore_backup']}")
                return 0
        except (DatabaseBackupError, BackupIntegrityError, ValueError) as exc:
            if as_json:
                _emit_json({"ok": False, "error": str(exc)})
            else:
                console.error(str(exc))
            return 1
        console.error("Specify one of --now, --list, or --restore PATH --yes.")
        return 2

    console.error(f"Unknown server action: {action}")
    return 2


__all__ = [
    "SANDBOX_CHECK_BINARIES",
    "add_server_parser",
    "command_server",
    "render_qr_ascii",
    "server_backup_list",
    "server_backup_now",
    "server_backup_restore",
    "server_doctor",
    "server_init",
    "server_status",
]
