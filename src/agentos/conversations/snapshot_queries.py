"""Optimized conversation snapshot, header, message window, and activity compaction queries."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
import json
from typing import Any

from sqlalchemy import JSON, case, func, or_, select, type_coerce
from sqlalchemy.engine import Connection, Engine

from agentos.agentic.events import AgentActivityEventType
from agentos.api.contracts import ApplicationNotFoundError
from agentos.conversations.internal_messages import (
    is_internal_system_user_message,
    load_schedule_sources_by_id,
)
from agentos.persistence.postgres.query_hints import owner_eq
from agentos.persistence.postgres.schema import (
    conversation_activity_events,
    conversation_message_attachments,
    conversation_message_commands,
    conversation_messages,
    conversation_turns,
    conversations,
    projects,
)

_CONTEXT_USAGE_COMPONENTS = (
    "history_tokens",
    "input_tokens",
    "tools_tokens",
    "skills_tokens",
    "mcps_tokens",
)

_SETTLED_TURN_STATES = ("completed", "failed", "cancelled")

# Documented high safety cap when expanding the initial snapshot to include a complete tail turn
# whose message count exceeds ``message_limit`` (R3-B05). Keeps the turn intact so turn-based
# pagination (before_turn_id=<pk(last_turn)>) never skips the clipped prefix of the tail turn.
MAX_TAIL_TURN_EXPANDED_MESSAGES = 500

_ALWAYS_SKIP_EVENTS = (
    "tool.requested",
)

_ALWAYS_SKIP_EVENTS_SET = frozenset(_ALWAYS_SKIP_EVENTS)

_SETTLED_SKIP_EVENTS = (
    "tool.requested",
    "tool.progressed",
    "agent.progress",
    "code_mode.validation_started",
    "code_mode.validation_finished",
    "code_mode.stage_changed",
    "speak.block_started",
    "speak.delta",
    "speak.chunk_ready",
    "speak.filler_triggered",
    "speak.interrupted",
    "speak.finished",
)

_SETTLED_SKIP_EVENTS_SET = frozenset(_SETTLED_SKIP_EVENTS)

_NON_BREAKING_DELTA_EVENTS = frozenset({
    "context.updated",
    "context.compacted",
    "agent.progress",
    "code_mode.validation_started",
    "code_mode.validation_finished",
    "code_mode.stage_changed",
    "speak.block_started",
    "speak.delta",
    "speak.chunk_ready",
    "speak.filler_triggered",
    "speak.interrupted",
    "speak.finished",
})

_TOOL_COMPLETION_EVENTS = frozenset({
    "tool.finished",
    "tool.completed",
    "tool.failed",
})

_SUBAGENT_COMPLETION_EVENTS = frozenset({
    "agent.message_received",
    "delegation.completed",
    "delegation.failed",
    "subagent.budget_exceeded",
    "turn.completed",
    "turn.failed",
    "turn.cancelled",
})

_SUBAGENT_TIER2_EVENT_TYPES = frozenset({
    "tool.finished",
    "tool.completed",
    "tool.failed",
    "tool.started",
    "tool.progressed",
    "filesystem.read",
    "filesystem.write",
    "terminal.started",
    "terminal.output_summary",
    "process.exited",
    "browser.started",
    "browser.navigated",
    "browser.artifact",
})

_PROTECTED_TOOL_NAMES = frozenset({
    "ask_user",
    "ask_user_question",
    "request_user_input",
    "tool_permission",
    "plan_approval",
    "exit_plan_mode",
    "mcp_approval",
    "plugin_approval",
})

_STRUCTURAL_RESUME_SUMMARY_PREFIX = "Conexão com o modelo caiu; retomando"

# Upper bound of raw activity rows the *initial* snapshot window scans (~25 us per row once the
# payload is slimmed, so ~100 ms at the cap on the 3 GB live database). Older history is reached
# through ``query_older_activities`` (``has_older_activities`` / "load older activities" in the UI),
# so a conversation with tens of thousands of events no longer makes the first paint pay for all of it.
MAX_INITIAL_SCAN_ROWS = 3_000

# Payload keys that carry bulky tool output (diffs, stdout tails, artifact lists). The compaction
# in this module never reads them: it decides from ``segment_id``, ``path``, ``tool_name``,
# ``invocation_id`` and the other small keys. On SQLite they are stripped inside the scan query
# (``json_remove``) so the thousands of rows that compaction drops are not shipped to Python and
# JSON-decoded, then put back for the few rows that survive in the window (see
# ``_restore_heavy_payload_keys``). Never add a key that compaction reads (``_TOOL_ENRICH_KEYS``,
# ``segment_id``, ``content``, ``delta``, ``stream_resuming``, ``origin``, ``from_model``,
# ``to_model``, ``queue_id``, ``state``, ``tool_name``, ``approval_id``, ``question_id``,
# ``requires_approval``, ``*_agent_id``).
_HEAVY_PAYLOAD_KEYS = (
    "output_tail",
    "artifacts",
    "structured_patch",
    "stdout",
    "stderr",
    "matches",
    "todos",
)
_DELTA_EVENT_TYPES = (
    AgentActivityEventType.ASSISTANT_DELTA.value,
    AgentActivityEventType.AGENT_THOUGHT_DELTA.value,
)
_ACTIVITY_SCAN_COLUMNS = (
    "id",
    "event_id",
    "turn_id",
    "execution_id",
    "agent_id",
    "parent_agent_id",
    "event_type",
    "sequence",
    "summary",
    "created_at",
)
_ACTIVE_TIER2_BUDGET_SHARE = 0.6

_TOOL_ENRICH_KEYS = (
    "path",
    "file_path",
    "target_path",
    "command",
    "description",
    "tool_name",
    "tool_kind",
    "invocation_id",
    "call_id",
)


_EV_CONTEXT_UPDATED = AgentActivityEventType.CONTEXT_UPDATED.value
_EV_CONTEXT_COMPACTED = AgentActivityEventType.CONTEXT_COMPACTED.value
_EV_CODE_MODE_VALIDATION_STARTED = AgentActivityEventType.CODE_MODE_VALIDATION_STARTED.value
_EV_AGENT_PROGRESS = AgentActivityEventType.AGENT_PROGRESS.value
_EV_TURN_STARTED = AgentActivityEventType.TURN_STARTED.value
_EV_ARTIFACT_CREATED = AgentActivityEventType.ARTIFACT_CREATED.value
_EV_ASSISTANT_DELTA = AgentActivityEventType.ASSISTANT_DELTA.value
_EV_AGENT_THOUGHT_DELTA = AgentActivityEventType.AGENT_THOUGHT_DELTA.value
_EV_TOOL_STARTED = AgentActivityEventType.TOOL_STARTED.value
_EV_TOOL_PROGRESSED = AgentActivityEventType.TOOL_PROGRESSED.value
_VALIDATION_EVENT_TYPES = frozenset({"code_mode.validation_started", "code_mode.validation_finished"})
_CONTEXT_EVENT_TYPES = frozenset({_EV_CONTEXT_UPDATED, _EV_CONTEXT_COMPACTED})
_ESTIMATE_ABSORBED_EVENT_TYPES = frozenset({
    _EV_TOOL_STARTED,
    _EV_TOOL_PROGRESSED,
    _EV_AGENT_PROGRESS,
    _EV_CONTEXT_UPDATED,
})

_PLAIN_PRIMITIVES = (str, int, float, bool, type(None))


def plain_payload(value: object) -> object:
    """Convert frozen activity payload containers into mutable JSON-ready Python containers.

    Fast path (R-27): flat ``dict`` instances with only string keys and primitive
    values return a shallow copy ``dict(value)`` without recursive traversal.
    """
    if type(value) is dict:
        if all(type(k) is str and isinstance(v, _PLAIN_PRIMITIVES) for k, v in value.items()):
            return dict(value)
        return {str(key): plain_payload(item) for key, item in value.items()}
    if isinstance(value, Mapping):
        return {str(key): plain_payload(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [plain_payload(item) for item in value]
    return value


def repair_context_usage(payload: Mapping[str, object]) -> dict[str, object]:
    """Recover system_prompt_tokens from events written before telemetry redaction was fixed."""
    repaired = {str(key): value for key, value in payload.items()}
    system_prompt_tokens = repaired.get("system_prompt_tokens")
    if isinstance(system_prompt_tokens, (int, float)) and not isinstance(system_prompt_tokens, bool):
        return repaired

    used_tokens = repaired.get("used_tokens")
    components = [repaired.get(key) for key in _CONTEXT_USAGE_COMPONENTS]
    if not isinstance(used_tokens, (int, float)) or isinstance(used_tokens, bool):
        return repaired
    if any(not isinstance(value, (int, float)) or isinstance(value, bool) for value in components):
        return repaired
    inferred = int(used_tokens) - sum(int(value) for value in components)
    memory_tokens = repaired.get("memory_tokens")
    if isinstance(memory_tokens, (int, float)) and not isinstance(memory_tokens, bool):
        inferred -= int(memory_tokens)
    if inferred >= 0:
        repaired["system_prompt_tokens"] = inferred
    return repaired


def _format_occurred_at(created_at: object) -> str:
    if isinstance(created_at, datetime):
        return (created_at.replace(tzinfo=UTC) if created_at.tzinfo is None else created_at).isoformat()
    return str(created_at)


def _prepare_activity_batch(desc_batch: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """Convert a descending SQL batch into ascending pre-normalized items, collapsing adjacent pure deltas."""
    prepared: list[dict[str, object]] = []
    assistant_delta_type = AgentActivityEventType.ASSISTANT_DELTA.value
    thought_delta_type = AgentActivityEventType.AGENT_THOUGHT_DELTA.value

    for row in reversed(desc_batch):
        ev_type = str(row["event_type"])
        t_id = str(row["turn_id"])
        agent_id = str(row["agent_id"])
        r_id = int(row["id"])
        seq = int(row["sequence"])
        raw_payload = row["payload"]
        # Fast path: SQLAlchemy JSON columns already materialize fresh native dicts.
        if type(raw_payload) is dict:
            payload = raw_payload
        elif isinstance(raw_payload, Mapping):
            payload = dict(plain_payload(raw_payload))
        else:
            payload = {}
        occurred_at = _format_occurred_at(row["created_at"])

        if prepared and ev_type in (assistant_delta_type, thought_delta_type):
            prev = prepared[-1]
            prev_p = prev.get("payload")
            prev_seg = str(prev_p.get("segment_id") or "") if isinstance(prev_p, dict) else ""
            cur_seg = str(payload.get("segment_id") or "")
            if (
                prev["event_type"] == ev_type
                and prev["turn_id"] == t_id
                and prev["agent_id"] == agent_id
                and prev_seg == cur_seg
            ):
                chunk = str(payload.get("content") or payload.get("delta") or "")
                chunks = prev.get("_chunks")
                if isinstance(chunks, list):
                    chunks.append(chunk)
                else:
                    prev_payload = prev["payload"]
                    base = str(prev_payload.get("content") or prev_payload.get("delta") or "") if isinstance(prev_payload, dict) else ""
                    prev["_chunks"] = [base, chunk]
                prev["sequence"] = seq
                prev["_cursor_id"] = r_id
                prev["occurred_at"] = occurred_at
                continue

        prepared.append({
            "id": r_id,
            "_cursor_id": r_id,
            "event_id": str(row["event_id"]),
            "event_type": ev_type,
            "sequence": seq,
            "summary": str(row["summary"]),
            "payload": payload,
            "created_at": occurred_at,
            "occurred_at": occurred_at,
            "turn_id": t_id,
            "execution_id": str(row["execution_id"]),
            "agent_id": agent_id,
            "parent_agent_id": row["parent_agent_id"],
        })

    for item in prepared:
        chunks = item.pop("_chunks", None)
        if isinstance(chunks, list):
            merged = "".join(chunks)
            p = item["payload"]
            if isinstance(p, dict):
                p = dict(p)
                p["content"] = merged
                if item["event_type"] == thought_delta_type:
                    p["delta"] = merged
                item["payload"] = p
    return prepared


def _estimate_batch_survivor_counts(
    prepared_batch: Sequence[Mapping[str, object]],
    settled_turns: set[str],
) -> tuple[int, int]:
    """Cheap O(N) estimate of (total_survivors, tier1_survivors) in a batch without cloning payloads."""
    total_est = 0
    tier1_est = 0
    last_delta_by_stream: dict[tuple[str, str], tuple[str, str]] = {}
    settled_artifacts: dict[str, set[str]] = {}
    settled_artifact_counts: dict[str, int] = {}
    for item in prepared_batch:
        ev_type = str(item["event_type"])
        t_id = str(item["turn_id"])
        if ev_type in _ALWAYS_SKIP_EVENTS_SET:
            continue
        if t_id in settled_turns and ev_type in _SETTLED_SKIP_EVENTS_SET:
            continue
        if ev_type in _ESTIMATE_ABSORBED_EVENT_TYPES:
            if ev_type == _EV_TOOL_STARTED or ev_type == _EV_TOOL_PROGRESSED:
                last_delta_by_stream.pop((t_id, str(item["agent_id"])), None)
            continue
        if ev_type == _EV_TURN_STARTED:
            payload = item.get("payload")
            if not _is_structural_turn_started(str(item.get("summary") or ""), payload if isinstance(payload, Mapping) else {}):
                continue
        if ev_type == _EV_ARTIFACT_CREATED:
            payload = item.get("payload")
            raw_art_path = (
                str(payload.get("path") or payload.get("file_path") or "").replace("\\", "/").strip()
                if isinstance(payload, Mapping)
                else ""
            )
            if raw_art_path.startswith(".orin/") or "/.orin/" in raw_art_path:
                continue
            if t_id in settled_turns:
                seen_paths = settled_artifacts.setdefault(t_id, set())
                if raw_art_path and raw_art_path in seen_paths:
                    continue
                if settled_artifact_counts.get(t_id, 0) >= 10:
                    continue
                if raw_art_path:
                    seen_paths.add(raw_art_path)
                settled_artifact_counts[t_id] = settled_artifact_counts.get(t_id, 0) + 1
        stream_key = (t_id, str(item["agent_id"]))
        if ev_type == _EV_ASSISTANT_DELTA or ev_type == _EV_AGENT_THOUGHT_DELTA:
            payload = item.get("payload")
            seg_id = str(payload.get("segment_id") or "") if isinstance(payload, Mapping) else ""
            delta_sig = (ev_type, seg_id)
            if last_delta_by_stream.get(stream_key) == delta_sig:
                continue
            last_delta_by_stream[stream_key] = delta_sig
        elif ev_type not in _NON_BREAKING_DELTA_EVENTS:
            last_delta_by_stream.pop(stream_key, None)
        total_est += 1
        if not _is_tier2_activity(item):
            tier1_est += 1
    return total_est, tier1_est


def _is_structural_turn_started(summary: str, payload: Mapping[str, object]) -> bool:
    """Return True for turn.started events that carry UI-significant milestones rather than heartbeats."""
    if payload.get("stream_resuming") is True:
        return True
    if str(payload.get("origin") or "").strip().lower() == "friend":
        return True
    if payload.get("from_model") or payload.get("to_model"):
        return True
    if payload.get("queue_id"):
        return True
    if str(payload.get("state") or "").strip().lower() == "queued_input":
        return True
    if summary.startswith(_STRUCTURAL_RESUME_SUMMARY_PREFIX):
        return True
    return False


def _is_tier2_activity(item: Mapping[str, object]) -> bool:
    """Classify subagent internal tool execution events as Tier 2; keep main agent and subagent milestones in Tier 1."""
    if not item.get("parent_agent_id"):
        return False
    ev_type = str(item.get("event_type") or "")
    if ev_type not in _SUBAGENT_TIER2_EVENT_TYPES:
        return False
    payload = item.get("payload")
    if isinstance(payload, Mapping):
        tool_name = str(payload.get("tool_name") or "").strip().lower()
        if tool_name in _PROTECTED_TOOL_NAMES:
            return False
        if payload.get("approval_id") or payload.get("question_id") or payload.get("requires_approval"):
            return False
    return True


def _pop_matching_open_tool_idx(
    open_list: list[int],
    compacted: Sequence[Mapping[str, object]],
    inv_id: str,
    t_name: str,
) -> int | None:
    """Find and pop the matching open tool.started/tool.progressed index from open_list."""
    matched_pos: int | None = None
    if inv_id:
        for pos, idx in enumerate(open_list):
            sp = compacted[idx].get("payload")
            if isinstance(sp, dict) and str(sp.get("invocation_id") or sp.get("call_id") or "") == inv_id:
                matched_pos = pos
                break
    if matched_pos is None and t_name:
        for pos, idx in enumerate(open_list):
            sp = compacted[idx].get("payload")
            if not isinstance(sp, dict):
                continue
            sp_inv_id = str(sp.get("invocation_id") or sp.get("call_id") or "")
            sp_t_name = str(sp.get("tool_name") or "")
            if inv_id and sp_inv_id and inv_id != sp_inv_id:
                continue
            if sp_t_name == t_name:
                matched_pos = pos
                break
    if matched_pos is None and not inv_id and not t_name:
        for pos, idx in enumerate(open_list):
            sp = compacted[idx].get("payload")
            sp_inv_id = str(sp.get("invocation_id") or sp.get("call_id") or "") if isinstance(sp, dict) else ""
            sp_t_name = str(sp.get("tool_name") or "") if isinstance(sp, dict) else ""
            if not sp_inv_id and not sp_t_name:
                matched_pos = pos
                break
    if matched_pos is None:
        return None
    return open_list.pop(matched_pos)


def _min_window_db_id(window: Sequence[Mapping[str, object]]) -> int:
    """Compute the earliest database id represented in window, including absorbed started/progressed ids."""
    boundary_ids = [int(window[0]["_db_id"])]
    for item in window:
        raw_db_id = item.get("_db_id")
        if isinstance(raw_db_id, int):
            boundary_ids.append(raw_db_id)
        absorbed = item.get("_absorbed_started_db_id")
        if isinstance(absorbed, int):
            boundary_ids.append(absorbed)
    return min(boundary_ids)


def _older_page_window(
    compacted: Sequence[dict[str, object]], *, limit: int
) -> list[dict[str, object]]:
    """Tail of ``compacted`` for an older-activities page, widened so the next cursor leaves no gap.

    The next page reads ``id < _min_window_db_id(window)``, and that minimum includes the
    ``tool.started``/``tool.progressed`` rows absorbed by window items, which can sit far before the
    first item of a plain ``compacted[-limit:]`` (parallel tools start together and finish later).
    Survivors whose own id falls between that cursor and the window would then belong to no page.
    Lowering the cursor to the items' own ids is not an option either: the next page would re-read
    the absorbed starts and show tools that already finished as still running. So the window grows
    backwards until every survivor at or above the cursor is in it (a fixpoint, since an added item
    can absorb an even older start). The page may exceed ``limit`` by those items.
    """
    start = max(0, len(compacted) - limit)
    while start > 0:
        cutoff = _min_window_db_id(compacted[start:])
        widened = start
        while widened > 0:
            raw_db_id = compacted[widened - 1].get("_db_id")
            if not isinstance(raw_db_id, int) or raw_db_id < cutoff:
                break
            widened -= 1
        if widened == start:
            break
        start = widened
    return list(compacted[start:])


def _select_two_tier_window(
    compacted: Sequence[dict[str, object]],
    *,
    limit: int,
    settled_turns: set[str],
) -> tuple[list[dict[str, object]], bool]:
    """Protect Tier 1 backbone events and allocate remaining capacity fairly across subagent Tier 2 events."""
    if len(compacted) <= limit:
        return list(compacted), False

    tier1: list[dict[str, object]] = []
    tier2: list[dict[str, object]] = []
    for item in compacted:
        if _is_tier2_activity(item):
            tier2.append(item)
        else:
            tier1.append(item)

    if len(tier1) >= limit:
        window = tier1[-limit:]
    else:
        remaining = limit - len(tier1)
        completed_subagents: set[tuple[str, str]] = set()
        for item in compacted:
            t_id = str(item.get("turn_id") or "")
            ev_type = str(item.get("event_type") or "")
            if ev_type in _SUBAGENT_COMPLETION_EVENTS:
                agent_id = str(item.get("agent_id") or "")
                if item.get("parent_agent_id") and agent_id:
                    completed_subagents.add((t_id, agent_id))
                payload = item.get("payload")
                if isinstance(payload, Mapping):
                    for key in ("from_agent_id", "agent_id", "child_agent_id"):
                        val = payload.get(key)
                        if isinstance(val, str) and val.strip():
                            completed_subagents.add((t_id, val.strip()))

        by_subagent: dict[tuple[str, str], list[dict[str, object]]] = {}
        for item in tier2:
            sub_key = (str(item.get("turn_id") or ""), str(item.get("agent_id") or ""))
            by_subagent.setdefault(sub_key, []).append(item)

        active_keys: list[tuple[str, str]] = []
        settled_keys: list[tuple[str, str]] = []
        for sub_key in by_subagent:
            t_id = sub_key[0]
            if t_id not in settled_turns and sub_key not in completed_subagents:
                active_keys.append(sub_key)
            else:
                settled_keys.append(sub_key)

        active_keys.sort(key=lambda k: int(by_subagent[k][-1]["_cursor_id"]), reverse=True)
        settled_keys.sort(key=lambda k: int(by_subagent[k][-1]["_cursor_id"]), reverse=True)

        taken_counts: dict[tuple[str, str], int] = {}

        def _pick_round_robin(keys: list[tuple[str, str]], budget: int) -> list[dict[str, object]]:
            picked: list[dict[str, object]] = []
            if budget <= 0 or not keys:
                return picked
            while len(picked) < budget:
                progressed = False
                for k in keys:
                    if len(picked) >= budget:
                        break
                    items = by_subagent[k]
                    already = taken_counts.get(k, 0)
                    if already < len(items):
                        picked.append(items[len(items) - 1 - already])
                        taken_counts[k] = already + 1
                        progressed = True
                if not progressed:
                    break
            return picked

        selected_tier2: list[dict[str, object]] = []
        if active_keys and settled_keys:
            active_budget = min(remaining, max(len(active_keys), int(remaining * _ACTIVE_TIER2_BUDGET_SHARE)))
            selected_tier2.extend(_pick_round_robin(active_keys, active_budget))
            selected_tier2.extend(_pick_round_robin(settled_keys, remaining - len(selected_tier2)))
            if len(selected_tier2) < remaining:
                selected_tier2.extend(_pick_round_robin(active_keys, remaining - len(selected_tier2)))
        else:
            selected_tier2.extend(_pick_round_robin(active_keys or settled_keys, remaining))

        window = tier1 + selected_tier2
        window.sort(key=lambda item: (int(item["_cursor_id"]), int(item.get("_db_id", item["_cursor_id"]))))

    selected_ids = {id(item) for item in window}
    min_db_id = _min_window_db_id(window)
    dropped_before_min = any(
        int(item["_db_id"]) < min_db_id
        for item in compacted
        if id(item) not in selected_ids and isinstance(item.get("_db_id"), int)
    )
    return window, dropped_before_min


def compact_snapshot_activities(
    rows: Sequence[Mapping[str, object]],
    turns: Sequence[Mapping[str, object]],
    *,
    keep_db_id: bool = False,
    encode_cursor: Callable[[int], str] | None = None,
    defer_cursor_encoding: bool = False,
) -> list[dict[str, object]]:
    settled_turns = {
        str(t["turn_id"])
        for t in turns
        if str(t.get("state") or "") in _SETTLED_TURN_STATES
    }
    last_context_id_by_turn: dict[str, int] = {}
    context_count_by_turn: dict[str, int] = {}
    last_validation_id_by_turn: dict[str, int] = {}
    last_turn_started_idx: dict[tuple[str, str], int] = {}
    last_agent_progress_idx: dict[tuple[str, str], int] = {}
    for idx, row in enumerate(rows):
        ev_type = str(row["event_type"])
        if ev_type == _EV_CONTEXT_UPDATED:
            t_id = str(row["turn_id"])
            last_context_id_by_turn[t_id] = int(row["id"])
            context_count_by_turn[t_id] = context_count_by_turn.get(t_id, 0) + 1
        elif ev_type == _EV_CODE_MODE_VALIDATION_STARTED:
            last_validation_id_by_turn[str(row["turn_id"])] = int(row["id"])
        elif ev_type == _EV_AGENT_PROGRESS:
            t_id = str(row["turn_id"])
            if t_id not in settled_turns:
                last_agent_progress_idx[(t_id, str(row["agent_id"]))] = idx
        elif ev_type == _EV_TURN_STARTED:
            t_id = str(row["turn_id"])
            if t_id not in settled_turns:
                raw_payload = row.get("payload")
                payload_map = raw_payload if isinstance(raw_payload, Mapping) else {}
                if not _is_structural_turn_started(str(row.get("summary") or ""), payload_map):
                    last_turn_started_idx[(t_id, str(row["agent_id"]))] = idx

    compacted: list[dict[str, object]] = []
    last_assistant_delta_by_stream: dict[tuple[str, str], dict[str, int]] = {}
    last_thought_delta_by_stream: dict[tuple[str, str], dict[str, int]] = {}
    open_tool_started_by_turn: dict[tuple[str, str], list[int]] = {}
    open_tool_progressed_by_turn: dict[tuple[str, str], list[int]] = {}
    seen_artifacts_by_turn: dict[str, set[str]] = {}
    artifact_count_by_turn: dict[str, int] = {}

    for idx, row in enumerate(rows):
        ev_type = str(row["event_type"])
        t_id = str(row["turn_id"])
        r_id = int(row["id"])
        cursor_id = int(row.get("_cursor_id", r_id))

        if ev_type in _ALWAYS_SKIP_EVENTS_SET:
            continue
        if t_id in settled_turns and ev_type in _SETTLED_SKIP_EVENTS_SET:
            continue

        agent_id = str(row["agent_id"])
        stream_key = (t_id, agent_id)
        summary_str = str(row["summary"])

        if ev_type == _EV_AGENT_PROGRESS:
            if t_id in settled_turns or idx != last_agent_progress_idx.get(stream_key):
                continue

        raw_payload = row["payload"]
        if "_cursor_id" in row and isinstance(raw_payload, dict):
            payload: dict[str, object] = dict(raw_payload)
        else:
            payload = dict(plain_payload(raw_payload)) if isinstance(raw_payload, Mapping) else {}

        is_structural_turn_started = False
        if ev_type == _EV_TURN_STARTED:
            is_structural_turn_started = _is_structural_turn_started(summary_str, payload)
            if not is_structural_turn_started:
                if t_id in settled_turns or idx != last_turn_started_idx.get(stream_key):
                    continue

        if ev_type == _EV_ARTIFACT_CREATED:
            raw_art_path = str(payload.get("path") or payload.get("file_path") or "").replace("\\", "/").strip()
            if raw_art_path.startswith(".orin/") or "/.orin/" in raw_art_path:
                continue
            if t_id in settled_turns:
                seen_paths = seen_artifacts_by_turn.setdefault(t_id, set())
                if raw_art_path and raw_art_path in seen_paths:
                    continue
                if artifact_count_by_turn.get(t_id, 0) >= 10:
                    continue
                if raw_art_path:
                    seen_paths.add(raw_art_path)
                artifact_count_by_turn[t_id] = artifact_count_by_turn.get(t_id, 0) + 1
        if (
            ev_type == _EV_CONTEXT_UPDATED
            and context_count_by_turn.get(t_id, 0) > 3
            and r_id != last_context_id_by_turn.get(t_id)
        ):
            continue
        if (
            ev_type in _VALIDATION_EVENT_TYPES
            and r_id < last_validation_id_by_turn.get(t_id, 0)
        ):
            continue
        if ev_type in _CONTEXT_EVENT_TYPES and isinstance(payload, dict):
            payload = repair_context_usage(payload)

        occurred_at = (
            str(row["occurred_at"])
            if "occurred_at" in row
            else _format_occurred_at(row["created_at"])
        )
        seq = int(row["sequence"])
        seg_id = str(payload.get("segment_id") or "")

        if ev_type == _EV_ASSISTANT_DELTA:
            last_thought_delta_by_stream.pop(stream_key, None)
            seg_map = last_assistant_delta_by_stream.get(stream_key)
            prev_idx = seg_map.get(seg_id) if seg_map is not None else None
            if prev_idx is not None:
                prev_entry = compacted[prev_idx]
                prev_payload = prev_entry.get("payload")
                if isinstance(prev_payload, dict):
                    chunk_content = str(payload.get("content") or payload.get("delta") or "")
                    chunks = prev_entry.get("_delta_chunks")
                    if isinstance(chunks, list):
                        chunks.append(chunk_content)
                    else:
                        prev_content = str(prev_payload.get("content") or prev_payload.get("delta") or "")
                        prev_entry["_delta_chunks"] = [prev_content, chunk_content]
                    if prev_idx == len(compacted) - 1:
                        prev_entry["sequence"] = seq
                        prev_entry["_cursor_id"] = cursor_id
                        prev_entry["_cursor_seq"] = seq
                    prev_entry["occurred_at"] = occurred_at
                    continue

        elif ev_type == _EV_AGENT_THOUGHT_DELTA:
            last_assistant_delta_by_stream.pop(stream_key, None)
            seg_map = last_thought_delta_by_stream.get(stream_key)
            prev_idx = seg_map.get(seg_id) if seg_map is not None else None
            if prev_idx is not None:
                prev_entry = compacted[prev_idx]
                prev_payload = prev_entry.get("payload")
                if isinstance(prev_payload, dict):
                    chunk_content = str(payload.get("content") or payload.get("delta") or "")
                    chunks = prev_entry.get("_delta_chunks")
                    if isinstance(chunks, list):
                        chunks.append(chunk_content)
                    else:
                        prev_content = str(prev_payload.get("content") or prev_payload.get("delta") or "")
                        prev_entry["_delta_chunks"] = [prev_content, chunk_content]
                    if prev_idx == len(compacted) - 1:
                        prev_entry["sequence"] = seq
                        prev_entry["_cursor_id"] = cursor_id
                        prev_entry["_cursor_seq"] = seq
                    prev_entry["occurred_at"] = occurred_at
                    continue

        elif ev_type not in _NON_BREAKING_DELTA_EVENTS and not (
            ev_type == _EV_TURN_STARTED and not is_structural_turn_started
        ):
            last_assistant_delta_by_stream.pop(stream_key, None)
            last_thought_delta_by_stream.pop(stream_key, None)

        absorbed_started_db_id: int | None = None
        if ev_type == _EV_TOOL_PROGRESSED:
            open_prog_list = open_tool_progressed_by_turn.get(stream_key)
            if open_prog_list:
                inv_id = str(payload.get("invocation_id") or payload.get("call_id") or "")
                t_name = str(payload.get("tool_name") or "")
                matched_idx = _pop_matching_open_tool_idx(open_prog_list, compacted, inv_id, t_name)
                if matched_idx is not None:
                    prev_prog = compacted[matched_idx]
                    prev_prog_payload = prev_prog.get("payload")
                    if isinstance(prev_prog_payload, dict):
                        for k in _TOOL_ENRICH_KEYS:
                            if not payload.get(k) and prev_prog_payload.get(k):
                                payload[k] = prev_prog_payload[k]
                    prev_prog["_drop_absorbed"] = True
                    for candidate_key in ("_db_id", "_absorbed_started_db_id"):
                        raw_id = prev_prog.get(candidate_key)
                        if isinstance(raw_id, int):
                            absorbed_started_db_id = (
                                raw_id if absorbed_started_db_id is None else min(absorbed_started_db_id, raw_id)
                            )
        elif ev_type in _TOOL_COMPLETION_EVENTS:
            inv_id = str(payload.get("invocation_id") or payload.get("call_id") or "")
            t_name = str(payload.get("tool_name") or "")
            open_list = open_tool_started_by_turn.get(stream_key)
            if open_list:
                matched_idx = _pop_matching_open_tool_idx(open_list, compacted, inv_id, t_name)
                if matched_idx is not None:
                    started_entry = compacted[matched_idx]
                    started_payload = started_entry.get("payload")
                    if isinstance(started_payload, dict):
                        for k in _TOOL_ENRICH_KEYS:
                            if not payload.get(k) and started_payload.get(k):
                                payload[k] = started_payload[k]
                    started_entry["_drop_absorbed"] = True
                    raw_started_db_id = started_entry.get("_db_id")
                    if isinstance(raw_started_db_id, int):
                        absorbed_started_db_id = (
                            raw_started_db_id
                            if absorbed_started_db_id is None
                            else min(absorbed_started_db_id, raw_started_db_id)
                        )
            open_prog_list = open_tool_progressed_by_turn.get(stream_key)
            if open_prog_list:
                while True:
                    matched_prog_idx = _pop_matching_open_tool_idx(open_prog_list, compacted, inv_id, t_name)
                    if matched_prog_idx is None:
                        break
                    prog_entry = compacted[matched_prog_idx]
                    prog_payload = prog_entry.get("payload")
                    if isinstance(prog_payload, dict):
                        for k in _TOOL_ENRICH_KEYS:
                            if not payload.get(k) and prog_payload.get(k):
                                payload[k] = prog_payload[k]
                    prog_entry["_drop_absorbed"] = True
                    for candidate_key in ("_db_id", "_absorbed_started_db_id"):
                        raw_id = prog_entry.get(candidate_key)
                        if isinstance(raw_id, int):
                            absorbed_started_db_id = (
                                raw_id if absorbed_started_db_id is None else min(absorbed_started_db_id, raw_id)
                            )

        entry: dict[str, object] = {
            "event_id": str(row["event_id"]),
            "event_type": ev_type,
            "sequence": seq,
            "summary": summary_str,
            "payload": payload,
            "occurred_at": occurred_at,
            "turn_id": t_id,
            "execution_id": str(row["execution_id"]),
            "agent_id": agent_id,
            "parent_agent_id": row["parent_agent_id"],
            "_cursor_id": cursor_id,
            "_cursor_seq": seq,
        }
        if keep_db_id:
            entry["_db_id"] = r_id
            if absorbed_started_db_id is not None:
                entry["_absorbed_started_db_id"] = absorbed_started_db_id
        compacted.append(entry)
        new_idx = len(compacted) - 1
        if ev_type == _EV_ASSISTANT_DELTA:
            last_assistant_delta_by_stream.setdefault(stream_key, {})[seg_id] = new_idx
        elif ev_type == _EV_AGENT_THOUGHT_DELTA:
            last_thought_delta_by_stream.setdefault(stream_key, {})[seg_id] = new_idx
        elif ev_type == _EV_TOOL_STARTED:
            open_tool_started_by_turn.setdefault(stream_key, []).append(new_idx)
        elif ev_type == _EV_TOOL_PROGRESSED:
            open_tool_progressed_by_turn.setdefault(stream_key, []).append(new_idx)

    survivors: list[dict[str, object]] = []
    for item in compacted:
        if item.pop("_drop_absorbed", False):
            continue
        delta_chunks = item.pop("_delta_chunks", None)
        if isinstance(delta_chunks, list):
            merged_text = "".join(delta_chunks)
            p = item.get("payload")
            if isinstance(p, dict):
                p["content"] = merged_text
                if item.get("event_type") == _EV_AGENT_THOUGHT_DELTA:
                    p["delta"] = merged_text
        if not defer_cursor_encoding:
            cid = int(item.pop("_cursor_id"))
            cseq = int(item.pop("_cursor_seq"))
            item["cursor"] = encode_cursor(cid) if callable(encode_cursor) else str(cseq)
        survivors.append(item)
    return survivors


def _activity_scan_columns(*, slim: bool) -> list[Any]:
    """Columns the activity scan reads; on SQLite the bulky payload keys are stripped in SQL."""
    table = conversation_activity_events
    columns: list[Any] = [table.c[name] for name in _ACTIVITY_SCAN_COLUMNS]
    payload = table.c.payload
    if slim:
        stripped = func.json_remove(payload, *(f"$.{key}" for key in _HEAVY_PAYLOAD_KEYS))
        picked = case(
            (table.c.event_type.in_(_DELTA_EVENT_TYPES), payload),
            (func.json_valid(payload) == 1, stripped),
            else_=payload,
        )
        columns.append(type_coerce(picked, JSON).label("payload"))
    else:
        columns.append(payload)
    return columns


def _restore_heavy_payload_keys(c: Connection, window: Sequence[dict[str, object]]) -> None:
    """Put back the payload keys stripped by ``_activity_scan_columns`` on the rows kept in the window."""
    by_id: dict[int, dict[str, object]] = {}
    for item in window:
        db_id = item.get("_db_id")
        payload = item.get("payload")
        if isinstance(db_id, int) and isinstance(payload, dict) and item.get("event_type") not in _DELTA_EVENT_TYPES:
            by_id[db_id] = payload
    if not by_id:
        return
    ids = sorted(by_id)
    chunk = 500
    for start in range(0, len(ids), chunk):
        part = ids[start : start + chunk]
        rows = c.execute(
            select(conversation_activity_events.c.id, conversation_activity_events.c.payload).where(
                conversation_activity_events.c.id.in_(part)
            )
        ).all()
        for row_id, full in rows:
            if not isinstance(full, Mapping):
                continue
            slim = by_id[int(row_id)]
            for key in _HEAVY_PAYLOAD_KEYS:
                if key in full and key not in slim:
                    slim[key] = full[key]


def query_activity_window(
    c: Connection,
    *,
    user_id: str,
    conversation_id: str,
    turns: Sequence[Mapping[str, object]],
    limit: int = 150,
    before_id: int | None = None,
    encode_cursor: Callable[[int], str] | None = None,
    allowed_turn_ids: set[str] | None = None,
) -> tuple[list[dict[str, object]], bool, int | None]:
    settled_turns = {
        str(t["turn_id"])
        for t in turns
        if str(t.get("state") or "") in _SETTLED_TURN_STATES
    }
    has_settled_turns = bool(settled_turns)
    slim_payload = c.dialect.name == "sqlite"
    stmt = select(*_activity_scan_columns(slim=slim_payload)).where(
        owner_eq(conversation_activity_events.c.user_id, user_id),
        conversation_activity_events.c.conversation_id == conversation_id,
        conversation_activity_events.c.event_type.notin_(_ALWAYS_SKIP_EVENTS),
    )
    if has_settled_turns:
        settled_turns_subq = select(conversation_turns.c.turn_id).where(
            conversation_turns.c.conversation_id == conversation_id,
            conversation_turns.c.state.in_(_SETTLED_TURN_STATES),
        )
        stmt = stmt.where(
            ~(
                conversation_activity_events.c.turn_id.in_(settled_turns_subq)
                & conversation_activity_events.c.event_type.in_(_SETTLED_SKIP_EVENTS)
            )
        )

    is_initial_window = before_id is None
    fetch_limit = max(limit * 4, 400)
    batches_reversed: list[list[dict[str, object]]] = []
    cursor_before = before_id
    reached_start = False
    stopped_at_turn_boundary = False
    total_rows_scanned = 0
    approx_total_survivors = 0
    approx_tier1_survivors = 0
    compacted: list[dict[str, object]] = []

    while True:
        if is_initial_window:
            remaining_scan = MAX_INITIAL_SCAN_ROWS - total_rows_scanned
            if remaining_scan <= 0:
                break
            effective_fetch = min(fetch_limit, remaining_scan)
            sql_limit = effective_fetch + 1
        else:
            effective_fetch = fetch_limit
            sql_limit = effective_fetch

        batch_stmt = stmt
        if cursor_before is not None:
            batch_stmt = batch_stmt.where(conversation_activity_events.c.id < cursor_before)
        desc_batch = c.execute(
            batch_stmt.order_by(conversation_activity_events.c.id.desc()).limit(sql_limit)
        ).mappings().all()
        if not desc_batch:
            reached_start = True
            break
        if is_initial_window:
            if len(desc_batch) > effective_fetch:
                desc_batch = desc_batch[:effective_fetch]
            else:
                reached_start = True
        else:
            if len(desc_batch) < effective_fetch:
                reached_start = True
        total_rows_scanned += len(desc_batch)

        new_prepared: list[dict[str, object]] = []
        if allowed_turn_ids is not None:
            filtered_desc: list[Mapping[str, object]] = []
            for idx_row, row in enumerate(desc_batch):
                row_turn = str(row.get("turn_id") or "")
                if not row_turn or row_turn in allowed_turn_ids:
                    filtered_desc.append(row)
                else:
                    # Since turns are chronological, once older rows outside allowed_turn_ids appear
                    # and none of the remaining rows in this descending batch belong to allowed_turn_ids,
                    # we have crossed past the visible message window.
                    if not any(
                        (not str(rem.get("turn_id") or "")) or str(rem.get("turn_id") or "") in allowed_turn_ids
                        for rem in desc_batch[idx_row + 1 :]
                    ):
                        stopped_at_turn_boundary = True
                        break
            if filtered_desc:
                new_prepared = _prepare_activity_batch(filtered_desc)
                batches_reversed.append(new_prepared)
        else:
            new_prepared = _prepare_activity_batch(desc_batch)
            batches_reversed.append(new_prepared)
        cursor_before = int(desc_batch[-1]["id"])

        if new_prepared:
            b_total, b_tier1 = _estimate_batch_survivor_counts(new_prepared, settled_turns)
            approx_total_survivors += b_total
            approx_tier1_survivors += b_tier1

        must_stop = (
            reached_start
            or stopped_at_turn_boundary
            or (is_initial_window and total_rows_scanned >= MAX_INITIAL_SCAN_ROWS)
        )
        # Avoid quadratic re-compaction across fetch iterations: only run full compaction once
        # the cheap survivor estimate meets the target window or we hit a hard boundary.
        ready_to_compact = (
            must_stop
            or (approx_tier1_survivors >= limit if is_initial_window else approx_total_survivors > limit)
        )
        if ready_to_compact:
            collected_rows = [
                row
                for batch in reversed(batches_reversed)
                for row in batch
            ]
            compacted = compact_snapshot_activities(
                collected_rows,
                turns,
                keep_db_id=True,
                encode_cursor=encode_cursor,
                defer_cursor_encoding=True,
            )
            if is_initial_window:
                tier1_count = sum(1 for item in compacted if not _is_tier2_activity(item))
                approx_tier1_survivors = tier1_count
                if tier1_count >= limit or must_stop:
                    break
            else:
                approx_total_survivors = len(compacted)
                if len(compacted) > limit or must_stop:
                    break
        fetch_limit = min(fetch_limit * 3, 6000)

    if not compacted and batches_reversed:
        collected_rows = [
            row
            for batch in reversed(batches_reversed)
            for row in batch
        ]
        compacted = compact_snapshot_activities(
            collected_rows,
            turns,
            keep_db_id=True,
            encode_cursor=encode_cursor,
            defer_cursor_encoding=True,
        )

    if not compacted:
        return [], False, None
    if is_initial_window:
        window, dropped_before_min = _select_two_tier_window(
            compacted,
            limit=limit,
            settled_turns=settled_turns,
        )
        has_older = dropped_before_min or stopped_at_turn_boundary or (not reached_start)
    else:
        window = _older_page_window(compacted, limit=limit)
        has_older = (len(compacted) > len(window)) or stopped_at_turn_boundary or (not reached_start)
    oldest_id: int | None = _min_window_db_id(window) if has_older else None
    if slim_payload:
        _restore_heavy_payload_keys(c, window)
    for item in window:
        item.pop("_db_id", None)
        item.pop("_absorbed_started_db_id", None)
        cid = int(item.pop("_cursor_id"))
        cseq = int(item.pop("_cursor_seq"))
        item["cursor"] = encode_cursor(cid) if callable(encode_cursor) else str(cseq)
    return window, has_older, oldest_id


def query_conversation_header(
    engine: Engine,
    conversation_id: str,
    user_id: str,
) -> dict[str, object]:
    with engine.connect() as c:
        conv = c.execute(
            select(conversations).where(
                conversations.c.conversation_id == conversation_id,
                conversations.c.user_id == user_id,
            )
        ).mappings().first()
        if conv is None:
            raise ApplicationNotFoundError(conversation_id)
        project_id = conv.get("project_id")
        project_name: str | None = None
        if project_id:
            project_name = c.execute(
                select(projects.c.name).where(
                    projects.c.project_id == project_id,
                    projects.c.user_id == user_id,
                    projects.c.archived_at.is_(None),
                )
            ).scalar_one_or_none()
    raw_conv_mode = str(conv.get("mode") or "chat").strip().lower()
    conv_mode = raw_conv_mode if raw_conv_mode in {"chat", "code", "friend", "pulse"} else "chat"
    conv_perm = str(conv.get("permission_mode") or ("accept_edits" if conv_mode == "code" else "ask_permissions"))
    return {
        "conversation_id": conv["conversation_id"],
        "title": conv["title"],
        "state": conv["state"],
        "mode": conv_mode,
        "permission_mode": conv_perm,
        "orin_pc_linked": bool(conv.get("orin_pc_linked")),
        "provider": conv["provider"],
        "model_id": conv["model_id"],
        "project_id": str(project_id) if project_id else None,
        "project_name": str(project_name) if project_name else None,
    }


def query_pending_interactive_state(
    engine: Engine,
    conversation_id: str,
    user_id: str,
    *,
    after_sequence: int = 0,
    activity_limit: int = 400,
    turn_limit: int = 10,
) -> dict[str, object]:
    """Lightweight read for Discord session polling without building a full conversation snapshot (R-27).

    Reads only recent turns, the last assistant message, recent/new activity
    events, and pending queued input flags in one short SQLite connection.
    """
    from agentos.persistence.postgres.schema import (
        conversation_activity_events,
        conversation_input_queue,
        conversation_messages,
        conversation_turns,
    )

    with engine.connect() as conn:
        turn_rows = (
            conn.execute(
                select(conversation_turns)
                .where(
                    conversation_turns.c.conversation_id == conversation_id,
                    conversation_turns.c.user_id == user_id,
                )
                .order_by(conversation_turns.c.created_at.desc())
                .limit(max(1, int(turn_limit)))
            )
            .mappings()
            .all()
        )
        turns = _serialize_turns(list(reversed(turn_rows)))

        last_assistant_row = (
            conn.execute(
                select(conversation_messages)
                .where(
                    conversation_messages.c.conversation_id == conversation_id,
                    conversation_messages.c.user_id == user_id,
                    conversation_messages.c.role == "assistant",
                )
                .order_by(conversation_messages.c.sequence.desc())
                .limit(1)
            )
            .mappings()
            .first()
        )
        last_assistant_message = (
            {
                "message_id": str(last_assistant_row["message_id"]),
                "role": str(last_assistant_row["role"]),
                "content": str(last_assistant_row.get("content") or ""),
                "sequence": int(last_assistant_row["sequence"]),
            }
            if last_assistant_row is not None
            else None
        )

        act_query = select(conversation_activity_events).where(
            conversation_activity_events.c.conversation_id == conversation_id,
            owner_eq(conversation_activity_events.c.user_id, user_id),
        )
        if after_sequence > 0:
            act_query = act_query.where(conversation_activity_events.c.id > int(after_sequence))
        act_rows = (
            conn.execute(
                act_query.order_by(conversation_activity_events.c.id.desc()).limit(max(1, int(activity_limit)))
            )
            .mappings()
            .all()
        )
        activities = [dict(row) for row in reversed(act_rows)]
        max_sequence = max((int(a["id"]) for a in activities if a.get("id") is not None), default=int(after_sequence))

        pending_q_rows = (
            conn.execute(
                select(conversation_input_queue.c.content).where(
                    conversation_input_queue.c.conversation_id == conversation_id,
                    conversation_input_queue.c.user_id == user_id,
                    conversation_input_queue.c.state == "pending",
                )
            )
            .scalars()
            .all()
        )

    return {
        "turns": turns,
        "last_assistant_message": last_assistant_message,
        "activities": activities,
        "max_sequence": max_sequence,
        "has_new_events": bool(activities),
        "pending_queue_contents": [str(item or "") for item in pending_q_rows],
    }


def _serialize_attachments(attachment_rows: Sequence[Mapping[str, object]]) -> dict[str, list[dict[str, object]]]:
    attachments_by_message: dict[str, list[dict[str, object]]] = {}
    for row in attachment_rows:
        attachments_by_message.setdefault(str(row["message_id"]), []).append({
            "path": str(row["path"]),
            "original_name": str(row["original_name"]),
            "media_type": str(row["media_type"]),
            "kind": str(row["kind"]),
            "bytes": int(row["bytes"]),
        })
    return attachments_by_message


def _serialize_commands(command_rows: Sequence[Mapping[str, object]]) -> dict[str, dict[str, object]]:
    return {
        str(row["message_id"]): {
            "command_id": str(row["command_id"]),
            "slug": str(row["command_id"]).split(":", 1)[-1],
            "arguments": str(row["arguments"]),
        }
        for row in command_rows
    }


def _serialize_message(
    m: Mapping[str, object],
    *,
    attachments_by_message: Mapping[str, list[dict[str, object]]],
    command_by_message: Mapping[str, dict[str, object]],
    turn_by_message: Mapping[str, str],
    turn_by_id: Mapping[str, Mapping[str, object]],
    schedule_sources: Mapping[str, str],
) -> dict[str, object]:
    turn_id = str(m["turn_id"]) if m.get("turn_id") else turn_by_message.get(str(m["message_id"]))
    turn = turn_by_id.get(turn_id) if turn_id else None
    sched_id = str(turn["scheduled_by_schedule_id"]) if turn and turn.get("scheduled_by_schedule_id") else None
    sched_source = schedule_sources.get(sched_id) if sched_id else None
    initiator_kind = str(turn["initiator_kind"]) if turn and turn.get("initiator_kind") else None
    is_internal = is_internal_system_user_message(
        m["role"],
        m["content"],
        schedule_source=sched_source,
        initiator_kind=initiator_kind,
    )
    payload: dict[str, object] = {
        "message_id": m["message_id"],
        "sequence": int(m["sequence"]),
        "role": m["role"],
        "content": m["content"],
        "status": m["status"],
        "retryable": bool(m["retryable"]),
        "attachments": attachments_by_message.get(str(m["message_id"]), []),
        "command": command_by_message.get(str(m["message_id"])),
        "turn_id": turn_id,
    }
    raw_metadata = m.get("metadata_json")
    if isinstance(raw_metadata, Mapping):
        payload["metadata"] = dict(raw_metadata)
    elif isinstance(raw_metadata, str) and raw_metadata.strip():
        try:
            parsed_metadata = json.loads(raw_metadata)
            if isinstance(parsed_metadata, dict):
                payload["metadata"] = parsed_metadata
        except ValueError:
            pass
    if m.get("created_at") is not None:
        payload["created_at"] = _format_occurred_at(m["created_at"])
    if is_internal:
        payload["internal"] = True
    return payload


def _serialize_turns(turns: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    return [
        {
            "turn_id": t["turn_id"],
            "state": t["state"],
            "created_at": _format_occurred_at(t["created_at"]),
            "started_at": _format_occurred_at(t["started_at"]) if t["started_at"] else None,
            "finished_at": _format_occurred_at(t["finished_at"]) if t["finished_at"] else None,
            "scheduled_by_schedule_id": t["scheduled_by_schedule_id"],
            "code_mode": t.get("code_mode"),
        }
        for t in turns
    ]


def query_conversation_snapshot(
    engine: Engine,
    activity_store: Any,
    conversation_id: str,
    user_id: str,
    *,
    message_limit: int | None = None,
    activity_limit: int = 600,
    public_activity_fn: Callable[..., dict[str, object]],
) -> dict[str, object]:
    bounded_msg_limit = (
        min(max(int(message_limit), 1), 500)
        if message_limit is not None and int(message_limit) > 0
        else None
    )
    bounded_act_limit = min(max(int(activity_limit), 1), 1000)
    has_older_messages = False
    oldest_message_sequence: int | None = None

    with engine.connect() as c:
        conv = c.execute(
            select(conversations).where(
                conversations.c.conversation_id == conversation_id,
                conversations.c.user_id == user_id,
            )
        ).mappings().first()
        if conv is None:
            raise ApplicationNotFoundError(conversation_id)
        project_id = conv.get("project_id")
        project_name: str | None = None
        if project_id:
            project_name = c.execute(
                select(projects.c.name).where(
                    projects.c.project_id == project_id,
                    projects.c.user_id == user_id,
                    projects.c.archived_at.is_(None),
                )
            ).scalar_one_or_none()

        prev_excluded_msg: Mapping[str, object] | None = None
        if bounded_msg_limit is not None:
            desc_messages = c.execute(
                select(conversation_messages)
                .where(conversation_messages.c.conversation_id == conversation_id)
                .order_by(conversation_messages.c.sequence.desc())
                .limit(bounded_msg_limit + 1)
            ).mappings().all()
            has_older_messages = len(desc_messages) > bounded_msg_limit
            if has_older_messages:
                prev_excluded_msg = desc_messages[bounded_msg_limit]
            messages = list(reversed(desc_messages[:bounded_msg_limit]))
            if has_older_messages and messages:
                oldest_message_sequence = int(messages[0]["sequence"])
            window_msg_ids = [str(m["message_id"]) for m in messages]
            if window_msg_ids:
                attachment_rows = c.execute(
                    select(conversation_message_attachments)
                    .where(
                        conversation_message_attachments.c.conversation_id == conversation_id,
                        conversation_message_attachments.c.message_id.in_(window_msg_ids),
                    )
                    .order_by(conversation_message_attachments.c.id)
                ).mappings().all()
                command_rows = c.execute(
                    select(conversation_message_commands).where(
                        conversation_message_commands.c.conversation_id == conversation_id,
                        conversation_message_commands.c.message_id.in_(window_msg_ids),
                    )
                ).mappings().all()
            else:
                attachment_rows = []
                command_rows = []
        else:
            messages = c.execute(
                select(conversation_messages)
                .where(conversation_messages.c.conversation_id == conversation_id)
                .order_by(conversation_messages.c.sequence)
            ).mappings().all()
            attachment_rows = c.execute(
                select(conversation_message_attachments)
                .where(conversation_message_attachments.c.conversation_id == conversation_id)
                .order_by(conversation_message_attachments.c.id)
            ).mappings().all()
            command_rows = c.execute(
                select(conversation_message_commands).where(
                    conversation_message_commands.c.conversation_id == conversation_id
                )
            ).mappings().all()

        turns = c.execute(
            select(conversation_turns)
            .where(conversation_turns.c.conversation_id == conversation_id)
            .order_by(conversation_turns.c.created_at, conversation_turns.c.id)
        ).mappings().all()

        turn_by_message: dict[str, str] = {}
        for t in turns:
            t_id_str = str(t["turn_id"])
            if t.get("user_message_id"):
                turn_by_message[str(t["user_message_id"])] = t_id_str
            if t.get("assistant_message_id"):
                turn_by_message[str(t["assistant_message_id"])] = t_id_str

        # R3-B05 / R4-B05: if the newest (tail) turn exceeds message_limit, bring the entire tail
        # turn when it fits within MAX_TAIL_TURN_EXPANDED_MESSAGES. If the tail turn ALONE exceeds
        # MAX_TAIL_TURN_EXPANDED_MESSAGES, DO NOT expand to an arbitrary cap — keep it paginated
        # by message (oldest_message_sequence) and hold back has_more_turns/oldest_turn_cursor
        # until message pagination reaches the start of this turn.
        tail_turn_paginated_by_message = False
        if bounded_msg_limit is not None and has_older_messages and turns and prev_excluded_msg is not None:
            _excluded_tid = (
                str(prev_excluded_msg["turn_id"])
                if prev_excluded_msg.get("turn_id")
                else turn_by_message.get(str(prev_excluded_msg["message_id"]))
            )
            _tail_turn = turns[-1]
            _tail_turn_id = str(_tail_turn["turn_id"])
            if _excluded_tid and _excluded_tid == _tail_turn_id:
                _tail_linked_ids = [
                    str(_tail_turn[k])
                    for k in ("user_message_id", "assistant_message_id")
                    if _tail_turn.get(k)
                ]
                _tail_cond = conversation_messages.c.turn_id == _tail_turn_id
                if _tail_linked_ids:
                    _tail_cond = or_(_tail_cond, conversation_messages.c.message_id.in_(_tail_linked_ids))
                _min_tail_seq = c.execute(
                    select(func.min(conversation_messages.c.sequence)).where(
                        conversation_messages.c.conversation_id == conversation_id,
                        _tail_cond,
                    )
                ).scalar()
                if _min_tail_seq is not None:
                    _expansion_cap = max(bounded_msg_limit, MAX_TAIL_TURN_EXPANDED_MESSAGES)
                    _tail_desc = c.execute(
                        select(conversation_messages)
                        .where(
                            conversation_messages.c.conversation_id == conversation_id,
                            conversation_messages.c.sequence >= int(_min_tail_seq),
                        )
                        .order_by(conversation_messages.c.sequence.desc())
                        .limit(_expansion_cap + 1)
                    ).mappings().all()
                    if len(_tail_desc) <= _expansion_cap:
                        messages = list(reversed(_tail_desc))
                        if messages:
                            prev_excluded_msg = c.execute(
                                select(conversation_messages)
                                .where(
                                    conversation_messages.c.conversation_id == conversation_id,
                                    conversation_messages.c.sequence < int(messages[0]["sequence"]),
                                )
                                .order_by(conversation_messages.c.sequence.desc())
                                .limit(1)
                            ).mappings().first()
                        else:
                            prev_excluded_msg = None
                        has_older_messages = prev_excluded_msg is not None
                        oldest_message_sequence = int(messages[0]["sequence"]) if (has_older_messages and messages) else None
                        _expanded_msg_ids = [str(m["message_id"]) for m in messages]
                        if _expanded_msg_ids:
                            attachment_rows = c.execute(
                                select(conversation_message_attachments)
                                .where(
                                    conversation_message_attachments.c.conversation_id == conversation_id,
                                    conversation_message_attachments.c.message_id.in_(_expanded_msg_ids),
                                )
                                .order_by(conversation_message_attachments.c.id)
                            ).mappings().all()
                            command_rows = c.execute(
                                select(conversation_message_commands).where(
                                    conversation_message_commands.c.conversation_id == conversation_id,
                                    conversation_message_commands.c.message_id.in_(_expanded_msg_ids),
                                )
                            ).mappings().all()
                        else:
                            attachment_rows = []
                            command_rows = []
                    else:
                        # Giant tail turn (> MAX_TAIL_TURN_EXPANDED_MESSAGES): keep the initial
                        # bounded_msg_limit message page intact and paginate intra-turn by message.
                        tail_turn_paginated_by_message = True

        allowed_activity_turns: set[str] | None = None
        if bounded_msg_limit is not None and has_older_messages:
            allowed_activity_turns = {
                str(m["turn_id"]) if m.get("turn_id") else turn_by_message.get(str(m["message_id"]), "")
                for m in messages
            }
            allowed_activity_turns.discard("")
            for t in turns[-3:]:
                allowed_activity_turns.add(str(t["turn_id"]))
            for t in turns:
                if str(t.get("state") or "") not in _SETTLED_TURN_STATES:
                    allowed_activity_turns.add(str(t["turn_id"]))

        activities: list[dict[str, object]] = []
        activity_cursor = "0"
        has_older_activities = False
        oldest_activity_id: int | None = None
        context_usage: dict[str, object] | None = None

        if activity_store is not None and hasattr(activity_store, "_encode_cursor"):
            max_id = c.execute(
                select(func.max(conversation_activity_events.c.id)).where(
                    owner_eq(conversation_activity_events.c.user_id, user_id),
                    conversation_activity_events.c.conversation_id == conversation_id,
                )
            ).scalar()
            if max_id is not None:
                activity_cursor = activity_store._encode_cursor(
                    user_id, conversation_id, int(max_id)
                )
                encode_fn = lambda pos: activity_store._encode_cursor(
                    user_id, conversation_id, int(pos)
                )
                activities, has_older_activities, oldest_activity_id = query_activity_window(
                    c,
                    user_id=user_id,
                    conversation_id=conversation_id,
                    turns=turns,
                    limit=bounded_act_limit,
                    before_id=None,
                    encode_cursor=encode_fn,
                    allowed_turn_ids=allowed_activity_turns,
                )
                ctx_rows = c.execute(
                    select(conversation_activity_events.c.payload)
                    .where(
                        owner_eq(conversation_activity_events.c.user_id, user_id),
                        conversation_activity_events.c.conversation_id == conversation_id,
                        conversation_activity_events.c.event_type.in_((
                            AgentActivityEventType.CONTEXT_UPDATED.value,
                            AgentActivityEventType.CONTEXT_COMPACTED.value,
                        )),
                    )
                    .order_by(conversation_activity_events.c.id.desc())
                    .limit(5)
                ).scalars().all()
                for raw_ctx in ctx_rows:
                    plain_ctx = plain_payload(raw_ctx)
                    if isinstance(plain_ctx, dict) and "used_tokens" in plain_ctx:
                        context_usage = repair_context_usage(plain_ctx)
                        break

        schedule_sources = load_schedule_sources_by_id(c, turns)

    if activity_store is not None and not hasattr(activity_store, "_encode_cursor"):
        cursor: str = "0"
        while True:
            page = activity_store.replay(user_id, conversation_id, cursor=cursor, limit=500)
            if not page.events:
                break
            cursors = page.cursors or tuple(str(item.sequence) for item in page.events)
            activities.extend(
                public_activity_fn(item, item_cursor)
                for item, item_cursor in zip(page.events, cursors)
            )
            cursor = page.next_cursor or cursor
            activity_cursor = cursor
            if len(page.events) < 500:
                break
        activities = compact_snapshot_activities(
            [
                {
                    "id": int(item.get("sequence", idx + 1)),
                    "event_id": item["event_id"],
                    "event_type": item["event_type"],
                    "sequence": int(item["sequence"]),
                    "summary": item["summary"],
                    "payload": item.get("payload") or {},
                    "created_at": item["occurred_at"],
                    "turn_id": item["turn_id"],
                    "execution_id": item["execution_id"],
                    "agent_id": item["agent_id"],
                    "parent_agent_id": item.get("parent_agent_id"),
                }
                for idx, item in enumerate(activities)
            ],
            turns,
        )

    if context_usage is None:
        context_usage = next(
            (
                dict(item.get("payload") or {})
                for item in reversed(activities)
                if item.get("event_type") in {
                    AgentActivityEventType.CONTEXT_UPDATED.value,
                    AgentActivityEventType.CONTEXT_COMPACTED.value,
                }
                and isinstance(item.get("payload"), Mapping)
                and "used_tokens" in item["payload"]
            ),
            None,
        )

    attachments_by_message = _serialize_attachments(attachment_rows)
    command_by_message = _serialize_commands(command_rows)

    raw_conv_mode = str(conv.get("mode") or "chat").strip().lower()
    conv_mode = raw_conv_mode if raw_conv_mode in {"chat", "code", "friend", "pulse"} else "chat"
    conv_perm = str(conv.get("permission_mode") or ("accept_edits" if conv_mode == "code" else "ask_permissions"))

    turn_by_id = {str(t["turn_id"]): t for t in turns}
    serialized_messages = [
        _serialize_message(
            m,
            attachments_by_message=attachments_by_message,
            command_by_message=command_by_message,
            turn_by_message=turn_by_message,
            turn_by_id=turn_by_id,
            schedule_sources=schedule_sources,
        )
        for m in messages
    ]

    turns_for_payload: Sequence[Mapping[str, object]] = turns
    has_more_turns = False
    oldest_turn_cursor: str | None = None
    if bounded_msg_limit is not None and has_older_messages and turns:
        # Restrict turns_for_payload to a contiguous suffix of turns that are
        # completely inside the loaded message window so calling
        # /turns?before_turn_id=<oldest_turn_cursor> always returns earlier turns
        # (including any partially-clipped boundary turn) and never yields an
        # empty page while older history remains (R2-B05).
        loaded_turn_ids = {
            str(m["turn_id"])
            for m in serialized_messages
            if m.get("turn_id")
        }
        excluded_turn_id = (
            str(prev_excluded_msg["turn_id"])
            if prev_excluded_msg is not None and prev_excluded_msg.get("turn_id")
            else (
                turn_by_message.get(str(prev_excluded_msg["message_id"]))
                if prev_excluded_msg is not None
                else None
            )
        )
        start_idx: int | None = None
        for idx, t in enumerate(turns):
            if str(t["turn_id"]) in loaded_turn_ids:
                start_idx = idx
                break
        if start_idx is not None:
            if (
                excluded_turn_id
                and str(turns[start_idx]["turn_id"]) == excluded_turn_id
                and start_idx + 1 < len(turns)
            ):
                start_idx += 1
            if len(turns) > 80:
                start_idx = max(start_idx, len(turns) - 60)
            turns_for_payload = turns[start_idx:]
        elif len(turns) > 80:
            turns_for_payload = turns[-60:]

    if turns_for_payload and not tail_turn_paginated_by_message:
        payload_pks = [int(t["id"]) for t in turns_for_payload if t.get("id") is not None]
        if payload_pks:
            first_pk_int = min(payload_pks)
            oldest_turn_cursor = str(first_pk_int)
            has_more_turns = any(
                t.get("id") is not None and int(t["id"]) < first_pk_int
                for t in turns
            )

    return {
        "conversation_id": conv["conversation_id"],
        "title": conv["title"],
        "state": conv["state"],
        "mode": conv_mode,
        "permission_mode": conv_perm,
        "orin_pc_linked": bool(conv.get("orin_pc_linked")),
        "provider": conv["provider"],
        "model_id": conv["model_id"],
        "project_id": str(project_id) if project_id else None,
        "project_name": str(project_name) if project_name else None,
        "messages": serialized_messages,
        "has_older_messages": has_older_messages,
        "oldest_message_sequence": oldest_message_sequence,
        "has_more_turns": has_more_turns,
        "oldest_turn_cursor": oldest_turn_cursor,
        "turns": _serialize_turns(turns_for_payload),
        "activities": activities,
        "activity_cursor": activity_cursor,
        "has_older_activities": has_older_activities,
        "oldest_activity_id": oldest_activity_id,
        "context_usage": context_usage,
    }


def query_older_messages(
    engine: Engine,
    conversation_id: str,
    user_id: str,
    *,
    before_sequence: int,
    limit: int = 50,
) -> dict[str, object]:
    bounded_limit = min(max(int(limit), 1), 200)
    with engine.connect() as c:
        conv = c.execute(
            select(conversations.c.conversation_id).where(
                conversations.c.conversation_id == conversation_id,
                conversations.c.user_id == user_id,
            )
        ).first()
        if conv is None:
            raise ApplicationNotFoundError(conversation_id)
        desc_messages = c.execute(
            select(conversation_messages)
            .where(
                conversation_messages.c.conversation_id == conversation_id,
                conversation_messages.c.sequence < int(before_sequence),
            )
            .order_by(conversation_messages.c.sequence.desc())
            .limit(bounded_limit + 1)
        ).mappings().all()
        has_older = len(desc_messages) > bounded_limit
        prev_excluded_msg = desc_messages[bounded_limit] if has_older else None
        messages = list(reversed(desc_messages[:bounded_limit]))
        oldest_seq: int | None = int(messages[0]["sequence"]) if (has_older and messages) else None
        msg_ids = [str(m["message_id"]) for m in messages]
        direct_turn_ids = [str(m["turn_id"]) for m in messages if m.get("turn_id")]
        all_conv_turns = c.execute(
            select(conversation_turns)
            .where(conversation_turns.c.conversation_id == conversation_id)
            .order_by(conversation_turns.c.id)
        ).mappings().all()
        if msg_ids:
            attachment_rows = c.execute(
                select(conversation_message_attachments)
                .where(
                    conversation_message_attachments.c.conversation_id == conversation_id,
                    conversation_message_attachments.c.message_id.in_(msg_ids),
                )
                .order_by(conversation_message_attachments.c.id)
            ).mappings().all()
            command_rows = c.execute(
                select(conversation_message_commands).where(
                    conversation_message_commands.c.conversation_id == conversation_id,
                    conversation_message_commands.c.message_id.in_(msg_ids),
                )
            ).mappings().all()
            turn_cond = (
                conversation_turns.c.user_message_id.in_(msg_ids)
                | conversation_turns.c.assistant_message_id.in_(msg_ids)
            )
            if direct_turn_ids:
                turn_cond = turn_cond | conversation_turns.c.turn_id.in_(direct_turn_ids)
            matching_turns = c.execute(
                select(conversation_turns)
                .where(
                    conversation_turns.c.conversation_id == conversation_id,
                    turn_cond,
                )
                .order_by(conversation_turns.c.created_at)
            ).mappings().all()
        else:
            attachment_rows = []
            command_rows = []
            matching_turns = []
        schedule_sources = load_schedule_sources_by_id(c, all_conv_turns)

    attachments_by_message = _serialize_attachments(attachment_rows)
    command_by_message = _serialize_commands(command_rows)
    turn_by_message: dict[str, str] = {}
    turn_pk_by_id: dict[str, int] = {}
    for t in all_conv_turns:
        t_id_str = str(t["turn_id"])
        if t.get("id") is not None:
            turn_pk_by_id[t_id_str] = int(t["id"])
        if t.get("user_message_id"):
            turn_by_message[str(t["user_message_id"])] = t_id_str
        if t.get("assistant_message_id"):
            turn_by_message[str(t["assistant_message_id"])] = t_id_str

    # R4-B05: expose has_more_turns / oldest_turn_cursor from /messages pagination ONLY once
    # message pagination has reached the start of the boundary turn (never while older messages
    # of that same turn still remain before oldest_seq).
    has_more_turns = False
    oldest_turn_cursor: str | None = None
    if has_older and messages and all_conv_turns:
        oldest_msg = messages[0]
        oldest_loaded_tid = (
            str(oldest_msg["turn_id"])
            if oldest_msg.get("turn_id")
            else turn_by_message.get(str(oldest_msg["message_id"]))
        )
        excluded_tid = (
            str(prev_excluded_msg["turn_id"])
            if prev_excluded_msg is not None and prev_excluded_msg.get("turn_id")
            else (
                turn_by_message.get(str(prev_excluded_msg["message_id"]))
                if prev_excluded_msg is not None
                else None
            )
        )
        if oldest_loaded_tid and oldest_loaded_tid != excluded_tid:
            boundary_pk = turn_pk_by_id.get(oldest_loaded_tid)
            if boundary_pk is not None and any(
                t.get("id") is not None and int(t["id"]) < boundary_pk
                for t in all_conv_turns
            ):
                has_more_turns = True
                oldest_turn_cursor = str(boundary_pk)

    turn_by_id = {str(t["turn_id"]): t for t in all_conv_turns}
    return {
        "messages": [
            _serialize_message(
                m,
                attachments_by_message=attachments_by_message,
                command_by_message=command_by_message,
                turn_by_message=turn_by_message,
                turn_by_id=turn_by_id,
                schedule_sources=schedule_sources,
            )
            for m in messages
        ],
        "turns": _serialize_turns(matching_turns),
        "has_older_messages": has_older,
        "oldest_message_sequence": oldest_seq,
        "has_more_turns": has_more_turns,
        "oldest_turn_cursor": oldest_turn_cursor,
    }


def query_older_activities(
    engine: Engine,
    activity_store: Any,
    conversation_id: str,
    user_id: str,
    *,
    before_id: int,
    limit: int = 150,
) -> dict[str, object]:
    bounded_limit = min(max(int(limit), 1), 300)
    with engine.connect() as c:
        conv = c.execute(
            select(conversations.c.conversation_id).where(
                conversations.c.conversation_id == conversation_id,
                conversations.c.user_id == user_id,
            )
        ).first()
        if conv is None:
            raise ApplicationNotFoundError(conversation_id)
        turns = c.execute(
            select(conversation_turns)
            .where(conversation_turns.c.conversation_id == conversation_id)
            .order_by(conversation_turns.c.created_at)
        ).mappings().all()
        encode_fn = (
            (lambda pos: activity_store._encode_cursor(user_id, conversation_id, int(pos)))
            if activity_store is not None and hasattr(activity_store, "_encode_cursor")
            else None
        )
        activities, has_older, oldest_id = query_activity_window(
            c,
            user_id=user_id,
            conversation_id=conversation_id,
            turns=turns,
            limit=bounded_limit,
            before_id=int(before_id),
            encode_cursor=encode_fn,
        )
    return {
        "activities": activities,
        "has_older_activities": has_older,
        "oldest_activity_id": oldest_id,
    }


def query_conversation_turns_page(
    engine: Engine,
    activity_store: Any,
    conversation_id: str,
    user_id: str,
    *,
    limit: int = 15,
    before_turn_id: int | None = None,
) -> dict[str, object]:
    """Turn-based pagination using ``conversation_turns.c.id`` as the single cursor (R-44).

    Preserves:
    - Legacy messages without ``turn_id`` linked through ``user_message_id``/``assistant_message_id``
    - ``/btw`` / unlinked messages whose ``created_at`` falls inside the turn window (or after the newest turn on the first page)
    - Subagent activity events (preserving ``parent_agent_id``) with R-35 segment collapse
    - ``unclaimedEvents`` on the newest page (``before_turn_id is None``) for active turns without a finalized message
    """
    bounded_limit = min(max(int(limit), 1), 100)
    with engine.connect() as c:
        conv = c.execute(
            select(conversations.c.conversation_id).where(
                conversations.c.conversation_id == conversation_id,
                conversations.c.user_id == user_id,
            )
        ).first()
        if conv is None:
            raise ApplicationNotFoundError(conversation_id)

        turn_stmt = select(conversation_turns).where(
            conversation_turns.c.conversation_id == conversation_id,
            conversation_turns.c.user_id == user_id,
        )
        if before_turn_id is not None:
            turn_stmt = turn_stmt.where(conversation_turns.c.id < int(before_turn_id))
        desc_turns = (
            c.execute(
                turn_stmt.order_by(conversation_turns.c.id.desc()).limit(bounded_limit + 1)
            )
            .mappings()
            .all()
        )
        has_more = len(desc_turns) > bounded_limit
        turns = list(reversed(desc_turns[:bounded_limit]))
        oldest_turn_cursor = str(int(turns[0]["id"])) if turns else None

        turn_ids = [str(t["turn_id"]) for t in turns]
        turn_id_set = set(turn_ids)
        linked_msg_ids: set[str] = set()
        turn_by_message: dict[str, str] = {}
        for t in turns:
            t_id_str = str(t["turn_id"])
            if t.get("user_message_id"):
                uid = str(t["user_message_id"])
                linked_msg_ids.add(uid)
                turn_by_message[uid] = t_id_str
            if t.get("assistant_message_id"):
                aid = str(t["assistant_message_id"])
                linked_msg_ids.add(aid)
                turn_by_message[aid] = t_id_str

        # Collect messages linked to these turns + /btw or unlinked messages inside a gap-free
        # temporal partition: (-inf, t_p1) U [t_p1, t_p2) U ... U [t_pn, +inf) (B-11 / R-44).
        msg_rows: list[Mapping[str, object]] = []
        if turns:
            oldest_ts = turns[0]["created_at"]
            newest_ts = turns[-1]["created_at"]
            upper_bound_ts = None
            if before_turn_id is not None:
                upper_bound_ts = c.execute(
                    select(conversation_turns.c.created_at).where(
                        conversation_turns.c.conversation_id == conversation_id,
                        conversation_turns.c.user_id == user_id,
                        conversation_turns.c.id == int(before_turn_id),
                    )
                ).scalar_one_or_none()
            msg_cond = conversation_messages.c.turn_id.in_(turn_ids)
            if linked_msg_ids:
                msg_cond = msg_cond | conversation_messages.c.message_id.in_(sorted(linked_msg_ids))
            btw_cond = conversation_messages.c.turn_id.is_(None)
            if has_more:
                # More older turns remain -> bound lower edge at oldest_ts (older pages own < oldest_ts).
                btw_cond = btw_cond & (conversation_messages.c.created_at >= oldest_ts)
            # When not has_more (earliest page), omit lower bound so pre-turn messages (< oldest_ts) are included.
            if before_turn_id is not None:
                if upper_bound_ts is not None:
                    # Exclusive upper bound at the next newer page's oldest turn -> captures /btw between pages.
                    btw_cond = btw_cond & (conversation_messages.c.created_at < upper_bound_ts)
                else:
                    btw_cond = btw_cond & (conversation_messages.c.created_at <= newest_ts)
            msg_rows = (
                c.execute(
                    select(conversation_messages)
                    .where(
                        conversation_messages.c.conversation_id == conversation_id,
                        msg_cond | btw_cond,
                    )
                    .order_by(conversation_messages.c.sequence)
                )
                .mappings()
                .all()
            )
        elif before_turn_id is None:
            msg_rows = (
                c.execute(
                    select(conversation_messages)
                    .where(conversation_messages.c.conversation_id == conversation_id)
                    .order_by(conversation_messages.c.sequence)
                )
                .mappings()
                .all()
            )

        msg_ids = [str(m["message_id"]) for m in msg_rows]
        if msg_ids:
            attachment_rows = (
                c.execute(
                    select(conversation_message_attachments)
                    .where(
                        conversation_message_attachments.c.conversation_id == conversation_id,
                        conversation_message_attachments.c.message_id.in_(msg_ids),
                    )
                    .order_by(conversation_message_attachments.c.id)
                )
                .mappings()
                .all()
            )
            command_rows = (
                c.execute(
                    select(conversation_message_commands).where(
                        conversation_message_commands.c.conversation_id == conversation_id,
                        conversation_message_commands.c.message_id.in_(msg_ids),
                    )
                )
                .mappings()
                .all()
            )
        else:
            attachment_rows = []
            command_rows = []

        encode_fn = (
            (lambda pos: activity_store._encode_cursor(user_id, conversation_id, int(pos)))
            if activity_store is not None and hasattr(activity_store, "_encode_cursor")
            else None
        )
        activities: list[dict[str, object]] = []
        if turn_id_set:
            activities, _has_older_act, _oldest_act = query_activity_window(
                c,
                user_id=user_id,
                conversation_id=conversation_id,
                turns=turns,
                limit=600,
                before_id=None,
                encode_cursor=encode_fn,
                allowed_turn_ids=turn_id_set,
            )

        # Compute unclaimedEvents on the newest page: events of active/unsettled turns
        # or events whose turn_id does not yet have a finalized assistant message.
        unclaimed_events: list[dict[str, object]] = []
        if before_turn_id is None:
            finalized_turn_ids = {
                str(m["turn_id"] or turn_by_message.get(str(m["message_id"]), ""))
                for m in msg_rows
                if str(m.get("role") or "") == "assistant"
                and str(m.get("status") or "") in {"completed", "failed", "cancelled"}
            }
            finalized_turn_ids.discard("")
            active_turn_ids = {
                str(t["turn_id"])
                for t in turns
                if str(t.get("state") or "") not in _SETTLED_TURN_STATES
            }
            seen_unclaimed_ids: set[str] = set()
            for ev in activities:
                ev_turn = str(ev.get("turn_id") or "")
                if not ev_turn or ev_turn in active_turn_ids or ev_turn not in finalized_turn_ids:
                    ev_id = str(ev.get("event_id") or "")
                    if ev_id not in seen_unclaimed_ids:
                        seen_unclaimed_ids.add(ev_id)
                        unclaimed_events.append(ev)
            # Also include any brand-new activity events for an active turn not yet in `turns`
            extra_rows = (
                c.execute(
                    select(conversation_activity_events)
                    .where(
                        owner_eq(conversation_activity_events.c.user_id, user_id),
                        conversation_activity_events.c.conversation_id == conversation_id,
                    )
                    .order_by(conversation_activity_events.c.id.desc())
                    .limit(100)
                )
                .mappings()
                .all()
            )
            for row in reversed(extra_rows):
                ev_turn = str(row.get("turn_id") or "")
                ev_id = str(row.get("event_id") or "")
                if ev_turn in turn_id_set or ev_id in seen_unclaimed_ids:
                    continue
                if ev_turn and ev_turn in finalized_turn_ids:
                    continue
                payload = plain_payload(row.get("payload"))
                seen_unclaimed_ids.add(ev_id)
                created_val = row.get("created_at")
                unclaimed_events.append(
                    {
                        "event_id": ev_id,
                        "event_type": str(row.get("event_type") or ""),
                        "sequence": int(row["sequence"]) if row.get("sequence") is not None else int(row["id"]),
                        "cursor": encode_fn(int(row["id"])) if encode_fn else str(row["id"]),
                        "occurred_at": created_val.isoformat() if hasattr(created_val, "isoformat") else str(created_val or ""),
                        "turn_id": ev_turn,
                        "execution_id": str(row.get("execution_id") or ""),
                        "agent_id": str(row.get("agent_id") or ""),
                        "parent_agent_id": row.get("parent_agent_id"),
                        "summary": str(row.get("summary") or ""),
                        "payload": payload if isinstance(payload, dict) else {},
                    }
                )
        schedule_sources = load_schedule_sources_by_id(c, turns)

    attachments_by_message = _serialize_attachments(attachment_rows)
    command_by_message = _serialize_commands(command_rows)

    serialized_turns = [
        {
            "id": int(t["id"]),
            "turn_id": t["turn_id"],
            "state": t["state"],
            "created_at": t["created_at"].isoformat() if hasattr(t["created_at"], "isoformat") else str(t["created_at"]),
            "started_at": t["started_at"].isoformat() if t.get("started_at") and hasattr(t["started_at"], "isoformat") else None,
            "finished_at": t["finished_at"].isoformat() if t.get("finished_at") and hasattr(t["finished_at"], "isoformat") else None,
            "scheduled_by_schedule_id": t.get("scheduled_by_schedule_id"),
            "code_mode": t.get("code_mode"),
            "user_message_id": t.get("user_message_id"),
            "assistant_message_id": t.get("assistant_message_id"),
        }
        for t in turns
    ]
    turn_by_id = {str(t["turn_id"]): t for t in turns}
    serialized_messages = [
        _serialize_message(
            m,
            attachments_by_message=attachments_by_message,
            command_by_message=command_by_message,
            turn_by_message=turn_by_message,
            turn_by_id=turn_by_id,
            schedule_sources=schedule_sources,
        )
        for m in msg_rows
    ]

    return {
        "turns": serialized_turns,
        "messages": serialized_messages,
        "activities": activities,
        "unclaimedEvents": unclaimed_events,
        "has_more": has_more,
        "oldest_turn_cursor": oldest_turn_cursor,
    }
