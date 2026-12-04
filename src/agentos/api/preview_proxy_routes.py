"""Authenticated reverse proxy for per-profile sandboxed preview dev servers (WS1.5)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
import httpx

from agentos.api.contracts import ApplicationNotFoundError
from agentos.code_mode.preview_server import (
    PreviewServerError,
    _validate_loopback_url,
    blocked_preview_loopback_ports,
    resolve_active_preview_target,
    validate_preview_uds_path,
)

_HOP_BY_HOP_HEADERS: frozenset[str] = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)

_STRIPPED_REQUEST_HEADERS: frozenset[str] = _HOP_BY_HOP_HEADERS | frozenset(
    {
        "host",
        "cookie",
        "authorization",
        "x-csrf-token",
        "x-forwarded-for",
        "x-forwarded-host",
        "x-forwarded-proto",
        "forwarded",
        "content-length",
    }
)

_STRIPPED_RESPONSE_HEADERS: frozenset[str] = _HOP_BY_HOP_HEADERS | frozenset(
    {
        "content-encoding",
        "content-length",
        "set-cookie",
    }
)

_PROXY_TIMEOUT_SECONDS = 15.0


def _error_response(status_code: int, code: str, category: str) -> JSONResponse:
    return JSONResponse(
        {
            "error": {
                "code": code,
                "category": category,
                "message_key": code,
                "correlation_id": f"corr_{uuid4().hex}",
                "retryable": False,
                "retry_after": None,
            }
        },
        status_code=status_code,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _orin_backend_port() -> int:
    raw = str(os.getenv("ORIN_BACKEND_PORT") or "").strip()
    if raw.isdigit():
        parsed = int(raw)
        if 1 <= parsed <= 65535:
            return parsed
    return 49200


def _validate_proxy_target(raw_url: str) -> tuple[str, str, int]:
    """Validate that the resolved preview target is strictly an authorized non-internal loopback HTTP(S) origin."""
    try:
        validated = _validate_loopback_url(raw_url)
    except PreviewServerError as exc:
        raise PermissionError(str(exc)) from exc
    if not validated:
        raise PermissionError("preview target url is empty")
    parts = urlsplit(validated)
    port = parts.port
    if port is None or not (1 <= port <= 65535):
        raise PermissionError("preview target url must specify an explicit valid loopback port")
    port_int = int(port)
    if port_int < 1024:
        raise PermissionError(f"proxying to privileged loopback port {port_int} is forbidden")
    if port_int == _orin_backend_port() or port_int in blocked_preview_loopback_ports():
        raise PermissionError(f"proxying to internal service port {port_int} is forbidden")
    host = parts.hostname or ""
    netloc = f"[{host}]:{port_int}" if ":" in host else f"{host}:{port_int}"
    return parts.scheme.lower(), netloc, port_int


def _sanitize_proxy_path(raw_path: str) -> str:
    """Reject scheme/authority/control-character injection in the proxied relative path."""
    text = str(raw_path or "")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise ValueError("control character in preview proxy path")
    if "\\" in text or "@" in text:
        raise ValueError("unsafe character in preview proxy path")
    # Route is `/preview-proxy/{path:path}`: a leading `/` here means the client sent `//...` (protocol-relative).
    if text.startswith("/") or "://" in text:
        raise ValueError("absolute URL injection rejected in preview proxy path")
    segments = text.split("/")
    if any(seg == ".." for seg in segments):
        raise ValueError("path traversal segment rejected in preview proxy path")
    return "/" + text.lstrip("/")


def _verify_conversation_owner(
    services: Any,
    conversation_id: str,
    user_id: str,
) -> dict[str, Any] | None:
    """Verify ``conversation_id`` belongs strictly to ``user_id``; returns None if missing or owned by another profile."""
    conv_app = getattr(services, "conversation_application", None)
    if conv_app is None:
        return None
    try:
        conv = conv_app.get(conversation_id, user_id)
    except ApplicationNotFoundError:
        return None
    if conv is None:
        return None
    owner = conv.get("user_id") if isinstance(conv, dict) else getattr(conv, "user_id", None)
    if owner is not None and str(owner) != str(user_id):
        return None
    return conv if isinstance(conv, dict) else {"conversation_id": conversation_id, "user_id": user_id}


def _is_server_mode(services: Any) -> bool:
    """Return True when running in multi-profile server mode (never trust workspace manifests or host TCP loopback)."""
    caps = getattr(services, "capabilities", None)
    profile_files = bool(getattr(caps, "profile_files", False)) if caps is not None else False
    return bool(profile_files or getattr(services, "sandbox_manager", None) is not None)


def _resolve_target_for_request(
    services: Any,
    conversation_id: str,
    user_id: str,
    workspace_root: Path | None = None,
    *,
    allow_workspace_manifest_fallback: bool = True,
) -> dict[str, Any] | None:
    preview_servers = getattr(services, "preview_servers", None)
    resolve_fn = getattr(preview_servers, "resolve_active_target", None) if preview_servers is not None else None
    if callable(resolve_fn):
        try:
            target = resolve_fn(
                conversation_id,
                user_id=user_id,
                allow_workspace_manifest_fallback=allow_workspace_manifest_fallback,
            )
        except TypeError:
            target = resolve_fn(conversation_id, user_id=user_id)
        if target is not None:
            return target
    return resolve_active_preview_target(
        conversation_id,
        user_id=user_id,
        workspace_root=workspace_root,
        allow_workspace_manifest_fallback=allow_workspace_manifest_fallback,
    )


def register_preview_proxy_routes(
    app: FastAPI,
    services: Any,
    principal_for: Callable[..., Any],
) -> None:
    """Register the authenticated per-conversation preview reverse proxy endpoint."""

    @app.get("/v1/conversations/{conversation_id}/preview-proxy/{path:path}")
    async def preview_proxy(conversation_id: str, path: str, request: Request) -> Response:
        server_mode = _is_server_mode(services)

        def _authorize_and_resolve() -> tuple[str, dict[str, Any] | None, Any | None]:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="conversation.read",
                resource_id=conversation_id,
                purpose="conversation.preview_proxy",
            )
            conv = _verify_conversation_owner(services, conversation_id, principal.user_id)
            if conv is None:
                return principal.user_id, None, None
            raw_ws = conv.get("workspace_path") or conv.get("workspace_root")
            ws_root = Path(raw_ws) if isinstance(raw_ws, (str, Path)) and str(raw_ws).strip() else None
            target = _resolve_target_for_request(
                services,
                conversation_id,
                principal.user_id,
                ws_root,
                allow_workspace_manifest_fallback=not server_mode,
            )
            return principal.user_id, conv, target

        principal_user_id, conv, target = await run_in_threadpool(_authorize_and_resolve)
        if conv is None:
            return _error_response(404, "conversation_not_found", "NOT_FOUND")
        if target is None:
            return _error_response(404, "preview_server_not_found", "NOT_FOUND")

        raw_uds = target.get("uds_path") if isinstance(target, dict) else getattr(target, "uds_path", None)
        raw_url = target.get("url") if isinstance(target, dict) else getattr(target, "url", "")

        validated_uds: Path | None = None
        if raw_uds is not None and str(raw_uds).strip():
            try:
                validated_uds = validate_preview_uds_path(str(raw_uds), user_id=principal_user_id)
            except PermissionError:
                return _error_response(403, "preview_target_forbidden", "FORBIDDEN")
            scheme = "http"
            netloc = "127.0.0.1"
            if raw_url:
                try:
                    scheme, netloc, _port = _validate_proxy_target(str(raw_url))
                except PermissionError:
                    return _error_response(403, "preview_target_forbidden", "FORBIDDEN")
        else:
            if server_mode:
                return _error_response(403, "preview_uds_required_in_server_mode", "FORBIDDEN")
            try:
                scheme, netloc, _port = _validate_proxy_target(str(raw_url or ""))
            except PermissionError:
                return _error_response(403, "preview_target_forbidden", "FORBIDDEN")

        try:
            safe_path = _sanitize_proxy_path(path)
        except ValueError:
            return _error_response(400, "preview_path_invalid", "VALIDATION")

        query = request.url.query
        upstream_url = f"{scheme}://{netloc}{safe_path}"
        if query:
            upstream_url = f"{upstream_url}?{query}"

        # Also drop any headers listed in the incoming Connection header (RFC 7230 hop-by-hop).
        connection_tokens = {
            token.strip().lower()
            for token in request.headers.get("connection", "").split(",")
            if token.strip()
        }
        forward_headers: dict[str, str] = {"host": netloc}
        for key, value in request.headers.items():
            lowered = key.lower()
            if lowered in _STRIPPED_REQUEST_HEADERS or lowered in connection_tokens:
                continue
            forward_headers[key] = value

        client_kwargs: dict[str, Any] = {
            "follow_redirects": False,
            "timeout": _PROXY_TIMEOUT_SECONDS,
            "trust_env": False,
        }
        if validated_uds is not None:
            client_kwargs["transport"] = httpx.AsyncHTTPTransport(uds=str(validated_uds))

        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                upstream = await client.get(upstream_url, headers=forward_headers)
        except httpx.TimeoutException:
            return _error_response(504, "preview_upstream_timeout", "UPSTREAM_TIMEOUT")
        except httpx.HTTPError:
            return _error_response(502, "preview_upstream_unreachable", "BAD_GATEWAY")

        resp_conn_tokens = {
            token.strip().lower()
            for token in upstream.headers.get("connection", "").split(",")
            if token.strip()
        }
        safe_headers: dict[str, str] = {}
        for key, value in upstream.headers.items():
            lowered = key.lower()
            if lowered in _STRIPPED_RESPONSE_HEADERS or lowered in resp_conn_tokens:
                continue
            safe_headers[key] = value
        safe_headers["Cache-Control"] = "no-store"
        safe_headers["X-Content-Type-Options"] = "nosniff"
        safe_headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        safe_headers.setdefault("Referrer-Policy", "no-referrer")

        return Response(
            content=upstream.content,
            status_code=upstream.status_code,
            headers=safe_headers,
            media_type=upstream.headers.get("content-type"),
        )


__all__ = ["register_preview_proxy_routes"]
