"""Per-user active theme state and CSS approval repository backed by SQLite/PostgreSQL."""

from __future__ import annotations

import random
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypeVar

import sqlalchemy as sa
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError

from agentos.persistence.postgres.schema import (
    user_theme_css_approvals,
    user_theme_state,
)
from agentos.themes.models import ThemeValidationError

BUILTIN_MODES: tuple[str, ...] = (
    "dark",
    "carbon",
    "midnight",
    "forest",
    "light",
    "system",
)
THEME_SCOPES: tuple[str, ...] = ("general", "chat", "code", "pulse")
_SCOPE_TO_COLUMN: dict[str, str] = {
    "general": "general_ref",
    "chat": "chat_ref",
    "code": "code_ref",
    "pulse": "pulse_ref",
}
MAX_THEME_REF_LENGTH = 80
_MAX_USER_ID_LENGTH = 255

_BUILTIN_REF_RE = re.compile(
    r"^builtin:(?:dark|carbon|midnight|forest|light|system)\Z"
)
_PRESET_REF_RE = re.compile(r"^preset:[a-z0-9][a-z0-9_-]{0,72}\Z")
_CUSTOM_REF_RE = re.compile(r"^custom:[a-zA-Z0-9][a-zA-Z0-9_-]{0,72}\Z")
_THEME_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,72}\Z")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")

_SQLITE_LOCK_MAX_ATTEMPTS = 12
_T = TypeVar("_T")


class _UnsetType:
    """Sentinel distinguishing omitted partial-update fields from explicit None."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "UNSET"


UNSET = _UnsetType()


class InvalidThemeReferenceError(ThemeValidationError, ValueError):
    """Raised when a theme reference, scope, theme_id, user_id or CSS sha256 is invalid."""

    def __init__(self, path: str, message: str) -> None:
        super().__init__([{"path": path, "message": message}], message=message)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _aware_or_none(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    return None


def _validate_user_id(user_id: str) -> str:
    if (
        not isinstance(user_id, str)
        or not user_id.strip()
        or len(user_id) > _MAX_USER_ID_LENGTH
        or "\x00" in user_id
    ):
        raise InvalidThemeReferenceError("user_id", "user_id must be a non-empty string")
    return user_id


def validate_theme_id(theme_id: str, *, path: str = "theme_id") -> str:
    """Validate a custom theme identifier (used in `custom:<id>` and CSS approvals)."""
    if not isinstance(theme_id, str) or not _THEME_ID_RE.match(theme_id):
        raise InvalidThemeReferenceError(
            path,
            "theme_id must match ^[a-zA-Z0-9][a-zA-Z0-9_-]{0,72}\\Z",
        )
    return theme_id


def validate_css_sha256(css_sha256: str, *, path: str = "css_sha256") -> str:
    """Validate a canonical lowercase 64-hex SHA-256 digest."""
    if not isinstance(css_sha256, str) or not _SHA256_RE.match(css_sha256):
        raise InvalidThemeReferenceError(
            path,
            "css_sha256 must be a 64-character lowercase hexadecimal SHA-256 digest",
        )
    return css_sha256


def validate_theme_ref(ref: str | None, *, path: str = "ref") -> str | None:
    """Validate a theme reference format (`None`, `builtin:<mode>`, `preset:<slug>`, `custom:<id>`).

    Existence of the referenced preset or custom theme is verified at the route layer.
    """
    if ref is None:
        return None
    if not isinstance(ref, str):
        raise InvalidThemeReferenceError(path, "Theme reference must be a string or null")
    if len(ref) > MAX_THEME_REF_LENGTH:
        raise InvalidThemeReferenceError(
            path,
            f"Theme reference exceeds maximum length of {MAX_THEME_REF_LENGTH} characters",
        )
    if (
        _BUILTIN_REF_RE.match(ref)
        or _PRESET_REF_RE.match(ref)
        or _CUSTOM_REF_RE.match(ref)
    ):
        return ref
    raise InvalidThemeReferenceError(
        path,
        "Theme reference must be null, builtin:<mode>, preset:<slug> or custom:<id>",
    )


def _notify_user_signal(user_id: str) -> None:
    try:
        from agentos.events.signal_bus import get_activity_signal_bus

        get_activity_signal_bus().notify(f"user:{user_id}")
    except Exception:
        pass


@dataclass(frozen=True, slots=True)
class ThemeState:
    """Snapshot of a user's active theme selections and monotonic revision."""

    user_id: str
    general_ref: str | None = None
    chat_ref: str | None = None
    code_ref: str | None = None
    pulse_ref: str | None = None
    use_theme_layout: bool = True
    revision: int = 0
    updated_at: datetime | None = None

    @property
    def refs(self) -> dict[str, str | None]:
        return {
            "general": self.general_ref,
            "chat": self.chat_ref,
            "code": self.code_ref,
            "pulse": self.pulse_ref,
        }


def _row_to_state(row: Mapping[str, Any]) -> ThemeState:
    return ThemeState(
        user_id=str(row["user_id"]),
        general_ref=row["general_ref"],
        chat_ref=row["chat_ref"],
        code_ref=row["code_ref"],
        pulse_ref=row["pulse_ref"],
        use_theme_layout=bool(row["use_theme_layout"]),
        revision=int(row["revision"] or 0),
        updated_at=_aware_or_none(row["updated_at"]),
    )


def _is_sqlite_lock_error(exc: OperationalError) -> bool:
    msg = str(exc).lower()
    return "database is locked" in msg or "database table is locked" in msg or "busy" in msg


class ThemeStateRepository:
    """SQLite/PostgreSQL repository for ``user_theme_state`` and ``user_theme_css_approvals``."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def _insert_fn(self):
        return (
            sqlite_insert
            if self._engine.dialect.name == "sqlite"
            else postgres_insert
        )

    def _run_write(self, fn: Callable[[], _T]) -> _T:
        is_sqlite = self._engine.dialect.name == "sqlite"
        attempts = _SQLITE_LOCK_MAX_ATTEMPTS if is_sqlite else 1
        for attempt in range(attempts):
            try:
                return fn()
            except OperationalError as exc:
                if not is_sqlite or not _is_sqlite_lock_error(exc) or attempt + 1 >= attempts:
                    raise
                delay = min(0.05, 0.002 * (2 ** min(attempt, 5))) + random.uniform(0.0, 0.005)
                time.sleep(delay)
        raise AssertionError("unreachable")  # pragma: no cover

    def _upsert_bump_in_conn(self, conn: sa.Connection, user_id: str, now: datetime) -> ThemeState:
        insert_fn = self._insert_fn()
        stmt = (
            insert_fn(user_theme_state)
            .values(
                user_id=user_id,
                general_ref=None,
                chat_ref=None,
                code_ref=None,
                pulse_ref=None,
                use_theme_layout=True,
                revision=1,
                updated_at=now,
            )
            .on_conflict_do_update(
                index_elements=["user_id"],
                set_={
                    "revision": user_theme_state.c.revision + 1,
                    "updated_at": now,
                },
            )
            .returning(user_theme_state)
        )
        row = conn.execute(stmt).mappings().one()
        return _row_to_state(row)

    def get(self, user_id: str) -> ThemeState:
        """Return the user's active theme state, or defaults without creating a row."""
        uid = _validate_user_id(user_id)
        with self._engine.connect() as conn:
            row = (
                conn.execute(
                    select(user_theme_state).where(user_theme_state.c.user_id == uid)
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            return ThemeState(user_id=uid)
        return _row_to_state(row)

    def update(
        self,
        user_id: str,
        refs: Mapping[str, str | None] | None = None,
        use_theme_layout: bool | _UnsetType = UNSET,
        *,
        general_ref: str | None | _UnsetType = UNSET,
        chat_ref: str | None | _UnsetType = UNSET,
        code_ref: str | None | _UnsetType = UNSET,
        pulse_ref: str | None | _UnsetType = UNSET,
    ) -> ThemeState:
        """Partially update active refs and/or layout toggle, atomically incrementing revision."""
        uid = _validate_user_id(user_id)

        resolved_cols: dict[str, str | None] = {}
        if refs is not None:
            if not isinstance(refs, Mapping):
                raise InvalidThemeReferenceError("refs", "refs must be a mapping")
            for scope, raw_ref in refs.items():
                col = _SCOPE_TO_COLUMN.get(scope)
                if col is None:
                    raise InvalidThemeReferenceError(
                        f"refs.{scope}",
                        f"Unknown theme scope '{scope}'; expected one of {', '.join(THEME_SCOPES)}",
                    )
                resolved_cols[col] = validate_theme_ref(raw_ref, path=f"refs.{scope}")

        explicit_kwargs: tuple[tuple[str, str, str | None | _UnsetType], ...] = (
            ("general", "general_ref", general_ref),
            ("chat", "chat_ref", chat_ref),
            ("code", "code_ref", code_ref),
            ("pulse", "pulse_ref", pulse_ref),
        )
        for scope, col, raw_val in explicit_kwargs:
            if not isinstance(raw_val, _UnsetType):
                if col in resolved_cols:
                    raise InvalidThemeReferenceError(
                        f"refs.{scope}",
                        f"Scope '{scope}' cannot be specified in both refs and {col}",
                    )
                resolved_cols[col] = validate_theme_ref(raw_val, path=f"refs.{scope}")

        layout_value: bool | None = None
        if not isinstance(use_theme_layout, _UnsetType):
            if not isinstance(use_theme_layout, bool):
                raise InvalidThemeReferenceError(
                    "use_theme_layout",
                    "use_theme_layout must be a boolean",
                )
            layout_value = use_theme_layout

        insert_fn = self._insert_fn()

        def _op() -> ThemeState:
            now = _utcnow()
            insert_values: dict[str, Any] = {
                "user_id": uid,
                "general_ref": resolved_cols.get("general_ref"),
                "chat_ref": resolved_cols.get("chat_ref"),
                "code_ref": resolved_cols.get("code_ref"),
                "pulse_ref": resolved_cols.get("pulse_ref"),
                "use_theme_layout": True if layout_value is None else layout_value,
                "revision": 1,
                "updated_at": now,
            }
            update_values: dict[str, Any] = {
                **resolved_cols,
                "revision": user_theme_state.c.revision + 1,
                "updated_at": now,
            }
            if layout_value is not None:
                update_values["use_theme_layout"] = layout_value

            stmt = (
                insert_fn(user_theme_state)
                .values(**insert_values)
                .on_conflict_do_update(
                    index_elements=["user_id"],
                    set_=update_values,
                )
                .returning(user_theme_state)
            )
            with self._engine.begin() as conn:
                row = conn.execute(stmt).mappings().one()
            return _row_to_state(row)

        state = self._run_write(_op)
        _notify_user_signal(uid)
        return state

    def bump(self, user_id: str) -> ThemeState:
        """Atomically increment revision without changing active refs or layout toggle."""
        uid = _validate_user_id(user_id)

        def _op() -> ThemeState:
            now = _utcnow()
            with self._engine.begin() as conn:
                return self._upsert_bump_in_conn(conn, uid, now)

        state = self._run_write(_op)
        _notify_user_signal(uid)
        return state

    def clear_theme(self, user_id: str, theme_id: str) -> ThemeState:
        """Nullify any refs pointing to ``custom:<theme_id>``, drop its CSS approvals, and bump revision."""
        uid = _validate_user_id(user_id)
        tid = validate_theme_id(theme_id)
        target_ref = f"custom:{tid}"
        insert_fn = self._insert_fn()

        def _op() -> ThemeState:
            now = _utcnow()
            stmt = (
                insert_fn(user_theme_state)
                .values(
                    user_id=uid,
                    general_ref=None,
                    chat_ref=None,
                    code_ref=None,
                    pulse_ref=None,
                    use_theme_layout=True,
                    revision=1,
                    updated_at=now,
                )
                .on_conflict_do_update(
                    index_elements=["user_id"],
                    set_={
                        "general_ref": sa.case(
                            (user_theme_state.c.general_ref == target_ref, None),
                            else_=user_theme_state.c.general_ref,
                        ),
                        "chat_ref": sa.case(
                            (user_theme_state.c.chat_ref == target_ref, None),
                            else_=user_theme_state.c.chat_ref,
                        ),
                        "code_ref": sa.case(
                            (user_theme_state.c.code_ref == target_ref, None),
                            else_=user_theme_state.c.code_ref,
                        ),
                        "pulse_ref": sa.case(
                            (user_theme_state.c.pulse_ref == target_ref, None),
                            else_=user_theme_state.c.pulse_ref,
                        ),
                        "revision": user_theme_state.c.revision + 1,
                        "updated_at": now,
                    },
                )
                .returning(user_theme_state)
            )
            with self._engine.begin() as conn:
                conn.execute(
                    delete(user_theme_css_approvals).where(
                        user_theme_css_approvals.c.user_id == uid,
                        user_theme_css_approvals.c.theme_id == tid,
                    )
                )
                row = conn.execute(stmt).mappings().one()
            return _row_to_state(row)

        state = self._run_write(_op)
        _notify_user_signal(uid)
        return state

    def approve_css(self, user_id: str, theme_id: str, css_sha256: str) -> ThemeState:
        """Record CSS hash approval for ``(user_id, theme_id)`` and bump revision atomically."""
        uid = _validate_user_id(user_id)
        tid = validate_theme_id(theme_id)
        sha = validate_css_sha256(css_sha256)
        insert_fn = self._insert_fn()

        def _op() -> ThemeState:
            now = _utcnow()
            approval_stmt = (
                insert_fn(user_theme_css_approvals)
                .values(
                    user_id=uid,
                    theme_id=tid,
                    css_sha256=sha,
                    approved_at=now,
                )
                .on_conflict_do_update(
                    index_elements=["user_id", "theme_id", "css_sha256"],
                    set_={"approved_at": now},
                )
            )
            with self._engine.begin() as conn:
                conn.execute(approval_stmt)
                return self._upsert_bump_in_conn(conn, uid, now)

        state = self._run_write(_op)
        _notify_user_signal(uid)
        return state

    def is_css_approved(self, user_id: str, theme_id: str, css_sha256: str) -> bool:
        """Return whether ``css_sha256`` is approved for ``(user_id, theme_id)``."""
        uid = _validate_user_id(user_id)
        if not isinstance(theme_id, str) or not _THEME_ID_RE.match(theme_id):
            return False
        if not isinstance(css_sha256, str) or not _SHA256_RE.match(css_sha256):
            return False
        with self._engine.connect() as conn:
            found = conn.execute(
                select(sa.literal(1))
                .select_from(user_theme_css_approvals)
                .where(
                    user_theme_css_approvals.c.user_id == uid,
                    user_theme_css_approvals.c.theme_id == theme_id,
                    user_theme_css_approvals.c.css_sha256 == css_sha256,
                )
                .limit(1)
            ).scalar_one_or_none()
        return found is not None


__all__ = [
    "BUILTIN_MODES",
    "InvalidThemeReferenceError",
    "MAX_THEME_REF_LENGTH",
    "THEME_SCOPES",
    "ThemeState",
    "ThemeStateRepository",
    "UNSET",
    "validate_css_sha256",
    "validate_theme_id",
    "validate_theme_ref",
]
