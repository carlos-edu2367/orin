"""End-to-end HTTP/SSE/WS integration tests for QR pairing, refresh replay, PATs, invites, preferences, and stream tickets."""
from __future__ import annotations

import threading

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from agentos.conversations.chat import PostgresChatStore
from agentos.installation import reset_cached_paths
from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
from tests.integration.server_world import ORIGIN, PASSWORD, build_server_world


@pytest.fixture()
def world(tmp_path, monkeypatch):
    yield build_server_world(tmp_path, monkeypatch)
    reset_cached_paths()


def test_device_qr_pair_access_refresh_replay_and_revoke_http_flow(world) -> None:
    admin = world.admin("alice")
    anon = world.client()

    # 1. Update self preferences.
    pref_resp = admin.api.patch(
        "/v1/auth/preferences",
        json={
            "display_name": "Alice Admin",
            "ui_locale": "pt-BR",
            "preferred_language": "pt-BR",
            "experience_mode": "developer",
        },
        headers=admin.headers(),
    )
    assert pref_resp.status_code == 200, pref_resp.text
    assert pref_resp.json()["user"]["ui_locale"] == "pt-BR"
    assert pref_resp.json()["user"]["experience_mode"] == "developer"

    # 2. Generate ephemeral QR pairing code.
    qr_resp = admin.api.post("/v1/auth/devices/pairing-code", json={}, headers=admin.headers())
    assert qr_resp.status_code == 201, qr_resp.text
    qr_body = qr_resp.json()
    assert qr_body["qr_payload"].startswith(f"orin://pair?server={ORIGIN}&code=")
    pairing_code = qr_body["pairing_code"]

    # 3. Pair device via QR code (native app without Origin header).
    pair_resp = anon.post(
        "/v1/auth/devices/pair",
        json={
            "pairing_code": pairing_code,
            "device_name": "Pixel 9 Pro",
            "platform": "android",
            "push_token": "fcm-tok-abc",
        },
    )
    assert pair_resp.status_code == 201, pair_resp.text
    paired = pair_resp.json()
    device_id = paired["device"]["device_id"]
    access_1 = paired["access_token"]
    refresh_1 = paired["refresh_token"]
    assert access_1.startswith("orin_dev_")
    assert refresh_1.startswith("orin_ref_")

    # Second use of the same QR code is rejected.
    reuse_qr = anon.post(
        "/v1/auth/devices/pair",
        json={"pairing_code": pairing_code, "device_name": "Clone", "platform": "android"},
    )
    assert reuse_qr.status_code == 401

    # 4. Device access token authenticates Bearer requests.
    me_resp = anon.get("/v1/auth/me", headers={"Authorization": f"Bearer {access_1}"})
    assert me_resp.status_code == 200, me_resp.text
    assert me_resp.json()["user"]["user_id"] == admin.user_id

    list_resp = anon.get("/v1/auth/devices", headers={"Authorization": f"Bearer {access_1}"})
    assert list_resp.status_code == 200, list_resp.text
    assert any(item["device_id"] == device_id for item in list_resp.json()["items"])

    # 5. Rotate refresh token.
    ref_resp = anon.post("/v1/auth/devices/refresh", json={"refresh_token": refresh_1})
    assert ref_resp.status_code == 200, ref_resp.text
    rotated = ref_resp.json()
    access_2 = rotated["access_token"]
    refresh_2 = rotated["refresh_token"]
    assert access_2 != access_1
    assert refresh_2 != refresh_1

    # 6. Replay old refresh_1 -> 401 and revokes entire family (access_2 and refresh_2 stop working).
    replay_resp = anon.post("/v1/auth/devices/refresh", json={"refresh_token": refresh_1})
    assert replay_resp.status_code == 401
    assert anon.get("/v1/auth/me", headers={"Authorization": f"Bearer {access_2}"}).status_code == 401
    assert anon.post("/v1/auth/devices/refresh", json={"refresh_token": refresh_2}).status_code == 401

    # 7. Pair via username + password and revoke explicitly via DELETE /v1/auth/devices/{device_id}.
    pw_pair = anon.post(
        "/v1/auth/devices/pair",
        json={
            "username": "alice",
            "password": PASSWORD,
            "device_name": "Orin CLI",
            "platform": "cli",
            "scopes": ["api", "code:full"],
        },
    )
    assert pw_pair.status_code == 201, pw_pair.text
    cli_dev_id = pw_pair.json()["device"]["device_id"]
    cli_access = pw_pair.json()["access_token"]
    assert anon.get("/v1/auth/me", headers={"Authorization": f"Bearer {cli_access}"}).status_code == 200

    del_resp = admin.api.delete(f"/v1/auth/devices/{cli_dev_id}", headers=admin.headers())
    assert del_resp.status_code == 204
    assert anon.get("/v1/auth/me", headers={"Authorization": f"Bearer {cli_access}"}).status_code == 401


def test_device_pair_login_guard_and_admin_deactivation_revokes_devices_and_pats(world) -> None:
    admin = world.admin("alice")
    member = world.member("bruno", admin=admin)
    anon = world.client()

    # Create device + PAT for member.
    dev_pair = anon.post(
        "/v1/auth/devices/pair",
        json={"username": "bruno", "password": PASSWORD, "device_name": "Bruno Phone", "platform": "android"},
    )
    assert dev_pair.status_code == 201, dev_pair.text
    dev_token = dev_pair.json()["access_token"]

    pat_resp = member.api.post(
        "/v1/auth/pats",
        json={"name": "Bruno Key", "scopes": ["pulse:read"]},
        headers=member.headers(),
    )
    assert pat_resp.status_code == 201, pat_resp.text
    pat_token = pat_resp.json()["token"]

    # pulse:read PAT can read conversations list but is blocked from creating a project (403).
    assert anon.get("/v1/conversations", headers={"Authorization": f"Bearer {pat_token}"}).status_code == 200
    assert (
        anon.post(
            "/v1/projects",
            json={"name": "Blocked Project"},
            headers={"Authorization": f"Bearer {pat_token}"},
        ).status_code
        == 403
    )

    # Admin deactivates Bruno -> both device and PAT immediately stop authenticating.
    deact = admin.api.patch(
        f"/v1/admin/users/{member.user_id}",
        json={"active": False},
        headers=admin.headers(),
    )
    assert deact.status_code == 200
    assert anon.get("/v1/auth/me", headers={"Authorization": f"Bearer {dev_token}"}).status_code == 401
    assert anon.get("/v1/conversations", headers={"Authorization": f"Bearer {pat_token}"}).status_code == 401

    # LoginGuard locks out repeated bad pairing attempts (429).
    for _ in range(5):
        bad = anon.post(
            "/v1/auth/devices/pair",
            json={"username": "alice", "password": "wrong-password-123", "device_name": "Bad", "platform": "android"},
        )
        assert bad.status_code == 401
    locked = anon.post(
        "/v1/auth/devices/pair",
        json={"username": "alice", "password": "wrong-password-123", "device_name": "Bad", "platform": "android"},
    )
    assert locked.status_code == 429


def test_magic_invite_http_flow(world) -> None:
    admin = world.admin("alice")
    anon = world.client()

    created = admin.api.post(
        "/v1/admin/invites",
        json={
            "suggested_display_name": "Clara",
            "role": "member",
            "default_ui_locale": "pt-BR",
            "default_preferred_language": "pt-BR",
            "use_shared_ai_pool": True,
            "max_uses": 1,
        },
        headers=admin.headers(),
    )
    assert created.status_code == 201, created.text
    token = created.json()["token"]
    invite_id = created.json()["invite"]["invite_id"]

    # Public inspect succeeds without credentials and hides internal fields.
    inspected = anon.get(f"/v1/auth/invites/{token}")
    assert inspected.status_code == 200, inspected.text
    assert inspected.json()["suggested_display_name"] == "Clara"
    assert "created_by_user_id" not in inspected.json()

    # Accept invite opens a cookie session immediately.
    accepted = anon.post(
        f"/v1/auth/invites/{token}/accept",
        json={
            "username": "clara",
            "password": PASSWORD,
            "display_name": "Clara Costa",
            "ui_locale": "pt-BR",
            "preferred_language": "pt-BR",
        },
        headers={"Origin": ORIGIN},
    )
    assert accepted.status_code == 201, accepted.text
    body = accepted.json()
    assert body["user"]["username"] == "clara"
    assert body["user"]["must_change_password"] is False
    assert body["csrf_token"]
    assert "capabilities" in body
    assert anon.get("/v1/auth/me").status_code == 200

    # Used invite returns 410 on second inspect or accept.
    assert anon.get(f"/v1/auth/invites/{token}").status_code == 410

    # Admin can list invites and revoke a pending invite.
    listed = admin.api.get("/v1/admin/invites")
    assert listed.status_code == 200
    assert any(item["invite_id"] == invite_id for item in listed.json()["items"])

    second = admin.api.post("/v1/admin/invites", json={"max_uses": 2}, headers=admin.headers())
    assert second.status_code == 201
    second_id = second.json()["invite"]["invite_id"]
    assert admin.api.delete(f"/v1/admin/invites/{second_id}", headers=admin.headers()).status_code == 204
    assert anon.get(f"/v1/auth/invites/{second.json()['token']}").status_code == 410


def test_stream_tickets_single_use_and_purpose_binding_in_sse_and_ws(world) -> None:
    admin = world.admin("alice")
    anon = world.client()

    # Issue a global SSE ticket using admin's session.
    sse_ticket_resp = admin.api.post(
        "/v1/auth/stream-ticket",
        json={"purpose": "sse.global"},
        headers=admin.headers(),
    )
    assert sse_ticket_resp.status_code == 201, sse_ticket_resp.text
    sse_ticket = sse_ticket_resp.json()["ticket"]
    assert sse_ticket.startswith("orin_st_")

    # First SSE request with ?ticket= succeeds WITHOUT cookie or Authorization header.
    with anon.stream(
        "GET",
        "/v1/events/global",
        params={"ticket": sse_ticket, "max_ticks": 1, "heartbeat_seconds": 0.05},
    ) as resp:
        assert resp.status_code == 200
        text = "".join(resp.iter_text())
        assert "heartbeat" in text

    # Second use of the same ticket is rejected (401).
    second_sse = anon.get(
        "/v1/events/global",
        params={"ticket": sse_ticket, "max_ticks": 1, "heartbeat_seconds": 0.05},
    )
    assert second_sse.status_code == 401

    # Wrong-purpose ticket (ws.live_voice used on sse.global) is rejected (401).
    ws_ticket_resp = admin.api.post(
        "/v1/auth/stream-ticket",
        json={"purpose": "ws.live_voice"},
        headers=admin.headers(),
    )
    assert ws_ticket_resp.status_code == 201
    ws_ticket = ws_ticket_resp.json()["ticket"]
    wrong_purpose = anon.get(
        "/v1/events/global",
        params={"ticket": ws_ticket, "max_ticks": 1, "heartbeat_seconds": 0.05},
    )
    assert wrong_purpose.status_code == 401

    # Valid ws.live_voice ticket opens /v1/conversations/{conv_id}/live once, and fails on reuse.
    chat = PostgresChatStore(world.engine, PostgresAgenticActivityStore(world.engine, "cursor-secret"))
    conv = chat.create(
        user_id=admin.user_id,
        message="hello voice",
        provider="openrouter",
        model_id="model-1",
        idempotency_key="ws-ticket-conv",
    )
    with anon.websocket_connect(f"/v1/conversations/{conv.conversation_id}/live?ticket={ws_ticket}") as ws:
        ready = ws.receive_json()
        assert ready["type"] == "session.ready"

    with pytest.raises(WebSocketDisconnect) as exc_replay:
        with anon.websocket_connect(f"/v1/conversations/{conv.conversation_id}/live?ticket={ws_ticket}"):
            pass
    assert exc_replay.value.code == 4401


def test_rt1_01_pairing_code_and_pat_scope_escalation_blocked(world) -> None:
    admin = world.admin("alice")
    member = world.member("bruno", admin=admin)
    anon = world.client()

    # Create PATs with restricted granular scopes.
    p_read = member.api.post(
        "/v1/auth/pats",
        json={"name": "Read Only", "scopes": ["pulse:read"]},
        headers=member.headers(),
    )
    assert p_read.status_code == 201, p_read.text
    read_token = p_read.json()["token"]

    p_interact = member.api.post(
        "/v1/auth/pats",
        json={"name": "Interact Only", "scopes": ["pulse:interact"]},
        headers=member.headers(),
    )
    assert p_interact.status_code == 201, p_interact.text
    interact_token = p_interact.json()["token"]

    p_admin_code = admin.api.post(
        "/v1/auth/pats",
        json={"name": "Admin Code Only", "scopes": ["code:full"]},
        headers=admin.headers(),
    )
    assert p_admin_code.status_code == 201, p_admin_code.text
    admin_code_token = p_admin_code.json()["token"]

    # pulse:read PAT cannot generate pairing codes at all -> 403.
    assert (
        anon.post(
            "/v1/auth/devices/pairing-code",
            json={},
            headers={"Authorization": f"Bearer {read_token}"},
        ).status_code
        == 403
    )

    # pulse:interact PAT cannot escalate to code:full, pulse:approve, admin, or unrestricted api -> 403.
    for bad_scopes in (["code:full"], ["admin"], ["pulse:approve"], ["api"]):
        resp = anon.post(
            "/v1/auth/devices/pairing-code",
            json={"scopes": bad_scopes},
            headers={"Authorization": f"Bearer {interact_token}"},
        )
        assert resp.status_code == 403, f"expected 403 for {bad_scopes}, got {resp.status_code}: {resp.text}"

    # pulse:interact PAT with default scopes (None) only delegates intersection ["pulse:interact"].
    narrow_qr = anon.post(
        "/v1/auth/devices/pairing-code",
        json={},
        headers={"Authorization": f"Bearer {interact_token}"},
    )
    assert narrow_qr.status_code == 201, narrow_qr.text
    assert narrow_qr.json()["scopes"] == ["pulse:interact"]

    # Admin PAT with ["code:full"] (without "admin") cannot mint an ["admin"] or ["api"] PAT -> 403.
    assert (
        anon.post(
            "/v1/auth/pats",
            json={"name": "Esc Admin", "scopes": ["admin"]},
            headers={"Authorization": f"Bearer {admin_code_token}"},
        ).status_code
        == 403
    )
    assert (
        anon.post(
            "/v1/auth/pats",
            json={"name": "Esc Api", "scopes": ["api"]},
            headers={"Authorization": f"Bearer {admin_code_token}"},
        ).status_code
        == 403
    )
    # Same PAT can mint a subset PAT with ["code:full"] -> 201.
    assert (
        anon.post(
            "/v1/auth/pats",
            json={"name": "Sub Code", "scopes": ["code:full"]},
            headers={"Authorization": f"Bearer {admin_code_token}"},
        ).status_code
        == 201
    )

    # Admin browser cookie session CAN mint an ["admin"] PAT -> 201 OK.
    admin_pat = admin.api.post(
        "/v1/auth/pats",
        json={"name": "Real Admin PAT", "scopes": ["admin"]},
        headers=admin.headers(),
    )
    assert admin_pat.status_code == 201, admin_pat.text
    assert admin_pat.json()["scopes"] == ["admin"]


def test_rt1_05_global_sse_with_ticket_survives_multiple_ticks_and_drops_on_revocation(world) -> None:
    admin = world.admin("alice")
    anon = world.client()

    # 1. Stream ticket survives max_ticks=3 without cookie or Authorization header.
    ticket_resp = admin.api.post(
        "/v1/auth/stream-ticket",
        json={"purpose": "sse.global"},
        headers=admin.headers(),
    )
    assert ticket_resp.status_code == 201, ticket_resp.text
    ticket_1 = ticket_resp.json()["ticket"]

    with anon.stream(
        "GET",
        "/v1/events/global",
        params={"ticket": ticket_1, "max_ticks": 3, "heartbeat_seconds": 0.05},
    ) as resp:
        assert resp.status_code == 200
        body = "".join(resp.iter_text())
        assert body.count("event: heartbeat") == 3

    # 2. Revoking the underlying PAT between ticks terminates the SSE stream immediately.
    import threading

    pat_resp = admin.api.post(
        "/v1/auth/pats",
        json={"name": "SSE PAT", "scopes": ["pulse:read"]},
        headers=admin.headers(),
    )
    assert pat_resp.status_code == 201, pat_resp.text
    pat_ref = pat_resp.json()["credential_ref"]
    pat_token = pat_resp.json()["token"]

    pat_ticket_resp = anon.post(
        "/v1/auth/stream-ticket",
        json={"purpose": "sse.global"},
        headers={"Authorization": f"Bearer {pat_token}"},
    )
    assert pat_ticket_resp.status_code == 201, pat_ticket_resp.text
    ticket_2 = pat_ticket_resp.json()["ticket"]

    # Revoke the underlying PAT while the SSE stream is waiting between tick 1 and tick 2.
    timer = threading.Timer(0.08, lambda: world.services.accounts.pats.revoke(admin.user_id, pat_ref))
    timer.start()
    try:
        with anon.stream(
            "GET",
            "/v1/events/global",
            params={"ticket": ticket_2, "max_ticks": 6, "heartbeat_seconds": 0.2},
        ) as resp:
            assert resp.status_code == 200
            body_revoked = "".join(resp.iter_text())
    finally:
        timer.cancel()
        timer.join(timeout=1.0)
    heartbeats_seen = body_revoked.count("event: heartbeat")
    assert 1 <= heartbeats_seen < 6

    # 3. Deactivating a member between ticks also terminates their session-backed SSE ticket stream.
    member = world.member("bruno", admin=admin)
    member_ticket_resp = member.api.post(
        "/v1/auth/stream-ticket",
        json={"purpose": "sse.global"},
        headers=member.headers(),
    )
    assert member_ticket_resp.status_code == 201, member_ticket_resp.text
    ticket_3 = member_ticket_resp.json()["ticket"]

    deact_timer = threading.Timer(0.08, lambda: world.services.accounts.users.update(member.user_id, active=False))
    deact_timer.start()
    try:
        with anon.stream(
            "GET",
            "/v1/events/global",
            params={"ticket": ticket_3, "max_ticks": 6, "heartbeat_seconds": 0.2},
        ) as resp:
            assert resp.status_code == 200
            body_deact = "".join(resp.iter_text())
    finally:
        deact_timer.cancel()
        deact_timer.join(timeout=1.0)
    deact_heartbeats = body_deact.count("event: heartbeat")
    assert 1 <= deact_heartbeats < 6


def test_rt1_08_login_guard_on_public_invites_and_device_refresh(world) -> None:
    admin = world.admin("alice")
    attacker_a = TestClient(
        world.app,
        base_url=ORIGIN,
        client=("198.51.100.10", 50000),
        raise_server_exceptions=False,
    )
    attacker_pair = TestClient(
        world.app,
        base_url=ORIGIN,
        client=("198.51.100.11", 50000),
        raise_server_exceptions=False,
    )
    legit_b = TestClient(
        world.app,
        base_url=ORIGIN,
        client=("203.0.113.20", 50000),
        raise_server_exceptions=False,
    )

    # Create a real invite, a real paired device, and a real QR code for legit_b.
    created_invite = admin.api.post(
        "/v1/admin/invites",
        json={"role": "member", "max_uses": 2, "daily_budget_usd": 2.0},
        headers=admin.headers(),
    )
    assert created_invite.status_code == 201, created_invite.text
    valid_invite_token = created_invite.json()["token"]

    qr_for_refresh = admin.api.post("/v1/auth/devices/pairing-code", json={}, headers=admin.headers())
    assert qr_for_refresh.status_code == 201, qr_for_refresh.text
    paired_for_refresh = legit_b.post(
        "/v1/auth/devices/pair",
        json={
            "pairing_code": qr_for_refresh.json()["pairing_code"],
            "device_name": "Legit Phone 1",
            "platform": "android",
        },
    )
    assert paired_for_refresh.status_code == 201, paired_for_refresh.text
    valid_refresh_token = paired_for_refresh.json()["refresh_token"]

    qr_for_pair = admin.api.post("/v1/auth/devices/pairing-code", json={}, headers=admin.headers())
    assert qr_for_pair.status_code == 201, qr_for_pair.text
    valid_pairing_code = qr_for_pair.json()["pairing_code"]

    # 1. Repeated invalid invite inspections lock attacker_a with 429 (even varying tokens),
    # while distinct IP legit_b is NOT affected (zero global DoS).
    for idx in range(5):
        resp = attacker_a.get(f"/v1/auth/invites/orin_inv_invalid_probe_{idx}")
        assert resp.status_code == 404
    locked_inspect = attacker_a.get(f"/v1/auth/invites/{valid_invite_token}")
    assert locked_inspect.status_code == 429
    assert locked_inspect.json()["error"]["code"] == "login_locked"

    legit_inspect = legit_b.get(f"/v1/auth/invites/{valid_invite_token}")
    assert legit_inspect.status_code == 200, legit_inspect.text

    # 2. Repeated invalid invite accept attempts lock attacker_a with 429,
    # while legit_b can still accept a valid invite normally.
    for idx in range(5):
        resp = attacker_a.post(
            f"/v1/auth/invites/orin_inv_invalid_accept_{idx}/accept",
            json={"username": f"probe_{idx}", "password": PASSWORD},
            headers={"Origin": ORIGIN},
        )
        assert resp.status_code == 404
    locked_accept = attacker_a.post(
        f"/v1/auth/invites/{valid_invite_token}/accept",
        json={"username": "probe_final", "password": PASSWORD},
        headers={"Origin": ORIGIN},
    )
    assert locked_accept.status_code == 429
    assert locked_accept.json()["error"]["code"] == "login_locked"

    legit_accept = legit_b.post(
        f"/v1/auth/invites/{valid_invite_token}/accept",
        json={"username": "legit_invitee", "password": PASSWORD},
        headers={"Origin": ORIGIN},
    )
    assert legit_accept.status_code == 201, legit_accept.text

    # 3. Repeated invalid device refresh attempts lock attacker_a with 429,
    # while legit_b can still refresh a valid device token normally.
    for idx in range(5):
        resp = attacker_a.post(
            "/v1/auth/devices/refresh",
            json={"refresh_token": f"orin_ref_bogus_token_{idx}"},
        )
        assert resp.status_code == 401
    locked_refresh = attacker_a.post(
        "/v1/auth/devices/refresh",
        json={"refresh_token": valid_refresh_token},
    )
    assert locked_refresh.status_code == 429
    assert locked_refresh.json()["error"]["code"] == "login_locked"

    legit_refresh = legit_b.post(
        "/v1/auth/devices/refresh",
        json={"refresh_token": valid_refresh_token},
    )
    assert legit_refresh.status_code == 200, legit_refresh.text

    # 4. Repeated invalid QR device pair attempts (no username) lock attacker_pair with 429,
    # while legit_b can still pair via QR code normally.
    for idx in range(5):
        resp = attacker_pair.post(
            "/v1/auth/devices/pair",
            json={
                "pairing_code": f"orin_pair_bogus_{idx}",
                "device_name": "Attacker Phone",
                "platform": "android",
            },
        )
        assert resp.status_code == 401
    locked_pair = attacker_pair.post(
        "/v1/auth/devices/pair",
        json={
            "pairing_code": valid_pairing_code,
            "device_name": "Attacker Phone",
            "platform": "android",
        },
    )
    assert locked_pair.status_code == 429
    assert locked_pair.json()["error"]["code"] == "login_locked"

    legit_pair = legit_b.post(
        "/v1/auth/devices/pair",
        json={
            "pairing_code": valid_pairing_code,
            "device_name": "Legit Phone 2",
            "platform": "ios",
        },
    )
    assert legit_pair.status_code == 201, legit_pair.text


def test_rt2_02_event_stream_sse_terminates_on_revocation_or_deactivation(world) -> None:
    admin = world.admin("alice")
    anon = world.client()

    # Baseline: active credential receives all requested heartbeat ticks.
    baseline_stream = admin.api.post(
        "/v1/events/streams",
        json={"execution_ids": ["exec_rt2_baseline"]},
        headers=admin.headers(),
    )
    assert baseline_stream.status_code == 201, baseline_stream.text
    baseline_id = baseline_stream.json()["stream_id"]
    with admin.api.stream(
        "GET",
        f"/v1/events/streams/{baseline_id}",
        params={"max_ticks": 3, "heartbeat_seconds": 0.05},
    ) as resp:
        assert resp.status_code == 200
        assert "".join(resp.iter_text()).count("event: heartbeat") == 3

    # 1. Stream opened with a device-backed stream_ticket terminates immediately when device is revoked.
    dev_pair = anon.post(
        "/v1/auth/devices/pair",
        json={
            "username": "alice",
            "password": PASSWORD,
            "device_name": "SSE Ticket Device",
            "platform": "cli",
            "scopes": ["api", "code:full"],
        },
    )
    assert dev_pair.status_code == 201, dev_pair.text
    dev1_id = dev_pair.json()["device"]["device_id"]
    dev1_access = dev_pair.json()["access_token"]

    stream1 = anon.post(
        "/v1/events/streams",
        json={"execution_ids": ["exec_rt2_dev_ticket"]},
        headers={"Authorization": f"Bearer {dev1_access}"},
    )
    assert stream1.status_code == 201, stream1.text
    stream1_id = stream1.json()["stream_id"]

    ticket1_resp = anon.post(
        "/v1/auth/stream-ticket",
        json={"purpose": "sse.stream"},
        headers={"Authorization": f"Bearer {dev1_access}"},
    )
    assert ticket1_resp.status_code == 201, ticket1_resp.text
    ticket1 = ticket1_resp.json()["ticket"]

    revoke_dev_timer = threading.Timer(
        0.08, lambda: world.services.accounts.devices.revoke_device(admin.user_id, dev1_id)
    )
    revoke_dev_timer.start()
    try:
        with anon.stream(
            "GET",
            f"/v1/events/streams/{stream1_id}",
            params={"ticket": ticket1, "max_ticks": 6, "heartbeat_seconds": 0.2},
        ) as resp:
            assert resp.status_code == 200
            body_dev_revoked = "".join(resp.iter_text())
    finally:
        revoke_dev_timer.cancel()
        revoke_dev_timer.join(timeout=1.0)
    assert 1 <= body_dev_revoked.count("event: heartbeat") < 6

    # 2. Stream opened directly with a device Bearer token terminates immediately when device is revoked.
    dev2_pair = anon.post(
        "/v1/auth/devices/pair",
        json={
            "username": "alice",
            "password": PASSWORD,
            "device_name": "SSE Direct Device",
            "platform": "cli",
            "scopes": ["api", "code:full"],
        },
    )
    assert dev2_pair.status_code == 201, dev2_pair.text
    dev2_id = dev2_pair.json()["device"]["device_id"]
    dev2_access = dev2_pair.json()["access_token"]

    stream2 = anon.post(
        "/v1/events/streams",
        json={"execution_ids": ["exec_rt2_dev_direct"]},
        headers={"Authorization": f"Bearer {dev2_access}"},
    )
    assert stream2.status_code == 201, stream2.text
    stream2_id = stream2.json()["stream_id"]

    revoke_dev2_timer = threading.Timer(
        0.08, lambda: world.services.accounts.devices.revoke_device(admin.user_id, dev2_id)
    )
    revoke_dev2_timer.start()
    try:
        with anon.stream(
            "GET",
            f"/v1/events/streams/{stream2_id}",
            params={"max_ticks": 6, "heartbeat_seconds": 0.2},
            headers={"Authorization": f"Bearer {dev2_access}"},
        ) as resp:
            assert resp.status_code == 200
            body_dev2_revoked = "".join(resp.iter_text())
    finally:
        revoke_dev2_timer.cancel()
        revoke_dev2_timer.join(timeout=1.0)
    assert 1 <= body_dev2_revoked.count("event: heartbeat") < 6

    # 3. Stream opened with a browser session cookie terminates immediately when user is deactivated.
    member = world.member("bruno", admin=admin)
    stream3 = member.api.post(
        "/v1/events/streams",
        json={"execution_ids": ["exec_rt2_member_session"]},
        headers=member.headers(),
    )
    assert stream3.status_code == 201, stream3.text
    stream3_id = stream3.json()["stream_id"]

    deact_timer = threading.Timer(
        0.08, lambda: world.services.accounts.users.update(member.user_id, active=False)
    )
    deact_timer.start()
    try:
        with member.api.stream(
            "GET",
            f"/v1/events/streams/{stream3_id}",
            params={"max_ticks": 6, "heartbeat_seconds": 0.2},
        ) as resp:
            assert resp.status_code == 200
            body_deact = "".join(resp.iter_text())
    finally:
        deact_timer.cancel()
        deact_timer.join(timeout=1.0)
    assert 1 <= body_deact.count("event: heartbeat") < 6


def test_rt1_11_password_change_and_reset_revoke_paired_devices(world) -> None:
    admin = world.admin("alice")
    member = world.member("bruno", admin=admin)
    anon = world.client()

    # Pair device 1 for Bruno.
    dev1 = anon.post(
        "/v1/auth/devices/pair",
        json={"username": "bruno", "password": PASSWORD, "device_name": "Bruno Phone 1", "platform": "android"},
    )
    assert dev1.status_code == 201, dev1.text
    dev1_access = dev1.json()["access_token"]
    assert anon.get("/v1/auth/me", headers={"Authorization": f"Bearer {dev1_access}"}).status_code == 200

    # Bruno changes his own password -> device 1 is revoked immediately.
    new_password = "bruno-brand-new-secure-password"
    changed = member.api.post(
        "/v1/auth/password",
        json={"current_password": PASSWORD, "new_password": new_password},
        headers=member.headers(),
    )
    assert changed.status_code == 200, changed.text
    assert anon.get("/v1/auth/me", headers={"Authorization": f"Bearer {dev1_access}"}).status_code == 401

    # Pair device 2 with the new password.
    dev2 = anon.post(
        "/v1/auth/devices/pair",
        json={"username": "bruno", "password": new_password, "device_name": "Bruno Phone 2", "platform": "ios"},
    )
    assert dev2.status_code == 201, dev2.text
    dev2_access = dev2.json()["access_token"]
    assert anon.get("/v1/auth/me", headers={"Authorization": f"Bearer {dev2_access}"}).status_code == 200

    # Admin resets Bruno's password -> device 2 is revoked immediately.
    reset = admin.api.post(
        f"/v1/admin/users/{member.user_id}/reset-password",
        headers=admin.headers(),
    )
    assert reset.status_code == 200, reset.text
    assert anon.get("/v1/auth/me", headers={"Authorization": f"Bearer {dev2_access}"}).status_code == 401


def test_rt1_12_shared_pool_status_requires_profile_read_authorization(world) -> None:
    admin = world.admin("alice")
    member = world.member("bruno", admin=admin)
    anon = world.client()

    p_approve = member.api.post(
        "/v1/auth/pats",
        json={"name": "Approve Only", "scopes": ["pulse:approve"]},
        headers=member.headers(),
    )
    assert p_approve.status_code == 201
    approve_token = p_approve.json()["token"]

    p_read = member.api.post(
        "/v1/auth/pats",
        json={"name": "Read Key", "scopes": ["pulse:read"]},
        headers=member.headers(),
    )
    assert p_read.status_code == 201
    read_token = p_read.json()["token"]

    assert anon.get("/v1/shared-pool/status", headers={"Authorization": f"Bearer {approve_token}"}).status_code == 403
    assert anon.get("/v1/shared-pool/status", headers={"Authorization": f"Bearer {read_token}"}).status_code == 200
