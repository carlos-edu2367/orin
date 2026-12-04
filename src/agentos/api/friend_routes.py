"""REST routes for Orin Friend: singleton conversation ensure, Glass-Box persona & SOUL.md sync, and affective memories."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from agentos.api.contracts import ApplicationNotFoundError, ApplicationValidationError
from agentos.memory.friend_persona import (
    DEFAULT_TRAITS,
    VALID_BOND_STAGES,
    VALID_ORB_THEMES,
    FriendPersonaStore,
    validate_display_name,
    validate_style_note,
)
from agentos.persistence.postgres.agent_memory import PostgresAgentMemoryStore
from agentos.pulse.soul_sync import PulseSoulSync
from agentos.pulse.store import PulseStore

_DEPRECATION_HEADERS: dict[str, str] = {
    "Deprecation": "true",
    "Link": '</v1/pulses>; rel="successor-version"',
}

_BOND_STAGE_ALIASES: dict[str, str] = {
    "acquaintance": "acquaintance",
    "buddy": "buddy",
    "close_friend": "close_friend",
    "confidant": "confidant",
    "conhecido": "acquaintance",
    "parceiro": "buddy",
    "amigo_proximo": "close_friend",
    "confidente": "confidant",
}


class UpdateFriendPersonaRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    traits: dict[str, float] | None = None
    bond_stage: str | None = Field(default=None, max_length=64)
    affinity_score: float | None = Field(default=None, ge=0.0, le=100.0)
    current_mood: str | None = Field(default=None, max_length=120)
    style_notes: list[str] | str | None = None
    display_name: str | None = Field(default=None, max_length=80)
    user_nickname: str | None = Field(default=None, max_length=80)
    orb_theme: str | None = Field(default=None, max_length=32)


def engine_from_services(services: Any) -> Any:
    conv = getattr(services, "conversation_application", None)
    if conv is None:
        return None
    engine = getattr(conv, "_engine", None)
    if engine is not None:
        return engine
    store = getattr(conv, "store", None)
    return getattr(store, "_engine", None)


def _persona_store_for(services: Any) -> FriendPersonaStore:
    store = getattr(services, "friend_persona", None)
    if store is not None:
        return store
    engine = engine_from_services(services)
    if engine is None:
        raise RuntimeError("friend_persona service is unavailable")
    created = FriendPersonaStore(engine)
    services.friend_persona = created
    return created


def _memory_store_for(services: Any, user_id: str) -> PostgresAgentMemoryStore:
    factory = getattr(services, "friend_memory_factory", None)
    if callable(factory):
        return factory(user_id)
    engine = engine_from_services(services)
    if engine is None:
        raise RuntimeError("friend_memory_factory service is unavailable")
    return PostgresAgentMemoryStore(engine, user_id=user_id)


def _normalize_bond_stage(raw_stage: str | None) -> str | None:
    if raw_stage is None:
        return None
    cleaned = str(raw_stage).strip().lower()
    if not cleaned:
        raise ApplicationValidationError("bond_stage cannot be blank")
    resolved = _BOND_STAGE_ALIASES.get(cleaned)
    if resolved is None or resolved not in VALID_BOND_STAGES:
        raise ApplicationValidationError(f"unsupported bond_stage: {raw_stage!r}")
    return resolved


def _normalize_style_notes(raw_notes: Sequence[str] | str | None) -> list[str] | None:
    if raw_notes is None:
        return None
    if isinstance(raw_notes, str):
        lines = [line.strip().lstrip("- ").strip() for line in raw_notes.splitlines() if line.strip()]
        if not lines:
            return []
        raw_items: Sequence[str] = lines
    elif isinstance(raw_notes, Sequence):
        raw_items = [str(item) for item in raw_notes if str(item).strip()]
    else:
        raise ApplicationValidationError("style_notes must be a list of strings or a string")

    validated: list[str] = []
    for item in raw_items:
        try:
            cleaned = validate_style_note(item)
        except ValueError as exc:
            raise ApplicationValidationError(str(exc)) from exc
        if cleaned not in validated:
            validated.append(cleaned)
    return validated


def _normalize_traits_payload(raw_traits: Mapping[str, float] | None) -> dict[str, float] | None:
    if raw_traits is None:
        return None
    if not isinstance(raw_traits, Mapping):
        raise ApplicationValidationError("traits must be an object")
    cleaned: dict[str, float] = {}
    for key, val in raw_traits.items():
        if key not in DEFAULT_TRAITS:
            raise ApplicationValidationError(f"unknown trait: {key!r}")
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ApplicationValidationError(f"trait {key!r} must be numeric")
        cleaned[str(key)] = float(val)
    return cleaned


def _pulse_store_or_none(services: Any) -> PulseStore | None:
    store = getattr(services, "pulse_store", None)
    if store is not None:
        return store
    engine = engine_from_services(services)
    if engine is None:
        return None
    created = PulseStore(engine)
    services.pulse_store = created
    return created


def _pulse_soul_sync_or_none(services: Any) -> PulseSoulSync | None:
    sync = getattr(services, "pulse_soul_sync", None)
    if sync is not None:
        return sync
    profile_files = bool(getattr(getattr(services, "capabilities", None), "profile_files", False))
    local_user_dir = None
    if not profile_files:
        persona_store = getattr(services, "friend_persona", None)
        custom_soul_dir = getattr(persona_store, "_soul_dir", None)
        if custom_soul_dir is not None:
            local_user_dir = custom_soul_dir.parent
    created = PulseSoulSync(profile_files=profile_files, local_user_dir=local_user_dir)
    services.pulse_soul_sync = created
    return created


def _sync_primary_pulse_from_friend(
    services: Any,
    user_id: str,
    *,
    conversation_id: str | None = None,
    persona: Any | None = None,
    sync_soul: bool = False,
) -> None:
    """Keep the user's primary Pulse instance synchronized with legacy ``/v1/friend/*`` calls."""
    pulse_store = _pulse_store_or_none(services)
    if pulse_store is None:
        return
    try:
        primary = pulse_store.ensure_primary(user_id)
        update_kwargs: dict[str, Any] = {}
        if conversation_id and not primary.primary_conversation_id:
            update_kwargs["primary_conversation_id"] = conversation_id
        if persona is not None:
            if getattr(persona, "display_name", None):
                update_kwargs["display_name"] = persona.display_name
            if getattr(persona, "user_nickname", None) is not None:
                update_kwargs["user_nickname"] = persona.user_nickname or None
            if getattr(persona, "traits", None):
                update_kwargs["traits"] = dict(persona.traits)
            if getattr(persona, "bond_stage", None):
                update_kwargs["bond_stage"] = persona.bond_stage
            if getattr(persona, "affinity_score", None) is not None:
                update_kwargs["affinity_score"] = float(persona.affinity_score)
            if getattr(persona, "current_mood", None):
                update_kwargs["current_mood"] = str(persona.current_mood)[:32]
            if getattr(persona, "style_notes", None) is not None:
                update_kwargs["style_notes"] = list(persona.style_notes)
            orb_theme = getattr(persona, "orb_theme", None)
            if orb_theme:
                mascot_cfg = dict(primary.mascot_config)
                mascot_cfg["palette"] = str(orb_theme)
                mascot_cfg["legacy_orb_theme"] = str(orb_theme)
                update_kwargs["mascot_config"] = mascot_cfg
        if update_kwargs:
            primary = pulse_store.update_pulse(user_id, primary.pulse_id, **update_kwargs)
        if sync_soul:
            soul_sync = _pulse_soul_sync_or_none(services)
            if soul_sync is not None:
                sha = soul_sync.write_soul(primary)
                pulse_store.update_pulse(user_id, primary.pulse_id, soul_sha256=sha)
    except Exception:
        # Never break legacy /v1/friend/* compatibility if Pulse tables are absent in minimal fixtures.
        pass


def register_friend_routes(app: FastAPI, services: Any, principal_for: Any) -> None:
    @app.post("/v1/conversations/friend/ensure")
    async def ensure_friend_conversation(request: Request) -> JSONResponse:
        def _ensure() -> dict[str, object]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="friend.interact",
                resource_id=None,
                purpose="conversation.friend.ensure",
            )
            conv_app = getattr(services, "conversation_application", None)
            if conv_app is None or not hasattr(conv_app, "ensure_friend_conversation"):
                raise RuntimeError("conversation_application with ensure_friend_conversation is unavailable")
            persona_store = _persona_store_for(services)
            conv = conv_app.ensure_friend_conversation(principal.user_id)
            persona = persona_store.sync_from_disk_if_modified(principal.user_id)
            conv_id = str(conv.get("conversation_id") or "") if isinstance(conv, Mapping) else ""
            _sync_primary_pulse_from_friend(
                services,
                principal.user_id,
                conversation_id=conv_id or None,
            )
            soul_path = str(persona_store.soul_file_path(principal.user_id))
            persona_dict = {**persona.to_dict(), "soul_markdown_path": soul_path}
            conv_dict = dict(conv) if isinstance(conv, Mapping) else {}
            return {**conv_dict, "conversation": conv, "persona": persona_dict}

        result = await run_in_threadpool(_ensure)
        return JSONResponse(result, status_code=200, headers=_DEPRECATION_HEADERS)

    def _serialize_friend_memories(raw_memories: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
        items: list[dict[str, object]] = []
        for entry in raw_memories:
            fact = str(entry.get("fact") or entry.get("content") or "")
            salience = float(entry.get("salience") if entry.get("salience") is not None else 0.5)
            items.append(
                {
                    **dict(entry),
                    "id": str(entry.get("id") or entry.get("memory_id") or ""),
                    "memory_id": str(entry.get("id") or entry.get("memory_id") or ""),
                    "kind": str(entry.get("kind") or "episodic"),
                    "fact": fact,
                    "content": fact,
                    "salience": salience,
                    "importance": salience,
                    "emotion_tag": entry.get("emotion_tag"),
                    "created_at": str(entry.get("updated_at") or entry.get("created_at") or ""),
                }
            )
        return items

    @app.get("/v1/friend/persona")
    async def get_friend_persona(request: Request) -> JSONResponse:
        def _load() -> dict[str, object]:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="friend.read",
                resource_id=None,
                purpose="friend.persona.read",
            )
            _sync_primary_pulse_from_friend(services, principal.user_id)
            persona_store = _persona_store_for(services)
            memory_store = _memory_store_for(services, principal.user_id)
            persona = persona_store.sync_from_disk_if_modified(principal.user_id)
            soul_path = str(persona_store.soul_file_path(principal.user_id))
            persona_dict = {**persona.to_dict(), "soul_markdown_path": soul_path}
            memories = _serialize_friend_memories(memory_store.list_friend_memories(limit=50))
            return {**persona_dict, "persona": persona_dict, "memories": memories}

        result = await run_in_threadpool(_load)
        return JSONResponse(result, status_code=200, headers=_DEPRECATION_HEADERS)

    @app.post("/v1/friend/soul/sync")
    async def sync_friend_soul(request: Request) -> JSONResponse:
        def _sync() -> dict[str, object]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="friend.interact",
                resource_id=None,
                purpose="friend.persona.sync",
            )
            persona_store = _persona_store_for(services)
            persona = persona_store.sync_from_disk_if_modified(principal.user_id)
            _sync_primary_pulse_from_friend(services, principal.user_id, persona=persona)
            soul_path = str(persona_store.soul_file_path(principal.user_id))
            persona_dict = {**persona.to_dict(), "soul_markdown_path": soul_path}
            return {**persona_dict, "persona": persona_dict}

        result = await run_in_threadpool(_sync)
        return JSONResponse(result, status_code=200, headers=_DEPRECATION_HEADERS)

    @app.get("/v1/friend/memories")
    async def list_friend_memories(request: Request) -> JSONResponse:
        def _list_memories() -> dict[str, object]:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="friend.read",
                resource_id=None,
                purpose="friend.memories.list",
            )
            memory_store = _memory_store_for(services, principal.user_id)
            raw = memory_store.list_friend_memories(limit=50)
            items = _serialize_friend_memories(raw)
            return {"items": items, "memories": items}

        return JSONResponse(
            await run_in_threadpool(_list_memories),
            status_code=200,
            headers=_DEPRECATION_HEADERS,
        )

    @app.put("/v1/friend/persona")
    async def update_friend_persona(
        payload: UpdateFriendPersonaRequest,
        request: Request,
    ) -> JSONResponse:
        def _update() -> dict[str, object]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="friend.interact",
                resource_id=None,
                purpose="friend.persona.update",
            )
            traits = _normalize_traits_payload(payload.traits)
            bond_stage = _normalize_bond_stage(payload.bond_stage)
            style_notes = _normalize_style_notes(payload.style_notes)
            mood = payload.current_mood
            if mood is not None:
                cleaned_mood = str(mood).strip()
                if not cleaned_mood:
                    raise ApplicationValidationError("current_mood cannot be blank")
                try:
                    validate_style_note(cleaned_mood)
                except ValueError as exc:
                    raise ApplicationValidationError(str(exc)) from exc
                mood = cleaned_mood

            display_name = None
            if payload.display_name is not None:
                try:
                    display_name = validate_display_name(payload.display_name)
                except ValueError as exc:
                    raise ApplicationValidationError(str(exc)) from exc
            user_nickname = None
            if payload.user_nickname is not None:
                try:
                    user_nickname = validate_display_name(payload.user_nickname, allow_blank=True)
                except ValueError as exc:
                    raise ApplicationValidationError(str(exc)) from exc
            orb_theme = None
            if payload.orb_theme is not None:
                orb_theme = payload.orb_theme.strip().lower()
                if orb_theme not in VALID_ORB_THEMES:
                    raise ApplicationValidationError(f"unsupported orb_theme: {payload.orb_theme!r}")

            persona_store = _persona_store_for(services)
            conv_app = getattr(services, "conversation_application", None)
            try:
                updated = persona_store.update_persona(
                    principal.user_id,
                    traits=traits,
                    style_notes=style_notes,
                    current_mood=mood,
                    bond_stage=bond_stage,
                    affinity_score=payload.affinity_score,
                    display_name=display_name,
                    user_nickname=user_nickname,
                    orb_theme=orb_theme,
                )
            except ValueError as exc:
                raise ApplicationValidationError(str(exc)) from exc
            _sync_primary_pulse_from_friend(
                services,
                principal.user_id,
                persona=updated,
                sync_soul=True,
            )
            if display_name is not None and conv_app is not None and hasattr(conv_app, "ensure_friend_conversation"):
                # The pinned conversation carries the companion's name, so the
                # sidebar and the chat header follow a rename without a reload.
                try:
                    conv = conv_app.ensure_friend_conversation(principal.user_id)
                    conv_id = str(conv.get("conversation_id") or "") if isinstance(conv, Mapping) else ""
                    if conv_id and str(conv.get("title") or "") != display_name and hasattr(conv_app, "rename"):
                        conv_app.rename(conv_id, principal.user_id, display_name)
                except Exception:
                    pass
            soul_path = str(persona_store.soul_file_path(principal.user_id))
            updated_dict = {**updated.to_dict(), "soul_markdown_path": soul_path}
            return {**updated_dict, "persona": updated_dict}

        result = await run_in_threadpool(_update)
        return JSONResponse(result, status_code=200, headers=_DEPRECATION_HEADERS)

    @app.delete("/v1/friend/memories/{memory_id}")
    async def delete_friend_memory(memory_id: str, request: Request) -> JSONResponse:
        def _delete_memory() -> dict[str, object]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="friend.interact",
                resource_id=memory_id,
                purpose="friend.memory.delete",
            )
            clean_id = str(memory_id or "").strip()
            if not clean_id or len(clean_id) > 128:
                raise ApplicationNotFoundError(memory_id)
            memory_store = _memory_store_for(services, principal.user_id)
            deleted = memory_store.forget(clean_id)
            if not deleted:
                raise ApplicationNotFoundError(clean_id)
            return {"memory_id": clean_id, "deleted": True}

        return JSONResponse(
            await run_in_threadpool(_delete_memory),
            status_code=200,
            headers=_DEPRECATION_HEADERS,
        )


__all__ = ["UpdateFriendPersonaRequest", "engine_from_services", "register_friend_routes"]
