"""SQLite engine configuration for the local, single-user Orin runtime."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine

from agentos import fast_json


def sqlite_url(path: Path) -> str:
    """Return an absolute SQLite URL without relying on the current directory."""
    return f"sqlite+pysqlite:///{path.resolve().as_posix()}"


def create_local_engine(database_url: str) -> Engine:
    """Create the runtime engine and apply the local durability invariants."""
    if not database_url.startswith("sqlite"):
        raise ValueError("The local Orin runtime requires a SQLite DATABASE_URL.")
    pool_kwargs: dict[str, int] = (
        {}
        if ":memory:" in database_url or database_url in ("sqlite://", "sqlite+pysqlite://")
        else {"pool_size": 32, "max_overflow": 64, "pool_timeout": 60}
    )
    engine = create_engine(
        database_url,
        future=True,
        pool_pre_ping=False,
        json_serializer=fast_json.dumps_str,
        json_deserializer=fast_json.loads,
        connect_args={"check_same_thread": False, "timeout": 30},
        **pool_kwargs,
    )

    @event.listens_for(engine, "connect")
    def configure_sqlite(connection, _record) -> None:  # pragma: no cover - exercised by callers
        cursor = connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA wal_autocheckpoint=4000")
            cursor.execute("PRAGMA journal_size_limit=67108864")
            cursor.execute("PRAGMA temp_store=MEMORY")
            cursor.execute("PRAGMA cache_size=-32768")
        finally:
            cursor.close()

    return engine


__all__ = ["create_local_engine", "sqlite_url"]
