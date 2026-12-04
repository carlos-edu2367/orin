"""Unit tests for Discord 2.0 Pulse interactions, B-15 pulse routes, dedicated runners, and voice replies."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from agentos.discord.bridge_service import DiscordBridgeService
from agentos.discord.gateway_client import DiscordRuntimeStatus
from agentos.discord.pulse_handlers import (
    publish_pulse_initiative_card,
    publish_pulse_objective_card,
)
from agentos.discord.rest_client import DiscordFileAttachment
from agentos.discord.store import PostgresDiscordStore
from agentos.persistence.postgres.schema import metadata
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.persistence.sqlite import create_local_engine
from agentos.pulse.notification_router import PulseNotificationRouter
from agentos.pulse.store import PulseStore


class FakeRestClient:
    def __init__(self, token: str = "global-token") -> None:
        self.token = token
        self.sent_messages: list[dict[str, Any]] = []
        self.edited_messages: list[dict[str, Any]] = []
        self.acks: list[dict[str, Any]] = []
        self.created_threads: list[dict[str, Any]] = []
        self.downloaded: list[str] = []
        self.closed = False
        self._seq = 0

    async def send_message(
        self,
        channel_id: str,
        *,
        content: str | None = None,
        embeds: Any = None,
        components: Any = None,
        reply_to_message_id: str | None = None,
        attachments: Any = None,
        files: Any = None,
    ) -> dict[str, Any]:
        self._seq += 1
        msg_id = str(820000000000000000 + self._seq)
        all_files = list(attachments or ()) + list(files or ())
        self.sent_messages.append(
            {
                "id": msg_id,
                "channel_id": channel_id,
                "content": content,
                "embeds": embeds,
                "components": components,
                "attachments": all_files,
                "token": self.token,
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
                "token": self.token,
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
                "interaction_token": interaction_token,
                "response_type": response_type,
                "data": data,
                "token": self.token,
            }
        )

    async def create_thread_from_message(
        self,
        channel_id: str,
        message_id: str,
        *,
        name: str,
        auto_archive_duration: int = 1440,
    ) -> dict[str, Any]:
        self._seq += 1
        thread_id = str(830000000000000000 + self._seq)
        self.created_threads.append(
            {
                "id": thread_id,
                "channel_id": channel_id,
                "message_id": message_id,
                "name": name,
                "token": self.token,
            }
        )
        return {"id": thread_id, "parent_id": channel_id, "name": name}

    async def trigger_typing(self, channel_id: str) -> None:
        return None

    async def download_attachment(self, url: str, *, max_bytes: int = 25 * 1024 * 1024) -> bytes:
        self.downloaded.append(url)
        return b"OggSfake-voice-payload"

    async def aclose(self) -> None:
        self.closed = True


class FakeGatewayClient:
    def __init__(self, token: str, **callbacks: Any) -> None:
        self.token = token
        self.callbacks = callbacks
        self.started = False
        self.stopped = False
        self.status_snapshot = DiscordRuntimeStatus(status="connected")

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True


class FakeChatApp:
    def __init__(self, engine) -> None:
        self._engine = engine
        self.store = self
        self._convs: dict[str, dict[str, Any]] = {}
        self.sent_turns: list[dict[str, Any]] = []

    def ensure_pulse_conversation(self, user_id: str, pulse_id: str, *, title: str = "Pulse", mode: str = "pulse") -> dict[str, Any]:
        cid = f"conv_pulse_{pulse_id}"
        conv = self._convs.setdefault(
            cid,
            {"conversation_id": cid, "user_id": user_id, "title": title, "mode": mode, "provider": "openai", "model_id": "gpt-4o"},
        )
        return conv

    def ensure_friend_conversation(self, user_id: str) -> dict[str, Any]:
        cid = f"conv_friend_{user_id}"
        return self._convs.setdefault(
            cid,
            {"conversation_id": cid, "user_id": user_id, "title": "Orin", "mode": "friend", "provider": "openai", "model_id": "gpt-4o"},
        )

    def get(self, user_id: str, conversation_id: str) -> dict[str, Any]:
        return self._convs.get(
            conversation_id,
            {
                "conversation_id": conversation_id,
                "user_id": user_id,
                "state": "idle",
                "turns": [{"turn_id": "turn_1", "state": "completed", "assistant_message_id": "msg_a1"}],
                "messages": [{"message_id": "msg_a1", "turn_id": "turn_1", "role": "assistant", "content": "Hello back from Pulse voice!"}],
            },
        )

    def create(self, **kwargs: Any) -> Any:
        cid = f"conv_ch_{len(self._convs) + 1}"
        self._convs[cid] = {"conversation_id": cid, "provider": "openai", "model_id": "gpt-4o"}
        return SimpleNamespace(conversation_id=cid, turn_id="turn_1")

    def send_message(self, **kwargs: Any) -> Any:
        self.sent_turns.append(kwargs)
        cid = kwargs["conversation_id"]
        self._convs[cid] = {
            "conversation_id": cid,
            "state": "idle",
            "turns": [{"turn_id": "turn_1", "state": "completed", "assistant_message_id": "msg_a1"}],
            "messages": [{"message_id": "msg_a1", "turn_id": "turn_1", "role": "assistant", "content": "Hello back from Pulse voice!"}],
        }
        return SimpleNamespace(turn_id="turn_1")


class SpyOrchestrator:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def dispatch_initiative(self, user_id: str, pulse: Any, initiative: Any, *, approved_by_human: bool = False) -> Any:
        self.calls.append(
            {
                "user_id": user_id,
                "pulse_id": pulse.pulse_id,
                "initiative_id": initiative.initiative_id,
                "approved_by_human": approved_by_human,
            }
        )
        return initiative


def _build_fixture(tmp_path, *, voice_tts_fn=None):
    engine = create_local_engine(f"sqlite+pysqlite:///{(tmp_path / 'discord_pulse.db').as_posix()}")
    metadata.create_all(engine)
    cipher = ProviderSecretCipher()
    user_id = "user-disc-1"

    pulse_store = PulseStore(engine)
    discord_store = PostgresDiscordStore(engine, cipher)
    discord_store.save_config(
        user_id,
        enabled=True,
        bot_token="MTIzNDU2Nzg5MDEyMzQ1Njc4.global.tokG",
        allowed_discord_user_ids=["555555555555555555"],
        allowed_channel_ids=[],  # Intentionally empty to test B-15 pulse route allowlist!
    )
    pulse = pulse_store.ensure_primary(user_id)
    discord_store.upsert_pulse_route(
        user_id,
        pulse.pulse_id,
        delivery_mode="channel",
        channel_id="777777777777777777",
        voice_reply_enabled=True,
        enabled=True,
    )

    clients_by_token: dict[str, FakeRestClient] = {}
    gateways_by_token: dict[str, FakeGatewayClient] = {}

    def _rest_factory(token: str) -> FakeRestClient:
        client = FakeRestClient(token)
        clients_by_token[token] = client
        return client

    def _gw_factory(token: str, **kwargs: Any) -> FakeGatewayClient:
        gw = FakeGatewayClient(token, **kwargs)
        gateways_by_token[token] = gw
        return gw

    chat_app = FakeChatApp(engine)
    spy_orch = SpyOrchestrator()
    fake_engine = SimpleNamespace(_orchestrator=spy_orch)

    bridge = DiscordBridgeService(
        discord_store=discord_store,
        chat_application=chat_app,
        rest_client_factory=_rest_factory,
        gateway_client_factory=_gw_factory,
        pulse_store=pulse_store,
        pulse_engine=fake_engine,
        audio_transcriber=lambda **_kw: "Check my sprint board please",
        voice_tts_fn=voice_tts_fn,
        turn_poll_interval_seconds=0.02,
        clock=lambda: datetime(2026, 12, 4, 18, 0, 0, tzinfo=UTC),
    )
    router = PulseNotificationRouter(
        engine,
        discord_store=discord_store,
        discord_bridge=bridge,
        pulse_store=pulse_store,
        cipher=cipher,
        rest_client_factory=_rest_factory,
    )
    bridge.notification_router = router

    return {
        "engine": engine,
        "user_id": user_id,
        "pulse": pulse,
        "pulse_store": pulse_store,
        "discord_store": discord_store,
        "bridge": bridge,
        "router": router,
        "chat_app": chat_app,
        "spy_orch": spy_orch,
        "clients_by_token": clients_by_token,
        "gateways_by_token": gateways_by_token,
    }


def _button_interaction(
    *,
    custom_id: str,
    channel_id: str,
    message_id: str,
    discord_user_id: str = "555555555555555555",
    guild_id: str | None = "999999999999999999",
    interaction_id: str = "inter_1",
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": interaction_id,
        "token": f"tok_{interaction_id}",
        "type": 3,
        "channel_id": channel_id,
        "data": {"component_type": 2, "custom_id": custom_id},
        "message": {"id": message_id, "channel_id": channel_id, "embeds": [{"title": "Card"}]},
    }
    if guild_id is not None:
        payload["guild_id"] = guild_id
        payload["member"] = {"user": {"id": discord_user_id}}
    else:
        payload["user"] = {"id": discord_user_id}
    return payload


def test_approve_cas_double_click_and_b15_channel_auth(tmp_path) -> None:
    async def _run() -> None:
        ctx = _build_fixture(tmp_path)
        await ctx["bridge"].reload_user(ctx["user_id"])
        rest = ctx["clients_by_token"]["MTIzNDU2Nzg5MDEyMzQ1Njc4.global.tokG"]

        init = ctx["pulse_store"].create_initiative(
            ctx["user_id"],
            ctx["pulse"].pulse_id,
            kind="proposal",
            title="Fix flaky OAuth test",
            summary_markdown="Isolate clock fixture in OAuth test.",
            dedupe_key="disc-approve-1",
            state="awaiting_approval",
        )
        msg_id, _ = await publish_pulse_initiative_card(
            rest,
            ctx["discord_store"],
            user_id=ctx["user_id"],
            pulse=ctx["pulse"],
            initiative=init,
            channel_id="777777777777777777",
        )
        sent_card = rest.sent_messages[-1]
        approve_custom_id = sent_card["components"][0]["components"][0]["custom_id"]

        # 1. Unauthorized Discord user is blocked fail-closed
        unauth = await ctx["bridge"].handle_interaction_create(
            ctx["user_id"],
            _button_interaction(
                custom_id=approve_custom_id,
                channel_id="777777777777777777",
                message_id=msg_id,
                discord_user_id="999888777666555444",
                interaction_id="inter_unauth",
            ),
        )
        assert unauth == {"status": "unauthorized"}

        # 2. B-15 blocks unrouted guild channel with "Canal não autorizado."
        bad_ch = await ctx["bridge"].handle_interaction_create(
            ctx["user_id"],
            _button_interaction(
                custom_id=approve_custom_id,
                channel_id="888888888888888888",
                message_id=msg_id,
                interaction_id="inter_bad_ch",
            ),
        )
        assert bad_ch == {"status": "unauthorized_channel"}
        assert rest.acks[-1]["data"]["content"] == "Canal não autorizado."

        # 3. Routed Pulse channel IS authorized by B-15 even with allowed_channel_ids=[]
        ok = await ctx["bridge"].handle_interaction_create(
            ctx["user_id"],
            _button_interaction(
                custom_id=approve_custom_id,
                channel_id="777777777777777777",
                message_id=msg_id,
                interaction_id="inter_ok",
            ),
        )
        assert ok is not None and ok["status"] == "ok" and ok["dispatched"] is True
        assert len(ctx["spy_orch"].calls) == 1
        updated = ctx["pulse_store"].get_initiative(ctx["user_id"], init.initiative_id)
        assert updated.state == "approved"
        assert updated.resolved_via == "discord"
        assert len(rest.edited_messages) == 1
        assert rest.edited_messages[0]["components"][0]["components"][0]["disabled"] is True

        # 4. Double-click approve returns already_consumed_or_expired and does NOT re-dispatch
        dup = await ctx["bridge"].handle_interaction_create(
            ctx["user_id"],
            _button_interaction(
                custom_id=approve_custom_id,
                channel_id="777777777777777777",
                message_id=msg_id,
                interaction_id="inter_dup",
            ),
        )
        assert dup == {"status": "already_consumed_or_expired"}
        assert len(ctx["spy_orch"].calls) == 1
        await ctx["bridge"].stop()

    asyncio.run(_run())


def test_discuss_thread_preserves_approve_snooze_reject_bindings(tmp_path) -> None:
    async def _run() -> None:
        ctx = _build_fixture(tmp_path)
        await ctx["bridge"].reload_user(ctx["user_id"])
        rest = ctx["clients_by_token"]["MTIzNDU2Nzg5MDEyMzQ1Njc4.global.tokG"]

        init = ctx["pulse_store"].create_initiative(
            ctx["user_id"],
            ctx["pulse"].pulse_id,
            kind="proposal",
            title="Migrate webhook queue",
            summary_markdown="Move webhook retries to durable table.",
            dedupe_key="disc-thread-1",
            state="awaiting_approval",
        )
        msg_id, _ = await publish_pulse_initiative_card(
            rest,
            ctx["discord_store"],
            user_id=ctx["user_id"],
            pulse=ctx["pulse"],
            initiative=init,
            channel_id="777777777777777777",
        )
        buttons = rest.sent_messages[-1]["components"][0]["components"]
        approve_cid = buttons[0]["custom_id"]
        discuss_cid = buttons[1]["custom_id"]

        res_thread = await ctx["bridge"].handle_interaction_create(
            ctx["user_id"],
            _button_interaction(
                custom_id=discuss_cid,
                channel_id="777777777777777777",
                message_id=msg_id,
                interaction_id="inter_thread",
            ),
        )
        assert res_thread is not None and res_thread["status"] == "thread_created"
        thread_id = res_thread["thread_id"]
        assert thread_id
        assert len(rest.created_threads) == 1

        # Route persisted in discord_channel_routes
        route = ctx["discord_store"].get_channel_route(
            ctx["user_id"],
            "777777777777777777",
            thread_id=thread_id,
        )
        assert route is not None
        assert route.conversation_id == res_thread["conversation_id"]

        # Sibling bindings approve/snooze/reject are STILL unconsumed!
        bindings = ctx["discord_store"].list_bindings_for_message(ctx["user_id"], msg_id)
        by_action = {b.payload["action"]: b for b in bindings}
        assert by_action["discuss_thread"].is_consumed is True
        assert by_action["approve"].is_consumed is False
        assert by_action["snooze"].is_consumed is False
        assert by_action["reject"].is_consumed is False

        # Clicking Approve afterwards STILL works!
        res_approve = await ctx["bridge"].handle_interaction_create(
            ctx["user_id"],
            _button_interaction(
                custom_id=approve_cid,
                channel_id="777777777777777777",
                message_id=msg_id,
                interaction_id="inter_after_thread",
            ),
        )
        assert res_approve is not None and res_approve["status"] == "ok"
        assert ctx["pulse_store"].get_initiative(ctx["user_id"], init.initiative_id).state == "approved"
        await ctx["bridge"].stop()

    asyncio.run(_run())


def test_snooze_reject_and_objective_confirm_dismiss(tmp_path) -> None:
    async def _run() -> None:
        ctx = _build_fixture(tmp_path)
        await ctx["bridge"].reload_user(ctx["user_id"])
        rest = ctx["clients_by_token"]["MTIzNDU2Nzg5MDEyMzQ1Njc4.global.tokG"]

        # Snooze
        init_s = ctx["pulse_store"].create_initiative(
            ctx["user_id"],
            ctx["pulse"].pulse_id,
            kind="proposal",
            title="Snooze me",
            dedupe_key="disc-snooze-1",
            state="awaiting_approval",
        )
        msg_s, _ = await publish_pulse_initiative_card(
            rest,
            ctx["discord_store"],
            user_id=ctx["user_id"],
            pulse=ctx["pulse"],
            initiative=init_s,
            channel_id="777777777777777777",
        )
        snooze_cid = rest.sent_messages[-1]["components"][0]["components"][2]["custom_id"]
        res_s = await ctx["bridge"].handle_interaction_create(
            ctx["user_id"],
            _button_interaction(custom_id=snooze_cid, channel_id="777777777777777777", message_id=msg_s, interaction_id="i_s"),
        )
        assert res_s is not None and res_s["state"] == "snoozed"
        assert ctx["pulse_store"].get_initiative(ctx["user_id"], init_s.initiative_id).snoozed_until is not None

        # Reject
        init_r = ctx["pulse_store"].create_initiative(
            ctx["user_id"],
            ctx["pulse"].pulse_id,
            kind="proposal",
            title="Reject me",
            dedupe_key="disc-reject-1",
            state="awaiting_approval",
        )
        msg_r, _ = await publish_pulse_initiative_card(
            rest,
            ctx["discord_store"],
            user_id=ctx["user_id"],
            pulse=ctx["pulse"],
            initiative=init_r,
            channel_id="777777777777777777",
        )
        reject_cid = rest.sent_messages[-1]["components"][0]["components"][3]["custom_id"]
        res_r = await ctx["bridge"].handle_interaction_create(
            ctx["user_id"],
            _button_interaction(custom_id=reject_cid, channel_id="777777777777777777", message_id=msg_r, interaction_id="i_r"),
        )
        assert res_r is not None and res_r["state"] == "rejected"

        # Objective confirm & dismiss
        obj1 = ctx["pulse_store"].create_objective(
            ctx["user_id"],
            ctx["pulse"].pulse_id,
            title="Reduce API p99 latency",
            source_kind="inferred",
            status="suggested",
        )
        msg_o1, _ = await publish_pulse_objective_card(
            rest,
            ctx["discord_store"],
            user_id=ctx["user_id"],
            pulse=ctx["pulse"],
            objective=obj1,
            channel_id="777777777777777777",
        )
        confirm_cid = rest.sent_messages[-1]["components"][0]["components"][0]["custom_id"]
        res_o1 = await ctx["bridge"].handle_interaction_create(
            ctx["user_id"],
            _button_interaction(custom_id=confirm_cid, channel_id="777777777777777777", message_id=msg_o1, interaction_id="i_o1"),
        )
        assert res_o1 is not None and res_o1["objective_status"] == "active"

        obj2 = ctx["pulse_store"].create_objective(
            ctx["user_id"],
            ctx["pulse"].pulse_id,
            title="Low priority cleanup",
            source_kind="inferred",
            status="suggested",
        )
        msg_o2, _ = await publish_pulse_objective_card(
            rest,
            ctx["discord_store"],
            user_id=ctx["user_id"],
            pulse=ctx["pulse"],
            objective=obj2,
            channel_id="777777777777777777",
        )
        dismiss_cid = rest.sent_messages[-1]["components"][0]["components"][1]["custom_id"]
        res_o2 = await ctx["bridge"].handle_interaction_create(
            ctx["user_id"],
            _button_interaction(custom_id=dismiss_cid, channel_id="777777777777777777", message_id=msg_o2, interaction_id="i_o2"),
        )
        assert res_o2 is not None and res_o2["objective_status"] == "archived"
        await ctx["bridge"].stop()

    asyncio.run(_run())


def test_dedicated_pulse_runner_b6_isolation_and_lifecycle(tmp_path) -> None:
    async def _run() -> None:
        ctx = _build_fixture(tmp_path)
        extra_pulse = ctx["pulse_store"].create_extra_pulse(
            ctx["user_id"],
            display_name="Infra Guardian",
            slug="infra-guardian",
        )
        dedicated_token = "MTIzNDU2Nzg5MDEyMzQ1Njc4.dedic.tokD"
        ctx["discord_store"].upsert_pulse_route(
            ctx["user_id"],
            extra_pulse.pulse_id,
            delivery_mode="channel",
            channel_id="666666666666666666",
            dedicated_bot_token=dedicated_token,
            dedicated_bot_user_id="444444444444444444",
            enabled=True,
        )

        await ctx["bridge"].start()
        assert (ctx["user_id"], extra_pulse.pulse_id) in ctx["bridge"]._pulse_runners
        ded_rest = ctx["clients_by_token"][dedicated_token]
        ded_gw = ctx["gateways_by_token"][dedicated_token]
        assert ded_gw.started is True

        # Trigger interaction through dedicated gateway callback -> MUST use dedicated rest_client (B6)!
        init = ctx["pulse_store"].create_initiative(
            ctx["user_id"],
            extra_pulse.pulse_id,
            kind="proposal",
            title="Dedicated bot decision",
            dedupe_key="ded-bot-1",
            state="awaiting_approval",
        )
        msg_id, _ = await publish_pulse_initiative_card(
            ded_rest,
            ctx["discord_store"],
            user_id=ctx["user_id"],
            pulse=extra_pulse,
            initiative=init,
            channel_id="666666666666666666",
        )
        approve_cid = ded_rest.sent_messages[-1]["components"][0]["components"][0]["custom_id"]
        await ded_gw.callbacks["on_interaction"](
            _button_interaction(
                custom_id=approve_cid,
                channel_id="666666666666666666",
                message_id=msg_id,
                interaction_id="inter_ded",
            )
        )
        await ctx["bridge"].wait_background_tasks(user_id=ctx["user_id"])
        assert len(ded_rest.acks) == 1
        assert ded_rest.acks[0]["token"] == dedicated_token
        assert len(ded_rest.edited_messages) == 1

        # stop_pulse_runner stops dedicated runner
        await ctx["bridge"].stop_pulse_runner(ctx["user_id"], extra_pulse.pulse_id)
        assert (ctx["user_id"], extra_pulse.pulse_id) not in ctx["bridge"]._pulse_runners
        assert ded_gw.stopped is True
        assert ded_rest.closed is True

        # Reload and verify stop_user also stops dedicated pulse runners
        await ctx["bridge"].reload_pulse_runner(ctx["user_id"], extra_pulse.pulse_id)
        assert (ctx["user_id"], extra_pulse.pulse_id) in ctx["bridge"]._pulse_runners
        await ctx["bridge"].stop_user(ctx["user_id"])
        assert (ctx["user_id"], extra_pulse.pulse_id) not in ctx["bridge"]._pulse_runners

    asyncio.run(_run())


def test_voice_reply_attached_when_route_voice_reply_enabled(tmp_path) -> None:
    async def _run() -> None:
        wav_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32
        ctx = _build_fixture(
            tmp_path,
            voice_tts_fn=lambda text, **_kw: DiscordFileAttachment(
                filename="orin-voice-reply.wav",
                content=wav_bytes,
                content_type="audio/wav",
            ),
        )
        await ctx["bridge"].reload_user(ctx["user_id"])
        rest = ctx["clients_by_token"]["MTIzNDU2Nzg5MDEyMzQ1Njc4.global.tokG"]

        result = await ctx["bridge"].handle_message_create(
            ctx["user_id"],
            {
                "id": "msg_voice_1",
                "channel_id": "777777777777777777",
                "guild_id": "999999999999999999",
                "flags": 1 << 13,  # IS_VOICE_MESSAGE
                "content": "",
                "author": {"id": "555555555555555555", "bot": False},
                "attachments": [
                    {
                        "id": "att_1",
                        "filename": "voice-message.ogg",
                        "content_type": "audio/ogg",
                        "size": 1024,
                        "duration_secs": 3.5,
                        "waveform": "AAAA",
                        "url": "https://cdn.discordapp.com/attachments/1/2/voice-message.ogg",
                    }
                ],
            },
        )
        assert result is not None
        assert len(rest.sent_messages) >= 1
        last_sent = rest.sent_messages[-1]
        assert any(
            getattr(att, "filename", "") == "orin-voice-reply.wav"
            for att in last_sent["attachments"]
        )
        await ctx["bridge"].stop()

    asyncio.run(_run())


def test_reload_user_restarts_dedicated_pulse_runners(tmp_path) -> None:
    """MAJOR #1: reload_user must restart enabled dedicated Pulse bot runners instead of leaving them stopped."""
    async def _run() -> None:
        ctx = _build_fixture(tmp_path)
        extra_pulse = ctx["pulse_store"].create_extra_pulse(
            ctx["user_id"],
            display_name="Night Watch",
            slug="night-watch",
        )
        dedicated_token = "MTIzNDU2Nzg5MDEyMzQ1Njc4.dedic.tokR1"
        ctx["discord_store"].upsert_pulse_route(
            ctx["user_id"],
            extra_pulse.pulse_id,
            delivery_mode="channel",
            channel_id="666666666666666666",
            dedicated_bot_token=dedicated_token,
            dedicated_bot_user_id="444444444444444444",
            enabled=True,
        )

        # Calling reload_user directly must start both the global runner and the dedicated pulse runner
        await ctx["bridge"].reload_user(ctx["user_id"])
        assert ctx["user_id"] in ctx["bridge"]._runners
        assert (ctx["user_id"], extra_pulse.pulse_id) in ctx["bridge"]._pulse_runners
        assert ctx["gateways_by_token"][dedicated_token].started is True

        # Calling reload_user a second time (e.g., after PUT /v1/integrations/discord) keeps the dedicated runner alive
        await ctx["bridge"].reload_user(ctx["user_id"])
        assert (ctx["user_id"], extra_pulse.pulse_id) in ctx["bridge"]._pulse_runners
        assert ctx["gateways_by_token"][dedicated_token].started is True
        await ctx["bridge"].stop()

    asyncio.run(_run())


def test_duplicate_bot_user_id_refused_in_reload_pulse_runner_and_handle_ready(tmp_path) -> None:
    """MINOR #9: Bridge refuses to run a dedicated pulse runner with the same bot_user_id as the global bot."""
    async def _run() -> None:
        ctx = _build_fixture(tmp_path)
        extra_pulse = ctx["pulse_store"].create_extra_pulse(
            ctx["user_id"],
            display_name="Dup Bot Pulse",
            slug="dup-bot-pulse",
        )
        # Global bot has bot_user_id="111111111111111111"
        ctx["discord_store"].update_bot_identity(
            ctx["user_id"],
            application_id="111111111111111111",
            bot_user_id="111111111111111111",
            bot_username="GlobalBot",
        )
        colliding_token = "MTIzNDU2Nzg5MDEyMzQ1Njc4.dedic.dupBot"
        ctx["discord_store"].upsert_pulse_route(
            ctx["user_id"],
            extra_pulse.pulse_id,
            delivery_mode="channel",
            channel_id="666666666666666666",
            dedicated_bot_token=colliding_token,
            dedicated_bot_user_id="111111111111111111",
            enabled=True,
        )

        # reload_pulse_runner must refuse to start colliding dedicated runner
        res = await ctx["bridge"].reload_pulse_runner(ctx["user_id"], extra_pulse.pulse_id)
        assert res is None
        assert (ctx["user_id"], extra_pulse.pulse_id) not in ctx["bridge"]._pulse_runners

        # Even if global bot_user_id was unknown initially, _handle_ready stops colliding pulse runner
        ctx["discord_store"].update_bot_identity(
            ctx["user_id"],
            application_id=None,
            bot_user_id=None,
            bot_username=None,
        )
        await ctx["bridge"].reload_user(ctx["user_id"])
        assert (ctx["user_id"], extra_pulse.pulse_id) in ctx["bridge"]._pulse_runners
        await ctx["bridge"]._handle_ready(
            ctx["user_id"],
            {"user": {"id": "111111111111111111", "username": "GlobalBot"}, "application": {"id": "111111111111111111"}},
        )
        assert (ctx["user_id"], extra_pulse.pulse_id) not in ctx["bridge"]._pulse_runners
        await ctx["bridge"].stop()

    asyncio.run(_run())


def test_discuss_thread_uses_i18n_catalog_and_snoozed_approve_dispatches(tmp_path) -> None:
    """MINOR #11: discuss_thread uses discord.pulse.thread_created i18n key; approving snoozed initiative dispatches."""
    from agentos.i18n.messages import translate
    from agentos.i18n.store import UserLanguageStore

    async def _run() -> None:
        ctx = _build_fixture(tmp_path)
        await ctx["bridge"].reload_user(ctx["user_id"])
        rest = ctx["clients_by_token"]["MTIzNDU2Nzg5MDEyMzQ1Njc4.global.tokG"]

        # 1. Switch locale to pt-BR and verify discuss_thread ack matches i18n catalog
        UserLanguageStore(ctx["engine"]).set_ui_locale(ctx["user_id"], "pt-BR")
        init_thread = ctx["pulse_store"].create_initiative(
            ctx["user_id"],
            ctx["pulse"].pulse_id,
            kind="proposal",
            title="Revisar fila de jobs",
            dedupe_key="minor11-thread-pt",
            state="awaiting_approval",
        )
        msg_id, _ = await publish_pulse_initiative_card(
            rest,
            ctx["discord_store"],
            user_id=ctx["user_id"],
            pulse=ctx["pulse"],
            initiative=init_thread,
            channel_id="777777777777777777",
            locale="pt-BR",
        )
        discuss_cid = rest.sent_messages[-1]["components"][0]["components"][1]["custom_id"]
        res_thread = await ctx["bridge"].handle_interaction_create(
            ctx["user_id"],
            _button_interaction(
                custom_id=discuss_cid,
                channel_id="777777777777777777",
                message_id=msg_id,
                interaction_id="inter_thread_pt",
            ),
        )
        assert res_thread is not None and res_thread["status"] == "thread_created"
        expected_prefix = translate("discord.pulse.thread_created", locale="pt-BR", title="Revisar fila de jobs")
        assert rest.acks[-1]["data"]["content"].startswith(expected_prefix)
        assert f"<#{res_thread['thread_id']}>" in rest.acks[-1]["data"]["content"]

        # 2. Approving a snoozed initiative that still needs orchestration dispatches cleanly
        init_snoozed = ctx["pulse_store"].create_initiative(
            ctx["user_id"],
            ctx["pulse"].pulse_id,
            kind="code_preparation",
            title="Prepare fix after snooze",
            dedupe_key="minor11-snoozed-approve",
            state="snoozed",
        )
        msg_s, _ = await publish_pulse_initiative_card(
            rest,
            ctx["discord_store"],
            user_id=ctx["user_id"],
            pulse=ctx["pulse"],
            initiative=init_snoozed,
            channel_id="777777777777777777",
        )
        approve_cid = rest.sent_messages[-1]["components"][0]["components"][0]["custom_id"]
        res_app = await ctx["bridge"].handle_interaction_create(
            ctx["user_id"],
            _button_interaction(
                custom_id=approve_cid,
                channel_id="777777777777777777",
                message_id=msg_s,
                interaction_id="inter_snoozed_app",
            ),
        )
        assert res_app is not None
        assert res_app["status"] == "ok"
        assert res_app["dispatched"] is True
        assert ctx["spy_orch"].calls[-1]["initiative_id"] == init_snoozed.initiative_id
        assert ctx["spy_orch"].calls[-1]["approved_by_human"] is True
        await ctx["bridge"].stop()

    asyncio.run(_run())
