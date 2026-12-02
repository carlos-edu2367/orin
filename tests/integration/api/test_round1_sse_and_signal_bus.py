"""Regression tests for Round 1 blockers B-13, B-14 and non-blockers NB-02, NB-03."""
from __future__ import annotations

import asyncio
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import insert

from agentos.api.gateway import create_app
from agentos.api.memory_lint_routes import persist_instruction_lint_report
from agentos.api.security import AuthenticatedPrincipal
from agentos.bootstrap.production import compose_production_services
from agentos.events.signal_bus import ActivitySignalBus, set_activity_signal_bus
from agentos.persistence.postgres.multi_agent_events import PostgresMultiAgentEventRecorder
from agentos.persistence.postgres.schema import (
    conversation_activity_events,
    conversations,
    metadata,
)
from agentos.persistence.postgres.tool_activity import record_activity_exported
from agentos.persistence.sqlite import create_local_engine


def test_b13_global_sse_works_with_real_api_services_honors_last_event_id_and_stops_on_revocation(
    tmp_path: Path,
) -> None:
    """B-13: /v1/events/global uses real compose_production_services, honors Last-Event-ID, and halts on revocation."""
    db_url = f"sqlite+pysqlite:///{(tmp_path / 'global_prod.db').as_posix()}"
    engine = create_local_engine(db_url)
    try:
        metadata.create_all(engine)
        services = compose_production_services(engine, localhost_trust_enabled=False)
        app = create_app(services)
        principal = AuthenticatedPrincipal("user-sse", "cred-sse-1", frozenset({"api", "*"}))
        token = "pat_sse_real_services_123"
        services.security.add_pat(token, principal)
        headers = {"Authorization": f"Bearer {token}"}
        client = TestClient(app)

        now = datetime.now(UTC)
        with engine.begin() as conn:
            conn.execute(
                conversations.insert().values(
                    conversation_id="conv-g1",
                    user_id="user-sse",
                    title="Global SSE",
                    provider="openai",
                    model_id="gpt-4o",
                    state="active",
                    created_at=now,
                    updated_at=now,
                )
            )
            r1 = conn.execute(
                conversation_activity_events.insert().values(
                    event_id="ev-g1",
                    conversation_id="conv-g1",
                    execution_id="ex-1",
                    turn_id="t-1",
                    user_id="user-sse",
                    agent_id="agent:main",
                    sequence=1,
                    visibility="public",
                    event_type="turn.started",
                    summary="first",
                    payload={},
                    created_at=now,
                )
            )
            id1 = int(r1.inserted_primary_key[0])
            r2 = conn.execute(
                conversation_activity_events.insert().values(
                    event_id="ev-g2",
                    conversation_id="conv-g1",
                    execution_id="ex-1",
                    turn_id="t-2",
                    user_id="user-sse",
                    agent_id="agent:main",
                    sequence=2,
                    visibility="public",
                    event_type="turn.completed",
                    summary="during disconnect",
                    payload={},
                    created_at=now,
                )
            )
            id2 = int(r2.inserted_primary_key[0])

        # 1. Reconnect with Last-Event-ID: act:{id1} against real ApiServices (no AttributeError!)
        resp = client.get(
            "/v1/events/global?max_ticks=1&heartbeat_seconds=0.05",
            headers={**headers, "Last-Event-ID": f"act:{id1}"},
        )
        assert resp.status_code == 200
        assert f"id: act:{id2}" in resp.text
        assert "during disconnect" in resp.text
        assert f"id: act:{id1}" not in resp.text

        # 2. Unauthorized principal (missing 'api' scope) MUST be rejected on open
        unauth_principal = AuthenticatedPrincipal("user-no-api", "cred-no-api", frozenset({"read_only"}))
        services.security.add_pat("pat_no_api", unauth_principal)
        r_forbid = client.get(
            "/v1/events/global?max_ticks=1&heartbeat_seconds=0.05",
            headers={"Authorization": "Bearer pat_no_api"},
        )
        assert r_forbid.status_code == 403

        # 3. Mid-stream revocation MUST stop delivering subsequent events
        def _revoke_and_emit() -> None:
            time.sleep(0.08)
            services.security.revoke("cred-sse-1")
            with engine.begin() as conn:
                conn.execute(
                    insert(conversation_activity_events).values(
                        event_id="ev-after-revoke",
                        conversation_id="conv-g1",
                        execution_id="ex-1",
                        turn_id="t-3",
                        user_id="user-sse",
                        agent_id="agent:main",
                        sequence=3,
                        visibility="public",
                        event_type="turn.completed",
                        summary="LEAK_AFTER_REVOCATION",
                        payload={},
                        created_at=datetime.now(UTC),
                    )
                )
            from agentos.events.signal_bus import get_activity_signal_bus

            get_activity_signal_bus().notify("user:user-sse")

        t = threading.Thread(target=_revoke_and_emit, daemon=True)
        t.start()
        r_rev = client.get(
            "/v1/events/global?max_ticks=4&heartbeat_seconds=0.25",
            headers=headers,
        )
        t.join(timeout=2.0)
        assert r_rev.status_code == 200
        assert "LEAK_AFTER_REVOCATION" not in r_rev.text
    finally:
        engine.dispose()


def test_b14_event_stream_sse_accepts_missing_cursor_and_last_event_id_and_writers_notify_bus(
    tmp_path: Path,
) -> None:
    """B-14 & NB-03: /v1/events/streams/{id} handles no ?cursor= and Last-Event-ID; writers wake signal bus."""
    db_url = f"sqlite+pysqlite:///{(tmp_path / 'streams_b14.db').as_posix()}"
    engine = create_local_engine(db_url)
    bus = ActivitySignalBus(pulse_path=tmp_path / "activity.pulse", poll_interval_seconds=0.05)
    prev_bus = set_activity_signal_bus(bus)
    try:
        metadata.create_all(engine)
        services = compose_production_services(engine, localhost_trust_enabled=False)
        app = create_app(services)
        principal = AuthenticatedPrincipal("user-s14", "cred-s14", frozenset({"api", "*"}))
        token = "pat_s14_12345"
        services.security.add_pat(token, principal)
        headers = {"Authorization": f"Bearer {token}"}
        client = TestClient(app)

        open_resp = client.post("/v1/events/streams", json={"execution_ids": ["exec_14"]}, headers=headers)
        assert open_resp.status_code == 201
        stream_id = open_resp.json()["stream_id"]
        valid_cursor = open_resp.json()["cursor"]

        # 1. Connect WITHOUT ?cursor= -> 200 (never 409)
        r_no_cursor = client.get(
            f"/v1/events/streams/{stream_id}?max_ticks=1&heartbeat_seconds=0.05",
            headers=headers,
        )
        assert r_no_cursor.status_code == 200

        # 2. Reconnect with Last-Event-ID (both raw evt_... and signed cursor) -> 200
        r_raw_last = client.get(
            f"/v1/events/streams/{stream_id}?max_ticks=1&heartbeat_seconds=0.05",
            headers={**headers, "Last-Event-ID": "evt_unknown_legacy_123"},
        )
        assert r_raw_last.status_code == 200

        r_signed_last = client.get(
            f"/v1/events/streams/{stream_id}?max_ticks=1&heartbeat_seconds=0.05",
            headers={**headers, "Last-Event-ID": valid_cursor},
        )
        assert r_signed_last.status_code == 200

        # 3. Explicit invalid ?cursor= MUST still return 409
        r_bad = client.get(
            f"/v1/events/streams/{stream_id}?cursor=tampered-cursor&max_ticks=1&heartbeat_seconds=0.05",
            headers=headers,
        )
        assert r_bad.status_code == 409

        # 4. Writers for tool_activity_events, multi_agent_events and instruction_lint_reports notify bus!
        g0 = bus.generation("user:user-s14")
        record_activity_exported(engine, user_id="user-s14", export_id="exp-1", filters={}, row_count=1)
        g1 = bus.generation("user:user-s14")
        assert g1 > g0

        from agentos.events import DataClassification, EventEnvelope

        recorder = PostgresMultiAgentEventRecorder(engine)
        recorder.record_event(
            EventEnvelope(
                event_id="ma-evt-1",
                event_type="DelegationCreated",
                event_version=1,
                source="multi-agent",
                user_id="user-s14",
                workspace_id=None,
                agent_id="agent:child",
                execution_id="exec_14",
                correlation_id="corr-1",
                causation_id=None,
                sequence=1,
                occurred_at=datetime.now(UTC),
                classification=DataClassification.INTERNAL,
                payload={"hello": "world"},
            )
        )
        g2 = bus.generation("user:user-s14")
        assert g2 > g1

        # Reconnect using the exact Last-Event-ID emitted by the stream (ma-evt-1) -> 200 and skips ma-evt-1!
        r_after_ma = client.get(
            f"/v1/events/streams/{stream_id}?max_ticks=1&heartbeat_seconds=0.05",
            headers={**headers, "Last-Event-ID": "ma-evt-1"},
        )
        assert r_after_ma.status_code == 200
        assert "id: ma-evt-1" not in r_after_ma.text

        persist_instruction_lint_report(
            engine,
            "user-s14",
            "ws-1",
            {"contradiction_count": 0, "files_checked": [], "memories_checked": 0, "contradictions": []},
        )
        g3 = bus.generation("user:user-s14")
        assert g3 > g2
    finally:
        set_activity_signal_bus(prev_bus)
        engine.dispose()


def test_nb02_signal_bus_monotonic_generation_prevents_missed_wakeup(tmp_path: Path) -> None:
    """NB-02: notify() firing right before wait() must wake wait() immediately instead of stalling."""
    bus = ActivitySignalBus(pulse_path=tmp_path / "race.pulse", poll_interval_seconds=0.05)

    async def _run() -> tuple[bool, float]:
        bus.notify("user:race", touch_pulse=True)
        t0 = time.monotonic()
        woke = await bus.wait("user:race", timeout=0.6, poll_interval_seconds=0.05)
        return woke, time.monotonic() - t0

    woke, elapsed = asyncio.run(_run())
    assert woke is True
    assert elapsed < 0.2
