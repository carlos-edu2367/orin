"""Channel-agnostic delivery and routing abstractions (Etapa 3.21 / R-71)."""
from __future__ import annotations

from .adapter import (
    ChannelAdapter,
    ChannelAttachment,
    ChannelDecisionCard,
    ChannelProgressUpdate,
)
from .routing import ChannelConversationRouter

__all__ = [
    "ChannelAdapter",
    "ChannelAttachment",
    "ChannelConversationRouter",
    "ChannelDecisionCard",
    "ChannelProgressUpdate",
]
