"""Typed domain models, constants, and exceptions for Orin Pulse."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

VALID_PULSE_STATUSES: tuple[str, ...] = ("active", "paused", "sleeping", "quota_limited")
VALID_MASCOT_FAMILIES: tuple[str, ...] = ("orb", "mascot")
VALID_OBJECTIVE_SOURCES: tuple[str, ...] = ("declared", "inferred", "goal_bridge")
VALID_OBJECTIVE_STATUSES: tuple[str, ...] = ("suggested", "active", "paused", "completed", "archived")
VALID_OBJECTIVE_PRIORITIES: tuple[str, ...] = ("critical", "high", "normal", "low")
VALID_OBJECTIVE_HORIZONS: tuple[str, ...] = ("short_term", "mid_term", "long_term", "ongoing")
VALID_INITIATIVE_KINDS: tuple[str, ...] = (
    "discovery",
    "proposal",
    "investigation",
    "code_preparation",
    "blocked_followup",
    "objective_suggestion",
    "daily_digest",
)
VALID_INITIATIVE_STATES: tuple[str, ...] = (
    "evaluating",
    "running",
    "awaiting_approval",
    "ready",
    "approved",
    "rejected",
    "snoozed",
    "cancelled",
    "failed",
)
VALID_INITIATIVE_URGENCIES: tuple[str, ...] = ("immediate", "normal", "digest")
VALID_FEEDBACK_SIGNALS: tuple[str, ...] = (
    "approve",
    "helpful",
    "not_relevant",
    "too_frequent",
    "snooze",
    "reject",
    "cancel",
    "conversational",
)
VALID_PULSE_EVENT_TYPES: tuple[str, ...] = (
    "pulse.status.changed",
    "pulse.initiative.created",
    "pulse.initiative.updated",
    "pulse.initiative.resolved",
    "pulse.objective.suggested",
    "pulse.objective.updated",
    "pulse.cycle.skipped",
    "pulse.digest.ready",
    "notification.dismiss",
)


class PulseError(RuntimeError):
    """Base exception for the Pulse domain."""


class PulseNotFoundError(PulseError):
    """Raised when a Pulse resource does not exist or belongs to another profile."""


class PulsePrimaryDeleteError(PulseError):
    """Raised when attempting to delete a user's primary Pulse instance."""


class PulseConflictError(PulseError):
    """Raised on uniqueness or state transition conflicts."""


class PulseTaintBlockedError(PulseError):
    """Raised when an untrusted/tainted Pulse action requires explicit human approval."""


class PulseValidationError(PulseError):
    """Raised on invalid Pulse parameters, slugs, traits, or budgets."""


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


@dataclass(frozen=True, slots=True)
class PulseInstance:
    pulse_id: str
    user_id: str
    slug: str
    is_primary: bool
    display_name: str
    user_nickname: str | None = None
    response_language: str | None = None
    template_id: str | None = None
    role_summary: str | None = None
    status: str = "active"
    autonomy_level: int = 2
    mascot_family: str = "orb"
    mascot_preset: str = "aura"
    mascot_config: dict[str, Any] = field(default_factory=dict)
    traits: dict[str, float] = field(default_factory=dict)
    bond_stage: str = "buddy"
    affinity_score: float = 25.0
    current_mood: str = "calm"
    style_notes: tuple[str, ...] = ()
    compiled_rubric: str = ""
    interaction_count: int = 0
    soul_sha256: str | None = None
    scoped_project_ids: tuple[str, ...] = ()
    reflection_provider: str | None = None
    reflection_model_id: str | None = None
    daily_token_budget: int = 250_000
    tokens_used_today: int = 0
    tokens_usage_date: str | None = None
    check_interval_minutes: int = 15
    deep_reflect_hours: int = 6
    quiet_hours: dict[str, Any] | None = None
    primary_conversation_id: str | None = None
    cycle_lease_owner: str | None = None
    cycle_lease_until: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    last_observed_at: datetime | None = None
    last_reflected_at: datetime | None = None
    last_deep_reflected_at: datetime | None = None
    pending_initiatives_count: int = 0
    active_objectives_count: int = 0
    suggested_objectives_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "pulse_id": self.pulse_id,
            "user_id": self.user_id,
            "slug": self.slug,
            "is_primary": self.is_primary,
            "display_name": self.display_name,
            "user_nickname": self.user_nickname,
            "response_language": self.response_language,
            "template_id": self.template_id,
            "role_summary": self.role_summary,
            "status": self.status,
            "autonomy_level": self.autonomy_level,
            "mascot_family": self.mascot_family,
            "mascot_preset": self.mascot_preset,
            "mascot_config": dict(self.mascot_config),
            "traits": dict(self.traits),
            "bond_stage": self.bond_stage,
            "affinity_score": round(float(self.affinity_score), 2),
            "current_mood": self.current_mood,
            "style_notes": list(self.style_notes),
            "compiled_rubric": self.compiled_rubric,
            "interaction_count": self.interaction_count,
            "soul_sha256": self.soul_sha256,
            "scoped_project_ids": list(self.scoped_project_ids),
            "reflection_provider": self.reflection_provider,
            "reflection_model_id": self.reflection_model_id,
            "daily_token_budget": self.daily_token_budget,
            "tokens_used_today": self.tokens_used_today,
            "tokens_usage_date": self.tokens_usage_date,
            "check_interval_minutes": self.check_interval_minutes,
            "deep_reflect_hours": self.deep_reflect_hours,
            "quiet_hours": dict(self.quiet_hours) if self.quiet_hours is not None else None,
            "primary_conversation_id": self.primary_conversation_id,
            "cycle_lease_owner": self.cycle_lease_owner,
            "cycle_lease_until": _iso(self.cycle_lease_until),
            "created_at": _iso(self.created_at),
            "updated_at": _iso(self.updated_at),
            "last_observed_at": _iso(self.last_observed_at),
            "last_reflected_at": _iso(self.last_reflected_at),
            "last_deep_reflected_at": _iso(self.last_deep_reflected_at),
            "pending_initiatives_count": self.pending_initiatives_count,
            "active_objectives_count": self.active_objectives_count,
            "suggested_objectives_count": self.suggested_objectives_count,
        }


@dataclass(frozen=True, slots=True)
class PulseObjective:
    objective_id: str
    user_id: str
    pulse_id: str
    title: str
    description: str = ""
    project_id: str | None = None
    source_kind: str = "declared"
    source_conversation_id: str | None = None
    tainted: bool = False
    status: str = "active"
    priority: str = "normal"
    horizon: str = "mid_term"
    autonomy_override: int | None = None
    freshness_score: float = 1.0
    last_signal_at: datetime | None = None
    target_date: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "objective_id": self.objective_id,
            "user_id": self.user_id,
            "pulse_id": self.pulse_id,
            "project_id": self.project_id,
            "title": self.title,
            "description": self.description,
            "source_kind": self.source_kind,
            "source_conversation_id": self.source_conversation_id,
            "tainted": self.tainted,
            "status": self.status,
            "priority": self.priority,
            "horizon": self.horizon,
            "autonomy_override": self.autonomy_override,
            "freshness_score": round(float(self.freshness_score), 4),
            "last_signal_at": _iso(self.last_signal_at),
            "target_date": _iso(self.target_date),
            "created_at": _iso(self.created_at),
            "updated_at": _iso(self.updated_at),
        }


@dataclass(frozen=True, slots=True)
class PulseInitiative:
    initiative_id: str
    user_id: str
    pulse_id: str
    kind: str
    title: str
    dedupe_key: str
    objective_id: str | None = None
    project_id: str | None = None
    state: str = "evaluating"
    urgency: str = "normal"
    summary_markdown: str = ""
    why_now: str = ""
    scores: dict[str, float] = field(default_factory=dict)
    composite_score: float = 0.0
    orchestrated_conversation_id: str | None = None
    worktree_branch: str | None = None
    agents_involved: tuple[str, ...] = ()
    topic_tags: tuple[str, ...] = ()
    tokens_spent: int = 0
    tainted: bool = False
    actions_schema: tuple[dict[str, Any], ...] = ()
    resolved_via: str | None = None
    resolved_at: datetime | None = None
    snoozed_until: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "initiative_id": self.initiative_id,
            "user_id": self.user_id,
            "pulse_id": self.pulse_id,
            "objective_id": self.objective_id,
            "project_id": self.project_id,
            "kind": self.kind,
            "state": self.state,
            "urgency": self.urgency,
            "title": self.title,
            "summary_markdown": self.summary_markdown,
            "why_now": self.why_now,
            "dedupe_key": self.dedupe_key,
            "scores": dict(self.scores),
            "composite_score": round(float(self.composite_score), 4),
            "orchestrated_conversation_id": self.orchestrated_conversation_id,
            "worktree_branch": self.worktree_branch,
            "agents_involved": list(self.agents_involved),
            "topic_tags": list(self.topic_tags),
            "tokens_spent": self.tokens_spent,
            "tainted": self.tainted,
            "actions_schema": [dict(a) for a in self.actions_schema],
            "resolved_via": self.resolved_via,
            "resolved_at": _iso(self.resolved_at),
            "snoozed_until": _iso(self.snoozed_until),
            "created_at": _iso(self.created_at),
            "updated_at": _iso(self.updated_at),
        }


@dataclass(frozen=True, slots=True)
class ObservationDelta:
    collector_name: str
    kind: str
    summary: str
    source_ref: str = ""
    tainted: bool = False
    project_id: str | None = None
    topic_tags: tuple[str, ...] = ()
    occurred_at: datetime | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ObservationBatch:
    pulse_id: str
    user_id: str
    deltas: tuple[ObservationDelta, ...] = ()
    cursors: dict[str, dict[str, Any]] = field(default_factory=dict)
    tainted: bool = False
    observed_at: datetime | None = None

    @property
    def delta_count(self) -> int:
        return len(self.deltas)


@dataclass(frozen=True, slots=True)
class DecisionScores:
    relevance: float = 0.0
    urgency: float = 0.0
    impact: float = 0.0
    novelty: float = 0.0
    confidence: float = 0.0
    user_receptivity: float = 0.0
    cost_efficiency: float = 0.0
    composite: float = 0.0

    def to_dict(self) -> dict[str, float]:
        return {
            "relevance": round(float(self.relevance), 4),
            "urgency": round(float(self.urgency), 4),
            "impact": round(float(self.impact), 4),
            "novelty": round(float(self.novelty), 4),
            "confidence": round(float(self.confidence), 4),
            "user_receptivity": round(float(self.user_receptivity), 4),
            "cost_efficiency": round(float(self.cost_efficiency), 4),
            "composite": round(float(self.composite), 4),
        }


@dataclass(frozen=True, slots=True)
class ReflectionProposal:
    kind: str
    title: str
    summary_markdown: str = ""
    proactive_message: str = ""
    why_now: str = ""
    urgency: str = "normal"
    objective_id: str | None = None
    project_id: str | None = None
    topic_tags: tuple[str, ...] = ()
    tainted: bool = False
    dedupe_key: str = ""
    actions_schema: tuple[dict[str, Any], ...] = ()
    scores: DecisionScores | None = None


@dataclass(frozen=True, slots=True)
class ProactivePacingConfig:
    """Anti-spam and pacing limits for periodic Pulse proactive outreach."""

    cooldown_minutes: int = 60
    max_daily_proactive: int = 4
    max_per_cycle: int = 1
    similar_topic_hours: int = 12
    active_chat_grace_minutes: int = 5
    proactive_chat_enabled: bool = True

    @classmethod
    def from_pulse(cls, pulse: PulseInstance) -> ProactivePacingConfig:
        raw = pulse.quiet_hours if isinstance(pulse.quiet_hours, dict) else {}

        def _int_opt(key: str, default: int, *, low: int, high: int) -> int:
            val = raw.get(key)
            if val is None:
                return default
            try:
                return max(low, min(high, int(val)))
            except (TypeError, ValueError):
                return default

        raw_chat = raw.get("proactive_chat_enabled")
        chat_enabled = True if raw_chat is None else bool(raw_chat)
        return cls(
            cooldown_minutes=_int_opt("cooldown_minutes", 60, low=0, high=1440),
            max_daily_proactive=_int_opt("max_daily_proactive", 4, low=1, high=24),
            max_per_cycle=_int_opt("max_per_cycle", 1, low=1, high=5),
            similar_topic_hours=_int_opt("similar_topic_hours", 12, low=0, high=168),
            active_chat_grace_minutes=_int_opt("active_chat_grace_minutes", 5, low=0, high=120),
            proactive_chat_enabled=chat_enabled,
        )


@dataclass(frozen=True, slots=True)
class PulseContextSnapshot:
    """Compact, user-isolated snapshot of recent user context for Dots-style Pulse reflection."""

    recent_conversations: tuple[dict[str, Any], ...] = ()
    active_sessions: tuple[dict[str, Any], ...] = ()
    active_projects: tuple[dict[str, Any], ...] = ()
    stalled_or_failed_sessions: tuple[dict[str, Any], ...] = ()
    recent_memories: tuple[dict[str, Any], ...] = ()
    recent_initiatives: tuple[dict[str, Any], ...] = ()
    last_pulse_user_message_at: datetime | None = None

    @property
    def has_context(self) -> bool:
        return bool(
            self.recent_conversations
            or self.active_sessions
            or self.active_projects
            or self.stalled_or_failed_sessions
            or self.recent_memories
        )


@dataclass(frozen=True, slots=True)
class PulseCycleResult:
    pulse_id: str
    status: str
    delta_count: int = 0
    llm_called: bool = False
    initiatives_created: tuple[str, ...] = ()
    objectives_suggested: tuple[str, ...] = ()
    tokens_spent: int = 0
    skipped_reason: str | None = None
    tainted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "pulse_id": self.pulse_id,
            "status": self.status,
            "delta_count": self.delta_count,
            "llm_called": self.llm_called,
            "initiatives_created": list(self.initiatives_created),
            "objectives_suggested": list(self.objectives_suggested),
            "tokens_spent": self.tokens_spent,
            "skipped_reason": self.skipped_reason,
            "tainted": self.tainted,
        }


@dataclass(frozen=True, slots=True)
class PulseTemplate:
    template_id: str
    display_name_default: str
    role_summary: str
    mascot_family: str
    mascot_preset: str
    mascot_config: dict[str, Any]
    daily_token_budget: int
    autonomy_level: int
    traits: dict[str, float]
    default_collectors: tuple[str, ...]
    check_interval_minutes: int = 15
    deep_reflect_hours: int = 6

    def to_dict(self) -> dict[str, Any]:
        return {
            "template_id": self.template_id,
            "display_name_default": self.display_name_default,
            "role_summary": self.role_summary,
            "mascot_family": self.mascot_family,
            "mascot_preset": self.mascot_preset,
            "mascot_config": dict(self.mascot_config),
            "daily_token_budget": self.daily_token_budget,
            "autonomy_level": self.autonomy_level,
            "traits": dict(self.traits),
            "default_collectors": list(self.default_collectors),
            "check_interval_minutes": self.check_interval_minutes,
            "deep_reflect_hours": self.deep_reflect_hours,
        }


@dataclass(frozen=True, slots=True)
class PulseFeedbackSignal:
    signal_id: str
    user_id: str
    pulse_id: str
    signal_kind: str
    initiative_id: str | None = None
    topic_tags: tuple[str, ...] = ()
    note: str | None = None
    created_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "signal_id": self.signal_id,
            "user_id": self.user_id,
            "pulse_id": self.pulse_id,
            "initiative_id": self.initiative_id,
            "signal_kind": self.signal_kind,
            "topic_tags": list(self.topic_tags),
            "note": self.note,
            "created_at": _iso(self.created_at),
        }


@dataclass(frozen=True, slots=True)
class PulsePreferenceWeight:
    pulse_id: str
    topic_tag: str
    user_id: str
    weight: float = 0.0
    sample_count: int = 0
    updated_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "pulse_id": self.pulse_id,
            "topic_tag": self.topic_tag,
            "user_id": self.user_id,
            "weight": round(float(self.weight), 4),
            "sample_count": self.sample_count,
            "updated_at": _iso(self.updated_at),
        }


@dataclass(frozen=True, slots=True)
class PulseEventRecord:
    id: int
    user_id: str
    pulse_id: str
    event_type: str
    payload: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "pulse_id": self.pulse_id,
            "event_type": self.event_type,
            "payload": dict(self.payload),
            "created_at": _iso(self.created_at),
        }


__all__ = [
    "DecisionScores",
    "ObservationBatch",
    "ObservationDelta",
    "ProactivePacingConfig",
    "PulseConflictError",
    "PulseContextSnapshot",
    "PulseCycleResult",
    "PulseError",
    "PulseEventRecord",
    "PulseFeedbackSignal",
    "PulseInitiative",
    "PulseInstance",
    "PulseNotFoundError",
    "PulseObjective",
    "PulsePreferenceWeight",
    "PulsePrimaryDeleteError",
    "PulseTaintBlockedError",
    "PulseTemplate",
    "PulseValidationError",
    "ReflectionProposal",
    "VALID_FEEDBACK_SIGNALS",
    "VALID_INITIATIVE_KINDS",
    "VALID_INITIATIVE_STATES",
    "VALID_INITIATIVE_URGENCIES",
    "VALID_MASCOT_FAMILIES",
    "VALID_OBJECTIVE_HORIZONS",
    "VALID_OBJECTIVE_PRIORITIES",
    "VALID_OBJECTIVE_SOURCES",
    "VALID_OBJECTIVE_STATUSES",
    "VALID_PULSE_EVENT_TYPES",
    "VALID_PULSE_STATUSES",
]
