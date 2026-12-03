"""Registered setting keys for tool catalog caps per provider (R-59)."""
from __future__ import annotations

from .registry import Scope, SettingKey, register

TOOL_CAP_KEYS: tuple[SettingKey, ...] = (
    SettingKey(
        path="tools.maxPerRequestByProvider",
        type="map",
        item_type="number",
        default={},
        scope=Scope.ANY,
        group="tools",
        label="Limite máximo de ferramentas por requisição (por provedor)",
        description=(
            "Sobrescreve o teto padrão de ferramentas enviadas em uma única requisição para cada provedor "
            "(ex.: {'openai': 128, 'ollama': 64, 'anthropic': 256})."
        ),
    ),
)

for _key in TOOL_CAP_KEYS:
    register(_key)

__all__ = ["TOOL_CAP_KEYS"]
