"""Channel-agnostic delivery and routing abstractions (Etapa 3.21 / R-71)."""
from __future__ import annotations

from .adapter import (
    ChannelAdapter,
    ChannelAttachment,
    ChannelDecisionCard,
    ChannelProgressUpdate,
)

__all__ = [
    "ChannelAdapter",
    "ChannelAttachment",
    "ChannelDecisionCard",
    "ChannelProgressUpdate",
]
