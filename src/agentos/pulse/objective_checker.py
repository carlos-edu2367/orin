"""Verifiable objective check executor (internal synchronous checks + external orchestration lifecycle)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
import re
from typing import Any, Literal
import unicodedata
import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.engine import Engine

from agentos.persistence.postgres.schema import (
    agent_memories,
    code_mode_runs,
    conversation_messages,
    conversation_turns,
    conversations,
    projects,
    pulse_events,
    scheduled_chat_tasks,
)

from .link_previews import build_safe_link_previews
from .models import PulseInstance, PulseObjective
from .proactive_delivery import deliver_proactive_chat_message
from .store import PulseStore

_LOGGER = logging.getLogger("agentos.pulse.objective_checker")

ObjectiveCheckStatus = Literal["success", "partial", "failed", "unsupported", "needs_execution"]

_INTERNAL_SOURCE_ALIASES = frozenset(
    {
        "internal",
        "orin",
        "conversations",
        "conversation",
        "chat",
        "messages",
        "projects",
        "project",
        "workspace",
        "memories",
        "memory",
        "agent_memories",
        "schedules",
        "scheduled_chat_tasks",
        "events",
        "pulse_events",
        "code",
        "code_runs",
        "code_mode_runs",
        "conversas",
        "projetos",
        "memorias",
        "memórias",
        "tarefas",
    }
)
_UNSUPPORTED_HINTS = ("unsupported:", "offline_only:", "disabled:")
_TOKEN_RE = re.compile(r"[a-z0-9]{4,}")
_STOPWORDS = frozenset(
    {
        "para",
        "como",
        "sobre",
        "mais",
        "menos",
        "isso",
        "essa",
        "esse",
        "aqui",
        "agora",
        "depois",
        "antes",
        "voce",
        "fazer",
        "meta",
        "objetivo",
        "acompanhar",
        "verificar",
        "checar",
        "with",
        "from",
        "that",
        "this",
        "your",
        "about",
        "into",
        "have",
        "will",
        "track",
        "check",
        "goal",
        "objective",
    }
)


def _utcnow(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    return now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)


def _db_dt(engine: Engine, value: datetime) -> datetime:
    utc_val = _utcnow(value)
    return utc_val.replace(tzinfo=None) if engine.dialect.name == "sqlite" else utc_val


def _keywords(text: str) -> list[str]:
    norm = unicodedata.normalize("NFKD", str(text or "").lower())
    ascii_text = "".join(ch for ch in norm if not unicodedata.combining(ch))
    seen: list[str] = []
    for tok in _TOKEN_RE.findall(ascii_text):
        if tok not in _STOPWORDS and tok not in seen:
            seen.append(tok)
    return seen[:6]


def classify_tracking_sources(
    tracking_config: Mapping[str, Any] | None,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Classify ``tracking_config.sources`` into ``(internal_sources, external_sources, unsupported_sources)``."""
    cfg = tracking_config if isinstance(tracking_config, Mapping) else {}
    raw_sources = cfg.get("sources")
    if not isinstance(raw_sources, Sequence) or isinstance(raw_sources, (str, bytes)):
        return (("conversations", "projects", "agent_memories", "scheduled_chat_tasks"), (), ())

    internal: list[str] = []
    external: list[str] = []
    unsupported: list[str] = []

    for raw in raw_sources:
        label = str(raw or "").strip()
        if not label:
            continue
        low = label.lower()
        if any(low.startswith(prefix) for prefix in _UNSUPPORTED_HINTS):
            unsupported.append(label)
        elif low in _INTERNAL_SOURCE_ALIASES or low.startswith("internal:"):
            internal.append(label)
        else:
            external.append(label)

    if not internal and not external and not unsupported:
        return (("conversations", "projects", "agent_memories", "scheduled_chat_tasks"), (), ())

    return (tuple(internal), tuple(external), tuple(unsupported))


@dataclass(frozen=True, slots=True)
class ObjectiveCheckEvidence:
    source: str
    kind: str
    checked_at: str
    items_scanned: int
    highlights: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "kind": self.kind,
            "checked_at": self.checked_at,
            "items_scanned": int(self.items_scanned),
            "highlights": list(self.highlights),
        }


@dataclass(frozen=True, slots=True)
class ObjectiveCheckResult:
    objective_id: str
    status: ObjectiveCheckStatus
    summary: str
    evidence: tuple[ObjectiveCheckEvidence, ...] = ()
    has_material_update: bool = False
    unverified_external_sources: tuple[str, ...] = ()
    recommended_action: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "objective_id": self.objective_id,
            "status": self.status,
            "summary": self.summary,
            "evidence": [e.to_dict() for e in self.evidence],
            "has_material_update": self.has_material_update,
            "unverified_external_sources": list(self.unverified_external_sources),
            "recommended_action": dict(self.recommended_action) if self.recommended_action else None,
        }


class ObjectiveCheckExecutor:
    """Runs real verifiable checks for Pulse objectives and records external orchestrated check outcomes."""

    def __init__(self, engine: Engine, store: PulseStore) -> None:
        self._engine = engine
        self._store = store

    def _scan_internal_sources(
        self,
        user_id: str,
        objective: PulseObjective,
        *,
        since: datetime,
        now: datetime,
    ) -> tuple[list[ObjectiveCheckEvidence], bool, list[str]]:
        since_db = _db_dt(self._engine, since)
        checked_iso = now.isoformat()
        kws = _keywords(f"{objective.title} {objective.description}")
        evidence: list[ObjectiveCheckEvidence] = []
        highlights_all: list[str] = []

        with self._engine.connect() as conn:
            # 1) Conversations & messages
            conv_stmt = select(
                conversations.c.conversation_id,
                conversations.c.title,
                conversations.c.state,
                conversations.c.updated_at,
            ).where(
                conversations.c.user_id == user_id,
                conversations.c.updated_at >= since_db,
            )
            if objective.project_id:
                conv_stmt = conv_stmt.where(conversations.c.project_id == objective.project_id)
            conv_rows = conn.execute(conv_stmt.order_by(conversations.c.updated_at.desc()).limit(25)).mappings().all()

            matched_conv_highlights: list[str] = []
            for crow in conv_rows:
                title = str(crow.get("title") or "").strip()
                low_title = title.lower()
                if objective.project_id or not kws or any(kw in low_title for kw in kws):
                    if title:
                        matched_conv_highlights.append(f"Conversa '{title[:80]}' ({crow.get('state')})")

            msg_count = int(
                conn.execute(
                    select(func.count(conversation_messages.c.message_id)).where(
                        conversation_messages.c.user_id == user_id,
                        conversation_messages.c.created_at >= since_db,
                    )
                ).scalar()
                or 0
            )
            evidence.append(
                ObjectiveCheckEvidence(
                    source="conversations",
                    kind="internal",
                    checked_at=checked_iso,
                    items_scanned=len(conv_rows) + msg_count,
                    highlights=tuple(matched_conv_highlights[:3]),
                )
            )
            highlights_all.extend(matched_conv_highlights[:2])

            # 2) Projects & recent turns / code runs
            proj_stmt = select(
                projects.c.project_id,
                projects.c.name,
                projects.c.updated_at,
            ).where(
                projects.c.user_id == user_id,
                projects.c.archived_at.is_(None),
            )
            if objective.project_id:
                proj_stmt = proj_stmt.where(projects.c.project_id == objective.project_id)
            proj_rows = conn.execute(proj_stmt.limit(15)).mappings().all()

            turn_count = int(
                conn.execute(
                    select(func.count(conversation_turns.c.turn_id)).where(
                        conversation_turns.c.user_id == user_id,
                        conversation_turns.c.updated_at >= since_db,
                    )
                ).scalar()
                or 0
            )
            code_run_count = int(
                conn.execute(
                    select(func.count(code_mode_runs.c.run_id)).where(
                        code_mode_runs.c.user_id == user_id,
                        code_mode_runs.c.updated_at >= since_db,
                    )
                ).scalar()
                or 0
            )
            proj_highlights: list[str] = []
            if code_run_count > 0:
                proj_highlights.append(f"{code_run_count} execução(ões) de código recente(s)")
            evidence.append(
                ObjectiveCheckEvidence(
                    source="projects_and_runs",
                    kind="internal",
                    checked_at=checked_iso,
                    items_scanned=len(proj_rows) + turn_count + code_run_count,
                    highlights=tuple(proj_highlights[:3]),
                )
            )
            highlights_all.extend(proj_highlights[:2])

            # 3) Agent memories
            mem_stmt = select(
                agent_memories.c.memory_id,
                agent_memories.c.fact,
                agent_memories.c.updated_at,
            ).where(
                agent_memories.c.user_id == user_id,
                agent_memories.c.status == "active",
                agent_memories.c.superseded_by.is_(None),
                agent_memories.c.updated_at >= since_db,
            )
            if objective.project_id:
                mem_stmt = mem_stmt.where(
                    or_(
                        agent_memories.c.project_id == objective.project_id,
                        agent_memories.c.project_id.is_(None),
                    )
                )
            mem_rows = conn.execute(mem_stmt.order_by(agent_memories.c.updated_at.desc()).limit(25)).mappings().all()
            mem_highlights: list[str] = []
            for mrow in mem_rows:
                fact = " ".join(str(mrow.get("fact") or "").split()).strip()
                if not fact:
                    continue
                if objective.project_id or not kws or any(kw in fact.lower() for kw in kws):
                    mem_highlights.append(fact[:100])
            evidence.append(
                ObjectiveCheckEvidence(
                    source="agent_memories",
                    kind="internal",
                    checked_at=checked_iso,
                    items_scanned=len(mem_rows),
                    highlights=tuple(mem_highlights[:3]),
                )
            )
            highlights_all.extend(mem_highlights[:2])

            # 4) Scheduled tasks & Pulse events
            sched_count = int(
                conn.execute(
                    select(func.count(scheduled_chat_tasks.c.schedule_id)).where(
                        scheduled_chat_tasks.c.user_id == user_id,
                        scheduled_chat_tasks.c.updated_at >= since_db,
                    )
                ).scalar()
                or 0
            )
            ev_count = int(
                conn.execute(
                    select(func.count(pulse_events.c.id)).where(
                        pulse_events.c.user_id == user_id,
                        pulse_events.c.pulse_id == objective.pulse_id,
                        pulse_events.c.created_at >= since_db,
                    )
                ).scalar()
                or 0
            )
            evidence.append(
                ObjectiveCheckEvidence(
                    source="schedules_and_events",
                    kind="internal",
                    checked_at=checked_iso,
                    items_scanned=sched_count + ev_count,
                    highlights=(),
                )
            )

        has_material = len(highlights_all) > 0
        return evidence, has_material, highlights_all

    def check_objective(
        self,
        user_id: str,
        pulse: PulseInstance,
        objective: PulseObjective,
        *,
        now: datetime | None = None,
        persist: bool = True,
    ) -> ObjectiveCheckResult:
        """Execute a verifiable check on ``objective`` respecting P1-1 honesty invariants."""
        utc_now = _utcnow(now)
        since = objective.last_checked_at or (utc_now - timedelta(hours=24))
        internal_sources, external_sources, unsupported_sources = classify_tracking_sources(
            objective.tracking_config
        )
        lang_en = str(pulse.response_language or "").strip().lower().startswith("en")

        try:
            evidence: list[ObjectiveCheckEvidence] = []
            has_material = False
            highlights: list[str] = []

            if internal_sources:
                evidence, has_material, highlights = self._scan_internal_sources(
                    user_id,
                    objective,
                    since=since,
                    now=utc_now,
                )

            if unsupported_sources and not internal_sources and not external_sources:
                src_list = ", ".join(unsupported_sources[:4])
                summary = (
                    f"Configured sources ({src_list}) are not supported in the current environment."
                    if lang_en
                    else f"Fontes configuradas ({src_list}) não são suportadas no ambiente atual."
                )
                result = ObjectiveCheckResult(
                    objective_id=objective.objective_id,
                    status="unsupported",
                    summary=summary[:500],
                    evidence=(),
                    has_material_update=False,
                    unverified_external_sources=unsupported_sources,
                    recommended_action=None,
                )
            elif external_sources and not internal_sources:
                src_list = ", ".join(external_sources[:4])
                summary = (
                    f"External sources ({src_list}) require an active search run; tap to check now."
                    if lang_en
                    else f"Fontes externas ({src_list}) exigem uma busca ativa; toque para executar a checagem agora."
                )
                result = ObjectiveCheckResult(
                    objective_id=objective.objective_id,
                    status="needs_execution",
                    summary=summary[:500],
                    evidence=(),
                    has_material_update=False,
                    unverified_external_sources=external_sources,
                    recommended_action={
                        "kind": "investigation",
                        "objective_id": objective.objective_id,
                        "external_sources": list(external_sources),
                    },
                )
            elif external_sources and internal_sources:
                src_list = ", ".join(external_sources[:4])
                scanned_total = sum(e.items_scanned for e in evidence)
                if highlights:
                    detail = "; ".join(highlights[:2])
                    summary = (
                        f"Internal context checked ({scanned_total} items: {detail}). "
                        f"External sources ({src_list}) still require an active run."
                        if lang_en
                        else f"Contexto interno verificado ({scanned_total} itens: {detail}). "
                        f"Fontes externas ({src_list}) ainda exigem busca ativa."
                    )
                else:
                    summary = (
                        f"Internal context checked ({scanned_total} items, no internal changes). "
                        f"External sources ({src_list}) were not queried yet and require an active run."
                        if lang_en
                        else f"Contexto interno verificado ({scanned_total} itens, sem novidades internas). "
                        f"Fontes externas ({src_list}) ainda não foram consultadas e exigem busca ativa."
                    )
                result = ObjectiveCheckResult(
                    objective_id=objective.objective_id,
                    status="partial",
                    summary=summary[:500],
                    evidence=tuple(evidence),
                    has_material_update=has_material,
                    unverified_external_sources=external_sources,
                    recommended_action={
                        "kind": "investigation",
                        "objective_id": objective.objective_id,
                        "external_sources": list(external_sources),
                    },
                )
            else:
                scanned_total = sum(e.items_scanned for e in evidence)
                if highlights:
                    detail = "; ".join(highlights[:2])
                    summary = (
                        f"Checked internal sources ({scanned_total} items): {detail}."
                        if lang_en
                        else f"Fontes internas verificadas ({scanned_total} itens): {detail}."
                    )
                else:
                    summary = (
                        f"Checked internal sources ({scanned_total} items scanned); no new updates since last check."
                        if lang_en
                        else f"Fontes internas verificadas ({scanned_total} itens analisados); sem atualizações desde a última checagem."
                    )
                result = ObjectiveCheckResult(
                    objective_id=objective.objective_id,
                    status="success",
                    summary=summary[:500],
                    evidence=tuple(evidence),
                    has_material_update=has_material,
                    unverified_external_sources=(),
                    recommended_action=None,
                )
        except Exception as exc:
            _LOGGER.warning(
                "Objective check failed for user=%s objective=%s: %s",
                user_id,
                objective.objective_id,
                exc,
                exc_info=True,
            )
            reason = str(exc).strip()[:160] or exc.__class__.__name__
            summary = (
                f"Objective check failed: {reason}"
                if lang_en
                else f"Falha ao verificar a meta: {reason}"
            )
            result = ObjectiveCheckResult(
                objective_id=objective.objective_id,
                status="failed",
                summary=summary[:500],
                evidence=(),
                has_material_update=False,
                unverified_external_sources=external_sources,
                recommended_action=None,
            )

        if persist:
            updated_obj = self._store.record_objective_check(
                user_id,
                objective.objective_id,
                status=result.status,
                summary=result.summary,
                evidence=[e.to_dict() for e in result.evidence],
                checked_at=utc_now,
            )
            self._store.emit_event(
                user_id,
                objective.pulse_id,
                "pulse.objective.updated",
                {
                    "objective_id": updated_obj.objective_id,
                    "status": updated_obj.status,
                    "last_check_status": updated_obj.last_check_status,
                    "last_checked_at": (
                        updated_obj.last_checked_at.isoformat() if updated_obj.last_checked_at else None
                    ),
                    "next_check_at": (
                        updated_obj.next_check_at.isoformat() if updated_obj.next_check_at else None
                    ),
                    "last_check_summary": updated_obj.last_check_summary,
                },
                created_at=utc_now,
            )

        return result

    def record_external_check_result(
        self,
        user_id: str,
        objective_id: str,
        *,
        pulse: PulseInstance | None = None,
        status: ObjectiveCheckStatus,
        summary: str,
        evidence: Sequence[Mapping[str, Any]] = (),
        source_links: Sequence[Mapping[str, Any]] = (),
        error_reason: str | None = None,
        deliver_to_chat: bool = True,
        quick_actions: Mapping[str, Any] | None = None,
        initiative_id: str | None = None,
        now: datetime | None = None,
    ) -> PulseObjective:
        """Close the external orchestrated objective-check loop (P1-3).

        - Updates ``pulse_objectives`` (advancing ``last_checked_at`` ONLY when ``status in ('success', 'partial')``
          and real evidence is provided; preserving previous ``last_checked_at`` and applying safe backoff on failure).
        - Publishes a natural conversational chat message into the Pulse's primary conversation.
        - Emits SSE event ``pulse.objective.updated``.
        """
        utc_now = _utcnow(now)
        objective = self._store.get_objective(user_id, objective_id)
        resolved_pulse = pulse or self._store.get_pulse(user_id, objective.pulse_id)
        lang_en = str(resolved_pulse.response_language or "").strip().lower().startswith("en")

        clean_status = str(status or "failed").strip().lower()
        clean_evidence = [dict(e) for e in evidence if isinstance(e, Mapping)]

        if clean_status in ("success", "partial") and not clean_evidence:
            clean_status = "failed"
            if not error_reason:
                error_reason = (
                    "No verifiable external evidence was recorded."
                    if lang_en
                    else "Nenhuma evidência externa verificável foi registrada."
                )

        if clean_status == "failed" or error_reason:
            clean_status = "failed"
            reason = str(error_reason or summary or "Fonte externa indisponível").strip()[:280]
            final_summary = (
                f"External check failed for '{objective.title}': {reason}"
                if lang_en
                else f"A checagem externa de '{objective.title}' falhou: {reason}"
            )[:500]
            cadence = objective.cadence_minutes
            backoff_minutes = min(cadence, 60) if cadence is not None else 60
            next_check = utc_now + timedelta(minutes=backoff_minutes)
            updated_obj = self._store.record_objective_check(
                user_id,
                objective.objective_id,
                status="failed",
                summary=final_summary,
                evidence=clean_evidence,
                checked_at=utc_now,
                next_check_at=next_check,
            )
            chat_text = (
                f"I couldn't complete the external check for **{objective.title}**: {reason}. "
                f"I kept the previous verified timestamp and will retry automatically in {backoff_minutes} min."
                if lang_en
                else f"Não consegui concluir a busca externa de **{objective.title}**: {reason}. "
                f"Mantive o horário da última verificação confirmada e vou tentar novamente em {backoff_minutes} min."
            )
        elif clean_status == "unsupported":
            reason = str(
                summary
                or (
                    "No verifiable external tools were available to query the configured sources."
                    if lang_en
                    else "Nenhuma ferramenta externa verificável foi executada para consultar as fontes configuradas."
                )
            ).strip()[:450]
            final_summary = reason[:500]
            cadence = objective.cadence_minutes
            next_check = utc_now + timedelta(minutes=cadence) if cadence is not None else None
            updated_obj = self._store.record_objective_check(
                user_id,
                objective.objective_id,
                status="unsupported",
                summary=final_summary,
                evidence=[],
                checked_at=utc_now,
                next_check_at=next_check,
            )
            chat_text = (
                f"I couldn't verify external sources for **{objective.title}**: {reason} "
                "I kept the previous verified timestamp."
                if lang_en
                else f"Não foi possível verificar fontes externas para **{objective.title}**: {reason} "
                "Mantive o horário da última verificação confirmada."
            )
        else:
            final_summary = str(summary or "").strip()[:500]
            if not final_summary:
                final_summary = (
                    f"External check finished for '{objective.title}'."
                    if lang_en
                    else f"Checagem externa concluída para '{objective.title}'."
                )
            next_check = (
                utc_now + timedelta(minutes=objective.cadence_minutes)
                if objective.cadence_minutes is not None
                else None
            )
            updated_obj = self._store.record_objective_check(
                user_id,
                objective.objective_id,
                status=clean_status,
                summary=final_summary,
                evidence=clean_evidence,
                checked_at=utc_now,
                next_check_at=next_check,
            )
            chat_text = (
                f"Update on **{objective.title}**: {final_summary}"
                if lang_en
                else f"Atualização sobre **{objective.title}**: {final_summary}"
            )

        if deliver_to_chat:
            msg_metadata: dict[str, Any] = {"objective_id": updated_obj.objective_id}
            if initiative_id:
                msg_metadata["source_initiative_id"] = initiative_id
            previews = build_safe_link_previews(
                content=chat_text,
                source_links=source_links,
            )
            if previews:
                msg_metadata["link_previews"] = previews
            if isinstance(quick_actions, Mapping) and quick_actions.get("options"):
                qa_block = dict(quick_actions)
                qa_block.setdefault("action_group_id", f"actgrp_{uuid.uuid4().hex[:12]}")
                qa_block.setdefault("objective_id", updated_obj.objective_id)
                if initiative_id:
                    qa_block.setdefault("initiative_id", initiative_id)
                qa_block.setdefault("resolved_option_id", None)
                qa_block.setdefault("resolved_at", None)
                qa_block.setdefault("resolved_via", None)
                qa_block.setdefault("resolved_by_message_id", None)
                msg_metadata["proactive_actions"] = qa_block
            try:
                deliver_proactive_chat_message(
                    self._engine,
                    user_id=user_id,
                    pulse=resolved_pulse,
                    content=chat_text,
                    metadata=msg_metadata,
                    now=utc_now,
                )
            except Exception:
                _LOGGER.warning(
                    "Could not deliver external objective check chat update for objective=%s",
                    updated_obj.objective_id,
                    exc_info=True,
                )

        self._store.emit_event(
            user_id,
            updated_obj.pulse_id,
            "pulse.objective.updated",
            {
                "objective_id": updated_obj.objective_id,
                "status": updated_obj.status,
                "last_check_status": updated_obj.last_check_status,
                "last_checked_at": (
                    updated_obj.last_checked_at.isoformat() if updated_obj.last_checked_at else None
                ),
                "next_check_at": (
                    updated_obj.next_check_at.isoformat() if updated_obj.next_check_at else None
                ),
                "last_check_summary": updated_obj.last_check_summary,
                "initiative_id": initiative_id,
            },
            created_at=utc_now,
        )
        return updated_obj


__all__ = [
    "ObjectiveCheckEvidence",
    "ObjectiveCheckExecutor",
    "ObjectiveCheckResult",
    "classify_tracking_sources",
]
