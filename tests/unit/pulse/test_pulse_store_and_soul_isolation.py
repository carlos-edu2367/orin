from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, insert

from agentos.events.signal_bus import ActivitySignalBus, set_activity_signal_bus
from agentos.memory.consolidation import MemoryConsolidator, resolve_primary_pulse_soul_path
from agentos.memory.friend_persona import FriendPersonaStore
from agentos.persistence.postgres.schema import metadata, projects
from agentos.pulse.feedback import PulseFeedbackService
from agentos.pulse.models import (
    PulseConflictError,
    PulseNotFoundError,
    PulsePrimaryDeleteError,
    PulseValidationError,
)
from agentos.pulse.persona import (
    DEFAULT_TRAITS,
    TRAIT_BOUNDS,
    apply_trait_deltas,
    clamp_traits,
    compile_persona_rubric,
    legacy_orb_theme_to_mascot_config,
)
from agentos.pulse.soul_sync import (
    PulseSoulSync,
    parse_soul_markdown,
    patch_frontmatter_candor,
    validate_pulse_slug,
)
from agentos.pulse.store import PulseStore
from agentos.pulse.templates import get_template, list_templates, parse_pulse_from_prompt


def _make_engine():
    engine = create_engine("sqlite:///:memory:", future=True)
    metadata.create_all(engine)
    return engine


def _seed_project(engine, user_id: str, project_id: str, *, archived: bool = False) -> None:
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(projects).values(
                project_id=project_id,
                user_id=user_id,
                workspace_id=f"ws_{project_id}",
                name=f"Project {project_id}",
                description="",
                created_at=now,
                updated_at=now,
                archived_at=now if archived else None,
            )
        )


def test_templates_gallery_and_prompt_parser() -> None:
    templates = list_templates()
    ids = {t.template_id for t in templates}
    assert ids == {"personal", "business", "research", "creative", "finance", "engineering"}
    for tpl in templates:
        fetched = get_template(tpl.template_id)
        assert fetched == tpl
        assert fetched.traits["candor"] >= 0.50
        assert fetched.check_interval_minutes >= 15

    with pytest.raises(PulseValidationError):
        get_template("nonexistent")

    trip = parse_pulse_from_prompt("Create a Pulse to track my trip to Japan")
    assert trip.template_id == "personal"
    assert "Japan" in trip.display_name or "Trip" in trip.display_name
    assert "Japan" in trip.initial_objective_title

    ci = parse_pulse_from_prompt("Monitor our backend deploy and CI failures")
    assert ci.template_id == "engineering"
    assert "CI" in ci.display_name or "Backend" in ci.display_name

    study = parse_pulse_from_prompt("Help me study Japanese grammar")
    assert study.template_id == "research"
    assert "Japanese" in study.initial_objective_title


def test_persona_bounds_deltas_and_neutral_english_rubric() -> None:
    clamped = clamp_traits({"candor": 0.05, "sarcasm": 9.0, "warmth": -1.0})
    assert clamped["candor"] == pytest.approx(TRAIT_BOUNDS["candor"][0])
    assert clamped["sarcasm"] == pytest.approx(TRAIT_BOUNDS["sarcasm"][1])
    assert clamped["warmth"] == pytest.approx(TRAIT_BOUNDS["warmth"][0])

    stepped = apply_trait_deltas(DEFAULT_TRAITS, {"warmth": 0.9, "candor": -0.9})
    assert stepped["warmth"] == pytest.approx(DEFAULT_TRAITS["warmth"] + 0.03)
    assert stepped["candor"] == pytest.approx(DEFAULT_TRAITS["candor"] - 0.03)

    rubric = compile_persona_rubric(
        {"candor": 0.1},
        "buddy",
        ["Prefer concise answers."],
        display_name="Atlas",
        user_nickname="Alex",
        response_language="ja",
        role_summary="Track CI health",
    )
    assert "Pulse Personality Rubric" in rubric
    assert "Atlas" in rubric
    assert "Alex" in rubric
    assert "Respond in ja" in rubric
    assert "candor=0.50" in rubric
    assert "Track CI health" in rubric
    assert "Rubrica de Personalidade" not in rubric

    cfg = legacy_orb_theme_to_mascot_config("ocean")
    assert cfg["palette"] == "ocean"
    assert cfg["legacy_orb_theme"] == "ocean"


def test_pulse_store_crud_isolation_projects_and_primary_protection() -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    _seed_project(engine, "user-a", "proj-a")
    _seed_project(engine, "user-a", "proj-a-archived", archived=True)
    _seed_project(engine, "user-b", "proj-b")

    primary_a = store.ensure_primary("user-a")
    assert primary_a.is_primary is True
    assert primary_a.slug == "main"
    # Idempotent
    assert store.ensure_primary("user-a").pulse_id == primary_a.pulse_id

    # Primary cannot be deleted
    with pytest.raises(PulsePrimaryDeleteError):
        store.delete_pulse("user-a", primary_a.pulse_id)

    # Cross-profile project rejected with PulseNotFoundError
    with pytest.raises(PulseNotFoundError):
        store.create_extra_pulse("user-a", display_name="Rogue", scoped_project_ids=["proj-b"])

    # Archived project rejected
    with pytest.raises(PulseNotFoundError):
        store.create_extra_pulse("user-a", display_name="Archived", scoped_project_ids=["proj-a-archived"])

    # Create extra pulse via from_prompt + owned project
    extra = store.create_extra_pulse(
        "user-a",
        from_prompt="Monitor our backend deploy and CI failures",
        scoped_project_ids=["proj-a"],
        response_language="es",
    )
    assert extra.is_primary is False
    assert extra.template_id == "engineering"
    assert extra.scoped_project_ids == ("proj-a",)
    assert extra.response_language == "es"

    # First declared active objective created automatically from from_prompt
    objs = store.list_objectives("user-a", pulse_id=extra.pulse_id)
    assert len(objs) == 1
    assert objs[0].source_kind == "declared"
    assert objs[0].status == "active"

    # Cross-profile read/update/delete returns PulseNotFoundError
    with pytest.raises(PulseNotFoundError):
        store.get_pulse("user-b", extra.pulse_id)
    with pytest.raises(PulseNotFoundError):
        store.update_pulse("user-b", extra.pulse_id, display_name="Hijack")
    with pytest.raises(PulseNotFoundError):
        store.delete_pulse("user-b", extra.pulse_id)

    # Validation checks on update_pulse
    with pytest.raises(PulseValidationError):
        store.update_pulse("user-a", extra.pulse_id, check_interval_minutes=5)
    with pytest.raises(PulseValidationError):
        store.update_pulse("user-a", extra.pulse_id, autonomy_level=5)

    updated = store.update_pulse(
        "user-a",
        extra.pulse_id,
        traits={"candor": 0.10},
        status="paused",
    )
    assert updated.traits["candor"] == pytest.approx(0.50)
    assert updated.status == "paused"

    # Status change emitted an event
    audit = store.list_audit_events("user-a", extra.pulse_id)
    assert any(ev.event_type == "pulse.status.changed" and ev.payload["to"] == "paused" for ev in audit)

    # Listing returns primary first with counts
    listed = store.list_pulses("user-a")
    assert [p.pulse_id for p in listed] == [primary_a.pulse_id, extra.pulse_id]
    assert listed[1].active_objectives_count == 1

    # Duplicate explicit slug raises PulseConflictError
    with pytest.raises(PulseConflictError):
        store.create_extra_pulse("user-a", display_name="Dup", slug=extra.slug)

    # Deleting extra pulse succeeds
    store.delete_pulse("user-a", extra.pulse_id)
    with pytest.raises(PulseNotFoundError):
        store.get_pulse("user-a", extra.pulse_id)


def test_budget_rollover_atomic_lease_inferred_objective_and_feed_pagination() -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    pulse = store.ensure_primary("user-a")
    store.update_pulse("user-a", pulse.pulse_id, daily_token_budget=1000)

    day1 = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    day2 = datetime(2026, 12, 5, 1, 0, tzinfo=UTC)

    assert store.remaining_daily_tokens("user-a", pulse.pulse_id, now=day1) == 1000
    after_600 = store.record_tokens_spent("user-a", pulse.pulse_id, 600, now=day1)
    assert after_600.tokens_used_today == 600
    assert after_600.status == "active"
    assert store.remaining_daily_tokens("user-a", pulse.pulse_id, now=day1) == 400

    after_cap = store.record_tokens_spent("user-a", pulse.pulse_id, 500, now=day1)
    assert after_cap.status == "quota_limited"
    assert store.remaining_daily_tokens("user-a", pulse.pulse_id, now=day1) == 0

    # Next UTC day resets budget
    assert store.remaining_daily_tokens("user-a", pulse.pulse_id, now=day2) == 1000
    after_rollover = store.record_tokens_spent("user-a", pulse.pulse_id, 100, now=day2)
    assert after_rollover.tokens_used_today == 100
    assert after_rollover.status == "active"

    # Atomic cycle lease
    t0 = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    assert store.acquire_cycle_lease(pulse.pulse_id, "worker-1", ttl_seconds=180, now=t0) is True
    assert store.acquire_cycle_lease(pulse.pulse_id, "worker-2", ttl_seconds=180, now=t0 + timedelta(seconds=30)) is False
    # After TTL expiration, worker-2 can claim
    assert store.acquire_cycle_lease(pulse.pulse_id, "worker-2", ttl_seconds=180, now=t0 + timedelta(seconds=181)) is True
    assert store.release_cycle_lease(pulse.pulse_id, "worker-1") is False
    assert store.release_cycle_lease(pulse.pulse_id, "worker-2") is True

    # Inferred objectives MUST always enter as status="suggested"
    inferred = store.create_objective(
        "user-a",
        pulse.pulse_id,
        title="Ship Q4 dashboard",
        source_kind="inferred",
        status="active",
        tainted=True,
    )
    assert inferred.status == "suggested"
    assert inferred.tainted is True

    # Initiatives, dedupe, and cursor pagination
    base_ts = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)
    created_ids: list[str] = []
    for i in range(5):
        item = store.create_initiative(
            "user-a",
            pulse.pulse_id,
            kind="proposal",
            title=f"Initiative {i}",
            dedupe_key=f"dedupe-{i}",
            state="ready",
            topic_tags=("ci", f"tag-{i}"),
            created_at=base_ts + timedelta(seconds=i if i < 3 else 2),
        )
        created_ids.append(item.initiative_id)

    assert store.has_recent_dedupe_key(pulse.pulse_id, "dedupe-0", within_days=7, now=base_ts + timedelta(days=1)) is True
    assert store.has_recent_dedupe_key(pulse.pulse_id, "dedupe-0", within_days=1, now=base_ts + timedelta(days=5)) is False

    page1, cursor1 = store.list_feed("user-a", pulse_id=pulse.pulse_id, limit=2)
    assert len(page1) == 2
    assert cursor1 is not None
    page2, cursor2 = store.list_feed("user-a", pulse_id=pulse.pulse_id, cursor=cursor1, limit=2)
    assert len(page2) == 2
    assert cursor2 is not None
    page3, cursor3 = store.list_feed("user-a", pulse_id=pulse.pulse_id, cursor=cursor2, limit=2)
    assert len(page3) == 1
    assert cursor3 is None

    all_paged_ids = [item.initiative_id for item in (*page1, *page2, *page3)]
    assert len(set(all_paged_ids)) == 5
    assert set(all_paged_ids) == set(created_ids)

    # Cursors
    assert store.get_cursor(pulse.pulse_id, "conversations") == {}
    store.set_cursor("user-a", pulse.pulse_id, "conversations", {"last_seq": 42}, last_delta_count=3)
    assert store.get_cursor(pulse.pulse_id, "conversations") == {"last_seq": 42}


def test_events_notify_signal_bus_and_pruning() -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    pulse = store.ensure_primary("user-a")

    notified: list[str] = []

    class CapturingBus(ActivitySignalBus):
        def notify(self, key: str) -> None:
            notified.append(key)
            super().notify(key)

    previous = set_activity_signal_bus(CapturingBus())
    try:
        old_ts = datetime(2026, 11, 1, 0, 0, tzinfo=UTC)
        new_ts = datetime(2026, 12, 4, 0, 0, tzinfo=UTC)
        store.emit_event("user-a", pulse.pulse_id, "pulse.cycle.skipped", {"reason": "no_delta"}, created_at=old_ts)
        for idx in range(5):
            store.emit_event(
                "user-a",
                pulse.pulse_id,
                "pulse.initiative.created",
                {"n": idx},
                created_at=new_ts + timedelta(seconds=idx),
            )
    finally:
        set_activity_signal_bus(previous)

    assert "user:user-a" in notified
    removed = store.prune_old_events(older_than_days=7, max_per_user=3, now=datetime(2026, 12, 4, 1, 0, tzinfo=UTC))
    assert removed == 3  # 1 aged + 2 over max_per_user=3
    remaining = store.list_audit_events("user-a", pulse.pulse_id, limit=20)
    assert len(remaining) == 3


def test_soul_sync_profile_isolation_anti_traversal_and_local_legacy_migration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = _make_engine()
    store = PulseStore(engine)

    # 1. Anti-traversal validation
    for bad_slug in ("../escape", "a/b", "UpperCase", "", ".hidden", "foo\\bar"):
        with pytest.raises(PulseValidationError):
            validate_pulse_slug(bad_slug)

    # 2. Multi-profile server isolation via explicit data_dir (and FriendPersonaStore + consolidation)
    data_dir = tmp_path / "server_data"
    sync_server = PulseSoulSync(profile_files=True, data_dir=data_dir)
    pulse_a = store.ensure_primary("user-a")
    pulse_b = store.ensure_primary("user-b")

    path_a = sync_server.soul_path("user-a", "main")
    path_b = sync_server.soul_path("user-b", "main")
    assert path_a != path_b
    assert "user-a" in path_a.parts
    assert "user-b" in path_b.parts

    sync_server.write_soul(pulse_a)
    sync_server.write_soul(pulse_b)
    assert path_a.is_file() and path_b.is_file()

    # External edit with candor=0.10 must be clamped to >= 0.50 on sync
    path_a.write_text(
        "---\n"
        "display_name: Nova\n"
        "bond_stage: close_friend\n"
        "affinity_score: 70.0\n"
        "traits:\n"
        "  candor: 0.10\n"
        "  warmth: 0.90\n"
        "---\n"
        "# Nova — SOUL.md\n\n"
        "## Style & Collaboration Notes\n"
        "- Be crisp and analytical\n",
        encoding="utf-8",
    )
    synced_a = sync_server.sync_from_disk_if_modified(store, pulse_a)
    assert synced_a.display_name == "Nova"
    assert synced_a.traits["candor"] == pytest.approx(0.50)
    assert synced_a.traits["warmth"] == pytest.approx(0.90)
    assert "Be crisp and analytical" in synced_a.style_notes
    # User B remains untouched
    assert store.get_pulse("user-b", pulse_b.pulse_id).display_name == "Pulse"

    # remove_pulse_dir refuses main and deletes extra
    with pytest.raises(PulsePrimaryDeleteError):
        sync_server.remove_pulse_dir("user-a", "main")
    extra_a = store.create_extra_pulse("user-a", display_name="Deploy Bot", slug="deploy-bot")
    extra_path = sync_server.soul_path("user-a", extra_a.slug)
    sync_server.write_soul(extra_a)
    assert extra_path.is_file()
    assert sync_server.remove_pulse_dir("user-a", extra_a.slug) is True
    assert not extra_path.exists()

    # FriendPersonaStore & consolidation isolate per user_id in profile_files=True mode
    fp_store = FriendPersonaStore(engine, profile_files=True, data_dir=data_dir)
    assert fp_store.soul_file_path("user-a") == path_a
    assert fp_store.soul_file_path("user-b") == path_b
    assert resolve_primary_pulse_soul_path("user-a", profile_files=True, data_dir=data_dir) == path_a

    consolidator = MemoryConsolidator(
        SimpleNamespace(),
        provider_name="local",
        model_id="test",
        memory_store=SimpleNamespace(),
        user_id="user-a",
        soul_sync=sync_server,
    )
    assert consolidator.primary_soul_path() == path_a

    # 3. Local mode idempotent migration from legacy <user_dir>/friend/SOUL.md
    local_user_dir = tmp_path / "local_orin"
    monkeypatch.setenv("ORIN_USER_DIR", str(local_user_dir))
    legacy_file = local_user_dir / "friend" / "SOUL.md"
    legacy_file.parent.mkdir(parents=True, exist_ok=True)
    legacy_file.write_text(
        "---\n"
        "display_name: LegacyCompanion\n"
        "traits:\n"
        "  candor: 0.80\n"
        "---\n"
        "# LegacyCompanion — SOUL.md\n\n"
        "- Keep legacy style\n",
        encoding="utf-8",
    )
    sync_local = PulseSoulSync(profile_files=False)
    migrated_path = sync_local.soul_path("local-user", "main")
    assert migrated_path == (local_user_dir / "pulses" / "main" / "SOUL.md").resolve()
    assert migrated_path.is_file()
    assert "LegacyCompanion" in migrated_path.read_text(encoding="utf-8")


def test_feedback_service_ema_weights_and_never_modifies_autonomy() -> None:
    engine = _make_engine()
    store = PulseStore(engine)
    feedback = PulseFeedbackService(engine)

    pulse = store.ensure_primary("user-a")
    store.update_pulse("user-a", pulse.pulse_id, autonomy_level=1)

    for _ in range(25):
        feedback.record_feedback("user-a", pulse.pulse_id, "approve", topic_tags=("deploy", "ci"))
    for _ in range(25):
        feedback.record_feedback("user-a", pulse.pulse_id, "reject", topic_tags=("marketing",))

    weights = feedback.get_topic_weights(pulse.pulse_id)
    assert 0.9 < weights["deploy"] <= 1.0
    assert -1.0 <= weights["marketing"] < -0.9

    # Strict invariant: autonomy_level MUST remain untouched
    assert store.get_pulse("user-a", pulse.pulse_id).autonomy_level == 1

    # Cross-profile feedback rejected
    with pytest.raises(PulseNotFoundError):
        feedback.record_feedback("user-b", pulse.pulse_id, "helpful", topic_tags=("ci",))


def test_soul_markdown_parser_and_candor_patcher_yaml_edge_cases() -> None:
    """Unit coverage for inline comments, quoted floats, non-finite values, YAML flow traits, and section-scoped notes."""
    # 1. Non-finite values (nan, inf, -inf) are rejected by parser and clamped to 0.50 by patcher
    for bad_token in ("nan", "inf", "-inf", ".nan", "-.inf"):
        md = f"---\ntraits:\n  candor: {bad_token} # edge\n  warmth: \"0.85\"\n---\nBody\n"
        parsed = parse_soul_markdown(md)
        assert "candor" not in parsed["traits"]
        assert parsed["traits"]["warmth"] == pytest.approx(0.85)
        patched_md, patched = patch_frontmatter_candor(md)
        assert patched is True
        assert "  candor: 0.50 # edge" in patched_md
        reparsed = parse_soul_markdown(patched_md)
        assert reparsed["traits"]["candor"] == pytest.approx(0.50)

    # 2. Inline flow mapping with quoted values and low/non-finite candor
    flow_md = '---\ntraits: {candor: 0.1, warmth: "0.8"} # inline\n---\nBody\n'
    parsed_flow = parse_soul_markdown(flow_md)
    assert parsed_flow["traits"]["candor"] == pytest.approx(0.1)
    assert parsed_flow["traits"]["warmth"] == pytest.approx(0.8)
    patched_flow, flow_changed = patch_frontmatter_candor(flow_md)
    assert flow_changed is True
    assert patched_flow == '---\ntraits: {candor: 0.50, warmth: "0.8"} # inline\n---\nBody\n'
    assert parse_soul_markdown(patched_flow)["traits"]["candor"] == pytest.approx(0.50)

    flow_nan_md = "---\ntraits: {warmth: 0.7, candor: nan}\n---\nBody\n"
    patched_flow_nan, nan_changed = patch_frontmatter_candor(flow_nan_md)
    assert nan_changed is True
    assert patched_flow_nan == "---\ntraits: {warmth: 0.7, candor: 0.50}\n---\nBody\n"

    # 3. style_notes collected strictly inside Style & Collaboration Notes heading
    scoped_notes_md = (
        "---\n"
        "display_name: Scoped\n"
        "---\n"
        "# Scoped — SOUL.md\n"
        "- Bullet before style section\n\n"
        "## Style & Collaboration Notes\n"
        "- Keep replies sharp\n\n"
        "## Custom Rituals\n"
        "- Review PRs\n"
    )
    parsed_scoped = parse_soul_markdown(scoped_notes_md)
    assert parsed_scoped["has_style_notes_section"] is True
    assert parsed_scoped["style_notes"] == ["Keep replies sharp"]


def test_transition_initiative_state_atomic_cas_concurrency(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    db_path = tmp_path / "pulse_cas.db"
    engine = create_engine(
        f"sqlite+pysqlite:///{db_path.as_posix()}",
        future=True,
        connect_args={"timeout": 30, "check_same_thread": False},
    )
    try:
        metadata.create_all(engine)
        store = PulseStore(engine)
        pulse = store.ensure_primary("user-a")
        initiative = store.create_initiative(
            "user-a",
            pulse.pulse_id,
            kind="proposal",
            title="Ship migration",
            dedupe_key="cas-dedupe-1",
            state="awaiting_approval",
        )

        # Cross-user CAS fails safely
        assert (
            store.transition_initiative_state(
                "user-b",
                initiative.initiative_id,
                expected_states=("awaiting_approval",),
                new_state="approved",
                resolved_via="web",
            )
            is None
        )

        # Invalid states raise PulseValidationError
        with pytest.raises(PulseValidationError):
            store.transition_initiative_state(
                "user-a",
                initiative.initiative_id,
                expected_states=(),
                new_state="approved",
            )
        with pytest.raises(PulseValidationError):
            store.transition_initiative_state(
                "user-a",
                initiative.initiative_id,
                expected_states=("awaiting_approval",),
                new_state="nonexistent_state",
            )

        # Concurrent callers racing to approve/reject the same initiative:
        # strictly ONE caller must win the CAS transition.
        surfaces = ("web", "discord", "android", "desktop", "web", "discord", "mobile", "api")
        now = datetime.now(UTC)

        def _compete(surface: str):
            return store.transition_initiative_state(
                "user-a",
                initiative.initiative_id,
                expected_states=("awaiting_approval",),
                new_state="approved",
                resolved_via=surface,
                resolved_at=now,
            )

        with ThreadPoolExecutor(max_workers=len(surfaces)) as pool:
            results = list(pool.map(_compete, surfaces))

        winners = [item for item in results if item is not None]
        assert len(winners) == 1
        assert winners[0].state == "approved"
        assert winners[0].resolved_via in surfaces
        assert winners[0].resolved_at is not None

        # Subsequent CAS expecting awaiting_approval returns None
        assert (
            store.transition_initiative_state(
                "user-a",
                initiative.initiative_id,
                expected_states=("awaiting_approval",),
                new_state="rejected",
                resolved_via="discord",
            )
            is None
        )
    finally:
        engine.dispose()

