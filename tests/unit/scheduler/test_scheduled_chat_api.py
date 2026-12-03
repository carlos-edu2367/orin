from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import insert

from agentos.api import ApiServices, AuthenticatedPrincipal, InMemorySecurityService, create_app
from agentos.persistence.postgres.schema import metadata, provider_configurations, provider_model_catalog
from agentos.persistence.sqlite import create_local_engine, sqlite_url
from agentos.scheduler.scheduled_chats import ScheduledChatService


def test_scheduled_chat_http_flow_creates_lists_and_cancels_with_sqlite_foreign_keys(tmp_path: Path) -> None:
    now = datetime(2026, 8, 15, 12, tzinfo=UTC)
    engine = create_local_engine(sqlite_url(tmp_path / "scheduled-chat-api.db"))
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(insert(provider_model_catalog).values(
            user_id="user-1", provider="openrouter", model_id="model-1", display_name="Model",
            capabilities=["tools"], input_modalities=["text"], output_modalities=["text"],
            refreshed_at=now, created_at=now, updated_at=now,
        ))
        connection.execute(insert(provider_configurations).values(
            user_id="user-1", provider="openrouter", enabled=True, model=None,
            base_url=None, secret_ref="test", key_cooldown_seconds=60, catalog_refreshed_at=now,
            created_at=now, updated_at=now,
        ))

    security = InMemorySecurityService()
    security.add_pat("pat-test", AuthenticatedPrincipal("user-1", "credential-1", frozenset({"api"})))
    app = create_app(ApiServices(security=security, scheduled_chats=ScheduledChatService(engine, clock=lambda: now)))
    client = TestClient(app)
    headers = {"Authorization": "Bearer pat-test", "Idempotency-Key": "schedule-http-1"}

    created = client.post(
        "/v1/schedules",
        headers=headers,
        json={
            "message": "Verifique o relatório",
            "selection": {"provider": "openrouter", "model_id": "model-1"},
            "timezone": "UTC",
            "recurrence": {"kind": "hourly"},
            "project_id": None,
        },
    )
    assert created.status_code == 201
    schedule_id = created.json()["schedule_id"]

    listed = client.get("/v1/schedules", headers={"Authorization": "Bearer pat-test"})
    assert listed.status_code == 200
    assert listed.json()["items"][0]["schedule_id"] == schedule_id

    cancelled = client.delete(f"/v1/schedules/{schedule_id}", headers={**headers, "Idempotency-Key": "schedule-http-cancel-1"})
    assert cancelled.status_code == 204
    assert client.get("/v1/schedules", headers={"Authorization": "Bearer pat-test"}).json()["items"][0]["state"] == "CANCELLED"


def test_scheduled_chat_http_cron_edit_pause_resume_and_permanent_delete(tmp_path: Path) -> None:
    from agentos.persistence.postgres.schema import conversations

    now = datetime(2026, 8, 15, 12, tzinfo=UTC)
    engine = create_local_engine(sqlite_url(tmp_path / "scheduled-chat-crud.db"))
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(insert(provider_model_catalog).values([
            dict(
                user_id="user-1", provider="openrouter", model_id="model-1", display_name="Model One",
                capabilities=["tools"], input_modalities=["text"], output_modalities=["text"],
                refreshed_at=now, created_at=now, updated_at=now,
            ),
            dict(
                user_id="user-1", provider="google-antigravity", model_id="gemini-4-neon-high",
                display_name="Gemini 4 Neon (High)", capabilities=["tools"], input_modalities=["text"],
                output_modalities=["text"], refreshed_at=now, created_at=now, updated_at=now,
            ),
            dict(
                user_id="user-1", provider="google-antigravity", model_id="gemini-4-carbon-high",
                display_name="Gemini 4 Carbon (High)", capabilities=["tools"], input_modalities=["text"],
                output_modalities=["text"], refreshed_at=now, created_at=now, updated_at=now,
            ),
        ]))
        connection.execute(insert(provider_configurations).values([
            dict(
                user_id="user-1", provider="openrouter", enabled=True, model=None,
                base_url=None, secret_ref="test", key_cooldown_seconds=60, catalog_refreshed_at=now,
                created_at=now, updated_at=now,
            ),
            dict(
                user_id="user-1", provider="google-antigravity", enabled=True, model=None,
                base_url=None, secret_ref="test-ag", key_cooldown_seconds=60, catalog_refreshed_at=now,
                created_at=now, updated_at=now,
            ),
        ]))
        connection.execute(insert(conversations).values(
            conversation_id="chat-burocracias", user_id="user-1", title="Freelas e Vagas",
            provider="google-antigravity", model_id="gemini-4-carbon-high", state="completed",
            created_at=now, updated_at=now, project_id=None, mode="code", permission_mode="default",
        ))

    security = InMemorySecurityService()
    security.add_pat("pat-test", AuthenticatedPrincipal("user-1", "credential-1", frozenset({"api"})))
    app = create_app(ApiServices(security=security, scheduled_chats=ScheduledChatService(engine, clock=lambda: now)))
    client = TestClient(app)
    auth = {"Authorization": "Bearer pat-test"}

    # Create cron schedule directly via HTTP API
    created = client.post(
        "/v1/schedules",
        headers={**auth, "Idempotency-Key": "schedule-cron-create"},
        json={
            "message": "Sessão 2 - Burocracias",
            "selection": {"provider": "openrouter", "model_id": "model-1"},
            "timezone": "America/Sao_Paulo",
            "recurrence": {"kind": "cron", "expression": "0 15 * * *"},
            "project_id": None,
        },
    )
    assert created.status_code == 201
    schedule_id = created.json()["schedule_id"]

    # Edit message, switch model/provider to Neon, change cron time & timezone
    updated = client.patch(
        f"/v1/schedules/{schedule_id}",
        headers={**auth, "Idempotency-Key": "schedule-cron-edit"},
        json={
            "message": "Sessão 2 atualizada",
            "selection": {"provider": "google-antigravity", "model_id": "gemini-4-neon-high"},
            "timezone": "UTC",
            "recurrence": {"kind": "cron", "expression": "30 16 * * 1-5"},
        },
    )
    assert updated.status_code == 200
    body = updated.json()
    assert body["message"] == "Sessão 2 atualizada"
    assert body["provider"] == "google-antigravity"
    assert body["model_id"] == "gemini-4-neon-high"
    assert body["model_display_name"] == "Gemini 4 Neon (High)"
    assert body["cron"] == "30 16 * * 1-5"
    assert body["timezone"] == "UTC"
    assert body["state"] == "ACTIVE"

    # Pause and resume
    paused = client.patch(
        f"/v1/schedules/{schedule_id}",
        headers={**auth, "Idempotency-Key": "schedule-cron-pause"},
        json={"state": "PAUSED"},
    )
    assert paused.status_code == 200
    assert paused.json()["state"] == "PAUSED"
    assert paused.json()["next_fire_at"] is None

    resumed = client.patch(
        f"/v1/schedules/{schedule_id}",
        headers={**auth, "Idempotency-Key": "schedule-cron-resume"},
        json={"state": "ACTIVE"},
    )
    assert resumed.status_code == 200
    assert resumed.json()["state"] == "ACTIVE"
    assert resumed.json()["next_fire_at"] is not None

    # Cancel then permanently delete a cancelled schedule
    assert client.delete(f"/v1/schedules/{schedule_id}", headers={**auth, "Idempotency-Key": "schedule-cancel"}).status_code == 204
    assert client.get("/v1/schedules", headers=auth).json()["items"][0]["state"] == "CANCELLED"

    deleted = client.delete(
        f"/v1/schedules/{schedule_id}?permanent=true",
        headers={**auth, "Idempotency-Key": "schedule-perm-delete"},
    )
    assert deleted.status_code == 204
    assert client.get("/v1/schedules", headers=auth).json()["items"] == []


def test_schedule_routes_accept_and_return_misfire_grace_seconds(tmp_path: Path) -> None:
    from datetime import timedelta

    now = datetime(2026, 8, 15, 12, 0, tzinfo=UTC)
    clock = {"now": now}
    engine = create_local_engine(sqlite_url(tmp_path / "scheduled-chat-misfire-api.db"))
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(insert(provider_model_catalog).values(
            user_id="user-1", provider="openrouter", model_id="model-1", display_name="Model",
            capabilities=["tools"], input_modalities=["text"], output_modalities=["text"],
            refreshed_at=now, created_at=now, updated_at=now,
        ))
        connection.execute(insert(provider_configurations).values(
            user_id="user-1", provider="openrouter", enabled=True, model=None,
            base_url=None, secret_ref="test", key_cooldown_seconds=60, catalog_refreshed_at=now,
            created_at=now, updated_at=now,
        ))

    service = ScheduledChatService(engine, clock=lambda: clock["now"])
    security = InMemorySecurityService()
    security.add_pat("pat-test", AuthenticatedPrincipal("user-1", "credential-1", frozenset({"api"})))
    app = create_app(ApiServices(security=security, scheduled_chats=service))
    client = TestClient(app)
    auth = {"Authorization": "Bearer pat-test"}

    # POST with explicit misfire_grace_seconds
    created = client.post(
        "/v1/schedules",
        headers={**auth, "Idempotency-Key": "grace-create-1"},
        json={
            "message": "Checagem com tolerância",
            "selection": {"provider": "openrouter", "model_id": "model-1"},
            "timezone": "UTC",
            "recurrence": {"kind": "hourly"},
            "project_id": None,
            "misfire_grace_seconds": 300,
        },
    )
    assert created.status_code == 201
    created_body = created.json()
    assert created_body["misfire_grace_seconds"] == 300
    assert created_body["last_occurrence_state"] is None
    assert created_body["last_reason_code"] is None
    schedule_id = created_body["schedule_id"]

    # Validation rejects out-of-range values (> 86400 and negative)
    invalid_high = client.post(
        "/v1/schedules",
        headers={**auth, "Idempotency-Key": "grace-create-invalid"},
        json={
            "message": "Inválido",
            "selection": {"provider": "openrouter", "model_id": "model-1"},
            "timezone": "UTC",
            "recurrence": {"kind": "hourly"},
            "misfire_grace_seconds": 90000,
        },
    )
    assert invalid_high.status_code == 422

    invalid_neg = client.post(
        "/v1/schedules",
        headers={**auth, "Idempotency-Key": "grace-create-neg"},
        json={
            "message": "Negativo",
            "selection": {"provider": "openrouter", "model_id": "model-1"},
            "timezone": "UTC",
            "recurrence": {"kind": "hourly"},
            "misfire_grace_seconds": -1,
        },
    )
    assert invalid_neg.status_code == 422

    patch_neg = client.patch(
        f"/v1/schedules/{schedule_id}",
        headers={**auth, "Idempotency-Key": "grace-patch-neg"},
        json={"misfire_grace_seconds": -1},
    )
    assert patch_neg.status_code == 422

    # PATCH updates misfire_grace_seconds
    patched = client.patch(
        f"/v1/schedules/{schedule_id}",
        headers={**auth, "Idempotency-Key": "grace-patch-1"},
        json={"misfire_grace_seconds": 120},
    )
    assert patched.status_code == 200
    assert patched.json()["misfire_grace_seconds"] == 120

    # PATCH omitting misfire_grace_seconds preserves the custom value (120)
    preserved = client.patch(
        f"/v1/schedules/{schedule_id}",
        headers={**auth, "Idempotency-Key": "grace-patch-preserve"},
        json={"message": "Checagem com tolerância preservada"},
    )
    assert preserved.status_code == 200
    assert preserved.json()["misfire_grace_seconds"] == 120

    # Trigger a misfire skip (hourly at 13:00, clock jumps to 13:10 -> 600s > 120s)
    clock["now"] = now + timedelta(hours=1, minutes=10)
    assert service.run_due(worker_id="w") == ()

    # GET /v1/schedules exposes misfire_grace_seconds, last_occurrence_state and last_reason_code
    listed = client.get("/v1/schedules", headers=auth)
    assert listed.status_code == 200
    item = listed.json()["items"][0]
    assert item["misfire_grace_seconds"] == 120
    assert item["last_occurrence_state"] == "SKIPPED"
    assert item["last_reason_code"] == "missed_window"

    # PATCH with explicit null restores D-06 default (900s for hourly)
    reset_default = client.patch(
        f"/v1/schedules/{schedule_id}",
        headers={**auth, "Idempotency-Key": "grace-patch-null"},
        json={"misfire_grace_seconds": None},
    )
    assert reset_default.status_code == 200
    assert reset_default.json()["misfire_grace_seconds"] == 900

    # PATCH changing recurrence without touching misfire_grace_seconds recalculates D-06 default (3600s for daily)
    recalculated = client.patch(
        f"/v1/schedules/{schedule_id}",
        headers={**auth, "Idempotency-Key": "grace-patch-recurrence"},
        json={"recurrence": {"kind": "daily", "time_of_day": "09:00"}},
    )
    assert recalculated.status_code == 200
    assert recalculated.json()["misfire_grace_seconds"] == 3600
