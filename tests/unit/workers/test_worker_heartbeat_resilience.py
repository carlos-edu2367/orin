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


def test_refresh_heartbeat_if_due_applies_backoff_after_failure_and_logs_warning(
    tmp_path: Path,
    caplog,
) -> None:
    from agentos.workers import chat as worker_chat_module

    engine = _make_sqlite_engine(tmp_path)
    try:
        store = PostgresChatStore(engine)
        worker = ChatWorker(store)

        calls: list[tuple[str, bool]] = []
        should_fail = {"flag": True}
        now = {"t": 100.0}

        def flaky_heartbeat(component: str, *, fast: bool = False) -> None:
            calls.append((component, fast))
            if should_fail["flag"]:
                raise OperationalError("UPDATE runtime_heartbeats", {}, Exception("database is locked"))
            PostgresChatStore.heartbeat(store, component, fast=fast)

        store.heartbeat = flaky_heartbeat  # type: ignore[method-assign]

        with patch.object(worker_chat_module.time, "monotonic", side_effect=lambda: now["t"]):
            with caplog.at_level(logging.WARNING, logger="agentos.workers.chat"):
                # Failure 1 -> backoff 2s, warning WITH exc_info.
                worker._refresh_heartbeat_if_due()
                assert calls == [("chat-worker", True)]
                warn_records = [r for r in caplog.records if "heartbeat write failed" in r.message]
                assert len(warn_records) == 1
                assert warn_records[0].exc_info is not None and warn_records[0].exc_info[0] is not None

                # Within 2s backoff window, repeated checks must NOT retry.
                for delta in (0.1, 0.5, 1.0, 1.9):
                    now["t"] = 100.0 + delta
                    worker._refresh_heartbeat_if_due()
                assert len(calls) == 1

                # Failure 2 (after 2s) -> backoff escalates to 4s, warning WITHOUT exc_info.
                now["t"] = 102.05
                worker._refresh_heartbeat_if_due()
                assert len(calls) == 2
                warn_records = [r for r in caplog.records if "heartbeat write failed" in r.message]
                assert len(warn_records) == 2
                assert warn_records[1].exc_info is None

                # Within 4s backoff window (at +3.9s), must NOT retry.
                now["t"] = 102.05 + 3.9
                worker._refresh_heartbeat_if_due()
                assert len(calls) == 2

                # Failure 3 (after 4s) -> backoff escalates to 8s, warning WITHOUT exc_info.
                now["t"] = 102.05 + 4.05
                worker._refresh_heartbeat_if_due()
                assert len(calls) == 3
                warn_records = [r for r in caplog.records if "heartbeat write failed" in r.message]
                assert len(warn_records) == 3
                assert warn_records[2].exc_info is None

                # Within 8s backoff window (at +7.9s), must NOT retry.
                now["t"] = 106.10 + 7.9
                worker._refresh_heartbeat_if_due()
                assert len(calls) == 3

                # Failure 4 (after 8s) -> backoff stays capped at 8s, warning WITHOUT exc_info.
                now["t"] = 106.10 + 8.05
                worker._refresh_heartbeat_if_due()
                assert len(calls) == 4
                warn_records = [r for r in caplog.records if "heartbeat write failed" in r.message]
                assert len(warn_records) == 4
                assert warn_records[3].exc_info is None

                # Still capped at 8s (not 16s): at +7.9s no retry, at +8.05s retries and succeeds.
                now["t"] = 114.15 + 7.9
                worker._refresh_heartbeat_if_due()
                assert len(calls) == 4

                now["t"] = 114.15 + 8.05
                should_fail["flag"] = False
                worker._refresh_heartbeat_if_due()
                assert len(calls) == 5
                assert calls[-1] == ("chat-worker", True)
                assert worker._last_heartbeat_mono == now["t"]
                assert worker._heartbeat_consecutive_failures == 0

                # Subsequent call within HEARTBEAT_REFRESH_SECONDS is throttled once healthy.
                now["t"] += 5.0
                worker._refresh_heartbeat_if_due()
                assert len(calls) == 5

                # New failure after recovery resets backoff to 2s and includes exc_info again.
                now["t"] += worker_chat_module.HEARTBEAT_REFRESH_SECONDS + 0.1
                should_fail["flag"] = True
                worker._refresh_heartbeat_if_due()
                assert len(calls) == 6
                warn_records = [r for r in caplog.records if "heartbeat write failed" in r.message]
                assert len(warn_records) == 5
                assert warn_records[4].exc_info is not None and warn_records[4].exc_info[0] is not None
    finally:
        engine.dispose()


def test_store_heartbeat_fast_vs_default_busy_timeout_and_attempts(tmp_path: Path) -> None:
    """MINOR-1: fast=True uses 2000ms busy_timeout and 2 attempts; default fast=False keeps PR #7 behavior (None, 3)."""
    import pytest

    engine = _make_sqlite_engine(tmp_path)
    try:
        store = PostgresChatStore(engine)
        sql_log: list[str] = []

        @event.listens_for(engine, "before_cursor_execute")
        def _record_sql(_conn, _cursor, statement, _params, _ctx, _execmany):
            sql_log.append(statement.strip())

        from agentos.conversations import chat as chat_module

        real_ctx = chat_module.sqlite_immediate_begin

        # 1. fast=True: 2 attempts, busy_timeout_ms=2000.
        attempts = {"count": 0}
        seen_timeouts: list[int | None] = []

        def flaky_begin_fast(eng, *, busy_timeout_ms=None):
            attempts["count"] += 1
            seen_timeouts.append(busy_timeout_ms)
            if attempts["count"] == 1:
                raise OperationalError("BEGIN IMMEDIATE", {}, Exception("database is locked"))
            return real_ctx(eng, busy_timeout_ms=busy_timeout_ms)

        with patch.object(chat_module, "sqlite_immediate_begin", side_effect=flaky_begin_fast), patch.object(
            chat_module.time, "sleep"
        ):
            store.heartbeat("chat-worker", fast=True)

        assert attempts["count"] == 2
        assert seen_timeouts == [2000, 2000]
        assert any("BEGIN IMMEDIATE" in stmt for stmt in sql_log)

        # 2. fast=True exhausts after 2 attempts on persistent lock.
        fast_fail_attempts = {"count": 0}

        def always_locked(_eng, *, busy_timeout_ms=None):
            fast_fail_attempts["count"] += 1
            raise OperationalError("BEGIN IMMEDIATE", {}, Exception("database is locked"))

        with patch.object(chat_module, "sqlite_immediate_begin", side_effect=always_locked), patch.object(
            chat_module.time, "sleep"
        ):
            with pytest.raises(OperationalError, match="database is locked"):
                store.heartbeat("chat-worker", fast=True)
        assert fast_fail_attempts["count"] == 2

        # 3. Default fast=False (boot, run start, publisher, scheduler): 3 attempts and busy_timeout_ms=None.
        default_attempts = {"count": 0}
        default_timeouts: list[int | None] = []

        def flaky_begin_default(eng, *, busy_timeout_ms=None):
            default_attempts["count"] += 1
            default_timeouts.append(busy_timeout_ms)
            if default_attempts["count"] < 3:
                raise OperationalError("BEGIN IMMEDIATE", {}, Exception("database is locked"))
            return real_ctx(eng, busy_timeout_ms=busy_timeout_ms)

        with patch.object(chat_module, "sqlite_immediate_begin", side_effect=flaky_begin_default), patch.object(
            chat_module.time, "sleep"
        ):
            store.heartbeat("chat-worker")

        assert default_attempts["count"] == 3
        assert default_timeouts == [None, None, None]

        with engine.connect() as conn:
            row = conn.execute(
                select(runtime_heartbeats.c.updated_at).where(runtime_heartbeats.c.component == "chat-worker")
            ).scalar_one_or_none()
            restored_timeout = conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one()
        assert row is not None
        assert int(restored_timeout) == 30000
    finally:
        engine.dispose()


def test_store_heartbeat_restores_busy_timeout_on_exception_and_invalidates_on_restore_failure(
    tmp_path: Path,
) -> None:
    """MINOR-2: exception inside with restores busy_timeout; restore failure invalidates pooled connection."""
    import pytest

    from agentos.conversations import chat as chat_module

    engine = _make_sqlite_engine(tmp_path)
    try:
        store = PostgresChatStore(engine)

        # 1. Normal exit restores PRAGMA busy_timeout.
        with chat_module.sqlite_immediate_begin(engine, busy_timeout_ms=2000) as conn:
            during = conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one()
            assert int(during) == 2000

        with engine.connect() as conn:
            after = conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one()
            assert int(after) == 30000

        # 2. Exception raised inside the `with` block rolls back and restores PRAGMA busy_timeout.
        with pytest.raises(RuntimeError, match="boom-inside-tx"):
            with chat_module.sqlite_immediate_begin(engine, busy_timeout_ms=2000) as conn:
                during = conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one()
                assert int(during) == 2000
                conn.execute(
                    runtime_heartbeats.insert().values(
                        component="rolled-back-component",
                        updated_at=chat_module.datetime.now(chat_module.UTC),
                    )
                )
                raise RuntimeError("boom-inside-tx")

        with engine.connect() as conn:
            after_exc = conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one()
            assert int(after_exc) == 30000
            rolled_back = conn.execute(
                select(runtime_heartbeats.c.component).where(
                    runtime_heartbeats.c.component == "rolled-back-component"
                )
            ).scalar_one_or_none()
            assert rolled_back is None

        # 3. Failure while restoring PRAGMA busy_timeout invalidates the connection so 2000ms never leaks to pool.
        invalidated = {"called": False}
        real_connect = engine.connect

        class _FailingRestoreProxy:
            def __init__(self, real_raw):
                self._real = real_raw
                self._cursor_calls = 0

            def cursor(self):
                self._cursor_calls += 1
                if self._cursor_calls >= 2:
                    raise RuntimeError("restore-cursor-failed")
                return self._real.cursor()

            def __getattr__(self, name):
                return getattr(self._real, name)

        class _ConnWrapper:
            def __init__(self, real_conn):
                self._real = real_conn
                self._proxy_dbapi = _FailingRestoreProxy(
                    getattr(real_conn.connection, "driver_connection", None) or real_conn.connection
                )

            def __enter__(self):
                self._real.__enter__()
                return self

            def __exit__(self, exc_type, exc, tb):
                return self._real.__exit__(exc_type, exc, tb)

            @property
            def connection(self):
                return SimpleNamespace(driver_connection=self._proxy_dbapi)

            def invalidate(self):
                invalidated["called"] = True
                return self._real.invalidate()

            def __getattr__(self, name):
                return getattr(self._real, name)

        from types import SimpleNamespace

        with patch.object(engine, "connect", side_effect=lambda: _ConnWrapper(real_connect())):
            with chat_module.sqlite_immediate_begin(engine, busy_timeout_ms=2000) as conn:
                during = conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one()
                assert int(during) == 2000

        assert invalidated["called"] is True

        # Next checked-out connection from pool must be fresh with 30000ms, never 2000ms.
        with engine.connect() as conn:
            fresh_timeout = conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one()
            assert int(fresh_timeout) == 30000

        # 4. Non-lock OperationalError must be re-raised immediately without retries.
        attempts = {"count": 0}

        def non_lock_failure(_eng, *, busy_timeout_ms=None):
            attempts["count"] += 1
            raise OperationalError("UPDATE runtime_heartbeats", {}, Exception("no such table"))

        with patch.object(chat_module, "sqlite_immediate_begin", side_effect=non_lock_failure):
            with pytest.raises(OperationalError, match="no such table"):
                store.heartbeat("chat-worker", fast=True)
        assert attempts["count"] == 1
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
