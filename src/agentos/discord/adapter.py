"""Discord implementation of ChannelAdapter over DiscordRestClient (Etapa 3.21 / R-71).

Operates strictly over Orin's own ``DiscordRestClient`` (no discord-py dependency).
"""
from __future__ import annotations

from collections.abc import Sequence

from agentos.channels.adapter import (
    ChannelAttachment,
    ChannelDecisionCard,
    ChannelProgressUpdate,
)
from agentos.discord.formatter import split_discord_markdown
from agentos.discord.rest_client import DiscordFileAttachment, DiscordRestClient


def _to_discord_files(
    attachments: Sequence[ChannelAttachment | DiscordFileAttachment],
) -> list[DiscordFileAttachment]:
    out: list[DiscordFileAttachment] = []
    for item in attachments:
        if isinstance(item, DiscordFileAttachment):
            out.append(item)
        else:
            out.append(
                DiscordFileAttachment(
                    filename=item.filename,
                    content=item.content,
                    content_type=item.content_type,
                )
            )
    return out


class DiscordChannelAdapter:
    """Implements ``ChannelAdapter`` on top of ``DiscordRestClient``."""

    def __init__(self, rest_client: DiscordRestClient) -> None:
        self._rest = rest_client

    @property
    def rest_client(self) -> DiscordRestClient:
        return self._rest

    async def send_text(
        self,
        channel_id: str,
        text: str,
        *,
        reply_to_message_id: str | None = None,
        attachments: Sequence[ChannelAttachment | DiscordFileAttachment] = (),
    ) -> list[str]:
        chunks = split_discord_markdown(text) if text else []
        discord_files = _to_discord_files(attachments)
        sent_ids: list[str] = []

        if not chunks and discord_files:
            return await self.send_attachments(
                channel_id,
                attachments,
                caption="",
                reply_to_message_id=reply_to_message_id,
            )

        for idx, chunk in enumerate(chunks):
            is_first = idx == 0
            is_last = idx == len(chunks) - 1
            sent = await self._rest.send_message(
                channel_id,
                content=chunk,
                files=discord_files if is_last and discord_files else None,
                reply_to_message_id=reply_to_message_id if is_first else None,
            )
            msg_id = str(sent.get("id") or "").strip() if isinstance(sent, dict) else ""
            if msg_id:
                sent_ids.append(msg_id)
        return sent_ids

    async def send_attachments(
        self,
        channel_id: str,
        attachments: Sequence[ChannelAttachment | DiscordFileAttachment],
        *,
        caption: str = "",
        reply_to_message_id: str | None = None,
    ) -> list[str]:
        discord_files = _to_discord_files(attachments)
        if not discord_files:
            return []
        sent = await self._rest.send_message(
            channel_id,
            content=caption,
            files=discord_files,
            reply_to_message_id=reply_to_message_id,
        )
        msg_id = str(sent.get("id") or "").strip() if isinstance(sent, dict) else ""
        return [msg_id] if msg_id else []

    async def upsert_progress(
        self,
        channel_id: str,
        update: ChannelProgressUpdate,
    ) -> str | None:
        kwargs: dict[str, object] = {
            "embeds": [dict(update.embed)] if update.embed else None,
            "components": [dict(c) for c in update.components],
        }
        if update.content is not None:
            kwargs["content"] = update.content
        if update.message_id:
            await self._rest.edit_message(channel_id, update.message_id, **kwargs)  # type: ignore[arg-type]
            return update.message_id
        sent = await self._rest.send_message(channel_id, **kwargs)  # type: ignore[arg-type]
        msg_id = str(sent.get("id") or "").strip() if isinstance(sent, dict) else ""
        return msg_id or None

    async def publish_decision_card(
        self,
        channel_id: str,
        card: ChannelDecisionCard,
    ) -> str | None:
        kwargs: dict[str, object] = {
            "embeds": [dict(card.embed)] if card.embed else None,
            "components": [dict(c) for c in card.components],
        }
        if card.content is not None:
            kwargs["content"] = card.content
        sent = await self._rest.send_message(channel_id, **kwargs)  # type: ignore[arg-type]
        msg_id = str(sent.get("id") or "").strip() if isinstance(sent, dict) else ""
        return msg_id or None

    async def fetch_audio(
        self,
        url: str,
        *,
        max_bytes: int,
    ) -> bytes:
        return await self._rest.download_attachment(url, max_bytes=max_bytes)
