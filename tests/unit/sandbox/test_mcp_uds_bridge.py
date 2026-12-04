"""End-to-end unit tests for SandboxMcpBridge and uds_loopback_forwarder (WS1.4)."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading
import urllib.error
import urllib.request

from agentos.sandbox.mcp_bridge import SandboxMcpBridge


def _start_fake_mcp_server(expected_token: str) -> tuple[HTTPServer, threading.Thread, int]:
    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            auth = self.headers.get("Authorization", "")
            if auth != f"Bearer {expected_token}":
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                body = b'{"error":"unauthorized"}'
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length)
            payload = json.loads(raw_body.decode("utf-8"))
            response = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": payload.get("id"),
                    "result": {"echo": payload.get("method"), "path": self.path},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, port


def test_mcp_bridge_and_loopback_forwarder_end_to_end_with_bearer_token(tmp_path: Path) -> None:
    token = "turn-secret-token-xyz"
    server, thread, host_port = _start_fake_mcp_server(token)
    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True)

    forwarder_proc: subprocess.Popen[str] | None = None
    bridge = SandboxMcpBridge(
        host_port=host_port,
        user_run_dir=run_dir,
        turn_id="turn42",
    )
    try:
        bridge.start()
        if bridge.uses_uds:
            assert bridge.socket_path is not None
            assert bridge.socket_path.exists()
            cmd = bridge.forwarder_argv(
                python_bin=sys.executable,
                sandbox_port=0,
                sandbox_uds_path=str(bridge.socket_path),
            )
        else:
            cmd = bridge.forwarder_argv(python_bin=sys.executable, sandbox_port=0)

        forwarder_proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert forwarder_proc.stdout is not None
        ready_line = forwarder_proc.stdout.readline().strip()
        assert ready_line.startswith("READY "), f"unexpected forwarder output: {ready_line!r}"
        sandbox_port = int(ready_line.split(" ", 1)[1])
        assert sandbox_port > 0

        # 1. Valid Bearer token succeeds through forwarder -> bridge -> TurnToolServer
        req = urllib.request.Request(
            f"http://127.0.0.1:{sandbox_port}/mcp",
            data=json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/list"}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
        assert data == {"jsonrpc": "2.0", "id": 7, "result": {"echo": "tools/list", "path": "/mcp"}}

        # 2. Wrong Bearer token is rejected by upstream server
        bad_req = urllib.request.Request(
            f"http://127.0.0.1:{sandbox_port}/mcp",
            data=json.dumps({"jsonrpc": "2.0", "id": 8, "method": "tools/list"}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer wrong-token",
            },
            method="POST",
        )
        try:
            urllib.request.urlopen(bad_req, timeout=5)
            raise AssertionError("expected 401 HTTPError")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
    finally:
        if forwarder_proc is not None:
            forwarder_proc.terminate()
            try:
                forwarder_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                forwarder_proc.kill()
                forwarder_proc.wait(timeout=5)
        bridge.stop()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)

    # Socket file must be cleaned up automatically after stop()
    if bridge.socket_path is not None:
        assert not bridge.socket_path.exists()


def test_mcp_bridge_tcp_fallback_mode_and_context_manager_cleanup() -> None:
    token = "tcp-fallback-token"
    server, thread, host_port = _start_fake_mcp_server(token)
    forwarder_proc: subprocess.Popen[str] | None = None
    try:
        with SandboxMcpBridge(host_port=host_port, force_tcp=True) as bridge:
            assert bridge.uses_uds is False
            assert bridge.target_tcp is not None
            cmd = bridge.forwarder_argv(python_bin=sys.executable, sandbox_port=0)
            assert "--target-tcp" in cmd

            forwarder_proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            assert forwarder_proc.stdout is not None
            ready_line = forwarder_proc.stdout.readline().strip()
            assert ready_line.startswith("READY ")
            sandbox_port = int(ready_line.split(" ", 1)[1])

            req = urllib.request.Request(
                f"http://127.0.0.1:{sandbox_port}/mcp",
                data=json.dumps({"jsonrpc": "2.0", "id": 99, "method": "ping"}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert resp.status == 200
                data = json.loads(resp.read().decode("utf-8"))
            assert data["result"] == {"echo": "ping", "path": "/mcp"}
    finally:
        if forwarder_proc is not None:
            forwarder_proc.terminate()
            try:
                forwarder_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                forwarder_proc.kill()
                forwarder_proc.wait(timeout=5)
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)

