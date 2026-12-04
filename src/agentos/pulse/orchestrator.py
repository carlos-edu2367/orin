"""Stage-4 & Stage-5 (Plan & Act) specialist orchestration for Orin Pulse."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
import uuid

from sqlalchemy import insert, select
from sqlalchemy.engine import Engine

from agentos.installation import orin_paths
from agentos.permissions.taint import frame_untrusted_content
from agentos.persistence.postgres.schema import (
    friend_session_watches,
    projects,
    workspace_roots,
)
from agentos.profile_files.binding import ProfileFolderRejected, resolve_inside
from agentos.shared_pool.auto_router import resolve_orin_auto

from .decision import build_pulse_worktree_branch
from .models import (
    PulseInitiative,
    PulseInstance,
    PulseNotFoundError,
    PulseTaintBlockedError,
    PulseValidationError,
)
from .store import PulseStore

if TYPE_CHECKING:
    from agentos.conversations.chat import PostgresChatStore

_SENSITIVE_ACTION_TAGS = frozenset({"mutates", "external_write", "network", "mcp"})


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _db_dt(engine: Engine, value: datetime) -> datetime:
    utc_val = value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return utc_val.replace(tzinfo=None) if engine.dialect.name == "sqlite" else utc_val


def _initiative_requires_network_or_mutation(initiative: PulseInitiative) -> bool:
    if initiative.kind == "code_preparation":
        return True
    for action in initiative.actions_schema:
        if not isinstance(action, Mapping):
            continue
        if (
            action.get("mutates")
            or action.get("requires_mutation")
            or action.get("external_write")
            or action.get("requires_network")
            or action.get("requires_mcp")
        ):
            return True
        raw_tags = action.get("tags") or action.get("tool_tags") or ()
        if {str(t).strip().lower() for t in raw_tags if str(t).strip()} & _SENSITIVE_ACTION_TAGS:
            return True
    return False


class PulseOrchestrator:
    """Dispatches approved or auto-eligible Pulse initiatives into isolated specialist turns."""

    def __init__(
        self,
        engine: Engine,
        store: PulseStore,
        chat_store: PostgresChatStore | None = None,
        *,
        profile_files: bool = False,
        sandbox_manager: Any | None = None,
    ) -> None:
        self._engine = engine
        self._store = store
        if chat_store is None:
            from agentos.conversations.chat import PostgresChatStore

            chat_store = PostgresChatStore(engine)
        self._chat_store = chat_store
        self._profile_files = bool(profile_files)
        self._sandbox_manager = sandbox_manager

    def _validate_project_confinement(self, user_id: str, project_id: str | None) -> None:
        """In server mode (``profile_files=True``), verify the project's workspace sits inside ``user_root``."""
        if not self._profile_files or not project_id:
            return
        with self._engine.connect() as conn:
            root_path = conn.execute(
                select(workspace_roots.c.root_path)
                .join(
                    projects,
                    (projects.c.workspace_id == workspace_roots.c.workspace_id)
                    & (projects.c.user_id == user_id),
                )
                .where(
                    projects.c.project_id == project_id,
                    projects.c.user_id == user_id,
                    workspace_roots.c.user_id == user_id,
                )
            ).scalar()
        if not root_path:
            return
        jail = orin_paths().user_root(user_id).resolve()
        candidate = Path(str(root_path))
        if candidate.is_symlink():
            raise PulseValidationError("Project workspace symlink is not permitted in server mode")
        try:
            resolved = candidate.resolve()
        except OSError as exc:
            raise PulseValidationError("Invalid project workspace path") from exc
        if resolved != jail and not resolved.is_relative_to(jail):
            raise PulseValidationError("Project workspace is outside the user's profile jail")
        rel = "" if resolved == jail else resolved.relative_to(jail).as_posix()
        try:
            resolve_inside(jail, rel)
        except ProfileFolderRejected as exc:
            raise PulseValidationError(str(exc)) from exc

    def _resolve_effective_autonomy(
        self,
        user_id: str,
        pulse: PulseInstance,
        initiative: PulseInitiative,
        *,
        effective_autonomy: int | None = None,
    ) -> int:
        if effective_autonomy is not None:
            return int(effective_autonomy)
        if initiative.objective_id:
            try:
                obj = self._store.get_objective(user_id, initiative.objective_id)
                if obj.pulse_id == pulse.pulse_id and obj.autonomy_override is not None:
                    return int(obj.autonomy_override)
            except PulseNotFoundError:
                pass
        return int(pulse.autonomy_level)

    def _select_specialist_plan(
        self,
        pulse: PulseInstance,
        initiative: PulseInitiative,
        *,
        approved_by_human: bool,
        effective_autonomy: int | None = None,
    ) -> tuple[tuple[str, ...], str, str, str | None]:
        """Return ``(agents_involved, conversation_mode, permission_mode, worktree_branch)``."""
        autonomy = (
            int(pulse.autonomy_level)
            if effective_autonomy is None
            else int(effective_autonomy)
        )
        if autonomy <= 0 and not approved_by_human:
            raise PulseValidationError(
                "Reactive autonomy (level 0) initiatives require explicit human approval"
            )
        if initiative.kind == "code_preparation":
            if autonomy < 3 and not approved_by_human:
                raise PulseValidationError(
                    "code_preparation initiatives require autonomy_level >= 3 or explicit human approval"
                )
            branch = initiative.worktree_branch or build_pulse_worktree_branch(initiative.title)
            if not branch.startswith("pulse/"):
                branch = build_pulse_worktree_branch(branch)
            return ("codex",), "code", "ask_permissions", branch

        if initiative.kind in {"discovery", "investigation"}:
            return ("explorer",), "chat", "plan_mode", None

        return ("claude",), "chat", "plan_mode", None

    def _resolve_model(
        self,
        user_id: str,
        pulse: PulseInstance,
        *,
        is_code: bool,
        provider: str | None = None,
        model_id: str | None = None,
    ) -> tuple[str, str]:
        if provider and model_id:
            return str(provider).strip(), str(model_id).strip()
        tier = "pulse_deep" if is_code else "pulse_reflect"
        try:
            route = resolve_orin_auto(
                self._engine,
                user_id=user_id,
                task_tier=tier,
                preferred_provider=pulse.reflection_provider,
                preferred_model_id=pulse.reflection_model_id,
            )
            return route.provider, route.model_id
        except Exception:
            return (
                str(pulse.reflection_provider or "auto").strip() or "auto",
                str(pulse.reflection_model_id or "auto").strip() or "auto",
            )

    def _build_dispatch_prompt(
        self,
        pulse: PulseInstance,
        initiative: PulseInitiative,
        *,
        agents_involved: tuple[str, ...],
        worktree_branch: str | None,
    ) -> str:
        body = initiative.summary_markdown or initiative.why_now or initiative.title
        if initiative.tainted:
            body = frame_untrusted_content(
                body,
                source_label=f"pulse_initiative:{initiative.initiative_id}",
                tag_prefix="pulse-tainted",
            )
        lines = [
            f"[Pulse Initiative Dispatch — {pulse.display_name} ({pulse.slug})]",
            f"Initiative ID: {initiative.initiative_id}",
            f"Kind: {initiative.kind}",
            f"Specialist: {', '.join(agents_involved)}",
            f"Title: {initiative.title}",
        ]
        if initiative.why_now:
            lines.append(f"Why now: {initiative.why_now}")
        if worktree_branch:
            lines.append(
                f"Isolated Worktree Branch: {worktree_branch} "
                "(do not modify the user's active branch; never push or open PR automatically)."
            )
        lines.append("")
        lines.append(body)
        return "\n".join(lines)[:15000]

    def dispatch_initiative(
        self,
        user_id: str,
        pulse: PulseInstance,
        initiative: PulseInitiative,
        *,
        approved_by_human: bool = False,
        provider: str | None = None,
        model_id: str | None = None,
        effective_autonomy: int | None = None,
    ) -> PulseInitiative:
        """Create an isolated Pulse-initiated conversation turn, register its watch, and mark it running."""
        resolved_autonomy = self._resolve_effective_autonomy(
            user_id,
            pulse,
            initiative,
            effective_autonomy=effective_autonomy,
        )
        requires_sensitive = _initiative_requires_network_or_mutation(initiative)
        if initiative.tainted and not approved_by_human:
            if requires_sensitive or resolved_autonomy >= 3:
                raise PulseTaintBlockedError(
                    "Tainted Pulse initiative cannot execute without explicit human approval."
                )

        agents_involved, conv_mode, perm_mode, worktree_branch = self._select_specialist_plan(
            pulse,
            initiative,
            approved_by_human=approved_by_human,
            effective_autonomy=resolved_autonomy,
        )
        self._validate_project_confinement(user_id, initiative.project_id)

        resolved_provider, resolved_model = self._resolve_model(
            user_id,
            pulse,
            is_code=(conv_mode == "code"),
            provider=provider,
            model_id=model_id,
        )
        prompt = self._build_dispatch_prompt(
            pulse,
            initiative,
            agents_involved=agents_involved,
            worktree_branch=worktree_branch,
        )

        created = self._chat_store.create(
            user_id=user_id,
            message=prompt,
            provider=resolved_provider,
            model_id=resolved_model,
            idempotency_key=f"pulse-init:{initiative.initiative_id}:{uuid.uuid4().hex[:8]}",
            project_id=initiative.project_id,
            code_mode=conv_mode,
            permission_mode=perm_mode,
            initiator_kind="pulse",
            initial_turn_tainted=bool(initiative.tainted),
        )
        conv_id = str(
            created["conversation_id"]
            if isinstance(created, Mapping)
            else created.conversation_id
        )
        turn_id = str(
            created["turn_id"]
            if isinstance(created, Mapping)
            else created.turn_id
        )

        now_db = _db_dt(self._engine, _utcnow())
        with self._engine.begin() as conn:
            conn.execute(
                insert(friend_session_watches).values(
                    watch_id=f"watch_{uuid.uuid4().hex[:20]}",
                    user_id=user_id,
                    friend_conversation_id=pulse.primary_conversation_id,
                    target_conversation_id=conv_id,
                    target_turn_id=turn_id,
                    origin="pulse",
                    status="watching",
                    last_activity_seq=0,
                    notified_terminal=False,
                    pulse_id=pulse.pulse_id,
                    initiative_id=initiative.initiative_id,
                    created_at=now_db,
                    updated_at=now_db,
                )
            )

        updated = self._store.update_initiative(
            user_id,
            initiative.initiative_id,
            state="running",
            orchestrated_conversation_id=conv_id,
            worktree_branch=worktree_branch,
            agents_involved=agents_involved,
        )
        self._store.emit_event(
            user_id,
            pulse.pulse_id,
            "pulse.initiative.updated",
            {
                "initiative_id": updated.initiative_id,
                "state": updated.state,
                "orchestrated_conversation_id": conv_id,
                "worktree_branch": worktree_branch,
                "agents_involved": list(agents_involved),
                "approved_by_human": bool(approved_by_human),
            },
        )
        return updated


__all__ = ["PulseOrchestrator"]
