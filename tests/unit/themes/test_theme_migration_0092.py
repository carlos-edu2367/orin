"""Tests for Alembic migration 0092_user_themes (upgrade, idempotency, downgrade, re-upgrade)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

from agentos.persistence.postgres.migrate import downgrade, upgrade
from agentos.persistence.postgres.schema import (
    metadata,
    user_theme_css_approvals,
    user_theme_state,
)

PREV_REVISION = "0091_cli_provider_accounts"
TARGET_REVISION = "0092_user_themes"


def test_0092_user_themes_follows_0091_on_a_single_head_chain() -> None:
    cfg = Config()
    migrations_dir = (
        Path(__file__).resolve().parents[3]
        / "src"
        / "agentos"
        / "persistence"
        / "postgres"
        / "migrations"
    )
    cfg.set_main_option("script_location", str(migrations_dir))
    script = ScriptDirectory.from_config(cfg)

    assert len(script.get_heads()) == 1
    rev = script.get_revision(TARGET_REVISION)
    assert rev is not None
    assert rev.down_revision == PREV_REVISION


def test_0092_upgrade_empty_db_idempotent_downgrade_and_reupgrade(tmp_path: Path) -> None:
    db_path = tmp_path / "themes_0092.db"
    engine = create_engine(f"sqlite+pysqlite:///{db_path.as_posix()}")
    try:
        # 1. Upgrade from empty database to 0092
        upgrade(engine, TARGET_REVISION)

        with engine.connect() as conn:
            assert (
                conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
                == TARGET_REVISION
            )

        insp = inspect(engine)
        tables = set(insp.get_table_names())
        assert "user_theme_state" in tables
        assert "user_theme_css_approvals" in tables

        state_cols = {c["name"] for c in insp.get_columns("user_theme_state")}
        assert state_cols == set(user_theme_state.c.keys())
        assert state_cols == {
            "user_id",
            "general_ref",
            "chat_ref",
            "code_ref",
            "pulse_ref",
            "use_theme_layout",
            "revision",
            "updated_at",
        }
        assert insp.get_pk_constraint("user_theme_state")["constrained_columns"] == ["user_id"]

        approval_cols = {c["name"] for c in insp.get_columns("user_theme_css_approvals")}
        assert approval_cols == set(user_theme_css_approvals.c.keys())
        assert approval_cols == {
            "user_id",
            "theme_id",
            "css_sha256",
            "approved_at",
        }
        assert insp.get_pk_constraint("user_theme_css_approvals")["constrained_columns"] == [
            "user_id",
            "theme_id",
            "css_sha256",
        ]

        # Verify server defaults on user_theme_state
        now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=UTC)
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO user_theme_state (user_id, updated_at) "
                    "VALUES (:uid, :ts)"
                ),
                {"uid": "u-default", "ts": now.isoformat()},
            )
            row = conn.execute(
                text(
                    "SELECT use_theme_layout, revision, general_ref, chat_ref, code_ref, pulse_ref "
                    "FROM user_theme_state WHERE user_id = :uid"
                ),
                {"uid": "u-default"},
            ).mappings().one()
            assert bool(row["use_theme_layout"]) is True
            assert int(row["revision"]) == 0
            assert row["general_ref"] is None
            assert row["chat_ref"] is None
            assert row["code_ref"] is None
            assert row["pulse_ref"] is None

        # 2. Repeated upgrade is a safe no-op
        upgrade(engine, TARGET_REVISION)

        # 3. Downgrade removes only the two theme tables
        downgrade(engine, PREV_REVISION)
        with engine.connect() as conn:
            assert (
                conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
                == PREV_REVISION
            )
        insp_down = inspect(engine)
        tables_down = set(insp_down.get_table_names())
        assert "user_theme_state" not in tables_down
        assert "user_theme_css_approvals" not in tables_down
        assert "cli_provider_accounts" in tables_down

        # 4. Idempotent upgrade when tables already exist before Alembic runs 0092
        metadata.create_all(engine, tables=[user_theme_state, user_theme_css_approvals])
        upgrade(engine, TARGET_REVISION)
        with engine.connect() as conn:
            assert (
                conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
                == TARGET_REVISION
            )

        # 5. Clean downgrade and re-upgrade from 0091
        downgrade(engine, PREV_REVISION)
        upgrade(engine, TARGET_REVISION)
        insp_final = inspect(engine)
        assert {"user_theme_state", "user_theme_css_approvals"} <= set(
            insp_final.get_table_names()
        )
        assert {c["name"] for c in insp_final.get_columns("user_theme_state")} == set(
            user_theme_state.c.keys()
        )
        assert {c["name"] for c in insp_final.get_columns("user_theme_css_approvals")} == set(
            user_theme_css_approvals.c.keys()
        )
    finally:
        engine.dispose()
