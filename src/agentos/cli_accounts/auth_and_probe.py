"""Interactive `--no-browser` OAuth login sessions and per-account status/quota probing."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable
from uuid import uuid4

from agentos.providers.antigravity_cli.command import (
    build_isolated_antigravity_env,
    resolve_antigravity_binary,
)
from agentos.quota.active_probe import parse_agy_usage

from .models import CliAccountRecord, ProxyDecryptionError
from .remote_ssh import build_remote_python_exec_argv, probe_ssh_routes
from .security import (
    extract_oauth_code,
    validate_isolated_profile_dir,
    validate_remote_path,
)

_OAUTH_URL_RE = re.compile(r"https://accounts\.google\.com/o/oauth2/[^\s\"'<>]+")
_SIGNED_IN_EMAIL_RE = re.compile(r"Signed in as\s+([^\s()]+@[^\s()]+)", re.IGNORECASE)
_LOGIN_SESSION_TTL_S = 300.0

_REMOTE_LOGIN_HELPER_SCRIPT = r"""
import json, os, pty, select, shutil, subprocess, sys, time

line = sys.stdin.buffer.readline()
if not line:
    raise SystemExit(2)
cfg = json.loads(line.decode("utf-8"))
remote_home = os.path.expanduser(str(cfg.get("remote_home") or "~/.orin-cli-accounts/antigravity"))
remote_bin = os.path.expanduser(str(cfg.get("remote_binary") or "agy"))
os.makedirs(remote_home, exist_ok=True)
try:
    os.chmod(remote_home, 0o700)
except OSError:
    pass

resolved_bin = shutil.which(remote_bin) or remote_bin
if not os.path.isfile(resolved_bin):
    for cand in (os.path.expanduser("~/.local/bin/agy"), "/usr/local/bin/agy", "/usr/bin/agy"):
        if os.path.isfile(cand):
            resolved_bin = cand
            break

env = os.environ.copy()
env["HOME"] = remote_home
env["XDG_CONFIG_HOME"] = os.path.join(remote_home, ".config")
env["XDG_DATA_HOME"] = os.path.join(remote_home, ".local", "share")
env["XDG_CACHE_HOME"] = os.path.join(remote_home, ".cache")
env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "1"
env.setdefault("AGY_CLI_DISABLE_AUTO_UPDATE", "true")
env["NO_COLOR"] = "1"
env["TERM"] = "dumb"

master_fd, slave_fd = pty.openpty()
proc = subprocess.Popen(
    [resolved_bin, "login", "--no-browser"],
    stdin=slave_fd,
    stdout=slave_fd,
    stderr=slave_fd,
    env=env,
    close_fds=True,
)
os.close(slave_fd)

stdin_fd = sys.stdin.fileno()
try:
    while True:
        rlist = [master_fd]
        if stdin_fd is not None:
            rlist.append(stdin_fd)
        ready, _, _ = select.select(rlist, [], [], 0.25)
        if master_fd in ready:
            try:
                data = os.read(master_fd, 4096)
            except OSError:
                data = b""
            if not data:
                break
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
        if stdin_fd is not None and stdin_fd in ready:
            chunk = os.read(stdin_fd, 4096)
            if not chunk:
                stdin_fd = None
            else:
                os.write(master_fd, chunk)
        if proc.poll() is not None:
            # Drain remaining PTY output briefly.
            for _ in range(5):
                r2, _, _ = select.select([master_fd], [], [], 0.05)
                if not r2:
                    break
                try:
                    tail = os.read(master_fd, 4096)
                except OSError:
                    break
                if not tail:
                    break
                sys.stdout.buffer.write(tail)
                sys.stdout.buffer.flush()
            break
finally:
    try:
        os.close(master_fd)
    except OSError:
        pass
raise SystemExit(proc.wait())
"""

_REMOTE_PROBE_SCRIPT = r"""
import json, os, shutil, subprocess, sys, tempfile

line = sys.stdin.buffer.readline()
cfg = json.loads(line.decode("utf-8")) if line else {}
remote_home = os.path.expanduser(str(cfg.get("remote_home") or "~/.orin-cli-accounts/antigravity"))
remote_bin = os.path.expanduser(str(cfg.get("remote_binary") or "agy"))
os.makedirs(remote_home, exist_ok=True)

resolved_bin = shutil.which(remote_bin) or remote_bin
if not os.path.isfile(resolved_bin):
    for cand in (os.path.expanduser("~/.local/bin/agy"), "/usr/local/bin/agy", "/usr/bin/agy"):
        if os.path.isfile(cand):
            resolved_bin = cand
            break

env = os.environ.copy()
env["HOME"] = remote_home
env["XDG_CONFIG_HOME"] = os.path.join(remote_home, ".config")
env["XDG_DATA_HOME"] = os.path.join(remote_home, ".local", "share")
env["XDG_CACHE_HOME"] = os.path.join(remote_home, ".cache")
env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "1"
env.setdefault("AGY_CLI_DISABLE_AUTO_UPDATE", "true")
env["NO_COLOR"] = "1"
env["TERM"] = "dumb"
for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS"):
    env.pop(k, None)

out = {"binary_found": os.path.isfile(resolved_bin) or bool(shutil.which(resolved_bin))}
if not out["binary_found"]:
    print(json.dumps(out))
    raise SystemExit(0)

st = subprocess.run([resolved_bin, "login", "--status"], capture_output=True, text=True, env=env, timeout=15)
out["login_rc"] = st.returncode
out["login_stdout"] = (st.stdout or "").strip()
out["login_stderr"] = (st.stderr or "").strip()

if st.returncode == 0 and "signed in" in (out["login_stdout"] + " " + out["login_stderr"]).lower():
    tmp = tempfile.mkdtemp(prefix="orin-agy-probe-")
    try:
        us = subprocess.run(
            [resolved_bin, "-p", "/usage", "--output-format", "json"],
            capture_output=True,
            text=True,
            env=env,
            cwd=tmp,
            timeout=25,
        )
        out["usage_rc"] = us.returncode
        out["usage_stdout"] = (us.stdout or "").strip()
        out["usage_stderr"] = (us.stderr or "").strip()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

print(json.dumps(out, ensure_ascii=False))
"""


def parse_signed_in_email(text: str | None) -> str | None:
    if not text:
        return None
    match = _SIGNED_IN_EMAIL_RE.search(text)
    if match:
        return match.group(1).strip()
    return None


def summarize_agy_usage_json(raw_stdout: str, *, observed_at: datetime | None = None) -> dict[str, Any] | None:
    """Parse ``agy -p "/usage" --output-format json`` into normalized group buckets."""
    text = str(raw_stdout or "").strip()
    if not text:
        return None
    # Tolerate leading warning lines before the JSON object.
    brace = text.find("{")
    if brace < 0:
        return None
    try:
        payload = json.loads(text[brace:])
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(payload, dict):
        return None
    now = observed_at or datetime.now(UTC)
    snapshots = parse_agy_usage(payload, observed_at=now)
    if not snapshots:
        return None

    groups: dict[str, dict[str, Any]] = {}
    for snap in snapshots:
        raw_name = str(snap.scope_model or "Gemini Models")
        lower = raw_name.lower()
        key = "claude_gpt" if ("claude" in lower or "gpt" in lower) else "gemini"
        entry = groups.setdefault(
            key,
            {
                "name": raw_name,
                "weekly_used_pct": None,
                "weekly_remaining_pct": None,
                "weekly_reset_at": None,
                "five_hour_used_pct": None,
                "five_hour_remaining_pct": None,
                "five_hour_reset_at": None,
            },
        )
        win = str(getattr(snap, "window_kind", "") or "").strip().lower()
        if win in {"seven_day", "7d", "weekly"}:
            if snap.used_percent is not None:
                used = round(float(snap.used_percent), 1)
                entry["weekly_used_pct"] = used
                entry["weekly_remaining_pct"] = round(max(0.0, 100.0 - used), 1)
            entry["weekly_reset_at"] = snap.resets_at.isoformat() if snap.resets_at else None
        elif win in {"five_hour", "5h"}:
            if snap.used_percent is not None:
                used = round(float(snap.used_percent), 1)
                entry["five_hour_used_pct"] = used
                entry["five_hour_remaining_pct"] = round(max(0.0, 100.0 - used), 1)
            entry["five_hour_reset_at"] = snap.resets_at.isoformat() if snap.resets_at else None

    if not groups:
        return None
    return {
        "observed_at": now.isoformat(),
        "groups": groups,
    }


def build_local_account_env(
    account: CliAccountRecord,
    *,
    proxy_url: str | None = None,
    base_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build a safe subprocess env for `local_default` or `local_isolated` accounts."""
    if account.account_kind == "local_default":
        return build_isolated_antigravity_env(base_env)
    if account.account_kind == "local_isolated":
        if account.has_proxy and not (proxy_url and str(proxy_url).strip()):
            raise ProxyDecryptionError(
                "Proxy is configured for this account but could not be decrypted; refusing direct connection."
            )
        raw_profile_dir = str(account.config.get("profile_dir") or "").strip()
        if not raw_profile_dir:
            raise ValueError("local_isolated account is missing profile_dir")
        safe_profile_dir = validate_isolated_profile_dir(
            raw_profile_dir,
            provider=account.provider,
            account_id=account.id,
            allow_legacy=True,
        )
        profile_path = Path(safe_profile_dir)
        profile_path.mkdir(parents=True, exist_ok=True)
        return build_isolated_antigravity_env(
            base_env,
            profile_home=profile_path,
            force_file_token_storage=True,
            proxy_url=proxy_url,
        )
    raise ValueError(f"build_local_account_env does not apply to {account.account_kind}")


def has_local_antigravity_login(
    *,
    env: dict[str, str] | None = None,
    run_fn: Callable[..., Any] = subprocess.run,
) -> bool:
    """Return True when the local host has `agy` installed and an active local login."""
    binary = resolve_antigravity_binary(env)
    if not binary:
        return False
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    isolated_env = build_isolated_antigravity_env(env)
    try:
        st = run_fn(
            [binary, "login", "--status"],
            capture_output=True,
            text=True,
            env=isolated_env,
            timeout=5,
            creationflags=creationflags,
        )
    except Exception:  # noqa: BLE001
        return False
    combined = f"{getattr(st, 'stdout', '') or ''} {getattr(st, 'stderr', '') or ''}"
    return getattr(st, "returncode", 1) == 0 and "signed in" in combined.lower()


@dataclass
class AccountProbeResult:
    ok: bool
    authenticated: bool
    email: str | None
    status: str
    quota: dict[str, Any] | None
    health: dict[str, Any]
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "authenticated": self.authenticated,
            "email": self.email,
            "status": self.status,
            "quota": self.quota,
            "health": self.health,
            "error": self.error,
        }


def probe_account_status_and_quota(
    account: CliAccountRecord,
    *,
    proxy_url: str | None = None,
    run_fn: Callable[..., Any] = subprocess.run,
) -> AccountProbeResult:
    """Check connectivity, OAuth status and real `/usage` quota for a single CLI account."""
    now = datetime.now(UTC)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

    if account.is_remote:
        routes = account.ssh_routes()
        route_probe = probe_ssh_routes(routes, run_fn=run_fn)
        if not route_probe.ok or route_probe.route is None:
            return AccountProbeResult(
                ok=False,
                authenticated=False,
                email=account.email,
                status="unreachable",
                quota=account.last_quota,
                health={**route_probe.to_dict(), "checked_at": now.isoformat()},
                error=route_probe.error or "SSH host unreachable",
            )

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
        argv = build_remote_python_exec_argv(route_probe.route, _REMOTE_PROBE_SCRIPT)
        setup_line = json.dumps(
            {"remote_home": remote_home, "remote_binary": remote_binary},
            ensure_ascii=False,
        ) + "\n"
        try:
            proc = run_fn(
                argv,
                input=setup_line,
                capture_output=True,
                text=True,
                timeout=35,
                creationflags=creationflags,
            )
        except Exception as exc:  # noqa: BLE001
            return AccountProbeResult(
                ok=False,
                authenticated=False,
                email=account.email,
                status="unreachable",
                quota=account.last_quota,
                health={**route_probe.to_dict(), "checked_at": now.isoformat()},
                error=f"remote probe failed: {exc}",
            )

        raw_out = (proc.stdout or "").strip()
        brace = raw_out.find("{")
        if proc.returncode != 0 or brace < 0:
            err = (proc.stderr or raw_out or f"remote probe exited {proc.returncode}").strip()[:240]
            return AccountProbeResult(
                ok=False,
                authenticated=False,
                email=account.email,
                status="unreachable",
                quota=account.last_quota,
                health={**route_probe.to_dict(), "checked_at": now.isoformat()},
                error=err,
            )

        try:
            data = json.loads(raw_out[brace:])
        except Exception as exc:  # noqa: BLE001
            return AccountProbeResult(
                ok=False,
                authenticated=False,
                email=account.email,
                status="unreachable",
                quota=account.last_quota,
                health={**route_probe.to_dict(), "checked_at": now.isoformat()},
                error=f"invalid remote probe payload: {exc}",
            )

        if not data.get("binary_found"):
            return AccountProbeResult(
                ok=False,
                authenticated=False,
                email=account.email,
                status="unreachable",
                quota=account.last_quota,
                health={**route_probe.to_dict(), "checked_at": now.isoformat()},
                error=f"remote binary '{remote_binary}' not found on {route_probe.route.ssh_host}",
            )

        login_text = f"{data.get('login_stdout') or ''} {data.get('login_stderr') or ''}"
        email = parse_signed_in_email(login_text)
        authenticated = int(data.get("login_rc", 1)) == 0 and "signed in" in login_text.lower()
        if not authenticated:
            return AccountProbeResult(
                ok=True,
                authenticated=False,
                email=None,
                status="auth_required",
                quota=None,
                health={**route_probe.to_dict(), "checked_at": now.isoformat()},
                error="remote account is not signed in",
            )

        quota = summarize_agy_usage_json(str(data.get("usage_stdout") or ""), observed_at=now)
        return AccountProbeResult(
            ok=True,
            authenticated=True,
            email=email or account.email,
            status="active",
            quota=quota or account.last_quota,
            health={**route_probe.to_dict(), "checked_at": now.isoformat()},
            error=None,
        )

    # Local account (`local_default` or `local_isolated`)
    binary = resolve_antigravity_binary()
    if not binary:
        return AccountProbeResult(
            ok=False,
            authenticated=False,
            email=account.email,
            status="unreachable",
            quota=account.last_quota,
            health={"ok": False, "route": "local", "checked_at": now.isoformat()},
            error="agy binary not found on this machine",
        )

    env = build_local_account_env(account, proxy_url=proxy_url)
    t0 = time.monotonic()
    try:
        st = run_fn(
            [binary, "login", "--status"],
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
            creationflags=creationflags,
        )
    except Exception as exc:  # noqa: BLE001
        return AccountProbeResult(
            ok=False,
            authenticated=False,
            email=account.email,
            status="unreachable",
            quota=account.last_quota,
            health={"ok": False, "route": "local", "checked_at": now.isoformat()},
            error=f"agy login --status failed: {exc}",
        )

    latency_ms = int((time.monotonic() - t0) * 1000)
    login_text = f"{st.stdout or ''} {st.stderr or ''}"
    email = parse_signed_in_email(login_text)
    authenticated = st.returncode == 0 and "signed in" in login_text.lower()
    health = {
        "ok": True,
        "route": "local",
        "route_label": "PC local",
        "latency_ms": latency_ms,
        "checked_at": now.isoformat(),
    }
    if not authenticated:
        return AccountProbeResult(
            ok=True,
            authenticated=False,
            email=None,
            status="auth_required",
            quota=None,
            health=health,
            error="account is not signed in",
        )

    quota: dict[str, Any] | None = None
    with tempfile.TemporaryDirectory(prefix="orin-agy-probe-") as tmpdir:
        try:
            us = run_fn(
                [binary, "-p", "/usage", "--output-format", "json"],
                capture_output=True,
                text=True,
                env=env,
                cwd=tmpdir,
                timeout=25,
                creationflags=creationflags,
            )
            if us.returncode == 0:
                quota = summarize_agy_usage_json(us.stdout or "", observed_at=now)
        except Exception:  # noqa: BLE001 - auth succeeded; keep last known quota
            quota = None

    return AccountProbeResult(
        ok=True,
        authenticated=True,
        email=email or account.email,
        status="active",
        quota=quota or account.last_quota,
        health=health,
        error=None,
    )


@dataclass
class _ActiveLoginProcess:
    session_id: str
    user_id: str
    account_id: str
    provider: str
    auth_url: str
    proc: subprocess.Popen[bytes]
    output_lines: list[str]
    output_queue: queue.Queue[str]
    created_monotonic: float
    expires_at: datetime


class CliAccountLoginManager:
    """Manages short-lived `agy login --no-browser` sessions for isolated and SSH accounts."""

    def __init__(self, *, ttl_seconds: float = _LOGIN_SESSION_TTL_S) -> None:
        self._ttl_seconds = float(ttl_seconds)
        self._lock = threading.Lock()
        self._sessions: dict[str, _ActiveLoginProcess] = {}

    def _prune_expired(self) -> None:
        now = time.monotonic()
        expired = [
            sid
            for sid, sess in self._sessions.items()
            if (now - sess.created_monotonic) > self._ttl_seconds or sess.proc.poll() is not None
        ]
        for sid in expired:
            sess = self._sessions.pop(sid, None)
            if sess is not None and sess.proc.poll() is None:
                try:
                    sess.proc.terminate()
                except Exception:  # noqa: BLE001
                    pass

    def start_login(
        self,
        account: CliAccountRecord,
        *,
        proxy_url: str | None = None,
    ) -> dict[str, Any]:
        if account.account_kind == "local_default":
            raise ValueError(
                "In-app OAuth login is disabled for local_default accounts so your host login is never modified."
            )

        with self._lock:
            self._prune_expired()
            # Cancel any previous pending login session for the same account.
            for sid, existing in list(self._sessions.items()):
                if existing.user_id == account.user_id and existing.account_id == account.id:
                    self._sessions.pop(sid, None)
                    if existing.proc.poll() is None:
                        try:
                            existing.proc.terminate()
                        except Exception:  # noqa: BLE001
                            pass

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        setup_line: bytes | None = None

        if account.account_kind == "local_isolated":
            binary = resolve_antigravity_binary()
            if not binary:
                raise RuntimeError("agy binary not found on this machine")
            env = build_local_account_env(account, proxy_url=proxy_url)
            argv = [binary, "login", "--no-browser"]
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
                creationflags=creationflags,
            )
        else:
            probe = probe_ssh_routes(account.ssh_routes())
            if not probe.ok or probe.route is None:
                raise RuntimeError(probe.error or "No reachable SSH route for remote login")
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
            argv = build_remote_python_exec_argv(probe.route, _REMOTE_LOGIN_HELPER_SCRIPT)
            setup_line = (
                json.dumps(
                    {"remote_home": remote_home, "remote_binary": remote_binary},
                    ensure_ascii=False,
                )
                + "\n"
            ).encode("utf-8")
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=creationflags,
            )
            if proc.stdin is not None and setup_line is not None:
                proc.stdin.write(setup_line)
                proc.stdin.flush()

        lines: list[str] = []
        line_queue: queue.Queue[str] = queue.Queue()

        def _reader() -> None:
            if proc.stdout is None:
                return
            try:
                while True:
                    chunk = proc.stdout.readline()
                    if not chunk:
                        break
                    decoded = chunk.decode("utf-8", errors="replace")
                    lines.append(decoded)
                    line_queue.put(decoded)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=_reader, daemon=True).start()

        auth_url: str | None = None
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            try:
                text = line_queue.get(timeout=0.25)
                match = _OAUTH_URL_RE.search(text)
                if match:
                    auth_url = match.group(0)
                    break
            except queue.Empty:
                if proc.poll() is not None:
                    break

        if not auth_url:
            if proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:  # noqa: BLE001
                    pass
            tail = "".join(lines)[-400:].strip()
            raise RuntimeError(f"Could not obtain OAuth login URL from agy: {tail or 'timeout'}")

        session_id = f"clilogin_{uuid4().hex[:16]}"
        expires_at = datetime.fromtimestamp(time.time() + self._ttl_seconds, tz=UTC)
        entry = _ActiveLoginProcess(
            session_id=session_id,
            user_id=account.user_id,
            account_id=account.id,
            provider=account.provider,
            auth_url=auth_url,
            proc=proc,
            output_lines=lines,
            output_queue=line_queue,
            created_monotonic=time.monotonic(),
            expires_at=expires_at,
        )
        with self._lock:
            self._sessions[session_id] = entry

        return {
            "session_id": session_id,
            "auth_url": auth_url,
            "expires_at": expires_at.isoformat(),
            "expires_in_seconds": int(self._ttl_seconds),
        }

    def complete_login(
        self,
        *,
        user_id: str,
        account_id: str,
        session_id: str,
        code_or_url: str,
    ) -> dict[str, Any]:
        code = extract_oauth_code(code_or_url)
        with self._lock:
            sess = self._sessions.pop(str(session_id or "").strip(), None)
        if sess is None or sess.user_id != user_id or sess.account_id != account_id:
            raise ValueError("Login session expired or not found; start a new login link.")
        if sess.proc.poll() is not None:
            tail = "".join(sess.output_lines)[-300:].strip()
            raise RuntimeError(f"Login session already ended: {tail or 'timed out'}")

        try:
            if sess.proc.stdin is not None:
                sess.proc.stdin.write((code + "\n").encode("utf-8"))
                sess.proc.stdin.flush()
            rc = sess.proc.wait(timeout=30)
        except subprocess.TimeoutExpired as exc:
            try:
                sess.proc.terminate()
            except Exception:  # noqa: BLE001
                pass
            raise RuntimeError("Timed out waiting for agy OAuth exchange to complete") from exc
        finally:
            try:
                if sess.proc.stdin is not None:
                    sess.proc.stdin.close()
            except Exception:  # noqa: BLE001
                pass

        combined = "".join(sess.output_lines)
        if rc != 0:
            raise RuntimeError(f"agy login failed (exit {rc}): {combined[-300:].strip()}")

        return {
            "ok": True,
            "email": parse_signed_in_email(combined),
            "output": combined[-400:].strip(),
        }

    def shutdown(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for sess in sessions:
            if sess.proc.poll() is None:
                try:
                    sess.proc.terminate()
                except Exception:  # noqa: BLE001
                    pass
