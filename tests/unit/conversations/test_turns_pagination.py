"""Tests for turn-based pagination (before_turn_id), legacy messages, /btw, subagents, unclaimedEvents and Deprecation header (Onda 3 / Etapa 3.15 / R-44)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert

from agentos.api.gateway import create_app
from agentos.conversations.chat import PostgresChatStore
from agentos.conversations.snapshot_queries import query_conversation_turns_page
from agentos.persistence.postgres.schema import (
    conversation_activity_events,
    conversation_messages,
    conversation_turns,
    conversations,
    metadata,
)


def _seed_conversation_with_turns(tmp_path: Path):
    db_file = tmp_path / "turns_pag.db"
    engine = create_engine(f"sqlite+pysqlite:///{db_file}", future=True)
    metadata.create_all(engine)
    base = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)

    with engine.begin() as conn:
        conn.execute(
            insert(conversations).values(
                conversation_id="conv-1",
                user_id="user-a",
                title="Long chat",
                provider="anthropic",
                model_id="claude-sonnet-4-5",
                state="active",
                created_at=base,
                updated_at=base,
            )
        )
        seq = 0
        for idx in range(1, 6):
            ts = base + timedelta(minutes=idx * 2)
            t_id = f"turn-{idx}"
            u_mid = f"msg-u-{idx}"
            a_mid = f"msg-a-{idx}"
            is_active = idx == 5
            conn.execute(
                insert(conversation_turns).values(
                    turn_id=t_id,
                    conversation_id="conv-1",
                    user_id="user-a",
                    execution_id=f"exec-{idx}",
                    user_message_id=u_mid,
                    assistant_message_id=a_mid,
                    provider="anthropic",
                    model_id="claude-sonnet-4-5",
                    state="running" if is_active else "completed",
                    idempotency_key=f"idem-{idx}",
                    created_at=ts,
                    updated_at=ts,
                )
            )
            seq += 1
            # Turn 1 is a legacy message with turn_id=NULL linked only via user_message_id/assistant_message_id
            conn.execute(
                insert(conversation_messages).values(
                    message_id=u_mid,
                    conversation_id="conv-1",
                    user_id="user-a",
                    sequence=seq,
                    role="user",
                    content=f"User prompt {idx}",
                    status="completed",
                    retryable=False,
                    turn_id=None if idx == 1 else t_id,
                    created_at=ts,
                    updated_at=ts,
                )
            )
            seq += 1
            conn.execute(
                insert(conversation_messages).values(
                    message_id=a_mid,
                    conversation_id="conv-1",
                    user_id="user-a",
                    sequence=seq,
                    role="assistant",
                    content="" if is_active else f"Assistant answer {idx}",
                    status="streaming" if is_active else "completed",
                    retryable=False,
                    turn_id=None if idx == 1 else t_id,
                    created_at=ts + timedelta(seconds=10),
                    updated_at=ts + timedelta(seconds=10),
                )
            )
            # Insert a subagent event preserving parent_agent_id on turn 3 and an active event on turn 5
            if idx == 3:
                conn.execute(
                    insert(conversation_activity_events).values(
                        event_id="ev-sub-3",
                        conversation_id="conv-1",
                        user_id="user-a",
                        turn_id=t_id,
                        execution_id=f"exec-{idx}",
                        agent_id="sub-1",
                        parent_agent_id="main",
                        event_type="tool.finished",
                        visibility="public",
                        sequence=30,
                        summary="Subagent ran check",
                        payload={"tool_name": "read_file"},
                        created_at=ts + timedelta(seconds=5),
                    )
                )
            if is_active:
                conn.execute(
                    insert(conversation_activity_events).values(
                        event_id="ev-active-5",
                        conversation_id="conv-1",
                        user_id="user-a",
                        turn_id=t_id,
                        execution_id=f"exec-{idx}",
                        agent_id="main",
                        parent_agent_id=None,
                        event_type="tool.started",
                        visibility="public",
                        sequence=50,
                        summary="Running live step",
                        payload={"tool_name": "run_command"},
                        created_at=ts + timedelta(seconds=5),
                    )
                )

        # Insert a /btw message anchored between turn 4 and turn 5 with turn_id=NULL
        seq += 1
        conn.execute(
            insert(conversation_messages).values(
                message_id="msg-btw-1",
                conversation_id="conv-1",
                user_id="user-a",
                sequence=seq,
                role="assistant",
                content="/btw quick side note",
                status="completed",
                retryable=False,
                turn_id=None,
                created_at=base + timedelta(minutes=9),
                updated_at=base + timedelta(minutes=9),
            )
        )
    return engine


def test_query_conversation_turns_page_cursor_legacy_btw_subagent_and_unclaimed(tmp_path: Path) -> None:
    engine = _seed_conversation_with_turns(tmp_path)
    try:
        # Page 1 (newest 2 turns: turn-4, turn-5)
        page1 = query_conversation_turns_page(engine, None, "conv-1", "user-a", limit=2, before_turn_id=None)
        assert [t["turn_id"] for t in page1["turns"]] == ["turn-4", "turn-5"]
        assert page1["has_more"] is True
        cursor1 = int(str(page1["oldest_turn_cursor"]))
        assert cursor1 == page1["turns"][0]["id"]
        msg_ids_p1 = {m["message_id"] for m in page1["messages"]}
        # Includes /btw message in window
        assert "msg-btw-1" in msg_ids_p1
        # Includes unclaimedEvents for active turn-5
        assert any(ev["event_id"] == "ev-active-5" for ev in page1["unclaimedEvents"])

        # Page 2 (turn-2, turn-3)
        page2 = query_conversation_turns_page(engine, None, "conv-1", "user-a", limit=2, before_turn_id=cursor1)
        assert [t["turn_id"] for t in page2["turns"]] == ["turn-2", "turn-3"]
        assert page2["has_more"] is True
        assert page2["unclaimedEvents"] == []
        # Preserves subagent event with parent_agent_id
        sub_ev = next((ev for ev in page2["activities"] if ev["event_id"] == "ev-sub-3"), None)
        assert sub_ev is not None
        assert sub_ev["parent_agent_id"] == "main"

        # Page 3 (turn-1 — legacy messages with turn_id=NULL)
        cursor2 = int(str(page2["oldest_turn_cursor"]))
        page3 = query_conversation_turns_page(engine, None, "conv-1", "user-a", limit=2, before_turn_id=cursor2)
        assert [t["turn_id"] for t in page3["turns"]] == ["turn-1"]
        assert page3["has_more"] is False
        msg_ids_p3 = {m["message_id"] for m in page3["messages"]}
        assert {"msg-u-1", "msg-a-1"}.issubset(msg_ids_p3)
    finally:
        engine.dispose()


def test_turns_endpoint_validates_cursor_and_legacy_routes_emit_deprecation_header(tmp_path: Path) -> None:
    engine = _seed_conversation_with_turns(tmp_path)
    store = PostgresChatStore(engine)
    chat_app = SimpleNamespace(
        list_older_messages=store.list_older_messages,
        list_older_activities=store.list_older_activities,
        list_turns_page=store.list_turns_page,
    )
    principal = SimpleNamespace(user_id="user-a", scopes=frozenset({"api"}), credential_ref="cred-a")
    services = SimpleNamespace(
        engine=engine,
        security=SimpleNamespace(
            requires_loopback_client=False,
            authenticate=lambda **_k: principal,
            authorize=lambda *a, **k: None,
            validate_csrf=lambda *a, **k: None,
        ),
        capabilities=SimpleNamespace(require=lambda _n: None, host_folders=False, profile_files=False),
        conversation_application=chat_app,
        execution_application=None,
    )
    app = create_app(services)
    client = TestClient(app)
    try:
        r_ok = client.get("/v1/conversations/conv-1/turns?limit=2")
        assert r_ok.status_code == 200
        data = r_ok.json()
        assert len(data["turns"]) == 2
        assert data["has_more"] is True

        # Invalid cursors MUST return 400
        for bad in ("abc", "0", "-5"):
            r_bad = client.get(f"/v1/conversations/conv-1/turns?before_turn_id={bad}")
            assert r_bad.status_code == 400

        # Legacy routes MUST emit Deprecation: true header
        r_old_msg = client.get("/v1/conversations/conv-1/messages?before_sequence=99&limit=10")
        assert r_old_msg.status_code == 200
        assert r_old_msg.headers.get("deprecation") == "true"

        r_old_act = client.get("/v1/conversations/conv-1/activities?before_id=99&limit=10")
        assert r_old_act.status_code == 200
        assert r_old_act.headers.get("deprecation") == "true"
    finally:
        engine.dispose()


def test_b11_btw_between_pages_and_pre_turn_messages_never_lost(tmp_path: Path) -> None:
    """B-11: /btw message between pages and pre-turn welcome message MUST appear across turn pagination."""
    from agentos.conversations.snapshot_queries import query_conversation_snapshot

    engine = _seed_conversation_with_turns(tmp_path)
    base = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    try:
        with engine.begin() as conn:
            conn.execute(
                insert(conversation_messages).values(
                    message_id="msg-pre-turn",
                    conversation_id="conv-1",
                    user_id="user-a",
                    sequence=0,
                    role="assistant",
                    content="Welcome pre-turn",
                    status="completed",
                    retryable=False,
                    turn_id=None,
                    created_at=base - timedelta(minutes=5),
                    updated_at=base - timedelta(minutes=5),
                )
            )
            conn.execute(
                insert(conversation_messages).values(
                    message_id="msg-btw-boundary",
                    conversation_id="conv-1",
                    user_id="user-a",
                    sequence=999,
                    role="assistant",
                    content="/btw boundary note",
                    status="completed",
                    retryable=False,
                    turn_id=None,
                    created_at=base + timedelta(minutes=7),
                    updated_at=base + timedelta(minutes=7),
                )
            )

        p1 = query_conversation_turns_page(engine, None, "conv-1", "user-a", limit=2, before_turn_id=None)
        p2 = query_conversation_turns_page(
            engine, None, "conv-1", "user-a", limit=2, before_turn_id=int(str(p1["oldest_turn_cursor"]))
        )
        p3 = query_conversation_turns_page(
            engine, None, "conv-1", "user-a", limit=2, before_turn_id=int(str(p2["oldest_turn_cursor"]))
        )

        all_msg_ids = (
            {m["message_id"] for m in p1["messages"]}
            | {m["message_id"] for m in p2["messages"]}
            | {m["message_id"] for m in p3["messages"]}
        )
        assert "msg-btw-boundary" in all_msg_ids
        assert "msg-btw-boundary" in {m["message_id"] for m in p2["messages"]}
        assert "msg-pre-turn" in all_msg_ids
        assert "msg-pre-turn" in {m["message_id"] for m in p3["messages"]}

        snap = PostgresChatStore(engine).get("conv-1", "user-a", message_limit=4)
        assert snap is not None
        assert snap["has_more_turns"] is True
        assert snap["oldest_turn_cursor"] is not None
    finally:
        engine.dispose()
