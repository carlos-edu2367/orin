"""Durable user language preferences store (works in both local and server modes)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

from agentos.persistence.postgres.schema import (
    conversation_messages,
    user_language_preferences,
    users,
)

from .language import (
    DEFAULT_RESPONSE_LANGUAGE,
    DEFAULT_UI_LOCALE,
    UiLocale,
    detect_text_language_hint,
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


def infer_recent_user_language_hint(
    engine: Engine,
    user_id: str,
    *,
    conversation_id: str | None = None,
    extra_texts: Sequence[str] = (),
    max_messages: int = 12,
) -> str | None:
    """Infer a language hint from the user's recent human chat messages (plus optional context texts).

    Used when both ``pulse.response_language`` and ``user.preferred_language`` are ``'auto'`` in
    background/proactive runs so Pulse speaks the user's actual language instead of defaulting to
    English. Internal system/wakeup messages are excluded.
    """
    uid = str(user_id or "").strip()
    cid = str(conversation_id or "").strip() or None
    limit = max(1, min(int(max_messages), 40))

    try:
        from agentos.conversations.internal_messages import is_internal_system_user_message
    except Exception:
        is_internal_system_user_message = None  # type: ignore[assignment]

    def _filter_human(contents: Sequence[object]) -> list[str]:
        out: list[str] = []
        for raw in contents:
            text = str(raw or "").strip()
            if not text:
                continue
            if is_internal_system_user_message is not None and is_internal_system_user_message(
                role="user",
                content=text,
            ):
                continue
            out.append(text[:600])
        return out

    if uid:
        try:
            with engine.connect() as conn:
                if cid:
                    conv_rows = conn.execute(
                        select(conversation_messages.c.content)
                        .where(
                            conversation_messages.c.user_id == uid,
                            conversation_messages.c.conversation_id == cid,
                            conversation_messages.c.role == "user",
                        )
                        .order_by(
                            conversation_messages.c.sequence.desc(),
                            conversation_messages.c.created_at.desc(),
                        )
                        .limit(limit * 2)
                    ).scalars().all()
                    conv_texts = _filter_human(conv_rows)[:limit]
                    if conv_texts:
                        hint = detect_text_language_hint(conv_texts)
                        if hint:
                            return hint

                recent_rows = conn.execute(
                    select(conversation_messages.c.content)
                    .where(
                        conversation_messages.c.user_id == uid,
                        conversation_messages.c.role == "user",
                    )
                    .order_by(conversation_messages.c.created_at.desc())
                    .limit(limit * 2)
                ).scalars().all()
                recent_texts = _filter_human(recent_rows)[:limit]
                if recent_texts:
                    hint = detect_text_language_hint(recent_texts)
                    if hint:
                        return hint
        except Exception:
            pass

    if extra_texts:
        return detect_text_language_hint(extra_texts)
    return None


__all__ = [
    "UserLanguagePrefs",
    "UserLanguageStore",
    "infer_recent_user_language_hint",
    "upsert_language_preferences_in_connection",
]
