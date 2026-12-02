"""Unified safe file download contract for conversation files and profile files (R-69).

Preserves inline rendering for safe images, PDF, and audio/video media types in full parity
with ``src/agentos/uploads/media.py``, while forcing active/scriptable types (.svg, .html,
.xhtml, .js, .xml) and opaque downloads to ``Content-Disposition: attachment`` with
``application/octet-stream``, ``X-Content-Type-Options: nosniff``, and ``Cache-Control: private, no-store``.
"""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote

INLINE_SAFE_MEDIA_TYPES: frozenset[str] = frozenset(
    {
        # Safe raster images
        "image/png",
        "image/jpeg",
        "image/webp",
        "image/gif",
        # PDF
        "application/pdf",
        # Audio (parity with uploads/media.py:70-96)
        "audio/mpeg",
        "audio/wav",
        "audio/ogg",
        "audio/opus",
        "audio/flac",
        "audio/aac",
        "audio/mp4",
        "audio/webm",
        # Video (parity with uploads/media.py:70-96)
        "video/mp4",
        "video/webm",
        "video/quicktime",
        "video/x-matroska",
    }
)

INLINE_BLOCKED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".svg",
        ".svgz",
        ".html",
        ".htm",
        ".xhtml",
        ".js",
        ".mjs",
        ".cjs",
        ".xml",
        ".xsl",
        ".xslt",
    }
)

INLINE_BLOCKED_MEDIA_TYPES: frozenset[str] = frozenset(
    {
        "image/svg+xml",
        "text/html",
        "application/xhtml+xml",
        "text/javascript",
        "application/javascript",
        "application/x-javascript",
        "text/xml",
        "application/xml",
    }
)

_ASCII_FALLBACK_RE = re.compile(r"[^A-Za-z0-9._\- ]+")


def _safe_filename(filename: str) -> str:
    base = Path(str(filename or "download")).name
    cleaned = base.replace("\r", "").replace("\n", "").replace("\x00", "").strip()
    return cleaned or "download"


def _content_disposition_value(disposition: str, filename: str) -> str:
    clean_name = _safe_filename(filename)
    ascii_fallback = _ASCII_FALLBACK_RE.sub("_", clean_name).replace('"', "'").strip() or "download"
    encoded = quote(clean_name, safe="")
    return f'{disposition}; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'


def resolve_safe_download(
    filename: str,
    media_type: str,
    *,
    disposition: str = "attachment",
    opaque: bool = False,
) -> tuple[str, str, dict[str, str]]:
    """Return ``(effective_media_type, effective_disposition, headers)`` enforcing R-69."""
    clean_name = _safe_filename(filename)
    ext = Path(clean_name).suffix.lower()
    raw_mime = str(media_type or "application/octet-stream").split(";", 1)[0].strip().lower()
    requested = "inline" if str(disposition or "").strip().lower() == "inline" else "attachment"

    is_blocked = ext in INLINE_BLOCKED_EXTENSIONS or raw_mime in INLINE_BLOCKED_MEDIA_TYPES
    if opaque or is_blocked:
        effective_disposition = "attachment"
        effective_media_type = "application/octet-stream"
    elif requested == "inline" and raw_mime in INLINE_SAFE_MEDIA_TYPES:
        effective_disposition = "inline"
        effective_media_type = raw_mime
    else:
        effective_disposition = "attachment"
        effective_media_type = raw_mime or "application/octet-stream"

    headers = download_headers(clean_name, effective_media_type, effective_disposition)
    return effective_media_type, effective_disposition, headers


def download_headers(
    filename: str,
    media_type: str = "application/octet-stream",
    disposition: str = "attachment",
) -> dict[str, str]:
    """Build hardened HTTP download headers with RFC 5987 ``filename*``, ``nosniff``, and ``no-store``."""
    clean_name = _safe_filename(filename)
    ext = Path(clean_name).suffix.lower()
    raw_mime = str(media_type or "application/octet-stream").split(";", 1)[0].strip().lower()
    effective_disp = "inline" if str(disposition or "").strip().lower() == "inline" else "attachment"
    if (
        effective_disp == "inline"
        and (
            ext in INLINE_BLOCKED_EXTENSIONS
            or raw_mime in INLINE_BLOCKED_MEDIA_TYPES
            or raw_mime not in INLINE_SAFE_MEDIA_TYPES
        )
    ):
        effective_disp = "attachment"
    return {
        "Content-Disposition": _content_disposition_value(effective_disp, clean_name),
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    }


__all__ = [
    "INLINE_BLOCKED_EXTENSIONS",
    "INLINE_BLOCKED_MEDIA_TYPES",
    "INLINE_SAFE_MEDIA_TYPES",
    "download_headers",
    "resolve_safe_download",
]
