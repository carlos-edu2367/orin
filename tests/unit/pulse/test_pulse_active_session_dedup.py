"""Unit tests for Pulse active/recent session anti-duplication and conversational delivery."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import insert, select

from agentos.persistence.postgres.schema import (
    conversation_messages,
    conversation_turns,
    conversations,
    metadata,
    projects,
    workspace_roots,
)
from agentos.persistence.sqlite import create_local_engine
from agentos.pulse.collectors import build_recent_context_snapshot
from agentos.pulse.decision import evaluate_proposal
from agentos.pulse.engine import PulseEngine, ReflectionOutput, build_reflection_prompt
from agentos.pulse.models import (
    DecisionScores,
    ObservationBatch,
    ReflectionProposal,
)
from agentos.pulse.store import PulseStore


def _make_engine(tmp_path):
    engine = create_local_engine(f"sqlite:///{tmp_path / 'pulse_active_dedup.db'}")
    metadata.create_all(engine)
    return engine


def _high_scores() -> DecisionScores:
    return DecisionScores(
        relevance=0.88,
        urgency=0.80,
        impact=0.85,
        novelty=0.84,
        confidence=0.90,
        user_receptivity=0.85,
        cost_efficiency=0.90,
    )


def _seed_project(engine, *, user_id: str, project_id: str, name: str, root: str, now: datetime) -> None:
    ws_id = f"ws_{project_id}"
    with engine.begin() as conn:
        conn.execute(
            insert(workspace_roots).values(
                workspace_id=ws_id,
                user_id=user_id,
                root_path=root,
                created_at=now,
                updated_at=now,
            )
        )
        conn.execute(
            insert(projects).values(
                project_id=project_id,
                user_id=user_id,
                workspace_id=ws_id,
                name=name,
                description=f"Project {name}",
                created_at=now,
                updated_at=now,
                archived_at=None,
            )
        )


def _seed_conversation_with_turn(
    engine,
    *,
    user_id: str,
    conversation_id: str,
    title: str,
    mode: str,
    turn_id: str,
    turn_state: str,
    user_message: str,
    now: datetime,
    project_id: str | None = None,
) -> None:
    db_now = now.replace(tzinfo=None)
    u_msg_id = f"msg_u_{turn_id}"
    a_msg_id = f"msg_a_{turn_id}"
    with engine.begin() as conn:
        conn.execute(
            insert(conversations).values(
                conversation_id=conversation_id,
                user_id=user_id,
                project_id=project_id,
                title=title,
                provider="openai",
                model_id="gpt-4o",
                mode=mode,
                permission_mode="ask_permissions",
                state=turn_state,
                created_at=db_now,
                updated_at=db_now,
            )
        )
        conn.execute(
            insert(conversation_messages).values(
                message_id=u_msg_id,
                conversation_id=conversation_id,
                turn_id=turn_id,
                user_id=user_id,
                role="user",
                content=user_message,
                sequence=1,
                status="completed",
                retryable=False,
                created_at=db_now,
                updated_at=db_now,
            )
        )
        conn.execute(
            insert(conversation_turns).values(
                turn_id=turn_id,
                conversation_id=conversation_id,
                user_id=user_id,
                execution_id=f"exec_{turn_id}",
                user_message_id=u_msg_id,
                assistant_message_id=a_msg_id,
                provider="openai",
                model_id="gpt-4o",
                state=turn_state,
                idempotency_key=f"idem_{turn_id}",
                initiator_kind="person",
                initial_turn_tainted=False,
                started_at=db_now,
                finished_at=db_now if turn_state in {"completed", "failed", "interrupted"} else None,
                created_at=db_now,
                updated_at=db_now,
            )
        )


def test_context_snapshot_captures_active_sessions_and_filters_recovered_failures(tmp_path) -> None:
    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    now = datetime(2026, 12, 6, 15, 0, tzinfo=UTC)
    pulse = store.ensure_primary("user_1")
    _seed_project(engine, user_id="user_1", project_id="proj_orin", name="Orin", root=str(tmp_path), now=now)

    # Active chat session currently streaming
    _seed_conversation_with_turn(
        engine,
        user_id="user_1",
        conversation_id="conv_active",
        title="Refatoracao checkout Pix",
        mode="chat",
        turn_id="turn_active_1",
        turn_state="streaming",
        user_message="Implementa o webhook Pix e testes de integracao",
        now=now - timedelta(minutes=2),
        project_id="proj_orin",
    )

    # Earlier failed turn in the SAME conversation that is now actively executing
    fail_ts = (now - timedelta(minutes=30)).replace(tzinfo=None)
    with engine.begin() as conn:
        conn.execute(
            insert(conversation_turns).values(
                turn_id="turn_old_fail",
                conversation_id="conv_active",
                user_id="user_1",
                execution_id="exec_turn_old_fail",
                user_message_id="msg_u_turn_active_1",
                assistant_message_id="msg_a_turn_old_fail",
                provider="openai",
                model_id="gpt-4o",
                state="failed",
                idempotency_key="idem_turn_old_fail",
                initiator_kind="person",
                initial_turn_tainted=False,
                started_at=fail_ts,
                finished_at=fail_ts,
                created_at=fail_ts,
                updated_at=fail_ts,
            )
        )

    snapshot = build_recent_context_snapshot(engine, store, pulse, now=now)
    assert len(snapshot.active_sessions) == 1
    assert snapshot.active_sessions[0]["conversation_id"] == "conv_active"
    assert snapshot.active_sessions[0]["state"] == "streaming"
    assert "webhook Pix" in snapshot.active_sessions[0]["last_user_snippet"]
    # Failed turn on an actively executing conversation must not be flagged as stalled/failed
    assert all(item["conversation_id"] != "conv_active" for item in snapshot.stalled_or_failed_sessions)

    prompt = build_reflection_prompt(
        pulse,
        ObservationBatch(pulse_id=pulse.pulse_id, user_id="user_1", deltas=(), observed_at=now),
        objectives=(),
        context=snapshot,
        effective_language="pt-BR",
    )
    assert "## Currently Active Sessions (ALREADY IN PROGRESS — DO NOT DUPLICATE)" in prompt
    assert "Refatoracao checkout Pix" in prompt


def test_evaluate_proposal_skips_active_and_recent_session_duplicates(tmp_path) -> None:
    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    now = datetime(2026, 12, 6, 15, 0, tzinfo=UTC)
    pulse = store.ensure_primary("user_1")

    active_sessions = (
        {
            "conversation_id": "conv_1",
            "title": "Corrigir webhook Pix mobile",
            "mode": "code",
            "state": "running",
            "project_id": "proj_orin",
            "project_name": "Orin",
            "last_user_snippet": "Ajustar reconexao SSE e webhook Pix",
            "updated_at": (now - timedelta(minutes=1)).isoformat(),
        },
    )
    recent_sessions = (
        {
            "conversation_id": "conv_2",
            "title": "Revisao migracao Alembic SQLite",
            "mode": "code",
            "state": "completed",
            "project_id": None,
            "project_name": "",
            "last_user_snippet": "Validar downgrade Alembic",
            "updated_at": (now - timedelta(minutes=40)).isoformat(),
        },
    )

    # 1) Same topic as active session -> skipped
    dup_active = ReflectionProposal(
        kind="proposal",
        title="Investigar webhook Pix e reconexao mobile",
        summary_markdown="Posso revisar o webhook Pix para voce.",
        proactive_message="Quer que eu olhe o webhook Pix agora?",
        scores=_high_scores(),
    )
    out_active = evaluate_proposal(
        store,
        pulse,
        dup_active,
        now=now,
        active_sessions=active_sessions,
        recent_sessions=recent_sessions,
    )
    assert out_active.accepted is False
    assert out_active.skip_reason == "covered_by_active_session"

    # 2) Same topic as a recent session (<3h) -> skipped
    dup_recent = ReflectionProposal(
        kind="proposal",
        title="Revisar migracao Alembic SQLite",
        summary_markdown="Podemos checar a migracao Alembic no SQLite.",
        proactive_message="Quer revisar a migracao Alembic?",
        scores=_high_scores(),
    )
    out_recent = evaluate_proposal(
        store,
        pulse,
        dup_recent,
        now=now,
        active_sessions=active_sessions,
        recent_sessions=recent_sessions,
    )
    assert out_recent.accepted is False
    assert out_recent.skip_reason == "covered_by_recent_session"

    # 3) Unrelated topic -> accepted
    unrelated = ReflectionProposal(
        kind="proposal",
        title="Preparar pauta semanal de financas pessoais",
        summary_markdown="Vi que o fechamento do mes esta chegando.",
        proactive_message="Oi! O fechamento do mes esta chegando, quer revisar o orcamento?",
        scores=_high_scores(),
    )
    out_ok = evaluate_proposal(
        store,
        pulse,
        unrelated,
        now=now,
        active_sessions=active_sessions,
        recent_sessions=recent_sessions,
    )
    assert out_ok.accepted is True


def test_engine_skips_duplicate_of_running_session_and_delivers_conversational_update(tmp_path) -> None:
    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    now = datetime(2026, 12, 6, 15, 0, tzinfo=UTC)
    pulse = store.ensure_primary("user_1")

    _seed_conversation_with_turn(
        engine,
        user_id="user_1",
        conversation_id="conv_running_billing",
        title="Integracao faturamento Stripe",
        mode="chat",
        turn_id="turn_run_1",
        turn_state="running",
        user_message="Implementar faturamento Stripe recorrente",
        now=now - timedelta(minutes=2),
    )

    def _runner(*_args, **_kwargs):
        return ReflectionOutput(
            proposals=(
                ReflectionProposal(
                    kind="proposal",
                    title="Implementar faturamento Stripe",
                    summary_markdown="Posso iniciar o faturamento Stripe.",
                    proactive_message="Quer que eu implemente o faturamento Stripe?",
                    scores=_high_scores(),
                ),
            )
        )

    pulse_engine = PulseEngine(
        engine,
        store=store,
        profile_files=False,
        reflection_runner=_runner,
        update_status_provider=lambda: {
            "update_available": True,
            "current_version": "1.0.3",
            "latest_version": "1.0.4",
            "prepared": True,
        },
    )
    result = pulse_engine.run_cycle("user_1", pulse.pulse_id, now=now)

    # Duplicate Stripe proposal was skipped; only the system update went through
    assert len(result.initiatives_created) == 1
    created = store.get_initiative("user_1", result.initiatives_created[0])
    assert "1.0.4" in created.title

    # And the proactive update was delivered as a normal conversational assistant message
    refreshed = store.get_pulse("user_1", pulse.pulse_id)
    assert refreshed.primary_conversation_id is not None
    with engine.connect() as conn:
        msgs = (
            conn.execute(
                select(conversation_messages.c.role, conversation_messages.c.content).where(
                    conversation_messages.c.conversation_id == refreshed.primary_conversation_id,
                    conversation_messages.c.role == "assistant",
                )
            )
            .mappings()
            .all()
        )
    assert len(msgs) == 1
    assert "1.0.4" in str(msgs[0]["content"])
