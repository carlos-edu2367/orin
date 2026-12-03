from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine, insert, select

from agentos.persistence.postgres.schema import conversation_turns, metadata, provider_configurations, provider_model_catalog, scheduled_chat_tasks
from agentos.persistence.sqlite import create_local_engine
from agentos.scheduler.scheduled_chats import ScheduledChatInput, ScheduledChatService


def _ready(engine, now):
    with engine.begin() as connection:
        connection.execute(insert(provider_model_catalog).values(
            user_id="user-1", provider="openrouter", model_id="model-1", display_name="Model",
            capabilities=[], input_modalities=[], output_modalities=[], refreshed_at=now, created_at=now, updated_at=now,
        ))
        connection.execute(insert(provider_configurations).values(
            user_id="user-1", provider="openrouter", enabled=True, model=None,
            base_url=None, secret_ref="test", key_cooldown_seconds=60, catalog_refreshed_at=now, created_at=now, updated_at=now,
        ))


def test_hourly_scheduled_chat_materializes_normal_marked_turns_in_one_shared_conversation():
    now = datetime(2026, 8, 13, 12, tzinfo=UTC)
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    _ready(engine, now)
    service = ScheduledChatService(engine, clock=lambda: now)
    receipt = service.create("user-1", ScheduledChatInput("Verifique o relatório", "openrouter", "model-1", "UTC", "hourly"), idempotency_key="schedule-1")

    assert service.run_due(worker_id="worker", due_before=now + timedelta(hours=1))
    assert service.run_due(worker_id="worker", due_before=now + timedelta(hours=2))
    with engine.connect() as connection:
        task = connection.execute(select(scheduled_chat_tasks).where(scheduled_chat_tasks.c.schedule_id == receipt["schedule_id"])).mappings().one()
        turns = connection.execute(select(conversation_turns).where(conversation_turns.c.conversation_id == task["conversation_id"])).mappings().all()
    assert len(turns) == 2
    assert all(turn["scheduled_by_schedule_id"] == receipt["schedule_id"] for turn in turns)


def test_daily_rule_keeps_local_civil_time():
    now = datetime(2026, 8, 13, 12, tzinfo=UTC)
    service = ScheduledChatService(create_engine("sqlite://", future=True), clock=lambda: now)
    request = ScheduledChatInput("x", "p", "m", "America/Sao_Paulo", "daily", time_of_day="09:30")
    from zoneinfo import ZoneInfo

    assert service.next_fire(request).astimezone(ZoneInfo("America/Sao_Paulo")).strftime("%H:%M") == "09:30"


def test_list_serializes_once_schedule_as_explicit_utc_for_local_display():
    now = datetime(2026, 8, 15, 12, tzinfo=UTC)
    engine = create_engine("sqlite://", future=True)
    metadata.create_all(engine)
    _ready(engine, now)
    service = ScheduledChatService(engine, clock=lambda: now)
    service.create(
        "user-1",
        ScheduledChatInput(
            "x", "openrouter", "model-1", "America/Sao_Paulo", "once",
            fire_at=datetime(2026, 8, 15, 23, 50),
        ),
        idempotency_key="schedule-local-once",
    )

    listed = service.list("user-1")

    assert listed["items"][0]["next_fire_at"] == "2026-08-16T02:50:00Z"


def test_a_deactivated_owner_does_not_fire_until_reactivated():
    from agentos.accounts.store import UserStore

    now = datetime(2026, 8, 13, 12, tzinfo=UTC)
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    users = UserStore(engine)
    users.create(username="admin", password="a long password", role="admin")
    owner = users.create(username="bruno", password="a long password")
    with engine.begin() as connection:
        connection.execute(insert(provider_model_catalog).values(
            user_id=owner.user_id, provider="openrouter", model_id="model-1", display_name="Model",
            capabilities=[], input_modalities=[], output_modalities=[], refreshed_at=now, created_at=now, updated_at=now,
        ))
        connection.execute(insert(provider_configurations).values(
            user_id=owner.user_id, provider="openrouter", enabled=True, model=None,
            base_url=None, secret_ref="test", key_cooldown_seconds=60, catalog_refreshed_at=now, created_at=now, updated_at=now,
        ))
    service = ScheduledChatService(engine, clock=lambda: now)
    service.create(owner.user_id, ScheduledChatInput("x", "openrouter", "model-1", "UTC", "hourly"), idempotency_key="s1")
    users.update(owner.user_id, active=False)
    assert service.run_due(worker_id="w", due_before=now + timedelta(hours=1)) == ()
    users.update(owner.user_id, active=True)
    assert service.run_due(worker_id="w", due_before=now + timedelta(hours=1))


def test_run_due_backoff_and_marks_failed_after_max_attempts(monkeypatch, caplog):
    import logging
    from sqlalchemy import update
    from agentos.persistence.postgres.schema import schedule_occurrences
    from agentos.scheduler.scheduled_chats import DISPATCH_BACKOFF_SECONDS, MAX_DISPATCH_ATTEMPTS

    now = datetime(2026, 8, 13, 12, tzinfo=UTC)
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    _ready(engine, now)
    clock = {"now": now}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])
    receipt = service.create("user-1", ScheduledChatInput("Verifique o relatório", "openrouter", "model-1", "UTC", "hourly"), idempotency_key="backoff-1")
    schedule_id = str(receipt["schedule_id"])

    calls = {"count": 0}
    real_materialize = service._materialize

    def failing_materialize(sid: str, oid: str, **kwargs) -> bool:
        calls["count"] += 1
        raise RuntimeError("transient db error")

    monkeypatch.setattr(service, "_materialize", failing_materialize)

    # First attempt uses due_before ahead of _clock() to verify ref_now = max(now, due).
    due_1 = now + timedelta(hours=1)
    with caplog.at_level(logging.WARNING, logger="agentos.scheduler.scheduled_chats"):
        assert service.run_due(worker_id="worker", due_before=due_1) == ()
    assert calls["count"] == 1
    with engine.connect() as connection:
        occ = connection.execute(
            select(schedule_occurrences).where(schedule_occurrences.c.schedule_id == schedule_id)
        ).mappings().one()
    assert any(
        schedule_id in rec.getMessage()
        and str(occ["occurrence_id"]) in rec.getMessage()
        and "materialize_error" in rec.getMessage()
        for rec in caplog.records
    )
    assert occ["state"] == "CLAIMED"
    assert occ["dispatch_attempt_count"] == 1
    assert occ["reason_code"] == "materialize_error"
    expected_expiry = due_1 + timedelta(seconds=DISPATCH_BACKOFF_SECONDS[0])
    assert occ["claim_expires_at"].replace(tzinfo=UTC) == expected_expiry

    # Calling again at the same due_1 (1 Hz poll) must NOT retry before backoff expires.
    assert service.run_due(worker_id="worker", due_before=due_1 + timedelta(seconds=10)) == ()
    assert calls["count"] == 1

    # Advance through attempts 2..MAX_DISPATCH_ATTEMPTS.
    current_due = expected_expiry
    for attempt in range(2, MAX_DISPATCH_ATTEMPTS + 1):
        clock["now"] = current_due
        assert service.run_due(worker_id="worker", due_before=current_due) == ()
        assert calls["count"] == attempt
        with engine.connect() as connection:
            occ = connection.execute(
                select(schedule_occurrences).where(schedule_occurrences.c.schedule_id == schedule_id)
            ).mappings().one()
        assert occ["dispatch_attempt_count"] == attempt
        if attempt < MAX_DISPATCH_ATTEMPTS:
            assert occ["state"] == "CLAIMED"
            current_due = occ["claim_expires_at"].replace(tzinfo=UTC)
        else:
            assert occ["state"] == "FAILED"
            assert occ["reason_code"] == "materialize_error"
            assert occ["claim_expires_at"] is None

    # Now restore normal _materialize and ensure the next scheduled occurrence is unblocked!
    monkeypatch.setattr(service, "_materialize", real_materialize)
    # Move schedule next_fire_at to the next hour after current_due and verify it dispatches.
    next_hour = (current_due + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    with engine.begin() as connection:
        from agentos.persistence.postgres.schema import schedules
        connection.execute(update(schedules).where(schedules.c.schedule_id == schedule_id).values(next_fire_at=next_hour))
    clock["now"] = next_hour
    dispatched = service.run_due(worker_id="worker", due_before=next_hour)
    assert len(dispatched) == 1


def test_run_due_deferred_busy_conversation_keeps_retry_without_backoff():
    from sqlalchemy import update
    from agentos.conversations.chat import PostgresChatStore
    from agentos.persistence.postgres.schema import schedule_occurrences

    now = datetime(2026, 8, 13, 12, tzinfo=UTC)
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    _ready(engine, now)
    chat = PostgresChatStore(engine)
    turn_receipt = chat.create(user_id="user-1", message="hi", provider="openrouter", model_id="model-1", idempotency_key="busy-1")
    clock = {"now": now}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])
    receipt = service.create(
        "user-1",
        ScheduledChatInput("check status", "openrouter", "model-1", "UTC", "once", fire_at=now + timedelta(minutes=1), conversation_id=turn_receipt.conversation_id, source="wakeup"),
        idempotency_key="busy-sched-1",
    )
    schedule_id = str(receipt["schedule_id"])

    # Simulate an already-claimed occurrence whose lease expired while conversation became busy.
    occ_id = f"{schedule_id}:1:{(now + timedelta(minutes=1)).isoformat()}"
    expired_at = now + timedelta(minutes=2)
    with engine.begin() as connection:
        connection.execute(insert(schedule_occurrences).values(
            occurrence_id=occ_id, schedule_id=schedule_id, schedule_version=1,
            logical_scheduled_at=now + timedelta(minutes=1), state="CLAIMED", version=1,
            state_fencing_token=1, claim_id=f"claim:{occ_id}:1", claim_owner="old-worker",
            claim_expires_at=expired_at, execution_id=None, dispatch_id=None,
            dispatch_attempt_count=0, reason_code=None, created_at=now, updated_at=now,
        ))
        connection.execute(update(conversation_turns).where(conversation_turns.c.turn_id == turn_receipt.turn_id).values(state="running"))

    clock["now"] = expired_at + timedelta(seconds=5)
    assert service.run_due(worker_id="w") == ()

    with engine.connect() as connection:
        occ = connection.execute(select(schedule_occurrences).where(schedule_occurrences.c.occurrence_id == occ_id)).mappings().one()
    assert occ["state"] == "CLAIMED"
    assert occ["dispatch_attempt_count"] == 0
    assert occ["claim_expires_at"].replace(tzinfo=UTC) == expired_at  # Not pushed out by 5 min!

    # Once conversation finishes, the very next poll (2s later) immediately dispatches without waiting 5 min.
    with engine.begin() as connection:
        connection.execute(update(conversation_turns).where(conversation_turns.c.turn_id == turn_receipt.turn_id).values(state="completed"))
    clock["now"] = expired_at + timedelta(seconds=7)
    assert service.run_due(worker_id="w") == (occ_id,)


def test_run_due_permanent_error_marks_failed_immediately():
    from sqlalchemy import delete, update
    from agentos.conversations.chat import PostgresChatStore
    from agentos.persistence.postgres.schema import conversations, schedule_occurrences

    now = datetime(2026, 8, 13, 12, tzinfo=UTC)
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    _ready(engine, now)
    clock = {"now": now}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])

    # Case 1: disabled provider -> model_unauthorized
    r1 = service.create("user-1", ScheduledChatInput("msg1", "openrouter", "model-1", "UTC", "hourly"), idempotency_key="perm-1")
    with engine.begin() as connection:
        connection.execute(update(provider_configurations).where(provider_configurations.c.user_id == "user-1").values(enabled=False))
    clock["now"] = now + timedelta(hours=1)
    assert service.run_due(worker_id="w") == ()
    with engine.connect() as connection:
        occ1 = connection.execute(select(schedule_occurrences).where(schedule_occurrences.c.schedule_id == r1["schedule_id"])).mappings().one()
    assert occ1["state"] == "FAILED"
    assert occ1["reason_code"] == "model_unauthorized"
    assert occ1["dispatch_attempt_count"] == 1

    # Re-enable provider for Case 2: deleted conversation -> conversation_missing
    with engine.begin() as connection:
        connection.execute(update(provider_configurations).where(provider_configurations.c.user_id == "user-1").values(enabled=True))
    conv_id = PostgresChatStore(engine).create(user_id="user-1", message="hi", provider="openrouter", model_id="model-1", idempotency_key="perm-c1").conversation_id
    r2 = service.create(
        "user-1",
        ScheduledChatInput("msg2", "openrouter", "model-1", "UTC", "once", fire_at=clock["now"] + timedelta(minutes=5), conversation_id=conv_id),
        idempotency_key="perm-2",
    )
    with engine.begin() as connection:
        connection.execute(delete(conversations).where(conversations.c.conversation_id == conv_id))
    clock["now"] = clock["now"] + timedelta(minutes=6)
    assert service.run_due(worker_id="w") == ()
    with engine.connect() as connection:
        occ2 = connection.execute(select(schedule_occurrences).where(schedule_occurrences.c.schedule_id == r2["schedule_id"])).mappings().one()
    assert occ2["state"] == "FAILED"
    assert occ2["reason_code"] == "conversation_missing"
    assert occ2["dispatch_attempt_count"] == 1

    # Case 3: deleted scheduled_chat_tasks row -> task_missing
    r3 = service.create(
        "user-1",
        ScheduledChatInput("msg3", "openrouter", "model-1", "UTC", "once", fire_at=clock["now"] + timedelta(minutes=5)),
        idempotency_key="perm-3",
    )
    with engine.begin() as connection:
        connection.execute(delete(scheduled_chat_tasks).where(scheduled_chat_tasks.c.schedule_id == r3["schedule_id"]))
    clock["now"] = clock["now"] + timedelta(minutes=6)
    assert service.run_due(worker_id="w") == ()
    with engine.connect() as connection:
        occ3 = connection.execute(select(schedule_occurrences).where(schedule_occurrences.c.schedule_id == r3["schedule_id"])).mappings().one()
    assert occ3["state"] == "FAILED"
    assert occ3["reason_code"] == "task_missing"
    assert occ3["dispatch_attempt_count"] == 1


def test_misfire_skips_recurring_outside_grace_window_and_records_skipped():
    from sqlalchemy import update
    from agentos.persistence.postgres.schema import schedule_occurrences, schedules

    now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    _ready(engine, now)
    clock = {"now": now}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])

    # Daily schedule: interval = 86400s -> default grace = min(21600, 3600) = 3600s (1h).
    daily = service.create(
        "user-1",
        ScheduledChatInput("Resumo diário", "openrouter", "model-1", "UTC", "daily", time_of_day="13:00"),
        idempotency_key="misfire-daily",
    )
    assert daily["misfire_grace_seconds"] == 3600

    # Hourly schedule: interval = 3600s -> default grace = 900s (15m).
    hourly = service.create(
        "user-1",
        ScheduledChatInput("Checagem horária", "openrouter", "model-1", "UTC", "hourly"),
        idempotency_key="misfire-hourly",
    )
    assert hourly["misfire_grace_seconds"] == 900

    # Legacy schedule with old policy {"kind": "FIRE_ONCE_NOW", "grace_seconds": 0} also obeys D-06 default.
    legacy = service.create(
        "user-1",
        ScheduledChatInput("Legado horário", "openrouter", "model-1", "UTC", "hourly"),
        idempotency_key="misfire-legacy",
    )
    with engine.begin() as connection:
        connection.execute(
            update(schedules)
            .where(schedules.c.schedule_id == legacy["schedule_id"])
            .values(policies={"misfire": {"kind": "FIRE_ONCE_NOW", "grace_seconds": 0, "max_occurrences": 1}, "overlap": {"kind": "SERIALIZE", "max_active": 1}})
        )

    # Machine wakes up at 14:30 UTC (90 min late: > 1h for daily, > 15m for hourly/legacy).
    clock["now"] = datetime(2026, 8, 13, 14, 30, tzinfo=UTC)
    assert service.run_due(worker_id="w") == ()

    with engine.connect() as connection:
        turns = connection.execute(select(conversation_turns)).all()
        occs = connection.execute(select(schedule_occurrences)).mappings().all()
    assert turns == []
    assert len(occs) == 3
    assert all(o["state"] == "SKIPPED" and o["reason_code"] == "missed_window" for o in occs)

    listed = {item["schedule_id"]: item for item in service.list("user-1")["items"]}
    assert listed[legacy["schedule_id"]]["misfire_grace_seconds"] == 900
    for sid in (daily["schedule_id"], hourly["schedule_id"], legacy["schedule_id"]):
        assert listed[sid]["last_occurrence_state"] == "SKIPPED"
        assert listed[sid]["last_reason_code"] == "missed_window"
        assert listed[sid]["next_fire_at"] is not None


def test_misfire_fires_recurring_within_grace_window():
    now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    _ready(engine, now)
    clock = {"now": now}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])

    hourly = service.create("user-1", ScheduledChatInput("Dentro da janela", "openrouter", "model-1", "UTC", "hourly"), idempotency_key="misfire-in-1")
    # 10 min late <= 15 min grace (900s) -> fires!
    clock["now"] = datetime(2026, 8, 13, 13, 10, tzinfo=UTC)
    fired = service.run_due(worker_id="w")
    assert len(fired) == 1
    listed = {item["schedule_id"]: item for item in service.list("user-1")["items"]}
    assert listed[hourly["schedule_id"]]["last_occurrence_state"] == "DISPATCHED"


def test_misfire_once_and_ephemeral_always_fire():
    now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    _ready(engine, now)
    clock = {"now": now}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])

    once_sched = service.create(
        "user-1",
        ScheduledChatInput("Uma vez", "openrouter", "model-1", "UTC", "once", fire_at=now + timedelta(minutes=5)),
        idempotency_key="ephem-once",
    )
    wakeup_sched = service.create(
        "user-1",
        ScheduledChatInput("Acordar", "openrouter", "model-1", "UTC", "hourly", source="wakeup"),
        idempotency_key="ephem-wakeup",
    )
    monitor_sched = service.create(
        "user-1",
        ScheduledChatInput("Monitor", "openrouter", "model-1", "UTC", "cron", cron="*/5 * * * *", source="monitor"),
        idempotency_key="ephem-monitor",
    )
    subagent_sched = service.create(
        "user-1",
        ScheduledChatInput("Subagente", "openrouter", "model-1", "UTC", "hourly", source="subagent"),
        idempotency_key="ephem-subagent",
    )
    assert once_sched["misfire_grace_seconds"] is None
    assert wakeup_sched["misfire_grace_seconds"] is None
    assert monitor_sched["misfire_grace_seconds"] is None
    assert subagent_sched["misfire_grace_seconds"] is None

    # 3 hours late -> all four must still fire!
    clock["now"] = now + timedelta(hours=3)
    fired = service.run_due(worker_id="w")
    assert len(fired) == 4


def test_legacy_schedule_exposes_effective_grace_and_survives_edit():
    from sqlalchemy import update
    from agentos.persistence.postgres.schema import schedules
    from agentos.scheduler.scheduled_chats import ScheduledChatUpdate

    now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    _ready(engine, now)
    clock = {"now": now}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])

    legacy_hourly = service.create(
        "user-1",
        ScheduledChatInput("Legado horário", "openrouter", "model-1", "UTC", "hourly"),
        idempotency_key="legacy-hourly-1",
    )
    legacy_once = service.create(
        "user-1",
        ScheduledChatInput("Legado once", "openrouter", "model-1", "UTC", "once", fire_at=now + timedelta(minutes=10)),
        idempotency_key="legacy-once-1",
    )
    explicit_zero = service.create(
        "user-1",
        ScheduledChatInput("Zero explícito", "openrouter", "model-1", "UTC", "hourly", misfire_grace_seconds=0),
        idempotency_key="explicit-zero-1",
    )
    legacy_policy = {
        "misfire": {"kind": "FIRE_ONCE_NOW", "grace_seconds": 0, "max_occurrences": 1},
        "overlap": {"kind": "SERIALIZE", "max_active": 1},
    }
    with engine.begin() as connection:
        connection.execute(
            update(schedules)
            .where(schedules.c.schedule_id.in_((legacy_hourly["schedule_id"], legacy_once["schedule_id"])))
            .values(policies=legacy_policy)
        )

    listed = {item["schedule_id"]: item for item in service.list("user-1")["items"]}
    assert listed[legacy_hourly["schedule_id"]]["misfire_grace_seconds"] == 900
    assert listed[legacy_once["schedule_id"]]["misfire_grace_seconds"] is None
    assert listed[explicit_zero["schedule_id"]]["misfire_grace_seconds"] == 0

    # Editing message on a legacy recurring schedule preserves D-06 grace (900) and still fires under 1 s poll jitter.
    updated = service.update(
        "user-1",
        str(legacy_hourly["schedule_id"]),
        ScheduledChatUpdate(message="Legado horário editado"),
    )
    assert updated["misfire_grace_seconds"] == 900

    # 1 s after next_fire_at (13:00:01 UTC): legacy_hourly must DISPATCH (not SKIPPED), while explicit_zero skips.
    clock["now"] = datetime(2026, 8, 13, 13, 0, 1, tzinfo=UTC)
    fired = service.run_due(worker_id="w")
    assert any(str(legacy_hourly["schedule_id"]) in oid for oid in fired)
    after = {item["schedule_id"]: item for item in service.list("user-1")["items"]}
    assert after[legacy_hourly["schedule_id"]]["last_occurrence_state"] == "DISPATCHED"
    assert after[legacy_hourly["schedule_id"]]["last_reason_code"] is None
    assert after[explicit_zero["schedule_id"]]["last_occurrence_state"] == "SKIPPED"
    assert after[explicit_zero["schedule_id"]]["last_reason_code"] == "missed_window"


def test_run_due_clears_reason_code_on_recovery_after_transient_failure(monkeypatch):
    from agentos.persistence.postgres.schema import schedule_occurrences
    from agentos.scheduler.scheduled_chats import DISPATCH_BACKOFF_SECONDS

    now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    _ready(engine, now)
    clock = {"now": now}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])
    receipt = service.create(
        "user-1",
        ScheduledChatInput("Recupera após falha", "openrouter", "model-1", "UTC", "hourly"),
        idempotency_key="recover-1",
    )
    schedule_id = str(receipt["schedule_id"])

    real_materialize = service._materialize
    attempts = {"count": 0}

    def flaky_materialize(sid: str, oid: str, **kwargs) -> bool:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("transient glitch")
        return real_materialize(sid, oid, **kwargs)

    monkeypatch.setattr(service, "_materialize", flaky_materialize)

    # Attempt 1 fails -> CLAIMED with reason_code="materialize_error".
    clock["now"] = datetime(2026, 8, 13, 13, 0, tzinfo=UTC)
    assert service.run_due(worker_id="w") == ()
    with engine.connect() as connection:
        occ = connection.execute(
            select(schedule_occurrences).where(schedule_occurrences.c.schedule_id == schedule_id)
        ).mappings().one()
    assert occ["state"] == "CLAIMED"
    assert occ["reason_code"] == "materialize_error"

    # Attempt 2 succeeds after backoff -> DISPATCHED and reason_code cleared to None.
    clock["now"] = datetime(2026, 8, 13, 13, 0, tzinfo=UTC) + timedelta(seconds=DISPATCH_BACKOFF_SECONDS[0])
    dispatched = service.run_due(worker_id="w")
    assert len(dispatched) == 1
    with engine.connect() as connection:
        occ = connection.execute(
            select(schedule_occurrences).where(schedule_occurrences.c.schedule_id == schedule_id)
        ).mappings().one()
    assert occ["state"] == "DISPATCHED"
    assert occ["reason_code"] is None
    listed = {item["schedule_id"]: item for item in service.list("user-1")["items"]}
    assert listed[schedule_id]["last_occurrence_state"] == "DISPATCHED"
    assert listed[schedule_id]["last_reason_code"] is None


def test_run_due_handles_deferred_run_raised_inside_materialize(monkeypatch):
    from sqlalchemy import update
    from agentos.conversations.chat import PostgresChatStore
    from agentos.persistence.postgres.schema import schedule_occurrences

    now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    _ready(engine, now)
    chat = PostgresChatStore(engine)
    turn_receipt = chat.create(user_id="user-1", message="oi", provider="openrouter", model_id="model-1", idempotency_key="def-turn-1")
    with engine.begin() as connection:
        connection.execute(update(conversation_turns).where(conversation_turns.c.turn_id == turn_receipt.turn_id).values(state="completed"))

    clock = {"now": now}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])
    receipt = service.create(
        "user-1",
        ScheduledChatInput(
            "Verificar status",
            "openrouter",
            "model-1",
            "UTC",
            "once",
            fire_at=now + timedelta(minutes=1),
            conversation_id=turn_receipt.conversation_id,
            source="wakeup",
        ),
        idempotency_key="def-sched-1",
    )
    schedule_id = str(receipt["schedule_id"])

    real_materialize = service._materialize
    entered = {"count": 0}

    def racing_materialize(sid: str, oid: str, **kwargs) -> bool:
        entered["count"] += 1
        # Simulate conversation becoming busy between claim and _materialize so real _materialize raises _DeferredRun.
        with engine.begin() as connection:
            connection.execute(
                update(conversation_turns)
                .where(conversation_turns.c.turn_id == turn_receipt.turn_id)
                .values(state="running")
            )
        return real_materialize(sid, oid, **kwargs)

    monkeypatch.setattr(service, "_materialize", racing_materialize)

    clock["now"] = now + timedelta(minutes=1)
    assert service.run_due(worker_id="w") == ()
    assert entered["count"] == 1

    with engine.connect() as connection:
        occ = connection.execute(
            select(schedule_occurrences).where(schedule_occurrences.c.schedule_id == schedule_id)
        ).mappings().one()
    assert occ["state"] == "CLAIMED"
    assert occ["dispatch_attempt_count"] == 0
    assert occ["reason_code"] is None


def test_run_due_does_not_reclaim_backed_off_occurrence_after_pause_or_cancel(monkeypatch):
    from agentos.persistence.postgres.schema import schedule_occurrences
    from agentos.scheduler.scheduled_chats import DISPATCH_BACKOFF_SECONDS, ScheduledChatUpdate

    now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    _ready(engine, now)
    clock = {"now": now}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])
    receipt = service.create(
        "user-1",
        ScheduledChatInput("Pausar em backoff", "openrouter", "model-1", "UTC", "hourly"),
        idempotency_key="pause-backoff-1",
    )
    schedule_id = str(receipt["schedule_id"])

    calls = {"count": 0}

    def fail_always(sid: str, oid: str, **kwargs) -> bool:
        calls["count"] += 1
        raise RuntimeError("transient")

    monkeypatch.setattr(service, "_materialize", fail_always)
    clock["now"] = datetime(2026, 8, 13, 13, 0, tzinfo=UTC)
    assert service.run_due(worker_id="w") == ()
    assert calls["count"] == 1

    # Pause schedule: backed-off occurrence is cancelled with cleared reason_code and not reclaimed.
    service.update("user-1", schedule_id, ScheduledChatUpdate(state="PAUSED"))
    clock["now"] = datetime(2026, 8, 13, 13, 0, tzinfo=UTC) + timedelta(seconds=DISPATCH_BACKOFF_SECONDS[0] + 10)
    assert service.run_due(worker_id="w") == ()
    assert calls["count"] == 1

    # Cancel schedule: occurrence remains CANCELLED with clean reason_code and can be permanently deleted.
    assert service.cancel("user-1", schedule_id) is True
    with engine.connect() as connection:
        occ = connection.execute(
            select(schedule_occurrences).where(schedule_occurrences.c.schedule_id == schedule_id)
        ).mappings().one()
    assert occ["state"] == "CANCELLED"
    assert occ["reason_code"] is None
    assert occ["claim_expires_at"] is None
    assert service.delete("user-1", schedule_id) is True


def test_run_due_marks_failed_when_conversation_belongs_to_other_user():
    from sqlalchemy import update
    from agentos.conversations.chat import PostgresChatStore
    from agentos.persistence.postgres.schema import conversations, schedule_occurrences

    now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    _ready(engine, now)
    chat = PostgresChatStore(engine)
    other_turn = chat.create(user_id="user-1", message="oi", provider="openrouter", model_id="model-1", idempotency_key="own-1")
    with engine.begin() as connection:
        connection.execute(update(conversation_turns).where(conversation_turns.c.turn_id == other_turn.turn_id).values(state="completed"))

    clock = {"now": now}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])
    receipt = service.create(
        "user-1",
        ScheduledChatInput("Checar conversa", "openrouter", "model-1", "UTC", "once", fire_at=now + timedelta(minutes=1), conversation_id=other_turn.conversation_id),
        idempotency_key="own-sched-1",
    )
    # Reassign conversation owner to another user -> permanent conversation_missing.
    with engine.begin() as connection:
        connection.execute(
            update(conversations)
            .where(conversations.c.conversation_id == other_turn.conversation_id)
            .values(user_id="user-other")
        )
    clock["now"] = now + timedelta(minutes=2)
    assert service.run_due(worker_id="w") == ()
    with engine.connect() as connection:
        occ = connection.execute(
            select(schedule_occurrences).where(schedule_occurrences.c.schedule_id == receipt["schedule_id"])
        ).mappings().one()
    assert occ["state"] == "FAILED"
    assert occ["reason_code"] == "conversation_missing"
    assert occ["dispatch_attempt_count"] == 1


def test_misfire_cron_non_utc_timezone_and_ends_at_expiration():
    from agentos.persistence.postgres.schema import schedule_occurrences, schedules

    # 2026-08-13 12:00 UTC == 09:00 America/Sao_Paulo (UTC-3).
    now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    _ready(engine, now)
    clock = {"now": now}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])

    # Hourly cron in America/Sao_Paulo with ends_at at 13:30 UTC (only the 13:00 UTC fire is before ends_at).
    cron_sched = service.create(
        "user-1",
        ScheduledChatInput(
            "Cron SP",
            "openrouter",
            "model-1",
            "America/Sao_Paulo",
            "cron",
            cron="0 * * * *",
            ends_at=datetime(2026, 8, 13, 13, 30, tzinfo=UTC),
        ),
        idempotency_key="cron-sp-1",
    )
    assert cron_sched["misfire_grace_seconds"] == 900

    # Machine wakes up at 13:25 UTC (25 min late > 15 min grace): SKIPPED and next_fire (14:00 UTC) > ends_at -> EXPIRED!
    clock["now"] = datetime(2026, 8, 13, 13, 25, tzinfo=UTC)
    assert service.run_due(worker_id="w") == ()
    with engine.connect() as connection:
        sched_row = connection.execute(
            select(schedules).where(schedules.c.schedule_id == cron_sched["schedule_id"])
        ).mappings().one()
        occ = connection.execute(
            select(schedule_occurrences).where(schedule_occurrences.c.schedule_id == cron_sched["schedule_id"])
        ).mappings().one()
    assert occ["state"] == "SKIPPED"
    assert occ["reason_code"] == "missed_window"
    assert sched_row["state"] == "EXPIRED"
    assert sched_row["next_fire_at"] is None


def test_materialize_skips_occurrence_cancelled_or_paused_between_claim_and_materialize(monkeypatch):
    from agentos.persistence.postgres.schema import schedule_occurrences
    from agentos.scheduler.scheduled_chats import ScheduledChatUpdate

    now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    _ready(engine, now)
    clock = {"now": now}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])

    r1 = str(service.create("user-1", ScheduledChatInput("Agenda 1", "openrouter", "model-1", "UTC", "hourly"), idempotency_key="race-1")["schedule_id"])
    r2 = str(service.create("user-1", ScheduledChatInput("Agenda 2", "openrouter", "model-1", "UTC", "hourly"), idempotency_key="race-2")["schedule_id"])
    r3 = str(service.create("user-1", ScheduledChatInput("Agenda 3", "openrouter", "model-1", "UTC", "hourly"), idempotency_key="race-3")["schedule_id"])

    real_materialize = service._materialize
    triggered_race = {"done": False}

    def racing_materialize(sid: str, oid: str, **kwargs) -> bool:
        if not triggered_race["done"] and sid == r1:
            triggered_race["done"] = True
            # Cancel r2 and pause r3 after run_due already claimed all three in the same batch.
            assert service.cancel("user-1", r2) is True
            service.update("user-1", r3, ScheduledChatUpdate(state="PAUSED"))
        return real_materialize(sid, oid, **kwargs)

    monkeypatch.setattr(service, "_materialize", racing_materialize)

    clock["now"] = datetime(2026, 8, 13, 13, 0, tzinfo=UTC)
    completed = service.run_due(worker_id="w")
    assert len(completed) == 1
    assert completed[0].startswith(f"{r1}:")

    with engine.connect() as connection:
        turns = connection.execute(select(conversation_turns)).mappings().all()
        occs = {
            str(row["schedule_id"]): row
            for row in connection.execute(select(schedule_occurrences)).mappings().all()
        }

    assert len(turns) == 1
    assert turns[0]["scheduled_by_schedule_id"] == r1
    assert occs[r1]["state"] == "DISPATCHED"
    assert occs[r1]["execution_id"] is not None
    for stopped_id in (r2, r3):
        assert occs[stopped_id]["state"] == "CANCELLED"
        assert occs[stopped_id]["execution_id"] is None
        assert occs[stopped_id]["reason_code"] is None


def test_pause_with_backed_off_occurrence_allows_delete_and_resume_skips_stale_occurrence(monkeypatch):
    from agentos.persistence.postgres.schema import schedule_occurrences
    from agentos.scheduler.scheduled_chats import ScheduledChatUpdate

    now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    _ready(engine, now)
    clock = {"now": now}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])

    s_del = str(service.create("user-1", ScheduledChatInput("Pausa e deleta", "openrouter", "model-1", "UTC", "hourly"), idempotency_key="pause-del")["schedule_id"])
    s_res = str(service.create("user-1", ScheduledChatInput("Pausa e retoma", "openrouter", "model-1", "UTC", "hourly"), idempotency_key="pause-res")["schedule_id"])

    real_materialize = service._materialize

    def fail_once(sid: str, oid: str, **kwargs) -> bool:
        raise RuntimeError("transient error")

    monkeypatch.setattr(service, "_materialize", fail_once)
    clock["now"] = datetime(2026, 8, 13, 13, 0, tzinfo=UTC)
    assert service.run_due(worker_id="w") == ()

    # Pause both schedules while their 13:00 occurrences are CLAIMED in backoff.
    paused_del = service.update("user-1", s_del, ScheduledChatUpdate(state="PAUSED"))
    paused_res = service.update("user-1", s_res, ScheduledChatUpdate(state="PAUSED"))
    assert paused_del["last_occurrence_state"] == "CANCELLED"
    assert paused_del["last_reason_code"] is None
    assert paused_res["last_occurrence_state"] == "CANCELLED"
    assert paused_res["last_reason_code"] is None

    # (a) Deleting a paused schedule after transient failure succeeds (no 409 / run in flight).
    clock["now"] = datetime(2026, 8, 13, 16, 0, tzinfo=UTC)
    assert service.delete("user-1", s_del) is True

    # (b) Resuming hours later advances to next_fire_at (17:00) and does NOT fire the stale 13:00 occurrence.
    monkeypatch.setattr(service, "_materialize", real_materialize)
    resumed = service.update("user-1", s_res, ScheduledChatUpdate(state="ACTIVE"))
    assert resumed["next_fire_at"] == "2026-08-13T17:00:00Z"

    clock["now"] = datetime(2026, 8, 13, 16, 0, 1, tzinfo=UTC)
    assert service.run_due(worker_id="w") == ()
    with engine.connect() as connection:
        turns_before = connection.execute(select(conversation_turns)).mappings().all()
    assert turns_before == []

    # Next legitimate fire at 17:00 succeeds cleanly.
    clock["now"] = datetime(2026, 8, 13, 17, 0, tzinfo=UTC)
    fired = service.run_due(worker_id="w")
    assert len(fired) == 1
    assert "17:00:00" in fired[0]
    with engine.connect() as connection:
        turns_after = connection.execute(select(conversation_turns)).mappings().all()
    assert len(turns_after) == 1
    assert turns_after[0]["scheduled_by_schedule_id"] == s_res


def test_materialize_and_failure_recording_respect_fencing_and_atomic_dispatch(monkeypatch):
    from agentos.persistence.postgres.schema import schedule_occurrences
    from agentos.scheduler.scheduled_chats import DISPATCH_BACKOFF_SECONDS

    now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    _ready(engine, now)
    clock = {"now": now}
    service = ScheduledChatService(engine, clock=lambda: clock["now"])

    # Case 1: Stale worker (fence=1) cannot materialize or overwrite failure state after worker 2 reclaims (fence=2).
    s1 = str(service.create("user-1", ScheduledChatInput("Fencing", "openrouter", "model-1", "UTC", "hourly"), idempotency_key="fence-1")["schedule_id"])
    real_materialize = service._materialize

    def fail_always(sid: str, oid: str, **kwargs) -> bool:
        raise RuntimeError("transient")

    monkeypatch.setattr(service, "_materialize", fail_always)
    clock["now"] = datetime(2026, 8, 13, 13, 0, tzinfo=UTC)
    assert service.run_due(worker_id="worker-1") == ()

    # Reclaim with worker-2 after backoff -> bumps state_fencing_token to 2 and attempt to 2.
    clock["now"] = datetime(2026, 8, 13, 13, 0, tzinfo=UTC) + timedelta(seconds=DISPATCH_BACKOFF_SECONDS[0])
    assert service.run_due(worker_id="worker-2") == ()
    with engine.connect() as connection:
        occ_before = connection.execute(
            select(schedule_occurrences).where(schedule_occurrences.c.schedule_id == s1)
        ).mappings().one()
    occ_id = str(occ_before["occurrence_id"])
    assert occ_before["state_fencing_token"] == 2
    assert occ_before["dispatch_attempt_count"] == 2

    # Stale worker-1 wakes up with fence=1: both _materialize and _record_materialize_failure are no-ops.
    monkeypatch.setattr(service, "_materialize", real_materialize)
    assert service._materialize(s1, occ_id, expected_fence=1) is False
    service._record_materialize_failure(s1, occ_id, RuntimeError("late crash"), reference_now=clock["now"], expected_fence=1)
    with engine.connect() as connection:
        occ_after = connection.execute(
            select(schedule_occurrences).where(schedule_occurrences.c.occurrence_id == occ_id)
        ).mappings().one()
    assert occ_after["state"] == "CLAIMED"
    assert occ_after["state_fencing_token"] == 2
    assert occ_after["dispatch_attempt_count"] == 2
    assert occ_after["claim_expires_at"] == occ_before["claim_expires_at"]

    # Case 2: Cancel racing during _chat.create causes atomic CLAIMED -> DISPATCHED update to affect 0 rows,
    # returning False so run_due does not report the occurrence as completed.
    s2_receipt = service.create("user-1", ScheduledChatInput("Race during create", "openrouter", "model-1", "UTC", "hourly"), idempotency_key="fence-2")
    s2 = str(s2_receipt["schedule_id"])
    real_chat_create = service._chat.create

    def racing_chat_create(*args, **kwargs):
        receipt = real_chat_create(*args, **kwargs)
        if kwargs.get("scheduled_by_schedule_id") == s2:
            service.cancel("user-1", s2)
        return receipt

    monkeypatch.setattr(service._chat, "create", racing_chat_create)
    clock["now"] = datetime.fromisoformat(str(s2_receipt["next_fire_at"]).replace("Z", "+00:00"))
    completed = service.run_due(worker_id="worker-3")
    assert not any(cid.startswith(f"{s2}:") for cid in completed)
    with engine.connect() as connection:
        occ_s2 = connection.execute(
            select(schedule_occurrences).where(schedule_occurrences.c.schedule_id == s2)
        ).mappings().one()
    assert occ_s2["state"] == "CANCELLED"
    assert occ_s2["execution_id"] is None
