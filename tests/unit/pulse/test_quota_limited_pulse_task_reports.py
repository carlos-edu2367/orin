"""A Pulse stuck in ``quota_limited`` must recover by itself and never swallow reports of finished schedules.

Reproduces 2026-12-22: the primary Pulse hit its budget on 2026-12-06 and stayed limited for 16 days, because
only a running cycle could lift the limit and a limited Pulse ran no cycle.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event, select, update

from agentos.conversations.chat import PostgresChatStore
from agentos.discord.store import PostgresDiscordStore
from agentos.persistence.postgres.schema import (
    conversation_turns,
    pulse_events,
    pulse_initiatives,
    pulse_instances,
    pulse_observation_cursors,
)
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.pulse import task_events
from agentos.pulse.engine import _REFLECTION_RETRY_STATE_CURSOR, PulseEngine, ReflectionOutput
from agentos.pulse.notification_router import PulseNotificationRouter
from agentos.pulse.store import PulseStore
from agentos.pulse.task_events import has_any_pending_pulse_task_events
from agentos.scheduler.scheduled_chats import ScheduledChatInput, ScheduledChatService

from test_scheduled_session_pulse_wakeup import (
    FakeDiscordRestClient,
    _make_engine,
    _make_worker,
    _pulse_chat_messages,
    _seed_and_finish_scheduled_turn,
    _seed_model,
)

USER = "carlos"


def _set_row(engine, pulse_id: str, **values: Any) -> None:
    with engine.begin() as conn:
        conn.execute(update(pulse_instances).where(pulse_instances.c.pulse_id == pulse_id).values(**values))


def _setup(tmp_path):
    engine = _make_engine(tmp_path, "quota_limited.db")
    _seed_model(engine, USER)
    store = PulseStore(engine)
    pulse = store.ensure_primary(USER)
    store.update_pulse(USER, pulse.pulse_id, quiet_hours={"enabled": False}, response_language="pt-BR")
    return engine, store, pulse.pulse_id


def _dm_router(engine):
    """Discord set up like the affected install: a bot and an allowed user, with no route for the Pulse."""
    cipher = ProviderSecretCipher()
    discord_store = PostgresDiscordStore(engine, cipher)
    discord_store.save_config(
        USER,
        enabled=True,
        bot_token="MTIzNDU2Nzg5MDEyMzQ1Njc4.fake.secretTokXYZ",
        allowed_discord_user_ids=["111111111111111111"],
        allowed_channel_ids=[],
    )
    sent: list[dict[str, Any]] = []

    def _factory(token: str) -> FakeDiscordRestClient:
        client = FakeDiscordRestClient(token=token)
        client.sent_messages = sent
        return client

    router = PulseNotificationRouter(
        engine, cipher=cipher, discord_store=discord_store, rest_client_factory=_factory
    )
    return router, sent


def _finish_cron_run(engine, reply: str) -> None:
    chat_store = PostgresChatStore(engine)
    _make_worker(engine, chat_store)
    t0 = datetime.now(UTC)
    svc = ScheduledChatService(engine, clock=lambda: t0)
    created = svc.create(
        USER,
        ScheduledChatInput(
            message="Pesquisa de aluguel",
            provider="openrouter",
            model_id="model-1",
            timezone="UTC",
            recurrence="once",
            fire_at=t0 + timedelta(seconds=1),
            source="cron",
        ),
        idempotency_key="quota-limited-run",
    )
    _seed_and_finish_scheduled_turn(
        engine,
        chat_store,
        svc,
        user_id=USER,
        schedule_id=str(created["schedule_id"]),
        fire_at=t0 + timedelta(seconds=2),
        assistant_reply=reply,
    )


def _no_llm(*_args: Any, **_kwargs: Any) -> ReflectionOutput:
    return ReflectionOutput()


def test_pulse_limited_on_a_past_day_reports_schedule_and_reactivates(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    router, sent = _dm_router(engine)
    # The exact state found in the affected database.
    _set_row(
        engine,
        pid,
        status="quota_limited",
        tokens_used_today=255_194,
        tokens_usage_date="2026-12-06",
        daily_token_budget=1_000_000_000,
        last_observed_at=datetime(2026, 12, 6, 8, 28, tzinfo=UTC),
    )

    _finish_cron_run(engine, "Encontrei 4 apartamentos. O melhor custa R$ 3.200.")

    now = datetime.now(UTC) + timedelta(seconds=5)
    assert has_any_pending_pulse_task_events(engine, now=now) is True
    results = PulseEngine(
        engine, store=store, notification_router=router, reflection_runner=_no_llm
    ).run_due_pulses(now=now)

    assert len(results) == 1 and results[0].skipped_reason is None
    pulse = store.get_pulse(USER, pid)
    assert pulse.status == "active"
    messages = _pulse_chat_messages(engine, USER, str(pulse.primary_conversation_id))
    assert [m for m in messages if "Pesquisa de aluguel" in m["content"] and "R$ 3.200" in m["content"]]
    reports = [m for m in sent if "Pesquisa de aluguel" in str(m["content"])]
    assert len(reports) == 1
    assert reports[0]["channel_id"] == "dm_111111111111111111"


def test_budget_exhausted_today_still_reports_without_llm_or_side_effects(tmp_path, monkeypatch) -> None:
    engine, store, pid = _setup(tmp_path)
    router, sent = _dm_router(engine)
    # Long enough that an active Pulse would ask the model for a summary.
    _finish_cron_run(engine, "Detalhe do levantamento. " * 60 + "\n\nEncontrei 4 apartamentos. O melhor custa R$ 3.200.")
    now = datetime.now(UTC) + timedelta(seconds=5)
    _set_row(
        engine,
        pid,
        status="quota_limited",
        tokens_used_today=1000,
        tokens_usage_date=now.strftime("%Y-%m-%d"),
        daily_token_budget=1000,
    )

    llm_calls: list[str] = []
    monkeypatch.setattr(task_events, "invoke_pulse_with_fallback", lambda *a, **k: llm_calls.append("summary"))

    def _runner(*_args: Any, **_kwargs: Any) -> ReflectionOutput:
        llm_calls.append("reflection")
        return ReflectionOutput()

    pulse_engine = PulseEngine(engine, store=store, notification_router=router, reflection_runner=_runner)
    assert has_any_pending_pulse_task_events(engine, now=now) is True
    results = pulse_engine.run_due_pulses(now=now)

    assert len(results) == 1 and len(results[0].initiatives_created) == 1
    assert llm_calls == []
    pulse = store.get_pulse(USER, pid)
    assert pulse.status == "quota_limited"
    assert pulse.tokens_used_today == 1000
    messages = _pulse_chat_messages(engine, USER, str(pulse.primary_conversation_id))
    assert len(messages) == 1 and "R$ 3.200" in messages[0]["content"]
    assert len(sent) == 1

    # The other collectors did not run, so the next full cycle still sees everything they would have seen.
    with engine.connect() as conn:
        cursors = set(
            conn.execute(
                select(pulse_observation_cursors.c.collector_name).where(pulse_observation_cursors.c.pulse_id == pid)
            ).scalars()
        )
    assert "task_finished" in cursors
    assert cursors.isdisjoint({"conversations", "files_projects", "memories", "system_events"})

    # Reported once: nothing left to wake for, and no cycle until the budget is back.
    later = now + timedelta(seconds=30)
    assert has_any_pending_pulse_task_events(engine, now=later) is False
    assert pulse_engine.run_due_pulses(now=later) == []
    assert len(sent) == 1


@pytest.mark.parametrize("status", ["paused", "sleeping"])
def test_paused_or_sleeping_pulse_is_never_reactivated_and_stays_silent(tmp_path, status: str) -> None:
    engine, store, pid = _setup(tmp_path)
    _set_row(engine, pid, status=status, tokens_used_today=5, tokens_usage_date="2026-12-06", daily_token_budget=1)

    _finish_cron_run(engine, "Pronto.")
    now = datetime.now(UTC) + timedelta(seconds=5)
    assert PulseEngine(engine, store=store, reflection_runner=_no_llm).run_due_pulses(now=now) == []
    assert store.refresh_quota_status(USER, pid, now=now).status == status
    # A turn that was already running when the user paused must not turn the pause into a self-lifting limit.
    assert store.record_tokens_spent(USER, pid, 50, now=now).status == status
    with engine.connect() as conn:
        types = conn.execute(select(pulse_events.c.event_type).where(pulse_events.c.pulse_id == pid)).scalars().all()
    assert "pulse.task.finished" not in types


def test_limit_lifts_on_day_rollover_or_bigger_budget_only(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    store.update_pulse(USER, pid, daily_token_budget=1000)
    now = datetime.now(UTC)
    assert store.record_tokens_spent(USER, pid, 1200, now=now).status == "quota_limited"

    assert store.resume_quota_limited_pulses(now=now) == []
    assert store.update_pulse(USER, pid, daily_token_budget=1100).status == "quota_limited"
    assert store.update_pulse(USER, pid, daily_token_budget=5000).status == "active"

    assert store.record_tokens_spent(USER, pid, 4000, now=now).status == "quota_limited"
    assert store.resume_quota_limited_pulses(now=now + timedelta(days=1)) == [pid]
    assert store.get_pulse(USER, pid).status == "active"


def test_quota_transition_loses_to_a_concurrent_pause(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    _set_row(engine, pid, status="quota_limited", tokens_used_today=9, tokens_usage_date="2026-12-06")
    stale = store.get_pulse(USER, pid)
    store.update_pulse(USER, pid, status="paused")

    assert store._transition_quota_status(stale, "active", datetime.now(UTC)) is False
    assert store.get_pulse(USER, pid).status == "paused"


def _limit_today(engine, pulse_id: str, now: datetime) -> None:
    _set_row(
        engine,
        pulse_id,
        status="quota_limited",
        tokens_used_today=1000,
        tokens_usage_date=now.strftime("%Y-%m-%d"),
        daily_token_budget=1000,
    )


def _emit(engine, now: datetime, **overrides: Any) -> None:
    fields: dict[str, Any] = {
        "source": "schedule",
        "title": "Pesquisa",
        "status": "succeeded",
        "schedule_id": "s1",
        "result_text": "Pronto. Tudo certo.",
        "urgent": True,
        "report_requested": True,
    }
    task_events.emit_pulse_task_finished(engine, user_id=USER, now=now, **{**fields, **overrides})


def test_limited_cycle_never_dispatches_a_cached_objective_check(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    store.update_pulse(USER, pid, autonomy_level=3)
    now = datetime.now(UTC)
    objective = store.create_objective(
        USER,
        pid,
        title="Acompanhar preços",
        description="x",
        source_kind="declared",
        status="active",
        tracking_config={"auto_check_approved": True},
    )
    retry_state = {
        "consecutive_busy": 1,
        "first_busy_at": now.isoformat(),
        "last_busy_at": now.isoformat(),
        "provider": "openrouter",
        "reflection_pending": True,
        "pending_deltas": [],
        "checked_objective_ids": [objective.objective_id],
        "checked_objective_results": {
            objective.objective_id: {
                "objective_id": objective.objective_id,
                "status": "needs_execution",
                "summary": "precisa buscar",
                "evidence": [],
                "has_material_update": False,
                "unverified_external_sources": ["web"],
                "recommended_action": None,
            }
        },
    }
    store.set_cursor(USER, pid, _REFLECTION_RETRY_STATE_CURSOR, retry_state, last_delta_count=0)
    _limit_today(engine, pid, now)
    _emit(engine, now)

    results = PulseEngine(engine, store=store, reflection_runner=_no_llm).run_due_pulses(now=now)

    assert len(results) == 1 and len(results[0].initiatives_created) == 1
    with engine.connect() as conn:
        assert conn.execute(select(conversation_turns.c.turn_id)).all() == []
        assert conn.execute(select(pulse_initiatives.c.kind)).scalars().all() == ["discovery"]
    # The deferred reflection is still waiting for the next full cycle.
    assert store.get_cursor(pid, _REFLECTION_RETRY_STATE_CURSOR) == retry_state


def test_a_page_of_silent_events_does_not_hide_a_finished_schedule(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    now = datetime.now(UTC)
    _limit_today(engine, pid, now)
    for index in range(50):
        _emit(engine, now, source="subagent", schedule_id=None, agent_id=f"a{index}", urgent=False, report_requested=False)
    _emit(engine, now, title="Relatório do agendamento")

    assert has_any_pending_pulse_task_events(engine, now=now) is True
    PulseEngine(engine, store=store, reflection_runner=_no_llm).run_due_pulses(now=now)

    messages = _pulse_chat_messages(engine, USER, str(store.get_pulse(USER, pid).primary_conversation_id))
    assert len(messages) == 1 and "Relatório do agendamento" in messages[0]["content"]
    assert has_any_pending_pulse_task_events(engine, now=now) is False


def test_limited_cycle_without_anything_to_report_creates_no_digest(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    pulse_engine = PulseEngine(engine, store=store, reflection_runner=_no_llm)
    start = datetime.now(UTC)
    unchanged = {"urgent": False, "report_requested": False, "is_recurring": True}

    _emit(engine, start, **unchanged)
    first = start + timedelta(minutes=11)
    _limit_today(engine, pid, first)
    assert len(pulse_engine.run_due_pulses(now=first)[0].initiatives_created) == 1

    store.create_initiative(
        USER,
        pid,
        kind="discovery",
        title="Item de digest",
        dedupe_key="d1",
        state="ready",
        urgency="digest",
        summary_markdown="algo",
        created_at=first,
    )
    _emit(engine, first, **unchanged)  # same result as before, so the collector drops it
    second = first + timedelta(minutes=11)
    _limit_today(engine, pid, second)
    results = pulse_engine.run_due_pulses(now=second)

    assert [(r.skipped_reason, r.initiatives_created) for r in results] == [("no_delta", ())]


def test_pause_committed_while_tokens_are_recorded_is_kept(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    store.update_pulse(USER, pid, daily_token_budget=1000)
    paused: list[bool] = []

    @event.listens_for(engine, "before_cursor_execute")
    def _pause_first(_conn, _cursor, statement, *_args) -> None:
        if not paused and statement.startswith("UPDATE pulse_instances") and "tokens_used_today" in statement:
            paused.append(True)
            PulseStore(engine).update_pulse(USER, pid, status="paused")

    assert store.record_tokens_spent(USER, pid, 5000).status == "paused"
    assert paused == [True]


def test_active_pulse_is_not_woken_early_by_a_full_page_of_events(tmp_path) -> None:
    engine, store, pid = _setup(tmp_path)
    now = datetime.now(UTC)
    store.update_pulse(USER, pid, last_observed_at=now)
    for index in range(50):
        _emit(engine, now, source="subagent", schedule_id=None, agent_id=f"a{index}", urgent=False, report_requested=False)

    soon = now + timedelta(seconds=3)
    assert has_any_pending_pulse_task_events(engine, now=soon) is False
    assert PulseEngine(engine, store=store, reflection_runner=_no_llm).run_due_pulses(now=soon) == []
