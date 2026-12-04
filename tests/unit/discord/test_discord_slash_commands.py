from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine

from agentos.conversations.chat import ChatApplication, PostgresChatStore
from agentos.discord import DiscordBridgeService, DiscordRuntimeStatus, PostgresDiscordStore
from agentos.discord.slash_commands import SLASH_COMMAND_DEFINITIONS
from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
from agentos.persistence.postgres.execution_adapters import ExecutionApplicationAdapter
from agentos.persistence.postgres.schema import metadata
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.uploads.staging import UploadStaging


class _SlashFakeRest:
    def __init__(self, token: str) -> None:
        self.token = token
        self.acks: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []
        self.registered_commands: list[dict[str, Any]] = []
        self.sent_messages: list[dict[str, Any]] = []

    async def ack_interaction(
        self,
        interaction_id: str,
        interaction_token: str,
        *,
        response_type: int = 5,
        data: dict[str, Any] | None = None,
    ) -> None:
        self.acks.append({
            "interaction_id": interaction_id,
            "interaction_token": interaction_token,
            "response_type": response_type,
            "data": data,
        })

    async def edit_interaction_original(
        self,
        application_id: str,
        interaction_token: str,
        *,
        content: str | None = None,
        embeds: list[dict[str, Any]] | None = None,
        components: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        entry = {
            "application_id": application_id,
            "interaction_token": interaction_token,
            "content": content,
            "embeds": embeds,
            "components": components,
        }
        self.edits.append(entry)
        return entry

    async def register_application_commands(
        self,
        application_id: str,
        commands: list[dict[str, Any]],
        *,
        guild_id: str | None = None,
    ) -> list[dict[str, Any]]:
        self.registered_commands.append({
            "application_id": application_id,
            "guild_id": guild_id,
            "commands": list(commands),
        })
        return list(commands)

    async def send_message(self, channel_id: str, **kwargs: Any) -> dict[str, Any]:
        entry = {"id": "999888777666555444", "channel_id": channel_id, **kwargs}
        self.sent_messages.append(entry)
        return entry

    async def aclose(self) -> None:
        return None


class _FakeGateway:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.on_ready = kwargs.get("on_ready")
        self.on_status = kwargs.get("on_status")
        self.on_message = kwargs.get("on_message")
        self.on_interaction = kwargs.get("on_interaction")
        self.status_snapshot = DiscordRuntimeStatus(status="connected")

    def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None


@pytest.mark.anyio
async def test_slash_commands_dispatch_channel_allowlist_and_idempotent_ready_registration(
    tmp_path: Path,
) -> None:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'slash.db'}")
    metadata.create_all(engine)
    try:
        activity = PostgresAgenticActivityStore(engine, "slash-secret")
        chat_store = PostgresChatStore(engine, activity)
        chat_app = ChatApplication(chat_store, ExecutionApplicationAdapter(engine))
        discord_store = PostgresDiscordStore(engine, ProviderSecretCipher("slash-master-key-322"))
        uploads = UploadStaging(tmp_path / "uploads")
        ws_root = tmp_path / "workspaces"
        ws_root.mkdir(parents=True, exist_ok=True)

        user_id = "user-slash-1"
        allowed_uid = "111111111111111111"
        blocked_uid = "999999999999999999"
        allowed_ch = "222222222222222222"
        blocked_ch = "333333333333333333"
        app_id = "444444444444444444"

        discord_store.save_config(
            user_id,
            enabled=True,
            bot_token="discord-test-token",
            allowed_discord_user_ids=[allowed_uid],
            allowed_channel_ids=[allowed_ch],
        )

        rest_holder: dict[str, _SlashFakeRest] = {}

        def _rest_factory(token: str) -> _SlashFakeRest:
            r = _SlashFakeRest(token)
            rest_holder["active"] = r
            return r

        bridge = DiscordBridgeService(
            discord_store=discord_store,
            chat_application=chat_app,
            uploads=uploads,
            workspace_root=ws_root,
            rest_client_factory=_rest_factory,  # type: ignore[arg-type]
            gateway_client_factory=_FakeGateway,  # type: ignore[arg-type]
        )

        await bridge.reload_user(user_id)
        try:
            rest = rest_holder["active"]

            # 1. READY registers slash commands once; second READY with same schema is idempotent (no duplicate PUT)
            ready_payload = {
                "user": {"id": "555555555555555555", "username": "OrinBot"},
                "application": {"id": app_id},
            }
            await bridge._handle_ready(user_id, ready_payload)
            await bridge._handle_ready(user_id, ready_payload)
            assert len(rest.registered_commands) == 1
            assert rest.registered_commands[0]["application_id"] == app_id
            assert [c["name"] for c in rest.registered_commands[0]["commands"]] == [
                c["name"] for c in SLASH_COMMAND_DEFINITIONS
            ]

            # 2. Unauthorized user is refused
            res_unauth_user = await bridge.handle_interaction_create(
                user_id,
                {
                    "id": "int-unauth-user",
                    "token": "tok-1",
                    "type": 2,
                    "application_id": app_id,
                    "channel_id": allowed_ch,
                    "guild_id": "777777777777777777",
                    "member": {"user": {"id": blocked_uid}},
                    "data": {"name": "status"},
                },
            )
            assert res_unauth_user == {"status": "unauthorized"}

            # 3. Guild channel outside allowed_channel_ids is refused
            res_unauth_ch = await bridge.handle_interaction_create(
                user_id,
                {
                    "id": "int-unauth-ch",
                    "token": "tok-2",
                    "type": 2,
                    "application_id": app_id,
                    "channel_id": blocked_ch,
                    "guild_id": "777777777777777777",
                    "member": {"user": {"id": allowed_uid}},
                    "data": {"name": "status"},
                },
            )
            assert res_unauth_ch == {"status": "unauthorized_channel"}
            assert rest.acks[-1]["data"] == {"content": "Canal não autorizado.", "flags": 64}

            # 4. type == 2 (/status, /model, /code) WITHOUT custom_id dispatches before custom_id check
            res_status = await bridge.handle_interaction_create(
                user_id,
                {
                    "id": "int-status",
                    "token": "tok-status",
                    "type": 2,
                    "application_id": app_id,
                    "channel_id": allowed_ch,
                    "guild_id": "777777777777777777",
                    "member": {"user": {"id": allowed_uid}},
                    "data": {"name": "status"},
                },
            )
            assert res_status is not None
            assert res_status["status"] == "ok"
            assert res_status["command"] == "status"
            assert "Orin Status" in (rest.edits[-1]["content"] or "")

            res_model = await bridge.handle_interaction_create(
                user_id,
                {
                    "id": "int-model",
                    "token": "tok-model",
                    "type": 2,
                    "application_id": app_id,
                    "channel_id": allowed_ch,
                    "guild_id": "777777777777777777",
                    "member": {"user": {"id": allowed_uid}},
                    "data": {
                        "name": "model",
                        "options": [{"name": "modelo", "value": "anthropic/claude-sonnet-4-6"}],
                    },
                },
            )
            assert res_model is not None
            assert res_model["status"] == "ok"
            assert res_model["command"] == "model"
            assert "anthropic/claude-sonnet-4-6" in (rest.edits[-1]["content"] or "")

            res_code = await bridge.handle_interaction_create(
                user_id,
                {
                    "id": "int-code",
                    "token": "tok-code",
                    "type": 2,
                    "application_id": app_id,
                    "channel_id": allowed_ch,
                    "guild_id": "777777777777777777",
                    "member": {"user": {"id": allowed_uid}},
                    "data": {
                        "name": "code",
                        "options": [{"name": "prompt", "value": "Corrigir bug no parser"}],
                    },
                },
            )
            assert res_code is not None
            assert res_code["status"] == "ok"
            assert res_code["command"] == "code"
            assert res_code["conversation_id"]
            assert res_code["turn_id"]
            assert "Code session started" in (rest.edits[-1]["content"] or "")

            # 5. Switching user ui_locale to pt-BR localizes /code response via i18n catalog
            from agentos.i18n.store import UserLanguageStore

            UserLanguageStore(engine).set_ui_locale(user_id, "pt-BR")
            res_code_pt = await bridge.handle_interaction_create(
                user_id,
                {
                    "id": "int-code-pt",
                    "token": "tok-code-pt",
                    "type": 2,
                    "application_id": app_id,
                    "channel_id": allowed_ch,
                    "guild_id": "777777777777777777",
                    "member": {"user": {"id": allowed_uid}},
                    "data": {
                        "name": "code",
                        "options": [{"name": "prompt", "value": "Corrigir parser"}],
                    },
                },
            )
            assert res_code_pt is not None
            assert res_code_pt["status"] == "ok"
            assert "Sessão Code iniciada" in (rest.edits[-1]["content"] or "")
        finally:
            await bridge.stop()
    finally:
        engine.dispose()


@pytest.mark.anyio
async def test_b15_empty_allowed_channels_fails_closed_for_guild_interactions_and_model_persists(
    tmp_path: Path,
) -> None:
    """B-15: empty allowed_channel_ids refuses guild slash commands (fail-closed) and /model persists in DB."""
    from sqlalchemy import select
    from agentos.persistence.postgres.schema import conversations

    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'b15.db'}")
    metadata.create_all(engine)
    try:
        activity = PostgresAgenticActivityStore(engine, "b15-secret")
        chat_store = PostgresChatStore(engine, activity)
        chat_app = ChatApplication(chat_store, ExecutionApplicationAdapter(engine))
        discord_store = PostgresDiscordStore(engine, ProviderSecretCipher("b15-master-key-322"))
        uploads = UploadStaging(tmp_path / "uploads")
        ws_root = tmp_path / "workspaces"
        ws_root.mkdir(parents=True, exist_ok=True)

        user_id = "user-b15"
        allowed_uid = "111111111111111111"
        app_id = "444444444444444444"

        # DM-only bot: allowed_channel_ids=[]
        discord_store.save_config(
            user_id,
            enabled=True,
            bot_token="discord-test-token",
            allowed_discord_user_ids=[allowed_uid],
            allowed_channel_ids=[],
        )

        rest_holder: dict[str, _SlashFakeRest] = {}

        def _rest_factory(token: str) -> _SlashFakeRest:
            r = _SlashFakeRest(token)
            rest_holder["active"] = r
            return r

        bridge = DiscordBridgeService(
            discord_store=discord_store,
            chat_application=chat_app,
            uploads=uploads,
            workspace_root=ws_root,
            rest_client_factory=_rest_factory,  # type: ignore[arg-type]
            gateway_client_factory=_FakeGateway,  # type: ignore[arg-type]
        )
        await bridge.reload_user(user_id)
        try:
            rest = rest_holder["active"]

            # 1. Guild slash command with empty allowed_channel_ids MUST be refused (fail-closed)
            res_guild = await bridge.handle_interaction_create(
                user_id,
                {
                    "id": "int-guild-failclosed",
                    "token": "tok-fc",
                    "type": 2,
                    "application_id": app_id,
                    "channel_id": "999999999999999999",
                    "guild_id": "888888888888888888",
                    "member": {"user": {"id": allowed_uid}},
                    "data": {"name": "code", "options": [{"name": "prompt", "value": "run tests"}]},
                },
            )
            assert res_guild == {"status": "unauthorized_channel"}

            # 2. DM /model actually persists (provider, model_id) on the conversation row in DB
            res_dm_model = await bridge.handle_interaction_create(
                user_id,
                {
                    "id": "int-dm-model",
                    "token": "tok-dm",
                    "type": 2,
                    "application_id": app_id,
                    "channel_id": "777777777777777777",
                    "user": {"id": allowed_uid},
                    "data": {
                        "name": "model",
                        "options": [{"name": "modelo", "value": "anthropic/claude-opus-4-6"}],
                    },
                },
            )
            assert res_dm_model is not None
            assert res_dm_model["status"] == "ok"
            with engine.connect() as conn:
                rows = conn.execute(select(conversations.c.provider, conversations.c.model_id)).all()
            assert any(r.provider == "anthropic" and r.model_id == "claude-opus-4-6" for r in rows)

            # 3. If chat_store cannot set_model, /model reports explicitly unavailable (never silent no-op)
            orig_store = bridge.chat_store
            bridge.chat_store = object()  # type: ignore[assignment]
            try:
                res_unavail = await bridge.handle_interaction_create(
                    user_id,
                    {
                        "id": "int-dm-model-unavail",
                        "token": "tok-dm2",
                        "type": 2,
                        "application_id": app_id,
                        "channel_id": "777777777777777777",
                        "user": {"id": allowed_uid},
                        "data": {
                            "name": "model",
                            "options": [{"name": "modelo", "value": "openai/gpt-5"}],
                        },
                    },
                )
            finally:
                bridge.chat_store = orig_store
            assert res_unavail is not None
            assert res_unavail["status"] == "unavailable"
            assert "not available" in (rest.edits[-1]["content"] or "").lower()
        finally:
            await bridge.stop()
    finally:
        engine.dispose()


def test_slash_command_definitions_have_en_us_and_pt_br_localizations() -> None:
    by_name = {cmd["name"]: cmd for cmd in SLASH_COMMAND_DEFINITIONS}
    assert set(by_name.keys()) == {"status", "model", "code", "chat", "pulse"}

    for cmd_name, cmd in by_name.items():
        assert "pt-BR" in cmd.get("name_localizations", {}), cmd_name
        assert "pt-BR" in cmd.get("description_localizations", {}), cmd_name

    # /model option is canonical `model` with `pt-BR` localization `modelo`
    model_opt = by_name["model"]["options"][0]
    assert model_opt["name"] == "model"
    assert model_opt["name_localizations"]["pt-BR"] == "modelo"

    # /pulse exposes all 5 subcommands with type == 1 and pt-BR localizations
    pulse_subs = {opt["name"]: opt for opt in by_name["pulse"]["options"]}
    assert set(pulse_subs.keys()) == {"status", "ask", "goal", "pause", "resume"}
    for sub_name, sub in pulse_subs.items():
        assert sub["type"] == 1
        assert "pt-BR" in sub.get("name_localizations", {}), sub_name
        assert "pt-BR" in sub.get("description_localizations", {}), sub_name


@pytest.mark.anyio
async def test_slash_commands_pulse_subcommands_chat_and_model_option_compat(
    tmp_path: Path,
) -> None:
    from agentos.i18n.store import UserLanguageStore
    from agentos.pulse.store import PulseStore

    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'slash_pulse.db'}")
    metadata.create_all(engine)
    try:
        activity = PostgresAgenticActivityStore(engine, "slash-pulse-secret")
        chat_store = PostgresChatStore(engine, activity)
        chat_app = ChatApplication(chat_store, ExecutionApplicationAdapter(engine))
        discord_store = PostgresDiscordStore(engine, ProviderSecretCipher("slash-pulse-key"))
        pulse_store = PulseStore(engine)
        uploads = UploadStaging(tmp_path / "uploads")
        ws_root = tmp_path / "workspaces"
        ws_root.mkdir(parents=True, exist_ok=True)

        user_id = "user-slash-pulse"
        allowed_uid = "111111111111111111"
        allowed_ch = "222222222222222222"
        app_id = "444444444444444444"

        primary = pulse_store.ensure_primary(user_id)
        extra = pulse_store.create_extra_pulse(user_id, display_name="Ops Guardian", slug="ops-guardian")

        discord_store.save_config(
            user_id,
            enabled=True,
            bot_token="discord-test-token",
            allowed_discord_user_ids=[allowed_uid],
            allowed_channel_ids=[allowed_ch],
        )

        rest_holder: dict[str, _SlashFakeRest] = {}

        def _rest_factory(token: str) -> _SlashFakeRest:
            r = _SlashFakeRest(token)
            rest_holder["active"] = r
            return r

        bridge = DiscordBridgeService(
            discord_store=discord_store,
            chat_application=chat_app,
            uploads=uploads,
            workspace_root=ws_root,
            rest_client_factory=_rest_factory,  # type: ignore[arg-type]
            gateway_client_factory=_FakeGateway,  # type: ignore[arg-type]
        )
        await bridge.reload_user(user_id)
        try:
            rest = rest_holder["active"]

            def _make_interaction(iid: str, cmd_data: dict[str, Any]) -> dict[str, Any]:
                return {
                    "id": iid,
                    "token": f"tok-{iid}",
                    "type": 2,
                    "application_id": app_id,
                    "channel_id": allowed_ch,
                    "guild_id": "777777777777777777",
                    "member": {"user": {"id": allowed_uid}},
                    "data": cmd_data,
                }

            # 1. /model accepts new English option name `model` (in addition to legacy `modelo`)
            res_model_en = await bridge.handle_interaction_create(
                user_id,
                _make_interaction(
                    "int-model-en",
                    {"name": "model", "options": [{"name": "model", "value": "openai/gpt-5"}]},
                ),
            )
            assert res_model_en is not None and res_model_en["status"] == "ok"
            assert "openai/gpt-5" in (rest.edits[-1]["content"] or "")

            # 2. /chat routes message into channel conversation
            res_chat = await bridge.handle_interaction_create(
                user_id,
                _make_interaction(
                    "int-chat",
                    {"name": "chat", "options": [{"name": "message", "value": "Summarize today's tasks"}]},
                ),
            )
            assert res_chat is not None and res_chat["status"] == "ok"
            assert res_chat["command"] == "chat"
            assert res_chat["conversation_id"] and res_chat["turn_id"]
            assert "Message delivered to" in (rest.edits[-1]["content"] or "")

            # 3. /pulse status lists user's pulses
            res_p_status = await bridge.handle_interaction_create(
                user_id,
                _make_interaction(
                    "int-p-status",
                    {"name": "pulse", "options": [{"name": "status", "type": 1, "options": []}]},
                ),
            )
            assert res_p_status is not None and res_p_status["status"] == "ok"
            assert primary.pulse_id in res_p_status["pulse_ids"]
            assert extra.pulse_id in res_p_status["pulse_ids"]
            assert "Ops Guardian" in (rest.edits[-1]["content"] or "")

            # 4. /pulse goal adds an active declared objective
            res_p_goal = await bridge.handle_interaction_create(
                user_id,
                _make_interaction(
                    "int-p-goal",
                    {
                        "name": "pulse",
                        "options": [
                            {
                                "name": "goal",
                                "type": 1,
                                "options": [
                                    {"name": "objective", "value": "Ship Wave 5 cleanly"},
                                    {"name": "pulse", "value": "ops-guardian"},
                                ],
                            }
                        ],
                    },
                ),
            )
            assert res_p_goal is not None and res_p_goal["status"] == "ok"
            assert res_p_goal["pulse_id"] == extra.pulse_id
            objectives = pulse_store.list_objectives(user_id, pulse_id=extra.pulse_id)
            assert any(o.title == "Ship Wave 5 cleanly" and o.status == "active" for o in objectives)

            # 5. /pulse ask queues message on the target Pulse's conversation
            res_p_ask = await bridge.handle_interaction_create(
                user_id,
                _make_interaction(
                    "int-p-ask",
                    {
                        "name": "pulse",
                        "options": [
                            {
                                "name": "ask",
                                "type": 1,
                                "options": [
                                    {"name": "message", "value": "Any alerts overnight?"},
                                    {"name": "pulse", "value": "ops-guardian"},
                                ],
                            }
                        ],
                    },
                ),
            )
            assert res_p_ask is not None and res_p_ask["status"] == "ok"
            assert res_p_ask["pulse_id"] == extra.pulse_id
            assert res_p_ask["conversation_id"]
            reloaded_extra = pulse_store.get_pulse(user_id, extra.pulse_id)
            assert reloaded_extra.primary_conversation_id == res_p_ask["conversation_id"]

            # 6. /pulse pause and /pulse resume localized in pt-BR
            UserLanguageStore(engine).set_ui_locale(user_id, "pt-BR")
            res_p_pause = await bridge.handle_interaction_create(
                user_id,
                _make_interaction(
                    "int-p-pause",
                    {
                        "name": "pulse",
                        "options": [
                            {
                                "name": "pause",
                                "type": 1,
                                "options": [
                                    {"name": "duration", "value": "2h"},
                                    {"name": "slug", "value": "ops-guardian"},
                                ],
                            }
                        ],
                    },
                ),
            )
            assert res_p_pause is not None and res_p_pause["status"] == "ok"
            assert pulse_store.get_pulse(user_id, extra.pulse_id).status == "paused"
            assert "pausado" in (rest.edits[-1]["content"] or "").lower()

            res_p_resume = await bridge.handle_interaction_create(
                user_id,
                _make_interaction(
                    "int-p-resume",
                    {
                        "name": "pulse",
                        "options": [
                            {
                                "name": "resume",
                                "type": 1,
                                "options": [{"name": "slug", "value": "ops-guardian"}],
                            }
                        ],
                    },
                ),
            )
            assert res_p_resume is not None and res_p_resume["status"] == "ok"
            assert pulse_store.get_pulse(user_id, extra.pulse_id).status == "active"
            assert "ativo" in (rest.edits[-1]["content"] or "").lower()
        finally:
            await bridge.stop()
    finally:
        engine.dispose()
