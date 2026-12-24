"""Stage-4 & Stage-5 (Plan & Act) specialist orchestration for Orin Pulse."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
import json
import logging
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any
import uuid

from sqlalchemy import insert, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from agentos.conversations.internal_messages import PULSE_DISPATCH_KEY_PREFIX
from agentos.installation import orin_paths
from agentos.permissions.taint import frame_untrusted_content
from agentos.persistence.postgres.schema import (
    conversation_messages,
    conversation_tool_records,
    friend_session_watches,
    projects,
    pulse_initiatives,
    workspace_roots,
)
from agentos.profile_files.binding import ProfileFolderRejected, resolve_inside

from .decision import build_pulse_worktree_branch
from .model_route import resolve_pulse_model_route
from .models import (
    PulseInitiative,
    PulseInstance,
    PulseNotFoundError,
    PulseTaintBlockedError,
    PulseValidationError,
)
from .session_mode import approved_session_is_the_persons, approved_session_mode
from .store import PulseStore

if TYPE_CHECKING:
    from agentos.conversations.chat import PostgresChatStore

_SENSITIVE_ACTION_TAGS = frozenset({"mutates", "external_write", "network", "mcp"})
_LOGGER = logging.getLogger("agentos.pulse.orchestrator")
_URL_RE = re.compile(r"https?://[^\s<>)\"']+")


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
        """Return ``(agents_involved, conversation_mode, permission_mode, worktree_branch)``.

        What the person approved runs in the mode they set for this Pulse (``session_mode.py``); what the Pulse
        starts by itself keeps the restricted mode of its kind."""
        autonomy = (
            int(pulse.autonomy_level)
            if effective_autonomy is None
            else int(effective_autonomy)
        )
        if autonomy <= 0 and not approved_by_human:
            raise PulseValidationError(
                "Reactive autonomy (level 0) initiatives require explicit human approval"
            )

        def session_mode(automatic: str) -> str:
            if not approved_by_human:
                return automatic
            return approved_session_mode(
                pulse.session_permission_mode, automatic=automatic, tainted=initiative.tainted
            )

        if initiative.kind == "code_preparation":
            if autonomy < 3 and not approved_by_human:
                raise PulseValidationError(
                    "code_preparation initiatives require autonomy_level >= 3 or explicit human approval"
                )
            branch = initiative.worktree_branch or build_pulse_worktree_branch(initiative.title)
            if not branch.startswith("pulse/"):
                branch = build_pulse_worktree_branch(branch)
            return ("codex",), "code", session_mode("ask_permissions"), branch

        if initiative.kind in {"discovery", "investigation"}:
            return ("explorer",), "chat", session_mode("plan_mode"), None

        return ("claude",), "chat", session_mode("plan_mode"), None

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
            route = resolve_pulse_model_route(
                self._engine,
                user_id,
                pulse,
                task_tier=tier,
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
                "(do not modify the user's active branch; never push or open PR automatically). "
                "The worktree does not exist yet: before editing, create it with `git worktree add` on this branch and "
                "change files only inside it."
            )
        lines.append(
            "Background Pulse task rules: You are running in an unattended background Pulse task. "
            "Do NOT ask questions to the user or wait for interactive input. "
            "If required information or a decision is missing, finish immediately explaining in 1-2 concise sentences "
            "what is missing, starting with the prefix `BLOQUEADO:`."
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
        idempotency_key: str | None = None,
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
        deterministic_key = (
            str(idempotency_key).strip()[:255]
            if idempotency_key and str(idempotency_key).strip()
            else f"{PULSE_DISPATCH_KEY_PREFIX}{initiative.initiative_id}"
        )

        created = self._chat_store.create(
            user_id=user_id,
            message=prompt,
            provider=resolved_provider,
            model_id=resolved_model,
            idempotency_key=deterministic_key,
            project_id=initiative.project_id,
            code_mode=conv_mode,
            permission_mode=perm_mode,
            initiator_kind=(
                "person"
                if approved_by_human
                and deterministic_key.startswith(PULSE_DISPATCH_KEY_PREFIX)
                and approved_session_is_the_persons(pulse.session_permission_mode, tainted=initiative.tainted)
                else "pulse"
            ),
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
        try:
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
        except IntegrityError:
            pass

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

    def handle_orchestrated_turn_finished(
        self,
        user_id: str,
        *,
        conversation_id: str,
        turn_id: str | None = None,
        failed: bool = False,
        error_message: str | None = None,
        assistant_text: str | None = None,
        tool_records: Sequence[Mapping[str, Any]] | None = None,
        turn_tainted: bool | None = None,
        now: datetime | None = None,
    ) -> Any | None:
        """Close out a completed/failed Pulse orchestrated turn, including P1-3 external objective check hook."""
        ts = now or _utcnow()
        conv_history_meta: list[dict[str, Any]] = []
        with self._engine.connect() as conn:
            init_row = (
                conn.execute(
                    select(pulse_initiatives)
                    .where(
                        pulse_initiatives.c.user_id == user_id,
                        pulse_initiatives.c.orchestrated_conversation_id == conversation_id,
                    )
                    .order_by(pulse_initiatives.c.updated_at.desc())
                    .limit(1)
                )
                .mappings()
                .first()
            )
            if init_row is None:
                return None

            initiative = self._store._row_to_initiative(init_row)
            resolved_assistant = str(assistant_text or "").strip()
            if not resolved_assistant:
                last_asst = conn.execute(
                    select(conversation_messages.c.content)
                    .where(
                        conversation_messages.c.conversation_id == conversation_id,
                        conversation_messages.c.user_id == user_id,
                        conversation_messages.c.role == "assistant",
                    )
                    .order_by(conversation_messages.c.sequence.desc())
                    .limit(1)
                ).scalar()
                resolved_assistant = str(last_asst or "").strip()

            raw_metas = list(
                conn.execute(
                    select(conversation_messages.c.metadata_json)
                    .where(
                        conversation_messages.c.conversation_id == conversation_id,
                        conversation_messages.c.user_id == user_id,
                        conversation_messages.c.metadata_json.is_not(None),
                    )
                    .order_by(conversation_messages.c.sequence.desc())
                    .limit(100)
                )
                .scalars()
                .all()
            )
            # Also query directly for any older tainted message beyond the latest 100.
            extra_tainted_metas = (
                conn.execute(
                    select(conversation_messages.c.metadata_json)
                    .where(
                        conversation_messages.c.conversation_id == conversation_id,
                        conversation_messages.c.user_id == user_id,
                        conversation_messages.c.metadata_json.is_not(None),
                        conversation_messages.c.metadata_json.contains("tainted"),
                    )
                    .order_by(conversation_messages.c.sequence.desc())
                    .limit(20)
                )
                .scalars()
                .all()
            )
            raw_metas.extend(extra_tainted_metas)
            for raw_m in raw_metas:
                if isinstance(raw_m, str) and raw_m.strip():
                    try:
                        parsed_m = json.loads(raw_m)
                        if isinstance(parsed_m, dict):
                            conv_history_meta.append(parsed_m)
                    except ValueError:
                        pass
                elif isinstance(raw_m, Mapping):
                    conv_history_meta.append(dict(raw_m))

            records: list[Mapping[str, Any]] = []
            if tool_records is not None:
                records = [dict(r) for r in tool_records if isinstance(r, Mapping)]
            else:
                tool_stmt = select(
                    conversation_tool_records.c.tool_name,
                    conversation_tool_records.c.status,
                    conversation_tool_records.c.arguments,
                    conversation_tool_records.c.summary,
                    conversation_tool_records.c.created_at,
                ).where(
                    conversation_tool_records.c.conversation_id == conversation_id,
                    conversation_tool_records.c.user_id == user_id,
                )
                if turn_id:
                    tool_stmt = tool_stmt.where(conversation_tool_records.c.turn_id == turn_id)
                db_tools = (
                    conn.execute(
                        tool_stmt.order_by(conversation_tool_records.c.sequence.asc()).limit(200)
                    )
                    .mappings()
                    .all()
                )
                records = [dict(r) for r in db_tools]

        from agentos.permissions.taint import is_turn_tainted

        effective_tainted = bool(
            initiative.tainted
            or turn_tainted
            or is_turn_tainted(conv_history_meta, records)
        )

        meta = initiative.metadata if isinstance(initiative.metadata, Mapping) else {}
        is_objective_check = bool(meta.get("objective_check_run"))
        objective_id = str(meta.get("objective_id") or initiative.objective_id or "").strip() if is_objective_check else ""

        if not is_objective_check or not objective_id:
            new_state = "failed" if failed else "ready"
            updated_init = initiative
            try:
                update_kwargs: dict[str, Any] = {"state": new_state}
                if effective_tainted and not initiative.tainted:
                    update_kwargs["tainted"] = True
                updated_init = self._store.update_initiative(
                    user_id,
                    initiative.initiative_id,
                    **update_kwargs,
                )
            except Exception:
                _LOGGER.warning("Could not update orchestrated initiative state=%s", initiative.initiative_id, exc_info=True)

            # Deliver a concise result message into the Pulse primary chat (once per initiative)
            # so orchestrated turn outcomes are visible directly in Pulse chat & mirrored to Discord.
            if not (isinstance(meta.get("chat_result_message_id"), str) and meta["chat_result_message_id"].strip()):
                self.deliver_orchestrated_result_to_chat(
                    user_id=user_id,
                    initiative=updated_init,
                    conversation_id=conversation_id,
                    failed=failed,
                    assistant_text=resolved_assistant,
                    error_message=error_message,
                    tainted=effective_tainted,
                    now=ts,
                )
            return None

        from .link_previews import validate_public_http_url
        from .objective_checker import ObjectiveCheckExecutor

        _successful_tool_statuses = frozenset({"ok", "success", "succeeded", "completed"})
        checked_iso = ts.isoformat()
        evidence: list[dict[str, Any]] = []
        failed_tools: list[str] = []
        discovered_urls: list[dict[str, str]] = []
        seen_urls: set[str] = set()

        for rec in records:
            tool_name = str(rec.get("tool_name") or "").strip()
            tool_status = str(rec.get("status") or "").strip().lower()
            has_error_flag = bool(rec.get("error") or rec.get("error_code") or rec.get("is_error"))
            raw_output = rec.get("output") if rec.get("output") is not None else rec.get("summary")
            if not tool_name or has_error_flag or tool_status not in _successful_tool_statuses:
                label = tool_name or "tool"
                err_tag = str(rec.get("error_code") or rec.get("error") or tool_status or "failed").strip()[:80]
                failed_tools.append(f"{label}: {err_tag}")
                continue

            raw_blob = f"{rec.get('arguments') or ''} {raw_output or ''}"
            highlights: list[str] = []
            for url in _URL_RE.findall(raw_blob):
                safe = validate_public_http_url(url)
                if safe and safe not in seen_urls:
                    seen_urls.add(safe)
                    discovered_urls.append({"url": safe})
                    highlights.append(safe)
            out_snippet = " ".join(str(raw_output or "").split()).strip()[:160]
            if out_snippet and not highlights:
                highlights.append(out_snippet)
            evidence.append(
                {
                    "source": tool_name,
                    "kind": "external_tool",
                    "checked_at": checked_iso,
                    "items_scanned": 1,
                    "status": tool_status,
                    "highlights": highlights[:3],
                }
            )

        effective_failed = bool(failed) or not evidence
        new_state = "failed" if effective_failed else "ready"
        try:
            self._store.update_initiative(
                user_id,
                initiative.initiative_id,
                state=new_state,
            )
        except Exception:
            _LOGGER.warning("Could not update orchestrated initiative state=%s", initiative.initiative_id, exc_info=True)

        checker = ObjectiveCheckExecutor(self._engine, self._store)
        lang_en = False
        try:
            pulse_obj = self._store.get_pulse(user_id, initiative.pulse_id)
            lang_en = str(pulse_obj.response_language or "").strip().lower().startswith("en")
        except Exception:
            pulse_obj = None

        if failed:
            reason = str(error_message or resolved_assistant or "External check run failed").strip()[:280]
            return checker.record_external_check_result(
                user_id,
                objective_id,
                pulse=pulse_obj,
                status="failed",
                summary=reason,
                evidence=[],
                error_reason=reason,
                deliver_to_chat=True,
                initiative_id=initiative.initiative_id,
                now=ts,
            )

        if not evidence:
            if failed_tools:
                failed_detail = ", ".join(failed_tools[:3])
                reason = (
                    f"No external source was queried successfully; all tool calls failed ({failed_detail})."
                    if lang_en
                    else f"Nenhuma fonte externa foi consultada com sucesso; todas as ferramentas falharam ({failed_detail})."
                )[:280]
                return checker.record_external_check_result(
                    user_id,
                    objective_id,
                    pulse=pulse_obj,
                    status="failed",
                    summary=reason,
                    evidence=[],
                    error_reason=reason,
                    deliver_to_chat=True,
                    initiative_id=initiative.initiative_id,
                    now=ts,
                )
            reason = (
                "No external source was queried successfully; the run produced text only with no verifiable external tool calls."
                if lang_en
                else "Nenhuma fonte externa foi consultada com sucesso; o turno respondeu apenas em texto sem executar ferramentas externas verificáveis."
            )[:280]
            return checker.record_external_check_result(
                user_id,
                objective_id,
                pulse=pulse_obj,
                status="unsupported",
                summary=reason,
                evidence=[],
                deliver_to_chat=True,
                initiative_id=initiative.initiative_id,
                now=ts,
            )

        for url in _URL_RE.findall(resolved_assistant):
            safe = validate_public_http_url(url)
            if safe and safe not in seen_urls:
                seen_urls.add(safe)
                discovered_urls.append({"url": safe})

        summary_text = resolved_assistant[:480] if resolved_assistant else initiative.title
        return checker.record_external_check_result(
            user_id,
            objective_id,
            pulse=pulse_obj,
            status="success",
            summary=summary_text,
            evidence=evidence,
            source_links=discovered_urls[:3],
            deliver_to_chat=True,
            initiative_id=initiative.initiative_id,
            now=ts,
        )

    @staticmethod
    def _extract_blocked_reason(assistant_text: str) -> str | None:
        """Detect a ``BLOQUEADO:`` prefix/marker and return a concise 1-2 sentence explanation."""
        raw = str(assistant_text or "").strip()
        if not raw:
            return None
        match = re.search(
            r"(?:^|\n)\s*(?:[*_`>#-]\s*)*BLOQUEADO\s*:\s*(.+)",
            raw,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if not match:
            return None
        rest = match.group(1).strip()
        if not rest:
            return None
        from .proactive_delivery import strip_markdown_preview

        cleaned = strip_markdown_preview(rest, max_chars=400)
        return cleaned or None

    def deliver_orchestrated_result_to_chat(
        self,
        *,
        user_id: str,
        initiative: PulseInitiative,
        conversation_id: str,
        failed: bool,
        assistant_text: str,
        error_message: str | None,
        tainted: bool | None = None,
        now: datetime,
        prefix_line: str = "",
    ) -> dict[str, object] | None:
        """Deliver a concise outcome summary for a finished orchestrated turn into the Pulse primary chat."""
        try:
            pulse_obj = self._store.get_pulse(user_id, initiative.pulse_id)
        except Exception:
            _LOGGER.debug(
                "Could not load pulse=%s for orchestrated result delivery",
                initiative.pulse_id,
                exc_info=True,
            )
            return None

        from agentos.i18n.messages import translate
        from agentos.redaction import redact_text

        from .models import TERMINAL_INITIATIVE_STATES
        from .pending_reconciler import (
            build_orchestrated_result_actions,
            mark_initiatives_chat_delivered,
        )
        from .proactive_delivery import deliver_proactive_chat_message, strip_markdown_preview
        from .task_events import extract_final_sentences

        locale = (
            "en"
            if str(pulse_obj.response_language or "").strip().lower().startswith("en")
            else "pt-BR"
        )
        clean_title = " ".join(initiative.title.split()).strip()[:160]
        source_links: list[dict[str, Any]] = [
            {
                "conversation_id": conversation_id,
                "url": f"/chats/{conversation_id}",
                "title": clean_title or "Conversa",
            }
        ]
        open_label = translate("pulse.orchestrated_result.open_conversation", locale=locale)
        link_line = f"[{open_label}](/chats/{conversation_id})"

        redacted_assistant = redact_text(assistant_text) if assistant_text else ""
        redacted_error = redact_text(error_message) if error_message else ""
        blocked_reason = None if failed else self._extract_blocked_reason(redacted_assistant)
        is_tainted = bool(initiative.tainted if tainted is None else (initiative.tainted or tainted))

        msg_meta: dict[str, Any] = {
            "source_initiative_id": initiative.initiative_id,
            "pulse_message_role": "result",
            "orchestrated_conversation_id": conversation_id,
            "source_links": source_links,
            "task_report": True,
        }
        if is_tainted:
            msg_meta["tainted"] = True

        if blocked_reason:
            msg_meta["blocked_reason"] = blocked_reason
            blocked_line = translate(
                "pulse.orchestrated_result.blocked_body",
                locale=locale,
                reason=blocked_reason,
            )
            parts: list[str] = [f"**{clean_title}**"]
            if is_tainted:
                taint_prefix = translate("pulse.orchestrated_result.tainted_prefix", locale=locale)
                taint_note = translate("pulse.taint_approval_required", locale=locale)
                parts.append(f"{taint_prefix} {blocked_line}")
                parts.append(f"_{taint_note}_")
            else:
                parts.append(blocked_line)
            parts.append(link_line)
            content = "\n".join(parts)
            if initiative.state not in TERMINAL_INITIATIVE_STATES:
                msg_meta["proactive_actions"] = {
                    "action_group_id": f"actgrp_{uuid.uuid4().hex[:12]}",
                    "initiative_id": initiative.initiative_id,
                    "objective_id": initiative.objective_id,
                    "prompt": translate("pulse.orchestrated_result.blocked_prompt", locale=locale),
                    "options": [
                        {
                            "id": "opt_reply_here",
                            "label": translate("pulse.orchestrated_result.reply_here_chip", locale=locale),
                            "decision": "open",
                            "action_type": "send_reply",
                            "style": "primary",
                            "payload": {
                                "initiative_id": initiative.initiative_id,
                                "text": translate(
                                    "pulse.orchestrated_result.reply_here_text",
                                    locale=locale,
                                    title=clean_title[:80],
                                    initiative_id=initiative.initiative_id,
                                ),
                            },
                        },
                        {
                            "id": "opt_dismiss",
                            "label": translate("pulse.orchestrated_result.dismiss_chip", locale=locale),
                            "decision": "reject",
                            "action_type": "reject_initiative",
                            "style": "secondary",
                            "payload": {"initiative_id": initiative.initiative_id},
                        },
                    ],
                    "resolved_option_id": None,
                    "resolved_at": None,
                    "resolved_via": None,
                    "resolved_by_message_id": None,
                }
        else:
            raw_source = (redacted_error or redacted_assistant) if failed else redacted_assistant
            extracted = extract_final_sentences(raw_source, max_chars=600) if raw_source else ""
            summary = strip_markdown_preview(extracted or raw_source, max_chars=600)
            if not summary:
                summary = translate(
                    "pulse.orchestrated_result.empty_failed"
                    if failed
                    else "pulse.orchestrated_result.empty_ready",
                    locale=locale,
                )
            header = translate(
                "pulse.orchestrated_result.failed_header"
                if failed
                else "pulse.orchestrated_result.ready_header",
                locale=locale,
                title=clean_title,
            )
            if is_tainted:
                taint_prefix = translate("pulse.orchestrated_result.tainted_prefix", locale=locale)
                taint_note = translate("pulse.taint_approval_required", locale=locale)
                body_block = f"{taint_prefix} {summary}\n\n_{taint_note}_"
            else:
                body_block = summary
            content = f"{header}\n{body_block}\n{link_line}"
            if not failed and initiative.state not in TERMINAL_INITIATIVE_STATES:
                msg_meta["proactive_actions"] = build_orchestrated_result_actions(
                    initiative,
                    effective_language=locale,
                )

        if prefix_line:
            content = f"{prefix_line}\n\n{content}"

        try:
            delivery = deliver_proactive_chat_message(
                self._engine,
                user_id=user_id,
                pulse=pulse_obj,
                content=content,
                metadata=msg_meta,
                source_links=source_links,
                message_kind="task_report",
                now=now,
            )
        except Exception:
            _LOGGER.warning(
                "Could not deliver orchestrated result to Pulse chat for initiative=%s",
                initiative.initiative_id,
                exc_info=True,
            )
            return None

        if delivery is not None and delivery.get("message_id"):
            mark_initiatives_chat_delivered(
                self._store,
                user_id,
                [initiative],
                message_id=str(delivery["message_id"]),
                delivered_at=now,
                is_result=True,
            )
        return delivery

    _deliver_orchestrated_result_to_chat = deliver_orchestrated_result_to_chat


__all__ = ["PulseOrchestrator"]
