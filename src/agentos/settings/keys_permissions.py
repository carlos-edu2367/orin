"""Registered user-only setting keys for turn taint enforcement policy (R-49)."""
from __future__ import annotations

from .registry import Scope, SettingKey, register

PERMISSION_TAINT_KEYS: tuple[SettingKey, ...] = (
    SettingKey(
        path="permissions.taintPolicy",
        type="choice",
        choices=("audit", "enforce", "off"),
        default="audit",
        scope=Scope.USER_ONLY,
        group="security",
        label="Política de proteção em turnos com conteúdo externo (taint)",
        description=(
            "Define o comportamento quando um turno ingere conteúdo externo não confiável (web/MCP): "
            "'audit' registra nota de auditoria, 'enforce' exige confirmação humana para ferramentas sensíveis "
            "(exceto regras explícitas do usuário/gerenciadas/CLI) e 'off' desativa a verificação."
        ),
    ),
)

for _key in PERMISSION_TAINT_KEYS:
    register(_key)

__all__ = ["PERMISSION_TAINT_KEYS"]
