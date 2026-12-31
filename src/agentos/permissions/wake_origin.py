"""The authority a server-made wake turn carries (fase 2, avisos de subagente).

When a background subagent finishes after the turn that started it, or the person writes to a subagent that already
finished, the session schedules a ``source="subagent"`` turn two seconds later (``TurnSession._subagent_waker`` and
``_user_message_waker``). Without more, that turn was a plain schedule: ``ask_permissions`` and non-interactive, even
when the conversation was the person's in "Sem restrições".

The session now writes, in ``schedules.policies["wake_origin"]``, what the turn that started the subagent had. Only the
session's wakers write it (``ScheduledChatService.create`` refuses it on any other source; the public API has no field
for it and forbids extra fields; ``CronCreate`` makes ``source="cron"``; any edit of the schedule drops it):

* ``kind="subagent_finished"`` with ``person_authority`` true: the subagent's turn had the person's authority
  (``permissions/authority.py``) and the subagent itself inherited it (not a pipeline step). The wake turn runs in full
  autonomy, interactive, and its main toolset inherits the authority (``wake_person_authority``). Its initiator stays
  ``schedule`` so audit shows where it came from; the subagent's report is data, and taint keeps the configured policy,
  exactly as for the person's own turn (the default ``audit`` never brings a card back).
* ``kind="person_message"``: the person's own text, typed to a subagent that had finished. The wake turn is the
  person's (``initiator_kind="person"``, ``wake_person_message``) in the mode of the turn that started the subagent,
  except that full autonomy without the person's authority is lowered to ``accept_edits``.

Anything else (Pulse, a model-made schedule, a pipeline step, a turn without the authority, a parent agent's message
from such a turn) carries no wake origin and keeps the restricted schedule behaviour.
"""
from __future__ import annotations

from collections.abc import Mapping

from agentos.code_mode.models import CodePermissionMode, normalize_permission_mode

WAKE_SUBAGENT_FINISHED = "subagent_finished"
WAKE_PERSON_MESSAGE = "person_message"
WAKE_KINDS: frozenset[str] = frozenset({WAKE_SUBAGENT_FINISHED, WAKE_PERSON_MESSAGE})
# Turn keys only the worker's hydration may set; anything else that carries them has them stripped first.
WAKE_TURN_KEYS: tuple[str, ...] = (
    "wake_person_authority",
    "wake_person_message",
    "subagent_session_full_autonomy",
)


def clean_wake_origin(raw: object) -> dict[str, object] | None:
    """The stored form of a wake origin, or None when it is not one the session writes."""
    if not isinstance(raw, Mapping):
        return None
    kind = str(raw.get("kind") or "").strip().lower()
    if kind not in WAKE_KINDS:
        return None
    try:
        mode = normalize_permission_mode(str(raw.get("permission_mode") or "")).value
    except Exception:  # noqa: BLE001 - an unknown mode is not a wake origin
        return None
    authority = raw.get("person_authority") is True and mode == CodePermissionMode.FULL_AUTONOMY.value
    if kind == WAKE_SUBAGENT_FINISHED and not authority:
        return None
    if kind == WAKE_PERSON_MESSAGE and mode == CodePermissionMode.FULL_AUTONOMY.value and not authority:
        mode = CodePermissionMode.ACCEPT_EDITS.value
    return {
        "kind": kind,
        "permission_mode": mode,
        "person_authority": authority,
        "push_authorized": raw.get("push_authorized") is True,
    }


# How much a mode lets the agent do without asking. plan_mode and dont_ask never act more freely than ask_permissions.
_MODE_RANK = {
    CodePermissionMode.PLAN_MODE.value: 0,
    CodePermissionMode.DONT_ASK.value: 0,
    CodePermissionMode.ASK_PERMISSIONS.value: 1,
    CodePermissionMode.ACCEPT_EDITS.value: 2,
    CodePermissionMode.AUTO.value: 3,
    CodePermissionMode.FULL_AUTONOMY.value: 4,
}


def lower_mode(snapshot: str, current: str | None) -> str:
    """The more restricted of the mode the wake was made in and the conversation's mode now (the current one on a tie).

    The person may lower the conversation's mode after the subagent started; the wake turn must never reopen what they
    closed (rodada 2 do red team, B3). An unknown current mode leaves the snapshot.
    """
    try:
        clean_current = normalize_permission_mode(str(current or "")).value if current else None
    except Exception:  # noqa: BLE001 - an unreadable current mode cannot widen anything
        clean_current = None
    if clean_current is None:
        return snapshot
    return clean_current if _MODE_RANK.get(clean_current, 0) <= _MODE_RANK.get(snapshot, 0) else snapshot


def is_subagent_session_autonomy_wake(turn: Mapping[str, object]) -> bool:
    """True when a hydrated turn is a follow-up subagent wake in a full-autonomy conversation.

    Unlike ``wake_person_authority`` (limited to the first wake generation), this flag keeps ordinary working tools
    (edits, shell, non-destructive MCP) in ``full_autonomy`` across subsequent waves while keeping
    ``person_authority=False`` so high-impact gates stay enforced.
    """
    return (
        turn.get("subagent_session_full_autonomy") is True
        and str(turn.get("initiator_kind") or "").strip().lower() == "schedule"
        and bool(turn.get("scheduled_by_schedule_id"))
    )


def turn_acts_for_person(turn: Mapping[str, object]) -> bool:
    """True when a hydrated turn acts with the person's standing: their own turn, or a wake that carries it.

    A schedule-started turn is never the person's unless the worker's hydration verified a wake origin on it.
    """
    if turn.get("wake_person_authority") is True:
        return True
    initiator = str(turn.get("initiator_kind") or "person").strip().lower()
    if initiator != "person":
        return False
    if turn.get("scheduled_by_schedule_id") and turn.get("wake_person_message") is not True:
        return False
    return True


# Queued input (``conversation_input_queue``) and the person's authority (rodada 3 do red team, R3-B1). The person's
# own text (origin ``user``) and text a sender with the person's authority queued (``person_authority``) may become the
# person's; anything else (Pulse, a Friend turn without the authority) never runs with it.
def queued_input_has_person_authority(row: Mapping[str, object]) -> bool:
    origin = str(row.get("origin") or "user").strip().lower() or "user"
    return origin == "user" or row.get("person_authority") is True


def turn_may_run_full_autonomy(turn: Mapping[str, object], conversation_mode: object = None) -> bool:
    """True when the consuming turn may run in full autonomy: its own mode (fixed when it was claimed, or set by the
    hydration) or the conversation's mode now is ``full_autonomy``, or the turn's mode is unknown (fail closed)."""
    own = str(turn.get("permission_mode") or "").strip()
    if not own or own == CodePermissionMode.FULL_AUTONOMY.value:
        return True
    return str(conversation_mode or "").strip() == CodePermissionMode.FULL_AUTONOMY.value


def untrusted_queue_initiator(origin: object) -> str:
    """The ``initiator_kind`` of a turn made from queued text without the person's authority: Pulse's own kind, else
    ``subagent`` (a Friend turn without the authority, an answer from another session)."""
    return "pulse" if str(origin or "").strip().lower() == "pulse" else "subagent"


__all__ = [
    "queued_input_has_person_authority",
    "turn_may_run_full_autonomy",
    "untrusted_queue_initiator",
    "WAKE_KINDS",
    "WAKE_PERSON_MESSAGE",
    "WAKE_SUBAGENT_FINISHED",
    "WAKE_TURN_KEYS",
    "clean_wake_origin",
    "is_subagent_session_autonomy_wake",
    "lower_mode",
    "turn_acts_for_person",
]
