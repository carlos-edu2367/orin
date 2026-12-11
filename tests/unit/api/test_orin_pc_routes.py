"""Unit and security-boundary tests for Orin PC HTTP and WebSocket API routes (A1, M2, M7, M9, B5)."""
from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agentos.accounts.devices import DeviceSessionStore
from agentos.accounts.invites import InviteStore
from agentos.accounts.login_guard import LoginGuard
from agentos.accounts.pats import PatManagementService
from agentos.accounts.services import AccountServices
from agentos.accounts.session_security import SessionSecurityService, derive_csrf_secret, required_scopes_for
from agentos.accounts.setup import SetupTokens
from agentos.accounts.store import UserStore
from agentos.accounts.stream_tickets import StreamTicketStore
from agentos.api import ApiServices, AuthenticatedPrincipal, InMemorySecurityService, create_app
from agentos.api.orin_pc_routes import require_orin_pc_csrf
from agentos.api.security import LoopbackSecurityService
from agentos.configuration.capabilities import InstanceCapabilities
from agentos.configuration.mode import RuntimeMode
from agentos.orin_pc.manager import VncRelayHandle
from agentos.orin_pc.models import OrinPcError, PcErrorInfo, PcSettings, PcState, PcStatus, PcWslInfo
from agentos.persistence.postgres.schema import metadata
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.persistence.sqlite import create_local_engine
from agentos.remote_access import RemoteBoundaryApp

_CSRF_HEADERS = {"X-Orin-Request": "1"}


class _PipeRelayProc:
    """Real OS-pipe backed fake socat process for bidirectional WS binary bridge tests."""

    def __init__(self, initial_from_vnc: bytes = b"RFB 003.008\n") -> None:
        in_r, in_w = os.pipe()
        out_r, out_w = os.pipe()
        self.stdin = os.fdopen(in_w, "wb", buffering=0)
        self.stdout = os.fdopen(out_r, "rb", buffering=0)
        self.stderr = None
        self._in_r = os.fdopen(in_r, "rb", buffering=0)
        self._out_w = os.fdopen(out_w, "wb", buffering=0)
        self._rc: int | None = None
        self.terminated = False
        if initial_from_vnc:
            self._out_w.write(initial_from_vnc)

    def read_client_bytes(self, n: int) -> bytes:
        return self._in_r.read(n)

    def poll(self) -> int | None:
        return self._rc

    def terminate(self) -> None:
        self.terminated = True
        self._rc = 0
        # Close write ends only so any active reader thread unblocks cleanly with EOF on Windows.
        for s in (self._out_w, self.stdin):
            try:
                s.close()
            except OSError:
                pass

    def kill(self) -> None:
        self.terminate()
        self._rc = 9

    def wait(self, timeout: float | None = None) -> int:
        return self._rc if self._rc is not None else 0


class _FakeOrinPcManager:
    def __init__(
        self,
        *,
        state: PcState = PcState.RUNNING,
        max_viewers: int = 4,
        networking_mode: str = "nat",
    ) -> None:
        self.state = state
        self.settings = PcSettings()
        self.max_viewers = max_viewers
        self.networking_mode = networking_mode
        self.error: PcErrorInfo | None = None
        self.relays: list[VncRelayHandle] = []
        self.last_relay_proc: _PipeRelayProc | None = None
        self.shutdown_called = False
        self.unrecognized = False
        self.uninstall_calls: list[tuple[str, bool]] = []

    def status(self) -> dict[str, Any]:
        return PcStatus(
            available=True,
            unavailable_reason=None,
            state=self.state,
            error=self.error,
            provision_version=1 if self.state is not PcState.NOT_INSTALLED else None,
            settings=self.settings,
            wsl=PcWslInfo(version="2.6.3.0", networking_mode=self.networking_mode),
            viewers=len([r for r in self.relays if r.is_alive()]),
        ).to_dict()

    def install(self, password: str) -> dict[str, Any]:
        self.error = None
        self.state = PcState.INSTALLING
        return self.status()

    def cancel_install(self) -> dict[str, Any]:
        if self.state is not PcState.INSTALLING:
            raise OrinPcError("not_installing", "Nenhuma instalação em andamento.", status_code=409)
        self.state = PcState.ERROR
        self.error = PcErrorInfo(code="install_cancelled", message="Instalação cancelada.")
        return self.status()

    def start(self) -> dict[str, Any]:
        if self.networking_mode == "mirrored" and not self.settings.allow_mirrored_networking:
            raise OrinPcError("networking_mirrored", "Rede espelhada bloqueada.", status_code=409)
        self.error = None
        self.state = PcState.RUNNING
        return self.status()

    def stop(self) -> dict[str, Any]:
        self.state = PcState.STOPPED
        return self.status()

    def restart(self) -> dict[str, Any]:
        if self.networking_mode == "mirrored" and not self.settings.allow_mirrored_networking:
            raise OrinPcError("networking_mirrored", "Rede espelhada bloqueada.", status_code=409)
        self.state = PcState.RUNNING
        return self.status()

    def update_settings(self, **kwargs) -> dict[str, Any]:
        self.settings = PcSettings(
            resolution=kwargs.get("resolution") or self.settings.resolution,
            context_sharing=self.settings.context_sharing
            if kwargs.get("context_sharing") is None
            else kwargs["context_sharing"],
            keep_running_on_exit=self.settings.keep_running_on_exit
            if kwargs.get("keep_running_on_exit") is None
            else kwargs["keep_running_on_exit"],
            allow_mirrored_networking=self.settings.allow_mirrored_networking
            if kwargs.get("allow_mirrored_networking") is None
            else kwargs["allow_mirrored_networking"],
        )
        return self.status()

    def set_password(self, password: str) -> None:
        if self.state is PcState.NOT_INSTALLED:
            raise OrinPcError("not_installed", "Não instalado.", status_code=404)

    def uninstall(self, confirm: str, *, remove_unrecognized: bool = False) -> dict[str, Any]:
        self.uninstall_calls.append((confirm, remove_unrecognized))
        if confirm != "orin-pc":
            raise OrinPcError("confirmation_mismatch", "Confirmação inválida.", status_code=400)
        if self.unrecognized and not remove_unrecognized:
            raise OrinPcError("distro_unrecognized", "Distro não reconhecida.", status_code=409)
        self.unrecognized = False
        self.state = PcState.NOT_INSTALLED
        return self.status()

    def snapshot(self) -> dict[str, Any]:
        if self.state is not PcState.RUNNING:
            raise OrinPcError("not_running", "Desligado.", status_code=409)
        return {"captured_at": "2026-12-10T16:00:00Z", "active_window": {"title": "Code"}}

    def open_vnc_relay(self) -> VncRelayHandle:
        if self.state in {PcState.NOT_INSTALLED, PcState.INSTALLING}:
            raise OrinPcError("not_installed", "Não instalado.", status_code=404)
        if self.state is not PcState.RUNNING:
            raise OrinPcError("not_running", "Desligado.", status_code=409)
        active = [r for r in self.relays if r.is_alive()]
        if len(active) >= self.max_viewers:
            raise OrinPcError("too_many_viewers", "Visualizadores demais.", status_code=429)
        proc = _PipeRelayProc()
        self.last_relay_proc = proc
        handle = VncRelayHandle(proc)
        self.relays.append(handle)
        return handle

    def shutdown(self) -> None:
        self.shutdown_called = True


def _build_local_app(tmp_path: Path, manager: Any):
    db_path = tmp_path / "orin.db"
    engine = create_local_engine(f"sqlite:///{db_path}")
    metadata.create_all(engine)
    cipher = ProviderSecretCipher("test-orin-pc-secret-key-32-bytes")
    users = UserStore(engine)
    devices = DeviceSessionStore(engine, cipher=cipher)
    invites = InviteStore(engine)
    pats = PatManagementService(engine)
    stream_tickets = StreamTicketStore(engine)
    sessions = SessionSecurityService(
        engine,
        users=users,
        public_origin="",
        csrf_secret=derive_csrf_secret("test-cursor-secret"),
        devices=devices,
        stream_tickets=stream_tickets,
    )
    accounts = AccountServices(
        users=users,
        setup=SetupTokens(engine),
        guard=LoginGuard(engine),
        sessions=sessions,
        devices=devices,
        invites=invites,
        pats=pats,
        stream_tickets=stream_tickets,
    )
    security = LoopbackSecurityService(remote_security=sessions)
    services = ApiServices(
        security=security,
        accounts=accounts,
        capabilities=InstanceCapabilities.for_mode(RuntimeMode.LOCAL),
        orin_pc=manager,
    )
    return create_app(services), services, stream_tickets


def _run_asgi_ws(app, path: str, *, query: str = "", headers: list[tuple[bytes, bytes]] | None = None):
    """Drive the raw ASGI WebSocket scope and return all outbound ASGI messages in order."""
    sent: list[dict[str, Any]] = []
    incoming = [{"type": "websocket.connect"}, {"type": "websocket.disconnect", "code": 1000}]

    async def receive():
        if incoming:
            return incoming.pop(0)
        await asyncio.sleep(0.05)
        return {"type": "websocket.disconnect", "code": 1000}

    async def send(message: dict[str, Any]) -> None:
        sent.append(dict(message))

    scope = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "scheme": "ws",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": query.encode("ascii"),
        "headers": headers or [(b"host", b"127.0.0.1:8765")],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8765),
        "subprotocols": [],
    }
    asyncio.run(app(scope, receive, send))
    return sent


def test_required_scopes_for_ws_orin_pc_matches_ws_browser() -> None:
    assert required_scopes_for("auth.stream_ticket", "ws.orin_pc") == required_scopes_for(
        "auth.stream_ticket", "ws.browser"
    )


def test_unavailable_status_when_manager_is_none_in_local_and_server_modes(tmp_path: Path) -> None:
    # Local desktop on non-Windows: manager is None
    app_local, _, _ = _build_local_app(tmp_path, manager=None)
    client_local = TestClient(app_local, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))

    res = client_local.get("/v1/orin-pc")
    assert res.status_code == 200
    assert res.headers.get("cache-control") == "no-store"
    body = res.json()
    assert body["available"] is False
    assert body["unavailable_reason"] == "not_windows"

    for method, path, payload in [
        ("post", "/v1/orin-pc/install", {"password": "Password123"}),
        ("post", "/v1/orin-pc/install/cancel", None),
        ("post", "/v1/orin-pc/start", None),
        ("post", "/v1/orin-pc/stop", None),
        ("post", "/v1/orin-pc/restart", None),
        ("patch", "/v1/orin-pc/settings", {"resolution": "1600x900"}),
        ("post", "/v1/orin-pc/password", {"password": "Password123"}),
        ("post", "/v1/orin-pc/uninstall", {"confirm": "orin-pc"}),
        ("get", "/v1/orin-pc/context", None),
    ]:
        kwargs: dict[str, Any] = {}
        if payload is not None:
            kwargs["json"] = payload
        if method in {"post", "patch"}:
            kwargs["headers"] = _CSRF_HEADERS
        resp = getattr(client_local, method)(path, **kwargs)
        assert resp.status_code == 409, (method, path, resp.text)
        assert resp.json()["error"]["code"] == "orin_pc_unavailable"

    # Server mode: capability open_in_desktop_app is False
    security = InMemorySecurityService()
    security.add_pat("pat", AuthenticatedPrincipal("user-1", "cred-1", frozenset({"api"}), "pat"))
    services_server = ApiServices(
        security=security,
        capabilities=InstanceCapabilities.for_mode(RuntimeMode.SERVER),
        orin_pc=None,
    )
    app_server = create_app(services_server)
    client_server = TestClient(app_server)
    auth_headers = {"Authorization": "Bearer pat", "X-Orin-Request": "1"}

    res_srv = client_server.get("/v1/orin-pc", headers={"Authorization": "Bearer pat"})
    assert res_srv.status_code == 200
    assert res_srv.json()["available"] is False
    assert res_srv.json()["unavailable_reason"] == "server_mode"

    # Action routes return 404 capability_unavailable in server mode
    for method, path, payload in [
        ("post", "/v1/orin-pc/install", {"password": "Password123"}),
        ("post", "/v1/orin-pc/install/cancel", None),
        ("post", "/v1/orin-pc/start", None),
        ("post", "/v1/orin-pc/stop", None),
        ("post", "/v1/orin-pc/restart", None),
        ("patch", "/v1/orin-pc/settings", {"resolution": "1600x900"}),
        ("post", "/v1/orin-pc/password", {"password": "Password123"}),
        ("post", "/v1/orin-pc/uninstall", {"confirm": "orin-pc"}),
        ("get", "/v1/orin-pc/context", None),
    ]:
        kwargs = {"headers": auth_headers}
        if payload is not None:
            kwargs["json"] = payload
        resp = getattr(client_server, method)(path, **kwargs)
        assert resp.status_code == 404, (method, path, resp.text)
        assert resp.json()["error"]["code"] == "capability_unavailable"

    # Issuing ws.orin_pc stream ticket in server mode is also rejected (404 capability_unavailable)
    res_ticket_srv = client_server.post(
        "/v1/auth/stream-ticket",
        json={"purpose": "ws.orin_pc"},
        headers={"Authorization": "Bearer pat"},
    )
    assert res_ticket_srv.status_code == 404
    assert res_ticket_srv.json()["error"]["code"] == "capability_unavailable"


def test_m9_csrf_enforced_on_all_mutable_orin_pc_routes(tmp_path: Path) -> None:
    manager = _FakeOrinPcManager(state=PcState.STOPPED)
    app, _, _ = _build_local_app(tmp_path, manager=manager)
    client = TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))

    mutable_routes = [
        ("post", "/v1/orin-pc/install", {"password": "Password123"}),
        ("post", "/v1/orin-pc/install/cancel", None),
        ("post", "/v1/orin-pc/start", None),
        ("post", "/v1/orin-pc/stop", None),
        ("post", "/v1/orin-pc/restart", None),
        ("patch", "/v1/orin-pc/settings", {"resolution": "1600x900"}),
        ("post", "/v1/orin-pc/password", {"password": "Password123"}),
        ("post", "/v1/orin-pc/uninstall", {"confirm": "orin-pc"}),
    ]

    # 1. Missing X-Orin-Request -> 403 csrf_required
    for method, path, payload in mutable_routes:
        kwargs = {"json": payload} if payload is not None else {}
        resp = getattr(client, method)(path, **kwargs)
        assert resp.status_code == 403, (method, path, resp.text)
        assert resp.json()["error"]["code"] == "csrf_required"

    # 2. Cross-site Sec-Fetch-Site -> 403 csrf_required even with X-Orin-Request: 1
    resp_cross = client.post(
        "/v1/orin-pc/start",
        headers={"X-Orin-Request": "1", "Sec-Fetch-Site": "cross-site"},
    )
    assert resp_cross.status_code == 403
    assert resp_cross.json()["error"]["code"] == "csrf_required"

    # 3. Mismatched Origin -> 403 csrf_required
    resp_bad_origin = client.post(
        "/v1/orin-pc/start",
        headers={"X-Orin-Request": "1", "Origin": "https://evil.example"},
    )
    assert resp_bad_origin.status_code == 403
    assert resp_bad_origin.json()["error"]["code"] == "csrf_required"

    # 4. Null Origin -> 403 csrf_required
    resp_null_origin = client.post(
        "/v1/orin-pc/start",
        headers={"X-Orin-Request": "1", "Origin": "null"},
    )
    assert resp_null_origin.status_code == 403
    assert resp_null_origin.json()["error"]["code"] == "csrf_required"

    # 5. B7: Non-loopback Host (DNS rebinding where Host == Origin) -> 403 csrf_required
    for bad_host in ("evil.example", "evil.example:8765", "127.0.0.1.evil.com:8765", "testserver"):
        resp_rebinding = client.post(
            "/v1/orin-pc/start",
            headers={
                "X-Orin-Request": "1",
                "Host": bad_host,
                "Origin": f"http://{bad_host}",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        assert resp_rebinding.status_code == 403, bad_host
        assert resp_rebinding.json()["error"]["code"] == "csrf_required"

    # 6. B7: Loopback Hosts (127.0.0.1, localhost, [::1]) on any port -> allowed
    for ok_host in ("127.0.0.1:8765", "localhost:3000", "[::1]:8765", "[::1]"):
        manager.state = PcState.STOPPED
        resp_ok = client.post(
            "/v1/orin-pc/start",
            headers={
                "X-Orin-Request": "1",
                "Host": ok_host,
                "Origin": f"http://{ok_host}",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        assert resp_ok.status_code == 200, (ok_host, resp_ok.text)
        assert resp_ok.json()["state"] == "running"

    # Public helper signature check (used by Frente C)
    assert callable(require_orin_pc_csrf)


def test_http_routes_lifecycle_cancel_mirrored_and_remote_boundary_rejection(tmp_path: Path) -> None:
    manager = _FakeOrinPcManager(state=PcState.NOT_INSTALLED, networking_mode="mirrored")
    app, _, _ = _build_local_app(tmp_path, manager=manager)
    client = TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))

    assert client.get("/v1/orin-pc").json()["state"] == "not_installed"

    # Install + cancel (M2)
    r_inst = client.post("/v1/orin-pc/install", json={"password": "ValidPassword123"}, headers=_CSRF_HEADERS)
    assert r_inst.status_code == 202
    assert r_inst.json()["state"] == "installing"

    r_cancel = client.post("/v1/orin-pc/install/cancel", headers=_CSRF_HEADERS)
    assert r_cancel.status_code == 200
    assert r_cancel.json()["state"] == "error"
    assert r_cancel.json()["error"]["code"] == "install_cancelled"

    # Second cancel when not installing -> 409 not_installing
    r_cancel2 = client.post("/v1/orin-pc/install/cancel", headers=_CSRF_HEADERS)
    assert r_cancel2.status_code == 409
    assert r_cancel2.json()["error"]["code"] == "not_installing"

    # M7: mirrored networking blocks start & restart until allow_mirrored_networking=true
    r_mirrored = client.post("/v1/orin-pc/start", headers=_CSRF_HEADERS)
    assert r_mirrored.status_code == 409
    assert r_mirrored.json()["error"]["code"] == "networking_mirrored"

    r_mirrored_restart = client.post("/v1/orin-pc/restart", headers=_CSRF_HEADERS)
    assert r_mirrored_restart.status_code == 409
    assert r_mirrored_restart.json()["error"]["code"] == "networking_mirrored"

    r_set = client.patch(
        "/v1/orin-pc/settings",
        json={"resolution": "1920x1080", "context_sharing": False, "allow_mirrored_networking": True},
        headers=_CSRF_HEADERS,
    )
    assert r_set.status_code == 200
    assert r_set.json()["settings"]["resolution"] == "1920x1080"
    assert r_set.json()["settings"]["context_sharing"] is False
    assert r_set.json()["settings"]["allow_mirrored_networking"] is True

    r_start = client.post("/v1/orin-pc/start", headers=_CSRF_HEADERS)
    assert r_start.status_code == 200
    assert r_start.json()["state"] == "running"

    r_ctx = client.get("/v1/orin-pc/context")
    assert r_ctx.status_code == 200
    assert r_ctx.json()["active_window"]["title"] == "Code"

    r_pwd = client.post("/v1/orin-pc/password", json={"password": "NewPassword999"}, headers=_CSRF_HEADERS)
    assert r_pwd.status_code == 204

    r_stop = client.post("/v1/orin-pc/stop", headers=_CSRF_HEADERS)
    assert r_stop.status_code == 200
    assert r_stop.json()["state"] == "stopped"

    r_uninst = client.post("/v1/orin-pc/uninstall", json={"confirm": "orin-pc"}, headers=_CSRF_HEADERS)
    assert r_uninst.status_code == 200
    assert r_uninst.json()["state"] == "not_installed"
    assert manager.uninstall_calls[-1] == ("orin-pc", False)

    # N5: uninstall accepts remove_unrecognized=true with confirm="orin-pc".
    manager.state = PcState.ERROR
    manager.unrecognized = True
    r_unrec_block = client.post("/v1/orin-pc/uninstall", json={"confirm": "orin-pc"}, headers=_CSRF_HEADERS)
    assert r_unrec_block.status_code == 409
    assert r_unrec_block.json()["error"]["code"] == "distro_unrecognized"

    r_unrec_ok = client.post(
        "/v1/orin-pc/uninstall",
        json={"confirm": "orin-pc", "remove_unrecognized": True},
        headers=_CSRF_HEADERS,
    )
    assert r_unrec_ok.status_code == 200
    assert r_unrec_ok.json()["state"] == "not_installed"
    assert manager.uninstall_calls[-1] == ("orin-pc", True)

    # Remote boundary rejects all HTTP routes AND ws.orin_pc stream-ticket issuance (B5)
    remote_client = TestClient(RemoteBoundaryApp(app), client=("127.0.0.1", 50001))
    assert remote_client.get("/v1/orin-pc").status_code == 403
    assert remote_client.post("/v1/orin-pc/start", headers=_CSRF_HEADERS).status_code == 403
    assert remote_client.post("/v1/orin-pc/install/cancel", headers=_CSRF_HEADERS).status_code == 403
    assert remote_client.post("/v1/auth/stream-ticket", json={"purpose": "ws.orin_pc"}).status_code == 403


def test_screen_websocket_a1_accept_then_close_auth_states_viewers_and_binary_relay(tmp_path: Path) -> None:
    manager = _FakeOrinPcManager(state=PcState.RUNNING, max_viewers=1)
    app, _, tickets = _build_local_app(tmp_path, manager=manager)
    client = TestClient(app, client=("127.0.0.1", 50000))

    # 1. Missing ticket -> 4401 BEFORE accept (verify via raw ASGI messages!)
    events_no_ticket = _run_asgi_ws(app, "/v1/orin-pc/screen")
    assert [e["type"] for e in events_no_ticket] == ["websocket.close"]
    assert events_no_ticket[0]["code"] == 4401

    # 2. Wrong ticket purpose (ws.browser instead of ws.orin_pc) -> 4401 BEFORE accept
    wrong_ticket = tickets.issue(
        AuthenticatedPrincipal("local-user", "loopback-local", frozenset({"api"}), "loopback"),
        purpose="ws.browser",
    ).ticket
    events_wrong = _run_asgi_ws(app, "/v1/orin-pc/screen", query=f"ticket={wrong_ticket}")
    assert [e["type"] for e in events_wrong] == ["websocket.close"]
    assert events_wrong[0]["code"] == 4401

    # 3. Issue a real ws.orin_pc ticket via POST /v1/auth/stream-ticket in local desktop mode
    t_resp = client.post("/v1/auth/stream-ticket", json={"purpose": "ws.orin_pc"})
    assert t_resp.status_code == 201, t_resp.text
    valid_ticket = t_resp.json()["ticket"]

    # 4. Disallowed Origin -> 4403 BEFORE accept
    events_origin = _run_asgi_ws(
        app,
        "/v1/orin-pc/screen",
        query=f"ticket={valid_ticket}",
        headers=[(b"host", b"127.0.0.1:8765"), (b"origin", b"https://evil.example")],
    )
    assert [e["type"] for e in events_origin] == ["websocket.close"]
    assert events_origin[0]["code"] == 4403

    # 5. Valid ticket + running PC -> relays binary RFB both directions and cleans up relay on disconnect
    with client.websocket_connect(f"/v1/orin-pc/screen?ticket={valid_ticket}") as ws:
        hello = ws.receive_bytes()
        assert hello == b"RFB 003.008\n"
        ws.send_bytes(b"RFB 003.008\n")
        assert manager.last_relay_proc is not None
        assert manager.last_relay_proc.read_client_bytes(12) == b"RFB 003.008\n"

    assert manager.last_relay_proc is not None
    deadline = time.monotonic() + 5.0
    while not manager.last_relay_proc.terminated and time.monotonic() < deadline:
        time.sleep(0.02)
    assert manager.last_relay_proc.terminated is True

    # 6. Ticket replay -> 4401 BEFORE accept (single-use)
    events_replay = _run_asgi_ws(app, "/v1/orin-pc/screen", query=f"ticket={valid_ticket}")
    assert [e["type"] for e in events_replay] == ["websocket.close"]
    assert events_replay[0]["code"] == 4401

    # 7. A1: Authenticated PC stopped -> accept() FIRST, THEN close(4409) so browsers see 4409
    manager.state = PcState.STOPPED
    t2 = client.post("/v1/auth/stream-ticket", json={"purpose": "ws.orin_pc"}).json()["ticket"]
    events_stopped = _run_asgi_ws(app, "/v1/orin-pc/screen", query=f"ticket={t2}")
    assert [e["type"] for e in events_stopped] == ["websocket.accept", "websocket.close"]
    assert events_stopped[1]["code"] == 4409
    assert events_stopped[1]["reason"] == "orin pc not running"

    # 8. A1: Authenticated PC not installed -> accept() FIRST, THEN close(4404)
    manager.state = PcState.NOT_INSTALLED
    t3 = client.post("/v1/auth/stream-ticket", json={"purpose": "ws.orin_pc"}).json()["ticket"]
    events_not_inst = _run_asgi_ws(app, "/v1/orin-pc/screen", query=f"ticket={t3}")
    assert [e["type"] for e in events_not_inst] == ["websocket.accept", "websocket.close"]
    assert events_not_inst[1]["code"] == 4404
    assert events_not_inst[1]["reason"] == "orin pc not installed"

    # 9. A1: Authenticated too many viewers -> accept() FIRST, THEN close(4429)
    manager.state = PcState.RUNNING
    existing_relay = manager.open_vnc_relay()
    try:
        t4 = client.post("/v1/auth/stream-ticket", json={"purpose": "ws.orin_pc"}).json()["ticket"]
        events_many = _run_asgi_ws(app, "/v1/orin-pc/screen", query=f"ticket={t4}")
        assert [e["type"] for e in events_many] == ["websocket.accept", "websocket.close"]
        assert events_many[1]["code"] == 4429
        assert events_many[1]["reason"] == "too many viewers"
    finally:
        existing_relay.close()

    # 10. Remote boundary -> 4403 BEFORE accept
    t5 = client.post("/v1/auth/stream-ticket", json={"purpose": "ws.orin_pc"}).json()["ticket"]
    remote_client = TestClient(RemoteBoundaryApp(app), client=("127.0.0.1", 50001))
    with pytest.raises(WebSocketDisconnect) as exc_remote:
        with remote_client.websocket_connect(f"/v1/orin-pc/screen?ticket={t5}"):
            pass
    assert exc_remote.value.code == 4403
