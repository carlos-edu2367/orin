"""Tests for preserving provider/model when resuming a subagent without explicit overrides."""
from __future__ import annotations

from datetime import UTC, datetime
import logging
from pathlib import Path
from typing import Any

from agentos.agentic.agent_definitions import AgentCatalog, AgentDefinition
from agentos.agentic.agent_run_persistence import AgentRunRecorder
from agentos.agentic.child_routing import CHILD_QUOTA_BLOCKED
from agentos.agentic.session import TurnSession
from agentos.conversations.chat import PostgresChatStore
from agentos.persistence.postgres.conversation_agents import ConversationAgentStore
from agentos.persistence.postgres.schema import metadata
from agentos.persistence.sqlite import create_local_engine
from agentos.quota.models import Confidence, QuotaStatus
from tests.unit.agentic.test_nested_subagents import _TreeStore
from tests.unit.agentic.test_parallel_and_background_subagents import _text_batch


class _RecordingChildProvider:
    def __init__(self, reply: str = "ok") -> None:
        self.reply = reply
        self.requests: list[dict[str, Any]] = []

    def stream(self, request: dict[str, Any]):
        self.requests.append(dict(request))
        return iter(_text_batch(self.reply))


def _turn(
    *,
    conversation_id: str = "conv-resume-model",
    turn_id: str = "turn-1",
    provider: str = "anthropic",
    model_id: str = "claude-opus-5-6",
) -> dict[str, object]:
    return {
        "turn_id": turn_id,
        "conversation_id": conversation_id,
        "user_id": "user-1",
        "execution_id": f"exec-{turn_id}",
        "assistant_message_id": f"msg-{turn_id}",
        "provider": provider,
        "model_id": model_id,
        "code_mode": "code",
        "prompt": "Coordenar subagentes",
    }


def _make_db_session(
    tmp_path: Path,
    *,
    engine,
    runs_dir: Path,
    turn: dict[str, object],
    child_provider_factory,
    favorites_by_provider: dict[str, tuple[str, ...]],
    configured_providers: tuple[str, ...],
    child_model_ids: tuple[str, ...] | None = None,
    child_model_authorizer=None,
    agent_model_authorizer=None,
    definitions: list[AgentDefinition] | None = None,
) -> TurnSession:
    chat_store = PostgresChatStore(engine)
    agents_store = ConversationAgentStore(
        engine,
        conversation_id=str(turn["conversation_id"]),
        user_id=str(turn["user_id"]),
    )
    active_provider = str(turn["provider"])
    fav_ids = child_model_ids if child_model_ids is not None else favorites_by_provider.get(active_provider, ())
    session = TurnSession(
        turn=turn,
        store=_TreeStore(),
        agents_store=agents_store,
        chat_store=chat_store,
        provider_factory=lambda: _RecordingChildProvider("parent"),
        workspace_root=tmp_path,
        child_model_ids=fav_ids,
        child_model_authorizer=child_model_authorizer,
        agent_model_authorizer=agent_model_authorizer,
        child_provider_factory=child_provider_factory,
        favorites_by_provider=favorites_by_provider,
        configured_providers=configured_providers,
    )
    session._agent_runs_dir = runs_dir
    if definitions is not None:
        session._agent_definitions = AgentCatalog(agents={d.name: d for d in definitions})
    return session


def test_resume_general_keeps_previous_model_on_same_provider(tmp_path: Path) -> None:
    db_path = tmp_path / "resume_same_provider.db"
    engine = create_local_engine(f"sqlite:///{db_path.as_posix()}")
    metadata.create_all(engine)
    runs_dir = tmp_path / "runs"
    try:
        provider = _RecordingChildProvider("feito")
        routed: list[tuple[str, str | None]] = []

        def factory(model_id: str, provider_name: str | None = None, **_kw):
            routed.append((model_id, _kw.get("provider", provider_name)))
            return provider

        favs = {"anthropic": ("claude-opus-5-6", "claude-sonnet-5-0")}
        session1 = _make_db_session(
            tmp_path,
            engine=engine,
            runs_dir=runs_dir,
            turn=_turn(turn_id="turn-1", provider="anthropic", model_id="claude-opus-5-6"),
            child_provider_factory=factory,
            favorites_by_provider=favs,
            configured_providers=("anthropic",),
        )
        first = session1._run_subagent("general", "Primeira tarefa", model_id="claude-sonnet-5-0")
        assert first.status == "succeeded", first.content
        agent_id = str(first.payload["agent_id"])

        # New turn/session on the same tab model (opus): resuming without model_id keeps sonnet.
        session2 = _make_db_session(
            tmp_path,
            engine=engine,
            runs_dir=runs_dir,
            turn=_turn(turn_id="turn-2", provider="anthropic", model_id="claude-opus-5-6"),
            child_provider_factory=factory,
            favorites_by_provider=favs,
            configured_providers=("anthropic",),
        )
        resumed = session2._run_subagent("general", "Segunda tarefa", agent_id=agent_id)
        assert resumed.status == "succeeded", resumed.content
        assert [req["model"] for req in provider.requests] == ["claude-sonnet-5-0", "claude-sonnet-5-0"]
        assert [req["provider"] for req in provider.requests] == ["anthropic", "anthropic"]
        assert routed == [("claude-sonnet-5-0", None), ("claude-sonnet-5-0", None)]
    finally:
        engine.dispose()


def test_resume_general_keeps_previous_provider_and_model_across_tabs(tmp_path: Path) -> None:
    """Real bug scenario: subagent created on Antigravity, later resumed from a Claude tab without model_id."""
    db_path = tmp_path / "resume_cross_provider.db"
    engine = create_local_engine(f"sqlite:///{db_path.as_posix()}")
    metadata.create_all(engine)
    runs_dir = tmp_path / "runs"
    try:
        antigravity_provider = _RecordingChildProvider("rodou no antigravity")
        anthropic_provider = _RecordingChildProvider("rodou no claude")
        routed: list[tuple[str, str | None]] = []

        def factory(model_id: str, provider: str | None = None):
            routed.append((model_id, provider))
            if provider == "google-antigravity":
                return antigravity_provider
            return anthropic_provider

        favs = {
            "anthropic": ("claude-opus-5-6", "claude-sonnet-5-0"),
            "google-antigravity": ("gemini-4-neon-xhigh",),
        }
        # Turn 1: tab is on Antigravity; creates a general subagent there.
        session1 = _make_db_session(
            tmp_path,
            engine=engine,
            runs_dir=runs_dir,
            turn=_turn(turn_id="turn-1", provider="google-antigravity", model_id="gemini-4-neon-xhigh"),
            child_provider_factory=lambda model_id, provider=None: (
                routed.append((model_id, provider or "google-antigravity")) or antigravity_provider
            ),
            favorites_by_provider=favs,
            configured_providers=("anthropic", "google-antigravity"),
        )
        first = session1._run_subagent("general", "Pesquisar assunto")
        assert first.status == "succeeded", first.content
        agent_id = str(first.payload["agent_id"])

        recorder = AgentRunRecorder(engine, runs_dir=runs_dir)
        saved_first = recorder.get(agent_id)
        assert saved_first is not None
        assert saved_first.provider == "google-antigravity"
        assert saved_first.model_id == "gemini-4-neon-xhigh"

        # Turn 2: user switched the main tab to Claude; main resumes the subagent without provider/model_id.
        routed.clear()
        session2 = _make_db_session(
            tmp_path,
            engine=engine,
            runs_dir=runs_dir,
            turn=_turn(turn_id="turn-2", provider="anthropic", model_id="claude-opus-5-6"),
            child_provider_factory=factory,
            favorites_by_provider=favs,
            configured_providers=("anthropic", "google-antigravity"),
        )
        resumed = session2._run_subagent("general", "Continuar pesquisa", agent_id=agent_id)
        assert resumed.status == "succeeded", resumed.content
        # Must route explicitly through google-antigravity, never anthropic!
        assert routed == [("gemini-4-neon-xhigh", "google-antigravity")]
        assert len(anthropic_provider.requests) == 0
        assert antigravity_provider.requests[-1]["provider"] == "google-antigravity"
        assert antigravity_provider.requests[-1]["model"] == "gemini-4-neon-xhigh"

        saved_second = recorder.get(agent_id)
        assert saved_second is not None
        assert saved_second.provider == "google-antigravity"
        assert saved_second.model_id == "gemini-4-neon-xhigh"
    finally:
        engine.dispose()


def test_resume_explicit_model_or_provider_overrides_previous_run(tmp_path: Path) -> None:
    db_path = tmp_path / "resume_explicit_override.db"
    engine = create_local_engine(f"sqlite:///{db_path.as_posix()}")
    metadata.create_all(engine)
    runs_dir = tmp_path / "runs"
    try:
        provider = _RecordingChildProvider("override ok")
        routed: list[tuple[str, str | None]] = []

        def factory(model_id: str, provider_arg: str | None = None, **_kw):
            routed.append((model_id, _kw.get("provider", provider_arg)))
            return provider

        favs = {
            "anthropic": ("claude-opus-5-6", "claude-sonnet-5-0"),
            "google-antigravity": ("gemini-4-neon-xhigh",),
            "openai-codex": ("gpt-6-sol",),
        }
        session = _make_db_session(
            tmp_path,
            engine=engine,
            runs_dir=runs_dir,
            turn=_turn(turn_id="turn-1", provider="anthropic", model_id="claude-opus-5-6"),
            child_provider_factory=factory,
            favorites_by_provider=favs,
            configured_providers=("anthropic", "google-antigravity", "openai-codex"),
        )
        first = session._run_subagent(
            "general",
            "Inicio no Antigravity",
            provider="google-antigravity",
            model_id="gemini-4-neon-xhigh",
        )
        assert first.status == "succeeded", first.content
        agent_id = str(first.payload["agent_id"])

        # Explicit provider + model wins
        second = session._run_subagent(
            "general",
            "Trocar para Codex",
            agent_id=agent_id,
            provider="openai-codex",
            model_id="gpt-6-sol",
        )
        assert second.status == "succeeded", second.content
        assert routed[-1] == ("gpt-6-sol", "openai-codex")
        assert provider.requests[-1]["provider"] == "openai-codex"
        assert provider.requests[-1]["model"] == "gpt-6-sol"

        # Explicit model_id (on active tab provider) also wins
        third = session._run_subagent(
            "general",
            "Trocar para Sonnet na aba",
            agent_id=agent_id,
            model_id="claude-sonnet-5-0",
        )
        assert third.status == "succeeded", third.content
        assert routed[-1] == ("claude-sonnet-5-0", None)
        assert provider.requests[-1]["provider"] == "anthropic"
        assert provider.requests[-1]["model"] == "claude-sonnet-5-0"
    finally:
        engine.dispose()


def test_resume_definition_fixed_model_keeps_definition_model(tmp_path: Path) -> None:
    db_path = tmp_path / "resume_fixed_def.db"
    engine = create_local_engine(f"sqlite:///{db_path.as_posix()}")
    metadata.create_all(engine)
    runs_dir = tmp_path / "runs"
    try:
        provider = _RecordingChildProvider("fixed def ok")
        routed: list[tuple[str, str | None]] = []

        def factory(model_id: str, provider_arg: str | None = None, **_kw):
            routed.append((model_id, _kw.get("provider", provider_arg)))
            return provider

        fixed_model_def = AgentDefinition(
            name="revisor-sonnet",
            description="Sempre roda em sonnet",
            prompt="Revise.",
            origin="user",
            model="claude-sonnet-5-0",
        )
        pinned_def = AgentDefinition(
            name="codex-fixo",
            description="Sempre roda no Codex",
            prompt="Execute.",
            origin="user",
            provider="openai-codex",
            models=("gpt-6-sol",),
        )
        favs = {
            "anthropic": ("claude-opus-5-6", "claude-sonnet-5-0"),
            "openai-codex": ("gpt-6-sol",),
        }
        session = _make_db_session(
            tmp_path,
            engine=engine,
            runs_dir=runs_dir,
            turn=_turn(turn_id="turn-1", provider="anthropic", model_id="claude-opus-5-6"),
            child_provider_factory=factory,
            favorites_by_provider=favs,
            configured_providers=("anthropic", "openai-codex"),
            agent_model_authorizer=lambda mid, prov: mid in favs.get(prov, ()),
            definitions=[fixed_model_def, pinned_def],
        )

        # 1) Definition with fixed `model`: even if an earlier call explicitly used opus, omitting model_id keeps fixed model.
        run_a = session._run_subagent("revisor-sonnet", "Primeira vez com override", model_id="claude-opus-5-6")
        assert run_a.status == "succeeded", run_a.content
        aid_a = str(run_a.payload["agent_id"])
        resumed_a = session._run_subagent("revisor-sonnet", "Retomar sem model_id", agent_id=aid_a)
        assert resumed_a.status == "succeeded", resumed_a.content
        assert provider.requests[-1]["model"] == "claude-sonnet-5-0"

        # 2) Definition with pinned provider/models stays pinned.
        run_b = session._run_subagent("codex-fixo", "Primeira vez")
        assert run_b.status == "succeeded", run_b.content
        aid_b = str(run_b.payload["agent_id"])
        resumed_b = session._run_subagent("codex-fixo", "Retomar", agent_id=aid_b)
        assert resumed_b.status == "succeeded", resumed_b.content
        assert routed[-1] == ("gpt-6-sol", "openai-codex")
        assert provider.requests[-1]["provider"] == "openai-codex"
        assert provider.requests[-1]["model"] == "gpt-6-sol"
    finally:
        engine.dispose()


def test_resume_unavailable_or_unauthorized_previous_model_falls_back_with_warning(
    tmp_path: Path, caplog
) -> None:
    db_path = tmp_path / "resume_unavailable_fallback.db"
    engine = create_local_engine(f"sqlite:///{db_path.as_posix()}")
    metadata.create_all(engine)
    runs_dir = tmp_path / "runs"
    try:
        provider = _RecordingChildProvider("fallback ok")
        routed: list[tuple[str, str | None]] = []

        def factory(model_id: str, provider_arg: str | None = None, **_kw):
            routed.append((model_id, _kw.get("provider", provider_arg)))
            return provider

        # Seed a prior run on google-antigravity/gemini-4-neon-xhigh
        agents = ConversationAgentStore(engine, conversation_id="conv-resume-model", user_id="user-1")
        rec_cross = agents.create(
            "general",
            "General-purpose specialist",
            parent_agent_id="agent:conv-resume-model:main",
            provider="google-antigravity",
            model_id="gemini-4-neon-xhigh",
            force_new=True,
        )
        aid_cross = str(rec_cross["agent_id"])
        recorder = AgentRunRecorder(engine, runs_dir=runs_dir)
        recorder.start(
            agent_id=aid_cross,
            user_id="user-1",
            conversation_id="conv-resume-model",
            turn_id="turn-0",
            subagent_type="general",
            provider="google-antigravity",
            model_id="gemini-4-neon-xhigh",
            state="completed",
        )

        # (a) Cross-provider disabled / not configured -> warns and falls back to active tab
        session_no_prov = _make_db_session(
            tmp_path,
            engine=engine,
            runs_dir=runs_dir,
            turn=_turn(turn_id="turn-1", provider="anthropic", model_id="claude-opus-5-6"),
            child_provider_factory=factory,
            favorites_by_provider={"anthropic": ("claude-opus-5-6",)},
            configured_providers=("anthropic",),
        )
        with caplog.at_level(logging.WARNING, logger="agentos.agentic.session"):
            res_a = session_no_prov._run_subagent("general", "Retomar sem antigravity", agent_id=aid_cross)
        assert res_a.status == "succeeded", res_a.content
        assert routed[-1] == ("claude-opus-5-6", None)
        assert provider.requests[-1]["provider"] == "anthropic"
        assert provider.requests[-1]["model"] == "claude-opus-5-6"
        assert any("gemini-4-neon-xhigh" in rec.message and "falling back" in rec.message for rec in caplog.records)

        # (b) Cross-provider rejected by agent_model_authorizer -> does NOT loosen authorization, warns and falls back
        caplog.clear()
        recorder.start(
            agent_id=aid_cross,
            user_id="user-1",
            conversation_id="conv-resume-model",
            turn_id="turn-0b",
            subagent_type="general",
            provider="google-antigravity",
            model_id="gemini-4-neon-xhigh",
            state="completed",
        )
        session_denied = _make_db_session(
            tmp_path,
            engine=engine,
            runs_dir=runs_dir,
            turn=_turn(turn_id="turn-2", provider="anthropic", model_id="claude-opus-5-6"),
            child_provider_factory=factory,
            favorites_by_provider={
                "anthropic": ("claude-opus-5-6",),
                "google-antigravity": ("gemini-4-neon-xhigh",),
            },
            configured_providers=("anthropic", "google-antigravity"),
            agent_model_authorizer=lambda _m, p: p != "google-antigravity",
        )
        with caplog.at_level(logging.WARNING, logger="agentos.agentic.session"):
            res_b = session_denied._run_subagent("general", "Retomar bloqueado por authorizer", agent_id=aid_cross)
        assert res_b.status == "succeeded", res_b.content
        assert routed[-1] == ("claude-opus-5-6", None)
        assert provider.requests[-1]["provider"] == "anthropic"
        assert any("gemini-4-neon-xhigh" in rec.message and "falling back" in rec.message for rec in caplog.records)

        # (c) Same-provider previous model no longer allowed by _child_model_authorizer -> warns and falls back
        caplog.clear()
        rec_same = agents.create(
            "explore",
            "Explore specialist",
            parent_agent_id="agent:conv-resume-model:main",
            provider="anthropic",
            model_id="claude-old-revoked",
            force_new=True,
        )
        aid_same = str(rec_same["agent_id"])
        recorder.start(
            agent_id=aid_same,
            user_id="user-1",
            conversation_id="conv-resume-model",
            turn_id="turn-0c",
            subagent_type="explore",
            provider="anthropic",
            model_id="claude-old-revoked",
            state="completed",
        )
        session_same_revoked = _make_db_session(
            tmp_path,
            engine=engine,
            runs_dir=runs_dir,
            turn=_turn(turn_id="turn-3", provider="anthropic", model_id="claude-opus-5-6"),
            child_provider_factory=factory,
            favorites_by_provider={"anthropic": ("claude-opus-5-6",)},
            configured_providers=("anthropic",),
            child_model_authorizer=lambda mid: mid == "claude-opus-5-6",
        )
        with caplog.at_level(logging.WARNING, logger="agentos.agentic.session"):
            res_c = session_same_revoked._run_subagent("explore", "Retomar com modelo revogado", agent_id=aid_same)
        assert res_c.status == "succeeded", res_c.content
        assert routed[-1] == ("claude-opus-5-6", None)
        assert provider.requests[-1]["model"] == "claude-opus-5-6"
        assert any("claude-old-revoked" in rec.message and "falling back" in rec.message for rec in caplog.records)
    finally:
        engine.dispose()


def test_resume_without_quota_is_refused_instead_of_moving_to_the_tab_model(tmp_path: Path) -> None:
    """Out of quota is not "unavailable": running on the tab's model would spend another subscription silently."""

    class _Quota:
        def status_for(self, user_id: str, provider: str, model_id: str | None = None) -> QuotaStatus:
            return QuotaStatus(
                max_percent=95.0 if provider == "google-antigravity" else 10.0,
                rejected=False,
                confidence=Confidence.MEASURED,
                observed_at=datetime.now(UTC),
            )

    engine = create_local_engine(f"sqlite:///{(tmp_path / 'resume_quota.db').as_posix()}")
    metadata.create_all(engine)
    try:
        runs_dir = tmp_path / "agent-runs"
        provider = _RecordingChildProvider("feito")
        agents = ConversationAgentStore(engine, conversation_id="conv-resume-model", user_id="user-1")
        record = agents.create(
            "general",
            "General specialist",
            parent_agent_id="agent:conv-resume-model:main",
            provider="google-antigravity",
            model_id="gemini-4-neon-xhigh",
            force_new=True,
        )
        agent_id = str(record["agent_id"])
        AgentRunRecorder(engine, runs_dir=runs_dir).start(
            agent_id=agent_id,
            user_id="user-1",
            conversation_id="conv-resume-model",
            turn_id="turn-0",
            subagent_type="general",
            provider="google-antigravity",
            model_id="gemini-4-neon-xhigh",
            state="completed",
        )
        session = _make_db_session(
            tmp_path,
            engine=engine,
            runs_dir=runs_dir,
            turn=_turn(),
            child_provider_factory=lambda _model, **_kwargs: provider,
            favorites_by_provider={
                "anthropic": ("claude-opus-5-6",),
                "google-antigravity": ("gemini-4-neon-xhigh",),
            },
            configured_providers=("anthropic", "google-antigravity"),
        )
        session._quota_service = _Quota()
        session._child_quota_policy_settings = lambda: (True, 90)  # type: ignore[method-assign]

        refused = session._run_subagent("general", "Continue", agent_id=agent_id)
        assert refused.status == "failed"
        assert refused.error_code == CHILD_QUOTA_BLOCKED
        assert "explicit provider and model_id" in refused.content
        assert provider.requests == []

        # The person (or the main agent) can still choose the other model on purpose.
        chosen = session._run_subagent(
            "general", "Continue no Claude", agent_id=agent_id, provider="anthropic", model_id="claude-opus-5-6"
        )
        assert chosen.status == "succeeded", chosen.content
        assert provider.requests[-1]["model"] == "claude-opus-5-6"
    finally:
        engine.dispose()
