"""Desktop-only Remote Access routes (Cloudflare Quick Tunnel, LAN/Wi-Fi, Custom URL).

Security invariants:
- Blocked in Server mode via ``open_in_desktop_app`` capability (404 capability_unavailable).
- Blocked on the remote boundary itself (``scope['orin_remote_boundary']`` or non-loopback client):
  remote/mobile clients can NEVER alter tunnel settings, passwords, or generate new pairing codes.
"""
from __future__ import annotations

from typing import Callable, Literal

from fastapi import Depends, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from agentos.accounts.errors import DeviceNotFound
from agentos.remote_access import RemoteAccessError

from .security import AuthenticatedPrincipal, AuthorizationError

_NO_STORE = {"Cache-Control": "no-store"}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class RemotePasswordRequest(_Model):
    password: str = Field(min_length=1, max_length=256)
    username: str | None = Field(default=None, min_length=1, max_length=64)


class RemoteStartRequest(_Model):
    mode: Literal["cloudflare", "lan", "custom"] | None = None
    custom_url: str | None = Field(default=None, max_length=512)
    lan_port: int | None = Field(default=None, ge=1024, le=65535)
    password: str | None = Field(default=None, max_length=256)
    username: str | None = Field(default=None, min_length=1, max_length=64)


class RemotePairingCodeRequest(_Model):
    scopes: list[str] | None = Field(default=None, max_length=16)


def _error_json(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message}},
        status_code=status_code,
        headers=_NO_STORE,
    )


def register_remote_access_routes(
    app: FastAPI,
    services,
    principal_for: Callable[..., AuthenticatedPrincipal],
    is_remote_boundary: Callable[[Request], bool],
) -> None:
    def _require_desktop_cap() -> None:
        services.capabilities.require("open_in_desktop_app")

    desktop_dep = [Depends(_require_desktop_cap)]

    def _require_local_desktop(request: Request, *, mutable: bool, purpose: str):
        services.capabilities.require("open_in_desktop_app")
        if is_remote_boundary(request):
            raise AuthorizationError("remote access management is only available locally on the desktop")
        principal = principal_for(request, mutable=mutable)
        services.security.authorize(
            principal,
            action="installation.configure" if mutable else "installation.inspect",
            resource_id=None,
            purpose=purpose,
        )
        manager = getattr(services, "remote_access", None)
        if manager is None:
            raise RemoteAccessError(
                "O gerenciador de acesso remoto não está disponível nesta instância.",
                code="remote_access_unavailable",
            )
        return manager

    @app.get("/v1/remote-access/status", dependencies=desktop_dep)
    async def remote_access_status(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            try:
                manager = _require_local_desktop(request, mutable=False, purpose="remote_access.status")
                return JSONResponse(manager.status(), headers=_NO_STORE)
            except RemoteAccessError as exc:
                return _error_json(503, exc.code, exc.message)

        return await run_in_threadpool(_sync)

    @app.post("/v1/remote-access/password", dependencies=desktop_dep)
    async def remote_access_set_password(payload: RemotePasswordRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            try:
                manager = _require_local_desktop(request, mutable=True, purpose="remote_access.password")
                return JSONResponse(
                    manager.configure_password(payload.password, username=payload.username),
                    headers=_NO_STORE,
                )
            except RemoteAccessError as exc:
                status = 400 if exc.code in {"weak_password", "invalid_username"} else 409
                return _error_json(status, exc.code, exc.message)

        return await run_in_threadpool(_sync)

    @app.post("/v1/remote-access/start", dependencies=desktop_dep)
    async def remote_access_start(request: Request, payload: RemoteStartRequest | None = None) -> JSONResponse:
        def _sync() -> JSONResponse:
            try:
                manager = _require_local_desktop(request, mutable=True, purpose="remote_access.start")
                data = payload or RemoteStartRequest()
                return JSONResponse(
                    manager.start(
                        mode=data.mode,
                        custom_url=data.custom_url,
                        lan_port=data.lan_port,
                        password=data.password,
                        username=data.username,
                    ),
                    headers=_NO_STORE,
                )
            except RemoteAccessError as exc:
                status = 400 if exc.code in {
                    "weak_password",
                    "invalid_username",
                    "remote_password_required",
                    "invalid_remote_mode",
                    "invalid_remote_port",
                    "custom_url_required",
                    "custom_url_must_be_https",
                    "invalid_custom_url",
                } else 503
                return _error_json(status, exc.code, exc.message)

        return await run_in_threadpool(_sync)

    @app.post("/v1/remote-access/stop", dependencies=desktop_dep)
    async def remote_access_stop(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            try:
                manager = _require_local_desktop(request, mutable=True, purpose="remote_access.stop")
                return JSONResponse(manager.stop(), headers=_NO_STORE)
            except RemoteAccessError as exc:
                return _error_json(503, exc.code, exc.message)

        return await run_in_threadpool(_sync)

    @app.post("/v1/remote-access/pairing-code", status_code=201, dependencies=desktop_dep)
    async def remote_access_pairing_code(
        request: Request,
        payload: RemotePairingCodeRequest | None = None,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            try:
                manager = _require_local_desktop(request, mutable=True, purpose="remote_access.pairing_code")
                issued = manager.create_pairing_code(
                    scopes=payload.scopes if payload is not None else None,
                )
                return JSONResponse(issued, status_code=201, headers=_NO_STORE)
            except RemoteAccessError as exc:
                status = 409 if exc.code == "remote_access_not_running" else 400
                return _error_json(status, exc.code, exc.message)

        return await run_in_threadpool(_sync)

    @app.get("/v1/remote-access/devices", dependencies=desktop_dep)
    async def remote_access_list_devices(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            try:
                manager = _require_local_desktop(request, mutable=False, purpose="remote_access.devices.list")
                return JSONResponse({"items": manager.list_devices()}, headers=_NO_STORE)
            except RemoteAccessError as exc:
                return _error_json(503, exc.code, exc.message)

        return await run_in_threadpool(_sync)

    @app.delete("/v1/remote-access/devices/{device_id}", status_code=204, dependencies=desktop_dep)
    async def remote_access_revoke_device(device_id: str, request: Request) -> Response:
        def _sync() -> None:
            manager = _require_local_desktop(request, mutable=True, purpose="remote_access.devices.revoke")
            if not manager.revoke_device(device_id):
                raise DeviceNotFound(device_id)

        await run_in_threadpool(_sync)
        return Response(status_code=204)


__all__ = ["register_remote_access_routes"]
