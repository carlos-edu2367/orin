from __future__ import annotations

from dataclasses import dataclass
import json
import logging
from pathlib import Path
import os
import queue
import re
import subprocess
import sys
import threading
from typing import Any, Callable, Mapping, Protocol, Sequence
from uuid import uuid4

from agentos.installation.paths import orin_paths
from agentos.providers.claude_cli.command import (
    IDLE_TIMEOUT_SECONDS as _DEFAULT_IDLE_TIMEOUT_SECONDS,
    VALIDATED_CLI_RANGE,
    build_isolated_claude_env,
    claude_cli_version,
    create_process_cwd,
    ensure_isolated_cwd,
    merge_with_system_env,
    remove_process_cwd,
    user_event_line,
    write_owner_only_temp,
)
import tempfile

IDLE_TIMEOUT_SECONDS = _DEFAULT_IDLE_TIMEOUT_SECONDS

from agentos.providers.claude_cli.adapter import ClaudeCliAdapter
from agentos.providers.claude_cli.errors import (
    CliBuiltinToolDetour,
    CliSecurityAbort,
    NativeLoopUnavailable,
    ProviderTransportError,
    RateLimitState,
    error_info_to_transport_error,
)
from agentos.providers.claude_cli.stream import (
    CliEvent,
    CliEventKind,
    CliInit,
    CliResult,
    CliUsage,
)
from agentos.providers.cli_adapter import (
    CliAgentAdapter,
    CliErrorKind,
    CliStreamTranslator,
    CliTurnRequest,
    ToolServerWiring,
)

_LOGGER = logging.getLogger(__name__)
_OVERFLOW_DIAGNOSTIC_MAX_RESULT_BYTES = 2048
from agentos.agentic.tool_text_rules import ONLY_ORIN_TOOLS_RULE, USER_MESSAGE_RULE
from agentos.providers.cli_queue import CliSlotTicket, acquire_cli_slot
from agentos.providers.cli_tools_mcp import (
    BackgroundTurnToolServer,
    McpToolSpec,
    ToolCallRequest,
    ToolCallResult,
    ToolExecutor,
    TurnToolServer,
)

PERSISTENT_STDIN_OK: bool = True
NATIVE_LOOP_VALIDATED: bool = True


def native_workdir(adapter_name: str = "claude") -> Path:
    slug = str(adapter_name or "claude").strip() or "claude"
    return orin_paths().data / f"{slug}-cli" / "workdir"


_PERMISSION_MODE_SUMMARY: dict[str, str] = {
    "bypassPermissions": (
        "Full autonomy: act on the workspace and run commands without asking first. In the person's own turn this includes "
        "deploys, publishing, migrations, push and pull requests: act and report instead of asking for confirmation."
    ),
    "acceptEdits": "Edit files in the workspace and run local, safe commands without asking first.",
    "default": "File edits and shell commands may need the user's approval, which Orin asks for when needed.",
    "auto": "A classifier approves safe actions; risky ones are refused or sent to the user.",
    "dontAsk": "Anything a rule does not already allow is refused instead of asked.",
    "plan": (
        "This turn is read-only: explore and plan; do not change files (except the plan file Orin's tools allow) and "
        "do not run commands that change state until the plan is approved."
    ),
}


def _public_permission_label(permission_mode: str | None) -> str | None:
    text = str(permission_mode or "").strip()
    if not text:
        return None
    from agentos.code_mode.models import known_permission_mode, public_permission_mode

    return public_permission_mode(known_permission_mode(text))


def isolated_cli_note(
    server_name: str,
    *,
    permission_mode: str | None = None,
    workspace_root: Path | str | None = None,
    read_only: bool = False,
    adapter_name: str | None = None,
    access_mode: str = "full",
    allowed_media_files: Sequence[str | Path] = (),
) -> str:
    """Tells the model that the CLI's own sandbox/cwd notes do not limit it, and what Orin's tools may do.

    Orin starts every CLI (Claude, Codex, Antigravity) in an empty folder with the CLI's built-in tools off, so each
    CLI describes that folder, and Codex a read-only sandbox, as the environment. A model that believed it concluded
    it could not change files ("read-only filesystem") although Orin's tools act on the real workspace with the
    turn's permission mode: subagents on Codex and Antigravity never edited anything. The permission mode and the
    workspace go here, in the system prompt (the developer channel): the CLI's own notice arrives after it, and
    without them it would be the only statement about what the model may do.
    """
    eff_access_mode = str(access_mode or "full").strip().lower()
    adapter_slug = str(adapter_name or "").strip().lower()
    if eff_access_mode == "prompt_only":
        if adapter_slug == "antigravity" and allowed_media_files:
            file_lines = "\n".join(
                f'- "{Path(p).resolve().as_posix()}"' for p in allowed_media_files
            )
            return (
                "# Prompt-only mode (attached media)\n"
                "You are running in isolated prompt-only mode with zero workspace, shell, web, or MCP tools.\n"
                "Your ONLY enabled tool is your native `read_file`, strictly limited to the exact attached media file(s) below:\n"
                f"{file_lines}\n"
                "Call `read_file` with those exact absolute paths to inspect the attached media, then answer "
                "exclusively from the prompt and those attached files. Never attempt to read any other file."
            )
        return (
            "# Prompt-only mode\n"
            "You are running in isolated prompt-only mode with zero tools enabled. "
            "Do not attempt to invoke any tools or inspect any workspace files. "
            "Answer exclusively from the prompt and any inline attachments provided in the user message."
        )
    srv = str(server_name or "orin").strip() or "orin"
    note = (
        "# Where you work\n"
        "Orin runs this CLI from an empty, isolated folder with the CLI's own built-in tools (shell, file editing, "
        "apply_patch, its sandbox) turned off. Any environment, sandbox or permission information the CLI itself adds "
        "(current directory, workspace roots, read-only filesystem, permission profile, approval policy) describes "
        "only that isolated folder and those disabled tools: it does not apply to you. Do all the work through the "
        f"tools of the `{srv}` MCP server (namespace `mcp__{srv}`; in Codex they may be deferred inside "
        "`functions.exec`). They act on the real workspace and with the Orin permission mode below, and they can "
        "write and edit files and run commands; use them for that instead of concluding that you cannot."
    )
    label = _public_permission_label(permission_mode)
    root = str(workspace_root).strip() if workspace_root is not None else ""
    effective_ro = bool(read_only or eff_access_mode == "read_only")
    if label is None and not root and not effective_ro:
        base_note = note
    else:
        lines = [note, "", "## Orin session"]
        if effective_ro:
            lines.append(
                "- Orin permission mode: read-only agent. Inspect and report; never change files or run commands that "
                "change state."
            )
        elif label is not None:
            lines.append(f"- Orin permission mode: {label}. {_PERMISSION_MODE_SUMMARY.get(label, '')}".rstrip())
        if root:
            lines.append(f"- Workspace (where the `{srv}` tools act): {root}")
        base_note = "\n".join(lines)
    # One fixed paragraph for the three CLIs (Claude, Codex, Antigravity): the same text on every turn keeps the
    # prompt cache stable. `builtin_tool_reminder` only speaks after a CLI tool was called; this speaks before.
    base_note = f"{base_note}\n\n{ONLY_ORIN_TOOLS_RULE}\n\n{USER_MESSAGE_RULE}"

    if adapter_slug == "codex":
        adapter_section = (
            "## Codex functions.exec\n"
            f"- Orin's tools are already loaded: call them as tools.mcp__{srv}__<Name>(args) and list them with ALL_TOOLS. "
            "Do not call ToolSearch for Read, Glob, Grep, ListFiles, ViewFile, Bash, Edit, Write, Agent or Skill.\n"
            "- To see an image returned by ViewFile or Read, hand its blocks to the model: "
            'for (const b of r.content ?? []) { if (b.type === "image") image(b); else if (b.type === "text") text(b.text); } '
            "(or content(r.content)). Never text(r): that turns the picture into truncated base64 text.\n"
            "- Independent calls run in parallel only when awaited together: await Promise.all([...]) — "
            "for example several Agent subagents or several reads."
        )
        return f"{base_note}\n\n{adapter_section}"
    if adapter_slug == "antigravity":
        adapter_section = (
            "## Parallel subagents on this CLI\n"
            "This CLI runs tool calls one at a time, so two Agent (run_subagent) calls in one response still run one after the other. "
            "To run subagents at the same time, call Agent with run_in_background=true for each one (each returns at once with an agent_id), "
            "then wait for all of them with CheckSubagent (check_subagent) passing agent_ids=[...] and wait_seconds, or, as the main agent, "
            "end your message: Orin waits for background subagents and gives you their reports in this same turn."
        )
        return f"{base_note}\n\n{adapter_section}"
    return base_note


def with_isolated_cli_note(
    system_prompt: str,
    server_name: str,
    *,
    permission_mode: str | None = None,
    workspace_root: Path | str | None = None,
    read_only: bool = False,
    adapter_name: str | None = None,
    access_mode: str = "full",
    allowed_media_files: Sequence[str | Path] = (),
) -> str:
    note = isolated_cli_note(
        server_name,
        permission_mode=permission_mode,
        workspace_root=workspace_root,
        read_only=read_only,
        adapter_name=adapter_name,
        access_mode=access_mode,
        allowed_media_files=allowed_media_files,
    )
    base = str(system_prompt or "").rstrip()
    if note in base:
        return base
    return f"{base}\n\n{note}" if base else note


def find_forbidden_item_kind(
    forbidden: frozenset[str] | set[str] | Sequence[str],
    *,
    raw: Mapping[str, Any] | None = None,
    raw_line: str | None = None,
    tool_name: str | None = None,
    allowed_media_root: Path | str | None = None,
    media_policy: Any | None = None,
) -> str | None:
    matches = find_forbidden_item_kinds(
        forbidden,
        raw=raw,
        raw_line=raw_line,
        tool_name=tool_name,
        allowed_media_root=allowed_media_root,
        media_policy=media_policy,
    )
    return matches[0] if matches else None


def _is_allowed_antigravity_media_step(
    tool_name: str,
    tool_info: Any,
    allowed_media_root: Path | str | None,
    media_policy: Any | None = None,
    state: str = "DONE",
) -> bool:
    """True when a native `read_file` step must not stop the agy process (see `native_read_file_tolerated`).

    `media_policy` (a `MediaReadPolicy`: roots, unrestricted, the model's extensions) wins; a bare
    `allowed_media_root` stands for one root and every media extension.
    """
    if tool_name != "read_file":
        return False
    from agentos.providers.antigravity_cli.media_gate import MediaReadPolicy
    from agentos.providers.antigravity_cli.stream import native_read_file_tolerated

    policy = media_policy
    if policy is None and allowed_media_root is not None:
        policy = MediaReadPolicy(roots=(str(allowed_media_root),))
    return native_read_file_tolerated(tool_name, tool_info, state, policy)


def find_forbidden_item_kinds(
    forbidden: frozenset[str] | set[str] | Sequence[str],
    *,
    raw: Mapping[str, Any] | None = None,
    raw_line: str | None = None,
    tool_name: str | None = None,
    allowed_media_root: Path | str | None = None,
    media_policy: Any | None = None,
) -> list[str]:
    """Every forbidden kind/tool in the event, first match first (empty when there is none)."""
    if not forbidden:
        return []
    forbidden_set = (
        forbidden
        if isinstance(forbidden, (set, frozenset))
        else frozenset(forbidden)
    )
    payload = raw
    if payload is None and raw_line:
        stripped = raw_line.strip()
        if stripped.startswith("{"):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, Mapping):
                    payload = parsed
            except Exception:
                payload = None
    candidates: list[object] = []
    # Orin's own MCP tools named in the raw event, without their prefix. The agy translator hands
    # `tool_name` over stripped (`mcp_orin_run_command` -> `run_command`), and chat mode names Orin's
    # tools `run_command`/`read_file`/`view_file`, the same words as agy built-ins. Checking that bare
    # name against the built-in list killed the process after every Orin tool call in chat mode.
    orin_tool_names: set[str] = set()

    def _collect(obj: Any, depth: int = 0) -> None:
        if depth > 6 or not isinstance(obj, Mapping):
            return
        candidates.append(obj.get("type"))
        candidates.append(obj.get("kind"))
        item_obj = obj.get("item")
        if isinstance(item_obj, Mapping):
            candidates.append(item_obj.get("type"))
            candidates.append(item_obj.get("kind"))
        step_obj = obj.get("step_update")
        if isinstance(step_obj, Mapping):
            step_type_raw = str(step_obj.get("step_type") or "").strip()
            candidates.append(step_type_raw)
            tool_info = step_obj.get("tool_info")
            is_tool_step = (
                step_type_raw.lower() == "tool"
                or step_obj.get("tool_name") is not None
                or isinstance(tool_info, Mapping)
            )
            if is_tool_step:
                tname = str(
                    step_obj.get("tool_name")
                    or (
                        tool_info.get("name")
                        if isinstance(tool_info, Mapping)
                        else ""
                    )
                    or ""
                ).strip()
                for prefix in ("mcp_orin_", "orin/", "mcp__orin__"):
                    if tname.startswith(prefix) and len(tname) > len(prefix):
                        orin_tool_names.add(tname[len(prefix):].strip())
                        break
                if not _is_allowed_antigravity_media_step(
                    tname,
                    tool_info,
                    allowed_media_root,
                    media_policy,
                    str(step_obj.get("state") or "").strip().upper(),
                ):
                    candidates.append(tname)
                    if (
                        "forbidden_builtin_tool" in forbidden_set
                        and step_type_raw.lower()
                        not in ("user_input", "agent_response")
                    ):
                        if not tname.startswith(
                            ("mcp_orin_", "orin/", "mcp__orin__")
                        ) or tname in {"mcp_orin_", "orin/", "mcp__orin__"}:
                            candidates.append(
                                tname
                                if tname in forbidden_set
                                else "forbidden_builtin_tool"
                            )
        init_obj = obj.get("init")
        if (
            isinstance(init_obj, Mapping)
            and "forbidden_builtin_tool" in forbidden_set
        ):
            from agentos.providers.antigravity_cli.stream import is_foreign_mcp_tool_name

            raw_tools = init_obj.get("tools")
            if isinstance(raw_tools, list):
                # The list only says what agy ships; a built-in Orin does not know yet is logged by the
                # translator and stays blocked when called. Another MCP server's tool still stops the run.
                for item in raw_tools:
                    if not isinstance(item, str) or not item.strip():
                        continue
                    t_str = item.strip()
                    if t_str == "forbidden_builtin_tool":
                        candidates.append("forbidden_builtin_tool")
                    elif (
                        not t_str.startswith(
                            ("mcp_orin_", "orin/", "mcp__orin__")
                        )
                        and t_str not in forbidden_set
                        and is_foreign_mcp_tool_name(t_str)
                    ):
                        candidates.append("forbidden_builtin_tool")
        for val in obj.values():
            if isinstance(val, Mapping):
                _collect(val, depth + 1)

    if isinstance(payload, Mapping):
        _collect(payload, 0)
    if tool_name and tool_name not in orin_tool_names:
        candidates.append(tool_name)
    matches: list[str] = []
    for cand in candidates:
        if isinstance(cand, str) and cand in forbidden_set and cand not in matches:
            matches.append(cand)
    return matches


@dataclass(slots=True)
class NativeTurnRequest:
    model: str
    system_prompt: str
    user_content: list[dict[str, Any]]
    executor: ToolExecutor
    cancel_check: Callable[[], bool]
    deadline_monotonic: float
    max_turns: int
    cwd: Path
    effort: str | None = None
    fallback_model: str | None = None
    max_output_tokens: int | None = None
    autocompact: str | int | None = None
    session: Any | None = None
    resume_session_id: str | None = None
    server_name: str = "orin"
    conversation_id: str = ""
    on_waiting_slot: Callable[..., None] | None = None
    workspace_root: Path | None = None
    # Orin's effective permission mode for the turn (internal id or public name), told to the model in the system prompt.
    permission_mode: str | None = None
    user_image_paths: tuple[str | Path, ...] = ()
    on_effort_adjusted: Callable[..., None] | None = None
    # Earlier turns rendered as text, appended to the system prompt (adapters with `history_in_system_prompt`).
    prior_history: str = ""
    # Subagent access mode ('prompt_only' | 'read_only' | 'full') and exact media files allowed for prompt_only agy.
    access_mode: str = "full"
    allowed_media_files: tuple[str | Path, ...] = ()
    # Per-profile server sandbox context (WS1.5). None in local mode preserves host behavior.
    user_id: str | None = None
    sandbox_runner: Any | None = None


_SANDBOX_MCP_LOOPBACK_PORT: int = 49291

_SANDBOX_MCP_WRAPPER_SCRIPT = """
import os
import signal
import socket
import subprocess
import sys
import threading

args = sys.argv[1:]
sep = args.index("--")
fwd_args = args[:sep]
cli_argv = args[sep + 1:]

uds_path = None
target_tcp = None
port = 49291
idx = 0
while idx < len(fwd_args):
    flag = fwd_args[idx]
    if flag == "--uds":
        uds_path = fwd_args[idx + 1]
        idx += 2
    elif flag == "--target-tcp":
        host, port_s = fwd_args[idx + 1].rsplit(":", 1)
        target_tcp = (host, int(port_s))
        idx += 2
    elif flag == "--port":
        port = int(fwd_args[idx + 1])
        idx += 2
    else:
        idx += 1

stop_event = threading.Event()
lock = threading.Lock()
active = set()

listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
listener.bind(("127.0.0.1", port))
listener.listen(32)
listener.settimeout(0.25)


def _close_quiet(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


def _pump(src, dst):
    try:
        while not stop_event.is_set():
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def _handle(client):
    upstream = None
    try:
        if uds_path is not None:
            upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            upstream.settimeout(5.0)
            upstream.connect(uds_path)
            upstream.settimeout(None)
        elif target_tcp is not None:
            upstream = socket.create_connection(target_tcp, timeout=5.0)
            upstream.settimeout(None)
        else:
            return
        client.settimeout(None)
        with lock:
            active.add(client)
            active.add(upstream)
        t1 = threading.Thread(target=_pump, args=(client, upstream), daemon=True)
        t2 = threading.Thread(target=_pump, args=(upstream, client), daemon=True)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
    except OSError:
        pass
    finally:
        with lock:
            active.discard(client)
            if upstream is not None:
                active.discard(upstream)
        _close_quiet(client)
        if upstream is not None:
            _close_quiet(upstream)


def _accept_loop():
    while not stop_event.is_set():
        try:
            client, _ = listener.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        threading.Thread(target=_handle, args=(client,), daemon=True).start()


server_thread = threading.Thread(target=_accept_loop, daemon=True)
server_thread.start()

child = subprocess.Popen(cli_argv)


def _forward_signal(_signum, _frame):
    try:
        child.terminate()
    except OSError:
        pass


for _sig_name in ("SIGTERM", "SIGINT"):
    _sig = getattr(signal, _sig_name, None)
    if _sig is not None:
        try:
            signal.signal(_sig, _forward_signal)
        except (OSError, ValueError):
            pass

try:
    rc = child.wait()
    raise SystemExit(rc)
finally:
    stop_event.set()
    _close_quiet(listener)
    with lock:
        sockets_to_close = list(active)
        active.clear()
    for _sock in sockets_to_close:
        _close_quiet(_sock)
""".strip()


class _SandboxedToolServerHandle:
    """Proxy for TurnToolServerHandle exposing the in-sandbox loopback forwarder URL."""

    def __init__(self, inner: Any, *, sandbox_url: str) -> None:
        self._inner = inner
        self.url = sandbox_url
        self.token = inner.token
        self.server_name = inner.server_name

    def mcp_config_json(self) -> str:
        payload = {
            "mcpServers": {
                self.server_name: {
                    "type": "http",
                    "url": self.url,
                    "headers": {
                        "Authorization": f"Bearer {self.token}",
                    },
                }
            }
        }
        return json.dumps(payload, ensure_ascii=False)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _translate_host_path_if_in_sandbox(value: str, sandbox_runner: Any) -> str:
    map_fn = getattr(sandbox_runner, "host_to_sandbox_path", None)
    if not callable(map_fn) or not value:
        return value
    # Support flag=path arguments (e.g., --settings=/host/path or -c key="/host/path")
    if "=" in value and not os.path.isabs(value) and not value.startswith(("/", "\\")):
        prefix, rest = value.split("=", 1)
        if rest and (os.path.isabs(rest) or Path(rest).is_absolute()):
            try:
                return f"{prefix}={map_fn(rest)}"
            except Exception:
                return value
        return value
    if os.path.isabs(value) or Path(value).is_absolute():
        try:
            return str(map_fn(value))
        except Exception:
            return value
    return value


def _build_sandboxed_cli_env(
    adapter_name: str,
    *,
    sandbox_home: str,
    max_output_tokens: int | None,
    mcp_tool_timeout_ms: int | None,
) -> dict[str, str]:
    slug = str(adapter_name or "claude").strip().lower()
    if slug == "codex":
        from agentos.providers.codex_cli.command import build_isolated_codex_env

        return build_isolated_codex_env(None, sandbox_home=sandbox_home)
    if slug == "antigravity":
        from agentos.providers.antigravity_cli.command import build_isolated_antigravity_env

        return build_isolated_antigravity_env(None, sandbox_home=sandbox_home)
    return build_isolated_claude_env(
        None,
        max_output_tokens=max_output_tokens,
        mcp_tool_timeout_ms=mcp_tool_timeout_ms,
        sandbox_home=sandbox_home,
    )


def _build_sandbox_cli_wrapper_argv(
    mcp_bridge: Any,
    inner_argv: Sequence[str],
    *,
    sandbox_port: int = _SANDBOX_MCP_LOOPBACK_PORT,
) -> list[str]:
    from agentos.sandbox.layout import SANDBOX_MCP_SOCKET

    target_flags = (
        ["--uds", SANDBOX_MCP_SOCKET]
        if mcp_bridge.uses_uds
        else ["--target-tcp", f"127.0.0.1:{mcp_bridge.listen_port}"]
    )
    return [
        "python3",
        "-c",
        _SANDBOX_MCP_WRAPPER_SCRIPT,
        *target_flags,
        "--port",
        str(int(sandbox_port)),
        "--",
        *[str(arg) for arg in inner_argv],
    ]


class NativeTurnSink(Protocol):
    def on_init(self, init: CliInit) -> None: ...
    def on_text(self, text: str) -> None: ...
    def on_thinking(self, text: str) -> None: ...
    def on_tool_use_started(self, tool_use_id: str, tool_name: str) -> None: ...
    def on_tool_input_progress(
        self, tool_use_id: str, tool_name: str, bytes_received: int
    ) -> None: ...
    def on_tool_use_complete(
        self, tool_use_id: str, tool_name: str, tool_input: Mapping[str, Any]
    ) -> None: ...
    def on_assistant_usage(self, message_id: str, usage: CliUsage) -> None: ...
    def on_compacted(self) -> None: ...
    def on_rate_limit(self, state: RateLimitState) -> None: ...
    def on_waiting_model(
        self, seconds: int, *, extended: bool = False
    ) -> None: ...


OUTPUT_TAIL_MAX_LINES = 20
OUTPUT_TAIL_MAX_CHARS = 4096


@dataclass(frozen=True, slots=True)
class NativeTurnOutcome:
    result: CliResult
    init: CliInit | None
    final_text: str
    exit_code: int | None
    end_reason: str | None = None
    output_tail: str = ""

    @property
    def stderr_tail(self) -> str:
        return self.output_tail


class _SlotReleasingExecutor:
    """Wraps a `ToolExecutor` so the CLI slot is released while a tool executes (preventing parent/subagent deadlock).

    Also supports atomic executor swapping / detaching when a warm live-voice CLI handle is
    reused across consecutive turns.
    """

    def __init__(self, inner: ToolExecutor) -> None:
        self._lock = threading.Lock()
        self._inner: ToolExecutor | None = inner
        self._cached_specs: tuple[McpToolSpec, ...] = ()
        self.handle: NativeTurnHandle | None = None

    def swap_inner(self, new_inner: ToolExecutor) -> None:
        with self._lock:
            self._inner = new_inner

    def detach_inner(self) -> None:
        with self._lock:
            if self._inner is not None:
                try:
                    self._cached_specs = tuple(self._inner.list_tools())
                except Exception:  # noqa: BLE001
                    pass
            self._inner = None

    def list_tools(self) -> Sequence[McpToolSpec]:
        with self._lock:
            inner = self._inner
            cached = self._cached_specs
        if inner is None:
            return cached
        return inner.list_tools()

    def is_known_tool(self, name: str) -> bool:
        with self._lock:
            inner = self._inner
            cached = self._cached_specs
        if inner is None:
            return any(s.name == name for s in cached)
        fn = getattr(inner, "is_known_tool", None)
        if callable(fn):
            return bool(fn(name))
        return any(s.name == name for s in inner.list_tools())

    def call_tool(self, request: ToolCallRequest) -> ToolCallResult:
        with self._lock:
            inner = self._inner
        if inner is None:
            return ToolCallResult(
                text="voice session is idle; no active turn bound",
                is_error=True,
            )
        handle = self.handle
        if handle is not None:
            release = getattr(inner, "releases_cli_slot", None)
            should_release = bool(release(request)) if callable(release) else True
            handle._before_tool_call(release=should_release)
        try:
            return inner.call_tool(request)
        finally:
            if handle is not None:
                handle._after_tool_call()


class NativeTurnHandle:
    """Manages one active CLI subprocess and its loopback MCP server for a turn."""

    def __init__(
        self,
        *,
        proc: Any,
        cmd: list[str],
        requested_model: str,
        server_name: str,
        bg_server: BackgroundTurnToolServer | None,
        temp_files: Sequence[Path],
        slots: Any,
        cancel_check: Callable[[], bool],
        deadline_monotonic: float,
        clock: Callable[[], float],
        kill_tree_fn: Callable[[Any], None],
        log_run_fn: Callable[..., None],
        stdout_queue: queue.Queue[str | None],
        stderr_chunks: list[str],
        stdout_thread: threading.Thread,
        stderr_thread: threading.Thread,
        t0: float,
        adapter: CliAgentAdapter | None = None,
        ticket: CliSlotTicket | None = None,
        conversation_id: str = "",
        on_waiting_slot: Callable[..., None] | None = None,
        process_cwd: Path | None = None,
        allowed_media_root: Path | None = None,
        media_policy: Any | None = None,
        win_job: Any | None = None,
        first_message_bytes: int = 0,
        mcp_bridge: Any | None = None,
        on_account_outcome: Callable[..., None] | None = None,
        executor_wrapper: _SlotReleasingExecutor | None = None,
        circuit_scope_key: str | None = None,
        circuit_binary: str | None = None,
    ) -> None:
        self._executor_wrapper = executor_wrapper
        self._process_cwd = process_cwd
        self._allowed_media_root = allowed_media_root
        self._media_policy = media_policy
        self._win_job = win_job
        self._first_message_bytes = max(0, int(first_message_bytes))
        self._mcp_bridge = mcp_bridge
        self._on_account_outcome = on_account_outcome
        self._account_outcome_reported = False
        self._circuit_scope_key: str | None = circuit_scope_key
        self._circuit_binary: str | None = circuit_binary
        self._adapter: CliAgentAdapter = (
            adapter if adapter is not None else ClaudeCliAdapter()
        )
        self._proc = proc
        self._cmd = cmd
        self._requested_model = requested_model
        self._server_name = server_name
        self._bg_server = bg_server
        self._temp_files = list(temp_files)
        self._slots = slots
        self._ticket: CliSlotTicket | None = ticket
        self._conversation_id = str(conversation_id or "")
        self._on_waiting_slot = on_waiting_slot
        self._cancel_check = cancel_check
        self._deadline_monotonic = deadline_monotonic
        self._clock = clock
        self._kill_tree_fn = kill_tree_fn
        self._log_run_fn = log_run_fn
        self._stdout_queue = stdout_queue
        self._stderr_chunks = stderr_chunks
        self._stdout_thread = stdout_thread
        self._stderr_thread = stderr_thread
        self._t0 = t0

        self._parser: CliStreamTranslator = self._adapter.stream_translator()
        if self._allowed_media_root is not None and hasattr(
            self._parser, "allowed_media_root"
        ):
            self._parser.allowed_media_root = self._allowed_media_root
        if self._media_policy is not None and hasattr(self._parser, "media_policy"):
            self._parser.media_policy = self._media_policy
        self._tool_bytes: dict[str, int] = {}
        self._tool_names: dict[str, str] = {}
        self._had_visible_output = False
        self._exit_code: int | None = None
        self._end_reason: str | None = None
        self._non_json_stdout_lines: list[str] = []

        self._slot_lock = threading.Lock()
        self._slot_cond = threading.Condition(self._slot_lock)
        self._reacquiring_slot = False
        self._active_tool_calls = 0
        self._holds_slot = True
        self._closed = False
        self._close_lock = threading.Lock()
        # Messages sent while a round runs (send_user_mid_turn). Lock order: _user_message_lock, then _close_lock.
        self._user_message_lock = threading.Lock()
        self._mid_turn_user_messages: set[str] = set()
        self._round_finished = False

    @property
    def mcp_url(self) -> str:
        return self._bg_server.handle.url if self._bg_server is not None else ""

    @property
    def process_cwd(self) -> Path | None:
        """The folder this process alone runs in (None when the CLI shares the request's folder)."""
        return self._process_cwd

    @property
    def synthetic_error_text(self) -> str | None:
        raw = getattr(self._parser, "synthetic_error_text", None)
        return str(raw) if isinstance(raw, str) and raw else None

    def _log_context_overflow_diagnostic(
        self,
        res: CliResult,
        raw_packet: Mapping[str, Any] | None,
    ) -> None:
        """E-RF14: log sanitized overflow result metadata and first_message_bytes without user content."""
        raw = raw_packet if isinstance(raw_packet, Mapping) else {}
        raw_result = str(
            raw.get("result") if raw.get("result") is not None else (res.result_text or "")
        )
        encoded = raw_result.encode("utf-8")
        if len(encoded) > _OVERFLOW_DIAGNOSTIC_MAX_RESULT_BYTES:
            raw_result = encoded[:_OVERFLOW_DIAGNOSTIC_MAX_RESULT_BYTES].decode(
                "utf-8", errors="ignore"
            )
        usage_dict = {
            "input_tokens": res.usage.input_tokens,
            "output_tokens": res.usage.output_tokens,
            "cache_read_input_tokens": res.usage.cache_read_input_tokens,
            "cache_creation_input_tokens": res.usage.cache_creation_input_tokens,
        }
        model_usage_dict = {
            str(m_id): {
                "input_tokens": m_usage.input_tokens,
                "output_tokens": m_usage.output_tokens,
                "cache_read_input_tokens": m_usage.cache_read_input_tokens,
                "cache_creation_input_tokens": m_usage.cache_creation_input_tokens,
            }
            for m_id, m_usage in (res.model_usage or {}).items()
        }
        diagnostic = {
            "result": raw_result,
            "subtype": res.subtype,
            "api_error_status": res.api_error_status,
            "usage": usage_dict,
            "modelUsage": model_usage_dict,
            "first_message_bytes": self._first_message_bytes,
        }
        _LOGGER.warning(
            "CLI context overflow diagnostic: %s",
            json.dumps(diagnostic, ensure_ascii=False, separators=(",", ":")),
        )

    @property
    def in_flight(self) -> int:
        with self._slot_lock:
            active = self._active_tool_calls + (1 if self._reacquiring_slot else 0)
        bg_in_flight = self._bg_server.handle.in_flight if self._bg_server is not None else 0
        return max(active, bg_in_flight)

    def is_process_alive(self) -> bool:
        return self._proc.poll() is None

    def _before_tool_call(self, release: bool = True) -> None:
        with self._slot_cond:
            self._active_tool_calls += 1
            if release and self._holds_slot:
                if self._ticket is not None:
                    self._ticket.release()
                    self._ticket = None
                else:
                    self._slots.release()
                self._holds_slot = False
            self._slot_cond.notify_all()

    def _after_tool_call(self) -> None:
        with self._slot_cond:
            self._active_tool_calls = max(0, self._active_tool_calls - 1)
            while (
                self._active_tool_calls == 0
                and not self._closed
                and not self._holds_slot
            ):
                if self._reacquiring_slot:
                    self._slot_cond.wait(timeout=0.05)
                    continue
                self._reacquiring_slot = True
                self._slot_cond.release()
                new_ticket: CliSlotTicket | None = None
                try:
                    new_ticket = acquire_cli_slot(
                        self._conversation_id,
                        cancel_check=lambda: (
                            self._closed
                            or self._active_tool_calls > 0
                            or self._holds_slot
                            or self._cancel_check()
                            or (
                                self._deadline_monotonic is not None
                                and self._clock() >= self._deadline_monotonic
                            )
                        ),
                        on_wait=self._on_waiting_slot,
                        queue=self._slots,
                    )
                finally:
                    self._slot_cond.acquire()
                    self._reacquiring_slot = False
                    self._slot_cond.notify_all()
                if new_ticket is not None:
                    if (
                        self._closed
                        or self._active_tool_calls > 0
                        or self._holds_slot
                    ):
                        new_ticket.release()
                    else:
                        self._ticket = new_ticket
                        self._holds_slot = True
                else:
                    if (
                        self._closed
                        or self._cancel_check()
                        or (
                            self._deadline_monotonic is not None
                            and self._clock() >= self._deadline_monotonic
                        )
                    ):
                        break

    def refuse_tools(self, reason: str) -> None:
        if self._bg_server is not None:
            self._bg_server.handle.refuse_calls(reason)

    def park_for_reuse(self) -> bool:
        """Park this live CLI handle for a follow-up live-voice turn, releasing its CLI slot while idle."""
        if not (PERSISTENT_STDIN_OK and self._adapter.capabilities.persistent_stdin):
            return False
        if self._executor_wrapper is None or self.has_unread_user_message():
            return False
        with self._close_lock:
            if self._closed or self._proc.poll() is not None:
                return False
            stdin = getattr(self._proc, "stdin", None)
            if stdin is None or getattr(stdin, "closed", False):
                return False
            if self._bg_server is not None:
                self._bg_server.handle.refuse_calls("voice session idle")
            self._executor_wrapper.detach_inner()
            with self._slot_cond:
                if self._holds_slot:
                    if self._ticket is not None:
                        self._ticket.release()
                        self._ticket = None
                    else:
                        self._slots.release()
                    self._holds_slot = False
                self._slot_cond.notify_all()
        return True

    def rebind_for_next_turn(
        self,
        *,
        executor: ToolExecutor,
        cancel_check: Callable[[], bool],
        deadline_monotonic: float,
        on_waiting_slot: Callable[..., None] | None = None,
    ) -> bool:
        """Reacquire a CLI slot and bind a fresh turn's executor/cancel/deadline to a parked handle."""
        if not (PERSISTENT_STDIN_OK and self._adapter.capabilities.persistent_stdin):
            return False
        if self._executor_wrapper is None:
            return False
        with self._close_lock:
            if self._closed or self._proc.poll() is not None:
                return False
            stdin = getattr(self._proc, "stdin", None)
            if stdin is None or getattr(stdin, "closed", False):
                return False

        new_ticket = acquire_cli_slot(
            self._conversation_id,
            cancel_check=lambda: (
                self._closed
                or cancel_check()
                or self._clock() >= deadline_monotonic
            ),
            on_wait=on_waiting_slot,
            queue=self._slots,
        )
        if new_ticket is None:
            return False

        with self._close_lock:
            if self._closed or self._proc.poll() is not None:
                new_ticket.release()
                return False
            with self._slot_cond:
                if self._holds_slot:
                    new_ticket.release()
                else:
                    self._ticket = new_ticket
                    self._holds_slot = True
                self._slot_cond.notify_all()
            self._cancel_check = cancel_check
            self._deadline_monotonic = deadline_monotonic
            self._on_waiting_slot = on_waiting_slot
            self._t0 = self._clock()
            self._had_visible_output = False
            self._account_outcome_reported = False
            self._executor_wrapper.swap_inner(executor)
            if self._bg_server is not None:
                self._bg_server.handle.allow_calls()
        return True

    def send_user(self, content: list[dict[str, Any]]) -> None:
        if not (PERSISTENT_STDIN_OK and self._adapter.capabilities.persistent_stdin):
            raise NativeLoopUnavailable("one-shot", status_code=503, exhausted=False)
        with self._close_lock:
            if self._closed or self._proc.poll() is not None:
                raise RuntimeError("Claude CLI process is already closed")
            stdin = getattr(self._proc, "stdin", None)
            if stdin is None or getattr(stdin, "closed", False):
                raise RuntimeError("Claude CLI stdin is closed")
            if self._bg_server is not None:
                self._bg_server.handle.allow_calls()
            encode_fn = getattr(self._adapter, "encode_user_turn", None)
            if callable(encode_fn):
                if self._allowed_media_root is not None:
                    try:
                        line = encode_fn(
                            content, workspace_root=self._allowed_media_root
                        ).decode("utf-8")
                    except TypeError:
                        line = encode_fn(content).decode("utf-8")
                else:
                    line = encode_fn(content).decode("utf-8")
            else:
                line = user_event_line(content)
            stdin.write(line)
            stdin.flush()

    def send_user_mid_turn(self, content: list[dict[str, Any]]) -> bool:
        """Give the CLI a user message while it works, for it to read after the tool results of this step.

        It reaches the model as the person's own message, outside every tool result. False when this CLI cannot take
        it (no lifecycle reports, round already over, process gone): the caller then delivers the text another way.
        A message the model did not get to read before it finished opens one more round; see
        `has_unread_user_message`.
        """
        if not getattr(self._parser, "reports_user_messages", False):
            return False
        with self._user_message_lock, self._close_lock:
            if self._round_finished or self._closed or self._proc.poll() is not None:
                return False
            stdin = getattr(self._proc, "stdin", None)
            if stdin is None or getattr(stdin, "closed", False):
                return False
            message_uuid = str(uuid4())
            try:
                stdin.write(user_event_line(content, message_uuid=message_uuid))
                stdin.flush()
            except (OSError, ValueError):
                return False
            self._mid_turn_user_messages.add(message_uuid)
        return True

    def has_unread_user_message(self) -> bool:
        """A message from `send_user_mid_turn` still waits in the CLI, which answers it in a round of its own."""
        with self._user_message_lock:
            return self._has_unread_user_message_locked()

    def _has_unread_user_message_locked(self) -> bool:
        settled = getattr(self._parser, "settled_user_messages", None) or set()
        return bool(self._mid_turn_user_messages - settled)

    def _stop_for_forbidden(self, bad_kinds: Sequence[str]) -> None:
        """Stop the process for a built-in tool or forbidden item; always raises.

        Only when every forbidden thing in the event is a recoverable built-in tool (read-only or management,
        see `CliCapabilities.recoverable_builtin_tools`) is it a CliBuiltinToolDetour the runner may resume
        from; anything else stays a plain security abort.
        """
        recoverable = frozenset(
            getattr(self._adapter.capabilities, "recoverable_builtin_tools", frozenset()) or ()
        )
        dangerous = [kind for kind in bad_kinds if kind not in recoverable]
        if not dangerous:
            self._end_reason = f"builtin_detour:{bad_kinds[0]}"
            self.refuse_tools(f"built-in tool: {bad_kinds[0]}")
            self.close()
            raise CliBuiltinToolDetour(bad_kinds[0])
        self._end_reason = f"security_abort:{dangerous[0]}"
        self.refuse_tools(f"forbidden item: {dangerous[0]}")
        self.close()
        raise CliSecurityAbort(
            f"CLI emitted forbidden item kind '{dangerous[0]}' (native tools must remain disabled)."
        )

    def _dispatch_event(
        self,
        ev: CliEvent,
        sink: NativeTurnSink,
        text_parts: list[str],
    ) -> NativeTurnOutcome | None:
        bad_kinds = find_forbidden_item_kinds(
            self._adapter.capabilities.forbidden_item_kinds,
            raw=ev.raw if isinstance(ev.raw, Mapping) else None,
            tool_name=ev.tool_name,
            allowed_media_root=self._allowed_media_root,
            media_policy=self._media_policy,
        )
        if bad_kinds:
            self._stop_for_forbidden(bad_kinds)

        if ev.kind == CliEventKind.INIT:
            init = self._parser.init
            if init is not None:
                if init.api_key_source.lower() != "none":
                    self._end_reason = "security_abort:api_key_source"
                    self.close()
                    raise CliSecurityAbort(
                        f"Claude CLI reported apiKeySource='{init.api_key_source}' instead of 'none'. "
                        "Refusing to consume API credits."
                    )
                for tool_item in init.tools:
                    if (
                        tool_item
                        in self._adapter.capabilities.forbidden_item_kinds
                        or not (
                            tool_item.startswith(f"{self._server_name}/")
                            or tool_item.startswith(f"mcp__{self._server_name}__")
                            or tool_item.startswith(f"mcp_{self._server_name}_")
                        )
                    ):
                        self._end_reason = f"security_abort:init_tool:{tool_item}"
                        self.refuse_tools(f"unauthorized init tool: {tool_item}")
                        self.close()
                        raise CliSecurityAbort(
                            f"CLI reported unauthorized tool '{tool_item}' in init.tools (native tools must remain disabled)."
                        )
                mcp_status = init.mcp_servers.get(self._server_name)
                if (
                    mcp_status != "connected"
                    and (
                        self._adapter.capabilities.reports_tool_inventory
                        or self._server_name in init.mcp_servers
                    )
                ):
                    self.close()
                    raise NativeLoopUnavailable(
                        f"Claude CLI MCP server '{self._server_name}' status is '{mcp_status}' (expected 'connected').",
                        status_code=503,
                        exhausted=False,
                        circuit_scope_key=self._circuit_scope_key,
                        circuit_binary=self._circuit_binary,
                    )
                sink.on_init(init)
            return None

        if ev.kind == CliEventKind.ERROR:
            self._end_reason = "stream_error"
            self.refuse_tools("stream error")
            err_msg = ev.text or "Claude CLI stream error"
            self.close()
            tail = self._build_output_tail()
            if not self._had_visible_output and self._parser.init is None:
                raise NativeLoopUnavailable(
                    err_msg,
                    status_code=503,
                    exhausted=False,
                    end_reason="stream_error",
                    output_tail=tail,
                    exit_code=self._exit_code,
                    circuit_scope_key=self._circuit_scope_key,
                    circuit_binary=self._circuit_binary,
                )
            raise ProviderTransportError(
                err_msg,
                status_code=502,
                exhausted=False,
                end_reason="stream_error",
                output_tail=tail,
                exit_code=self._exit_code,
            )

        if self._parser.init is None:
            if ev.kind == CliEventKind.RATE_LIMIT:
                if self._parser.rate_limit is not None:
                    sink.on_rate_limit(self._parser.rate_limit)
                return None
            res_before_init = ev.result if ev.result is not None else self._parser.result
            if (
                ev.kind == CliEventKind.RESULT
                and res_before_init is not None
                and res_before_init.is_error
                and res_before_init.subtype != "error_max_turns"
            ):
                self._end_reason = "error_result"
                self.refuse_tools("turn round error before init")
                err_info = self._adapter.classify_error(
                    res_before_init, self._parser.rate_limit
                )
                err = error_info_to_transport_error(err_info)
                if (
                    err_info.kind == CliErrorKind.CONTEXT_OVERFLOW
                    or getattr(err, "error_kind", None) == CliErrorKind.CONTEXT_OVERFLOW
                ):
                    self._log_context_overflow_diagnostic(
                        res_before_init, ev.raw if isinstance(ev.raw, Mapping) else None
                    )
                if self.synthetic_error_text:
                    setattr(err, "synthetic_error_text", self.synthetic_error_text)
                self.close()
                tail = self._build_output_tail()
                err.end_reason = "error_result"
                err.output_tail = tail
                err.stderr_tail = tail
                err.exit_code = self._exit_code
                raise err
            self._end_reason = "stream_error"
            self.refuse_tools("missing init")
            self.close()
            tail = self._build_output_tail()
            raise NativeLoopUnavailable(
                f"Claude CLI emitted {ev.kind.value!r} before system/init validation.",
                status_code=503,
                exhausted=False,
                end_reason="stream_error",
                output_tail=tail,
                exit_code=self._exit_code,
                circuit_scope_key=self._circuit_scope_key,
                circuit_binary=self._circuit_binary,
            )

        if ev.message_id and hasattr(sink, "on_message_id"):
            try:
                sink.on_message_id(ev.message_id)  # type: ignore[attr-defined]
            except Exception:
                pass

        if ev.kind == CliEventKind.TEXT_DELTA:
            if ev.text:
                self._had_visible_output = True
                text_parts.append(ev.text)
                sink.on_text(ev.text)
            return None

        if ev.kind == CliEventKind.THINKING_DELTA:
            sink.on_thinking(ev.text)
            return None

        if ev.kind == CliEventKind.TOOL_USE_START:
            self._had_visible_output = True
            uid = ev.tool_use_id or ""
            tname = ev.tool_name or ""
            self._tool_bytes[uid] = 0
            self._tool_names[uid] = tname
            try:
                sink.on_tool_use_started(uid, tname, ev.message_id)  # type: ignore[call-arg]
            except TypeError:
                sink.on_tool_use_started(uid, tname)
            return None

        if ev.kind == CliEventKind.TOOL_INPUT_DELTA:
            uid = ev.tool_use_id or ""
            tname = ev.tool_name or self._tool_names.get(uid, "")
            added = len((ev.text or "").encode("utf-8"))
            self._tool_bytes[uid] = self._tool_bytes.get(uid, 0) + added
            sink.on_tool_input_progress(uid, tname, self._tool_bytes[uid])
            return None

        if ev.kind == CliEventKind.TOOL_USE_END:
            uid = ev.tool_use_id or ""
            tname = ev.tool_name or self._tool_names.get(uid, "")
            try:
                sink.on_tool_use_complete(uid, tname, ev.tool_input or {}, ev.message_id)  # type: ignore[call-arg]
            except TypeError:
                sink.on_tool_use_complete(uid, tname, ev.tool_input or {})
            return None

        if ev.kind == CliEventKind.USAGE:
            if ev.usage is not None:
                sink.on_assistant_usage(ev.message_id or "", ev.usage)
            return None

        if ev.kind == CliEventKind.COMPACT_BOUNDARY:
            sink.on_compacted()
            return None

        if ev.kind == CliEventKind.RATE_LIMIT:
            if self._parser.rate_limit is not None:
                sink.on_rate_limit(self._parser.rate_limit)
            return None

        if ev.kind == CliEventKind.RESULT:
            res = ev.result if ev.result is not None else self._parser.result
            if res is not None:
                with self._user_message_lock:
                    self._round_finished = True
                    unread = self._has_unread_user_message_locked()
                # With a message still to be read the CLI starts the next round by itself and needs its tools.
                if res.is_error or not unread:
                    self.refuse_tools("turn round completed")
                if res.is_error and res.subtype != "error_max_turns":
                    self._end_reason = "error_result"
                    err_info = self._adapter.classify_error(
                        res, self._parser.rate_limit
                    )
                    err = error_info_to_transport_error(err_info)
                    if (
                        err_info.kind == CliErrorKind.CONTEXT_OVERFLOW
                        or getattr(err, "error_kind", None) == CliErrorKind.CONTEXT_OVERFLOW
                    ):
                        self._log_context_overflow_diagnostic(
                            res, ev.raw if isinstance(ev.raw, Mapping) else None
                        )
                    if self.synthetic_error_text:
                        setattr(err, "synthetic_error_text", self.synthetic_error_text)
                    self.close()
                    tail = self._build_output_tail()
                    err.end_reason = "error_result"
                    err.output_tail = tail
                    err.stderr_tail = tail
                    err.exit_code = self._exit_code
                    self._notify_account_outcome(
                        ok=False,
                        is_rate_limited=(
                            err_info.kind == CliErrorKind.RATE_LIMITED
                            or bool(getattr(err, "exhausted", False))
                        ),
                        is_auth_error=(err_info.kind == CliErrorKind.AUTH),
                        error_text=str(err),
                    )
                    raise err
                if res.is_error:
                    self._end_reason = "error_result"
                else:
                    self._notify_account_outcome(ok=True)
                final_text = "".join(text_parts) or res.result_text
                return NativeTurnOutcome(
                    result=res,
                    init=self._parser.init,
                    final_text=final_text,
                    exit_code=self._proc.poll(),
                    end_reason=self._end_reason,
                    output_tail=self._build_output_tail(),
                )
        return None

    def _notify_account_outcome(
        self,
        *,
        ok: bool,
        is_rate_limited: bool = False,
        is_auth_error: bool = False,
        error_text: str | None = None,
    ) -> None:
        if self._account_outcome_reported or not callable(self._on_account_outcome):
            return
        self._account_outcome_reported = True
        try:
            self._on_account_outcome(
                ok=ok,
                is_rate_limited=is_rate_limited,
                is_auth_error=is_auth_error,
                error_text=error_text,
            )
        except Exception:  # noqa: BLE001 - account telemetry never breaks turn delivery
            pass

    def _record_non_json_line(self, raw_line: str) -> None:
        stripped = raw_line.strip()
        if not stripped:
            return
        if stripped.startswith("{"):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, dict):
                    return
            except Exception:
                pass
        self._non_json_stdout_lines.append(raw_line.rstrip("\r\n"))
        if len(self._non_json_stdout_lines) > OUTPUT_TAIL_MAX_LINES * 2:
            self._non_json_stdout_lines = self._non_json_stdout_lines[
                -OUTPUT_TAIL_MAX_LINES:
            ]

    def _build_output_tail(self) -> str:
        combined_lines: list[str] = []
        if self._non_json_stdout_lines:
            combined_lines.extend(self._non_json_stdout_lines)
        stderr_text = "".join(self._stderr_chunks)
        if stderr_text:
            combined_lines.extend(stderr_text.splitlines())
        tail_lines = combined_lines[-OUTPUT_TAIL_MAX_LINES:]
        tail = "\n".join(tail_lines).strip()
        if len(tail) > OUTPUT_TAIL_MAX_CHARS:
            tail = tail[-OUTPUT_TAIL_MAX_CHARS:]
        return tail

    def _effective_idle_timeout_seconds(self) -> float:
        caps = getattr(self._adapter, "capabilities", None)
        cap_idle = getattr(caps, "idle_timeout_seconds", None)
        if (
            isinstance(cap_idle, (int, float))
            and not isinstance(cap_idle, bool)
            and cap_idle > 0
        ):
            if (
                IDLE_TIMEOUT_SECONDS != _DEFAULT_IDLE_TIMEOUT_SECONDS
                and getattr(self._adapter, "name", "claude") == "claude"
                and cap_idle == _DEFAULT_IDLE_TIMEOUT_SECONDS
            ):
                return float(IDLE_TIMEOUT_SECONDS)
            return float(cap_idle)
        return float(IDLE_TIMEOUT_SECONDS)

    @staticmethod
    def _emit_waiting_model(
        sink: NativeTurnSink, *, seconds: int, extended: bool
    ) -> None:
        fn = getattr(sink, "on_waiting_model", None)
        if not callable(fn):
            return
        try:
            fn(seconds, extended=extended)
        except TypeError:
            fn(seconds)

    def run_until_result(self, sink: NativeTurnSink) -> NativeTurnOutcome:
        with self._user_message_lock:
            self._round_finished = False
        reset_fn = getattr(self._parser, "reset_result", None)
        if callable(reset_fn):
            reset_fn()
        else:
            try:
                self._parser.result = None  # type: ignore[misc]
            except AttributeError:
                pass
        text_parts: list[str] = []
        idle_timeout = self._effective_idle_timeout_seconds()
        idle_started_at = self._clock()
        idle_deadline = idle_started_at + idle_timeout
        idle_extended = False

        while True:
            if self._cancel_check():
                self._end_reason = "cancelled"
                self.refuse_tools("turn cancelled")
                self.close()
                cancelled_res = CliResult(
                    subtype="cancelled",
                    is_error=False,
                    result_text="".join(text_parts),
                    stop_reason="cancelled",
                    num_turns=0,
                    duration_ms=int(max(0.0, self._clock() - self._t0) * 1000),
                    session_id=self._parser.init.session_id if self._parser.init else "",
                    api_error_status=None,
                    usage=self._parser.latest_usage(),
                    model_usage={},
                )
                return NativeTurnOutcome(
                    result=cancelled_res,
                    init=self._parser.init,
                    final_text="".join(text_parts),
                    exit_code=self._exit_code,
                    end_reason="cancelled",
                    output_tail=self._build_output_tail(),
                )

            has_queued_line = False
            line: str | None = None
            try:
                line = self._stdout_queue.get_nowait()
                has_queued_line = True
            except queue.Empty:
                pass

            if not has_queued_line:
                now = self._clock()
                if now >= self._deadline_monotonic:
                    self._end_reason = "deadline"
                    self.refuse_tools("turn deadline exceeded")
                    self.close()
                    tail = self._build_output_tail()
                    raise ProviderTransportError(
                        "TURN_DEADLINE_EXCEEDED: Claude CLI native turn exceeded deadline",
                        status_code=None,
                        exhausted=False,
                        end_reason="deadline",
                        output_tail=tail,
                        exit_code=self._exit_code,
                    )

                if self.in_flight > 0:
                    idle_started_at = now
                    idle_deadline = now + idle_timeout
                    idle_extended = False
                elif now >= idle_deadline:
                    caps = getattr(self._adapter, "capabilities", None)
                    cap_ext = getattr(caps, "idle_extension_seconds", None)
                    extension = (
                        float(cap_ext)
                        if cap_ext is not None
                        else (idle_timeout / 2.0)
                    )
                    if (
                        not idle_extended
                        and extension > 0
                        and self._proc.poll() is None
                        and now < self._deadline_monotonic
                    ):
                        idle_extended = True
                        idle_deadline = now + extension
                        elapsed_idle = max(
                            int(idle_timeout),
                            int(round(now - idle_started_at)),
                        )
                        self._emit_waiting_model(
                            sink, seconds=elapsed_idle, extended=True
                        )
                    else:
                        self._end_reason = "idle_timeout"
                        ticket_obj = getattr(self, "_ticket", None)
                        queue_obj = getattr(self, "_queue", None) or getattr(ticket_obj, "_queue", None)
                        if queue_obj is not None and hasattr(queue_obj, "record_reaped"):
                            try:
                                queue_obj.record_reaped()
                            except Exception:
                                pass
                        self.refuse_tools("idle timeout")
                        self.close()
                        tail = self._build_output_tail()
                        elapsed_idle = max(
                            int(idle_timeout),
                            int(round(now - idle_started_at)),
                        )
                        raise ProviderTransportError(
                            f"Claude CLI sem saída por {elapsed_idle}s",
                            status_code=None,
                            exhausted=False,
                            end_reason="idle_timeout",
                            output_tail=tail,
                            exit_code=self._exit_code,
                        )

                try:
                    line = self._stdout_queue.get(timeout=0.05)
                except queue.Empty:
                    continue

            if line is None:
                for ev in self._parser.flush_pending():
                    outcome = self._dispatch_event(ev, sink, text_parts)
                    if outcome is not None:
                        return outcome
                break

            now_after_line = self._clock()
            idle_started_at = now_after_line
            idle_deadline = now_after_line + idle_timeout
            idle_extended = False
            self._record_non_json_line(line)
            bad_line_kinds = find_forbidden_item_kinds(
                self._adapter.capabilities.forbidden_item_kinds,
                raw_line=line,
                allowed_media_root=self._allowed_media_root,
                media_policy=self._media_policy,
            )
            if bad_line_kinds:
                self._stop_for_forbidden(bad_line_kinds)
            for ev in self._parser.feed_line(line):
                outcome = self._dispatch_event(ev, sink, text_parts)
                if outcome is not None:
                    return outcome

        if self._cancel_check():
            self._end_reason = "cancelled"
            self.close()
            cancelled_res = CliResult(
                subtype="cancelled",
                is_error=False,
                result_text="".join(text_parts),
                stop_reason="cancelled",
                num_turns=0,
                duration_ms=int(max(0.0, self._clock() - self._t0) * 1000),
                session_id=self._parser.init.session_id if self._parser.init else "",
                api_error_status=None,
                usage=self._parser.latest_usage(),
                model_usage={},
            )
            return NativeTurnOutcome(
                result=cancelled_res,
                init=self._parser.init,
                final_text="".join(text_parts),
                exit_code=self._exit_code,
                end_reason="cancelled",
                output_tail=self._build_output_tail(),
            )

        self._end_reason = "stdout_eof"
        try:
            self._exit_code = self._proc.wait(timeout=1.0)
        except Exception:
            self._exit_code = self._proc.poll()

        self.close()
        tail = self._build_output_tail()
        stderr_tail = "".join(self._stderr_chunks).strip() or tail
        if getattr(self._adapter, "name", "") == "antigravity":
            from agentos.providers.antigravity_cli.command import (
                invalidate_antigravity_login_cache,
                is_antigravity_auth_prompt_text,
            )

            if is_antigravity_auth_prompt_text(stderr_tail):
                invalidate_antigravity_login_cache()
                self._end_reason = "auth_required"
                self._notify_account_outcome(
                    ok=False,
                    is_auth_error=True,
                    error_text=stderr_tail[:400],
                )
                raise ProviderTransportError(
                    "Google Antigravity CLI requer autenticação (auth_required). "
                    "Execute `agy login` no terminal ou conecte sua conta em Configurações → Contas CLI.",
                    status_code=401,
                    exhausted=True,
                    end_reason="auth_required",
                    output_tail=tail,
                    exit_code=self._exit_code,
                    error_kind=CliErrorKind.AUTH,
                )
        if not self._had_visible_output and self._parser.init is None:
            from agentos.cli_accounts.remote_ssh import is_remote_port_forwarding_failed

            if is_remote_port_forwarding_failed(stderr_tail):
                # The tunnel port was taken on the remote host. The turn starts over with another port, like any network
                # failure, and the CLI's circuit breaker stays closed: nothing is wrong with the CLI.
                raise ProviderTransportError(
                    f"SSH remote port forwarding failed (code={self._exit_code}): {stderr_tail}",
                    status_code=503,
                    exhausted=False,
                    end_reason="remote_port_forwarding_failed",
                    output_tail=tail,
                    exit_code=self._exit_code,
                )
            raise NativeLoopUnavailable(
                f"Claude CLI exited before initialization (code={self._exit_code}): {stderr_tail}",
                status_code=503,
                exhausted=False,
                end_reason="stdout_eof",
                output_tail=tail,
                exit_code=self._exit_code,
                circuit_scope_key=self._circuit_scope_key,
                circuit_binary=self._circuit_binary,
            )
        raise ProviderTransportError(
            f"Claude CLI exited without result packet (code={self._exit_code}): {stderr_tail}",
            status_code=502,
            exhausted=False,
            end_reason="stdout_eof",
            output_tail=tail,
            exit_code=self._exit_code,
        )

    def close(self) -> None:
        with self._close_lock:
            with self._slot_cond:
                if self._closed:
                    return
                self._closed = True
                should_release_slot = self._holds_slot
                ticket_to_release = self._ticket
                self._ticket = None
                self._holds_slot = False
                self._slot_cond.notify_all()

            if self._bg_server is not None:
                try:
                    self._bg_server.handle.refuse_calls("turn closed")
                except Exception:
                    pass

            try:
                stdin = getattr(self._proc, "stdin", None)
                if stdin is not None and not getattr(stdin, "closed", False):
                    stdin.close()
            except Exception:
                pass

            try:
                if self._proc.poll() is None:
                    try:
                        self._exit_code = self._proc.wait(timeout=1.5 if not getattr(self._adapter.capabilities, "persistent_stdin", True) else 0.3)
                    except Exception:
                        self._kill_tree_fn(self._proc)
                        try:
                            self._exit_code = self._proc.wait(timeout=1.0)
                        except Exception:
                            self._exit_code = self._proc.poll()
                else:
                    self._exit_code = self._proc.poll()
                for s_attr in ("stdout", "stderr"):
                    s_obj = getattr(self._proc, s_attr, None)
                    if s_obj is not None:
                        try:
                            s_obj.close()
                        except Exception:
                            pass
            except Exception:
                pass
            finally:
                if self._win_job is not None:
                    try:
                        self._win_job.terminate()
                    except Exception:
                        pass
                    try:
                        self._win_job.close()
                    except Exception:
                        pass
                    self._win_job = None

            try:
                self._stdout_thread.join(timeout=0.5)
            except Exception:
                pass
            try:
                self._stderr_thread.join(timeout=0.5)
            except Exception:
                pass

            if self._mcp_bridge is not None:
                try:
                    self._mcp_bridge.stop()
                except Exception:
                    pass

            if self._bg_server is not None:
                try:
                    self._bg_server.close(timeout=2.0)
                except Exception:
                    pass

            agy_home_dirs: set[Path] = set()
            for tmp in self._temp_files:
                try:
                    if tmp.parent.name == ".agy_home":
                        agy_home_dirs.add(tmp.parent)
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass
            for agy_dir in agy_home_dirs:
                try:
                    if agy_dir.is_dir() and not agy_dir.is_symlink():
                        import shutil

                        shutil.rmtree(agy_dir, ignore_errors=True)
                except OSError:
                    pass

            if self._process_cwd is not None:
                try:
                    remove_process_cwd(self._process_cwd)
                except Exception:
                    pass

            if should_release_slot:
                if ticket_to_release is not None:
                    ticket_to_release.release()
                else:
                    self._slots.release()

            duration_s = max(0.0, self._clock() - self._t0)
            loggable_fn = getattr(self._adapter, "loggable_command", None)
            combined_tail = self._build_output_tail()
            try:
                self._log_run_fn(
                    mode="native",
                    argv=self._cmd,
                    requested_model=self._requested_model,
                    init=self._parser.init,
                    result=self._parser.result,
                    usage=self._parser.latest_usage(),
                    duration_s=duration_s,
                    exit_code=self._exit_code,
                    stderr_tail=combined_tail,
                    loggable_command=loggable_fn,
                    end_reason=self._end_reason,
                )
            except TypeError:
                try:
                    self._log_run_fn(
                        mode="native",
                        argv=self._cmd,
                        requested_model=self._requested_model,
                        init=self._parser.init,
                        result=self._parser.result,
                        usage=self._parser.latest_usage(),
                        duration_s=duration_s,
                        exit_code=self._exit_code,
                        stderr_tail=combined_tail,
                        loggable_command=loggable_fn,
                    )
                except TypeError:
                    self._log_run_fn(
                        mode="native",
                        argv=loggable_fn(self._cmd) if callable(loggable_fn) else self._cmd,
                        requested_model=self._requested_model,
                        init=self._parser.init,
                        result=self._parser.result,
                        usage=self._parser.latest_usage(),
                        duration_s=duration_s,
                        exit_code=self._exit_code,
                        stderr_tail=combined_tail,
                    )


def start_native_turn_for_provider(
    provider: Any,
    request: NativeTurnRequest,
) -> NativeTurnHandle:
    """Spawn a CLI native MCP turn for `ClaudeCliProvider`."""
    now_pre = provider._clock()
    if request.deadline_monotonic <= now_pre:
        raise ProviderTransportError(
            "TURN_DEADLINE_EXCEEDED: Claude CLI native turn deadline already expired",
            status_code=None,
            exhausted=False,
        )

    adapter: CliAgentAdapter = getattr(provider, "adapter", None) or ClaudeCliAdapter()
    sandbox_runner = request.sandbox_runner or getattr(provider, "sandbox_runner", None)
    effective_user_id = (
        request.user_id
        or getattr(sandbox_runner, "user_id", None)
        or getattr(provider, "user_id", None)
        or getattr(provider, "_account_user_id", None)
        or "unknown"
    )
    effective_base_env = merge_with_system_env(provider._env)

    resolved_cli_account: Any = None
    cli_account_service = getattr(provider, "_cli_account_service", None)
    cli_account_provider = getattr(provider, "_account_provider_id", None)
    if (
        cli_account_service is not None
        and cli_account_provider
        and sandbox_runner is None
    ):
        from agentos.cli_accounts.models import CliAccountUnavailableError

        try:
            blocked_ids: set[str] = set()
            try:
                from agentos.providers.claude_cli.provider import _is_circuit_open

                store = getattr(cli_account_service, "store", None)
                if store is not None and store.has_tables():
                    now_ts = provider._clock()
                    local_bin = provider._resolve_binary()
                    for acc in store.list_accounts(str(effective_user_id), str(cli_account_provider)):
                        if not acc.enabled:
                            continue
                        acc_scope = f"account:{acc.id}"
                        if acc.is_remote:
                            if _is_circuit_open("ssh-remote:agy", now=now_ts, scope_key=acc_scope):
                                blocked_ids.add(acc.id)
                        elif local_bin and (
                            _is_circuit_open(local_bin, now=now_ts, scope_key=acc_scope)
                            or _is_circuit_open(local_bin, now=now_ts)
                        ):
                            blocked_ids.add(acc.id)
            except Exception:  # noqa: BLE001 - best-effort breaker filter
                blocked_ids = set()

            resolve_kwargs: dict[str, Any] = {
                "user_id": str(effective_user_id),
                "provider": str(cli_account_provider),
                "conversation_id": request.conversation_id or None,
                "model": request.model or provider.model or None,
            }
            if blocked_ids:
                resolve_kwargs["excluded_account_ids"] = blocked_ids
            try:
                resolved_cli_account = cli_account_service.resolve_turn_execution(**resolve_kwargs)
            except TypeError:
                resolve_kwargs.pop("excluded_account_ids", None)
                resolved_cli_account = cli_account_service.resolve_turn_execution(**resolve_kwargs)
        except CliAccountUnavailableError as exc:
            raise ProviderTransportError(
                str(exc),
                status_code=503,
                exhausted=False,
            ) from exc
        except Exception as exc:  # noqa: BLE001 - fail closed if accounts exist or store failed
            _LOGGER.warning(
                "CLI account resolution failed for provider=%s user=%s: %s",
                cli_account_provider,
                effective_user_id,
                exc,
                exc_info=True,
            )
            has_enabled_accounts = False
            try:
                store = getattr(cli_account_service, "store", None)
                if store is not None and store.has_tables():
                    listed = store.list_accounts(
                        str(effective_user_id),
                        str(cli_account_provider),
                    )
                    has_enabled_accounts = any(acc.enabled for acc in listed)
                    recorder = getattr(
                        cli_account_service,
                        "_record_enabled_accounts_state",
                        None,
                    )
                    if callable(recorder):
                        recorder(
                            str(effective_user_id),
                            str(cli_account_provider),
                            listed,
                        )
            except Exception:  # noqa: BLE001 - store unavailable; fail closed only on positive cached evidence
                cache_check = getattr(
                    cli_account_service,
                    "has_cached_enabled_accounts",
                    None,
                )
                if callable(cache_check):
                    has_enabled_accounts = bool(
                        cache_check(
                            str(effective_user_id),
                            str(cli_account_provider),
                        )
                    )
                else:
                    has_enabled_accounts = False
            if has_enabled_accounts:
                provider_label = (
                    "Antigravity"
                    if str(cli_account_provider) == "google-antigravity"
                    else str(cli_account_provider)
                )
                raise ProviderTransportError(
                    f"Nenhuma conta do {provider_label} disponível: falha ao resolver conta configurada ({exc})",
                    status_code=503,
                    exhausted=False,
                ) from exc
            resolved_cli_account = None

    is_ssh_remote_account = bool(
        resolved_cli_account is not None
        and getattr(resolved_cli_account, "ssh_route", None) is not None
    )

    resolved_binary = (
        "ssh-remote:agy" if is_ssh_remote_account else provider._resolve_binary()
    )
    circuit_scope_key: str | None = (
        f"account:{resolved_cli_account.account.id}"
        if resolved_cli_account is not None
        else None
    )
    circuit_binary: str | None = resolved_binary if resolved_cli_account is not None else None
    if not resolved_binary:
        raise NativeLoopUnavailable(
            "Claude Code CLI executable ('claude') was not found on this machine.",
            status_code=503,
            exhausted=False,
        )

    if provider._popen_factory is None and sandbox_runner is None and not is_ssh_remote_account:
        if getattr(adapter, "name", "claude") == "claude":
            ver: Any = claude_cli_version(resolved_binary, env=effective_base_env)
        else:
            _, ver = adapter.resolve_binary(effective_base_env)
        if ver is not None and not adapter.version_supported(ver):
            raise NativeLoopUnavailable(
                f"Claude CLI version {ver} is outside validated range {VALIDATED_CLI_RANGE}",
                status_code=503,
                exhausted=False,
            )

    slots = provider._effective_slots()

    def _slot_cancel_check() -> bool:
        if request.cancel_check is not None and request.cancel_check():
            return True
        if request.deadline_monotonic is not None and provider._clock() >= request.deadline_monotonic:
            return True
        return False

    ticket = acquire_cli_slot(
        request.conversation_id,
        cancel_check=_slot_cancel_check,
        on_wait=request.on_waiting_slot,
        queue=slots,
    )
    if ticket is None:
        if (
            request.deadline_monotonic is not None
            and provider._clock() >= request.deadline_monotonic
            and not (request.cancel_check is not None and request.cancel_check())
        ):
            raise ProviderTransportError(
                "TURN_DEADLINE_EXCEEDED: Turn deadline exceeded before CLI slot was acquired",
                status_code=None,
                exhausted=False,
            )
        raise NativeLoopUnavailable(
            "Turn cancelled while waiting for a Claude CLI process slot.",
            status_code=499,
            exhausted=False,
        )

    if request.deadline_monotonic is not None and provider._clock() >= request.deadline_monotonic:
        ticket.release()
        raise ProviderTransportError(
            "TURN_DEADLINE_EXCEEDED: Turn deadline exceeded after acquiring CLI slot",
            status_code=None,
            exhausted=False,
        )

    wrapped_executor = _SlotReleasingExecutor(request.executor)
    # The adapter's cap is the client's default per-call limit; the real one is set below.
    cap_tool_s = getattr(
        getattr(adapter, "capabilities", None), "max_tool_call_seconds", None
    )
    cap_targets = [
        bind_cap
        for target_ts in (
            getattr(request.executor, "toolset", None),
            getattr(getattr(request.executor, "runtime", None), "toolset", None),
        )
        if callable(bind_cap := getattr(target_ts, "set_max_tool_call_seconds", None))
    ]
    for bind_cap in cap_targets:
        bind_cap(cap_tool_s)
    workspace_root: Path | None = (
        Path(request.workspace_root)
        if request.workspace_root is not None
        else None
    )
    if workspace_root is None:
        for target_ts in (
            getattr(request.executor, "toolset", None),
            getattr(getattr(request.executor, "runtime", None), "toolset", None),
            request.executor,
        ):
            if target_ts is None:
                continue
            ws_obj = getattr(target_ts, "workspace", None)
            ws_root_cand = (
                getattr(ws_obj, "root", None)
                if ws_obj is not None
                else getattr(target_ts, "workspace_root", None)
            )
            if isinstance(ws_root_cand, (Path, str)) and str(ws_root_cand).strip():
                workspace_root = Path(ws_root_cand)
                break

    effective_permission_mode: str | None = request.permission_mode or None
    effective_read_only = False
    for target_ts in (
        getattr(request.executor, "toolset", None),
        getattr(getattr(request.executor, "runtime", None), "toolset", None),
    ):
        if target_ts is None:
            continue
        if getattr(target_ts, "_read_only_mode", False) is True:
            effective_read_only = True
        if effective_permission_mode is None:
            if getattr(target_ts, "_plan_mode_active", False) is True:
                effective_permission_mode = "plan_mode"
                continue
            raw_mode = getattr(getattr(target_ts, "_permission_mode", None), "value", None)
            if isinstance(raw_mode, str) and raw_mode.strip():
                effective_permission_mode = raw_mode

    effective_model = request.model or provider.model
    eff_access_mode = str(request.access_mode or "full").strip().lower() or "full"
    is_prompt_only = eff_access_mode == "prompt_only"
    if eff_access_mode == "read_only":
        effective_read_only = True
    resolved_allowed_media_files: tuple[Path, ...] = tuple(
        Path(p).resolve()
        for p in (request.allowed_media_files or ())
        if isinstance(p, (str, Path)) and str(p).strip()
    )

    allowed_media_root: Path | None = None
    media_policy: Any | None = None
    media_additional_roots: tuple[Path, ...] = ()
    media_unrestricted = False
    if getattr(adapter, "name", "") == "antigravity":
        if is_prompt_only:
            if resolved_allowed_media_files:
                from agentos.providers.antigravity_cli.command import (
                    antigravity_native_media_extensions,
                )
                from agentos.providers.antigravity_cli.media_gate import MediaReadPolicy

                native_exts = antigravity_native_media_extensions(effective_model)
                if native_exts:
                    media_policy = MediaReadPolicy(
                        allowed_files=tuple(str(p) for p in resolved_allowed_media_files),
                        unrestricted=False,
                        extensions=native_exts,
                    )
        elif workspace_root is not None:
            from agentos.providers.antigravity_cli.command import (
                antigravity_native_media_policy,
            )

            # The folders the person added (`/add-dir`) and the unrestricted mode (`full_autonomy`) live on the
            # tool set's workspace; the native read_file of the agy process follows the same reach, for media only.
            for target_ts in (
                getattr(request.executor, "toolset", None),
                getattr(getattr(request.executor, "runtime", None), "toolset", None),
                request.executor,
            ):
                ws_obj = getattr(target_ts, "workspace", None) if target_ts is not None else None
                if ws_obj is None:
                    continue
                raw_extra = getattr(ws_obj, "additional_roots", ())
                media_additional_roots = tuple(
                    Path(item)
                    for item in (raw_extra if isinstance(raw_extra, (list, tuple)) else ())
                    if isinstance(item, (str, Path))
                )
                media_unrestricted = getattr(ws_obj, "unrestricted", False) is True
                break
            media_policy = antigravity_native_media_policy(
                effective_model,
                workspace_root,
                additional_roots=media_additional_roots,
                unrestricted=media_unrestricted,
            )
            if media_policy is not None:
                try:
                    allowed_media_root = workspace_root.resolve()
                except OSError:
                    allowed_media_root = workspace_root.absolute()

    bg_server: BackgroundTurnToolServer | None = None
    mcp_bridge: Any | None = None
    temp_files: list[Path] = []
    proc: Any | None = None
    process_cwd: Path | None = None
    win_job: Any | None = None
    sandbox_layout: Any | None = None

    try:
        if sandbox_runner is not None:
            from agentos.sandbox import provision_profile_layout

            sandbox_layout = getattr(sandbox_runner, "layout", None) or provision_profile_layout(
                str(effective_user_id)
            )
            process_cwd = create_process_cwd(sandbox_layout.cli_cwd)
            run_cwd = process_cwd
        else:
            ensure_isolated_cwd(request.cwd)
            # agy reads `.agents/mcp_config.json` (this turn's tool-server URL and token) from its working folder
            # when it starts. In a shared folder a process started a moment later overwrote it, and the first
            # one sent its tool calls to the other turn's server: each process gets a folder of its own.
            uses_cwd_wiring = bool(
                getattr(getattr(adapter, "capabilities", None), "per_process_cwd", False)
                or getattr(adapter, "name", "") == "antigravity"
            )
            if uses_cwd_wiring:
                process_cwd = create_process_cwd(request.cwd)
            run_cwd = process_cwd if process_cwd is not None else request.cwd

        uses_cwd_wiring = bool(
            sandbox_runner is not None
            or getattr(getattr(adapter, "capabilities", None), "per_process_cwd", False)
            or getattr(adapter, "name", "") == "antigravity"
        )

        system_text = with_isolated_cli_note(
            request.system_prompt or "You are a helpful assistant.",
            request.server_name,
            permission_mode=effective_permission_mode,
            workspace_root=None if is_prompt_only else workspace_root,
            read_only=effective_read_only,
            adapter_name=str(getattr(adapter, "name", "") or ""),
            access_mode=eff_access_mode,
            allowed_media_files=resolved_allowed_media_files,
        )
        prior_history = str(request.prior_history or "").strip()
        if prior_history:
            system_text = f"{system_text}\n\n{prior_history}"
        prompt_path = write_owner_only_temp(
            system_text,
            prefix="orin-claude-sys-",
            suffix=".txt",
            directory=run_cwd if sandbox_runner is not None else None,
        )
        temp_files.append(prompt_path)

        if is_prompt_only and getattr(adapter, "name", "") == "antigravity":
            wiring_dir = run_cwd if uses_cwd_wiring else Path(tempfile.gettempdir())
            if resolved_allowed_media_files and callable(
                getattr(adapter, "wire_attached_media_only", None)
            ):
                wiring = adapter.wire_attached_media_only(
                    wiring_dir,
                    allowed_files=resolved_allowed_media_files,
                    model=effective_model,
                    system_prompt_file=prompt_path,
                )
            elif callable(getattr(adapter, "wire_no_tools", None)):
                wiring = adapter.wire_no_tools(
                    wiring_dir,
                    system_prompt_file=prompt_path,
                )
            else:
                wiring = ToolServerWiring(argv=(), env={}, files=())
        else:
            bg_server = BackgroundTurnToolServer.start(
                TurnToolServer(wrapped_executor, server_name=request.server_name)
            )
            effective_tool_handle: Any = bg_server.handle
            if sandbox_runner is not None and sandbox_layout is not None:
                from urllib.parse import urlsplit
                from uuid import uuid4
                from agentos.sandbox import SandboxMcpBridge

                parsed_mcp = urlsplit(bg_server.handle.url)
                host_mcp_port = int(parsed_mcp.port or 0)
                turn_slug = f"{getattr(adapter, 'name', 'cli')}-{uuid4().hex[:10]}"
                mcp_bridge = SandboxMcpBridge(
                    host_port=host_mcp_port,
                    socket_path=sandbox_layout.run / f"mcp-{turn_slug}.sock",
                ).start()
                sandbox_mcp_url = f"http://127.0.0.1:{_SANDBOX_MCP_LOOPBACK_PORT}{parsed_mcp.path or '/mcp'}"
                effective_tool_handle = _SandboxedToolServerHandle(
                    bg_server.handle,
                    sandbox_url=sandbox_mcp_url,
                )
            wire_fn = getattr(adapter, "wire_tool_server", None)
            if callable(wire_fn):
                wiring_dir = run_cwd if uses_cwd_wiring else Path(tempfile.gettempdir())
                if workspace_root is not None:
                    wire_kwargs: dict[str, Any] = {
                        "model": effective_model,
                        "workspace_root": workspace_root,
                    }
                    if media_policy is not None:
                        wire_kwargs["additional_roots"] = media_additional_roots
                        wire_kwargs["unrestricted"] = media_unrestricted
                    try:
                        wiring = wire_fn(
                            effective_tool_handle,
                            wiring_dir,
                            **wire_kwargs,
                        )
                    except TypeError:
                        wiring = wire_fn(
                            effective_tool_handle,
                            wiring_dir,
                        )
                else:
                    wiring = wire_fn(
                        effective_tool_handle,
                        wiring_dir,
                    )
            else:
                mcp_cfg = adapter.write_tool_server_config(
                    effective_tool_handle,
                    run_cwd if sandbox_runner is not None else Path(tempfile.gettempdir()),
                )
                wiring = ToolServerWiring(
                    argv=("--mcp-config", str(mcp_cfg)),
                    env={},
                    files=(mcp_cfg,),
                )
        temp_files.extend(wiring.files)
        mcp_config_path = wiring.files[0] if wiring.files else None

        now = provider._clock()
        remaining_s = max(1.0, request.deadline_monotonic - now)
        mcp_tool_timeout_ms = max(1_000, int(remaining_s * 1000))
        if cap_tool_s is not None:
            # build_command raises the client's per-call limit to this value (agy:
            # timeoutSeconds in mcp_config.json, checked against agy 1.5.4), so a
            # foreground command only needs to go to the background before it.
            for bind_cap in cap_targets:
                bind_cap(mcp_tool_timeout_ms / 1000)

        if sandbox_runner is not None:
            from agentos.sandbox.layout import SANDBOX_HOME

            isolated_env = _build_sandboxed_cli_env(
                str(getattr(adapter, "name", "claude") or "claude"),
                sandbox_home=SANDBOX_HOME,
                max_output_tokens=request.max_output_tokens,
                mcp_tool_timeout_ms=mcp_tool_timeout_ms,
            )
            if wiring.env:
                for env_k, env_v in wiring.env.items():
                    if str(env_k).upper() == "HOME":
                        continue
                    isolated_env[str(env_k)] = _translate_host_path_if_in_sandbox(
                        str(env_v), sandbox_runner
                    )
            isolated_env["HOME"] = SANDBOX_HOME
        else:
            isolated_env = dict(
                adapter.environment(
                    effective_base_env,
                    max_output_tokens=request.max_output_tokens,
                    tool_timeout_ms=mcp_tool_timeout_ms,
                )
            )
            if wiring.env:
                isolated_env.update(wiring.env)
            if (
                resolved_cli_account is not None
                and resolved_cli_account.account.account_kind == "local_isolated"
            ):
                from agentos.cli_accounts.security import (
                    validate_isolated_profile_dir,
                )
                from agentos.providers.antigravity_cli.command import (
                    build_isolated_antigravity_env,
                )

                if resolved_cli_account.account.has_proxy and not (
                    resolved_cli_account.proxy_url
                    and str(resolved_cli_account.proxy_url).strip()
                ):
                    raise ProviderTransportError(
                        "Nenhuma conta do Antigravity disponível: proxy configurado não pôde ser decifrado.",
                        status_code=503,
                        exhausted=False,
                    )
                raw_profile_dir = str(
                    resolved_cli_account.account.config.get("profile_dir") or ""
                ).strip()
                try:
                    profile_dir = validate_isolated_profile_dir(
                        raw_profile_dir,
                        provider=resolved_cli_account.account.provider,
                        account_id=resolved_cli_account.account.id,
                        allow_legacy=True,
                    )
                except ValueError as exc:
                    raise ProviderTransportError(
                        f"Nenhuma conta do Antigravity disponível: diretório de perfil inválido ({exc}).",
                        status_code=503,
                        exhausted=False,
                    ) from exc
                Path(profile_dir).mkdir(parents=True, exist_ok=True)
                acct_env = build_isolated_antigravity_env(
                    effective_base_env,
                    profile_home=profile_dir,
                    force_file_token_storage=True,
                    proxy_url=resolved_cli_account.proxy_url,
                )
                isolated_env.update(acct_env)
                if wiring.env:
                    isolated_env.update(wiring.env)

        session_kwargs: dict[str, Any] = {}
        if request.session is not None and hasattr(request.session, "cli_flags"):
            flags = request.session.cli_flags()
            if isinstance(flags, Mapping):
                session_kwargs.update(flags)
        resume_session_id = (
            request.resume_session_id
            or session_kwargs.get("resume_session_id")
            or session_kwargs.get("resume")
            or (
                getattr(request.session, "session_id", None)
                if getattr(request.session, "resume", False)
                else None
            )
        )

        codex_image_paths: tuple[Path, ...] = ()
        if (
            getattr(adapter, "name", "") == "codex"
            and workspace_root is not None
            and request.user_image_paths
        ):
            from agentos.providers.codex_cli.attachments import (
                validated_codex_images,
            )
            from agentos.providers.codex_cli.catalog import (
                codex_input_modalities,
            )

            if "image" in codex_input_modalities(effective_model):
                codex_image_paths = validated_codex_images(
                    request.user_image_paths,
                    Path(workspace_root),
                )

        turn_req = CliTurnRequest(
            binary=resolved_binary,
            system_prompt_file=prompt_path,
            model=effective_model,
            effort=request.effort,
            fallback_model=request.fallback_model,
            max_turns=max(1, int(request.max_turns)),
            tool_server_config_file=mcp_config_path,
            tool_server_name=request.server_name,
            tool_server_wiring=wiring,
            tool_timeout_ms=mcp_tool_timeout_ms,
            workspace_root=workspace_root,
            image_paths=codex_image_paths,
            capabilities=adapter.capabilities,
            autocompact=request.autocompact,
            session_id=session_kwargs.get("session_id"),
            resume_session_id=resume_session_id,
            persist_session=bool(
                session_kwargs.get(
                    "persist_session",
                    not getattr(adapter.capabilities, "persistent_stdin", True),
                )
            ),
        )
        cmd = adapter.build_command(turn_req)
        if turn_req.effort_adjustment is not None and callable(request.on_effort_adjusted):
            try:
                request.on_effort_adjusted(turn_req.effort_adjustment, effective_model)
            except Exception:  # noqa: BLE001 - adjustment notice never blocks turn
                pass

        remote_setup_line: str | None = None
        if is_ssh_remote_account and resolved_cli_account is not None:
            from agentos.cli_accounts.remote_ssh import build_remote_turn_launch

            stage_candidates: list[str | Path] = [
                *(request.user_image_paths or ()),
                *(resolved_allowed_media_files or ()),
            ]
            for block in request.user_content or ():
                if not isinstance(block, Mapping):
                    continue
                for key in ("path", "file_path", "local_path"):
                    raw_val = block.get(key)
                    if isinstance(raw_val, str) and raw_val.strip():
                        stage_candidates.append(raw_val.strip())
                text_val = block.get("text")
                if isinstance(text_val, str) and (".orin/uploads" in text_val or "uploads" in text_val):
                    for match in re.findall(
                        r"(?:[A-Za-z]:[/\\]|/)[^\s\"'<>()\[\]]+\.(?:png|jpe?g|webp|gif|bmp|mp3|wav|ogg|m4a|mp4|webm|mov)",
                        text_val,
                        flags=re.IGNORECASE,
                    ):
                        stage_candidates.append(match)

            remote_launch = build_remote_turn_launch(
                resolved_cli_account.account,
                resolved_cli_account.ssh_route,
                system_prompt=system_text,
                model=effective_model,
                effort=request.effort,
                mcp_url=bg_server.handle.url if bg_server is not None else None,
                mcp_token=(
                    getattr(bg_server.handle, "token", None)
                    or getattr(bg_server.handle, "bearer_token", None)
                )
                if bg_server is not None
                else None,
                server_name=request.server_name,
                tool_timeout_ms=mcp_tool_timeout_ms,
                media_paths=stage_candidates,
                stage_media=bool(resolved_cli_account.stage_media_to_remote),
            )
            if (
                bg_server is not None
                and remote_launch.remote_mcp_port is not None
                and hasattr(bg_server.handle, "allow_loopback_port")
            ):
                bg_server.handle.allow_loopback_port(remote_launch.remote_mcp_port)
            popen_cmd = list(remote_launch.argv)
            remote_setup_line = remote_launch.setup_line
            # Preserve host SSH_AUTH_SOCK / USERPROFILE / HOME for the local `ssh` binary only;
            # the remote runner builds its own sanitized env for `agy`.
            ssh_env = dict(os.environ)
            for forbidden_key in (
                "GEMINI_API_KEY",
                "GOOGLE_API_KEY",
                "GOOGLE_APPLICATION_CREDENTIALS",
                "ANTHROPIC_API_KEY",
                "OPENAI_API_KEY",
            ):
                ssh_env.pop(forbidden_key, None)
            isolated_env = ssh_env
        else:
            popen_cmd = (
                [sys.executable, *cmd]
                if provider._popen_factory is None and str(cmd[0]).lower().endswith(".py")
                else cmd
            )
            if (
                getattr(adapter, "name", "") == "antigravity"
                and sandbox_runner is None
                and provider._popen_factory is None
                and not str(cmd[0]).lower().endswith(".py")
            ):
                from agentos.providers.antigravity_cli.command import (
                    check_antigravity_login_status,
                )

                agy_authed, agy_auth_detail = check_antigravity_login_status(
                    str(cmd[0]),
                    isolated_env,
                    timeout=5.0,
                )
                if not agy_authed:
                    if (
                        cli_account_service is not None
                        and cli_account_provider
                        and resolved_cli_account is not None
                    ):
                        try:
                            cli_account_service.record_turn_outcome(
                                user_id=str(effective_user_id),
                                provider=str(cli_account_provider),
                                conversation_id=request.conversation_id or None,
                                account_id=resolved_cli_account.account.id,
                                route_name=resolved_cli_account.route_name,
                                ok=False,
                                sticky_by_conversation=bool(
                                    resolved_cli_account.sticky_by_conversation
                                ),
                                is_rate_limited=False,
                                is_auth_error=True,
                                error_text=agy_auth_detail[:400] or "account is not signed in",
                            )
                        except Exception:  # noqa: BLE001
                            pass
                    raise ProviderTransportError(
                        "Google Antigravity CLI não está autenticado (auth_required). "
                        "Execute `agy login` no terminal ou conecte sua conta em Configurações → Contas CLI.",
                        status_code=401,
                        exhausted=True,
                        end_reason="auth_required",
                        error_kind=CliErrorKind.AUTH,
                    )
        popen_fn = provider._popen_factory or subprocess.Popen
        creationflags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        )
        encode_fn = getattr(adapter, "encode_user_turn", None)
        if callable(encode_fn):
            if is_prompt_only and resolved_allowed_media_files:
                try:
                    initial_payload = encode_fn(
                        request.user_content,
                        workspace_root=allowed_media_root,
                        allowed_files=resolved_allowed_media_files,
                    ).decode("utf-8")
                except TypeError:
                    initial_payload = encode_fn(request.user_content).decode("utf-8")
            elif allowed_media_root is not None:
                try:
                    initial_payload = encode_fn(
                        request.user_content, workspace_root=allowed_media_root
                    ).decode("utf-8")
                except TypeError:
                    initial_payload = encode_fn(request.user_content).decode(
                        "utf-8"
                    )
            else:
                initial_payload = encode_fn(request.user_content).decode("utf-8")
        else:
            initial_payload = user_event_line(request.user_content)

        t0 = provider._clock()
        if sandbox_runner is not None:
            from agentos.sandbox import SandboxSpawnSpec

            sandbox_cmd = [
                _translate_host_path_if_in_sandbox(str(part), sandbox_runner)
                for part in cmd
            ]
            spawn_argv = (
                _build_sandbox_cli_wrapper_argv(
                    mcp_bridge,
                    sandbox_cmd,
                    sandbox_port=_SANDBOX_MCP_LOOPBACK_PORT,
                )
                if mcp_bridge is not None
                else sandbox_cmd
            )
            sbx_spec = SandboxSpawnSpec(
                user_id=str(effective_user_id),
                argv=tuple(spawn_argv),
                cwd_host=run_cwd,
                env=isolated_env,
                mount_mcp_socket_host=(
                    mcp_bridge.socket_path
                    if mcp_bridge is not None and mcp_bridge.uses_uds
                    else None
                ),
            )
            proc = sandbox_runner.spawn(
                sbx_spec,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        else:
            proc = popen_fn(
                popen_cmd,
                cwd=str(run_cwd),
                env=isolated_env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
        if (
            os.name == "nt"
            and sandbox_runner is None
            and provider._popen_factory is None
            and isinstance(getattr(proc, "pid", None), int)
            and proc.pid > 0
        ):
            try:
                from agentos.hooks.processes import _WindowsJob

                win_job = _WindowsJob(kill_on_close=True)
                raw_handle = getattr(proc, "_handle", None)
                win_job.assign(
                    proc.pid,
                    root_handle=int(raw_handle) if raw_handle is not None else None,
                )
            except Exception:
                if win_job is not None:
                    try:
                        win_job.close()
                    except Exception:
                        pass
                    win_job = None

        stdout_queue: queue.Queue[str | None] = queue.Queue()
        stderr_chunks: list[str] = []

        def _read_stdout() -> None:
            try:
                if proc.stdout is not None:
                    for raw_line in iter(proc.stdout.readline, ""):
                        stdout_queue.put(raw_line)
            except Exception:
                pass
            finally:
                stdout_queue.put(None)

        from agentos.providers.claude_cli.provider import kill_process_tree, log_cli_run

        is_antigravity_adapter = getattr(adapter, "name", "") == "antigravity"

        def _read_stderr() -> None:
            try:
                if proc.stderr is not None:
                    lines_iter = (
                        iter(proc.stderr.readline, "")
                        if hasattr(proc.stderr, "readline")
                        else (proc.stderr.read() or "").splitlines(keepends=True)
                    )
                    for raw_err_line in lines_iter:
                        if not raw_err_line:
                            break
                        stderr_chunks.append(raw_err_line)
                        if is_antigravity_adapter:
                            from agentos.providers.antigravity_cli.command import (
                                invalidate_antigravity_login_cache,
                                is_antigravity_auth_prompt_text,
                            )

                            if is_antigravity_auth_prompt_text(raw_err_line):
                                invalidate_antigravity_login_cache()
                                kill_process_tree(proc)
                                break
            except Exception:
                pass

        stdout_thread = threading.Thread(target=_read_stdout, daemon=True)
        stderr_thread = threading.Thread(target=_read_stderr, daemon=True)
        stdout_thread.start()
        stderr_thread.start()

        if proc.stdin is not None:
            try:
                if remote_setup_line is not None:
                    proc.stdin.write(remote_setup_line)
                proc.stdin.write(initial_payload)
                proc.stdin.flush()
            except (BrokenPipeError, OSError):
                pass
            if not (PERSISTENT_STDIN_OK and adapter.capabilities.persistent_stdin):
                try:
                    proc.stdin.close()
                except (BrokenPipeError, OSError):
                    pass

        account_outcome_cb: Callable[..., None] | None = None
        if (
            cli_account_service is not None
            and cli_account_provider
            and resolved_cli_account is not None
        ):
            _svc = cli_account_service
            _uid = str(effective_user_id)
            _prov = str(cli_account_provider)
            _cid = request.conversation_id or None
            _acct_id = resolved_cli_account.account.id
            _route = resolved_cli_account.route_name
            _sticky = bool(resolved_cli_account.sticky_by_conversation)

            def _record_outcome(
                *,
                ok: bool,
                is_rate_limited: bool = False,
                is_auth_error: bool = False,
                error_text: str | None = None,
            ) -> None:
                _svc.record_turn_outcome(
                    user_id=_uid,
                    provider=_prov,
                    conversation_id=_cid,
                    account_id=_acct_id,
                    route_name=_route,
                    ok=ok,
                    sticky_by_conversation=_sticky,
                    is_rate_limited=is_rate_limited,
                    is_auth_error=is_auth_error,
                    error_text=error_text,
                )

            account_outcome_cb = _record_outcome

        handle = NativeTurnHandle(
            proc=proc,
            cmd=cmd,
            requested_model=request.model or provider.model,
            server_name=request.server_name,
            bg_server=bg_server,
            temp_files=temp_files,
            slots=slots,
            cancel_check=request.cancel_check,
            deadline_monotonic=request.deadline_monotonic,
            clock=provider._clock,
            kill_tree_fn=kill_process_tree,
            log_run_fn=log_cli_run,
            stdout_queue=stdout_queue,
            stderr_chunks=stderr_chunks,
            stdout_thread=stdout_thread,
            stderr_thread=stderr_thread,
            t0=t0,
            adapter=adapter,
            ticket=ticket,
            conversation_id=request.conversation_id,
            on_waiting_slot=request.on_waiting_slot,
            process_cwd=process_cwd,
            allowed_media_root=allowed_media_root,
            media_policy=media_policy,
            win_job=win_job,
            first_message_bytes=len(initial_payload.encode("utf-8")),
            mcp_bridge=mcp_bridge,
            on_account_outcome=account_outcome_cb,
            executor_wrapper=wrapped_executor,
            circuit_scope_key=circuit_scope_key,
            circuit_binary=circuit_binary,
        )
        wrapped_executor.handle = handle
        return handle

    except Exception as exc:
        if mcp_bridge is not None:
            try:
                mcp_bridge.stop()
            except Exception:
                pass
        if win_job is not None:
            try:
                win_job.terminate()
            except Exception:
                pass
            try:
                win_job.close()
            except Exception:
                pass
        if proc is not None:
            try:
                from agentos.providers.claude_cli.provider import kill_process_tree

                kill_process_tree(proc)
            except Exception:
                pass
        if bg_server is not None:
            try:
                bg_server.close(timeout=1.0)
            except Exception:
                pass
        for tmp in temp_files:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
        if process_cwd is not None:
            if proc is not None:
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
            try:
                remove_process_cwd(process_cwd)
            except Exception:
                pass
        ticket.release()
        # A security abort is never "native unavailable": that would fall back to the text path with the
        # same credentials.
        if isinstance(exc, NativeLoopUnavailable):
            if exc.circuit_scope_key is None and circuit_scope_key is not None:
                exc.circuit_scope_key = circuit_scope_key
            if exc.circuit_binary is None and circuit_binary is not None:
                exc.circuit_binary = circuit_binary
            raise
        if isinstance(exc, CliSecurityAbort):
            raise
        if (
            isinstance(exc, ProviderTransportError)
            and getattr(exc, "error_kind", None) == CliErrorKind.AUTH
        ):
            raise
        raise NativeLoopUnavailable(
            f"Failed to start native Claude CLI turn: {exc}",
            status_code=503,
            exhausted=False,
            circuit_scope_key=circuit_scope_key,
            circuit_binary=circuit_binary,
        ) from exc
