"""Bounded, multilingual Skill retrieval with attachment and optional embedder signals (R-51)."""
from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Any, Collection, Iterable, Protocol
import unicodedata

from .models import Skill, SkillMetadata


_WORDS = re.compile(r"[\wÀ-ÿ]{2,}", re.UNICODE)
_ATTACHMENT_TERMS = {
    "pdf": {"pdf"},
    "doc": {"document", "docx", "word"},
    "docx": {"document", "docx", "word"},
    "xls": {"spreadsheet", "excel", "xlsx"},
    "xlsx": {"spreadsheet", "excel", "xlsx"},
    "csv": {"spreadsheet", "csv"},
    "ppt": {"presentation", "slides", "powerpoint"},
    "pptx": {"presentation", "slides", "powerpoint"},
}


def _strip_accents(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def terms(value: str) -> set[str]:
    found: set[str] = set()
    for item in _WORDS.findall(value or ""):
        low = item.lower()
        found.add(low)
        folded = _strip_accents(low)
        if folded and folded != low:
            found.add(folded)
    return found


class SemanticScorer(Protocol):
    def __call__(self, query: str, skill: Skill) -> float: ...


def _cosine_similarity(vec_a: Iterable[float], vec_b: Iterable[float]) -> float:
    a = list(vec_a)
    b = list(vec_b)
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return max(0.0, dot / (norm_a * norm_b))


class EmbedderSemanticScorer:
    """Reuses the configured embedding port to score multilingual skill relevance (D-09).

    Gracefully returns ``0.0`` when no embedder is configured or when embedding fails.
    """

    def __init__(self, embedder: Any | None, *, weight: float = 12.0) -> None:
        self._embedder = embedder
        self._weight = float(weight)
        self._skill_cache: dict[tuple[str, str, str], list[float]] = {}
        self._query_cache: dict[str, list[float]] = {}

    def _embed_text(self, text: str) -> list[float] | None:
        if self._embedder is None or not text.strip():
            return None
        try:
            if hasattr(self._embedder, "embed_query"):
                vec = self._embedder.embed_query(text)
                return list(vec) if vec else None
            if hasattr(self._embedder, "embed"):
                vecs = self._embedder.embed([text])
                if isinstance(vecs, list) and vecs:
                    first = vecs[0]
                    return list(first) if isinstance(first, (list, tuple)) else list(vecs)
            if callable(self._embedder):
                vec = self._embedder(text)
                return list(vec) if vec else None
        except Exception:  # noqa: BLE001 - degrade silently to lexical/BM25
            return None
        return None

    def _skill_text(self, skill: Skill) -> str:
        parts = [
            skill.name,
            skill.id,
            skill.description,
            skill.description_pt or "",
            " ".join(skill.aliases),
            " ".join(skill.tags),
            " ".join(skill.when_to_use),
        ]
        return " | ".join(part for part in parts if part).strip()

    def __call__(self, query: str, skill: Skill) -> float:
        if self._embedder is None or not query.strip():
            return 0.0
        q_key = query.strip().lower()
        q_vec = self._query_cache.get(q_key)
        if q_vec is None:
            q_vec = self._embed_text(query)
            if q_vec is None:
                return 0.0
            if len(self._query_cache) > 128:
                self._query_cache.clear()
            self._query_cache[q_key] = q_vec

        s_key = (skill.id, skill.version, skill.digest or "")
        s_vec = self._skill_cache.get(s_key)
        if s_vec is None:
            s_vec = self._embed_text(self._skill_text(skill))
            if s_vec is None:
                return 0.0
            if len(self._skill_cache) > 512:
                self._skill_cache.clear()
            self._skill_cache[s_key] = s_vec

        sim = _cosine_similarity(q_vec, s_vec)
        return round(sim * self._weight, 6) if sim > 0.1 else 0.0


@dataclass(frozen=True, slots=True)
class RetrievalQuery:
    text: str = ""
    attachments: tuple[str, ...] = ()
    available_tools: Collection[str] = ()
    tags: tuple[str, ...] = ()
    capability: str | None = None
    limit: int = 5
    minimum_score: float = 0.01

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise ValueError("retrieval text must be a string")
        if not isinstance(self.limit, int) or not 1 <= self.limit <= 100:
            raise ValueError("retrieval limit must be between 1 and 100")
        if self.minimum_score < 0:
            raise ValueError("minimum_score must be non-negative")
        object.__setattr__(self, "attachments", tuple(str(item) for item in self.attachments))
        object.__setattr__(self, "available_tools", frozenset(str(item) for item in self.available_tools))
        object.__setattr__(self, "tags", tuple(str(item).lower() for item in self.tags))
        if self.capability is not None:
            object.__setattr__(self, "capability", str(self.capability))


@dataclass(frozen=True, slots=True)
class RetrievalItem:
    metadata: SkillMetadata
    score: float

    @property
    def id(self) -> str:
        return self.metadata.id

    @property
    def name(self) -> str:
        return self.metadata.name

    @property
    def description(self) -> str:
        return self.metadata.description

    @property
    def version(self) -> str:
        return self.metadata.version

    @property
    def tags(self) -> tuple[str, ...]:
        return self.metadata.tags


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    items: tuple[RetrievalItem, ...]


class SkillRetriever:
    """Ranks metadata locally; a failed semantic scorer never blocks a turn."""

    def __init__(self, semantic_scorer: SemanticScorer | None = None) -> None:
        self._semantic_scorer = semantic_scorer

    def retrieve(self, skills: Iterable[Skill], query: RetrievalQuery) -> RetrievalResult:
        wanted = terms(query.text)
        attachment_terms = self._attachment_terms(query.attachments)
        ranked: list[RetrievalItem] = []
        for skill in skills:
            if not skill.enabled or not set(skill.required_tools).issubset(query.available_tools):
                continue
            if query.tags and not set(query.tags).issubset({tag.lower() for tag in skill.tags}):
                continue
            if query.capability and query.capability not in skill.capabilities:
                continue
            score = self._lexical_score(skill, wanted, attachment_terms)
            if self._semantic_scorer is not None and query.text.strip():
                try:
                    score += max(0.0, float(self._semantic_scorer(query.text, skill)))
                except Exception:  # Optional enrichment must not block lexical fallback.
                    pass
            if score >= query.minimum_score:
                ranked.append(RetrievalItem(skill.metadata, round(score, 6)))
        ranked.sort(key=lambda item: (-item.score, item.id, item.version))
        return RetrievalResult(tuple(ranked[:query.limit]))

    @staticmethod
    def _attachment_terms(attachments: tuple[str, ...]) -> set[str]:
        found: set[str] = set()
        for attachment in attachments:
            lowered = attachment.lower().rsplit("?", 1)[0]
            suffix = lowered.rsplit(".", 1)[-1] if "." in lowered else ""
            found.update(_ATTACHMENT_TERMS.get(suffix, ()))
            found.update(terms(lowered.split("/")[-1]))
        return found

    @staticmethod
    def _lexical_score(skill: Skill, wanted: set[str], attachment_terms: set[str]) -> float:
        name = terms(skill.name) | terms(skill.id)
        description = terms(skill.description) | terms(skill.description_pt or "")
        aliases = terms(" ".join(skill.aliases)) | {a.lower() for a in skill.aliases}
        tags = {tag.lower() for tag in skill.tags} | terms(" ".join(skill.tags))
        capabilities = set(skill.capabilities)
        use_cases = terms(" ".join(skill.when_to_use))
        score = (
            6 * len(wanted & name)
            + 8 * len(wanted & aliases)
            + 3 * len(wanted & description)
            + 8 * len(wanted & tags)
            + 5 * len(wanted & capabilities)
            + 3 * len(wanted & use_cases)
        )
        metadata_terms = name | aliases | description | tags | capabilities | use_cases
        score += 30 * len(attachment_terms & metadata_terms)
        return float(score)


__all__ = [
    "EmbedderSemanticScorer",
    "RetrievalItem",
    "RetrievalQuery",
    "RetrievalResult",
    "SemanticScorer",
    "SkillRetriever",
    "terms",
]
