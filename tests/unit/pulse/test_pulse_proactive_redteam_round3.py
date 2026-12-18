"""Red Team Round 3 regression tests for Pulse Proactive Phase 1."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

from sqlalchemy import create_engine, insert, select
from sqlalchemy.engine import Engine

from agentos.persistence.postgres.schema import (
    agent_memories,
    conversation_messages,
    conversations,
    metadata,
    pulse_instances,
)
from agentos.pulse.engine import PulseEngine, ReflectionOutput
from agentos.pulse.goal_miner import GoalMiner
from agentos.pulse.model_route import ProviderCircuitBreaker, PulseModelRoute
from agentos.pulse.models import ReflectionProposal
from agentos.pulse.objective_checker import ObjectiveCheckExecutor, ObjectiveCheckResult
from agentos.pulse.store import PulseStore
from agentos.pulse.task_events import (
    TASK_FINISHED_COLLECTOR_NAME,
    _cursor_and_events_ready,
    emit_pulse_task_finished,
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


def _insert_user_message(
    engine: Engine,
    conv_id: str,
    msg_id: str,
    content: str,
    *,
    created_at: datetime,
    user_id: str = "carlos",
    sequence: int = 1,
) -> None:
    with engine.begin() as conn:
        conn.execute(
            insert(conversation_messages).values(
                message_id=msg_id,
                conversation_id=conv_id,
                user_id=user_id,
                sequence=sequence,
                role="user",
                status="completed",
                content=content,
                created_at=created_at.replace(tzinfo=None),
                updated_at=created_at.replace(tzinfo=None),
            )
        )


def _make_pulse(
    store: PulseStore,
    user_id: str,
    *,
    primary_conversation_id: str,
    autonomy_level: int = 2,
) -> Any:
    pulse = store.ensure_primary(user_id)
    return store.update_pulse(
        user_id,
        pulse.pulse_id,
        display_name="Orin",
        autonomy_level=autonomy_level,
        primary_conversation_id=primary_conversation_id,
    )


def test_major1_lease_renewal_advances_deadline_with_monotonic_clock() -> None:
    """MAJOR-1: Renewing the cycle lease must extend cycle_lease_until using real elapsed monotonic time."""
    eng = _make_engine()
    store = PulseStore(eng)
    _insert_conv(eng, "conv_m1", "carlos")
    pulse = _make_pulse(store, "carlos", primary_conversation_id="conv_m1")
    t0 = datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC)
    _insert_memory(eng, "mem_m1", "Preciso acompanhar as entregas Q4", created_at=t0)
    obj = store.create_objective("carlos", pulse.pulse_id, title="Entregas Q4", status="active")

    fake_mono = [1000.0]
    observed_lease_until: list[datetime] = []

    def _read_lease_until() -> datetime:
        with eng.connect() as conn:
            val = conn.execute(
                select(pulse_instances.c.cycle_lease_until).where(pulse_instances.c.pulse_id == pulse.pulse_id)
            ).scalar_one()
        assert val is not None
        return val.replace(tzinfo=UTC) if val.tzinfo is None else val.astimezone(UTC)

    def _runner(*args: Any, **kwargs: Any) -> ReflectionOutput:
        # Lease was renewed right before reflection at mono=1050.0 -> t0 + 50s + 180s
        observed_lease_until.append(_read_lease_until())
        # Simulate slow LLM reflection taking 70s before Stage 5 delivery renewal
        fake_mono[0] = 1120.0
        return ReflectionOutput(
            proposals=(
                ReflectionProposal(
                    kind="suggestion",
                    title="Lembrete Q4",
                    summary_markdown="Acompanhamento de entregas Q4.",
                    why_now="Prazo próximo",
                    dedupe_key="m1_lease_test",
                    urgency="immediate",
                    objective_id=obj.objective_id,
                    anchor={"kind": "objective", "id": obj.objective_id, "label": obj.title},
                ),
            ),
            tokens_used=50,
        )

    orig_renew = store.renew_cycle_lease

    def _spy_renew(pid: str, owner: str, *, ttl_seconds: int = 180, now: datetime | None = None) -> bool:
        ok = orig_renew(pid, owner, ttl_seconds=ttl_seconds, now=now)
        if len(observed_lease_until) >= 1:
            observed_lease_until.append(_read_lease_until())
        return ok

    def _resolve_and_tick(*a: Any, **kw: Any) -> PulseModelRoute:
        # Simulate 50s elapsed during Stage 1 / context gathering before reflection renewal
        fake_mono[0] = 1050.0
        return PulseModelRoute(
            provider="google-antigravity",
            model_id="gemini-4-hydrogen-low",
            source="user",
            origin="primary_conversation",
            task_tier="pulse_reflect",
        )

    pulse_eng = PulseEngine(eng, store=store, reflection_runner=_runner, goal_miner_enabled=False)

    with (
        patch("agentos.pulse.engine.time.monotonic", side_effect=lambda: fake_mono[0]),
        patch.object(store, "renew_cycle_lease", side_effect=_spy_renew),
        patch("agentos.pulse.engine.resolve_pulse_model_route", side_effect=_resolve_and_tick),
    ):
        res = pulse_eng.run_cycle("carlos", pulse.pulse_id, now=t0, enforce_pacing=False)

    assert res.skipped_reason is None
    assert len(observed_lease_until) >= 2
    # First renewal before reflection advanced deadline past initial t0+180s to t0+230s
    assert observed_lease_until[0] == t0 + timedelta(seconds=230)
    # Second renewal before delivery advanced deadline further to t0+300s
    assert observed_lease_until[1] == t0 + timedelta(seconds=300)
    assert observed_lease_until[1] > observed_lease_until[0]


def test_major2_post_collection_lease_lost_preserves_task_finished_and_system_events() -> None:
    """MAJOR-2: Aborting mid-cycle (e.g. lease_lost) must NOT lose task_finished or system_events cursors."""
    eng = _make_engine()
    store = PulseStore(eng)
    _insert_conv(eng, "conv_m2", "carlos")
    pulse = _make_pulse(store, "carlos", primary_conversation_id="conv_m2")
    t0 = datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC)

    # Emit an urgent auto-paused task_finished event (flushes immediately)
    emit_pulse_task_finished(
        eng,
        user_id="carlos",
        source="scheduled_chat",
        title="Relatório diário",
        status="failed",
        schedule_id="sched_m2",
        conversation_id="conv_m2",
        error="HTTP 502",
        auto_paused=True,
        now=t0,
    )

    update_payload = {"update_available": True, "current_version": "1.4.5", "latest_version": "1.5.0"}

    pulse_eng = PulseEngine(
        eng,
        store=store,
        reflection_runner=lambda *a, **kw: ReflectionOutput(),
        update_status_provider=lambda: update_payload,
        goal_miner_enabled=False,
    )

    # Cycle 1: lose lease right before Stage 5 delivery (after collect_all_deltas already ran)
    with patch.object(store, "renew_cycle_lease", return_value=False):
        res1 = pulse_eng.run_cycle("carlos", pulse.pulse_id, now=t0, enforce_pacing=False)

    assert res1.skipped_reason == "lease_lost"
    # Cursors for task_finished and system_events MUST NOT have been committed yet!
    assert store.get_cursor(pulse.pulse_id, TASK_FINISHED_COLLECTOR_NAME) == {}
    assert store.get_cursor(pulse.pulse_id, "system_events") == {}
    with eng.connect() as conn:
        msgs_after_abort = conn.execute(
            select(conversation_messages).where(conversation_messages.c.conversation_id == "conv_m2")
        ).all()
    assert len(msgs_after_abort) == 0

    # Cycle 2: healthy lease -> BOTH task_finished report and system_events update are delivered
    res2 = pulse_eng.run_cycle("carlos", pulse.pulse_id, now=t0 + timedelta(seconds=10), enforce_pacing=False)
    assert res2.skipped_reason is None
    assert len(res2.initiatives_created) >= 2
    assert store.get_cursor(pulse.pulse_id, TASK_FINISHED_COLLECTOR_NAME).get("last_event_id", 0) > 0
    assert (store.get_cursor(pulse.pulse_id, "system_events").get("notified_updates") or {}).get("orin") == "1.5.0"

    # Cycle 3: cursors now committed -> nothing duplicated
    res3 = pulse_eng.run_cycle("carlos", pulse.pulse_id, now=t0 + timedelta(seconds=20), enforce_pacing=False)
    assert res3.skipped_reason == "no_delta"
    assert len(res3.initiatives_created) == 0


def test_major3_user_archived_goal_never_reactivates_and_paused_retired_restores_paused(tmp_path: Path) -> None:
    """MAJOR-3: User-archived goals stay archived; goal_miner-retired paused goals restore as paused."""
    eng = _make_engine()
    store = PulseStore(eng)
    _insert_conv(eng, "conv_m3", "carlos")
    pulse = _make_pulse(store, "carlos", primary_conversation_id="conv_m3")
    home_dir = tmp_path / "home"
    orin_dir = home_dir / ".orin"
    orin_dir.mkdir(parents=True)
    orin_md = orin_dir / "ORIN.md"

    line_keep = "1. Chargeback: reduzir em 30% ate dez/2026"
    line_user_arch = "2. Reembolso: reduzir em 25% ate dez/2026"
    line_paused = "3. Cancelamento: reduzir em 20% ate dez/2026"
    orin_md.write_text(f"# Metas\n{line_keep}\n{line_user_arch}\n{line_paused}\n", encoding="utf-8")

    def _extractor(_pulse: Any, *, user_prompt: str = "", **kwargs: Any) -> str:
        goals: list[dict[str, Any]] = []
        if "Chargeback" in user_prompt:
            goals.append(
                {
                    "title": "Chargeback -30%",
                    "metric": "chargeback",
                    "target": "-30%",
                    "due_date": "2026-12-31",
                    "evidence_quote": "Chargeback: reduzir em 30% ate dez/2026",
                }
            )
        if "Reembolso" in user_prompt:
            goals.append(
                {
                    "title": "Reembolso -25%",
                    "metric": "reembolso",
                    "target": "-25%",
                    "due_date": "2026-12-31",
                    "evidence_quote": "Reembolso: reduzir em 25% ate dez/2026",
                }
            )
        if "Cancelamento" in user_prompt:
            goals.append(
                {
                    "title": "Cancelamento -20%",
                    "metric": "cancelamento",
                    "target": "-20%",
                    "due_date": "2026-12-31",
                    "evidence_quote": "Cancelamento: reduzir em 20% ate dez/2026",
                }
            )
        return json.dumps({"goals": goals})

    t0 = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    miner = GoalMiner(eng, store, extractor_runner=_extractor, include_global_files=True)

    with (
        patch("agentos.pulse.goal_miner.orin_user_dir", return_value=orin_dir),
        patch("agentos.pulse.goal_miner.claude_user_dir", return_value=home_dir / ".claude"),
        patch("agentos.pulse.goal_miner.Path.home", return_value=home_dir),
    ):
        r1 = miner.mine_all(pulse, now=t0, deliver_messages=False)
        assert len(r1.activated_objectives) == 3

        objs_by_title = {o.title: o for o in store.list_objectives("carlos", pulse_id=pulse.pulse_id)}
        obj_user_arch = objs_by_title["Reembolso -25%"]
        obj_paused = objs_by_title["Cancelamento -20%"]

        # User manually archives "Reembolso -25%" and pauses "Cancelamento -20%"
        store.update_objective("carlos", obj_user_arch.objective_id, status="archived")
        store.update_objective("carlos", obj_paused.objective_id, status="paused")

        # Edit file: keep Chargeback & Reembolso, REMOVE Cancelamento -> Cancelamento retired by goal_miner
        orin_md.write_text(f"# Metas v2\n{line_keep}\n{line_user_arch}\n", encoding="utf-8")
        r2 = miner.mine_all(pulse, now=t0 + timedelta(minutes=5), deliver_messages=False)

        # User-archived goal MUST NOT be reactivated even though the file changed and still contains it!
        refreshed_user_arch = store.get_objective("carlos", obj_user_arch.objective_id)
        assert refreshed_user_arch.status == "archived"
        assert all(o.objective_id != obj_user_arch.objective_id for o in r2.activated_objectives)

        # Paused goal was retired by goal_miner with previous_status="paused"
        refreshed_paused = store.get_objective("carlos", obj_paused.objective_id)
        assert refreshed_paused.status == "archived"
        assert refreshed_paused.tracking_config.get("retired_by") == "goal_miner"
        assert refreshed_paused.tracking_config.get("previous_status") == "paused"

        # Restore Cancelamento line in file -> MUST come back as PAUSED (not active!) and clear retired_by
        orin_md.write_text(f"# Metas v3\n{line_keep}\n{line_user_arch}\n{line_paused}\n", encoding="utf-8")
        r3 = miner.mine_all(pulse, now=t0 + timedelta(minutes=10), deliver_messages=False)

        restored_paused = store.get_objective("carlos", obj_paused.objective_id)
        assert restored_paused.status == "paused"
        assert "retired_by" not in restored_paused.tracking_config
        assert "previous_status" not in restored_paused.tracking_config
        assert all(o.objective_id != obj_paused.objective_id for o in r3.activated_objectives)
        assert store.get_objective("carlos", obj_user_arch.objective_id).status == "archived"

        # Now user manually archives Cancelamento -> file changes again -> stays archived forever
        store.update_objective("carlos", obj_paused.objective_id, status="archived")
        orin_md.write_text(f"# Metas v4\n{line_keep}\n{line_user_arch}\n{line_paused}\n", encoding="utf-8")
        miner.mine_all(pulse, now=t0 + timedelta(minutes=15), deliver_messages=False)
        assert store.get_objective("carlos", obj_paused.objective_id).status == "archived"


def test_minor_breaker_without_fallback_candidate_preserves_cursors_and_retry_state() -> None:
    """MINOR: When 3rd busy deferral trips 5m breaker and NO fallback provider exists, deltas & retry_state are preserved."""
    eng = _make_engine()
    store = PulseStore(eng)
    _insert_conv(eng, "conv_brk", "carlos", provider="only-cli", model_id="m1")
    _insert_conv(eng, "conv_brk_work", "carlos", provider="only-cli", model_id="m1")
    pulse = _make_pulse(store, "carlos", primary_conversation_id="conv_brk")
    t0 = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)

    # Seed previous state with 2 consecutive busy deferrals
    store.set_cursor(
        "carlos",
        pulse.pulse_id,
        "reflection_retry_state",
        {
            "consecutive_busy": 2,
            "first_busy_at": (t0 - timedelta(minutes=10)).isoformat(),
            "last_busy_at": (t0 - timedelta(minutes=5)).isoformat(),
            "provider": "only-cli",
            "reflection_pending": True,
            "pending_deltas": [],
        },
        last_delta_count=0,
    )
    # New user memory arrives in this 3rd cycle
    _insert_memory(eng, "mem_new_3", "Novo sinal importante no ciclo 3", created_at=t0)

    breaker = ProviderCircuitBreaker()
    miner_calls = 0

    def _route_resolver(
        engine: Any,
        uid: str,
        p: Any,
        *,
        exclude_providers: Any = (),
        circuit_breaker: Any = None,
        **kw: Any,
    ) -> PulseModelRoute:
        excluded = {str(x).lower() for x in (exclude_providers or ())}
        if "only-cli" in excluded or (circuit_breaker and circuit_breaker.is_open("only-cli", user_id=uid)):
            raise ValueError("no_provider_available")
        return PulseModelRoute(
            provider="only-cli",
            model_id="m1",
            source="user",
            origin="primary_conversation",
            task_tier="pulse_reflect",
        )

    def _goal_ext(*a: Any, **kw: Any) -> tuple[str, int]:
        nonlocal miner_calls
        miner_calls += 1
        return '{"goals": []}', 0

    pulse_eng = PulseEngine(
        eng,
        store=store,
        reflection_runner=lambda *a, **kw: ReflectionOutput(skipped_reason="provider_busy_or_timeout"),
        goal_extractor_runner=_goal_ext,
        circuit_breaker=breaker,
        goal_miner_enabled=True,
    )

    with patch("agentos.pulse.engine.resolve_pulse_model_route", side_effect=_route_resolver):
        res = pulse_eng.run_cycle("carlos", pulse.pulse_id, now=t0, enforce_pacing=False)

    assert res.skipped_reason == "provider_busy_or_timeout"
    assert breaker.is_open("only-cli", user_id="carlos")
    # Memories cursor MUST be restored to previous empty cursor so mem_new_3 is not lost
    assert store.get_cursor(pulse.pulse_id, "memories") == {}
    # retry_state MUST be updated with consecutive_busy=3 and pending_deltas containing mem_new_3
    retry = store.get_cursor(pulse.pulse_id, "reflection_retry_state")
    assert retry.get("reflection_pending") is True
    assert retry.get("consecutive_busy") == 3
    assert any("Novo sinal importante" in str(d.get("summary") or "") for d in (retry.get("pending_deltas") or []))
    # GoalMiner was skipped because reflection was busy
    assert miner_calls == 0


def test_minor_deferred_reflection_does_not_repeat_persisted_objective_check() -> None:
    """MINOR: Stage 1b must not repeat check_objective(persist=True) on deferred reflection retries."""
    eng = _make_engine()
    store = PulseStore(eng)
    _insert_conv(eng, "conv_chk", "carlos")
    pulse = _make_pulse(store, "carlos", primary_conversation_id="conv_chk")
    t0 = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    obj = store.create_objective(
        "carlos",
        pulse.pulse_id,
        title="Monitorar API",
        status="active",
        cadence_minutes=60,
    )
    obj = store.update_objective("carlos", obj.objective_id, next_check_at=t0 - timedelta(minutes=5))

    persist_flags: list[bool] = []
    call_count = [0]

    def _fake_check(
        self_checker: Any,
        uid: str,
        p: Any,
        o: Any,
        *,
        now: datetime | None = None,
        persist: bool = True,
    ) -> ObjectiveCheckResult:
        persist_flags.append(bool(persist))
        # Simulate a check (e.g. needs_execution/unverified) that leaves next_check_at still due
        return ObjectiveCheckResult(
            objective_id=o.objective_id,
            status="no_signal",
            summary="Sem novos sinais",
        )

    def _runner(*a: Any, **kw: Any) -> ReflectionOutput:
        call_count[0] += 1
        if call_count[0] == 1:
            return ReflectionOutput(skipped_reason="provider_busy_or_timeout")
        return ReflectionOutput(proposals=(), tokens_used=10)

    pulse_eng = PulseEngine(eng, store=store, reflection_runner=_runner, goal_miner_enabled=False)

    with (
        patch.object(ObjectiveCheckExecutor, "check_objective", autospec=True, side_effect=_fake_check),
        patch(
            "agentos.pulse.engine.resolve_pulse_model_route",
            return_value=PulseModelRoute(
                provider="google-antigravity",
                model_id="gemini-4-hydrogen-low",
                source="user",
                origin="primary_conversation",
                task_tier="pulse_reflect",
            ),
        ),
    ):
        res1 = pulse_eng.run_cycle("carlos", pulse.pulse_id, now=t0, enforce_pacing=False)
        assert res1.skipped_reason == "provider_busy_or_timeout"
        retry1 = store.get_cursor(pulse.pulse_id, "reflection_retry_state")
        assert obj.objective_id in (retry1.get("checked_objective_ids") or [])

        res2 = pulse_eng.run_cycle("carlos", pulse.pulse_id, now=t0 + timedelta(minutes=2), enforce_pacing=False)
        assert res2.skipped_reason is None
        retry2 = store.get_cursor(pulse.pulse_id, "reflection_retry_state")
        assert retry2.get("checked_objective_ids") == []

    # Cycle 1 persisted once; Cycle 2 skipped check_objective entirely (reusing cached result)
    assert persist_flags == [True]


def test_minor_cursor_and_events_ready_ignores_suppressed_failures_while_window_pending() -> None:
    """MINOR: _cursor_and_events_ready must not wake every 3s for suppressed_failures_count while a window is pending."""
    t0 = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    cursor_with_pending = {
        "suppressed_failures_count": 3,
        "delivered_timestamps_24h": [],
        "pending_window_events": [
            {
                "source": "scheduled_chat",
                "title": "Agenda normal",
                "status": "completed",
                "auto_paused": False,
                "consecutive_failures": 0,
            }
        ],
        "window_flush_at": (t0 + timedelta(minutes=5)).isoformat(),
    }
    # Pending window still open -> MUST NOT wake early just for suppressed_failures_count
    assert _cursor_and_events_ready(cursor_with_pending, [], quiet_hours=None, utc_now=t0) is False

    # Once the pending window closes -> ready to flush (attaching suppressed failures)
    assert (
        _cursor_and_events_ready(
            cursor_with_pending,
            [],
            quiet_hours=None,
            utc_now=t0 + timedelta(minutes=5),
        )
        is True
    )

    # When there is NO pending window -> suppressed_failures_count alone DOES wake to flush summary
    cursor_no_pending = {
        "suppressed_failures_count": 3,
        "delivered_timestamps_24h": [],
        "pending_window_events": [],
    }
    assert _cursor_and_events_ready(cursor_no_pending, [], quiet_hours=None, utc_now=t0) is True
