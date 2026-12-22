"""Integration tests for theme.changed SSE events on GET /v1/events/global."""

from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import sqlalchemy as sa
from fastapi.testclient import TestClient

from agentos.agentic.events import ActivityVisibility, AgentActivityEvent, AgentActivityEventType
from agentos.api.gateway import create_app
from agentos.api.global_events import (
    GlobalEventCursors,
    initial_global_cursors,
    poll_global_events_batch,
)
from agentos.api.security import AuthenticatedPrincipal
from agentos.events.signal_bus import ActivitySignalBus, set_activity_signal_bus
from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
from agentos.persistence.postgres.schema import metadata
from agentos.themes.state import ThemeStateRepository


def _parse_sse(raw: str) -> list[dict[str, object]]:
    frames: list[dict[str, object]] = []
    for block in raw.split("\n\n"):
        lines = [line for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        frame: dict[str, object] = {}
        data_parts: list[str] = []
        for line in lines:
            if line.startswith("id:"):
                frame["id"] = line[3:].strip()
            elif line.startswith("event:"):
                frame["event"] = line[6:].strip()
            elif line.startswith("data:"):
                data_parts.append(line[5:].strip())
        if data_parts:
            frame["data"] = json.loads("\n".join(data_parts))
        if frame:
            frames.append(frame)
    return frames


def _build_client(engine: sa.Engine, active_user: dict[str, str]) -> TestClient:
    class _Security:
        def authenticate(self, **_kwargs):
            uid = active_user["id"]
            return AuthenticatedPrincipal(
                user_id=uid,
                credential_ref=f"cred-{uid}",
                scopes=frozenset({"*"}),
                session_id=f"sess-{uid}",
            )

        def revocation_epoch(self, _principal):
            return 1

        def check_rate_limit(self, *args, **kwargs):
            return None

        def authorize(self, *args, **kwargs):
            return None

    services = SimpleNamespace(
        security=_Security(),
        events=SimpleNamespace(),
        capabilities=SimpleNamespace(host_folders=False),
        conversations=None,
        engine=engine,
    )
    return TestClient(create_app(services))


def test_poll_global_events_theme_changed_dedup_and_no_initial_emission() -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    try:
        metadata.create_all(engine)
        repo = ThemeStateRepository(engine)

        # Pre-existing revisions before client connects
        repo.update("user-a", refs={"general": "builtin:midnight"})
        repo.update("user-a", refs={"chat": "preset:manga"})
        assert repo.get("user-a").revision == 2

        # Initial connection starts at current revision -> no event emitted
        cursors = initial_global_cursors(engine, "user-a")
        assert cursors.last_theme_revision == 2
        assert poll_global_events_batch(engine, "user-a", cursors) == []

        # User B change never triggers event for User A
        repo.update("user-b", refs={"general": "builtin:forest"})
        assert poll_global_events_batch(engine, "user-a", cursors) == []

        # Single mutation for User A emits exactly one theme.changed event
        repo.bump("user-a")
        batch = poll_global_events_batch(engine, "user-a", cursors)
        assert batch == [
            {
                "id": "theme:3",
                "event": "theme.changed",
                "data": {"revision": 3},
            }
        ]
        # Dedup: second poll without new mutation emits nothing
        assert poll_global_events_batch(engine, "user-a", cursors) == []

        # Multiple rapid mutations coalesce into a single event with latest revision
        repo.bump("user-a")
        repo.bump("user-a")
        coalesced = poll_global_events_batch(engine, "user-a", cursors)
        assert coalesced == [
            {
                "id": "theme:5",
                "event": "theme.changed",
                "data": {"revision": 5},
            }
        ]
        assert poll_global_events_batch(engine, "user-a", cursors) == []

        # Explicit older cursor catches up
        resumed = GlobalEventCursors(last_theme_revision=2)
        caught_up = poll_global_events_batch(engine, "user-a", resumed)
        assert caught_up == [
            {
                "id": "theme:5",
                "event": "theme.changed",
                "data": {"revision": 5},
            }
        ]
    finally:
        engine.dispose()


def test_global_events_sse_theme_changed_lifecycle_resume_legacy_cursor_and_isolation(
    tmp_path: Path,
) -> None:
    bus = ActivitySignalBus(
        pulse_path=tmp_path / "theme_events.pulse", poll_interval_seconds=0.02
    )
    prev_bus = set_activity_signal_bus(bus)
    engine = sa.create_engine(
        f"sqlite+pysqlite:///{(tmp_path / 'theme_global_sse.db').as_posix()}"
    )
    try:
        metadata.create_all(engine)
        repo = ThemeStateRepository(engine)
        act_store = PostgresAgenticActivityStore(engine, cursor_secret="test-secret")
        active_user = {"id": "user-a"}
        client = _build_client(engine, active_user)

        # Seed initial theme revision (2) before opening SSE
        repo.update("user-a", refs={"general": "builtin:carbon"})
        repo.update("user-a", refs={"code": "preset:neon"})

        # 1. Initial connection MUST NOT emit theme.changed, and heartbeat carries cursor
        resp_init = client.get("/v1/events/global?heartbeat_seconds=0.05&max_ticks=1")
        assert resp_init.status_code == 200
        init_frames = _parse_sse(resp_init.text)
        assert not [f for f in init_frames if f.get("event") == "theme.changed"]
        hb = [f for f in init_frames if f.get("event") == "heartbeat"]
        assert hb and hb[-1]["data"]["last_theme_revision"] == 2

        # 2. Live mutation during an open stream wakes SSE and emits theme.changed once
        def _mutate_soon() -> None:
            time.sleep(0.05)
            repo.update("user-a", refs={"pulse": "custom:anime_1"})

        t = threading.Thread(target=_mutate_soon, daemon=True)
        t.start()
        resp_live = client.get("/v1/events/global?heartbeat_seconds=0.5&max_ticks=2")
        t.join(timeout=2.0)
        assert resp_live.status_code == 200
        live_frames = _parse_sse(resp_live.text)
        theme_frames = [f for f in live_frames if f.get("event") == "theme.changed"]
        assert theme_frames == [
            {
                "id": "theme:3",
                "event": "theme.changed",
                "data": {"revision": 3},
            }
        ]

        # 3. Reconnect with older Last-Event-ID: theme:1 recovers revision 3
        resp_resume_hdr = client.get(
            "/v1/events/global?heartbeat_seconds=0.05&max_ticks=1",
            headers={"Last-Event-ID": "theme:1"},
        )
        assert resp_resume_hdr.status_code == 200
        resumed_hdr = [
            f for f in _parse_sse(resp_resume_hdr.text) if f.get("event") == "theme.changed"
        ]
        assert resumed_hdr == [
            {
                "id": "theme:3",
                "event": "theme.changed",
                "data": {"revision": 3},
            }
        ]

        # Reconnect with current Last-Event-ID: theme:3 does not duplicate
        resp_same_hdr = client.get(
            "/v1/events/global?heartbeat_seconds=0.05&max_ticks=1",
            headers={"Last-Event-ID": "theme:3"},
        )
        assert resp_same_hdr.status_code == 200
        assert not [
            f for f in _parse_sse(resp_same_hdr.text) if f.get("event") == "theme.changed"
        ]

        # 4. Reconnect with query param ?last_theme_revision=2 recovers revision 3
        resp_resume_qs = client.get(
            "/v1/events/global?last_theme_revision=2&heartbeat_seconds=0.05&max_ticks=1"
        )
        assert resp_resume_qs.status_code == 200
        resumed_qs = [
            f for f in _parse_sse(resp_resume_qs.text) if f.get("event") == "theme.changed"
        ]
        assert resumed_qs == [
            {
                "id": "theme:3",
                "event": "theme.changed",
                "data": {"revision": 3},
            }
        ]

        # 5. Legacy Last-Event-ID format (act:<id>) continues working and does not emit theme.changed
        now = datetime.now(UTC)
        act_store.record_event(
            AgentActivityEvent(
                event_id="ev-legacy-1",
                conversation_id="conv-leg",
                turn_id="turn-1",
                execution_id="exec-1",
                user_id="user-a",
                workspace_id=None,
                agent_id="agent:main",
                parent_agent_id=None,
                event_type=AgentActivityEventType.TURN_STARTED,
                sequence=1,
                summary="legacy one",
                payload={},
                visibility=ActivityVisibility.PUBLIC,
                created_at=now,
            )
        )
        act_store.record_event(
            AgentActivityEvent(
                event_id="ev-legacy-2",
                conversation_id="conv-leg",
                turn_id="turn-2",
                execution_id="exec-1",
                user_id="user-a",
                workspace_id=None,
                agent_id="agent:main",
                parent_agent_id=None,
                event_type=AgentActivityEventType.TURN_COMPLETED,
                sequence=2,
                summary="legacy two",
                payload={},
                visibility=ActivityVisibility.PUBLIC,
                created_at=now,
            )
        )
        resp_legacy = client.get(
            "/v1/events/global?heartbeat_seconds=0.05&max_ticks=1",
            headers={"Last-Event-ID": "act:1"},
        )
        assert resp_legacy.status_code == 200
        legacy_frames = _parse_sse(resp_legacy.text)
        assert any(f.get("id") == "act:2" for f in legacy_frames)
        assert not [f for f in legacy_frames if f.get("event") == "theme.changed"]

        # 5b. Last-Event-ID: theme:1 combined with explicit query cursor ?last_activity_id=1
        # preserves the query cursor without resetting it to latest
        resp_combined = client.get(
            "/v1/events/global?last_activity_id=1&heartbeat_seconds=0.05&max_ticks=1",
            headers={"Last-Event-ID": "theme:1"},
        )
        assert resp_combined.status_code == 200
        combined_frames = _parse_sse(resp_combined.text)
        assert any(f.get("id") == "act:2" for f in combined_frames)
        assert any(f.get("id") == "theme:3" and f.get("event") == "theme.changed" for f in combined_frames)

        # 6. Strict per-user isolation: user-b with last_theme_revision=0 sees nothing from user-a
        active_user["id"] = "user-b"
        resp_b = client.get(
            "/v1/events/global?last_theme_revision=0&heartbeat_seconds=0.05&max_ticks=1"
        )
        assert resp_b.status_code == 200
        b_frames = _parse_sse(resp_b.text)
        assert not [f for f in b_frames if f.get("event") == "theme.changed"]
        b_hb = [f for f in b_frames if f.get("event") == "heartbeat"]
        assert b_hb and b_hb[-1]["data"]["last_theme_revision"] == 0
    finally:
        set_activity_signal_bus(prev_bus)
        engine.dispose()
