"""Sandbox network egress guard: pasta/slirp4netns detection, CIDR blocking, and UDS egress proxy (WS1.4)."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Sequence
import functools
from ipaddress import IPv4Address, IPv4Network, IPv6Address, ip_address, ip_network
import logging
import os
from pathlib import Path
import shlex
import shutil
import socket
import subprocess
import threading
from urllib.parse import urlsplit

from .models import NetworkBackend, SandboxError
from .uds import bind_unix_socket

_LOGGER = logging.getLogger(__name__)

BLOCKED_CIDRS: tuple[str, ...] = (
    "127.0.0.0/8",
    "::1/128",
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "169.254.0.0/16",
    "100.64.0.0/10",
    "fe80::/10",
    "fc00::/7",
)

_BLOCKED_NETWORKS = tuple(ip_network(cidr) for cidr in BLOCKED_CIDRS)

_BLOCKED_EXACT_HOSTS: frozenset[str] = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata",
        "metadata.google.internal",
        "instance-data",
    }
)

_BLOCKED_HOST_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".internal",
    ".lan",
    ".home.arpa",
)


def _default_resolver(host: str) -> tuple[str, ...]:
    try:
        records = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise SandboxError(f"destination could not be resolved: {host!r}") from exc
    addresses = tuple(dict.fromkeys(str(record[4][0]) for record in records if record[4]))
    if not addresses:
        raise SandboxError(f"destination could not be resolved: {host!r}")
    return addresses


def _parse_ip_literal(raw: str) -> IPv4Address | IPv6Address | None:
    cleaned = raw.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if "%" in cleaned:
        # Strip IPv6 scope zone (e.g. fe80::1%eth0) before checking; always link-local anyway.
        cleaned = cleaned.split("%", 1)[0]
    try:
        return ip_address(cleaned)
    except ValueError:
        pass
    # Catch shorthand/octal/decimal IPv4 forms such as 127.1, 2130706433, 0177.0.0.1, 0x7f000001.
    try:
        packed = socket.inet_aton(cleaned)
        return IPv4Address(packed)
    except OSError:
        return None


def is_ip_allowed(raw_ip: str | IPv4Address | IPv6Address) -> bool:
    """Return True iff the IP address is globally routable and outside all blocked ranges."""
    addr: IPv4Address | IPv6Address
    if isinstance(raw_ip, (IPv4Address, IPv6Address)):
        addr = raw_ip
    else:
        parsed = _parse_ip_literal(str(raw_ip))
        if parsed is None:
            return False
        addr = parsed

    if isinstance(addr, IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped

    for blocked in _BLOCKED_NETWORKS:
        if addr.version == blocked.version and addr in blocked:
            return False

    if (
        addr.is_loopback
        or addr.is_private
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_unspecified
        or addr.is_reserved
        or not addr.is_global
    ):
        return False
    return True


def is_destination_allowed(
    host_or_ip: str,
    *,
    resolve_dns: bool = False,
    resolver: Callable[[str], tuple[str, ...]] | None = None,
) -> bool:
    """Validate whether an egress hostname or IP literal is permitted from a profile sandbox.

    Blocks loopback, RFC1918 private LANs, link-local / cloud metadata (169.254.169.254),
    CGNAT (100.64.0.0/10), IPv6 ULA/link-local, IPv4-mapped IPv6 bypasses, shorthand integer/octal
    IPv4 literals, and internal host suffixes (``.localhost``, ``.local``, ``.internal``, ``.lan``).
    """
    raw = str(host_or_ip or "").strip().lower().rstrip(".")
    if not raw or any(ch.isspace() or ord(ch) < 32 for ch in raw):
        return False

    unbracketed = raw[1:-1] if raw.startswith("[") and raw.endswith("]") else raw
    if not unbracketed:
        return False

    if unbracketed in _BLOCKED_EXACT_HOSTS:
        return False
    if any(unbracketed.endswith(suffix) for suffix in _BLOCKED_HOST_SUFFIXES):
        return False

    literal = _parse_ip_literal(unbracketed)
    if literal is not None:
        return is_ip_allowed(literal)

    # Reject single-label hostnames (e.g. "redis", "postgres", "host") that cannot be public domains.
    if "." not in unbracketed:
        return False

    if resolver is not None or resolve_dns:
        active_resolver = resolver or _default_resolver
        try:
            resolved = tuple(active_resolver(unbracketed))
        except Exception:  # noqa: BLE001
            return False
        if not resolved:
            return False
        return all(is_ip_allowed(ip) for ip in resolved)

    return True


def resolve_and_validate_egress(
    host: str,
    port: int,
    *,
    extra_blocked_ports: Iterable[int] = (),
    resolver: Callable[[str], tuple[str, ...]] | None = None,
) -> tuple[str, ...]:
    """Resolve DNS once and verify every returned IP + port against sandbox egress policy."""
    if not isinstance(port, int) or port < 1 or port > 65535:
        raise SandboxError(f"egress port denied: {port!r}")
    if port in {int(p) for p in extra_blocked_ports}:
        raise SandboxError(f"egress port explicitly blocked: {port}")

    clean_host = str(host or "").strip().lower().rstrip(".")
    unbracketed = clean_host[1:-1] if clean_host.startswith("[") and clean_host.endswith("]") else clean_host
    if not unbracketed or unbracketed in _BLOCKED_EXACT_HOSTS:
        raise SandboxError(f"egress host denied: {host!r}")
    if any(unbracketed.endswith(suffix) for suffix in _BLOCKED_HOST_SUFFIXES):
        raise SandboxError(f"egress host suffix denied: {host!r}")

    literal = _parse_ip_literal(unbracketed)
    if literal is not None:
        if not is_ip_allowed(literal):
            raise SandboxError(f"egress IP denied: {literal}")
        return (str(literal),)

    if "." not in unbracketed:
        raise SandboxError(f"single-label egress host denied: {host!r}")

    active_resolver = resolver or _default_resolver
    resolved = tuple(active_resolver(unbracketed))
    if not resolved:
        raise SandboxError(f"destination could not be resolved: {host!r}")
    validated: list[str] = []
    for raw_ip in resolved:
        parsed = _parse_ip_literal(raw_ip)
        if parsed is None or not is_ip_allowed(parsed):
            raise SandboxError(f"resolved egress IP denied: {raw_ip!r}")
        validated.append(str(parsed))
    return tuple(validated)


def detect_network_backend(
    *,
    which: Callable[[str], str | None] = shutil.which,
) -> NetworkBackend:
    """Select the strongest available user-mode networking backend for bwrap sandboxes."""
    if which("pasta"):
        return NetworkBackend.PASTA
    if which("slirp4netns"):
        return NetworkBackend.SLIRP4NETNS
    return NetworkBackend.UNSHARE_PROXY


def resolve_effective_network_backend(
    *,
    which: Callable[[str], str | None] = shutil.which,
) -> NetworkBackend:
    """Resolve the effective bwrap networking backend, failing over deterministically when helpers are missing.

    ``SLIRP4NETNS`` requires ``nsenter`` on the host to install fail-closed unreachable routes inside
    the sandbox netns while ``bwrap`` is paused on ``--block-fd``; without ``nsenter``, fall back to
    ``UNSHARE_PROXY`` so the sandbox never runs without metadata/RFC1918 egress enforcement.
    """
    detected = detect_network_backend(which=which)
    if detected is NetworkBackend.SLIRP4NETNS and not which("nsenter"):
        return NetworkBackend.UNSHARE_PROXY
    return detected


@functools.lru_cache(maxsize=16)
def pasta_supports_flag(pasta_bin: str, flag: str) -> bool:
    """Return True iff ``<pasta_bin> --help`` advertises ``flag``."""
    try:
        proc = subprocess.run(
            [pasta_bin, "--help"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=3.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return flag in (proc.stdout or "")


def build_pasta_argv(
    target_pid: int,
    *,
    pasta_bin: str = "pasta",
    supports_flag: Callable[[str, str], bool] | None = None,
) -> list[str]:
    """Build ``pasta`` (passt) argv configuring isolated user-mode networking without host loopback."""
    if target_pid <= 0:
        raise ValueError("target_pid must be a positive integer")
    flag_checker = supports_flag or pasta_supports_flag
    argv = [
        pasta_bin,
        "--config-net",
        "--no-map-gw",
        "-t",
        "none",
        "-u",
        "none",
        "-T",
        "none",
        "-U",
        "none",
    ]
    if flag_checker(pasta_bin, "--no-map-guest-addr"):
        argv.append("--no-map-guest-addr")
    argv.extend(["--quiet", str(int(target_pid))])
    return argv


def build_pasta_wrapper_argv(
    inner_argv: Sequence[str],
    *,
    pasta_bin: str = "pasta",
    quiet: bool = True,
    supports_flag: Callable[[str, str], bool] | None = None,
) -> list[str]:
    """Wrap a command (e.g. bwrap) inside ``pasta`` so the isolated user+netns is ready before exec."""
    if not inner_argv:
        raise ValueError("inner_argv must contain at least one element")
    flag_checker = supports_flag or pasta_supports_flag
    argv = [
        pasta_bin,
        "--config-net",
        "--no-map-gw",
        "-t",
        "none",
        "-u",
        "none",
        "-T",
        "none",
        "-U",
        "none",
    ]
    if flag_checker(pasta_bin, "--no-map-guest-addr"):
        argv.append("--no-map-guest-addr")
    if quiet:
        argv.append("--quiet")
    argv.append("--")
    argv.extend(str(part) for part in inner_argv)
    return argv


def build_blocked_cidr_route_commands(
    *,
    network_backend: NetworkBackend = NetworkBackend.PASTA,
    ip_bin: str = "ip",
    slirp_cidr: str = "10.0.2.0/24",
) -> list[list[str]]:
    """Return ``ip route replace unreachable`` commands blocking metadata and private ranges inside a netns.

    - Always blocks ``169.254.169.254/32`` and ``169.254.0.0/16`` (cloud metadata / link-local),
      ``172.16.0.0/12``, ``192.168.0.0/16``, ``100.64.0.0/10`` (CGNAT), ``fe80::/10``, and ``fc00::/7``.
    - For ``NetworkBackend.SLIRP4NETNS``, excludes the virtual slirp subnet (``slirp_cidr``, default
      ``10.0.2.0/24``) from ``10.0.0.0/8`` so the virtual gateway/DNS stay reachable while all other
      ``10.0.0.0/8`` addresses are unreachable.
    - For ``NetworkBackend.PASTA``, blocks all of ``10.0.0.0/8`` directly.
    """
    ipv4_cidrs: list[str] = ["169.254.169.254/32", "169.254.0.0/16"]
    if network_backend is NetworkBackend.SLIRP4NETNS:
        net10 = IPv4Network("10.0.0.0/8")
        slirp_net = IPv4Network(slirp_cidr)
        if slirp_net.subnet_of(net10):
            excluded = sorted(net10.address_exclude(slirp_net), key=lambda n: (int(n.network_address), n.prefixlen))
            ipv4_cidrs.extend(str(net) for net in excluded)
        else:
            ipv4_cidrs.append("10.0.0.0/8")
    else:
        ipv4_cidrs.append("10.0.0.0/8")

    ipv4_cidrs.extend(["172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"])
    ipv6_cidrs: tuple[str, ...] = ("fe80::/10", "fc00::/7")

    commands: list[list[str]] = [
        [ip_bin, "route", "replace", "unreachable", cidr] for cidr in ipv4_cidrs
    ]
    commands.extend(
        [ip_bin, "-6", "route", "replace", "unreachable", cidr] for cidr in ipv6_cidrs
    )
    return commands


def build_blocked_cidr_rule_commands(
    *,
    network_backend: NetworkBackend = NetworkBackend.PASTA,
    ip_bin: str = "ip",
    slirp_cidr: str = "10.0.2.0/24",
) -> list[list[str]]:
    """Return high-priority ``ip rule add ... unreachable`` commands defeating LPM on connected host subnets.

    Policy rules at pref 100..104 are evaluated BEFORE ``table main`` (pref 32766), so even if
    ``pasta --config-net`` copies a more specific RFC1918 connected route (e.g. ``172.17.0.0/16``)
    from the host, packets destined for private/metadata CIDRs are rejected immediately while public
    destinations still route via the default gateway in ``table main``.

    For ``SLIRP4NETNS``, inserts ``pref 90 to <slirp_cidr> lookup main`` first so slirp's virtual
    gateway and DNS (``10.0.2.2`` / ``10.0.2.3``) remain reachable.
    """
    commands: list[list[str]] = []
    if network_backend is NetworkBackend.SLIRP4NETNS:
        commands.append([ip_bin, "rule", "add", "pref", "90", "to", slirp_cidr, "lookup", "main"])
    commands.extend(
        [
            [ip_bin, "rule", "add", "pref", "100", "to", "169.254.0.0/16", "unreachable"],
            [ip_bin, "rule", "add", "pref", "101", "to", "172.16.0.0/12", "unreachable"],
            [ip_bin, "rule", "add", "pref", "102", "to", "192.168.0.0/16", "unreachable"],
            [ip_bin, "rule", "add", "pref", "103", "to", "100.64.0.0/10", "unreachable"],
            [ip_bin, "rule", "add", "pref", "104", "to", "10.0.0.0/8", "unreachable"],
        ]
    )
    return commands


def build_netns_egress_guard_script(
    *,
    network_backend: NetworkBackend = NetworkBackend.PASTA,
    ip_bin: str = "ip",
    slirp_cidr: str = "10.0.2.0/24",
    exec_args: bool = False,
) -> str:
    """Build a fail-closed POSIX ``sh -ec`` script installing IPv4 unreachable routes and LPM policy rules.

    - Requires ``ip_bin`` to exist (``command -v ... || exit 126``).
    - Applies every mandatory IPv4 ``ip route replace unreachable`` command WITHOUT silencing errors.
    - When ``CONFIG_IP_MULTIPLE_TABLES`` is available (``ip rule list`` succeeds), installs high-priority
      ``ip rule add pref ... unreachable`` rules to defeat Longest Prefix Match against host subnets;
      falls back cleanly to the already-applied IPv4 unreachable routes when multiple tables are absent.
    - Tolerates missing IPv6 kernel support only for ``ip -6 route replace unreachable`` commands.
    """
    quoted_ip = shlex.quote(ip_bin)
    route_cmds = build_blocked_cidr_route_commands(
        network_backend=network_backend,
        ip_bin=ip_bin,
        slirp_cidr=slirp_cidr,
    )
    rule_cmds = build_blocked_cidr_rule_commands(
        network_backend=network_backend,
        ip_bin=ip_bin,
        slirp_cidr=slirp_cidr,
    )

    lines: list[str] = [f"command -v {quoted_ip} >/dev/null 2>&1 || exit 126"]
    for cmd in route_cmds:
        if "-6" in cmd:
            continue
        lines.append(" ".join(shlex.quote(part) for part in cmd))

    if rule_cmds:
        quoted_rules = "; ".join(
            " ".join(shlex.quote(part) for part in cmd) for cmd in rule_cmds
        )
        lines.append(f"if {quoted_ip} rule list >/dev/null 2>&1; then {quoted_rules}; fi")

    for cmd in route_cmds:
        if "-6" not in cmd:
            continue
        lines.append(f"{' '.join(shlex.quote(part) for part in cmd)} 2>/dev/null || true")

    if exec_args:
        lines.append('exec "$@"')
    return "\n".join(lines)


def build_netns_egress_guard_prefix(
    inner_argv: Sequence[str],
    *,
    network_backend: NetworkBackend = NetworkBackend.PASTA,
    ip_bin: str = "ip",
    sh_bin: str = "/bin/sh",
) -> list[str]:
    """Wrap ``inner_argv`` in a fail-closed ``/bin/sh -ec`` bootstrap installing unreachable routes/rules then exec'ing ``$@``."""
    if not inner_argv:
        raise ValueError("inner_argv must contain at least one element")
    script = build_netns_egress_guard_script(
        network_backend=network_backend,
        ip_bin=ip_bin,
        exec_args=True,
    )
    return [sh_bin, "-ec", script, "_orin_netns_guard", *[str(part) for part in inner_argv]]


_SANDBOX_EGRESS_PROXY_WRAPPER_SCRIPT = """
import os
import signal
import socket
import subprocess
import sys
import threading

args = sys.argv[1:]
sep = args.index("--")
fwd_args = args[:sep]
child_argv = args[sep + 1:]

uds_path = None
target_tcp = None
idx = 0
while idx < len(fwd_args):
    flag = fwd_args[idx]
    if flag == "--uds":
        uds_path = fwd_args[idx + 1]
        idx += 2
    elif flag == "--target-tcp":
        h, p = fwd_args[idx + 1].rsplit(":", 1)
        target_tcp = (h, int(p))
        idx += 2
    else:
        idx += 1

stop_event = threading.Event()
lock = threading.Lock()
active = set()

listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
listener.bind(("127.0.0.1", 0))
listener.listen(32)
listener.settimeout(0.25)
listen_port = int(listener.getsockname()[1])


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
            if sys.platform.startswith("linux") and len(os.fsencode(uds_path)) > 96:
                _parent, _name = os.path.split(uds_path)
                _dir_fd = os.open(_parent or ".", os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0))
                try:
                    upstream.connect(f"/proc/self/fd/{_dir_fd}/{_name}")
                finally:
                    os.close(_dir_fd)
            else:
                upstream.connect(uds_path)
            upstream.settimeout(None)
        else:
            upstream = socket.create_connection(target_tcp, timeout=5.0)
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


threading.Thread(target=_accept_loop, daemon=True).start()

proxy_url = f"http://127.0.0.1:{listen_port}"
child_env = dict(os.environ)
for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    child_env[k] = proxy_url
child_env["NO_PROXY"] = "127.0.0.1,localhost"
child_env["no_proxy"] = "127.0.0.1,localhost"

child = subprocess.Popen(child_argv, env=child_env)


def _forward_sig(signum, _frame):
    try:
        child.terminate()
    except OSError:
        pass


for sig_name in ("SIGTERM", "SIGINT"):
    sig = getattr(signal, sig_name, None)
    if sig is not None:
        try:
            signal.signal(sig, _forward_sig)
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
    for sock in sockets_to_close:
        _close_quiet(sock)
""".strip()


def build_egress_proxy_wrapper_argv(
    inner_argv: Sequence[str],
    *,
    uds_path: str = "/run/orin/egress.sock",
    python_bin: str = "/usr/bin/python3",
) -> list[str]:
    """Wrap ``inner_argv`` in a stdlib-only loopback TCP -> UDS egress proxy forwarder."""
    if not inner_argv:
        raise ValueError("inner_argv must contain at least one element")
    return [
        python_bin,
        "-c",
        _SANDBOX_EGRESS_PROXY_WRAPPER_SCRIPT,
        "--uds",
        uds_path,
        "--",
        *[str(part) for part in inner_argv],
    ]


def build_slirp4netns_argv(
    target_pid: int,
    *,
    slirp_bin: str = "slirp4netns",
    ready_fd: int | None = None,
    tap_name: str = "tap0",
) -> list[str]:
    """Build ``slirp4netns`` argv with host loopback disabled, sandbox + seccomp enabled."""
    if target_pid <= 0:
        raise ValueError("target_pid must be a positive integer")
    argv = [
        slirp_bin,
        "--configure",
        "--mtu=65520",
        "--disable-host-loopback",
        "--enable-sandbox",
        "--enable-seccomp",
        "--cidr=10.0.2.0/24",
    ]
    if ready_fd is not None:
        argv.append(f"--ready-fd={int(ready_fd)}")
    argv.extend([str(int(target_pid)), tap_name])
    return argv


def _parse_authority(authority: str, default_port: int) -> tuple[str, int]:
    raw = authority.strip()
    if not raw:
        raise SandboxError("empty proxy target authority")
    if raw.startswith("["):
        end = raw.find("]")
        if end < 0:
            raise SandboxError("malformed IPv6 authority")
        host = raw[1:end]
        rest = raw[end + 1 :]
        if not rest:
            return host, default_port
        if rest.startswith(":"):
            return host, int(rest[1:])
        raise SandboxError("malformed IPv6 port")
    if ":" in raw:
        host, port_str = raw.rsplit(":", 1)
        return host, int(port_str)
    return raw, default_port


class ProfileEgressProxy:
    """Validating HTTP/HTTPS CONNECT egress proxy over UDS (or loopback TCP fallback on Windows).

    Resolves DNS once, checks every resolved IP against ``BLOCKED_CIDRS`` and global-routable
    rules, and connects directly to the validated IP to prevent DNS rebinding TOCTOU.
    """

    def __init__(
        self,
        *,
        socket_path: Path | None = None,
        extra_blocked_ports: Iterable[int] = (),
        resolver: Callable[[str], tuple[str, ...]] | None = None,
        connect_timeout: float = 10.0,
    ) -> None:
        self._socket_path = Path(socket_path) if socket_path is not None else None
        self._extra_blocked_ports = frozenset(int(p) for p in extra_blocked_ports if 1 <= int(p) <= 65535)
        self._resolver = resolver
        self._connect_timeout = float(connect_timeout)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._server: asyncio.AbstractServer | None = None
        self._port: int = 0
        self._uses_uds: bool = False
        self._ready = threading.Event()
        self._start_error: BaseException | None = None

    @property
    def uses_uds(self) -> bool:
        return self._uses_uds

    @property
    def socket_path(self) -> Path | None:
        return self._socket_path

    @property
    def port(self) -> int:
        return self._port

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._ready.clear()
        self._start_error = None
        self._thread = threading.Thread(target=self._run_loop, name="orin-sandbox-egress-proxy", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=10.0):
            raise SandboxError("ProfileEgressProxy failed to start in time")
        if self._start_error is not None:
            raise SandboxError(f"ProfileEgressProxy startup failed: {self._start_error}") from self._start_error

    def stop(self) -> None:
        loop = self._loop
        server = self._server
        if loop is not None and loop.is_running():
            async def _shutdown() -> None:
                if server is not None:
                    server.close()
                    await server.wait_closed()

            try:
                future = asyncio.run_coroutine_threadsafe(_shutdown(), loop)
                future.result(timeout=5.0)
            except Exception:  # noqa: BLE001
                pass
            loop.call_soon_threadsafe(loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        self._thread = None
        self._loop = None
        self._server = None
        self._port = 0
        if self._uses_uds and self._socket_path is not None:
            try:
                self._socket_path.unlink(missing_ok=True)
            except OSError:
                pass
        self._uses_uds = False

    def __enter__(self) -> "ProfileEgressProxy":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._bind_server())
        except BaseException as exc:  # noqa: BLE001
            self._start_error = exc
            self._ready.set()
            loop.close()
            return
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()

    async def _bind_server(self) -> None:
        if self._socket_path is not None and os.name != "nt" and hasattr(asyncio, "start_unix_server"):
            bound_sock = bind_unix_socket(
                self._socket_path,
                backlog=100,
                mode=0o600,
                nonblocking=True,
            )
            try:
                self._server = await asyncio.start_unix_server(self._handle_client, sock=bound_sock)
            except BaseException:
                try:
                    bound_sock.close()
                except OSError:
                    pass
                raise
            self._uses_uds = True
            return

        self._server = await asyncio.start_server(self._handle_client, host="127.0.0.1", port=0)
        sockets = self._server.sockets or ()
        if sockets:
            self._port = int(sockets[0].getsockname()[1])
        self._uses_uds = False

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        upstream_writer: asyncio.StreamWriter | None = None
        try:
            raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15.0)
        except Exception:  # noqa: BLE001
            writer.close()
            return

        try:
            head_text = raw_head.decode("iso-8859-1")
            lines = head_text.split("\r\n")
            if not lines:
                await self._write_error(writer, 400, "Bad Request")
                return
            parts = lines[0].split(" ")
            if len(parts) < 3:
                await self._write_error(writer, 400, "Bad Request")
                return
            method, target, version = parts[0].upper(), parts[1], parts[2]

            if method == "CONNECT":
                host, port = _parse_authority(target, 443)
                validated_ips = resolve_and_validate_egress(
                    host,
                    port,
                    extra_blocked_ports=self._extra_blocked_ports,
                    resolver=self._resolver,
                )
                upstream_reader, upstream_writer = await self._connect_first(validated_ips, port)
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                await self._pipe_bidirectional(reader, writer, upstream_reader, upstream_writer)
                return

            parsed = urlsplit(target)
            scheme = parsed.scheme.lower()
            if scheme not in {"http", "https"} or not parsed.hostname:
                await self._write_error(writer, 403, "Forbidden")
                return
            port = parsed.port or (443 if scheme == "https" else 80)
            validated_ips = resolve_and_validate_egress(
                parsed.hostname,
                port,
                extra_blocked_ports=self._extra_blocked_ports,
                resolver=self._resolver,
            )
            upstream_reader, upstream_writer = await self._connect_first(validated_ips, port)
            path = parsed.path or "/"
            if parsed.query:
                path = f"{path}?{parsed.query}"
            rebuilt_headers = [f"{method} {path} {version}"]
            for line in lines[1:]:
                if not line:
                    continue
                if line.lower().startswith("proxy-connection:"):
                    continue
                rebuilt_headers.append(line)
            upstream_writer.write(("\r\n".join(rebuilt_headers) + "\r\n\r\n").encode("iso-8859-1"))
            await upstream_writer.drain()
            await self._pipe_bidirectional(reader, writer, upstream_reader, upstream_writer)
        except SandboxError as exc:
            _LOGGER.debug("ProfileEgressProxy blocked destination: %s", exc)
            await self._write_error(writer, 403, "Forbidden")
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("ProfileEgressProxy error: %s", exc)
            await self._write_error(writer, 502, "Bad Gateway")
        finally:
            for stream in (upstream_writer, writer):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:  # noqa: BLE001
                        pass

    async def _connect_first(
        self,
        ips: tuple[str, ...],
        port: int,
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        last_error: BaseException | None = None
        for ip in ips:
            try:
                return await asyncio.wait_for(
                    asyncio.open_connection(ip, port),
                    timeout=self._connect_timeout,
                )
            except BaseException as exc:  # noqa: BLE001
                last_error = exc
        raise SandboxError(f"failed to connect to upstream: {last_error}")

    @staticmethod
    async def _write_error(writer: asyncio.StreamWriter, status: int, reason: str) -> None:
        try:
            writer.write(
                f"HTTP/1.1 {status} {reason}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode("ascii")
            )
            await writer.drain()
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    async def _pipe_bidirectional(
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        upstream_reader: asyncio.StreamReader,
        upstream_writer: asyncio.StreamWriter,
    ) -> None:
        async def _pump(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            try:
                while True:
                    chunk = await src.read(65536)
                    if not chunk:
                        break
                    dst.write(chunk)
                    await dst.drain()
            except Exception:  # noqa: BLE001
                pass
            finally:
                try:
                    if dst.can_write_eof():
                        dst.write_eof()
                except Exception:  # noqa: BLE001
                    pass

        await asyncio.gather(
            _pump(client_reader, upstream_writer),
            _pump(upstream_reader, client_writer),
            return_exceptions=True,
        )


__all__ = [
    "BLOCKED_CIDRS",
    "ProfileEgressProxy",
    "_SANDBOX_EGRESS_PROXY_WRAPPER_SCRIPT",
    "build_blocked_cidr_route_commands",
    "build_blocked_cidr_rule_commands",
    "build_egress_proxy_wrapper_argv",
    "build_netns_egress_guard_prefix",
    "build_netns_egress_guard_script",
    "build_pasta_argv",
    "build_pasta_wrapper_argv",
    "build_slirp4netns_argv",
    "detect_network_backend",
    "is_destination_allowed",
    "is_ip_allowed",
    "pasta_supports_flag",
    "resolve_and_validate_egress",
    "resolve_effective_network_backend",
]
