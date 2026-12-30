"""Tests for Pulse detection and deterministic urgent alerts on paused/reconciliation-required tabs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from typing import Any

from sqlalchemy import create_engine, insert, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool

from agentos.persistence.postgres.schema import (
    conversation_dispatches,
    conversation_events,
    conversation_messages,
    conversation_turn_steps,
    conversation_turns,
    conversations,
    metadata,
    projects,
    pulse_instances,
    users,
    workspace_roots,
)
from agentos.pulse.collectors import build_recent_context_snapshot
from agentos.pulse.engine import PulseEngine, ReflectionOutput
from agentos.pulse.pending_reconciler import reconcile_pending_initiatives
from agentos.pulse.store import PulseStore
from agentos.pulse.task_events import (
    TaskFinishedCollector,
    build_task_finished_proposals,
    find_stalled_paused_turns,
    has_any_pending_pulse_task_events,
    has_pending_task_finished_events,
)


def _make_engine() -> Engine:
    eng = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    metadata.create_all(eng)
    return eng


def _ensure_user(engine: Engine, user_id: str, now: datetime) -> None:
    ts = now.replace(tzinfo=None)
    with engine.begin() as conn:
        exists = conn.execute(select(users.c.user_id).where(users.c.user_id == user_id)).first()
        if exists is None:
            conn.execute(
                insert(users).values(
                    user_id=user_id,
                    username=user_id,
                    display_name=user_id,
                    password_hash="x",
                    role="admin",
                    active=True,
                    created_at=ts,
                    updated_at=ts,
                    password_changed_at=ts,
                )
            )


def _ensure_project(engine: Engine, user_id: str, project_id: str, now: datetime) -> None:
    ts = now.replace(tzinfo=None)
    ws_id = f"ws_{project_id}"
    with engine.begin() as conn:
        if conn.execute(select(workspace_roots.c.workspace_id).where(workspace_roots.c.workspace_id == ws_id)).first() is None:
            conn.execute(
                insert(workspace_roots).values(
                    workspace_id=ws_id,
                    user_id=user_id,
                    root_path=f"/tmp/{project_id}",
                    created_at=ts,
                    updated_at=ts,
                )
            )
        if conn.execute(select(projects.c.project_id).where(projects.c.project_id == project_id)).first() is None:
            conn.execute(
                insert(projects).values(
                    project_id=project_id,
                    user_id=user_id,
                    workspace_id=ws_id,
                    name=f"Projeto {project_id}",
                    created_at=ts,
                    updated_at=ts,
                )
            )


def _seed_turn(
    engine: Engine,
    *,
    user_id: str,
    conversation_id: str,
    turn_id: str,
    title: str = "Deploy produção",
    state: str = "paused",
    conv_state: str = "paused",
    mode: str = "code",
    initiator_kind: str = "person",
    project_id: str | None = None,
    scheduled_by_schedule_id: str | None = None,
    updated_at: datetime,
    dispatch_state: str | None = "paused",
    dispatch_error: str | None = "PROVIDER_STREAM_INTERRUPTED",
    reconcile_code: str | None = "PROVIDER_STREAM_INTERRUPTED",
    reconcile_message: str | None = None,
    emit_reconcile_event: bool = True,
) -> str:
    """Insert a conversation + turn (+ optional dispatch and turn.reconciliation_required event)."""
    _ensure_user(engine, user_id, updated_at)
    if project_id:
        _ensure_project(engine, user_id, project_id, updated_at)
    ts = updated_at.replace(tzinfo=None)
    asst_msg_id = f"msg_asst_{turn_id}"
    user_msg_id = f"msg_user_{turn_id}"
    with engine.begin() as conn:
        if (
            conn.execute(
                select(conversations.c.conversation_id).where(
                    conversations.c.conversation_id == conversation_id
                )
            ).first()
            is None
        ):
            conn.execute(
                insert(conversations).values(
                    conversation_id=conversation_id,
                    user_id=user_id,
                    title=title,
                    provider="google-antigravity",
                    model_id="gemini-4-neon-xhigh",
                    state=conv_state,
                    mode=mode,
                    project_id=project_id,
                    created_at=ts,
                    updated_at=ts,
                )
            )
        conn.execute(
            insert(conversation_turns).values(
                turn_id=turn_id,
                conversation_id=conversation_id,
                user_id=user_id,
                execution_id=f"exe_{turn_id}",
                user_message_id=user_msg_id,
                assistant_message_id=asst_msg_id,
                provider="google-antigravity",
                model_id="gemini-4-neon-xhigh",
                state=state,
                idempotency_key=f"idem_{turn_id}",
                scheduled_by_schedule_id=scheduled_by_schedule_id,
                initiator_kind=initiator_kind,
                created_at=ts,
                updated_at=ts,
            )
        )
        if dispatch_state is not None:
            conn.execute(
                insert(conversation_dispatches).values(
                    turn_id=turn_id,
                    state=dispatch_state,
                    attempts=1,
                    last_error=dispatch_error,
                    queued_at=ts,
                    updated_at=ts,
                )
            )
        if emit_reconcile_event:
            payload: dict[str, Any] = {"state": "paused", "resumable": True}
            if reconcile_code:
                payload["code"] = reconcile_code
            if reconcile_message:
                payload["message"] = reconcile_message
            conn.execute(
                insert(conversation_events).values(
                    conversation_id=conversation_id,
                    user_id=user_id,
                    event_type="turn.reconciliation_required",
                    message_id=asst_msg_id,
                    payload=payload,
                    created_at=ts,
                )
            )
    return asst_msg_id


def _seed_pulse_chat(engine: Engine, store: PulseStore, user_id: str, now: datetime) -> Any:
    _ensure_user(engine, user_id, now)
    pulse = store.ensure_primary(user_id)
    conv_id = f"pulse_chat_{pulse.pulse_id}"
    ts = now.replace(tzinfo=None)
    with engine.begin() as conn:
        conn.execute(
            insert(conversations).values(
                conversation_id=conv_id,
                user_id=user_id,
                title="Pulse",
                provider="google-antigravity",
                model_id="gemini-4-neon-xhigh",
                state="idle",
                mode="pulse",
                created_at=ts,
                updated_at=ts,
            )
        )
    return store.update_pulse(
        user_id,
        pulse.pulse_id,
        primary_conversation_id=conv_id,
        quiet_hours={"enabled": False},
        response_language="pt-BR",
        autonomy_level=2,
    )


def _pulse_messages(engine: Engine, conversation_id: str) -> list[str]:
    with engine.connect() as conn:
        rows = (
            conn.execute(
                select(conversation_messages.c.content)
                .where(
                    conversation_messages.c.conversation_id == conversation_id,
                    conversation_messages.c.role == "assistant",
                )
                .order_by(conversation_messages.c.sequence.asc())
            )
            .scalars()
            .all()
        )
    return [str(r) for r in rows]


def test_detects_paused_and_reconciliation_required_turns_and_delivers_urgent_zero_llm_notice() -> None:
    """Detects 2m..24h paused/reconciliation_required person turns, wakes Pulse early, delivers PT-BR notice with zero LLM calls, and dedupes by turn_id."""
    engine = _make_engine()
    store = PulseStore(engine)
    now = datetime(2026, 12, 23, 14, 0, tzinfo=UTC)
    pulse = _seed_pulse_chat(engine, store, "ana", now)
    # Last observed 1 minute ago -> long 15m cycle is NOT due yet.
    with engine.begin() as conn:
        conn.execute(
            update(pulse_instances)
            .where(pulse_instances.c.pulse_id == pulse.pulse_id)
            .values(last_observed_at=(now - timedelta(minutes=1)).replace(tzinfo=None))
        )

    # Too recent (< 2 min): must NOT trigger yet.
    _seed_turn(
        engine,
        user_id="ana",
        conversation_id="conv_fresh",
        turn_id="turn_fresh",
        title="Aba Recente",
        state="paused",
        updated_at=now - timedelta(seconds=90),
    )
    # Too old (> 24h): must NOT trigger.
    _seed_turn(
        engine,
        user_id="ana",
        conversation_id="conv_ancient",
        turn_id="turn_ancient",
        title="Aba Antiga",
        state="paused",
        updated_at=now - timedelta(hours=25),
    )
    assert has_any_pending_pulse_task_events(engine, now=now) is False
    assert has_pending_task_finished_events(engine, store, pulse.pulse_id, "ana", now=now) is False

    # Eligible paused turn (3 min ago) and reconciliation_required turn (5 min ago).
    _seed_turn(
        engine,
        user_id="ana",
        conversation_id="conv_deploy",
        turn_id="turn_deploy_1",
        title="Migração API",
        state="paused",
        updated_at=now - timedelta(minutes=3),
        reconcile_code="PROVIDER_STREAM_INTERRUPTED",
    )
    _seed_turn(
        engine,
        user_id="ana",
        conversation_id="conv_reconcile",
        turn_id="turn_reconcile_1",
        title="Envio de Relatório",
        state="reconciliation_required",
        updated_at=now - timedelta(minutes=5),
        dispatch_state="paused",
        dispatch_error="EFFECT_RECONCILIATION_REQUIRED",
        reconcile_code="EFFECT_RECONCILIATION_REQUIRED",
    )

    assert has_any_pending_pulse_task_events(engine, now=now) is True
    assert has_pending_task_finished_events(engine, store, pulse.pulse_id, "ana", now=now) is True

    llm_calls = 0

    def _forbid_llm(*_args: Any, **_kwargs: Any) -> ReflectionOutput:
        nonlocal llm_calls
        llm_calls += 1
        raise AssertionError("Paused-turn alert must NOT call LLM")

    pulse_eng = PulseEngine(
        engine,
        store=store,
        reflection_runner=_forbid_llm,
        goal_miner_enabled=False,
    )
    results = pulse_eng.run_due_pulses(now=now)
    assert len(results) == 1
    assert llm_calls == 0

    msgs = _pulse_messages(engine, pulse.primary_conversation_id)
    assert len(msgs) == 2
    combined = "\n".join(msgs)
    assert "Migração API" in combined
    assert "Envio de Relatório" in combined
    assert "Retomar" in combined
    assert "conexão com o modelo caiu" in combined
    assert "ação externa ficou pendente" in combined
    assert "/chats/conv_deploy" in combined
    assert "/chats/conv_reconcile" in combined

    # Dedupe by turn_id: 10s later (turn_fresh is still 100s < 2m), nothing wakes or duplicates.
    soon = now + timedelta(seconds=10)
    assert has_any_pending_pulse_task_events(engine, now=soon) is False
    assert has_pending_task_finished_events(engine, store, pulse.pulse_id, "ana", now=soon) is False
    assert pulse_eng.run_due_pulses(now=soon) == []
    assert len(_pulse_messages(engine, pulse.primary_conversation_id)) == 2

    # Once turn_fresh crosses the 2-minute threshold, ONLY turn_fresh fires (prior turns never duplicate).
    after_2m = now + timedelta(minutes=2)
    assert has_any_pending_pulse_task_events(engine, now=after_2m) is True
    assert len(pulse_eng.run_due_pulses(now=after_2m)) == 1
    msgs_after = _pulse_messages(engine, pulse.primary_conversation_id)
    assert len(msgs_after) == 3
    assert "Aba Recente" in msgs_after[-1]
    assert has_any_pending_pulse_task_events(engine, now=after_2m + timedelta(seconds=30)) is False


def test_paused_turn_alert_also_delivers_when_pulse_is_quota_limited() -> None:
    """Even in quota_limited mode (Zero-LLM only), stalled paused turns still deliver immediately."""
    engine = _make_engine()
    store = PulseStore(engine)
    now = datetime(2026, 12, 23, 15, 0, tzinfo=UTC)
    pulse = _seed_pulse_chat(engine, store, "bruno", now)
    with engine.begin() as conn:
        conn.execute(
            update(pulse_instances)
            .where(pulse_instances.c.pulse_id == pulse.pulse_id)
            .values(
                status="quota_limited",
                daily_token_budget=100,
                tokens_used_today=100,
                tokens_usage_date=now.strftime("%Y-%m-%d"),
            )
        )
    _seed_turn(
        engine,
        user_id="bruno",
        conversation_id="conv_ql",
        turn_id="turn_ql",
        title="Build Mobile",
        state="paused",
        updated_at=now - timedelta(minutes=4),
        reconcile_code="PROVIDER_TIMEOUT",
    )

    assert has_any_pending_pulse_task_events(engine, now=now) is True
    pulse_eng = PulseEngine(
        engine,
        store=store,
        reflection_runner=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no LLM")),
        goal_miner_enabled=False,
    )
    results = pulse_eng.run_due_pulses(now=now)
    assert len(results) == 1
    msgs = _pulse_messages(engine, pulse.primary_conversation_id)
    assert len(msgs) == 1
    assert "Build Mobile" in msgs[0]
    assert "Retomar" in msgs[0]


def test_respects_scoped_project_ids_and_user_id_isolation() -> None:
    """Scoped Pulse only alerts on paused tabs belonging to its scoped_project_ids and user_id."""
    engine = _make_engine()
    store = PulseStore(engine)
    now = datetime(2026, 12, 23, 16, 0, tzinfo=UTC)
    pulse_a = _seed_pulse_chat(engine, store, "user_a", now)
    _ensure_project(engine, "user_a", "proj_in", now)
    pulse_a = store.update_pulse(
        "user_a",
        pulse_a.pulse_id,
        scoped_project_ids=("proj_in",),
    )

    # Different user -> ignored.
    _seed_turn(
        engine,
        user_id="user_b",
        conversation_id="conv_other_user",
        turn_id="turn_other_user",
        title="Aba Outro Usuário",
        project_id="proj_in",
        updated_at=now - timedelta(minutes=5),
    )
    # Same user, different project -> ignored.
    _seed_turn(
        engine,
        user_id="user_a",
        conversation_id="conv_proj_out",
        turn_id="turn_proj_out",
        title="Aba Fora do Escopo",
        project_id="proj_out",
        updated_at=now - timedelta(minutes=5),
    )
    # Same user, no project -> ignored when scoped_project_ids is set.
    _seed_turn(
        engine,
        user_id="user_a",
        conversation_id="conv_no_proj",
        turn_id="turn_no_proj",
        title="Aba Sem Projeto",
        project_id=None,
        updated_at=now - timedelta(minutes=5),
    )

    assert has_any_pending_pulse_task_events(engine, now=now) is False
    assert has_pending_task_finished_events(engine, store, pulse_a.pulse_id, "user_a", now=now) is False

    # Same user, project inside scope -> detected.
    _seed_turn(
        engine,
        user_id="user_a",
        conversation_id="conv_proj_in",
        turn_id="turn_proj_in",
        title="Aba Dentro do Escopo",
        project_id="proj_in",
        updated_at=now - timedelta(minutes=5),
    )
    assert has_any_pending_pulse_task_events(engine, now=now) is True
    found = find_stalled_paused_turns(
        engine,
        user_id="user_a",
        scoped_project_ids=pulse_a.scoped_project_ids,
        now=now,
    )
    assert [f["turn_id"] for f in found] == ["turn_proj_in"]


def test_does_not_alert_if_tab_resumed_before_send_or_auto_resumed_by_orin() -> None:
    """No alert when tab resumed running before delivery or when Orin auto-resumed the turn itself."""
    engine = _make_engine()
    store = PulseStore(engine)
    now = datetime(2026, 12, 23, 17, 0, tzinfo=UTC)
    pulse = _seed_pulse_chat(engine, store, "clara", now)

    # 1) Turn paused at t-6m, then auto-resumed by worker (turn.resumed event after reconciliation).
    asst_auto = _seed_turn(
        engine,
        user_id="clara",
        conversation_id="conv_auto_ev",
        turn_id="turn_auto_ev",
        title="Aba Auto-Retomada Evento",
        state="paused",
        updated_at=now - timedelta(minutes=6),
    )
    with engine.begin() as conn:
        conn.execute(
            insert(conversation_events).values(
                conversation_id="conv_auto_ev",
                user_id="clara",
                event_type="turn.resumed",
                message_id=asst_auto,
                payload={"state": "queued", "turn_id": "turn_auto_ev", "reason": "worker_auto_resumed"},
                created_at=(now - timedelta(minutes=5)).replace(tzinfo=None),
            )
        )

    # 2) Turn with worker_auto_resumed queued_input step recorded after pause.
    _seed_turn(
        engine,
        user_id="clara",
        conversation_id="conv_auto_step",
        turn_id="turn_auto_step",
        title="Aba Auto-Retomada Step",
        state="paused",
        updated_at=now - timedelta(minutes=6),
    )
    with engine.begin() as conn:
        conn.execute(
            insert(conversation_turn_steps).values(
                step_id="step_auto_1",
                conversation_id="conv_auto_step",
                turn_id="turn_auto_step",
                user_id="clara",
                agent_id="agent:conv_auto_step:main",
                sequence=1,
                kind="queued_input",
                payload=json.dumps({"content": "resume", "resume_reason": "worker_auto_resumed"}),
                content_bytes=32,
                truncated=False,
                created_at=(now - timedelta(minutes=5)).replace(tzinfo=None),
            )
        )

    # 3) Turn that resumed to running (or has a newer active turn on the same tab).
    _seed_turn(
        engine,
        user_id="clara",
        conversation_id="conv_newer",
        turn_id="turn_old_paused",
        title="Aba Com Turno Novo",
        state="paused",
        conv_state="running",
        updated_at=now - timedelta(minutes=5),
    )
    _seed_turn(
        engine,
        user_id="clara",
        conversation_id="conv_newer",
        turn_id="turn_new_running",
        title="Aba Com Turno Novo",
        state="running",
        conv_state="running",
        updated_at=now - timedelta(seconds=10),
        dispatch_state="running",
        emit_reconcile_event=False,
    )

    assert find_stalled_paused_turns(engine, user_id="clara", now=now) == []
    assert has_any_pending_pulse_task_events(engine, now=now) is False

    # 4) Turn detected at collection time, but tab resumes running BEFORE build_task_finished_proposals runs.
    _seed_turn(
        engine,
        user_id="clara",
        conversation_id="conv_race",
        turn_id="turn_race",
        title="Aba Retomada Antes do Envio",
        state="paused",
        updated_at=now - timedelta(minutes=4),
    )
    deltas, _cursor = TaskFinishedCollector().collect(engine, pulse, {}, now=now)
    assert len(deltas) == 1

    # Tab starts running before proposal/delivery!
    with engine.begin() as conn:
        conn.execute(
            update(conversation_turns)
            .where(conversation_turns.c.turn_id == "turn_race")
            .values(state="running", updated_at=now.replace(tzinfo=None))
        )
        conn.execute(
            update(conversations)
            .where(conversations.c.conversation_id == "conv_race")
            .values(state="running", updated_at=now.replace(tzinfo=None))
        )

    from agentos.pulse.models import ObservationBatch

    props = build_task_finished_proposals(
        ObservationBatch(pulse_id=pulse.pulse_id, user_id="clara", deltas=tuple(deltas)),
        engine=engine,
        pulse=pulse,
        effective_language="pt-BR",
        now=now,
    )
    assert props == []

    # 5) Pending reconciler also expires an undelivered paused-turn initiative if the tab resumed.
    init = store.create_initiative(
        "clara",
        pulse.pulse_id,
        kind="blocked_followup",
        title="Aba pausada: Aba Retomada Antes do Envio",
        dedupe_key="system:paused_turn:turn_race",
        state="ready",
        urgency="immediate",
        summary_markdown="A aba parou.",
        why_now="Aba pausada.",
        metadata={
            "deterministic_system": True,
            "paused_turn": True,
            "paused_turn_id": "turn_race",
            "conversation_id": "conv_race",
        },
        created_at=now - timedelta(minutes=1),
    )
    rec = reconcile_pending_initiatives(
        engine,
        store,
        "clara",
        pulse,
        enforce_cooldown=False,
        now=now,
    )
    assert init.initiative_id in rec.expired_initiative_ids
    assert rec.delivered_message_ids == ()
    assert _pulse_messages(engine, pulse.primary_conversation_id) == []


def test_ignores_pulse_turns_subagent_turns_and_scheduled_turns() -> None:
    """Turns started by Pulse, subagents, schedules, or inside Pulse's own conversation are never alerted."""
    engine = _make_engine()
    store = PulseStore(engine)
    now = datetime(2026, 12, 23, 18, 0, tzinfo=UTC)
    pulse = _seed_pulse_chat(engine, store, "diego", now)

    _seed_turn(
        engine,
        user_id="diego",
        conversation_id="conv_pulse_init",
        turn_id="turn_pulse_init",
        title="Turno do Pulse",
        initiator_kind="pulse",
        updated_at=now - timedelta(minutes=5),
    )
    _seed_turn(
        engine,
        user_id="diego",
        conversation_id="conv_subagent",
        turn_id="turn_subagent",
        title="Turno Subagente",
        initiator_kind="subagent",
        updated_at=now - timedelta(minutes=5),
    )
    _seed_turn(
        engine,
        user_id="diego",
        conversation_id="conv_subagent_mode",
        turn_id="turn_subagent_mode",
        title="Aba Subagente Mode",
        initiator_kind="person",
        mode="subagent",
        updated_at=now - timedelta(minutes=5),
    )
    _seed_turn(
        engine,
        user_id="diego",
        conversation_id="conv_sched",
        turn_id="turn_sched",
        title="Turno Agendado",
        initiator_kind="person",
        scheduled_by_schedule_id="sched_123",
        updated_at=now - timedelta(minutes=5),
    )
    _seed_turn(
        engine,
        user_id="diego",
        conversation_id=pulse.primary_conversation_id,
        turn_id="turn_primary_pulse_chat",
        title="Pulse",
        initiator_kind="person",
        mode="pulse",
        updated_at=now - timedelta(minutes=5),
    )

    assert (
        find_stalled_paused_turns(
            engine,
            user_id="diego",
            exclude_conversation_id=pulse.primary_conversation_id,
            now=now,
        )
        == []
    )
    assert has_any_pending_pulse_task_events(engine, now=now) is False
    assert has_pending_task_finished_events(engine, store, pulse.pulse_id, "diego", now=now) is False

    # Context snapshot also excludes pulse/subagent paused turns and includes eligible person paused turns.
    _seed_turn(
        engine,
        user_id="diego",
        conversation_id="conv_person_ok",
        turn_id="turn_person_ok",
        title="Aba Pessoa",
        initiator_kind="person",
        mode="chat",
        updated_at=now - timedelta(minutes=5),
    )
    snap = build_recent_context_snapshot(engine, store, pulse, now=now)
    stalled_ids = [item["turn_id"] for item in snap.stalled_or_failed_sessions]
    assert "turn_person_ok" in stalled_ids
    assert "turn_pulse_init" not in stalled_ids
    assert "turn_subagent" not in stalled_ids
    assert "turn_subagent_mode" not in stalled_ids
