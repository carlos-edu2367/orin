"""Serialized sequence allocation for conversation messages across PostgreSQL and SQLite."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from contextlib import contextmanager
import threading
import time
from typing import TypeVar

from sqlalchemy import func, select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError, OperationalError

from agentos.persistence.postgres.schema import conversation_messages, conversations

_T = TypeVar("_T")

_LOCK_REGISTRY_GUARD = threading.Lock()
_CONVERSATION_LOCKS: OrderedDict[str, threading.Lock] = OrderedDict()
_MAX_LOCK_ENTRIES = 2048


def _get_conversation_lock(conversation_id: str) -> threading.Lock:
    with _LOCK_REGISTRY_GUARD:
        lock = _CONVERSATION_LOCKS.get(conversation_id)
        if lock is not None:
            _CONVERSATION_LOCKS.move_to_end(conversation_id)
            return lock
        lock = threading.Lock()
        _CONVERSATION_LOCKS[conversation_id] = lock
        while len(_CONVERSATION_LOCKS) > _MAX_LOCK_ENTRIES:
            _CONVERSATION_LOCKS.popitem(last=False)
        return lock


@contextmanager
def conversation_write_lock(engine: Engine, conversation_id: str):
    """Serialize in-process writes for a conversation on SQLite (no-op on PostgreSQL where FOR UPDATE serializes)."""
    if engine.dialect.name == "sqlite" and conversation_id:
        lock = _get_conversation_lock(conversation_id)
        with lock:
            yield
    else:
        yield


def is_sequence_conflict_error(exc: IntegrityError) -> bool:
    """Return True if an IntegrityError was caused by a concurrent conversation sequence collision."""
    text = str(exc).lower()
    return (
        "uq_conversation_message_sequence" in text
        or ("conversation_messages" in text and "sequence" in text)
        or ("unique constraint failed" in text and "conversation_messages.conversation_id" in text)
    )


def allocate_conversation_sequences(
    conn: Connection,
    *,
    conversation_id: str,
    user_id: str | None = None,
    count: int = 1,
) -> int:
    """Allocate ``count`` contiguous message sequence numbers within an active transaction.

    On PostgreSQL, acquires ``SELECT ... FOR UPDATE`` on the parent ``conversations`` row so
    concurrent writers (chat turns, proactive delivery, inline action resolver) are strictly
    serialized per conversation.
    """
    if count < 1:
        raise ValueError("count must be >= 1")
    if conn.dialect.name == "postgresql":
        lock_stmt = select(conversations.c.conversation_id).where(
            conversations.c.conversation_id == conversation_id
        )
        if user_id is not None:
            lock_stmt = lock_stmt.where(conversations.c.user_id == user_id)
        conn.execute(lock_stmt.with_for_update()).first()
    current_max = conn.execute(
        select(func.max(conversation_messages.c.sequence)).where(
            conversation_messages.c.conversation_id == conversation_id
        )
    ).scalar()
    return int(current_max or 0) + 1


def is_sqlite_lock_error(exc: BaseException) -> bool:
    """Return True when an OperationalError reflects transient SQLite write-lock contention."""
    if not isinstance(exc, OperationalError):
        return False
    text = str(exc).lower()
    return "database is locked" in text or "database is busy" in text or "database table is locked" in text


@contextmanager
def sqlite_immediate_begin(engine: Engine, *, busy_timeout_ms: int | None = None):
    """Open a write transaction using ``BEGIN IMMEDIATE`` on SQLite (regular ``begin()`` elsewhere).

    Using ``BEGIN IMMEDIATE`` prevents the SQLite WAL ``DEFERRED -> RESERVED`` upgrade hazard
    where a connection that ran a ``SELECT`` before an ``UPDATE``/``INSERT`` raises ``SQLITE_BUSY``
    immediately and bypasses ``PRAGMA busy_timeout``.

    When ``busy_timeout_ms`` is provided on SQLite, temporarily applies ``PRAGMA busy_timeout``
    on the checked-out connection for the duration of the transaction and restores the previous
    value before returning the connection to the pool.
    """
    if engine.dialect.name == "sqlite":
        with engine.connect() as conn:
            previous_busy_timeout: int | None = None
            raw_dbapi = None
            timeout_changed = False
            if busy_timeout_ms is not None:
                raw_dbapi = getattr(conn.connection, "driver_connection", None) or conn.connection
                cur = raw_dbapi.cursor()
                try:
                    cur.execute("PRAGMA busy_timeout")
                    row = cur.fetchone()
                    if row is not None and row[0] is not None:
                        previous_busy_timeout = int(row[0])
                    cur.execute(f"PRAGMA busy_timeout={max(0, int(busy_timeout_ms))}")
                    timeout_changed = True
                finally:
                    cur.close()
            try:
                conn.exec_driver_sql("BEGIN IMMEDIATE")
                try:
                    yield conn
                    conn.commit()
                except BaseException:
                    conn.rollback()
                    raise
            finally:
                if timeout_changed:
                    restored = False
                    if raw_dbapi is not None and previous_busy_timeout is not None:
                        try:
                            cur = raw_dbapi.cursor()
                            try:
                                cur.execute(f"PRAGMA busy_timeout={previous_busy_timeout}")
                                restored = True
                            finally:
                                cur.close()
                        except Exception:  # noqa: BLE001
                            restored = False
                    if not restored:
                        try:
                            conn.invalidate()
                        except Exception:  # noqa: BLE001
                            pass
    else:
        with engine.begin() as conn:
            yield conn


def run_serialized_conversation_write(
    engine: Engine,
    *,
    conversation_id: str | None,
    fn: Callable[[Connection], _T],
    max_attempts: int = 5,
) -> _T:
    """Execute ``fn(conn)`` inside a transaction with SQLite immediate lock + retry on sequence collisions."""
    attempts = max(1, int(max_attempts))
    is_sqlite = engine.dialect.name == "sqlite"
    for attempt in range(attempts):
        try:
            with conversation_write_lock(engine, conversation_id or ""):
                if is_sqlite:
                    with engine.connect() as conn:
                        conn.exec_driver_sql("BEGIN IMMEDIATE")
                        try:
                            result = fn(conn)
                            conn.commit()
                            return result
                        except BaseException:
                            conn.rollback()
                            raise
                else:
                    with engine.begin() as conn:
                        return fn(conn)
        except IntegrityError as exc:
            if not is_sequence_conflict_error(exc) or attempt + 1 >= attempts:
                raise
            time.sleep(0.01 * (attempt + 1))
    raise RuntimeError("Unreachable sequence retry exit")
