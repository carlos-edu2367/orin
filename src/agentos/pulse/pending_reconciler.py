"""Deterministic reconciler ensuring awaiting-user Pulse initiatives appear in Pulse chat."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import json
import logging
from typing import Any
import uuid

from sqlalchemy import and_, or_, select
from sqlalchemy.engine import Engine

from agentos.i18n.messages import translate
from agentos.permissions.taint import is_turn_tainted
from agentos.persistence.postgres.schema import (
    conversation_messages,
    conversation_tool_records,
    pulse_initiatives,
)

from .action_resolver import needs_orchestration_on_approve
from .decision import is_in_quiet_hours
from .models import (
    TERMINAL_INITIATIVE_STATES,
    ProactivePacingConfig,
    PulseInitiative,
    PulseInstance,
)
from .proactive_delivery import deliver_proactive_chat_message
from .store import PulseStore

_LOGGER = logging.getLogger("agentos.pulse.pending_reconciler")

PENDING_RECONCILER_CURSOR_NAME = "pending_reconciler"
RECONCILIATION_COOLDOWN_SECONDS = 30 * 60
RECONCILIATION_MAX_DAILY_MESSAGES = 6
FIRST_RUN_SEED_EXPIRATION_DAYS = 3
STALE_READY_EXPIRATION_DAYS = 7
STALE_APPROVAL_EXPIRATION_DAYS = 14
MAX_RECONCILED_MESSAGES_PER_CYCLE = 3
MAX_BATCH_INTRO_DISPLAY_COUNT = 9
CHAT_SCAN_LIMIT = 250
_CHAT_LOOKUP_CHUNK_SIZE = 40
EXCLUDED_READY_KINDS: tuple[str, ...] = ("feed_item", "daily_digest")

_URGENCY_RANK: dict[str, int] = {
    "immediate": 3,
    "normal": 2,
}


@dataclass(frozen=True, slots=True)
class PendingReconciliationResult:
    delivered_message_ids: tuple[str, ...] = ()
    reconciled_initiative_ids: tuple[str, ...] = ()
    expired_initiative_ids: tuple[str, ...] = ()
    reopened_snoozed_ids: tuple[str, ...] = ()
    skipped_reason: str | None = None
    seed_notice_message_id: str | None = None

    @property
    def delivered_message_id(self) -> str | None:
        return self.delivered_message_ids[0] if self.delivered_message_ids else None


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


def _db_dt(engine: Engine, value: datetime | None) -> datetime | None:
    dt = _ensure_utc(value)
    if dt is None:
        return None
    if engine.dialect.name == "sqlite":
        return dt.replace(tzinfo=None)
    return dt


def _parse_iso_utc(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return _ensure_utc(raw)
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    return _ensure_utc(parsed)


def _resolve_locale(effective_language: str | None, pulse: PulseInstance) -> str:
    raw = str(effective_language or pulse.response_language or "").strip().lower()
    if raw.startswith("en"):
        return "en"
    return "pt-BR"


def _loads_metadata(raw: Any) -> dict[str, Any]:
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


def _extract_initiative_ids_from_metadata(meta: Mapping[str, Any]) -> set[str]:
    found: set[str] = set()
    single_id = meta.get("source_initiative_id")
    if isinstance(single_id, str) and single_id.strip():
        found.add(single_id.strip())
    multi_ids = meta.get("source_initiative_ids")
    if isinstance(multi_ids, list):
        for item in multi_ids:
            if isinstance(item, str) and item.strip():
                found.add(item.strip())
    actions = meta.get("proactive_actions")
    if isinstance(actions, Mapping):
        act_init_id = actions.get("initiative_id")
        if isinstance(act_init_id, str) and act_init_id.strip():
            found.add(act_init_id.strip())
        act_init_ids = actions.get("initiative_ids")
        if isinstance(act_init_ids, list):
            for item in act_init_ids:
                if isinstance(item, str) and item.strip():
                    found.add(item.strip())
        options = actions.get("options")
        if isinstance(options, list):
            for opt in options:
                if isinstance(opt, Mapping):
                    payload = opt.get("payload")
                    if isinstance(payload, Mapping):
                        opt_iid = payload.get("initiative_id")
                        if isinstance(opt_iid, str) and opt_iid.strip():
                            found.add(opt_iid.strip())
    return found


def _find_delivered_in_chat_single_query(
    engine: Engine,
    user_id: str,
    conversation_id: str | None,
    initiative_ids: Sequence[str],
) -> tuple[dict[str, tuple[str, datetime | None]], dict[str, tuple[str, datetime | None]]]:
    """Query the primary conversation ONCE for ``initiative_ids`` and split by role in memory.

    Returns ``(delivered_any, delivered_result)`` where each maps
    ``initiative_id -> (latest_message_id, latest_created_at_utc)``.
    """
    cid = str(conversation_id or "").strip()
    clean_ids = sorted({str(iid or "").strip() for iid in initiative_ids if str(iid or "").strip()})
    if not cid or not clean_ids:
        return {}, {}
    wanted = set(clean_ids)
    matched_any: dict[str, tuple[str, datetime | None]] = {}
    matched_result: dict[str, tuple[str, datetime | None]] = {}

    with engine.connect() as conn:
        for idx in range(0, len(clean_ids), _CHAT_LOOKUP_CHUNK_SIZE):
            chunk = clean_ids[idx : idx + _CHAT_LOOKUP_CHUNK_SIZE]
            rows = (
                conn.execute(
                    select(
                        conversation_messages.c.message_id,
                        conversation_messages.c.metadata_json,
                        conversation_messages.c.created_at,
                    )
                    .where(
                        conversation_messages.c.conversation_id == cid,
                        conversation_messages.c.user_id == user_id,
                        conversation_messages.c.role == "assistant",
                        conversation_messages.c.metadata_json.is_not(None),
                        or_(*[conversation_messages.c.metadata_json.contains(iid) for iid in chunk]),
                    )
                    .order_by(conversation_messages.c.sequence.desc())
                )
                .mappings()
                .all()
            )
            for row in rows:
                meta = _loads_metadata(row.get("metadata_json"))
                if not meta:
                    continue
                msg_role = str(meta.get("pulse_message_role") or "").strip().lower()
                msg_id = str(row.get("message_id") or "").strip()
                msg_ts = _ensure_utc(row.get("created_at"))
                for iid in _extract_initiative_ids_from_metadata(meta):
                    if iid not in wanted:
                        continue
                    if iid not in matched_any:
                        matched_any[iid] = (msg_id, msg_ts)
                    if msg_role == "result" and iid not in matched_result:
                        matched_result[iid] = (msg_id, msg_ts)
    return matched_any, matched_result


def has_chat_delivery_marker(initiative: PulseInitiative) -> bool:
    """Return True when the initiative metadata already carries its required chat delivery marker."""
    meta = initiative.metadata if isinstance(initiative.metadata, Mapping) else {}
    if initiative.orchestrated_conversation_id:
        return bool(
            isinstance(meta.get("chat_result_message_id"), str)
            and meta["chat_result_message_id"].strip()
        )
    return bool(
        (isinstance(meta.get("chat_message_id"), str) and meta["chat_message_id"].strip())
        or (isinstance(meta.get("chat_delivered_at"), str) and meta["chat_delivered_at"].strip())
    )


def find_delivered_initiatives_in_chat(
    engine: Engine,
    user_id: str,
    conversation_id: str | None,
    initiative_ids: Sequence[str],
    *,
    role_filter: str | None = None,
) -> dict[str, tuple[str, datetime | None]]:
    """Query the ENTIRE primary conversation for messages matching specific ``initiative_ids``.

    Returns ``{initiative_id: (latest_message_id, latest_created_at_utc)}`` without any sliding
    row-count window so old delivered initiatives are never mistakenly re-delivered.
    """
    clean_role = str(role_filter or "").strip().lower() or None
    if clean_role is None:
        matched_any, _ = _find_delivered_in_chat_single_query(
            engine, user_id, conversation_id, initiative_ids
        )
        return matched_any
    if clean_role == "result":
        _, matched_result = _find_delivered_in_chat_single_query(
            engine, user_id, conversation_id, initiative_ids
        )
        return matched_result

    cid = str(conversation_id or "").strip()
    clean_ids = sorted({str(iid or "").strip() for iid in initiative_ids if str(iid or "").strip()})
    if not cid or not clean_ids:
        return {}
    wanted = set(clean_ids)
    matched: dict[str, tuple[str, datetime | None]] = {}

    with engine.connect() as conn:
        for idx in range(0, len(clean_ids), _CHAT_LOOKUP_CHUNK_SIZE):
            chunk = clean_ids[idx : idx + _CHAT_LOOKUP_CHUNK_SIZE]
            rows = (
                conn.execute(
                    select(
                        conversation_messages.c.message_id,
                        conversation_messages.c.metadata_json,
                        conversation_messages.c.created_at,
                    )
                    .where(
                        conversation_messages.c.conversation_id == cid,
                        conversation_messages.c.user_id == user_id,
                        conversation_messages.c.role == "assistant",
                        conversation_messages.c.metadata_json.is_not(None),
                        or_(*[conversation_messages.c.metadata_json.contains(iid) for iid in chunk]),
                    )
                    .order_by(conversation_messages.c.sequence.desc())
                )
                .mappings()
                .all()
            )
            for row in rows:
                meta = _loads_metadata(row.get("metadata_json"))
                if not meta:
                    continue
                msg_role = str(meta.get("pulse_message_role") or "").strip().lower()
                if msg_role != clean_role:
                    continue
                msg_id = str(row.get("message_id") or "").strip()
                msg_ts = _ensure_utc(row.get("created_at"))
                for iid in _extract_initiative_ids_from_metadata(meta):
                    if iid in wanted and iid not in matched:
                        matched[iid] = (msg_id, msg_ts)
    return matched


def list_delivered_initiative_ids_in_chat(
    engine: Engine,
    user_id: str,
    conversation_id: str | None,
    *,
    limit: int = CHAT_SCAN_LIMIT,
    role_filter: str | None = None,
    initiative_ids: Sequence[str] | None = None,
) -> set[str]:
    """Return initiative IDs already referenced by assistant messages in the Pulse primary chat.

    When ``initiative_ids`` is given, queries the entire conversation targeted at those IDs
    (no row window). Otherwise scans up to ``limit`` most recent messages.
    """
    if initiative_ids is not None:
        return set(
            find_delivered_initiatives_in_chat(
                engine,
                user_id,
                conversation_id,
                initiative_ids,
                role_filter=role_filter,
            ).keys()
        )
    cid = str(conversation_id or "").strip()
    if not cid:
        return set()
    clean_role = str(role_filter or "").strip().lower() or None
    scan_limit = max(1, min(1000, int(limit)))
    with engine.connect() as conn:
        rows = conn.execute(
            select(conversation_messages.c.metadata_json)
            .where(
                conversation_messages.c.conversation_id == cid,
                conversation_messages.c.user_id == user_id,
                conversation_messages.c.role == "assistant",
                conversation_messages.c.metadata_json.is_not(None),
            )
            .order_by(conversation_messages.c.sequence.desc())
            .limit(scan_limit)
        ).scalars().all()

    delivered: set[str] = set()
    for raw in rows:
        meta = _loads_metadata(raw)
        if not meta:
            continue
        if clean_role is not None:
            msg_role = str(meta.get("pulse_message_role") or "").strip().lower()
            if msg_role != clean_role:
                continue
        delivered.update(_extract_initiative_ids_from_metadata(meta))
    return delivered


def is_initiative_delivered_in_chat(
    initiative: PulseInitiative,
    delivered_chat_ids: set[str] | Mapping[str, tuple[str, datetime | None]],
    *,
    delivered_result_chat_ids: set[str] | Mapping[str, tuple[str, datetime | None]] | None = None,
) -> bool:
    """Check both initiative metadata and primary conversation history for prior delivery.

    For orchestrated initiatives (``orchestrated_conversation_id`` set), creation messages do not
    satisfy result delivery — a result message (``pulse_message_role == "result"`` or
    ``metadata["chat_result_message_id"]``) is required.
    For initiatives reopened after snooze expiry (``metadata["snooze_reopened_at"]``), chat
    messages predating the reopen timestamp do not suppress re-delivery.
    """
    meta = initiative.metadata if isinstance(initiative.metadata, Mapping) else {}
    reopened_at = _parse_iso_utc(meta.get("snooze_reopened_at"))

    def _matches_chat(
        lookup: set[str] | Mapping[str, tuple[str, datetime | None]] | None,
    ) -> bool:
        if lookup is None:
            return False
        if isinstance(lookup, Mapping):
            hit = lookup.get(initiative.initiative_id)
            if hit is None:
                return False
            if reopened_at is not None:
                _mid, msg_ts = hit
                if msg_ts is not None and msg_ts < reopened_at:
                    return False
            return True
        if reopened_at is not None:
            return False
        return initiative.initiative_id in lookup

    if initiative.orchestrated_conversation_id:
        if (
            isinstance(meta.get("chat_result_message_id"), str)
            and meta["chat_result_message_id"].strip()
        ):
            return True
        if _matches_chat(delivered_result_chat_ids):
            return True
        return False

    if isinstance(meta.get("chat_message_id"), str) and meta["chat_message_id"].strip():
        return True
    if isinstance(meta.get("chat_delivered_at"), str) and meta["chat_delivered_at"].strip():
        return True
    if _matches_chat(delivered_chat_ids):
        return True
    return False


def mark_initiatives_chat_delivered(
    store: PulseStore,
    user_id: str,
    initiatives: Sequence[PulseInitiative],
    *,
    message_id: str,
    delivered_at: datetime,
    is_result: bool = False,
) -> None:
    """Persist ``chat_message_id`` (and ``chat_result_message_id`` for results) via atomic metadata merge."""
    clean_msg_id = str(message_id or "").strip()
    if not clean_msg_id:
        return
    ts_iso = _utcnow(delivered_at).isoformat()
    for init in initiatives:
        updates: dict[str, Any] = {
            "chat_message_id": clean_msg_id,
            "chat_delivered_at": ts_iso,
        }
        if is_result or bool(init.orchestrated_conversation_id):
            updates["chat_result_message_id"] = clean_msg_id
            updates["chat_result_delivered_at"] = ts_iso
        try:
            store.merge_initiative_metadata(user_id, init.initiative_id, updates)
        except Exception:
            _LOGGER.debug(
                "Could not mark chat_message_id on initiative=%s for user=%s",
                init.initiative_id,
                user_id,
                exc_info=True,
            )


def build_orchestrated_result_actions(
    initiative: PulseInitiative,
    *,
    effective_language: str,
) -> dict[str, Any]:
    """Build closing action chips ("Ok, visto" / "Descartar") for a finished orchestrated result."""
    locale = "en" if str(effective_language or "").strip().lower().startswith("en") else "pt-BR"
    return {
        "action_group_id": f"actgrp_{uuid.uuid4().hex[:12]}",
        "initiative_id": initiative.initiative_id,
        "objective_id": initiative.objective_id,
        "prompt": translate("pulse.orchestrated_result.close_prompt", locale=locale),
        "options": [
            {
                "id": "opt_ack",
                "label": translate("pulse.orchestrated_result.ack_chip", locale=locale),
                "decision": "approve",
                "action_type": "approve_initiative",
                "style": "primary",
                "payload": {"initiative_id": initiative.initiative_id},
            },
            {
                "id": "opt_reject",
                "label": translate("pulse.orchestrated_result.discard_chip", locale=locale),
                "decision": "reject",
                "action_type": "reject_initiative",
                "style": "secondary",
                "payload": {"initiative_id": initiative.initiative_id},
            },
        ],
        "resolved_option_id": None,
        "resolved_at": None,
        "resolved_via": None,
        "resolved_by_message_id": None,
    }


def build_reconciled_actions_for_single(
    initiative: PulseInitiative,
    *,
    effective_language: str,
    quick_actions: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a ``proactive_actions`` block for a single pending initiative with honest chip labels."""
    locale = "en" if str(effective_language or "").strip().lower().startswith("en") else "pt-BR"
    if isinstance(quick_actions, Mapping) and quick_actions.get("options"):
        options = [dict(o) for o in quick_actions["options"][:3] if isinstance(o, Mapping)]
        if options:
            return {
                "action_group_id": f"actgrp_{uuid.uuid4().hex[:12]}",
                "initiative_id": initiative.initiative_id,
                "objective_id": initiative.objective_id,
                "prompt": str(quick_actions.get("prompt") or "").strip()[:200],
                "options": options,
                "resolved_option_id": None,
                "resolved_at": None,
                "resolved_via": None,
                "resolved_by_message_id": None,
            }

    if initiative.orchestrated_conversation_id:
        return build_orchestrated_result_actions(initiative, effective_language=locale)

    state = str(initiative.state or "").strip().lower()
    if state == "awaiting_approval":
        prompt_key = "pulse.pending_reconciler.single_prompt"
        approve_key = "pulse.pending_reconciler.approve_chip"
        snooze_key = "pulse.pending_reconciler.snooze_chip"
    else:
        # Non-orchestrated `ready` initiatives are informational: approving marks them reviewed
        # without dispatching an execution turn.
        prompt_key = "pulse.pending_reconciler.ready_prompt"
        approve_key = "pulse.pending_reconciler.ack_chip"
        snooze_key = "pulse.pending_reconciler.remind_later_chip"

    options = [
        {
            "id": "opt_approve",
            "label": translate(approve_key, locale=locale),
            "decision": "approve",
            "action_type": "approve_initiative",
            "style": "primary",
            "payload": {"initiative_id": initiative.initiative_id},
        },
        {
            "id": "opt_snooze",
            "label": translate(snooze_key, locale=locale),
            "decision": "snooze",
            "action_type": "snooze_initiative",
            "style": "secondary",
            "payload": {"initiative_id": initiative.initiative_id, "snooze_minutes": 60},
        },
        {
            "id": "opt_reject",
            "label": translate("pulse.pending_reconciler.reject_chip", locale=locale),
            "decision": "reject",
            "action_type": "reject_initiative",
            "style": "secondary",
            "payload": {"initiative_id": initiative.initiative_id},
        },
    ]
    return {
        "action_group_id": f"actgrp_{uuid.uuid4().hex[:12]}",
        "initiative_id": initiative.initiative_id,
        "objective_id": initiative.objective_id,
        "prompt": translate(prompt_key, locale=locale),
        "options": options,
        "resolved_option_id": None,
        "resolved_at": None,
        "resolved_via": None,
        "resolved_by_message_id": None,
    }


def format_single_pending_message(
    initiative: PulseInitiative,
    *,
    effective_language: str,
) -> str:
    """Format a concise chat message for a single awaiting-user initiative."""
    locale = "en" if str(effective_language or "").strip().lower().startswith("en") else "pt-BR"
    title = " ".join(initiative.title.split()).strip()
    meta = initiative.metadata if isinstance(initiative.metadata, Mapping) else {}
    proactive_body = str(meta.get("proactive_message") or "").strip()
    summary = " ".join(str(initiative.summary_markdown or "").split()).strip()
    why_now = " ".join(str(initiative.why_now or "").split()).strip()

    body = proactive_body or summary or why_now
    if len(body) > 420:
        body = body[:417].rstrip() + "…"

    lines: list[str] = []
    if title:
        lines.append(f"**{title}**")
    if body and body.lower() != title.lower():
        lines.append(body)
    if initiative.tainted:
        lines.append(f"_{translate('pulse.taint_approval_required', locale=locale)}_")
    return "\n".join(lines).strip()


def _reactivate_due_snoozed_initiatives(
    engine: Engine,
    store: PulseStore,
    user_id: str,
    pulse_id: str,
    *,
    now: datetime,
) -> list[str]:
    """Restore ``snoozed`` initiatives whose ``snoozed_until`` elapsed to their pre-snooze state.

    Uses ``metadata.pre_snooze_state`` when recorded (``awaiting_approval`` or ``ready``), falling
    back to ``needs_orchestration_on_approve(init)`` evaluated on the still-snoozed initiative so
    proposals requiring human approval keep their approval semantics and primary chip.
    """
    now_db = _db_dt(engine, now)
    with engine.connect() as conn:
        due_rows = (
            conn.execute(
                select(pulse_initiatives).where(
                    pulse_initiatives.c.user_id == user_id,
                    pulse_initiatives.c.pulse_id == pulse_id,
                    pulse_initiatives.c.state == "snoozed",
                    pulse_initiatives.c.snoozed_until.is_not(None),
                    pulse_initiatives.c.snoozed_until <= now_db,
                )
            )
            .mappings()
            .all()
        )

    reopened: list[str] = []
    reopen_iso = now.isoformat()
    for row in due_rows:
        init = store._row_to_initiative(row)
        iid = init.initiative_id
        meta = init.metadata if isinstance(init.metadata, Mapping) else {}
        saved_pre = str(meta.get("pre_snooze_state") or "").strip().lower()
        if saved_pre in ("awaiting_approval", "ready"):
            target_state = saved_pre
        else:
            target_state = "awaiting_approval" if needs_orchestration_on_approve(init) else "ready"
        transitioned = store.transition_initiative_state(
            user_id,
            iid,
            expected_states=("snoozed",),
            new_state=target_state,
            snoozed_until=None,
        )
        if transitioned is not None:
            try:
                store.merge_initiative_metadata(
                    user_id,
                    iid,
                    {"snooze_reopened_at": reopen_iso},
                    remove_keys=("chat_message_id", "chat_delivered_at"),
                )
            except Exception:
                _LOGGER.debug(
                    "Could not clear chat_message_id on reopened snoozed initiative=%s",
                    iid,
                    exc_info=True,
                )
            reopened.append(iid)
    return reopened


def _list_awaiting_user_initiatives(
    engine: Engine,
    store: PulseStore,
    user_id: str,
    pulse_id: str,
) -> list[PulseInitiative]:
    """Query non-digest initiatives waiting for user action (``awaiting_approval`` or non-feed/digest ``ready``)."""
    with engine.connect() as conn:
        rows = (
            conn.execute(
                select(pulse_initiatives)
                .where(
                    pulse_initiatives.c.user_id == user_id,
                    pulse_initiatives.c.pulse_id == pulse_id,
                    pulse_initiatives.c.urgency != "digest",
                    or_(
                        pulse_initiatives.c.state == "awaiting_approval",
                        and_(
                            pulse_initiatives.c.state == "ready",
                            pulse_initiatives.c.kind.notin_(EXCLUDED_READY_KINDS),
                        ),
                    ),
                )
                .order_by(pulse_initiatives.c.created_at.desc())
                .limit(200)
            )
            .mappings()
            .all()
        )
    return [store._row_to_initiative(r) for r in rows]


def _load_orchestrated_result_payload(
    engine: Engine,
    user_id: str,
    conversation_id: str,
) -> tuple[str, bool] | None:
    """Return ``(assistant_text, conv_tainted)`` when a real assistant answer exists in the dispatch chat."""
    cid = str(conversation_id or "").strip()
    if not cid:
        return None
    with engine.connect() as conn:
        last_asst = conn.execute(
            select(conversation_messages.c.content)
            .where(
                conversation_messages.c.conversation_id == cid,
                conversation_messages.c.user_id == user_id,
                conversation_messages.c.role == "assistant",
            )
            .order_by(conversation_messages.c.sequence.desc())
            .limit(1)
        ).scalar()
        assistant_text = str(last_asst or "").strip()
        if not assistant_text:
            return None

        raw_metas = list(
            conn.execute(
                select(conversation_messages.c.metadata_json)
                .where(
                    conversation_messages.c.conversation_id == cid,
                    conversation_messages.c.user_id == user_id,
                    conversation_messages.c.metadata_json.is_not(None),
                )
                .order_by(conversation_messages.c.sequence.desc())
                .limit(100)
            )
            .scalars()
            .all()
        )
        # Also query directly for any older tainted message beyond the latest 100.
        extra_tainted_metas = (
            conn.execute(
                select(conversation_messages.c.metadata_json)
                .where(
                    conversation_messages.c.conversation_id == cid,
                    conversation_messages.c.user_id == user_id,
                    conversation_messages.c.metadata_json.is_not(None),
                    conversation_messages.c.metadata_json.contains("tainted"),
                )
                .order_by(conversation_messages.c.sequence.desc())
                .limit(20)
            )
            .scalars()
            .all()
        )
        raw_metas.extend(extra_tainted_metas)
        tool_rows = (
            conn.execute(
                select(conversation_tool_records.c.tool_name)
                .where(
                    conversation_tool_records.c.conversation_id == cid,
                    conversation_tool_records.c.user_id == user_id,
                )
                .order_by(conversation_tool_records.c.sequence.desc())
                .limit(200)
            )
            .mappings()
            .all()
        )
    history_meta = [_loads_metadata(raw) for raw in raw_metas if raw]
    conv_tainted = is_turn_tainted(history_meta, [dict(r) for r in tool_rows])
    return assistant_text, conv_tainted


def _get_last_pulse_user_message_at(
    engine: Engine,
    user_id: str,
    conversation_id: str | None,
) -> datetime | None:
    cid = str(conversation_id or "").strip()
    if not cid:
        return None
    with engine.connect() as conn:
        raw_ts = conn.execute(
            select(conversation_messages.c.created_at)
            .where(
                conversation_messages.c.conversation_id == cid,
                conversation_messages.c.user_id == user_id,
                conversation_messages.c.role == "user",
            )
            .order_by(conversation_messages.c.sequence.desc())
            .limit(1)
        ).scalar()
    return _ensure_utc(raw_ts)


def _sort_key(init: PulseInitiative) -> tuple[int, float, float]:
    urg = _URGENCY_RANK.get(str(init.urgency or "").strip().lower(), 1)
    score = float(init.composite_score or 0.0)
    ts = _ensure_utc(init.created_at or init.updated_at)
    epoch = ts.timestamp() if ts is not None else 0.0
    return (urg, score, epoch)


def _persist_reconciler_cursor(
    store: PulseStore,
    user_id: str,
    pulse_id: str,
    cursor: Mapping[str, Any],
    *,
    last_delta_count: int = 0,
) -> None:
    store.set_cursor(
        user_id,
        pulse_id,
        PENDING_RECONCILER_CURSOR_NAME,
        dict(cursor),
        last_delta_count=last_delta_count,
    )


def _expire_initiative(
    store: PulseStore,
    user_id: str,
    pulse_id: str,
    init: PulseInitiative,
    *,
    utc_now: datetime,
) -> bool:
    transitioned = store.transition_initiative_state(
        user_id,
        init.initiative_id,
        expected_states=(init.state,),
        new_state="cancelled",
        resolved_via="expired",
        resolved_at=utc_now,
    )
    if transitioned is None:
        return False
    try:
        store.emit_event(
            user_id,
            pulse_id,
            "pulse.initiative.resolved",
            {
                "initiative_id": init.initiative_id,
                "decision": "cancelled",
                "state": "cancelled",
                "resolved_via": "expired",
                "tainted": init.tainted,
            },
            created_at=utc_now,
        )
    except Exception:
        _LOGGER.debug(
            "Could not emit resolved event for expired initiative=%s",
            init.initiative_id,
            exc_info=True,
        )
    return True


def reconcile_pending_initiatives(
    engine: Engine,
    store: PulseStore,
    user_id: str,
    pulse: PulseInstance,
    *,
    effective_language: str | None = None,
    now: datetime | None = None,
    pacing_config: ProactivePacingConfig | None = None,
    last_user_chat_at: datetime | None = None,
    on_progress: Callable[[], None] | None = None,
    enforce_cooldown: bool = True,
) -> PendingReconciliationResult:
    """Ensure awaiting-user non-digest initiatives are surfaced in Pulse chat and expire stale backlog.

    Deterministic (zero-LLM):
    1. Reopens ``snoozed`` initiatives whose ``snoozed_until <= now`` back to ``ready`` (clearing
       prior chat delivery markers so a fresh reminder is delivered).
    2. First-run seed per pulse (``cursor.seeded_at``): expires pre-seed pending items older than
       3 days; afterwards expires ``ready`` > 7 days and ``awaiting_approval`` > 14 days into
       ``cancelled`` / ``resolved_via='expired'``.
    3. Excludes ``urgency='digest'`` (handled by ``_consolidate_daily_digest``).
    4. Checks the ENTIRE primary chat for existing deliveries targeted by ``initiative_id`` and
       backfills ``chat_message_id`` on matched initiatives.
    5. For orchestrated initiatives without ``chat_result_message_id``, delivers only when a real
       assistant answer exists in ``orchestrated_conversation_id`` using the shared orchestrator
       result formatter (with closing chips, never "Yes, go ahead").
    6. Enforces ``proactive_chat_enabled``, Quiet Hours, active-chat grace (10 min), 30-min
       cooldown, and a per-pulse daily cap of 6 messages; delivers up to 3 individual messages per
       run, persisting the cooldown cursor incrementally.
    """
    utc_now = _utcnow(now)
    locale = _resolve_locale(effective_language, pulse)

    if callable(on_progress):
        on_progress()

    # 0. Initialize first-run seed cursor per pulse so upgrade backlog >3d is expired silently.
    cursor_state = dict(store.get_cursor(pulse.pulse_id, PENDING_RECONCILER_CURSOR_NAME) or {})
    is_first_seed = not bool(cursor_state.get("seeded_at"))
    seeded_at = _parse_iso_utc(cursor_state.get("seeded_at")) or utc_now
    if is_first_seed:
        cursor_state["seeded_at"] = utc_now.isoformat()
        _persist_reconciler_cursor(store, user_id, pulse.pulse_id, cursor_state, last_delta_count=0)

    # 1. Reopen snoozed initiatives whose snooze deadline elapsed.
    reopened_ids = _reactivate_due_snoozed_initiatives(
        engine,
        store,
        user_id,
        pulse.pulse_id,
        now=utc_now,
    )

    pending = _list_awaiting_user_initiatives(engine, store, user_id, pulse.pulse_id)
    if not pending:
        return PendingReconciliationResult(
            reopened_snoozed_ids=tuple(reopened_ids),
            skipped_reason="none_pending",
        )

    # 2. Expire stale initiatives:
    #    - First run seed: any pending item created before seeded_at and > 3 days old.
    #    - Ongoing: `ready` > 7 days and `awaiting_approval` > 14 days.
    seed_cutoff = utc_now - timedelta(days=FIRST_RUN_SEED_EXPIRATION_DAYS)
    ready_cutoff = utc_now - timedelta(days=STALE_READY_EXPIRATION_DAYS)
    approval_cutoff = utc_now - timedelta(days=STALE_APPROVAL_EXPIRATION_DAYS)
    expired_ids: list[str] = []
    seed_expired_ids: list[str] = []
    active_pending: list[PulseInitiative] = []
    for init in pending:
        init_ts = _ensure_utc(init.created_at or init.updated_at)
        should_expire = False
        expired_by_seed = False
        if init_ts is not None:
            if is_first_seed and init_ts < seeded_at and init_ts < seed_cutoff:
                should_expire = True
                expired_by_seed = True
            elif init.state == "ready" and init_ts < ready_cutoff:
                should_expire = True
            elif init.state == "awaiting_approval" and init_ts < approval_cutoff:
                should_expire = True
        if should_expire:
            if _expire_initiative(store, user_id, pulse.pulse_id, init, utc_now=utc_now):
                expired_ids.append(init.initiative_id)
                if expired_by_seed:
                    seed_expired_ids.append(init.initiative_id)
            continue
        active_pending.append(init)

    pacing = pacing_config if pacing_config is not None else ProactivePacingConfig.from_pulse(pulse)
    in_quiet = bool(pulse.quiet_hours) and is_in_quiet_hours(pulse.quiet_hours, utc_now)

    # MINOR-5: When first-run seed archives expired backlog, post ONE short honest notice (outside quiet hours).
    seed_notice_msg_id: str | None = None
    if is_first_seed and seed_expired_ids and pacing.proactive_chat_enabled and not in_quiet:
        seed_count = len(seed_expired_ids)
        notice_key = (
            "pulse.pending_reconciler.seed_archived_one"
            if seed_count == 1
            else "pulse.pending_reconciler.seed_archived_many"
        )
        notice_text = translate(notice_key, locale=locale, count=seed_count)
        try:
            notice_delivery = deliver_proactive_chat_message(
                engine,
                user_id=user_id,
                pulse=pulse,
                content=notice_text,
                metadata={
                    "reconciled_pending": True,
                    "seed_archived_count": seed_count,
                },
                message_kind="proactive",
                now=utc_now,
            )
            if notice_delivery and notice_delivery.get("message_id"):
                seed_notice_msg_id = str(notice_delivery["message_id"])
        except Exception:
            _LOGGER.debug(
                "Could not deliver seed-archived notice for pulse=%s",
                pulse.pulse_id,
                exc_info=True,
            )

    if not active_pending:
        return PendingReconciliationResult(
            expired_initiative_ids=tuple(expired_ids),
            reopened_snoozed_ids=tuple(reopened_ids),
            skipped_reason="expired_only",
            seed_notice_message_id=seed_notice_msg_id,
        )

    # 3. Query primary chat ONLY for candidates lacking a metadata delivery marker, in ONE query.
    primary_cid = pulse.primary_conversation_id
    if not primary_cid:
        try:
            refreshed_pulse = store.get_pulse(user_id, pulse.pulse_id)
            primary_cid = refreshed_pulse.primary_conversation_id
        except Exception:
            primary_cid = None

    unmarked_pending = [init for init in active_pending if not has_chat_delivery_marker(init)]
    if not unmarked_pending:
        return PendingReconciliationResult(
            expired_initiative_ids=tuple(expired_ids),
            reopened_snoozed_ids=tuple(reopened_ids),
            skipped_reason="already_delivered",
            seed_notice_message_id=seed_notice_msg_id,
        )

    candidate_ids = [init.initiative_id for init in unmarked_pending]
    delivered_chat_map, delivered_result_map = _find_delivered_in_chat_single_query(
        engine,
        user_id,
        primary_cid,
        candidate_ids,
    )

    undelivered: list[PulseInitiative] = []
    for init in unmarked_pending:
        if is_initiative_delivered_in_chat(
            init,
            delivered_chat_map,
            delivered_result_chat_ids=delivered_result_map,
        ):
            # Backfill metadata marker so future cycles skip without scanning chat.
            if init.orchestrated_conversation_id:
                hit = delivered_result_map.get(init.initiative_id)
                if hit and hit[0]:
                    mark_initiatives_chat_delivered(
                        store,
                        user_id,
                        [init],
                        message_id=hit[0],
                        delivered_at=hit[1] or utc_now,
                        is_result=True,
                    )
            else:
                hit = delivered_chat_map.get(init.initiative_id)
                if hit and hit[0]:
                    mark_initiatives_chat_delivered(
                        store,
                        user_id,
                        [init],
                        message_id=hit[0],
                        delivered_at=hit[1] or utc_now,
                    )
            continue
        undelivered.append(init)

    if not undelivered:
        return PendingReconciliationResult(
            expired_initiative_ids=tuple(expired_ids),
            reopened_snoozed_ids=tuple(reopened_ids),
            skipped_reason="already_delivered",
            seed_notice_message_id=seed_notice_msg_id,
        )

    # 4. For orchestrated initiatives without chat_result_message_id, require a real assistant answer.
    orchestrated_payloads: dict[str, tuple[str, bool]] = {}
    ready_to_deliver: list[PulseInitiative] = []
    for init in undelivered:
        if (
            isinstance(init.metadata, Mapping)
            and init.metadata.get("paused_turn") is True
            and init.metadata.get("paused_turn_id")
            and init.metadata.get("conversation_id")
        ):
            from .task_events import is_paused_turn_still_stalled

            if not is_paused_turn_still_stalled(
                engine,
                user_id=user_id,
                conversation_id=str(init.metadata["conversation_id"]),
                turn_id=str(init.metadata["paused_turn_id"]),
                now=utc_now,
            ):
                if _expire_initiative(store, user_id, pulse.pulse_id, init, utc_now=utc_now):
                    expired_ids.append(init.initiative_id)
                continue
        if init.orchestrated_conversation_id:
            payload = _load_orchestrated_result_payload(
                engine,
                user_id,
                init.orchestrated_conversation_id,
            )
            if payload is None:
                continue
            orchestrated_payloads[init.initiative_id] = payload
        ready_to_deliver.append(init)

    if not ready_to_deliver:
        return PendingReconciliationResult(
            expired_initiative_ids=tuple(expired_ids),
            reopened_snoozed_ids=tuple(reopened_ids),
            skipped_reason="orchestrated_no_result",
            seed_notice_message_id=seed_notice_msg_id,
        )

    # 5. Respect pacing proactive_chat_enabled.
    if not pacing.proactive_chat_enabled:
        return PendingReconciliationResult(
            expired_initiative_ids=tuple(expired_ids),
            reopened_snoozed_ids=tuple(reopened_ids),
            skipped_reason="proactive_chat_disabled",
            seed_notice_message_id=seed_notice_msg_id,
        )

    # 6. Respect Quiet Hours (only urgency='immediate' may bypass).
    if in_quiet:
        eligible = [
            init for init in ready_to_deliver if str(init.urgency or "").strip().lower() == "immediate"
        ]
        if not eligible:
            return PendingReconciliationResult(
                expired_initiative_ids=tuple(expired_ids),
                reopened_snoozed_ids=tuple(reopened_ids),
                skipped_reason="quiet_hours",
                seed_notice_message_id=seed_notice_msg_id,
            )
    else:
        eligible = list(ready_to_deliver)

    # 7. Respect active chat grace window (wait when user messaged Pulse recently, except immediate).
    grace_minutes = int(pacing.active_chat_grace_minutes)
    if grace_minutes > 0:
        effective_last_user_chat = (
            _ensure_utc(last_user_chat_at)
            if last_user_chat_at is not None
            else _get_last_pulse_user_message_at(engine, user_id, primary_cid)
        )
        if (
            effective_last_user_chat is not None
            and (utc_now - effective_last_user_chat) < timedelta(minutes=grace_minutes)
        ):
            eligible = [
                init for init in eligible if str(init.urgency or "").strip().lower() == "immediate"
            ]
            if not eligible:
                return PendingReconciliationResult(
                    expired_initiative_ids=tuple(expired_ids),
                    reopened_snoozed_ids=tuple(reopened_ids),
                    skipped_reason="active_chat_grace",
                )

    # 8. Enforce 30-minute per-pulse reconciliation cooldown.
    if enforce_cooldown:
        last_reconciled_at = _parse_iso_utc(cursor_state.get("last_reconciled_at"))
        if (
            last_reconciled_at is not None
            and (utc_now - last_reconciled_at).total_seconds() < RECONCILIATION_COOLDOWN_SECONDS
        ):
            return PendingReconciliationResult(
                expired_initiative_ids=tuple(expired_ids),
                reopened_snoozed_ids=tuple(reopened_ids),
                skipped_reason="cooldown",
            )

    # 9. Enforce per-pulse daily cap (max 6 reconciler messages per UTC day).
    today_utc = utc_now.strftime("%Y-%m-%d")
    daily_count = (
        int(cursor_state.get("daily_count") or 0)
        if str(cursor_state.get("daily_date") or "") == today_utc
        else 0
    )
    remaining_daily = max(0, RECONCILIATION_MAX_DAILY_MESSAGES - daily_count)
    if remaining_daily <= 0:
        return PendingReconciliationResult(
            expired_initiative_ids=tuple(expired_ids),
            reopened_snoozed_ids=tuple(reopened_ids),
            skipped_reason="daily_cap",
        )

    # 10. Order by urgency > composite_score > created_at, cap at min(3, remaining_daily).
    eligible_sorted = sorted(eligible, key=_sort_key, reverse=True)
    max_this_run = min(MAX_RECONCILED_MESSAGES_PER_CYCLE, remaining_daily)
    selected = eligible_sorted[:max_this_run]
    has_more_pending = len(eligible_sorted) > len(selected)
    count_display = (
        f"{MAX_BATCH_INTRO_DISPLAY_COUNT}+"
        if len(eligible_sorted) > MAX_BATCH_INTRO_DISPLAY_COUNT
        else str(len(eligible_sorted))
    )
    batch_intro = (
        translate(
            "pulse.pending_reconciler.batch_intro",
            locale=locale,
            count=count_display,
        )
        if has_more_pending
        else ""
    )

    # Arm cooldown cursor BEFORE starting delivery loop so lease loss mid-loop still honors cooldown.
    cursor_state["last_reconciled_at"] = utc_now.isoformat()
    cursor_state["daily_date"] = today_utc
    cursor_state["daily_count"] = daily_count
    _persist_reconciler_cursor(store, user_id, pulse.pulse_id, cursor_state, last_delta_count=0)

    delivered_message_ids: list[str] = []
    reconciled_ids: list[str] = []
    orchestrator: Any | None = None

    for item in selected:
        if callable(on_progress):
            on_progress()

        prefix = batch_intro if (batch_intro and not delivered_message_ids) else ""

        if item.orchestrated_conversation_id and item.initiative_id in orchestrated_payloads:
            asst_text, conv_tainted = orchestrated_payloads[item.initiative_id]
            if orchestrator is None:
                from .orchestrator import PulseOrchestrator

                orchestrator = PulseOrchestrator(engine, store)
            if conv_tainted and not item.tainted:
                try:
                    item = store.update_initiative(user_id, item.initiative_id, tainted=True)
                except Exception:
                    pass
            delivery = orchestrator.deliver_orchestrated_result_to_chat(
                user_id=user_id,
                initiative=item,
                conversation_id=item.orchestrated_conversation_id,
                failed=False,
                assistant_text=asst_text,
                error_message=None,
                tainted=bool(item.tainted or conv_tainted),
                now=utc_now,
                prefix_line=prefix,
            )
            if not delivery or not delivery.get("message_id"):
                continue
            msg_id = str(delivery["message_id"])
            delivered_message_ids.append(msg_id)
            reconciled_ids.append(item.initiative_id)
        else:
            body = format_single_pending_message(item, effective_language=locale)
            if not body:
                continue
            content = f"{prefix}\n\n{body}" if prefix else body

            raw_qa: Mapping[str, Any] | None = None
            if isinstance(item.metadata, Mapping):
                candidate_qa = item.metadata.get("proactive_actions") or item.metadata.get("quick_actions")
                if isinstance(candidate_qa, Mapping) and candidate_qa.get("options"):
                    raw_qa = candidate_qa

            actions_block = (
                build_reconciled_actions_for_single(
                    item,
                    effective_language=locale,
                    quick_actions=raw_qa,
                )
                if item.state not in TERMINAL_INITIATIVE_STATES
                else None
            )
            msg_meta: dict[str, Any] = {
                "source_initiative_id": item.initiative_id,
                "reconciled_pending": True,
            }
            if actions_block is not None:
                msg_meta["proactive_actions"] = actions_block
            if item.tainted:
                msg_meta["tainted"] = True
            if str(item.urgency or "").strip().lower() == "immediate":
                msg_meta["urgency"] = "immediate"
            if isinstance(item.metadata, Mapping) and isinstance(
                item.metadata.get("pulse_anchor"), Mapping
            ):
                msg_meta["pulse_anchor"] = dict(item.metadata["pulse_anchor"])

            msg_kind = (
                "system_alert"
                if (
                    str(item.urgency or "").strip().lower() == "immediate"
                    and isinstance(item.metadata, Mapping)
                    and item.metadata.get("deterministic_system") is True
                )
                else "proactive"
            )

            delivery = deliver_proactive_chat_message(
                engine,
                user_id=user_id,
                pulse=pulse,
                content=content,
                metadata=msg_meta,
                message_kind=msg_kind,
                now=utc_now,
            )
            if not delivery or not delivery.get("message_id"):
                continue

            msg_id = str(delivery["message_id"])
            delivered_message_ids.append(msg_id)
            reconciled_ids.append(item.initiative_id)
            mark_initiatives_chat_delivered(
                store,
                user_id,
                [item],
                message_id=msg_id,
                delivered_at=utc_now,
            )

        # Update cursor incrementally on every delivered message so daily_count and cooldown survive crashes.
        daily_count += 1
        cursor_state["last_reconciled_at"] = utc_now.isoformat()
        cursor_state["daily_date"] = today_utc
        cursor_state["daily_count"] = daily_count
        cursor_state["last_message_id"] = msg_id
        cursor_state["last_message_ids"] = list(delivered_message_ids)
        cursor_state["last_initiative_ids"] = list(reconciled_ids)
        _persist_reconciler_cursor(
            store,
            user_id,
            pulse.pulse_id,
            cursor_state,
            last_delta_count=len(reconciled_ids),
        )

    if not delivered_message_ids:
        return PendingReconciliationResult(
            expired_initiative_ids=tuple(expired_ids),
            reopened_snoozed_ids=tuple(reopened_ids),
            skipped_reason="delivery_failed",
            seed_notice_message_id=seed_notice_msg_id,
        )

    return PendingReconciliationResult(
        delivered_message_ids=tuple(delivered_message_ids),
        reconciled_initiative_ids=tuple(reconciled_ids),
        expired_initiative_ids=tuple(expired_ids),
        reopened_snoozed_ids=tuple(reopened_ids),
        skipped_reason=None,
        seed_notice_message_id=seed_notice_msg_id,
    )


__all__ = [
    "CHAT_SCAN_LIMIT",
    "EXCLUDED_READY_KINDS",
    "FIRST_RUN_SEED_EXPIRATION_DAYS",
    "MAX_BATCH_INTRO_DISPLAY_COUNT",
    "MAX_RECONCILED_MESSAGES_PER_CYCLE",
    "PENDING_RECONCILER_CURSOR_NAME",
    "PendingReconciliationResult",
    "RECONCILIATION_COOLDOWN_SECONDS",
    "RECONCILIATION_MAX_DAILY_MESSAGES",
    "STALE_APPROVAL_EXPIRATION_DAYS",
    "STALE_READY_EXPIRATION_DAYS",
    "build_orchestrated_result_actions",
    "build_reconciled_actions_for_single",
    "find_delivered_initiatives_in_chat",
    "format_single_pending_message",
    "is_initiative_delivered_in_chat",
    "list_delivered_initiative_ids_in_chat",
    "mark_initiatives_chat_delivered",
    "reconcile_pending_initiatives",
]
