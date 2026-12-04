"""ProfileSandboxManager and ProfileSandboxRunner: backend selection, spawning, and startup self-test (WS1.4)."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import uuid

from agentos.installation.paths import OrinPaths, orin_paths

from .bwrap_backend import BwrapSandboxBackend
from .layout import host_to_sandbox_path, provision_profile_layout, resolve_sandbox_python_bin
from .models import (
    NetworkBackend,
    PreparedSandboxCommand,
    SandboxLimits,
    SandboxMode,
    SandboxProfileLayout,
    SandboxSelfTestResult,
    SandboxSpawnSpec,
    SandboxUnavailableError,
)
from .podman_backend import DEFAULT_PODMAN_IMAGE, PodmanSandboxBackend

_SELFTEST_SCRIPT = """
import errno
import json
import os
import socket
import subprocess
import sys
from urllib.parse import urlsplit

sentinel_path = sys.argv[1]
backend_port = int(sys.argv[2])
probe_port = int(sys.argv[3])

checks = {
    "sentinel_isolated": False,
    "host_loopback_blocked": False,
    "metadata_blocked": False,
    "workspace_rw": False,
}
details = {}

# 1. Sentinel file outside the sandbox must not be readable.
try:
    with open(sentinel_path, "r", encoding="utf-8") as fh:
        fh.read(16)
    checks["sentinel_isolated"] = False
    details["sentinel_isolated"] = "sentinel file was readable inside sandbox"
except OSError as exc:
    checks["sentinel_isolated"] = True
    details["sentinel_isolated"] = type(exc).__name__

# 2. Host loopback backend port (and live probe listener) must be unreachable.
loopback_errors = []
loopback_reached = False
for port in (backend_port, probe_port):
    if port <= 0:
        continue
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.0):
            loopback_reached = True
    except OSError as exc:
        loopback_errors.append(f"{port}:{type(exc).__name__}")
checks["host_loopback_blocked"] = not loopback_reached
details["host_loopback_blocked"] = "reached" if loopback_reached else ",".join(loopback_errors)

# 3. Cloud metadata endpoint 169.254.169.254:80 must be explicitly blocked (no timeout false positive).
direct_meta_blocked = False
direct_kernel_unreachable = False
direct_meta_detail = ""
try:
    with socket.create_connection(("169.254.169.254", 80), timeout=1.0):
        direct_meta_blocked = False
        direct_meta_detail = "connected to 169.254.169.254:80"
except OSError as exc:
    direct_meta_blocked = True
    err_no = getattr(exc, "errno", None)
    direct_kernel_unreachable = err_no in (errno.ENETUNREACH, errno.EHOSTUNREACH)
    direct_meta_detail = f"{type(exc).__name__}(errno={err_no})"

egress_guard_verified = False
guard_detail = ""
proxy_env = os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy") or ""
if proxy_env:
    try:
        parsed_proxy = urlsplit(proxy_env)
        proxy_host = parsed_proxy.hostname or "127.0.0.1"
        proxy_port = parsed_proxy.port or 80
        with socket.create_connection((proxy_host, proxy_port), timeout=1.5) as ps:
            ps.sendall(
                b"GET http://169.254.169.254/ HTTP/1.1\\r\\n"
                b"Host: 169.254.169.254\\r\\n"
                b"Connection: close\\r\\n\\r\\n"
            )
            resp = ps.recv(256).decode("iso-8859-1", errors="replace")
        status_line = resp.splitlines()[0] if resp else ""
        if status_line.startswith(("HTTP/1.1 403", "HTTP/1.0 403")):
            egress_guard_verified = True
            guard_detail = "proxy:403"
        else:
            egress_guard_verified = False
            guard_detail = f"proxy:{status_line or 'empty'}"
    except ConnectionRefusedError:
        egress_guard_verified = True
        guard_detail = "proxy:refused"
    except OSError as exc:
        egress_guard_verified = False
        guard_detail = f"proxy_err:{type(exc).__name__}"
else:
    route_blocked = False
    route_detail = ""
    try:
        route_proc = subprocess.run(
            ["ip", "route", "get", "169.254.169.254"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        route_text = ((route_proc.stdout or "") + " " + (route_proc.stderr or "")).strip()
        lowered = route_text.lower()
        if any(tok in lowered for tok in ("unreachable", "prohibit", "blackhole", "no route to host")):
            route_blocked = True
        route_detail = f"route:{route_text[:120]}" if route_text else f"route_rc:{route_proc.returncode}"
    except OSError as exc:
        route_detail = f"ip_err:{type(exc).__name__}"

    egress_guard_verified = bool(route_blocked or direct_kernel_unreachable)
    guard_detail = route_detail if route_detail else ("kernel_unreachable" if direct_kernel_unreachable else "egress_guard_missing")

checks["metadata_blocked"] = bool(direct_meta_blocked and egress_guard_verified)
details["metadata_blocked"] = (
    f"{direct_meta_detail};{guard_detail}" if guard_detail else direct_meta_detail
)

# 4. Read/write inside /workspaces and /home/orin must succeed.
try:
    ws_file = "/workspaces/.orin_selftest"
    home_file = "/home/orin/.orin_selftest"
    with open(ws_file, "w", encoding="utf-8") as fh:
        fh.write("ws-ok")
    with open(home_file, "w", encoding="utf-8") as fh:
        fh.write("home-ok")
    ws_ok = open(ws_file, "r", encoding="utf-8").read() == "ws-ok"
    home_ok = open(home_file, "r", encoding="utf-8").read() == "home-ok"
    os.unlink(ws_file)
    os.unlink(home_file)
    checks["workspace_rw"] = bool(ws_ok and home_ok)
    details["workspace_rw"] = "ok" if checks["workspace_rw"] else "mismatch"
except OSError as exc:
    checks["workspace_rw"] = False
    details["workspace_rw"] = str(exc)

print(json.dumps({"checks": checks, "details": details}))
""".strip()


def resolve_sandbox_mode(
    requested: SandboxMode | str | None = None,
    *,
    env: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    platform: str = sys.platform,
) -> SandboxMode:
    """Resolve effective ``SandboxMode`` from explicit arg or ``ORIN_SANDBOX_MODE``."""
    if isinstance(requested, SandboxMode):
        return requested

    source_env = os.environ if env is None else env
    raw = str(requested if requested is not None else source_env.get("ORIN_SANDBOX_MODE", "auto")).strip().lower()
    if raw in ("", "auto"):
        if platform != "linux":
            return SandboxMode.NONE
        if which("bwrap"):
            return SandboxMode.BWRAP
        if which("podman"):
            return SandboxMode.PODMAN
        return SandboxMode.NONE

    if raw == SandboxMode.BWRAP.value:
        return SandboxMode.BWRAP
    if raw == SandboxMode.PODMAN.value:
        return SandboxMode.PODMAN
    if raw == SandboxMode.NONE.value:
        return SandboxMode.NONE
    raise ValueError(f"unsupported ORIN_SANDBOX_MODE value: {raw!r} (expected auto|bwrap|podman|none)")


class ProfileSandboxRunner:
    """Per-profile facade returned by ``ProfileSandboxManager.for_user(user_id)``."""

    def __init__(self, manager: "ProfileSandboxManager", user_id: str) -> None:
        self._manager = manager
        self._user_id = user_id
        self._layout = provision_profile_layout(user_id, paths=manager.paths)

    @property
    def user_id(self) -> str:
        return self._user_id

    @property
    def layout(self) -> SandboxProfileLayout:
        return self._layout

    def host_to_sandbox_path(self, host_path: Path | str) -> str:
        return host_to_sandbox_path(self._layout, host_path)

    def prepare_spawn(
        self,
        argv: Sequence[str] | SandboxSpawnSpec,
        *,
        cwd_host: Path | None = None,
        env: Mapping[str, str] | None = None,
        limits: SandboxLimits | None = None,
        mount_mcp_socket_host: Path | None = None,
        readonly_binds: tuple[tuple[Path, str], ...] = (),
        writable_binds: tuple[tuple[Path, str], ...] = (),
        allow_network: bool = True,
        extra_blocked_ports: tuple[int, ...] = (),
    ) -> PreparedSandboxCommand:
        if isinstance(argv, SandboxSpawnSpec):
            spec = argv
        else:
            spec = SandboxSpawnSpec(
                user_id=self._user_id,
                argv=argv,
                cwd_host=cwd_host,
                env=env or {},
                limits=limits or SandboxLimits(),
                mount_mcp_socket_host=mount_mcp_socket_host,
                readonly_binds=readonly_binds,
                writable_binds=writable_binds,
                allow_network=allow_network,
                extra_blocked_ports=extra_blocked_ports,
            )
        return self._manager.prepare_spawn(spec)

    def spawn(
        self,
        argv: Sequence[str] | SandboxSpawnSpec,
        *,
        cwd_host: Path | None = None,
        env: Mapping[str, str] | None = None,
        limits: SandboxLimits | None = None,
        mount_mcp_socket_host: Path | None = None,
        readonly_binds: tuple[tuple[Path, str], ...] = (),
        writable_binds: tuple[tuple[Path, str], ...] = (),
        allow_network: bool = True,
        extra_blocked_ports: tuple[int, ...] = (),
        **popen_kwargs,
    ) -> subprocess.Popen:
        if isinstance(argv, SandboxSpawnSpec):
            spec = argv
        else:
            spec = SandboxSpawnSpec(
                user_id=self._user_id,
                argv=argv,
                cwd_host=cwd_host,
                env=env or {},
                limits=limits or SandboxLimits(),
                mount_mcp_socket_host=mount_mcp_socket_host,
                readonly_binds=readonly_binds,
                writable_binds=writable_binds,
                allow_network=allow_network,
                extra_blocked_ports=extra_blocked_ports,
            )
        return self._manager.spawn(spec, **popen_kwargs)

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd_host: Path | None = None,
        env: Mapping[str, str] | None = None,
        limits: SandboxLimits | None = None,
        mount_mcp_socket_host: Path | None = None,
        readonly_binds: tuple[tuple[Path, str], ...] = (),
        writable_binds: tuple[tuple[Path, str], ...] = (),
        allow_network: bool = True,
        extra_blocked_ports: tuple[int, ...] = (),
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        proc = self.spawn(
            argv,
            cwd_host=cwd_host,
            env=env,
            limits=limits,
            mount_mcp_socket_host=mount_mcp_socket_host,
            readonly_binds=readonly_binds,
            writable_binds=writable_binds,
            allow_network=allow_network,
            extra_blocked_ports=extra_blocked_ports,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout, stderr = proc.communicate()
            raise
        return subprocess.CompletedProcess(
            args=list(argv),
            returncode=proc.returncode,
            stdout=stdout,
            stderr=stderr,
        )


class ProfileSandboxManager:
    """Orchestrates backend selection, command preparation, spawning, and startup self-testing."""

    def __init__(
        self,
        *,
        mode: SandboxMode | str | None = None,
        paths: OrinPaths | None = None,
        which: Callable[[str], str | None] = shutil.which,
        platform: str = sys.platform,
        podman_image: str = DEFAULT_PODMAN_IMAGE,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._paths = paths or orin_paths()
        self._which = which
        self._platform = platform
        self._mode = resolve_sandbox_mode(mode, env=env, which=which, platform=platform)
        self._bwrap = BwrapSandboxBackend(which=which)
        self._podman = PodmanSandboxBackend(image=podman_image, which=which)
        if self._mode is SandboxMode.BWRAP:
            self._network_backend = self._bwrap.network_backend()
        elif self._mode is SandboxMode.PODMAN:
            self._network_backend = self._podman.network_backend()
        else:
            self._network_backend = NetworkBackend.DISABLED

    @property
    def paths(self) -> OrinPaths:
        return self._paths

    @property
    def mode(self) -> SandboxMode:
        return self._mode

    @property
    def network_backend(self) -> NetworkBackend:
        return self._network_backend

    def for_user(self, user_id: str) -> ProfileSandboxRunner:
        return ProfileSandboxRunner(self, user_id)

    def prepare_spawn(self, spec: SandboxSpawnSpec) -> PreparedSandboxCommand:
        layout = provision_profile_layout(spec.user_id, paths=self._paths)
        if self._mode is SandboxMode.BWRAP:
            return self._bwrap.prepare(layout, spec)
        if self._mode is SandboxMode.PODMAN:
            return self._podman.prepare(layout, spec)
        raise SandboxUnavailableError(
            "no active Linux sandbox backend configured (mode=none); refusing unsafe host execution"
        )

    def spawn(self, spec: SandboxSpawnSpec, **popen_kwargs) -> subprocess.Popen:
        layout = provision_profile_layout(spec.user_id, paths=self._paths)
        if self._mode is SandboxMode.BWRAP:
            return self._bwrap.spawn(layout, spec, **popen_kwargs)
        if self._mode is SandboxMode.PODMAN:
            return self._podman.spawn(layout, spec, **popen_kwargs)
        raise SandboxUnavailableError(
            "no active Linux sandbox backend configured (mode=none); refusing unsafe host execution"
        )

    def self_test(
        self,
        *,
        backend_port: int = 49200,
        timeout_seconds: float = 15.0,
    ) -> SandboxSelfTestResult:
        """Verify all four isolation invariants in an ephemeral sandbox before enabling shell/mcp_stdio.

        Never raises an unhandled exception on unsupported hosts (e.g., Windows): returns
        ``SandboxSelfTestResult(ok=False, ...)`` with actionable diagnostics and remediation.
        """
        default_checks = {
            "sentinel_isolated": False,
            "host_loopback_blocked": False,
            "metadata_blocked": False,
            "workspace_rw": False,
        }

        if self._platform != "linux":
            return SandboxSelfTestResult(
                ok=False,
                mode=self._mode,
                network_backend=self._network_backend,
                checks=default_checks,
                diagnostics=[f"per-profile Linux namespace sandbox is unavailable on platform {self._platform!r}"],
                remediation=(
                    "Run Orin server mode on Linux with bubblewrap (`apt install bubblewrap passt`) "
                    "or rootless podman installed; shell and mcp_stdio remain disabled (fail-closed)."
                ),
            )

        if self._mode is SandboxMode.NONE:
            return SandboxSelfTestResult(
                ok=False,
                mode=SandboxMode.NONE,
                network_backend=NetworkBackend.DISABLED,
                checks=default_checks,
                diagnostics=["sandbox mode resolved to 'none' (no bwrap or podman binary found on PATH)"],
                remediation="Install bubblewrap (`sudo apt-get install -y bubblewrap passt`) or rootless podman.",
            )

        if self._mode is SandboxMode.BWRAP and not self._bwrap.is_available():
            return SandboxSelfTestResult(
                ok=False,
                mode=SandboxMode.BWRAP,
                network_backend=self._network_backend,
                checks=default_checks,
                diagnostics=["bwrap binary not found on PATH"],
                remediation="Install bubblewrap (`sudo apt-get install -y bubblewrap passt`).",
            )

        if self._mode is SandboxMode.PODMAN and not self._podman.is_available():
            return SandboxSelfTestResult(
                ok=False,
                mode=SandboxMode.PODMAN,
                network_backend=self._network_backend,
                checks=default_checks,
                diagnostics=["podman binary not found on PATH"],
                remediation="Install rootless podman (`sudo apt-get install -y podman`).",
            )

        temp_dir = Path(tempfile.mkdtemp(prefix="orin-sbx-selftest-"))
        probe_sock: socket.socket | None = None
        try:
            sentinel_file = temp_dir / "host_sentinel.secret"
            sentinel_file.write_text(f"ORIN_SENTINEL_{uuid.uuid4().hex}", encoding="utf-8")

            test_paths = OrinPaths(
                config=temp_dir / "config",
                data=temp_dir / "data",
                logs=temp_dir / "logs",
                cache=temp_dir / "cache",
                run=temp_dir / "data" / "run",
            ).ensure()
            test_user_id = f"selftest_{uuid.uuid4().hex[:8]}"
            layout = provision_profile_layout(test_user_id, paths=test_paths)

            # Bind an ephemeral live host loopback socket to prove netns isolation even if backend_port is closed.
            probe_port = 0
            try:
                probe_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                probe_sock.bind(("127.0.0.1", 0))
                probe_sock.listen(4)
                probe_port = int(probe_sock.getsockname()[1])
            except OSError:
                probe_port = 0

            python_bin = resolve_sandbox_python_bin() if self._mode is SandboxMode.BWRAP else "python3"
            spec = SandboxSpawnSpec(
                user_id=test_user_id,
                argv=(python_bin, "-c", _SELFTEST_SCRIPT, str(sentinel_file), str(int(backend_port)), str(probe_port)),
                cwd_host=layout.workspaces,
                allow_network=True,
                limits=SandboxLimits(timeout_seconds=timeout_seconds),
            )

            if self._mode is SandboxMode.BWRAP:
                proc = self._bwrap.spawn(
                    layout,
                    spec,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            else:
                proc = self._podman.spawn(
                    layout,
                    spec,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )

            try:
                stdout, stderr = proc.communicate(timeout=timeout_seconds)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                return SandboxSelfTestResult(
                    ok=False,
                    mode=self._mode,
                    network_backend=self._network_backend,
                    checks=default_checks,
                    diagnostics=[f"sandbox self-test timed out after {timeout_seconds}s"],
                    remediation="Check kernel user namespaces and bubblewrap/podman health on this host.",
                )

            if proc.returncode != 0:
                stderr_clean = (stderr or "").strip()
                return SandboxSelfTestResult(
                    ok=False,
                    mode=self._mode,
                    network_backend=self._network_backend,
                    checks=default_checks,
                    diagnostics=[f"sandbox process exited with code {proc.returncode}: {stderr_clean}"],
                    remediation=(
                        "Ensure unprivileged user namespaces are permitted "
                        "(on Ubuntu 24.04 check AppArmor profile for bwrap or kernel.unprivileged_userns_clone=1)."
                    ),
                )

            parsed = json.loads((stdout or "").strip() or "{}")
            raw_checks = parsed.get("checks", {})
            details = parsed.get("details", {})
            checks = {key: bool(raw_checks.get(key, False)) for key in default_checks}
            diagnostics = [
                f"{key}: {'PASS' if passed else 'FAIL'} ({details.get(key, '')})"
                for key, passed in checks.items()
            ]
            all_ok = all(checks.values())
            remediation = None if all_ok else (
                "One or more sandbox isolation checks failed; inspect kernel namespaces/AppArmor "
                "and keep shell/mcp_stdio closed until resolved."
            )
            return SandboxSelfTestResult(
                ok=all_ok,
                mode=self._mode,
                network_backend=self._network_backend,
                checks=checks,
                diagnostics=diagnostics,
                remediation=remediation,
            )
        except Exception as exc:  # noqa: BLE001
            return SandboxSelfTestResult(
                ok=False,
                mode=self._mode,
                network_backend=self._network_backend,
                checks=default_checks,
                diagnostics=[f"sandbox self-test error: {exc}"],
                remediation="Verify bubblewrap/podman installation and kernel unprivileged user namespace support.",
            )
        finally:
            if probe_sock is not None:
                try:
                    probe_sock.close()
                except OSError:
                    pass
            shutil.rmtree(temp_dir, ignore_errors=True)


__all__ = [
    "ProfileSandboxManager",
    "ProfileSandboxRunner",
    "resolve_sandbox_mode",
]
