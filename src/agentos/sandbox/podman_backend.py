"""Rootless Podman per-profile sandbox backend (WS1.4)."""
from __future__ import annotations

from collections.abc import Callable, Mapping
import hashlib
from pathlib import Path
import shutil
import subprocess
import uuid

from .layout import (
    SANDBOX_CLI_CWD,
    SANDBOX_FILES,
    SANDBOX_HOME,
    SANDBOX_MCP_SOCKET,
    SANDBOX_WORKSPACES,
    assert_path_within,
    assert_safe_readonly_bind,
    build_sandbox_env,
    host_to_sandbox_path,
)
from .models import (
    NetworkBackend,
    PreparedSandboxCommand,
    SandboxMode,
    SandboxProfileLayout,
    SandboxSpawnSpec,
    SandboxUnavailableError,
)
from .network_guard import (
    ProfileEgressProxy,
    build_egress_proxy_wrapper_argv,
)

DEFAULT_PODMAN_IMAGE = "orin-sandbox:latest"
_PODMAN_EGRESS_SOCKET = "/run/orin/egress.sock"
_PODMAN_BLOCKED_METADATA_HOSTS: tuple[str, ...] = (
    "metadata:0.0.0.0",
    "metadata.google.internal:0.0.0.0",
    "instance-data:0.0.0.0",
)


def container_name_for_user(user_id: str, *, unique_suffix: str | None = None) -> str:
    digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:12]
    suffix = uuid.uuid4().hex[:8] if unique_suffix is None else unique_suffix
    return f"orin-sbx-{digest}-{suffix}" if suffix else f"orin-sbx-{digest}"


def build_podman_argv(
    layout: SandboxProfileLayout,
    spec: SandboxSpawnSpec,
    *,
    image: str = DEFAULT_PODMAN_IMAGE,
    podman_bin: str = "podman",
    network_backend: NetworkBackend | None = None,
    host_env: Mapping[str, str] | None = None,
    egress_socket_host: Path | None = None,
) -> list[str]:
    """Build a hardened rootless ``podman run`` argv restricted to a single user's layout."""
    cwd_sandbox = (
        host_to_sandbox_path(layout, spec.cwd_host)
        if spec.cwd_host is not None
        else SANDBOX_WORKSPACES
    )

    if spec.mount_mcp_socket_host is not None:
        assert_path_within(layout.run, spec.mount_mcp_socket_host, label="mount_mcp_socket_host")
    if egress_socket_host is not None:
        assert_path_within(layout.run, egress_socket_host, label="egress_socket_host")

    validated_ro: list[tuple[Path, str]] = []
    for src, dst in spec.readonly_binds:
        assert_safe_readonly_bind(layout, src)
        validated_ro.append((src, dst))

    validated_rw: list[tuple[Path, str]] = []
    for src, dst in spec.writable_binds:
        assert_path_within(layout.root, src, label="writable_bind")
        validated_rw.append((src, dst))

    sanitized_env = build_sandbox_env(spec.env, host_env=host_env)

    # Podman containers run with --cap-drop=ALL and cannot install netns unreachable routes inside the
    # container. Always isolate Podman with --network=none and route allowed egress exclusively over
    # ProfileEgressProxy (UDS mounted at /run/orin/egress.sock) + stdlib proxy wrapper so every
    # destination is enforced by is_destination_allowed() (blocking metadata, loopback, and RFC1918).
    use_egress_proxy = bool(spec.allow_network and egress_socket_host is not None)
    network_flag = "--network=none"

    cpus = max(0.1, spec.limits.cpu_quota_percent / 100.0)
    name = container_name_for_user(layout.user_id)

    cmd: list[str] = [
        podman_bin,
        "run",
        "--rm",
        "--init",
        "--name",
        name,
        network_flag,
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev",
        "--pids-limit",
        str(spec.limits.tasks_max),
        "--memory",
        str(spec.limits.memory_max_bytes),
        "--cpus",
        f"{cpus:.2f}",
        "--ulimit",
        f"nofile={spec.limits.nofile_limit}:{spec.limits.nofile_limit}",
        "-v",
        f"{layout.home}:{SANDBOX_HOME}:rw",
        "-v",
        f"{layout.workspaces}:{SANDBOX_WORKSPACES}:rw",
        "-v",
        f"{layout.files}:{SANDBOX_FILES}:rw",
        "-v",
        f"{layout.cli_cwd}:{SANDBOX_CLI_CWD}:rw",
    ]

    for host_entry in _PODMAN_BLOCKED_METADATA_HOSTS:
        cmd.extend(["--add-host", host_entry])

    if spec.mount_mcp_socket_host is not None:
        cmd.extend(["-v", f"{spec.mount_mcp_socket_host}:{SANDBOX_MCP_SOCKET}:rw"])
    if egress_socket_host is not None:
        cmd.extend(["-v", f"{egress_socket_host}:{_PODMAN_EGRESS_SOCKET}:rw"])

    for src, dst in validated_ro:
        cmd.extend(["-v", f"{src}:{dst}:ro"])
    for src, dst in validated_rw:
        cmd.extend(["-v", f"{src}:{dst}:rw"])

    cmd.extend(["-w", cwd_sandbox])
    for key, value in sorted(sanitized_env.items()):
        cmd.extend(["-e", f"{key}={value}"])

    cmd.append(image)
    if use_egress_proxy:
        cmd.extend(
            build_egress_proxy_wrapper_argv(
                spec.argv,
                uds_path=_PODMAN_EGRESS_SOCKET,
                python_bin="python3",
            )
        )
    else:
        cmd.extend(spec.argv)
    return cmd


class PodmanSandboxBackend:
    """Optional rootless Podman backend (`ORIN_SANDBOX_MODE=podman`)."""

    def __init__(
        self,
        *,
        image: str = DEFAULT_PODMAN_IMAGE,
        which: Callable[[str], str | None] = shutil.which,
    ) -> None:
        self._image = image
        self._which = which

    def podman_binary(self) -> str | None:
        return self._which("podman")

    def is_available(self) -> bool:
        return bool(self.podman_binary())

    def network_backend(self) -> NetworkBackend:
        return NetworkBackend.UNSHARE_PROXY

    def prepare(
        self,
        layout: SandboxProfileLayout,
        spec: SandboxSpawnSpec,
        *,
        egress_socket_host: Path | None = None,
    ) -> PreparedSandboxCommand:
        podman_bin = self.podman_binary() or "podman"
        net_backend = self.network_backend() if spec.allow_network else NetworkBackend.DISABLED
        cwd_sandbox = (
            host_to_sandbox_path(layout, spec.cwd_host)
            if spec.cwd_host is not None
            else SANDBOX_WORKSPACES
        )
        sanitized_env = build_sandbox_env(spec.env)
        argv = build_podman_argv(
            layout,
            spec,
            image=self._image,
            podman_bin=podman_bin,
            network_backend=net_backend,
            egress_socket_host=egress_socket_host,
        )
        return PreparedSandboxCommand(
            mode=SandboxMode.PODMAN,
            network_backend=net_backend,
            argv=argv,
            cwd_sandbox=cwd_sandbox,
            env=sanitized_env,
            layout=layout,
            mount_mcp_socket_host=spec.mount_mcp_socket_host,
        )

    def spawn(self, layout: SandboxProfileLayout, spec: SandboxSpawnSpec, **popen_kwargs) -> subprocess.Popen:
        if not self.podman_binary():
            raise SandboxUnavailableError("podman binary was not found on PATH")
        egress_proxy: ProfileEgressProxy | None = None
        egress_sock_path: Path | None = None
        if spec.allow_network:
            egress_sock_path = layout.run / f"egress-{uuid.uuid4().hex[:10]}.sock"
            egress_proxy = ProfileEgressProxy(
                socket_path=egress_sock_path,
                extra_blocked_ports=spec.extra_blocked_ports,
            )
            egress_proxy.start()
        try:
            prepared = self.prepare(layout, spec, egress_socket_host=egress_sock_path)
            popen_kwargs.pop("shell", None)
            proc = subprocess.Popen(prepared.argv, **popen_kwargs)
        except Exception:
            if egress_proxy is not None:
                egress_proxy.stop()
            raise
        if egress_proxy is not None:
            orig_wait = proc.wait

            def _wait_with_cleanup(timeout: float | None = None) -> int:
                code = orig_wait(timeout=timeout)
                egress_proxy.stop()
                return code

            proc.wait = _wait_with_cleanup  # type: ignore[method-assign]
        return proc


__all__ = [
    "DEFAULT_PODMAN_IMAGE",
    "PodmanSandboxBackend",
    "build_podman_argv",
    "container_name_for_user",
]
