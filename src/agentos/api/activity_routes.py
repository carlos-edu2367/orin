"""Global activity feed, safe CSV export and permission explanation routes (R-65, R-66).

These routes operate strictly on database rows scoped to ``principal.user_id`` and
never require ``host_folders``, so they work identically in local and SERVER modes.
"""

from __future__ import annotations

import csv
import io
from typing import Any, Callable
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse

from agentos.persistence.postgres.tool_activity import (
    list_global_activity,
    record_activity_exported,
)
from agentos.permissions.simulator import explain_activity_event

from .contracts import ApplicationNotFoundError
from .friend_routes import engine_from_services
from .security import AuthenticatedPrincipal

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_CSV_COLUMNS = (
    "created_at",
    "event_id",
    "event_type",
    "attempt_id",
    "conversation_id",
    "turn_id",
    "initiator_kind",
    "tool_name",
    "decision",
    "outcome",
    "layer",
    "rule",
    "reason",
    "channel",
    "summary",
)


def sanitize_csv_cell(value: Any) -> str:
    """Neutralize spreadsheet formula injection (OWASP CSV injection)."""
    if value is None:
        return ""
    text = str(value)
    if text and text[0] in _FORMULA_PREFIXES:
        return f"'{text}"
    return text


def _iter_csv_rows(items: list[dict[str, Any]]):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(_CSV_COLUMNS)
    yield buf.getvalue().encode("utf-8")
    buf.seek(0)
    buf.truncate(0)
    for item in items:
        writer.writerow([sanitize_csv_cell(item.get(col)) for col in _CSV_COLUMNS])
        yield buf.getvalue().encode("utf-8")
        buf.seek(0)
        buf.truncate(0)


def register_activity_routes(
    app: FastAPI,
    services: Any,
    principal_for: Callable[..., AuthenticatedPrincipal],
) -> None:
    def _require_engine():
        engine = engine_from_services(services) or getattr(services, "engine", None)
        if engine is None:
            raise RuntimeError("database engine is unavailable")
        return engine

    @app.get("/v1/activity")
    async def get_global_activity(
        request: Request,
        since: str | None = None,
        until: str | None = None,
        conversation_id: str | None = None,
        tool_name: str | None = None,
        outcome: str | None = None,
        decision: str | None = None,
        initiator_kind: str | None = None,
        include_resolutions: bool = False,
        cursor: str | None = None,
        limit: int = 100,
    ) -> JSONResponse:
        def _sync() -> dict[str, Any]:
            principal = principal_for(request, mutable=False)
            services.security.authorize(
                principal,
                action="activity.read",
                resource_id=None,
                purpose="activity.global",
            )
            engine = _require_engine()
            return list_global_activity(
                engine,
                principal.user_id,
                since=since,
                until=until,
                conversation_id=conversation_id,
                tool_name=tool_name,
                outcome=outcome,
                decision=decision,
                initiator_kind=initiator_kind,
                include_resolutions=include_resolutions,
                cursor=cursor,
                limit=limit,
            )

        try:
            result = await run_in_threadpool(_sync)
        except ValueError as exc:
            return JSONResponse(
                {"error": {"code": "invalid_request", "category": "VALIDATION", "message": str(exc), "retryable": False}},
                status_code=400,
            )
        return JSONResponse(result)

    @app.get("/v1/activity/export.csv")
    async def export_global_activity_csv(
        request: Request,
        since: str | None = None,
        until: str | None = None,
        conversation_id: str | None = None,
        tool_name: str | None = None,
        outcome: str | None = None,
        decision: str | None = None,
        initiator_kind: str | None = None,
        include_resolutions: bool = False,
        limit: int = 500,
    ):
        def _sync() -> tuple[list[dict[str, Any]], str]:
            principal = principal_for(request, mutable=False)
            services.security.authorize(
                principal,
                action="activity.export",
                resource_id=None,
                purpose="activity.export_csv",
            )
            engine = _require_engine()
            page = list_global_activity(
                engine,
                principal.user_id,
                since=since,
                until=until,
                conversation_id=conversation_id,
                tool_name=tool_name,
                outcome=outcome,
                decision=decision,
                initiator_kind=initiator_kind,
                include_resolutions=include_resolutions,
                limit=limit,
            )
            items = list(page["items"])
            export_id = f"exp_{uuid4().hex[:16]}"
            filters = {
                key: val
                for key, val in {
                    "since": since,
                    "until": until,
                    "conversation_id": conversation_id,
                    "tool_name": tool_name,
                    "outcome": outcome,
                    "decision": decision,
                    "initiator_kind": initiator_kind,
                    "include_resolutions": include_resolutions,
                    "limit": limit,
                }.items()
                if val is not None and val is not False
            }
            record_activity_exported(
                engine,
                principal.user_id,
                export_id=export_id,
                filters=filters,
                row_count=len(items),
            )
            return items, export_id

        try:
            items, _export_id = await run_in_threadpool(_sync)
        except ValueError as exc:
            return JSONResponse(
                {"error": {"code": "invalid_request", "category": "VALIDATION", "message": str(exc), "retryable": False}},
                status_code=400,
            )
        headers = {
            "Content-Disposition": 'attachment; filename="orin-activity.csv"',
            "Cache-Control": "private, no-store",
        }
        return StreamingResponse(
            _iter_csv_rows(items),
            media_type="text/csv; charset=utf-8",
            headers=headers,
        )

    @app.get("/v1/settings/permissions/explanations/{event_id}")
    async def get_permission_explanation(event_id: str, request: Request) -> JSONResponse:
        def _sync() -> dict[str, Any]:
            principal = principal_for(request, mutable=False)
            services.security.authorize(
                principal,
                action="activity.read",
                resource_id=event_id,
                purpose="permissions.explain",
            )
            engine = _require_engine()
            explanation = explain_activity_event(engine, principal.user_id, event_id)
            if explanation is None:
                raise ApplicationNotFoundError("activity_event")
            return explanation

        return JSONResponse(await run_in_threadpool(_sync))


__all__ = ["register_activity_routes", "sanitize_csv_cell"]
