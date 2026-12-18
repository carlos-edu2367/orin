"""Turn resume and current-turn history replay helpers for PostgresChatStore."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from sqlalchemy import insert, select, update

from agentos.agentic import transcript as turn_transcript
from agentos.agentic.events import AgentActivityEventType
from agentos.agentic.reminders import system_reminder
from agentos.agentic.runtime import STREAM_RESUME_REMINDER
from agentos.api.contracts import ApplicationConflictError, ApplicationNotFoundError
from agentos.execution.journal import ExecutionEffectKind, ExecutionJournalScope
from agentos.persistence.postgres.execution_adapters import (
    ExecutionApplicationAdapter,
    ExecutionQueryAdapter,
)
from agentos.persistence.postgres.execution_journal import PostgresExecutionJournal
from agentos.persistence.postgres.schema import (
    conversation_dispatches,
    conversation_events,
    conversation_messages,
    conversation_turn_steps,
    conversation_turns,
    conversations,
    projects,
)

MAX_QUEUED_REPLAY_CHARS = 16_000
# How many times the worker may re-queue one turn paused by PROVIDER_STREAM_INTERRUPTED on its own.
# Each resume refreshes the dispatch's updated_at, so without a cap a turn that fails the same way on
# every run (e.g. the CLI aborting after each tool call) was resumed forever, spending the user's quota.
# Past the cap the turn stays paused and the user resumes it by hand.
MAX_WORKER_AUTO_RESUMES = 2
WORKER_AUTO_RESUME_REASON = "worker_auto_resumed"


def _frame_tainted_history_messages(
    store,
    turn: Mapping[str, object],
    history: list[dict[str, object]],
) -> None:
    """Frame messages persisted with ``metadata.tainted=True`` as untrusted data and tag ``_tainted=True``."""
    conversation_id = str(turn.get("conversation_id") or "").strip()
    if not conversation_id or not history:
        return
    sequences = {
        int(item["_sequence"])
        for item in history
        if isinstance(item, Mapping)
        and isinstance(item.get("_sequence"), int)
        and not isinstance(item.get("_sequence"), bool)
    }
    if not sequences:
        return
    engine = getattr(store, "_engine", None)
    if engine is None:
        return
    with engine.connect() as c:
        rows = (
            c.execute(
                select(
                    conversation_messages.c.sequence,
                    conversation_messages.c.message_id,
                    conversation_messages.c.metadata_json,
                ).where(
                    conversation_messages.c.conversation_id == conversation_id,
                    conversation_messages.c.sequence.in_(sequences),
                    conversation_messages.c.metadata_json.is_not(None),
                )
            )
            .mappings()
            .all()
        )
    if not rows:
        return
    tainted_by_seq: dict[int, tuple[str, str]] = {}
    for row in rows:
        raw_meta = row.get("metadata_json")
        meta: dict[str, object] = {}
        if isinstance(raw_meta, str) and raw_meta.strip():
            try:
                loaded = json.loads(raw_meta)
                if isinstance(loaded, dict):
                    meta = loaded
            except ValueError:
                continue
        elif isinstance(raw_meta, Mapping):
            meta = dict(raw_meta)
        if meta.get("tainted") is True:
            role_tag = str(meta.get("pulse_message_role") or "").strip().lower()
            msg_id = str(row.get("message_id") or "").strip()
            tainted_by_seq[int(row["sequence"])] = (role_tag, msg_id)
    if not tainted_by_seq:
        return
    from agentos.permissions.taint import frame_untrusted_content

    for item in history:
        if not isinstance(item, dict):
            continue
        seq = item.get("_sequence")
        if not isinstance(seq, int) or isinstance(seq, bool) or seq not in tainted_by_seq:
            continue
        item["_tainted"] = True
        raw_content = item.get("content")
        if not isinstance(raw_content, str):
            continue
        if raw_content.strip() and not raw_content.lstrip().startswith("[untrusted external content from "):
            role_tag, msg_id = tainted_by_seq[seq]
            source_label = (
                "pulse external result"
                if role_tag == "result"
                else "pulse untrusted message"
            )
            nonce_seed = msg_id or f"{conversation_id}:{seq}"
            stable_nonce = hashlib.sha256(nonce_seed.encode("utf-8")).hexdigest()[:16]
            item["content"] = frame_untrusted_content(
                raw_content,
                source_label=source_label,
                tag_prefix="pulse-data",
                nonce=stable_nonce,
            )


def append_resumed_turn_history(
    store,
    turn: Mapping[str, object],
    history: list[dict[str, object]],
    *,
    rehydration_budget_tokens: int = 0,
) -> None:
    """Append the current turn's tool trajectory, partial assistant text, and resume note when resumed."""
    _frame_tainted_history_messages(store, turn, history)
    current_turn_id = str(turn.get("turn_id") or "")
    if not current_turn_id:
        return
    current_steps = store.turn_steps(
        str(turn["conversation_id"]), turn_ids=[current_turn_id]
    ).get(current_turn_id, [])
    # A normal run already holds its own steps in memory; replay them only into a resumed or re-dispatched turn.
    resumed = any(
        step.get("kind") == turn_transcript.STEP_QUEUED_INPUT
        and isinstance(step.get("payload"), Mapping)
        and bool(step["payload"].get("resume_reason"))
        for step in current_steps
    )
    if not resumed and int(turn.get("dispatch_attempts") or 1) <= 1:
        return
    tool_steps = [
        step
        for step in current_steps
        if step.get("kind") != turn_transcript.STEP_QUEUED_INPUT
    ]
    replayed_current: list[dict[str, object]] = []
    if tool_steps:
        budget = rehydration_budget_tokens if rehydration_budget_tokens > 0 else 64_000
        kept_current = turn_transcript.within_budget(tool_steps, budget)
        replayed_current = [
            dict(msg)
            for msg in turn_transcript.project(
                kept_current, str(turn.get("provider") or "")
            )
        ]
        history.extend(replayed_current)
    assistant_msg_id = str(turn.get("assistant_message_id") or "")
    if assistant_msg_id:
        with store._engine.connect() as c:
            partial_assistant = str(
                c.execute(
                    select(conversation_messages.c.content).where(
                        conversation_messages.c.message_id == assistant_msg_id
                    )
                ).scalar()
                or ""
            )
        if replayed_current and partial_assistant:
            step_texts = [
                str(step["payload"].get("text") or "")
                for step in tool_steps
                if step.get("kind") == turn_transcript.STEP_ASSISTANT_TOOL_CALL
                and isinstance(step.get("payload"), Mapping)
                and str(step["payload"].get("text") or "")
            ]
            partial_assistant = store._strip_replayed_assistant_text(
                partial_assistant,
                replayed_current,
                step_texts=step_texts or None,
            )
        if partial_assistant.strip():
            history.append({"role": "assistant", "content": partial_assistant})
    for step in current_steps:
        if step.get("kind") == turn_transcript.STEP_QUEUED_INPUT and isinstance(
            step.get("payload"), Mapping
        ):
            note_content = str(step["payload"].get("content") or "").strip()
            if note_content:
                history.append(
                    {"role": "user", "content": note_content[:MAX_QUEUED_REPLAY_CHARS]}
                )


def recent_interrupted_paused_turns(
    store, *, maximum_age: timedelta = timedelta(minutes=30)
) -> tuple[dict[str, object], ...]:
    """Paused turns interrupted by PROVIDER_STREAM_INTERRUPTED within maximum_age."""
    cutoff = datetime.now(UTC) - maximum_age
    with store._engine.connect() as c:
        rows = (
            c.execute(
                select(
                    conversation_turns,
                    projects.c.workspace_id.label("project_workspace_id"),
                    conversation_dispatches.c.last_error.label("last_error"),
                    conversation_dispatches.c.updated_at.label("dispatch_updated_at"),
                )
                .join(
                    conversations,
                    conversations.c.conversation_id
                    == conversation_turns.c.conversation_id,
                )
                .outerjoin(projects, projects.c.project_id == conversations.c.project_id)
                .join(
                    conversation_dispatches,
                    conversation_dispatches.c.turn_id == conversation_turns.c.turn_id,
                )
                .where(
                    conversation_turns.c.state == "paused",
                    conversation_dispatches.c.state == "paused",
                    conversation_dispatches.c.last_error
                    == "PROVIDER_STREAM_INTERRUPTED",
                    conversation_dispatches.c.updated_at >= cutoff,
                )
            )
            .mappings()
            .all()
        )
        if not rows:
            return ()
        turn_ids = [str(row["turn_id"]) for row in rows]
        resume_steps = c.execute(
            select(
                conversation_turn_steps.c.turn_id,
                conversation_turn_steps.c.payload,
            ).where(
                conversation_turn_steps.c.turn_id.in_(turn_ids),
                conversation_turn_steps.c.kind == turn_transcript.STEP_QUEUED_INPUT,
            )
        ).all()
    auto_resumes: dict[str, int] = {}
    for step_turn_id, payload in resume_steps:
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                payload = None
        if (
            isinstance(payload, Mapping)
            and payload.get("resume_reason") == WORKER_AUTO_RESUME_REASON
        ):
            key = str(step_turn_id)
            auto_resumes[key] = auto_resumes.get(key, 0) + 1
    return tuple(
        dict(row)
        for row in rows
        if auto_resumes.get(str(row["turn_id"]), 0) < MAX_WORKER_AUTO_RESUMES
    )


def resume_paused_turn(
    store,
    conversation_id: str,
    turn_id: str,
    user_id: str,
    *,
    reason: str = "user_resumed",
) -> dict[str, object]:
    """Acknowledge unknown effects on a paused turn and re-queue it to continue."""
    now = datetime.now(UTC)
    with store._engine.connect() as c:
        store._owned(c, conversation_id, user_id)
        turn_row = (
            c.execute(
                select(
                    conversation_turns,
                    projects.c.workspace_id.label("project_workspace_id"),
                    conversation_dispatches.c.state.label("dispatch_state"),
                )
                .join(
                    conversations,
                    conversations.c.conversation_id
                    == conversation_turns.c.conversation_id,
                )
                .outerjoin(projects, projects.c.project_id == conversations.c.project_id)
                .outerjoin(
                    conversation_dispatches,
                    conversation_dispatches.c.turn_id == conversation_turns.c.turn_id,
                )
                .where(
                    conversation_turns.c.conversation_id == conversation_id,
                    conversation_turns.c.turn_id == turn_id,
                    conversation_turns.c.user_id == user_id,
                )
            )
            .mappings()
            .first()
        )
        if turn_row is None:
            raise ApplicationNotFoundError(turn_id)
        turn = dict(turn_row)
        current_state = str(turn.get("state") or "")
        dispatch_state = str(turn.get("dispatch_state") or "")
        if current_state in {"queued", "starting", "running"} and dispatch_state != "paused":
            return {
                "resumed": True,
                "conversation_id": conversation_id,
                "turn_id": turn_id,
                "state": current_state,
                "acknowledged_effects": [],
            }
        if current_state != "paused":
            raise ApplicationConflictError(
                turn_id,
                code="TURN_NOT_PAUSED",
                message="only a paused turn can be resumed",
                retryable=False,
            )
        step_rows = (
            c.execute(
                select(
                    conversation_turn_steps.c.tool_call_id,
                    conversation_turn_steps.c.tool_name,
                    conversation_turn_steps.c.payload,
                ).where(
                    conversation_turn_steps.c.conversation_id == conversation_id,
                    conversation_turn_steps.c.turn_id == turn_id,
                    conversation_turn_steps.c.tool_call_id.is_not(None),
                )
            )
            .mappings()
            .all()
        )
    tool_by_inv = {
        str(r["tool_call_id"]): (str(r["tool_name"] or ""), str(r["payload"] or ""))
        for r in step_rows
    }
    query = ExecutionQueryAdapter(store._engine)
    control = ExecutionApplicationAdapter(store._engine)
    execution_id = str(turn["execution_id"])
    try:
        view = query.get(
            {
                "resource_id": execution_id,
                "user_id": user_id,
                "purpose": "execution.read",
            }
        )
        if view["state"] in {"FAILED", "CANCELLED", "COMPLETED"}:
            raise ApplicationConflictError(
                execution_id,
                int(view.get("state_version") or 0),
                code="TURN_NOT_PAUSED",
                message=f"turn {turn_id} cannot be resumed from terminal execution state '{view['state']}'",
                retryable=False,
            )
    except (LookupError, ApplicationNotFoundError):
        pass

    with store._engine.begin() as c:
        turn_updated = c.execute(
            update(conversation_turns)
            .where(
                conversation_turns.c.turn_id == turn_id,
                conversation_turns.c.state == "paused",
            )
            .values(state="queued", updated_at=now)
        )
        if not turn_updated.rowcount:
            raise ApplicationConflictError(
                turn_id,
                code="TURN_NOT_PAUSED",
                message="only a paused turn can be resumed",
                retryable=False,
            )

    try:
        try:
            view = query.get(
                {
                    "resource_id": execution_id,
                    "user_id": user_id,
                    "purpose": "execution.read",
                }
            )
            if view["state"] in {"FAILED", "CANCELLED", "COMPLETED"}:
                raise ApplicationConflictError(
                    execution_id,
                    int(view.get("state_version") or 0),
                    code="TURN_NOT_PAUSED",
                    message=f"turn {turn_id} cannot be resumed from terminal execution state '{view['state']}'",
                    retryable=False,
                )
            if view["state"] == "PAUSED":
                control.control(
                    {
                        "context": {"user_id": user_id, "execution_id": execution_id},
                        "action": "RESUME",
                        "expected_state_version": view["state_version"],
                        "reason": reason,
                        "idempotency_key": f"turn-resume:{turn_id}:{view['state_version']}",
                        "requested_at": now,
                    }
                )
        except (LookupError, ApplicationNotFoundError):
            pass

        scope = ExecutionJournalScope(
            execution_id=str(turn["execution_id"]),
            user_id=str(turn["user_id"]),
            workspace_id=(
                str(turn["project_workspace_id"])
                if turn.get("project_workspace_id")
                else None
            ),
            agent_id=str(store.main_agent_id(turn)),
            correlation_id=f"corr_{turn['execution_id']}",
        )
        journal = PostgresExecutionJournal(store._engine)
        reconciliation_ref = f"{reason}:{turn_id}:{int(now.timestamp())}"
        acknowledged = journal.acknowledge_unresolved(
            scope, reconciliation_ref=reconciliation_ref, now=now
        )
        unknown_tools: list[str] = []
        for eff in acknowledged:
            if eff.kind is ExecutionEffectKind.TOOL:
                inv_ref = str(eff.invocation_ref)
                req_ref = str(eff.request_ref)
                inv_id = (
                    inv_ref.split("tool:", 1)[-1]
                    if inv_ref.startswith("tool:")
                    else inv_ref
                )
                req_name = (
                    req_ref.split("tool:", 1)[-1]
                    if req_ref.startswith("tool:")
                    else req_ref
                )
                if inv_id in tool_by_inv:
                    t_name, t_args = tool_by_inv[inv_id]
                    unknown_tools.append(f"{t_name or req_name} ({inv_ref}) {t_args[:200]}")
                else:
                    unknown_tools.append(f"{req_name} ({inv_ref})")
        if unknown_tools:
            listed = ", ".join(unknown_tools)
            note_text = system_reminder(
                "A sessão anterior foi interrompida enquanto uma ou mais chamadas de ferramenta ficaram em "
                f"estado desconhecido (UNKNOWN_ACKED) e foram reconhecidas pelo usuário: {listed}. Antes de "
                "repetir qualquer uma dessas ações, verifique no workspace/estado atual se o efeito já ocorreu "
                "e continue a tarefa do ponto em que parou."
            )
        else:
            note_text = system_reminder(STREAM_RESUME_REMINDER)

        store.record_step(
            turn,
            kind=turn_transcript.STEP_QUEUED_INPUT,
            payload={
                "content": note_text,
                "resume_reason": reason,
                "unknown_tools": unknown_tools,
            },
        )
        with store._engine.begin() as c:
            c.execute(
                update(conversation_dispatches)
                .where(conversation_dispatches.c.turn_id == turn_id)
                .values(
                    state="pending",
                    last_error=reason,
                    queued_at=now,
                    acquired_at=None,
                    updated_at=now,
                )
            )
            c.execute(
                update(conversation_messages)
                .where(conversation_messages.c.message_id == turn["assistant_message_id"])
                .values(status="queued", updated_at=now)
            )
            c.execute(
                update(conversations)
                .where(conversations.c.conversation_id == conversation_id)
                .values(state="queued", updated_at=now)
            )
            c.execute(
                insert(conversation_events).values(
                    conversation_id=conversation_id,
                    user_id=user_id,
                    event_type="turn.resumed",
                    message_id=turn["assistant_message_id"],
                    payload={
                        "state": "queued",
                        "turn_id": turn_id,
                        "reason": reason,
                        "acknowledged_effects": [eff.invocation_ref for eff in acknowledged],
                    },
                    created_at=now,
                )
            )
    except Exception:
        with store._engine.begin() as c:
            c.execute(
                update(conversation_turns)
                .where(
                    conversation_turns.c.turn_id == turn_id,
                    conversation_turns.c.state == "queued",
                )
                .values(state="paused")
            )
        raise
    store._activity(
        turn,
        AgentActivityEventType.TURN_STARTED,
        "Retomando execução",
        {
            "state": "queued",
            "resumed": True,
            "reason": reason,
            "acknowledged_effects": [eff.invocation_ref for eff in acknowledged],
        },
    )
    return {
        "resumed": True,
        "conversation_id": conversation_id,
        "turn_id": turn_id,
        "state": "queued",
        "acknowledged_effects": [eff.invocation_ref for eff in acknowledged],
    }
