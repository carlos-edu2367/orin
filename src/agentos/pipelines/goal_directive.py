"""The words the /goal says to the agent: the start directive (context) and every continuation (an internal message).

The start directive rides as turn context, never as a message of the person: the first message of the goal is the
objective, nothing else. A continuation is a user-role message the chat marks as internal (it starts with
``[System · Goal]`` / ``[Sistema · Goal]``, see ``conversations/internal_messages.py``), so the UI draws it as a
system chip and the person never sees a bubble they did not write. Both carry the same rules (decision D4, plan 5.6):
the objective intact, work until done, do not stop to ask, do not shrink the goal, audit the conclusion against
evidence, finish with ``UpdateGoal(complete)`` and a checklist. Text lives in ``i18n/messages.py``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final, Literal

from agentos.i18n.language import normalize_ui_locale
from agentos.i18n.messages import translate

Note = Literal["no_tools", "retry", "resume", "recovered"]

CONTINUATION_PREFIXES: Final = ("[system · goal]", "[sistema · goal]")
# A long objective is quoted whole only up to this size in the directive and in each continuation; above it they carry its
# beginning and point to the full text (the first message, or its prompt file, and GetGoal), so a continuation stays well
# under the 16,000-character message bound however long the objective is.
INLINE_OBJECTIVE_CHARS: Final = 6_000
OBJECTIVE_EXCERPT_CHARS: Final = 4_000
# The first message of a goal started inside a conversation carries the objective whole up to this size (one message holds
# at most 16,000 characters); above it, its beginning and a pointer to GetGoal.
FIRST_MESSAGE_OBJECTIVE_CHARS: Final = 15_000
FIRST_MESSAGE_EXCERPT_CHARS: Final = 14_000
_NATIVE_LANGUAGES: Final = frozenset({"auto", "", "en", "pt", "pt-br", "pt_br", "english", "portuguese", "português"})


def is_goal_continuation(text: object) -> bool:
    """True for the internal message a continuation (or a nudge) sends; the person's own text never starts like this."""
    return str(text or "").lstrip().lower().startswith(CONTINUATION_PREFIXES)


def locale_for(turn: Mapping[str, Any] | None, *, ui_locale: str, preferred_language: str = "auto") -> str:
    """The catalog language (``en`` or ``pt-BR``): the turn's effective response language, else the person's preference."""
    chosen = str((turn or {}).get("effective_response_language") or "").strip()
    if chosen.lower() in {"", "auto"}:
        chosen = preferred_language if str(preferred_language or "auto").lower() != "auto" else ""
    return normalize_ui_locale(chosen) if chosen else normalize_ui_locale(ui_locale)


def language_line(turn: Mapping[str, Any] | None, *, locale: str, preferred_language: str = "auto") -> str:
    """For a language the catalog does not carry (Spanish, French...), one sentence that asks for it; empty otherwise."""
    chosen = str((turn or {}).get("effective_response_language") or "").strip()
    if chosen.lower() in {"", "auto"}:
        chosen = str(preferred_language or "").strip()
    if chosen.lower() in _NATIVE_LANGUAGES or len(chosen) > 32:
        return ""
    return translate("goal.directive.language", locale=locale, language=chosen)


def format_elapsed(seconds: float, *, locale: str) -> str:
    total = max(0, int(seconds))
    days, rest = divmod(total, 86_400)
    hours, rest = divmod(rest, 3_600)
    minutes = rest // 60
    if days:
        return translate("goal.elapsed.d", locale=locale, days=days, hours=hours)
    if hours:
        return translate("goal.elapsed.hm", locale=locale, hours=hours, minutes=minutes)
    return translate("goal.elapsed.m", locale=locale, minutes=minutes)


def objective_for_directive(objective: str, *, locale: str) -> str:
    """The objective as the directive and the continuations quote it: whole when short, else its beginning and a pointer."""
    text = str(objective or "").strip()
    if len(text) <= INLINE_OBJECTIVE_CHARS:
        return text
    return translate("goal.directive.objective_long", locale=locale, excerpt=text[:OBJECTIVE_EXCERPT_CHARS].rstrip(), chars=len(text))


def first_message_for(objective: str, *, locale: str) -> str:
    """The first message of a goal: the objective itself, or (above one message's size) its beginning and a pointer to GetGoal."""
    text = str(objective or "").strip()
    if len(text) <= FIRST_MESSAGE_OBJECTIVE_CHARS:
        return text
    return translate("goal.first_message.long", locale=locale, excerpt=text[:FIRST_MESSAGE_EXCERPT_CHARS].rstrip(), chars=len(text))


def start_directive(*, locale: str, objective: str, language: str = "") -> str:
    """The rules of the goal as turn context: the first turn, and every turn the person talks in while the goal runs."""
    return translate(
        "goal.directive.start", locale=locale, objective=objective_for_directive(objective, locale=locale), language=language,
    )


def continuation_message(
    *,
    locale: str,
    objective: str,
    index: int,
    elapsed_seconds: float,
    note: Note | None = None,
    error_code: str = "",
    language: str = "",
) -> str:
    """The next message of the goal: the objective intact, the audit, the count and the time, plus one note if it applies."""
    note_text = translate(f"goal.directive.note.{note}", locale=locale, code=error_code or "?") if note else ""
    return translate(
        "goal.directive.continue", locale=locale, objective=objective_for_directive(objective, locale=locale), index=index,
        elapsed=format_elapsed(elapsed_seconds, locale=locale), note=note_text, language=language,
    )


def nudge_message(*, locale: str, minutes: int, language: str = "") -> str:
    """What the idle watch injects into a live goal turn that has been still for ``minutes``."""
    return translate("goal.directive.nudge", locale=locale, minutes=minutes, language=language)


__all__ = [
    "CONTINUATION_PREFIXES",
    "FIRST_MESSAGE_OBJECTIVE_CHARS",
    "INLINE_OBJECTIVE_CHARS",
    "continuation_message",
    "first_message_for",
    "format_elapsed",
    "objective_for_directive",
    "is_goal_continuation",
    "language_line",
    "locale_for",
    "nudge_message",
    "start_directive",
]
