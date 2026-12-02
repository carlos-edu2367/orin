"""Channel-agnostic messaging protocol (Etapa 3.21 / R-71 parte 1).

Decouples Orin's conversation/watch orchestration from channel-specific REST
payloads (Discord today; extensible without external SDK lock-in — D-10).
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class ChannelAttachment:
    """Outbound binary attachment independent of channel transport."""

    filename: str
    content: bytes
    content_type: str = "application/octet-stream"


@dataclass(frozen=True, slots=True)
class ChannelProgressUpdate:
    """Editable progress card update."""

    message_id: str | None = None
    embed: Mapping[str, Any] = field(default_factory=dict)
    components: Sequence[Mapping[str, Any]] = ()
    content: str | None = None


@dataclass(frozen=True, slots=True)
class ChannelDecisionCard:
    """Interactive decision card (tool permission, plan approval, or user question)."""

    embed: Mapping[str, Any] = field(default_factory=dict)
    components: Sequence[Mapping[str, Any]] = ()
    content: str | None = None


@runtime_checkable
class ChannelAdapter(Protocol):
    """Minimal async delivery contract for an external chat channel."""

    async def send_text(
        self,
        channel_id: str,
        text: str,
        *,
        reply_to_message_id: str | None = None,
        attachments: Sequence[ChannelAttachment] = (),
    ) -> list[str]:
        """Send text (chunked to platform limits) with optional attachments on the final chunk."""
        ...

    async def send_attachments(
        self,
        channel_id: str,
        attachments: Sequence[ChannelAttachment],
        *,
        caption: str = "",
        reply_to_message_id: str | None = None,
    ) -> list[str]:
        """Send one or more binary attachments with an optional caption."""
        ...

    async def upsert_progress(
        self,
        channel_id: str,
        update: ChannelProgressUpdate,
    ) -> str | None:
        """Edit an existing progress card if ``update.message_id`` is set, or create a new one."""
        ...

    async def publish_decision_card(
        self,
        channel_id: str,
        card: ChannelDecisionCard,
    ) -> str | None:
        """Publish an interactive decision card and return its channel message ID."""
        ...

    async def fetch_audio(
        self,
        url: str,
        *,
        max_bytes: int,
    ) -> bytes:
        """Download an inbound audio/media attachment subject to platform SSRF & size checks."""
        ...
