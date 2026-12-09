"""G7: the post-turn hook runs on every way a turn ends, not only when the runtime returns (a /goal waits for it)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, update

from agentos.persistence.postgres.schema import conversation_dispatches, conversation_turns, metadata
from agentos.pipelines import after_turn

USER = "user-1"


@pytest.fixture()
def heard():  # noqa: ANN201
    """Replaces the handlers with one that records ``(turn_id, state, error_code)``."""
    calls: list[tuple[str, str, str | None]] = []
    after_turn.clear_handlers()
    after_turn.register(
        lambda store, turn, state: calls.append((str(turn["turn_id"]), state, turn.get("error_code"))), states=after_turn.ALL_STATES
    )
    yield calls
    after_turn.clear_handlers()
    after_turn.install_default_handlers()


def _world():  # noqa: ANN202
    from agentos.conversations.chat import PostgresChatStore
    from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore

    engine = create_engine("sqlite://", future=True)
    metadata.create_all(engine)
    store = PostgresChatStore(engine, activity_store=PostgresAgenticActivityStore(engine, cursor_secret="test-secret"))
    first = store.create(user_id=USER, message="oi", provider="anthropic", model_id="claude-sonnet-5-5", idempotency_key="k0")
    return engine, store, first


def _worker(store, runtime):  # noqa: ANN001, ANN202
    from agentos.workers.chat import ChatWorker

    worker = ChatWorker(store)
    worker._runtime_for = lambda turn: runtime  # type: ignore[method-assign]
    return worker


class _Raises:
    def run(self, turn_id):  # noqa: ANN001, ANN201
        raise RuntimeError("provider exploded")

    def close(self):  # noqa: ANN201
        return None


class _Returns:
    def __init__(self, state: str, code: str | None = None) -> None:
        self.state, self.code = state, code

    def run(self, turn_id):  # noqa: ANN001, ANN201
        from agentos.agentic.runtime import AgenticRunResult

        return AgenticRunResult(self.state, error_code=self.code)

    def close(self):  # noqa: ANN201
        return None


def test_a_worker_exception_still_reaches_the_hook_with_the_error_code(heard) -> None:  # noqa: ANN001
    _, store, first = _world()
    worker = _worker(store, _Returns("completed"))

    def broken(turn):  # noqa: ANN001, ANN202
        raise RuntimeError("worker could not build the runtime")

    worker._runtime_for = broken  # type: ignore[method-assign]
    worker.run(first.turn_id)
    assert heard == [(first.turn_id, "failed", "provider_unavailable")]


def test_a_provider_that_raises_ends_failed_and_reaches_the_hook(heard) -> None:  # noqa: ANN001
    _, store, first = _world()
    _worker(store, _Raises()).run(first.turn_id)
    assert len(heard) == 1 and heard[0][:2] == (first.turn_id, "failed") and heard[0][2]


def test_a_failed_result_carries_the_runtime_error_code(heard) -> None:  # noqa: ANN001
    _, store, first = _world()
    _worker(store, _Returns("failed", "PROVIDER_RETRY_EXHAUSTED")).run(first.turn_id)
    assert heard == [(first.turn_id, "failed", "PROVIDER_RETRY_EXHAUSTED")]


def test_a_completed_turn_reaches_the_hook_once(heard) -> None:  # noqa: ANN001
    _, store, first = _world()
    _worker(store, _Returns("completed")).run(first.turn_id)
    assert heard == [(first.turn_id, "completed", None)]


def test_a_refused_turn_reaches_the_hook(heard) -> None:  # noqa: ANN001
    _, store, first = _world()
    worker = _worker(store, _Returns("completed"))
    worker._preflight_refusal = lambda turn: "owner_inactive"  # type: ignore[method-assign]
    worker.run(first.turn_id)
    assert heard == [(first.turn_id, "failed", "owner_inactive")]


def test_a_hook_that_raises_does_not_break_the_worker(monkeypatch) -> None:  # noqa: ANN001
    _, store, first = _world()

    def boom(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        raise RuntimeError("hook down")

    monkeypatch.setattr(after_turn, "run_after_turn", boom)
    _worker(store, _Raises()).run(first.turn_id)  # must not raise


def test_an_expired_paused_turn_reaches_the_hook(heard) -> None:  # noqa: ANN001
    engine, store, first = _world()
    old = datetime.now(UTC) - timedelta(hours=5)
    with engine.begin() as connection:
        connection.execute(update(conversation_turns).where(conversation_turns.c.turn_id == first.turn_id).values(state="paused", updated_at=old))
        connection.execute(update(conversation_dispatches).where(conversation_dispatches.c.turn_id == first.turn_id).values(updated_at=old))
    from agentos.workers.chat import ChatWorker

    ChatWorker(store).recover_stale()
    assert (first.turn_id, "failed", "ABANDONED_PAUSED_TURN_EXPIRED") in heard
