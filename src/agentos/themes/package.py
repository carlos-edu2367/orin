"""Deterministic export and hardened import for `.orintheme` zip packages."""

from __future__ import annotations

import hashlib
import io
import json
import re
import stat
import struct
import zipfile
import zlib
from typing import Any

from .assets import (
    MAX_FONT_BYTES,
    MAX_IMAGE_BYTES,
    MAX_IMPORT_ANIMATION_PIXELS,
    MAX_TOTAL_IMAGE_PIXELS,
    NormalizedAsset,
    normalize_image,
    peek_animation_pixels,
    peek_image_dimensions,
    validate_font_woff2,
)
from .models import (
    MAX_FONTS_PER_THEME,
    MAX_THEME_CSS_BYTES,
    MAX_THEME_JSON_BYTES,
    ThemeAssetError,
    ThemePackageError,
    ThemeValidationError,
    collect_asset_refs,
    extract_css_asset_hashes,
    parse_theme_json,
    rewrite_asset_refs,
    validate_asset_kinds,
    validate_css_text,
    validate_theme,
)
from .store import LICENSE_NAME_RE, ThemeStore

MAX_PACKAGE_COMPRESSED_BYTES = 40 * 1024 * 1024  # 40 MB
MAX_PACKAGE_EXTRACTED_BYTES = 80 * 1024 * 1024  # 80 MB
MAX_PACKAGE_ENTRIES = 64
MAX_PACKAGE_CD_BYTES = 64 * 1024  # 64 KiB (max 64 legitimate entries use ~10 KiB)
MAX_IMPORT_TOTAL_IMAGE_PIXELS = MAX_TOTAL_IMAGE_PIXELS  # 200 megapixels CPU cap across images to normalize
MAX_LICENSE_BYTES = 256 * 1024  # 256 KB
# theme.json + theme.css + store.MAX_ASSETS_PER_THEME + licenses stay under MAX_PACKAGE_ENTRIES.
MAX_LICENSE_FILES = 8
_READ_CHUNK_BYTES = 64 * 1024
_ALLOWED_ZIP_COMPRESSION_TYPES = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
_EOCD_SIGNATURE = b"PK\x05\x06"
_ZIP64_LOCATOR_SIGNATURE = b"PK\x06\x07"
_EOCD_MIN_SIZE = 22
_EOCD_MAX_COMMENT = 65535

_DETERMINISTIC_ZIP_TIME = (2026, 1, 1, 0, 0, 0)
_IMPORT_ASSET_RE = re.compile(r"^assets/([0-9a-f]{64})\.(png|webp|jpg|jpeg|woff2)\Z")
_IMPORT_LICENSE_RE = re.compile(r"^LICENSES/([A-Za-z0-9][A-Za-z0-9._-]{0,63}\.txt)\Z")
_ALLOWED_EMPTY_DIRS = frozenset({"assets/", "LICENSES/"})
_FORBIDDEN_NAME_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\\:]")

_WINDOWS_RESERVED_STEMS = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)


def _make_deterministic_zip_info(arcname: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(filename=arcname, date_time=_DETERMINISTIC_ZIP_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3  # Unix
    info.external_attr = (stat.S_IFREG | 0o644) << 16
    return info


def export_theme_package(store: ThemeStore, theme_id: str) -> bytes:
    """Export a published theme to a deterministic `.orintheme` zip archive.

    Excludes drafts, derived blur images and unreferenced assets; includes LICENSES/*.txt if present.
    """
    theme, css, asset_files, licenses = store.snapshot_for_export(theme_id)

    entries: dict[str, bytes] = {
        "theme.json": json.dumps(
            theme,
            ensure_ascii=False,
            allow_nan=False,
            indent=2,
            sort_keys=True,
        ).encode("utf-8"),
    }
    if css:
        entries["theme.css"] = css.encode("utf-8")
    for asset_name, data in asset_files.items():
        entries[f"assets/{asset_name}"] = data
    for lic_name, data in licenses.items():
        entries[f"LICENSES/{lic_name}"] = data

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname in sorted(entries.keys()):
            zf.writestr(_make_deterministic_zip_info(arcname), entries[arcname])
    return buf.getvalue()


def _inspect_zip_eocd_and_check_limits(raw_zip: bytes) -> int:
    """Validate End of Central Directory before opening zipfile; reject ZIP64, huge CD, and > MAX_PACKAGE_ENTRIES.

    Always validates the LAST `PK\\x05\\x06` signature in the archive (matching Python's `zipfile._EndRecData`)
    so ambiguous two-EOCD archives cannot bypass pre-checks while legitimate image bytes containing
    `PK\\x05\\x06` earlier in the file remain accepted.
    """
    total_len = len(raw_zip)
    if total_len < _EOCD_MIN_SIZE:
        raise ThemePackageError("Invalid zip archive: file is too small")

    search_start = max(0, total_len - (_EOCD_MIN_SIZE + _EOCD_MAX_COMMENT))
    eocd_pos = raw_zip.rfind(_EOCD_SIGNATURE, search_start)
    if eocd_pos == -1 or eocd_pos + _EOCD_MIN_SIZE > total_len:
        raise ThemePackageError("Invalid zip archive: missing End of Central Directory record")

    comment_len = struct.unpack_from("<H", raw_zip, eocd_pos + 20)[0]
    if eocd_pos + _EOCD_MIN_SIZE + comment_len != total_len:
        raise ThemePackageError("Invalid zip archive: trailing data or ambiguous End of Central Directory")

    if eocd_pos >= 20 and raw_zip[eocd_pos - 20 : eocd_pos - 16] == _ZIP64_LOCATOR_SIGNATURE:
        raise ThemePackageError("ZIP64 archives are not supported")

    (
        disk_num,
        cd_disk,
        entries_on_disk,
        total_entries,
        cd_size,
        cd_offset,
        _comment_len,
    ) = struct.unpack_from("<HHHHIIH", raw_zip, eocd_pos + 4)

    if (
        disk_num == 0xFFFF
        or cd_disk == 0xFFFF
        or entries_on_disk == 0xFFFF
        or total_entries == 0xFFFF
        or cd_size == 0xFFFFFFFF
        or cd_offset == 0xFFFFFFFF
    ):
        raise ThemePackageError("ZIP64 archives are not supported")

    if disk_num != 0 or cd_disk != 0 or entries_on_disk != total_entries:
        raise ThemePackageError("Multi-disk zip archives are not supported")

    if cd_size > MAX_PACKAGE_CD_BYTES:
        raise ThemePackageError(
            f"Invalid zip archive: Central Directory exceeds maximum size of {MAX_PACKAGE_CD_BYTES} bytes"
        )

    if cd_offset + cd_size > eocd_pos:
        raise ThemePackageError("Invalid zip archive: corrupted Central Directory bounds")

    if total_entries > MAX_PACKAGE_ENTRIES:
        raise ThemePackageError(f"Package exceeds maximum of {MAX_PACKAGE_ENTRIES} entries")

    return total_entries


def _check_entry_security_and_classify(info: zipfile.ZipInfo) -> tuple[str, Any, int]:
    """Validate zip entry metadata & path against closed allowlist.

    Returns (kind, detail, per_entry_max_bytes).
    """
    if info.flag_bits & 0x1:
        raise ThemePackageError(f"Encrypted zip entry is not allowed: {info.filename!r}")

    if info.compress_type not in _ALLOWED_ZIP_COMPRESSION_TYPES:
        raise ThemePackageError(
            f"Unsupported zip compression method ({info.compress_type}) for entry {info.filename!r}"
        )

    unix_mode = (info.external_attr >> 16) & 0xFFFF
    file_type = stat.S_IFMT(unix_mode)
    if file_type not in (0, stat.S_IFREG, stat.S_IFDIR):
        raise ThemePackageError(f"Special file or symlink entry is not allowed: {info.filename!r}")

    name = info.filename
    if not name:
        raise ThemePackageError("Empty zip entry path is not allowed")
    if name.startswith("/"):
        raise ThemePackageError(f"Absolute path is not allowed: {name!r}")
    if _FORBIDDEN_NAME_CHAR_RE.search(name):
        raise ThemePackageError(f"Forbidden character in zip entry path: {name!r}")

    is_dir = name.endswith("/") or file_type == stat.S_IFDIR
    trimmed = name[:-1] if name.endswith("/") else name
    segments = trimmed.split("/")
    for seg in segments:
        if not seg or seg in (".", ".."):
            raise ThemePackageError(f"Invalid path segment in zip entry: {name!r}")
        if seg.endswith(" ") or seg.endswith("."):
            raise ThemePackageError(f"Trailing dot/space in zip entry: {name!r}")
        stem = seg.split(".", 1)[0].rstrip(" .").lower()
        if stem in _WINDOWS_RESERVED_STEMS:
            raise ThemePackageError(f"Windows reserved filename is not allowed: {name!r}")

    if is_dir:
        if name in _ALLOWED_EMPTY_DIRS:
            return "dir", name, 0
        raise ThemePackageError(f"Directory entry not allowed in package: {name!r}")

    if name == "theme.json":
        return "theme_json", None, MAX_THEME_JSON_BYTES
    if name == "theme.css":
        return "theme_css", None, MAX_THEME_CSS_BYTES

    asset_match = _IMPORT_ASSET_RE.fullmatch(name)
    if asset_match:
        sha, ext = asset_match.group(1), asset_match.group(2)
        cap = MAX_FONT_BYTES if ext == "woff2" else MAX_IMAGE_BYTES
        return "asset", (sha, ext), cap

    lic_match = _IMPORT_LICENSE_RE.fullmatch(name)
    if lic_match and LICENSE_NAME_RE.fullmatch(lic_match.group(1)):
        return "license", lic_match.group(1), MAX_LICENSE_BYTES

    raise ThemePackageError(f"Path is not in the allowed package manifest: {name!r}")


def _read_entry_bounded(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    entry_limit: int,
    remaining_total: int,
) -> bytes:
    """Read real uncompressed bytes in bounded chunks, never trusting zip header sizes."""
    chunks: list[bytes] = []
    read_bytes = 0
    max_allowed = min(entry_limit, remaining_total)
    try:
        with zf.open(info, "r") as stream:
            while True:
                chunk = stream.read(_READ_CHUNK_BYTES)
                if not chunk:
                    break
                read_bytes += len(chunk)
                if read_bytes > max_allowed:
                    if read_bytes > remaining_total:
                        raise ThemePackageError(
                            f"Package extracted size exceeds {MAX_PACKAGE_EXTRACTED_BYTES} bytes limit"
                        )
                    raise ThemePackageError(
                        f"Entry {info.filename!r} exceeds maximum allowed size of {entry_limit} bytes"
                    )
                chunks.append(chunk)
    except ThemePackageError:
        raise
    except (RuntimeError, zipfile.BadZipFile, OSError, EOFError, ValueError, NotImplementedError, zlib.error) as exc:
        raise ThemePackageError(f"Failed to extract zip entry {info.filename!r}") from exc
    return b"".join(chunks)


def import_theme_package(store: ThemeStore, raw_zip: bytes) -> dict[str, Any]:
    """Validate and import a `.orintheme` zip archive into `store` using a hardened custom extractor."""
    if not raw_zip:
        raise ThemePackageError("Package archive is empty")
    if len(raw_zip) > MAX_PACKAGE_COMPRESSED_BYTES:
        raise ThemePackageError(
            f"Compressed package exceeds {MAX_PACKAGE_COMPRESSED_BYTES} bytes limit"
        )

    _inspect_zip_eocd_and_check_limits(raw_zip)

    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_zip), "r")
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, EOFError, ValueError, NotImplementedError, zlib.error) as exc:
        raise ThemePackageError("Invalid or unsupported zip archive") from exc

    theme_json_bytes: bytes | None = None
    theme_css_bytes: bytes | None = None
    raw_assets: list[tuple[str, str, bytes]] = []
    licenses: dict[str, bytes] = {}

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_PACKAGE_ENTRIES:
            raise ThemePackageError(
                f"Package has {len(infos)} entries; maximum is {MAX_PACKAGE_ENTRIES}"
            )

        seen_ci: set[str] = set()
        total_extracted = 0

        for info in infos:
            kind, detail, entry_limit = _check_entry_security_and_classify(info)

            # Reject case-insensitive duplicates (including files differing only by case)
            canonical_key = info.filename.rstrip("/").lower() if kind != "dir" else f"dir:{info.filename.lower()}"
            if canonical_key in seen_ci:
                raise ThemePackageError(f"Duplicate zip entry (case-insensitive): {info.filename!r}")
            seen_ci.add(canonical_key)

            remaining = MAX_PACKAGE_EXTRACTED_BYTES - total_extracted
            data = _read_entry_bounded(
                zf,
                info,
                entry_limit=entry_limit,
                remaining_total=remaining,
            )
            total_extracted += len(data)

            if kind == "dir":
                continue
            if kind == "theme_json":
                theme_json_bytes = data
            elif kind == "theme_css":
                theme_css_bytes = data
            elif kind == "asset":
                declared_sha, ext = detail
                raw_assets.append((declared_sha, ext, data))
            elif kind == "license":
                if len(licenses) >= MAX_LICENSE_FILES:
                    raise ThemePackageError(f"Package exceeds {MAX_LICENSE_FILES} license files")
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise ThemePackageError(f"License {detail!r} must be valid UTF-8") from exc
                if "\x00" in text:
                    raise ThemePackageError(f"License {detail!r} must not contain NUL bytes")
                licenses[detail] = data

    if theme_json_bytes is None:
        raise ThemePackageError("Package is missing required theme.json")

    try:
        theme = validate_theme(parse_theme_json(theme_json_bytes))
        css = validate_css_text(theme_css_bytes) if theme_css_bytes is not None else ""
    except ThemeValidationError as exc:
        raise ThemePackageError(exc.message, problems=exc.problems) from exc

    # Verify declared hashes for EVERY asset in the package (even unreferenced ones),
    # then only normalize assets actually referenced by theme.json or theme.css.
    initial_referenced_shas = set(collect_asset_refs(theme).all) | set(extract_css_asset_hashes(css))
    referenced_raw_assets: list[tuple[str, str, bytes]] = []
    for declared_sha, ext, data in raw_assets:
        actual_raw_sha = hashlib.sha256(data).hexdigest()
        if actual_raw_sha != declared_sha:
            raise ThemePackageError(
                f"Asset hash mismatch for assets/{declared_sha}.{ext}: actual content hash is {actual_raw_sha}"
            )
        if declared_sha in initial_referenced_shas:
            referenced_raw_assets.append((declared_sha, ext, data))

    # Pre-check total pixel budget across all referenced images BEFORE decoding pixels
    total_image_pixels = 0
    total_animation_pixels = 0
    for declared_sha, ext, data in referenced_raw_assets:
        if ext == "woff2":
            continue
        try:
            w, h = peek_image_dimensions(data)
            total_animation_pixels += peek_animation_pixels(data)
        except ThemeAssetError as exc:
            raise ThemePackageError(
                f"Invalid asset assets/{declared_sha}.{ext}: {exc.message}",
                path=f"assets/{declared_sha}.{ext}",
            ) from exc
        total_image_pixels += w * h
        if total_animation_pixels > MAX_IMPORT_ANIMATION_PIXELS:
            raise ThemePackageError(
                f"Theme package exceeds {MAX_IMPORT_ANIMATION_PIXELS // 1_000_000} megapixels across animation frames"
            )
        if total_image_pixels > MAX_IMPORT_TOTAL_IMAGE_PIXELS:
            raise ThemePackageError(
                f"Package exceeds maximum total of {MAX_IMPORT_TOTAL_IMAGE_PIXELS // 1_000_000} "
                "megapixels across images"
            )

    sha_remap: dict[str, str] = {}
    normalized_by_sha: dict[str, NormalizedAsset] = {}
    font_shas: set[str] = set()

    for declared_sha, ext, data in referenced_raw_assets:
        try:
            if ext == "woff2":
                norm = validate_font_woff2(data)
            else:
                norm = normalize_image(data)
        except ThemeAssetError as exc:
            raise ThemePackageError(
                f"Invalid asset assets/{declared_sha}.{ext}: {exc.message}",
                path=f"assets/{declared_sha}.{ext}",
            ) from exc

        if norm.kind == "font":
            font_shas.add(norm.sha256)
            if len(font_shas) > MAX_FONTS_PER_THEME:
                raise ThemePackageError(
                    f"Package exceeds maximum of {MAX_FONTS_PER_THEME} fonts per theme"
                )

        if norm.sha256 != declared_sha:
            sha_remap[declared_sha] = norm.sha256
        normalized_by_sha[norm.sha256] = norm

    # Rewrite references if any imported image had to be reencoded (e.g. JPEG -> WebP or EXIF stripped)
    if sha_remap:
        theme = rewrite_asset_refs(theme, sha_remap)
        if css:
            for old_sha, new_sha in sha_remap.items():
                css = css.replace(f"asset:{old_sha}", f"asset:{new_sha}")
        try:
            theme = validate_theme(theme)
            css = validate_css_text(css)
        except ThemeValidationError as exc:
            raise ThemePackageError(exc.message, problems=exc.problems) from exc

    asset_kinds = {sha: asset.kind for sha, asset in normalized_by_sha.items()}
    try:
        validate_asset_kinds(theme, asset_kinds)
    except ThemeValidationError as exc:
        raise ThemePackageError(exc.message, problems=exc.problems) from exc

    # Store only referenced assets (from theme.json and theme.css)
    referenced_shas = set(collect_asset_refs(theme).all) | set(extract_css_asset_hashes(css))
    assets_to_store: dict[str, tuple[bytes, dict[str, Any] | None]] = {}
    for sha in sorted(referenced_shas):
        asset = normalized_by_sha.get(sha)
        if asset is not None:
            assets_to_store[asset.name] = (asset.data, asset.to_metadata_dict())

    return store.create_theme_with_files(
        theme,
        css=css,
        assets=assets_to_store,
        licenses=licenses,
    )


__all__ = [
    "MAX_IMPORT_TOTAL_IMAGE_PIXELS",
    "MAX_LICENSE_BYTES",
    "MAX_LICENSE_FILES",
    "MAX_PACKAGE_CD_BYTES",
    "MAX_PACKAGE_COMPRESSED_BYTES",
    "MAX_PACKAGE_ENTRIES",
    "MAX_PACKAGE_EXTRACTED_BYTES",
    "export_theme_package",
    "import_theme_package",
]
