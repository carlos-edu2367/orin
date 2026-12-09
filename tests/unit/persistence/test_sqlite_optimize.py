"""``PRAGMA optimize`` keeps the planner statistics fresh without ever blocking boot or the scheduler."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, insert

from agentos.persistence.postgres.schema import conversation_activity_events, metadata
from agentos.persistence.sqlite import (
    OPTIMIZE_ANALYSIS_LIMIT,
    OptimizeResult,
    create_local_engine,
    optimize_database,
    sqlite_url,
)
from agentos.workers import scheduler


def _stat_tables(engine) -> set[str]:  # noqa: ANN001
    with engine.connect() as connection:
        exists = connection.exec_driver_sql("SELECT 1 FROM sqlite_master WHERE name='sqlite_stat1'").first()
        if exists is None:
            return set()
        return {str(row[0]) for row in connection.exec_driver_sql("SELECT DISTINCT tbl FROM sqlite_stat1")}


def _seed_activity(engine, *, conversations: int = 30, per_conversation: int = 100) -> None:  # noqa: ANN001
    now = datetime.now(UTC)
    rows = []
    counter = 0
    for c in range(conversations):
        for i in range(per_conversation):
            counter += 1
            rows.append(
                {
                    "event_id": f"evt-{counter}",
                    "conversation_id": f"chat-{c}",
                    "user_id": "local-user",
                    "turn_id": f"turn-{c}",
                    "execution_id": f"exec-{c}",
                    "agent_id": "main",
                    "event_type": "tool.finished",
                    "sequence": i + 1,
                    "summary": "s",
                    "payload": {},
                    "visibility": "user",
                    "created_at": now,
                }
            )
    with engine.begin() as connection:
        connection.execute(insert(conversation_activity_events), rows)


def test_optimize_database_creates_statistics_and_reports_success(tmp_path: Path) -> None:
    engine = create_local_engine(sqlite_url(tmp_path / "orin.db"))
    try:
        metadata.create_all(engine)
        _seed_activity(engine)
        assert "conversation_activity_events" not in _stat_tables(engine)

        result = optimize_database(engine)

        assert isinstance(result, OptimizeResult)
        assert result.ok is True and result.error is None
        assert result.elapsed_ms >= 0
        assert "conversation_activity_events" in _stat_tables(engine)
        # analysis_limit is a per-connection knob: it must not leak into later connections as a cap.
        with engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA analysis_limit").scalar() in (0, None)
        # A second pass over unchanged tables is cheap and still succeeds.
        assert optimize_database(engine).ok is True
        assert OPTIMIZE_ANALYSIS_LIMIT == 400
    finally:
        engine.dispose()


def test_planner_prefers_the_conversation_index_once_statistics_exist(tmp_path: Path) -> None:
    engine = create_local_engine(sqlite_url(tmp_path / "orin.db"))
    try:
        metadata.create_all(engine)
        _seed_activity(engine)
        optimize_database(engine)
        with engine.connect() as connection:
            plan = " ".join(
                str(row[-1])
                for row in connection.exec_driver_sql(
                    "EXPLAIN QUERY PLAN SELECT id FROM conversation_activity_events "
                    "WHERE user_id = 'local-user' AND conversation_id = 'chat-3' ORDER BY id DESC LIMIT 400"
                )
            )
        assert "ix_conversation_activity_user_id_cursor" not in plan, plan
        assert "ix_conversation_activity_user_created" not in plan, plan
    finally:
        engine.dispose()


def test_optimize_database_never_raises_when_the_database_is_unreachable(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{(tmp_path / 'missing-dir' / 'orin.db').as_posix()}")
    result = optimize_database(engine)
    assert result.ok is False
    assert result.error
    engine.dispose()


def test_optimize_database_is_a_noop_on_other_dialects() -> None:
    class _Dialect:
        name = "postgresql"

    class _Engine:
        dialect = _Dialect()

    assert optimize_database(_Engine()).ok is True  # type: ignore[arg-type]


def test_scheduler_runs_optimize_at_start_then_only_every_interval(monkeypatch) -> None:  # noqa: ANN001
    calls: list[object] = []
    monkeypatch.setattr(scheduler, "optimize_database", lambda engine: calls.append(engine) or OptimizeResult(True, 1.0))
    state: dict[str, object] = {"future": None, "next_run_mono": 0.0}
    engine = object()
    with ThreadPoolExecutor(max_workers=1) as executor:
        assert scheduler._maybe_optimize_database(engine, executor, state, now_mono=1.0, interval_seconds=3600) is True  # type: ignore[arg-type]
        state["future"].result()  # type: ignore[union-attr]
        # Before the interval elapses nothing is submitted, even though the previous run finished.
        assert scheduler._maybe_optimize_database(engine, executor, state, now_mono=1800.0, interval_seconds=3600) is False  # type: ignore[arg-type]
        assert scheduler._maybe_optimize_database(engine, executor, state, now_mono=3602.0, interval_seconds=3600) is True  # type: ignore[arg-type]
        state["future"].result()  # type: ignore[union-attr]
    assert len(calls) == 2
