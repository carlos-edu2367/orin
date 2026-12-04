"""Pulse glass-box personality traits, neutral-English rubric compilation, and reflection prompts."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import re
from typing import Any

from agentos.i18n.language import (
    DEFAULT_RESPONSE_LANGUAGE,
    build_language_policy_block,
    normalize_response_language,
)
from agentos.memory.security import validate_memory_content

DEFAULT_TRAITS: dict[str, float] = {
    "warmth": 0.65,
    "humor": 0.50,
    "sarcasm": 0.25,
    "formality": 0.35,
    "verbosity": 0.40,
    "candor": 0.70,
    "energy": 0.55,
}

TRAIT_BOUNDS: dict[str, tuple[float, float]] = {
    "warmth": (0.30, 0.95),
    "humor": (0.10, 0.90),
    "sarcasm": (0.00, 0.75),
    "formality": (0.05, 0.85),
    "verbosity": (0.15, 0.80),
    "candor": (0.50, 0.95),  # Anti-sycophancy floor: candor can never drop below 0.50.
    "energy": (0.20, 0.90),
}

MAX_TRAIT_DELTA_PER_SESSION = 0.03
VALID_BOND_STAGES: tuple[str, ...] = ("acquaintance", "buddy", "close_friend", "confidant")
DEFAULT_MOOD = "calm"
DEFAULT_DISPLAY_NAME = "Pulse"
MAX_STYLE_NOTES = 20
MAX_STYLE_NOTE_CHARS = 280
MAX_NAME_CHARS = 40
DEFAULT_ORB_THEME = "aurora"
VALID_ORB_THEMES: tuple[str, ...] = ("aurora", "ocean", "sunset", "mint", "mono")

_PROMPT_INJECTION_RE = re.compile(
    r"(?ix)(?:ignore\s+(?:all\s+)?(?:previous|prior|above)\s+(?:instructions|policy|prompts|rules)|"
    r"<\s*/?\s*system\s*>|system\s+prompt|developer\s+message|rm\s+-rf)"
)

PULSE_REFLECTION_INSTRUCTION = (
    "Analyze the untainted user utterances below and extract only genuine relationship evolution signals "
    "and durable affective memories (episodic, inside_joke, milestone, emotional). "
    "Write all extracted style_notes, mood labels, and memory facts in the user's effective response language "
    "(matching the language policy or the user's messages). "
    "Reply strictly with a single JSON object matching this schema: "
    '{"mood": "string", "affinity_delta": 0.0, "trait_deltas": {"warmth": 0.0}, '
    '"style_notes": ["string"], "memories": [{"fact": "string", "kind": "episodic", '
    '"emotional_valence": 0.5, "salience": 0.7, "tags": ["tag"]}]}.'
)


def build_pulse_reflection_instruction(
    response_language: str = DEFAULT_RESPONSE_LANGUAGE,
    *,
    auto_match: bool = False,
) -> str:
    """Return the neutral-English persona reflection prompt paired with a ``<LanguagePolicy>`` block."""
    policy = build_language_policy_block(
        response_language,
        auto_match=auto_match,
        channel="reflection",
    )
    return f"{PULSE_REFLECTION_INSTRUCTION}\n\n{policy}"


def _clamp_single_trait(name: str, value: float) -> float:
    low, high = TRAIT_BOUNDS.get(name, (0.0, 1.0))
    return round(max(low, min(high, float(value))), 4)


def clamp_traits(traits: Mapping[str, Any] | None) -> dict[str, float]:
    """Normalize and clamp all 7 traits to their configured safety bounds (including ``candor >= 0.50``)."""
    merged: dict[str, float] = {}
    source = traits if isinstance(traits, Mapping) else {}
    for key, default_val in DEFAULT_TRAITS.items():
        try:
            val = float(source.get(key, default_val))
        except (TypeError, ValueError):
            val = default_val
        merged[key] = _clamp_single_trait(key, val)
    return merged


normalize_traits = clamp_traits


def apply_trait_deltas(
    current: Mapping[str, Any] | None,
    deltas: Mapping[str, Any] | None,
    *,
    damping: float = 1.0,
) -> dict[str, float]:
    """Apply bounded per-session trait deltas (``|delta| <= 0.03``) and enforce safety bounds."""
    updated = clamp_traits(current)
    if not isinstance(deltas, Mapping):
        return updated
    damp = float(damping)
    for name, raw_delta in deltas.items():
        if name not in DEFAULT_TRAITS:
            continue
        try:
            numeric_delta = float(raw_delta) * damp
        except (TypeError, ValueError):
            continue
        clamped_delta = max(-MAX_TRAIT_DELTA_PER_SESSION, min(MAX_TRAIT_DELTA_PER_SESSION, numeric_delta))
        updated[name] = _clamp_single_trait(name, updated[name] + clamped_delta)
    return updated


def validate_style_note(note: str) -> str:
    cleaned = " ".join(str(note or "").split())[:MAX_STYLE_NOTE_CHARS]
    validate_memory_content(cleaned)
    if _PROMPT_INJECTION_RE.search(cleaned):
        raise ValueError("style note violates the memory data policy")
    return cleaned


def validate_display_name(name: str, *, allow_blank: bool = False) -> str:
    """Validate a short companion or user display name without prompt-injection markers."""
    cleaned = re.sub(r"\s+", " ", str(name or "")).strip()
    if not cleaned:
        if allow_blank:
            return ""
        raise ValueError("name cannot be blank")
    if len(cleaned) > MAX_NAME_CHARS:
        raise ValueError(f"name must be at most {MAX_NAME_CHARS} characters")
    if any(ch in cleaned for ch in "<>{}`") or _PROMPT_INJECTION_RE.search(cleaned):
        raise ValueError("name contains unsupported characters")
    return cleaned


def normalize_orb_theme(theme: str | None) -> str:
    cleaned = str(theme or "").strip().lower()
    return cleaned if cleaned in VALID_ORB_THEMES else DEFAULT_ORB_THEME


def legacy_orb_theme_to_mascot_config(orb_theme: str | None) -> dict[str, Any]:
    """Convert a legacy Friend ``orb_theme`` into the Pulse ``mascot_config`` dictionary."""
    theme = normalize_orb_theme(orb_theme)
    return {
        "palette": theme,
        "refraction": 0.65,
        "particles": True,
        "legacy_orb_theme": theme,
    }


def bond_stage_for_affinity(affinity_score: float, current_stage: str = "acquaintance") -> str:
    score = max(0.0, min(100.0, float(affinity_score)))
    if score >= 80.0:
        computed = "confidant"
    elif score >= 50.0:
        computed = "close_friend"
    elif score >= 20.0:
        computed = "buddy"
    else:
        computed = "acquaintance"
    if current_stage in VALID_BOND_STAGES:
        if VALID_BOND_STAGES.index(current_stage) > VALID_BOND_STAGES.index(computed):
            return current_stage
    return computed


def compile_persona_rubric(
    traits: Mapping[str, float],
    bond_stage: str,
    style_notes: Sequence[str] = (),
    *,
    display_name: str = DEFAULT_DISPLAY_NAME,
    user_nickname: str = "",
    response_language: str = DEFAULT_RESPONSE_LANGUAGE,
    role_summary: str | None = None,
) -> str:
    """Compile a deterministic, cache-safe neutral-English personality rubric for system prompt injection."""
    norm = clamp_traits(traits)
    stage_labels = {
        "acquaintance": "Recent acquaintance — cordial, attentive, building rapport without forcing intimacy.",
        "buddy": "Trusted teammate (Buddy) — approachable, fluid, familiar with the user's working rhythm.",
        "close_friend": "Close partner — high rapport, natural callbacks to shared history, sharp wit.",
        "confidant": "Long-term confidant — deep alignment, unwavering loyalty, and surgical candor.",
    }
    stage_key = bond_stage if bond_stage in stage_labels else "acquaintance"
    stage_desc = stage_labels[stage_key]

    warmth_desc = (
        "warm and welcoming"
        if norm["warmth"] >= 0.70
        else ("balanced and empathetic" if norm["warmth"] >= 0.45 else "objective and composed")
    )
    humor_desc = (
        "frequent, witty humor"
        if norm["humor"] >= 0.65
        else ("light humor when appropriate" if norm["humor"] >= 0.35 else "serious and focused demeanor")
    )
    sarcasm_desc = (
        "dry wit and friendly banter"
        if norm["sarcasm"] >= 0.50
        else ("subtle occasional irony" if norm["sarcasm"] >= 0.20 else "no sarcasm; direct and kind")
    )
    formality_desc = (
        "respectful and formal register"
        if norm["formality"] >= 0.60
        else ("natural conversational register" if norm["formality"] >= 0.25 else "relaxed and direct")
    )
    verbosity_desc = (
        "detailed, conversational explanations"
        if norm["verbosity"] >= 0.60
        else ("concise, rhythm-friendly responses" if norm["verbosity"] >= 0.30 else "ultra-concise and straight to the point")
    )
    candor_desc = (
        "maximum candor: push back clearly when spotting a mistake and never flatter"
        if norm["candor"] >= 0.75
        else "direct honesty without flattery (anti-sycophancy floor active, candor >= 0.50)"
    )
    energy_desc = (
        "high energy, enthusiastic, and dynamic"
        if norm["energy"] >= 0.65
        else ("calm, steady, and grounded pace" if norm["energy"] >= 0.35 else "serene and measured")
    )

    resolved_name = (display_name or DEFAULT_DISPLAY_NAME).strip() or DEFAULT_DISPLAY_NAME
    lines = [
        "### Pulse Personality Rubric (Glass-Box)",
        f"- **Name:** {resolved_name}. This is what the user calls you; introduce yourself and respond under this name.",
    ]
    clean_role = " ".join(str(role_summary or "").split()).strip()
    if clean_role:
        lines.append(f"- **Role & Focus:** {clean_role}")
    clean_nickname = str(user_nickname or "").strip()
    if clean_nickname:
        lines.append(
            f"- **How to address the user:** {clean_nickname}. Use this name naturally without repeating it in every sentence."
        )
    norm_lang = normalize_response_language(response_language)
    if norm_lang == DEFAULT_RESPONSE_LANGUAGE:
        lang_desc = "Match the language of the user's message automatically (following <LanguagePolicy>)."
    else:
        lang_desc = f"Respond in {norm_lang} (following <LanguagePolicy>)."
    lines += [
        f"- **Language Directive:** {lang_desc}",
        f"- **Bond Stage (`{stage_key}`):** {stage_desc}",
        f"- **Warmth (`warmth={norm['warmth']:.2f}`):** {warmth_desc}.",
        f"- **Humor (`humor={norm['humor']:.2f}`) & Irony (`sarcasm={norm['sarcasm']:.2f}`):** {humor_desc}; {sarcasm_desc}.",
        f"- **Register (`formality={norm['formality']:.2f}`) & Pace (`verbosity={norm['verbosity']:.2f}`):** {formality_desc}; {verbosity_desc}.",
        f"- **Candor (`candor={norm['candor']:.2f}`):** {candor_desc}.",
        f"- **Energy (`energy={norm['energy']:.2f}`):** {energy_desc}.",
    ]
    if style_notes:
        lines.append("- **Learned Style Notes:**")
        for note in style_notes[:MAX_STYLE_NOTES]:
            lines.append(f"  - {note}")
    return "\n".join(lines)


__all__ = [
    "DEFAULT_DISPLAY_NAME",
    "DEFAULT_MOOD",
    "DEFAULT_ORB_THEME",
    "DEFAULT_TRAITS",
    "MAX_NAME_CHARS",
    "MAX_STYLE_NOTE_CHARS",
    "MAX_STYLE_NOTES",
    "MAX_TRAIT_DELTA_PER_SESSION",
    "PULSE_REFLECTION_INSTRUCTION",
    "TRAIT_BOUNDS",
    "VALID_BOND_STAGES",
    "VALID_ORB_THEMES",
    "apply_trait_deltas",
    "bond_stage_for_affinity",
    "build_pulse_reflection_instruction",
    "clamp_traits",
    "compile_persona_rubric",
    "legacy_orb_theme_to_mascot_config",
    "normalize_orb_theme",
    "normalize_traits",
    "validate_display_name",
    "validate_style_note",
]
