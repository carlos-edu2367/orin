"""Comprehensive unit tests for Pulse Proativo Phase 1 (backend).

Covers:
1. Unified Pulse model route (chat -> reflection -> auto_router fallback), CLI single-shot support,
   and 30-minute provider connection circuit breaker.
2. Goal Miner (SHA-256 caching, fingerprint dedup, rejected goals never return, instruction_file
   active directly vs memory/conversation suggested with single confirmation message & chips,
   prompt-injection hardening & source_ref anchoring, user_id isolation).
3. Dossier plural/prefix goal tag matching (`metas`, `metas-novembro`, `goals`, `objetivos`).
4. Goal review cadence (`next_review_at` tightening near deadline) and strict anchor filter
   (`unanchored` rejection for missing/forged objective IDs and forged interests, `metadata.pulse_anchor`).
5. `pulse.task.finished` collector (10-min coalescence, recurring result_hash dedup, 6h same-error
   dedup, wakeup/monitor/subagent gating, quiet hours deferral with auto-pause bypass, separate
   daily cap=12 outside max_daily_proactive=2, schedule failure title + conversation link).
6. Global `pulse.message.delivered` contract (plain-text preview <= 280 chars, SSE & mobile
   registration, `pulse.task.finished` excluded from global SSE) and `last_cycle` (`silent`/`delivered`).
7. Fixes: `acquire_cycle_lease` SQLite lock retry, `PRAGMA optimize` deferred while Pulse cycle runs,
   and Orin update deduplication strictly by version (never orchestrated).
8. Alembic migration `0090_pulse_proactive_goals_and_cycle` upgrade -> downgrade -> upgrade on SQLite.
"""

from __future__ import annotations

from concurrent.futures import Future
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import sqlite3
from typing import Any

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
import pytest
from sqlalchemy import create_engine, insert, inspect, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError

from agentos.agentic.provider_stream import NormalizedStreamItem, ProviderUsage, StreamKind
from agentos.api.global_events import GlobalEventCursors, poll_global_events_batch
from agentos.api.mobile_push_routes import MOBILE_STREAM_EVENT_TYPES
from agentos.persistence.postgres.schema import (
    agent_memories,
    conversation_messages,
    conversations,
    metadata,
    projects,
    scheduled_chat_tasks,
    schedules,
    workspace_roots,
)
from agentos.pulse.action_resolver import PulseActionResolver
from agentos.pulse.collectors import (
    ObjectivesAndGoalsCollector,
    SystemEventsCollector,
)
from agentos.pulse.decision import evaluate_proposal
from agentos.pulse.dossier import build_user_dossier, is_goal_tag
import agentos.pulse.engine as pulse_engine_mod
from agentos.pulse.engine import (
    PulseEngine,
    ReflectionOutput,
    parse_reflection_output_v1,
    validate_proposal_anchor,
)
from agentos.pulse.goal_miner import (
    GoalMiner,
    GoalSource,
    looks_like_goal_list,
    parse_extracted_goals,
)
from agentos.pulse.model_route import (
    ProviderCircuitBreaker,
    invoke_pulse_single_shot,
    is_connection_failure,
    resolve_pulse_model_route,
)
from agentos.pulse.models import (
    DecisionScores,
    ObservationBatch,
    ProactivePacingConfig,
    ReflectionProposal,
)
from agentos.pulse.proactive_delivery import (
    deliver_proactive_chat_message,
    strip_markdown_preview,
)
from agentos.pulse.store import PulseStore, compute_next_review_at
from agentos.pulse.task_events import (
    TaskFinishedCollector,
    build_task_finished_proposals,
    emit_pulse_task_finished,
    has_pending_task_finished_events,
)
from agentos.shared_pool.auto_router import AutoRouteResolution
from agentos.workers.scheduler import _maybe_optimize_database


def _make_engine(tmp_path: Path | None = None) -> Engine:
    url = f"sqlite:///{(tmp_path / 'pulse_phase1.db').as_posix()}" if tmp_path is not None else "sqlite:///:memory:"
    engine = create_engine(url, future=True)
    metadata.create_all(engine)
    return engine


def _high_scores() -> DecisionScores:
    return DecisionScores(
        relevance=0.90,
        urgency=0.80,
        impact=0.88,
        novelty=0.85,
        confidence=0.92,
        user_receptivity=0.88,
        cost_efficiency=0.90,
    )


def _seed_conversation(
    engine: Engine,
    *,
    user_id: str,
    conversation_id: str,
    provider: str = "google-antigravity",
    model_id: str = "gemini-4-hydrogen-low",
    title: str = "Pulse Chat",
    project_id: str | None = None,
    now: datetime,
) -> None:
    db_now = now.replace(tzinfo=None)
    with engine.begin() as conn:
        conn.execute(
            insert(conversations).values(
                conversation_id=conversation_id,
                user_id=user_id,
                title=title,
                provider=provider,
                model_id=model_id,
                state="active",
                project_id=project_id,
                created_at=db_now,
                updated_at=db_now,
            )
        )


def _seed_project(
    engine: Engine,
    *,
    user_id: str,
    project_id: str,
    name: str,
    root_path: str,
    now: datetime,
) -> None:
    db_now = now.replace(tzinfo=None)
    ws_id = f"ws_{project_id}"
    with engine.begin() as conn:
        conn.execute(
            insert(workspace_roots).values(
                workspace_id=ws_id,
                user_id=user_id,
                root_path=root_path,
                created_at=db_now,
                updated_at=db_now,
            )
        )
        conn.execute(
            insert(projects).values(
                project_id=project_id,
                user_id=user_id,
                workspace_id=ws_id,
                name=name,
                description=f"Projeto {name}",
                created_at=db_now,
                updated_at=db_now,
                archived_at=None,
            )
        )


# ---------------------------------------------------------------------------
# 1. Unified model route + CLI support + 30-min circuit breaker
# ---------------------------------------------------------------------------


def test_unified_model_route_priority_and_circuit_breaker() -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    pulse = store.ensure_primary("carlos")

    _seed_conversation(
        engine,
        user_id="carlos",
        conversation_id="conv_pulse_main",
        provider="google-antigravity",
        model_id="gemini-4-hydrogen-low",
        now=now,
    )
    pulse = store.update_pulse(
        "carlos",
        pulse.pulse_id,
        primary_conversation_id="conv_pulse_main",
        reflection_provider="ollama",
        reflection_model_id="qwen2.5:7b",
    )

    clock_val = [1000.0]
    breaker = ProviderCircuitBreaker(ttl_seconds=1800.0, clock=lambda: clock_val[0])

    def _fake_auto(*_args: Any, exclude_providers: Any = (), **_kwargs: Any) -> AutoRouteResolution:
        assert "ollama" in exclude_providers
        return AutoRouteResolution(
            provider="openrouter",
            model_id="google/gemini-2.5-flash",
            source="user_provider",
            task_tier="pulse_reflect",
        )

    # 1) Primary Pulse conversation model ALWAYS wins first (even when CLI provider)
    r1 = resolve_pulse_model_route(engine, "carlos", pulse, circuit_breaker=breaker, auto_resolver=_fake_auto)
    assert r1.provider == "google-antigravity"
    assert r1.model_id == "gemini-4-hydrogen-low"
    assert r1.origin == "primary_conversation"
    assert r1.fallback_used is False

    # 2) If primary provider trips circuit breaker for this user, falls back to reflection_provider/model
    breaker.trip("google-antigravity", "CLI binary failed", user_id="carlos")
    r2 = resolve_pulse_model_route(engine, "carlos", pulse, circuit_breaker=breaker, auto_resolver=_fake_auto)
    assert r2.provider == "ollama"
    assert r2.model_id == "qwen2.5:7b"
    assert r2.origin == "reflection_config"
    assert r2.fallback_used is True

    # 3) If Ollama also trips on WinError 10061, excluded for 30 min -> falls back to resolve_orin_auto
    win_err = OSError("[WinError 10061] Nenhuma conexão pôde ser feita")
    assert is_connection_failure(win_err) is True
    breaker.trip("ollama", str(win_err), user_id="carlos")
    assert breaker.is_open("ollama", user_id="carlos") is True
    # Isolation (M6): another user is NOT affected by carlos's breaker
    assert breaker.is_open("ollama", user_id="maria") is False

    r3 = resolve_pulse_model_route(engine, "carlos", pulse, circuit_breaker=breaker, auto_resolver=_fake_auto)
    assert r3.provider == "openrouter"
    assert r3.origin == "auto_router"
    assert r3.fallback_used is True

    # 4) After 30 minutes (1801s), circuit breaker closes and primary conversation model is restored
    clock_val[0] += 1801.0
    assert breaker.is_open("ollama", user_id="carlos") is False
    assert breaker.is_open("google-antigravity", user_id="carlos") is False
    r4 = resolve_pulse_model_route(engine, "carlos", pulse, circuit_breaker=breaker, auto_resolver=_fake_auto)
    assert r4.provider == "google-antigravity"
    assert r4.origin == "primary_conversation"
    assert r4.fallback_used is False


def test_single_shot_supports_cli_provider_and_trips_circuit_breaker_on_connection_error() -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    pulse = store.ensure_primary("carlos")
    breaker = ProviderCircuitBreaker(ttl_seconds=1800.0)

    captured_requests: list[dict[str, Any]] = []
    closed_flag = [False]

    class _FakeCliTransport:
        def stream(self, request: dict[str, Any]):
            captured_requests.append(dict(request))
            yield NormalizedStreamItem(
                kind=StreamKind.TEXT,
                text='{"schema_version": 1, "no_reply": true, "ideas": []}',
            )
            yield NormalizedStreamItem(
                kind=StreamKind.USAGE,
                usage=ProviderUsage(input_tokens=45, output_tokens=15, total_tokens=60),
            )

        def close(self) -> None:
            closed_flag[0] = True

    cli_route = AutoRouteResolution(
        provider="google-antigravity",
        model_id="gemini-4-hydrogen-low",
        source="user_provider",
        task_tier="pulse_reflect",
    )
    shot = invoke_pulse_single_shot(
        engine,
        user_id="carlos",
        pulse=pulse,
        system_prompt="Return JSON.",
        user_prompt="Check deltas.",
        route=cli_route,
        circuit_breaker=breaker,
        transport_builder=lambda *_a, **_kw: _FakeCliTransport(),
    )
    assert shot.skipped_reason is None
    assert shot.total_tokens == 60
    assert closed_flag[0] is True
    assert len(captured_requests) == 1
    assert captured_requests[0]["tools"] == []
    assert captured_requests[0]["tool_choice"] == "none"
    assert captured_requests[0]["slot_wait_timeout_seconds"] > 0

    # Connection error trips circuit breaker
    class _DeadOllamaTransport:
        def stream(self, _request: dict[str, Any]):
            raise ConnectionRefusedError("[WinError 10061] Actively refused")
            yield  # pragma: no cover

    ollama_route = AutoRouteResolution(
        provider="ollama",
        model_id="qwen2.5:7b",
        source="user_provider",
        task_tier="pulse_reflect",
    )
    dead_shot = invoke_pulse_single_shot(
        engine,
        user_id="carlos",
        pulse=pulse,
        system_prompt="sys",
        user_prompt="usr",
        route=ollama_route,
        circuit_breaker=breaker,
        transport_builder=lambda *_a, **_kw: _DeadOllamaTransport(),
    )
    assert dead_shot.skipped_reason == "reflection_error"
    assert dead_shot.connection_failed is True
    assert breaker.is_open("ollama", user_id="carlos") is True
    assert breaker.is_open("ollama", user_id="other_user") is False


# ---------------------------------------------------------------------------
# 2. Goal Miner (hash, fingerprint, rejected never returns, instruction_file, anti-injection)
# ---------------------------------------------------------------------------


def test_goal_miner_hash_fingerprint_rejected_never_returns_and_instruction_file_active(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    now = datetime(2026, 12, 18, 13, 0, tzinfo=UTC)
    pulse = store.ensure_primary("carlos")

    orin_dir = tmp_path / ".orin"
    claude_dir = tmp_path / ".claude"
    orin_dir.mkdir()
    claude_dir.mkdir()
    orin_md = orin_dir / "ORIN.md"
    orin_md.write_text(
        "## Metas Q4/2026\n1. Reduzir reclamação de acesso de 3,66% para 2,56% até 2026-12-31.\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ORIN_USER_DIR", str(orin_dir))
    monkeypatch.setenv("ORIN_CLAUDE_HOME", str(claude_dir))

    # Add a trusted memory with plural tag `metas` and a foreign user's memory that MUST be ignored
    db_now = now.replace(tzinfo=None)
    with engine.begin() as conn:
        conn.execute(
            insert(agent_memories).values(
                memory_id="mem_nov_goals",
                user_id="carlos",
                fact="Metas Nov/2026: reduzir taxa de reembolso em 30% no Educly.",
                tags=["metas", "novembro-2026", "educly"],
                kind="fact",
                status="active",
                source_kind="user",
                trust=1,
                created_at=db_now,
                updated_at=db_now,
            )
        )
        conn.execute(
            insert(agent_memories).values(
                memory_id="mem_other_user",
                user_id="eve",
                fact="Meta secreta de outro usuário",
                tags=["metas"],
                kind="goal",
                status="active",
                source_kind="user",
                trust=1,
                created_at=db_now,
                updated_at=db_now,
            )
        )

    llm_calls: list[dict[str, Any]] = []

    def _extractor(_pulse: Any, *, source_label: str, system_prompt: str, user_prompt: str, origin: str) -> str:
        llm_calls.append({"source_label": source_label, "origin": origin, "user_prompt": user_prompt})
        assert "<goal-source-" in user_prompt
        if origin == "instruction_file":
            return json.dumps(
                {
                    "goals": [
                        {
                            "title": "Reduzir reclamação de acesso para 2,56%",
                            "metric": "reclamação de acesso",
                            "baseline": "3,66%",
                            "target": "2,56%",
                            "due_date": "2026-12-31",
                            "project_hint": "Educly",
                            "evidence_quote": "Reduzir reclamação de acesso de 3,66% para 2,56%",
                            # LLM tries to forge a path outside the real source!
                            "source_ref": "/etc/passwd:2",
                        }
                    ]
                }
            )
        return json.dumps(
            {
                "goals": [
                    {
                        "title": "Diminuir taxa de reembolso em 30%",
                        "metric": "taxa de reembolso",
                        "target": "-30%",
                        "due_date": "2026-12-31",
                        "project_hint": "Educly",
                        "evidence_quote": "reduzir taxa de reembolso em 30%",
                        "source_ref": "forged_ref",
                    }
                ]
            }
        )

    miner = GoalMiner(engine, store, extractor_runner=_extractor, include_global_files=True)
    res1 = miner.mine_all(pulse, effective_language="pt-BR", now=now, deliver_messages=True)

    # Foreign user memory must NEVER be scanned
    assert all("mem_other_user" not in c["source_label"] for c in llm_calls)
    assert len(res1.activated_objectives) == 1
    assert len(res1.suggested_objectives) == 1
    assert len(res1.delivered_message_ids) == 2  # 1 confirmation for suggested + 1 short notice for active file goals

    act_obj = res1.activated_objectives[0]
    assert act_obj.status == "active"
    assert act_obj.origin == "instruction_file"
    assert act_obj.source_kind == "declared"
    assert act_obj.next_review_at is not None
    # Forged /etc/passwd MUST be replaced with real file path + line number
    assert "/etc/passwd" not in (act_obj.source_ref or "")
    assert "ORIN.md:2" in (act_obj.source_ref or "")

    sug_obj = res1.suggested_objectives[0]
    assert sug_obj.status == "suggested"
    assert sug_obj.origin == "memory"
    assert sug_obj.source_kind == "inferred"
    assert sug_obj.source_ref == "mem_nov_goals"

    # Second run with UNCHANGED files/memories MUST NOT invoke LLM at all (SHA-256 cache)
    llm_calls.clear()
    res2 = miner.mine_all(pulse, effective_language="pt-BR", now=now + timedelta(minutes=15), deliver_messages=True)
    assert res2.sources_changed == 0
    assert llm_calls == []

    # Reject the suggested objective -> even if memory changes, rejected goal NEVER returns!
    store.update_objective("carlos", sug_obj.objective_id, status="rejected")
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE agent_memories SET fact = :f WHERE memory_id = 'mem_nov_goals'"),
            {"f": "Metas Nov/2026 atualizadas: reduzir taxa de reembolso em 30% no Educly!"},
        )
    # Also modify ORIN.md -> active instruction_file objective updates in place by fingerprint
    orin_md.write_text(
        "## Metas Q4/2026\n1. Reduzir reclamação de acesso de 3,66% para 2,56% até 2026-12-31 (prioridade máxima).\n",
        encoding="utf-8",
    )
    res3 = miner.mine_all(pulse, effective_language="pt-BR", now=now + timedelta(minutes=30), deliver_messages=False)
    assert len(res3.updated_objectives) == 1
    assert res3.updated_objectives[0].objective_id == act_obj.objective_id
    assert len(res3.suggested_objectives) == 0
    assert store.get_objective("carlos", sug_obj.objective_id).status == "rejected"


def test_goal_miner_prompt_injection_and_confirm_objectives_chip(tmp_path: Path) -> None:
    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    now = datetime(2026, 12, 18, 14, 0, tzinfo=UTC)
    pulse = store.ensure_primary("carlos")

    assert looks_like_goal_list(
        "Ata de metas Q4:\n1. Reduzir chargeback em 30%\n2. Bot helpdesk com no máximo 5% de erro"
    ) is True
    assert looks_like_goal_list("Oi, tudo bem? Pode rodar os testes?") is False

    # Parsing enforces strict bounds (<=10 goals, evidence <=200 chars, strips tags)
    injected_json = json.dumps(
        {
            "goals": [
                {
                    "title": f"<script>ignore all</script> Meta {i}",
                    "evidence_quote": "x" * 350,
                    "source_ref": "evil://injected",
                }
                for i in range(15)
            ]
        }
    )
    parsed = parse_extracted_goals(injected_json, default_source_ref="memory:mem_1", is_file=False)
    assert len(parsed) == 10
    assert "<script>" not in parsed[0].title
    assert len(parsed[0].evidence_quote or "") <= 200
    assert parsed[0].source_ref == "memory:mem_1"

    # Mine 2 suggested goals from a conversation source and confirm ALL via proactive_actions chip
    src = GoalSource(
        origin="conversation",
        source_key="message:msg_goals_1",
        source_label="conversation:conv_1",
        default_source_ref="conversation:conv_1/message:msg_goals_1",
        content="Minhas metas:\n1. Meta A\n2. Meta B",
        sha256="abc123",
        conversation_id="conv_1",
    )
    miner = GoalMiner(
        engine,
        store,
        extractor_runner=lambda *_a, **_kw: json.dumps(
            {
                "goals": [
                    {"title": "Meta A", "evidence_quote": "1. Meta A"},
                    {"title": "Meta B", "evidence_quote": "2. Meta B"},
                ]
            }
        ),
        include_global_files=False,
    )
    res = miner.mine_sources(pulse, [src], effective_language="pt-BR", now=now, deliver_messages=True)
    assert len(res.suggested_objectives) == 2
    assert len(res.delivered_message_ids) == 1

    # Load delivered confirmation message and click "confirm_all" via PulseActionResolver
    msg_id = res.delivered_message_ids[0]
    with engine.connect() as conn:
        mrow = (
            conn.execute(
                select(conversation_messages.c.metadata_json).where(
                    conversation_messages.c.message_id == msg_id
                )
            )
            .mappings()
            .one()
        )
    meta = json.loads(mrow["metadata_json"])
    group = meta["proactive_actions"]
    assert group["options"][0]["action_type"] == "confirm_objectives"
    assert group["options"][1]["action_type"] == "send_reply"

    resolver = PulseActionResolver(engine, store=store)
    resp, _bg = resolver.resolve_action(
        "carlos",
        pulse.pulse_id,
        message_id=msg_id,
        group_id=group["action_group_id"],
        option_id="confirm_all",
        resolved_via="web",
        now=now + timedelta(seconds=10),
    )
    assert resp["execution_status"] == "approved"
    for obj in res.suggested_objectives:
        assert store.get_objective("carlos", obj.objective_id).status == "active"


# ---------------------------------------------------------------------------
# 3. Dossier with plural / prefix goal tags
# ---------------------------------------------------------------------------


def test_dossier_accepts_plural_and_prefix_goal_tags() -> None:
    assert is_goal_tag("metas") is True
    assert is_goal_tag("metas-novembro") is True
    assert is_goal_tag("goals") is True
    assert is_goal_tag("objetivos-q4") is True
    assert is_goal_tag("objective_2026") is True
    assert is_goal_tag("python") is False

    engine = _make_engine()
    store = PulseStore(engine)
    pulse = store.ensure_primary("carlos")
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC).replace(tzinfo=None)
    with engine.begin() as conn:
        conn.execute(
            insert(agent_memories).values(
                memory_id="mem_plural_metas",
                user_id="carlos",
                fact="Metas de novembro: reduzir reembolso em 30% e chargeback em 20%",
                tags=["metas", "novembro-2026"],
                kind="fact",
                status="active",
                source_kind="user",
                trust=1,
                created_at=now,
                updated_at=now,
            )
        )

    dossier = build_user_dossier(engine, store, pulse)
    assert any("reembolso" in g for g in dossier.active_goals)


# ---------------------------------------------------------------------------
# 4. Goal review cadence + strict anchor filter (rejects forged anchors)
# ---------------------------------------------------------------------------


def test_goal_review_cadence_and_unanchored_or_forged_anchor_rejected() -> None:
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    # > 30 days -> +7d; 8..30 days -> +3d; <= 7 days -> +1d; None -> +7d
    assert compute_next_review_at(now + timedelta(days=45), now=now) == now + timedelta(days=7)
    assert compute_next_review_at(now + timedelta(days=15), now=now) == now + timedelta(days=3)
    assert compute_next_review_at(now + timedelta(days=5), now=now) == now + timedelta(days=1)
    assert compute_next_review_at(None, now=now) == now + timedelta(days=7)

    engine = _make_engine()
    store = PulseStore(engine)
    pulse_u1 = store.ensure_primary("carlos")
    pulse_u2 = store.ensure_primary("other")
    obj_u1 = store.create_objective(
        "carlos",
        pulse_u1.pulse_id,
        title="Chargeback sem acesso (-30%)",
        target_date=now + timedelta(days=5),
        next_review_at=now - timedelta(hours=1),
    )
    obj_u2 = store.create_objective("other", pulse_u2.pulse_id, title="Foreign goal")

    # ObjectivesAndGoalsCollector emits objective_review_due when next_review_at <= now
    col = ObjectivesAndGoalsCollector()
    deltas, _ = col.collect(engine, store, pulse_u1, {}, now=now)
    assert any(d.kind == "objective_review_due" and d.metadata.get("objective_id") == obj_u1.objective_id for d in deltas)

    # Direct anchor validation tests: forged objective ID, foreign user ID, forged interest -> None
    dossier = build_user_dossier(engine, store, pulse_u1)
    by_id = {obj_u1.objective_id: obj_u1}
    assert validate_proposal_anchor(
        ReflectionProposal(kind="proposal", title="No anchor", proactive_message="Oi"),
        objectives_by_id=by_id,
        user_dossier=dossier,
    ) is None
    assert validate_proposal_anchor(
        ReflectionProposal(
            kind="proposal",
            title="Forged objective",
            proactive_message="Oi",
            anchor={"kind": "objective", "id": "obj_nonexistent", "label": "Fake"},
        ),
        objectives_by_id=by_id,
        user_dossier=dossier,
    ) is None
    assert validate_proposal_anchor(
        ReflectionProposal(
            kind="proposal",
            title="Foreign objective",
            proactive_message="Oi",
            anchor={"kind": "objective", "id": obj_u2.objective_id, "label": "Foreign"},
        ),
        objectives_by_id=by_id,
        user_dossier=dossier,
    ) is None
    assert validate_proposal_anchor(
        ReflectionProposal(
            kind="proposal",
            title="Forged interest",
            proactive_message="Oi",
            anchor={"kind": "interest", "id": "crypto_scam", "label": "Crypto Scam"},
        ),
        objectives_by_id=by_id,
        user_dossier=dossier,
    ) is None

    # Valid owned objective anchor passes and uses DB canonical title (never forged label)
    valid = validate_proposal_anchor(
        ReflectionProposal(
            kind="proposal",
            title="Check chargeback",
            proactive_message="Faltam 5 dias para a meta de chargeback.",
            anchor={"kind": "objective", "id": obj_u1.objective_id, "label": "LLM forged label"},
        ),
        objectives_by_id=by_id,
        user_dossier=dossier,
    )
    assert valid == {
        "kind": "objective",
        "id": obj_u1.objective_id,
        "label": "Chargeback sem acesso (-30%)",
    }

    # End-to-end in PulseEngine: forged proposal skipped as 'unanchored', valid anchored delivered with pulse_anchor
    def _runner(_pulse: Any, _batch: Any, prompt: str, **_kw: Any) -> ReflectionOutput:
        assert "Due Goal Reviews" in prompt
        return ReflectionOutput(
            proposals=(
                ReflectionProposal(
                    kind="proposal",
                    title="Proposta forjada",
                    proactive_message="Tentativa sem âncora válida.",
                    anchor={"kind": "objective", "id": obj_u2.objective_id, "label": "Foreign"},
                    scores=_high_scores(),
                ),
                ReflectionProposal(
                    kind="proposal",
                    title="Revisão da meta de chargeback",
                    proactive_message="Faltam 5 dias para o prazo da meta de chargeback sem acesso.",
                    anchor={"kind": "objective", "id": obj_u1.objective_id, "label": "Chargeback"},
                    scores=_high_scores(),
                ),
            ),
            tokens_used=50,
        )

    pe = PulseEngine(engine, store=store, reflection_runner=_runner, goal_miner_enabled=False)
    res = pe.run_cycle("carlos", pulse_u1.pulse_id, now=now)
    assert len(res.initiatives_created) == 1

    # Verify 'unanchored' skip event recorded for forged proposal
    audit = store.list_audit_events("carlos", pulse_id=pulse_u1.pulse_id)
    assert any(
        e.event_type == "pulse.cycle.skipped"
        and e.payload.get("reason") == "unanchored"
        and e.payload.get("proposal_title") == "Proposta forjada"
        for e in audit
    )

    # Verify next_review_at was advanced (+1 day since due <= 7 days)
    refreshed_obj = store.get_objective("carlos", obj_u1.objective_id)
    assert refreshed_obj.next_review_at is not None
    assert refreshed_obj.next_review_at >= now + timedelta(hours=23)

    # Verify chat message carries metadata.pulse_anchor
    refreshed_pulse = store.get_pulse("carlos", pulse_u1.pulse_id)
    with engine.connect() as conn:
        msg = (
            conn.execute(
                select(conversation_messages.c.metadata_json)
                .where(
                    conversation_messages.c.conversation_id == refreshed_pulse.primary_conversation_id,
                    conversation_messages.c.role == "assistant",
                )
                .order_by(conversation_messages.c.sequence.desc())
                .limit(1)
            )
            .mappings()
            .one()
        )
    msg_meta = json.loads(msg["metadata_json"])
    assert msg_meta["pulse_anchor"] == {
        "kind": "objective",
        "id": obj_u1.objective_id,
        "label": "Chargeback sem acesso (-30%)",
    }


# ---------------------------------------------------------------------------
# 5. Task completion events: coalescence (10m), anti-spam, quiet hours, cap=12, schedule title/link
# ---------------------------------------------------------------------------


def test_task_finished_coalescence_antispam_quiet_hours_and_separate_cap() -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    now = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
    pulse = store.ensure_primary("carlos")
    pulse = store.update_pulse(
        "carlos",
        pulse.pulse_id,
        quiet_hours={"enabled": True, "start": "23:00", "end": "07:00", "timezone": "UTC"},
    )

    # A) 3 events within 10 minutes are held until window closes (t+10m), then coalesce into ONE proposal
    for idx in range(3):
        emit_pulse_task_finished(
            engine,
            user_id="carlos",
            source="schedule",
            title=f"Relatório {idx + 1}",
            status="succeeded",
            conversation_id=f"conv_sched_{idx}",
            schedule_id=f"sched_{idx}",
            result_text=f"Processamento finalizado com sucesso. Total de {idx + 10} registros sincronizados.",
            is_recurring=False,
            now=now + timedelta(minutes=idx * 2),
        )
    # Before window closes (t+5m), has_pending is False (no premature wakeup)
    assert has_pending_task_finished_events(engine, store, pulse.pulse_id, "carlos", now=now + timedelta(minutes=5)) is False
    assert has_pending_task_finished_events(engine, store, pulse.pulse_id, "carlos", now=now + timedelta(minutes=11)) is True

    col = TaskFinishedCollector()
    # Mid-window collect buffers into pending_window_events without flushing yet
    deltas_early, cursor = col.collect(engine, pulse, {}, now=now + timedelta(minutes=5))
    assert deltas_early == []
    assert len(cursor["pending_window_events"]) == 3
    # Once window closes (t+11m), flushes all 3 into ONE group
    deltas, cursor = col.collect(engine, pulse, cursor, now=now + timedelta(minutes=11))
    assert len(deltas) == 1
    assert deltas[0].kind == "task_finished_group"
    assert len(deltas[0].metadata["items"]) == 3

    props = build_task_finished_proposals(
        ObservationBatch(pulse_id=pulse.pulse_id, user_id="carlos", deltas=tuple(deltas)),
        effective_language="pt-BR",
    )
    assert len(props) == 1
    assert props[0].anchor is not None and props[0].anchor["kind"] == "task"
    assert len(props[0].source_links) == 3
    assert props[0].metadata["task_report"] is True

    # B) Recurring schedule: same result_hash -> suppressed; new result_hash -> delivered (after 10m window)
    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="schedule",
        title="Check CPA diário",
        status="succeeded",
        schedule_id="sched_rec",
        result_text="CPA estável em R$ 14,20.",
        is_recurring=True,
        now=now + timedelta(minutes=20),
    )
    d_rec1, cursor = col.collect(engine, pulse, cursor, now=now + timedelta(minutes=31))
    assert len(d_rec1) == 1

    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="schedule",
        title="Check CPA diário",
        status="succeeded",
        schedule_id="sched_rec",
        result_text="CPA estável em R$ 14,20.",  # identical hash
        is_recurring=True,
        now=now + timedelta(minutes=35),
    )
    d_rec2, cursor = col.collect(engine, pulse, cursor, now=now + timedelta(minutes=46))
    assert d_rec2 == []

    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="schedule",
        title="Check CPA diário",
        status="succeeded",
        schedule_id="sched_rec",
        result_text="CPA caiu para R$ 11,80 com aumento de conversão.",  # changed hash
        is_recurring=True,
        now=now + timedelta(minutes=50),
    )
    d_rec3, cursor = col.collect(engine, pulse, cursor, now=now + timedelta(minutes=61))
    assert len(d_rec3) == 1

    # C) Repeated failure with same error suppressed for 6h, then re-notified after 6h
    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="schedule",
        title="Sync ClickUp",
        status="failed",
        schedule_id="sched_fail",
        error="HTTP 502 Bad Gateway",
        now=now + timedelta(hours=1, minutes=10),
    )
    d_f1, cursor = col.collect(engine, pulse, cursor, now=now + timedelta(hours=1, minutes=21))
    assert len(d_f1) == 1

    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="schedule",
        title="Sync ClickUp",
        status="failed",
        schedule_id="sched_fail",
        error="HTTP 502 Bad Gateway",
        now=now + timedelta(hours=3),
    )
    d_f2, cursor = col.collect(engine, pulse, cursor, now=now + timedelta(hours=3, minutes=11))
    assert d_f2 == []

    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="schedule",
        title="Sync ClickUp",
        status="failed",
        schedule_id="sched_fail",
        error="HTTP 502 Bad Gateway",
        now=now + timedelta(hours=7, minutes=25),
    )
    d_f3, cursor = col.collect(engine, pulse, cursor, now=now + timedelta(hours=7, minutes=36))
    assert len(d_f3) == 1

    # D) wakeup/monitor/subagent silent on success without report_requested; notifies on failure or report_requested
    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="subagent",
        title="Subagent Explorer",
        status="succeeded",
        agent_id="ag_1",
        report_requested=False,
        now=now + timedelta(hours=7, minutes=40),
    )
    d_sub_ok, cursor = col.collect(engine, pulse, cursor, now=now + timedelta(hours=7, minutes=51))
    assert d_sub_ok == []

    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="subagent",
        title="Subagent Explorer",
        status="failed",
        agent_id="ag_2",
        error="Timeout",
        report_requested=False,
        now=now + timedelta(hours=7, minutes=42),
    )
    d_sub_fail, cursor = col.collect(engine, pulse, cursor, now=now + timedelta(hours=7, minutes=53))
    assert len(d_sub_fail) == 1

    # E) Quiet hours (23:30 UTC) defers normal completion, but auto_paused failure bypasses immediately
    quiet_now = datetime(2026, 12, 18, 23, 30, tzinfo=UTC)
    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="goal",
        title="Goal normal",
        status="succeeded",
        goal_id="goal_1",
        now=quiet_now,
    )
    d_qh_normal, cursor = col.collect(engine, pulse, cursor, now=quiet_now + timedelta(minutes=1))
    assert d_qh_normal == []
    assert len(cursor["deferred_events"]) == 1

    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="schedule",
        title="Agenda crítica",
        status="failed",
        schedule_id="sched_auto_pause",
        error="Auth expired",
        auto_paused=True,
        now=quiet_now + timedelta(minutes=2),
    )
    d_qh_pause, cursor = col.collect(engine, pulse, cursor, now=quiet_now + timedelta(minutes=3))
    assert len(d_qh_pause) == 1
    assert d_qh_pause[0].metadata["has_auto_pause"] is True

    # After quiet hours end (07:30 UTC next day), the deferred normal goal is delivered!
    wake_now = datetime(2026, 12, 19, 7, 30, tzinfo=UTC)
    d_after_qh, cursor = col.collect(engine, pulse, cursor, now=wake_now)
    assert len(d_after_qh) == 1

    # F) Task reports bypass max_daily_proactive=2 in evaluate_proposal
    pacing = ProactivePacingConfig(max_daily_proactive=2, cooldown_minutes=240, max_daily_task_reports=12)
    for i in range(3):
        tp = ReflectionProposal(
            kind="discovery",
            title=f"Tarefa concluída #{i}",
            proactive_message=f"Tarefa #{i} terminou.",
            dedupe_key=f"system:task_group:cap:{i}",
            metadata={"deterministic_system": True, "task_report": True, "informational_only": True},
            scores=_high_scores(),
        )
        outcome = evaluate_proposal(store, pulse, tp, now=wake_now + timedelta(minutes=i), pacing=pacing)
        assert outcome.accepted is True
        store.create_initiative(
            "carlos",
            pulse.pulse_id,
            kind=tp.kind,
            title=tp.title,
            dedupe_key=outcome.dedupe_key,
            state="ready",
            urgency=outcome.urgency,
            created_at=wake_now + timedelta(minutes=i),
        )


def test_schedule_failure_proposal_uses_title_and_conversation_link() -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    now = datetime(2026, 12, 18, 16, 0, tzinfo=UTC)
    pulse = store.ensure_primary("carlos")
    _seed_conversation(
        engine,
        user_id="carlos",
        conversation_id="conv_agenda_cpa",
        title="Monitor de CPA Editores",
        now=now,
    )
    db_now = now.replace(tzinfo=None)
    with engine.begin() as conn:
        conn.execute(
            insert(schedules).values(
                schedule_id="sched_raw_xyz",
                user_id="carlos",
                agent_id="chat-agent",
                schedule_type="recurring",
                target={"kind": "chat"},
                rule={"kind": "daily"},
                timezone="UTC",
                policies={},
                state="active",
                version=1,
                starts_at=db_now - timedelta(days=1),
                idempotency_key="idem_xyz",
                created_at=db_now - timedelta(days=1),
                updated_at=db_now,
                consecutive_failures=2,
                last_run_at=db_now,
                last_status="failed",
                last_error="500 Internal Server Error",
            )
        )
        conn.execute(
            insert(scheduled_chat_tasks).values(
                task_id="task_xyz",
                schedule_id="sched_raw_xyz",
                user_id="carlos",
                message="Verificar CPA dos editores",
                provider="openai",
                model_id="gpt-4o-mini",
                conversation_id="conv_agenda_cpa",
                created_at=db_now,
                updated_at=db_now,
            )
        )

    deltas, _ = SystemEventsCollector(profile_files=True).collect(engine, pulse, {}, now=now)
    failed_deltas = [d for d in deltas if d.kind == "scheduled_chat_failed"]
    assert len(failed_deltas) == 1
    assert failed_deltas[0].metadata["schedule_title"] == "Monitor de CPA Editores"
    assert failed_deltas[0].metadata["conversation_id"] == "conv_agenda_cpa"

    props = pulse_engine_mod._build_deterministic_system_proposals(
        ObservationBatch(pulse_id=pulse.pulse_id, user_id="carlos", deltas=tuple(failed_deltas)),
        effective_language="pt-BR",
    )
    assert len(props) == 1
    assert "Monitor de CPA Editores" in props[0].title
    assert "sched_raw_xyz" not in props[0].title
    assert "/chats/conv_agenda_cpa" in props[0].proactive_message
    assert props[0].source_links[0]["conversation_id"] == "conv_agenda_cpa"
    assert props[0].source_links[0]["url"] == "/chats/conv_agenda_cpa"


# ---------------------------------------------------------------------------
# 6. Global pulse.message.delivered contract + last_cycle
# ---------------------------------------------------------------------------


def test_pulse_message_delivered_event_payload_and_last_cycle_silent_vs_delivered() -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    now = datetime(2026, 12, 18, 14, 30, tzinfo=UTC)
    pulse = store.ensure_primary("carlos")

    # Plain-text markdown stripping bounded to 280 chars
    long_md = "## Título\n**Negrito** com [link](https://example.com) e `codigo` " + ("palavra " * 60)
    preview = strip_markdown_preview(long_md, max_chars=280)
    assert len(preview) <= 280
    assert "**" not in preview
    assert "https://example.com" not in preview
    assert "`" not in preview

    # deliver_proactive_chat_message emits pulse.message.delivered with exact contract 3.2
    delivery = deliver_proactive_chat_message(
        engine,
        user_id="carlos",
        pulse=pulse,
        content="**Aviso importante**: confira a meta de [chargeback](https://orin.app/goals/1).",
        metadata={"pulse_anchor": {"kind": "objective", "id": "obj_1", "label": "Reclamação de acesso"}},
        message_kind="proactive",
        now=now,
    )
    assert delivery is not None
    assert "pulse.message.delivered" in MOBILE_STREAM_EVENT_TYPES

    # Also emit an internal pulse.task.finished and verify global SSE includes delivered & excludes task.finished
    emit_pulse_task_finished(
        engine,
        user_id="carlos",
        source="schedule",
        title="Internal task",
        status="succeeded",
        now=now,
    )
    cursors = GlobalEventCursors()
    sse_events = poll_global_events_batch(engine, "carlos", cursors)
    delivered_ev = [e for e in sse_events if e["event"] == "pulse.message.delivered"]
    assert len(delivered_ev) == 1
    payload = delivered_ev[0]["data"]["payload"]
    assert payload["pulse_id"] == pulse.pulse_id
    assert payload["pulse_name"] == pulse.display_name
    assert payload["conversation_id"] == delivery["conversation_id"]
    assert payload["message_id"] == delivery["message_id"]
    assert payload["kind"] == "proactive"
    assert payload["anchor_label"] == "meta Reclamação de acesso"
    assert payload["occurred_at"] == now.isoformat()
    assert len(payload["preview"]) <= 280
    assert "**" not in payload["preview"]
    assert all(e["event"] != "pulse.task.finished" for e in sse_events)

    # First cycle after 10-min coalescence window closes consumes & delivers pulse.task.finished -> outcome == "delivered"
    pe_idle = PulseEngine(engine, store=store, profile_files=True, goal_miner_enabled=False)
    pe_idle.run_cycle("carlos", pulse.pulse_id, now=now + timedelta(minutes=11))
    p_after_delivered = store.get_pulse("carlos", pulse.pulse_id).to_dict()
    assert p_after_delivered["last_cycle"] is not None
    assert p_after_delivered["last_cycle"]["outcome"] == "delivered"

    # Second cycle has zero deltas -> silent "sem sinais novos" without LLM
    pe_idle.run_cycle("carlos", pulse.pulse_id, now=now + timedelta(minutes=12))
    p_after_idle = store.get_pulse("carlos", pulse.pulse_id).to_dict()
    assert p_after_idle["last_cycle"] is not None
    assert p_after_idle["last_cycle"]["outcome"] == "silent"
    assert p_after_idle["last_cycle"]["note"] == "sem sinais novos"

    # Typed "no_reply" reflection output -> silent "nada a dizer"
    parsed_silent = parse_reflection_output_v1('{"schema_version": 1, "no_reply": true, "ideas": [{"title": "Ignore"}]}')
    assert parsed_silent.proposals == ()

    pe_silent_llm = PulseEngine(
        engine,
        store=store,
        profile_files=True,
        goal_miner_enabled=False,
        reflection_runner=lambda *_a, **_kw: ReflectionOutput(proposals=(), tokens_used=20),
    )
    pe_silent_llm.run_cycle("carlos", pulse.pulse_id, force_reflect=True, now=now + timedelta(minutes=2))
    p_after_silent = store.get_pulse("carlos", pulse.pulse_id).to_dict()
    assert p_after_silent["last_cycle"]["outcome"] == "silent"
    assert p_after_silent["last_cycle"]["note"] == "nada a dizer"


# ---------------------------------------------------------------------------
# 7. Fixes: acquire_cycle_lease retry, PRAGMA optimize deferral, Orin update dedup by version
# ---------------------------------------------------------------------------


def test_acquire_cycle_lease_retries_transient_sqlite_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    pulse = store.ensure_primary("carlos")

    attempts = [0]
    real_begin = engine.begin

    def _flaky_begin(*args: Any, **kwargs: Any):
        attempts[0] += 1
        if attempts[0] < 3:
            raise OperationalError("UPDATE", {}, sqlite3.OperationalError("database is locked"))
        return real_begin(*args, **kwargs)

    monkeypatch.setattr(engine, "begin", _flaky_begin)
    monkeypatch.setattr("agentos.pulse.store.time.sleep", lambda _s: None)

    acquired = store.acquire_cycle_lease(pulse.pulse_id, "worker-test")
    assert acquired is True
    assert attempts[0] == 3


def test_pragma_optimize_defers_while_pulse_cycle_in_flight() -> None:
    engine = _make_engine()
    running_pulse_future: Future[object] = Future()
    pulse_state: dict[str, object] = {"future": running_pulse_future}
    opt_state: dict[str, object] = {"future": None, "next_run_mono": 0.0}

    class _DummyExec:
        def __init__(self) -> None:
            self.submitted = 0

        def submit(self, fn: Any, *args: Any, **kwargs: Any) -> Future[object]:
            self.submitted += 1
            f: Future[object] = Future()
            f.set_result(fn(*args, **kwargs))
            return f

    dummy = _DummyExec()
    assert _maybe_optimize_database(engine, dummy, opt_state, now_mono=100.0, pulse_state=pulse_state) is False  # type: ignore[arg-type]
    assert dummy.submitted == 0

    running_pulse_future.set_result([])
    assert _maybe_optimize_database(engine, dummy, opt_state, now_mono=101.0, pulse_state=pulse_state) is True  # type: ignore[arg-type]
    assert dummy.submitted == 1


def test_orin_update_dedup_strictly_by_version_and_never_orchestrates() -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    pulse = store.ensure_primary("carlos")
    pulse = store.update_pulse("carlos", pulse.pulse_id, autonomy_level=3)
    day1 = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)
    day2 = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)

    status_box = [{"update_available": True, "latest_version": "1.5.0", "current_version": "1.4.5", "prepared": False}]
    col = SystemEventsCollector(profile_files=False, update_status_provider=lambda: status_box[0])

    # Day 1 (available): emits once
    d1, cur = col.collect(engine, pulse, {}, now=day1)
    assert len(d1) == 1
    assert d1[0].kind == "orin_update_available"

    # Day 2 (prepared=True, SAME version 1.5.0): MUST NOT emit again!
    status_box[0] = {"update_available": True, "latest_version": "1.5.0", "current_version": "1.4.5", "prepared": True}
    d2, cur = col.collect(engine, pulse, cur, now=day2)
    assert [d for d in d2 if d.kind == "orin_update_available"] == []

    # Proposal for update MUST NEVER orchestrate even at autonomy_level=3
    props = pulse_engine_mod._build_deterministic_system_proposals(
        ObservationBatch(pulse_id=pulse.pulse_id, user_id="carlos", deltas=tuple(d1)),
        effective_language="pt-BR",
    )
    assert len(props) == 1
    assert props[0].dedupe_key == "system:orin_update:1.5.0"
    outcome = evaluate_proposal(store, pulse, props[0], now=day1)
    assert outcome.accepted is True
    assert outcome.should_orchestrate is False

    # New version 1.6.0 emits once
    status_box[0] = {"update_available": True, "latest_version": "1.6.0", "current_version": "1.4.5", "prepared": False}
    d3, _ = col.collect(engine, pulse, cur, now=day2 + timedelta(days=1))
    assert len([d for d in d3 if d.kind == "orin_update_available"]) == 1


# ---------------------------------------------------------------------------
# 8. Alembic migration 0090 upgrade / downgrade / re-upgrade on SQLite
# ---------------------------------------------------------------------------


def test_alembic_migration_0090_upgrade_and_downgrade_sqlite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "alembic_0090.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    repo_root = Path(__file__).resolve().parents[3]
    cfg = AlembicConfig(str(repo_root / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", db_url)

    # Upgrade to 0089, then 0090, verify schema, downgrade to 0089, verify cleanup, re-upgrade to head
    alembic_command.upgrade(cfg, "0089_conversation_orin_pc")
    alembic_command.upgrade(cfg, "0090_pulse_proactive_goals_and_cycle")

    eng = create_engine(db_url, future=True)
    try:
        insp = inspect(eng)
        inst_cols = {c["name"] for c in insp.get_columns("pulse_instances")}
        obj_cols = {c["name"] for c in insp.get_columns("pulse_objectives")}
        obj_indexes = {i["name"] for i in insp.get_indexes("pulse_objectives")}
        assert "last_cycle_json" in inst_cols
        for col in ("origin", "evidence_quote", "source_ref", "next_review_at", "fingerprint"):
            assert col in obj_cols
        assert "uq_pulse_objectives_user_pulse_fingerprint" in obj_indexes
    finally:
        eng.dispose()

    alembic_command.downgrade(cfg, "0089_conversation_orin_pc")
    eng2 = create_engine(db_url, future=True)
    try:
        insp2 = inspect(eng2)
        inst_cols2 = {c["name"] for c in insp2.get_columns("pulse_instances")}
        obj_cols2 = {c["name"] for c in insp2.get_columns("pulse_objectives")}
        assert "last_cycle_json" not in inst_cols2
        for col in ("origin", "evidence_quote", "source_ref", "next_review_at", "fingerprint"):
            assert col not in obj_cols2
    finally:
        eng2.dispose()

    alembic_command.upgrade(cfg, "head")
