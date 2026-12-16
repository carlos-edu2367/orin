"""End-to-end Wave 5 cross-channel synchronization tests (WS5.6 Scenarios 1-4)."""

from __future__ import annotations

import asyncio
import json
import socket
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from agentos.installation import reset_cached_paths
from agentos.mobile_push.dispatcher import MobilePushDispatcher
from agentos.mobile_push.models import WAKE_PAYLOAD_KEYS
from agentos.pulse.notification_router import PulseNotificationRouter
from agentos.pulse.store import PulseStore
from tests.integration.server_world import build_server_world


def _fake_resolver(host: str, port: int, type: int = 0) -> list[Any]:  # noqa: A002
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port))]


class E2EFakeDiscordRestClient:
    def __init__(self, token: str = "e2e-bot-tok") -> None:
        self.token = token
        self.sent_messages: list[dict[str, Any]] = []
        self.edited_messages: list[dict[str, Any]] = []
        self.acks: list[dict[str, Any]] = []
        self._seq = 5000

    async def send_message(
        self,
        channel_id: str,
        *,
        content: str | None = None,
        embeds: Any = None,
        components: Any = None,
        reply_to_message_id: str | None = None,
        attachments: Any = None,
    ) -> dict[str, Any]:
        self._seq += 1
        msg_id = str(950000000000000000 + self._seq)
        self.sent_messages.append(
            {
                "id": msg_id,
                "channel_id": channel_id,
                "content": content,
                "embeds": embeds,
                "components": components,
            }
        )
        return {"id": msg_id, "channel_id": channel_id}

    async def edit_message(
        self,
        channel_id: str,
        message_id: str,
        *,
        content: str | None = None,
        embeds: Any = None,
        components: Any = None,
    ) -> dict[str, Any]:
        self.edited_messages.append(
            {
                "channel_id": channel_id,
                "message_id": message_id,
                "content": content,
                "embeds": embeds,
                "components": components,
            }
        )
        return {"id": message_id, "channel_id": channel_id}

    async def ack_interaction(
        self,
        interaction_id: str,
        interaction_token: str,
        *,
        response_type: int = 6,
        data: dict[str, Any] | None = None,
    ) -> None:
        self.acks.append(
            {
                "interaction_id": interaction_id,
                "response_type": response_type,
                "data": data,
            }
        )

    async def open_dm(self, discord_user_id: str) -> dict[str, Any]:
        return {"id": "960000000000000001"}

    async def aclose(self) -> None:
        return None


@pytest.fixture()
def e2e_world(tmp_path, monkeypatch):
    monkeypatch.setenv("ORIN_PUSH_RELAY_URL", "https://relay.orin.example/push")
    world = build_server_world(tmp_path, monkeypatch)
    admin = world.admin()

    captured_pushes: list[tuple[str, dict[str, Any]]] = []

    def _transport_factory(_target):
        def _handler(request: httpx.Request) -> httpx.Response:
            captured_pushes.append((str(request.url), json.loads(request.content.decode("utf-8"))))
            return httpx.Response(202, json={"ok": True})

        return httpx.MockTransport(_handler)

    dispatcher = MobilePushDispatcher(
        world.engine,
        device_store=world.services.accounts.devices,
        relay_url="https://relay.orin.example/push",
        instance_id="e2e-server-1",
        transport_factory=_transport_factory,
        resolver=_fake_resolver,
    )
    fake_rest = E2EFakeDiscordRestClient()

    def _rest_factory(token: str) -> E2EFakeDiscordRestClient:
        fake_rest.token = token
        return fake_rest

    router = PulseNotificationRouter(
        world.engine,
        discord_store=world.services.discord_store,
        discord_bridge=world.services.discord_bridge,
        push_dispatcher=dispatcher,
        presence_store=world.services.presence_store,
        pulse_store=world.services.pulse_store,
        rest_client_factory=_rest_factory,
    )
    world.services.mobile_push_resolver = _fake_resolver
    world.services.mobile_push_dispatcher = dispatcher
    world.services.notification_router = router
    world.services.discord_bridge.notification_router = router
    world.services.discord_bridge._rest_client_factory = _rest_factory

    # Configure Discord bot globally for admin
    world.services.discord_store.save_config(
        admin.user_id,
        enabled=True,
        bot_token="MTIzNDU2Nzg5MDEyMzQ1Njc4.e2e.tokE2E",
        allowed_discord_user_ids=["123123123123123123"],
        allowed_channel_ids=["456456456456456456"],
    )

    # Pair Android device & register Zero-Knowledge relay push
    pairing = admin.api.post("/v1/auth/devices/pairing-code", json={}, headers=admin.headers())
    assert pairing.status_code == 201, pairing.text
    paired = world.client().post(
        "/v1/auth/devices/pair",
        json={
            "pairing_code": pairing.json()["pairing_code"],
            "device_name": "Carlos Pixel",
            "platform": "android",
        },
    )
    assert paired.status_code == 201, paired.text
    device_id = paired.json()["device"]["device_id"]
    device_token = paired.json()["access_token"]

    reg = world.client().post(
        "/v1/mobile/push/register",
        json={
            "device_id": device_id,
            "push_mode": "relay",
            "push_token": "fcm-e2e-token-999",
            "push_urgency_policy": "all",
            "push_locale": "en",
        },
        headers={"Authorization": f"Bearer {device_token}"},
    )
    assert reg.status_code == 200, reg.text

    yield {
        "world": world,
        "admin": admin,
        "device_id": device_id,
        "device_token": device_token,
        "router": router,
        "fake_rest": fake_rest,
        "captured_pushes": captured_pushes,
    }
    reset_cached_paths()


def test_scenario_1_active_web_grace_delay_suppressed_on_web_resolution(e2e_world) -> None:
    admin = e2e_world["admin"]
    router: PulseNotificationRouter = e2e_world["router"]
    store: PulseStore = e2e_world["world"].services.pulse_store
    t0 = datetime.now(UTC)

    pulse = store.ensure_primary(admin.user_id)
    pulse = store.update_pulse(admin.user_id, pulse.pulse_id, quiet_hours={"enabled": False})
    hb = admin.api.post(
        "/v1/presence/heartbeat",
        json={"surface": "web", "client_id": "web-tab-e2e", "window_focused": True},
        headers=admin.headers(),
    )
    assert hb.status_code == 200, hb.text

    init = store.create_initiative(
        admin.user_id,
        pulse.pulse_id,
        kind="proposal",
        title="Clean unused feature flag",
        dedupe_key="e2e-s1",
        state="awaiting_approval",
        urgency="normal",
        created_at=t0,
    )
    deliveries = router.dispatch_initiative(admin.user_id, pulse, init, now=t0)
    assert len(deliveries) == 2
    assert all(d["status"] == "grace_delayed" for d in deliveries)
    assert e2e_world["fake_rest"].sent_messages == []
    assert e2e_world["captured_pushes"] == []

    # Resolve on Web before 45s
    dec = admin.api.post(
        f"/v1/pulses/initiatives/{init.initiative_id}/decision",
        json={"decision": "approve", "resolved_via": "web", "dispatch": False},
        headers=admin.headers(),
    )
    assert dec.status_code == 200, dec.text

    # All pending deliveries suppressed; flushing after 60s sends nothing
    rows = router.delivery_store.list_deliveries_for_initiative(admin.user_id, init.initiative_id)
    assert all(r["status"] == "suppressed" for r in rows)
    stats = router.flush_due_deliveries(now=t0 + timedelta(seconds=60))
    assert stats["grace_sent"] == 0
    assert e2e_world["fake_rest"].sent_messages == []


def test_scenario_2_away_tainted_discord_and_zk_mobile_then_mobile_approve_syncs_all(e2e_world) -> None:
    admin = e2e_world["admin"]
    world = e2e_world["world"]
    router: PulseNotificationRouter = e2e_world["router"]
    store: PulseStore = world.services.pulse_store
    t0 = datetime.now(UTC)

    # Create Extra Pulse routed to its own Discord channel
    extra_resp = admin.api.post(
        "/v1/pulses",
        json={"display_name": "Security Pulse", "template_id": "engineering"},
        headers=admin.headers(),
    )
    assert extra_resp.status_code == 201, extra_resp.text
    extra_pulse_id = extra_resp.json()["pulse_id"]
    route_resp = admin.api.put(
        f"/v1/discord/pulse-routes/{extra_pulse_id}",
        json={"delivery_mode": "channel", "channel_id": "789789789789789789"},
        headers=admin.headers(),
    )
    assert route_resp.status_code == 200, route_resp.text
    extra_pulse = store.get_pulse(admin.user_id, extra_pulse_id)
    extra_pulse = store.update_pulse(admin.user_id, extra_pulse.pulse_id, quiet_hours={"enabled": False})

    # User is away (no heartbeat): create tainted awaiting_approval initiative
    secret_title = "External PR requests secrets rotation"
    init = store.create_initiative(
        admin.user_id,
        extra_pulse.pulse_id,
        kind="proposal",
        title=secret_title,
        summary_markdown="Review untrusted external payload before rotating keys.",
        dedupe_key="e2e-s2-tainted",
        state="awaiting_approval",
        urgency="normal",
        tainted=True,
        created_at=t0,
    )
    deliveries = router.dispatch_initiative(admin.user_id, extra_pulse, init, now=t0)
    assert len(deliveries) == 2
    assert all(d["status"] == "sent" for d in deliveries)

    # Verify Discord card landed on Extra Pulse's channel with tainted warning + 4 buttons
    assert len(e2e_world["fake_rest"].sent_messages) == 1
    card = e2e_world["fake_rest"].sent_messages[0]
    assert card["channel_id"] == "789789789789789789"
    assert len(card["components"][0]["components"]) == 4
    embed_text = json.dumps(card["embeds"][0]).lower()
    assert "warning" in embed_text or "untrusted" in embed_text or "external" in embed_text

    # Verify Zero-Knowledge wake payload sent to relay (STRICT 6 keys, ZERO PII/content!)
    assert len(e2e_world["captured_pushes"]) == 1
    _url, envelope = e2e_world["captured_pushes"][0]
    assert set(envelope["payload"].keys()) == WAKE_PAYLOAD_KEYS
    raw_envelope = json.dumps(envelope)
    assert secret_title not in raw_envelope
    assert admin.user_id not in raw_envelope
    event_id = envelope["payload"]["event_id"]

    # Mobile APK fetches full notification payload locally via GET /v1/mobile/notifications/{event_id}
    notif_resp = world.client().get(
        f"/v1/mobile/notifications/{event_id}",
        headers={"Authorization": f"Bearer {e2e_world['device_token']}"},
    )
    assert notif_resp.status_code == 200, notif_resp.text
    notif_body = notif_resp.json()
    assert notif_body["title"] == secret_title
    assert notif_body["tainted"] is True
    assert notif_body["pulse_name"] == "Security Pulse"
    assert "approve" in notif_body["actions"]

    # Mobile approves with resolved_via='android'
    approve_resp = world.client().post(
        f"/v1/pulses/initiatives/{init.initiative_id}/decision",
        json={"decision": "approve", "resolved_via": "android", "dispatch": False},
        headers={"Authorization": f"Bearer {e2e_world['device_token']}"},
    )
    assert approve_resp.status_code == 200, approve_resp.text

    # Discord card automatically edited with disabled button + "Mobile App" banner
    assert len(e2e_world["fake_rest"].edited_messages) == 1
    edited = e2e_world["fake_rest"].edited_messages[0]
    assert edited["channel_id"] == "789789789789789789"
    assert edited["message_id"] == card["id"]
    resolved_btn = edited["components"][0]["components"][0]
    assert resolved_btn["disabled"] is True
    assert "Mobile App" in resolved_btn["label"]

    # Mobile SSE stream receives pulse.initiative.resolved and notification.dismiss
    with world.client().stream(
        "GET",
        "/v1/events/mobile-stream",
        params={"last_pulse_event_id": 0, "heartbeat_seconds": 0.05, "max_ticks": 1},
        headers={"Authorization": f"Bearer {e2e_world['device_token']}"},
    ) as stream_resp:
        assert stream_resp.status_code == 200
        body = "".join(stream_resp.iter_text())
    assert "event: pulse.initiative.resolved" in body
    assert "event: notification.dismiss" in body


def test_scenario_3_quiet_hours_digest_consolidation(e2e_world) -> None:
    admin = e2e_world["admin"]
    router: PulseNotificationRouter = e2e_world["router"]
    store: PulseStore = e2e_world["world"].services.pulse_store

    pulse = store.ensure_primary(admin.user_id)
    pulse = store.update_pulse(
        admin.user_id,
        pulse.pulse_id,
        quiet_hours={"enabled": True, "start": "22:00", "end": "07:00", "timezone": "UTC"},
    )
    t_quiet = datetime(2026, 12, 4, 23, 0, 0, tzinfo=UTC)
    for i in range(2):
        init = store.create_initiative(
            admin.user_id,
            pulse.pulse_id,
            kind="discovery",
            title=f"Quiet item {i + 1}",
            dedupe_key=f"e2e-s3-{i}",
            state="ready",
            urgency="normal",
            created_at=t_quiet + timedelta(minutes=i),
        )
        rows = router.dispatch_initiative(admin.user_id, pulse, init, now=t_quiet + timedelta(minutes=i))
        assert all(r["status"] == "queued_digest" for r in rows)

    assert e2e_world["fake_rest"].sent_messages == []
    assert e2e_world["captured_pushes"] == []

    stats = router.flush_due_deliveries(now=datetime(2026, 12, 5, 8, 0, 0, tzinfo=UTC))
    assert stats["digest_pulses_sent"] == 1
    assert stats["digest_items_sent"] == 2
    assert len(e2e_world["fake_rest"].sent_messages) == 1
    assert len(e2e_world["captured_pushes"]) == 1
    assert e2e_world["captured_pushes"][0][1]["payload"]["urgency"] == "digest"


def test_scenario_4_concurrent_web_and_discord_approve_dispatches_once(e2e_world) -> None:
    admin = e2e_world["admin"]
    world = e2e_world["world"]
    router: PulseNotificationRouter = e2e_world["router"]
    bridge = world.services.discord_bridge
    store: PulseStore = world.services.pulse_store
    t0 = datetime.now(UTC)

    dispatch_calls: list[str] = []

    class _SpyOrchestrator:
        def dispatch_initiative(self, user_id, pulse, initiative, *, approved_by_human=False):
            dispatch_calls.append(initiative.initiative_id)
            return initiative

    spy = _SpyOrchestrator()
    world.services.pulse_engine._orchestrator = spy

    pulse = store.ensure_primary(admin.user_id)
    pulse = store.update_pulse(admin.user_id, pulse.pulse_id, quiet_hours={"enabled": False})
    init = store.create_initiative(
        admin.user_id,
        pulse.pulse_id,
        kind="proposal",
        title="Deploy canary release",
        dedupe_key="e2e-s4-cas",
        state="awaiting_approval",
        urgency="normal",
        created_at=t0,
    )
    router.dispatch_initiative(admin.user_id, pulse, init, now=t0)
    card = e2e_world["fake_rest"].sent_messages[-1]
    approve_cid = card["components"][0]["components"][0]["custom_id"]

    # First: Web approves via HTTP (wins CAS -> dispatches once)
    web_resp = admin.api.post(
        f"/v1/pulses/initiatives/{init.initiative_id}/decision",
        json={"decision": "approve", "resolved_via": "web", "dispatch": True},
        headers=admin.headers(),
    )
    assert web_resp.status_code == 200, web_resp.text
    assert web_resp.json()["dispatched"] is True
    assert dispatch_calls == [init.initiative_id]

    # Second: Discord button click arrives (bindings consumed or CAS returns None -> zero extra dispatch!)
    discord_res = asyncio.run(
        bridge.handle_interaction_create(
            admin.user_id,
            {
                "id": "inter_race_1",
                "token": "tok_race_1",
                "type": 3,
                "guild_id": "111",
                "channel_id": card["channel_id"],
                "member": {"user": {"id": "123123123123123123"}},
                "data": {"component_type": 2, "custom_id": approve_cid},
                "message": {"id": card["id"], "channel_id": card["channel_id"], "embeds": card["embeds"]},
            },
            rest_client=e2e_world["fake_rest"],
        )
    )
    assert discord_res is not None
    assert discord_res["status"] in {"already_consumed_or_expired", "already_resolved"}

    # Third: Another Web approve click -> 409 Conflict!
    web_dup = admin.api.post(
        f"/v1/pulses/initiatives/{init.initiative_id}/decision",
        json={"decision": "approve", "resolved_via": "web", "dispatch": True},
        headers=admin.headers(),
    )
    assert web_dup.status_code == 409
    assert dispatch_calls == [init.initiative_id]


def test_http_decision_schedules_external_side_effects_in_background_and_snoozed_dispatches(e2e_world) -> None:
    """MAJOR #6 & MINOR #11: HTTP decision route runs DB sync synchronously and external side effects in BackgroundTasks; approving a snoozed initiative dispatches cleanly."""
    admin = e2e_world["admin"]
    world = e2e_world["world"]
    router: PulseNotificationRouter = e2e_world["router"]
    store: PulseStore = world.services.pulse_store
    t0 = datetime.now(UTC)

    call_log: list[tuple[str, dict[str, Any]]] = []
    orig_on_resolved = router.on_initiative_resolved
    orig_dispatch_side_effects = router.dispatch_resolution_side_effects

    def _spy_on_resolved(*args: Any, **kwargs: Any) -> dict[str, Any]:
        call_log.append(("on_initiative_resolved", dict(kwargs)))
        return orig_on_resolved(*args, **kwargs)

    def _spy_side_effects(*args: Any, **kwargs: Any) -> dict[str, int]:
        call_log.append(("dispatch_resolution_side_effects", dict(kwargs)))
        return orig_dispatch_side_effects(*args, **kwargs)

    router.on_initiative_resolved = _spy_on_resolved  # type: ignore[method-assign]
    router.dispatch_resolution_side_effects = _spy_side_effects  # type: ignore[method-assign]

    dispatched_ids: list[str] = []

    class _SpyOrchestrator:
        def dispatch_initiative(self, user_id, pulse, initiative, *, approved_by_human=False):
            dispatched_ids.append(initiative.initiative_id)
            return initiative

    world.services.pulse_engine._orchestrator = _SpyOrchestrator()

    pulse = store.ensure_primary(admin.user_id)
    init = store.create_initiative(
        admin.user_id,
        pulse.pulse_id,
        kind="code_preparation",
        title="Snoozed patch ready for approval",
        dedupe_key="e2e-bg-snoozed-1",
        state="snoozed",
        urgency="immediate",
        created_at=t0,
    )
    router.dispatch_initiative(admin.user_id, pulse, init, now=t0)
    assert len(e2e_world["fake_rest"].sent_messages) == 1

    resp = admin.api.post(
        f"/v1/pulses/initiatives/{init.initiative_id}/decision",
        json={"decision": "approve", "resolved_via": "web", "dispatch": True},
        headers=admin.headers(),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["dispatched"] is True
    assert dispatched_ids == [init.initiative_id]

    # Verify HTTP route called on_initiative_resolved(dispatch_external=False) synchronously
    # and scheduled dispatch_resolution_side_effects via BackgroundTasks (which TestClient executes after response).
    assert [name for name, _ in call_log] == [
        "on_initiative_resolved",
        "dispatch_resolution_side_effects",
    ]
    assert call_log[0][1].get("dispatch_external") is False
    assert len(e2e_world["fake_rest"].edited_messages) == 1


def test_global_discord_put_rejects_duplicate_dedicated_pulse_bot_with_409(e2e_world) -> None:
    """MINOR #9: PUT /v1/integrations/discord returns 409 duplicate_discord_bot when colliding with a dedicated Pulse route."""
    admin = e2e_world["admin"]
    world = e2e_world["world"]
    store: PulseStore = world.services.pulse_store

    extra = store.create_extra_pulse(admin.user_id, display_name="Alerts Bot", slug="alerts-bot")
    ded_token = "OTg3NjU0MzIxMDk4NzY1NDMy.dedicatedAlerts.7777"
    other_token_same_bot = "OTg3NjU0MzIxMDk4NzY1NDMy.rotatedSameBot.8888"

    class _IdentityFakeRest(E2EFakeDiscordRestClient):
        async def get_current_bot(self) -> dict[str, Any]:
            if self.token in {ded_token, other_token_same_bot}:
                return {
                    "id": "888999000111222333",
                    "username": "AlertsDedicatedBot",
                    "discriminator": "0",
                    "application_id": "888999000111222333",
                }
            return {
                "id": "111222333444555666",
                "username": "GlobalBot",
                "discriminator": "0",
                "application_id": "111222333444555666",
            }

        async def aclose(self) -> None:
            return None

    world.services.discord_bridge._rest_client_factory = lambda tok: _IdentityFakeRest(tok)
    world.services.discord_store.upsert_pulse_route(
        admin.user_id,
        extra.pulse_id,
        delivery_mode="channel",
        channel_id="987654321098765432",
        dedicated_bot_token=ded_token,
        dedicated_bot_user_id="888999000111222333",
        dedicated_bot_username="AlertsDedicatedBot",
        enabled=True,
    )

    # 1. Exact same token as dedicated route -> 409 duplicate_discord_bot
    same_tok_resp = admin.api.put(
        "/v1/integrations/discord",
        json={
            "enabled": True,
            "bot_token": ded_token,
            "allowed_discord_user_ids": ["123123123123123123"],
        },
        headers=admin.headers(),
    )
    assert same_tok_resp.status_code == 409, same_tok_resp.text
    assert same_tok_resp.json()["error"]["code"] == "duplicate_discord_bot"

    # 2. Different token string that resolves to the same bot_user_id -> 409 duplicate_discord_bot
    same_id_resp = admin.api.put(
        "/v1/integrations/discord",
        json={
            "enabled": True,
            "bot_token": other_token_same_bot,
            "allowed_discord_user_ids": ["123123123123123123"],
        },
        headers=admin.headers(),
    )
    assert same_id_resp.status_code == 409, same_id_resp.text
    assert same_id_resp.json()["error"]["code"] == "duplicate_discord_bot"
