"""Desktop-only Orin PC routes (status, lifecycle, settings, context, and VNC WebSocket bridge).

Security invariants:
- Action routes require ``open_in_desktop_app`` capability (404 ``capability_unavailable`` in server mode).
- ``GET /v1/orin-pc`` returns ``available=false`` with ``unavailable_reason`` (``server_mode`` or ``not_windows``)
  when ``services.orin_pc`` is unavailable.
- All HTTP and WebSocket routes are rejected on the remote boundary (``is_remote_boundary``).
- All mutable HTTP routes (POST/PATCH) enforce CSRF via ``require_orin_pc_csrf`` (``X-Orin-Request: 1`` plus
  matching ``Origin`` and ``Sec-Fetch-Site`` in ``{same-origin, none}`` when present).
- ``WS /v1/orin-pc/screen`` requires a single-use stream ticket with purpose ``ws.orin_pc``. Auth/origin/remote
  failures close before ``accept()``; authenticated state rejections (4404/4409/4429) ``accept()`` first and then
  ``close(code, reason)`` so browsers observe the exact close code.
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Callable, Literal
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from agentos.orin_pc.models import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    OrinPcError,
    PcUnavailableReason,
    unavailable_status,
)

from .browser_control_routes import WebSocketAuthError
from .security import AuthenticatedPrincipal, AuthorizationError

logger = logging.getLogger(__name__)

_NO_STORE = {"Cache-Control": "no-store"}
_VNC_READ_CHUNK = 65536
_ALLOWED_FETCH_SITES = frozenset({"same-origin", "none"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _parse_host_port(host_header: str, *, default_port: int) -> tuple[str, int] | None:
    raw = host_header.strip()
    if not raw or any(ch.isspace() for ch in raw) or "/" in raw or "@" in raw:
        return None
    try:
        parsed = urlsplit(f"http://{raw}")
    except ValueError:
        return None
    if not parsed.hostname:
        return None
    try:
        port = parsed.port if parsed.port is not None else default_port
    except ValueError:
        return None
    return parsed.hostname.lower(), port


def require_orin_pc_csrf(request: Request) -> None:
    """Enforce CSRF and DNS-rebinding protection on mutable ``/v1/orin-pc/*`` routes (M9 / B7).

    Requires:
    - Header ``X-Orin-Request: 1``
    - ``Host`` hostname in ``{127.0.0.1, localhost, [::1]}`` (any port)
    - When ``Sec-Fetch-Site`` is present: value in ``{same-origin, none}``
    - When ``Origin`` is present: valid http(s) origin whose host:port matches the request Host.

    Raises ``OrinPcError("csrf_required", ..., status_code=403)`` on violation.
    """
    marker = (request.headers.get("x-orin-request") or "").strip()
    if marker != "1":
        raise OrinPcError(
            "csrf_required",
            "Requisição bloqueada: cabeçalho X-Orin-Request: 1 obrigatório.",
            status_code=403,
        )

    req_scheme = (request.url.scheme or "http").lower()
    req_default_port = 443 if req_scheme == "https" else 80
    raw_host = (request.headers.get("host") or request.url.netloc or "").strip()
    host_pair = _parse_host_port(raw_host, default_port=req_default_port)
    if host_pair is None or host_pair[0] not in _LOOPBACK_HOSTS:
        raise OrinPcError(
            "csrf_required",
            "Requisição bloqueada: Host inválido para operação local do Orin PC.",
            status_code=403,
        )

    sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip()
    if sec_fetch_site and sec_fetch_site.lower() not in _ALLOWED_FETCH_SITES:
        raise OrinPcError(
            "csrf_required",
            "Requisição bloqueada pela verificação de Sec-Fetch-Site.",
            status_code=403,
        )

    origin = (request.headers.get("origin") or "").strip()
    if origin:
        if origin.lower() == "null":
            raise OrinPcError(
                "csrf_required",
                "Requisição bloqueada: Origin nulo não é permitido.",
                status_code=403,
            )
        try:
            parsed = urlsplit(origin)
        except ValueError:
            raise OrinPcError(
                "csrf_required",
                "Requisição bloqueada: cabeçalho Origin inválido.",
                status_code=403,
            ) from None
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.hostname
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise OrinPcError(
                "csrf_required",
                "Requisição bloqueada: cabeçalho Origin inválido.",
                status_code=403,
            )
        origin_default_port = 443 if parsed.scheme.lower() == "https" else 80
        try:
            origin_port = parsed.port if parsed.port is not None else origin_default_port
        except ValueError:
            raise OrinPcError(
                "csrf_required",
                "Requisição bloqueada: porta inválida no cabeçalho Origin.",
                status_code=403,
            ) from None
        origin_pair = (parsed.hostname.lower(), origin_port)

        if origin_pair != host_pair:
            raise OrinPcError(
                "csrf_required",
                "Requisição bloqueada: Origin não corresponde ao host.",
                status_code=403,
            )


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class OrinPcInstallRequest(_Model):
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)


class OrinPcPasswordRequest(_Model):
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)


class OrinPcSettingsPatchRequest(_Model):
    resolution: Literal["fit", "1280x720", "1600x900", "1920x1080"] | None = None
    context_sharing: bool | None = None
    keep_running_on_exit: bool | None = None
    allow_mirrored_networking: bool | None = None


class OrinPcUninstallRequest(_Model):
    confirm: str = Field(min_length=1, max_length=128)
    remove_unrecognized: bool = False


def _error_json(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message}},
        status_code=status_code,
        headers=_NO_STORE,
    )


def _read_pipe_chunk(stream: Any, size: int = _VNC_READ_CHUNK) -> bytes:
    """Read available bytes from a process stdout pipe without blocking until ``size`` is full."""
    if stream is None:
        return b""
    read1 = getattr(stream, "read1", None)
    if callable(read1):
        try:
            data = read1(size)
            return data if isinstance(data, (bytes, bytearray)) else b""
        except (OSError, ValueError):
            return b""
    fileno = getattr(stream, "fileno", None)
    if callable(fileno):
        try:
            fd = fileno()
            if isinstance(fd, int) and fd >= 0:
                return os.read(fd, size)
        except (OSError, ValueError):
            pass
    try:
        data = stream.read(size)
        return data if isinstance(data, (bytes, bytearray)) else b""
    except (OSError, ValueError):
        return b""


def _write_pipe_chunk(stream: Any, payload: bytes) -> None:
    if stream is None or not payload:
        return
    stream.write(payload)
    flush = getattr(stream, "flush", None)
    if callable(flush):
        flush()


def _ws_close_code_for_error(exc: OrinPcError) -> tuple[int, str]:
    if exc.code == "not_installed":
        return 4404, "orin pc not installed"
    if exc.code == "too_many_viewers":
        return 4429, "too many viewers"
    if exc.code == "not_running":
        return 4409, "orin pc not running"
    return 4409, exc.code


def register_orin_pc_routes(
    app: FastAPI,
    services: Any,
    principal_for: Callable[..., AuthenticatedPrincipal],
    principal_for_websocket: Callable[..., Any] | None,
    is_remote_boundary: Callable[[Any], bool],
) -> None:
    @app.exception_handler(OrinPcError)
    async def _orin_pc_error_handler(_request: Request, exc: OrinPcError) -> JSONResponse:
        return _error_json(exc.status_code, exc.code, exc.message)

    def _require_desktop_cap() -> None:
        services.capabilities.require("open_in_desktop_app")

    desktop_dep = [Depends(_require_desktop_cap)]

    def _authorize_local(request: Request, *, mutable: bool, purpose: str) -> AuthenticatedPrincipal:
        if is_remote_boundary(request):
            raise AuthorizationError("Orin PC is only available locally on the desktop")
        if mutable:
            require_orin_pc_csrf(request)
        principal = principal_for(request, mutable=mutable)
        services.security.authorize(
            principal,
            action="installation.configure" if mutable else "installation.inspect",
            resource_id=None,
            purpose=purpose,
        )
        return principal

    def _require_manager(request: Request, *, mutable: bool, purpose: str):
        services.capabilities.require("open_in_desktop_app")
        _authorize_local(request, mutable=mutable, purpose=purpose)
        manager = getattr(services, "orin_pc", None)
        if manager is None:
            raise OrinPcError(
                "orin_pc_unavailable",
                "O Orin PC não está disponível nesta plataforma.",
                status_code=409,
            )
        return manager

    @app.get("/v1/orin-pc")
    async def orin_pc_status(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            if not getattr(services.capabilities, "open_in_desktop_app", False):
                principal = principal_for(request, mutable=False)
                services.security.authorize(
                    principal,
                    action="installation.inspect",
                    resource_id=None,
                    purpose="orin_pc.status",
                )
                return JSONResponse(unavailable_status(PcUnavailableReason.SERVER_MODE), headers=_NO_STORE)
            _authorize_local(request, mutable=False, purpose="orin_pc.status")
            manager = getattr(services, "orin_pc", None)
            if manager is None:
                return JSONResponse(unavailable_status(PcUnavailableReason.NOT_WINDOWS), headers=_NO_STORE)
            try:
                return JSONResponse(manager.status(), headers=_NO_STORE)
            except OrinPcError as exc:
                return _error_json(exc.status_code, exc.code, exc.message)

        return await run_in_threadpool(_sync)

    @app.post("/v1/orin-pc/install", status_code=202, dependencies=desktop_dep)
    async def orin_pc_install(payload: OrinPcInstallRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            try:
                manager = _require_manager(request, mutable=True, purpose="orin_pc.install")
                return JSONResponse(manager.install(payload.password), status_code=202, headers=_NO_STORE)
            except OrinPcError as exc:
                return _error_json(exc.status_code, exc.code, exc.message)

        return await run_in_threadpool(_sync)

    @app.post("/v1/orin-pc/install/cancel", dependencies=desktop_dep)
    async def orin_pc_install_cancel(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            try:
                manager = _require_manager(request, mutable=True, purpose="orin_pc.install_cancel")
                return JSONResponse(manager.cancel_install(), headers=_NO_STORE)
            except OrinPcError as exc:
                return _error_json(exc.status_code, exc.code, exc.message)

        return await run_in_threadpool(_sync)

    @app.post("/v1/orin-pc/start", dependencies=desktop_dep)
    async def orin_pc_start(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            try:
                manager = _require_manager(request, mutable=True, purpose="orin_pc.start")
                return JSONResponse(manager.start(), headers=_NO_STORE)
            except OrinPcError as exc:
                return _error_json(exc.status_code, exc.code, exc.message)

        return await run_in_threadpool(_sync)

    @app.post("/v1/orin-pc/stop", dependencies=desktop_dep)
    async def orin_pc_stop(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            try:
                manager = _require_manager(request, mutable=True, purpose="orin_pc.stop")
                return JSONResponse(manager.stop(), headers=_NO_STORE)
            except OrinPcError as exc:
                return _error_json(exc.status_code, exc.code, exc.message)

        return await run_in_threadpool(_sync)

    @app.post("/v1/orin-pc/restart", dependencies=desktop_dep)
    async def orin_pc_restart(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            try:
                manager = _require_manager(request, mutable=True, purpose="orin_pc.restart")
                return JSONResponse(manager.restart(), headers=_NO_STORE)
            except OrinPcError as exc:
                return _error_json(exc.status_code, exc.code, exc.message)

        return await run_in_threadpool(_sync)

    @app.patch("/v1/orin-pc/settings", dependencies=desktop_dep)
    async def orin_pc_update_settings(payload: OrinPcSettingsPatchRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            try:
                manager = _require_manager(request, mutable=True, purpose="orin_pc.settings")
                return JSONResponse(
                    manager.update_settings(
                        resolution=payload.resolution,
                        context_sharing=payload.context_sharing,
                        keep_running_on_exit=payload.keep_running_on_exit,
                        allow_mirrored_networking=payload.allow_mirrored_networking,
                    ),
                    headers=_NO_STORE,
                )
            except OrinPcError as exc:
                return _error_json(exc.status_code, exc.code, exc.message)

        return await run_in_threadpool(_sync)

    @app.post("/v1/orin-pc/password", status_code=204, dependencies=desktop_dep)
    async def orin_pc_set_password(payload: OrinPcPasswordRequest, request: Request) -> Response:
        def _sync() -> Response:
            try:
                manager = _require_manager(request, mutable=True, purpose="orin_pc.password")
                manager.set_password(payload.password)
                return Response(status_code=204, headers=_NO_STORE)
            except OrinPcError as exc:
                return _error_json(exc.status_code, exc.code, exc.message)

        return await run_in_threadpool(_sync)

    @app.post("/v1/orin-pc/uninstall", dependencies=desktop_dep)
    async def orin_pc_uninstall(payload: OrinPcUninstallRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            try:
                manager = _require_manager(request, mutable=True, purpose="orin_pc.uninstall")
                return JSONResponse(
                    manager.uninstall(payload.confirm, remove_unrecognized=payload.remove_unrecognized),
                    headers=_NO_STORE,
                )
            except OrinPcError as exc:
                return _error_json(exc.status_code, exc.code, exc.message)

        return await run_in_threadpool(_sync)

    @app.get("/v1/orin-pc/context", dependencies=desktop_dep)
    async def orin_pc_context(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            try:
                manager = _require_manager(request, mutable=False, purpose="orin_pc.context")
                return JSONResponse(manager.snapshot(), headers=_NO_STORE)
            except OrinPcError as exc:
                return _error_json(exc.status_code, exc.code, exc.message)

        return await run_in_threadpool(_sync)

    @app.websocket("/v1/orin-pc/screen")
    async def orin_pc_screen_websocket(websocket: WebSocket) -> None:
        # Unauthenticated / boundary / capability rejections happen BEFORE accept() (Contract 1 / A1).
        if not getattr(services.capabilities, "open_in_desktop_app", False):
            await websocket.close(code=4404, reason="capability unavailable")
            return
        if is_remote_boundary(websocket):
            await websocket.close(code=4403, reason="forbidden")
            return
        if principal_for_websocket is None:
            await websocket.close(code=4401, reason="websocket authentication unavailable")
            return

        ticket = (websocket.query_params.get("ticket") or "").strip()
        if not ticket:
            await websocket.close(code=4401, reason="stream ticket required")
            return

        def _call_ws_auth():
            try:
                return principal_for_websocket(websocket, expected_purpose="ws.orin_pc")
            except TypeError:
                return principal_for_websocket(websocket)

        try:
            auth_result = await run_in_threadpool(_call_ws_auth)
        except WebSocketAuthError as exc:
            await websocket.close(code=exc.code, reason=exc.reason)
            return
        except Exception:
            await websocket.close(code=4401, reason="unauthorized")
            return

        if isinstance(auth_result, tuple):
            principal, chosen_subprotocol = auth_result
        else:
            principal, chosen_subprotocol = auth_result, None

        security = getattr(services, "security", None)
        if security is not None and callable(getattr(security, "authorize", None)):
            try:
                await run_in_threadpool(
                    lambda: security.authorize(
                        principal,
                        action="installation.configure",
                        resource_id=None,
                        purpose="ws.orin_pc",
                    )
                )
            except Exception:
                await websocket.close(code=4403, reason="forbidden")
                return

        # Caller is authenticated and authorized: accept the WebSocket handshake BEFORE closing
        # on state errors (4404/4409/4429) so browsers receive the actual WebSocket close frame.
        try:
            await websocket.accept(subprotocol=chosen_subprotocol)
        except Exception:
            return

        manager = getattr(services, "orin_pc", None)
        if manager is None:
            await websocket.close(code=4404, reason="orin pc unavailable")
            return

        try:
            relay = await run_in_threadpool(manager.open_vnc_relay)
        except OrinPcError as exc:
            code, reason = _ws_close_code_for_error(exc)
            await websocket.close(code=code, reason=reason)
            return
        except Exception:
            await websocket.close(code=4409, reason="vnc relay unavailable")
            return

        async def _down() -> None:
            while True:
                chunk = await asyncio.to_thread(_read_pipe_chunk, relay.stdout)
                if not chunk:
                    break
                await websocket.send_bytes(chunk)

        async def _up() -> None:
            while True:
                msg = await websocket.receive()
                if msg.get("type") == "websocket.disconnect":
                    break
                data = msg.get("bytes")
                if data is None and isinstance(msg.get("text"), str):
                    data = msg["text"].encode("utf-8")
                if data:
                    await asyncio.to_thread(_write_pipe_chunk, relay.stdin, data)

        down_task = asyncio.create_task(_down(), name="orin-pc-vnc-down")
        up_task = asyncio.create_task(_up(), name="orin-pc-vnc-up")
        try:
            _, pending = await asyncio.wait(
                {down_task, up_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            # Close the relay first so any blocking pipe read unblocks promptly.
            await run_in_threadpool(relay.close)
            for task in pending:
                task.cancel()
            await asyncio.gather(down_task, up_task, return_exceptions=True)
        except WebSocketDisconnect:
            await run_in_threadpool(relay.close)
            for task in (down_task, up_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(down_task, up_task, return_exceptions=True)
        finally:
            # Always close the relay even under CancelledError so blocking pipe reads
            # in the worker threadpool unblock immediately and never stall loop shutdown.
            try:
                relay.close()
            except Exception:
                pass
            for task in (down_task, up_task):
                if not task.done():
                    task.cancel()
            try:
                await websocket.close()
            except Exception:
                pass


__all__ = ["register_orin_pc_routes", "require_orin_pc_csrf"]
