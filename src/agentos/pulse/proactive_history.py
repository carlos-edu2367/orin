"""What a Pulse already told the person, so its next proactive message continues the chat instead of restarting it."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import logging
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Connection, Engine

from agentos.conversations.internal_messages import (
    AGENT_DISPATCH_KEY_PREFIXES,
    INTERNAL_INITIATOR_KINDS,
    is_internal_system_user_message,
)
from agentos.permissions.taint import frame_untrusted_content
from agentos.persistence.postgres.schema import conversation_messages, conversation_turns, pulse_initiatives
from agentos.redaction import redact_text

from .dossier import _normalize_search_haystack
from .models import PulseInstance
from .proactive_delivery import _db_dt, _loads_metadata, _utcnow

_LOGGER = logging.getLogger("agentos.pulse.proactive_history")

HISTORY_DAYS = 30
MAX_SCANNED_MESSAGES = 200
MAX_TEXT_CHARS = 700
MAX_REPLY_CHARS = 300
# Shared words a past message needs before it counts as being about the same subject.
MIN_SHARED_WORDS = 2

_APP_LINK_RE = re.compile(r"\[[^\[\]]{0,200}\]\((/[^()\s]{0,300})\)")
_CHAT_ID_RE = re.compile(r"^/chats/([^/?#]+)")
_WS_RE = re.compile(r"\s+")
# Turns stored as started by the person whose text was written by a button or by an agent.
_NOT_TYPED_KEY_PREFIXES = ("pulse-action:", *AGENT_DISPATCH_KEY_PREFIXES)
_COMMON_WORDS = frozenset(
    "para como mais esse essa este esta isso voce quer quero sobre hoje ontem amanha todos todas cada fazer seja pelo "
    "pela pelos pelas quando onde qual quais ainda agora aqui nada tudo acabei tarefa tarefas resultado conversa abrir "
    "orin pulse meta metas with that this from your have what when will want about task tasks result open chat goal "
    "conversation today still some there been "
    # Words of schedule prompts: they say how the work runs, not what it is about.
    "executar execute diaria diario daily semanal weekly rotina routine sessao sessoes session projeto project modelo "
    "model agendada agendado scheduled full autonomy autonomia".split()
)


@dataclass(frozen=True, slots=True)
class SentProactiveMessage:
    sent_at: datetime
    text: str
    subject: str = ""
    ref_ids: frozenset[str] = frozenset()
    # True unless the text is known to come from the Pulse's own reflection over clean input.
    untrusted: bool = True
    user_reply: str = ""


@dataclass(frozen=True, slots=True)
class PulseChatRow:
    message_id: str
    role: str
    content: str
    # False for a reply inside a turn, True for a message the Pulse sent on its own.
    standalone: bool
    # True only for what the person typed; wakeups, scheduled prompts and buttons are also stored as ``user`` rows.
    from_person: bool
    metadata: dict[str, Any]
    created_at: datetime


def read_pulse_chat(
    conn: Connection,
    pulse: PulseInstance,
    *,
    limit: int,
    since: datetime | None = None,
) -> list[PulseChatRow]:
    """Latest rows of the Pulse chat, oldest first."""
    if not pulse.primary_conversation_id:
        return []
    stmt = (
        select(
            conversation_messages.c.message_id,
            conversation_messages.c.role,
            conversation_messages.c.content,
            conversation_messages.c.turn_id,
            conversation_messages.c.metadata_json,
            conversation_messages.c.created_at,
            conversation_turns.c.initiator_kind,
            conversation_turns.c.scheduled_by_schedule_id,
            conversation_turns.c.idempotency_key,
        )
        .select_from(
            conversation_messages.outerjoin(
                conversation_turns,
                (conversation_turns.c.turn_id == conversation_messages.c.turn_id)
                & (conversation_turns.c.user_id == conversation_messages.c.user_id),
            )
        )
        .where(
            conversation_messages.c.user_id == pulse.user_id,
            conversation_messages.c.conversation_id == pulse.primary_conversation_id,
        )
        .order_by(conversation_messages.c.sequence.desc())
        .limit(limit)
    )
    if since is not None:
        stmt = stmt.where(conversation_messages.c.created_at >= since)
    rows = conn.execute(stmt).mappings().all()
    return [
        PulseChatRow(
            message_id=str(row["message_id"]),
            role=str(row["role"]),
            content=str(row["content"] or ""),
            standalone=not row["turn_id"],
            from_person=(
                row["role"] == "user"
                and not row["scheduled_by_schedule_id"]
                and str(row["initiator_kind"] or "person") not in INTERNAL_INITIATOR_KINDS
                and not str(row["idempotency_key"] or "").startswith(_NOT_TYPED_KEY_PREFIXES)
                and not is_internal_system_user_message("user", row["content"])
            ),
            metadata=_loads_metadata(row["metadata_json"]),
            created_at=_utcnow(row["created_at"]),
        )
        for row in reversed(rows)
    ]


def _one_line(text: Any, max_chars: int) -> str:
    clean = _WS_RE.sub(" ", redact_text(str(text or ""))).strip()
    return clean if len(clean) <= max_chars else clean[: max_chars - 1].rstrip() + "…"


def _initiative_ids(meta: dict[str, Any]) -> list[str]:
    raw = [meta.get("source_initiative_id"), *(meta.get("source_initiative_ids") or [])]
    return [str(value).strip() for value in raw if value and str(value).strip()]


def _button_answer(meta: dict[str, Any]) -> tuple[str, str]:
    """(label of the button the person pressed, id of the chat bubble that press added)."""
    block = meta.get("proactive_actions")
    if not isinstance(block, dict) or not block.get("resolved_option_id"):
        return "", ""
    label = next(
        (
            str(option.get("label") or "")
            for option in block.get("options") or []
            if isinstance(option, dict) and option.get("id") == block["resolved_option_id"]
        ),
        "",
    )
    return label or "(answered with a button)", str(block.get("resolved_by_message_id") or "")


def load_proactive_history(
    engine: Engine,
    pulse: PulseInstance,
    *,
    now: datetime | None = None,
) -> list[SentProactiveMessage]:
    """Proactive messages in the Pulse chat, oldest first, each with what the person answered."""
    cutoff = _db_dt(engine, _utcnow(now) - timedelta(days=HISTORY_DAYS))
    try:
        with engine.connect() as conn:
            rows = read_pulse_chat(conn, pulse, limit=MAX_SCANNED_MESSAGES, since=cutoff)
            wanted = {iid for row in rows for iid in _initiative_ids(row.metadata)}
            initiatives = (
                {
                    str(row["initiative_id"]): row
                    for row in conn.execute(
                        select(
                            pulse_initiatives.c.initiative_id,
                            pulse_initiatives.c.title,
                            pulse_initiatives.c.objective_id,
                            pulse_initiatives.c.tainted,
                        ).where(
                            pulse_initiatives.c.user_id == pulse.user_id,
                            pulse_initiatives.c.initiative_id.in_(sorted(wanted)),
                        )
                    ).mappings()
                }
                if wanted
                else {}
            )
    except Exception:
        _LOGGER.warning("Could not load the proactive history of pulse=%s", pulse.pulse_id, exc_info=True)
        return []

    button_bubbles = {bubble for row in rows if (bubble := _button_answer(row.metadata)[1])}
    history: list[SentProactiveMessage] = []
    waiting_reply = False
    for row in rows:
        meta = row.metadata
        if row.role == "user":
            if waiting_reply and row.from_person and row.content.strip() and row.message_id not in button_bubbles:
                history[-1] = replace(history[-1], user_reply=_one_line(row.content, MAX_REPLY_CHARS))
                waiting_reply = False
            continue
        initiative_ids = _initiative_ids(meta)
        anchor = meta.get("pulse_anchor") if isinstance(meta.get("pulse_anchor"), dict) else {}
        checked_objective = str(meta.get("objective_id") or "").strip()  # The result of an objective check.
        if not row.standalone or not (initiative_ids or anchor or checked_objective):
            continue
        known = [initiatives[iid] for iid in initiative_ids if iid in initiatives]
        is_task = str(anchor.get("kind") or "").strip().lower() == "task"
        trusted = (
            bool(known)
            and len(known) == len(initiative_ids)
            and not any(bool(item["tainted"]) for item in known)
            and not (is_task or checked_objective or meta.get("tainted") or meta.get("task_report"))
        )
        # A task is named by the person's own request. Other names may have been written from outside content.
        subject = (anchor.get("label") or (known[0]["title"] if known else "")) if (trusted or is_task) else ""
        answer, _bubble = _button_answer(meta)
        refs = {
            *initiative_ids,
            checked_objective,
            str(anchor.get("id") or "").strip(),
            *(str(item["objective_id"] or "").strip() for item in known),
            *(match.group(1) for link in _APP_LINK_RE.findall(row.content) if (match := _CHAT_ID_RE.match(link))),
        }
        history.append(
            SentProactiveMessage(
                sent_at=row.created_at,
                text=_one_line(_APP_LINK_RE.sub("", row.content), MAX_TEXT_CHARS),
                subject=_one_line(subject, 120),
                ref_ids=frozenset(ref for ref in refs if ref),
                untrusted=not trusted,
                # The label of a button was written together with the message, so it is as trusted as the message.
                user_reply=_one_line(answer if trusted or not answer else "(answered with a button)", MAX_REPLY_CHARS),
            )
        )
        waiting_reply = not answer
    return history


def _topic_words(text: str) -> set[str]:
    return {word for word in _normalize_search_haystack(text).split() if len(word) >= 4 and word not in _COMMON_WORDS}


def select_related_messages(
    history: Sequence[SentProactiveMessage],
    *,
    ref_ids: Collection[str] = (),
    topic_text: str = "",
    limit: int = 6,
    fill_with_recent: bool = False,
) -> list[SentProactiveMessage]:
    """Past messages about the same task, goal or subject, oldest first.

    With ``fill_with_recent`` the free slots take the latest messages about anything else.
    """
    wanted_ids = {str(ref).strip() for ref in ref_ids if str(ref or "").strip()}
    topic = _topic_words(topic_text)
    needed = min(MIN_SHARED_WORDS, len(topic))
    ranked: list[tuple[int, int, int]] = []
    for index, message in enumerate(history):
        same_ref = int(bool(wanted_ids & message.ref_ids))
        shared = len(topic & _topic_words(f"{message.subject} {message.text}")) if topic else 0
        if same_ref or (needed and shared >= needed):
            ranked.append((same_ref, shared, index))
        elif fill_with_recent:
            ranked.append((0, 0, index))
    chosen = sorted(ranked, reverse=True)[: max(0, limit)]
    return [history[index] for index in sorted(index for _ref, _shared, index in chosen)]


def render_sent_messages(
    messages: Sequence[SentProactiveMessage],
    *,
    include_untrusted_text: bool,
) -> list[str]:
    """Prompt lines for past messages.

    Text that may come from outside is only written out when the caller's own output is already treated as tainted.
    Otherwise it could reach a proposal the Pulse is allowed to run alone.
    """
    lines: list[str] = []
    for message in messages:
        subject = message.subject.replace("`", "'") or "-"
        lines.append(f"- {message.sent_at:%Y-%m-%d %H:%M} UTC, about `{subject}`")
        if include_untrusted_text or not message.untrusted:
            lines.append(frame_untrusted_content(message.text, source_label="your past message", tag_prefix="pulse-memory"))
        lines.append(f"  Next thing the user wrote: {message.user_reply or '(no reply yet)'}")
    return lines


__all__ = [
    "PulseChatRow",
    "SentProactiveMessage",
    "load_proactive_history",
    "read_pulse_chat",
    "render_sent_messages",
    "select_related_messages",
]
