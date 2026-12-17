"""Unit tests for Discord 2.0 REST discovery helpers, Pulse card formatters, and voice reply synthesis."""
from __future__ import annotations

from datetime import UTC, datetime
import json
from typing import Any

import httpx
import pytest

from agentos.discord.formatter import (
    BUTTON_MAX_LABEL_CHARS,
    COLOR_WAITING_USER,
    EMBED_MAX_FIELDS,
    build_pulse_daily_digest_embed,
    build_pulse_initiative_card,
    build_pulse_initiative_resolved_components,
    build_pulse_objective_card,
    build_pulse_objective_resolved_components,
)
from agentos.discord.rest_client import (
    DISCORD_DEFAULT_BOT_PERMISSIONS,
    DiscordFileAttachment,
    DiscordRestClient,
    build_bot_invite_url,
    inspect_message_content_intent,
)
from agentos.discord.voice_reply import (
    MAX_VOICE_REPLY_CHARS,
    prepare_tts_text,
    synthesize_discord_voice_reply,
)
from agentos.pulse.models import PulseInitiative, PulseInstance, PulseObjective


def _sample_pulse() -> PulseInstance:
    return PulseInstance(
        pulse_id="pulse_1",
        user_id="user-1",
        slug="guardian",
        is_primary=False,
        display_name="Ops Guardian",
    )


def _sample_initiative(*, tainted: bool = False) -> PulseInitiative:
    return PulseInitiative(
        initiative_id="init_abc123",
        user_id="user-1",
        pulse_id="pulse_1",
        kind="code_preparation",
        title="Fix flaky webhook retry backoff",
        dedupe_key="webhook-backoff",
        state="awaiting_approval",
        urgency="normal",
        summary_markdown="Detected 3 retries timing out.\nPrepared a bounded exponential backoff patch.\nAll unit tests pass locally.",
        why_now="Error rate crossed 2% in the last 15 minutes.",
        worktree_branch="pulse/fix-webhook-backoff",
        tokens_spent=4200,
        tainted=tainted,
    )


def test_build_bot_invite_url_and_intent_inspection() -> None:
    assert DISCORD_DEFAULT_BOT_PERMISSIONS == 277025770560
    assert build_bot_invite_url("123456789012345678") == (
        "https://discord.com/oauth2/authorize"
        "?client_id=123456789012345678"
        "&permissions=277025770560"
        "&scope=bot%20applications.commands"
    )
    assert build_bot_invite_url(None) is None
    assert build_bot_invite_url("") is None
    assert build_bot_invite_url("not-a-snowflake") is None
    assert build_bot_invite_url("12345") is None
    assert build_bot_invite_url("123456789012345678/../../evil") is None

    assert inspect_message_content_intent({"flags": 1 << 18}) == "enabled"
    assert inspect_message_content_intent({"flags": (1 << 18) | (1 << 19)}) == "enabled"
    assert inspect_message_content_intent({"flags": 1 << 19}) == "limited"
    assert inspect_message_content_intent({"flags": 0}) == "disabled"
    assert inspect_message_content_intent({"flags": 1 << 12}) == "disabled"
    assert inspect_message_content_intent({}) == "unknown"
    assert inspect_message_content_intent({"flags": None}) == "unknown"
    assert inspect_message_content_intent(None) == "unknown"


@pytest.mark.anyio
async def test_discord_rest_client_discovery_and_thread_creation() -> None:
    captured_requests: list[tuple[str, str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        captured_requests.append((request.method, str(request.url), body))
        path = request.url.path
        if path.endswith("/applications/@me"):
            return httpx.Response(200, json={"id": "111222333444555666", "flags": 1 << 18})
        if path.endswith("/users/@me/guilds"):
            return httpx.Response(200, json=[{"id": "222333444555666777", "name": "Orin HQ"}])
        if path.endswith("/guilds/222333444555666777/channels"):
            return httpx.Response(200, json=[{"id": "333444555666777888", "name": "alerts", "type": 0}])
        if path.endswith("/guilds/222333444555666777/members"):
            return httpx.Response(200, json=[{"user": {"id": "444555666777888999", "username": "alice"}}])
        if path.endswith("/channels/333444555666777888/messages/555666777888999000/threads"):
            return httpx.Response(201, json={"id": "666777888999000111", "name": body["name"]})
        return httpx.Response(404, json={"message": "Not found"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        rest = DiscordRestClient("bot-token-test", client=http_client)

        app_info = await rest.get_current_application()
        assert app_info["id"] == "111222333444555666"
        assert inspect_message_content_intent(app_info) == "enabled"

        guilds = await rest.list_bot_guilds(limit=150)
        assert len(guilds) == 1 and guilds[0]["name"] == "Orin HQ"
        assert "limit=150" in captured_requests[-1][1]

        channels = await rest.list_guild_channels("222333444555666777")
        assert channels[0]["name"] == "alerts"

        members = await rest.list_guild_members("222333444555666777", limit=50)
        assert members[0]["user"]["username"] == "alice"
        assert "limit=50" in captured_requests[-1][1]

        long_name = "Pulse discussion " + ("x" * 150)
        thread = await rest.create_thread_from_message(
            "333444555666777888",
            "555666777888999000",
            name=long_name,
            auto_archive_duration=1440,
        )
        assert thread["id"] == "666777888999000111"
        sent_thread_body = captured_requests[-1][2]
        assert len(sent_thread_body["name"]) <= 100
        assert sent_thread_body["auto_archive_duration"] == 1440

        # Invalid guild_id Snowflake MUST fail before path interpolation
        with pytest.raises(ValueError, match="guild_id"):
            await rest.list_guild_channels("../evil")
        with pytest.raises(ValueError, match="guild_id"):
            await rest.list_guild_members("not-digits")

        # MINOR #10: create_thread_from_message validates BOTH channel_id and message_id as Snowflakes
        for bad_cid in ("", "123", "not-a-snowflake", "333444555666777888?x=1", "../etc"):
            with pytest.raises(ValueError, match="channel_id"):
                await rest.create_thread_from_message(bad_cid, "555666777888999000", name="Bad ch")
        for bad_mid in ("", "123", "not-a-snowflake", "555666777888999000#frag", "../etc"):
            with pytest.raises(ValueError, match="message_id"):
                await rest.create_thread_from_message("333444555666777888", bad_mid, name="Bad msg")


def test_pulse_initiative_card_normal_and_tainted_localized() -> None:
    pulse = _sample_pulse()
    bindings = {
        "approve": "b_app",
        "discuss_thread": "b_thr",
        "snooze": "b_snz",
        "reject": "b_rej",
    }

    embeds_clean, components_clean = build_pulse_initiative_card(
        pulse,
        _sample_initiative(tainted=False),
        locale="en",
        binding_ids=bindings,
    )
    assert len(embeds_clean) == 1
    embed = embeds_clean[0]
    assert embed["author"]["name"] == "Pulse · Ops Guardian"
    assert embed["title"] == "Fix flaky webhook retry backoff"
    assert any(f["name"] == "Why now" for f in embed["fields"])
    assert any("pulse/fix-webhook-backoff" in f["value"] for f in embed["fields"])
    assert not any("External source" in f["value"] for f in embed["fields"])

    assert len(components_clean) == 1
    buttons = components_clean[0]["components"]
    assert [b["style"] for b in buttons] == [3, 1, 2, 4]
    assert [b["custom_id"] for b in buttons] == [
        "orin:pulse_init:b_app:approve",
        "orin:pulse_init:b_thr:discuss_thread",
        "orin:pulse_init:b_snz:snooze",
        "orin:pulse_init:b_rej:reject",
    ]
    assert [b["label"] for b in buttons] == ["Approve", "Discuss in thread", "Snooze", "Dismiss"]

    # Tainted initiative MUST display prominent external-source warning in pt-BR and en
    embeds_tainted_en, _ = build_pulse_initiative_card(
        pulse,
        _sample_initiative(tainted=True),
        locale="en",
        binding_ids=bindings,
    )
    assert embeds_tainted_en[0]["color"] == COLOR_WAITING_USER
    assert any("External source" in f["value"] for f in embeds_tainted_en[0]["fields"])

    embeds_tainted_pt, comps_pt = build_pulse_initiative_card(
        pulse,
        _sample_initiative(tainted=True),
        locale="pt-BR",
        binding_ids=bindings,
    )
    assert any("Fonte externa" in f["value"] for f in embeds_tainted_pt[0]["fields"])
    assert [b["label"] for b in comps_pt[0]["components"]] == [
        "Aprovar",
        "Discutir na thread",
        "Adiar",
        "Dispensar",
    ]


def test_pulse_resolved_components_strict_resolved_via_allowlist() -> None:
    ts = datetime(2026, 12, 4, 15, 30, tzinfo=UTC)

    en_comp = build_pulse_initiative_resolved_components(
        "approved",
        resolved_via="android",
        resolved_at=ts,
        locale="en",
    )
    btn_en = en_comp[0]["components"][0]
    assert btn_en["disabled"] is True
    assert "Approved via Mobile App at 15:30 UTC" in btn_en["label"]
    assert len(btn_en["label"]) <= BUTTON_MAX_LABEL_CHARS

    pt_comp = build_pulse_initiative_resolved_components(
        "rejected",
        resolved_via="web",
        resolved_at=ts,
        locale="pt-BR",
    )
    btn_pt = pt_comp[0]["components"][0]
    assert btn_pt["disabled"] is True
    assert "Dispensada via Web em 15:30 UTC" in btn_pt["label"]

    # Untrusted arbitrary resolved_via string MUST NOT be interpolated; falls back to "api"
    untrusted_comp = build_pulse_initiative_resolved_components(
        "approved",
        resolved_via="evil_injected_string_@everyone",
        resolved_at=ts,
        locale="en",
    )
    btn_untrusted = untrusted_comp[0]["components"][0]
    assert "evil_injected" not in btn_untrusted["label"]
    assert "@everyone" not in btn_untrusted["label"]
    assert "via API" in btn_untrusted["label"]


def test_pulse_objective_card_resolved_and_daily_digest() -> None:
    pulse = _sample_pulse()
    objective = PulseObjective(
        objective_id="obj_123",
        user_id="user-1",
        pulse_id="pulse_1",
        title="Keep CI green under 5 minutes",
        description="Monitor slow tests and flag regressions.",
        source_kind="inferred",
        status="suggested",
        tainted=True,
    )

    embeds, comps = build_pulse_objective_card(
        pulse,
        objective,
        locale="pt-BR",
        binding_ids={"confirm": "b_ok", "dismiss": "b_no"},
    )
    assert embeds[0]["author"]["name"] == "Pulse · Ops Guardian"
    assert "Objetivo sugerido: Keep CI green under 5 minutes" in embeds[0]["title"]
    assert any("Fonte externa" in f["value"] for f in embeds[0]["fields"])
    assert [b["custom_id"] for b in comps[0]["components"]] == [
        "orin:pulse_obj:b_ok:confirm",
        "orin:pulse_obj:b_no:dismiss",
    ]
    assert [b["label"] for b in comps[0]["components"]] == ["Confirmar objetivo", "Dispensar"]

    resolved_obj = build_pulse_objective_resolved_components(
        "confirm",
        resolved_via="discord",
        resolved_at=datetime(2026, 12, 4, 18, 0, tzinfo=UTC),
        locale="en",
    )
    assert resolved_obj[0]["components"][0]["disabled"] is True
    assert "Objective confirmed via Discord at 18:00 UTC" in resolved_obj[0]["components"][0]["label"]

    # Daily digest: empty case and >25 items case (must stay within Discord 25-field limit)
    empty_digest = build_pulse_daily_digest_embed(pulse, [], locale="en")
    assert len(empty_digest) == 1
    assert "No pending proactive updates" in empty_digest[0]["description"]

    many_items = [
        {"title": f"Update #{i}", "summary": f"Summary text for item {i}", "tainted": (i == 0)}
        for i in range(30)
    ]
    big_digest = build_pulse_daily_digest_embed(pulse, many_items, locale="en")
    assert len(big_digest) == 1
    assert len(big_digest[0]["fields"]) <= EMBED_MAX_FIELDS
    assert "External source" in big_digest[0]["fields"][0]["value"]
    assert "(30 updates)" in big_digest[0]["title"]


@pytest.mark.anyio
async def test_voice_reply_sanitization_injected_tts_and_graceful_fallback() -> None:
    raw = (
        "<speak>Hello!</speak>\n"
        "```python\nprint('ignore code block')\n```\n"
        "Check [this guide](https://example.com/docs) and `inline_code`.\n"
        + ("More spoken context. " * 60)
    )
    cleaned = prepare_tts_text(raw, max_chars=MAX_VOICE_REPLY_CHARS)
    assert "<speak>" not in cleaned
    assert "ignore code block" not in cleaned
    assert "https://example.com" not in cleaned
    assert "this guide" in cleaned
    assert len(cleaned) <= MAX_VOICE_REPLY_CHARS + 1

    seen_calls: list[tuple[str, str, str | None]] = []

    def fake_tts(spoken: str, *, language: str, voice: str | None) -> tuple[bytes, str, int]:
        seen_calls.append((spoken, language, voice))
        return (b"\x00\x01" * 100, "pcm16", 24000)

    attachment = await synthesize_discord_voice_reply(
        None,
        "user-1",
        "Deployment **completed** cleanly!",
        response_language="pt-BR",
        voice_hint="coral",
        tts_fn=fake_tts,
    )
    assert isinstance(attachment, DiscordFileAttachment)
    assert attachment.filename.endswith(".wav")
    assert attachment.content_type == "audio/wav"
    assert attachment.content.startswith(b"RIFF")
    assert seen_calls == [("Deployment completed cleanly!", "pt-BR", "coral")]

    # Failing tts_fn returns None gracefully
    def failing_tts(spoken: str, *, language: str, voice: str | None) -> None:
        raise RuntimeError("TTS offline")

    failed = await synthesize_discord_voice_reply(
        None,
        "user-1",
        "Hi there",
        tts_fn=failing_tts,
    )
    assert failed is None

    # Blank / code-only text returns None without invoking TTS
    empty = await synthesize_discord_voice_reply(
        None,
        "user-1",
        "```js\nconsole.log(1)\n```",
        tts_fn=fake_tts,
    )
    assert empty is None


@pytest.mark.anyio
async def test_register_application_commands_sends_json_list_body() -> None:
    captured: list[tuple[str, str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append((request.method, str(request.url), json.loads(request.content.decode("utf-8"))))
        return httpx.Response(200, json=[{"id": "1", "name": "status"}])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        rest = DiscordRestClient(bot_token="bot-token-test", client=http_client)
        registered = await rest.register_application_commands(
            "1571176678527606784",
            [{"name": "status", "description": "Show status", "type": 1, "options": [], "dm_permission": True}],
        )

    assert registered == [{"id": "1", "name": "status"}]
    assert len(captured) == 1
    method, url, body = captured[0]
    assert method == "PUT"
    assert url.endswith("/applications/1571176678527606784/commands")
    assert isinstance(body, list) and body[0]["name"] == "status"
