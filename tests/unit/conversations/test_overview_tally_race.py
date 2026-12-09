"""Race in the overview tool tally (round 2 of the perf red team).

The tally reads its signature (count/max/sum/event_id of ``tool.finished``) and the ``tool_name`` groups in
separate statements with no common read snapshot. A ``tool.finished`` committed between the two reads used
to enter the cached groups under the old signature, and the next incremental call folded it in again, so
the count stayed inflated until the process restarted. The group queries are now bounded by the
signature's ``max(id)``.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from sqlalchemy import insert

from agentos.agentic.events import AgentActivityEventType
from agentos.conversations import chat as chat_mod
from agentos.conversations.chat import PostgresChatStore
from agentos.persistence.postgres.schema import conversation_activity_events, metadata


def _row(conversation_id: str, turn_id: str, n: int, name: str) -> dict[str, object]:
    return {
        "event_id": f"t-{n}",
        "conversation_id": conversation_id,
        "user_id": "u1",
        "workspace_id": None,
        "turn_id": turn_id,
        "execution_id": f"exec-{turn_id}",
        "agent_id": f"a{n}",
        "parent_agent_id": None,
        "event_type": AgentActivityEventType.TOOL_FINISHED.value,
        "sequence": 5000 + n,
        "summary": "s",
        "payload": {"tool_name": name, "tool_kind": "k", "status": "succeeded"},
        "visibility": "public",
        "created_at": datetime(2026, 12, 2, tzinfo=timezone.utc) + timedelta(seconds=n),
    }


def _setup(tmp_path):
    engine = sa.create_engine(f"sqlite+pysqlite:///{(tmp_path / 'race.db').as_posix()}")
    metadata.create_all(engine)
    store = PostgresChatStore(engine)
    created = store.create(
        user_id="u1", message="x", provider="openrouter", model_id="m", idempotency_key="k1"
    )
    return engine, store, created.conversation_id, created.turn_id


def _counts(store: PostgresChatStore, conversation_id: str) -> dict[object, int]:
    return {tool["tool_name"]: tool["count"] for tool in store.overview(conversation_id, "u1")["tools"]}


def _racing_groups(engine, conversation_id, turn_id, *, only_incremental: bool):
    original = chat_mod._tool_finished_groups
    fired: list[int] = []

    def racing(c, cid, user_id, **kwargs):
        if not fired and (not only_incremental or kwargs.get("after_id") is not None):
            fired.append(1)
            # The running turn commits a tool.finished on another connection right now.
            with engine.begin() as other:
                other.execute(insert(conversation_activity_events), [_row(conversation_id, turn_id, 3, "Bash")])
        return original(c, cid, user_id, **kwargs)

    return original, racing, fired


def test_insert_during_full_compute_is_not_counted_twice(tmp_path, monkeypatch) -> None:
    engine, store, cid, tid = _setup(tmp_path)
    with engine.begin() as conn:
        conn.execute(insert(conversation_activity_events), [_row(cid, tid, 1, "Read"), _row(cid, tid, 2, "Bash")])
    original, racing, fired = _racing_groups(engine, cid, tid, only_incremental=False)

    monkeypatch.setattr(chat_mod, "_tool_finished_groups", racing)
    first = _counts(store, cid)
    monkeypatch.setattr(chat_mod, "_tool_finished_groups", original)

    assert fired == [1]
    # The first answer is coherent with the signature it read: the concurrent row is left for the next call.
    assert first == {"Read": 1, "Bash": 1}
    assert _counts(store, cid) == {"Read": 1, "Bash": 2}
    assert _counts(store, cid) == {"Read": 1, "Bash": 2}


def test_insert_during_incremental_fold_is_not_counted_twice(tmp_path, monkeypatch) -> None:
    engine, store, cid, tid = _setup(tmp_path)
    with engine.begin() as conn:
        conn.execute(insert(conversation_activity_events), [_row(cid, tid, 1, "Read")])
    assert _counts(store, cid) == {"Read": 1}
    with engine.begin() as conn:
        conn.execute(insert(conversation_activity_events), [_row(cid, tid, 2, "Bash")])
    original, racing, fired = _racing_groups(engine, cid, tid, only_incremental=True)

    monkeypatch.setattr(chat_mod, "_tool_finished_groups", racing)
    during = _counts(store, cid)
    monkeypatch.setattr(chat_mod, "_tool_finished_groups", original)

    assert fired == [1]
    assert during == {"Read": 1, "Bash": 1}
    assert _counts(store, cid) == {"Read": 1, "Bash": 2}
    assert _counts(store, cid) == {"Read": 1, "Bash": 2}
