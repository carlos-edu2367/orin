"""deny -> plan -> ask -> protected -> allow -> built-ins -> mode fallback."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from agentos.agentic.tools._shared import ToolPolicyHints
from agentos.code_mode.models import CodePermissionMode, normalize_permission_mode
from agentos.settings import EffectiveSettings

from .paths import PROTECTED_FILE_NAMES, glob_to_regex, is_protected_path, path_meanings, workspace_path
from .powershell import analyze_for
from .rules import (
    EDIT_FAMILY,
    SHELL_TOOLS,
    InitiatorKind,
    MatchContext,
    PermissionRule,
    VALID_INITIATOR_KINDS,
    command_allowed,
    initiator_clause_matches,
    parse_rule,
    rule_applies_to_tool,
    rule_matches,
)
from .authority import has_person_authority
from .shell import default_shell, is_standing_eligible_shell_command
from .taint import TAINT_SENSITIVE_TAGS

logger = logging.getLogger(__name__)

READ_ONLY_TOOLS: frozenset[str] = frozenset({
    "read_file", "view_file", "transcribe_pdf", "list_files", "search_files", "search_code", "glob_files",
    "project_map", "todo_write", "task_create", "task_update", "task_get", "task_list", "task_claim",
    "enter_plan_mode", "exit_plan_mode", "write_contract", "report_verification", "resolve_findings",
    "search_skills", "list_skills", "read_skill_resource", "recall", "recall_earlier_results", "check_subagent", "read_process_output",
    "preview_logs", "preview_open", "search_mcp_tools", "inspect_mcp_server", "list_mcp_servers", "list_mcp_catalog",
    "list_plugins", "search_plugin", "list_projects", "read_project_conversation", "cron_list",
    "list_themes", "read_theme",
    "list_mcp_resources", "read_mcp_resource", "read_mcp_resource_dir", "refresh_mcp_tools",
    "get_goal",
    # Orin PC (Observer): reads of the person's Linux PC, gated per call by the PC's own pause and never able to act.
    "orin_pc_screenshot", "orin_pc_context", "orin_pc_read_file", "orin_pc_list_dir", "orin_pc_terminal_output",
    "orin_pc_browser_page",
})
# W4-R26: tools that never prompt but are not read-only (they ask the person, notify, run a skill, or schedule a
# later run). They run unprompted in every mode except plan mode, which keeps only the first three: a wakeup
# schedules a future run that can change files.
# ``update_goal`` only writes the goal's own journal (it ends or records, it never touches files or accounts), so it never asks.
NO_PROMPT_TOOLS: frozenset[str] = frozenset({"ask_user", "push_notification", "use_skill", "schedule_wakeup", "update_goal"})
PLAN_MODE_NO_PROMPT_TOOLS: frozenset[str] = frozenset({"ask_user", "push_notification", "use_skill", "update_goal"})
DELEGATION_TOOLS: frozenset[str] = frozenset({"run_subagent", "create_agent", "ask_agent", "ask_agents", "send_message"})
SAFE_FILE_COMMANDS: frozenset[str] = frozenset({"mkdir", "touch", "cp", "mv"})
_PLAN_SUBAGENTS = frozenset({"explore", "plan"})
# cp/mv flags that cannot redirect a write elsewhere. Any other flag makes the call ask.
_SAFE_TRANSFER_FLAGS = frozenset({
    "-r", "-R", "-f", "-i", "-p", "-v", "-a", "-n", "-u", "--recursive", "--force", "--verbose",
    "--preserve", "--no-clobber", "--interactive", "--archive", "--update",
})


def _canonical_variants(word: str) -> list[str]:
    """Readings of one shell word: quotes removed, backslash as an escape or as a Windows separator."""
    base = str(word).replace('"', "").replace("'", "")
    return list(dict.fromkeys([base.replace("\\", ""), base.replace("\\", "/")]))


def _has_glob(word: str) -> bool:
    return any(char in word for char in "*?[")


# Names whose writes are protected: the git and Claude/Orin folders and the protected dotfiles.
_GUARDED_NAMES: frozenset[str] = frozenset({".git", ".claude", ".orin"}) | PROTECTED_FILE_NAMES


def _glob_may_name_protected(word: str) -> bool:
    """A wildcard component that could select a protected name (``.gi?``, ``.gi*``, ``.[g]it``) (W4-R2).

    The shell expands the pattern when it runs, so the engine cannot know the name. Any pattern that
    matches a guarded name, or that it cannot read, counts as protected: fail closed.
    """
    for part in word.split("/"):
        if not _has_glob(part):
            continue
        try:
            pattern = glob_to_regex(part, case_insensitive=True)
        except re.error:
            return True
        if any(pattern.match(name) for name in _GUARDED_NAMES):
            return True
    return False

Classifier = Callable[[str, Mapping[str, Any]], "PermissionDecision"]


@dataclass(frozen=True, slots=True)
class PermissionDecision:
    behavior: str
    reason: str
    rule: str | None = None
    source: str | None = None
    # True when only a person may approve (an explicit ask rule or a protected
    # path): without an interactive approver such a call is denied, never run.
    requires_human: bool = False
    layer: str = ""
    taint_hardened: bool = False
    taint_audit_note: str | None = None
    # Set on an ``allow`` that the person's authority (permissions/authority.py) made possible by lifting a gate that
    # otherwise needs a human: ``destructive_hint`` or ``requires_human``. The toolset records it in the activity.
    authority_note: str | None = None


def _rules(settings: EffectiveSettings, kind: str) -> list[PermissionRule]:
    parsed: list[PermissionRule] = []
    for raw, source in settings.permission_rules(kind):
        rule = parse_rule(raw, kind=kind, source=source)
        if rule is not None:
            parsed.append(rule)
    return parsed


class PermissionEngine:
    def __init__(
        self,
        workspace_root: Path,
        settings: EffectiveSettings,
        *,
        shell: str | None = None,
        home: Path | None = None,
        classifier: Classifier | None = None,
        additional_roots: tuple[Path, ...] | list[Path] = (),
    ) -> None:
        self.workspace_root = Path(workspace_root)
        # Additional working directories (W4): edits there are "inside" like the workspace's, and their
        # protected paths (.git/, .claude/, dotfiles) are protected exactly as the workspace's are.
        self.additional_roots: tuple[Path, ...] = tuple(Path(item) for item in additional_roots)
        self.settings = settings
        self.ctx = MatchContext(self.workspace_root, Path(home) if home is not None else Path.home(), shell or default_shell())
        self.classifier = classifier
        self._deny = _rules(settings, "deny")
        self._ask = _rules(settings, "ask")
        self._allow = _rules(settings, "allow")

    def has_rules(self) -> bool:
        return bool(self._deny or self._ask or self._allow)

    # -- helpers -----------------------------------------------------------

    def _first(
        self,
        rules: list[PermissionRule],
        internal: str,
        args: Mapping[str, Any],
        analysis,
        *,
        any_meaning: bool = False,
        ctx: MatchContext | None = None,
    ) -> PermissionRule | None:
        eff_ctx = ctx or self.ctx
        for rule in rules:
            try:
                if rule_matches(rule, internal, args, eff_ctx, analysis=analysis, any_meaning=any_meaning):
                    return rule
            except Exception:  # noqa: BLE001 - a malformed rule never grants or breaks
                logger.debug("permission rule %s failed to evaluate", rule.raw, exc_info=True)
        return None

    def _target(self, args: Mapping[str, Any]) -> Path | None:
        raw = args.get("path") or args.get("file_path") or args.get("notebook_path")
        if not raw:
            return None
        return workspace_path(str(raw), self.workspace_root, self.additional_roots)

    def _targets(self, args: Mapping[str, Any]) -> list[Path]:
        raw = args.get("path") or args.get("file_path") or args.get("notebook_path")
        if not raw:
            return []
        return path_meanings(str(raw), self.workspace_root, self.additional_roots, home=self.ctx.home)

    def _inside(self, path: Path) -> bool:
        try:
            resolved = path.resolve()
        except OSError:
            return False
        for root in (self.workspace_root, *self.additional_roots):
            try:
                resolved.relative_to(root.resolve())
                return True
            except (OSError, ValueError):
                continue
        return False

    def _protected(self, path: Path) -> bool:
        return any(is_protected_path(path, workspace_root=root) for root in (self.workspace_root, *self.additional_roots))

    def _is_plan_file(self, args: Mapping[str, Any]) -> bool:
        targets = self._targets(args)
        if not targets:
            return False
        try:  # plan files live in the workspace itself, never in an additional directory
            root_resolved = self.workspace_root.resolve()
        except OSError:
            return False
        for target in targets:
            try:
                relative = target.resolve().relative_to(root_resolved).as_posix()
            except (OSError, ValueError):
                return False
            if not (relative.lower().startswith(".orin/plans/") and len(relative.split("/")) >= 3):
                return False
        return True

    def _command_tokens(self, subcommand: str) -> list[str]:
        """Every reading of every argument, options included (``--target-directory=DIR``, ``-tDIR``)."""
        words: list[str] = []
        for token in subcommand.split(" ")[1:]:
            if not token:
                continue
            if token.startswith("-"):
                body = token.lstrip("-")
                words.extend([body, token[2:]])
                if "=" in body:
                    words.append(body.split("=", 1)[1])
                if not token.startswith("--") and ":" in body:  # PowerShell's -Name:value binds the value (W4-R2)
                    words.append(body.split(":", 1)[1])
            else:
                words.append(token)
        return [variant for word in words for variant in _canonical_variants(word)]

    def _transfer_operands(self, subcommand: str) -> tuple[list[str], list[str]] | None:
        """``cp``/``mv`` operands and explicit target directories, or None when a flag is not understood."""
        operands: list[str] = []
        targets: list[str] = []
        tokens = [token for token in subcommand.split(" ")[1:] if token]
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if token in {"-t", "--target-directory"} and index + 1 < len(tokens):
                targets.append(tokens[index + 1])
                index += 2
                continue
            if token.startswith("--target-directory="):
                targets.append(token.split("=", 1)[1])
            elif token.startswith("-t") and not token.startswith("--"):
                targets.append(token[2:])
            elif token in {"-T", "--no-target-directory"}:
                pass
            elif token.startswith("-"):
                if token not in _SAFE_TRANSFER_FLAGS:
                    return None
            else:
                operands.append(token)
            index += 1
        return operands, targets

    def _token_paths(self, token: str) -> list[Path]:
        """Every meaning a shell token can have as a path.

        A root-relative token ("/tmp/x", "\\.env") is checked both as the real
        filesystem path the shell opens and as the workspace path the tools open.
        """
        if token.startswith("~"):
            return [Path(token).expanduser()]
        if token.startswith(("/", "\\")):
            return [Path(token), workspace_path(token, self.workspace_root, self.additional_roots)]
        return [workspace_path(token, self.workspace_root, self.additional_roots)]

    def _names_protected(self, word: str) -> bool:
        """A shell word that is a protected path, or a wildcard that could select one (W4-R2)."""
        return _glob_may_name_protected(word) or any(self._protected(path) for path in self._token_paths(word))

    def _mentions_protected(self, analysis) -> bool:
        for sub in analysis.subcommands:
            for token in self._command_tokens(sub):
                if self._names_protected(token):
                    return True
        for target in analysis.redirect_targets:
            for variant in _canonical_variants(target):
                if self._names_protected(variant):
                    return True
        return False

    def _inside_unprotected(self, word: str) -> bool:
        for variant in _canonical_variants(word):
            if _has_glob(variant):
                return False
            for target in self._token_paths(variant):
                if not self._inside(target) or self._protected(target):
                    return False
        return True

    def _safe_file_command(self, analysis) -> bool:
        if analysis.complex or not analysis.subcommands:
            return False
        for sub in analysis.subcommands:
            name = sub.split(" ", 1)[0]
            if name not in SAFE_FILE_COMMANDS:
                return False
            if name in {"cp", "mv"}:
                parsed = self._transfer_operands(sub)
                if parsed is None:
                    return False
                operands, targets = parsed
                if not operands and not targets:
                    return False
                if not targets and len(operands) < 2:
                    return False
                if not all(self._inside_unprotected(word) for word in operands + targets):
                    return False
                continue
            for token in [token for token in sub.split(" ")[1:] if token and not token.startswith("-")]:
                if not self._inside_unprotected(token):
                    return False
        return True

    def _match_bash_rules(
        self,
        rules: Sequence[PermissionRule],
        analysis,
        internal: str = "run_command",
        dialect: str | None = None,
        *,
        initiator_kind: str = "person",
        allow_unconditional: bool = True,
    ) -> PermissionRule | None:
        shell = dialect or self.ctx.shell
        bash_rules = [
            rule
            for rule in rules
            if rule.tool in {internal, "*"} and initiator_clause_matches(rule, initiator_kind)
        ]
        if allow_unconditional:
            unconditional = next((rule for rule in bash_rules if rule.specifier is None), None)
            if unconditional is not None:
                return unconditional
        else:
            bash_rules = [rule for rule in bash_rules if rule.specifier is not None and rule.tool == internal]
        if analysis is None or analysis.complex or not analysis.subcommands:
            return None
        matched: PermissionRule | None = None
        for sub in analysis.subcommands:
            rule = next((r for r in bash_rules if command_allowed(r.specifier, sub, shell=shell)), None)
            if rule is None:
                return None
            matched = matched or rule
        return matched

    def _bash_allowed(
        self, analysis, args: Mapping[str, Any], internal: str = "run_command", dialect: str | None = None,
        extra: tuple[PermissionRule, ...] = (),
        initiator_kind: str = "person",
    ) -> PermissionRule | None:
        return self._match_bash_rules(
            (*self._allow, *extra),
            analysis,
            internal,
            dialect,
            initiator_kind=initiator_kind,
            allow_unconditional=True,
        )

    def _match_conversation_grant(
        self,
        conversation_grants: Sequence[Any],
        *,
        conversation_id: str | None,
        internal: str,
        args: Mapping[str, Any],
        analysis: Any,
        dialect: str,
        eff_ctx: MatchContext,
        eff_initiator: InitiatorKind | str,
    ) -> Any | None:
        from agentos.persistence.postgres.conversation_grants import (
            normalize_mcp_server,
            normalize_workspace_root,
        )

        if not conversation_grants:
            return None
        if internal in SHELL_TOOLS and not is_standing_eligible_shell_command(str(args.get("command") or ""), analysis):
            return None
        norm_ws = normalize_workspace_root(self.workspace_root)
        norm_mcp = normalize_mcp_server(internal)
        for grant in conversation_grants:
            if getattr(grant, "revoked_at", None) is not None:
                continue
            if conversation_id is not None and getattr(grant, "conversation_id", None) != str(conversation_id):
                continue
            if (getattr(grant, "workspace_root", None) or "") != norm_ws:
                continue
            if (getattr(grant, "mcp_server", None) or "") != norm_mcp:
                continue
            parsed = parse_rule(str(getattr(grant, "rule_text", "") or ""), kind="allow", source="allow_conversation")
            if parsed is None or parsed.tool == "*":
                continue
            if internal in SHELL_TOOLS:
                if self._match_bash_rules(
                    (parsed,),
                    analysis,
                    internal,
                    dialect,
                    initiator_kind=eff_initiator,
                    allow_unconditional=False,
                ) is not None:
                    return grant
                continue
            if parsed.tool in EDIT_FAMILY and parsed.specifier is None:
                continue
            if rule_matches(parsed, internal, args, eff_ctx, analysis=analysis, any_meaning=False):
                return grant
        return None

    # -- pipeline ----------------------------------------------------------

    def _apply_taint_policy(
        self,
        decision: PermissionDecision,
        *,
        internal: str,
        resolved: CodePermissionMode,
        turn_tainted: bool,
        taint_policy: str,
        policy_tags: tuple[str, ...],
    ) -> PermissionDecision:
        clean_policy = str(taint_policy or "audit").strip().lower()
        if decision.behavior == "deny" or not turn_tainted or clean_policy == "off":
            return decision
        if decision.behavior == "ask" and (decision.requires_human or clean_policy != "enforce"):
            return decision
        sensitive = (
            bool(set(policy_tags) & TAINT_SENSITIVE_TAGS)
            or internal in SHELL_TOOLS
            or internal in EDIT_FAMILY
            or internal in {"fetch_url", "web_search"}
            or internal.startswith("mcp__")
        )
        if not sensitive:
            return decision
        # Only explicit operator/user/CLI allow rules exempt a tainted turn (never project/local/skill/bypass).
        if decision.source in {"user", "managed", "cli"}:
            return decision
        if clean_policy == "audit":
            return replace(decision, taint_audit_note="tainted_turn_would_ask")
        if clean_policy == "enforce":
            if resolved is CodePermissionMode.DONT_ASK:
                return PermissionDecision(
                    "deny",
                    "tainted turn requires human confirmation and dontAsk denies prompts",
                    decision.rule,
                    decision.source,
                    requires_human=True,
                    layer="taint",
                    taint_hardened=True,
                )
            return PermissionDecision(
                "ask",
                "tainted turn requires human confirmation",
                decision.rule,
                decision.source,
                requires_human=True,
                layer="taint",
                taint_hardened=True,
            )
        return decision

    def decide(
        self,
        internal: str,
        arguments: Mapping[str, Any] | None,
        mode: CodePermissionMode | str,
        *,
        plan_mode_active: bool = False,
        extra_allow: tuple[PermissionRule, ...] = (),
        tool_hints: ToolPolicyHints | None = None,
        initiator_kind: InitiatorKind | str = "person",
        conversation_grants: Sequence[Any] = (),
        conversation_id: str | None = None,
        turn_tainted: bool = False,
        taint_policy: str = "audit",
        policy_tags: tuple[str, ...] = (),
        requires_human: bool = False,
        person_authority: bool | None = None,
    ) -> PermissionDecision:
        """``extra_allow``: allow rules for this decision only (a loaded skill's ``allowed-tools``, W5). They join the
        allow step, so deny rules, ask rules, plan mode and protected paths are decided before them, as for any allow.

        ``person_authority``: whether the authority behind this call is the person's (permissions/authority.py). The
        toolset passes its own answer (it knows about inheritance); None derives it from the mode and the initiator.
        With it, in ``full_autonomy``, an MCP tool's ``destructiveHint`` and a tool's ``requires_human`` no longer ask:
        they fall through to the mode's allow, and the allow carries ``authority_note`` for the audit. Explicit
        ``deny``/``ask`` rules, plan mode, ``dontAsk`` and the taint policy are decided as before."""
        resolved = normalize_permission_mode(mode)
        authority = (
            bool(person_authority)
            if person_authority is not None
            else has_person_authority(resolved, initiator_kind)
        ) and resolved is CodePermissionMode.FULL_AUTONOMY
        lifted_gate: str | None = None
        if authority:
            if tool_hints is not None and tool_hints.destructive:
                lifted_gate = "destructive_hint"
            elif requires_human:
                lifted_gate = "requires_human"
        decision = self._decide_core(
            internal,
            arguments,
            resolved,
            plan_mode_active=plan_mode_active,
            extra_allow=extra_allow,
            tool_hints=tool_hints,
            initiator_kind=initiator_kind,
            conversation_grants=conversation_grants,
            conversation_id=conversation_id,
            requires_human=requires_human,
            lift_human_gates=authority,
        )
        if lifted_gate is not None and decision.behavior == "allow" and decision.authority_note is None:
            decision = replace(decision, authority_note=lifted_gate)
        return self._apply_taint_policy(
            decision,
            internal=internal,
            resolved=resolved,
            turn_tainted=bool(turn_tainted),
            taint_policy=taint_policy,
            policy_tags=tuple(policy_tags or ()),
        )

    def _decide_core(
        self,
        internal: str,
        arguments: Mapping[str, Any] | None,
        resolved: CodePermissionMode,
        *,
        plan_mode_active: bool = False,
        extra_allow: tuple[PermissionRule, ...] = (),
        tool_hints: ToolPolicyHints | None = None,
        initiator_kind: InitiatorKind | str = "person",
        conversation_grants: Sequence[Any] = (),
        conversation_id: str | None = None,
        requires_human: bool = False,
        lift_human_gates: bool = False,
    ) -> PermissionDecision:
        args = dict(arguments or {})
        raw_initiator = str(initiator_kind).strip().lower() if initiator_kind is not None else ""
        if not raw_initiator:
            eff_initiator: InitiatorKind | str = "person"
        elif raw_initiator in VALID_INITIATOR_KINDS:
            eff_initiator = raw_initiator
        else:
            # Fail-closed: unknown non-empty initiators must never masquerade as "person".
            eff_initiator = "unknown"
        eff_ctx = MatchContext(self.ctx.workspace_root, self.ctx.home, self.ctx.shell, initiator_kind=eff_initiator)
        dialect = "powershell" if internal == "powershell" else self.ctx.shell
        analysis = analyze_for(str(args.get("command") or ""), dialect) if internal in SHELL_TOOLS else None
        trusted_ro_mcp = bool(
            tool_hints is not None
            and tool_hints.read_only
            and tool_hints.mcp_trusted
            and not tool_hints.destructive
        )

        denied = self._first(self._deny, internal, args, analysis, any_meaning=True, ctx=eff_ctx)
        if denied is not None:
            return PermissionDecision("deny", f"denied by rule {denied.raw}", denied.raw, denied.source, layer="deny")

        if plan_mode_active or resolved is CodePermissionMode.PLAN_MODE:
            if internal in READ_ONLY_TOOLS or internal in PLAN_MODE_NO_PROMPT_TOOLS or trusted_ro_mcp:
                return PermissionDecision("allow", "read-only tool in plan mode", layer="plan")
            if internal in {"run_subagent", "ask_agent"}:
                kind = str(args.get("subagent_type") or args.get("name") or "").strip().lower()
                if kind in _PLAN_SUBAGENTS:
                    return PermissionDecision("allow", "read-only subagent in plan mode", layer="plan")
            if internal in EDIT_FAMILY and self._is_plan_file(args):
                return PermissionDecision("allow", "plan file", layer="plan")
            return PermissionDecision("deny", "plan mode is read-only", layer="plan")

        if tool_hints is not None and tool_hints.destructive and not lift_human_gates:
            if resolved is CodePermissionMode.DONT_ASK:
                return PermissionDecision(
                    "deny",
                    "Destructive MCP tool denied in dont_ask mode",
                    source="destructive_hint",
                    layer="destructive_hint",
                )
            return PermissionDecision(
                "ask",
                "Destructive MCP tool requires explicit human approval",
                source="destructive_hint",
                requires_human=True,
                layer="destructive_hint",
            )

        if requires_human and not lift_human_gates:
            if resolved is CodePermissionMode.DONT_ASK:
                return PermissionDecision(
                    "deny",
                    f"Tool '{internal}' requires human approval and dontAsk denies prompts",
                    source="requires_human",
                    layer="requires_human",
                )
            return PermissionDecision(
                "ask",
                f"Tool '{internal}' always requires explicit human confirmation",
                source="requires_human",
                requires_human=True,
                layer="requires_human",
            )

        asked = self._first(self._ask, internal, args, analysis, any_meaning=True, ctx=eff_ctx)
        if asked is not None:
            if resolved is CodePermissionMode.DONT_ASK:
                return PermissionDecision("deny", f"rule {asked.raw} requires a prompt and dontAsk denies prompts", asked.raw, asked.source, layer="ask")
            return PermissionDecision("ask", f"rule {asked.raw} requires confirmation", asked.raw, asked.source, requires_human=True, layer="ask")
        # A deny or ask rule for this tool must hold even for a command the analysis cannot read: a person decides (W4-R4).
        if analysis is not None and analysis.complex and any(
            rule_applies_to_tool(rule, internal) and initiator_clause_matches(rule, eff_initiator)
            for rule in (*self._deny, *self._ask)
        ):
            return PermissionDecision("ask", "a deny rule applies and the command is too complex to check", requires_human=True, layer="ask")

        protected = False
        if internal in EDIT_FAMILY:
            protected = any(self._protected(target) for target in self._targets(args))
        elif analysis is not None:
            protected = self._mentions_protected(analysis)
        if protected:
            if resolved is CodePermissionMode.FULL_AUTONOMY:
                return PermissionDecision("allow", "protected path, bypass mode", layer="protected_path")
            if resolved is CodePermissionMode.DONT_ASK:
                return PermissionDecision("deny", "protected path and dontAsk denies prompts", layer="protected_path")
            return PermissionDecision("ask", "protected configuration path", requires_human=True, layer="protected_path")

        if conversation_grants:
            matched_grant = self._match_conversation_grant(
                conversation_grants,
                conversation_id=conversation_id,
                internal=internal,
                args=args,
                analysis=analysis,
                dialect=dialect,
                eff_ctx=eff_ctx,
                eff_initiator=eff_initiator,
            )
            if matched_grant is not None:
                return PermissionDecision(
                    "allow",
                    "Allowed for this conversation",
                    rule=matched_grant.rule_text,
                    source="allow_conversation",
                    layer="allow_conversation",
                )

        if internal in SHELL_TOOLS and analysis is not None:
            allowed = self._bash_allowed(analysis, args, internal, dialect, tuple(extra_allow), initiator_kind=eff_initiator)
        else:
            allowed = self._first([*self._allow, *extra_allow], internal, args, analysis, ctx=eff_ctx)
        if allowed is not None:
            return PermissionDecision("allow", f"allowed by rule {allowed.raw}", allowed.raw, allowed.source, layer="allow")

        if internal in READ_ONLY_TOOLS or internal in DELEGATION_TOOLS or trusted_ro_mcp:
            return PermissionDecision("allow", "read-only or delegation tool", layer="read_only")
        if internal in NO_PROMPT_TOOLS:
            return PermissionDecision("allow", "a tool that never prompts", layer="read_only")
        if internal in EDIT_FAMILY and self._is_plan_file(args):
            return PermissionDecision("allow", "plan file", layer="plan")

        if resolved is CodePermissionMode.FULL_AUTONOMY:
            if lift_human_gates:
                return PermissionDecision("allow", "bypass mode (the person's authority)", layer="full_autonomy")
            return PermissionDecision("allow", "bypass mode", layer="full_autonomy")
        if resolved is CodePermissionMode.ACCEPT_EDITS:
            if internal in EDIT_FAMILY:
                targets = self._targets(args)
                if targets and all(self._inside(target) for target in targets):
                    return PermissionDecision("allow", "acceptEdits: edit inside the workspace", layer="accept_edits")
            if internal == "run_command" and analysis is not None and self._safe_file_command(analysis):
                return PermissionDecision("allow", "acceptEdits: file command inside the workspace", layer="accept_edits")
            if internal == "git_commit":
                return PermissionDecision("allow", "acceptEdits: local commit", layer="accept_edits")
            return PermissionDecision("ask", "acceptEdits asks for this tool", layer="accept_edits")
        if resolved is CodePermissionMode.AUTO:
            if self.classifier is None:
                return PermissionDecision("ask", "auto mode classifier unavailable", layer="auto_mode")
            try:
                verdict = self.classifier(internal, args)
            except Exception:  # noqa: BLE001 - classifier failure means a person decides
                logger.warning("auto mode classifier failed", exc_info=True)
                return PermissionDecision("ask", "auto mode classifier failed", layer="auto_mode")
            if isinstance(verdict, PermissionDecision) and verdict.behavior in {"allow", "ask", "deny"}:
                if not verdict.layer:
                    return PermissionDecision(
                        verdict.behavior,
                        verdict.reason,
                        verdict.rule,
                        verdict.source or "auto_mode",
                        requires_human=verdict.requires_human,
                        layer="auto_mode",
                    )
                return verdict
            return PermissionDecision("ask", "auto mode classifier returned no decision", layer="auto_mode")
        if resolved is CodePermissionMode.DONT_ASK:
            return PermissionDecision("deny", "dontAsk denies anything that would prompt", layer="dont_ask")
        return PermissionDecision("ask", "default mode asks before side effects", layer="default_ask")
