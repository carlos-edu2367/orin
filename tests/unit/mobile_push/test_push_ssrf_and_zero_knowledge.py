"""Unit tests for mobile push SSRF protection, DNS pinning, Zero-Knowledge payloads, and dispatcher."""
from __future__ import annotations

import json
import socket
from datetime import UTC, datetime
from typing import Any

import httpcore
import httpx
import pytest

from agentos.accounts.devices import DeviceSessionStore
from agentos.accounts.store import UserStore
from agentos.mobile_push import (
    WAKE_PAYLOAD_KEYS,
    MobilePushDispatcher,
    PinnedHttpsTransport,
    PinnedSyncBackend,
    PushUrlValidationError,
    RelayEnvelope,
    WakePayload,
    compute_server_id_hash,
    resolve_relay_url,
    should_deliver_for_policy,
    supported_push_modes,
    validate_push_url,
)
from agentos.persistence.postgres.migrate import upgrade
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.persistence.sqlite import create_local_engine

TEST_KEY = "wYIYy1yzr2r_LRw2P0FE8zpO6zRQmYtP6cn0FdOtBOA="


def _addrinfo_for(*ips: str):
    def _resolver(host: str, port: int, type: int = 0) -> list[Any]:  # noqa: A002
        results = []
        for ip in ips:
            family = socket.AF_INET6 if ":" in ip else socket.AF_INET
            sockaddr = (ip, port, 0, 0) if family == socket.AF_INET6 else (ip, port)
            results.append((family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr))
        return results

    return _resolver


@pytest.mark.parametrize(
    "url,ips",
    [
        ("http://push.example.com/hook", ("93.184.216.34",)),
        ("ftp://push.example.com/hook", ("93.184.216.34",)),
        ("https://user:pass@push.example.com/hook", ("93.184.216.34",)),
        ("https://push.example.com:8080/hook", ("93.184.216.34",)),
        ("https://push.example.com:80/hook", ("93.184.216.34",)),
        ("https://push.example.com:4443/hook", ("93.184.216.34",)),
        ("https://127.0.0.1/hook", ("127.0.0.1",)),
        ("https://localhost/hook", ("127.0.0.1",)),
        ("https://internal.local/hook", ("10.0.0.1",)),
        ("https://internal.local/hook", ("172.16.0.5",)),
        ("https://internal.local/hook", ("192.168.1.10",)),
        ("https://metadata.internal/hook", ("169.254.169.254",)),
        ("https://cgnat.internal/hook", ("100.64.0.1",)),
        ("https://cgnat2.internal/hook", ("100.127.255.254",)),
        ("https://zero.internal/hook", ("0.0.0.0",)),
        ("https://multicast.internal/hook", ("224.0.0.1",)),
        ("https://v6-loopback.internal/hook", ("::1",)),
        ("https://v6-ula.internal/hook", ("fc00::1",)),
        ("https://v6-ula2.internal/hook", ("fd12:3456::1",)),
        ("https://v6-linklocal.internal/hook", ("fe80::1",)),
        ("https://v4mapped-loopback.internal/hook", ("::ffff:127.0.0.1",)),
        ("https://v4mapped-meta.internal/hook", ("::ffff:169.254.169.254",)),
        ("https://v4mapped-cgnat.internal/hook", ("::ffff:100.64.0.1",)),
        ("https://v4mapped-rfc1918.internal/hook", ("::ffff:10.0.0.42",)),
        # Mixed public + private A/AAAA records MUST be rejected as a whole
        ("https://dual-rebind.example.com/hook", ("93.184.216.34", "127.0.0.1")),
        ("https://dual-rebind6.example.com/hook", ("93.184.216.34", "::ffff:169.254.169.254")),
    ],
)
def test_validate_push_url_rejects_ssrf_and_invalid_targets(url: str, ips: tuple[str, ...]) -> None:
    with pytest.raises(PushUrlValidationError):
        validate_push_url(url, resolver=_addrinfo_for(*ips))


def test_validate_push_url_accepts_public_https_443_and_8443() -> None:
    t443 = validate_push_url("https://relay.orin.example/v1/wake", resolver=_addrinfo_for("93.184.216.34"))
    assert t443.scheme == "https"
    assert t443.host == "relay.orin.example"
    assert t443.port == 443
    assert t443.pinned_ip == "93.184.216.34"
    assert t443.resolved_ips == ("93.184.216.34",)

    t8443 = validate_push_url(
        "https://ntfy.example.org:8443/up-topic",
        resolver=_addrinfo_for("2606:2800:220:1:248:1893:25c8:1946", "93.184.216.34"),
    )
    assert t8443.port == 8443
    assert t8443.pinned_ip == "2606:2800:220:1:248:1893:25c8:1946"
    assert len(t8443.resolved_ips) == 2


def test_pinned_sync_backend_dials_pinned_ip_not_hostname(monkeypatch) -> None:
    """Verify PinnedSyncBackend replaces TCP connect host with pinned_ip while preserving httpcore SNI."""
    dialed: list[tuple[str, int]] = []

    class _DummyStream(httpcore.NetworkStream):
        def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
            return b""

        def write(self, buffer: bytes, timeout: float | None = None) -> None:
            return None

        def close(self) -> None:
            return None

        def start_tls(self, ssl_context, server_hostname=None, timeout=None):  # noqa: ANN001, ANN201
            return self

        def get_extra_info(self, info: str) -> Any:
            return None

    def _fake_parent_connect(self, host: str, port: int, **kwargs):  # noqa: ANN001, ANN202
        dialed.append((host, port))
        return _DummyStream()

    monkeypatch.setattr(httpcore._backends.sync.SyncBackend, "connect_tcp", _fake_parent_connect)

    backend = PinnedSyncBackend(
        pinned_ip="93.184.216.34",
        expected_host="push.example.com",
        expected_port=443,
    )
    stream = backend.connect_tcp("push.example.com", 443, timeout=2.0)
    assert isinstance(stream, _DummyStream)
    assert dialed == [("93.184.216.34", 443)]

    with pytest.raises(httpcore.ConnectError):
        backend.connect_tcp("evil.example.com", 443)

    with pytest.raises(httpcore.ConnectError):
        backend.connect_tcp("push.example.com", 8443)


def test_pinned_https_transport_refuses_mismatched_host_or_scheme() -> None:
    target = validate_push_url("https://push.example.com/hook", resolver=_addrinfo_for("93.184.216.34"))
    transport = PinnedHttpsTransport(target)
    try:
        assert isinstance(transport.network_backend, PinnedSyncBackend)
        assert transport.network_backend.pinned_ip == "93.184.216.34"

        with pytest.raises(PushUrlValidationError):
            transport.handle_request(httpx.Request("POST", "http://push.example.com/hook"))

        with pytest.raises(PushUrlValidationError):
            transport.handle_request(httpx.Request("POST", "https://other.example.com/hook"))
    finally:
        transport.close()


def test_wake_payload_strict_zero_knowledge_contract() -> None:
    payload = WakePayload(
        protocol_version=1,
        server_id_hash=compute_server_id_hash("server-prod-1"),
        event_id="ev_opaque_123456",
        urgency="immediate",
        kind="wake",
        sent_at="2026-12-04T18:00:00+00:00",
    )
    data = payload.to_dict()
    assert set(data.keys()) == WAKE_PAYLOAD_KEYS
    assert len(data) == 6
    assert data["protocol_version"] == 1
    assert data["kind"] == "wake"
    assert len(str(data["server_id_hash"])) == 32

    env = RelayEnvelope(push_token="fcm_secret_tok_999", payload=payload).to_dict()
    assert set(env.keys()) == {"push_token", "payload"}
    assert set(env["payload"].keys()) == WAKE_PAYLOAD_KEYS  # type: ignore[union-attr]


def test_supported_push_modes_and_resolve_relay_url() -> None:
    assert resolve_relay_url({}) is None
    assert supported_push_modes({}) == ["direct_sse", "unified_push"]

    # Invalid / SSRF relay URL must be rejected and NOT advertise relay mode
    assert (
        resolve_relay_url(
            {"ORIN_PUSH_RELAY_URL": "https://127.0.0.1/relay"},
            resolver=_addrinfo_for("127.0.0.1"),
        )
        is None
    )
    assert supported_push_modes(
        {"ORIN_PUSH_RELAY_URL": "https://127.0.0.1/relay"},
        resolver=_addrinfo_for("127.0.0.1"),
    ) == ["direct_sse", "unified_push"]

    # Valid public HTTPS relay advertises relay first
    assert (
        resolve_relay_url(
            {"ORIN_PUSH_RELAY_URL": "https://relay.orin.example/v1/wake"},
            resolver=_addrinfo_for("93.184.216.34"),
        )
        == "https://relay.orin.example/v1/wake"
    )
    assert supported_push_modes(
        {"ORIN_PUSH_RELAY_URL": "https://relay.orin.example/v1/wake"},
        resolver=_addrinfo_for("93.184.216.34"),
    ) == ["relay", "direct_sse", "unified_push"]


def test_should_deliver_for_policy_matrix() -> None:
    assert should_deliver_for_policy("muted", "immediate", requires_approval=True) is False
    assert should_deliver_for_policy("all", "digest") is True
    assert should_deliver_for_policy("approvals_only", "normal", requires_approval=False) is False
    assert should_deliver_for_policy("approvals_only", "normal", requires_approval=True) is True
    assert should_deliver_for_policy("approvals_only", "immediate", requires_approval=False) is True
    assert should_deliver_for_policy("urgent_only", "normal", requires_approval=True) is False
    assert should_deliver_for_policy("urgent_only", "immediate", requires_approval=False) is True


def _make_store_and_device(tmp_path):
    engine = create_local_engine(f"sqlite:///{tmp_path / 'push.db'}")
    upgrade(engine)
    users = UserStore(engine)
    user = users.create(username="alice", password="very-long-password-123", role="admin")
    cipher = ProviderSecretCipher(TEST_KEY)
    devices = DeviceSessionStore(engine, cipher=cipher)
    pair = devices.pair_with_password(
        username="alice",
        password="very-long-password-123",
        device_name="Pixel 9",
        platform="android",
        users=users,
        push_token="fcm_tok_secret_abc",
    )
    return engine, devices, cipher, user.user_id, pair.device


def test_dispatcher_relay_unconfigured_direct_sse_unified_push_and_redirects(tmp_path) -> None:
    engine, devices, cipher, user_id, device = _make_store_and_device(tmp_path)
    captured_requests: list[tuple[str, dict[str, Any], str]] = []

    def _mock_transport_factory(target):  # noqa: ANN001, ANN202
        def _handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            captured_requests.append((str(request.url), body, target.pinned_ip))
            if "redirect" in str(request.url):
                return httpx.Response(302, headers={"Location": "https://127.0.0.1/secret"})
            return httpx.Response(202, json={"ok": True})

        return httpx.MockTransport(_handler)

    # 1. Relay unconfigured -> clean status="unconfigured", zero HTTP requests
    dispatcher_no_relay = MobilePushDispatcher(
        engine,
        device_store=devices,
        cipher=cipher,
        env={},
        instance_id="inst-1",
        transport_factory=_mock_transport_factory,
        resolver=_addrinfo_for("93.184.216.34"),
    )
    res_unconf = dispatcher_no_relay.send_wake_to_device(
        user_id,
        device,
        event_id="ev_001",
        urgency="immediate",
    )
    assert res_unconf.status == "unconfigured"
    assert res_unconf.mode == "relay"
    assert captured_requests == []

    # 2. Relay configured -> posts strict RelayEnvelope with 6-field Zero-Knowledge WakePayload
    dispatcher_relay = MobilePushDispatcher(
        engine,
        device_store=devices,
        cipher=cipher,
        relay_url="https://relay.orin.example/v1/wake",
        instance_id="inst-1",
        transport_factory=_mock_transport_factory,
        resolver=_addrinfo_for("93.184.216.34"),
        clock=lambda: datetime(2026, 12, 4, 18, 0, tzinfo=UTC),
    )
    res_relay = dispatcher_relay.send_wake_to_device(
        user_id,
        device,
        event_id="ev_002",
        urgency="immediate",
    )
    assert res_relay.status == "sent"
    assert res_relay.http_status == 202
    assert len(captured_requests) == 1
    url, body, pinned_ip = captured_requests[0]
    assert url == "https://relay.orin.example/v1/wake"
    assert pinned_ip == "93.184.216.34"
    assert set(body.keys()) == {"push_token", "payload"}
    assert body["push_token"] == "fcm_tok_secret_abc"
    assert set(body["payload"].keys()) == WAKE_PAYLOAD_KEYS
    for forbidden in ("title", "summary", "body", "content", "user_id", "project_name", user_id):
        assert forbidden not in json.dumps(body)

    # 3. Direct SSE -> zero outbound HTTP, status="queued_sse"
    sse_device = devices.update_push_config(user_id, device.device_id, push_mode="direct_sse")
    assert sse_device is not None
    res_sse = dispatcher_relay.send_wake_to_device(user_id, sse_device, event_id="ev_003")
    assert res_sse.status == "queued_sse"
    assert res_sse.mode == "direct_sse"
    assert len(captured_requests) == 1

    # 4. UnifiedPush -> posts ONLY the 6-key WakePayload (NO push_token!)
    up_device = devices.update_push_config(
        user_id,
        device.device_id,
        push_mode="unified_push",
        push_endpoint_url="https://ntfy.example.org/up_123",
    )
    assert up_device is not None
    res_up = dispatcher_relay.send_wake_to_device(user_id, up_device, event_id="ev_004", urgency="normal")
    assert res_up.status == "sent"
    assert len(captured_requests) == 2
    up_url, up_body, _ = captured_requests[1]
    assert up_url == "https://ntfy.example.org/up_123"
    assert set(up_body.keys()) == WAKE_PAYLOAD_KEYS
    assert "push_token" not in up_body

    # 5. Redirect response -> rejected with status="failed" and error="redirect_rejected"
    redir_device = devices.update_push_config(
        user_id,
        device.device_id,
        push_mode="unified_push",
        push_endpoint_url="https://ntfy.example.org/redirect",
    )
    assert redir_device is not None
    res_redir = dispatcher_relay.send_wake_to_device(user_id, redir_device, event_id="ev_005")
    assert res_redir.status == "failed"
    assert res_redir.http_status == 302
    assert res_redir.error == "redirect_rejected"

    # 6. Policy suppression -> zero outbound HTTP
    quiet_device = devices.update_push_config(
        user_id,
        device.device_id,
        push_mode="unified_push",
        push_endpoint_url="https://ntfy.example.org/up_123",
        push_urgency_policy="urgent_only",
    )
    assert quiet_device is not None
    before_count = len(captured_requests)
    res_supp = dispatcher_relay.send_wake_to_device(
        user_id, quiet_device, event_id="ev_006", urgency="normal", requires_approval=True
    )
    assert res_supp.status == "suppressed"
    assert len(captured_requests) == before_count

    # 7. SSRF relay URL -> rejected cleanly, zero outbound HTTP
    dispatcher_ssrf_relay = MobilePushDispatcher(
        engine,
        device_store=devices,
        cipher=cipher,
        relay_url="https://169.254.169.254/latest/meta-data",
        transport_factory=_mock_transport_factory,
        resolver=_addrinfo_for("169.254.169.254"),
    )
    relay_dev = devices.update_push_config(
        user_id, device.device_id, push_mode="relay", push_urgency_policy="all"
    )
    assert relay_dev is not None
    res_ssrf = dispatcher_ssrf_relay.send_wake_to_device(user_id, relay_dev, event_id="ev_007")
    assert res_ssrf.status == "failed"
    assert len(captured_requests) == before_count


def test_resolve_relay_url_ttl_cache_avoids_repeated_dns_and_bypasses_custom_resolver(monkeypatch) -> None:
    """MINOR #10: resolve_relay_url(validate=True) caches DNS checks for 60s when resolver is None and bypasses cache for custom resolvers."""
    from agentos.mobile_push import dispatcher as disp_mod

    disp_mod.clear_relay_url_cache()
    dns_calls = 0

    def _counting_getaddrinfo(host: str, port: int, type: int = 0) -> list[Any]:  # noqa: A002
        nonlocal dns_calls
        dns_calls += 1
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", _counting_getaddrinfo)
    fake_now = [1000.0]
    monkeypatch.setattr(disp_mod.time, "monotonic", lambda: fake_now[0])

    env = {"ORIN_PUSH_RELAY_URL": "https://relay-cache-test.orin.example/v1/wake"}
    first = resolve_relay_url(env, validate=True)
    second = resolve_relay_url(env, validate=True)
    assert first == "https://relay-cache-test.orin.example/v1/wake"
    assert second == first
    assert dns_calls == 1

    # Passing a custom resolver MUST bypass the cache
    custom_calls = 0

    def _custom_resolver(host: str, port: int, type: int = 0) -> list[Any]:  # noqa: A002
        nonlocal custom_calls
        custom_calls += 1
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", port))]

    assert resolve_relay_url(env, resolver=_custom_resolver, validate=True) is None
    assert custom_calls == 1
    assert dns_calls == 1

    # After 60s TTL expires, cache refreshes via socket.getaddrinfo
    fake_now[0] += 61.0
    third = resolve_relay_url(env, validate=True)
    assert third == "https://relay-cache-test.orin.example/v1/wake"
    assert dns_calls == 2
    disp_mod.clear_relay_url_cache()
