"""Verified online SQLite backup and safe restore for local Orin migrations (Onda 2 / R-26)."""
from __future__ import annotations

from datetime import UTC, datetime
import json
import os
from pathlib import Path
import shutil
import sqlite3
from typing import Any, Callable

from sqlalchemy.engine.url import make_url

BACKUP_DIR_NAME = "backups"
MAX_BACKUPS_KEPT = 2
REQUIRED_FREE_SPACE_FACTOR = 1.2
BACKUP_FILENAME_PREFIX = "orin.db.pre-"


class DatabaseBackupError(RuntimeError):
    """Base error raised when a database backup or restore fails."""


class InsufficientSpaceForBackupError(DatabaseBackupError):
    """Raised when disk free space is below REQUIRED_FREE_SPACE_FACTOR * total database size."""


class BackupIntegrityError(DatabaseBackupError):
    """Raised when a backup fails ``PRAGMA integrity_check``."""


def sqlite_path_from_url(database_url: str) -> Path | None:
    """Parse a SQLAlchemy SQLite URL into a local ``Path``, or ``None`` for non-SQLite / in-memory URLs."""
    if not isinstance(database_url, str) or not database_url.strip():
        return None
    try:
        url = make_url(database_url.strip())
    except Exception:
        return None
    if not str(url.drivername).startswith("sqlite"):
        return None
    database = url.database
    if database in (None, "", ":memory:"):
        return None
    return Path(database)


def _has_user_tables(db_path: Path) -> bool:
    if not db_path.is_file() or db_path.stat().st_size == 0:
        return False
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
        try:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' LIMIT 1"
            ).fetchone()
            return row is not None
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def current_alembic_revision(db_path: Path) -> str | None:
    """Read ``alembic_version.version_num`` from ``db_path`` in read-only mode."""
    if not db_path.is_file() or db_path.stat().st_size == 0:
        return None
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
        try:
            row = conn.execute("SELECT version_num FROM alembic_version LIMIT 1").fetchone()
            return str(row[0]) if row and row[0] else None
        except sqlite3.OperationalError:
            return None
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def target_alembic_head(migrations_dir: Path) -> str:
    """Resolve the current Alembic head revision directly from ``migrations_dir`` (no CWD ``alembic.ini`` needed)."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config()
    config.set_main_option("script_location", str(migrations_dir))
    head = ScriptDirectory.from_config(config).get_current_head()
    if not head:
        raise DatabaseBackupError(f"Não foi possível determinar a revisão head de migrações em {migrations_dir}.")
    return str(head)


def database_total_bytes(db_path: Path) -> int:
    """Total size of ``db_path`` plus any active SQLite ``-wal`` and ``-shm`` sidecar files."""
    total = 0
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(f"{db_path}{suffix}")
        try:
            if candidate.is_file():
                total += candidate.stat().st_size
        except OSError:
            continue
    return total


def check_free_space(target_dir: Path, required_bytes: int) -> None:
    """Ensure ``target_dir`` has at least ``REQUIRED_FREE_SPACE_FACTOR * required_bytes`` free."""
    target_dir.mkdir(parents=True, exist_ok=True)
    needed = int(max(0, required_bytes) * REQUIRED_FREE_SPACE_FACTOR)
    free = shutil.disk_usage(target_dir).free
    if free < needed:
        free_mb = free / (1024 * 1024)
        needed_mb = needed / (1024 * 1024)
        raise InsufficientSpaceForBackupError(
            f"Espaço em disco insuficiente para fazer backup seguro do banco antes da migração: "
            f"disponível {free_mb:.1f} MB, necessário pelo menos {needed_mb:.1f} MB (1.2x do tamanho do banco)."
        )


def verify_sqlite_integrity(path: Path, *, quick: bool = False) -> None:
    """Run ``PRAGMA integrity_check`` (or ``quick_check``) on ``path`` and fail closed unless result is ``ok``."""
    if not path.is_file():
        raise BackupIntegrityError(f"Arquivo de backup ausente: {path}")
    try:
        conn = sqlite3.connect(str(path))
        try:
            rows = conn.execute("PRAGMA quick_check" if quick else "PRAGMA integrity_check").fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise BackupIntegrityError(f"Falha ao verificar integridade do backup {path.name}: {exc}") from exc
    if rows != [("ok",)]:
        detail = "; ".join(str(r[0]) for r in rows[:5]) if rows else "empty result"
        raise BackupIntegrityError(f"Backup {path.name} falhou na verificação de integridade: {detail}")


def backups_dir_for(db_path: Path) -> Path:
    return db_path.parent / BACKUP_DIR_NAME


def _meta_path_for(backup_path: Path) -> Path:
    return Path(f"{backup_path}.meta.json")


def _sanitize_version_tag(version: str | None) -> str:
    raw = str(version or "unknown").strip() or "unknown"
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in raw)
    return safe[:48] or "unknown"


def prune_old_backups(backups_dir: Path, *, keep: int = MAX_BACKUPS_KEPT) -> list[Path]:
    """Keep the newest ``keep`` valid ``.sqlite`` snapshots and remove older ones plus sidecar metadata."""
    if not backups_dir.is_dir():
        return []
    candidates = [
        p
        for p in backups_dir.iterdir()
        if p.is_file() and p.name.startswith(BACKUP_FILENAME_PREFIX) and p.name.endswith(".sqlite")
    ]
    candidates.sort(key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)
    removed: list[Path] = []
    for old in candidates[max(0, keep):]:
        try:
            old.unlink(missing_ok=True)
            removed.append(old)
        except OSError:
            pass
        try:
            _meta_path_for(old).unlink(missing_ok=True)
        except OSError:
            pass
    return removed


def create_verified_backup(
    db_path: Path,
    *,
    previous_version: str | None = None,
    previous_revision: str | None = None,
    progress_cb: Callable[[str], None] | None = None,
) -> Path:
    """Create a WAL-safe online backup via ``sqlite3.Connection.backup``, verify integrity, and rotate old backups."""
    if not db_path.is_file():
        raise DatabaseBackupError(f"Banco SQLite não encontrado para backup: {db_path}")

    target_dir = backups_dir_for(db_path)
    total_bytes = database_total_bytes(db_path)
    check_free_space(target_dir, total_bytes)

    version_tag = _sanitize_version_tag(previous_version)
    now = datetime.now(UTC)
    stamp = now.strftime("%Y%m%dT%H%M%S") + f"-{now.microsecond:06d}Z"
    final_name = f"{BACKUP_FILENAME_PREFIX}{version_tag}-{stamp}.sqlite"
    final_path = target_dir / final_name
    part_path = target_dir / f"{final_name}.part"

    def _report(message: str) -> None:
        # Progress is cosmetic: a failing reporter must never abort the backup.
        if progress_cb is None:
            return
        try:
            progress_cb(message)
        except Exception:
            pass

    # A copy cut in the middle (Orin closed during the update) is useless and as large as the database.
    for leftover in target_dir.glob(f"{BACKUP_FILENAME_PREFIX}*.sqlite.part*"):
        try:
            leftover.unlink(missing_ok=True)
        except OSError:
            pass

    _report("Fazendo backup de segurança do banco antes de atualizar...")
    last_pct = -1

    def _sqlite_progress(_status: int, remaining: int, total: int) -> None:
        nonlocal last_pct
        if total > 0:
            pct = int(((total - remaining) / total) * 100)
            if pct != last_pct:
                last_pct = pct
                _report(f"Fazendo backup de segurança do banco antes de atualizar... ({pct}%)")

    try:
        src = sqlite3.connect(str(db_path))
        try:
            dst = sqlite3.connect(str(part_path))
            try:
                src.backup(dst, pages=256, progress=_sqlite_progress)
            finally:
                dst.close()
        finally:
            src.close()
    except Exception as exc:
        part_path.unlink(missing_ok=True)
        raise DatabaseBackupError(f"Erro ao copiar backup do banco SQLite: {exc}") from exc

    _report("Conferindo o backup de segurança...")
    try:
        # The copy was made page by page from an open database: quick_check covers its structure in a
        # fraction of the time a full index walk takes on a database of several GB.
        verify_sqlite_integrity(part_path, quick=True)
    except Exception:
        part_path.unlink(missing_ok=True)
        raise

    os.replace(part_path, final_path)
    meta = {
        "version": version_tag,
        "alembic_revision": previous_revision,
        "created_at": now.isoformat(),
        "size_bytes": final_path.stat().st_size,
        "integrity": "ok",
    }
    meta_tmp = target_dir / f".{final_name}.meta.tmp"
    meta_tmp.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    os.replace(meta_tmp, _meta_path_for(final_path))
    prune_old_backups(target_dir, keep=MAX_BACKUPS_KEPT)
    return final_path


def list_backups(db_path: Path) -> list[dict[str, Any]]:
    """Return available snapshots newest-first with parsed metadata."""
    target_dir = backups_dir_for(db_path)
    if not target_dir.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    candidates = [
        p
        for p in target_dir.iterdir()
        if p.is_file() and p.name.startswith(BACKUP_FILENAME_PREFIX) and p.name.endswith(".sqlite")
    ]
    candidates.sort(key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)
    for item in candidates:
        meta: dict[str, Any] = {}
        meta_file = _meta_path_for(item)
        if meta_file.is_file():
            try:
                parsed = json.loads(meta_file.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    meta = parsed
            except (OSError, ValueError):
                meta = {}
        entries.append(
            {
                "path": item,
                "name": item.name,
                "version": meta.get("version"),
                "alembic_revision": meta.get("alembic_revision"),
                "created_at": meta.get("created_at") or datetime.fromtimestamp(item.stat().st_mtime, tz=UTC).isoformat(),
                "size_bytes": meta.get("size_bytes") or item.stat().st_size,
                "integrity": meta.get("integrity"),
            }
        )
    return entries


def find_matching_backup(
    db_path: Path,
    *,
    target_revision: str | None = None,
    target_version: str | None = None,
) -> dict[str, Any] | None:
    """Find the newest snapshot strictly matching ``target_revision`` (or ``target_version`` when no revision is given).

    Fail-closed (B-09): when ``target_revision`` is provided, only a backup whose
    recorded Alembic revision (both metadata and SQLite file) equals ``target_revision``
    is accepted; never falls back to an incompatible snapshot.
    """
    backups = list_backups(db_path)
    if not backups:
        return None
    if target_revision is not None and str(target_revision).strip():
        wanted_rev = str(target_revision).strip()
        clean_tag = _sanitize_version_tag(target_version) if target_version else None
        matching: list[dict[str, Any]] = []
        for entry in backups:
            meta_rev = entry.get("alembic_revision")
            if meta_rev != wanted_rev:
                continue
            snap_path = entry.get("path")
            if isinstance(snap_path, Path) and snap_path.is_file():
                actual_rev = current_alembic_revision(snap_path)
                if actual_rev != wanted_rev:
                    continue
            matching.append(entry)
        if not matching:
            return None
        if clean_tag:
            for entry in matching:
                if entry.get("version") == clean_tag:
                    return entry
        return matching[0]
    if target_version is not None and str(target_version).strip():
        clean_tag = _sanitize_version_tag(target_version)
        for entry in backups:
            if entry.get("version") == clean_tag:
                return entry
        return None
    return backups[0]


def _sidecar_paths(base_path: Path) -> tuple[Path, Path]:
    return Path(f"{base_path}-wal"), Path(f"{base_path}-shm")


def cleanup_pre_restore(pre_restore_path: Path) -> None:
    """Remove ``pre_restore_path`` and its saved ``-wal``/``-shm`` sidecars after swap completion."""
    for candidate in (pre_restore_path, *_sidecar_paths(pre_restore_path)):
        try:
            candidate.unlink(missing_ok=True)
        except OSError:
            pass


def restore_verified_backup(
    db_path: Path,
    snapshot_path: Path,
    *,
    keep_pre_restore: bool = False,
) -> Path | None:
    """Verify ``snapshot_path`` and atomically swap it into ``db_path``, preserving ``-wal``/``-shm`` until completion."""
    verify_sqlite_integrity(snapshot_path)

    staging = db_path.parent / f".{db_path.name}.restore-staging.{os.getpid()}"
    pre_restore = db_path.parent / f"{db_path.name}.pre-restore"
    try:
        shutil.copy2(snapshot_path, staging)
        verify_sqlite_integrity(staging)
    except Exception:
        staging.unlink(missing_ok=True)
        raise

    cleanup_pre_restore(pre_restore)

    db_wal, db_shm = _sidecar_paths(db_path)
    pre_wal, pre_shm = _sidecar_paths(pre_restore)

    had_original = db_path.exists()
    moved_main = False
    moved_wal = False
    moved_shm = False
    try:
        if had_original:
            os.replace(db_path, pre_restore)
            moved_main = True
        if db_wal.exists():
            os.replace(db_wal, pre_wal)
            moved_wal = True
        if db_shm.exists():
            os.replace(db_shm, pre_shm)
            moved_shm = True
        os.replace(staging, db_path)
    except Exception:
        staging.unlink(missing_ok=True)
        # Revert everything that was moved so original DB + WAL/SHM remain intact
        if moved_main and pre_restore.exists():
            try:
                os.replace(pre_restore, db_path)
            except OSError:
                pass
        if moved_wal and pre_wal.exists():
            try:
                os.replace(pre_wal, db_wal)
            except OSError:
                pass
        if moved_shm and pre_shm.exists():
            try:
                os.replace(pre_shm, db_shm)
            except OSError:
                pass
        raise

    if keep_pre_restore and (had_original or moved_wal or moved_shm):
        return pre_restore
    cleanup_pre_restore(pre_restore)
    return None


def revert_pre_restore(db_path: Path, pre_restore_path: Path) -> None:
    """Revert an active swap by moving ``pre_restore_path`` and its saved ``-wal``/``-shm`` back over ``db_path``."""
    if not pre_restore_path.is_file():
        return
    db_wal, db_shm = _sidecar_paths(db_path)
    pre_wal, pre_shm = _sidecar_paths(pre_restore_path)
    for sidecar in (db_wal, db_shm):
        sidecar.unlink(missing_ok=True)
    os.replace(pre_restore_path, db_path)
    if pre_wal.exists():
        os.replace(pre_wal, db_wal)
    if pre_shm.exists():
        os.replace(pre_shm, db_shm)


def record_version_revision(versions_root: Path | None, version: str, revision: str) -> None:
    """Record ``version -> alembic_revision`` inside ``<versions_root>/update-state.json``."""
    if versions_root is None or not versions_root.is_dir() or not version or not revision:
        return
    state_file = versions_root / "update-state.json"
    payload: dict[str, Any] = {}
    if state_file.is_file():
        try:
            parsed = json.loads(state_file.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                payload = parsed
        except (OSError, ValueError):
            payload = {}
    revisions = payload.get("version_revisions")
    if not isinstance(revisions, dict):
        revisions = {}
    revisions[str(version)] = str(revision)
    payload["version_revisions"] = revisions
    tmp_file = versions_root / f".update-state.json.{os.getpid()}"
    try:
        tmp_file.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp_file, state_file)
    except OSError:
        tmp_file.unlink(missing_ok=True)


def read_previous_version_from_state(versions_root: Path | None) -> str | None:
    if versions_root is None:
        return None
    state_file = versions_root / "update-state.json"
    if not state_file.is_file():
        return None
    try:
        parsed = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(parsed, dict) and isinstance(parsed.get("previous"), str) and parsed["previous"].strip():
        return parsed["previous"].strip()
    return None


__all__ = [
    "BACKUP_DIR_NAME",
    "BACKUP_FILENAME_PREFIX",
    "BackupIntegrityError",
    "DatabaseBackupError",
    "InsufficientSpaceForBackupError",
    "MAX_BACKUPS_KEPT",
    "REQUIRED_FREE_SPACE_FACTOR",
    "backups_dir_for",
    "check_free_space",
    "create_verified_backup",
    "current_alembic_revision",
    "database_total_bytes",
    "find_matching_backup",
    "list_backups",
    "prune_old_backups",
    "read_previous_version_from_state",
    "record_version_revision",
    "restore_verified_backup",
    "revert_pre_restore",
    "sqlite_path_from_url",
    "target_alembic_head",
    "verify_sqlite_integrity",
]
