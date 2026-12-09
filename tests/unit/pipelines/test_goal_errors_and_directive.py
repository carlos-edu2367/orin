"""Failure classification, backoff, reset parsing and the words of the directive (D4, plan 5.6)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from agentos.pipelines.goal_directive import (
    continuation_message,
    format_elapsed,
    is_goal_continuation,
    language_line,
    locale_for,
    nudge_message,
    start_directive,
)
from agentos.pipelines.goal_errors import (
    DEFAULT_QUOTA_WAIT,
    Failure,
    backoff,
    classify,
    parse_reset_at,
    quota_wait_until,
)

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "code",
    ["PROVIDER_RETRY_EXHAUSTED", "PROVIDER_STREAM_FAILED", "PROVIDER_STREAM_INTERRUPTED", "TURN_DEADLINE_EXCEEDED", "REPEATED_TOOL_FAILURE",
     "ITERATION_LIMIT", "MAX_TURNS", "provider_unavailable", "worker_unavailable", "ABANDONED_PAUSED_TURN_EXPIRED", "", "NEVER_SEEN_BEFORE"],
)
def test_transient_codes_and_unknown_ones_are_retried(code: str) -> None:
    assert classify(code, "", now=NOW).kind == "transient"


@pytest.mark.parametrize("code", ["QUOTA_EXCEEDED", "PROVIDER_RATE_LIMITED", "USAGE_LIMIT_REACHED", "INSUFFICIENT_CREDITS"])
def test_limit_codes_wait_for_the_reset(code: str) -> None:
    assert classify(code, "", now=NOW).kind == "quota"


def test_a_limit_hidden_in_a_generic_failure_is_found_in_the_message() -> None:
    assert classify("PROVIDER_FAILED", "You have hit your usage limit. Resets in 2 hours.", now=NOW).kind == "quota"
    assert classify("PROVIDER_FAILED", "connection reset by peer", now=NOW).kind == "transient"


@pytest.mark.parametrize("code", ["PROVIDER_AUTHENTICATION_FAILED", "UNAUTHORIZED", "MODEL_NOT_FOUND", "owner_inactive", "workspace_unavailable"])
def test_unrecoverable_codes_do_not_retry(code: str) -> None:
    assert classify(code, "", now=NOW).kind == "fatal"


def test_the_backoff_schedule() -> None:
    assert [int(backoff(n).total_seconds() // 60) for n in range(1, 9)] == [1, 5, 15, 30, 60, 60, 60, 60]
    assert backoff(0) == timedelta(minutes=1)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("limit reached, resets at 2026-12-09T15:30:00Z", NOW + timedelta(hours=3, minutes=30)),
        ("resets_at: 1796830800", datetime.fromtimestamp(1796830800, tz=UTC)),
        ("Try again in 2h 30m", NOW + timedelta(hours=2, minutes=30)),
        ("rate limited, retry-after: 90", NOW + timedelta(seconds=90)),
        ("no date in here", None),
        ("resets at 2020-01-01T00:00:00Z", None),  # already past: unknown
    ],
)
def test_the_reset_is_read_from_the_error_text(text: str, expected: datetime | None) -> None:
    assert parse_reset_at(text, now=NOW) == expected


def test_the_wait_is_the_reset_plus_a_margin_else_the_quota_module_else_30_minutes() -> None:
    named = Failure("quota", "QUOTA", reset_at=NOW + timedelta(hours=1))
    assert timedelta(hours=1) < quota_wait_until(named, now=NOW, from_quota_module=None) - NOW < timedelta(hours=1, minutes=2)
    unnamed = Failure("quota", "QUOTA")
    module = NOW + timedelta(hours=4)
    assert timedelta(hours=4) < quota_wait_until(unnamed, now=NOW, from_quota_module=module) - NOW < timedelta(hours=4, minutes=2)
    assert quota_wait_until(unnamed, now=NOW, from_quota_module=None) - NOW == DEFAULT_QUOTA_WAIT
    assert quota_wait_until(unnamed, now=NOW, from_quota_module=NOW - timedelta(hours=1)) - NOW == DEFAULT_QUOTA_WAIT  # a stale reset


# ---------------------------------------------------------------------------------------------- directive
def test_the_start_directive_carries_the_rules_of_the_goal() -> None:
    text = start_directive(locale="en", objective="Ship the release")
    assert "Ship the release" in text and "UpdateGoal" in text and "GetGoal" in text
    for rule in ("Do not stop to ask", "never redefine success", "Completion audit", "unproven", "no turn or time limit"):
        assert rule in text
    pt = start_directive(locale="pt-BR", objective="Publicar a versão")
    assert "Publicar a versão" in pt and "Não pare para perguntar" in pt and "não provada" in pt


def test_a_continuation_is_an_internal_message_with_the_count_and_the_time() -> None:
    text = continuation_message(locale="en", objective="Ship the release", index=7, elapsed_seconds=3 * 3600 + 120)
    assert is_goal_continuation(text) and "Continuation 7" in text and "3h 2min elapsed" in text
    assert "Ship the release" in text and "completion audit" in text and 'status "complete"' in text
    for note, expected in (("no_tools", "change your strategy"), ("retry", "PROVIDER_STREAM_FAILED"), ("resume", "resumed this goal"), ("recovered", "was lost")):
        noted = continuation_message(locale="en", objective="g", index=1, elapsed_seconds=0, note=note, error_code="PROVIDER_STREAM_FAILED")
        assert expected in noted
    assert is_goal_continuation(nudge_message(locale="pt-BR", minutes=12)) and "12 minutos" in nudge_message(locale="pt-BR", minutes=12)


def test_only_the_goals_own_prefix_is_a_continuation() -> None:
    assert not is_goal_continuation("continue please") and not is_goal_continuation("[System · Something else]")
    assert is_goal_continuation("  [Sistema · Goal] Continuação 2")


def test_the_language_is_the_turns_then_the_persons_then_the_ui() -> None:
    assert locale_for({"effective_response_language": "pt-BR"}, ui_locale="en") == "pt-BR"
    assert locale_for({}, ui_locale="en", preferred_language="pt") == "pt-BR"
    assert locale_for({"effective_response_language": "auto"}, ui_locale="pt-BR") == "pt-BR"
    assert locale_for(None, ui_locale="en") == "en"
    assert "Spanish" in language_line({"effective_response_language": "Spanish"}, locale="en")
    assert language_line({"effective_response_language": "pt-BR"}, locale="pt-BR") == ""
    assert language_line({}, locale="en", preferred_language="auto") == ""


def test_elapsed_time_is_readable() -> None:
    assert format_elapsed(59, locale="en") == "0min" and format_elapsed(3900, locale="en") == "1h 5min"
    assert format_elapsed(2 * 86_400 + 3 * 3600, locale="pt-BR") == "2d 3h"
