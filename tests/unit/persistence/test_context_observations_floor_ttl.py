"""Tests for Etapa 3.10 (R-58): 60% catalog floor and 14-day TTL for learned context windows."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from agentos.persistence.postgres.context_observations import (
    LEARNED_WINDOW_MIN_CATALOG_RATIO,
    LEARNED_WINDOW_TTL_SECONDS,
    ContextObservationStore,
)
from agentos.persistence.postgres.schema import metadata
from agentos.persistence.sqlite import create_local_engine
from agentos.providers.claude_cli.effective_window import effective_window_for


def test_learn_enforces_sixty_percent_catalog_floor() -> None:
    assert LEARNED_WINDOW_MIN_CATALOG_RATIO == 0.60
    assert LEARNED_WINDOW_TTL_SECONDS == 14 * 86400

    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    store = ContextObservationStore(engine, clock=lambda: now)

    # Catalog is 200_000 -> 60% floor is 120_000; transient proxy error reporting 40_000 is clamped up to 120_000
    obs = store.learn(
        "user-1",
        "anthropic-cli",
        "claude-sonnet-4-6",
        40_000,
        "error_raw",
        catalog_window_tokens=200_000,
    )
    assert obs.observed_limit_tokens == 120_000

    # Observation above 60% (e.g. 160_000) is preserved as-is
    obs2 = store.learn(
        "user-1",
        "anthropic-cli",
        "claude-sonnet-4-6",
        160_000,
        "error_raw",
        catalog_window_tokens=200_000,
    )
    assert obs2.observed_limit_tokens == 160_000


def test_store_get_and_list_expire_observations_older_than_14_days() -> None:
    engine = create_local_engine("sqlite+pysqlite://")
    metadata.create_all(engine)
    clock = {"now": datetime(2026, 11, 1, 12, 0, tzinfo=UTC)}
    store = ContextObservationStore(engine, clock=lambda: clock["now"])

    store.learn("user-1", "anthropic-cli", "claude-sonnet-4-6", 150_000, "error_raw")
    assert store.get("user-1", "anthropic-cli", "claude-sonnet-4-6") is not None
    assert len(store.list("user-1")) == 1

    # At 13 days + 23 hours: still valid
    clock["now"] = datetime(2026, 11, 15, 11, 0, tzinfo=UTC)
    assert store.get("user-1", "anthropic-cli", "claude-sonnet-4-6") is not None
    assert len(store.list("user-1")) == 1

    # Past 14 days (14 days + 1 minute): expired and ignored
    clock["now"] = datetime(2026, 11, 15, 12, 1, tzinfo=UTC)
    assert store.get("user-1", "anthropic-cli", "claude-sonnet-4-6") is None
    assert store.list("user-1") == []
    # Explicit max_age_seconds=None still allows raw inspection if requested
    assert store.get("user-1", "anthropic-cli", "claude-sonnet-4-6", max_age_seconds=None) is not None


def test_effective_window_for_discards_expired_or_below_floor_learned_observations() -> None:
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    fresh = now - timedelta(days=3)
    expired = now - timedelta(days=15)

    # Fresh and >= 60% of 200k (150k) -> used as learned (Rule 2)
    ew_valid = effective_window_for(
        "anthropic-cli",
        "claude-sonnet-4-6",
        learned_limit=150_000,
        learned_source="error_raw",
        learned_observed_at=fresh,
        now=now,
        cli_catalog_window=200_000,
    )
    assert ew_valid.source == "learned"
    assert ew_valid.tokens == 150_000

    # Expired (> 14 days) -> discarded, falls back to CLI catalog (200k)
    ew_expired = effective_window_for(
        "anthropic-cli",
        "claude-sonnet-4-6",
        learned_limit=150_000,
        learned_source="error_raw",
        learned_observed_at=expired,
        now=now,
        cli_catalog_window=200_000,
    )
    assert ew_expired.source != "learned"
    assert ew_expired.tokens == 200_000

    # Below 60% of 200k (e.g. 90k < 120k) -> discarded, falls back to CLI catalog (200k)
    ew_below_floor = effective_window_for(
        "anthropic-cli",
        "claude-sonnet-4-6",
        learned_limit=90_000,
        learned_source="error_raw",
        learned_observed_at=fresh,
        now=now,
        cli_catalog_window=200_000,
    )
    assert ew_below_floor.source != "learned"
    assert ew_below_floor.tokens == 200_000
