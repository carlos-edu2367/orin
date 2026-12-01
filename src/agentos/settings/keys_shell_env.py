"""Registered user-only setting keys for shell/verify/preview environment isolation (R-04)."""
from __future__ import annotations

from .registry import Scope, SettingKey, register

SHELL_ENV_KEYS: tuple[SettingKey, ...] = (
    SettingKey(
        path="shell.env.policy",
        type="choice",
        choices=("denylist", "allowlist", "inherit"),
        default="denylist",
        scope=Scope.USER_ONLY,
        group="security",
        label="Política de variáveis de ambiente do shell",
        description=(
            "Controla quais variáveis de ambiente do processo Orin são repassadas ao shell do agente, "
            "ao verify_project e aos servidores de preview: 'denylist' remove segredos conhecidos, "
            "'allowlist' mantém apenas variáveis essenciais da plataforma e a lista de passagem do usuário, "
            "e 'inherit' herda tudo."
        ),
    ),
    SettingKey(
        path="shell.env.passthrough",
        type="string_list",
        default=[],
        scope=Scope.USER_ONLY,
        group="security",
        label="Variáveis liberadas para o shell (passthrough)",
        description=(
            "Nomes exatos de variáveis (ex.: GH_TOKEN, MY_CUSTOM_VAR) explicitamente liberados para processos filhos "
            "mesmo quando bloqueados pela política denylist ou ausentes na allowlist."
        ),
    ),
    SettingKey(
        path="shell.env.extraDenylist",
        type="string_list",
        default=[],
        scope=Scope.USER_ONLY,
        group="security",
        label="Padrões extras bloqueados no shell",
        description=(
            "Nomes ou padrões adicionais (ex.: INTERNAL_*_KEY) removidos do ambiente de processos filhos "
            "além da lista padrão de segredos."
        ),
    ),
)

for _key in SHELL_ENV_KEYS:
    register(_key)

__all__ = [
    "SHELL_ENV_KEYS",
]
