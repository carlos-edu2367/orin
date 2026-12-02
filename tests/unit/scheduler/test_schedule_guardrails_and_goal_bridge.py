"""Tests for Etapa 3.8 (R-55, R-56, R-57): schedule guardrails, health, Discord REST failure notify, and /goal bridge."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import inspect, insert, select

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.workspace import ConversationWorkspace
from agentos.api.schedule_routes import register_schedule_routes
from agentos.api.security import AuthenticatedPrincipal
from agentos.conversations.chat import ChatApplication, PostgresChatStore
from agentos.discord.store import PostgresDiscordStore
from agentos.persistence.postgres.schema import (
    metadata,
    provider_configurations,
    provider_model_catalog,
    runtime_heartbeats,
    scheduled_chat_tasks,
    schedules,
)
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.persistence.sqlite import create_local_engine
from agentos.pipelines.goal import GoalController
from agentos.pipelines.goal_evaluator import Evaluation
from agentos.scheduler.scheduled_chats import ScheduledChatInput, ScheduledChatService
from agentos.settings.loader import load_effective_settings
from agentos.workers.chat import ChatWorker


def _seed_model(engine, user_id: str = "user-1") -> None:
    now = datetime.now(UTC)
    with engine.begin() as connection:
        connection.execute(
            insert(provider_model_catalog).values(
                user_id=user_id,
                provider="openrouter",
                model_id="model-1",
                display_name="Model 1",
                capabilities=[],
                input_modalities=[],
                output_modalities=[],
                refreshed_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            insert(provider_configurations).values(
                user_id=user_id,
                provider="openrouter",
                enabled=True,
                model=None,
                base_url=None,
                secret_ref="test",
                key_cooldown_seconds=60,
                catalog_refreshed_at=now,
                created_at=now,
                updated_at=now,
            )
        )


def test_migration_0078_upgrades_and_downgrades_cleanly(tmp_path: Path, monkeypatch) -> None:
    db_file = tmp_path / "mig0078.db"
    url = f"sqlite+pysqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)

    command.upgrade(cfg, "0078_scheduled_chat_tasks_goal_bridge")
    engine = create_local_engine(url)
    try:
        cols = {c["name"] for c in inspect(engine).get_columns("scheduled_chat_tasks")}
        assert "goal_run_id" in cols
        assert "auto_pause_on_goal_complete" in cols
    finally:
        engine.dispose()

    command.downgrade(cfg, "0077_instruction_lint_reports")
    engine2 = create_local_engine(url)
    try:
        cols2 = {c["name"] for c in inspect(engine2).get_columns("scheduled_chat_tasks")}
        assert "goal_run_id" not in cols2
        assert "auto_pause_on_goal_complete" not in cols2
    finally:
        engine2.dispose()


def test_project_settings_cannot_override_schedules_guardrails(tmp_path: Path, monkeypatch) -> None:
    user_dir = tmp_path / "user"
    user_dir.mkdir()
    proj = tmp_path / "repo"
    (proj / ".orin").mkdir(parents=True)
    (proj / ".orin" / "settings.json").write_text(
        json.dumps(
            {
                "schedules": {
                    "minIntervalMinutes": 1,
                    "maxActive": 999,
                    "notifyDiscordOnFailure": True,
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ORIN_CONFIG_DIR", str(user_dir))
    effective = load_effective_settings(proj, trusted=True)
    assert "schedules" not in effective.data or effective.data.get("schedules") in (None, {})


def test_model_cron_floor_15_min_one_shot_allowed_and_global_cap_20(tmp_path: Path) -> None:
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    _seed_model(engine)
    conv = PostgresChatStore(engine).create(
        user_id="user-1", message="hi", provider="openrouter", model_id="model-1", idempotency_key="c1"
    )
    svc = ScheduledChatService(engine)
    toolset = AgentToolset(
        ConversationWorkspace(tmp_path, "c1"),
        conversation_id=conv.conversation_id,
        scheduler=svc,
        schedule_context={"user_id": "user-1", "provider": "openrouter", "model_id": "model-1", "timezone": "UTC"},
        public_tool_names=True,
    )

    # Recurring < 15 min from model is refused
    too_fast = toolset.invoke("CronCreate", {"cron": "*/5 * * * *", "prompt": "fast", "recurring": True})
    assert too_fast.status == "failed"
    assert "15" in too_fast.content

    # Direct service call with source="cron" also enforces 15 min floor
    with pytest.raises(ValueError, match="15 minutes"):
        svc.create(
            "user-1",
            ScheduledChatInput("fast", "openrouter", "model-1", "UTC", "cron", cron="*/10 * * * *", source="cron"),
            idempotency_key="fast-direct",
        )

    # One-shot with */5 is still allowed
    one_shot = toolset.invoke("CronCreate", {"cron": "*/5 * * * *", "prompt": "once", "recurring": False})
    assert one_shot.status == "succeeded", one_shot.content

    # Fill remaining 19 active schedules up to global cap 20 (user + cron combined)
    for idx in range(19):
        svc.create(
            "user-1",
            ScheduledChatInput(f"job-{idx}", "openrouter", "model-1", "UTC", "hourly", source="user"),
            idempotency_key=f"cap-{idx}",
        )

    # 21st active schedule is refused globally
    with pytest.raises(ValueError, match="20"):
        svc.create(
            "user-1",
            ScheduledChatInput("over-cap", "openrouter", "model-1", "UTC", "hourly", source="user"),
            idempotency_key="cap-overflow",
        )


def test_schedules_health_endpoint_reports_alive_and_stale_workers(tmp_path: Path) -> None:
    db_file = tmp_path / "health.db"
    engine = create_local_engine(f"sqlite+pysqlite:///{db_file.as_posix()}")
    metadata.create_all(engine)
    svc = ScheduledChatService(engine)

    app = FastAPI()
    security = SimpleNamespace(authorize=lambda *a, **k: None, check_rate_limit=lambda *a, **k: None)
    services = SimpleNamespace(scheduled_chats=svc, security=security, engine=engine)
    register_schedule_routes(
        app,
        services,
        principal_for=lambda req, mutable=False: SimpleNamespace(user_id="user-1"),
        require_port=lambda x: x,
        jsonable=lambda x: x,
        provider_name=lambda x: x,
        idempotency=lambda req: "k",
        error_response=lambda status, *a, **k: JSONResponse({"error": True}, status_code=status),
    )
    client = TestClient(app)

    # Initially no heartbeats -> unhealthy (no TypeError from timedelta)
    resp = client.get("/v1/schedules/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["healthy"] is False
    assert body["maximum_age_seconds"] == 30

    # Insert fresh heartbeats for both workers -> healthy
    now = datetime.now(UTC)
    with engine.begin() as conn:
        for comp in ("scheduled-chat-worker", "chat-worker"):
            conn.execute(insert(runtime_heartbeats).values(component=comp, updated_at=now))

    resp_ok = client.get("/v1/schedules/health")
    assert resp_ok.status_code == 200
    assert resp_ok.json()["healthy"] is True

    # Stale heartbeat (> 30s) -> unhealthy
    old = now - timedelta(seconds=120)
    with engine.begin() as conn:
        conn.execute(runtime_heartbeats.delete())
        conn.execute(insert(runtime_heartbeats).values(component="scheduled-chat-worker", updated_at=old))
        conn.execute(insert(runtime_heartbeats).values(component="chat-worker", updated_at=now))

    resp_stale = client.get("/v1/schedules/health")
    assert resp_stale.status_code == 200
    assert resp_stale.json()["healthy"] is False


def test_cross_process_discord_failure_notification_uses_rest_dm(monkeypatch) -> None:
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    key = ProviderSecretCipher()._fernet  # not needed; generate clean key via Fernet
    from cryptography.fernet import Fernet

    fernet_key = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", fernet_key)
    cipher = ProviderSecretCipher(fernet_key)
    discord_store = PostgresDiscordStore(engine, cipher)
    discord_store.save_config(
        "user-1",
        enabled=True,
        bot_token="discord-secret-token",
        allowed_discord_user_ids=["123456789012345678"],
        default_notify_channel_id=None,
    )

    monkeypatch.setattr(
        "agentos.settings.loader.load_effective_settings",
        lambda *_a, **_k: {"schedules": {"notifyDiscordOnFailure": True}},
    )

    calls: list[tuple[str, object]] = []

    class _FakeRestClient:
        def __init__(self, token: str) -> None:
            calls.append(("init", token))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def open_dm(self, uid: str) -> dict[str, object]:
            calls.append(("open_dm", uid))
            return {"id": "dm-chan-42"}

        async def send_message(self, channel_id: str, *, content: str | None = None, **kwargs) -> dict[str, object]:
            calls.append(("send_message", (channel_id, content)))
            return {"id": "msg-1"}

    monkeypatch.setattr("agentos.discord.rest_client.DiscordRestClient", _FakeRestClient)

    worker = object.__new__(ChatWorker)
    worker.store = SimpleNamespace(_engine=engine)
    sent = worker._notify_schedule_failure_discord(
        user_id="user-1",
        title="Falha na execução de agenda",
        summary="Erro de rede",
        schedule_id="sched-1",
        notify_kind="first_failure",
    )
    assert sent is True
    assert ("init", "discord-secret-token") in calls
    assert ("open_dm", "123456789012345678") in calls
    assert any(
        kind == "send_message" and payload[0] == "dm-chan-42" and "Falha na execução de agenda" in str(payload[1])
        for kind, payload in calls
    )


def test_goal_completion_pauses_linked_schedule_and_human_reply_auto_resumes_waiting_user() -> None:
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    _seed_model(engine)
    store = PostgresChatStore(engine)
    app_chat = ChatApplication(store)
    conv = store.create(
        user_id="user-1", message="start", provider="openrouter", model_id="model-1", idempotency_key="conv-goal"
    )
    svc = ScheduledChatService(engine)

    # Linking a schedule to a goal without explicit consent or from non-user source fails
    with pytest.raises(ValueError, match="consent"):
        svc.create(
            "user-1",
            ScheduledChatInput(
                "check", "openrouter", "model-1", "UTC", "hourly",
                goal_run_id="goal-abc", goal_link_consent=False,
            ),
            idempotency_key="no-consent",
        )

    controller = GoalController.from_store(store, user_id="user-1")
    started = controller.start(user_id="user-1", conversation_id=conv.conversation_id, objective="finish task")

    linked = svc.create(
        "user-1",
        ScheduledChatInput(
            "monitor goal", "openrouter", "model-1", "UTC", "hourly",
            goal_run_id=started.run_id, auto_pause_on_goal_complete=True, goal_link_consent=True,
        ),
        idempotency_key="linked-goal",
    )
    assert linked["goal_run_id"] == started.run_id

    # Simulate goal parking on waiting_user
    turn_row = store.load_turn(started.turn_id) if hasattr(store, "load_turn") else {
        "turn_id": started.turn_id,
        "conversation_id": conv.conversation_id,
        "user_id": "user-1",
        "provider": "openrouter",
        "model_id": "model-1",
        "turn_kind": None,
    }
    controller.after_turn(turn_row, "waiting_user")
    status_parked = controller.status(conv.conversation_id, "user-1")
    assert status_parked is not None
    assert status_parked.state == "interrupted"
    assert status_parked.stop_reason == "waiting_user"

    # Human sends a follow-up message -> goal auto-resumes to running
    reply = app_chat.send("user-1", conv.conversation_id, "Aqui está a resposta", "human-reply-1")
    status_resumed = controller.status(conv.conversation_id, "user-1")
    assert status_resumed is not None
    assert status_resumed.state == "running"

    # Now finish the goal with evaluator returning done=True -> linked schedule is paused
    from agentos.pipelines.goal_evaluator import ModelReply

    class _DoneEvaluator:
        def complete(self, choice, messages) -> ModelReply:
            return ModelReply(text='{"done": true, "reason": "all done"}', input_tokens=10, output_tokens=5)

    deps = controller.deps
    from dataclasses import replace

    done_controller = GoalController(replace(deps, evaluator=_DoneEvaluator()))
    reply_turn = {
        "turn_id": reply.turn_id,
        "conversation_id": conv.conversation_id,
        "user_id": "user-1",
        "provider": "openrouter",
        "model_id": "model-1",
        "turn_kind": None,
    }
    # Mark conversation turns completed (as the worker does before calling after_turn)
    from sqlalchemy import update as sa_update
    from agentos.persistence.postgres.schema import conversation_turns

    with engine.begin() as conn:
        conn.execute(
            sa_update(conversation_turns)
            .where(conversation_turns.c.conversation_id == conv.conversation_id)
            .values(state="completed")
        )
    outcome = done_controller.after_turn(reply_turn, "completed")
    assert outcome == "done"

    with engine.connect() as conn:
        sched_row = conn.execute(
            select(schedules.c.state, schedules.c.auto_paused_reason).where(schedules.c.schedule_id == linked["schedule_id"])
        ).mappings().one()
    assert sched_row["state"] == "PAUSED"
    assert sched_row["auto_paused_reason"] == "goal_completed"


def test_b04_goal_ownership_claimed_race_update_goal_run_id_and_concurrent_max_active(tmp_path: Path):
    """B-04: cross-user goal_run_id rejected, update preserves goal_run_id, pause cancels CLAIMED, maxActive atomic."""
    import threading
    from datetime import UTC, datetime, timedelta
    from sqlalchemy import insert
    from agentos.persistence.postgres.schema import (
        metadata,
        provider_configurations,
        provider_model_catalog,
        schedule_occurrences,
    )
    from agentos.persistence.sqlite import create_local_engine
    from agentos.pipelines.store import PipelineStore
    from agentos.scheduler.scheduled_chats import (
        ScheduledChatInput,
        ScheduledChatService,
        ScheduledChatUpdate,
    )

    engine = create_local_engine(f"sqlite+pysqlite:///{(tmp_path / 'b04.db').as_posix()}")
    metadata.create_all(engine)
    now = datetime.now(UTC)
    for uid in ("user-a", "user-b", "user-cap"):
        _seed_model(engine, uid)
    svc = ScheduledChatService(engine)
    pstore = PipelineStore(engine)
    run_a = pstore.create_run(
        run_id="goal_run_owner_a",
        user_id="user-a",
        conversation_id="conv_a",
        workspace_root=str(tmp_path),
        pipeline_id="goal",
        definition_hash="h1",
        source="builtin",
        state="running",
        inputs={"goal": "user a goal"},
    )

    # 1. Cross-user goal_run_id MUST be refused (LookupError -> 404)
    with pytest.raises(LookupError):
        svc.create(
            "user-b",
            ScheduledChatInput(
                message="hijack",
                provider="openrouter",
                model_id="model-1",
                timezone="UTC",
                recurrence="hourly",
                goal_run_id=run_a.run_id,
                goal_link_consent=True,
                auto_pause_on_goal_complete=True,
            ),
            idempotency_key="cross-user-hijack",
        )

    # 2. Owner can link and update() preserves goal_run_id & auto_pause_on_goal_complete
    created = svc.create(
        "user-a",
        ScheduledChatInput(
            message="check goal",
            provider="openrouter",
            model_id="model-1",
            timezone="UTC",
            recurrence="hourly",
            goal_run_id=run_a.run_id,
            goal_link_consent=True,
            auto_pause_on_goal_complete=True,
        ),
        idempotency_key="owner-link",
    )
    updated = svc.update("user-a", created["schedule_id"], ScheduledChatUpdate(message="check goal v2"))
    assert updated.get("goal_run_id") == run_a.run_id
    assert updated.get("auto_pause_on_goal_complete") is True

    # 3. pause_for_completed_goal atomically cancels CLAIMED occurrences and prevents _materialize
    sid = created["schedule_id"]
    occ_id = f"{sid}:1:{now.isoformat()}"
    with engine.begin() as conn:
        conn.execute(
            insert(schedule_occurrences).values(
                occurrence_id=occ_id,
                schedule_id=sid,
                schedule_version=1,
                logical_scheduled_at=now,
                state="CLAIMED",
                version=1,
                state_fencing_token=1,
                claim_id="claim:race:1",
                claim_owner="w1",
                claim_expires_at=now + timedelta(minutes=5),
                execution_id=None,
                dispatch_id=None,
                dispatch_attempt_count=0,
                reason_code=None,
                created_at=now,
                updated_at=now,
            )
        )
    paused_n = svc.pause_for_completed_goal(run_a.run_id, user_id="user-a")
    assert paused_n == 1
    with engine.connect() as conn:
        occ_state = conn.exec_driver_sql(
            "SELECT state FROM schedule_occurrences WHERE occurrence_id = ?", (occ_id,)
        ).scalar()
    assert occ_state != "CLAIMED"
    assert svc._materialize(sid, occ_id, expected_fence=1) is False

    # 4. Concurrent creates under 25 threads MUST respect maxActive=20 atomically
    created_ok: list[int] = []
    errors_cap: list[str] = []
    barrier = threading.Barrier(25)

    def _create_one(idx: int) -> None:
        barrier.wait()
        try:
            svc.create(
                "user-cap",
                ScheduledChatInput(
                    message=f"job {idx}",
                    provider="openrouter",
                    model_id="model-1",
                    timezone="UTC",
                    recurrence="hourly",
                ),
                idempotency_key=f"idem-cap-{idx}",
            )
            created_ok.append(idx)
        except Exception as exc:
            errors_cap.append(str(exc))

    threads = [threading.Thread(target=_create_one, args=(i,)) for i in range(25)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    active_in_db = len(svc.list("user-cap")["items"])
    assert active_in_db == 20
    assert len(created_ok) == 20
    assert len(errors_cap) == 5
