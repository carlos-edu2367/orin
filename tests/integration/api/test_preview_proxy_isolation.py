"""Integration tests for WS1.5 authenticated preview reverse proxy & cross-profile isolation."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import threading
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import pytest

from agentos.api.preview_proxy_routes import register_preview_proxy_routes
from agentos.api.security import AuthenticatedPrincipal
from agentos.code_mode.preview_server import PreviewServerManager


class _MockDevServerHandler(BaseHTTPRequestHandler):
    received_headers: list[dict[str, str]] = []

    def do_GET(self) -> None:  # noqa: N802
        self.__class__.received_headers.append(dict(self.headers.items()))
        if self.path == "/hello?x=1":
            body = b"<h1>Hello from Profile A dev server</h1>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/assets/app.js":
            body = b"console.log('preview-ok');"
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


class _FakeSecurity:
    def authorize(
        self,
        principal: AuthenticatedPrincipal,
        *,
        action: str,
        resource_id: str | None,
        purpose: str,
    ) -> None:
        return None


class _FakeConversationApp:
    def __init__(
        self,
        owners: dict[str, str],
        workspaces: dict[str, Path] | None = None,
    ) -> None:
        self._owners = dict(owners)
        self._workspaces = dict(workspaces or {})

    def get(self, conversation_id: str, user_id: str) -> dict[str, Any]:
        owner = self._owners.get(conversation_id)
        if owner is None or owner != user_id:
            from agentos.api.contracts import ApplicationNotFoundError

            raise ApplicationNotFoundError(conversation_id)
        conv: dict[str, Any] = {"conversation_id": conversation_id, "user_id": owner}
        ws = self._workspaces.get(conversation_id)
        if ws is not None:
            conv["workspace_path"] = str(ws)
        return conv


@pytest.fixture()
def mock_dev_server():
    _MockDevServerHandler.received_headers.clear()
    server = HTTPServer(("127.0.0.1", 0), _MockDevServerHandler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def _build_test_app(
    *,
    owners: dict[str, str],
    preview_servers: Any | None = None,
    workspaces: dict[str, Path] | None = None,
    profile_files: bool = False,
    sandbox_manager: Any | None = None,
) -> TestClient:
    app = FastAPI()
    services = SimpleNamespace(
        security=_FakeSecurity(),
        conversation_application=_FakeConversationApp(owners, workspaces=workspaces),
        preview_servers=preview_servers,
        capabilities=SimpleNamespace(profile_files=profile_files),
        sandbox_manager=sandbox_manager,
    )

    def _principal_for(request: Request, *, mutable: bool = False) -> AuthenticatedPrincipal:
        uid = request.headers.get("X-Test-User") or "user-a"
        return AuthenticatedPrincipal(
            user_id=uid,
            credential_ref=f"sess-{uid}",
            scopes=frozenset({"api", "code:full"}),
            credential_kind="session",
        )

    register_preview_proxy_routes(app, services, _principal_for)
    return TestClient(app, raise_server_exceptions=False)


def test_preview_proxy_allows_owner_and_blocks_other_profile_with_404(
    tmp_path: Path, mock_dev_server: tuple[str, int]
) -> None:
    target_url, _port = mock_dev_server
    conv_id = "conv-profile-a"

    manager = PreviewServerManager(tmp_path, user_id="user-a", conversation_id=conv_id)
    manager.register_active_target(conv_id, user_id="user-a", url=target_url, name="web")
    try:
        client = _build_test_app(owners={conv_id: "user-a"})

        # Profile A accesses its own preview dev server -> 200 + proxied body + security headers.
        resp_a = client.get(
            f"/v1/conversations/{conv_id}/preview-proxy/hello?x=1",
            headers={
                "X-Test-User": "user-a",
                "Cookie": "agentos_session=secret-cookie",
                "Authorization": "Bearer secret-pat",
                "X-CSRF-Token": "secret-csrf",
            },
        )
        assert resp_a.status_code == 200
        assert "Hello from Profile A dev server" in resp_a.text
        assert resp_a.headers.get("cache-control") == "no-store"
        assert resp_a.headers.get("x-content-type-options") == "nosniff"

        # Sensitive Orin auth headers must never be forwarded to the previewed dev server.
        assert len(_MockDevServerHandler.received_headers) == 1
        forwarded_lower = {k.lower(): v for k, v in _MockDevServerHandler.received_headers[0].items()}
        assert "cookie" not in forwarded_lower
        assert "authorization" not in forwarded_lower
        assert "x-csrf-token" not in forwarded_lower

        # Nested asset path also works for Profile A.
        resp_asset = client.get(
            f"/v1/conversations/{conv_id}/preview-proxy/assets/app.js",
            headers={"X-Test-User": "user-a"},
        )
        assert resp_asset.status_code == 200
        assert "preview-ok" in resp_asset.text

        # Profile B tries to access Profile A's preview proxy -> 404 (strict cross-profile isolation).
        resp_b = client.get(
            f"/v1/conversations/{conv_id}/preview-proxy/hello?x=1",
            headers={"X-Test-User": "user-b"},
        )
        assert resp_b.status_code == 404
        assert "Hello from Profile A" not in resp_b.text
    finally:
        manager.clear_active_target(conv_id)


def test_preview_proxy_blocks_ssrf_and_invalid_targets(tmp_path: Path) -> None:
    conv_id = "conv-ssrf"

    class _MaliciousTargetResolver:
        def __init__(self, bad_url: str) -> None:
            self._bad_url = bad_url

        def resolve_active_target(self, conversation_id: str, *, user_id: str) -> dict[str, Any] | None:
            return {"user_id": user_id, "url": self._bad_url, "port": 80}

    # 1. Cloud metadata SSRF target must be rejected with 403.
    client_meta = _build_test_app(
        owners={conv_id: "user-a"},
        preview_servers=_MaliciousTargetResolver("http://169.254.169.254:80"),
    )
    resp_meta = client_meta.get(
        f"/v1/conversations/{conv_id}/preview-proxy/latest/meta-data/",
        headers={"X-Test-User": "user-a"},
    )
    assert resp_meta.status_code == 403

    # 2. Orin's own backend port (49200) must never be proxied (blocks loopback self-SSRF).
    client_self = _build_test_app(
        owners={conv_id: "user-a"},
        preview_servers=_MaliciousTargetResolver("http://127.0.0.1:49200"),
    )
    resp_self = client_self.get(
        f"/v1/conversations/{conv_id}/preview-proxy/v1/admin/users",
        headers={"X-Test-User": "user-a"},
    )
    assert resp_self.status_code == 403

    # 3. Path injection attempting scheme/authority override is rejected.
    manager = PreviewServerManager(tmp_path, user_id="user-a", conversation_id=conv_id)
    manager.register_active_target(conv_id, user_id="user-a", url="http://127.0.0.1:5173", name="web")
    try:
        client_ok = _build_test_app(owners={conv_id: "user-a"})
        resp_inj = client_ok.get(
            f"/v1/conversations/{conv_id}/preview-proxy//evil.com/steal",
            headers={"X-Test-User": "user-a"},
        )
        assert resp_inj.status_code in (400, 403, 404)
    finally:
        manager.clear_active_target(conv_id)


def test_preview_proxy_registered_in_main_server_app_and_isolates_profiles(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mock_dev_server: tuple[str, int],
) -> None:
    import httpx

    from agentos.conversations.chat import PostgresChatStore
    from agentos.installation import orin_paths, reset_cached_paths
    from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
    from tests.integration.server_world import build_server_world

    target_url, _port = mock_dev_server
    world = build_server_world(tmp_path, monkeypatch)
    try:
        assert hasattr(world.services, "sandbox_manager")
        assert hasattr(world.services, "sandbox_self_test")
        assert hasattr(world.services, "preview_servers")

        registered_paths = {getattr(route, "path", None) for route in world.app.routes}
        assert "/v1/conversations/{conversation_id}/preview-proxy/{path:path}" in registered_paths

        a = world.admin()
        b = world.member("bruno", admin=a)
        chat = PostgresChatStore(world.engine, PostgresAgenticActivityStore(world.engine, "cursor-secret"))
        conv = chat.create(
            user_id=a.user_id,
            message="preview proxy server world test",
            provider="openrouter",
            model_id="model-1",
            idempotency_key="preview-proxy-world-a",
        )
        manager = PreviewServerManager(tmp_path, user_id=a.user_id, conversation_id=conv.conversation_id)

        # RT2-01: In server mode, a target without uds_path MUST be rejected with 403 (no host TCP loopback fallback).
        manager.register_active_target(conv.conversation_id, user_id=a.user_id, url=target_url, name="web")
        try:
            resp_no_uds = a.api.get(
                f"/v1/conversations/{conv.conversation_id}/preview-proxy/hello?x=1",
                headers={"X-CSRF-Token": a.csrf},
            )
            assert resp_no_uds.status_code == 403, resp_no_uds.text
            assert resp_no_uds.json()["error"]["code"] == "preview_uds_required_in_server_mode"
        finally:
            manager.clear_active_target(conv.conversation_id)

        # RT2-01: With a valid UDS inside users/<a.user_id>/run/, owner gets 200 via UDS transport and other profile gets 404.
        user_a_run = orin_paths().user_root(a.user_id) / "run"
        user_a_run.mkdir(parents=True, exist_ok=True)
        valid_sock = user_a_run / "preview-world" / "preview.sock"

        captured_uds: list[str] = []
        captured_headers: list[dict[str, str]] = []

        class _FakeServerUdsTransport(httpx.AsyncBaseTransport):
            def __init__(self, *, uds: str | None = None, **kwargs: Any) -> None:
                if uds is not None:
                    captured_uds.append(uds)

            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                captured_headers.append({k.lower(): v for k, v in request.headers.items()})
                return httpx.Response(
                    200,
                    headers={"content-type": "text/html; charset=utf-8"},
                    content=b"<h1>Hello from Profile A dev server</h1>",
                )

        monkeypatch.setattr(httpx, "AsyncHTTPTransport", _FakeServerUdsTransport)
        manager.register_active_target(
            conv.conversation_id,
            user_id=a.user_id,
            url=target_url,
            name="web",
            sandboxed=True,
            uds_path=str(valid_sock),
        )
        try:
            resp_a = a.api.get(
                f"/v1/conversations/{conv.conversation_id}/preview-proxy/hello?x=1",
                headers={"X-CSRF-Token": a.csrf},
            )
            assert resp_a.status_code == 200, resp_a.text
            assert "Hello from Profile A dev server" in resp_a.text
            assert resp_a.headers.get("cache-control") == "no-store"
            assert resp_a.headers.get("x-content-type-options") == "nosniff"
            assert captured_uds == [str(valid_sock.resolve(strict=False))]
            assert len(captured_headers) == 1
            assert "cookie" not in captured_headers[0]
            assert "authorization" not in captured_headers[0]
            assert "x-csrf-token" not in captured_headers[0]

            resp_b = b.api.get(f"/v1/conversations/{conv.conversation_id}/preview-proxy/hello?x=1")
            assert resp_b.status_code == 404, resp_b.text
            assert "Hello from Profile A" not in resp_b.text
        finally:
            manager.clear_active_target(conv.conversation_id)
    finally:
        reset_cached_paths()


def test_chat_worker_and_turn_session_propagate_sandbox_runner_in_server_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy import create_engine

    from agentos.configuration.capabilities import InstanceCapabilities
    from agentos.configuration.mode import RuntimeMode
    from agentos.conversations.chat import PostgresChatStore
    from agentos.installation import reset_cached_paths
    from agentos.mcp.models import McpServerConfig, McpServerState, McpTransport
    from agentos.mcp.toolset import McpToolProvider, build_client
    from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
    from agentos.persistence.postgres.schema import metadata
    from agentos.workers.chat import ChatWorker

    monkeypatch.setenv("ORIN_HOME", str(tmp_path / "home"))
    reset_cached_paths()
    try:
        engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'orin.db'}")
        metadata.create_all(engine)
        store = PostgresChatStore(engine, PostgresAgenticActivityStore(engine, "cursor-secret"))

        class _FakeRunner:
            def __init__(self, user_id: str) -> None:
                self.user_id = user_id

        class _FakeSandboxManager:
            def __init__(self) -> None:
                self.requested_users: list[str] = []
                self.runners: dict[str, _FakeRunner] = {}

            def for_user(self, user_id: str) -> _FakeRunner:
                self.requested_users.append(user_id)
                runner = self.runners.setdefault(user_id, _FakeRunner(user_id))
                return runner

        fake_manager = _FakeSandboxManager()
        server_caps = InstanceCapabilities.for_mode(RuntimeMode.SERVER, sandbox_verified=True)
        worker_server = ChatWorker(store, capabilities=server_caps, sandbox_manager=fake_manager)

        conv = store.create(
            user_id="user-server-a",
            message="run build",
            provider="openrouter",
            model_id="model-1",
            idempotency_key="sandbox-wiring-turn",
        )
        turn = {
            "turn_id": conv.turn_id,
            "execution_id": f"exec_{conv.turn_id}",
            "conversation_id": conv.conversation_id,
            "user_id": "user-server-a",
            "provider": "openrouter",
            "model_id": "model-1",
            "user_message": "run build",
            "workspace_id": None,
            "project_id": None,
            "code_mode": "code",
            "conversation_mode": "code",
        }

        session = worker_server._build_session_for(turn)
        expected_runner = fake_manager.runners["user-server-a"]
        assert "user-server-a" in fake_manager.requested_users
        assert session._sandbox_runner is expected_runner

        toolset = session._toolset(
            code_mode_active=True,
            code_mode_permits_push=False,
            code_mode_permits_pr=False,
            code_mode_requires_approval=False,
            code_mode_autonomy="balanced",
            code_mode_work_kind="code",
            permission_broker=None,
            permission_mode="default",
            interactive_permissions=False,
            subagents=False,
        )
        assert toolset._sandbox_runner is expected_runner

        preview_mgr = toolset._preview_manager()
        assert preview_mgr.sandbox_runner is expected_runner
        assert preview_mgr.user_id == "user-server-a"
        assert preview_mgr.conversation_id == conv.conversation_id

        fake_provider = SimpleNamespace()
        bound_provider = session._bind_provider_sandbox(fake_provider)
        assert bound_provider.sandbox_runner is expected_runner
        assert bound_provider.user_id == "user-server-a"

        # Verify MCP toolset propagates sandbox_runner down to StdioTransport.
        stdio_cfg = McpServerConfig(
            server_id="mcp_1",
            user_id="user-server-a",
            slug="echo",
            display_name="Echo",
            transport=McpTransport.STDIO,
            command="npx",
            args=("@modelcontextprotocol/server-everything",),
            url=None,
            secret_names=(),
            state=McpServerState.ACTIVE,
        )
        mcp_client = build_client(stdio_cfg, {}, sandbox_runner=expected_runner)
        assert mcp_client._transport._sandbox_runner is expected_runner
        mcp_provider = McpToolProvider([(stdio_cfg, (), {})], sandbox_runner=expected_runner)
        assert mcp_provider._sandbox_runner is expected_runner

        # Local mode must keep sandbox_runner=None (unchanged behavior).
        local_worker = ChatWorker(
            store,
            capabilities=InstanceCapabilities.for_mode(RuntimeMode.LOCAL),
            sandbox_manager=fake_manager,
        )
        assert local_worker._sandbox_runner_for("user-local") is None
        local_session = local_worker._build_session_for({**turn, "user_id": "user-local"})
        assert local_session._sandbox_runner is None
        local_toolset = local_session._toolset(
            code_mode_active=True,
            code_mode_permits_push=False,
            code_mode_permits_pr=False,
            code_mode_requires_approval=False,
            code_mode_autonomy="balanced",
            code_mode_work_kind="code",
            permission_broker=None,
            permission_mode="default",
            interactive_permissions=False,
            subagents=False,
        )
        assert local_toolset._sandbox_runner is None
    finally:
        reset_cached_paths()


@pytest.mark.parametrize(
    "blocked_port",
    [
        80,     # privileged (<1024)
        443,    # privileged (<1024)
        2019,   # Caddy Admin API
        3306,   # MySQL
        5432,   # PostgreSQL
        6379,   # Redis
        8192,   # Voice Sidecar
        9222,   # Chrome DevTools Protocol (CDP)
        9229,   # Node.js inspector
        11434,  # Ollama
        20129,  # OmniRoute
        27017,  # MongoDB
        49200,  # Orin backend
    ],
)
def test_preview_proxy_blocks_privileged_and_internal_service_ports(
    tmp_path: Path,
    blocked_port: int,
) -> None:
    """RT1-04: preview-proxy and PreviewServerManager must block <1024 and internal service ports."""
    from agentos.code_mode.preview_server import PreviewServerError, _detect_port_from_log

    conv_id = f"conv-ssrf-{blocked_port}"

    class _BlockedPortResolver:
        def resolve_active_target(self, conversation_id: str, *, user_id: str) -> dict[str, Any] | None:
            return {
                "user_id": user_id,
                "url": f"http://127.0.0.1:{blocked_port}",
                "port": blocked_port,
            }

    client = _build_test_app(
        owners={conv_id: "user-a"},
        preview_servers=_BlockedPortResolver(),
    )
    resp = client.get(
        f"/v1/conversations/{conv_id}/preview-proxy/",
        headers={"X-Test-User": "user-a"},
    )
    assert resp.status_code == 403, f"expected 403 for port {blocked_port}, got {resp.status_code}: {resp.text}"

    # PreviewServerManager.register_active_target must also refuse registering blocked ports.
    with pytest.raises(PreviewServerError):
        PreviewServerManager.register_active_target(
            conv_id,
            user_id="user-a",
            url=f"http://127.0.0.1:{blocked_port}",
            name="forged",
        )

    # Forged dev server log lines advertising internal ports must never hijack preview target port.
    log_file = tmp_path / f"forged-{blocked_port}.log"
    log_file.write_text(f"Server listening at http://127.0.0.1:{blocked_port}\n", encoding="utf-8")
    assert _detect_port_from_log(log_file) is None


def test_preview_proxy_validates_uds_path_containment_and_blocks_escapes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RT1-04: uds_path outside users/<user_id>/run/ must return 403 and be rejected on registration."""
    from agentos.code_mode.preview_server import ActivePreviewTarget, PreviewServerError
    from agentos.installation import orin_paths, reset_cached_paths

    monkeypatch.setenv("ORIN_HOME", str(tmp_path / "orin-home"))
    reset_cached_paths()
    try:
        paths = orin_paths().ensure()
        user_a_run = paths.user_root("user-a") / "run"
        user_b_run = paths.user_root("user-b") / "run"
        user_a_run.mkdir(parents=True, exist_ok=True)
        user_b_run.mkdir(parents=True, exist_ok=True)

        # ActivePreviewTarget dataclass supports optional uds_path.
        valid_sock = user_a_run / "preview-conv-web" / "preview.sock"
        target_dc = ActivePreviewTarget(
            conversation_id="conv-uds",
            user_id="user-a",
            name="web",
            url="http://127.0.0.1:5173",
            host="127.0.0.1",
            port=5173,
            sandboxed=True,
            uds_path=str(valid_sock),
        )
        assert target_dc.uds_path == str(valid_sock)

        # Escape attempts: other user's run dir, traversal out of run dir, external socket, relative path.
        escape_paths = [
            str(user_b_run / "preview.sock"),
            str(user_a_run / ".." / ".." / "user-b" / "run" / "preview.sock"),
            str(tmp_path / "outside.sock"),
            "relative/preview.sock",
        ]

        for bad_uds in escape_paths:
            conv_id = "conv-uds-escape"

            class _EscapingUdsResolver:
                def __init__(self, uds: str) -> None:
                    self._uds = uds

                def resolve_active_target(self, conversation_id: str, *, user_id: str) -> dict[str, Any] | None:
                    return {
                        "user_id": user_id,
                        "url": "http://127.0.0.1:5173",
                        "port": 5173,
                        "uds_path": self._uds,
                    }

            client = _build_test_app(
                owners={conv_id: "user-a"},
                preview_servers=_EscapingUdsResolver(bad_uds),
            )
            resp = client.get(
                f"/v1/conversations/{conv_id}/preview-proxy/index.html",
                headers={"X-Test-User": "user-a"},
            )
            assert resp.status_code == 403, f"expected 403 for escaped uds_path {bad_uds!r}, got {resp.status_code}"

            with pytest.raises(PreviewServerError):
                PreviewServerManager.register_active_target(
                    conv_id,
                    user_id="user-a",
                    url="http://127.0.0.1:5173",
                    name="web",
                    uds_path=bad_uds,
                )

        # Registering a valid uds_path strictly inside users/user-a/run/ succeeds,
        # and preview-proxy routes through httpx.AsyncHTTPTransport(uds=...).
        registered = PreviewServerManager.register_active_target(
            "conv-uds-ok",
            user_id="user-a",
            url="http://127.0.0.1:5173",
            name="web",
            sandboxed=True,
            uds_path=str(valid_sock),
        )
        try:
            assert registered["uds_path"] == str(valid_sock.resolve(strict=False))

            import httpx

            captured_uds: list[str] = []

            class _FakeUdsTransport(httpx.AsyncBaseTransport):
                def __init__(self, *, uds: str | None = None, **kwargs: Any) -> None:
                    if uds is not None:
                        captured_uds.append(uds)

                async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                    return httpx.Response(
                        200,
                        headers={"content-type": "text/plain"},
                        content=b"sandbox-uds-ok",
                    )

            monkeypatch.setattr(httpx, "AsyncHTTPTransport", _FakeUdsTransport)
            client_uds = _build_test_app(owners={"conv-uds-ok": "user-a"})
            resp_uds = client_uds.get(
                "/v1/conversations/conv-uds-ok/preview-proxy/index.html",
                headers={"X-Test-User": "user-a"},
            )
            assert resp_uds.status_code == 200, resp_uds.text
            assert resp_uds.text == "sandbox-uds-ok"
            assert captured_uds == [str(valid_sock.resolve(strict=False))]
        finally:
            PreviewServerManager.clear_active_target("conv-uds-ok")
    finally:
        reset_cached_paths()


def test_preview_proxy_server_mode_ignores_workspace_manifest_and_requires_uds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mock_dev_server: tuple[str, int],
) -> None:
    """RT2-01: in server mode (profile_files=True), ignore .orin/preview_servers.json, block TCP fallback with 403, and require UDS."""
    import json

    import httpx

    from agentos.code_mode.preview_server import resolve_active_preview_target
    from agentos.installation import orin_paths, reset_cached_paths

    monkeypatch.setenv("ORIN_HOME", str(tmp_path / "orin-home"))
    reset_cached_paths()
    try:
        target_url, target_port = mock_dev_server
        conv_id = "conv-rt2-01"
        ws = tmp_path / "workspace-a"
        manifest_path = ws / ".orin" / "preview_servers.json"
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        # Sandbox-written malicious manifest pointing at a host TCP loopback port.
        manifest_path.write_text(
            json.dumps(
                {
                    "evil": {
                        "status": "running",
                        "url": f"http://127.0.0.1:{target_port}",
                        "port": target_port,
                    }
                }
            ),
            encoding="utf-8",
        )

        # Direct helper check: allow_workspace_manifest_fallback=False ignores the workspace manifest.
        assert (
            resolve_active_preview_target(
                conv_id,
                user_id="user-a",
                workspace_root=ws,
                allow_workspace_manifest_fallback=False,
            )
            is None
        )
        assert (
            resolve_active_preview_target(
                conv_id,
                user_id="user-a",
                workspace_root=ws,
                allow_workspace_manifest_fallback=True,
            )
            is not None
        )

        # 1. Server mode (profile_files=True): malicious .orin/preview_servers.json is ignored -> 404.
        server_client = _build_test_app(
            owners={conv_id: "user-a"},
            workspaces={conv_id: ws},
            profile_files=True,
        )
        resp_manifest = server_client.get(
            f"/v1/conversations/{conv_id}/preview-proxy/hello?x=1",
            headers={"X-Test-User": "user-a"},
        )
        assert resp_manifest.status_code == 404, resp_manifest.text

        # 2. Server mode: daemon-registered target WITHOUT uds_path is blocked with 403 (no host TCP loopback).
        PreviewServerManager.register_active_target(
            conv_id,
            user_id="user-a",
            url=target_url,
            name="tcp-only",
        )
        try:
            resp_tcp_denied = server_client.get(
                f"/v1/conversations/{conv_id}/preview-proxy/hello?x=1",
                headers={"X-Test-User": "user-a"},
            )
            assert resp_tcp_denied.status_code == 403, resp_tcp_denied.text
            assert resp_tcp_denied.json()["error"]["code"] == "preview_uds_required_in_server_mode"
        finally:
            PreviewServerManager.clear_active_target(conv_id)

        # 3. Server mode: valid uds_path inside users/user-a/run/ succeeds via UDS for owner and 404 for other profile.
        paths = orin_paths().ensure()
        user_a_run = paths.user_root("user-a") / "run"
        user_a_run.mkdir(parents=True, exist_ok=True)
        valid_sock = user_a_run / "preview-rt2" / "preview.sock"

        captured_uds: list[str] = []

        class _FakeUdsTransport(httpx.AsyncBaseTransport):
            def __init__(self, *, uds: str | None = None, **kwargs: Any) -> None:
                if uds is not None:
                    captured_uds.append(uds)

            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                return httpx.Response(200, headers={"content-type": "text/plain"}, content=b"server-uds-ok")

        monkeypatch.setattr(httpx, "AsyncHTTPTransport", _FakeUdsTransport)
        PreviewServerManager.register_active_target(
            conv_id,
            user_id="user-a",
            url="http://127.0.0.1:5173",
            name="uds-ok",
            sandboxed=True,
            uds_path=str(valid_sock),
        )
        try:
            resp_owner = server_client.get(
                f"/v1/conversations/{conv_id}/preview-proxy/index.html",
                headers={"X-Test-User": "user-a"},
            )
            assert resp_owner.status_code == 200, resp_owner.text
            assert resp_owner.text == "server-uds-ok"
            assert captured_uds == [str(valid_sock.resolve(strict=False))]

            resp_other = server_client.get(
                f"/v1/conversations/{conv_id}/preview-proxy/index.html",
                headers={"X-Test-User": "user-b"},
            )
            assert resp_other.status_code == 404
        finally:
            PreviewServerManager.clear_active_target(conv_id)

        # 4. Local mode (profile_files=False): TCP loopback continues working for safe ports and blocking internal ports.
        local_client = _build_test_app(
            owners={conv_id: "user-a"},
            workspaces={conv_id: ws},
            profile_files=False,
        )
        resp_local = local_client.get(
            f"/v1/conversations/{conv_id}/preview-proxy/hello?x=1",
            headers={"X-Test-User": "user-a"},
        )
        assert resp_local.status_code == 200, resp_local.text
        assert "Hello from Profile A dev server" in resp_local.text
    finally:
        reset_cached_paths()


