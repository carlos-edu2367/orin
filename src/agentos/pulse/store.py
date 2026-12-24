"""SQLAlchemy Core persistence store for Pulse instances, objectives, initiatives, cursors, and events."""

from __future__ import annotations

import base64
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
import json
import re
import time
from typing import Any
import unicodedata
import uuid

from sqlalchemy import and_, case, delete, desc, func, insert, or_, select, update
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError, OperationalError

from agentos.i18n.language import normalize_response_language
from agentos.persistence.postgres.schema import (
    conversation_turns,
    projects,
    pulse_events,
    pulse_feedback_signals,
    pulse_initiatives,
    pulse_instances,
    pulse_objectives,
    pulse_observation_cursors,
    pulse_preference_weights,
)

from .models import (
    PulseConflictError,
    PulseEventRecord,
    PulseInitiative,
    PulseInstance,
    PulseNotFoundError,
    PulseObjective,
    PulsePrimaryDeleteError,
    PulseValidationError,
    VALID_INITIATIVE_KINDS,
    VALID_INITIATIVE_STATES,
    VALID_INITIATIVE_URGENCIES,
    VALID_MASCOT_FAMILIES,
    VALID_OBJECTIVE_CATEGORIES,
    VALID_OBJECTIVE_CHECK_STATUSES,
    VALID_OBJECTIVE_HORIZONS,
    VALID_OBJECTIVE_ORIGINS,
    VALID_OBJECTIVE_PRIORITIES,
    VALID_OBJECTIVE_SOURCES,
    VALID_OBJECTIVE_STATUSES,
    VALID_PULSE_CYCLE_OUTCOMES,
    VALID_PULSE_EVENT_TYPES,
    VALID_PULSE_STATUSES,
)
from .session_mode import SESSION_PERMISSION_MODES, clean_session_permission_mode
from .persona import (
    DEFAULT_DISPLAY_NAME,
    DEFAULT_MOOD,
    DEFAULT_TRAITS,
    MAX_STYLE_NOTES,
    VALID_BOND_STAGES,
    bond_stage_for_affinity,
    clamp_traits,
    compile_persona_rubric,
    validate_display_name,
    validate_style_note,
)
from .soul_sync import validate_pulse_slug
from .templates import (
    DEFAULT_QUIET_HOURS,
    _resolve_local_timezone_name,
    default_quiet_hours,
    get_template,
    parse_pulse_from_prompt,
)

_UNSET: Any = object()
_NON_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
_PENDING_INITIATIVE_STATES = ("evaluating", "running", "awaiting_approval", "ready")
_ACTIVE_ORCHESTRATION_TURN_STATES = (
    "queued",
    "starting",
    "running",
    "streaming",
    "waiting_user",
    "pending",
    "paused",
)
_SQLITE_LOCK_RETRY_BACKOFFS: tuple[float, ...] = (0.05, 0.15, 0.35)


def _not_chat_only_clause() -> Any:
    """SQL counterpart of ``not PulseInitiative.chat_only``."""
    raw = pulse_initiatives.c.metadata_json
    payload = case((func.json_valid(raw) == 1, raw), else_="{}")
    return or_(
        func.coalesce(func.json_extract(payload, "$.informational_only"), 0) != 1,
        func.trim(func.coalesce(func.json_extract(payload, "$.chat_message_id"), "")) == "",
    )


def _is_transient_sqlite_lock(exc: OperationalError) -> bool:
    """Detect transient SQLite lock/busy errors strictly from the driver exception ``exc.orig``."""
    orig = getattr(exc, "orig", None)
    if orig is None:
        return False
    code = getattr(orig, "sqlite_errorcode", None)
    if code in (5, 6):  # SQLITE_BUSY=5, SQLITE_LOCKED=6
        return True
    orig_msg = str(orig).lower()
    return ("locked" in orig_msg) or ("busy" in orig_msg)


def compute_next_review_at(
    target_date: datetime | None,
    *,
    now: datetime | None = None,
) -> datetime:
    """Compute the next review timestamp for an active goal with cadence tightening near deadline.

    - ``target_date`` missing or > 30 days away: weekly (7 days)
    - 8 to 30 days away: every 3 days
    - <= 7 days away (including overdue): daily (1 day)
    """
    utc_now = _utcnow(now)
    if target_date is None:
        return utc_now + timedelta(days=7)
    due = _utcnow(target_date)
    remaining_days = (due - utc_now).total_seconds() / 86400.0
    if remaining_days <= 7.0:
        return utc_now + timedelta(days=1)
    if remaining_days <= 30.0:
        return utc_now + timedelta(days=3)
    return utc_now + timedelta(days=7)

_PRIORITY_ALIASES: dict[str, str] = {
    "critica": "critical",
    "critico": "critical",
    "urgente": "critical",
    "urgent": "critical",
    "maxima": "critical",
    "maximo": "critical",
    "alta": "high",
    "alto": "high",
    "media": "normal",
    "medio": "normal",
    "padrao": "normal",
    "estandar": "normal",
    "standard": "normal",
    "medium": "normal",
    "moderate": "normal",
    "moderada": "normal",
    "moderado": "normal",
    "baixa": "low",
    "baixo": "low",
    "baja": "low",
    "bajo": "low",
}

_HORIZON_ALIASES: dict[str, str] = {
    "curto": "short_term",
    "curto_prazo": "short_term",
    "corto": "short_term",
    "corto_prazo": "short_term",
    "corto_plazo": "short_term",
    "short": "short_term",
    "short_term": "short_term",
    "medio": "mid_term",
    "medio_prazo": "mid_term",
    "medio_plazo": "mid_term",
    "medium": "mid_term",
    "medium_term": "mid_term",
    "mid": "mid_term",
    "mid_term": "mid_term",
    "longo": "long_term",
    "longo_prazo": "long_term",
    "largo": "long_term",
    "largo_prazo": "long_term",
    "largo_plazo": "long_term",
    "long": "long_term",
    "long_term": "long_term",
    "continuo": "ongoing",
    "continua": "ongoing",
    "continuo_prazo": "ongoing",
    "permanente": "ongoing",
    "continuous": "ongoing",
    "indefinido": "ongoing",
    "ongoing": "ongoing",
}

_CATEGORY_ALIASES: dict[str, str] = {
    "saude": "health",
    "salud": "health",
    "relacionamentos": "relationships",
    "relacionamento": "relationships",
    "relaciones": "relationships",
    "relacion": "relationships",
    "social": "relationships",
    "financas": "finance",
    "financeiro": "finance",
    "financeira": "finance",
    "finanzas": "finance",
    "dinheiro": "finance",
    "dinero": "finance",
    "carreira": "career",
    "trabalho": "career",
    "carrera": "career",
    "trabajo": "career",
    "work": "career",
    "profissional": "career",
    "profesional": "career",
    "interesses": "interests",
    "interesse": "interests",
    "intereses": "interests",
    "interes": "interests",
    "hobbies": "interests",
    "hobby": "interests",
    "lazer": "interests",
    "produtividade": "productivity",
    "productividad": "productivity",
    "personalizado": "custom",
    "personalizada": "custom",
    "outro": "custom",
    "outros": "custom",
    "otro": "custom",
    "otros": "custom",
    "geral": "custom",
    "general": "custom",
    "other": "custom",
}


def _normalize_enum_token(raw: str | None) -> str:
    text = unicodedata.normalize("NFKD", str(raw or "").strip().lower())
    ascii_text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[\s\-]+", "_", ascii_text).strip("_")


def normalize_objective_priority(raw: str | None, *, default: str = "normal") -> str:
    token = _normalize_enum_token(raw)
    if not token:
        return default
    resolved = _PRIORITY_ALIASES.get(token, token)
    if resolved not in VALID_OBJECTIVE_PRIORITIES:
        raise PulseValidationError(f"Invalid priority: {raw!r}")
    return resolved


def normalize_objective_horizon(raw: str | None, *, default: str = "mid_term") -> str:
    token = _normalize_enum_token(raw)
    if not token:
        return default
    resolved = _HORIZON_ALIASES.get(token, token)
    if resolved not in VALID_OBJECTIVE_HORIZONS:
        raise PulseValidationError(f"Invalid horizon: {raw!r}")
    return resolved


def normalize_objective_category(raw: str | None, *, default: str = "custom") -> str:
    token = _normalize_enum_token(raw)
    if not token:
        return default
    resolved = _CATEGORY_ALIASES.get(token, token)
    if resolved not in VALID_OBJECTIVE_CATEGORIES:
        raise PulseValidationError(f"Invalid category: {raw!r}")
    return resolved


def _utcnow(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    return now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)


def _db_dt(engine: Engine, value: datetime | None) -> datetime | None:
    if value is None:
        return None
    utc_val = _utcnow(value)
    if engine.dialect.name == "sqlite":
        return utc_val.replace(tzinfo=None)
    return utc_val


def _ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _loads_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                return loaded
        except ValueError:
            pass
    return {}


def _loads_json_list(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return list(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, list):
                return loaded
        except ValueError:
            pass
    return []


def _dumps_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _slugify(value: str) -> str:
    lowered = str(value or "").strip().lower()
    slug = _NON_SLUG_RE.sub("-", lowered).strip("-_")
    if not slug or not slug[0].isalnum():
        slug = f"pulse-{uuid.uuid4().hex[:6]}"
    return slug[:56].rstrip("-_") or f"pulse-{uuid.uuid4().hex[:6]}"


def _encode_feed_cursor(created_at: datetime, initiative_id: str) -> str:
    payload = _dumps_json({"created_at": _utcnow(created_at).isoformat(), "initiative_id": initiative_id})
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")


def _decode_feed_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
        data = json.loads(raw)
        created_at = _ensure_utc(datetime.fromisoformat(str(data["created_at"])))
        initiative_id = str(data["initiative_id"]).strip()
        if created_at is None or not initiative_id:
            raise ValueError("missing fields")
        return created_at, initiative_id
    except Exception as exc:  # noqa: BLE001
        raise PulseValidationError(f"Invalid feed cursor: {cursor!r}") from exc


def _notify_user_activity(user_id: str) -> None:
    try:
        from agentos.events.signal_bus import get_activity_signal_bus

        get_activity_signal_bus().notify(f"user:{user_id}")
    except Exception:  # noqa: BLE001 - notification failure never breaks persistence
        pass


class PulseStore:
    """Profile-isolated persistence layer for Pulse instances, objectives, initiatives, and audit events."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    # ------------------------------------------------------------------
    # Row hydration helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_instance(
        row: Mapping[str, Any],
        *,
        pending_initiatives_count: int = 0,
        awaiting_user_initiatives_count: int = 0,
        active_objectives_count: int = 0,
        suggested_objectives_count: int = 0,
    ) -> PulseInstance:
        traits = clamp_traits(_loads_json_dict(row.get("traits_json")))
        style_notes = tuple(str(n) for n in _loads_json_list(row.get("style_notes_json")) if isinstance(n, str))
        scoped_projects = tuple(
            str(pid) for pid in _loads_json_list(row.get("scoped_project_ids_json")) if isinstance(pid, str) and pid
        )
        mascot_config = _loads_json_dict(row.get("mascot_config_json"))
        raw_quiet = row.get("quiet_hours_json")
        quiet_hours = _loads_json_dict(raw_quiet) if raw_quiet is not None else None
        raw_last_cycle = row.get("last_cycle_json")
        last_cycle = _loads_json_dict(raw_last_cycle) if raw_last_cycle else None
        if last_cycle is not None and not last_cycle:
            last_cycle = None
        return PulseInstance(
            pulse_id=str(row["pulse_id"]),
            user_id=str(row["user_id"]),
            slug=str(row["slug"]),
            is_primary=bool(row.get("is_primary")),
            display_name=str(row.get("display_name") or DEFAULT_DISPLAY_NAME),
            user_nickname=str(row["user_nickname"]) if row.get("user_nickname") else None,
            response_language=str(row["response_language"]) if row.get("response_language") else None,
            template_id=str(row["template_id"]) if row.get("template_id") else None,
            role_summary=str(row["role_summary"]) if row.get("role_summary") else None,
            status=str(row.get("status") or "active"),
            autonomy_level=int(row.get("autonomy_level") if row.get("autonomy_level") is not None else 2),
            session_permission_mode=clean_session_permission_mode(row.get("session_permission_mode")),
            mascot_family=str(row.get("mascot_family") or "orb"),
            mascot_preset=str(row.get("mascot_preset") or "aura"),
            mascot_config=mascot_config,
            traits=traits,
            bond_stage=str(row.get("bond_stage") or "buddy"),
            affinity_score=float(row.get("affinity_score") if row.get("affinity_score") is not None else 25.0),
            current_mood=str(row.get("current_mood") or DEFAULT_MOOD),
            style_notes=style_notes,
            compiled_rubric=str(row.get("compiled_rubric") or ""),
            interaction_count=int(row.get("interaction_count") or 0),
            soul_sha256=str(row["soul_sha256"]) if row.get("soul_sha256") else None,
            scoped_project_ids=scoped_projects,
            reflection_provider=str(row["reflection_provider"]) if row.get("reflection_provider") else None,
            reflection_model_id=str(row["reflection_model_id"]) if row.get("reflection_model_id") else None,
            daily_token_budget=int(
                row.get("daily_token_budget") if row.get("daily_token_budget") is not None else 250_000
            ),
            tokens_used_today=int(row.get("tokens_used_today") or 0),
            tokens_usage_date=str(row["tokens_usage_date"]) if row.get("tokens_usage_date") else None,
            check_interval_minutes=int(
                row.get("check_interval_minutes") if row.get("check_interval_minutes") is not None else 15
            ),
            deep_reflect_hours=int(
                row.get("deep_reflect_hours") if row.get("deep_reflect_hours") is not None else 6
            ),
            quiet_hours=quiet_hours,
            feed_instructions=(
                str(row["feed_instructions"]) if row.get("feed_instructions") is not None else None
            ),
            feed_instructions_dismissed=bool(row.get("feed_instructions_dismissed")),
            primary_conversation_id=(
                str(row["primary_conversation_id"]) if row.get("primary_conversation_id") else None
            ),
            cycle_lease_owner=str(row["cycle_lease_owner"]) if row.get("cycle_lease_owner") else None,
            cycle_lease_until=_ensure_utc(row.get("cycle_lease_until")),
            created_at=_ensure_utc(row.get("created_at")),
            updated_at=_ensure_utc(row.get("updated_at")),
            last_observed_at=_ensure_utc(row.get("last_observed_at")),
            last_reflected_at=_ensure_utc(row.get("last_reflected_at")),
            last_deep_reflected_at=_ensure_utc(row.get("last_deep_reflected_at")),
            last_cycle=last_cycle,
            pending_initiatives_count=pending_initiatives_count,
            awaiting_user_initiatives_count=awaiting_user_initiatives_count,
            active_objectives_count=active_objectives_count,
            suggested_objectives_count=suggested_objectives_count,
        )

    @staticmethod
    def _row_to_objective(row: Mapping[str, Any]) -> PulseObjective:
        return PulseObjective(
            objective_id=str(row["objective_id"]),
            user_id=str(row["user_id"]),
            pulse_id=str(row["pulse_id"]),
            project_id=str(row["project_id"]) if row.get("project_id") else None,
            title=str(row["title"]),
            description=str(row.get("description") or ""),
            source_kind=str(row.get("source_kind") or "declared"),
            source_conversation_id=(
                str(row["source_conversation_id"]) if row.get("source_conversation_id") else None
            ),
            tainted=bool(row.get("tainted")),
            status=str(row.get("status") or "active"),
            priority=str(row.get("priority") or "normal"),
            horizon=str(row.get("horizon") or "mid_term"),
            autonomy_override=(
                int(row["autonomy_override"]) if row.get("autonomy_override") is not None else None
            ),
            freshness_score=float(row.get("freshness_score") if row.get("freshness_score") is not None else 1.0),
            last_signal_at=_ensure_utc(row.get("last_signal_at")),
            target_date=_ensure_utc(row.get("target_date")),
            category=str(row.get("category") or "custom"),
            cadence_minutes=(
                int(row["cadence_minutes"]) if row.get("cadence_minutes") is not None else None
            ),
            last_checked_at=_ensure_utc(row.get("last_checked_at")),
            next_check_at=_ensure_utc(row.get("next_check_at")),
            last_check_summary=(
                str(row["last_check_summary"]) if row.get("last_check_summary") is not None else None
            ),
            last_check_status=(
                str(row["last_check_status"]) if row.get("last_check_status") is not None else None
            ),
            last_check_evidence=tuple(
                dict(e) for e in _loads_json_list(row.get("last_check_evidence_json")) if isinstance(e, Mapping)
            ),
            tracking_config=_loads_json_dict(row.get("tracking_config_json")),
            origin=str(row.get("origin") or "user"),
            evidence_quote=(
                str(row["evidence_quote"]) if row.get("evidence_quote") is not None else None
            ),
            source_ref=(str(row["source_ref"]) if row.get("source_ref") is not None else None),
            next_review_at=_ensure_utc(row.get("next_review_at")),
            fingerprint=(str(row["fingerprint"]) if row.get("fingerprint") is not None else None),
            created_at=_ensure_utc(row.get("created_at")),
            updated_at=_ensure_utc(row.get("updated_at")),
        )

    @staticmethod
    def _row_to_initiative(row: Mapping[str, Any]) -> PulseInitiative:
        raw_scores = _loads_json_dict(row.get("scores_json"))
        scores: dict[str, float] = {}
        for k, v in raw_scores.items():
            try:
                scores[str(k)] = float(v)
            except (TypeError, ValueError):
                continue
        agents = tuple(str(a) for a in _loads_json_list(row.get("agents_involved_json")) if isinstance(a, str))
        tags = tuple(str(t) for t in _loads_json_list(row.get("topic_tags_json")) if isinstance(t, str))
        actions = tuple(
            dict(a) for a in _loads_json_list(row.get("actions_schema_json")) if isinstance(a, Mapping)
        )
        return PulseInitiative(
            initiative_id=str(row["initiative_id"]),
            user_id=str(row["user_id"]),
            pulse_id=str(row["pulse_id"]),
            objective_id=str(row["objective_id"]) if row.get("objective_id") else None,
            project_id=str(row["project_id"]) if row.get("project_id") else None,
            kind=str(row["kind"]),
            state=str(row.get("state") or "evaluating"),
            urgency=str(row.get("urgency") or "normal"),
            title=str(row["title"]),
            summary_markdown=str(row.get("summary_markdown") or ""),
            why_now=str(row.get("why_now") or ""),
            dedupe_key=str(row["dedupe_key"]),
            scores=scores,
            composite_score=float(row.get("composite_score") or 0.0),
            orchestrated_conversation_id=(
                str(row["orchestrated_conversation_id"]) if row.get("orchestrated_conversation_id") else None
            ),
            worktree_branch=str(row["worktree_branch"]) if row.get("worktree_branch") else None,
            agents_involved=agents,
            topic_tags=tags,
            tokens_spent=int(row.get("tokens_spent") or 0),
            tainted=bool(row.get("tainted")),
            actions_schema=actions,
            metadata=_loads_json_dict(row.get("metadata_json")),
            resolved_via=str(row["resolved_via"]) if row.get("resolved_via") else None,
            resolved_at=_ensure_utc(row.get("resolved_at")),
            snoozed_until=_ensure_utc(row.get("snoozed_until")),
            created_at=_ensure_utc(row.get("created_at")),
            updated_at=_ensure_utc(row.get("updated_at")),
        )

    @staticmethod
    def _row_to_event(row: Mapping[str, Any]) -> PulseEventRecord:
        return PulseEventRecord(
            id=int(row["id"]),
            user_id=str(row["user_id"]),
            pulse_id=str(row["pulse_id"]),
            event_type=str(row["event_type"]),
            payload=_loads_json_dict(row.get("payload_json")),
            created_at=_ensure_utc(row.get("created_at")),
        )

    # ------------------------------------------------------------------
    # Validation helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_user_id(user_id: str) -> str:
        uid = str(user_id or "").strip()
        if not uid:
            raise PulseValidationError("user_id must not be empty")
        return uid

    def _validate_owned_projects(self, conn: Connection, user_id: str, project_ids: Sequence[str]) -> tuple[str, ...]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw_pid in project_ids:
            pid = str(raw_pid or "").strip()
            if not pid:
                continue
            if pid not in seen:
                seen.add(pid)
                cleaned.append(pid)
        if not cleaned:
            return ()
        rows = conn.execute(
            select(projects.c.project_id).where(
                projects.c.user_id == user_id,
                projects.c.archived_at.is_(None),
                projects.c.project_id.in_(cleaned),
            )
        ).scalars().all()
        found = {str(r) for r in rows}
        missing = [pid for pid in cleaned if pid not in found]
        if missing:
            raise PulseNotFoundError(f"Project not found or not accessible for profile: {missing[0]}")
        return tuple(cleaned)

    def _require_pulse_row(self, conn: Connection, user_id: str, pulse_id: str) -> Mapping[str, Any]:
        row = (
            conn.execute(
                select(pulse_instances).where(
                    pulse_instances.c.pulse_id == pulse_id,
                    pulse_instances.c.user_id == user_id,
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise PulseNotFoundError(f"Pulse not found: {pulse_id}")
        return row

    def _unique_slug_in_conn(self, conn: Connection, user_id: str, base_slug: str, *, explicit: bool) -> str:
        clean = validate_pulse_slug(base_slug)
        if explicit:
            if clean == "main":
                raise PulseConflictError("Slug 'main' is reserved for the primary Pulse")
            exists = conn.execute(
                select(pulse_instances.c.pulse_id).where(
                    pulse_instances.c.user_id == user_id,
                    pulse_instances.c.slug == clean,
                )
            ).scalar()
            if exists is not None:
                raise PulseConflictError(f"Pulse slug already exists: {clean}")
            return clean

        candidate = "extra" if clean == "main" else clean
        existing = {
            str(s)
            for s in conn.execute(
                select(pulse_instances.c.slug).where(pulse_instances.c.user_id == user_id)
            ).scalars().all()
        }
        if candidate not in existing:
            return candidate
        for idx in range(2, 10_000):
            suffix = f"-{idx}"
            trimmed = candidate[: 63 - len(suffix)].rstrip("-_") or "pulse"
            next_slug = f"{trimmed}{suffix}"
            if next_slug not in existing:
                return validate_pulse_slug(next_slug)
        return validate_pulse_slug(f"pulse-{uuid.uuid4().hex[:8]}")

    # ------------------------------------------------------------------
    # Pulse instances CRUD
    # ------------------------------------------------------------------

    def get_primary(self, user_id: str) -> PulseInstance | None:
        uid = self._validate_user_id(user_id)
        with self._engine.connect() as conn:
            row = (
                conn.execute(
                    select(pulse_instances).where(
                        pulse_instances.c.user_id == uid,
                        pulse_instances.c.is_primary.is_(True),
                    )
                )
                .mappings()
                .first()
            )
            return self._row_to_instance(row) if row is not None else None

    def ensure_primary(self, user_id: str) -> PulseInstance:
        """Idempotently ensure and return the user's primary Pulse (handles partial-index races)."""
        uid = self._validate_user_id(user_id)
        existing = self.get_primary(uid)
        if existing is not None:
            return existing

        template = get_template("personal")
        now = _utcnow()
        now_db = _db_dt(self._engine, now)
        traits = clamp_traits(DEFAULT_TRAITS)
        rubric = compile_persona_rubric(
            traits,
            "buddy",
            (),
            display_name=DEFAULT_DISPLAY_NAME,
            role_summary=template.role_summary,
        )
        pulse_id = f"pulse_{uuid.uuid4().hex[:20]}"

        try:
            with self._engine.begin() as conn:
                conn.execute(
                    insert(pulse_instances).values(
                        pulse_id=pulse_id,
                        user_id=uid,
                        slug="main",
                        is_primary=True,
                        display_name=DEFAULT_DISPLAY_NAME,
                        user_nickname=None,
                        response_language=None,
                        template_id="personal",
                        role_summary=template.role_summary,
                        status="active",
                        autonomy_level=template.autonomy_level,
                        mascot_family=template.mascot_family,
                        mascot_preset=template.mascot_preset,
                        mascot_config_json=_dumps_json(template.mascot_config),
                        traits_json=_dumps_json(traits),
                        bond_stage="buddy",
                        affinity_score=25.0,
                        current_mood=DEFAULT_MOOD,
                        style_notes_json="[]",
                        compiled_rubric=rubric,
                        interaction_count=0,
                        soul_sha256=None,
                        scoped_project_ids_json="[]",
                        reflection_provider=None,
                        reflection_model_id=None,
                        daily_token_budget=template.daily_token_budget,
                        tokens_used_today=0,
                        tokens_usage_date=now.strftime("%Y-%m-%d"),
                        check_interval_minutes=template.check_interval_minutes,
                        deep_reflect_hours=template.deep_reflect_hours,
                        quiet_hours_json=_dumps_json(default_quiet_hours()),
                        primary_conversation_id=None,
                        cycle_lease_owner=None,
                        cycle_lease_until=None,
                        created_at=now_db,
                        updated_at=now_db,
                        last_observed_at=None,
                        last_reflected_at=None,
                        last_deep_reflected_at=None,
                    )
                )
        except IntegrityError:
            raced = self.get_primary(uid)
            if raced is not None:
                return raced
            raise

        created = self.get_primary(uid)
        assert created is not None
        return created

    def list_pulses(self, user_id: str) -> list[PulseInstance]:
        """List all Pulse instances for ``user_id``, primary first, with live initiative/objective counts."""
        uid = self._validate_user_id(user_id)
        with self._engine.connect() as conn:
            rows = (
                conn.execute(
                    select(pulse_instances)
                    .where(pulse_instances.c.user_id == uid)
                    .order_by(desc(pulse_instances.c.is_primary), pulse_instances.c.created_at.asc())
                )
                .mappings()
                .all()
            )
            if not rows:
                return []

            pulse_ids = [str(r["pulse_id"]) for r in rows]

            ready_for_user_expr = and_(
                pulse_initiatives.c.state == "ready",
                pulse_initiatives.c.kind.notin_(("feed_item", "daily_digest")),
                _not_chat_only_clause(),
            )
            awaiting_user_expr = or_(
                pulse_initiatives.c.state == "awaiting_approval",
                ready_for_user_expr,
            )
            pending_counts: dict[str, int] = {}
            awaiting_user_counts: dict[str, int] = {}
            for r in conn.execute(
                select(
                    pulse_initiatives.c.pulse_id,
                    func.count(),
                    func.coalesce(func.sum(case((awaiting_user_expr, 1), else_=0)), 0),
                )
                .where(
                    pulse_initiatives.c.user_id == uid,
                    pulse_initiatives.c.pulse_id.in_(pulse_ids),
                    or_(
                        pulse_initiatives.c.state.in_(("evaluating", "running", "awaiting_approval")),
                        ready_for_user_expr,
                    ),
                )
                .group_by(pulse_initiatives.c.pulse_id)
            ).all():
                pid_key = str(r[0])
                pending_counts[pid_key] = int(r[1])
                awaiting_user_counts[pid_key] = int(r[2] or 0)

            obj_rows = conn.execute(
                select(pulse_objectives.c.pulse_id, pulse_objectives.c.status, func.count())
                .where(
                    pulse_objectives.c.user_id == uid,
                    pulse_objectives.c.pulse_id.in_(pulse_ids),
                    pulse_objectives.c.status.in_(("active", "suggested")),
                )
                .group_by(pulse_objectives.c.pulse_id, pulse_objectives.c.status)
            ).all()
            active_obj_counts: dict[str, int] = {}
            suggested_obj_counts: dict[str, int] = {}
            for pid, status, cnt in obj_rows:
                if status == "active":
                    active_obj_counts[str(pid)] = int(cnt)
                elif status == "suggested":
                    suggested_obj_counts[str(pid)] = int(cnt)

            return [
                self._row_to_instance(
                    r,
                    pending_initiatives_count=pending_counts.get(str(r["pulse_id"]), 0),
                    awaiting_user_initiatives_count=awaiting_user_counts.get(str(r["pulse_id"]), 0),
                    active_objectives_count=active_obj_counts.get(str(r["pulse_id"]), 0),
                    suggested_objectives_count=suggested_obj_counts.get(str(r["pulse_id"]), 0),
                )
                for r in rows
            ]

    def get_pulse(self, user_id: str, pulse_id: str) -> PulseInstance:
        uid = self._validate_user_id(user_id)
        with self._engine.connect() as conn:
            row = self._require_pulse_row(conn, uid, pulse_id)
            return self._row_to_instance(row)

    def get_pulse_by_conversation(self, user_id: str, conversation_id: str) -> PulseInstance | None:
        uid = self._validate_user_id(user_id)
        cid = str(conversation_id or "").strip()
        if not cid:
            return None
        with self._engine.connect() as conn:
            row = (
                conn.execute(
                    select(pulse_instances).where(
                        pulse_instances.c.user_id == uid,
                        pulse_instances.c.primary_conversation_id == cid,
                    )
                )
                .mappings()
                .first()
            )
            return self._row_to_instance(row) if row is not None else None

    def create_extra_pulse(
        self,
        user_id: str,
        *,
        display_name: str | None = None,
        slug: str | None = None,
        template_id: str | None = None,
        from_prompt: str | None = None,
        role_summary: str | None = None,
        response_language: str | None = None,
        user_nickname: str | None = None,
        autonomy_level: int | None = None,
        mascot_family: str | None = None,
        mascot_preset: str | None = None,
        mascot_config: Mapping[str, Any] | None = None,
        traits: Mapping[str, float] | None = None,
        scoped_project_ids: Sequence[str] = (),
        daily_token_budget: int | None = None,
        check_interval_minutes: int | None = None,
        deep_reflect_hours: int | None = None,
        quiet_hours: Mapping[str, Any] | None = None,
        reflection_provider: str | None = None,
        reflection_model_id: str | None = None,
    ) -> PulseInstance:
        """Create an Extra Pulse instance with strict project ownership validation and optional ``from_prompt``."""
        uid = self._validate_user_id(user_id)
        parsed_prompt = parse_pulse_from_prompt(from_prompt) if from_prompt is not None and str(from_prompt).strip() else None

        resolved_template_id = template_id or (parsed_prompt.template_id if parsed_prompt is not None else None)
        template = get_template(resolved_template_id) if resolved_template_id is not None else get_template("personal")

        raw_name = display_name or (parsed_prompt.display_name if parsed_prompt is not None else template.display_name_default)
        try:
            clean_name = validate_display_name(raw_name)
        except ValueError as exc:
            raise PulseValidationError(str(exc)) from exc

        clean_nickname: str | None = None
        if user_nickname is not None and str(user_nickname).strip():
            try:
                clean_nickname = validate_display_name(user_nickname, allow_blank=True) or None
            except ValueError as exc:
                raise PulseValidationError(str(exc)) from exc

        clean_role = (
            str(role_summary).strip()[:280]
            if role_summary is not None and str(role_summary).strip()
            else (parsed_prompt.role_summary if parsed_prompt is not None else template.role_summary)
        )
        clean_lang = normalize_response_language(response_language) if response_language is not None else None

        resolved_autonomy = template.autonomy_level if autonomy_level is None else int(autonomy_level)
        if not (0 <= resolved_autonomy <= 4):
            raise PulseValidationError("autonomy_level must be between 0 and 4")

        resolved_family = str(mascot_family or template.mascot_family).strip().lower()
        if resolved_family not in VALID_MASCOT_FAMILIES:
            raise PulseValidationError(f"Invalid mascot_family: {mascot_family!r}")
        resolved_preset = str(mascot_preset or template.mascot_preset).strip()[:48] or template.mascot_preset
        resolved_mascot_cfg = dict(template.mascot_config)
        if isinstance(mascot_config, Mapping):
            resolved_mascot_cfg.update(mascot_config)

        resolved_budget = template.daily_token_budget if daily_token_budget is None else int(daily_token_budget)
        if resolved_budget < 0:
            raise PulseValidationError("daily_token_budget must be >= 0")

        resolved_interval = template.check_interval_minutes if check_interval_minutes is None else int(check_interval_minutes)
        if resolved_interval < 15:
            raise PulseValidationError("check_interval_minutes must be >= 15")

        resolved_deep = template.deep_reflect_hours if deep_reflect_hours is None else int(deep_reflect_hours)
        if resolved_deep < 1:
            raise PulseValidationError("deep_reflect_hours must be >= 1")

        merged_traits = dict(template.traits)
        if isinstance(traits, Mapping):
            merged_traits.update(traits)
        clamped_traits = clamp_traits(merged_traits)

        rubric = compile_persona_rubric(
            clamped_traits,
            "buddy",
            (),
            display_name=clean_name,
            user_nickname=clean_nickname or "",
            response_language=clean_lang or "auto",
            role_summary=clean_role,
        )

        now = _utcnow()
        now_db = _db_dt(self._engine, now)
        pulse_id = f"pulse_{uuid.uuid4().hex[:20]}"

        with self._engine.begin() as conn:
            validated_projects = self._validate_owned_projects(conn, uid, scoped_project_ids)
            resolved_slug = self._unique_slug_in_conn(
                conn,
                uid,
                slug if slug is not None else _slugify(clean_name),
                explicit=slug is not None,
            )
            conn.execute(
                insert(pulse_instances).values(
                    pulse_id=pulse_id,
                    user_id=uid,
                    slug=resolved_slug,
                    is_primary=False,
                    display_name=clean_name,
                    user_nickname=clean_nickname,
                    response_language=clean_lang,
                    template_id=resolved_template_id,
                    role_summary=clean_role,
                    status="active",
                    autonomy_level=resolved_autonomy,
                    mascot_family=resolved_family,
                    mascot_preset=resolved_preset,
                    mascot_config_json=_dumps_json(resolved_mascot_cfg),
                    traits_json=_dumps_json(clamped_traits),
                    bond_stage="buddy",
                    affinity_score=25.0,
                    current_mood=DEFAULT_MOOD,
                    style_notes_json="[]",
                    compiled_rubric=rubric,
                    interaction_count=0,
                    soul_sha256=None,
                    scoped_project_ids_json=_dumps_json(list(validated_projects)),
                    reflection_provider=str(reflection_provider).strip()[:64] if reflection_provider else None,
                    reflection_model_id=str(reflection_model_id).strip()[:128] if reflection_model_id else None,
                    daily_token_budget=resolved_budget,
                    tokens_used_today=0,
                    tokens_usage_date=now.strftime("%Y-%m-%d"),
                    check_interval_minutes=resolved_interval,
                    deep_reflect_hours=resolved_deep,
                    quiet_hours_json=_dumps_json(
                        dict(quiet_hours) if isinstance(quiet_hours, Mapping) else default_quiet_hours()
                    ),
                    primary_conversation_id=None,
                    cycle_lease_owner=None,
                    cycle_lease_until=None,
                    created_at=now_db,
                    updated_at=now_db,
                    last_observed_at=None,
                    last_reflected_at=None,
                    last_deep_reflected_at=None,
                )
            )
            if parsed_prompt is not None:
                objective_id = f"obj_{uuid.uuid4().hex[:20]}"
                conn.execute(
                    insert(pulse_objectives).values(
                        objective_id=objective_id,
                        user_id=uid,
                        pulse_id=pulse_id,
                        project_id=validated_projects[0] if len(validated_projects) == 1 else None,
                        title=parsed_prompt.initial_objective_title,
                        description=parsed_prompt.initial_objective_description,
                        source_kind="declared",
                        source_conversation_id=None,
                        tainted=False,
                        status="active",
                        priority="normal",
                        horizon="mid_term",
                        autonomy_override=None,
                        freshness_score=1.0,
                        last_signal_at=now_db,
                        target_date=None,
                        created_at=now_db,
                        updated_at=now_db,
                    )
                )

        return self.get_pulse(uid, pulse_id)

    def update_pulse(
        self,
        user_id: str,
        pulse_id: str,
        *,
        display_name: str | None = _UNSET,
        user_nickname: str | None = _UNSET,
        response_language: str | None = _UNSET,
        role_summary: str | None = _UNSET,
        status: str = _UNSET,
        autonomy_level: int = _UNSET,
        session_permission_mode: str | None = _UNSET,
        mascot_family: str = _UNSET,
        mascot_preset: str = _UNSET,
        mascot_config: Mapping[str, Any] = _UNSET,
        traits: Mapping[str, float] = _UNSET,
        bond_stage: str = _UNSET,
        affinity_score: float = _UNSET,
        current_mood: str = _UNSET,
        style_notes: Sequence[str] = _UNSET,
        interaction_count: int = _UNSET,
        soul_sha256: str | None = _UNSET,
        scoped_project_ids: Sequence[str] = _UNSET,
        reflection_provider: str | None = _UNSET,
        reflection_model_id: str | None = _UNSET,
        daily_token_budget: int = _UNSET,
        check_interval_minutes: int = _UNSET,
        deep_reflect_hours: int = _UNSET,
        quiet_hours: Mapping[str, Any] | None = _UNSET,
        feed_instructions: str | None = _UNSET,
        feed_instructions_dismissed: bool = _UNSET,
        primary_conversation_id: str | None = _UNSET,
        last_observed_at: datetime | None = _UNSET,
        last_reflected_at: datetime | None = _UNSET,
        last_deep_reflected_at: datetime | None = _UNSET,
    ) -> PulseInstance:
        """Update fields of an owned Pulse instance with validation, rubric recompilation, and status events."""
        uid = self._validate_user_id(user_id)
        now = _utcnow()
        now_db = _db_dt(self._engine, now)
        status_changed: tuple[str, str] | None = None

        with self._engine.begin() as conn:
            row = self._require_pulse_row(conn, uid, pulse_id)
            current = self._row_to_instance(row)
            values: dict[str, Any] = {"updated_at": now_db}

            new_name = current.display_name
            if display_name is not _UNSET:
                try:
                    new_name = validate_display_name(str(display_name or ""))
                except ValueError as exc:
                    raise PulseValidationError(str(exc)) from exc
                values["display_name"] = new_name

            new_nickname = current.user_nickname
            if user_nickname is not _UNSET:
                if user_nickname is None or not str(user_nickname).strip():
                    new_nickname = None
                else:
                    try:
                        new_nickname = validate_display_name(str(user_nickname), allow_blank=True) or None
                    except ValueError as exc:
                        raise PulseValidationError(str(exc)) from exc
                values["user_nickname"] = new_nickname

            new_lang = current.response_language
            if response_language is not _UNSET:
                if response_language is None or not str(response_language).strip():
                    new_lang = None
                else:
                    new_lang = normalize_response_language(str(response_language))
                values["response_language"] = new_lang

            new_role = current.role_summary
            if role_summary is not _UNSET:
                new_role = str(role_summary).strip()[:280] if role_summary is not None and str(role_summary).strip() else None
                values["role_summary"] = new_role

            if status is not _UNSET:
                clean_status = str(status).strip().lower()
                if clean_status not in VALID_PULSE_STATUSES:
                    raise PulseValidationError(f"Invalid pulse status: {status!r}")
                values["status"] = clean_status
                if clean_status != current.status:
                    status_changed = (current.status, clean_status)

            if autonomy_level is not _UNSET:
                level = int(autonomy_level)
                if not (0 <= level <= 4):
                    raise PulseValidationError("autonomy_level must be between 0 and 4")
                values["autonomy_level"] = level

            if session_permission_mode is not _UNSET:
                clean_mode = clean_session_permission_mode(session_permission_mode)
                if session_permission_mode is not None and clean_mode is None:
                    raise PulseValidationError(
                        f"session_permission_mode must be null or one of {sorted(SESSION_PERMISSION_MODES)}"
                    )
                values["session_permission_mode"] = clean_mode

            if mascot_family is not _UNSET:
                clean_family = str(mascot_family).strip().lower()
                if clean_family not in VALID_MASCOT_FAMILIES:
                    raise PulseValidationError(f"Invalid mascot_family: {mascot_family!r}")
                values["mascot_family"] = clean_family

            if mascot_preset is not _UNSET:
                clean_preset = str(mascot_preset or "").strip()[:48]
                if not clean_preset:
                    raise PulseValidationError("mascot_preset must not be blank")
                values["mascot_preset"] = clean_preset

            if mascot_config is not _UNSET:
                values["mascot_config_json"] = _dumps_json(dict(mascot_config or {}))

            new_traits = current.traits
            if traits is not _UNSET:
                merged = dict(current.traits)
                merged.update(traits)
                new_traits = clamp_traits(merged)
                values["traits_json"] = _dumps_json(new_traits)

            new_stage = current.bond_stage
            if bond_stage is not _UNSET:
                clean_stage = str(bond_stage).strip()
                if clean_stage not in VALID_BOND_STAGES:
                    raise PulseValidationError(f"Invalid bond_stage: {bond_stage!r}")
                new_stage = clean_stage
                values["bond_stage"] = new_stage

            if affinity_score is not _UNSET:
                values["affinity_score"] = round(max(0.0, min(100.0, float(affinity_score))), 2)

            if current_mood is not _UNSET:
                clean_mood = str(current_mood or "").strip()[:32]
                if clean_mood:
                    values["current_mood"] = clean_mood

            new_notes = list(current.style_notes)
            if style_notes is not _UNSET:
                validated: list[str] = []
                for note in style_notes:
                    try:
                        cleaned_note = validate_style_note(note)
                    except ValueError as exc:
                        raise PulseValidationError(str(exc)) from exc
                    if cleaned_note not in validated:
                        validated.append(cleaned_note)
                new_notes = validated[-MAX_STYLE_NOTES:]
                values["style_notes_json"] = _dumps_json(new_notes)

            if interaction_count is not _UNSET:
                values["interaction_count"] = max(0, int(interaction_count))

            if soul_sha256 is not _UNSET:
                values["soul_sha256"] = str(soul_sha256).strip()[:64] if soul_sha256 else None

            if scoped_project_ids is not _UNSET:
                validated_projects = self._validate_owned_projects(conn, uid, scoped_project_ids)
                values["scoped_project_ids_json"] = _dumps_json(list(validated_projects))

            if reflection_provider is not _UNSET:
                values["reflection_provider"] = str(reflection_provider).strip()[:64] if reflection_provider else None

            if reflection_model_id is not _UNSET:
                values["reflection_model_id"] = str(reflection_model_id).strip()[:128] if reflection_model_id else None

            if daily_token_budget is not _UNSET:
                budget = int(daily_token_budget)
                if budget < 0:
                    raise PulseValidationError("daily_token_budget must be >= 0")
                values["daily_token_budget"] = budget
                # Raising the budget above today's usage lifts the limit right away.
                if (
                    status is _UNSET
                    and current.status == "quota_limited"
                    and self._tokens_used_on(current, now) < budget
                ):
                    values["status"] = "active"
                    status_changed = (current.status, "active")

            if check_interval_minutes is not _UNSET:
                interval = int(check_interval_minutes)
                if interval < 15:
                    raise PulseValidationError("check_interval_minutes must be >= 15")
                values["check_interval_minutes"] = interval

            if deep_reflect_hours is not _UNSET:
                hours = int(deep_reflect_hours)
                if hours < 1:
                    raise PulseValidationError("deep_reflect_hours must be >= 1")
                values["deep_reflect_hours"] = hours

            if quiet_hours is not _UNSET:
                if isinstance(quiet_hours, Mapping):
                    qh_payload = dict(quiet_hours)
                    has_tz = bool(str(qh_payload.get("timezone") or qh_payload.get("tz") or "").strip())
                    if not has_tz and (
                        qh_payload.get("start") is not None or qh_payload.get("end") is not None
                    ):
                        existing_qh = current.quiet_hours if isinstance(current.quiet_hours, Mapping) else {}
                        existing_tz = str(existing_qh.get("timezone") or existing_qh.get("tz") or "").strip()
                        qh_payload["timezone"] = existing_tz or _resolve_local_timezone_name()
                    values["quiet_hours_json"] = _dumps_json(qh_payload)
                else:
                    values["quiet_hours_json"] = None

            if feed_instructions is not _UNSET:
                if feed_instructions is None or not str(feed_instructions).strip():
                    values["feed_instructions"] = None
                else:
                    clean_fi = str(feed_instructions).strip()
                    if len(clean_fi) > 2000:
                        raise PulseValidationError("feed_instructions must be <= 2000 characters")
                    values["feed_instructions"] = clean_fi

            if feed_instructions_dismissed is not _UNSET:
                values["feed_instructions_dismissed"] = bool(feed_instructions_dismissed)

            if primary_conversation_id is not _UNSET:
                values["primary_conversation_id"] = (
                    str(primary_conversation_id).strip()[:255] if primary_conversation_id else None
                )

            if last_observed_at is not _UNSET:
                values["last_observed_at"] = _db_dt(self._engine, last_observed_at)
            if last_reflected_at is not _UNSET:
                values["last_reflected_at"] = _db_dt(self._engine, last_reflected_at)
            if last_deep_reflected_at is not _UNSET:
                values["last_deep_reflected_at"] = _db_dt(self._engine, last_deep_reflected_at)

            values["compiled_rubric"] = compile_persona_rubric(
                new_traits,
                new_stage,
                new_notes,
                display_name=new_name,
                user_nickname=new_nickname or "",
                response_language=new_lang or "auto",
                role_summary=new_role,
            )

            conn.execute(
                update(pulse_instances)
                .where(pulse_instances.c.pulse_id == pulse_id, pulse_instances.c.user_id == uid)
                .values(**values)
            )

        if status_changed is not None:
            old_status, new_status = status_changed
            self.emit_event(
                uid,
                pulse_id,
                "pulse.status.changed",
                {"from": old_status, "to": new_status},
            )

        return self.get_pulse(uid, pulse_id)

    def record_human_interaction(
        self,
        user_id: str,
        pulse_id: str,
        *,
        now: datetime | None = None,
    ) -> PulseInstance:
        """Atomically increment human interaction count, advance affinity (+1.5), and update bond_stage."""
        uid = self._validate_user_id(user_id)
        ts = _utcnow(now)
        now_db = _db_dt(self._engine, ts)
        next_affinity_raw = func.coalesce(pulse_instances.c.affinity_score, 25.0) + 1.5
        clamped_affinity_expr = case(
            (next_affinity_raw > 100.0, 100.0),
            (next_affinity_raw < 0.0, 0.0),
            else_=next_affinity_raw,
        )

        with self._engine.begin() as conn:
            self._require_pulse_row(conn, uid, pulse_id)
            conn.execute(
                update(pulse_instances)
                .where(pulse_instances.c.pulse_id == pulse_id, pulse_instances.c.user_id == uid)
                .values(
                    interaction_count=pulse_instances.c.interaction_count + 1,
                    affinity_score=clamped_affinity_expr,
                    updated_at=now_db,
                )
            )
            row = self._require_pulse_row(conn, uid, pulse_id)
            updated_affinity = round(
                max(0.0, min(100.0, float(row.get("affinity_score") if row.get("affinity_score") is not None else 25.0))),
                2,
            )
            old_stage = str(row.get("bond_stage") or "buddy")
            new_stage = bond_stage_for_affinity(updated_affinity, old_stage)
            if new_stage != old_stage:
                traits = clamp_traits(_loads_json_dict(row.get("traits_json")))
                notes = tuple(str(n) for n in _loads_json_list(row.get("style_notes_json")) if str(n).strip())
                compiled = compile_persona_rubric(
                    traits,
                    new_stage,
                    notes,
                    display_name=str(row.get("display_name") or DEFAULT_DISPLAY_NAME),
                    user_nickname=str(row.get("user_nickname") or ""),
                    response_language=str(row.get("response_language") or "auto"),
                    role_summary=row.get("role_summary"),
                )
                conn.execute(
                    update(pulse_instances)
                    .where(pulse_instances.c.pulse_id == pulse_id, pulse_instances.c.user_id == uid)
                    .values(
                        bond_stage=new_stage,
                        compiled_rubric=compiled,
                        updated_at=now_db,
                    )
                )
        return self.get_pulse(uid, pulse_id)

    def list_recent_rejected_titles(
        self,
        user_id: str,
        pulse_id: str,
        *,
        limit: int = 15,
        within_days: int = 30,
        now: datetime | None = None,
    ) -> list[str]:
        """Return recent trusted titles of rejected/cancelled initiatives so reflection avoids repeating them."""
        uid = self._validate_user_id(user_id)
        cutoff = _db_dt(self._engine, _utcnow(now) - timedelta(days=max(1, int(within_days))))
        with self._engine.connect() as conn:
            rows = conn.execute(
                select(pulse_initiatives.c.title)
                .where(
                    pulse_initiatives.c.user_id == uid,
                    pulse_initiatives.c.pulse_id == pulse_id,
                    pulse_initiatives.c.state.in_(("rejected", "cancelled")),
                    pulse_initiatives.c.tainted.is_(False),
                    pulse_initiatives.c.updated_at >= cutoff,
                )
                .order_by(pulse_initiatives.c.updated_at.desc())
                .limit(max(1, min(50, int(limit))))
            ).scalars().all()
        seen: set[str] = set()
        titles: list[str] = []
        for raw in rows:
            sanitized = str(raw or "").replace("\r", " ").replace("\n", " ").replace("`", "'")
            clean = " ".join(sanitized.split()).strip()[:120].strip()
            if clean and clean.lower() not in seen:
                seen.add(clean.lower())
                titles.append(clean)
        return titles

    def reconcile_stale_running_initiatives(
        self,
        user_id: str,
        pulse_id: str,
        *,
        max_age_minutes: int = 120,
        now: datetime | None = None,
    ) -> list[dict[str, str]]:
        """Move stale ``running``/``evaluating`` initiatives with no active turn to ``ready`` or ``failed``."""
        uid = self._validate_user_id(user_id)
        utc_now = _utcnow(now)
        cutoff = utc_now - timedelta(minutes=max(1, int(max_age_minutes)))
        now_db = _db_dt(self._engine, utc_now)

        reconciled: list[dict[str, str]] = []
        with self._engine.begin() as conn:
            rows = (
                conn.execute(
                    select(
                        pulse_initiatives.c.initiative_id,
                        pulse_initiatives.c.state,
                        pulse_initiatives.c.orchestrated_conversation_id,
                        pulse_initiatives.c.updated_at,
                        pulse_initiatives.c.created_at,
                        pulse_initiatives.c.metadata_json,
                    ).where(
                        pulse_initiatives.c.user_id == uid,
                        pulse_initiatives.c.pulse_id == pulse_id,
                        pulse_initiatives.c.state.in_(("running", "evaluating")),
                    )
                )
                .mappings()
                .all()
            )
            for row in rows:
                ref_ts = _ensure_utc(row.get("updated_at") or row.get("created_at"))
                if ref_ts is None or ref_ts > cutoff:
                    continue
                init_id = str(row["initiative_id"])
                old_state = str(row["state"])
                orch_cid = str(row.get("orchestrated_conversation_id") or "").strip()

                new_state = "failed"
                if orch_cid:
                    active_turn = conn.execute(
                        select(conversation_turns.c.turn_id)
                        .where(
                            conversation_turns.c.conversation_id == orch_cid,
                            conversation_turns.c.user_id == uid,
                            conversation_turns.c.state.in_(_ACTIVE_ORCHESTRATION_TURN_STATES),
                        )
                        .limit(1)
                    ).first()
                    if active_turn is not None:
                        continue
                    latest_turn_state = conn.execute(
                        select(conversation_turns.c.state)
                        .where(
                            conversation_turns.c.conversation_id == orch_cid,
                            conversation_turns.c.user_id == uid,
                        )
                        .order_by(conversation_turns.c.created_at.desc())
                        .limit(1)
                    ).scalar()
                    if str(latest_turn_state or "").strip().lower() == "completed":
                        new_state = "ready"

                meta = _loads_json_dict(row.get("metadata_json"))
                meta["reconciled_from_state"] = old_state
                meta["reconciled_at"] = utc_now.isoformat()
                res = conn.execute(
                    update(pulse_initiatives)
                    .where(
                        pulse_initiatives.c.initiative_id == init_id,
                        pulse_initiatives.c.user_id == uid,
                        pulse_initiatives.c.state == old_state,
                    )
                    .values(
                        state=new_state,
                        metadata_json=_dumps_json(meta),
                        updated_at=now_db,
                    )
                )
                if int(res.rowcount or 0) > 0:
                    reconciled.append(
                        {
                            "initiative_id": init_id,
                            "from_state": old_state,
                            "to_state": new_state,
                        }
                    )

        for item in reconciled:
            self.emit_event(
                uid,
                pulse_id,
                "pulse.initiative.updated",
                {
                    "initiative_id": item["initiative_id"],
                    "from": item["from_state"],
                    "state": item["to_state"],
                    "reason": "stale_running_reconciled",
                },
                created_at=utc_now,
            )
        return reconciled

    def delete_pulse(self, user_id: str, pulse_id: str) -> None:
        """Delete an Extra Pulse instance. Raises ``PulsePrimaryDeleteError`` for the primary Pulse."""
        uid = self._validate_user_id(user_id)
        with self._engine.begin() as conn:
            row = self._require_pulse_row(conn, uid, pulse_id)
            if bool(row.get("is_primary")):
                raise PulsePrimaryDeleteError("The primary Pulse cannot be deleted")
            # Explicit child cleanup ensures consistent behavior even if SQLite foreign_keys PRAGMA is OFF.
            conn.execute(delete(pulse_preference_weights).where(pulse_preference_weights.c.pulse_id == pulse_id))
            conn.execute(delete(pulse_feedback_signals).where(pulse_feedback_signals.c.pulse_id == pulse_id))
            conn.execute(delete(pulse_observation_cursors).where(pulse_observation_cursors.c.pulse_id == pulse_id))
            conn.execute(delete(pulse_initiatives).where(pulse_initiatives.c.pulse_id == pulse_id))
            conn.execute(delete(pulse_objectives).where(pulse_objectives.c.pulse_id == pulse_id))
            conn.execute(
                delete(pulse_instances).where(
                    pulse_instances.c.pulse_id == pulse_id,
                    pulse_instances.c.user_id == uid,
                )
            )

    # ------------------------------------------------------------------
    # Daily token budget tracking
    # ------------------------------------------------------------------

    @staticmethod
    def _tokens_used_on(instance: PulseInstance, now: datetime) -> int:
        """Tokens counted against ``now``'s UTC day (0 when the stored counter belongs to another day)."""
        today = now.strftime("%Y-%m-%d")
        return int(instance.tokens_used_today) if instance.tokens_usage_date == today else 0

    def remaining_daily_tokens(
        self,
        user_id: str,
        pulse_id: str,
        now: datetime | None = None,
    ) -> int:
        instance = self.get_pulse(user_id, pulse_id)
        return max(0, int(instance.daily_token_budget) - self._tokens_used_on(instance, _utcnow(now)))

    def _transition_quota_status(
        self,
        instance: PulseInstance,
        new_status: str,
        utc_now: datetime,
    ) -> bool:
        """Compare-and-set the status so a concurrent pause, budget edit or token write always wins."""
        with self._engine.begin() as conn:
            result = conn.execute(
                update(pulse_instances)
                .where(
                    pulse_instances.c.pulse_id == instance.pulse_id,
                    pulse_instances.c.user_id == instance.user_id,
                    pulse_instances.c.status == instance.status,
                    pulse_instances.c.daily_token_budget == instance.daily_token_budget,
                    pulse_instances.c.tokens_used_today == instance.tokens_used_today,
                )
                .values(status=new_status, updated_at=_db_dt(self._engine, utc_now))
            )
        if int(result.rowcount or 0) <= 0:
            return False
        self.emit_event(
            instance.user_id,
            instance.pulse_id,
            "pulse.status.changed",
            {"from": instance.status, "to": new_status, "reason": "daily_token_budget"},
        )
        return True

    def refresh_quota_status(
        self,
        user_id: str,
        pulse_id: str,
        now: datetime | None = None,
    ) -> PulseInstance:
        """Align ``active``/``quota_limited`` with today's remaining budget; other statuses are never touched.

        A limited Pulse runs no cycle, so it never spends tokens and ``record_tokens_spent`` alone
        can never lift the limit when the UTC day rolls over.
        """
        instance = self.get_pulse(user_id, pulse_id)
        if instance.status not in ("active", "quota_limited"):
            return instance
        utc_now = _utcnow(now)
        exhausted = self._tokens_used_on(instance, utc_now) >= int(instance.daily_token_budget)
        expected = "quota_limited" if exhausted else "active"
        if instance.status == expected:
            return instance
        self._transition_quota_status(instance, expected, utc_now)
        return self.get_pulse(user_id, pulse_id)

    def resume_quota_limited_pulses(self, now: datetime | None = None) -> list[str]:
        """Reactivate every ``quota_limited`` Pulse that has budget again. Returns the reactivated ids."""
        with self._engine.connect() as conn:
            rows = conn.execute(
                select(pulse_instances.c.user_id, pulse_instances.c.pulse_id).where(
                    pulse_instances.c.status == "quota_limited"
                )
            ).all()
        return [
            str(pid)
            for uid, pid in rows
            if self.refresh_quota_status(str(uid), str(pid), now=now).status == "active"
        ]

    def record_tokens_spent(
        self,
        user_id: str,
        pulse_id: str,
        tokens: int,
        now: datetime | None = None,
    ) -> PulseInstance:
        """Accumulate daily token usage (resetting on UTC date rollover) and transition to ``quota_limited`` at cap."""
        uid = self._validate_user_id(user_id)
        spent = max(0, int(tokens))
        utc_now = _utcnow(now)
        today = utc_now.strftime("%Y-%m-%d")
        now_db = _db_dt(self._engine, utc_now)
        status_changed: tuple[str, str] | None = None

        with self._engine.begin() as conn:
            row = self._require_pulse_row(conn, uid, pulse_id)
            current = self._row_to_instance(row)
            base_used = self._tokens_used_on(current, utc_now)
            new_used = base_used + spent
            values: dict[str, Any] = {
                "tokens_used_today": new_used,
                "tokens_usage_date": today,
                "updated_at": now_db,
            }
            conn.execute(
                update(pulse_instances)
                .where(pulse_instances.c.pulse_id == pulse_id, pulse_instances.c.user_id == uid)
                .values(**values)
            )

            # Only an active Pulse becomes limited: a paused one must stay paused, because the limit lifts itself.
            # The status condition keeps a pause committed after the read above.
            exhausted = new_used >= current.daily_token_budget
            old_status, new_status = ("active", "quota_limited") if exhausted else ("quota_limited", "active")
            transition = conn.execute(
                update(pulse_instances)
                .where(
                    pulse_instances.c.pulse_id == pulse_id,
                    pulse_instances.c.user_id == uid,
                    pulse_instances.c.status == old_status,
                )
                .values(status=new_status)
            )
            if int(transition.rowcount or 0) > 0:
                status_changed = (old_status, new_status)

        if status_changed is not None:
            self.emit_event(
                uid,
                pulse_id,
                "pulse.status.changed",
                {"from": status_changed[0], "to": status_changed[1], "reason": "daily_token_budget"},
            )
        return self.get_pulse(uid, pulse_id)

    # ------------------------------------------------------------------
    # Atomic cycle lease
    # ------------------------------------------------------------------

    def acquire_cycle_lease(
        self,
        pulse_id: str,
        owner: str,
        *,
        ttl_seconds: int = 180,
        now: datetime | None = None,
    ) -> bool:
        clean_owner = str(owner or "").strip()[:64]
        if not clean_owner:
            raise PulseValidationError("lease owner must not be blank")
        utc_now = _utcnow(now)
        expires = utc_now + timedelta(seconds=max(1, int(ttl_seconds)))
        now_db = _db_dt(self._engine, utc_now)
        exp_db = _db_dt(self._engine, expires)

        max_attempts = len(_SQLITE_LOCK_RETRY_BACKOFFS) + 1
        for attempt in range(max_attempts):
            try:
                with self._engine.begin() as conn:
                    result = conn.execute(
                        update(pulse_instances)
                        .where(
                            pulse_instances.c.pulse_id == pulse_id,
                            or_(
                                pulse_instances.c.cycle_lease_until.is_(None),
                                pulse_instances.c.cycle_lease_until < now_db,
                            ),
                        )
                        .values(
                            cycle_lease_owner=clean_owner,
                            cycle_lease_until=exp_db,
                            updated_at=now_db,
                        )
                    )
                    return int(result.rowcount or 0) > 0
            except OperationalError as exc:
                if not _is_transient_sqlite_lock(exc) or attempt >= len(_SQLITE_LOCK_RETRY_BACKOFFS):
                    raise
                time.sleep(_SQLITE_LOCK_RETRY_BACKOFFS[attempt])
        return False

    def record_last_cycle(
        self,
        user_id: str,
        pulse_id: str,
        *,
        outcome: str,
        note: str | None = None,
        at: datetime | None = None,
    ) -> dict[str, Any]:
        """Persist the compact last-cycle summary ``{at, outcome, note}`` on ``pulse_instances``."""
        uid = self._validate_user_id(user_id)
        clean_outcome = str(outcome or "").strip().lower()
        if clean_outcome not in VALID_PULSE_CYCLE_OUTCOMES:
            raise PulseValidationError(f"Invalid cycle outcome: {outcome!r}")
        utc_at = _utcnow(at)
        clean_note = " ".join(str(note or "").split()).strip()[:280] if note else None
        payload: dict[str, Any] = {
            "at": utc_at.isoformat(),
            "outcome": clean_outcome,
            "note": clean_note,
        }
        now_db = _db_dt(self._engine, utc_at)
        max_attempts = len(_SQLITE_LOCK_RETRY_BACKOFFS) + 1
        for attempt in range(max_attempts):
            try:
                with self._engine.begin() as conn:
                    conn.execute(
                        update(pulse_instances)
                        .where(
                            pulse_instances.c.pulse_id == pulse_id,
                            pulse_instances.c.user_id == uid,
                        )
                        .values(
                            last_cycle_json=_dumps_json(payload),
                            updated_at=now_db,
                        )
                    )
                return payload
            except OperationalError as exc:
                if not _is_transient_sqlite_lock(exc) or attempt >= len(_SQLITE_LOCK_RETRY_BACKOFFS):
                    raise
                time.sleep(_SQLITE_LOCK_RETRY_BACKOFFS[attempt])
        return payload

    def renew_cycle_lease(
        self,
        pulse_id: str,
        owner: str,
        *,
        ttl_seconds: int = 180,
        now: datetime | None = None,
    ) -> bool:
        """Extend an active cycle lease owned by ``owner`` so long-running stages never overlap."""
        clean_owner = str(owner or "").strip()[:64]
        if not clean_owner:
            return False
        utc_now = _utcnow(now)
        expires = utc_now + timedelta(seconds=max(1, int(ttl_seconds)))
        exp_db = _db_dt(self._engine, expires)

        max_attempts = len(_SQLITE_LOCK_RETRY_BACKOFFS) + 1
        for attempt in range(max_attempts):
            try:
                with self._engine.begin() as conn:
                    result = conn.execute(
                        update(pulse_instances)
                        .where(
                            pulse_instances.c.pulse_id == pulse_id,
                            pulse_instances.c.cycle_lease_owner == clean_owner,
                        )
                        .values(
                            cycle_lease_until=exp_db,
                        )
                    )
                    return int(result.rowcount or 0) > 0
            except OperationalError as exc:
                if not _is_transient_sqlite_lock(exc) or attempt >= len(_SQLITE_LOCK_RETRY_BACKOFFS):
                    raise
                time.sleep(_SQLITE_LOCK_RETRY_BACKOFFS[attempt])
        return False

    def release_cycle_lease(self, pulse_id: str, owner: str) -> bool:
        clean_owner = str(owner or "").strip()[:64]
        with self._engine.begin() as conn:
            result = conn.execute(
                update(pulse_instances)
                .where(
                    pulse_instances.c.pulse_id == pulse_id,
                    pulse_instances.c.cycle_lease_owner == clean_owner,
                )
                .values(cycle_lease_owner=None, cycle_lease_until=None)
            )
            return int(result.rowcount or 0) > 0

    # ------------------------------------------------------------------
    # Objectives CRUD
    # ------------------------------------------------------------------

    def list_objectives(
        self,
        user_id: str,
        *,
        pulse_id: str | None = None,
        status: str | None = None,
        project_id: str | None = None,
        include_rejected: bool = False,
    ) -> list[PulseObjective]:
        uid = self._validate_user_id(user_id)
        stmt = select(pulse_objectives).where(pulse_objectives.c.user_id == uid)
        if pulse_id is not None:
            stmt = stmt.where(pulse_objectives.c.pulse_id == pulse_id)
        if status is not None:
            clean_status = str(status).strip().lower()
            if clean_status not in VALID_OBJECTIVE_STATUSES:
                raise PulseValidationError(f"Invalid objective status: {status!r}")
            stmt = stmt.where(pulse_objectives.c.status == clean_status)
        elif not include_rejected:
            stmt = stmt.where(pulse_objectives.c.status != "rejected")
        if project_id is not None:
            stmt = stmt.where(pulse_objectives.c.project_id == project_id)
        stmt = stmt.order_by(pulse_objectives.c.created_at.desc(), pulse_objectives.c.objective_id.desc())

        with self._engine.connect() as conn:
            rows = conn.execute(stmt).mappings().all()
            return [self._row_to_objective(r) for r in rows]

    def get_objective(self, user_id: str, objective_id: str) -> PulseObjective:
        uid = self._validate_user_id(user_id)
        with self._engine.connect() as conn:
            row = (
                conn.execute(
                    select(pulse_objectives).where(
                        pulse_objectives.c.objective_id == objective_id,
                        pulse_objectives.c.user_id == uid,
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise PulseNotFoundError(f"Objective not found: {objective_id}")
            return self._row_to_objective(row)

    def get_objective_by_fingerprint(
        self,
        user_id: str,
        pulse_id: str,
        fingerprint: str,
    ) -> PulseObjective | None:
        uid = self._validate_user_id(user_id)
        clean_fp = str(fingerprint or "").strip()[:128]
        if not clean_fp:
            return None
        with self._engine.connect() as conn:
            row = (
                conn.execute(
                    select(pulse_objectives).where(
                        pulse_objectives.c.user_id == uid,
                        pulse_objectives.c.pulse_id == pulse_id,
                        pulse_objectives.c.fingerprint == clean_fp,
                    )
                )
                .mappings()
                .first()
            )
            return self._row_to_objective(row) if row is not None else None

    def list_due_review_objectives(
        self,
        user_id: str,
        pulse_id: str,
        *,
        now: datetime | None = None,
        limit: int = 5,
    ) -> list[PulseObjective]:
        """Return active, non-tainted objectives whose ``next_review_at`` is due."""
        uid = self._validate_user_id(user_id)
        now_db = _db_dt(self._engine, _utcnow(now))
        with self._engine.connect() as conn:
            rows = (
                conn.execute(
                    select(pulse_objectives)
                    .where(
                        pulse_objectives.c.user_id == uid,
                        pulse_objectives.c.pulse_id == pulse_id,
                        pulse_objectives.c.status == "active",
                        pulse_objectives.c.tainted.is_(False),
                        pulse_objectives.c.next_review_at.is_not(None),
                        pulse_objectives.c.next_review_at <= now_db,
                    )
                    .order_by(pulse_objectives.c.next_review_at.asc())
                    .limit(max(1, int(limit)))
                )
                .mappings()
                .all()
            )
            return [self._row_to_objective(r) for r in rows]

    def create_objective(
        self,
        user_id: str,
        pulse_id: str,
        *,
        title: str,
        description: str = "",
        project_id: str | None = None,
        source_kind: str = "declared",
        source_conversation_id: str | None = None,
        tainted: bool = False,
        status: str = "active",
        priority: str = "normal",
        horizon: str = "mid_term",
        autonomy_override: int | None = None,
        target_date: datetime | None = None,
        category: str = "custom",
        cadence_minutes: int | None = None,
        tracking_config: Mapping[str, Any] | None = None,
        check_immediately: bool = False,
        last_check_summary: str | None = None,
        origin: str | None = None,
        evidence_quote: str | None = None,
        source_ref: str | None = None,
        next_review_at: datetime | None = None,
        fingerprint: str | None = None,
    ) -> PulseObjective:
        """Create a Pulse objective. Security invariant: ``source_kind='inferred'`` always forces ``status='suggested'``."""
        uid = self._validate_user_id(user_id)
        clean_title = " ".join(str(title or "").split()).strip()[:160]
        if not clean_title:
            raise PulseValidationError("Objective title must not be blank")

        clean_source = str(source_kind or "declared").strip().lower()
        if clean_source not in VALID_OBJECTIVE_SOURCES:
            raise PulseValidationError(f"Invalid source_kind: {source_kind!r}")

        if origin is None:
            clean_origin = "inferred" if clean_source == "inferred" else "user"
        else:
            clean_origin = str(origin).strip().lower()
        if clean_origin not in VALID_OBJECTIVE_ORIGINS:
            raise PulseValidationError(f"Invalid objective origin: {origin!r}")

        # Security invariant: inferred objectives can NEVER start as active before human confirmation.
        # Instruction files explicitly authored by the user use source_kind='declared' and origin='instruction_file'.
        clean_status = "suggested" if clean_source == "inferred" else str(status or "active").strip().lower()
        if clean_status not in VALID_OBJECTIVE_STATUSES:
            raise PulseValidationError(f"Invalid objective status: {status!r}")

        clean_priority = normalize_objective_priority(priority)
        clean_horizon = normalize_objective_horizon(horizon)
        clean_category = normalize_objective_category(category)

        clean_cadence: int | None = None
        if cadence_minutes is not None:
            clean_cadence = int(cadence_minutes)
            if not (15 <= clean_cadence <= 43200):
                raise PulseValidationError("cadence_minutes must be between 15 and 43200")

        clean_tracking = dict(tracking_config) if isinstance(tracking_config, Mapping) else {}

        if autonomy_override is not None:
            level = int(autonomy_override)
            if not (0 <= level <= 4):
                raise PulseValidationError("autonomy_override must be between 0 and 4")
        else:
            level = None

        clean_evidence = (
            " ".join(str(evidence_quote).split()).strip()[:200]
            if evidence_quote is not None and str(evidence_quote).strip()
            else None
        )
        clean_source_ref = (
            str(source_ref).strip()[:500]
            if source_ref is not None and str(source_ref).strip()
            else None
        )
        clean_fingerprint = (
            str(fingerprint).strip()[:128]
            if fingerprint is not None and str(fingerprint).strip()
            else None
        )

        now = _utcnow()
        now_db = _db_dt(self._engine, now)
        next_check: datetime | None = None
        if clean_status == "active" and clean_cadence is not None:
            next_check = now if check_immediately else now + timedelta(minutes=clean_cadence)
        effective_next_review: datetime | None = next_review_at
        if effective_next_review is None and clean_status == "active":
            effective_next_review = compute_next_review_at(target_date, now=now)
        objective_id = f"obj_{uuid.uuid4().hex[:20]}"

        with self._engine.begin() as conn:
            self._require_pulse_row(conn, uid, pulse_id)
            clean_project_id: str | None = None
            if project_id is not None and str(project_id).strip():
                validated = self._validate_owned_projects(conn, uid, (str(project_id).strip(),))
                clean_project_id = validated[0]

            conn.execute(
                insert(pulse_objectives).values(
                    objective_id=objective_id,
                    user_id=uid,
                    pulse_id=pulse_id,
                    project_id=clean_project_id,
                    title=clean_title,
                    description=str(description or "").strip()[:4000],
                    source_kind=clean_source,
                    source_conversation_id=(
                        str(source_conversation_id).strip()[:255] if source_conversation_id else None
                    ),
                    tainted=bool(tainted),
                    status=clean_status,
                    priority=clean_priority,
                    horizon=clean_horizon,
                    autonomy_override=level,
                    freshness_score=1.0,
                    last_signal_at=now_db,
                    target_date=_db_dt(self._engine, target_date),
                    category=clean_category,
                    cadence_minutes=clean_cadence,
                    last_checked_at=None,
                    next_check_at=_db_dt(self._engine, next_check),
                    last_check_summary=(
                        str(last_check_summary).strip()[:500]
                        if last_check_summary is not None and str(last_check_summary).strip()
                        else None
                    ),
                    last_check_status=None,
                    last_check_evidence_json="[]",
                    tracking_config_json=_dumps_json(clean_tracking),
                    origin=clean_origin,
                    evidence_quote=clean_evidence,
                    source_ref=clean_source_ref,
                    next_review_at=_db_dt(self._engine, effective_next_review),
                    fingerprint=clean_fingerprint,
                    created_at=now_db,
                    updated_at=now_db,
                )
            )
        return self.get_objective(uid, objective_id)

    def update_objective(
        self,
        user_id: str,
        objective_id: str,
        *,
        title: str = _UNSET,
        description: str = _UNSET,
        project_id: str | None = _UNSET,
        status: str = _UNSET,
        priority: str = _UNSET,
        horizon: str = _UNSET,
        autonomy_override: int | None = _UNSET,
        freshness_score: float = _UNSET,
        last_signal_at: datetime | None = _UNSET,
        target_date: datetime | None = _UNSET,
        tainted: bool = _UNSET,
        category: str = _UNSET,
        cadence_minutes: int | None = _UNSET,
        tracking_config: Mapping[str, Any] = _UNSET,
        last_check_summary: str | None = _UNSET,
        last_check_status: str | None = _UNSET,
        last_checked_at: datetime | None = _UNSET,
        next_check_at: datetime | None = _UNSET,
        last_check_evidence: Sequence[Mapping[str, Any]] = _UNSET,
        origin: str = _UNSET,
        evidence_quote: str | None = _UNSET,
        source_ref: str | None = _UNSET,
        next_review_at: datetime | None = _UNSET,
        fingerprint: str | None = _UNSET,
        conn: Connection | None = None,
    ) -> PulseObjective:
        uid = self._validate_user_id(user_id)
        now = _utcnow()
        now_db = _db_dt(self._engine, now)

        def _apply(active_conn: Connection) -> PulseObjective:
            existing = (
                active_conn.execute(
                    select(pulse_objectives).where(
                        pulse_objectives.c.objective_id == objective_id,
                        pulse_objectives.c.user_id == uid,
                    )
                )
                .mappings()
                .first()
            )
            if existing is None:
                raise PulseNotFoundError(f"Objective not found: {objective_id}")

            values: dict[str, Any] = {"updated_at": now_db}
            if title is not _UNSET:
                clean_title = " ".join(str(title or "").split()).strip()[:160]
                if not clean_title:
                    raise PulseValidationError("Objective title must not be blank")
                values["title"] = clean_title
            if description is not _UNSET:
                values["description"] = str(description or "").strip()[:4000]
            if project_id is not _UNSET:
                if project_id is None or not str(project_id).strip():
                    values["project_id"] = None
                else:
                    validated = self._validate_owned_projects(active_conn, uid, (str(project_id).strip(),))
                    values["project_id"] = validated[0]
            existing_status = str(existing.get("status") or "active").strip().lower()
            effective_status = existing_status
            if status is not _UNSET:
                clean_status = str(status).strip().lower()
                if clean_status not in VALID_OBJECTIVE_STATUSES:
                    raise PulseValidationError(f"Invalid objective status: {status!r}")
                if existing_status == "rejected" and clean_status != "rejected":
                    raise PulseValidationError("Rejected objectives cannot be reactivated")
                values["status"] = clean_status
                effective_status = clean_status
            if priority is not _UNSET:
                values["priority"] = normalize_objective_priority(priority)
            if horizon is not _UNSET:
                values["horizon"] = normalize_objective_horizon(horizon)
            if category is not _UNSET:
                values["category"] = normalize_objective_category(category)
            effective_cadence = (
                int(existing["cadence_minutes"]) if existing.get("cadence_minutes") is not None else None
            )
            if cadence_minutes is not _UNSET:
                if cadence_minutes is None:
                    values["cadence_minutes"] = None
                    effective_cadence = None
                    if next_check_at is _UNSET:
                        values["next_check_at"] = None
                else:
                    clean_cadence = int(cadence_minutes)
                    if not (15 <= clean_cadence <= 43200):
                        raise PulseValidationError("cadence_minutes must be between 15 and 43200")
                    values["cadence_minutes"] = clean_cadence
                    effective_cadence = clean_cadence
                    if next_check_at is _UNSET and effective_status == "active":
                        values["next_check_at"] = _db_dt(
                            self._engine, now + timedelta(minutes=clean_cadence)
                        )
            elif status is not _UNSET and effective_status == "active" and effective_cadence is not None:
                if next_check_at is _UNSET and existing.get("next_check_at") is None:
                    values["next_check_at"] = _db_dt(
                        self._engine, now + timedelta(minutes=effective_cadence)
                    )
            if tracking_config is not _UNSET:
                values["tracking_config_json"] = _dumps_json(
                    dict(tracking_config) if isinstance(tracking_config, Mapping) else {}
                )
            elif status is not _UNSET:
                existing_cfg = _loads_json_dict(existing.get("tracking_config_json"))
                if "retired_by" in existing_cfg or "previous_status" in existing_cfg:
                    existing_cfg.pop("retired_by", None)
                    existing_cfg.pop("previous_status", None)
                    values["tracking_config_json"] = _dumps_json(existing_cfg)
            if last_check_summary is not _UNSET:
                values["last_check_summary"] = (
                    str(last_check_summary).strip()[:500]
                    if last_check_summary is not None and str(last_check_summary).strip()
                    else None
                )
            if last_check_status is not _UNSET:
                if last_check_status is None:
                    values["last_check_status"] = None
                else:
                    clean_cs = str(last_check_status).strip().lower()
                    if clean_cs not in VALID_OBJECTIVE_CHECK_STATUSES:
                        raise PulseValidationError(f"Invalid last_check_status: {last_check_status!r}")
                    values["last_check_status"] = clean_cs
            if last_checked_at is not _UNSET:
                values["last_checked_at"] = _db_dt(self._engine, last_checked_at)
            if next_check_at is not _UNSET:
                values["next_check_at"] = _db_dt(self._engine, next_check_at)
            if last_check_evidence is not _UNSET:
                values["last_check_evidence_json"] = _dumps_json(
                    [dict(item) for item in last_check_evidence if isinstance(item, Mapping)]
                )
            if autonomy_override is not _UNSET:
                if autonomy_override is None:
                    values["autonomy_override"] = None
                else:
                    level = int(autonomy_override)
                    if not (0 <= level <= 4):
                        raise PulseValidationError("autonomy_override must be between 0 and 4")
                    values["autonomy_override"] = level
            if freshness_score is not _UNSET:
                values["freshness_score"] = max(0.0, min(1.0, float(freshness_score)))
            if last_signal_at is not _UNSET:
                values["last_signal_at"] = _db_dt(self._engine, last_signal_at)
            if target_date is not _UNSET:
                values["target_date"] = _db_dt(self._engine, target_date)
                if next_review_at is _UNSET and effective_status == "active":
                    values["next_review_at"] = _db_dt(
                        self._engine,
                        compute_next_review_at(target_date, now=now),
                    )
            if tainted is not _UNSET:
                values["tainted"] = bool(tainted)
            if origin is not _UNSET:
                clean_origin = str(origin or "").strip().lower()
                if clean_origin not in VALID_OBJECTIVE_ORIGINS:
                    raise PulseValidationError(f"Invalid objective origin: {origin!r}")
                values["origin"] = clean_origin
            if evidence_quote is not _UNSET:
                values["evidence_quote"] = (
                    " ".join(str(evidence_quote).split()).strip()[:200]
                    if evidence_quote is not None and str(evidence_quote).strip()
                    else None
                )
            if source_ref is not _UNSET:
                values["source_ref"] = (
                    str(source_ref).strip()[:500]
                    if source_ref is not None and str(source_ref).strip()
                    else None
                )
            if next_review_at is not _UNSET:
                values["next_review_at"] = _db_dt(self._engine, next_review_at)
            elif status is not _UNSET and effective_status == "active" and existing.get("next_review_at") is None:
                eff_due = target_date if target_date is not _UNSET else _ensure_utc(existing.get("target_date"))
                values["next_review_at"] = _db_dt(
                    self._engine,
                    compute_next_review_at(eff_due, now=now),
                )
            if fingerprint is not _UNSET:
                values["fingerprint"] = (
                    str(fingerprint).strip()[:128]
                    if fingerprint is not None and str(fingerprint).strip()
                    else None
                )

            active_conn.execute(
                update(pulse_objectives)
                .where(
                    pulse_objectives.c.objective_id == objective_id,
                    pulse_objectives.c.user_id == uid,
                )
                .values(**values)
            )
            reloaded = (
                active_conn.execute(
                    select(pulse_objectives).where(
                        pulse_objectives.c.objective_id == objective_id,
                        pulse_objectives.c.user_id == uid,
                    )
                )
                .mappings()
                .one()
            )
            return self._row_to_objective(reloaded)

        if conn is not None:
            return _apply(conn)
        with self._engine.begin() as active_conn:
            return _apply(active_conn)

    def delete_objective(self, user_id: str, objective_id: str) -> bool:
        """Tombstone an owned Pulse objective (``status='rejected'``) keeping its fingerprint so it never returns."""
        uid = self._validate_user_id(user_id)
        now_db = _db_dt(self._engine, _utcnow())
        with self._engine.begin() as conn:
            row = (
                conn.execute(
                    select(pulse_objectives.c.pulse_id).where(
                        pulse_objectives.c.objective_id == objective_id,
                        pulse_objectives.c.user_id == uid,
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise PulseNotFoundError(f"Objective not found: {objective_id}")
            pulse_id = str(row["pulse_id"])
            res = conn.execute(
                update(pulse_objectives)
                .where(
                    pulse_objectives.c.objective_id == objective_id,
                    pulse_objectives.c.user_id == uid,
                )
                .values(
                    status="rejected",
                    next_check_at=None,
                    next_review_at=None,
                    updated_at=now_db,
                )
            )
            deleted = int(res.rowcount or 0) > 0
        if deleted:
            self.emit_event(
                uid,
                pulse_id,
                "pulse.objective.updated",
                {"objective_id": objective_id, "deleted": True, "status": "rejected"},
            )
        return deleted

    def list_due_objectives(
        self,
        user_id: str,
        pulse_id: str,
        *,
        now: datetime | None = None,
    ) -> list[PulseObjective]:
        """List active objectives with a configured cadence that are due for checking."""
        uid = self._validate_user_id(user_id)
        cutoff = _db_dt(self._engine, _utcnow(now))
        with self._engine.connect() as conn:
            rows = (
                conn.execute(
                    select(pulse_objectives)
                    .where(
                        pulse_objectives.c.user_id == uid,
                        pulse_objectives.c.pulse_id == pulse_id,
                        pulse_objectives.c.status == "active",
                        pulse_objectives.c.cadence_minutes.is_not(None),
                        or_(
                            pulse_objectives.c.next_check_at.is_(None),
                            pulse_objectives.c.next_check_at <= cutoff,
                        ),
                    )
                    .order_by(pulse_objectives.c.next_check_at.asc(), pulse_objectives.c.created_at.asc())
                )
                .mappings()
                .all()
            )
        return [self._row_to_objective(r) for r in rows]

    def record_objective_check(
        self,
        user_id: str,
        objective_id: str,
        *,
        status: str,
        summary: str,
        evidence: Sequence[Mapping[str, Any]] = (),
        checked_at: datetime | None = None,
        next_check_at: datetime | None = None,
        conn: Connection | None = None,
    ) -> PulseObjective:
        """Persist an objective check result honoring P1-1: never advance last_checked_at without verified evidence."""
        uid = self._validate_user_id(user_id)
        clean_status = str(status or "").strip().lower()
        if clean_status not in VALID_OBJECTIVE_CHECK_STATUSES:
            raise PulseValidationError(f"Invalid objective check status: {status!r}")
        now = _utcnow(checked_at)
        now_db = _db_dt(self._engine, now)
        clean_evidence = [dict(e) for e in evidence if isinstance(e, Mapping)]
        clean_summary = str(summary or "").strip()[:500] or None

        def _apply(active_conn: Connection) -> PulseObjective:
            existing = (
                active_conn.execute(
                    select(pulse_objectives).where(
                        pulse_objectives.c.objective_id == objective_id,
                        pulse_objectives.c.user_id == uid,
                    )
                )
                .mappings()
                .first()
            )
            if existing is None:
                raise PulseNotFoundError(f"Objective not found: {objective_id}")

            cadence = (
                int(existing["cadence_minutes"]) if existing.get("cadence_minutes") is not None else None
            )
            computed_next = next_check_at
            if computed_next is None and cadence is not None:
                if clean_status == "failed":
                    computed_next = now + timedelta(minutes=min(cadence, 60))
                else:
                    computed_next = now + timedelta(minutes=cadence)

            values: dict[str, Any] = {
                "last_check_status": clean_status,
                "last_check_summary": clean_summary,
                "last_check_evidence_json": _dumps_json(clean_evidence),
                "updated_at": now_db,
            }
            if computed_next is not None:
                values["next_check_at"] = _db_dt(self._engine, computed_next)

            # P1-1 invariant: only advance last_checked_at and freshness when verified with real evidence.
            if clean_status in ("success", "partial") and len(clean_evidence) > 0:
                values["last_checked_at"] = now_db
                values["freshness_score"] = 1.0
                values["last_signal_at"] = now_db

            active_conn.execute(
                update(pulse_objectives)
                .where(
                    pulse_objectives.c.objective_id == objective_id,
                    pulse_objectives.c.user_id == uid,
                )
                .values(**values)
            )
            reloaded = (
                active_conn.execute(
                    select(pulse_objectives).where(
                        pulse_objectives.c.objective_id == objective_id,
                        pulse_objectives.c.user_id == uid,
                    )
                )
                .mappings()
                .one()
            )
            return self._row_to_objective(reloaded)

        if conn is not None:
            return _apply(conn)
        with self._engine.begin() as active_conn:
            return _apply(active_conn)

    def patch_objective_tracking_config(
        self,
        user_id: str,
        objective_id: str,
        *,
        add_sources: Sequence[str] = (),
        remove_sources: Sequence[str] = (),
        add_criteria: Sequence[str] = (),
        cadence_minutes: int | None = _UNSET,
        notes: str | None = _UNSET,
        auto_check_approved: bool | None = _UNSET,
        conn: Connection | None = None,
    ) -> PulseObjective:
        """Safely merge tracking configuration updates on an owned objective."""
        uid = self._validate_user_id(user_id)
        now = _utcnow()
        now_db = _db_dt(self._engine, now)

        def _apply(active_conn: Connection) -> PulseObjective:
            existing = (
                active_conn.execute(
                    select(pulse_objectives).where(
                        pulse_objectives.c.objective_id == objective_id,
                        pulse_objectives.c.user_id == uid,
                    )
                )
                .mappings()
                .first()
            )
            if existing is None:
                raise PulseNotFoundError(f"Objective not found: {objective_id}")

            cfg = _loads_json_dict(existing.get("tracking_config_json"))
            sources = [str(s).strip() for s in cfg.get("sources", []) if isinstance(s, str) and s.strip()]
            criteria = [str(c).strip() for c in cfg.get("criteria", []) if isinstance(c, str) and c.strip()]

            remove_set = {str(s).strip().lower() for s in remove_sources if str(s).strip()}
            if remove_set:
                sources = [s for s in sources if s.lower() not in remove_set]
            existing_lower = {s.lower() for s in sources}
            for src in add_sources:
                clean_src = str(src or "").strip()[:160]
                if clean_src and clean_src.lower() not in existing_lower:
                    sources.append(clean_src)
                    existing_lower.add(clean_src.lower())

            criteria_lower = {c.lower() for c in criteria}
            for crit in add_criteria:
                clean_crit = str(crit or "").strip()[:200]
                if clean_crit and clean_crit.lower() not in criteria_lower:
                    criteria.append(clean_crit)
                    criteria_lower.add(clean_crit.lower())

            cfg["sources"] = sources[:20]
            cfg["criteria"] = criteria[:20]
            if notes is not _UNSET:
                cfg["notes"] = str(notes or "").strip()[:500]
            if auto_check_approved is not _UNSET:
                cfg["auto_check_approved"] = bool(auto_check_approved)

            values: dict[str, Any] = {
                "tracking_config_json": _dumps_json(cfg),
                "updated_at": now_db,
            }
            if cadence_minutes is not _UNSET:
                if cadence_minutes is None:
                    values["cadence_minutes"] = None
                    values["next_check_at"] = None
                else:
                    clean_cadence = int(cadence_minutes)
                    if not (15 <= clean_cadence <= 43200):
                        raise PulseValidationError("cadence_minutes must be between 15 and 43200")
                    values["cadence_minutes"] = clean_cadence
                    if str(existing.get("status") or "active") == "active":
                        values["next_check_at"] = _db_dt(
                            self._engine, now + timedelta(minutes=clean_cadence)
                        )
            elif existing.get("cadence_minutes") is not None and str(existing.get("status") or "active") == "active":
                values["next_check_at"] = _db_dt(
                    self._engine, now + timedelta(minutes=int(existing["cadence_minutes"]))
                )

            active_conn.execute(
                update(pulse_objectives)
                .where(
                    pulse_objectives.c.objective_id == objective_id,
                    pulse_objectives.c.user_id == uid,
                )
                .values(**values)
            )
            reloaded = (
                active_conn.execute(
                    select(pulse_objectives).where(
                        pulse_objectives.c.objective_id == objective_id,
                        pulse_objectives.c.user_id == uid,
                    )
                )
                .mappings()
                .one()
            )
            return self._row_to_objective(reloaded)

        if conn is not None:
            return _apply(conn)
        with self._engine.begin() as active_conn:
            return _apply(active_conn)

    # ------------------------------------------------------------------
    # Initiatives CRUD & Feed pagination
    # ------------------------------------------------------------------

    def create_initiative(
        self,
        user_id: str,
        pulse_id: str,
        *,
        kind: str,
        title: str,
        dedupe_key: str,
        objective_id: str | None = None,
        project_id: str | None = None,
        state: str = "evaluating",
        urgency: str = "normal",
        summary_markdown: str = "",
        why_now: str = "",
        scores: Mapping[str, float] | None = None,
        composite_score: float = 0.0,
        orchestrated_conversation_id: str | None = None,
        worktree_branch: str | None = None,
        agents_involved: Sequence[str] = (),
        topic_tags: Sequence[str] = (),
        tokens_spent: int = 0,
        tainted: bool = False,
        actions_schema: Sequence[Mapping[str, Any]] = (),
        metadata: Mapping[str, Any] | None = None,
        snoozed_until: datetime | None = None,
        created_at: datetime | None = None,
    ) -> PulseInitiative:
        uid = self._validate_user_id(user_id)
        clean_kind = str(kind or "").strip().lower()
        if clean_kind not in VALID_INITIATIVE_KINDS:
            raise PulseValidationError(f"Invalid initiative kind: {kind!r}")
        clean_state = str(state or "evaluating").strip().lower()
        if clean_state not in VALID_INITIATIVE_STATES:
            raise PulseValidationError(f"Invalid initiative state: {state!r}")
        clean_urgency = str(urgency or "normal").strip().lower()
        if clean_urgency not in VALID_INITIATIVE_URGENCIES:
            raise PulseValidationError(f"Invalid initiative urgency: {urgency!r}")
        clean_title = " ".join(str(title or "").split()).strip()[:180]
        if not clean_title:
            raise PulseValidationError("Initiative title must not be blank")
        clean_dedupe = str(dedupe_key or "").strip()[:64]
        if not clean_dedupe:
            raise PulseValidationError("Initiative dedupe_key must not be blank")

        now = _utcnow(created_at)
        now_db = _db_dt(self._engine, now)
        initiative_id = f"init_{uuid.uuid4().hex[:20]}"

        with self._engine.begin() as conn:
            self._require_pulse_row(conn, uid, pulse_id)
            clean_project_id: str | None = None
            if project_id is not None and str(project_id).strip():
                validated = self._validate_owned_projects(conn, uid, (str(project_id).strip(),))
                clean_project_id = validated[0]
            clean_objective_id: str | None = None
            if objective_id is not None and str(objective_id).strip():
                candidate_obj_id = str(objective_id).strip()[:64]
                found_obj = conn.execute(
                    select(pulse_objectives.c.objective_id).where(
                        pulse_objectives.c.objective_id == candidate_obj_id,
                        pulse_objectives.c.user_id == uid,
                        pulse_objectives.c.pulse_id == pulse_id,
                    )
                ).scalar()
                if found_obj is None:
                    raise PulseNotFoundError(
                        f"Objective not found or not accessible for pulse: {candidate_obj_id}"
                    )
                clean_objective_id = str(found_obj)

            conn.execute(
                insert(pulse_initiatives).values(
                    initiative_id=initiative_id,
                    user_id=uid,
                    pulse_id=pulse_id,
                    objective_id=clean_objective_id,
                    project_id=clean_project_id,
                    kind=clean_kind,
                    state=clean_state,
                    urgency=clean_urgency,
                    title=clean_title,
                    summary_markdown=str(summary_markdown or ""),
                    why_now=str(why_now or "")[:400],
                    dedupe_key=clean_dedupe,
                    scores_json=_dumps_json(dict(scores or {})),
                    composite_score=float(composite_score),
                    orchestrated_conversation_id=(
                        str(orchestrated_conversation_id).strip()[:255] if orchestrated_conversation_id else None
                    ),
                    worktree_branch=str(worktree_branch).strip()[:160] if worktree_branch else None,
                    agents_involved_json=_dumps_json([str(a) for a in agents_involved]),
                    topic_tags_json=_dumps_json([str(t).strip().lower()[:80] for t in topic_tags if str(t).strip()]),
                    tokens_spent=max(0, int(tokens_spent)),
                    tainted=bool(tainted),
                    actions_schema_json=_dumps_json([dict(a) for a in actions_schema]),
                    metadata_json=_dumps_json(dict(metadata or {})),
                    resolved_via=None,
                    resolved_at=None,
                    snoozed_until=_db_dt(self._engine, snoozed_until),
                    created_at=now_db,
                    updated_at=now_db,
                )
            )
        return self.get_initiative(uid, initiative_id)

    def get_initiative(
        self,
        user_id: str,
        initiative_id: str,
        *,
        conn: Connection | None = None,
        for_update: bool = False,
    ) -> PulseInitiative:
        uid = self._validate_user_id(user_id)
        stmt = select(pulse_initiatives).where(
            pulse_initiatives.c.initiative_id == initiative_id,
            pulse_initiatives.c.user_id == uid,
        )
        if for_update and self._engine.dialect.name != "sqlite":
            stmt = stmt.with_for_update()

        def _fetch(active_conn: Connection) -> PulseInitiative:
            row = active_conn.execute(stmt).mappings().first()
            if row is None:
                raise PulseNotFoundError(f"Initiative not found: {initiative_id}")
            return self._row_to_initiative(row)

        if conn is not None:
            return _fetch(conn)
        with self._engine.connect() as owned_conn:
            return _fetch(owned_conn)

    def update_initiative(
        self,
        user_id: str,
        initiative_id: str,
        *,
        state: str = _UNSET,
        urgency: str = _UNSET,
        title: str = _UNSET,
        summary_markdown: str = _UNSET,
        why_now: str = _UNSET,
        scores: Mapping[str, float] = _UNSET,
        composite_score: float = _UNSET,
        orchestrated_conversation_id: str | None = _UNSET,
        worktree_branch: str | None = _UNSET,
        agents_involved: Sequence[str] = _UNSET,
        topic_tags: Sequence[str] = _UNSET,
        tokens_spent: int = _UNSET,
        tainted: bool = _UNSET,
        actions_schema: Sequence[Mapping[str, Any]] = _UNSET,
        metadata: Mapping[str, Any] = _UNSET,
        resolved_via: str | None = _UNSET,
        resolved_at: datetime | None = _UNSET,
        snoozed_until: datetime | None = _UNSET,
    ) -> PulseInitiative:
        uid = self._validate_user_id(user_id)
        now_db = _db_dt(self._engine, _utcnow())

        with self._engine.begin() as conn:
            existing = (
                conn.execute(
                    select(pulse_initiatives).where(
                        pulse_initiatives.c.initiative_id == initiative_id,
                        pulse_initiatives.c.user_id == uid,
                    )
                )
                .mappings()
                .first()
            )
            if existing is None:
                raise PulseNotFoundError(f"Initiative not found: {initiative_id}")

            values: dict[str, Any] = {"updated_at": now_db}
            if state is not _UNSET:
                clean_state = str(state).strip().lower()
                if clean_state not in VALID_INITIATIVE_STATES:
                    raise PulseValidationError(f"Invalid initiative state: {state!r}")
                values["state"] = clean_state
            if urgency is not _UNSET:
                clean_urgency = str(urgency).strip().lower()
                if clean_urgency not in VALID_INITIATIVE_URGENCIES:
                    raise PulseValidationError(f"Invalid initiative urgency: {urgency!r}")
                values["urgency"] = clean_urgency
            if title is not _UNSET:
                clean_title = " ".join(str(title or "").split()).strip()[:180]
                if not clean_title:
                    raise PulseValidationError("Initiative title must not be blank")
                values["title"] = clean_title
            if summary_markdown is not _UNSET:
                values["summary_markdown"] = str(summary_markdown or "")
            if why_now is not _UNSET:
                values["why_now"] = str(why_now or "")[:400]
            if scores is not _UNSET:
                values["scores_json"] = _dumps_json(dict(scores or {}))
            if composite_score is not _UNSET:
                values["composite_score"] = float(composite_score)
            if orchestrated_conversation_id is not _UNSET:
                values["orchestrated_conversation_id"] = (
                    str(orchestrated_conversation_id).strip()[:255] if orchestrated_conversation_id else None
                )
            if worktree_branch is not _UNSET:
                values["worktree_branch"] = str(worktree_branch).strip()[:160] if worktree_branch else None
            if agents_involved is not _UNSET:
                values["agents_involved_json"] = _dumps_json([str(a) for a in agents_involved])
            if topic_tags is not _UNSET:
                values["topic_tags_json"] = _dumps_json(
                    [str(t).strip().lower()[:80] for t in topic_tags if str(t).strip()]
                )
            if tokens_spent is not _UNSET:
                values["tokens_spent"] = max(0, int(tokens_spent))
            if tainted is not _UNSET:
                values["tainted"] = bool(tainted)
            if actions_schema is not _UNSET:
                values["actions_schema_json"] = _dumps_json([dict(a) for a in actions_schema])
            if metadata is not _UNSET:
                values["metadata_json"] = _dumps_json(dict(metadata or {}))
            if resolved_via is not _UNSET:
                values["resolved_via"] = str(resolved_via).strip()[:24] if resolved_via else None
            if resolved_at is not _UNSET:
                values["resolved_at"] = _db_dt(self._engine, resolved_at)
            if snoozed_until is not _UNSET:
                values["snoozed_until"] = _db_dt(self._engine, snoozed_until)

            conn.execute(
                update(pulse_initiatives)
                .where(
                    pulse_initiatives.c.initiative_id == initiative_id,
                    pulse_initiatives.c.user_id == uid,
                )
                .values(**values)
            )
        return self.get_initiative(uid, initiative_id)

    def merge_initiative_metadata(
        self,
        user_id: str,
        initiative_id: str,
        updates: Mapping[str, Any],
        *,
        remove_keys: Sequence[str] = (),
        conn: Connection | None = None,
    ) -> PulseInitiative:
        """Atomically merge keys into ``pulse_initiatives.metadata_json`` without clobbering concurrent writes."""
        uid = self._validate_user_id(user_id)
        now_db = _db_dt(self._engine, _utcnow())

        def _apply(active_conn: Connection) -> None:
            existing = (
                active_conn.execute(
                    select(pulse_initiatives.c.metadata_json).where(
                        pulse_initiatives.c.initiative_id == initiative_id,
                        pulse_initiatives.c.user_id == uid,
                    )
                )
                .mappings()
                .first()
            )
            if existing is None:
                raise PulseNotFoundError(f"Initiative not found: {initiative_id}")
            current_meta = _loads_json_dict(existing.get("metadata_json"))
            if not isinstance(current_meta, dict):
                current_meta = {}
            for key in remove_keys:
                current_meta.pop(str(key), None)
            for key, val in (updates or {}).items():
                current_meta[str(key)] = val
            active_conn.execute(
                update(pulse_initiatives)
                .where(
                    pulse_initiatives.c.initiative_id == initiative_id,
                    pulse_initiatives.c.user_id == uid,
                )
                .values(
                    metadata_json=_dumps_json(current_meta),
                    updated_at=now_db,
                )
            )

        if conn is not None:
            _apply(conn)
            row = (
                conn.execute(
                    select(pulse_initiatives).where(
                        pulse_initiatives.c.initiative_id == initiative_id,
                        pulse_initiatives.c.user_id == uid,
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise PulseNotFoundError(f"Initiative not found: {initiative_id}")
            return self._row_to_initiative(row)

        with self._engine.begin() as owned_conn:
            _apply(owned_conn)
        return self.get_initiative(uid, initiative_id)

    def transition_initiative_state(
        self,
        user_id: str,
        initiative_id: str,
        *,
        expected_states: Sequence[str] | Iterable[str],
        new_state: str,
        resolved_via: str | None = _UNSET,
        resolved_at: datetime | None = _UNSET,
        snoozed_until: datetime | None = _UNSET,
        conn: Connection | None = None,
    ) -> PulseInitiative | None:
        """Atomically compare-and-swap an initiative's state if currently in ``expected_states``."""
        uid = self._validate_user_id(user_id)
        clean_new = str(new_state or "").strip().lower()
        if clean_new not in VALID_INITIATIVE_STATES:
            raise PulseValidationError(f"Invalid initiative state: {new_state!r}")

        clean_expected: list[str] = []
        for raw_state in expected_states:
            candidate = str(raw_state or "").strip().lower()
            if candidate not in VALID_INITIATIVE_STATES:
                raise PulseValidationError(f"Invalid expected initiative state: {raw_state!r}")
            if candidate not in clean_expected:
                clean_expected.append(candidate)
        if not clean_expected:
            raise PulseValidationError("expected_states must contain at least one valid state")

        now_db = _db_dt(self._engine, _utcnow())
        values: dict[str, Any] = {
            "state": clean_new,
            "updated_at": now_db,
        }
        if resolved_via is not _UNSET:
            values["resolved_via"] = str(resolved_via).strip()[:24] if resolved_via else None
        if resolved_at is not _UNSET:
            values["resolved_at"] = _db_dt(self._engine, resolved_at)
        if snoozed_until is not _UNSET:
            values["snoozed_until"] = _db_dt(self._engine, snoozed_until)

        def _apply(active_conn: Connection) -> PulseInitiative | None:
            result = active_conn.execute(
                update(pulse_initiatives)
                .where(
                    pulse_initiatives.c.initiative_id == initiative_id,
                    pulse_initiatives.c.user_id == uid,
                    pulse_initiatives.c.state.in_(clean_expected),
                )
                .values(**values)
            )
            if result.rowcount != 1:
                return None
            row = (
                active_conn.execute(
                    select(pulse_initiatives).where(
                        pulse_initiatives.c.initiative_id == initiative_id,
                        pulse_initiatives.c.user_id == uid,
                    )
                )
                .mappings()
                .first()
            )
            return self._row_to_initiative(row) if row is not None else None

        if conn is not None:
            return _apply(conn)
        with self._engine.begin() as active_conn:
            return _apply(active_conn)

    def find_recent_initiative_by_dedupe_key(
        self,
        pulse_id: str,
        dedupe_key: str,
        *,
        within_hours: int = 72,
        now: datetime | None = None,
    ) -> PulseInitiative | None:
        cutoff = _db_dt(self._engine, _utcnow(now) - timedelta(hours=max(0, int(within_hours))))
        with self._engine.connect() as conn:
            row = (
                conn.execute(
                    select(pulse_initiatives)
                    .where(
                        pulse_initiatives.c.pulse_id == pulse_id,
                        pulse_initiatives.c.dedupe_key == dedupe_key,
                        pulse_initiatives.c.created_at >= cutoff,
                    )
                    .order_by(pulse_initiatives.c.created_at.desc())
                    .limit(1)
                )
                .mappings()
                .first()
            )
        return self._row_to_initiative(row) if row is not None else None

    def count_feed_items_since(self, pulse_id: str, since: datetime) -> int:
        cutoff = _db_dt(self._engine, since)
        with self._engine.connect() as conn:
            return int(
                conn.execute(
                    select(func.count(pulse_initiatives.c.initiative_id)).where(
                        pulse_initiatives.c.pulse_id == pulse_id,
                        pulse_initiatives.c.kind == "feed_item",
                        pulse_initiatives.c.created_at >= cutoff,
                    )
                ).scalar()
                or 0
            )

    def has_recent_dedupe_key(
        self,
        pulse_id: str,
        dedupe_key: str,
        *,
        within_days: int = 7,
        now: datetime | None = None,
    ) -> bool:
        cutoff = _db_dt(self._engine, _utcnow(now) - timedelta(days=max(0, int(within_days))))
        with self._engine.connect() as conn:
            found = conn.execute(
                select(pulse_initiatives.c.initiative_id)
                .where(
                    pulse_initiatives.c.pulse_id == pulse_id,
                    pulse_initiatives.c.dedupe_key == dedupe_key,
                    pulse_initiatives.c.created_at >= cutoff,
                )
                .limit(1)
            ).scalar()
            return found is not None

    def count_proactive_initiatives_since(
        self,
        pulse_id: str,
        since: datetime,
        *,
        exclude_kinds: Sequence[str] = ("daily_digest", "feed_item"),
        exclude_urgencies: Sequence[str] = (),
    ) -> int:
        cutoff = _db_dt(self._engine, since)
        stmt = select(func.count(pulse_initiatives.c.initiative_id)).where(
            pulse_initiatives.c.pulse_id == pulse_id,
            pulse_initiatives.c.created_at >= cutoff,
        )
        clean_kinds = tuple(str(k).strip().lower() for k in exclude_kinds if str(k).strip())
        if clean_kinds:
            stmt = stmt.where(pulse_initiatives.c.kind.notin_(clean_kinds))
        clean_urgencies = tuple(str(u).strip().lower() for u in exclude_urgencies if str(u).strip())
        if clean_urgencies:
            stmt = stmt.where(pulse_initiatives.c.urgency.notin_(clean_urgencies))
        with self._engine.connect() as conn:
            return int(conn.execute(stmt).scalar() or 0)

    def last_proactive_initiative_at(
        self,
        pulse_id: str,
        *,
        exclude_kinds: Sequence[str] = ("daily_digest", "feed_item"),
        exclude_urgencies: Sequence[str] = ("digest",),
    ) -> datetime | None:
        stmt = (
            select(pulse_initiatives.c.created_at)
            .where(pulse_initiatives.c.pulse_id == pulse_id)
            .order_by(pulse_initiatives.c.created_at.desc())
            .limit(1)
        )
        clean_kinds = tuple(str(k).strip().lower() for k in exclude_kinds if str(k).strip())
        if clean_kinds:
            stmt = stmt.where(pulse_initiatives.c.kind.notin_(clean_kinds))
        clean_urgencies = tuple(str(u).strip().lower() for u in exclude_urgencies if str(u).strip())
        if clean_urgencies:
            stmt = stmt.where(pulse_initiatives.c.urgency.notin_(clean_urgencies))
        with self._engine.connect() as conn:
            val = conn.execute(stmt).scalar()
        return _ensure_utc(val)

    def recent_feedback_counts(
        self,
        pulse_id: str,
        *,
        within_days: int = 7,
        now: datetime | None = None,
    ) -> dict[str, int]:
        cutoff = _db_dt(self._engine, _utcnow(now) - timedelta(days=max(1, int(within_days))))
        with self._engine.connect() as conn:
            rows = conn.execute(
                select(
                    pulse_feedback_signals.c.signal_kind,
                    func.count(pulse_feedback_signals.c.signal_id),
                )
                .where(
                    pulse_feedback_signals.c.pulse_id == pulse_id,
                    pulse_feedback_signals.c.created_at >= cutoff,
                )
                .group_by(pulse_feedback_signals.c.signal_kind)
            ).all()
        return {str(kind): int(cnt or 0) for kind, cnt in rows if kind}

    def has_similar_recent_initiative(
        self,
        pulse_id: str,
        *,
        title: str = "",
        project_id: str | None = None,
        topic_tags: Sequence[str] = (),
        within_hours: int = 12,
        now: datetime | None = None,
    ) -> bool:
        if int(within_hours) <= 0:
            return False
        cutoff = _db_dt(self._engine, _utcnow(now) - timedelta(hours=int(within_hours)))
        generic_tags = frozenset({"conversation", "project", "memory", "general", "system", "code", "proactive"})

        def _tokens(raw: str) -> set[str]:
            return {
                tok
                for tok in re.findall(r"[a-z0-9_]{3,}", str(raw or "").lower())
                if tok not in {"para", "com", "que", "voc", "voce", "the", "and", "for", "with", "from", "your"}
            }

        cand_tokens = _tokens(title)
        cand_tags = {str(t).strip().lower() for t in topic_tags if str(t).strip()}
        cand_specific = cand_tags - generic_tags

        with self._engine.connect() as conn:
            rows = (
                conn.execute(
                    select(
                        pulse_initiatives.c.title,
                        pulse_initiatives.c.project_id,
                        pulse_initiatives.c.topic_tags_json,
                    )
                    .where(
                        pulse_initiatives.c.pulse_id == pulse_id,
                        pulse_initiatives.c.kind != "daily_digest",
                        pulse_initiatives.c.state != "cancelled",
                        pulse_initiatives.c.created_at >= cutoff,
                    )
                    .order_by(pulse_initiatives.c.created_at.desc())
                    .limit(25)
                )
                .mappings()
                .all()
            )

        for row in rows:
            existing_tokens = _tokens(str(row.get("title") or ""))
            if cand_tokens and existing_tokens:
                union = cand_tokens | existing_tokens
                if union and (len(cand_tokens & existing_tokens) / len(union)) >= 0.60:
                    return True

            existing_pid = str(row["project_id"]) if row.get("project_id") else None
            existing_tags = {str(t).strip().lower() for t in _loads_json_list(row.get("topic_tags_json")) if str(t).strip()}
            if project_id and existing_pid and project_id == existing_pid:
                overlap_specific = cand_specific & (existing_tags - generic_tags)
                if overlap_specific or len(cand_tags & existing_tags) >= 2:
                    return True
        return False

    def list_feed(
        self,
        user_id: str,
        *,
        pulse_id: str | None = None,
        state: str | None = None,
        project_id: str | None = None,
        kinds: Sequence[str] | None = None,
        cursor: str | None = None,
        limit: int = 20,
    ) -> tuple[list[PulseInitiative], str | None]:
        """Return deterministically cursor-paginated initiatives ordered by ``(created_at DESC, initiative_id DESC)``."""
        uid = self._validate_user_id(user_id)
        page_size = max(1, min(100, int(limit)))

        stmt = select(pulse_initiatives).where(pulse_initiatives.c.user_id == uid)
        if pulse_id is not None:
            stmt = stmt.where(pulse_initiatives.c.pulse_id == pulse_id)
        if state is not None:
            clean_state = str(state).strip().lower()
            if clean_state not in VALID_INITIATIVE_STATES:
                raise PulseValidationError(f"Invalid initiative state: {state!r}")
            stmt = stmt.where(pulse_initiatives.c.state == clean_state)
        if project_id is not None:
            stmt = stmt.where(pulse_initiatives.c.project_id == project_id)
        if kinds is not None:
            clean_kinds: list[str] = []
            for raw_k in kinds:
                ck = str(raw_k or "").strip().lower()
                if not ck:
                    continue
                if ck not in VALID_INITIATIVE_KINDS:
                    raise PulseValidationError(f"Invalid initiative kind: {raw_k!r}")
                if ck not in clean_kinds:
                    clean_kinds.append(ck)
            if clean_kinds:
                stmt = stmt.where(pulse_initiatives.c.kind.in_(clean_kinds))
        if cursor is not None and str(cursor).strip():
            cursor_dt, cursor_id = _decode_feed_cursor(str(cursor).strip())
            cursor_dt_db = _db_dt(self._engine, cursor_dt)
            stmt = stmt.where(
                or_(
                    pulse_initiatives.c.created_at < cursor_dt_db,
                    and_(
                        pulse_initiatives.c.created_at == cursor_dt_db,
                        pulse_initiatives.c.initiative_id < cursor_id,
                    ),
                )
            )

        stmt = stmt.order_by(
            pulse_initiatives.c.created_at.desc(),
            pulse_initiatives.c.initiative_id.desc(),
        ).limit(page_size + 1)

        with self._engine.connect() as conn:
            rows = conn.execute(stmt).mappings().all()

        has_more = len(rows) > page_size
        page_rows = rows[:page_size]
        items = [self._row_to_initiative(r) for r in page_rows]
        next_cursor = (
            _encode_feed_cursor(items[-1].created_at or _utcnow(), items[-1].initiative_id)
            if has_more and items
            else None
        )
        return items, next_cursor

    # ------------------------------------------------------------------
    # Observation cursors
    # ------------------------------------------------------------------

    def get_cursor(self, pulse_id: str, collector_name: str) -> dict[str, Any]:
        with self._engine.connect() as conn:
            raw = conn.execute(
                select(pulse_observation_cursors.c.cursor_json).where(
                    pulse_observation_cursors.c.pulse_id == pulse_id,
                    pulse_observation_cursors.c.collector_name == collector_name,
                )
            ).scalar()
            return _loads_json_dict(raw) if raw is not None else {}

    def set_cursor(
        self,
        user_id: str,
        pulse_id: str,
        collector_name: str,
        cursor_dict: Mapping[str, Any],
        last_delta_count: int = 0,
    ) -> dict[str, Any]:
        uid = self._validate_user_id(user_id)
        clean_collector = str(collector_name or "").strip()[:64]
        if not clean_collector:
            raise PulseValidationError("collector_name must not be blank")
        payload = dict(cursor_dict or {})
        now_db = _db_dt(self._engine, _utcnow())

        max_attempts = len(_SQLITE_LOCK_RETRY_BACKOFFS) + 1
        for attempt in range(max_attempts):
            try:
                with self._engine.begin() as conn:
                    self._require_pulse_row(conn, uid, pulse_id)
                    res = conn.execute(
                        update(pulse_observation_cursors)
                        .where(
                            pulse_observation_cursors.c.pulse_id == pulse_id,
                            pulse_observation_cursors.c.collector_name == clean_collector,
                        )
                        .values(
                            user_id=uid,
                            cursor_json=_dumps_json(payload),
                            last_delta_count=max(0, int(last_delta_count)),
                            updated_at=now_db,
                        )
                    )
                    if int(res.rowcount or 0) == 0:
                        conn.execute(
                            insert(pulse_observation_cursors).values(
                                pulse_id=pulse_id,
                                collector_name=clean_collector,
                                user_id=uid,
                                cursor_json=_dumps_json(payload),
                                last_delta_count=max(0, int(last_delta_count)),
                                updated_at=now_db,
                            )
                        )
                return payload
            except OperationalError as exc:
                if not _is_transient_sqlite_lock(exc) or attempt >= len(_SQLITE_LOCK_RETRY_BACKOFFS):
                    raise
                time.sleep(_SQLITE_LOCK_RETRY_BACKOFFS[attempt])
        return payload

    # ------------------------------------------------------------------
    # SSE Events + Audit Trail
    # ------------------------------------------------------------------

    def emit_event(
        self,
        user_id: str,
        pulse_id: str,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
        *,
        created_at: datetime | None = None,
    ) -> PulseEventRecord:
        """Persist a Pulse event in ``pulse_events`` and wake the user's SSE activity signal bus."""
        uid = self._validate_user_id(user_id)
        clean_type = str(event_type or "").strip()
        if clean_type not in VALID_PULSE_EVENT_TYPES:
            raise PulseValidationError(f"Invalid pulse event_type: {event_type!r}")
        now = _utcnow(created_at)
        now_db = _db_dt(self._engine, now)
        payload_dict = dict(payload or {})

        with self._engine.begin() as conn:
            result = conn.execute(
                insert(pulse_events).values(
                    user_id=uid,
                    pulse_id=pulse_id,
                    event_type=clean_type,
                    payload_json=_dumps_json(payload_dict),
                    created_at=now_db,
                )
            )
            inserted_id = int(result.inserted_primary_key[0])

        _notify_user_activity(uid)
        return PulseEventRecord(
            id=inserted_id,
            user_id=uid,
            pulse_id=pulse_id,
            event_type=clean_type,
            payload=payload_dict,
            created_at=now,
        )

    def list_audit_events(
        self,
        user_id: str,
        pulse_id: str,
        *,
        limit: int = 20,
        event_types: Iterable[str] | None = None,
    ) -> list[PulseEventRecord]:
        uid = self._validate_user_id(user_id)
        page_size = max(1, min(200, int(limit)))
        with self._engine.connect() as conn:
            self._require_pulse_row(conn, uid, pulse_id)
            stmt = select(pulse_events).where(
                pulse_events.c.user_id == uid,
                pulse_events.c.pulse_id == pulse_id,
            )
            if event_types is not None:
                types_list = [str(t) for t in event_types if str(t)]
                if types_list:
                    stmt = stmt.where(pulse_events.c.event_type.in_(types_list))
            rows = (
                conn.execute(stmt.order_by(pulse_events.c.id.desc()).limit(page_size))
                .mappings()
                .all()
            )
            return [self._row_to_event(r) for r in rows]

    def prune_old_events(
        self,
        *,
        older_than_days: int = 7,
        max_per_user: int = 1000,
        now: datetime | None = None,
    ) -> int:
        """Delete aged events and cap per-user event rows to keep ``pulse_events`` bounded."""
        cutoff = _db_dt(self._engine, _utcnow(now) - timedelta(days=max(0, int(older_than_days))))
        removed = 0
        with self._engine.begin() as conn:
            res = conn.execute(delete(pulse_events).where(pulse_events.c.created_at < cutoff))
            removed += int(res.rowcount or 0)

            cap = max(1, int(max_per_user))
            user_ids = conn.execute(select(pulse_events.c.user_id).distinct()).scalars().all()
            for uid in user_ids:
                keep_ids = conn.execute(
                    select(pulse_events.c.id)
                    .where(pulse_events.c.user_id == uid)
                    .order_by(pulse_events.c.id.desc())
                    .limit(cap)
                ).scalars().all()
                if len(keep_ids) < cap:
                    continue
                min_keep_id = min(int(eid) for eid in keep_ids)
                del_res = conn.execute(
                    delete(pulse_events).where(
                        pulse_events.c.user_id == uid,
                        pulse_events.c.id < min_keep_id,
                    )
                )
                removed += int(del_res.rowcount or 0)
        return removed


__all__ = [
    "DEFAULT_QUIET_HOURS",
    "PulseStore",
    "default_quiet_hours",
    "normalize_objective_category",
    "normalize_objective_horizon",
    "normalize_objective_priority",
]
