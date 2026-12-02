"""REST routes for browser human handoff and blind secret submission (R-42 / Etapa 3.13)."""
from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any, Literal

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select

from agentos.api.contracts import ApplicationNotFoundError, ApplicationValidationError
from agentos.api.discord_routes import engine_from_services
from agentos.browser.handoff_store import PostgresBrowserHandoffStore
from agentos.persistence.postgres.schema import conversations

_LOGGER = logging.getLogger(__name__)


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
        # Never include body/secret in logs or error strings.
        _LOGGER.warning("Failed to forward blind secret to worker loopback port %s: %s", worker_control_port, type(exc).__name__)
        return 503, {"error": "WORKER_UNAVAILABLE", "message": "Sessão ativa do navegador indisponível no worker."}


def register_browser_control_routes(
    app: FastAPI,
    services: Any,
    principal_for: Callable[..., Any],
    principal_for_websocket: Callable[..., Any] | None = None,  # noqa: ARG001 - wired in Etapa 3.14
) -> None:
    """Register the 6 browser handoff & blind-secret REST endpoints (all OWNED)."""

    @app.get("/v1/conversations/{conversation_id}/browser/control")
    async def get_browser_control(conversation_id: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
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
                    "holder": "human" if (active and active.get("status") == "human") else "agent",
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
            return JSONResponse({"holder": "human", "request": updated})

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/browser/control/release")
    async def release_browser_control(
        conversation_id: str,
        request: Request,
        payload: HandoffActionPayload | None = None,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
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
        # Mark request state so any logging/audit middleware explicitly skips this body.
        request.state.redact_body = True

        def _sync() -> JSONResponse:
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
            status_code, worker_resp = _forward_secret_to_worker(
                worker_control_port=worker_port,
                control_token=control_token,
                request_id=payload.request_id,
                field_ref=payload.field_ref,
                snapshot_id=payload.snapshot_id,
                secret_value=secret_raw,
            )
            if status_code != 200:
                return JSONResponse(
                    {
                        "ok": False,
                        "error": worker_resp.get("error", "SECRET_FILL_FAILED"),
                        "message": worker_resp.get("message", "Falha ao preencher o segredo no navegador."),
                    },
                    status_code=status_code,
                )
            # Ensure DB status is updated even if worker had no direct DB handle.
            updated = store.mark_secret_submitted(
                conversation_id,
                principal.user_id,
                request_id=payload.request_id,
                secret_ending=worker_resp.get("secret_ending"),
            )
            return JSONResponse(
                {
                    "ok": True,
                    "status": "secret_submitted",
                    "secret_ending": worker_resp.get("secret_ending"),
                    "request": updated,
                }
            )

        return await run_in_threadpool(_sync)


__all__ = ["register_browser_control_routes"]
