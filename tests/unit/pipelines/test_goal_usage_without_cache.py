"""The /goal counts real input tokens: ``cache_read`` is stored apart (``cached_input_tokens``) and left out of the total."""

from __future__ import annotations

from sqlalchemy import create_engine

from agentos.persistence.postgres.conversation_agents import ConversationAgentStore
from agentos.persistence.postgres.schema import metadata
from agentos.pipelines.goal import StoreGoalEvidence

CONV = "conv-usage"
USER = "user-1"


class _Store:
    def __init__(self, engine) -> None:  # noqa: ANN001
        self._engine = engine


def _agents(engine) -> ConversationAgentStore:  # noqa: ANN001
    return ConversationAgentStore(engine, conversation_id=CONV, user_id=USER)


def test_record_usage_accumulates_the_cache_reads_next_to_the_totals() -> None:
    engine = create_engine("sqlite://", future=True)
    metadata.create_all(engine)
    agents = _agents(engine)
    agents.record_usage("main", "anthropic", "m", input_tokens=10_000, output_tokens=200, total_tokens=10_200, cached_input_tokens=9_000)
    agents.record_usage("main", "anthropic", "m", input_tokens=11_000, output_tokens=300, total_tokens=11_300, cached_input_tokens=10_000)
    agents.record_usage("main", "anthropic", "m", input_tokens=500, output_tokens=10, total_tokens=510)  # a call without cache info
    from sqlalchemy import select

    from agentos.persistence.postgres.schema import conversation_agent_usage as table

    with engine.connect() as conn:
        row = conn.execute(select(table.c.input_tokens, table.c.cached_input_tokens, table.c.output_tokens)).one()
    assert tuple(row) == (21_500, 19_000, 510)


def test_usage_total_is_the_input_without_the_cache_and_never_negative() -> None:
    engine = create_engine("sqlite://", future=True)
    metadata.create_all(engine)
    agents = _agents(engine)
    agents.record_usage("main", "anthropic", "m", input_tokens=100_000, output_tokens=2_000, total_tokens=102_000, cached_input_tokens=90_000)
    agents.record_usage("child", "anthropic", "m", input_tokens=5_000, output_tokens=100, total_tokens=5_100)
    # A provider that reports more cache than input (inconsistent counters) must not drive the sum below zero.
    agents.record_usage("odd", "openai", "m", input_tokens=10, output_tokens=1, total_tokens=11, cached_input_tokens=50)
    assert StoreGoalEvidence(_Store(engine)).usage_total(CONV) == (10_000 + 5_000 + 0, 2_101)


def test_a_legacy_row_without_the_cache_column_value_counts_all_its_input() -> None:
    from datetime import UTC, datetime

    from sqlalchemy import insert

    from agentos.persistence.postgres.schema import conversation_agent_usage as table

    engine = create_engine("sqlite://", future=True)
    metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(insert(table).values(
            conversation_id=CONV, agent_id="main", user_id=USER, provider="anthropic", model_id="m",
            input_tokens=700, output_tokens=30, total_tokens=730, cached_input_tokens=None, usage_reported=True,
            updated_at=datetime.now(UTC),
        ))
    assert StoreGoalEvidence(_Store(engine)).usage_total(CONV) == (700, 30)
