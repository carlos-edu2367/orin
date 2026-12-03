from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from agentos.channels import ChannelConversationRouter
from agentos.conversations.chat import PostgresChatStore
from agentos.discord.store import PostgresDiscordStore
from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
from agentos.persistence.postgres.schema import metadata
from agentos.persistence.provider_secrets import ProviderSecretCipher


def _alembic_cfg(db_url: str) -> Config:
    repo_root = Path(__file__).resolve().parents[3]
    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def test_migration_0080_upgrade_and_downgrade_on_sqlite(tmp_path: Path) -> None:
    db_path = tmp_path / "m0080.db"
    db_url = f"sqlite+pysqlite:///{db_path}"
    cfg = _alembic_cfg(db_url)

    command.upgrade(cfg, "0080_discord_channel_routes")
    engine = sa.create_engine(db_url)
    try:
        inspector = sa.inspect(engine)
        assert inspector.has_table("discord_channel_routes")
        cols = {c["name"] for c in inspector.get_columns("discord_channel_routes")}
        assert {"user_id", "channel_id", "thread_id", "conversation_id", "created_at", "updated_at"} <= cols
    finally:
        engine.dispose()

    command.downgrade(cfg, "0079_browser_handoff_requests")
    engine2 = sa.create_engine(db_url)
    try:
        assert not sa.inspect(engine2).has_table("discord_channel_routes")
    finally:
        engine2.dispose()

    command.upgrade(cfg, "0080_discord_channel_routes")
    engine3 = sa.create_engine(db_url)
    try:
        assert sa.inspect(engine3).has_table("discord_channel_routes")
    finally:
        engine3.dispose()


def test_channel_router_persists_channel_and_thread_across_restarts_while_dm_stays_friend(
    tmp_path: Path,
) -> None:
    engine = sa.create_engine(f"sqlite+pysqlite:///{tmp_path / 'routing.db'}")
    metadata.create_all(engine)
    try:
        activity = PostgresAgenticActivityStore(engine, "route-secret")
        chat_store = PostgresChatStore(engine, activity)
        discord_store = PostgresDiscordStore(engine, ProviderSecretCipher("master-key-routing-322"))

        user_id = "user-route-1"
        router1 = ChannelConversationRouter(discord_store=discord_store, chat_store=chat_store)

        def _ensure_friend(uid: str) -> dict[str, Any]:
            return dict(chat_store.ensure_friend_conversation(uid))

        def _create_channel_conv(uid: str, ch: str, th: str) -> dict[str, Any]:
            label = f"Discord #{ch}" + (f" ({th})" if th else "")
            created = chat_store.create(
                user_id=uid,
                message=f"Canal iniciado: {label}",
                provider="openai",
                model_id="gpt-5",
                idempotency_key=f"init:{uid}:{ch}:{th}",
                code_mode="chat",
            )
            return dict(chat_store.get(created.conversation_id, uid))

        # DM always maps to Friend conversation
        dm_conv = router1.resolve_conversation(
            user_id=user_id,
            channel_id="111222333444555666",
            is_dm=True,
            ensure_friend_fn=_ensure_friend,
            create_channel_conversation_fn=_create_channel_conv,
        )
        assert dm_conv["mode"] == "friend"

        # Guild channel gets its own dedicated conversation distinct from Friend
        ch_conv = router1.resolve_conversation(
            user_id=user_id,
            channel_id="222333444555666777",
            thread_id="",
            is_dm=False,
            ensure_friend_fn=_ensure_friend,
            create_channel_conversation_fn=_create_channel_conv,
        )
        assert ch_conv["conversation_id"] != dm_conv["conversation_id"]

        # Thread under the same channel gets a separate conversation
        th_conv = router1.resolve_conversation(
            user_id=user_id,
            channel_id="222333444555666777",
            thread_id="333444555666777888",
            is_dm=False,
            ensure_friend_fn=_ensure_friend,
            create_channel_conversation_fn=_create_channel_conv,
        )
        assert th_conv["conversation_id"] != ch_conv["conversation_id"]
        assert th_conv["conversation_id"] != dm_conv["conversation_id"]

        # Simulate restart: brand-new router instance resolves the exact same conversations from DB
        router2 = ChannelConversationRouter(discord_store=discord_store, chat_store=chat_store)
        ch_after_restart = router2.resolve_conversation(
            user_id=user_id,
            channel_id="222333444555666777",
            thread_id="",
            is_dm=False,
            ensure_friend_fn=_ensure_friend,
            create_channel_conversation_fn=lambda *_: pytest.fail("must reuse persisted channel route"),
        )
        th_after_restart = router2.resolve_conversation(
            user_id=user_id,
            channel_id="222333444555666777",
            thread_id="333444555666777888",
            is_dm=False,
            ensure_friend_fn=_ensure_friend,
            create_channel_conversation_fn=lambda *_: pytest.fail("must reuse persisted thread route"),
        )
        assert ch_after_restart["conversation_id"] == ch_conv["conversation_id"]
        assert th_after_restart["conversation_id"] == th_conv["conversation_id"]

        # Locks are independent per conversation_id
        lock_a = router2.lock_for(ch_conv["conversation_id"])
        lock_b = router2.lock_for(th_conv["conversation_id"])
        assert isinstance(lock_a, asyncio.Lock)
        assert lock_a is not lock_b
        assert router2.lock_for(ch_conv["conversation_id"]) is lock_a

        # Delete route works
        assert discord_store.delete_channel_route(user_id, "222333444555666777", thread_id="333444555666777888") is True
        assert discord_store.get_channel_route(user_id, "222333444555666777", thread_id="333444555666777888") is None
    finally:
        engine.dispose()
