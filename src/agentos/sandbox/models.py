"""Data models and typed exceptions for Orin's per-profile execution sandbox (WS1.4)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class SandboxError(RuntimeError):
    """Base error raised for sandbox configuration, execution, or isolation failures."""


class SandboxUnavailableError(SandboxError):
    """Raised when the requested sandbox backend cannot run on this host."""


class SandboxVerificationError(SandboxError):
    """Raised when sandbox startup self-tests fail to prove isolation."""


class SandboxPathEscapeError(SandboxError):
    """Raised when a path or user identifier attempts to escape the profile sandbox."""


class SandboxMode(str, Enum):
    NONE = "none"
    BWRAP = "bwrap"
    PODMAN = "podman"


class NetworkBackend(str, Enum):
    PASTA = "pasta"
    SLIRP4NETNS = "slirp4netns"
    UNSHARE_PROXY = "unshare_proxy"
    DISABLED = "disabled"


@dataclass(frozen=True, slots=True)
class SandboxLimits:
    memory_max_bytes: int = 4 * 1024**3
    cpu_quota_percent: int = 200
    tasks_max: int = 256
    nofile_limit: int = 1024
    disk_quota_bytes: int = 20 * 1024**3
    timeout_seconds: float | None = None

    def __post_init__(self) -> None:
        if self.memory_max_bytes <= 0:
            raise ValueError("memory_max_bytes must be positive")
        if self.cpu_quota_percent <= 0:
            raise ValueError("cpu_quota_percent must be positive")
        if self.tasks_max <= 0:
            raise ValueError("tasks_max must be positive")
        if self.nofile_limit <= 0:
            raise ValueError("nofile_limit must be positive")
        if self.disk_quota_bytes <= 0:
            raise ValueError("disk_quota_bytes must be positive")
        if self.timeout_seconds is not None and self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive when set")


@dataclass(frozen=True, slots=True)
class SandboxProfileLayout:
    user_id: str
    root: Path
    home: Path
    workspaces: Path
    files: Path
    tmp: Path
    cli_cwd: Path
    run: Path
    mcp_sock_dir: Path


@dataclass(slots=True)
class SandboxSpawnSpec:
    user_id: str
    argv: Sequence[str]
    cwd_host: Path | None = None
    env: Mapping[str, str] = field(default_factory=dict)
    limits: SandboxLimits = field(default_factory=SandboxLimits)
    mount_mcp_socket_host: Path | None = None
    readonly_binds: tuple[tuple[Path, str], ...] = ()
    writable_binds: tuple[tuple[Path, str], ...] = ()
    allow_network: bool = True
    extra_blocked_ports: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        normalized_argv = tuple(str(part) for part in self.argv)
        if not normalized_argv:
            raise ValueError("SandboxSpawnSpec.argv must contain at least one element")
        self.argv = normalized_argv
        self.env = {str(k): str(v) for k, v in self.env.items()}
        self.readonly_binds = tuple((Path(src), str(dst)) for src, dst in self.readonly_binds)
        self.writable_binds = tuple((Path(src), str(dst)) for src, dst in self.writable_binds)
        self.extra_blocked_ports = tuple(int(p) for p in self.extra_blocked_ports)


@dataclass(slots=True)
class PreparedSandboxCommand:
    mode: SandboxMode
    network_backend: NetworkBackend
    argv: list[str]
    cwd_sandbox: str
    env: dict[str, str]
    layout: SandboxProfileLayout
    mount_mcp_socket_host: Path | None = None


@dataclass(slots=True)
class SandboxSelfTestResult:
    ok: bool
    mode: SandboxMode
    network_backend: NetworkBackend
    checks: dict[str, bool] = field(default_factory=dict)
    diagnostics: list[str] = field(default_factory=list)
    remediation: str | None = None


__all__ = [
    "NetworkBackend",
    "PreparedSandboxCommand",
    "SandboxError",
    "SandboxLimits",
    "SandboxMode",
    "SandboxPathEscapeError",
    "SandboxProfileLayout",
    "SandboxSelfTestResult",
    "SandboxSpawnSpec",
    "SandboxUnavailableError",
    "SandboxVerificationError",
]
