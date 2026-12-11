"""Migration 0089_conversation_orin_pc: SQLite upgrade, downgrade, repeat and idempotency."""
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


def _columns(engine: sa.Engine, table: str) -> set[str]:
    return {col["name"] for col in sa.inspect(engine).get_columns(table)}


def _insert_conversation(engine: sa.Engine, conversation_id: str, **extra: object) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    values = {
        "conversation_id": conversation_id,
        "user_id": "u1",
        "title": "Conversa",
        "provider": "openai",
        "model_id": "gpt-4o",
        "state": "completed",
        "mode": "chat",
        "permission_mode": "ask_permissions",
        "created_at": now,
        "updated_at": now,
        **extra,
    }
    names = ", ".join(values)
    params = ", ".join(f":{name}" for name in values)
    with engine.begin() as connection:
        connection.execute(sa.text(f"INSERT INTO conversations ({names}) VALUES ({params})"), values)


def _insert_message(engine: sa.Engine, message_id: str, conversation_id: str, seq: int, **extra: object) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    values = {
        "message_id": message_id,
        "conversation_id": conversation_id,
        "user_id": "u1",
        "role": "user",
        "content": "oi",
        "sequence": seq,
        "status": "completed",
        "retryable": False,
        "created_at": now,
        "updated_at": now,
        **extra,
    }
    names = ", ".join(values)
    params = ", ".join(f":{name}" for name in values)
    with engine.begin() as connection:
        connection.execute(sa.text(f"INSERT INTO conversation_messages ({names}) VALUES ({params})"), values)


def test_0089_adds_orin_pc_columns_and_downgrades_cleanly(tmp_path: Path) -> None:
    url = f"sqlite:///{(tmp_path / 'm0089.db').as_posix()}"
    cfg = _config(url)
    command.upgrade(cfg, "0088_queue_person_authority")
    engine = sa.create_engine(url, future=True)
    try:
        assert "orin_pc_linked" not in _columns(engine, "conversations")
        assert "orin_pc_context" not in _columns(engine, "conversation_messages")
        _insert_conversation(engine, "c-old")
        _insert_message(engine, "m-old", "c-old", 1)

        command.upgrade(cfg, "0089_conversation_orin_pc")
        assert "orin_pc_linked" in _columns(engine, "conversations")
        assert "orin_pc_context" in _columns(engine, "conversation_messages")

        _insert_conversation(engine, "c-new", orin_pc_linked=True)
        _insert_message(engine, "m-new", "c-new", 1, orin_pc_context="<orin_pc_context>ok</orin_pc_context>")

        with engine.connect() as connection:
            conv_rows = dict(
                connection.execute(
                    sa.text("SELECT conversation_id, orin_pc_linked FROM conversations ORDER BY conversation_id")
                ).all()
            )
            msg_rows = dict(
                connection.execute(
                    sa.text("SELECT message_id, orin_pc_context FROM conversation_messages ORDER BY message_id")
                ).all()
            )
        assert bool(conv_rows["c-old"]) is False
        assert bool(conv_rows["c-new"]) is True
        assert msg_rows["m-old"] is None
        assert msg_rows["m-new"] == "<orin_pc_context>ok</orin_pc_context>"

        command.downgrade(cfg, "0088_queue_person_authority")
        assert "orin_pc_linked" not in _columns(engine, "conversations")
        assert "orin_pc_context" not in _columns(engine, "conversation_messages")
        with engine.connect() as connection:
            assert connection.execute(sa.text("SELECT count(*) FROM conversations")).scalar() == 2
            assert connection.execute(sa.text("SELECT count(*) FROM conversation_messages")).scalar() == 2

        command.upgrade(cfg, "0089_conversation_orin_pc")
        assert "orin_pc_linked" in _columns(engine, "conversations")
        assert "orin_pc_context" in _columns(engine, "conversation_messages")
        with engine.connect() as connection:
            assert (
                connection.execute(sa.text("SELECT version_num FROM alembic_version")).scalar()
                == "0089_conversation_orin_pc"
            )
    finally:
        engine.dispose()


def test_0089_is_idempotent_when_store_already_added_columns(tmp_path: Path) -> None:
    from agentos.conversations.chat import PostgresChatStore

    url = f"sqlite:///{(tmp_path / 'm0089b.db').as_posix()}"
    cfg = _config(url)
    command.upgrade(cfg, "0088_queue_person_authority")
    engine = sa.create_engine(url, future=True)
    try:
        PostgresChatStore(engine)
        assert "orin_pc_linked" in _columns(engine, "conversations")
        assert "orin_pc_context" in _columns(engine, "conversation_messages")

        command.upgrade(cfg, "0089_conversation_orin_pc")
        command.downgrade(cfg, "0088_queue_person_authority")
        assert "orin_pc_linked" not in _columns(engine, "conversations")
        assert "orin_pc_context" not in _columns(engine, "conversation_messages")

        command.upgrade(cfg, "head")
        assert "orin_pc_linked" in _columns(engine, "conversations")
        assert "orin_pc_context" in _columns(engine, "conversation_messages")
    finally:
        engine.dispose()
