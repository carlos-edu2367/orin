"""Send one short notice to the person on Discord, when they turned that on (``schedules.notifyDiscordOnFailure``).

Shared by the chat worker (schedule failures) and the /goal (a goal that needs the person). Everything is lazy and best
effort: a missing bot, a closed channel or a slow network returns ``False`` and never raises into the caller.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

logger = logging.getLogger("agentos.discord.notify_user")


def discord_failure_notices_enabled() -> bool:
    try:
        from agentos.settings.loader import load_effective_settings

        effective = load_effective_settings(None)
        data = getattr(effective, "data", effective)
        schedules = data.get("schedules") if isinstance(data, Mapping) else None
        return bool(schedules.get("notifyDiscordOnFailure", False)) if isinstance(schedules, Mapping) else False
    except Exception:  # noqa: BLE001 - an unreadable setting means off
        return False


def send_discord_notice(engine: Any, user_id: str, message: str, *, timeout: float = 5.0) -> bool:
    """Post ``message`` to the person's default Discord channel (or DM) if the notice setting is on; ``True`` when sent."""
    if not discord_failure_notices_enabled() or engine is None or not str(user_id or "").strip():
        return False
    try:
        import asyncio

        from agentos.discord.rest_client import DiscordRestClient
        from agentos.discord.store import PostgresDiscordStore
        from agentos.persistence.provider_secrets import ProviderSecretCipher

        cipher = ProviderSecretCipher.from_environment(required=True)
        discord_store = PostgresDiscordStore(engine, cipher)
        config = discord_store.get_config(user_id)
        token = discord_store.get_decrypted_bot_token(user_id)
        if not config or not config.enabled or not token:
            return False

        async def _dispatch() -> bool:
            async with DiscordRestClient(token) as rest:
                channel_id = str(getattr(config, "default_notify_channel_id", "") or "").strip()
                if not channel_id:
                    allowed = tuple(getattr(config, "allowed_discord_user_ids", ()) or ())
                    if not allowed:
                        return False
                    dm = await rest.open_dm(str(allowed[0]))
                    channel_id = str(dm.get("id") or "").strip() if isinstance(dm, Mapping) else ""
                    if not channel_id:
                        return False
                await rest.send_message(channel_id, content=message)
                return True

        return bool(asyncio.run(asyncio.wait_for(_dispatch(), timeout=timeout)))
    except Exception as exc:  # noqa: BLE001 - never block or fail a worker on network errors
        logger.warning("discord notice skipped: %s", exc)
        return False


__all__ = ["discord_failure_notices_enabled", "send_discord_notice"]
