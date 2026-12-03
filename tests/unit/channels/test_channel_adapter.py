from __future__ import annotations

from typing import Any

import pytest

from agentos.channels import (
    ChannelAdapter,
    ChannelAttachment,
    ChannelDecisionCard,
    ChannelProgressUpdate,
)
from agentos.discord.adapter import DiscordChannelAdapter
from agentos.discord.rest_client import DiscordAttachmentError, DiscordRestClient


class _FakeRest:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.edited: list[dict[str, Any]] = []
        self.downloaded: list[tuple[str, int]] = []
        self._seq = 0

    async def send_message(self, channel_id: str, **kwargs: Any) -> dict[str, Any]:
        self._seq += 1
        entry = {"id": f"msg_{self._seq}", "channel_id": channel_id, **kwargs}
        self.sent.append(entry)
        return entry

    async def edit_message(self, channel_id: str, message_id: str, **kwargs: Any) -> dict[str, Any]:
        entry = {"id": message_id, "channel_id": channel_id, **kwargs}
        self.edited.append(entry)
        return entry

    async def download_attachment(self, url: str, *, max_bytes: int) -> bytes:
        self.downloaded.append((url, max_bytes))
        return b"OggS-fake-audio"


@pytest.mark.anyio
async def test_discord_channel_adapter_conforms_to_protocol_and_chunks_2000_chars() -> None:
    rest = _FakeRest()
    adapter = DiscordChannelAdapter(rest)  # type: ignore[arg-type]
    assert isinstance(adapter, ChannelAdapter)

    long_text = ("Linha de relatório técnico com conteúdo detalhado.\n" * 80).strip()
    assert len(long_text) > 2000
    att = ChannelAttachment(filename="report.txt", content=b"ok", content_type="text/plain")

    ids = await adapter.send_text("ch-1", long_text, reply_to_message_id="m-orig", attachments=[att])
    assert len(ids) >= 2
    assert len(rest.sent) == len(ids)
    # Reply only on first chunk; attachment only on last chunk
    assert rest.sent[0]["reply_to_message_id"] == "m-orig"
    assert rest.sent[0]["files"] is None
    assert rest.sent[-1]["reply_to_message_id"] is None
    assert rest.sent[-1]["files"] is not None
    assert rest.sent[-1]["files"][0].filename == "report.txt"
    assert all(len(str(msg["content"])) <= 2000 for msg in rest.sent)


@pytest.mark.anyio
async def test_discord_channel_adapter_upsert_progress_decision_card_and_fetch_audio() -> None:
    rest = _FakeRest()
    adapter = DiscordChannelAdapter(rest)  # type: ignore[arg-type]

    # Create progress message
    created_id = await adapter.upsert_progress(
        "ch-2",
        ChannelProgressUpdate(embed={"title": "Executando"}, components=[{"type": 1}]),
    )
    assert created_id == "msg_1"
    assert len(rest.sent) == 1

    # Edit existing progress message
    edited_id = await adapter.upsert_progress(
        "ch-2",
        ChannelProgressUpdate(
            message_id=created_id,
            embed={"title": "Concluído"},
            components=[],
        ),
    )
    assert edited_id == "msg_1"
    assert len(rest.edited) == 1
    assert rest.edited[0]["embeds"] == [{"title": "Concluído"}]

    # Publish decision card
    card_id = await adapter.publish_decision_card(
        "ch-2",
        ChannelDecisionCard(embed={"title": "Permissão"}, components=[{"type": 1, "components": []}]),
    )
    assert card_id == "msg_2"

    # Fetch audio
    data = await adapter.fetch_audio("https://cdn.discordapp.com/attachments/1/2/voice.ogg", max_bytes=1024)
    assert data == b"OggS-fake-audio"
    assert rest.downloaded == [("https://cdn.discordapp.com/attachments/1/2/voice.ogg", 1024)]


@pytest.mark.anyio
async def test_discord_channel_adapter_fetch_audio_enforces_rest_client_ssrf_guard() -> None:
    real_rest = DiscordRestClient("bot-token")
    adapter = DiscordChannelAdapter(real_rest)
    with pytest.raises(DiscordAttachmentError):
        await adapter.fetch_audio("http://127.0.0.1:8080/internal.ogg", max_bytes=1024)
