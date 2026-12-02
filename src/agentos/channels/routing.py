"""Persistent channel/thread conversation router with per-conversation locks (Etapa 3.22 / R-71).

- Direct Messages (``is_dm=True``) always route to the user's Orin Friend conversation.
- Guild channels and threads resolve to a dedicated conversation persisted in
  ``discord_channel_routes`` keyed by ``(user_id, channel_id, thread_id)``, so
  history survives Orin restarts.
- Locking is scoped per ``conversation_id`` (never blocking unrelated channels).
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import Any


class ChannelConversationRouter:
    """Resolves external channel/thread addresses to Orin conversations with per-conversation locks."""

    def __init__(self, *, discord_store: Any, chat_store: Any) -> None:
        self._discord_store = discord_store
        self._chat_store = chat_store
        self._locks: dict[str, asyncio.Lock] = {}

    def lock_for(self, conversation_id: str) -> asyncio.Lock:
        clean_cid = str(conversation_id or "").strip()
        lock = self._locks.get(clean_cid)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[clean_cid] = lock
        return lock

    def resolve_conversation(
        self,
        *,
        user_id: str,
        channel_id: str,
        thread_id: str = "",
        is_dm: bool = True,
        ensure_friend_fn: Callable[[str], Mapping[str, Any]],
        create_channel_conversation_fn: Callable[[str, str, str], Mapping[str, Any]],
    ) -> dict[str, Any]:
        """Resolve (or create and persist) the conversation for ``(user_id, channel_id, thread_id)``."""
        if is_dm:
            return dict(ensure_friend_fn(user_id))

        clean_channel = str(channel_id or "").strip()
        clean_thread = str(thread_id or "").strip()
        existing_route = self._discord_store.get_channel_route(
            user_id,
            clean_channel,
            thread_id=clean_thread,
        )
        if existing_route is not None:
            try:
                loaded = self._chat_store.get(existing_route.conversation_id, user_id)
                if isinstance(loaded, Mapping) and str(loaded.get("conversation_id") or "").strip():
                    return dict(loaded)
            except Exception:
                # Conversation was deleted or unreachable; recreate and rebind route below.
                pass

        created = dict(create_channel_conversation_fn(user_id, clean_channel, clean_thread))
        conv_id = str(created.get("conversation_id") or "").strip()
        if conv_id:
            self._discord_store.upsert_channel_route(
                user_id,
                clean_channel,
                conv_id,
                thread_id=clean_thread,
            )
        return created
