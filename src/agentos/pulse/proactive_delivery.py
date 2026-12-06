"""Proactive Dots-style message delivery into a Pulse's primary conversation."""

from __future__ import annotations

from datetime import UTC, datetime
import uuid

from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import Engine

from agentos.persistence.postgres.schema import conversation_messages, conversations

from .models import PulseInstance, ReflectionProposal


def _utcnow(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    return now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)


def format_proactive_message_text(proposal: ReflectionProposal) -> str:
    """Resolve the natural Dots-style proactive message text for chat and notifications."""
    for candidate in (proposal.proactive_message, proposal.summary_markdown, proposal.title):
        text = str(candidate or "").strip()
        if text:
            return text[:4000]
    return ""


def deliver_proactive_chat_message(
    engine: Engine,
    *,
    user_id: str,
    pulse: PulseInstance,
    content: str,
    now: datetime | None = None,
) -> dict[str, object] | None:
    """Append a standalone proactive assistant message into ``pulse.primary_conversation_id``.

    Ensures the Pulse's primary conversation exists, inserts the assistant message with
    ``turn_id=None`` (so it never self-triggers ``ConversationsCollector``), updates the
    conversation timestamp, and wakes up the user's SSE activity bus.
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
    db_ts = ts.replace(tzinfo=None) if engine.dialect.name == "sqlite" else ts
    message_id = f"msg_{uuid.uuid4().hex[:24]}"

    with engine.begin() as conn:
        max_seq = conn.execute(
            select(func.max(conversation_messages.c.sequence)).where(
                conversation_messages.c.conversation_id == conversation_id,
                conversation_messages.c.user_id == user_id,
            )
        ).scalar()
        next_seq = int(max_seq or 0) + 1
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

    try:
        from agentos.events.signal_bus import get_activity_signal_bus

        get_activity_signal_bus().notify(f"user:{user_id}")
    except Exception:
        pass

    return {
        "conversation_id": conversation_id,
        "message_id": message_id,
        "sequence": next_seq,
        "content": clean_content,
        "created_at": ts.isoformat(),
    }


__all__ = [
    "deliver_proactive_chat_message",
    "format_proactive_message_text",
]
