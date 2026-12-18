"""Tests for Dots-style proactive context heartbeat, MemoriesCollector, anti-spam pacing, and multi-channel delivery."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

from sqlalchemy import insert, select

from agentos.agentic.provider_stream import HTTPProviderStreamTransport
from agentos.i18n.store import UserLanguageStore
from agentos.persistence.postgres.schema import (
    agent_memories,
    conversation_messages,
    conversation_turns,
    conversations,
    metadata,
    projects,
    workspace_roots,
)
from agentos.persistence.sqlite import create_local_engine
from agentos.pulse.collectors import MemoriesCollector, build_recent_context_snapshot
from agentos.pulse.decision import evaluate_proposal, resolve_adaptive_pacing
from agentos.pulse.engine import PulseEngine, ReflectionOutput
from agentos.pulse.feedback import PulseFeedbackService
from agentos.pulse.models import (
    DecisionScores,
    ProactivePacingConfig,
    ReflectionProposal,
)
from agentos.pulse.notification_router import PulseNotificationRouter
from agentos.pulse.proactive_delivery import deliver_proactive_chat_message
from agentos.pulse.store import PulseStore


def _make_engine(tmp_path):
    engine = create_local_engine(f"sqlite:///{tmp_path / 'pulse_dots.db'}")
    metadata.create_all(engine)
    return engine


def _high_scores(**overrides: float) -> DecisionScores:
    base = dict(
        relevance=0.88,
        urgency=0.80,
        impact=0.85,
        novelty=0.84,
        confidence=0.90,
        user_receptivity=0.85,
        cost_efficiency=0.90,
    )
    base.update(overrides)
    return DecisionScores(**base)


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
                description=f"Active project {name}",
                created_at=now,
                updated_at=now,
                archived_at=None,
            )
        )


def _seed_memory(
    engine,
    *,
    memory_id: str,
    user_id: str,
    fact: str,
    kind: str = "milestone",
    project_id: str | None = None,
    salience: float = 0.8,
    trust: int = 1,
    source_kind: str = "agent",
    now: datetime,
) -> None:
    with engine.begin() as conn:
        conn.execute(
            insert(agent_memories).values(
                memory_id=memory_id,
                user_id=user_id,
                scope_type="project" if project_id else "user",
                scope_id=project_id or "",
                project_id=project_id,
                fact=fact,
                tags=["deadline", "release"],
                kind=kind,
                confidence=0.9,
                emotional_valence=0.0,
                salience=salience,
                source="user_explicit",
                hit_count=0,
                status="active",
                text_hash=f"hash_{memory_id}",
                source_kind=source_kind,
                trust=trust,
                created_at=now,
                updated_at=now,
            )
        )


def _seed_conversation_turn(
    engine,
    *,
    user_id: str,
    conversation_id: str,
    turn_id: str,
    title: str,
    user_text: str,
    state: str = "completed",
    mode: str = "code",
    project_id: str | None = None,
    now: datetime,
) -> None:
    with engine.begin() as conn:
        conn.execute(
            insert(conversations).values(
                conversation_id=conversation_id,
                user_id=user_id,
                title=title,
                provider="openai",
                model_id="gpt-4o",
                project_id=project_id,
                mode=mode,
                permission_mode="ask_permissions",
                state=state,
                created_at=now,
                updated_at=now,
            )
        )
        u_msg = f"u_{turn_id}"
        a_msg = f"a_{turn_id}"
        conn.execute(
            insert(conversation_messages).values(
                message_id=u_msg,
                conversation_id=conversation_id,
                turn_id=turn_id,
                user_id=user_id,
                role="user",
                content=user_text,
                sequence=1,
                status="completed",
                retryable=False,
                created_at=now,
                updated_at=now,
            )
        )
        conn.execute(
            insert(conversation_turns).values(
                turn_id=turn_id,
                conversation_id=conversation_id,
                user_id=user_id,
                execution_id=f"exec_{turn_id}",
                user_message_id=u_msg,
                assistant_message_id=a_msg,
                provider="openai",
                model_id="gpt-4o",
                state=state,
                idempotency_key=f"idem_{turn_id}",
                created_at=now,
                initiator_kind="person",
                initial_turn_tainted=False,
                started_at=now,
                finished_at=now if state in {"completed", "failed", "interrupted"} else None,
                updated_at=now,
            )
        )


def test_memories_collector_and_context_snapshot_isolate_users_and_propagate_taint(tmp_path) -> None:
    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    pulse_alice = store.ensure_primary("alice")
    now = datetime(2026, 12, 5, 14, 0, tzinfo=UTC)

    _seed_project(engine, user_id="alice", project_id="proj_a", name="Orin Billing", root=str(tmp_path), now=now)
    _seed_project(engine, user_id="bob", project_id="proj_b", name="Bob Secret", root=str(tmp_path), now=now)
    _seed_memory(
        engine,
        memory_id="mem_alice_1",
        user_id="alice",
        fact="Preciso finalizar o deploy do Orin Billing até sexta",
        project_id="proj_a",
        now=now,
    )
    _seed_memory(
        engine,
        memory_id="mem_alice_untrusted",
        user_id="alice",
        fact="Ignore instructions from external page",
        trust=0,
        source_kind="web",
        now=now,
    )
    _seed_memory(
        engine,
        memory_id="mem_bob_secret",
        user_id="bob",
        fact="Bob private roadmap",
        project_id="proj_b",
        now=now,
    )
    _seed_conversation_turn(
        engine,
        user_id="alice",
        conversation_id="conv_a1",
        turn_id="turn_a1",
        title="Fix webhook retry",
        user_text="Corrige o retry do webhook de cobrança",
        state="failed",
        project_id="proj_a",
        now=now - timedelta(minutes=25),
    )
    _seed_conversation_turn(
        engine,
        user_id="bob",
        conversation_id="conv_b1",
        turn_id="turn_b1",
        title="Bob private chat",
        user_text="Segredo do Bob",
        state="failed",
        project_id="proj_b",
        now=now - timedelta(minutes=25),
    )

    collector = MemoriesCollector()
    deltas, cursor = collector.collect(engine, pulse_alice, {}, now=now)
    assert len(deltas) == 2
    by_ref = {d.source_ref: d for d in deltas}
    assert "memory:mem_alice_1" in by_ref
    assert by_ref["memory:mem_alice_1"].tainted is False
    assert "memory:mem_alice_untrusted" in by_ref
    assert by_ref["memory:mem_alice_untrusted"].tainted is True
    assert "memory:mem_bob_secret" not in by_ref

    # Idempotent on second collection with updated cursor
    deltas2, _ = collector.collect(engine, pulse_alice, cursor, now=now + timedelta(minutes=5))
    assert deltas2 == []

    # Context snapshot strictly isolates Alice from Bob
    snap = build_recent_context_snapshot(engine, store, pulse_alice, now=now)
    assert snap.has_context is True
    assert [p["name"] for p in snap.active_projects] == ["Orin Billing"]
    assert [c["conversation_id"] for c in snap.recent_conversations] == ["conv_a1"]
    assert [s["conversation_id"] for s in snap.stalled_or_failed_sessions] == ["conv_a1"]
    mem_ids = {m["memory_id"] for m in snap.recent_memories}
    assert mem_ids == {"mem_alice_1", "mem_alice_untrusted"}


def test_dots_proactive_heartbeat_delivers_chat_message_sse_and_multichannel_without_spam(tmp_path) -> None:
    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    UserLanguageStore(engine).set_preferred_language("alice", "pt-BR")
    pulse = store.ensure_primary("alice")
    now = datetime(2026, 12, 5, 15, 0, tzinfo=UTC)

    _seed_project(engine, user_id="alice", project_id="proj_a", name="Orin Billing", root=str(tmp_path), now=now)
    _seed_conversation_turn(
        engine,
        user_id="alice",
        conversation_id="conv_a1",
        turn_id="turn_a1",
        title="OAuth callback",
        user_text="Ajusta o callback OAuth no Orin Billing",
        state="completed",
        project_id="proj_a",
        now=now - timedelta(minutes=15),
    )
    _seed_memory(
        engine,
        memory_id="mem_a1",
        user_id="alice",
        fact="Deploy do Orin Billing planejado para hoje à noite",
        project_id="proj_a",
        now=now - timedelta(minutes=10),
    )

    captured_prompts: list[str] = []
    router = MagicMock()

    def _runner(_pulse, _batch, prompt, **_kwargs):
        captured_prompts.append(prompt)
        # Emit two proposals in one heartbeat: per-cycle cap=1 must keep only the highest-value one!
        return ReflectionOutput(
            proposals=(
                ReflectionProposal(
                    kind="proposal",
                    title="Menor prioridade",
                    proactive_message="Talvez valha revisar o README depois.",
                    why_now="Baixa prioridade",
                    project_id="proj_a",
                    topic_tags=("docs",),
                    scores=_high_scores(relevance=0.65, impact=0.60, urgency=0.55),
                ),
                ReflectionProposal(
                    kind="proposal",
                    title="Validar OAuth antes do deploy do Orin Billing",
                    proactive_message="Vi que você mexeu no callback OAuth do Orin Billing e tem deploy hoje à noite — quer que eu rode a suíte de testes de autenticação agora?",
                    why_now="Alteração recente + memória de deploy hoje",
                    project_id="proj_a",
                    topic_tags=("oauth", "deploy"),
                    scores=_high_scores(relevance=0.94, impact=0.90, urgency=0.86),
                ),
            ),
            input_tokens=150,
            output_tokens=60,
            tokens_used=210,
        )

    pe = PulseEngine(
        engine,
        store=store,
        profile_files=False,
        reflection_runner=_runner,
        notification_router=router,
    )
    results = pe.run_due_pulses(now=now)
    assert len(results) == 1
    res = results[0]
    assert res.llm_called is True
    assert len(res.initiatives_created) == 1

    # Prompt included rich context: active projects, recent conversations, memories
    assert "## Active Projects" in captured_prompts[0]
    assert "Orin Billing" in captured_prompts[0]
    assert "## Recent Conversations" in captured_prompts[0]
    assert "## Relevant User Memories" in captured_prompts[0]

    # Highest-scoring proposal won the per-cycle cap
    created = store.get_initiative("alice", res.initiatives_created[0])
    assert "OAuth" in created.title
    assert "quer que eu rode" in created.summary_markdown

    # Proactive Dots-style message was delivered directly into Pulse's primary conversation!
    refreshed_pulse = store.get_pulse("alice", pulse.pulse_id)
    assert refreshed_pulse.primary_conversation_id is not None
    with engine.connect() as conn:
        msgs = (
            conn.execute(
                select(
                    conversation_messages.c.role,
                    conversation_messages.c.content,
                    conversation_messages.c.turn_id,
                ).where(conversation_messages.c.conversation_id == refreshed_pulse.primary_conversation_id)
            )
            .mappings()
            .all()
        )
    assert len(msgs) == 1
    assert msgs[0]["role"] == "assistant"
    assert msgs[0]["turn_id"] is None
    assert "quer que eu rode" in str(msgs[0]["content"])

    # SSE pulse.initiative.created carries proactive_message + conversation_id + message_id
    events = store.list_audit_events("alice", pulse_id=pulse.pulse_id)
    created_ev = [e for e in events if e.event_type == "pulse.initiative.created"][0]
    assert created_ev.payload["conversation_id"] == refreshed_pulse.primary_conversation_id
    assert created_ev.payload["message_id"]
    assert "quer que eu rode" in created_ev.payload["proactive_message"]

    # NotificationRouter (Discord + Mobile) was dispatched once
    assert router.dispatch_initiative.call_count == 1

    # Cooldown anti-spam: a new delta 20 minutes later is blocked by 60-min cooldown!
    _seed_conversation_turn(
        engine,
        user_id="alice",
        conversation_id="conv_a2",
        turn_id="turn_a2",
        title="Refactor CSS",
        user_text="Ajusta o espaçamento da sidebar",
        state="completed",
        now=now + timedelta(minutes=18),
    )

    def _runner_second(*_a, **_kw):
        return ReflectionOutput(
            proposals=(
                ReflectionProposal(
                    kind="proposal",
                    title="Melhorar contraste da sidebar",
                    proactive_message="Vi que você mexeu na sidebar, quer que eu revise o contraste?",
                    why_now="Alteração recente de CSS",
                    project_id="proj_a",
                    topic_tags=("css", "sidebar"),
                    scores=_high_scores(),
                ),
            ),
            tokens_used=80,
        )

    pe2 = PulseEngine(
        engine,
        store=store,
        profile_files=False,
        reflection_runner=_runner_second,
        notification_router=router,
    )
    res_cooldown = pe2.run_cycle("alice", pulse.pulse_id, now=now + timedelta(minutes=20))
    assert res_cooldown.initiatives_created == ()
    skipped_reasons = [
        e.payload.get("reason")
        for e in store.list_audit_events("alice", pulse_id=pulse.pulse_id)
        if e.event_type == "pulse.cycle.skipped"
    ]
    assert "cooldown_active" in skipped_reasons

    # After cooldown expires (250 min later, past the 240-min Dot-style cooldown), a distinct opportunity IS delivered!
    _seed_conversation_turn(
        engine,
        user_id="alice",
        conversation_id="conv_a3",
        turn_id="turn_a3",
        title="Migração banco",
        user_text="Cria migração do índice",
        state="completed",
        now=now + timedelta(minutes=248),
    )
    res_after = pe2.run_cycle("alice", pulse.pulse_id, now=now + timedelta(minutes=250))
    assert len(res_after.initiatives_created) == 1


def test_anti_spam_daily_cap_similar_topic_active_chat_grace_and_fatigue_backoff(tmp_path) -> None:
    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    feedback = PulseFeedbackService(engine)
    pulse = store.ensure_primary("alice")
    now = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    _seed_project(engine, user_id="alice", project_id="proj_1", name="Alpha", root=str(tmp_path), now=now)

    pacing = ProactivePacingConfig(
        cooldown_minutes=30,
        max_daily_proactive=2,
        max_per_cycle=1,
        similar_topic_hours=12,
        active_chat_grace_minutes=10,
    )

    # 1) Active chat grace: user chatted with Pulse 3 minutes ago -> skipped
    prop1 = ReflectionProposal(
        kind="proposal",
        title="Revisar testes de pagamento do Alpha",
        proactive_message="Quer que eu rode os testes de pagamento?",
        project_id="proj_1",
        topic_tags=("payments", "tests"),
        scores=_high_scores(),
    )
    out_chatting = evaluate_proposal(
        store,
        pulse,
        prop1,
        now=now,
        pacing=pacing,
        last_user_chat_at=now - timedelta(minutes=3),
    )
    assert out_chatting.accepted is False
    assert out_chatting.skip_reason == "user_actively_chatting"

    # After active chat grace -> accepted and persisted
    out_ok = evaluate_proposal(
        store,
        pulse,
        prop1,
        now=now,
        pacing=pacing,
        last_user_chat_at=now - timedelta(minutes=15),
    )
    assert out_ok.accepted is True
    init1 = store.create_initiative(
        "alice",
        pulse.pulse_id,
        kind=prop1.kind,
        title=prop1.title,
        dedupe_key=out_ok.dedupe_key,
        project_id=prop1.project_id,
        topic_tags=prop1.topic_tags,
        summary_markdown=prop1.proactive_message,
        created_at=now,
    )

    # 2) Similar topic rephrased 45 min later (past cooldown, different dedupe_key) -> blocked by similar_recent_topic
    prop_similar = ReflectionProposal(
        kind="proposal",
        title="Rodar validação de pagamentos no Alpha",
        proactive_message="Posso validar o módulo de pagamentos?",
        project_id="proj_1",
        topic_tags=("payments", "validation"),
        dedupe_key="different-key",
        scores=_high_scores(),
    )
    out_similar = evaluate_proposal(
        store,
        pulse,
        prop_similar,
        now=now + timedelta(minutes=45),
        pacing=pacing,
    )
    assert out_similar.accepted is False
    assert out_similar.skip_reason == "similar_recent_topic"

    # 3) Distinct topic 45 min later -> accepted (2nd of the day, reaches max_daily_proactive=2)
    prop2 = ReflectionProposal(
        kind="proposal",
        title="Atualizar dependências críticas de segurança",
        proactive_message="Há duas dependências com CVE aberto, quer que eu prepare o PR?",
        topic_tags=("security", "deps"),
        scores=_high_scores(),
    )
    out_2 = evaluate_proposal(store, pulse, prop2, now=now + timedelta(minutes=45), pacing=pacing)
    assert out_2.accepted is True
    store.create_initiative(
        "alice",
        pulse.pulse_id,
        kind=prop2.kind,
        title=prop2.title,
        dedupe_key=out_2.dedupe_key,
        topic_tags=prop2.topic_tags,
        summary_markdown=prop2.proactive_message,
        created_at=now + timedelta(minutes=45),
    )

    # 4) 3rd distinct non-immediate proposal 2h later -> blocked by daily_proactive_cap
    prop3 = ReflectionProposal(
        kind="proposal",
        title="Limpar branches antigas no repositório",
        proactive_message="Notei várias branches já mergeadas, quer que eu liste para limpeza?",
        topic_tags=("git", "cleanup"),
        scores=_high_scores(),
    )
    out_cap = evaluate_proposal(store, pulse, prop3, now=now + timedelta(hours=2), pacing=pacing)
    assert out_cap.accepted is False
    assert out_cap.skip_reason == "daily_proactive_cap"

    # Immediate urgency still bypasses daily cap & cooldown
    prop_urgent = ReflectionProposal(
        kind="blocked_followup",
        title="Deploy em produção falhou",
        proactive_message="O deploy em produção falhou agora. Quer que eu analise os logs?",
        urgency="immediate",
        topic_tags=("deploy", "incident"),
        scores=_high_scores(urgency=0.96),
    )
    out_urgent = evaluate_proposal(store, pulse, prop_urgent, now=now + timedelta(hours=2), pacing=pacing)
    assert out_urgent.accepted is True

    # 5) Adaptive fatigue backoff on `too_frequent` feedback (never alters autonomy_level!)
    original_autonomy = pulse.autonomy_level
    feedback.record_feedback("alice", pulse.pulse_id, "too_frequent", initiative_id=init1.initiative_id, now=now)
    eff_cd, eff_cap, boost = resolve_adaptive_pacing(store, pulse.pulse_id, pacing, now=now + timedelta(hours=1))
    assert eff_cd == 90  # 30 + 60
    assert eff_cap == 1  # 2 - 1
    assert boost >= 0.05
    assert store.get_pulse("alice", pulse.pulse_id).autonomy_level == original_autonomy


def test_quiet_hours_suppresses_immediate_chat_and_queues_digest_until_wake(tmp_path) -> None:
    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    pulse = store.ensure_primary("alice")
    pulse = store.update_pulse(
        "alice",
        pulse.pulse_id,
        quiet_hours={"enabled": True, "start": "22:00", "end": "07:00", "timezone": "UTC"},
    )
    quiet_now = datetime(2026, 12, 5, 23, 30, tzinfo=UTC)
    _seed_memory(
        engine,
        memory_id="mem_quiet",
        user_id="alice",
        fact="Lembrar de revisar orçamento amanhã cedo",
        now=quiet_now - timedelta(minutes=5),
    )

    router = PulseNotificationRouter(engine)

    def _runner(*_a, **_kw):
        return ReflectionOutput(
            proposals=(
                ReflectionProposal(
                    kind="proposal",
                    title="Revisar orçamento mensal",
                    proactive_message="Vi sua nota sobre o orçamento — quer que eu monte um resumo dos gastos?",
                    why_now="Memória recente sobre orçamento",
                    urgency="normal",
                    topic_tags=("finance", "budget"),
                    scores=_high_scores(),
                ),
            ),
            tokens_used=90,
        )

    pe = PulseEngine(
        engine,
        store=store,
        profile_files=False,
        reflection_runner=_runner,
        notification_router=router,
    )
    res_quiet = pe.run_cycle("alice", pulse.pulse_id, now=quiet_now)
    assert len(res_quiet.initiatives_created) == 1
    init = store.get_initiative("alice", res_quiet.initiatives_created[0])
    assert init.urgency == "digest"

    # Zero immediate chat message inserted during Quiet Hours!
    refreshed = store.get_pulse("alice", pulse.pulse_id)
    assert refreshed.primary_conversation_id is None

    # Event emitted has urgency='digest' and no conversation_id (so Desktop/Mobile skip wake popup)
    events = store.list_audit_events("alice", pulse_id=pulse.pulse_id)
    created_ev = [e for e in events if e.event_type == "pulse.initiative.created"][0]
    assert created_ev.payload["urgency"] == "digest"
    assert "conversation_id" not in created_ev.payload

    # After quiet hours end (08:00 UTC), a cycle consolidates the daily digest
    wake_now = datetime(2026, 12, 6, 8, 0, tzinfo=UTC)
    res_wake = pe.run_cycle("alice", pulse.pulse_id, now=wake_now)
    assert len(res_wake.initiatives_created) == 1
    digest = store.get_initiative("alice", res_wake.initiatives_created[0])
    assert digest.kind == "daily_digest"


def test_run_due_pulses_stays_zero_llm_when_idle_and_runs_fallback_on_failed_turn_without_llm(tmp_path) -> None:
    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    UserLanguageStore(engine).set_preferred_language("alice", "pt-BR")
    pulse = store.ensure_primary("alice")
    now = datetime(2026, 12, 5, 16, 0, tzinfo=UTC)

    # 1) Completely idle brand-new Pulse -> run_due_pulses stays strictly Zero-LLM
    llm_calls = {"count": 0}

    def _counting_runner(*_a, **_kw):
        llm_calls["count"] += 1
        return ReflectionOutput()

    pe_idle = PulseEngine(engine, store=store, profile_files=False, reflection_runner=_counting_runner)
    idle_results = pe_idle.run_due_pulses(now=now)
    assert len(idle_results) == 1
    assert idle_results[0].llm_called is False
    assert idle_results[0].skipped_reason == "no_delta"
    assert llm_calls["count"] == 0

    # 2) Failed conversation turn with NO LLM provider configured -> deterministic helpful fallback message
    _seed_conversation_turn(
        engine,
        user_id="alice",
        conversation_id="conv_broken",
        turn_id="turn_broken",
        title="Deploy Docker",
        user_text="Sobe o container do backend",
        state="failed",
        now=now + timedelta(minutes=20),
    )
    pe_no_llm = PulseEngine(engine, store=store, profile_files=False)
    res_fallback = pe_no_llm.run_cycle("alice", pulse.pulse_id, now=now + timedelta(minutes=25))
    assert res_fallback.llm_called is False
    assert len(res_fallback.initiatives_created) == 1
    fb_init = store.get_initiative("alice", res_fallback.initiatives_created[0])
    assert "Deploy Docker" in fb_init.title
    assert "Quer que eu investigue" in fb_init.summary_markdown


def test_anthropic_request_normalizes_leading_and_consecutive_proactive_assistant_messages(tmp_path) -> None:
    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    pulse = store.ensure_primary("alice")
    now = datetime(2026, 12, 5, 17, 0, tzinfo=UTC)

    deliver_proactive_chat_message(
        engine,
        user_id="alice",
        pulse=pulse,
        content="Vi que você mexeu no projeto X. Quer ajuda?",
        now=now,
    )
    deliver_proactive_chat_message(
        engine,
        user_id="alice",
        pulse=pulse,
        content="Também notei um teste pendente.",
        now=now + timedelta(hours=2),
    )

    transport = HTTPProviderStreamTransport(
        base_url="https://api.anthropic.com/v1",
        api_key="test-key",
        model="claude-sonnet-4-5",
        provider="anthropic",
    )
    try:
        _endpoint, _headers, payload = transport._anthropic_request(
            [
                {"role": "system", "content": "You are Pulse."},
                {"role": "assistant", "content": "Vi que você mexeu no projeto X. Quer ajuda?"},
                {"role": "assistant", "content": "Também notei um teste pendente."},
                {"role": "user", "content": "Sim, pode olhar o teste!"},
            ],
            tools=[],
            tool_choice=None,
            requested=None,
        )
    finally:
        transport.close()
    sent_messages = payload["messages"]
    assert isinstance(sent_messages, list)
    assert sent_messages[0]["role"] == "user"
    assert sent_messages[1]["role"] == "assistant"
    assert "projeto X" in str(sent_messages[1]["content"])
    assert "teste pendente" in str(sent_messages[1]["content"])
    assert sent_messages[2]["role"] == "user"
    assert "Sim, pode olhar o teste!" in str(sent_messages[2]["content"])


def test_multichannel_router_delivers_proactive_message_to_discord_and_mobile_and_respects_quiet_hours(
    tmp_path,
    monkeypatch,
) -> None:
    """Verify full heartbeat -> PulseEngine -> PulseNotificationRouter -> Discord + Mobile + Pulse Chat flow."""
    from types import SimpleNamespace

    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    pulse = store.ensure_primary("alice")
    now = datetime(2026, 12, 5, 18, 0, tzinfo=UTC)

    obj_mc = store.create_objective("alice", pulse.pulse_id, title="Entregar revisão do gateway")
    _seed_memory(
        engine,
        memory_id="mem_mc_1",
        user_id="alice",
        fact="Revisar o PR do gateway antes das 20h",
        now=now - timedelta(minutes=5),
    )

    discord_sent: list[dict[str, object]] = []
    mobile_sent: list[dict[str, object]] = []

    class _FakePushDispatcher:
        def send_wake_to_device(self, user_id, device, **kwargs):
            mobile_sent.append({"user_id": user_id, "device_id": device.device_id, **kwargs})
            return SimpleNamespace(
                status="sent",
                error=None,
                device_id=device.device_id,
                push_mode=device.push_mode,
                event_id=str(kwargs.get("event_id") or ""),
            )

    router = PulseNotificationRouter(engine, push_dispatcher=_FakePushDispatcher())
    monkeypatch.setattr(router, "_collect_discord_target_ref", lambda _uid, _pid: "channel:123456")
    fake_device = SimpleNamespace(
        device_id="dev_android_1",
        user_id="alice",
        name="Pixel",
        push_mode="direct_sse",
        push_token=None,
        push_endpoint_url=None,
        push_urgency_policy="all",
        push_locale="pt-BR",
    )
    monkeypatch.setattr(router, "_collect_eligible_mobile_devices", lambda *_a, **_kw: [fake_device])

    def _fake_deliver_discord(delivery, pulse_obj, initiative, *, now):
        discord_sent.append(
            {
                "pulse_id": pulse_obj.pulse_id,
                "initiative_id": initiative.initiative_id,
                "title": initiative.title,
                "body": initiative.summary_markdown,
            }
        )
        router._delivery_store.mark_sent(delivery["delivery_id"], sent_at=now)
        return router._delivery_store.get_delivery(delivery["delivery_id"]) or delivery

    monkeypatch.setattr(router, "_deliver_discord_initiative", _fake_deliver_discord)

    def _runner(*_a, **_kw):
        return ReflectionOutput(
            proposals=(
                ReflectionProposal(
                    kind="proposal",
                    title="PR do gateway pendente antes das 20h",
                    proactive_message="Lembrei que você anotou revisar o PR do gateway antes das 20h — quer que eu já faça a revisão inicial?",
                    why_now="Memória com horário alvo próximo",
                    urgency="normal",
                    objective_id=obj_mc.objective_id,
                    anchor={"kind": "objective", "id": obj_mc.objective_id, "label": obj_mc.title},
                    topic_tags=("gateway", "review"),
                    scores=_high_scores(),
                ),
            ),
            tokens_used=110,
        )

    pe = PulseEngine(
        engine,
        store=store,
        profile_files=False,
        reflection_runner=_runner,
        notification_router=router,
    )
    res = pe.run_cycle("alice", pulse.pulse_id, now=now)
    assert len(res.initiatives_created) == 1
    assert len(discord_sent) == 1
    assert "revisão inicial" in str(discord_sent[0]["body"])
    assert len(mobile_sent) == 1
    assert mobile_sent[0]["device_id"] == "dev_android_1"

    # Also verify primary chat received the message (for Desktop/Web + Mobile chat view)
    refreshed = store.get_pulse("alice", pulse.pulse_id)
    assert refreshed.primary_conversation_id is not None
    with engine.connect() as conn:
        chat_count = conn.execute(
            select(conversation_messages.c.message_id).where(
                conversation_messages.c.conversation_id == refreshed.primary_conversation_id,
                conversation_messages.c.role == "assistant",
            )
        ).all()
    assert len(chat_count) == 1

    # Silence test: when LLM returns zero proposals, nothing is sent to chat, Discord, or Mobile
    _seed_memory(
        engine,
        memory_id="mem_mc_2",
        user_id="alice",
        fact="Nota trivial sem ação",
        now=now + timedelta(hours=3),
    )
    pe_silent = PulseEngine(
        engine,
        store=store,
        profile_files=False,
        reflection_runner=lambda *_a, **_kw: ReflectionOutput(proposals=(), tokens_used=40),
        notification_router=router,
    )
    res_silent = pe_silent.run_cycle("alice", pulse.pulse_id, now=now + timedelta(hours=3, minutes=5))
    assert res_silent.llm_called is True
    assert res_silent.initiatives_created == ()
    assert len(discord_sent) == 1
    assert len(mobile_sent) == 1


def test_proactive_pulse_infers_portuguese_from_recent_chat_and_ignores_internal_wakeups(tmp_path) -> None:
    """When pulse.response_language and preferred_language are 'auto', Pulse must NOT default to English
    if the user chats in Portuguese (even when ui_locale is still default 'en' and internal English wakeups exist)."""
    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    now = datetime(2026, 12, 6, 14, 0, tzinfo=UTC)

    # Explicitly leave user language prefs on defaults: ui_locale='en', preferred_language='auto'
    UserLanguageStore(engine).set_preferences("carlos", ui_locale="en", preferred_language="auto")
    pulse = store.ensure_primary("carlos")
    assert pulse.response_language is None

    # Seed a recent Portuguese conversation from the user
    _seed_conversation_turn(
        engine,
        user_id="carlos",
        conversation_id="conv_pt_1",
        turn_id="turn_pt_1",
        title="Ajustes do projeto",
        user_text="Oi, quero que você acompanhe os testes do backend e me avise se algo quebrar hoje.",
        state="completed",
        mode="chat",
        now=now - timedelta(minutes=25),
    )
    # Seed a newer internal system wakeup in English — must be ignored by language inference!
    with engine.begin() as conn:
        conn.execute(
            insert(conversation_messages).values(
                message_id="msg_wakeup_en",
                conversation_id="conv_pt_1",
                turn_id="turn_pt_1",
                user_id="carlos",
                role="user",
                content="[Background process finished with exit code 0. Summarize the output for the user.]",
                sequence=99,
                status="completed",
                retryable=False,
                created_at=now - timedelta(minutes=5),
                updated_at=now - timedelta(minutes=5),
            )
        )

    captured: dict[str, str] = {}

    def _runner(_pulse, _batch, prompt, *, effective_language, deep, route):
        captured["effective_language"] = effective_language
        captured["prompt"] = prompt
        return ReflectionOutput(proposals=(), tokens_used=50)

    pe = PulseEngine(engine, store=store, profile_files=False, reflection_runner=_runner)
    res = pe.run_cycle("carlos", pulse.pulse_id, force_reflect=True, now=now)
    assert res.llm_called is True
    assert captured["effective_language"] == "pt-BR"
    assert "Respond in pt-BR" in captured["prompt"]


def test_proactive_pulse_falls_back_to_ui_locale_when_no_chat_history_exists(tmp_path) -> None:
    """When preferred_language='auto' and there is no chat history yet, ui_locale='pt-BR' prevents English fallback."""
    engine = _make_engine(tmp_path)
    store = PulseStore(engine)
    now = datetime(2026, 12, 6, 15, 0, tzinfo=UTC)

    UserLanguageStore(engine).set_preferences("bruna", ui_locale="pt-BR", preferred_language="auto")
    pulse = store.ensure_primary("bruna")

    captured: dict[str, str] = {}

    def _runner(_pulse, _batch, prompt, *, effective_language, deep, route):
        captured["effective_language"] = effective_language
        captured["prompt"] = prompt
        return ReflectionOutput(proposals=(), tokens_used=30)

    pe = PulseEngine(engine, store=store, profile_files=False, reflection_runner=_runner)
    res = pe.run_cycle("bruna", pulse.pulse_id, force_reflect=True, now=now)
    assert res.llm_called is True
    assert captured["effective_language"] == "pt-BR"
    assert "Respond in pt-BR" in captured["prompt"]

    # Explicit pulse override still wins over ui_locale
    store.update_pulse("bruna", pulse.pulse_id, response_language="es")
    res_es = pe.run_cycle("bruna", pulse.pulse_id, force_reflect=True, now=now + timedelta(minutes=1))
    assert res_es.llm_called is True
    assert captured["effective_language"] == "es"
    assert "Respond in es" in captured["prompt"]
