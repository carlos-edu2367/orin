"""Tests verifying Discord SessionWatchCoordinator never loops full conversation snapshots (Onda 2 / R-27)."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import sqlalchemy as sa

from agentos.conversations.chat import PostgresChatStore
from agentos.conversations.snapshot_queries import query_pending_interactive_state
from agentos.discord.bridge_service import DiscordBridgeService, SessionWatchCoordinator
from agentos.discord.store import PostgresDiscordStore
from agentos.persistence.postgres.schema import (
    conversation_activity_events,
    conversations,
    metadata,
)
from agentos.persistence.sqlite import create_local_engine


def test_session_watch_coordinator_uses_timestamp_cache_and_zero_full_snapshots_on_sqlite(tmp_path: Path) -> None:
    db_url = f"sqlite+pysqlite:///{(tmp_path / 'discord_poll.db').as_posix()}"
    engine = create_local_engine(db_url)
    try:
        metadata.create_all(engine)
        chat_store = PostgresChatStore(engine)
        discord_store = PostgresDiscordStore(engine)
        discord_store.save_config(
            "u1",
            enabled=True,
            bot_token="bot-token-test",
            allowed_channel_ids=("123456789012345678",),
            allowed_discord_user_ids=("987654321098765432",),
            default_notify_channel_id="123456789012345678",
        )
        receipt = chat_store.create(
            user_id="u1",
            message="Implement feature",
            provider="openai",
            model_id="gpt-4.1",
            idempotency_key="idem-1",
            code_mode="code",
        )
        cid = str(receipt.conversation_id)
        turn_id = str(receipt.turn_id)

        bridge = DiscordBridgeService(chat_application=chat_store, discord_store=discord_store)
        coord = SessionWatchCoordinator(bridge, poll_interval_seconds=2.0)

        with patch.object(chat_store, "get", side_effect=AssertionError("full chat_store.get() must NOT be called")):
            # First tick inspects the changed conversation via lightweight header + interactive query
            w1 = coord._discover_blocked_code_sessions_sync(user_id="u1", existing_watches=())
            assert w1 == []

            # Second tick with unchanged (updated_at, state) skips inspection completely
            with patch.object(bridge, "_inspect_conversation_by_id", side_effect=AssertionError("unchanged conv should be skipped")):
                w2 = coord._discover_blocked_code_sessions_sync(user_id="u1", existing_watches=())
                assert w2 == []

            # Now simulate an AskUserQuestion event + updated_at bump
            now = datetime.now(UTC)
            with engine.begin() as conn:
                conn.execute(
                    sa.insert(conversation_activity_events).values(
                        event_id="evt_wait_1",
                        conversation_id=cid,
                        user_id="u1",
                        turn_id=turn_id,
                        execution_id="exec_1",
                        agent_id="main",
                        parent_agent_id=None,
                        event_type="turn.waiting_user",
                        sequence=1,
                        summary="Aguardando resposta",
                        payload={
                            "in_turn": True,
                            "state": "waiting_user_in_turn",
                            "questions": [{"question": "Qual banco usar?"}],
                        },
                        visibility="public",
                        created_at=now,
                    )
                )
                conn.execute(
                    sa.update(conversations)
                    .where(conversations.c.conversation_id == cid)
                    .values(updated_at=now)
                )

            # Lightweight interactive query returns the new event
            state = query_pending_interactive_state(engine, cid, "u1")
            assert state["has_new_events"] is True
            assert len(state["turns"]) >= 1

            # Next tick detects the blocked Code session and attaches code_auto watch WITHOUT calling chat_store.get
            w3 = coord._discover_blocked_code_sessions_sync(user_id="u1", existing_watches=())
            assert len(w3) == 1
            assert w3[0].origin == "code_auto"
            assert w3[0].target_conversation_id == cid

            # Inspecting the watch also avoids chat_store.get()
            insp = bridge._inspect_watched_session(w3[0])
            assert insp is not None
            assert insp["snapshot"]["pending_block"]["kind"] == "ask_user"
    finally:
        engine.dispose()
