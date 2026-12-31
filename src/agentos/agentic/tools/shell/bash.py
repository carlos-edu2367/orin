"""Bash tools: methods of AgentToolset that live in their own module (W4 split)."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Mapping, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from agentos.agentic.workspace import WorkspaceError
from agentos.host_python import posix_path_hint
from agentos.host_shell import _is_windows, current_host_shell, posix_to_windows_path, shell_argv
from agentos.process_identity import process_created
from agentos.agentic import write_claims
from agentos.agentic.reminders import system_reminder
from agentos.agentic.tools._shared import (
    AgentToolError,
    CANCEL_CHECK_SECONDS,
    DEFAULT_COMMAND_TIMEOUT_SECONDS,
    MAX_COMMAND_OUTPUT_CHARS,
    MAX_COMMAND_TIMEOUT_SECONDS,
    MAX_TRACKED_PROCESSES,
    is_blocked_host_command,
    _DEV_SERVER_CMD_RE,
    _PROCESS_LOG_DIR,
    _PROCESS_MANIFEST_PATH,
    _SERVER_READY_RE,
    _URL_EXTRACT_RE,
    _bounded_output,
    _process_is_running,
    _terminate_process_tree,
    _TEXT,
    _schema,
    logger,
    has_background_job,
    poll_background_popen,
    register_background_job,
    register_background_popen,
    terminate_background_job,
)
from agentos.agentic.tools.public_names import public_name
from agentos.agentic.tools.spec import ToolSpec, ToolInput

_DANGEROUS_ANSI_RE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC
    r"|\x1bP[^\x1b]*\x1b\\"               # DCS
    r"|\x1b[\^_X][^\x1b]*\x1b\\"          # PM / APC / SOS
)
_ALL_ANSI_RE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1bP[^\x1b]*\x1b\\"
    r"|\x1b[\^_X][^\x1b]*\x1b\\"
    r"|\x1b\[[0-9;?]*[ -/]*[@-~]"
)
MAX_TERMINAL_OUTPUT_CHUNK = 16_384

# The other half of background_browser.cjs: how the model gets the window back.
BACKGROUND_BROWSER_NOTE = (
    "Automated browsers run without a window; prefix ORIN_BROWSER_VISIBLE=1 only if the person asks to see one."
)


def sanitize_ansi_chunk(text: str) -> str:
    """Preserve safe ANSI SGR color sequences while stripping dangerous OSC/DCS/APC control sequences (R-68)."""
    if not text:
        return ""
    cleaned = _DANGEROUS_ANSI_RE.sub("", text)
    if len(cleaned) > MAX_TERMINAL_OUTPUT_CHUNK:
        cleaned = cleaned[-MAX_TERMINAL_OUTPUT_CHUNK:]
    return cleaned


def _strip_ansi_text(text: str) -> str:
    return _ALL_ANSI_RE.sub("", text) if text else ""

def _job_for(process: Any) -> Any:
    """Put a foreground command's process tree in a Windows Job Object, so a timeout reaches all of it.

    The job does not kill on close: a program the command deliberately left
    running survives a normal exit. ``None`` off Windows or when the job cannot be made.
    """
    if os.name != "nt" or not isinstance(getattr(process, "pid", None), int):
        return None
    try:
        from agentos.hooks.processes import _WindowsJob

        job = _WindowsJob(kill_on_close=False)
    except Exception:  # noqa: BLE001 - without a job the taskkill fallback still runs
        return None
    try:
        if job.assign(process.pid, root_handle=getattr(process, "_handle", None)):
            return job
    except Exception:  # noqa: BLE001
        pass
    job.close()
    return None


def _release_job(job: Any) -> None:
    if job is not None:
        try:
            job.close()
        except Exception:  # noqa: BLE001
            pass


def _start_timeout_watchdog(
    process: Any, job: Any, entry: dict[str, Any], *, timeout: float, elapsed: float,
    log_ref: list[Any], lock: threading.Lock,
) -> None:
    """Stop a job that went to the background at the timeout it had in the foreground.

    The end-of-turn wait lasts up to the turn's deadline (hours in Code), so a hung script left unbounded
    would hold its turn for that long. The stop is written to the job's log, which the exit notice shows.
    """
    remaining = max(0.1, float(timeout) - float(elapsed))
    pid = getattr(process, "pid", None)

    def watch() -> None:
        try:
            process.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            entry["timed_out"] = True
            _terminate_process_tree(process, job=job)
            if isinstance(pid, int) and pid > 0:
                terminate_background_job(pid)
            with lock:
                log_f = log_ref[0]
                if log_f is not None:
                    try:
                        log_f.write(f"\n[Orin stopped this command: still running at its {int(timeout)}s timeout]\n".encode())
                        log_f.flush()
                    except Exception:  # noqa: BLE001
                        pass
        except Exception:  # noqa: BLE001 - a watchdog never raises into the worker
            pass
        finally:
            if not (isinstance(pid, int) and pid > 0 and has_background_job(pid)):
                _release_job(job)

    threading.Thread(target=watch, name=f"orin-timeout-{getattr(process, 'pid', '?')}", daemon=True).start()


SESSION_CWD_PATH = ".orin/state/cwd.json"
MAX_OUTPUT_FIELD_CHARS = 30_000
TOOL_CAP_HEADROOM_SECONDS = 25
# A foreground command still running after this long moves to the background and the model is told when it ends.
FOREGROUND_AUTO_BACKGROUND_SECONDS = 60
# A bare `sleep N` this long is a wait for something, not work: it becomes a wait that ends early when a
# background job or subagent finishes, instead of a blind timer.
LONG_SLEEP_SECONDS = 60
_PURE_SLEEP_RE = re.compile(
    r"^\s*(?:sleep\s+(?P<posix>\d+)(?P<unit>[smh]?)"
    r"|Start-Sleep\s+(?:-s(?:econds)?\s+)?(?P<ps>\d+)"
    r"|timeout\s+/t\s+(?P<cmd>\d+)(?:\s+/nobreak)?(?:\s*>\s*nul)?)\s*;?\s*$",
    re.IGNORECASE,
)


def _pure_sleep_seconds(command: str) -> int | None:
    match = _PURE_SLEEP_RE.match(command or "")
    if match is None:
        return None
    if match.group("posix") is not None:
        return int(match.group("posix")) * {"": 1, "s": 1, "m": 60, "h": 3600}[match.group("unit").lower()]
    return int(match.group("ps") or match.group("cmd"))


# `sleep 420; ls out/` is the same blind wait with a check after it.
_LEADING_SLEEP_RE = {
    "posix": re.compile(
        r"^\s*sleep\s+(?P<n>\d+)(?P<unit>[smh]?)\s*(?:;|&&|\r?\n)\s*(?P<rest>\S.*)$", re.IGNORECASE | re.DOTALL,
    ),
    "powershell": re.compile(
        r"^\s*Start-Sleep\s+(?:-s(?:econds)?\s+)?(?P<n>\d+)\s*(?:;|\r?\n)\s*(?P<rest>\S.*)$", re.IGNORECASE | re.DOTALL,
    ),
}


def _leading_sleep(command: str, dialect: str) -> tuple[int, str] | None:
    """``(seconds, rest)`` when the command starts with a sleep followed by more work."""
    pattern = _LEADING_SLEEP_RE.get(dialect)
    match = pattern.match(command or "") if pattern is not None else None
    if match is None:
        return None
    unit = (match.groupdict().get("unit") or "").lower()
    return int(match.group("n")) * {"": 1, "s": 1, "m": 60, "h": 3600}[unit], match.group("rest").strip()

# Exit codes that are an answer, not a failure, for common read-only programs.
_RETURN_CODE_MEANINGS = {
    ("grep", 1): "No matches found", ("rg", 1): "No matches found", ("findstr", 1): "No matches found",
    ("diff", 1): "Files differ", ("cmp", 1): "Files differ", ("test", 1): "Condition is false",
}


def _bash_output(
    stdout: str, stderr: str, *, command: str, exit_code: int | None = None,
    persisted: Path | None = None, size: int | None = None, background_id: str | None = None,
) -> dict[str, Any]:
    """Claude Code's Bash result for one call (Orin adds ``exitCode``)."""
    output: dict[str, Any] = {
        "stdout": stdout[:MAX_OUTPUT_FIELD_CHARS], "stderr": stderr[:MAX_OUTPUT_FIELD_CHARS], "interrupted": False,
    }
    if exit_code is not None:
        output["exitCode"] = exit_code
        words = command.strip().split(None, 1)
        program = Path(words[0].strip("\"'")).name.lower().removesuffix(".exe") if words else ""
        meaning = _RETURN_CODE_MEANINGS.get((program, exit_code))
        if meaning:
            output["returnCodeInterpretation"] = meaning
    if persisted is not None:
        output["persistedOutputPath"] = str(persisted)
        output["persistedOutputSize"] = size
    if background_id:
        output["backgroundTaskId"] = background_id
    return output


_CD_SEPARATORS: dict[str, re.Pattern[str]] = {
    "posix": re.compile(r"\s*(?:&&|\|\||;|\r?\n)\s*"),
    "cmd": re.compile(r"\s*(?:&&|\|\||&)\s*"),
    "powershell": re.compile(r"\s*(?:&&|\|\||;|\r?\n)\s*"),
}
_CD_PATTERNS: dict[str, re.Pattern[str]] = {
    "posix": re.compile(r"^cd\s+(.+)$"),
    "cmd": re.compile(r"(?i)^cd(?:\s+/d)?\s+(.+)$"),
    "powershell": re.compile(r"(?i)^cd(?:\s+/d)?\s+(.+)$"),
}


class BashTools:
    """Mixed into ``AgentToolset``; ``self`` is the toolset."""

    def set_max_tool_call_seconds(
        self,
        seconds: Any,
    ) -> None:
        """Install the client's per-call MCP timeout cap so long foreground commands can auto-background first."""
        if callable(seconds):
            self._max_tool_call_seconds = seconds
        elif (
            isinstance(seconds, (int, float))
            and not isinstance(seconds, bool)
            and seconds > 0
        ):
            self._max_tool_call_seconds = float(seconds)
        else:
            self._max_tool_call_seconds = None

    def _effective_max_tool_call_seconds(self) -> float | None:
        """Return the client's MCP tool call timeout cap in seconds, or None when uncapped."""
        for candidate in (
            getattr(self, "_max_tool_call_seconds", None),
            getattr(self, "max_tool_call_seconds", None),
            getattr(getattr(self, "workspace", None), "max_tool_call_seconds", None),
        ):
            if callable(candidate):
                try:
                    candidate = candidate()
                except Exception:
                    candidate = None
            if (
                isinstance(candidate, (int, float))
                and not isinstance(candidate, bool)
                and candidate > 0
            ):
                return float(candidate)
        return None

    def _resolve_cwd_after_command(
        self,
        command: str,
        starting_cwd: Path,
        *,
        precheck: bool,
        dialect: str | None = None,
    ) -> Path:
        effective_dialect = dialect or current_host_shell().dialect
        separator = _CD_SEPARATORS.get(effective_dialect, _CD_SEPARATORS["posix"])
        cd_pattern = _CD_PATTERNS.get(effective_dialect, _CD_PATTERNS["posix"])
        root_resolved = self.workspace.root.resolve()
        current = starting_cwd.resolve()
        for segment in separator.split(command.strip()):
            match = cd_pattern.match(segment.strip())
            if not match:
                continue
            raw_target = match.group(1).strip()
            if len(raw_target) >= 2 and raw_target[0] == raw_target[-1] and raw_target[0] in {"'", '"'}:
                raw_target = raw_target[1:-1].strip()
            if not raw_target:
                continue
            target_text = (
                posix_to_windows_path(raw_target)
                if effective_dialect == "posix" and _is_windows()
                else raw_target
            )
            candidate = (current / target_text).resolve()
            # The workspace and every additional working directory are roots: a cd may stay in any of them (W4-R6).
            if not getattr(self.workspace, "unrestricted", False) and not any(
                candidate.is_relative_to(root) for root in (root_resolved, *self.workspace.additional_roots)
            ):
                raise AgentToolError("Directory outside workspace is not allowed.")
            if precheck and cd_pattern.match(command.strip()):
                if not candidate.is_dir():
                    raise AgentToolError(f"'{raw_target}' is not a directory in this workspace")
            current = candidate
        return current

    def _restore_session_cwd(self) -> None:
        """Start where the conversation's last command left off (Claude Code keeps the directory across turns)."""
        try:
            raw = json.loads((self.workspace.root / SESSION_CWD_PATH).read_text(encoding="utf-8"))
            relative = str(raw.get("cwd") or "") if isinstance(raw, dict) else ""
            if not relative or relative == ".":
                return
            target = self.workspace.resolve(relative)  # refuses `..`, links out and absolute paths elsewhere
        except Exception:  # noqa: BLE001 - missing, unreadable or outside: start at the root
            return
        if target.is_dir():
            self._current_cwd = target

    def _remember_session_cwd(self) -> None:
        try:
            # workspace.key: relative under the root, absolute under an added folder, so it restores through resolve (W4-R6).
            relative = self.workspace.key(self._current_cwd.resolve())
            path = self.workspace.root / SESSION_CWD_PATH
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(f"cwd.{uuid4().hex}.tmp")
            temporary.write_text(json.dumps({"cwd": relative}), encoding="utf-8")
            os.replace(temporary, path)
        except Exception:  # noqa: BLE001 - losing the directory only means the next turn starts at the root
            logger.debug("could not remember the session directory", exc_info=True)

    def run_command(
        self,
        command: str,
        background: bool = False,
        timeout_seconds: int | None = None,
        cwd: str = "",
        description: str = "",
        *,
        auto_background: bool = True,
    ) -> dict[str, Any]:
        if getattr(self, "_sandbox_runner", None) is not None:
            leading = None if background else _leading_sleep(command, "posix") if isinstance(command, str) else None
            if leading is not None and leading[0] >= LONG_SLEEP_SECONDS:
                return self._sleep_then_run(
                    command, leading[0], timeout_seconds, description, "run_command",
                    lambda rest=leading[1]: self.run_command(
                        rest, False, timeout_seconds, cwd, description, auto_background=auto_background,
                    ),
                )
            return self._run_shell(
                command,
                background,
                timeout_seconds,
                cwd,
                description,
                argv=None,
                dialect="posix",
                auto_background=auto_background,
            )
        shell = current_host_shell()
        leading = None if background else _leading_sleep(command, shell.dialect) if isinstance(command, str) else None
        if leading is not None and leading[0] >= LONG_SLEEP_SECONDS:
            return self._sleep_then_run(
                command, leading[0], timeout_seconds, description, "run_command",
                lambda rest=leading[1]: self.run_command(
                    rest, False, timeout_seconds, cwd, description, auto_background=auto_background,
                ),
            )
        argv = shell_argv(command, shell) if isinstance(command, str) and command.strip() else None
        return self._run_shell(
            command,
            background,
            timeout_seconds,
            cwd,
            description,
            argv=argv,
            dialect=shell.dialect,
            auto_background=auto_background,
        )

    def _run_shell(
        self,
        command: str,
        background: bool = False,
        timeout_seconds: int | None = None,
        cwd: str = "",
        description: str = "",
        *,
        argv: list[str] | None = None,
        tool_name: str = "run_command",
        stderr_filter: Callable[[str], str] | None = None,
        dialect: str | None = None,
        auto_background: bool = True,
    ) -> dict[str, Any]:
        if not isinstance(command, str) or not command.strip():
            raise AgentToolError("command must be a non-blank string")
        if len(command) > MAX_COMMAND_CHARS:
            raise AgentToolError(
                command_too_long_message(len(command), public_names=getattr(self, "name_translator", None) is not None)
            )
        if is_blocked_host_command(command):
            raise AgentToolError("This command is blocked because it would affect the host system.")
        clean_description = str(description or "").strip()[:240]
        timeout = DEFAULT_COMMAND_TIMEOUT_SECONDS if timeout_seconds is None else int(timeout_seconds)
        if not 1 <= timeout <= MAX_COMMAND_TIMEOUT_SECONDS:
            raise AgentToolError(f"timeout_seconds must be between 1 and {MAX_COMMAND_TIMEOUT_SECONDS}.")
        sleep_seconds = None if background else _pure_sleep_seconds(command)
        if sleep_seconds is not None and sleep_seconds >= LONG_SLEEP_SECONDS:
            return self._interruptible_sleep(command, sleep_seconds, timeout, clean_description, tool_name)
        working_directory = self._current_cwd if self._current_cwd.is_dir() else self.workspace.root
        if isinstance(cwd, str) and cwd.strip():
            working_directory = self.workspace.resolve(cwd)
            if not working_directory.is_dir():
                raise AgentToolError(f"'{cwd}' is not a directory in this workspace")
            self._current_cwd = working_directory
            self._remember_session_cwd()
        sandbox_runner = getattr(self, "_sandbox_runner", None)
        effective_dialect = (
            "posix"
            if sandbox_runner is not None
            else (
                dialect
                or ("powershell" if tool_name == "powershell" else ("cmd" if os.name == "nt" else "posix"))
            )
        )
        self._resolve_cwd_after_command(command, working_directory, precheck=True, dialect=effective_dialect)
        tracking_since = time.monotonic()
        change_baseline = self.workspace.begin_change_tracking()
        from agentos.agentic.tools.shell.env import agent_process_environment

        base_extra_env = {
            **self._extra_env,
            "PYTHONIOENCODING": "utf-8",
            "NO_COLOR": "1",
            # A model cannot answer an interactive prompt, so an installer or
            # scaffolding tool that would ask one must instead fail fast (with
            # stdin closed below) or take its non-interactive default.
            "CI": "1",
            "npm_config_yes": "true",
            "npm_config_fund": "false",
            "npm_config_audit": "false",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "DEBIAN_FRONTEND": "noninteractive",
        }
        environment = (
            {str(k): str(v) for k, v in base_extra_env.items()}
            if sandbox_runner is not None
            else agent_process_environment(extra_env=base_extra_env)
        )
        process_options: dict[str, Any] = {
            "shell": argv is None,
            "cwd": str(working_directory),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL if background else subprocess.PIPE,
            "stderr": subprocess.DEVNULL if background else subprocess.PIPE,
            "env": environment,
        }
        if os.name == "nt":
            process_options["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
        else:
            process_options["start_new_session"] = True
        log_relative = ""
        log_handle = None
        if background:
            # DEVNULL would otherwise swallow a dev server's output entirely;
            # a later read_process_output needs it on disk to read.
            log_relative = f"{_PROCESS_LOG_DIR}/{uuid4().hex[:12]}.log"
            log_handle = self.workspace.prepare_write_target(log_relative).open("wb")
            process_options["stdout"] = log_handle
            process_options["stderr"] = subprocess.STDOUT
        stashed_orin_dir: Path | None = None
        orin_dir = self.workspace.root / ".orin"
        if not background and orin_dir.is_dir():
            try:
                root_entries = [entry.name for entry in self.workspace.root.iterdir()]
                if all(name in {".orin", ".git"} for name in root_entries):
                    stash_parent = Path(tempfile.mkdtemp(prefix="orin-stash-"))
                    stashed_orin_dir = stash_parent / ".orin"
                    shutil.move(str(orin_dir), str(stashed_orin_dir))
            except Exception:
                stashed_orin_dir = None

        def _restore_stashed_orin() -> None:
            if stashed_orin_dir is None or not stashed_orin_dir.exists():
                return
            try:
                if not orin_dir.exists():
                    shutil.move(str(stashed_orin_dir), str(orin_dir))
                else:
                    for child in stashed_orin_dir.iterdir():
                        dest = orin_dir / child.name
                        if not dest.exists():
                            shutil.move(str(child), str(dest))
                shutil.rmtree(str(stashed_orin_dir.parent), ignore_errors=True)
            except Exception:
                pass

        try:
            try:
                if sandbox_runner is not None:
                    from agentos.sandbox import SandboxLimits, SandboxSpawnSpec

                    sandbox_argv = tuple(argv) if argv is not None else ("/bin/sh", "-lc", command)
                    sandbox_user_id = str(
                        getattr(sandbox_runner, "user_id", None)
                        or getattr(self, "_user_id", None)
                        or "unknown"
                    )
                    spec = SandboxSpawnSpec(
                        user_id=sandbox_user_id,
                        argv=sandbox_argv,
                        cwd_host=working_directory,
                        env=environment,
                        limits=SandboxLimits(timeout_seconds=float(timeout)),
                    )
                    process = sandbox_runner.spawn(
                        spec,
                        stdin=process_options["stdin"],
                        stdout=process_options["stdout"],
                        stderr=process_options["stderr"],
                    )
                else:
                    process = subprocess.Popen(argv if argv is not None else command, **process_options)  # noqa: S602 - a local agent shell is the feature
            finally:
                if log_handle is not None:
                    log_handle.close()
            if background:
                shell_id = f"bash_{process.pid}"
                created_ts = process_created(process.pid)
                bg_job = _job_for(process)
                register_background_popen(process.pid, process)
                register_background_job(process.pid, bg_job)
                manifest = self._load_process_manifest()
                manifest[str(process.pid)] = {
                    "command": command[:400],
                    "description": clean_description,
                    "log_path": log_relative,
                    "started_at": datetime.now(UTC).isoformat(),
                    "created": created_ts,  # W7: the tasks panel stops only this very process
                    "notified_exit": False,
                    **({"conversation_id": str(self.conversation_id)} if getattr(self, "conversation_id", None) else {}),
                }
                self._save_process_manifest(manifest)
                self._background_shells[shell_id] = {
                    "shell_id": shell_id,
                    "pid": process.pid,
                    "command": command[:400],
                    "description": clean_description,
                    "process": process,
                    "log_path": log_relative,
                    "created": created_ts,
                    "status": "running",
                    "auto_backgrounded": False,
                }
                self._turn_background_pids.add(process.pid)
                artifacts = self._command_artifacts(change_baseline, tracking_since)
                self._queue_reindex(artifacts)
                return {
                    "ok": True,
                    "description": clean_description,
                    "background": True,
                    "auto_backgrounded": False,
                    "shell_id": shell_id,
                    "pid": process.pid,
                    "log_path": log_relative,
                    "summary": f"Iniciou em segundo plano: {(clean_description or command)[:80]}",
                    "content": (
                        f"Started background process {process.pid}. Its output is being written to {log_relative}; "
                        f"use read_process_output(pid={process.pid}) to read it, read_process_output() with no pid to "
                        "see every tracked process, or stop_process(pid=...) to end it."
                    ),
                    "payload": {
                        "ok": True,
                        "command": command[:400],
                        "description": clean_description,
                        "label": (clean_description or command)[:120],
                        "background": True,
                        "auto_backgrounded": False,
                        "shell_id": shell_id,
                        "pid": process.pid,
                        "log_path": log_relative,
                        "artifacts": artifacts,
                    },
                    "tool_output": _bash_output("", "", command=command, background_id=shell_id),
                }
            if getattr(process, "stdout", None) is not None and getattr(process, "stderr", None) is not None and hasattr(process, "poll"):
                process_job = _job_for(process)
                stdout_chunks: list[bytes] = []
                stderr_chunks: list[bytes] = []
                live_parts: list[str] = []
                stream_lock = threading.Lock()
                bg_log_file_ref: list[Any] = [None]

                def _reader(stream: Any, bucket: list[bytes]) -> None:
                    try:
                        for chunk in iter(stream.readline, b""):
                            if not chunk:
                                break
                            decoded = chunk.decode("utf-8", "replace")
                            with stream_lock:
                                bucket.append(chunk)
                                live_parts.append(decoded)
                                log_f = bg_log_file_ref[0]
                                if log_f is not None:
                                    try:
                                        log_f.write(chunk)
                                        log_f.flush()
                                    except Exception:
                                        pass
                    except Exception:
                        pass
                    finally:
                        try:
                            stream.close()
                        except Exception:
                            pass

                t_out = threading.Thread(target=_reader, args=(process.stdout, stdout_chunks), daemon=True)
                t_err = threading.Thread(target=_reader, args=(process.stderr, stderr_chunks), daemon=True)
                t_out.start()
                t_err.start()
                started_at = time.monotonic()
                next_cancel_check = 0.0
                last_emit_at = 0.0
                last_emitted_count = 0
                last_chunk_emitted_count = 0
                ansi_terminal_enabled = callable(self._on_tool_progress)
                is_dev_server_cmd = bool(_DEV_SERVER_CMD_RE.search(command))
                ready_match_at: float | None = None
                detected_url: str | None = None
                exited_at: float | None = None
                cap_fn = getattr(self, "_effective_max_tool_call_seconds", None)
                tool_cap_s = cap_fn() if callable(cap_fn) else None
                cap_auto_bg_after: float | None = None
                if tool_cap_s is not None:
                    cap_auto_bg_after = (
                        float(tool_cap_s) - float(TOOL_CAP_HEADROOM_SECONDS)
                        if float(tool_cap_s) > float(TOOL_CAP_HEADROOM_SECONDS)
                        else max(0.1, float(tool_cap_s))
                    )
                    if cap_auto_bg_after >= timeout:
                        # The command's own timeout ends it before the client gives up, so there is nothing
                        # to move to the background. The cap never stretches the timeout: with agy it is the
                        # turn's remaining time (~24 h), and a hung script then held its turn for hours.
                        cap_auto_bg_after = None
                # A foreground command still running after a minute goes to the background on its own: the model
                # keeps working and is told how it ended, instead of sitting on one tool call. A command whose own
                # timeout comes first just ends there. Callers that need the result in hand opt out.
                time_auto_bg_after: float | None = (
                    float(FOREGROUND_AUTO_BACKGROUND_SECONDS)
                    if auto_background and timeout > FOREGROUND_AUTO_BACKGROUND_SECONDS
                    else None
                )

                while process.poll() is None or t_out.is_alive() or t_err.is_alive():
                    now = time.monotonic()
                    elapsed = now - started_at
                    if process.poll() is not None:
                        if exited_at is None:
                            exited_at = now
                        elif (now - exited_at) >= 0.25:
                            # The shell exited but a program it started still holds the pipe. Stop waiting
                            # for it; never close a pipe a reader is blocked on (that close blocks forever).
                            break
                    if now >= next_cancel_check:
                        next_cancel_check = now + CANCEL_CHECK_SECONDS
                        if self._cancel_requested():
                            _terminate_process_tree(process, job=process_job)
                            _release_job(process_job)
                            t_out.join(timeout=0.3)
                            t_err.join(timeout=0.3)
                            try:
                                process.wait(timeout=0.5)  # the readers own the pipes now; communicate() would read them again
                            except Exception:
                                pass
                            if self._call_abandoned():
                                raise AgentToolError(
                                    "Stopped: the model's client gave up waiting for this command (tool timeout).",
                                    error_code="TOOL_CALL_ABANDONED",
                                )
                            raise AgentToolError("Interrupted by user: the command was stopped.", error_code="INTERRUPTED_BY_USER")
                    if elapsed >= timeout:
                        _terminate_process_tree(process, job=process_job)
                        _release_job(process_job)
                        t_out.join(timeout=0.3)
                        t_err.join(timeout=0.3)
                        if hasattr(process, "wait"):
                            try:
                                process.wait(timeout=0.5)
                            except Exception:
                                pass
                        raise AgentToolError(f"Command timed out after {timeout}s.")
                    with stream_lock:
                        current_count = len(live_parts)
                        combined_live = "".join(live_parts) if current_count > 0 else ""
                        tail_snapshot = combined_live[-2000:].strip() if current_count > last_emitted_count else ""
                    if ready_match_at is None and combined_live and _SERVER_READY_RE.search(combined_live):
                        ready_match_at = now
                        url_m = _URL_EXTRACT_RE.search(combined_live)
                        detected_url = url_m.group(0) if url_m else None

                    backgrounded_by_tool_cap = (
                        process.poll() is None
                        and cap_auto_bg_after is not None
                        and elapsed >= cap_auto_bg_after
                    )
                    backgrounded_by_time = (
                        not backgrounded_by_tool_cap
                        and process.poll() is None
                        and time_auto_bg_after is not None
                        and elapsed >= time_auto_bg_after
                    )
                    # ``auto_background=False`` is a promise that the result is handed back in this call: no output
                    # pattern, command shape, tool cap or clock may move the command to the background.
                    should_auto_bg = auto_background and process.poll() is None and (
                        (ready_match_at is not None and (now - ready_match_at) >= 0.35)
                        or (is_dev_server_cmd and elapsed >= 2.0)
                        or backgrounded_by_tool_cap
                        or backgrounded_by_time
                    )
                    if should_auto_bg:
                        # Keep the Job Object registered for both long commands and dev servers so stop_process
                        # and session teardown can terminate the entire descendant tree.
                        meant_to_finish = bool(backgrounded_by_tool_cap or backgrounded_by_time)
                        register_background_job(process.pid, process_job)
                        _restore_stashed_orin()
                        auto_log_rel = f"{_PROCESS_LOG_DIR}/{uuid4().hex[:12]}.log"
                        try:
                            auto_log_target = self.workspace.prepare_write_target(auto_log_rel)
                            auto_log_f = auto_log_target.open("ab")
                        except Exception:
                            auto_log_f = None
                        with stream_lock:
                            stdout_now = b"".join(stdout_chunks).decode("utf-8", "replace").strip()
                            stderr_now = b"".join(stderr_chunks).decode("utf-8", "replace").strip()
                            if auto_log_f is not None:
                                try:
                                    for c in stdout_chunks:
                                        auto_log_f.write(c)
                                    for c in stderr_chunks:
                                        auto_log_f.write(c)
                                    auto_log_f.flush()
                                except Exception:
                                    pass
                                bg_log_file_ref[0] = auto_log_f
                        if detected_url is None and combined_live:
                            url_m = _URL_EXTRACT_RE.search(combined_live)
                            detected_url = url_m.group(0) if url_m else None
                        shell_id = f"bash_{process.pid}"
                        created_ts = process_created(process.pid)
                        register_background_popen(process.pid, process)
                        manifest = self._load_process_manifest()
                        manifest[str(process.pid)] = {
                            "command": command[:400],
                            "description": clean_description,
                            "log_path": auto_log_rel,
                            "started_at": datetime.now(UTC).isoformat(),
                            "created": created_ts,
                            "notified_exit": False,
                            "auto_backgrounded": True,
                            "detected_url": detected_url,
                            **({"conversation_id": str(self.conversation_id)} if getattr(self, "conversation_id", None) else {}),
                        }
                        self._save_process_manifest(manifest)
                        shell_entry: dict[str, Any] = {
                            "shell_id": shell_id,
                            "pid": process.pid,
                            "command": command[:400],
                            "description": clean_description,
                            "process": process,
                            "log_path": auto_log_rel,
                            "created": created_ts,
                            "status": "running",
                            "auto_backgrounded": True,
                            "backgrounded_by_tool_cap": bool(backgrounded_by_tool_cap),
                            "backgrounded_by_time": bool(backgrounded_by_time),
                            "timeout_seconds": timeout,
                            "detected_url": detected_url,
                        }
                        self._background_shells[shell_id] = shell_entry
                        self._turn_background_pids.add(process.pid)
                        if meant_to_finish:
                            _start_timeout_watchdog(
                                process, process_job, shell_entry, timeout=timeout, elapsed=elapsed,
                                log_ref=bg_log_file_ref, lock=stream_lock,
                            )
                        artifacts = self._command_artifacts(change_baseline, tracking_since)
                        self._queue_reindex(artifacts)
                        if meant_to_finish:
                            after_s = max(1, int(round(
                                cap_auto_bg_after if backgrounded_by_tool_cap and cap_auto_bg_after else elapsed
                            )))
                            msg = (
                                f"Your command is taking a while (still running after {after_s}s), so it is now running "
                                f"in the background. Its id is pid {process.pid}: check on it with "
                                f"read_process_output(pid={process.pid}) (log: {auto_log_rel}). You will be notified when "
                                "it finishes, whether it succeeds or fails, with its exit code and last output. Keep "
                                "working on what does not depend on it and do not start it again. To wait for it now, "
                                f"call read_process_output(pid={process.pid}, block=true). If it is still running at its "
                                f"{timeout}s timeout, Orin stops it and tells you."
                            )
                            content_parts = [msg]
                            summary_text = (
                                f"Auto-backgrounded after {after_s}s: {(clean_description or command)[:60]}"[:240]
                            )
                        else:
                            msg = "Dev server detected and automatically moved to background."
                            content_parts = [f"{msg} (pid={process.pid}, shell_id={shell_id}, log={auto_log_rel})"]
                            summary_text = (
                                f"Auto-backgrounded dev server: {(clean_description or command)[:60]}"[:240]
                            )
                        if detected_url:
                            content_parts.append(f"Detected URL: {detected_url}")
                        if stdout_now:
                            content_parts.append(stdout_now)
                        if stderr_now:
                            content_parts.append(f"[stderr]\n{stderr_now}")
                        auto_tail = "\n".join(p for p in (stdout_now, stderr_now) if p)[-2000:]
                        payload = {
                            "ok": True,
                            "command": command[:400],
                            "description": clean_description,
                            "label": (clean_description or command)[:120],
                            "background": True,
                            "auto_backgrounded": True,
                            "backgrounded_by_readiness": bool(ready_match_at is not None),
                            "backgrounded_by_tool_cap": bool(backgrounded_by_tool_cap),
                            "backgrounded_by_time": bool(backgrounded_by_time),
                            "shell_id": shell_id,
                            "pid": process.pid,
                            "process_id": process.pid,
                            "status": "running",
                            "detected_url": detected_url,
                            "log_path": auto_log_rel,
                            "exit_code": None,
                            "failed": False,
                            "stdout": stdout_now[:400],
                            "stderr": stderr_now[:400],
                            "output_tail": auto_tail,
                            "message": msg,
                            "artifacts": artifacts,
                        }
                        return {
                            "ok": True,
                            "command": command,
                            "description": clean_description,
                            "background": True,
                            "auto_backgrounded": True,
                            "backgrounded_by_readiness": bool(ready_match_at is not None),
                            "backgrounded_by_tool_cap": bool(backgrounded_by_tool_cap),
                            "backgrounded_by_time": bool(backgrounded_by_time),
                            "shell_id": shell_id,
                            "pid": process.pid,
                            "process_id": process.pid,
                            "status": "running",
                            "detected_url": detected_url,
                            "log_path": auto_log_rel,
                            "exit_code": None,
                            "stdout": stdout_now,
                            "stderr": stderr_now,
                            "output_tail": auto_tail,
                            "message": msg,
                            "summary": summary_text,
                            "content": "\n".join(content_parts),
                            "payload": payload,
                            "tool_output": _bash_output(stdout_now, stderr_now, command=command, background_id=shell_id),
                        }

                    if callable(self._on_tool_progress):
                        if current_count > last_emitted_count and tail_snapshot and (last_emitted_count == 0 or now - last_emit_at >= 0.25):
                            with stream_lock:
                                raw_new_chunk = "".join(live_parts[last_chunk_emitted_count:current_count]) if ansi_terminal_enabled else ""
                                last_chunk_emitted_count = current_count
                            last_emitted_count = current_count
                            last_emit_at = now
                            clean_tail = _strip_ansi_text(tail_snapshot)[-2000:].strip()
                            progress_payload = {
                                "tool_name": tool_name,
                                "tool_kind": "terminal",
                                "invocation_id": getattr(self, "_active_invocation_id", None) or "",
                                "command": command[:240],
                                "description": clean_description,
                                "output_tail": clean_tail,
                                "elapsed_ms": int(elapsed * 1000),
                            }
                            if ansi_terminal_enabled and raw_new_chunk:
                                safe_chunk = sanitize_ansi_chunk(raw_new_chunk)
                                if safe_chunk:
                                    progress_payload["output_chunk"] = safe_chunk
                            try:
                                try:
                                    self._on_tool_progress(tool_name,f"Executando: {(clean_description or command)[:60]}", progress_payload)
                                except TypeError:
                                    self._on_tool_progress(tool_name,progress_payload)  # type: ignore[call-arg]
                            except Exception:
                                pass
                    time.sleep(0.02)

                # Each reader closes its own pipe at EOF; one still blocked belongs to a leftover
                # program and is left behind (daemon) instead of being closed under it.
                t_out.join(timeout=0.3)
                t_err.join(timeout=0.3)
                _release_job(process_job)
                if hasattr(process, "wait"):
                    try:
                        process.wait(timeout=0.5)
                    except Exception:
                        pass
                if callable(self._on_tool_progress):
                    with stream_lock:
                        current_count = len(live_parts)
                        tail_snapshot = "".join(live_parts)[-2000:].strip()
                        raw_new_chunk = "".join(live_parts[last_chunk_emitted_count:current_count]) if ansi_terminal_enabled else ""
                        last_chunk_emitted_count = current_count
                    if current_count > last_emitted_count and tail_snapshot:
                        elapsed = time.monotonic() - started_at
                        clean_tail = _strip_ansi_text(tail_snapshot)[-2000:].strip()
                        progress_payload = {
                            "tool_name": tool_name,
                            "tool_kind": "terminal",
                            "invocation_id": getattr(self, "_active_invocation_id", None) or "",
                            "command": command[:240],
                            "description": clean_description,
                            "output_tail": clean_tail,
                            "elapsed_ms": int(elapsed * 1000),
                        }
                        if ansi_terminal_enabled and raw_new_chunk:
                            safe_chunk = sanitize_ansi_chunk(raw_new_chunk)
                            if safe_chunk:
                                progress_payload["output_chunk"] = safe_chunk
                        try:
                            try:
                                self._on_tool_progress(tool_name,f"Executando: {(clean_description or command)[:60]}", progress_payload)
                            except TypeError:
                                self._on_tool_progress(tool_name,progress_payload)  # type: ignore[call-arg]
                        except Exception:
                            pass
                with stream_lock:
                    stdout_bytes = b"".join(stdout_chunks)
                    stderr_bytes = b"".join(stderr_chunks)
            else:
                try:
                    stdout_bytes, stderr_bytes = process.communicate(timeout=timeout)
                except subprocess.TimeoutExpired as error:
                    _terminate_process_tree(process)
                    try:
                        process.communicate(timeout=5)
                    except Exception:
                        pass
                    raise AgentToolError(f"Command timed out after {timeout}s.") from error
        finally:
            _restore_stashed_orin()
        stdout = stdout_bytes.decode("utf-8", "replace").strip()
        stderr = stderr_bytes.decode("utf-8", "replace").strip()
        if stderr_filter is not None:
            try:
                stderr = stderr_filter(stderr).strip()
            except Exception:  # noqa: BLE001 - a filter must never lose the real error text
                pass
        body ="\n".join(part for part in (stdout, f"[stderr]\n{stderr}" if stderr else "") if part) or "[no output]"
        full_body = body
        body, output_truncated = _bounded_output(body, MAX_COMMAND_OUTPUT_CHARS)
        persisted_path = self._persist_truncated_output(tool_name, full_body) if output_truncated else None
        if persisted_path:
            body += (
                f"\n\n[the full output ({len(full_body)} characters) is saved at {persisted_path}; "
                "read the part you need with offset and limit]"
            )
        fg_tail = "\n".join(p for p in (stdout, stderr) if p)[-2000:]
        succeeded = process.returncode == 0
        if succeeded:
            next_cwd = self._resolve_cwd_after_command(command, working_directory, precheck=False, dialect=effective_dialect)
            if next_cwd.is_dir():
                self._current_cwd = next_cwd
                self._remember_session_cwd()
        artifacts = self._command_artifacts(change_baseline, tracking_since)
        for artifact in artifacts:
            artifact_path = str(artifact.get("path") or "") if isinstance(artifact, Mapping) else ""
            if artifact_path and (change_baseline is None or artifact_path not in change_baseline or artifact_path not in self._read_file_state):
                self._record_file_read(artifact_path, explicit_read=False)
        self._queue_reindex(artifacts)
        rel_cwd = self.workspace.key(self._current_cwd.resolve())
        cwd_prefix = f"[cwd: {rel_cwd}]\n" if rel_cwd != "." else ""
        if not succeeded and effective_dialect == "posix":
            path_hint = posix_path_hint(command)
            if path_hint:
                body += f"\n\n{path_hint}"
        if re.search(r"\boperation\s+cancel+ed\b", body, re.IGNORECASE) and not artifacts:
            raise AgentToolError(
                f"{cwd_prefix}exit={process.returncode}\n{body}\n\n"
                "[Command cancelled interactively ('Operation cancelled') because stdin is closed or the target "
                "directory is not empty. Do not repeat the same command; pass non-interactive overwrite flags or "
                "create the files directly with write_file.]",
                error_code="COMMAND_CANCELLED_INTERACTIVE",
            )
        return {
            "ok": succeeded,
            "command": command,
            "description": clean_description,
            "background": False,
            "auto_backgrounded": False,
            "exit_code": process.returncode,
            "stdout": stdout,
            "stderr": stderr,
            "output_tail": fg_tail,
            "summary": f"$ {(clean_description or command)[:80]}",
            "content": f"{cwd_prefix}exit={process.returncode}\n{body}",
            "payload": {
                "ok": succeeded,
                "command": command[:400],
                "description": clean_description,
                "background": False,
                "auto_backgrounded": False,
                "exit_code": process.returncode,
                "stdout": stdout[:400],
                "stderr": stderr[:400],
                "output_tail": fg_tail,
                "label": (clean_description or command)[:120],
                "failed": not succeeded,
                "artifacts": artifacts,
                "output_truncated": output_truncated,
                "cwd": rel_cwd,
            },
            "tool_output": _bash_output(
                stdout, stderr, command=command, exit_code=process.returncode,
                persisted=(self.workspace.root / persisted_path) if persisted_path else None,
                size=len(full_body.encode("utf-8")) if persisted_path else None,
            ),
        }

    def _sleep_then_run(
        self, command: str, seconds: int, timeout_seconds: int | None, description: str, tool_name: str,
        run_rest: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        """`sleep N; check` waits like a bare long sleep (waking when background work ends), then runs the check."""
        timeout = DEFAULT_COMMAND_TIMEOUT_SECONDS if timeout_seconds is None else int(timeout_seconds)
        if not 1 <= timeout <= MAX_COMMAND_TIMEOUT_SECONDS:
            raise AgentToolError(f"timeout_seconds must be between 1 and {MAX_COMMAND_TIMEOUT_SECONDS}.")
        clean_description = str(description or "").strip()[:240]
        waited = self._interruptible_sleep(command, seconds, timeout, clean_description, tool_name)
        wait_payload = waited.get("payload") or {}
        note = str(waited.get("content") or "").removeprefix("exit=0\n").strip()
        prefix = (
            f"[Orin turned the leading sleep {seconds} into a wait that ends when background work finishes. {note} "
            "Next time run the long job with background=true: you are told when it ends, with its exit code.]\n"
        )
        try:
            result = dict(run_rest())
        except AgentToolError as error:
            raise AgentToolError(prefix + str(error), error_code=error.error_code) from error
        result["content"] = prefix + str(result.get("content") or "")
        payload = dict(result.get("payload") or {})
        payload["slept_seconds"] = wait_payload.get("slept_seconds")
        payload["woke_early"] = bool(wait_payload.get("woke_early"))
        result["payload"] = payload
        return result

    def _command_artifacts(self, baseline: dict[str, object] | None, since: float) -> list[dict[str, object]]:
        """The files this command changed: the workspace diff, minus what another conversation wrote meanwhile."""
        artifacts = self.workspace.end_change_tracking(baseline)
        owner = str(getattr(self, "conversation_id", None) or "")
        if not owner:
            return artifacts
        root = self.workspace.root
        paths = [str(item.get("path") or "") for item in artifacts if isinstance(item, Mapping)]
        others = write_claims.foreign(root, paths, owner, since=since)
        if others:
            artifacts = [
                item for item in artifacts
                if not (isinstance(item, Mapping) and str(item.get("path") or "") in others)
            ]
        write_claims.claim(root, [path for path in paths if path not in others], owner)
        return artifacts

    def _interruptible_sleep(
        self, command: str, seconds: int, timeout: int, description: str, tool_name: str,
    ) -> dict[str, Any]:
        """`sleep N` as a wait that wakes when this turn's background job or a subagent finishes.

        Bounded by the command timeout and the provider's per-call cap, like the command it replaces.
        """
        from agentos.agentic.background_agents import BACKGROUND_AGENTS

        limit = min(seconds, timeout)
        cap_fn = getattr(self, "_effective_max_tool_call_seconds", None)
        cap = cap_fn() if callable(cap_fn) else None
        if cap is not None and float(cap) > TOOL_CAP_HEADROOM_SECONDS:
            limit = min(limit, int(float(cap) - TOOL_CAP_HEADROOM_SECONDS))
        conv_id = str(getattr(self, "conversation_id", None) or "")
        started = time.monotonic()
        next_progress = started + 10.0
        woke = ""
        while True:
            elapsed = time.monotonic() - started
            if self._cancel_requested():
                if self._call_abandoned():
                    raise AgentToolError(
                        "Stopped: the model's client gave up waiting for this command (tool timeout).",
                        error_code="TOOL_CALL_ABANDONED",
                    )
                raise AgentToolError("Interrupted by user: the command was stopped.", error_code="INTERRUPTED_BY_USER")
            if self.has_finished_background_process():
                woke = self.take_finished_process_notices()
                break
            if conv_id and BACKGROUND_AGENTS.has_unnotified(conv_id, since_monotonic=started):
                woke = "A background subagent finished; read its report with check_subagent."
                break
            if elapsed >= limit:
                break
            if time.monotonic() >= next_progress and callable(self._on_tool_progress):
                next_progress = time.monotonic() + 10.0
                try:
                    self._on_tool_progress(tool_name, f"Aguardando ({int(elapsed)}s de {seconds}s)", {
                        "tool_name": tool_name, "tool_kind": "terminal",
                        "invocation_id": getattr(self, "_active_invocation_id", None) or "",
                        "command": command[:240], "description": description, "elapsed_ms": int(elapsed * 1000),
                    })
                except Exception:  # noqa: BLE001 - progress is best effort
                    pass
            time.sleep(min(0.25, max(0.01, limit - elapsed)))
        waited = int(round(time.monotonic() - started))
        if woke:
            body = f"Woke after {waited}s of {seconds}s because background work finished.\n{woke}"
        elif waited + 1 < seconds:
            body = (
                f"Waited {waited}s of {seconds}s (the most one call may take). To wait for a background job use "
                "read_process_output(pid=..., block=true); for a subagent, check_subagent(wait_seconds=...)."
            )
        else:
            body = f"Waited {waited}s."
        return {
            "ok": True,
            "description": description,
            "background": False,
            "exit_code": 0,
            "summary": f"Aguardou {waited}s" + (" (trabalho em segundo plano terminou)" if woke else ""),
            "content": f"exit=0\n{body}",
            "payload": {
                "ok": True, "command": command[:400], "description": description, "background": False,
                "auto_backgrounded": False, "exit_code": 0, "label": (description or command)[:120],
                "failed": False, "slept_seconds": waited, "woke_early": bool(woke),
            },
            "tool_output": _bash_output(body, "", command=command, exit_code=0),
        }

    def _check_exited_background_processes(self) -> str:
        manifest = self._load_process_manifest()
        if not manifest:
            return ""
        notices: list[str] = []
        dirty = False
        for pid_text, info in list(manifest.items()):
            if not isinstance(info, Mapping):
                continue
            if info.get("notified_exit"):
                continue
            # The manifest is shared by every conversation of a project folder: only the owner hears about its job.
            owner = str(info.get("conversation_id") or "")
            if owner and owner != str(getattr(self, "conversation_id", None) or owner):
                continue
            try:
                row_pid = int(pid_text)
            except ValueError:
                continue
            if row_pid in self._notified_exited_pids:
                continue
            running, exit_code = self._background_status(row_pid)
            if not running:
                if exit_code is None:
                    recorded_code = info.get("exit_code")
                    if isinstance(recorded_code, int) and not isinstance(recorded_code, bool):
                        exit_code = recorded_code
                self._notified_exited_pids.add(row_pid)
                updated = dict(info)
                updated["notified_exit"] = True
                updated["exit_event_recorded"] = True
                if exit_code is not None and updated.get("exit_code") is None:
                    updated["exit_code"] = exit_code
                manifest[pid_text] = updated
                dirty = True
                cmd = str(info.get("description") or info.get("command") or "").strip()[:200]
                log_path = str(info.get("log_path") or "").strip()
                how = "has exited" if exit_code is None else f"has exited with code {exit_code}"
                if exit_code is not None:
                    how += " (success)" if exit_code == 0 else " (failed)"
                live = self._background_entry(row_pid) or {}
                if live.get("timed_out"):
                    how = f"was stopped by Orin at its {live.get('timeout_seconds')}s timeout"
                tail = self._background_log_text(log_path)[-1_500:].strip() if log_path else ""
                notices.append(
                    f"Background process {row_pid} ({cmd}) {how}."
                    + (f" Last output:\n{tail}\n" if tail else " ")
                    + f"Use read_process_output(pid={row_pid}) to inspect {log_path or 'its output'}."
                )
        if dirty:
            try:
                self._save_process_manifest(manifest)
            except Exception:
                pass
        if not notices:
            return ""
        return "\n\n" + system_reminder("\n".join(notices))

    def _load_process_manifest(self) -> dict[str, dict[str, Any]]:
        try:
            content, _ = self.workspace.read_text(_PROCESS_MANIFEST_PATH)
        except WorkspaceError:
            return {}
        try:
            data = json.loads(content)
        except json.JSONDecodeError:
            return {}
        if isinstance(data, dict):
            return data
        if isinstance(data, list):
            normalized: dict[str, dict[str, Any]] = {}
            for item in data:
                if isinstance(item, Mapping) and item.get("pid") is not None:
                    normalized[str(item["pid"])] = dict(item)
            return normalized
        return {}

    def _save_process_manifest(self, manifest: Mapping[str, Mapping[str, Any]]) -> None:
        # Bounded so a long-running conversation cannot grow this file forever;
        # the oldest tracked processes (by insertion order) fall off first.
        trimmed = dict(list(manifest.items())[-MAX_TRACKED_PROCESSES:])
        serialized = json.dumps(trimmed)
        try:
            target = self.workspace.prepare_write_target(_PROCESS_MANIFEST_PATH)
            tmp_path = target.with_name(f"{target.name}.tmp.{os.getpid()}.{threading.get_ident()}")
            tmp_path.write_text(serialized, encoding="utf-8")
            os.replace(tmp_path, target)
        except Exception:
            self.workspace.write_text(_PROCESS_MANIFEST_PATH, serialized)


MAX_COMMAND_CHARS = 4096


def command_too_long_message(length: int, *, public_names: bool = False) -> str:
    """The refusal for an over-long command line: what to do instead, in one step the model can copy.

    It names the tools as the model sees them (``Write`` in Code mode, ``write_file`` otherwise): a refusal
    is not rewritten to the public names on its way out.
    """
    write = public_name("write_file") if public_names else "write_file"
    edit = public_name("edit_file") if public_names else "edit_file"
    return (
        f"command is too long ({length} > {MAX_COMMAND_CHARS} characters); this call did not run. "
        f"Do not shorten it by splitting it into several commands. Write the script to a file with {write}, "
        "for example .orin/tmp/<name>.mjs (or .orin/tmp/<name>.py), then run that file: "
        "`node .orin/tmp/<name>.mjs` (or `python .orin/tmp/<name>.py`). "
        f"To create or change a project file use {write} or {edit}, not the shell."
    )


class BashInput(ToolInput):
    command: str = Field(description="The command to run.")
    description: str | None = Field(None, description="What the command does, in 5-10 words.")
    timeout: int | None = Field(None, ge=1000, le=600_000, description="Timeout in milliseconds.")
    run_in_background: bool | None = Field(None, description="Start it in the background and return immediately.")
    cwd: str | None = Field(
        None, description="Orin: workspace-relative directory to run in. Defaults to the session's current directory.",
    )


class BashOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stdout: str
    stderr: str
    interrupted: bool
    exitCode: int | None = None
    returnCodeInterpretation: str | None = None
    persistedOutputPath: str | None = None
    persistedOutputSize: int | None = None
    backgroundTaskId: str | None = None


# Tool specs, moved from AgentToolset._build_definitions (W4).
SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        key="run_command",
        description="Run one shell command inside the conversation workspace and return its output. Set background=true for a "
        "server, and for any job that may outlast a couple of minutes (render, long test suite, download, training); it "
        "returns at once and you are told when the job ends, with its exit code and last output, in a later tool result "
        "or before the turn ends. Keep working meanwhile. Never wait with sleep: to block on a background command, call "
        "read_process_output(pid, block=true); for a background subagent, check_subagent(wait_seconds=...). "
        f"A command still running after {FOREGROUND_AUTO_BACKGROUND_SECONDS}s moves to the background on its own: you get "
        "its pid and are told the same way when it ends. For a slow install or build, raise timeout_seconds instead of "
        "splitting it. "
        f"The command line is limited to {MAX_COMMAND_CHARS} characters: write a longer script to a file "
        "(e.g. .orin/tmp/<name>.mjs) with write_file and run that file. "
        f"{BACKGROUND_BROWSER_NOTE}",
        legacy_schema=_schema({
            "command": {**_TEXT, "description": "A single command line, executed non-interactively (stdin is closed)."},
            "description": {**_TEXT, "description": "Short 5-10 word description of what this command does."},
            "background": {
                "type": "boolean",
                "description": "Start without waiting: for servers and for jobs that may outlast a couple of minutes. "
                "You are notified when it ends, with its exit code.",
            },
            "timeout_seconds": {
                "type": "integer", "minimum": 1, "maximum": MAX_COMMAND_TIMEOUT_SECONDS,
                "description": f"The most the command may run, also after it moves to the background on its own. Defaults to {DEFAULT_COMMAND_TIMEOUT_SECONDS}s. Ignored when background=true.",
            },
            "cwd": {**_TEXT, "description": "Workspace-relative directory to run the command from. Defaults to the workspace root."},
        }, ("command",)),
        handler="run_command",
        kind="terminal",
        input_model=BashInput,
        output_model=BashOutput,
        public_description='Run a shell command in the workspace. Prefer the file tools over shell commands for reading, searching and editing files. Give a short description. '
        'Use run_in_background for servers and for jobs that may take more than a couple of minutes (renders, long test suites, downloads): '
        'you are notified when they finish, with the exit code, so never wait with sleep. '
        f'A command still running after {FOREGROUND_AUTO_BACKGROUND_SECONDS}s moves to the background on its own and you are notified the same way. '
        f'The command is limited to {MAX_COMMAND_CHARS} characters: write a longer script to a file (e.g. .orin/tmp/<name>.mjs) with Write and run that file. '
        f'{BACKGROUND_BROWSER_NOTE}',
        policy_tags=("mutates",),
        available=lambda self: (self._enable_terminal),
        order=240,
    ),
)
