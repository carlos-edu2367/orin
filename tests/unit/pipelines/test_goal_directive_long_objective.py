"""A long /goal objective: the directive and the continuations quote its beginning and stay under one message (16,000)."""

from __future__ import annotations

import pytest

from agentos.pipelines.goal_directive import (
    FIRST_MESSAGE_OBJECTIVE_CHARS,
    INLINE_OBJECTIVE_CHARS,
    continuation_message,
    first_message_for,
    objective_for_directive,
    start_directive,
)

MESSAGE_BOUND = 16_000


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_a_short_objective_is_quoted_whole(locale: str) -> None:
    objective = "x" * INLINE_OBJECTIVE_CHARS
    assert objective_for_directive(objective, locale=locale) == objective
    assert objective in start_directive(locale=locale, objective=objective)
    assert objective in continuation_message(locale=locale, objective=objective, index=1, elapsed_seconds=60)


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
@pytest.mark.parametrize("size", [INLINE_OBJECTIVE_CHARS + 1, 20_000, 100_000])
def test_a_long_objective_is_quoted_by_its_beginning_with_a_pointer(locale: str, size: int) -> None:
    objective = "Começo do objetivo {com chaves}. " + "y" * size
    quoted = objective_for_directive(objective, locale=locale)
    assert quoted.startswith("Começo do objetivo {com chaves}.")
    assert "GetGoal" in quoted and str(len(objective)) in quoted
    for text in (
        start_directive(locale=locale, objective=objective),
        continuation_message(locale=locale, objective=objective, index=7, elapsed_seconds=3_600, note="retry", error_code="X"),
    ):
        assert len(text) < MESSAGE_BOUND


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_the_first_message_is_the_objective_until_it_no_longer_fits(locale: str) -> None:
    fits = "z" * FIRST_MESSAGE_OBJECTIVE_CHARS
    assert first_message_for(fits, locale=locale) == fits
    longer = "Início. " + "z" * 60_000
    first = first_message_for(longer, locale=locale)
    assert first.startswith("Início.") and len(first) <= MESSAGE_BOUND and "GetGoal" in first
