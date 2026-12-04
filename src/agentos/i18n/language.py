"""Universal language policy, locale normalization, and STT code resolution.

Strictly separates two independent axes:
1. ``ui_locale`` (``"en"`` canonical + ``"pt-BR"``): backend system chrome / errors / Discord labels.
2. ``effective_response_language`` (any human language or BCP-47 tag, or ``"auto"``): LLM & voice output.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Literal

UiLocale = Literal["en", "pt-BR"]

SUPPORTED_UI_LOCALES: tuple[UiLocale, ...] = ("en", "pt-BR")
DEFAULT_UI_LOCALE: UiLocale = "en"
DEFAULT_RESPONSE_LANGUAGE = "auto"
MAX_RESPONSE_LANGUAGE_CHARS = 32

_XML_TAG_RE = re.compile(r"<[^>]*>")
_WHITESPACE_RE = re.compile(r"\s+")
_BCP47_PRIMARY_RE = re.compile(r"^([a-zA-Z]{2})(?:[-_][a-zA-Z0-9]+)*$")

_LANGUAGE_NAME_TO_ISO639_1: dict[str, str] = {
    "english": "en",
    "ingles": "en",
    "portuguese": "pt",
    "portugues": "pt",
    "brazilian portuguese": "pt",
    "portugues brasileiro": "pt",
    "portugues do brasil": "pt",
    "spanish": "es",
    "espanol": "es",
    "espanhol": "es",
    "castilian": "es",
    "castellano": "es",
    "japanese": "ja",
    "japones": "ja",
    "nihongo": "ja",
    "日本語": "ja",
    "french": "fr",
    "frances": "fr",
    "francais": "fr",
    "german": "de",
    "alemao": "de",
    "deutsch": "de",
    "italian": "it",
    "italiano": "it",
    "korean": "ko",
    "coreano": "ko",
    "한국어": "ko",
    "chinese": "zh",
    "chines": "zh",
    "mandarin": "zh",
    "mandarim": "zh",
    "中文": "zh",
    "简体中文": "zh",
    "繁體中文": "zh",
    "arabic": "ar",
    "arabe": "ar",
    "العربية": "ar",
    "hindi": "hi",
    "हिन्दी": "hi",
    "russian": "ru",
    "russo": "ru",
    "русский": "ru",
    "dutch": "nl",
    "holandes": "nl",
    "nederlands": "nl",
    "polish": "pl",
    "polones": "pl",
    "polski": "pl",
    "turkish": "tr",
    "turco": "tr",
    "turkce": "tr",
    "swedish": "sv",
    "sueco": "sv",
    "svenska": "sv",
    "ukrainian": "uk",
    "ucraniano": "uk",
    "українська": "uk",
    "vietnamese": "vi",
    "vietnamita": "vi",
    "tieng viet": "vi",
    "thai": "th",
    "tailandes": "th",
    "ไทย": "th",
    "indonesian": "id",
    "indonesio": "id",
    "bahasa indonesia": "id",
    "hebrew": "he",
    "hebraico": "he",
    "עברית": "he",
    "greek": "el",
    "grego": "el",
    "ελληνικά": "el",
    "czech": "cs",
    "tcheco": "cs",
    "cestina": "cs",
    "romanian": "ro",
    "romeno": "ro",
    "romana": "ro",
    "hungarian": "hu",
    "hungaro": "hu",
    "magyar": "hu",
    "finnish": "fi",
    "finlandes": "fi",
    "suomi": "fi",
    "norwegian": "no",
    "noruegues": "no",
    "norsk": "no",
    "danish": "da",
    "dinamarques": "da",
    "dansk": "da",
}

_CHANNEL_RULES: dict[str, str] = {
    "chat": "Keep tone natural and idiomatic in the target language.",
    "code": (
        "Write explanations, plans, and summaries in the target language, while keeping code identifiers, "
        "file paths, CLI commands, and exact error messages unchanged."
    ),
    "pulse": "Write proactive updates, summaries, objective titles, and explanations in the target language.",
    "voice": (
        "Write for natural spoken delivery in the target language. Avoid raw markdown symbols, code fences, "
        "or long URLs unless explicitly requested."
    ),
    "reflection": "Write all synthesized notes, persona updates, and proactive digests in the target language.",
    "goal": "Write all goal evaluation justifications and progress summaries in the target language.",
    "discord": "Keep replies concise and readable for Discord in the target language.",
}


def normalize_ui_locale(value: str | None) -> UiLocale:
    """Normalize a UI locale strictly to ``'en'`` or ``'pt-BR'``."""
    raw = str(value or "").strip().lower().replace("_", "-")
    if raw == "pt" or raw.startswith("pt-"):
        return "pt-BR"
    return "en"


def normalize_response_language(value: str | None) -> str:
    """Sanitize a free-form human language or BCP-47 tag (``<= 32`` chars).

    Removes newlines, control characters, XML/HTML angle tags, and collapses
    whitespace to protect ``<LanguagePolicy>`` against prompt injection.
    """
    if value is None:
        return DEFAULT_RESPONSE_LANGUAGE
    raw = str(value)
    # Strip complete angle-bracket tags first, then any leftover `<` / `>`.
    cleaned = _XML_TAG_RE.sub(" ", raw).replace("<", " ").replace(">", " ")
    # Replace ASCII whitespace controls with space and strip all other control characters.
    chars: list[str] = []
    for ch in cleaned:
        if ch in ("\r", "\n", "\t"):
            chars.append(" ")
        elif unicodedata.category(ch).startswith("C"):
            continue
        else:
            chars.append(ch)
    collapsed = _WHITESPACE_RE.sub(" ", "".join(chars)).strip()
    collapsed = collapsed[:MAX_RESPONSE_LANGUAGE_CHARS].strip()
    if not collapsed:
        return DEFAULT_RESPONSE_LANGUAGE
    if collapsed.lower() == "auto":
        return DEFAULT_RESPONSE_LANGUAGE
    return collapsed


def resolve_effective_response_language(
    *,
    pulse_language: str | None = None,
    user_preferred_language: str | None = None,
    message_language_hint: str | None = None,
    background: bool = False,
) -> tuple[str, bool]:
    """Resolve ``(effective_language, auto_match)`` using the Pulse -> User -> Auto hierarchy."""
    if pulse_language is not None:
        norm_pulse = normalize_response_language(pulse_language)
        if norm_pulse != DEFAULT_RESPONSE_LANGUAGE:
            return norm_pulse, False

    if user_preferred_language is not None:
        norm_user = normalize_response_language(user_preferred_language)
        if norm_user != DEFAULT_RESPONSE_LANGUAGE:
            return norm_user, False

    hint = (
        normalize_response_language(message_language_hint)
        if message_language_hint is not None
        else DEFAULT_RESPONSE_LANGUAGE
    )
    if background:
        return (hint if hint != DEFAULT_RESPONSE_LANGUAGE else "en"), False
    return (hint if hint != DEFAULT_RESPONSE_LANGUAGE else DEFAULT_RESPONSE_LANGUAGE), True


def build_language_policy_block(
    effective_language: str,
    *,
    auto_match: bool = False,
    channel: str = "chat",
) -> str:
    """Build a deterministic, injection-safe ``<LanguagePolicy>`` prompt block in neutral English."""
    lang = normalize_response_language(effective_language)
    channel_key = str(channel or "chat").strip().lower()
    channel_rule = _CHANNEL_RULES.get(channel_key, _CHANNEL_RULES["chat"])

    if auto_match or lang == DEFAULT_RESPONSE_LANGUAGE:
        if lang != DEFAULT_RESPONSE_LANGUAGE:
            primary_rule = (
                f"Respond in the same language as the user's most recent message (detected hint: {lang}). "
                "Switch immediately if the user writes or speaks in another language."
            )
        else:
            primary_rule = (
                "Respond in the same language as the user's most recent message. "
                "Switch immediately if the user writes or speaks in another language."
            )
    else:
        primary_rule = (
            f"Respond in {lang}, regardless of the language of internal system prompts or tool outputs, "
            "unless the user explicitly asks for another language or a translation in that turn."
        )

    return (
        "<LanguagePolicy>\n"
        f"- Channel: {channel_key}\n"
        f"- {primary_rule}\n"
        f"- {channel_rule}\n"
        "</LanguagePolicy>"
    )


def _strip_accents(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def resolve_stt_language_code(
    effective_language: str,
    *,
    auto_match: bool = False,
) -> str | None:
    """Return an ISO-639-1 code for explicit STT hinting, or ``None`` for multilingual auto-detection."""
    if auto_match:
        return None
    lang = normalize_response_language(effective_language)
    if lang == DEFAULT_RESPONSE_LANGUAGE:
        return None

    lowered = lang.lower()
    if lowered in _LANGUAGE_NAME_TO_ISO639_1:
        return _LANGUAGE_NAME_TO_ISO639_1[lowered]

    ascii_fold = _strip_accents(lowered)
    if ascii_fold in _LANGUAGE_NAME_TO_ISO639_1:
        return _LANGUAGE_NAME_TO_ISO639_1[ascii_fold]

    match = _BCP47_PRIMARY_RE.fullmatch(lang)
    if match:
        return match.group(1).lower()

    return None


__all__ = [
    "DEFAULT_RESPONSE_LANGUAGE",
    "DEFAULT_UI_LOCALE",
    "MAX_RESPONSE_LANGUAGE_CHARS",
    "SUPPORTED_UI_LOCALES",
    "UiLocale",
    "build_language_policy_block",
    "normalize_response_language",
    "normalize_ui_locale",
    "resolve_effective_response_language",
    "resolve_stt_language_code",
]
