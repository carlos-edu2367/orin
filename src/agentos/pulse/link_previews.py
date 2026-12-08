"""Safe, zero-SSRF deterministic link preview builder for Pulse messages and initiatives."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import ipaddress
import re
from typing import Any
from urllib.parse import unquote, urlsplit

_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]{1,160})\]\((https?://[^\s)]+)\)")
_BARE_URL_RE = re.compile(r"(?<!\()(?P<url>https?://[^\s<>)\"']+)")
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_BLOCKED_HOST_SUFFIXES = (".local", ".internal", ".localhost", ".localdomain", ".home.arpa")
_TRAILING_PUNCT = ".,;:!?\"')]"


def _is_blocked_ip(host: str) -> bool:
    cleaned = host.strip().strip("[]")
    if "%" in cleaned:
        cleaned = cleaned.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError:
        return False
    if (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    ):
        return True
    if isinstance(addr, ipaddress.IPv4Address) and addr in _CGNAT_NET:
        return True
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        mapped = addr.ipv4_mapped
        if (
            mapped.is_private
            or mapped.is_loopback
            or mapped.is_link_local
            or mapped.is_multicast
            or mapped.is_reserved
            or mapped.is_unspecified
            or mapped in _CGNAT_NET
        ):
            return True
    return False


def validate_public_http_url(raw_url: str | None) -> str | None:
    """Validate that ``raw_url`` is a public ``http(s)`` URL with no userinfo or private/local host.

    Never performs DNS resolution or network I/O.
    """
    if not isinstance(raw_url, str):
        return None
    candidate = raw_url.strip().rstrip(_TRAILING_PUNCT)
    if not candidate or len(candidate) > 2048:
        return None
    if any(ch.isspace() or ord(ch) < 32 for ch in candidate):
        return None

    try:
        parts = urlsplit(candidate)
    except ValueError:
        return None

    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    if "@" in parts.netloc:
        return None

    hostname = (parts.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        return None
    if hostname == "localhost" or any(hostname.endswith(sfx) for sfx in _BLOCKED_HOST_SUFFIXES):
        return None
    if _is_blocked_ip(hostname):
        return None
    # Reject bare single-label hostnames (e.g. intranet hosts like http://redis/ or http://metadata/)
    if "." not in hostname:
        return None

    try:
        _ = parts.port
    except ValueError:
        return None

    return candidate


def _display_domain(url: str) -> str:
    host = (urlsplit(url).hostname or "").strip().lower()
    if host.startswith("www.") and len(host) > 4:
        return host[4:]
    return host


def _fallback_title_from_url(url: str, domain: str) -> str:
    parts = urlsplit(url)
    segments = [unquote(seg).strip() for seg in parts.path.split("/") if seg.strip()]
    if segments:
        tail = re.sub(r"[-_]+", " ", segments[-1]).strip()
        if tail and len(tail) >= 3:
            return f"{domain} — {tail}"[:160]
    return domain[:160]


def _sanitize_thumbnail_library_item_id(raw_id: Any) -> str | None:
    if not isinstance(raw_id, str):
        return None
    clean = raw_id.strip()
    # Strict P0-3 / P0-2 invariant: ONLY promoted local attachment IDs (att_*), never upl_* or remote URLs.
    if clean.startswith("att_") and len(clean) <= 128 and "/" not in clean and "\\" not in clean and ".." not in clean:
        return clean
    return None


def build_safe_link_previews(
    *,
    content: str = "",
    source_links: Sequence[Mapping[str, Any]] = (),
    local_image_attachment_id: str | None = None,
    max_items: int = 3,
) -> list[dict[str, Any]]:
    """Build up to ``max_items`` safe, deterministic ``LinkPreviewItem`` dicts without any external network fetch.

    Allowed fields only: ``url``, ``domain``, ``title``, ``description``, ``thumbnail_library_item_id``.
    Never emits external ``image_url`` fields.
    """
    cap = max(0, min(10, int(max_items)))
    if cap == 0:
        return []

    default_thumb = _sanitize_thumbnail_library_item_id(local_image_attachment_id)
    results: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    def _add(
        raw_url: str | None,
        *,
        title: str | None = None,
        description: str | None = None,
        thumb_id: str | None = None,
    ) -> None:
        if len(results) >= cap:
            return
        safe_url = validate_public_http_url(raw_url)
        if safe_url is None or safe_url in seen_urls:
            return
        seen_urls.add(safe_url)
        domain = _display_domain(safe_url)
        clean_title = " ".join(str(title or "").split()).strip()[:160]
        if not clean_title:
            clean_title = _fallback_title_from_url(safe_url, domain)
        clean_desc = " ".join(str(description or "").split()).strip()[:280] or None
        resolved_thumb = _sanitize_thumbnail_library_item_id(thumb_id) or (
            default_thumb if len(results) == 0 else None
        )
        results.append(
            {
                "url": safe_url,
                "domain": domain,
                "title": clean_title,
                "description": clean_desc,
                "thumbnail_library_item_id": resolved_thumb,
            }
        )

    # 1) Structured source_links (highest priority for title/description)
    for item in source_links:
        if not isinstance(item, Mapping):
            continue
        _add(
            str(item.get("url") or ""),
            title=str(item.get("title") or item.get("label") or "").strip() or None,
            description=str(item.get("description") or "").strip() or None,
            thumb_id=item.get("thumbnail_library_item_id"),
        )

    # 2) Markdown links in body text: [title](url)
    body = str(content or "")
    if body and len(results) < cap:
        for match in _MARKDOWN_LINK_RE.finditer(body):
            anchor = match.group(1).strip()
            url = match.group(2).strip()
            _add(url, title=anchor)
            if len(results) >= cap:
                break

    # 3) Bare URLs in body text
    if body and len(results) < cap:
        for match in _BARE_URL_RE.finditer(body):
            _add(match.group("url"))
            if len(results) >= cap:
                break

    return results


__all__ = [
    "build_safe_link_previews",
    "validate_public_http_url",
]
