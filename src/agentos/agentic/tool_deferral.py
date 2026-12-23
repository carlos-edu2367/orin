from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from typing import Any

CODE_MODE_CORE_TOOLS: frozenset[str] = frozenset({
    "read_file", "view_file", "transcribe_pdf", "write_file", "edit_file", "notebook_edit", "send_file",
    "glob_files", "list_files", "search_files", "search_code", "project_map",
    "run_command", "powershell", "read_process_output", "stop_process", "verify_project",
    "enter_worktree", "exit_worktree", "preview_start", "preview_open", "preview_stop", "preview_logs",
    "enter_plan_mode", "exit_plan_mode",
    "todo_write", "task_create", "task_update", "task_get", "task_list", "task_claim",
    "ask_user", "browser_request_help", "browser_request_secret", "run_subagent", "check_subagent", "fetch_url", "web_search",
    "remember", "recall", "forget_memory", "recall_earlier_results",
    "search_skills", "list_skills", "read_skill_resource", "use_skill", "create_skill", "edit_skill", "propose_skill",
    "list_mcp_catalog", "list_mcp_servers", "configure_mcp", "test_mcp_server",
    "search_mcp_tools", "inspect_mcp_server", "call_mcp_tool",
    "list_mcp_resources", "read_mcp_resource", "read_mcp_resource_dir", "refresh_mcp_tools",
    "search_plugin", "inspect_plugin", "install_plugin", "list_plugins", "uninstall_plugin",
    "list_projects", "create_project_from_session", "move_session_to_project", "read_project_conversation", "search_conversations",
    "list_models",
    "generate_image", "generate_audio", "generate_video",
    "list_themes", "read_theme", "create_theme", "update_theme",
    "cron_create", "cron_delete", "cron_list", "schedule_wakeup", "monitor", "push_notification", "send_message",
})

ALWAYS_LOADED_CODE_TOOLS: frozenset[str] = frozenset({
    "read_file",
    "write_file",
    "edit_file",
    "glob_files",
    "search_files",
    "run_command",
    "todo_write",
    "run_subagent",
    "ask_user",
    "search_code",
    "project_map",
    "verify_project",
    "preview_start",
    "preview_stop",
    "search_mcp_tools",
    "remember",
    "recall",
    "use_skill",
    "search_skills",
})

# Orin PC Observer tools are published only on conversations linked to Orin PC (``orin_pc_linked=True``). Like the
# goal tools, they load upfront wherever they exist (``native_turn``, ``runtime``) without growing the static
# always-loaded set that every other conversation pays for.
ORIN_PC_TOOL_NAMES: frozenset[str] = frozenset({
    "orin_pc_screenshot",
    "orin_pc_context",
    "orin_pc_read_file",
    "orin_pc_list_dir",
    "orin_pc_terminal_output",
    "orin_pc_browser_page",
})

# ``GetGoal``/``UpdateGoal`` exist only on the lead's toolset while a /goal runs (``tools/orin/goal.py``). They are never
# deferred behind ToolSearch and sit outside the static phase tables: the runtime adds them to what it publishes.
GOAL_TOOL_NAMES: frozenset[str] = frozenset({"get_goal", "update_goal"})

# ``manage_session`` exists only on non-Code companion sessions (Chat/Friend/Pulse) and is the primary orchestration
# tool for Discord/Pulse turns; keep it eagerly loaded wherever it is present on the toolset so the model does not
# have to route every session control call through ``call_mcp_tool``.
FRIEND_EAGER_TOOL_NAMES: frozenset[str] = frozenset({"manage_session"})

# Core tools published eagerly on live voice calls (``is_voice_call_turn``). Everything else in the full Pulse
# toolset stays accessible on demand via ``search_mcp_tools`` / ``call_mcp_tool`` / ``ToolSearch``, avoiding ~10k
# tokens of unused code/PDF/plugin/browser schemas on every spoken utterance.
VOICE_CALL_CORE_TOOLS: frozenset[str] = frozenset({
    "manage_session",
    "web_search",
    "fetch_url",
    "remember",
    "recall",
    "search_conversations",
    "read_project_conversation",
    "list_projects",
    "run_subagent",
    "check_subagent",
    "cron_create",
    "cron_list",
    "search_mcp_tools",
    "call_mcp_tool",
    "search_skills",
    "use_skill",
    "read_file",
    "list_files",
    "run_command",
})

FOLLOW_UP_TOOLS: Mapping[str, tuple[str, ...]] = {
    "run_command": ("read_process_output", "stop_process", "preview_open"),
    "powershell": ("read_process_output", "stop_process", "preview_open"),
    "run_subagent": ("check_subagent", "send_message"),
    "enter_plan_mode": ("exit_plan_mode",),
    "preview_start": ("preview_logs", "preview_open"),
    "search_conversations": ("read_project_conversation",),
    "list_themes": ("read_theme", "create_theme", "update_theme"),
    "read_theme": ("update_theme",),
}

DEFERRED_TOOLS: frozenset[str] = CODE_MODE_CORE_TOOLS - ALWAYS_LOADED_CODE_TOOLS

TOOL_SEARCH_ENV = "ORIN_CODE_TOOL_SEARCH"
MAX_TOOLS_BY_PROVIDER_ENV = "ORIN_MAX_TOOLS_BY_PROVIDER"
_DISABLED_VALUES = frozenset({"off", "0", "false", "no"})

DEFAULT_PROVIDER_MAX_TOOLS: Mapping[str, int] = {
    "openai": 128,
    "groq": 128,
    "openrouter": 128,
    "lmstudio": 64,
    "ollama": 64,
    "anthropic": 256,
}
DEFAULT_OPENAI_COMPAT_MAX_TOOLS = 128


def tool_search_enabled(env: Mapping[str, str] = os.environ) -> bool:
    raw = str(env.get(TOOL_SEARCH_ENV, "") or "").strip().lower()
    return raw not in _DISABLED_VALUES


def _parse_provider_caps_env(raw: str | None) -> dict[str, int]:
    text = str(raw or "").strip()
    if not text:
        return {}
    out: dict[str, int] = {}
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, Mapping):
                for key, val in parsed.items():
                    try:
                        num = int(val)
                    except (TypeError, ValueError):
                        continue
                    if num > 0:
                        out[str(key).strip().lower()] = num
        except ValueError:
            return {}
        return out
    for part in text.split(","):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        try:
            num = int(v.strip())
        except ValueError:
            continue
        if k.strip() and num > 0:
            out[k.strip().lower()] = num
    return out


def resolve_provider_tool_cap(
    provider: str | None,
    *,
    settings: Any = None,
    env: Mapping[str, str] = os.environ,
) -> int:
    """Resolve the maximum number of tool schemas per request for ``provider``."""
    clean_provider = str(provider or "").strip().lower()
    env_caps = _parse_provider_caps_env(env.get(MAX_TOOLS_BY_PROVIDER_ENV))
    if clean_provider and clean_provider in env_caps:
        return env_caps[clean_provider]
    if "*" in env_caps:
        return env_caps["*"]
    if settings is not None:
        try:
            from agentos.settings.registry import resolve as resolve_setting

            resolved = resolve_setting(settings, "tools.maxPerRequestByProvider").value
            if isinstance(resolved, Mapping):
                lowered = {str(k).strip().lower(): v for k, v in resolved.items()}
                val = lowered.get(clean_provider) if clean_provider in lowered else lowered.get("*")
                if isinstance(val, (int, float)) and not isinstance(val, bool) and int(val) > 0:
                    return int(val)
        except Exception:
            pass
    if clean_provider in DEFAULT_PROVIDER_MAX_TOOLS:
        return DEFAULT_PROVIDER_MAX_TOOLS[clean_provider]
    return DEFAULT_OPENAI_COMPAT_MAX_TOOLS


def _schema_tool_name(schema: Mapping[str, Any]) -> str:
    fn = schema.get("function") if isinstance(schema.get("function"), Mapping) else None
    return str(schema.get("name") or (fn.get("name") if fn else "") or "").strip()


def select_tools_for_request(
    schemas: Sequence[Mapping[str, Any]],
    *,
    cap: int,
    core_tools: Sequence[str] | frozenset[str] = ALWAYS_LOADED_CODE_TOOLS,
    active_tools: Sequence[str] | frozenset[str] = (),
    recent_tools: Sequence[str] = (),
) -> tuple[list[dict[str, Any]], list[str]]:
    """Keep at most ``cap`` tool schemas, prioritizing core, active/discovered, and recently used tools.

    Returns ``(kept_schemas, pruned_tool_names)`` preserving relative order of kept schemas.
    """
    items = [dict(s) for s in schemas]
    limit = max(1, int(cap))
    if len(items) <= limit:
        return items, []

    core_set = {str(name).strip().lower() for name in core_tools if name}
    active_set = {str(name).strip().lower() for name in active_tools if name}
    recent_rank = {
        str(name).strip().lower(): idx
        for idx, name in enumerate(reversed(list(recent_tools)))
        if name
    }

    scored: list[tuple[int, int, int]] = []
    for idx, schema in enumerate(items):
        name = _schema_tool_name(schema).lower()
        if name in core_set:
            tier = 0
        elif name in active_set:
            tier = 1
        elif name in recent_rank:
            tier = 2
        else:
            tier = 3
        sub_rank = recent_rank.get(name, idx) if tier == 2 else idx
        scored.append((tier, sub_rank, idx))

    scored.sort(key=lambda item: (item[0], item[1], item[2]))
    chosen_indices = {idx for _tier, _sub, idx in scored[:limit]}
    kept: list[dict[str, Any]] = []
    pruned: list[str] = []
    for idx, schema in enumerate(items):
        if idx in chosen_indices:
            kept.append(schema)
        else:
            pruned.append(_schema_tool_name(schema))
    return kept, pruned
