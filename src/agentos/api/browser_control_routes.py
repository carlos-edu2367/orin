"""REST and WebSocket routes for browser human handoff, blind secret submission, and CDP screencast (R-42, R-43 / Etapas 3.13-3.14)."""
from __future__ import annotations

import asyncio
import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any, Literal

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select

from agentos.api.contracts import ApplicationNotFoundError, ApplicationValidationError
from agentos.api.discord_routes import engine_from_services
from agentos.browser.handoff_store import (
    PostgresBrowserHandoffStore,
    is_human_holding_handoff,
    is_secret_handoff_active,
)
from agentos.settings.keys_web_browser import is_browser_human_handoff_enabled
from agentos.persistence.postgres.schema import conversations

_LOGGER = logging.getLogger(__name__)


class WebSocketAuthError(Exception):
    """Raised by ``principal_for_websocket`` to reject a WebSocket handshake with a deterministic close code."""

    def __init__(self, code: int, reason: str) -> None:
        super().__init__(reason)
        self.code = int(code)
        self.reason = str(reason)


class HandoffRequestPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["help", "secret"] = "help"
    reason: str = Field(..., min_length=1, max_length=2000)
    turn_id: str = ""
    field_label: str | None = Field(default=None, max_length=255)
    field_ref: str | None = Field(default=None, max_length=128)
    snapshot_id: str | None = Field(default=None, max_length=64)


class HandoffActionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str | None = Field(default=None, max_length=64)
    reason: str | None = Field(default=None, max_length=2000)


class HandoffSecretPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str | None = Field(default=None, max_length=64)
    field_ref: str = Field(..., min_length=1, max_length=128)
    snapshot_id: str = Field(..., min_length=1, max_length=64)
    # SecretStr prevents accidental plaintext repr/serialization in logs or tracebacks.
    secret_value: SecretStr = Field(..., min_length=1, max_length=4096)


def _require_owned_conversation(services: Any, user_id: str, conversation_id: str) -> Any:
    """Verify ``conversation_id`` belongs to ``user_id`` and return the SQLAlchemy engine."""
    engine = getattr(services, "engine", None) or engine_from_services(services)
    if engine is None:
        raise ApplicationNotFoundError(conversation_id)
    with engine.connect() as conn:
        row = conn.execute(
            select(conversations.c.conversation_id)
            .where(conversations.c.conversation_id == str(conversation_id))
            .where(conversations.c.user_id == str(user_id))
            .limit(1)
        ).first()
    if row is None:
        raise ApplicationNotFoundError(conversation_id)
    return engine


def _handoff_store_for(services: Any, engine: Any) -> PostgresBrowserHandoffStore:
    existing = getattr(services, "browser_handoff_store", None)
    if isinstance(existing, PostgresBrowserHandoffStore):
        return existing
    cipher = getattr(services, "provider_cipher", None)
    return PostgresBrowserHandoffStore(engine, cipher=cipher)


def _forward_secret_to_worker(
    *,
    worker_control_port: int,
    control_token: str,
    request_id: str | None,
    field_ref: str,
    snapshot_id: str,
    secret_value: str,
    timeout: float = 10.0,
) -> tuple[int, dict[str, Any]]:
    """Forward the secret strictly over loopback to the worker's authenticated control endpoint."""
    url = f"http://127.0.0.1:{int(worker_control_port)}/secret"
    body = json.dumps(
        {
            "request_id": request_id,
            "field_ref": field_ref,
            "snapshot_id": snapshot_id,
            "secret_value": secret_value,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Orin-Control-Token": str(control_token),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - strictly loopback
            raw = resp.read().decode("utf-8", errors="replace")
            return int(resp.status), (json.loads(raw) if raw else {"ok": True})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            data = json.loads(raw) if raw else {"error": "worker_error"}
        except Exception:
            data = {"error": "worker_error"}
        return int(exc.code), data
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning(
            "Failed to forward blind secret to worker loopback port %s: %s",
            worker_control_port,
            type(exc).__name__,
        )
        return 503, {"error": "WORKER_UNAVAILABLE", "message": "Sessão ativa do navegador indisponível no worker."}


def _is_human_handoff_enabled(services: Any) -> bool:
    override = getattr(services, "browser_human_handoff_enabled", None)
    if isinstance(override, bool):
        return override
    return is_browser_human_handoff_enabled(None)


def _disabled_handoff_response() -> JSONResponse:
    return JSONResponse(
        {
            "error": "not_found",
            "message": "Handoff humano no navegador está desabilitado.",
        },
        status_code=404,
    )


def _is_secret_pending(active_request: dict[str, Any] | None) -> bool:
    return is_secret_handoff_active(active_request)


def _is_human_holding(active_request: dict[str, Any] | None, user_id: str) -> bool:
    return is_human_holding_handoff(active_request, user_id=user_id)


class _LoopbackCdpScreencastBridge:
    """Async bridge over a local Chromium CDP page WebSocket for screencast & input dispatch."""

    def __init__(self, cdp_port: int) -> None:
        self._cdp_port = int(cdp_port)
        self._ws: Any = None
        self._cmd_id = 0
        self._started = False

    async def connect(self) -> bool:
        ws_url = await run_in_threadpool(self._discover_page_ws_url)
        if not ws_url:
            return False
        try:
            import websockets

            self._ws = await websockets.connect(ws_url, open_timeout=4.0, close_timeout=2.0)
            return True
        except Exception:
            self._ws = None
            return False

    def _discover_page_ws_url(self) -> str | None:
        if self._cdp_port <= 0:
            return None
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self._cdp_port}/json", timeout=2.0) as resp:  # noqa: S310
                entries = json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception:
            return None
        if not isinstance(entries, list):
            return None
        for entry in entries:
            if isinstance(entry, dict) and str(entry.get("type") or "").lower() == "page":
                url = str(entry.get("webSocketDebuggerUrl") or "").strip()
                if url:
                    return url
        return None

    async def send_cdp(self, method: str, params: dict[str, Any] | None = None) -> None:
        if self._ws is None:
            return
        self._cmd_id += 1
        await self._ws.send(json.dumps({"id": self._cmd_id, "method": method, "params": params or {}}))

    async def start_screencast(self) -> None:
        if self._ws is None or self._started:
            return
        self._started = True
        await self.send_cdp(
            "Page.startScreencast",
            {"format": "jpeg", "quality": 65, "maxWidth": 1280, "maxHeight": 800, "everyNthFrame": 1},
        )

    async def stop_screencast(self) -> None:
        if self._ws is None or not self._started:
            return
        self._started = False
        await self.send_cdp("Page.stopScreencast", {})

    async def next_frame(self, *, timeout: float = 0.25) -> dict[str, Any] | None:
        if self._ws is None:
            await asyncio.sleep(timeout)
            return None
        try:
            raw = await asyncio.wait_for(self._ws.recv(), timeout=timeout)
        except asyncio.TimeoutError:
            return None
        msg = json.loads(raw)
        if msg.get("method") == "Page.screencastFrame":
            params = msg.get("params") or {}
            session_id = params.get("sessionId")
            if session_id is not None:
                await self.send_cdp("Page.screencastFrameAck", {"sessionId": session_id})
            return {
                "type": "frame",
                "data": str(params.get("data") or ""),
                "metadata": params.get("metadata") or {},
            }
        return None

    async def dispatch_input(self, event: dict[str, Any]) -> None:
        kind = str(event.get("type") or "")
        if kind == "mouse":
            await self.send_cdp(
                "Input.dispatchMouseEvent",
                {
                    "type": str(event.get("eventType") or "mousePressed"),
                    "x": float(event.get("x") or 0),
                    "y": float(event.get("y") or 0),
                    "button": str(event.get("button") or "left"),
                    "clickCount": int(event.get("clickCount") or 1),
                },
            )
        elif kind == "key":
            await self.send_cdp(
                "Input.dispatchKeyEvent",
                {
                    "type": str(event.get("eventType") or "keyDown"),
                    "key": str(event.get("key") or ""),
                    "text": str(event.get("text") or ""),
                },
            )

    async def close(self) -> None:
        if self._ws is not None:
            try:
                await self.stop_screencast()
            except Exception:
                pass
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None


def register_browser_control_routes(
    app: FastAPI,
    services: Any,
    principal_for: Callable[..., Any],
    principal_for_websocket: Callable[..., Any] | None = None,
) -> None:
    """Register the 6 browser handoff REST routes (OWNED) + authenticated screencast WebSocket."""

    @app.get("/v1/conversations/{conversation_id}/browser/control")
    async def get_browser_control(conversation_id: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            if not _is_human_handoff_enabled(services):
                return _disabled_handoff_response()
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="conversation.read",
                resource_id=conversation_id,
                purpose="browser.control.read",
            )
            engine = _require_owned_conversation(services, principal.user_id, conversation_id)
            store = _handoff_store_for(services, engine)
            active = store.get_active_request(conversation_id, user_id=principal.user_id)
            cdp = store.get_cdp_session(conversation_id, user_id=principal.user_id, decrypt_token=False)
            session_summary = None
            if cdp is not None:
                session_summary = {
                    "conversation_id": cdp["conversation_id"],
                    "status": cdp["status"],
                    "latest_snapshot_id": cdp.get("latest_snapshot_id"),
                    "updated_at": cdp.get("updated_at"),
                }
            return JSONResponse(
                {
                    "conversation_id": conversation_id,
                    "holder": "human" if _is_human_holding(active, principal.user_id) else "agent",
                    "active_request": active,
                    "session": session_summary,
                }
            )

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/browser/control/request")
    async def request_browser_control(
        conversation_id: str,
        payload: HandoffRequestPayload,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            if not _is_human_handoff_enabled(services):
                return _disabled_handoff_response()
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="conversation.send",
                resource_id=conversation_id,
                purpose="browser.control.request",
            )
            engine = _require_owned_conversation(services, principal.user_id, conversation_id)
            store = _handoff_store_for(services, engine)
            created = store.create_request(
                conversation_id=conversation_id,
                turn_id=payload.turn_id,
                user_id=principal.user_id,
                kind=payload.kind,
                source="manual",
                reason=payload.reason,
                field_label=payload.field_label,
                field_ref=payload.field_ref,
                snapshot_id=payload.snapshot_id,
            )
            return JSONResponse({"request": created}, status_code=201)

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/browser/control/take")
    async def take_browser_control(
        conversation_id: str,
        request: Request,
        payload: HandoffActionPayload | None = None,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            if not _is_human_handoff_enabled(services):
                return _disabled_handoff_response()
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="conversation.send",
                resource_id=conversation_id,
                purpose="browser.control.take",
            )
            engine = _require_owned_conversation(services, principal.user_id, conversation_id)
            store = _handoff_store_for(services, engine)
            updated = store.take_control(
                conversation_id,
                principal.user_id,
                request_id=payload.request_id if payload else None,
                reason=(payload.reason if payload and payload.reason else "Controle manual assumido pelo usuário."),
            )
            if updated and str(updated.get("kind") or "").strip().lower() == "secret":
                return JSONResponse(
                    {
                        "ok": False,
                        "holder": "agent",
                        "error": "CANNOT_TAKE_SECRET_HANDOFF",
                        "message": "Não é possível assumir controle manual durante uma solicitação de segredo.",
                        "request": updated,
                    },
                    status_code=409,
                )
            holder = "human" if _is_human_holding(updated, principal.user_id) else "agent"
            return JSONResponse({"holder": holder, "request": updated})

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/browser/control/release")
    async def release_browser_control(
        conversation_id: str,
        request: Request,
        payload: HandoffActionPayload | None = None,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            if not _is_human_handoff_enabled(services):
                return _disabled_handoff_response()
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="conversation.send",
                resource_id=conversation_id,
                purpose="browser.control.release",
            )
            engine = _require_owned_conversation(services, principal.user_id, conversation_id)
            store = _handoff_store_for(services, engine)
            updated = store.release_control(
                conversation_id,
                principal.user_id,
                request_id=payload.request_id if payload else None,
            )
            return JSONResponse({"holder": "agent", "request": updated})

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/browser/control/cancel")
    async def cancel_browser_control(
        conversation_id: str,
        request: Request,
        payload: HandoffActionPayload | None = None,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            if not _is_human_handoff_enabled(services):
                return _disabled_handoff_response()
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="conversation.send",
                resource_id=conversation_id,
                purpose="browser.control.cancel",
            )
            engine = _require_owned_conversation(services, principal.user_id, conversation_id)
            store = _handoff_store_for(services, engine)
            updated = store.cancel_request(
                conversation_id,
                principal.user_id,
                request_id=payload.request_id if payload else None,
            )
            return JSONResponse({"holder": "agent", "request": updated})

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/browser/control/secret")
    async def submit_browser_secret(
        conversation_id: str,
        payload: HandoffSecretPayload,
        request: Request,
    ) -> JSONResponse:
        request.state.redact_body = True

        def _sync() -> JSONResponse:
            if not _is_human_handoff_enabled(services):
                return _disabled_handoff_response()
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="conversation.send",
                resource_id=conversation_id,
                purpose="browser.control.secret",
            )
            engine = _require_owned_conversation(services, principal.user_id, conversation_id)
            store = _handoff_store_for(services, engine)
            session = store.get_cdp_session(conversation_id, user_id=principal.user_id, decrypt_token=True)
            if session is None or str(session.get("status") or "") != "active":
                raise ApplicationValidationError("Nenhuma sessão ativa do navegador encontrada para esta conversa.")
            worker_port = int(session.get("worker_control_port") or 0)
            control_token = str(session.get("control_token") or "")
            if worker_port <= 0 or not control_token:
                raise ApplicationValidationError("Canal seguro do worker indisponível para esta conversa.")
            secret_raw = payload.secret_value.get_secret_value()
            # B-08: require an active, pending kind="secret" handoff belonging to this exact
            # conversation + profile (and matching request_id/field_ref/snapshot_id) and claim it
            # atomically so it is strictly single-use.
            claimed = store.claim_pending_secret_request(
                conversation_id,
                principal.user_id,
                request_id=payload.request_id,
                field_ref=payload.field_ref,
                snapshot_id=payload.snapshot_id,
            )
            if claimed is None:
                existing = (
                    store.get_request(payload.request_id, user_id=principal.user_id)
                    if payload.request_id
                    else None
                )
                actual_status = str((existing or {}).get("status") or "")
                return JSONResponse(
                    {
                        "ok": False,
                        "error": "NO_PENDING_SECRET_HANDOFF",
                        **({"status": actual_status} if actual_status else {}),
                        "message": "Não há solicitação pendente de preenchimento de segredo compatível para esta conversa.",
                    },
                    status_code=409,
                )
            claimed_request_id = str(claimed["request_id"])
            # R4-B04: re-check right before invoking the worker so a turn closed in the race
            # never triggers CDP injection.
            current_before_cdp = store.get_request(claimed_request_id, user_id=principal.user_id)
            if current_before_cdp is None or str(current_before_cdp.get("status") or "") != "submitting":
                actual_status = str((current_before_cdp or {}).get("status") or "cancelled")
                return JSONResponse(
                    {
                        "ok": False,
                        "error": "HANDOFF_CLOSED_DURING_SUBMIT",
                        "status": actual_status,
                        "message": "A solicitação foi encerrada antes do preenchimento no navegador.",
                        "request": current_before_cdp,
                    },
                    status_code=409,
                )
            status_code, worker_resp = _forward_secret_to_worker(
                worker_control_port=worker_port,
                control_token=control_token,
                request_id=claimed_request_id,
                field_ref=payload.field_ref,
                snapshot_id=payload.snapshot_id,
                secret_value=secret_raw,
            )
            if status_code != 200:
                safe_error_code = str(worker_resp.get("error") or "SECRET_FILL_FAILED")[:64]
                if safe_error_code == "HANDOFF_CLOSED_DURING_SUBMIT":
                    latest = store.get_request(claimed_request_id, user_id=principal.user_id)
                    actual_status = str((latest or {}).get("status") or worker_resp.get("status") or "cancelled")
                    return JSONResponse(
                        {
                            "ok": False,
                            "error": "HANDOFF_CLOSED_DURING_SUBMIT",
                            "status": actual_status,
                            "message": "A solicitação foi encerrada antes da conclusão do preenchimento.",
                            "request": latest,
                        },
                        status_code=409,
                    )
                try:
                    store.cancel_request(
                        conversation_id,
                        principal.user_id,
                        request_id=claimed_request_id,
                    )
                except Exception:
                    pass
                safe_messages = {
                    "SNAPSHOT_STALE": "O estado da página mudou desde o último snapshot. Solicite um novo preenchimento.",
                    "REF_NOT_FOUND": "O campo solicitado não foi encontrado na página atual.",
                    "FIELD_NOT_EDITABLE": "O campo selecionado não está editável no navegador.",
                    "CDP_ERROR": "Falha ao comunicar com o navegador para preencher o campo.",
                    "SECRET_FILL_FAILED": "Falha ao preencher o segredo no navegador.",
                }
                safe_msg = safe_messages.get(safe_error_code, "Falha ao preencher o segredo no navegador.")
                if secret_raw:
                    safe_msg = safe_msg.replace(secret_raw, "[REDACTED]")
                return JSONResponse(
                    {
                        "ok": False,
                        "error": safe_error_code,
                        "message": safe_msg,
                    },
                    status_code=status_code,
                )
            # R4-B04: only respond HTTP 200 when the conditional submitting -> completed UPDATE
            # affected 1 row; if the turn closed concurrently, return HTTP 409 with the real status.
            transitioned, updated = store.complete_secret_request(
                conversation_id,
                principal.user_id,
                request_id=claimed_request_id,
                secret_ending=worker_resp.get("secret_ending"),
            )
            if not transitioned or updated is None or str(updated.get("status") or "") != "completed":
                actual_status = str((updated or {}).get("status") or "cancelled")
                return JSONResponse(
                    {
                        "ok": False,
                        "error": "HANDOFF_CLOSED_DURING_SUBMIT",
                        "status": actual_status,
                        "message": "A solicitação foi encerrada antes da conclusão do preenchimento.",
                        "request": updated,
                    },
                    status_code=409,
                )
            return JSONResponse(
                {
                    "ok": True,
                    "status": "completed",
                    "secret_ending": worker_resp.get("secret_ending"),
                    "request": updated,
                }
            )

        return await run_in_threadpool(_sync)

    @app.websocket("/v1/conversations/{conversation_id}/browser/screen")
    async def browser_screen_websocket(websocket: WebSocket, conversation_id: str) -> None:
        if not await run_in_threadpool(_is_human_handoff_enabled, services):
            await websocket.close(code=4404, reason="not found")
            return
        if principal_for_websocket is None:
            await websocket.close(code=4401, reason="websocket authentication unavailable")
            return
        def _call_ws_auth():
            try:
                return principal_for_websocket(websocket, expected_purpose="ws.browser")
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
                        action="browser.screen",
                        resource_id=conversation_id,
                        purpose="ws.browser",
                    )
                )
            except Exception:
                await websocket.close(code=4403, reason="forbidden")
                return

        try:
            engine = await run_in_threadpool(
                _require_owned_conversation, services, principal.user_id, conversation_id
            )
        except ApplicationNotFoundError:
            await websocket.close(code=4404, reason="conversation not found")
            return
        except Exception:
            await websocket.close(code=4403, reason="forbidden")
            return

        await websocket.accept(subprotocol=chosen_subprotocol)
        store = _handoff_store_for(services, engine)
        bridge: Any = None
        factory = getattr(services, "cdp_screencast_factory", None)
        session = await run_in_threadpool(
            lambda: store.get_cdp_session(conversation_id, user_id=principal.user_id, decrypt_token=False)
        )
        if callable(factory):
            bridge = factory(conversation_id=conversation_id, user_id=principal.user_id, session=session)
            if hasattr(bridge, "connect"):
                await bridge.connect()
        elif session is not None and str(session.get("status") or "") == "active":
            candidate = _LoopbackCdpScreencastBridge(int(session.get("cdp_port") or 0))
            if await candidate.connect():
                bridge = candidate

        paused_sent = False

        async def _sync_screencast_state() -> dict[str, Any] | None:
            nonlocal paused_sent
            active = await run_in_threadpool(
                lambda: store.get_active_request(conversation_id, user_id=principal.user_id)
            )
            if _is_secret_pending(active):
                if bridge is not None:
                    await bridge.stop_screencast()
                if not paused_sent:
                    paused_sent = True
                    await websocket.send_json(
                        {"type": "screencast_paused", "reason": "secret_entry"}
                    )
            else:
                if paused_sent:
                    paused_sent = False
                    await websocket.send_json({"type": "screencast_resumed"})
                if bridge is not None:
                    await bridge.start_screencast()
            return active

        try:
            active_now = await _sync_screencast_state()
            await websocket.send_json(
                {
                    "type": "control_state",
                    "holder": "human" if _is_human_holding(active_now, principal.user_id) else "agent",
                    "secret_paused": _is_secret_pending(active_now),
                    "has_session": bridge is not None,
                }
            )
            while True:
                active_now = await _sync_screencast_state()
                recv_task = asyncio.create_task(websocket.receive_text())
                frame_task = (
                    asyncio.create_task(bridge.next_frame(timeout=0.1))
                    if (bridge is not None and not _is_secret_pending(active_now))
                    else asyncio.create_task(asyncio.sleep(0.1))
                )
                done, pending = await asyncio.wait(
                    {recv_task, frame_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                    try:
                        await task
                    except (asyncio.CancelledError, Exception):
                        pass

                if recv_task in done:
                    raw_msg = recv_task.result()
                    try:
                        msg = json.loads(raw_msg)
                    except Exception:
                        await websocket.send_json({"type": "error", "code": "INVALID_JSON"})
                        continue
                    msg_type = str(msg.get("type") or "")
                    if msg_type == "ping":
                        await websocket.send_json({"type": "pong"})
                    elif msg_type == "sync":
                        active_now = await _sync_screencast_state()
                        await websocket.send_json(
                            {
                                "type": "control_state",
                                "holder": "human" if _is_human_holding(active_now, principal.user_id) else "agent",
                                "secret_paused": _is_secret_pending(active_now),
                                "has_session": bridge is not None,
                            }
                        )
                    elif msg_type in {"mouse", "key"}:
                        fresh = await run_in_threadpool(
                            lambda: store.get_active_request(conversation_id, user_id=principal.user_id)
                        )
                        if not _is_human_holding(fresh, principal.user_id):
                            await websocket.send_json(
                                {"type": "input_rejected", "reason": "human_control_required"}
                            )
                        elif bridge is not None:
                            await bridge.dispatch_input(msg)
                            await websocket.send_json({"type": "input_accepted", "kind": msg_type})
                elif frame_task in done:
                    frame = frame_task.result()
                    if isinstance(frame, dict) and frame.get("type") == "frame":
                        if not _is_secret_pending(active_now):
                            await websocket.send_json(frame)
        except WebSocketDisconnect:
            pass
        finally:
            if bridge is not None and hasattr(bridge, "close"):
                try:
                    await bridge.close()
                except Exception:
                    pass


__all__ = ["WebSocketAuthError", "register_browser_control_routes"]
