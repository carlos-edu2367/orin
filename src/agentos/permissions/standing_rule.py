"""Single source of truth for whether a permission request may offer a standing rule (R-22)."""
from __future__ import annotations


def offers_standing_rule(
    *,
    requires_human: bool,
    protected_path: bool,
    production: bool,
    destructive: bool,
    interactive: bool,
    suggested_rule: str | None,
) -> bool:
    """Return True iff the user may be offered ``allow_conversation`` / ``allow_always``.

    Any of the 6 guards failing forces single-use approval (``allow_once`` / ``deny`` only).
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
    if not isinstance(suggested_rule, str) or not suggested_rule.strip():
        return False
    return True


__all__ = ["offers_standing_rule"]
