"""Local preview server manager (`.orin/launch.json` & `.claude/launch.json`) with AgentBrowserView integration."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import socket
import subprocess
import threading
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from agentos.launcher.processes import ProcessGroup
from agentos.process_identity import kill_verified, process_created


_LAUNCH_CONFIG_PATHS = (
    ".orin/launch.json",
    ".claude/launch.json",
)
_PREVIEW_MANIFEST_PATH = ".orin/preview_servers.json"
_PREVIEW_LOG_DIR = ".orin/logs"
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_PORT_REGEX = re.compile(r"(?:--port|-p)\s*[= ]?\s*(\d{2,5})\b")
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
_LOCAL_URL_PORT_RE = re.compile(r"https?://(?:localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0):(\d{2,5})")

_LIVE_PROCESSES_LOCK = threading.Lock()
_LIVE_PROCESSES: dict[tuple[str, str], subprocess.Popen[bytes]] = {}
_LIVE_PROCESS_GROUPS: dict[tuple[str, str], ProcessGroup] = {}
_ACTIVE_PREVIEW_TARGETS: dict[str, dict[str, Any]] = {}

_SAFE_USER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_INTERNAL_SERVICE_BLOCKED_PORTS: frozenset[int] = frozenset(
    {
        2019,   # Caddy Admin API
        3306,   # MySQL
        5432,   # PostgreSQL
        6379,   # Redis
        8192,   # Voice Sidecar
        9222,   # Chrome DevTools Protocol (CDP)
        9229,   # Node.js inspector
        11434,  # Ollama
        20129,  # OmniRoute / Voice Sidecar default
        27017,  # MongoDB
    }
)

SANDBOX_PREVIEW_SOCKET_DIR = "/run/orin/preview"
SANDBOX_PREVIEW_SOCKET = "/run/orin/preview/preview.sock"
SANDBOX_PREVIEW_STATUS = "/run/orin/preview/ready.json"

_SANDBOX_PREVIEW_BRIDGE_SCRIPT = """
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time

args = sys.argv[1:]
sep = args.index("--")
bridge_args = args[:sep]
dev_argv = args[sep + 1:]

uds_path = "/run/orin/preview/preview.sock"
status_path = "/run/orin/preview/ready.json"
target_port = 5173
idx = 0
while idx < len(bridge_args):
    flag = bridge_args[idx]
    if flag == "--uds":
        uds_path = bridge_args[idx + 1]
        idx += 2
    elif flag == "--status":
        status_path = bridge_args[idx + 1]
        idx += 2
    elif flag == "--port":
        target_port = int(bridge_args[idx + 1])
        idx += 2
    else:
        idx += 1

stop_event = threading.Event()
lock = threading.Lock()
active = set()

os.makedirs(os.path.dirname(uds_path), exist_ok=True)
try:
    os.unlink(uds_path)
except OSError:
    pass

listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
listener.bind(uds_path)
try:
    os.chmod(uds_path, 0o600)
except OSError:
    pass
listener.listen(64)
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
        upstream = socket.create_connection(("127.0.0.1", target_port), timeout=5.0)
        upstream.settimeout(None)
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


def _probe_ready():
    while not stop_event.is_set():
        try:
            with socket.create_connection(("127.0.0.1", target_port), timeout=0.5):
                pass
            tmp = f"{status_path}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"ready": True, "port": target_port}, fh)
            os.replace(tmp, status_path)
            return
        except OSError:
            time.sleep(0.05)


threading.Thread(target=_accept_loop, daemon=True).start()
threading.Thread(target=_probe_ready, daemon=True).start()

child = subprocess.Popen(dev_argv)


def _forward_sig(_signum, _frame):
    try:
        child.terminate()
    except OSError:
        pass


for _sig_name in ("SIGTERM", "SIGINT"):
    _sig = getattr(signal, _sig_name, None)
    if _sig is not None:
        try:
            signal.signal(_sig, _forward_sig)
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
    for _p in (uds_path, status_path):
        try:
            os.unlink(_p)
        except OSError:
            pass
""".strip()


@dataclass(frozen=True, slots=True)
class ActivePreviewTarget:
    """Authorized active preview server target scoped to one conversation and user profile."""

    conversation_id: str
    user_id: str
    name: str
    url: str
    host: str
    port: int
    workspace_root: str | None = None
    sandboxed: bool = False
    uds_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "conversation_id": self.conversation_id,
            "user_id": self.user_id,
            "name": self.name,
            "url": self.url,
            "host": self.host,
            "port": self.port,
            "workspace_root": self.workspace_root,
            "sandboxed": self.sandboxed,
            "uds_path": self.uds_path,
        }


def blocked_preview_loopback_ports() -> frozenset[int]:
    """Return all loopback ports forbidden for preview registration and reverse-proxying."""
    from agentos.browser.local_proxy import default_orin_blocked_loopback_ports

    return frozenset(default_orin_blocked_loopback_ports() | _INTERNAL_SERVICE_BLOCKED_PORTS)


def is_preview_port_allowed(port: int) -> bool:
    """Return True iff ``port`` is an unprivileged non-internal-service TCP port (1024..65535)."""
    if not isinstance(port, int) or isinstance(port, bool):
        return False
    if port < 1024 or port > 65535:
        return False
    return port not in blocked_preview_loopback_ports()


def validate_preview_uds_path(uds_path: str | Path, *, user_id: str) -> Path:
    """Verify ``uds_path`` is strictly inside ``<data>/users/<user_id>/run/`` without traversal or symlinks."""
    from agentos.installation.paths import orin_paths

    clean_uid = str(user_id or "").strip()
    if not _SAFE_USER_ID_RE.fullmatch(clean_uid):
        raise PermissionError(f"unsafe user_id for preview UDS path: {user_id!r}")

    raw_str = str(uds_path or "").strip()
    if not raw_str or "\x00" in raw_str or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_str):
        raise PermissionError("invalid preview UDS path")

    candidate = Path(raw_str)
    if not candidate.is_absolute():
        raise PermissionError("preview UDS path must be absolute")
    if candidate.is_symlink():
        raise PermissionError("preview UDS path must not be a symlink")

    allowed_run_dir = (orin_paths().user_root(clean_uid) / "run").resolve(strict=False)
    resolved = candidate.resolve(strict=False)
    if not resolved.is_relative_to(allowed_run_dir) or resolved == allowed_run_dir:
        raise PermissionError(
            f"preview UDS path {uds_path!r} escapes profile run directory for user {clean_uid!r}"
        )
    return resolved


def resolve_active_preview_target(
    conversation_id: str,
    *,
    user_id: str,
    workspace_root: Path | None = None,
    allow_workspace_manifest_fallback: bool = True,
) -> dict[str, Any] | None:
    """Resolve the active loopback preview server target owned by ``user_id`` for ``conversation_id``.

    When ``allow_workspace_manifest_fallback`` is False (multi-profile server mode), never reads
    ``.orin/preview_servers.json`` from the sandbox-writable workspace; trusts only the daemon-held
    in-memory target registry.
    """
    conv_key = str(conversation_id or "").strip()
    owner_id = str(user_id or "").strip()
    if not conv_key or not owner_id:
        return None
    with _LIVE_PROCESSES_LOCK:
        entry = _ACTIVE_PREVIEW_TARGETS.get(conv_key)
        entry_copy = dict(entry) if entry is not None else None
    if entry_copy is not None:
        if entry_copy.get("user_id") != owner_id:
            return None
        try:
            validated = _validate_loopback_url(str(entry_copy.get("url") or ""))
        except PreviewServerError:
            return None
        if not validated:
            return None
        parts = urlsplit(validated)
        if parts.port is None or not is_preview_port_allowed(int(parts.port)):
            return None
        uds_val = entry_copy.get("uds_path")
        if uds_val is not None:
            try:
                validate_preview_uds_path(uds_val, user_id=owner_id)
            except PermissionError:
                return None
        return {**entry_copy, "url": validated, "port": int(parts.port), "uds_path": uds_val}
    if allow_workspace_manifest_fallback and workspace_root is not None:
        mgr = PreviewServerManager(workspace_root, user_id=owner_id, conversation_id=conv_key)
        return mgr.resolve_active_target(
            conv_key,
            user_id=owner_id,
            allow_workspace_manifest_fallback=True,
        )
    return None


def _valid_created(created: Any) -> bool:
    return (isinstance(created, int) and not isinstance(created, bool) and created > 0) or (
        isinstance(created, str) and bool(created.strip())
    )


def _detect_port_from_log(log_path: Path | None, start_offset: int = 0) -> int | None:
    if log_path is None or not log_path.is_file():
        return None
    try:
        with log_path.open("rb") as fh:
            if start_offset > 0:
                fh.seek(start_offset)
            raw = fh.read()
        clean = _ANSI_ESCAPE_RE.sub("", raw.decode("utf-8", errors="replace"))
        matches = _LOCAL_URL_PORT_RE.findall(clean)
        for m in reversed(matches):
            port = int(m)
            if is_preview_port_allowed(port):
                return port
    except Exception:
        return None
    return None


class PreviewServerError(RuntimeError):
    """Raised when a preview server configuration or lifecycle operation fails."""


class PreviewSpecChangedError(PreviewServerError):
    """Raised when workspace files or cwd realpath changed after approval (fail-closed TOCTOU guard)."""


OPAQUE_LAUNCH_WARNING = (
    "Este comando executa scripts do repositório que o Orin não conseguiu exibir por inteiro. "
    "Só confirme se você confia neste repositório."
)
_MAX_LAUNCH_URL_CHARS = 2048
_JS_PACKAGE_MANAGERS = frozenset({"npm", "pnpm", "yarn", "bun"})
_OPAQUE_SCRIPT_RUNNERS = frozenset(
    {
        "npx",
        "pnpx",
        "bunx",
        "corepack",
        "make",
        "just",
        "task",
        "nx",
        "turbo",
        "lerna",
        "rush",
        "gulp",
        "grunt",
        "ni",
        "nr",
        "composer",
    }
)


_PACKAGE_MANAGER_CONFIG_FILES: tuple[str, ...] = (
    ".npmrc",
    ".yarnrc",
    ".yarnrc.yml",
    ".pnpmrc",
    ".pnpmfile.cjs",
    "pnpm-workspace.yaml",
    "bunfig.toml",
)
_LOOPBACK_IPV4_NET = ipaddress.IPv4Network("127.0.0.0/8")
_LOOPBACK_IPV6_ADDR = ipaddress.IPv6Address("::1")
_AUTHORITY_SPLIT_RE = re.compile(r"[/?#]")


def _is_loopback_host(host: str) -> bool:
    if not host:
        return False
    if host == "localhost":
        return True
    if host == "::1":
        return True
    try:
        ipv4 = ipaddress.IPv4Address(host)
    except ValueError:
        return False
    return str(ipv4) == host and ipv4 in _LOOPBACK_IPV4_NET


def _validate_loopback_url(url: str | None) -> str | None:
    """Validate that an explicit launch.json url is unambiguously http(s) pointing strictly to loopback.

    Rejects backslashes, spaces, control characters, userinfo (`@`), and `%` in the host before
    parsing, requires scheme http/https, hostname strictly `localhost`, `127.0.0.0/8`, or `::1`,
    and verifies that the canonically reconstructed URL equals the input byte-for-byte.
    """
    if url is None:
        return None
    raw = str(url)
    if raw == "":
        return None
    if not raw.strip():
        return None
    if len(raw) > _MAX_LAUNCH_URL_CHARS:
        raise PreviewServerError("launch url is too long")
    if "\\" in raw:
        raise PreviewServerError("launch url must not contain backslashes")
    if any(ord(ch) <= 0x1F or ord(ch) == 0x7F for ch in raw):
        raise PreviewServerError("launch url contains control characters")
    if any(ch.isspace() for ch in raw):
        raise PreviewServerError("launch url must not contain whitespace")
    if "://" not in raw:
        raise PreviewServerError("launch url must use http:// or https://")
    _scheme_raw, rest = raw.split("://", 1)
    authority_raw = _AUTHORITY_SPLIT_RE.split(rest, maxsplit=1)[0]
    if not authority_raw:
        raise PreviewServerError("launch url is missing host")
    if "@" in authority_raw:
        raise PreviewServerError("launch url must not contain userinfo (@)")
    if "%" in authority_raw:
        raise PreviewServerError("launch url host must not contain percent-encoding (%)")
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError as error:
        raise PreviewServerError(f"invalid launch url: {error}") from error
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise PreviewServerError("launch url must use http:// or https://")
    if parts.username is not None or parts.password is not None:
        raise PreviewServerError("launch url must not contain credentials")
    if port is not None and not (1 <= port <= 65535):
        raise PreviewServerError("launch url port is out of range")
    host = parts.hostname or ""
    if not _is_loopback_host(host):
        raise PreviewServerError(
            f"launch url host '{host or '?'}' is not allowed: only loopback addresses (localhost, 127.0.0.0/8, ::1) are accepted"
        )
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    reconstructed = urlunsplit((scheme, netloc, parts.path, parts.query, parts.fragment))
    if reconstructed != raw:
        raise PreviewServerError("launch url is ambiguous or non-canonical")
    return raw


_SIMPLE_ARGV_TOKEN_RE = re.compile(r"^[A-Za-z0-9_./:\\@=+-]+$")


def _format_argv_part(part: str) -> str:
    if part == "":
        return '""'
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in part):
        return json.dumps(part, ensure_ascii=False)
    if _SIMPLE_ARGV_TOKEN_RE.match(part):
        return part
    return shlex.quote(part)


def format_argv_display(argv: Sequence[str]) -> str:
    """Format argv for human review without dropping empty args or hiding control characters."""
    return " ".join(_format_argv_part(str(part)) for part in argv)


def _resolve_executable_no_cwd_hijack(executable: str, *, cwd: Path | None = None) -> str:
    """Resolve an executable using PATH (never current working directory on Windows)."""
    raw = str(executable or "").strip()
    if not raw:
        return raw
    if os.sep in raw or (os.altsep and os.altsep in raw) or Path(raw).is_absolute():
        path_obj = Path(raw)
        if path_obj.is_absolute():
            return str(path_obj)
        if cwd is not None:
            return str((cwd / path_obj).resolve())
        return raw
    if os.name == "nt":
        path_env = os.environ.get("PATH", "")
        pathext_raw = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD")
        pathext = [ext.strip() for ext in pathext_raw.split(";") if ext.strip()]
        has_ext = bool(Path(raw).suffix)
        for entry in path_env.split(os.pathsep):
            cleaned = entry.strip().strip('"')
            if not cleaned or cleaned in {".", os.curdir}:
                continue
            directory = Path(cleaned)
            candidates: list[Path] = []
            if has_ext:
                candidates.append(directory / raw)
            for ext in pathext:
                if not ext.startswith("."):
                    ext = f".{ext}"
                if not raw.lower().endswith(ext.lower()):
                    candidates.append(directory / f"{raw}{ext}")
            if not has_ext:
                candidates.append(directory / raw)
            for candidate in candidates:
                try:
                    if candidate.is_file():
                        return str(candidate)
                except OSError:
                    continue
        return raw
    return shutil.which(raw) or raw


def _find_nearest_package_json(cwd: Path, workspace_root: Path) -> tuple[str | None, str | None, bytes | None]:
    """Walk up from ``cwd`` to ``workspace_root`` (inclusive) and return ``(realpath, sha256, raw_bytes)``."""
    ws_real = workspace_root.resolve()
    cur = cwd.resolve()
    try:
        cur.relative_to(ws_real)
    except ValueError as error:
        raise PreviewServerError("configuration cwd must stay inside the workspace") from error

    ws_norm = os.path.normcase(str(ws_real))
    while True:
        candidate = cur / "package.json"
        if candidate.exists() or candidate.is_symlink():
            try:
                real_pkg = candidate.resolve(strict=True)
            except OSError as error:
                raise PreviewSpecChangedError("package.json could not be resolved") from error
            try:
                real_pkg.relative_to(ws_real)
            except ValueError as error:
                raise PreviewServerError("package.json symlink must stay inside the workspace") from error
            if not real_pkg.is_file():
                raise PreviewServerError("package.json is not a regular file")
            try:
                raw_bytes = real_pkg.read_bytes()
            except OSError as error:
                raise PreviewSpecChangedError(f"failed to read package.json: {error}") from error
            return str(real_pkg), hashlib.sha256(raw_bytes).hexdigest(), raw_bytes
        if os.path.normcase(str(cur)) == ws_norm or cur.parent == cur:
            break
        cur = cur.parent
    return None, None, None


def _resolve_launch_file_bytes(workspace_root: Path, source: str) -> tuple[str | None, str | None]:
    """Return ``(realpath, sha256)`` of the raw bytes of the launch.json file used, if present."""
    if source not in _LAUNCH_CONFIG_PATHS:
        return None, None
    ws_real = workspace_root.resolve()
    candidate = ws_real / source
    if not candidate.exists() and not candidate.is_symlink():
        return None, None
    try:
        real_path = candidate.resolve(strict=True)
    except OSError as error:
        raise PreviewSpecChangedError(f"{source} could not be resolved") from error
    try:
        real_path.relative_to(ws_real)
    except ValueError as error:
        raise PreviewServerError(f"{source} symlink must stay inside the workspace") from error
    if not real_path.is_file():
        raise PreviewServerError(f"{source} is not a regular file")
    try:
        raw_bytes = real_path.read_bytes()
    except OSError as error:
        raise PreviewSpecChangedError(f"failed to read {source}: {error}") from error
    return str(real_path), hashlib.sha256(raw_bytes).hexdigest()


def _collect_package_manager_configs(
    cwd: Path,
    workspace_root: Path,
) -> tuple[tuple[tuple[str, str | None, str | None], ...], tuple[tuple[str, bytes], ...]]:
    """Collect raw-byte hashes (and explicit absences) of all package manager config files from cwd up to workspace_root."""
    ws_real = workspace_root.resolve()
    cur = cwd.resolve()
    try:
        cur.relative_to(ws_real)
    except ValueError as error:
        raise PreviewServerError("configuration cwd must stay inside the workspace") from error

    ws_norm = os.path.normcase(str(ws_real))
    entries: list[tuple[str, str | None, str | None]] = []
    present_bytes: list[tuple[str, bytes]] = []
    while True:
        for filename in _PACKAGE_MANAGER_CONFIG_FILES:
            candidate = cur / filename
            norm_candidate = os.path.normcase(str(candidate)) if os.name == "nt" else str(candidate)
            if candidate.exists() or candidate.is_symlink():
                try:
                    real_cfg = candidate.resolve(strict=True)
                except OSError as error:
                    raise PreviewSpecChangedError(f"{filename} could not be resolved") from error
                try:
                    real_cfg.relative_to(ws_real)
                except ValueError as error:
                    raise PreviewServerError(f"{filename} symlink must stay inside the workspace") from error
                if not real_cfg.is_file():
                    raise PreviewServerError(f"{filename} is not a regular file")
                try:
                    raw_bytes = real_cfg.read_bytes()
                except OSError as error:
                    raise PreviewSpecChangedError(f"failed to read {filename}: {error}") from error
                norm_real = os.path.normcase(str(real_cfg)) if os.name == "nt" else str(real_cfg)
                sha = hashlib.sha256(raw_bytes).hexdigest()
                entries.append((norm_candidate, norm_real, sha))
                present_bytes.append((filename, raw_bytes))
            else:
                entries.append((norm_candidate, None, None))
        if os.path.normcase(str(cur)) == ws_norm or cur.parent == cur:
            break
        cur = cur.parent
    return tuple(entries), tuple(present_bytes)


def _has_nonempty_package_manager_config(pkg_config_bytes: Sequence[tuple[str, bytes]]) -> bool:
    """Return True if any package manager config file in cwd..workspace_root exists with non-empty content."""
    return any(bool(raw.strip()) for _, raw in pkg_config_bytes)


def _env_marks_opaque(env: Sequence[tuple[str, str]]) -> bool:
    """Return True if launch.json declares any extra environment variable (no key enumeration heuristics)."""
    return bool(env)


def _normalize_launch_env(entries: Sequence[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
    """Normalize launch env entries; on Windows deduplicate case-insensitively to match child process execution 1:1."""
    if os.name == "nt":
        dedup: dict[str, tuple[str, str]] = {}
        for raw_k, raw_v in entries:
            k = str(raw_k)
            v = str(raw_v)
            norm = k.upper()
            existing = dedup.get(norm)
            orig_k = existing[0] if existing is not None else k
            dedup[norm] = (orig_k, v)
        items = list(dedup.values())
    else:
        items = [(str(k), str(v)) for k, v in entries]
    return tuple(sorted(items, key=lambda kv: (kv[0].upper(), kv[0])))


def _inspect_package_scripts(
    argv: Sequence[str],
    pkg_bytes: bytes | None,
    *,
    pkg_config_bytes: Sequence[tuple[str, bytes]] = (),
    env: Sequence[tuple[str, str]] = (),
) -> tuple[tuple[tuple[str, str], ...], str | None, bool]:
    """Honestly extract target + pre/post scripts for canonical JS manager invocations, or mark opaque.

    Never parses package manager config contents, CLI flags, or dangerous env key lists: any non-empty
    package manager config file on cwd..workspace_root, any extra env declared in launch.json, or any
    invocation that cannot be resolved to a script with certainty is marked ``opaque=True``.
    """
    has_config_or_env_opaque = _has_nonempty_package_manager_config(pkg_config_bytes) or _env_marks_opaque(env)
    if not argv:
        return (), None, has_config_or_env_opaque
    base = Path(str(argv[0])).name.lower()
    for suffix in (".exe", ".cmd", ".bat", ".ps1", ".sh"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    args = tuple(str(a) for a in argv[1:])

    if base in _JS_PACKAGE_MANAGERS:
        head = args[: args.index("--")] if "--" in args else args
        # Any flag before `--` makes resolution ambiguous -> opaque, do not interpret flags.
        if any(tok.startswith("-") for tok in head):
            return (), None, True
        script_name: str | None = None
        if len(head) == 2 and head[0] == "run" and head[1].strip():
            script_name = head[1].strip()
        elif len(head) == 1 and head[0] in {"start", "test"}:
            script_name = head[0]
        else:
            # Aliases (`rum`, `run-script`), shorthand (`pnpm dev`, `bun dev`, `yarn dev`), `exec`, etc.
            return (), None, True

        if pkg_bytes is None:
            return (), None, True
        try:
            pkg = json.loads(pkg_bytes.decode("utf-8", errors="replace"))
        except Exception:
            return (), None, True
        if not isinstance(pkg, Mapping):
            return (), None, True
        scripts = pkg.get("scripts")
        if not isinstance(scripts, Mapping):
            return (), None, True
        target_cmd = scripts.get(script_name)
        if not isinstance(target_cmd, str) or not target_cmd.strip():
            return (), None, True

        collected: list[tuple[str, str]] = []
        pre_name = f"pre{script_name}"
        pre_cmd = scripts.get(pre_name)
        if isinstance(pre_cmd, str) and pre_cmd.strip():
            collected.append((pre_name, pre_cmd))
        collected.append((script_name, target_cmd))
        post_name = f"post{script_name}"
        post_cmd = scripts.get(post_name)
        if isinstance(post_cmd, str) and post_cmd.strip():
            collected.append((post_name, post_cmd))

        scripts_tuple = tuple(collected)
        script_body = target_cmd if len(collected) == 1 else "\n".join(f"{k}: {v}" for k, v in collected)
        return scripts_tuple, script_body, has_config_or_env_opaque

    if base in _OPAQUE_SCRIPT_RUNNERS or (base == "deno" and len(args) >= 1 and args[0] == "task"):
        return (), None, True

    return (), None, has_config_or_env_opaque


@dataclass(frozen=True, slots=True)
class LaunchConfiguration:
    """One named preview server configuration from `.orin/launch.json` or `.claude/launch.json`."""

    name: str
    runtimeExecutable: str
    runtimeArgs: tuple[str, ...] = ()
    port: int = 3000
    cwd: str | None = None
    env: Mapping[str, str] = field(default_factory=dict)
    autoPort: bool = False
    url: str | None = None
    source: str = ".orin/launch.json"
    script_body: str | None = None

    @property
    def runtime_executable(self) -> str:
        return self.runtimeExecutable

    @property
    def runtime_args(self) -> tuple[str, ...]:
        return self.runtimeArgs

    def target_url(self) -> str:
        if self.url and self.url.strip():
            return self.url.strip()
        return f"http://127.0.0.1:{self.port}"

    def command_list(self) -> list[str]:
        executable = _resolve_executable_no_cwd_hijack(self.runtimeExecutable)
        return [executable, *self.runtimeArgs]

    def command_string(self) -> str:
        return format_argv_display([self.runtimeExecutable, *self.runtimeArgs])

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "runtimeExecutable": self.runtimeExecutable,
            "runtimeArgs": list(self.runtimeArgs),
            "port": self.port,
            "cwd": self.cwd,
            "env": dict(self.env),
            "autoPort": self.autoPort,
            "url": self.target_url(),
            "source": self.source,
            **({"script_body": self.script_body} if self.script_body is not None else {}),
        }


@dataclass(frozen=True, slots=True)
class ResolvedLaunchSpec:
    """Immutable, fully-resolved launch specification bound to a canonical SHA-256 fingerprint."""

    name: str
    argv: tuple[str, ...]
    cwd: str
    env: tuple[tuple[str, str], ...] = ()
    source: str = ".orin/launch.json"
    source_kind: str = "launch.json"
    script_body: str | None = None
    scripts: tuple[tuple[str, str], ...] = ()
    opaque: bool = False
    port: int = 3000
    auto_port: bool = False
    url: str | None = None
    configured_cwd: str | None = None
    launch_file_path: str | None = None
    launch_file_sha256: str | None = None
    package_json_path: str | None = None
    package_json_sha256: str | None = None
    pkg_manager_configs: tuple[tuple[str, str | None, str | None], ...] = ()
    fingerprint: str = ""

    def __post_init__(self) -> None:
        normalized_argv = tuple(str(part) for part in self.argv)
        normalized_env = _normalize_launch_env(self.env)
        normalized_scripts = tuple((str(k), str(v)) for k, v in self.scripts)
        normalized_pm_configs = tuple(
            (str(p), (str(r) if r is not None else None), (str(s) if s is not None else None))
            for p, r, s in self.pkg_manager_configs
        )
        validated_url = _validate_loopback_url(self.url)
        object.__setattr__(self, "argv", normalized_argv)
        object.__setattr__(self, "env", normalized_env)
        object.__setattr__(self, "scripts", normalized_scripts)
        object.__setattr__(self, "pkg_manager_configs", normalized_pm_configs)
        object.__setattr__(self, "url", validated_url)
        if not self.fingerprint:
            object.__setattr__(self, "fingerprint", self.compute_fingerprint())

    def compute_fingerprint(self) -> str:
        norm_cwd = os.path.normcase(self.cwd) if os.name == "nt" else self.cwd
        norm_launch = (
            os.path.normcase(self.launch_file_path)
            if (os.name == "nt" and self.launch_file_path)
            else self.launch_file_path
        )
        norm_pkg = (
            os.path.normcase(self.package_json_path)
            if (os.name == "nt" and self.package_json_path)
            else self.package_json_path
        )
        canonical = {
            "name": self.name,
            "argv": list(self.argv),
            "cwd": norm_cwd,
            "env": [[k, v] for k, v in self.env],
            "source": self.source,
            "source_kind": self.source_kind,
            "port": self.port,
            "auto_port": self.auto_port,
            "url": self.target_url(),
            "raw_url": self.url,
            "script_body": self.script_body,
            "scripts": [[k, v] for k, v in self.scripts],
            "opaque": self.opaque,
            "launch_file_path": norm_launch,
            "launch_file_sha256": self.launch_file_sha256,
            "package_json_path": norm_pkg,
            "package_json_sha256": self.package_json_sha256,
            "pkg_manager_configs": [[p, r, s] for p, r, s in self.pkg_manager_configs],
        }
        encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def target_url(self) -> str:
        if self.url and self.url.strip():
            return self.url.strip()
        return f"http://127.0.0.1:{self.port}"

    def command_string(self) -> str:
        return format_argv_display(self.argv)

    def masked_env(self) -> dict[str, str]:
        from agentos.agentic.tools.shell.env import is_secret_env_name
        from agentos.redaction import redact_text

        return {
            k: ("***" if is_secret_env_name(k) else redact_text(v, keep_ids=True))
            for k, v in self.env
        }

    def confirmation_details(self, workspace_root: Path | str, *, detail: str | None = None) -> dict[str, Any]:
        from agentos.redaction import redact_text

        return {
            "detail": detail
            or "Esta pasta ainda não é confiável. Confirme os detalhes exatos antes de iniciar o servidor de preview.",
            "workspace_root": str(workspace_root),
            "server_name": redact_text(self.name, keep_ids=True),
            "command": redact_text(self.command_string(), keep_ids=True),
            "argv": [redact_text(part, keep_ids=True) for part in self.argv],
            "cwd": redact_text(self.cwd, keep_ids=True),
            "env": self.masked_env(),
            "source": redact_text(self.source, keep_ids=True),
            "source_kind": self.source_kind,
            "url": redact_text(self.target_url(), keep_ids=True),
            "script_body": redact_text(self.script_body, keep_ids=True) if isinstance(self.script_body, str) else None,
            "scripts": {k: redact_text(v, keep_ids=True) for k, v in self.scripts},
            "opaque": self.opaque,
            "opaque_warning": OPAQUE_LAUNCH_WARNING if self.opaque else None,
            "fingerprint": self.fingerprint,
        }


def is_port_open(port: int, *, host: str = "127.0.0.1", timeout: float = 0.25) -> bool:
    """Return True if a TCP server is accepting connections on ``host:port``."""
    if not isinstance(port, int) or port <= 0 or port > 65535:
        return False
    hosts = (host, "localhost") if host == "127.0.0.1" else (host,)
    for candidate_host in hosts:
        try:
            with socket.create_connection((candidate_host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


class PreviewServerManager:
    """Loads launch configurations and manages local dev server lifecycles for a workspace."""

    def __init__(
        self,
        workspace: Any,
        *,
        browser: Any | None = None,
        sandbox_runner: Any | None = None,
        user_id: str | None = None,
        conversation_id: str | None = None,
    ) -> None:
        if isinstance(workspace, (Path, str)):
            root = workspace
        else:
            root = getattr(workspace, "root", workspace)
        self.workspace_root = Path(root).resolve()
        self.browser = browser
        self.sandbox_runner = sandbox_runner
        self.user_id = str(user_id).strip() if user_id else (
            str(getattr(sandbox_runner, "user_id", "")).strip() or None
            if sandbox_runner is not None
            else None
        )
        self.conversation_id = str(conversation_id).strip() if conversation_id else None

    @classmethod
    def register_active_target(
        cls,
        conversation_id: str,
        *,
        user_id: str,
        url: str,
        name: str = "default",
        workspace_root: Path | None = None,
        sandboxed: bool = False,
        uds_path: str | Path | None = None,
    ) -> dict[str, Any]:
        """Register an active loopback preview target strictly bound to ``conversation_id`` and ``user_id``."""
        validated = _validate_loopback_url(url)
        if not validated:
            raise PreviewServerError("preview target url is required")
        parts = urlsplit(validated)
        if parts.port is None:
            raise PreviewServerError("preview target url must include an explicit loopback port")
        port_int = int(parts.port)
        if not is_preview_port_allowed(port_int):
            raise PreviewServerError(f"preview target port {port_int} is forbidden")
        owner_id = str(user_id).strip()
        validated_uds_str: str | None = None
        if uds_path is not None:
            try:
                validated_uds_str = str(validate_preview_uds_path(uds_path, user_id=owner_id))
            except PermissionError as exc:
                raise PreviewServerError(str(exc)) from exc
        target = ActivePreviewTarget(
            conversation_id=str(conversation_id).strip(),
            user_id=owner_id,
            name=str(name or "default").strip() or "default",
            url=validated,
            host=parts.hostname or "127.0.0.1",
            port=port_int,
            workspace_root=str(workspace_root) if workspace_root is not None else None,
            sandboxed=bool(sandboxed),
            uds_path=validated_uds_str,
        )
        entry = target.to_dict()
        with _LIVE_PROCESSES_LOCK:
            _ACTIVE_PREVIEW_TARGETS[target.conversation_id] = entry
        return dict(entry)

    @classmethod
    def clear_active_target(cls, conversation_id: str) -> None:
        conv_key = str(conversation_id or "").strip()
        if not conv_key:
            return
        with _LIVE_PROCESSES_LOCK:
            _ACTIVE_PREVIEW_TARGETS.pop(conv_key, None)

    def resolve_active_target(
        self,
        conversation_id: str,
        *,
        user_id: str,
        allow_workspace_manifest_fallback: bool = True,
    ) -> dict[str, Any] | None:
        """Return the active authorized loopback preview target for ``(conversation_id, user_id)`` or None."""
        conv_key = str(conversation_id or "").strip()
        owner_id = str(user_id or "").strip()
        if not conv_key or not owner_id:
            return None
        with _LIVE_PROCESSES_LOCK:
            entry = _ACTIVE_PREVIEW_TARGETS.get(conv_key)
            entry_copy = dict(entry) if entry is not None else None
        if entry_copy is not None:
            if entry_copy.get("user_id") != owner_id:
                return None
            try:
                validated = _validate_loopback_url(str(entry_copy.get("url") or ""))
            except PreviewServerError:
                return None
            if not validated:
                return None
            parts = urlsplit(validated)
            if parts.port is None or not is_preview_port_allowed(int(parts.port)):
                return None
            uds_val = entry_copy.get("uds_path")
            if uds_val is not None:
                try:
                    validate_preview_uds_path(uds_val, user_id=owner_id)
                except PermissionError:
                    return None
            return {**entry_copy, "url": validated, "port": int(parts.port), "uds_path": uds_val}

        if not allow_workspace_manifest_fallback:
            return None
        if self.user_id is not None and self.user_id != owner_id:
            return None
        manifest = self._load_manifest()
        for record in manifest.values():
            if not isinstance(record, Mapping):
                continue
            rec_owner = record.get("user_id")
            if rec_owner and str(rec_owner) != owner_id:
                continue
            rec_conv = record.get("conversation_id")
            if rec_conv and str(rec_conv) != conv_key:
                continue
            if str(record.get("status") or "") not in {"running", "ready"}:
                continue
            raw_url = str(record.get("url") or "").strip()
            if not raw_url and isinstance(record.get("port"), int):
                raw_url = f"http://127.0.0.1:{record['port']}"
            try:
                validated = _validate_loopback_url(raw_url)
            except PreviewServerError:
                continue
            if not validated:
                continue
            parts = urlsplit(validated)
            if parts.port is None or not is_preview_port_allowed(int(parts.port)):
                continue
            uds_val = record.get("uds_path")
            if uds_val is not None:
                try:
                    uds_val = str(validate_preview_uds_path(str(uds_val), user_id=owner_id))
                except PermissionError:
                    continue
            return ActivePreviewTarget(
                conversation_id=conv_key,
                user_id=owner_id,
                name=str(record.get("name") or "default"),
                url=validated,
                host=parts.hostname or "127.0.0.1",
                port=int(parts.port),
                workspace_root=str(self.workspace_root),
                sandboxed=bool(record.get("sandboxed", self.sandbox_runner is not None)),
                uds_path=uds_val,
            ).to_dict()
        return None

    def load_configurations(self) -> list[LaunchConfiguration]:
        """Load launch configurations from `.orin/launch.json`, `.claude/launch.json`, or infer from manifests."""
        for rel_path in _LAUNCH_CONFIG_PATHS:
            config_file = self.workspace_root / rel_path
            if not config_file.is_file():
                continue
            parsed = self._parse_launch_file(config_file, source=rel_path)
            if parsed:
                return parsed
        return self.infer_configurations()

    def _parse_launch_file(self, path: Path, *, source: str) -> list[LaunchConfiguration]:
        try:
            raw = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except Exception as error:
            raise PreviewServerError(f"invalid JSON in {source}: {error}") from error
        if not isinstance(raw, Mapping):
            raise PreviewServerError(f"{source} must contain a JSON object")
        raw_configs = raw.get("configurations")
        if not isinstance(raw_configs, list):
            return []
        configs: list[LaunchConfiguration] = []
        for idx, item in enumerate(raw_configs):
            if not isinstance(item, Mapping):
                continue
            name = str(item.get("name") or f"server-{idx + 1}").strip()
            executable = str(item.get("runtimeExecutable") or item.get("command") or "").strip()
            if not executable:
                continue
            raw_args = item.get("runtimeArgs") if "runtimeArgs" in item else item.get("args", [])
            if isinstance(raw_args, str):
                args = tuple(shlex.split(raw_args))
            elif isinstance(raw_args, list):
                args = tuple(str(arg) for arg in raw_args)
            else:
                args = ()
            try:
                port = int(item.get("port") or 3000)
            except (TypeError, ValueError):
                port = 3000
            cwd = str(item["cwd"]).strip() if isinstance(item.get("cwd"), str) and item.get("cwd") else None
            raw_env = item.get("env")
            env = (
                {str(k): str(v) for k, v in raw_env.items() if isinstance(k, str)}
                if isinstance(raw_env, Mapping)
                else {}
            )
            url = str(item["url"]).strip() if isinstance(item.get("url"), str) and item.get("url") else None
            configs.append(
                LaunchConfiguration(
                    name=name,
                    runtimeExecutable=executable,
                    runtimeArgs=args,
                    port=port,
                    cwd=cwd,
                    env=env,
                    autoPort=bool(item.get("autoPort", False)),
                    url=url,
                    source=source,
                )
            )
        return configs

    def infer_configurations(self) -> list[LaunchConfiguration]:
        """Auto-detect preview server configuration from `package.json` or `pyproject.toml`."""
        pkg_file = self.workspace_root / "package.json"
        if pkg_file.is_file():
            try:
                pkg = json.loads(pkg_file.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                pkg = None
            if isinstance(pkg, Mapping):
                scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), Mapping) else {}
                deps: dict[str, Any] = {}
                if isinstance(pkg.get("dependencies"), Mapping):
                    deps.update(pkg["dependencies"])
                if isinstance(pkg.get("devDependencies"), Mapping):
                    deps.update(pkg["devDependencies"])
                inferred: list[LaunchConfiguration] = []
                for script_name in ("dev", "start", "preview", "serve"):
                    script_cmd = scripts.get(script_name)
                    if not isinstance(script_cmd, str) or not script_cmd.strip():
                        continue
                    port = self._infer_port_from_package(script_name, script_cmd, deps)
                    inferred.append(
                        LaunchConfiguration(
                            name=script_name,
                            runtimeExecutable="npm",
                            runtimeArgs=("run", script_name),
                            port=port,
                            source="package.json",
                            script_body=script_cmd,
                        )
                    )
                if inferred:
                    return inferred

        pyproject_file = self.workspace_root / "pyproject.toml"
        if pyproject_file.is_file():
            try:
                text = pyproject_file.read_text(encoding="utf-8", errors="replace").lower()
            except OSError:
                text = ""
            if "fastapi" in text or "uvicorn" in text:
                return [
                    LaunchConfiguration(
                        name="api",
                        runtimeExecutable="python",
                        runtimeArgs=("-m", "uvicorn", "main:app", "--port", "8000"),
                        port=8000,
                        source="pyproject.toml",
                    )
                ]
        return []

    @staticmethod
    def _infer_port_from_package(script_name: str, script_cmd: str, deps: Mapping[str, Any]) -> int:
        match = _PORT_REGEX.search(script_cmd)
        if match:
            try:
                return int(match.group(1))
            except ValueError:
                pass
        lowered = script_cmd.lower()
        if "vite" in lowered or "vite" in deps:
            return 4173 if script_name == "preview" else 5173
        if "astro" in lowered or "astro" in deps:
            return 4321
        if "ng serve" in lowered or "@angular/core" in deps:
            return 4200
        return 3000

    def resolve_configuration(self, name: str | None = None) -> LaunchConfiguration:
        """Return the requested configuration by name, or the default (first) configuration."""
        configs = self.load_configurations()
        if not configs:
            raise PreviewServerError(
                "no launch configuration found in .orin/launch.json, .claude/launch.json, or package.json"
            )
        target = (name or "").strip()
        if not target:
            return configs[0]
        for config in configs:
            if config.name == target:
                return config
        for config in configs:
            if config.name.lower() == target.lower():
                return config
        available = ", ".join(cfg.name for cfg in configs)
        raise PreviewServerError(f"launch configuration '{target}' not found (available: {available})")

    def _resolve_cwd_for_config(self, raw_cwd: str | None) -> tuple[Path, str | None]:
        ws_real = self.workspace_root.resolve()
        if raw_cwd:
            raw_candidate = ws_real / raw_cwd
            candidate_cwd = raw_candidate.resolve()
            try:
                candidate_cwd.relative_to(ws_real)
            except ValueError as error:
                raise PreviewServerError("configuration cwd must stay inside the workspace") from error
            if candidate_cwd.is_dir():
                return candidate_cwd, str(raw_candidate)
        return ws_real, None

    def spec_from_configuration(self, config: LaunchConfiguration) -> ResolvedLaunchSpec:
        """Build an immutable ``ResolvedLaunchSpec`` (with canonical SHA-256 fingerprint) from a ``LaunchConfiguration``."""
        validated_url = _validate_loopback_url(config.url)
        cwd, configured_cwd = self._resolve_cwd_for_config(config.cwd)
        resolved_exe = _resolve_executable_no_cwd_hijack(config.runtimeExecutable, cwd=cwd)
        argv = (resolved_exe, *(str(arg) for arg in config.runtimeArgs))
        env_items = _normalize_launch_env(tuple((str(k), str(v)) for k, v in config.env.items()))
        source_kind = "launch.json" if config.source in _LAUNCH_CONFIG_PATHS else "inferred"
        launch_file_path, launch_file_sha256 = _resolve_launch_file_bytes(self.workspace_root, config.source)
        pkg_path, pkg_sha256, pkg_bytes = _find_nearest_package_json(cwd, self.workspace_root)
        pm_configs, pm_config_bytes = _collect_package_manager_configs(cwd, self.workspace_root)
        scripts_tuple, inspected_body, opaque = _inspect_package_scripts(
            argv,
            pkg_bytes,
            pkg_config_bytes=pm_config_bytes,
            env=env_items,
        )
        if inspected_body is not None or opaque:
            script_body = inspected_body
        else:
            script_body = config.script_body
        return ResolvedLaunchSpec(
            name=config.name,
            argv=argv,
            cwd=str(cwd),
            env=env_items,
            source=config.source,
            source_kind=source_kind,
            script_body=script_body,
            scripts=scripts_tuple,
            opaque=opaque,
            port=config.port,
            auto_port=config.autoPort,
            url=validated_url,
            configured_cwd=configured_cwd,
            launch_file_path=launch_file_path,
            launch_file_sha256=launch_file_sha256,
            package_json_path=pkg_path,
            package_json_sha256=pkg_sha256,
            pkg_manager_configs=pm_configs,
        )

    def _revalidate_spec_before_spawn(self, resolved_spec: ResolvedLaunchSpec) -> Path:
        """Fail-closed revalidation immediately before Popen: realpath(cwd), launch.json bytes, nearest package.json bytes."""
        _validate_loopback_url(resolved_spec.url)
        ws_real = self.workspace_root.resolve()
        cwd_expected = Path(resolved_spec.cwd)
        try:
            cwd_real = cwd_expected.resolve(strict=True)
        except OSError as error:
            raise PreviewSpecChangedError(
                "configuration cwd no longer exists or cannot be resolved; re-confirm before starting the preview server"
            ) from error
        try:
            cwd_real.relative_to(ws_real)
        except ValueError as error:
            raise PreviewServerError("configuration cwd must stay inside the workspace") from error
        if not cwd_real.is_dir():
            raise PreviewSpecChangedError("configuration cwd is not a directory")
        expected_cwd_norm = os.path.normcase(str(cwd_expected)) if os.name == "nt" else str(cwd_expected)
        actual_cwd_norm = os.path.normcase(str(cwd_real)) if os.name == "nt" else str(cwd_real)
        if actual_cwd_norm != expected_cwd_norm:
            raise PreviewSpecChangedError(
                "configuration cwd realpath changed after approval; re-confirm before starting the preview server"
            )
        if resolved_spec.configured_cwd:
            try:
                cfg_real = Path(resolved_spec.configured_cwd).resolve(strict=True)
            except OSError as error:
                raise PreviewSpecChangedError(
                    "configuration cwd path changed after approval; re-confirm before starting the preview server"
                ) from error
            try:
                cfg_real.relative_to(ws_real)
            except ValueError as error:
                raise PreviewServerError("configuration cwd must stay inside the workspace") from error
            cfg_norm = os.path.normcase(str(cfg_real)) if os.name == "nt" else str(cfg_real)
            if cfg_norm != actual_cwd_norm:
                raise PreviewSpecChangedError(
                    "configuration cwd target changed after approval; re-confirm before starting the preview server"
                )

        if resolved_spec.launch_file_path is not None or resolved_spec.launch_file_sha256 is not None:
            cur_launch_path, cur_launch_sha = _resolve_launch_file_bytes(ws_real, resolved_spec.source)
            expected_launch_norm = (
                os.path.normcase(resolved_spec.launch_file_path)
                if (os.name == "nt" and resolved_spec.launch_file_path)
                else resolved_spec.launch_file_path
            )
            cur_launch_norm = (
                os.path.normcase(cur_launch_path)
                if (os.name == "nt" and cur_launch_path)
                else cur_launch_path
            )
            if cur_launch_norm != expected_launch_norm or cur_launch_sha != resolved_spec.launch_file_sha256:
                raise PreviewSpecChangedError(
                    "launch.json changed after approval; re-confirm before starting the preview server"
                )

        cur_pkg_path, cur_pkg_sha, _ = _find_nearest_package_json(cwd_real, ws_real)
        expected_pkg_norm = (
            os.path.normcase(resolved_spec.package_json_path)
            if (os.name == "nt" and resolved_spec.package_json_path)
            else resolved_spec.package_json_path
        )
        cur_pkg_norm = (
            os.path.normcase(cur_pkg_path)
            if (os.name == "nt" and cur_pkg_path)
            else cur_pkg_path
        )
        if cur_pkg_norm != expected_pkg_norm or cur_pkg_sha != resolved_spec.package_json_sha256:
            raise PreviewSpecChangedError(
                "package.json changed or moved after approval; re-confirm before starting the preview server"
            )

        cur_pm_configs, _ = _collect_package_manager_configs(cwd_real, ws_real)
        if cur_pm_configs != resolved_spec.pkg_manager_configs:
            raise PreviewSpecChangedError(
                "package manager configuration changed after approval; re-confirm before starting the preview server"
            )

        if resolved_spec.compute_fingerprint() != resolved_spec.fingerprint:
            raise PreviewSpecChangedError(
                "launch specification fingerprint mismatch; re-confirm before starting the preview server"
            )

        return cwd_real

    def resolve_spec(self, name: str | None = None) -> ResolvedLaunchSpec:
        """Resolve a named (or default) preview configuration into an immutable ``ResolvedLaunchSpec``."""
        config = self.resolve_configuration(name)
        return self.spec_from_configuration(config)

    def wait_for_port(
        self,
        port: int,
        *,
        host: str = "127.0.0.1",
        timeout_seconds: float = 10.0,
        proc: subprocess.Popen[bytes] | None = None,
    ) -> bool:
        """Poll ``host:port`` until it accepts connections or ``timeout_seconds`` elapses."""
        deadline = time.monotonic() + max(0.05, float(timeout_seconds))
        while time.monotonic() < deadline:
            if is_port_open(port, host=host):
                return True
            if proc is not None and proc.poll() is not None:
                return is_port_open(port, host=host)
            time.sleep(0.1)
        return is_port_open(port, host=host)

    def start_server(
        self,
        name: str | None = None,
        *,
        spec: ResolvedLaunchSpec | None = None,
        wait_timeout: float = 10.0,
        navigate_browser: bool = True,
        browser: Any | None = None,
    ) -> dict[str, Any]:
        """Start the configured preview server, wait for its port, and optionally open in AgentBrowserView.

        When ``spec`` is supplied, it is executed directly without re-reading ``launch.json`` or
        ``package.json`` configurations (preventing TOCTOU between approval and execution).
        """
        resolved_spec = spec if spec is not None else self.resolve_spec(name)
        _validate_loopback_url(resolved_spec.url)
        if not is_preview_port_allowed(int(resolved_spec.port)):
            raise PreviewServerError(f"preview server port {resolved_spec.port} is forbidden")

        key = (str(self.workspace_root), resolved_spec.name)
        safe_name = _SAFE_NAME_RE.sub("-", resolved_spec.name).strip("-") or "default"
        rel_log_path = f"{_PREVIEW_LOG_DIR}/preview-{safe_name}.log"
        abs_log_path = self.workspace_root / rel_log_path
        abs_log_path.parent.mkdir(parents=True, exist_ok=True)

        host_uds_path: Path | None = None
        host_status_path: Path | None = None
        initial_port_occupied = False if self.sandbox_runner is not None else is_port_open(resolved_spec.port)
        log_offset = 0
        proc_created: int | str | None = None
        with _LIVE_PROCESSES_LOCK:
            existing_proc = _LIVE_PROCESSES.get(key)
            if existing_proc is not None and existing_proc.poll() is None:
                proc = existing_proc
                initial_port_occupied = False
                existing_record = self._load_manifest().get(resolved_spec.name) or {}
                existing_created = existing_record.get("created")
                existing_uds = existing_record.get("uds_path")
                if isinstance(existing_uds, str) and existing_uds.strip():
                    host_uds_path = Path(existing_uds)
                    host_status_path = host_uds_path.parent / "ready.json"
                proc_created = (
                    existing_created
                    if _valid_created(existing_created)
                    else process_created(proc.pid)
                )
            else:
                from agentos.agentic.tools.shell.env import agent_process_environment, merge_env_case_aware

                base_env = agent_process_environment()
                env = merge_env_case_aware(
                    {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
                    base_env,
                    dict(resolved_spec.env),
                )
                creationflags = (
                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    if os.name == "nt"
                    else 0
                )
                # Fail-closed revalidation immediately before Popen (after is_port_open and env assembly).
                cwd = self._revalidate_spec_before_spawn(resolved_spec)
                try:
                    log_offset = abs_log_path.stat().st_size if abs_log_path.is_file() else 0
                except OSError:
                    log_offset = 0
                log_handle = abs_log_path.open("ab")
                old_group = _LIVE_PROCESS_GROUPS.pop(key, None)
                if old_group is not None:
                    try:
                        old_group.close()
                    except Exception:
                        pass
                group = ProcessGroup(allow_breakaway=False)
                try:
                    if self.sandbox_runner is not None:
                        from agentos.sandbox import SandboxSpawnSpec, resolve_sandbox_python_bin

                        effective_uid = str(
                            self.user_id
                            or getattr(self.sandbox_runner, "user_id", None)
                            or "unknown"
                        )
                        sbx_argv = tuple(str(part) for part in resolved_spec.argv)
                        writable_binds: tuple[tuple[Path, str], ...] = ()
                        sbx_layout = getattr(self.sandbox_runner, "layout", None)
                        run_dir = getattr(sbx_layout, "run", None) if sbx_layout is not None else None
                        if run_dir is not None:
                            safe_conv = _SAFE_NAME_RE.sub("-", self.conversation_id or "conv").strip("-")[:32] or "conv"
                            uds_dir = Path(run_dir) / f"preview-{safe_conv}-{safe_name}"
                            uds_dir.mkdir(parents=True, exist_ok=True)
                            if os.name != "nt":
                                try:
                                    os.chmod(uds_dir, 0o700)
                                except OSError:
                                    pass
                            host_uds_path = uds_dir / "preview.sock"
                            host_status_path = uds_dir / "ready.json"
                            for stale in (host_uds_path, host_status_path):
                                try:
                                    stale.unlink(missing_ok=True)
                                except OSError:
                                    pass
                            writable_binds = ((uds_dir, SANDBOX_PREVIEW_SOCKET_DIR),)
                            sbx_argv = (
                                resolve_sandbox_python_bin(),
                                "-c",
                                _SANDBOX_PREVIEW_BRIDGE_SCRIPT,
                                "--uds",
                                SANDBOX_PREVIEW_SOCKET,
                                "--status",
                                SANDBOX_PREVIEW_STATUS,
                                "--port",
                                str(int(resolved_spec.port)),
                                "--",
                                *sbx_argv,
                            )

                        sbx_spec = SandboxSpawnSpec(
                            user_id=effective_uid,
                            argv=sbx_argv,
                            cwd_host=cwd,
                            env={
                                "PYTHONIOENCODING": "utf-8",
                                "PYTHONUTF8": "1",
                                **{str(k): str(v) for k, v in dict(resolved_spec.env).items()},
                            },
                            writable_binds=writable_binds,
                        )
                        proc = self.sandbox_runner.spawn(
                            sbx_spec,
                            stdin=subprocess.DEVNULL,
                            stdout=log_handle,
                            stderr=subprocess.STDOUT,
                        )
                    else:
                        proc = subprocess.Popen(
                            list(resolved_spec.argv),
                            cwd=cwd,
                            env=env,
                            stdin=subprocess.DEVNULL,
                            stdout=log_handle,
                            stderr=subprocess.STDOUT,
                            start_new_session=(os.name != "nt"),
                            creationflags=creationflags,
                        )
                except OSError as error:
                    group.close()
                    log_handle.close()
                    raise PreviewServerError(
                        f"failed to start preview server '{resolved_spec.name}' ({resolved_spec.command_string()}): {error}"
                    ) from error
                finally:
                    try:
                        log_handle.close()
                    except Exception:
                        pass
                proc_created = process_created(proc.pid)
                group.adopt(proc.pid, root_handle=getattr(proc, "_handle", None))
                _LIVE_PROCESSES[key] = proc
                _LIVE_PROCESS_GROUPS[key] = group

        def _check_sandbox_uds_ready() -> tuple[bool, int | None]:
            if host_status_path is not None and host_status_path.is_file():
                try:
                    status_data = json.loads(host_status_path.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(status_data, Mapping) and status_data.get("ready"):
                        raw_p = status_data.get("port")
                        parsed_p = int(raw_p) if isinstance(raw_p, int) and is_preview_port_allowed(raw_p) else None
                        return True, parsed_p
                except Exception:
                    pass
            if host_uds_path is not None and host_uds_path.exists() and hasattr(socket, "AF_UNIX"):
                try:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                        probe.settimeout(0.25)
                        probe.connect(str(host_uds_path))
                    return True, None
                except OSError:
                    pass
            return False, None

        effective_port = resolved_spec.port
        ready = False
        deadline = time.monotonic() + max(0.05, float(wait_timeout))
        while time.monotonic() < deadline:
            detected_port = _detect_port_from_log(abs_log_path, log_offset)
            if detected_port is not None:
                effective_port = detected_port
            if host_uds_path is not None:
                uds_ready, reported_port = _check_sandbox_uds_ready()
                if reported_port is not None:
                    effective_port = reported_port
                if uds_ready:
                    ready = True
                    break
                if proc.poll() is not None:
                    break
            else:
                if effective_port != resolved_spec.port or not initial_port_occupied:
                    if is_port_open(effective_port):
                        late_detected = _detect_port_from_log(abs_log_path, log_offset)
                        if late_detected is not None:
                            effective_port = late_detected
                        ready = is_port_open(effective_port)
                        if ready:
                            break
                if proc.poll() is not None:
                    late_detected = _detect_port_from_log(abs_log_path, log_offset)
                    if late_detected is not None:
                        effective_port = late_detected
                    ready = is_port_open(effective_port)
                    break
            time.sleep(0.05)

        if not ready:
            late_detected = _detect_port_from_log(abs_log_path, log_offset)
            if late_detected is not None:
                effective_port = late_detected
            if host_uds_path is not None:
                ready, reported_port = _check_sandbox_uds_ready()
                if reported_port is not None:
                    effective_port = reported_port
            else:
                ready = is_port_open(effective_port)

        exit_code = proc.poll()
        status = "running" if exit_code is None else ("ready" if ready else "exited")
        url = (
            f"http://127.0.0.1:{effective_port}"
            if effective_port != resolved_spec.port
            else resolved_spec.target_url()
        )

        record = {
            "name": resolved_spec.name,
            "pid": proc.pid,
            "created": proc_created if _valid_created(proc_created) else process_created(proc.pid),
            "port": effective_port,
            "url": url,
            "command": resolved_spec.command_string(),
            "argv": list(resolved_spec.argv),
            "cwd": resolved_spec.cwd,
            "source": resolved_spec.source,
            "source_kind": resolved_spec.source_kind,
            "fingerprint": resolved_spec.fingerprint,
            "log_path": rel_log_path,
            "status": status,
            "ready": ready,
            "exit_code": exit_code,
            "started_at": datetime.now(UTC).isoformat(),
            **({"user_id": self.user_id} if self.user_id else {}),
            **({"conversation_id": self.conversation_id} if self.conversation_id else {}),
            "sandboxed": self.sandbox_runner is not None,
            **({"uds_path": str(host_uds_path)} if host_uds_path is not None else {}),
        }
        self._save_server_record(resolved_spec.name, record)
        if self.conversation_id and self.user_id and status in {"running", "ready"}:
            try:
                self.register_active_target(
                    self.conversation_id,
                    user_id=self.user_id,
                    url=url,
                    name=resolved_spec.name,
                    workspace_root=self.workspace_root,
                    sandboxed=self.sandbox_runner is not None,
                    uds_path=str(host_uds_path) if host_uds_path is not None else None,
                )
            except PreviewServerError:
                pass

        browser_view = browser if browser is not None else self.browser
        browser_result: dict[str, Any] | None = None
        if navigate_browser and browser_view is not None and (ready or exit_code is None):
            try:
                _validate_loopback_url(url)
                nav = browser_view.navigate(url)
                if isinstance(nav, Mapping):
                    browser_result = {
                        "url": str(nav.get("url") or url),
                        "title": str(nav.get("title") or ""),
                        "text_preview": str(nav.get("text") or "")[:500],
                    }
            except Exception as error:
                browser_result = {"url": url, "error": str(error)}

        logs_snapshot = self.read_logs(resolved_spec.name, tail_lines=30)
        return {
            **record,
            "logs_tail": logs_snapshot.get("logs", ""),
            "browser": browser_result,
        }

    start = start_server

    def stop_server(self, name: str | None = None) -> dict[str, Any]:
        """Stop a running preview server by name (or the active/default one)."""
        manifest = self._load_manifest()
        target_name = (name or "").strip()
        if not target_name:
            if manifest:
                target_name = next(iter(manifest.keys()))
            else:
                try:
                    target_name = self.resolve_configuration(None).name
                except PreviewServerError:
                    target_name = "default"

        key = (str(self.workspace_root), target_name)
        record = dict(manifest.get(target_name) or {})
        pid = record.get("pid")

        with _LIVE_PROCESSES_LOCK:
            proc = _LIVE_PROCESSES.pop(key, None)
            group = _LIVE_PROCESS_GROUPS.pop(key, None)

        stopped = False
        if group is not None:
            try:
                group.terminate_all()
            finally:
                group.close()
            stopped = True
        if proc is not None:
            pid = proc.pid
            if proc.poll() is None:
                if os.name != "nt":
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except OSError:
                        try:
                            proc.terminate()
                        except OSError:
                            pass
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except OSError:
                            try:
                                proc.kill()
                            except OSError:
                                pass
                    except OSError:
                        pass
                else:
                    try:
                        proc.terminate()
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    except OSError:
                        pass
            stopped = True
        elif isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
            created = record.get("created")
            if _valid_created(created):
                stopped = kill_verified(pid, created) or stopped
            elif (created is None or created == "") and not stopped:
                try:
                    os.kill(pid, signal.SIGTERM)
                    stopped = True
                except OSError:
                    stopped = False

        raw_uds = record.get("uds_path")
        if isinstance(raw_uds, str) and raw_uds.strip():
            uds_file = Path(raw_uds)
            for p in (uds_file, uds_file.parent / "ready.json"):
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
            try:
                uds_file.parent.rmdir()
            except OSError:
                pass

        if target_name in manifest:
            record["status"] = "stopped"
            record["stopped_at"] = datetime.now(UTC).isoformat()
            self._save_server_record(target_name, record)
        if self.conversation_id:
            self.clear_active_target(self.conversation_id)

        return {
            "name": target_name,
            "stopped": stopped,
            "pid": pid,
            "port": record.get("port"),
            "status": "stopped",
        }

    stop = stop_server

    def read_logs(self, name: str | None = None, *, tail_lines: int = 100) -> dict[str, Any]:
        """Return bounded tail lines from the preview server's log file."""
        manifest = self._load_manifest()
        target_name = (name or "").strip()
        if not target_name:
            if manifest:
                target_name = next(iter(manifest.keys()))
            else:
                try:
                    target_name = self.resolve_configuration(None).name
                except PreviewServerError:
                    target_name = "default"

        record = dict(manifest.get(target_name) or {})
        safe_name = _SAFE_NAME_RE.sub("-", target_name).strip("-") or "default"
        rel_log_path = str(record.get("log_path") or f"{_PREVIEW_LOG_DIR}/preview-{safe_name}.log")
        abs_log_path = self.workspace_root / rel_log_path

        bounded_lines = max(1, min(int(tail_lines), 500))
        if abs_log_path.is_file():
            try:
                raw_text = abs_log_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                raw_text = ""
        else:
            raw_text = ""

        lines = raw_text.splitlines()
        selected = lines[-bounded_lines:] if lines else []
        joined = "\n".join(selected)[-8_000:]

        key = (str(self.workspace_root), target_name)
        with _LIVE_PROCESSES_LOCK:
            proc = _LIVE_PROCESSES.get(key)
        status = str(record.get("status") or "unknown")
        if proc is not None:
            status = "running" if proc.poll() is None else "exited"

        return {
            "name": target_name,
            "status": status,
            "pid": record.get("pid"),
            "port": record.get("port"),
            "url": record.get("url"),
            "log_path": rel_log_path,
            "logs": joined,
            "line_count": len(selected),
        }

    def _manifest_file(self) -> Path:
        return self.workspace_root / _PREVIEW_MANIFEST_PATH

    def _load_manifest(self) -> dict[str, dict[str, Any]]:
        path = self._manifest_file()
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            return {}
        if not isinstance(data, Mapping):
            return {}
        return {
            str(k): dict(v)
            for k, v in data.items()
            if isinstance(k, str) and isinstance(v, Mapping)
        }

    def _save_server_record(self, name: str, record: Mapping[str, Any]) -> None:
        manifest = self._load_manifest()
        manifest[name] = dict(record)
        path = self._manifest_file()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        except OSError:
            return


__all__ = [
    "ActivePreviewTarget",
    "LaunchConfiguration",
    "OPAQUE_LAUNCH_WARNING",
    "PreviewServerError",
    "PreviewServerManager",
    "PreviewSpecChangedError",
    "ResolvedLaunchSpec",
    "SANDBOX_PREVIEW_SOCKET",
    "SANDBOX_PREVIEW_SOCKET_DIR",
    "SANDBOX_PREVIEW_STATUS",
    "blocked_preview_loopback_ports",
    "format_argv_display",
    "is_port_open",
    "is_preview_port_allowed",
    "validate_preview_uds_path",
]
