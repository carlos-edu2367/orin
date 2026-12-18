from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import logging
import os
from pathlib import Path
import sqlite3

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine, make_url


MIGRATIONS_PATH = Path(__file__).with_name("migrations")

log = logging.getLogger(__name__)


@contextmanager
def sqlite_foreign_keys_suspended(connection: Connection) -> Iterator[None]:
    """Run migrations on SQLite with foreign-key enforcement off, then restore it.

    Alembic batch mode rebuilds a table by copying it and dropping the original. With
    ``PRAGMA foreign_keys=ON`` that ``DROP TABLE`` deletes every ``ON DELETE CASCADE`` child
    row of the rebuilt table (SQLite's documented ALTER TABLE procedure requires FKs off).
    The pragma is a no-op inside a transaction, so it is switched before the caller opens
    one. When the revision changed, a ``foreign_key_check`` runs afterwards and violations
    are logged, never fatal, so legacy orphan rows cannot block an upgrade. Non-SQLite
    connections pass through. Only the ``Engine`` paths of ``upgrade``/``downgrade`` (and
    the launcher) use this; a caller passing its own ``Connection`` must do the same.
    """
    if connection.dialect.name != "sqlite":
        yield
        return
    was_enabled = bool(connection.exec_driver_sql("PRAGMA foreign_keys").scalar())
    revision_before = _sqlite_alembic_revision(connection)
    connection.commit()
    if was_enabled:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        still_enabled = bool(connection.exec_driver_sql("PRAGMA foreign_keys").scalar())
        connection.commit()
        if still_enabled:
            # The pragma is silently ignored inside an open transaction; migrating anyway
            # could cascade-delete child rows when a parent table is rebuilt.
            log.error("could not disable SQLite foreign keys before migrations (open transaction?)")
    try:
        yield
        if _sqlite_alembic_revision(connection) != revision_before:
            violations = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
            if violations:
                log.warning(
                    "SQLite foreign_key_check reported %d violation(s) after migrations; first: %s",
                    len(violations),
                    violations[0],
                )
        connection.commit()
    finally:
        try:
            if connection.in_transaction():
                connection.rollback()
            if was_enabled:
                connection.exec_driver_sql("PRAGMA foreign_keys=ON")
                connection.commit()
        except Exception:
            # Never hand a connection with foreign keys off back to the pool.
            log.exception("could not restore SQLite foreign keys after migrations")
            connection.invalidate()


def _sqlite_alembic_revision(connection: Connection) -> str | None:
    try:
        return connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar()
    except Exception:
        if connection.in_transaction():
            connection.rollback()
        return None


def backup_before_migration(bind: Engine | Connection | str, tag: str = "pre-0064") -> Path | None:
    """Create an atomic SQLite backup copy ``<db>.<tag>.bak`` before destructive migrations.

    Returns the backup path if ``bind`` targets an existing SQLite file, or ``None`` for
    in-memory SQLite / non-SQLite databases. Never overwrites an existing backup file.
    """
    if isinstance(bind, Engine):
        url = bind.url
    elif isinstance(bind, Connection):
        url = bind.engine.url
    else:
        url = make_url(str(bind))

    if not str(url.drivername or "").startswith("sqlite"):
        return None
    db_name = str(url.database or "").strip()
    if not db_name or db_name == ":memory:" or db_name.startswith("file::memory:"):
        return None

    db_path = Path(db_name)
    if not db_path.is_file():
        return None

    backup_path = Path(f"{db_path}.{tag}.bak")
    if backup_path.exists():
        return backup_path

    tmp_path = Path(f"{backup_path}.tmp")
    try:
        if tmp_path.exists():
            tmp_path.unlink()
        src = sqlite3.connect(str(db_path))
        try:
            dst = sqlite3.connect(str(tmp_path))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        os.replace(tmp_path, backup_path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
    return backup_path


def upgrade(bind: Engine | Connection | str, revision: str = "head") -> None:
    """Apply migrations explicitly; no adapter or Runtime path calls this."""
    from alembic import command
    from alembic.config import Config

    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_PATH))
    if isinstance(bind, Engine):
        with bind.connect() as connection, sqlite_foreign_keys_suspended(connection):
            with connection.begin():
                config.attributes["connection"] = connection
                command.upgrade(config, revision)
        return
    if isinstance(bind, Connection):
        config.attributes["connection"] = bind
    else:
        config.set_main_option("sqlalchemy.url", bind)
    command.upgrade(config, revision)


def downgrade(bind: Engine | Connection | str, revision: str = "base") -> None:
    """Revert migrations explicitly as an administrative operation."""
    from alembic import command
    from alembic.config import Config

    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_PATH))
    if isinstance(bind, Engine):
        with bind.connect() as connection, sqlite_foreign_keys_suspended(connection):
            with connection.begin():
                config.attributes["connection"] = connection
                command.downgrade(config, revision)
        return
    if isinstance(bind, Connection):
        config.attributes["connection"] = bind
    else:
        config.set_main_option("sqlalchemy.url", bind)
    command.downgrade(config, revision)


def ensure_agent_memories_active_hash_index(connection: Connection) -> None:
    """Recreate the expression-based partial unique index ``uq_agent_memories_active_hash``.

    SQLAlchemy's SQLite reflector ignores expression-based indexes, so any future migration
    that uses ``op.batch_alter_table("agent_memories")`` on SQLite must invoke this helper
    after the batch block to prevent silently dropping ``uq_agent_memories_active_hash``.
    """
    connection.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_memories_active_hash "
            "ON agent_memories ("
            "user_id, scope_type, scope_id, COALESCE(project_id, ''), COALESCE(agent_key, ''), text_hash"
            ") WHERE status = 'active'"
        )
    )


__all__ = [
    "MIGRATIONS_PATH",
    "backup_before_migration",
    "downgrade",
    "ensure_agent_memories_active_hash_index",
    "upgrade",
]
