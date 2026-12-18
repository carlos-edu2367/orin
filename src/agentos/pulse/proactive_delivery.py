"""Proactive Dots-style message delivery into a Pulse's primary conversation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
import json
import logging
import re
from typing import Any
import uuid

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Connection, Engine

from agentos.conversations.sequence import (
    allocate_conversation_sequences,
    run_serialized_conversation_write,
)
from agentos.persistence.postgres.schema import conversation_messages, conversations

from .link_previews import build_safe_link_previews
from .models import VALID_PULSE_MESSAGE_KINDS, PulseInstance, ReflectionProposal

_LOGGER = logging.getLogger("agentos.pulse.proactive_delivery")
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MD_CODE_BLOCK_RE = re.compile(r"```[a-zA-Z0-9_-]*\s*([\s\S]*?)```")
_MD_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_MD_HEADING_RE = re.compile(r"(?m)^\s{0,3}#{1,6}\s+")
_MD_BLOCKQUOTE_RE = re.compile(r"(?m)^\s*>\s?")
_MD_LIST_BULLET_RE = re.compile(r"(?m)^\s*(?:[-*+]|\d+[.)])\s+")
_MD_BOLD_STAR_RE = re.compile(r"\*\*([^\n]+?)\*\*")
_MD_BOLD_UNDER_RE = re.compile(r"(?<!\w)__([^\n]+?)__(?!\w)")
_MD_ITALIC_STAR_RE = re.compile(r"(?<!\*)\*([^*\n]+?)\*(?!\*)")
_MD_ITALIC_UNDER_RE = re.compile(r"(?<!\w)_([^_\n]+?)_(?!\w)")
_MD_STRIKE_RE = re.compile(r"~~([^\n]+?)~~")
_WS_RE = re.compile(r"\s+")


def strip_markdown_preview(content: str, *, max_chars: int = 280) -> str:
    """Strip Markdown syntax into clean single-line plain text bounded to ``max_chars`` without corrupting ``snake_case``."""
    text = str(content or "")
    text = _MD_CODE_BLOCK_RE.sub(r" \1 ", text)
    text = _MD_IMAGE_RE.sub(r"\1", text)
    text = _MD_LINK_RE.sub(r"\1", text)
    text = _MD_INLINE_CODE_RE.sub(r"\1", text)
    text = _MD_HEADING_RE.sub("", text)
    text = _MD_BLOCKQUOTE_RE.sub("", text)
    text = _MD_LIST_BULLET_RE.sub("", text)
    text = _MD_BOLD_STAR_RE.sub(r"\1", text)
    text = _MD_BOLD_UNDER_RE.sub(r"\1", text)
    text = _MD_STRIKE_RE.sub(r"\1", text)
    text = _MD_ITALIC_STAR_RE.sub(r"\1", text)
    text = _MD_ITALIC_UNDER_RE.sub(r"\1", text)
    text = text.replace("`", "")
    clean = _WS_RE.sub(" ", text).strip()
    limit = max(1, int(max_chars))
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)].rstrip() + "…"


def _derive_anchor_label(
    anchor_label: str | None,
    metadata: Mapping[str, Any],
) -> str | None:
    if anchor_label is not None and str(anchor_label).strip():
        return _WS_RE.sub(" ", str(anchor_label)).strip()[:140]
    anchor = metadata.get("pulse_anchor")
    if isinstance(anchor, Mapping):
        label = _WS_RE.sub(" ", str(anchor.get("label") or "")).strip()
        if not label:
            return None
        kind = str(anchor.get("kind") or "").strip().lower()
        if kind == "objective" and not label.lower().startswith("meta "):
            return f"meta {label}"[:140]
        return label[:140]
    return None


def _utcnow(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    return now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)


def _db_dt(engine: Engine, value: datetime) -> datetime:
    ts = _utcnow(value)
    return ts.replace(tzinfo=None) if engine.dialect.name == "sqlite" else ts


def _dumps_metadata(metadata: Mapping[str, Any] | None) -> str | None:
    if not metadata:
        return None
    return json.dumps(dict(metadata), ensure_ascii=False, separators=(",", ":"))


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


def format_proactive_message_text(proposal: ReflectionProposal) -> str:
    """Resolve the natural Dots-style proactive message text for chat and notifications."""
    for candidate in (proposal.proactive_message, proposal.summary_markdown, proposal.title):
        text = str(candidate or "").strip()
        if text:
            return text[:4000]
    return ""


def _notify_user_activity(user_id: str) -> None:
    try:
        from agentos.events.signal_bus import get_activity_signal_bus

        get_activity_signal_bus().notify(f"user:{user_id}")
    except Exception:
        pass


def deliver_proactive_chat_message(
    engine: Engine,
    *,
    user_id: str,
    pulse: PulseInstance,
    content: str,
    metadata: Mapping[str, Any] | None = None,
    source_links: Sequence[Mapping[str, Any]] = (),
    local_image_attachment_id: str | None = None,
    message_kind: str = "proactive",
    anchor_label: str | None = None,
    now: datetime | None = None,
) -> dict[str, object] | None:
    """Append a standalone proactive assistant message into ``pulse.primary_conversation_id``.

    Ensures the Pulse's primary conversation exists, allocates sequence via
    ``allocate_conversation_sequences``, inserts the assistant message with ``turn_id=None``
    and serialized ``metadata_json`` (including safe zero-SSRF ``link_previews`` and
    ``proactive_actions``), updates the conversation timestamp, and wakes up SSE.
    """
    clean_content = str(content or "").strip()
    if not clean_content:
        return None
    clean_content = clean_content[:16000]

    from agentos.conversations.chat import PostgresChatStore

    chat_store = PostgresChatStore(engine)
    conv = chat_store.ensure_pulse_conversation(
        user_id,
        pulse.pulse_id,
        title=pulse.display_name,
        mode="pulse",
    )
    conversation_id = str(conv["conversation_id"])
    ts = _utcnow(now)
    db_ts = _db_dt(engine, ts)
    message_id = f"msg_{uuid.uuid4().hex[:24]}"

    enriched_metadata: dict[str, Any] = dict(metadata) if isinstance(metadata, Mapping) else {}
    if "link_previews" not in enriched_metadata:
        previews = build_safe_link_previews(
            content=clean_content,
            source_links=source_links,
            local_image_attachment_id=local_image_attachment_id,
        )
        if previews:
            enriched_metadata["link_previews"] = previews

    metadata_json = _dumps_metadata(enriched_metadata)

    def _insert_message(conn: Connection) -> int:
        next_seq = allocate_conversation_sequences(
            conn,
            conversation_id=conversation_id,
            user_id=user_id,
            count=1,
        )
        conn.execute(
            insert(conversation_messages).values(
                message_id=message_id,
                conversation_id=conversation_id,
                turn_id=None,
                user_id=user_id,
                role="assistant",
                content=clean_content,
                sequence=next_seq,
                status="completed",
                retryable=False,
                metadata_json=metadata_json,
                created_at=db_ts,
                updated_at=db_ts,
            )
        )
        conn.execute(
            update(conversations)
            .where(
                conversations.c.conversation_id == conversation_id,
                conversations.c.user_id == user_id,
            )
            .values(updated_at=db_ts)
        )
        return next_seq

    next_seq = run_serialized_conversation_write(
        engine,
        conversation_id=conversation_id,
        fn=_insert_message,
    )
    _notify_user_activity(user_id)

    clean_kind = str(message_kind or "proactive").strip().lower()
    if clean_kind not in VALID_PULSE_MESSAGE_KINDS:
        clean_kind = "proactive"
    resolved_anchor_label = _derive_anchor_label(anchor_label, enriched_metadata)
    delivered_event_payload: dict[str, Any] = {
        "pulse_id": pulse.pulse_id,
        "pulse_name": pulse.display_name,
        "conversation_id": conversation_id,
        "message_id": message_id,
        "preview": strip_markdown_preview(clean_content, max_chars=280),
        "kind": clean_kind,
        "anchor_label": resolved_anchor_label,
        "occurred_at": ts.isoformat(),
    }
    try:
        from .store import PulseStore

        PulseStore(engine).emit_event(
            user_id,
            pulse.pulse_id,
            "pulse.message.delivered",
            delivered_event_payload,
            created_at=ts,
        )
    except Exception:
        _LOGGER.debug(
            "Could not emit pulse.message.delivered for user=%s pulse=%s message=%s",
            user_id,
            pulse.pulse_id,
            message_id,
            exc_info=True,
        )

    result: dict[str, object] = {
        "conversation_id": conversation_id,
        "message_id": message_id,
        "sequence": next_seq,
        "content": clean_content,
        "created_at": ts.isoformat(),
    }
    if enriched_metadata:
        result["metadata"] = enriched_metadata
    return result


def append_pulse_user_and_assistant_messages(
    engine: Engine,
    *,
    user_id: str,
    pulse: PulseInstance,
    user_text: str,
    assistant_text: str,
    assistant_metadata: Mapping[str, Any] | None = None,
    now: datetime | None = None,
    conn: Connection | None = None,
) -> list[dict[str, object]]:
    """Atomically append deterministic user + assistant bubbles (``turn_id=None``) in the Pulse chat.

    MUST ONLY be used for deterministic inline actions — NEVER for ``send_reply`` (single producer P1-6).
    """
    clean_user = str(user_text or "").strip()[:16000]
    clean_assistant = str(assistant_text or "").strip()[:16000]
    if not clean_user and not clean_assistant:
        return []

    conversation_id = str(pulse.primary_conversation_id or "").strip()
    if not conversation_id:
        from agentos.conversations.chat import PostgresChatStore

        conv = PostgresChatStore(engine).ensure_pulse_conversation(
            user_id,
            pulse.pulse_id,
            title=pulse.display_name,
            mode="pulse",
        )
        conversation_id = str(conv["conversation_id"])

    ts = _utcnow(now)
    db_ts = _db_dt(engine, ts)
    user_msg_id = f"msg_{uuid.uuid4().hex[:24]}"
    asst_msg_id = f"msg_{uuid.uuid4().hex[:24]}"

    enriched_asst_meta: dict[str, Any] = dict(assistant_metadata) if isinstance(assistant_metadata, Mapping) else {}
    if clean_assistant and "link_previews" not in enriched_asst_meta:
        previews = build_safe_link_previews(content=clean_assistant)
        if previews:
            enriched_asst_meta["link_previews"] = previews
    asst_meta_json = _dumps_metadata(enriched_asst_meta)

    def _insert_pair(active_conn: Connection) -> list[dict[str, object]]:
        needed = (1 if clean_user else 0) + (1 if clean_assistant else 0)
        seq = allocate_conversation_sequences(
            active_conn,
            conversation_id=conversation_id,
            user_id=user_id,
            count=needed,
        )
        rows_to_insert: list[dict[str, Any]] = []
        created: list[dict[str, object]] = []
        cur_seq = seq
        if clean_user:
            rows_to_insert.append(
                {
                    "message_id": user_msg_id,
                    "conversation_id": conversation_id,
                    "turn_id": None,
                    "user_id": user_id,
                    "role": "user",
                    "content": clean_user,
                    "sequence": cur_seq,
                    "status": "completed",
                    "retryable": False,
                    "metadata_json": None,
                    "created_at": db_ts,
                    "updated_at": db_ts,
                }
            )
            created.append(
                {
                    "message_id": user_msg_id,
                    "conversation_id": conversation_id,
                    "role": "user",
                    "content": clean_user,
                    "sequence": cur_seq,
                    "status": "completed",
                    "turn_id": None,
                    "created_at": ts.isoformat(),
                }
            )
            cur_seq += 1
        if clean_assistant:
            rows_to_insert.append(
                {
                    "message_id": asst_msg_id,
                    "conversation_id": conversation_id,
                    "turn_id": None,
                    "user_id": user_id,
                    "role": "assistant",
                    "content": clean_assistant,
                    "sequence": cur_seq,
                    "status": "completed",
                    "retryable": False,
                    "metadata_json": asst_meta_json,
                    "created_at": db_ts,
                    "updated_at": db_ts,
                }
            )
            item: dict[str, object] = {
                "message_id": asst_msg_id,
                "conversation_id": conversation_id,
                "role": "assistant",
                "content": clean_assistant,
                "sequence": cur_seq,
                "status": "completed",
                "turn_id": None,
                "created_at": ts.isoformat(),
            }
            if enriched_asst_meta:
                item["metadata"] = enriched_asst_meta
            created.append(item)

        if rows_to_insert:
            active_conn.execute(insert(conversation_messages), rows_to_insert)
            active_conn.execute(
                update(conversations)
                .where(
                    conversations.c.conversation_id == conversation_id,
                    conversations.c.user_id == user_id,
                )
                .values(updated_at=db_ts)
            )
        return created

    if conn is not None:
        return _insert_pair(conn)

    created_msgs = run_serialized_conversation_write(
        engine,
        conversation_id=conversation_id,
        fn=_insert_pair,
    )
    _notify_user_activity(user_id)
    return created_msgs


def mark_message_proactive_action_resolved(
    conn: Connection,
    *,
    user_id: str,
    message_id: str,
    group_id: str,
    option_id: str,
    resolved_via: str,
    resolved_by_message_id: str | None = None,
    resolved_at: datetime | None = None,
) -> dict[str, Any] | None:
    """Update ``conversation_messages.metadata_json.proactive_actions`` within the caller's transaction."""
    row = (
        conn.execute(
            select(conversation_messages.c.metadata_json).where(
                conversation_messages.c.message_id == message_id,
                conversation_messages.c.user_id == user_id,
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    meta = _loads_metadata(row.get("metadata_json"))
    block = meta.get("proactive_actions")
    if not isinstance(block, dict):
        return None
    if str(block.get("action_group_id") or "") != group_id:
        return None

    ts = _utcnow(resolved_at)
    db_ts = ts.replace(tzinfo=None) if conn.dialect.name == "sqlite" else ts
    block["resolved_option_id"] = option_id
    block["resolved_at"] = ts.isoformat()
    block["resolved_via"] = str(resolved_via or "mobile").strip()[:24]
    if resolved_by_message_id is not None:
        block["resolved_by_message_id"] = resolved_by_message_id
    meta["proactive_actions"] = block

    conn.execute(
        update(conversation_messages)
        .where(
            conversation_messages.c.message_id == message_id,
            conversation_messages.c.user_id == user_id,
        )
        .values(
            metadata_json=_dumps_metadata(meta),
            updated_at=db_ts,
        )
    )
    return meta


__all__ = [
    "append_pulse_user_and_assistant_messages",
    "deliver_proactive_chat_message",
    "format_proactive_message_text",
    "mark_message_proactive_action_resolved",
]
