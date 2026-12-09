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
WAKE_TURN_KEYS: tuple[str, ...] = ("wake_person_authority", "wake_person_message")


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


__all__ = [
    "WAKE_KINDS",
    "WAKE_PERSON_MESSAGE",
    "WAKE_SUBAGENT_FINISHED",
    "WAKE_TURN_KEYS",
    "clean_wake_origin",
    "turn_acts_for_person",
]
