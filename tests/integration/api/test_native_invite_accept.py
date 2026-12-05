"""Integration tests for atomic native device invite acceptance (WS6.1)."""
from __future__ import annotations

import pytest

from agentos.accounts.devices import DEFAULT_DEVICE_SCOPES
from tests.integration.server_world import ORIGIN, PASSWORD, build_server_world


@pytest.fixture()
def world(tmp_path, monkeypatch):
    w = build_server_world(tmp_path, monkeypatch)
    yield w
    w.engine.dispose()


def _create_invite(world, admin, *, role: str = "member", max_uses: int = 1) -> str:
    resp = admin.api.post(
        "/v1/admin/invites",
        json={
            "suggested_display_name": "Invited User",
            "role": role,
            "default_ui_locale": "en",
            "default_preferred_language": "en",
            "max_uses": max_uses,
        },
        headers=admin.headers(),
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["token"])


def test_native_invite_accept_422_pre_db_validation_preserves_invite(world) -> None:
    admin = world.admin("alice")
    token = _create_invite(world, admin, max_uses=1)
    client = world.client()

    invalid_payloads = [
        {
            "username": "bob_ws",
            "password": PASSWORD,
            "device_name": "   ",
            "platform": "android",
        },
        {
            "username": "bob_empty",
            "password": PASSWORD,
            "device_name": "",
            "platform": "android",
        },
        {
            "username": "bob_no_platform",
            "password": PASSWORD,
            "device_name": "Pixel 9",
        },
        {
            "username": "bob_no_name",
            "password": PASSWORD,
            "platform": "android",
        },
        {
            "username": "bob_push_only",
            "password": PASSWORD,
            "push_token": "fcm_token_abc",
        },
        {
            "username": "bob_push_ws",
            "password": PASSWORD,
            "device_name": "Pixel 9",
            "platform": "android",
            "push_token": "   ",
        },
    ]

    for body in invalid_payloads:
        resp = client.post(f"/v1/auth/invites/{token}/accept", json=body)
        assert resp.status_code == 422, f"expected 422 for {body}, got {resp.status_code}: {resp.text}"
        assert world.services.accounts.users.find_for_login(body["username"]) is None

    # Invite must remain completely unconsumed after all 422 rejections.
    preview = client.get(f"/v1/auth/invites/{token}")
    assert preview.status_code == 200, preview.text
    assert preview.json()["remaining_uses"] == 1


@pytest.mark.parametrize(
    "bad_headers",
    [
        {"Origin": ""},
        {"Origin": "https://evil.example"},
        {"Origin": ORIGIN},
        {"Cookie": "a=b"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Mode": "cors"},
    ],
)
def test_native_invite_accept_rejects_browser_headers_by_presence(world, bad_headers) -> None:
    admin = world.admin("alice")
    token = _create_invite(world, admin, max_uses=1)
    client = world.client()

    resp = client.post(
        f"/v1/auth/invites/{token}/accept",
        json={
            "username": "browser_abuse",
            "password": PASSWORD,
            "device_name": "Pixel 9",
            "platform": "android",
        },
        headers=bad_headers,
    )
    assert resp.status_code == 403, f"expected 403 for headers {bad_headers}, got {resp.status_code}: {resp.text}"

    # Invite must NOT be consumed on 403.
    preview = client.get(f"/v1/auth/invites/{token}")
    assert preview.status_code == 200, preview.text
    assert preview.json()["remaining_uses"] == 1
    assert world.services.accounts.users.find_for_login("browser_abuse") is None


def test_native_invite_accept_succeeds_without_cookie_and_grants_pulse_access(world) -> None:
    admin = world.admin("alice")
    token = _create_invite(world, admin, role="member", max_uses=1)
    client = world.client()

    resp = client.post(
        f"/v1/auth/invites/{token}/accept",
        json={
            "username": "maria",
            "password": PASSWORD,
            "display_name": "Maria Mobile",
            "device_name": "Pixel 9 Pro",
            "platform": "android",
            "push_token": "fcm_maria_token_123",
        },
    )
    assert resp.status_code == 201, resp.text
    assert "set-cookie" not in {k.lower() for k in resp.headers.keys()}
    assert resp.headers.get("cache-control") == "no-store"

    body = resp.json()
    assert body["token_type"] == "Bearer"
    assert isinstance(body["access_token"], str) and body["access_token"].startswith("orin_dev_")
    assert isinstance(body["refresh_token"], str) and body["refresh_token"].startswith("orin_ref_")
    assert body["access_expires_at"]
    assert body["refresh_expires_at"]
    assert body["device"]["device_name"] == "Pixel 9 Pro"
    assert body["device"]["platform"] == "android"
    assert body["device"]["has_push_token"] is True
    assert set(body["device"]["scopes"]) == set(DEFAULT_DEVICE_SCOPES)
    assert body["user"]["username"] == "maria"
    assert body["user"]["display_name"] == "Maria Mobile"
    assert isinstance(body["capabilities"], dict)

    # Immediate authenticated GET /v1/pulses with the returned device access token succeeds.
    pulses_resp = client.get(
        "/v1/pulses",
        headers={"Authorization": f"Bearer {body['access_token']}"},
    )
    assert pulses_resp.status_code == 200, pulses_resp.text


def test_native_invite_accept_locks_default_device_scopes_even_for_admin_invite(world) -> None:
    admin = world.admin("alice")
    token = _create_invite(world, admin, role="admin", max_uses=1)
    client = world.client()

    resp = client.post(
        f"/v1/auth/invites/{token}/accept",
        json={
            "username": "second_admin",
            "password": PASSWORD,
            "device_name": "Admin Pixel",
            "platform": "android",
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["user"]["role"] == "admin"
    assert set(body["device"]["scopes"]) == set(DEFAULT_DEVICE_SCOPES)
    assert "admin" not in body["device"]["scopes"]
    assert "code:full" not in body["device"]["scopes"]

    # Device token cannot invoke admin-only endpoints despite user having role="admin".
    admin_check = client.get(
        "/v1/admin/invites",
        headers={"Authorization": f"Bearer {body['access_token']}"},
    )
    assert admin_check.status_code == 403, admin_check.text


def test_web_invite_accept_flow_with_origin_remains_unchanged_and_sets_cookie(world) -> None:
    admin = world.admin("alice")
    token = _create_invite(world, admin, role="member", max_uses=1)
    client = world.client()

    resp = client.post(
        f"/v1/auth/invites/{token}/accept",
        json={
            "username": "web_user",
            "password": PASSWORD,
            "display_name": "Web User",
        },
        headers={"Origin": ORIGIN},
    )
    assert resp.status_code == 201, resp.text
    assert "set-cookie" in {k.lower() for k in resp.headers.keys()}
    assert "agentos_session" in resp.cookies
    body = resp.json()
    assert body["user"]["username"] == "web_user"
    assert body["csrf_token"]
    assert isinstance(body["capabilities"], dict)
    assert "access_token" not in body


def test_native_invite_accept_without_device_service_errors_without_burning_invite(world) -> None:
    admin = world.admin("alice")
    token = _create_invite(world, admin, role="member", max_uses=1)
    client = world.client()

    original_devices = world.services.accounts.devices
    object.__setattr__(world.services.accounts, "devices", None)
    try:
        resp = client.post(
            f"/v1/auth/invites/{token}/accept",
            json={
                "username": "no_devices_user",
                "password": PASSWORD,
                "device_name": "Pixel 9",
                "platform": "android",
            },
        )
        assert resp.status_code == 500, resp.text
    finally:
        object.__setattr__(world.services.accounts, "devices", original_devices)

    # Invite must NOT be consumed and user must NOT be created.
    preview = client.get(f"/v1/auth/invites/{token}")
    assert preview.status_code == 200, preview.text
    assert preview.json()["remaining_uses"] == 1
    assert world.services.accounts.users.find_for_login("no_devices_user") is None
