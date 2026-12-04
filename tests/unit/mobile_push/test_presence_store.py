"""Unit tests for multi-tab and multi-surface PresenceStore."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from agentos.mobile_push.presence import PresenceStore
from agentos.persistence.postgres.migrate import upgrade
from agentos.persistence.sqlite import create_local_engine


def _store(tmp_path, start: datetime) -> tuple[PresenceStore, list[datetime]]:
    engine = create_local_engine(f"sqlite:///{tmp_path / 'presence.db'}")
    upgrade(engine)
    now_box = [start]
    return PresenceStore(engine, clock=lambda: now_box[0]), now_box


def test_multitab_focus_and_secondary_blur_does_not_clear_primary_tab(tmp_path) -> None:
    t0 = datetime(2026, 12, 4, 18, 0, 0, tzinfo=UTC)
    store, now_box = _store(tmp_path, t0)

    # Tab 1 focused, Tab 2 focused
    store.record_heartbeat("u1", surface="web", client_id="tab-1", window_focused=True, active_conversation_id="conv-1")
    store.record_heartbeat("u1", surface="web", client_id="tab-2", window_focused=True)
    assert store.is_user_actively_present("u1") is True

    # Secondary tab blurs -> primary tab is still focused so user remains actively present
    now_box[0] = t0 + timedelta(seconds=10)
    store.record_heartbeat("u1", surface="web", client_id="tab-2", window_focused=False)
    assert store.is_user_actively_present("u1") is True

    # Primary tab also blurs -> user is no longer actively present
    now_box[0] = t0 + timedelta(seconds=15)
    store.record_heartbeat("u1", surface="web", client_id="tab-1", window_focused=False)
    assert store.is_user_actively_present("u1") is False


def test_mobile_surface_does_not_mark_web_desktop_present(tmp_path) -> None:
    t0 = datetime(2026, 12, 4, 18, 0, 0, tzinfo=UTC)
    store, _ = _store(tmp_path, t0)

    store.record_heartbeat("u1", surface="mobile", client_id="android-1", window_focused=True)
    assert store.is_user_actively_present("u1", surfaces=("web", "desktop")) is False
    assert store.is_user_actively_present("u1", surfaces=("mobile",)) is True


def test_presence_window_45s_and_pruning(tmp_path) -> None:
    t0 = datetime(2026, 12, 4, 18, 0, 0, tzinfo=UTC)
    store, now_box = _store(tmp_path, t0)

    store.record_heartbeat("u1", surface="desktop", client_id="electron-main", window_focused=True)
    # Exactly at 45s boundary -> still present
    now_box[0] = t0 + timedelta(seconds=45)
    assert store.is_user_actively_present("u1", window_seconds=45) is True

    # At 46s -> expired
    now_box[0] = t0 + timedelta(seconds=46)
    assert store.is_user_actively_present("u1", window_seconds=45) is False

    # Add a fresh heartbeat for u2 at t0 + 25h, prune > 24h removes u1 but keeps u2
    now_box[0] = t0 + timedelta(hours=25)
    store.record_heartbeat("u2", surface="web", client_id="tab-u2", window_focused=True)
    pruned = store.prune_stale_heartbeats(max_age_hours=24)
    assert pruned == 1
    assert store.is_user_actively_present("u2") is True
    assert store.is_user_actively_present("u1", window_seconds=100_000) is False
