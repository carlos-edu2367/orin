"""Desktop-only Orin PC conversation routes and per-message capture helpers."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
import logging
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from agentos.agentic.events import AgentActivityEventType
from agentos.orin_pc.capture import (
    capture_for_turn,
    purge_expired_orin_pc_screenshots,
    redact_context_for_storage,
)
from agentos.orin_pc.client import OrinPcClient
from agentos.orin_pc.models import OrinPcError
from agentos.uploads.media import MAX_FILES_PER_MESSAGE, MAX_TURN_BYTES
from agentos.uploads.promotion import promote_uploads

from .orin_pc_routes import require_orin_pc_csrf
from .security import AuthenticatedPrincipal, AuthorizationError

logger = logging.getLogger(__name__)

_NO_STORE = {"Cache-Control": "no-store"}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class CreateOrinPcConversationRequest(_Model):
    title: str | None = Field(default=None, max_length=160)


def resolve_orin_pc_client(services: Any) -> Any:
    """Resolve an OrinPcClient-compatible object for per-message capture."""
    injected = getattr(services, "orin_pc_client", None)
    if injected is not None:
        return injected
    manager = getattr(services, "orin_pc", None)
    if (
        manager is not None
        and callable(getattr(manager, "is_running", None))
        and callable(getattr(manager, "settings", None))
        and callable(getattr(manager, "screenshot", None))
        and callable(getattr(manager, "snapshot", None))
    ):
        return manager
    return OrinPcClient()


def capture_orin_pc_for_message(
    services: Any,
    *,
    user_id: str,
    workspace: Any,
    existing_attachments: Sequence[Mapping[str, object]],
) -> tuple[str | None, list[dict[str, object]], str | None]:
    """Capture screenshot + structured context for an Orin PC-linked message.

    Returns ``(context_text, promoted_attachments, skipped_reason)``.
    Never raises — capture failures must never block message sending.
    """
    try:
        client = resolve_orin_pc_client(services)
        result = capture_for_turn(client)
    except Exception as exc:  # noqa: BLE001
        logger.debug("orin_pc capture failed before send: %s", exc)
        return None, [], "capture_failed"

    if not result.captured:
        return None, [], result.skipped or "unavailable"

    promoted: list[dict[str, object]] = []
    skipped_reason: str | None = None

    if result.jpeg_bytes:
        current_count = len(existing_attachments)
        current_bytes = sum(int(item.get("bytes") or 0) for item in existing_attachments)
        if current_count + 1 > MAX_FILES_PER_MESSAGE or current_bytes + len(result.jpeg_bytes) > MAX_TURN_BYTES:
            logger.info(
                "Skipping Orin PC screenshot for user=%s: exceeds per-turn attachment budget (%d files, %d bytes)",
                user_id,
                current_count,
                current_bytes,
            )
            skipped_reason = "attachment_limit_exceeded"
        else:
            uploads = getattr(services, "uploads", None)
            if uploads is None:
                skipped_reason = "uploads_unavailable"
            else:
                staged_id: str | None = None
                try:
                    purge_expired_orin_pc_screenshots(getattr(workspace, "root", None))
                    filename = result.filename or f"orin-pc-tela-{datetime.now(UTC).strftime('%H%M%S')}.jpg"
                    staged = uploads.store(user_id, filename, result.jpeg_bytes)
                    staged_id = staged.upload_id
                    promoted = promote_uploads(uploads, workspace, user_id, [staged.upload_id])
                except Exception as exc:  # noqa: BLE001
                    logger.debug("orin_pc screenshot staging/promotion failed: %s", exc)
                    if staged_id:
                        try:
                            uploads.discard(user_id, staged_id)
                        except Exception:  # noqa: BLE001
                            pass
                    promoted = []
                    skipped_reason = "upload_failed"

    return redact_context_for_storage(result.context_text), promoted, skipped_reason


def record_orin_pc_skipped_event(
    services: Any,
    *,
    result: Any,
    user_id: str,
    conversation_id: str,
    reason: str,
) -> None:
    """Best-effort record of a skipped ``orin_pc.capture`` activity event on a newly created turn."""
    if not reason:
        return
    try:
        app_port = getattr(services, "conversation_application", None)
        store = getattr(app_port, "store", None) if app_port is not None else None
        recorder = getattr(store, "record", None) if store is not None else None
        if not callable(recorder):
            return
        turn_id = (
            str(result.get("turn_id") or "")
            if isinstance(result, Mapping)
            else str(getattr(result, "turn_id", "") or "")
        )
        if not turn_id:
            return
        exec_id_fn = getattr(store, "execution_id_for", None)
        execution_id = str(exec_id_fn(turn_id)) if callable(exec_id_fn) else turn_id
        recorder(
            {
                "conversation_id": conversation_id,
                "turn_id": turn_id,
                "execution_id": execution_id,
                "user_id": user_id,
            },
            AgentActivityEventType.ORIN_PC_CAPTURE,
            f"Captura do Orin PC ignorada ({reason})"[:240],
            {"skipped": str(reason)},
        )
    except Exception:  # noqa: BLE001
        logger.debug("could not record skipped orin_pc.capture event", exc_info=True)


def register_orin_pc_conversation_routes(
    app: FastAPI,
    services: Any,
    principal_for: Callable[..., AuthenticatedPrincipal],
    is_remote_boundary: Callable[[Any], bool],
) -> None:
    def _require_desktop_cap() -> None:
        services.capabilities.require("open_in_desktop_app")

    desktop_dep = [Depends(_require_desktop_cap)]

    @app.post("/v1/orin-pc/conversations", status_code=201, dependencies=desktop_dep)
    async def create_orin_pc_conversation(
        request: Request,
        payload: CreateOrinPcConversationRequest | None = None,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            if is_remote_boundary(request):
                raise AuthorizationError("Orin PC is only available locally on the desktop")
            services.capabilities.require("open_in_desktop_app")
            try:
                require_orin_pc_csrf(request)
            except OrinPcError as exc:
                return JSONResponse(
                    {"error": {"code": exc.code, "message": exc.message}},
                    status_code=exc.status_code,
                    headers=_NO_STORE,
                )
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(
                principal,
                action="conversation.create",
                origin=request.headers.get("origin"),
            )
            services.security.authorize(
                principal,
                action="conversation.create",
                resource_id=None,
                purpose="orin_pc.conversation.create",
            )
            conv_app = services.conversation_application
            if conv_app is None:
                raise RuntimeError("conversation_application is unavailable")
            title = payload.title if payload is not None else None
            created = conv_app.create_orin_pc_conversation(principal.user_id, title=title)
            return JSONResponse(
                {"conversation_id": str(created["conversation_id"])},
                status_code=201,
                headers=_NO_STORE,
            )

        return await run_in_threadpool(_sync)

    @app.get("/v1/orin-pc/conversations", dependencies=desktop_dep)
    async def list_orin_pc_conversations(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            if is_remote_boundary(request):
                raise AuthorizationError("Orin PC is only available locally on the desktop")
            services.capabilities.require("open_in_desktop_app")
            principal = principal_for(request)
            services.security.check_rate_limit(
                principal,
                action="conversations.list",
                origin=request.headers.get("origin"),
            )
            services.security.authorize(
                principal,
                action="conversation.list",
                resource_id=None,
                purpose="orin_pc.conversation.list",
            )
            conv_app = services.conversation_application
            if conv_app is None:
                raise RuntimeError("conversation_application is unavailable")
            items = conv_app.list_orin_pc_conversations(principal.user_id)
            return JSONResponse({"conversations": list(items)}, headers=_NO_STORE)

        return await run_in_threadpool(_sync)


__all__ = [
    "CreateOrinPcConversationRequest",
    "capture_orin_pc_for_message",
    "record_orin_pc_skipped_event",
    "register_orin_pc_conversation_routes",
    "resolve_orin_pc_client",
]
