"""Native Discord Application Slash Commands (/status, /model, /code, /chat, /pulse) over DiscordRestClient."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
import hashlib
import json
import logging
from typing import Any

from agentos.i18n.messages import translate
from agentos.i18n.store import UserLanguageStore
from agentos.pulse.models import PulseInstance, PulseValidationError
from agentos.pulse.store import PulseStore

from .rest_client import DiscordRestClient

_LOGGER = logging.getLogger("agentos.discord.slash_commands")

SLASH_COMMAND_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "name": "status",
        "name_localizations": {"pt-BR": "status"},
        "description": "Show Orin status, current model, and active watched sessions.",
        "description_localizations": {
            "pt-BR": "Mostra o status do Orin, modelo atual e sessões acompanhadas.",
        },
        "type": 1,
    },
    {
        "name": "model",
        "name_localizations": {"pt-BR": "modelo"},
        "description": "View or set the default model configured for this channel.",
        "description_localizations": {
            "pt-BR": "Consulta ou define o modelo padrão configurado para este canal.",
        },
        "type": 1,
        "options": [
            {
                "name": "model",
                "name_localizations": {"pt-BR": "modelo"},
                "description": "Optional: provider/model_id to set for this conversation.",
                "description_localizations": {
                    "pt-BR": "Opcional: provider/model_id para definir na conversa.",
                },
                "type": 3,
                "required": False,
            }
        ],
    },
    {
        "name": "code",
        "name_localizations": {"pt-BR": "codigo"},
        "description": "Start an Orin Code session with the given prompt.",
        "description_localizations": {
            "pt-BR": "Inicia uma sessão Code do Orin com o prompt informado.",
        },
        "type": 1,
        "options": [
            {
                "name": "prompt",
                "name_localizations": {"pt-BR": "prompt"},
                "description": "Task to execute in Code mode.",
                "description_localizations": {
                    "pt-BR": "Tarefa a executar no modo Code.",
                },
                "type": 3,
                "required": True,
            }
        ],
    },
    {
        "name": "chat",
        "name_localizations": {"pt-BR": "chat"},
        "description": "Start or continue an Orin Chat session.",
        "description_localizations": {
            "pt-BR": "Inicia ou continua uma sessão no Orin Chat.",
        },
        "type": 1,
        "options": [
            {
                "name": "message",
                "name_localizations": {"pt-BR": "mensagem"},
                "description": "Message to send to Orin.",
                "description_localizations": {
                    "pt-BR": "Mensagem para enviar ao Orin.",
                },
                "type": 3,
                "required": True,
            }
        ],
    },
    {
        "name": "pulse",
        "name_localizations": {"pt-BR": "pulse"},
        "description": "Inspect, talk to, or manage your proactive Pulse assistants.",
        "description_localizations": {
            "pt-BR": "Consulta, conversa ou gerencia seus assistentes proativos do Pulse.",
        },
        "type": 1,
        "options": [
            {
                "name": "status",
                "name_localizations": {"pt-BR": "status"},
                "description": "Show status, objectives, and pending initiatives for your Pulses.",
                "description_localizations": {
                    "pt-BR": "Mostra o status, objetivos e iniciativas pendentes dos seus Pulses.",
                },
                "type": 1,
                "options": [
                    {
                        "name": "slug",
                        "name_localizations": {"pt-BR": "slug"},
                        "description": "Optional Pulse slug or name.",
                        "description_localizations": {
                            "pt-BR": "Opcional: slug ou nome do Pulse.",
                        },
                        "type": 3,
                        "required": False,
                    }
                ],
            },
            {
                "name": "ask",
                "name_localizations": {"pt-BR": "perguntar"},
                "description": "Send a message directly to a Pulse assistant.",
                "description_localizations": {
                    "pt-BR": "Envia uma mensagem diretamente para um assistente do Pulse.",
                },
                "type": 1,
                "options": [
                    {
                        "name": "message",
                        "name_localizations": {"pt-BR": "mensagem"},
                        "description": "Message or question for Pulse.",
                        "description_localizations": {
                            "pt-BR": "Mensagem ou pergunta para o Pulse.",
                        },
                        "type": 3,
                        "required": True,
                    },
                    {
                        "name": "pulse",
                        "name_localizations": {"pt-BR": "pulse"},
                        "description": "Optional target Pulse slug or name (defaults to primary).",
                        "description_localizations": {
                            "pt-BR": "Opcional: slug ou nome do Pulse (usa o principal por padrão).",
                        },
                        "type": 3,
                        "required": False,
                    },
                ],
            },
            {
                "name": "goal",
                "name_localizations": {"pt-BR": "objetivo"},
                "description": "Add a new active objective to a Pulse.",
                "description_localizations": {
                    "pt-BR": "Adiciona um novo objetivo ativo ao Pulse.",
                },
                "type": 1,
                "options": [
                    {
                        "name": "objective",
                        "name_localizations": {"pt-BR": "objetivo"},
                        "description": "Objective title or description.",
                        "description_localizations": {
                            "pt-BR": "Título ou descrição do objetivo.",
                        },
                        "type": 3,
                        "required": True,
                    },
                    {
                        "name": "project",
                        "name_localizations": {"pt-BR": "projeto"},
                        "description": "Optional project ID to associate with this objective.",
                        "description_localizations": {
                            "pt-BR": "Opcional: ID do projeto associado a este objetivo.",
                        },
                        "type": 3,
                        "required": False,
                    },
                    {
                        "name": "pulse",
                        "name_localizations": {"pt-BR": "pulse"},
                        "description": "Optional target Pulse slug or name (defaults to primary).",
                        "description_localizations": {
                            "pt-BR": "Opcional: slug ou nome do Pulse (usa o principal por padrão).",
                        },
                        "type": 3,
                        "required": False,
                    },
                ],
            },
            {
                "name": "pause",
                "name_localizations": {"pt-BR": "pausar"},
                "description": "Pause proactive checks for a Pulse.",
                "description_localizations": {
                    "pt-BR": "Pausa verificações proativas de um Pulse.",
                },
                "type": 1,
                "options": [
                    {
                        "name": "duration",
                        "name_localizations": {"pt-BR": "duracao"},
                        "description": "Optional pause duration hint (e.g. 2h, 1d).",
                        "description_localizations": {
                            "pt-BR": "Opcional: duração da pausa (ex.: 2h, 1d).",
                        },
                        "type": 3,
                        "required": False,
                    },
                    {
                        "name": "slug",
                        "name_localizations": {"pt-BR": "slug"},
                        "description": "Optional Pulse slug or name (defaults to primary).",
                        "description_localizations": {
                            "pt-BR": "Opcional: slug ou nome do Pulse (usa o principal por padrão).",
                        },
                        "type": 3,
                        "required": False,
                    },
                ],
            },
            {
                "name": "resume",
                "name_localizations": {"pt-BR": "retomar"},
                "description": "Resume proactive checks for a paused Pulse.",
                "description_localizations": {
                    "pt-BR": "Retoma verificações proativas de um Pulse pausado.",
                },
                "type": 1,
                "options": [
                    {
                        "name": "slug",
                        "name_localizations": {"pt-BR": "slug"},
                        "description": "Optional Pulse slug or name (defaults to primary).",
                        "description_localizations": {
                            "pt-BR": "Opcional: slug ou nome do Pulse (usa o principal por padrão).",
                        },
                        "type": 3,
                        "required": False,
                    }
                ],
            },
        ],
    },
)


def slash_commands_schema_hash(
    commands: Sequence[Mapping[str, Any]] = SLASH_COMMAND_DEFINITIONS,
) -> str:
    """Stable SHA-256 hash of the command definitions for idempotent READY registration."""
    canonical = json.dumps([dict(c) for c in commands], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _extract_option_value(interaction_data: Mapping[str, Any], *names: str) -> str:
    options = interaction_data.get("options")
    if not isinstance(options, Sequence) or isinstance(options, (str, bytes)):
        return ""
    wanted = {n.strip().lower() for n in names if n and n.strip()}
    for opt in options:
        if isinstance(opt, Mapping) and str(opt.get("name") or "").strip().lower() in wanted:
            return str(opt.get("value") or "").strip()
    return ""


def _extract_subcommand(interaction_data: Mapping[str, Any]) -> tuple[str, Mapping[str, Any]]:
    options = interaction_data.get("options")
    if not isinstance(options, Sequence) or isinstance(options, (str, bytes)):
        return "", interaction_data
    for opt in options:
        if isinstance(opt, Mapping) and int(opt.get("type") or 0) == 1:
            sub_name = str(opt.get("name") or "").strip().lower()
            return sub_name, opt
    return "", interaction_data


def _bridge_engine(bridge: Any) -> Any:
    for owner in (
        bridge,
        getattr(bridge, "discord_store", None),
        getattr(bridge, "chat_store", None),
        getattr(bridge, "pulse_store", None),
    ):
        eng = getattr(owner, "_engine", None)
        if eng is not None:
            return eng
    return None


def _resolve_ui_locale(bridge: Any, user_id: str) -> str:
    locale_fn = getattr(bridge, "_ui_locale_for", None)
    if callable(locale_fn):
        try:
            return str(locale_fn(user_id) or "en")
        except Exception:
            pass
    engine = _bridge_engine(bridge)
    if engine is not None:
        try:
            return UserLanguageStore(engine).get(user_id).ui_locale
        except Exception:
            pass
    return "en"


def _resolve_pulse_store(bridge: Any) -> PulseStore | None:
    store = getattr(bridge, "pulse_store", None) or getattr(bridge, "_pulse_store", None)
    if store is not None:
        return store  # type: ignore[return-value]
    engine = _bridge_engine(bridge)
    if engine is not None:
        return PulseStore(engine)
    return None


def _find_pulse_for_query(
    pulse_store: PulseStore,
    user_id: str,
    query: str | None,
) -> PulseInstance | None:
    clean_query = str(query or "").strip()
    if not clean_query:
        return pulse_store.ensure_primary(user_id)
    needle = clean_query.lower()
    pulses = pulse_store.list_pulses(user_id)
    for pulse in pulses:
        if pulse.pulse_id == clean_query or pulse.slug.lower() == needle or pulse.display_name.lower() == needle:
            return pulse
    for pulse in pulses:
        if needle in pulse.slug.lower() or needle in pulse.display_name.lower():
            return pulse
    return None


def _dispatch_conversation_message(
    bridge: Any,
    *,
    user_id: str,
    conversation_id: str | None,
    message: str,
    provider: str,
    model_id: str,
    idempotency_key: str,
) -> Any:
    chat_app = getattr(bridge, "chat_application", None)
    if conversation_id and chat_app is not None and callable(getattr(chat_app, "send", None)):
        try:
            return chat_app.send(
                user_id,
                conversation_id,
                message,
                idempotency_key=idempotency_key,
                provider=provider,
                model_id=model_id,
                code_mode="chat",
            )
        except Exception:
            _LOGGER.debug(
                "chat_application.send failed for conversation %s; falling back to chat_store.create",
                conversation_id,
                exc_info=True,
            )
    kwargs: dict[str, Any] = {
        "user_id": user_id,
        "message": message,
        "provider": provider,
        "model_id": model_id,
        "idempotency_key": idempotency_key,
        "code_mode": "chat",
    }
    if conversation_id:
        kwargs["conversation_id"] = conversation_id
    return bridge.chat_store.create(**kwargs)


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


async def _handle_pulse_command(
    bridge: Any,
    *,
    user_id: str,
    interaction_id: str,
    interaction_token: str,
    interaction_data: Mapping[str, Any],
    app_id: str,
    channel_id: str,
    ui_locale: str,
    rest_client: DiscordRestClient,
) -> dict[str, Any]:
    subcommand, sub_data = _extract_subcommand(interaction_data)
    if not subcommand:
        subcommand = "status"

    pulse_store = _resolve_pulse_store(bridge)
    if pulse_store is None:
        content = translate("discord.could_not_complete", locale=ui_locale)
        await _reply_deferred(
            rest_client=rest_client,
            application_id=app_id,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content=content,
            ephemeral=True,
        )
        return {"status": "unavailable", "command": "pulse", "subcommand": subcommand}

    if subcommand == "status":
        query = _extract_option_value(sub_data, "slug", "pulse")
        if query:
            target = await asyncio.to_thread(_find_pulse_for_query, pulse_store, user_id, query)
            if target is None:
                content = translate("discord.slash.pulse.not_found", locale=ui_locale, query=query)
                await _reply_deferred(
                    rest_client=rest_client,
                    application_id=app_id,
                    interaction_id=interaction_id,
                    interaction_token=interaction_token,
                    content=content,
                    ephemeral=True,
                )
                return {"status": "not_found", "command": "pulse", "subcommand": "status", "query": query}
            targets = [target]
        else:
            targets = await asyncio.to_thread(pulse_store.list_pulses, user_id)
            if not targets:
                targets = [await asyncio.to_thread(pulse_store.ensure_primary, user_id)]

        lines: list[str] = []
        for pulse in targets:
            lines.append(
                translate("discord.slash.pulse.status_header", locale=ui_locale, pulse_name=pulse.display_name)
            )
            lines.append(
                translate(
                    "discord.slash.pulse.status_line",
                    locale=ui_locale,
                    status=pulse.status,
                    autonomy_level=pulse.autonomy_level,
                    objectives_count=pulse.active_objectives_count,
                    pending_count=pulse.pending_initiatives_count,
                )
            )
        await _reply_deferred(
            rest_client=rest_client,
            application_id=app_id,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content="\n".join(lines),
            ephemeral=True,
        )
        return {
            "status": "ok",
            "command": "pulse",
            "subcommand": "status",
            "pulse_ids": [p.pulse_id for p in targets],
        }

    if subcommand in {"ask", "perguntar"}:
        message = _extract_option_value(sub_data, "message", "mensagem")
        query = _extract_option_value(sub_data, "pulse", "slug")
        if not message:
            await _reply_deferred(
                rest_client=rest_client,
                application_id=app_id,
                interaction_id=interaction_id,
                interaction_token=interaction_token,
                content=translate("discord.slash.pulse.ask_required", locale=ui_locale),
                ephemeral=True,
            )
            return {"status": "invalid_input", "command": "pulse", "subcommand": "ask"}

        target = await asyncio.to_thread(_find_pulse_for_query, pulse_store, user_id, query or None)
        if target is None:
            await _reply_deferred(
                rest_client=rest_client,
                application_id=app_id,
                interaction_id=interaction_id,
                interaction_token=interaction_token,
                content=translate("discord.slash.pulse.not_found", locale=ui_locale, query=query),
                ephemeral=True,
            )
            return {"status": "not_found", "command": "pulse", "subcommand": "ask", "query": query}

        provider, model_id = await asyncio.to_thread(bridge._resolve_configured_friend_model, user_id)
        receipt = await asyncio.to_thread(
            _dispatch_conversation_message,
            bridge,
            user_id=user_id,
            conversation_id=target.primary_conversation_id,
            message=message,
            provider=provider,
            model_id=model_id,
            idempotency_key=f"discord:slash:pulse:ask:{interaction_id}",
        )
        if not target.primary_conversation_id and getattr(receipt, "conversation_id", None):
            try:
                await asyncio.to_thread(
                    pulse_store.update_pulse,
                    user_id,
                    target.pulse_id,
                    primary_conversation_id=receipt.conversation_id,
                )
            except Exception:
                _LOGGER.debug("Could not bind primary_conversation_id for pulse %s", target.pulse_id, exc_info=True)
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
                _LOGGER.debug("Could not register watch for /pulse ask %s", interaction_id, exc_info=True)

        content = translate(
            "discord.slash.pulse.ask_queued",
            locale=ui_locale,
            pulse_name=target.display_name,
            conversation_id=receipt.conversation_id,
            turn_id=receipt.turn_id,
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
            "command": "pulse",
            "subcommand": "ask",
            "pulse_id": target.pulse_id,
            "conversation_id": receipt.conversation_id,
            "turn_id": receipt.turn_id,
        }

    if subcommand in {"goal", "objetivo"}:
        objective_title = _extract_option_value(sub_data, "objective", "objetivo", "title")
        project_id = _extract_option_value(sub_data, "project", "projeto")
        query = _extract_option_value(sub_data, "pulse", "slug")
        if not objective_title:
            await _reply_deferred(
                rest_client=rest_client,
                application_id=app_id,
                interaction_id=interaction_id,
                interaction_token=interaction_token,
                content=translate("discord.slash.pulse.goal_required", locale=ui_locale),
                ephemeral=True,
            )
            return {"status": "invalid_input", "command": "pulse", "subcommand": "goal"}

        target = await asyncio.to_thread(_find_pulse_for_query, pulse_store, user_id, query or None)
        if target is None:
            await _reply_deferred(
                rest_client=rest_client,
                application_id=app_id,
                interaction_id=interaction_id,
                interaction_token=interaction_token,
                content=translate("discord.slash.pulse.not_found", locale=ui_locale, query=query),
                ephemeral=True,
            )
            return {"status": "not_found", "command": "pulse", "subcommand": "goal", "query": query}

        try:
            created = await asyncio.to_thread(
                pulse_store.create_objective,
                user_id,
                target.pulse_id,
                title=objective_title,
                project_id=project_id or None,
                source_kind="declared",
                status="active",
            )
        except PulseValidationError as exc:
            await _reply_deferred(
                rest_client=rest_client,
                application_id=app_id,
                interaction_id=interaction_id,
                interaction_token=interaction_token,
                content=str(exc),
                ephemeral=True,
            )
            return {"status": "invalid_input", "command": "pulse", "subcommand": "goal", "error": str(exc)}

        content = translate(
            "discord.slash.pulse.goal_added",
            locale=ui_locale,
            pulse_name=target.display_name,
            title=created.title,
        )
        await _reply_deferred(
            rest_client=rest_client,
            application_id=app_id,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content=content,
            ephemeral=True,
        )
        return {
            "status": "ok",
            "command": "pulse",
            "subcommand": "goal",
            "pulse_id": target.pulse_id,
            "objective_id": created.objective_id,
        }

    if subcommand in {"pause", "pausar"}:
        duration = _extract_option_value(sub_data, "duration", "duracao")
        query = _extract_option_value(sub_data, "slug", "pulse")
        target = await asyncio.to_thread(_find_pulse_for_query, pulse_store, user_id, query or None)
        if target is None:
            await _reply_deferred(
                rest_client=rest_client,
                application_id=app_id,
                interaction_id=interaction_id,
                interaction_token=interaction_token,
                content=translate("discord.slash.pulse.not_found", locale=ui_locale, query=query),
                ephemeral=True,
            )
            return {"status": "not_found", "command": "pulse", "subcommand": "pause", "query": query}

        updated = await asyncio.to_thread(
            pulse_store.update_pulse,
            user_id,
            target.pulse_id,
            status="paused",
        )
        content = translate("discord.slash.pulse.paused", locale=ui_locale, pulse_name=updated.display_name)
        if duration:
            content = f"{content} ({duration})"
        await _reply_deferred(
            rest_client=rest_client,
            application_id=app_id,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content=content,
            ephemeral=True,
        )
        return {
            "status": "ok",
            "command": "pulse",
            "subcommand": "pause",
            "pulse_id": updated.pulse_id,
            "pulse_status": updated.status,
            "duration": duration or None,
        }

    if subcommand in {"resume", "retomar"}:
        query = _extract_option_value(sub_data, "slug", "pulse")
        target = await asyncio.to_thread(_find_pulse_for_query, pulse_store, user_id, query or None)
        if target is None:
            await _reply_deferred(
                rest_client=rest_client,
                application_id=app_id,
                interaction_id=interaction_id,
                interaction_token=interaction_token,
                content=translate("discord.slash.pulse.not_found", locale=ui_locale, query=query),
                ephemeral=True,
            )
            return {"status": "not_found", "command": "pulse", "subcommand": "resume", "query": query}

        updated = await asyncio.to_thread(
            pulse_store.update_pulse,
            user_id,
            target.pulse_id,
            status="active",
        )
        content = translate("discord.slash.pulse.resumed", locale=ui_locale, pulse_name=updated.display_name)
        await _reply_deferred(
            rest_client=rest_client,
            application_id=app_id,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content=content,
            ephemeral=True,
        )
        return {
            "status": "ok",
            "command": "pulse",
            "subcommand": "resume",
            "pulse_id": updated.pulse_id,
            "pulse_status": updated.status,
        }

    await _reply_deferred(
        rest_client=rest_client,
        application_id=app_id,
        interaction_id=interaction_id,
        interaction_token=interaction_token,
        content=translate("discord.slash.unknown_command", locale=ui_locale, command_name=f"pulse {subcommand}"),
        ephemeral=True,
    )
    return {"status": "unknown_command", "command": "pulse", "subcommand": subcommand}


async def handle_slash_command(
    bridge: Any,
    *,
    user_id: str,
    data: Mapping[str, Any],
    config: Any,
    rest_client: DiscordRestClient,
) -> dict[str, Any]:
    """Dispatch Discord APPLICATION_COMMAND (type == 2) interactions for /status, /model, /code, /chat, and /pulse."""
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

    subcommand_name = ""
    if command_name == "pulse":
        subcommand_name, _ = _extract_subcommand(interaction_data)
    ephemeral = command_name in {"status", "model", "modelo"} or (
        command_name == "pulse" and subcommand_name not in {"ask", "perguntar"}
    )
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

    ui_locale = await asyncio.to_thread(_resolve_ui_locale, bridge, user_id)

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

    if command_name in {"model", "modelo"}:
        # Backwards compatibility: extract both `model` (en-US) and `modelo` (legacy/pt-BR)
        requested = _extract_option_value(interaction_data, "model", "modelo")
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

    if command_name in {"code", "codigo"}:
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

    if command_name == "chat":
        message = _extract_option_value(interaction_data, "message", "mensagem")
        if not message:
            await _reply_deferred(
                rest_client=rest_client,
                application_id=app_id,
                interaction_id=interaction_id,
                interaction_token=interaction_token,
                content=translate("discord.slash.chat.message_required", locale=ui_locale),
                ephemeral=True,
            )
            return {"status": "invalid_input", "command": "chat"}

        conv = await asyncio.to_thread(
            bridge._resolve_channel_conversation,
            user_id=user_id,
            channel_id=effective_channel_id or channel_id,
            thread_id=thread_id,
            is_dm=is_dm,
        )
        cid = str(conv.get("conversation_id") or "").strip() or None
        provider, model_id = await asyncio.to_thread(
            bridge._resolve_configured_friend_model,
            user_id,
            preferred_provider=str(conv.get("provider") or ""),
            preferred_model_id=str(conv.get("model_id") or ""),
        )
        receipt = await asyncio.to_thread(
            _dispatch_conversation_message,
            bridge,
            user_id=user_id,
            conversation_id=cid,
            message=message,
            provider=provider,
            model_id=model_id,
            idempotency_key=f"discord:slash:chat:{interaction_id}",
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
                _LOGGER.debug("Could not register watch for /chat interaction %s", interaction_id, exc_info=True)

        pulse_name = "Orin"
        pulse_store = _resolve_pulse_store(bridge)
        if pulse_store is not None:
            try:
                primary = await asyncio.to_thread(pulse_store.get_primary, user_id)
                if primary is not None and primary.display_name:
                    pulse_name = primary.display_name
            except Exception:
                pass

        content = translate(
            "discord.slash.chat.started",
            locale=ui_locale,
            pulse_name=pulse_name,
            conversation_id=receipt.conversation_id,
            turn_id=receipt.turn_id,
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
            "command": "chat",
            "conversation_id": receipt.conversation_id,
            "turn_id": receipt.turn_id,
        }

    if command_name == "pulse":
        return await _handle_pulse_command(
            bridge,
            user_id=user_id,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            interaction_data=interaction_data,
            app_id=app_id,
            channel_id=channel_id,
            ui_locale=ui_locale,
            rest_client=rest_client,
        )

    await _reply_deferred(
        rest_client=rest_client,
        application_id=app_id,
        interaction_id=interaction_id,
        interaction_token=interaction_token,
        content=translate("discord.slash.unknown_command", locale=ui_locale, command_name=command_name),
        ephemeral=True,
    )
    return {"status": "unknown_command", "command": command_name}
