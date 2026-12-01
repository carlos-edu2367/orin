"""Registered setting keys for browser profile persistence (Onda 2 / R-39)."""
from __future__ import annotations

from .registry import Scope, SettingKey, register

WEB_BROWSER_KEYS: tuple[SettingKey, ...] = (
    SettingKey(
        path="browser.profileMode",
        type="choice",
        default="isolated",
        scope=Scope.USER_ONLY,
        group="browser",
        label="Modo do perfil do navegador",
        description=(
            "Define se o navegador Playwright inicia em sessão isolada (padrão) ou reutiliza "
            "um perfil persistente em disco por workspace."
        ),
        choices=("isolated", "persistent"),
    ),
    SettingKey(
        path="browser.persistentWorkspaces",
        type="string_list",
        default=[],
        scope=Scope.USER_ONLY,
        group="browser",
        label="Workspaces com perfil persistente de navegador",
        description=(
            "Lista opcional de identificadores de workspace que usam perfil persistente do "
            "Playwright mesmo quando o modo padrão está em isolado."
        ),
    ),
)

for _key in WEB_BROWSER_KEYS:
    register(_key)

__all__ = ["WEB_BROWSER_KEYS"]
