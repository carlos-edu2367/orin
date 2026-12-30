"""REST API routes for unified CLI provider setup, passive status/testing and guided login."""
from __future__ import annotations

from typing import Any, Callable

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from agentos.api.security import AuthenticatedPrincipal
from agentos.providers.cli_setup import (
    get_cli_provider_metadata,
    get_cli_setup_login_manager,
    inspect_cli_setup_status,
    install_cli_provider,
    list_all_cli_setup_statuses,
    normalize_cli_provider,
    test_cli_provider,
)


class CompleteCliSetupLoginPayload(BaseModel):
    code_or_url: str = Field(..., min_length=1, max_length=2048)


def _error_json(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


def _login_manager_for(services: Any) -> Any:
    override = getattr(services, "cli_setup_login_manager", None)
    if override is not None:
        return override
    return get_cli_setup_login_manager()


def _resolve_provider_and_resource(provider: str) -> tuple[str, str]:
    canonical = normalize_cli_provider(provider)
    meta = get_cli_provider_metadata(canonical)
    return canonical, str(meta["orin_provider"])


def register_cli_setup_routes(
    app: FastAPI,
    services: Any,
    principal_for: Callable[..., AuthenticatedPrincipal],
) -> None:
    """Register `/v1/cli-setup/*` routes."""

    @app.get("/v1/cli-setup/status")
    async def list_cli_setup_status(
        request: Request,
        refresh: bool = Query(default=False),
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="provider.inspect",
                resource_id=None,
                purpose="cli_setup.status",
            )
            return JSONResponse(list_all_cli_setup_statuses(refresh=refresh))

        return await run_in_threadpool(_sync)

    @app.get("/v1/cli-setup/{provider}/status")
    async def get_cli_setup_status(
        provider: str,
        request: Request,
        refresh: bool = Query(default=False),
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            try:
                canonical, resource_id = _resolve_provider_and_resource(provider)
            except ValueError as exc:
                return _error_json(400, "invalid_request", str(exc))
            services.security.authorize(
                principal,
                action="provider.inspect",
                resource_id=resource_id,
                purpose="cli_setup.status",
            )
            return JSONResponse(inspect_cli_setup_status(canonical, refresh=refresh))

        return await run_in_threadpool(_sync)

    @app.post("/v1/cli-setup/{provider}/install")
    async def post_cli_setup_install(
        provider: str,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(
                principal,
                action="provider.install",
                origin=request.headers.get("origin"),
            )
            try:
                canonical, resource_id = _resolve_provider_and_resource(provider)
            except ValueError as exc:
                return _error_json(400, "invalid_request", str(exc))
            services.security.authorize(
                principal,
                action="provider.install",
                resource_id=resource_id,
                purpose="cli_setup.install",
            )
            return JSONResponse(install_cli_provider(canonical))

        return await run_in_threadpool(_sync)

    @app.post("/v1/cli-setup/{provider}/test")
    async def post_cli_setup_test(
        provider: str,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(
                principal,
                action="provider.test",
                origin=request.headers.get("origin"),
            )
            try:
                canonical, resource_id = _resolve_provider_and_resource(provider)
            except ValueError as exc:
                return _error_json(400, "invalid_request", str(exc))
            services.security.authorize(
                principal,
                action="provider.test",
                resource_id=resource_id,
                purpose="cli_setup.test",
            )
            return JSONResponse(test_cli_provider(canonical))

        return await run_in_threadpool(_sync)

    @app.post("/v1/cli-setup/{provider}/login/start")
    async def post_cli_setup_login_start(
        provider: str,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(
                principal,
                action="provider.write",
                origin=request.headers.get("origin"),
            )
            try:
                canonical, resource_id = _resolve_provider_and_resource(provider)
            except ValueError as exc:
                return _error_json(400, "invalid_request", str(exc))
            services.security.authorize(
                principal,
                action="provider.write",
                resource_id=resource_id,
                purpose="cli_setup.login.start",
            )
            manager = _login_manager_for(services)
            try:
                payload = manager.start_login(
                    user_id=principal.user_id,
                    provider=canonical,
                )
            except ValueError as exc:
                return _error_json(400, "invalid_request", str(exc))
            return JSONResponse(payload)

        return await run_in_threadpool(_sync)

    @app.get("/v1/cli-setup/{provider}/login/{session_id}")
    async def get_cli_setup_login_poll(
        provider: str,
        session_id: str,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=False)
            try:
                canonical, resource_id = _resolve_provider_and_resource(provider)
            except ValueError as exc:
                return _error_json(400, "invalid_request", str(exc))
            services.security.authorize(
                principal,
                action="provider.inspect",
                resource_id=resource_id,
                purpose="cli_setup.login.poll",
            )
            manager = _login_manager_for(services)
            try:
                payload = manager.poll_login(
                    user_id=principal.user_id,
                    provider=canonical,
                    session_id=session_id,
                )
            except KeyError as exc:
                return _error_json(404, "not_found", str(exc).strip("'\""))
            return JSONResponse(payload)

        return await run_in_threadpool(_sync)

    @app.post("/v1/cli-setup/{provider}/login/{session_id}/complete")
    async def post_cli_setup_login_complete(
        provider: str,
        session_id: str,
        payload: CompleteCliSetupLoginPayload,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(
                principal,
                action="provider.write",
                origin=request.headers.get("origin"),
            )
            try:
                canonical, resource_id = _resolve_provider_and_resource(provider)
            except ValueError as exc:
                return _error_json(400, "invalid_request", str(exc))
            services.security.authorize(
                principal,
                action="provider.write",
                resource_id=resource_id,
                purpose="cli_setup.login.complete",
            )
            manager = _login_manager_for(services)
            try:
                result = manager.complete_login(
                    user_id=principal.user_id,
                    provider=canonical,
                    session_id=session_id,
                    code_or_url=payload.code_or_url,
                )
            except KeyError as exc:
                return _error_json(404, "not_found", str(exc).strip("'\""))
            except ValueError as exc:
                return _error_json(400, "invalid_request", str(exc))
            return JSONResponse(result)

        return await run_in_threadpool(_sync)

    @app.post("/v1/cli-setup/{provider}/login/{session_id}/cancel")
    async def post_cli_setup_login_cancel(
        provider: str,
        session_id: str,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(
                principal,
                action="provider.write",
                origin=request.headers.get("origin"),
            )
            try:
                canonical, resource_id = _resolve_provider_and_resource(provider)
            except ValueError as exc:
                return _error_json(400, "invalid_request", str(exc))
            services.security.authorize(
                principal,
                action="provider.write",
                resource_id=resource_id,
                purpose="cli_setup.login.cancel",
            )
            manager = _login_manager_for(services)
            try:
                cancelled = manager.cancel_login(
                    user_id=principal.user_id,
                    provider=canonical,
                    session_id=session_id,
                )
            except KeyError as exc:
                return _error_json(404, "not_found", str(exc).strip("'\""))
            return JSONResponse({"ok": bool(cancelled), "session_id": session_id, "provider": canonical})

        return await run_in_threadpool(_sync)


__all__ = ["CompleteCliSetupLoginPayload", "register_cli_setup_routes"]
