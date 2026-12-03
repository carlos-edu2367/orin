"""Testable helper imported by ``packaging/orin.spec`` to require bundled ripgrep."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path


def resolve_ripgrep_binary(
    root: Path,
    *,
    env: Mapping[str, str] | None = None,
    os_name: str = os.name,
) -> list[tuple[str, str]]:
    """Return the PyInstaller binaries entry for bundled ripgrep, or fail fast."""
    environ = os.environ if env is None else env
    ripgrep = root / "packaging" / "vendor" / "ripgrep" / ("rg.exe" if os_name == "nt" else "rg")
    if ripgrep.is_file() and not ripgrep.is_symlink() and ripgrep.stat().st_size > 0:
        return [(str(ripgrep), "bin")]
    if environ.get("ORIN_ALLOW_MISSING_RIPGREP") == "1":
        return []
    raise SystemExit(
        f"ripgrep binary is missing at {ripgrep}; run scripts/fetch-ripgrep.ps1 (Windows) "
        "or scripts/fetch-ripgrep.sh (Linux) before packaging"
    )
