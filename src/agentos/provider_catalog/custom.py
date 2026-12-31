"""Custom providers: any OpenAI-compatible API the person points Orin at.

A person can have several, so each one is its own provider id (``custom-<slug>``)
and flows through the same credential, catalog and transport paths as the
built-in providers. Both ``http`` and ``https`` are accepted: LM Studio, vLLM
and llama.cpp serve plain HTTP on the local network.
"""
from __future__ import annotations

import ipaddress
import re
import unicodedata
from collections.abc import Collection
from urllib.parse import urlsplit, urlunsplit

import httpx

from .models import CUSTOM_PROVIDER_PREFIX, is_custom_provider

MAX_CUSTOM_PROVIDERS = 30
MAX_DISPLAY_NAME = 80
_MAX_SLUG = 20
_ENDPOINT_SUFFIXES = ("/chat/completions", "/completions", "/embeddings", "/models")
_CARRIER_GRADE_NAT = ipaddress.ip_network("100.64.0.0/10")
_LOCAL_SUFFIXES = (".local", ".lan", ".home", ".internal", ".localhost", ".home.arpa")


def normalize_custom_base_url(value: object) -> str:
    """The API root, whether the person pasted the host, the root or a full endpoint."""
    raw = str(value or "").strip()
    if not raw or any(ch.isspace() or ord(ch) < 32 for ch in raw):
        raise ValueError("custom provider base_url is required")
    parsed = urlsplit(raw)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("custom provider base_url must use http or https")
    if parsed.username or parsed.password:
        raise ValueError("custom provider base_url must not include credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("custom provider base_url must not include query or fragment")
    try:
        port = parsed.port
    except ValueError as error:
        raise ValueError("custom provider base_url has an invalid port") from error
    host = parsed.hostname.lower()
    address = _ip_address(host)
    # Link-local is where cloud machines expose their own credentials (169.254.169.254).
    if address is not None and (address.is_link_local or address.is_multicast or address.is_unspecified):
        raise ValueError("custom provider base_url address is not allowed")
    path = parsed.path.rstrip("/")
    for suffix in _ENDPOINT_SUFFIXES:
        if path.lower().endswith(suffix):
            path = path[: -len(suffix)].rstrip("/")
            break
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    return urlunsplit((parsed.scheme.lower(), netloc, path or "/v1", "", ""))


def is_private_endpoint(base_url: str) -> bool:
    """Whether the server is on this machine or on a private network."""
    host = (urlsplit(base_url).hostname or "").lower()
    address = _ip_address(host)
    if address is None:
        return bool(host) and ("." not in host or host.endswith(_LOCAL_SUFFIXES))
    return address.is_private or address.is_loopback or (address.version == 4 and address in _CARRIER_GRADE_NAT)


def _ip_address(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None
    mapped = getattr(address, "ipv4_mapped", None)
    return mapped if mapped is not None else address


def normalize_display_name(value: object) -> str:
    name = " ".join(str(value or "").split())
    if not name or len(name) > MAX_DISPLAY_NAME:
        raise ValueError("custom provider name must have between 1 and 80 characters")
    return name


def custom_provider_id(display_name: str, taken: Collection[str]) -> str:
    """A stable id from the name; a later rename keeps it, so conversations do not lose their model."""
    ascii_name = unicodedata.normalize("NFKD", display_name).encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")[:_MAX_SLUG].strip("-") or "api"
    candidate = f"{CUSTOM_PROVIDER_PREFIX}{slug}"
    number = 2
    while candidate in taken:
        candidate = f"{CUSTOM_PROVIDER_PREFIX}{slug}-{number}"
        number += 1
    return candidate


class CustomModelCatalogClient:
    """Reads ``GET {base_url}/models`` of an OpenAI-compatible server."""

    def __init__(self, *, timeout: float = 15.0, transport: httpx.BaseTransport | None = None) -> None:
        self._timeout = timeout
        self._transport = transport

    def fetch(self, api_key: str, *, base_url: str = "") -> list[dict[str, object]]:
        url = f"{normalize_custom_base_url(base_url)}/models"
        headers = {"accept": "application/json"}
        if api_key.strip():
            headers["authorization"] = f"Bearer {api_key.strip()}"
        # Redirects are not followed: the key was typed for this address only.
        with httpx.Client(timeout=self._timeout, transport=self._transport, follow_redirects=False) as client:
            response = client.get(url, headers=headers)
            response.raise_for_status()
            payload = response.json()
        return _model_items(payload)

    def diagnose(self, api_key: str, *, base_url: str) -> dict[str, object]:
        """Say what is wrong instead of only that something is: every outcome is an answer, not an error."""
        result: dict[str, object] = {
            "status": "ok", "reachable": True, "authenticated": True, "model_count": 0, "http_status": None,
            "base_url": normalize_custom_base_url(base_url),
        }
        try:
            result["model_count"] = len(self.fetch(api_key, base_url=base_url))
        except httpx.HTTPStatusError as error:
            code = error.response.status_code
            result["http_status"] = code
            if code in (401, 403):
                result.update(status="unauthorized", authenticated=False)
            elif code in (404, 405, 501):
                # Some servers only implement chat; their models are typed by hand.
                result["status"] = "no_catalog"
            elif 300 <= code < 400:
                result["status"] = "redirected"
            else:
                result["status"] = "http_error"
        except httpx.TimeoutException:
            result.update(status="timeout", reachable=False, authenticated=False)
        except httpx.HTTPError as error:
            tls = "certificate" in str(error).lower() or "ssl" in str(error).lower()
            result.update(status="tls_error" if tls else "unreachable", reachable=False, authenticated=False)
        except ValueError:
            result["status"] = "invalid_catalog"
        return result


def _model_items(payload: object) -> list[dict[str, object]]:
    """``{"data": [...]}`` is the standard; some servers answer ``{"models": [...]}`` or a bare list."""
    items: object = payload
    if isinstance(payload, dict):
        items = payload.get("data") if isinstance(payload.get("data"), list) else payload.get("models")
    if not isinstance(items, list):
        raise ValueError("custom provider returned an invalid catalog")
    models: list[dict[str, object]] = []
    for item in items:
        if isinstance(item, str):
            item = {"id": item}
        if not isinstance(item, dict):
            continue
        model_id = next(
            (item[key] for key in ("id", "model", "name") if isinstance(item.get(key), str) and str(item[key]).strip()),
            None,
        )
        if model_id is not None:
            models.append({**item, "id": str(model_id).strip()})
    return models


__all__ = [
    "MAX_CUSTOM_PROVIDERS",
    "MAX_DISPLAY_NAME",
    "CustomModelCatalogClient",
    "custom_provider_id",
    "is_custom_provider",
    "is_private_endpoint",
    "normalize_custom_base_url",
    "normalize_display_name",
]
