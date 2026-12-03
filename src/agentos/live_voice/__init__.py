"""Live voice package exports resolved lazily so importing submodules does not pull numpy (Onda 2 / R-40)."""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .sprites import (
        ArbitrationAction,
        ArbitrationDecision,
        AudioArbitrator,
        AudioPriority,
        AudioSprite,
        AudioSpriteBank,
        SpriteCategory,
        ThinkingVocalizationController,
    )

__all__ = [
    "ArbitrationAction",
    "ArbitrationDecision",
    "AudioArbitrator",
    "AudioPriority",
    "AudioSprite",
    "AudioSpriteBank",
    "SpriteCategory",
    "ThinkingVocalizationController",
]


def __getattr__(name: str):
    if name in __all__:
        from . import sprites

        return getattr(sprites, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
