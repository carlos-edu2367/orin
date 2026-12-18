"""Deterministic, Zero-LLM Long-Term User Dossier for Orin Pulse.

Builds a compact, strictly ``user_id``-isolated long-term profile aggregating
preferences, active goals, active projects (with architecture/operational notes),
recurring interests (excluding negatively weighted topics), and clean query seeds
for external active curation.

Security invariants:
- Strictly filters every query by ``user_id`` (and ``scoped_project_ids`` when set).
- NEVER includes untrusted or tainted memories (enforces strict allowlist
  ``trust > 0`` and ``source_kind in ('user', 'agent', 'consolidator')``) or tainted
  objectives (``pulse_objectives.tainted == True``), preventing indirect prompt injection
  or search-query hijacking.
- Derives ``curated_query_seeds`` strictly from short active objective titles (<= 80 chars)
  and recurring structured interest tags — NEVER raw memory facts, long descriptions, or
  project architecture/operational notes.
- Neutralizes backticks and line breaks and bounds every item to avoid token blowup.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import json
import re
from typing import Any
import unicodedata

from sqlalchemy import or_, select
from sqlalchemy.engine import Engine

from agentos.persistence.postgres.schema import (
    agent_memories,
    projects,
    pulse_objectives,
    pulse_preference_weights,
)

from .models import PulseInstance
from .store import PulseStore

TRUSTED_MEMORY_SOURCE_KINDS: frozenset[str] = frozenset({"user", "agent", "consolidator"})
SUPPRESSED_TOPIC_WEIGHT_THRESHOLD = -0.25

_IDENTITY_TAGS: frozenset[str] = frozenset(
    {
        "identity",
        "preference",
        "preferences",
        "style",
        "hardware",
        "region",
        "locale",
        "language",
        "persona",
        "profile",
        "bio",
        "location",
        "timezone",
        "workflow",
    }
)
_GOAL_KINDS: frozenset[str] = frozenset({"milestone", "goal", "objective"})
_GOAL_TAGS: frozenset[str] = frozenset(
    {"goal", "goals", "meta", "metas", "objective", "objectives", "objetivo", "objetivos", "milestone", "pulse_goal"}
)
_GOAL_TAG_HEAD_TOKENS: frozenset[str] = frozenset(
    {"meta", "metas", "goal", "goals", "objetivo", "objetivos", "objective", "objectives"}
)
_GOAL_TAG_SEPARATED_PREFIXES: tuple[str, ...] = (
    "meta-",
    "metas-",
    "meta_",
    "metas_",
    "goal-",
    "goals-",
    "goal_",
    "goals_",
    "objetivo-",
    "objetivos-",
    "objetivo_",
    "objetivos_",
    "objective-",
    "objectives-",
    "objective_",
    "objectives_",
)


def is_goal_tag(raw_tag: Any) -> bool:
    """Return True if a memory tag refers to a goal/meta/objective (without matching ``metadata``/``metal``)."""
    raw_norm = unicodedata.normalize("NFKD", str(raw_tag or "").strip().lower())
    raw_ascii = "".join(ch for ch in raw_norm if not unicodedata.combining(ch)).strip()
    if not raw_ascii:
        return False
    if raw_ascii in _GOAL_TAGS:
        return True
    if any(raw_ascii.startswith(prefix) for prefix in _GOAL_TAG_SEPARATED_PREFIXES):
        return True
    norm = normalize_topic(raw_tag)
    if not norm:
        return False
    if norm in _GOAL_TAGS:
        return True
    first_token = norm.split(" ", 1)[0]
    return first_token in _GOAL_TAG_HEAD_TOKENS
_PROJECT_DETAIL_KINDS: frozenset[str] = frozenset({"architecture", "operational"})
_GENERIC_TAGS: frozenset[str] = frozenset(
    {
        "fact",
        "memory",
        "general",
        "note",
        "notes",
        "goal",
        "goals",
        "meta",
        "metas",
        "objective",
        "objectives",
        "objetivo",
        "objetivos",
        "milestone",
        "pulse_goal",
        "preference",
        "preferences",
        "identity",
        "style",
        "architecture",
        "operational",
        "system",
        "update",
        "conversation",
        "user",
        "agent",
        "instruction",
        "rule",
    }
)
_PRIORITY_ORDER: dict[str, int] = {
    "critical": 0,
    "high": 1,
    "normal": 2,
    "low": 3,
}

_WS_RE = re.compile(r"\s+")
_TOPIC_SEP_RE = re.compile(r"[\s\-_]+")
_NON_WORD_RE = re.compile(r"[^a-z0-9]+")


def _sanitize_text(raw: Any, *, max_chars: int = 160) -> str:
    """Neutralize backticks and line breaks, collapse whitespace, and bound length."""
    text = str(raw or "").replace("\r", " ").replace("\n", " ").replace("\t", " ").replace("`", "'")
    cleaned = _WS_RE.sub(" ", text).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max(1, max_chars - 1)].rstrip() + "…"


def normalize_topic(raw: Any) -> str:
    """Normalize a topic tag into an accent-stripped lowercase token string."""
    normalized = unicodedata.normalize("NFKD", str(raw or "").strip().lower())
    ascii_text = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return _TOPIC_SEP_RE.sub(" ", ascii_text).strip()[:80].strip()


def _normalize_search_haystack(raw: Any) -> str:
    normalized = unicodedata.normalize("NFKD", str(raw or "").lower())
    ascii_text = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return _NON_WORD_RE.sub(" ", ascii_text).strip()


def _coerce_tags(raw: Any) -> list[str]:
    if raw is None:
        return []
    items: Any = raw
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return []
        try:
            items = json.loads(stripped)
        except ValueError:
            items = [part.strip() for part in stripped.split(",")]
    if not isinstance(items, (list, tuple, set)):
        return []
    out: list[str] = []
    for entry in items:
        clean = _sanitize_text(entry, max_chars=60)
        if clean:
            out.append(clean)
    return out


def _matches_suppressed_topic(
    text: str,
    suppressed_topics: frozenset[str],
    tags: Sequence[str] = (),
) -> bool:
    if not suppressed_topics:
        return False
    for tag in tags:
        norm_tag = normalize_topic(tag)
        if norm_tag and norm_tag in suppressed_topics:
            return True
    haystack = _normalize_search_haystack(text)
    if not haystack:
        return False
    for topic in suppressed_topics:
        if len(topic) < 2:
            continue
        norm_topic = _normalize_search_haystack(topic)
        if not norm_topic:
            continue
        if re.search(rf"(?<!\w){re.escape(norm_topic)}(?!\w)", haystack):
            return True
    return False


@dataclass(frozen=True, slots=True)
class UserDossier:
    """Compact long-term user profile built deterministically from trusted DB state."""

    identity_and_preferences: tuple[str, ...] = ()
    active_goals: tuple[str, ...] = ()
    active_projects: tuple[dict[str, str], ...] = ()
    recurring_interests: tuple[str, ...] = ()
    curated_query_seeds: tuple[str, ...] = ()

    @property
    def has_content(self) -> bool:
        return bool(
            self.identity_and_preferences
            or self.active_goals
            or self.active_projects
            or self.recurring_interests
            or self.curated_query_seeds
        )

    def render_markdown(self, max_chars: int = 1600) -> str:
        """Render a compact Markdown view of the dossier strictly bounded by ``max_chars``."""
        limit = max(0, int(max_chars))
        if limit == 0 or not self.has_content:
            return ""

        sections: list[str] = []
        if self.identity_and_preferences:
            block = ["### Identity & Preferences"]
            for item in self.identity_and_preferences:
                clean = _sanitize_text(item, max_chars=160)
                if clean:
                    block.append(f"- {clean}")
            if len(block) > 1:
                sections.append("\n".join(block))

        if self.active_goals:
            block = ["### Active Goals"]
            for goal in self.active_goals:
                clean = _sanitize_text(goal, max_chars=160)
                if clean:
                    block.append(f"- {clean}")
            if len(block) > 1:
                sections.append("\n".join(block))

        if self.active_projects:
            block = ["### Active Projects"]
            for proj in self.active_projects:
                name = _sanitize_text(proj.get("name") or "", max_chars=80)
                if not name:
                    continue
                summary = _sanitize_text(proj.get("summary") or "", max_chars=160)
                if summary:
                    block.append(f"- **{name}**: {summary}")
                else:
                    block.append(f"- **{name}**")
            if len(block) > 1:
                sections.append("\n".join(block))

        if self.recurring_interests:
            block = ["### Recurring Interests"]
            for interest in self.recurring_interests:
                clean = _sanitize_text(interest, max_chars=140)
                if clean:
                    block.append(f"- {clean}")
            if len(block) > 1:
                sections.append("\n".join(block))

        rendered = "\n\n".join(sections).strip()
        if len(rendered) <= limit:
            return rendered
        if limit <= 3:
            return rendered[:limit]
        return rendered[: limit - 1].rstrip() + "…"


def build_user_dossier(
    engine: Engine,
    store: PulseStore | None,
    pulse: PulseInstance,
    *,
    topic_weights: Mapping[str, float] | None = None,
    max_memories: int = 100,
) -> UserDossier:
    """Build a trusted, user-isolated ``UserDossier`` with zero LLM calls."""
    del store  # Accepted for call-site symmetry; queries run in a single short read connection.
    user_id = str(pulse.user_id)
    pulse_id = str(pulse.pulse_id)
    scoped_projects = tuple(str(pid) for pid in pulse.scoped_project_ids if str(pid).strip())
    mem_limit = max(20, min(int(max_memories), 250))

    with engine.connect() as conn:
        # 1) Resolve topic preference weights (to exclude suppressed topics <= -0.25)
        if topic_weights is not None:
            resolved_weights = {str(k): float(v) for k, v in topic_weights.items()}
        else:
            weight_rows = (
                conn.execute(
                    select(
                        pulse_preference_weights.c.topic_tag,
                        pulse_preference_weights.c.weight,
                    ).where(
                        pulse_preference_weights.c.pulse_id == pulse_id,
                        pulse_preference_weights.c.user_id == user_id,
                    )
                )
                .mappings()
                .all()
            )
            resolved_weights = {
                str(r["topic_tag"]): float(r["weight"])
                for r in weight_rows
                if r.get("topic_tag") is not None
            }

        suppressed_topics = frozenset(
            norm
            for tag, weight in resolved_weights.items()
            if float(weight) <= SUPPRESSED_TOPIC_WEIGHT_THRESHOLD
            and (norm := normalize_topic(tag))
        )

        # 2) Active untainted objectives for this user & pulse
        obj_stmt = (
            select(
                pulse_objectives.c.objective_id,
                pulse_objectives.c.title,
                pulse_objectives.c.description,
                pulse_objectives.c.priority,
                pulse_objectives.c.project_id,
                pulse_objectives.c.updated_at,
            )
            .where(
                pulse_objectives.c.user_id == user_id,
                pulse_objectives.c.pulse_id == pulse_id,
                pulse_objectives.c.status == "active",
                pulse_objectives.c.tainted.is_(False),
            )
            .order_by(pulse_objectives.c.updated_at.desc())
            .limit(20)
        )
        if scoped_projects:
            obj_stmt = obj_stmt.where(
                or_(
                    pulse_objectives.c.project_id.is_(None),
                    pulse_objectives.c.project_id.in_(scoped_projects),
                )
            )
        objective_rows = list(conn.execute(obj_stmt).mappings().all())

        # 3) Active (non-archived) projects owned by this user
        proj_stmt = (
            select(
                projects.c.project_id,
                projects.c.name,
                projects.c.description,
            )
            .where(
                projects.c.user_id == user_id,
                projects.c.archived_at.is_(None),
            )
            .order_by(projects.c.updated_at.desc())
            .limit(12)
        )
        if scoped_projects:
            proj_stmt = proj_stmt.where(projects.c.project_id.in_(scoped_projects))
        project_rows = list(conn.execute(proj_stmt).mappings().all())

        # 4) Trusted active memories (strict allowlist on source_kind and trust > 0)
        mem_stmt = (
            select(
                agent_memories.c.memory_id,
                agent_memories.c.fact,
                agent_memories.c.kind,
                agent_memories.c.tags,
                agent_memories.c.project_id,
                agent_memories.c.salience,
                agent_memories.c.trust,
                agent_memories.c.source_kind,
            )
            .where(
                agent_memories.c.user_id == user_id,
                agent_memories.c.status == "active",
                agent_memories.c.superseded_by.is_(None),
                agent_memories.c.trust > 0,
                agent_memories.c.source_kind.in_(tuple(TRUSTED_MEMORY_SOURCE_KINDS)),
            )
            .order_by(agent_memories.c.salience.desc(), agent_memories.c.updated_at.desc())
            .limit(mem_limit)
        )
        if scoped_projects:
            mem_stmt = mem_stmt.where(
                or_(
                    agent_memories.c.project_id.is_(None),
                    agent_memories.c.project_id.in_(scoped_projects),
                )
            )
        memory_rows = list(conn.execute(mem_stmt).mappings().all())

    # Defensive Python-side trust filtering (guards against case differences or mocked rows)
    trusted_memories: list[dict[str, Any]] = []
    for row in memory_rows:
        trust_val = int(row.get("trust") if row.get("trust") is not None else 0)
        source_kind = str(row.get("source_kind") or "").strip().lower()
        if trust_val <= 0 or source_kind not in TRUSTED_MEMORY_SOURCE_KINDS:
            continue
        fact = _sanitize_text(row.get("fact") or "", max_chars=180)
        if not fact:
            continue
        trusted_memories.append(
            {
                "memory_id": str(row.get("memory_id") or ""),
                "fact": fact,
                "kind": str(row.get("kind") or "fact").strip().lower(),
                "tags": _coerce_tags(row.get("tags")),
                "project_id": str(row["project_id"]) if row.get("project_id") else None,
                "salience": float(row.get("salience") if row.get("salience") is not None else 0.5),
            }
        )

    # A) Identity & Preferences
    identity_items: list[str] = []
    seen_identity: set[str] = set()
    for mem in trusted_memories:
        norm_tags = {normalize_topic(t) for t in mem["tags"] if normalize_topic(t)}
        if mem["kind"] == "preference" or (norm_tags & _IDENTITY_TAGS):
            key = mem["fact"].lower()
            if key not in seen_identity:
                seen_identity.add(key)
                identity_items.append(mem["fact"])
                if len(identity_items) >= 10:
                    break

    # B) Active Goals (untainted pulse_objectives + milestone/goal/objective memories)
    sorted_objectives = sorted(
        objective_rows,
        key=lambda r: _PRIORITY_ORDER.get(str(r.get("priority") or "normal").strip().lower(), 2),
    )
    goal_items: list[str] = []
    seen_goals: set[str] = set()
    goal_seeds: list[str] = []

    for orow in sorted_objectives:
        raw_title = _WS_RE.sub(
            " ",
            str(orow.get("title") or "").replace("\r", " ").replace("\n", " ").replace("\t", " ").replace("`", "'"),
        ).strip()
        title = _sanitize_text(raw_title, max_chars=120)
        if not title:
            continue
        desc = _sanitize_text(orow.get("description") or "", max_chars=100)
        entry = f"{title} — {desc}" if desc and desc.lower() != title.lower() else title
        key = title.lower()
        if key not in seen_goals:
            seen_goals.add(key)
            goal_items.append(_sanitize_text(entry, max_chars=160))
            # Only short untainted objective titles (<= 80 chars) may become external query seeds.
            if len(raw_title) <= 80 and not _matches_suppressed_topic(entry, suppressed_topics):
                goal_seeds.append(raw_title)
            if len(goal_items) >= 10:
                break

    for mem in trusted_memories:
        if len(goal_items) >= 10:
            break
        norm_tags = {normalize_topic(t) for t in mem["tags"] if normalize_topic(t)}
        if mem["kind"] in _GOAL_KINDS or any(is_goal_tag(t) for t in norm_tags):
            key = mem["fact"].lower()
            if key not in seen_goals:
                seen_goals.add(key)
                goal_items.append(mem["fact"])

    # C) Active Projects + concise architecture/operational memory summaries per project
    project_notes: dict[str, list[str]] = {}
    for mem in trusted_memories:
        pid = mem["project_id"]
        if not pid:
            continue
        if mem["kind"] in _PROJECT_DETAIL_KINDS:
            bucket = project_notes.setdefault(pid, [])
            if len(bucket) < 2 and mem["fact"] not in bucket:
                bucket.append(_sanitize_text(mem["fact"], max_chars=110))

    active_projects_list: list[dict[str, str]] = []
    for prow in project_rows[:8]:
        pid = str(prow.get("project_id") or "").strip()
        name = _sanitize_text(prow.get("name") or "", max_chars=80)
        if not pid or not name:
            continue
        parts: list[str] = []
        desc = _sanitize_text(prow.get("description") or "", max_chars=100)
        if desc:
            parts.append(desc)
        for note in project_notes.get(pid, ()):
            if note and note not in parts:
                parts.append(note)
        summary = _sanitize_text("; ".join(parts), max_chars=180)
        active_projects_list.append(
            {
                "project_id": pid,
                "name": name,
                "summary": summary,
            }
        )

    # D) Recurring Interests (high-salience recurring tags + fact memories, excluding suppressed topics)
    tag_stats: dict[str, list[Any]] = {}
    for mem in trusted_memories:
        if _matches_suppressed_topic(mem["fact"], suppressed_topics, mem["tags"]):
            continue
        for raw_tag in mem["tags"]:
            norm_tag = normalize_topic(raw_tag)
            if (
                not norm_tag
                or len(norm_tag) < 2
                or norm_tag in _GENERIC_TAGS
                or norm_tag in _IDENTITY_TAGS
                or norm_tag in suppressed_topics
                or raw_tag.lower().startswith("project:")
            ):
                continue
            stat = tag_stats.get(norm_tag)
            if stat is None:
                tag_stats[norm_tag] = [1, float(mem["salience"]), _sanitize_text(raw_tag, max_chars=60)]
            else:
                stat[0] += 1
                stat[1] += float(mem["salience"])

    ranked_tags = sorted(
        tag_stats.items(),
        key=lambda item: (item[1][0], item[1][1]),
        reverse=True,
    )

    interests: list[str] = []
    seen_interests: set[str] = set()
    interest_seeds: list[str] = []

    for norm_tag, (count, total_salience, display_tag) in ranked_tags:
        if count < 2 and total_salience < 0.65:
            continue
        if norm_tag in seen_interests or norm_tag in suppressed_topics:
            continue
        seen_interests.add(norm_tag)
        interests.append(display_tag)
        interest_seeds.append(display_tag)
        if len(interests) >= 6:
            break

    for mem in trusted_memories:
        if len(interests) >= 12:
            break
        if mem["kind"] != "fact":
            continue
        if mem["fact"].lower() in seen_identity or mem["fact"].lower() in seen_goals:
            continue
        if _matches_suppressed_topic(mem["fact"], suppressed_topics, mem["tags"]):
            continue
        key = mem["fact"].lower()
        if key in seen_interests:
            continue
        seen_interests.add(key)
        interests.append(mem["fact"])

    # E) Curated query seeds (STRICTLY short untainted objective titles <= 80 chars + recurring structured tags;
    #    NEVER raw memory facts, long descriptions, or project architecture/operational notes)
    seeds: list[str] = []
    seen_seeds: set[str] = set()
    for candidate in (*goal_seeds, *interest_seeds):
        clean_seed = _sanitize_text(candidate, max_chars=80)
        norm_seed = normalize_topic(clean_seed)
        if not clean_seed or len(norm_seed) < 3 or norm_seed in seen_seeds:
            continue
        if _matches_suppressed_topic(clean_seed, suppressed_topics):
            continue
        seen_seeds.add(norm_seed)
        seeds.append(clean_seed)
        if len(seeds) >= 10:
            break

    return UserDossier(
        identity_and_preferences=tuple(identity_items),
        active_goals=tuple(goal_items),
        active_projects=tuple(active_projects_list),
        recurring_interests=tuple(interests),
        curated_query_seeds=tuple(seeds),
    )


__all__ = [
    "SUPPRESSED_TOPIC_WEIGHT_THRESHOLD",
    "TRUSTED_MEMORY_SOURCE_KINDS",
    "UserDossier",
    "build_user_dossier",
    "normalize_topic",
]
