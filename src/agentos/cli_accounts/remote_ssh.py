"""Self-contained SSH remote execution, route probing, MCP reverse tunnel and media staging.

No manual helper script installation is required on the remote host: only ``agy`` and
``python3`` (standard on Linux VPS hosts). Secrets such as the ephemeral MCP Bearer token
and system prompt are delivered exclusively over the encrypted SSH ``stdin`` channel on the
initial setup line and never appear in remote ``argv`` or ``ps`` output.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import json
import os
from pathlib import Path
import random
import subprocess
import time
from typing import Any, Mapping, Sequence
from urllib.parse import urlparse

from agentos.providers.antigravity_cli.media_gate import ALLOWED_MEDIA_EXTENSIONS

from .models import (
    DEFAULT_MAX_STAGE_MEDIA_BYTES,
    CliAccountRecord,
    SshRouteSpec,
)
from .security import build_ssh_base_argv, validate_remote_path

# Compact, self-contained Python 3 runner executed on the remote SSH host.
# Protocol:
#   Line 1 on stdin: JSON setup object (never placed in argv/ps):
#     {remote_home, remote_binary, model, effort, system_prompt, mcp_url, mcp_token,
#      server_name, timeout_seconds, media_files: [{host_path, rel_name, b64}]}
#   Subsequent lines on stdin: verbatim agy stream-json lines (media paths rewritten).
_REMOTE_TURN_RUNNER_SCRIPT = r"""
import base64, json, os, shutil, signal, subprocess, sys, tempfile, threading
from pathlib import Path

def main():
    first_line = sys.stdin.buffer.readline()
    if not first_line:
        sys.stderr.write("orin-ssh-runner: missing setup line\n")
        return 2
    cfg = json.loads(first_line.decode("utf-8"))
    remote_home = os.path.expanduser(str(cfg.get("remote_home") or "~/.orin-cli-accounts/antigravity"))
    remote_binary = os.path.expanduser(str(cfg.get("remote_binary") or "agy"))
    os.makedirs(remote_home, exist_ok=True)
    try:
        os.chmod(remote_home, 0o700)
    except OSError:
        pass

    tmp_dir = Path(tempfile.mkdtemp(prefix="orin-agy-turn-"))
    try:
        os.chmod(tmp_dir, 0o700)
        agents_dir = tmp_dir / ".agents"
        agents_dir.mkdir(parents=True, exist_ok=True)

        system_prompt = str(cfg.get("system_prompt") or "")
        agent_md = (
            "---\n"
            "name: orin\n"
            "description: Orin native agent turn\n"
            "---\n\n"
            + system_prompt
        )
        (agents_dir / "orin.md").write_text(agent_md, encoding="utf-8")

        media_map = {}
        media_files = cfg.get("media_files") or []
        if media_files:
            media_dir = tmp_dir / "media"
            media_dir.mkdir(parents=True, exist_ok=True)
            for item in media_files:
                host_path = str(item.get("host_path") or "")
                rel_name = os.path.basename(str(item.get("rel_name") or "attachment.bin"))
                raw_b64 = str(item.get("b64") or "")
                if not host_path or not raw_b64:
                    continue
                dest = media_dir / rel_name
                dest.write_bytes(base64.b64decode(raw_b64))
                media_map[host_path] = str(dest)

        server_name = str(cfg.get("server_name") or "orin")
        mcp_url = str(cfg.get("mcp_url") or "")
        mcp_token = str(cfg.get("mcp_token") or "")
        timeout_s = max(10, int(cfg.get("timeout_seconds") or 300))

        deny_rules = [
            "command(*)",
            "write_file(*)",
            "edit_file(*)",
            "multi_edit(*)",
            "notebook_edit(*)",
            "list_dir(*)",
            "find_by_name(*)",
            "grep_search(*)",
            "search_web(*)",
            "read_url_content(*)",
            "browser_subagent(*)",
        ]
        allow_rules = []
        if mcp_url:
            allow_rules.append(f"mcp:{server_name}:*")
        if media_map:
            for remote_media in media_map.values():
                allow_rules.append(f"read_file({remote_media})")
        else:
            deny_rules.append("read_file(*)")

        settings_obj = {
            "permissions": {
                "allow": allow_rules,
                "deny": deny_rules,
            },
        }
        if mcp_url:
            srv = {
                "httpUrl": mcp_url,
                "url": mcp_url,
                "timeoutSeconds": timeout_s,
            }
            if mcp_token:
                srv["headers"] = {"Authorization": f"Bearer {mcp_token}"}
            settings_obj["mcpServers"] = {server_name: srv}

        settings_path = agents_dir / "orin_settings.json"
        settings_path.write_text(json.dumps(settings_obj, ensure_ascii=False), encoding="utf-8")
        try:
            os.chmod(settings_path, 0o600)
        except OSError:
            pass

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

        argv = [
            resolved_bin,
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--disable-slash-commands",
            "--agent", "orin",
            "--settings", str(settings_path),
        ]
        model = str(cfg.get("model") or "").strip()
        if model:
            argv.extend(["--model", model])
        effort = str(cfg.get("effort") or "").strip()
        if effort:
            argv.extend(["--effort", effort])

        env = os.environ.copy()
        env["HOME"] = remote_home
        env["XDG_CONFIG_HOME"] = os.path.join(remote_home, ".config")
        env["XDG_DATA_HOME"] = os.path.join(remote_home, ".local", "share")
        env["XDG_CACHE_HOME"] = os.path.join(remote_home, ".cache")
        env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "1"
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

        proc = subprocess.Popen(
            argv,
            cwd=str(tmp_dir),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        def _forward_signal(signum, _frame):
            try:
                proc.terminate()
            except Exception:
                pass

        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, _forward_signal)
            except Exception:
                pass

        def _pump_stdin():
            try:
                while True:
                    line = sys.stdin.buffer.readline()
                    if not line:
                        break
                    if media_map:
                        text = line.decode("utf-8", errors="replace")
                        for h_path, r_path in media_map.items():
                            text = text.replace(h_path, r_path)
                            text = text.replace(h_path.replace("\\", "/"), r_path)
                            text = text.replace(h_path.replace("/", "\\"), r_path)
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
                    dst.write(chunk)
                    dst.flush()
            except Exception:
                pass

        t_in = threading.Thread(target=_pump_stdin, daemon=True)
        t_out = threading.Thread(target=_pump_stream, args=(proc.stdout, sys.stdout.buffer), daemon=True)
        t_err = threading.Thread(target=_pump_stream, args=(proc.stderr, sys.stderr.buffer), daemon=True)
        t_in.start()
        t_out.start()
        t_err.start()
        rc = proc.wait()
        t_out.join(timeout=5)
        t_err.join(timeout=5)
        return int(rc)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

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
) -> list[dict[str, str]]:
    """Read approved media attachment files for temporary staging on an SSH remote host."""
    staged: list[dict[str, str]] = []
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
        staged.append(
            {
                "host_path": str(raw_path),
                "rel_name": safe_name,
                "b64": base64.b64encode(raw_bytes).decode("ascii"),
            }
        )
    return staged


def choose_remote_mcp_port() -> int:
    """Pick an unprivileged loopback port for the SSH reverse MCP tunnel."""
    return random.SystemRandom().randint(38_000, 58_000)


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

    setup_payload: dict[str, Any] = {
        "remote_home": remote_home,
        "remote_binary": remote_binary,
        "model": model or "",
        "effort": effort or "",
        "system_prompt": system_prompt,
        "mcp_url": effective_remote_mcp_url,
        "mcp_token": mcp_token or "",
        "server_name": server_name or "orin",
        "timeout_seconds": max(10, int(tool_timeout_ms // 1000)),
        "media_files": staged_media,
    }
    setup_line = json.dumps(setup_payload, ensure_ascii=False) + "\n"

    runner_b64 = base64.b64encode(_REMOTE_TURN_RUNNER_SCRIPT.encode("utf-8")).decode("ascii")
    remote_cmd = (
        f"python3 -u -c \"import base64;exec(base64.b64decode('{runner_b64}').decode('utf-8'))\""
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
    }
