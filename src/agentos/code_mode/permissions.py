"""Granular tool permission broker and workspace rule matcher for Orin Code mode."""
from __future__ import annotations

import difflib
import hashlib
import os
from datetime import UTC, datetime
import json
from pathlib import Path, PurePosixPath
import re
import time
from collections.abc import Collection
from typing import Any, Callable, Literal, Mapping
from uuid import uuid4

# agentos.permissions.* imports agentos.code_mode.models, so the engine/rules
# imports stay inside the functions that use them (import cycle through code_mode/__init__).
from agentos.agentic.call_context import current_invocation_id
from agentos.settings import load_effective_settings
from agentos.settings.paths import SettingsPaths, orin_user_dir
from agentos.settings.writer import add_permission_rule

from .models import CodeAutonomy, CodePermissionMode, normalize_permission_mode

PermissionEvaluation = Literal["allow", "ask", "deny"]
PermissionReplyDecision = Literal["allow_once", "allow_conversation", "allow_always", "deny"]

RESOLVED_REQUEST_TTL_SECONDS: float = 300.0


class PermissionRequestScopeError(LookupError):
    """Raised when a permission request belongs to another conversation or turn (R-21)."""


class PermissionDecisionNotAllowedError(ValueError):
    """Raised when a standing decision is submitted for a single-use-only permission request (R-22)."""

READ_ONLY_TOOLS: frozenset[str] = frozenset({
    "read_file",
    "recall_earlier_results",
    "view_file",
    "transcribe_pdf",
    "list_files",
    "search_files",
    "search_code",
    "glob_files",
    "grep_files",
    "git_status",
    "git_diff",
    "git_log",
    "todo_write",
    "ask_user",
    "enter_plan_mode",
    "exit_plan_mode",
    "write_contract",
    "report_verification",
    "resolve_findings",
    "use_skill",
    "search_skills",
    "recall_memory",
})

FILE_EDIT_TOOLS: frozenset[str] = frozenset({
    "write_file",
    "edit_file",
})

EXECUTION_TOOLS: frozenset[str] = frozenset({
    "run_command",
    "powershell",
    "verify_project",
    "git_commit",
})

_TOOL_NAME_ALIASES: dict[str, str] = {
    "bash": "run_command",
    "shell": "run_command",
    "run_command": "run_command",
    "edit": "edit_file",
    "edit_file": "edit_file",
    "write": "write_file",
    "write_file": "write_file",
    "read": "read_file",
    "read_file": "read_file",
    "glob": "glob_files",
    "glob_files": "glob_files",
    "grep": "search_files",
    "grep_files": "search_files",
}

_RULE_PATTERN = re.compile(r"^\s*([A-Za-z0-9_.-]+)(?:\((.*)\))?\s*$")
_COMPOUND_CMD_PREFIXES: frozenset[str] = frozenset({
    "git",
    "npm",
    "pnpm",
    "yarn",
    "npx",
    "bun",
    "cargo",
    "poetry",
    "uv",
    "pip",
    "python",
    "python3",
    "pytest",
    "go",
    "docker",
})


def _canonical_tool_name(name: str) -> str:
    cleaned = name.strip()
    return _TOOL_NAME_ALIASES.get(cleaned.lower(), cleaned)


def parse_permission_rule(rule: str) -> tuple[str, str | None] | None:
    """Parse ``ToolName`` or ``ToolName(specifier)`` into ``(canonical_tool_name, specifier)``."""
    if not isinstance(rule, str) or not rule.strip():
        return None
    match = _RULE_PATTERN.match(rule.strip())
    if match is None:
        return None
    raw_tool, raw_spec = match.group(1), match.group(2)
    tool_name = _canonical_tool_name(raw_tool)
    if raw_spec is None:
        return tool_name, None
    spec = raw_spec.strip()
    if not spec or spec == "*":
        return tool_name, None
    return tool_name, spec


def _normalize_rel_path(raw_path: str, workspace: Path | None = None) -> str:
    cleaned = str(raw_path or "").strip().replace("\\", "/")
    if not cleaned:
        return ""
    if workspace is not None:
        try:
            candidate = Path(cleaned)
            if candidate.is_absolute():
                resolved = candidate.resolve()
                root_resolved = workspace.resolve()
                cleaned = resolved.relative_to(root_resolved).as_posix()
        except Exception:
            pass
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.strip("/")


def is_plan_file_path(raw_path: str, workspace: Path | None = None) -> bool:
    """Return True only when ``raw_path`` points inside ``.orin/plans/``."""
    rel = _normalize_rel_path(raw_path, workspace)
    if not rel:
        return False
    parts = PurePosixPath(rel).parts
    if ".." in parts:
        return False
    return rel.startswith(".orin/plans/") and len(parts) >= 3


def _canonical_internal(name: str) -> str:
    from agentos.agentic.tools.public_names import internal_name

    cleaned = str(name or "").strip()
    return _TOOL_NAME_ALIASES.get(cleaned.lower()) or internal_name(cleaned)


def suggest_permission_rule(tool_name: str, arguments: Mapping[str, Any] | None = None, *, workspace: Path | None = None) -> str:
    """Reusable rule in Claude Code syntax for ``allow_always``."""
    from agentos.permissions.rules import MatchContext, suggest_rule
    from agentos.permissions.shell import default_shell

    root = Path(workspace) if workspace is not None else Path.cwd()
    internal = _canonical_internal(tool_name)
    return suggest_rule(internal, dict(arguments or {}), MatchContext(root, Path.home(), default_shell()))


def _compute_preview_structured_patch(
    workspace_root: Path,
    tool_name: str,
    arguments: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Pre-compute unified diff hunks in memory without touching disk."""
    if tool_name not in {"write_file", "edit_file"}:
        return None
    args = dict(arguments or {})
    rel_path = _normalize_rel_path(str(args.get("path") or ""), workspace_root)
    if not rel_path:
        return None
    target = (workspace_root / rel_path).resolve()
    try:
        target.relative_to(workspace_root.resolve())
    except ValueError:
        return None
    before_text = ""
    if target.exists() and target.is_file():
        try:
            before_text = target.read_text(encoding="utf-8", errors="replace")
        except Exception:
            before_text = ""
    if tool_name == "write_file":
        after_text = str(args.get("content") or "")
    else:
        old_text = str(args.get("old_text") or "")
        new_text = str(args.get("new_text") or "")
        replace_all = bool(args.get("replace_all", False))
        if old_text and old_text in before_text:
            after_text = before_text.replace(old_text, new_text) if replace_all else before_text.replace(old_text, new_text, 1)
        else:
            after_text = new_text

    before_lines = before_text.splitlines()
    after_lines = after_text.splitlines()
    diff_lines = list(
        difflib.unified_diff(
            before_lines,
            after_lines,
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
            lineterm="",
            n=3,
        )
    )
    hunks: list[dict[str, object]] = []
    added = 0
    removed = 0
    hunk_header_re = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
    current_hunk: dict[str, object] | None = None
    for line in diff_lines:
        if line.startswith("--- ") or line.startswith("+++ "):
            continue
        match = hunk_header_re.match(line)
        if match:
            if current_hunk is not None and len(hunks) < 40:
                hunks.append(current_hunk)
            current_hunk = {
                "oldStart": int(match.group(1)),
                "oldLines": int(match.group(2) or "1"),
                "newStart": int(match.group(3)),
                "newLines": int(match.group(4) or "1"),
                "lines": [],
            }
            continue
        if current_hunk is None:
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
        lines_list = current_hunk["lines"]
        if isinstance(lines_list, list) and len(lines_list) < 200:
            lines_list.append(line)
    if current_hunk is not None and len(hunks) < 40:
        hunks.append(current_hunk)
    return {
        "path": rel_path,
        "structured_patch": hunks,
        "added_lines": added,
        "removed_lines": removed,
    }


def _workspace_root(workspace: Path | object) -> Path:
    if isinstance(workspace, (Path, str)):
        return Path(workspace).resolve()
    root = getattr(workspace, "root", workspace)
    return Path(root).resolve()


def load_workspace_permission_rules(workspace: Path | object) -> dict[str, list[str]]:
    """Read ``<workspace>/.orin/settings.json`` and return ``{allow, ask, deny}`` lists."""
    root = _workspace_root(workspace)
    settings_path = root / ".orin" / "settings.json"
    result: dict[str, list[str]] = {"allow": [], "ask": [], "deny": []}
    if not settings_path.exists():
        return result
    try:
        raw = json.loads(settings_path.read_text(encoding="utf-8"))
    except Exception:
        return result
    if not isinstance(raw, Mapping):
        return result
    permissions = raw.get("permissions")
    if not isinstance(permissions, Mapping):
        return result
    for bucket in ("allow", "ask", "deny"):
        entries = permissions.get(bucket)
        if isinstance(entries, list):
            result[bucket] = [str(item).strip() for item in entries if isinstance(item, str) and str(item).strip()]
    return result


def save_workspace_permission_rule(
    workspace: Path | object,
    bucket: Literal["allow", "ask", "deny"],
    rule: str,
) -> dict[str, list[str]]:
    """Persist a permission rule into ``<workspace>/.orin/settings.json``."""
    if bucket not in {"allow", "ask", "deny"}:
        raise ValueError(f"Unsupported permission bucket: {bucket}")
    clean_rule = str(rule or "").strip()
    if not clean_rule:
        raise ValueError("Permission rule must not be empty")
    root = _workspace_root(workspace)
    orin_dir = root / ".orin"
    orin_dir.mkdir(parents=True, exist_ok=True)
    settings_path = orin_dir / "settings.json"
    data: dict[str, Any] = {}
    if settings_path.exists():
        try:
            loaded = json.loads(settings_path.read_text(encoding="utf-8"))
            if isinstance(loaded, Mapping):
                data = dict(loaded)
        except Exception:
            data = {}
    perms_raw = data.get("permissions")
    perms: dict[str, list[str]] = {
        "allow": [],
        "ask": [],
        "deny": [],
    }
    if isinstance(perms_raw, Mapping):
        for key in ("allow", "ask", "deny"):
            items = perms_raw.get(key)
            if isinstance(items, list):
                perms[key] = [str(item).strip() for item in items if isinstance(item, str) and str(item).strip()]
    if clean_rule not in perms[bucket]:
        perms[bucket].append(clean_rule)
    data["permissions"] = perms
    tmp_path = settings_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp_path.replace(settings_path)
    return perms


class ToolPermissionBroker:
    """Evaluates and coordinates granular tool permissions for a workspace.

    Decisions come from ``PermissionEngine`` over the 5-layer settings. Repository
    rules only apply once the workspace is trusted; "always allow" grants are
    written to a user-owned file outside the repository.
    """

    def __init__(
        self,
        workspace: Path | object,
        *,
        trusted: bool = False,
        classifier: Callable[[str, Mapping[str, Any]], PermissionDecision] | None = None,
        cli_settings: Mapping[str, Any] | None = None,
        setting_sources: Collection[str] | None = None,
        event_emitter: Callable[[str, str, dict[str, Any]], None] | None = None,
        on_resolved: Callable[[dict[str, Any]], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
        poll_interval_seconds: float = 0.2,
        timeout_seconds: float = 300.0,
    ) -> None:
        self.workspace_root = _workspace_root(workspace)
        # Kept so the engine sees the workspace's additional working directories as the turn sets them (W4).
        self._workspace = workspace
        self.trusted = bool(trusted)
        self.classifier = classifier
        self.cli_settings = dict(cli_settings) if cli_settings is not None else None
        # W6 `--setting-sources`: which file layers the engine reads (None: all of them).
        self.setting_sources = tuple(setting_sources) if setting_sources is not None else None
        self.event_emitter = event_emitter
        self.on_resolved = on_resolved
        self.cancelled = cancelled
        self.poll_interval_seconds = max(0.01, float(poll_interval_seconds))
        self.timeout_seconds = max(0.1, float(timeout_seconds))

    @property
    def permissions_dir(self) -> Path:
        """Pending requests live in the user's directory, never in the repository.

        Anything running inside the workspace (a dev server, a postinstall, a
        watcher) could otherwise write a reply file and mint a grant. Processes
        of the same user outside the workspace remain out of scope.
        """
        digest = hashlib.sha256(os.path.normcase(str(self.workspace_root)).encode("utf-8")).hexdigest()[:16]
        return orin_user_dir() / "permissions" / digest

    @property
    def settings_path(self) -> Path:
        return self.workspace_root / ".orin" / "settings.json"

    def engine(self):
        from agentos.permissions.engine import PermissionEngine

        # Fresh settings on every call, so a new grant applies to the next call.
        settings = load_effective_settings(self.workspace_root, cli=self.cli_settings, sources=self.setting_sources, trusted=self.trusted)
        extra = tuple(getattr(self._workspace, "additional_roots", ()) or ())
        return PermissionEngine(self.workspace_root, settings, classifier=self.classifier, additional_roots=extra)

    def has_rules(self) -> bool:
        try:
            return self.engine().has_rules()
        except Exception:  # noqa: BLE001 - unreadable settings mean no rules, never a crash
            return False

    def load_rules(self) -> dict[str, list[str]]:
        settings = load_effective_settings(self.workspace_root, cli=self.cli_settings, sources=self.setting_sources, trusted=self.trusted)
        return {kind: [rule for rule, _source in settings.permission_rules(kind)] for kind in ("allow", "ask", "deny")}

    def _grants_file(self) -> Path:
        return SettingsPaths(self.workspace_root).writable_file("local")

    def add_allow_rule(self, rule: str) -> dict[str, list[str]]:
        add_permission_rule(self._grants_file(), "allow", rule)
        return self.load_rules()

    def add_ask_rule(self, rule: str) -> dict[str, list[str]]:
        add_permission_rule(self._grants_file(), "ask", rule)
        return self.load_rules()

    def add_deny_rule(self, rule: str) -> dict[str, list[str]]:
        add_permission_rule(self._grants_file(), "deny", rule)
        return self.load_rules()

    def decide(
        self,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
        permission_mode: str | CodePermissionMode | CodeAutonomy = CodePermissionMode.ASK_PERMISSIONS,
        *,
        mode: str | CodePermissionMode | CodeAutonomy | None = None,
        plan_mode_active: bool = False,
        extra_allow: tuple = (),
        tool_hints: Any = None,
        initiator_kind: str = "person",
        conversation_grants: tuple = (),
        conversation_id: str | None = None,
        turn_tainted: bool = False,
        taint_policy: str = "audit",
        policy_tags: tuple[str, ...] = (),
        requires_human: bool = False,
        person_authority: bool | None = None,
    ) -> PermissionDecision:
        effective = mode if mode is not None else permission_mode
        return self.engine().decide(
            _canonical_internal(tool_name),
            dict(arguments or {}),
            normalize_permission_mode(effective),
            plan_mode_active=plan_mode_active,
            extra_allow=tuple(extra_allow or ()),
            tool_hints=tool_hints,
            initiator_kind=initiator_kind,
            conversation_grants=tuple(conversation_grants or ()),
            conversation_id=conversation_id,
            turn_tainted=turn_tainted,
            taint_policy=taint_policy,
            policy_tags=tuple(policy_tags or ()),
            requires_human=requires_human,
            person_authority=person_authority,
        )

    def evaluate(
        self,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
        permission_mode: str | CodePermissionMode | CodeAutonomy = CodePermissionMode.ASK_PERMISSIONS,
        *,
        mode: str | CodePermissionMode | CodeAutonomy | None = None,
        plan_mode_active: bool = False,
        tool_hints: Any = None,
        initiator_kind: str = "person",
        conversation_grants: tuple = (),
        conversation_id: str | None = None,
        turn_tainted: bool = False,
        taint_policy: str = "audit",
        policy_tags: tuple[str, ...] = (),
        requires_human: bool = False,
        person_authority: bool | None = None,
    ) -> PermissionEvaluation:
        """Evaluate ``(tool_name, arguments, permission_mode)`` -> ``'allow' | 'ask' | 'deny'``."""
        return self.decide(
            tool_name,
            arguments,
            permission_mode,
            mode=mode,
            plan_mode_active=plan_mode_active,
            tool_hints=tool_hints,
            initiator_kind=initiator_kind,
            conversation_grants=conversation_grants,
            conversation_id=conversation_id,
            turn_tainted=turn_tainted,
            taint_policy=taint_policy,
            policy_tags=policy_tags,
            requires_human=requires_human,
            person_authority=person_authority,
        ).behavior  # type: ignore[return-value]

    def request_path(self, request_id: str) -> Path:
        safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", str(request_id).strip())
        if not safe_id:
            raise ValueError("Invalid permission request_id")
        return self.permissions_dir / f"{safe_id}.json"

    def create_permission_request(
        self,
        *,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
        turn_id: str | None = None,
        conversation_id: str | None = None,
        permission_mode: str | CodePermissionMode | CodeAutonomy = CodePermissionMode.ASK_PERMISSIONS,
        request_id: str | None = None,
        emit_request: Callable[[dict[str, Any]], None] | None = None,
        sensitive: Mapping[str, Any] | None = None,
        allow_rule_suggestion: bool = True,
        attempt_id: str | None = None,
        initiator_kind: str | None = None,
        requires_human: bool = False,
        protected_path: bool = False,
        destructive: bool = False,
        interactive: bool = True,
        allow_always_without_rule: bool = False,
    ) -> dict[str, Any]:
        """Persist a pending permission request in ``.orin/permissions/<request_id>.json`` and emit an event.

        ``sensitive`` marks a production action (deploy, publish, DB write, push): the card names what the command
        does, and an approval is for this command only, never a saved allow rule.
        """
        from agentos.permissions.powershell import analyze_for
        from agentos.permissions.shell import default_shell, is_standing_eligible_shell_command
        from agentos.permissions.standing_rule import offers_standing_rule
        from agentos.redaction import REDACTED, is_secret_key, redact_text, redact_value

        canonical = _canonical_tool_name(tool_name)
        args = dict(arguments or {})
        mode = normalize_permission_mode(permission_mode)
        req_id = str(request_id or f"perm_{uuid4().hex[:12]}")
        shell_is_simple = True
        if canonical in {"run_command", "powershell"}:
            raw_cmd = str(args.get("command") or "")
            dialect = "powershell" if canonical == "powershell" else default_shell()
            shell_analysis = analyze_for(raw_cmd, dialect)
            shell_is_simple = is_standing_eligible_shell_command(raw_cmd, shell_analysis)
        suggested_rule = (
            None
            if (sensitive or not allow_rule_suggestion or not shell_is_simple)
            else suggest_permission_rule(tool_name, args, workspace=self.workspace_root)
        )
        if suggested_rule is not None and redact_text(suggested_rule) != suggested_rule:
            suggested_rule = None
        standing_allowed = offers_standing_rule(
            requires_human=bool(requires_human),
            protected_path=bool(protected_path),
            production=bool(sensitive),
            destructive=bool(destructive),
            interactive=bool(interactive),
            suggested_rule=suggested_rule,
            shell_is_simple=shell_is_simple,
        )
        if not standing_allowed:
            suggested_rule = None
        sensitive_info: dict[str, Any] | None = None
        if sensitive:
            labels = [str(label)[:200] for label in list(sensitive.get("labels") or [])[:8]]
            sensitive_info = {"kinds": [str(kind)[:32] for kind in list(sensitive.get("kinds") or [])[:8]], "labels": labels}
        preview = _compute_preview_structured_patch(self.workspace_root, canonical, args)

        raw_command_preview = str(args.get("command") or "") if canonical in {"run_command", "powershell", "preview_start"} else ""
        raw_path_preview = _normalize_rel_path(str(args.get("path") or ""), self.workspace_root)
        command_preview = redact_text(raw_command_preview, keep_ids=True) if raw_command_preview else ""
        path_preview = redact_text(raw_path_preview, keep_ids=True) if raw_path_preview else ""
        if preview is not None and "structured_patch" in preview:
            preview = {
                **preview,
                "structured_patch": redact_value(preview["structured_patch"]),
            }
        launch_spec_payload: dict[str, Any] | None = None
        if canonical == "preview_start" or isinstance(args.get("launch_spec"), Mapping):
            raw_spec = args.get("launch_spec")
            spec_map = dict(raw_spec) if isinstance(raw_spec, Mapping) else {}
            raw_env = args.get("env") if isinstance(args.get("env"), Mapping) else spec_map.get("env")
            env_dict = (
                {
                    str(k): (
                        REDACTED
                        if (is_secret_key(str(k)) or str(k).upper().endswith("_KEY")) and str(v) != "***"
                        else (str(v) if str(v) == "***" else redact_text(str(v), keep_ids=True))
                    )
                    for k, v in raw_env.items()
                }
                if isinstance(raw_env, Mapping)
                else {}
            )
            raw_argv = args.get("argv") if isinstance(args.get("argv"), (list, tuple)) else spec_map.get("argv")
            argv_list = (
                [redact_text(str(part), keep_ids=True) for part in raw_argv]
                if isinstance(raw_argv, (list, tuple))
                else []
            )
            spec_cwd = redact_text(str(args.get("cwd") or spec_map.get("cwd") or ""), keep_ids=True)
            spec_source = redact_text(str(args.get("source") or spec_map.get("source") or ""), keep_ids=True)
            spec_source_kind = str(args.get("source_kind") or spec_map.get("source_kind") or "")
            spec_script_body = (
                args.get("script_body")
                if "script_body" in args
                else spec_map.get("script_body")
            )
            spec_fingerprint = str(args.get("fingerprint") or spec_map.get("fingerprint") or "")
            spec_server_name = redact_text(str(args.get("name") or spec_map.get("server_name") or ""), keep_ids=True)
            spec_url = redact_text(str(args.get("url") or spec_map.get("url") or ""), keep_ids=True)
            raw_scripts = args.get("scripts") if isinstance(args.get("scripts"), Mapping) else spec_map.get("scripts")
            scripts_dict = (
                {str(k): redact_text(str(v), keep_ids=True) for k, v in raw_scripts.items()}
                if isinstance(raw_scripts, Mapping)
                else {}
            )
            spec_opaque = bool(args.get("opaque") if "opaque" in args else spec_map.get("opaque", False))
            spec_opaque_warning = (
                args.get("opaque_warning")
                if "opaque_warning" in args
                else spec_map.get("opaque_warning")
            )
            spec_workspace_trusted = bool(
                args.get("workspace_trusted")
                if "workspace_trusted" in args
                else spec_map.get("workspace_trusted", False)
            )
            raw_spec_command = str(spec_map.get("command") or command_preview or "")
            launch_spec_payload = {
                "server_name": spec_server_name,
                "command": redact_text(raw_spec_command, keep_ids=True) if raw_spec_command else "",
                "argv": argv_list,
                "cwd": spec_cwd,
                "env": env_dict,
                "source": spec_source,
                "source_kind": spec_source_kind,
                "url": spec_url or None,
                "script_body": redact_text(str(spec_script_body), keep_ids=True) if isinstance(spec_script_body, str) else None,
                "scripts": scripts_dict,
                "opaque": spec_opaque,
                "opaque_warning": redact_text(str(spec_opaque_warning), keep_ids=True) if isinstance(spec_opaque_warning, str) else None,
                "workspace_trusted": spec_workspace_trusted,
                "fingerprint": spec_fingerprint,
            }

        record: dict[str, Any] = {
            "request_id": req_id,
            "status": "pending",
            "decision": None,
            "allowed": False,
            "tool_name": canonical,
            "command": command_preview,
            "path": path_preview,
            "suggested_rule": suggested_rule,
            "rule_suggestion": suggested_rule,
            "offers_standing_rule": standing_allowed,
            "offers_workspace_trust": bool(allow_always_without_rule),
            "permission_mode": mode.value,
            "turn_id": turn_id,
            "conversation_id": conversation_id,
            "attempt_id": attempt_id,
            "initiator_kind": initiator_kind or "person",
            "created_at": datetime.now(UTC).isoformat(),
            "resolved_at": None,
            # The call the request is for, when the caller runs in a toolset's thread (W6-R1).
            "invocation_id": current_invocation_id(),
        }
        if launch_spec_payload is not None:
            record["cwd"] = launch_spec_payload["cwd"]
            record["env"] = launch_spec_payload["env"]
            record["source"] = launch_spec_payload["source"]
            record["source_kind"] = launch_spec_payload["source_kind"]
            record["url"] = launch_spec_payload["url"]
            record["script_body"] = launch_spec_payload["script_body"]
            record["scripts"] = launch_spec_payload["scripts"]
            record["opaque"] = launch_spec_payload["opaque"]
            record["opaque_warning"] = launch_spec_payload["opaque_warning"]
            record["workspace_trusted"] = launch_spec_payload["workspace_trusted"]
            record["fingerprint"] = launch_spec_payload["fingerprint"]
            record["argv"] = launch_spec_payload["argv"]
            record["launch_spec"] = launch_spec_payload
        if sensitive_info is not None:
            record["sensitive"] = sensitive_info
            record["reason"] = "; ".join(sensitive_info["labels"])[:500]
        if preview is not None:
            record["structured_patch"] = preview["structured_patch"]
            record["added_lines"] = preview["added_lines"]
            record["removed_lines"] = preview["removed_lines"]

        self.permissions_dir.mkdir(parents=True, exist_ok=True)
        self._cleanup_resolved_requests()
        path = self.request_path(req_id)
        tmp = path.with_suffix(".json.tmp")
        # B-05: everything written to .orin/permissions/<id>.json passes through the unified redactor.
        disk_record = redact_value(record, keep_ids=True)
        if isinstance(disk_record, dict):
            for _ctrl_key in ("request_id", "conversation_id", "turn_id", "attempt_id", "invocation_id"):
                if _ctrl_key in record:
                    disk_record[_ctrl_key] = record[_ctrl_key]
        tmp.write_text(json.dumps(disk_record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self._atomic_replace(tmp, path)

        if callable(self.event_emitter):
            summary = (
                f"Aprovação necessária: {record['reason'][:120]}"
                if sensitive_info is not None
                else f"Permissão necessária para executar `{command_preview[:80]}`"
                if canonical in {"run_command", "powershell", "preview_start"} and command_preview
                else f"Permissão necessária para editar `{path_preview}`"
                if path_preview
                else f"Permissão necessária para `{canonical}`"
            )
            event_payload: dict[str, Any] = {
                "invocation_id": record["invocation_id"],
                "stage": "waiting_decision",
                "state": "waiting_user",
                "tool_name": canonical,
                "permission_request_id": req_id,
                "suggested_rule": suggested_rule,
                "rule_suggestion": suggested_rule,
                "permission_mode": mode.value,
                "command": command_preview,
                "path": path_preview,
                "permission_request": {
                    "request_id": req_id,
                    "status": "pending",
                    "tool_name": canonical,
                    "command": command_preview,
                    "path": path_preview,
                    "suggested_rule": suggested_rule,
                    "rule_suggestion": suggested_rule,
                    "offers_standing_rule": standing_allowed,
                    "offers_workspace_trust": bool(allow_always_without_rule),
                    "permission_mode": mode.value,
                    "turn_id": turn_id,
                    "invocation_id": record["invocation_id"],
                    "structured_patch": record.get("structured_patch"),
                    "added_lines": record.get("added_lines"),
                    "removed_lines": record.get("removed_lines"),
                    **({"sensitive": sensitive_info, "reason": record["reason"]} if sensitive_info is not None else {}),
                    **(
                        {
                            "cwd": launch_spec_payload["cwd"],
                            "env": launch_spec_payload["env"],
                            "source": launch_spec_payload["source"],
                            "source_kind": launch_spec_payload["source_kind"],
                            "url": launch_spec_payload["url"],
                            "script_body": launch_spec_payload["script_body"],
                            "scripts": launch_spec_payload["scripts"],
                            "opaque": launch_spec_payload["opaque"],
                            "opaque_warning": launch_spec_payload["opaque_warning"],
                            "workspace_trusted": launch_spec_payload["workspace_trusted"],
                            "fingerprint": launch_spec_payload["fingerprint"],
                            "argv": launch_spec_payload["argv"],
                            "launch_spec": launch_spec_payload,
                        }
                        if launch_spec_payload is not None
                        else {}
                    ),
                },
            }
            if "structured_patch" in record:
                event_payload["structured_patch"] = record["structured_patch"]
                event_payload["added_lines"] = record["added_lines"]
                event_payload["removed_lines"] = record["removed_lines"]
            try:
                self.event_emitter("code_mode.decision_required", summary, event_payload)
            except Exception:
                pass
        if callable(emit_request):
            try:
                emit_request(dict(record))
            except Exception:
                pass
        return record

    create_request = create_permission_request

    def get_request(self, request_id: str) -> dict[str, Any] | None:
        path = self.request_path(request_id)
        if not path.exists():
            return None
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            return dict(loaded) if isinstance(loaded, Mapping) else None
        except Exception:
            return None

    def _cleanup_resolved_requests(self, *, ttl_seconds: float | None = None) -> int:
        """Delete resolved permission request files older than ``RESOLVED_REQUEST_TTL_SECONDS``."""
        if not self.permissions_dir.exists():
            return 0
        ttl = RESOLVED_REQUEST_TTL_SECONDS if ttl_seconds is None else max(0.0, float(ttl_seconds))
        now_ts = datetime.now(UTC).timestamp()
        removed = 0
        for candidate in self.permissions_dir.glob("*.json"):
            try:
                loaded = json.loads(candidate.read_text(encoding="utf-8"))
                if not isinstance(loaded, Mapping) or loaded.get("status") != "resolved":
                    continue
                resolved_at_raw = loaded.get("resolved_at")
                ref_ts: float | None = None
                if isinstance(resolved_at_raw, str) and resolved_at_raw.strip():
                    try:
                        parsed = datetime.fromisoformat(resolved_at_raw.replace("Z", "+00:00"))
                        ref_ts = parsed.timestamp()
                    except ValueError:
                        ref_ts = None
                if ref_ts is None:
                    ref_ts = candidate.stat().st_mtime
                if (now_ts - ref_ts) >= ttl:
                    candidate.unlink(missing_ok=True)
                    removed += 1
            except Exception:
                continue
        return removed

    @staticmethod
    def _atomic_replace(src: Path, dst: Path) -> None:
        for attempt in range(8):
            try:
                src.replace(dst)
                return
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(0.01 * (attempt + 1))

    def _remove_request_file(self, request_id: str) -> None:
        try:
            self.request_path(request_id).unlink(missing_ok=True)
        except Exception:
            pass

    def _notify_resolved(self, record: Mapping[str, Any]) -> None:
        if callable(self.on_resolved):
            try:
                self.on_resolved(dict(record))
            except Exception:
                pass

    def resolve_request(
        self,
        request_id: str,
        *,
        decision: PermissionReplyDecision,
        reason: str | None = None,
        rule: str | None = None,
        expected_conversation_id: str | None = None,
        expected_turn_id: str | None = None,
    ) -> dict[str, Any]:
        """Record the user's decision and persist ``allow_always`` rules when requested.

        Only the rule the request itself was created with (``suggested_rule``) can
        become a grant. A ``rule`` argument cannot widen it, and a request without a
        suggested rule is treated as ``allow_once``.
        """
        if decision not in {"allow_once", "allow_conversation", "allow_always", "deny"}:
            raise ValueError(f"Invalid permission decision: {decision}")
        self._cleanup_resolved_requests()
        path = self.request_path(request_id)
        if not path.exists():
            raise LookupError(f"Permission request '{request_id}' not found")
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            raise LookupError(f"Permission request '{request_id}' is corrupted")

        exp_conv = str(expected_conversation_id or "").strip() if expected_conversation_id is not None else ""
        actual_conv = str(record.get("conversation_id") or "").strip()
        if not exp_conv or not actual_conv or actual_conv != exp_conv:
            raise PermissionRequestScopeError(
                f"Permission request '{request_id}' does not belong to conversation '{expected_conversation_id}'"
            )
        exp_turn = str(expected_turn_id or "").strip() if expected_turn_id is not None else ""
        actual_turn = str(record.get("turn_id") or "").strip()
        if not exp_turn or not actual_turn or actual_turn != exp_turn:
            raise PermissionRequestScopeError(
                f"Permission request '{request_id}' does not belong to turn '{expected_turn_id}'"
            )

        suggested = str(record.get("suggested_rule") or "").strip()
        offers_standing = record.get("offers_standing_rule")
        if offers_standing is None:
            offers_standing = bool(suggested and not record.get("sensitive"))
        allow_trust_always = decision == "allow_always" and bool(
            record.get("offers_workspace_trust") or record.get("allow_always_without_rule")
        )
        if decision in {"allow_conversation", "allow_always"} and not offers_standing and not allow_trust_always:
            raise PermissionDecisionNotAllowedError(
                f"Decision '{decision}' is not allowed for this request; only allow_once or deny are permitted."
            )
        persisted_rule = None
        if decision == "allow_always" and suggested:
            self.add_allow_rule(suggested)
            persisted_rule = suggested
        elif decision == "allow_conversation" and suggested:
            persisted_rule = suggested
        record["status"] = "resolved"
        record["decision"] = decision
        record["allowed"] = decision in {"allow_once", "allow_conversation", "allow_always"}
        record["rule"] = persisted_rule
        record["persisted_rule"] = persisted_rule
        if reason is not None:
            from agentos.redaction import redact_text

            record["reason"] = redact_text(str(reason))
        record["resolved_at"] = datetime.now(UTC).isoformat()

        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self._atomic_replace(tmp, path)
        return record

    submit_decision = resolve_request

    def request_and_wait(
        self,
        *,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
        turn_id: str | None = None,
        conversation_id: str | None = None,
        permission_mode: str | CodePermissionMode | CodeAutonomy = CodePermissionMode.ASK_PERMISSIONS,
        request_id: str | None = None,
        emit_request: Callable[[dict[str, Any]], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
        timeout_seconds: float | None = None,
        poll_interval_seconds: float | None = None,
        sensitive: Mapping[str, Any] | None = None,
        allow_rule_suggestion: bool = True,
        attempt_id: str | None = None,
        initiator_kind: str | None = None,
        requires_human: bool = False,
        protected_path: bool = False,
        destructive: bool = False,
        interactive: bool = True,
        allow_always_without_rule: bool = False,
    ) -> dict[str, Any]:
        """Create a pending request and poll until resolved, cancelled, or timed out."""
        record = self.create_permission_request(
            tool_name=tool_name,
            arguments=arguments,
            turn_id=turn_id,
            conversation_id=conversation_id,
            permission_mode=permission_mode,
            request_id=request_id,
            emit_request=emit_request,
            sensitive=sensitive,
            allow_rule_suggestion=allow_rule_suggestion,
            attempt_id=attempt_id,
            initiator_kind=initiator_kind,
            requires_human=requires_human,
            protected_path=protected_path,
            destructive=destructive,
            interactive=interactive,
            allow_always_without_rule=allow_always_without_rule,
        )
        req_id = str(record["request_id"])
        check_cancelled = cancelled or self.cancelled
        poll_interval = max(0.01, float(poll_interval_seconds)) if poll_interval_seconds is not None else self.poll_interval_seconds
        deadline = time.monotonic() + (float(timeout_seconds) if timeout_seconds is not None else self.timeout_seconds)

        try:
            while True:
                if callable(check_cancelled) and check_cancelled():
                    record["status"] = "cancelled"
                    record["decision"] = "deny"
                    record["allowed"] = False
                    record["channel"] = "cancelled"
                    record["actor_kind"] = "system"
                    record["resolved_at"] = datetime.now(UTC).isoformat()
                    self._notify_resolved({**record, "resolution_reason": "turno cancelado antes da resposta"})
                    return record

                current = self.get_request(req_id)
                if current is not None:
                    decision = current.get("decision")
                    status = current.get("status")
                    if decision in {"allow_once", "allow_conversation", "allow_always", "deny"} and (status == "resolved" or status == "pending"):
                        if decision == "allow_always":
                            # The grant is the rule this request was created with, never one the reply file names.
                            suggested = str(record.get("suggested_rule") or "").strip()
                            if suggested:
                                self.add_allow_rule(suggested)
                        if status != "resolved":
                            current["status"] = "resolved"
                        current["allowed"] = decision in {"allow_once", "allow_conversation", "allow_always"}
                        return current

                if time.monotonic() >= deadline:
                    record["status"] = "timed_out"
                    record["decision"] = "deny"
                    record["allowed"] = False
                    record["channel"] = "timeout"
                    record["actor_kind"] = "system"
                    record["resolved_at"] = datetime.now(UTC).isoformat()
                    self._notify_resolved({**record, "resolution_reason": "a aprovação expirou sem resposta"})
                    return record

                time.sleep(poll_interval)
        finally:
            self._remove_request_file(req_id)


__all__ = [
    "EXECUTION_TOOLS",
    "FILE_EDIT_TOOLS",
    "PermissionDecisionNotAllowedError",
    "PermissionEvaluation",
    "PermissionReplyDecision",
    "PermissionRequestScopeError",
    "READ_ONLY_TOOLS",
    "RESOLVED_REQUEST_TTL_SECONDS",
    "ToolPermissionBroker",
    "is_plan_file_path",
    "load_workspace_permission_rules",
    "parse_permission_rule",
    "save_workspace_permission_rule",
    "suggest_permission_rule",
]
