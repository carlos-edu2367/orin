"""Lightweight paginated subagent transcripts and workspace background task controls.

Designed for high-volume databases (multiple GB / tens of thousands of activity rows per subagent):
- ``get_agent_transcript`` filters ``conversation_activity_events`` to meaningful event types only,
  queries bounded windows with ``before_id``/``after_id``/``event_id`` cursors, and coalesces
  consecutive stream delta rows into readable blocks.
- ``list_background_tasks`` and ``stop_background_task`` inspect and control only processes
  explicitly tracked in the conversation workspace's ``.orin/logs/processes.json`` manifest,
  with strict path containment and PID-reuse verification.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from agentos.agentic.agent_progress import shared_progress_snapshot
from agentos.agentic.agent_run_persistence import default_agent_runs_dir
from agentos.agentic.background_agents import BACKGROUND_AGENTS
from agentos.agentic.background_watchdog import UNKNOWN_TOOL, compute_subagent_health
from agentos.agentic.tools._shared import (
    MAX_TRACKED_PROCESSES,
    _PROCESS_MANIFEST_PATH,
    _process_is_running,
    poll_background_popen,
)
from agentos.agentic.workspace import _directory_name
from agentos.api.contracts import ApplicationNotFoundError
from agentos.installation import orin_paths
from agentos.pathsafety import resolve_contained
from agentos.persistence.postgres.query_hints import _NoIndex, owner_eq
from agentos.persistence.postgres.schema import (
    agent_runs,
    conversation_activity_events,
    conversation_agent_usage,
    conversation_agents,
    conversations,
    projects,
    workspace_roots,
)
from agentos.process_identity import kill_verified, same_process
from agentos.redaction import redact_text

logger = logging.getLogger("agentos.conversations.subagent_views")

TRANSCRIPT_EVENT_TYPES: tuple[str, ...] = (
    "turn.started",
    "tool.started",
    "tool.finished",
    "assistant.delta",
    "agent.thought_delta",
    "agent.message_sent",
    "agent.message_delivered",
    "agent.message_received",
    "agent.stalled",
    "delegation.failed",
    "turn.completed",
    "turn.failed",
)

MAX_INPUT_PREVIEW_CHARS = 400
DEFAULT_OUTPUT_PREVIEW_CHARS = 2_400
FULL_EVENT_OUTPUT_CHARS = 60_000
MAX_RESULT_TEXT_CHARS = 60_000
MAX_DELTA_BLOCK_CHARS = 12_000
MAX_TASK_TAIL_LINES = 30
MAX_TASK_TAIL_BYTES = 4_096


def _to_utc(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
        except ValueError:
            return None
    return None


def _iso(value: Any) -> str | None:
    dt = _to_utc(value)
    return dt.isoformat() if dt is not None else None


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list, tuple)):
        try:
            return json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def _resolve_conversation_workspace(
    engine: Engine,
    conversation_id: str,
    user_id: str,
    *,
    workspace_root: Path | str | None = None,
) -> Path | None:
    """Resolve the conversation workspace directory without creating folders on disk.

    Raises ``ApplicationNotFoundError`` when the conversation does not exist or is not owned by ``user_id``.
    """
    effective_workspace_id = func.coalesce(projects.c.workspace_id, conversations.c.conversation_id)
    with engine.connect() as conn:
        row = (
            conn.execute(
                select(
                    conversations.c.conversation_id,
                    conversations.c.user_id,
                    conversations.c.project_id,
                    projects.c.workspace_id.label("project_workspace_id"),
                    workspace_roots.c.root_path.label("workspace_root_path"),
                )
                .outerjoin(projects, projects.c.project_id == conversations.c.project_id)
                .outerjoin(workspace_roots, workspace_roots.c.workspace_id == effective_workspace_id)
                .where(
                    conversations.c.conversation_id == conversation_id,
                    conversations.c.user_id == user_id,
                )
            )
            .mappings()
            .first()
        )
    if row is None:
        raise ApplicationNotFoundError(conversation_id)

    local_root = row.get("workspace_root_path")
    if isinstance(local_root, str) and local_root.strip():
        try:
            return Path(local_root.strip()).resolve()
        except OSError:
            return None

    project_ws_id = row.get("project_workspace_id")
    effective_id = str(project_ws_id).strip() if isinstance(project_ws_id, str) and project_ws_id.strip() else conversation_id
    try:
        managed_base = (
            Path(workspace_root)
            if workspace_root is not None
            else orin_paths().user_workspaces(user_id)
        )
        return managed_base.resolve() / _directory_name(effective_id)
    except Exception:  # noqa: BLE001
        return None


def _extract_input_preview(payload: Mapping[str, Any]) -> str:
    for key in ("tool_arguments", "tool_input", "arguments", "input"):
        raw = payload.get(key)
        if raw:
            text = _stringify(raw).strip()
            if text:
                return text[:MAX_INPUT_PREVIEW_CHARS]
    parts: list[str] = []
    for key in ("command", "path", "target_path", "file_path", "pattern", "query", "url", "description"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(f"{key}={val.strip()}")
    if parts:
        return "; ".join(parts)[:MAX_INPUT_PREVIEW_CHARS]
    return ""


def _extract_payload_text(
    payload: Mapping[str, Any],
    keys: tuple[str, ...],
    *,
    max_chars: int,
) -> tuple[str | None, bool]:
    for key in keys:
        raw = payload.get(key)
        if raw is not None and raw != "":
            text = _stringify(raw)
            if text:
                if len(text) > max_chars:
                    return text[:max_chars], True
                return text, False
    return None, False


def _extract_output_preview(payload: Mapping[str, Any], *, max_chars: int) -> tuple[str | None, bool]:
    return _extract_payload_text(
        payload,
        ("output", "tool_output", "content", "result", "output_tail", "stdout", "message", "summary"),
        max_chars=max_chars,
    )


def _extract_error(payload: Mapping[str, Any]) -> str | None:
    for key in ("error", "error_message", "detail", "reason", "error_code"):
        val = payload.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()[:1000]
    return None


def _build_transcript_entry(
    *,
    row_id: int,
    event_type: str,
    kind: str,
    created_at: str | None,
    title: str,
    tool_name: str | None = None,
    status: str | None = None,
    duration_ms: int | None = None,
    input_preview: str | None = None,
    output_preview: str | None = None,
    output_truncated: bool = False,
    error: str | None = None,
) -> dict[str, Any]:
    return {
        "id": row_id,
        "event_type": event_type,
        "kind": kind,
        "created_at": created_at,
        "title": title,
        "tool_name": tool_name,
        "status": status,
        "duration_ms": duration_ms,
        "input_preview": input_preview,
        "output_preview": output_preview,
        "output_truncated": bool(output_truncated),
        "error": error,
    }


def _format_single_event_row(row: Mapping[str, Any], *, max_output_chars: int) -> dict[str, Any]:
    row_id = int(row["id"])
    etype = str(row["event_type"] or "")
    summary = str(row["summary"] or "")
    payload_raw = row.get("payload")
    payload: Mapping[str, Any] = payload_raw if isinstance(payload_raw, Mapping) else {}
    created_iso = _iso(row.get("created_at"))

    if etype in {"tool.started", "tool.finished"}:
        tool_name = str(payload.get("tool_name") or payload.get("name") or "tool")
        title = str(payload.get("title") or summary or tool_name)
        status = str(payload.get("status") or ("running" if etype == "tool.started" else "succeeded"))
        raw_dur = payload.get("duration_ms")
        duration_ms: int | None = None
        if isinstance(raw_dur, (int, float)) and not isinstance(raw_dur, bool):
            duration_ms = int(raw_dur)
        input_preview = _extract_input_preview(payload) or None
        output_preview, output_truncated = _extract_output_preview(payload, max_chars=max_output_chars)
        error_val = (
            _extract_error(payload)
            if status in {"failed", "error", "denied", "cancelled"} or payload.get("error") or payload.get("error_code")
            else None
        )
        return _build_transcript_entry(
            row_id=row_id,
            event_type=etype,
            kind="tool",
            created_at=created_iso,
            title=title,
            tool_name=tool_name,
            status=status,
            duration_ms=duration_ms,
            input_preview=input_preview,
            output_preview=output_preview,
            output_truncated=output_truncated,
            error=error_val,
        )

    if etype in {"assistant.delta", "agent.thought_delta"}:
        text = str(payload.get("delta") or payload.get("text") or summary or "")
        truncated = len(text) > max_output_chars
        return _build_transcript_entry(
            row_id=row_id,
            event_type=etype,
            kind="text" if etype == "assistant.delta" else "thought",
            created_at=created_iso,
            title="Resposta" if etype == "assistant.delta" else "Pensamento",
            output_preview=text[:max_output_chars],
            output_truncated=truncated,
        )

    if etype == "agent.stalled":
        output_preview, output_truncated = _extract_payload_text(
            payload,
            ("reason", "message", "summary", "output"),
            max_chars=max_output_chars,
        )
        current_tool = str(payload.get("current_tool") or "").strip() or None
        return _build_transcript_entry(
            row_id=row_id,
            event_type=etype,
            kind="alert",
            created_at=created_iso,
            title=summary or "Subagente sem atividade",
            tool_name=current_tool,
            status=str(payload.get("kind") or payload.get("status") or "stalled"),
            output_preview=output_preview,
            output_truncated=output_truncated,
            error=_extract_error(payload),
        )

    if etype in {"agent.message_sent", "agent.message_delivered"}:
        output_preview, output_truncated = _extract_payload_text(
            payload,
            ("task", "prompt", "message", "content", "text", "summary"),
            max_chars=max_output_chars,
        )
        default_title = "Tarefa enviada" if etype == "agent.message_sent" else "Mensagem entregue"
        return _build_transcript_entry(
            row_id=row_id,
            event_type=etype,
            kind="prompt",
            created_at=created_iso,
            title=summary or default_title,
            status=str(payload.get("status") or "") or None,
            output_preview=output_preview,
            output_truncated=output_truncated,
        )

    if etype == "agent.message_received":
        output_preview, output_truncated = _extract_payload_text(
            payload,
            ("content", "report", "result", "message", "text", "summary"),
            max_chars=max_output_chars,
        )
        return _build_transcript_entry(
            row_id=row_id,
            event_type=etype,
            kind="result",
            created_at=created_iso,
            title=summary or "Relatório recebido",
            status=str(payload.get("status") or "") or None,
            output_preview=output_preview,
            output_truncated=output_truncated,
        )

    if etype in {"turn.failed", "delegation.failed"}:
        output_preview, output_truncated = _extract_output_preview(payload, max_chars=max_output_chars)
        default_title = "Falha no turno" if etype == "turn.failed" else "Falha na delegação"
        return _build_transcript_entry(
            row_id=row_id,
            event_type=etype,
            kind="alert",
            created_at=created_iso,
            title=summary or default_title,
            status=str(payload.get("status") or "failed"),
            output_preview=output_preview,
            output_truncated=output_truncated,
            error=_extract_error(payload),
        )

    output_preview, output_truncated = _extract_output_preview(payload, max_chars=max_output_chars)
    return _build_transcript_entry(
        row_id=row_id,
        event_type=etype,
        kind="status",
        created_at=created_iso,
        title=summary or etype,
        status=str(payload.get("status") or payload.get("kind") or "") or None,
        output_preview=output_preview,
        output_truncated=output_truncated,
    )


def _coalesce_transcript_rows(
    rows: list[Mapping[str, Any]],
    *,
    max_output_chars: int = DEFAULT_OUTPUT_PREVIEW_CHARS,
) -> list[tuple[dict[str, Any], int]]:
    """Group consecutive ``assistant.delta`` / ``agent.thought_delta`` events into readable blocks.

    Returns ``(entry, last_event_id)`` pairs so pagination cursors advance past the full coalesced block
    without adding non-contract keys to ``entry``.
    """
    entries: list[tuple[dict[str, Any], int]] = []
    idx = 0
    total = len(rows)
    while idx < total:
        row = rows[idx]
        etype = str(row["event_type"] or "")
        if etype in {"assistant.delta", "agent.thought_delta"}:
            first_id = int(row["id"])
            last_id = first_id
            first_created = _iso(row.get("created_at"))
            parts: list[str] = []
            while idx < total and str(rows[idx]["event_type"] or "") == etype:
                cur = rows[idx]
                last_id = int(cur["id"])
                p = cur.get("payload")
                if isinstance(p, Mapping):
                    chunk = str(p.get("delta") or p.get("text") or "")
                else:
                    chunk = ""
                if chunk:
                    parts.append(chunk)
                idx += 1
            merged = "".join(parts)
            entry = _build_transcript_entry(
                row_id=first_id,
                event_type=etype,
                kind="text" if etype == "assistant.delta" else "thought",
                created_at=first_created,
                title="Resposta" if etype == "assistant.delta" else "Pensamento",
                output_preview=merged[:MAX_DELTA_BLOCK_CHARS],
                output_truncated=len(merged) > MAX_DELTA_BLOCK_CHARS,
            )
            entries.append((entry, last_id))
            continue
        formatted = _format_single_event_row(row, max_output_chars=max_output_chars)
        entries.append((formatted, int(row["id"])))
        idx += 1
    return entries


def _safe_read_workspace_file(ws_root: Path | None, rel_or_path: str | None, *, max_chars: int) -> str | None:
    if ws_root is None or not rel_or_path or not str(rel_or_path).strip():
        return None
    raw_ref = str(rel_or_path).strip()
    try:
        root_resolved = ws_root.resolve()
        candidate = Path(raw_ref)
        target = candidate if candidate.is_absolute() else (root_resolved / raw_ref)
        resolved = resolve_contained(target, root_resolved)
    except OSError:
        return None
    if resolved is None or not resolved.is_file():
        return None
    try:
        with resolved.open("r", encoding="utf-8", errors="replace") as handle:
            return handle.read(max_chars)
    except OSError:
        return None


def _read_prompt_from_history_file(history_path: str | None) -> str | None:
    if not history_path or not str(history_path).strip():
        return None
    candidate = Path(str(history_path).strip())
    allowed_roots: list[Path] = []
    for root in (default_agent_runs_dir(), orin_paths().data):
        try:
            allowed_roots.append(root.resolve())
        except OSError:
            continue
    resolved: Path | None = None
    for base in allowed_roots:
        resolved = resolve_contained(candidate, base)
        if resolved is not None:
            break
    if resolved is None or not resolved.is_file():
        return None
    try:
        if resolved.stat().st_size > 2_000_000:
            return None
        data = json.loads(resolved.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, Mapping):
        return None
    meta = data.get("metadata")
    if isinstance(meta, Mapping):
        task = meta.get("task")
        if isinstance(task, str) and task.strip():
            return task.strip()[:8_000]
    messages = data.get("messages")
    if isinstance(messages, list):
        for msg in messages:
            if isinstance(msg, Mapping) and msg.get("role") == "user":
                content = msg.get("content")
                if isinstance(content, str) and content.strip():
                    return content.strip()[:8_000]
    return None


def _build_transcript_events_query(
    *,
    conversation_id: str,
    user_id: str,
    agent_id: str,
    scan_limit: int,
    before_id: int | None = None,
    after_id: int | None = None,
):
    """Build the bounded transcript query using ``+event_type`` on SQLite so ``(conversation_id, id)`` drives ORDER BY."""
    stmt = select(
        conversation_activity_events.c.id,
        conversation_activity_events.c.event_type,
        conversation_activity_events.c.summary,
        conversation_activity_events.c.payload,
        conversation_activity_events.c.created_at,
    ).where(
        conversation_activity_events.c.conversation_id == conversation_id,
        owner_eq(conversation_activity_events.c.user_id, user_id),
        conversation_activity_events.c.agent_id == agent_id,
        _NoIndex(conversation_activity_events.c.event_type).in_(TRANSCRIPT_EVENT_TYPES),
    )
    if after_id is not None:
        return (
            stmt.where(conversation_activity_events.c.id > int(after_id))
            .order_by(conversation_activity_events.c.id.asc())
            .limit(scan_limit + 1)
        )
    if before_id is not None:
        stmt = stmt.where(conversation_activity_events.c.id < int(before_id))
    return stmt.order_by(conversation_activity_events.c.id.desc()).limit(scan_limit + 1)


def get_agent_transcript(
    engine: Engine,
    conversation_id: str,
    user_id: str,
    agent_id: str,
    *,
    limit: int = 60,
    before_id: int | None = None,
    after_id: int | None = None,
    event_id: int | None = None,
    workspace_root: Path | str | None = None,
) -> dict[str, Any]:
    """Return lightweight paginated transcript entries + live health telemetry for a subagent."""
    ws_root = _resolve_conversation_workspace(
        engine,
        conversation_id,
        user_id,
        workspace_root=workspace_root,
    )

    clamped_limit = max(1, min(200, int(limit)))
    scan_limit = min(max(clamped_limit * 12, 240), 2_000)

    with engine.connect() as conn:
        ca_row = (
            conn.execute(
                select(conversation_agents).where(
                    conversation_agents.c.agent_id == agent_id,
                    conversation_agents.c.conversation_id == conversation_id,
                    conversation_agents.c.user_id == user_id,
                )
            )
            .mappings()
            .first()
        )
        run_row = None
        try:
            run_row = (
                conn.execute(
                    select(agent_runs).where(
                        agent_runs.c.agent_id == agent_id,
                        agent_runs.c.conversation_id == conversation_id,
                        agent_runs.c.user_id == user_id,
                    )
                )
                .mappings()
                .first()
            )
        except Exception:  # noqa: BLE001 - tolerate legacy schemas without agent_runs
            run_row = None

        usage_row = (
            conn.execute(
                select(conversation_agent_usage).where(
                    conversation_agent_usage.c.conversation_id == conversation_id,
                    conversation_agent_usage.c.agent_id == agent_id,
                    conversation_agent_usage.c.user_id == user_id,
                )
            )
            .mappings()
            .first()
        )

        live_entry = BACKGROUND_AGENTS.get(conversation_id, agent_id)
        if ca_row is None and run_row is None and live_entry is None:
            # Check if there is at least one activity event for this agent before returning 404.
            any_evt = conn.execute(
                select(conversation_activity_events.c.id)
                .where(
                    conversation_activity_events.c.conversation_id == conversation_id,
                    owner_eq(conversation_activity_events.c.user_id, user_id),
                    conversation_activity_events.c.agent_id == agent_id,
                )
                .limit(1)
            ).first()
            if any_evt is None:
                raise ApplicationNotFoundError(agent_id)

        is_incremental_or_single = after_id is not None or event_id is not None
        sent_evt = None
        recv_evt = None
        if not is_incremental_or_single:
            # Prompt lookup from earliest agent.message_sent event (fast bounded query)
            sent_evt = (
                conn.execute(
                    select(
                        conversation_activity_events.c.summary,
                        conversation_activity_events.c.payload,
                    )
                    .where(
                        conversation_activity_events.c.conversation_id == conversation_id,
                        owner_eq(conversation_activity_events.c.user_id, user_id),
                        conversation_activity_events.c.agent_id == agent_id,
                        conversation_activity_events.c.event_type == "agent.message_sent",
                    )
                    .order_by(conversation_activity_events.c.id.asc())
                    .limit(1)
                )
                .mappings()
                .first()
            )

            # Fallback result lookup from latest agent.message_received event
            recv_evt = (
                conn.execute(
                    select(
                        conversation_activity_events.c.summary,
                        conversation_activity_events.c.payload,
                    )
                    .where(
                        conversation_activity_events.c.conversation_id == conversation_id,
                        owner_eq(conversation_activity_events.c.user_id, user_id),
                        conversation_activity_events.c.agent_id == agent_id,
                        conversation_activity_events.c.event_type == "agent.message_received",
                    )
                    .order_by(conversation_activity_events.c.id.desc())
                    .limit(1)
                )
                .mappings()
                .first()
            )

        # Paginated or single-event query
        newest_id: int | None = None
        if event_id is not None:
            single = (
                conn.execute(
                    select(
                        conversation_activity_events.c.id,
                        conversation_activity_events.c.event_type,
                        conversation_activity_events.c.summary,
                        conversation_activity_events.c.payload,
                        conversation_activity_events.c.created_at,
                    ).where(
                        conversation_activity_events.c.id == int(event_id),
                        conversation_activity_events.c.conversation_id == conversation_id,
                        owner_eq(conversation_activity_events.c.user_id, user_id),
                        conversation_activity_events.c.agent_id == agent_id,
                    )
                )
                .mappings()
                .first()
            )
            if single is None:
                raise ApplicationNotFoundError(f"event:{event_id}")
            entries = [_format_single_event_row(single, max_output_chars=FULL_EVENT_OUTPUT_CHARS)]
            newest_id = int(entries[0]["id"])
            has_more = False
        else:
            stmt = _build_transcript_events_query(
                conversation_id=conversation_id,
                user_id=user_id,
                agent_id=agent_id,
                scan_limit=scan_limit,
                before_id=before_id,
                after_id=after_id,
            )
            if after_id is not None:
                raw_rows = list(conn.execute(stmt).mappings().all())
                more_in_db = len(raw_rows) > scan_limit
                raw_rows = raw_rows[:scan_limit]
                grouped_pairs = _coalesce_transcript_rows(raw_rows)
                has_more = more_in_db or len(grouped_pairs) > clamped_limit
                sliced = grouped_pairs[:clamped_limit]
            else:
                raw_rows = list(conn.execute(stmt).mappings().all())
                more_in_db = len(raw_rows) > scan_limit
                raw_rows = raw_rows[:scan_limit]
                raw_rows.reverse()
                grouped_pairs = _coalesce_transcript_rows(raw_rows)
                has_more = more_in_db or len(grouped_pairs) > clamped_limit
                sliced = grouped_pairs[-clamped_limit:]
            entries = [entry for entry, _ in sliced]
            newest_id = sliced[-1][1] if sliced else None

    # Live progress & health computation
    now_wall = datetime.now(UTC)
    live_snap = shared_progress_snapshot(engine, agent_id)
    if live_snap is None:
        tracker = BACKGROUND_AGENTS.get_progress_tracker(conversation_id)
        if tracker is not None:
            try:
                live_snap = tracker.snapshot(agent_id)
            except Exception:  # noqa: BLE001
                live_snap = None

    name = (
        (live_entry.name if live_entry and live_entry.name else None)
        or (str(ca_row["name"]) if ca_row and ca_row.get("name") else None)
        or (str(run_row["subagent_type"]) if run_row and run_row.get("subagent_type") else None)
        or agent_id
    )
    subagent_type = (
        (str(run_row["subagent_type"]) if run_row and run_row.get("subagent_type") else None)
        or (str(ca_row["role"]) if ca_row and ca_row.get("role") else None)
        or "general"
    )
    if live_entry is not None and live_entry.status in {"running", "stalled"}:
        state = live_entry.status
    elif run_row is not None and run_row.get("state"):
        state = str(run_row["state"])
    elif ca_row is not None and ca_row.get("state"):
        state = str(ca_row["state"])
    elif live_entry is not None:
        state = live_entry.status
    else:
        state = "idle"

    current_tool = live_snap.current_tool if live_snap is not None else None
    tool_calls = int(
        max(
            int(live_snap.tool_calls) if live_snap is not None else 0,
            int(run_row["tool_calls"]) if run_row and run_row.get("tool_calls") is not None else 0,
        )
    )
    input_tokens = int(
        max(
            int(live_snap.input_tokens) if live_snap is not None else 0,
            int(run_row["input_tokens"]) if run_row and run_row.get("input_tokens") is not None else 0,
            int(usage_row["input_tokens"]) if usage_row and usage_row.get("input_tokens") is not None else 0,
        )
    )
    output_tokens = int(
        max(
            int(live_snap.output_tokens) if live_snap is not None else 0,
            int(run_row["output_tokens"]) if run_row and run_row.get("output_tokens") is not None else 0,
            int(usage_row["output_tokens"]) if usage_row and usage_row.get("output_tokens") is not None else 0,
        )
    )
    model_id = (
        (str(run_row["model_id"]) if run_row and run_row.get("model_id") else None)
        or (str(ca_row["model_id"]) if ca_row and ca_row.get("model_id") else None)
        or (str(usage_row["model_id"]) if usage_row and usage_row.get("model_id") else None)
    )
    provider = (
        (str(run_row["provider"]) if run_row and run_row.get("provider") else None)
        or (str(ca_row["provider"]) if ca_row and ca_row.get("provider") else None)
        or (str(usage_row["provider"]) if usage_row and usage_row.get("provider") else None)
    )

    last_activity_dt: datetime | None = None
    idle_seconds: float | None = None
    if live_snap is not None and live_snap.last_activity_at is not None:
        last_activity_dt = _to_utc(live_snap.last_activity_at)
        if last_activity_dt is not None:
            idle_seconds = max(0.0, (now_wall - last_activity_dt).total_seconds())
    elif live_entry is not None and live_entry.status in {"running", "stalled"}:
        idle_seconds = max(0.0, time.monotonic() - max(live_entry.started_at, live_entry.last_activity_at))
        last_activity_dt = now_wall - timedelta(seconds=idle_seconds)
    elif run_row is not None and run_row.get("last_activity_at") is not None:
        last_activity_dt = _to_utc(run_row["last_activity_at"])
        if last_activity_dt is not None:
            idle_seconds = max(0.0, (now_wall - last_activity_dt).total_seconds())
    elif ca_row is not None and ca_row.get("updated_at") is not None:
        last_activity_dt = _to_utc(ca_row["updated_at"])
        if last_activity_dt is not None:
            idle_seconds = max(0.0, (now_wall - last_activity_dt).total_seconds())

    health, clean_idle = compute_subagent_health(
        state,
        idle_seconds=idle_seconds,
        current_tool=current_tool or (UNKNOWN_TOOL if live_entry is None else None),
    )

    # Resolve prompt text (skipped for incremental after_id polling & single-event lookups)
    prompt: str = ""
    if not is_incremental_or_single:
        if sent_evt is not None:
            sp = sent_evt.get("payload")
            if isinstance(sp, Mapping):
                for key in ("task", "prompt", "message", "content", "text"):
                    val = sp.get(key)
                    if isinstance(val, str) and val.strip():
                        prompt = val.strip()[:8_000]
                        break
            if not prompt and sent_evt.get("summary"):
                prompt = str(sent_evt["summary"]).strip()[:2_000]
        if not prompt and run_row is not None and run_row.get("history_path"):
            prompt = _read_prompt_from_history_file(str(run_row["history_path"])) or ""
        if not prompt and ca_row is not None and ca_row.get("role"):
            prompt = str(ca_row["role"])

    # Resolve output_file & result_text safely (file reads skipped for single-event lookups)
    output_file: str | None = None
    if live_entry is not None and live_entry.output_file:
        output_file = str(live_entry.output_file)
    elif run_row is not None and run_row.get("result_ref"):
        output_file = str(run_row["result_ref"])
    elif event_id is None:
        safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", agent_id)[:120] or "agent"
        candidate_rel = f".orin/agent-outputs/{safe_id}.md"
        if _safe_read_workspace_file(ws_root, candidate_rel, max_chars=1) is not None:
            output_file = candidate_rel

    result_text: str = ""
    if event_id is None:
        result_text = _safe_read_workspace_file(ws_root, output_file, max_chars=MAX_RESULT_TEXT_CHARS) or ""
        if not result_text and recv_evt is not None:
            rp = recv_evt.get("payload")
            if isinstance(rp, Mapping):
                for key in ("content", "report", "result", "message", "text"):
                    val = rp.get(key)
                    if isinstance(val, str) and val.strip():
                        result_text = val.strip()[:MAX_RESULT_TEXT_CHARS]
                        break
            if not result_text and recv_evt.get("summary"):
                result_text = str(recv_evt["summary"]).strip()[:4_000]
        if not result_text and live_entry is not None and live_entry.summary:
            result_text = str(live_entry.summary)

    oldest_id = int(entries[0]["id"]) if entries else None

    return {
        "conversation_id": conversation_id,
        "agent_id": agent_id,
        "name": name,
        "subagent_type": subagent_type,
        "state": state,
        "health": health,
        "idle_seconds": clean_idle,
        "current_tool": current_tool,
        "last_activity_at": last_activity_dt.isoformat() if last_activity_dt is not None else None,
        "tool_calls": tool_calls,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "model_id": model_id,
        "provider": provider,
        "prompt": prompt,
        "result_text": result_text,
        "output_file": output_file,
        "entries": entries,
        "has_more": has_more,
        "oldest_id": oldest_id,
        "newest_id": newest_id,
    }


def _load_process_manifest(ws_root: Path) -> tuple[Path | None, dict[str, dict[str, Any]]]:
    try:
        root_resolved = ws_root.resolve()
    except OSError:
        return None, {}
    manifest_path = resolve_contained(root_resolved / _PROCESS_MANIFEST_PATH, root_resolved)
    if manifest_path is None:
        return None, {}
    if not manifest_path.is_file():
        return manifest_path, {}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return manifest_path, {}
    if isinstance(data, list):
        out: dict[str, dict[str, Any]] = {}
        for item in data:
            if isinstance(item, Mapping) and item.get("pid") is not None:
                out[str(item["pid"])] = dict(item)
        return manifest_path, out
    if isinstance(data, Mapping):
        return manifest_path, {
            str(k): dict(v)
            for k, v in data.items()
            if isinstance(v, Mapping)
        }
    return manifest_path, {}


def _save_process_manifest_atomic(manifest_path: Path, manifest: Mapping[str, Mapping[str, Any]]) -> None:
    trimmed = dict(list(manifest.items())[-MAX_TRACKED_PROCESSES:])
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = manifest_path.parent / f".processes.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp_path.write_text(json.dumps(trimmed, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, manifest_path)


def _read_bounded_log_tail(ws_root: Path, log_path_value: Any) -> str:
    if not isinstance(log_path_value, str) or not log_path_value.strip():
        return ""
    raw = log_path_value.strip()
    try:
        root_resolved = ws_root.resolve()
        cand = Path(raw)
        target = cand if cand.is_absolute() else (root_resolved / raw)
        resolved = resolve_contained(target, root_resolved)
    except OSError:
        return ""
    if resolved is None or not resolved.is_file():
        return ""
    try:
        size = resolved.stat().st_size
        with resolved.open("rb") as handle:
            if size > MAX_TASK_TAIL_BYTES:
                handle.seek(size - MAX_TASK_TAIL_BYTES)
            raw_bytes = handle.read(MAX_TASK_TAIL_BYTES)
    except OSError:
        return ""
    text = raw_bytes.decode("utf-8", errors="replace")
    lines = text.splitlines()[-MAX_TASK_TAIL_LINES:]
    return redact_text("\n".join(lines))[-MAX_TASK_TAIL_BYTES:]


def _recorded_process_created(info: Mapping[str, Any]) -> tuple[bool, object]:
    """Read the recorded OS process creation token (``created`` from bash.py, fallback ``pid_created_at``)."""
    if "created" in info:
        return True, info.get("created")
    if "pid_created_at" in info:
        return True, info.get("pid_created_at")
    return False, None


_TERMINAL_TASK_STATUSES: frozenset[str] = frozenset({
    "stopped",
    "cancelled",
    "canceled",
    "exited",
    "completed",
    "failed",
})


def _task_liveness(pid: int, info: Mapping[str, Any]) -> tuple[bool, int | None]:
    polled = poll_background_popen(pid)
    if polled is not None:
        return False, int(polled)
    has_created, created = _recorded_process_created(info)
    if has_created:
        # Fail closed when a creation identity is recorded: never mistake a recycled PID as alive.
        if same_process(pid, created):
            return True, None
    else:
        recorded_status = str(info.get("status") or "").strip().lower()
        if recorded_status not in _TERMINAL_TASK_STATUSES:
            if _process_is_running(pid):
                return True, None
    raw_exit = info.get("exit_code")
    exit_code = int(raw_exit) if isinstance(raw_exit, int) and not isinstance(raw_exit, bool) else None
    return False, exit_code


def list_background_tasks(
    engine: Engine,
    conversation_id: str,
    user_id: str,
    *,
    workspace_root: Path | str | None = None,
    include_tails: bool = True,
) -> dict[str, Any]:
    """List background processes recorded in the conversation workspace's ``.orin/logs/processes.json``."""
    ws_root = _resolve_conversation_workspace(
        engine,
        conversation_id,
        user_id,
        workspace_root=workspace_root,
    )
    if ws_root is None or not ws_root.is_dir():
        return {"conversation_id": conversation_id, "processes": []}

    _, manifest = _load_process_manifest(ws_root)
    processes: list[dict[str, Any]] = []
    for key, info in manifest.items():
        entry_conv = str(info.get("conversation_id") or "").strip()
        if entry_conv and entry_conv != conversation_id:
            continue
        raw_pid = info.get("pid", key)
        try:
            pid = int(raw_pid)
        except (TypeError, ValueError):
            continue
        if pid <= 0:
            continue

        recorded_status = str(info.get("status") or "").strip().lower()
        finished_raw = info.get("finished_at") or info.get("stopped_at")
        if (
            not include_tails
            and recorded_status in _TERMINAL_TASK_STATUSES
            and bool(finished_raw)
        ):
            raw_exit = info.get("exit_code")
            alive = False
            exit_code = int(raw_exit) if isinstance(raw_exit, int) and not isinstance(raw_exit, bool) else None
        else:
            alive, exit_code = _task_liveness(pid, info)
        if alive:
            status = "running"
        elif recorded_status in {"stopped", "cancelled", "canceled"}:
            status = "stopped"
        else:
            status = "exited"

        command = redact_text(str(info.get("command") or "").strip())[:400]
        description = redact_text(str(info.get("description") or "").strip())[:200]
        label = (description or command or f"pid {pid}")[:120]
        log_path = str(info.get("log_path") or "").strip()[:512] or None
        tail_text = _read_bounded_log_tail(ws_root, log_path) if include_tails else ""
        processes.append({
            "pid": pid,
            "command": command,
            "label": label,
            "status": status,
            "exit_code": exit_code,
            "started_at": str(info.get("started_at") or "") or None,
            "finished_at": str(finished_raw or "") or None,
            "log_path": log_path,
            "tail": tail_text or None,
        })

    # Place running processes first, newest started_at first within each group
    processes.sort(key=lambda item: str(item.get("started_at") or ""), reverse=True)
    processes.sort(key=lambda item: 0 if item["status"] == "running" else 1)
    return {
        "conversation_id": conversation_id,
        "processes": processes,
    }


def stop_background_task(
    engine: Engine,
    conversation_id: str,
    user_id: str,
    pid: int,
    *,
    workspace_root: Path | str | None = None,
) -> dict[str, Any]:
    """Stop a background process ONLY if ``pid`` is registered in this conversation's manifest and matches its creation identity."""
    ws_root = _resolve_conversation_workspace(
        engine,
        conversation_id,
        user_id,
        workspace_root=workspace_root,
    )
    if ws_root is None or not ws_root.is_dir():
        raise ApplicationNotFoundError(f"background_task:{pid}")

    manifest_path, manifest = _load_process_manifest(ws_root)
    if manifest_path is None:
        raise ApplicationNotFoundError(f"background_task:{pid}")

    pid_int = int(pid)
    if pid_int <= 0:
        raise ApplicationNotFoundError(f"background_task:{pid}")

    matched_key: str | None = None
    matched_entry: dict[str, Any] | None = None
    for key, info in manifest.items():
        try:
            entry_pid = int(info.get("pid", key))
        except (TypeError, ValueError):
            continue
        if entry_pid != pid_int:
            continue
        entry_conv = str(info.get("conversation_id") or "").strip()
        if entry_conv and entry_conv != conversation_id:
            continue
        matched_key = key
        matched_entry = info
        break

    if matched_key is None or matched_entry is None:
        raise ApplicationNotFoundError(f"background_task:{pid_int}")

    _, created = _recorded_process_created(matched_entry)
    # Fail closed: kill_verified verifies the live OS creation timestamp before terminating, never killing a bare/recycled PID.
    terminated = kill_verified(pid_int, created)
    recorded_status = str(matched_entry.get("status") or "").strip().lower()
    if terminated:
        final_status = "stopped"
    elif recorded_status in {"stopped", "cancelled", "canceled"}:
        final_status = "stopped"
    else:
        final_status = "exited"

    now_iso = datetime.now(UTC).isoformat()
    updated_entry = dict(matched_entry)
    updated_entry["status"] = final_status
    if terminated or not updated_entry.get("finished_at"):
        updated_entry["finished_at"] = now_iso
    if terminated:
        updated_entry["stopped_at"] = now_iso
    updated_entry["exit_event_recorded"] = True
    manifest[matched_key] = updated_entry
    try:
        _save_process_manifest_atomic(manifest_path, manifest)
    except OSError:
        logger.warning("could not persist stopped status for pid %s at %s", pid_int, manifest_path, exc_info=True)

    return {
        "pid": pid_int,
        "stopped": terminated,
        "status": final_status,
    }


__all__ = [
    "DEFAULT_OUTPUT_PREVIEW_CHARS",
    "FULL_EVENT_OUTPUT_CHARS",
    "TRANSCRIPT_EVENT_TYPES",
    "get_agent_transcript",
    "list_background_tasks",
    "stop_background_task",
]
