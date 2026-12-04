"""HTTP routes for Instance Shared AI Pool administration and member status."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from agentos.api.contracts import ApplicationNotFoundError, ApplicationValidationError
from agentos.shared_pool.budget import SharedPoolBudgetService
from agentos.shared_pool.store import SharedPoolStore, _UNSET

from .friend_routes import engine_from_services
from .security import AuthenticatedPrincipal

_NO_STORE = {"Cache-Control": "no-store"}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class UpsertSharedPoolProviderRequest(_Model):
    api_key: str | None = Field(default=None, max_length=16384)
    clear_api_key: bool = False
    enabled: bool | None = None
    base_url: str | None = Field(default=None, max_length=512)
    default_fast_model: str | None = Field(default=None, max_length=128)
    default_smart_model: str | None = Field(default=None, max_length=128)
    default_vision_model: str | None = Field(default=None, max_length=128)
    default_stt_model: str | None = Field(default=None, max_length=128)
    default_tts_model: str | None = Field(default=None, max_length=128)
    member_daily_token_limit: int | None = Field(default=None, ge=0, le=100_000_000)
    member_daily_cost_limit_usd: float | None = Field(default=None, ge=0.0, le=10_000.0)


def _resolve_engine(services: Any) -> Any:
    engine = engine_from_services(services)
    if engine is not None:
        return engine
    accounts = getattr(services, "accounts", None)
    users = getattr(accounts, "users", None)
    return getattr(users, "_engine", None)


def register_shared_pool_routes(
    app: FastAPI,
    services: Any,
    principal_for: Callable[..., AuthenticatedPrincipal],
) -> None:
    def _store_and_budget() -> tuple[SharedPoolStore, SharedPoolBudgetService]:
        engine = _resolve_engine(services)
        if engine is None:
            raise RuntimeError("shared pool storage engine is unavailable")
        store = SharedPoolStore(engine)
        budget = SharedPoolBudgetService(engine, store=store)
        return store, budget

    def _admin(request: Request, *, mutable: bool, purpose: str) -> AuthenticatedPrincipal:
        services.capabilities.require("user_admin")
        principal = principal_for(request, mutable=mutable)
        services.security.authorize(
            principal,
            action="admin.shared_pool",
            resource_id=None,
            purpose=purpose,
        )
        return principal

    @app.get("/v1/admin/shared-pool")
    async def get_admin_shared_pool(
        request: Request,
        usage_date: str | None = None,
    ) -> JSONResponse:
        def _sync() -> dict[str, object]:
            _admin(request, mutable=False, purpose="admin.shared_pool.read")
            store, _ = _store_and_budget()
            target_date = (
                str(usage_date).strip()
                if usage_date and str(usage_date).strip()
                else datetime.now(UTC).strftime("%Y-%m-%d")
            )
            providers = [rec.public() for rec in store.list_providers()]
            usage = [row.public() for row in store.list_usage_summary(usage_date=target_date)]
            return {
                "providers": providers,
                "usage_summary": usage,
                "usage_date": target_date,
            }

        return JSONResponse(await run_in_threadpool(_sync), headers=_NO_STORE)

    @app.put("/v1/admin/shared-pool/{provider}")
    async def put_admin_shared_pool_provider(
        provider: str,
        payload: UpsertSharedPoolProviderRequest,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> dict[str, object]:
            principal = _admin(request, mutable=True, purpose="admin.shared_pool.write")
            store, _ = _store_and_budget()
            fields_set = payload.model_fields_set
            try:
                saved = store.upsert_provider(
                    provider,
                    updated_by_user_id=principal.user_id,
                    enabled=payload.enabled if "enabled" in fields_set else None,
                    api_key=payload.api_key if "api_key" in fields_set else None,
                    clear_api_key=bool(payload.clear_api_key),
                    base_url=payload.base_url if "base_url" in fields_set else _UNSET,
                    default_fast_model=(
                        payload.default_fast_model if "default_fast_model" in fields_set else _UNSET
                    ),
                    default_smart_model=(
                        payload.default_smart_model if "default_smart_model" in fields_set else _UNSET
                    ),
                    default_vision_model=(
                        payload.default_vision_model if "default_vision_model" in fields_set else _UNSET
                    ),
                    default_stt_model=(
                        payload.default_stt_model if "default_stt_model" in fields_set else _UNSET
                    ),
                    default_tts_model=(
                        payload.default_tts_model if "default_tts_model" in fields_set else _UNSET
                    ),
                    member_daily_token_limit=(
                        payload.member_daily_token_limit
                        if "member_daily_token_limit" in fields_set
                        else None
                    ),
                    member_daily_cost_limit_usd=(
                        payload.member_daily_cost_limit_usd
                        if "member_daily_cost_limit_usd" in fields_set
                        else None
                    ),
                )
            except ValueError as exc:
                raise ApplicationValidationError(str(exc)) from exc
            return saved.public()

        return JSONResponse(await run_in_threadpool(_sync), headers=_NO_STORE)

    @app.delete("/v1/admin/shared-pool/{provider}", status_code=204)
    async def delete_admin_shared_pool_provider(
        provider: str,
        request: Request,
    ) -> Response:
        def _sync() -> None:
            _admin(request, mutable=True, purpose="admin.shared_pool.delete")
            store, _ = _store_and_budget()
            try:
                deleted = store.delete_provider(provider)
            except ValueError as exc:
                raise ApplicationValidationError(str(exc)) from exc
            if not deleted:
                raise ApplicationNotFoundError(provider)

        await run_in_threadpool(_sync)
        return Response(status_code=204, headers=_NO_STORE)

    @app.get("/v1/shared-pool/status")
    async def get_shared_pool_status(request: Request) -> JSONResponse:
        def _sync() -> dict[str, object]:
            principal = principal_for(request, mutable=False)
            services.security.authorize(
                principal,
                action="profile.read",
                resource_id=principal.user_id,
                purpose="shared_pool.status",
            )
            _, budget = _store_and_budget()
            return budget.member_status(principal.user_id)

        return JSONResponse(await run_in_threadpool(_sync), headers=_NO_STORE)


__all__ = ["register_shared_pool_routes"]
