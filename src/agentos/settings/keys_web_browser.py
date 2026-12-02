"""Registered setting keys for browser profile persistence and human handoff (Onda 2 / R-39, Onda 3 / R-42)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .registry import Scope, SettingKey, register

BROWSER_HUMAN_HANDOFF_KEY = "browser.humanHandoff.enabled"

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
    SettingKey(
        path=BROWSER_HUMAN_HANDOFF_KEY,
        type="boolean",
        default=False,
        scope=Scope.USER_ONLY,
        group="browser",
        label="Handoff humano no navegador",
        description=(
            "Habilita a entrega temporária de controle do navegador ao usuário (browser_request_help, "
            "browser_request_secret, visualização ao vivo e aba Navegador na Bancada). "
            "Desligado por padrão."
        ),
    ),
)

for _key in WEB_BROWSER_KEYS:
    register(_key)


def is_browser_human_handoff_enabled(settings: Any | None = None) -> bool:
    """Return True only when user-only setting ``browser.humanHandoff.enabled`` is explicitly True."""
    from .loader import load_effective_settings
    from .registry import resolve

    effective = settings
    if effective is None or (
        not isinstance(effective, Mapping)
        and getattr(effective, "layers", None) == ()
        and not getattr(effective, "data", None)
    ):
        effective = load_effective_settings(None)
    if effective is None:
        return False
    if isinstance(effective, Mapping):
        browser_node = effective.get("browser")
        if isinstance(browser_node, Mapping):
            hh_node = browser_node.get("humanHandoff")
            if isinstance(hh_node, Mapping):
                return hh_node.get("enabled") is True
        return False
    try:
        return resolve(effective, BROWSER_HUMAN_HANDOFF_KEY).value is True
    except Exception:
        return False


__all__ = ["BROWSER_HUMAN_HANDOFF_KEY", "WEB_BROWSER_KEYS", "is_browser_human_handoff_enabled"]
