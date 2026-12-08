"""Unit tests for Alembic migration 0086_pulse_muse_experience (SQLite live + PostgreSQL offline --sql + optional live PG)."""

from __future__ import annotations

from datetime import UTC, datetime
import io
import os
from pathlib import Path
import re
import sqlite3

from alembic import command
from alembic.config import Config
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = ROOT / "alembic.ini"
MIGRATIONS_DIR = ROOT / "src" / "agentos" / "persistence" / "postgres" / "migrations"


def _make_alembic_config(url: str, *, output_buffer: io.StringIO | None = None) -> Config:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", url)
    if output_buffer is not None:
        cfg.output_buffer = output_buffer
    return cfg


def test_migration_0086_sqlite_full_roundtrip(tmp_path: Path) -> None:
    """Live SQLite: upgrade 0085 -> 0086, insert real data, verify constraints/defaults, downgrade -> 0085, re-upgrade -> 0086."""
    db_path = tmp_path / "migration_0086.db"
    url = f"sqlite:///{db_path.as_posix()}"
    cfg = _make_alembic_config(url)

    # 1. Upgrade up to 0085, then 0086
    command.upgrade(cfg, "0085_discord_multi_pulse_and_mobile_push")
    command.upgrade(cfg, "0086_pulse_muse_experience")

    engine = sa.create_engine(url, future=True)
    now = datetime.now(UTC).replace(tzinfo=None)
    try:
        inspector = sa.inspect(engine)
        assert inspector.has_table("pulse_action_resolutions")

        msg_cols = {c["name"] for c in inspector.get_columns("conversation_messages")}
        assert "metadata_json" in msg_cols

        inst_cols = {c["name"] for c in inspector.get_columns("pulse_instances")}
        assert {"feed_instructions", "feed_instructions_dismissed"} <= inst_cols

        obj_cols = {c["name"] for c in inspector.get_columns("pulse_objectives")}
        assert {
            "category",
            "cadence_minutes",
            "last_checked_at",
            "next_check_at",
            "last_check_summary",
            "last_check_status",
            "last_check_evidence_json",
            "tracking_config_json",
        } <= obj_cols
        obj_indexes = {idx["name"] for idx in inspector.get_indexes("pulse_objectives")}
        assert "ix_pulse_objectives_due_check" in obj_indexes

        init_cols = {c["name"] for c in inspector.get_columns("pulse_initiatives")}
        assert "metadata_json" in init_cols

        res_indexes = {idx["name"] for idx in inspector.get_indexes("pulse_action_resolutions")}
        assert "ix_pulse_action_resolutions_dispatch_pending" in res_indexes
        assert "ix_pulse_action_resolutions_user_pulse" in res_indexes

        # 2. Insert real data exercising every new column, default, and constraint
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO pulse_instances (pulse_id, user_id, slug, is_primary, display_name, "
                    "feed_instructions, feed_instructions_dismissed, created_at, updated_at) "
                    "VALUES (:pid, :uid, 'main', 1, 'Pulse', :fi, 1, :now, :now)"
                ),
                {"pid": "pulse_1", "uid": "u1", "fi": "Direct tech feed", "now": now},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO pulse_objectives (objective_id, user_id, pulse_id, title, category, "
                    "cadence_minutes, last_check_status, last_check_summary, last_check_evidence_json, "
                    "tracking_config_json, created_at, updated_at) "
                    "VALUES (:oid, :uid, :pid, 'Track apartment', 'interests', 360, 'partial', "
                    "'Internal checked', '[{\"source\":\"conversations\"}]', '{\"sources\":[\"Instagram\"]}', :now, :now)"
                ),
                {"oid": "obj_1", "uid": "u1", "pid": "pulse_1", "now": now},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO pulse_initiatives (initiative_id, user_id, pulse_id, kind, state, urgency, "
                    "title, dedupe_key, metadata_json, created_at, updated_at) "
                    "VALUES (:iid, :uid, :pid, 'feed_item', 'ready', 'digest', 'Feed Title', 'dk_feed_1', "
                    ":meta, :now, :now)"
                ),
                {
                    "iid": "init_feed_1",
                    "uid": "u1",
                    "pid": "pulse_1",
                    "meta": '{"version":1,"content_hash":"abc"}',
                    "now": now,
                },
            )
            conn.execute(
                sa.text(
                    "INSERT INTO conversation_messages (message_id, conversation_id, user_id, role, content, "
                    "sequence, status, retryable, metadata_json, created_at, updated_at) "
                    "VALUES ('msg_1', 'conv_1', 'u1', 'assistant', 'Hi', 1, 'completed', 0, "
                    "'{\"proactive_actions\":{\"action_group_id\":\"grp_1\"}}', :now, :now)"
                ),
                {"now": now},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO pulse_action_resolutions (resolution_id, user_id, pulse_id, message_id, "
                    "group_id, option_id, lease_token, status, created_at, updated_at) "
                    "VALUES ('res_1', 'u1', 'pulse_1', 'msg_1', 'grp_1', 'opt_1', 'tok_1', 'dispatch_pending', :now, :now)"
                ),
                {"now": now},
            )

        # Verify defaults: state_version == 1 and attempt_count == 1
        with engine.connect() as conn:
            row = conn.execute(
                sa.text(
                    "SELECT attempt_count, state_version, status FROM pulse_action_resolutions WHERE resolution_id = 'res_1'"
                )
            ).mappings().one()
            assert int(row["attempt_count"]) == 1
            assert int(row["state_version"]) == 1
            assert row["status"] == "dispatch_pending"

        # Verify UNIQUE(message_id, group_id) constraint
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "INSERT INTO pulse_action_resolutions (resolution_id, user_id, pulse_id, message_id, "
                        "group_id, option_id, lease_token, status, created_at, updated_at) "
                        "VALUES ('res_dup', 'u1', 'pulse_1', 'msg_1', 'grp_1', 'opt_2', 'tok_2', 'processing', :now, :now)"
                    ),
                    {"now": now},
                )

        # Verify CHECK constraint rejects invalid status
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "INSERT INTO pulse_action_resolutions (resolution_id, user_id, pulse_id, message_id, "
                        "group_id, option_id, lease_token, status, created_at, updated_at) "
                        "VALUES ('res_bad', 'u1', 'pulse_1', 'msg_2', 'grp_2', 'opt_1', 'tok_3', 'bogus', :now, :now)"
                    ),
                    {"now": now},
                )

        # 3. Downgrade 0086 -> 0085
        command.downgrade(cfg, "0085_discord_multi_pulse_and_mobile_push")

        inspector = sa.inspect(engine)
        assert not inspector.has_table("pulse_action_resolutions")
        assert "metadata_json" not in {c["name"] for c in inspector.get_columns("conversation_messages")}
        assert "metadata_json" not in {c["name"] for c in inspector.get_columns("pulse_initiatives")}
        assert "feed_instructions" not in {c["name"] for c in inspector.get_columns("pulse_instances")}
        assert "category" not in {c["name"] for c in inspector.get_columns("pulse_objectives")}

        # Verify feed_item was safely converted to discovery (zero data loss)
        with engine.connect() as conn:
            kind = conn.execute(
                sa.text("SELECT kind FROM pulse_initiatives WHERE initiative_id = 'init_feed_1'")
            ).scalar_one()
            assert kind == "discovery"

        # Verify old ck_pulse_initiatives_kind rejects feed_item again
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "INSERT INTO pulse_initiatives (initiative_id, user_id, pulse_id, kind, state, urgency, "
                        "title, dedupe_key, created_at, updated_at) "
                        "VALUES ('init_bad_kind', 'u1', 'pulse_1', 'feed_item', 'ready', 'digest', 'Bad', 'dk_bad', :now, :now)"
                    ),
                    {"now": now},
                )

        # 4. Re-upgrade 0085 -> 0086 (idempotent re-apply)
        command.upgrade(cfg, "0086_pulse_muse_experience")
        inspector = sa.inspect(engine)
        assert inspector.has_table("pulse_action_resolutions")
        assert "metadata_json" in {c["name"] for c in inspector.get_columns("pulse_initiatives")}
    finally:
        engine.dispose()


def test_migration_0086_postgresql_offline_sql_compilation() -> None:
    """Offline PostgreSQL --sql compilation for BOTH upgrade and downgrade without live DB connection (P1-2)."""
    pg_url = "postgresql+psycopg://orin:orin@localhost:5432/orin"

    up_buf = io.StringIO()
    up_cfg = _make_alembic_config(pg_url, output_buffer=up_buf)
    command.upgrade(
        up_cfg,
        "0085_discord_multi_pulse_and_mobile_push:0086_pulse_muse_experience",
        sql=True,
    )
    up_sql = up_buf.getvalue()

    assert "ALTER TABLE conversation_messages ADD COLUMN metadata_json TEXT" in up_sql
    assert "ALTER TABLE pulse_instances ADD COLUMN feed_instructions TEXT" in up_sql
    assert "feed_instructions_dismissed BOOLEAN DEFAULT false NOT NULL" in up_sql
    assert "CREATE TABLE pulse_action_resolutions" in up_sql
    assert "lease_token TEXT NOT NULL" in up_sql
    assert "attempt_count INTEGER DEFAULT '1' NOT NULL" in up_sql
    assert "state_version INTEGER DEFAULT '1' NOT NULL" in up_sql
    assert "'dispatch_pending'" in up_sql
    assert "TIMESTAMP WITH TIME ZONE" in up_sql
    assert "CREATE INDEX ix_pulse_action_resolutions_dispatch_pending" in up_sql
    assert "CREATE INDEX ix_pulse_objectives_due_check" in up_sql
    assert "DROP CONSTRAINT ck_pulse_initiatives_kind" in up_sql
    assert "ADD CONSTRAINT ck_pulse_initiatives_kind" in up_sql
    assert "'feed_item'" in up_sql
    assert "_alembic_tmp_" not in up_sql

    down_buf = io.StringIO()
    down_cfg = _make_alembic_config(pg_url, output_buffer=down_buf)
    command.downgrade(
        down_cfg,
        "0086_pulse_muse_experience:0085_discord_multi_pulse_and_mobile_push",
        sql=True,
    )
    down_sql = down_buf.getvalue()

    assert "DROP TABLE pulse_action_resolutions" in down_sql
    assert "UPDATE pulse_initiatives SET kind = 'discovery' WHERE kind = 'feed_item'" in down_sql
    assert "DROP CONSTRAINT ck_pulse_initiatives_kind" in down_sql
    assert "ADD CONSTRAINT ck_pulse_initiatives_kind" in down_sql
    assert "DROP COLUMN metadata_json" in down_sql
    assert "DROP COLUMN feed_instructions" in down_sql
    assert "_alembic_tmp_" not in down_sql


def test_migration_0086_sqlite_offline_sql_compilation_and_execution(tmp_path: Path) -> None:
    """Offline SQLite --sql compilation for upgrade and downgrade emits valid batch DDL with zero ADD/DROP CONSTRAINT."""
    db_path = tmp_path / "offline_sqlite_0086.db"
    sqlite_url = f"sqlite:///{db_path.as_posix()}"

    up_buf = io.StringIO()
    up_cfg = _make_alembic_config(sqlite_url, output_buffer=up_buf)
    command.upgrade(
        up_cfg,
        "0085_discord_multi_pulse_and_mobile_push:0086_pulse_muse_experience",
        sql=True,
    )
    up_sql = up_buf.getvalue()

    down_buf = io.StringIO()
    down_cfg = _make_alembic_config(sqlite_url, output_buffer=down_buf)
    command.downgrade(
        down_cfg,
        "0086_pulse_muse_experience:0085_discord_multi_pulse_and_mobile_push",
        sql=True,
    )
    down_sql = down_buf.getvalue()

    forbidden_alter = re.compile(
        r"ALTER\s+TABLE\s+\S+\s+(?:ADD|DROP)\s+CONSTRAINT\b",
        re.IGNORECASE,
    )
    assert not forbidden_alter.search(up_sql), f"SQLite offline upgrade emitted forbidden ALTER CONSTRAINT:\n{up_sql}"
    assert not forbidden_alter.search(down_sql), f"SQLite offline downgrade emitted forbidden ALTER CONSTRAINT:\n{down_sql}"
    assert "_alembic_tmp_pulse_objectives" in up_sql
    assert "_alembic_tmp_pulse_initiatives" in up_sql
    assert "CREATE TABLE pulse_action_resolutions" in up_sql
    assert "_alembic_tmp_pulse_initiatives" in down_sql
    assert "_alembic_tmp_pulse_objectives" in down_sql
    assert "DROP TABLE pulse_action_resolutions" in down_sql

    # Execute the generated offline SQL scripts directly on a real SQLite DB upgraded to 0085!
    live_cfg = _make_alembic_config(sqlite_url)
    command.upgrade(live_cfg, "0085_discord_multi_pulse_and_mobile_push")

    now_iso = datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ")
    raw_conn = sqlite3.connect(str(db_path))
    try:
        raw_conn.execute(
            "INSERT INTO pulse_instances (pulse_id, user_id, slug, is_primary, display_name, created_at, updated_at) "
            "VALUES ('pulse_off_1', 'u1', 'main', 1, 'Pulse', ?, ?)",
            (now_iso, now_iso),
        )
        raw_conn.execute(
            "INSERT INTO pulse_objectives (objective_id, user_id, pulse_id, title, created_at, updated_at) "
            "VALUES ('obj_off_1', 'u1', 'pulse_off_1', 'Meta offline', ?, ?)",
            (now_iso, now_iso),
        )
        raw_conn.execute(
            "INSERT INTO pulse_initiatives (initiative_id, user_id, pulse_id, kind, state, urgency, title, dedupe_key, created_at, updated_at) "
            "VALUES ('init_off_1', 'u1', 'pulse_off_1', 'discovery', 'ready', 'normal', 'Init offline', 'dk_off_1', ?, ?)",
            (now_iso, now_iso),
        )
        raw_conn.commit()

        # Apply offline UPGRADE SQL script directly in SQLite
        raw_conn.executescript(up_sql)

        # Verify new columns, tables, and CHECK constraints are enforced
        raw_conn.execute(
            "INSERT INTO pulse_initiatives (initiative_id, user_id, pulse_id, kind, state, urgency, title, dedupe_key, metadata_json, created_at, updated_at) "
            "VALUES ('init_off_feed', 'u1', 'pulse_off_1', 'feed_item', 'ready', 'digest', 'Feed offline', 'dk_off_feed', '{}', ?, ?)",
            (now_iso, now_iso),
        )
        raw_conn.commit()

        with pytest.raises(sqlite3.IntegrityError):
            raw_conn.execute(
                "UPDATE pulse_objectives SET category = 'invalid_cat' WHERE objective_id = 'obj_off_1'"
            )
            raw_conn.commit()
        raw_conn.rollback()

        # Apply offline DOWNGRADE SQL script directly in SQLite
        raw_conn.executescript(down_sql)

        # Verify feed_item was safely converted to discovery and table/columns removed
        row_kind = raw_conn.execute(
            "SELECT kind FROM pulse_initiatives WHERE initiative_id = 'init_off_feed'"
        ).fetchone()
        assert row_kind == ("discovery",)

        tbl = raw_conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='pulse_action_resolutions'"
        ).fetchone()
        assert tbl is None

        obj_cols = {r[1] for r in raw_conn.execute("PRAGMA table_info(pulse_objectives)").fetchall()}
        assert "category" not in obj_cols

        # Verify restored CHECK constraint rejects feed_item again
        with pytest.raises(sqlite3.IntegrityError):
            raw_conn.execute(
                "INSERT INTO pulse_initiatives (initiative_id, user_id, pulse_id, kind, state, urgency, title, dedupe_key, created_at, updated_at) "
                "VALUES ('init_off_bad', 'u1', 'pulse_off_1', 'feed_item', 'ready', 'digest', 'Bad', 'dk_off_bad', ?, ?)",
                (now_iso, now_iso),
            )
            raw_conn.commit()
    finally:
        raw_conn.close()


@pytest.mark.skipif(
    not os.environ.get("TEST_POSTGRES_URL"),
    reason="TEST_POSTGRES_URL not set; skipping live PostgreSQL migration roundtrip",
)
def test_migration_0086_live_postgresql_roundtrip() -> None:
    pg_url = os.environ["TEST_POSTGRES_URL"]
    cfg = _make_alembic_config(pg_url)
    command.upgrade(cfg, "0086_pulse_muse_experience")
    command.downgrade(cfg, "0085_discord_multi_pulse_and_mobile_push")
    command.upgrade(cfg, "0086_pulse_muse_experience")
