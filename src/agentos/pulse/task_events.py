"""Structured task-completion events (``pulse.task.finished``), 10-minute coalescence, and anti-spam reporting."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import UTC, datetime, timedelta
import hashlib
import json
import logging
import re
from typing import Any

from sqlalchemy import and_, desc, func, literal, or_, select, union_all
from sqlalchemy.engine import Engine

from agentos.persistence.postgres.schema import (
    conversation_activity_events,
    conversation_dispatches,
    conversation_events,
    conversation_messages,
    conversation_turn_steps,
    conversation_turns,
    conversations,
    pulse_events,
    pulse_instances,
    pulse_observation_cursors,
    users,
)
from agentos.redaction import redact_text

from .decision import is_in_quiet_hours
from .models import (
    DecisionScores,
    ObservationBatch,
    ObservationDelta,
    ProactivePacingConfig,
    PulseInstance,
    ReflectionProposal,
)
from .store import PulseStore

_LOGGER = logging.getLogger("agentos.pulse.task_events")

TASK_FINISHED_COLLECTOR_NAME = "task_finished"
COALESCENCE_WINDOW_SECONDS = 10 * 60
FAILURE_DEDUP_HOURS = 6
DEFAULT_MAX_DAILY_TASK_REPORTS = 12
_EXEMPT_TOOL_SOURCES = frozenset({"wakeup", "monitor", "subagent"})
_SILENT_STATUSES = frozenset({"cancelled", "canceled"})
_FAILURE_STATUSES = frozenset({"failed", "interrupted", "budget_exceeded"})
_WAITING_USER_STATUSES = frozenset({"waiting_user", "paused", "reconciliation_required"})
_SUCCESS_STATUSES = frozenset({"succeeded", "completed", "ok", "done"})
_URGENT_FAILURE_THRESHOLD = 3
PAUSED_TURN_MIN_AGE = timedelta(minutes=2)
PAUSED_TURN_MAX_AGE = timedelta(hours=24)
PAUSED_TURN_STATES: tuple[str, ...] = ("paused", "reconciliation_required")
_ACTIVE_TURN_STATES: frozenset[str] = frozenset({"queued", "starting", "running", "streaming", "pending"})
_PAUSED_REASON_LABELS_PT: Mapping[str, str] = {
    "PROVIDER_STREAM_INTERRUPTED": "a conexão com o modelo caiu no meio da resposta",
    "EFFECT_RECONCILIATION_REQUIRED": "uma ação externa ficou pendente de verificação antes de continuar",
    "PROVIDER_TIMEOUT": "o modelo demorou demais para responder",
    "PROVIDER_RETRY_EXHAUSTED": "o provedor falhou repetidas vezes durante a resposta",
    "PROVIDER_STREAM_FAILED": "houve uma falha inesperada na resposta do modelo",
    "NATIVE_LOOP_UNAVAILABLE": "o processo da ferramenta parou antes de concluir",
}
_PAUSED_REASON_LABELS_EN: Mapping[str, str] = {
    "PROVIDER_STREAM_INTERRUPTED": "the model connection dropped mid-response",
    "EFFECT_RECONCILIATION_REQUIRED": "an external action needs verification before continuing",
    "PROVIDER_TIMEOUT": "the model timed out before finishing",
    "PROVIDER_RETRY_EXHAUSTED": "the provider failed repeatedly during the turn",
    "PROVIDER_STREAM_FAILED": "the model stream failed unexpectedly",
    "NATIVE_LOOP_UNAVAILABLE": "the tool process stopped before finishing",
}
_CODE_ONLY_RE = re.compile(r"^[A-Z0-9_:-]{3,}$")
# Task reports need no LLM, so an exhausted daily token budget must not silence them.
TASK_REPORT_PULSE_STATUSES = ("active", "quota_limited")
# For a quota-limited Pulse a full page is always "ready": it may hold only silent events hiding a reportable one,
# and there is no regular cycle to move past it. An active Pulse has one, and waking it early would cost LLM calls.
_READINESS_PAGE_SIZE = 50
_CODE_BLOCK_RE = re.compile(r"```[\s\S]*?```")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_WS_RE = re.compile(r"\s+")

# Returns the message for these finished items, or None to use the Zero-LLM template.
TaskReportComposer = Callable[[Sequence[Mapping[str, Any]]], str | None]


def _utcnow(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    return now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)


def _ensure_utc(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
        except ValueError:
            return None
    return None


def _hash_text(text: str | None) -> str:
    norm = _WS_RE.sub(" ", str(text or "").strip().lower())
    if not norm:
        return ""
    return hashlib.sha256(norm.encode("utf-8", errors="replace")).hexdigest()[:24]


def _is_auto_paused_failure(ev: Mapping[str, Any]) -> bool:
    status = str(ev.get("status") or "").strip().lower()
    return bool(ev.get("auto_paused")) and status in _FAILURE_STATUSES


def _is_urgent_task_event(ev: Mapping[str, Any]) -> bool:
    """Return True when an event requires immediate delivery (auto-pause, urgent/scheduled wake, blocked, or repeated failure)."""
    if bool(ev.get("auto_paused")) or bool(ev.get("urgent")):
        return True
    status = str(ev.get("status") or "").strip().lower()
    if status in _WAITING_USER_STATUSES:
        return True
    if status in _FAILURE_STATUSES and int(ev.get("consecutive_failures") or 0) >= _URGENT_FAILURE_THRESHOLD:
        return True
    return False


def _is_silently_dropped_event(ev: Mapping[str, Any]) -> bool:
    status = str(ev.get("status") or "succeeded").strip().lower()
    if status in _SILENT_STATUSES:
        return True
    source = str(ev.get("source") or "schedule").strip().lower()
    sched_source = str(ev.get("schedule_source") or "").strip().lower()
    if bool(ev.get("report_requested")):
        return False
    # A subagent answers to the session that started it, which handles its failure; the person hears from that session.
    if source == "subagent":
        return True
    return sched_source in _EXEMPT_TOOL_SOURCES and status not in _FAILURE_STATUSES


def _parse_json_mapping(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, Mapping):
                return dict(loaded)
        except ValueError:
            return {}
    return {}


def _parse_str_tuple(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, (list, tuple)):
        return tuple(str(x).strip() for x in raw if str(x).strip())
    if isinstance(raw, str) and raw.strip():
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, list):
                return tuple(str(x).strip() for x in loaded if str(x).strip())
        except ValueError:
            return ()
    return ()


def _db_dt(engine: Engine, value: datetime) -> datetime:
    utc_val = _utcnow(value)
    if engine.dialect.name == "sqlite":
        return utc_val.replace(tzinfo=None)
    return utc_val


def _format_paused_turn_reason(
    code: str | None,
    message: str | None,
    *,
    is_pt: bool = True,
) -> str:
    """Turn a pause/reconciliation code or message into a short plain-language explanation."""
    clean_code = str(code or "").strip().upper()
    labels = _PAUSED_REASON_LABELS_PT if is_pt else _PAUSED_REASON_LABELS_EN
    clean_msg = _WS_RE.sub(" ", redact_text(str(message or "")).strip()).strip().rstrip(".")
    if clean_msg and not _CODE_ONLY_RE.fullmatch(clean_msg):
        lower_msg = clean_msg.lower()
        if is_pt and lower_msg in {"aguardando reconciliação de efeito externo", "aguardando reconciliacao de efeito externo"}:
            return labels["EFFECT_RECONCILIATION_REQUIRED"]
        if len(clean_msg) > 180:
            clean_msg = clean_msg[:179].rstrip() + "…"
        return clean_msg[0].lower() + clean_msg[1:] if len(clean_msg) > 1 and clean_msg[0].isupper() and not clean_msg[:2].isupper() else clean_msg
    if clean_code and clean_code in labels:
        return labels[clean_code]
    if is_pt:
        return "ocorreu um erro ou interrupção e ela precisa de confirmação para continuar"
    return "an error or interruption occurred and it needs confirmation to continue"


def _event_matches_turn(
    ev_row: Mapping[str, Any],
    *,
    turn_id: str,
    assistant_message_id: str | None,
) -> bool:
    payload = _parse_json_mapping(ev_row.get("payload"))
    ev_turn_id = str(payload.get("turn_id") or "").strip()
    if ev_turn_id:
        return ev_turn_id == turn_id
    ev_msg_id = str(ev_row.get("message_id") or "").strip()
    if assistant_message_id and ev_msg_id:
        return ev_msg_id == assistant_message_id
    return False


def _is_auto_resume_reason(raw: Any) -> bool:
    val = str(raw or "").strip().lower()
    return val == "worker_auto_resumed" or "auto_resume" in val


def find_stalled_paused_turns(
    engine: Engine,
    *,
    user_id: str,
    scoped_project_ids: Sequence[str] = (),
    exclude_turn_ids: Collection[str] = (),
    exclude_conversation_id: str | None = None,
    now: datetime | None = None,
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Find person-initiated turns stuck in ``paused``/``reconciliation_required`` for 2m..24h.

    Excludes Pulse/subagent/scheduled turns, turns already resumed (including automatic
    worker resumes), conversations that started running again, and turns outside
    ``scoped_project_ids``.
    """
    uid = str(user_id or "").strip()
    if not uid:
        return []
    utc_now = _utcnow(now)
    min_updated = utc_now - PAUSED_TURN_MAX_AGE
    max_updated = utc_now - PAUSED_TURN_MIN_AGE
    excluded = {str(t).strip() for t in exclude_turn_ids if str(t).strip()}
    scoped = tuple(str(p).strip() for p in scoped_project_ids if str(p).strip())
    excluded_cid = str(exclude_conversation_id or "").strip() or None

    with engine.connect() as conn:
        stmt = (
            select(
                conversation_turns.c.id.label("turn_row_id"),
                conversation_turns.c.turn_id,
                conversation_turns.c.conversation_id,
                conversation_turns.c.assistant_message_id,
                conversation_turns.c.state.label("turn_state"),
                conversation_turns.c.updated_at,
                conversations.c.title.label("conversation_title"),
                conversations.c.project_id,
                conversations.c.state.label("conversation_state"),
                conversations.c.mode.label("conversation_mode"),
                conversation_dispatches.c.state.label("dispatch_state"),
                conversation_dispatches.c.last_error.label("dispatch_last_error"),
            )
            .select_from(
                conversation_turns.join(
                    conversations,
                    (conversations.c.conversation_id == conversation_turns.c.conversation_id)
                    & (conversations.c.user_id == uid),
                ).outerjoin(
                    conversation_dispatches,
                    conversation_dispatches.c.turn_id == conversation_turns.c.turn_id,
                )
            )
            .where(
                conversation_turns.c.user_id == uid,
                conversation_turns.c.state.in_(PAUSED_TURN_STATES),
                conversation_turns.c.initiator_kind == "person",
                conversation_turns.c.scheduled_by_schedule_id.is_(None),
                conversations.c.mode.notin_(("pulse", "subagent")),
                conversation_turns.c.updated_at >= _db_dt(engine, min_updated),
                conversation_turns.c.updated_at <= _db_dt(engine, max_updated),
            )
            .order_by(conversation_turns.c.updated_at.asc())
            .limit(max(1, int(limit)) * 3)
        )
        if scoped:
            stmt = stmt.where(conversations.c.project_id.in_(scoped))
        if excluded_cid:
            stmt = stmt.where(conversations.c.conversation_id != excluded_cid)
        rows = conn.execute(stmt).mappings().all()
        if not rows:
            return []

        candidates: list[dict[str, Any]] = []
        for row in rows:
            turn_id = str(row["turn_id"])
            if turn_id in excluded:
                continue
            updated_dt = _ensure_utc(row.get("updated_at"))
            if updated_dt is None or updated_dt > max_updated or updated_dt < min_updated:
                continue
            conv_state = str(row.get("conversation_state") or "").strip().lower()
            if conv_state in _ACTIVE_TURN_STATES:
                continue
            dispatch_state = str(row.get("dispatch_state") or "").strip().lower()
            if dispatch_state and dispatch_state not in PAUSED_TURN_STATES:
                continue
            if _is_auto_resume_reason(row.get("dispatch_last_error")):
                continue
            candidates.append({**dict(row), "_updated_dt": updated_dt})

        if not candidates:
            return []

        conv_ids = sorted({str(c["conversation_id"]) for c in candidates})
        turn_ids = [str(c["turn_id"]) for c in candidates]

        # Check if any candidate conversation has another active turn or a newer turn.
        sibling_rows = (
            conn.execute(
                select(
                    conversation_turns.c.id,
                    conversation_turns.c.turn_id,
                    conversation_turns.c.conversation_id,
                    conversation_turns.c.state,
                ).where(
                    conversation_turns.c.user_id == uid,
                    conversation_turns.c.conversation_id.in_(conv_ids),
                )
            )
            .mappings()
            .all()
        )
        active_convs: set[str] = set()
        max_row_id_by_conv: dict[str, int] = {}
        for srow in sibling_rows:
            cid = str(srow["conversation_id"])
            sid = int(srow["id"])
            if cid not in max_row_id_by_conv or sid > max_row_id_by_conv[cid]:
                max_row_id_by_conv[cid] = sid
            sstate = str(srow.get("state") or "").strip().lower()
            if sstate in _ACTIVE_TURN_STATES:
                active_convs.add(cid)

        # Fetch reconciliation / resume events for candidate conversations.
        ev_rows = (
            conn.execute(
                select(
                    conversation_events.c.id,
                    conversation_events.c.conversation_id,
                    conversation_events.c.event_type,
                    conversation_events.c.message_id,
                    conversation_events.c.payload,
                    conversation_events.c.created_at,
                )
                .where(
                    conversation_events.c.user_id == uid,
                    conversation_events.c.conversation_id.in_(conv_ids),
                    conversation_events.c.event_type.in_(("turn.reconciliation_required", "turn.resumed")),
                )
                .order_by(conversation_events.c.id.asc())
            )
            .mappings()
            .all()
        )
        events_by_conv: dict[str, list[Mapping[str, Any]]] = {}
        for erow in ev_rows:
            events_by_conv.setdefault(str(erow["conversation_id"]), []).append(erow)

        # Fetch auto-resume steps so turns resumed by the worker are never alerted.
        step_rows = (
            conn.execute(
                select(
                    conversation_turn_steps.c.turn_id,
                    conversation_turn_steps.c.payload,
                    conversation_turn_steps.c.created_at,
                ).where(
                    conversation_turn_steps.c.user_id == uid,
                    conversation_turn_steps.c.turn_id.in_(turn_ids),
                    conversation_turn_steps.c.kind == "queued_input",
                )
            )
            .mappings()
            .all()
        )
        latest_auto_resume_step: dict[str, datetime] = {}
        for st_row in step_rows:
            st_payload = _parse_json_mapping(st_row.get("payload"))
            if _is_auto_resume_reason(st_payload.get("resume_reason")):
                st_dt = _ensure_utc(st_row.get("created_at"))
                if st_dt is not None:
                    tid = str(st_row["turn_id"])
                    prev = latest_auto_resume_step.get(tid)
                    if prev is None or st_dt > prev:
                        latest_auto_resume_step[tid] = st_dt

        # Fetch fallback activity summaries for reason extraction when needed.
        act_rows = (
            conn.execute(
                select(
                    conversation_activity_events.c.turn_id,
                    conversation_activity_events.c.summary,
                    conversation_activity_events.c.payload,
                )
                .where(
                    conversation_activity_events.c.user_id == uid,
                    conversation_activity_events.c.turn_id.in_(turn_ids),
                    conversation_activity_events.c.event_type == "turn.failed",
                )
                .order_by(conversation_activity_events.c.id.desc())
            )
            .mappings()
            .all()
        )
        activity_by_turn: dict[str, Mapping[str, Any]] = {}
        for arow in act_rows:
            tid = str(arow["turn_id"])
            if tid not in activity_by_turn:
                activity_by_turn[tid] = arow

    results: list[dict[str, Any]] = []
    for cand in candidates:
        cid = str(cand["conversation_id"])
        tid = str(cand["turn_id"])
        row_id = int(cand["turn_row_id"])
        updated_dt: datetime = cand["_updated_dt"]
        asst_msg_id = str(cand.get("assistant_message_id") or "").strip() or None

        if cid in active_convs:
            continue
        if max_row_id_by_conv.get(cid, row_id) > row_id:
            continue

        last_reconcile_id = 0
        last_reconcile_dt: datetime | None = None
        last_reconcile_payload: dict[str, Any] = {}
        last_resumed_id = 0
        last_resumed_dt: datetime | None = None
        for erow in events_by_conv.get(cid, ()):
            if not _event_matches_turn(erow, turn_id=tid, assistant_message_id=asst_msg_id):
                continue
            eid = int(erow["id"])
            edt = _ensure_utc(erow.get("created_at"))
            etype = str(erow.get("event_type") or "")
            if etype == "turn.reconciliation_required":
                if eid >= last_reconcile_id:
                    last_reconcile_id = eid
                    last_reconcile_dt = edt
                    last_reconcile_payload = _parse_json_mapping(erow.get("payload"))
            elif etype == "turn.resumed":
                if eid >= last_resumed_id:
                    last_resumed_id = eid
                    last_resumed_dt = edt

        # Skip if the turn was resumed (by worker auto-resume or person) and has not re-paused since.
        if last_resumed_id > last_reconcile_id:
            continue
        if last_resumed_dt is not None and (last_reconcile_dt is None or last_resumed_dt >= last_reconcile_dt):
            continue
        auto_step_dt = latest_auto_resume_step.get(tid)
        if auto_step_dt is not None:
            latest_pause_dt = max(updated_dt, last_reconcile_dt) if last_reconcile_dt is not None else updated_dt
            if auto_step_dt >= latest_pause_dt:
                continue

        act = activity_by_turn.get(tid)
        act_payload = _parse_json_mapping(act.get("payload")) if act is not None else {}
        error_code = str(
            last_reconcile_payload.get("code")
            or cand.get("dispatch_last_error")
            or act_payload.get("error_code")
            or ""
        ).strip()
        raw_message = str(
            last_reconcile_payload.get("message")
            or act_payload.get("message")
            or (act.get("summary") if act is not None else "")
            or ""
        ).strip()
        reason_pt = _format_paused_turn_reason(error_code, raw_message, is_pt=True)
        reason_en = _format_paused_turn_reason(error_code, raw_message, is_pt=False)
        conv_title = str(cand.get("conversation_title") or "Conversa").strip()[:120] or "Conversa"
        project_id = str(cand["project_id"]).strip() if cand.get("project_id") else None
        paused_minutes = max(2, int((utc_now - updated_dt).total_seconds() // 60))

        results.append(
            {
                "source": "paused_turn",
                "turn_id": tid,
                "turn_row_id": row_id,
                "conversation_id": cid,
                "assistant_message_id": asst_msg_id,
                "project_id": project_id,
                "title": conv_title,
                "status": str(cand.get("turn_state") or "paused").strip().lower(),
                "urgent": True,
                "error_code": error_code,
                "error_redacted": reason_pt,
                "reason_pt": reason_pt,
                "reason_en": reason_en,
                "paused_minutes": paused_minutes,
                "occurred_at": updated_dt.isoformat(),
            }
        )
        if len(results) >= max(1, int(limit)):
            break

    return results


def is_paused_turn_still_stalled(
    engine: Engine,
    *,
    user_id: str,
    conversation_id: str,
    turn_id: str,
    now: datetime | None = None,
) -> bool:
    """Re-verify right before delivery that a paused turn has not resumed or been superseded."""
    uid = str(user_id or "").strip()
    cid = str(conversation_id or "").strip()
    tid = str(turn_id or "").strip()
    if not uid or not cid or not tid:
        return False
    utc_now = _utcnow(now)
    with engine.connect() as conn:
        row = (
            conn.execute(
                select(
                    conversation_turns.c.id.label("turn_row_id"),
                    conversation_turns.c.state.label("turn_state"),
                    conversation_turns.c.assistant_message_id,
                    conversation_turns.c.updated_at,
                    conversations.c.state.label("conversation_state"),
                    conversation_dispatches.c.state.label("dispatch_state"),
                    conversation_dispatches.c.last_error.label("dispatch_last_error"),
                )
                .select_from(
                    conversation_turns.join(
                        conversations,
                        (conversations.c.conversation_id == conversation_turns.c.conversation_id)
                        & (conversations.c.user_id == uid),
                    ).outerjoin(
                        conversation_dispatches,
                        conversation_dispatches.c.turn_id == conversation_turns.c.turn_id,
                    )
                )
                .where(
                    conversation_turns.c.user_id == uid,
                    conversation_turns.c.conversation_id == cid,
                    conversation_turns.c.turn_id == tid,
                )
                .limit(1)
            )
            .mappings()
            .first()
        )
        if row is None:
            return False
        if str(row.get("turn_state") or "").strip().lower() not in PAUSED_TURN_STATES:
            return False
        if str(row.get("conversation_state") or "").strip().lower() in _ACTIVE_TURN_STATES:
            return False
        dispatch_state = str(row.get("dispatch_state") or "").strip().lower()
        if dispatch_state and dispatch_state not in PAUSED_TURN_STATES:
            return False
        if _is_auto_resume_reason(row.get("dispatch_last_error")):
            return False

        row_id = int(row["turn_row_id"])
        other_running_or_newer = conn.execute(
            select(conversation_turns.c.id)
            .where(
                conversation_turns.c.user_id == uid,
                conversation_turns.c.conversation_id == cid,
                or_(
                    conversation_turns.c.state.in_(tuple(_ACTIVE_TURN_STATES)),
                    conversation_turns.c.id > row_id,
                ),
            )
            .limit(1)
        ).first()
        if other_running_or_newer is not None:
            return False

        asst_msg_id = str(row.get("assistant_message_id") or "").strip() or None
        ev_rows = (
            conn.execute(
                select(
                    conversation_events.c.id,
                    conversation_events.c.event_type,
                    conversation_events.c.message_id,
                    conversation_events.c.payload,
                    conversation_events.c.created_at,
                )
                .where(
                    conversation_events.c.user_id == uid,
                    conversation_events.c.conversation_id == cid,
                    conversation_events.c.event_type.in_(("turn.reconciliation_required", "turn.resumed")),
                )
                .order_by(conversation_events.c.id.asc())
            )
            .mappings()
            .all()
        )
        last_reconcile_id = 0
        last_reconcile_dt: datetime | None = None
        last_resumed_id = 0
        last_resumed_dt: datetime | None = None
        for erow in ev_rows:
            if not _event_matches_turn(erow, turn_id=tid, assistant_message_id=asst_msg_id):
                continue
            eid = int(erow["id"])
            edt = _ensure_utc(erow.get("created_at"))
            etype = str(erow.get("event_type") or "")
            if etype == "turn.reconciliation_required" and eid >= last_reconcile_id:
                last_reconcile_id = eid
                last_reconcile_dt = edt
            elif etype == "turn.resumed" and eid >= last_resumed_id:
                last_resumed_id = eid
                last_resumed_dt = edt
        if last_resumed_id > last_reconcile_id:
            return False
        if last_resumed_dt is not None and (last_reconcile_dt is None or last_resumed_dt >= last_reconcile_dt):
            return False

        updated_dt = _ensure_utc(row.get("updated_at")) or utc_now
        step_rows = (
            conn.execute(
                select(
                    conversation_turn_steps.c.payload,
                    conversation_turn_steps.c.created_at,
                ).where(
                    conversation_turn_steps.c.user_id == uid,
                    conversation_turn_steps.c.turn_id == tid,
                    conversation_turn_steps.c.kind == "queued_input",
                )
            )
            .mappings()
            .all()
        )
        latest_pause_dt = max(updated_dt, last_reconcile_dt) if last_reconcile_dt is not None else updated_dt
        for st_row in step_rows:
            st_payload = _parse_json_mapping(st_row.get("payload"))
            if _is_auto_resume_reason(st_payload.get("resume_reason")):
                st_dt = _ensure_utc(st_row.get("created_at"))
                if st_dt is not None and st_dt >= latest_pause_dt:
                    return False

    return True


def _lookup_last_assistant_message(
    engine: Engine,
    *,
    user_id: str,
    conversation_id: str | None,
    turn_id: str | None,
) -> str:
    if not conversation_id:
        return ""
    try:
        with engine.connect() as conn:
            if turn_id:
                row = (
                    conn.execute(
                        select(conversation_messages.c.content)
                        .where(
                            conversation_messages.c.user_id == user_id,
                            conversation_messages.c.conversation_id == conversation_id,
                            conversation_messages.c.turn_id == turn_id,
                            conversation_messages.c.role == "assistant",
                        )
                        .order_by(desc(conversation_messages.c.sequence))
                        .limit(1)
                    )
                    .mappings()
                    .first()
                )
                if row and str(row.get("content") or "").strip():
                    return str(row["content"])
            row = (
                conn.execute(
                    select(conversation_messages.c.content)
                    .where(
                        conversation_messages.c.user_id == user_id,
                        conversation_messages.c.conversation_id == conversation_id,
                        conversation_messages.c.role == "assistant",
                    )
                    .order_by(desc(conversation_messages.c.sequence))
                    .limit(1)
                )
                .mappings()
                .first()
            )
            return str(row["content"]) if row and row.get("content") else ""
    except Exception:
        return ""


def extract_final_sentences(text: str | None, *, min_sentences: int = 2, max_sentences: int = 4, max_chars: int = 420) -> str:
    """Extract the closing 2-4 clean sentences from an assistant turn output."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    no_code = _CODE_BLOCK_RE.sub(" ", raw)
    # Prefer the last non-empty paragraph(s) so we capture the final conclusion/outcome
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", no_code) if p.strip()]
    tail_text = " ".join(paragraphs[-2:]) if len(paragraphs) >= 2 else (paragraphs[0] if paragraphs else no_code)
    clean = _WS_RE.sub(" ", tail_text.replace("`", "")).strip()
    if not clean:
        return ""
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(clean) if s.strip()]
    if not sentences:
        return clean[:max_chars]
    selected = sentences[-max_sentences:]
    if len(selected) < min_sentences and len(sentences) >= min_sentences:
        selected = sentences[-min_sentences:]
    joined = " ".join(selected).strip()
    if len(joined) <= max_chars:
        return joined
    return joined[: max(1, max_chars - 1)].rstrip() + "…"


def emit_pulse_task_finished(
    engine: Engine,
    *,
    user_id: str,
    source: str,
    title: str,
    status: str,
    conversation_id: str | None = None,
    turn_id: str | None = None,
    schedule_id: str | None = None,
    goal_id: str | None = None,
    pipeline_run_id: str | None = None,
    agent_id: str | None = None,
    error: str | None = None,
    result_text: str | None = None,
    result_hash: str | None = None,
    schedule_source: str | None = None,
    is_recurring: bool = False,
    report_requested: bool = False,
    urgent: bool = False,
    auto_paused: bool = False,
    consecutive_failures: int = 0,
    ensure_primary_if_missing: bool = False,
    now: datetime | None = None,
) -> list[int]:
    """Emit ``pulse.task.finished`` for the user's primary Pulse (active or quota-limited) and wake a cycle.

    Strictly non-blocking (Zero LLM in caller process); safe to call from chat worker,
    goal controller, pipeline engine, and subagent runner.
    """
    uid = str(user_id or "").strip()
    if not uid:
        return []
    utc_now = _utcnow(now)

    with engine.connect() as conn:
        pulse_rows = (
            conn.execute(
                select(pulse_instances.c.pulse_id, pulse_instances.c.is_primary)
                .where(
                    pulse_instances.c.user_id == uid,
                    pulse_instances.c.status.in_(TASK_REPORT_PULSE_STATUSES),
                    pulse_instances.c.autonomy_level > 0,
                )
                .order_by(desc(pulse_instances.c.is_primary), pulse_instances.c.created_at.asc())
                .limit(1)
            )
            .mappings()
            .all()
        )
        has_any_pulse = bool(pulse_rows)
        user_inactive = False
        if not has_any_pulse and ensure_primary_if_missing:
            existing_any = conn.execute(
                select(pulse_instances.c.pulse_id)
                .where(pulse_instances.c.user_id == uid)
                .limit(1)
            ).scalar_one_or_none()
            has_any_pulse = existing_any is not None
            if not has_any_pulse:
                active_flag = conn.execute(
                    select(users.c.active)
                    .where(users.c.user_id == uid)
                    .limit(1)
                ).scalar_one_or_none()
                if active_flag is False:
                    user_inactive = True

    store = PulseStore(engine)
    if not pulse_rows:
        if ensure_primary_if_missing and not has_any_pulse and not user_inactive:
            try:
                bootstrapped = store.ensure_primary(uid)
                if bootstrapped.status == "active" and int(bootstrapped.autonomy_level) > 0:
                    # Seed Discord chat mirror cursor at 0 for freshly bootstrapped Pulses so
                    # transient Discord failures on the very first scheduled run can still fall back.
                    if "last_event_id" not in (store.get_cursor(bootstrapped.pulse_id, "discord_chat_mirror") or {}):
                        store.set_cursor(
                            uid,
                            bootstrapped.pulse_id,
                            "discord_chat_mirror",
                            {"last_event_id": 0, "initialized_at": utc_now.isoformat()},
                            last_delta_count=0,
                        )
                    pulse_rows = [{"pulse_id": bootstrapped.pulse_id, "is_primary": True}]
            except Exception:
                _LOGGER.debug("Could not auto-bootstrap primary Pulse for user %s", uid, exc_info=True)
        if not pulse_rows:
            _LOGGER.info(
                "No Pulse available to report finished task: user=%s source=%s schedule=%s turn=%s status=%s",
                uid,
                source,
                schedule_id,
                turn_id,
                status,
            )
            return []

    raw_result = str(result_text or "").strip()
    if not raw_result and conversation_id:
        raw_result = _lookup_last_assistant_message(
            engine,
            user_id=uid,
            conversation_id=conversation_id,
            turn_id=turn_id,
        )
    if raw_result:
        raw_result = redact_text(raw_result).strip()
    clean_error = redact_text(str(error)).strip()[:240] if error and str(error).strip() else None
    computed_hash = str(result_hash or "").strip() or _hash_text(raw_result or clean_error or status)
    excerpt = extract_final_sentences(raw_result, min_sentences=2, max_sentences=4, max_chars=520)
    clean_title = _WS_RE.sub(" ", str(title or "").strip())[:160] or (
        schedule_id or goal_id or pipeline_run_id or agent_id or source
    )

    payload: dict[str, Any] = {
        "source": str(source or "schedule").strip().lower(),
        "schedule_id": str(schedule_id).strip() if schedule_id else None,
        "goal_id": str(goal_id).strip() if goal_id else None,
        "pipeline_run_id": str(pipeline_run_id).strip() if pipeline_run_id else None,
        "agent_id": str(agent_id).strip() if agent_id else None,
        "title": clean_title,
        "conversation_id": str(conversation_id).strip() if conversation_id else None,
        "turn_id": str(turn_id).strip() if turn_id else None,
        "status": str(status or "succeeded").strip().lower(),
        "error_redacted": clean_error,
        "result_hash": computed_hash,
        "result_excerpt": excerpt,
        "result_tail": raw_result[-2400:] if len(raw_result) > 800 else "",
        "schedule_source": str(schedule_source or "").strip().lower() or None,
        "is_recurring": bool(is_recurring),
        "report_requested": bool(report_requested),
        "urgent": bool(urgent),
        "auto_paused": bool(auto_paused),
        "consecutive_failures": max(0, int(consecutive_failures or 0)),
        "occurred_at": utc_now.isoformat(),
    }

    event_ids: list[int] = []
    for prow in pulse_rows:
        pid = str(prow["pulse_id"])
        rec = store.emit_event(
            uid,
            pid,
            "pulse.task.finished",
            payload,
            created_at=utc_now,
        )
        event_ids.append(rec.id)

    return event_ids


def _cursor_and_events_ready(
    cursor: Mapping[str, Any],
    unseen_events: list[tuple[Mapping[str, Any], datetime]],
    *,
    quiet_hours: Mapping[str, Any] | None,
    utc_now: datetime,
) -> bool:
    """Return True iff a Pulse has task events ready to flush NOW (window closed, quiet hours ended, or urgent)."""
    in_quiet = is_in_quiet_hours(quiet_hours, utc_now)

    # 0) Suppressed failures waiting for the daily cap window to open again.
    # MINOR: Do NOT wake every 3s while a coalescence window is still pending;
    # the collector attaches suppressed failures when that window flushes, and
    # only emits a standalone summary when ``pending_window_events`` is empty.
    pending = cursor.get("pending_window_events")
    has_pending_window = isinstance(pending, list) and bool(pending)
    suppressed_failures = int(cursor.get("suppressed_failures_count") or 0)
    if suppressed_failures > 0 and not in_quiet and not has_pending_window:
        cutoff_24h = utc_now - timedelta(hours=24)
        daily_cap = max(1, int(cursor.get("daily_cap") or DEFAULT_MAX_DAILY_TASK_REPORTS))
        recent_count = sum(
            1
            for ts_str in (cursor.get("delivered_timestamps_24h") or [])
            if (parsed := _ensure_utc(ts_str)) is not None and parsed >= cutoff_24h
        )
        if recent_count < daily_cap:
            return True

    # 1) Deferred events from quiet hours are ready as soon as quiet hours end.
    deferred = cursor.get("deferred_events")
    if isinstance(deferred, list) and deferred and not in_quiet:
        return True

    # 2) Pending coalescence window already buffered in cursor.
    if has_pending_window:
        if any(isinstance(ev, Mapping) and _is_auto_paused_failure(ev) for ev in pending):
            return True
        if not in_quiet and any(isinstance(ev, Mapping) and _is_urgent_task_event(ev) for ev in pending):
            return True
        flush_at = _ensure_utc(cursor.get("window_flush_at"))
        if flush_at is not None and utc_now >= flush_at and not in_quiet:
            return True

    # 3) New unconsumed events in pulse_events.
    earliest_non_urgent: datetime | None = None
    for payload, created_dt in unseen_events:
        if _is_silently_dropped_event(payload):
            continue
        if _is_urgent_task_event(payload):
            # Only auto-paused failures wake during quiet hours; all other urgent events wait for quiet hours to end.
            if _is_auto_paused_failure(payload) or not in_quiet:
                return True
        if in_quiet:
            continue
        ev_dt = _ensure_utc(payload.get("occurred_at")) or created_dt
        if earliest_non_urgent is None or ev_dt < earliest_non_urgent:
            earliest_non_urgent = ev_dt

    if earliest_non_urgent is not None:
        window_close = earliest_non_urgent + timedelta(seconds=COALESCENCE_WINDOW_SECONDS)
        if utc_now >= window_close:
            return True
    return False


def has_pending_task_finished_events(
    engine: Engine,
    store: PulseStore,
    pulse_id: str,
    user_id: str,
    *,
    quota_limited: bool = False,
    quiet_hours: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> bool:
    """Return True iff ``pulse_id`` has ``pulse.task.finished`` events ready to flush now."""
    utc_now = _utcnow(now)
    cursor = store.get_cursor(pulse_id, TASK_FINISHED_COLLECTOR_NAME)
    if _cursor_and_events_ready(cursor, [], quiet_hours=quiet_hours, utc_now=utc_now):
        return True
    last_event_id = int(cursor.get("last_event_id") or 0)
    with engine.connect() as conn:
        rows = (
            conn.execute(
                select(
                    pulse_events.c.id,
                    pulse_events.c.payload_json,
                    pulse_events.c.created_at,
                )
                .where(
                    pulse_events.c.user_id == user_id,
                    pulse_events.c.pulse_id == pulse_id,
                    pulse_events.c.event_type == "pulse.task.finished",
                    pulse_events.c.id > last_event_id,
                )
                .order_by(pulse_events.c.id.asc())
                .limit(_READINESS_PAGE_SIZE)
            )
            .mappings()
            .all()
        )
    if quota_limited and len(rows) >= _READINESS_PAGE_SIZE:
        return True
    unseen: list[tuple[Mapping[str, Any], datetime]] = []
    for row in rows:
        payload = _parse_json_mapping(row.get("payload_json"))
        created_dt = _ensure_utc(row.get("created_at")) or utc_now
        unseen.append((payload, created_dt))
    if _cursor_and_events_ready(cursor, unseen, quiet_hours=quiet_hours, utc_now=utc_now):
        return True

    # Also wake immediately when a person-initiated conversation turn has been paused by error >= 2 min.
    if not is_in_quiet_hours(quiet_hours, utc_now):
        with engine.connect() as conn:
            prow = (
                conn.execute(
                    select(
                        pulse_instances.c.scoped_project_ids_json,
                        pulse_instances.c.primary_conversation_id,
                    ).where(
                        pulse_instances.c.pulse_id == pulse_id,
                        pulse_instances.c.user_id == user_id,
                    )
                )
                .mappings()
                .first()
            )
        scoped_projects = _parse_str_tuple(prow.get("scoped_project_ids_json")) if prow else ()
        primary_cid = str(prow.get("primary_conversation_id") or "").strip() or None if prow else None
        notified_paused = {
            str(k).strip()
            for k in (cursor.get("notified_paused_turns") or {}).keys()
            if str(k).strip()
        }
        if find_stalled_paused_turns(
            engine,
            user_id=user_id,
            scoped_project_ids=scoped_projects,
            exclude_turn_ids=notified_paused,
            exclude_conversation_id=primary_cid,
            now=utc_now,
            limit=1,
        ):
            return True
    return False


def has_any_pending_pulse_task_events(engine: Engine, *, now: datetime | None = None) -> bool:
    """Lightweight poll used by the 3s scheduler loop to wake a Pulse when a window closes or an urgent failure occurs.

    Step 1 (1 lightweight query): fetch only active/quota-limited Pulse cursors + quiet hours — NO ``pulse_events`` rows.
      If any Pulse already has a ready cursor buffer (closed window, ended quiet hours, or suppressed failures),
      return True immediately in 1 query.
    Step 2 (1 lightweight aggregate query): filter ``pulse_events`` strictly by ``id > last_event_id`` IN SQL
      unioned with a lightweight count of stalled paused person turns (2m..24h) — NEVER loading ``payload_json``.
      In the common idle case (even with 1000+ historical consumed events), Step 2 returns 0 rows and exits.
    Step 3 (only when unseen events or paused turns actually exist): bounded inspection.
    """
    utc_now = _utcnow(now)
    with engine.connect() as conn:
        # Query 1: Cursors + quiet hours + scope only (no pulse_events join).
        pulse_rows = (
            conn.execute(
                select(
                    pulse_instances.c.pulse_id,
                    pulse_instances.c.user_id,
                    pulse_instances.c.status,
                    pulse_instances.c.quiet_hours_json,
                    pulse_instances.c.scoped_project_ids_json,
                    pulse_instances.c.primary_conversation_id,
                    pulse_observation_cursors.c.cursor_json,
                )
                .select_from(
                    pulse_instances.outerjoin(
                        pulse_observation_cursors,
                        (pulse_observation_cursors.c.pulse_id == pulse_instances.c.pulse_id)
                        & (pulse_observation_cursors.c.user_id == pulse_instances.c.user_id)
                        & (pulse_observation_cursors.c.collector_name == TASK_FINISHED_COLLECTOR_NAME),
                    )
                )
                .where(
                    pulse_instances.c.status.in_(TASK_REPORT_PULSE_STATUSES),
                    pulse_instances.c.autonomy_level > 0,
                )
            )
            .mappings()
            .all()
        )
        if not pulse_rows:
            return False

        limited_ids = {str(row["pulse_id"]) for row in pulse_rows if row["status"] == "quota_limited"}
        pulse_meta: dict[str, tuple[str, Mapping[str, Any] | None, dict[str, Any], int]] = {}
        awake_pulses_by_user: dict[str, list[tuple[tuple[str, ...], str | None, set[str]]]] = {}
        for row in pulse_rows:
            pid = str(row["pulse_id"])
            uid = str(row["user_id"])
            qh = _parse_json_mapping(row.get("quiet_hours_json")) or None
            cursor = _parse_json_mapping(row.get("cursor_json"))
            if _cursor_and_events_ready(cursor, [], quiet_hours=qh, utc_now=utc_now):
                return True
            last_event_id = int(cursor.get("last_event_id") or 0)
            pulse_meta[pid] = (uid, qh, cursor, last_event_id)
            if not is_in_quiet_hours(qh, utc_now):
                scoped = _parse_str_tuple(row.get("scoped_project_ids_json"))
                primary_cid = str(row.get("primary_conversation_id") or "").strip() or None
                notified_paused = {
                    str(k).strip()
                    for k in (cursor.get("notified_paused_turns") or {}).keys()
                    if str(k).strip()
                }
                awake_pulses_by_user.setdefault(uid, []).append((scoped, primary_cid, notified_paused))

        # Query 2: Lightweight aggregate strictly filtered by id > last_event_id in SQL, zero payload_json,
        # unioned with person-initiated paused turns (2m..24h) so idle checks remain exactly 2 SQL queries.
        per_pulse_filters = [
            and_(
                pulse_events.c.pulse_id == pid,
                pulse_events.c.user_id == uid,
                pulse_events.c.id > last_id,
            )
            for pid, (uid, _qh, _cur, last_id) in pulse_meta.items()
        ]
        task_agg_stmt = (
            select(
                literal("task_event").label("row_kind"),
                pulse_events.c.pulse_id.label("key_id"),
                func.count(pulse_events.c.id).label("unseen_count"),
            )
            .where(
                pulse_events.c.event_type == "pulse.task.finished",
                or_(*per_pulse_filters),
            )
            .group_by(pulse_events.c.pulse_id)
        )
        if awake_pulses_by_user:
            paused_agg_stmt = (
                select(
                    literal("paused_turn").label("row_kind"),
                    conversation_turns.c.user_id.label("key_id"),
                    func.count(conversation_turns.c.id).label("unseen_count"),
                )
                .select_from(
                    conversation_turns.join(
                        conversations,
                        (conversations.c.conversation_id == conversation_turns.c.conversation_id)
                        & (conversations.c.user_id == conversation_turns.c.user_id),
                    )
                )
                .where(
                    conversation_turns.c.user_id.in_(sorted(awake_pulses_by_user.keys())),
                    conversation_turns.c.state.in_(PAUSED_TURN_STATES),
                    conversation_turns.c.initiator_kind == "person",
                    conversation_turns.c.scheduled_by_schedule_id.is_(None),
                    conversations.c.mode.notin_(("pulse", "subagent")),
                    conversation_turns.c.updated_at >= _db_dt(engine, utc_now - PAUSED_TURN_MAX_AGE),
                    conversation_turns.c.updated_at <= _db_dt(engine, utc_now - PAUSED_TURN_MIN_AGE),
                )
                .group_by(conversation_turns.c.user_id)
            )
            agg_rows = conn.execute(union_all(task_agg_stmt, paused_agg_stmt)).mappings().all()
        else:
            agg_rows = conn.execute(task_agg_stmt).mappings().all()
        if not agg_rows:
            return False

        # Query 3 (only for pulses/users that actually have unseen events or paused turns): bounded inspection.
        paused_user_ids: list[str] = []
        for agg in agg_rows:
            row_kind = str(agg.get("row_kind") or "task_event")
            if int(agg.get("unseen_count") or 0) <= 0:
                continue
            if row_kind == "paused_turn":
                paused_user_ids.append(str(agg["key_id"]))
                continue
            pid = str(agg["key_id"])
            meta = pulse_meta.get(pid)
            if meta is None:
                continue
            uid, qh, cursor, last_event_id = meta
            ev_rows = (
                conn.execute(
                    select(
                        pulse_events.c.payload_json,
                        pulse_events.c.created_at,
                    )
                    .where(
                        pulse_events.c.user_id == uid,
                        pulse_events.c.pulse_id == pid,
                        pulse_events.c.event_type == "pulse.task.finished",
                        pulse_events.c.id > last_event_id,
                    )
                    .order_by(pulse_events.c.id.asc())
                    .limit(_READINESS_PAGE_SIZE)
                )
                .mappings()
                .all()
            )
            if pid in limited_ids and len(ev_rows) >= _READINESS_PAGE_SIZE:
                return True
            unseen: list[tuple[Mapping[str, Any], datetime]] = []
            for erow in ev_rows:
                payload = _parse_json_mapping(erow.get("payload_json"))
                created_dt = _ensure_utc(erow.get("created_at")) or utc_now
                unseen.append((payload, created_dt))
            if _cursor_and_events_ready(cursor, unseen, quiet_hours=qh, utc_now=utc_now):
                return True

    for uid in paused_user_ids:
        for scoped, primary_cid, notified_paused in awake_pulses_by_user.get(uid, ()):
            if find_stalled_paused_turns(
                engine,
                user_id=uid,
                scoped_project_ids=scoped,
                exclude_turn_ids=notified_paused,
                exclude_conversation_id=primary_cid,
                now=utc_now,
                limit=1,
            ):
                return True
    return False


class TaskFinishedCollector:
    """Collect ``pulse.task.finished`` events with true cross-cycle 10-minute coalescence and anti-spam rules."""

    name = TASK_FINISHED_COLLECTOR_NAME

    def collect(
        self,
        engine: Engine,
        pulse: PulseInstance,
        cursor: Mapping[str, Any],
        *,
        now: datetime | None = None,
    ) -> tuple[list[ObservationDelta], dict[str, Any]]:
        utc_now = _utcnow(now)
        last_event_id = int(cursor.get("last_event_id") or 0)
        last_result_hashes: dict[str, str] = dict(cursor.get("last_result_hashes") or {})
        failure_notified_at: dict[str, str] = dict(cursor.get("failure_notified_at") or {})
        notified_paused_turns: dict[str, str] = {
            str(k).strip(): str(v)
            for k, v in (cursor.get("notified_paused_turns") or {}).items()
            if str(k).strip()
        }
        paused_prune_cutoff = utc_now - timedelta(days=7)
        notified_paused_turns = {
            k: v
            for k, v in notified_paused_turns.items()
            if (parsed := _ensure_utc(v)) is None or parsed >= paused_prune_cutoff
        }
        deferred_events: list[dict[str, Any]] = [
            dict(item) for item in (cursor.get("deferred_events") or []) if isinstance(item, Mapping)
        ]
        # Filtered again: a version with looser rules may have buffered events that are silent now.
        pending_window_events: list[dict[str, Any]] = [
            dict(item)
            for item in (cursor.get("pending_window_events") or [])
            if isinstance(item, Mapping) and not _is_silently_dropped_event(item)
        ]
        window_flush_at = _ensure_utc(cursor.get("window_flush_at"))
        suppressed_failures_count = max(0, int(cursor.get("suppressed_failures_count") or 0))
        suppressed_failure_titles: list[str] = [
            str(t).strip()[:80]
            for t in (cursor.get("suppressed_failure_titles") or [])
            if isinstance(t, str) and str(t).strip()
        ][:8]
        delivered_history_raw = cursor.get("delivered_timestamps_24h") or []
        cutoff_24h = utc_now - timedelta(hours=24)
        delivered_timestamps: list[str] = []
        for ts_str in delivered_history_raw:
            parsed = _ensure_utc(ts_str)
            if parsed is not None and parsed >= cutoff_24h:
                delivered_timestamps.append(parsed.isoformat())

        with engine.connect() as conn:
            rows = (
                conn.execute(
                    select(
                        pulse_events.c.id,
                        pulse_events.c.payload_json,
                        pulse_events.c.created_at,
                    )
                    .where(
                        pulse_events.c.user_id == pulse.user_id,
                        pulse_events.c.pulse_id == pulse.pulse_id,
                        pulse_events.c.event_type == "pulse.task.finished",
                        pulse_events.c.id > last_event_id,
                    )
                    .order_by(pulse_events.c.id.asc())
                    .limit(100)
                )
                .mappings()
                .all()
            )

        incoming: list[dict[str, Any]] = []
        max_seen_id = last_event_id
        for row in rows:
            ev_id = int(row["id"])
            if ev_id > max_seen_id:
                max_seen_id = ev_id
            payload = _parse_json_mapping(row.get("payload_json"))
            if not payload:
                continue
            payload["_event_id"] = ev_id
            if not payload.get("occurred_at"):
                created_dt = _ensure_utc(row.get("created_at")) or utc_now
                payload["occurred_at"] = created_dt.isoformat()
            incoming.append(payload)

        all_candidates: list[dict[str, Any]] = [*deferred_events, *incoming]
        in_quiet = is_in_quiet_hours(pulse.quiet_hours, utc_now)
        pacing = ProactivePacingConfig.from_pulse(pulse)
        daily_cap = max(1, int(pacing.max_daily_task_reports or DEFAULT_MAX_DAILY_TASK_REPORTS))

        next_deferred: list[dict[str, Any]] = []
        newly_accepted: list[dict[str, Any]] = []

        for ev in all_candidates:
            source = str(ev.get("source") or "schedule").strip().lower()
            status = str(ev.get("status") or "succeeded").strip().lower()
            is_failure = status in _FAILURE_STATUSES
            is_waiting = status in _WAITING_USER_STATUSES
            auto_paused = bool(ev.get("auto_paused"))
            is_recurring = bool(ev.get("is_recurring"))
            report_requested = bool(ev.get("report_requested"))

            # M4 + Anti-spam rule 1: silently drop cancelled events, unrequested wakeup/monitor completions and
            # everything about subagents (failures included).
            if _is_silently_dropped_event(ev):
                continue

            # M2: Hold non-auto-paused events during quiet hours BEFORE mutating dedup state
            # (last_result_hashes / failure_notified_at) so deferred events are never dropped on wake.
            if in_quiet and not (is_failure and auto_paused):
                next_deferred.append(ev)
                continue

            entity_id = (
                str(ev.get("schedule_id") or ev.get("goal_id") or ev.get("pipeline_run_id") or ev.get("agent_id") or "").strip()
                or str(ev.get("conversation_id") or ev.get("title") or "task")
            )
            entity_key = f"{source}:{entity_id}"

            # Anti-spam rule 2: recurring schedule without explicit report_requested only notifies when result_hash changed, failed, or blocked
            rhash = str(ev.get("result_hash") or "").strip()
            if source == "schedule" and is_recurring and not is_failure and not is_waiting and not report_requested:
                prev_hash = last_result_hashes.get(entity_key)
                if rhash:
                    last_result_hashes[entity_key] = rhash
                if prev_hash is not None and rhash and prev_hash == rhash:
                    continue
            elif rhash:
                last_result_hashes[entity_key] = rhash

            # Anti-spam rule 3: repeated failure with same error only re-notifies after 6h
            # (except auto_paused or explicit report_requested user/cron schedules).
            if is_failure and not auto_paused and not report_requested:
                err_sig = _hash_text(str(ev.get("error_redacted") or status))
                fail_key = f"{entity_key}:{err_sig}"
                prev_fail_dt = _ensure_utc(failure_notified_at.get(fail_key))
                if prev_fail_dt is not None and (utc_now - prev_fail_dt) < timedelta(hours=FAILURE_DEDUP_HOURS):
                    continue
                failure_notified_at[fail_key] = utc_now.isoformat()

            newly_accepted.append(ev)

        # M1: True cross-cycle 10-minute coalescence window.
        # Buffer accepted events until ``first_event_occurred_at + COALESCENCE_WINDOW_SECONDS`` unless
        # an urgent event forces immediate flush. During quiet hours, ONLY auto_paused failures flush
        # while non-auto-paused pending items remain buffered until quiet hours end.
        combined_window: list[dict[str, Any]] = [*pending_window_events, *newly_accepted]
        deltas: list[ObservationDelta] = []
        next_pending_window: list[dict[str, Any]] = []
        next_window_flush_at: datetime | None = None

        if combined_window:
            earliest_dt: datetime | None = None
            for ev in combined_window:
                ev_dt = _ensure_utc(ev.get("occurred_at")) or utc_now
                if earliest_dt is None or ev_dt < earliest_dt:
                    earliest_dt = ev_dt
            computed_flush_at = (earliest_dt or utc_now) + timedelta(seconds=COALESCENCE_WINDOW_SECONDS)
            effective_flush_at = (
                min(window_flush_at, computed_flush_at)
                if window_flush_at is not None
                else computed_flush_at
            )
            has_urgent = any(_is_urgent_task_event(ev) for ev in combined_window)
            if in_quiet:
                flush_items = [ev for ev in combined_window if _is_auto_paused_failure(ev)]
                held_items = [ev for ev in combined_window if not _is_auto_paused_failure(ev)]
                should_flush = bool(flush_items)
                if held_items:
                    next_pending_window = held_items[-50:]
                    next_window_flush_at = effective_flush_at
            else:
                flush_items = combined_window
                should_flush = has_urgent or (utc_now >= effective_flush_at)

            if not should_flush:
                next_pending_window = combined_window[-50:]
                next_window_flush_at = effective_flush_at
            else:
                has_failure = any(str(i.get("status") or "").lower() in _FAILURE_STATUSES for i in flush_items)
                has_waiting = any(str(i.get("status") or "").lower() in _WAITING_USER_STATUSES for i in flush_items)
                has_auto_pause = any(_is_auto_paused_failure(i) for i in flush_items)
                has_flush_urgent = any(_is_urgent_task_event(i) for i in flush_items)
                has_explicit_schedule_report = any(
                    str(i.get("source") or "").strip().lower() == "schedule" and bool(i.get("report_requested"))
                    for i in flush_items
                )
                if (
                    has_auto_pause
                    or has_waiting
                    or has_explicit_schedule_report
                    or len(delivered_timestamps) < daily_cap
                ):
                    delivered_timestamps.append(utc_now.isoformat())
                    first = flush_items[0]
                    first_dt = _ensure_utc(first.get("occurred_at")) or utc_now
                    bucket_id = int(first_dt.timestamp() // COALESCENCE_WINDOW_SECONDS)
                    event_ids = [int(i.get("_event_id") or 0) for i in flush_items]
                    group_key = f"task_group:{bucket_id}:{'-'.join(str(x) for x in event_ids[:8])}"
                    summary = (
                        f"{len(flush_items)} task(s) finished: "
                        + ", ".join(str(i.get("title") or "task")[:60] for i in flush_items[:4])
                    )
                    attached_suppressed = suppressed_failures_count
                    attached_suppressed_titles = list(suppressed_failure_titles)
                    suppressed_failures_count = 0
                    suppressed_failure_titles = []
                    deltas.append(
                        ObservationDelta(
                            collector_name=self.name,
                            kind="task_finished_group",
                            summary=summary[:400],
                            source_ref=group_key,
                            tainted=False,
                            topic_tags=("task", "failure" if (has_failure or attached_suppressed > 0) else "completed"),
                            occurred_at=first_dt,
                            metadata={
                                "group_key": group_key,
                                "bucket_id": bucket_id,
                                "items": flush_items,
                                "has_failure": has_failure or attached_suppressed > 0,
                                "has_auto_pause": has_auto_pause,
                                "has_urgent": has_flush_urgent,
                                "suppressed_failures_count": attached_suppressed,
                                "suppressed_failure_titles": attached_suppressed_titles,
                            },
                        )
                    )
                elif has_failure:
                    # MINOR: Daily cap MUST NOT drop failures silently — roll excess failures into a
                    # compact counter so the next permitted report appends "e mais N falhas".
                    failed_items = [
                        i for i in flush_items if str(i.get("status") or "").lower() in _FAILURE_STATUSES
                    ]
                    suppressed_failures_count += len(failed_items)
                    for fi in failed_items:
                        ftitle = str(fi.get("title") or "").strip()[:80]
                        if ftitle and ftitle not in suppressed_failure_titles and len(suppressed_failure_titles) < 8:
                            suppressed_failure_titles.append(ftitle)
        elif suppressed_failures_count > 0 and not in_quiet and len(delivered_timestamps) < daily_cap:
            # Flush rolled-up suppressed failures as a single concise summary once daily cap opens up.
            delivered_timestamps.append(utc_now.isoformat())
            bucket_id = int(utc_now.timestamp() // COALESCENCE_WINDOW_SECONDS)
            group_key = f"task_suppressed_failures:{bucket_id}:{suppressed_failures_count}"
            attached_suppressed = suppressed_failures_count
            attached_suppressed_titles = list(suppressed_failure_titles)
            suppressed_failures_count = 0
            suppressed_failure_titles = []
            deltas.append(
                ObservationDelta(
                    collector_name=self.name,
                    kind="task_finished_group",
                    summary=f"{attached_suppressed} suppressed task failure(s) rolled up after daily cap.",
                    source_ref=group_key,
                    tainted=False,
                    topic_tags=("task", "failure"),
                    occurred_at=utc_now,
                    metadata={
                        "group_key": group_key,
                        "bucket_id": bucket_id,
                        "items": [],
                        "has_failure": True,
                        "has_auto_pause": False,
                        "suppressed_only": True,
                        "suppressed_failures_count": attached_suppressed,
                        "suppressed_failure_titles": attached_suppressed_titles,
                    },
                )
            )

        # Detect person-initiated turns stalled in paused/reconciliation_required (2m..24h)
        # and route them through the exact same Zero-LLM deterministic urgent task-report channel.
        if not in_quiet:
            paused_items = find_stalled_paused_turns(
                engine,
                user_id=pulse.user_id,
                scoped_project_ids=pulse.scoped_project_ids,
                exclude_turn_ids=notified_paused_turns.keys(),
                exclude_conversation_id=pulse.primary_conversation_id,
                now=utc_now,
                limit=10,
            )
            for p_item in paused_items:
                p_tid = str(p_item["turn_id"])
                notified_paused_turns[p_tid] = utc_now.isoformat()
                p_dt = _ensure_utc(p_item.get("occurred_at")) or utc_now
                p_group_key = f"paused_turn:{p_tid}"
                deltas.append(
                    ObservationDelta(
                        collector_name=self.name,
                        kind="task_finished_group",
                        summary=f"Paused turn in {p_item['title']}: {p_item['reason_pt']}"[:400],
                        source_ref=p_group_key,
                        tainted=False,
                        project_id=p_item.get("project_id"),
                        topic_tags=("conversation", "paused_turn", "reconciliation"),
                        occurred_at=p_dt,
                        metadata={
                            "group_key": p_group_key,
                            "items": [p_item],
                            "has_failure": False,
                            "has_auto_pause": False,
                            "has_urgent": True,
                            "paused_turn": True,
                            "suppressed_failures_count": 0,
                            "suppressed_failure_titles": [],
                        },
                    )
                )

        # Cap cursor maps to keep JSON compact
        if len(last_result_hashes) > 300:
            last_result_hashes = dict(list(last_result_hashes.items())[-300:])
        if len(failure_notified_at) > 300:
            failure_notified_at = dict(list(failure_notified_at.items())[-300:])
        if len(notified_paused_turns) > 500:
            notified_paused_turns = dict(list(notified_paused_turns.items())[-500:])
        if len(next_deferred) > 50:
            next_deferred = next_deferred[-50:]
        if len(delivered_timestamps) > 200:
            delivered_timestamps = delivered_timestamps[-200:]

        return deltas, {
            "last_event_id": max_seen_id,
            "last_result_hashes": last_result_hashes,
            "failure_notified_at": failure_notified_at,
            "notified_paused_turns": notified_paused_turns,
            "deferred_events": next_deferred,
            "pending_window_events": next_pending_window,
            "window_flush_at": next_window_flush_at.isoformat() if next_window_flush_at is not None else None,
            "delivered_timestamps_24h": delivered_timestamps,
            "suppressed_failures_count": suppressed_failures_count,
            "suppressed_failure_titles": suppressed_failure_titles[:8],
            "daily_cap": daily_cap,
        }


def _status_label(status: str, *, is_pt: bool) -> str:
    if status == "budget_exceeded":
        return "limite atingido" if is_pt else "budget exceeded"
    if status in _FAILURE_STATUSES:
        return "falhou" if is_pt else "failed"
    if status in {"paused", "reconciliation_required"}:
        return "pausada / reconciliação" if is_pt else "paused / reconciliation"
    if status in _WAITING_USER_STATUSES:
        return "esperando sua resposta" if is_pt else "waiting for reply"
    if status in _SUCCESS_STATUSES:
        return "concluída" if is_pt else "completed"
    return f"status {status}" if is_pt else status


def _problems_first(items: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return sorted(items, key=lambda i: str(i.get("status") or "succeeded").strip().lower() in _SUCCESS_STATUSES)


def _hidden_problems(ordered: Sequence[Mapping[str, Any]], *, is_pt: bool) -> str:
    """What to say about the failures and questions that did not fit in the message."""
    hidden = sum(str(i.get("status") or "succeeded").strip().lower() not in _SUCCESS_STATUSES for i in ordered[6:])
    if not hidden:
        return ""
    return f"e mais {hidden} com problema" if is_pt else f"and {hidden} more with a problem"


def _report_footer(items: Sequence[Mapping[str, Any]], *, is_pt: bool) -> str:
    """Links to the conversations plus the real status of what did not go well, whatever the composed text says."""
    parts: list[str] = []
    ordered = _problems_first(items)
    for item in ordered[:6]:
        status = str(item.get("status") or "succeeded").strip().lower()
        label = "" if status in _SUCCESS_STATUSES else _status_label(status, is_pt=is_pt)
        if _is_auto_paused_failure(item):
            label = "agenda pausada após falhas seguidas" if is_pt else "schedule paused after repeated failures"
        conv_id = str(item.get("conversation_id") or "").strip()
        name = "Abrir conversa" if is_pt else "Open conversation"
        if len(items) > 1:
            name = re.sub(r"[\[\]()*_`]", "", str(item.get("title") or name))[:48].strip() or name
        if conv_id:
            parts.append(f"[{name}](/chats/{conv_id})" + (f" ({label})" if label else ""))
        elif label:
            parts.append(f"{name} ({label})" if len(items) > 1 else label.capitalize())
    if hidden := _hidden_problems(ordered, is_pt=is_pt):
        parts.append(hidden)
    return " · ".join(parts)


def build_task_finished_proposals(
    batch: ObservationBatch,
    *,
    engine: Engine | None = None,
    pulse: PulseInstance | None = None,
    effective_language: str = "pt-BR",
    composer: TaskReportComposer | None = None,
    now: datetime | None = None,
) -> list[ReflectionProposal]:
    """Convert coalesced ``task_finished_group`` deltas into proposals.

    ``composer`` writes the message; without it, or when it returns nothing, the Zero-LLM template is used. Status,
    urgency, links and anchor never depend on the composed text.
    """
    is_pt = str(effective_language or "pt-BR").strip().lower().startswith("pt")
    in_quiet_now = bool(pulse is not None and is_in_quiet_hours(pulse.quiet_hours, _utcnow(now)))
    proposals: list[ReflectionProposal] = []

    for delta in batch.deltas:
        if delta.collector_name != TASK_FINISHED_COLLECTOR_NAME or delta.kind != "task_finished_group":
            continue
        meta = delta.metadata or {}
        items = meta.get("items") if isinstance(meta.get("items"), list) else []
        suppressed_count = max(0, int(meta.get("suppressed_failures_count") or 0))
        suppressed_titles = [
            str(t).strip()[:80]
            for t in (meta.get("suppressed_failure_titles") or [])
            if isinstance(t, str) and str(t).strip()
        ]
        if not items and suppressed_count <= 0:
            continue

        has_failure = bool(meta.get("has_failure")) or suppressed_count > 0
        has_auto_pause = bool(meta.get("has_auto_pause"))
        group_key = str(meta.get("group_key") or delta.source_ref or "task_group")

        if not items and suppressed_count > 0:
            titles_suffix = f" ({', '.join(suppressed_titles[:4])})" if suppressed_titles else ""
            if is_pt:
                title = f"{suppressed_count} falha(s) em tarefas (resumo)"[:120]
                proactive_msg = (
                    f"Houve mais {suppressed_count} falha(s) em tarefas em segundo plano "
                    f"enquanto o limite diário estava atingido{titles_suffix}."
                )
            else:
                title = f"{suppressed_count} task failure(s) (summary)"[:120]
                proactive_msg = (
                    f"{suppressed_count} additional background task failure(s) occurred "
                    f"while the daily report cap was reached{titles_suffix}."
                )
            anchor = {
                "kind": "task",
                "id": group_key,
                "label": title,
            }
            proposals.append(
                ReflectionProposal(
                    kind="blocked_followup",
                    title=title,
                    summary_markdown=proactive_msg[:1200],
                    proactive_message=proactive_msg[:4000],
                    why_now=(
                        "Resumo de falhas excedentes ao limite diário."
                        if is_pt
                        else "Roll-up summary of failures exceeding the daily cap."
                    ),
                    urgency="normal",
                    topic_tags=("task", "failure"),
                    dedupe_key=f"system:{group_key}",
                    tainted=False,
                    source_links=(),
                    anchor=anchor,
                    message_kind="task_report",
                    metadata={
                        "deterministic_system": True,
                        "task_report": True,
                        "informational_only": True,
                        "suppressed_failures_count": suppressed_count,
                        "covered_schedule_ids": [],
                        "pulse_anchor": anchor,
                    },
                    scores=DecisionScores(
                        relevance=0.90,
                        urgency=0.84,
                        impact=0.85,
                        novelty=0.82,
                        confidence=0.98,
                        user_receptivity=0.88,
                        cost_efficiency=1.0,
                    ),
                )
            )
            continue

        source_links: list[dict[str, Any]] = []
        seen_conv_ids: set[str] = set()
        for item in items:
            cid = str(item.get("conversation_id") or "").strip()
            if cid and cid not in seen_conv_ids:
                seen_conv_ids.add(cid)
                source_links.append(
                    {
                        "conversation_id": cid,
                        "url": f"/chats/{cid}",
                        "title": str(item.get("title") or "Conversa")[:120],
                    }
                )

        first = items[0]
        primary_entity_id = (
            str(
                first.get("schedule_id")
                or first.get("goal_id")
                or first.get("pipeline_run_id")
                or first.get("agent_id")
                or first.get("conversation_id")
                or group_key
            ).strip()
        )
        primary_title = str(first.get("title") or primary_entity_id).strip()[:120]

        if len(items) == 1 and str(first.get("source") or "").strip().lower() == "paused_turn":
            turn_id = str(first.get("turn_id") or "").strip()
            conv_id = str(first.get("conversation_id") or "").strip()
            uid = str(pulse.user_id if pulse is not None else batch.user_id).strip()
            # Never notify if the conversation resumed running or finished before delivery.
            if engine is not None and uid and conv_id and turn_id:
                if not is_paused_turn_still_stalled(
                    engine,
                    user_id=uid,
                    conversation_id=conv_id,
                    turn_id=turn_id,
                    now=now,
                ):
                    continue
            reason_pt = str(first.get("reason_pt") or first.get("error_redacted") or "").strip() or (
                "ocorreu um erro ou interrupção e ela precisa de confirmação para continuar"
            )
            reason_en = str(first.get("reason_en") or first.get("error_redacted") or "").strip() or (
                "an error or interruption occurred and it needs confirmation to continue"
            )
            link_line = (
                f"\n[Abrir conversa](/chats/{conv_id})" if conv_id else ""
            ) if is_pt else (f"\n[Open conversation](/chats/{conv_id})" if conv_id else "")
            if is_pt:
                title = f"Aba pausada: {primary_title}"[:120]
                proactive_msg = (
                    f"A aba **{primary_title}** parou e ficou pausada porque {reason_pt}. "
                    f"Abra a aba e clique em **Retomar** para continuar de onde ela parou.{link_line}"
                )
                why_now = "Aba parada por erro aguardando você clicar em Retomar."
            else:
                title = f"Tab paused: {primary_title}"[:120]
                proactive_msg = (
                    f"The tab **{primary_title}** stopped and is paused because {reason_en}. "
                    f"Open the tab and click **Resume** to pick up where it left off.{link_line}"
                )
                why_now = "Conversation tab paused after an error and waiting for Resume."
            anchor = {
                "kind": "task",
                "id": turn_id or conv_id or group_key,
                "label": primary_title,
            }
            resolved_urgency = "immediate" if not in_quiet_now else "normal"
            proposals.append(
                ReflectionProposal(
                    kind="blocked_followup",
                    title=title,
                    summary_markdown=proactive_msg[:2000],
                    proactive_message=proactive_msg[:4000],
                    why_now=why_now,
                    urgency=resolved_urgency,
                    project_id=delta.project_id or (str(first.get("project_id") or "").strip() or None),
                    topic_tags=("conversation", "paused_turn", "reconciliation"),
                    dedupe_key=f"system:paused_turn:{turn_id or group_key}",
                    tainted=False,
                    source_links=tuple(source_links),
                    anchor=anchor,
                    message_kind="task_report",
                    metadata={
                        "deterministic_system": True,
                        "task_report": True,
                        "informational_only": True,
                        "paused_turn": True,
                        "paused_turn_id": turn_id or None,
                        "conversation_id": conv_id or None,
                        "covered_schedule_ids": [],
                        "pulse_anchor": anchor,
                    },
                    scores=DecisionScores(
                        relevance=0.94,
                        urgency=0.94,
                        impact=0.88,
                        novelty=0.88,
                        confidence=0.99,
                        user_receptivity=0.92,
                        cost_efficiency=1.0,
                    ),
                )
            )
            continue

        if len(items) == 1:
            status = str(first.get("status") or "succeeded").strip().lower()
            err = str(first.get("error_redacted") or "").strip()
            raw_text = str(first.get("result_tail") or first.get("result_excerpt") or "").strip()
            body_summary = extract_final_sentences(raw_text)
            conv_id = str(first.get("conversation_id") or "").strip()
            link_line = (
                f"\n[Abrir conversa](/chats/{conv_id})" if conv_id else ""
            ) if is_pt else (f"\n[Open conversation](/chats/{conv_id})" if conv_id else "")

            if status in _FAILURE_STATUSES:
                paused_note = (
                    " (pausada automaticamente após falhas seguidas)"
                    if (is_pt and first.get("auto_paused"))
                    else (" (auto-paused after repeated failures)" if first.get("auto_paused") else "")
                )
                if status == "budget_exceeded":
                    title = (
                        f"Limite atingido: {primary_title}"[:120]
                        if is_pt
                        else f"Budget exceeded: {primary_title}"[:120]
                    )
                    detail = err or body_summary or (
                        "Orçamento ou limite de execução atingido." if is_pt else "Execution budget limit reached."
                    )
                else:
                    title = (
                        f"Falha em {primary_title}"[:120]
                        if is_pt
                        else f"Task failed: {primary_title}"[:120]
                    )
                    detail = err or body_summary or ("Erro desconhecido." if is_pt else "Unknown error.")
                proactive_msg = (
                    f"Tive um problema: **{primary_title}** falhou{paused_note}. {detail}{link_line}"
                    if is_pt
                    else f"I hit a problem: **{primary_title}** failed{paused_note}. {detail}{link_line}"
                )
            elif status in _WAITING_USER_STATUSES:
                is_paused_block = status in {"paused", "reconciliation_required"}
                if is_paused_block:
                    title = (
                        f"Bloqueada aguardando ação: {primary_title}"[:120]
                        if is_pt
                        else f"Blocked awaiting action: {primary_title}"[:120]
                    )
                    detail = err or body_summary
                    extra = f" {detail}" if detail else ""
                    proactive_msg = (
                        f"Preciso de você para seguir: **{primary_title}** foi pausada e está bloqueada aguardando sua ação/reconciliação.{extra}{link_line}"
                        if is_pt
                        else f"I need you to move on: **{primary_title}** is paused and blocked awaiting your action/reconciliation.{extra}{link_line}"
                    )
                else:
                    title = (
                        f"Aguardando resposta: {primary_title}"[:120]
                        if is_pt
                        else f"Waiting for reply: {primary_title}"[:120]
                    )
                    extra = f" {body_summary}" if body_summary else ""
                    proactive_msg = (
                        f"Preciso de você: **{primary_title}** está esperando sua resposta.{extra}{link_line}"
                        if is_pt
                        else f"I need you here: **{primary_title}** is waiting for your reply.{extra}{link_line}"
                    )
            elif status in _SUCCESS_STATUSES:
                title = (
                    f"Concluído: {primary_title}"[:120]
                    if is_pt
                    else f"Finished: {primary_title}"[:120]
                )
                if body_summary:
                    lead = f"Acabei de olhar **{primary_title}**." if is_pt else f"I just went through **{primary_title}**."
                    proactive_msg = f"{lead} {body_summary}{link_line}"
                else:
                    proactive_msg = (
                        f"Vi que **{primary_title}** rodou até o fim, mas não deixou nenhum resumo do resultado. "
                        f"Vale conferir na conversa.{link_line}"
                        if is_pt
                        else f"I saw that **{primary_title}** ran to the end, but it left no summary of the result. "
                        f"It is worth a look in the conversation.{link_line}"
                    )
            else:
                title = (
                    f"Atualização: {primary_title}"[:120]
                    if is_pt
                    else f"Update: {primary_title}"[:120]
                )
                extra = f" {body_summary}" if body_summary else ""
                proactive_msg = (
                    f"**{primary_title}** terminou com status `{status}`.{extra}{link_line}"
                    if is_pt
                    else f"**{primary_title}** finished with status `{status}`.{extra}{link_line}"
                )
        else:
            count = len(items)
            batch_has_waiting = any(str(i.get("status") or "").lower() in _WAITING_USER_STATUSES for i in items)
            if is_pt:
                title = (
                    f"{count} tarefas com falha ou atualização"
                    if has_failure
                    else (
                        f"{count} tarefas aguardando sua ação"
                        if batch_has_waiting
                        else f"{count} tarefas concluídas"
                    )
                )
                header = f"Acabei de olhar {count} tarefas suas. O que saiu de cada uma:"
            else:
                title = (
                    f"{count} tasks finished (with failures)"
                    if has_failure
                    else (
                        f"{count} tasks awaiting your action"
                        if batch_has_waiting
                        else f"{count} tasks finished"
                    )
                )
                header = f"I just went through {count} of your tasks. Here is what came out of each:"
            bullet_lines: list[str] = [header]
            ordered_items = _problems_first(items)
            for item in ordered_items[:6]:
                ititle = str(item.get("title") or "Tarefa")[:80]
                istatus = str(item.get("status") or "succeeded").lower()
                cid = str(item.get("conversation_id") or "").strip()
                err = str(item.get("error_redacted") or "").strip()
                excerpt = extract_final_sentences(
                    str(item.get("result_excerpt") or ""),
                    min_sentences=1,
                    max_sentences=2,
                    max_chars=180,
                )
                snippet = err if (istatus in _FAILURE_STATUSES or istatus in {"paused", "reconciliation_required"}) and err else excerpt
                status_tag = _status_label(istatus, is_pt=is_pt)
                conv_link = f" ([ver](/chats/{cid}))" if cid else ""
                line = f"- **{ititle}** ({status_tag}): {snippet}{conv_link}" if snippet else f"- **{ititle}** ({status_tag}){conv_link}"
                bullet_lines.append(line)
            if hidden_note := _hidden_problems(ordered_items, is_pt=is_pt):
                bullet_lines.append(f"- {hidden_note}")
            proactive_msg = "\n".join(bullet_lines)

        composed = composer(items) if composer is not None else None
        if composed:
            proactive_msg = f"{composed}\n\n{_report_footer(items, is_pt=is_pt)}".strip()

        if suppressed_count > 0:
            titles_hint = f" ({', '.join(suppressed_titles[:3])})" if suppressed_titles else ""
            extra_note = (
                f"\n_Nota: e mais {suppressed_count} falha(s) no período pelo limite diário{titles_hint}._"
                if is_pt
                else f"\n_Note: and {suppressed_count} more failure(s) rolled up under the daily cap{titles_hint}._"
            )
            proactive_msg = f"{proactive_msg}{extra_note}"

        has_waiting = any(str(i.get("status") or "").lower() in _WAITING_USER_STATUSES for i in items)
        has_urgent = bool(meta.get("has_urgent")) or any(_is_urgent_task_event(i) for i in items)
        covered_schedule_ids = tuple(
            sorted({str(i.get("schedule_id") or "").strip() for i in items if str(i.get("schedule_id") or "").strip()})
        )
        anchor = {
            "kind": "task",
            "id": primary_entity_id,
            "label": primary_title,
        }
        # Only auto_paused failures may carry immediate urgency during quiet hours.
        resolved_urgency = (
            "immediate"
            if (has_auto_pause or ((has_waiting or has_urgent) and not in_quiet_now))
            else "normal"
        )
        proposals.append(
            ReflectionProposal(
                kind="blocked_followup" if (has_failure or has_waiting) else "discovery",
                title=title,
                summary_markdown=proactive_msg[:2000],
                proactive_message=proactive_msg[:4000],
                why_now=(
                    "Falha em tarefa em segundo plano."
                    if (is_pt and has_failure)
                    else (
                        "Tarefa aguardando sua resposta."
                        if (is_pt and has_waiting)
                        else ("Conclusão de tarefa em segundo plano." if is_pt else "Background task completion.")
                    )
                ),
                urgency=resolved_urgency,
                topic_tags=("task", "failure" if has_failure else ("waiting_user" if has_waiting else "completed")),
                dedupe_key=f"system:{group_key}",
                tainted=False,
                source_links=tuple(source_links),
                anchor=anchor,
                message_kind="system_alert" if has_auto_pause else "task_report",
                metadata={
                    "deterministic_system": True,
                    "task_report": True,
                    "informational_only": True,
                    "conversation_id": str(first.get("conversation_id") or "") or None,
                    "covered_schedule_ids": list(covered_schedule_ids),
                    "pulse_anchor": anchor,
                },
                scores=DecisionScores(
                    relevance=0.92,
                    urgency=0.92 if (has_auto_pause or has_waiting) else (0.86 if (has_failure or has_urgent) else 0.78),
                    impact=0.86,
                    novelty=0.85,
                    confidence=0.98,
                    user_receptivity=0.90,
                    cost_efficiency=1.0,
                ),
            )
        )

    return proposals


__all__ = [
    "COALESCENCE_WINDOW_SECONDS",
    "DEFAULT_MAX_DAILY_TASK_REPORTS",
    "FAILURE_DEDUP_HOURS",
    "PAUSED_TURN_MAX_AGE",
    "PAUSED_TURN_MIN_AGE",
    "PAUSED_TURN_STATES",
    "TASK_FINISHED_COLLECTOR_NAME",
    "TASK_REPORT_PULSE_STATUSES",
    "TaskFinishedCollector",
    "TaskReportComposer",
    "build_task_finished_proposals",
    "emit_pulse_task_finished",
    "extract_final_sentences",
    "find_stalled_paused_turns",
    "has_any_pending_pulse_task_events",
    "has_pending_task_finished_events",
    "is_paused_turn_still_stalled",
]
