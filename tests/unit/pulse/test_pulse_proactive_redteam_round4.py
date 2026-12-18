"""Red Team Round 4 MINOR regression tests for Pulse Proactive Phase 1."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import logging
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError

from agentos.persistence.postgres.schema import (
    agent_memories,
    conversations,
    metadata,
)
from agentos.pulse.engine import PulseEngine, ReflectionOutput
from agentos.pulse.model_route import ProviderCircuitBreaker, PulseModelRoute
from agentos.pulse.objective_checker import (
    ObjectiveCheckEvidence,
    ObjectiveCheckExecutor,
    ObjectiveCheckResult,
)
from agentos.pulse.store import PulseStore
from agentos.pulse.task_events import (
    TASK_FINISHED_COLLECTOR_NAME,
    emit_pulse_task_finished,
    has_any_pending_pulse_task_events,
)


def _make_engine() -> Engine:
    eng = create_engine("sqlite:///:memory:", future=True)
    metadata.create_all(eng)
    return eng


def _insert_conv(
    engine: Engine,
    conv_id: str,
    user_id: str,
    *,
    provider: str = "google-antigravity",
    model_id: str = "gemini-4-hydrogen-low",
    updated_at: datetime | None = None,
) -> None:
    now = (updated_at or datetime(2026, 12, 18, 12, 0, tzinfo=UTC)).replace(tzinfo=None)
    with engine.begin() as conn:
        conn.execute(
            insert(conversations).values(
                conversation_id=conv_id,
                user_id=user_id,
                title="Pulse Primary",
                state="idle",
                provider=provider,
                model_id=model_id,
                created_at=now,
                updated_at=now,
            )
        )


def _insert_memory(
    engine: Engine,
    memory_id: str,
    fact: str,
    *,
    created_at: datetime,
    user_id: str = "carlos",
) -> None:
    db_t = created_at.replace(tzinfo=None)
    with engine.begin() as conn:
        conn.execute(
            insert(agent_memories).values(
                memory_id=memory_id,
                user_id=user_id,
                kind="goal",
                fact=fact,
                tags=["work"],
                salience=0.9,
                source_kind="user",
                trust=1,
                status="active",
                created_at=db_t,
                updated_at=db_t,
            )
        )


def _make_pulse(store: PulseStore, user_id: str, *, primary_conversation_id: str) -> Any:
    pulse = store.ensure_primary(user_id)
    return store.update_pulse(
        user_id,
        pulse.pulse_id,
        display_name="Orin",
        autonomy_level=2,
        primary_conversation_id=primary_conversation_id,
    )


def _route_stub(*a: Any, **kw: Any) -> PulseModelRoute:
    return PulseModelRoute(
        provider="google-antigravity",
        model_id="gemini-4-hydrogen-low",
        source="user",
        origin="primary_conversation",
        task_tier="pulse_reflect",
    )


def test_r4_retry_state_expires_after_two_hours() -> None:
    """Round 4 MINOR #1: retry_state older than 2h (last_busy_at or first_busy_at) is ignored and cleared."""
    eng = _make_engine()
    store = PulseStore(eng)
    _insert_conv(eng, "conv_exp", "carlos")
    pulse = _make_pulse(store, "carlos", primary_conversation_id="conv_exp")
    t0 = datetime(2026, 12, 18, 16, 0, tzinfo=UTC)

    # Case A: last_busy_at > 2h ago with pending_deltas -> expired, no reflection called, cursor zeroed
    store.set_cursor(
        "carlos",
        pulse.pulse_id,
        "reflection_retry_state",
        {
            "consecutive_busy": 2,
            "first_busy_at": (t0 - timedelta(hours=3)).isoformat(),
            "last_busy_at": (t0 - timedelta(hours=2, minutes=5)).isoformat(),
            "provider": "google-antigravity",
            "reflection_pending": True,
            "pending_deltas": [
                {
                    "collector_name": "memories",
                    "kind": "new_memory",
                    "summary": "Delta velho de 3h atrás",
                    "source_ref": "mem_old",
                    "tainted": False,
                }
            ],
            "checked_objective_ids": ["obj_old"],
        },
        last_delta_count=1,
    )

    runner_calls = [0]

    def _runner(*a: Any, **kw: Any) -> ReflectionOutput:
        runner_calls[0] += 1
        return ReflectionOutput(skipped_reason="provider_busy_or_timeout")

    breaker = ProviderCircuitBreaker()
    pulse_eng = PulseEngine(
        eng,
        store=store,
        reflection_runner=_runner,
        circuit_breaker=breaker,
        goal_miner_enabled=False,
    )
    with patch("agentos.pulse.engine.resolve_pulse_model_route", side_effect=_route_stub):
        res_a = pulse_eng.run_cycle("carlos", pulse.pulse_id, now=t0, enforce_pacing=False)

    assert res_a.skipped_reason == "no_delta"
    assert runner_calls[0] == 0
    cleared = store.get_cursor(pulse.pulse_id, "reflection_retry_state")
    assert cleared.get("consecutive_busy") == 0
    assert cleared.get("reflection_pending") is False
    assert cleared.get("pending_deltas") == []
    assert cleared.get("checked_objective_ids") == []

    # Case B: first_busy_at > 2h ago (without last_busy_at) + new delta + single busy
    # Must NOT immediately trip the 5-min breaker; starts fresh at consecutive_busy=1.
    store.set_cursor(
        "carlos",
        pulse.pulse_id,
        "reflection_retry_state",
        {
            "consecutive_busy": 2,
            "first_busy_at": (t0 - timedelta(hours=2, minutes=10)).isoformat(),
            "last_busy_at": None,
            "provider": "google-antigravity",
            "reflection_pending": True,
            "pending_deltas": [],
            "checked_objective_ids": [],
        },
        last_delta_count=0,
    )
    _insert_memory(eng, "mem_fresh", "Sinal novo recente", created_at=t0 - timedelta(minutes=1))

    with patch("agentos.pulse.engine.resolve_pulse_model_route", side_effect=_route_stub):
        res_b = pulse_eng.run_cycle("carlos", pulse.pulse_id, now=t0 + timedelta(minutes=1), enforce_pacing=False)

    assert res_b.skipped_reason == "provider_busy_or_timeout"
    assert runner_calls[0] == 1
    assert not breaker.is_open("google-antigravity", user_id="carlos")
    after_b = store.get_cursor(pulse.pulse_id, "reflection_retry_state")
    assert after_b.get("consecutive_busy") == 1
    assert after_b.get("reflection_pending") is True


def test_r4_deferred_reflection_skips_check_objective_and_reuses_cached_result() -> None:
    """Round 4 MINOR #2: Deferred reflection must NOT re-run check_objective and must reuse cached result."""
    eng = _make_engine()
    store = PulseStore(eng)
    _insert_conv(eng, "conv_chk4", "carlos")
    pulse = _make_pulse(store, "carlos", primary_conversation_id="conv_chk4")
    t0 = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    obj = store.create_objective(
        "carlos",
        pulse.pulse_id,
        title="Reduzir reclamação de acesso",
        status="active",
        cadence_minutes=60,
    )
    obj = store.update_objective("carlos", obj.objective_id, next_check_at=t0 - timedelta(minutes=5))

    check_calls: list[bool] = []
    prompts_seen: list[str] = []

    def _fake_check(
        self_checker: Any,
        uid: str,
        p: Any,
        o: Any,
        *,
        now: datetime | None = None,
        persist: bool = True,
    ) -> ObjectiveCheckResult:
        check_calls.append(bool(persist))
        return ObjectiveCheckResult(
            objective_id=o.objective_id,
            status="success",
            summary="Taxa de acesso caiu para 2.41% na última janela",
            evidence=(
                ObjectiveCheckEvidence(
                    source="internal:helpdesk",
                    kind="metric",
                    checked_at=(now or t0).isoformat(),
                    items_scanned=42,
                    highlights=("2.41% abaixo da meta de 2.56%",),
                ),
            ),
            has_material_update=True,
        )

    def _runner(p: Any, b: Any, prompt: str, **kw: Any) -> ReflectionOutput:
        prompts_seen.append(prompt)
        if len(prompts_seen) == 1:
            return ReflectionOutput(skipped_reason="provider_busy_or_timeout")
        return ReflectionOutput(proposals=(), tokens_used=12)

    pulse_eng = PulseEngine(eng, store=store, reflection_runner=_runner, goal_miner_enabled=False)

    with (
        patch.object(ObjectiveCheckExecutor, "check_objective", autospec=True, side_effect=_fake_check),
        patch("agentos.pulse.engine.resolve_pulse_model_route", side_effect=_route_stub),
    ):
        res1 = pulse_eng.run_cycle("carlos", pulse.pulse_id, now=t0, enforce_pacing=False)
        assert res1.skipped_reason == "provider_busy_or_timeout"
        retry1 = store.get_cursor(pulse.pulse_id, "reflection_retry_state")
        assert obj.objective_id in (retry1.get("checked_objective_ids") or [])
        assert obj.objective_id in (retry1.get("checked_objective_results") or {})

        res2 = pulse_eng.run_cycle("carlos", pulse.pulse_id, now=t0 + timedelta(minutes=3), enforce_pacing=False)
        assert res2.skipped_reason is None
        retry2 = store.get_cursor(pulse.pulse_id, "reflection_retry_state")
        assert retry2.get("checked_objective_ids") == []
        assert retry2.get("checked_objective_results") == {}

    # check_objective executed ONLY in cycle 1, never re-executed in cycle 2
    assert check_calls == [True]
    # Both prompts received the cached check summary
    assert len(prompts_seen) == 2
    assert "Taxa de acesso caiu para 2.41%" in prompts_seen[0]
    assert "Taxa de acesso caiu para 2.41%" in prompts_seen[1]


def test_r4_non_pulse_error_in_delivery_breaks_poison_loop_after_three_failures(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Round 4 MINOR #3: Non-PulseError in delivery counts per-group failures and commits deferred cursors on 3rd failure."""
    eng = _make_engine()
    store = PulseStore(eng)
    _insert_conv(eng, "conv_poison", "carlos")
    pulse = _make_pulse(store, "carlos", primary_conversation_id="conv_poison")
    t0 = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)

    emit_pulse_task_finished(
        eng,
        user_id="carlos",
        source="scheduled_chat",
        title="Relatório crítico",
        status="failed",
        schedule_id="sched_poison",
        conversation_id="conv_poison",
        error="HTTP 500",
        auto_paused=True,
        now=t0,
    )
    assert has_any_pending_pulse_task_events(eng, now=t0) is True

    pulse_eng = PulseEngine(
        eng,
        store=store,
        reflection_runner=lambda *a, **kw: ReflectionOutput(),
        goal_miner_enabled=False,
    )

    boom = OperationalError("INSERT INTO pulse_initiatives ...", {}, Exception("simulated disk I/O error"))

    with (
        caplog.at_level(logging.ERROR, logger="agentos.pulse.engine"),
        patch.object(store, "create_initiative", side_effect=boom),
    ):
        # Attempt 1: fails, cursor stays uncommitted, failure count = 1
        with pytest.raises(OperationalError):
            pulse_eng.run_cycle("carlos", pulse.pulse_id, now=t0, enforce_pacing=False)
        assert store.get_cursor(pulse.pulse_id, TASK_FINISHED_COLLECTOR_NAME) == {}
        fstate1 = store.get_cursor(pulse.pulse_id, "delivery_failure_state")
        assert list((fstate1.get("consecutive_failures") or {}).values()) == [1]
        assert has_any_pending_pulse_task_events(eng, now=t0 + timedelta(seconds=3)) is True

        # Attempt 2: fails, cursor still uncommitted, failure count = 2
        with pytest.raises(OperationalError):
            pulse_eng.run_cycle("carlos", pulse.pulse_id, now=t0 + timedelta(seconds=3), enforce_pacing=False)
        assert store.get_cursor(pulse.pulse_id, TASK_FINISHED_COLLECTOR_NAME) == {}
        fstate2 = store.get_cursor(pulse.pulse_id, "delivery_failure_state")
        assert list((fstate2.get("consecutive_failures") or {}).values()) == [2]
        assert has_any_pending_pulse_task_events(eng, now=t0 + timedelta(seconds=6)) is True

        # Attempt 3: hits threshold -> logs ERROR, commits deferred cursors to break 3s poison loop
        with pytest.raises(OperationalError):
            pulse_eng.run_cycle("carlos", pulse.pulse_id, now=t0 + timedelta(seconds=6), enforce_pacing=False)

    committed_cursor = store.get_cursor(pulse.pulse_id, TASK_FINISHED_COLLECTOR_NAME)
    assert int(committed_cursor.get("last_event_id") or 0) > 0
    fstate3 = store.get_cursor(pulse.pulse_id, "delivery_failure_state")
    assert (fstate3.get("consecutive_failures") or {}) == {}
    assert any("poison wake loop" in rec.getMessage() for rec in caplog.records)
    # 3s wake poller must now see NO pending events (loop broken)
    assert has_any_pending_pulse_task_events(eng, now=t0 + timedelta(seconds=9)) is False


def test_r4_transient_delivery_error_resets_counter_on_success() -> None:
    """Round 4 MINOR #3: Succeeding after <3 delivery errors clears the consecutive failure counter."""
    eng = _make_engine()
    store = PulseStore(eng)
    _insert_conv(eng, "conv_rec", "carlos")
    pulse = _make_pulse(store, "carlos", primary_conversation_id="conv_rec")
    t0 = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)

    emit_pulse_task_finished(
        eng,
        user_id="carlos",
        source="scheduled_chat",
        title="Agenda recuperável",
        status="failed",
        schedule_id="sched_rec",
        conversation_id="conv_rec",
        error="HTTP 503",
        auto_paused=True,
        now=t0,
    )

    pulse_eng = PulseEngine(
        eng,
        store=store,
        reflection_runner=lambda *a, **kw: ReflectionOutput(),
        goal_miner_enabled=False,
    )

    boom = OperationalError("INSERT ...", {}, Exception("transient error"))
    with patch.object(store, "create_initiative", side_effect=boom):
        with pytest.raises(OperationalError):
            pulse_eng.run_cycle("carlos", pulse.pulse_id, now=t0, enforce_pacing=False)
        with pytest.raises(OperationalError):
            pulse_eng.run_cycle("carlos", pulse.pulse_id, now=t0 + timedelta(seconds=3), enforce_pacing=False)

    fstate_before = store.get_cursor(pulse.pulse_id, "delivery_failure_state")
    assert list((fstate_before.get("consecutive_failures") or {}).values()) == [2]

    # Third attempt succeeds cleanly -> delivers initiative, commits cursor, clears counter
    res = pulse_eng.run_cycle("carlos", pulse.pulse_id, now=t0 + timedelta(seconds=6), enforce_pacing=False)
    assert res.skipped_reason is None
    assert len(res.initiatives_created) == 1
    assert int(store.get_cursor(pulse.pulse_id, TASK_FINISHED_COLLECTOR_NAME).get("last_event_id") or 0) > 0
    fstate_after = store.get_cursor(pulse.pulse_id, "delivery_failure_state")
    assert (fstate_after.get("consecutive_failures") or {}) == {}
