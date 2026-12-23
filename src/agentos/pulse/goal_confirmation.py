"""Typed answers ("sim", "pode confirmar") to a Pulse goal-confirmation message.

The inline button resolves the confirmation in the database, but a typed "yes" used to reach only the chat model,
which said the goal was confirmed while it stayed ``suggested``. This resolves it the same way the button does.
"""

from __future__ import annotations

from datetime import datetime
import json
import logging
import re
from typing import Any
import unicodedata

from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from agentos.persistence.postgres.schema import conversation_input_queue, conversation_messages, conversation_turns

from .models import PulseInstance

_LOGGER = logging.getLogger("agentos.pulse.goal_confirmation")

_YES_WORDS = frozenset(
    "sim ss isso claro pode podem confirmo confirma confirmar confirmado confirmada ok okay bora fechado beleza blz "
    "certeza confirme yes yep yeah sure confirm confirmed".split()
)
# Words that may surround a yes without changing what it answers.
_FILLER_WORDS = frozenset(
    "s y a as o os e por favor pf pfv essa essas esse isso ai la com meta metas todas tudo todos uma "
    "passar acompanhar acompanha acompanhe acompanhando seguir ser please the it them all goal goals track tracking "
    "start go ahead and that".split()
)
_MAX_REPLY_WORDS = 10


def is_plain_confirmation(text: str | None) -> bool:
    """True only when the whole reply is a yes; "sim, mas mude o prazo" or "sim, e publique" is left to the model."""
    raw = str(text or "").strip()
    if not raw or "?" in raw:
        return False
    ascii_text = "".join(
        ch for ch in unicodedata.normalize("NFKD", raw.lower()) if not unicodedata.combining(ch)
    )
    words = re.findall(r"[a-z0-9]+", ascii_text)
    if not words or len(words) > _MAX_REPLY_WORDS:
        return False
    return any(w in _YES_WORDS for w in words) and all(w in _YES_WORDS or w in _FILLER_WORDS for w in words)


def _pending_confirmation(metadata_json: Any) -> tuple[str, str] | None:
    """(group_id, option_id) of an unanswered goal confirmation carried by a message, or None."""
    try:
        meta = json.loads(metadata_json) if isinstance(metadata_json, str) else metadata_json
    except ValueError:
        return None
    block = meta.get("proactive_actions") if isinstance(meta, dict) else None
    if not isinstance(block, dict) or block.get("resolved_option_id"):
        return None
    group_id = str(block.get("action_group_id") or "").strip()
    for option in block.get("options") or []:
        if isinstance(option, dict) and option.get("action_type") == "confirm_objectives":
            option_id = str(option.get("id") or "").strip()
            return (group_id, option_id) if group_id and option_id else None
    return None


def _queued_reply_is_ambiguous(engine: Engine, user_id: str, conversation_id: str, asked_at: datetime) -> bool:
    """True when the running turn has its own question open, or more than this reply was queued since ``asked_at``."""
    with engine.connect() as conn:
        waiting = conn.execute(
            select(conversation_turns.c.turn_id)
            .where(
                conversation_turns.c.user_id == user_id,
                conversation_turns.c.conversation_id == conversation_id,
                conversation_turns.c.state == "waiting_user",
            )
            .limit(1)
        ).first()
        queued = conn.execute(
            select(func.count())
            .select_from(conversation_input_queue)
            .where(
                conversation_input_queue.c.user_id == user_id,
                conversation_input_queue.c.conversation_id == conversation_id,
                conversation_input_queue.c.created_at >= asked_at,
            )
        ).scalar_one()
    return waiting is not None or int(queued) > 1


def confirm_goals_from_reply(
    engine: Engine,
    *,
    user_id: str,
    pulse: PulseInstance,
    conversation_id: str,
    text: str,
    turn_id: str | None = None,
    now: datetime | None = None,
) -> bool:
    """Activate the goals of the confirmation this reply answers. Returns True when something was confirmed.

    Only the message right before the reply counts: after anything else, a "yes" may be answering something else.
    Without ``turn_id`` the reply was queued while a turn runs, so the queue and a question of that turn count too.
    """
    if str(pulse.primary_conversation_id or "") != conversation_id or not is_plain_confirmation(text):
        return False
    scope = (
        conversation_messages.c.user_id == user_id,
        conversation_messages.c.conversation_id == conversation_id,
    )
    with engine.connect() as conn:
        reply = None
        if turn_id:
            reply = conn.execute(
                select(conversation_messages.c.message_id, conversation_messages.c.sequence)
                .where(*scope, conversation_messages.c.turn_id == turn_id, conversation_messages.c.role == "user")
                .order_by(conversation_messages.c.sequence.asc())
                .limit(1)
            ).first()
        previous_stmt = select(
            conversation_messages.c.message_id,
            conversation_messages.c.role,
            conversation_messages.c.metadata_json,
            conversation_messages.c.created_at,
        ).where(*scope)
        if reply is not None:
            previous_stmt = previous_stmt.where(conversation_messages.c.sequence < reply.sequence)
        previous = conn.execute(previous_stmt.order_by(conversation_messages.c.sequence.desc()).limit(1)).first()
    if previous is None or previous.role != "assistant":
        return False
    pending = _pending_confirmation(previous.metadata_json)
    if pending is None:
        return False
    if reply is None and _queued_reply_is_ambiguous(engine, user_id, conversation_id, previous.created_at):
        return False

    from .action_resolver import PulseActionConflictError, PulseActionResolver
    from .store import PulseNotFoundError

    try:
        PulseActionResolver(engine).resolve_action(
            user_id,
            pulse.pulse_id,
            message_id=str(previous.message_id),
            group_id=pending[0],
            option_id=pending[1],
            resolved_via="chat",
            now=now,
            append_chat_bubbles=False,
            resolved_by_message_id=str(reply.message_id) if reply is not None else None,
        )
    except (PulseActionConflictError, PulseNotFoundError):
        # The button won the race, or the goals were already confirmed or removed elsewhere.
        _LOGGER.info("Goal confirmation %s had nothing left to confirm", pending[0])
        return False
    return True


__all__ = ["confirm_goals_from_reply", "is_plain_confirmation"]
