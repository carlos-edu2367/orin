"""Single source of truth for whether a permission request may offer a standing rule (R-22)."""
from __future__ import annotations

from agentos.permissions.rules import EDIT_FAMILY, SHELL_TOOLS, parse_rule


def offers_standing_rule(
    *,
    requires_human: bool,
    protected_path: bool,
    production: bool,
    destructive: bool,
    interactive: bool,
    suggested_rule: str | None,
    shell_is_simple: bool = True,
) -> bool:
    """Return True iff the user may be offered ``allow_conversation`` / ``allow_always``.

    Any guard failing (including complex/compound/redirected shell commands or
    unscoped ``Bash``/``PowerShell``/``Edit`` rules) forces single-use approval
    (``allow_once`` / ``deny`` only).
    """
    if requires_human:
        return False
    if protected_path:
        return False
    if production:
        return False
    if destructive:
        return False
    if not interactive:
        return False
    if not shell_is_simple:
        return False
    if not isinstance(suggested_rule, str) or not suggested_rule.strip():
        return False
    parsed = parse_rule(suggested_rule, kind="allow", source="standing_rule")
    if parsed is None or parsed.tool == "*":
        return False
    if parsed.tool in SHELL_TOOLS and parsed.specifier is None:
        return False
    if parsed.tool in EDIT_FAMILY and parsed.specifier is None:
        return False
    return True


__all__ = ["offers_standing_rule"]
