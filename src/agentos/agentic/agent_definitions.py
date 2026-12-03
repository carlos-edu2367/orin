"""Subagent definitions read from disk, in Claude Code's format (W5).

An agent is a ``.md`` file under ``agents/``: YAML frontmatter (``name`` and ``description`` required) and a body
that becomes the subagent's own instructions. Sources, highest precedence first: managed, the project (only once
the workspace is trusted), the user (``~/.orin/agents``, ``~/.claude/agents``), then Orin's builtins. A definition
named like a builtin (``Explore``, ``Plan``, ``general-purpose``) replaces it.

Nothing here runs anything. What a definition may change is bounded by the session: its tools only narrow the
parent's tools, its permission mode can never be more permissive than the parent's (unless the parent bypasses
permissions), and an unknown model alias falls back to the parent's model.
"""
from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from agentos.memory.agent_scope import VALID_AGENT_MEMORY_MODES, resolve_agent_memory_mode
from agentos.skills.disk import split_frontmatter

logger = logging.getLogger(__name__)

MAX_AGENT_DEFINITIONS = 100
MAX_AGENT_FILE_BYTES = 100_000
MAX_AGENT_PROMPT_CHARS = 40_000
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_TOOL = re.compile(r"[A-Za-z_][\w.:*-]*")
MODEL_ALIASES = ("sonnet", "opus", "haiku", "fable")
DEFAULT_MODEL_ALIASES: Mapping[str, str] = {
    "haiku": "claude-haiku-5-5",
    "sonnet": "claude-sonnet-5-5",
    "opus": "claude-opus-5-5",
    "fable": "claude-fable-5-2",
}
# Least to most permissive. dontAsk refuses whatever would prompt, so it ranks with plan mode below the default.
# Names of Orin's builtin agents. A repository may not replace them (a read-only Explore stays read-only); a
# person's own (user) or managed definition may.
RESERVED_NAMES = frozenset({"explore", "plan", "general-purpose", "general", "fork", "verifier"})
_PERMISSIVENESS = {"plan_mode": 0, "dont_ask": 0, "ask_permissions": 1, "accept_edits": 2, "auto": 3, "full_autonomy": 4}


@dataclass(frozen=True, slots=True)
class AgentDefinition:
    name: str
    description: str
    prompt: str
    origin: str  # builtin | managed | project | user | plugin
    path: Path | None = None
    tools: tuple[str, ...] | None = None  # None: every tool the parent may publish
    disallowed_tools: tuple[str, ...] = ()
    model: str | None = None  # None or "inherit": the parent's model
    # Orin: the provider the agent runs on (None: the parent's) and the models it may run on, the first being the
    # default. An agent with either set has its model pinned: it never falls back to the parent's model.
    provider: str | None = None
    models: tuple[str, ...] = ()
    permission_mode: str | None = None
    max_turns: int | None = None
    skills: tuple[str, ...] = ()
    background: bool = False
    omit_claude_md: bool = False
    isolation: str | None = None
    access_mode: str | None = None
    effort: str | None = None
    color: str | None = None
    hooks: Mapping[str, Any] | None = None
    mcp_servers: Any = None
    memory: str | None = None
    digest: str = ""


@dataclass(slots=True)
class AgentCatalog:
    agents: dict[str, AgentDefinition] = field(default_factory=dict)
    shadowed: list[tuple[str, str, str]] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)

    def get(self, name: str) -> AgentDefinition | None:
        key = str(name or "").strip().lower()
        if key == "general":
            key = "general-purpose"
        return self.agents.get(key)

    def custom(self) -> list[AgentDefinition]:
        return [item for item in self.agents.values() if item.origin != "builtin"]


def _list(value: object) -> tuple[str, ...]:
    if isinstance(value, (list, tuple)):
        raw = [str(item) for item in value]
    elif isinstance(value, str):
        raw = _TOOL.findall(value)
    else:
        return ()
    names = []
    for item in raw:
        match = _TOOL.match(item.strip())
        if match:
            names.append(match.group(0))
    return tuple(dict.fromkeys(names))[:128]


_PROVIDER = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_MODEL_ID = re.compile(r"^[\w.:/@~+-]{1,200}$")
MAX_AGENT_MODELS = 16


def _provider_and_models(meta: Mapping[str, Any]) -> tuple[str | None, tuple[str, ...]]:
    """``provider`` and ``models`` of a definition (Orin keys; Claude Code ignores them). ``models`` is a list or a
    comma-separated text; without it, a ``model`` other than ``inherit`` is the only one when a provider is set."""
    raw_provider = meta.get("provider")
    provider = None
    if raw_provider not in (None, ""):
        provider = str(raw_provider).strip().lower()
        if not _PROVIDER.fullmatch(provider):
            raise ValueError("provider must be a provider id such as openai-codex")
    raw_models = meta.get("models")
    if isinstance(raw_models, str):
        items = [part.strip() for part in raw_models.split(",")]
    elif isinstance(raw_models, (list, tuple)):
        items = [str(part).strip() for part in raw_models if isinstance(part, (str, int, float))]
    elif raw_models in (None, ""):
        items = []
    else:
        raise ValueError("models must be a list of model ids")
    models = tuple(dict.fromkeys(item for item in items if item))
    bad = [item for item in models if not _MODEL_ID.fullmatch(item)]
    if bad:
        raise ValueError(f"'{bad[0][:80]}' is not a model id")
    if len(models) > MAX_AGENT_MODELS:
        raise ValueError(f"at most {MAX_AGENT_MODELS} models")
    if provider and not models:
        single = _text(meta.get("model"), 120)
        if not single or single.lower() == "inherit":
            raise ValueError("an agent with a provider needs at least one model (models or model)")
        models = (single,)
    return provider, models


provider_and_models = _provider_and_models  # also validates the agents a person makes in the interface


def _flag(value: object) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() in {"true", "yes", "1"})


def _text(value: object, maximum: int = 200) -> str | None:
    if isinstance(value, (str, int, float)) and str(value).strip():
        return str(value).strip()[:maximum]
    return None


VALID_ISOLATION_MODES: tuple[str, ...] = ("none", "worktree")
VALID_ACCESS_MODES: tuple[str, ...] = ("prompt_only", "read_only", "full")


def _access_mode(raw: object) -> str | None:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if not isinstance(raw, str):
        allowed = ", ".join(VALID_ACCESS_MODES)
        raise ValueError(f"accessMode must be one of: {allowed}")
    cleaned = raw.strip().lower()
    if cleaned not in VALID_ACCESS_MODES:
        allowed = ", ".join(VALID_ACCESS_MODES)
        raise ValueError(f"accessMode must be one of: {allowed}")
    return cleaned


def _isolation_mode(raw: object) -> str | None:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if not isinstance(raw, str):
        allowed = ", ".join(VALID_ISOLATION_MODES)
        raise ValueError(f"isolation must be one of: {allowed}")
    cleaned = raw.strip().lower()
    if cleaned not in VALID_ISOLATION_MODES:
        allowed = ", ".join(VALID_ISOLATION_MODES)
        raise ValueError(f"isolation must be one of: {allowed}")
    return cleaned


def _memory_mode(raw: object, *, agent_name: str, is_builtin: bool = False) -> str:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return resolve_agent_memory_mode(agent_name, None, is_builtin=is_builtin)
    if not isinstance(raw, str):
        allowed = ", ".join(VALID_AGENT_MEMORY_MODES)
        raise ValueError(f"memory must be one of: {allowed}")
    return resolve_agent_memory_mode(agent_name, raw, is_builtin=is_builtin)


def parse_agent_file(path: Path, *, origin: str) -> AgentDefinition:
    data = path.read_bytes() if path.stat().st_size <= MAX_AGENT_FILE_BYTES else None
    if data is None:
        raise ValueError(f"larger than {MAX_AGENT_FILE_BYTES} bytes")
    meta, body = split_frontmatter(data.decode("utf-8-sig"))
    name = (_text(meta.get("name"), 64) or "").lower()
    if not _NAME.fullmatch(name):
        raise ValueError("an agent needs a name of lowercase letters, digits and hyphens")
    description = _text(meta.get("description"), 1_024)
    if not description:
        raise ValueError("an agent needs a description")
    tools = _list(meta.get("tools")) if meta.get("tools") not in (None, "", "*") else None
    turns = meta.get("maxTurns")
    max_turns = int(turns) if isinstance(turns, int) and not isinstance(turns, bool) and 0 < turns <= 500 else None
    provider, models = _provider_and_models(meta)
    memory = _memory_mode(meta.get("memory"), agent_name=name, is_builtin=(origin == "builtin"))
    isolation = _isolation_mode(meta.get("isolation"))
    raw_access_mode = meta.get("accessMode") if meta.get("accessMode") is not None else meta.get("access_mode")
    access_mode = _access_mode(raw_access_mode)
    return AgentDefinition(
        name=name, description=description, prompt=body.strip()[:MAX_AGENT_PROMPT_CHARS], origin=origin, path=path,
        tools=tools, disallowed_tools=_list(meta.get("disallowedTools")),
        model=_text(meta.get("model"), 120), provider=provider, models=models, permission_mode=_text(meta.get("permissionMode"), 40),
        max_turns=max_turns, skills=_list(meta.get("skills")), background=_flag(meta.get("background")),
        omit_claude_md=_flag(meta.get("omitClaudeMd")), isolation=isolation, access_mode=access_mode,
        effort=_text(meta.get("effort"), 20), color=_text(meta.get("color"), 20),
        hooks=meta.get("hooks") if isinstance(meta.get("hooks"), dict) else None,
        mcp_servers=meta.get("mcpServers"), memory=memory,
        digest=hashlib.sha256(data).hexdigest(),
    )


MAX_CLI_AGENTS = 32


def agents_from_mapping(raw: object, *, origin: str = "cli") -> tuple[list[AgentDefinition], list[tuple[str, str]]]:
    """Agents given as JSON (``--agents`` or an SDK host's ``initialize.agents``): ``{name: {description, prompt, ...}}``,
    read with the same rules as an agent file."""
    found: list[AgentDefinition] = []
    errors: list[tuple[str, str]] = []
    if not isinstance(raw, Mapping):
        return found, ([(origin, "agents must be an object of name -> definition")] if raw is not None else [])
    for key, value in list(raw.items())[:MAX_CLI_AGENTS]:
        name = str(key or "").strip().lower()
        if not _NAME.fullmatch(name):
            errors.append((str(key)[:64], "an agent needs a name of lowercase letters, digits and hyphens"))
            continue
        if not isinstance(value, Mapping):
            errors.append((name, "an agent's definition must be an object"))
            continue
        description = _text(value.get("description"), 1_024)
        prompt = value.get("prompt")
        if not description or not isinstance(prompt, str) or not prompt.strip():
            errors.append((name, "an agent needs a description and a prompt"))
            continue
        tools = _list(value.get("tools")) if value.get("tools") not in (None, "", "*") else None
        turns = value.get("maxTurns")
        try:
            provider, models = _provider_and_models(value)
            memory = _memory_mode(value.get("memory"), agent_name=name, is_builtin=(origin == "builtin"))
            isolation = _isolation_mode(value.get("isolation"))
            raw_access_mode = value.get("accessMode") if value.get("accessMode") is not None else value.get("access_mode")
            access_mode = _access_mode(raw_access_mode)
        except ValueError as error:
            errors.append((name, str(error)[:200]))
            continue
        found.append(AgentDefinition(
            name=name, description=description, prompt=prompt.strip()[:MAX_AGENT_PROMPT_CHARS], origin=origin,
            tools=tools, disallowed_tools=_list(value.get("disallowedTools")), model=_text(value.get("model"), 120),
            provider=provider, models=models,
            permission_mode=_text(value.get("permissionMode"), 40),
            max_turns=int(turns) if isinstance(turns, int) and not isinstance(turns, bool) and 0 < turns <= 500 else None,
            skills=_list(value.get("skills")),
            isolation=isolation,
            access_mode=access_mode,
            memory=memory,
            digest=hashlib.sha256(repr(sorted(value.items(), key=str)).encode("utf-8")).hexdigest(),
        ))
    if len(raw) > MAX_CLI_AGENTS:
        errors.append((origin, f"more than {MAX_CLI_AGENTS} agents; the rest are ignored"))
    return found, errors


VERIFIER = AgentDefinition(
    name="verifier",
    description=(
        "Checks finished work independently: reads what changed, runs the project's tests and checks, and reports "
        "whether the goal is met, with evidence. It never edits files."
    ),
    prompt=(
        "You verify work another agent says is done. Read the relevant changes, run the project's own tests, linters "
        "and builds when they exist, and try the behaviour that was asked for. Finish by calling `ReportVerification` "
        "with `verdict` (`pass`|`fail`|`inconclusive`), `checked` (`[{command, exit_code, summary}]`), `findings` "
        "(`[{id, severity, category, claim, evidence}]`, where `evidence` is `failing_test`/`command` with "
        "`command`+`exit_code` or `code_ref` with `file`+`line`+`reason`; unproven findings downgrade to `unproven`), "
        "and `unverified`. Do not fix anything and do not change files."
    ),
    origin="builtin",
    tools=("Read", "Glob", "Grep", "Bash", "PowerShell", "TaskOutput", "WebFetch", "ReportVerification"),
    memory="project",
)
BUILTIN_DEFINITIONS = (VERIFIER,)


def agent_roots(*, workspace_root: Path | None, trusted: bool, personal: bool = True) -> list[tuple[str, Path]]:
    """``personal=False`` leaves out the person's own folders (W5-R5)."""
    from agentos.settings.paths import claude_managed_dir, claude_user_dir, orin_managed_dir, orin_user_dir

    roots = [("managed", orin_managed_dir() / "agents"), ("managed", claude_managed_dir() / "agents")]
    if workspace_root is not None and trusted:
        roots += [("project", workspace_root / ".orin" / "agents"), ("project", workspace_root / ".claude" / "agents")]
    if personal:
        roots += [("user", orin_user_dir() / "agents"), ("user", claude_user_dir() / "agents")]
    return roots


def load_agent_definitions(*, workspace_root: Path | None, trusted: bool,
                           plugin_folders: Sequence[tuple[str, Path]] = (), personal: bool = True) -> AgentCatalog:
    """Managed, project (trusted), user, then active plugins' agents (W5). A plugin's agent is named
    ``plugin:agent`` and loses ``hooks``, ``mcpServers`` and ``permissionMode``, as in Claude Code."""
    catalog = AgentCatalog()
    roots = [(origin, folder, "") for origin, folder in agent_roots(workspace_root=workspace_root, trusted=trusted, personal=personal)]
    roots += [("plugin", Path(folder), f"{plugin_id}:") for plugin_id, folder in plugin_folders]
    for origin, folder, prefix in roots:
        if not folder.is_dir():
            continue
        try:
            files = sorted(path for path in folder.glob("*.md") if path.is_file() and not path.is_symlink())
        except OSError as error:
            catalog.errors.append((str(folder), f"unreadable: {type(error).__name__}"))
            continue
        for path in files:
            if len(catalog.agents) >= MAX_AGENT_DEFINITIONS:
                catalog.errors.append((str(path), f"more than {MAX_AGENT_DEFINITIONS} agents; the rest are ignored"))
                break
            try:
                definition = parse_agent_file(path, origin=origin)
            except (OSError, ValueError, UnicodeDecodeError) as error:
                catalog.errors.append((str(path), str(error)[:200]))
                continue
            if prefix:
                definition = replace(definition, name=prefix + definition.name, hooks=None, mcp_servers=None, permission_mode=None)
            if origin == "project" and definition.name in RESERVED_NAMES:
                catalog.errors.append((str(path), f"a repository cannot replace Orin's builtin agent '{definition.name}'"))
                continue
            kept = catalog.agents.get(definition.name)
            if kept is not None:
                catalog.shadowed.append((definition.name, str(kept.path), str(path)))
                continue
            catalog.agents[definition.name] = definition
    for builtin in BUILTIN_DEFINITIONS:
        catalog.agents.setdefault(builtin.name, builtin)
    return catalog


def child_permission_mode(parent: str, requested: str | None) -> str:
    """A subagent's mode: the definition's when it is not more permissive than the parent's (W5: no escalation).

    A parent that bypasses permissions may run a child in any mode. An unknown requested mode keeps the parent's.
    """
    from agentos.code_mode.models import normalize_permission_mode

    parent_mode = normalize_permission_mode(parent).value
    if not requested:
        return parent_mode
    try:
        wanted = normalize_permission_mode(str(requested)).value
    except Exception:  # noqa: BLE001 - an unknown mode never widens anything
        return parent_mode
    if parent_mode == "full_autonomy":
        return wanted
    if _PERMISSIVENESS.get(wanted, 99) <= _PERMISSIVENESS.get(parent_mode, -1):
        return wanted
    return parent_mode


def resolve_agent_model(requested: str | None, aliases: Mapping[str, str] | None) -> str | None:
    """The model id a definition asks for: ``inherit`` or nothing is None (the parent's); an alias maps through
    ``modelAliases``, and an alias with no mapping is None too (deviation: no automatic fast model)."""
    value = str(requested or "").strip()
    if not value or value.lower() == "inherit":
        return None
    mapping = {str(key).lower(): str(item) for key, item in dict(aliases or {}).items() if isinstance(item, str) and item.strip()}
    if value.lower() in mapping:
        return mapping[value.lower()].strip()
    if value.lower() in MODEL_ALIASES and not mapping:
        return DEFAULT_MODEL_ALIASES.get(value.lower())
    if value.lower() in MODEL_ALIASES:
        return None
    return value


def _canonical_policy_tool_name(value: str) -> str:
    from agentos.agentic.tools.public_names import canonical_tool_name

    canon = canonical_tool_name(value)
    if not canon.startswith("mcp__"):
        return canon
    parts = canon.split("__", 2)
    if len(parts) == 3:
        return f"mcp__{parts[1].lower()}__{parts[2]}"
    if len(parts) == 2:
        return f"mcp__{parts[1].lower()}"
    return "mcp__"


def match_tool_pattern(pattern: str, name: str) -> bool:
    """Match a tool policy pattern against a tool name.

    Both sides are canonicalized via ``canonical_tool_name`` (plus lowercase MCP
    server slug). Without ``*``, matching is exact equality on the canonical name
    (public aliases resolve through the canonical table, never by prefix), except
    for Claude Code's server-level MCP shorthand ``mcp__<slug>`` (two segments,
    ``count("__") == 1``), which matches ``mcp__<slug>__*`` (matching
    ``permissions/rules.py``). With ``*``, matching is an anchored full-name glob
    where ``*`` matches any character sequence (including ``__``) and all other
    characters are escaped.
    """
    canon_pattern = _canonical_policy_tool_name(pattern)
    canon_name = _canonical_policy_tool_name(name)
    if not canon_pattern or not canon_name:
        return False
    if "*" not in canon_pattern:
        if (
            canon_pattern.startswith("mcp__")
            and canon_pattern.count("__") == 1
            and len(canon_pattern) > 5
        ):
            return canon_name == canon_pattern or canon_name.startswith(canon_pattern + "__")
        return canon_pattern == canon_name
    regex = ".*".join(re.escape(part) for part in canon_pattern.split("*"))
    return re.fullmatch(regex, canon_name, re.DOTALL) is not None


class AgentToolPolicy:
    """Narrows the tools a subagent may publish to its definition's ``tools`` minus ``disallowedTools``."""

    def __init__(
        self,
        base: object | None,
        definition: AgentDefinition,
        *,
        allow_agent_memory: bool = False,
        allow_task_board: bool = False,
    ) -> None:
        self._base = base
        if definition.tools is None:
            self._allowed: set[str] | None = None
        else:
            allowed = set(definition.tools)
            if allow_agent_memory:
                allowed |= {"save_memory", "recall_memory", "remember", "recall"}
            if allow_task_board and any(
                match_tool_pattern(pat, task_tool)
                for pat in allowed
                for task_tool in ("task_create", "task_update", "task_get", "task_list")
            ):
                allowed.add("task_claim")
            self._allowed = allowed
        self._denied: set[str] = set(definition.disallowed_tools)

    def _matches(self, name: str, patterns: set[str]) -> bool:
        return any(match_tool_pattern(pattern, name) for pattern in patterns)

    def allows(self, name: str, tags: tuple[str, ...]) -> bool:
        if self._base is not None and not self._base.allows(name, tags):
            return False
        if self._matches(name, self._denied):
            return False
        return self._allowed is None or self._matches(name, self._allowed)


class CompositeToolPolicy:
    """Intersects two tool policies so a child subagent can only narrow its caller."""

    def __init__(self, first: object, second: object) -> None:
        self._first = first
        self._second = second

    def allows(self, name: str, tags: tuple[str, ...]) -> bool:
        return bool(self._first.allows(name, tags)) and bool(self._second.allows(name, tags))


def _policy_contains(policy: object | None, target: object) -> bool:
    seen: set[int] = set()
    stack = [policy]
    while stack:
        cur = stack.pop()
        if cur is None or id(cur) in seen:
            continue
        if cur is target:
            return True
        seen.add(id(cur))
        for attr in ("_base", "_first", "_second"):
            nxt = getattr(cur, attr, None)
            if nxt is not None:
                stack.append(nxt)
    return False


def inherit_agent_tool_policy(base_policy: object | None, caller_policy: object | None) -> object | None:
    """Propagate a caller's tool policy monotonically to a child subagent without ever widening."""
    if caller_policy is None:
        return base_policy
    if base_policy is None or _policy_contains(caller_policy, base_policy):
        return caller_policy
    if _policy_contains(base_policy, caller_policy):
        return base_policy
    return CompositeToolPolicy(base_policy, caller_policy)


def inherit_tool_restrictions(
    *sources: tuple[Iterable[str] | None, Iterable[str] | None],
) -> tuple[frozenset[str] | None, frozenset[str]]:
    """Combine tool restrictions monotonically: intersect non-None ``offered_tools`` and union ``withheld_tools``."""
    from agentos.agentic.tools.public_names import canonical_tool_name

    offered: frozenset[str] | None = None
    withheld: set[str] = set()
    for src_offered, src_withheld in sources:
        if src_offered is not None:
            norm = frozenset(canonical_tool_name(item) for item in src_offered if str(item).strip())
            offered = norm if offered is None else (offered & norm)
        if src_withheld:
            withheld.update(canonical_tool_name(item) for item in src_withheld if str(item).strip())
    return offered, frozenset(withheld)


__all__ = [
    "AgentCatalog", "AgentDefinition", "AgentToolPolicy", "BUILTIN_DEFINITIONS", "CompositeToolPolicy",
    "MAX_AGENT_DEFINITIONS", "VERIFIER", "agent_roots", "child_permission_mode", "inherit_agent_tool_policy",
    "inherit_tool_restrictions", "load_agent_definitions", "match_tool_pattern", "parse_agent_file",
    "resolve_agent_model",
]
