"""Modular Discord 2.0 Pulse card publishers and interaction handlers."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime
import logging
from typing import Any

from agentos.conversations.chat import PostgresChatStore
from agentos.i18n.messages import translate
from agentos.pulse.action_resolver import (
    apply_snooze,
    needs_orchestration_on_approve,
)
from agentos.pulse.feedback import PulseFeedbackService
from agentos.pulse.models import PulseNotFoundError
from agentos.pulse.orchestrator import PulseOrchestrator

from .formatter import (
    build_pulse_initiative_card,
    build_pulse_initiative_resolved_components,
    build_pulse_objective_card,
    build_pulse_objective_resolved_components,
)
from .rest_client import DiscordRestClient
from .store import (
    DiscordBotConfig,
    DiscordInteractionBinding,
    PostgresDiscordStore,
)

_LOGGER = logging.getLogger("agentos.discord.pulse_handlers")

# Valid non-terminal states accepted by PulseStore.transition_initiative_state (which validates against VALID_INITIATIVE_STATES).
_APPROVABLE_INITIATIVE_STATES: tuple[str, ...] = (
    "evaluating",
    "awaiting_approval",
    "ready",
    "snoozed",
)
_RESOLVABLE_INITIATIVE_STATES: tuple[str, ...] = (
    "evaluating",
    "running",
    "awaiting_approval",
    "ready",
    "snoozed",
)
def _needs_orchestration_on_approve(initiative: Any) -> bool:
    return needs_orchestration_on_approve(initiative)


def resolve_discord_target_for_pulse(
    discord_store: PostgresDiscordStore,
    user_id: str,
    pulse_id: str,
) -> tuple[str | None, str | None, bool, bool]:
    """Resolve the outbound Discord target for ``(user_id, pulse_id)``.

    Returns ``(channel_or_thread_id, dedicated_bot_token_or_none, use_dm, voice_reply_enabled)``.
    If Discord is not configured/enabled (or the route is explicitly disabled), returns
    ``(None, None, False, False)``.
    """
    route = discord_store.get_pulse_route(user_id, pulse_id)
    config = discord_store.get_config(user_id)

    if route is not None:
        if not route.enabled:
            return None, None, False, False
        dedicated_token: str | None = None
        if route.has_dedicated_bot_token:
            dedicated_token = discord_store.get_decrypted_dedicated_bot_token(user_id, pulse_id)
        if not dedicated_token and (config is None or not config.enabled or not config.has_bot_token):
            return None, None, False, False

        voice_enabled = bool(route.voice_reply_enabled)
        if route.delivery_mode == "thread" and route.thread_id:
            return route.thread_id, dedicated_token, False, voice_enabled
        if route.delivery_mode == "channel" and route.channel_id:
            return route.channel_id, dedicated_token, False, voice_enabled
        # delivery_mode == "dm"
        return None, dedicated_token, True, voice_enabled

    if config is None or not config.enabled or not config.has_bot_token:
        return None, None, False, False
    if config.default_notify_channel_id:
        return config.default_notify_channel_id, None, False, False
    if config.allowed_channel_ids:
        return config.allowed_channel_ids[0], None, False, False
    if config.allowed_discord_user_ids:
        return None, None, True, False
    return None, None, False, False


async def publish_pulse_initiative_card(
    rest_client: DiscordRestClient,
    discord_store: PostgresDiscordStore,
    *,
    user_id: str,
    pulse: Any,
    initiative: Any,
    channel_id: str,
    locale: str = "en",
) -> tuple[str, list[str]]:
    """Create 4 interaction bindings and publish an interactive Pulse initiative card to Discord."""
    init_id = str(getattr(initiative, "initiative_id", "") or "").strip()
    pulse_id = str(getattr(pulse, "pulse_id", "") or "").strip()
    title = str(getattr(initiative, "title", "") or "").strip()

    actions = ("approve", "discuss_thread", "snooze", "reject")
    binding_id_map: dict[str, str] = {}
    created_ids: list[str] = []

    def _create_bindings() -> None:
        for action_key in actions:
            binding = discord_store.create_binding(
                user_id=user_id,
                action_kind="pulse_initiative_decision",
                target_conversation_id=None,
                target_turn_id=None,
                payload={
                    "action": action_key,
                    "initiative_id": init_id,
                    "pulse_id": pulse_id,
                    "title": title,
                },
                discord_channel_id=channel_id,
            )
            binding_id_map[action_key] = binding.binding_id
            created_ids.append(binding.binding_id)

    await asyncio.to_thread(_create_bindings)

    embeds, components = build_pulse_initiative_card(
        pulse,
        initiative,
        locale=locale,
        binding_ids=binding_id_map,
    )
    sent = await rest_client.send_message(
        channel_id,
        embeds=embeds,
        components=components,
    )
    message_id = str(sent.get("id") or "").strip()
    if message_id and created_ids:
        await asyncio.to_thread(
            discord_store.attach_binding_message,
            created_ids,
            discord_channel_id=channel_id,
            discord_message_id=message_id,
        )
    return message_id, created_ids


async def publish_pulse_objective_card(
    rest_client: DiscordRestClient,
    discord_store: PostgresDiscordStore,
    *,
    user_id: str,
    pulse: Any,
    objective: Any,
    channel_id: str,
    locale: str = "en",
) -> tuple[str, list[str]]:
    """Create 2 interaction bindings and publish an interactive Pulse objective card to Discord."""
    obj_id = str(getattr(objective, "objective_id", "") or "").strip()
    pulse_id = str(getattr(pulse, "pulse_id", "") or "").strip()
    title = str(getattr(objective, "title", "") or "").strip()

    actions = ("confirm", "dismiss")
    binding_id_map: dict[str, str] = {}
    created_ids: list[str] = []

    def _create_bindings() -> None:
        for action_key in actions:
            binding = discord_store.create_binding(
                user_id=user_id,
                action_kind="pulse_objective_confirm",
                target_conversation_id=None,
                target_turn_id=None,
                payload={
                    "action": action_key,
                    "objective_id": obj_id,
                    "pulse_id": pulse_id,
                    "title": title,
                },
                discord_channel_id=channel_id,
            )
            binding_id_map[action_key] = binding.binding_id
            created_ids.append(binding.binding_id)

    await asyncio.to_thread(_create_bindings)

    embeds, components = build_pulse_objective_card(
        pulse,
        objective,
        locale=locale,
        binding_ids=binding_id_map,
    )
    sent = await rest_client.send_message(
        channel_id,
        embeds=embeds,
        components=components,
    )
    message_id = str(sent.get("id") or "").strip()
    if message_id and created_ids:
        await asyncio.to_thread(
            discord_store.attach_binding_message,
            created_ids,
            discord_channel_id=channel_id,
            discord_message_id=message_id,
        )
    return message_id, created_ids


async def edit_pulse_initiative_card_resolved(
    rest_client: DiscordRestClient,
    discord_store: PostgresDiscordStore,
    *,
    user_id: str,
    channel_id: str,
    message_id: str,
    decision: str,
    resolved_via: str,
    resolved_at: datetime | str | None = None,
    locale: str = "en",
    existing_embeds: list[dict[str, Any]] | None = None,
) -> bool:
    """Disable buttons on a Pulse initiative card with a localized banner and consume its bindings."""
    components = build_pulse_initiative_resolved_components(
        decision,
        resolved_via=resolved_via,
        resolved_at=resolved_at,
        locale=locale,
    )
    await rest_client.edit_message(
        channel_id,
        message_id,
        embeds=existing_embeds if existing_embeds else None,
        components=components,
    )
    await asyncio.to_thread(
        discord_store.consume_bindings_for_message,
        user_id,
        message_id,
    )
    return True


def _ensure_pulse_conversation_id(
    bridge: Any,
    pulse_store: Any,
    *,
    user_id: str,
    pulse: Any,
) -> str:
    existing_cid = str(getattr(pulse, "primary_conversation_id", "") or "").strip()
    if existing_cid:
        return existing_cid
    chat_app = getattr(bridge, "chat_application", None)
    if chat_app is not None and hasattr(chat_app, "ensure_pulse_conversation"):
        conv = chat_app.ensure_pulse_conversation(
            user_id,
            pulse.pulse_id,
            title=pulse.display_name,
            mode="pulse",
        )
        if isinstance(conv, Mapping) and conv.get("conversation_id"):
            return str(conv["conversation_id"])
    chat_store = getattr(bridge, "chat_store", None)
    if chat_store is not None and hasattr(chat_store, "ensure_pulse_conversation"):
        conv = chat_store.ensure_pulse_conversation(
            user_id,
            pulse.pulse_id,
            title=pulse.display_name,
            mode="pulse",
        )
        if isinstance(conv, Mapping) and conv.get("conversation_id"):
            return str(conv["conversation_id"])
    engine = getattr(pulse_store, "_engine", None) or getattr(bridge.discord_store, "_engine", None)
    if engine is not None:
        conv = PostgresChatStore(engine).ensure_pulse_conversation(
            user_id,
            pulse.pulse_id,
            title=pulse.display_name,
            mode="pulse",
        )
        if isinstance(conv, Mapping) and conv.get("conversation_id"):
            return str(conv["conversation_id"])
    raise RuntimeError("Could not ensure primary conversation for Pulse thread discussion")


def _resolve_orchestrator(bridge: Any, pulse_store: Any) -> PulseOrchestrator | None:
    explicit = getattr(bridge, "pulse_orchestrator", None)
    if explicit is not None:
        return explicit
    pulse_engine = getattr(bridge, "pulse_engine", None)
    if pulse_engine is not None and getattr(pulse_engine, "_orchestrator", None) is not None:
        return pulse_engine._orchestrator
    engine = getattr(pulse_store, "_engine", None) or getattr(bridge.discord_store, "_engine", None)
    if engine is None:
        return None
    return PulseOrchestrator(engine, pulse_store)


async def handle_pulse_interaction(
    bridge: Any,
    *,
    user_id: str,
    data: Mapping[str, Any],
    config: DiscordBotConfig,
    rest_client: DiscordRestClient,
    binding: DiscordInteractionBinding,
) -> dict[str, Any]:
    """Handle ``pulse_initiative_decision`` and ``pulse_objective_confirm`` Discord button clicks."""
    interaction_id = str(data.get("id") or "").strip()
    interaction_token = str(data.get("token") or "").strip()
    msg_obj = data.get("message") if isinstance(data.get("message"), Mapping) else {}
    message_id = str(msg_obj.get("id") or binding.discord_message_id or "").strip()
    channel_id = str(
        data.get("channel_id")
        or msg_obj.get("channel_id")
        or binding.discord_channel_id
        or ""
    ).strip()
    raw_embeds = msg_obj.get("embeds")
    existing_embeds = [dict(e) for e in raw_embeds if isinstance(e, Mapping)] if isinstance(raw_embeds, list) else None

    ui_locale = await asyncio.to_thread(bridge._ui_locale_for, user_id)
    now = bridge._clock()
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    pulse_store = bridge._get_pulse_store()
    if pulse_store is None:
        await rest_client.ack_interaction(
            interaction_id,
            interaction_token,
            response_type=4,
            data={"content": translate("discord.could_not_complete", locale=ui_locale), "flags": 64},
        )
        return {"status": "error", "reason": "pulse_store_unavailable"}

    payload = binding.payload if isinstance(binding.payload, Mapping) else {}
    action = str(payload.get("action") or "").strip().lower()

    if binding.action_kind == "pulse_initiative_decision":
        initiative_id = str(payload.get("initiative_id") or "").strip()
        try:
            initiative = await asyncio.to_thread(pulse_store.get_initiative, user_id, initiative_id)
            pulse = await asyncio.to_thread(pulse_store.get_pulse, user_id, initiative.pulse_id)
        except PulseNotFoundError:
            await rest_client.ack_interaction(
                interaction_id,
                interaction_token,
                response_type=4,
                data={"content": translate("discord.pulse.already_resolved", locale=ui_locale), "flags": 64},
            )
            return {"status": "not_found", "initiative_id": initiative_id}

        if action == "discuss_thread":
            if not channel_id or not message_id:
                await rest_client.ack_interaction(
                    interaction_id,
                    interaction_token,
                    response_type=4,
                    data={"content": translate("discord.could_not_complete", locale=ui_locale), "flags": 64},
                )
                return {"status": "error", "reason": "missing_message_context"}

            conv_id = await asyncio.to_thread(
                _ensure_pulse_conversation_id,
                bridge,
                pulse_store,
                user_id=user_id,
                pulse=pulse,
            )
            thread_name = f"Pulse: {initiative.title}".strip()[:100] or "Pulse Discussion"
            thread = await rest_client.create_thread_from_message(
                channel_id,
                message_id,
                name=thread_name,
            )
            thread_id = str(thread.get("id") or "").strip()
            if thread_id:
                await asyncio.to_thread(
                    bridge.discord_store.upsert_channel_route,
                    user_id,
                    channel_id,
                    conv_id,
                    thread_id=thread_id,
                )
                intro_lines = [f"**{pulse.display_name}** — {initiative.title}"]
                if initiative.summary_markdown:
                    intro_lines.append(initiative.summary_markdown[:1200])
                if initiative.why_now:
                    intro_lines.append(f"_{initiative.why_now[:400]}_")
                await rest_client.send_message(
                    thread_id,
                    content="\n\n".join(intro_lines),
                )

            confirm_msg = translate(
                "discord.pulse.thread_created",
                locale=ui_locale,
                title=initiative.title,
            )
            if thread_id:
                confirm_msg = f"{confirm_msg} <#{thread_id}>"
            await rest_client.ack_interaction(
                interaction_id,
                interaction_token,
                response_type=4,
                data={"content": confirm_msg, "flags": 64},
            )
            # IMPORTANT: Do NOT consume sibling approve/snooze/reject bindings!
            return {
                "status": "thread_created",
                "action": "discuss_thread",
                "initiative_id": initiative_id,
                "thread_id": thread_id,
                "conversation_id": conv_id,
            }

        # Terminal / state-transition decisions: approve, snooze, reject
        should_dispatch = _needs_orchestration_on_approve(initiative)
        effective_decision = action
        effective_resolved_via = "discord"
        if action == "snooze":
            feedback_signal = "snooze"
            try:
                updated, snooze_plan = await asyncio.to_thread(
                    apply_snooze,
                    pulse_store,
                    user_id,
                    initiative_id,
                    now=now,
                    resolved_via="discord",
                    expected_states=_RESOLVABLE_INITIATIVE_STATES,
                )
            except Exception:
                _LOGGER.warning(
                    "Transactional snooze failed on initiative=%s",
                    initiative_id,
                    exc_info=True,
                )
                try:
                    await rest_client.ack_interaction(
                        interaction_id,
                        interaction_token,
                        response_type=4,
                        data={"content": translate("discord.could_not_complete", locale=ui_locale), "flags": 64},
                    )
                except Exception:
                    _LOGGER.debug("Could not send error ACK after failed snooze", exc_info=True)
                return {
                    "status": "error",
                    "action": action,
                    "initiative_id": initiative_id,
                }
            if snooze_plan.dismiss:
                effective_decision = "cancel"
                effective_resolved_via = snooze_plan.resolved_via or "snoozed_out"
        elif action == "approve":
            expected_states = _APPROVABLE_INITIATIVE_STATES
            new_state = "approved"
            transition_kwargs: dict[str, Any] = {
                "resolved_via": "discord",
                "resolved_at": now,
            }
            feedback_signal = "approve"
            updated = await asyncio.to_thread(
                pulse_store.transition_initiative_state,
                user_id,
                initiative_id,
                expected_states=expected_states,
                new_state=new_state,
                **transition_kwargs,
            )
        elif action == "reject":
            expected_states = _RESOLVABLE_INITIATIVE_STATES
            new_state = "rejected"
            transition_kwargs = {
                "resolved_via": "discord",
                "resolved_at": now,
            }
            feedback_signal = "not_relevant"
            updated = await asyncio.to_thread(
                pulse_store.transition_initiative_state,
                user_id,
                initiative_id,
                expected_states=expected_states,
                new_state=new_state,
                **transition_kwargs,
            )
        else:
            await rest_client.ack_interaction(
                interaction_id,
                interaction_token,
                response_type=4,
                data={"content": translate("discord.could_not_complete", locale=ui_locale), "flags": 64},
            )
            return {"status": "unsupported_action", "action": action}

        if updated is None:
            if message_id:
                await asyncio.to_thread(
                    bridge.discord_store.consume_bindings_for_message,
                    user_id,
                    message_id,
                )
            already_msg = translate("discord.pulse.already_resolved", locale=ui_locale)
            await rest_client.ack_interaction(
                interaction_id,
                interaction_token,
                response_type=4,
                data={"content": already_msg, "flags": 64},
            )
            return {
                "status": "already_resolved",
                "action": action,
                "initiative_id": initiative_id,
            }

        # Consume remaining sibling bindings on the clicked message immediately.
        if message_id:
            await asyncio.to_thread(
                bridge.discord_store.consume_bindings_for_message,
                user_id,
                message_id,
            )

        await rest_client.ack_interaction(
            interaction_id,
            interaction_token,
            response_type=6,
        )

        # Record feedback signal
        try:
            engine = getattr(pulse_store, "_engine", None)
            if engine is not None:
                await asyncio.to_thread(
                    PulseFeedbackService(engine).record_feedback,
                    user_id,
                    initiative.pulse_id,
                    feedback_signal,
                    initiative_id=initiative.initiative_id,
                    topic_tags=initiative.topic_tags,
                    now=now,
                )
        except Exception:
            _LOGGER.warning("Could not record Pulse feedback for Discord decision", exc_info=True)

        dispatched = False
        if action == "approve" and should_dispatch:
            orchestrator = _resolve_orchestrator(bridge, pulse_store)
            if orchestrator is not None:
                updated = await asyncio.to_thread(
                    orchestrator.dispatch_initiative,
                    user_id,
                    pulse,
                    updated,
                    approved_by_human=True,
                )
                dispatched = True

        # Edit the clicked Discord card immediately (so even cards without a delivery row get disabled).
        if channel_id and message_id:
            try:
                await edit_pulse_initiative_card_resolved(
                    rest_client,
                    bridge.discord_store,
                    user_id=user_id,
                    channel_id=channel_id,
                    message_id=message_id,
                    decision=effective_decision,
                    resolved_via=effective_resolved_via,
                    resolved_at=now,
                    locale=ui_locale,
                    existing_embeds=existing_embeds,
                )
            except Exception:
                _LOGGER.debug("Could not edit clicked Pulse initiative card %s", message_id, exc_info=True)

        router = getattr(bridge, "notification_router", None)
        if router is not None:
            try:
                await asyncio.to_thread(
                    router.on_initiative_resolved,
                    user_id,
                    pulse,
                    updated,
                    decision=effective_decision,
                    resolved_via=effective_resolved_via,
                    resolved_at=now,
                    emit_event=True,
                    skip_message_ids={message_id} if message_id else None,
                )
            except Exception:
                _LOGGER.warning("NotificationRouter.on_initiative_resolved failed after Discord action", exc_info=True)
        else:
            await asyncio.to_thread(
                pulse_store.emit_event,
                user_id,
                pulse.pulse_id,
                "pulse.initiative.resolved",
                {
                    "initiative_id": updated.initiative_id,
                    "decision": effective_decision,
                    "state": updated.state,
                    "resolved_via": effective_resolved_via,
                    "tainted": updated.tainted,
                    "dispatched": dispatched,
                },
                created_at=now,
            )
            await asyncio.to_thread(
                pulse_store.emit_event,
                user_id,
                pulse.pulse_id,
                "notification.dismiss",
                {
                    "initiative_id": updated.initiative_id,
                    "pulse_id": pulse.pulse_id,
                    "decision": action,
                    "resolved_via": "discord",
                    "resolved_at": now.isoformat(),
                },
                created_at=now,
            )

        return {
            "status": "ok",
            "action": action,
            "initiative_id": updated.initiative_id,
            "state": updated.state,
            "dispatched": dispatched,
        }

    if binding.action_kind == "pulse_objective_confirm":
        objective_id = str(payload.get("objective_id") or "").strip()
        if action not in {"confirm", "dismiss"}:
            await rest_client.ack_interaction(
                interaction_id,
                interaction_token,
                response_type=4,
                data={"content": translate("discord.could_not_complete", locale=ui_locale), "flags": 64},
            )
            return {"status": "unsupported_action", "action": action}

        # pulse_objectives CHECK constraint allows: ('suggested', 'active', 'paused', 'completed', 'archived')
        new_status = "active" if action == "confirm" else "archived"
        try:
            updated_obj = await asyncio.to_thread(
                pulse_store.update_objective,
                user_id,
                objective_id,
                status=new_status,
            )
        except PulseNotFoundError:
            await rest_client.ack_interaction(
                interaction_id,
                interaction_token,
                response_type=4,
                data={"content": translate("discord.pulse.already_resolved", locale=ui_locale), "flags": 64},
            )
            return {"status": "not_found", "objective_id": objective_id}

        if message_id:
            await asyncio.to_thread(
                bridge.discord_store.consume_bindings_for_message,
                user_id,
                message_id,
            )

        await rest_client.ack_interaction(
            interaction_id,
            interaction_token,
            response_type=6,
        )

        await asyncio.to_thread(
            pulse_store.emit_event,
            user_id,
            updated_obj.pulse_id,
            "pulse.objective.updated",
            {
                "objective_id": updated_obj.objective_id,
                "status": updated_obj.status,
                "priority": updated_obj.priority,
                "decision": action,
                "resolved_via": "discord",
            },
            created_at=now,
        )

        if channel_id and message_id:
            resolved_components = build_pulse_objective_resolved_components(
                action,
                resolved_via="discord",
                resolved_at=now,
                locale=ui_locale,
            )
            try:
                await rest_client.edit_message(
                    channel_id,
                    message_id,
                    embeds=existing_embeds if existing_embeds else None,
                    components=resolved_components,
                )
            except Exception:
                _LOGGER.debug("Could not edit Pulse objective card %s", message_id, exc_info=True)

        return {
            "status": "ok",
            "action": action,
            "objective_id": updated_obj.objective_id,
            "objective_status": updated_obj.status,
        }

    return {"status": "ignored", "action_kind": binding.action_kind}


__all__ = [
    "edit_pulse_initiative_card_resolved",
    "handle_pulse_interaction",
    "publish_pulse_initiative_card",
    "publish_pulse_objective_card",
    "resolve_discord_target_for_pulse",
]
