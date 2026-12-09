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


def start_directive(*, locale: str, objective: str, language: str = "") -> str:
    """The rules of the goal as turn context: the first turn, and every turn the person talks in while the goal runs."""
    return translate("goal.directive.start", locale=locale, objective=objective, language=language)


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
        "goal.directive.continue", locale=locale, objective=objective, index=index,
        elapsed=format_elapsed(elapsed_seconds, locale=locale), note=note_text, language=language,
    )


def nudge_message(*, locale: str, minutes: int, language: str = "") -> str:
    """What the idle watch injects into a live goal turn that has been still for ``minutes``."""
    return translate("goal.directive.nudge", locale=locale, minutes=minutes, language=language)


__all__ = [
    "CONTINUATION_PREFIXES",
    "continuation_message",
    "format_elapsed",
    "is_goal_continuation",
    "language_line",
    "locale_for",
    "nudge_message",
    "start_directive",
]
