"""Durable user language preferences store (works in both local and server modes)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

from agentos.persistence.postgres.schema import user_language_preferences, users

from .language import (
    DEFAULT_RESPONSE_LANGUAGE,
    DEFAULT_UI_LOCALE,
    UiLocale,
    normalize_response_language,
    normalize_ui_locale,
)


@dataclass(frozen=True, slots=True)
class UserLanguagePrefs:
    ui_locale: UiLocale = DEFAULT_UI_LOCALE
    preferred_language: str = DEFAULT_RESPONSE_LANGUAGE


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _read_in_connection(connection: Connection, user_id: str) -> UserLanguagePrefs:
    user_row = (
        connection.execute(
            select(users.c.ui_locale, users.c.preferred_language).where(users.c.user_id == user_id)
        )
        .mappings()
        .first()
    )
    if user_row is not None:
        return UserLanguagePrefs(
            ui_locale=normalize_ui_locale(user_row["ui_locale"]),
            preferred_language=normalize_response_language(user_row["preferred_language"]),
        )

    pref_row = (
        connection.execute(
            select(
                user_language_preferences.c.ui_locale,
                user_language_preferences.c.preferred_language,
            ).where(user_language_preferences.c.user_id == user_id)
        )
        .mappings()
        .first()
    )
    if pref_row is not None:
        return UserLanguagePrefs(
            ui_locale=normalize_ui_locale(pref_row["ui_locale"]),
            preferred_language=normalize_response_language(pref_row["preferred_language"]),
        )

    return UserLanguagePrefs()


def upsert_language_preferences_in_connection(
    connection: Connection,
    user_id: str,
    *,
    ui_locale: str,
    preferred_language: str,
    updated_at: datetime | None = None,
) -> None:
    """Upsert a row in ``user_language_preferences`` within an existing transaction."""
    clean_locale = normalize_ui_locale(ui_locale)
    clean_lang = normalize_response_language(preferred_language)
    now = updated_at or _utcnow()

    result = connection.execute(
        update(user_language_preferences)
        .where(user_language_preferences.c.user_id == user_id)
        .values(ui_locale=clean_locale, preferred_language=clean_lang, updated_at=now)
    )
    if result.rowcount == 0:
        try:
            connection.execute(
                insert(user_language_preferences).values(
                    user_id=user_id,
                    ui_locale=clean_locale,
                    preferred_language=clean_lang,
                    updated_at=now,
                )
            )
        except IntegrityError:
            connection.execute(
                update(user_language_preferences)
                .where(user_language_preferences.c.user_id == user_id)
                .values(ui_locale=clean_locale, preferred_language=clean_lang, updated_at=now)
            )


class UserLanguageStore:
    """Reads and persists ``(ui_locale, preferred_language)`` for local and server users alike."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def get(self, user_id: str) -> UserLanguagePrefs:
        uid = str(user_id or "").strip()
        if not uid:
            return UserLanguagePrefs()
        with self._engine.connect() as connection:
            return _read_in_connection(connection, uid)

    def set_preferences(
        self,
        user_id: str,
        *,
        ui_locale: str | None = None,
        preferred_language: str | None = None,
    ) -> UserLanguagePrefs:
        uid = str(user_id or "").strip()
        if not uid:
            raise ValueError("user_id must not be empty")

        now = _utcnow()
        with self._engine.begin() as connection:
            current = _read_in_connection(connection, uid)
            next_locale = normalize_ui_locale(ui_locale) if ui_locale is not None else current.ui_locale
            next_lang = (
                normalize_response_language(preferred_language)
                if preferred_language is not None
                else current.preferred_language
            )

            upsert_language_preferences_in_connection(
                connection,
                uid,
                ui_locale=next_locale,
                preferred_language=next_lang,
                updated_at=now,
            )

            # Synchronize ``users`` in the same transaction if a server account exists for ``uid``.
            connection.execute(
                update(users)
                .where(users.c.user_id == uid)
                .values(ui_locale=next_locale, preferred_language=next_lang, updated_at=now)
            )

        return UserLanguagePrefs(ui_locale=next_locale, preferred_language=next_lang)

    def set_preferred_language(self, user_id: str, language: str | None) -> UserLanguagePrefs:
        return self.set_preferences(
            user_id,
            preferred_language=DEFAULT_RESPONSE_LANGUAGE if language is None else language,
        )

    def set_ui_locale(self, user_id: str, ui_locale: str | None) -> UserLanguagePrefs:
        return self.set_preferences(
            user_id,
            ui_locale=DEFAULT_UI_LOCALE if ui_locale is None else ui_locale,
        )


__all__ = [
    "UserLanguagePrefs",
    "UserLanguageStore",
    "upsert_language_preferences_in_connection",
]
