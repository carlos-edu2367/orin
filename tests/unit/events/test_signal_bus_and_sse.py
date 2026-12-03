from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from agentos.agentic.events import ActivityVisibility, AgentActivityEvent, AgentActivityEventType
from agentos.api.gateway import create_app
from agentos.api.global_events import GlobalEventCursors, poll_global_events_batch
from agentos.api.security import AuthenticatedPrincipal
from agentos.events.signal_bus import ActivitySignalBus, set_activity_signal_bus
from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
from agentos.persistence.postgres.schema import metadata


def test_signal_bus_wakes_asyncio_waiter_from_sync_thread(tmp_path: Path) -> None:
    bus = ActivitySignalBus(pulse_path=tmp_path / "run" / "activity.pulse", poll_interval_seconds=0.05)

    async def _run() -> bool:
        def _producer() -> None:
            time.sleep(0.05)
            bus.notify("user:u-1")

        thread = threading.Thread(target=_producer, daemon=True)
        thread.start()
        woken = await bus.wait("user:u-1", timeout=2.0)
        thread.join(timeout=1.0)
        return woken

    assert asyncio.run(_run()) is True
    assert (tmp_path / "run" / "activity.pulse").exists()


def test_signal_bus_and_record_event_tolerate_pulse_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(engine)

    bus = ActivitySignalBus(pulse_path=tmp_path / "locked" / "activity.pulse")

    def _deny_open(*args, **kwargs):
        raise PermissionError("Windows Defender locked pulse file")

    monkeypatch.setattr(Path, "open", _deny_open)
    prev = set_activity_signal_bus(bus)
    try:
        store = PostgresAgenticActivityStore(engine, cursor_secret="secret-key")
        event = AgentActivityEvent(
            event_id="evt-perm-1",
            conversation_id="conv-1",
            turn_id="turn-1",
            execution_id="exec-1",
            user_id="user-1",
            workspace_id=None,
            agent_id="agent:main",
            parent_agent_id=None,
            event_type=AgentActivityEventType.TURN_STARTED,
            sequence=1,
            summary="Iniciado",
            payload={},
            visibility=ActivityVisibility.PUBLIC,
            created_at=datetime.now(UTC),
        )
        assert store.record_event(event) is True
    finally:
        set_activity_signal_bus(prev)


def test_sse_stream_accepts_optional_cursor_and_last_event_id_and_delivers_multiple_batches(
    tmp_path: Path,
) -> None:
    bus = ActivitySignalBus(pulse_path=tmp_path / "activity.pulse", poll_interval_seconds=0.02)
    prev = set_activity_signal_bus(bus)
    try:
        principal = AuthenticatedPrincipal(
            user_id="u-sse",
            credential_ref="cred-sse",
            scopes=frozenset({"*"}),
            session_id="s-sse",
        )
        seen_cursors: list[str] = []
        calls = 0

        class _FakeEvents:
            def read(self, _principal, _stream_id, cursor, _epoch, maximum_events=100):
                nonlocal calls
                seen_cursors.append(cursor)
                calls += 1
                if calls == 1:
                    ev = SimpleNamespace(
                        event_id="ev-1",
                        event_type="ExecutionProgressed",
                        execution_id="exec-1",
                        sequence=1,
                        occurred_at=datetime.now(UTC),
                        payload={"step": 1},
                    )
                    return [ev], "cur-1"
                ev2 = SimpleNamespace(
                    event_id="ev-2",
                    event_type="ExecutionCompleted",
                    execution_id="exec-1",
                    sequence=2,
                    occurred_at=datetime.now(UTC),
                    payload={"step": 2},
                )
                return [ev2], "cur-2"

            def delivery_permitted(self, _principal, _stream_id, _epoch):
                return True

        class _FakeSecurity:
            def authenticate(self, **_kwargs):
                return principal

            def revocation_epoch(self, _principal):
                return 1

            def check_rate_limit(self, *args, **kwargs):
                return None

            def authorize(self, *args, **kwargs):
                return None

        services = SimpleNamespace(
            security=_FakeSecurity(),
            events=_FakeEvents(),
            capabilities=SimpleNamespace(host_folders=False),
            conversations=None,
            engine=None,
        )
        app = create_app(services)
        client = TestClient(app)

        # Wake the SSE waiter asynchronously so the 2nd tick runs immediately
        def _wake() -> None:
            time.sleep(0.05)
            bus.notify("user:u-sse")

        threading.Thread(target=_wake, daemon=True).start()
        resp = client.get(
            "/v1/events/streams/stream-1?heartbeat_seconds=0.2&max_ticks=2",
            headers={"Last-Event-ID": "resume-cursor-0"},
        )
        assert resp.status_code == 200
        assert seen_cursors == ["resume-cursor-0", "cur-1"]
        assert "id: ev-1" in resp.text
        assert "id: ev-2" in resp.text
        assert resp.text.count("event: heartbeat") == 2
    finally:
        set_activity_signal_bus(prev)


def test_poll_global_events_batch_uses_high_water_cursors_without_replaying_old_rows() -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(engine)
    store = PostgresAgenticActivityStore(engine, cursor_secret="secret-key")
    now = datetime.now(UTC)

    for seq in (1, 2):
        store.record_event(
            AgentActivityEvent(
                event_id=f"ev-hw-{seq}",
                conversation_id="conv-hw",
                turn_id="turn-hw",
                execution_id="exec-hw",
                user_id="user-hw",
                workspace_id=None,
                agent_id="agent:main",
                parent_agent_id=None,
                event_type=AgentActivityEventType.TURN_STARTED,
                sequence=seq,
                summary=f"Evento {seq}",
                payload={},
                visibility=ActivityVisibility.PUBLIC,
                created_at=now,
            )
        )

    cursors = GlobalEventCursors(last_activity_id=0)
    first_batch = poll_global_events_batch(engine, "user-hw", cursors)
    assert len(first_batch) == 2
    assert cursors.last_activity_id >= 2

    # Second poll with unchanged table must return nothing (high-water cursor advanced)
    assert poll_global_events_batch(engine, "user-hw", cursors) == []
