"""Per-profile sandbox directory layout, path containment, and sanitized environment builder (WS1.4)."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
import os
from pathlib import Path, PurePosixPath
import re
import shutil

from agentos.agentic.tools.shell.env import sanitize_untrusted_child_env
from agentos.installation.paths import OrinPaths, orin_paths

from .models import SandboxPathEscapeError, SandboxProfileLayout

SANDBOX_HOME = "/home/orin"
SANDBOX_WORKSPACES = "/workspaces"
SANDBOX_FILES = "/files"
SANDBOX_CLI_CWD = "/home/orin/.orin-cli-cwd"
SANDBOX_TMP = "/tmp"
SANDBOX_MCP_SOCKET = "/run/orin/mcp.sock"
SANDBOX_DEFAULT_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

_SAFE_USER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_SAFE_GITCONFIG_TEMPLATE = (
    "[credential]\n"
    "\thelper =\n"
    "[init]\n"
    "\tdefaultBranch = main\n"
    "[core]\n"
    "\tautocrlf = input\n"
)

# Host-specific environment variables that must never bleed into a Linux sandbox.
_STRIPPED_HOST_ENV_UPPER: frozenset[str] = frozenset(
    {
        "HOME",
        "USER",
        "LOGNAME",
        "HOSTNAME",
        "HOST",
        "PATH",
        "PWD",
        "OLDPWD",
        "TMP",
        "TEMP",
        "TMPDIR",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "XDG_RUNTIME_DIR",
        "XDG_STATE_HOME",
        "SSH_AUTH_SOCK",
        "SSH_AGENT_PID",
        "GPG_AGENT_INFO",
        "DBUS_SESSION_BUS_ADDRESS",
        "VIRTUAL_ENV",
        "CONDA_PREFIX",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "APPDATA",
        "LOCALAPPDATA",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
    }
)

_FORBIDDEN_BIND_BASENAMES: frozenset[str] = frozenset(
    {
        "orin.db",
        "orin.db-wal",
        "orin.db-shm",
        "master.key",
    }
)


def _chmod_if_posix(path: Path, mode: int) -> None:
    if os.name != "nt":
        os.chmod(path, mode)


def _validate_user_id(user_id: str) -> str:
    if not isinstance(user_id, str) or not _SAFE_USER_ID_RE.fullmatch(user_id):
        raise SandboxPathEscapeError(f"unsafe user_id for sandbox profile: {user_id!r}")
    return user_id


def provision_profile_layout(
    user_id: str,
    *,
    paths: OrinPaths | None = None,
) -> SandboxProfileLayout:
    """Create and harden `<data>/users/<user_id>/{home,workspaces,files,tmp,cli-cwd,run}`."""
    clean_user_id = _validate_user_id(user_id)
    resolved_paths = paths or orin_paths()
    root = resolved_paths.user_root(clean_user_id)
    home = root / "home"
    workspaces = root / "workspaces"
    files = root / "files"
    tmp = root / "tmp"
    cli_cwd = root / "cli-cwd"
    run = root / "run"
    mcp_sock_dir = run

    for directory in (
        root,
        home,
        home / ".config",
        home / ".local",
        home / ".local" / "share",
        home / ".cache",
        workspaces,
        files,
        tmp,
        cli_cwd,
        run,
    ):
        directory.mkdir(parents=True, exist_ok=True)
        _chmod_if_posix(directory, 0o700)

    gitconfig = home / ".gitconfig"
    if not gitconfig.exists():
        gitconfig.write_text(_SAFE_GITCONFIG_TEMPLATE, encoding="utf-8")
        _chmod_if_posix(gitconfig, 0o600)

    return SandboxProfileLayout(
        user_id=clean_user_id,
        root=root,
        home=home,
        workspaces=workspaces,
        files=files,
        tmp=tmp,
        cli_cwd=cli_cwd,
        run=run,
        mcp_sock_dir=mcp_sock_dir,
    )


def _join_sandbox_posix(base: str, rel: Path) -> str:
    parts = [part for part in rel.parts if part not in ("", ".")]
    if not parts:
        return base
    return str(PurePosixPath(base, *parts))


def host_to_sandbox_path(layout: SandboxProfileLayout, host_path: Path | str) -> str:
    """Map a host path inside the user's profile layout to its in-sandbox POSIX path.

    Raises ``SandboxPathEscapeError`` if the path (including via ``..`` or symlinks)
    resolves outside ``workspaces``, ``files``, ``cli_cwd``, or ``home``.
    """
    raw_path = Path(host_path)
    try:
        resolved = raw_path.resolve(strict=False)
    except OSError as exc:
        raise SandboxPathEscapeError(f"cannot resolve sandbox path {host_path!r}") from exc

    # Check most-specific roots first (cli_cwd before home in case of future nesting).
    mappings = (
        (layout.workspaces.resolve(strict=False), SANDBOX_WORKSPACES),
        (layout.files.resolve(strict=False), SANDBOX_FILES),
        (layout.cli_cwd.resolve(strict=False), SANDBOX_CLI_CWD),
        (layout.home.resolve(strict=False), SANDBOX_HOME),
    )
    for host_root, sandbox_root in mappings:
        if resolved.is_relative_to(host_root):
            rel = resolved.relative_to(host_root)
            return _join_sandbox_posix(sandbox_root, rel)

    raise SandboxPathEscapeError(
        f"path {host_path!r} resolves to {resolved!r}, outside sandbox profile for {layout.user_id!r}"
    )


def assert_path_within(base: Path, candidate: Path, *, label: str) -> Path:
    """Verify ``candidate`` resolves inside ``base`` without symlink or ``..`` escape."""
    resolved_base = base.resolve(strict=False)
    resolved_candidate = Path(candidate).resolve(strict=False)
    if not resolved_candidate.is_relative_to(resolved_base):
        raise SandboxPathEscapeError(
            f"{label} {candidate!r} escapes allowed sandbox directory {resolved_base!r}"
        )
    return resolved_candidate


def assert_safe_readonly_bind(layout: SandboxProfileLayout, host_path: Path) -> Path:
    """Ensure a requested read-only bind does not expose Orin secrets or another user's profile."""
    resolved = Path(host_path).resolve(strict=False)
    lower_name = resolved.name.lower()
    if lower_name in _FORBIDDEN_BIND_BASENAMES:
        raise SandboxPathEscapeError(f"forbidden sensitive file in readonly bind: {host_path!r}")

    users_parent = layout.root.resolve(strict=False).parent
    own_root = layout.root.resolve(strict=False)
    if resolved.is_relative_to(users_parent) and not resolved.is_relative_to(own_root):
        raise SandboxPathEscapeError(
            f"cross-profile readonly bind denied for user {layout.user_id!r}: {host_path!r}"
        )

    # Also block mounting the Orin data root directly (would expose orin.db and sibling users).
    data_dir = users_parent.parent
    if resolved == data_dir or resolved == users_parent:
        raise SandboxPathEscapeError(f"mounting shared Orin data directory is forbidden: {host_path!r}")
    return resolved


def build_sandbox_env(
    spec_env: Mapping[str, str] | None = None,
    *,
    host_env: Mapping[str, str] | None = None,
    extra_allow: Iterable[str] = (),
) -> dict[str, str]:
    """Construct a sanitized, deterministic POSIX environment for sandboxed child processes.

    Uses ``sanitize_untrusted_child_env`` to strip daemon/provider secrets from both
    ``host_env`` and ``spec_env``, drops host-specific filesystem/agent variables, and
    pins ``HOME``, ``XDG_*``, ``TMPDIR``, and ``PATH`` to isolated sandbox paths.
    """
    merged: dict[str, str] = {}

    if host_env:
        cleaned_host = sanitize_untrusted_child_env(host_env, extra_allow=extra_allow)
        for key, value in cleaned_host.items():
            if key.upper() in _STRIPPED_HOST_ENV_UPPER:
                continue
            merged[key] = value

    if spec_env:
        cleaned_spec = sanitize_untrusted_child_env(spec_env, extra_allow=extra_allow)
        for key, value in cleaned_spec.items():
            if key.upper() in _STRIPPED_HOST_ENV_UPPER:
                continue
            merged[key] = value

    merged["HOME"] = SANDBOX_HOME
    merged["USER"] = "orin"
    merged["LOGNAME"] = "orin"
    merged["XDG_CONFIG_HOME"] = f"{SANDBOX_HOME}/.config"
    merged["XDG_DATA_HOME"] = f"{SANDBOX_HOME}/.local/share"
    merged["XDG_CACHE_HOME"] = f"{SANDBOX_HOME}/.cache"
    merged["TMPDIR"] = SANDBOX_TMP
    merged["PATH"] = SANDBOX_DEFAULT_PATH
    merged.setdefault("LANG", "C.UTF-8")
    return merged


def resolve_sandbox_python_bin(
    *,
    existing_host_paths: Callable[[str], bool] = os.path.exists,
) -> str:
    """Resolve a system Python 3 path that is visible inside sandbox ``--ro-bind /usr /usr`` mounts.

    Never returns ``sys.executable`` (which in server deployments lives inside ``/opt/orin/.venv``
    outside the sandbox read-only system binds).
    """
    if existing_host_paths("/usr/bin/python3"):
        return "/usr/bin/python3"
    found = shutil.which("python3", path="/usr/bin:/bin")
    return found or "python3"


__all__ = [
    "SANDBOX_CLI_CWD",
    "SANDBOX_DEFAULT_PATH",
    "SANDBOX_FILES",
    "SANDBOX_HOME",
    "SANDBOX_MCP_SOCKET",
    "SANDBOX_TMP",
    "SANDBOX_WORKSPACES",
    "assert_path_within",
    "assert_safe_readonly_bind",
    "build_sandbox_env",
    "host_to_sandbox_path",
    "provision_profile_layout",
    "resolve_sandbox_python_bin",
]
