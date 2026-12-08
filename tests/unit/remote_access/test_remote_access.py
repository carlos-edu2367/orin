"""Unit and security-boundary tests for Desktop Remote Access (Cloudflare, LAN, Custom URL)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agentos.accounts.devices import DeviceSessionStore
from agentos.accounts.invites import InviteStore
from agentos.accounts.login_guard import LoginGuard
from agentos.accounts.pats import PatManagementService
from agentos.accounts.services import AccountServices
from agentos.accounts.session_security import SessionSecurityService, derive_csrf_secret
from agentos.accounts.setup import SetupTokens
from agentos.accounts.store import FIRST_USER_ID, UserStore
from agentos.accounts.stream_tickets import StreamTicketStore
from agentos.api import ApiServices, create_app
from agentos.api.security import LoopbackSecurityService
from agentos.configuration.capabilities import InstanceCapabilities
from agentos.configuration.mode import RuntimeMode
from agentos.persistence.postgres.schema import metadata
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.persistence.sqlite import create_local_engine
from agentos.remote_access import (
    RemoteAccessConfigStore,
    RemoteAccessError,
    RemoteAccessManager,
    RemoteBoundaryApp,
    cloudflared_download_spec,
    validate_custom_url,
    validate_mode,
    validate_port,
)


class _FakeRemoteServer:
    def __init__(self, app: Any, *, host: str = "127.0.0.1", port: int = 0) -> None:
        self.app = app
        self.host = host
        self.port = port or 54321
        self.started = False
        self.stopped = False

    def start(self, *, timeout: float = 10.0) -> int:
        self.started = True
        return self.port

    def stop(self) -> None:
        self.stopped = True


class _FakeCloudflaredTunnel:
    def __init__(self, binary: Path, target_url: str, *, on_exit=None) -> None:
        self.binary = binary
        self.target_url = target_url
        self.on_exit = on_exit
        self.stopped = False

    def start(self, *, timeout: float = 30.0) -> str:
        return "https://calm-orin-test.trycloudflare.com"

    def stop(self) -> None:
        self.stopped = True


def _build_local_remote_app(tmp_path: Path):
    db_path = tmp_path / "orin.db"
    engine = create_local_engine(f"sqlite:///{db_path}")
    metadata.create_all(engine)
    cipher = ProviderSecretCipher("test-remote-access-secret-key-32b")
    users = UserStore(engine)
    devices = DeviceSessionStore(engine, cipher=cipher)
    invites = InviteStore(engine)
    pats = PatManagementService(engine)
    stream_tickets = StreamTicketStore(engine)
    origin_holder = {"fn": lambda: None}
    sessions = SessionSecurityService(
        engine,
        users=users,
        public_origin="",
        public_origin_provider=lambda: origin_holder["fn"](),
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
    fake_bin = tmp_path / "bin" / "cloudflared"
    fake_bin.parent.mkdir(parents=True, exist_ok=True)
    fake_bin.write_bytes(b"fake-binary-bytes" * 100)

    manager = RemoteAccessManager(
        accounts=accounts,
        config_store=RemoteAccessConfigStore(tmp_path / "remote-access.json"),
        bin_dir=fake_bin.parent,
        server_factory=_FakeRemoteServer,
        ensure_binary=lambda _dir, on_progress=None: fake_bin,
        find_binary=lambda _dir: fake_bin,
        tunnel_factory=_FakeCloudflaredTunnel,
        lan_ip_detector=lambda: "192.168.1.50",
    )
    origin_holder["fn"] = manager.active_public_origin
    security = LoopbackSecurityService(remote_security=sessions)
    services = ApiServices(
        security=security,
        accounts=accounts,
        capabilities=InstanceCapabilities.for_mode(RuntimeMode.LOCAL),
        remote_access=manager,
    )
    app = create_app(services)
    return app, manager, engine


def test_config_validators_and_platform_specs() -> None:
    assert validate_mode("cloudflare") == "cloudflare"
    assert validate_mode("LAN") == "lan"
    assert validate_mode("custom") == "custom"
    with pytest.raises(RemoteAccessError):
        validate_mode("invalid")

    assert validate_port(49210) == 49210
    with pytest.raises(RemoteAccessError):
        validate_port(80)

    assert validate_custom_url("https://orin.example.com/") == "https://orin.example.com"
    with pytest.raises(RemoteAccessError):
        validate_custom_url("http://insecure.example.com")
    with pytest.raises(RemoteAccessError):
        validate_custom_url("https://orin.example.com/subpath")

    win = cloudflared_download_spec(system="Windows", machine="AMD64")
    assert win.asset_name == "cloudflared-windows-amd64.exe"
    assert win.is_tgz is False
    mac = cloudflared_download_spec(system="Darwin", machine="arm64")
    assert mac.asset_name == "cloudflared-darwin-arm64.tgz"
    assert mac.is_tgz is True
    linux = cloudflared_download_spec(system="Linux", machine="x86_64")
    assert linux.asset_name == "cloudflared-linux-amd64"


def test_remote_access_end_to_end_security_boundary(tmp_path: Path) -> None:
    app, manager, engine = _build_local_remote_app(tmp_path)
    try:
        local_client = TestClient(app, client=("127.0.0.1", 50000))
        remote_client = TestClient(RemoteBoundaryApp(app), client=("127.0.0.1", 50001))

        # 1. Initial local status: stopped, no password yet
        st = local_client.get("/v1/remote-access/status")
        assert st.status_code == 200, st.text
        assert st.json()["running"] is False
        assert st.json()["password_configured"] is False
        assert st.json()["lan_ip"] == "192.168.1.50"

        # 2. Cannot start without a password (fail-closed)
        r_nopass = local_client.post("/v1/remote-access/start", json={"mode": "lan"})
        assert r_nopass.status_code == 400
        assert r_nopass.json()["error"]["code"] == "remote_password_required"

        # 3. Remote boundary is completely closed while stopped (no loopback bypass)
        assert remote_client.get("/v1/auth/me").status_code == 404
        assert remote_client.get("/v1/remote-access/status").status_code == 403
        assert remote_client.get("/v1/installation/status").status_code == 401

        # 4. 1-click start in LAN mode with password
        r_lan = local_client.post(
            "/v1/remote-access/start",
            json={"mode": "lan", "lan_port": 49222, "password": "minha-senha-super-segura"},
        )
        assert r_lan.status_code == 200, r_lan.text
        lan_data = r_lan.json()
        assert lan_data["running"] is True
        assert lan_data["mode"] == "lan"
        assert lan_data["public_url"] == "http://192.168.1.50:49222"
        assert lan_data["password_configured"] is True

        # 5. Even when running, anonymous traffic on the remote boundary NEVER gets loopback trust!
        assert remote_client.get("/v1/installation/status").status_code == 401
        assert remote_client.get("/v1/auth/me").status_code == 401

        # Defense in depth: spoofed Cloudflare header on local port is also refused without credentials
        assert local_client.get("/v1/installation/status", headers={"CF-Connecting-IP": "1.2.3.4"}).status_code == 401

        # 6. Local desktop generates a pairing QR code
        qr_res = local_client.post("/v1/remote-access/pairing-code", json={})
        assert qr_res.status_code == 201, qr_res.text
        qr_data = qr_res.json()
        assert qr_data["qr_payload"].startswith("orin://pair?server=http://192.168.1.50:49222&code=")

        # 7. Mobile app pairs over the remote boundary using the ephemeral code
        pair_res = remote_client.post(
            "/v1/auth/devices/pair",
            json={
                "pairing_code": qr_data["pairing_code"],
                "device_name": "Pixel do Carlos",
                "platform": "android",
            },
        )
        assert pair_res.status_code == 201, pair_res.text
        pair_body = pair_res.json()
        access_token = pair_body["access_token"]
        refresh_token = pair_body["refresh_token"]
        device_id = pair_body["device"]["device_id"]
        dev_headers = {"Authorization": f"Bearer {access_token}"}

        # 8. Mobile app calls /v1/auth/me and /v1/auth/stream-ticket with its Bearer token
        me_res = remote_client.get("/v1/auth/me", headers=dev_headers)
        assert me_res.status_code == 200, me_res.text
        assert me_res.json()["user"]["user_id"] == FIRST_USER_ID

        ticket_res = remote_client.post(
            "/v1/auth/stream-ticket",
            json={"purpose": "sse.mobile"},
            headers=dev_headers,
        )
        assert ticket_res.status_code == 201, ticket_res.text

        # 9. Remote device CANNOT manage remote-access settings or generate new pairing codes (403)
        assert remote_client.get("/v1/remote-access/status", headers=dev_headers).status_code == 403
        assert remote_client.post("/v1/remote-access/stop", headers=dev_headers).status_code == 403
        assert remote_client.post("/v1/remote-access/pairing-code", json={}, headers=dev_headers).status_code == 403

        # 10. Refresh rotation works over the remote boundary
        ref_res = remote_client.post("/v1/auth/devices/refresh", json={"refresh_token": refresh_token})
        assert ref_res.status_code == 200, ref_res.text
        access_token_2 = ref_res.json()["access_token"]
        assert remote_client.get("/v1/auth/me", headers={"Authorization": f"Bearer {access_token_2}"}).status_code == 200

        # 11. Local desktop lists and revokes the paired mobile device -> immediate 401
        list_res = local_client.get("/v1/remote-access/devices")
        assert list_res.status_code == 200
        assert len(list_res.json()["items"]) == 1
        assert list_res.json()["items"][0]["device_name"] == "Pixel do Carlos"

        del_res = local_client.delete(f"/v1/remote-access/devices/{device_id}")
        assert del_res.status_code == 204
        assert remote_client.get("/v1/auth/me", headers={"Authorization": f"Bearer {access_token_2}"}).status_code == 401

        # 12. Switch to Custom HTTPS URL mode
        r_custom = local_client.post(
            "/v1/remote-access/start",
            json={"mode": "custom", "custom_url": "https://pc.meudominio.com", "lan_port": 49230},
        )
        assert r_custom.status_code == 200, r_custom.text
        assert r_custom.json()["public_url"] == "https://pc.meudominio.com"
        assert r_custom.json()["local_bind_url"] == "http://127.0.0.1:49230"

        # 13. Switch to Cloudflare 1-click mode (background worker resolves fake trycloudflare URL)
        r_cf = local_client.post("/v1/remote-access/start", json={"mode": "cloudflare"})
        assert r_cf.status_code == 200, r_cf.text
        if manager._worker_thread is not None:
            manager._worker_thread.join(timeout=5.0)
        st_cf = local_client.get("/v1/remote-access/status").json()
        assert st_cf["running"] is True
        assert st_cf["public_url"] == "https://calm-orin-test.trycloudflare.com"

        # 14. Stop shuts everything down
        st_stop = local_client.post("/v1/remote-access/stop").json()
        assert st_stop["running"] is False
        assert st_stop["public_url"] is None
    finally:
        manager.shutdown()
        engine.dispose()


def test_cloudflared_waits_for_registration_and_probes_tunnel_health(tmp_path: Path) -> None:
    import threading
    from urllib.error import URLError

    from agentos.remote_access.cloudflared import CloudflaredTunnelProcess, probe_tunnel_health

    class _FakeResp:
        def __init__(self, status: int) -> None:
            self.status = status

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    attempts = {"count": 0}

    def _flaky_opener(_req: Any, timeout: float = 4.0) -> _FakeResp:
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise URLError("temporary NXDOMAIN")
        return _FakeResp(200)

    assert (
        probe_tunnel_health(
            "https://demo-tunnel.trycloudflare.com",
            timeout=5.0,
            interval=0.05,
            opener=_flaky_opener,
        )
        is True
    )
    assert attempts["count"] == 3

    # Verify CloudflaredTunnelProcess observes both URL and Registered tunnel connection
    registered_seen = threading.Event()

    class _FakeProc:
        def __init__(self) -> None:
            self._alive = True
            self._lines = iter(
                [
                    "INF |  https://ready-edge-orin.trycloudflare.com  |\n",
                    "INF Registered tunnel connection connIndex=0\n",
                ]
            )
            self.stdout = self._iter_lines()

        def _iter_lines(self):
            for line in self._lines:
                if "Registered tunnel connection" in line:
                    registered_seen.set()
                yield line
            # Keep alive until terminated
            while self._alive:
                threading.Event().wait(0.05)

        def poll(self) -> int | None:
            return None if self._alive else 0

        def wait(self, timeout: float | None = None) -> int:
            while self._alive:
                threading.Event().wait(0.05)
            return 0

        def terminate(self) -> None:
            self._alive = False

        def kill(self) -> None:
            self._alive = False

    fake_proc = _FakeProc()
    fake_bin = tmp_path / "cloudflared"
    fake_bin.write_bytes(b"bin")
    proc_wrapper = CloudflaredTunnelProcess(
        fake_bin,
        "http://127.0.0.1:49200",
        popen=lambda *args, **kwargs: fake_proc,  # type: ignore[return-value]
    )
    try:
        url = proc_wrapper.start(timeout=5.0)
        assert url == "https://ready-edge-orin.trycloudflare.com"
        assert registered_seen.is_set()
    finally:
        proc_wrapper.stop()
