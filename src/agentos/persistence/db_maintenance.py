"""SQLite database size inspection and safe compaction (Etapa 3.25 / R-79)."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
import shutil
import sqlite3
from typing import Any

DB_SIZE_ALERT_BYTES = 500 * 1024 * 1024  # 500 MB
COMPACT_MIN_FREE_RATIO = 1.2


class DatabaseMaintenanceError(RuntimeError):
    """Base error for SQLite database maintenance failures."""


class DatabaseBusyError(DatabaseMaintenanceError):
    """Raised when SQLite is locked or WAL checkpoint reports busy != 0."""


class InsufficientDiskSpaceError(DatabaseMaintenanceError):
    """Raised when disk free space is below 1.2x the current database footprint."""


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0


def get_db_size_status(db_path: Path) -> dict[str, Any]:
    """Return byte sizes for main DB + WAL + SHM, free disk space, and >= 500 MB alert flag."""
    target = Path(db_path)
    wal_path = Path(f"{target}-wal")
    shm_path = Path(f"{target}-shm")
    db_bytes = _file_size(target)
    wal_bytes = _file_size(wal_path)
    shm_bytes = _file_size(shm_path)
    total_bytes = db_bytes + wal_bytes + shm_bytes
    parent = target.parent if target.parent.exists() else Path(".")
    try:
        free_bytes = int(shutil.disk_usage(parent).free)
    except OSError:
        free_bytes = 0
    required_free_bytes = int(total_bytes * COMPACT_MIN_FREE_RATIO)
    return {
        "path": str(target),
        "exists": target.is_file(),
        "db_bytes": db_bytes,
        "wal_bytes": wal_bytes,
        "shm_bytes": shm_bytes,
        "total_bytes": total_bytes,
        "free_bytes": free_bytes,
        "required_free_bytes": required_free_bytes,
        "has_enough_space": free_bytes >= required_free_bytes,
        "alert_threshold_bytes": DB_SIZE_ALERT_BYTES,
        "alert": total_bytes >= DB_SIZE_ALERT_BYTES,
    }


def compact_database(
    db_path: Path,
    *,
    prune_activity_before: datetime | None = None,
) -> dict[str, Any]:
    """Safely checkpoint WAL, optionally prune old activity rows, VACUUM, and verify integrity.

    Raises:
        FileNotFoundError: if ``db_path`` does not exist.
        InsufficientDiskSpaceError: if free space < 1.2x current DB footprint.
        DatabaseBusyError: if WAL checkpoint reports ``busy != 0`` or SQLite returns locked/busy.
    """
    target = Path(db_path)
    if not target.is_file():
        raise FileNotFoundError(f"Banco SQLite não encontrado: {target}")

    before = get_db_size_status(target)
    if before["total_bytes"] > 0 and not before["has_enough_space"]:
        raise InsufficientDiskSpaceError(
            "Espaço livre insuficiente para compactar o banco "
            f"(disponível: {before['free_bytes']} bytes, mínimo necessário: {before['required_free_bytes']} bytes)."
        )

    pruned_rows = 0
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(target), timeout=2.0, isolation_level=None)
        conn.execute("PRAGMA busy_timeout = 2000")

        if prune_activity_before is not None:
            cutoff = (
                prune_activity_before
                if prune_activity_before.tzinfo is not None
                else prune_activity_before.replace(tzinfo=UTC)
            )
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='conversation_activity_events'"
            ).fetchone()
            if has_table is not None:
                cur = conn.execute(
                    "DELETE FROM conversation_activity_events WHERE created_at < ?",
                    (cutoff.isoformat(),),
                )
                pruned_rows = max(0, int(cur.rowcount or 0))

        checkpoint = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if checkpoint is not None and int(checkpoint[0] or 0) != 0:
            raise DatabaseBusyError(
                "O banco SQLite está em uso por outro processo. Feche o Orin e execute `orin db compact`."
            )

        conn.execute("VACUUM")
        integrity_row = conn.execute("PRAGMA integrity_check").fetchone()
        integrity_result = str(integrity_row[0]).strip().lower() if integrity_row else ""
        if integrity_result != "ok":
            raise DatabaseMaintenanceError(f"PRAGMA integrity_check falhou: {integrity_result!r}")
    except DatabaseMaintenanceError:
        raise
    except sqlite3.OperationalError as exc:
        msg = str(exc).lower()
        if "locked" in msg or "busy" in msg:
            raise DatabaseBusyError(
                "O banco SQLite está bloqueado no momento. Feche o Orin e execute `orin db compact`."
            ) from exc
        raise DatabaseMaintenanceError(f"Falha ao compactar o banco SQLite: {exc}") from exc
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    after = get_db_size_status(target)
    return {
        "ok": True,
        "path": str(target),
        "before_bytes": before["total_bytes"],
        "after_bytes": after["total_bytes"],
        "reclaimed_bytes": max(0, int(before["total_bytes"]) - int(after["total_bytes"])),
        "pruned_rows": pruned_rows,
        "integrity_ok": True,
        "alert": after["alert"],
    }


__all__ = [
    "COMPACT_MIN_FREE_RATIO",
    "DB_SIZE_ALERT_BYTES",
    "DatabaseBusyError",
    "DatabaseMaintenanceError",
    "InsufficientDiskSpaceError",
    "compact_database",
    "get_db_size_status",
]
