"""Regression tests for chat-worker heartbeat retry/logging and SQLite lock duration in claim()."""
from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError

from agentos.conversations.chat import PostgresChatStore
from agentos.conversations.sequence import is_sqlite_lock_error
from agentos.persistence.postgres.schema import metadata, runtime_heartbeats
from agentos.persistence.sqlite import create_local_engine
from agentos.workers.chat import ChatWorker


def _make_sqlite_engine(tmp_path: Path):
    db_path = tmp_path / "heartbeat_resilience.db"
    engine = create_local_engine(f"sqlite+pysqlite:///{db_path.as_posix()}")
    metadata.create_all(engine)
    return engine


def test_refresh_heartbeat_if_due_retries_immediately_after_failure_and_logs_warning(
    tmp_path: Path,
    caplog,
) -> None:
    engine = _make_sqlite_engine(tmp_path)
    try:
        store = PostgresChatStore(engine)
        worker = ChatWorker(store)

        calls: list[str] = []
        should_fail = {"flag": True}

        def flaky_heartbeat(component: str) -> None:
            calls.append(component)
            if should_fail["flag"]:
                raise OperationalError("UPDATE runtime_heartbeats", {}, Exception("database is locked"))
            PostgresChatStore.heartbeat(store, component)

        store.heartbeat = flaky_heartbeat  # type: ignore[method-assign]

        with caplog.at_level(logging.WARNING, logger="agentos.workers.chat"):
            worker._refresh_heartbeat_if_due()

        assert calls == ["chat-worker"]
        # Failure must NOT advance _last_heartbeat_mono, so the next check retries immediately.
        assert worker._last_heartbeat_mono is None
        assert any("heartbeat write failed" in rec.message for rec in caplog.records)

        should_fail["flag"] = False
        worker._refresh_heartbeat_if_due()
        assert calls == ["chat-worker", "chat-worker"]
        assert worker._last_heartbeat_mono is not None

        # Subsequent call within HEARTBEAT_REFRESH_SECONDS is throttled once healthy.
        worker._refresh_heartbeat_if_due()
        assert calls == ["chat-worker", "chat-worker"]
    finally:
        engine.dispose()


def test_store_heartbeat_retries_transient_sqlite_lock_with_begin_immediate(tmp_path: Path) -> None:
    engine = _make_sqlite_engine(tmp_path)
    try:
        store = PostgresChatStore(engine)
        sql_log: list[str] = []

        @event.listens_for(engine, "before_cursor_execute")
        def _record_sql(_conn, _cursor, statement, _params, _ctx, _execmany):
            sql_log.append(statement.strip())

        attempts = {"count": 0}
        real_ctx = None

        from agentos.conversations import chat as chat_module

        real_ctx = chat_module.sqlite_immediate_begin

        def flaky_begin(eng):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise OperationalError("BEGIN IMMEDIATE", {}, Exception("database is locked"))
            return real_ctx(eng)

        with patch.object(chat_module, "sqlite_immediate_begin", side_effect=flaky_begin), patch.object(
            chat_module.time, "sleep"
        ):
            store.heartbeat("chat-worker")

        assert attempts["count"] == 2
        assert any("BEGIN IMMEDIATE" in stmt for stmt in sql_log)

        with engine.connect() as conn:
            row = conn.execute(
                select(runtime_heartbeats.c.updated_at).where(runtime_heartbeats.c.component == "chat-worker")
            ).scalar_one_or_none()
        assert row is not None
    finally:
        engine.dispose()


def test_claim_reads_turn_queued_event_outside_sqlite_write_transaction(tmp_path: Path) -> None:
    engine = _make_sqlite_engine(tmp_path)
    try:
        store = PostgresChatStore(engine)
        created = store.create(
            user_id="user-1",
            message="testar claim curto",
            provider="openai",
            model_id="gpt-4o-mini",
            idempotency_key="idem-claim-short-lock",
            live_mode=True,
        )
        turn_id = str(created.turn_id)

        statements: list[str] = []

        @event.listens_for(engine, "before_cursor_execute")
        def _record_sql(_conn, _cursor, statement, _params, _ctx, _execmany):
            statements.append(" ".join(statement.strip().split()))

        claimed = store.claim(turn_id)
        assert claimed is not None
        assert claimed["state"] == "running"
        assert claimed["live_mode"] is True

        begin_indices = [i for i, s in enumerate(statements) if s == "BEGIN IMMEDIATE"]
        insert_running_indices = [i for i, s in enumerate(statements) if "INSERT INTO conversation_events" in s]
        select_queued_indices = [
            i for i, s in enumerate(statements) if "SELECT conversation_events.payload" in s
        ]

        assert begin_indices, f"Expected BEGIN IMMEDIATE in claim(), got: {statements}"
        assert insert_running_indices, f"Expected turn.running insert in claim(), got: {statements}"
        assert select_queued_indices, f"Expected turn.queued payload read in claim(), got: {statements}"
        # The immutable turn.queued scan must happen AFTER the turn.running insert/commit,
        # never while holding SQLite's exclusive write lock.
        assert select_queued_indices[0] > insert_running_indices[0]
    finally:
        engine.dispose()


def test_is_sqlite_lock_error_recognizes_busy_and_locked_only() -> None:
    assert is_sqlite_lock_error(OperationalError("SQL", {}, Exception("database is locked")))
    assert is_sqlite_lock_error(OperationalError("SQL", {}, Exception("database is busy")))
    assert not is_sqlite_lock_error(OperationalError("SQL", {}, Exception("no such table")))
    assert not is_sqlite_lock_error(RuntimeError("database is locked"))
