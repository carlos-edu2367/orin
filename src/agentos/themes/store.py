"""Per-user custom theme filesystem store with atomic writes, cross-process locking, drafts, ETags and asset GC."""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from agentos.file_lock import file_lock
from agentos.installation import orin_paths

from .assets import (
    ASSET_MEDIA_TYPES,
    NormalizedAsset,
    get_or_create_blurred_image,
    inspect_stored_asset,
    normalize_image,
    validate_font_woff2,
)
from .models import (
    MAX_FONTS_PER_THEME,
    ThemeAssetError,
    ThemeConflict,
    ThemeCorrupted,
    ThemeLimitError,
    ThemeLockTimeoutError,
    ThemeNotFoundError,
    ThemeValidationError,
    collect_asset_refs,
    compute_css_sha256,
    compute_etag,
    extract_css_asset_hashes,
    normalize_etag,
    parse_theme_json,
    validate_asset_kinds,
    validate_css_text,
    validate_theme,
)
from .presets import PresetStore

MAX_THEMES_PER_USER = 100
# Below the package limits, so any stored theme can always be exported and imported back.
MAX_ASSETS_PER_THEME = 48
MAX_ASSET_BYTES_PER_THEME = 60 * 1024 * 1024
# When a limit is hit, unused uploads older than this make room for the new one.
ASSET_LIMIT_GRACE_SECONDS = 60.0
DEFAULT_ASSET_GC_GRACE_SECONDS = 300.0
DEFAULT_LOCK_TIMEOUT_SECONDS = 5.0

THEME_ID_RE = re.compile(r"^thm_[a-z0-9]{16,32}\Z")
ASSET_NAME_RE = re.compile(r"^([0-9a-f]{64})\.(webp|png|woff2)\Z")
BLUR_ASSET_NAME_RE = re.compile(r"^([0-9a-f]{64})\.blur(4|8|12|16|24|32|40)\.webp\Z")
LICENSE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.txt\Z")
_VALID_DRAFT_ORIGINS = frozenset({"user", "agent"})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")

_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, threading.RLock] = {}


def _thread_lock_for(key: str) -> threading.RLock:
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _THREAD_LOCKS[key] = lock
        return lock


def user_themes_root(user_id: str) -> Path:
    """Return the per-user themes storage root: user_root(uid)/themes."""
    return orin_paths().user_root(user_id) / "themes"


def _is_link(path: Path) -> bool:
    return path.is_symlink() or os.path.isjunction(path)


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".tmp_", suffix=target.suffix or ".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _write_file_fsync(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _encode_theme_json(theme: Mapping[str, Any]) -> bytes:
    return json.dumps(theme, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True).encode("utf-8")


def _format_updated_at(*paths: Path) -> str:
    best = 0.0
    for path in paths:
        try:
            if path.exists():
                best = max(best, path.stat().st_mtime)
        except OSError:
            continue
    return datetime.fromtimestamp(best, tz=UTC).isoformat()


def _build_summary(
    theme_id: str,
    theme: dict[str, Any],
    etag: str,
    css_sha256: str | None,
    updated_at: str,
    has_draft: bool,
) -> dict[str, Any]:
    variants = [v for v in ("dark", "light") if v in theme["variants"]]
    preview = {v: dict(theme["variants"][v]["palette"]) for v in variants}
    return {
        "id": theme_id,
        "ref": f"custom:{theme_id}",
        "name": theme["name"],
        "author": theme.get("author", ""),
        "description": theme.get("description", ""),
        "variants": variants,
        "preview": preview,
        "etag": etag,
        "updated_at": updated_at,
        "has_draft": has_draft,
        "css": "none" if css_sha256 is None else "pending",
        "css_sha256": css_sha256,
    }


class ThemeStore:
    """Isolated per-user filesystem store for custom themes."""

    def __init__(
        self,
        root: Path,
        *,
        max_themes: int = MAX_THEMES_PER_USER,
        asset_gc_grace_seconds: float = DEFAULT_ASSET_GC_GRACE_SECONDS,
        lock_timeout_seconds: float = DEFAULT_LOCK_TIMEOUT_SECONDS,
    ) -> None:
        self.root = Path(root)
        self.max_themes = max_themes
        self.asset_gc_grace_seconds = asset_gc_grace_seconds
        self.lock_timeout_seconds = lock_timeout_seconds

    def _assert_root_safe(self, *, create: bool = False) -> None:
        if self.root.exists() or self.root.is_symlink():
            if _is_link(self.root):
                raise ThemeCorrupted("Themes root must not be a symlink or junction")
            if not self.root.is_dir():
                raise ThemeCorrupted("Themes root is not a directory")
        elif create:
            self.root.mkdir(parents=True, exist_ok=True)

    def _assert_safe_inside(self, target: Path) -> None:
        self._assert_root_safe(create=False)
        try:
            rel_parts = target.relative_to(self.root).parts
        except ValueError as exc:
            raise ThemeNotFoundError("Path escapes themes root") from exc
        current = self.root
        for part in rel_parts:
            current = current / part
            if current.exists() or current.is_symlink():
                if _is_link(current):
                    raise ThemeNotFoundError("Symlinked theme path is not allowed")
        base = self.root.resolve()
        resolved = target.resolve()
        if resolved != base and not resolved.is_relative_to(base):
            raise ThemeNotFoundError("Path resolves outside themes root")

    def _validate_theme_id(self, theme_id: str) -> str:
        if not isinstance(theme_id, str) or not THEME_ID_RE.fullmatch(theme_id):
            raise ThemeNotFoundError(f"Theme {theme_id!r} not found")
        return theme_id

    def _theme_dir(self, theme_id: str, *, must_exist: bool = True) -> Path:
        clean_id = self._validate_theme_id(theme_id)
        if not self.root.exists():
            if must_exist:
                raise ThemeNotFoundError(f"Theme {clean_id!r} not found")
            return self.root / clean_id
        self._assert_root_safe(create=False)
        path = self.root / clean_id
        if _is_link(path):
            raise ThemeNotFoundError(f"Theme {clean_id!r} not found")
        if must_exist:
            if not path.exists() or not path.is_dir():
                raise ThemeNotFoundError(f"Theme {clean_id!r} not found")
            self._assert_safe_inside(path)
        return path

    @contextmanager
    def _lock_path(self, lock_target: Path) -> Iterator[None]:
        self._assert_root_safe(create=True)
        locks_dir = self.root / ".locks"
        if locks_dir.exists() and _is_link(locks_dir):
            raise ThemeCorrupted("Locks directory must not be a symlink")
        locks_dir.mkdir(parents=True, exist_ok=True)
        key = str(lock_target.resolve())
        tlock = _thread_lock_for(key)
        with tlock:
            with file_lock(lock_target, wait_seconds=self.lock_timeout_seconds) as acquired:
                if not acquired:
                    raise ThemeLockTimeoutError(f"Timed out acquiring lock for {lock_target.name}")
                yield

    @contextmanager
    def _store_lock(self) -> Iterator[None]:
        with self._lock_path(self.root / ".locks" / "_store"):
            yield

    @contextmanager
    def _theme_lock(self, theme_id: str) -> Iterator[None]:
        clean_id = self._validate_theme_id(theme_id)
        with self._lock_path(self.root / ".locks" / clean_id):
            yield

    def _read_css_file(self, css_path: Path) -> str:
        if not css_path.exists():
            return ""
        if _is_link(css_path) or not css_path.is_file():
            raise ThemeCorrupted(f"Invalid CSS file at {css_path.name}")
        try:
            raw = css_path.read_bytes()
            return validate_css_text(raw)
        except (OSError, ThemeValidationError) as exc:
            raise ThemeCorrupted(f"Corrupted CSS file: {exc}") from exc

    def _load_published_unlocked(self, theme_id: str, theme_dir: Path) -> tuple[dict[str, Any], str, str, str | None, str]:
        theme_path = theme_dir / "theme.json"
        if not theme_path.exists() or _is_link(theme_path) or not theme_path.is_file():
            raise ThemeCorrupted(f"Theme {theme_id!r} is missing theme.json")
        try:
            raw = theme_path.read_bytes()
            parsed = parse_theme_json(raw)
            theme = validate_theme(parsed)
        except (OSError, ThemeValidationError) as exc:
            raise ThemeCorrupted(f"Theme {theme_id!r} has corrupted theme.json: {exc}") from exc

        css_path = theme_dir / "theme.css"
        css = self._read_css_file(css_path)
        etag = compute_etag(theme, css)
        css_sha = compute_css_sha256(css)
        updated_at = _format_updated_at(theme_path, css_path)
        return theme, css, etag, css_sha, updated_at

    def _has_draft_dir(self, theme_dir: Path) -> bool:
        draft_dir = theme_dir / "draft"
        return draft_dir.exists() and not _is_link(draft_dir) and draft_dir.is_dir()

    def _load_draft_unlocked(
        self,
        theme_id: str,
        theme_dir: Path,
    ) -> tuple[dict[str, Any], str, str, str | None, dict[str, str]] | None:
        draft_dir = theme_dir / "draft"
        if not draft_dir.exists():
            return None
        if _is_link(draft_dir) or not draft_dir.is_dir():
            raise ThemeCorrupted(f"Theme {theme_id!r} has invalid draft directory")
        self._assert_safe_inside(draft_dir)

        theme_path = draft_dir / "theme.json"
        meta_path = draft_dir / "meta.json"
        if not theme_path.exists() or _is_link(theme_path) or not theme_path.is_file():
            raise ThemeCorrupted(f"Theme {theme_id!r} draft is missing theme.json")
        if not meta_path.exists() or _is_link(meta_path) or not meta_path.is_file():
            raise ThemeCorrupted(f"Theme {theme_id!r} draft is missing meta.json")

        try:
            theme = validate_theme(parse_theme_json(theme_path.read_bytes()))
        except (OSError, ThemeValidationError) as exc:
            raise ThemeCorrupted(f"Theme {theme_id!r} has corrupted draft theme.json: {exc}") from exc

        try:
            meta_raw = json.loads(meta_path.read_bytes().decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise ThemeCorrupted(f"Theme {theme_id!r} has corrupted draft meta.json: {exc}") from exc

        if not isinstance(meta_raw, dict):
            raise ThemeCorrupted(f"Theme {theme_id!r} draft meta.json must be an object")
        origin = meta_raw.get("origin")
        base_etag = meta_raw.get("base_etag")
        if origin not in _VALID_DRAFT_ORIGINS or not isinstance(base_etag, str) or not _SHA256_RE.fullmatch(base_etag):
            raise ThemeCorrupted(f"Theme {theme_id!r} draft meta.json has invalid origin or base_etag")

        css = self._read_css_file(draft_dir / "theme.css")
        etag = compute_etag(theme, css)
        css_sha = compute_css_sha256(css)
        return theme, css, etag, css_sha, {"origin": origin, "base_etag": base_etag}

    def _read_asset_meta_cache(self, derived_dir: Path, sha: str, expected_name: str, expected_size: int) -> dict[str, Any] | None:
        meta_path = derived_dir / f"{sha}.meta.json"
        if not meta_path.exists() or _is_link(meta_path) or not meta_path.is_file():
            return None
        try:
            cached = json.loads(meta_path.read_bytes().decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            return None
        if (
            isinstance(cached, dict)
            and cached.get("name") == expected_name
            and cached.get("bytes") == expected_size
            and cached.get("kind") in ("image", "font")
        ):
            return cached
        return None

    def _write_asset_meta_cache(self, derived_dir: Path, sha: str, meta: Mapping[str, Any]) -> None:
        if derived_dir.exists() and _is_link(derived_dir):
            return
        try:
            encoded = json.dumps(dict(meta), ensure_ascii=False, sort_keys=True).encode("utf-8")
            _atomic_write_bytes(derived_dir / f"{sha}.meta.json", encoded)
        except OSError:
            pass

    def _inspect_assets_unlocked(self, theme_dir: Path, *, write_cache: bool = False) -> dict[str, dict[str, Any]]:
        assets_dir = theme_dir / "assets"
        if not assets_dir.exists():
            return {}
        if _is_link(assets_dir) or not assets_dir.is_dir():
            raise ThemeCorrupted("Theme assets directory is invalid")
        self._assert_safe_inside(assets_dir)
        derived_dir = assets_dir / "derived"

        result: dict[str, dict[str, Any]] = {}
        for entry in sorted(assets_dir.iterdir(), key=lambda p: p.name):
            if entry.is_dir() or _is_link(entry):
                continue
            match = ASSET_NAME_RE.fullmatch(entry.name)
            if not match:
                continue
            sha = match.group(1)
            size = entry.stat().st_size
            meta = self._read_asset_meta_cache(derived_dir, sha, entry.name, size)
            if meta is None:
                try:
                    meta = inspect_stored_asset(entry)
                except (ThemeAssetError, OSError, ValueError) as exc:
                    raise ThemeCorrupted(f"Asset {entry.name} is corrupted: {exc}") from exc
                if write_cache:
                    self._write_asset_meta_cache(derived_dir, sha, meta)
            result[sha] = meta
        return result

    def _asset_kinds_unlocked(self, theme_dir: Path) -> dict[str, str]:
        assets_dir = theme_dir / "assets"
        if not assets_dir.exists() or _is_link(assets_dir) or not assets_dir.is_dir():
            return {}
        kinds: dict[str, str] = {}
        for entry in assets_dir.iterdir():
            if entry.is_dir() or _is_link(entry):
                continue
            match = ASSET_NAME_RE.fullmatch(entry.name)
            if not match:
                continue
            sha, ext = match.group(1), match.group(2)
            kinds[sha] = "font" if ext == "woff2" else "image"
        return kinds

    def _count_themes_unlocked(self) -> int:
        if not self.root.exists():
            return 0
        count = 0
        for entry in self.root.iterdir():
            if _is_link(entry) or not entry.is_dir():
                continue
            if THEME_ID_RE.fullmatch(entry.name):
                count += 1
        return count

    def _generate_theme_id_unlocked(self) -> str:
        for _ in range(16):
            candidate = f"thm_{secrets.token_hex(12)}"
            if not (self.root / candidate).exists():
                return candidate
        raise ThemeCorrupted("Failed to allocate unique theme id")

    def _collect_unused_assets_unlocked(
        self,
        theme_id: str,
        theme_dir: Path,
        *,
        grace_seconds: float | None = None,
    ) -> list[str]:
        assets_dir = theme_dir / "assets"
        if not assets_dir.exists() or _is_link(assets_dir) or not assets_dir.is_dir():
            return []

        referenced: set[str] = set()
        pub_theme, pub_css, _etag, _css_sha, _upd = self._load_published_unlocked(theme_id, theme_dir)
        referenced.update(collect_asset_refs(pub_theme).all)
        referenced.update(extract_css_asset_hashes(pub_css))

        draft_loaded = self._load_draft_unlocked(theme_id, theme_dir)
        if draft_loaded is not None:
            draft_theme, draft_css, _d_etag, _d_css_sha, _d_meta = draft_loaded
            referenced.update(collect_asset_refs(draft_theme).all)
            referenced.update(extract_css_asset_hashes(draft_css))

        grace = self.asset_gc_grace_seconds if grace_seconds is None else float(grace_seconds)
        now = time.time()
        removed: list[str] = []
        derived_dir = assets_dir / "derived"

        for entry in sorted(assets_dir.iterdir(), key=lambda p: p.name):
            if entry.is_dir() or _is_link(entry):
                continue
            match = ASSET_NAME_RE.fullmatch(entry.name)
            if not match:
                continue
            sha = match.group(1)
            if sha in referenced:
                continue
            try:
                age = now - entry.stat().st_mtime
            except OSError:
                continue
            if age < grace:
                continue
            try:
                entry.unlink()
                removed.append(entry.name)
            except OSError:
                continue
            if derived_dir.exists() and not _is_link(derived_dir) and derived_dir.is_dir():
                for derived_file in derived_dir.glob(f"{sha}.*"):
                    if not _is_link(derived_file) and derived_file.is_file():
                        try:
                            derived_file.unlink()
                        except OSError:
                            pass

        return removed

    def list_themes(self) -> list[dict[str, Any]]:
        """List all themes in this store; corrupted themes are returned with an `error` field."""
        if not self.root.exists():
            return []
        self._assert_root_safe(create=False)
        summaries: list[dict[str, Any]] = []
        for entry in sorted(self.root.iterdir(), key=lambda p: p.name):
            if _is_link(entry) or not entry.is_dir():
                continue
            theme_id = entry.name
            if not THEME_ID_RE.fullmatch(theme_id):
                continue
            has_draft = self._has_draft_dir(entry)
            try:
                theme, _css, etag, css_sha, updated_at = self._load_published_unlocked(theme_id, entry)
                summaries.append(_build_summary(theme_id, theme, etag, css_sha, updated_at, has_draft))
            except ThemeCorrupted as exc:
                summaries.append(
                    {
                        "id": theme_id,
                        "ref": f"custom:{theme_id}",
                        "name": "",
                        "author": "",
                        "description": "",
                        "variants": [],
                        "preview": {},
                        "etag": None,
                        "updated_at": _format_updated_at(entry),
                        "has_draft": has_draft,
                        "css": "none",
                        "css_sha256": None,
                        "error": exc.to_error_dict(),
                    }
                )
        summaries.sort(key=lambda item: (item["updated_at"], item["id"]), reverse=True)
        return summaries

    def _assert_theme_dir_candidate(self, clean_id: str) -> None:
        candidate = self.root / clean_id
        if _is_link(candidate) or not candidate.exists():
            raise ThemeNotFoundError(f"Theme {clean_id!r} not found")

    def get_theme(self, theme_id: str) -> dict[str, Any]:
        """Load a single published theme along with its assets and draft metadata."""
        clean_id = self._validate_theme_id(theme_id)
        self._assert_theme_dir_candidate(clean_id)
        with self._theme_lock(clean_id):
            theme_dir = self._theme_dir(clean_id, must_exist=True)
            return self._build_full_theme_unlocked(clean_id, theme_dir)

    def _build_full_theme_unlocked(self, theme_id: str, theme_dir: Path) -> dict[str, Any]:
        theme, _css, etag, css_sha, updated_at = self._load_published_unlocked(theme_id, theme_dir)
        assets = self._inspect_assets_unlocked(theme_dir, write_cache=True)
        draft_info: dict[str, str] | None = None
        if self._has_draft_dir(theme_dir):
            draft_loaded = self._load_draft_unlocked(theme_id, theme_dir)
            if draft_loaded is not None:
                _d_theme, _d_css, d_etag, _d_css_sha, d_meta = draft_loaded
                draft_info = {
                    "etag": d_etag,
                    "origin": d_meta["origin"],
                    "base_etag": d_meta["base_etag"],
                }
        summary = _build_summary(theme_id, theme, etag, css_sha, updated_at, draft_info is not None)
        return {
            **summary,
            "theme": theme,
            "assets": assets,
            "css_sha256": css_sha,
            "draft": draft_info,
        }

    def get_css(self, theme_id: str, *, draft: bool = False) -> tuple[str, str | None]:
        """Return (raw_css_text, css_sha256) for published theme or draft (never served as active stylesheet)."""
        clean_id = self._validate_theme_id(theme_id)
        self._assert_theme_dir_candidate(clean_id)
        with self._theme_lock(clean_id):
            theme_dir = self._theme_dir(clean_id, must_exist=True)
            if draft:
                draft_loaded = self._load_draft_unlocked(clean_id, theme_dir)
                if draft_loaded is None:
                    raise ThemeNotFoundError(f"Theme {clean_id!r} has no draft")
                return draft_loaded[1], draft_loaded[3]
            _theme, css, _etag, css_sha, _upd = self._load_published_unlocked(clean_id, theme_dir)
            return css, css_sha

    def create_theme_with_files(
        self,
        theme: Mapping[str, Any] | bytes | bytearray | str,
        *,
        css: str = "",
        assets: Mapping[str, tuple[bytes, dict[str, Any] | None]] | None = None,
        licenses: Mapping[str, bytes] | None = None,
    ) -> dict[str, Any]:
        """Atomically create a new theme directory with optional pre-validated assets and licenses."""
        validated_theme = validate_theme(theme)
        validated_css = validate_css_text(css)

        asset_entries: dict[str, tuple[bytes, dict[str, Any] | None]] = {}
        asset_kinds: dict[str, str] = {}
        font_count = 0
        for name, (data, meta) in (assets or {}).items():
            match = ASSET_NAME_RE.fullmatch(name)
            if not match:
                raise ThemeAssetError(f"Invalid asset filename: {name!r}")
            sha, ext = match.group(1), match.group(2)
            kind = "font" if ext == "woff2" else "image"
            if kind == "font":
                font_count += 1
            asset_kinds[sha] = kind
            asset_entries[name] = (data, meta)

        if font_count > MAX_FONTS_PER_THEME:
            raise ThemeLimitError(f"Theme exceeds maximum of {MAX_FONTS_PER_THEME} fonts")
        if len(asset_entries) > MAX_ASSETS_PER_THEME:
            raise ThemeLimitError(f"Theme exceeds maximum of {MAX_ASSETS_PER_THEME} assets")
        if sum(len(data) for data, _meta in asset_entries.values()) > MAX_ASSET_BYTES_PER_THEME:
            raise ThemeLimitError(
                f"Theme exceeds maximum of {MAX_ASSET_BYTES_PER_THEME // (1024 * 1024)} MB of assets"
            )

        validate_asset_kinds(validated_theme, asset_kinds)

        license_entries: dict[str, bytes] = {}
        for lic_name, lic_bytes in (licenses or {}).items():
            if not LICENSE_NAME_RE.fullmatch(lic_name):
                raise ThemeValidationError([{"path": f"LICENSES/{lic_name}", "message": "Invalid license filename"}])
            license_entries[lic_name] = lic_bytes

        with self._store_lock():
            if self._count_themes_unlocked() >= self.max_themes:
                raise ThemeLimitError(f"Maximum of {self.max_themes} themes per user reached")
            theme_id = self._generate_theme_id_unlocked()
            staging = self.root / f".tmp_{secrets.token_hex(10)}"
            target = self.root / theme_id
            try:
                staging.mkdir(parents=True, exist_ok=False)
                _write_file_fsync(staging / "theme.json", _encode_theme_json(validated_theme))
                if validated_css:
                    _write_file_fsync(staging / "theme.css", validated_css.encode("utf-8"))
                if asset_entries:
                    assets_dir = staging / "assets"
                    derived_dir = assets_dir / "derived"
                    assets_dir.mkdir(parents=True, exist_ok=True)
                    for name, (data, meta) in asset_entries.items():
                        _write_file_fsync(assets_dir / name, data)
                        if meta is not None:
                            sha = name.split(".", 1)[0]
                            _write_file_fsync(
                                derived_dir / f"{sha}.meta.json",
                                json.dumps(meta, ensure_ascii=False, sort_keys=True).encode("utf-8"),
                            )
                if license_entries:
                    lic_dir = staging / "LICENSES"
                    lic_dir.mkdir(parents=True, exist_ok=True)
                    for lic_name, lic_bytes in license_entries.items():
                        _write_file_fsync(lic_dir / lic_name, lic_bytes)
                os.replace(staging, target)
            except BaseException:
                shutil.rmtree(staging, ignore_errors=True)
                raise

            with self._theme_lock(theme_id):
                return self._build_full_theme_unlocked(theme_id, target)

    def create_theme(
        self,
        theme: Mapping[str, Any] | bytes | bytearray | str,
        *,
        css: str = "",
    ) -> dict[str, Any]:
        """Create a new custom theme with a server-generated ID."""
        return self.create_theme_with_files(theme, css=css)

    def replace_theme(
        self,
        theme_id: str,
        theme: Mapping[str, Any] | bytes | bytearray | str,
        *,
        expected_etag: str,
        css: str | None = None,
    ) -> dict[str, Any]:
        """Atomically replace published theme if expected_etag matches current ETag."""
        clean_id = self._validate_theme_id(theme_id)
        self._assert_theme_dir_candidate(clean_id)
        expected = normalize_etag(expected_etag)

        validated_theme = validate_theme(theme)
        validated_css = validate_css_text(css) if css is not None else None

        with self._theme_lock(clean_id):
            theme_dir = self._theme_dir(clean_id, must_exist=True)
            _cur_theme, cur_css, cur_etag, _cur_css_sha, _upd = self._load_published_unlocked(clean_id, theme_dir)
            if cur_etag != expected:
                raise ThemeConflict(
                    f"ETag mismatch for theme {clean_id!r}: expected {expected}, current {cur_etag}"
                )

            asset_kinds = self._asset_kinds_unlocked(theme_dir)
            validate_asset_kinds(validated_theme, asset_kinds)

            final_css = cur_css if validated_css is None else validated_css
            _atomic_write_bytes(theme_dir / "theme.json", _encode_theme_json(validated_theme))
            css_path = theme_dir / "theme.css"
            if final_css:
                _atomic_write_bytes(css_path, final_css.encode("utf-8"))
            elif css_path.exists() and not _is_link(css_path):
                css_path.unlink(missing_ok=True)

            self._collect_unused_assets_unlocked(clean_id, theme_dir)
            return self._build_full_theme_unlocked(clean_id, theme_dir)

    def delete_theme(self, theme_id: str) -> None:
        """Delete a custom theme directory under store and theme locks."""
        clean_id = self._validate_theme_id(theme_id)
        with self._store_lock():
            if not (self.root / clean_id).exists():
                raise ThemeNotFoundError(f"Theme {clean_id!r} not found")
            with self._theme_lock(clean_id):
                theme_dir = self._theme_dir(clean_id, must_exist=True)
                shutil.rmtree(theme_dir)
            lock_file = self.root / ".locks" / f"{clean_id}.lock"
            try:
                lock_file.unlink(missing_ok=True)
            except OSError:
                pass

    def duplicate_theme(
        self,
        source_theme_id: str,
        *,
        name: str | None = None,
    ) -> dict[str, Any]:
        """Duplicate an existing custom theme (published state, assets and licenses; never draft or derived)."""
        clean_id = self._validate_theme_id(source_theme_id)
        self._assert_theme_dir_candidate(clean_id)
        with self._theme_lock(clean_id):
            theme_dir = self._theme_dir(clean_id, must_exist=True)
            theme, css, _etag, _css_sha, _upd = self._load_published_unlocked(clean_id, theme_dir)
            assets_meta = self._inspect_assets_unlocked(theme_dir)
            assets_dir = theme_dir / "assets"
            asset_files: dict[str, tuple[bytes, dict[str, Any] | None]] = {}
            for meta in assets_meta.values():
                asset_path = assets_dir / meta["name"]
                if not _is_link(asset_path) and asset_path.is_file():
                    asset_files[meta["name"]] = (asset_path.read_bytes(), meta)
            licenses = self._read_licenses_unlocked(theme_dir)

        if name is not None:
            theme = dict(theme)
            theme["name"] = name
        return self.create_theme_with_files(theme, css=css, assets=asset_files, licenses=licenses)

    def duplicate_preset(
        self,
        preset_slug: str,
        *,
        preset_store: PresetStore | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        """Duplicate a read-only preset into a new editable custom theme."""
        source = preset_store if preset_store is not None else PresetStore()
        theme, raw_assets, licenses = source.read_copy_payload(preset_slug)
        if name is not None:
            theme = dict(theme)
            theme["name"] = name
        asset_files: dict[str, tuple[bytes, dict[str, Any] | None]] = {
            fname: (data, None) for fname, data in raw_assets.items()
        }
        return self.create_theme_with_files(
            theme,
            css="",
            assets=asset_files,
            licenses=licenses,
        )

    def get_draft(self, theme_id: str) -> dict[str, Any] | None:
        """Read the current draft of a theme, or None if no draft exists."""
        clean_id = self._validate_theme_id(theme_id)
        self._assert_theme_dir_candidate(clean_id)
        with self._theme_lock(clean_id):
            theme_dir = self._theme_dir(clean_id, must_exist=True)
            # Ensure published theme itself is readable (corrupted theme must raise ThemeCorrupted)
            self._load_published_unlocked(clean_id, theme_dir)
            loaded = self._load_draft_unlocked(clean_id, theme_dir)
            if loaded is None:
                return None
            d_theme, d_css, d_etag, d_css_sha, d_meta = loaded
            assets = self._inspect_assets_unlocked(theme_dir, write_cache=True)
            return {
                "theme": d_theme,
                "css": d_css,
                "css_sha256": d_css_sha,
                "etag": d_etag,
                "origin": d_meta["origin"],
                "base_etag": d_meta["base_etag"],
                "assets": assets,
            }

    def save_draft(
        self,
        theme_id: str,
        theme: Mapping[str, Any] | bytes | bytearray | str,
        *,
        origin: Literal["user", "agent"],
        css: str | None = None,
        expected_etag: str | None = None,
        base_etag: str | None = None,
    ) -> dict[str, Any]:
        """Create or update `draft/` for a theme. Agents cannot overwrite a `user`-origin draft."""
        clean_id = self._validate_theme_id(theme_id)
        if origin not in _VALID_DRAFT_ORIGINS:
            raise ThemeValidationError([{"path": "origin", "message": "Draft origin must be 'user' or 'agent'"}])
        self._assert_theme_dir_candidate(clean_id)

        validated_theme = validate_theme(theme)
        validated_css = validate_css_text(css) if css is not None else None

        with self._theme_lock(clean_id):
            theme_dir = self._theme_dir(clean_id, must_exist=True)
            _pub_theme, pub_css, pub_etag, _pub_css_sha, _upd = self._load_published_unlocked(clean_id, theme_dir)
            existing = self._load_draft_unlocked(clean_id, theme_dir)

            if existing is not None:
                _ex_theme, ex_css, ex_etag, _ex_css_sha, ex_meta = existing
                if origin == "agent" and ex_meta["origin"] == "user":
                    raise ThemeConflict("Agent cannot overwrite a draft owned by the user")
                if expected_etag is not None and normalize_etag(expected_etag) != ex_etag:
                    raise ThemeConflict(
                        f"Draft ETag mismatch: expected {normalize_etag(expected_etag)}, current {ex_etag}"
                    )
                if base_etag is not None:
                    norm_base = normalize_etag(base_etag)
                    if norm_base != pub_etag:
                        raise ThemeConflict("Draft base_etag does not match current published theme")
                    resolved_base_etag = norm_base
                else:
                    resolved_base_etag = ex_meta["base_etag"]
                final_css = ex_css if validated_css is None else validated_css
            else:
                if expected_etag is not None and normalize_etag(expected_etag) != pub_etag:
                    raise ThemeConflict(
                        f"Published ETag mismatch: expected {normalize_etag(expected_etag)}, current {pub_etag}"
                    )
                if base_etag is not None and normalize_etag(base_etag) != pub_etag:
                    raise ThemeConflict("Draft base_etag does not match current published theme")
                resolved_base_etag = pub_etag
                final_css = pub_css if validated_css is None else validated_css

            asset_kinds = self._asset_kinds_unlocked(theme_dir)
            validate_asset_kinds(validated_theme, asset_kinds)

            draft_dir = theme_dir / "draft"
            if draft_dir.exists() and _is_link(draft_dir):
                raise ThemeCorrupted("Draft directory must not be a symlink")
            draft_dir.mkdir(parents=True, exist_ok=True)

            _atomic_write_bytes(draft_dir / "theme.json", _encode_theme_json(validated_theme))
            draft_css_path = draft_dir / "theme.css"
            if final_css:
                _atomic_write_bytes(draft_css_path, final_css.encode("utf-8"))
            elif draft_css_path.exists() and not _is_link(draft_css_path):
                draft_css_path.unlink(missing_ok=True)

            meta_payload = {"base_etag": resolved_base_etag, "origin": origin}
            _atomic_write_bytes(
                draft_dir / "meta.json",
                json.dumps(meta_payload, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8"),
            )

            d_etag = compute_etag(validated_theme, final_css)
            d_css_sha = compute_css_sha256(final_css)
            assets = self._inspect_assets_unlocked(theme_dir, write_cache=True)
            return {
                "theme": validated_theme,
                "css": final_css,
                "css_sha256": d_css_sha,
                "etag": d_etag,
                "origin": origin,
                "base_etag": resolved_base_etag,
                "assets": assets,
            }

    def discard_draft(self, theme_id: str) -> bool:
        """Discard the theme's draft if present and run asset GC. Returns True if a draft was removed."""
        clean_id = self._validate_theme_id(theme_id)
        self._assert_theme_dir_candidate(clean_id)
        with self._theme_lock(clean_id):
            theme_dir = self._theme_dir(clean_id, must_exist=True)
            draft_dir = theme_dir / "draft"
            if not draft_dir.exists():
                return False
            if _is_link(draft_dir) or not draft_dir.is_dir():
                raise ThemeCorrupted("Draft directory must not be a symlink")
            shutil.rmtree(draft_dir)
            self._collect_unused_assets_unlocked(clean_id, theme_dir)
            return True

    def publish_draft(
        self,
        theme_id: str,
        *,
        expected_etag: str | None = None,
        expected_draft_etag: str | None = None,
    ) -> dict[str, Any]:
        """Publish `draft/` over the published theme if draft.base_etag still matches published ETag."""
        clean_id = self._validate_theme_id(theme_id)
        self._assert_theme_dir_candidate(clean_id)

        with self._theme_lock(clean_id):
            theme_dir = self._theme_dir(clean_id, must_exist=True)
            _pub_theme, _pub_css, pub_etag, _pub_css_sha, _upd = self._load_published_unlocked(clean_id, theme_dir)
            draft_loaded = self._load_draft_unlocked(clean_id, theme_dir)
            if draft_loaded is None:
                raise ThemeNotFoundError(f"Theme {clean_id!r} has no draft to publish")

            d_theme, d_css, d_etag, _d_css_sha, d_meta = draft_loaded
            if d_meta["base_etag"] != pub_etag:
                raise ThemeConflict(
                    f"Draft base_etag ({d_meta['base_etag']}) is stale; published ETag is {pub_etag}"
                )
            if expected_etag is not None and normalize_etag(expected_etag) != pub_etag:
                raise ThemeConflict(
                    f"Published ETag mismatch: expected {normalize_etag(expected_etag)}, current {pub_etag}"
                )
            if expected_draft_etag is not None and normalize_etag(expected_draft_etag) != d_etag:
                raise ThemeConflict(
                    f"Draft ETag mismatch: expected {normalize_etag(expected_draft_etag)}, current {d_etag}"
                )

            asset_kinds = self._asset_kinds_unlocked(theme_dir)
            validate_asset_kinds(d_theme, asset_kinds)

            _atomic_write_bytes(theme_dir / "theme.json", _encode_theme_json(d_theme))
            css_path = theme_dir / "theme.css"
            if d_css:
                _atomic_write_bytes(css_path, d_css.encode("utf-8"))
            elif css_path.exists() and not _is_link(css_path):
                css_path.unlink(missing_ok=True)

            shutil.rmtree(theme_dir / "draft")
            self._collect_unused_assets_unlocked(clean_id, theme_dir)
            return self._build_full_theme_unlocked(clean_id, theme_dir)

    @staticmethod
    def _asset_limit_reached(assets_dir: Path, incoming: NormalizedAsset) -> str | None:
        """Name of the limit that storing `incoming` would exceed, or None when it fits."""
        stored = [
            p
            for p in assets_dir.iterdir()
            if ASSET_NAME_RE.fullmatch(p.name) and not _is_link(p) and p.is_file()
        ]
        if incoming.kind == "font" and sum(p.suffix == ".woff2" for p in stored) >= MAX_FONTS_PER_THEME:
            return f"{MAX_FONTS_PER_THEME} fonts"
        if len(stored) >= MAX_ASSETS_PER_THEME:
            return f"{MAX_ASSETS_PER_THEME} assets"
        if sum(p.stat().st_size for p in stored) + incoming.bytes > MAX_ASSET_BYTES_PER_THEME:
            return f"{MAX_ASSET_BYTES_PER_THEME // (1024 * 1024)} MB of assets"
        return None

    def add_asset(
        self,
        theme_id: str,
        raw_bytes: bytes,
        *,
        kind: Literal["image", "font", "auto"] = "auto",
    ) -> dict[str, Any]:
        """Validate, normalize and store an image or WOFF2 font asset inside a theme."""
        clean_id = self._validate_theme_id(theme_id)
        self._assert_theme_dir_candidate(clean_id)

        normalized: NormalizedAsset
        if kind == "font" or (kind == "auto" and raw_bytes.startswith(b"wOF2")):
            normalized = validate_font_woff2(raw_bytes)
        elif kind in ("image", "auto"):
            normalized = normalize_image(raw_bytes)
        else:
            raise ThemeAssetError(f"Unsupported asset kind: {kind!r}")

        with self._theme_lock(clean_id):
            theme_dir = self._theme_dir(clean_id, must_exist=True)
            # Ensure theme exists and is not corrupted before adding assets
            self._load_published_unlocked(clean_id, theme_dir)

            assets_dir = theme_dir / "assets"
            if assets_dir.exists() and _is_link(assets_dir):
                raise ThemeCorrupted("Assets directory must not be a symlink")
            assets_dir.mkdir(parents=True, exist_ok=True)

            target = assets_dir / normalized.name
            if target.exists() and _is_link(target):
                raise ThemeCorrupted("Asset path must not be a symlink")

            if not target.exists() and self._asset_limit_reached(assets_dir, normalized):
                self._collect_unused_assets_unlocked(
                    clean_id, theme_dir, grace_seconds=ASSET_LIMIT_GRACE_SECONDS
                )
                if limit := self._asset_limit_reached(assets_dir, normalized):
                    raise ThemeLimitError(f"Theme already has the maximum of {limit}")

            if target.exists():
                # Touch mtime to refresh GC grace window for re-uploaded asset
                now = time.time()
                os.utime(target, (now, now))
            else:
                _atomic_write_bytes(target, normalized.data)

            meta = normalized.to_metadata_dict()
            self._write_asset_meta_cache(assets_dir / "derived", normalized.sha256, meta)
            return meta

    def get_asset_path(self, theme_id: str, asset_name: str) -> tuple[Path, str]:
        """Resolve a stored asset or lazily generate a precomputed blurred WebP in `assets/derived/`."""
        clean_id = self._validate_theme_id(theme_id)
        if not isinstance(asset_name, str):
            raise ThemeNotFoundError("Invalid asset name")
        self._assert_theme_dir_candidate(clean_id)

        match = ASSET_NAME_RE.fullmatch(asset_name)
        if match:
            ext = match.group(2)
            theme_dir = self._theme_dir(clean_id, must_exist=True)
            target = theme_dir / "assets" / asset_name
            if not target.exists() or _is_link(target) or not target.is_file():
                raise ThemeNotFoundError(f"Asset {asset_name!r} not found")
            self._assert_safe_inside(target)
            return target, ASSET_MEDIA_TYPES[ext]

        blur_match = BLUR_ASSET_NAME_RE.fullmatch(asset_name)
        if blur_match:
            sha = blur_match.group(1)
            radius = int(blur_match.group(2))
            with self._theme_lock(clean_id):
                theme_dir = self._theme_dir(clean_id, must_exist=True)
                assets_dir = theme_dir / "assets"
                if not assets_dir.exists() or _is_link(assets_dir) or not assets_dir.is_dir():
                    raise ThemeNotFoundError(f"Asset {asset_name!r} not found")
                self._assert_safe_inside(assets_dir)
                out = get_or_create_blurred_image(assets_dir, sha, radius)
                return out, "image/webp"

        raise ThemeNotFoundError(f"Asset {asset_name!r} not found")

    def collect_unused_assets(
        self,
        theme_id: str,
        *,
        grace_seconds: float | None = None,
    ) -> list[str]:
        """Remove assets referenced by neither published nor draft theme when older than grace_seconds."""
        clean_id = self._validate_theme_id(theme_id)
        self._assert_theme_dir_candidate(clean_id)
        with self._theme_lock(clean_id):
            theme_dir = self._theme_dir(clean_id, must_exist=True)
            return self._collect_unused_assets_unlocked(clean_id, theme_dir, grace_seconds=grace_seconds)

    def _read_licenses_unlocked(self, theme_dir: Path) -> dict[str, bytes]:
        lic_dir = theme_dir / "LICENSES"
        if not lic_dir.exists() or _is_link(lic_dir) or not lic_dir.is_dir():
            return {}
        self._assert_safe_inside(lic_dir)
        out: dict[str, bytes] = {}
        for entry in sorted(lic_dir.iterdir(), key=lambda p: p.name):
            if _is_link(entry) or not entry.is_file():
                continue
            if LICENSE_NAME_RE.fullmatch(entry.name):
                out[entry.name] = entry.read_bytes()
        return out

    def snapshot_for_export(
        self,
        theme_id: str,
    ) -> tuple[dict[str, Any], str, dict[str, bytes], dict[str, bytes]]:
        """Read a consistent snapshot of published theme, CSS, referenced assets and licenses under lock."""
        clean_id = self._validate_theme_id(theme_id)
        self._assert_theme_dir_candidate(clean_id)
        with self._theme_lock(clean_id):
            theme_dir = self._theme_dir(clean_id, must_exist=True)
            theme, css, _etag, _css_sha, _upd = self._load_published_unlocked(clean_id, theme_dir)

            referenced = set(collect_asset_refs(theme).all) | set(extract_css_asset_hashes(css))
            assets_dir = theme_dir / "assets"
            asset_files: dict[str, bytes] = {}
            if referenced and assets_dir.exists() and not _is_link(assets_dir) and assets_dir.is_dir():
                self._assert_safe_inside(assets_dir)
                for entry in sorted(assets_dir.iterdir(), key=lambda p: p.name):
                    if entry.is_dir() or _is_link(entry):
                        continue
                    match = ASSET_NAME_RE.fullmatch(entry.name)
                    if match and match.group(1) in referenced:
                        asset_files[entry.name] = entry.read_bytes()

            licenses = self._read_licenses_unlocked(theme_dir)
            return theme, css, asset_files, licenses


__all__ = [
    "ASSET_NAME_RE",
    "BLUR_ASSET_NAME_RE",
    "DEFAULT_ASSET_GC_GRACE_SECONDS",
    "LICENSE_NAME_RE",
    "MAX_ASSETS_PER_THEME",
    "MAX_ASSET_BYTES_PER_THEME",
    "MAX_THEMES_PER_USER",
    "THEME_ID_RE",
    "ThemeStore",
    "user_themes_root",
]
