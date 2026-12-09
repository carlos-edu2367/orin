"""Alembic 0087_agent_usage_cached_tokens: ``conversation_agent_usage.cached_input_tokens`` (SQLite live, idempotent, downgrade)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = ROOT / "alembic.ini"
MIGRATIONS_DIR = ROOT / "src" / "agentos" / "persistence" / "postgres" / "migrations"
PREVIOUS = "0086_pulse_muse_experience"
THIS = "0087_agent_usage_cached_tokens"


def _config(url: str) -> Config:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def _columns(engine: sa.Engine) -> dict[str, dict[str, object]]:
    return {col["name"]: col for col in sa.inspect(engine).get_columns("conversation_agent_usage")}


def test_0087_follows_0086_and_is_a_single_head() -> None:
    script = ScriptDirectory.from_config(_config("sqlite://"))
    revision = script.get_revision(THIS)
    assert revision is not None and revision.down_revision == PREVIOUS
    assert len(script.get_heads()) == 1  # the chain stays linear (later migrations may extend it)


def test_0087_adds_the_column_keeps_old_rows_and_downgrades(tmp_path: Path) -> None:
    url = f"sqlite:///{(tmp_path / 'migration_0087.db').as_posix()}"
    cfg = _config(url)
    command.upgrade(cfg, PREVIOUS)
    engine = sa.create_engine(url, future=True)
    now = datetime.now(UTC).replace(tzinfo=None)
    try:
        assert "cached_input_tokens" not in _columns(engine)
        with engine.begin() as conn:  # a row written before the migration (no cache column)
            conn.execute(sa.text(
                "INSERT INTO conversation_agent_usage (conversation_id, agent_id, user_id, provider, model_id, "
                "input_tokens, output_tokens, total_tokens, usage_reported, updated_at) "
                "VALUES ('c1', 'main', 'u1', 'anthropic', 'm', 100, 20, 120, 1, :now)"
            ), {"now": now})

        command.upgrade(cfg, THIS)
        columns = _columns(engine)
        assert "cached_input_tokens" in columns and columns["cached_input_tokens"]["nullable"] is True
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT cached_input_tokens, input_tokens FROM conversation_agent_usage")).one() == (0, 100)

        command.upgrade(cfg, THIS)  # idempotent: running it again changes nothing
        assert "cached_input_tokens" in _columns(engine)

        command.downgrade(cfg, PREVIOUS)
        assert "cached_input_tokens" not in _columns(engine)
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT input_tokens FROM conversation_agent_usage")).scalar() == 100

        command.upgrade(cfg, THIS)  # and it climbs again after a downgrade
        assert "cached_input_tokens" in _columns(engine)
    finally:
        engine.dispose()
