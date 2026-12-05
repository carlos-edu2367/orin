"""Unit tests for proactive Orin Pulse system events, deterministic initiatives, provider fallback, and local bootstrap."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

from sqlalchemy import insert

from agentos.accounts.store import FIRST_USER_ID
from agentos.persistence.postgres.schema import (
    conversation_turns,
    conversations,
    metadata,
    provider_configurations,
    schedules,
)
from agentos.persistence.sqlite import create_local_engine
from agentos.pulse.collectors import SystemEventsCollector
from agentos.pulse.engine import PulseEngine, ReflectionOutput
from agentos.pulse.store import PulseStore
from agentos.shared_pool.auto_router import AutoRouteResolution
from agentos.workers.scheduler import _maybe_run_pulse_cycles


def _make_engine(tmp_path):
    engine = create_local_engine(f"sqlite:///{tmp_path / 'pulse_proactive.db'}")
    metadata.create_all(engine)
    return engine


def test_pulse_engine_creates_deterministic_update_initiative_without_llm(tmp_path):
    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    pulse = store.ensure_primary(FIRST_USER_ID)
    router = MagicMock()

    now = datetime(2026, 12, 5, 16, 0, tzinfo=UTC)
    eng = PulseEngine(
        engine,
        store=store,
        profile_files=False,
        notification_router=router,
        update_status_provider=lambda: {
            "update_available": True,
            "prepared": True,
            "current_version": "1.0.1",
            "latest_version": "1.0.2",
            "release_url": "https://github.com/carlos-edu2367/orin/releases/tag/v1.0.2",
        },
    )

    result = eng.run_cycle(FIRST_USER_ID, pulse.pulse_id, now=now)

    assert result.skipped_reason is None
    assert result.llm_called is False
    assert result.delta_count == 1
    assert len(result.initiatives_created) == 1

    initiatives, _ = store.list_feed(FIRST_USER_ID, pulse_id=pulse.pulse_id)
    assert len(initiatives) == 1
    assert "1.0.2" in initiatives[0].title
    assert initiatives[0].urgency == "immediate"
    assert router.dispatch_initiative.call_count == 1

    # Event emitted includes rich title/summary/pulse_name for Desktop & Mobile SSE notifications
    events = store.list_audit_events(FIRST_USER_ID, pulse_id=pulse.pulse_id)
    created_events = [e for e in events if e.event_type == "pulse.initiative.created"]
    assert len(created_events) == 1
    assert "1.0.2" in str(created_events[0].payload.get("title") or "")
    assert created_events[0].payload.get("summary")
    assert created_events[0].payload.get("pulse_name") == pulse.display_name

    # Idempotency: running again same day with same update state produces zero new deltas
    second = eng.run_cycle(FIRST_USER_ID, pulse.pulse_id, now=now + timedelta(minutes=20))
    assert second.delta_count == 0
    assert second.skipped_reason == "no_delta"


def test_system_events_collector_detects_waiting_turns_and_failed_schedules_with_isolation(tmp_path):
    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    pulse = store.ensure_primary("alice")
    now = datetime(2026, 12, 5, 18, 0, tzinfo=UTC)

    with engine.begin() as conn:
        conn.execute(
            insert(conversations).values(
                conversation_id="conv_wait_1",
                user_id="alice",
                title="Deploy produção",
                provider="openai",
                model_id="gpt-4o",
                state="active",
                mode="code",
                created_at=now - timedelta(hours=1),
                updated_at=now - timedelta(minutes=25),
            )
        )
        conn.execute(
            insert(conversation_turns).values(
                turn_id="turn_wait_1",
                conversation_id="conv_wait_1",
                execution_id="exec_wait_1",
                user_id="alice",
                user_message_id="msg_u_1",
                assistant_message_id="msg_a_1",
                idempotency_key="idem_turn_1",
                provider="openai",
                model_id="gpt-4o",
                state="waiting_user",
                initiator_kind="person",
                initial_turn_tainted=False,
                created_at=now - timedelta(minutes=25),
                updated_at=now - timedelta(minutes=20),
            )
        )
        conn.execute(
            insert(schedules).values(
                schedule_id="sched_daily_1",
                user_id="alice",
                workspace_id="ws_1",
                agent_id="agent_1",
                schedule_type="cron",
                target={"kind": "chat"},
                rule={"cron": "0 9 * * *"},
                timezone="UTC",
                policies={},
                state="active",
                version=1,
                starts_at=now - timedelta(days=2),
                idempotency_key="idem_sched_1",
                created_at=now - timedelta(days=2),
                updated_at=now - timedelta(minutes=5),
                consecutive_failures=3,
                last_run_at=now - timedelta(minutes=5),
                last_status="failed",
                last_error="Provider timeout",
                auto_paused_reason=None,
            )
        )

    # In server mode (profile_files=True), host updates are never exposed, only user's own DB events.
    collector = SystemEventsCollector(
        profile_files=True,
        update_status_provider=lambda: {
            "update_available": True,
            "prepared": True,
            "current_version": "1.0.1",
            "latest_version": "1.0.9",
        },
    )
    deltas, cursor = collector.collect(engine, pulse, {}, now=now)
    kinds = {d.kind for d in deltas}
    assert kinds == {"turn_waiting_user", "scheduled_chat_failed"}
    assert "orin_update_available" not in kinds

    # Second pass with updated cursor is strictly idempotent
    deltas2, _ = collector.collect(engine, pulse, cursor, now=now + timedelta(minutes=5))
    assert deltas2 == []


def test_pulse_engine_falls_back_to_next_provider_on_reflection_error(tmp_path, monkeypatch):
    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    pulse = store.ensure_primary(FIRST_USER_ID)
    now = datetime(2026, 12, 5, 19, 0, tzinfo=UTC)

    # Seed two enabled providers
    with engine.begin() as conn:
        for prov in ("ollama", "openai"):
            conn.execute(
                insert(provider_configurations).values(
                    user_id=FIRST_USER_ID,
                    provider=prov,
                    secret_ref="",
                    enabled=True,
                    base_url="http://127.0.0.1:11434" if prov == "ollama" else None,
                    created_at=now,
                    updated_at=now,
                )
            )

    attempted_providers: list[str] = []

    def fake_resolve(eng, *, exclude_providers=(), **kwargs):
        excluded = set(exclude_providers)
        if "ollama" not in excluded:
            return AutoRouteResolution(
                provider="ollama",
                model_id="llama3.2",
                source="user",
                task_tier="pulse_reflect",
            )
        if "openai" not in excluded:
            return AutoRouteResolution(
                provider="openai",
                model_id="gpt-4o-mini",
                source="user",
                task_tier="pulse_reflect",
            )
        raise ValueError("no_provider_available")

    monkeypatch.setattr("agentos.pulse.engine.resolve_orin_auto", fake_resolve)

    eng = PulseEngine(engine, store=store, profile_files=False)

    def fake_invoke(pulse_inst, batch, prompt, *, effective_language, deep, route):
        attempted_providers.append(route.provider)
        if route.provider == "ollama":
            return ReflectionOutput(skipped_reason="reflection_error")
        return ReflectionOutput(proposals=(), tokens_used=42, input_tokens=30, output_tokens=12)

    monkeypatch.setattr(eng, "_invoke_default_reflection", fake_invoke)

    res = eng.run_cycle(FIRST_USER_ID, pulse.pulse_id, force_reflect=True, now=now)
    assert attempted_providers == ["ollama", "openai"]
    assert res.llm_called is True
    assert res.skipped_reason is None
    assert res.tokens_spent == 42


def test_scheduler_auto_bootstraps_primary_pulse_in_local_mode(tmp_path, monkeypatch):
    engine = _make_engine(tmp_path)
    state: dict[str, object] = {"future": None, "next_run_mono": 0.0}
    monkeypatch.setattr("agentos.workers.scheduler._resolve_pulse_runtime_security", lambda s: (False, None))

    with ThreadPoolExecutor(max_workers=1) as executor:
        dispatched = _maybe_run_pulse_cycles(
            engine,
            executor,
            state,
            now_mono=100.0,
        )
        assert dispatched is True
        fut = state["future"]
        assert fut is not None
        fut.result(timeout=10)

    pulses = PulseStore(engine).list_pulses(FIRST_USER_ID)
    assert len(pulses) == 1
    assert pulses[0].is_primary is True
    assert pulses[0].autonomy_level >= 1
