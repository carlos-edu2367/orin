"""Hooks declared under the ``hooks`` key of the settings layers (Claude Code schema)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agentos.agentic.lifecycle import HookEvent
from agentos.settings import EffectiveSettings

HANDLER_TYPES = ("command", "http", "prompt", "agent", "callback")
AGENT_HOOK_AGENTS = ("explore", "verifier")
DEFAULT_TIMEOUTS = {"command": 60, "http": 30, "prompt": 30, "agent": 120, "callback": 60}
_CALLBACK_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
MAX_TIMEOUT = 600
MAX_HOOKS = 200
MAX_TEXT = 8_000
_PRECEDENCE = ("managed", "cli", "local", "project", "user")


@dataclass(frozen=True, slots=True)
class HookSpec:
    event: HookEvent
    matcher: str
    type: str
    source: str
    timeout: float
    command: str = ""
    url: str = ""
    headers: tuple[tuple[str, str], ...] = ()
    allowed_env_vars: tuple[str, ...] = ()
    prompt: str = ""
    model: str = ""
    agent: str = ""
    run_async: bool = False
    on_failure: str = "ignore"
    status_message: str = ""
    # W5: a plugin's hook runs confined to its folder, without a shell, with this environment added.
    plugin_root: str = ""
    plugin_env: tuple[tuple[str, str], ...] = ()
    # W6: an SDK host's hook (type "callback"), answered by the host behind `orin code`.
    callback_id: str = ""
    # R-20: opt-in raw tool_input for HTTP hooks (honored only for managed/user sources).
    raw_tool_input: bool = False

    def identity(self) -> tuple[Any, ...]:
        return (self.event, self.type, self.command, self.url, self.prompt, self.matcher, self.plugin_root, self.callback_id, self.agent)

    def label(self) -> str:
        if self.type == "command":
            return self.command[:120]
        if self.type == "http":
            return self.url[:120]
        return f"{self.type}: {self.prompt[:80]}"


@dataclass(frozen=True, slots=True)
class HookConfigError:
    source: str
    message: str


def _timeout(raw: Any, kind: str) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw <= 0:
        return float(DEFAULT_TIMEOUTS[kind])
    return float(min(MAX_TIMEOUT, raw))


def _entry(event: HookEvent, matcher: str, source: str, raw: Any) -> HookSpec | str:
    if not isinstance(raw, Mapping):
        return "hook entry must be an object"
    kind = str(raw.get("type") or "command")
    if kind not in HANDLER_TYPES:
        return f"unsupported hook type '{kind}'"
    common = {
        "event": event, "matcher": matcher, "type": kind, "source": source,
        "timeout": _timeout(raw.get("timeout"), kind),
        "on_failure": "block" if raw.get("onFailure") == "block" else "ignore",
        "status_message": str(raw.get("statusMessage") or "")[:200],
    }
    if kind == "callback":
        # Only `orin code` writes the cli layer: a callback anywhere else would wait for a host that is not there.
        if source != "cli":
            return "callback hooks come only from an SDK host through orin code"
        callback_id = raw.get("callback_id")
        if not isinstance(callback_id, str) or not _CALLBACK_ID.fullmatch(callback_id):
            return "callback hook needs a 'callback_id'"
        return HookSpec(**common, callback_id=callback_id)
    if kind == "command":
        command = raw.get("command")
        if not isinstance(command, str) or not command.strip() or len(command) > MAX_TEXT:
            return "command hook needs a non-empty 'command' (at most 8000 characters)"
        return HookSpec(**common, command=command.strip(), run_async=raw.get("async") is True)
    if kind == "http":
        url = raw.get("url")
        if not isinstance(url, str) or not re.match(r"^https?://", url.strip(), re.IGNORECASE) or len(url) > 2048:
            return "http hook needs an http(s) 'url'"
        headers = raw.get("headers") if isinstance(raw.get("headers"), Mapping) else {}
        pairs = tuple((str(key)[:200], str(value)[:4000]) for key, value in headers.items() if isinstance(value, (str, int, float)))
        allowed = tuple(str(item) for item in raw.get("allowedEnvVars") or () if isinstance(item, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", item))
        return HookSpec(
            **common,
            url=url.strip(),
            headers=pairs,
            allowed_env_vars=allowed,
            raw_tool_input=raw.get("rawToolInput") is True,
        )
    prompt = raw.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_TEXT:
        return f"{kind} hook needs a non-empty 'prompt'"
    model = raw.get("model") if isinstance(raw.get("model"), str) else ""
    if kind == "agent":
        raw_agent = raw.get("agent")
        if raw_agent is None or raw_agent == "":
            agent = ""
        elif isinstance(raw_agent, str):
            agent = raw_agent.strip().lower()
            if agent not in {"", *AGENT_HOOK_AGENTS}:
                return f"agent hook 'agent' must be 'explore' or 'verifier' (got '{raw_agent}')"
        else:
            return "agent hook 'agent' must be 'explore' or 'verifier'"
        return HookSpec(**common, prompt=prompt.strip(), model=model.strip()[:200], agent=agent)
    return HookSpec(**common, prompt=prompt.strip(), model=model.strip()[:200])


def managed_hooks_allowed(settings: EffectiveSettings) -> bool:
    """Whether a managed skill's or agent's hooks may run (W5): not when managed settings switch every hook off.
    A user or CLI switch never reaches managed hooks, as for the settings hooks."""
    return not any(layer.name == "managed" and layer.data.get("disableAllHooks") is True for layer in getattr(settings, "layers", ()))


def parse_hook_mapping(declared: Mapping[str, Any], source: str) -> tuple[tuple[HookSpec, ...], tuple[HookConfigError, ...]]:
    """One ``hooks`` object in the Claude Code schema: a settings layer's, or a skill's or agent's frontmatter (W5)."""
    specs: list[HookSpec] = []
    errors: list[HookConfigError] = []
    for event_name, groups in declared.items():
        try:
            event = HookEvent(str(event_name))
        except ValueError:
            errors.append(HookConfigError(source, f"unknown hook event '{event_name}'"))
            continue
        if not isinstance(groups, list):
            errors.append(HookConfigError(source, f"hooks.{event_name} must be a list"))
            continue
        for group in groups:
            if not isinstance(group, Mapping):
                errors.append(HookConfigError(source, f"hooks.{event_name} entries must be objects"))
                continue
            matcher = str(group.get("matcher") or "")
            if len(matcher) > 500:
                errors.append(HookConfigError(source, "matcher is longer than 500 characters"))
                continue
            if matcher and matcher != "*":
                try:
                    re.compile(matcher)
                except re.error:
                    errors.append(HookConfigError(source, f"invalid matcher '{matcher[:60]}'"))
                    continue
            entries = group.get("hooks")
            if not isinstance(entries, list):
                errors.append(HookConfigError(source, f"hooks.{event_name}[].hooks must be a list"))
                continue
            for raw in entries:
                parsed = _entry(event, matcher, source, raw)
                if isinstance(parsed, str):
                    errors.append(HookConfigError(source, parsed))
                else:
                    specs.append(parsed)
    return tuple(specs), tuple(errors)


def non_managed_hooks_allowed(settings: EffectiveSettings) -> bool:
    """Whether hooks that are not managed (plugins', skills', agents', W5) may run: not when managed settings switch
    every hook off or allow only managed hooks, nor when a user or CLI (or trusted repository) switch turns them off."""
    layers = list(getattr(settings, "layers", ()))
    if any(layer.name == "managed" and (layer.data.get("disableAllHooks") is True or layer.data.get("allowManagedHooksOnly") is True)
           for layer in layers):
        return False
    switchable = {"user", "cli"} | ({"project", "local"} if getattr(settings, "trusted", False) else set())
    return not any(layer.name in switchable and layer.data.get("disableAllHooks") is True for layer in layers)


def load_hook_specs(settings: EffectiveSettings) -> tuple[tuple[HookSpec, ...], tuple[HookConfigError, ...]]:
    layers = list(settings.layers)
    # W2-R3: "disableAllHooks" is decided per layer, never on the merged value. Only managed settings
    # can switch off managed hooks. A user or CLI switch switches off every non-managed layer; a
    # repository switch counts only once the workspace is trusted (the loader drops it before that).
    if any(layer.name == "managed" and layer.data.get("disableAllHooks") is True for layer in layers):
        return (), ()
    switchable = {"user", "cli"} | ({"project", "local"} if settings.trusted else set())
    non_managed_off = any(layer.name in switchable and layer.data.get("disableAllHooks") is True for layer in layers)
    managed_only = any(layer.name == "managed" and layer.data.get("allowManagedHooksOnly") is True for layer in layers)
    ordered = sorted(layers, key=lambda layer: _PRECEDENCE.index(layer.name) if layer.name in _PRECEDENCE else len(_PRECEDENCE))
    specs: list[HookSpec] = []
    errors: list[HookConfigError] = []
    for layer in ordered:
        if (managed_only or non_managed_off) and layer.name != "managed":
            continue
        if not settings.trusted and layer.name in {"project", "local"}:
            continue
        declared = layer.data.get("hooks")
        if declared is None:
            continue
        source = layer.name
        if not isinstance(declared, Mapping):
            errors.append(HookConfigError(source, "'hooks' must be an object"))
            continue
        found, problems = parse_hook_mapping(declared, source)
        specs.extend(found)
        errors.extend(problems)
    if len(specs) > MAX_HOOKS:
        errors.append(HookConfigError("settings", f"more than {MAX_HOOKS} hooks are declared; the rest are ignored"))
        specs = specs[:MAX_HOOKS]
    return tuple(specs), tuple(errors)
