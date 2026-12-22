"""End-to-end tests for scheduled sessions (schedules & CronCreate) waking Orin Pulse (app + Discord)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from typing import Any

from sqlalchemy import insert, select

from agentos.conversations.chat import PostgresChatStore
from agentos.discord.store import PostgresDiscordStore
from agentos.i18n.store import UserLanguageStore
from agentos.mobile_push.presence import PresenceStore
from agentos.persistence.postgres.schema import (
    conversation_messages,
    conversation_turns,
    metadata,
    provider_configurations,
    provider_model_catalog,
    pulse_events,
    pulse_instances,
    pulse_notification_deliveries,
    schedules,
    users,
)
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.persistence.sqlite import create_local_engine
from agentos.pulse.decision import evaluate_proposal
from agentos.pulse.engine import PulseEngine
from agentos.pulse.models import DecisionScores, ProactivePacingConfig, ReflectionProposal
from agentos.pulse.notification_router import PulseNotificationRouter
from agentos.pulse.store import PulseStore
from agentos.pulse.task_events import (
    has_any_pending_pulse_task_events,
    has_pending_task_finished_events,
)
from agentos.scheduler.scheduled_chats import ScheduledChatInput, ScheduledChatService
from agentos.workers.chat import ChatWorker


class FakeDiscordRestClient:
    def __init__(self, token: str = "bot-tok", *, fail_exc: Exception | None = None) -> None:
        self.token = token
        self.fail_exc = fail_exc
        self.sent_messages: list[dict[str, Any]] = []
        self.closed = False
        self._seq = 100

    async def open_dm(self, discord_user_id: str) -> dict[str, Any]:
        return {"id": f"dm_{discord_user_id}"}

    async def send_message(
        self,
        channel_id: str,
        *,
        content: str | None = None,
        embeds: Any = None,
        components: Any = None,
        reply_to_message_id: str | None = None,
        attachments: Any = None,
    ) -> dict[str, Any]:
        if self.fail_exc is not None:
            raise self.fail_exc
        self._seq += 1
        msg_id = str(930000000000000000 + self._seq)
        self.sent_messages.append(
            {
                "id": msg_id,
                "channel_id": channel_id,
                "content": content,
                "embeds": embeds,
                "components": components,
            }
        )
        return {"id": msg_id, "channel_id": channel_id}

    async def aclose(self) -> None:
        self.closed = True


def _make_engine(tmp_path, name: str = "sched_pulse_wakeup.db"):
    db_path = tmp_path / name
    engine = create_local_engine(f"sqlite+pysqlite:///{db_path.as_posix()}")
    metadata.create_all(engine)
    return engine


def _seed_model(engine, user_id: str = "carlos", provider: str = "openrouter", model_id: str = "model-1") -> None:
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(provider_configurations).values(
                user_id=user_id,
                provider=provider,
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
        conn.execute(
            insert(provider_model_catalog).values(
                user_id=user_id,
                provider=provider,
                model_id=model_id,
                display_name=model_id,
                capabilities=[],
                input_modalities=[],
                output_modalities=[],
                refreshed_at=now,
                created_at=now,
                updated_at=now,
            )
        )


def _setup_discord_router(
    engine,
    user_id: str,
    pulse_id: str,
    *,
    fail_flag: dict[str, Exception | None] | None = None,
    presence_store: PresenceStore | None = None,
):
    cipher = ProviderSecretCipher()
    discord_store = PostgresDiscordStore(engine, cipher)
    sent_all: list[dict[str, Any]] = []

    discord_store.save_config(
        user_id,
        enabled=True,
        bot_token="MTIzNDU2Nzg5MDEyMzQ1Njc4.fake.secretTokXYZ",
        allowed_discord_user_ids=["111111111111111111"],
        allowed_channel_ids=["222222222222222222"],
    )
    discord_store.upsert_pulse_route(
        user_id,
        pulse_id,
        delivery_mode="channel",
        channel_id="222222222222222222",
        enabled=True,
    )

    def _factory(token: str):
        exc = fail_flag.get("exc") if fail_flag is not None else None
        client = FakeDiscordRestClient(token=token, fail_exc=exc)
        client.sent_messages = sent_all
        return client

    router = PulseNotificationRouter(
        engine,
        cipher=cipher,
        discord_store=discord_store,
        presence_store=presence_store,
        rest_client_factory=_factory,
    )
    return router, sent_all


def _make_worker(engine, store: PostgresChatStore) -> ChatWorker:
    worker = object.__new__(ChatWorker)
    worker.store = store
    worker._scheduled_chats = None
    store._on_scheduled_turn_finished = worker._on_scheduled_turn_finished
    return worker


def _pulse_chat_messages(engine, user_id: str, conversation_id: str) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        rows = (
            conn.execute(
                select(conversation_messages)
                .where(
                    conversation_messages.c.user_id == user_id,
                    conversation_messages.c.conversation_id == conversation_id,
                    conversation_messages.c.role == "assistant",
                )
                .order_by(conversation_messages.c.sequence.asc())
            )
            .mappings()
            .all()
        )
    return [
        {
            "message_id": str(r["message_id"]),
            "content": str(r["content"]),
            "metadata": json.loads(r["metadata_json"]) if r.get("metadata_json") else {},
        }
        for r in rows
    ]


def _claim_latest_queued_turn(engine, store: PostgresChatStore) -> dict[str, Any]:
    with engine.connect() as conn:
        tid = conn.execute(
            select(conversation_turns.c.turn_id)
            .where(conversation_turns.c.state == "queued")
            .order_by(conversation_turns.c.created_at.desc())
            .limit(1)
        ).scalar_one()
    turn = store.claim(str(tid))
    assert turn is not None
    return turn


def _seed_and_finish_scheduled_turn(
    engine,
    store: PostgresChatStore,
    svc: ScheduledChatService,
    *,
    user_id: str,
    schedule_id: str,
    fire_at: datetime,
    assistant_reply: str,
    failed: bool = False,
    code: str | None = None,
    error_message: str | None = None,
) -> dict[str, Any]:
    svc.run_due(worker_id="sched-test", due_before=fire_at + timedelta(seconds=5))
    turn = _claim_latest_queued_turn(engine, store)
    assert turn["scheduled_by_schedule_id"] == schedule_id
    if assistant_reply:
        store.delta(turn, assistant_reply)
    store.finish(turn, failed=failed, code=code, error_message=error_message)
    return turn


def test_user_schedule_success_wakes_pulse_immediately_and_delivers_app_and_discord(tmp_path) -> None:
    engine = _make_engine(tmp_path, "user_sched_success.db")
    _seed_model(engine, "carlos")
    lang_store = UserLanguageStore(engine)
    lang_store.set_ui_locale("carlos", "pt-BR")
    lang_store.set_preferred_language("carlos", "pt-BR")
    t0 = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)

    pulse_store = PulseStore(engine)
    pulse = pulse_store.ensure_primary("carlos")
    pulse = pulse_store.update_pulse(
        "carlos",
        pulse.pulse_id,
        quiet_hours={"enabled": True, "start": "23:00", "end": "07:00", "timezone": "UTC"},
    )
    presence = PresenceStore(engine)
    # Even when user is actively present in desktop app, urgent scheduled report still notifies Discord immediately.
    presence.record_heartbeat("carlos", client_id="desktop-1", surface="desktop", now=t0 + timedelta(seconds=5))
    router, discord_sent = _setup_discord_router(engine, "carlos", pulse.pulse_id, presence_store=presence)

    chat_store = PostgresChatStore(engine)
    _make_worker(engine, chat_store)
    svc = ScheduledChatService(engine, clock=lambda: t0)

    created = svc.create(
        "carlos",
        ScheduledChatInput(
            message="Auditar PRs abertos no repositório",
            provider="openrouter",
            model_id="model-1",
            timezone="UTC",
            recurrence="once",
            fire_at=t0 + timedelta(seconds=1),
            source="user",
        ),
        idempotency_key="sched-user-ok",
    )

    turn = _seed_and_finish_scheduled_turn(
        engine,
        chat_store,
        svc,
        user_id="carlos",
        schedule_id=str(created["schedule_id"]),
        fire_at=t0 + timedelta(seconds=2),
        assistant_reply="Revisei 3 PRs abertos e todos passaram nos testes. O PR #42 está pronto para merge.",
    )

    # Wakes immediately (14:00:05 UTC, outside 23:00-07:00 quiet hours) without waiting 10-minute coalescence!
    t_wake = t0 + timedelta(seconds=5)
    assert has_any_pending_pulse_task_events(engine, now=t_wake) is True
    assert has_pending_task_finished_events(engine, pulse_store, pulse.pulse_id, "carlos", now=t_wake) is True

    # Initialize mirror cursor BEFORE run_due_pulses so Phase 2 genuinely evaluates the new event.
    router.mirror_chat_messages(now=t0 - timedelta(minutes=1))

    pulse_engine = PulseEngine(engine, store=pulse_store, notification_router=router)
    results = pulse_engine.run_due_pulses(now=t_wake)
    assert len(results) == 1
    assert len(results[0].initiatives_created) == 1

    # App delivery: proactive message in Pulse primary conversation with session link.
    refreshed_pulse = pulse_store.get_pulse("carlos", pulse.pulse_id)
    assert refreshed_pulse.primary_conversation_id is not None
    app_msgs = _pulse_chat_messages(engine, "carlos", refreshed_pulse.primary_conversation_id)
    assert len(app_msgs) == 1
    assert "Auditar PRs abertos" in app_msgs[0]["content"]
    assert "PR #42" in app_msgs[0]["content"]
    assert f"/chats/{turn['conversation_id']}" in app_msgs[0]["content"]

    # Discord delivery: clean conversational proactive message (no bureaucratic approve/reject buttons).
    assert len(discord_sent) == 1
    assert discord_sent[0]["channel_id"] == "222222222222222222"
    assert discord_sent[0]["components"] is None
    assert discord_sent[0]["embeds"] is None
    assert "Auditar PRs abertos" in str(discord_sent[0]["content"])
    assert "PR #42" in str(discord_sent[0]["content"])
    assert "(no Orin)" in str(discord_sent[0]["content"])

    # Running mirror_chat_messages afterwards must evaluate and SKIP (zero duplicate Discord message)!
    mirror_stats = router.mirror_chat_messages(now=t_wake + timedelta(seconds=90))
    assert mirror_stats["sent"] == 0
    assert mirror_stats["skipped"] >= 1
    assert len(discord_sent) == 1


def test_cron_create_recurring_delivers_every_run_and_tool_sources_stay_silent(tmp_path) -> None:
    engine = _make_engine(tmp_path, "cron_recurring.db")
    _seed_model(engine, "carlos")
    t0 = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)

    pulse_store = PulseStore(engine)
    pulse = pulse_store.ensure_primary("carlos")
    pulse = pulse_store.update_pulse(
        "carlos",
        pulse.pulse_id,
        quiet_hours={"enabled": False},
    )
    router, discord_sent = _setup_discord_router(engine, "carlos", pulse.pulse_id)

    chat_store = PostgresChatStore(engine)
    _make_worker(engine, chat_store)
    bound_conv = chat_store.create(
        user_id="carlos",
        message="Monitorar fila",
        provider="openrouter",
        model_id="model-1",
        idempotency_key="conv-cron-seed",
    )
    # Finish initial turn so conversation is not busy
    seed_turn = _claim_latest_queued_turn(engine, chat_store)
    chat_store.finish(seed_turn)

    now_ref = [t0]
    svc = ScheduledChatService(engine, clock=lambda: now_ref[0])
    cron_sched = svc.create(
        "carlos",
        ScheduledChatInput(
            message="Checar fila de leads",
            provider="openrouter",
            model_id="model-1",
            timezone="UTC",
            recurrence="cron",
            cron="*/30 * * * *",
            conversation_id=bound_conv.conversation_id,
            source="cron",
        ),
        idempotency_key="cron-job-1",
    )
    sid = str(cron_sched["schedule_id"])
    pulse_engine = PulseEngine(engine, store=pulse_store, notification_router=router)

    # Run 1
    first_fire = datetime.fromisoformat(str(cron_sched["next_fire_at"]).replace("Z", "+00:00"))
    now_ref[0] = first_fire
    _seed_and_finish_scheduled_turn(
        engine,
        chat_store,
        svc,
        user_id="carlos",
        schedule_id=sid,
        fire_at=first_fire,
        assistant_reply="Fila verificada: nenhum lead pendente.",
    )
    t_run1 = datetime.now(UTC) + timedelta(seconds=3)
    assert has_any_pending_pulse_task_events(engine, now=t_run1) is True
    r1 = pulse_engine.run_due_pulses(now=t_run1)
    assert len(r1) == 1 and len(r1[0].initiatives_created) == 1

    # Run 2 (30 min later) with IDENTICAL assistant output — must still notify Pulse + Discord!
    second_fire = first_fire + timedelta(minutes=30)
    now_ref[0] = second_fire
    _seed_and_finish_scheduled_turn(
        engine,
        chat_store,
        svc,
        user_id="carlos",
        schedule_id=sid,
        fire_at=second_fire,
        assistant_reply="Fila verificada: nenhum lead pendente.",
    )
    t_run2 = t_run1 + timedelta(minutes=30)
    assert has_any_pending_pulse_task_events(engine, now=t_run2) is True
    r2 = pulse_engine.run_due_pulses(now=t_run2)
    assert len(r2) == 1 and len(r2[0].initiatives_created) == 1

    refreshed_pulse = pulse_store.get_pulse("carlos", pulse.pulse_id)
    assert refreshed_pulse.primary_conversation_id is not None
    app_msgs = _pulse_chat_messages(engine, "carlos", refreshed_pulse.primary_conversation_id)
    assert len(app_msgs) == 2
    assert len(discord_sent) == 2

    # Internal wakeup schedule stays silent on success (no spam)
    wake_fire = second_fire + timedelta(minutes=2)
    now_ref[0] = wake_fire
    wake_sched = svc.create(
        "carlos",
        ScheduledChatInput(
            message="internal wakeup check",
            provider="openrouter",
            model_id="model-1",
            timezone="UTC",
            recurrence="once",
            fire_at=wake_fire + timedelta(seconds=5),
            conversation_id=bound_conv.conversation_id,
            source="wakeup",
        ),
        idempotency_key="internal-wake-1",
    )
    now_ref[0] = wake_fire + timedelta(seconds=10)
    _seed_and_finish_scheduled_turn(
        engine,
        chat_store,
        svc,
        user_id="carlos",
        schedule_id=str(wake_sched["schedule_id"]),
        fire_at=wake_fire + timedelta(seconds=10),
        assistant_reply="ok",
    )
    assert has_any_pending_pulse_task_events(engine, now=t_run2 + timedelta(minutes=20)) is False


def test_schedule_failure_no_discord_duplicate_and_fallback_when_pulse_paused(tmp_path) -> None:
    engine = _make_engine(tmp_path, "sched_fail_dedupe.db")
    _seed_model(engine, "carlos")
    t0 = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)

    pulse_store = PulseStore(engine)
    pulse = pulse_store.ensure_primary("carlos")
    pulse = pulse_store.update_pulse("carlos", pulse.pulse_id, quiet_hours={"enabled": False})
    router, discord_sent = _setup_discord_router(engine, "carlos", pulse.pulse_id)

    chat_store = PostgresChatStore(engine)
    worker = _make_worker(engine, chat_store)
    fallback_calls: list[dict[str, Any]] = []
    worker._notify_schedule_failure_discord = lambda **kw: fallback_calls.append(kw) or True  # type: ignore[method-assign]

    svc = ScheduledChatService(engine, clock=lambda: t0)
    sched1 = svc.create(
        "carlos",
        ScheduledChatInput(
            message="Sincronizar ClickUp",
            provider="openrouter",
            model_id="model-1",
            timezone="UTC",
            recurrence="once",
            fire_at=t0 + timedelta(seconds=1),
            source="user",
        ),
        idempotency_key="sched-fail-active-pulse",
    )
    _seed_and_finish_scheduled_turn(
        engine,
        chat_store,
        svc,
        user_id="carlos",
        schedule_id=str(sched1["schedule_id"]),
        fire_at=t0 + timedelta(seconds=2),
        assistant_reply="",
        failed=True,
        code="provider_timeout",
        error_message="HTTP 504 Gateway Timeout",
    )

    # Pulse active -> no duplicate direct Discord REST fallback; Pulse delivers to app + Discord.
    assert fallback_calls == []
    t_wake = datetime.now(UTC) + timedelta(seconds=3)
    assert has_any_pending_pulse_task_events(engine, now=t_wake) is True
    pulse_engine = PulseEngine(engine, store=pulse_store, notification_router=router)
    res = pulse_engine.run_due_pulses(now=t_wake)
    assert len(res) == 1 and len(res[0].initiatives_created) == 1
    assert len(discord_sent) == 1
    assert "Sincronizar ClickUp" in str(discord_sent[0]["content"])
    assert "504" in str(discord_sent[0]["content"])

    # Now pause Pulse explicitly -> direct Discord fallback fires instead.
    pulse_store.update_pulse("carlos", pulse.pulse_id, status="paused")
    sched2 = svc.create(
        "carlos",
        ScheduledChatInput(
            message="Sincronizar Notion",
            provider="openrouter",
            model_id="model-1",
            timezone="UTC",
            recurrence="once",
            fire_at=t0 + timedelta(seconds=10),
            source="user",
        ),
        idempotency_key="sched-fail-paused-pulse",
    )
    _seed_and_finish_scheduled_turn(
        engine,
        chat_store,
        svc,
        user_id="carlos",
        schedule_id=str(sched2["schedule_id"]),
        fire_at=t0 + timedelta(seconds=12),
        assistant_reply="",
        failed=True,
        code="provider_error",
        error_message="Rate limit",
    )
    assert len(fallback_calls) == 1
    assert fallback_calls[0]["schedule_id"] == str(sched2["schedule_id"])


def test_schedule_waiting_user_and_reconciliation_pause_wake_pulse_immediately(tmp_path) -> None:
    engine = _make_engine(tmp_path, "sched_blocked.db")
    _seed_model(engine, "carlos")
    lang_store = UserLanguageStore(engine)
    lang_store.set_ui_locale("carlos", "pt-BR")
    lang_store.set_preferred_language("carlos", "pt-BR")
    t0 = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)

    pulse_store = PulseStore(engine)
    pulse = pulse_store.ensure_primary("carlos")
    pulse = pulse_store.update_pulse("carlos", pulse.pulse_id, quiet_hours={"enabled": False})
    presence = PresenceStore(engine)
    presence.record_heartbeat("carlos", client_id="web-1", surface="web", now=t0)
    router, discord_sent = _setup_discord_router(engine, "carlos", pulse.pulse_id, presence_store=presence)

    chat_store = PostgresChatStore(engine)
    worker = _make_worker(engine, chat_store)
    svc = ScheduledChatService(engine, clock=lambda: t0)
    pulse_engine = PulseEngine(engine, store=pulse_store, notification_router=router)

    # A) waiting_user
    sched_wait = svc.create(
        "carlos",
        ScheduledChatInput(
            message="Publicar release no GitHub",
            provider="openrouter",
            model_id="model-1",
            timezone="UTC",
            recurrence="once",
            fire_at=t0 + timedelta(seconds=1),
            source="user",
        ),
        idempotency_key="sched-wait-1",
    )
    _seed_and_finish_scheduled_turn(
        engine,
        chat_store,
        svc,
        user_id="carlos",
        schedule_id=str(sched_wait["schedule_id"]),
        fire_at=t0 + timedelta(seconds=2),
        assistant_reply="Preciso da sua confirmação para publicar a tag v1.4.0.",
        code="WAITING_USER",
    )
    t_wake1 = datetime.now(UTC) + timedelta(seconds=3)
    # Record active presence at t_wake1 so we genuinely verify immediate urgency bypasses grace_delay!
    presence.record_heartbeat("carlos", client_id="web-1", surface="web", now=t_wake1)
    assert has_any_pending_pulse_task_events(engine, now=t_wake1) is True
    r1 = pulse_engine.run_due_pulses(now=t_wake1)
    assert len(r1) == 1 and len(r1[0].initiatives_created) == 1
    assert len(discord_sent) == 1
    assert "esperando sua resposta" in str(discord_sent[0]["content"]).lower()

    # B) pause_for_reconciliation (blocked on unknown external effect)
    svc.create(
        "carlos",
        ScheduledChatInput(
            message="Aplicar migração de produção",
            provider="openrouter",
            model_id="model-1",
            timezone="UTC",
            recurrence="once",
            fire_at=t0 + timedelta(seconds=5),
            source="user",
        ),
        idempotency_key="sched-pause-1",
    )
    svc.run_due(worker_id="sched-test", due_before=t0 + timedelta(seconds=10))
    paused_turn = _claim_latest_queued_turn(engine, chat_store)
    worker._pause_store_for_reconciliation(
        paused_turn,
        code="EFFECT_RECONCILIATION_REQUIRED",
        message="Ação externa interrompida antes da confirmação.",
    )
    # Second call must be idempotent (no duplicate pulse.task.finished)
    worker._pause_store_for_reconciliation(
        paused_turn,
        code="EFFECT_RECONCILIATION_REQUIRED",
        message="Ação externa interrompida antes da confirmação.",
    )
    with engine.connect() as conn:
        paused_events = conn.execute(
            select(pulse_events.c.id).where(
                pulse_events.c.user_id == "carlos",
                pulse_events.c.event_type == "pulse.task.finished",
            )
        ).all()
    assert len(paused_events) == 2  # 1 from waiting_user + 1 from paused (no duplicate!)

    t_wake2 = t_wake1 + timedelta(seconds=5)
    assert has_any_pending_pulse_task_events(engine, now=t_wake2) is True
    r2 = pulse_engine.run_due_pulses(now=t_wake2)
    assert len(r2) == 1 and len(r2[0].initiatives_created) == 1
    assert len(discord_sent) == 2
    assert "reconcilia" in str(discord_sent[1]["content"]).lower()
    assert "Aplicar migração" in str(discord_sent[1]["content"])


def test_permanent_materialize_failure_wakes_pulse_and_notifies_app_and_discord(tmp_path) -> None:
    engine = _make_engine(tmp_path, "sched_mat_fail.db")
    _seed_model(engine, "carlos")
    t0 = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)

    pulse_store = PulseStore(engine)
    pulse = pulse_store.ensure_primary("carlos")
    pulse = pulse_store.update_pulse("carlos", pulse.pulse_id, quiet_hours={"enabled": False})
    router, discord_sent = _setup_discord_router(engine, "carlos", pulse.pulse_id)

    svc = ScheduledChatService(engine, clock=lambda: t0)
    sched = svc.create(
        "carlos",
        ScheduledChatInput(
            message="Enviar resumo financeiro",
            provider="openrouter",
            model_id="model-1",
            timezone="UTC",
            recurrence="once",
            fire_at=t0 + timedelta(seconds=1),
            source="user",
        ),
        idempotency_key="sched-mat-fail-1",
    )
    # Disable provider before run_due so materialization fails permanently with model_unauthorized
    with engine.begin() as conn:
        conn.execute(
            provider_configurations.update()
            .where(provider_configurations.c.user_id == "carlos")
            .values(enabled=False)
        )

    svc.run_due(worker_id="sched-test", due_before=t0 + timedelta(seconds=5))

    with engine.connect() as conn:
        srow = conn.execute(
            select(schedules.c.last_status, schedules.c.consecutive_failures, schedules.c.last_error).where(
                schedules.c.schedule_id == sched["schedule_id"]
            )
        ).mappings().first()
    assert srow is not None
    assert srow["last_status"] == "failed"
    assert int(srow["consecutive_failures"] or 0) == 1
    assert "authorized" in str(srow["last_error"] or "").lower()

    t_wake = t0 + timedelta(seconds=10)
    assert has_any_pending_pulse_task_events(engine, now=t_wake) is True
    pulse_engine = PulseEngine(engine, store=pulse_store, notification_router=router)
    res = pulse_engine.run_due_pulses(now=t_wake)
    assert len(res) == 1 and len(res[0].initiatives_created) == 1

    refreshed_pulse = pulse_store.get_pulse("carlos", pulse.pulse_id)
    assert refreshed_pulse.primary_conversation_id is not None
    app_msgs = _pulse_chat_messages(engine, "carlos", refreshed_pulse.primary_conversation_id)
    assert len(app_msgs) == 1
    assert "Enviar resumo financeiro" in app_msgs[0]["content"]
    assert len(discord_sent) == 1
    assert "Enviar resumo financeiro" in str(discord_sent[0]["content"])


def test_task_report_resilient_to_quota_topic_veto_and_discord_transient_failure(tmp_path) -> None:
    engine = _make_engine(tmp_path, "sched_resilience.db")
    _seed_model(engine, "carlos")
    t0 = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)

    pulse_store = PulseStore(engine)
    pulse = pulse_store.ensure_primary("carlos")
    pulse = pulse_store.update_pulse("carlos", pulse.pulse_id, quiet_hours={"enabled": False})

    # 1) evaluate_proposal must NEVER drop deterministic task_report under quota, active code, or negative topic weight
    tp = ReflectionProposal(
        kind="discovery",
        title="Concluído: Relatório diário",
        proactive_message="**Relatório diário** terminou. Tudo certo.",
        dedupe_key="system:task_group:resilience:1",
        topic_tags=("task", "completed"),
        project_id="proj_busy",
        metadata={"deterministic_system": True, "task_report": True, "informational_only": True},
        scores=DecisionScores(
            relevance=0.92,
            urgency=0.86,
            impact=0.86,
            novelty=0.85,
            confidence=0.98,
            user_receptivity=0.90,
            cost_efficiency=1.0,
        ),
    )
    outcome = evaluate_proposal(
        pulse_store,
        pulse,
        tp,
        topic_weights={"task": -0.95, "completed": -0.95},
        active_code_project_ids={"proj_busy"},
        quota_constrained=True,
        pacing=ProactivePacingConfig(max_daily_proactive=1, cooldown_minutes=240, max_daily_task_reports=12),
        now=t0,
    )
    assert outcome.accepted is True

    # 2) Transient Discord failure during dispatch_initiative is recovered by mirror_chat_messages!
    fail_flag: dict[str, Exception | None] = {"exc": RuntimeError("Discord 502 transient")}
    router, discord_sent = _setup_discord_router(engine, "carlos", pulse.pulse_id, fail_flag=fail_flag)
    # Initialize mirror cursor BEFORE emitting the scheduled completion (as in steady-state runtime)
    router.mirror_chat_messages(now=t0 - timedelta(minutes=2))

    chat_store = PostgresChatStore(engine)
    _make_worker(engine, chat_store)
    svc = ScheduledChatService(engine, clock=lambda: t0)
    sched = svc.create(
        "carlos",
        ScheduledChatInput(
            message="Backup banco local",
            provider="openrouter",
            model_id="model-1",
            timezone="UTC",
            recurrence="once",
            fire_at=t0 + timedelta(seconds=1),
            source="user",
        ),
        idempotency_key="sched-discord-retry",
    )
    _seed_and_finish_scheduled_turn(
        engine,
        chat_store,
        svc,
        user_id="carlos",
        schedule_id=str(sched["schedule_id"]),
        fire_at=t0 + timedelta(seconds=2),
        assistant_reply="Backup concluído com sucesso (42 MB).",
    )

    t_cycle = datetime.now(UTC) + timedelta(seconds=5)
    pulse_engine = PulseEngine(engine, store=pulse_store, notification_router=router)
    res = pulse_engine.run_due_pulses(now=t_cycle)
    assert len(res) == 1 and len(res[0].initiatives_created) == 1
    # Initial Discord dispatch failed transiently:
    assert discord_sent == []
    with engine.connect() as conn:
        drows = conn.execute(select(pulse_notification_deliveries.c.status)).scalars().all()
    assert drows == ["failed"]

    # Discord recovers; mirror_chat_messages sees failed initiative delivery is NOT sent and delivers fallback!
    fail_flag["exc"] = None
    mirror_stats = router.mirror_chat_messages(now=t_cycle + timedelta(seconds=70))
    assert mirror_stats["sent"] == 1
    assert len(discord_sent) == 1
    assert "Backup banco local" in str(discord_sent[0]["content"])


def test_new_user_auto_bootstraps_pulse_and_quiet_hours_defers_until_wake(tmp_path) -> None:
    engine = _make_engine(tmp_path, "sched_bootstrap_qh.db")
    _seed_model(engine, "new_user")
    t0 = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)

    # Confirm zero pulse instances initially
    with engine.connect() as conn:
        assert conn.execute(select(pulse_instances.c.pulse_id).where(pulse_instances.c.user_id == "new_user")).all() == []

    chat_store = PostgresChatStore(engine)
    _make_worker(engine, chat_store)
    svc = ScheduledChatService(engine, clock=lambda: t0)
    sched = svc.create(
        "new_user",
        ScheduledChatInput(
            message="Primeiro agendamento do usuário",
            provider="openrouter",
            model_id="model-1",
            timezone="UTC",
            recurrence="once",
            fire_at=t0 + timedelta(seconds=1),
            source="user",
        ),
        idempotency_key="sched-new-user",
    )
    _seed_and_finish_scheduled_turn(
        engine,
        chat_store,
        svc,
        user_id="new_user",
        schedule_id=str(sched["schedule_id"]),
        fire_at=t0 + timedelta(seconds=2),
        assistant_reply="Tudo pronto no seu primeiro agendamento!",
    )

    pulse_store = PulseStore(engine)
    pulses = pulse_store.list_pulses("new_user")
    assert len(pulses) == 1
    pulse = pulses[0]

    # Configure quiet hours 23:00-07:00 UTC and verify real run_due_pulses defers at night and delivers on wake!
    pulse = pulse_store.update_pulse(
        "new_user",
        pulse.pulse_id,
        quiet_hours={"enabled": True, "start": "23:00", "end": "07:00", "timezone": "UTC"},
    )
    router, discord_sent = _setup_discord_router(engine, "new_user", pulse.pulse_id)
    pulse_engine = PulseEngine(engine, store=pulse_store, notification_router=router)

    t_night = datetime(2026, 12, 22, 1, 0, tzinfo=UTC)
    t_morning = datetime(2026, 12, 22, 7, 5, tzinfo=UTC)
    assert has_pending_task_finished_events(
        engine,
        pulse_store,
        pulse.pulse_id,
        "new_user",
        quiet_hours=pulse.quiet_hours,
        now=t_night,
    ) is False
    # Even if a cycle runs during quiet hours, the normal schedule completion is deferred (zero app/Discord sends).
    night_res = pulse_engine.run_cycle("new_user", pulse.pulse_id, now=t_night)
    assert night_res.initiatives_created == ()
    assert discord_sent == []

    # After quiet hours end, pending deferred event wakes Pulse and delivers to both app and Discord!
    assert has_pending_task_finished_events(
        engine,
        pulse_store,
        pulse.pulse_id,
        "new_user",
        quiet_hours=pulse.quiet_hours,
        now=t_morning,
    ) is True
    morning_res = pulse_engine.run_due_pulses(now=t_morning)
    assert len(morning_res) == 1 and len(morning_res[0].initiatives_created) == 1
    assert len(discord_sent) == 1


def test_redteam_suppressed_initiative_not_mirrored_and_first_user_discord_fallback(tmp_path) -> None:
    engine = _make_engine(tmp_path, "rt_suppressed_and_first_fallback.db")
    _seed_model(engine, "carlos")
    t0 = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)

    # 1) BLOCKER #1: Suppressed / resolved initiative must NEVER be mirrored to Discord by mirror_chat_messages
    pulse_store = PulseStore(engine)
    pulse = pulse_store.ensure_primary("carlos")
    pulse = pulse_store.update_pulse("carlos", pulse.pulse_id, quiet_hours={"enabled": False})
    presence = PresenceStore(engine)
    presence.record_heartbeat("carlos", client_id="desk-1", surface="desktop", now=t0)
    router, discord_sent = _setup_discord_router(engine, "carlos", pulse.pulse_id, presence_store=presence)
    router.mirror_chat_messages(now=t0 - timedelta(minutes=2))

    # Create a normal initiative delivered to chat + grace_delayed on Discord, then resolve/suppress in app
    init = pulse_store.create_initiative(
        "carlos",
        pulse.pulse_id,
        kind="discovery",
        title="Sugestão normal",
        dedupe_key="dedupe-suppressed-1",
        state="ready",
        urgency="normal",
        summary_markdown="Sugestão que o usuário dispensou no app.",
        created_at=t0,
    )
    from agentos.pulse.proactive_delivery import deliver_proactive_chat_message

    deliver_proactive_chat_message(
        engine,
        user_id="carlos",
        pulse=pulse,
        content="Sugestão que o usuário dispensou no app.",
        metadata={"source_initiative_id": init.initiative_id},
        now=t0,
    )
    deliveries = router.dispatch_initiative("carlos", pulse, init, now=t0)
    assert len(deliveries) == 1 and deliveries[0]["status"] == "grace_delayed"

    resolved_init = pulse_store.transition_initiative_state(
        "carlos",
        init.initiative_id,
        expected_states=("ready",),
        new_state="rejected",
        resolved_via="web",
        resolved_at=t0 + timedelta(seconds=10),
    )
    assert resolved_init is not None
    router.on_initiative_resolved(
        "carlos",
        pulse,
        resolved_init,
        decision="rejected",
        resolved_via="web",
        resolved_at=t0 + timedelta(seconds=10),
        dispatch_external=False,
    )
    # After 60s age_gate, mirror_chat_messages MUST skip the suppressed/resolved initiative!
    stats = router.mirror_chat_messages(now=t0 + timedelta(seconds=90))
    assert stats["sent"] == 0
    assert discord_sent == []

    # 2) MAJOR #6: Brand new user whose very first scheduled run hits transient Discord failure still gets fallback!
    _seed_model(engine, "fresh_user")
    chat_store = PostgresChatStore(engine)
    _make_worker(engine, chat_store)
    svc = ScheduledChatService(engine, clock=lambda: t0)
    sched = svc.create(
        "fresh_user",
        ScheduledChatInput(
            message="Primeiro relatório fresh_user",
            provider="openrouter",
            model_id="model-1",
            timezone="UTC",
            recurrence="once",
            fire_at=t0 + timedelta(seconds=1),
            source="user",
        ),
        idempotency_key="fresh-user-1",
    )
    _seed_and_finish_scheduled_turn(
        engine,
        chat_store,
        svc,
        user_id="fresh_user",
        schedule_id=str(sched["schedule_id"]),
        fire_at=t0 + timedelta(seconds=2),
        assistant_reply="Relatório gerado com sucesso.",
    )
    fresh_pulse = pulse_store.list_pulses("fresh_user")[0]
    fresh_pulse = pulse_store.update_pulse("fresh_user", fresh_pulse.pulse_id, quiet_hours={"enabled": False})
    fail_flag: dict[str, Exception | None] = {"exc": RuntimeError("Bearer secret_token_123456789012345 failed")}
    fresh_router, fresh_sent = _setup_discord_router(engine, "fresh_user", fresh_pulse.pulse_id, fail_flag=fail_flag)
    # NOTE: mirror_chat_messages was NEVER called before — cursor was seeded at 0 during auto-bootstrap!
    t_run = datetime.now(UTC) + timedelta(seconds=5)
    PulseEngine(engine, store=pulse_store, notification_router=fresh_router).run_due_pulses(now=t_run)
    assert fresh_sent == []
    # Also verify secret was sanitized in pulse_notification_deliveries.last_error (MAJOR #4)!
    with engine.connect() as conn:
        last_err = conn.execute(
            select(pulse_notification_deliveries.c.last_error).where(
                pulse_notification_deliveries.c.user_id == "fresh_user"
            )
        ).scalar()
    assert "secret_token_123456789012345" not in str(last_err or "")

    fail_flag["exc"] = None
    fallback_stats = fresh_router.mirror_chat_messages(now=t_run + timedelta(seconds=70))
    assert fallback_stats["sent"] == 1
    assert len(fresh_sent) == 1
    assert "Primeiro relatório fresh_user" in str(fresh_sent[0]["content"])


def test_redteam_daily_cap_repeated_failures_redaction_and_inactive_user(tmp_path) -> None:
    engine = _make_engine(tmp_path, "rt_cap_failures_redaction_inactive.db")
    _seed_model(engine, "carlos")
    t0 = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)

    # 1) MAJOR #7: Inactive user must NOT get an active Pulse auto-bootstrapped
    with engine.begin() as conn:
        conn.execute(
            insert(users).values(
                user_id="inactive_u",
                username="inactive_u",
                display_name="Inactive User",
                password_hash="x",
                role="member",
                active=False,
                created_at=t0,
                updated_at=t0,
                password_changed_at=t0,
            )
        )
    from agentos.pulse.task_events import TaskFinishedCollector, emit_pulse_task_finished

    emitted_inactive = emit_pulse_task_finished(
        engine,
        user_id="inactive_u",
        source="schedule",
        title="Agenda antiga",
        status="failed",
        schedule_id="s_inact",
        ensure_primary_if_missing=True,
        now=t0,
    )
    assert emitted_inactive == []
    assert PulseStore(engine).list_pulses("inactive_u") == []

    # 2) MAJOR #2 & #3 & #4: Repeated identical failures (<6h) with report_requested=True still deliver,
    #    daily_cap=12 does NOT silence explicit schedule reports or waiting_user, and secrets are redacted!
    pulse_store = PulseStore(engine)
    pulse = pulse_store.ensure_primary("carlos")
    pulse = pulse_store.update_pulse("carlos", pulse.pulse_id, quiet_hours={"enabled": False})
    col = TaskFinishedCollector()

    # Pre-fill cursor with 12 deliveries in last 24h (daily_cap reached!)
    cursor: dict[str, Any] = {
        "delivered_timestamps_24h": [(t0 - timedelta(minutes=i * 5 + 1)).isoformat() for i in range(12)]
    }

    # Failure #1 with secret token in error and result_text
    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="schedule",
        title="Sync API",
        status="failed",
        schedule_id="sched_rep_fail",
        error="HTTP 502 with Authorization: Bearer sk-ant-secretvalue1234567890",
        result_text="Token leaked: sk-ant-secretvalue1234567890",
        is_recurring=True,
        report_requested=True,
        urgent=True,
        now=t0,
    )
    d1, cursor = col.collect(engine, pulse, cursor, now=t0 + timedelta(seconds=5))
    assert len(d1) == 1
    item1 = d1[0].metadata["items"][0]
    assert "sk-ant-secretvalue1234567890" not in str(item1.get("error_redacted") or "")
    assert "sk-ant-secretvalue1234567890" not in str(item1.get("result_excerpt") or "")

    # Failure #2 (identical error, only 15 min later < 6h!) with report_requested=True MUST STILL deliver!
    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="schedule",
        title="Sync API",
        status="failed",
        schedule_id="sched_rep_fail",
        error="HTTP 502 with Authorization: Bearer sk-ant-secretvalue1234567890",
        is_recurring=True,
        report_requested=True,
        urgent=True,
        now=t0 + timedelta(minutes=15),
    )
    d2, cursor = col.collect(engine, pulse, cursor, now=t0 + timedelta(minutes=15, seconds=5))
    assert len(d2) == 1

    # Blocked waiting_user after daily_cap MUST STILL deliver!
    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="schedule",
        title="Deploy produção",
        status="waiting_user",
        schedule_id="sched_wait_cap",
        report_requested=False,
        now=t0 + timedelta(minutes=20),
    )
    d3, cursor = col.collect(engine, pulse, cursor, now=t0 + timedelta(minutes=20, seconds=5))
    assert len(d3) == 1
