"""REST routes for Orin Pulse (/v1/pulses/* — 18 routes)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
import logging
from typing import Any, Literal
from uuid import uuid4

from fastapi import BackgroundTasks, FastAPI, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.engine import Engine

from agentos.conversations.chat import PostgresChatStore
from agentos.i18n.language import resolve_effective_response_language
from agentos.i18n.store import UserLanguageStore
from agentos.memory.friend_persona import VALID_ORB_THEMES, FriendPersonaStore
from agentos.persistence.postgres.agent_memory import PostgresAgentMemoryStore
from agentos.pulse.action_resolver import (
    PulseActionConflictError,
    PulseActionResolver,
    apply_snooze,
    approve_and_dispatch_initiative,
    needs_orchestration_on_approve,
)
from agentos.pulse.engine import PulseEngine
from agentos.pulse.feedback import PulseFeedbackService
from agentos.pulse.models import (
    FEED_TAB_KINDS,
    IDEAS_TAB_KINDS,
    PulseConflictError,
    PulseInstance,
    PulseNotFoundError,
    PulsePrimaryDeleteError,
    PulseTaintBlockedError,
    PulseValidationError,
    default_feed_instructions_for_language,
)
from agentos.pulse.soul_sync import (
    MIN_CANDOR,
    PulseSoulSync,
    parse_soul_markdown,
    patch_frontmatter_candor,
)
from agentos.pulse.store import PulseStore
from agentos.pulse.templates import list_templates

_LOGGER = logging.getLogger("agentos.api.pulse_routes")
_TERMINAL_INITIATIVE_STATES = frozenset({"rejected", "cancelled", "failed", "approved"})
_NON_ORCHESTRATED_KINDS = frozenset({"daily_digest", "objective_suggestion"})


def _needs_orchestration_on_approve(initiative: Any) -> bool:
    return needs_orchestration_on_approve(initiative)


class CreatePulseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, max_length=80)
    slug: str | None = Field(default=None, max_length=64)
    template_id: str | None = Field(default=None, max_length=48)
    from_prompt: str | None = Field(default=None, max_length=1000)
    role_summary: str | None = Field(default=None, max_length=280)
    response_language: str | None = Field(default=None, max_length=32)
    user_nickname: str | None = Field(default=None, max_length=80)
    autonomy_level: int | None = Field(default=None, ge=0, le=4)
    mascot_family: str | None = Field(default=None, max_length=24)
    mascot_preset: str | None = Field(default=None, max_length=48)
    mascot_config: dict[str, Any] | None = None
    traits: dict[str, float] | None = None
    scoped_project_ids: list[str] = Field(default_factory=list)
    daily_token_budget: int | None = Field(default=None, ge=0)
    check_interval_minutes: int | None = Field(default=None, ge=15)
    deep_reflect_hours: int | None = Field(default=None, ge=1)
    quiet_hours: dict[str, Any] | None = None
    reflection_provider: str | None = Field(default=None, max_length=64)
    reflection_model_id: str | None = Field(default=None, max_length=128)


class UpdatePulseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, max_length=80)
    user_nickname: str | None = Field(default=None, max_length=80)
    response_language: str | None = Field(default=None, max_length=32)
    role_summary: str | None = Field(default=None, max_length=280)
    status: str | None = Field(default=None, max_length=24)
    autonomy_level: int | None = Field(default=None, ge=0, le=4)
    session_permission_mode: Literal["full_autonomy", "accept_edits", "ask_permissions", "plan_mode"] | None = None
    mascot_family: str | None = Field(default=None, max_length=24)
    mascot_preset: str | None = Field(default=None, max_length=48)
    mascot_config: dict[str, Any] | None = None
    traits: dict[str, float] | None = None
    bond_stage: str | None = Field(default=None, max_length=32)
    affinity_score: float | None = Field(default=None, ge=0.0, le=100.0)
    current_mood: str | None = Field(default=None, max_length=32)
    style_notes: list[str] | None = None
    scoped_project_ids: list[str] | None = None
    reflection_provider: str | None = Field(default=None, max_length=64)
    reflection_model_id: str | None = Field(default=None, max_length=128)
    daily_token_budget: int | None = Field(default=None, ge=0)
    check_interval_minutes: int | None = Field(default=None, ge=15)
    deep_reflect_hours: int | None = Field(default=None, ge=1)
    quiet_hours: dict[str, Any] | None = None


class CreateObjectiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pulse_id: str | None = Field(default=None, max_length=64)
    title: str = Field(..., min_length=1, max_length=160)
    description: str = Field(default="", max_length=4000)
    project_id: str | None = Field(default=None, max_length=128)
    priority: str = Field(default="normal", max_length=24)
    horizon: str = Field(default="mid_term", max_length=24)
    autonomy_override: int | None = Field(default=None, ge=0, le=4)
    target_date: datetime | None = None
    category: str = Field(default="custom", max_length=32)
    cadence_minutes: int | None = Field(default=None, ge=15, le=43200)
    tracking_config: dict[str, Any] | None = None
    last_check_summary: str | None = Field(default=None, max_length=500)


class UpdateObjectiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=160)
    description: str | None = Field(default=None, max_length=4000)
    project_id: str | None = Field(default=None, max_length=128)
    status: str | None = Field(default=None, max_length=24)
    priority: str | None = Field(default=None, max_length=24)
    horizon: str | None = Field(default=None, max_length=24)
    autonomy_override: int | None = Field(default=None, ge=0, le=4)
    target_date: datetime | None = None
    confirm: bool | None = None
    category: str | None = Field(default=None, max_length=32)
    cadence_minutes: int | None = Field(default=None, ge=15, le=43200)
    tracking_config: dict[str, Any] | None = None
    last_check_summary: str | None = Field(default=None, max_length=500)


class UpdateFeedInstructionsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    feed_instructions: str | None = Field(default=None, max_length=2000)
    dismissed: bool | None = None


class ResolveProactiveActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: str = Field(..., min_length=1, max_length=255)
    group_id: str = Field(..., min_length=1, max_length=64)
    option_id: str = Field(..., min_length=1, max_length=64)
    resolved_via: Literal["web", "desktop", "android", "mobile", "discord", "api"] = "mobile"


class InitiativeDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject", "snooze", "cancel", "feedback"]
    resolved_via: Literal["web", "desktop", "android", "mobile", "discord", "api"] = "web"
    snooze_minutes: int | None = Field(default=None, ge=5, le=43_200)
    snoozed_until: datetime | None = None
    signal_kind: str | None = Field(default=None, max_length=32)
    note: str | None = Field(default=None, max_length=1000)
    dispatch: bool = True


class ReflectNowRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deep: bool = False


class UpdatePulseSoulRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(..., min_length=1, max_length=32000)


def _pulse_error(status: int, category: str, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={
            "error": {
                "code": code,
                "category": category,
                "message": message,
                "message_key": code,
                "correlation_id": f"corr_{uuid4().hex}",
                "retryable": False,
            }
        },
    )


def _engine_for(services: Any) -> Engine:
    for candidate in (
        getattr(getattr(services, "pulse_store", None), "_engine", None),
        getattr(getattr(services, "pulse_engine", None), "_engine", None),
        getattr(services, "engine", None),
        getattr(getattr(services, "conversation_application", None), "_engine", None),
        getattr(getattr(getattr(services, "conversation_application", None), "store", None), "_engine", None),
        getattr(getattr(services, "projects", None), "_engine", None),
        getattr(getattr(services, "events", None), "_engine", None),
    ):
        if candidate is not None:
            return candidate
    raise RuntimeError("pulse database engine is unavailable")


def _profile_files_flag(services: Any) -> bool:
    return bool(getattr(getattr(services, "capabilities", None), "profile_files", False))


def _pulse_store_for(services: Any) -> PulseStore:
    store = getattr(services, "pulse_store", None)
    if store is not None:
        return store
    created = PulseStore(_engine_for(services))
    services.pulse_store = created
    return created


def _soul_sync_for(services: Any) -> PulseSoulSync:
    sync = getattr(services, "pulse_soul_sync", None)
    if sync is not None:
        return sync
    created = PulseSoulSync(profile_files=_profile_files_flag(services))
    services.pulse_soul_sync = created
    return created


def _pulse_engine_for(services: Any) -> PulseEngine:
    eng = getattr(services, "pulse_engine", None)
    if eng is not None:
        return eng
    created = PulseEngine(
        _engine_for(services),
        store=_pulse_store_for(services),
        soul_sync=_soul_sync_for(services),
        profile_files=_profile_files_flag(services),
        sandbox_manager=getattr(services, "sandbox_manager", None),
        notification_router=getattr(services, "notification_router", None),
    )
    services.pulse_engine = created
    return created


def _memory_store_for(services: Any, user_id: str) -> PostgresAgentMemoryStore:
    factory = getattr(services, "friend_memory_factory", None)
    if callable(factory):
        return factory(user_id)
    return PostgresAgentMemoryStore(_engine_for(services), user_id=user_id)


def _serialize_pulse_memories(
    raw_memories: Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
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


def _sync_friend_persona_from_primary_pulse(
    services: Any,
    user_id: str,
    pulse: PulseInstance,
) -> None:
    if not pulse.is_primary:
        return
    try:
        persona_store = getattr(services, "friend_persona", None)
        if persona_store is None:
            persona_store = FriendPersonaStore(_engine_for(services))
        orb_theme: str | None = None
        if isinstance(pulse.mascot_config, Mapping):
            raw_orb = pulse.mascot_config.get("legacy_orb_theme") or pulse.mascot_config.get("palette")
            if isinstance(raw_orb, str):
                cleaned_orb = raw_orb.strip().lower()
                if cleaned_orb in VALID_ORB_THEMES:
                    orb_theme = cleaned_orb
        persona_store.update_persona(
            user_id,
            traits=pulse.traits,
            style_notes=list(pulse.style_notes),
            current_mood=pulse.current_mood,
            bond_stage=pulse.bond_stage,
            affinity_score=pulse.affinity_score,
            display_name=pulse.display_name,
            user_nickname=pulse.user_nickname or "",
            orb_theme=orb_theme,
        )
    except Exception:
        # Best-effort propagation to legacy FriendPersonaStore.
        pass


def _serialize_pulse(
    instance: PulseInstance,
    *,
    user_preferred_language: str,
    soul_sync: PulseSoulSync,
) -> dict[str, Any]:
    effective_lang, auto_match = resolve_effective_response_language(
        pulse_language=instance.response_language,
        user_preferred_language=user_preferred_language,
        background=False,
    )
    soul_path = soul_sync.soul_path(instance.user_id, instance.slug, migrate_legacy=False)
    data = instance.to_dict()
    data["effective_response_language"] = effective_lang
    data["response_language_auto_match"] = auto_match
    data["soul_markdown_path"] = str(soul_path)
    return data


def register_pulse_routes(app: FastAPI, services: Any, principal_for: Any) -> None:
    """Register all 18 ``/v1/pulses/*`` endpoints with strict FastAPI static-before-parameter order."""

    @app.exception_handler(PulseNotFoundError)
    async def _handle_pulse_not_found(_: Request, exc: PulseNotFoundError) -> JSONResponse:
        return _pulse_error(404, "NOT_FOUND", "resource_not_found", str(exc))

    @app.exception_handler(PulsePrimaryDeleteError)
    async def _handle_pulse_primary_delete(_: Request, exc: PulsePrimaryDeleteError) -> JSONResponse:
        return _pulse_error(409, "CONFLICT", "pulse_primary_cannot_be_deleted", str(exc))

    @app.exception_handler(PulseActionConflictError)
    async def _handle_pulse_action_conflict(_: Request, exc: PulseActionConflictError) -> JSONResponse:
        content: dict[str, Any] = {
            "code": exc.code,
            "error": {
                "code": exc.code,
                "category": "CONFLICT",
                "message": str(exc),
                "message_key": exc.code,
                "correlation_id": f"corr_{uuid4().hex}",
                "retryable": exc.code == "action_in_progress",
            },
        }
        if exc.resolved_option_id is not None:
            content["resolved_option_id"] = exc.resolved_option_id
            content["error"]["resolved_option_id"] = exc.resolved_option_id
        return JSONResponse(status_code=409, content=content)

    @app.exception_handler(PulseConflictError)
    async def _handle_pulse_conflict(_: Request, exc: PulseConflictError) -> JSONResponse:
        return _pulse_error(409, "CONFLICT", "pulse_conflict", str(exc))

    @app.exception_handler(PulseValidationError)
    async def _handle_pulse_validation(_: Request, exc: PulseValidationError) -> JSONResponse:
        return _pulse_error(422, "VALIDATION", "invalid_request", str(exc))

    @app.exception_handler(PulseTaintBlockedError)
    async def _handle_pulse_taint(_: Request, exc: PulseTaintBlockedError) -> JSONResponse:
        return _pulse_error(403, "AUTHORIZATION", "pulse_taint_blocked", str(exc))

    # ------------------------------------------------------------------
    # 1. GET /v1/pulses
    # ------------------------------------------------------------------

    @app.get("/v1/pulses")
    async def list_pulses(
        request: Request,
        include_templates: bool = False,
    ) -> JSONResponse:
        def _list() -> dict[str, Any]:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="pulse.read",
                resource_id=None,
                purpose="pulse.list",
            )
            store = _pulse_store_for(services)
            soul_sync = _soul_sync_for(services)
            store.ensure_primary(principal.user_id)
            pulses = store.list_pulses(principal.user_id)
            lang_prefs = UserLanguageStore(_engine_for(services)).get(principal.user_id)
            serialized = [
                _serialize_pulse(
                    p,
                    user_preferred_language=lang_prefs.preferred_language,
                    soul_sync=soul_sync,
                )
                for p in pulses
            ]
            body: dict[str, Any] = {
                "items": serialized,
                "pulses": serialized,
                "user_preferred_language": lang_prefs.preferred_language,
                "ui_locale": lang_prefs.ui_locale,
            }
            if include_templates:
                body["templates"] = [t.to_dict() for t in list_templates()]
            return body

        return JSONResponse(await run_in_threadpool(_list), status_code=200)

    # ------------------------------------------------------------------
    # 2. POST /v1/pulses
    # ------------------------------------------------------------------

    @app.post("/v1/pulses", status_code=201)
    async def create_pulse(payload: CreatePulseRequest, request: Request) -> JSONResponse:
        def _create() -> dict[str, Any]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="pulse.create",
                resource_id=None,
                purpose="pulse.create",
            )
            if payload.autonomy_level is not None and payload.autonomy_level >= 3:
                services.security.authorize(
                    principal,
                    action="pulse.autonomy.elevate",
                    resource_id=None,
                    purpose="pulse.autonomy.elevate",
                )
            store = _pulse_store_for(services)
            soul_sync = _soul_sync_for(services)
            store.ensure_primary(principal.user_id)
            created = store.create_extra_pulse(
                principal.user_id,
                display_name=payload.display_name,
                slug=payload.slug,
                template_id=payload.template_id,
                from_prompt=payload.from_prompt,
                role_summary=payload.role_summary,
                response_language=payload.response_language,
                user_nickname=payload.user_nickname,
                autonomy_level=payload.autonomy_level,
                mascot_family=payload.mascot_family,
                mascot_preset=payload.mascot_preset,
                mascot_config=payload.mascot_config,
                traits=payload.traits,
                scoped_project_ids=payload.scoped_project_ids,
                daily_token_budget=payload.daily_token_budget,
                check_interval_minutes=payload.check_interval_minutes,
                deep_reflect_hours=payload.deep_reflect_hours,
                quiet_hours=payload.quiet_hours,
                reflection_provider=payload.reflection_provider,
                reflection_model_id=payload.reflection_model_id,
            )
            sha = soul_sync.write_soul(created)
            created = store.update_pulse(principal.user_id, created.pulse_id, soul_sha256=sha)
            lang_prefs = UserLanguageStore(_engine_for(services)).get(principal.user_id)
            serialized = _serialize_pulse(
                created,
                user_preferred_language=lang_prefs.preferred_language,
                soul_sync=soul_sync,
            )
            return {**serialized, "pulse": serialized}

        return JSONResponse(await run_in_threadpool(_create), status_code=201)

    # ------------------------------------------------------------------
    # 3. GET /v1/pulses/templates  (static — MUST precede /{pulse_id})
    # ------------------------------------------------------------------

    @app.get("/v1/pulses/templates")
    async def list_pulse_templates(request: Request) -> JSONResponse:
        def _templates() -> dict[str, Any]:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="pulse.read",
                resource_id=None,
                purpose="pulse.templates",
            )
            items = [t.to_dict() for t in list_templates()]
            return {"items": items, "templates": items}

        return JSONResponse(await run_in_threadpool(_templates), status_code=200)

    # ------------------------------------------------------------------
    # 4. GET /v1/pulses/feed  (static — MUST precede /{pulse_id})
    # ------------------------------------------------------------------

    @app.get("/v1/pulses/feed")
    async def list_pulse_feed(
        request: Request,
        pulse_id: str | None = None,
        state: str | None = None,
        project_id: str | None = None,
        tab: Literal["all", "feed", "ideas"] | None = None,
        kinds: str | None = None,
        cursor: str | None = None,
        limit: int = Query(default=20, ge=1, le=100),
    ) -> JSONResponse:
        def _feed() -> dict[str, Any]:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="pulse.read",
                resource_id=pulse_id,
                purpose="pulse.feed",
            )
            store = _pulse_store_for(services)
            resolved_kinds: tuple[str, ...] | None = None
            if kinds is not None and kinds.strip():
                resolved_kinds = tuple(k.strip() for k in kinds.split(",") if k.strip())
            elif tab == "feed":
                resolved_kinds = FEED_TAB_KINDS
            elif tab == "ideas":
                resolved_kinds = IDEAS_TAB_KINDS
            items, next_cursor = store.list_feed(
                principal.user_id,
                pulse_id=pulse_id,
                state=state,
                project_id=project_id,
                kinds=resolved_kinds,
                cursor=cursor,
                limit=limit,
            )
            return {
                "items": [item.to_dict() for item in items],
                "next_cursor": next_cursor,
            }

        return JSONResponse(await run_in_threadpool(_feed), status_code=200)

    # ------------------------------------------------------------------
    # 5. GET /v1/pulses/objectives  (static — MUST precede /{pulse_id})
    # ------------------------------------------------------------------

    @app.get("/v1/pulses/objectives")
    async def list_pulse_objectives(
        request: Request,
        pulse_id: str | None = None,
        status: str | None = None,
        project_id: str | None = None,
    ) -> JSONResponse:
        def _list_objs() -> dict[str, Any]:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="pulse.read",
                resource_id=pulse_id,
                purpose="pulse.objectives.list",
            )
            store = _pulse_store_for(services)
            items = [
                obj.to_dict()
                for obj in store.list_objectives(
                    principal.user_id,
                    pulse_id=pulse_id,
                    status=status,
                    project_id=project_id,
                )
            ]
            return {"items": items, "objectives": items}

        return JSONResponse(await run_in_threadpool(_list_objs), status_code=200)

    # ------------------------------------------------------------------
    # 6. POST /v1/pulses/objectives  (static — MUST precede /{pulse_id})
    # ------------------------------------------------------------------

    @app.post("/v1/pulses/objectives", status_code=201)
    async def create_pulse_objective(
        payload: CreateObjectiveRequest,
        request: Request,
    ) -> JSONResponse:
        def _create_obj() -> dict[str, Any]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="pulse.interact",
                resource_id=payload.pulse_id,
                purpose="pulse.objective.create",
            )
            if payload.autonomy_override is not None and payload.autonomy_override >= 3:
                services.security.authorize(
                    principal,
                    action="pulse.autonomy.elevate",
                    resource_id=payload.pulse_id,
                    purpose="pulse.autonomy.elevate",
                )
            store = _pulse_store_for(services)
            target_pulse_id = payload.pulse_id or store.ensure_primary(principal.user_id).pulse_id
            created = store.create_objective(
                principal.user_id,
                target_pulse_id,
                title=payload.title,
                description=payload.description,
                project_id=payload.project_id,
                source_kind="declared",
                status="active",
                priority=payload.priority,
                horizon=payload.horizon,
                autonomy_override=payload.autonomy_override,
                target_date=payload.target_date,
                category=payload.category,
                cadence_minutes=payload.cadence_minutes,
                tracking_config=payload.tracking_config,
                last_check_summary=payload.last_check_summary,
            )
            store.emit_event(
                principal.user_id,
                created.pulse_id,
                "pulse.objective.updated",
                {
                    "objective_id": created.objective_id,
                    "action": "created",
                    "status": created.status,
                    "priority": created.priority,
                },
            )
            data = created.to_dict()
            return {**data, "objective": data}

        return JSONResponse(await run_in_threadpool(_create_obj), status_code=201)

    # ------------------------------------------------------------------
    # 7. PATCH /v1/pulses/objectives/{objective_id}  (MUST precede /{pulse_id})
    # ------------------------------------------------------------------

    @app.patch("/v1/pulses/objectives/{objective_id}")
    async def update_pulse_objective(
        objective_id: str,
        payload: UpdateObjectiveRequest,
        request: Request,
    ) -> JSONResponse:
        def _update_obj() -> dict[str, Any]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="pulse.interact",
                resource_id=objective_id,
                purpose="pulse.objective.update",
            )
            fields_set = payload.model_fields_set
            if (
                "autonomy_override" in fields_set
                and payload.autonomy_override is not None
                and payload.autonomy_override >= 3
            ):
                services.security.authorize(
                    principal,
                    action="pulse.autonomy.elevate",
                    resource_id=objective_id,
                    purpose="pulse.autonomy.elevate",
                )
            store = _pulse_store_for(services)
            # Enforce ownership (404 if foreign or non-existent).
            store.get_objective(principal.user_id, objective_id)

            kwargs: dict[str, Any] = {}
            for field_name in (
                "title",
                "description",
                "project_id",
                "status",
                "priority",
                "horizon",
                "autonomy_override",
                "target_date",
                "category",
                "cadence_minutes",
                "tracking_config",
                "last_check_summary",
            ):
                if field_name in fields_set:
                    kwargs[field_name] = getattr(payload, field_name)
            if payload.confirm is True and "status" not in kwargs:
                kwargs["status"] = "active"

            updated = store.update_objective(principal.user_id, objective_id, **kwargs)
            store.emit_event(
                principal.user_id,
                updated.pulse_id,
                "pulse.objective.updated",
                {
                    "objective_id": updated.objective_id,
                    "status": updated.status,
                    "priority": updated.priority,
                },
            )
            data = updated.to_dict()
            return {**data, "objective": data}

        return JSONResponse(await run_in_threadpool(_update_obj), status_code=200)

    # ------------------------------------------------------------------
    # 7b. DELETE /v1/pulses/objectives/{objective_id}  (MUST precede /{pulse_id})
    # ------------------------------------------------------------------

    @app.delete("/v1/pulses/objectives/{objective_id}")
    async def delete_pulse_objective(
        objective_id: str,
        request: Request,
    ) -> JSONResponse:
        def _delete_obj() -> dict[str, Any]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="pulse.interact",
                resource_id=objective_id,
                purpose="pulse.objective.delete",
            )
            store = _pulse_store_for(services)
            deleted = store.delete_objective(principal.user_id, objective_id)
            return {"objective_id": objective_id, "deleted": deleted}

        return JSONResponse(await run_in_threadpool(_delete_obj), status_code=200)

    # ------------------------------------------------------------------
    # 7c. POST /v1/pulses/objectives/{objective_id}/check-now  (MUST precede /{pulse_id})
    # ------------------------------------------------------------------

    @app.post("/v1/pulses/objectives/{objective_id}/check-now")
    async def check_pulse_objective_now(
        objective_id: str,
        request: Request,
    ) -> JSONResponse:
        def _check_now() -> dict[str, Any]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="pulse.interact",
                resource_id=objective_id,
                purpose="pulse.objective.check",
            )
            engine_svc = _pulse_engine_for(services)
            return engine_svc.check_objective_now(principal.user_id, objective_id)

        return JSONResponse(await run_in_threadpool(_check_now), status_code=200)

    # ------------------------------------------------------------------
    # 8. POST /v1/pulses/initiatives/{initiative_id}/decision  (MUST precede /{pulse_id})
    # ------------------------------------------------------------------

    @app.post("/v1/pulses/initiatives/{initiative_id}/decision")
    async def decide_pulse_initiative(
        initiative_id: str,
        payload: InitiativeDecisionRequest,
        request: Request,
        background_tasks: BackgroundTasks,
    ) -> JSONResponse:
        def _decide() -> tuple[dict[str, Any], tuple[Any, str, Any, Any, str, str, datetime] | None]:
            principal = principal_for(request, mutable=True)
            if payload.decision == "approve":
                services.security.authorize(
                    principal,
                    action="pulse.approve",
                    resource_id=initiative_id,
                    purpose="pulse.approve",
                )
            else:
                services.security.authorize(
                    principal,
                    action="pulse.interact",
                    resource_id=initiative_id,
                    purpose=f"pulse.{payload.decision}",
                )

            store = _pulse_store_for(services)
            initiative = store.get_initiative(principal.user_id, initiative_id)
            pulse = store.get_pulse(principal.user_id, initiative.pulse_id)
            now = datetime.now(UTC)
            dispatched = False
            snooze_dismissed = False

            if payload.decision == "approve":
                pulse_engine = _pulse_engine_for(services)
                orchestrator = getattr(pulse_engine, "_orchestrator", None)
                updated, _exec_status, dispatched = approve_and_dispatch_initiative(
                    store,
                    orchestrator,
                    principal.user_id,
                    pulse,
                    initiative_id,
                    resolved_via=payload.resolved_via,
                    dispatch=payload.dispatch,
                    now=now,
                )
            elif payload.decision == "snooze":
                updated, snooze_plan = apply_snooze(
                    store,
                    principal.user_id,
                    initiative_id,
                    now=now,
                    requested_minutes=payload.snooze_minutes,
                    requested_until=payload.snoozed_until,
                    resolved_via=payload.resolved_via,
                )
                if updated is None:
                    raise PulseConflictError(
                        "Initiative is already in a terminal state and cannot be snoozed."
                    )
                snooze_dismissed = snooze_plan.dismiss
            elif payload.decision == "reject":
                updated = store.transition_initiative_state(
                    principal.user_id,
                    initiative_id,
                    expected_states=("evaluating", "running", "awaiting_approval", "ready", "snoozed"),
                    new_state="rejected",
                    resolved_via=payload.resolved_via,
                    resolved_at=now,
                )
                if updated is None:
                    raise PulseConflictError(
                        "Initiative is already in a terminal state and cannot be rejected."
                    )
            elif payload.decision == "cancel":
                updated = store.transition_initiative_state(
                    principal.user_id,
                    initiative_id,
                    expected_states=("evaluating", "running", "awaiting_approval", "ready", "snoozed"),
                    new_state="cancelled",
                    resolved_via=payload.resolved_via,
                    resolved_at=now,
                )
                if updated is None:
                    raise PulseConflictError(
                        "Initiative is already in a terminal state and cannot be cancelled."
                    )
            else:
                updated = initiative

            signal_kind = (
                (payload.signal_kind or "helpful")
                if payload.decision == "feedback"
                else (payload.signal_kind or payload.decision)
            )
            feedback_svc = PulseFeedbackService(_engine_for(services))
            signal = feedback_svc.record_feedback(
                principal.user_id,
                initiative.pulse_id,
                signal_kind,
                initiative_id=initiative.initiative_id,
                topic_tags=initiative.topic_tags,
                note=payload.note,
                now=now,
            )

            pending_side_effects: tuple[Any, str, Any, Any, str, str, datetime] | None = None
            if payload.decision == "feedback":
                store.emit_event(
                    principal.user_id,
                    initiative.pulse_id,
                    "pulse.initiative.updated",
                    {
                        "initiative_id": updated.initiative_id,
                        "decision": "feedback",
                        "signal_kind": signal.signal_kind,
                        "state": updated.state,
                    },
                )
            else:
                effective_decision = "cancel" if snooze_dismissed else payload.decision
                store.emit_event(
                    principal.user_id,
                    initiative.pulse_id,
                    "pulse.initiative.resolved",
                    {
                        "initiative_id": updated.initiative_id,
                        "decision": effective_decision,
                        "state": updated.state,
                        "resolved_via": updated.resolved_via,
                        "tainted": updated.tainted,
                        "dispatched": dispatched,
                    },
                )
                resolved_via = updated.resolved_via or payload.resolved_via
                notification_router = getattr(services, "notification_router", None)
                if notification_router is not None:
                    try:
                        notification_router.on_initiative_resolved(
                            principal.user_id,
                            pulse,
                            updated,
                            decision=effective_decision,
                            resolved_via=resolved_via,
                            resolved_at=now,
                            emit_event=False,
                            dispatch_external=False,
                        )
                    except Exception:
                        _LOGGER.warning(
                            "NotificationRouter DB sync failed for initiative=%s",
                            updated.initiative_id,
                            exc_info=True,
                        )
                    pending_side_effects = (
                        notification_router,
                        principal.user_id,
                        pulse,
                        updated,
                        effective_decision,
                        resolved_via,
                        now,
                    )
                else:
                    try:
                        store.emit_event(
                            principal.user_id,
                            initiative.pulse_id,
                            "notification.dismiss",
                            {
                                "initiative_id": updated.initiative_id,
                                "pulse_id": initiative.pulse_id,
                                "decision": payload.decision,
                                "resolved_via": resolved_via,
                                "resolved_at": now.isoformat(),
                            },
                            created_at=now,
                        )
                    except Exception:
                        pass

            return (
                {
                    "initiative": updated.to_dict(),
                    "decision": payload.decision,
                    "feedback": signal.to_dict(),
                    "dispatched": dispatched,
                },
                pending_side_effects,
            )

        body, side_effects = await run_in_threadpool(_decide)
        if side_effects is not None:
            router_ref, uid, pulse_obj, updated_obj, dec, rvia, rts = side_effects

            def _dispatch_bg() -> None:
                try:
                    router_ref.dispatch_resolution_side_effects(
                        uid,
                        pulse_obj,
                        updated_obj,
                        decision=dec,
                        resolved_via=rvia,
                        resolved_at=rts,
                    )
                except Exception:
                    _LOGGER.warning(
                        "Background resolution side effects failed for initiative=%s",
                        updated_obj.initiative_id,
                        exc_info=True,
                    )

            background_tasks.add_task(_dispatch_bg)
        return JSONResponse(body, status_code=200)

    # ------------------------------------------------------------------
    # 9. GET /v1/pulses/{pulse_id}
    # ------------------------------------------------------------------

    @app.get("/v1/pulses/{pulse_id}")
    async def get_pulse(
        pulse_id: str,
        request: Request,
        include_audit: bool = False,
        audit_limit: int = Query(default=20, ge=1, le=200),
    ) -> JSONResponse:
        def _get() -> dict[str, Any]:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="pulse.read",
                resource_id=pulse_id,
                purpose="pulse.get",
            )
            store = _pulse_store_for(services)
            soul_sync = _soul_sync_for(services)
            pulse = store.get_pulse(principal.user_id, pulse_id)
            counted = next(
                (item for item in store.list_pulses(principal.user_id) if item.pulse_id == pulse_id),
                pulse,
            )
            lang_prefs = UserLanguageStore(_engine_for(services)).get(principal.user_id)
            serialized = _serialize_pulse(
                counted,
                user_preferred_language=lang_prefs.preferred_language,
                soul_sync=soul_sync,
            )
            soul_path = soul_sync.soul_path(principal.user_id, counted.slug, migrate_legacy=False)
            active_objectives = store.list_objectives(
                principal.user_id,
                pulse_id=pulse_id,
                status="active",
            )
            remaining = store.remaining_daily_tokens(principal.user_id, pulse_id)
            body: dict[str, Any] = {
                **serialized,
                "pulse": serialized,
                "mascot": {
                    "family": counted.mascot_family,
                    "preset": counted.mascot_preset,
                    "config": dict(counted.mascot_config),
                },
                "soul_sync": {
                    "path": str(soul_path),
                    "exists": soul_path.exists(),
                    "sha256": counted.soul_sha256,
                },
                "budget": {
                    "daily_token_budget": counted.daily_token_budget,
                    "tokens_used_today": counted.tokens_used_today,
                    "tokens_remaining_today": remaining,
                    "tokens_usage_date": counted.tokens_usage_date,
                },
                "objectives": [obj.to_dict() for obj in active_objectives],
            }
            if include_audit:
                audit = store.list_audit_events(
                    principal.user_id,
                    pulse_id,
                    limit=audit_limit,
                    event_types=("pulse.cycle.skipped",),
                )
                body["audit_events"] = [ev.to_dict() for ev in audit]
            return body

        return JSONResponse(await run_in_threadpool(_get), status_code=200)

    # ------------------------------------------------------------------
    # 10. PATCH /v1/pulses/{pulse_id}
    # ------------------------------------------------------------------

    @app.patch("/v1/pulses/{pulse_id}")
    async def update_pulse(
        pulse_id: str,
        payload: UpdatePulseRequest,
        request: Request,
    ) -> JSONResponse:
        def _update() -> dict[str, Any]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="pulse.write",
                resource_id=pulse_id,
                purpose="pulse.write",
            )
            fields_set = payload.model_fields_set
            if (
                "autonomy_level" in fields_set
                and payload.autonomy_level is not None
                and payload.autonomy_level >= 3
            ):
                services.security.authorize(
                    principal,
                    action="pulse.autonomy.elevate",
                    resource_id=pulse_id,
                    purpose="pulse.autonomy.elevate",
                )
            store = _pulse_store_for(services)
            if (
                "session_permission_mode" in fields_set
                and payload.session_permission_mode
                != store.get_pulse(principal.user_id, pulse_id).session_permission_mode
            ):
                # The same credential that may set a conversation's permission mode.
                services.security.authorize(
                    principal,
                    action="conversation.send",
                    resource_id=pulse_id,
                    purpose="conversation.permission_mode",
                )
            soul_sync = _soul_sync_for(services)

            kwargs: dict[str, Any] = {}
            for field_name in (
                "display_name",
                "user_nickname",
                "response_language",
                "role_summary",
                "status",
                "autonomy_level",
                "session_permission_mode",
                "mascot_family",
                "mascot_preset",
                "mascot_config",
                "traits",
                "bond_stage",
                "affinity_score",
                "current_mood",
                "style_notes",
                "scoped_project_ids",
                "reflection_provider",
                "reflection_model_id",
                "daily_token_budget",
                "check_interval_minutes",
                "deep_reflect_hours",
                "quiet_hours",
            ):
                if field_name in fields_set:
                    kwargs[field_name] = getattr(payload, field_name)

            updated = store.update_pulse(principal.user_id, pulse_id, **kwargs)
            sha = soul_sync.write_soul(updated)
            updated = store.update_pulse(principal.user_id, pulse_id, soul_sha256=sha)

            if "display_name" in fields_set and updated.primary_conversation_id:
                conv_app = getattr(services, "conversation_application", None)
                if conv_app is not None and hasattr(conv_app, "rename"):
                    try:
                        conv_app.rename(
                            updated.primary_conversation_id,
                            principal.user_id,
                            updated.display_name,
                        )
                    except Exception:
                        pass

            lang_prefs = UserLanguageStore(_engine_for(services)).get(principal.user_id)
            serialized = _serialize_pulse(
                updated,
                user_preferred_language=lang_prefs.preferred_language,
                soul_sync=soul_sync,
            )
            return {**serialized, "pulse": serialized}

        return JSONResponse(await run_in_threadpool(_update), status_code=200)

    # ------------------------------------------------------------------
    # 11. DELETE /v1/pulses/{pulse_id}
    # ------------------------------------------------------------------

    @app.delete("/v1/pulses/{pulse_id}")
    async def delete_pulse(pulse_id: str, request: Request) -> JSONResponse:
        def _delete() -> tuple[str, dict[str, Any]]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="pulse.delete",
                resource_id=pulse_id,
                purpose="pulse.delete",
            )
            store = _pulse_store_for(services)
            soul_sync = _soul_sync_for(services)
            target = store.get_pulse(principal.user_id, pulse_id)
            store.delete_pulse(principal.user_id, pulse_id)
            soul_sync.remove_pulse_dir(principal.user_id, target.slug)
            return principal.user_id, {"pulse_id": pulse_id, "slug": target.slug, "deleted": True}

        owner_user_id, result = await run_in_threadpool(_delete)
        bridge = getattr(services, "discord_bridge", None)
        stop_runner = getattr(bridge, "stop_pulse_runner", None) if bridge is not None else None
        if callable(stop_runner):
            try:
                maybe_awaitable = stop_runner(owner_user_id, pulse_id)
                if hasattr(maybe_awaitable, "__await__"):
                    await maybe_awaitable
            except Exception:
                pass
        return JSONResponse(result, status_code=200)

    # ------------------------------------------------------------------
    # 12. POST /v1/pulses/{pulse_id}/soul/sync
    # ------------------------------------------------------------------

    @app.post("/v1/pulses/{pulse_id}/soul/sync")
    async def sync_pulse_soul(pulse_id: str, request: Request) -> JSONResponse:
        def _sync() -> dict[str, Any]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="pulse.interact",
                resource_id=pulse_id,
                purpose="pulse.soul.sync",
            )
            store = _pulse_store_for(services)
            soul_sync = _soul_sync_for(services)
            pulse = store.get_pulse(principal.user_id, pulse_id)
            synced = soul_sync.sync_from_disk_if_modified(store, pulse)
            lang_prefs = UserLanguageStore(_engine_for(services)).get(principal.user_id)
            serialized = _serialize_pulse(
                synced,
                user_preferred_language=lang_prefs.preferred_language,
                soul_sync=soul_sync,
            )
            return {**serialized, "pulse": serialized}

        return JSONResponse(await run_in_threadpool(_sync), status_code=200)

    # ------------------------------------------------------------------
    # 12b. GET /v1/pulses/{pulse_id}/soul
    # ------------------------------------------------------------------

    @app.get("/v1/pulses/{pulse_id}/soul")
    async def get_pulse_soul(pulse_id: str, request: Request) -> JSONResponse:
        def _read() -> dict[str, Any]:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="pulse.read",
                resource_id=pulse_id,
                purpose="pulse.soul.read",
            )
            store = _pulse_store_for(services)
            soul_sync = _soul_sync_for(services)
            pulse = store.get_pulse(principal.user_id, pulse_id)
            path, content, sha = soul_sync.read_or_initialize_soul(pulse)
            return {
                "pulse_id": pulse.pulse_id,
                "path": str(path),
                "sha256": sha,
                "content": content,
            }

        return JSONResponse(await run_in_threadpool(_read), status_code=200)

    # ------------------------------------------------------------------
    # 12c. PUT /v1/pulses/{pulse_id}/soul
    # ------------------------------------------------------------------

    @app.put("/v1/pulses/{pulse_id}/soul")
    async def update_pulse_soul(
        pulse_id: str,
        payload: UpdatePulseSoulRequest,
        request: Request,
    ) -> JSONResponse:
        def _write() -> dict[str, Any]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="pulse.interact",
                resource_id=pulse_id,
                purpose="pulse.soul.write",
            )
            raw_content = payload.content
            if "\x00" in raw_content:
                raise PulseValidationError("SOUL.md content cannot contain null bytes.")
            if not raw_content.strip():
                raise PulseValidationError("SOUL.md content cannot be blank.")

            store = _pulse_store_for(services)
            soul_sync = _soul_sync_for(services)
            pulse = store.get_pulse(principal.user_id, pulse_id)

            parsed_before = parse_soul_markdown(raw_content)
            safe_content, patched = patch_frontmatter_candor(raw_content)
            raw_candor = (parsed_before.get("traits") or {}).get("candor")
            clamped = bool(patched or (raw_candor is not None and float(raw_candor) < MIN_CANDOR))

            path, sha = soul_sync.write_raw_soul(pulse, safe_content)
            updated = soul_sync.sync_from_disk_if_modified(store, pulse, force=True)
            if updated.is_primary:
                _sync_friend_persona_from_primary_pulse(services, principal.user_id, updated)

            lang_prefs = UserLanguageStore(_engine_for(services)).get(principal.user_id)
            serialized = _serialize_pulse(
                updated,
                user_preferred_language=lang_prefs.preferred_language,
                soul_sync=soul_sync,
            )
            return {
                "pulse": serialized,
                "soul": {
                    "pulse_id": updated.pulse_id,
                    "path": str(path),
                    "sha256": sha,
                    "content": safe_content,
                    "clamped": clamped,
                },
            }

        return JSONResponse(await run_in_threadpool(_write), status_code=200)

    # ------------------------------------------------------------------
    # 12d. GET /v1/pulses/{pulse_id}/memories
    # ------------------------------------------------------------------

    @app.get("/v1/pulses/{pulse_id}/memories")
    async def list_pulse_memories(
        pulse_id: str,
        request: Request,
        limit: int = Query(default=50, ge=1, le=100),
    ) -> JSONResponse:
        def _list_memories() -> dict[str, Any]:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="pulse.read",
                resource_id=pulse_id,
                purpose="pulse.memories.list",
            )
            store = _pulse_store_for(services)
            pulse = store.get_pulse(principal.user_id, pulse_id)
            memory_store = _memory_store_for(services, principal.user_id)
            items = _serialize_pulse_memories(memory_store.list_friend_memories(limit=limit))
            return {
                "pulse_id": pulse.pulse_id,
                "items": items,
                "memories": items,
            }

        return JSONResponse(await run_in_threadpool(_list_memories), status_code=200)

    # ------------------------------------------------------------------
    # 12e. DELETE /v1/pulses/{pulse_id}/memories/{memory_id}
    # ------------------------------------------------------------------

    @app.delete("/v1/pulses/{pulse_id}/memories/{memory_id}")
    async def delete_pulse_memory(
        pulse_id: str,
        memory_id: str,
        request: Request,
    ) -> JSONResponse:
        def _delete_memory() -> dict[str, Any]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="pulse.interact",
                resource_id=pulse_id,
                purpose="pulse.memories.delete",
            )
            store = _pulse_store_for(services)
            pulse = store.get_pulse(principal.user_id, pulse_id)
            clean_id = str(memory_id or "").strip()
            if not clean_id or len(clean_id) > 128:
                raise PulseNotFoundError(f"Memory not found: {memory_id}")
            memory_store = _memory_store_for(services, principal.user_id)
            deleted = memory_store.forget_friend_memory(clean_id)
            if not deleted:
                raise PulseNotFoundError(f"Memory not found: {clean_id}")
            return {
                "pulse_id": pulse.pulse_id,
                "memory_id": clean_id,
                "deleted": True,
            }

        return JSONResponse(await run_in_threadpool(_delete_memory), status_code=200)

    # ------------------------------------------------------------------
    # 13. POST /v1/pulses/{pulse_id}/conversation/ensure
    # ------------------------------------------------------------------

    @app.post("/v1/pulses/{pulse_id}/conversation/ensure")
    async def ensure_pulse_conversation(pulse_id: str, request: Request) -> JSONResponse:
        def _ensure() -> dict[str, Any]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="pulse.interact",
                resource_id=pulse_id,
                purpose="pulse.conversation.ensure",
            )
            store = _pulse_store_for(services)
            soul_sync = _soul_sync_for(services)
            pulse = store.get_pulse(principal.user_id, pulse_id)

            conv_app = getattr(services, "conversation_application", None)
            if conv_app is not None and hasattr(conv_app, "ensure_pulse_conversation"):
                conv = conv_app.ensure_pulse_conversation(
                    principal.user_id,
                    pulse_id,
                    title=pulse.display_name,
                    mode="pulse",
                )
            else:
                conv = PostgresChatStore(_engine_for(services)).ensure_pulse_conversation(
                    principal.user_id,
                    pulse_id,
                    title=pulse.display_name,
                    mode="pulse",
                )

            refreshed = store.get_pulse(principal.user_id, pulse_id)
            synced = soul_sync.sync_from_disk_if_modified(store, refreshed)
            lang_prefs = UserLanguageStore(_engine_for(services)).get(principal.user_id)
            serialized = _serialize_pulse(
                synced,
                user_preferred_language=lang_prefs.preferred_language,
                soul_sync=soul_sync,
            )
            conv_dict = dict(conv) if isinstance(conv, Mapping) else {}
            return {**conv_dict, "conversation": conv, "pulse": serialized}

        return JSONResponse(await run_in_threadpool(_ensure), status_code=200)

    # ------------------------------------------------------------------
    # 14. POST /v1/pulses/{pulse_id}/reflect-now
    # ------------------------------------------------------------------

    @app.post("/v1/pulses/{pulse_id}/reflect-now")
    async def reflect_pulse_now(
        pulse_id: str,
        request: Request,
        payload: ReflectNowRequest | None = None,
    ) -> JSONResponse:
        def _reflect() -> dict[str, Any]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="pulse.interact",
                resource_id=pulse_id,
                purpose="pulse.reflect",
            )
            engine_svc = _pulse_engine_for(services)
            result = engine_svc.run_cycle(
                principal.user_id,
                pulse_id,
                force_reflect=True,
                deep=bool(payload.deep) if payload is not None else False,
            )
            data = result.to_dict()
            return {**data, "cycle": data}

        return JSONResponse(await run_in_threadpool(_reflect), status_code=200)

    # ------------------------------------------------------------------
    # 15. GET /v1/pulses/{pulse_id}/feed/instructions
    # ------------------------------------------------------------------

    @app.get("/v1/pulses/{pulse_id}/feed/instructions")
    async def get_pulse_feed_instructions(
        pulse_id: str,
        request: Request,
    ) -> JSONResponse:
        def _get() -> dict[str, Any]:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="pulse.read",
                resource_id=pulse_id,
                purpose="pulse.feed",
            )
            store = _pulse_store_for(services)
            pulse = store.get_pulse(principal.user_id, pulse_id)
            effective = (
                pulse.feed_instructions
                if (pulse.feed_instructions and pulse.feed_instructions.strip())
                else default_feed_instructions_for_language(pulse.response_language)
            )
            return {
                "pulse_id": pulse.pulse_id,
                "feed_instructions": pulse.feed_instructions,
                "effective_feed_instructions": effective,
                "dismissed": pulse.feed_instructions_dismissed,
                "updated_at": pulse.updated_at.isoformat() if pulse.updated_at else None,
            }

        return JSONResponse(await run_in_threadpool(_get), status_code=200)

    # ------------------------------------------------------------------
    # 16. PATCH /v1/pulses/{pulse_id}/feed/instructions
    # ------------------------------------------------------------------

    @app.patch("/v1/pulses/{pulse_id}/feed/instructions")
    async def update_pulse_feed_instructions(
        pulse_id: str,
        payload: UpdateFeedInstructionsRequest,
        request: Request,
    ) -> JSONResponse:
        def _patch() -> dict[str, Any]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="pulse.interact",
                resource_id=pulse_id,
                purpose="pulse.feed.instructions",
            )
            store = _pulse_store_for(services)
            fields_set = payload.model_fields_set
            kwargs: dict[str, Any] = {}
            if "feed_instructions" in fields_set:
                kwargs["feed_instructions"] = payload.feed_instructions
            if "dismissed" in fields_set and payload.dismissed is not None:
                kwargs["feed_instructions_dismissed"] = bool(payload.dismissed)
            updated = store.update_pulse(principal.user_id, pulse_id, **kwargs)
            store.emit_event(
                principal.user_id,
                updated.pulse_id,
                "pulse.feed.updated",
                {
                    "pulse_id": updated.pulse_id,
                    "instructions_updated": True,
                    "dismissed": updated.feed_instructions_dismissed,
                },
            )
            effective = (
                updated.feed_instructions
                if (updated.feed_instructions and updated.feed_instructions.strip())
                else default_feed_instructions_for_language(updated.response_language)
            )
            return {
                "pulse_id": updated.pulse_id,
                "feed_instructions": updated.feed_instructions,
                "effective_feed_instructions": effective,
                "dismissed": updated.feed_instructions_dismissed,
                "updated_at": updated.updated_at.isoformat() if updated.updated_at else None,
            }

        return JSONResponse(await run_in_threadpool(_patch), status_code=200)

    # ------------------------------------------------------------------
    # 17. POST /v1/pulses/{pulse_id}/actions/resolve
    # ------------------------------------------------------------------

    @app.post("/v1/pulses/{pulse_id}/actions/resolve")
    async def resolve_pulse_proactive_action(
        pulse_id: str,
        payload: ResolveProactiveActionRequest,
        request: Request,
        background_tasks: BackgroundTasks,
    ) -> JSONResponse:
        def _resolve() -> tuple[dict[str, Any], Any]:
            principal = principal_for(request, mutable=True)
            # Baseline interact check before DB inspection; granular approve check runs inside authorize_fn.
            services.security.authorize(
                principal,
                action="pulse.interact",
                resource_id=pulse_id,
                purpose="pulse.action.resolve",
            )
            pulse_engine = _pulse_engine_for(services)
            resolver = PulseActionResolver(
                _engine_for(services),
                store=_pulse_store_for(services),
                orchestrator=getattr(pulse_engine, "_orchestrator", None),
                chat_store=getattr(services, "conversation_application", None),
                notification_router=getattr(services, "notification_router", None),
                profile_files=_profile_files_flag(services),
                sandbox_manager=getattr(services, "sandbox_manager", None),
            )

            def _authorize_inspected(insp: Any) -> None:
                if insp.requires_approve:
                    services.security.authorize(
                        principal,
                        action="pulse.approve",
                        resource_id=pulse_id,
                        purpose="pulse.action.resolve",
                    )

            return resolver.resolve_action(
                principal.user_id,
                pulse_id,
                message_id=payload.message_id,
                group_id=payload.group_id,
                option_id=payload.option_id,
                resolved_via=payload.resolved_via,
                authorize_fn=_authorize_inspected,
                defer_notifications=True,
            )

        body, bg_fn = await run_in_threadpool(_resolve)
        if callable(bg_fn):
            background_tasks.add_task(bg_fn)
        return JSONResponse(body, status_code=200)


__all__ = [
    "CreateObjectiveRequest",
    "CreatePulseRequest",
    "InitiativeDecisionRequest",
    "ReflectNowRequest",
    "UpdateObjectiveRequest",
    "UpdatePulseRequest",
    "UpdatePulseSoulRequest",
    "register_pulse_routes",
]
