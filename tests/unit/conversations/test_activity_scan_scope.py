"""Activity scans must use the conversation index, keep tenant isolation and keep bulky payloads intact."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.dialects import postgresql, sqlite

from agentos.agentic.events import AgentActivityEventType
from agentos.api.contracts import ApplicationNotFoundError
from agentos.conversations.chat import PostgresChatStore
from agentos.conversations.snapshot_queries import query_activity_window
from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
from agentos.persistence.postgres.query_hints import owner_eq
from agentos.persistence.postgres.schema import conversation_activity_events, metadata

CONVERSATION_INDEX = "ix_conversation_activity_conversation_cursor"
USER_INDEXES = ("ix_conversation_activity_user_id_cursor", "ix_conversation_activity_user_created")


def _store() -> tuple[PostgresChatStore, PostgresAgenticActivityStore, object]:
    engine = create_engine("sqlite://", future=True)
    metadata.create_all(engine)
    activity_store = PostgresAgenticActivityStore(engine, "test-cursor-secret")
    return PostgresChatStore(engine, activity_store), activity_store, engine


def _conversation_with_events(store: PostgresChatStore, user_id: str, key: str, *, tools: int = 3) -> str:
    receipt = store.create(
        conversation_id=None,
        user_id=user_id,
        message=f"hello {key}",
        provider="openrouter",
        model_id="anthropic/claude-sonnet-4.5",
        idempotency_key=key,
    )
    turn = store.claim(receipt.turn_id)
    assert turn is not None
    for index in range(tools):
        store.record(
            turn,
            AgentActivityEventType.TOOL_FINISHED,
            f"tool {index}",
            {
                "tool_name": "shell",
                "invocation_id": f"{key}-inv-{index}",
                "output_tail": "x" * 4000,
                "structured_patch": [{"hunk": index, "lines": ["a", "b"]}],
                "artifacts": [{"path": f"{key}/{index}.txt"}],
                "stdout": "out",
            },
            agent_id=f"agent:{key}:main",
        )
    store.delta(turn, "resposta parcial ")
    store.finish(turn)
    return str(turn["conversation_id"])


def test_owner_eq_keeps_the_filter_but_never_drives_an_sqlite_index() -> None:
    stmt = select(conversation_activity_events.c.id).where(
        owner_eq(conversation_activity_events.c.user_id, "user-1"),
        conversation_activity_events.c.conversation_id == "chat_1",
    )
    sqlite_sql = str(stmt.compile(dialect=sqlite.dialect()))
    assert "+conversation_activity_events.user_id = ?" in sqlite_sql
    assert "conversation_activity_events.conversation_id = ?" in sqlite_sql
    pg_sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert "+conversation_activity_events.user_id" not in pg_sql
    assert "conversation_activity_events.user_id = %(param_1)s" in pg_sql
    assert stmt.compile(dialect=sqlite.dialect()).params["param_1"] == "user-1"


def test_activity_window_query_plan_uses_the_conversation_index() -> None:
    store, _activity_store, engine = _store()
    cid = _conversation_with_events(store, "user-1", "plan")
    # A second tenant/conversation gives the (user_id, id) index something tempting to scan.
    _conversation_with_events(store, "user-1", "plan-other")

    captured: list[tuple[str, tuple[object, ...]]] = []

    @event.listens_for(engine, "before_cursor_execute")
    def _capture(_conn, _cursor, statement, parameters, _context, _many):  # noqa: ANN001
        if "FROM conversation_activity_events" in statement and "ORDER BY" in statement:
            captured.append((statement, tuple(parameters or ())))

    store.get(cid, "user-1", message_limit=20)
    window_queries = [item for item in captured if "conversation_activity_events.event_type NOT IN" in item[0]]
    assert window_queries, "the activity window query was not issued"
    with engine.connect() as raw:
        for statement, parameters in window_queries:
            # The planner's choice between the two indexes is a tie-break that depends on index creation
            # order and statistics (it picked the (user_id, id) index on the live 3 GB database), so the
            # hint itself is asserted too, not only the plan this tiny database happens to produce.
            assert "+conversation_activity_events.user_id = ?" in statement
            plan = " ".join(str(row[-1]) for row in raw.exec_driver_sql("EXPLAIN QUERY PLAN " + statement, parameters))
            assert CONVERSATION_INDEX in plan, plan
            assert not any(name in plan for name in USER_INDEXES), plan


def test_user_cannot_read_activity_of_another_users_conversation() -> None:
    store, activity_store, engine = _store()
    cid = _conversation_with_events(store, "user-1", "mine")
    foreign = _conversation_with_events(store, "user-2", "theirs")

    # The ownership gate of the snapshot rejects a conversation that belongs to someone else.
    with pytest.raises(ApplicationNotFoundError):
        store.get(cid, "user-2", message_limit=20)

    # Even below the gate, the scan itself must still filter by owner.
    with engine.connect() as connection:
        leaked, _has_older, _oldest = query_activity_window(
            connection,
            user_id="user-2",
            conversation_id=cid,
            turns=[],
            limit=50,
            encode_cursor=None,
        )
        assert leaked == []
        own, _has_older, _oldest = query_activity_window(
            connection,
            user_id="user-2",
            conversation_id=foreign,
            turns=[],
            limit=50,
            encode_cursor=None,
        )
        assert own, "the owner must still see its own events"
        assert {str(item["execution_id"]) for item in own}.isdisjoint(
            {
                str(row[0])
                for row in connection.execute(
                    select(conversation_activity_events.c.execution_id).where(
                        conversation_activity_events.c.conversation_id == cid
                    )
                )
            }
        )
    assert activity_store.replay("user-2", cid).events == ()
    assert activity_store.replay("user-1", cid).events


def test_window_payload_keeps_bulky_tool_output_after_sqlite_stripping() -> None:
    store, _activity_store, engine = _store()
    cid = _conversation_with_events(store, "user-1", "payload", tools=4)
    snapshot = store.get(cid, "user-1", message_limit=20)
    finished = [a for a in snapshot["activities"] if a["event_type"] == AgentActivityEventType.TOOL_FINISHED.value]
    assert len(finished) == 4
    with engine.connect() as connection:
        stored = {
            str(row.event_id): row.payload
            for row in connection.execute(
                select(conversation_activity_events.c.event_id, conversation_activity_events.c.payload).where(
                    conversation_activity_events.c.conversation_id == cid,
                    conversation_activity_events.c.event_type == AgentActivityEventType.TOOL_FINISHED.value,
                )
            )
        }
    assert len(stored) == 4
    for activity in finished:
        payload = activity["payload"]
        original = stored[str(activity["event_id"])]
        for key in ("output_tail", "structured_patch", "artifacts", "stdout"):
            assert key in original and payload[key] == original[key], key
        assert payload["output_tail"].startswith("xxxx")
        assert payload["tool_name"] == "shell"
        assert payload == original


def test_initial_scan_is_bounded_and_older_activities_stay_reachable(monkeypatch: pytest.MonkeyPatch) -> None:
    from agentos.conversations import snapshot_queries

    store, _activity_store, _engine = _store()
    cid = _conversation_with_events(store, "user-1", "bounded", tools=120)
    monkeypatch.setattr(snapshot_queries, "MAX_INITIAL_SCAN_ROWS", 60)

    snapshot = store.get(cid, "user-1", message_limit=20, activity_limit=1000)
    first_page = snapshot["activities"]
    assert snapshot["has_older_activities"] is True
    assert snapshot["oldest_activity_id"] is not None
    assert 0 < len(first_page) <= 60

    seen = {str(item["event_id"]) for item in first_page}
    before = int(snapshot["oldest_activity_id"])
    for _ in range(20):
        page = store.list_older_activities(cid, "user-1", before_id=before, limit=100)
        assert not seen.intersection(str(item["event_id"]) for item in page["activities"])
        seen.update(str(item["event_id"]) for item in page["activities"])
        if not page["has_older_activities"]:
            break
        before = int(page["oldest_activity_id"])
    else:  # pragma: no cover - the walk must terminate
        pytest.fail("older activities never reached the start")
    finished = {str(item["event_id"]) for item in first_page if item["event_type"] == "tool.finished"}
    assert len(seen) > len(first_page)
    assert finished <= seen

    with pytest.raises(ApplicationNotFoundError):
        store.list_older_activities(cid, "user-2", before_id=before, limit=100)


def test_older_pages_reach_every_finished_tool_when_starts_are_absorbed_far_back() -> None:
    """Parallel tools: all ``tool.started`` rows come before the ``tool.finished`` ones.

    A page cut at ``limit`` used to move the cursor below the absorbed ``tool.started`` of its first
    item, so the finished tools between that start and the page were never returned by any page.
    """
    store, _activity_store, _engine = _store()
    receipt = store.create(
        conversation_id=None,
        user_id="user-1",
        message="parallel",
        provider="openrouter",
        model_id="anthropic/claude-sonnet-4.5",
        idempotency_key="parallel",
    )
    turn = store.claim(receipt.turn_id)
    assert turn is not None
    total = 30
    for index in range(total):
        store.record(
            turn,
            AgentActivityEventType.TOOL_STARTED,
            f"start {index}",
            {"tool_name": "shell", "invocation_id": f"inv-{index}", "command": f"echo {index}"},
            agent_id="agent:parallel:main",
        )
    for index in range(total):
        store.record(
            turn,
            AgentActivityEventType.TOOL_FINISHED,
            f"done {index}",
            {"tool_name": "shell", "invocation_id": f"inv-{index}", "status": "succeeded"},
            agent_id="agent:parallel:main",
        )
    store.finish(turn)
    cid = str(turn["conversation_id"])

    returned: list[dict[str, object]] = []
    before = 10**9
    for _ in range(50):
        page = store.list_older_activities(cid, "user-1", before_id=before, limit=10)
        returned.extend(page["activities"])
        if not page["has_older_activities"]:
            break
        before = int(page["oldest_activity_id"])
    else:  # pragma: no cover - the walk must terminate
        pytest.fail("older activities never reached the start")

    event_ids = [str(item["event_id"]) for item in returned]
    assert len(event_ids) == len(set(event_ids)), "an activity was returned by two pages"
    finished = {
        str(item["payload"]["invocation_id"]) for item in returned if item["event_type"] == "tool.finished"
    }
    assert finished == {f"inv-{index}" for index in range(total)}
    stray_started = [
        item for item in returned if item["event_type"] == "tool.started" and item["payload"]["invocation_id"] in finished
    ]
    assert stray_started == [], "a tool already shown as finished came back as running"
