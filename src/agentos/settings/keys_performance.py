"""User-only settings keys for how much of the computer the agents may take."""
from __future__ import annotations

from .registry import Scope, SettingKey, register

LOW_PRIORITY_KEY = "performance.lowPriority.enabled"

PERFORMANCE_KEYS: tuple[SettingKey, ...] = (
    SettingKey(
        path=LOW_PRIORITY_KEY,
        type="boolean",
        default=False,
        scope=Scope.USER_ONLY,
        group="performance",
        label="Ativar baixa prioridade",
        description=(
            "Tudo o que os agentes fazem e rodam (comandos, testes, compilações, CLIs e servidores MCP) usa só o "
            "processador que sobra, e o que você está usando passa na frente."
        ),
    ),
)

for _key in PERFORMANCE_KEYS:
    register(_key)


def is_low_priority_enabled() -> bool:
    from .loader import load_effective_settings
    from .registry import resolve

    return resolve(load_effective_settings(None), LOW_PRIORITY_KEY).value is True


__all__ = ["LOW_PRIORITY_KEY", "PERFORMANCE_KEYS", "is_low_priority_enabled"]
