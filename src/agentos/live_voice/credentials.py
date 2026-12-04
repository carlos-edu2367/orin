"""Resolve the person's own cloud key for Live voice STT/TTS.

OpenAI and OpenRouter come from the providers configured in *Configurações →
Provedores* (the same multi-key pool chat turns use). Groq is not a chat provider in Orin, so it
is read from `GROQ_API_KEY` when set.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any, Literal

from sqlalchemy import select

from agentos.live_voice.engines import CloudCredential

_LOGGER = logging.getLogger("agentos.live_voice.credentials")

OPENAI_DEFAULT_BASE_URL = "https://api.openai.com/v1"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
OPENROUTER_DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
CLOUD_VOICE_PROVIDERS = ("openai", "groq", "openrouter")
_DEFAULT_BASE_URLS = {
    "openai": OPENAI_DEFAULT_BASE_URL,
    "openrouter": OPENROUTER_DEFAULT_BASE_URL,
    "groq": GROQ_BASE_URL,
}

CREDENTIAL_CACHE_TTL_SECONDS = 15.0
# Keyed by (id(services), id(engine), user_id, provider, source) so user vs shared_pool scopes never collide.
_CREDENTIAL_CACHE: dict[tuple[int, int, str, str, str], tuple[float, CloudCredential | None]] = {}
_CREDENTIAL_CACHE_LOCK = threading.Lock()


def clear_credential_cache() -> None:
    with _CREDENTIAL_CACHE_LOCK:
        _CREDENTIAL_CACHE.clear()


def invalidate_shared_pool_voice_cache(user_id: str) -> None:
    clean_user = str(user_id or "").strip()
    if not clean_user:
        return
    with _CREDENTIAL_CACHE_LOCK:
        stale_keys = [
            key
            for key in _CREDENTIAL_CACHE
            if key[2] == clean_user and key[4] == "shared_pool"
        ]
        for key in stale_keys:
            _CREDENTIAL_CACHE.pop(key, None)


def _engine_for_voice_services(services: Any) -> Any:
    from agentos.api.friend_routes import engine_from_services

    engine = engine_from_services(services)
    if engine is not None:
        return engine
    direct = getattr(services, "engine", None)
    if direct is not None:
        return direct
    accounts = getattr(services, "accounts", None)
    users = getattr(accounts, "users", None)
    return getattr(users, "_engine", None)


_MIN_SHARED_VOICE_COST_USD = 0.0005


def _estimate_cloud_voice_usage(
    *,
    kind: Literal["stt", "tts"],
    audio_bytes: int = 0,
    text_chars: int = 0,
    sample_rate: int = 16000,
) -> tuple[int, int, float]:
    """Conservative token and USD cost estimate for cloud STT/TTS via Shared AI Pool."""
    safe_bytes = max(0, int(audio_bytes or 0))
    safe_chars = max(0, int(text_chars or 0))
    if kind == "stt":
        safe_rate = max(8000, min(48000, int(sample_rate or 16000)))
        duration_seconds = max(1.0, safe_bytes / float(2 * safe_rate))
        # ~$0.006/min for cloud Whisper STT with a conservative minimum floor.
        cost_usd = max(_MIN_SHARED_VOICE_COST_USD, round((duration_seconds / 60.0) * 0.006, 6))
        input_tokens = max(16, int(round(duration_seconds * 25.0)))
        output_tokens = max(0, (safe_chars + 3) // 4)
        return input_tokens, output_tokens, cost_usd

    # TTS: ~$15 per 1M characters ($0.000015/char) with conservative minimum floor.
    effective_chars = max(1, safe_chars)
    cost_usd = max(_MIN_SHARED_VOICE_COST_USD, round((effective_chars / 1_000_000.0) * 15.0, 6))
    input_tokens = max(1, (effective_chars + 3) // 4)
    output_tokens = max(16, (safe_bytes // 64) if safe_bytes > 0 else effective_chars)
    return input_tokens, output_tokens, cost_usd


def record_cloud_voice_usage(
    services: Any,
    user_id: str | None,
    credential: CloudCredential | None,
    *,
    kind: Literal["stt", "tts"],
    audio_bytes: int = 0,
    text_chars: int = 0,
    sample_rate: int = 16000,
) -> None:
    """Record Shared AI Pool consumption for Live Voice STT/TTS and evict cache on cap hit."""
    if credential is None or credential.source != "shared_pool" or not user_id or services is None:
        return
    try:
        from agentos.shared_pool.budget import SharedPoolBudgetService

        engine = _engine_for_voice_services(services)
        if engine is None:
            return
        input_tokens, output_tokens, cost_usd = _estimate_cloud_voice_usage(
            kind=kind,
            audio_bytes=audio_bytes,
            text_chars=text_chars,
            sample_rate=sample_rate,
        )
        budget = SharedPoolBudgetService(engine)
        budget.record_usage(
            str(user_id),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost_usd,
            requests=1,
        )
        allowance = budget.check_allowance(
            str(user_id),
            provider=credential.provider,
            raise_on_exceeded=False,
        )
        if not allowance.allowed:
            invalidate_shared_pool_voice_cache(str(user_id))
    except Exception:
        _LOGGER.warning("failed to record shared pool live voice usage for user=%s", user_id, exc_info=True)


def _resolve_shared_pool_voice_credential(
    services: Any,
    engine: Any,
    user_id: str,
    provider: str,
) -> CloudCredential | None:
    from agentos.shared_pool.budget import SharedPoolBudgetService
    from agentos.shared_pool.store import SharedPoolStore

    shared_cache_key = (id(services), id(engine), str(user_id), provider, "shared_pool")
    budget = SharedPoolBudgetService(engine)
    allowance = budget.check_allowance(str(user_id), provider=provider, raise_on_exceeded=False)
    if not allowance.allowed:
        with _CREDENTIAL_CACHE_LOCK:
            _CREDENTIAL_CACHE.pop(shared_cache_key, None)
        return None

    now = time.monotonic()
    with _CREDENTIAL_CACHE_LOCK:
        cached = _CREDENTIAL_CACHE.get(shared_cache_key)
        if cached is not None and (now - cached[0]) < CREDENTIAL_CACHE_TTL_SECONDS:
            return cached[1]

    store = SharedPoolStore(engine, cipher_required=True)
    resolved = store.resolve_secret(provider, require_enabled=True)
    if resolved is None:
        with _CREDENTIAL_CACHE_LOCK:
            _CREDENTIAL_CACHE[shared_cache_key] = (now, None)
        return None
    api_key, record = resolved
    if not api_key.strip():
        with _CREDENTIAL_CACHE_LOCK:
            _CREDENTIAL_CACHE[shared_cache_key] = (now, None)
        return None
    base_url = str(record.base_url or "").strip() or _DEFAULT_BASE_URLS[provider]
    cred = CloudCredential(provider, base_url, api_key.strip(), source="shared_pool")
    with _CREDENTIAL_CACHE_LOCK:
        _CREDENTIAL_CACHE[shared_cache_key] = (now, cred)
    return cred


def resolve_cloud_credential(services: Any, user_id: str | None, provider: str) -> CloudCredential | None:
    provider = str(provider or "").strip().lower()
    if provider == "groq":
        key = os.getenv("GROQ_API_KEY", "").strip()
        if key:
            return CloudCredential("groq", GROQ_BASE_URL, key)
    if provider not in _DEFAULT_BASE_URLS or not user_id or services is None:
        return None
    try:
        from agentos.persistence.postgres.provider_api_keys import PostgresProviderApiKeyAdapter
        from agentos.persistence.postgres.schema import provider_configurations
        from agentos.persistence.provider_secrets import ProviderSecretCipher

        engine = _engine_for_voice_services(services)
        if engine is None:
            return None

        if provider != "groq":
            user_cache_key = (id(services), id(engine), str(user_id), provider, "user")
            now = time.monotonic()
            cached_user: tuple[float, CloudCredential | None] | None = None
            with _CREDENTIAL_CACHE_LOCK:
                entry = _CREDENTIAL_CACHE.get(user_cache_key)
                if entry is not None and (now - entry[0]) < CREDENTIAL_CACHE_TTL_SECONDS:
                    cached_user = entry

            if cached_user is not None:
                if cached_user[1] is not None:
                    return cached_user[1]
            else:
                with engine.connect() as connection:
                    row = connection.execute(
                        select(provider_configurations.c.base_url, provider_configurations.c.enabled).where(
                            provider_configurations.c.user_id == user_id,
                            provider_configurations.c.provider == provider,
                        )
                    ).mappings().first()
                if row is not None and row["enabled"]:
                    pool = PostgresProviderApiKeyAdapter(
                        engine, cipher=ProviderSecretCipher.from_environment(required=True)
                    )
                    chosen = pool.next_available_key(user_id, provider)
                    if chosen is not None and chosen.plaintext:
                        base_url = str(row["base_url"] or "").strip() or _DEFAULT_BASE_URLS[provider]
                        cred = CloudCredential(provider, base_url, chosen.plaintext)
                        with _CREDENTIAL_CACHE_LOCK:
                            _CREDENTIAL_CACHE[user_cache_key] = (now, cred)
                        return cred
                with _CREDENTIAL_CACHE_LOCK:
                    _CREDENTIAL_CACHE[user_cache_key] = (now, None)

        return _resolve_shared_pool_voice_credential(services, engine, str(user_id), provider)
    except Exception:
        _LOGGER.debug("cloud voice credential lookup failed", exc_info=True)
        return None


__all__ = [
    "CLOUD_VOICE_PROVIDERS",
    "CREDENTIAL_CACHE_TTL_SECONDS",
    "GROQ_BASE_URL",
    "OPENAI_DEFAULT_BASE_URL",
    "OPENROUTER_DEFAULT_BASE_URL",
    "clear_credential_cache",
    "invalidate_shared_pool_voice_cache",
    "record_cloud_voice_usage",
    "resolve_cloud_credential",
]
