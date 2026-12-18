"""REST API routes for multi-account CLI provider management and live switching."""
from __future__ import annotations

from typing import Any, Callable

from fastapi import FastAPI, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from agentos.api.contracts import ApplicationNotFoundError
from agentos.api.security import AuthenticatedPrincipal


class SshFallbackRoutePayload(BaseModel):
    name: str | None = Field(default=None, max_length=64)
    label: str | None = Field(default=None, max_length=120)
    ssh_host: str = Field(..., min_length=1, max_length=255)
    ssh_port: int | None = Field(default=None, ge=1, le=65535)
    ssh_user: str | None = Field(default=None, max_length=64)
    connect_timeout_s: int | None = Field(default=None, ge=2, le=30)


class CreateCliAccountPayload(BaseModel):
    label: str = Field(..., min_length=1, max_length=120)
    account_kind: str = Field(..., min_length=1, max_length=32)
    enabled: bool = True
    email: str | None = Field(default=None, max_length=256)
    proxy_url: str | None = Field(default=None, max_length=1024)
    config: dict[str, Any] = Field(default_factory=dict)


class UpdateCliAccountPayload(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=120)
    enabled: bool | None = None
    position: int | None = Field(default=None, ge=0, le=1000)
    proxy_url: str | None = Field(default=None, max_length=1024)
    clear_proxy: bool = False
    config: dict[str, Any] | None = None


class CompleteCliAccountLoginPayload(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=128)
    code_or_url: str = Field(..., min_length=1, max_length=2048)


class UpdateCliRoutingPayload(BaseModel):
    scope: str = Field(default="global", pattern="^(global|conversation)$")
    conversation_id: str | None = Field(default=None, max_length=128)
    mode: str | None = Field(default=None, max_length=16)
    account_id: str | None = Field(default=None, max_length=64)
    primary_account_id: str | None = Field(default=None, max_length=64)
    clear_primary: bool = False
    weekly_switch_pct: int | None = Field(default=None, ge=10, le=99)
    five_hour_switch_pct: int | None = Field(default=None, ge=10, le=99)
    sticky_by_conversation: bool | None = None
    fallback_to_local: bool | None = None
    stage_media_to_remote: bool | None = None


def _error_json(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


def _require_service(services: Any) -> Any:
    svc = getattr(services, "cli_accounts", None)
    if svc is None:
        return None
    return svc


def register_cli_accounts_routes(
    app: FastAPI,
    services: Any,
    principal_for: Callable[..., AuthenticatedPrincipal],
) -> None:
    """Register `/v1/providers/{provider}/accounts*` routes."""

    @app.get("/v1/providers/{provider}/accounts")
    async def list_cli_accounts(
        provider: str,
        request: Request,
        conversation_id: str | None = Query(default=None),
        model: str | None = Query(default=None),
    ) -> JSONResponse:
        def _run() -> JSONResponse:
            principal = principal_for(request, mutable=False)
            services.security.check_rate_limit(
                principal,
                action="provider.read",
                origin=request.headers.get("origin"),
            )
            svc = _require_service(services)
            if svc is None:
                return _error_json(503, "service_unavailable", "CLI accounts service is unavailable")
            try:
                data = svc.get_overview(
                    user_id=principal.user_id,
                    provider=provider,
                    conversation_id=conversation_id,
                    model=model,
                )
            except ValueError as exc:
                return _error_json(400, "invalid_request", str(exc))
            return JSONResponse(data)

        return await run_in_threadpool(_run)

    @app.post("/v1/providers/{provider}/accounts", status_code=201)
    async def create_cli_account(
        provider: str,
        payload: CreateCliAccountPayload,
        request: Request,
    ) -> JSONResponse:
        def _run() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(
                principal,
                action="provider.write",
                origin=request.headers.get("origin"),
            )
            svc = _require_service(services)
            if svc is None:
                return _error_json(503, "service_unavailable", "CLI accounts service is unavailable")
            try:
                record = svc.create_account(
                    user_id=principal.user_id,
                    provider=provider,
                    label=payload.label,
                    account_kind=payload.account_kind,
                    config=payload.config,
                    proxy_url=payload.proxy_url,
                    enabled=payload.enabled,
                    email=payload.email,
                )
            except ValueError as exc:
                return _error_json(400, "invalid_request", str(exc))
            return JSONResponse(status_code=201, content={"account": record.to_public_dict()})

        return await run_in_threadpool(_run)

    @app.patch("/v1/providers/{provider}/accounts/{account_id}")
    async def update_cli_account(
        provider: str,
        account_id: str,
        payload: UpdateCliAccountPayload,
        request: Request,
    ) -> JSONResponse:
        def _run() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(
                principal,
                action="provider.write",
                origin=request.headers.get("origin"),
            )
            svc = _require_service(services)
            if svc is None:
                return _error_json(503, "service_unavailable", "CLI accounts service is unavailable")
            try:
                record = svc.update_account(
                    user_id=principal.user_id,
                    provider=provider,
                    account_id=account_id,
                    label=payload.label,
                    enabled=payload.enabled,
                    position=payload.position,
                    config=payload.config,
                    proxy_url=payload.proxy_url,
                    clear_proxy=payload.clear_proxy,
                )
            except ApplicationNotFoundError as exc:
                return _error_json(404, "not_found", str(exc))
            except ValueError as exc:
                return _error_json(400, "invalid_request", str(exc))
            return JSONResponse({"account": record.to_public_dict()})

        return await run_in_threadpool(_run)

    @app.delete("/v1/providers/{provider}/accounts/{account_id}", status_code=204)
    async def delete_cli_account(
        provider: str,
        account_id: str,
        request: Request,
        purge_profile_dir: bool = Query(default=False),
    ) -> Response:
        def _run() -> Response:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(
                principal,
                action="provider.write",
                origin=request.headers.get("origin"),
            )
            svc = _require_service(services)
            if svc is None:
                return _error_json(503, "service_unavailable", "CLI accounts service is unavailable")
            try:
                svc.delete_account(
                    user_id=principal.user_id,
                    provider=provider,
                    account_id=account_id,
                    purge_profile_dir=purge_profile_dir,
                )
            except ApplicationNotFoundError as exc:
                return _error_json(404, "not_found", str(exc))
            except ValueError as exc:
                return _error_json(400, "invalid_request", str(exc))
            return Response(status_code=204)

        return await run_in_threadpool(_run)

    @app.post("/v1/providers/{provider}/accounts/{account_id}/test")
    async def test_cli_account(
        provider: str,
        account_id: str,
        request: Request,
    ) -> JSONResponse:
        def _run() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(
                principal,
                action="provider.write",
                origin=request.headers.get("origin"),
            )
            svc = _require_service(services)
            if svc is None:
                return _error_json(503, "service_unavailable", "CLI accounts service is unavailable")
            try:
                data = svc.test_account(
                    user_id=principal.user_id,
                    provider=provider,
                    account_id=account_id,
                )
            except ApplicationNotFoundError as exc:
                return _error_json(404, "not_found", str(exc))
            except ValueError as exc:
                return _error_json(400, "invalid_request", str(exc))
            return JSONResponse(data)

        return await run_in_threadpool(_run)

    @app.post("/v1/providers/{provider}/accounts/{account_id}/login/start")
    async def start_cli_account_login(
        provider: str,
        account_id: str,
        request: Request,
    ) -> JSONResponse:
        def _run() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(
                principal,
                action="provider.write",
                origin=request.headers.get("origin"),
            )
            svc = _require_service(services)
            if svc is None:
                return _error_json(503, "service_unavailable", "CLI accounts service is unavailable")
            try:
                data = svc.start_login(
                    user_id=principal.user_id,
                    provider=provider,
                    account_id=account_id,
                )
            except ApplicationNotFoundError as exc:
                return _error_json(404, "not_found", str(exc))
            except ValueError as exc:
                return _error_json(400, "invalid_request", str(exc))
            except RuntimeError as exc:
                return _error_json(502, "login_start_failed", str(exc))
            return JSONResponse(data)

        return await run_in_threadpool(_run)

    @app.post("/v1/providers/{provider}/accounts/{account_id}/login/complete")
    async def complete_cli_account_login(
        provider: str,
        account_id: str,
        payload: CompleteCliAccountLoginPayload,
        request: Request,
    ) -> JSONResponse:
        def _run() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(
                principal,
                action="provider.write",
                origin=request.headers.get("origin"),
            )
            svc = _require_service(services)
            if svc is None:
                return _error_json(503, "service_unavailable", "CLI accounts service is unavailable")
            try:
                data = svc.complete_login(
                    user_id=principal.user_id,
                    provider=provider,
                    account_id=account_id,
                    session_id=payload.session_id,
                    code_or_url=payload.code_or_url,
                )
            except ApplicationNotFoundError as exc:
                return _error_json(404, "not_found", str(exc))
            except ValueError as exc:
                return _error_json(400, "invalid_request", str(exc))
            except RuntimeError as exc:
                return _error_json(502, "login_complete_failed", str(exc))
            return JSONResponse(data)

        return await run_in_threadpool(_run)

    @app.put("/v1/providers/{provider}/accounts/routing")
    async def update_cli_account_routing(
        provider: str,
        payload: UpdateCliRoutingPayload,
        request: Request,
    ) -> JSONResponse:
        def _run() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(
                principal,
                action="provider.write",
                origin=request.headers.get("origin"),
            )
            svc = _require_service(services)
            if svc is None:
                return _error_json(503, "service_unavailable", "CLI accounts service is unavailable")
            try:
                data = svc.update_routing(
                    user_id=principal.user_id,
                    provider=provider,
                    scope=payload.scope,
                    conversation_id=payload.conversation_id,
                    mode=payload.mode,
                    account_id=payload.account_id,
                    primary_account_id=payload.primary_account_id,
                    clear_primary=payload.clear_primary,
                    weekly_switch_pct=payload.weekly_switch_pct,
                    five_hour_switch_pct=payload.five_hour_switch_pct,
                    sticky_by_conversation=payload.sticky_by_conversation,
                    fallback_to_local=payload.fallback_to_local,
                    stage_media_to_remote=payload.stage_media_to_remote,
                )
            except ApplicationNotFoundError as exc:
                return _error_json(404, "not_found", str(exc))
            except ValueError as exc:
                return _error_json(400, "invalid_request", str(exc))
            return JSONResponse(data)

        return await run_in_threadpool(_run)

    @app.post("/v1/providers/{provider}/accounts/refresh-quotas")
    async def refresh_cli_account_quotas(
        provider: str,
        request: Request,
        conversation_id: str | None = Query(default=None),
    ) -> JSONResponse:
        def _run() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(
                principal,
                action="provider.write",
                origin=request.headers.get("origin"),
            )
            svc = _require_service(services)
            if svc is None:
                return _error_json(503, "service_unavailable", "CLI accounts service is unavailable")
            try:
                data = svc.refresh_all_quotas(
                    user_id=principal.user_id,
                    provider=provider,
                    conversation_id=conversation_id,
                )
            except ValueError as exc:
                return _error_json(400, "invalid_request", str(exc))
            return JSONResponse(data)

        return await run_in_threadpool(_run)


__all__ = ["register_cli_accounts_routes"]
