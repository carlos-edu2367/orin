"""Unit tests for PulseNotificationRouter and NotificationDeliveryStore (WS5.4)."""

from __future__ import annotations

import json
import socket
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select

from agentos.accounts.devices import DeviceSessionStore
from agentos.discord.store import PostgresDiscordStore
from agentos.mobile_push.dispatcher import MobilePushDispatcher
from agentos.mobile_push.models import WAKE_PAYLOAD_KEYS
from agentos.mobile_push.presence import PresenceStore
from agentos.persistence.postgres.schema import (
    metadata,
    pulse_events,
)
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.persistence.sqlite import create_local_engine
from agentos.pulse.notification_router import (
    NotificationDeliveryStore,
    PulseNotificationRouter,
)
from agentos.pulse.store import PulseStore


def _fake_resolver(host: str, port: int, type: int = 0) -> list[Any]:  # noqa: A002
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port))]


class FakeDiscordRestClient:
    def __init__(self, token: str = "bot-tok") -> None:
        self.token = token
        self.sent_messages: list[dict[str, Any]] = []
        self.edited_messages: list[dict[str, Any]] = []
        self.opened_dms: list[str] = []
        self.closed = False
        self._msg_seq = 1000
        self.on_send_hook: Any = None

    async def open_dm(self, discord_user_id: str) -> dict[str, Any]:
        self.opened_dms.append(discord_user_id)
        return {"id": "900000000000000001"}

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
        self._msg_seq += 1
        msg_id = str(910000000000000000 + self._msg_seq)
        record = {
            "id": msg_id,
            "channel_id": channel_id,
            "content": content,
            "embeds": embeds,
            "components": components,
            "token": self.token,
        }
        self.sent_messages.append(record)
        if callable(self.on_send_hook):
            self.on_send_hook(record)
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
        record = {
            "channel_id": channel_id,
            "message_id": message_id,
            "content": content,
            "embeds": embeds,
            "components": components,
            "token": self.token,
        }
        self.edited_messages.append(record)
        return {"id": message_id, "channel_id": channel_id}

    async def aclose(self) -> None:
        self.closed = True


def _setup_env(tmp_path):
    db_path = tmp_path / "notif_router.db"
    engine = create_local_engine(f"sqlite+pysqlite:///{db_path.as_posix()}")
    metadata.create_all(engine)
    cipher = ProviderSecretCipher()

    user_id = "user-notif-1"
    pulse_store = PulseStore(engine)
    discord_store = PostgresDiscordStore(engine, cipher)
    presence_store = PresenceStore(engine)
    device_store = DeviceSessionStore(engine, cipher=cipher)

    # Configure global Discord bot + channel route
    discord_store.save_config(
        user_id,
        enabled=True,
        bot_token="MTIzNDU2Nzg5MDEyMzQ1Njc4.fake.tokA",
        allowed_discord_user_ids=["111111111111111111"],
        allowed_channel_ids=["222222222222222222"],
    )

    pulse = pulse_store.ensure_primary(user_id)
    discord_store.upsert_pulse_route(
        user_id,
        pulse.pulse_id,
        delivery_mode="channel",
        channel_id="222222222222222222",
        enabled=True,
    )

    # Register a mobile device with relay push enabled
    code_rec = device_store.create_pairing_code(user_id, server_url="https://orin.example")
    paired = device_store.pair_with_code(
        code_rec.pairing_code,
        device_name="Pixel 9",
        platform="android",
    )
    device = paired.device
    device_store.update_push_config(
        user_id,
        device.device_id,
        push_mode="relay",
        push_token="fcm-token-secret-xyz",
        push_urgency_policy="all",
        push_locale="en",
    )

    captured_pushes: list[tuple[str, dict[str, Any]]] = []

    def _transport_factory(_target):
        def _handler(request: httpx.Request) -> httpx.Response:
            captured_pushes.append((str(request.url), json.loads(request.content.decode("utf-8"))))
            return httpx.Response(202, json={"ok": True})

        return httpx.MockTransport(_handler)

    dispatcher = MobilePushDispatcher(
        engine,
        device_store=device_store,
        cipher=cipher,
        relay_url="https://relay.orin.example/push",
        instance_id="unit-test-inst",
        transport_factory=_transport_factory,
        resolver=_fake_resolver,
    )

    fake_rest = FakeDiscordRestClient()

    def _rest_factory(token: str) -> FakeDiscordRestClient:
        fake_rest.token = token
        return fake_rest

    router = PulseNotificationRouter(
        engine,
        discord_store=discord_store,
        push_dispatcher=dispatcher,
        presence_store=presence_store,
        pulse_store=pulse_store,
        cipher=cipher,
        grace_delay_seconds=45,
        rest_client_factory=_rest_factory,
    )

    return {
        "engine": engine,
        "user_id": user_id,
        "pulse": pulse,
        "pulse_store": pulse_store,
        "discord_store": discord_store,
        "presence_store": presence_store,
        "device": device,
        "captured_pushes": captured_pushes,
        "fake_rest": fake_rest,
        "router": router,
    }


def test_grace_delay_holds_then_flushes_after_45s(tmp_path) -> None:
    ctx = _setup_env(tmp_path)
    t0 = datetime(2026, 12, 4, 15, 0, 0, tzinfo=UTC)
    ctx["presence_store"].record_heartbeat(
        ctx["user_id"],
        surface="web",
        client_id="tab-1",
        window_focused=True,
        now=t0,
    )
    init = ctx["pulse_store"].create_initiative(
        ctx["user_id"],
        ctx["pulse"].pulse_id,
        kind="proposal",
        title="Refactor billing service",
        summary_markdown="Extract retry policy into dedicated module.",
        dedupe_key="grace-test-1",
        state="awaiting_approval",
        urgency="normal",
        created_at=t0,
    )

    deliveries = ctx["router"].dispatch_initiative(ctx["user_id"], ctx["pulse"], init, now=t0)
    assert len(deliveries) == 2
    assert all(d["status"] == "grace_delayed" for d in deliveries)
    assert ctx["fake_rest"].sent_messages == []
    assert ctx["captured_pushes"] == []

    # Flush at t0 + 30s -> still before 45s -> nothing sent
    stats_early = ctx["router"].flush_due_deliveries(now=t0 + timedelta(seconds=30))
    assert stats_early["grace_sent"] == 0
    assert ctx["fake_rest"].sent_messages == []
    assert ctx["captured_pushes"] == []

    # Flush at t0 + 46s -> sends Discord card + Zero-Knowledge mobile wake
    stats_due = ctx["router"].flush_due_deliveries(now=t0 + timedelta(seconds=46))
    assert stats_due["grace_sent"] == 2
    assert len(ctx["fake_rest"].sent_messages) == 1
    assert len(ctx["captured_pushes"]) == 1
    relay_url, envelope = ctx["captured_pushes"][0]
    assert relay_url == "https://relay.orin.example/push"
    assert set(envelope["payload"].keys()) == WAKE_PAYLOAD_KEYS
    assert "Refactor billing service" not in json.dumps(envelope)
    assert ctx["user_id"] not in json.dumps(envelope)


def test_grace_delay_suppressed_if_resolved_before_45s(tmp_path) -> None:
    ctx = _setup_env(tmp_path)
    t0 = datetime(2026, 12, 4, 15, 0, 0, tzinfo=UTC)
    ctx["presence_store"].record_heartbeat(
        ctx["user_id"],
        surface="desktop",
        client_id="win-1",
        window_focused=True,
        now=t0,
    )
    init = ctx["pulse_store"].create_initiative(
        ctx["user_id"],
        ctx["pulse"].pulse_id,
        kind="proposal",
        title="Update CI cache key",
        dedupe_key="grace-suppress-1",
        state="awaiting_approval",
        urgency="normal",
        created_at=t0,
    )

    deliveries = ctx["router"].dispatch_initiative(ctx["user_id"], ctx["pulse"], init, now=t0)
    assert all(d["status"] == "grace_delayed" for d in deliveries)

    # User resolves on Web at t0 + 10s
    resolved = ctx["pulse_store"].transition_initiative_state(
        ctx["user_id"],
        init.initiative_id,
        expected_states=("awaiting_approval",),
        new_state="approved",
        resolved_via="web",
        resolved_at=t0 + timedelta(seconds=10),
    )
    assert resolved is not None
    sync = ctx["router"].on_initiative_resolved(
        ctx["user_id"],
        ctx["pulse"],
        resolved,
        decision="approve",
        resolved_via="web",
        resolved_at=t0 + timedelta(seconds=10),
    )
    assert sync["suppressed"] == 2

    # Flush after 60s -> zero outbound sends
    stats = ctx["router"].flush_due_deliveries(now=t0 + timedelta(seconds=60))
    assert stats["grace_sent"] == 0
    assert ctx["fake_rest"].sent_messages == []


def test_immediate_urgency_bypasses_grace_delay_and_quiet_hours(tmp_path) -> None:
    ctx = _setup_env(tmp_path)
    t0 = datetime(2026, 12, 4, 23, 30, 0, tzinfo=UTC)
    # Configure quiet hours 22:00 - 07:00 UTC AND active presence
    pulse = ctx["pulse_store"].update_pulse(
        ctx["user_id"],
        ctx["pulse"].pulse_id,
        quiet_hours={"enabled": True, "start": "22:00", "end": "07:00", "timezone": "UTC"},
    )
    ctx["presence_store"].record_heartbeat(
        ctx["user_id"],
        surface="web",
        client_id="tab-urgent",
        window_focused=True,
        now=t0,
    )
    init = ctx["pulse_store"].create_initiative(
        ctx["user_id"],
        pulse.pulse_id,
        kind="blocked_followup",
        title="Production DB failover triggered",
        dedupe_key="urgent-bypass-1",
        state="awaiting_approval",
        urgency="immediate",
        created_at=t0,
    )

    deliveries = ctx["router"].dispatch_initiative(ctx["user_id"], pulse, init, now=t0)
    assert len(deliveries) == 2
    assert all(d["status"] == "sent" for d in deliveries)
    assert len(ctx["fake_rest"].sent_messages) == 1
    assert len(ctx["captured_pushes"]) == 1
    assert ctx["captured_pushes"][0][1]["payload"]["urgency"] == "immediate"


def test_quiet_hours_queues_and_consolidates_digest_on_wake(tmp_path) -> None:
    ctx = _setup_env(tmp_path)
    t_quiet = datetime(2026, 12, 4, 23, 15, 0, tzinfo=UTC)
    t_wake = datetime(2026, 12, 5, 8, 5, 0, tzinfo=UTC)
    pulse = ctx["pulse_store"].update_pulse(
        ctx["user_id"],
        ctx["pulse"].pulse_id,
        quiet_hours={"enabled": True, "start": "22:00", "end": "07:00", "timezone": "UTC"},
    )

    inits = []
    for idx in range(3):
        init = ctx["pulse_store"].create_initiative(
            ctx["user_id"],
            pulse.pulse_id,
            kind="discovery",
            title=f"Nightly insight #{idx + 1}",
            summary_markdown=f"Summary for insight {idx + 1}",
            dedupe_key=f"quiet-item-{idx}",
            state="ready",
            urgency="normal",
            created_at=t_quiet + timedelta(minutes=idx),
        )
        inits.append(init)
        rows = ctx["router"].dispatch_initiative(ctx["user_id"], pulse, init, now=t_quiet + timedelta(minutes=idx))
        assert all(r["status"] == "queued_digest" for r in rows)

    assert ctx["fake_rest"].sent_messages == []
    assert ctx["captured_pushes"] == []

    # Flush while still in quiet hours -> nothing sent
    still_quiet = ctx["router"].flush_due_deliveries(now=datetime(2026, 12, 5, 3, 0, 0, tzinfo=UTC))
    assert still_quiet["digest_pulses_sent"] == 0
    assert ctx["fake_rest"].sent_messages == []

    # Flush after wake -> EXACTLY 1 Discord embed + 1 mobile digest wake
    wake_stats = ctx["router"].flush_due_deliveries(now=t_wake)
    assert wake_stats["digest_pulses_sent"] == 1
    assert wake_stats["digest_items_sent"] == 3
    assert len(ctx["fake_rest"].sent_messages) == 1
    assert len(ctx["captured_pushes"]) == 1
    assert ctx["captured_pushes"][0][1]["payload"]["urgency"] == "digest"
    embed = ctx["fake_rest"].sent_messages[0]["embeds"][0]
    assert len(embed["fields"]) == 3


def test_in_flight_race_recheck_edits_discord_card_immediately(tmp_path) -> None:
    ctx = _setup_env(tmp_path)
    t0 = datetime(2026, 12, 4, 16, 0, 0, tzinfo=UTC)
    init = ctx["pulse_store"].create_initiative(
        ctx["user_id"],
        ctx["pulse"].pulse_id,
        kind="proposal",
        title="Race condition test",
        dedupe_key="race-inflight-1",
        state="awaiting_approval",
        urgency="normal",
        created_at=t0,
    )

    # Simulate Web resolving the initiative DURING the Discord HTTP send_message call (M3).
    def _resolve_mid_flight(_record: dict[str, Any]) -> None:
        ctx["pulse_store"].transition_initiative_state(
            ctx["user_id"],
            init.initiative_id,
            expected_states=("awaiting_approval",),
            new_state="approved",
            resolved_via="web",
            resolved_at=t0 + timedelta(seconds=1),
        )

    ctx["fake_rest"].on_send_hook = _resolve_mid_flight
    deliveries = ctx["router"].dispatch_initiative(ctx["user_id"], ctx["pulse"], init, now=t0)
    discord_delivery = next(d for d in deliveries if d["channel_kind"] == "discord")
    assert discord_delivery["status"] == "resolved"
    assert discord_delivery["resolved_via"] == "web"
    assert len(ctx["fake_rest"].edited_messages) == 1
    btn = ctx["fake_rest"].edited_messages[0]["components"][0]["components"][0]
    assert btn["disabled"] is True

    # Open bindings on that message were consumed too
    bindings = ctx["discord_store"].list_bindings_for_message(
        ctx["user_id"],
        discord_delivery["external_message_id"],
    )
    assert len(bindings) == 4
    assert all(b.is_consumed for b in bindings)


def test_cross_channel_resolution_web_android_discord(tmp_path) -> None:
    ctx = _setup_env(tmp_path)
    t0 = datetime(2026, 12, 4, 17, 0, 0, tzinfo=UTC)

    # 1. Android resolves -> edits Discord, emits notification.dismiss, does NOT send mobile dismiss wake back
    init_a = ctx["pulse_store"].create_initiative(
        ctx["user_id"],
        ctx["pulse"].pulse_id,
        kind="proposal",
        title="Approve from Android",
        dedupe_key="cross-android-1",
        state="awaiting_approval",
        urgency="normal",
        created_at=t0,
    )
    ctx["router"].dispatch_initiative(ctx["user_id"], ctx["pulse"], init_a, now=t0)
    ctx["captured_pushes"].clear()

    resolved_a = ctx["pulse_store"].transition_initiative_state(
        ctx["user_id"],
        init_a.initiative_id,
        expected_states=("awaiting_approval",),
        new_state="approved",
        resolved_via="android",
        resolved_at=t0 + timedelta(seconds=5),
    )
    res_a = ctx["router"].on_initiative_resolved(
        ctx["user_id"],
        ctx["pulse"],
        resolved_a,
        decision="approve",
        resolved_via="android",
        resolved_at=t0 + timedelta(seconds=5),
    )
    assert res_a["discord_edited"] == 1
    assert res_a["mobile_dismissed"] == 0
    assert ctx["captured_pushes"] == []
    edited_btn = ctx["fake_rest"].edited_messages[-1]["components"][0]["components"][0]
    assert edited_btn["disabled"] is True
    assert "Mobile" in edited_btn["label"]

    # 2. Discord resolves -> sends silent kind="dismiss" wake push to mobile + emits pulse.initiative.resolved & notification.dismiss
    init_d = ctx["pulse_store"].create_initiative(
        ctx["user_id"],
        ctx["pulse"].pulse_id,
        kind="proposal",
        title="Approve from Discord",
        dedupe_key="cross-discord-1",
        state="awaiting_approval",
        urgency="normal",
        created_at=t0 + timedelta(minutes=1),
    )
    ctx["router"].dispatch_initiative(ctx["user_id"], ctx["pulse"], init_d, now=t0 + timedelta(minutes=1))
    ctx["captured_pushes"].clear()

    resolved_d = ctx["pulse_store"].transition_initiative_state(
        ctx["user_id"],
        init_d.initiative_id,
        expected_states=("awaiting_approval",),
        new_state="approved",
        resolved_via="discord",
        resolved_at=t0 + timedelta(minutes=2),
    )
    res_d = ctx["router"].on_initiative_resolved(
        ctx["user_id"],
        ctx["pulse"],
        resolved_d,
        decision="approve",
        resolved_via="discord",
        resolved_at=t0 + timedelta(minutes=2),
    )
    assert res_d["mobile_dismissed"] == 1
    assert len(ctx["captured_pushes"]) == 1
    assert ctx["captured_pushes"][0][1]["payload"]["kind"] == "dismiss"

    with ctx["engine"].connect() as conn:
        event_types = list(
            conn.execute(
                select(pulse_events.c.event_type).where(pulse_events.c.user_id == ctx["user_id"])
            ).scalars()
        )
    assert "notification.dismiss" in event_types
    assert "pulse.initiative.resolved" in event_types


def test_delivery_store_idempotency_and_atomic_claim_and_prune(tmp_path) -> None:
    ctx = _setup_env(tmp_path)
    store = NotificationDeliveryStore(ctx["engine"])
    t0 = datetime(2026, 10, 1, 10, 0, 0, tzinfo=UTC)
    init = ctx["pulse_store"].create_initiative(
        ctx["user_id"],
        ctx["pulse"].pulse_id,
        kind="proposal",
        title="Idempotent delivery",
        dedupe_key="idemp-1",
        state="awaiting_approval",
        created_at=t0,
    )

    first = store.create_delivery(
        user_id=ctx["user_id"],
        pulse_id=ctx["pulse"].pulse_id,
        initiative_id=init.initiative_id,
        channel_kind="discord",
        target_ref="discord:222222222222222222",
        status="grace_delayed",
        scheduled_after=t0 + timedelta(seconds=45),
        now=t0,
    )
    second = store.create_delivery(
        user_id=ctx["user_id"],
        pulse_id=ctx["pulse"].pulse_id,
        initiative_id=init.initiative_id,
        channel_kind="discord",
        target_ref="discord:222222222222222222",
        status="grace_delayed",
        scheduled_after=t0 + timedelta(seconds=45),
        now=t0,
    )
    assert first["delivery_id"] == second["delivery_id"]
    assert first["event_id"] == second["event_id"]
    assert first["event_id"].startswith("ev_")

    # Atomic claim succeeds once, second concurrent worker gets empty list
    claim1 = store.claim_due_deliveries(now=t0 + timedelta(seconds=60))
    claim2 = store.claim_due_deliveries(now=t0 + timedelta(seconds=60))
    assert len(claim1) == 1
    assert claim1[0]["status"] == "sending"
    assert claim2 == []

    # Mark sent and prune after 40 days
    store.mark_sent(first["delivery_id"], sent_at=t0 + timedelta(seconds=61))
    pruned = ctx["router"].prune_stale_data(now=t0 + timedelta(days=40))
    assert pruned["deliveries_pruned"] == 1
    assert store.get_delivery(first["delivery_id"]) is None


def test_daily_digest_dict_items_preserve_tainted_and_clean_titles(tmp_path) -> None:
    """MAJOR #2: dispatch_daily_digest handles Mapping items cleanly without leaking dict repr or dropping tainted."""
    ctx = _setup_env(tmp_path)
    t0 = datetime(2026, 12, 5, 8, 0, 0, tzinfo=UTC)
    dict_items = [
        {"title": "Clean nightly metric", "tainted": False, "summary_markdown": "All green"},
        {"title": "External PR alert", "tainted": True, "summary_markdown": "Untrusted input"},
    ]

    result = ctx["router"].dispatch_daily_digest(ctx["user_id"], ctx["pulse"], dict_items, now=t0)
    assert result["discord_sent"] is True
    assert result["mobile_sent"] == 1

    from agentos.persistence.postgres.schema import pulse_notification_deliveries

    with ctx["engine"].connect() as conn:
        rows = (
            conn.execute(
                select(pulse_notification_deliveries).where(
                    pulse_notification_deliveries.c.user_id == ctx["user_id"],
                    pulse_notification_deliveries.c.urgency == "digest",
                )
            )
            .mappings()
            .all()
        )
    assert len(rows) >= 2
    for row in rows:
        summary = json.loads(row["payload_summary_json"])
        assert summary["tainted"] is True
        assert "- Clean nightly metric" in summary["summary"]
        assert "- External PR alert" in summary["summary"]
        assert "{" not in summary["summary"]


def test_daily_digest_shared_message_not_edited_when_single_initiative_resolved(tmp_path) -> None:
    """MAJOR #3: Resolving one initiative from a consolidated digest NEVER edits the shared digest Discord message."""
    ctx = _setup_env(tmp_path)
    t_quiet = datetime(2026, 12, 4, 23, 15, 0, tzinfo=UTC)
    t_wake = datetime(2026, 12, 5, 8, 5, 0, tzinfo=UTC)
    pulse = ctx["pulse_store"].update_pulse(
        ctx["user_id"],
        ctx["pulse"].pulse_id,
        quiet_hours={"enabled": True, "start": "22:00", "end": "07:00", "timezone": "UTC"},
    )

    inits = []
    for idx in range(2):
        init = ctx["pulse_store"].create_initiative(
            ctx["user_id"],
            pulse.pulse_id,
            kind="proposal",
            title=f"Quiet update #{idx + 1}",
            dedupe_key=f"digest-shared-{idx}",
            state="awaiting_approval",
            urgency="normal",
            created_at=t_quiet + timedelta(minutes=idx),
        )
        inits.append(init)
        ctx["router"].dispatch_initiative(ctx["user_id"], pulse, init, now=t_quiet + timedelta(minutes=idx))

    wake_stats = ctx["router"].flush_due_deliveries(now=t_wake)
    assert wake_stats["digest_pulses_sent"] == 1
    assert len(ctx["fake_rest"].sent_messages) == 1
    digest_msg_id = ctx["fake_rest"].sent_messages[0]["id"]

    from agentos.persistence.postgres.schema import pulse_notification_deliveries

    with ctx["engine"].connect() as conn:
        discord_rows = (
            conn.execute(
                select(pulse_notification_deliveries).where(
                    pulse_notification_deliveries.c.user_id == ctx["user_id"],
                    pulse_notification_deliveries.c.channel_kind == "discord",
                )
            )
            .mappings()
            .all()
        )

    # Exactly 1 digest-level row carries external_message_id; per-initiative rows carry None.
    digest_level = [r for r in discord_rows if r["initiative_id"] is None]
    per_init = [r for r in discord_rows if r["initiative_id"] is not None]
    assert len(digest_level) == 1
    assert digest_level[0]["urgency"] == "digest"
    assert digest_level[0]["external_message_id"] == digest_msg_id
    assert len(per_init) == 2
    assert all(r["status"] == "sent" for r in per_init)
    assert all(r["external_channel_id"] is None and r["external_message_id"] is None for r in per_init)

    # Defense-in-depth: even if a digest row somehow had an initiative_id + message_id, list_discord_sent_deliveries skips it.
    store = NotificationDeliveryStore(ctx["engine"])
    synthetic = store.create_delivery(
        user_id=ctx["user_id"],
        pulse_id=pulse.pulse_id,
        initiative_id=inits[0].initiative_id,
        channel_kind="discord",
        target_ref="discord:synthetic-digest",
        urgency="digest",
        status="sending",
        now=t_wake,
    )
    store.mark_sent(
        synthetic["delivery_id"],
        external_channel_id="222222222222222222",
        external_message_id=digest_msg_id,
        sent_at=t_wake,
    )
    assert store.list_discord_sent_deliveries(ctx["user_id"], inits[0].initiative_id) == []

    # Resolving the first initiative MUST NOT edit the shared digest message!
    resolved_init = ctx["pulse_store"].transition_initiative_state(
        ctx["user_id"],
        inits[0].initiative_id,
        expected_states=("awaiting_approval",),
        new_state="approved",
        resolved_via="web",
        resolved_at=t_wake + timedelta(minutes=1),
    )
    assert resolved_init is not None
    res = ctx["router"].on_initiative_resolved(
        ctx["user_id"],
        pulse,
        resolved_init,
        decision="approve",
        resolved_via="web",
        resolved_at=t_wake + timedelta(minutes=1),
    )
    assert res["discord_edited"] == 0
    assert ctx["fake_rest"].edited_messages == []


def test_on_initiative_resolved_split_sync_db_and_deferred_side_effects(tmp_path) -> None:
    """MAJOR #6: on_initiative_resolved(dispatch_external=False) only does DB steps; dispatch_resolution_side_effects runs network calls."""
    ctx = _setup_env(tmp_path)
    t0 = datetime(2026, 12, 4, 17, 0, 0, tzinfo=UTC)
    init = ctx["pulse_store"].create_initiative(
        ctx["user_id"],
        ctx["pulse"].pulse_id,
        kind="proposal",
        title="Deferred side effects check",
        dedupe_key="split-side-effects-1",
        state="awaiting_approval",
        urgency="immediate",
        created_at=t0,
    )
    ctx["router"].dispatch_initiative(ctx["user_id"], ctx["pulse"], init, now=t0)
    assert len(ctx["fake_rest"].sent_messages) == 1
    pushes_before = len(ctx["captured_pushes"])

    approved = ctx["pulse_store"].transition_initiative_state(
        ctx["user_id"],
        init.initiative_id,
        expected_states=("awaiting_approval",),
        new_state="approved",
        resolved_via="web",
        resolved_at=t0 + timedelta(seconds=5),
    )
    assert approved is not None

    # Step 1: fast DB-only path MUST NOT call Discord edit or mobile dismiss push
    db_res = ctx["router"].on_initiative_resolved(
        ctx["user_id"],
        ctx["pulse"],
        approved,
        decision="approve",
        resolved_via="web",
        resolved_at=t0 + timedelta(seconds=5),
        emit_event=False,
        dispatch_external=False,
    )
    assert db_res["discord_edited"] == 0
    assert db_res["mobile_dismissed"] == 0
    assert ctx["fake_rest"].edited_messages == []
    assert len(ctx["captured_pushes"]) == pushes_before

    # Step 2: deferred side effects execute Discord edit + mobile dismiss wake
    ext_res = ctx["router"].dispatch_resolution_side_effects(
        ctx["user_id"],
        ctx["pulse"],
        approved,
        decision="approve",
        resolved_via="web",
        resolved_at=t0 + timedelta(seconds=5),
    )
    assert ext_res["discord_edited"] == 1
    assert ext_res["mobile_dismissed"] == 1
    assert len(ctx["fake_rest"].edited_messages) == 1
    assert len(ctx["captured_pushes"]) == pushes_before + 1
    assert ctx["captured_pushes"][-1][1]["payload"]["kind"] == "dismiss"


def test_daily_digest_secondary_suppressed_status_and_discord_error_preserved(tmp_path) -> None:
    """MINOR #7: Suppressed lead mobile digest marks secondary rows suppressed; Discord send error is not overwritten."""
    ctx = _setup_env(tmp_path)
    t_quiet = datetime(2026, 12, 4, 23, 0, 0, tzinfo=UTC)
    t_wake = datetime(2026, 12, 5, 8, 0, 0, tzinfo=UTC)

    # Set mobile device policy to urgent_only so digest wakes return status="suppressed"
    DeviceSessionStore(ctx["engine"]).update_push_config(
        ctx["user_id"],
        ctx["device"].device_id,
        push_mode="relay",
        push_urgency_policy="urgent_only",
    )
    pulse = ctx["pulse_store"].update_pulse(
        ctx["user_id"],
        ctx["pulse"].pulse_id,
        quiet_hours={"enabled": True, "start": "22:00", "end": "07:00", "timezone": "UTC"},
    )

    # Make Discord send_message raise a specific exception
    def _boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("discord_rate_limited_503")

    ctx["fake_rest"].on_send_hook = _boom

    store = NotificationDeliveryStore(ctx["engine"])
    inits = []
    for idx in range(2):
        init = ctx["pulse_store"].create_initiative(
            ctx["user_id"],
            pulse.pulse_id,
            kind="discovery",
            title=f"Quiet err/supp #{idx + 1}",
            dedupe_key=f"minor7-{idx}",
            state="ready",
            urgency="normal",
            created_at=t_quiet + timedelta(minutes=idx),
        )
        inits.append(init)
        # Queue both discord and mobile_push rows explicitly (bypassing policy filter at enqueue)
        store.create_delivery(
            user_id=ctx["user_id"],
            pulse_id=pulse.pulse_id,
            initiative_id=init.initiative_id,
            channel_kind="discord",
            target_ref="discord:222222222222222222",
            urgency="digest",
            status="queued_digest",
            now=t_quiet,
        )
        store.create_delivery(
            user_id=ctx["user_id"],
            pulse_id=pulse.pulse_id,
            initiative_id=init.initiative_id,
            channel_kind="mobile_push",
            target_ref=f"device:{ctx['device'].device_id}",
            urgency="digest",
            status="queued_digest",
            now=t_quiet,
        )

    ctx["router"].flush_due_deliveries(now=t_wake)

    from agentos.persistence.postgres.schema import pulse_notification_deliveries

    with ctx["engine"].connect() as conn:
        all_rows = (
            conn.execute(
                select(pulse_notification_deliveries).where(
                    pulse_notification_deliveries.c.user_id == ctx["user_id"],
                )
            )
            .mappings()
            .all()
        )
    discord_rows = [r for r in all_rows if r["channel_kind"] == "discord"]
    mobile_rows = [r for r in all_rows if r["channel_kind"] == "mobile_push"]

    # Discord rows must preserve real exception message, NOT "discord_target_unavailable"
    assert len(discord_rows) == 2
    for row in discord_rows:
        assert row["status"] == "failed"
        assert "discord_rate_limited_503" in str(row["last_error"])
        assert row["last_error"] != "discord_target_unavailable"

    # Both lead and secondary mobile rows must be marked "suppressed", NOT "failed"
    assert len(mobile_rows) == 2
    for row in mobile_rows:
        assert row["status"] == "suppressed"
        assert row["last_error"] is None
