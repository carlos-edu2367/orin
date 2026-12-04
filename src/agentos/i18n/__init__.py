"""Universal language policy, preference persistence, and backend translation catalog."""

from __future__ import annotations

from .language import (
    DEFAULT_RESPONSE_LANGUAGE,
    DEFAULT_UI_LOCALE,
    MAX_RESPONSE_LANGUAGE_CHARS,
    SUPPORTED_UI_LOCALES,
    UiLocale,
    build_language_policy_block,
    normalize_response_language,
    normalize_ui_locale,
    resolve_effective_response_language,
    resolve_stt_language_code,
)
from .messages import CATALOG, translate
from .store import (
    UserLanguagePrefs,
    UserLanguageStore,
    upsert_language_preferences_in_connection,
)

__all__ = [
    "CATALOG",
    "DEFAULT_RESPONSE_LANGUAGE",
    "DEFAULT_UI_LOCALE",
    "MAX_RESPONSE_LANGUAGE_CHARS",
    "SUPPORTED_UI_LOCALES",
    "UiLocale",
    "UserLanguagePrefs",
    "UserLanguageStore",
    "build_language_policy_block",
    "normalize_response_language",
    "normalize_ui_locale",
    "resolve_effective_response_language",
    "resolve_stt_language_code",
    "translate",
    "upsert_language_preferences_in_connection",
]
