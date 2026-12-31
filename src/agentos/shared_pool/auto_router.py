"""Orin Auto router (`provider="auto"` / `model_id="auto"`).

Resolves a concrete `(provider, model_id, source)` with strict priority:
1. User's own enabled providers (`provider_configurations` + API key / local base URL / CLI).
2. Instance Shared AI Pool (`instance_shared_providers`) when within `fair_use_budget`.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import json
from typing import Literal, Sequence

from sqlalchemy import select
from sqlalchemy.engine import Engine

from agentos.persistence.postgres.provider_api_keys import PostgresProviderApiKeyAdapter
from agentos.persistence.postgres.quota import QuotaSnapshotStore
from agentos.persistence.postgres.schema import (
    provider_configurations,
    provider_model_catalog,
    provider_model_favorites,
)
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.provider_catalog.claude_code import is_claude_cli_bridge_url
from agentos.provider_catalog.models import is_custom_provider
from agentos.quota.normalize import normalize_provider_name

from .budget import SharedPoolBudgetService
from .store import (
    KEYLESS_SHARED_PROVIDERS,
    SHARED_CHAT_PROVIDERS,
    SHARED_VOICE_PROVIDERS,
    SharedPoolStore,
)

TaskTier = Literal[
    "fast",
    "smart",
    "vision",
    "pulse_reflect",
    "pulse_deep",
    "voice_stt",
    "voice_tts",
]
RouteSource = Literal["user", "shared_pool"]

VALID_TASK_TIERS: frozenset[str] = frozenset(
    {
        "fast",
        "smart",
        "vision",
        "pulse_reflect",
        "pulse_deep",
        "voice_stt",
        "voice_tts",
    }
)

PULSE_QUOTA_THRESHOLD_PERCENT = 85.0
_PULSE_TIERS: frozenset[str] = frozenset({"pulse_reflect", "pulse_deep"})
_VOICE_TIERS: frozenset[str] = frozenset({"voice_stt", "voice_tts"})
_VOICE_STT_PROVIDERS: frozenset[str] = frozenset({"openai", "groq", "openrouter"})
_VOICE_TTS_PROVIDERS: frozenset[str] = frozenset({"openai", "elevenlabs", "cartesia", "openrouter"})

_USER_PROVIDER_PRIORITY: tuple[str, ...] = (
    "anthropic",
    "openai",
    "openrouter",
    "openai-codex",
    "google-antigravity",
    "nvidia",
    "opencode",
    "omniroute",
    "ollama",
)
_PULSE_REFLECT_USER_PRIORITY: tuple[str, ...] = (
    "ollama",
    "omniroute",
    "nvidia",
    "openrouter",
    "openai",
    "anthropic",
    "opencode",
    "openai-codex",
    "google-antigravity",
)
_VOICE_STT_PRIORITY: tuple[str, ...] = ("openai", "groq", "openrouter", "elevenlabs", "cartesia")
_VOICE_TTS_PRIORITY: tuple[str, ...] = ("elevenlabs", "cartesia", "openai", "openrouter", "groq")
_SHARED_PROVIDER_PRIORITY: tuple[str, ...] = (
    "openrouter",
    "openai",
    "anthropic",
    "nvidia",
    "opencode",
    "omniroute",
    "ollama",
)

_DEFAULT_MODELS_BY_PROVIDER: dict[str, dict[str, str]] = {
    "openai": {
        "fast": "gpt-4o-mini",
        "smart": "gpt-4o",
        "vision": "gpt-4o",
        "voice_stt": "gpt-4o-mini-transcribe",
        "voice_tts": "gpt-4o-mini-tts",
    },
    "anthropic": {
        "fast": "claude-3-5-haiku-latest",
        "smart": "claude-sonnet-4-5",
        "vision": "claude-sonnet-4-5",
    },
    "openrouter": {
        "fast": "openai/gpt-4o-mini",
        "smart": "anthropic/claude-sonnet-4",
        "vision": "openai/gpt-4o",
        "voice_stt": "openai/whisper-large-v3-turbo",
        "voice_tts": "elevenlabs/eleven-multilingual-v2",
    },
    "groq": {
        "fast": "llama-3.1-8b-instant",
        "smart": "llama-3.3-70b-versatile",
        "voice_stt": "whisper-large-v3-turbo",
    },
    "elevenlabs": {
        "voice_tts": "eleven_flash_v2_5",
    },
    "cartesia": {
        "voice_tts": "sonic-2",
    },
    "nvidia": {
        "fast": "meta/llama-3.1-8b-instruct",
        "smart": "meta/llama-3.3-70b-instruct",
        "vision": "meta/llama-3.2-90b-vision-instruct",
    },
    "opencode": {
        "fast": "gpt-4o-mini",
        "smart": "gpt-4o",
        "vision": "gpt-4o",
    },
    "omniroute": {
        "fast": "gpt-4o-mini",
        "smart": "gpt-4o",
        "vision": "gpt-4o",
    },
    "ollama": {
        "fast": "llama3.2",
        "smart": "llama3.3",
        "vision": "llama3.2-vision",
    },
    "openai-codex": {
        "fast": "gpt-5.1-codex-mini",
        "smart": "gpt-5.1-codex",
        "vision": "gpt-5.1-codex",
    },
    "google-antigravity": {
        "fast": "gemini-2.5-flash",
        "smart": "gemini-2.5-pro",
        "vision": "gemini-2.5-pro",
    },
}

_FAST_HINTS: tuple[str, ...] = ("mini", "nano", "haiku", "flash", "small", "8b", "7b", "fast", "lite")
_SMART_HINTS: tuple[str, ...] = ("sonnet", "opus", "gpt-5", "gpt-4.1", "gpt-4o", "o3", "o4", "pro", "70b", "reasoner", "r1")
_VISION_HINTS: tuple[str, ...] = ("vision", "vl", "gpt-4o", "gpt-4.1", "gpt-5", "claude-sonnet", "claude-opus", "claude-3-7", "claude-3-5-sonnet", "gemini")


@dataclass(frozen=True, slots=True)
class AutoRouteResolution:
    provider: str
    model_id: str
    source: RouteSource
    task_tier: TaskTier
    base_url: str | None = None


def is_auto_selection(provider: str | None, model_id: str | None = None) -> bool:
    clean_p = str(provider or "").strip().lower()
    clean_m = str(model_id or "").strip().lower()
    return clean_p == "auto" or clean_m == "auto"


def _normalize_tier(task_tier: str | None) -> TaskTier:
    clean = str(task_tier or "smart").strip().lower()
    if clean not in VALID_TASK_TIERS:
        return "smart"
    return clean  # type: ignore[return-value]


def _effective_catalog_tier(task_tier: TaskTier) -> str:
    if task_tier == "pulse_reflect":
        return "fast"
    if task_tier == "pulse_deep":
        return "smart"
    return task_tier


def _default_model_for(provider: str, task_tier: TaskTier) -> str:
    lookup_tier = _effective_catalog_tier(task_tier)
    table = _DEFAULT_MODELS_BY_PROVIDER.get(provider)
    if table is not None:
        if lookup_tier in table:
            return table[lookup_tier]
        if "smart" in table:
            return table["smart"]
        return next(iter(table.values()))
    if lookup_tier == "voice_stt":
        return "whisper-1"
    if lookup_tier == "voice_tts":
        return "gpt-4o-mini-tts"
    return "gpt-4o-mini" if lookup_tier == "fast" else "gpt-4o"


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _is_provider_quota_constrained(
    engine: Engine,
    user_id: str,
    provider: str,
    *,
    now: datetime,
) -> bool:
    """Return True if the latest quota snapshot for ``provider`` is >= 85% used and active."""
    try:
        normalized = normalize_provider_name(provider)
        snapshots = QuotaSnapshotStore(engine).latest(user_id, normalized)
    except Exception:
        return False
    for snap in snapshots:
        if snap.used_percent is None:
            continue
        if snap.used_percent >= PULSE_QUOTA_THRESHOLD_PERCENT:
            resets_at = _as_utc(snap.resets_at)
            if resets_at is None or resets_at > now:
                return True
    return False


def _parse_capabilities(raw: object) -> tuple[str, ...]:
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return tuple(str(x).strip().lower() for x in parsed if x)
        except ValueError:
            return ()
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        return tuple(str(x).strip().lower() for x in raw if x)
    return ()


def _pick_catalog_model(
    entries: list[tuple[str, tuple[str, ...], bool]],
    *,
    provider: str,
    task_tier: TaskTier,
) -> str:
    if not entries:
        return _default_model_for(provider, task_tier)

    # Prefer favorites first, then full catalog, while keeping stable ordering.
    favorites = [item for item in entries if item[2]]
    pools = [favorites, entries] if favorites else [entries]

    catalog_tier = _effective_catalog_tier(task_tier)
    for pool in pools:
        if catalog_tier == "vision":
            for model_id, caps, _ in pool:
                if "vision" in caps or "image" in caps:
                    return model_id
            for model_id, _caps, _ in pool:
                lowered = model_id.lower()
                if any(hint in lowered for hint in _VISION_HINTS):
                    return model_id
        elif catalog_tier == "fast":
            for model_id, _caps, _ in pool:
                lowered = model_id.lower()
                if any(hint in lowered for hint in _FAST_HINTS):
                    return model_id
        else:
            for model_id, _caps, _ in pool:
                lowered = model_id.lower()
                if any(hint in lowered for hint in _SMART_HINTS) and not any(
                    bad in lowered for bad in ("nano", "haiku", "mini", "flash")
                ):
                    return model_id
            for model_id, _caps, _ in pool:
                lowered = model_id.lower()
                if any(hint in lowered for hint in _SMART_HINTS):
                    return model_id

    return pools[0][0][0]


def _order_providers(candidates: list[str], priority: tuple[str, ...], preferred: str | None) -> list[str]:
    ordered: list[str] = []
    if preferred and preferred in candidates:
        ordered.append(preferred)
    for prov in priority:
        if prov in candidates and prov not in ordered:
            ordered.append(prov)
    for prov in sorted(candidates):
        if prov not in ordered:
            ordered.append(prov)
    return ordered


def _resolve_user_provider(
    engine: Engine,
    *,
    user_id: str,
    task_tier: TaskTier,
    preferred_provider: str | None,
    preferred_model_id: str | None = None,
    exclude_providers: Sequence[str] | frozenset[str] = (),
    cipher: ProviderSecretCipher | None,
    cipher_required: bool,
    now: datetime | None = None,
) -> tuple[AutoRouteResolution | None, bool]:
    ref_now = _as_utc(now) or datetime.now(UTC)
    excluded = {str(p or "").strip().lower() for p in exclude_providers if str(p or "").strip()}
    with engine.connect() as conn:
        rows = conn.execute(
            select(
                provider_configurations.c.provider,
                provider_configurations.c.base_url,
                provider_configurations.c.enabled,
                provider_configurations.c.risk_acknowledged_at,
                provider_configurations.c.secret_ref,
            ).where(
                provider_configurations.c.user_id == user_id,
                provider_configurations.c.enabled.is_(True),
            )
        ).mappings().all()

    if not rows:
        return None, False

    row_by_provider: dict[str, dict[str, object]] = {}
    for row in rows:
        prov = str(row["provider"] or "").strip().lower()
        if not prov:
            continue
        if prov == "google-antigravity" and row.get("risk_acknowledged_at") is None:
            continue
        row_by_provider[prov] = dict(row)

    if not row_by_provider:
        return None, False

    resolved_cipher = cipher or ProviderSecretCipher.from_environment(required=cipher_required)
    key_adapter = PostgresProviderApiKeyAdapter(engine, cipher=resolved_cipher)

    is_voice = task_tier in _VOICE_TIERS
    is_pulse = task_tier in _PULSE_TIERS
    allowed_voice = _VOICE_STT_PROVIDERS if task_tier == "voice_stt" else _VOICE_TTS_PROVIDERS

    usable_providers: list[str] = []
    skipped_for_quota = False
    for prov, row in row_by_provider.items():
        if prov in excluded:
            continue
        if is_voice and prov not in allowed_voice:
            continue
        base_url = str(row.get("base_url") or "").strip() or None
        usable = False
        if prov in {"openai-codex", "google-antigravity"}:
            try:
                from agentos.providers.cli_registry import cli_adapter_for

                adapter = cli_adapter_for(
                    prov,
                    base_url,
                    risk_acknowledged_at=row.get("risk_acknowledged_at") if prov == "google-antigravity" else None,
                )
                usable = adapter is not None
            except Exception:
                usable = False
        elif prov == "anthropic" and base_url and is_claude_cli_bridge_url(base_url):
            usable = True
        elif is_custom_provider(prov):
            usable = bool(base_url)
        elif prov in KEYLESS_SHARED_PROVIDERS:
            has_key = key_adapter.next_available_key(user_id, prov) is not None
            usable = has_key or bool(base_url) or prov in {"ollama", "omniroute"}
        else:
            has_key = key_adapter.next_available_key(user_id, prov) is not None
            if not has_key and is_voice and row.get("secret_ref"):
                try:
                    decrypted = resolved_cipher.for_user(user_id).decrypt(str(row["secret_ref"]))
                    has_key = bool(decrypted and decrypted.strip())
                except Exception:
                    has_key = False
            usable = has_key

        if not usable:
            continue

        if is_pulse and _is_provider_quota_constrained(engine, user_id, prov, now=ref_now):
            skipped_for_quota = True
            continue

        usable_providers.append(prov)

    if not usable_providers:
        return None, skipped_for_quota

    if task_tier == "pulse_reflect":
        priority = _PULSE_REFLECT_USER_PRIORITY
    elif task_tier == "voice_stt":
        priority = _VOICE_STT_PRIORITY
    elif task_tier == "voice_tts":
        priority = _VOICE_TTS_PRIORITY
    else:
        priority = _USER_PROVIDER_PRIORITY

    ordered = _order_providers(usable_providers, priority, preferred_provider)
    chosen_provider = ordered[0]
    chosen_row = row_by_provider[chosen_provider]
    chosen_base_url = str(chosen_row.get("base_url") or "").strip() or None

    clean_pref_model = str(preferred_model_id or "").strip() or None
    if clean_pref_model and clean_pref_model.lower() == "auto":
        clean_pref_model = None

    if is_voice:
        chosen_model = (
            clean_pref_model
            if (clean_pref_model and (preferred_provider is None or chosen_provider == preferred_provider))
            else _default_model_for(chosen_provider, task_tier)
        )
        return (
            AutoRouteResolution(
                provider=chosen_provider,
                model_id=chosen_model,
                source="user",
                task_tier=task_tier,
                base_url=chosen_base_url,
            ),
            skipped_for_quota,
        )

    if task_tier == "pulse_deep" and clean_pref_model and (
        preferred_provider is None or chosen_provider == preferred_provider
    ):
        return (
            AutoRouteResolution(
                provider=chosen_provider,
                model_id=clean_pref_model,
                source="user",
                task_tier=task_tier,
                base_url=chosen_base_url,
            ),
            skipped_for_quota,
        )

    with engine.connect() as conn:
        fav_rows = conn.execute(
            select(provider_model_favorites.c.model_id).where(
                provider_model_favorites.c.user_id == user_id,
                provider_model_favorites.c.provider == chosen_provider,
            )
        ).scalars().all()
        favorites_set = {str(m).strip() for m in fav_rows if m}

        catalog_rows = conn.execute(
            select(
                provider_model_catalog.c.model_id,
                provider_model_catalog.c.capabilities,
                provider_model_catalog.c.input_modalities,
            )
            .where(
                provider_model_catalog.c.user_id == user_id,
                provider_model_catalog.c.provider == chosen_provider,
            )
            .order_by(provider_model_catalog.c.display_name.asc(), provider_model_catalog.c.model_id.asc())
        ).mappings().all()

    entries: list[tuple[str, tuple[str, ...], bool]] = []
    for row in catalog_rows:
        mid = str(row["model_id"] or "").strip()
        if not mid or mid.lower().endswith(":batch"):
            continue
        combined_caps = tuple(
            dict.fromkeys(
                _parse_capabilities(row.get("capabilities"))
                + _parse_capabilities(row.get("input_modalities"))
            )
        )
        entries.append((mid, combined_caps, mid in favorites_set))

    chosen_model = _pick_catalog_model(entries, provider=chosen_provider, task_tier=task_tier)
    return (
        AutoRouteResolution(
            provider=chosen_provider,
            model_id=chosen_model,
            source="user",
            task_tier=task_tier,
            base_url=chosen_base_url,
        ),
        skipped_for_quota,
    )


def resolve_orin_auto(
    engine: Engine,
    *,
    user_id: str,
    task_tier: TaskTier = "smart",
    preferred_provider: str | None = None,
    preferred_model_id: str | None = None,
    exclude_providers: Sequence[str] | frozenset[str] = (),
    cipher: ProviderSecretCipher | None = None,
    cipher_required: bool = True,
    now: datetime | None = None,
) -> AutoRouteResolution:
    """Resolve ``provider="auto"`` / ``model_id="auto"`` to a concrete provider and model."""
    clean_user = str(user_id or "").strip()
    if not clean_user:
        raise ValueError("user_id is required")
    tier = _normalize_tier(task_tier)
    clean_pref = str(preferred_provider or "").strip().lower() or None
    if clean_pref == "auto":
        clean_pref = None
    excluded = frozenset(str(p or "").strip().lower() for p in exclude_providers if str(p or "").strip())
    if clean_pref and clean_pref in excluded:
        clean_pref = None
    ref_now = _as_utc(now) or datetime.now(UTC)

    # Priority 1: User's own enabled providers (respecting quota awareness for Pulse tiers).
    user_choice, skipped_for_quota = _resolve_user_provider(
        engine,
        user_id=clean_user,
        task_tier=tier,
        preferred_provider=clean_pref,
        preferred_model_id=preferred_model_id,
        exclude_providers=excluded,
        cipher=cipher,
        cipher_required=cipher_required,
        now=ref_now,
    )
    if user_choice is not None:
        return user_choice

    # Priority 2: Instance Shared AI Pool (guarded by fair_use_budget).
    store = SharedPoolStore(engine, cipher=cipher, cipher_required=cipher_required)
    all_shared = store.list_providers(enabled_only=True)

    if tier in _VOICE_TIERS:
        if tier == "voice_stt":
            shared_candidates = [
                rec
                for rec in all_shared
                if rec.provider in SHARED_VOICE_PROVIDERS
                and rec.is_usable()
                and (bool(rec.default_stt_model) or rec.provider in _VOICE_STT_PROVIDERS)
            ]
            priority = _VOICE_STT_PRIORITY
        else:
            shared_candidates = [
                rec
                for rec in all_shared
                if rec.provider in SHARED_VOICE_PROVIDERS
                and rec.is_usable()
                and (bool(rec.default_tts_model) or rec.provider in _VOICE_TTS_PROVIDERS)
            ]
            priority = _VOICE_TTS_PRIORITY

        if not shared_candidates:
            raise ValueError("no_provider_available")

        by_provider = {rec.provider: rec for rec in shared_candidates}
        ordered = _order_providers(list(by_provider.keys()), priority, clean_pref)
        chosen = by_provider[ordered[0]]

        budget = SharedPoolBudgetService(engine, store=store)
        budget.check_allowance(clean_user, provider=chosen.provider)

        if tier == "voice_stt":
            chosen_model = chosen.default_stt_model or _default_model_for(chosen.provider, "voice_stt")
        else:
            chosen_model = chosen.default_tts_model or _default_model_for(chosen.provider, "voice_tts")

        return AutoRouteResolution(
            provider=chosen.provider,
            model_id=chosen_model,
            source="shared_pool",
            task_tier=tier,
            base_url=chosen.base_url,
        )

    shared_candidates = [
        rec
        for rec in all_shared
        if rec.provider in SHARED_CHAT_PROVIDERS
        and rec.provider not in excluded
        and rec.is_usable()
    ]
    if not shared_candidates:
        if skipped_for_quota and tier in _PULSE_TIERS:
            raise ValueError("pulse_quota_constrained")
        raise ValueError("no_provider_available")

    by_provider = {rec.provider: rec for rec in shared_candidates}
    ordered = _order_providers(list(by_provider.keys()), _SHARED_PROVIDER_PRIORITY, clean_pref)
    chosen = by_provider[ordered[0]]

    # Enforce daily fair-use budget before granting access to the Shared Pool.
    budget = SharedPoolBudgetService(engine, store=store)
    budget.check_allowance(clean_user, provider=chosen.provider)

    if tier in {"fast", "pulse_reflect"}:
        chosen_model = chosen.default_fast_model or chosen.default_smart_model or _default_model_for(chosen.provider, "fast")
    elif tier == "vision":
        chosen_model = chosen.default_vision_model or chosen.default_smart_model or _default_model_for(chosen.provider, "vision")
    else:
        chosen_model = chosen.default_smart_model or chosen.default_fast_model or _default_model_for(chosen.provider, "smart")

    return AutoRouteResolution(
        provider=chosen.provider,
        model_id=chosen_model,
        source="shared_pool",
        task_tier=tier,
        base_url=chosen.base_url,
    )


__all__ = [
    "AutoRouteResolution",
    "PULSE_QUOTA_THRESHOLD_PERCENT",
    "RouteSource",
    "TaskTier",
    "VALID_TASK_TIERS",
    "is_auto_selection",
    "resolve_orin_auto",
]
