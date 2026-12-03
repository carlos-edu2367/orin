"""Tests for LocalValidatingProxy and CdpBrowserManager (Onda 3 / Etapa 3.12 / R-67)."""
from __future__ import annotations

import http.server
import socket
import socketserver
import threading
from pathlib import Path
from typing import Any

import pytest

from agentos.browser.cdp_manager import CdpBrowserManager, build_chromium_command
from agentos.browser.local_proxy import (
    DEFAULT_ORIN_BACKEND_PORT,
    DEFAULT_VOICE_SIDECAR_PORT,
    LocalValidatingProxy,
    default_orin_blocked_loopback_ports,
)
from agentos.mcp.models import McpServerConfig, McpServerState, McpToolDescriptor, McpTransport
from agentos.mcp.toolset import McpToolProvider


def _raw_proxy_request(proxy_port: int, payload: bytes, *, read_until_eof: bool = False) -> bytes:
    with socket.create_connection(("127.0.0.1", proxy_port), timeout=5.0) as sock:
        sock.sendall(payload)
        sock.settimeout(3.0)
        chunks: list[bytes] = []
        while True:
            try:
                data = sock.recv(4096)
            except socket.timeout:
                break
            if not data:
                break
            chunks.append(data)
            if not read_until_eof and b"\r\n\r\n" in b"".join(chunks):
                break
        return b"".join(chunks)


def _start_local_http_server() -> tuple[socketserver.TCPServer, int, threading.Thread]:
    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = b"hello-dev-server"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return None

    server = socketserver.TCPServer(("127.0.0.1", 0), _Handler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port, thread


def test_local_proxy_allows_dev_loopback_and_blocks_internal_orin_ports_and_private_ips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ORIN_BACKEND_PORT", "49200")
    monkeypatch.setenv("ORIN_VOICE_SIDECAR_PORT", "20129")

    dev_server, dev_port, _ = _start_local_http_server()
    proxy = LocalValidatingProxy(
        blocked_loopback_ports={49200, 20129, 9222, 49333},
        resolver=lambda host: {
            "localhost": ("127.0.0.1",),
            "127.0.0.1": ("127.0.0.1",),
            "rebind.attacker": ("169.254.169.254",),
            "lan.internal": ("10.0.0.5",),
            "home.router": ("192.168.1.1",),
        }.get(host, ("93.184.216.34",)),
    )
    proxy.start()
    try:
        # 1) Dev server loopback HTTP works
        resp_ok = _raw_proxy_request(
            proxy.port,
            f"GET http://127.0.0.1:{dev_port}/ HTTP/1.1\r\nHost: 127.0.0.1:{dev_port}\r\nConnection: close\r\n\r\n".encode(),
            read_until_eof=True,
        )
        assert b"200 OK" in resp_ok
        assert b"hello-dev-server" in resp_ok

        # 2) Dev server loopback CONNECT tunnel works
        with socket.create_connection(("127.0.0.1", proxy.port), timeout=5.0) as sock:
            sock.sendall(f"CONNECT 127.0.0.1:{dev_port} HTTP/1.1\r\nHost: 127.0.0.1:{dev_port}\r\n\r\n".encode())
            head = sock.recv(4096)
            assert b"200 Connection Established" in head
            sock.sendall(f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{dev_port}\r\nConnection: close\r\n\r\n".encode())
            body_parts: list[bytes] = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                body_parts.append(chunk)
            body = b"".join(body_parts)
            assert b"hello-dev-server" in body

        # 3) Every internal Orin port returns 403 (HTTP & CONNECT)
        for blocked_port in (
            DEFAULT_ORIN_BACKEND_PORT,
            DEFAULT_VOICE_SIDECAR_PORT,
            9222,
            49333,
            proxy.port,
        ):
            r_http = _raw_proxy_request(
                proxy.port,
                f"GET http://127.0.0.1:{blocked_port}/v1/health HTTP/1.1\r\nHost: 127.0.0.1:{blocked_port}\r\n\r\n".encode(),
            )
            assert b"403 Forbidden" in r_http
            r_conn = _raw_proxy_request(
                proxy.port,
                f"CONNECT 127.0.0.1:{blocked_port} HTTP/1.1\r\nHost: 127.0.0.1:{blocked_port}\r\n\r\n".encode(),
            )
            assert b"403 Forbidden" in r_conn

        # 4) Cloud metadata, RFC1918, DNS rebinding and file:// return 403
        for target in (
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/admin",
            "http://192.168.1.1/",
            "http://rebind.attacker/steal",
            "http://lan.internal/secret",
            "http://home.router/",
            "file:///etc/passwd",
        ):
            r = _raw_proxy_request(proxy.port, f"GET {target} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
            assert b"403 Forbidden" in r, f"Expected 403 for {target}, got {r!r}"

        for connect_target in ("169.254.169.254:80", "10.0.0.1:443", "192.168.1.1:8080", "rebind.attacker:443"):
            r = _raw_proxy_request(proxy.port, f"CONNECT {connect_target} HTTP/1.1\r\nHost: {connect_target}\r\n\r\n".encode())
            assert b"403 Forbidden" in r, f"Expected 403 for CONNECT {connect_target}, got {r!r}"
    finally:
        proxy.stop()
        dev_server.shutdown()
        dev_server.server_close()


def test_default_orin_blocked_loopback_ports_includes_backend_voice_cdp_proxy_and_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ORIN_BACKEND_PORT", raising=False)
    monkeypatch.delenv("ORIN_VOICE_SIDECAR_PORT", raising=False)
    ports = default_orin_blocked_loopback_ports(cdp_port=9333, proxy_port=9444, worker_control_port=9555)
    assert {49200, 20129, 9333, 9444, 9555}.issubset(ports)


def test_cdp_browser_manager_launches_with_mandatory_proxy_and_loopback_override_and_cleans_up(
    tmp_path: Path,
) -> None:
    captured_cmds: list[list[str]] = []

    class _FakeProc:
        pid = 999999

        def __init__(self) -> None:
            self.terminated = False

        def poll(self):
            return 0 if self.terminated else None

        def terminate(self) -> None:
            self.terminated = True

        def wait(self, timeout: float | None = None) -> int:
            self.terminated = True
            return 0

        def kill(self) -> None:
            self.terminated = True

    fake_proc = _FakeProc()

    def _popen(cmd, **_kwargs):
        captured_cmds.append(list(cmd))
        return fake_proc

    profile_dir = tmp_path / "profile-1"
    mgr = CdpBrowserManager(
        user_data_dir=profile_dir,
        executable="/usr/bin/chromium",
        worker_control_port=51234,
        popen_factory=_popen,
        wait_for_cdp=False,
    )
    endpoint = mgr.start()
    try:
        assert endpoint == f"http://127.0.0.1:{mgr.cdp_port}"
        assert len(captured_cmds) == 1
        cmd = captured_cmds[0]
        assert f"--remote-debugging-port={mgr.cdp_port}" in cmd
        assert f"--proxy-server=http://127.0.0.1:{mgr.proxy.port}" in cmd  # type: ignore[union-attr]
        assert "--proxy-bypass-list=<-loopback>" in cmd
        assert f"--user-data-dir={profile_dir}" in cmd
        assert mgr.cdp_port in mgr.proxy.blocked_loopback_ports  # type: ignore[union-attr]
        assert mgr.proxy.port in mgr.proxy.blocked_loopback_ports  # type: ignore[union-attr]
        assert 51234 in mgr.proxy.blocked_loopback_ports  # type: ignore[union-attr]
        assert 49200 in mgr.proxy.blocked_loopback_ports  # type: ignore[union-attr]
        assert 20129 in mgr.proxy.blocked_loopback_ports  # type: ignore[union-attr]
    finally:
        mgr.close()

    assert fake_proc.terminated is True


def test_build_chromium_command_always_forces_loopback_through_proxy(tmp_path: Path) -> None:
    cmd = build_chromium_command(
        "/bin/chromium",
        cdp_port=9222,
        proxy_url="http://127.0.0.1:8888",
        user_data_dir=tmp_path,
    )
    assert "--proxy-server=http://127.0.0.1:8888" in cmd
    assert "--proxy-bypass-list=<-loopback>" in cmd
    assert "--remote-debugging-port=9222" in cmd


def test_mcp_tool_provider_attaches_playwright_to_managed_cdp_endpoint_and_closes_on_teardown(
    tmp_path: Path,
) -> None:
    seen_configs: list[McpServerConfig] = []
    closed_managers: list[bool] = []

    class _FakeCdpManager:
        def start(self) -> str:
            return "http://127.0.0.1:41234"

        def close(self) -> None:
            closed_managers.append(True)

    class _StubClient:
        def initialize(self) -> None:
            return None

        def call_tool(self, name: str, arguments: dict[str, Any]):
            from agentos.mcp.client import McpCallResult

            return McpCallResult(content=({"type": "text", "text": "ok"},), is_error=False)

        def close(self) -> None:
            return None

    cfg = McpServerConfig(
        server_id="pw-1",
        user_id="u1",
        slug="playwright",
        display_name="Playwright",
        transport=McpTransport.STDIO,
        command="npx",
        args=("-y", "@playwright/mcp@0.0.28", "--isolated"),
        state=McpServerState.ACTIVE,
    )
    tool = McpToolDescriptor(name="browser_navigate", description="Nav", input_schema={"type": "object"})
    provider = McpToolProvider(
        [(cfg, (tool,), {})],
        client_factory=lambda c, s: (seen_configs.append(c), _StubClient())[1],
        workspace_root=tmp_path,
        cdp_manager_factory=lambda **_kw: _FakeCdpManager(),
    )
    outcome = provider.definitions()[0].handler(url="https://example.com")
    assert outcome.status == "succeeded"
    assert "--cdp-endpoint" in seen_configs[0].args
    assert "http://127.0.0.1:41234" in seen_configs[0].args
    assert "--isolated" not in seen_configs[0].args
    provider.close()
    assert closed_managers == [True]
