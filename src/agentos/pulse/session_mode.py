"""The permission mode of the sessions a person tells their Pulse to run.

The person sets it once per Pulse (``pulse_instances.session_permission_mode``). It applies only to work the person
asked for: a suggestion approved with a button (app or Discord), or a session the Pulse starts in its own chat while
answering the person. Work the Pulse starts by itself never uses it.

Approving a suggestion with a mode set is an order from the person, the same as typing it: the session runs as theirs
(``initiator_kind="person"``), so it shows permission cards where the mode asks and "Sem restrições" is really free. A
``pulse`` turn would refuse at once everything that asks. Without a mode set, or when the suggestion was written from
outside content, it stays a restricted ``pulse`` turn. The suggestion text is still the model's: its turn carries
``PULSE_DISPATCH_KEY_PREFIX`` so nothing reads it as typed by the person.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.engine import Engine

from agentos.persistence.postgres.schema import conversations, pulse_instances

SESSION_PERMISSION_MODES: frozenset[str] = frozenset(
    {"full_autonomy", "accept_edits", "ask_permissions", "plan_mode"}
)
# A suggestion written from outside content (a page, an e-mail) may carry instructions nobody checked: nothing freer.
_TAINTED_SESSION_MODES = frozenset({"ask_permissions", "plan_mode"})


def clean_session_permission_mode(value: object) -> str | None:
    """The stored form of a mode, or None (automatic) for an empty or unknown one."""
    text = str(value or "").strip()
    return text if text in SESSION_PERMISSION_MODES else None


def approved_session_mode(default_mode: object, *, automatic: str, tainted: bool) -> str:
    """The mode of a session the person approved: their default, else ``automatic``, capped for outside content."""
    mode = clean_session_permission_mode(default_mode)
    if mode is None:
        return automatic
    return "ask_permissions" if tainted and mode not in _TAINTED_SESSION_MODES else mode


def approved_session_is_the_persons(default_mode: object, *, tainted: bool) -> bool:
    """True when an approved suggestion runs as the person's own session: they set a mode and the text is clean."""
    return clean_session_permission_mode(default_mode) is not None and not tainted


def session_mode_for_pulse_chat(engine: Engine, user_id: str, conversation_id: str) -> str | None:
    """The default of the Pulse whose chat this is; None when it is not a Pulse chat or the default is automatic."""
    with engine.connect() as conn:
        owned = pulse_instances.c.user_id == user_id
        row = conn.execute(
            select(pulse_instances.c.session_permission_mode).where(
                owned, pulse_instances.c.primary_conversation_id == conversation_id
            )
        ).first()
        if row is None:
            chat_mode = conn.execute(
                select(conversations.c.mode).where(
                    conversations.c.conversation_id == conversation_id, conversations.c.user_id == user_id
                )
            ).scalar()
            if str(chat_mode or "") not in {"friend", "pulse"}:
                return None
            row = conn.execute(
                select(pulse_instances.c.session_permission_mode).where(owned, pulse_instances.c.is_primary.is_(True))
            ).first()
    return clean_session_permission_mode(row[0]) if row is not None else None


__all__ = [
    "SESSION_PERMISSION_MODES",
    "approved_session_is_the_persons",
    "approved_session_mode",
    "clean_session_permission_mode",
    "session_mode_for_pulse_chat",
]
