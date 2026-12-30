"""Tests for verified SQLite pre-migration backup and guided rollback --restore-db (Onda 2 / R-26)."""
from __future__ import annotations

import argparse
from collections import namedtuple
import io
import json
import os
from pathlib import Path
import sqlite3
import time

import pytest

from agentos.installation import updater as updater_mod
from agentos.installation.paths import OrinPaths
from agentos.installation.profile import RuntimeProfile
from agentos.installation.updater import UpdateError, Updater
from agentos.launcher import cli, db_backup
from agentos.launcher.db_backup import (
    BackupIntegrityError,
    InsufficientSpaceForBackupError,
    MAX_BACKUPS_KEPT,
    backups_dir_for,
    create_verified_backup,
    current_alembic_revision,
    list_backups,
    record_version_revision,
    sqlite_path_from_url,
    target_alembic_head,
)
from agentos.launcher.environment import load_environment
from agentos.launcher.services import apply_migrations


class _Log:
    def debug(self, *_args) -> None: ...
    def info(self, *_args) -> None: ...
    def warning(self, *_args) -> None: ...


def _make_sqlite_db(path: Path, *, revision: str | None = "0073_schedule_fatigue_and_runs", marker: str = "v1") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL)")
        conn.execute("INSERT INTO notes (body) VALUES (?)", (marker,))
        if revision is not None:
            conn.execute("CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(64) NOT NULL)")
            conn.execute("DELETE FROM alembic_version")
            conn.execute("INSERT INTO alembic_version (version_num) VALUES (?)", (revision,))
        conn.commit()
    finally:
        conn.close()
    return path


def _read_markers(path: Path) -> list[str]:
    conn = sqlite3.connect(str(path))
    try:
        return [str(r[0]) for r in conn.execute("SELECT body FROM notes ORDER BY id").fetchall()]
    finally:
        conn.close()


def test_sqlite_path_from_url_handles_windows_posix_memory_and_postgres() -> None:
    win = sqlite_path_from_url("sqlite+pysqlite:///C:/Users/User/AppData/Local/Orin/data/orin.db")
    assert win is not None
    assert win.as_posix().endswith("C:/Users/User/AppData/Local/Orin/data/orin.db")

    posix = sqlite_path_from_url("sqlite:////tmp/orin.db")
    assert posix is not None
    assert posix.as_posix().endswith("/tmp/orin.db")

    assert sqlite_path_from_url("sqlite:///:memory:") is None
    assert sqlite_path_from_url("sqlite+pysqlite:///:memory:") is None
    assert sqlite_path_from_url("postgresql+psycopg://user:pass@localhost/orin") is None


def test_target_alembic_head_works_without_alembic_ini_in_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrations_dir = Path(__file__).resolve().parents[3] / "src" / "agentos" / "persistence" / "postgres" / "migrations"
    empty_cwd = tmp_path / "frozen_cwd"
    empty_cwd.mkdir()
    monkeypatch.chdir(empty_cwd)

    head = target_alembic_head(migrations_dir)
    assert isinstance(head, str) and len(head) > 4
    assert not (empty_cwd / "alembic.ini").exists()


def test_apply_migrations_skips_backup_at_head_and_backs_up_when_behind(tmp_path: Path) -> None:
    paths = OrinPaths(tmp_path / "config", tmp_path / "data", tmp_path / "logs", tmp_path / "cache", tmp_path / "run").ensure()
    install_root = tmp_path / "install"
    (install_root / "web").mkdir(parents=True)
    (install_root / "web" / "index.html").write_text('<div id="root"></div>', encoding="utf-8")
    profile = RuntimeProfile("installed", install_root, "0.14.0", None)
    environment = load_environment(paths, profile)
    db_path = sqlite_path_from_url(environment.database_url)
    assert db_path is not None

    # First run on fresh empty DB -> migrates to head without spurious backup
    versions_dir = tmp_path / "versions"
    versions_dir.mkdir()
    apply_migrations(environment, profile, log=_Log(), install_versions_root=versions_dir)
    assert list_backups(db_path) == []

    head = target_alembic_head(profile.migrations)
    assert current_alembic_revision(db_path) == head

    # Second run already at head -> no-op, still no backup
    apply_migrations(environment, profile, log=_Log(), install_versions_root=versions_dir)
    assert list_backups(db_path) == []

    # Downgrade DB one revision behind head, then run apply_migrations -> verified backup created first!
    from alembic import command
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(profile.migrations))
    cfg.set_main_option("sqlalchemy.url", environment.database_url)
    command.downgrade(cfg, "0073_schedule_fatigue_and_runs")
    assert current_alembic_revision(db_path) == "0073_schedule_fatigue_and_runs"

    progress_messages: list[str] = []
    apply_migrations(
        environment,
        profile,
        log=_Log(),
        previous_version="0.13.9",
        progress_cb=progress_messages.append,
        install_versions_root=versions_dir,
    )
    backups = list_backups(db_path)
    assert len(backups) == 1
    assert backups[0]["version"] == "0.13.9"
    assert backups[0]["alembic_revision"] == "0073_schedule_fatigue_and_runs"
    assert backups[0]["integrity"] == "ok"
    assert any("backup" in msg.lower() for msg in progress_messages)
    assert current_alembic_revision(db_path) == head

    # version_revisions recorded in update-state.json
    state = json.loads((versions_dir / "update-state.json").read_text(encoding="utf-8"))
    assert state["version_revisions"]["0.14.0"] == head


def test_backup_retention_keeps_two_and_enforces_free_space_and_integrity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = _make_sqlite_db(tmp_path / "data" / "orin.db", revision="0072", marker="initial")

    for idx in range(4):
        create_verified_backup(db_path, previous_version=f"0.13.{idx}", previous_revision=f"007{idx}")
        time.sleep(0.02)

    kept = list_backups(db_path)
    assert len(kept) == MAX_BACKUPS_KEPT == 2
    assert {item["version"] for item in kept} == {"0.13.2", "0.13.3"}

    # Insufficient disk space aborts before creating any new backup
    Usage = namedtuple("Usage", ["total", "used", "free"])
    monkeypatch.setattr(db_backup.shutil, "disk_usage", lambda _p: Usage(1000, 999, 1))
    with pytest.raises(InsufficientSpaceForBackupError):
        create_verified_backup(db_path, previous_version="0.13.9", previous_revision="0073")

    # Corrupted backup fails closed and deletes .part file
    monkeypatch.setattr(db_backup.shutil, "disk_usage", lambda _p: Usage(10**12, 0, 10**12))

    def _corrupt(_path: Path, **_options: object) -> None:
        raise BackupIntegrityError("corrupted page")

    monkeypatch.setattr(db_backup, "verify_sqlite_integrity", _corrupt)
    with pytest.raises(BackupIntegrityError):
        create_verified_backup(db_path, previous_version="0.13.10", previous_revision="0073")
    part_files = list(backups_dir_for(db_path).glob("*.part"))
    assert part_files == []


def test_updater_rollback_smoke_before_touching_db_and_safe_restore_and_revert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    versions_root = tmp_path / "versions"
    (versions_root / "0.13.0").mkdir(parents=True)
    (versions_root / "0.14.0").mkdir(parents=True)
    record_version_revision(versions_root, "0.13.0", "0073_schedule_fatigue_and_runs")
    record_version_revision(versions_root, "0.14.0", "0074_web_search_settings")
    state_file = versions_root / "update-state.json"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    state.update({"previous": "0.13.0", "current": "0.14.0"})
    state_file.write_text(json.dumps(state), encoding="utf-8")

    # Create DB at 0.13.0, back it up, then advance DB to 0.14.0 with post-migration data
    db_path = _make_sqlite_db(tmp_path / "data" / "orin.db", revision="0073_schedule_fatigue_and_runs", marker="before_upgrade")
    create_verified_backup(db_path, previous_version="0.13.0", previous_revision="0073_schedule_fatigue_and_runs")
    _make_sqlite_db(db_path, revision="0074_web_search_settings", marker="after_upgrade")
    assert _read_markers(db_path) == ["before_upgrade", "after_upgrade"]

    call_order: list[str] = []
    active_ver = {"v": "0.14.0"}
    monkeypatch.setattr(Updater, "active_version", lambda self: active_ver["v"])

    # 1. Without --restore-db, rollback is refused clearly when schema diverged
    updater = Updater(
        versions_root=versions_root,
        current_version="0.14.0",
        before_activate=lambda: call_order.append("before_activate"),
    )
    with pytest.raises(UpdateError) as exc_info:
        updater.rollback(db_path=db_path)
    assert "--restore-db" in exc_info.value.message
    assert "perdidos" in exc_info.value.message.lower()
    assert call_order == []

    # 2. With restore_db=True but confirm_restore=False, still refused
    with pytest.raises(UpdateError):
        updater.rollback(restore_db=True, confirm_restore=False, db_path=db_path)

    # 3. If _smoke(target) fails, before_activate is NOT called and orin.db is 100% untouched!
    def _failing_smoke(self, target: Path) -> None:
        call_order.append("smoke_fail")
        raise UpdateError("binário anterior corrompido", step="verify")

    monkeypatch.setattr(Updater, "_smoke", _failing_smoke)
    with pytest.raises(UpdateError, match="binário anterior corrompido"):
        updater.rollback(restore_db=True, confirm_restore=True, db_path=db_path, lock_check=lambda: False)
    assert call_order == ["smoke_fail"]
    assert current_alembic_revision(db_path) == "0074_web_search_settings"
    assert _read_markers(db_path) == ["before_upgrade", "after_upgrade"]

    # 4. If lock_check reports an active InstanceLock after before_activate, rollback aborts before touching DB
    call_order.clear()
    monkeypatch.setattr(Updater, "_smoke", lambda self, target: call_order.append("smoke_ok"))
    with pytest.raises(UpdateError, match="InstanceLock"):
        updater.rollback(restore_db=True, confirm_restore=True, db_path=db_path, lock_check=lambda: True)
    assert call_order == ["smoke_ok", "before_activate"]
    assert current_alembic_revision(db_path) == "0074_web_search_settings"

    # 5. If point_current fails after swap, orin.db.pre-restore is reverted cleanly!
    call_order.clear()

    def _boom_point_current(_root: Path, _target: Path) -> None:
        call_order.append("point_current_fail")
        raise OSError("junction denied")

    monkeypatch.setattr(updater_mod, "point_current", _boom_point_current)
    with pytest.raises(OSError, match="junction denied"):
        updater.rollback(restore_db=True, confirm_restore=True, db_path=db_path, lock_check=lambda: False)
    assert call_order == ["smoke_ok", "before_activate", "point_current_fail"]
    assert current_alembic_revision(db_path) == "0074_web_search_settings"
    assert _read_markers(db_path) == ["before_upgrade", "after_upgrade"]

    # 6. Happy path: smoke -> before_activate -> restore -> point_current -> cleanup pre-restore
    call_order.clear()
    pointed: list[Path] = []
    monkeypatch.setattr(updater_mod, "point_current", lambda _r, t: (call_order.append("point_current_ok"), pointed.append(t)))
    result = updater.rollback(restore_db=True, confirm_restore=True, db_path=db_path, lock_check=lambda: False)
    assert result.status == "rolled_back"
    assert result.version == "0.13.0"
    assert call_order == ["smoke_ok", "before_activate", "point_current_ok"]
    assert pointed == [versions_root / "0.13.0"]
    assert current_alembic_revision(db_path) == "0073_schedule_fatigue_and_runs"
    assert _read_markers(db_path) == ["before_upgrade"]
    assert not (db_path.parent / "orin.db.pre-restore").exists()


def test_cli_update_parser_and_interactive_confirmation_for_restore_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parsed = cli.build_parser().parse_args(["update", "--rollback", "--restore-db", "--yes"])
    assert (parsed.command, parsed.rollback, parsed.restore_db, parsed.yes) == ("update", True, True, True)

    # Interactive confirmation rejected cancels rollback without calling updater.rollback
    from agentos.installation import versions
    from agentos.launcher.ui import Console

    paths = OrinPaths(tmp_path / "config", tmp_path / "data", tmp_path / "logs", tmp_path / "cache", tmp_path / "run").ensure()
    root = tmp_path / "versions"
    (root / "0.13.0").mkdir(parents=True)
    (root / "0.14.0" / "resources" / "runtime").mkdir(parents=True)
    (root / "update-state.json").write_text(json.dumps({"previous": "0.13.0", "current": "0.14.0"}), encoding="utf-8")
    db_path = _make_sqlite_db(paths.data / "orin.db", revision="0073_schedule_fatigue_and_runs", marker="old")
    create_verified_backup(db_path, previous_version="0.13.0", previous_revision="0073_schedule_fatigue_and_runs")

    monkeypatch.setattr(versions.sys, "frozen", True, raising=False)
    monkeypatch.setattr("builtins.input", lambda _prompt: "nao")
    stream = io.StringIO()
    profile = RuntimeProfile("installed", root / "0.14.0" / "resources" / "runtime", "0.14.0", None)
    code = cli.command_update(
        paths,
        profile,
        Console(stream, colour=False),
        argparse.Namespace(rollback=True, restore_db=True, yes=False),
    )
    assert code == 1
    assert "cancelado" in stream.getvalue().lower()


def test_find_matching_backup_requires_exact_alembic_revision_and_restore_preserves_wal_on_mid_swap_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B-09: never fall back to incompatible revision; keep -wal/-shm intact and revert fully on mid-swap failure."""
    import os
    from agentos.launcher.db_backup import find_matching_backup, restore_verified_backup, revert_pre_restore

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_path = data_dir / "orin.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(64) NOT NULL)")
    conn.execute("INSERT INTO alembic_version VALUES ('0073_schedule_fatigue_and_runs')")
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, val TEXT)")
    conn.execute("INSERT INTO items VALUES (1, 'checkpointed')")
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()

    snap_0073 = create_verified_backup(
        db_path,
        previous_version="0.13.9",
        previous_revision="0073_schedule_fatigue_and_runs",
    )

    # 1. Requesting a different revision or version returns None (fail-closed)
    assert find_matching_backup(db_path, target_revision="0069_compaction_telemetry", target_version="0.13.7") is None
    assert find_matching_backup(db_path, target_revision="0069_compaction_telemetry", target_version="0.13.9") is None
    assert find_matching_backup(db_path, target_version="0.13.7") is None
    exact = find_matching_backup(db_path, target_revision="0073_schedule_fatigue_and_runs", target_version="0.13.9")
    assert exact is not None and exact["path"] == snap_0073

    # 2. Simulate crashed WAL state with an uncheckpointed row in orin.db-wal
    c_keep = sqlite3.connect(str(db_path))
    c_keep.execute("SELECT COUNT(*) FROM items").fetchall()
    c_write = sqlite3.connect(str(db_path))
    c_write.execute("PRAGMA wal_autocheckpoint=0")
    c_write.execute("INSERT INTO items VALUES (2, 'uncheckpointed-wal-row')")
    c_write.commit()
    wal_path = Path(f"{db_path}-wal")
    main_bytes = db_path.read_bytes()
    wal_bytes = wal_path.read_bytes()
    assert len(wal_bytes) > 0
    c_write.close()
    c_keep.close()

    def _restore_crashed_wal_state() -> None:
        db_path.write_bytes(main_bytes)
        wal_path.write_bytes(wal_bytes)
        Path(f"{db_path}-shm").unlink(missing_ok=True)

    # 2a. Failure injected mid-swap during os.replace(staging, db_path) reverts main DB + WAL intact
    _restore_crashed_wal_state()
    real_replace = os.replace

    def _fail_on_staging(src, dst):
        if ".restore-staging." in str(src) and Path(dst) == db_path:
            raise OSError("injected mid-swap failure")
        return real_replace(src, dst)

    monkeypatch.setattr(db_backup.os, "replace", _fail_on_staging)
    with pytest.raises(OSError, match="injected mid-swap failure"):
        restore_verified_backup(db_path, snap_0073, keep_pre_restore=True)
    monkeypatch.setattr(db_backup.os, "replace", real_replace)

    assert wal_path.is_file() and wal_path.read_bytes() == wal_bytes
    c_check1 = sqlite3.connect(str(db_path))
    rows1 = c_check1.execute("SELECT id, val FROM items ORDER BY id").fetchall()
    c_check1.close()
    assert rows1 == [(1, "checkpointed"), (2, "uncheckpointed-wal-row")]

    # 2b. Successful restore with keep_pre_restore=True followed by revert_pre_restore preserves uncheckpointed WAL row
    _restore_crashed_wal_state()
    pre = restore_verified_backup(db_path, snap_0073, keep_pre_restore=True)
    assert pre is not None
    revert_pre_restore(db_path, pre)
    c_check2 = sqlite3.connect(str(db_path))
    rows2 = c_check2.execute("SELECT id, val FROM items ORDER BY id").fetchall()
    c_check2.close()
    assert rows2 == [(1, "checkpointed"), (2, "uncheckpointed-wal-row")]


def test_backup_progress_callback_failure_never_aborts_backup(tmp_path: Path) -> None:
    db_path = tmp_path / "orin.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE items (value TEXT)")
    conn.executemany("INSERT INTO items VALUES (?)", [("x" * 2000,) for _ in range(2000)])
    conn.commit()
    conn.close()
    calls: list[str] = []

    def broken_progress(message: str) -> None:
        calls.append(message)
        raise PermissionError(5, "Acesso negado: desktop-startup.tmp -> desktop-startup.json")

    backup = create_verified_backup(db_path, previous_version="0.13.8", progress_cb=broken_progress)
    assert backup.is_file()
    assert calls
    assert len(calls) == len(set(calls))


def test_backup_removes_copies_cut_in_the_middle_and_says_when_it_is_checking(tmp_path: Path) -> None:
    db_path = tmp_path / "orin.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("create table t (x integer)")
    target = db_backup.backups_dir_for(db_path)
    target.mkdir(parents=True, exist_ok=True)
    for name in ("orin.db.pre-1.4.2-old.sqlite.part", "orin.db.pre-1.4.2-old.sqlite.part-wal"):
        (target / name).write_bytes(b"half")
    messages: list[str] = []
    final = create_verified_backup(db_path, previous_version="1.5.8", previous_revision="0091", progress_cb=messages.append)
    assert final.is_file()
    assert not list(target.glob("*.part*"))
    assert messages[-1].startswith("Conferindo")
