"""HTTP route for on-demand instruction-vs-memory contradiction lint (`POST /v1/memory/lint`, WS-D7)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import desc, insert, select

from .contracts import ApplicationNotFoundError, ApplicationValidationError
from agentos.local_workspace import FolderRejected
from agentos.local_workspace.paths import normalize_path
from agentos.memory.instruction_lint import (
    NO_WORKSPACE_WARNING,
    LintReport,
)
from agentos.persistence.postgres.instruction_lint_runtime import build_instruction_linter
from agentos.persistence.postgres.schema import instruction_lint_reports, workspace_roots
from agentos.profile_files.binding import files_root, relative_display, resolve_inside

from .security import AuthenticatedPrincipal, AuthorizationError


class MemoryLintRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_root: str | None = Field(default=None, max_length=4096)
    project_root: str | None = Field(default=None, max_length=4096)
    project_id: str | None = Field(default=None, max_length=255)
    dry_run: bool = False


def _resolve_engine(services: Any) -> Any | None:
    for attr in ("projects", "local_workspaces", "context_observations"):
        port = getattr(services, attr, None)
        engine = getattr(port, "_engine", None) if port is not None else None
        if engine is not None:
            return engine
    quota_service = getattr(services, "quota_service", None)
    qstore = getattr(quota_service, "_store", None) if quota_service is not None else None
    engine = getattr(qstore, "_engine", None)
    if engine is not None:
        return engine
    return getattr(services, "engine", None)


def _sanitize_lint_report_payload(report: LintReport | dict[str, Any]) -> dict[str, Any]:
    """Build a persistence/API payload without raw memory text or sensitive snippets."""
    if isinstance(report, dict):
        raw = dict(report)
    else:
        raw = {
            "contradictions": getattr(report, "contradictions", []),
            "files_checked": getattr(report, "files_checked", []),
            "memories_checked": getattr(report, "memories_checked", 0),
            "estimated_calls": getattr(report, "estimated_calls", 0),
            "dry_run": getattr(report, "dry_run", False),
            "warning": getattr(report, "warning", None),
        }
    contradictions_raw = raw.get("contradictions") or []
    sanitized_contradictions: list[dict[str, Any]] = []
    for item in contradictions_raw:
        if isinstance(item, dict):
            sanitized_contradictions.append({
                "memory_id": str(item.get("memory_id") or ""),
                "file_path": str(item.get("file_path") or item.get("instruction_file") or ""),
                "severity": str(item.get("severity") or "warning"),
                "kind": str(item.get("kind") or "contradiction"),
            })
        else:
            sanitized_contradictions.append({
                "memory_id": str(getattr(item, "memory_id", "") or ""),
                "file_path": str(getattr(item, "file_path", getattr(item, "instruction_file", "")) or ""),
                "severity": str(getattr(item, "severity", "warning") or "warning"),
                "kind": str(getattr(item, "kind", "contradiction") or "contradiction"),
            })
    files_checked = [str(f) for f in (raw.get("files_checked") or [])]
    return {
        "contradiction_count": len(sanitized_contradictions),
        "files_checked": files_checked,
        "memories_checked": int(raw.get("memories_checked") or 0),
        "estimated_calls": int(raw.get("estimated_calls") or 0),
        "dry_run": bool(raw.get("dry_run", False)),
        "warning": str(raw["warning"]) if raw.get("warning") else None,
        "contradictions": sanitized_contradictions,
    }


def persist_instruction_lint_report(
    engine: Any,
    user_id: str,
    workspace_key: str,
    report: LintReport | dict[str, Any],
    *,
    now: datetime | None = None,
) -> int:
    """Persist a sanitized instruction lint report in ``instruction_lint_reports``."""
    payload = _sanitize_lint_report_payload(report)
    ts = now or datetime.now(UTC)
    clean_workspace_key = str(workspace_key or "default")[:255]
    with engine.begin() as conn:
        result = conn.execute(
            insert(instruction_lint_reports).values(
                user_id=str(user_id),
                workspace_key=clean_workspace_key,
                contradiction_count=int(payload["contradiction_count"]),
                report_json=payload,
                created_at=ts,
            )
        )
        pk = result.inserted_primary_key
        report_id = int(pk[0]) if pk else 0
    try:
        from agentos.events.signal_bus import get_activity_signal_bus

        get_activity_signal_bus().notify(f"user:{user_id}")
    except Exception:
        pass
    return report_id


def get_latest_instruction_lint_report(engine: Any, user_id: str) -> dict[str, Any] | None:
    """Return the latest sanitized instruction lint report for ``user_id``."""
    with engine.connect() as conn:
        row = conn.execute(
            select(instruction_lint_reports)
            .where(instruction_lint_reports.c.user_id == str(user_id))
            .order_by(desc(instruction_lint_reports.c.created_at), desc(instruction_lint_reports.c.id))
            .limit(1)
        ).mappings().first()
    if row is None:
        return None
    report_json = row.get("report_json") if isinstance(row.get("report_json"), dict) else {}
    sanitized = _sanitize_lint_report_payload(report_json)
    created_at = row.get("created_at")
    return {
        "id": int(row["id"]),
        "workspace_key": str(row["workspace_key"]),
        "contradiction_count": int(row["contradiction_count"]),
        "files_checked": sanitized["files_checked"],
        "memories_checked": sanitized["memories_checked"],
        "contradictions": sanitized["contradictions"],
        "warning": sanitized["warning"],
        "created_at": created_at.isoformat() if isinstance(created_at, datetime) else str(created_at),
    }


def _norm_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def _is_user_bound_workspace_root(services: Any, user_id: str, candidate: Path) -> bool:
    """Return True if ``candidate`` matches a workspace root bound to ``user_id`` or instance default."""
    target_key = _norm_key(candidate)
    default_root = getattr(services, "workspace_root", None)
    if default_root:
        try:
            if _norm_key(Path(default_root)) == target_key:
                return True
        except OSError:
            pass

    engine = _resolve_engine(services)
    if engine is not None:
        try:
            with engine.connect() as conn:
                bound_paths = conn.execute(
                    select(workspace_roots.c.root_path).where(workspace_roots.c.user_id == str(user_id))
                ).scalars().all()
            for raw in bound_paths:
                if not raw:
                    continue
                try:
                    if _norm_key(Path(str(raw))) == target_key:
                        return True
                except OSError:
                    continue
        except Exception:  # noqa: BLE001 - fail closed if lookup fails
            return False
    return False


def _resolve_workspace_root(
    services: Any,
    principal: AuthenticatedPrincipal,
    body: MemoryLintRequest,
) -> tuple[Path | None, bool, str | None]:
    explicit_root = (body.workspace_root or body.project_root or "").strip()
    project_id = (body.project_id or "").strip() or None
    profile_files_active = bool(getattr(services.capabilities, "profile_files", False))

    if explicit_root:
        if profile_files_active:
            try:
                root_path = resolve_inside(files_root(principal.user_id), explicit_root)
            except FolderRejected as exc:
                raise AuthorizationError(str(exc)) from exc
            from agentos.permissions.trust import WorkspaceTrustStore

            trusted = WorkspaceTrustStore().is_trusted(principal.user_id, root_path)
            return root_path, trusted, project_id

        services.capabilities.require("host_folders")
        try:
            root_path = normalize_path(explicit_root)
        except FolderRejected as exc:
            raise ApplicationValidationError(str(exc)) from exc
        from agentos.permissions.trust import WorkspaceTrustStore

        trusted = WorkspaceTrustStore().is_trusted(principal.user_id, root_path)
        if not trusted and not _is_user_bound_workspace_root(services, principal.user_id, root_path):
            raise AuthorizationError(
                "workspace_root não pertence a um projeto/conversa vinculado ou diretório confiável do usuário."
            )
        return root_path, trusted, project_id

    if project_id:
        projects_port = getattr(services, "projects", None)
        if projects_port is not None and not projects_port.__class__.__name__.startswith("_Unavailable"):
            project = projects_port.get(project_id, principal.user_id)
            if project is None:
                raise ApplicationNotFoundError(project_id)
            workspace_id = (
                project.get("workspace_id")
                if isinstance(project, dict)
                else getattr(project, "workspace_id", None)
            )
            local_ws = getattr(services, "local_workspaces", None)
            if (
                workspace_id
                and local_ws is not None
                and not local_ws.__class__.__name__.startswith("_Unavailable")
                and hasattr(local_ws, "root_for")
            ):
                bound_root = local_ws.root_for(str(workspace_id), principal.user_id)
                if bound_root:
                    if profile_files_active:
                        if relative_display(files_root(principal.user_id), bound_root) is None:
                            raise AuthorizationError("Pasta do projeto está fora da área de arquivos do perfil.")
                    else:
                        services.capabilities.require("host_folders")
                    from agentos.permissions.trust import WorkspaceTrustStore

                    root_path = Path(str(bound_root))
                    trusted = WorkspaceTrustStore().is_trusted(principal.user_id, root_path)
                    return root_path, trusted, project_id

    default_root = getattr(services, "workspace_root", None)
    if default_root:
        from agentos.permissions.trust import WorkspaceTrustStore

        root_path = Path(default_root)
        trusted = WorkspaceTrustStore().is_trusted(principal.user_id, root_path)
        return root_path, trusted, project_id

    return None, False, project_id


def register_memory_lint_routes(
    app: FastAPI,
    services: Any,
    principal_for: Callable[..., AuthenticatedPrincipal],
) -> None:
    """Register `POST /v1/memory/lint`."""

    @app.post("/v1/memory/lint")
    async def lint_memory_instructions(
        request: Request,
        body: MemoryLintRequest | None = None,
    ) -> JSONResponse:
        req = body or MemoryLintRequest()

        def _run() -> dict[str, Any]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="memory.list",
                resource_id=req.project_id,
                purpose="memory.lint",
            )
            services.security.check_rate_limit(
                principal,
                action="memory.lint",
                origin=request.headers.get("origin"),
            )
            root_path, trusted, project_id = _resolve_workspace_root(services, principal, req)
            if root_path is None:
                return LintReport(
                    contradictions=[],
                    files_checked=[],
                    memories_checked=0,
                    estimated_calls=0,
                    dry_run=req.dry_run,
                    warning=NO_WORKSPACE_WARNING,
                ).to_dict()

            linter = getattr(services, "instruction_linter", None)
            if linter is None:
                linter = build_instruction_linter(_resolve_engine(services))

            report = linter.run(
                principal.user_id,
                root_path,
                project_id=project_id,
                dry_run=req.dry_run,
                trusted=trusted,
            )
            if not req.dry_run:
                db_engine = _resolve_engine(services)
                if db_engine is not None:
                    try:
                        persist_instruction_lint_report(
                            db_engine,
                            principal.user_id,
                            Path(root_path).as_posix(),
                            report,
                        )
                    except Exception:  # noqa: BLE001
                        pass
            return report.to_dict()

        payload = await run_in_threadpool(_run)
        return JSONResponse(payload)

    @app.get("/v1/memory/lint/latest")
    async def get_latest_memory_lint(request: Request) -> JSONResponse:
        def _sync() -> dict[str, Any]:
            principal = principal_for(request, mutable=False)
            services.security.authorize(
                principal,
                action="memory.list",
                resource_id=None,
                purpose="memory.lint.latest",
            )
            db_engine = _resolve_engine(services)
            if db_engine is None:
                return {"report": None}
            return {"report": get_latest_instruction_lint_report(db_engine, principal.user_id)}

        return JSONResponse(await run_in_threadpool(_sync))


__all__ = [
    "MemoryLintRequest",
    "get_latest_instruction_lint_report",
    "persist_instruction_lint_report",
    "register_memory_lint_routes",
]
