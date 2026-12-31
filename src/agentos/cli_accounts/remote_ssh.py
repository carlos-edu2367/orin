"""Self-contained SSH remote execution, route probing, MCP reverse tunnel and media staging.

No manual helper script installation is required on the remote host: only ``agy`` and
``python3`` (standard on Linux VPS hosts). Secrets such as the ephemeral MCP Bearer token
and system prompt are delivered exclusively over the encrypted SSH ``stdin`` channel on the
initial setup line and never appear in remote ``argv`` or ``ps`` output.
"""
from __future__ import annotations

import base64
from collections import deque
from collections.abc import Collection
from dataclasses import dataclass
import json
import os
from pathlib import Path
import random
import subprocess
import threading
import time
from typing import Any, Mapping, Sequence
from urllib.parse import urlparse
import zlib

from agentos.providers.antigravity_cli.media_gate import ALLOWED_MEDIA_EXTENSIONS

from .models import (
    DEFAULT_MAX_STAGE_MEDIA_BYTES,
    CliAccountRecord,
    SshRouteSpec,
)
from .security import build_ssh_base_argv, validate_remote_path

_VALID_REMOTE_EFFORTS: frozenset[str] = frozenset({"low", "medium", "high", "xhigh", "max"})
_FIXED_EFFORT_SUFFIXES: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")


def normalize_remote_model_and_effort(
    model: str | None,
    effort: str | None,
) -> tuple[str, str]:
    """Normalize Antigravity model slug and clamp conflicting `--effort` flags.

    When a model slug embeds a fixed effort suffix (e.g. ``gemini-4-neon-xhigh``),
    ``agy 1.6+`` rejects a conflicting ``--effort`` argument; in that case the
    effort flag is omitted rather than failing the turn.
    """
    clean_model = str(model or "").strip()
    if clean_model.startswith("google-antigravity/"):
        clean_model = clean_model[len("google-antigravity/") :].strip()

    clean_effort = str(effort or "").strip().lower()
    if clean_effort not in _VALID_REMOTE_EFFORTS:
        clean_effort = ""

    if clean_model and clean_effort:
        lower_model = clean_model.lower()
        for suffix in _FIXED_EFFORT_SUFFIXES:
            if lower_model.endswith(f"-{suffix}"):
                if clean_effort != suffix:
                    clean_effort = ""
                break

    return clean_model, clean_effort


# Compact, self-contained Python 3 runner executed on the remote SSH host.
# Protocol:
#   Line 1 on stdin: JSON setup object (never placed in argv/ps):
#     {remote_home, remote_binary, model, effort, system_prompt, mcp_url, mcp_token,
#      server_name, timeout_seconds, media_files: [{host_path, rel_name, b64}]}
#   Subsequent lines on stdin: verbatim agy stream-json lines (media paths rewritten).
_REMOTE_TURN_RUNNER_SCRIPT = r"""
import base64, ctypes, json, os, shutil, signal, subprocess, sys, tempfile, threading, time
from pathlib import Path

_VALID_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
_FIXED_SUFFIXES = ("low", "medium", "high", "xhigh", "max")
_HISTORY_MARKERS = (
    "<Earlier turns of this conversation>",
    "# Earlier turns of this conversation\n",
    "<orin_conversation_history>",
    "<orin_conversation_history_>",
    "# Full current user request\n",
    "<orin_user_request>",
)
_TOOL_DISCOVERY_NOTE = (
    "# Orin tool discovery\n"
    "Only a small core of Orin tools is loaded eagerly. For any other tool, call "
    "Orin's MCP search tool (`mcp_orin_ToolSearch` / `mcp_orin_search_mcp_tools`) with its name or task keywords. "
    "Then invoke results with Orin's MCP call tool (`mcp_orin_CallMcpTool` / `mcp_orin_call_mcp_tool`, passing "
    'server="orin", tool=<returned name>, arguments={...} for native results, or the returned server slug for '
    "external MCP results). NEVER call the CLI's own unprefixed `call_mcp_tool` (which takes ServerName/ToolName): "
    "it is disabled and will stop the process. This also works when a tool is missing from your declarations; "
    "do not switch to an unrelated MCP for workspace operations."
)

def _write_0600(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass

def _inject_before_history(body, note, marker_phrase):
    if not note:
        return body
    split_pos = len(body)
    for marker in _HISTORY_MARKERS:
        idx = body.find(marker)
        if idx != -1 and idx < split_pos:
            split_pos = idx
    base = body[:split_pos]
    if marker_phrase in base:
        return body
    tail = body[split_pos:]
    if not tail:
        return f"{base.rstrip()}\n\n{note}\n"
    return f"{base.rstrip()}\n\n{note}\n\n{tail}"

def _clamp_model_effort(model, effort):
    clean_model = str(model or "").strip()
    if clean_model.startswith("google-antigravity/"):
        clean_model = clean_model[len("google-antigravity/"):].strip()
    clean_effort = str(effort or "").strip().lower()
    if clean_effort not in _VALID_EFFORTS:
        clean_effort = ""
    if clean_model and clean_effort:
        low = clean_model.lower()
        for suf in _FIXED_SUFFIXES:
            if low.endswith(f"-{suf}"):
                if clean_effort != suf:
                    clean_effort = ""
                break
    return clean_model, clean_effort

def _clamped_float(val, default, lo, hi):
    try:
        parsed = float(val)
        if parsed != parsed:
            return default
        return max(lo, min(hi, parsed))
    except (TypeError, ValueError):
        return default

def _read_proc_stat(pid):
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lp = raw.find("(")
    rp = raw.rfind(")")
    if lp == -1 or rp == -1 or rp <= lp:
        return None
    comm = raw[lp + 1 : rp]
    fields = raw[rp + 2 :].split()
    if len(fields) < 20:
        return None
    try:
        ppid = int(fields[1])
    except ValueError:
        return None
    return comm, ppid, fields[19]

def _pid_matches(pid, expected_starttime):
    info = _read_proc_stat(pid)
    return info is not None and info[2] == expected_starttime

def _find_sshd_session_ancestor(start_pid):
    pid = start_pid
    seen = set()
    for _ in range(8):
        if pid <= 1 or pid in seen:
            return None
        seen.add(pid)
        info = _read_proc_stat(pid)
        if info is None:
            return None
        comm, ppid, starttime = info
        if comm.startswith("sshd") and ppid > 1:
            return pid, starttime
        pid = ppid
    return None

def _set_pdeathsig(sig_num, expected_ppid=None):
    if not sys.platform.startswith("linux"):
        return True
    try:
        libc = ctypes.CDLL("libc.so.6")
        PR_SET_PDEATHSIG = 1
        libc.prctl(PR_SET_PDEATHSIG, int(sig_num))
    except Exception:
        pass
    if expected_ppid is not None and os.getppid() != expected_ppid:
        return False
    return True

def _make_child_preexec(runner_pid):
    def _preexec():
        if not _set_pdeathsig(signal.SIGKILL, expected_ppid=runner_pid):
            os._exit(1)
    return _preexec

def main():
    orig_ppid = os.getppid()
    if not _set_pdeathsig(signal.SIGTERM, expected_ppid=orig_ppid):
        return 143
    orig_ppid_info = _read_proc_stat(orig_ppid) if sys.platform.startswith("linux") else None
    orig_ppid_start = orig_ppid_info[2] if orig_ppid_info is not None else None
    orig_gppid = orig_ppid_info[1] if orig_ppid_info is not None else None
    sshd_anc = _find_sshd_session_ancestor(orig_ppid) if sys.platform.startswith("linux") else None

    stop_evt = threading.Event()
    done_evt = threading.Event()

    def _on_signal(signum, _frame):
        stop_evt.set()

    for sig_name in ("SIGTERM", "SIGINT", "SIGHUP"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except Exception:
                pass

    first_line = sys.stdin.buffer.readline()
    if not first_line:
        sys.stderr.write("orin-ssh-runner: missing setup line\n")
        return 2
    cfg = json.loads(first_line.decode("utf-8"))
    kill_grace_s = _clamped_float(cfg.get("kill_grace_seconds"), 3.0, 0.05, 30.0)
    watchdog_interval_s = _clamped_float(cfg.get("watchdog_interval_seconds"), 1.0, 0.05, 5.0)
    remote_home = os.path.expanduser(str(cfg.get("remote_home") or "~/.orin-cli-accounts/antigravity"))
    remote_binary = os.path.expanduser(str(cfg.get("remote_binary") or "agy"))
    os.makedirs(remote_home, exist_ok=True)
    try:
        os.chmod(remote_home, 0o700)
    except OSError:
        pass

    tmp_dir = Path(tempfile.mkdtemp(prefix="orin-agy-turn-"))
    try:
        if stop_evt.is_set():
            return 143
        try:
            os.chmod(tmp_dir, 0o700)
        except OSError:
            pass
        resolved_tmp = tmp_dir.resolve()
        (tmp_dir / ".git").mkdir(exist_ok=True)
        agents_dir = tmp_dir / ".agents"
        agents_subdir = agents_dir / "agents"
        agents_subdir.mkdir(parents=True, exist_ok=True)

        media_map = {}
        staged_paths = []
        media_dir = tmp_dir / "media"
        media_files = cfg.get("media_files") or []
        if media_files:
            media_dir.mkdir(parents=True, exist_ok=True)
            for item in media_files:
                host_path = str(item.get("host_path") or "")
                raw_host_paths = item.get("host_paths")
                host_paths = []
                if isinstance(raw_host_paths, list):
                    for candidate_hp in raw_host_paths:
                        hp_str = str(candidate_hp or "")
                        if hp_str and hp_str not in host_paths:
                            host_paths.append(hp_str)
                if host_path and host_path not in host_paths:
                    host_paths.append(host_path)
                rel_name = os.path.basename(str(item.get("rel_name") or "attachment.bin"))
                raw_b64 = str(item.get("b64") or "")
                if not host_paths or not raw_b64:
                    continue
                dest = (media_dir / rel_name).resolve()
                dest.write_bytes(base64.b64decode(raw_b64))
                dest_posix = dest.as_posix()
                for hp in host_paths:
                    media_map[hp] = dest_posix
                staged_paths.append(dest)
        has_media = bool(staged_paths)

        server_name = str(cfg.get("server_name") or "orin").strip() or "orin"
        mcp_url = str(cfg.get("mcp_url") or "").strip()
        mcp_token = str(cfg.get("mcp_token") or "").strip()
        timeout_s = max(10, int(cfg.get("timeout_seconds") or 300))

        system_prompt = str(cfg.get("system_prompt") or "").strip() or "You are a helpful assistant."
        instructions_body = _inject_before_history(
            system_prompt,
            _TOOL_DISCOVERY_NOTE,
            "Orin tool discovery",
        )
        if has_media:
            media_list = ", ".join(p.as_posix() for p in staged_paths)
            remote_media_note = (
                "# Attached media files\n"
                f"Attached media for this turn is staged locally at: {media_list}. "
                "To inspect an attached image, audio, or video file, call your native `read_file` tool "
                "with its exact absolute path from the user message."
            )
            instructions_body = _inject_before_history(
                instructions_body,
                remote_media_note,
                "# Attached media files",
            )

        front_lines = [
            "---",
            "name: orin",
            "description: Orin isolated CLI agent",
            "mainAgent: true",
            "excludeDefaultComponents: true",
            "inheritMcp: false",
        ]
        if has_media:
            front_lines.append("tools: [read_file]")
        if mcp_url:
            front_lines.append("mcpServers:")
            front_lines.append(f"  - name: {server_name}")
            front_lines.append(f"    url: {json.dumps(mcp_url, ensure_ascii=True)}")
            if mcp_token:
                front_lines.append("    headers:")
                front_lines.append(f"      Authorization: {json.dumps(f'Bearer {mcp_token}', ensure_ascii=True)}")
            front_lines.append(f"    timeoutSeconds: {timeout_s}")
        front_lines.append("---")
        agent_md = "\n".join(front_lines) + "\n\n# Instructions\n\n" + instructions_body + "\n"
        _write_0600(agents_subdir / "orin.md", agent_md)

        if mcp_url:
            mcp_entry = {"url": mcp_url, "timeoutSeconds": timeout_s}
            if mcp_token:
                mcp_entry["headers"] = {"Authorization": f"Bearer {mcp_token}"}
            _write_0600(
                agents_dir / "mcp_config.json",
                json.dumps({"mcpServers": {server_name: mcp_entry}}, ensure_ascii=True, indent=2) + "\n",
            )

        allow_rules = []
        if mcp_url:
            allow_rules.append(f"mcp({server_name}/*)")
        if has_media:
            for mdir in (media_dir, media_dir.resolve()):
                mrule = f"read_file({mdir.as_posix()})"
                if mrule not in allow_rules:
                    allow_rules.append(mrule)
            for staged in staged_paths:
                srule = f"read_file({staged.as_posix()})"
                if srule not in allow_rules:
                    allow_rules.append(srule)
            deny_rules = [
                "command(*)",
                "write_file(*)",
                "read_url(*)",
                "execute_url(*)",
            ]
        else:
            deny_rules = [
                "command(*)",
                "read_file(*)",
                "write_file(*)",
                "read_url(*)",
                "execute_url(*)",
            ]

        settings_obj = {
            "trustedWorkspaces": [str(resolved_tmp)],
            "allowNonWorkspaceAccess": False,
            "enableTerminalSandbox": True,
            "disableSlashCommands": True,
            "permissions": {
                "allow": allow_rules,
                "deny": deny_rules,
            },
        }
        settings_path = agents_dir / "orin_settings.json"
        _write_0600(
            settings_path,
            json.dumps(settings_obj, ensure_ascii=True, indent=2) + "\n",
        )

        resolved_bin = shutil.which(remote_binary) or remote_binary
        if not os.path.isfile(resolved_bin):
            for cand in (
                os.path.expanduser("~/.local/bin/agy"),
                "/usr/local/bin/agy",
                "/usr/bin/agy",
            ):
                if os.path.isfile(cand):
                    resolved_bin = cand
                    break

        model, effort = _clamp_model_effort(cfg.get("model"), cfg.get("effort"))
        argv = [
            resolved_bin,
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--disable-slash-commands",
            "--agent", "orin",
            "--settings", str(settings_path),
        ]
        if model:
            argv.extend(["--model", model])
        if effort:
            argv.extend(["--effort", effort])

        env = os.environ.copy()
        env["HOME"] = remote_home
        env["XDG_CONFIG_HOME"] = os.path.join(remote_home, ".config")
        env["XDG_DATA_HOME"] = os.path.join(remote_home, ".local", "share")
        env["XDG_CACHE_HOME"] = os.path.join(remote_home, ".cache")
        env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "1"
        env.setdefault("AGY_CLI_DISABLE_AUTO_UPDATE", "true")
        env["NO_COLOR"] = "1"
        env["TERM"] = "dumb"
        for k in (
            "GEMINI_API_KEY",
            "GOOGLE_API_KEY",
            "GOOGLE_APPLICATION_CREDENTIALS",
            "ANTHROPIC_API_KEY",
            "OPENAI_API_KEY",
        ):
            env.pop(k, None)

        use_pgid = os.name == "posix"
        popen_kwargs = {
            "cwd": str(resolved_tmp),
            "env": env,
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
        }
        if use_pgid:
            popen_kwargs["start_new_session"] = True
        if sys.platform.startswith("linux"):
            popen_kwargs["preexec_fn"] = _make_child_preexec(os.getpid())

        if stop_evt.is_set():
            return 143

        proc = subprocess.Popen(argv, **popen_kwargs)
        term_lock = threading.Lock()

        def _terminate_child():
            with term_lock:
                if proc.poll() is not None:
                    return
                try:
                    if use_pgid:
                        os.killpg(proc.pid, signal.SIGTERM)
                    elif os.name == "nt":
                        subprocess.run(
                            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=5,
                            check=False,
                        )
                        proc.terminate()
                    else:
                        proc.terminate()
                except Exception:
                    try:
                        proc.terminate()
                    except OSError:
                        pass
                deadline = time.monotonic() + kill_grace_s
                step = min(0.1, max(0.02, kill_grace_s / 5.0))
                while time.monotonic() < deadline:
                    if proc.poll() is not None:
                        return
                    time.sleep(step)
                if proc.poll() is None:
                    try:
                        if use_pgid:
                            os.killpg(proc.pid, signal.SIGKILL)
                        else:
                            proc.kill()
                    except OSError:
                        try:
                            proc.kill()
                        except OSError:
                            pass
                    try:
                        proc.wait(timeout=2.0)
                    except Exception:
                        pass

        def _is_orphaned():
            cur_ppid = os.getppid()
            if cur_ppid != orig_ppid:
                return True
            if sys.platform.startswith("linux"):
                if orig_ppid_start is not None and not _pid_matches(orig_ppid, orig_ppid_start):
                    return True
                if sshd_anc is not None:
                    if not _pid_matches(sshd_anc[0], sshd_anc[1]):
                        return True
                elif orig_ppid > 1 and orig_gppid is not None:
                    pinfo = _read_proc_stat(orig_ppid)
                    if pinfo is None or pinfo[1] != orig_gppid:
                        return True
            return False

        def _orphan_watchdog():
            while not done_evt.is_set():
                if proc.poll() is not None:
                    return
                if stop_evt.is_set() or _is_orphaned():
                    _terminate_child()
                    return
                stop_evt.wait(timeout=watchdog_interval_s)

        def _pump_stdin():
            try:
                while True:
                    line = sys.stdin.buffer.readline()
                    if not line:
                        break
                    if media_map:
                        text = line.decode("utf-8", errors="replace")
                        for h_path, r_path in sorted(
                            media_map.items(), key=lambda kv: len(kv[0]), reverse=True
                        ):
                            win_path = h_path.replace("/", "\\")
                            text = text.replace(win_path.replace("\\", "\\\\"), r_path)
                            text = text.replace(win_path, r_path)
                            text = text.replace(h_path.replace("\\", "/"), r_path)
                            text = text.replace(h_path, r_path)
                        line = text.encode("utf-8")
                    if proc.stdin is not None:
                        proc.stdin.write(line)
                        proc.stdin.flush()
            except Exception:
                pass
            finally:
                try:
                    if proc.stdin is not None:
                        proc.stdin.close()
                except Exception:
                    pass

        def _pump_stream(src, dst):
            try:
                while True:
                    chunk = src.readline()
                    if not chunk:
                        break
                    try:
                        dst.write(chunk)
                        dst.flush()
                    except (BrokenPipeError, OSError):
                        stop_evt.set()
                        break
            except Exception:
                pass

        t_wd = threading.Thread(target=_orphan_watchdog, daemon=True)
        t_in = threading.Thread(target=_pump_stdin, daemon=True)
        t_out = threading.Thread(target=_pump_stream, args=(proc.stdout, sys.stdout.buffer), daemon=True)
        t_err = threading.Thread(target=_pump_stream, args=(proc.stderr, sys.stderr.buffer), daemon=True)
        t_wd.start()
        t_in.start()
        t_out.start()
        t_err.start()
        try:
            rc = proc.wait()
        finally:
            done_evt.set()
            stop_evt.set()
            if proc.poll() is None:
                _terminate_child()
            t_wd.join(timeout=2)
            t_out.join(timeout=5)
            t_err.join(timeout=5)
        return int(rc)
    finally:
        for _ in range(5):
            shutil.rmtree(tmp_dir, ignore_errors=True)
            if not tmp_dir.exists():
                break
            time.sleep(0.05)

if __name__ == "__main__":
    raise SystemExit(main())
"""


@dataclass(frozen=True, slots=True)
class SshRouteProbeResult:
    ok: bool
    route: SshRouteSpec | None
    latency_ms: int | None
    error: str | None = None
    checked_routes: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "route": self.route.name if self.route is not None else None,
            "route_label": self.route.label if self.route is not None else None,
            "ssh_host": self.route.ssh_host if self.route is not None else None,
            "latency_ms": self.latency_ms,
            "error": self.error,
            "checked_routes": list(self.checked_routes),
        }


@dataclass(frozen=True, slots=True)
class RemoteTurnLaunchSpec:
    """Prepared SSH command and encrypted stdin setup payload for a remote CLI turn."""

    route: SshRouteSpec
    argv: tuple[str, ...]
    setup_line: str
    remote_mcp_port: int | None
    staged_media_count: int


def probe_ssh_routes(
    routes: Sequence[SshRouteSpec],
    *,
    run_fn: Any = subprocess.run,
) -> SshRouteProbeResult:
    """Test configured SSH routes in priority order and return the first healthy route."""
    if not routes:
        return SshRouteProbeResult(ok=False, route=None, latency_ms=None, error="no SSH routes configured")

    checked: list[dict[str, Any]] = []
    last_error = "SSH connection failed"
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

    for route in routes:
        argv = [*build_ssh_base_argv(route), "true"]
        t0 = time.monotonic()
        try:
            proc = run_fn(
                argv,
                capture_output=True,
                text=True,
                timeout=max(3, route.connect_timeout_s + 2),
                creationflags=creationflags,
            )
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            if proc.returncode == 0:
                checked.append(
                    {
                        "name": route.name,
                        "label": route.label,
                        "ssh_host": route.ssh_host,
                        "ok": True,
                        "latency_ms": elapsed_ms,
                    }
                )
                return SshRouteProbeResult(
                    ok=True,
                    route=route,
                    latency_ms=elapsed_ms,
                    checked_routes=tuple(checked),
                )
            err = (proc.stderr or proc.stdout or f"ssh exited {proc.returncode}").strip()[:240]
            last_error = err
            checked.append(
                {
                    "name": route.name,
                    "label": route.label,
                    "ssh_host": route.ssh_host,
                    "ok": False,
                    "latency_ms": elapsed_ms,
                    "error": err,
                }
            )
        except Exception as exc:  # noqa: BLE001
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            err = str(exc)[:240]
            last_error = err
            checked.append(
                {
                    "name": route.name,
                    "label": route.label,
                    "ssh_host": route.ssh_host,
                    "ok": False,
                    "latency_ms": elapsed_ms,
                    "error": err,
                }
            )

    return SshRouteProbeResult(
        ok=False,
        route=None,
        latency_ms=None,
        error=last_error,
        checked_routes=tuple(checked),
    )


def collect_stageable_media_files(
    media_paths: Sequence[str | Path],
    *,
    max_total_bytes: int = DEFAULT_MAX_STAGE_MEDIA_BYTES,
) -> list[dict[str, Any]]:
    """Read approved media attachment files for temporary staging on an SSH remote host."""
    staged: list[dict[str, Any]] = []
    seen: set[str] = set()
    total_bytes = 0

    for idx, raw_path in enumerate(media_paths):
        try:
            path = Path(raw_path).expanduser().resolve()
        except OSError:
            continue
        key = str(path)
        if key in seen or not path.is_file():
            continue
        if path.suffix.lower() not in ALLOWED_MEDIA_EXTENSIONS:
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size <= 0 or total_bytes + size > max_total_bytes:
            continue
        try:
            raw_bytes = path.read_bytes()
        except OSError:
            continue
        seen.add(key)
        total_bytes += len(raw_bytes)
        safe_name = f"media_{idx:02d}{path.suffix.lower()}"
        raw_str = str(raw_path)
        host_paths: list[str] = []
        for candidate_path in (raw_str, key):
            if candidate_path and candidate_path not in host_paths:
                host_paths.append(candidate_path)
        staged.append(
            {
                "host_path": raw_str,
                "host_paths": host_paths,
                "rel_name": safe_name,
                "b64": base64.b64encode(raw_bytes).decode("ascii"),
            }
        )
    return staged


_REMOTE_MCP_PORT_LOCK = threading.Lock()
_RECENT_REMOTE_MCP_PORTS: deque[int] = deque(maxlen=256)
# Below every ephemeral range Linux hands out on its own (32768-60999 by default, often lowered to 15000).
REMOTE_MCP_PORT_MIN = 10_500
REMOTE_MCP_PORT_MAX = 14_900


def is_remote_port_forwarding_failed(stderr_text: str | None) -> bool:
    """Return True when OpenSSH exited because the reverse tunnel listen port was busy."""
    return "remote port forwarding failed" in str(stderr_text or "").lower()


def choose_remote_mcp_port(*, exclude: Collection[int] = ()) -> int:
    """Pick an unprivileged loopback port below the Linux ephemeral range without recent collisions."""
    rng = random.SystemRandom()
    excluded = set(exclude)
    with _REMOTE_MCP_PORT_LOCK:
        recent = set(_RECENT_REMOTE_MCP_PORTS)
        for _ in range(64):
            cand = rng.randint(REMOTE_MCP_PORT_MIN, REMOTE_MCP_PORT_MAX)
            if cand not in recent and cand not in excluded:
                _RECENT_REMOTE_MCP_PORTS.append(cand)
                return cand
        for _ in range(64):
            cand = rng.randint(REMOTE_MCP_PORT_MIN, REMOTE_MCP_PORT_MAX)
            if cand not in excluded:
                _RECENT_REMOTE_MCP_PORTS.append(cand)
                return cand
        cand = rng.randint(REMOTE_MCP_PORT_MIN, REMOTE_MCP_PORT_MAX)
        _RECENT_REMOTE_MCP_PORTS.append(cand)
        return cand


def build_remote_turn_launch(
    account: CliAccountRecord,
    route: SshRouteSpec,
    *,
    system_prompt: str,
    model: str | None,
    effort: str | None,
    mcp_url: str | None = None,
    mcp_token: str | None = None,
    server_name: str = "orin",
    tool_timeout_ms: int = 300_000,
    media_paths: Sequence[str | Path] = (),
    stage_media: bool = True,
    max_stage_media_bytes: int = DEFAULT_MAX_STAGE_MEDIA_BYTES,
    remote_mcp_port: int | None = None,
) -> RemoteTurnLaunchSpec:
    """Build the SSH ``argv`` and encrypted stdin setup line for an ``ssh_remote`` turn."""
    remote_home = validate_remote_path(
        account.config.get("remote_home") or "~/.orin-cli-accounts/antigravity",
        field_name="remote_home",
        required=True,
    )
    remote_binary = validate_remote_path(
        account.config.get("remote_binary") or "agy",
        field_name="remote_binary",
        required=True,
    )

    reverse_forwards: tuple[tuple[int, int], ...] = ()
    effective_remote_mcp_url = ""
    chosen_remote_port: int | None = None
    if mcp_url:
        parsed = urlparse(mcp_url)
        host_port = parsed.port
        if host_port is None:
            raise ValueError("local MCP URL must include an explicit loopback port")
        chosen_remote_port = remote_mcp_port or choose_remote_mcp_port()
        reverse_forwards = ((chosen_remote_port, host_port),)
        path_part = parsed.path or "/mcp"
        effective_remote_mcp_url = f"http://127.0.0.1:{chosen_remote_port}{path_part}"

    staged_media = (
        collect_stageable_media_files(media_paths, max_total_bytes=max_stage_media_bytes)
        if stage_media and media_paths
        else []
    )

    clean_model, clean_effort = normalize_remote_model_and_effort(model, effort)
    setup_payload: dict[str, Any] = {
        "remote_home": remote_home,
        "remote_binary": remote_binary,
        "model": clean_model,
        "effort": clean_effort,
        "system_prompt": system_prompt,
        "mcp_url": effective_remote_mcp_url,
        "mcp_token": mcp_token or "",
        "server_name": server_name or "orin",
        "timeout_seconds": max(10, int(tool_timeout_ms // 1000)),
        "media_files": staged_media,
    }
    setup_line = json.dumps(setup_payload, ensure_ascii=False) + "\n"

    runner_b64 = base64.b64encode(
        zlib.compress(_REMOTE_TURN_RUNNER_SCRIPT.encode("utf-8"), level=9)
    ).decode("ascii")
    remote_cmd = (
        "python3 -u -c "
        f"\"import base64,zlib;exec(zlib.decompress(base64.b64decode('{runner_b64}')).decode('utf-8'))\""
    )
    argv = tuple([*build_ssh_base_argv(route, reverse_forwards=reverse_forwards), remote_cmd])

    return RemoteTurnLaunchSpec(
        route=route,
        argv=argv,
        setup_line=setup_line,
        remote_mcp_port=chosen_remote_port,
        staged_media_count=len(staged_media),
    )


def build_remote_python_exec_argv(
    route: SshRouteSpec,
    python_source: str,
) -> list[str]:
    """Build a safe SSH command running a self-contained Python 3 snippet without shell interpolation."""
    code_b64 = base64.b64encode(python_source.encode("utf-8")).decode("ascii")
    remote_cmd = (
        f"python3 -u -c \"import base64;exec(base64.b64decode('{code_b64}').decode('utf-8'))\""
    )
    return [*build_ssh_base_argv(route), remote_cmd]


def remote_env_overrides(account: CliAccountRecord) -> Mapping[str, str]:
    remote_home = str(account.config.get("remote_home") or "~/.orin-cli-accounts/antigravity")
    return {
        "HOME": remote_home,
        "AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "1",
        "AGY_CLI_DISABLE_AUTO_UPDATE": "true",
    }
