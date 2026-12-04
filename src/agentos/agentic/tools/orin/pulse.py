"""Native Pulse and universal language tools for AgentToolset."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from agentos.agentic.tools._shared import AgentToolError, _TEXT, _schema
from agentos.agentic.tools.spec import ToolSpec
from agentos.i18n.language import normalize_response_language
from agentos.i18n.store import UserLanguageStore
from agentos.pulse.models import (
    PulseError,
    VALID_OBJECTIVE_HORIZONS,
    VALID_OBJECTIVE_PRIORITIES,
    VALID_OBJECTIVE_STATUSES,
)
from agentos.pulse.store import PulseStore


def _parse_iso_datetime(value: str | None) -> datetime | None:
    if value is None or not str(value).strip():
        return None
    raw = str(value).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise AgentToolError(f"Invalid ISO-8601 target_date: {value!r}") from exc
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _pulse_tools_available(toolset: Any) -> bool:
    return (
        getattr(getattr(toolset, "_chat_store", None), "_engine", None) is not None
        or getattr(getattr(toolset, "_project_store", None), "_engine", None) is not None
    )


class PulseAgentTools:
    """Mixed into ``AgentToolset``; ``self`` is the toolset."""

    def _resolve_pulse_engine(self) -> Any:
        engine = (
            getattr(getattr(self, "_chat_store", None), "_engine", None)
            or getattr(getattr(self, "_project_store", None), "_engine", None)
        )
        if engine is None:
            raise AgentToolError("Pulse persistence store is not available in this session.")
        return engine

    def _resolve_pulse_user_id(self) -> str:
        uid = str(
            getattr(self, "_user_id", None)
            or getattr(self, "_project_user_id", None)
            or getattr(self, "_skill_user_id", None)
            or ""
        ).strip()
        if not uid:
            raise AgentToolError("User context is not available.")
        return uid

    def _resolve_target_pulse(self, store: PulseStore, user_id: str) -> Any:
        conversation_id = getattr(self, "conversation_id", None) or getattr(self, "_conversation_id", None)
        if conversation_id:
            by_conv = store.get_pulse_by_conversation(user_id, str(conversation_id))
            if by_conv is not None:
                return by_conv
        return store.ensure_primary(user_id)

    def set_language_preference(
        self,
        language: str,
        scope: Literal["user", "pulse"] = "user",
    ) -> dict[str, Any]:
        """Update the user's global response language or the active Pulse's response language."""
        if not isinstance(language, str) or not language.strip():
            raise AgentToolError("language must be a non-blank string (e.g. 'auto', 'en', 'pt-BR', 'es', 'ja').")
        clean_scope = str(scope or "user").strip().lower()
        if clean_scope not in {"user", "pulse"}:
            raise AgentToolError("scope must be 'user' or 'pulse'.")

        clean_lang = normalize_response_language(language)
        engine = self._resolve_pulse_engine()
        user_id = self._resolve_pulse_user_id()

        if clean_scope == "user":
            prefs = UserLanguageStore(engine).set_preferred_language(user_id, clean_lang)
            return {
                "updated": True,
                "scope": "user",
                "preferred_language": prefs.preferred_language,
                "ui_locale": prefs.ui_locale,
            }

        store = PulseStore(engine)
        try:
            pulse = self._resolve_target_pulse(store, user_id)
            updated = store.update_pulse(user_id, pulse.pulse_id, response_language=clean_lang)
        except PulseError as exc:
            raise AgentToolError(str(exc)) from exc
        return {
            "updated": True,
            "scope": "pulse",
            "pulse_id": updated.pulse_id,
            "display_name": updated.display_name,
            "response_language": updated.response_language,
        }

    def declare_pulse_objective(
        self,
        title: str,
        description: str = "",
        priority: str = "normal",
        horizon: str = "mid_term",
        project_id: str | None = None,
        target_date: str | None = None,
    ) -> dict[str, Any]:
        """Declare an explicit active objective on the current conversation's Pulse (or primary Pulse)."""
        if not isinstance(title, str) or not title.strip():
            raise AgentToolError("title must be a non-blank string.")
        parsed_target = _parse_iso_datetime(target_date)
        engine = self._resolve_pulse_engine()
        user_id = self._resolve_pulse_user_id()
        conversation_id = getattr(self, "conversation_id", None) or getattr(self, "_conversation_id", None)

        store = PulseStore(engine)
        try:
            pulse = self._resolve_target_pulse(store, user_id)
            objective = store.create_objective(
                user_id,
                pulse.pulse_id,
                title=title.strip(),
                description=str(description or "").strip(),
                project_id=project_id,
                source_kind="declared",
                source_conversation_id=str(conversation_id) if conversation_id else None,
                status="active",
                priority=priority,
                horizon=horizon,
                target_date=parsed_target,
            )
            store.emit_event(
                user_id,
                pulse.pulse_id,
                "pulse.objective.updated",
                {"objective_id": objective.objective_id, "status": objective.status, "action": "declared"},
            )
        except PulseError as exc:
            raise AgentToolError(str(exc)) from exc
        return {
            "created": True,
            "pulse_id": pulse.pulse_id,
            "objective": objective.to_dict(),
        }

    def list_pulse_objectives(self, status: str | None = None) -> dict[str, Any]:
        """List Pulse objectives owned by the current user, optionally filtered by status."""
        engine = self._resolve_pulse_engine()
        user_id = self._resolve_pulse_user_id()
        store = PulseStore(engine)
        try:
            objectives = store.list_objectives(user_id, status=status)
        except PulseError as exc:
            raise AgentToolError(str(exc)) from exc
        return {
            "count": len(objectives),
            "objectives": [obj.to_dict() for obj in objectives],
        }


SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        key="set_language_preference",
        description=(
            "Persist the user's preferred response language (any human language or BCP-47 tag, or 'auto') "
            "either globally for the user profile (scope='user') or for the current Pulse (scope='pulse')."
        ),
        legacy_schema=_schema(
            {
                "language": {
                    "type": "string",
                    "description": "Target response language (e.g. 'auto', 'en', 'pt-BR', 'es', 'ja', 'fr', 'de').",
                },
                "scope": {
                    "type": "string",
                    "enum": ["user", "pulse"],
                    "description": "Whether to update the user's global preference ('user') or only the active Pulse ('pulse').",
                },
            },
            ("language",),
        ),
        handler="set_language_preference",
        kind="pulse",
        policy_tags=("mutates",),
        available=_pulse_tools_available,
        order=346,
    ),
    ToolSpec(
        key="declare_pulse_objective",
        description=(
            "Declare an explicit active goal/objective for the active Pulse (or the user's primary Pulse) "
            "so proactive reflection tracks progress toward it."
        ),
        legacy_schema=_schema(
            {
                "title": {
                    "type": "string",
                    "description": "Short, concrete objective title.",
                },
                "description": _TEXT,
                "priority": {
                    "type": "string",
                    "enum": list(VALID_OBJECTIVE_PRIORITIES),
                    "description": "Priority level for proactive attention.",
                },
                "horizon": {
                    "type": "string",
                    "enum": list(VALID_OBJECTIVE_HORIZONS),
                    "description": "Expected time horizon for this objective.",
                },
                "project_id": {
                    "type": "string",
                    "description": "Optional owned project_id to associate with this objective.",
                },
                "target_date": {
                    "type": "string",
                    "description": "Optional ISO-8601 target date/time (e.g. '2026-12-31T00:00:00Z').",
                },
            },
            ("title",),
        ),
        handler="declare_pulse_objective",
        kind="pulse",
        policy_tags=("mutates",),
        available=_pulse_tools_available,
        order=347,
    ),
    ToolSpec(
        key="list_pulse_objectives",
        description="List the user's Pulse objectives, optionally filtered by status.",
        legacy_schema=_schema(
            {
                "status": {
                    "type": "string",
                    "enum": list(VALID_OBJECTIVE_STATUSES),
                    "description": "Optional status filter ('suggested', 'active', 'paused', 'completed', 'archived').",
                },
            },
            (),
        ),
        handler="list_pulse_objectives",
        kind="pulse",
        read_only=True,
        available=_pulse_tools_available,
        order=348,
    ),
)

__all__ = ["PulseAgentTools", "SPECS"]
