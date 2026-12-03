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


def test_r2_b05_dense_few_turns_over_80_turns_and_legacy_pre_turn_messages(tmp_path: Path) -> None:
    """R2-B05:
    1) Dense conversation with <=80 turns (5 turns x 12 msgs = 60 msgs, message_limit=30):
       has_more_turns=True points at oldest completely returned turn and /turns?before_turn_id=...
       returns all earlier turns and messages (never 0 rows while history stays hidden).
    2) Long conversation (>80 turns: 95 turns x 2 msgs = 190 msgs, message_limit=30):
       paging with before_turn_id always brings turns until has_more=False with 100% coverage.
    3) Few turns (3 turns) + many legacy pre-turn messages (40 msgs with turn_id=NULL):
       - when all 3 turns fit in the snapshot window, has_more_turns=False (no dead button)
         and has_older_messages=True loads the remaining legacy messages;
       - when an earlier turn is excluded from the snapshot, /turns?before_turn_id=...
         loads that turn AND all 40 pre-turn legacy messages so nothing stays hidden.
    """
    db_file = tmp_path / "r2_b05_pag.db"
    engine = create_engine(f"sqlite+pysqlite:///{db_file}", future=True)
    metadata.create_all(engine)
    base = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)

    try:
        with engine.begin() as conn:
            # --- 1. Dense few-turns conversation: 5 turns x 12 msgs = 60 msgs ---
            conn.execute(
                insert(conversations).values(
                    conversation_id="conv-dense",
                    user_id="user-a",
                    title="Dense 5 turns",
                    provider="openai",
                    model_id="gpt-5",
                    state="active",
                    created_at=base,
                    updated_at=base,
                )
            )
            seq = 0
            for ti in range(1, 6):
                tid = f"d-turn-{ti}"
                t_ts = base + timedelta(minutes=ti * 10)
                first_mid = f"d-m-{ti}-0"
                last_mid = f"d-m-{ti}-11"
                conn.execute(
                    insert(conversation_turns).values(
                        turn_id=tid,
                        conversation_id="conv-dense",
                        user_id="user-a",
                        execution_id=f"ex-{tid}",
                        user_message_id=first_mid,
                        assistant_message_id=last_mid,
                        provider="openai",
                        model_id="gpt-5",
                        state="completed",
                        idempotency_key=f"ik-{tid}",
                        created_at=t_ts,
                        updated_at=t_ts,
                    )
                )
                for mi in range(12):
                    seq += 1
                    conn.execute(
                        insert(conversation_messages).values(
                            message_id=f"d-m-{ti}-{mi}",
                            conversation_id="conv-dense",
                            user_id="user-a",
                            sequence=seq,
                            role="user" if mi % 2 == 0 else "assistant",
                            content=f"dense {ti}.{mi}",
                            status="completed",
                            retryable=False,
                            turn_id=tid,
                            created_at=t_ts + timedelta(seconds=mi),
                            updated_at=t_ts + timedelta(seconds=mi),
                        )
                    )

            # --- 2. >80 turns conversation: 95 turns x 2 msgs = 190 msgs ---
            conn.execute(
                insert(conversations).values(
                    conversation_id="conv-long",
                    user_id="user-a",
                    title="Long 95 turns",
                    provider="openai",
                    model_id="gpt-5",
                    state="active",
                    created_at=base,
                    updated_at=base,
                )
            )
            seq = 0
            for ti in range(1, 96):
                tid = f"l-turn-{ti}"
                t_ts = base + timedelta(minutes=ti)
                um_id = f"l-u-{ti}"
                am_id = f"l-a-{ti}"
                conn.execute(
                    insert(conversation_turns).values(
                        turn_id=tid,
                        conversation_id="conv-long",
                        user_id="user-a",
                        execution_id=f"ex-{tid}",
                        user_message_id=um_id,
                        assistant_message_id=am_id,
                        provider="openai",
                        model_id="gpt-5",
                        state="completed",
                        idempotency_key=f"ik-{tid}",
                        created_at=t_ts,
                        updated_at=t_ts,
                    )
                )
                seq += 1
                conn.execute(
                    insert(conversation_messages).values(
                        message_id=um_id,
                        conversation_id="conv-long",
                        user_id="user-a",
                        sequence=seq,
                        role="user",
                        content=f"u{ti}",
                        status="completed",
                        retryable=False,
                        turn_id=tid,
                        created_at=t_ts,
                        updated_at=t_ts,
                    )
                )
                seq += 1
                conn.execute(
                    insert(conversation_messages).values(
                        message_id=am_id,
                        conversation_id="conv-long",
                        user_id="user-a",
                        sequence=seq,
                        role="assistant",
                        content=f"a{ti}",
                        status="completed",
                        retryable=False,
                        turn_id=tid,
                        created_at=t_ts + timedelta(seconds=5),
                        updated_at=t_ts + timedelta(seconds=5),
                    )
                )

            # --- 3. Few turns (3) + 40 legacy pre-turn messages (turn_id=NULL) ---
            conn.execute(
                insert(conversations).values(
                    conversation_id="conv-preturn",
                    user_id="user-a",
                    title="Legacy + 3 turns",
                    provider="openai",
                    model_id="gpt-5",
                    state="active",
                    created_at=base,
                    updated_at=base,
                )
            )
            seq = 0
            for li in range(1, 41):
                seq += 1
                ts = base + timedelta(seconds=li)
                conn.execute(
                    insert(conversation_messages).values(
                        message_id=f"pre-{li}",
                        conversation_id="conv-preturn",
                        user_id="user-a",
                        sequence=seq,
                        role="user" if li % 2 == 1 else "assistant",
                        content=f"legacy msg {li}",
                        status="completed",
                        retryable=False,
                        turn_id=None,
                        created_at=ts,
                        updated_at=ts,
                    )
                )
            for ti in range(1, 4):
                tid = f"p-turn-{ti}"
                t_ts = base + timedelta(minutes=10 + ti)
                um_id = f"p-u-{ti}"
                am_id = f"p-a-{ti}"
                conn.execute(
                    insert(conversation_turns).values(
                        turn_id=tid,
                        conversation_id="conv-preturn",
                        user_id="user-a",
                        execution_id=f"ex-{tid}",
                        user_message_id=um_id,
                        assistant_message_id=am_id,
                        provider="openai",
                        model_id="gpt-5",
                        state="completed",
                        idempotency_key=f"ik-{tid}",
                        created_at=t_ts,
                        updated_at=t_ts,
                    )
                )
                seq += 1
                conn.execute(
                    insert(conversation_messages).values(
                        message_id=um_id,
                        conversation_id="conv-preturn",
                        user_id="user-a",
                        sequence=seq,
                        role="user",
                        content=f"pu{ti}",
                        status="completed",
                        retryable=False,
                        turn_id=tid,
                        created_at=t_ts,
                        updated_at=t_ts,
                    )
                )
                seq += 1
                conn.execute(
                    insert(conversation_messages).values(
                        message_id=am_id,
                        conversation_id="conv-preturn",
                        user_id="user-a",
                        sequence=seq,
                        role="assistant",
                        content=f"pa{ti}",
                        status="completed",
                        retryable=False,
                        turn_id=tid,
                        created_at=t_ts + timedelta(seconds=5),
                        updated_at=t_ts + timedelta(seconds=5),
                    )
                )

        store = PostgresChatStore(engine)

        # Assert 1: Dense few-turns conversation
        snap_dense = store.get("conv-dense", "user-a", message_limit=30)
        assert snap_dense["has_more_turns"] is True
        assert snap_dense["oldest_turn_cursor"] is not None
        seen_dense_msgs = {m["message_id"] for m in snap_dense["messages"]}
        cursor = int(snap_dense["oldest_turn_cursor"])
        has_more = True
        while has_more:
            page = store.list_turns_page("conv-dense", "user-a", limit=20, before_turn_id=cursor)
            assert len(page["turns"]) > 0, "load older turns must never return 0 turns while has_more_turns=True"
            seen_dense_msgs.update(m["message_id"] for m in page["messages"])
            has_more = bool(page["has_more"])
            cursor = int(page["oldest_turn_cursor"]) if page["oldest_turn_cursor"] else 0
        assert len(seen_dense_msgs) == 60

        # Assert 2: >80 turns conversation (95 turns, 190 msgs)
        snap_long = store.get("conv-long", "user-a", message_limit=30)
        assert snap_long["has_more_turns"] is True
        seen_long_turns = {t["turn_id"] for t in snap_long["turns"]}
        seen_long_msgs = {m["message_id"] for m in snap_long["messages"]}
        cursor = int(snap_long["oldest_turn_cursor"])
        has_more = True
        pages_loaded = 0
        while has_more:
            page = store.list_turns_page("conv-long", "user-a", limit=20, before_turn_id=cursor)
            assert len(page["turns"]) > 0
            assert len(page["messages"]) > 0
            seen_long_turns.update(t["turn_id"] for t in page["turns"])
            seen_long_msgs.update(m["message_id"] for m in page["messages"])
            has_more = bool(page["has_more"])
            cursor = int(page["oldest_turn_cursor"]) if page["oldest_turn_cursor"] else 0
            pages_loaded += 1
        assert pages_loaded >= 4
        assert len(seen_long_turns) == 95
        assert len(seen_long_msgs) == 190

        # Assert 3a: Few turns + 40 legacy pre-turn msgs, snapshot covers all 3 turns
        snap_pre_all = store.get("conv-preturn", "user-a", message_limit=20)
        assert snap_pre_all["has_more_turns"] is False  # no dead "load older turns" button!
        assert snap_pre_all["has_older_messages"] is True
        seen_pre_msgs = {m["message_id"] for m in snap_pre_all["messages"]}
        before_seq = snap_pre_all["oldest_message_sequence"]
        has_older = True
        while has_older:
            older_page = store.list_older_messages("conv-preturn", "user-a", before_sequence=before_seq, limit=15)
            assert len(older_page["messages"]) > 0
            seen_pre_msgs.update(m["message_id"] for m in older_page["messages"])
            has_older = bool(older_page["has_older_messages"])
            before_seq = older_page["oldest_message_sequence"]
        assert len(seen_pre_msgs) == 46

        # Assert 3b: Few turns + 40 legacy pre-turn msgs, snapshot excludes turn 1
        snap_pre_partial = store.get("conv-preturn", "user-a", message_limit=4)
        assert snap_pre_partial["has_more_turns"] is True
        seen_pre_b = {m["message_id"] for m in snap_pre_partial["messages"]}
        page_pre = store.list_turns_page(
            "conv-preturn",
            "user-a",
            limit=20,
            before_turn_id=int(snap_pre_partial["oldest_turn_cursor"]),
        )
        assert len(page_pre["turns"]) == 1
        assert page_pre["has_more"] is False
        seen_pre_b.update(m["message_id"] for m in page_pre["messages"])
        assert len(seen_pre_b) == 46
        assert "pre-1" in seen_pre_b and "pre-40" in seen_pre_b
    finally:
        engine.dispose()


def test_r3_b05_dense_tail_turn_exceeding_message_limit_recovers_all_44_messages(tmp_path: Path) -> None:
    """R3-B05: [T1(2), T2(2), T3(40)] with message_limit=30 must make all 44 messages reachable without silent loss."""
    db_file = tmp_path / "r3_b05_dense_tail.db"
    engine = create_engine(f"sqlite+pysqlite:///{db_file}", future=True)
    metadata.create_all(engine)
    base = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)

    try:
        with engine.begin() as conn:
            conn.execute(
                insert(conversations).values(
                    conversation_id="conv-dense-tail",
                    user_id="user-a",
                    title="Dense tail turn",
                    provider="openai",
                    model_id="gpt-5",
                    state="active",
                    created_at=base,
                    updated_at=base,
                )
            )
            seq = 0
            expected_ids: set[str] = set()
            for ti, count in ((1, 2), (2, 2), (3, 40)):
                tid = f"dt-{ti}"
                t_ts = base + timedelta(minutes=ti * 10)
                first_mid = f"dtm-{ti}-0"
                last_mid = f"dtm-{ti}-{count - 1}"
                conn.execute(
                    insert(conversation_turns).values(
                        turn_id=tid,
                        conversation_id="conv-dense-tail",
                        user_id="user-a",
                        execution_id=f"ex-{tid}",
                        user_message_id=first_mid,
                        assistant_message_id=last_mid,
                        provider="openai",
                        model_id="gpt-5",
                        state="completed",
                        idempotency_key=f"ik-{tid}",
                        created_at=t_ts,
                        updated_at=t_ts,
                    )
                )
                for mi in range(count):
                    seq += 1
                    mid = f"dtm-{ti}-{mi}"
                    expected_ids.add(mid)
                    conn.execute(
                        insert(conversation_messages).values(
                            message_id=mid,
                            conversation_id="conv-dense-tail",
                            user_id="user-a",
                            sequence=seq,
                            role="user" if mi % 2 == 0 else "assistant",
                            content=f"msg {ti}.{mi}",
                            status="completed",
                            retryable=False,
                            turn_id=tid,
                            created_at=t_ts + timedelta(seconds=mi),
                            updated_at=t_ts + timedelta(seconds=mi),
                        )
                    )

        store = PostgresChatStore(engine)
        snap = store.get("conv-dense-tail", "user-a", message_limit=30)
        assert snap is not None
        # Tail turn T3 (40 msgs) must be returned intact so paging by turn never drops dtm-3-0..dtm-3-9
        assert snap["has_more_turns"] is True
        assert snap["oldest_turn_cursor"] is not None
        seen_msgs = {m["message_id"] for m in snap["messages"]}
        assert len(seen_msgs) == 40
        assert "dtm-3-0" in seen_msgs and "dtm-3-39" in seen_msgs

        cursor = int(snap["oldest_turn_cursor"])
        has_more = True
        while has_more:
            page = store.list_turns_page("conv-dense-tail", "user-a", limit=20, before_turn_id=cursor)
            assert len(page["turns"]) > 0
            seen_msgs.update(m["message_id"] for m in page["messages"])
            has_more = bool(page["has_more"])
            cursor = int(page["oldest_turn_cursor"]) if page["oldest_turn_cursor"] else 0

        assert seen_msgs == expected_ids
        assert len(seen_msgs) == 44
    finally:
        engine.dispose()


def test_r4_b05_giant_tail_turn_paginated_by_message_without_cap_loss_or_reordering(tmp_path: Path) -> None:
    """R4-B05:
    1) [T1(2), T2(2), T3(520)] with message_limit=30:
       - Initial snapshot does NOT expand tail turn past cap; keeps 30 msgs (seq 495..524),
         has_older_messages=True (oldest_message_sequence=495), has_more_turns=False, oldest_turn_cursor=None.
       - Paging by /messages within T3 keeps has_more_turns=False until seq 5 (start of T3) is reached;
         once seq 5 is reached, has_more_turns becomes True pointing at pk(T3).
       - Both continuing via /messages AND switching to /turns at that point recover all 524/524
         messages in strictly ascending sequence order [1..524] with zero duplicates.
    2) [T1(600)] with message_limit=30:
       - Initial snapshot keeps 30 msgs (seq 571..600), has_older_messages=True, has_more_turns=False.
       - Paging to completion recovers all 600/600 messages in strictly ascending order [1..600]
         with zero duplicates and has_more_turns always False.
    """
    db_file = tmp_path / "r4_b05_giant.db"
    engine = create_engine(f"sqlite+pysqlite:///{db_file}", future=True)
    metadata.create_all(engine)
    base = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)

    def _seed(conv_id: str, spec: tuple[tuple[int, int], ...]) -> list[str]:
        all_ids: list[str] = []
        with engine.begin() as conn:
            conn.execute(
                insert(conversations).values(
                    conversation_id=conv_id,
                    user_id="user-a",
                    title=conv_id,
                    provider="openai",
                    model_id="gpt-5",
                    state="active",
                    created_at=base,
                    updated_at=base,
                )
            )
            seq = 0
            for ti, count in spec:
                tid = f"{conv_id}-t{ti}"
                t_ts = base + timedelta(minutes=ti * 10)
                conn.execute(
                    insert(conversation_turns).values(
                        turn_id=tid,
                        conversation_id=conv_id,
                        user_id="user-a",
                        execution_id=f"ex-{tid}",
                        user_message_id=f"{conv_id}-m{ti}-0",
                        assistant_message_id=f"{conv_id}-m{ti}-{count - 1}",
                        provider="openai",
                        model_id="gpt-5",
                        state="completed",
                        idempotency_key=f"ik-{tid}",
                        created_at=t_ts,
                        updated_at=t_ts,
                    )
                )
                for mi in range(count):
                    seq += 1
                    mid = f"{conv_id}-m{ti}-{mi}"
                    all_ids.append(mid)
                    conn.execute(
                        insert(conversation_messages).values(
                            message_id=mid,
                            conversation_id=conv_id,
                            user_id="user-a",
                            sequence=seq,
                            role="user" if mi % 2 == 0 else "assistant",
                            content=f"msg {ti}.{mi}",
                            status="completed",
                            retryable=False,
                            turn_id=tid,
                            created_at=t_ts + timedelta(milliseconds=mi * 100),
                            updated_at=t_ts + timedelta(milliseconds=mi * 100),
                        )
                    )
        return all_ids

    try:
        ids_524 = _seed("conv-520-multi", ((1, 2), (2, 2), (3, 520)))
        ids_600 = _seed("conv-600-single", ((1, 600),))
        store = PostgresChatStore(engine)

        # --- Scenario 1: [T1(2), T2(2), T3(520)] ---
        snap = store.get("conv-520-multi", "user-a", message_limit=30)
        assert snap is not None
        assert len(snap["messages"]) == 30
        assert snap["messages"][0]["sequence"] == 495
        assert snap["messages"][-1]["sequence"] == 524
        assert snap["has_older_messages"] is True
        assert snap["oldest_message_sequence"] == 495
        # Giant tail turn holds back turn pagination until start of T3 (seq 5) is reached
        assert snap["has_more_turns"] is False
        assert snap["oldest_turn_cursor"] is None

        # Path A: Paginate by /messages until has_more_turns unlocks at seq 5, then switch to /turns
        loaded_a = list(snap["messages"])
        cursor_seq = snap["oldest_message_sequence"]
        unlocked_turn_cursor: str | None = None
        for page_size in (100, 100, 100, 100, 90):  # 495 -> 395 -> 295 -> 195 -> 95 -> 5
            pg = store.list_older_messages("conv-520-multi", "user-a", before_sequence=int(cursor_seq), limit=page_size)
            loaded_a = list(pg["messages"]) + loaded_a
            cursor_seq = pg["oldest_message_sequence"]
            if cursor_seq is not None and int(cursor_seq) > 5:
                assert pg["has_more_turns"] is False
                assert pg["oldest_turn_cursor"] is None
            else:
                assert int(cursor_seq) == 5
                assert pg["has_more_turns"] is True
                assert pg["oldest_turn_cursor"] is not None
                unlocked_turn_cursor = str(pg["oldest_turn_cursor"])
        assert unlocked_turn_cursor is not None
        pg_turns = store.list_turns_page("conv-520-multi", "user-a", limit=20, before_turn_id=int(unlocked_turn_cursor))
        assert pg_turns["has_more"] is False
        loaded_a = list(pg_turns["messages"]) + loaded_a
        assert [m["message_id"] for m in loaded_a] == ids_524
        assert [int(m["sequence"]) for m in loaded_a] == list(range(1, 525))
        assert len({m["message_id"] for m in loaded_a}) == 524

        # Path B: Pure /messages pagination to completion
        loaded_b = list(snap["messages"])
        has_old = bool(snap["has_older_messages"])
        old_seq = snap["oldest_message_sequence"]
        while has_old and old_seq is not None:
            pg = store.list_older_messages("conv-520-multi", "user-a", before_sequence=int(old_seq), limit=100)
            loaded_b = list(pg["messages"]) + loaded_b
            has_old = bool(pg["has_older_messages"])
            old_seq = pg["oldest_message_sequence"]
        assert [m["message_id"] for m in loaded_b] == ids_524
        assert [int(m["sequence"]) for m in loaded_b] == list(range(1, 525))

        # --- Scenario 2: [T1(600)] ---
        snap600 = store.get("conv-600-single", "user-a", message_limit=30)
        assert snap600 is not None
        assert len(snap600["messages"]) == 30
        assert snap600["messages"][0]["sequence"] == 571
        assert snap600["has_older_messages"] is True
        assert snap600["oldest_message_sequence"] == 571
        assert snap600["has_more_turns"] is False
        assert snap600["oldest_turn_cursor"] is None

        loaded_600 = list(snap600["messages"])
        has_old6 = bool(snap600["has_older_messages"])
        old_seq6 = snap600["oldest_message_sequence"]
        while has_old6 and old_seq6 is not None:
            pg = store.list_older_messages("conv-600-single", "user-a", before_sequence=int(old_seq6), limit=120)
            assert pg["has_more_turns"] is False
            assert pg["oldest_turn_cursor"] is None
            loaded_600 = list(pg["messages"]) + loaded_600
            has_old6 = bool(pg["has_older_messages"])
            old_seq6 = pg["oldest_message_sequence"]
        assert [m["message_id"] for m in loaded_600] == ids_600
        assert [int(m["sequence"]) for m in loaded_600] == list(range(1, 601))
        assert len({m["message_id"] for m in loaded_600}) == 600
    finally:
        engine.dispose()



