"""End-to-end integration tests for WS2.5: /v1/pulses/* (14 routes), PAT scopes, SSE pulse.*, and /v1/friend/* deprecation."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agentos.installation import reset_cached_paths
from agentos.projects.store import PostgresProjectStore
from agentos.pulse.store import PulseStore
from tests.integration.server_world import build_server_world


@pytest.fixture()
def world(tmp_path, monkeypatch):
    yield build_server_world(tmp_path, monkeypatch)
    reset_cached_paths()


def _create_pat(user, name: str, scopes: list[str]) -> str:
    resp = user.api.post(
        "/v1/auth/pats",
        json={"name": name, "scopes": scopes},
        headers=user.headers(),
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["token"])


def _pat_headers(token: str, *, idem: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {token}"}
    if idem:
        headers["Idempotency-Key"] = idem
    return headers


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


def test_pulse_crud_templates_from_prompt_soul_sync_and_primary_delete_conflict(world) -> None:
    a = world.admin()
    b = world.member("bruno", admin=a)
    project_b = PostgresProjectStore(world.engine).create(user_id=b.user_id, name="B Private Project", description=None)
    project_a = PostgresProjectStore(world.engine).create(user_id=a.user_id, name="A Project", description=None)

    # 1. GET /v1/pulses auto-ensures primary Pulse and supports ?include_templates=true
    list_resp = a.api.get("/v1/pulses?include_templates=true")
    assert list_resp.status_code == 200, list_resp.text
    list_body = list_resp.json()
    assert len(list_body["items"]) == 1
    primary = list_body["items"][0]
    assert primary["is_primary"] is True
    assert primary["slug"] == "main"
    assert primary["effective_response_language"] == "auto"
    assert "pending_initiatives_count" in primary
    assert "active_objectives_count" in primary
    assert "suggested_objectives_count" in primary
    assert len(list_body["templates"]) == 6

    # 2. GET /v1/pulses/templates returns all 6 Zero-Config templates
    tpl_resp = a.api.get("/v1/pulses/templates")
    assert tpl_resp.status_code == 200
    assert {t["template_id"] for t in tpl_resp.json()["templates"]} == {
        "personal",
        "business",
        "research",
        "creative",
        "finance",
        "engineering",
    }

    # 3. Attempting to delete primary Pulse returns 409 Conflict with pulse_primary_cannot_be_deleted
    del_primary = a.api.delete(f"/v1/pulses/{primary['pulse_id']}", headers=a.headers())
    assert del_primary.status_code == 409, del_primary.text
    assert del_primary.json()["error"]["code"] == "pulse_primary_cannot_be_deleted"

    # 4. Creating an Extra Pulse with another profile's scoped_project_ids returns 404
    bad_proj = a.api.post(
        "/v1/pulses",
        json={"display_name": "Snooper", "template_id": "engineering", "scoped_project_ids": [project_b.project_id]},
        headers=a.headers(),
    )
    assert bad_proj.status_code == 404, bad_proj.text

    # 5. Create Extra Pulse via template_id + owned scoped_project_ids
    extra1_resp = a.api.post(
        "/v1/pulses",
        json={
            "display_name": "Dev Ops",
            "template_id": "engineering",
            "response_language": "ja",
            "scoped_project_ids": [project_a.project_id],
        },
        headers=a.headers(),
    )
    assert extra1_resp.status_code == 201, extra1_resp.text
    extra1 = extra1_resp.json()
    assert extra1["is_primary"] is False
    assert extra1["template_id"] == "engineering"
    assert extra1["effective_response_language"] == "ja"
    assert extra1["scoped_project_ids"] == [project_a.project_id]
    assert extra1["soul_sha256"]

    # 6. Create Extra Pulse via 1-sentence from_prompt (auto-creates initial declared objective)
    extra2_resp = a.api.post(
        "/v1/pulses",
        json={"from_prompt": "Create a pulse to track my weekly budget and expenses"},
        headers=a.headers(),
    )
    assert extra2_resp.status_code == 201, extra2_resp.text
    extra2 = extra2_resp.json()
    assert extra2["template_id"] == "finance"
    objs_resp = a.api.get(f"/v1/pulses/objectives?pulse_id={extra2['pulse_id']}")
    assert objs_resp.status_code == 200
    assert len(objs_resp.json()["items"]) == 1
    assert objs_resp.json()["items"][0]["source_kind"] == "declared"
    assert objs_resp.json()["items"][0]["status"] == "active"

    # 7. PATCH updates traits (candor floor >= 0.50), check_interval_minutes, and syncs SOUL.md
    patch_resp = a.api.patch(
        f"/v1/pulses/{extra1['pulse_id']}",
        json={"traits": {"candor": 0.1, "humor": 0.8}, "check_interval_minutes": 30},
        headers=a.headers(),
    )
    assert patch_resp.status_code == 200, patch_resp.text
    patched = patch_resp.json()
    assert patched["traits"]["candor"] >= 0.50
    assert patched["traits"]["humor"] == pytest.approx(0.8)
    assert patched["check_interval_minutes"] == 30

    # 8. POST /v1/pulses/{pulse_id}/soul/sync + conversation/ensure
    sync_resp = a.api.post(f"/v1/pulses/{extra1['pulse_id']}/soul/sync", headers=a.headers())
    assert sync_resp.status_code == 200, sync_resp.text
    assert sync_resp.json()["soul_sha256"]

    conv_resp = a.api.post(f"/v1/pulses/{extra1['pulse_id']}/conversation/ensure", headers=a.headers())
    assert conv_resp.status_code == 200, conv_resp.text
    conv_body = conv_resp.json()
    assert conv_body["conversation"]["mode"] == "pulse"
    assert conv_body["pulse"]["primary_conversation_id"] == conv_body["conversation"]["conversation_id"]

    # 9. DELETE Extra Pulse succeeds (200) and subsequent GET returns 404
    del_extra = a.api.delete(f"/v1/pulses/{extra2['pulse_id']}", headers=a.headers())
    assert del_extra.status_code == 200, del_extra.text
    assert del_extra.json()["deleted"] is True
    assert a.api.get(f"/v1/pulses/{extra2['pulse_id']}").status_code == 404


def test_pulse_cross_profile_isolation_returns_404(world) -> None:
    a = world.admin()
    b = world.member("bruno", admin=a)
    store = PulseStore(world.engine)

    pulse_a = a.api.post(
        "/v1/pulses",
        json={"display_name": "Alpha Secret", "template_id": "research"},
        headers=a.headers(),
    ).json()
    obj_a = a.api.post(
        "/v1/pulses/objectives",
        json={"pulse_id": pulse_a["pulse_id"], "title": "Secret Roadmap"},
        headers=a.headers(),
    ).json()
    init_a = store.create_initiative(
        a.user_id,
        pulse_a["pulse_id"],
        kind="proposal",
        title="Secret Initiative",
        summary_markdown="Confidential details",
        dedupe_key="secret-init-1",
        state="awaiting_approval",
    )

    assert b.api.get(f"/v1/pulses/{pulse_a['pulse_id']}").status_code == 404
    assert b.api.patch(
        f"/v1/pulses/{pulse_a['pulse_id']}",
        json={"display_name": "Hijacked"},
        headers=b.headers(),
    ).status_code == 404
    assert b.api.delete(f"/v1/pulses/{pulse_a['pulse_id']}", headers=b.headers()).status_code == 404
    assert b.api.post(f"/v1/pulses/{pulse_a['pulse_id']}/soul/sync", headers=b.headers()).status_code == 404
    assert b.api.post(f"/v1/pulses/{pulse_a['pulse_id']}/conversation/ensure", headers=b.headers()).status_code == 404
    assert b.api.post(f"/v1/pulses/{pulse_a['pulse_id']}/reflect-now", json={}, headers=b.headers()).status_code == 404
    assert b.api.patch(
        f"/v1/pulses/objectives/{obj_a['objective_id']}",
        json={"status": "archived"},
        headers=b.headers(),
    ).status_code == 404
    assert b.api.post(
        f"/v1/pulses/initiatives/{init_a.initiative_id}/decision",
        json={"decision": "reject"},
        headers=b.headers(),
    ).status_code == 404


def test_pulse_granular_pat_scopes_and_tainted_approval(world) -> None:
    a = world.admin()
    client = world.client()
    store = PulseStore(world.engine)

    pat_read = _create_pat(a, "pulse-read-only", ["pulse:read"])
    pat_interact = _create_pat(a, "pulse-interact-only", ["pulse:interact"])
    pat_approve = _create_pat(a, "pulse-interact-approve", ["pulse:interact", "pulse:approve"])
    pat_code = _create_pat(a, "code-full-only", ["code:full"])

    # --- 1. pulse:read PAT ---
    list_r = client.get("/v1/pulses", headers=_pat_headers(pat_read))
    assert list_r.status_code == 200, list_r.text
    primary_id = list_r.json()["items"][0]["pulse_id"]
    assert client.get("/v1/pulses/feed", headers=_pat_headers(pat_read)).status_code == 200
    assert client.get("/v1/pulses/templates", headers=_pat_headers(pat_read)).status_code == 200
    assert client.get("/v1/pulses/objectives", headers=_pat_headers(pat_read)).status_code == 200
    # Blocked on mutations
    assert client.post(
        "/v1/pulses",
        json={"display_name": "Blocked", "template_id": "personal"},
        headers=_pat_headers(pat_read),
    ).status_code == 403
    assert client.patch(
        f"/v1/pulses/{primary_id}",
        json={"display_name": "Blocked"},
        headers=_pat_headers(pat_read),
    ).status_code == 403

    # --- 2. pulse:interact PAT ---
    # Can create Extra Pulse at autonomy_level=2
    created_r = client.post(
        "/v1/pulses",
        json={"display_name": "Mobile Pulse", "template_id": "business", "autonomy_level": 2},
        headers=_pat_headers(pat_interact),
    )
    assert created_r.status_code == 201, created_r.text
    pulse_id = created_r.json()["pulse_id"]

    # Blocked from creating or elevating autonomy_level >= 3
    assert client.post(
        "/v1/pulses",
        json={"display_name": "Too Auto", "template_id": "engineering", "autonomy_level": 3},
        headers=_pat_headers(pat_interact),
    ).status_code == 403
    assert client.patch(
        f"/v1/pulses/{pulse_id}",
        json={"autonomy_level": 3},
        headers=_pat_headers(pat_interact),
    ).status_code == 403
    assert client.post(
        "/v1/pulses/objectives",
        json={"pulse_id": pulse_id, "title": "High Auto Objective", "autonomy_override": 3},
        headers=_pat_headers(pat_interact),
    ).status_code == 403

    # Can ensure pulse conversation and send a message to it!
    ensured_conv = client.post(
        f"/v1/pulses/{pulse_id}/conversation/ensure",
        headers=_pat_headers(pat_interact),
    )
    assert ensured_conv.status_code == 200, ensured_conv.text
    pulse_conv_id = ensured_conv.json()["conversation"]["conversation_id"]

    msg_interact = client.post(
        f"/v1/conversations/{pulse_conv_id}/messages",
        json={"message": "Hello from pulse:interact PAT", "code_mode": "pulse"},
        headers=_pat_headers(pat_interact, idem="idem-pulse-interact-msg"),
    )
    assert msg_interact.status_code == 201, msg_interact.text

    # Seed two initiatives: one to reject with pulse:interact, one tainted awaiting_approval
    init_reject = store.create_initiative(
        a.user_id,
        pulse_id,
        kind="proposal",
        title="Low priority suggestion",
        summary_markdown="Summary",
        dedupe_key="init-reject-1",
        state="ready",
        topic_tags=("noise",),
    )
    init_tainted = store.create_initiative(
        a.user_id,
        pulse_id,
        kind="investigation",
        title="Untrusted external webhook finding",
        summary_markdown="External content requiring approval",
        dedupe_key="init-tainted-1",
        state="awaiting_approval",
        tainted=True,
        topic_tags=("security",),
    )

    # pulse:interact CAN reject, snooze, cancel, feedback...
    rej_r = client.post(
        f"/v1/pulses/initiatives/{init_reject.initiative_id}/decision",
        json={"decision": "reject", "resolved_via": "mobile"},
        headers=_pat_headers(pat_interact),
    )
    assert rej_r.status_code == 200, rej_r.text
    assert rej_r.json()["initiative"]["state"] == "rejected"

    # ...but CANNOT approve (403)!
    blocked_approve = client.post(
        f"/v1/pulses/initiatives/{init_tainted.initiative_id}/decision",
        json={"decision": "approve", "resolved_via": "mobile"},
        headers=_pat_headers(pat_interact),
    )
    assert blocked_approve.status_code == 403, blocked_approve.text

    # --- 3. [pulse:interact, pulse:approve] PAT ---
    # Can approve tainted awaiting_approval initiative -> unblocks and dispatches with approved_by_human=True
    approved_r = client.post(
        f"/v1/pulses/initiatives/{init_tainted.initiative_id}/decision",
        json={"decision": "approve", "resolved_via": "mobile"},
        headers=_pat_headers(pat_approve),
    )
    assert approved_r.status_code == 200, approved_r.text
    approved_body = approved_r.json()
    assert approved_body["dispatched"] is True
    assert approved_body["initiative"]["state"] == "running"
    assert approved_body["initiative"]["orchestrated_conversation_id"]
    assert approved_body["initiative"]["resolved_via"] == "mobile"

    # Can elevate autonomy_level to 3
    elevate_r = client.patch(
        f"/v1/pulses/{pulse_id}",
        json={"autonomy_level": 3},
        headers=_pat_headers(pat_approve),
    )
    assert elevate_r.status_code == 200, elevate_r.text
    assert elevate_r.json()["autonomy_level"] == 3

    # --- 4. code:full PAT (W2-D4 backward compatibility) ---
    # Continues working on POST /v1/conversations/{pulse_conv}/messages and /v1/friend/* aliases
    msg_code = client.post(
        f"/v1/conversations/{pulse_conv_id}/messages",
        json={"message": "Hello from code:full PAT", "code_mode": "pulse"},
        headers=_pat_headers(pat_code, idem="idem-code-full-pulse-msg"),
    )
    assert msg_code.status_code == 201, msg_code.text

    friend_ensure = client.post(
        "/v1/conversations/friend/ensure",
        headers=_pat_headers(pat_code, idem="idem-friend-ensure-code"),
    )
    assert friend_ensure.status_code == 200, friend_ensure.text
    assert friend_ensure.headers.get("deprecation") == "true"
    assert friend_ensure.headers.get("link") == '</v1/pulses>; rel="successor-version"'

    friend_persona = client.get("/v1/friend/persona", headers=_pat_headers(pat_code))
    assert friend_persona.status_code == 200, friend_persona.text
    assert friend_persona.headers.get("deprecation") == "true"
    assert friend_persona.headers.get("link") == '</v1/pulses>; rel="successor-version"'


def test_pulse_reflect_now_audit_events_feed_pagination_and_global_sse(world) -> None:
    a = world.admin()
    b = world.member("bruno", admin=a)
    store = PulseStore(world.engine)

    # Ensure primary Pulse for A
    pulses = a.api.get("/v1/pulses").json()["items"]
    pulse_id = pulses[0]["pulse_id"]

    # Reflect-now executes cleanly and returns structured cycle summary
    reflect_r = a.api.post(
        f"/v1/pulses/{pulse_id}/reflect-now",
        json={"deep": False},
        headers=a.headers(),
    )
    assert reflect_r.status_code == 200, reflect_r.text
    assert reflect_r.json()["pulse_id"] == pulse_id

    # Emit audit-only pulse.cycle.skipped + public SSE pulse.* events for A
    ev_created = store.emit_event(
        a.user_id,
        pulse_id,
        "pulse.initiative.created",
        {"initiative_id": "init_sse_1", "title": "New Insight"},
    )
    ev_skipped = store.emit_event(
        a.user_id,
        pulse_id,
        "pulse.cycle.skipped",
        {"reason": "quiet_hours"},
    )
    ev_resolved = store.emit_event(
        a.user_id,
        pulse_id,
        "pulse.initiative.resolved",
        {"initiative_id": "init_sse_1", "decision": "approve"},
    )
    ev_status = store.emit_event(
        a.user_id,
        pulse_id,
        "pulse.status.changed",
        {"from": "active", "to": "paused"},
    )

    # GET /v1/pulses/{pulse_id}?include_audit=true exposes pulse.cycle.skipped
    detail_r = a.api.get(f"/v1/pulses/{pulse_id}?include_audit=true")
    assert detail_r.status_code == 200, detail_r.text
    audit_events = detail_r.json()["audit_events"]
    assert any(ev["id"] == ev_skipped.id and ev["event_type"] == "pulse.cycle.skipped" for ev in audit_events)

    # Feed pagination with cursor
    for idx in range(3):
        store.create_initiative(
            a.user_id,
            pulse_id,
            kind="discovery",
            title=f"Feed item {idx}",
            summary_markdown=f"Body {idx}",
            dedupe_key=f"feed-item-{idx}",
            state="ready",
        )
    page1 = a.api.get("/v1/pulses/feed?limit=2").json()
    assert len(page1["items"]) == 2
    assert page1["next_cursor"] is not None
    page2 = a.api.get(f"/v1/pulses/feed?limit=2&cursor={page1['next_cursor']}").json()
    assert len(page2["items"]) == 1
    assert page2["next_cursor"] is None
    assert {i["initiative_id"] for i in page1["items"]}.isdisjoint({i["initiative_id"] for i in page2["items"]})

    # SSE Global with ?last_pulse_event_id=0 streams public pulse.* events and filters pulse.cycle.skipped
    sse_a = a.api.get(
        "/v1/events/global?last_pulse_event_id=0&heartbeat_seconds=0.05&max_ticks=1"
    )
    assert sse_a.status_code == 200, sse_a.text
    parsed_a = _parse_sse(sse_a.text)
    pulse_frames = [ev for ev in parsed_a if str(ev.get("id", "")).startswith("pulse:")]
    assert [ev["event"] for ev in pulse_frames] == [
        "pulse.initiative.created",
        "pulse.initiative.resolved",
        "pulse.status.changed",
    ]
    assert all(ev["event"] != "pulse.cycle.skipped" for ev in parsed_a)
    assert [ev["id"] for ev in pulse_frames] == [
        f"pulse:{ev_created.id}",
        f"pulse:{ev_resolved.id}",
        f"pulse:{ev_status.id}",
    ]
    hb_frames = [ev for ev in parsed_a if ev.get("event") == "heartbeat"]
    assert hb_frames and hb_frames[-1]["data"]["last_pulse_event_id"] == ev_status.id

    # Resumption via Last-Event-ID: pulse:<ev_created.id> skips ev_created and emits resolved + status
    sse_resume = a.api.get(
        "/v1/events/global?heartbeat_seconds=0.05&max_ticks=1",
        headers={"Last-Event-ID": f"pulse:{ev_created.id}"},
    )
    assert sse_resume.status_code == 200, sse_resume.text
    resumed_pulse = [ev for ev in _parse_sse(sse_resume.text) if str(ev.get("id", "")).startswith("pulse:")]
    assert [ev["id"] for ev in resumed_pulse] == [f"pulse:{ev_resolved.id}", f"pulse:{ev_status.id}"]

    # Profile B MUST NOT receive Profile A's pulse.* SSE events
    sse_b = b.api.get(
        "/v1/events/global?last_pulse_event_id=0&heartbeat_seconds=0.05&max_ticks=1"
    )
    assert sse_b.status_code == 200, sse_b.text
    assert pulse_id not in sse_b.text
    assert "init_sse_1" not in sse_b.text


def test_pulse_conversation_permission_mode_requires_code_full_pat(world) -> None:
    """M1: pulse:interact PAT can send normal pulse/friend messages, but changing permission_mode requires code:full (403)."""
    a = world.admin()
    client = world.client()

    pat_interact = _create_pat(a, "pulse-interact-m1", ["pulse:interact"])
    pat_code = _create_pat(a, "code-full-m1", ["code:full"])

    # Ensure primary pulse conversation (mode='pulse')
    pulses = a.api.get("/v1/pulses").json()["items"]
    primary_id = pulses[0]["pulse_id"]
    ensured_pulse = client.post(
        f"/v1/pulses/{primary_id}/conversation/ensure",
        headers=_pat_headers(pat_interact),
    )
    assert ensured_pulse.status_code == 200, ensured_pulse.text
    pulse_conv_id = ensured_pulse.json()["conversation"]["conversation_id"]

    # Ensure legacy friend conversation (mode='friend')
    ensured_friend = client.post(
        "/v1/conversations/friend/ensure",
        headers=_pat_headers(pat_interact),
    )
    assert ensured_friend.status_code == 200, ensured_friend.text
    friend_conv_id = ensured_friend.json()["conversation"]["conversation_id"]

    # 1. Normal message from pulse:interact PAT succeeds on both pulse and friend conversations
    ok_pulse = client.post(
        f"/v1/conversations/{pulse_conv_id}/messages",
        json={"message": "Normal pulse check-in", "code_mode": "pulse"},
        headers=_pat_headers(pat_interact, idem="idem-m1-ok-pulse"),
    )
    assert ok_pulse.status_code in {200, 201}, ok_pulse.text

    ok_friend = client.post(
        f"/v1/conversations/{friend_conv_id}/messages",
        json={"message": "Normal friend check-in", "code_mode": "friend"},
        headers=_pat_headers(pat_interact, idem="idem-m1-ok-friend"),
    )
    assert ok_friend.status_code in {200, 201}, ok_friend.text

    # 2. Attempting to pass permission_mode with pulse:interact PAT returns 403 Forbidden
    blocked_pulse = client.post(
        f"/v1/conversations/{pulse_conv_id}/messages",
        json={
            "message": "Escalate me",
            "code_mode": "pulse",
            "permission_mode": "full_autonomy",
        },
        headers=_pat_headers(pat_interact, idem="idem-m1-blocked-pulse"),
    )
    assert blocked_pulse.status_code == 403, blocked_pulse.text

    blocked_friend = client.post(
        f"/v1/conversations/{friend_conv_id}/messages",
        json={
            "message": "Escalate friend",
            "code_mode": "friend",
            "permission_mode": "accept_edits",
        },
        headers=_pat_headers(pat_interact, idem="idem-m1-blocked-friend"),
    )
    assert blocked_friend.status_code == 403, blocked_friend.text

    # 3. code:full PAT remains authorized when specifying permission_mode
    allowed_code = client.post(
        f"/v1/conversations/{pulse_conv_id}/messages",
        json={
            "message": "Authorized escalation",
            "code_mode": "pulse",
            "permission_mode": "full_autonomy",
        },
        headers=_pat_headers(pat_code, idem="idem-m1-allowed-code"),
    )
    assert allowed_code.status_code == 201, allowed_code.text


def test_pulse_session_permission_mode_is_saved_and_requires_code_full_pat(world) -> None:
    """The mode of the sessions the person approves: same credential as a conversation's permission mode."""
    a = world.admin()
    client = world.client()
    url = f"/v1/pulses/{a.api.get('/v1/pulses').json()['items'][0]['pulse_id']}"
    pat_phone = _pat_headers(_create_pat(a, "phone-session-mode", ["pulse:read", "pulse:interact", "pulse:approve"]))

    assert a.api.get(url).json()["session_permission_mode"] is None
    for mode in ("full_autonomy", "accept_edits"):
        assert client.patch(url, json={"session_permission_mode": mode}, headers=pat_phone).status_code == 403
    assert a.api.get(url).json()["session_permission_mode"] is None

    saved = a.api.patch(url, json={"session_permission_mode": "full_autonomy"}, headers=a.headers())
    assert saved.status_code == 200, saved.text
    assert saved.json()["session_permission_mode"] == "full_autonomy"
    assert a.api.patch(url, json={"session_permission_mode": "root"}, headers=a.headers()).status_code == 422

    # A form that sends the mode back unchanged still saves the rest.
    unchanged = client.patch(
        url, json={"display_name": "Orin", "session_permission_mode": "full_autonomy"}, headers=pat_phone
    )
    assert unchanged.status_code == 200, unchanged.text
    assert unchanged.json()["session_permission_mode"] == "full_autonomy"

    assert a.api.patch(url, json={"session_permission_mode": None}, headers=a.headers()).json()["session_permission_mode"] is None


def test_pulse_initiative_terminal_states_block_approve_with_409(world) -> None:
    """m2: decision='approve' on rejected, cancelled, failed, or already approved initiatives returns 409 Conflict."""
    a = world.admin()
    client = world.client()
    store = PulseStore(world.engine)

    pat_approve = _create_pat(a, "pulse-approve-m2", ["pulse:interact", "pulse:approve"])
    primary_id = a.api.get("/v1/pulses").json()["items"][0]["pulse_id"]

    # 1. Reject -> then attempt approve -> 409 Conflict
    init_rejected = store.create_initiative(
        a.user_id,
        primary_id,
        kind="proposal",
        title="Rejected proposal",
        summary_markdown="Body",
        dedupe_key="m2-rejected",
        state="ready",
    )
    rej = client.post(
        f"/v1/pulses/initiatives/{init_rejected.initiative_id}/decision",
        json={"decision": "reject"},
        headers=_pat_headers(pat_approve),
    )
    assert rej.status_code == 200, rej.text
    assert rej.json()["initiative"]["state"] == "rejected"

    approve_after_reject = client.post(
        f"/v1/pulses/initiatives/{init_rejected.initiative_id}/decision",
        json={"decision": "approve"},
        headers=_pat_headers(pat_approve),
    )
    assert approve_after_reject.status_code == 409, approve_after_reject.text

    # 2. Cancel -> then attempt approve -> 409 Conflict
    init_cancelled = store.create_initiative(
        a.user_id,
        primary_id,
        kind="proposal",
        title="Cancelled proposal",
        summary_markdown="Body",
        dedupe_key="m2-cancelled",
        state="awaiting_approval",
    )
    can = client.post(
        f"/v1/pulses/initiatives/{init_cancelled.initiative_id}/decision",
        json={"decision": "cancel"},
        headers=_pat_headers(pat_approve),
    )
    assert can.status_code == 200, can.text
    assert can.json()["initiative"]["state"] == "cancelled"

    approve_after_cancel = client.post(
        f"/v1/pulses/initiatives/{init_cancelled.initiative_id}/decision",
        json={"decision": "approve"},
        headers=_pat_headers(pat_approve),
    )
    assert approve_after_cancel.status_code == 409, approve_after_cancel.text

    # 3. Failed, already approved, and running states also return 409 Conflict on approve
    for blocked_approve_state in ("failed", "approved", "running"):
        init_term = store.create_initiative(
            a.user_id,
            primary_id,
            kind="proposal",
            title=f"Blocked approve {blocked_approve_state}",
            summary_markdown="Body",
            dedupe_key=f"m2-{blocked_approve_state}",
            state=blocked_approve_state,
        )
        resp = client.post(
            f"/v1/pulses/initiatives/{init_term.initiative_id}/decision",
            json={"decision": "approve"},
            headers=_pat_headers(pat_approve),
        )
        assert resp.status_code == 409, (
            f"expected 409 for approve on {blocked_approve_state}, got {resp.status_code}: {resp.text}"
        )

    # 4. RT2-3: snooze, reject, and cancel on terminal states (rejected/cancelled/approved/failed) return 409 Conflict,
    #    while feedback remains allowed on all resolved/delivered initiatives.
    for terminal_state in ("rejected", "cancelled", "approved", "failed"):
        init_term = store.create_initiative(
            a.user_id,
            primary_id,
            kind="proposal",
            title=f"RT2-3 terminal {terminal_state}",
            summary_markdown="Body",
            dedupe_key=f"rt2-3-{terminal_state}",
            state=terminal_state,
        )
        for blocked_decision in ("snooze", "reject", "cancel"):
            resp = client.post(
                f"/v1/pulses/initiatives/{init_term.initiative_id}/decision",
                json={"decision": blocked_decision},
                headers=_pat_headers(pat_approve),
            )
            assert resp.status_code == 409, (
                f"expected 409 for {blocked_decision} on {terminal_state}, got {resp.status_code}: {resp.text}"
            )

        feedback_resp = client.post(
            f"/v1/pulses/initiatives/{init_term.initiative_id}/decision",
            json={"decision": "feedback", "signal_kind": "helpful", "note": "Good summary"},
            headers=_pat_headers(pat_approve),
        )
        assert feedback_resp.status_code == 200, (
            f"expected 200 for feedback on {terminal_state}, got {feedback_resp.status_code}: {feedback_resp.text}"
        )
        assert feedback_resp.json()["initiative"]["state"] == terminal_state


def test_pulse_soul_http_read_write_surgical_candor_clamp_clear_notes_and_autonomy_guard(world) -> None:
    """WS4.1: GET/PUT /v1/pulses/{pulse_id}/soul preserves free-form Markdown, clamps candor >= 0.50,
    clears style_notes to [], ignores frontmatter autonomy_level elevation, validates 422, and isolates profiles."""
    a = world.admin()
    b = world.member("bruno", admin=a)

    # 1. Create an extra Pulse with style_notes and autonomy_level=1
    created = a.api.post(
        "/v1/pulses",
        json={
            "display_name": "Editorial Pulse",
            "template_id": "creative",
            "autonomy_level": 1,
        },
        headers=a.headers(),
    )
    assert created.status_code == 201, created.text
    pulse_id = created.json()["pulse_id"]
    patched_notes = a.api.patch(
        f"/v1/pulses/{pulse_id}",
        json={"style_notes": ["Keep openings crisp", "Avoid filler words"]},
        headers=a.headers(),
    )
    assert patched_notes.status_code == 200, patched_notes.text
    assert patched_notes.json()["style_notes"] == ["Keep openings crisp", "Avoid filler words"]
    assert patched_notes.json()["autonomy_level"] == 1

    # 2. GET /v1/pulses/{pulse_id}/soul reads initialized SOUL.md
    get_resp = a.api.get(f"/v1/pulses/{pulse_id}/soul")
    assert get_resp.status_code == 200, get_resp.text
    soul_doc = get_resp.json()
    assert soul_doc["pulse_id"] == pulse_id
    assert soul_doc["sha256"]
    assert soul_doc["path"].endswith("SOUL.md")
    assert "Keep openings crisp" in soul_doc["content"]

    # 3. PUT with custom free-form Markdown, candor: 0.10, autonomy_level: 4, and empty Style Notes section
    custom_paragraph = "My bespoke editorial manifesto paragraph that must never be overwritten."
    custom_section = "## Custom Rituals\n\nAlways review drafts after morning coffee.\n"
    edited_markdown = (
        "---\n"
        f"pulse_id: {pulse_id}\n"
        "display_name: Editorial Pulse Prime\n"
        "autonomy_level: 4\n"
        "traits:\n"
        "  warmth: 0.72\n"
        "  humor: 0.65\n"
        "  sarcasm: 0.20\n"
        "  formality: 0.30\n"
        "  verbosity: 0.45\n"
        "  candor: 0.10\n"
        "  energy: 0.70\n"
        "---\n"
        "# Editorial Pulse Prime — SOUL.md\n\n"
        f"{custom_paragraph}\n\n"
        "## Style & Collaboration Notes\n\n"
        f"{custom_section}"
    )
    put_resp = a.api.put(
        f"/v1/pulses/{pulse_id}/soul",
        json={"content": edited_markdown},
        headers=a.headers(),
    )
    assert put_resp.status_code == 200, put_resp.text
    put_body = put_resp.json()
    assert put_body["soul"]["clamped"] is True
    assert "candor: 0.50" in put_body["soul"]["content"]
    assert custom_paragraph in put_body["soul"]["content"]
    assert custom_section in put_body["soul"]["content"]
    assert put_body["pulse"]["traits"]["candor"] == pytest.approx(0.50)
    assert put_body["pulse"]["display_name"] == "Editorial Pulse Prime"
    assert put_body["pulse"]["style_notes"] == []
    # Security invariant: autonomy_level from frontmatter is never elevated.
    assert put_body["pulse"]["autonomy_level"] == 1

    # Re-reading from disk confirms custom Markdown and clamped candor were persisted intact.
    reread = a.api.get(f"/v1/pulses/{pulse_id}/soul")
    assert reread.status_code == 200, reread.text
    assert reread.json()["sha256"] == put_body["soul"]["sha256"]
    assert custom_paragraph in reread.json()["content"]
    assert "candor: 0.50" in reread.json()["content"]

    # 4. PUT with valid candor >= 0.50 returns clamped: False
    valid_md = reread.json()["content"].replace("candor: 0.50", "candor: 0.82")
    put_ok = a.api.put(
        f"/v1/pulses/{pulse_id}/soul",
        json={"content": valid_md},
        headers=a.headers(),
    )
    assert put_ok.status_code == 200, put_ok.text
    assert put_ok.json()["soul"]["clamped"] is False
    assert put_ok.json()["pulse"]["traits"]["candor"] == pytest.approx(0.82)

    # 5. Validation errors -> 422 for blank, > 32000 chars, or NUL byte
    for bad_content in ("", "   \n\t  ", "a" * 32001, "---\ndisplay_name: Bad\x00\n---\n"):
        bad_resp = a.api.put(
            f"/v1/pulses/{pulse_id}/soul",
            json={"content": bad_content},
            headers=a.headers(),
        )
        assert bad_resp.status_code == 422, f"Expected 422 for bad soul content, got {bad_resp.status_code}: {bad_resp.text}"

    # 6. Cross-profile isolation -> 404
    assert b.api.get(f"/v1/pulses/{pulse_id}/soul").status_code == 404
    assert (
        b.api.put(
            f"/v1/pulses/{pulse_id}/soul",
            json={"content": "# Hijacked\n"},
            headers=b.headers(),
        ).status_code
        == 404
    )


def test_pulse_memories_list_delete_and_cross_profile_isolation(world) -> None:
    """WS4.1: GET/DELETE /v1/pulses/{pulse_id}/memories isolates by owner even when B uses B's own pulse_id."""
    from agentos.persistence.postgres.agent_memory import PostgresAgentMemoryStore

    a = world.admin()
    b = world.member("bruno", admin=a)

    pulse_a_id = a.api.get("/v1/pulses").json()["items"][0]["pulse_id"]
    pulse_b_id = b.api.get("/v1/pulses").json()["items"][0]["pulse_id"]

    mem_store_a = PostgresAgentMemoryStore(world.engine, user_id=a.user_id)
    saved_a1 = mem_store_a.save(
        "Prefers espresso before code reviews",
        kind="episodic",
        scope_type="friend",
    )
    saved_a2 = mem_store_a.save(
        "Inside joke about rubber duck debugging",
        kind="inside_joke",
        scope_type="friend",
    )
    a_mem_1 = str(saved_a1.get("memory_id") or saved_a1.get("id") or "")
    a_mem_2 = str(saved_a2.get("memory_id") or saved_a2.get("id") or "")
    assert a_mem_1 and a_mem_2

    # 1. User A lists affective memories via /v1/pulses/{pulse_a_id}/memories
    list_a = a.api.get(f"/v1/pulses/{pulse_a_id}/memories")
    assert list_a.status_code == 200, list_a.text
    body_a = list_a.json()
    assert body_a["pulse_id"] == pulse_a_id
    ids_a = {item["memory_id"] for item in body_a["items"]}
    assert {a_mem_1, a_mem_2}.issubset(ids_a)
    assert len(body_a["memories"]) == len(body_a["items"])

    # 2. Cross-profile check: User B using B's OWN pulse_id cannot see or delete A's memory
    list_b = b.api.get(f"/v1/pulses/{pulse_b_id}/memories")
    assert list_b.status_code == 200, list_b.text
    assert all(item["memory_id"] not in {a_mem_1, a_mem_2} for item in list_b.json()["items"])

    cross_del = b.api.delete(
        f"/v1/pulses/{pulse_b_id}/memories/{a_mem_1}",
        headers=b.headers(),
    )
    assert cross_del.status_code == 404, cross_del.text

    # Cross-profile using A's pulse_id also returns 404
    assert b.api.get(f"/v1/pulses/{pulse_a_id}/memories").status_code == 404
    assert b.api.delete(f"/v1/pulses/{pulse_a_id}/memories/{a_mem_1}", headers=b.headers()).status_code == 404

    # Verify A's memory is completely intact after B's attempted deletion
    after_cross = a.api.get(f"/v1/pulses/{pulse_a_id}/memories").json()["items"]
    assert any(item["memory_id"] == a_mem_1 for item in after_cross)

    # 3. User A deletes their own memory -> 200, then deleting again or non-existent -> 404
    del_ok = a.api.delete(f"/v1/pulses/{pulse_a_id}/memories/{a_mem_1}", headers=a.headers())
    assert del_ok.status_code == 200, del_ok.text
    assert del_ok.json() == {"pulse_id": pulse_a_id, "memory_id": a_mem_1, "deleted": True}

    del_again = a.api.delete(f"/v1/pulses/{pulse_a_id}/memories/{a_mem_1}", headers=a.headers())
    assert del_again.status_code == 404, del_again.text

    del_missing = a.api.delete(f"/v1/pulses/{pulse_a_id}/memories/nonexistent-mem-id", headers=a.headers())
    assert del_missing.status_code == 404, del_missing.text

    remaining_ids = {item["memory_id"] for item in a.api.get(f"/v1/pulses/{pulse_a_id}/memories").json()["items"]}
    assert a_mem_1 not in remaining_ids
    assert a_mem_2 in remaining_ids


def test_pulse_soul_put_redteam_round1_yaml_edge_cases_and_style_section_boundaries(world) -> None:
    """Wave 4 Red Team Round 1 (MAJOR-1, MINOR-1, MINOR-2):
    - inline comments on traits (``candor: 0.1 # keep soft``) clamp on disk AND sync to DB
    - quoted YAML floats (``candor: "0.80"``, ``warmth: "0.85"``) persist to DB
    - non-finite floats (``candor: nan``, ``inf``, ``-inf``) clamp to 0.50 on disk and DB
    - YAML inline flow style (``traits: {candor: 0.1, warmth: 0.7}``) clamps to 0.50 on disk and DB
    - custom Markdown headings with bullets (``## Custom Rituals\\n- Review PRs``) are never absorbed into style_notes
    """
    a = world.admin()
    created = a.api.post(
        "/v1/pulses",
        json={"display_name": "RedTeam Soul Pulse", "template_id": "engineering"},
        headers=a.headers(),
    )
    assert created.status_code == 201, created.text
    pulse_id = created.json()["pulse_id"]
    # Start with candor=0.80 so clamping to 0.50 visibly changes the DB value (not a stale default).
    seed = a.api.patch(
        f"/v1/pulses/{pulse_id}",
        json={"traits": {"candor": 0.80, "warmth": 0.60}, "style_notes": ["Initial note"]},
        headers=a.headers(),
    )
    assert seed.status_code == 200, seed.text
    assert seed.json()["traits"]["candor"] == pytest.approx(0.80)

    # 1. Inline comment on low candor + custom section with bullet outside Style & Collaboration Notes
    md_comment = (
        "---\n"
        f"pulse_id: {pulse_id}\n"
        "display_name: RedTeam Soul Pulse\n"
        "traits:\n"
        "  candor: 0.1 # keep soft\n"
        "  warmth: 0.68 # steady\n"
        "---\n"
        "# RedTeam Soul Pulse — SOUL.md\n\n"
        "## Style & Collaboration Notes\n"
        "- Direct technical feedback\n\n"
        "## Custom Rituals\n"
        "- Review PRs\n"
    )
    resp_comment = a.api.put(
        f"/v1/pulses/{pulse_id}/soul",
        json={"content": md_comment},
        headers=a.headers(),
    )
    assert resp_comment.status_code == 200, resp_comment.text
    body_comment = resp_comment.json()
    assert body_comment["soul"]["clamped"] is True
    assert "  candor: 0.50 # keep soft" in body_comment["soul"]["content"]
    assert "## Custom Rituals\n- Review PRs\n" in body_comment["soul"]["content"]
    assert body_comment["pulse"]["traits"]["candor"] == pytest.approx(0.50)
    assert body_comment["pulse"]["traits"]["warmth"] == pytest.approx(0.68)
    assert body_comment["pulse"]["style_notes"] == ["Direct technical feedback"]

    # Confirm DB + disk persistence via GET endpoints
    persisted_pulse = a.api.get(f"/v1/pulses/{pulse_id}").json()
    assert persisted_pulse["traits"]["candor"] == pytest.approx(0.50)
    assert persisted_pulse["style_notes"] == ["Direct technical feedback"]
    disk_soul = a.api.get(f"/v1/pulses/{pulse_id}/soul").json()["content"]
    assert "  candor: 0.50 # keep soft" in disk_soul
    assert "## Custom Rituals\n- Review PRs\n" in disk_soul

    # 2. Quoted YAML floats + empty Style & Collaboration Notes followed by Custom Rituals bullet
    md_quoted = (
        "---\n"
        f"pulse_id: {pulse_id}\n"
        "display_name: RedTeam Soul Pulse\n"
        "traits:\n"
        '  candor: "0.80"\n'
        '  warmth: "0.85"\n'
        "---\n"
        "# RedTeam Soul Pulse — SOUL.md\n\n"
        "## Style & Collaboration Notes\n\n"
        "## Custom Rituals\n"
        "- Review PRs\n"
    )
    resp_quoted = a.api.put(
        f"/v1/pulses/{pulse_id}/soul",
        json={"content": md_quoted},
        headers=a.headers(),
    )
    assert resp_quoted.status_code == 200, resp_quoted.text
    body_quoted = resp_quoted.json()
    assert body_quoted["soul"]["clamped"] is False
    assert body_quoted["pulse"]["traits"]["candor"] == pytest.approx(0.80)
    assert body_quoted["pulse"]["traits"]["warmth"] == pytest.approx(0.85)
    assert body_quoted["pulse"]["style_notes"] == []
    assert "## Custom Rituals\n- Review PRs\n" in body_quoted["soul"]["content"]

    # 3. Non-finite candor (nan) -> clamped to 0.50 on disk and in DB
    md_nan = (
        "---\n"
        f"pulse_id: {pulse_id}\n"
        "display_name: RedTeam Soul Pulse\n"
        "traits:\n"
        "  candor: nan\n"
        "  warmth: 0.72\n"
        "---\n"
        "# RedTeam Soul Pulse — SOUL.md\n"
    )
    resp_nan = a.api.put(
        f"/v1/pulses/{pulse_id}/soul",
        json={"content": md_nan},
        headers=a.headers(),
    )
    assert resp_nan.status_code == 200, resp_nan.text
    body_nan = resp_nan.json()
    assert body_nan["soul"]["clamped"] is True
    assert "  candor: 0.50" in body_nan["soul"]["content"]
    assert body_nan["pulse"]["traits"]["candor"] == pytest.approx(0.50)
    assert body_nan["pulse"]["traits"]["warmth"] == pytest.approx(0.72)

    # Restore candor to 0.82 before testing flow style clamp
    reset_ok = a.api.patch(
        f"/v1/pulses/{pulse_id}",
        json={"traits": {"candor": 0.82}},
        headers=a.headers(),
    )
    assert reset_ok.status_code == 200, reset_ok.text

    # 4. YAML inline flow style: traits: {candor: 0.1, warmth: 0.7} -> clamped to 0.50 on disk and DB
    md_flow = (
        "---\n"
        f"pulse_id: {pulse_id}\n"
        "display_name: RedTeam Soul Pulse\n"
        "traits: {candor: 0.1, warmth: 0.7}\n"
        "---\n"
        "# RedTeam Soul Pulse — SOUL.md\n"
    )
    resp_flow = a.api.put(
        f"/v1/pulses/{pulse_id}/soul",
        json={"content": md_flow},
        headers=a.headers(),
    )
    assert resp_flow.status_code == 200, resp_flow.text
    body_flow = resp_flow.json()
    assert body_flow["soul"]["clamped"] is True
    assert "traits: {candor: 0.50, warmth: 0.7}" in body_flow["soul"]["content"]
    assert body_flow["pulse"]["traits"]["candor"] == pytest.approx(0.50)
    assert body_flow["pulse"]["traits"]["warmth"] == pytest.approx(0.70)


def test_pulse_delete_memory_restricts_to_friend_scope_only(world) -> None:
    """Wave 4 Red Team Round 1 (MINOR-3):
    DELETE /v1/pulses/{pulse_id}/memories/{memory_id} must return 404 and leave non-friend
    (scope_type='user') memories of the same owner untouched, while deleting scope_type='friend' with 200."""
    from agentos.persistence.postgres.agent_memory import PostgresAgentMemoryStore

    a = world.admin()
    pulse_id = a.api.get("/v1/pulses").json()["items"][0]["pulse_id"]

    mem_store = PostgresAgentMemoryStore(world.engine, user_id=a.user_id)
    user_mem = mem_store.save(
        "Core user architecture preference: keep migrations strictly linear",
        kind="preference",
        scope_type="user",
    )
    friend_mem = mem_store.save(
        "Celebrated shipping Wave 4 cleanly",
        kind="milestone",
        scope_type="friend",
    )
    user_mem_id = str(user_mem.get("memory_id") or user_mem.get("id") or "")
    friend_mem_id = str(friend_mem.get("memory_id") or friend_mem.get("id") or "")
    assert user_mem_id and friend_mem_id

    # Attempt to delete user-scoped memory via Pulse endpoint -> 404, memory stays intact in DB
    del_user = a.api.delete(
        f"/v1/pulses/{pulse_id}/memories/{user_mem_id}",
        headers=a.headers(),
    )
    assert del_user.status_code == 404, del_user.text

    active_user_ids = {str(item["memory_id"]) for item in mem_store.recent(limit=50)}
    assert user_mem_id in active_user_ids

    # Deleting friend-scoped memory via Pulse endpoint -> 200
    del_friend = a.api.delete(
        f"/v1/pulses/{pulse_id}/memories/{friend_mem_id}",
        headers=a.headers(),
    )
    assert del_friend.status_code == 200, del_friend.text
    assert del_friend.json() == {"pulse_id": pulse_id, "memory_id": friend_mem_id, "deleted": True}

    remaining_friend_ids = {str(item["memory_id"]) for item in mem_store.list_friend_memories(limit=50)}
    assert friend_mem_id not in remaining_friend_ids
    # User-scoped memory is still intact
    assert user_mem_id in {str(item["memory_id"]) for item in mem_store.recent(limit=50)}
