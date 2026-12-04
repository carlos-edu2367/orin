"""REST routes for Discord 2.0 integration, guild/channel discovery, and Multi-Pulse routing."""
from __future__ import annotations

from collections.abc import Mapping
import inspect
import threading
import time
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agentos.api.friend_routes import engine_from_services
from agentos.discord.bridge_service import DiscordBridgeService
from agentos.discord.gateway_client import DiscordRuntimeStatus
from agentos.discord.rest_client import (
    DiscordApiError,
    DiscordRestClient,
    build_bot_invite_url,
    inspect_message_content_intent,
)
from agentos.discord.store import (
    ALLOWED_PULSE_ROUTE_DELIVERY_MODES,
    DiscordBotConfig,
    PostgresDiscordStore,
    normalize_optional_snowflake_id,
    normalize_snowflake_ids,
)
from agentos.i18n.messages import translate
from agentos.i18n.store import UserLanguageStore
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.pulse.models import PulseNotFoundError
from agentos.pulse.store import PulseStore

DISCORD_TEST_CONFIRMATION_MESSAGE = translate("discord.test_confirmation", locale="en")

DISCORD_DISCOVERABLE_CHANNEL_TYPES: frozenset[int] = frozenset({0, 5, 11, 12, 15})
INTENT_CACHE_TTL_SECONDS = 300.0

_INTENT_CACHE_LOCK = threading.Lock()
# Keyed by (user_id, bot_application_id) -> (expires_monotonic, intent_status)
_INTENT_CACHE: dict[tuple[str, str], tuple[float, str]] = {}


def clear_message_content_intent_cache(user_id: str | None = None) -> None:
    """Clear cached Discord Message Content Intent statuses (all or for a single user)."""
    with _INTENT_CACHE_LOCK:
        if user_id is None:
            _INTENT_CACHE.clear()
            return
        stale = [key for key in _INTENT_CACHE if key[0] == user_id]
        for key in stale:
            _INTENT_CACHE.pop(key, None)


def _get_cached_message_content_intent(user_id: str, bot_application_id: str | None) -> str:
    clean_uid = str(user_id or "").strip()
    clean_app_id = str(bot_application_id or "").strip()
    if not clean_uid or not clean_app_id:
        return "unknown"
    now = time.monotonic()
    with _INTENT_CACHE_LOCK:
        entry = _INTENT_CACHE.get((clean_uid, clean_app_id))
        if entry is None:
            return "unknown"
        expires_at, status = entry
        if now >= expires_at:
            _INTENT_CACHE.pop((clean_uid, clean_app_id), None)
            return "unknown"
        return status


def _set_cached_message_content_intent(
    user_id: str,
    bot_application_id: str | None,
    status: str,
    *,
    ttl_seconds: float = INTENT_CACHE_TTL_SECONDS,
) -> None:
    clean_uid = str(user_id or "").strip()
    clean_app_id = str(bot_application_id or "").strip()
    if not clean_uid or not clean_app_id:
        return
    normalized = str(status or "unknown").strip().lower()
    if normalized not in {"enabled", "limited", "disabled", "unknown"}:
        normalized = "unknown"
    expires_at = time.monotonic() + max(60.0, float(ttl_seconds))
    with _INTENT_CACHE_LOCK:
        _INTENT_CACHE[(clean_uid, clean_app_id)] = (expires_at, normalized)


class UpdateDiscordConfigRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    bot_token: str | None = Field(default=None, max_length=512)
    allowed_discord_user_ids: list[Any] | str = Field(default_factory=list)
    allowed_channel_ids: list[Any] | str = Field(default_factory=list)
    default_notify_channel_id: str | None = Field(default=None, max_length=64)


class TestDiscordConfigRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bot_token: str | None = Field(default=None, max_length=512)
    discord_user_id: str | None = Field(default=None, max_length=64)
    send_dm: bool = True


class UpsertDiscordPulseRouteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    delivery_mode: str = Field(default="dm", max_length=16)
    guild_id: str | None = Field(default=None, max_length=64)
    channel_id: str | None = Field(default=None, max_length=64)
    thread_id: str | None = Field(default=None, max_length=64)
    dedicated_bot_token: str | None = Field(default=None, max_length=512)
    clear_dedicated_bot_token: bool = False
    voice_reply_enabled: bool | None = None
    enabled: bool | None = None


def _is_available_service(service: Any) -> bool:
    if service is None:
        return False
    return not service.__class__.__name__.startswith("_Unavailable")


def _discord_store_for(services: Any) -> PostgresDiscordStore:
    store = getattr(services, "discord_store", None)
    if _is_available_service(store):
        return store  # type: ignore[return-value]
    engine = engine_from_services(services)
    if engine is None:
        raise RuntimeError("discord_store service is unavailable")
    cipher = ProviderSecretCipher.from_environment(required=True)
    created = PostgresDiscordStore(engine, cipher)
    services.discord_store = created
    return created


def _pulse_store_for(services: Any, discord_store: PostgresDiscordStore | None = None) -> PulseStore:
    store = getattr(services, "pulse_store", None)
    if _is_available_service(store):
        return store  # type: ignore[return-value]
    engine = engine_from_services(services)
    if engine is None and discord_store is not None:
        engine = getattr(discord_store, "_engine", None)
    if engine is None:
        raise RuntimeError("pulse_store service is unavailable")
    return PulseStore(engine)


def _ui_locale_for_user(services: Any, user_id: str, discord_store: PostgresDiscordStore | None = None) -> str:
    engine = engine_from_services(services)
    if engine is None and discord_store is not None:
        engine = getattr(discord_store, "_engine", None)
    if engine is None:
        return "en"
    try:
        return UserLanguageStore(engine).get(user_id).ui_locale
    except Exception:
        return "en"


def _discord_bridge_for(services: Any) -> DiscordBridgeService | None:
    bridge = getattr(services, "discord_bridge", None)
    if _is_available_service(bridge):
        return bridge  # type: ignore[return-value]
    try:
        store = _discord_store_for(services)
    except Exception:
        return None
    conv_app = getattr(services, "conversation_application", None)
    if not _is_available_service(conv_app):
        return None
    created = DiscordBridgeService(
        discord_store=store,
        chat_application=conv_app,
        uploads=getattr(services, "uploads", None),
        local_workspaces=getattr(services, "local_workspaces", None),
        project_store=getattr(services, "projects", None),
        provider_catalog=getattr(services, "provider_model_catalog", None),
    )
    services.discord_bridge = created
    return created


def _discord_error_response(
    status_code: int,
    code: str,
    message: str,
    *,
    category: str = "VALIDATION",
    retryable: bool = False,
) -> JSONResponse:
    correlation_id = f"corr_{uuid4().hex}"
    return JSONResponse(
        {
            "detail": message,
            "message": message,
            "error": {
                "code": code,
                "category": category,
                "message_key": code,
                "message": message,
                "correlation_id": correlation_id,
                "retryable": retryable,
                "retry_after": None,
                "details": {
                    "message": message,
                    "problems": [message],
                },
            },
        },
        status_code=status_code,
    )


def _format_bot_username(bot_info: Mapping[str, Any]) -> str | None:
    username = str(bot_info.get("username") or "").strip()
    if not username:
        return None
    discriminator = str(bot_info.get("discriminator") or "").strip()
    if discriminator and discriminator != "0":
        return f"{username}#{discriminator}"
    return username


def _build_discord_state_payload(
    config: DiscordBotConfig | None,
    runtime_status: DiscordRuntimeStatus,
    *,
    user_id: str | None = None,
) -> dict[str, Any]:
    bot_application_id = (
        config.bot_application_id
        if config and config.bot_application_id
        else runtime_status.bot_application_id
    )
    bot_user_id = (
        config.bot_user_id
        if config and config.bot_user_id
        else runtime_status.bot_user_id
    )
    bot_username = (
        config.bot_username
        if config and config.bot_username
        else runtime_status.bot_username
    )
    effective_uid = user_id or (config.user_id if config else "")
    invite_url = build_bot_invite_url(bot_application_id)
    message_content_intent = _get_cached_message_content_intent(effective_uid, bot_application_id)
    return {
        "enabled": bool(config.enabled) if config else False,
        "has_bot_token": bool(config.has_bot_token) if config else False,
        "masked_token_hint": config.masked_token_hint if config else None,
        "allowed_discord_user_ids": list(config.allowed_discord_user_ids) if config else [],
        "allowed_channel_ids": list(config.allowed_channel_ids) if config else [],
        "default_notify_channel_id": config.default_notify_channel_id if config else None,
        "bot_application_id": bot_application_id,
        "bot_user_id": bot_user_id,
        "bot_username": bot_username,
        "invite_url": invite_url,
        "message_content_intent": message_content_intent,
        "runtime": {
            "status": runtime_status.status,
            "last_connected_at": (
                runtime_status.last_connected_at.isoformat()
                if runtime_status.last_connected_at is not None
                else None
            ),
            "last_error": runtime_status.last_error,
            "bot_user_id": runtime_status.bot_user_id or bot_user_id,
            "bot_username": runtime_status.bot_username or bot_username,
            "latency_ms": runtime_status.latency_ms,
        },
    }


def _runtime_status_for(
    bridge: DiscordBridgeService | None,
    config: DiscordBotConfig | None,
    user_id: str,
) -> DiscordRuntimeStatus:
    if bridge is not None:
        try:
            return bridge.get_user_status(user_id)
        except Exception:
            pass
    return DiscordRuntimeStatus(
        status="disconnected",
        bot_user_id=config.bot_user_id if config else None,
        bot_username=config.bot_username if config else None,
        bot_application_id=config.bot_application_id if config else None,
    )


def _create_rest_client(bridge: DiscordBridgeService | None, token: str) -> Any:
    if bridge is not None:
        factory = getattr(bridge, "_rest_client_factory", None)
        if callable(factory) and DiscordRestClient is _ORIGINAL_DISCORD_REST_CLIENT:
            return factory(token)
    return DiscordRestClient(token)


async def _close_rest_client(client: Any) -> None:
    aclose = getattr(client, "aclose", None)
    if callable(aclose):
        try:
            res = aclose()
            if inspect.isawaitable(res):
                await res
        except Exception:
            pass


async def _maybe_await_bridge_hook(bridge: Any, method_name: str, *args: Any) -> None:
    if bridge is None:
        return
    hook = getattr(bridge, method_name, None)
    if not callable(hook):
        return
    res = hook(*args)
    if inspect.isawaitable(res):
        await res


async def _fetch_application_intent(
    rest_client: Any,
    *,
    user_id: str,
    fallback_app_id: str | None = None,
) -> tuple[str | None, str]:
    """Safely inspect `/applications/@me` when supported and refresh the TTL intent cache."""
    get_app = getattr(rest_client, "get_current_application", None)
    if not callable(get_app):
        cached = _get_cached_message_content_intent(user_id, fallback_app_id)
        return fallback_app_id, cached
    try:
        app_info = await get_app()
    except Exception:
        cached = _get_cached_message_content_intent(user_id, fallback_app_id)
        return fallback_app_id, cached
    if not isinstance(app_info, Mapping):
        cached = _get_cached_message_content_intent(user_id, fallback_app_id)
        return fallback_app_id, cached
    app_id = str(app_info.get("id") or fallback_app_id or "").strip() or None
    intent_status = inspect_message_content_intent(app_info)
    if app_id:
        _set_cached_message_content_intent(user_id, app_id, intent_status)
    return app_id, intent_status


def _normalize_guild_item(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(raw.get("id") or "").strip(),
        "name": str(raw.get("name") or "").strip(),
        "icon": raw.get("icon"),
        "owner": bool(raw.get("owner", False)),
    }


def _normalize_channel_item(raw: Mapping[str, Any]) -> dict[str, Any]:
    raw_type = raw.get("type")
    ch_type = int(raw_type) if isinstance(raw_type, int) and not isinstance(raw_type, bool) else -1
    raw_pos = raw.get("position")
    position = int(raw_pos) if isinstance(raw_pos, int) and not isinstance(raw_pos, bool) else 0
    return {
        "id": str(raw.get("id") or "").strip(),
        "name": str(raw.get("name") or "").strip(),
        "type": ch_type,
        "parent_id": str(raw["parent_id"]).strip() if raw.get("parent_id") else None,
        "position": position,
    }


def _normalize_member_item(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    user_obj = raw.get("user") if isinstance(raw.get("user"), Mapping) else raw
    uid = str(user_obj.get("id") or "").strip()
    if not uid or bool(user_obj.get("bot")):
        return None
    username = str(user_obj.get("username") or "").strip()
    global_name = str(user_obj.get("global_name") or "").strip() or None
    nick = str(raw.get("nick") or "").strip() or None
    display_name = nick or global_name or username or uid
    return {
        "id": uid,
        "username": username,
        "global_name": global_name,
        "nick": nick,
        "display_name": display_name,
        "avatar": user_obj.get("avatar"),
    }


_ORIGINAL_DISCORD_REST_CLIENT = DiscordRestClient


def register_discord_routes(app: FastAPI, services: Any, principal_for: Any) -> None:
    def _auth_and_services(
        request: Request,
        *,
        mutable: bool,
        action: str,
        purpose: str,
    ) -> tuple[Any, PostgresDiscordStore, DiscordBridgeService | None]:
        principal = principal_for(request, mutable=mutable)
        services.security.authorize(
            principal,
            action=action,
            resource_id=principal.user_id,
            purpose=purpose,
        )
        store = _discord_store_for(services)
        bridge = _discord_bridge_for(services)
        return principal, store, bridge

    def _resolve_discovery_token(
        user_id: str,
        store: PostgresDiscordStore,
        pulse_id: str | None,
    ) -> tuple[str | None, str | None, str | None, JSONResponse | None]:
        """Return ``(token, bot_application_id, bot_username, error_response)``."""
        clean_pulse_id = str(pulse_id or "").strip() or None
        if clean_pulse_id:
            pulse_store = _pulse_store_for(services, store)
            try:
                pulse_store.get_pulse(user_id, clean_pulse_id)
            except PulseNotFoundError:
                return (
                    None,
                    None,
                    None,
                    _discord_error_response(
                        404,
                        "pulse_not_found",
                        "Pulse not found.",
                        category="NOT_FOUND",
                    ),
                )
            dedicated_token = store.get_decrypted_dedicated_bot_token(user_id, clean_pulse_id)
            if dedicated_token:
                route = store.get_pulse_route(user_id, clean_pulse_id)
                return (
                    dedicated_token,
                    route.dedicated_bot_application_id if route else None,
                    route.dedicated_bot_username if route else None,
                    None,
                )

        global_token = store.get_decrypted_bot_token(user_id)
        if not global_token:
            return (
                None,
                None,
                None,
                _discord_error_response(
                    400,
                    "bot_token_missing",
                    "No Discord bot token configured.",
                ),
            )
        cfg = store.get_config(user_id)
        return (
            global_token,
            cfg.bot_application_id if cfg else None,
            cfg.bot_username if cfg else None,
            None,
        )

    @app.get("/v1/integrations/discord")
    async def get_discord_integration(request: Request) -> JSONResponse:
        def _get_state() -> dict[str, Any]:
            principal, store, bridge = _auth_and_services(
                request,
                mutable=False,
                action="discord.read",
                purpose="discord.config.read",
            )
            config = store.get_config(principal.user_id)
            runtime_status = _runtime_status_for(bridge, config, principal.user_id)
            return _build_discord_state_payload(config, runtime_status, user_id=principal.user_id)

        return JSONResponse(await run_in_threadpool(_get_state), status_code=200)

    @app.put("/v1/integrations/discord")
    async def update_discord_integration(
        payload: UpdateDiscordConfigRequest,
        request: Request,
    ) -> JSONResponse:
        principal, store, bridge = await run_in_threadpool(
            lambda: _auth_and_services(
                request,
                mutable=True,
                action="discord.write",
                purpose="discord.config.write",
            )
        )

        try:
            normalized_user_ids = normalize_snowflake_ids(
                payload.allowed_discord_user_ids,
                field_name="allowed_discord_user_ids",
            )
        except ValueError as exc:
            return _discord_error_response(
                400,
                "invalid_discord_user_id",
                f"ID de usuário do Discord inválido na allowlist: informe apenas números de 17 a 20 dígitos (Snowflake). ({exc})",
            )

        try:
            normalized_channel_ids = normalize_snowflake_ids(
                payload.allowed_channel_ids,
                field_name="allowed_channel_ids",
            )
        except ValueError as exc:
            return _discord_error_response(
                400,
                "invalid_discord_channel_id",
                f"ID de canal do Discord inválido: informe apenas números de 17 a 20 dígitos (Snowflake). ({exc})",
            )

        clean_token: str | None = None
        if payload.bot_token is not None and payload.bot_token.strip():
            clean_token = payload.bot_token.strip()
            if len(clean_token) < 8:
                return _discord_error_response(
                    400,
                    "invalid_bot_token",
                    "O Bot Token informado é inválido ou curto demais.",
                )

        existing = await run_in_threadpool(store.get_config, principal.user_id)
        has_token_after_save = bool(clean_token) or bool(existing and existing.has_bot_token)

        if payload.enabled:
            if not has_token_after_save:
                return _discord_error_response(
                    400,
                    "bot_token_required",
                    "Para ativar o bot do Discord, informe um Bot Token válido (modo fail-closed).",
                )
            if not normalized_user_ids:
                return _discord_error_response(
                    400,
                    "allowlist_required",
                    "Para ativar o bot do Discord, informe ao menos um Discord User ID autorizado na allowlist (modo fail-closed).",
                )

        save_kwargs: dict[str, Any] = {
            "enabled": payload.enabled,
            "bot_token": clean_token,
            "allowed_discord_user_ids": normalized_user_ids,
            "allowed_channel_ids": normalized_channel_ids,
        }

        # Guard against duplicate Discord Gateway sessions when saving a global bot token
        # that collides with an existing dedicated Pulse route bot.
        existing_routes = await run_in_threadpool(store.list_pulse_routes, principal.user_id)
        if clean_token is not None and existing_routes:
            def _check_matching_dedicated_token() -> bool:
                for route in existing_routes:
                    if not route.has_dedicated_bot_token:
                        continue
                    ded_tok = store.get_decrypted_dedicated_bot_token(principal.user_id, route.pulse_id)
                    if ded_tok and ded_tok == clean_token:
                        return True
                return False

            if await run_in_threadpool(_check_matching_dedicated_token):
                return _discord_error_response(
                    409,
                    "duplicate_discord_bot",
                    "This Discord bot is already assigned to a dedicated Pulse route.",
                    category="CONFLICT",
                )

            if any(r.dedicated_bot_user_id for r in existing_routes):
                rest_client = _create_rest_client(bridge, clean_token)
                bot_info: Mapping[str, Any] | None = None
                try:
                    raw_info = await rest_client.get_current_bot()
                    if isinstance(raw_info, Mapping):
                        bot_info = raw_info
                except Exception:
                    bot_info = None
                finally:
                    await _close_rest_client(rest_client)

                if bot_info is not None and bot_info.get("id"):
                    resolved_bot_uid = str(bot_info.get("id") or "").strip()
                    colliding = await run_in_threadpool(
                        store.find_route_by_bot_user_id,
                        principal.user_id,
                        resolved_bot_uid,
                    )
                    if colliding is not None:
                        return _discord_error_response(
                            409,
                            "duplicate_discord_bot",
                            "This Discord bot is already assigned to a dedicated Pulse route.",
                            category="CONFLICT",
                        )
                    save_kwargs["bot_user_id"] = resolved_bot_uid
                    save_kwargs["bot_username"] = _format_bot_username(bot_info)
                    save_kwargs["bot_application_id"] = (
                        str(bot_info.get("application_id") or resolved_bot_uid).strip() or None
                    )
        elif clean_token is None and existing is not None and existing.bot_user_id and payload.enabled:
            colliding = await run_in_threadpool(
                store.find_route_by_bot_user_id,
                principal.user_id,
                existing.bot_user_id,
            )
            if colliding is not None:
                return _discord_error_response(
                    409,
                    "duplicate_discord_bot",
                    "This Discord bot is already assigned to a dedicated Pulse route.",
                    category="CONFLICT",
                )

        if payload.default_notify_channel_id is not None:
            try:
                save_kwargs["default_notify_channel_id"] = normalize_optional_snowflake_id(
                    payload.default_notify_channel_id,
                    field_name="default_notify_channel_id",
                )
            except ValueError as exc:
                return _discord_error_response(
                    400,
                    "invalid_notify_channel_id",
                    f"ID de canal padrão de notificação inválido: {exc}",
                )

        try:
            await run_in_threadpool(
                lambda: store.save_config(principal.user_id, **save_kwargs)
            )
        except ValueError as exc:
            return _discord_error_response(400, "invalid_discord_config", str(exc))

        if clean_token:
            clear_message_content_intent_cache(principal.user_id)

        if bridge is not None:
            await bridge.reload_user(principal.user_id)

        def _load_updated_state() -> dict[str, Any]:
            cfg = store.get_config(principal.user_id)
            rt = _runtime_status_for(bridge, cfg, principal.user_id)
            return _build_discord_state_payload(cfg, rt, user_id=principal.user_id)

        return JSONResponse(await run_in_threadpool(_load_updated_state), status_code=200)

    @app.post("/v1/integrations/discord/test")
    async def test_discord_integration(request: Request) -> JSONResponse:
        def _auth_test() -> Any:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="discord.write",
                resource_id=principal.user_id,
                purpose="discord.config.test",
            )
            return principal

        principal = await run_in_threadpool(_auth_test)
        raw_body = await request.body()
        if raw_body and raw_body.strip():
            try:
                payload = TestDiscordConfigRequest.model_validate_json(raw_body)
            except ValidationError:
                return _discord_error_response(
                    422,
                    "invalid_request",
                    "Corpo da requisição de teste do Discord inválido.",
                )
        else:
            payload = TestDiscordConfigRequest()

        def _load_store_token_and_locale() -> tuple[PostgresDiscordStore, DiscordBridgeService | None, str | None, str]:
            st = _discord_store_for(services)
            br = _discord_bridge_for(services)
            token = st.get_decrypted_bot_token(principal.user_id)
            locale = _ui_locale_for_user(services, principal.user_id, st)
            return st, br, token, locale

        store, bridge, saved_token, ui_locale = await run_in_threadpool(_load_store_token_and_locale)

        provided_token = (
            payload.bot_token.strip()
            if isinstance(payload.bot_token, str) and payload.bot_token.strip()
            else None
        )
        token_to_test = provided_token or saved_token

        if not token_to_test:
            return _discord_error_response(
                400,
                "bot_token_missing",
                "Nenhum Bot Token configurado para testar.",
            )
        if len(token_to_test) < 8:
            return _discord_error_response(
                400,
                "invalid_bot_token",
                "O Bot Token informado é inválido ou curto demais.",
            )

        explicit_discord_user_id: str | None = None
        if payload.discord_user_id is not None and payload.discord_user_id.strip():
            try:
                explicit_discord_user_id = normalize_optional_snowflake_id(
                    payload.discord_user_id,
                    field_name="discord_user_id",
                )
            except ValueError:
                return _discord_error_response(
                    400,
                    "invalid_discord_user_id",
                    "Discord User ID inválido para teste: informe um Snowflake numérico de 17 a 20 dígitos.",
                )

        confirmation_message = translate("discord.test_confirmation", locale=ui_locale)
        rest_client = _create_rest_client(bridge, token_to_test)
        try:
            try:
                bot_info = await rest_client.get_current_bot()
            except DiscordApiError as exc:
                if exc.status_code in {401, 403}:
                    return _discord_error_response(
                        400,
                        "discord_bot_token_rejected",
                        "Bot Token inválido ou sem acesso no Discord (401 Unauthorized). Verifique o token no Discord Developer Portal.",
                    )
                return _discord_error_response(
                    400,
                    "discord_api_error",
                    f"Falha ao validar o Bot Token no Discord (HTTP {exc.status_code}): {exc}",
                )
            except Exception as exc:
                return _discord_error_response(
                    400,
                    "discord_connection_failed",
                    f"Não foi possível conectar à API do Discord para validar o Bot Token: {exc}",
                )

            if not isinstance(bot_info, Mapping) or not bot_info.get("id"):
                return _discord_error_response(
                    400,
                    "discord_invalid_bot_response",
                    "Resposta inesperada do Discord ao consultar os dados do bot (/users/@me).",
                )

            bot_user_id = str(bot_info.get("id") or "").strip() or None
            bot_username = _format_bot_username(bot_info)
            bot_application_id = (
                str(bot_info.get("application_id") or bot_info.get("id") or "").strip() or None
            )

            resolved_app_id, intent_status = await _fetch_application_intent(
                rest_client,
                user_id=principal.user_id,
                fallback_app_id=bot_application_id,
            )
            if resolved_app_id:
                bot_application_id = resolved_app_id

            is_saved_token = bool(saved_token and token_to_test == saved_token)
            if is_saved_token:
                colliding_route = (
                    await run_in_threadpool(
                        store.find_route_by_bot_user_id,
                        principal.user_id,
                        bot_user_id,
                    )
                    if bot_user_id
                    else None
                )
                await run_in_threadpool(
                    lambda: store.update_bot_identity(
                        principal.user_id,
                        application_id=bot_application_id,
                        bot_user_id=bot_user_id,
                        bot_username=bot_username,
                    )
                )
                if colliding_route is not None and bridge is not None:
                    await _maybe_await_bridge_hook(
                        bridge,
                        "stop_pulse_runner",
                        principal.user_id,
                        colliding_route.pulse_id,
                    )

            config = await run_in_threadpool(store.get_config, principal.user_id)
            target_user_id = explicit_discord_user_id
            if not target_user_id and config and config.allowed_discord_user_ids:
                target_user_id = config.allowed_discord_user_ids[0]

            dm_sent = False
            dm_channel_id: str | None = None
            warning_message: str | None = None
            status_message = "Bot Token validado com sucesso no Discord."

            if payload.send_dm and target_user_id:
                try:
                    dm_channel = await rest_client.open_dm(target_user_id)
                    raw_channel_id = (
                        str(dm_channel.get("id") or "").strip()
                        if isinstance(dm_channel, Mapping)
                        else ""
                    )
                    if not raw_channel_id:
                        raise DiscordApiError(
                            "Canal de DM não retornado pelo Discord.",
                            status_code=400,
                        )
                    await rest_client.send_message(
                        raw_channel_id,
                        content=confirmation_message,
                    )
                    dm_sent = True
                    dm_channel_id = raw_channel_id
                    status_message = confirmation_message
                    if is_saved_token and config is not None:
                        try:
                            await run_in_threadpool(
                                store.update_default_notify_channel,
                                principal.user_id,
                                dm_channel_id,
                            )
                        except ValueError:
                            pass
                except DiscordApiError as exc:
                    if exc.status_code == 403 or str(exc.error_code) == "50007":
                        warning_message = (
                            "Bot autenticado com sucesso, mas o Discord bloqueou o envio de DM (403 Cannot send messages to this user). "
                            "Adicione o bot a um servidor privado em comum com você e habilite 'Permitir mensagens diretas de membros do servidor' no Discord."
                        )
                        status_message = warning_message
                    else:
                        warning_message = (
                            f"Bot autenticado (@{bot_username or bot_user_id}), mas não foi possível enviar a DM de teste (HTTP {exc.status_code}): {exc}"
                        )
                        status_message = warning_message
                except Exception as exc:
                    warning_message = (
                        f"Bot autenticado (@{bot_username or bot_user_id}), mas ocorreu um erro ao enviar a DM de teste: {exc}"
                    )
                    status_message = warning_message
        finally:
            await _close_rest_client(rest_client)

        def _load_tested_state() -> dict[str, Any]:
            cfg = store.get_config(principal.user_id)
            rt = _runtime_status_for(bridge, cfg, principal.user_id)
            return _build_discord_state_payload(cfg, rt, user_id=principal.user_id)

        state_payload = await run_in_threadpool(_load_tested_state)
        if not state_payload["bot_user_id"] and bot_user_id:
            state_payload["bot_user_id"] = bot_user_id
        if not state_payload["bot_username"] and bot_username:
            state_payload["bot_username"] = bot_username
        if not state_payload["bot_application_id"] and bot_application_id:
            state_payload["bot_application_id"] = bot_application_id
        state_payload["invite_url"] = build_bot_invite_url(state_payload["bot_application_id"])
        state_payload["message_content_intent"] = intent_status

        response_body: dict[str, Any] = {
            **state_payload,
            "ok": True,
            "connected": True,
            "dm_sent": dm_sent,
            "dm_channel_id": dm_channel_id,
            "recipient_discord_user_id": target_user_id,
            "bot_user_id": bot_user_id,
            "bot_username": bot_username,
            "bot_application_id": bot_application_id,
            "message": status_message,
            "warning": warning_message,
        }
        return JSONResponse(response_body, status_code=200)

    @app.delete("/v1/integrations/discord")
    async def delete_discord_integration(request: Request) -> JSONResponse:
        principal, store, bridge = await run_in_threadpool(
            lambda: _auth_and_services(
                request,
                mutable=True,
                action="discord.write",
                purpose="discord.config.delete",
            )
        )

        if bridge is not None:
            await bridge.stop_user(principal.user_id)
            disconnected_map = getattr(bridge, "_disconnected_statuses", None)
            if isinstance(disconnected_map, dict):
                disconnected_map.pop(principal.user_id, None)

        clear_message_content_intent_cache(principal.user_id)

        def _delete_and_reload() -> dict[str, Any]:
            store.delete_config(principal.user_id)
            config = store.get_config(principal.user_id)
            runtime_status = _runtime_status_for(bridge, config, principal.user_id)
            return {
                "deleted": True,
                **_build_discord_state_payload(config, runtime_status, user_id=principal.user_id),
            }

        return JSONResponse(
            await run_in_threadpool(_delete_and_reload),
            status_code=200,
        )

    @app.get("/v1/discord/guilds")
    async def list_discord_guilds(request: Request, pulse_id: str | None = None) -> JSONResponse:
        def _auth_and_token() -> tuple[Any, PostgresDiscordStore, DiscordBridgeService | None, str | None, str | None, str | None, JSONResponse | None]:
            principal, store, bridge = _auth_and_services(
                request,
                mutable=False,
                action="discord.read",
                purpose="discord.guilds.read",
            )
            token, app_id, username, err = _resolve_discovery_token(principal.user_id, store, pulse_id)
            return principal, store, bridge, token, app_id, username, err

        principal, _store, bridge, token, bot_application_id, bot_username, err = await run_in_threadpool(
            _auth_and_token
        )
        if err is not None:
            return err
        assert token is not None

        rest_client = _create_rest_client(bridge, token)
        try:
            try:
                raw_guilds = await rest_client.list_bot_guilds()
            except DiscordApiError as exc:
                return _discord_error_response(
                    502 if exc.status_code >= 500 else 400,
                    "discord_api_error",
                    f"Failed to list Discord servers (HTTP {exc.status_code}): {exc}",
                    category="EXTERNAL",
                    retryable=exc.status_code in {429, 500, 502, 503, 504},
                )
            except Exception as exc:
                return _discord_error_response(
                    502,
                    "discord_connection_failed",
                    f"Could not connect to Discord API to list servers: {exc}",
                    category="EXTERNAL",
                    retryable=True,
                )

            resolved_app_id, intent_status = await _fetch_application_intent(
                rest_client,
                user_id=principal.user_id,
                fallback_app_id=bot_application_id,
            )
            if resolved_app_id:
                bot_application_id = resolved_app_id
        finally:
            await _close_rest_client(rest_client)

        guilds = [
            _normalize_guild_item(g)
            for g in raw_guilds
            if isinstance(g, Mapping) and str(g.get("id") or "").strip()
        ]
        return JSONResponse(
            {
                "guilds": guilds,
                "invite_url": build_bot_invite_url(bot_application_id),
                "message_content_intent": intent_status,
                "bot_application_id": bot_application_id,
                "bot_username": bot_username,
            },
            status_code=200,
        )

    @app.get("/v1/discord/guilds/{guild_id}/channels")
    async def list_discord_guild_channels(
        guild_id: str,
        request: Request,
        pulse_id: str | None = None,
    ) -> JSONResponse:
        try:
            clean_guild_id = normalize_optional_snowflake_id(guild_id, field_name="guild_id")
        except ValueError:
            clean_guild_id = None
        if not clean_guild_id:
            return _discord_error_response(
                400,
                "invalid_guild_id",
                "Invalid Discord guild_id: expected a 17-20 digit Snowflake.",
            )

        def _auth_and_token() -> tuple[Any, DiscordBridgeService | None, str | None, JSONResponse | None]:
            principal, store, bridge = _auth_and_services(
                request,
                mutable=False,
                action="discord.read",
                purpose="discord.channels.read",
            )
            token, _app_id, _username, err = _resolve_discovery_token(principal.user_id, store, pulse_id)
            return principal, bridge, token, err

        _principal, bridge, token, err = await run_in_threadpool(_auth_and_token)
        if err is not None:
            return err
        assert token is not None

        rest_client = _create_rest_client(bridge, token)
        try:
            try:
                raw_channels = await rest_client.list_guild_channels(clean_guild_id)
            except DiscordApiError as exc:
                return _discord_error_response(
                    502 if exc.status_code >= 500 else 400,
                    "discord_api_error",
                    f"Failed to list Discord channels (HTTP {exc.status_code}): {exc}",
                    category="EXTERNAL",
                    retryable=exc.status_code in {429, 500, 502, 503, 504},
                )
            except Exception as exc:
                return _discord_error_response(
                    502,
                    "discord_connection_failed",
                    f"Could not connect to Discord API to list channels: {exc}",
                    category="EXTERNAL",
                    retryable=True,
                )

            members: list[dict[str, Any]] = []
            members_intent_missing = False
            list_members_fn = getattr(rest_client, "list_guild_members", None)
            if callable(list_members_fn):
                try:
                    raw_members = await list_members_fn(clean_guild_id)
                    for item in raw_members:
                        if isinstance(item, Mapping):
                            normalized = _normalize_member_item(item)
                            if normalized is not None:
                                members.append(normalized)
                except DiscordApiError as exc:
                    if exc.status_code == 403 or str(exc.error_code) == "50001":
                        members_intent_missing = True
                    else:
                        members_intent_missing = True
                except Exception:
                    members_intent_missing = True
        finally:
            await _close_rest_client(rest_client)

        channels = [
            _normalize_channel_item(ch)
            for ch in raw_channels
            if isinstance(ch, Mapping)
            and isinstance(ch.get("type"), int)
            and not isinstance(ch.get("type"), bool)
            and int(ch["type"]) in DISCORD_DISCOVERABLE_CHANNEL_TYPES
            and str(ch.get("id") or "").strip()
        ]
        channels.sort(key=lambda c: (c["position"], c["name"].lower()))
        members.sort(key=lambda m: (m["display_name"].lower(), m["id"]))

        return JSONResponse(
            {
                "guild_id": clean_guild_id,
                "channels": channels,
                "members": members,
                "members_intent_missing": members_intent_missing,
            },
            status_code=200,
        )

    @app.get("/v1/discord/pulse-routes")
    async def list_discord_pulse_routes(request: Request) -> JSONResponse:
        def _list() -> dict[str, Any]:
            principal, store, _bridge = _auth_and_services(
                request,
                mutable=False,
                action="discord.read",
                purpose="discord.pulse_routes.read",
            )
            routes = store.list_pulse_routes(principal.user_id)
            return {"items": [route.public() for route in routes]}

        return JSONResponse(await run_in_threadpool(_list), status_code=200)

    @app.put("/v1/discord/pulse-routes/{pulse_id}")
    async def upsert_discord_pulse_route(
        pulse_id: str,
        payload: UpsertDiscordPulseRouteRequest,
        request: Request,
    ) -> JSONResponse:
        def _auth_and_check_ownership() -> tuple[Any, PostgresDiscordStore, DiscordBridgeService | None, JSONResponse | None]:
            principal, store, bridge = _auth_and_services(
                request,
                mutable=True,
                action="discord.write",
                purpose="discord.pulse_routes.write",
            )
            pulse_store = _pulse_store_for(services, store)
            try:
                pulse_store.get_pulse(principal.user_id, pulse_id)
            except PulseNotFoundError:
                return (
                    principal,
                    store,
                    bridge,
                    _discord_error_response(
                        404,
                        "pulse_not_found",
                        "Pulse not found.",
                        category="NOT_FOUND",
                    ),
                )
            return principal, store, bridge, None

        principal, store, bridge, ownership_err = await run_in_threadpool(_auth_and_check_ownership)
        if ownership_err is not None:
            return ownership_err

        delivery_mode = str(payload.delivery_mode or "dm").strip().lower()
        if delivery_mode not in ALLOWED_PULSE_ROUTE_DELIVERY_MODES:
            return _discord_error_response(
                400,
                "invalid_delivery_mode",
                f"delivery_mode must be one of {sorted(ALLOWED_PULSE_ROUTE_DELIVERY_MODES)}.",
            )

        try:
            norm_guild_id = normalize_optional_snowflake_id(payload.guild_id, field_name="guild_id")
            norm_channel_id = normalize_optional_snowflake_id(payload.channel_id, field_name="channel_id")
            norm_thread_id = normalize_optional_snowflake_id(payload.thread_id, field_name="thread_id")
        except ValueError as exc:
            return _discord_error_response(400, "invalid_snowflake_id", str(exc))

        if delivery_mode == "channel" and not norm_channel_id:
            return _discord_error_response(
                400,
                "channel_id_required",
                "channel_id must be a valid Discord Snowflake when delivery_mode is 'channel'.",
            )
        if delivery_mode == "thread" and not norm_thread_id:
            return _discord_error_response(
                400,
                "thread_id_required",
                "thread_id must be a valid Discord Snowflake when delivery_mode is 'thread'.",
            )

        upsert_kwargs: dict[str, Any] = {
            "delivery_mode": delivery_mode,
            "guild_id": norm_guild_id,
            "channel_id": norm_channel_id,
            "thread_id": norm_thread_id,
            "voice_reply_enabled": payload.voice_reply_enabled,
            "enabled": payload.enabled,
        }

        if payload.clear_dedicated_bot_token or (
            payload.dedicated_bot_token is not None and not payload.dedicated_bot_token.strip()
        ):
            upsert_kwargs["dedicated_bot_token"] = None
            upsert_kwargs["dedicated_bot_application_id"] = None
            upsert_kwargs["dedicated_bot_user_id"] = None
            upsert_kwargs["dedicated_bot_username"] = None
        elif payload.dedicated_bot_token is not None:
            clean_token = payload.dedicated_bot_token.strip()
            if len(clean_token) < 8:
                return _discord_error_response(
                    400,
                    "invalid_bot_token",
                    "Dedicated Discord bot token is too short or invalid.",
                )
            rest_client = _create_rest_client(bridge, clean_token)
            try:
                try:
                    bot_info = await rest_client.get_current_bot()
                except DiscordApiError as exc:
                    if exc.status_code in {401, 403}:
                        return _discord_error_response(
                            400,
                            "discord_bot_token_rejected",
                            "Dedicated Discord bot token was rejected by Discord (401 Unauthorized).",
                        )
                    return _discord_error_response(
                        400,
                        "discord_api_error",
                        f"Failed to verify dedicated Discord bot token (HTTP {exc.status_code}): {exc}",
                    )
                except Exception as exc:
                    return _discord_error_response(
                        400,
                        "discord_connection_failed",
                        f"Could not connect to Discord API to verify dedicated bot token: {exc}",
                    )
            finally:
                await _close_rest_client(rest_client)

            if not isinstance(bot_info, Mapping) or not bot_info.get("id"):
                return _discord_error_response(
                    400,
                    "discord_invalid_bot_response",
                    "Unexpected Discord response when verifying dedicated bot token.",
                )

            ded_bot_user_id = str(bot_info.get("id") or "").strip()
            ded_bot_username = _format_bot_username(bot_info)
            ded_bot_app_id = str(bot_info.get("application_id") or ded_bot_user_id).strip() or None

            def _check_duplicate_bot() -> JSONResponse | None:
                global_cfg = store.get_config(principal.user_id)
                if global_cfg is not None and global_cfg.bot_user_id and global_cfg.bot_user_id == ded_bot_user_id:
                    return _discord_error_response(
                        409,
                        "duplicate_discord_bot",
                        "This Discord bot is already configured as your global Orin Discord bot.",
                        category="CONFLICT",
                    )
                existing_route = store.find_route_by_bot_user_id(principal.user_id, ded_bot_user_id)
                if existing_route is not None and existing_route.pulse_id != pulse_id:
                    return _discord_error_response(
                        409,
                        "duplicate_discord_bot",
                        "This Discord bot is already assigned to another Pulse route.",
                        category="CONFLICT",
                    )
                return None

            dup_err = await run_in_threadpool(_check_duplicate_bot)
            if dup_err is not None:
                return dup_err

            upsert_kwargs["dedicated_bot_token"] = clean_token
            upsert_kwargs["dedicated_bot_application_id"] = ded_bot_app_id
            upsert_kwargs["dedicated_bot_user_id"] = ded_bot_user_id
            upsert_kwargs["dedicated_bot_username"] = ded_bot_username

        try:
            saved_route = await run_in_threadpool(
                lambda: store.upsert_pulse_route(principal.user_id, pulse_id, **upsert_kwargs)
            )
        except ValueError as exc:
            return _discord_error_response(400, "invalid_pulse_route", str(exc))

        await _maybe_await_bridge_hook(bridge, "reload_pulse_runner", principal.user_id, pulse_id)
        return JSONResponse(saved_route.public(), status_code=200)

    @app.delete("/v1/discord/pulse-routes/{pulse_id}")
    async def delete_discord_pulse_route(pulse_id: str, request: Request) -> JSONResponse:
        def _auth_and_delete() -> tuple[Any, DiscordBridgeService | None, bool, JSONResponse | None]:
            principal, store, bridge = _auth_and_services(
                request,
                mutable=True,
                action="discord.write",
                purpose="discord.pulse_routes.delete",
            )
            pulse_store = _pulse_store_for(services, store)
            try:
                pulse_store.get_pulse(principal.user_id, pulse_id)
            except PulseNotFoundError:
                return (
                    principal,
                    bridge,
                    False,
                    _discord_error_response(
                        404,
                        "pulse_not_found",
                        "Pulse not found.",
                        category="NOT_FOUND",
                    ),
                )
            deleted = store.delete_pulse_route(principal.user_id, pulse_id)
            return principal, bridge, deleted, None

        principal, bridge, deleted, err = await run_in_threadpool(_auth_and_delete)
        if err is not None:
            return err

        await _maybe_await_bridge_hook(bridge, "stop_pulse_runner", principal.user_id, pulse_id)
        return JSONResponse({"deleted": deleted, "pulse_id": pulse_id}, status_code=200)


__all__ = [
    "DISCORD_DISCOVERABLE_CHANNEL_TYPES",
    "DISCORD_TEST_CONFIRMATION_MESSAGE",
    "INTENT_CACHE_TTL_SECONDS",
    "TestDiscordConfigRequest",
    "UpdateDiscordConfigRequest",
    "UpsertDiscordPulseRouteRequest",
    "clear_message_content_intent_cache",
    "register_discord_routes",
]
