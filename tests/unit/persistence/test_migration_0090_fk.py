"""Migration 0090 must not cascade-delete Pulse child rows on SQLite with FK enforcement on.

0090 recreates ``pulse_instances`` and ``pulse_objectives`` through Alembic batch mode. The
local runtime runs migrations with ``PRAGMA foreign_keys=ON``, so a table swap that issues a
``DROP TABLE`` on a parent would silently delete every ``ON DELETE CASCADE`` child.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, text

from agentos.persistence.postgres.migrate import (
    downgrade,
    sqlite_foreign_keys_suspended,
    upgrade,
)

REV_0089 = "0089_conversation_orin_pc"
REV_0090 = "0090_pulse_proactive_goals_and_cycle"

CHILD_TABLES = (
    "pulse_objectives",
    "pulse_initiatives",
    "pulse_observation_cursors",
    "pulse_events",
)


def _fk_engine(db_path: Path):
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


def _counts(engine) -> dict[str, int]:
    with engine.connect() as conn:
        return {
            table: int(conn.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar_one())
            for table in ("pulse_instances", *CHILD_TABLES)
        }


def _seed(engine) -> None:
    ts = datetime(2026, 12, 18, 9, 0, 0, tzinfo=UTC).isoformat()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO pulse_instances (pulse_id, user_id, slug, is_primary, display_name, "
                "created_at, updated_at) VALUES ('pulse_fk', 'local-user', 'main', 1, 'Pulse', :ts, :ts)"
            ),
            {"ts": ts},
        )
        conn.execute(
            text(
                "INSERT INTO pulse_objectives (objective_id, user_id, pulse_id, title, created_at, "
                "updated_at) VALUES ('obj_fk', 'local-user', 'pulse_fk', 'Meta Q4', :ts, :ts)"
            ),
            {"ts": ts},
        )
        conn.execute(
            text(
                "INSERT INTO pulse_initiatives (initiative_id, user_id, pulse_id, kind, title, "
                "dedupe_key, created_at, updated_at) VALUES ('init_fk', 'local-user', 'pulse_fk', "
                "'proposal', 'Plano', 'dk-fk', :ts, :ts)"
            ),
            {"ts": ts},
        )
        conn.execute(
            text(
                "INSERT INTO pulse_observation_cursors (user_id, pulse_id, collector_name, cursor_json, "
                "updated_at) VALUES ('local-user', 'pulse_fk', 'conversations', '{}', :ts)"
            ),
            {"ts": ts},
        )
        conn.execute(
            text(
                "INSERT INTO pulse_events (user_id, pulse_id, event_type, payload_json, created_at) "
                "VALUES ('local-user', 'pulse_fk', 'pulse.cycle.completed', '{}', :ts)"
            ),
            {"ts": ts},
        )


def test_migration_0090_preserves_pulse_children_with_foreign_keys_on(tmp_path: Path) -> None:
    engine = _fk_engine(tmp_path / "orin_0090_fk.db")
    try:
        upgrade(engine, REV_0089)
        _seed(engine)
        before = _counts(engine)
        assert all(value == 1 for value in before.values()), before

        upgrade(engine, REV_0090)
        assert _counts(engine) == before

        downgrade(engine, REV_0089)
        assert _counts(engine) == before

        upgrade(engine, REV_0090)
        assert _counts(engine) == before

        # Pooled connections come back with enforcement on after the migration.
        with engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
    finally:
        engine.dispose()


def test_foreign_keys_are_off_during_and_restored_after_a_failed_migration(tmp_path: Path) -> None:
    engine = _fk_engine(tmp_path / "orin_fk_restore.db")
    try:
        with engine.connect() as conn:
            with pytest.raises(RuntimeError, match="boom"):
                with sqlite_foreign_keys_suspended(conn):
                    with conn.begin():
                        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 0
                        raise RuntimeError("boom")
            assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
    finally:
        engine.dispose()
