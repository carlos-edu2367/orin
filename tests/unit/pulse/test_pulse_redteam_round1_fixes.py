"""Red Team Round 1 remediation tests for Pulse Engine, Scheduler, Decision, Store, and Collectors."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import stat
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import create_engine, insert, select

from agentos.agentic.provider_stream import NormalizedStreamItem, StreamKind
from agentos.providers.models import ProviderUsage
from agentos.persistence.postgres.schema import (
    instance_shared_usage_daily,
    metadata,
    projects,
    workspace_roots,
)
from agentos.pulse import collectors as pulse_collectors
from agentos.pulse import engine as pulse_engine_mod
from agentos.pulse.collectors import FilesAndProjectsCollector
from agentos.pulse.decision import evaluate_proposal
from agentos.pulse.engine import PulseEngine, ReflectionOutput
from agentos.pulse.models import (
    DecisionScores,
    ObservationDelta,
    PulseNotFoundError,
    PulseValidationError,
    ReflectionProposal,
)
from agentos.pulse.orchestrator import PulseOrchestrator
from agentos.pulse.store import PulseStore
from agentos.shared_pool.auto_router import AutoRouteResolution
from agentos.shared_pool.budget import SharedPoolBudgetService, SharedPoolMeteredTransport
from agentos.shared_pool.store import SharedPoolStore
from agentos.workers import scheduler as scheduler_mod


def _make_engine():
    engine = create_engine("sqlite:///:memory:", future=True)
    metadata.create_all(engine)
    return engine


def _seed_project(engine, user_id: str, project_id: str, root: Path) -> None:
    now = datetime.now(UTC)
    ws_id = f"ws_{project_id}"
    with engine.begin() as conn:
        conn.execute(
            insert(workspace_roots).values(
                workspace_id=ws_id,
                user_id=user_id,
                root_path=str(root),
                created_at=now,
                updated_at=now,
            )
        )
        conn.execute(
            insert(projects).values(
                project_id=project_id,
                user_id=user_id,
                workspace_id=ws_id,
                name=f"Proj {project_id}",
                description="",
                created_at=now,
                updated_at=now,
                archived_at=None,
            )
        )


def _one_delta_provider(_pulse, _cursor, now):
    return [
        ObservationDelta(
            collector_name="external_monitors",
            kind="project_signal",
            summary="Build pipeline finished with warnings on auth module",
            source_ref="ci/run-42",
            tainted=False,
            occurred_at=now,
        )
    ]


# ---------------------------------------------------------------------------
# B2: Server-mode safe defaults in PulseEngine.__init__ & scheduler.py
# ---------------------------------------------------------------------------


def test_pulse_engine_defaults_profile_files_in_server_mode_and_skips_host_git(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ORIN_MODE", "server")
    monkeypatch.setenv("ORIN_DATA_DIR", str(tmp_path / "data"))

    engine = _make_engine()
    store = PulseStore(engine)
    pulse = store.ensure_primary("user-1")

    # Create a fake git repo inside user's profile jail so jail check passes,
    # verifying git is STILL never executed on host when sandbox_manager is None.
    from agentos.installation import orin_paths

    repo_dir = orin_paths().user_root("user-1") / "files" / "repo-a"
    (repo_dir / ".git").mkdir(parents=True, exist_ok=True)
    _seed_project(engine, "user-1", "proj-1", repo_dir)

    pe = PulseEngine(engine, store=store)
    assert pe._profile_files is True
    assert pe._soul_sync._is_profile_isolated() is True
    assert pe._orchestrator._profile_files is True

    def _forbid_subprocess(*_args, **_kwargs):
        raise AssertionError("subprocess.run must NEVER execute git on host in server mode without sandbox_manager")

    monkeypatch.setattr(pulse_collectors.subprocess, "run", _forbid_subprocess)

    collector = FilesAndProjectsCollector(profile_files=pe._profile_files, sandbox_manager=pe._sandbox_manager)
    deltas, _cursor = collector.collect(engine, pulse, {})
    assert not any(d.kind == "git_changed" for d in deltas)


def test_scheduler_server_mode_verifies_sandbox_once_and_passes_explicit_flags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ORIN_MODE", "server")
    engine = _make_engine()

    captured_init: list[tuple[bool, Any]] = []
    self_test_calls = {"count": 0}
    self_test_ok = {"value": True}

    class _FakeSandboxManager:
        def __init__(self, *, paths):
            self.paths = paths

        def self_test(self):
            self_test_calls["count"] += 1
            return SimpleNamespace(ok=self_test_ok["value"])

    class _SpyPulseEngine:
        def __init__(self, _engine, *, profile_files=None, sandbox_manager=None):
            captured_init.append((profile_files, sandbox_manager))

        def run_due_pulses(self, *, now=None):
            return []

    import agentos.sandbox as sandbox_pkg

    monkeypatch.setattr(sandbox_pkg, "ProfileSandboxManager", _FakeSandboxManager)
    monkeypatch.setattr(pulse_engine_mod, "PulseEngine", _SpyPulseEngine)

    # 1) When self_test() succeeds: profile_files=True, verified sandbox_manager passed, self_test called only ONCE across ticks.
    state_ok: dict[str, object] = {"future": None, "next_run_mono": 0.0}
    with ThreadPoolExecutor(max_workers=2) as executor:
        assert scheduler_mod._maybe_run_pulse_cycles(engine, executor, state_ok, now_mono=10.0, interval_seconds=5.0)
        state_ok["future"].result(timeout=5.0)  # type: ignore[union-attr]
        assert scheduler_mod._maybe_run_pulse_cycles(engine, executor, state_ok, now_mono=20.0, interval_seconds=5.0)
        state_ok["future"].result(timeout=5.0)  # type: ignore[union-attr]

    assert self_test_calls["count"] == 1
    assert len(captured_init) == 2
    assert captured_init[0][0] is True
    assert isinstance(captured_init[0][1], _FakeSandboxManager)
    assert captured_init[1][1] is captured_init[0][1]

    # 2) When self_test() fails: profile_files=True and sandbox_manager=None (fail-closed).
    self_test_ok["value"] = False
    state_fail: dict[str, object] = {"future": None, "next_run_mono": 0.0}
    with ThreadPoolExecutor(max_workers=2) as executor:
        assert scheduler_mod._maybe_run_pulse_cycles(engine, executor, state_fail, now_mono=10.0, interval_seconds=5.0)
        state_fail["future"].result(timeout=5.0)  # type: ignore[union-attr]

    assert self_test_calls["count"] == 2
    assert captured_init[-1] == (True, None)


# ---------------------------------------------------------------------------
# B3: Real LLM reflection via build_provider_transport (no stubs / no double-counting)
# ---------------------------------------------------------------------------


def test_default_reflection_invokes_real_transport_parses_json_and_tracks_real_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    pulse = store.ensure_primary("user-1")
    pulse = store.update_pulse("user-1", pulse.pulse_id, autonomy_level=2)
    active_obj = store.create_objective("user-1", pulse.pulse_id, title="Keep auth CI green")

    captured_requests: list[dict[str, Any]] = []

    llm_payload = {
        "suggested_objectives": [
            {
                "title": "Harden CI auth tests",
                "description": "Address recurring warnings in auth pipeline",
                "priority": "high",
                "horizon": "short_term",
            }
        ],
        "proposals": [
            {
                "kind": "proposal",
                "title": "Review auth pipeline warnings",
                "summary_markdown": "Warnings appeared in ci/run-42.",
                "why_now": "Detected immediately after latest CI run.",
                "urgency": "normal",
                "objective_id": active_obj.objective_id,
                "anchor": {"kind": "objective", "id": active_obj.objective_id, "label": active_obj.title},
                "topic_tags": ["ci", "auth"],
                "scores": {
                    "relevance": 0.85,
                    "urgency": 0.70,
                    "impact": 0.80,
                    "novelty": 0.75,
                    "confidence": 0.80,
                    "user_receptivity": 0.75,
                    "cost_efficiency": 0.85,
                },
            }
        ],
    }

    class _FakeTransport:
        def __init__(self) -> None:
            self.closed = False

        def stream(self, request):
            captured_requests.append(dict(request))
            yield NormalizedStreamItem(
                kind=StreamKind.TEXT,
                text=f"Here is the analysis:\n```json\n{json.dumps(llm_payload)}\n```",
            )
            yield NormalizedStreamItem(
                kind=StreamKind.USAGE,
                usage=ProviderUsage(input_tokens=180, output_tokens=70, total_tokens=250),
                cost=0.0012,
            )

        def close(self) -> None:
            self.closed = True

    fake_transport = _FakeTransport()

    monkeypatch.setattr(
        pulse_engine_mod,
        "resolve_orin_auto",
        lambda *_a, **_kw: AutoRouteResolution(
            provider="openai",
            model_id="gpt-4o-mini",
            source="user",
            task_tier="pulse_reflect",
        ),
    )
    monkeypatch.setattr(
        pulse_engine_mod,
        "build_provider_transport",
        lambda *_a, **_kw: fake_transport,
    )

    pe = PulseEngine(engine, store=store, monitor_providers=[_one_delta_provider])
    result = pe.run_cycle("user-1", pulse.pulse_id)

    assert result.llm_called is True
    assert result.skipped_reason is None
    assert result.tokens_spent == 250
    assert len(result.objectives_suggested) == 1
    assert len(result.initiatives_created) == 1
    assert fake_transport.closed is True

    # Verify prompt + <LanguagePolicy> were actually sent to the transport
    assert len(captured_requests) == 1
    msgs = captured_requests[0]["messages"]
    assert msgs[0]["role"] == "system"
    assert "<LanguagePolicy>" in msgs[0]["content"]
    assert msgs[1]["role"] == "user"
    assert "<LanguagePolicy>" in msgs[1]["content"]
    assert "ci/run-42" in msgs[1]["content"]

    # Verify real tokens were persisted on Pulse
    refreshed = store.get_pulse("user-1", pulse.pulse_id)
    assert refreshed.tokens_used_today == 250
    obj = store.get_objective("user-1", result.objectives_suggested[0])
    assert obj.status == "suggested"
    assert obj.title == "Harden CI auth tests"


def test_default_reflection_shared_pool_metered_transport_no_double_counting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    pulse = store.ensure_primary("user-1")

    pool_store = SharedPoolStore(engine, cipher_required=False)
    pool_store.upsert_provider(
        "openai",
        api_key="sk-shared-metered",
        enabled=True,
        default_fast_model="gpt-4o-mini",
        default_smart_model="gpt-4o",
        updated_by_user_id="admin-1",
    )
    budget_service = SharedPoolBudgetService(engine, store=pool_store)

    class _InnerFakeTransport:
        def stream(self, _request):
            yield NormalizedStreamItem(
                kind=StreamKind.TEXT,
                text='{"suggested_objectives": [], "proposals": []}',
            )
            yield NormalizedStreamItem(
                kind=StreamKind.USAGE,
                usage=ProviderUsage(input_tokens=120, output_tokens=45, total_tokens=165),
                cost=0.0009,
            )

    metered = SharedPoolMeteredTransport(
        inner=_InnerFakeTransport(),
        budget_service=budget_service,
        user_id="user-1",
        provider="openai",
        model="gpt-4o-mini",
    )

    monkeypatch.setattr(
        pulse_engine_mod,
        "build_provider_transport",
        lambda *_a, **_kw: metered,
    )

    pe = PulseEngine(engine, store=store, monitor_providers=[_one_delta_provider])
    result = pe.run_cycle("user-1", pulse.pulse_id)

    assert result.llm_called is True
    assert result.tokens_spent == 165
    assert store.get_pulse("user-1", pulse.pulse_id).tokens_used_today == 165

    # SharedPoolMeteredTransport recorded usage ONCE; PulseEngine must NOT double-count.
    with engine.connect() as conn:
        usage_row = conn.execute(
            select(instance_shared_usage_daily).where(instance_shared_usage_daily.c.user_id == "user-1")
        ).mappings().one()
        assert int(usage_row["input_tokens"]) == 120
        assert int(usage_row["output_tokens"]) == 45
        assert int(usage_row["request_count"]) == 1
        assert float(usage_row["estimated_cost_usd"]) == pytest.approx(0.0009, rel=1e-4)


def test_default_reflection_transport_error_skips_without_spending_quota(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    pulse = store.ensure_primary("user-1")

    pool_store = SharedPoolStore(engine, cipher_required=False)
    pool_store.upsert_provider(
        "openai",
        api_key="sk-shared-err",
        enabled=True,
        default_fast_model="gpt-4o-mini",
        default_smart_model="gpt-4o",
        updated_by_user_id="admin-1",
    )

    class _FailingTransport:
        def stream(self, _request):
            raise RuntimeError("upstream 502 bad gateway")

    monkeypatch.setattr(
        pulse_engine_mod,
        "build_provider_transport",
        lambda *_a, **_kw: _FailingTransport(),
    )

    pe = PulseEngine(engine, store=store, monitor_providers=[_one_delta_provider])
    result = pe.run_cycle("user-1", pulse.pulse_id)

    assert result.llm_called is False
    assert result.tokens_spent == 0
    assert result.skipped_reason == "reflection_error"
    assert store.get_pulse("user-1", pulse.pulse_id).tokens_used_today == 0

    with engine.connect() as conn:
        usage_rows = conn.execute(
            select(instance_shared_usage_daily).where(instance_shared_usage_daily.c.user_id == "user-1")
        ).mappings().all()
        assert usage_rows == []

    events = store.list_audit_events("user-1", pulse.pulse_id, limit=10)
    assert any(e.event_type == "pulse.cycle.skipped" and e.payload.get("reason") == "reflection_error" for e in events)


# ---------------------------------------------------------------------------
# M2: pulse_objectives.autonomy_override in decision, orchestrator, and engine
# ---------------------------------------------------------------------------


def test_objective_autonomy_override_downgrades_and_upgrades_correctly(tmp_path: Path) -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    _seed_project(engine, "user-1", "proj-1", tmp_path)
    pulse = store.ensure_primary("user-1")

    high_scores = DecisionScores(
        relevance=0.9,
        urgency=0.8,
        impact=0.9,
        novelty=0.85,
        confidence=0.9,
        user_receptivity=0.85,
        cost_efficiency=0.9,
    )

    # 1) Downgrade: pulse=3, override=0 -> skipped as autonomy_reactive; orchestrator refuses without approval.
    pulse = store.update_pulse("user-1", pulse.pulse_id, autonomy_level=3, quiet_hours={"enabled": False})
    obj_l0 = store.create_objective("user-1", pulse.pulse_id, title="Freeze prod", autonomy_override=0)
    prop_l0 = ReflectionProposal(
        kind="code_preparation",
        title="Touch frozen service",
        summary_markdown="Summary",
        objective_id=obj_l0.objective_id,
        project_id="proj-1",
        scores=high_scores,
    )
    out_l0 = evaluate_proposal(store, pulse, prop_l0, objective=obj_l0)
    assert out_l0.accepted is False
    assert out_l0.skip_reason == "autonomy_reactive"

    init_l0 = store.create_initiative(
        "user-1",
        pulse.pulse_id,
        kind="investigation",
        title="Frozen check",
        dedupe_key="dedupe-l0",
        objective_id=obj_l0.objective_id,
    )
    orch = PulseOrchestrator(engine, store)
    with pytest.raises(PulseValidationError):
        orch.dispatch_initiative("user-1", pulse, init_l0, approved_by_human=False)

    # 2) Downgrade: pulse=3, override=1 -> accepted as awaiting_approval, MUST NOT orchestrate.
    obj_l1 = store.create_objective("user-1", pulse.pulse_id, title="Careful refactor", autonomy_override=1)
    prop_l1 = ReflectionProposal(
        kind="code_preparation",
        title="Refactor auth",
        summary_markdown="Summary",
        objective_id=obj_l1.objective_id,
        project_id="proj-1",
        scores=high_scores,
    )
    out_l1 = evaluate_proposal(store, pulse, prop_l1, objective=obj_l1)
    assert out_l1.accepted is True
    assert out_l1.should_orchestrate is False
    assert out_l1.target_state == "awaiting_approval"

    init_l1 = store.create_initiative(
        "user-1",
        pulse.pulse_id,
        kind="code_preparation",
        title="Refactor auth",
        dedupe_key="dedupe-l1",
        objective_id=obj_l1.objective_id,
    )
    with pytest.raises(PulseValidationError):
        orch.dispatch_initiative("user-1", pulse, init_l1, approved_by_human=False)

    # 3) Upgrade: pulse=1, override=3 (not tainted) -> allows Level 3 code_preparation & orchestrates via run_cycle.
    pulse = store.update_pulse("user-1", pulse.pulse_id, autonomy_level=1)
    obj_l3 = store.create_objective("user-1", pulse.pulse_id, title="Auto-prep tests", autonomy_override=3)
    prop_l3 = ReflectionProposal(
        kind="code_preparation",
        title="Add regression tests for auth",
        summary_markdown="Clean untainted work",
        objective_id=obj_l3.objective_id,
        project_id="proj-1",
        tainted=False,
        scores=high_scores,
    )
    out_l3 = evaluate_proposal(store, pulse, prop_l3, objective=obj_l3)
    assert out_l3.accepted is True
    assert out_l3.should_orchestrate is True
    assert out_l3.target_state == "running"
    assert out_l3.worktree_branch is not None and out_l3.worktree_branch.startswith("pulse/")

    # Full run_cycle test for upgrade (pulse=1, override=3)
    pe = PulseEngine(
        engine,
        store=store,
        reflection_runner=lambda *_a, **_kw: ReflectionOutput(
            proposals=(
                ReflectionProposal(
                    kind="code_preparation",
                    title="Auto-prepare clean unit tests",
                    summary_markdown="All signals clean",
                    objective_id=obj_l3.objective_id,
                    project_id="proj-1",
                    tainted=False,
                    scores=high_scores,
                ),
            ),
            input_tokens=50,
            output_tokens=20,
            tokens_used=70,
        ),
    )
    res = pe.run_cycle("user-1", pulse.pulse_id, force_reflect=True)
    assert len(res.initiatives_created) == 1
    dispatched = store.get_initiative("user-1", res.initiatives_created[0])
    assert dispatched.state == "running"
    assert dispatched.orchestrated_conversation_id is not None
    assert dispatched.worktree_branch is not None and dispatched.worktree_branch.startswith("pulse/")


# ---------------------------------------------------------------------------
# M3: objective_id ownership in PulseStore.create_initiative & run_cycle sanitization
# ---------------------------------------------------------------------------


def test_create_initiative_rejects_foreign_objective_and_run_cycle_sanitizes_llm_refs(tmp_path: Path) -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    _seed_project(engine, "user-1", "proj-u1", tmp_path / "u1")
    _seed_project(engine, "user-2", "proj-u2", tmp_path / "u2")

    pulse_u1 = store.ensure_primary("user-1")
    extra_u1 = store.create_extra_pulse("user-1", display_name="Work Pulse", slug="work")
    pulse_u2 = store.ensure_primary("user-2")

    obj_u2 = store.create_objective("user-2", pulse_u2.pulse_id, title="User 2 secret objective")
    obj_extra_u1 = store.create_objective("user-1", extra_u1.pulse_id, title="Other pulse objective")

    # PulseStore.create_initiative MUST reject objective_id from another user or another pulse
    with pytest.raises(PulseNotFoundError):
        store.create_initiative(
            "user-1",
            pulse_u1.pulse_id,
            kind="proposal",
            title="Cross-user link attempt",
            dedupe_key="cross-u",
            objective_id=obj_u2.objective_id,
        )

    with pytest.raises(PulseNotFoundError):
        store.create_initiative(
            "user-1",
            pulse_u1.pulse_id,
            kind="proposal",
            title="Cross-pulse link attempt",
            dedupe_key="cross-p",
            objective_id=obj_extra_u1.objective_id,
        )

    # In run_cycle: hallucinated/foreign project_id & objective_id are sanitized to None,
    # and a malformed proposal does not abort remaining proposals in the same cycle.
    high_scores = DecisionScores(0.8, 0.8, 0.8, 0.8, 0.8, 0.8, 0.8)

    def _runner(*_a, **_kw):
        return ReflectionOutput(
            suggested_objectives=(
                {"title": "Valid inferred obj with foreign proj", "project_id": "proj-u2"},
            ),
            proposals=(
                ReflectionProposal(
                    kind="proposal",
                    title="Proposal with foreign refs",
                    summary_markdown="Should be sanitized, not fail",
                    project_id="proj-u2",
                    objective_id=obj_u2.objective_id,
                    scores=high_scores,
                ),
                ReflectionProposal(
                    kind="hallucinated_bad_kind",
                    title="Malformed kind proposal",
                    summary_markdown="Should be skipped without aborting cycle",
                    scores=high_scores,
                ),
                ReflectionProposal(
                    kind="proposal",
                    title="Subsequent valid proposal",
                    summary_markdown="Must still be persisted after malformed item",
                    project_id="proj-u1",
                    scores=high_scores,
                ),
            ),
            input_tokens=40,
            output_tokens=20,
            tokens_used=60,
        )

    pe = PulseEngine(engine, store=store, reflection_runner=_runner, enforce_anchor=False)
    res = pe.run_cycle("user-1", pulse_u1.pulse_id, force_reflect=True)

    assert len(res.objectives_suggested) == 1
    sugg_obj = store.get_objective("user-1", res.objectives_suggested[0])
    assert sugg_obj.project_id is None

    assert len(res.initiatives_created) == 2
    first_init = store.get_initiative("user-1", res.initiatives_created[0])
    assert first_init.title == "Proposal with foreign refs"
    assert first_init.project_id is None
    assert first_init.objective_id is None

    second_init = store.get_initiative("user-1", res.initiatives_created[1])
    assert second_init.title == "Subsequent valid proposal"
    assert second_init.project_id == "proj-u1"


# ---------------------------------------------------------------------------
# m1: stat.S_ISREG check in FilesAndProjectsCollector
# ---------------------------------------------------------------------------


def test_files_collector_skips_non_regular_files_via_s_isreg(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    pulse = store.ensure_primary("user-1")

    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    fifo_like = proj_dir / "notes.md"
    fifo_like.write_text("do not read FIFO", encoding="utf-8")
    _seed_project(engine, "user-1", "proj-fifo", proj_dir)

    real_lstat = os.lstat

    def _fake_lstat(path):
        st = real_lstat(path)
        if Path(path) == fifo_like:
            return os.stat_result((stat.S_IFIFO | 0o600, *st[1:]))
        return st

    def _forbid_preview(_path):
        raise AssertionError("_read_short_preview must never be called for non-regular files")

    monkeypatch.setattr(pulse_collectors.os, "lstat", _fake_lstat)
    monkeypatch.setattr(pulse_collectors, "_read_short_preview", _forbid_preview)

    collector = FilesAndProjectsCollector(profile_files=False)
    deltas, _cursor = collector.collect(engine, pulse, {})
    assert not any(d.source_ref == "notes.md" for d in deltas)


# ---------------------------------------------------------------------------
# m4: quota_constrained short-circuits BEFORE invoking injected reflection_runner
# ---------------------------------------------------------------------------


def test_quota_constrained_skips_before_invoking_injected_reflection_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    pulse = store.ensure_primary("user-1")

    runner_calls = {"count": 0}

    def _runner(*_a, **_kw):
        runner_calls["count"] += 1
        return ReflectionOutput(tokens_used=100)

    def _raise_quota(*_a, **_kw):
        raise ValueError("pulse_quota_constrained")

    monkeypatch.setattr(pulse_engine_mod, "resolve_orin_auto", _raise_quota)

    pe = PulseEngine(
        engine,
        store=store,
        reflection_runner=_runner,
        monitor_providers=[_one_delta_provider],
    )
    res = pe.run_cycle("user-1", pulse.pulse_id)

    assert res.skipped_reason == "quota_constrained"
    assert res.llm_called is False
    assert res.tokens_spent == 0
    assert runner_calls["count"] == 0


# ---------------------------------------------------------------------------
# RT2-1: compose_production_services must NOT inject an unverified sandbox_manager
# ---------------------------------------------------------------------------


def test_rt2_1_compose_production_services_nullifies_unverified_sandbox_manager(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agentos.bootstrap.production import compose_production_services
    from agentos.configuration.mode import RuntimeMode
    from agentos.installation import reset_cached_paths
    from agentos.persistence.postgres.migrate import upgrade
    from agentos.persistence.sqlite import create_local_engine
    from agentos.sandbox import NetworkBackend, SandboxMode, SandboxSelfTestResult

    monkeypatch.setenv("ORIN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", "test-master-key-rt2-1")
    monkeypatch.setenv("ORIN_REQUIRE_SANDBOX", "0")
    reset_cached_paths()

    class _FailingSandboxManager:
        def self_test(self, *, backend_port: int = 49200, timeout_seconds: float = 15.0) -> SandboxSelfTestResult:
            return SandboxSelfTestResult(
                ok=False,
                mode=SandboxMode.NONE,
                network_backend=NetworkBackend.DISABLED,
                diagnostics=["bwrap unavailable"],
                remediation="Install bubblewrap.",
            )

    db_engine = create_local_engine(f"sqlite:///{(tmp_path / 'rt2_1.db').as_posix()}")
    upgrade(db_engine)
    try:
        services = compose_production_services(
            db_engine,
            mode=RuntimeMode.SERVER,
            public_origin="https://orin.test",
            sandbox_manager=_FailingSandboxManager(),
        )
        assert services.capabilities.shell is False
        assert services.capabilities.mcp_stdio is False
        assert services.sandbox_self_test is not None
        assert services.sandbox_self_test.ok is False
        assert services.sandbox_manager is None
        assert services.pulse_engine._sandbox_manager is None
    finally:
        db_engine.dispose()
        reset_cached_paths()


# ---------------------------------------------------------------------------
# RT2-2: force_shared_pool=(route.source == "shared_pool") prevents bypassing 85% quota
# ---------------------------------------------------------------------------


def test_rt2_2_quota_constrained_user_provider_strictly_uses_shared_pool_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import timedelta

    from agentos.agentic import transport_factory as transport_factory_mod
    from agentos.persistence.postgres.provider_api_keys import PostgresProviderApiKeyAdapter
    from agentos.persistence.postgres.quota import QuotaSnapshotStore
    from agentos.persistence.provider_secrets import ProviderSecretCipher
    from agentos.quota.models import QuotaSnapshot
    from agentos.shared_pool.auto_router import resolve_orin_auto

    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", "test-master-key-rt2-2")
    cipher = ProviderSecretCipher.from_environment(required=True)

    engine = _make_engine()
    store = PulseStore(engine)
    pulse = store.ensure_primary("user-1")

    # 1. User has own enabled OpenAI provider with a valid API key...
    key_adapter = PostgresProviderApiKeyAdapter(engine, cipher=cipher)
    key_adapter.add_key(
        {
            "user_id": "user-1",
            "provider": "openai",
            "api_key": "sk-user-private-key-DO-NOT-USE",
            "label": "Personal OpenAI",
        }
    )

    # 2. ...but user's OpenAI quota is at 90% (>= 85% Pulse threshold) with future resets_at.
    now = datetime.now(UTC)
    QuotaSnapshotStore(engine).add(
        "user-1",
        QuotaSnapshot(
            provider="openai",
            window_kind="session_5h",
            used_percent=90.0,
            status="ok",
            resets_at=now + timedelta(hours=2),
            source="test_probe",
            observed_at=now,
        ),
    )

    # 3. Instance Shared Pool also has OpenAI enabled with its own distinct pool key.
    pool_store = SharedPoolStore(engine, cipher=cipher)
    pool_store.upsert_provider(
        "openai",
        api_key="sk-shared-pool-key-ONLY",
        enabled=True,
        default_fast_model="gpt-4o-mini",
        default_smart_model="gpt-4o",
        updated_by_user_id="admin-1",
    )

    # Confirm auto-router skips user's 90% provider and falls back to shared_pool.
    route = resolve_orin_auto(
        engine,
        user_id="user-1",
        task_tier="pulse_reflect",
        cipher=cipher,
        now=now,
    )
    assert route.provider == "openai"
    assert route.source == "shared_pool"

    # Capture transport construction & HTTP credentials without bypassing real build_provider_transport.
    recorded_http_inits: list[dict[str, Any]] = []
    recorded_builder_calls: list[dict[str, Any]] = []

    class _RecordingHttpTransport:
        def __init__(
            self,
            *,
            provider: str,
            base_url: str,
            api_key: str,
            model: str,
            num_ctx: int | None = None,
        ) -> None:
            recorded_http_inits.append(
                {
                    "provider": provider,
                    "base_url": base_url,
                    "api_key": api_key,
                    "model": model,
                    "num_ctx": num_ctx,
                }
            )
            self.provider = provider
            self.base_url = base_url
            self.api_key = api_key
            self.model = model

        def stream(self, _request):
            yield NormalizedStreamItem(
                kind=StreamKind.TEXT,
                text='{"suggested_objectives": [], "proposals": []}',
            )
            yield NormalizedStreamItem(
                kind=StreamKind.USAGE,
                usage=ProviderUsage(input_tokens=140, output_tokens=60, total_tokens=200),
                cost=0.0011,
            )

    monkeypatch.setattr(transport_factory_mod, "HTTPProviderStreamTransport", _RecordingHttpTransport)

    real_build_transport = transport_factory_mod.build_provider_transport

    def _spied_build_transport(*args, **kwargs):
        transport = real_build_transport(*args, **kwargs)
        recorded_builder_calls.append(
            {
                "kwargs": dict(kwargs),
                "transport_type": type(transport),
            }
        )
        return transport

    monkeypatch.setattr(pulse_engine_mod, "build_provider_transport", _spied_build_transport)

    pe = PulseEngine(engine, store=store, monitor_providers=[_one_delta_provider])
    result = pe.run_cycle("user-1", pulse.pulse_id, now=now)

    assert result.llm_called is True
    assert result.skipped_reason is None
    assert result.tokens_spent == 200

    # Verify _invoke_default_reflection propagated force_shared_pool=True and got SharedPoolMeteredTransport.
    assert len(recorded_builder_calls) == 1
    assert recorded_builder_calls[0]["kwargs"].get("force_shared_pool") is True
    assert recorded_builder_calls[0]["transport_type"] is SharedPoolMeteredTransport

    # Verify ONLY the Shared Pool key was used, NEVER the user's quota-constrained key.
    assert len(recorded_http_inits) == 1
    assert recorded_http_inits[0]["api_key"] == "sk-shared-pool-key-ONLY"
    assert recorded_http_inits[0]["api_key"] != "sk-user-private-key-DO-NOT-USE"

    # Verify Shared Pool usage was metered strictly 1x (no double-counting, no cross-billing).
    with engine.connect() as conn:
        usage_rows = conn.execute(
            select(instance_shared_usage_daily).where(instance_shared_usage_daily.c.user_id == "user-1")
        ).mappings().all()
        assert len(usage_rows) == 1
        usage_row = usage_rows[0]
        assert int(usage_row["input_tokens"]) == 140
        assert int(usage_row["output_tokens"]) == 60
        assert int(usage_row["request_count"]) == 1
        assert float(usage_row["estimated_cost_usd"]) == pytest.approx(0.0011, rel=1e-4)
