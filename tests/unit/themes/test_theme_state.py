"""Unit tests for ThemeStateRepository: defaults, atomic upserts, concurrency, validation and isolation."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, select

from agentos.persistence.postgres.schema import (
    metadata,
    user_theme_css_approvals,
    user_theme_state,
)
from agentos.themes.models import ThemeValidationError
from agentos.themes.state import (
    BUILTIN_MODES,
    MAX_THEME_REF_LENGTH,
    ThemeState,
    ThemeStateRepository,
    validate_theme_ref,
)


def _memory_repo() -> tuple[sa.Engine, ThemeStateRepository]:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(engine)
    return engine, ThemeStateRepository(engine)


def test_get_without_row_returns_defaults_without_persisting() -> None:
    engine, repo = _memory_repo()
    try:
        state = repo.get("user-empty")
        assert isinstance(state, ThemeState)
        assert state.user_id == "user-empty"
        assert state.general_ref is None
        assert state.chat_ref is None
        assert state.code_ref is None
        assert state.pulse_ref is None
        assert state.use_theme_layout is True
        assert state.revision == 0
        assert state.updated_at is None
        assert state.refs == {
            "general": None,
            "chat": None,
            "code": None,
            "pulse": None,
        }

        with engine.connect() as conn:
            count = conn.execute(
                select(sa.func.count()).select_from(user_theme_state)
            ).scalar_one()
        assert count == 0
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "valid_ref",
    [
        None,
        *[f"builtin:{mode}" for mode in BUILTIN_MODES],
        "preset:manga",
        "preset:cyberpunk-neon",
        "preset:pixel_retro_01",
        "custom:thm_01",
        "custom:550e8400-e29b-41d4-a716-446655440000",
        "custom:" + ("a" * (MAX_THEME_REF_LENGTH - len("custom:"))),
        "preset:" + ("b" * (MAX_THEME_REF_LENGTH - len("preset:"))),
    ],
)
def test_validate_theme_ref_accepts_valid_formats(valid_ref: str | None) -> None:
    assert validate_theme_ref(valid_ref) == valid_ref


@pytest.mark.parametrize(
    "invalid_ref",
    [
        "",
        "   ",
        "dark",
        "builtin:",
        "builtin:neon",
        "builtin:DARK",
        "builtin:dark\n",
        "preset:",
        "preset:Manga",
        "preset:manga\n",
        "preset:../escape",
        "preset:a/b",
        "preset:a.b",
        "preset:-leading-dash",
        "custom:",
        "custom:abc\n",
        "custom:../escape",
        "custom:a/b",
        "custom:a\\b",
        "custom:a:b",
        "custom:a.b",
        "custom:with space",
        "other:abc",
        "custom:" + ("a" * (MAX_THEME_REF_LENGTH - len("custom:") + 1)),
        "preset:" + ("b" * (MAX_THEME_REF_LENGTH - len("preset:") + 1)),
        123,
        ["builtin:dark"],
    ],
)
def test_validate_theme_ref_rejects_invalid_formats(invalid_ref: object) -> None:
    with pytest.raises((ThemeValidationError, ValueError)):
        validate_theme_ref(invalid_ref)  # type: ignore[arg-type]


def test_partial_updates_preserve_other_fields_and_increment_revision() -> None:
    engine, repo = _memory_repo()
    try:
        s1 = repo.update("u1", refs={"general": "builtin:carbon", "chat": "custom:theme_a"})
        assert s1.revision == 1
        assert s1.general_ref == "builtin:carbon"
        assert s1.chat_ref == "custom:theme_a"
        assert s1.code_ref is None
        assert s1.pulse_ref is None
        assert s1.use_theme_layout is True
        assert s1.updated_at is not None

        # Partial update on code_ref + use_theme_layout preserves general_ref and chat_ref
        s2 = repo.update("u1", refs={"code": "preset:manga"}, use_theme_layout=False)
        assert s2.revision == 2
        assert s2.general_ref == "builtin:carbon"
        assert s2.chat_ref == "custom:theme_a"
        assert s2.code_ref == "preset:manga"
        assert s2.pulse_ref is None
        assert s2.use_theme_layout is False

        # Explicitly setting a ref to None clears only that ref, preserving use_theme_layout=False
        s3 = repo.update("u1", refs={"chat": None})
        assert s3.revision == 3
        assert s3.general_ref == "builtin:carbon"
        assert s3.chat_ref is None
        assert s3.code_ref == "preset:manga"
        assert s3.use_theme_layout is False

        # Reject invalid scope key or non-bool use_theme_layout without touching revision
        with pytest.raises((ThemeValidationError, ValueError)):
            repo.update("u1", refs={"unknown_scope": "builtin:dark"})
        with pytest.raises((ThemeValidationError, ValueError)):
            repo.update("u1", use_theme_layout="false")  # type: ignore[arg-type]
        with pytest.raises((ThemeValidationError, ValueError)):
            repo.update("u1", refs={"pulse": "builtin:dark\n"})

        assert repo.get("u1").revision == 3
    finally:
        engine.dispose()


def test_bump_increments_revision_for_missing_and_existing_user() -> None:
    engine, repo = _memory_repo()
    try:
        b1 = repo.bump("u-new")
        assert b1.revision == 1
        assert b1.use_theme_layout is True
        assert b1.general_ref is None

        repo.update("u-new", refs={"pulse": "preset:neon"}, use_theme_layout=False)
        b2 = repo.bump("u-new")
        assert b2.revision == 3
        assert b2.pulse_ref == "preset:neon"
        assert b2.use_theme_layout is False
    finally:
        engine.dispose()


def test_clear_theme_nulls_matching_refs_removes_approvals_and_bumps_revision() -> None:
    engine, repo = _memory_repo()
    try:
        sha_a = "a" * 64
        sha_b = "b" * 64
        sha_other = "c" * 64

        repo.update(
            "u1",
            refs={
                "general": "custom:t1",
                "chat": "custom:t2",
                "code": "custom:t1",
                "pulse": "preset:manga",
            },
            use_theme_layout=False,
        )
        repo.approve_css("u1", "t1", sha_a)
        repo.approve_css("u1", "t1", sha_b)
        repo.approve_css("u1", "t2", sha_other)

        assert repo.is_css_approved("u1", "t1", sha_a) is True
        assert repo.is_css_approved("u1", "t1", sha_b) is True
        assert repo.is_css_approved("u1", "t2", sha_other) is True

        before_rev = repo.get("u1").revision
        cleared = repo.clear_theme("u1", "t1")

        assert cleared.general_ref is None
        assert cleared.chat_ref == "custom:t2"
        assert cleared.code_ref is None
        assert cleared.pulse_ref == "preset:manga"
        assert cleared.use_theme_layout is False
        assert cleared.revision == before_rev + 1

        assert repo.is_css_approved("u1", "t1", sha_a) is False
        assert repo.is_css_approved("u1", "t1", sha_b) is False
        assert repo.is_css_approved("u1", "t2", sha_other) is True

        # Clearing a theme for a user with no row still records revision bump cleanly
        empty_cleared = repo.clear_theme("u-no-row", "t1")
        assert empty_cleared.revision == 1
        assert empty_cleared.general_ref is None
    finally:
        engine.dispose()


def test_css_approval_validation_idempotency_and_user_isolation() -> None:
    engine, repo = _memory_repo()
    try:
        sha1 = "0123456789abcdef" * 4
        sha2 = "fedcba9876543210" * 4

        assert repo.is_css_approved("user-a", "theme-1", sha1) is False

        st1 = repo.approve_css("user-a", "theme-1", sha1)
        assert st1.revision == 1
        assert repo.is_css_approved("user-a", "theme-1", sha1) is True
        assert repo.is_css_approved("user-a", "theme-1", sha2) is False
        assert repo.is_css_approved("user-b", "theme-1", sha1) is False

        # Re-approving the same hash is idempotent (no PK collision)
        st2 = repo.approve_css("user-a", "theme-1", sha1)
        assert st2.revision == 2
        assert repo.is_css_approved("user-a", "theme-1", sha1) is True

        # User B mutations do not leak into User A
        repo.update("user-b", refs={"general": "custom:theme-1"}, use_theme_layout=False)
        repo.approve_css("user-b", "theme-1", sha1)
        repo.clear_theme("user-b", "theme-1")

        assert repo.is_css_approved("user-b", "theme-1", sha1) is False
        assert repo.is_css_approved("user-a", "theme-1", sha1) is True
        assert repo.get("user-a").revision == 2
        assert repo.get("user-b").revision == 3

        # Invalid sha256 or theme_id rejected on approve_css
        with pytest.raises((ThemeValidationError, ValueError)):
            repo.approve_css("user-a", "theme-1", "not-a-sha")
        with pytest.raises((ThemeValidationError, ValueError)):
            repo.approve_css("user-a", "theme-1", "A" * 64)
        with pytest.raises((ThemeValidationError, ValueError)):
            repo.approve_css("user-a", "theme-1", sha1 + "\n")
        with pytest.raises((ThemeValidationError, ValueError)):
            repo.approve_css("user-a", "../bad", sha1)

        with engine.connect() as conn:
            rows = conn.execute(select(user_theme_css_approvals)).mappings().all()
        assert len(rows) == 1
        assert rows[0]["user_id"] == "user-a"
    finally:
        engine.dispose()


def test_concurrent_updates_from_distinct_connections_never_lose_revision_increments(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "concurrent_themes.db"
    url = f"sqlite+pysqlite:///{db_path.as_posix()}"

    setup_engine = create_engine(url, connect_args={"timeout": 30})
    try:
        with setup_engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA journal_mode=WAL")
        metadata.create_all(setup_engine)
    finally:
        setup_engine.dispose()

    worker_count = 8
    updates_per_worker = 5
    barrier = threading.Barrier(worker_count)
    errors: list[BaseException] = []
    observed_revisions: list[int] = []
    lock = threading.Lock()
    scopes = ("general", "chat", "code", "pulse")

    def _worker(worker_idx: int) -> None:
        # Distinct engine & SQLite connection per thread to simulate multi-process writers
        eng = create_engine(url, connect_args={"timeout": 30})
        repo = ThemeStateRepository(eng)
        scope = scopes[worker_idx % len(scopes)]
        try:
            barrier.wait(timeout=10.0)
            for step in range(updates_per_worker):
                ref = f"custom:w{worker_idx}_s{step}"
                st = repo.update("user-concurrent", refs={scope: ref})
                with lock:
                    observed_revisions.append(st.revision)
        except BaseException as exc:  # pragma: no cover - surfaced by assert below
            with lock:
                errors.append(exc)
        finally:
            eng.dispose()

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(worker_count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30.0)

    assert errors == []
    expected_total = worker_count * updates_per_worker
    assert sorted(observed_revisions) == list(range(1, expected_total + 1))

    verify_engine = create_engine(url)
    try:
        final_state = ThemeStateRepository(verify_engine).get("user-concurrent")
        assert final_state.revision == expected_total
        assert final_state.general_ref is not None
        assert final_state.chat_ref is not None
        assert final_state.code_ref is not None
        assert final_state.pulse_ref is not None
    finally:
        verify_engine.dispose()
