"""Reasoning effort: Anthropic adaptive/legacy thinking, OpenAI-style reasoning effort; other providers ignore it."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, MutableMapping
from typing import Any

from .effort_levels import EffortAdjustment, ModelEffortInfo, clamp, levels_for

EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max", "ultra")
# Live voice calls run the same agent as a normal turn, sent with this explicit turn effort so
# the resolver applies it (clamped to the model) and the spoken reply starts fast.
LIVE_MODE_EFFORT = "low"
# Idempotency prefix of every turn a live voice call creates (live_voice/orchestrator.py), including speech
# it queued that later became a turn of its own. Typed Pulse/friend turns are live_mode too, but never use it.
VOICE_CALL_IDEMPOTENCY_PREFIX = "live-"


def is_voice_call_turn(turn: Mapping[str, Any]) -> bool:
    """Whether ``turn`` came from a live voice call (not a typed Pulse/friend turn)."""
    return bool(turn.get("live_mode")) and str(turn.get("idempotency_key") or "").startswith(
        VOICE_CALL_IDEMPOTENCY_PREFIX
    )
THINKING_BUDGET = {
    "low": 2_048,
    "medium": 6_000,
    "high": 12_000,
    "xhigh": 20_000,
    "max": 28_000,
    "ultra": 28_000,
}
THINKING_HEADROOM = 4_000
# Anthropic rejects a thinking budget below this, so a cap that cannot hold it gets no thinking at all.
ANTHROPIC_MIN_THINKING_BUDGET = 1_024
OPENAI_EFFORT = {
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
    "ultra": "ultra",
}
_OPENAI_STYLE_PROVIDERS = frozenset({"openai", "omniroute", "opencode", "nvidia"})
_OPENROUTER_REASONING_MARKERS: tuple[str, ...] = (
    "gemini-2.5",
    "qwen3",
    "deepseek",
    "gpt-5",
    "claude-3.7",
    "claude-3-7",
    "claude-4",
    "claude-5",
    "claude-sonnet-4",
    "claude-opus-4",
    "claude-sonnet-5",
    "claude-opus-5",
    "glm-4.5",
    "kimi-k2-thinking",
    "qwq",
    "thinking",
    "reasoner",
)
_OPENROUTER_O_SERIES_EXACT: frozenset[str] = frozenset({"o1", "o3", "o4"})
_OPENROUTER_O_SERIES_PREFIXES: tuple[str, ...] = ("o1-", "o3-", "o4-")


def _is_openrouter_reasoning_model(model_id: str, capabilities: Iterable[str] = ()) -> bool:
    caps = tuple(capabilities or ())
    if caps and levels_for("openrouter", model_id, caps).levels:
        return True
    norm = (model_id or "").strip().lower()
    if not norm:
        return False
    tail = norm.rsplit("/", 1)[-1]
    if tail in _OPENROUTER_O_SERIES_EXACT or tail.startswith(_OPENROUTER_O_SERIES_PREFIXES):
        return True
    return any(marker in norm for marker in _OPENROUTER_REASONING_MARKERS)


def normalize_effort(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    level = value.strip().lower()
    return level if level in EFFORT_LEVELS else None


def reasoning_supported(provider: str, model_id: str, capabilities: Iterable[str]) -> bool:
    """Whether a reasoning control can be sent to this model without being rejected."""
    return bool(levels_for(provider, model_id, tuple(capabilities or ())).levels)


def apply_effort(
    provider: str,
    payload: MutableMapping[str, Any],
    effort: Any,
    *,
    explicit_cap: object = None,
    model_id: str = "",
    capabilities: Iterable[str] = (),
    disable_thinking: bool = False,
) -> MutableMapping[str, Any]:
    """Add the provider's reasoning control to a request payload (in place) and return it.

    ``explicit_cap`` is the output limit the caller asked for, when it asked for one. Effort never raises
    that limit: adaptive thinking leaves ``max_tokens`` untouched, and legacy ``budget_tokens`` is fitted
    inside it (omitted when it cannot fit). Never emits ``{"type": "disabled"}``.

    When ``effort == "none"`` or ``disable_thinking=True``, emits low-latency thinking-off hints
    only for providers and models known to accept them (OpenRouter reasoning/thinking models via
    ``reasoning={"effort": "none"}``, Groq Qwen/DeepSeek models via ``reasoning_effort="none"``,
    and NVIDIA NIM via ``chat_template_kwargs={"enable_thinking": False}``) without altering
    ``EFFORT_LEVELS`` or injecting unsupported fields on OpenAI/Gemini/non-reasoning models.
    """
    raw_effort = effort.strip().lower() if isinstance(effort, str) else ""
    if raw_effort == "none" or disable_thinking:
        name = str(provider or "").strip().lower()
        effective_model = str(model_id or payload.get("model") or "").strip().lower()
        if name == "openrouter":
            if _is_openrouter_reasoning_model(effective_model, capabilities):
                payload["reasoning"] = {"effort": "none"}
            if disable_thinking and "provider" not in payload:
                payload["provider"] = {"sort": "latency"}
            return payload
        if name == "nvidia":
            existing_kwargs = payload.get("chat_template_kwargs")
            merged = dict(existing_kwargs) if isinstance(existing_kwargs, MutableMapping) else {}
            merged["enable_thinking"] = False
            payload["chat_template_kwargs"] = merged
            return payload
        if name == "groq":
            if "qwen" in effective_model or "deepseek" in effective_model:
                payload["reasoning_effort"] = "none"
            return payload
        return payload

    level = normalize_effort(effort)
    if level is None:
        return payload

    from agentos.provider_catalog.models import is_custom_provider

    name = str(provider or "").strip().lower()
    effective_model = str(model_id or payload.get("model") or "").strip()
    caps = tuple(capabilities or ())

    if name == "anthropic":
        info: ModelEffortInfo | None = (
            levels_for("anthropic", effective_model, caps) if effective_model else None
        )
        applied: str | None = level
        if info is not None:
            applied, _adj = clamp("anthropic", effective_model, level, caps, info=info)
            if applied is None:
                return payload
        if info is not None and info.adaptive_thinking:
            payload["thinking"] = {"type": "adaptive"}
            payload["output_config"] = {"effort": applied}
            return payload
        budget = THINKING_BUDGET[applied]
        if isinstance(explicit_cap, int) and not isinstance(explicit_cap, bool) and explicit_cap > 0:
            fitted = min(budget, explicit_cap - ANTHROPIC_MIN_THINKING_BUDGET)
            if fitted >= ANTHROPIC_MIN_THINKING_BUDGET:
                payload["thinking"] = {"type": "enabled", "budget_tokens": fitted}
            return payload
        payload["thinking"] = {"type": "enabled", "budget_tokens": budget}
        current = payload.get("max_tokens")
        payload["max_tokens"] = max(
            current if isinstance(current, int) and not isinstance(current, bool) else 0,
            budget + THINKING_HEADROOM,
        )
        return payload

    if name == "openrouter":
        applied_or = level
        if effective_model or caps:
            info_or = levels_for("openrouter", effective_model, caps)
            if info_or.levels:
                clamped_or, _ = clamp("openrouter", effective_model, level, caps, info=info_or)
                applied_or = clamped_or or level
        payload["reasoning"] = {"effort": OPENAI_EFFORT.get(applied_or, applied_or)}
        return payload

    if name in _OPENAI_STYLE_PROVIDERS or is_custom_provider(name):
        applied_oai = level
        if effective_model or caps:
            info_oai = levels_for(name, effective_model, caps)
            if info_oai.levels:
                clamped_oai, _ = clamp(name, effective_model, level, caps, info=info_oai)
                applied_oai = clamped_oai or level
        payload["reasoning_effort"] = OPENAI_EFFORT.get(applied_oai, applied_oai)
        return payload

    return payload


__all__ = [
    "ANTHROPIC_MIN_THINKING_BUDGET",
    "EFFORT_LEVELS",
    "EffortAdjustment",
    "ModelEffortInfo",
    "OPENAI_EFFORT",
    "THINKING_BUDGET",
    "THINKING_HEADROOM",
    "_OPENAI_STYLE_PROVIDERS",
    "apply_effort",
    "clamp",
    "levels_for",
    "normalize_effort",
    "reasoning_supported",
]
