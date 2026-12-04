"""Integration tests for Discord 2.0 discovery and Multi-Pulse routing endpoints."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import select

from agentos.api.discord_routes import clear_message_content_intent_cache
from agentos.discord.gateway_client import DiscordRuntimeStatus
from agentos.discord.rest_client import DiscordApiError
from agentos.installation import reset_cached_paths
from agentos.persistence.postgres.schema import discord_pulse_routes
from agentos.pulse.store import PulseStore
from tests.integration.server_world import build_server_world


class _FakeGatewayClient:
    def __init__(self, bot_token: str, **_: Any) -> None:
        self.bot_token = bot_token
        self._status = DiscordRuntimeStatus(
            status="connected",
            last_connected_at=datetime.now(UTC),
            bot_user_id="999888777666555444",
            bot_username="OrinGlobalBot",
            bot_application_id="111222333444555666",
        )

    @property
    def status_snapshot(self) -> DiscordRuntimeStatus:
        return self._status

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None


class _FakeDiscord2RestClient:
    def __init__(
        self,
        bot_token: str,
        *,
        bot_id: str = "999888777666555444",
        bot_username: str = "OrinGlobalBot",
        app_id: str = "111222333444555666",
        app_flags: int = 1 << 18,
        members_forbidden: bool = False,
    ) -> None:
        self.bot_token = bot_token
        self.bot_id = bot_id
        self.bot_username = bot_username
        self.app_id = app_id
        self.app_flags = app_flags
        self.members_forbidden = members_forbidden
        self.calls: list[str] = []
        self.closed = False

    async def get_current_bot(self) -> dict[str, Any]:
        self.calls.append("get_current_bot")
        return {
            "id": self.bot_id,
            "username": self.bot_username,
            "discriminator": "0",
            "application_id": self.app_id,
        }

    async def get_current_application(self) -> dict[str, Any]:
        self.calls.append("get_current_application")
        return {"id": self.app_id, "flags": self.app_flags}

    async def list_bot_guilds(self, *, limit: int = 200) -> list[dict[str, Any]]:
        self.calls.append("list_bot_guilds")
        return [
            {"id": "222333444555666777", "name": "Engineering HQ", "icon": "abc", "owner": True},
        ]

    async def list_guild_channels(self, guild_id: str) -> list[dict[str, Any]]:
        self.calls.append(f"list_guild_channels:{guild_id}")
        return [
            {"id": "333444555666777888", "name": "general", "type": 0, "position": 1},
            {"id": "333444555666777889", "name": "Voice Lounge", "type": 2, "position": 2},
            {"id": "333444555666777890", "name": "announcements", "type": 5, "position": 0},
            {"id": "333444555666777891", "name": "ops-forum", "type": 15, "position": 3},
        ]

    async def list_guild_members(self, guild_id: str, *, limit: int = 200) -> list[dict[str, Any]]:
        self.calls.append(f"list_guild_members:{guild_id}")
        if self.members_forbidden:
            raise DiscordApiError("Missing Access", status_code=403, error_code=50001)
        return [
            {"user": {"id": "444555666777888999", "username": "alice", "global_name": "Alice"}},
            {"user": {"id": "444555666777888998", "username": "somebot", "bot": True}},
        ]

    async def aclose(self) -> None:
        self.closed = True


@pytest.fixture()
def world(tmp_path, monkeypatch):
    clear_message_content_intent_cache()
    w = build_server_world(tmp_path, monkeypatch)
    w.services.discord_bridge._gateway_client_factory = _FakeGatewayClient
    w.services.discord_bridge._rest_client_factory = lambda token: _FakeDiscord2RestClient(token)
    yield w
    clear_message_content_intent_cache()
    reset_cached_paths()


def test_discord_guilds_and_channels_discovery_with_403_members_fallback(world) -> None:
    user = world.admin()
    raw_token = "MTIzNDU2Nzg5MDEyMzQ1Njc4.globalTokenForDiscovery.z8Yw"

    # Save global bot token first
    save_resp = user.api.put(
        "/v1/integrations/discord",
        json={
            "enabled": False,
            "bot_token": raw_token,
            "allowed_discord_user_ids": ["123456789012345678"],
        },
        headers=user.headers(),
    )
    assert save_resp.status_code == 200

    # 1. GET /v1/discord/guilds discovers guilds and refreshes intent cache
    guilds_resp = user.api.get("/v1/discord/guilds", headers=user.headers())
    assert guilds_resp.status_code == 200, guilds_resp.text
    gdata = guilds_resp.json()
    assert len(gdata["guilds"]) == 1
    assert gdata["guilds"][0]["id"] == "222333444555666777"
    assert gdata["message_content_intent"] == "enabled"
    assert gdata["invite_url"] == (
        "https://discord.com/oauth2/authorize"
        "?client_id=111222333444555666"
        "&permissions=277025770560"
        "&scope=bot%20applications.commands"
    )

    # 2. Invalid guild_id Snowflake is rejected with 400
    bad_gid_resp = user.api.get("/v1/discord/guilds/not-a-snowflake/channels", headers=user.headers())
    assert bad_gid_resp.status_code == 400
    assert bad_gid_resp.json()["error"]["code"] == "invalid_guild_id"

    # 3. Valid guild_id returns filtered text/announcement/forum channels + human members
    ch_resp = user.api.get("/v1/discord/guilds/222333444555666777/channels", headers=user.headers())
    assert ch_resp.status_code == 200, ch_resp.text
    cdata = ch_resp.json()
    assert cdata["guild_id"] == "222333444555666777"
    assert [c["name"] for c in cdata["channels"]] == ["announcements", "general", "ops-forum"]
    assert cdata["members_intent_missing"] is False
    assert [m["username"] for m in cdata["members"]] == ["alice"]

    # 4. Graceful 403 fallback when Server Members Intent is disabled
    world.services.discord_bridge._rest_client_factory = lambda token: _FakeDiscord2RestClient(
        token,
        members_forbidden=True,
    )
    ch_403_resp = user.api.get("/v1/discord/guilds/222333444555666777/channels", headers=user.headers())
    assert ch_403_resp.status_code == 200, ch_403_resp.text
    c403 = ch_403_resp.json()
    assert len(c403["channels"]) == 3
    assert c403["members"] == []
    assert c403["members_intent_missing"] is True


def test_pulse_routes_crud_cross_user_isolation_duplicate_bot_409_and_encryption(world) -> None:
    admin = world.admin()
    member = world.member("member-b")

    pulse_store = PulseStore(world.engine)
    primary_a = pulse_store.ensure_primary(admin.user_id)
    extra_a = pulse_store.create_extra_pulse(
        admin.user_id,
        display_name="Infra Watch",
        slug="infra-watch",
    )
    primary_b = pulse_store.ensure_primary(member.user_id)

    # Save global bot for admin and test it so bot_user_id is persisted
    global_token = "MTIzNDU2Nzg5MDEyMzQ1Njc4.globalBotToken.1111"
    admin.api.put(
        "/v1/integrations/discord",
        json={
            "enabled": False,
            "bot_token": global_token,
            "allowed_discord_user_ids": ["123456789012345678"],
        },
        headers=admin.headers(),
    )
    test_resp = admin.api.post(
        "/v1/integrations/discord/test",
        json={"send_dm": False},
        headers=admin.headers(),
    )
    assert test_resp.status_code == 200

    # Configure token->bot_id mapping on fake REST client
    dedicated_token_1 = "OTg3NjU0MzIxMDk4NzY1NDMy.dedicatedBotOne.9999"
    dedicated_token_dup = "OTg3NjU0MzIxMDk4NzY1NDMy.dedicatedBotSameId.8888"

    def _rest_factory(token: str) -> _FakeDiscord2RestClient:
        if token == global_token:
            return _FakeDiscord2RestClient(
                token,
                bot_id="999888777666555444",
                bot_username="OrinGlobalBot",
                app_id="111222333444555666",
            )
        if token in {dedicated_token_1, dedicated_token_dup}:
            return _FakeDiscord2RestClient(
                token,
                bot_id="777888999000111222",
                bot_username="InfraBot",
                app_id="777888999000111222",
            )
        return _FakeDiscord2RestClient(token)

    world.services.discord_bridge._rest_client_factory = _rest_factory

    # 1. Cross-user PUT and DELETE on another user's pulse_id MUST return 404
    cross_put = admin.api.put(
        f"/v1/discord/pulse-routes/{primary_b.pulse_id}",
        json={"delivery_mode": "dm"},
        headers=admin.headers(),
    )
    assert cross_put.status_code == 404

    cross_del = admin.api.delete(
        f"/v1/discord/pulse-routes/{primary_b.pulse_id}",
        headers=admin.headers(),
    )
    assert cross_del.status_code == 404

    cross_guilds = admin.api.get(
        f"/v1/discord/guilds?pulse_id={primary_b.pulse_id}",
        headers=admin.headers(),
    )
    assert cross_guilds.status_code == 404

    # 2. Dedicated bot colliding with global bot_user_id MUST return 409 Conflict
    dup_global_resp = admin.api.put(
        f"/v1/discord/pulse-routes/{extra_a.pulse_id}",
        json={
            "delivery_mode": "channel",
            "guild_id": "222333444555666777",
            "channel_id": "333444555666777888",
            "dedicated_bot_token": global_token,
        },
        headers=admin.headers(),
    )
    assert dup_global_resp.status_code == 409
    assert dup_global_resp.json()["error"]["code"] == "duplicate_discord_bot"

    # 3. Valid dedicated bot route succeeds, encrypts token via HKDF, and never leaks plaintext
    ok_put = admin.api.put(
        f"/v1/discord/pulse-routes/{extra_a.pulse_id}",
        json={
            "delivery_mode": "channel",
            "guild_id": "222333444555666777",
            "channel_id": "333444555666777888",
            "dedicated_bot_token": dedicated_token_1,
            "voice_reply_enabled": True,
        },
        headers=admin.headers(),
    )
    assert ok_put.status_code == 200, ok_put.text
    put_data = ok_put.json()
    assert dedicated_token_1 not in ok_put.text
    assert put_data["pulse_id"] == extra_a.pulse_id
    assert put_data["delivery_mode"] == "channel"
    assert put_data["has_dedicated_bot_token"] is True
    assert put_data["dedicated_bot_token_hint"] == "...9999"
    assert put_data["dedicated_bot_user_id"] == "777888999000111222"
    assert put_data["dedicated_bot_username"] == "InfraBot"
    assert put_data["voice_reply_enabled"] is True

    # Verify HKDF ciphertext in DB (never plaintext)
    with world.engine.connect() as conn:
        row = (
            conn.execute(
                select(discord_pulse_routes.c.dedicated_bot_token_ciphertext).where(
                    discord_pulse_routes.c.user_id == admin.user_id,
                    discord_pulse_routes.c.pulse_id == extra_a.pulse_id,
                )
            )
            .mappings()
            .one()
        )
    ciphertext = str(row["dedicated_bot_token_ciphertext"])
    assert ciphertext.startswith("enc:v2:")
    assert dedicated_token_1 not in ciphertext
    assert (
        world.services.discord_store.get_decrypted_dedicated_bot_token(admin.user_id, extra_a.pulse_id)
        == dedicated_token_1
    )

    # 4. Duplicate bot_user_id on sibling Pulse route MUST return 409 Conflict
    dup_sibling_resp = admin.api.put(
        f"/v1/discord/pulse-routes/{primary_a.pulse_id}",
        json={
            "delivery_mode": "dm",
            "dedicated_bot_token": dedicated_token_dup,
        },
        headers=admin.headers(),
    )
    assert dup_sibling_resp.status_code == 409
    assert dup_sibling_resp.json()["error"]["code"] == "duplicate_discord_bot"

    # 5. GET /v1/discord/pulse-routes lists only admin's routes and never leaks plaintext
    list_resp = admin.api.get("/v1/discord/pulse-routes", headers=admin.headers())
    assert list_resp.status_code == 200
    assert dedicated_token_1 not in list_resp.text
    items = list_resp.json()["items"]
    assert len(items) == 1 and items[0]["pulse_id"] == extra_a.pulse_id

    member_list = member.api.get("/v1/discord/pulse-routes", headers=member.headers())
    assert member_list.status_code == 200
    assert member_list.json()["items"] == []

    # 6. DELETE removes route cleanly
    del_resp = admin.api.delete(
        f"/v1/discord/pulse-routes/{extra_a.pulse_id}",
        headers=admin.headers(),
    )
    assert del_resp.status_code == 200
    assert del_resp.json() == {"deleted": True, "pulse_id": extra_a.pulse_id}
    assert world.services.discord_store.get_pulse_route(admin.user_id, extra_a.pulse_id) is None
