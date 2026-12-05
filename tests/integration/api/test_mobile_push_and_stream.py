"""Integration tests for WS5.2 mobile push registration, notifications, compatibility, mobile SSE stream, and presence."""
from __future__ import annotations

import json
import socket
import threading
import time
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import Request
from sqlalchemy import insert

from agentos.api.mobile_push_routes import register_mobile_push_routes
from agentos.api.security import AuthenticatedPrincipal, PasswordChangeRequiredError
from agentos.configuration.capabilities import InstanceCapabilities
from agentos.configuration.mode import RuntimeMode
from agentos.events.signal_bus import get_activity_signal_bus
from agentos.installation import reset_cached_paths
from agentos.mobile_push import WAKE_PAYLOAD_KEYS, MobilePushDispatcher, PresenceStore
from agentos.mobile_push.dispatcher import compute_server_id_hash, resolve_instance_server_id_hash
from agentos.persistence.postgres.schema import (
    pulse_events,
    pulse_initiatives,
    pulse_instances,
    pulse_notification_deliveries,
)
from agentos.version import __version__
from tests.integration.server_world import PASSWORD, build_server_world


def _fake_resolver(host: str, port: int, type: int = 0) -> list[Any]:  # noqa: A002
    mapping = {
        "127.0.0.1": "127.0.0.1",
        "localhost": "127.0.0.1",
        "169.254.169.254": "169.254.169.254",
        "ntfy.example.org": "93.184.216.34",
        "relay.orin.example": "93.184.216.35",
    }
    ip = mapping.get(host.lower(), "93.184.216.34")
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    sockaddr = (ip, port, 0, 0) if family == socket.AF_INET6 else (ip, port)
    return [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr)]


def _parse_sse(raw_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    for line in raw_text.splitlines():
        if not line.strip():
            if current:
                events.append(current)
                current = {}
            continue
        if line.startswith("id:"):
            current["id"] = line[3:].strip()
        elif line.startswith("event:"):
            current["event"] = line[6:].strip()
        elif line.startswith("data:"):
            raw_data = line[5:].strip()
            try:
                current["data"] = json.loads(raw_data)
            except ValueError:
                current["data"] = raw_data
    if current:
        events.append(current)
    return events


def _mount_mobile_push_routes(world, captured_pushes: list[tuple[str, dict[str, Any]]]) -> None:
    services = world.services

    def _mock_transport_factory(_target):  # noqa: ANN001, ANN202
        def _handler(request: httpx.Request) -> httpx.Response:
            captured_pushes.append((str(request.url), json.loads(request.content.decode("utf-8"))))
            return httpx.Response(202, json={"ok": True})

        return httpx.MockTransport(_handler)

    services.mobile_push_resolver = _fake_resolver
    services.mobile_push_dispatcher = MobilePushDispatcher(
        world.engine,
        device_store=services.accounts.devices,
        instance_id="test-server-1",
        transport_factory=_mock_transport_factory,
        resolver=_fake_resolver,
    )
    services.presence_store = PresenceStore(world.engine)

    def _principal_for(
        request: Request,
        *,
        mutable: bool = False,
        allow_pending_password: bool = False,
    ) -> AuthenticatedPrincipal:
        authorization = request.headers.get("authorization", "")
        bearer = authorization[7:] if authorization.lower().startswith("bearer ") else None
        principal = services.security.authenticate(
            bearer_token=bearer,
            session_id=request.cookies.get("agentos_session"),
        )
        scopes = getattr(principal, "scopes", frozenset())
        if "password_change" in scopes and "api" not in scopes and not allow_pending_password:
            raise PasswordChangeRequiredError("password change required")
        if mutable:
            services.security.validate_csrf(
                principal,
                request.headers.get("x-csrf-token"),
                request.headers.get("origin"),
            )
        return principal

    register_mobile_push_routes(world.app, services, _principal_for)


@pytest.fixture()
def mobile_world(tmp_path, monkeypatch):
    monkeypatch.delenv("ORIN_PUSH_RELAY_URL", raising=False)
    monkeypatch.delenv("ORIN_MOBILE_MIN_APK_VERSION", raising=False)
    monkeypatch.delenv("ORIN_MOBILE_LATEST_APK_VERSION", raising=False)
    monkeypatch.delenv("ORIN_MOBILE_APK_DOWNLOAD_URL", raising=False)
    monkeypatch.delenv("ORIN_MOBILE_APK_SHA256", raising=False)
    world = build_server_world(tmp_path, monkeypatch)
    captured_pushes: list[tuple[str, dict[str, Any]]] = []
    _mount_mobile_push_routes(world, captured_pushes)
    yield world, captured_pushes
    reset_cached_paths()


def _pair_device(world, username: str, device_name: str, *, push_token: str | None = None) -> dict[str, Any]:
    client = world.client()
    resp = client.post(
        "/v1/auth/devices/pair",
        json={
            "username": username,
            "password": PASSWORD,
            "device_name": device_name,
            "platform": "android",
            "push_token": push_token,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _create_pat(user, name: str, scopes: list[str]) -> str:
    resp = user.api.post(
        "/v1/auth/pats",
        json={"name": name, "scopes": scopes},
        headers=user.headers(),
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["token"])


def test_b3_device_ownership_ssrf_and_push_lifecycle(mobile_world) -> None:
    world, captured_pushes = mobile_world
    alice = world.admin("alice")
    world.member("bob", admin=alice)

    dev_a1 = _pair_device(world, "alice", "Pixel 9", push_token="fcm_a1")
    dev_a2 = _pair_device(world, "alice", "Tablet A2", push_token="fcm_a2")
    dev_b1 = _pair_device(world, "bob", "Bob Phone", push_token="fcm_b1")

    a1_id = dev_a1["device"]["device_id"]
    a2_id = dev_a2["device"]["device_id"]
    b1_id = dev_b1["device"]["device_id"]
    a1_headers = {"Authorization": f"Bearer {dev_a1['access_token']}"}

    pat_read = _create_pat(alice, "read-only", ["pulse:read"])
    pat_interact = _create_pat(alice, "interact-only", ["pulse:interact"])
    pat_full = _create_pat(alice, "full-pat", ["code:full"])

    client = world.client()

    # 1. Device token can register its OWN device (with explicit or omitted device_id)
    ok_self = client.post(
        "/v1/mobile/push/register",
        json={
            "push_mode": "unified_push",
            "push_endpoint_url": "https://ntfy.example.org/alice-a1",
            "push_urgency_policy": "approvals_only",
            "push_locale": "pt-BR",
        },
        headers=a1_headers,
    )
    assert ok_self.status_code == 200, ok_self.text
    assert ok_self.json()["device"]["device_id"] == a1_id
    assert ok_self.json()["device"]["push_mode"] == "unified_push"
    assert ok_self.json()["device"]["push_endpoint_host"] == "ntfy.example.org"
    assert ok_self.json()["device"]["push_urgency_policy"] == "approvals_only"
    assert ok_self.json()["server_id_hash"] == compute_server_id_hash("test-server-1")

    # 2. Device token CANNOT mutate another device belonging to the SAME user -> 403
    forbid_sibling = client.post(
        "/v1/mobile/push/register",
        json={"device_id": a2_id, "push_mode": "direct_sse"},
        headers=a1_headers,
    )
    assert forbid_sibling.status_code == 403, forbid_sibling.text

    forbid_sibling_test = client.post(
        "/v1/mobile/push/test",
        json={"device_id": a2_id},
        headers=a1_headers,
    )
    assert forbid_sibling_test.status_code == 403, forbid_sibling_test.text

    forbid_sibling_del = client.delete(
        f"/v1/mobile/push/register/{a2_id}",
        headers=a1_headers,
    )
    assert forbid_sibling_del.status_code == 403, forbid_sibling_del.text

    # 3. Cross-user device_id ALWAYS returns 404 (preserving profile isolation)
    cross_dev = client.post(
        "/v1/mobile/push/register",
        json={"device_id": b1_id, "push_mode": "direct_sse"},
        headers=a1_headers,
    )
    assert cross_dev.status_code == 404, cross_dev.text

    cross_sess = alice.api.delete(f"/v1/mobile/push/register/{b1_id}", headers=alice.headers())
    assert cross_sess.status_code == 404, cross_sess.text

    # 4. PAT with pulse:read -> 403; PAT with pulse:interact (without code:full) -> 403 (B3)
    for tok in (pat_read, pat_interact):
        r = client.post(
            "/v1/mobile/push/register",
            json={"device_id": a1_id, "push_mode": "direct_sse"},
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert r.status_code == 403, r.text

        r_del = client.delete(
            f"/v1/mobile/push/register/{a1_id}",
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert r_del.status_code == 403, r_del.text

    # 5. PAT with code:full -> 200 on owned device, 404 on another user's device
    full_ok = client.post(
        "/v1/mobile/push/register",
        json={"device_id": a2_id, "push_mode": "direct_sse"},
        headers={"Authorization": f"Bearer {pat_full}"},
    )
    assert full_ok.status_code == 200, full_ok.text
    assert full_ok.json()["device"]["push_mode"] == "direct_sse"

    full_cross = client.post(
        "/v1/mobile/push/register",
        json={"device_id": b1_id, "push_mode": "direct_sse"},
        headers={"Authorization": f"Bearer {pat_full}"},
    )
    assert full_cross.status_code == 404, full_cross.text

    # 6. SSRF URLs rejected on registration -> 422
    for bad_url in (
        "http://ntfy.example.org/insecure",
        "https://127.0.0.1/loopback",
        "https://169.254.169.254/latest/meta-data",
        "https://ntfy.example.org:9000/bad-port",
    ):
        ssrf_resp = alice.api.post(
            "/v1/mobile/push/register",
            json={
                "device_id": a1_id,
                "push_mode": "unified_push",
                "push_endpoint_url": bad_url,
            },
            headers=alice.headers(),
        )
        assert ssrf_resp.status_code == 422, f"expected 422 for {bad_url}: {ssrf_resp.text}"

    # 7. Session can trigger test push on owned unified_push device -> delivers strict Zero-Knowledge payload
    test_resp = alice.api.post(
        "/v1/mobile/push/test",
        json={"device_id": a1_id, "urgency": "immediate"},
        headers=alice.headers(),
    )
    assert test_resp.status_code == 200, test_resp.text
    result = test_resp.json()["result"]
    assert result["status"] == "sent"
    assert result["mode"] == "unified_push"
    assert result["event_id"].startswith("ev_test_")
    assert len(captured_pushes) == 1
    sent_url, sent_body = captured_pushes[0]
    assert sent_url == "https://ntfy.example.org/alice-a1"
    assert set(sent_body.keys()) == WAKE_PAYLOAD_KEYS

    # 8. Unregister clears push config
    del_resp = alice.api.delete(f"/v1/mobile/push/register/{a1_id}", headers=alice.headers())
    assert del_resp.status_code == 200, del_resp.text
    cleared = del_resp.json()["device"]
    assert cleared["push_mode"] == "disabled"
    assert cleared["has_push_token"] is False
    assert cleared["has_push_endpoint"] is False


def test_local_mode_blocks_device_push_routes_with_404(mobile_world) -> None:
    world, _ = mobile_world
    alice = world.admin("alice")
    # Simulate local mode capabilities (user_admin=False)
    world.services.capabilities = InstanceCapabilities.for_mode(RuntimeMode.LOCAL)
    r_reg = alice.api.post(
        "/v1/mobile/push/register",
        json={"device_id": "dev-1", "push_mode": "direct_sse"},
        headers=alice.headers(),
    )
    assert r_reg.status_code == 404
    r_del = alice.api.delete("/v1/mobile/push/register/dev-1", headers=alice.headers())
    assert r_del.status_code == 404
    r_test = alice.api.post(
        "/v1/mobile/push/test",
        json={"device_id": "dev-1"},
        headers=alice.headers(),
    )
    assert r_test.status_code == 404


def test_mobile_notifications_fetch_and_cross_user_isolation(mobile_world) -> None:
    world, _ = mobile_world
    alice = world.admin("alice")
    bob = world.member("bob", admin=alice)
    dev_alice = _pair_device(world, "alice", "Alice Android")

    now = datetime.now(UTC)
    pulse_id = f"pls_{uuid4().hex[:10]}"
    init_id = f"ini_{uuid4().hex[:10]}"
    event_id = f"ev_{uuid4().hex[:16]}"
    with world.engine.begin() as conn:
        conn.execute(
            insert(pulse_instances).values(
                pulse_id=pulse_id,
                user_id=alice.user_id,
                slug="ops",
                is_primary=False,
                display_name="Ops Pulse",
                created_at=now,
                updated_at=now,
            )
        )
        conn.execute(
            insert(pulse_initiatives).values(
                initiative_id=init_id,
                user_id=alice.user_id,
                pulse_id=pulse_id,
                kind="proposal",
                state="awaiting_approval",
                urgency="immediate",
                title="Restart staging worker",
                summary_markdown="Queue depth exceeded threshold.",
                why_now="Backlog rising",
                dedupe_key=uuid4().hex[:16],
                tainted=True,
                created_at=now,
                updated_at=now,
            )
        )
        conn.execute(
            insert(pulse_notification_deliveries).values(
                delivery_id=f"dlv_{uuid4().hex[:12]}",
                user_id=alice.user_id,
                pulse_id=pulse_id,
                initiative_id=init_id,
                event_id=event_id,
                channel_kind="mobile_push",
                urgency="immediate",
                target_ref=f"device:{dev_alice['device']['device_id']}",
                status="sent",
                payload_summary_json=json.dumps(
                    {
                        "title": "Restart staging worker",
                        "summary": "Queue depth exceeded threshold.",
                        "actions": ["approve", "reject", "snooze", "open"],
                    }
                ),
                created_at=now,
                updated_at=now,
            )
        )

    # Alice device fetches full local payload -> 200
    client = world.client()
    ok = client.get(
        f"/v1/mobile/notifications/{event_id}",
        headers={"Authorization": f"Bearer {dev_alice['access_token']}"},
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["event_id"] == event_id
    assert body["pulse_id"] == pulse_id
    assert body["pulse_name"] == "Ops Pulse"
    assert body["initiative_id"] == init_id
    assert body["title"] == "Restart staging worker"
    assert body["summary"] == "Queue depth exceeded threshold."
    assert body["tainted"] is True
    assert body["urgency"] == "immediate"
    assert body["actions"] == ["approve", "reject", "snooze", "open"]
    assert body["status"] == "sent"

    # Bob CANNOT read Alice's notification -> 404
    cross = bob.api.get(f"/v1/mobile/notifications/{event_id}")
    assert cross.status_code == 404, cross.text


def test_mobile_compatibility_is_public_and_reflects_relay_config(mobile_world, monkeypatch) -> None:
    world, _ = mobile_world
    anon = world.client()

    r1 = anon.get("/v1/mobile/compatibility")
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["min_apk_version"] == "1.0.0"
    assert d1["latest_apk_version"] == __version__
    assert d1["apk_download_url"] == (
        f"https://github.com/carlos-edu2367/orin/releases/download/v{__version__}/orin-pulse-v{__version__}-universal.apk"
    )
    assert d1["releases_page_url"] == "https://github.com/carlos-edu2367/orin/releases/latest"
    assert d1["sha256"] is None
    assert d1["supported_push_modes"] == ["direct_sse", "unified_push"]
    assert d1["server_version"] == __version__
    assert d1["server_id_hash"] == compute_server_id_hash("test-server-1")

    # Auto-resolution from Ed25519-signed release.json populates version, apk_url and sha256 automatically
    monkeypatch.setenv("ORIN_MOBILE_APK_AUTO_RESOLVE", "1")
    monkeypatch.setattr(
        "agentos.installation.versions.read_android_apk_release",
        lambda **_: {
            "version": "1.1.0",
            "apk_url": "https://github.com/carlos-edu2367/orin/releases/download/v1.1.0/orin-pulse-v1.1.0-universal.apk",
            "sha256": "a" * 64,
        },
    )
    r_auto = anon.get("/v1/mobile/compatibility")
    assert r_auto.status_code == 200, r_auto.text
    d_auto = r_auto.json()
    assert d_auto["latest_apk_version"] == "1.1.0"
    assert d_auto["apk_download_url"].endswith("orin-pulse-v1.1.0-universal.apk")
    assert d_auto["sha256"] == "a" * 64
    monkeypatch.delenv("ORIN_MOBILE_APK_AUTO_RESOLVE", raising=False)

    monkeypatch.setenv("ORIN_PUSH_RELAY_URL", "https://relay.orin.example/v1/wake")
    monkeypatch.setenv("ORIN_MOBILE_MIN_APK_VERSION", "1.0.1")
    monkeypatch.setenv("ORIN_MOBILE_LATEST_APK_VERSION", "1.2.0")
    monkeypatch.setenv("ORIN_MOBILE_APK_DOWNLOAD_URL", "https://releases.orin.example/orin-1.2.0.apk")
    monkeypatch.setenv("ORIN_MOBILE_APK_SHA256", "abc123")

    r2 = anon.get("/v1/mobile/compatibility")
    assert r2.status_code == 200, r2.text
    d2 = r2.json()
    assert d2["min_apk_version"] == "1.0.1"
    assert d2["latest_apk_version"] == "1.2.0"
    assert d2["apk_download_url"] == "https://releases.orin.example/orin-1.2.0.apk"
    assert d2["sha256"] == "abc123"
    assert d2["supported_push_modes"] == ["relay", "direct_sse", "unified_push"]
    assert d2["server_id_hash"] == compute_server_id_hash("test-server-1")

    # Fallback when no custom dispatcher is attached uses resolve_instance_server_id_hash() (ORIN_INSTANCE_ID).
    original_dispatcher = world.services.mobile_push_dispatcher
    world.services.mobile_push_dispatcher = None
    monkeypatch.setenv("ORIN_INSTANCE_ID", "env-fallback-instance")
    try:
        r3 = anon.get("/v1/mobile/compatibility")
        assert r3.status_code == 200, r3.text
        assert r3.json()["server_id_hash"] == resolve_instance_server_id_hash()
        assert r3.json()["server_id_hash"] == compute_server_id_hash("env-fallback-instance")
    finally:
        world.services.mobile_push_dispatcher = original_dispatcher


def test_mobile_stream_ticket_filtering_cursor_isolation_and_revocation(mobile_world) -> None:
    world, _ = mobile_world
    alice = world.admin("alice")
    bob = world.member("bob", admin=alice)
    dev_alice = _pair_device(world, "alice", "Alice Stream Phone")
    alice_dev_headers = {"Authorization": f"Bearer {dev_alice['access_token']}"}
    client = world.client()

    # Seed pulse instances + events for Alice and Bob
    now = datetime.now(UTC)
    pulse_a = f"pls_{uuid4().hex[:10]}"
    pulse_b = f"pls_{uuid4().hex[:10]}"
    with world.engine.begin() as conn:
        conn.execute(
            insert(pulse_instances).values(
                pulse_id=pulse_a,
                user_id=alice.user_id,
                slug="main",
                is_primary=True,
                display_name="Alice Pulse",
                created_at=now,
                updated_at=now,
            )
        )
        conn.execute(
            insert(pulse_instances).values(
                pulse_id=pulse_b,
                user_id=bob.user_id,
                slug="main",
                is_primary=True,
                display_name="Bob Pulse",
                created_at=now,
                updated_at=now,
            )
        )
        r1 = conn.execute(
            insert(pulse_events).values(
                user_id=alice.user_id,
                pulse_id=pulse_a,
                event_type="pulse.initiative.created",
                payload_json=json.dumps({"initiative_id": "init-1"}),
                created_at=now,
            )
        )
        ev1_id = int(r1.inserted_primary_key[0])
        conn.execute(
            insert(pulse_events).values(
                user_id=alice.user_id,
                pulse_id=pulse_a,
                event_type="pulse.cycle.skipped",
                payload_json=json.dumps({"reason": "quiet"}),
                created_at=now,
            )
        )
        conn.execute(
            insert(pulse_events).values(
                user_id=bob.user_id,
                pulse_id=pulse_b,
                event_type="pulse.initiative.created",
                payload_json=json.dumps({"initiative_id": "bob-secret"}),
                created_at=now,
            )
        )
        r4 = conn.execute(
            insert(pulse_events).values(
                user_id=alice.user_id,
                pulse_id=pulse_a,
                event_type="notification.dismiss",
                payload_json=json.dumps({"event_id": "ev_abc"}),
                created_at=now,
            )
        )
        ev4_id = int(r4.inserted_primary_key[0])

    # 1. Wrong ticket purpose (sse.global) is rejected -> 401
    wrong_ticket = client.post(
        "/v1/auth/stream-ticket",
        json={"purpose": "sse.global"},
        headers=alice_dev_headers,
    )
    assert wrong_ticket.status_code == 201, wrong_ticket.text
    bad_stream = client.get(
        f"/v1/events/mobile-stream?ticket={wrong_ticket.json()['ticket']}&max_ticks=1&heartbeat_seconds=0.05"
    )
    assert bad_stream.status_code == 401, bad_stream.text

    # 2. Valid sse.mobile ticket with Last-Event-ID=pulse:0 receives ONLY Alice's mobile-relevant events
    ticket_resp = client.post(
        "/v1/auth/stream-ticket",
        json={"purpose": "sse.mobile"},
        headers=alice_dev_headers,
    )
    assert ticket_resp.status_code == 201, ticket_resp.text
    stream_resp = client.get(
        f"/v1/events/mobile-stream?ticket={ticket_resp.json()['ticket']}&max_ticks=1&heartbeat_seconds=0.05",
        headers={"Last-Event-ID": "pulse:0"},
    )
    assert stream_resp.status_code == 200, stream_resp.text
    frames = _parse_sse(stream_resp.text)
    event_types = [f["event"] for f in frames if f.get("event") != "heartbeat"]
    assert event_types == ["pulse.initiative.created", "notification.dismiss"]
    assert "bob-secret" not in stream_resp.text
    assert "pulse.cycle.skipped" not in stream_resp.text

    # 3. Cursor resumption via Last-Event-ID skips ev1 and returns only ev4
    ticket2 = client.post(
        "/v1/auth/stream-ticket",
        json={"purpose": "sse.mobile"},
        headers=alice_dev_headers,
    )
    assert ticket2.status_code == 201
    resumed = client.get(
        f"/v1/events/mobile-stream?ticket={ticket2.json()['ticket']}&max_ticks=1&heartbeat_seconds=0.05",
        headers={"Last-Event-ID": f"pulse:{ev1_id}"},
    )
    assert resumed.status_code == 200
    resumed_frames = [f for f in _parse_sse(resumed.text) if f.get("event") != "heartbeat"]
    assert len(resumed_frames) == 1
    assert resumed_frames[0]["id"] == f"pulse:{ev4_id}"
    assert resumed_frames[0]["event"] == "notification.dismiss"

    # 4. Real-time revocation terminates an active mobile-stream before max_ticks completes
    ticket3 = client.post(
        "/v1/auth/stream-ticket",
        json={"purpose": "sse.mobile"},
        headers=alice_dev_headers,
    )
    assert ticket3.status_code == 201
    bus = get_activity_signal_bus()
    alice_device_id = dev_alice["device"]["device_id"]

    def _revoke_shortly() -> None:
        time.sleep(0.08)
        world.services.accounts.devices.revoke_device(alice.user_id, alice_device_id)
        bus.notify(f"user:{alice.user_id}", touch_pulse=False)

    revoker = threading.Thread(target=_revoke_shortly, daemon=True)
    revoker.start()
    revoked_stream = client.get(
        f"/v1/events/mobile-stream?ticket={ticket3.json()['ticket']}&max_ticks=10&heartbeat_seconds=0.05",
        headers={"Last-Event-ID": f"pulse:{ev4_id}"},
    )
    revoker.join(timeout=2.0)
    assert revoked_stream.status_code == 200
    hb_frames = [f for f in _parse_sse(revoked_stream.text) if f.get("event") == "heartbeat"]
    assert 1 <= len(hb_frames) < 10


def test_presence_heartbeat_route_and_scope_enforcement(mobile_world) -> None:
    world, _ = mobile_world
    alice = world.admin("alice")
    pat_read = _create_pat(alice, "read-presence", ["pulse:read"])
    client = world.client()

    # pulse:read PAT cannot write presence -> 403
    denied = client.post(
        "/v1/presence/heartbeat",
        json={"surface": "web", "client_id": "tab-1", "window_focused": True},
        headers={"Authorization": f"Bearer {pat_read}"},
    )
    assert denied.status_code == 403, denied.text

    # Authenticated session records heartbeat -> 200 and updates PresenceStore
    ok = alice.api.post(
        "/v1/presence/heartbeat",
        json={
            "surface": "web",
            "client_id": "tab-primary",
            "window_focused": True,
            "active_conversation_id": "conv-42",
        },
        headers=alice.headers(),
    )
    assert ok.status_code == 200, ok.text
    record = ok.json()["presence"]
    assert record["surface"] == "web"
    assert record["client_id"] == "tab-primary"
    assert record["window_focused"] is True
    assert record["active_conversation_id"] == "conv-42"
    assert world.services.presence_store.is_user_actively_present(alice.user_id) is True

    # Blur updates focus to False
    blur = alice.api.post(
        "/v1/presence/heartbeat",
        json={"surface": "web", "client_id": "tab-primary", "window_focused": False},
        headers=alice.headers(),
    )
    assert blur.status_code == 200, blur.text
    assert world.services.presence_store.is_user_actively_present(alice.user_id) is False


def test_relay_whitespace_push_token_returns_422_and_preserves_stored_token(mobile_world) -> None:
    """MINOR #8: Whitespace-only push_token in relay mode returns HTTP 422 (invalid_push_token) without wiping stored token."""
    world, _ = mobile_world
    alice = world.admin("alice")
    dev = _pair_device(world, "alice", "Relay Phone")
    dev_id = dev["device"]["device_id"]

    # 1. Store a valid encrypted push token in relay mode
    ok_resp = alice.api.post(
        "/v1/mobile/push/register",
        json={
            "device_id": dev_id,
            "push_mode": "relay",
            "push_token": "fcm_valid_secret_token_xyz",
        },
        headers=alice.headers(),
    )
    assert ok_resp.status_code == 200, ok_resp.text
    assert ok_resp.json()["device"]["has_push_token"] is True
    assert world.services.accounts.devices.get_decrypted_push_token(alice.user_id, dev_id) == "fcm_valid_secret_token_xyz"

    # 2. Sending whitespace-only push_token MUST return 422 invalid_push_token and NOT wipe the stored token
    for bad_token in ("", "   ", "\t\n "):
        bad_resp = alice.api.post(
            "/v1/mobile/push/register",
            json={
                "device_id": dev_id,
                "push_mode": "relay",
                "push_token": bad_token,
            },
            headers=alice.headers(),
        )
        assert bad_resp.status_code == 422, bad_resp.text
        assert bad_resp.json()["error"]["code"] == "invalid_push_token"

    assert world.services.accounts.devices.get_decrypted_push_token(alice.user_id, dev_id) == "fcm_valid_secret_token_xyz"
