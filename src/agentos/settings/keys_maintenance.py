"""User-only settings keys for local SQLite database maintenance (Etapa 3.25 / R-79)."""
from __future__ import annotations

from .registry import Scope, SettingKey, register

MAINTENANCE_KEYS: tuple[SettingKey, ...] = (
    SettingKey(
        path="db.activityRetention.autoPruneEnabled",
        type="bool",
        default=False,
        scope=Scope.USER_ONLY,
        group="db",
        label="Limpeza automática de eventos antigos de atividade",
        description="Habilita a remoção automática de eventos antigos de atividade durante a manutenção do SQLite.",
    ),
    SettingKey(
        path="db.activityRetention.keepDays",
        type="number",
        default=90,
        minimum=7,
        maximum=3650,
        scope=Scope.USER_ONLY,
        group="db",
        label="Dias de retenção de eventos de atividade",
        description="Quantidade de dias de histórico de atividade preservados quando a limpeza automática estiver ativa.",
    ),
)

for _key in MAINTENANCE_KEYS:
    register(_key)
