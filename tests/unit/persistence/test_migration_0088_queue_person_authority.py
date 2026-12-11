"""Migration 0088_queue_person_authority (fase 2, rodada 3 do red team, R3-B1): SQLite upgrade, downgrade and repeat."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
import sqlalchemy as sa

ROOT = Path(__file__).resolve().parents[3]
MIGRATIONS_DIR = ROOT / "src" / "agentos" / "persistence" / "postgres" / "migrations"


def _config(url: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def _columns(engine: sa.Engine) -> set[str]:
    return {col["name"] for col in sa.inspect(engine).get_columns("conversation_input_queue")}


def _insert_row(engine: sa.Engine, queue_id: str, **extra: object) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    values = {
        "queue_id": queue_id, "conversation_id": "c1", "user_id": "u1", "content": "texto", "state": "pending",
        "origin": "pulse", "created_at": now, "updated_at": now, **extra,
    }
    names = ", ".join(values)
    params = ", ".join(f":{name}" for name in values)
    with engine.begin() as connection:
        connection.execute(sa.text(f"INSERT INTO conversation_input_queue ({names}) VALUES ({params})"), values)


def test_0088_adds_person_authority_defaulting_to_false_and_downgrades(tmp_path: Path) -> None:
    url = f"sqlite:///{(tmp_path / 'm0088.db').as_posix()}"
    cfg = _config(url)
    command.upgrade(cfg, "0087_agent_usage_cached_tokens")
    engine = sa.create_engine(url, future=True)
    try:
        assert "person_authority" not in _columns(engine)
        _insert_row(engine, "q-old")

        command.upgrade(cfg, "0088_queue_person_authority")
        assert "person_authority" in _columns(engine)
        _insert_row(engine, "q-new", person_authority=True)
        with engine.connect() as connection:
            rows = dict(connection.execute(sa.text(
                "SELECT queue_id, person_authority FROM conversation_input_queue ORDER BY queue_id"
            )).all())
        # A row from before the revision reads as without the authority; the marker survives a round trip.
        assert bool(rows["q-old"]) is False
        assert bool(rows["q-new"]) is True

        command.downgrade(cfg, "0087_agent_usage_cached_tokens")
        assert "person_authority" not in _columns(engine)
        with engine.connect() as connection:
            assert connection.execute(sa.text("SELECT count(*) FROM conversation_input_queue")).scalar() == 2

        command.upgrade(cfg, "0088_queue_person_authority")
        assert "person_authority" in _columns(engine)
        with engine.connect() as connection:
            assert connection.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == "0088_queue_person_authority"
    finally:
        engine.dispose()


def test_0088_is_idempotent_when_the_store_already_added_the_column(tmp_path: Path) -> None:
    from agentos.conversations.chat import PostgresChatStore

    url = f"sqlite:///{(tmp_path / 'm0088b.db').as_posix()}"
    cfg = _config(url)
    command.upgrade(cfg, "0087_agent_usage_cached_tokens")
    engine = sa.create_engine(url, future=True)
    try:
        PostgresChatStore(engine)  # the store self-patches the column at start
        assert "person_authority" in _columns(engine)
        command.upgrade(cfg, "0088_queue_person_authority")
        command.downgrade(cfg, "0087_agent_usage_cached_tokens")
        assert "person_authority" not in _columns(engine)
        command.downgrade(cfg, "0086_pulse_muse_experience")
        command.upgrade(cfg, "head")
        assert "person_authority" in _columns(engine)
    finally:
        engine.dispose()
