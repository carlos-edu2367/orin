"""Linux integration tests for ProfileSandboxManager using real bubblewrap (WS1.4)."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import socket
import sys
import threading

import pytest

from agentos.installation.paths import OrinPaths
from agentos.sandbox.layout import resolve_sandbox_python_bin
from agentos.sandbox.manager import ProfileSandboxManager
from agentos.sandbox.mcp_bridge import SandboxMcpBridge
from agentos.sandbox.models import SandboxMode

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("bwrap") is None,
    reason="requires Linux with bubblewrap (bwrap) installed",
)


def _make_paths(tmp_path: Path) -> OrinPaths:
    return OrinPaths(
        config=tmp_path / "config",
        data=tmp_path / "data",
        logs=tmp_path / "logs",
        cache=tmp_path / "cache",
        run=tmp_path / "data" / "run",
    ).ensure()


def test_linux_sandbox_self_test_passes_all_four_isolation_checks(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    # Bind a live listener on host loopback to verify the sandbox truly cannot reach it.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(5)
        backend_port = int(listener.getsockname()[1])

        manager = ProfileSandboxManager(mode=SandboxMode.BWRAP, paths=paths)
        result = manager.self_test(backend_port=backend_port)

    assert result.ok is True, f"self_test failed: {result.diagnostics} ({result.remediation})"
    assert result.checks["sentinel_isolated"] is True
    assert result.checks["host_loopback_blocked"] is True
    assert result.checks["metadata_blocked"] is True
    assert result.checks["workspace_rw"] is True


def test_linux_sandbox_isolates_profiles_and_reaches_mcp_bridge(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    (paths.data / "orin.db").write_text("TOP_SECRET_DB", encoding="utf-8")

    manager = ProfileSandboxManager(mode=SandboxMode.BWRAP, paths=paths)
    runner_a = manager.for_user("alice")
    runner_b = manager.for_user("bob")
    (runner_b.layout.workspaces / "secret.txt").write_text("BOB_ONLY", encoding="utf-8")

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            body = json.dumps({"ok": True}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    mcp_port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        with SandboxMcpBridge(
            host_port=mcp_port,
            user_run_dir=runner_a.layout.run,
            turn_id="integration",
        ) as bridge:
            probe_code = (
                "import json, os, socket\n"
                f"db_exists = os.path.exists({str(paths.data / 'orin.db')!r})\n"
                f"bob_exists = os.path.exists({str(runner_b.layout.workspaces / 'secret.txt')!r})\n"
                "sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
                "sock.settimeout(3)\n"
                "sock.connect('/run/orin/mcp.sock')\n"
                "sock.sendall(b'GET /health HTTP/1.1\\r\\nHost: localhost\\r\\nConnection: close\\r\\n\\r\\n')\n"
                "resp = sock.recv(4096).decode('utf-8', errors='replace')\n"
                "sock.close()\n"
                "print(json.dumps({'db': db_exists, 'bob': bob_exists, 'mcp_ok': '200' in resp}))\n"
            )
            completed = runner_a.run(
                [resolve_sandbox_python_bin(), "-c", probe_code],
                mount_mcp_socket_host=bridge.socket_path,
                allow_network=False,
                timeout=15.0,
            )
            assert completed.returncode == 0, completed.stderr
            payload = json.loads(completed.stdout.strip())
            assert payload == {"db": False, "bob": False, "mcp_ok": True}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
