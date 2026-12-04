"""WebSocket profile isolation tests across /live, /live-voice, and /browser/screen via cookie, Bearer, and stream_ticket."""
from __future__ import annotations

import pytest
from starlette.websockets import WebSocketDisconnect

from agentos.conversations.chat import PostgresChatStore
from agentos.installation import reset_cached_paths
from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
from tests.integration.server_world import ORIGIN, build_server_world


class _StubScreencastBridge:
    async def connect(self) -> bool:
        return True

    async def start_screencast(self) -> None:
        return None

    async def stop_screencast(self) -> None:
        return None

    async def next_frame(self, *, timeout: float = 0.05):
        return None

    async def dispatch_input(self, event):
        return None

    async def close(self) -> None:
        return None


@pytest.fixture()
def ws_world(tmp_path, monkeypatch):
    world = build_server_world(tmp_path, monkeypatch)
    # Enable browser human handoff and attach a deterministic no-op screencast bridge
    # so we test real auth + ownership enforcement on /browser/screen without spawning Chromium.
    world.services.browser_human_handoff_enabled = True
    world.services.cdp_screencast_factory = lambda **_kw: _StubScreencastBridge()

    profile_a = world.admin("alice")
    profile_b = world.member("bruno", admin=profile_a)

    chat = PostgresChatStore(world.engine, PostgresAgenticActivityStore(world.engine, "cursor-secret"))
    conv_a = chat.create(
        user_id=profile_a.user_id,
        message="conversa privada da Alice",
        provider="openrouter",
        model_id="model-1",
        idempotency_key="ws-iso-conv-a",
    )

    pat_a = profile_a.api.post(
        "/v1/auth/pats",
        json={"name": "Alice WS Key", "scopes": ["pulse:interact", "code:full"]},
        headers=profile_a.headers(),
    )
    assert pat_a.status_code == 201, pat_a.text
    pat_b = profile_b.api.post(
        "/v1/auth/pats",
        json={"name": "Bruno WS Key", "scopes": ["pulse:interact", "code:full"]},
        headers=profile_b.headers(),
    )
    assert pat_b.status_code == 201, pat_b.text

    yield world, profile_a, profile_b, conv_a.conversation_id, pat_a.json()["token"], pat_b.json()["token"]
    reset_cached_paths()


def _issue_ticket(session, purpose: str) -> str:
    resp = session.api.post(
        "/v1/auth/stream-ticket",
        json={"purpose": purpose},
        headers=session.headers(),
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["ticket"])


@pytest.mark.parametrize("endpoint,purpose", [
    ("live", "ws.live_voice"),
    ("live-voice", "ws.live_voice"),
    ("browser/screen", "ws.browser"),
])
def test_profile_b_gets_4404_via_cookie_bearer_and_stream_ticket_while_profile_a_succeeds(
    ws_world,
    endpoint: str,
    purpose: str,
) -> None:
    world, profile_a, profile_b, conv_a_id, token_a, token_b = ws_world
    anon = world.client()
    base_path = f"/v1/conversations/{conv_a_id}/{endpoint}"

    # --- 1. Cookie authentication ---
    cookie_b = profile_b.api.cookies.get("agentos_session")
    assert cookie_b
    cookie_path_b = f"{base_path}?csrf={profile_b.csrf}" if purpose == "ws.live_voice" else base_path
    with pytest.raises(WebSocketDisconnect) as exc_b_cookie:
        with profile_b.api.websocket_connect(
            cookie_path_b,
            headers={"Origin": ORIGIN, "Cookie": f"agentos_session={cookie_b}"},
        ):
            pass
    assert exc_b_cookie.value.code == 4404

    cookie_a = profile_a.api.cookies.get("agentos_session")
    assert cookie_a
    cookie_path_a = f"{base_path}?csrf={profile_a.csrf}" if purpose == "ws.live_voice" else base_path
    with profile_a.api.websocket_connect(
        cookie_path_a,
        headers={"Origin": ORIGIN, "Cookie": f"agentos_session={cookie_a}"},
    ) as ws_a:
        first = ws_a.receive_json()
        if purpose == "ws.live_voice":
            assert first["type"] == "session.ready"
        else:
            assert first["type"] == "control_state"

    # --- 2. Bearer PAT authentication ---
    with pytest.raises(WebSocketDisconnect) as exc_b_bearer:
        with anon.websocket_connect(
            base_path,
            headers={"Authorization": f"Bearer {token_b}"},
        ):
            pass
    assert exc_b_bearer.value.code == 4404

    with anon.websocket_connect(
        base_path,
        headers={"Authorization": f"Bearer {token_a}"},
    ) as ws_a_bearer:
        first = ws_a_bearer.receive_json()
        if purpose == "ws.live_voice":
            assert first["type"] == "session.ready"
        else:
            assert first["type"] == "control_state"

    # --- 3. Ephemeral 30s stream_ticket authentication ---
    ticket_b = _issue_ticket(profile_b, purpose)
    with pytest.raises(WebSocketDisconnect) as exc_b_ticket:
        with anon.websocket_connect(f"{base_path}?ticket={ticket_b}"):
            pass
    assert exc_b_ticket.value.code == 4404

    ticket_a = _issue_ticket(profile_a, purpose)
    with anon.websocket_connect(f"{base_path}?ticket={ticket_a}") as ws_a_ticket:
        first = ws_a_ticket.receive_json()
        if purpose == "ws.live_voice":
            assert first["type"] == "session.ready"
        else:
            assert first["type"] == "control_state"
