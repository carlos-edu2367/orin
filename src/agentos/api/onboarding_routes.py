"""Onboarding first-use status endpoint (Onda 2 / R-37)."""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from agentos.api.security import AuthenticatedPrincipal

_CLI_CACHE_LOCK = threading.Lock()
_CLI_CACHE_TS: float = 0.0
_CLI_CACHE_VALUE: list[str] = []
_CLI_CACHE_TTL_SECONDS = 30.0


def _reset_cli_cache_for_tests() -> None:
    global _CLI_CACHE_TS, _CLI_CACHE_VALUE
    with _CLI_CACHE_LOCK:
        _CLI_CACHE_TS = 0.0
        _CLI_CACHE_VALUE = []


def _default_cli_probe() -> list[str]:
    available: list[str] = []
    try:
        from agentos.api.gateway import (
            _inspect_antigravity_cli_status,
            _inspect_claude_cli_status,
            _inspect_codex_cli_status,
        )
    except Exception:
        return available

    for slug, fn in (
        ("claude-cli", _inspect_claude_cli_status),
        ("openai-codex", _inspect_codex_cli_status),
        ("google-antigravity", _inspect_antigravity_cli_status),
    ):
        try:
            info = fn()
            if isinstance(info, dict) and info.get("installed") and info.get("authenticated"):
                available.append(slug)
        except Exception:
            continue
    return available


def _probe_available_clis(services: Any) -> list[str]:
    global _CLI_CACHE_TS, _CLI_CACHE_VALUE
    custom_probe = getattr(services, "onboarding_cli_probe", None)
    if callable(custom_probe):
        return [str(x) for x in custom_probe() if x]

    now_mono = time.monotonic()
    with _CLI_CACHE_LOCK:
        if _CLI_CACHE_TS > 0.0 and (now_mono - _CLI_CACHE_TS) < _CLI_CACHE_TTL_SECONDS:
            return list(_CLI_CACHE_VALUE)

    probed = _default_cli_probe()
    with _CLI_CACHE_LOCK:
        _CLI_CACHE_TS = time.monotonic()
        _CLI_CACHE_VALUE = list(probed)
    return probed


def _configured_providers_for_user(services: Any, user_id: str) -> list[str]:
    engine = None
    for attr in ("provider_configuration", "conversation_application"):
        port = getattr(services, attr, None)
        if port is None:
            continue
        store = getattr(port, "store", port)
        eng = getattr(store, "_engine", None) or getattr(port, "_engine", None)
        if eng is not None:
            engine = eng
            break
    if engine is None:
        return []
    try:
        import sqlalchemy as sa
        from agentos.persistence.postgres.schema import provider_configurations

        with engine.connect() as conn:
            rows = conn.execute(
                sa.select(provider_configurations.c.provider).where(
                    provider_configurations.c.user_id == user_id,
                    provider_configurations.c.enabled.is_(True),
                )
            ).scalars().all()
            return sorted({str(r) for r in rows if r})
    except Exception:
        return []


def register_onboarding_routes(
    app: FastAPI,
    services: Any,
    principal_for: Callable[..., AuthenticatedPrincipal],
) -> None:
    """Register ``GET /v1/onboarding/status``."""

    @app.get("/v1/onboarding/status")
    async def get_onboarding_status(request: Request) -> JSONResponse:
        def _sync() -> dict[str, Any]:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="provider.inspect",
                resource_id=None,
                purpose="onboarding.status",
            )
            configured = _configured_providers_for_user(services, principal.user_id)
            if configured:
                return {
                    "has_configured_provider": True,
                    "configured_providers": configured,
                    "available_clis": [],
                }
            available_clis = _probe_available_clis(services)
            return {
                "has_configured_provider": bool(available_clis),
                "configured_providers": configured,
                "available_clis": available_clis,
            }

        payload = await run_in_threadpool(_sync)
        return JSONResponse(payload)


__all__ = ["register_onboarding_routes"]
