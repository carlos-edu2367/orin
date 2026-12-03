"""Optional research role resolution for skills (Onda 2 / R-38).

A skill may declare ``@research/search`` or ``@research/fetch`` in its
``allowed-tools`` list instead of hard-coding a concrete tool or MCP name.
Resolving a role maps it to an already-available tool in the turn and **grants
nothing**: if no matching tool is available, resolution returns ``None``, and
resolving a role never bypasses permission checks.
"""
from __future__ import annotations

from typing import Iterable

RESEARCH_ROLE_PREFIX = "@research"
RESEARCH_ROLES: tuple[str, ...] = ("search", "fetch")

_NATIVE_BY_ROLE: dict[str, tuple[str, ...]] = {
    "search": ("web_search", "WebSearch"),
    "fetch": ("fetch_url", "WebFetch"),
}

_MCP_KEYWORDS_BY_ROLE: dict[str, tuple[str, ...]] = {
    "search": ("web_search", "search", "brave", "tavily", "perplexity", "exa", "searx"),
    "fetch": ("fetch_url", "fetch", "scrape", "crawl"),
}


def is_research_role(value: str) -> bool:
    clean = str(value or "").strip().lower()
    return clean.startswith(f"{RESEARCH_ROLE_PREFIX}/")


def resolve_research_role(role_ref: str, available_tools: Iterable[str]) -> str | None:
    """Resolve ``@research/search`` or ``@research/fetch`` against ``available_tools``.

    Prefers the native tool (``web_search`` / ``fetch_url``) when present, then
    falls back to a deterministically chosen installed MCP tool for that role.
    Returns ``None`` when the role is unknown or no matching tool is available.
    """
    clean = str(role_ref or "").strip().lower()
    prefix = f"{RESEARCH_ROLE_PREFIX}/"
    if not clean.startswith(prefix):
        return None
    role = clean[len(prefix):]
    if role not in RESEARCH_ROLES:
        return None

    available_list = [str(name).strip() for name in available_tools if str(name or "").strip()]
    available_by_lower = {name.lower(): name for name in available_list}

    for candidate in _NATIVE_BY_ROLE[role]:
        if candidate.lower() in available_by_lower:
            # Always normalize native canonical names to snake_case when matched via alias.
            if role == "search":
                return "web_search"
            if role == "fetch":
                return "fetch_url"

    keywords = _MCP_KEYWORDS_BY_ROLE[role]
    mcp_candidates = sorted(name for name in available_list if name.lower().startswith("mcp__"))
    for name in mcp_candidates:
        # Match against the tool segment (after mcp__<server>__) first, then full name.
        parts = name.lower().split("__", 2)
        tool_part = parts[2] if len(parts) == 3 else name.lower()
        if any(keyword in tool_part for keyword in keywords):
            return name
    for name in mcp_candidates:
        lowered = name.lower()
        if any(keyword in lowered for keyword in keywords):
            return name
    return None


def resolve_skill_allowed_tools(
    allowed_tools: Iterable[str],
    available_tools: Iterable[str],
) -> tuple[tuple[str, ...], dict[str, str]]:
    """Split concrete ``allowed-tools`` entries from ``@research/*`` role declarations.

    Returns ``(concrete_entries, resolved_roles)`` where:
    - ``concrete_entries`` contains only non-role entries unchanged (so a role
      declaration never produces a permission allow-rule grant on its own);
    - ``resolved_roles`` maps each declared ``@research/*`` ref that resolved to
      a currently available tool name.
    """
    available = tuple(available_tools)
    concrete: list[str] = []
    resolved_roles: dict[str, str] = {}
    for entry in allowed_tools:
        text = str(entry or "").strip()
        if not text:
            continue
        if is_research_role(text):
            resolved = resolve_research_role(text, available)
            if resolved is not None:
                resolved_roles[text.lower()] = resolved
            continue
        concrete.append(text)
    return tuple(concrete), resolved_roles


__all__ = [
    "RESEARCH_ROLES",
    "RESEARCH_ROLE_PREFIX",
    "is_research_role",
    "resolve_research_role",
    "resolve_skill_allowed_tools",
]
