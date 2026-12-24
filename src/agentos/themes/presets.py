"""Read-only built-in theme presets loader (`src/agentos/themes/presets/<slug>/`)."""

from __future__ import annotations

import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agentos.file_lock import file_lock
from agentos.installation import orin_paths

from .assets import ASSET_MEDIA_TYPES, get_or_create_blurred_image, inspect_stored_asset
from .models import (
    ThemeAssetError,
    ThemeCorrupted,
    ThemeLockTimeoutError,
    ThemeNotFoundError,
    ThemeValidationError,
    compute_etag,
    parse_theme_json,
    validate_asset_kinds,
    validate_theme,
)

PRESETS_DIR = Path(__file__).resolve().parent / "presets"

PRESET_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}\Z")
_ASSET_NAME_RE = re.compile(r"^([0-9a-f]{64})\.(webp|png|woff2)\Z")
_BLUR_ASSET_NAME_RE = re.compile(r"^([0-9a-f]{64})\.blur(0|4|8|12|16|24|32|40)\.webp\Z")
_LICENSE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.txt\Z")


def _is_link(path: Path) -> bool:
    return path.is_symlink() or os.path.isjunction(path)


def _assert_safe_inside(root: Path, target: Path) -> None:
    if _is_link(root):
        raise ThemeNotFoundError("Presets root must not be a symlink")
    current = root
    try:
        rel_parts = target.relative_to(root).parts
    except ValueError as exc:
        raise ThemeNotFoundError("Path escapes presets root") from exc
    for part in rel_parts:
        current = current / part
        if current.exists() or current.is_symlink():
            if _is_link(current):
                raise ThemeNotFoundError("Symlinked preset path is not allowed")
    base = root.resolve()
    resolved = target.resolve()
    if resolved != base and not resolved.is_relative_to(base):
        raise ThemeNotFoundError("Path resolves outside presets root")


def _format_updated_at(path: Path) -> str:
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0.0
    return datetime.fromtimestamp(mtime, tz=UTC).isoformat()


def _build_preset_summary(slug: str, theme: dict[str, Any], etag: str, updated_at: str) -> dict[str, Any]:
    variants = [v for v in ("dark", "light") if v in theme["variants"]]
    preview = {v: dict(theme["variants"][v]["palette"]) for v in variants}
    return {
        "id": slug,
        "ref": f"preset:{slug}",
        "name": theme["name"],
        "author": theme.get("author", ""),
        "description": theme.get("description", ""),
        "variants": variants,
        "preview": preview,
        "etag": etag,
        "updated_at": updated_at,
        "has_draft": False,
        "css": "none",
        "css_sha256": None,
    }


class PresetStore:
    """Read-only store for bundled theme presets (never exposes free CSS or mutates preset files)."""

    def __init__(
        self,
        root: Path | None = None,
        *,
        derived_cache_dir: Path | None = None,
    ) -> None:
        self.root = Path(root) if root is not None else PRESETS_DIR
        self._derived_cache_dir = Path(derived_cache_dir) if derived_cache_dir is not None else None
        self._asset_meta_cache: dict[tuple[str, int, int], dict[str, Any]] = {}

    def _cache_dir_for(self, slug: str) -> Path:
        base = (
            self._derived_cache_dir
            if self._derived_cache_dir is not None
            else (orin_paths().cache / "theme-presets")
        )
        return base / slug

    def _resolve_preset_dir(self, slug: str) -> Path:
        if not isinstance(slug, str) or not PRESET_SLUG_RE.fullmatch(slug):
            raise ThemeNotFoundError(f"Preset {slug!r} not found")
        if not self.root.exists() or _is_link(self.root) or not self.root.is_dir():
            raise ThemeNotFoundError(f"Preset {slug!r} not found")
        preset_dir = self.root / slug
        if not preset_dir.exists() or _is_link(preset_dir) or not preset_dir.is_dir():
            raise ThemeNotFoundError(f"Preset {slug!r} not found")
        _assert_safe_inside(self.root, preset_dir)
        return preset_dir

    def _inspect_assets(self, preset_dir: Path) -> dict[str, dict[str, Any]]:
        assets_dir = preset_dir / "assets"
        if not assets_dir.exists():
            return {}
        if _is_link(assets_dir) or not assets_dir.is_dir():
            raise ThemeCorrupted("Preset assets directory is invalid")
        result: dict[str, dict[str, Any]] = {}
        for entry in sorted(assets_dir.iterdir(), key=lambda p: p.name):
            if entry.is_dir() or _is_link(entry):
                continue
            match = _ASSET_NAME_RE.fullmatch(entry.name)
            if not match:
                continue
            sha = match.group(1)
            st = entry.stat()
            cache_key = (str(entry), st.st_mtime_ns, st.st_size)
            meta = self._asset_meta_cache.get(cache_key)
            if meta is None:
                try:
                    meta = inspect_stored_asset(entry)
                except (ThemeAssetError, OSError, ValueError) as exc:
                    raise ThemeCorrupted(f"Preset asset {entry.name} is corrupted: {exc}") from exc
                self._asset_meta_cache[cache_key] = meta
            result[sha] = dict(meta)
        return result

    def _load_preset_dir(self, slug: str, preset_dir: Path) -> tuple[dict[str, Any], str, str, dict[str, dict[str, Any]]]:
        theme_path = preset_dir / "theme.json"
        if not theme_path.exists() or _is_link(theme_path) or not theme_path.is_file():
            raise ThemeCorrupted(f"Preset {slug!r} is missing theme.json")
        try:
            raw = theme_path.read_bytes()
            parsed = parse_theme_json(raw)
            validated = validate_theme(parsed)
        except (OSError, ThemeValidationError) as exc:
            raise ThemeCorrupted(f"Preset {slug!r} has corrupted theme.json: {exc}") from exc

        assets = self._inspect_assets(preset_dir)
        asset_kinds = {sha: info["kind"] for sha, info in assets.items()}
        try:
            validate_asset_kinds(validated, asset_kinds)
        except ThemeValidationError as exc:
            raise ThemeCorrupted(f"Preset {slug!r} has invalid asset references: {exc}") from exc

        # Presets never expose free CSS; ETag is computed with empty CSS.
        etag = compute_etag(validated, "")
        updated_at = _format_updated_at(theme_path)
        return validated, etag, updated_at, assets

    def list_presets(self) -> list[dict[str, Any]]:
        """List all bundled presets in summary format; corrupted presets include `error`."""
        if not self.root.exists() or _is_link(self.root) or not self.root.is_dir():
            return []
        summaries: list[dict[str, Any]] = []
        for entry in sorted(self.root.iterdir(), key=lambda p: p.name):
            if _is_link(entry) or not entry.is_dir():
                continue
            slug = entry.name
            if not PRESET_SLUG_RE.fullmatch(slug):
                continue
            try:
                theme, etag, updated_at, _assets = self._load_preset_dir(slug, entry)
                summaries.append(_build_preset_summary(slug, theme, etag, updated_at))
            except ThemeCorrupted as exc:
                summaries.append(
                    {
                        "id": slug,
                        "ref": f"preset:{slug}",
                        "name": "",
                        "author": "",
                        "description": "",
                        "variants": [],
                        "preview": {},
                        "etag": None,
                        "updated_at": _format_updated_at(entry),
                        "has_draft": False,
                        "css": "none",
                        "css_sha256": None,
                        "error": exc.to_error_dict(),
                    }
                )
        return summaries

    def get_preset(self, slug: str) -> dict[str, Any]:
        """Return full preset document matching ThemeStore.get_theme shape."""
        preset_dir = self._resolve_preset_dir(slug)
        theme, etag, updated_at, assets = self._load_preset_dir(slug, preset_dir)
        summary = _build_preset_summary(slug, theme, etag, updated_at)
        return {
            **summary,
            "theme": theme,
            "assets": assets,
            "css_sha256": None,
            "draft": None,
        }

    def get_asset_path(self, slug: str, asset_name: str) -> tuple[Path, str]:
        """Resolve a preset asset (or precomputed blur stored in derived_cache_dir)."""
        preset_dir = self._resolve_preset_dir(slug)
        if not isinstance(asset_name, str):
            raise ThemeNotFoundError("Invalid asset name")

        assets_dir = preset_dir / "assets"
        if not assets_dir.exists() or _is_link(assets_dir) or not assets_dir.is_dir():
            raise ThemeNotFoundError(f"Asset {asset_name!r} not found")

        match = _ASSET_NAME_RE.fullmatch(asset_name)
        if match:
            ext = match.group(2)
            target = assets_dir / asset_name
            if not target.exists() or _is_link(target) or not target.is_file():
                raise ThemeNotFoundError(f"Asset {asset_name!r} not found")
            _assert_safe_inside(self.root, target)
            return target, ASSET_MEDIA_TYPES[ext]

        blur_match = _BLUR_ASSET_NAME_RE.fullmatch(asset_name)
        if blur_match:
            sha = blur_match.group(1)
            radius = int(blur_match.group(2))
            cache_dir = self._cache_dir_for(slug)
            cache_dir.mkdir(parents=True, exist_ok=True)
            with file_lock(cache_dir / ".blur") as acquired:
                if not acquired:
                    raise ThemeLockTimeoutError("Could not acquire preset blur cache lock")
                out = get_or_create_blurred_image(assets_dir, sha, radius, output_dir=cache_dir)
            return out, "image/webp"

        raise ThemeNotFoundError(f"Asset {asset_name!r} not found")

    def read_copy_payload(self, slug: str) -> tuple[dict[str, Any], dict[str, bytes], dict[str, bytes]]:
        """Read validated theme, raw asset files and license files for duplicating into a ThemeStore."""
        preset_dir = self._resolve_preset_dir(slug)
        theme, _etag, _updated_at, assets_meta = self._load_preset_dir(slug, preset_dir)

        assets_dir = preset_dir / "assets"
        asset_files: dict[str, bytes] = {}
        for info in assets_meta.values():
            name = info["name"]
            path = assets_dir / name
            _assert_safe_inside(self.root, path)
            asset_files[name] = path.read_bytes()

        licenses: dict[str, bytes] = {}
        lic_dir = preset_dir / "LICENSES"
        if lic_dir.exists() and not _is_link(lic_dir) and lic_dir.is_dir():
            for entry in sorted(lic_dir.iterdir(), key=lambda p: p.name):
                if _is_link(entry) or not entry.is_file():
                    continue
                if _LICENSE_NAME_RE.fullmatch(entry.name):
                    licenses[entry.name] = entry.read_bytes()

        return theme, asset_files, licenses


__all__ = ["PRESETS_DIR", "PRESET_SLUG_RE", "PresetStore"]
