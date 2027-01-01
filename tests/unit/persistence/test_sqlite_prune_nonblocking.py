"""Tests for indexed, non-blocking SQLite activity pruning and scheduler maintenance isolation."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa
from sqlalchemy import insert, select, update
from sqlalchemy.exc import OperationalError

from agentos.conversations import activity_prune as prune_mod
from agentos.conversations.chat import PostgresChatStore
from agentos.persistence.postgres.schema import (
    conversation_activity_events,
    conversation_dispatches,
    conversation_turns,
    conversations,
    metadata,
)
from agentos.persistence.sqlite import create_local_engine, optimize_database, sqlite_url
from agentos.workers import scheduler as scheduler_mod


def _make_file_engine(tmp_path: Path, name: str = "prune.db"):
    eng = create_local_engine(sqlite_url(tmp_path / name))
    metadata.create_all(eng)
    return eng


def _create_settled_turn(
    store: PostgresChatStore,
    engine,
    *,
    user_id: str,
    conversation_id: str | None,
    idempotency_key: str,
    state: str,
    finished_at: datetime | None,
) -> tuple[str, str]:
    receipt = store.create(
        user_id=user_id,
        conversation_id=conversation_id,
        message=f"msg-{idempotency_key}",
        provider="openrouter",
        model_id="model-1",
        idempotency_key=idempotency_key,
    )
    cid = receipt.conversation_id
    tid = receipt.turn_id
    ts = finished_at or datetime.now(UTC)
    with engine.begin() as c:
        c.execute(
            update(conversation_turns)
            .where(conversation_turns.c.turn_id == tid)
            .values(state=state, finished_at=finished_at, updated_at=ts)
        )
        c.execute(
            update(conversation_dispatches)
            .where(conversation_dispatches.c.turn_id == tid)
            .values(state=state, updated_at=ts)
        )
        c.execute(
            update(conversations)
            .where(conversations.c.conversation_id == cid)
            .values(state=state, updated_at=ts)
        )
    return cid, tid


def _activity_row(
    event_id: str,
    cid: str,
    tid: str,
    seq: int,
    event_type: str,
    created_at: datetime,
    *,
    user_id: str = "u1",
) -> dict[str, object]:
    return {
        "event_id": event_id,
        "conversation_id": cid,
        "user_id": user_id,
        "workspace_id": None,
        "turn_id": tid,
        "execution_id": f"exec-{tid}",
        "agent_id": "main",
        "parent_agent_id": None,
        "event_type": event_type,
        "sequence": seq,
        "summary": event_type,
        "payload": {"seq": seq},
        "visibility": "public",
        "created_at": created_at,
    }


def test_prune_preserves_tool_events_and_respects_days_batch_and_max_batches(tmp_path: Path) -> None:
    engine = _make_file_engine(tmp_path, "preserve.db")
    try:
        store = PostgresChatStore(engine)
        now = datetime.now(UTC)
        old_ts = now - timedelta(days=10)
        recent_ts = now - timedelta(days=2)

        cid, old_tid = _create_settled_turn(
            store, engine, user_id="u1", conversation_id=None, idempotency_key="k1", state="completed", finished_at=old_ts
        )
        _, recent_tid = _create_settled_turn(
            store, engine, user_id="u1", conversation_id=cid, idempotency_key="k2", state="completed", finished_at=recent_ts
        )
        _, paused_tid = _create_settled_turn(
            store, engine, user_id="u1", conversation_id=cid, idempotency_key="k3", state="paused", finished_at=None
        )

        rows = [
            _activity_row("old-tool-start", cid, old_tid, 10, "tool.started", old_ts),
            _activity_row("old-tool-fin", cid, old_tid, 11, "tool.finished", old_ts),
            _activity_row("recent-delta", cid, recent_tid, 10, "assistant.delta", recent_ts),
            _activity_row("paused-delta", cid, paused_tid, 10, "assistant.delta", old_ts),
        ]
        for idx in range(7):
            rows.append(_activity_row(f"old-delta-{idx}", cid, old_tid, 20 + idx, "assistant.delta", old_ts))
        with engine.begin() as c:
            c.execute(insert(conversation_activity_events), rows)

        # Older-than-15-days cutoff deletes nothing and never opens a write transaction.
        assert store.prune_transient_activity_events(older_than_days=15, batch_size=2, max_batches=2) == 0

        # Batch budget: batch_size=2, max_batches=2 deletes at most 4 rows.
        assert store.prune_transient_activity_events(older_than_days=7, batch_size=2, max_batches=2) == 4
        # Second pass cleans the remaining 3 rows.
        assert store.prune_transient_activity_events(older_than_days=7, batch_size=2, max_batches=5) == 3

        with engine.connect() as c:
            remaining_old = {
                r["event_type"]
                for r in c.execute(
                    select(conversation_activity_events.c.event_type).where(
                        conversation_activity_events.c.turn_id == old_tid
                    )
                ).mappings()
            }
            remaining_recent = [
                r["event_id"]
                for r in c.execute(
                    select(conversation_activity_events.c.event_id).where(
                        conversation_activity_events.c.turn_id == recent_tid,
                        conversation_activity_events.c.event_type == "assistant.delta",
                    )
                ).mappings()
            ]
            remaining_paused = [
                r["event_id"]
                for r in c.execute(
                    select(conversation_activity_events.c.event_id).where(
                        conversation_activity_events.c.turn_id == paused_tid,
                        conversation_activity_events.c.event_type == "assistant.delta",
                    )
                ).mappings()
            ]

        assert {"tool.started", "tool.finished"} == remaining_old
        assert "assistant.delta" not in remaining_old
        assert remaining_recent == ["recent-delta"]
        assert remaining_paused == ["paused-delta"]
    finally:
        engine.dispose()


def test_prune_mixed_conversation_early_stops_recent_tail_and_handles_backdated_turns(tmp_path: Path) -> None:
    engine = _make_file_engine(tmp_path, "mixed.db")
    try:
        store = PostgresChatStore(engine)
        now = datetime.now(UTC)
        old_ts = now - timedelta(days=12)
        recent_ts = now - timedelta(hours=1)

        # Conversation 1: 10 old deltas followed by 1,600 recent deltas (tests early-stop).
        cid1, old_t1 = _create_settled_turn(
            store, engine, user_id="u1", conversation_id=None, idempotency_key="mix-1", state="completed", finished_at=old_ts
        )
        _, recent_t1 = _create_settled_turn(
            store, engine, user_id="u1", conversation_id=cid1, idempotency_key="mix-2", state="completed", finished_at=recent_ts
        )
        # Conversation 2: only turn.finished_at is backdated; event created_at is still "now" (naive UTC).
        cid2, backdated_t2 = _create_settled_turn(
            store, engine, user_id="u1", conversation_id=None, idempotency_key="mix-3", state="failed", finished_at=old_ts
        )

        rows = [
            _activity_row(f"c1-old-{i}", cid1, old_t1, 10 + i, "assistant.delta", old_ts)
            for i in range(10)
        ]
        rows.extend(
            _activity_row(f"c1-new-{i}", cid1, recent_t1, 10 + i, "assistant.delta", recent_ts)
            for i in range(1600)
        )
        rows.extend(
            _activity_row(f"c2-old-{i}", cid2, backdated_t2, 10 + i, "assistant.delta", now.replace(tzinfo=None))
            for i in range(5)
        )
        with engine.begin() as c:
            c.execute(insert(conversation_activity_events), rows)

        c1_delta_selects: list[str] = []

        def _capture(_conn, _cursor, statement, parameters, _context, _executemany):
            sql = " ".join(statement.split())
            if not (sql.upper().startswith("SELECT") and "conversation_activity_events" in sql):
                return
            param_values = parameters.values() if isinstance(parameters, dict) else parameters
            if cid1 in param_values and "assistant.delta" in param_values:
                c1_delta_selects.append(sql)

        sa.event.listen(engine, "before_cursor_execute", _capture)
        try:
            deleted = store.prune_transient_activity_events(older_than_days=7, batch_size=500, max_batches=10)
        finally:
            sa.event.remove(engine, "before_cursor_execute", _capture)

        assert deleted == 15
        # Window 1 matches the 10 old rows + 490 recent rows; window 2 has 500 recent rows (> cutoff + 24h)
        # and early-stops instead of scanning windows 3 and 4.
        assert len(c1_delta_selects) == 2

        with engine.connect() as c:
            remaining_c1_recent = c.execute(
                select(sa.func.count()).where(
                    conversation_activity_events.c.turn_id == recent_t1,
                    conversation_activity_events.c.event_type == "assistant.delta",
                )
            ).scalar_one()
            remaining_c2_old = c.execute(
                select(sa.func.count()).where(
                    conversation_activity_events.c.turn_id == backdated_t2,
                    conversation_activity_events.c.event_type == "assistant.delta",
                )
            ).scalar_one()
        assert remaining_c1_recent == 1600
        assert remaining_c2_old == 0
    finally:
        engine.dispose()


def test_prune_uses_conv_type_id_index_reads_outside_write_tx_and_chunks_micro_batches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _make_file_engine(tmp_path, "plan.db")
    try:
        store = PostgresChatStore(engine)
        now = datetime.now(UTC)
        old_ts = now - timedelta(days=10)
        cid, old_tid = _create_settled_turn(
            store, engine, user_id="u1", conversation_id=None, idempotency_key="plan-1", state="cancelled", finished_at=old_ts
        )
        rows = [
            _activity_row(f"p-delta-{i}", cid, old_tid, 10 + i, "assistant.delta", old_ts)
            for i in range(650)
        ]
        with engine.begin() as c:
            c.execute(insert(conversation_activity_events), rows)

        # Populate sqlite_stat1 so the planner sees realistic statistics too.
        assert optimize_database(engine).ok is True

        executed: list[tuple[str, object, bool]] = []
        sleep_calls: list[float] = []
        monkeypatch.setattr(prune_mod.time, "sleep", lambda seconds: sleep_calls.append(seconds))

        in_write_tx = {"active": False}

        def _capture(_conn, _cursor, statement, parameters, _context, _executemany):
            sql = " ".join(statement.split())
            upper = sql.upper()
            if upper.startswith("BEGIN IMMEDIATE"):
                in_write_tx["active"] = True
            executed.append((sql, parameters, in_write_tx["active"]))

        def _clear_tx(_conn):
            in_write_tx["active"] = False

        sa.event.listen(engine, "before_cursor_execute", _capture)
        sa.event.listen(engine, "commit", _clear_tx)
        sa.event.listen(engine, "rollback", _clear_tx)
        try:
            deleted = store.prune_transient_activity_events(older_than_days=7, batch_size=2000, max_batches=10)
        finally:
            sa.event.remove(engine, "before_cursor_execute", _capture)
            sa.event.remove(engine, "commit", _clear_tx)
            sa.event.remove(engine, "rollback", _clear_tx)

        assert deleted == 650

        activity_selects = [
            (sql, params, write_active)
            for sql, params, write_active in executed
            if sql.upper().startswith("SELECT") and "conversation_activity_events" in sql
        ]
        assert activity_selects
        # Every SELECT on conversation_activity_events must run outside any write transaction
        # and use ix_conversation_activity_conv_type_id without table scan or temp B-tree.
        with engine.connect() as c:
            for sql, params, write_active in activity_selects:
                assert write_active is False, f"SELECT ran inside write tx: {sql}"
                plan_rows = c.exec_driver_sql(f"EXPLAIN QUERY PLAN {sql}", params).all()
                plan_text = " | ".join(str(r[-1]) for r in plan_rows)
                assert "SEARCH conversation_activity_events USING INDEX ix_conversation_activity_conv_type_id" in plan_text, plan_text
                assert "SCAN conversation_activity_events" not in plan_text, plan_text
                assert "USE TEMP B-TREE" not in plan_text, plan_text

        # 650 rows deleted in 2 micro-batches (500 + 150) inside BEGIN IMMEDIATE with a yield between them.
        delete_stmts = [
            (sql, params, write_active)
            for sql, params, write_active in executed
            if sql.upper().startswith("DELETE FROM CONVERSATION_ACTIVITY_EVENTS")
        ]
        assert len(delete_stmts) == 2
        assert all(write_active for _, _, write_active in delete_stmts)
        chunk_sizes = [len(params) for _, params, _ in delete_stmts]
        assert chunk_sizes == [500, 150]
        assert sleep_calls == [pytest.approx(prune_mod.PRUNE_SQLITE_YIELD_SECONDS)]
    finally:
        engine.dispose()


def test_prune_handles_transient_sqlite_lock_without_raising(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    db_file = tmp_path / "locked.db"
    engine = _make_file_engine(tmp_path, "locked.db")
    try:
        store = PostgresChatStore(engine)
        old_ts = datetime.now(UTC) - timedelta(days=10)
        cid, old_tid = _create_settled_turn(
            store, engine, user_id="u1", conversation_id=None, idempotency_key="lock-1", state="completed", finished_at=old_ts
        )
        with engine.begin() as c:
            c.execute(
                insert(conversation_activity_events),
                [_activity_row(f"lk-{i}", cid, old_tid, 10 + i, "assistant.delta", old_ts) for i in range(5)],
            )

        monkeypatch.setattr(prune_mod, "PRUNE_SQLITE_BUSY_TIMEOUT_MS", 50)
        blocker = sqlite3.connect(db_file.as_posix(), isolation_level=None)
        try:
            blocker.execute("BEGIN IMMEDIATE")
            with caplog.at_level(logging.WARNING, logger="agentos.conversations.chat"):
                deleted = store.prune_transient_activity_events(older_than_days=7, batch_size=10, max_batches=2)
            assert deleted == 0
            assert any("transient SQLite lock" in rec.message for rec in caplog.records)
        finally:
            blocker.execute("ROLLBACK")
            blocker.close()

        # Once the lock clears, the next run deletes all 5 rows cleanly.
        assert store.prune_transient_activity_events(older_than_days=7, batch_size=10, max_batches=2) == 5
    finally:
        engine.dispose()


def test_scheduler_initial_delay_and_background_prune_never_blocks_heartbeat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert scheduler_mod.PRUNE_INITIAL_DELAY_SECONDS == 180.0

    # 1. During initial startup window, run_scheduler_loop emits heartbeat without running prunes.
    engine = _make_file_engine(tmp_path, "sched_boot.db")
    try:
        prune_calls: list[str] = []
        monkeypatch.setattr(
            PostgresChatStore,
            "prune_transient_activity_events",
            lambda self, **kwargs: prune_calls.append("activity") or 0,
        )
        monkeypatch.setattr(
            scheduler_mod.PipelineStore,
            "prune",
            lambda self, *args, **kwargs: prune_calls.append("pipeline") or 0,
        )
        monkeypatch.setattr(
            scheduler_mod,
            "_maybe_run_pulse_cycles",
            lambda *args, **kwargs: False,
        )
        monkeypatch.setattr(
            scheduler_mod,
            "_maybe_flush_notifications",
            lambda *args, **kwargs: False,
        )
        monkeypatch.setattr(
            scheduler_mod,
            "_maybe_mirror_discord_chat",
            lambda *args, **kwargs: False,
        )
        monkeypatch.setattr(
            scheduler_mod,
            "_reconcile_pending_pulse_action_dispatches",
            lambda *args, **kwargs: [],
        )
        monkeypatch.setattr(
            scheduler_mod,
            "_maybe_run_instruction_lint",
            lambda *args, **kwargs: [],
        )

        stop_event = threading.Event()
        worker = threading.Thread(
            target=scheduler_mod.run_scheduler_loop,
            args=(stop_event,),
            kwargs={"engine": engine, "configure_logging": False, "poll_seconds": 0.05},
            daemon=True,
        )
        worker.start()
        time.sleep(0.2)
        stop_event.set()
        worker.join(timeout=2.0)
        assert not worker.is_alive()
        assert prune_calls == []
    finally:
        engine.dispose()

    # 2. _maybe_schedule_periodic_prunes runs on maintenance_executor without blocking caller
    #    and skips when Pulse or PRAGMA optimize is active.
    started = threading.Event()
    release = threading.Event()
    worker_threads: list[int] = []
    main_thread_id = threading.get_ident()

    class _SlowChatStore:
        def prune_transient_activity_events(self, *, batch_size: int, max_batches: int) -> int:
            worker_threads.append(threading.get_ident())
            started.set()
            release.wait(timeout=5.0)
            return 0

    pipeline_store = MagicMock()
    pulse_future: Future[object] = Future()
    optimize_future: Future[object] = Future()
    prune_state: dict[str, object] = {
        "future": None,
        "next_activity_prune_mono": 100.0,
        "next_pipeline_prune_mono": 100.0,
        "next_pulse_prune_mono": 100.0,
    }

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="test-maint") as executor:
        # Not due yet
        assert (
            scheduler_mod._maybe_schedule_periodic_prunes(
                engine,
                _SlowChatStore(),  # type: ignore[arg-type]
                pipeline_store,
                executor,
                prune_state,
                now_mono=50.0,
            )
            is False
        )
        # Skipped while Pulse cycle is in flight
        assert (
            scheduler_mod._maybe_schedule_periodic_prunes(
                engine,
                _SlowChatStore(),  # type: ignore[arg-type]
                pipeline_store,
                executor,
                prune_state,
                now_mono=200.0,
                pulse_state={"future": pulse_future},
            )
            is False
        )
        # Skipped while PRAGMA optimize is in flight
        assert (
            scheduler_mod._maybe_schedule_periodic_prunes(
                engine,
                _SlowChatStore(),  # type: ignore[arg-type]
                pipeline_store,
                executor,
                prune_state,
                now_mono=200.0,
                optimize_state={"future": optimize_future},
            )
            is False
        )

        # Submitted asynchronously without blocking caller
        t0 = time.monotonic()
        submitted = scheduler_mod._maybe_schedule_periodic_prunes(
            engine,
            _SlowChatStore(),  # type: ignore[arg-type]
            pipeline_store,
            executor,
            prune_state,
            now_mono=200.0,
            pulse_state={"future": None},
            optimize_state={"future": None},
        )
        elapsed = time.monotonic() - t0
        assert submitted is True
        assert elapsed < 0.5
        assert started.wait(timeout=2.0)

        # While prune is running, neither another prune nor PRAGMA optimize is submitted.
        assert (
            scheduler_mod._maybe_schedule_periodic_prunes(
                engine,
                _SlowChatStore(),  # type: ignore[arg-type]
                pipeline_store,
                executor,
                prune_state,
                now_mono=201.0,
            )
            is False
        )
        opt_state: dict[str, object] = {"future": None, "next_run_mono": 0.0}
        assert (
            scheduler_mod._maybe_optimize_database(
                engine,
                executor,
                opt_state,
                now_mono=201.0,
                prune_state=prune_state,
            )
            is False
        )

        release.set()
        in_flight = prune_state["future"]
        assert isinstance(in_flight, Future)
        in_flight.result(timeout=5.0)

        # Next tick collects completion and advances schedules without resubmitting.
        assert (
            scheduler_mod._maybe_schedule_periodic_prunes(
                engine,
                _SlowChatStore(),  # type: ignore[arg-type]
                pipeline_store,
                executor,
                prune_state,
                now_mono=202.0,
            )
            is False
        )
        assert prune_state["future"] is None
        assert float(prune_state["next_activity_prune_mono"]) == pytest.approx(
            200.0 + scheduler_mod.ACTIVITY_PRUNE_IDLE_INTERVAL_SECONDS
        )
        assert float(prune_state["next_pipeline_prune_mono"]) == pytest.approx(
            200.0 + scheduler_mod.PIPELINE_PRUNE_INTERVAL_SECONDS
        )
        assert float(prune_state["next_pulse_prune_mono"]) == pytest.approx(
            200.0 + scheduler_mod.PULSE_EVENT_PRUNE_INTERVAL_SECONDS
        )
        assert worker_threads and worker_threads[0] != main_thread_id


def test_scheduler_prune_helpers_recover_from_transient_sqlite_lock(caplog: pytest.LogCaptureFixture) -> None:
    lock_err = OperationalError("DELETE ...", {}, Exception("database is locked"))

    chat_store = MagicMock()
    chat_store.prune_transient_activity_events.side_effect = lock_err
    pipeline_store = MagicMock()
    pipeline_store.prune.side_effect = lock_err

    with caplog.at_level(logging.WARNING, logger="agentos.workers.scheduler"):
        next_act = scheduler_mod._maybe_prune_activity_events(chat_store, now_mono=100.0, next_prune_mono=0.0)
        next_pipe = scheduler_mod._maybe_prune_pipeline_runs(pipeline_store, now_mono=100.0, next_prune_mono=0.0)

    assert next_act == pytest.approx(100.0 + scheduler_mod.ACTIVITY_PRUNE_BACKLOG_INTERVAL_SECONDS)
    assert next_pipe == pytest.approx(100.0 + scheduler_mod.ACTIVITY_PRUNE_BACKLOG_INTERVAL_SECONDS)
    assert any("activity event prune skipped" in rec.message for rec in caplog.records)
    assert any("pipeline run prune skipped" in rec.message for rec in caplog.records)
