"""SQLite engine configuration for the local, single-user Orin runtime."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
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


# ``PRAGMA analysis_limit`` bounds how many rows ANALYZE samples per index, which keeps the
# statistics pass to a few milliseconds per table even on multi-GB tables (SQLite docs recommend 100-1000).
OPTIMIZE_ANALYSIS_LIMIT = 400
# Re-run the planner statistics pass this often in a long-lived process (see ``workers.scheduler``).
OPTIMIZE_INTERVAL_SECONDS = 6 * 3600.0

_LOGGER = logging.getLogger("agentos.persistence.sqlite")


@dataclass(frozen=True)
class OptimizeResult:
    """Outcome of ``optimize_database``; never raised, so a busy database cannot break boot."""

    ok: bool
    elapsed_ms: float
    analyzed_tables: int | None = None
    error: str | None = None


def optimize_database(engine: Engine, *, analysis_limit: int = OPTIMIZE_ANALYSIS_LIMIT) -> OptimizeResult:
    """Refresh ``sqlite_stat1`` with ``PRAGMA optimize`` so the planner stops guessing between indexes.

    Without statistics SQLite cannot tell that ``user_id`` matches the whole table on a single-user
    install and may pick ``(user_id, id)`` over ``(conversation_id, id)``. ``PRAGMA optimize=0x10002``
    analyzes every table that has never been analyzed or whose size changed a lot (``0x10000`` = all
    tables, not only those this connection queried), and is a no-op otherwise. The sampled ANALYZE
    holds the write lock only for the short statistics write, and ``busy_timeout`` applies.
    Safe to call repeatedly and from a background thread.
    """
    started = time.perf_counter()
    if engine.dialect.name != "sqlite":
        return OptimizeResult(ok=True, elapsed_ms=0.0)
    try:
        with engine.connect() as connection:
            before = _stat_table_count(connection)
            connection.exec_driver_sql(f"PRAGMA analysis_limit={int(analysis_limit)}")
            try:
                connection.exec_driver_sql("PRAGMA optimize=0x10002")
            finally:
                connection.exec_driver_sql("PRAGMA analysis_limit=0")
            after = _stat_table_count(connection)
            connection.commit()
    except Exception as exc:  # noqa: BLE001 - statistics are an optimization, never a boot blocker
        elapsed = (time.perf_counter() - started) * 1000
        _LOGGER.warning("PRAGMA optimize failed after %.0f ms: %s", elapsed, exc)
        return OptimizeResult(ok=False, elapsed_ms=elapsed, error=f"{type(exc).__name__}: {exc}")
    elapsed = (time.perf_counter() - started) * 1000
    analyzed = None if before is None or after is None else max(0, after - before)
    _LOGGER.info("PRAGMA optimize finished in %.0f ms (newly analyzed tables: %s)", elapsed, analyzed)
    return OptimizeResult(ok=True, elapsed_ms=elapsed, analyzed_tables=analyzed)


def _stat_table_count(connection) -> int | None:  # noqa: ANN001
    """Number of distinct tables with a ``sqlite_stat1`` row, or ``None`` before the first ANALYZE."""
    try:
        row = connection.exec_driver_sql("SELECT count(DISTINCT tbl) FROM sqlite_stat1").first()
    except Exception:  # noqa: BLE001 - sqlite_stat1 does not exist until the first ANALYZE
        return 0
    return int(row[0]) if row is not None else 0


__all__ = [
    "OPTIMIZE_ANALYSIS_LIMIT",
    "OPTIMIZE_INTERVAL_SECONDS",
    "OptimizeResult",
    "create_local_engine",
    "optimize_database",
    "sqlite_url",
]
