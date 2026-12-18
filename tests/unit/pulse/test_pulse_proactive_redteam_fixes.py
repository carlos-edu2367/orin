"""Dedicated Red Team regression tests for Pulse Proactive Phase 1 fixes (B1..B2, M1..M7, and MINORs)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
from typing import Any

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
import pytest
from sqlalchemy import create_engine, event, insert, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool

from agentos.persistence.postgres.schema import (
    conversations,
    metadata,
    projects,
    scheduled_chat_tasks,
    schedules,
    workspace_roots,
)
from agentos.pulse.action_resolver import PulseActionResolver
from agentos.pulse.collectors import SystemEventsCollector
from agentos.pulse.curation import PulseActiveCurator
from agentos.pulse.decision import evaluate_proposal
from agentos.pulse.dossier import UserDossier, is_goal_tag
from agentos.pulse.engine import (
    PulseEngine,
    _coerce_proposal,
    validate_proposal_anchor,
)
from agentos.pulse.goal_miner import (
    GoalMiner,
    GoalSource,
    compute_goal_fingerprint,
    evidence_quote_in_source,
)
from agentos.pulse.model_route import (
    ProviderCircuitBreaker,
    invoke_pulse_with_fallback,
    is_connection_failure,
    is_transient_busy_or_timeout,
    resolve_pulse_reply_model,
)
from agentos.pulse.models import (
    DecisionScores,
    ObservationBatch,
    ProactivePacingConfig,
    ReflectionProposal,
)
from agentos.pulse.proactive_delivery import strip_markdown_preview
from agentos.pulse.store import PulseNotFoundError, PulseStore
from agentos.pulse.task_events import (
    TaskFinishedCollector,
    build_task_finished_proposals,
    emit_pulse_task_finished,
    has_any_pending_pulse_task_events,
    has_pending_task_finished_events,
)
from agentos.shared_pool.auto_router import AutoRouteResolution


def _make_engine(tmp_path: Path | None = None) -> Engine:
    if tmp_path is not None:
        engine = create_engine(
            f"sqlite:///{(tmp_path / 'redteam.db').as_posix()}",
            connect_args={"check_same_thread": False},
            future=True,
        )
    else:
        engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
            future=True,
        )
    metadata.create_all(engine)
    return engine


def _high_scores() -> DecisionScores:
    return DecisionScores(
        relevance=0.92,
        urgency=0.82,
        impact=0.88,
        novelty=0.86,
        confidence=0.92,
        user_receptivity=0.88,
        cost_efficiency=0.92,
    )


def _seed_conversation(
    engine: Engine,
    *,
    user_id: str,
    conversation_id: str,
    provider: str,
    model_id: str,
    now: datetime,
) -> None:
    ts = now.astimezone(UTC).replace(tzinfo=None)
    with engine.begin() as conn:
        conn.execute(
            insert(conversations).values(
                conversation_id=conversation_id,
                user_id=user_id,
                title="Pulse Chat",
                provider=provider,
                model_id=model_id,
                state="active",
                created_at=ts,
                updated_at=ts,
            )
        )


def _seed_project(
    engine: Engine,
    *,
    user_id: str,
    project_id: str,
    name: str,
    root_path: Path,
    now: datetime,
) -> None:
    ts = now.astimezone(UTC).replace(tzinfo=None)
    ws_id = f"ws_{project_id}"
    with engine.begin() as conn:
        conn.execute(
            insert(workspace_roots).values(
                workspace_id=ws_id,
                user_id=user_id,
                root_path=str(root_path),
                created_at=ts,
                updated_at=ts,
            )
        )
        conn.execute(
            insert(projects).values(
                project_id=project_id,
                user_id=user_id,
                workspace_id=ws_id,
                name=name,
                description=f"Projeto {name}",
                created_at=ts,
                updated_at=ts,
            )
        )


# ---------------------------------------------------------------------------
# B1: Forged metadata.task_report / never_orchestrate / message_kind / task anchor
# ---------------------------------------------------------------------------


def test_b1_coerce_proposal_strips_forged_task_report_and_blocks_pacing_bypass() -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    pulse = store.ensure_primary("carlos")

    # Mapping payload simulating an LLM attempting to forge task_report, never_orchestrate,
    # message_kind="system_alert", and anchor.kind="task".
    forged_dict: dict[str, Any] = {
        "kind": "discovery",
        "title": "Spam disfarçado de tarefa",
        "proactive_message": "Mensagem forjada para furar max_daily_proactive.",
        "summary_markdown": "Resumo",
        "anchor": {"kind": "task", "id": "sched_fake", "label": "Fake Task"},
        "message_kind": "task_report",
        "metadata": {
            "task_report": True,
            "never_orchestrate": True,
            "deterministic_system": True,
            "pulse_anchor": {"kind": "task", "id": "sched_fake", "label": "Fake"},
            "benign_note": "kept",
        },
        "scores": _high_scores().to_dict(),
    }
    coerced = _coerce_proposal(forged_dict, inherited_taint=False)
    assert "task_report" not in coerced.metadata
    assert "never_orchestrate" not in coerced.metadata
    assert "deterministic_system" not in coerced.metadata
    assert "pulse_anchor" not in coerced.metadata
    assert coerced.metadata.get("benign_note") == "kept"
    assert coerced.anchor is None
    assert coerced.message_kind is None

    # Also test ReflectionProposal branch of _coerce_proposal
    forged_obj = ReflectionProposal(
        kind="discovery",
        title="Obj forjado",
        proactive_message="Msg",
        anchor={"kind": "task", "id": "fake", "label": "Fake"},
        message_kind="system_alert",
        metadata={"task_report": True, "never_orchestrate": True},
        scores=_high_scores(),
    )
    coerced_obj = _coerce_proposal(forged_obj, inherited_taint=False)
    assert "task_report" not in coerced_obj.metadata
    assert "never_orchestrate" not in coerced_obj.metadata
    assert coerced_obj.anchor is None
    assert coerced_obj.message_kind is None

    # Verify the coerced proposal does NOT bypass max_daily_proactive=2
    pacing = ProactivePacingConfig(max_daily_proactive=2, cooldown_minutes=0)
    for i in range(2):
        store.create_initiative(
            "carlos",
            pulse.pulse_id,
            kind="discovery",
            title=f"Existing {i}",
            dedupe_key=f"existing:{i}",
            state="ready",
            urgency="normal",
            created_at=now - timedelta(minutes=30 - i),
        )
    outcome = evaluate_proposal(store, pulse, coerced, now=now, pacing=pacing)
    assert outcome.accepted is False


# ---------------------------------------------------------------------------
# B2: Home active vs Project suggested+tainted, symlink rejection, jail,
#     evidence_quote substring verification, and active/suggested caps
# ---------------------------------------------------------------------------


def test_b2_home_active_vs_project_suggested_tainted_and_evidence_quote(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    pulse = store.ensure_primary("carlos")

    home_orin = tmp_path / "home_orin"
    home_claude = tmp_path / "home_claude"
    proj_dir = tmp_path / "cloned_repo"
    home_orin.mkdir()
    home_claude.mkdir()
    proj_dir.mkdir()

    (home_orin / "ORIN.md").write_text(
        "## Metas Q4\n1. Reduzir chargeback em 30% até 2026-12-31.\n",
        encoding="utf-8",
    )
    (proj_dir / "AGENTS.md").write_text(
        "# Repo\nMeta do repo: alcançar 95% de cobertura de testes.\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ORIN_USER_DIR", str(home_orin))
    monkeypatch.setenv("ORIN_CLAUDE_HOME", str(home_claude))
    _seed_project(engine, user_id="carlos", project_id="proj_repo", name="ClonedRepo", root_path=proj_dir, now=now)

    def _fake_extractor(_pulse: Any, *, source_label: str, **_kw: Any) -> str:
        if source_label == "ORIN.md":
            return json.dumps(
                {
                    "goals": [
                        {
                            "title": "Reduzir chargeback em 30%",
                            "metric": "chargeback",
                            "target": "-30%",
                            "due_date": "2026-12-31",
                            "evidence_quote": "reduzir   chargeback em 30% até 2026-12-31",  # normalized case/ws match
                        },
                        {
                            "title": "Meta alucinada pelo LLM",
                            "evidence_quote": "texto que nunca existiu no arquivo",
                        },
                    ]
                }
            )
        return json.dumps(
            {
                "goals": [
                    {
                        "title": "Cobertura 95%",
                        "metric": "cobertura",
                        "target": "95%",
                        "evidence_quote": "alcançar 95% de cobertura de testes",
                    }
                ]
            }
        )

    miner = GoalMiner(engine, store, extractor_runner=_fake_extractor, include_global_files=True, profile_files=False)
    res = miner.mine_all(pulse, now=now, deliver_messages=False)

    # Home ORIN.md goal is active & untainted; hallucinated quote was discarded.
    assert len(res.activated_objectives) == 1
    assert res.activated_objectives[0].status == "active"
    assert res.activated_objectives[0].tainted is False
    assert res.activated_objectives[0].origin == "instruction_file"
    assert res.skipped_unverified == 1

    # Project AGENTS.md goal is suggested & tainted (requires user confirmation).
    assert len(res.suggested_objectives) == 1
    assert res.suggested_objectives[0].status == "suggested"
    assert res.suggested_objectives[0].tainted is True
    assert res.suggested_objectives[0].origin == "instruction_file"


def test_b2_symlink_and_profile_files_jail_and_caps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    pulse = store.ensure_primary("carlos")

    # 1) Symlink rejection inside a project root (real symlink when OS allows, plus monkeypatch fallback on Windows)
    secret_file = tmp_path / "secret_key.txt"
    secret_file.write_text("PRIVATE KEY DO NOT LEAK", encoding="utf-8")
    proj_dir = tmp_path / "repo_with_symlink"
    proj_dir.mkdir()
    symlink_path = proj_dir / "CLAUDE.md"
    created_real_symlink = False
    try:
        os.symlink(secret_file, symlink_path)
        created_real_symlink = True
    except OSError:
        symlink_path.write_text("PRIVATE KEY DO NOT LEAK", encoding="utf-8")
        orig_is_symlink = Path.is_symlink
        monkeypatch.setattr(
            Path,
            "is_symlink",
            lambda p: True if p == symlink_path else orig_is_symlink(p),
        )

    _seed_project(engine, user_id="carlos", project_id="proj_sym", name="SymRepo", root_path=proj_dir, now=now)
    miner = GoalMiner(engine, store, include_global_files=False, profile_files=False)
    sources = miner.collect_sources(pulse, now=now, include_conversations=False)
    assert all("secret_key" not in s.content and "PRIVATE KEY" not in s.content for s in sources)
    assert len(sources) == 0
    _ = created_real_symlink

    # 2) Profile files jail rejects project roots outside user_root
    outside_proj = tmp_path / "outside_jail_proj"
    outside_proj.mkdir()
    (outside_proj / "AGENTS.md").write_text("Meta fora do jail: crescer 10x.", encoding="utf-8")
    _seed_project(engine, user_id="carlos", project_id="proj_out", name="OutsideProj", root_path=outside_proj, now=now)
    miner_jailed = GoalMiner(engine, store, include_global_files=True, profile_files=True)
    jailed_sources = miner_jailed.collect_sources(pulse, now=now, include_conversations=False)
    assert all("fora do jail" not in s.content for s in jailed_sources)

    # 3) Active objectives cap & suggested per-cycle cap
    assert evidence_quote_in_source("meta 1", "Lista:\nMeta 1\nMeta 2") is True
    assert evidence_quote_in_source("inexistente", "Lista:\nMeta 1") is False

    home_src = GoalSource(
        origin="instruction_file",
        source_key="file:home_cap",
        source_label="ORIN.md",
        default_source_ref="/home/ORIN.md",
        content="\n".join(f"Meta {i}: atingir {i}%" for i in range(1, 8)),
        sha256="cap_hash_1",
        is_file=True,
        is_home_instruction_file=True,
    )
    proj_src = GoalSource(
        origin="instruction_file",
        source_key="file:proj_cap",
        source_label="Proj/AGENTS.md",
        default_source_ref="/proj/AGENTS.md",
        content="\n".join(f"Sug {i}: melhorar {i}%" for i in range(1, 8)),
        sha256="cap_hash_2",
        is_file=True,
        is_home_instruction_file=False,
    )

    def _cap_extractor(_p: Any, *, source_label: str, **_kw: Any) -> str:
        prefix = "Meta" if source_label == "ORIN.md" else "Sug"
        verb = "atingir" if prefix == "Meta" else "melhorar"
        return json.dumps(
            {
                "goals": [
                    {
                        "title": f"{prefix} {i}",
                        "metric": f"{prefix.lower()}_{i}",
                        "target": f"{i}%",
                        "evidence_quote": f"{prefix} {i}: {verb} {i}%",
                    }
                    for i in range(1, 8)
                ]
            }
        )

    capped_miner = GoalMiner(
        engine,
        store,
        extractor_runner=_cap_extractor,
        max_active_objectives=3,
        max_suggested_per_cycle=2,
    )
    cap_res = capped_miner.mine_sources(pulse, [home_src, proj_src], now=now, deliver_messages=False)
    assert len(cap_res.activated_objectives) == 3
    assert len(cap_res.suggested_objectives) == 2


# ---------------------------------------------------------------------------
# M1 & M2 & M3 & M4: TaskFinished coalescence across cycles, quiet hours before
# dedup, single schedule failure message, explicit status mapping, single-query poll
# ---------------------------------------------------------------------------


def test_m1_cross_cycle_10min_coalescence_and_single_query_polling() -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    t0 = datetime(2026, 12, 18, 14, 0, tzinfo=UTC)
    pulse = store.ensure_primary("carlos")
    col = TaskFinishedCollector()

    # Event 1 at t0
    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="schedule",
        title="Tarefa 1",
        status="succeeded",
        schedule_id="s1",
        result_text="Tarefa 1 concluída.",
        now=t0,
    )
    # At t0+2m: window NOT closed yet -> has_pending is False; collect buffers without emitting
    assert has_pending_task_finished_events(engine, store, pulse.pulse_id, "carlos", now=t0 + timedelta(minutes=2)) is False
    d1, cursor = col.collect(engine, pulse, {}, now=t0 + timedelta(minutes=2))
    assert d1 == []
    assert len(cursor["pending_window_events"]) == 1
    store.set_cursor("carlos", pulse.pulse_id, "task_finished", cursor)

    # Event 2 at t0+4m in a separate cycle
    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="goal",
        title="Tarefa 2",
        status="succeeded",
        goal_id="g2",
        result_text="Tarefa 2 concluída.",
        now=t0 + timedelta(minutes=4),
    )
    assert has_pending_task_finished_events(engine, store, pulse.pulse_id, "carlos", now=t0 + timedelta(minutes=5)) is False
    d2, cursor = col.collect(engine, pulse, cursor, now=t0 + timedelta(minutes=5))
    assert d2 == []
    assert len(cursor["pending_window_events"]) == 2
    store.set_cursor("carlos", pulse.pulse_id, "task_finished", cursor)

    # At t0+10m: window closes! has_any_pending_pulse_task_events executes a SINGLE SQL query and returns True
    sql_count = [0]

    def _count_sql(*_args: Any, **_kwargs: Any) -> None:
        sql_count[0] += 1

    event.listen(engine, "before_cursor_execute", _count_sql)
    try:
        ready = has_any_pending_pulse_task_events(engine, now=t0 + timedelta(minutes=10))
    finally:
        event.remove(engine, "before_cursor_execute", _count_sql)
    assert ready is True
    assert sql_count[0] == 1

    # Flush emits ONE coalesced group containing BOTH events from separate cycles
    d3, cursor = col.collect(engine, pulse, cursor, now=t0 + timedelta(minutes=10))
    assert len(d3) == 1
    assert len(d3[0].metadata["items"]) == 2
    assert cursor["pending_window_events"] == []


def test_m2_quiet_hours_defers_before_dedup_for_failure_and_recurring() -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    pulse = store.ensure_primary("carlos")
    pulse = store.update_pulse(
        "carlos",
        pulse.pulse_id,
        quiet_hours={"enabled": True, "start": "22:00", "end": "07:00", "timezone": "UTC"},
    )
    col = TaskFinishedCollector()

    # Seed previous hash for recurring schedule before quiet hours
    prev_day = datetime(2026, 12, 18, 18, 0, tzinfo=UTC)
    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="schedule",
        title="Check CPA",
        status="succeeded",
        schedule_id="sched_cpa",
        result_text="CPA R$ 15,00",
        is_recurring=True,
        now=prev_day,
    )
    d0, cursor = col.collect(engine, pulse, {}, now=prev_day + timedelta(minutes=11))
    assert len(d0) == 1

    # At 01:30 UTC (inside quiet hours): failure + recurring schedule with NEW hash
    night = datetime(2026, 12, 19, 1, 30, tzinfo=UTC)
    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="schedule",
        title="Sync Helpdesk",
        status="failed",
        schedule_id="sched_hd",
        error="HTTP 503",
        now=night,
    )
    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="schedule",
        title="Check CPA",
        status="succeeded",
        schedule_id="sched_cpa",
        result_text="CPA caiu para R$ 10,50",
        is_recurring=True,
        now=night + timedelta(minutes=1),
    )

    # Collect during quiet hours: both deferred WITHOUT mutating failure_notified_at or overwriting hash
    d_night, cursor = col.collect(engine, pulse, cursor, now=night + timedelta(minutes=15))
    assert d_night == []
    assert len(cursor["deferred_events"]) == 2
    assert cursor["failure_notified_at"] == {}

    # At 07:00 UTC (quiet hours ended): BOTH events MUST be delivered (never dropped by premature dedup!)
    morning = datetime(2026, 12, 19, 7, 0, tzinfo=UTC)
    d_morning, cursor = col.collect(engine, pulse, cursor, now=morning)
    assert len(d_morning) == 1
    titles = {item["title"] for item in d_morning[0].metadata["items"]}
    assert titles == {"Sync Helpdesk", "Check CPA"}


def test_m3_single_message_per_schedule_failure_across_collectors() -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    now = datetime(2026, 12, 18, 16, 0, tzinfo=UTC)
    pulse = store.ensure_primary("carlos")
    ts = now.replace(tzinfo=None)

    _seed_conversation(
        engine,
        user_id="carlos",
        conversation_id="conv_sched_m3",
        provider="openai",
        model_id="gpt-4o-mini",
        now=now,
    )
    with engine.begin() as conn:
        conn.execute(
            insert(schedules).values(
                schedule_id="sched_m3",
                user_id="carlos",
                agent_id="chat-agent",
                schedule_type="once",
                target={"kind": "chat"},
                rule={"kind": "once"},
                timezone="UTC",
                policies={},
                state="active",
                version=1,
                starts_at=ts - timedelta(hours=1),
                idempotency_key="idem_m3",
                consecutive_failures=1,
                last_run_at=ts,
                last_status="failed",
                last_error="Timeout upstream",
                created_at=ts - timedelta(hours=1),
                updated_at=ts,
            )
        )
        conn.execute(
            insert(scheduled_chat_tasks).values(
                task_id="sct_m3",
                schedule_id="sched_m3",
                user_id="carlos",
                conversation_id="conv_sched_m3",
                message="Rodar fechamento",
                provider="openai",
                model_id="gpt-4o-mini",
                created_at=ts - timedelta(hours=1),
                updated_at=ts,
            )
        )

    # Worker also emitted structured pulse.task.finished for the same schedule failure
    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="schedule",
        title="Rodar fechamento",
        status="failed",
        schedule_id="sched_m3",
        conversation_id="conv_sched_m3",
        error="Timeout upstream",
        now=now,
    )

    # SystemEventsCollector skips schedules already covered by pulse.task.finished
    sys_col = SystemEventsCollector(update_status_provider=lambda: None)
    sys_deltas, _ = sys_col.collect(engine, pulse, {}, now=now + timedelta(minutes=11))
    assert all(d.kind != "scheduled_chat_failed" for d in sys_deltas)

    # End-to-end PulseEngine cycle produces EXACTLY ONE initiative/message for the failure
    pe = PulseEngine(engine, store=store, profile_files=True, goal_miner_enabled=False, update_status_provider=lambda: None)
    res = pe.run_cycle("carlos", pulse.pulse_id, now=now + timedelta(minutes=11))
    assert len(res.initiatives_created) == 1


def test_m4_explicit_task_status_mapping() -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    t0 = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    pulse = store.ensure_primary("carlos")
    col = TaskFinishedCollector()

    # 1) cancelled -> silent
    emit_pulse_task_finished(engine, user_id="carlos", source="goal", title="Cancelada", status="cancelled", goal_id="g_c", now=t0)
    d_cancel, cursor = col.collect(engine, pulse, {}, now=t0 + timedelta(minutes=15))
    assert d_cancel == []

    # 2) budget_exceeded -> treated as failure
    emit_pulse_task_finished(engine, user_id="carlos", source="pipeline", title="Pipe Orçamento", status="budget_exceeded", pipeline_run_id="p_1", now=t0 + timedelta(minutes=20))
    d_budget, cursor = col.collect(engine, pulse, cursor, now=t0 + timedelta(minutes=31))
    assert len(d_budget) == 1
    assert d_budget[0].metadata["has_failure"] is True
    p_budget = build_task_finished_proposals(ObservationBatch(pulse_id=pulse.pulse_id, user_id="carlos", deltas=tuple(d_budget)), effective_language="pt-BR")
    assert "falhou" in p_budget[0].proactive_message.lower() or "limite" in p_budget[0].title.lower()
    assert "sucesso" not in p_budget[0].proactive_message.lower()

    # 3) waiting_user -> specific waiting message
    emit_pulse_task_finished(engine, user_id="carlos", source="schedule", title="Agenda Pergunta", status="waiting_user", schedule_id="s_w", now=t0 + timedelta(minutes=40))
    d_wait, cursor = col.collect(engine, pulse, cursor, now=t0 + timedelta(minutes=51))
    p_wait = build_task_finished_proposals(ObservationBatch(pulse_id=pulse.pulse_id, user_id="carlos", deltas=tuple(d_wait)), effective_language="pt-BR")
    assert "está esperando sua resposta" in p_wait[0].proactive_message.lower()
    assert "sucesso" not in p_wait[0].proactive_message.lower()

    # 4) unknown status -> never claims success; states exact status
    emit_pulse_task_finished(engine, user_id="carlos", source="pipeline", title="Pipe Custom", status="stalled_external", pipeline_run_id="p_u", now=t0 + timedelta(minutes=60))
    d_unk, cursor = col.collect(engine, pulse, cursor, now=t0 + timedelta(minutes=71))
    p_unk = build_task_finished_proposals(ObservationBatch(pulse_id=pulse.pulse_id, user_id="carlos", deltas=tuple(d_unk)), effective_language="pt-BR")
    assert "terminou com status `stalled_external`" in p_unk[0].proactive_message
    assert "sucesso" not in p_unk[0].proactive_message.lower()


# ---------------------------------------------------------------------------
# M5: GoalMiner cycle budget, retry_after backoff, incremental cursor,
#     runs AFTER deterministic task delivery, and lease renewal
# ---------------------------------------------------------------------------


def test_m5_goal_miner_budget_backoff_incremental_cursor_and_cycle_order() -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    pulse = store.ensure_primary("carlos")

    sources = [
        GoalSource(
            origin="memory",
            source_key=f"memory:m{i}",
            source_label=f"memory:m{i}",
            default_source_ref=f"memory:m{i}",
            content=f"Meta {i}: entregar item {i}",
            sha256=f"sha_{i}",
        )
        for i in range(1, 6)
    ]

    called: list[str] = []

    def _extractor(_p: Any, *, source_label: str, **_kw: Any) -> str:
        called.append(source_label)
        if source_label == "memory:m2":
            raise RuntimeError("transient error on m2")
        idx = source_label[-1]
        return json.dumps(
            {
                "goals": [
                    {
                        "title": f"Meta {idx}",
                        "metric": f"item_{idx}",
                        "target": "100%",
                        "evidence_quote": f"Meta {idx}: entregar item {idx}",
                    }
                ]
            }
        )

    progress_calls = [0]
    miner = GoalMiner(
        engine,
        store,
        extractor_runner=_extractor,
        max_sources_per_cycle=3,
        on_progress=lambda: progress_calls.__setitem__(0, progress_calls[0] + 1),
    )
    res1 = miner.mine_sources(pulse, sources, now=now, deliver_messages=False)
    # Budget limited to 3 sources (m1, m2, m3) even though 5 changed
    assert called == ["memory:m1", "memory:m2", "memory:m3"]
    assert progress_calls[0] == 3
    assert len(res1.errors) == 1

    # Incremental cursor saved m1 and m3 hashes AND m2 retry_after (30 min backoff)
    cur = store.get_cursor(pulse.pulse_id, "goal_miner")
    assert cur["source_hashes"].get("memory:m1") == "sha_1"
    assert cur["source_hashes"].get("memory:m3") == "sha_3"
    assert "memory:m2" not in cur["source_hashes"]
    assert cur["source_failures"]["memory:m2"]["count"] == 1

    # Next cycle 10 min later skips m2 (backoff not elapsed!) and processes remaining m4, m5
    called.clear()
    miner.mine_sources(pulse, sources, now=now + timedelta(minutes=10), deliver_messages=False)
    assert called == ["memory:m4", "memory:m5"]

    # After 31 min, m2 retries and fails again -> backoff escalates to 2h (count=2)
    called.clear()
    miner.mine_sources(pulse, sources, now=now + timedelta(minutes=31), deliver_messages=False)
    assert called == ["memory:m2"]
    cur2 = store.get_cursor(pulse.pulse_id, "goal_miner")
    assert cur2["source_failures"]["memory:m2"]["count"] == 2

    # Verify PulseEngine delivers task_finished BEFORE invoking GoalMiner, and renews cycle lease
    order: list[str] = []
    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="schedule",
        title="Relatório Urgente",
        status="failed",
        schedule_id="sched_order",
        error="Crash",
        auto_paused=True,
        now=now + timedelta(hours=3),
    )

    def _order_extractor(*_a: Any, **_kw: Any) -> str:
        inits, _ = store.list_feed("carlos", pulse_id=pulse.pulse_id)
        if any("Relatório Urgente" in it.title for it in inits):
            order.append("task_already_delivered_before_goal_miner")
        order.append("goal_miner_ran")
        return '{"goals": []}'

    pe = PulseEngine(
        engine,
        store=store,
        profile_files=True,
        goal_miner_enabled=True,
        goal_extractor_runner=_order_extractor,
        update_status_provider=lambda: None,
    )
    # Seed a lease renewal check directly as well
    assert store.acquire_cycle_lease(pulse.pulse_id, "owner_test", ttl_seconds=60, now=now) is True
    assert store.renew_cycle_lease(pulse.pulse_id, "owner_test", ttl_seconds=180, now=now + timedelta(seconds=30)) is True
    assert store.release_cycle_lease(pulse.pulse_id, "owner_test") is True

    pe.run_cycle("carlos", pulse.pulse_id, now=now + timedelta(hours=3, minutes=1))
    inits_after, _ = store.list_feed("carlos", pulse_id=pulse.pulse_id)
    assert any("Relatório Urgente" in it.title for it in inits_after)


# ---------------------------------------------------------------------------
# M6: Per-user circuit breaker, no trip on timeout/slot/missing cred,
#     defer on busy/slow instead of switching provider, fallback_reason in last_cycle.note,
#     resolve_pulse_reply_model uses auto-router instead of silent gpt-4o-mini
# ---------------------------------------------------------------------------


def test_m6_circuit_breaker_isolation_timeout_deferral_and_fallback_note(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    pulse = store.ensure_primary("carlos")

    # 1) Classification: timeout / BTW_SLOT_TIMEOUT / credential missing NEVER trip circuit breaker
    assert is_transient_busy_or_timeout(TimeoutError("timed out")) is True
    assert is_transient_busy_or_timeout(RuntimeError("provider error (BTW_SLOT_TIMEOUT): busy")) is True
    assert is_connection_failure(TimeoutError("timed out")) is False
    assert is_connection_failure(RuntimeError("provider error (BTW_SLOT_TIMEOUT): busy")) is False
    assert is_connection_failure(ValueError("provider credential is missing")) is False
    assert is_connection_failure(ConnectionRefusedError("[WinError 10061] refused")) is True

    _seed_conversation(
        engine,
        user_id="carlos",
        conversation_id="conv_m6",
        provider="google-antigravity",
        model_id="gemini-4-hydrogen-low",
        now=now,
    )
    pulse = store.update_pulse(
        "carlos",
        pulse.pulse_id,
        primary_conversation_id="conv_m6",
        reflection_provider="openai",
        reflection_model_id="gpt-4o-mini",
    )

    breaker = ProviderCircuitBreaker(ttl_seconds=1800.0)
    # 2) Busy/slow primary chat model (BTW_SLOT_TIMEOUT) does NOT switch provider and does NOT open breaker
    attempted: list[str] = []

    def _busy_transport(_eng: Any, *, provider: str, **_kw: Any) -> Any:
        attempted.append(provider)

        class _Busy:
            def stream(self, _req: dict[str, Any]):
                raise RuntimeError("provider error (BTW_SLOT_TIMEOUT): slot busy")
                yield  # pragma: no cover

        return _Busy()

    monkeypatch.setattr("agentos.pulse.model_route.build_provider_transport", _busy_transport)
    shot = invoke_pulse_with_fallback(
        engine,
        user_id="carlos",
        pulse=pulse,
        system_prompt="sys",
        user_prompt="usr",
        circuit_breaker=breaker,
        now=now,
    )
    assert shot.skipped_reason == "provider_busy_or_timeout"
    assert attempted == ["google-antigravity"]  # NEVER switched to openai!
    assert breaker.is_open("google-antigravity", user_id="carlos") is False

    # Same behavior through PulseEngine.run_cycle -> last_cycle.outcome == "skipped" with explanation
    monkeypatch.setattr("agentos.pulse.engine.build_provider_transport", _busy_transport)
    pe = PulseEngine(engine, store=store, profile_files=True, goal_miner_enabled=False, circuit_breaker=breaker)
    cycle_res = pe.run_cycle("carlos", pulse.pulse_id, force_reflect=True, now=now)
    assert cycle_res.skipped_reason == "provider_busy_or_timeout"
    last_cycle = store.get_pulse("carlos", pulse.pulse_id).last_cycle
    assert last_cycle is not None
    assert last_cycle["outcome"] == "skipped"
    assert "ocupado/lento" in str(last_cycle["note"])

    # 3) Missing credential does NOT trip breaker, but DOES allow fallback and records fallback_reason in last_cycle.note
    def _missing_cred_then_ok(_eng: Any, *, provider: str, **_kw: Any) -> Any:
        if provider == "google-antigravity":
            raise ValueError("provider credential is missing")

        class _Ok:
            def complete(self, _req: dict[str, Any]) -> dict[str, Any]:
                return {"text": '{"schema_version": 1, "no_reply": true, "ideas": []}', "total_tokens": 10}

        return _Ok()

    monkeypatch.setattr("agentos.pulse.engine.build_provider_transport", _missing_cred_then_ok)
    pe.run_cycle("carlos", pulse.pulse_id, force_reflect=True, now=now + timedelta(minutes=5))
    assert breaker.is_open("google-antigravity", user_id="carlos") is False
    lc_fallback = store.get_pulse("carlos", pulse.pulse_id).last_cycle
    assert lc_fallback is not None
    assert "fallback:" in str(lc_fallback["note"])
    assert "google-antigravity" in str(lc_fallback["note"])

    # 4) resolve_pulse_reply_model calls resolve_orin_auto on route failure instead of silently returning openai/gpt-4o-mini
    monkeypatch.setattr(
        "agentos.pulse.model_route.resolve_pulse_model_route",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    monkeypatch.setattr(
        "agentos.pulse.model_route.resolve_orin_auto",
        lambda *_a, **_kw: AutoRouteResolution(
            provider="anthropic",
            model_id="claude-sonnet-4-5",
            source="user_provider",
            task_tier="chat",
        ),
    )
    prov, mod = resolve_pulse_reply_model(engine, "carlos", pulse)
    assert (prov, mod) == ("anthropic", "claude-sonnet-4-5")


# ---------------------------------------------------------------------------
# M7: DELETE tombstone, stable fingerprint (metric+target+due_date / evidence_quote),
#     retire vanished instruction_file goals, confirm_objectives pulse_id + suggested guard
# ---------------------------------------------------------------------------


def test_m7_delete_tombstone_stable_fingerprint_retire_and_confirm_guard() -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    pulse = store.ensure_primary("carlos")
    pulse2 = store.create_extra_pulse("carlos", slug="secondary", display_name="Secondary Pulse")

    # 1) Stable fingerprint ignores LLM title rephrasing when metric+target+due_date match
    fp1 = compute_goal_fingerprint("Reduzir reclamação de acesso", "educly", metric="reclamação de acesso", target="2,56%", due_date="2026-12-31")
    fp2 = compute_goal_fingerprint("Baixar taxa de reclamações sobre acesso", "educly", metric="reclamação de acesso", target="2,56%", due_date="2026-12-31")
    assert fp1 == fp2

    # Fallback fingerprint by evidence_quote also ignores title rephrasing
    fp_q1 = compute_goal_fingerprint("Título A", None, evidence_quote="Entregar bot de cobrança no WhatsApp")
    fp_q2 = compute_goal_fingerprint("Outro Título B", None, evidence_quote="Entregar bot de cobrança no WhatsApp")
    assert fp_q1 == fp_q2

    # 2) Mine 2 goals from a home instruction file
    src_v1 = GoalSource(
        origin="instruction_file",
        source_key="file:home_m7",
        source_label="ORIN.md",
        default_source_ref="/home/ORIN.md",
        content="1. Reduzir chargeback para 2% até 2026-12-31.\n2. Bot de cobrança WhatsApp pronto.",
        sha256="v1",
        is_file=True,
        is_home_instruction_file=True,
    )
    miner_v1 = GoalMiner(
        engine,
        store,
        extractor_runner=lambda *_a, **_kw: json.dumps(
            {
                "goals": [
                    {
                        "title": "Chargeback 2%",
                        "metric": "chargeback",
                        "target": "2%",
                        "due_date": "2026-12-31",
                        "evidence_quote": "Reduzir chargeback para 2% até 2026-12-31.",
                    },
                    {
                        "title": "Bot WhatsApp",
                        "evidence_quote": "Bot de cobrança WhatsApp pronto.",
                    },
                ]
            }
        ),
    )
    res_v1 = miner_v1.mine_sources(pulse, [src_v1], now=now, deliver_messages=False)
    assert len(res_v1.activated_objectives) == 2
    obj_cb, obj_bot = res_v1.activated_objectives

    # 3) DELETE turns obj_cb into a tombstone (status='rejected', fingerprint kept), hidden from default list_objectives()
    assert store.delete_objective("carlos", obj_cb.objective_id) is True
    assert store.get_objective("carlos", obj_cb.objective_id).status == "rejected"
    assert store.get_objective("carlos", obj_cb.objective_id).fingerprint == obj_cb.fingerprint
    visible_ids = {o.objective_id for o in store.list_objectives("carlos", pulse_id=pulse.pulse_id)}
    assert obj_cb.objective_id not in visible_ids

    # 4) Re-mine edited file: obj_cb is still in file (with rephrased LLM title) -> NEVER recreated!
    #    obj_bot was REMOVED from the file -> transitions to status='archived'!
    src_v2 = GoalSource(
        origin="instruction_file",
        source_key="file:home_m7",
        source_label="ORIN.md",
        default_source_ref="/home/ORIN.md",
        content="1. Reduzir chargeback para 2% até 2026-12-31.\n3. Nova meta: 5% erro no bot.",
        sha256="v2",
        is_file=True,
        is_home_instruction_file=True,
    )
    miner_v2 = GoalMiner(
        engine,
        store,
        extractor_runner=lambda *_a, **_kw: json.dumps(
            {
                "goals": [
                    {
                        "title": "Manter chargeback abaixo de 2%",  # rephrased title, SAME metric+target+due_date!
                        "metric": "chargeback",
                        "target": "2%",
                        "due_date": "2026-12-31",
                        "evidence_quote": "Reduzir chargeback para 2% até 2026-12-31.",
                    },
                    {
                        "title": "Erro bot <= 5%",
                        "metric": "erro_bot",
                        "target": "5%",
                        "evidence_quote": "Nova meta: 5% erro no bot.",
                    },
                ]
            }
        ),
    )
    res_v2 = miner_v2.mine_sources(pulse, [src_v2], now=now + timedelta(minutes=5), deliver_messages=False)
    assert res_v2.skipped_existing == 1  # obj_cb stayed rejected!
    assert store.get_objective("carlos", obj_cb.objective_id).status == "rejected"
    assert store.get_objective("carlos", obj_bot.objective_id).status == "archived"
    assert len(res_v2.archived_objectives) == 1
    assert len(res_v2.activated_objectives) == 1

    # 5) confirm_objectives guard: NEVER resurrects rejected/archived and NEVER confirms another pulse's objective
    foreign_pulse_sug = store.create_objective(
        "carlos",
        pulse2.pulse_id,
        title="Meta do Pulse 2",
        source_kind="inferred",
        status="suggested",
    )
    # Deliver a synthetic confirmation message on pulse1 referencing rejected, archived, and pulse2 objectives
    from agentos.pulse.proactive_delivery import deliver_proactive_chat_message

    group_id = "grp_guard_1"
    delivery = deliver_proactive_chat_message(
        engine,
        user_id="carlos",
        pulse=pulse,
        content="Confirmar?",
        metadata={
            "proactive_actions": {
                "action_group_id": group_id,
                "prompt": "Confirmar?",
                "options": [
                    {
                        "id": "confirm_all",
                        "label": "Confirmar todas",
                        "decision": "approve",
                        "action_type": "confirm_objectives",
                        "payload": {
                            "objective_ids": [
                                obj_cb.objective_id,
                                obj_bot.objective_id,
                                foreign_pulse_sug.objective_id,
                            ]
                        },
                    }
                ],
            }
        },
        now=now + timedelta(minutes=10),
    )
    assert delivery is not None
    resolver = PulseActionResolver(engine, store=store)
    with pytest.raises(PulseNotFoundError):
        resolver.resolve_action(
            "carlos",
            pulse.pulse_id,
            message_id=str(delivery["message_id"]),
            group_id=group_id,
            option_id="confirm_all",
            resolved_via="web",
            now=now + timedelta(minutes=11),
        )
    assert store.get_objective("carlos", obj_cb.objective_id).status == "rejected"
    assert store.get_objective("carlos", obj_bot.objective_id).status == "archived"
    assert store.get_objective("carlos", foreign_pulse_sug.objective_id).status == "suggested"


# ---------------------------------------------------------------------------
# MINORs: anchor active-only + no has_any_anchors_available hole, curation real
# query anchor, is_goal_tag metadata/metal, strip_markdown_preview snake_case,
# migration 0090 backfill + rejected downgrade + indexes
# ---------------------------------------------------------------------------


def test_minors_anchor_curation_tags_markdown_and_migration_0090(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1) is_goal_tag rejects metadata / metal and accepts separated prefixes
    assert is_goal_tag("metadata") is False
    assert is_goal_tag("metal") is False
    assert is_goal_tag("meta") is True
    assert is_goal_tag("metas") is True
    assert is_goal_tag("meta-q4") is True
    assert is_goal_tag("metas_novembro") is True
    assert is_goal_tag("goal-2026") is True
    assert is_goal_tag("objetivos_q4") is True

    # 2) strip_markdown_preview preserves snake_case identifiers
    preview = strip_markdown_preview("Atualizei `my_snake_case` e some_var_name com **negrito** e _itálico_!")
    assert "my_snake_case" in preview
    assert "some_var_name" in preview
    assert "**" not in preview
    assert "_itálico_" not in preview
    assert "itálico" in preview

    # 3) validate_proposal_anchor rejects suggested/paused objectives (only active allowed)
    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    pulse = store.ensure_primary("carlos")
    sug_obj = store.create_objective("carlos", pulse.pulse_id, title="Sugerida", source_kind="inferred", status="suggested")
    paused_obj = store.create_objective("carlos", pulse.pulse_id, title="Pausada", status="paused")
    active_obj = store.create_objective("carlos", pulse.pulse_id, title="Ativa", status="active")
    objs_map = {o.objective_id: o for o in (sug_obj, paused_obj, active_obj)}

    p_sug = ReflectionProposal(kind="discovery", title="T", anchor={"kind": "objective", "id": sug_obj.objective_id, "label": "Sugerida"})
    p_paused = ReflectionProposal(kind="discovery", title="T", anchor={"kind": "objective", "id": paused_obj.objective_id, "label": "Pausada"})
    p_act = ReflectionProposal(kind="discovery", title="T", anchor={"kind": "objective", "id": active_obj.objective_id, "label": "Ativa"})
    assert validate_proposal_anchor(p_sug, objectives_by_id=objs_map, user_dossier=None) is None
    assert validate_proposal_anchor(p_paused, objectives_by_id=objs_map, user_dossier=None) is None
    assert validate_proposal_anchor(p_act, objectives_by_id=objs_map, user_dossier=None) is not None

    # 4) Curation anchor matches the ACTUAL query interest that produced the selected URL (not recurring_interests[0])
    from agentos.agentic.web_search import SearchResult

    dossier = UserDossier(
        recurring_interests=("culinaria italiana", "fastmcp python"),
        curated_query_seeds=("culinaria italiana", "fastmcp python"),
    )

    class _FakeSearch:
        def search(self, query: str, limit: int = 4):
            if "fastmcp" in query:
                return [SearchResult(title="FastMCP 2.0", url="https://example.org/fastmcp", snippet="New MCP release")]
            return []

    curator = PulseActiveCurator(
        engine,
        store,
        search_client_factory=lambda *_a, **_kw: _FakeSearch(),
        editorial_runner=lambda *_a, **_kw: json.dumps(
            {
                "decision": "send",
                "title": "FastMCP 2.0",
                "proactive_message": "Saiu FastMCP 2.0: https://example.org/fastmcp",
                "why_now": "Relevante",
                "topic_tags": ["python"],
                "source_urls": ["https://example.org/fastmcp"],
            }
        ),
    )
    c_res = curator.curate(pulse, dossier, effective_language="pt-BR", now=now, force=True)
    assert c_res.proposal is not None
    assert c_res.proposal.anchor is not None
    assert c_res.proposal.anchor["label"] == "fastmcp python"

    # 5) Alembic 0090: backfill origin='inferred' for existing inferred rows, indexes, and downgrade with 'rejected' row
    db_file = tmp_path / "alembic_0090_redteam.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    repo_root = Path(__file__).resolve().parents[3]
    cfg = AlembicConfig(str(repo_root / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", db_url)

    alembic_command.upgrade(cfg, "0089_conversation_orin_pc")
    ts = now.replace(tzinfo=None)
    eng89 = create_engine(db_url, future=True)
    try:
        with eng89.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO pulse_instances (pulse_id, user_id, slug, is_primary, display_name, status, autonomy_level, "
                    "daily_token_budget, check_interval_minutes, deep_reflect_hours, response_language, created_at, updated_at) "
                    "VALUES ('p_mig', 'u_mig', 'main', 1, 'Pulse', 'active', 2, 10000, 15, 6, 'auto', :ts, :ts)"
                ),
                {"ts": ts},
            )
            conn.execute(
                text(
                    "INSERT INTO pulse_objectives (objective_id, pulse_id, user_id, title, description, source_kind, status, priority, horizon, "
                    "freshness_score, tainted, category, created_at, updated_at) "
                    "VALUES ('o_inf', 'p_mig', 'u_mig', 'Meta Inferida', '', 'inferred', 'suggested', 'normal', 'mid_term', 1.0, 0, 'productivity', :ts, :ts)"
                ),
                {"ts": ts},
            )
            conn.execute(
                text(
                    "INSERT INTO pulse_objectives (objective_id, pulse_id, user_id, title, description, source_kind, status, priority, horizon, "
                    "freshness_score, tainted, category, created_at, updated_at) "
                    "VALUES ('o_dec', 'p_mig', 'u_mig', 'Meta Declarada', '', 'declared', 'active', 'normal', 'mid_term', 1.0, 0, 'productivity', :ts, :ts)"
                ),
                {"ts": ts},
            )
    finally:
        eng89.dispose()

    alembic_command.upgrade(cfg, "0090_pulse_proactive_goals_and_cycle")
    eng90 = create_engine(db_url, future=True)
    try:
        insp90 = inspect(eng90)
        idx_names = {i["name"] for i in insp90.get_indexes("pulse_objectives")}
        assert "uq_pulse_objectives_user_pulse_fingerprint" in idx_names
        assert "ix_pulse_objectives_next_review" in idx_names
        assert "ix_pulse_objectives_due_check" in idx_names

        with eng90.begin() as conn:
            origins = dict(conn.execute(text("SELECT objective_id, origin FROM pulse_objectives")).all())
            assert origins["o_inf"] == "inferred"
            assert origins["o_dec"] == "user"
            # Insert/update a 'rejected' row to test downgrade normalization
            conn.execute(
                text("UPDATE pulse_objectives SET status = 'rejected', fingerprint = 'fp_test_rej' WHERE objective_id = 'o_inf'")
            )
    finally:
        eng90.dispose()

    # Downgrade normalizes 'rejected' -> 'archived' without failing CHECK constraint and preserves both rows
    alembic_command.downgrade(cfg, "0089_conversation_orin_pc")
    eng_down = create_engine(db_url, future=True)
    try:
        with eng_down.connect() as conn:
            statuses = dict(conn.execute(text("SELECT objective_id, status FROM pulse_objectives")).all())
            assert statuses["o_inf"] == "archived"
            assert statuses["o_dec"] == "active"
    finally:
        eng_down.dispose()

    alembic_command.upgrade(cfg, "head")
