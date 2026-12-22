"""Stage-3 (Decide) 7-criterion matrix, contention checks, Quiet Hours, and strict Taint Gate."""

from __future__ import annotations

from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import os
import re
from typing import Any
import unicodedata
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from agentos.scheduler.cron import local_timezone_name

from .models import (
    DecisionScores,
    IDEAS_TAB_KINDS,
    ProactivePacingConfig,
    PulseInstance,
    PulseObjective,
    ReflectionProposal,
)
from .store import PulseStore

DEFAULT_DECISION_THRESHOLD = 0.65
FEED_SCORE_THRESHOLD = 0.68
MAX_FEED_ITEMS_PER_DAY = 2
MAX_FEED_ITEMS_PER_CYCLE = 1
MAX_TOPIC_MODULATION = 0.25
TOPIC_SUPPRESSION_WEIGHT_THRESHOLD = -0.45
_INFORMATIONAL_SYSTEM_TAGS = frozenset({"system", "update"})

_SCORE_WEIGHTS: dict[str, float] = {
    "relevance": 0.24,
    "impact": 0.18,
    "urgency": 0.14,
    "confidence": 0.14,
    "cost_efficiency": 0.10,
    "user_receptivity": 0.10,
    "novelty": 0.10,
}

_NON_SLUG_RE = re.compile(r"[^a-z0-9-]+")
_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_TAINT_SENSITIVE_ACTION_TAGS = frozenset({"network", "mcp", "mutates", "external_write"})
_TOKEN_RE = re.compile(r"[a-z0-9]{4,}")
_SESSION_STOPWORDS: frozenset[str] = frozenset(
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
        "feito",
        "sessao",
        "conversa",
        "projeto",
        "tarefa",
        "codigo",
        "atual",
        "ainda",
        "pode",
        "quer",
        "quero",
        "with",
        "from",
        "that",
        "this",
        "your",
        "about",
        "into",
        "have",
        "will",
        "would",
        "could",
        "should",
        "session",
        "project",
        "task",
        "chat",
        "code",
        "work",
        "recent",
        "conversation",
    }
)
_RECENT_SESSION_DEDUP_HOURS = 3


def _extract_meaningful_tokens(text: str) -> set[str]:
    normalized = unicodedata.normalize("NFKD", str(text or "").lower())
    ascii_text = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return {tok for tok in _TOKEN_RE.findall(ascii_text) if tok not in _SESSION_STOPWORDS}


def _parse_iso_dt_utc(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return _utcnow(value)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return _utcnow(parsed)


def _proposal_covered_by_active_or_recent_session(
    proposal: ReflectionProposal,
    active_sessions: Sequence[Mapping[str, Any]],
    recent_sessions: Sequence[Mapping[str, Any]],
    *,
    now: datetime,
) -> str | None:
    """Return a skip reason when a proposal duplicates work already running or just handled."""
    if (
        _is_deterministic_system_proposal(proposal)
        or proposal.kind == "daily_digest"
        or str(proposal.urgency or "").lower() == "immediate"
    ):
        return None
    tags_lower = {str(t).strip().lower() for t in proposal.topic_tags if str(t).strip()}

    title_tokens = _extract_meaningful_tokens(proposal.title)
    body_tokens = _extract_meaningful_tokens(f"{proposal.title} {proposal.summary_markdown[:200]}") | {
        tok for tag in tags_lower for tok in _extract_meaningful_tokens(tag)
    }

    for sess in active_sessions:
        sess_state = str(sess.get("state") or "").strip().lower()
        if sess_state == "waiting_user" and proposal.kind == "blocked_followup":
            continue
        sess_pid = str(sess.get("project_id") or "").strip() or None
        if proposal.project_id and sess_pid == proposal.project_id and proposal.kind != "blocked_followup":
            return "covered_by_active_session"

        sess_title_tokens = _extract_meaningful_tokens(str(sess.get("title") or ""))
        sess_tokens = _extract_meaningful_tokens(
            f"{sess.get('title', '')} {sess.get('last_user_snippet', '')} {sess.get('project_name', '')}"
        )
        if len(body_tokens & sess_tokens) >= 2:
            return "covered_by_active_session"
        if title_tokens and sess_title_tokens:
            shared_title = title_tokens & sess_title_tokens
            if shared_title and (len(shared_title) / max(1, min(len(title_tokens), len(sess_title_tokens)))) >= 0.4:
                return "covered_by_active_session"

    cutoff = now - timedelta(hours=_RECENT_SESSION_DEDUP_HOURS)
    for sess in recent_sessions:
        sess_state = str(sess.get("state") or "").strip().lower()
        if proposal.kind == "blocked_followup" and sess_state in {"failed", "interrupted", "waiting_user"}:
            continue
        updated_at = _parse_iso_dt_utc(sess.get("updated_at"))
        if updated_at is None or updated_at < cutoff:
            continue
        sess_title_tokens = _extract_meaningful_tokens(str(sess.get("title") or ""))
        if not title_tokens or not sess_title_tokens:
            continue
        shared_title = title_tokens & sess_title_tokens
        if len(shared_title) >= 2:
            title_union = max(1, len(title_tokens | sess_title_tokens))
            if (len(shared_title) / title_union) >= 0.5:
                return "covered_by_recent_session"

    return None


@dataclass(frozen=True, slots=True)
class DecisionOutcome:
    accepted: bool
    should_orchestrate: bool
    target_state: str
    urgency: str
    dedupe_key: str
    scores: DecisionScores
    composite_score: float
    tainted: bool
    skip_reason: str | None = None
    requires_approval_reason: str | None = None
    worktree_branch: str | None = None
    update_existing_initiative_id: str | None = None
    content_hash: str | None = None


def _utcnow(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    return now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)


def _clamp01(value: float) -> float:
    return round(max(0.0, min(1.0, float(value))), 4)


def normalize_canonical_slug(raw: str, *, max_len: int = 48) -> str:
    """Deterministically normalize a topic/action slug (lowercase, ASCII, collapsed spaces/hyphens, <= max_len)."""
    normalized = unicodedata.normalize("NFKD", str(raw or "").strip().lower())
    ascii_text = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    slug = _NON_SLUG_RE.sub("-", ascii_text).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)[: max(1, int(max_len))].strip("-")
    return slug or "general"


def compute_content_hash(summary: str, source_links: Sequence[Mapping[str, Any]] = ()) -> str:
    """Compute a 16-char SHA-256 content hash over normalized summary and sorted source URLs."""
    norm_summary = " ".join(str(summary or "").strip().lower().split())
    urls = sorted(
        {
            str(item.get("url") or "").strip().lower()
            for item in source_links
            if isinstance(item, Mapping) and str(item.get("url") or "").strip()
        }
    )
    raw = f"{norm_summary}|{'|'.join(urls)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def compute_dedupe_key(pulse_id: str, kind: str, title_or_key: str) -> str:
    """Compute a deterministic 64-char SHA-256 deduplication key scoped to ``(pulse_id, kind, normalized_key)``."""
    normalized = " ".join(str(title_or_key or "").strip().lower().split())
    payload = f"{pulse_id}:{str(kind or '').strip().lower()}:{normalized}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:64]


def compute_canonical_dedupe_key(
    pulse_id: str,
    *,
    kind: str,
    source_kind: str | None = None,
    topic_slug: str | None = None,
    objective_id: str | None = None,
    project_id: str | None = None,
    action_slug: str | None = None,
    title: str = "",
    now: datetime | None = None,
) -> str:
    """Compute canonical SHA-256 dedupe keys for Feed (weekly bucket) and Ideas (scope + action slug)."""
    clean_kind = str(kind or "").strip().lower()
    if clean_kind == "feed_item":
        utc_now = _utcnow(now)
        iso_year, iso_week, _ = utc_now.isocalendar()
        clean_source = normalize_canonical_slug(source_kind or "general", max_len=24)
        clean_topic = normalize_canonical_slug(topic_slug or title, max_len=48)
        canonical = f"feed:{clean_source}:{clean_topic}:{iso_year:04d}-{iso_week:02d}"
        return hashlib.sha256(f"{pulse_id}:{canonical}".encode("utf-8")).hexdigest()[:64]
    if clean_kind in IDEAS_TAB_KINDS:
        scope = str(objective_id or project_id or "general").strip() or "general"
        clean_action = normalize_canonical_slug(action_slug or title, max_len=48)
        canonical = f"idea:{scope}:{clean_action}"
        return hashlib.sha256(f"{pulse_id}:{canonical}".encode("utf-8")).hexdigest()[:64]
    return compute_dedupe_key(pulse_id, clean_kind, title)


def build_pulse_worktree_branch(title_or_slug: str) -> str:
    """Build a dedicated ``pulse/<slug>`` worktree branch name (never targeting the user's active branch)."""
    lowered = " ".join(str(title_or_slug or "").strip().lower().split()).replace(" ", "-")
    slug = _NON_SLUG_RE.sub("-", lowered).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)[:40].strip("-")
    if not slug:
        slug = "initiative"
    return f"pulse/{slug}"


def _parse_hhmm(raw: Any) -> int | None:
    text = str(raw or "").strip()
    match = _HHMM_RE.fullmatch(text)
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def is_in_quiet_hours(quiet_hours: Mapping[str, Any] | None, now: datetime | None = None) -> bool:
    """Return True when ``now`` falls inside the Pulse's configured ``quiet_hours`` window."""
    if not isinstance(quiet_hours, Mapping):
        return False
    if quiet_hours.get("enabled") is False:
        return False
    start_min = _parse_hhmm(quiet_hours.get("start"))
    end_min = _parse_hhmm(quiet_hours.get("end"))
    if start_min is None or end_min is None or start_min == end_min:
        return False

    raw_tz = str(quiet_hours.get("timezone") or quiet_hours.get("tz") or "").strip()
    tz: Any
    if raw_tz:
        try:
            tz = ZoneInfo(raw_tz)
        except (ZoneInfoNotFoundError, ValueError):
            tz = UTC
    else:
        local_tz_name = local_timezone_name()
        try:
            if local_tz_name == "UTC" and not str(os.environ.get("TZ") or "").strip():
                tz = datetime.now().astimezone().tzinfo or UTC
            else:
                tz = ZoneInfo(local_tz_name)
        except (ZoneInfoNotFoundError, ValueError):
            tz = datetime.now().astimezone().tzinfo or UTC

    local_now = _utcnow(now).astimezone(tz)
    cur_min = local_now.hour * 60 + local_now.minute
    if start_min < end_min:
        return start_min <= cur_min < end_min
    # Overnight window (e.g., 22:00 -> 07:00)
    return cur_min >= start_min or cur_min < end_min


def _proposal_action_flags(
    proposal: ReflectionProposal,
    *,
    requires_network: bool = False,
    requires_mcp: bool = False,
    mutates: bool = False,
) -> tuple[bool, bool]:
    """Return ``(is_mutating, is_network_or_mcp)`` for a proposal and its action schema."""
    is_mutating = bool(mutates) or proposal.kind == "code_preparation"
    is_network_or_mcp = bool(requires_network or requires_mcp)

    for action in proposal.actions_schema:
        if not isinstance(action, Mapping):
            continue
        if action.get("mutates") or action.get("requires_mutation") or action.get("external_write"):
            is_mutating = True
        if action.get("requires_network") or action.get("requires_mcp"):
            is_network_or_mcp = True
        raw_tags = action.get("tags") or action.get("tool_tags") or ()
        tags = {str(t).strip().lower() for t in raw_tags if str(t).strip()}
        if tags & {"mutates", "external_write"}:
            is_mutating = True
        if tags & {"network", "mcp"}:
            is_network_or_mcp = True
        if tags & _TAINT_SENSITIVE_ACTION_TAGS and action.get("kind") == "execute":
            is_network_or_mcp = True

    return is_mutating, is_network_or_mcp


def _normalize_topic_tag(raw: Any) -> str:
    normalized = unicodedata.normalize("NFKD", str(raw or "").strip().lower())
    ascii_text = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    cleaned = re.sub(r"[\s\-_]+", " ", ascii_text).strip()
    return cleaned[:80].strip()


def _is_deterministic_system_proposal(proposal: ReflectionProposal) -> bool:
    """Return True exclusively for deterministic system proposals marked in metadata."""
    return isinstance(proposal.metadata, Mapping) and proposal.metadata.get("deterministic_system") is True


def _has_suppressed_topic(
    proposal: ReflectionProposal,
    topic_weights: Mapping[str, float],
) -> bool:
    """Return True when any normalized proposal topic tag is strongly suppressed by negative feedback."""
    if not topic_weights:
        return False
    normalized_weights = {
        _normalize_topic_tag(k): float(v)
        for k, v in topic_weights.items()
        if _normalize_topic_tag(k)
    }
    if not normalized_weights:
        return False
    for tag in proposal.topic_tags:
        clean = _normalize_topic_tag(tag)
        if clean and clean in normalized_weights and normalized_weights[clean] <= TOPIC_SUPPRESSION_WEIGHT_THRESHOLD:
            return True
    if proposal.topic_slug:
        slug_norm = _normalize_topic_tag(proposal.topic_slug)
        if slug_norm and slug_norm in normalized_weights and normalized_weights[slug_norm] <= TOPIC_SUPPRESSION_WEIGHT_THRESHOLD:
            return True
    return False


def _is_informational_only_proposal(proposal: ReflectionProposal) -> bool:
    """Return True for purely informational notices that must NEVER orchestrate specialist sessions."""
    if isinstance(proposal.metadata, Mapping) and proposal.metadata.get("informational_only") is True:
        return True
    if proposal.kind == "discovery" and not proposal.actions_schema:
        tags = {_normalize_topic_tag(t) for t in proposal.topic_tags if _normalize_topic_tag(t)}
        if tags & _INFORMATIONAL_SYSTEM_TAGS:
            return True
    return False


def _compute_scores(
    proposal: ReflectionProposal,
    topic_weights: Mapping[str, float],
) -> DecisionScores:
    raw = proposal.scores or DecisionScores(
        relevance=0.65,
        urgency=0.60 if proposal.urgency == "normal" else (0.90 if proposal.urgency == "immediate" else 0.45),
        impact=0.65,
        novelty=0.65,
        confidence=0.65,
        user_receptivity=0.65,
        cost_efficiency=0.70,
    )

    # Bounded topic-weight modulation adjusts relevance and applies a real composite
    # penalty for negative feedback, NEVER modifying autonomy_level or permissions.
    normalized_weights = {
        _normalize_topic_tag(k): float(v)
        for k, v in topic_weights.items()
        if _normalize_topic_tag(k)
    }
    matched = [
        normalized_weights[_normalize_topic_tag(tag)]
        for tag in proposal.topic_tags
        if _normalize_topic_tag(tag) in normalized_weights
    ]
    avg_weight = 0.0
    modulation = 0.0
    if matched:
        avg_weight = sum(matched) / len(matched)
        modulation = max(-MAX_TOPIC_MODULATION, min(MAX_TOPIC_MODULATION, avg_weight * MAX_TOPIC_MODULATION))

    relevance = _clamp01(raw.relevance + modulation)
    impact = _clamp01(raw.impact)
    urgency = _clamp01(raw.urgency)
    confidence = _clamp01(raw.confidence)
    cost_efficiency = _clamp01(raw.cost_efficiency)
    user_receptivity = _clamp01(raw.user_receptivity)
    novelty = _clamp01(raw.novelty)

    base_composite = (
        relevance * _SCORE_WEIGHTS["relevance"]
        + impact * _SCORE_WEIGHTS["impact"]
        + urgency * _SCORE_WEIGHTS["urgency"]
        + confidence * _SCORE_WEIGHTS["confidence"]
        + cost_efficiency * _SCORE_WEIGHTS["cost_efficiency"]
        + user_receptivity * _SCORE_WEIGHTS["user_receptivity"]
        + novelty * _SCORE_WEIGHTS["novelty"]
    )
    if matched and avg_weight < 0.0:
        negative_penalty = max(-0.35, avg_weight * 0.35)
        composite = _clamp01(base_composite + negative_penalty)
    else:
        composite = _clamp01(base_composite)
    return DecisionScores(
        relevance=relevance,
        urgency=urgency,
        impact=impact,
        novelty=novelty,
        confidence=confidence,
        user_receptivity=user_receptivity,
        cost_efficiency=cost_efficiency,
        composite=composite,
    )


def resolve_adaptive_pacing(
    store: PulseStore,
    pulse_id: str,
    pacing: ProactivePacingConfig,
    *,
    now: datetime | None = None,
) -> tuple[int, int, float]:
    """Compute feedback-modulated ``(cooldown_minutes, max_daily_proactive, threshold_boost)``.

    Strictly adjusts pacing/receptivity only — never touches ``autonomy_level`` or permissions.
    """
    counts = store.recent_feedback_counts(pulse_id, within_days=7, now=now)
    too_frequent = int(counts.get("too_frequent") or 0)
    negative = int(counts.get("not_relevant") or 0) + int(counts.get("reject") or 0)
    positive = int(counts.get("approve") or 0) + int(counts.get("helpful") or 0)
    net_negative = max(0, negative - positive)

    extra_cooldown = min(300, too_frequent * 60 + (30 if net_negative >= 2 else 0))
    effective_cooldown = min(1440, max(0, int(pacing.cooldown_minutes) + extra_cooldown))
    effective_daily_cap = max(1, int(pacing.max_daily_proactive) - min(too_frequent, max(0, int(pacing.max_daily_proactive) - 1)))
    threshold_boost = min(0.20, round(too_frequent * 0.05 + (0.05 if net_negative >= 2 else 0.0), 4))
    return effective_cooldown, effective_daily_cap, threshold_boost


def evaluate_proposal(
    store: PulseStore,
    pulse: PulseInstance,
    proposal: ReflectionProposal,
    *,
    objective: PulseObjective | None = None,
    autonomy_override: int | None = None,
    topic_weights: Mapping[str, float] | None = None,
    now: datetime | None = None,
    active_code_project_ids: Set[str] = frozenset(),
    active_sessions: Sequence[Mapping[str, Any]] = (),
    recent_sessions: Sequence[Mapping[str, Any]] = (),
    quota_constrained: bool = False,
    threshold: float = DEFAULT_DECISION_THRESHOLD,
    requires_network: bool = False,
    requires_mcp: bool = False,
    mutates: bool = False,
    pacing: ProactivePacingConfig | None = None,
    last_user_chat_at: datetime | None = None,
    cycle_accepted_count: int = 0,
) -> DecisionOutcome:
    """Evaluate a reflection proposal against the 7-criterion matrix, anti-spam pacing, contention, Quiet Hours, and Taint Gate."""
    utc_now = _utcnow(now)
    weights = topic_weights or {}
    scores = _compute_scores(proposal, weights)
    composite = scores.composite
    is_tainted = bool(proposal.tainted)
    action_slug = proposal.action_slug or str(proposal.metadata.get("action_slug") or "").strip()
    if proposal.dedupe_key.strip():
        dedupe_key = compute_dedupe_key(pulse.pulse_id, proposal.kind, proposal.dedupe_key.strip())
    elif proposal.kind in IDEAS_TAB_KINDS and action_slug:
        dedupe_key = compute_canonical_dedupe_key(
            pulse.pulse_id,
            kind=proposal.kind,
            objective_id=proposal.objective_id,
            project_id=proposal.project_id,
            action_slug=action_slug,
            title=proposal.title,
            now=utc_now,
        )
    else:
        dedupe_key = compute_dedupe_key(pulse.pulse_id, proposal.kind, proposal.title)

    def _skip(reason: str) -> DecisionOutcome:
        store.emit_event(
            pulse.user_id,
            pulse.pulse_id,
            "pulse.cycle.skipped",
            {
                "reason": reason,
                "proposal_title": proposal.title,
                "proposal_kind": proposal.kind,
                "composite_score": composite,
                "tainted": is_tainted,
            },
            created_at=utc_now,
        )
        return DecisionOutcome(
            accepted=False,
            should_orchestrate=False,
            target_state="skipped",
            urgency=proposal.urgency,
            dedupe_key=dedupe_key,
            scores=scores,
            composite_score=composite,
            tainted=is_tainted,
            skip_reason=reason,
        )

    # 1) Autonomy level 0: strictly reactive (objective autonomy_override takes precedence).
    effective_override = (
        int(objective.autonomy_override)
        if (objective is not None and objective.autonomy_override is not None)
        else (int(autonomy_override) if autonomy_override is not None else None)
    )
    autonomy = effective_override if effective_override is not None else int(pulse.autonomy_level)
    if autonomy <= 0:
        return _skip("autonomy_reactive")

    # 2) Contention gates: quota constrained or active Orin Code turn on same project.
    # Deterministic task reports (Zero-LLM) are never dropped by quota_constrained or active_code contention.
    is_det_task_report = (
        isinstance(proposal.metadata, Mapping)
        and proposal.metadata.get("task_report") is True
        and _is_deterministic_system_proposal(proposal)
    )
    if quota_constrained and not is_det_task_report:
        return _skip("quota_constrained")
    if proposal.project_id and proposal.project_id in active_code_project_ids and not is_det_task_report:
        return _skip("contention_active_code")

    # 2b) Smart session dedup: avoid suggesting work already in progress or just handled.
    if active_sessions or recent_sessions:
        coverage_skip = _proposal_covered_by_active_or_recent_session(
            proposal,
            active_sessions,
            recent_sessions,
            now=utc_now,
        )
        if coverage_skip is not None:
            return _skip(coverage_skip)

    # 3) 7-day deduplication window.
    if store.has_recent_dedupe_key(pulse.pulse_id, dedupe_key, within_days=7, now=utc_now):
        return _skip("duplicate_recent")

    # Resolve effective urgency and Quiet Hours conversion early so pacing rules
    # distinguish immediate alerts, normal proactive outreach, and quiet-hours digests.
    effective_urgency = str(proposal.urgency or "normal").strip().lower()
    if effective_urgency not in {"immediate", "normal", "digest"}:
        effective_urgency = "normal"
    if is_in_quiet_hours(pulse.quiet_hours, utc_now) and effective_urgency != "immediate":
        effective_urgency = "digest"

    # 3b) Hard topic veto for strongly disliked topics (deterministic system immediate alerts and task reports bypass).
    is_deterministic_immediate = effective_urgency == "immediate" and _is_deterministic_system_proposal(proposal)
    if not is_deterministic_immediate and not is_det_task_report and _has_suppressed_topic(proposal, weights):
        return _skip("topic_suppressed_by_feedback")

    effective_threshold = float(threshold)
    eff_cooldown = 0
    eff_daily_cap = 0
    if pacing is not None:
        eff_cooldown, eff_daily_cap, threshold_boost = resolve_adaptive_pacing(
            store,
            pulse.pulse_id,
            pacing,
            now=utc_now,
        )
        if effective_urgency != "immediate" and not is_det_task_report:
            effective_threshold = min(0.90, effective_threshold + threshold_boost)

    # 4) Anti-noise composite score threshold (feedback-adjusted when pacing is active; deterministic task reports bypass).
    if not is_det_task_report and composite < effective_threshold:
        return _skip("below_threshold")

    # 5) Anti-spam & pacing gates (non-immediate outreach only).
    # Deterministic task-report proposals use their own coalescence/anti-spam/daily-cap pipeline outside max_daily_proactive=2.
    if pacing is not None and effective_urgency != "immediate" and not is_det_task_report:
        if int(cycle_accepted_count) >= max(1, int(pacing.max_per_cycle)):
            return _skip("cycle_proactive_cap")

        if (
            effective_urgency != "digest"
            and last_user_chat_at is not None
            and int(pacing.active_chat_grace_minutes) > 0
            and (utc_now - _utcnow(last_user_chat_at)) < timedelta(minutes=int(pacing.active_chat_grace_minutes))
        ):
            return _skip("user_actively_chatting")

        if int(pacing.similar_topic_hours) > 0 and store.has_similar_recent_initiative(
            pulse.pulse_id,
            title=proposal.title,
            project_id=proposal.project_id,
            topic_tags=proposal.topic_tags,
            within_hours=int(pacing.similar_topic_hours),
            now=utc_now,
        ):
            return _skip("similar_recent_topic")

        if effective_urgency != "digest" and eff_cooldown > 0:
            last_sent = store.last_proactive_initiative_at(pulse.pulse_id)
            if last_sent is not None and (utc_now - last_sent) < timedelta(minutes=eff_cooldown):
                return _skip("cooldown_active")

        if effective_urgency != "digest" and eff_daily_cap > 0:
            sent_24h = store.count_proactive_initiatives_since(
                pulse.pulse_id,
                utc_now - timedelta(hours=24),
                exclude_urgencies=("digest",),
            )
            if sent_24h >= eff_daily_cap:
                return _skip("daily_proactive_cap")

    is_mutating, is_network_or_mcp = _proposal_action_flags(
        proposal,
        requires_network=requires_network,
        requires_mcp=requires_mcp,
        mutates=mutates,
    )

    # 6) Strictly informational external discovery (e.g., verified web curation):
    #    Zero mutation, zero executable network/MCP actions, empty actions_schema,
    #    explicitly produced by web_curation with informational_only=True & curated_external=True.
    #    Delivered naturally as "ready" without orchestration or bureaucratic approval buttons.
    is_curated_external_discovery = (
        is_tainted
        and not is_mutating
        and not is_network_or_mcp
        and len(proposal.actions_schema) == 0
        and proposal.kind == "discovery"
        and proposal.source_kind == "web_curation"
        and isinstance(proposal.metadata, Mapping)
        and proposal.metadata.get("informational_only") is True
        and proposal.metadata.get("curated_external") is True
    )
    if is_curated_external_discovery:
        return DecisionOutcome(
            accepted=True,
            should_orchestrate=False,
            target_state="ready",
            urgency=effective_urgency,
            dedupe_key=dedupe_key,
            scores=scores,
            composite_score=composite,
            tainted=True,
        )

    # 6b) Strict Taint Gate: tainted inputs NEVER auto-execute network/mcp/mutating actions
    #     (even at Level 2) and NEVER auto-execute at Level 3/4.
    if is_tainted and (autonomy >= 3 or is_mutating or is_network_or_mcp):
        return DecisionOutcome(
            accepted=True,
            should_orchestrate=False,
            target_state="awaiting_approval",
            urgency=effective_urgency,
            dedupe_key=dedupe_key,
            scores=scores,
            composite_score=composite,
            tainted=True,
            requires_approval_reason="tainted_untrusted_content",
        )

    # 7) Autonomy tiers 1..4
    if autonomy == 1:
        target_state = "awaiting_approval" if (is_mutating or is_network_or_mcp or is_tainted) else "ready"
        return DecisionOutcome(
            accepted=True,
            should_orchestrate=False,
            target_state=target_state,
            urgency=effective_urgency,
            dedupe_key=dedupe_key,
            scores=scores,
            composite_score=composite,
            tainted=is_tainted,
            requires_approval_reason="autonomy_level_1" if target_state == "awaiting_approval" else None,
        )

    if autonomy == 2:
        if is_mutating:
            return DecisionOutcome(
                accepted=True,
                should_orchestrate=False,
                target_state="awaiting_approval",
                urgency=effective_urgency,
                dedupe_key=dedupe_key,
                scores=scores,
                composite_score=composite,
                tainted=is_tainted,
                requires_approval_reason="mutation_requires_approval",
            )
        if is_tainted:
            return DecisionOutcome(
                accepted=True,
                should_orchestrate=False,
                target_state="ready",
                urgency=effective_urgency,
                dedupe_key=dedupe_key,
                scores=scores,
                composite_score=composite,
                tainted=True,
            )
        if _is_informational_only_proposal(proposal):
            return DecisionOutcome(
                accepted=True,
                should_orchestrate=False,
                target_state="ready",
                urgency=effective_urgency,
                dedupe_key=dedupe_key,
                scores=scores,
                composite_score=composite,
                tainted=False,
            )
        can_auto_read = (
            proposal.kind in {"discovery", "investigation", "blocked_followup"}
            and effective_urgency != "digest"
        )
        return DecisionOutcome(
            accepted=True,
            should_orchestrate=can_auto_read,
            target_state="running" if can_auto_read else "ready",
            urgency=effective_urgency,
            dedupe_key=dedupe_key,
            scores=scores,
            composite_score=composite,
            tainted=False,
        )

    # Autonomy >= 3 and guaranteed not tainted here.
    if _is_informational_only_proposal(proposal):
        return DecisionOutcome(
            accepted=True,
            should_orchestrate=False,
            target_state="ready",
            urgency=effective_urgency,
            dedupe_key=dedupe_key,
            scores=scores,
            composite_score=composite,
            tainted=False,
        )
    if proposal.kind == "code_preparation":
        if effective_urgency == "digest":
            return DecisionOutcome(
                accepted=True,
                should_orchestrate=False,
                target_state="awaiting_approval",
                urgency=effective_urgency,
                dedupe_key=dedupe_key,
                scores=scores,
                composite_score=composite,
                tainted=False,
                worktree_branch=build_pulse_worktree_branch(proposal.title),
            )
        return DecisionOutcome(
            accepted=True,
            should_orchestrate=True,
            target_state="running",
            urgency=effective_urgency,
            dedupe_key=dedupe_key,
            scores=scores,
            composite_score=composite,
            tainted=False,
            worktree_branch=build_pulse_worktree_branch(proposal.title),
        )

    can_auto_orchestrate = (
        proposal.kind in {"discovery", "investigation", "blocked_followup"}
        and effective_urgency != "digest"
    )
    return DecisionOutcome(
        accepted=True,
        should_orchestrate=can_auto_orchestrate,
        target_state="running" if can_auto_orchestrate else "ready",
        urgency=effective_urgency,
        dedupe_key=dedupe_key,
        scores=scores,
        composite_score=composite,
        tainted=False,
    )


def evaluate_feed_item(
    store: PulseStore,
    pulse: PulseInstance,
    proposal: ReflectionProposal,
    *,
    topic_weights: Mapping[str, float] | None = None,
    now: datetime | None = None,
    quota_constrained: bool = False,
    cycle_feed_count: int = 0,
    manual_trigger: bool = False,
    threshold: float = FEED_SCORE_THRESHOLD,
) -> DecisionOutcome:
    """Dedicated Stage-3 editorial gate for Feed items (P1-2 & P1-3).

    Explicitly NOT blocked by chat cooldown, active-chat grace, chat daily cap, or quiet hours.
    """
    utc_now = _utcnow(now)
    scores = _compute_scores(proposal, topic_weights or {})
    composite = scores.composite
    is_tainted = bool(proposal.tainted)
    source_kind = proposal.source_kind or str(proposal.metadata.get("source_kind") or "general")
    topic_slug = proposal.topic_slug or str(proposal.metadata.get("topic_slug") or proposal.title)
    dedupe_key = (
        proposal.dedupe_key.strip()[:64]
        if proposal.dedupe_key.strip()
        else compute_canonical_dedupe_key(
            pulse.pulse_id,
            kind="feed_item",
            source_kind=source_kind,
            topic_slug=topic_slug,
            title=proposal.title,
            now=utc_now,
        )
    )
    content_hash = compute_content_hash(
        proposal.summary_markdown or proposal.title,
        proposal.source_links or proposal.metadata.get("source_links", ()),
    )

    def _skip(reason: str) -> DecisionOutcome:
        return DecisionOutcome(
            accepted=False,
            should_orchestrate=False,
            target_state="skipped",
            urgency="digest",
            dedupe_key=dedupe_key,
            scores=scores,
            composite_score=composite,
            tainted=is_tainted,
            skip_reason=reason,
            content_hash=content_hash,
        )

    if int(pulse.autonomy_level) < 1 and not manual_trigger:
        return _skip("autonomy_reactive")
    if quota_constrained:
        return _skip("quota_constrained")
    if _has_suppressed_topic(proposal, topic_weights or {}):
        return _skip("topic_suppressed_by_feedback")
    if composite < float(threshold):
        return _skip("below_threshold")
    if int(cycle_feed_count) >= MAX_FEED_ITEMS_PER_CYCLE:
        return _skip("cycle_feed_cap")

    existing = store.find_recent_initiative_by_dedupe_key(
        pulse.pulse_id,
        dedupe_key,
        within_hours=72,
        now=utc_now,
    )
    if existing is not None:
        existing_hash = str(existing.metadata.get("content_hash") or "")
        if existing_hash and existing_hash == content_hash:
            return _skip("duplicate_recent")
        if not existing_hash and (
            existing.summary_markdown.strip().lower() == (proposal.summary_markdown or "").strip().lower()
        ):
            return _skip("duplicate_recent")
        return DecisionOutcome(
            accepted=True,
            should_orchestrate=False,
            target_state="ready",
            urgency="digest",
            dedupe_key=dedupe_key,
            scores=scores,
            composite_score=composite,
            tainted=is_tainted,
            update_existing_initiative_id=existing.initiative_id,
            content_hash=content_hash,
        )

    feed_24h = store.count_feed_items_since(pulse.pulse_id, utc_now - timedelta(hours=24))
    if feed_24h >= MAX_FEED_ITEMS_PER_DAY:
        return _skip("daily_feed_cap")

    return DecisionOutcome(
        accepted=True,
        should_orchestrate=False,
        target_state="ready",
        urgency="digest",
        dedupe_key=dedupe_key,
        scores=scores,
        composite_score=composite,
        tainted=is_tainted,
        content_hash=content_hash,
    )


__all__ = [
    "DEFAULT_DECISION_THRESHOLD",
    "DecisionOutcome",
    "FEED_SCORE_THRESHOLD",
    "MAX_FEED_ITEMS_PER_CYCLE",
    "MAX_FEED_ITEMS_PER_DAY",
    "MAX_TOPIC_MODULATION",
    "TOPIC_SUPPRESSION_WEIGHT_THRESHOLD",
    "build_pulse_worktree_branch",
    "compute_canonical_dedupe_key",
    "compute_content_hash",
    "compute_dedupe_key",
    "evaluate_feed_item",
    "evaluate_proposal",
    "is_in_quiet_hours",
    "normalize_canonical_slug",
    "resolve_adaptive_pacing",
]
