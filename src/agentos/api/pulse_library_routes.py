"""Secure Pulse Library routes (GET /v1/pulses/{pulse_id}/library & /library/content) under pulse:read (P0-2, P1-1, P1-7)."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from datetime import UTC, datetime
import json
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from fastapi import FastAPI, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import and_, case, func, literal, not_, or_, select
from sqlalchemy.engine import Engine

from agentos.agentic.workspace import UPLOAD_DIRECTORY, _directory_name
from agentos.installation import orin_paths
from agentos.persistence.postgres.schema import (
    conversation_message_attachments,
    conversations,
    projects,
)
from agentos.pulse.store import PulseStore

from .file_download import (
    ConfinedFileTooLargeError,
    INLINE_BLOCKED_EXTENSIONS,
    INLINE_BLOCKED_MEDIA_TYPES,
    open_regular_file_confined,
    resolve_safe_download,
)

MAX_LIBRARY_PREVIEW_BYTES = 1_048_576  # 1 MiB
MAX_LIBRARY_PREVIEW_TEXT_BYTES = 262_144  # 256 KiB JSON text cap
MAX_LIBRARY_STREAM_BYTES = 15 * 1024 * 1024  # 15 MiB
_STREAM_CHUNK_BYTES = 65_536
_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, no-store",
}
_MEDIA_KINDS = frozenset({"image", "audio", "video"})
_TEXT_PREVIEW_EXTENSIONS = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".csv",
        ".tsv",
        ".log",
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".css",
        ".sql",
        ".sh",
        ".env",
        ".rst",
        ".org",
    }
)


def _library_error(status: int, category: str, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={
            "error": {
                "code": code,
                "category": category,
                "message": message,
                "message_key": code,
                "correlation_id": f"corr_{uuid4().hex}",
                "retryable": False,
            }
        },
        headers=dict(_SECURITY_HEADERS),
    )


def _engine_for(services: Any) -> Engine:
    for candidate in (
        getattr(getattr(services, "pulse_store", None), "_engine", None),
        getattr(getattr(services, "pulse_engine", None), "_engine", None),
        getattr(services, "engine", None),
        getattr(getattr(services, "conversation_application", None), "_engine", None),
        getattr(getattr(getattr(services, "conversation_application", None), "store", None), "_engine", None),
        getattr(getattr(services, "projects", None), "_engine", None),
        getattr(getattr(services, "events", None), "_engine", None),
    ):
        if candidate is not None:
            return candidate
    raise RuntimeError("pulse library database engine is unavailable")


def _ensure_utc(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip())
            return dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
        except ValueError:
            pass
    return datetime.now(UTC)


def _db_dt(engine: Engine, value: datetime) -> datetime:
    utc_val = _ensure_utc(value)
    return utc_val.replace(tzinfo=None) if engine.dialect.name == "sqlite" else utc_val


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _attachment_is_media_sql() -> Any:
    """SQL predicate matching ``_is_media_attachment`` (active/scriptable types stay under files)."""
    low_kind = func.lower(func.trim(func.coalesce(conversation_message_attachments.c.kind, "")))
    low_mime = func.lower(func.trim(func.coalesce(conversation_message_attachments.c.media_type, "")))
    low_name = func.lower(func.coalesce(conversation_message_attachments.c.original_name, ""))
    low_path = func.lower(func.coalesce(conversation_message_attachments.c.path, ""))

    blocked_mime = or_(
        *[
            or_(low_mime == mime, low_mime.like(f"{_escape_like(mime)};%", escape="\\"))
            for mime in sorted(INLINE_BLOCKED_MEDIA_TYPES)
        ]
    )
    blocked_ext = or_(
        *[
            or_(
                low_name.like(f"%{_escape_like(ext)}", escape="\\"),
                and_(low_name == "", low_path.like(f"%{_escape_like(ext)}", escape="\\")),
            )
            for ext in sorted(INLINE_BLOCKED_EXTENSIONS)
        ]
    )
    is_blocked = or_(blocked_mime, blocked_ext)
    is_media_candidate = or_(
        low_kind.in_(sorted(_MEDIA_KINDS)),
        low_mime.like("image/%", escape="\\"),
        low_mime.like("audio/%", escape="\\"),
        low_mime.like("video/%", escape="\\"),
    )
    return and_(not_(is_blocked), is_media_candidate)


def _encode_cursor(ts: datetime, item_id: str) -> str:
    raw = json.dumps({"ts": ts.isoformat(), "id": item_id}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_cursor(cursor: str) -> tuple[datetime, str] | None:
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8"))
        ts = _ensure_utc(data["ts"])
        item_id = str(data["id"])
        return ts, item_id
    except Exception:
        return None


def _is_media_attachment(kind: str, media_type: str, filename: str) -> bool:
    clean_mime = str(media_type or "").split(";", 1)[0].strip().lower()
    ext = Path(str(filename or "")).suffix.lower()
    if clean_mime in INLINE_BLOCKED_MEDIA_TYPES or ext in INLINE_BLOCKED_EXTENSIONS:
        return False
    if str(kind or "").strip().lower() in _MEDIA_KINDS:
        return True
    return clean_mime.startswith(("image/", "audio/", "video/"))


def _is_text_previewable(media_type: str, filename: str, size_bytes: int) -> bool:
    if size_bytes > MAX_LIBRARY_PREVIEW_BYTES:
        return False
    clean_mime = str(media_type or "").split(";", 1)[0].strip().lower()
    ext = Path(str(filename or "")).suffix.lower()
    if clean_mime in INLINE_BLOCKED_MEDIA_TYPES or ext in INLINE_BLOCKED_EXTENSIONS:
        return False
    if clean_mime.startswith("text/") or clean_mime in {"application/json", "application/x-yaml"}:
        return True
    return ext in _TEXT_PREVIEW_EXTENSIONS


def _resolve_anchor_and_subpath(
    services: Any,
    *,
    user_id: str,
    workspace_id: str,
    attachment_path: str,
) -> tuple[Path, str]:
    """Compute lexical ``(base_anchor_dir, managed_subpath)`` without following symlinks."""
    norm_att = str(attachment_path or "").replace("\\", "/").strip()
    if not norm_att.startswith(f"{UPLOAD_DIRECTORY}/"):
        raise PermissionError("Attachment path is outside managed upload directory")

    managed_root = Path(services.managed_root_for(user_id))
    ws_dirname = _directory_name(workspace_id)

    data_dir = orin_paths().data
    # Prefer trusted instance data_dir as anchor when managed_root lives lexically inside it,
    # so every managed ancestor including user_workspaces(user_id) is validated with O_NOFOLLOW / NtCreateFile.
    try:
        rel_managed = managed_root.relative_to(data_dir)
        parts = [p for p in rel_managed.parts if p not in ("", ".")]
        subpath = "/".join([*parts, ws_dirname, norm_att])
        return data_dir, subpath
    except ValueError:
        pass

    # In tests where workspace_root is a tmp_path outside data_dir, anchor at managed_root.parent
    # so managed_root itself is ALSO verified against symlinks/reparse points.
    parent = managed_root.parent
    if parent != managed_root and managed_root.name:
        return parent, f"{managed_root.name}/{ws_dirname}/{norm_att}"
    return managed_root, f"{ws_dirname}/{norm_att}"


def register_pulse_library_routes(app: FastAPI, services: Any, principal_for: Any) -> None:
    """Register the 2 strict ``pulse:read`` Pulse Library endpoints."""

    # ------------------------------------------------------------------
    # GET /v1/pulses/{pulse_id}/library
    # ------------------------------------------------------------------

    @app.get("/v1/pulses/{pulse_id}/library")
    async def list_pulse_library(
        pulse_id: str,
        request: Request,
        tab: Literal["files", "media"] = Query(default="files"),
        q: str | None = Query(default=None, max_length=120),
        limit: int = Query(default=40, ge=1, le=100),
        cursor: str | None = Query(default=None, max_length=256),
    ) -> JSONResponse:
        def _list() -> dict[str, Any]:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="pulse.read",
                resource_id=pulse_id,
                purpose="pulse.library.list",
            )
            engine = _engine_for(services)
            store = getattr(services, "pulse_store", None) or PulseStore(engine)
            # Enforce strict Pulse ownership (404 if foreign or missing).
            store.get_pulse(principal.user_id, pulse_id)

            query_text = str(q or "").strip().lower()
            like_pattern = f"%{_escape_like(query_text)}%" if query_text else None
            decoded_cursor = _decode_cursor(cursor.strip()) if cursor and cursor.strip() else None
            cursor_db_ts = _db_dt(engine, decoded_cursor[0]) if decoded_cursor is not None else None
            cursor_id = decoded_cursor[1] if decoded_cursor is not None else None
            fetch_limit = limit + 1

            entries: list[tuple[datetime, str, dict[str, Any]]] = []

            with engine.connect() as conn:
                # Source 1 (STRICT P0-2): ONLY promoted attachments where
                # att.user_id = :uid AND conversations.user_id = :uid AND conversations.mode = 'pulse'.
                # NEVER UploadStaging; NEVER mode='code' or mode='chat' (even orchestrated!).
                att_ts_col = conversation_message_attachments.c.created_at
                att_id_col = conversation_message_attachments.c.attachment_id
                norm_path_sql = func.replace(conversation_message_attachments.c.path, "\\", "/")
                is_media_sql = _attachment_is_media_sql()

                att_stmt = (
                    select(
                        conversation_message_attachments.c.attachment_id,
                        conversation_message_attachments.c.message_id,
                        conversation_message_attachments.c.conversation_id,
                        conversation_message_attachments.c.path,
                        conversation_message_attachments.c.original_name,
                        conversation_message_attachments.c.media_type,
                        conversation_message_attachments.c.kind,
                        conversation_message_attachments.c.bytes,
                        conversation_message_attachments.c.created_at,
                    )
                    .join(
                        conversations,
                        and_(
                            conversations.c.conversation_id
                            == conversation_message_attachments.c.conversation_id,
                            conversations.c.user_id == principal.user_id,
                        ),
                    )
                    .where(
                        conversation_message_attachments.c.user_id == principal.user_id,
                        conversations.c.user_id == principal.user_id,
                        conversations.c.mode == "pulse",
                        att_id_col.like("att\\_%", escape="\\"),
                        norm_path_sql.like(f"{_escape_like(UPLOAD_DIRECTORY)}/%", escape="\\"),
                        is_media_sql if tab == "media" else not_(is_media_sql),
                    )
                )
                if like_pattern is not None:
                    att_stmt = att_stmt.where(
                        or_(
                            func.lower(
                                func.coalesce(conversation_message_attachments.c.original_name, "")
                            ).like(like_pattern, escape="\\"),
                            func.lower(
                                func.coalesce(conversation_message_attachments.c.media_type, "")
                            ).like(like_pattern, escape="\\"),
                            and_(
                                func.coalesce(conversation_message_attachments.c.original_name, "") == "",
                                func.lower(
                                    func.coalesce(conversation_message_attachments.c.path, "")
                                ).like(like_pattern, escape="\\"),
                            ),
                        )
                    )
                if cursor_db_ts is not None and cursor_id is not None:
                    att_stmt = att_stmt.where(
                        or_(
                            att_ts_col < cursor_db_ts,
                            and_(att_ts_col == cursor_db_ts, att_id_col < cursor_id),
                        )
                    )

                att_rows = (
                    conn.execute(
                        att_stmt.order_by(att_ts_col.desc(), att_id_col.desc()).limit(fetch_limit)
                    )
                    .mappings()
                    .all()
                )

                for row in att_rows:
                    raw_path = str(row.get("path") or "").replace("\\", "/")
                    att_id = str(row["attachment_id"])
                    filename = str(row.get("original_name") or Path(raw_path).name)
                    media_type = str(row.get("media_type") or "application/octet-stream")
                    kind = str(row.get("kind") or "document").strip().lower()
                    size_bytes = int(row.get("bytes") or 0)
                    is_media = _is_media_attachment(kind, media_type, filename)

                    ts = _ensure_utc(row.get("created_at"))
                    ext = Path(filename).suffix.lstrip(".").upper()[:8] or ("MEDIA" if is_media else "FILE")
                    entries.append(
                        (
                            ts,
                            att_id,
                            {
                                "item_id": att_id,
                                "source_kind": "attachment",
                                "tab": "media" if is_media else "files",
                                "name": filename,
                                "extension": ext,
                                "kind": kind,
                                "media_type": media_type,
                                "bytes": size_bytes,
                                "conversation_id": str(row["conversation_id"]),
                                "message_id": str(row["message_id"]),
                                "previewable": _is_text_previewable(media_type, filename, size_bytes) or is_media,
                                "downloadable": True,
                                "created_at": ts.isoformat(),
                                "updated_at": ts.isoformat(),
                            },
                        )
                    )

                # Source 2 (files tab only): Read-only metadata of owned non-archived Spaces/Projects (NO workspace files!).
                if tab == "files":
                    proj_ts_expr = func.coalesce(projects.c.updated_at, projects.c.created_at)
                    proj_opaque_id_expr = case(
                        (projects.c.project_id.like("proj\\_%", escape="\\"), projects.c.project_id),
                        else_=literal("proj_") + projects.c.project_id,
                    )
                    proj_stmt = select(
                        projects.c.project_id,
                        projects.c.name,
                        projects.c.description,
                        projects.c.created_at,
                        projects.c.updated_at,
                    ).where(
                        projects.c.user_id == principal.user_id,
                        projects.c.archived_at.is_(None),
                    )
                    if like_pattern is not None:
                        proj_stmt = proj_stmt.where(
                            or_(
                                func.lower(func.coalesce(projects.c.name, projects.c.project_id)).like(
                                    like_pattern, escape="\\"
                                ),
                                func.lower(func.coalesce(projects.c.description, "")).like(
                                    like_pattern, escape="\\"
                                ),
                            )
                        )
                    if cursor_db_ts is not None and cursor_id is not None:
                        proj_stmt = proj_stmt.where(
                            or_(
                                proj_ts_expr < cursor_db_ts,
                                and_(proj_ts_expr == cursor_db_ts, proj_opaque_id_expr < cursor_id),
                            )
                        )

                    proj_rows = (
                        conn.execute(
                            proj_stmt.order_by(
                                proj_ts_expr.desc(), proj_opaque_id_expr.desc()
                            ).limit(fetch_limit)
                        )
                        .mappings()
                        .all()
                    )
                    for prow in proj_rows:
                        pid = str(prow["project_id"])
                        pname = str(prow.get("name") or pid)
                        pdesc = str(prow.get("description") or "")
                        ts = _ensure_utc(prow.get("updated_at") or prow.get("created_at"))
                        opaque_id = pid if pid.startswith("proj_") else f"proj_{pid}"
                        entries.append(
                            (
                                ts,
                                opaque_id,
                                {
                                    "item_id": opaque_id,
                                    "source_kind": "project",
                                    "tab": "files",
                                    "project_id": pid,
                                    "name": pname,
                                    "description": pdesc,
                                    "extension": "SPACE",
                                    "kind": "space",
                                    "media_type": "application/x-orin-space",
                                    "bytes": 0,
                                    "previewable": False,
                                    "downloadable": False,
                                    "created_at": _ensure_utc(prow.get("created_at")).isoformat(),
                                    "updated_at": ts.isoformat(),
                                },
                            )
                        )

            entries.sort(key=lambda item: (item[0], item[1]), reverse=True)

            has_more = len(entries) > limit
            page = entries[:limit]
            next_cursor = _encode_cursor(page[-1][0], page[-1][1]) if has_more and page else None
            return {
                "pulse_id": pulse_id,
                "tab": tab,
                "items": [e[2] for e in page],
                "next_cursor": next_cursor,
            }

        return JSONResponse(
            await run_in_threadpool(_list),
            status_code=200,
            headers=dict(_SECURITY_HEADERS),
        )

    # ------------------------------------------------------------------
    # GET /v1/pulses/{pulse_id}/library/content
    # ------------------------------------------------------------------

    @app.get("/v1/pulses/{pulse_id}/library/content")
    async def get_pulse_library_content(
        pulse_id: str,
        request: Request,
        item_id: str | None = Query(default=None, max_length=128),
        preview: bool = Query(default=False),
        download: bool = Query(default=False),
    ) -> Any:
        def _prepare() -> tuple[str, Any]:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="pulse.read",
                resource_id=pulse_id,
                purpose="pulse.library.content",
            )
            engine = _engine_for(services)
            store = getattr(services, "pulse_store", None) or PulseStore(engine)
            store.get_pulse(principal.user_id, pulse_id)

            clean_item_id = str(item_id or "").strip()
            if not clean_item_id:
                return (
                    "error",
                    _library_error(
                        422,
                        "VALIDATION",
                        "invalid_request",
                        "item_id query parameter is required.",
                    ),
                )
            if clean_item_id.startswith("proj_"):
                return (
                    "error",
                    _library_error(
                        400,
                        "VALIDATION",
                        "project_content_not_accessible",
                        "Spaces expose metadata only under pulse:read; workspace files are not served here.",
                    ),
                )
            if not clean_item_id.startswith("att_"):
                return (
                    "error",
                    _library_error(
                        404,
                        "NOT_FOUND",
                        "library_item_not_found",
                        "Library item not found.",
                    ),
                )

            with engine.connect() as conn:
                row = (
                    conn.execute(
                        select(
                            conversation_message_attachments.c.attachment_id,
                            conversation_message_attachments.c.conversation_id,
                            conversation_message_attachments.c.path,
                            conversation_message_attachments.c.original_name,
                            conversation_message_attachments.c.media_type,
                            conversation_message_attachments.c.kind,
                            conversation_message_attachments.c.bytes,
                            conversations.c.project_id,
                        )
                        .join(
                            conversations,
                            and_(
                                conversations.c.conversation_id
                                == conversation_message_attachments.c.conversation_id,
                                conversations.c.user_id == principal.user_id,
                            ),
                        )
                        .where(
                            conversation_message_attachments.c.attachment_id == clean_item_id,
                            conversation_message_attachments.c.user_id == principal.user_id,
                            conversations.c.user_id == principal.user_id,
                            conversations.c.mode == "pulse",
                        )
                        .limit(1)
                    )
                    .mappings()
                    .first()
                )
                if row is None:
                    return (
                        "error",
                        _library_error(
                            404,
                            "NOT_FOUND",
                            "library_item_not_found",
                            "Library item not found.",
                        ),
                    )
                workspace_id = str(row["conversation_id"])
                if row.get("project_id"):
                    proj_ws = conn.execute(
                        select(projects.c.workspace_id).where(
                            projects.c.project_id == str(row["project_id"]),
                            projects.c.user_id == principal.user_id,
                        )
                    ).scalar()
                    if proj_ws:
                        workspace_id = str(proj_ws)

            filename = str(row.get("original_name") or Path(str(row["path"])).name)
            media_type = str(row.get("media_type") or "application/octet-stream")
            max_limit = MAX_LIBRARY_PREVIEW_BYTES if preview else MAX_LIBRARY_STREAM_BYTES

            try:
                anchor_dir, managed_subpath = _resolve_anchor_and_subpath(
                    services,
                    user_id=principal.user_id,
                    workspace_id=workspace_id,
                    attachment_path=str(row["path"]),
                )
                file_obj, file_size = open_regular_file_confined(
                    anchor_dir,
                    managed_subpath,
                    max_bytes=max_limit,
                )
            except ConfinedFileTooLargeError as exc:
                return (
                    "error",
                    _library_error(
                        413,
                        "PAYLOAD_TOO_LARGE",
                        "library_file_too_large",
                        str(exc),
                    ),
                )
            except PermissionError:
                return (
                    "error",
                    _library_error(
                        403,
                        "AUTHORIZATION",
                        "library_file_access_denied",
                        "Confined file access rejected.",
                    ),
                )
            except FileNotFoundError:
                return (
                    "error",
                    _library_error(
                        404,
                        "NOT_FOUND",
                        "library_file_missing",
                        "Attachment file not found on disk.",
                    ),
                )

            if preview:
                try:
                    if not _is_text_previewable(media_type, filename, file_size):
                        return (
                            "error",
                            _library_error(
                                415,
                                "UNSUPPORTED_MEDIA_TYPE",
                                "library_preview_unsupported",
                                "Text preview is not supported for this file type.",
                            ),
                        )
                    sample = file_obj.read(MAX_LIBRARY_PREVIEW_TEXT_BYTES + 1)
                    if b"\x00" in sample:
                        return (
                            "error",
                            _library_error(
                                415,
                                "UNSUPPORTED_MEDIA_TYPE",
                                "library_preview_binary_rejected",
                                "Binary files cannot be previewed as text.",
                            ),
                        )
                    truncated = len(sample) > MAX_LIBRARY_PREVIEW_TEXT_BYTES
                    raw_text = sample[:MAX_LIBRARY_PREVIEW_TEXT_BYTES].decode("utf-8", errors="replace")
                    return (
                        "json",
                        {
                            "item_id": clean_item_id,
                            "filename": filename,
                            "name": filename,
                            "media_type": media_type,
                            "bytes": file_size,
                            "content": raw_text,
                            "truncated": truncated,
                        },
                    )
                finally:
                    file_obj.close()

            eff_mime, _eff_disp, headers = resolve_safe_download(
                filename,
                media_type,
                disposition="attachment" if download else "inline",
            )
            headers["Content-Length"] = str(file_size)
            return ("stream", (file_obj, eff_mime, headers))

        kind, data = await run_in_threadpool(_prepare)
        if kind == "error":
            return data
        if kind == "json":
            return JSONResponse(data, status_code=200, headers=dict(_SECURITY_HEADERS))

        file_obj, eff_mime, headers = data

        def _iter_chunks() -> Iterator[bytes]:
            try:
                while True:
                    chunk = file_obj.read(_STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    yield chunk
            finally:
                file_obj.close()

        return StreamingResponse(_iter_chunks(), media_type=eff_mime, headers=headers)


__all__ = [
    "MAX_LIBRARY_PREVIEW_BYTES",
    "MAX_LIBRARY_STREAM_BYTES",
    "register_pulse_library_routes",
]
