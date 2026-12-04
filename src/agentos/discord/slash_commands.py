"""Native Discord Application Slash Commands (/status, /model, /code) over DiscordRestClient (Etapa 3.22 / R-71)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from agentos.i18n.messages import translate

from .rest_client import DiscordRestClient

_LOGGER = logging.getLogger("agentos.discord.slash_commands")

SLASH_COMMAND_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "name": "status",
        "description": "Mostra o status do Orin, modelo atual e sessões acompanhadas.",
        "type": 1,
    },
    {
        "name": "model",
        "description": "Consulta ou informa o modelo padrão configurado para este canal.",
        "type": 1,
        "options": [
            {
                "name": "modelo",
                "description": "Opcional: provider/model_id para definir na conversa.",
                "type": 3,
                "required": False,
            }
        ],
    },
    {
        "name": "code",
        "description": "Inicia uma sessão Code do Orin com o prompt informado.",
        "type": 1,
        "options": [
            {
                "name": "prompt",
                "description": "Tarefa a executar no modo Code.",
                "type": 3,
                "required": True,
            }
        ],
    },
)


def slash_commands_schema_hash(
    commands: Sequence[Mapping[str, Any]] = SLASH_COMMAND_DEFINITIONS,
) -> str:
    """Stable SHA-256 hash of the command definitions for idempotent READY registration."""
    canonical = json.dumps([dict(c) for c in commands], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _extract_option_value(interaction_data: Mapping[str, Any], name: str) -> str:
    options = interaction_data.get("options")
    if not isinstance(options, Sequence) or isinstance(options, (str, bytes)):
        return ""
    for opt in options:
        if isinstance(opt, Mapping) and str(opt.get("name") or "").strip().lower() == name.lower():
            return str(opt.get("value") or "").strip()
    return ""


async def _reply_deferred(
    *,
    rest_client: DiscordRestClient,
    application_id: str,
    interaction_id: str,
    interaction_token: str,
    content: str,
    ephemeral: bool = False,
) -> None:
    if application_id and hasattr(rest_client, "edit_interaction_original"):
        await rest_client.edit_interaction_original(
            application_id,
            interaction_token,
            content=content[:2000],
        )
        return
    # Fallback when bot_application_id was not populated in a minimal mock
    payload: dict[str, Any] = {"content": content[:2000]}
    if ephemeral:
        payload["flags"] = 64
    await rest_client.ack_interaction(
        interaction_id,
        interaction_token,
        response_type=4,
        data=payload,
    )


async def handle_slash_command(
    bridge: Any,
    *,
    user_id: str,
    data: Mapping[str, Any],
    config: Any,
    rest_client: DiscordRestClient,
) -> dict[str, Any]:
    """Dispatch Discord APPLICATION_COMMAND (type == 2) interactions for /status, /model, and /code."""
    interaction_id = str(data.get("id") or "").strip()
    interaction_token = str(data.get("token") or "").strip()
    interaction_data = data.get("data") if isinstance(data.get("data"), Mapping) else {}
    command_name = str(interaction_data.get("name") or "").strip().lower()
    channel_id = str(data.get("channel_id") or "").strip()
    guild_id = data.get("guild_id")
    is_dm = guild_id is None or str(guild_id).strip() == ""
    channel_obj = data.get("channel") if isinstance(data.get("channel"), Mapping) else {}
    parent_id = str(channel_obj.get("parent_id") or "").strip()
    thread_id = channel_id if parent_id else ""
    effective_channel_id = parent_id or channel_id

    app_id = str(
        data.get("application_id")
        or getattr(config, "bot_application_id", "")
        or ""
    ).strip()

    ephemeral = command_name in {"status", "model"}
    ack_data: dict[str, Any] | None = {"flags": 64} if ephemeral else None
    if app_id and hasattr(rest_client, "edit_interaction_original"):
        try:
            await rest_client.ack_interaction(
                interaction_id,
                interaction_token,
                response_type=5,
                data=ack_data,
            )
        except Exception:
            _LOGGER.warning("Could not send deferred ACK for /%s", command_name, exc_info=True)

    locale_fn = getattr(bridge, "_ui_locale_for", None)
    ui_locale = await asyncio.to_thread(locale_fn, user_id) if callable(locale_fn) else "en"

    if command_name == "status":
        provider, model_id = await asyncio.to_thread(bridge._resolve_configured_friend_model, user_id)
        watches = await asyncio.to_thread(bridge.discord_store.list_open_watches, user_id=user_id)
        route = (
            await asyncio.to_thread(
                bridge.discord_store.get_channel_route,
                user_id,
                effective_channel_id,
                thread_id=thread_id,
            )
            if not is_dm and effective_channel_id
            else None
        )
        lines = [
            translate("discord.slash.status_header", locale=ui_locale),
            translate("discord.slash.status_default_model", locale=ui_locale, provider=provider, model_id=model_id),
            translate("discord.slash.status_active_watches", locale=ui_locale, count=len(watches)),
        ]
        if route is not None:
            lines.append(
                translate("discord.slash.status_linked_conversation", locale=ui_locale, conversation_id=route.conversation_id)
            )
        else:
            lines.append(translate("discord.slash.status_friend_routing", locale=ui_locale))
        content = "\n".join(lines)
        await _reply_deferred(
            rest_client=rest_client,
            application_id=app_id,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content=content,
            ephemeral=True,
        )
        return {"status": "ok", "command": "status", "active_watches": len(watches)}

    if command_name == "model":
        requested = _extract_option_value(interaction_data, "modelo")
        cur_provider, cur_model = await asyncio.to_thread(bridge._resolve_configured_friend_model, user_id)
        if not requested:
            content = translate(
                "discord.slash.model_current",
                locale=ui_locale,
                provider=cur_provider,
                model_id=cur_model,
            )
        else:
            if "/" in requested:
                new_provider, new_model = requested.split("/", 1)
                new_provider = new_provider.strip() or cur_provider
                new_model = new_model.strip() or cur_model
            else:
                new_provider, new_model = cur_provider, requested
            conv = await asyncio.to_thread(
                bridge._resolve_channel_conversation,
                user_id=user_id,
                channel_id=effective_channel_id or channel_id,
                thread_id=thread_id,
                is_dm=is_dm,
            )
            cid = str(conv.get("conversation_id") or "").strip()
            set_model_fn = getattr(bridge.chat_store, "set_model", None)
            if not cid or not callable(set_model_fn):
                content = translate("discord.slash.model_unavailable", locale=ui_locale)
                await _reply_deferred(
                    rest_client=rest_client,
                    application_id=app_id,
                    interaction_id=interaction_id,
                    interaction_token=interaction_token,
                    content=content,
                    ephemeral=True,
                )
                return {"status": "unavailable", "command": "model", "requested": f"{new_provider}/{new_model}"}
            try:
                await asyncio.to_thread(set_model_fn, cid, user_id, new_provider, new_model)
            except Exception:
                _LOGGER.debug("chat_store.set_model failed for %s", cid, exc_info=True)
                content = translate(
                    "discord.slash.model_change_failed",
                    locale=ui_locale,
                    provider=new_provider,
                    model_id=new_model,
                )
                await _reply_deferred(
                    rest_client=rest_client,
                    application_id=app_id,
                    interaction_id=interaction_id,
                    interaction_token=interaction_token,
                    content=content,
                    ephemeral=True,
                )
                return {"status": "unavailable", "command": "model", "requested": f"{new_provider}/{new_model}"}
            content = translate(
                "discord.slash.model_selected",
                locale=ui_locale,
                provider=new_provider,
                model_id=new_model,
            )
        await _reply_deferred(
            rest_client=rest_client,
            application_id=app_id,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content=content,
            ephemeral=True,
        )
        return {"status": "ok", "command": "model", "requested": requested or f"{cur_provider}/{cur_model}"}

    if command_name == "code":
        prompt = _extract_option_value(interaction_data, "prompt")
        if not prompt:
            await _reply_deferred(
                rest_client=rest_client,
                application_id=app_id,
                interaction_id=interaction_id,
                interaction_token=interaction_token,
                content=translate("discord.slash.code_prompt_required", locale=ui_locale),
                ephemeral=True,
            )
            return {"status": "invalid_input", "command": "code"}

        provider, model_id = await asyncio.to_thread(bridge._resolve_configured_friend_model, user_id)
        receipt = await asyncio.to_thread(
            bridge.chat_store.create,
            user_id=user_id,
            message=prompt,
            provider=provider,
            model_id=model_id,
            idempotency_key=f"discord:slash:code:{interaction_id}",
            code_mode="code",
            permission_mode="ask_permissions",
        )
        if channel_id:
            try:
                await asyncio.to_thread(
                    bridge.discord_store.upsert_watch,
                    user_id,
                    receipt.conversation_id,
                    receipt.turn_id,
                    origin="discord_slash",
                    discord_channel_id=channel_id,
                )
            except Exception:
                _LOGGER.debug("Could not register watch for /code interaction %s", interaction_id, exc_info=True)
        content = translate(
            "discord.slash.code_started",
            locale=ui_locale,
            conversation_id=receipt.conversation_id,
            turn_id=receipt.turn_id,
            provider=provider,
            model_id=model_id,
        )
        await _reply_deferred(
            rest_client=rest_client,
            application_id=app_id,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content=content,
            ephemeral=False,
        )
        return {
            "status": "ok",
            "command": "code",
            "conversation_id": receipt.conversation_id,
            "turn_id": receipt.turn_id,
        }

    await _reply_deferred(
        rest_client=rest_client,
        application_id=app_id,
        interaction_id=interaction_id,
        interaction_token=interaction_token,
        content=translate("discord.slash.unknown_command", locale=ui_locale, command_name=command_name),
        ephemeral=True,
    )
    return {"status": "unknown_command", "command": command_name}
