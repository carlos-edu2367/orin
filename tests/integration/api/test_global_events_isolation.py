from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import sqlalchemy as sa
from fastapi.testclient import TestClient

from agentos.agentic.events import ActivityVisibility, AgentActivityEvent, AgentActivityEventType
from agentos.api.gateway import create_app
from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
from agentos.persistence.postgres.schema import instruction_lint_reports, metadata
from agentos.api.security import AuthenticatedPrincipal


def test_global_events_stream_isolates_profile_a_from_profile_b(tmp_path: Path) -> None:
    engine = sa.create_engine(f"sqlite+pysqlite:///{tmp_path / 'global_events.db'}")
    metadata.create_all(engine)
    store = PostgresAgenticActivityStore(engine, cursor_secret="test-secret")
    now = datetime.now(UTC)

    # Record sensitive activity & lint report belonging strictly to Profile A
    store.record_event(
        AgentActivityEvent(
            event_id="evt-secret-profile-a",
            conversation_id="conv-profile-a",
            turn_id="turn-a-1",
            execution_id="exec-a-1",
            user_id="profile-a",
            workspace_id=None,
            agent_id="agent:main",
            parent_agent_id=None,
            event_type=AgentActivityEventType.TURN_STARTED,
            sequence=1,
            summary="SEGREDOS_DO_PERFIL_A",
            payload={},
            visibility=ActivityVisibility.PUBLIC,
            created_at=now,
        )
    )
    with engine.begin() as conn:
        conn.execute(
            instruction_lint_reports.insert().values(
                user_id="profile-a",
                workspace_key="ws-secret-a",
                contradiction_count=3,
                report_json={"contradictions": ["secret-a"]},
                created_at=now,
            )
        )

    active_user = {"id": "profile-b"}

    class _Security:
        def authenticate(self, **_kwargs):
            return AuthenticatedPrincipal(
                user_id=active_user["id"],
                credential_ref=f"cred-{active_user['id']}",
                scopes=frozenset({"*"}),
                session_id=f"sess-{active_user['id']}",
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
    app = create_app(services)
    client = TestClient(app)

    # Profile B requesting from cursor 0 MUST NEVER see Profile A's events
    resp_b = client.get(
        "/v1/events/global?last_activity_id=0&last_lint_report_id=0&heartbeat_seconds=0.05&max_ticks=1"
    )
    assert resp_b.status_code == 200
    assert "SEGREDOS_DO_PERFIL_A" not in resp_b.text
    assert "evt-secret-profile-a" not in resp_b.text
    assert "ws-secret-a" not in resp_b.text
    assert "event: heartbeat" in resp_b.text

    # Profile A requesting from cursor 0 DOES receive its own events
    active_user["id"] = "profile-a"
    resp_a = client.get(
        "/v1/events/global?last_activity_id=0&last_lint_report_id=0&heartbeat_seconds=0.05&max_ticks=1"
    )
    assert resp_a.status_code == 200
    assert "SEGREDOS_DO_PERFIL_A" in resp_a.text
    assert "evt-secret-profile-a" in resp_a.text
    assert "event: activity.updated" in resp_a.text
    assert "event: notification.pushed" in resp_a.text
