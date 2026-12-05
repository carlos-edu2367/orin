"""Device pairing, refresh rotation, device management, and Personal Access Token (API Key) routes."""
from __future__ import annotations

from datetime import datetime
from typing import Callable

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from agentos.accounts.errors import AccountError, DeviceNotFound, InvalidCredentials, PatNotFound
from agentos.accounts.session_security import effective_scopes_for

from .security import AuthenticatedPrincipal, AuthenticationError

_NO_STORE = {"Cache-Control": "no-store"}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class PairingCodeRequest(_Model):
    scopes: list[str] | None = Field(default=None, max_length=16)


class PairDeviceRequest(_Model):
    pairing_code: str | None = Field(default=None, min_length=1, max_length=256)
    username: str | None = Field(default=None, min_length=1, max_length=320)
    password: str | None = Field(default=None, min_length=1, max_length=1024)
    device_name: str = Field(min_length=1, max_length=128)
    platform: str = Field(pattern="^(android|ios|desktop|cli)$")
    scopes: list[str] | None = Field(default=None, max_length=16)
    public_key_pem: str | None = Field(default=None, max_length=8192)
    push_token: str | None = Field(default=None, max_length=4096)


class RefreshDeviceRequest(_Model):
    refresh_token: str = Field(min_length=1, max_length=512)


class CreatePatRequest(_Model):
    name: str = Field(min_length=1, max_length=128)
    scopes: list[str] = Field(min_length=1, max_length=16)
    expires_at: datetime | None = None
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


def register_device_routes(
    app: FastAPI,
    services,
    principal_for: Callable[..., AuthenticatedPrincipal],
) -> None:
    def _remote_access_active_for(request: Request | None) -> bool:
        if request is None or not bool(request.scope.get("orin_remote_boundary", False)):
            return False
        manager = getattr(services, "remote_access", None)
        return manager is not None and bool(getattr(manager, "is_running", False)) and services.accounts is not None

    def accounts(request: Request | None = None):
        if _remote_access_active_for(request):
            return services.accounts
        services.capabilities.require("user_admin")
        if services.accounts is None:
            raise RuntimeError("server mode was composed without account services")
        return services.accounts

    def client_ip(request: Request) -> str:
        return request.client.host if request.client is not None else "unknown"

    def server_url_for(request: Request) -> str:
        return str(services.public_origin or request.base_url).strip().rstrip("/")

    @app.post("/v1/auth/devices/pairing-code", status_code=201)
    async def create_pairing_code(
        request: Request,
        payload: PairingCodeRequest | None = None,
    ) -> JSONResponse:
        def _create_pairing_code() -> dict[str, object]:
            bundle = accounts()
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="auth.preferences.write",
                resource_id=principal.user_id,
                purpose="auth.device.pairing_code",
            )
            user = bundle.users.get(principal.user_id)
            if user is None:
                raise AuthenticationError("account no longer exists")
            caller_scopes = effective_scopes_for(principal.scopes)
            issued = bundle.devices.create_pairing_code(
                principal.user_id,
                server_url=server_url_for(request),
                scopes=payload.scopes if payload is not None else None,
                is_admin=(user.is_admin and "admin" in caller_scopes),
                caller_scopes=caller_scopes,
            )
            return issued.public()

        return JSONResponse(await run_in_threadpool(_create_pairing_code), status_code=201, headers=_NO_STORE)

    @app.post("/v1/auth/devices/pair", status_code=201)
    async def pair_device(payload: PairDeviceRequest, request: Request) -> JSONResponse:
        def _pair() -> dict[str, object]:
            bundle = accounts(request)
            ip = client_ip(request)
            clean_username = (payload.username or "").strip()
            guard_key = clean_username if clean_username else f"device_pair:{ip}"
            bundle.guard.check(username=guard_key, ip=ip)

            try:
                if payload.pairing_code:
                    paired = bundle.devices.pair_with_code(
                        payload.pairing_code,
                        device_name=payload.device_name,
                        platform=payload.platform,
                        public_key_pem=payload.public_key_pem,
                        push_token=payload.push_token,
                        ip=ip,
                        users=bundle.users,
                    )
                elif payload.username and payload.password:
                    paired = bundle.devices.pair_with_password(
                        username=payload.username,
                        password=payload.password,
                        device_name=payload.device_name,
                        platform=payload.platform,
                        users=bundle.users,
                        scopes=payload.scopes,
                        public_key_pem=payload.public_key_pem,
                        push_token=payload.push_token,
                        ip=ip,
                    )
                else:
                    raise AccountError("either pairing_code or username and password are required")
            except InvalidCredentials:
                bundle.guard.record(username=guard_key, ip=ip, succeeded=False)
                raise

            bundle.guard.record(username=guard_key, ip=ip, succeeded=True)
            return paired.public()

        return JSONResponse(await run_in_threadpool(_pair), status_code=201, headers=_NO_STORE)

    @app.post("/v1/auth/devices/refresh")
    async def refresh_device(payload: RefreshDeviceRequest, request: Request) -> JSONResponse:
        def _refresh() -> dict[str, object]:
            bundle = accounts(request)
            ip = client_ip(request)
            guard_key = f"device_refresh:{ip}"
            bundle.guard.check(username=guard_key, ip=ip)
            try:
                refreshed = bundle.devices.refresh(
                    payload.refresh_token,
                    ip=ip,
                    users=bundle.users,
                )
            except InvalidCredentials:
                bundle.guard.record(username=guard_key, ip=ip, succeeded=False)
                raise
            bundle.guard.record(username=guard_key, ip=ip, succeeded=True)
            return refreshed.public()

        return JSONResponse(await run_in_threadpool(_refresh), headers=_NO_STORE)

    @app.get("/v1/auth/devices")
    async def list_devices(request: Request) -> JSONResponse:
        def _list_devices() -> dict[str, object]:
            bundle = accounts(request)
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="profile.read",
                resource_id=principal.user_id,
                purpose="auth.devices.list",
            )
            items = [item.public() for item in bundle.devices.list_for_user(principal.user_id)]
            return {"items": items}

        return JSONResponse(await run_in_threadpool(_list_devices), headers=_NO_STORE)

    @app.delete("/v1/auth/devices/{device_id}", status_code=204)
    async def revoke_device(device_id: str, request: Request) -> Response:
        def _revoke_device() -> None:
            bundle = accounts()
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="auth.preferences.write",
                resource_id=device_id,
                purpose="auth.devices.revoke",
            )
            if not bundle.devices.revoke_device(principal.user_id, device_id):
                raise DeviceNotFound(device_id)

        await run_in_threadpool(_revoke_device)
        return Response(status_code=204)

    @app.get("/v1/auth/pats")
    async def list_pats(request: Request) -> JSONResponse:
        def _list_pats() -> dict[str, object]:
            bundle = accounts()
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="profile.read",
                resource_id=principal.user_id,
                purpose="auth.pats.list",
            )
            items = [item.public() for item in bundle.pats.list_for_user(principal.user_id)]
            return {"items": items}

        return JSONResponse(await run_in_threadpool(_list_pats), headers=_NO_STORE)

    @app.post("/v1/auth/pats", status_code=201)
    async def create_pat(payload: CreatePatRequest, request: Request) -> JSONResponse:
        def _create_pat() -> dict[str, object]:
            bundle = accounts()
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="code.pats.create",
                resource_id=principal.user_id,
                purpose="auth.pats.create",
            )
            user = bundle.users.get(principal.user_id)
            if user is None:
                raise AuthenticationError("account no longer exists")
            caller_scopes = effective_scopes_for(principal.scopes)
            created = bundle.pats.create(
                principal.user_id,
                name=payload.name,
                scopes=payload.scopes,
                expires_at=payload.expires_at,
                expires_in_days=payload.expires_in_days,
                is_admin=(user.is_admin and "admin" in caller_scopes),
                caller_scopes=caller_scopes,
            )
            return created.public()

        return JSONResponse(await run_in_threadpool(_create_pat), status_code=201, headers=_NO_STORE)

    @app.delete("/v1/auth/pats/{credential_ref}", status_code=204)
    async def revoke_pat(credential_ref: str, request: Request) -> Response:
        def _revoke_pat() -> None:
            bundle = accounts()
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="code.pats.revoke",
                resource_id=credential_ref,
                purpose="auth.pats.revoke",
            )
            if not bundle.pats.revoke(principal.user_id, credential_ref):
                raise PatNotFound(credential_ref)

        await run_in_threadpool(_revoke_pat)
        return Response(status_code=204)


__all__ = ["register_device_routes"]
