"""Per-user custom theme filesystem store with atomic writes, cross-process locking, drafts, ETags and asset GC."""

from __future__ import annotations

import hashlib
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
    MAX_TOTAL_IMAGE_PIXELS,
    NormalizedAsset,
    inspect_stored_asset,
    normalize_image,
    peek_image_dimensions,
    render_blurred_image_bytes,
    validate_font_woff2,
)
from .models import (
    MAX_FONTS_PER_THEME,
    ThemeAssetError,
    ThemeConflict,
    ThemeCorrupted,
    ThemeError,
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
# Below the package limits (36 MB assets + <= 2 MB licenses + <= 384 KB JSON/CSS < 40 MB even uncompressed).
MAX_ASSETS_PER_THEME = 48
MAX_ASSET_BYTES_PER_THEME = 36 * 1024 * 1024
# Never evict assets unused/uploaded for less than 60s; prefer evicting >= 24h before < 24h under limit pressure.
ASSET_LIMIT_GRACE_SECONDS = 60.0
ASSET_RECENT_UNUSED_SECONDS = 24 * 3600.0
DEFAULT_ASSET_GC_GRACE_SECONDS = 300.0
STALE_TRASH_MAX_AGE_SECONDS = 3600.0
DEFAULT_LOCK_TIMEOUT_SECONDS = 5.0

THEME_ID_RE = re.compile(r"^thm_[a-z0-9]{16,32}\Z")
ASSET_NAME_RE = re.compile(r"^([0-9a-f]{64})\.(webp|png|woff2)\Z")
BLUR_ASSET_NAME_RE = re.compile(r"^([0-9a-f]{64})\.blur(0|4|8|12|16|24|32|40)\.webp\Z")
LICENSE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.txt\Z")
_PUBLISHED_JSON_RE = re.compile(r"^theme\.([0-9a-f]{64})\.json\Z")
_PUBLISHED_CSS_RE = re.compile(r"^theme\.([0-9a-f]{64})\.css\Z")
_DRAFT_DISCARDED_MARKER = ".discarded"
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


def _atomic_write_bytes(target: Path, data: bytes, *, create_parents: bool = True) -> None:
    if create_parents:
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


def _encode_publish_manifest(theme_json_bytes: bytes, css_bytes: bytes | None) -> bytes:
    payload = {
        "json_sha256": hashlib.sha256(theme_json_bytes).hexdigest(),
        "css_sha256": hashlib.sha256(css_bytes).hexdigest() if css_bytes else None,
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _cleanup_stale_entries(
    directory: Path,
    prefixes: tuple[str, ...],
    *,
    max_age_seconds: float = STALE_TRASH_MAX_AGE_SECONDS,
) -> None:
    if not directory.exists() or _is_link(directory) or not directory.is_dir():
        return
    now = time.time()
    try:
        entries = list(directory.iterdir())
    except OSError:
        return
    for entry in entries:
        if not entry.name.startswith(prefixes):
            continue
        if _is_link(entry):
            continue
        try:
            age = now - entry.stat().st_mtime
        except OSError:
            continue
        if age < max_age_seconds:
            continue
        try:
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)
        except OSError:
            pass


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

    @contextmanager
    def _blur_lock(self, theme_id: str, sha: str, radius: int) -> Iterator[None]:
        clean_id = self._validate_theme_id(theme_id)
        with self._lock_path(self.root / ".locks" / f"blur_{clean_id}_{sha}_{radius}"):
            yield

    def _read_css_file_raw(self, css_path: Path) -> tuple[str, bytes | None]:
        if not css_path.exists():
            return "", None
        if _is_link(css_path) or not css_path.is_file():
            raise ThemeCorrupted(f"Invalid CSS file at {css_path.name}")
        try:
            raw = css_path.read_bytes()
        except OSError as exc:
            raise ThemeCorrupted("Corrupted or unreadable CSS file") from exc
        try:
            return validate_css_text(raw), raw
        except ThemeValidationError as exc:
            raise ThemeCorrupted(f"Corrupted CSS file: {exc.message}") from exc

    def _read_css_file(self, css_path: Path) -> str:
        text, _raw = self._read_css_file_raw(css_path)
        return text

    def _read_publish_pointer(self, theme_id: str, theme_dir: Path) -> tuple[str, str | None, Path]:
        publish_path = theme_dir / "publish.json"
        if not publish_path.exists():
            raise ThemeCorrupted(f"Theme {theme_id!r} is missing publish.json")
        if _is_link(publish_path) or not publish_path.is_file():
            raise ThemeCorrupted(f"Theme {theme_id!r} has invalid publish manifest")
        try:
            manifest = json.loads(publish_path.read_bytes().decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise ThemeCorrupted(f"Theme {theme_id!r} has corrupted publish manifest") from exc
        if not isinstance(manifest, dict):
            raise ThemeCorrupted(f"Theme {theme_id!r} has corrupted publish manifest")
        expected_json_sha = manifest.get("json_sha256")
        expected_css_sha = manifest.get("css_sha256")
        if not isinstance(expected_json_sha, str) or not _SHA256_RE.fullmatch(expected_json_sha):
            raise ThemeCorrupted(f"Theme {theme_id!r} has corrupted publish manifest")
        if expected_css_sha is not None and (
            not isinstance(expected_css_sha, str) or not _SHA256_RE.fullmatch(expected_css_sha)
        ):
            raise ThemeCorrupted(f"Theme {theme_id!r} has corrupted publish manifest")
        return expected_json_sha, expected_css_sha, publish_path

    @staticmethod
    def _current_pointed_filenames_best_effort(theme_dir: Path) -> tuple[str | None, str | None]:
        publish_path = theme_dir / "publish.json"
        if not publish_path.exists() or _is_link(publish_path) or not publish_path.is_file():
            return None, None
        try:
            manifest = json.loads(publish_path.read_bytes().decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            return None, None
        if not isinstance(manifest, dict):
            return None, None
        json_sha = manifest.get("json_sha256")
        css_sha = manifest.get("css_sha256")
        json_name = f"theme.{json_sha}.json" if isinstance(json_sha, str) and _SHA256_RE.fullmatch(json_sha) else None
        css_name = f"theme.{css_sha}.css" if isinstance(css_sha, str) and _SHA256_RE.fullmatch(css_sha) else None
        return json_name, css_name

    @staticmethod
    def _cleanup_stale_published_files(
        theme_dir: Path,
        *,
        keep_json: str,
        keep_css: str | None,
    ) -> None:
        try:
            entries = list(theme_dir.iterdir())
        except OSError:
            return
        for entry in entries:
            if _is_link(entry) or not entry.is_file():
                continue
            name = entry.name
            if name == keep_json or (keep_css is not None and name == keep_css):
                continue
            if _PUBLISHED_JSON_RE.fullmatch(name) or _PUBLISHED_CSS_RE.fullmatch(name):
                try:
                    entry.unlink(missing_ok=True)
                except OSError:
                    pass

    @staticmethod
    def _ensure_immutable_version_file(target: Path, expected_sha: str, data: bytes) -> bool:
        """Write immutable versioned file if absent or mismatched; return True if newly written."""
        if target.exists() or target.is_symlink():
            if _is_link(target) or not target.is_file():
                raise ThemeCorrupted(f"Invalid theme content file {target.name}")
            try:
                if hashlib.sha256(target.read_bytes()).hexdigest() == expected_sha:
                    return False
            except OSError:
                pass
        _atomic_write_bytes(target, data, create_parents=False)
        return True

    def _write_published_files_unlocked(
        self,
        theme_dir: Path,
        validated_theme: dict[str, Any],
        final_css: str,
    ) -> None:
        """Write immutable versioned content files first, then commit atomically via `publish.json`."""
        json_bytes = _encode_theme_json(validated_theme)
        json_sha = hashlib.sha256(json_bytes).hexdigest()
        css_bytes = final_css.encode("utf-8") if final_css else None
        css_sha = hashlib.sha256(css_bytes).hexdigest() if css_bytes is not None else None

        json_name = f"theme.{json_sha}.json"
        css_name = f"theme.{css_sha}.css" if css_sha is not None else None
        json_path = theme_dir / json_name
        css_path = theme_dir / css_name if css_name is not None else None

        prev_json_name, prev_css_name = self._current_pointed_filenames_best_effort(theme_dir)
        wrote_json = False
        wrote_css = False

        try:
            wrote_json = self._ensure_immutable_version_file(json_path, json_sha, json_bytes)
            if css_bytes is not None and css_sha is not None and css_path is not None:
                wrote_css = self._ensure_immutable_version_file(css_path, css_sha, css_bytes)
            # Single atomic commit point: swap publish.json pointer last
            _atomic_write_bytes(
                theme_dir / "publish.json",
                _encode_publish_manifest(json_bytes, css_bytes),
                create_parents=False,
            )
        except PermissionError as exc:
            if wrote_json and json_name != prev_json_name:
                try:
                    json_path.unlink(missing_ok=True)
                except OSError:
                    pass
            if wrote_css and css_path is not None and css_name != prev_css_name:
                try:
                    css_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise ThemeLockTimeoutError("Theme files are currently in use") from exc
        except OSError as exc:
            if wrote_json and json_name != prev_json_name:
                try:
                    json_path.unlink(missing_ok=True)
                except OSError:
                    pass
            if wrote_css and css_path is not None and css_name != prev_css_name:
                try:
                    css_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise ThemeError("Failed to write theme files", code="theme_storage_error") from exc

        # Post-commit best-effort cleanup of older immutable versions (never touches pointed files)
        self._cleanup_stale_published_files(theme_dir, keep_json=json_name, keep_css=css_name)

    def _load_published_unlocked(self, theme_id: str, theme_dir: Path) -> tuple[dict[str, Any], str, str, str | None, str]:
        expected_json_sha, expected_css_sha, publish_path = self._read_publish_pointer(theme_id, theme_dir)

        theme_path = theme_dir / f"theme.{expected_json_sha}.json"
        if not theme_path.exists() or _is_link(theme_path) or not theme_path.is_file():
            raise ThemeCorrupted(f"Theme {theme_id!r} is missing pointed theme JSON")
        try:
            raw = theme_path.read_bytes()
        except OSError as exc:
            raise ThemeCorrupted(f"Theme {theme_id!r} has unreadable theme JSON") from exc
        if hashlib.sha256(raw).hexdigest() != expected_json_sha:
            raise ThemeCorrupted(f"Theme {theme_id!r} has inconsistent publish manifest")

        css_path: Path | None = None
        if expected_css_sha is not None:
            css_path = theme_dir / f"theme.{expected_css_sha}.css"
            if not css_path.exists() or _is_link(css_path) or not css_path.is_file():
                raise ThemeCorrupted(f"Theme {theme_id!r} is missing pointed theme CSS")
            css, raw_css = self._read_css_file_raw(css_path)
            if raw_css is None or hashlib.sha256(raw_css).hexdigest() != expected_css_sha:
                raise ThemeCorrupted(f"Theme {theme_id!r} has inconsistent publish manifest")
        else:
            css = ""

        try:
            parsed = parse_theme_json(raw)
            theme = validate_theme(parsed)
        except ThemeValidationError as exc:
            raise ThemeCorrupted(f"Theme {theme_id!r} has corrupted theme JSON: {exc.message}") from exc

        etag = compute_etag(theme, css)
        css_sha = compute_css_sha256(css)
        updated_paths = [publish_path, theme_path]
        if css_path is not None:
            updated_paths.append(css_path)
        updated_at = _format_updated_at(*updated_paths)
        return theme, css, etag, css_sha, updated_at

    @staticmethod
    def _is_discarded_draft_dir(draft_dir: Path) -> bool:
        marker = draft_dir / _DRAFT_DISCARDED_MARKER
        return marker.exists() and not _is_link(marker) and marker.is_file()

    def _try_retire_discarded_draft_unlocked(self, theme_dir: Path) -> None:
        draft_dir = theme_dir / "draft"
        if not draft_dir.exists() or _is_link(draft_dir) or not draft_dir.is_dir():
            return
        if not self._is_discarded_draft_dir(draft_dir):
            return
        obsolete = theme_dir / f".draft_obsolete_{int(time.time())}_{secrets.token_hex(8)}"
        try:
            os.replace(draft_dir, obsolete)
        except OSError:
            return
        try:
            os.utime(obsolete, None)
        except OSError:
            pass
        shutil.rmtree(obsolete, ignore_errors=True)

    def _drop_draft_leftovers_unlocked(self, theme_dir: Path) -> None:
        """Remove every `.draft_trash_*` once a newer draft exists, so recovery can never bring one back."""
        try:
            entries = list(theme_dir.iterdir())
        except OSError:
            return
        for entry in entries:
            if not entry.name.startswith(".draft_trash_") or _is_link(entry) or not entry.is_dir():
                continue
            obsolete = theme_dir / f".draft_obsolete_{int(time.time())}_{secrets.token_hex(8)}"
            try:
                os.replace(entry, obsolete)
            except OSError:
                try:
                    _atomic_write_bytes(entry / _DRAFT_DISCARDED_MARKER, b"1", create_parents=False)
                except OSError:
                    pass
                continue
            try:
                os.utime(obsolete, None)
            except OSError:
                pass
            shutil.rmtree(obsolete, ignore_errors=True)

    def _recover_draft_unlocked(self, theme_dir: Path) -> None:
        """Recover `.draft_trash_*` if a crash happened mid-swap (no `draft/` present), regardless of folder age."""
        draft_dir = theme_dir / "draft"
        if draft_dir.exists() or draft_dir.is_symlink():
            if not _is_link(draft_dir) and draft_dir.is_dir() and self._is_discarded_draft_dir(draft_dir):
                self._try_retire_discarded_draft_unlocked(theme_dir)
            return

        candidates: list[tuple[float, str, Path]] = []
        try:
            entries = list(theme_dir.iterdir())
        except OSError:
            return
        for entry in entries:
            if not entry.name.startswith(".draft_trash_"):
                continue
            if _is_link(entry) or not entry.is_dir():
                continue
            if self._is_discarded_draft_dir(entry):
                continue
            # A partially deleted folder is a leftover of a finished swap, not a draft to recover.
            if not (entry / "theme.json").is_file() or not (entry / "meta.json").is_file():
                continue
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                mtime = 0.0
            candidates.append((mtime, entry.name, entry))

        if not candidates:
            return
        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        best = candidates[0][2]
        try:
            os.replace(best, draft_dir)
        except OSError:
            pass

    def _has_draft_dir(self, theme_dir: Path) -> bool:
        self._recover_draft_unlocked(theme_dir)
        draft_dir = theme_dir / "draft"
        if not draft_dir.exists() or _is_link(draft_dir) or not draft_dir.is_dir():
            return False
        if self._is_discarded_draft_dir(draft_dir):
            return False
        return True

    def _load_draft_unlocked(
        self,
        theme_id: str,
        theme_dir: Path,
    ) -> tuple[dict[str, Any], str, str, str | None, dict[str, str]] | None:
        self._recover_draft_unlocked(theme_dir)
        draft_dir = theme_dir / "draft"
        if not draft_dir.exists():
            return None
        if _is_link(draft_dir) or not draft_dir.is_dir():
            raise ThemeCorrupted(f"Theme {theme_id!r} has invalid draft directory")
        self._assert_safe_inside(draft_dir)
        if self._is_discarded_draft_dir(draft_dir):
            return None

        theme_path = draft_dir / "theme.json"
        meta_path = draft_dir / "meta.json"
        if not theme_path.exists() or _is_link(theme_path) or not theme_path.is_file():
            raise ThemeCorrupted(f"Theme {theme_id!r} draft is missing theme.json")
        if not meta_path.exists() or _is_link(meta_path) or not meta_path.is_file():
            raise ThemeCorrupted(f"Theme {theme_id!r} draft is missing meta.json")

        try:
            raw_theme = theme_path.read_bytes()
        except OSError as exc:
            raise ThemeCorrupted(f"Theme {theme_id!r} has unreadable draft theme.json") from exc
        try:
            theme = validate_theme(parse_theme_json(raw_theme))
        except ThemeValidationError as exc:
            raise ThemeCorrupted(f"Theme {theme_id!r} has corrupted draft theme.json: {exc.message}") from exc

        try:
            meta_raw = json.loads(meta_path.read_bytes().decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise ThemeCorrupted(f"Theme {theme_id!r} has corrupted draft meta.json") from exc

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
                except ThemeAssetError as exc:
                    raise ThemeCorrupted(f"Asset {entry.name} is corrupted: {exc.message}") from exc
                except (OSError, ValueError) as exc:
                    raise ThemeCorrupted(f"Asset {entry.name} is unreadable") from exc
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

    @staticmethod
    def _validate_referenced_image_pixels_from_entries(
        theme: Mapping[str, Any],
        css: str,
        asset_entries: Mapping[str, tuple[bytes, dict[str, Any] | None]],
    ) -> None:
        referenced = set(collect_asset_refs(theme).all) | set(extract_css_asset_hashes(css))
        if not referenced or not asset_entries:
            return
        total_pixels = 0
        for name, (data, _meta) in asset_entries.items():
            match = ASSET_NAME_RE.fullmatch(name)
            if not match:
                continue
            sha, ext = match.group(1), match.group(2)
            if ext == "woff2" or sha not in referenced:
                continue
            w, h = peek_image_dimensions(data)
            total_pixels += w * h
            if total_pixels > MAX_TOTAL_IMAGE_PIXELS:
                raise ThemeLimitError(
                    f"Theme exceeds maximum total of {MAX_TOTAL_IMAGE_PIXELS // 1_000_000} "
                    "megapixels across referenced images"
                )

    def _validate_referenced_image_pixels_unlocked(
        self,
        theme_dir: Path,
        theme: Mapping[str, Any],
        css: str,
    ) -> None:
        referenced = set(collect_asset_refs(theme).all) | set(extract_css_asset_hashes(css))
        if not referenced:
            return
        assets_dir = theme_dir / "assets"
        if not assets_dir.exists() or _is_link(assets_dir) or not assets_dir.is_dir():
            return
        derived_dir = assets_dir / "derived"
        total_pixels = 0
        for entry in sorted(assets_dir.iterdir(), key=lambda p: p.name):
            if entry.is_dir() or _is_link(entry):
                continue
            match = ASSET_NAME_RE.fullmatch(entry.name)
            if not match:
                continue
            sha, ext = match.group(1), match.group(2)
            if ext == "woff2" or sha not in referenced:
                continue
            w: int | None = None
            h: int | None = None
            try:
                size = entry.stat().st_size
            except OSError as exc:
                raise ThemeCorrupted(f"Asset {entry.name} is unreadable") from exc
            cached = self._read_asset_meta_cache(derived_dir, sha, entry.name, size)
            if (
                cached is not None
                and isinstance(cached.get("width"), int)
                and isinstance(cached.get("height"), int)
                and cached["width"] > 0
                and cached["height"] > 0
            ):
                w, h = int(cached["width"]), int(cached["height"])
            else:
                try:
                    w, h = peek_image_dimensions(entry.read_bytes())
                except (ThemeAssetError, OSError) as exc:
                    raise ThemeCorrupted(f"Asset {entry.name} is unreadable") from exc
            total_pixels += w * h
            if total_pixels > MAX_TOTAL_IMAGE_PIXELS:
                raise ThemeLimitError(
                    f"Theme exceeds maximum total of {MAX_TOTAL_IMAGE_PIXELS // 1_000_000} "
                    "megapixels across referenced images"
                )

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

    def _touch_dereferenced_assets_unlocked(
        self,
        theme_dir: Path,
        lost_shas: set[str],
    ) -> None:
        if not lost_shas:
            return
        assets_dir = theme_dir / "assets"
        if not assets_dir.exists() or _is_link(assets_dir) or not assets_dir.is_dir():
            return
        now = time.time()
        try:
            entries = list(assets_dir.iterdir())
        except OSError:
            return
        for entry in entries:
            if entry.is_dir() or _is_link(entry):
                continue
            match = ASSET_NAME_RE.fullmatch(entry.name)
            if match and match.group(1) in lost_shas:
                try:
                    os.utime(entry, (now, now))
                except OSError:
                    pass

    def _referenced_shas_unlocked(
        self,
        theme_id: str,
        theme_dir: Path,
        *,
        include_draft: bool = True,
        tolerate_corrupted_draft: bool = False,
    ) -> tuple[set[str], bool]:
        """Return (referenced_shas, draft_was_corrupted)."""
        referenced: set[str] = set()
        pub_theme, pub_css, _etag, _css_sha, _upd = self._load_published_unlocked(theme_id, theme_dir)
        referenced.update(collect_asset_refs(pub_theme).all)
        referenced.update(extract_css_asset_hashes(pub_css))
        draft_corrupted = False
        if include_draft and self._has_draft_dir(theme_dir):
            try:
                draft_loaded = self._load_draft_unlocked(theme_id, theme_dir)
                if draft_loaded is not None:
                    draft_theme, draft_css, _d_etag, _d_css_sha, _d_meta = draft_loaded
                    referenced.update(collect_asset_refs(draft_theme).all)
                    referenced.update(extract_css_asset_hashes(draft_css))
            except ThemeCorrupted:
                if not tolerate_corrupted_draft:
                    raise
                draft_corrupted = True
        return referenced, draft_corrupted

    @staticmethod
    def _unlink_asset_and_derived(assets_dir: Path, entry: Path, sha: str) -> bool:
        try:
            entry.unlink()
        except OSError:
            return False
        derived_dir = assets_dir / "derived"
        if derived_dir.exists() and not _is_link(derived_dir) and derived_dir.is_dir():
            for derived_file in derived_dir.glob(f"{sha}.*"):
                if not _is_link(derived_file) and derived_file.is_file():
                    try:
                        derived_file.unlink()
                    except OSError:
                        pass
        return True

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

        referenced, draft_corrupted = self._referenced_shas_unlocked(
            theme_id, theme_dir, tolerate_corrupted_draft=True
        )
        if draft_corrupted:
            return []

        grace = self.asset_gc_grace_seconds if grace_seconds is None else float(grace_seconds)
        now = time.time()
        removed: list[str] = []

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
            if self._unlink_asset_and_derived(assets_dir, entry, sha):
                removed.append(entry.name)

        return removed

    def _make_room_for_asset_unlocked(
        self,
        theme_id: str,
        theme_dir: Path,
        assets_dir: Path,
        incoming: NormalizedAsset,
    ) -> list[str]:
        """Evict the minimum number of oldest unused assets to fit `incoming`.

        Preflights whether evicting eligible candidates can actually satisfy all limits;
        if not, deletes NOTHING so failed uploads never destroy existing unused assets.
        Assets unused/uploaded < 60s are NEVER evicted. Assets unused >= 24h are evicted
        before assets unused between 60s and 24h.
        """
        referenced, draft_corrupted = self._referenced_shas_unlocked(
            theme_id, theme_dir, tolerate_corrupted_draft=True
        )
        if draft_corrupted:
            return []

        now = time.time()
        total_count = 0
        total_fonts = 0
        total_bytes = 0
        # Tuple: (mtime, name, entry, sha, size, is_font)
        old_candidates: list[tuple[float, str, Path, str, int, bool]] = []
        recent_candidates: list[tuple[float, str, Path, str, int, bool]] = []

        for entry in assets_dir.iterdir():
            if entry.is_dir() or _is_link(entry):
                continue
            match = ASSET_NAME_RE.fullmatch(entry.name)
            if not match:
                continue
            sha = match.group(1)
            is_font = entry.suffix == ".woff2"
            try:
                st = entry.stat()
            except OSError:
                continue
            total_count += 1
            if is_font:
                total_fonts += 1
            total_bytes += st.st_size
            if sha in referenced:
                continue
            age = now - st.st_mtime
            if age < ASSET_LIMIT_GRACE_SECONDS:
                continue
            item = (st.st_mtime, entry.name, entry, sha, st.st_size, is_font)
            if age >= ASSET_RECENT_UNUSED_SECONDS:
                old_candidates.append(item)
            else:
                recent_candidates.append(item)

        old_candidates.sort(key=lambda t: (t[0], t[1]))
        recent_candidates.sort(key=lambda t: (t[0], t[1]))
        ordered = [*old_candidates, *recent_candidates]

        # Preflight simulation in memory before unlinking anything
        sim_count = total_count
        sim_fonts = total_fonts
        sim_bytes = total_bytes
        chosen_indices: set[int] = set()
        planned: list[tuple[str, Path, str]] = []

        if incoming.kind == "font":
            for idx, (_mtime, name, entry, sha, size, is_font) in enumerate(ordered):
                if sim_fonts < MAX_FONTS_PER_THEME:
                    break
                if not is_font:
                    continue
                chosen_indices.add(idx)
                planned.append((name, entry, sha))
                sim_count -= 1
                sim_fonts -= 1
                sim_bytes -= size
            if sim_fonts >= MAX_FONTS_PER_THEME:
                return []

        for idx, (_mtime, name, entry, sha, size, is_font) in enumerate(ordered):
            if sim_count < MAX_ASSETS_PER_THEME and sim_bytes + incoming.bytes <= MAX_ASSET_BYTES_PER_THEME:
                break
            if idx in chosen_indices:
                continue
            chosen_indices.add(idx)
            planned.append((name, entry, sha))
            sim_count -= 1
            if is_font:
                sim_fonts -= 1
            sim_bytes -= size

        if sim_count >= MAX_ASSETS_PER_THEME or sim_bytes + incoming.bytes > MAX_ASSET_BYTES_PER_THEME:
            return []

        removed: list[str] = []
        for name, entry, sha in planned:
            if self._unlink_asset_and_derived(assets_dir, entry, sha):
                removed.append(name)
        return removed

    def list_themes(self) -> list[dict[str, Any]]:
        """List all themes in this store under each theme's lock; corrupted/locked themes return an `error` field."""
        if not self.root.exists():
            return []
        self._assert_root_safe(create=False)
        summaries: list[dict[str, Any]] = []
        try:
            entries = sorted(self.root.iterdir(), key=lambda p: p.name)
        except OSError as exc:
            raise ThemeError("Failed to list themes directory", code="theme_storage_error") from exc
        for entry in entries:
            if _is_link(entry) or not entry.is_dir():
                continue
            theme_id = entry.name
            if not THEME_ID_RE.fullmatch(theme_id):
                continue
            try:
                with self._theme_lock(theme_id):
                    if not entry.exists() or _is_link(entry) or not entry.is_dir():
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
            except ThemeLockTimeoutError as exc:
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
                        "has_draft": False,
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
        has_draft = False
        if self._has_draft_dir(theme_dir):
            has_draft = True
            try:
                draft_loaded = self._load_draft_unlocked(theme_id, theme_dir)
            except ThemeCorrupted:
                draft_info = {"error": "theme_corrupted"}
            else:
                if draft_loaded is not None:
                    _d_theme, _d_css, d_etag, _d_css_sha, d_meta = draft_loaded
                    draft_info = {
                        "etag": d_etag,
                        "origin": d_meta["origin"],
                        "base_etag": d_meta["base_etag"],
                    }
                else:
                    has_draft = False
        summary = _build_summary(theme_id, theme, etag, css_sha, updated_at, has_draft)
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

    def get_css_check_context(
        self, theme_id: str, *, draft: bool = False
    ) -> tuple[str, dict[str, Any], str, str | None]:
        """Atomically read (etag, assets, raw_css_text, css_sha256) under a single theme lock."""
        clean_id = self._validate_theme_id(theme_id)
        self._assert_theme_dir_candidate(clean_id)
        with self._theme_lock(clean_id):
            theme_dir = self._theme_dir(clean_id, must_exist=True)
            _theme, pub_css, pub_etag, pub_css_sha, _upd = self._load_published_unlocked(clean_id, theme_dir)
            assets = self._inspect_assets_unlocked(theme_dir, write_cache=True)
            if draft:
                draft_loaded = self._load_draft_unlocked(clean_id, theme_dir)
                if draft_loaded is None:
                    raise ThemeNotFoundError(f"Theme {clean_id!r} has no draft")
                return draft_loaded[2], assets, draft_loaded[1], draft_loaded[3]
            return pub_etag, assets, pub_css, pub_css_sha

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
        self._validate_referenced_image_pixels_from_entries(validated_theme, validated_css, asset_entries)

        license_entries: dict[str, bytes] = {}
        for lic_name, lic_bytes in (licenses or {}).items():
            if not LICENSE_NAME_RE.fullmatch(lic_name):
                raise ThemeValidationError([{"path": f"LICENSES/{lic_name}", "message": "Invalid license filename"}])
            license_entries[lic_name] = lic_bytes

        with self._store_lock():
            _cleanup_stale_entries(self.root, (".trash_", ".tmp_"))
            if self._count_themes_unlocked() >= self.max_themes:
                raise ThemeLimitError(f"Maximum of {self.max_themes} themes per user reached")
            theme_id = self._generate_theme_id_unlocked()
            staging = self.root / f".tmp_{secrets.token_hex(10)}"
            target = self.root / theme_id
            try:
                staging.mkdir(parents=True, exist_ok=False)
                self._write_published_files_unlocked(staging, validated_theme, validated_css)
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
            except OSError as exc:
                shutil.rmtree(staging, ignore_errors=True)
                raise ThemeError("Failed to create theme files", code="theme_storage_error") from exc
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
            self._validate_referenced_image_pixels_unlocked(theme_dir, validated_theme, final_css)

            old_refs, _draft_corrupt = self._referenced_shas_unlocked(
                clean_id, theme_dir, tolerate_corrupted_draft=True
            )
            self._write_published_files_unlocked(theme_dir, validated_theme, final_css)

            new_refs, _ = self._referenced_shas_unlocked(
                clean_id, theme_dir, tolerate_corrupted_draft=True
            )
            self._touch_dereferenced_assets_unlocked(theme_dir, old_refs - new_refs)
            return self._build_full_theme_unlocked(clean_id, theme_dir)

    def delete_theme(self, theme_id: str) -> None:
        """Delete a custom theme atomically via rename to `.trash_*` under store & theme locks."""
        clean_id = self._validate_theme_id(theme_id)
        with self._store_lock():
            _cleanup_stale_entries(self.root, (".trash_", ".tmp_"))
            if not (self.root / clean_id).exists():
                raise ThemeNotFoundError(f"Theme {clean_id!r} not found")
            trash_dir = self.root / f".trash_{clean_id}_{secrets.token_hex(8)}"
            with self._theme_lock(clean_id):
                theme_dir = self._theme_dir(clean_id, must_exist=True)
                try:
                    os.replace(theme_dir, trash_dir)
                except PermissionError as exc:
                    raise ThemeLockTimeoutError(
                        "Theme is currently in use and cannot be deleted"
                    ) from exc
                except OSError as exc:
                    raise ThemeError("Failed to delete theme", code="theme_storage_error") from exc
            shutil.rmtree(trash_dir, ignore_errors=True)
            locks_dir = self.root / ".locks"
            for lock_file in (locks_dir / f"{clean_id}.lock", *locks_dir.glob(f"blur_{clean_id}_*.lock")):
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
            self._validate_referenced_image_pixels_unlocked(theme_dir, validated_theme, final_css)

            old_refs = set(collect_asset_refs(_pub_theme).all) | set(extract_css_asset_hashes(pub_css))
            if existing is not None:
                old_refs.update(collect_asset_refs(existing[0]).all)
                old_refs.update(extract_css_asset_hashes(existing[1]))

            draft_dir = theme_dir / "draft"
            if draft_dir.exists() and _is_link(draft_dir):
                raise ThemeCorrupted("Draft directory must not be a symlink")
            if draft_dir.exists() and draft_dir.is_dir() and self._is_discarded_draft_dir(draft_dir):
                obsolete = theme_dir / f".draft_obsolete_{int(time.time())}_{secrets.token_hex(8)}"
                try:
                    os.replace(draft_dir, obsolete)
                except PermissionError as exc:
                    raise ThemeLockTimeoutError("Theme draft is currently in use") from exc
                except OSError as exc:
                    raise ThemeError("Failed to replace discarded draft", code="theme_storage_error") from exc
                try:
                    os.utime(obsolete, None)
                except OSError:
                    pass
                shutil.rmtree(obsolete, ignore_errors=True)

            # Never clean up .draft_trash_* unless a current draft/ exists (otherwise recovery owns it).
            cleanup_prefixes: tuple[str, ...] = (
                (".draft_tmp_", ".draft_obsolete_", ".draft_trash_")
                if draft_dir.exists()
                else (".draft_tmp_", ".draft_obsolete_")
            )
            _cleanup_stale_entries(theme_dir, cleanup_prefixes)

            staging = theme_dir / f".draft_tmp_{secrets.token_hex(8)}"
            old_trash = theme_dir / f".draft_trash_{secrets.token_hex(8)}"
            meta_payload = {"base_etag": resolved_base_etag, "origin": origin}
            moved_old = False
            try:
                staging.mkdir(parents=True, exist_ok=False)
                _write_file_fsync(staging / "theme.json", _encode_theme_json(validated_theme))
                if final_css:
                    _write_file_fsync(staging / "theme.css", final_css.encode("utf-8"))
                _write_file_fsync(
                    staging / "meta.json",
                    json.dumps(meta_payload, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8"),
                )
                if draft_dir.exists():
                    os.replace(draft_dir, old_trash)
                    moved_old = True
                    try:
                        os.utime(old_trash, None)
                    except OSError:
                        pass
                os.replace(staging, draft_dir)
            except PermissionError as exc:
                if moved_old and not draft_dir.exists() and old_trash.exists():
                    try:
                        os.replace(old_trash, draft_dir)
                    except OSError:
                        pass
                shutil.rmtree(staging, ignore_errors=True)
                raise ThemeLockTimeoutError("Theme draft is currently in use") from exc
            except OSError as exc:
                if moved_old and not draft_dir.exists() and old_trash.exists():
                    try:
                        os.replace(old_trash, draft_dir)
                    except OSError:
                        pass
                shutil.rmtree(staging, ignore_errors=True)
                raise ThemeError("Failed to save theme draft", code="theme_storage_error") from exc
            except BaseException:
                if moved_old and not draft_dir.exists() and old_trash.exists():
                    try:
                        os.replace(old_trash, draft_dir)
                    except OSError:
                        pass
                shutil.rmtree(staging, ignore_errors=True)
                raise
            if moved_old:
                self._drop_draft_leftovers_unlocked(theme_dir)

            new_refs = (
                set(collect_asset_refs(_pub_theme).all)
                | set(extract_css_asset_hashes(pub_css))
                | set(collect_asset_refs(validated_theme).all)
                | set(extract_css_asset_hashes(final_css))
            )
            self._touch_dereferenced_assets_unlocked(theme_dir, old_refs - new_refs)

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
        """Discard the theme's draft (even if corrupted) and refresh mtime on newly unreferenced assets."""
        clean_id = self._validate_theme_id(theme_id)
        self._assert_theme_dir_candidate(clean_id)
        with self._theme_lock(clean_id):
            theme_dir = self._theme_dir(clean_id, must_exist=True)
            self._recover_draft_unlocked(theme_dir)
            draft_dir = theme_dir / "draft"
            _cleanup_stale_entries(
                theme_dir,
                (".draft_tmp_", ".draft_obsolete_", ".draft_trash_")
                if draft_dir.exists()
                else (".draft_tmp_", ".draft_obsolete_"),
            )
            if not draft_dir.exists():
                return False
            if _is_link(draft_dir) or not draft_dir.is_dir():
                raise ThemeCorrupted("Draft directory must not be a symlink")
            if self._is_discarded_draft_dir(draft_dir):
                self._try_retire_discarded_draft_unlocked(theme_dir)
                return False

            old_draft_refs: set[str] = set()
            try:
                loaded_draft = self._load_draft_unlocked(clean_id, theme_dir)
                if loaded_draft is not None:
                    old_draft_refs.update(collect_asset_refs(loaded_draft[0]).all)
                    old_draft_refs.update(extract_css_asset_hashes(loaded_draft[1]))
            except ThemeCorrupted:
                pass

            pub_refs: set[str] = set()
            try:
                pub_theme, pub_css, _e, _c, _u = self._load_published_unlocked(clean_id, theme_dir)
                pub_refs.update(collect_asset_refs(pub_theme).all)
                pub_refs.update(extract_css_asset_hashes(pub_css))
            except ThemeCorrupted:
                pass

            self._drop_draft_leftovers_unlocked(theme_dir)
            obsolete_dir = theme_dir / f".draft_obsolete_{int(time.time())}_{secrets.token_hex(8)}"
            try:
                os.replace(draft_dir, obsolete_dir)
            except PermissionError as exc:
                raise ThemeLockTimeoutError("Theme draft is currently in use") from exc
            except OSError as exc:
                raise ThemeError("Failed to discard theme draft", code="theme_storage_error") from exc
            try:
                os.utime(obsolete_dir, None)
            except OSError:
                pass
            shutil.rmtree(obsolete_dir, ignore_errors=True)
            self._touch_dereferenced_assets_unlocked(theme_dir, old_draft_refs - pub_refs)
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
            pub_theme, pub_css, pub_etag, _pub_css_sha, _upd = self._load_published_unlocked(clean_id, theme_dir)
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
            self._validate_referenced_image_pixels_unlocked(theme_dir, d_theme, d_css)

            old_refs = (
                set(collect_asset_refs(pub_theme).all)
                | set(extract_css_asset_hashes(pub_css))
                | set(collect_asset_refs(d_theme).all)
                | set(extract_css_asset_hashes(d_css))
            )
            self._write_published_files_unlocked(theme_dir, d_theme, d_css)

            self._drop_draft_leftovers_unlocked(theme_dir)
            draft_dir = theme_dir / "draft"
            obsolete_dir = theme_dir / f".draft_obsolete_{int(time.time())}_{secrets.token_hex(8)}"
            if draft_dir.exists() and not _is_link(draft_dir) and draft_dir.is_dir():
                try:
                    os.replace(draft_dir, obsolete_dir)
                except OSError:
                    # Never partially delete draft/ with rmtree when busy; mark discarded atomically (or leave intact).
                    try:
                        _atomic_write_bytes(
                            draft_dir / _DRAFT_DISCARDED_MARKER,
                            b"1",
                            create_parents=False,
                        )
                    except OSError:
                        pass
                else:
                    try:
                        os.utime(obsolete_dir, None)
                    except OSError:
                        pass
                    shutil.rmtree(obsolete_dir, ignore_errors=True)

            new_refs = set(collect_asset_refs(d_theme).all) | set(extract_css_asset_hashes(d_css))
            self._touch_dereferenced_assets_unlocked(theme_dir, old_refs - new_refs)
            return self._build_full_theme_unlocked(clean_id, theme_dir)

    @staticmethod
    def _asset_limit_kind(assets_dir: Path, incoming: NormalizedAsset) -> Literal["fonts", "count", "bytes"] | None:
        """Identify which asset limit storing `incoming` would violate, or None when it fits."""
        stored = [
            p
            for p in assets_dir.iterdir()
            if ASSET_NAME_RE.fullmatch(p.name) and not _is_link(p) and p.is_file()
        ]
        if incoming.kind == "font" and sum(p.suffix == ".woff2" for p in stored) >= MAX_FONTS_PER_THEME:
            return "fonts"
        if len(stored) >= MAX_ASSETS_PER_THEME:
            return "count"
        if sum(p.stat().st_size for p in stored) + incoming.bytes > MAX_ASSET_BYTES_PER_THEME:
            return "bytes"
        return None

    @classmethod
    def _asset_limit_reached(cls, assets_dir: Path, incoming: NormalizedAsset) -> str | None:
        """Human-readable name of the limit storing `incoming` would exceed, or None when it fits."""
        kind = cls._asset_limit_kind(assets_dir, incoming)
        if kind == "fonts":
            return f"{MAX_FONTS_PER_THEME} fonts"
        if kind == "count":
            return f"{MAX_ASSETS_PER_THEME} assets"
        if kind == "bytes":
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
                self._make_room_for_asset_unlocked(clean_id, theme_dir, assets_dir, normalized)
                if limit := self._asset_limit_reached(assets_dir, normalized):
                    raise ThemeLimitError(f"Theme already has the maximum of {limit}")

            try:
                if target.exists():
                    now = time.time()
                    os.utime(target, (now, now))
                else:
                    _atomic_write_bytes(target, normalized.data)
            except PermissionError as exc:
                raise ThemeLockTimeoutError("Theme asset file is currently in use") from exc
            except OSError as exc:
                raise ThemeError("Failed to store theme asset", code="theme_storage_error") from exc

            meta = normalized.to_metadata_dict()
            self._write_asset_meta_cache(assets_dir / "derived", normalized.sha256, meta)
            return meta

    def _ensure_blurred_asset(self, clean_id: str, sha: str, radius: int) -> tuple[Path, bytes]:
        """Generate blurred WebP outside the theme lock using a per-derived-asset lock."""
        # Step 1: Under theme lock, quickly check cache or read source image bytes into memory
        with self._theme_lock(clean_id):
            theme_dir = self._theme_dir(clean_id, must_exist=True)
            assets_dir = theme_dir / "assets"
            if not assets_dir.exists() or _is_link(assets_dir) or not assets_dir.is_dir():
                raise ThemeNotFoundError(f"Asset {sha}.blur{radius}.webp not found")
            self._assert_safe_inside(assets_dir)
            derived_dir = assets_dir / "derived"
            if derived_dir.exists() and _is_link(derived_dir):
                raise ThemeAssetError("Derived asset directory must not be a symlink")
            target = derived_dir / f"{sha}.blur{radius}.webp"
            if target.exists():
                if _is_link(target) or not target.is_file():
                    raise ThemeAssetError("Derived asset must not be a symlink")
                try:
                    return target, target.read_bytes()
                except OSError as exc:
                    raise ThemeError("Failed to read blurred asset", code="theme_storage_error") from exc

            source_path: Path | None = None
            for ext in ("webp", "png"):
                candidate = assets_dir / f"{sha}.{ext}"
                if _is_link(candidate):
                    raise ThemeAssetError("Symlinked asset is not allowed")
                if candidate.is_file():
                    self._assert_safe_inside(candidate)
                    source_path = candidate
                    break
            if source_path is None:
                raise ThemeNotFoundError(f"Image asset {sha} not found")
            try:
                source_bytes = source_path.read_bytes()
            except OSError as exc:
                raise ThemeError("Failed to read source asset", code="theme_storage_error") from exc

        # Step 2: Outside theme lock, acquire per-derived-asset lock and compute blur
        with self._blur_lock(clean_id, sha, radius):
            # Whoever held the lock before us may have just produced this very file.
            with self._theme_lock(clean_id):
                if target.is_file() and not _is_link(target) and not _is_link(derived_dir):
                    try:
                        return target, target.read_bytes()
                    except OSError:
                        pass
            blurred_bytes = render_blurred_image_bytes(source_bytes, radius)

            # Step 3: Persist derived file under theme lock, NEVER using mkdir(parents=True)
            with self._theme_lock(clean_id):
                if (
                    not theme_dir.exists()
                    or _is_link(theme_dir)
                    or not theme_dir.is_dir()
                    or not assets_dir.exists()
                    or _is_link(assets_dir)
                    or not assets_dir.is_dir()
                ):
                    raise ThemeNotFoundError(f"Theme {clean_id!r} not found")
                self._assert_safe_inside(assets_dir)
                if target.exists():
                    if _is_link(target) or not target.is_file():
                        raise ThemeAssetError("Derived asset must not be a symlink")
                    try:
                        return target, target.read_bytes()
                    except OSError:
                        pass
                if derived_dir.exists():
                    if _is_link(derived_dir) or not derived_dir.is_dir():
                        raise ThemeAssetError("Derived asset directory must not be a symlink")
                else:
                    try:
                        derived_dir.mkdir(parents=False, exist_ok=True)
                    except OSError as exc:
                        if not theme_dir.exists() or not assets_dir.exists():
                            raise ThemeNotFoundError(f"Theme {clean_id!r} not found") from exc
                        return target, blurred_bytes
                try:
                    _atomic_write_bytes(target, blurred_bytes, create_parents=False)
                except OSError as exc:
                    if not theme_dir.exists():
                        raise ThemeNotFoundError(f"Theme {clean_id!r} not found") from exc
                return target, blurred_bytes

    def read_asset_bytes(self, theme_id: str, asset_name: str) -> tuple[bytes, str]:
        """Read stored asset bytes under lock so handles are closed before returning (Windows-safe)."""
        clean_id = self._validate_theme_id(theme_id)
        if not isinstance(asset_name, str):
            raise ThemeNotFoundError("Invalid asset name")
        self._assert_theme_dir_candidate(clean_id)

        match = ASSET_NAME_RE.fullmatch(asset_name)
        if match:
            ext = match.group(2)
            with self._theme_lock(clean_id):
                theme_dir = self._theme_dir(clean_id, must_exist=True)
                target = theme_dir / "assets" / asset_name
                if not target.exists() or _is_link(target) or not target.is_file():
                    raise ThemeNotFoundError(f"Asset {asset_name!r} not found")
                self._assert_safe_inside(target)
                try:
                    return target.read_bytes(), ASSET_MEDIA_TYPES[ext]
                except OSError as exc:
                    raise ThemeError("Failed to read theme asset", code="theme_storage_error") from exc

        blur_match = BLUR_ASSET_NAME_RE.fullmatch(asset_name)
        if blur_match:
            sha = blur_match.group(1)
            radius = int(blur_match.group(2))
            _path, data = self._ensure_blurred_asset(clean_id, sha, radius)
            return data, "image/webp"

        raise ThemeNotFoundError(f"Asset {asset_name!r} not found")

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
            out, _data = self._ensure_blurred_asset(clean_id, sha, radius)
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
    "MAX_TOTAL_IMAGE_PIXELS",
    "THEME_ID_RE",
    "ThemeStore",
    "user_themes_root",
]
