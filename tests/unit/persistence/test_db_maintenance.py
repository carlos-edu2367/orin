from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agentos.api import ApiServices, AuthenticatedPrincipal, InMemorySecurityService, create_app
from agentos.persistence import db_maintenance as dm
from agentos.settings.loader import load_effective_settings
from agentos.settings.registry import resolve as resolve_setting


def test_db_size_status_flags_alert_at_500mb_and_checks_free_space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "orin.db"
    db.write_bytes(b"x" * 1024)
    status_small = dm.get_db_size_status(db)
    assert status_small["exists"] is True
    assert status_small["alert"] is False

    # Simulate >= 500 MB threshold via monkeypatched constant
    monkeypatch.setattr(dm, "DB_SIZE_ALERT_BYTES", 512)
    status_alert = dm.get_db_size_status(db)
    assert status_alert["alert"] is True

    # Insufficient disk space (< 1.2x) raises InsufficientDiskSpaceError
    monkeypatch.setattr(
        dm.shutil,
        "disk_usage",
        lambda _p: SimpleNamespace(total=10_000, used=9_500, free=500),
    )
    with pytest.raises(dm.InsufficientDiskSpaceError):
        dm.compact_database(db)


def test_compact_database_checkpoints_vacuums_prunes_and_detects_busy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "orin.db"
    conn = sqlite3.connect(str(db))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE conversation_activity_events (id INTEGER PRIMARY KEY, created_at TEXT, payload TEXT)")
    old_ts = (datetime.now(UTC) - timedelta(days=120)).isoformat()
    new_ts = datetime.now(UTC).isoformat()
    for i in range(40):
        conn.execute(
            "INSERT INTO conversation_activity_events (created_at, payload) VALUES (?, ?)",
            (old_ts if i < 30 else new_ts, "A" * 2048),
        )
    conn.commit()
    conn.close()

    res = dm.compact_database(db, prune_activity_before=datetime.now(UTC) - timedelta(days=90))
    assert res["ok"] is True
    assert res["integrity_ok"] is True
    assert res["pruned_rows"] == 30

    # Simulate WAL checkpoint busy != 0 -> DatabaseBusyError -> HTTP 409 via gateway
    class _BusyConn:
        def execute(self, sql: str, *args):
            if "wal_checkpoint" in sql:
                return SimpleNamespace(fetchone=lambda: (1, 10, 0))
            return SimpleNamespace(fetchone=lambda: None, rowcount=0)

        def close(self) -> None:
            return None

    monkeypatch.setattr(dm.sqlite3, "connect", lambda *a, **kw: _BusyConn())
    with pytest.raises(dm.DatabaseBusyError):
        dm.compact_database(db)

    security = InMemorySecurityService()
    security.add_pat("pat-db", AuthenticatedPrincipal("u1", "c1", frozenset({"api"})))
    monkeypatch.setenv("ORIN_DATA_DIR", str(tmp_path))
    client = TestClient(create_app(ApiServices(security=security)))
    resp = client.post(
        "/v1/installation/db/compact",
        headers={"Authorization": "Bearer pat-db", "Idempotency-Key": "compact-busy-1"},
        json={},
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "database_busy"
    assert "orin db compact" in resp.json()["error"]["hint"]


def test_project_settings_cannot_enable_db_auto_prune(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    user_dir = tmp_path / "user"
    proj_dir = tmp_path / "project"
    (proj_dir / ".orin").mkdir(parents=True)
    (proj_dir / ".orin" / "settings.json").write_text(
        '{"db": {"activityRetention": {"autoPruneEnabled": true, "keepDays": 7}}}',
        encoding="utf-8",
    )
    monkeypatch.setenv("ORIN_CONFIG_DIR", str(user_dir))
    effective = load_effective_settings(proj_dir, trusted=True)
    auto_prune = resolve_setting(effective, "db.activityRetention.autoPruneEnabled")
    keep_days = resolve_setting(effective, "db.activityRetention.keepDays")
    assert auto_prune.value is False
    assert keep_days.value == 90


def test_desktop_status_writer_publishes_db_warning_over_threshold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agentos.installation.paths import OrinPaths
    from agentos.launcher.desktop_status import DesktopStatusWriter

    paths = OrinPaths(
        config=tmp_path / "config",
        data=tmp_path / "data",
        logs=tmp_path / "logs",
        cache=tmp_path / "cache",
        run=tmp_path / "run",
    ).ensure()
    db = paths.data / "orin.db"
    db.write_bytes(b"x" * 1024)
    monkeypatch.setattr(dm, "DB_SIZE_ALERT_BYTES", 512)
    writer = DesktopStatusWriter(paths, restart_command=("orin",))
    assert writer.snapshot.db_warning is not None
    assert "orin db compact" in writer.snapshot.db_warning
