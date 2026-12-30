"""Tasks tools: methods of AgentToolset that live in their own module (W4 split)."""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Mapping, Literal

from pydantic import BaseModel, ConfigDict, Field

from agentos.agentic.workspace import WorkspaceError
from agentos.process_identity import kill_verified
from agentos.agentic.tools._shared import (
    AgentToolError,
    MAX_PROCESS_LOG_TAIL_CHARS,
    ToolOutcome,
    _DEV_SERVER_CMD_RE,
    _SERVER_READY_RE,
    _process_is_running,
    _terminate_pid,
    _schema,
    is_verification_command,
    poll_background_popen,
    terminate_background_job,
)
from agentos.agentic.tools.spec import ToolSpec, ToolInput


# A process that is meant to keep running (a server, a watcher) is never waited for at the end of a turn.
_LONG_LIVED_CMD_RE = re.compile(r"(--watch\b|\s-w\b|\bwatch\b|\bnodemon\b|tail\s+-f\b|Get-Content\b.*-Wait\b|\bserve\b)", re.IGNORECASE)
_TUNNEL_OR_REMOTE_DISPLAY_CMD_RE = re.compile(
    r"(?:"
    r"\b(?:websockify|novnc(?:_proxy|_server)?|x11vnc|vncserver|tigervnc(?:server)?|xtigervnc|sshuttle|localtunnel)\b|"
    r"\bxvfb\b(?!-run\b)|"
    r"\bcloudflared(?:\.exe)?\s+(?:[^\n;&|]*\s)?tunnel\b(?!\s+(?:list|info|login|create|delete|cleanup|route)\b)|"
    r"\bngrok(?:\.exe)?\b(?!\s+(?:version|--version|-v|help|--help|config|update|completion)\b)|"
    r"\blt(?:\.cmd)?\s+(?:[^\n;&|]*\s)?(?:--port|-p)\b|"
    r"\bchisel(?:\.exe)?\b(?!\s+(?:--version|--help)\b)|"
    r"\bfrpc(?:\.exe)?\b(?!\s+(?:--version|-v|--help|-h)\b)"
    r")",
    re.IGNORECASE,
)
_SSH_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_SSH_BINARIES = frozenset({"ssh", "ssh.exe", "autossh", "autossh.exe"})
_SSH_SHELL_WRAPPERS = frozenset({"sh", "sh.exe", "bash", "bash.exe", "zsh", "dash", "pwsh", "pwsh.exe", "powershell", "powershell.exe"})
_SSH_TRANSPARENT_WRAPPERS = frozenset({"nohup", "exec", "setsid", "command", "time", "env", "sudo", "stdbuf"})
_SSH_TUNNEL_FLAGS = frozenset({"N", "L", "R", "D"})
_SSH_VALUE_FLAGS = frozenset("BbcEeFIiJlmOopQSWw")
_AUTOSSH_VALUE_FLAGS = _SSH_VALUE_FLAGS | frozenset({"M"})


def _split_shell_segments(command: str) -> list[list[str]]:
    """Split a shell command into pipeline/list segments while preserving quotes and Windows paths."""
    segments: list[list[str]] = []
    current_seg: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    n = len(command)

    def _flush_token() -> None:
        if buf:
            current_seg.append("".join(buf))
            buf.clear()

    def _flush_segment() -> None:
        _flush_token()
        if current_seg:
            segments.append(list(current_seg))
            current_seg.clear()

    while i < n:
        ch = command[i]
        if quote is not None:
            if ch == quote:
                quote = None
            elif quote == '"' and ch == "\\" and i + 1 < n and command[i + 1] in ('"', "\\"):
                buf.append(command[i + 1])
                i += 2
                continue
            else:
                buf.append(ch)
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch in (" ", "\t"):
            _flush_token()
            i += 1
            continue
        if ch in ("\n", "\r", ";"):
            _flush_segment()
            i += 1
            continue
        if ch == "|":
            _flush_segment()
            i += 2 if i + 1 < n and command[i + 1] == "|" else 1
            continue
        if ch == "&":
            # Keep redirections like 2>&1 or >&2 inside the token instead of splitting.
            prev_ch = command[i - 1] if i > 0 else ""
            if prev_ch in (">", "<"):
                buf.append(ch)
                i += 1
                continue
            _flush_segment()
            i += 2 if i + 1 < n and command[i + 1] == "&" else 1
            continue
        buf.append(ch)
        i += 1
    _flush_segment()
    return segments


def _command_basename(token: str) -> str:
    clean = token.strip().replace("\\", "/")
    if "/" in clean:
        clean = clean.rsplit("/", 1)[-1]
    return clean.lower()


def _is_ssh_tunnel_command(command: str, *, _depth: int = 0) -> bool:
    """True when ``command`` invokes ssh/ssh.exe/autossh with tunnel flags (-N/-L/-R/-D) before the host."""
    if _depth > 1 or not command:
        return False
    for tokens in _split_shell_segments(command):
        idx = 0
        while idx < len(tokens):
            tok = tokens[idx]
            if _SSH_ENV_ASSIGN_RE.match(tok):
                idx += 1
                continue
            base = _command_basename(tok)
            if base in _SSH_TRANSPARENT_WRAPPERS:
                idx += 1
                while idx < len(tokens) and (tokens[idx].startswith("-") or _SSH_ENV_ASSIGN_RE.match(tokens[idx])):
                    idx += 1
                continue
            break
        if idx >= len(tokens):
            continue
        base = _command_basename(tokens[idx])
        if base in _SSH_SHELL_WRAPPERS:
            rest = tokens[idx + 1 :]
            for pos, arg in enumerate(rest):
                low = arg.lower()
                if low in {"-c", "-lc", "-command", "/c"} and pos + 1 < len(rest):
                    if _is_ssh_tunnel_command(rest[pos + 1], _depth=_depth + 1):
                        return True
                    break
            continue
        if base not in _SSH_BINARIES:
            continue
        value_flags = _AUTOSSH_VALUE_FLAGS if base.startswith("autossh") else _SSH_VALUE_FLAGS
        arg_idx = idx + 1
        while arg_idx < len(tokens):
            arg = tokens[arg_idx]
            if arg == "--" or not arg.startswith("-") or arg == "-":
                break  # destination host reached; everything after is the remote command
            if arg.startswith("--"):
                arg_idx += 1
                continue
            flags = arg[1:]
            consume_next = False
            for pos, flag in enumerate(flags):
                if flag in _SSH_TUNNEL_FLAGS:
                    return True
                if flag in value_flags:
                    if pos == len(flags) - 1:
                        consume_next = True
                    break  # remainder of this token is the option value, not flags
            arg_idx += 2 if consume_next else 1
    return False


_EXPLICIT_BG_PYTHON_SERVER_RE = re.compile(
    r"\b(?:python(?:\d+(?:\.\d+)?)?|py)(?:\.exe)?\s+(?:-\S++\s++)*+(?:[\w./\\-]*?(?:server|app|main|manage|run|wsgi|asgi)\.py)\b",
    re.IGNORECASE,
)
_EXPLICIT_BG_INTERACTIVE_CMD_RE = re.compile(
    r"(?:"
    r"\bauth\s+(?:application-default\s+)?login\b|"
    r"\b(?:claude|gh|gcloud|az|aws(?:\s+sso)?|codex|agy|antigravity|"
    r"npm|yarn|pnpm|docker|podman|heroku|vercel|netlify|fly(?:ctl)?|"
    r"railway|stripe|supabase|firebase|wrangler|huggingface-cli|hf|"
    r"tailscale|cloudflared|ngrok)\s+(?:auth\s+)?login\b|"
    r"\bkubectl\s+port-forward\b|"
    r"\btailscale\s+(?:up|funnel|serve)\b|"
    r"\bdocker(?:\s+compose|-compose)\s+up\b(?![^\n;&|]*(?:\s-d\b|\s--detach\b))|"
    r"\b(?:docker(?:\s+compose|-compose)?|kubectl)\s+logs\s+(?:[^\n;&|]*\s)?(?:-f|--follow)\b"
    r")",
    re.IGNORECASE,
)
_EXPLICIT_BG_INTERACTIVE_DESC_RE = re.compile(
    r"\b(?:oauth2?|auth\s+login|cli\s+login|login\s+flow|device[- ]code|port[- ]forward|ssh\s+tunnel)\b",
    re.IGNORECASE,
)
MAX_PROCESS_WAIT_SECONDS = 600
PROCESS_NOTICE_TAIL_CHARS = 1_500


class ShellTaskTools:
    """Mixed into ``AgentToolset``; ``self`` is the toolset."""

    def _background_entry(self, pid: int) -> Mapping[str, Any] | None:
        for entry in self._background_shells.values():
            if isinstance(entry, Mapping) and entry.get("pid") == pid:
                return entry
        return None

    def _background_status(self, pid: int) -> tuple[bool, int | None]:
        """(running, exit code). The ``Popen`` this toolset kept answers both, cheaply and without losing the code.

        Without it (a process from an earlier run) only liveness is known, from the pid.
        """
        entry = self._background_entry(pid)
        process = entry.get("process") if entry is not None else None
        if process is not None and hasattr(process, "poll"):
            try:
                code = process.poll()
            except Exception:  # noqa: BLE001 - fall back to the pid check
                code = None
            else:
                return code is None, code
        polled = poll_background_popen(pid)
        if polled is not None:
            return polled
        return _process_is_running(pid), None

    def _background_log_text(self, log_path: str) -> str:
        if not log_path:
            return ""
        try:
            content, _ = self.workspace.read_text(log_path)
        except WorkspaceError:
            return ""
        return content

    def _is_long_lived(self, entry: Mapping[str, Any]) -> bool:
        """A server, watcher, tunnel, or interactive auth flow meant to keep running; a turn does not wait for one."""
        if entry.get("backgrounded_by_tool_cap") or entry.get("backgrounded_by_time"):
            return False  # a foreground job that outgrew one tool call: it is meant to finish
        command = str(entry.get("command") or "")
        if (
            entry.get("detected_url")
            or _DEV_SERVER_CMD_RE.search(command)
            or _LONG_LIVED_CMD_RE.search(command)
            or _is_ssh_tunnel_command(command)
            or (not is_verification_command(command) and _TUNNEL_OR_REMOTE_DISPLAY_CMD_RE.search(command))
        ):
            return True
        if not entry.get("auto_backgrounded"):
            if _EXPLICIT_BG_PYTHON_SERVER_RE.search(command) or _EXPLICIT_BG_INTERACTIVE_CMD_RE.search(command):
                return True
            description = str(entry.get("description") or "")
            if (
                description
                and not is_verification_command(command)
                and _EXPLICIT_BG_INTERACTIVE_DESC_RE.search(description)
            ):
                return True
        return bool(_SERVER_READY_RE.search(self._background_log_text(str(entry.get("log_path") or ""))[-8_000:]))

    def awaited_background_processes(self) -> list[dict[str, Any]]:
        """This turn's background jobs that are still running and meant to finish (not servers or watchers)."""
        rows: list[dict[str, Any]] = []
        for pid in sorted(getattr(self, "_turn_background_pids", ()) or ()):
            entry = self._background_entry(pid)
            if entry is None or entry.get("status") == "stopped" or self._is_long_lived(entry):
                continue
            running, _ = self._background_status(pid)
            if running:
                rows.append({
                    "pid": pid,
                    "label": str(entry.get("description") or entry.get("command") or "")[:80],
                    "auto_backgrounded": bool(entry.get("auto_backgrounded")),
                })
        return rows

    def _finished_unnotified_pids(self) -> list[int]:
        finished: list[int] = []
        for pid in sorted(getattr(self, "_turn_background_pids", ()) or ()):
            if pid in self._notified_exited_pids:
                continue
            entry = self._background_entry(pid)
            if entry is None or entry.get("status") == "stopped":
                continue
            running, _ = self._background_status(pid)
            if not running:
                finished.append(pid)
        return finished

    def _emit_wait_progress(self, pid: int, output_tail: str) -> None:
        """While a wait is blocked, the log tail is the progress the UI shows (and keeps the turn from looking idle)."""
        callback = getattr(self, "_on_tool_progress", None)
        if not callable(callback) or not output_tail:
            return
        payload = {
            "tool_name": "read_process_output", "tool_kind": "terminal",
            "invocation_id": getattr(self, "_active_invocation_id", None) or "",
            "pid": pid, "output_tail": output_tail,
        }
        try:
            callback("read_process_output", f"Aguardando o processo {pid}", payload)
        except Exception:  # noqa: BLE001 - progress is best effort
            pass

    def has_finished_background_process(self) -> bool:
        return bool(self._finished_unnotified_pids())

    def _mark_exit_notified(self, pid: int) -> None:
        self._notified_exited_pids.add(pid)
        manifest = self._load_process_manifest()
        info = manifest.get(str(pid))
        if isinstance(info, Mapping) and (not info.get("notified_exit") or not info.get("exit_event_recorded")):
            _, code = self._background_status(pid)
            updated = {**dict(info), "notified_exit": True, "exit_event_recorded": True}
            if code is not None and updated.get("exit_code") is None:
                updated["exit_code"] = code
            manifest[str(pid)] = updated
            try:
                self._save_process_manifest(manifest)
            except Exception:  # noqa: BLE001 - the in-memory set still holds it
                pass

    def take_finished_process_notices(self) -> str:
        """One line per job of this turn that ended since the model last heard of it: exit code and output tail."""
        notices: list[str] = []
        for pid in self._finished_unnotified_pids():
            entry = self._background_entry(pid) or {}
            _, code = self._background_status(pid)
            self._mark_exit_notified(pid)
            label = str(entry.get("description") or entry.get("command") or "")[:120]
            outcome = "finished" if code is None else ("finished (exit 0)" if code == 0 else f"failed (exit {code})")
            if entry.get("timed_out"):
                outcome = f"was stopped at its {entry.get('timeout_seconds')}s timeout"
            tail = self._background_log_text(str(entry.get("log_path") or ""))[-PROCESS_NOTICE_TAIL_CHARS:].strip()
            notices.append(
                f"Background process {pid} ({label}) {outcome}."
                + (f" Last output:\n{tail}" if tail else " It printed nothing.")
            )
        return "\n\n".join(notices)

    def read_process_output(
        self, pid: int | str | None = None, tail_chars: int = MAX_PROCESS_LOG_TAIL_CHARS,
        block: bool = False, wait_seconds: int = 30, until_pattern: str | None = None,
    ) -> dict[str, Any] | ToolOutcome:
        """List every tracked background process, or read one's output.

        Folded into a single tool (rather than a separate ``list_processes``)
        so the phase's published tool set stays small enough for a weak model
        to navigate reliably.
        """
        manifest = self._load_process_manifest()
        preview_manifest: dict[str, Any] = {}
        try:
            from agentos.code_mode.preview_server import PreviewServerManager

            preview_manifest = PreviewServerManager(self.workspace.root, browser=self._browser)._load_manifest()
        except Exception:
            preview_manifest = {}

        if pid is None:
            rows: list[dict[str, Any]] = []
            seen_pids: set[int] = set()
            for pid_text, info in manifest.items():
                try:
                    row_pid = int(pid_text)
                except ValueError:
                    continue
                if not isinstance(info, Mapping):
                    continue
                seen_pids.add(row_pid)
                rows.append({
                    "pid": row_pid,
                    "command": str(info.get("command") or ""),
                    "running": _process_is_running(row_pid),
                    "log_path": str(info.get("log_path") or ""),
                    "started_at": str(info.get("started_at") or ""),
                })
            for srv_name, srv_info in preview_manifest.items():
                if not isinstance(srv_info, Mapping):
                    continue
                try:
                    srv_pid = int(srv_info.get("pid") or -1)
                except (TypeError, ValueError):
                    continue
                if srv_pid <= 0 or srv_pid in seen_pids:
                    continue
                seen_pids.add(srv_pid)
                rows.append({
                    "pid": srv_pid,
                    "command": str(srv_info.get("command") or f"preview:{srv_name}"),
                    "running": _process_is_running(srv_pid),
                    "log_path": str(srv_info.get("log_path") or f".orin/logs/preview-{srv_name}.log"),
                    "started_at": str(srv_info.get("started_at") or ""),
                })
            rows.sort(key=lambda item: item["pid"])
            if not rows:
                body = "[no background process was started in this workspace]"
            else:
                body = "\n".join(
                    f"{item['pid']} {'running' if item['running'] else 'exited'}  {item['command']}  (log: {item['log_path']})"
                    for item in rows
                )
            return {
                "summary": f"Listou {len(rows)} processo(s) em segundo plano",
                "content": body,
                "payload": {"count": len(rows), "processes": rows},
            }
        if isinstance(pid, str) and pid.strip().startswith("monitor_"):
            return self._monitor_output(pid.strip(), block=bool(block), wait_seconds=wait_seconds)
        if isinstance(pid, str) and not pid.strip().isdigit():
            return self._agent_task_output(pid.strip(), block=bool(block), wait_seconds=wait_seconds)
        pid = int(pid)
        info = manifest.get(str(pid))
        if not isinstance(info, Mapping):
            for shell_entry in self._background_shells.values():
                if isinstance(shell_entry, Mapping) and shell_entry.get("pid") == pid:
                    info = shell_entry
                    break
        if not isinstance(info, Mapping):
            for srv_name, srv_info in preview_manifest.items():
                if isinstance(srv_info, Mapping):
                    try:
                        srv_pid = int(srv_info.get("pid") or -1)
                    except (TypeError, ValueError):
                        continue
                    if srv_pid == pid:
                        info = {
                            "command": str(srv_info.get("command") or f"preview:{srv_name}"),
                            "log_path": str(srv_info.get("log_path") or f".orin/logs/preview-{srv_name}.log"),
                            "started_at": str(srv_info.get("started_at") or ""),
                        }
                        break
        if not isinstance(info, Mapping):
            raise AgentToolError(f"No background process with pid {pid} was started in this workspace.")
        log_path = str(info.get("log_path") or "")
        if log_path:
            try:
                p = Path(log_path)
                if p.is_absolute():
                    log_path = p.resolve().relative_to(self.workspace.root.resolve()).as_posix()
            except Exception:
                pass
        # Checked before reading the file, not after: a process that finishes
        # between the two would otherwise read as "exited" with whatever
        # partial (possibly empty) output had been flushed at the moment of
        # the read, which looks like a completed, silent failure. Checking
        # first biases the race the other way — worst case, a process that
        # finishes a moment later is reported "still running" with output
        # that is already complete, which a follow-up call corrects.
        pattern: re.Pattern[str] | None = None
        if until_pattern:
            try:
                pattern = re.compile(str(until_pattern))
            except re.error as exc:
                raise AgentToolError(f"until_pattern is not a valid regular expression: {exc}") from exc
            block = True
        running, exit_code = self._background_status(pid)
        matched = False
        if block and running:
            deadline = time.monotonic() + max(0, min(int(wait_seconds or 0), MAX_PROCESS_WAIT_SECONDS))
            next_progress = time.monotonic() + 5.0
            while running and time.monotonic() < deadline and not self._cancel_requested():
                if pattern is not None and pattern.search(self._background_log_text(log_path)):
                    matched = True
                    break
                time.sleep(0.25)
                running, exit_code = self._background_status(pid)
                if running and time.monotonic() >= next_progress:
                    next_progress = time.monotonic() + 5.0
                    self._emit_wait_progress(pid, self._background_log_text(log_path)[-2_000:].strip())
        content = self._background_log_text(log_path)
        if pattern is not None and not matched:
            matched = bool(pattern.search(content))
        if not running:
            self._mark_exit_notified(pid)
        window = max(1, min(int(tail_chars), MAX_PROCESS_LOG_TAIL_CHARS))
        tail = content[-window:]
        body = tail if tail.strip() else "[no output yet]"
        status_text = "running" if running else ("exited" if exit_code is None else f"exited exit={exit_code}")
        header = f"pid={pid} status={status_text}"
        if pattern is not None:
            header += f" until_pattern={'matched' if matched else 'not matched'}"
        return {
            "summary": f"Leu saída do processo {pid} ({'ainda rodando' if running else 'encerrado'})",
            "content": f"{header}\n{body}",
            "payload": {
                "pid": pid, "running": running, "log_path": log_path,
                **({"exit_code": exit_code} if exit_code is not None else {}),
                **({"pattern_matched": matched} if pattern is not None else {}),
            },
            "tool_output": {
                "task_id": f"bash_{pid}", "task_type": "local_bash", "status": "running" if running else "exited",
                "output": tail, "command": str(info.get("command") or ""),
            },
        }

    def _agent_task_output(self, task_id: str, *, block: bool, wait_seconds: int) -> ToolOutcome:
        """TaskOutput for a background subagent: its current answer, after waiting when asked."""
        if self._check_subagent is None:
            raise AgentToolError(f"No background task '{task_id}' is known in this conversation.")
        outcome = self.check_subagent(agent_id=task_id, wait_seconds=min(60, max(0, int(wait_seconds or 0))) if block else 0)
        if isinstance(outcome, ToolOutcome):
            status = str(outcome.payload.get("status") or ("completed" if outcome.ok else "failed"))
            outcome.data = {**(outcome.data or {}), "tool_output": {
                "task_id": task_id, "task_type": "local_agent", "status": status, "output": outcome.content,
            }}
        return outcome

    def stop_process(self, pid: int | str) -> dict[str, Any]:
        if isinstance(pid, str) and pid.strip().startswith("monitor_"):
            return self._stop_monitor(pid.strip())
        if isinstance(pid, str) and not pid.strip().isdigit():
            # W5: a background agent's id; the session stops it (set on the main toolset only).
            stop_subagent = getattr(self, "_stop_subagent", None)
            if stop_subagent is not None:
                return stop_subagent(pid.strip())
            raise AgentToolError(f"'{pid}' is not a background command or agent of this conversation.")
        pid = int(pid)
        manifest = self._load_process_manifest()
        info = manifest.get(str(pid))
        found_in_shells = False
        for shell_entry in self._background_shells.values():
            if isinstance(shell_entry, dict) and shell_entry.get("pid") == pid:
                found_in_shells = True
                shell_entry["status"] = "stopped"
                if not isinstance(info, Mapping):
                    info = shell_entry
        preview_stopped_name: str | None = None
        try:
            from agentos.code_mode.preview_server import PreviewServerManager

            preview_mgr = PreviewServerManager(self.workspace.root, browser=self._browser)
            preview_manifest = preview_mgr._load_manifest()
            for srv_name, srv_info in list(preview_manifest.items()):
                if isinstance(srv_info, Mapping):
                    try:
                        srv_pid = int(srv_info.get("pid") or -1)
                    except (TypeError, ValueError):
                        continue
                    if srv_pid == pid:
                        preview_mgr.stop_server(name=str(srv_name))
                        preview_stopped_name = str(srv_name)
                        break
        except Exception:
            pass
        if not isinstance(info, Mapping) and not found_in_shells and preview_stopped_name is None:
            raise AgentToolError(f"No background process with pid {pid} was started in this workspace.")
        job_terminated = terminate_background_job(pid)
        created = info.get("created") if isinstance(info, Mapping) else None
        valid_created = (
            isinstance(created, int) and not isinstance(created, bool) and created > 0
        ) or (isinstance(created, str) and bool(created.strip()))
        if valid_created:
            kill_verified(pid, created)
        elif (created is None or created == "") and not job_terminated and preview_stopped_name is None and _process_is_running(pid):
            _terminate_pid(pid)
        self._notified_exited_pids.add(pid)
        if isinstance(info, Mapping) and str(pid) in manifest:
            updated = dict(info)
            updated["notified_exit"] = True
            updated["exit_event_recorded"] = True
            manifest[str(pid)] = updated
            try:
                self._save_process_manifest(manifest)
            except Exception:
                pass
        payload: dict[str, Any] = {"pid": pid, "ok": True, "status": "stopped"}
        if preview_stopped_name:
            payload["preview_server"] = preview_stopped_name
        return {
            "ok": True,
            "pid": pid,
            "status": "stopped",
            **({"preview_server": preview_stopped_name} if preview_stopped_name else {}),
            "summary": f"Encerrou o processo {pid}",
            "content": f"pid={pid} stopped",
            "payload": payload,
            "tool_output": {
                "message": f"Stopped background command {pid}.", "task_id": f"bash_{pid}", "task_type": "local_bash",
                **({"command": str(info.get("command") or "")} if isinstance(info, Mapping) else {}),
            },
        }


class TaskOutputInput(ToolInput):
    task_id: str = Field(description="Id of the background task: a command's backgroundTaskId or a subagent's id.")
    block: bool | None = Field(None, description="Wait for the task to finish (default true).")
    timeout: int | None = Field(None, ge=0, le=600_000, description="How long to wait, in milliseconds (default 30000).")


class TaskStopInput(ToolInput):
    task_id: str | None = Field(None, description="Id of the background command.")
    shell_id: str | None = Field(None, description="Older name of task_id.")


class TaskOutputOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str
    task_type: Literal["local_bash", "local_agent", "monitor"]
    status: str
    output: str
    command: str | None = None


class TaskStopOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str
    task_id: str
    task_type: Literal["local_bash", "local_agent", "monitor"]
    command: str | None = None


# Tool specs, moved from AgentToolset._build_definitions (W4).
SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        key="read_process_output",
        description="List or read background processes started with run_command(background=true) in this workspace. Omit pid to list "
        "every tracked process (pid, command, running or exited). Pass pid to read that process's captured output, up to "
        "tail_chars, and whether it is still running.",
        legacy_schema=_schema({
            "pid": {"type": "integer", "description": "Process id from run_command(background=true). Omit to list every tracked process instead."},
            "tail_chars": {
                "type": "integer", "minimum": 1, "maximum": MAX_PROCESS_LOG_TAIL_CHARS,
                "description": "How many trailing characters of output to return when pid is set. Defaults to the maximum.",
            },
            "block": {"type": "boolean", "description": "Wait for the process to finish before returning, instead of sleeping and polling."},
            "wait_seconds": {
                "type": "integer", "minimum": 0, "maximum": MAX_PROCESS_WAIT_SECONDS,
                "description": "How long block waits at most. Defaults to 30.",
            },
            "until_pattern": {
                "type": "string",
                "description": "Regular expression: return as soon as the output matches it (e.g. 'Ready|ERROR'), or when the process ends.",
            },
        }),
        handler="read_process_output",
        kind="terminal",
        input_model=TaskOutputInput,
        output_model=TaskOutputOutput,
        public_description='Read the output of a background command started with run_in_background.',
        read_only=True,
        available=lambda self: (self._enable_terminal),
        order=250,
    ),
    ToolSpec(
        key="stop_process",
        description="Stop a background process started with run_command(background=true), e.g. a dev server you no longer need running.",
        legacy_schema=_schema({"pid": {"type": "integer", "description": "Process id to stop, from run_command or read_process_output."}}, ("pid",)),
        handler="stop_process",
        kind="terminal",
        input_model=TaskStopInput,
        output_model=TaskStopOutput,
        public_description='Stop a background command.',
        policy_tags=("mutates",),
        available=lambda self: (self._enable_terminal),
        order=260,
    ),
)
