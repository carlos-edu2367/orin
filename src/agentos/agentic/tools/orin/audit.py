"""Audit, conversation-grant lookup, file diagnostics, mutation tracking, and post-compact rehydration mixins."""
from __future__ import annotations

from contextlib import contextmanager
import logging
import os
from pathlib import Path
import shlex
import subprocess
import time
from typing import Any, Callable, Iterator, Literal, Mapping

from agentos.agentic.diagnostics import (
    changed_line_ranges,
    file_diagnostic_command,
    parse_file_diagnostics,
    summarize_diagnostics,
)
from agentos.agentic.tools._shared import (
    AgentToolError,
    DIAGNOSTIC_DEBOUNCE_SECONDS,
    DIAGNOSTIC_TIMEOUT_SECONDS,
    MAX_FILE_DIAGNOSTIC_CHARS,
    MAX_TOOL_RESULT_CHARS,
    ToolOutcome,
    _bounded,
    is_verification_command,
)
from agentos.agentic.tools.files import UNREWINDABLE_NOTE
from agentos.permissions.outcomes import (
    PermissionOutcomeCode,
    model_message,
    person_label,
)

logger = logging.getLogger(__name__)


class ToolAuditMixin:
    """Two-line attempt audit, conversation grants, mutation tracking, diagnostics, and compaction enrichment."""

    def _active_conversation_grants(self) -> tuple[Any, ...]:
        store = getattr(self, "_conversation_grant_store", None)
        if store is None or not self.conversation_id or not hasattr(store, "list_for_conversation"):
            return ()
        try:
            return tuple(store.list_for_conversation(self.conversation_id))
        except Exception:
            return ()

    def _record_attempt_decision(
        self,
        *,
        attempt_id: str,
        tool_name: str,
        decision: str,
        layer: str = "",
        rule: str | None = None,
        reason: str = "",
        channel: str | None = None,
        actor_id: str | None = None,
        actor_kind: str | None = None,
        request_id: str | None = None,
        invocation_id: str | None = None,
    ) -> None:
        sink = getattr(self, "_tool_activity_sink", None)
        if sink is None or not hasattr(sink, "record_attempt_decision"):
            return
        try:
            ctx_agent = self._agent_id or str(self._lifecycle_context.get("agent_id") or "").strip() or "main"
            sink.record_attempt_decision(
                attempt_id=attempt_id,
                tool_name=tool_name,
                decision=decision,
                layer=layer,
                rule=rule,
                reason=reason,
                channel=channel,
                actor_id=actor_id,
                actor_kind=actor_kind,
                request_id=request_id,
                conversation_id=self.conversation_id,
                turn_id=self.turn_id,
                initiator_kind=self._initiator_kind,
                user_id=self._user_id,
                workspace_id=str(getattr(self.workspace, "workspace_id", None) or "") or None,
                agent_id=ctx_agent,
                execution_id=self._execution_id,
                correlation_id=self._correlation_id,
                invocation_id=invocation_id,
            )
        except Exception:
            pass

    def _record_attempt_outcome(
        self,
        *,
        attempt_id: str,
        tool_name: str,
        outcome: str,
        error_code: str | None = None,
        summary: str | None = None,
        duration_ms: int | None = None,
        invocation_id: str | None = None,
    ) -> None:
        sink = getattr(self, "_tool_activity_sink", None)
        if sink is None or not hasattr(sink, "record_attempt_outcome"):
            return
        try:
            ctx_agent = self._agent_id or str(self._lifecycle_context.get("agent_id") or "").strip() or "main"
            sink.record_attempt_outcome(
                attempt_id=attempt_id,
                tool_name=tool_name,
                outcome=outcome,
                error_code=error_code,
                summary=summary,
                duration_ms=duration_ms,
                conversation_id=self.conversation_id,
                turn_id=self.turn_id,
                initiator_kind=self._initiator_kind,
                user_id=self._user_id,
                workspace_id=str(getattr(self.workspace, "workspace_id", None) or "") or None,
                agent_id=ctx_agent,
                execution_id=self._execution_id,
                correlation_id=self._correlation_id,
                invocation_id=invocation_id,
            )
        except Exception:
            pass

    def _emit_permission_resolved(
        self,
        *,
        attempt_id: str,
        tool_name: str,
        decision: str,
        channel: str,
        layer: str = "",
        rule: str | None = None,
        reason: str = "",
        actor_id: str | None = None,
        actor_kind: str = "system",
        request_id: str | None = None,
    ) -> None:
        payload = {
            "request_id": request_id,
            "tool_name": tool_name,
            "decision": decision,
            "channel": channel,
            "actor_id": actor_id,
            "actor_kind": actor_kind,
            "rule": rule,
            "layer": layer,
            "attempt_id": attempt_id,
            "initiator_kind": self._initiator_kind,
            "reason": reason,
        }
        cb = getattr(self, "_on_permission_resolved", None)
        if callable(cb):
            try:
                cb(payload)
                return
            except Exception:
                pass
        chat_store = getattr(self, "_chat_store", None)
        if chat_store is not None and hasattr(chat_store, "record_permission_resolved") and self.conversation_id:
            try:
                chat_store.record_permission_resolved(
                    conversation_id=self.conversation_id,
                    turn_id=self.turn_id,
                    request_id=request_id,
                    tool_name=tool_name,
                    decision=decision,
                    channel=channel,
                    actor_id=actor_id,
                    actor_kind=actor_kind,
                    rule=rule,
                    layer=layer,
                    attempt_id=attempt_id,
                    initiator_kind=self._initiator_kind,
                    reason=reason,
                    user_id=self._user_id,
                    execution_id=self._execution_id,
                    agent_id=self._agent_id,
                )
            except Exception:
                pass

    # Where an action the person's authority let run without a card is recorded in the activity: the session sets it to
    # ``(event_name, summary, payload, agent_id)``; None records nothing.
    _on_authority_action: Callable[[str, str, dict[str, Any], str | None], None] | None = None

    @property
    def person_authority(self) -> bool:
        """True when the mode is full autonomy and the authority behind this toolset is the person's (not Pulse, a
        model-made schedule, a pipeline step, or a subagent of a turn without it). Read live: the mode can change."""
        from agentos.permissions.authority import has_person_authority

        return has_person_authority(
            self._permission_mode,
            self._initiator_kind,
            inherited=self._authority_inherited,
            schedule_full_autonomy=self._schedule_full_autonomy,
        )

    def _audit_lifted_gate(self, tool_name: str, decision: Any) -> None:
        """Record an allow that the person's authority made possible by lifting a gate that otherwise needs a human."""
        gate = str(getattr(decision, "authority_note", "") or "")
        if decision.behavior != "allow" or not gate:
            return
        what = "Ferramenta MCP destrutiva" if gate == "destructive_hint" else "Ação que exige um humano"
        self._audit_authority_action(
            "permission.authority_action",
            f"{what} executada sem confirmação (Sem restrições): {tool_name}",
            {"tool_name": tool_name, "gate": gate, "kind": gate},
        )

    def _audit_authority_action(self, event: str, summary: str, payload: Mapping[str, Any] | None = None) -> None:
        """Record, visibly in the conversation's activity, something the person's authority let run without a card.

        ``event`` is ``permission.production_action`` (shell: deploy, publish, push, ...) or
        ``permission.authority_action`` (everything else: destructive MCP tools, forget_memory, plugins, skills,
        previews, session proposals). Labels only: a caller never passes a command's arguments or a secret, and the
        payload is redacted again here.
        """
        sink = getattr(self, "_on_authority_action", None)
        if not callable(sink):
            return
        from agentos.redaction import redact_text, redact_value

        data = redact_value({
            **dict(payload or {}),
            "granted_by": "person",
            "initiator_kind": self._initiator_kind,
            "permission_mode": getattr(self._permission_mode, "value", str(self._permission_mode)),
        })
        try:
            sink(event, redact_text(str(summary))[:400], data if isinstance(data, dict) else {}, self._agent_id)
        except Exception:  # noqa: BLE001 - the audit never stops the action it describes
            pass

    def _should_deny_non_interactive_ask(self, *, requires_human: bool = False) -> bool:
        """Single decision point: convert any 'ask' into immediate deny when the turn cannot prompt (R-23)."""
        if self._interactive_permissions:
            return False
        return bool(requires_human) or not self._non_interactive_ask_allowed

    def set_turn_tainted(self, value: bool) -> None:
        self._turn_tainted = bool(value)

    def _decide_permission(
        self,
        broker_tool_name: str,
        broker_args: Mapping[str, Any],
        definition: Any,
    ) -> Any:
        common = dict(
            plan_mode_active=self._plan_mode_active,
            extra_allow=self.skill_grants(),
            tool_hints=definition.policy_hints,
            initiator_kind=self._initiator_kind,
            conversation_grants=self._active_conversation_grants(),
            conversation_id=self.conversation_id,
            person_authority=self.person_authority,
        )
        try:
            return self._permission_broker.decide(
                broker_tool_name,
                broker_args,
                self._permission_mode,
                turn_tainted=self._turn_tainted,
                taint_policy=self._taint_policy,
                policy_tags=definition.policy_tags,
                requires_human=bool(getattr(definition, "requires_human", False)),
                **common,
            )
        except TypeError:
            return self._permission_broker.decide(
                broker_tool_name,
                broker_args,
                self._permission_mode,
                **common,
            )

    def _permission_refusal_outcome(
        self,
        code: PermissionOutcomeCode,
        tool_name: str,
        tool_kind: str,
        *,
        reason: str | None = None,
        hint: str | None = None,
        extra_payload: Mapping[str, Any] | None = None,
    ) -> ToolOutcome:
        payload: dict[str, Any] = {"tool_kind": tool_kind, "code_mode": bool(self._code_mode_active)}
        if extra_payload:
            payload.update(extra_payload)
        return ToolOutcome(
            "failed",
            person_label(code),
            model_message(code, tool_name=tool_name, reason=reason, hint=hint),
            payload,
            code.value,
        )

    def _non_interactive_ask_refusal(
        self,
        tool_name: str,
        tool_kind: str,
        reason: str = "",
        *,
        requires_human: bool = False,
    ) -> ToolOutcome:
        """Build the canonical immediate-deny ToolOutcome for an 'ask' in a non-interactive turn (R-23, R-64)."""
        clean_reason = str(reason or "").strip()
        hint = (
            None
            if requires_human
            else 'Allow it with a permissions.allow rule, or set permissions.nonInteractiveAsk to "allow" in your user settings.'
        )
        return self._permission_refusal_outcome(
            PermissionOutcomeCode.PERMISSION_DENIED_NON_INTERACTIVE,
            tool_name,
            tool_kind,
            reason=clean_reason or None,
            hint=hint,
        )

    def _with_file_diagnostic(self, outcome: ToolOutcome, arguments: Mapping[str, Any]) -> ToolOutcome:
        """Append a fast, single-file lint/typecheck result to a write's own output."""
        if not self._enable_terminal:
            return outcome
        path = str(outcome.payload.get("path") or arguments.get("path") or "")
        if not path:
            return outcome
        import sys

        at_mod = sys.modules.get("agentos.agentic.agent_tools")
        diag_cmd_fn = getattr(at_mod, "file_diagnostic_command", file_diagnostic_command) if at_mod is not None else file_diagnostic_command
        run_fn = getattr(getattr(at_mod, "subprocess", subprocess), "run", subprocess.run) if at_mod is not None else subprocess.run
        spec = diag_cmd_fn(path, project_root=self.workspace.root)
        if spec is None:
            return outcome
        now = time.monotonic()
        last = self._diagnosed_at.get(path)
        if last is not None and now - last < DIAGNOSTIC_DEBOUNCE_SECONDS:
            return outcome
        self._diagnosed_at[path] = now
        argv = getattr(spec, "argv", ())
        if argv:
            cmd_arg: list[str] = list(argv)
        else:
            cmd_str = spec.command if hasattr(spec, "command") else str(spec)
            cmd_arg = shlex.split(cmd_str, posix=(os.name != "nt"))
        from agentos.agentic.tools.shell.env import agent_process_environment

        fmt = getattr(spec, "format", "ruff_json")
        sandbox_runner = getattr(self, "_sandbox_runner", None)
        stdout_text = ""
        try:
            if sandbox_runner is not None:
                from agentos.sandbox import SandboxLimits, SandboxSpawnSpec

                mapped_argv: list[str] = []
                map_fn = getattr(sandbox_runner, "host_to_sandbox_path", None)
                for part in cmd_arg:
                    if callable(map_fn) and isinstance(part, str) and (os.path.isabs(part) or Path(part).is_absolute()):
                        try:
                            mapped_argv.append(map_fn(part))
                            continue
                        except Exception:
                            pass
                    mapped_argv.append(str(part))
                sbx_spec = SandboxSpawnSpec(
                    user_id=str(
                        getattr(sandbox_runner, "user_id", None)
                        or getattr(self, "_user_id", None)
                        or "unknown"
                    ),
                    argv=tuple(mapped_argv) if mapped_argv else ("/bin/sh", "-lc", str(spec)),
                    cwd_host=Path(self.workspace.root),
                    env={"PYTHONIOENCODING": "utf-8", "NO_COLOR": "1"},
                    limits=SandboxLimits(timeout_seconds=float(DIAGNOSTIC_TIMEOUT_SECONDS)),
                )
                proc = sandbox_runner.spawn(
                    sbx_spec,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                try:
                    out_raw, _ = proc.communicate(timeout=DIAGNOSTIC_TIMEOUT_SECONDS)
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                        proc.communicate(timeout=1)
                    except Exception:
                        pass
                    return outcome
                stdout_text = (
                    out_raw.decode("utf-8", errors="replace")
                    if isinstance(out_raw, bytes)
                    else str(out_raw or "")
                )
            else:
                completed = run_fn(
                    cmd_arg, shell=False, cwd=str(self.workspace.root), capture_output=True, text=True,
                    timeout=DIAGNOSTIC_TIMEOUT_SECONDS, encoding="utf-8", errors="replace",
                    env=agent_process_environment(),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                )
                stdout_text = completed.stdout or ""
        except (OSError, subprocess.SubprocessError):
            return outcome
        diags = parse_file_diagnostics(fmt, stdout_text)
        if diags is None:
            return outcome
        summary = summarize_diagnostics(diags, changed_line_ranges(outcome.payload))
        if summary is None:
            return outcome
        return ToolOutcome(
            outcome.status, outcome.summary,
            f"{outcome.content}\n\n{summary[:MAX_FILE_DIAGNOSTIC_CHARS]}",
            outcome.payload, outcome.error_code, outcome.images, outcome.data,
        )

    @staticmethod
    def _is_verification_command(command_str: str) -> bool:
        return is_verification_command(command_str)

    def _normalize_tracked_path(self, raw_path: str) -> str:
        text = str(raw_path or "").strip()
        if not text:
            return ""
        root = getattr(getattr(self, "workspace", None), "root", None)
        if root is not None:
            try:
                root_resolved = Path(root).resolve()
                cand = Path(text)
                if cand.is_absolute():
                    return cand.resolve().relative_to(root_resolved).as_posix()
                if ".." in cand.parts:
                    return (root_resolved / cand).resolve().relative_to(root_resolved).as_posix()
            except ValueError:
                pass
        clean = text.replace("\\", "/")
        while clean.startswith(("./", "/")):
            clean = clean[2:] if clean.startswith("./") else clean[1:]
        return clean

    def _record_changed_paths(self, artifacts: Any) -> bool:
        ignored_prefixes = (
            ".orin/", ".git/", "uploads/", "shots/", "screenshots/",
            "test-results/", "playwright-report/", "coverage/", "browser-captures/",
        )
        changed_any = False
        if isinstance(artifacts, (list, tuple, set)):
            for item in artifacts:
                raw = item.get("path") if isinstance(item, Mapping) else item if isinstance(item, str) else None
                path = self._normalize_tracked_path(raw) if isinstance(raw, str) else ""
                if path and not path.startswith(ignored_prefixes):
                    self._changed_paths.add(path)
                    changed_any = True
        return changed_any

    def _observe_mutation_outcome(self, name: str, arguments: Mapping[str, Any], outcome: ToolOutcome) -> None:
        """Track workspace changes, and, in Code mode, the checks run against them."""
        if outcome.status != "succeeded":
            return
        self._tool_calls_count += 1
        self._turn_tool_history.append({
            "tool_name": name,
            "url": arguments.get("url"),
            "query": arguments.get("query"),
            "path": arguments.get("path") or arguments.get("file_path") or arguments.get("notebook_path"),
            "command": arguments.get("command"),
        })
        payload = outcome.payload or {}
        if name in {"write_file", "edit_file", "notebook_edit"}:
            artifacts = payload.get("artifacts")
            art_path = (
                artifacts[0].get("path")
                if isinstance(artifacts, (list, tuple)) and artifacts and isinstance(artifacts[0], Mapping)
                else None
            )
            raw_p = str(art_path or payload.get("path") or arguments.get("path") or arguments.get("file_path") or arguments.get("notebook_path") or "")
            path = self._normalize_tracked_path(raw_p)
            if path and not path.startswith((".orin/", "uploads/")):
                self._changed_paths.add(path)
                self._change_events += 1
                self._code_mode_verified = False
            return
        if name == "verify_project":
            if self._code_mode_active and not payload.get("scaffold"):
                steps = payload.get("steps")
                if (
                    payload.get("all_passed") is True
                    and isinstance(steps, list)
                    and any(item.get("ran") for item in steps if isinstance(item, Mapping))
                ):
                    self._code_mode_verified = True
            artifacts = payload.get("artifacts")
            if self._record_changed_paths(artifacts):
                self._change_events += 1
                self._code_mode_verified = False
            return
        if name not in {"run_command", "powershell"}:
            return
        artifacts = payload.get("artifacts")
        changed_any = self._record_changed_paths(artifacts)
        if bool(payload.get("failed")) or payload.get("exit_code") != 0:
            if changed_any:
                self._change_events += 1
                self._code_mode_verified = False
            return
        command_str = str(arguments.get("command") or payload.get("command") or "").strip()
        is_verif = self._is_verification_command(command_str)
        if is_verif and payload.get("exit_code") == 0:
            self._code_mode_verified = True
        elif changed_any:
            self._change_events += 1
            self._code_mode_verified = False

    def change_events(self) -> int:
        return self._change_events

    def changed_paths(self) -> tuple[str, ...]:
        return tuple(sorted(self._changed_paths))

    def code_verification_status(self) -> Literal["verified", "unverified", "not_applicable"]:
        if not self._code_mode_active or not self._changed_paths:
            return "not_applicable"
        return "verified" if self._code_mode_verified else "unverified"

    def _finalize_outcome(self, outcome: ToolOutcome, kind: str, *, limit: int = MAX_TOOL_RESULT_CHARS, tool_name: str = "tool") -> ToolOutcome:
        payload = dict(outcome.payload or {})
        payload.setdefault("tool_kind", kind)
        raw_content = str(outcome.content or "")
        content, truncated = _bounded(raw_content, limit)
        if truncated:
            saved_path = self._persist_truncated_output(tool_name, raw_content)
            if saved_path:
                payload["full_output_path"] = saved_path
            saved_hint = f" Full output saved to {saved_path}." if saved_path else ""
            notice = (
                f"\n\n[output truncated at {limit} characters —{saved_hint} "
                "narrow the request instead of repeating it: use read_file with offset/limit, "
                "search_files with a tighter pattern, or a command that prints less]"
            )
            content, _ = _bounded(raw_content, max(0, limit - len(notice)))
            content += notice
            payload["truncated"] = True
        return ToolOutcome(
            outcome.status,
            str(outcome.summary or "tool completed")[:240],
            content,
            payload,
            outcome.error_code,
            list(outcome.images or []),
            dict(outcome.data or {}),
        )

    def _has_checkpoint_snapshot(self, turn_id: str, path: str) -> bool:
        has_fn = getattr(self._checkpoint_store, "has_snapshot", None)
        if callable(has_fn):
            return bool(has_fn(turn_id, path))
        get_fn = getattr(self._checkpoint_store, "get_checkpoint", None)
        if not callable(get_fn):
            return False
        cp = get_fn(turn_id)
        if not isinstance(cp, Mapping):
            return False
        files_by_path = cp.get("files_by_path")
        if not isinstance(files_by_path, Mapping):
            return False
        try:
            rel = self.workspace.resolve(path).relative_to(self.workspace.root).as_posix()
        except Exception:  # noqa: BLE001
            rel = str(path or "").replace("\\", "/").lstrip("./")
        return rel in files_by_path

    def _forget_checkpoint_snapshot(self, turn_id: str, path: str) -> None:
        forget_fn = getattr(self._checkpoint_store, "forget_snapshot", None)
        if not callable(forget_fn):
            return
        try:
            forget_fn(turn_id, path)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Could not clean up newly created checkpoint snapshot for %s (turn_id=%s): %s",
                path,
                turn_id,
                exc,
            )

    def _snapshot_before_write_with_status(self, path: str) -> tuple[str, bool]:
        turn_id = self.turn_id or "turn-default"
        try:
            had_checkpoint = self._has_checkpoint_snapshot(turn_id, path)
            cp_entry = self._checkpoint_store.snapshot_before_write(turn_id, path)
        except AgentToolError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Pre-write checkpoint backup failed for %s (turn_id=%s): %s",
                path,
                turn_id,
                exc,
            )
            raise AgentToolError(
                f"Could not save pre-write checkpoint backup for '{path}', so nothing was changed ({exc}).",
                error_code="CHECKPOINT_SNAPSHOT_FAILED",
            ) from exc
        checkpoint_added = not had_checkpoint and cp_entry is not None
        history = self._file_history
        if history is None or not self._history_message_id:
            return "", checkpoint_added
        try:
            target = self.workspace.resolve(path)
        except Exception:  # noqa: BLE001
            return "", checkpoint_added
        try:
            entry = history.snapshot_before_write(self._history_message_id, target, turn_id=self.turn_id or "")
        except AgentToolError:
            if checkpoint_added:
                self._forget_checkpoint_snapshot(turn_id, path)
            raise
        except Exception as exc:  # noqa: BLE001
            if checkpoint_added:
                self._forget_checkpoint_snapshot(turn_id, path)
            logger.warning(
                "Pre-write file history backup failed for %s (message_id=%s): %s",
                path,
                self._history_message_id,
                exc,
            )
            raise AgentToolError(
                f"Could not copy '{path}' to file history before writing, so nothing was changed ({exc}).",
                error_code="FILE_HISTORY_SNAPSHOT_FAILED",
            ) from exc
        except BaseException:
            if checkpoint_added:
                self._forget_checkpoint_snapshot(turn_id, path)
            raise
        if entry is None:
            if checkpoint_added:
                self._forget_checkpoint_snapshot(turn_id, path)
            raise AgentToolError(
                "this file could not be copied to its file history, so nothing was changed; try again.",
                error_code="FILE_HISTORY_SNAPSHOT_FAILED",
            )
        if entry.get("too_large"):
            return UNREWINDABLE_NOTE, checkpoint_added
        return "", checkpoint_added

    def _snapshot_before_write(self, path: str) -> str:
        note, _checkpoint_added = self._snapshot_before_write_with_status(path)
        return note

    @contextmanager
    def _recorded_write(self, path: str) -> Iterator[str]:
        turn_id = self.turn_id or "turn-default"
        history = self._file_history
        target: Path | None = None
        if history is not None and self._history_message_id:
            try:
                target = self.workspace.resolve(path)
            except Exception:  # noqa: BLE001
                target = None
        history_added = False
        if target is not None and history is not None:
            try:
                history_added = not history.has_snapshot(self._history_message_id, target)
            except AgentToolError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Pre-write file history lookup failed for %s (message_id=%s): %s",
                    path,
                    self._history_message_id,
                    exc,
                )
                raise AgentToolError(
                    f"Could not inspect file history for '{path}' before writing, so nothing was changed ({exc}).",
                    error_code="FILE_HISTORY_SNAPSHOT_FAILED",
                ) from exc
        note, checkpoint_added = self._snapshot_before_write_with_status(path)
        try:
            yield note
        except BaseException:
            if checkpoint_added:
                self._forget_checkpoint_snapshot(turn_id, path)
            if history_added and history is not None and target is not None:
                try:
                    history.forget_snapshot(self._history_message_id, target)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Could not clean up newly created file history snapshot for %s (message_id=%s): %s",
                        path,
                        self._history_message_id,
                        exc,
                    )
            raise

    def rewind_turn(self, turn_id: str | None = None) -> dict[str, Any]:
        return self._checkpoint_store.rewind_turn(str(turn_id or self.turn_id or "turn-default"))

    def post_compact_enrichment(self) -> str:
        sections: list[str] = []
        with self._read_file_lock:
            read_items = list(self._read_file_state.items())
        if read_items:
            recent = sorted(
                read_items,
                key=lambda item: (item[1].read_seq, item[1].mtime_ns),
                reverse=True,
            )[:5]
            file_blocks: list[str] = []
            for rel_path, _record in recent:
                try:
                    content, _ = self.workspace.read_text(rel_path)
                except Exception:
                    continue
                snippet = content[:3000]
                if len(content) > 3000:
                    snippet += "\n... [truncated for post-compact re-hydration]"
                file_blocks.append(f"#### `{rel_path}`\n```\n{snippet}\n```")
            if file_blocks:
                sections.append("### Recently Accessed Files (Re-hydrated)\n" + "\n\n".join(file_blocks))
        if self._todos:
            todo_lines: list[str] = []
            for item in self._todos:
                status = item.get("status", "pending")
                marker = "[x]" if status == "completed" else "[~]" if status == "in_progress" else "[ ]"
                active = f" ({item['active_form']})" if status == "in_progress" and item.get("active_form") else ""
                todo_lines.append(f"- {marker} {item.get('id', '')}: {item.get('content', '')}{active}")
            sections.append("### Current Todo List\n" + "\n".join(todo_lines))
        working_state = self._working_state_section()
        if working_state:
            sections.append(working_state)
        try:
            plans_dir = self.workspace.root / ".orin" / "plans"
            plan_files = (
                sorted(f".orin/plans/{p.name}" for p in plans_dir.glob("*.md") if p.is_file())
                if plans_dir.is_dir()
                else []
            )
        except Exception:
            plan_files = []
        if plan_files:
            plan_path = max(plan_files, key=lambda rel: (self.workspace.root / rel).stat().st_mtime_ns)
            try:
                plan_text, _ = self.workspace.read_text(plan_path)
                if plan_text.strip():
                    sections.append(f"### Active Plan (`{plan_path}`)\n{plan_text[:2000]}")
            except Exception:
                pass
        return "\n\n".join(sections)


__all__ = ["ToolAuditMixin"]
