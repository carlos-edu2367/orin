"""The SQLite connection settings are a measured decision (see docs/plans/goal-v2/perf-relatorio.md, etapa 4)."""

from __future__ import annotations

from pathlib import Path

from agentos.persistence.sqlite import create_local_engine, sqlite_url


def test_local_engine_applies_the_measured_connection_settings(tmp_path: Path) -> None:
    engine = create_local_engine(sqlite_url(tmp_path / "orin.db"))
    try:
        with engine.connect() as connection:
            def pragma(name: str) -> object:
                return connection.exec_driver_sql(f"PRAGMA {name}").scalar()

            assert str(pragma("journal_mode")).lower() == "wal"
            assert pragma("foreign_keys") == 1
            # busy_timeout is the lock-wait budget of every writer: 30 s (the driver ``timeout`` matches).
            assert pragma("busy_timeout") == 30000
            assert pragma("synchronous") == 1  # NORMAL: durable enough under WAL, no fsync per commit
            assert pragma("temp_store") == 2  # MEMORY: ORDER BY / GROUP BY spills never touch the disk
            assert pragma("cache_size") == -32768  # 32 MiB of page cache per connection
            assert pragma("wal_autocheckpoint") == 4000
            assert pragma("journal_size_limit") == 64 * 1024 * 1024
            # mmap_size stays at SQLite's default (off): measured no gain on this workload (etapa 4).
            assert pragma("mmap_size") == 0
    finally:
        engine.dispose()
