"""Zero-config Pulse templates gallery and deterministic 1-sentence prompt parser."""

from __future__ import annotations

from dataclasses import dataclass
import re

from agentos.scheduler.cron import local_timezone_name

from .models import PulseTemplate, PulseValidationError
from .persona import clamp_traits

DEFAULT_QUIET_HOURS: dict[str, object] = {
    "enabled": True,
    "start": "22:00",
    "end": "08:00",
}


def _resolve_local_timezone_name() -> str:
    try:
        return local_timezone_name()
    except Exception:
        return "UTC"


def default_quiet_hours() -> dict[str, object]:
    """Return default quiet hours bound to the host's local IANA timezone (fallback UTC)."""
    return {
        "enabled": True,
        "start": "22:00",
        "end": "08:00",
        "timezone": _resolve_local_timezone_name(),
    }

_TEMPLATES: dict[str, PulseTemplate] = {
    "personal": PulseTemplate(
        template_id="personal",
        display_name_default="Pulse",
        role_summary="Personal proactive companion for daily priorities, routines, trips, and long-term goals.",
        mascot_family="orb",
        mascot_preset="aura",
        mascot_config={"palette": "aurora", "refraction": 0.65, "particles": True},
        daily_token_budget=250_000,
        autonomy_level=2,
        traits=clamp_traits({
            "warmth": 0.72,
            "humor": 0.55,
            "sarcasm": 0.20,
            "formality": 0.25,
            "verbosity": 0.40,
            "candor": 0.70,
            "energy": 0.55,
        }),
        default_collectors=("conversations", "objectives_goals", "files_projects"),
        check_interval_minutes=15,
        deep_reflect_hours=6,
    ),
    "business": PulseTemplate(
        template_id="business",
        display_name_default="Ops Pulse",
        role_summary="Business and operations partner tracking KPIs, deadlines, client follow-ups, and execution risks.",
        mascot_family="orb",
        mascot_preset="prism",
        mascot_config={"palette": "ocean", "refraction": 0.55, "particles": False},
        daily_token_budget=300_000,
        autonomy_level=2,
        traits=clamp_traits({
            "warmth": 0.55,
            "humor": 0.30,
            "sarcasm": 0.10,
            "formality": 0.55,
            "verbosity": 0.35,
            "candor": 0.80,
            "energy": 0.60,
        }),
        default_collectors=("conversations", "objectives_goals", "external_monitors"),
        check_interval_minutes=15,
        deep_reflect_hours=6,
    ),
    "research": PulseTemplate(
        template_id="research",
        display_name_default="Study Pulse",
        role_summary="Research and learning partner organizing study milestones, literature insights, and open questions.",
        mascot_family="mascot",
        mascot_preset="owl",
        mascot_config={"palette": "mint", "refraction": 0.50, "particles": True},
        daily_token_budget=350_000,
        autonomy_level=2,
        traits=clamp_traits({
            "warmth": 0.60,
            "humor": 0.35,
            "sarcasm": 0.10,
            "formality": 0.45,
            "verbosity": 0.55,
            "candor": 0.78,
            "energy": 0.50,
        }),
        default_collectors=("conversations", "objectives_goals", "files_projects", "external_monitors"),
        check_interval_minutes=20,
        deep_reflect_hours=6,
    ),
    "creative": PulseTemplate(
        template_id="creative",
        display_name_default="Studio Pulse",
        role_summary="Creative producer tracking content ideas, scripts, storyboards, visual references, and publishing cadence.",
        mascot_family="mascot",
        mascot_preset="spark",
        mascot_config={"palette": "sunset", "refraction": 0.75, "particles": True},
        daily_token_budget=250_000,
        autonomy_level=2,
        traits=clamp_traits({
            "warmth": 0.75,
            "humor": 0.65,
            "sarcasm": 0.30,
            "formality": 0.20,
            "verbosity": 0.48,
            "candor": 0.72,
            "energy": 0.75,
        }),
        default_collectors=("conversations", "objectives_goals", "files_projects"),
        check_interval_minutes=20,
        deep_reflect_hours=6,
    ),
    "finance": PulseTemplate(
        template_id="finance",
        display_name_default="Finance Pulse",
        role_summary="Financial tracking partner monitoring budgets, recurring bills, cashflow checkpoints, and saving goals.",
        mascot_family="orb",
        mascot_preset="vault",
        mascot_config={"palette": "mono", "refraction": 0.45, "particles": False},
        daily_token_budget=200_000,
        autonomy_level=1,
        traits=clamp_traits({
            "warmth": 0.48,
            "humor": 0.20,
            "sarcasm": 0.05,
            "formality": 0.60,
            "verbosity": 0.30,
            "candor": 0.85,
            "energy": 0.45,
        }),
        default_collectors=("conversations", "objectives_goals", "external_monitors"),
        check_interval_minutes=30,
        deep_reflect_hours=12,
    ),
    "engineering": PulseTemplate(
        template_id="engineering",
        display_name_default="Dev Pulse",
        role_summary="Engineering partner watching repositories, CI failures, deploys, test regressions, and technical debt.",
        mascot_family="orb",
        mascot_preset="grid",
        mascot_config={"palette": "ocean", "refraction": 0.70, "particles": True},
        daily_token_budget=400_000,
        autonomy_level=2,
        traits=clamp_traits({
            "warmth": 0.55,
            "humor": 0.45,
            "sarcasm": 0.25,
            "formality": 0.30,
            "verbosity": 0.35,
            "candor": 0.85,
            "energy": 0.60,
        }),
        default_collectors=("conversations", "files_projects", "objectives_goals", "external_monitors"),
        check_interval_minutes=15,
        deep_reflect_hours=6,
    ),
}

_TEMPLATE_ORDER: tuple[str, ...] = (
    "personal",
    "business",
    "research",
    "creative",
    "finance",
    "engineering",
)

_TEMPLATE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "engineering",
        (
            "deploy",
            "ci",
            "cd",
            "github",
            "git",
            "repo",
            "repository",
            "backend",
            "frontend",
            "api",
            "bug",
            "build",
            "test",
            "tests",
            "pipeline",
            "server",
            "docker",
            "kubernetes",
            "code",
            "coding",
            "pr",
            "pull request",
            "incident",
            "production",
            "infra",
            "database",
            "sql",
        ),
    ),
    (
        "finance",
        (
            "budget",
            "finance",
            "financial",
            "expense",
            "expenses",
            "invoice",
            "invoices",
            "tax",
            "taxes",
            "saving",
            "savings",
            "investment",
            "investments",
            "portfolio",
            "cashflow",
            "billing",
            "orcamento",
            "orçamento",
            "financeiro",
            "financas",
            "finanças",
            "gasto",
            "gastos",
            "custo",
            "custos",
            "fatura",
        ),
    ),
    (
        "research",
        (
            "study",
            "learn",
            "learning",
            "research",
            "paper",
            "papers",
            "grammar",
            "language",
            "course",
            "exam",
            "thesis",
            "book",
            "reading",
            "estudar",
            "estudo",
            "pesquisa",
            "aprender",
            "prova",
            "curso",
            "artigo",
        ),
    ),
    (
        "creative",
        (
            "video",
            "youtube",
            "script",
            "story",
            "design",
            "content",
            "podcast",
            "music",
            "art",
            "anime",
            "recap",
            "blog",
            "newsletter",
            "write",
            "writing",
            "roteiro",
            "criativo",
            "canal",
            "post",
            "posts",
        ),
    ),
    (
        "business",
        (
            "sales",
            "client",
            "clients",
            "customer",
            "customers",
            "kpi",
            "revenue",
            "churn",
            "chargeback",
            "refund",
            "helpdesk",
            "support",
            "marketing",
            "funnel",
            "crm",
            "venda",
            "vendas",
            "cliente",
            "clientes",
            "empresa",
            "negocio",
            "negócio",
            "equipe",
            "team",
            "ops",
            "operations",
        ),
    ),
    (
        "personal",
        (
            "trip",
            "travel",
            "vacation",
            "health",
            "workout",
            "gym",
            "habit",
            "habits",
            "home",
            "family",
            "daily",
            "routine",
            "viagem",
            "saude",
            "saúde",
            "treino",
            "rotina",
            "pessoal",
        ),
    ),
)

_LEADING_PHRASE_RE = re.compile(
    r"^(?:"
    r"(?:please\s+)?(?:create|make|build|start|setup|set\s+up|add)\s+(?:a\s+|an\s+|me\s+a\s+)?(?:new\s+)?pulse\s*(?:to|for|that\s+will|that)?\s*"
    r"|(?:please\s+)?(?:help\s+me\s+(?:to\s+)?|i\s+want\s+(?:a\s+pulse\s+)?(?:to\s+)?)"
    r"|(?:crie|criar|faz|faca|faça|monte)\s+(?:um\s+)?(?:novo\s+)?pulse\s*(?:para|pra|que)?\s*"
    r"|(?:me\s+ajude\s+a\s+|quero\s+(?:um\s+pulse\s+)?(?:para\s+)?)"
    r")",
    re.IGNORECASE,
)

_STOP_PREFIX_RE = re.compile(
    r"^(?:track|monitor|watch|manage|plan|organize|follow|study|learn|keep\s+track\s+of|"
    r"acompanhar|monitorar|organizar|planejar|estudar|aprender|cuidar\s+de)\s+",
    re.IGNORECASE,
)

_POSSESSIVE_PREFIX_RE = re.compile(
    r"^(?:my|our|the|a|an|meu|minha|meus|minhas|nosso|nossa|o|a|os|as)\s+",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ParsedPulsePrompt:
    template_id: str
    display_name: str
    role_summary: str
    initial_objective_title: str
    initial_objective_description: str


def list_templates() -> tuple[PulseTemplate, ...]:
    """Return all built-in Zero-Config Pulse templates in canonical display order."""
    return tuple(_TEMPLATES[tid] for tid in _TEMPLATE_ORDER)


def get_template(template_id: str) -> PulseTemplate:
    """Lookup a built-in Pulse template by id or raise ``PulseValidationError``."""
    key = str(template_id or "").strip().lower()
    if key not in _TEMPLATES:
        raise PulseValidationError(f"Unknown pulse template_id: {template_id!r}")
    return _TEMPLATES[key]


def _infer_template_id(text: str) -> str:
    lowered = text.lower()
    tokens = set(re.findall(r"[a-z0-9\u00c0-\u024f]+", lowered))
    best_template = "personal"
    best_score = 0
    for template_id, keywords in _TEMPLATE_KEYWORDS:
        score = 0
        for kw in keywords:
            if " " in kw:
                if kw in lowered:
                    score += 2
            elif kw in tokens:
                score += 1
        if score > best_score:
            best_score = score
            best_template = template_id
    return best_template


def _build_display_name(cleaned_subject: str, template: PulseTemplate) -> str:
    subject = _STOP_PREFIX_RE.sub("", cleaned_subject).strip()
    subject = _POSSESSIVE_PREFIX_RE.sub("", subject).strip()
    subject = re.sub(r"[^A-Za-z0-9\u00c0-\u024f\s_-]+", " ", subject)
    words = [w for w in subject.split() if w][:4]
    if not words:
        return template.display_name_default
    title_words = [w.upper() if len(w) <= 3 and w.lower() in {"ci", "cd", "api", "kpi", "sql", "pr", "ops"} else w.capitalize() for w in words]
    candidate = " ".join(title_words)[:40].strip()
    return candidate or template.display_name_default


def parse_pulse_from_prompt(prompt: str) -> ParsedPulsePrompt:
    """Deterministically turn a 1-sentence natural prompt into a Pulse configuration and initial objective."""
    raw = " ".join(str(prompt or "").split()).strip()
    if not raw:
        raise PulseValidationError("from_prompt must not be blank")

    template_id = _infer_template_id(raw)
    template = _TEMPLATES[template_id]

    stripped = _LEADING_PHRASE_RE.sub("", raw).strip(" .,:;-")
    core = stripped or raw.strip(" .,:;-")

    display_name = _build_display_name(core, template)

    objective_title = core[0].upper() + core[1:] if len(core) > 1 else core.upper()
    objective_title = objective_title[:160].strip()

    role_summary = f"Proactive {template_id} Pulse focused on: {core}"[:280].strip()
    initial_objective_description = f"Created from prompt: {raw}"[:2000]

    return ParsedPulsePrompt(
        template_id=template_id,
        display_name=display_name,
        role_summary=role_summary,
        initial_objective_title=objective_title,
        initial_objective_description=initial_objective_description,
    )


__all__ = [
    "DEFAULT_QUIET_HOURS",
    "ParsedPulsePrompt",
    "default_quiet_hours",
    "get_template",
    "list_templates",
    "parse_pulse_from_prompt",
]
