"""HTTP routes for durable subagent runs listing and manual resumption (WS-B4, B-RF4)."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy import select, update

from agentos.agentic.agent_progress import shared_progress_snapshot
from agentos.agentic.agent_run_persistence import AgentRunRecorder, default_agent_runs_dir
from agentos.agentic.background_agents import BACKGROUND_AGENTS
from agentos.agentic.background_watchdog import UNKNOWN_TOOL, compute_subagent_health
from agentos.persistence.postgres.agent_runs import AgentRunRecord, AgentRunStore
from agentos.persistence.postgres.schema import (
    conversation_activity_events,
    conversation_agents,
    conversations,
)

from .security import AuthenticatedPrincipal


def _decode_payload(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _latest_task_labels_for_conversation(
    conn: Any,
    conversation_id: str,
    target_agent_ids: set[str],
    names_by_id: Mapping[str, str | None],
) -> dict[str, str]:
    """Resolve the latest task label sent to each subagent in one indexed query.

    Uses ``ix_conversation_activity_conv_type_id (conversation_id, event_type, id)``
    with reverse index scan and stops early once every requested ``agent_id`` matches
    via ``payload.to_agent_id``. Falls back to matching by recipient name only for
    events that omit ``to_agent_id`` and only for agents still unresolved by ID.
    """
    if not target_agent_ids:
        return {}

    stmt = (
        select(conversation_activity_events.c.payload)
        .where(
            conversation_activity_events.c.conversation_id == str(conversation_id),
            conversation_activity_events.c.event_type == "agent.message_sent",
        )
        .order_by(conversation_activity_events.c.id.desc())
    )
    labels_by_id: dict[str, str] = {}
    labels_by_name: dict[str, str] = {}
    result = conn.execute(stmt)
    try:
        for (raw_payload,) in result:
            payload = _decode_payload(raw_payload)
            if payload is None:
                continue
            if payload.get("state") == "injected" or payload.get("control_id"):
                continue
            label = str(payload.get("label") or "").strip()
            if not label:
                continue
            recipient_name = str(payload.get("recipient_name") or payload.get("agent_name") or "").strip()
            if recipient_name and label.lower() == recipient_name.lower():
                continue
            to_agent_id = str(payload.get("to_agent_id") or "").strip()
            if to_agent_id:
                if to_agent_id in target_agent_ids and to_agent_id not in labels_by_id:
                    labels_by_id[to_agent_id] = label
                    if len(labels_by_id) == len(target_agent_ids):
                        break
            elif recipient_name:
                key = recipient_name.lower()
                if key not in labels_by_name:
                    labels_by_name[key] = label
    finally:
        result.close()

    if labels_by_name and len(labels_by_id) < len(target_agent_ids):
        for aid in target_agent_ids:
            if aid in labels_by_id:
                continue
            raw_name = names_by_id.get(aid)
            name_key = str(raw_name).strip().lower() if raw_name else ""
            if name_key and name_key in labels_by_name:
                labels_by_id[aid] = labels_by_name[name_key]

    return labels_by_id


def _serialize_run(
    record: AgentRunRecord,
    *,
    live_progress: dict[str, Any] | None = None,
    agent_meta: dict[str, Any] | None = None,
    task_label: str | None = None,
    engine: Any = None,
) -> dict[str, Any]:
    now_wall = datetime.now(UTC)
    live_entry = BACKGROUND_AGENTS.get(record.conversation_id, record.agent_id)
    live_snap = shared_progress_snapshot(engine, record.agent_id) if engine is not None else None
    if live_snap is None:
        tracker = BACKGROUND_AGENTS.get_progress_tracker(record.conversation_id)
        if tracker is not None:
            try:
                live_snap = tracker.snapshot(record.agent_id)
            except Exception:  # noqa: BLE001
                live_snap = None

    effective_state = record.state
    if live_entry is not None and live_entry.status in {"running", "stalled"} and record.state in {"running", "stalled", "queued"}:
        effective_state = live_entry.status

    current_tool = live_snap.current_tool if live_snap is not None else None
    idle_seconds: float | None = None
    if live_snap is not None and live_snap.last_activity_at is not None:
        last_dt = live_snap.last_activity_at
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=UTC)
        idle_seconds = max(0.0, (now_wall - last_dt.astimezone(UTC)).total_seconds())
    elif live_entry is not None and live_entry.status in {"running", "stalled"}:
        import time as _time

        idle_seconds = max(0.0, _time.monotonic() - max(live_entry.started_at, live_entry.last_activity_at))
    elif isinstance(record.last_activity_at, datetime):
        last_dt = (
            record.last_activity_at.astimezone(UTC)
            if record.last_activity_at.tzinfo is not None
            else record.last_activity_at.replace(tzinfo=UTC)
        )
        idle_seconds = max(0.0, (now_wall - last_dt).total_seconds())

    health, clean_idle = compute_subagent_health(
        effective_state,
        idle_seconds=idle_seconds,
        current_tool=current_tool or (UNKNOWN_TOOL if live_entry is None else None),
    )
    name = (
        (live_entry.name if live_entry and live_entry.name else None)
        or (str(agent_meta.get("name")) if agent_meta and agent_meta.get("name") else None)
        or record.subagent_type
        or record.agent_id
    )
    clean_task_label = str(task_label).strip() if isinstance(task_label, str) and task_label.strip() else None
    description = clean_task_label or (str(agent_meta.get("role")) if agent_meta and agent_meta.get("role") else None)
    last_alert_iso: str | None = None
    if live_entry is not None and live_entry.last_watchdog_alert_at is not None:
        last_alert_iso = datetime.fromtimestamp(live_entry.last_watchdog_alert_at, tz=UTC).isoformat()

    out: dict[str, Any] = {
        "agent_id": record.agent_id,
        "user_id": record.user_id,
        "conversation_id": record.conversation_id,
        "turn_id": record.turn_id,
        "parent_agent_id": record.parent_agent_id,
        "name": name,
        "description": description,
        "subagent_type": record.subagent_type,
        "provider": record.provider,
        "model_id": record.model_id,
        "effort": record.effort,
        "state": effective_state,
        "health": health,
        "idle_seconds": clean_idle,
        "current_tool": current_tool,
        "last_watchdog_alert_at": last_alert_iso,
        "task_digest": record.task_digest,
        "history_path": record.history_path,
        "worktree_path": record.worktree_path,
        "pipeline_run_id": record.pipeline_run_id,
        "last_activity_at": record.last_activity_at.isoformat() if isinstance(record.last_activity_at, datetime) else record.last_activity_at,
        "tool_calls": max(record.tool_calls, int(live_snap.tool_calls) if live_snap is not None else 0),
        "input_tokens": max(record.input_tokens, int(live_snap.input_tokens) if live_snap is not None else 0),
        "output_tokens": max(record.output_tokens, int(live_snap.output_tokens) if live_snap is not None else 0),
        "cost_usd": record.cost_usd,
        "result_ref": record.result_ref,
        "created_at": record.created_at.isoformat() if isinstance(record.created_at, datetime) else record.created_at,
        "finished_at": record.finished_at.isoformat() if isinstance(record.finished_at, datetime) else record.finished_at,
        "stalled": effective_state == "stalled" or health == "stalled",
    }
    if live_progress:
        out.update(live_progress)
    return out


def _resolve_engine(app_port: Any) -> Any:
    store = getattr(app_port, "store", None)
    return getattr(store, "_engine", None) or getattr(app_port, "_engine", None)


def _conversation_owned(engine: Any, conversation_id: str, user_id: str) -> bool:
    with engine.connect() as conn:
        row = conn.execute(
            select(conversations.c.conversation_id).where(
                conversations.c.conversation_id == str(conversation_id),
                conversations.c.user_id == str(user_id),
            )
        ).first()
    return row is not None


def _dispatch_resume_turn(
    app_port: Any,
    run: AgentRunRecord,
    *,
    notice: str,
    task_hint: str = "",
) -> dict[str, Any]:
    """Dispatch deterministic background subagent resumption without injecting fake user chat messages (RT-B-05).

    Uses ``app_port.dispatch_agent_resume(run, notice=notice)`` when wired; otherwise relies on
    the durable ``agent_runs.state = 'queued'`` row consumed by ``ChatWorker.resume_queued_subagents()``
    which directly invokes ``TurnSession.resume_interrupted_subagent(agent_id)``.
    """
    del task_hint
    custom_dispatcher = getattr(app_port, "dispatch_agent_resume", None)
    if callable(custom_dispatcher):
        result = custom_dispatcher(run, notice=notice)
        if isinstance(result, dict):
            if result.get("dispatched") is False:
                raise RuntimeError("Custom agent resume dispatcher rejected the request.")
            return dict(result)
        return {"dispatched": True, "mode": "custom"}
    return {"dispatched": True, "mode": "worker_queue", "agent_id": run.agent_id}


def register_agent_run_routes(
    app: FastAPI,
    services: Any,
    principal_for: Callable[..., AuthenticatedPrincipal],
    require_port: Callable[[Any], Any],
    jsonable: Callable[[Any], Any],
) -> None:
    """Register ``GET /v1/conversations/{id}/agent-runs`` and ``POST /v1/conversations/{id}/agents/{agent_id}/resume``."""

    @app.get("/v1/conversations/{conversation_id}/agent-runs")
    async def list_conversation_agent_runs(
        conversation_id: str,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="conversation.read",
                resource_id=conversation_id,
                purpose="conversation.read",
            )
            app_port = require_port(services.conversation_application)
            engine = _resolve_engine(app_port)
            if engine is None or not _conversation_owned(engine, conversation_id, principal.user_id):
                return JSONResponse({"detail": "Conversation not found", "error_code": "NOT_FOUND"}, status_code=404)

            store = AgentRunStore(engine)
            rows = store.list_for_conversation(conversation_id, user_id=principal.user_id)
            meta_by_id: dict[str, dict[str, Any]] = {}
            task_labels_by_id: dict[str, str] = {}
            with engine.connect() as conn:
                ca_rows = conn.execute(
                    select(
                        conversation_agents.c.agent_id,
                        conversation_agents.c.name,
                        conversation_agents.c.role,
                    ).where(
                        conversation_agents.c.conversation_id == conversation_id,
                        conversation_agents.c.user_id == principal.user_id,
                    )
                ).mappings().all()
                for ca in ca_rows:
                    meta_by_id[str(ca["agent_id"])] = {"name": ca.get("name"), "role": ca.get("role")}
                if rows:
                    target_ids = {item.agent_id for item in rows}
                    names_by_id = {
                        aid: (str(meta["name"]) if meta.get("name") else None)
                        for aid, meta in meta_by_id.items()
                    }
                    task_labels_by_id = _latest_task_labels_for_conversation(
                        conn,
                        conversation_id,
                        target_ids,
                        names_by_id,
                    )
            serialized = [
                _serialize_run(
                    item,
                    agent_meta=meta_by_id.get(item.agent_id),
                    task_label=task_labels_by_id.get(item.agent_id),
                    engine=engine,
                )
                for item in rows
            ]
            return JSONResponse(
                jsonable(
                    {
                        "conversation_id": conversation_id,
                        "runs": serialized,
                    }
                ),
                status_code=200,
            )

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/agents/{agent_id}/resume", status_code=202)
    async def resume_conversation_agent_run(
        conversation_id: str,
        agent_id: str,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="conversation.send",
                resource_id=conversation_id,
                purpose="conversation.send",
            )
            app_port = require_port(services.conversation_application)
            engine = _resolve_engine(app_port)
            if engine is None or not _conversation_owned(engine, conversation_id, principal.user_id):
                return JSONResponse({"detail": "Conversation not found", "error_code": "NOT_FOUND"}, status_code=404)

            runs_dir = default_agent_runs_dir()
            recorder = AgentRunRecorder(engine, runs_dir=runs_dir)
            run = recorder.get(agent_id)
            if run is None or run.user_id != principal.user_id or run.conversation_id != conversation_id:
                return JSONResponse({"detail": "Agent run not found", "error_code": "NOT_FOUND"}, status_code=404)

            if run.state != "interrupted":
                return JSONResponse(
                    jsonable(
                        {
                            "detail": f"Agent run '{agent_id}' is in state '{run.state}' and cannot be resumed.",
                            "error_code": "AGENT_NOT_RESUMABLE",
                            "agent_id": agent_id,
                            "state": run.state,
                        }
                    ),
                    status_code=409,
                )

            now = datetime.now(UTC)
            # RT-B-13: atomic conditional state transition prevents concurrent double-resume.
            transitioned = recorder.store.transition_state(
                agent_id,
                from_state="interrupted",
                to_state="queued",
                last_activity_at=now,
            )
            if transitioned is None:
                latest = recorder.get(agent_id)
                latest_state = latest.state if latest is not None else run.state
                return JSONResponse(
                    jsonable(
                        {
                            "detail": f"Agent run '{agent_id}' is in state '{latest_state}' and cannot be resumed.",
                            "error_code": "AGENT_NOT_RESUMABLE",
                            "agent_id": agent_id,
                            "state": latest_state,
                        }
                    ),
                    status_code=409,
                )

            restored = recorder.restore_history(agent_id, history_path=run.history_path)
            notice = restored.resume_notice()
            task_hint = str(restored.metadata.get("task") or "")

            with engine.begin() as conn:
                conn.execute(
                    update(conversation_agents)
                    .where(
                        conversation_agents.c.agent_id == agent_id,
                        conversation_agents.c.conversation_id == conversation_id,
                        conversation_agents.c.user_id == principal.user_id,
                    )
                    .values(state="working", updated_at=now)
                )

            try:
                dispatch_info = _dispatch_resume_turn(app_port, transitioned, notice=notice, task_hint=task_hint)
            except Exception as exc:  # noqa: BLE001
                # RT-B-05: revert state back to 'interrupted' on dispatch failure so the run is never stuck in 'queued'.
                rollback_ts = datetime.now(UTC)
                recorder.store.touch(agent_id, state="interrupted", last_activity_at=rollback_ts)
                with engine.begin() as conn:
                    conn.execute(
                        update(conversation_agents)
                        .where(
                            conversation_agents.c.agent_id == agent_id,
                            conversation_agents.c.conversation_id == conversation_id,
                            conversation_agents.c.user_id == principal.user_id,
                        )
                        .values(state="interrupted", updated_at=rollback_ts)
                    )
                return JSONResponse(
                    jsonable(
                        {
                            "detail": f"Failed to dispatch resume for agent '{agent_id}': {exc}",
                            "error_code": "AGENT_RESUME_DISPATCH_FAILED",
                            "agent_id": agent_id,
                            "state": "interrupted",
                        }
                    ),
                    status_code=503,
                )

            return JSONResponse(
                jsonable(
                    {
                        "agent_id": agent_id,
                        "conversation_id": conversation_id,
                        "state": "queued",
                        "resumed": True,
                        "history_messages": len(restored.messages),
                        "history_corrupted": restored.corrupted,
                        "warning": restored.warning,
                        "notice": notice,
                        "dispatch": dispatch_info,
                    }
                ),
                status_code=202,
            )

        return await run_in_threadpool(_sync)


__all__ = ["register_agent_run_routes"]
