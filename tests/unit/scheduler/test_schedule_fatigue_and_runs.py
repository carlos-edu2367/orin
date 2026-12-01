"""Onda 2 (R-24, R-25): Schedule fatigue rule, run history, real run-now and worker reconciliation."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa

from agentos.agentic.events import AgentActivityEventType
from agentos.api import (
    ApiServices,
    AuthenticatedPrincipal,
    InMemoryClientEventStream,
    InMemorySecurityService,
    create_app,
)
from agentos.conversations.chat import PostgresChatStore
from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
from agentos.persistence.postgres.migrate import upgrade
from agentos.persistence.postgres.schema import (
    provider_configurations,
    provider_model_catalog,
    schedule_occurrences,
    schedules,
)
from agentos.persistence.sqlite import create_local_engine
from agentos.scheduler.scheduled_chats import (
    AUTO_PAUSE_REASON_FAILURES,
    FATIGUE_AUTO_PAUSE_THRESHOLD,
    ScheduleConflictError,
    ScheduledChatInput,
    ScheduledChatService,
    ScheduledChatUpdate,
)
from agentos.workers.chat import ChatWorker


def _engine(tmp_path: Path, name: str = "sched.db"):
    engine = create_local_engine(f"sqlite:///{(tmp_path / name).as_posix()}")
    upgrade(engine, "head")
    return engine


def _seed_provider(engine, user_id: str = "user-1") -> None:
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            sa.insert(provider_configurations).values(
                user_id=user_id,
                provider="openai",
                secret_ref=f"secret:{user_id}:openai",
                enabled=True,
                catalog_refreshed_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        conn.execute(
            sa.insert(provider_model_catalog).values(
                user_id=user_id,
                provider="openai",
                model_id="gpt-test",
                display_name="GPT Test",
                capabilities=[],
                input_modalities=[],
                output_modalities=[],
                refreshed_at=now,
                created_at=now,
                updated_at=now,
            )
        )


def test_migration_0073_upgrade_and_downgrade(tmp_path: Path) -> None:
    db_path = tmp_path / "mig_0073.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    command.upgrade(cfg, "0072_conversation_permission_grants")
    command.upgrade(cfg, "0073_schedule_fatigue_and_runs")

    engine = create_local_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        insp = sa.inspect(engine)
        sched_cols = {c["name"] for c in insp.get_columns("schedules")}
        assert {
            "consecutive_failures",
            "last_run_at",
            "last_status",
            "last_error",
            "last_turn_id",
            "auto_paused_reason",
            "enabled_at",
        } <= sched_cols
        occ_cols = {c["name"] for c in insp.get_columns("schedule_occurrences")}
        assert {"finished_at", "error_message", "trigger_source", "idempotency_key"} <= occ_cols
        occ_indexes = {idx["name"] for idx in insp.get_indexes("schedule_occurrences")}
        assert "uq_schedule_occurrence_idempotency" in occ_indexes
    finally:
        engine.dispose()

    command.downgrade(cfg, "0072_conversation_permission_grants")
    command.upgrade(cfg, "0073_schedule_fatigue_and_runs")


def test_fatigue_rule_first_failure_notifies_10th_auto_pauses_resume_resets_and_exempt_sources(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    _seed_provider(engine)
    now = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
    svc = ScheduledChatService(engine, clock=lambda: now)

    created = svc.create(
        "user-1",
        ScheduledChatInput(
            message="Gerar resumo matinal",
            provider="openai",
            model_id="gpt-test",
            timezone="UTC",
            recurrence="hourly",
        ),
        idempotency_key="idem-fatigue-1",
    )
    sid = str(created["schedule_id"])

    # 1st failure -> notifies
    r1 = svc.record_turn_outcome(sid, turn_id="t-1", status="failed", error="provider timeout")
    assert r1 is not None
    assert r1["consecutive_failures"] == 1
    assert r1["notify_kind"] == "first_failure"
    assert r1["state"] == "ACTIVE"

    # Failures 2..9 -> no extra notification, still ACTIVE
    for i in range(2, FATIGUE_AUTO_PAUSE_THRESHOLD):
        ri = svc.record_turn_outcome(sid, turn_id=f"t-{i}", status="failed", error=f"err {i}")
        assert ri is not None
        assert ri["consecutive_failures"] == i
        assert ri["notify_kind"] is None
        assert ri["state"] == "ACTIVE"

    # waiting_user and cancelled do NOT increment failure counter
    rw = svc.record_turn_outcome(sid, turn_id="t-wait", status="waiting_user")
    assert rw is not None and rw["consecutive_failures"] == FATIGUE_AUTO_PAUSE_THRESHOLD - 1
    rc = svc.record_turn_outcome(sid, turn_id="t-cancel", status="cancelled")
    assert rc is not None and rc["consecutive_failures"] == FATIGUE_AUTO_PAUSE_THRESHOLD - 1

    # 10th consecutive failure -> auto-pauses with auto_paused_failures and notifies
    r10 = svc.record_turn_outcome(sid, turn_id="t-10", status="failed", error="err 10")
    assert r10 is not None
    assert r10["consecutive_failures"] == FATIGUE_AUTO_PAUSE_THRESHOLD
    assert r10["state"] == "PAUSED"
    assert r10["auto_paused_reason"] == AUTO_PAUSE_REASON_FAILURES
    assert r10["notify_kind"] == "auto_paused"

    # Resuming via update(state="ACTIVE") resets counter and clears auto_paused_reason
    resumed = svc.update("user-1", sid, ScheduledChatUpdate(state="ACTIVE"))
    assert resumed["state"] == "ACTIVE"
    assert resumed["consecutive_failures"] == 0
    assert resumed["auto_paused_reason"] is None
    assert resumed["enabled_at"] is not None

    # Success also resets consecutive_failures
    svc.record_turn_outcome(sid, turn_id="t-11", status="failed", error="blip")
    ok = svc.record_turn_outcome(sid, turn_id="t-12", status="succeeded")
    assert ok is not None
    assert ok["consecutive_failures"] == 0
    assert ok["error"] is None

    # Exempt sources (wakeup/monitor/subagent) are NEVER auto-paused
    for exempt_source in ("wakeup", "monitor", "subagent"):
        ex = svc.create(
            "user-1",
            ScheduledChatInput(
                message=f"Internal {exempt_source}",
                provider="openai",
                model_id="gpt-test",
                timezone="UTC",
                recurrence="once",
                fire_at=now + timedelta(hours=1),
                source=exempt_source,
            ),
            idempotency_key=f"idem-{exempt_source}",
        )
        ex_sid = str(ex["schedule_id"])
        for n in range(1, 13):
            res = svc.record_turn_outcome(ex_sid, turn_id=f"ex-{exempt_source}-{n}", status="failed", error="boom")
            assert res is not None
            assert res["state"] == "ACTIVE"
            assert res["notify_kind"] is None
            assert res["auto_paused_reason"] is None


def test_worker_reconciles_provider_unavailable_and_legacy_fake_store_compat(tmp_path: Path) -> None:
    engine = _engine(tmp_path, "worker_sched.db")
    _seed_provider(engine)
    activity_store = PostgresAgenticActivityStore(engine, "test-secret-key-0123456789")
    chat_store = PostgresChatStore(engine, activity_store=activity_store)
    svc = ScheduledChatService(engine)

    created = svc.create(
        "user-1",
        ScheduledChatInput(
            message="Checar fila",
            provider="openai",
            model_id="gpt-test",
            timezone="UTC",
            recurrence="hourly",
        ),
        idempotency_key="idem-worker-1",
    )
    sid = str(created["schedule_id"])
    run_res = svc.run_now("user-1", sid, idempotency_key="run-key-1")
    turn_id = str(run_res["turn_id"])

    def _failing_runtime_factory(turn: dict[str, object]):
        raise RuntimeError("upstream 503 unavailable")

    worker = ChatWorker(chat_store, runtime_factory=_failing_runtime_factory, workspace_root=str(tmp_path))
    worker.run(turn_id)

    listed = svc.list("user-1")["items"]
    entry = next(item for item in listed if item["schedule_id"] == sid)
    assert entry["consecutive_failures"] == 1
    assert entry["last_status"] == "failed"
    assert "upstream 503 unavailable" in str(entry["last_error"])

    # notification.pushed was recorded in activity_store
    from agentos.persistence.postgres.schema import conversation_activity_events

    with engine.connect() as conn:
        ev_types = [
            str(r)
            for r in conn.execute(
                sa.select(conversation_activity_events.c.event_type).where(
                    conversation_activity_events.c.conversation_id == str(run_res["conversation_id"])
                )
            ).scalars().all()
        ]
    assert AgentActivityEventType.NOTIFICATION_PUSHED.value in ev_types

    # Legacy fake store without error_message parameter works without TypeError
    calls: list[tuple[bool, str | None]] = []

    class _LegacyStore:
        _engine = engine

        def finish(self, turn: dict[str, object], *, failed: bool = False, code: str | None = None) -> None:
            calls.append((failed, code))

    legacy_worker = ChatWorker(_LegacyStore(), workspace_root=str(tmp_path))  # type: ignore[arg-type]
    legacy_worker._finish_store({"turn_id": "t-legacy"}, failed=True, code="provider_unavailable", error_message="boom")
    assert calls == [(True, "provider_unavailable")]


def test_http_run_now_idempotency_conflicts_and_list_runs_pagination(tmp_path: Path) -> None:
    engine = _engine(tmp_path, "http_sched.db")
    _seed_provider(engine, "user-1")
    _seed_provider(engine, "user-2")
    svc = ScheduledChatService(engine)

    security = InMemorySecurityService()
    security.add_pat("pat-u1", AuthenticatedPrincipal("user-1", "cred-1", frozenset({"api"})))
    security.add_pat("pat-u2", AuthenticatedPrincipal("user-2", "cred-2", frozenset({"api"})))
    services = ApiServices(
        security=security,
        events=InMemoryClientEventStream(),
        scheduled_chats=svc,
    )
    client = TestClient(create_app(services))
    h1 = {"Authorization": "Bearer pat-u1"}
    h2 = {"Authorization": "Bearer pat-u2"}

    created = svc.create(
        "user-1",
        ScheduledChatInput(
            message="Rodar relatorio",
            provider="openai",
            model_id="gpt-test",
            timezone="UTC",
            recurrence="hourly",
        ),
        idempotency_key="idem-http-1",
    )
    sid = str(created["schedule_id"])

    # Profile B gets 404 on /runs and /run-now
    assert client.get(f"/v1/schedules/{sid}/runs", headers=h2).status_code == 404
    assert client.post(
        f"/v1/schedules/{sid}/run-now",
        headers={**h2, "Idempotency-Key": "k-b"},
    ).status_code == 404

    # First run-now -> 202 created
    r1 = client.post(f"/v1/schedules/{sid}/run-now", headers={**h1, "Idempotency-Key": "k-run-1"})
    assert r1.status_code == 202
    b1 = r1.json()
    assert b1["accepted"] is True
    assert b1["deduplicated"] is False
    assert b1["turn_id"]

    # Same Idempotency-Key -> 202 deduplicated returning same occurrence
    r1_dup = client.post(f"/v1/schedules/{sid}/run-now", headers={**h1, "Idempotency-Key": "k-run-1"})
    assert r1_dup.status_code == 202
    b1_dup = r1_dup.json()
    assert b1_dup["deduplicated"] is True
    assert b1_dup["occurrence_id"] == b1["occurrence_id"]

    # Different Idempotency-Key while previous turn is still queued/running -> 409 schedule_already_running
    r_overlap = client.post(f"/v1/schedules/{sid}/run-now", headers={**h1, "Idempotency-Key": "k-run-2"})
    assert r_overlap.status_code == 409
    assert r_overlap.json()["error"]["code"] == "schedule_already_running"

    # Mark turn finished, pause schedule -> 409 schedule_not_active
    svc.record_turn_outcome(sid, turn_id=str(b1["turn_id"]), status="succeeded")
    svc.update("user-1", sid, ScheduledChatUpdate(state="PAUSED"))
    r_paused = client.post(f"/v1/schedules/{sid}/run-now", headers={**h1, "Idempotency-Key": "k-run-3"})
    assert r_paused.status_code == 409
    assert r_paused.json()["error"]["code"] == "schedule_not_active"

    # GET /v1/schedules/{id}/runs returns newest runs with status & trigger_source
    runs_resp = client.get(f"/v1/schedules/{sid}/runs?limit=10", headers=h1)
    assert runs_resp.status_code == 200
    runs_data = runs_resp.json()
    assert len(runs_data["runs"]) == 1
    assert runs_data["runs"][0]["status"] == "SUCCEEDED"
    assert runs_data["runs"][0]["trigger_source"] == "run_now"
    assert runs_data["runs"][0]["turn_id"] == b1["turn_id"]
