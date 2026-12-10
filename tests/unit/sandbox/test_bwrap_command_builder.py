"""Unit tests for sandbox layout, bwrap/podman command builders, network guard, and manager (WS1.4)."""
from __future__ import annotations

from pathlib import Path

import pytest

from agentos.installation.paths import OrinPaths
from agentos.sandbox.bwrap_backend import build_bwrap_argv
from agentos.sandbox.layout import (
    SANDBOX_CLI_CWD,
    SANDBOX_DEFAULT_PATH,
    SANDBOX_FILES,
    SANDBOX_HOME,
    SANDBOX_MCP_SOCKET,
    SANDBOX_WORKSPACES,
    build_sandbox_env,
    host_to_sandbox_path,
    provision_profile_layout,
)
from agentos.sandbox.manager import ProfileSandboxManager
from agentos.sandbox.models import (
    NetworkBackend,
    SandboxLimits,
    SandboxMode,
    SandboxPathEscapeError,
    SandboxSpawnSpec,
)
from agentos.sandbox.network_guard import (
    BLOCKED_CIDRS,
    build_pasta_argv,
    build_slirp4netns_argv,
    detect_network_backend,
    is_destination_allowed,
)
from agentos.sandbox.podman_backend import build_podman_argv


def _make_paths(tmp_path: Path) -> OrinPaths:
    return OrinPaths(
        config=tmp_path / "config",
        data=tmp_path / "data",
        logs=tmp_path / "logs",
        cache=tmp_path / "cache",
        run=tmp_path / "data" / "run",
    ).ensure()


def test_provision_profile_layout_creates_dirs_and_safe_gitconfig(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    layout = provision_profile_layout("alice", paths=paths)

    assert layout.user_id == "alice"
    assert layout.root == paths.data / "users" / "alice"
    for directory in (
        layout.home,
        layout.workspaces,
        layout.files,
        layout.tmp,
        layout.cli_cwd,
        layout.run,
        layout.mcp_sock_dir,
    ):
        assert directory.is_dir()

    gitconfig = layout.home / ".gitconfig"
    assert gitconfig.is_file()
    content = gitconfig.read_text(encoding="utf-8")
    assert "helper =" in content
    assert "osxkeychain" not in content
    assert "manager-core" not in content


def test_provision_profile_layout_rejects_traversal_user_id(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    with pytest.raises(SandboxPathEscapeError):
        provision_profile_layout("../bob", paths=paths)
    with pytest.raises(SandboxPathEscapeError):
        provision_profile_layout("alice/../../etc", paths=paths)


def test_host_to_sandbox_path_maps_profile_dirs_and_rejects_escapes(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    layout = provision_profile_layout("alice", paths=paths)
    other_layout = provision_profile_layout("bob", paths=paths)

    proj_dir = layout.workspaces / "demo" / "src"
    proj_dir.mkdir(parents=True)
    file_path = layout.files / "report.csv"
    home_cfg = layout.home / ".config" / "tool"
    cli_dir = layout.cli_cwd / "turn-1"

    assert host_to_sandbox_path(layout, proj_dir) == f"{SANDBOX_WORKSPACES}/demo/src"
    assert host_to_sandbox_path(layout, file_path) == f"{SANDBOX_FILES}/report.csv"
    assert host_to_sandbox_path(layout, home_cfg) == f"{SANDBOX_HOME}/.config/tool"
    assert host_to_sandbox_path(layout, cli_dir) == f"{SANDBOX_CLI_CWD}/turn-1"

    # Relative escape with ..
    with pytest.raises(SandboxPathEscapeError):
        host_to_sandbox_path(layout, layout.workspaces / ".." / ".." / "bob" / "workspaces")

    # Direct access to another user's profile
    with pytest.raises(SandboxPathEscapeError):
        host_to_sandbox_path(layout, other_layout.workspaces)

    # Host database and master key must be rejected
    with pytest.raises(SandboxPathEscapeError):
        host_to_sandbox_path(layout, paths.data / "orin.db")
    with pytest.raises(SandboxPathEscapeError):
        host_to_sandbox_path(layout, paths.config / "master.key")


def test_build_sandbox_env_strips_secrets_and_sets_isolated_xdg_paths() -> None:
    dirty_host_env = {
        "ORIN_MASTER_KEY": "super-secret-master-key",
        "ORIN_API_TOKEN": "tok-123",
        "AGENTOS_SECRET": "hidden",
        "APP_MASTER_KEY": "master",
        "DATABASE_URL": "postgresql://user:pass@localhost/orin",
        "OPENAI_API_KEY": "sk-live-secret-12345678901234567890",
        "ANTHROPIC_API_KEY": "sk-ant-api03-secret-12345678901234567890",
        "MY_CUSTOM_TOKEN": "ghp_123456789012345678901234567890123456",
        "HOME": "/root",
        "PATH": "/host/custom/bin:/usr/bin",
        "SSH_AUTH_SOCK": "/tmp/host-ssh.sock",
        "TERM": "xterm-256color",
    }
    clean = build_sandbox_env({"LANG": "en_US.UTF-8"}, host_env=dirty_host_env)

    assert clean["HOME"] == SANDBOX_HOME
    assert clean["XDG_CONFIG_HOME"] == f"{SANDBOX_HOME}/.config"
    assert clean["XDG_DATA_HOME"] == f"{SANDBOX_HOME}/.local/share"
    assert clean["XDG_CACHE_HOME"] == f"{SANDBOX_HOME}/.cache"
    assert clean["TMPDIR"] == "/tmp"
    assert clean["PATH"] == SANDBOX_DEFAULT_PATH
    assert clean["LANG"] == "en_US.UTF-8"
    assert clean["TERM"] == "xterm-256color"

    for leaked in (
        "ORIN_MASTER_KEY",
        "ORIN_API_TOKEN",
        "AGENTOS_SECRET",
        "APP_MASTER_KEY",
        "DATABASE_URL",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "MY_CUSTOM_TOKEN",
        "SSH_AUTH_SOCK",
    ):
        assert leaked not in clean


def test_build_bwrap_argv_enforces_namespaces_mounts_clearenv_and_limits(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    layout = provision_profile_layout("alice", paths=paths)
    provision_profile_layout("bob", paths=paths)
    (paths.data / "orin.db").write_text("db", encoding="utf-8")
    (paths.config / "master.key").write_text("key", encoding="utf-8")

    project_dir = layout.workspaces / "app"
    project_dir.mkdir(parents=True)
    mcp_sock = layout.run / "mcp-turn1.sock"
    mcp_sock.write_text("", encoding="utf-8")

    spec = SandboxSpawnSpec(
        user_id="alice",
        argv=("python3", "-c", "print('ok')"),
        cwd_host=project_dir,
        env={
            "TERM": "xterm-256color",
            "OPENAI_API_KEY": "sk-ant-should-be-stripped-1234567890",
            "ORIN_MASTER_KEY": "must-never-appear",
        },
        limits=SandboxLimits(
            memory_max_bytes=2 * 1024**3,
            cpu_quota_percent=150,
            tasks_max=128,
            nofile_limit=512,
        ),
        mount_mcp_socket_host=mcp_sock,
    )

    existing_sys = {
        "/usr",
        "/bin",
        "/sbin",
        "/lib",
        "/lib64",
        "/etc/resolv.conf",
        "/etc/ssl",
        "/etc/ca-certificates",
        "/opt/orin-toolchains",
    }

    argv = build_bwrap_argv(
        layout,
        spec,
        existing_host_paths=lambda p: p in existing_sys,
        systemd_run="/usr/bin/systemd-run",
        prlimit="/usr/bin/prlimit",
        bwrap_bin="/usr/bin/bwrap",
    )

    # Resource wrappers
    assert argv[0] == "/usr/bin/systemd-run"
    assert "--user" in argv
    assert "--scope" in argv
    assert f"MemoryMax={2 * 1024**3}" in argv
    assert "TasksMax=128" in argv
    assert "CPUQuota=150%" in argv
    assert "/usr/bin/prlimit" in argv
    assert "--nproc=128" in argv
    assert "--nofile=512" in argv

    # Core bwrap isolation flags
    for required_flag in (
        "/usr/bin/bwrap",
        "--unshare-user",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-net",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
    ):
        assert required_flag in argv

    joined = " ".join(argv)
    # System RO binds present
    assert "--ro-bind /usr /usr" in joined
    assert "--ro-bind /etc/ssl /etc/ssl" in joined
    assert "--ro-bind /opt/orin-toolchains /opt/orin-toolchains" in joined
    assert "--proc /proc" in joined
    assert "--dev /dev" in joined
    assert "--tmpfs /tmp" in joined

    # Profile mounts present
    assert f"--bind {layout.home} {SANDBOX_HOME}" in joined
    assert f"--bind {layout.workspaces} {SANDBOX_WORKSPACES}" in joined
    assert f"--bind {layout.files} {SANDBOX_FILES}" in joined
    assert f"--bind {layout.cli_cwd} {SANDBOX_CLI_CWD}" in joined
    assert f"--bind {mcp_sock} {SANDBOX_MCP_SOCKET}" in joined
    assert f"--chdir {SANDBOX_WORKSPACES}/app" in joined

    # Forbidden host paths and secrets must NEVER appear in argv
    assert "orin.db" not in joined
    assert "master.key" not in joined
    assert str(paths.data / "users" / "bob") not in joined
    assert "OPENAI_API_KEY" not in joined
    assert "ORIN_MASTER_KEY" not in joined
    assert "must-never-appear" not in joined
    assert f"--setenv HOME {SANDBOX_HOME}" in joined
    assert argv[-3:] == ["python3", "-c", "print('ok')"]


def test_build_bwrap_argv_rejects_cwd_and_socket_escape(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    layout = provision_profile_layout("alice", paths=paths)
    other = provision_profile_layout("bob", paths=paths)

    escaped_cwd_spec = SandboxSpawnSpec(
        user_id="alice",
        argv=("ls",),
        cwd_host=layout.workspaces / ".." / ".." / "bob" / "workspaces",
    )
    with pytest.raises(SandboxPathEscapeError):
        build_bwrap_argv(layout, escaped_cwd_spec, existing_host_paths=lambda _: False)

    escaped_sock_spec = SandboxSpawnSpec(
        user_id="alice",
        argv=("ls",),
        mount_mcp_socket_host=other.run / "mcp.sock",
    )
    with pytest.raises(SandboxPathEscapeError):
        build_bwrap_argv(layout, escaped_sock_spec, existing_host_paths=lambda _: False)


def test_build_podman_argv_hardens_rootless_container(tmp_path: Path) -> None:
    from agentos.sandbox.network_guard import _SANDBOX_EGRESS_PROXY_WRAPPER_SCRIPT
    from agentos.sandbox.podman_backend import PodmanSandboxBackend, _PODMAN_EGRESS_SOCKET

    paths = _make_paths(tmp_path)
    layout = provision_profile_layout("alice", paths=paths)
    spec = SandboxSpawnSpec(
        user_id="alice",
        argv=("pytest", "-q"),
        cwd_host=layout.workspaces,
        env={"OPENAI_API_KEY": "sk-secret-12345678901234567890", "TERM": "xterm"},
        limits=SandboxLimits(memory_max_bytes=2 * 1024**3, cpu_quota_percent=150, tasks_max=200),
    )

    # RT1-03: Podman uses --cap-drop=ALL, so it ALWAYS enforces --network=none regardless of host pasta/slirp.
    egress_sock = layout.run / "egress-podman.sock"
    egress_sock.write_text("", encoding="utf-8")
    argv_pasta = build_podman_argv(
        layout,
        spec,
        network_backend=NetworkBackend.PASTA,
        egress_socket_host=egress_sock,
    )
    joined = " ".join(argv_pasta)
    assert argv_pasta[0] == "podman"
    assert "run" in argv_pasta
    assert "--network=none" in argv_pasta
    assert not any(arg.startswith("--network=pasta") for arg in argv_pasta)
    assert f"{egress_sock}:{_PODMAN_EGRESS_SOCKET}:rw" in joined
    assert _SANDBOX_EGRESS_PROXY_WRAPPER_SCRIPT in argv_pasta
    assert "--uds" in argv_pasta and _PODMAN_EGRESS_SOCKET in argv_pasta
    assert "--add-host" in argv_pasta
    assert "metadata.google.internal:0.0.0.0" in argv_pasta
    assert "--cap-drop=ALL" in argv_pasta
    assert "--security-opt=no-new-privileges" in argv_pasta
    assert "--pids-limit" in argv_pasta and "200" in argv_pasta
    assert "--memory" in argv_pasta and str(2 * 1024**3) in argv_pasta
    assert "--cpus" in argv_pasta and "1.50" in argv_pasta
    assert "orin-sbx-" in joined
    assert f"{layout.workspaces}:{SANDBOX_WORKSPACES}:rw" in joined
    assert f"{layout.home}:{SANDBOX_HOME}:rw" in joined
    assert "OPENAI_API_KEY" not in joined
    assert "orin.db" not in joined

    argv_slirp = build_podman_argv(layout, spec, network_backend=NetworkBackend.SLIRP4NETNS)
    assert "--network=none" in argv_slirp
    assert not any(arg.startswith("--network=slirp4netns") for arg in argv_slirp)

    spec_nonet = SandboxSpawnSpec(user_id="alice", argv=("ls",), allow_network=False)
    argv_nonet = build_podman_argv(layout, spec_nonet)
    assert "--network=none" in argv_nonet

    backend = PodmanSandboxBackend(
        which=lambda b: f"/usr/bin/{b}" if b in {"podman", "pasta", "slirp4netns"} else None
    )
    assert backend.network_backend() is NetworkBackend.UNSHARE_PROXY


def test_network_backend_detection_and_command_builders() -> None:
    assert detect_network_backend(which=lambda b: f"/usr/bin/{b}" if b in {"pasta", "slirp4netns"} else None) is NetworkBackend.PASTA
    assert detect_network_backend(which=lambda b: f"/usr/bin/{b}" if b == "slirp4netns" else None) is NetworkBackend.SLIRP4NETNS
    assert detect_network_backend(which=lambda _: None) is NetworkBackend.UNSHARE_PROXY

    pasta_cmd = build_pasta_argv(4321)
    assert pasta_cmd[0] == "pasta"
    assert "--config-net" in pasta_cmd
    assert "--no-map-gw" in pasta_cmd
    assert "4321" in pasta_cmd

    slirp_cmd = build_slirp4netns_argv(4321)
    assert slirp_cmd[0] == "slirp4netns"
    assert "--configure" in slirp_cmd
    assert "--mtu=65520" in slirp_cmd
    assert "--disable-host-loopback" in slirp_cmd
    assert "--enable-sandbox" in slirp_cmd
    assert "--enable-seccomp" in slirp_cmd
    assert "--cidr=10.0.2.0/24" in slirp_cmd
    assert "4321" in slirp_cmd


def test_is_destination_allowed_blocks_private_loopback_metadata_and_allows_public() -> None:
    for cidr in (
        "127.0.0.0/8",
        "::1/128",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
        "100.64.0.0/10",
        "fe80::/10",
        "fc00::/7",
    ):
        assert cidr in BLOCKED_CIDRS

    blocked_targets = [
        "127.0.0.1",
        "127.1",
        "2130706433",
        "10.0.0.1",
        "172.16.0.1",
        "172.31.255.254",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "::1",
        "fe80::1",
        "fc00::1",
        "fd12:3456::1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "localhost",
        "api.localhost",
        "printer.local",
        "metadata.google.internal",
        "service.internal",
        "router.lan",
    ]
    for target in blocked_targets:
        assert is_destination_allowed(target) is False, f"expected {target!r} to be blocked"

    allowed_targets = [
        "1.1.1.1",
        "8.8.8.8",
        "93.184.216.34",
        "2606:4700:4700::1111",
        "github.com",
        "pypi.org",
    ]
    for target in allowed_targets:
        assert is_destination_allowed(target) is True, f"expected {target!r} to be allowed"


def test_manager_self_test_returns_graceful_failure_when_backend_unavailable(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    manager = ProfileSandboxManager(
        mode=SandboxMode.NONE,
        paths=paths,
        which=lambda _: None,
    )
    result = manager.self_test(backend_port=49200)
    assert result.ok is False
    assert result.mode is SandboxMode.NONE
    assert result.diagnostics
    assert result.remediation


def test_manager_prepare_spawn_and_mode_resolution(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    bwrap_mgr = ProfileSandboxManager(
        mode="auto",
        paths=paths,
        platform="linux",
        which=lambda b: f"/usr/bin/{b}" if b in {"bwrap", "pasta", "prlimit"} else None,
    )
    assert bwrap_mgr.mode is SandboxMode.BWRAP
    assert bwrap_mgr.network_backend is NetworkBackend.PASTA

    runner = bwrap_mgr.for_user("charlie")
    prepared = runner.prepare_spawn(["echo", "hello"], cwd_host=runner.layout.workspaces)
    assert prepared.mode is SandboxMode.BWRAP
    assert prepared.cwd_sandbox == SANDBOX_WORKSPACES
    # With PASTA + allow_network=True, pasta wraps bwrap outside (no --unshare-net on bwrap).
    assert prepared.argv[0] == "/usr/bin/pasta"
    assert "--config-net" in prepared.argv
    assert "--no-map-gw" in prepared.argv
    for flag in ("-t", "-u", "-T", "-U"):
        idx = prepared.argv.index(flag)
        assert prepared.argv[idx + 1] == "none"
    assert "--unshare-net" not in prepared.argv
    assert prepared.argv[-2:] == ["echo", "hello"]

    # With allow_network=False, bwrap uses --unshare-net directly without pasta.
    prepared_offline = runner.prepare_spawn(
        ["echo", "hello"],
        cwd_host=runner.layout.workspaces,
        allow_network=False,
    )
    # prlimit runs inside the sandbox (after bwrap's "--"), never in front of bwrap.
    assert prepared_offline.argv[0] == "/usr/bin/bwrap"
    assert prepared_offline.argv.index("/usr/bin/prlimit") > prepared_offline.argv.index("--")
    assert "--unshare-net" in prepared_offline.argv
    assert prepared_offline.argv[-2:] == ["echo", "hello"]

    podman_mgr = ProfileSandboxManager(
        mode="podman",
        paths=paths,
        platform="linux",
        which=lambda b: f"/usr/bin/{b}" if b in {"podman", "slirp4netns"} else None,
    )
    assert podman_mgr.mode is SandboxMode.PODMAN
    assert podman_mgr.network_backend is NetworkBackend.UNSHARE_PROXY
    podman_prepared = podman_mgr.for_user("charlie").prepare_spawn(["python3", "-V"])
    assert "--network=none" in podman_prepared.argv


def test_profile_egress_proxy_rejects_loopback_and_metadata_with_403() -> None:
    import socket as _socket

    from agentos.sandbox.network_guard import ProfileEgressProxy

    with ProfileEgressProxy() as proxy:
        assert proxy.port > 0
        for request_line in (
            b"CONNECT 127.0.0.1:49200 HTTP/1.1\r\nHost: 127.0.0.1:49200\r\n\r\n",
            b"CONNECT 169.254.169.254:80 HTTP/1.1\r\nHost: 169.254.169.254:80\r\n\r\n",
            b"GET http://metadata.google.internal/computeMetadata/v1/ HTTP/1.1\r\nHost: metadata.google.internal\r\n\r\n",
            b"CONNECT 10.0.0.5:5432 HTTP/1.1\r\nHost: 10.0.0.5:5432\r\n\r\n",
        ):
            with _socket.create_connection(("127.0.0.1", proxy.port), timeout=3) as client:
                client.sendall(request_line)
                response = client.recv(1024).decode("iso-8859-1")
            assert response.startswith("HTTP/1.1 403 Forbidden"), f"unexpected proxy response: {response!r}"


def test_podman_concurrent_invocations_generate_unique_container_names(tmp_path: Path) -> None:
    """RT1-10: concurrent Podman invocations for the same user must never collide on --name."""
    import hashlib

    paths = _make_paths(tmp_path)
    layout = provision_profile_layout("alice", paths=paths)
    spec = SandboxSpawnSpec(user_id="alice", argv=("echo", "hi"))

    argv1 = build_podman_argv(layout, spec, network_backend=NetworkBackend.PASTA)
    argv2 = build_podman_argv(layout, spec, network_backend=NetworkBackend.PASTA)

    name1 = argv1[argv1.index("--name") + 1]
    name2 = argv2[argv2.index("--name") + 1]
    expected_prefix = f"orin-sbx-{hashlib.sha256(b'alice').hexdigest()[:12]}-"

    assert name1.startswith(expected_prefix)
    assert name2.startswith(expected_prefix)
    assert name1 != name2


def test_blocked_cidr_route_commands_cover_metadata_and_rfc1918_per_backend() -> None:
    """RT1-03: netns unreachable route commands block metadata + RFC1918/ULA while preserving slirp subnet."""
    from ipaddress import IPv4Address, IPv4Network

    from agentos.sandbox.network_guard import build_blocked_cidr_route_commands

    pasta_cmds = build_blocked_cidr_route_commands(network_backend=NetworkBackend.PASTA)
    pasta_cidrs = {cmd[-1] for cmd in pasta_cmds}
    for required in (
        "169.254.169.254/32",
        "169.254.0.0/16",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "fe80::/10",
        "fc00::/7",
    ):
        assert required in pasta_cidrs

    slirp_cmds = build_blocked_cidr_route_commands(network_backend=NetworkBackend.SLIRP4NETNS)
    slirp_cidrs = [cmd[-1] for cmd in slirp_cmds]
    assert "169.254.169.254/32" in slirp_cidrs
    assert "169.254.0.0/16" in slirp_cidrs
    assert "172.16.0.0/12" in slirp_cidrs
    assert "192.168.0.0/16" in slirp_cidrs
    assert "100.64.0.0/10" in slirp_cidrs
    assert "fe80::/10" in slirp_cidrs
    assert "fc00::/7" in slirp_cidrs
    assert "10.0.0.0/8" not in slirp_cidrs

    ipv4_slirp_nets = [IPv4Network(c) for c in slirp_cidrs if ":" not in c]
    # Slirp virtual gateway 10.0.2.2 and DNS 10.0.2.3 must NOT be blocked by the excluded 10/8 routes.
    assert not any(IPv4Address("10.0.2.2") in net for net in ipv4_slirp_nets)
    assert not any(IPv4Address("10.0.2.3") in net for net in ipv4_slirp_nets)
    # Other 10/8 addresses and metadata MUST be blocked.
    for blocked_ip in ("10.0.0.1", "10.0.1.5", "10.0.3.1", "10.255.255.1", "169.254.169.254"):
        assert any(IPv4Address(blocked_ip) in net for net in ipv4_slirp_nets), f"{blocked_ip} not covered"


def test_bwrap_argv_wiring_for_pasta_slirp4netns_and_unshare_proxy(tmp_path: Path) -> None:
    """RT1-02 + RT1-03: verify deterministic wiring for all three network backends."""
    from agentos.sandbox.bwrap_backend import SANDBOX_EGRESS_SOCKET
    from agentos.sandbox.network_guard import _SANDBOX_EGRESS_PROXY_WRAPPER_SCRIPT

    paths = _make_paths(tmp_path)
    layout = provision_profile_layout("alice", paths=paths)
    spec = SandboxSpawnSpec(user_id="alice", argv=("curl", "https://example.com"), allow_network=True)

    # 1. PASTA wraps bwrap outside, removes --unshare-net, installs fail-closed unreachable routes + LPM rules before bwrap.
    pasta_argv = build_bwrap_argv(
        layout,
        spec,
        existing_host_paths=lambda p: p == "/usr",
        bwrap_bin="/usr/bin/bwrap",
        prlimit="/usr/bin/prlimit",
        network_backend=NetworkBackend.PASTA,
        pasta_bin="/usr/bin/pasta",
    )
    assert pasta_argv[0] == "/usr/bin/pasta"
    assert "--config-net" in pasta_argv
    assert "--no-map-gw" in pasta_argv
    for flag in ("-t", "-u", "-T", "-U"):
        idx = pasta_argv.index(flag)
        assert pasta_argv[idx + 1] == "none"
    assert "--unshare-net" not in pasta_argv
    assert "/usr/bin/bwrap" in pasta_argv
    assert pasta_argv.index("/usr/bin/pasta") < pasta_argv.index("/usr/bin/bwrap")
    assert "-ec" in pasta_argv
    guard_script = pasta_argv[pasta_argv.index("-ec") + 1]
    assert "command -v ip >/dev/null 2>&1 || exit 126" in guard_script
    assert "ip route replace unreachable 169.254.169.254/32" in guard_script
    assert "169.254.169.254/32 2>/dev/null || true" not in guard_script
    assert "ip rule add pref 100 to 169.254.0.0/16 unreachable" in guard_script
    assert "ip rule add pref 101 to 172.16.0.0/12 unreachable" in guard_script
    assert "ip rule add pref 102 to 192.168.0.0/16 unreachable" in guard_script
    assert "ip rule add pref 103 to 100.64.0.0/10 unreachable" in guard_script
    assert "ip rule add pref 104 to 10.0.0.0/8 unreachable" in guard_script

    # 2. SLIRP4NETNS keeps --unshare-net, wires --info-fd / --block-fd directly on bwrap, puts prlimit inside,
    #    and delegates egress route installation to host-side nsenter (NOT inside unprivileged bwrap).
    slirp_argv = build_bwrap_argv(
        layout,
        spec,
        existing_host_paths=lambda p: p == "/usr",
        bwrap_bin="/usr/bin/bwrap",
        prlimit="/usr/bin/prlimit",
        network_backend=NetworkBackend.SLIRP4NETNS,
        info_fd=11,
        block_fd=12,
    )
    assert slirp_argv[0] == "/usr/bin/bwrap"
    assert "--unshare-net" in slirp_argv
    assert "--info-fd" in slirp_argv and slirp_argv[slirp_argv.index("--info-fd") + 1] == "11"
    assert "--block-fd" in slirp_argv and slirp_argv[slirp_argv.index("--block-fd") + 1] == "12"
    # prlimit must come AFTER bwrap's "--" separator, not wrap bwrap itself.
    assert slirp_argv.index("/usr/bin/prlimit") > slirp_argv.index("--")
    assert not any("ip route replace" in part for part in slirp_argv)

    # 3. UNSHARE_PROXY mounts /run/orin/egress.sock and wraps inner command in 100% stdlib proxy script.
    egress_sock = layout.run / "egress-test.sock"
    egress_sock.write_text("", encoding="utf-8")
    proxy_argv = build_bwrap_argv(
        layout,
        spec,
        existing_host_paths=lambda p: p in {"/usr", "/usr/bin/python3"},
        bwrap_bin="/usr/bin/bwrap",
        network_backend=NetworkBackend.UNSHARE_PROXY,
        egress_socket_host=egress_sock,
    )
    assert "--unshare-net" in proxy_argv
    joined_proxy = " ".join(proxy_argv)
    assert f"--bind {egress_sock} {SANDBOX_EGRESS_SOCKET}" in joined_proxy
    assert "/usr/bin/python3" in proxy_argv
    assert "agentos" not in _SANDBOX_EGRESS_PROXY_WRAPPER_SCRIPT
    assert "HTTP_PROXY" in _SANDBOX_EGRESS_PROXY_WRAPPER_SCRIPT
    assert "HTTPS_PROXY" in _SANDBOX_EGRESS_PROXY_WRAPPER_SCRIPT
    assert "NO_PROXY" in _SANDBOX_EGRESS_PROXY_WRAPPER_SCRIPT


def test_egress_proxy_wrapper_script_runs_in_isolated_python_without_agentos() -> None:
    """RT1-02: prove _SANDBOX_EGRESS_PROXY_WRAPPER_SCRIPT runs under python -I without agentos."""
    import json
    import subprocess
    import sys

    from agentos.sandbox.network_guard import ProfileEgressProxy, _SANDBOX_EGRESS_PROXY_WRAPPER_SCRIPT

    assert "agentos" not in _SANDBOX_EGRESS_PROXY_WRAPPER_SCRIPT

    child_probe = (
        "import json, os, socket\n"
        "try:\n"
        "    import agentos  # noqa: F401\n"
        "    has_agentos = True\n"
        "except ModuleNotFoundError:\n"
        "    has_agentos = False\n"
        "http_proxy = os.environ.get('HTTP_PROXY', '')\n"
        "https_proxy = os.environ.get('HTTPS_PROXY', '')\n"
        "no_proxy = os.environ.get('NO_PROXY', '')\n"
        "port = int(http_proxy.rsplit(':', 1)[1])\n"
        "with socket.create_connection(('127.0.0.1', port), timeout=3) as s:\n"
        "    s.sendall(b'CONNECT 169.254.169.254:80 HTTP/1.1\\r\\nHost: 169.254.169.254:80\\r\\n\\r\\n')\n"
        "    resp = s.recv(512).decode('iso-8859-1')\n"
        "print(json.dumps({'has_agentos': has_agentos, 'http_proxy': http_proxy, "
        "'https_proxy': https_proxy, 'no_proxy': no_proxy, 'status': resp.splitlines()[0]}))\n"
    )
    with ProfileEgressProxy() as proxy:
        completed = subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-c",
                _SANDBOX_EGRESS_PROXY_WRAPPER_SCRIPT,
                "--target-tcp",
                f"127.0.0.1:{proxy.port}",
                "--",
                sys.executable,
                "-I",
                "-S",
                "-c",
                child_probe,
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout.strip())
    assert payload["has_agentos"] is False
    assert payload["http_proxy"].startswith("http://127.0.0.1:")
    assert payload["https_proxy"] == payload["http_proxy"]
    assert payload["no_proxy"] == "127.0.0.1,localhost"
    assert payload["status"].startswith("HTTP/1.1 403")


def test_self_test_uses_system_python_and_allow_network_true(tmp_path: Path) -> None:
    """RT1-02 + RT1-03: self_test() must never use sys.executable and must test with allow_network=True."""
    import json
    import sys

    paths = _make_paths(tmp_path)
    manager = ProfileSandboxManager(
        mode=SandboxMode.BWRAP,
        paths=paths,
        platform="linux",
        which=lambda b: f"/usr/bin/{b}" if b in {"bwrap", "pasta"} else None,
    )

    captured: list[SandboxSpawnSpec] = []

    class _FakeSelfTestProc:
        returncode = 0

        def communicate(self, timeout=None):
            payload = {
                "checks": {
                    "sentinel_isolated": True,
                    "host_loopback_blocked": True,
                    "metadata_blocked": True,
                    "workspace_rw": True,
                },
                "details": {
                    "sentinel_isolated": "FileNotFoundError",
                    "host_loopback_blocked": "49200:ConnectionRefusedError",
                    "metadata_blocked": "OSError",
                    "workspace_rw": "ok",
                },
            }
            return json.dumps(payload), ""

        def kill(self):
            return None

    def _fake_spawn(layout, spec, **kwargs):
        captured.append(spec)
        return _FakeSelfTestProc()

    manager._bwrap.spawn = _fake_spawn  # type: ignore[method-assign]
    result = manager.self_test(backend_port=49200)
    assert result.ok is True
    assert len(captured) == 1
    spec = captured[0]
    assert spec.allow_network is True
    assert spec.argv[0] != sys.executable
    assert spec.argv[0] in {"/usr/bin/python3", "python3"} or spec.argv[0].startswith(("/usr/bin/", "/bin/"))


def test_bwrap_slirp4netns_sync_handshake_and_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RT1-02 + RT1-03: slirp4netns syncs via --info-fd/--ready-fd, installs routes via host nsenter before --block-fd, and fails closed."""
    import os
    import subprocess as _sp

    from agentos.sandbox.bwrap_backend import BwrapSandboxBackend
    from agentos.sandbox.models import SandboxError
    from agentos.sandbox.network_guard import resolve_effective_network_backend

    paths = _make_paths(tmp_path)
    layout = provision_profile_layout("alice", paths=paths)
    spec = SandboxSpawnSpec(user_id="alice", argv=("echo", "hi"), allow_network=True)

    # 0. Without nsenter on PATH, SLIRP4NETNS deterministically falls back to UNSHARE_PROXY.
    assert (
        resolve_effective_network_backend(
            which=lambda b: f"/usr/bin/{b}" if b in {"bwrap", "slirp4netns"} else None
        )
        is NetworkBackend.UNSHARE_PROXY
    )
    backend_no_nsenter = BwrapSandboxBackend(
        which=lambda b: f"/usr/bin/{b}" if b in {"bwrap", "slirp4netns", "prlimit"} else None,
        existing_host_paths=lambda p: p == "/usr",
    )
    assert backend_no_nsenter.network_backend() is NetworkBackend.UNSHARE_PROXY

    backend = BwrapSandboxBackend(
        which=lambda b: f"/usr/bin/{b}" if b in {"bwrap", "slirp4netns", "nsenter", "ip", "prlimit"} else None,
        existing_host_paths=lambda p: p == "/usr",
    )
    assert backend.network_backend() is NetworkBackend.SLIRP4NETNS

    # 1. Fail-closed when slirp4netns exits before signaling ready-fd.
    killed_bwrap: list[bool] = []

    class _MockBwrapProc:
        def __init__(self, argv: list[str]) -> None:
            self.pid = 11111
            self._rc: int | None = None
            info_fd = int(argv[argv.index("--info-fd") + 1])
            os.write(info_fd, b'{"child-pid": 22222}')

        def poll(self) -> int | None:
            return self._rc

        def kill(self) -> None:
            killed_bwrap.append(True)
            self._rc = -9

        def wait(self, timeout: float | None = None) -> int:
            self._rc = 0 if self._rc is None else self._rc
            return self._rc

    class _FailingSlirpProc:
        def __init__(self, argv: list[str]) -> None:
            self.pid = 33333
            self.argv = argv
            import io as _io

            self.stderr = _io.BytesIO(b"slirp4netns: permission denied\n")

        def poll(self) -> int:
            return 1

        def kill(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            return 1

    slirp_seen_argv: list[list[str]] = []

    def _fake_popen_fail(argv: list[str], **kwargs):
        if argv[0] == "/usr/bin/bwrap":
            return _MockBwrapProc(argv)
        slirp_seen_argv.append(list(argv))
        return _FailingSlirpProc(argv)

    monkeypatch.setattr(_sp, "Popen", _fake_popen_fail)
    monkeypatch.setattr(
        "agentos.sandbox.bwrap_backend._read_pipe_with_timeout",
        lambda fd, **kw: os.read(fd, 4096) if kw.get("until_eof") else b"",
    )
    with pytest.raises(SandboxError, match="slirp4netns failed"):
        backend.spawn(layout, spec)
    assert killed_bwrap == [True]
    assert slirp_seen_argv and "22222" in slirp_seen_argv[0]
    assert any(flag.startswith("--ready-fd=") for flag in slirp_seen_argv[0])

    # 2. Fail-closed when nsenter returns non-zero (must kill bwrap and slirp4netns, never release block_fd).
    killed_bwrap_nsenter: list[bool] = []
    killed_slirp_nsenter: list[bool] = []

    class _MockBwrapNsenterFail:
        def __init__(self, argv: list[str]) -> None:
            self.pid = 77771
            self._rc: int | None = None
            info_fd = int(argv[argv.index("--info-fd") + 1])
            os.write(info_fd, b'{"child-pid": 77772}')

        def poll(self) -> int | None:
            return self._rc

        def kill(self) -> None:
            killed_bwrap_nsenter.append(True)
            self._rc = -9

        def wait(self, timeout: float | None = None) -> int:
            return self._rc or 0

    class _OkSlirpForNsenterFail:
        def __init__(self, argv: list[str]) -> None:
            self.pid = 77773
            self._rc: int | None = None
            import io as _io

            self.stderr = _io.BytesIO(b"")
            ready_flag = next(a for a in argv if a.startswith("--ready-fd="))
            os.write(int(ready_flag.split("=", 1)[1]), b"1")

        def poll(self) -> int | None:
            return self._rc

        def kill(self) -> None:
            killed_slirp_nsenter.append(True)
            self._rc = -9

        def wait(self, timeout: float | None = None) -> int:
            return self._rc or 0

    monkeypatch.setattr(
        _sp,
        "Popen",
        lambda argv, **kw: _MockBwrapNsenterFail(argv) if argv[0] == "/usr/bin/bwrap" else _OkSlirpForNsenterFail(argv),
    )
    monkeypatch.setattr(
        "agentos.sandbox.bwrap_backend._read_pipe_with_timeout",
        lambda fd, **kw: os.read(fd, 4096),
    )
    monkeypatch.setattr(
        _sp,
        "run",
        lambda argv, **kw: _sp.CompletedProcess(argv, 126, stdout="", stderr="ip: command not found"),
    )
    with pytest.raises(SandboxError, match="nsenter failed"):
        backend.spawn(layout, spec)
    assert killed_bwrap_nsenter == [True]
    assert killed_slirp_nsenter == [True]

    # 3. Success path: bwrap reports child-pid, slirp signals ready, host nsenter installs routes/rules while
    #    block-fd is still held, then block-fd is released and cleanup terminates slirp.
    slirp_terminated: list[bool] = []
    child_block_fds: list[int] = []
    nsenter_calls: list[list[str]] = []

    class _MockBwrapOk:
        def __init__(self, argv: list[str]) -> None:
            self.pid = 44444
            self._rc: int | None = None
            info_fd = int(argv[argv.index("--info-fd") + 1])
            block_fd = int(argv[argv.index("--block-fd") + 1])
            # Dup block_fd to simulate a child process holding the read end across parent close.
            child_block_fds.append(os.dup(block_fd))
            os.write(info_fd, b'{"child-pid": 55555}')

        def poll(self) -> int | None:
            return self._rc

        def kill(self) -> None:
            self._rc = -9

        def wait(self, timeout: float | None = None) -> int:
            self._rc = 0
            return 0

    class _OkSlirpProc:
        def __init__(self, argv: list[str]) -> None:
            self.pid = 66666
            self._rc: int | None = None
            import io as _io

            self.stderr = _io.BytesIO(b"")
            ready_flag = next(a for a in argv if a.startswith("--ready-fd="))
            ready_fd = int(ready_flag.split("=", 1)[1])
            os.write(ready_fd, b"1")

        def poll(self) -> int | None:
            return self._rc

        def terminate(self) -> None:
            slirp_terminated.append(True)
            self._rc = -15

        def kill(self) -> None:
            self._rc = -9

        def wait(self, timeout: float | None = None) -> int:
            return self._rc or 0

    def _fake_popen_ok(argv: list[str], **kwargs):
        if argv[0] == "/usr/bin/bwrap":
            return _MockBwrapOk(argv)
        return _OkSlirpProc(argv)

    def _fake_nsenter_ok(argv: list[str], **kwargs):
        nsenter_calls.append(list(argv))
        return _sp.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(_sp, "Popen", _fake_popen_ok)
    monkeypatch.setattr(_sp, "run", _fake_nsenter_ok)
    monkeypatch.setattr(
        "agentos.sandbox.bwrap_backend._read_pipe_with_timeout",
        lambda fd, **kw: os.read(fd, 4096),
    )
    try:
        proc = backend.spawn(layout, spec)
        assert len(nsenter_calls) == 1
        ns_argv = nsenter_calls[0]
        assert ns_argv[:6] == ["/usr/bin/nsenter", "-U", "-n", "-t", "55555", "--"]
        assert ns_argv[6:8] == ["/bin/sh", "-ec"]
        ns_script = ns_argv[8]
        assert "command -v /usr/bin/ip >/dev/null 2>&1 || exit 126" in ns_script
        assert "route replace unreachable 169.254.169.254/32" in ns_script
        assert "rule add pref 90 to 10.0.2.0/24 lookup main" in ns_script
        assert "rule add pref 100 to 169.254.0.0/16 unreachable" in ns_script
        assert child_block_fds
        assert os.read(child_block_fds[0], 1) == b"1"
        assert proc.wait() == 0
        assert slirp_terminated == [True]
    finally:
        for fd in child_block_fds:
            try:
                os.close(fd)
            except OSError:
                pass


def test_netns_egress_guard_fail_closed_and_selftest_no_timeout_false_positive() -> None:
    """RT1-03: verify fail-closed IPv4 guard script, LPM rules, and strict self_test egress verification."""
    from agentos.sandbox.manager import _SELFTEST_SCRIPT
    from agentos.sandbox.network_guard import (
        build_blocked_cidr_rule_commands,
        build_netns_egress_guard_prefix,
        build_netns_egress_guard_script,
    )

    pasta_rules = build_blocked_cidr_rule_commands(network_backend=NetworkBackend.PASTA)
    assert ["ip", "rule", "add", "pref", "100", "to", "169.254.0.0/16", "unreachable"] in pasta_rules
    assert ["ip", "rule", "add", "pref", "101", "to", "172.16.0.0/12", "unreachable"] in pasta_rules
    assert ["ip", "rule", "add", "pref", "102", "to", "192.168.0.0/16", "unreachable"] in pasta_rules
    assert ["ip", "rule", "add", "pref", "103", "to", "100.64.0.0/10", "unreachable"] in pasta_rules
    assert ["ip", "rule", "add", "pref", "104", "to", "10.0.0.0/8", "unreachable"] in pasta_rules
    assert not any("10.0.2.0/24" in cmd for cmd in pasta_rules)

    slirp_rules = build_blocked_cidr_rule_commands(network_backend=NetworkBackend.SLIRP4NETNS)
    assert slirp_rules[0] == ["ip", "rule", "add", "pref", "90", "to", "10.0.2.0/24", "lookup", "main"]

    prefix = build_netns_egress_guard_prefix(["echo", "ok"], network_backend=NetworkBackend.PASTA)
    assert prefix[:2] == ["/bin/sh", "-ec"]
    script = prefix[2]
    assert script == build_netns_egress_guard_script(network_backend=NetworkBackend.PASTA, exec_args=True)
    for line in script.splitlines():
        if "route replace unreachable" in line and "-6" not in line:
            assert "|| true" not in line, f"IPv4 route must be fail-closed: {line!r}"
            assert "2>/dev/null" not in line, f"IPv4 route must not silence errors: {line!r}"
        if "route replace unreachable" in line and "-6" in line:
            assert "2>/dev/null || true" in line

    # self_test script must actively verify proxy 403 OR kernel route/ENETUNREACH (never pass on generic timeout).
    assert "GET http://169.254.169.254/ HTTP/1.1" in _SELFTEST_SCRIPT
    assert "ip" in _SELFTEST_SCRIPT and "169.254.169.254" in _SELFTEST_SCRIPT
    assert "ENETUNREACH" in _SELFTEST_SCRIPT and "EHOSTUNREACH" in _SELFTEST_SCRIPT
    assert "unreachable" in _SELFTEST_SCRIPT and "prohibit" in _SELFTEST_SCRIPT and "blackhole" in _SELFTEST_SCRIPT


def test_podman_spawn_always_uses_network_none_and_egress_proxy_uds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RT1-03: PodmanSandboxBackend.spawn() starts ProfileEgressProxy on UDS even if pasta/slirp exist."""
    import subprocess as _sp

    from agentos.sandbox.network_guard import _SANDBOX_EGRESS_PROXY_WRAPPER_SCRIPT
    from agentos.sandbox.podman_backend import PodmanSandboxBackend, _PODMAN_EGRESS_SOCKET

    paths = _make_paths(tmp_path)
    layout = provision_profile_layout("alice", paths=paths)
    spec = SandboxSpawnSpec(user_id="alice", argv=("curl", "https://example.com"), allow_network=True)

    backend = PodmanSandboxBackend(
        which=lambda b: f"/usr/bin/{b}" if b in {"podman", "pasta", "slirp4netns"} else None
    )
    assert backend.network_backend() is NetworkBackend.UNSHARE_PROXY

    captured_argv: list[list[str]] = []

    class _FakePodmanProc:
        def wait(self, timeout: float | None = None) -> int:
            return 0

    def _fake_popen(argv: list[str], **kwargs):
        captured_argv.append(list(argv))
        return _FakePodmanProc()

    monkeypatch.setattr(_sp, "Popen", _fake_popen)
    proc = backend.spawn(layout, spec)
    assert proc.wait() == 0
    assert len(captured_argv) == 1
    argv = captured_argv[0]
    assert "--network=none" in argv
    assert any(f":{_PODMAN_EGRESS_SOCKET}:rw" in part for part in argv)
    assert _SANDBOX_EGRESS_PROXY_WRAPPER_SCRIPT in argv


def test_pasta_flag_feature_detection_handles_ubuntu_2404_and_newer_passt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess as _sp

    from agentos.sandbox.network_guard import build_pasta_wrapper_argv, pasta_supports_flag

    # Ubuntu 24.04 passt lacks --no-map-guest-addr; wrapper must omit it while still blocking all
    # host<->namespace port forwarding (-t/-u/-T/-U none) and gateway mapping (--no-map-gw).
    old_argv = build_pasta_wrapper_argv(
        ["bwrap", "--", "true"],
        pasta_bin="/usr/bin/pasta",
        supports_flag=lambda _bin, _flag: False,
    )
    assert "--no-map-guest-addr" not in old_argv
    assert "--no-map-gw" in old_argv
    for flag in ("-t", "-u", "-T", "-U"):
        assert old_argv[old_argv.index(flag) + 1] == "none"

    # Newer passt advertising --no-map-guest-addr receives it as defense-in-depth.
    new_argv = build_pasta_wrapper_argv(
        ["bwrap", "--", "true"],
        pasta_bin="/usr/bin/pasta",
        supports_flag=lambda _bin, flag: flag == "--no-map-guest-addr",
    )
    assert "--no-map-guest-addr" in new_argv
    assert "--no-map-gw" in new_argv

    old_pid_argv = build_pasta_argv(1234, pasta_bin="/usr/bin/pasta", supports_flag=lambda _b, _f: False)
    assert "--no-map-guest-addr" not in old_pid_argv
    new_pid_argv = build_pasta_argv(1234, pasta_bin="/usr/bin/pasta", supports_flag=lambda _b, _f: True)
    assert "--no-map-guest-addr" in new_pid_argv

    # Verify pasta_supports_flag parses --help output cleanly and handles missing binaries.
    pasta_supports_flag.cache_clear()
    monkeypatch.setattr(
        _sp,
        "run",
        lambda *_a, **_kw: _sp.CompletedProcess(["pasta", "--help"], 0, stdout="--no-map-gw\n--map-guest-addr ADDR\n"),
    )
    assert pasta_supports_flag("/fake/ubuntu2404/pasta", "--no-map-guest-addr") is False
    assert pasta_supports_flag("/fake/ubuntu2404/pasta", "--no-map-gw") is True

    pasta_supports_flag.cache_clear()
    monkeypatch.setattr(
        _sp,
        "run",
        lambda *_a, **_kw: _sp.CompletedProcess(["pasta", "--help"], 0, stdout="--no-map-gw\n--no-map-guest-addr\n"),
    )
    assert pasta_supports_flag("/fake/newer/pasta", "--no-map-guest-addr") is True
    pasta_supports_flag.cache_clear()



@pytest.mark.parametrize(
    ("backend", "allow_network"),
    [
        (NetworkBackend.PASTA, False),
        (NetworkBackend.PASTA, True),
        (NetworkBackend.SLIRP4NETNS, True),
        (NetworkBackend.UNSHARE_PROXY, True),
    ],
)
def test_prlimit_always_runs_inside_the_sandbox_after_bwrap(
    tmp_path: Path, backend: NetworkBackend, allow_network: bool
) -> None:
    """RLIMIT_NPROC counts every task of the real uid: in front of bwrap it made bwrap itself fail with
    "Creating new namespace failed: Resource temporarily unavailable" whenever the host user already ran more than
    ``tasks_max`` tasks. After ``bwrap --unshare-user ... --`` it limits only the sandbox's own processes."""
    layout = provision_profile_layout("alice", paths=_make_paths(tmp_path))
    spec = SandboxSpawnSpec(user_id="alice", argv=("echo", "ok"), allow_network=allow_network)
    argv = build_bwrap_argv(
        layout,
        spec,
        existing_host_paths=lambda p: p == "/usr",
        bwrap_bin="/usr/bin/bwrap",
        prlimit="/usr/bin/prlimit",
        network_backend=backend,
        pasta_bin="/usr/bin/pasta",
    )
    bwrap_at = argv.index("/usr/bin/bwrap")
    assert "/usr/bin/prlimit" not in argv[:bwrap_at]
    separator_at = argv.index("--", bwrap_at)
    prlimit_at = argv.index("/usr/bin/prlimit", bwrap_at)
    assert prlimit_at == separator_at + 1
    assert argv[prlimit_at + 1].startswith("--nproc=")
    assert argv[-2:] == ["echo", "ok"]
