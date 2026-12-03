"""Registered user-only setting keys for scheduled chats guardrails and notifications (R-55, R-56)."""
from __future__ import annotations

from .registry import Scope, SettingKey, register

DEFAULT_MIN_INTERVAL_MINUTES = 15
DEFAULT_MAX_ACTIVE_SCHEDULES = 20
DEFAULT_NOTIFY_DISCORD_ON_FAILURE = False

SCHEDULE_KEYS: tuple[SettingKey, ...] = (
    SettingKey(
        path="schedules.minIntervalMinutes",
        type="number",
        default=DEFAULT_MIN_INTERVAL_MINUTES,
        minimum=1,
        maximum=1440,
        scope=Scope.USER_ONLY,
        group="schedules",
        label="Intervalo mínimo entre execuções agendadas (minutos)",
        description=(
            "Define o intervalo mínimo em minutos permitido ao criar ou editar agendas recorrentes na interface. "
            "Agendas recorrentes criadas pelo modelo mantêm o piso rígido de 15 minutos."
        ),
    ),
    SettingKey(
        path="schedules.maxActive",
        type="number",
        default=DEFAULT_MAX_ACTIVE_SCHEDULES,
        minimum=1,
        maximum=500,
        scope=Scope.USER_ONLY,
        group="schedules",
        label="Limite máximo de agendas ativas por usuário",
        description="Número máximo global de ações agendadas no estado ACTIVE permitidas simultaneamente.",
    ),
    SettingKey(
        path="schedules.notifyDiscordOnFailure",
        type="boolean",
        default=DEFAULT_NOTIFY_DISCORD_ON_FAILURE,
        scope=Scope.USER_ONLY,
        group="schedules",
        label="Notificar falhas de agenda no Discord",
        description=(
            "Quando habilitado, envia alerta cross-process via API REST do Discord na primeira falha "
            "ou na pausa automática de uma agenda por falhas consecutivas."
        ),
    ),
)

for _key in SCHEDULE_KEYS:
    register(_key)

__all__ = [
    "DEFAULT_MAX_ACTIVE_SCHEDULES",
    "DEFAULT_MIN_INTERVAL_MINUTES",
    "DEFAULT_NOTIFY_DISCORD_ON_FAILURE",
    "SCHEDULE_KEYS",
]
