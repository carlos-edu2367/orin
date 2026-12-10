"""Bubblewrap (bwrap) per-profile sandbox backend with cgroups/prlimit and network_guard (WS1.4)."""
from __future__ import annotations

from collections.abc import Callable, Mapping
import json
import logging
import os
from pathlib import Path
import select
import shutil
import subprocess
import time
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
    resolve_sandbox_python_bin,
)
from .models import (
    NetworkBackend,
    PreparedSandboxCommand,
    SandboxError,
    SandboxMode,
    SandboxProfileLayout,
    SandboxSpawnSpec,
    SandboxUnavailableError,
)
from .network_guard import (
    ProfileEgressProxy,
    build_egress_proxy_wrapper_argv,
    build_netns_egress_guard_prefix,
    build_netns_egress_guard_script,
    build_pasta_wrapper_argv,
    build_slirp4netns_argv,
    resolve_effective_network_backend,
)

_LOGGER = logging.getLogger(__name__)

SYSTEM_RO_BIND_CANDIDATES: tuple[str, ...] = (
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
    "/etc/resolv.conf",
    "/etc/ssl",
    "/etc/ca-certificates",
    "/opt/orin-toolchains",
)

SANDBOX_EGRESS_SOCKET = "/run/orin/egress.sock"
_SLIRP_HANDSHAKE_TIMEOUT_SECONDS = 10.0


def _close_fd_quiet(fd: int | None) -> None:
    if fd is None:
        return
    try:
        os.close(fd)
    except OSError:
        pass


def _read_pipe_with_timeout(
    fd: int,
    *,
    timeout: float,
    until_eof: bool = True,
    abort_proc: subprocess.Popen | None = None,
) -> bytes:
    """Read from a POSIX pipe fd with a strict deadline, aborting early if ``abort_proc`` exits."""
    chunks: list[bytes] = []
    deadline = time.monotonic() + max(0.1, float(timeout))
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        wait_slice = min(0.1, remaining)
        try:
            ready, _, _ = select.select([fd], [], [], wait_slice)
        except (OSError, ValueError):
            break
        if ready:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            chunks.append(chunk)
            if not until_eof:
                break
        elif abort_proc is not None and abort_proc.poll() is not None:
            # Drain any last buffered bytes before concluding the helper exited.
            try:
                ready_now, _, _ = select.select([fd], [], [], 0.0)
                if ready_now:
                    tail = os.read(fd, 4096)
                    if tail:
                        chunks.append(tail)
            except (OSError, ValueError):
                pass
            break
    return b"".join(chunks)


def build_bwrap_argv(
    layout: SandboxProfileLayout,
    spec: SandboxSpawnSpec,
    *,
    existing_host_paths: Callable[[str], bool] = os.path.exists,
    systemd_run: str | None = None,
    prlimit: str | None = None,
    bwrap_bin: str = "bwrap",
    host_env: Mapping[str, str] | None = None,
    egress_socket_host: Path | None = None,
    network_backend: NetworkBackend | None = None,
    pasta_bin: str = "pasta",
    ip_bin: str = "ip",
    sh_bin: str = "/bin/sh",
    python_bin: str | None = None,
    info_fd: int | None = None,
    block_fd: int | None = None,
    sync_fd: int | None = None,
) -> list[str]:
    """Build a hardened, fail-closed ``bwrap`` argv for one profile execution.

    Enforces:
    - Read-only system binds only for existing paths in ``SYSTEM_RO_BIND_CANDIDATES``.
    - Strict profile-scoped writable binds (``home``, ``workspaces``, ``files``, ``cli_cwd``).
    - Full user/pid/ipc/uts/net namespace isolation + ``--die-with-parent`` + ``--new-session``.
    - Deterministic network wiring:
      - ``PASTA`` + ``allow_network=True``: wraps ``bwrap`` outside with
        ``pasta --config-net --no-map-gw --no-map-guest-addr`` + netns CIDR unreachable route guard,
        omitting ``--unshare-net`` on ``bwrap`` so the pasta netns is inherited without race conditions
        and the nested ``--unshare-user`` prevents user code from removing the unreachable routes.
      - ``SLIRP4NETNS`` + ``allow_network=True``: keeps ``--unshare-net``, supports ``--info-fd`` and
        ``--sync-fd`` for exact ``child-pid`` synchronization, places ``prlimit`` inside the sandbox
        command so nothing obscures the bwrap PID/fds, and installs CIDR unreachable routes preserving
        slirp's ``10.0.2.0/24`` subnet.
      - ``UNSHARE_PROXY`` + ``allow_network=True``: keeps ``--unshare-net``, mounts
        ``/run/orin/egress.sock`` and wraps the inner command in a 100% stdlib loopback->UDS proxy
        forwarder exporting ``HTTP_PROXY``/``HTTPS_PROXY``/``ALL_PROXY``/``NO_PROXY``.
    - ``--clearenv`` followed only by sanitized environment variables.
    - Never mounts ``orin.db``, ``master.key``, or any other user's directory.
    """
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

    use_pasta_outer = bool(spec.allow_network and network_backend is NetworkBackend.PASTA)
    use_slirp = bool(spec.allow_network and network_backend is NetworkBackend.SLIRP4NETNS)
    use_egress_wrapper = bool(spec.allow_network and egress_socket_host is not None)

    systemd_prefix: list[str] = []
    if systemd_run:
        systemd_prefix.extend(
            [
                systemd_run,
                "--user",
                "--scope",
                "--quiet",
                "-p",
                f"MemoryMax={spec.limits.memory_max_bytes}",
                "-p",
                f"TasksMax={spec.limits.tasks_max}",
                "-p",
                f"CPUQuota={spec.limits.cpu_quota_percent}%",
                "--",
            ]
        )

    # ``prlimit`` always runs inside the sandbox, after ``bwrap --unshare-user``. RLIMIT_NPROC counts every task of the
    # real uid in the user namespace where it is checked: placed before ``bwrap`` it is checked against all of the host
    # user's processes and threads, so a host user that already runs more than ``tasks_max`` tasks (the Orin backend
    # itself, a busy test run) makes ``bwrap`` fail with "Creating new namespace failed: Resource temporarily
    # unavailable". Inside the new user namespace it limits only the sandbox's own tasks.
    prlimit_prefix: list[str] = []
    if prlimit:
        prlimit_prefix.extend(
            [
                prlimit,
                f"--nproc={spec.limits.tasks_max}",
                f"--nofile={spec.limits.nofile_limit}",
                "--",
            ]
        )

    bwrap_cmd: list[str] = [
        bwrap_bin,
        "--unshare-user",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
    ]
    if not use_pasta_outer:
        bwrap_cmd.append("--unshare-net")
    bwrap_cmd.extend(["--die-with-parent", "--new-session"])

    if info_fd is not None:
        bwrap_cmd.extend(["--info-fd", str(int(info_fd))])
    if block_fd is not None:
        bwrap_cmd.extend(["--block-fd", str(int(block_fd))])
    if sync_fd is not None:
        bwrap_cmd.extend(["--sync-fd", str(int(sync_fd))])

    for sys_path in SYSTEM_RO_BIND_CANDIDATES:
        if existing_host_paths(sys_path):
            bwrap_cmd.extend(["--ro-bind", sys_path, sys_path])

    bwrap_cmd.extend(
        [
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--tmpfs",
            "/tmp",
            "--dir",
            "/home",
            "--bind",
            str(layout.home),
            SANDBOX_HOME,
            "--bind",
            str(layout.workspaces),
            SANDBOX_WORKSPACES,
            "--bind",
            str(layout.files),
            SANDBOX_FILES,
            "--bind",
            str(layout.cli_cwd),
            SANDBOX_CLI_CWD,
        ]
    )

    needs_run_orin = (
        spec.mount_mcp_socket_host is not None
        or egress_socket_host is not None
        or any(dst.startswith("/run/orin") for _, dst in validated_ro)
        or any(dst.startswith("/run/orin") for _, dst in validated_rw)
    )
    if needs_run_orin:
        bwrap_cmd.extend(["--dir", "/run", "--dir", "/run/orin"])
    if spec.mount_mcp_socket_host is not None:
        bwrap_cmd.extend(["--bind", str(spec.mount_mcp_socket_host), SANDBOX_MCP_SOCKET])
    if egress_socket_host is not None:
        bwrap_cmd.extend(["--bind", str(egress_socket_host), SANDBOX_EGRESS_SOCKET])

    for src, dst in validated_ro:
        bwrap_cmd.extend(["--ro-bind", str(src), dst])
    for src, dst in validated_rw:
        bwrap_cmd.extend(["--bind", str(src), dst])

    bwrap_cmd.extend(["--chdir", cwd_sandbox, "--clearenv"])
    for key, value in sorted(sanitized_env.items()):
        bwrap_cmd.extend(["--setenv", key, value])

    bwrap_cmd.append("--")

    inner_argv: list[str] = [str(part) for part in spec.argv]
    if use_egress_wrapper:
        resolved_py = python_bin or resolve_sandbox_python_bin(
            existing_host_paths=existing_host_paths,
        )
        inner_argv = build_egress_proxy_wrapper_argv(
            inner_argv,
            uds_path=SANDBOX_EGRESS_SOCKET,
            python_bin=resolved_py,
        )

    if use_pasta_outer:
        # Install unreachable routes in pasta's netns (which has CAP_NET_ADMIN) BEFORE exec'ing
        # bwrap --unshare-user, so the nested sandboxed process cannot remove those routes.
        inner_bwrap = [*bwrap_cmd, *prlimit_prefix, *inner_argv]
        guarded = build_netns_egress_guard_prefix(
            inner_bwrap,
            network_backend=NetworkBackend.PASTA,
            ip_bin=ip_bin,
            sh_bin=sh_bin,
        )
        pasta_wrapped = build_pasta_wrapper_argv(guarded, pasta_bin=pasta_bin)
        return [*systemd_prefix, *pasta_wrapped]

    if use_slirp:
        # Keep bwrap directly under systemd-run/Popen so --info-fd/--block-fd handshakes stay exact;
        # unreachable CIDR routes and policy rules are installed from the host via
        # `nsenter -U -n -t <child_pid>` while bwrap is still paused on --block-fd (so the inner
        # sandboxed process never holds CAP_NET_ADMIN).
        return [*systemd_prefix, *bwrap_cmd, *prlimit_prefix, *inner_argv]

    return [*systemd_prefix, *bwrap_cmd, *prlimit_prefix, *inner_argv]


class BwrapSandboxBackend:
    """Bubblewrap backend integrating optional systemd-run/prlimit and user-mode networking."""

    def __init__(
        self,
        *,
        which: Callable[[str], str | None] = shutil.which,
        existing_host_paths: Callable[[str], bool] = os.path.exists,
        use_systemd_run: bool = False,
    ) -> None:
        self._which = which
        self._existing_host_paths = existing_host_paths
        self._use_systemd_run = bool(use_systemd_run)

    def bwrap_binary(self) -> str | None:
        return self._which("bwrap")

    def is_available(self) -> bool:
        return bool(self.bwrap_binary())

    def network_backend(self) -> NetworkBackend:
        return resolve_effective_network_backend(which=self._which)

    def _resolved_systemd_run(self) -> str | None:
        if not self._use_systemd_run:
            return None
        if not os.environ.get("XDG_RUNTIME_DIR"):
            return None
        return self._which("systemd-run")

    def _resolved_prlimit(self) -> str | None:
        return self._which("prlimit")

    def _resolved_pasta(self) -> str:
        return self._which("pasta") or "pasta"

    def _resolved_ip(self) -> str:
        return self._which("ip") or "ip"

    def prepare(
        self,
        layout: SandboxProfileLayout,
        spec: SandboxSpawnSpec,
        *,
        egress_socket_host: Path | None = None,
        info_fd: int | None = None,
        block_fd: int | None = None,
        sync_fd: int | None = None,
    ) -> PreparedSandboxCommand:
        bwrap_bin = self.bwrap_binary() or "bwrap"
        net_backend = self.network_backend() if spec.allow_network else NetworkBackend.DISABLED
        cwd_sandbox = (
            host_to_sandbox_path(layout, spec.cwd_host)
            if spec.cwd_host is not None
            else SANDBOX_WORKSPACES
        )
        sanitized_env = build_sandbox_env(spec.env)
        argv = build_bwrap_argv(
            layout,
            spec,
            existing_host_paths=self._existing_host_paths,
            systemd_run=self._resolved_systemd_run(),
            prlimit=self._resolved_prlimit(),
            bwrap_bin=bwrap_bin,
            egress_socket_host=egress_socket_host,
            network_backend=net_backend,
            pasta_bin=self._resolved_pasta(),
            ip_bin=self._resolved_ip(),
            python_bin=resolve_sandbox_python_bin(existing_host_paths=self._existing_host_paths),
            info_fd=info_fd,
            block_fd=block_fd,
            sync_fd=sync_fd,
        )
        return PreparedSandboxCommand(
            mode=SandboxMode.BWRAP,
            network_backend=net_backend,
            argv=argv,
            cwd_sandbox=cwd_sandbox,
            env=sanitized_env,
            layout=layout,
            mount_mcp_socket_host=spec.mount_mcp_socket_host,
        )

    def _spawn_with_slirp4netns(
        self,
        layout: SandboxProfileLayout,
        spec: SandboxSpawnSpec,
        popen_kwargs: dict,
    ) -> subprocess.Popen:
        slirp_bin = self._which("slirp4netns")
        if not slirp_bin:
            raise SandboxUnavailableError("slirp4netns binary was not found on PATH")
        nsenter_bin = self._which("nsenter")
        if not nsenter_bin:
            raise SandboxError(
                "nsenter binary was not found on PATH; refusing to start slirp4netns sandbox without egress guard"
            )

        info_r, info_w = os.pipe()
        block_r, block_w = os.pipe()
        ready_r: int | None = None
        ready_w: int | None = None
        proc: subprocess.Popen | None = None
        net_helper: subprocess.Popen | None = None

        try:
            prepared = self.prepare(layout, spec, info_fd=info_w, block_fd=block_r)
            existing_pass_fds = tuple(popen_kwargs.pop("pass_fds", ()) or ())
            popen_kwargs["pass_fds"] = (*existing_pass_fds, info_w, block_r)
            proc = subprocess.Popen(prepared.argv, **popen_kwargs)
            _close_fd_quiet(info_w)
            info_w = None  # type: ignore[assignment]
            _close_fd_quiet(block_r)
            block_r = None  # type: ignore[assignment]

            raw_info = _read_pipe_with_timeout(
                info_r,
                timeout=_SLIRP_HANDSHAKE_TIMEOUT_SECONDS,
                until_eof=True,
                abort_proc=proc,
            )
            _close_fd_quiet(info_r)
            info_r = None  # type: ignore[assignment]

            try:
                info_payload = json.loads(raw_info.decode("utf-8", errors="replace") or "{}")
                child_pid = int(info_payload["child-pid"])
            except Exception as exc:  # noqa: BLE001
                raise SandboxError(
                    f"bwrap --info-fd did not yield a valid child-pid (got {raw_info!r})"
                ) from exc
            if child_pid <= 0:
                raise SandboxError(f"bwrap --info-fd reported invalid child-pid: {child_pid}")

            ready_r, ready_w = os.pipe()
            helper_argv = build_slirp4netns_argv(
                child_pid,
                slirp_bin=slirp_bin,
                ready_fd=ready_w,
            )
            net_helper = subprocess.Popen(
                helper_argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                pass_fds=(ready_w,),
            )
            _close_fd_quiet(ready_w)
            ready_w = None

            ready_bytes = _read_pipe_with_timeout(
                ready_r,
                timeout=_SLIRP_HANDSHAKE_TIMEOUT_SECONDS,
                until_eof=False,
                abort_proc=net_helper,
            )
            _close_fd_quiet(ready_r)
            ready_r = None

            if not ready_bytes or net_helper.poll() is not None:
                stderr_msg = ""
                if net_helper.stderr is not None:
                    try:
                        stderr_msg = net_helper.stderr.read().decode("utf-8", errors="replace").strip()
                    except OSError:
                        stderr_msg = ""
                raise SandboxError(
                    f"slirp4netns failed to configure netns for child pid {child_pid}: "
                    f"{stderr_msg or 'helper exited before signaling ready'}"
                )

            # Install fail-closed unreachable routes and LPM policy rules into child_pid's netns
            # from the host while bwrap is still paused on --block-fd (child has not exec'd yet).
            guard_script = build_netns_egress_guard_script(
                network_backend=NetworkBackend.SLIRP4NETNS,
                ip_bin=self._resolved_ip(),
                exec_args=False,
            )
            nsenter_argv = [
                nsenter_bin,
                "-U",
                "-n",
                "-t",
                str(child_pid),
                "--",
                "/bin/sh",
                "-ec",
                guard_script,
            ]
            try:
                guard_proc = subprocess.run(
                    nsenter_argv,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=_SLIRP_HANDSHAKE_TIMEOUT_SECONDS,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise SandboxError(
                    f"nsenter failed to apply egress guard in slirp4netns netns for child pid {child_pid}: {exc}"
                ) from exc
            if guard_proc.returncode != 0:
                guard_err = (guard_proc.stderr or guard_proc.stdout or "").strip()
                raise SandboxError(
                    f"nsenter failed to apply egress guard in slirp4netns netns for child pid {child_pid} "
                    f"(exit {guard_proc.returncode}): {guard_err or 'route/rule installation failed'}"
                )

            # Release bwrap's --block-fd now that tap0 and fail-closed egress routes/rules are active.
            os.write(block_w, b"1")
            _close_fd_quiet(block_w)
            block_w = None  # type: ignore[assignment]

        except Exception:
            for fd in (info_r, info_w, block_r, block_w, ready_r, ready_w):
                _close_fd_quiet(fd)
            if net_helper is not None and net_helper.poll() is None:
                net_helper.kill()
                try:
                    net_helper.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
            if proc is not None and proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
            raise

        assert proc is not None
        assert net_helper is not None
        orig_wait = proc.wait

        def _wait_with_cleanup(timeout: float | None = None) -> int:
            code = orig_wait(timeout=timeout)
            if net_helper.poll() is None:
                net_helper.terminate()
                try:
                    net_helper.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    net_helper.kill()
            if net_helper.stderr is not None:
                try:
                    net_helper.stderr.close()
                except OSError:
                    pass
            return code

        proc.wait = _wait_with_cleanup  # type: ignore[method-assign]
        return proc

    def spawn(
        self,
        layout: SandboxProfileLayout,
        spec: SandboxSpawnSpec,
        **popen_kwargs,
    ) -> subprocess.Popen:
        bwrap_bin = self.bwrap_binary()
        if not bwrap_bin:
            raise SandboxUnavailableError("bubblewrap (bwrap) binary was not found on PATH")

        popen_kwargs.pop("shell", None)
        net_backend = self.network_backend() if spec.allow_network else NetworkBackend.DISABLED

        if spec.allow_network and net_backend is NetworkBackend.SLIRP4NETNS:
            return self._spawn_with_slirp4netns(layout, spec, popen_kwargs)

        egress_proxy: ProfileEgressProxy | None = None
        egress_sock_path: Path | None = None

        if spec.allow_network and net_backend is NetworkBackend.UNSHARE_PROXY:
            egress_sock_path = layout.run / f"egress-{uuid.uuid4().hex[:10]}.sock"
            egress_proxy = ProfileEgressProxy(
                socket_path=egress_sock_path,
                extra_blocked_ports=spec.extra_blocked_ports,
            )
            egress_proxy.start()

        try:
            prepared = self.prepare(layout, spec, egress_socket_host=egress_sock_path)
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
    "BwrapSandboxBackend",
    "SANDBOX_EGRESS_SOCKET",
    "SYSTEM_RO_BIND_CANDIDATES",
    "build_bwrap_argv",
]
