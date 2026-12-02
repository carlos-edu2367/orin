from __future__ import annotations

import csv
import io

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from agentos.api.activity_routes import register_activity_routes, sanitize_csv_cell
from agentos.api.contracts import ApplicationNotFoundError
from agentos.api.security import AuthenticatedPrincipal
from agentos.persistence.postgres.schema import metadata, tool_activity_events
from agentos.persistence.postgres.tool_activity import PostgresToolActivitySink


class _DummySecurity:
    def authorize(self, *args, **kwargs):
        return None


class _DummyServices:
    def __init__(self, engine):
        self.engine = engine
        self.security = _DummySecurity()


def _build_app(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'activity.db'}")
    metadata.create_all(engine)
    app = FastAPI()

    @app.exception_handler(ApplicationNotFoundError)
    async def _not_found(_req, _exc):
        from fastapi.responses import JSONResponse
        return JSONResponse({"error": {"code": "not_found"}}, status_code=404)

    def principal_for(request, *, mutable=False):
        uid = request.headers.get("X-Test-User", "user_a")
        return AuthenticatedPrincipal(
            user_id=uid,
            credential_ref=f"cred_{uid}",
            scopes=frozenset({"*"}),
            credential_kind="session",
            session_id="sess_1",
        )

    register_activity_routes(app, _DummyServices(engine), principal_for)
    return app, engine


def test_sanitize_csv_cell_blocks_all_formula_prefixes():
    assert sanitize_csv_cell("=CMD('calc')") == "'=CMD('calc')"
    assert sanitize_csv_cell("+1+1") == "'+1+1"
    assert sanitize_csv_cell("-1-1") == "'-1-1"
    assert sanitize_csv_cell("@SUM(A1:A2)") == "'@SUM(A1:A2)"
    assert sanitize_csv_cell("\t=1") == "'\t=1"
    assert sanitize_csv_cell("\r=1") == "'\r=1"
    assert sanitize_csv_cell("normal text") == "normal text"
    assert sanitize_csv_cell(None) == ""


def test_global_activity_filters_csv_export_and_audit_row(tmp_path):
    app, engine = _build_app(tmp_path)
    sink = PostgresToolActivitySink(engine)

    e1 = sink.record_attempt_decision(
        attempt_id="att_1",
        tool_name="run_command",
        decision="deny",
        layer="deny",
        rule="=CMD('|/C calc')",
        reason="+1 dangerous formula",
        user_id="user_a",
        conversation_id="conv_1",
        initiator_kind="schedule",
    )
    sink.record_attempt_outcome(
        attempt_id="att_2",
        tool_name="read_file",
        outcome="completed",
        summary="@SUM(A1:A2) ok",
        user_id="user_a",
        conversation_id="conv_2",
        initiator_kind="person",
    )
    sink.record_attempt_decision(
        attempt_id="att_b",
        tool_name="run_command",
        decision="allow",
        reason="-secret-b",
        user_id="user_b",
        conversation_id="conv_b",
        initiator_kind="person",
    )

    client = TestClient(app)

    # Filter by tool_name and initiator_kind
    resp = client.get("/v1/activity", params={"tool_name": "run_command", "initiator_kind": "schedule"})
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["items"]) == 1
    assert body["items"][0]["event_id"] == e1

    # Export CSV neutralizes dangerous formula cells and records activity.exported
    csv_resp = client.get("/v1/activity/export.csv")
    assert csv_resp.status_code == 200
    assert 'filename="orin-activity.csv"' in csv_resp.headers["content-disposition"]
    assert csv_resp.headers["cache-control"] == "private, no-store"
    rows = list(csv.DictReader(io.StringIO(csv_resp.text)))
    assert len(rows) == 2
    by_id = {r["event_id"]: r for r in rows}
    assert by_id[e1]["rule"].startswith("'=")
    assert by_id[e1]["reason"].startswith("'+")
    other_rows = [r for r in rows if r["event_id"] != e1]
    assert other_rows[0]["summary"].startswith("'@")
    assert "-secret-b" not in csv_resp.text

    # Audit row persisted in tool_activity_events with all NOT NULL columns filled
    with engine.connect() as conn:
        exported = conn.execute(
            select(tool_activity_events).where(tool_activity_events.c.event_type == "activity.exported")
        ).mappings().all()
    assert len(exported) == 1
    assert exported[0]["user_id"] == "user_a"
    assert exported[0]["event_id"].startswith("activity.exported:")
    assert exported[0]["event"]["row_count"] == 2

    # Explanation endpoint enforces profile isolation
    ok_exp = client.get(f"/v1/settings/permissions/explanations/{e1}")
    assert ok_exp.status_code == 200
    assert ok_exp.json()["layer"] == "deny"
    other_exp = client.get(
        f"/v1/settings/permissions/explanations/{e1}",
        headers={"X-Test-User": "user_b"},
    )
    assert other_exp.status_code == 404
