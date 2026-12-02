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


def test_b16_compact_database_preserves_same_day_newer_rows_and_does_not_delete_when_busy(
    tmp_path: Path,
) -> None:
    """B-16: datetime comparison (not ' ' vs 'T' string) and lock check BEFORE any DELETE."""
    from sqlalchemy import insert
    from agentos.persistence.postgres.migrate import upgrade
    from agentos.persistence.postgres.schema import conversation_activity_events
    from agentos.persistence.sqlite import create_local_engine

    # 1. SQLAlchemy writes space-separated timestamps; newer same-day row MUST NOT be deleted
    db_path = tmp_path / "same_day.db"
    engine = create_local_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        upgrade(engine)
        cutoff = datetime(2026, 12, 2, 1, 0, 0, tzinfo=UTC)
        old_ts = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
        newer_same_day_ts = datetime(2026, 12, 2, 22, 30, 0, tzinfo=UTC)
        with engine.begin() as conn:
            conn.execute(
                insert(conversation_activity_events).values(
                    [
                        {
                            "event_id": "evt_old",
                            "conversation_id": "c1",
                            "user_id": "u1",
                            "turn_id": "t1",
                            "execution_id": "e1",
                            "agent_id": "main",
                            "event_type": "turn.completed",
                            "sequence": 1,
                            "summary": "old",
                            "payload": "{}",
                            "visibility": "public",
                            "created_at": old_ts,
                        },
                        {
                            "event_id": "evt_newer_same_day",
                            "conversation_id": "c1",
                            "user_id": "u1",
                            "turn_id": "t2",
                            "execution_id": "e2",
                            "agent_id": "main",
                            "event_type": "turn.completed",
                            "sequence": 2,
                            "summary": "newer same day!",
                            "payload": "{}",
                            "visibility": "public",
                            "created_at": newer_same_day_ts,
                        },
                    ]
                )
            )
    finally:
        engine.dispose()

    res = dm.compact_database(db_path, prune_activity_before=cutoff)
    assert res["pruned_rows"] == 1
    raw_conn = sqlite3.connect(str(db_path))
    remaining = [r[0] for r in raw_conn.execute("SELECT event_id FROM conversation_activity_events").fetchall()]
    raw_conn.close()
    assert remaining == ["evt_newer_same_day"]

    # 2. Active WAL reader lock -> DatabaseBusyError raised BEFORE any DELETE (0 rows lost!)
    db_busy = tmp_path / "busy.db"
    eng2 = create_local_engine(f"sqlite:///{db_busy.as_posix()}")
    try:
        upgrade(eng2)
        with eng2.begin() as conn:
            conn.execute(
                insert(conversation_activity_events).values(
                    {
                        "event_id": "evt_keep_on_busy",
                        "conversation_id": "c1",
                        "user_id": "u1",
                        "turn_id": "t1",
                        "execution_id": "e1",
                        "agent_id": "main",
                        "event_type": "turn.completed",
                        "sequence": 1,
                        "summary": "must survive busy error",
                        "payload": "{}",
                        "visibility": "public",
                        "created_at": datetime(2025, 1, 1, tzinfo=UTC),
                    }
                )
            )
    finally:
        eng2.dispose()

    reader = sqlite3.connect(str(db_busy))
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM conversation_activity_events").fetchone()
    try:
        with pytest.raises(dm.DatabaseBusyError):
            dm.compact_database(db_busy, prune_activity_before=datetime(2026, 1, 1, tzinfo=UTC))
        checker = sqlite3.connect(str(db_busy))
        cnt = checker.execute("SELECT count(*) FROM conversation_activity_events").fetchone()[0]
        checker.close()
        assert cnt == 1
    finally:
        reader.close()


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
