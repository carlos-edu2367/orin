"""Atomic inline proactive-action resolver with fencing tokens, state_version CAS, durable dispatch, and reconciliation."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import inspect
import json
import logging
import re
from typing import Any
import uuid

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

from agentos.conversations.sequence import conversation_write_lock
from agentos.i18n.messages import translate
from agentos.persistence.postgres.schema import (
    conversation_messages,
    pulse_action_resolutions,
)

from .feedback import PulseFeedbackService
from .model_route import resolve_pulse_reply_model
from .models import (
    PulseConflictError,
    PulseInitiative,
    PulseInstance,
    PulseNotFoundError,
    PulseObjective,
    PulseValidationError,
)
from .objective_checker import ObjectiveCheckExecutor
from .orchestrator import PulseOrchestrator
from .proactive_delivery import (
    append_pulse_user_and_assistant_messages,
    mark_message_proactive_action_resolved,
)
from .store import PulseStore

_LOGGER = logging.getLogger("agentos.pulse.action_resolver")

_NON_ORCHESTRATED_KINDS = frozenset({"daily_digest", "objective_suggestion", "feed_item"})
_EXPLICIT_ORCHESTRATED_KINDS = frozenset({"code_preparation", "investigation"})
_MUTATING_OR_EXTERNAL_ACTION_TYPES = frozenset(
    {
        "approve_initiative",
        "update_objective_tracking",
        "confirm_objective",
        "confirm_objectives",
        "trigger_objective_check",
        "send_reply",
    }
)
_SUPPORTED_ACTION_TYPES = frozenset(
    {
        "approve_initiative",
        "reject_initiative",
        "dismiss",
        "snooze_initiative",
        "update_objective_tracking",
        "confirm_objective",
        "confirm_objectives",
        "trigger_objective_check",
        "send_reply",
    }
)


def _utcnow(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    return now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)


def _ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _db_dt(engine: Engine, value: datetime) -> datetime:
    ts = _utcnow(value)
    return ts.replace(tzinfo=None) if engine.dialect.name == "sqlite" else ts


def _loads_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                return loaded
        except ValueError:
            pass
    return {}


def _dumps_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class PulseActionConflictError(PulseConflictError):
    """Structured 409 Conflict for inline action resolution races or immutable option mismatches."""

    def __init__(
        self,
        code: str,
        message: str | None = None,
        *,
        resolved_option_id: str | None = None,
    ) -> None:
        super().__init__(message or code)
        self.code = code
        self.resolved_option_id = resolved_option_id

    def to_error_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "error": str(self),
            "code": self.code,
        }
        if self.resolved_option_id is not None:
            payload["resolved_option_id"] = self.resolved_option_id
        return payload


class _LeaseLostError(RuntimeError):
    """Internal rollback sentinel raised when fencing token / state_version check affects 0 rows."""


SNOOZE_ESCALATION_MINUTES: tuple[int, ...] = (60, 240, 1440)
MAX_SNOOZE_COUNT: int = len(SNOOZE_ESCALATION_MINUTES)
_SNOOZABLE_INITIATIVE_STATES: tuple[str, ...] = (
    "evaluating",
    "running",
    "awaiting_approval",
    "ready",
    "snoozed",
)


@dataclass(frozen=True)
class SnoozePlan:
    """Resolved outcome of a snooze action (escalated backoff or 4th-snooze dismissal)."""

    dismiss: bool
    new_state: str
    snooze_count: int
    pre_snooze_state: str
    snooze_minutes: int
    snoozed_until: datetime | None
    resolved_via: str | None = None


def needs_orchestration_on_approve(initiative: Any) -> bool:
    """Shared predicate determining whether approving an initiative requires dispatching PulseOrchestrator."""
    if getattr(initiative, "orchestrated_conversation_id", None):
        return False
    raw_meta = getattr(initiative, "metadata", None)
    meta = raw_meta if isinstance(raw_meta, Mapping) else {}
    state = str(getattr(initiative, "state", "") or "").strip().lower()
    if state == "awaiting_approval":
        return True
    if state == "snoozed":
        pre_state = str(meta.get("pre_snooze_state") or "").strip().lower()
        if pre_state == "awaiting_approval":
            return True
        if pre_state == "ready":
            return False
        # Legacy fallback without pre_snooze_state: never dispatch informational /
        # deterministic / explicitly non-orchestrated items; when in doubt, default to ready.
        if (
            bool(meta.get("never_orchestrate"))
            or bool(meta.get("informational_only"))
            or bool(meta.get("deterministic_system"))
        ):
            return False
        kind = str(getattr(initiative, "kind", "") or "").strip().lower()
        if kind in _NON_ORCHESTRATED_KINDS:
            return False
        return bool(
            getattr(initiative, "tainted", False)
            or getattr(initiative, "actions_schema", ())
            or kind in _EXPLICIT_ORCHESTRATED_KINDS
        )
    return False


def resolve_pre_snooze_state(initiative: Any) -> str:
    """Determine the pre-snooze state ('awaiting_approval' or 'ready') to save and restore."""
    state = str(getattr(initiative, "state", "") or "").strip().lower()
    if state in ("awaiting_approval", "ready"):
        return state
    raw_meta = getattr(initiative, "metadata", None)
    if isinstance(raw_meta, Mapping):
        saved = str(raw_meta.get("pre_snooze_state") or "").strip().lower()
        if saved in ("awaiting_approval", "ready"):
            return saved
    return "awaiting_approval" if needs_orchestration_on_approve(initiative) else "ready"


def compute_snooze_plan(
    initiative: Any,
    *,
    now: datetime,
    requested_minutes: int | None = None,
    requested_until: datetime | None = None,
) -> SnoozePlan:
    """Compute escalated snooze duration (1h -> 4h -> 24h) or dismissal on the 4th snooze."""
    raw_meta = getattr(initiative, "metadata", None)
    meta = raw_meta if isinstance(raw_meta, Mapping) else {}
    try:
        current_count = max(0, int(meta.get("snooze_count") or 0))
    except (TypeError, ValueError):
        current_count = 0
    next_count = current_count + 1
    pre_state = resolve_pre_snooze_state(initiative)

    if next_count > MAX_SNOOZE_COUNT:
        return SnoozePlan(
            dismiss=True,
            new_state="cancelled",
            snooze_count=next_count,
            pre_snooze_state=pre_state,
            snooze_minutes=0,
            snoozed_until=None,
            resolved_via="snoozed_out",
        )

    escalated_min = SNOOZE_ESCALATION_MINUTES[next_count - 1]
    if requested_until is not None:
        until_utc = requested_until if requested_until.tzinfo is not None else requested_until.replace(tzinfo=UTC)
        diff_min = max(5, min(43_200, int(round((until_utc - now).total_seconds() / 60.0))))
        if next_count > 1 and diff_min < escalated_min:
            snooze_min = escalated_min
            until_utc = now + timedelta(minutes=snooze_min)
        else:
            snooze_min = diff_min
    elif requested_minutes is not None:
        req_clamped = max(5, min(43_200, int(requested_minutes)))
        snooze_min = req_clamped if next_count == 1 else max(escalated_min, req_clamped)
        until_utc = now + timedelta(minutes=snooze_min)
    else:
        snooze_min = escalated_min
        until_utc = now + timedelta(minutes=snooze_min)

    return SnoozePlan(
        dismiss=False,
        new_state="snoozed",
        snooze_count=next_count,
        pre_snooze_state=pre_state,
        snooze_minutes=snooze_min,
        snoozed_until=until_utc,
        resolved_via=None,
    )


def apply_snooze(
    store: PulseStore,
    user_id: str,
    initiative_id: str,
    *,
    now: datetime | None = None,
    requested_minutes: int | None = None,
    requested_until: datetime | None = None,
    resolved_via: str = "api",
    expected_states: Sequence[str] = _SNOOZABLE_INITIATIVE_STATES,
    conn: Connection | None = None,
) -> tuple[PulseInitiative | None, SnoozePlan]:
    """Atomically re-read, plan, transition, and persist snooze metadata in one transaction.

    Re-reads the initiative inside the active transaction so consecutive or concurrent snoozes
    never compute ``snooze_count`` from a stale snapshot. Transitions the initiative state and
    merges ``pre_snooze_state`` / ``snooze_count`` on the exact same connection, propagating any
    exception so the transaction rolls back cleanly.
    """
    utc_now = _utcnow(now)

    def _run(active_conn: Connection) -> tuple[PulseInitiative | None, SnoozePlan]:
        fresh = store.get_initiative(
            user_id,
            initiative_id,
            conn=active_conn,
            for_update=True,
        )
        plan = compute_snooze_plan(
            fresh,
            now=utc_now,
            requested_minutes=requested_minutes,
            requested_until=requested_until,
        )
        if plan.dismiss:
            transitioned = store.transition_initiative_state(
                user_id,
                initiative_id,
                expected_states=expected_states,
                new_state="cancelled",
                snoozed_until=None,
                resolved_via=plan.resolved_via or "snoozed_out",
                resolved_at=utc_now,
                conn=active_conn,
            )
        else:
            transitioned = store.transition_initiative_state(
                user_id,
                initiative_id,
                expected_states=expected_states,
                new_state="snoozed",
                snoozed_until=plan.snoozed_until,
                resolved_via=resolved_via,
                conn=active_conn,
            )
        if transitioned is None:
            return None, plan
        updated = store.merge_initiative_metadata(
            user_id,
            initiative_id,
            {
                "pre_snooze_state": plan.pre_snooze_state,
                "snooze_count": plan.snooze_count,
            },
            conn=active_conn,
        )
        return updated, plan

    if conn is not None:
        return _run(conn)
    with store._engine.begin() as owned_conn:
        return _run(owned_conn)


def _call_dispatch_initiative(
    orchestrator: Any,
    user_id: str,
    pulse: PulseInstance,
    initiative: PulseInitiative,
    *,
    approved_by_human: bool,
    idempotency_key: str,
) -> PulseInitiative:
    """Invoke ``orchestrator.dispatch_initiative`` passing ``idempotency_key`` when supported."""
    dispatch_fn = orchestrator.dispatch_initiative
    try:
        params = inspect.signature(dispatch_fn).parameters
        accepts_idem = "idempotency_key" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
    except (TypeError, ValueError):
        accepts_idem = True
    if accepts_idem:
        return dispatch_fn(
            user_id,
            pulse,
            initiative,
            approved_by_human=approved_by_human,
            idempotency_key=idempotency_key,
        )
    return dispatch_fn(
        user_id,
        pulse,
        initiative,
        approved_by_human=approved_by_human,
    )


def approve_and_dispatch_initiative(
    store: PulseStore,
    orchestrator: PulseOrchestrator | None,
    user_id: str,
    pulse: PulseInstance,
    initiative_id: str,
    *,
    resolved_via: str = "api",
    dispatch: bool = True,
    now: datetime | None = None,
    idempotency_key: str | None = None,
) -> tuple[PulseInitiative, str, bool]:
    """Shared approval + orchestration helper for ``decide_pulse_initiative`` and ``PulseActionResolver``.

    Returns ``(updated_initiative, execution_status, dispatched)``.
    ``execution_status`` is one of ``approved | queued | running | failed``.
    """
    ts = _utcnow(now)
    initiative = store.get_initiative(user_id, initiative_id)
    should_dispatch = needs_orchestration_on_approve(initiative)
    updated = store.transition_initiative_state(
        user_id,
        initiative_id,
        expected_states=("evaluating", "awaiting_approval", "ready", "snoozed"),
        new_state="approved",
        resolved_via=resolved_via,
        resolved_at=ts,
    )
    if updated is None:
        raise PulseConflictError("Initiative cannot be approved from its current state.")

    if dispatch and should_dispatch and orchestrator is not None:
        try:
            dispatched_init = _call_dispatch_initiative(
                orchestrator,
                user_id,
                pulse,
                updated,
                approved_by_human=True,
                idempotency_key=idempotency_key or f"pulse-init:{updated.initiative_id}",
            )
            return dispatched_init, "running", True
        except Exception:
            _LOGGER.warning(
                "Orchestrator dispatch failed during approve_and_dispatch_initiative init=%s",
                initiative_id,
                exc_info=True,
            )
            raise

    return updated, "approved", False


@dataclass(frozen=True, slots=True)
class ActionInspection:
    pulse: PulseInstance
    message_id: str
    conversation_id: str
    group_id: str
    option_id: str
    block: dict[str, Any]
    option: dict[str, Any]
    action_type: str
    initiative: PulseInitiative | None
    objective: PulseObjective | None
    requires_approve: bool


def _sanitize_confirmed_description(raw: str | None, *, max_chars: int = 500) -> str:
    """Sanitize and clamp an inferred/tainted objective description before clearing ``tainted=False``."""
    text = str(raw or "")
    text = re.sub(r"<[^>]{1,200}>", " ", text)
    text = re.sub(r"[\x00-\x1f\x7f]", " ", text)
    return " ".join(text.split()).strip()[:max_chars]


class PulseActionResolver:
    """Executes inline proactive actions once with fencing tokens, monotonic state_version, and autonomous recovery."""

    def __init__(
        self,
        engine: Engine,
        *,
        store: PulseStore | None = None,
        orchestrator: PulseOrchestrator | None = None,
        chat_store: Any | None = None,
        notification_router: Any | None = None,
        stale_lease_seconds: int = 120,
        profile_files: bool = False,
        sandbox_manager: Any | None = None,
        before_reclaim_hook: Callable[[str], None] | None = None,
    ) -> None:
        self._engine = engine
        self._store = store or PulseStore(engine)
        self._chat_store = chat_store
        self._orchestrator = orchestrator
        self._notification_router = notification_router
        self._stale_lease_seconds = max(1, int(stale_lease_seconds))
        self._profile_files = bool(profile_files)
        self._sandbox_manager = sandbox_manager
        self._before_reclaim_hook = before_reclaim_hook

    def _get_chat_store(self) -> Any:
        if self._chat_store is None:
            from agentos.conversations.chat import PostgresChatStore

            self._chat_store = PostgresChatStore(self._engine)
        return self._chat_store

    def _get_orchestrator(self) -> PulseOrchestrator:
        if self._orchestrator is None:
            self._orchestrator = PulseOrchestrator(
                self._engine,
                self._store,
                self._get_chat_store(),
                profile_files=self._profile_files,
                sandbox_manager=self._sandbox_manager,
            )
        return self._orchestrator

    def inspect_action(
        self,
        user_id: str,
        pulse_id: str,
        *,
        message_id: str,
        group_id: str,
        option_id: str,
    ) -> ActionInspection:
        """Load and validate an inline action strictly from persisted DB rows (zero trust in client payload)."""
        pulse = self._store.get_pulse(user_id, pulse_id)
        primary_cid = str(pulse.primary_conversation_id or "").strip()
        if not primary_cid:
            raise PulseNotFoundError(f"Pulse has no primary conversation: {pulse_id}")

        with self._engine.connect() as conn:
            msg_row = (
                conn.execute(
                    select(conversation_messages).where(
                        conversation_messages.c.message_id == message_id,
                        conversation_messages.c.conversation_id == primary_cid,
                        conversation_messages.c.user_id == user_id,
                    )
                )
                .mappings()
                .first()
            )
        if msg_row is None:
            raise PulseNotFoundError(f"Message not found for pulse: {message_id}")

        meta = _loads_json_dict(msg_row.get("metadata_json"))
        block = meta.get("proactive_actions")
        if not isinstance(block, dict):
            raise PulseNotFoundError(f"Message has no proactive_actions block: {message_id}")
        if str(block.get("action_group_id") or "") != group_id:
            raise PulseNotFoundError(f"Action group not found: {group_id}")

        raw_options = block.get("options")
        chosen: dict[str, Any] | None = None
        if isinstance(raw_options, list):
            for opt in raw_options:
                if isinstance(opt, dict) and str(opt.get("id") or "") == option_id:
                    chosen = dict(opt)
                    break
        if chosen is None:
            raise PulseNotFoundError(f"Option not found in action group: {option_id}")

        action_type = str(chosen.get("action_type") or "").strip().lower()
        if action_type not in _SUPPORTED_ACTION_TYPES:
            raise PulseValidationError(f"Unsupported proactive action_type: {action_type!r}")

        payload = chosen.get("payload") if isinstance(chosen.get("payload"), Mapping) else {}
        init_id = str(payload.get("initiative_id") or block.get("initiative_id") or "").strip() or None
        obj_id = str(payload.get("objective_id") or block.get("objective_id") or "").strip() or None

        initiative: PulseInitiative | None = None
        if init_id:
            try:
                initiative = self._store.get_initiative(user_id, init_id)
            except PulseNotFoundError:
                initiative = None

        objective: PulseObjective | None = None
        if obj_id:
            try:
                objective = self._store.get_objective(user_id, obj_id)
            except PulseNotFoundError:
                objective = None

        is_tainted = bool(
            (initiative is not None and initiative.tainted)
            or (objective is not None and objective.tainted)
        )
        decision = str(chosen.get("decision") or "").strip().lower()
        requires_approve = (
            decision == "approve"
            or action_type == "approve_initiative"
            or (is_tainted and action_type in _MUTATING_OR_EXTERNAL_ACTION_TYPES)
        )

        return ActionInspection(
            pulse=pulse,
            message_id=message_id,
            conversation_id=primary_cid,
            group_id=group_id,
            option_id=option_id,
            block=dict(block),
            option=chosen,
            action_type=action_type,
            initiative=initiative,
            objective=objective,
            requires_approve=requires_approve,
        )

    def _load_resolution_row(self, conn: Connection, message_id: str, group_id: str) -> Mapping[str, Any] | None:
        return (
            conn.execute(
                select(pulse_action_resolutions).where(
                    pulse_action_resolutions.c.message_id == message_id,
                    pulse_action_resolutions.c.group_id == group_id,
                )
            )
            .mappings()
            .first()
        )

    @staticmethod
    def _build_replay_response(row: Mapping[str, Any]) -> dict[str, Any]:
        saved = _loads_json_dict(row.get("result_json"))
        resp: dict[str, Any] = {
            "resolution_id": str(row["resolution_id"]),
            "pulse_id": str(row["pulse_id"]),
            "message_id": str(row["message_id"]),
            "group_id": str(row["group_id"]),
            "option_id": str(row["option_id"]),
            "status": str(row["status"]),
            "execution_status": row.get("execution_status"),
            "dispatched": bool(saved.get("dispatched", False)),
            "messages": list(saved.get("messages", [])),
            "initiative": saved.get("initiative"),
            "objective": saved.get("objective"),
            "turn": saved.get("turn"),
            "idempotent_replay": True,
        }
        return resp

    def _fenced_mark_failed(
        self,
        *,
        resolution_id: str,
        lease_token: str,
        expected_version: int,
        error_message: str,
        now: datetime,
    ) -> bool:
        now_db = _db_dt(self._engine, now)
        with self._engine.begin() as conn:
            res = conn.execute(
                update(pulse_action_resolutions)
                .where(
                    pulse_action_resolutions.c.resolution_id == resolution_id,
                    pulse_action_resolutions.c.lease_token == lease_token,
                    pulse_action_resolutions.c.state_version == expected_version,
                )
                .values(
                    status="failed",
                    execution_status="failed",
                    error_message=str(error_message or "action_failed")[:500],
                    state_version=pulse_action_resolutions.c.state_version + 1,
                    updated_at=now_db,
                )
            )
            return int(res.rowcount or 0) == 1

    def _resolve_reply_model(self, user_id: str, pulse: PulseInstance) -> tuple[str, str]:
        return resolve_pulse_reply_model(self._engine, user_id, pulse, task_tier="chat")

    def _execute_durable_dispatch(
        self,
        *,
        user_id: str,
        pulse: PulseInstance,
        resolution_id: str,
        lease_token: str,
        observed_version: int,
        dispatch_intent: Mapping[str, Any],
        resolved_via: str,
        now: datetime,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Execute Step 5 idempotent external dispatch and close row with strict fencing + state_version."""
        kind = str(dispatch_intent.get("kind") or "").strip().lower()
        idem_key = str(dispatch_intent.get("idempotency_key") or "").strip()
        base_result = dict(dispatch_intent.get("base_result") or {})
        side_effect_ctx: dict[str, Any] | None = None

        try:
            if kind == "approve_initiative":
                initiative_id = str(dispatch_intent["initiative_id"])
                initiative = self._store.get_initiative(user_id, initiative_id)
                dispatched_init = _call_dispatch_initiative(
                    self._get_orchestrator(),
                    user_id,
                    pulse,
                    initiative,
                    approved_by_human=True,
                    idempotency_key=idem_key or f"pulse-init:{initiative_id}",
                )
                exec_status = "running"
                final_result = {
                    **base_result,
                    "execution_status": exec_status,
                    "dispatched": True,
                    "initiative": dispatched_init.to_dict(),
                }
                side_effect_ctx = {
                    "initiative_id": dispatched_init.initiative_id,
                    "decision": "approve",
                    "resolved_via": resolved_via,
                }
            elif kind == "send_reply":
                reply_text = str(dispatch_intent.get("reply_text") or "").strip()
                if not reply_text:
                    raise PulseValidationError("send_reply requires non-empty text")
                provider, model_id = self._resolve_reply_model(user_id, pulse)
                chat_store = self._get_chat_store()
                receipt = chat_store.create(
                    user_id=user_id,
                    message=reply_text,
                    provider=provider,
                    model_id=model_id,
                    idempotency_key=idem_key or f"pulse-action:{resolution_id}",
                    conversation_id=pulse.primary_conversation_id,
                    code_mode="pulse",
                    initiator_kind="person",
                )
                turn_payload = (
                    dict(receipt)
                    if isinstance(receipt, Mapping)
                    else {
                        "conversation_id": receipt.conversation_id,
                        "turn_id": receipt.turn_id,
                        "assistant_message_id": getattr(
                            receipt, "assistant_message_id", getattr(receipt, "message_id", None)
                        ),
                        "state": receipt.state,
                    }
                )
                exec_status = "queued"
                final_result = {
                    **base_result,
                    "execution_status": exec_status,
                    "dispatched": True,
                    "turn": turn_payload,
                }
            else:
                raise PulseValidationError(f"Unknown durable dispatch kind: {kind!r}")
        except Exception as exc:
            self._fenced_mark_failed(
                resolution_id=resolution_id,
                lease_token=lease_token,
                expected_version=observed_version,
                error_message=str(exc) or exc.__class__.__name__,
                now=now,
            )
            raise

        now_db = _db_dt(self._engine, now)
        with self._engine.begin() as conn:
            res = conn.execute(
                update(pulse_action_resolutions)
                .where(
                    pulse_action_resolutions.c.resolution_id == resolution_id,
                    pulse_action_resolutions.c.lease_token == lease_token,
                    pulse_action_resolutions.c.state_version == observed_version,
                )
                .values(
                    status="completed",
                    execution_status=exec_status,
                    result_json=_dumps_json(final_result),
                    error_message=None,
                    state_version=pulse_action_resolutions.c.state_version + 1,
                    updated_at=now_db,
                )
            )
            if int(res.rowcount or 0) == 0:
                reloaded = conn.execute(
                    select(pulse_action_resolutions).where(
                        pulse_action_resolutions.c.resolution_id == resolution_id
                    )
                ).mappings().first()
                if reloaded is not None and str(reloaded.get("status") or "") == "completed":
                    return self._build_replay_response(reloaded), None
                raise PulseActionConflictError(
                    "action_in_progress",
                    "Resolution lease was superseded before completion.",
                )

        response = {
            "resolution_id": resolution_id,
            "pulse_id": pulse.pulse_id,
            "message_id": str(base_result.get("message_id") or ""),
            "group_id": str(base_result.get("group_id") or ""),
            "option_id": str(base_result.get("option_id") or ""),
            "status": "completed",
            "execution_status": exec_status,
            "dispatched": True,
            "messages": list(final_result.get("messages", [])),
            "initiative": final_result.get("initiative"),
            "objective": final_result.get("objective"),
            "turn": final_result.get("turn"),
            "idempotent_replay": False,
        }
        return response, side_effect_ctx

    def _emit_post_commit_events(
        self,
        *,
        user_id: str,
        pulse: PulseInstance,
        response: Mapping[str, Any],
        side_effect_ctx: Mapping[str, Any] | None,
        resolved_via: str,
        now: datetime,
        defer_notifications: bool = False,
    ) -> Callable[[], None] | None:
        self._store.emit_event(
            user_id,
            pulse.pulse_id,
            "pulse.action.resolved",
            {
                "resolution_id": response.get("resolution_id"),
                "message_id": response.get("message_id"),
                "group_id": response.get("group_id"),
                "option_id": response.get("option_id"),
                "execution_status": response.get("execution_status"),
                "dispatched": bool(response.get("dispatched", False)),
                "resolved_via": resolved_via,
            },
            created_at=now,
        )
        if response.get("objective"):
            obj_dict = response["objective"]
            self._store.emit_event(
                user_id,
                pulse.pulse_id,
                "pulse.objective.updated",
                {
                    "objective_id": obj_dict.get("objective_id"),
                    "status": obj_dict.get("status"),
                    "last_check_status": obj_dict.get("last_check_status"),
                    "last_check_summary": obj_dict.get("last_check_summary"),
                },
                created_at=now,
            )

        if side_effect_ctx and side_effect_ctx.get("initiative_id"):
            init_id = str(side_effect_ctx["initiative_id"])
            decision = str(side_effect_ctx.get("decision") or "approve")
            self._store.emit_event(
                user_id,
                pulse.pulse_id,
                "pulse.initiative.resolved",
                {
                    "initiative_id": init_id,
                    "decision": decision,
                    "resolved_via": resolved_via,
                },
                created_at=now,
            )

            def _notify_router() -> None:
                if self._notification_router is None:
                    return
                try:
                    fresh_init = self._store.get_initiative(user_id, init_id)
                    self._notification_router.dispatch_resolution_side_effects(
                        user_id,
                        pulse,
                        fresh_init,
                        decision=decision,
                        resolved_via=resolved_via,
                        resolved_at=now,
                    )
                except Exception:
                    _LOGGER.warning(
                        "Post-commit notification sync failed for initiative=%s",
                        init_id,
                        exc_info=True,
                    )

            if defer_notifications:
                return _notify_router
            _notify_router()
        return None

    def resolve_action(
        self,
        user_id: str,
        pulse_id: str,
        *,
        message_id: str,
        group_id: str,
        option_id: str,
        resolved_via: str = "mobile",
        now: datetime | None = None,
        authorize_fn: Callable[[ActionInspection], None] | None = None,
        defer_notifications: bool = False,
        append_chat_bubbles: bool = True,
        resolved_by_message_id: str | None = None,
    ) -> tuple[dict[str, Any], Callable[[], None] | None]:
        """Resolve an inline proactive action atomically with CAS fencing and durable dispatch.

        A typed reply passes ``append_chat_bubbles=False`` and its own message id: the chat already holds the
        person's message and the model writes the answer.
        """
        utc_now = _utcnow(now)
        now_db = _db_dt(self._engine, utc_now)
        clean_via = str(resolved_via or "mobile").strip().lower()[:24] or "mobile"

        # Step 1 & 2: Inspect strictly from DB and run caller authorization check.
        insp = self.inspect_action(
            user_id,
            pulse_id,
            message_id=message_id,
            group_id=group_id,
            option_id=option_id,
        )
        if authorize_fn is not None:
            authorize_fn(insp)

        # Step 3: Atomic CAS reservation with immutable option_id, lease_token, and state_version.
        my_token = uuid.uuid4().hex
        observed_version = 1
        resolution_id = f"res_{uuid.uuid4().hex[:24]}"
        reclaimed_dispatch_intent: dict[str, Any] | None = None

        try:
            with self._engine.begin() as conn:
                conn.execute(
                    insert(pulse_action_resolutions).values(
                        resolution_id=resolution_id,
                        user_id=user_id,
                        pulse_id=pulse_id,
                        message_id=message_id,
                        group_id=group_id,
                        option_id=option_id,
                        lease_token=my_token,
                        attempt_count=1,
                        state_version=1,
                        status="processing",
                        execution_status=None,
                        result_json=None,
                        error_message=None,
                        created_at=now_db,
                        updated_at=now_db,
                    )
                )
        except IntegrityError as exc:
            with self._engine.connect() as conn:
                existing = self._load_resolution_row(conn, message_id, group_id)
            if existing is None:
                raise PulseActionConflictError("action_in_progress") from exc

            existing_opt = str(existing["option_id"])
            if existing_opt != option_id:
                raise PulseActionConflictError(
                    "action_option_mismatch",
                    f"Action group {group_id} is bound to option {existing_opt}.",
                    resolved_option_id=existing_opt,
                ) from exc

            existing_status = str(existing["status"])
            if existing_status == "completed":
                return self._build_replay_response(existing), None

            existing_updated = _ensure_utc(existing.get("updated_at")) or utc_now
            stale_cutoff = utc_now - timedelta(seconds=self._stale_lease_seconds)
            if existing_status in ("processing", "dispatch_pending") and existing_updated >= stale_cutoff:
                raise PulseActionConflictError(
                    "action_in_progress",
                    "Action resolution is currently in progress.",
                ) from exc

            # Optional test hook to deterministically simulate a concurrent worker completing before reclaim UPDATE.
            if self._before_reclaim_hook is not None:
                self._before_reclaim_hook(str(existing["resolution_id"]))

            resolution_id = str(existing["resolution_id"])
            prev_token = str(existing["lease_token"])
            prev_version = int(existing["state_version"])
            saved_payload = _loads_json_dict(existing.get("result_json"))
            saved_intent = (
                saved_payload.get("dispatch_intent")
                if isinstance(saved_payload.get("dispatch_intent"), dict)
                else None
            )
            stale_cutoff_db = _db_dt(self._engine, stale_cutoff)
            new_token = uuid.uuid4().hex

            with self._engine.begin() as conn:
                if existing_status == "failed":
                    # If local tx already committed durable dispatch_intent, transition to 'dispatch_pending', NEVER 'processing'.
                    target_status = "dispatch_pending" if saved_intent is not None else "processing"
                    res = conn.execute(
                        update(pulse_action_resolutions)
                        .where(
                            pulse_action_resolutions.c.resolution_id == resolution_id,
                            pulse_action_resolutions.c.option_id == option_id,
                            pulse_action_resolutions.c.lease_token == prev_token,
                            pulse_action_resolutions.c.status == "failed",
                            pulse_action_resolutions.c.state_version == prev_version,
                        )
                        .values(
                            status=target_status,
                            lease_token=new_token,
                            attempt_count=pulse_action_resolutions.c.attempt_count + 1,
                            state_version=pulse_action_resolutions.c.state_version + 1,
                            error_message=None,
                            updated_at=now_db,
                        )
                    )
                    if int(res.rowcount or 0) == 1 and saved_intent is not None:
                        reclaimed_dispatch_intent = saved_intent
                elif existing_status == "processing":
                    res = conn.execute(
                        update(pulse_action_resolutions)
                        .where(
                            pulse_action_resolutions.c.resolution_id == resolution_id,
                            pulse_action_resolutions.c.option_id == option_id,
                            pulse_action_resolutions.c.lease_token == prev_token,
                            pulse_action_resolutions.c.status == "processing",
                            pulse_action_resolutions.c.updated_at < stale_cutoff_db,
                            pulse_action_resolutions.c.state_version == prev_version,
                        )
                        .values(
                            status="processing",
                            lease_token=new_token,
                            attempt_count=pulse_action_resolutions.c.attempt_count + 1,
                            state_version=pulse_action_resolutions.c.state_version + 1,
                            error_message=None,
                            updated_at=now_db,
                        )
                    )
                elif existing_status == "dispatch_pending":
                    # P1-2 invariant: reclaim of stale dispatch_pending PRESERVES status='dispatch_pending'!
                    res = conn.execute(
                        update(pulse_action_resolutions)
                        .where(
                            pulse_action_resolutions.c.resolution_id == resolution_id,
                            pulse_action_resolutions.c.option_id == option_id,
                            pulse_action_resolutions.c.lease_token == prev_token,
                            pulse_action_resolutions.c.status == "dispatch_pending",
                            pulse_action_resolutions.c.updated_at < stale_cutoff_db,
                            pulse_action_resolutions.c.state_version == prev_version,
                        )
                        .values(
                            lease_token=new_token,
                            attempt_count=pulse_action_resolutions.c.attempt_count + 1,
                            state_version=pulse_action_resolutions.c.state_version + 1,
                            updated_at=now_db,
                        )
                    )
                    if int(res.rowcount or 0) == 1:
                        reclaimed_dispatch_intent = saved_intent
                else:
                    res = None

                if res is None or int(res.rowcount or 0) == 0:
                    reloaded = self._load_resolution_row(conn, message_id, group_id)
                    if reloaded is not None:
                        reloaded_opt = str(reloaded["option_id"])
                        if reloaded_opt != option_id:
                            raise PulseActionConflictError(
                                "action_option_mismatch",
                                resolved_option_id=reloaded_opt,
                            ) from exc
                        if str(reloaded["status"]) == "completed":
                            return self._build_replay_response(reloaded), None
                    raise PulseActionConflictError("action_in_progress") from exc

            my_token = new_token
            observed_version = prev_version + 1

        # If reclaimed from dispatch_pending (or failed post-local-commit), skip Step 4 and go straight to Step 5!
        if reclaimed_dispatch_intent is not None:
            response, side_effect_ctx = self._execute_durable_dispatch(
                user_id=user_id,
                pulse=insp.pulse,
                resolution_id=resolution_id,
                lease_token=my_token,
                observed_version=observed_version,
                dispatch_intent=reclaimed_dispatch_intent,
                resolved_via=clean_via,
                now=utc_now,
            )
            bg_fn = self._emit_post_commit_events(
                user_id=user_id,
                pulse=insp.pulse,
                response=response,
                side_effect_ctx=side_effect_ctx,
                resolved_via=clean_via,
                now=utc_now,
                defer_notifications=defer_notifications,
            )
            return response, bg_fn

        # Step 4: Single atomic local DB transaction (zero partial state, zero orphan messages).
        payload = insp.option.get("payload") if isinstance(insp.option.get("payload"), Mapping) else {}
        label = str(insp.option.get("label") or option_id).strip()
        lang_en = str(insp.pulse.response_language or "").strip().lower().startswith("en")
        pending_dispatch_intent: dict[str, Any] | None = None
        local_response: dict[str, Any] | None = None
        side_effect_ctx: dict[str, Any] | None = None
        feedback_record: tuple[str, str, tuple[str, ...]] | None = None

        try:
            with conversation_write_lock(self._engine, insp.conversation_id):
                with self._engine.begin() as conn:
                    action_type = insp.action_type
                    updated_init: PulseInitiative | None = insp.initiative
                    updated_obj: PulseObjective | None = insp.objective
                    exec_status: str | None = None
                    user_bubble = label
                    assistant_bubble = ""
                    needs_external_dispatch = False
                    dispatch_intent_obj: dict[str, Any] | None = None

                    if action_type == "approve_initiative":
                        if updated_init is None:
                            raise PulseNotFoundError("Linked initiative not found for approve_initiative")
                        should_dispatch = needs_orchestration_on_approve(updated_init)
                        transitioned = self._store.transition_initiative_state(
                            user_id,
                            updated_init.initiative_id,
                            expected_states=("evaluating", "awaiting_approval", "ready", "snoozed"),
                            new_state="approved",
                            resolved_via=clean_via,
                            resolved_at=utc_now,
                            conn=conn,
                        )
                        if transitioned is None:
                            raise PulseConflictError("Initiative cannot be approved from its current state.")
                        updated_init = transitioned
                        feedback_record = ("approve", updated_init.initiative_id, updated_init.topic_tags)
                        side_effect_ctx = {
                            "initiative_id": updated_init.initiative_id,
                            "decision": "approve",
                            "resolved_via": clean_via,
                        }
                        if should_dispatch:
                            needs_external_dispatch = True
                            exec_status = "queued"
                            assistant_bubble = (
                                "Approved — starting execution now."
                                if lang_en
                                else "Aprovado — iniciando a execução agora."
                            )
                        else:
                            exec_status = "approved"
                            assistant_bubble = (
                                "Approved and recorded."
                                if lang_en
                                else "Combinado — aprovado e registrado."
                            )

                    elif action_type in ("reject_initiative", "dismiss"):
                        if updated_init is not None:
                            transitioned = self._store.transition_initiative_state(
                                user_id,
                                updated_init.initiative_id,
                                expected_states=("evaluating", "running", "awaiting_approval", "ready", "snoozed"),
                                new_state="rejected",
                                resolved_via=clean_via,
                                resolved_at=utc_now,
                                conn=conn,
                            )
                            if transitioned is not None:
                                updated_init = transitioned
                            feedback_record = ("reject", updated_init.initiative_id, updated_init.topic_tags)
                            side_effect_ctx = {
                                "initiative_id": updated_init.initiative_id,
                                "decision": "reject",
                                "resolved_via": clean_via,
                            }
                        assistant_bubble = (
                            "Got it — leaving it as is."
                            if lang_en
                            else "Certo — deixei como está."
                        )

                    elif action_type == "snooze_initiative":
                        raw_req_min = payload.get("snooze_minutes")
                        req_min = (
                            max(5, min(10080, int(raw_req_min)))
                            if raw_req_min is not None
                            else None
                        )
                        if updated_init is not None:
                            updated_snoozed, plan = apply_snooze(
                                self._store,
                                user_id,
                                updated_init.initiative_id,
                                now=utc_now,
                                requested_minutes=req_min,
                                resolved_via=clean_via,
                                conn=conn,
                            )
                            if updated_snoozed is not None:
                                updated_init = updated_snoozed
                            feedback_record = ("snooze", updated_init.initiative_id, updated_init.topic_tags)
                            if plan.dismiss:
                                side_effect_ctx = {
                                    "initiative_id": updated_init.initiative_id,
                                    "decision": "cancel",
                                    "resolved_via": plan.resolved_via or "snoozed_out",
                                }
                                assistant_bubble = translate(
                                    "pulse.action.snoozed_out",
                                    locale="en" if lang_en else "pt-BR",
                                )
                            else:
                                side_effect_ctx = {
                                    "initiative_id": updated_init.initiative_id,
                                    "decision": "snooze",
                                    "resolved_via": clean_via,
                                }
                                snooze_min = plan.snooze_minutes
                                assistant_bubble = (
                                    f"Snoozed for {snooze_min} minutes."
                                    if lang_en
                                    else f"Adiado por {snooze_min} minutos."
                                )
                        else:
                            snooze_min = req_min or 60
                            assistant_bubble = (
                                f"Snoozed for {snooze_min} minutes."
                                if lang_en
                                else f"Adiado por {snooze_min} minutos."
                            )

                    elif action_type == "update_objective_tracking":
                        if updated_obj is None:
                            raise PulseNotFoundError("Linked objective not found for update_objective_tracking")
                        patch_kwargs: dict[str, Any] = {
                            "add_sources": payload.get("add_sources") or (),
                            "remove_sources": payload.get("remove_sources") or (),
                            "add_criteria": payload.get("add_criteria") or (),
                            "conn": conn,
                        }
                        if "cadence_minutes" in payload:
                            patch_kwargs["cadence_minutes"] = payload.get("cadence_minutes")
                        if "notes" in payload or "note" in payload:
                            patch_kwargs["notes"] = payload.get("notes") or payload.get("note")
                        if "auto_check_approved" in payload:
                            patch_kwargs["auto_check_approved"] = bool(payload.get("auto_check_approved"))
                        updated_obj = self._store.patch_objective_tracking_config(
                            user_id,
                            updated_obj.objective_id,
                            **patch_kwargs,
                        )
                        if updated_init is not None:
                            transitioned = self._store.transition_initiative_state(
                                user_id,
                                updated_init.initiative_id,
                                expected_states=("evaluating", "awaiting_approval", "ready", "snoozed"),
                                new_state="approved",
                                resolved_via=clean_via,
                                resolved_at=utc_now,
                                conn=conn,
                            )
                            if transitioned is not None:
                                updated_init = transitioned
                            side_effect_ctx = {
                                "initiative_id": updated_init.initiative_id,
                                "decision": "approve",
                                "resolved_via": clean_via,
                            }
                        exec_status = "approved"
                        assistant_bubble = (
                            f"Tracking updated for '{updated_obj.title}'."
                            if lang_en
                            else f"Rastreamento atualizado para '{updated_obj.title}'."
                        )

                    elif action_type == "confirm_objective":
                        if updated_obj is None:
                            raise PulseNotFoundError("Linked objective not found for confirm_objective")
                        sanitized_desc = _sanitize_confirmed_description(updated_obj.description)
                        updated_obj = self._store.update_objective(
                            user_id,
                            updated_obj.objective_id,
                            status="active",
                            description=sanitized_desc,
                            tainted=False,
                            conn=conn,
                        )
                        if updated_init is not None:
                            transitioned = self._store.transition_initiative_state(
                                user_id,
                                updated_init.initiative_id,
                                expected_states=("evaluating", "awaiting_approval", "ready", "snoozed"),
                                new_state="approved",
                                resolved_via=clean_via,
                                resolved_at=utc_now,
                                conn=conn,
                            )
                            if transitioned is not None:
                                updated_init = transitioned
                        exec_status = "approved"
                        assistant_bubble = (
                            f"Goal '{updated_obj.title}' is now active."
                            if lang_en
                            else f"Meta '{updated_obj.title}' ativada no acompanhamento."
                        )

                    elif action_type == "confirm_objectives":
                        raw_ids = payload.get("objective_ids")
                        obj_ids = [
                            str(oid).strip()
                            for oid in (raw_ids if isinstance(raw_ids, list) else [])
                            if str(oid).strip()
                        ]
                        if not obj_ids and updated_obj is not None:
                            obj_ids = [updated_obj.objective_id]
                        if not obj_ids:
                            raise PulseNotFoundError("No objective_ids provided for confirm_objectives")
                        confirmed_objs: list[PulseObjective] = []
                        for oid in obj_ids[:20]:
                            try:
                                current = self._store.get_objective(user_id, oid)
                            except PulseNotFoundError:
                                continue
                            # Guard: only confirm 'suggested' objectives belonging to this exact user_id AND pulse_id.
                            # Never resurrect 'rejected' or 'archived' objectives.
                            if current.pulse_id != insp.pulse.pulse_id or current.status != "suggested":
                                continue
                            try:
                                sanitized_desc = _sanitize_confirmed_description(current.description)
                                confirmed_objs.append(
                                    self._store.update_objective(
                                        user_id,
                                        oid,
                                        status="active",
                                        description=sanitized_desc,
                                        tainted=False,
                                        conn=conn,
                                    )
                                )
                            except PulseNotFoundError:
                                continue
                        if not confirmed_objs:
                            raise PulseNotFoundError("No suggested objectives found for confirm_objectives")
                        updated_obj = confirmed_objs[0]
                        exec_status = "approved"
                        count_confirmed = len(confirmed_objs)
                        assistant_bubble = (
                            f"Confirmed {count_confirmed} goal(s) — now actively tracking them."
                            if lang_en
                            else f"{count_confirmed} meta(s) confirmada(s) e ativa(s) no acompanhamento."
                        )

                    elif action_type == "trigger_objective_check":
                        if updated_obj is None:
                            raise PulseNotFoundError("Linked objective not found for trigger_objective_check")
                        checker = ObjectiveCheckExecutor(self._engine, self._store)
                        check_res = checker.check_objective(
                            user_id,
                            insp.pulse,
                            updated_obj,
                            now=utc_now,
                            persist=False,
                        )
                        updated_obj = self._store.record_objective_check(
                            user_id,
                            updated_obj.objective_id,
                            status=check_res.status,
                            summary=check_res.summary,
                            evidence=[e.to_dict() for e in check_res.evidence],
                            checked_at=utc_now,
                            conn=conn,
                        )
                        exec_status = "approved"
                        assistant_bubble = check_res.summary

                    elif action_type == "send_reply":
                        # P1-6 Single Producer invariant: NEVER call append_pulse_user_and_assistant_messages here!
                        needs_external_dispatch = True
                        exec_status = "queued"
                        reply_text = str(payload.get("text") or payload.get("message") or label).strip()
                        dispatch_intent_obj = {
                            "kind": "send_reply",
                            "idempotency_key": f"pulse-action:{resolution_id}",
                            "reply_text": reply_text,
                        }

                    # Append deterministic chat bubbles (NEVER for send_reply).
                    created_msgs: list[dict[str, object]] = []
                    if action_type != "send_reply" and append_chat_bubbles:
                        created_msgs = append_pulse_user_and_assistant_messages(
                            self._engine,
                            user_id=user_id,
                            pulse=insp.pulse,
                            user_text=user_bubble,
                            assistant_text=assistant_bubble,
                            now=utc_now,
                            conn=conn,
                        )

                    resolved_by_msg_id = (
                        str(created_msgs[0]["message_id"]) if created_msgs else resolved_by_message_id
                    )
                    mark_message_proactive_action_resolved(
                        conn,
                        user_id=user_id,
                        message_id=message_id,
                        group_id=group_id,
                        option_id=option_id,
                        resolved_via=clean_via,
                        resolved_by_message_id=resolved_by_msg_id,
                        resolved_at=utc_now,
                    )

                    base_result: dict[str, Any] = {
                        "resolution_id": resolution_id,
                        "pulse_id": pulse_id,
                        "message_id": message_id,
                        "group_id": group_id,
                        "option_id": option_id,
                        "execution_status": exec_status,
                        "dispatched": False,
                        "messages": created_msgs,
                        "initiative": updated_init.to_dict() if updated_init is not None else None,
                        "objective": updated_obj.to_dict() if updated_obj is not None else None,
                        "turn": None,
                    }

                    if needs_external_dispatch:
                        if dispatch_intent_obj is None and action_type == "approve_initiative" and updated_init is not None:
                            dispatch_intent_obj = {
                                "kind": "approve_initiative",
                                "idempotency_key": f"pulse-init:{updated_init.initiative_id}",
                                "initiative_id": updated_init.initiative_id,
                            }
                        assert dispatch_intent_obj is not None
                        dispatch_intent_obj["base_result"] = base_result
                        stored_payload = {"dispatch_intent": dispatch_intent_obj, **base_result}
                        upd = conn.execute(
                            update(pulse_action_resolutions)
                            .where(
                                pulse_action_resolutions.c.resolution_id == resolution_id,
                                pulse_action_resolutions.c.lease_token == my_token,
                                pulse_action_resolutions.c.state_version == observed_version,
                            )
                            .values(
                                status="dispatch_pending",
                                execution_status="queued",
                                result_json=_dumps_json(stored_payload),
                                state_version=pulse_action_resolutions.c.state_version + 1,
                                updated_at=now_db,
                            )
                        )
                        if int(upd.rowcount or 0) == 0:
                            raise _LeaseLostError("Fencing check failed while committing dispatch_pending")
                        pending_dispatch_intent = dispatch_intent_obj
                    else:
                        upd = conn.execute(
                            update(pulse_action_resolutions)
                            .where(
                                pulse_action_resolutions.c.resolution_id == resolution_id,
                                pulse_action_resolutions.c.lease_token == my_token,
                                pulse_action_resolutions.c.state_version == observed_version,
                            )
                            .values(
                                status="completed",
                                execution_status=exec_status,
                                result_json=_dumps_json(base_result),
                                state_version=pulse_action_resolutions.c.state_version + 1,
                                updated_at=now_db,
                            )
                        )
                        if int(upd.rowcount or 0) == 0:
                            raise _LeaseLostError("Fencing check failed while committing completed")
                        local_response = {
                            **base_result,
                            "status": "completed",
                            "idempotent_replay": False,
                        }
                    observed_version += 1
        except _LeaseLostError as exc:
            raise PulseActionConflictError(
                "action_in_progress",
                "Action lease was lost before local commit; transaction rolled back.",
            ) from exc
        except PulseActionConflictError:
            raise
        except Exception as exc:
            self._fenced_mark_failed(
                resolution_id=resolution_id,
                lease_token=my_token,
                expected_version=observed_version,
                error_message=str(exc) or exc.__class__.__name__,
                now=utc_now,
            )
            raise

        # Record feedback signal (outside core CAS tx; best-effort)
        if feedback_record is not None:
            sig_kind, sig_init_id, sig_tags = feedback_record
            try:
                PulseFeedbackService(self._engine).record_feedback(
                    user_id,
                    pulse_id,
                    sig_kind,
                    initiative_id=sig_init_id,
                    topic_tags=sig_tags,
                    now=utc_now,
                )
            except Exception:
                _LOGGER.debug("Feedback record failed after action resolution", exc_info=True)

        # Step 5: Execute durable external dispatch if needed.
        if pending_dispatch_intent is not None:
            final_response, dispatch_side_fx = self._execute_durable_dispatch(
                user_id=user_id,
                pulse=insp.pulse,
                resolution_id=resolution_id,
                lease_token=my_token,
                observed_version=observed_version,
                dispatch_intent=pending_dispatch_intent,
                resolved_via=clean_via,
                now=utc_now,
            )
            if dispatch_side_fx is not None:
                side_effect_ctx = dispatch_side_fx
        else:
            assert local_response is not None
            final_response = local_response

        try:
            from agentos.events.signal_bus import get_activity_signal_bus

            get_activity_signal_bus().notify(f"user:{user_id}")
        except Exception:
            pass

        bg_fn = self._emit_post_commit_events(
            user_id=user_id,
            pulse=insp.pulse,
            response=final_response,
            side_effect_ctx=side_effect_ctx,
            resolved_via=clean_via,
            now=utc_now,
            defer_notifications=defer_notifications,
        )
        return final_response, bg_fn

    def reconcile_pending_action_dispatches(
        self,
        now: datetime | None = None,
        *,
        stale_seconds: int = 60,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        """Autonomously recover stale ``dispatch_pending`` rows after a process crash (P1-2).

        Preserves ``status = 'dispatch_pending'`` during claim/redispach (NEVER regresses to ``'processing'``),
        so even a crash during the first redispach remains visible and recoverable on the next cycle.
        """
        utc_now = _utcnow(now)
        stale_cutoff = utc_now - timedelta(seconds=max(0, int(stale_seconds)))
        stale_cutoff_db = _db_dt(self._engine, stale_cutoff)
        now_db = _db_dt(self._engine, utc_now)

        with self._engine.connect() as conn:
            candidates = (
                conn.execute(
                    select(pulse_action_resolutions)
                    .where(
                        pulse_action_resolutions.c.status == "dispatch_pending",
                        pulse_action_resolutions.c.updated_at < stale_cutoff_db,
                    )
                    .order_by(pulse_action_resolutions.c.updated_at.asc())
                    .limit(max(1, int(limit)))
                )
                .mappings()
                .all()
            )

        recovered: list[dict[str, Any]] = []
        for row in candidates:
            rid = str(row["resolution_id"])
            opt_id = str(row["option_id"])
            prev_token = str(row["lease_token"])
            prev_version = int(row["state_version"])
            new_token = uuid.uuid4().hex

            # Strict CAS preserving status='dispatch_pending' (P1-2)
            with self._engine.begin() as conn:
                claimed = conn.execute(
                    update(pulse_action_resolutions)
                    .where(
                        pulse_action_resolutions.c.resolution_id == rid,
                        pulse_action_resolutions.c.option_id == opt_id,
                        pulse_action_resolutions.c.lease_token == prev_token,
                        pulse_action_resolutions.c.status == "dispatch_pending",
                        pulse_action_resolutions.c.updated_at < stale_cutoff_db,
                        pulse_action_resolutions.c.state_version == prev_version,
                    )
                    .values(
                        lease_token=new_token,
                        attempt_count=pulse_action_resolutions.c.attempt_count + 1,
                        state_version=pulse_action_resolutions.c.state_version + 1,
                        updated_at=now_db,
                    )
                )
                if int(claimed.rowcount or 0) == 0:
                    continue

            next_version = prev_version + 1
            saved_payload = _loads_json_dict(row.get("result_json"))
            dispatch_intent = (
                saved_payload.get("dispatch_intent")
                if isinstance(saved_payload.get("dispatch_intent"), dict)
                else None
            )
            if dispatch_intent is None:
                self._fenced_mark_failed(
                    resolution_id=rid,
                    lease_token=new_token,
                    expected_version=next_version,
                    error_message="Missing durable dispatch_intent payload",
                    now=utc_now,
                )
                continue

            uid = str(row["user_id"])
            pid = str(row["pulse_id"])
            try:
                pulse = self._store.get_pulse(uid, pid)
                resp, side_fx = self._execute_durable_dispatch(
                    user_id=uid,
                    pulse=pulse,
                    resolution_id=rid,
                    lease_token=new_token,
                    observed_version=next_version,
                    dispatch_intent=dispatch_intent,
                    resolved_via="reconciler",
                    now=utc_now,
                )
                self._emit_post_commit_events(
                    user_id=uid,
                    pulse=pulse,
                    response=resp,
                    side_effect_ctx=side_fx,
                    resolved_via="reconciler",
                    now=utc_now,
                    defer_notifications=False,
                )
                recovered.append(resp)
            except Exception:
                _LOGGER.warning(
                    "Autonomous dispatch_pending reconciliation failed for resolution_id=%s",
                    rid,
                    exc_info=True,
                )

        return recovered


__all__ = [
    "ActionInspection",
    "MAX_SNOOZE_COUNT",
    "PulseActionConflictError",
    "PulseActionResolver",
    "SNOOZE_ESCALATION_MINUTES",
    "SnoozePlan",
    "apply_snooze",
    "approve_and_dispatch_initiative",
    "compute_snooze_plan",
    "needs_orchestration_on_approve",
    "resolve_pre_snooze_state",
]
