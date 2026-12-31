"""Shared provider transport builder for worker turns and side-channel calls like `/btw`."""
from __future__ import annotations

from collections.abc import Mapping
from sqlalchemy import select
from sqlalchemy.engine import Engine

from agentos.agentic.provider_key_fallback import MultiKeyProviderStreamTransport
from agentos.agentic.provider_stream import HTTPProviderStreamTransport
from agentos.persistence.postgres.provider_api_keys import PostgresProviderApiKeyAdapter
from agentos.persistence.postgres.schema import provider_configurations
from agentos.provider_catalog.claude_code import (
    DEFAULT_CLAUDE_CLI_BRIDGE_URL,
    is_claude_cli_bridge_url,
    normalize_anthropic_base_url,
)
from agentos.provider_catalog.custom import normalize_custom_base_url
from agentos.provider_catalog.models import accepts_base_url, is_custom_provider
from agentos.provider_catalog.nvidia import DEFAULT_NVIDIA_BASE_URL, normalize_nvidia_base_url
from agentos.provider_catalog.ollama import DEFAULT_OLLAMA_BASE_URL, normalize_ollama_base_url
from agentos.provider_catalog.omniroute import DEFAULT_OMNIROUTE_BASE_URL, normalize_omniroute_base_url
from agentos.provider_catalog.opencode import (
    DEFAULT_OPENCODE_LOCAL_BASE_URL,
    OPENCODE_CLOUD_BASE_URL,
    normalize_opencode_base_url,
)
from agentos.persistence.provider_secrets import ProviderSecretCipher

PROVIDER_BASE_URLS: dict[str, str] = {
    "anthropic": "https://api.anthropic.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "opencode": "https://opencode.ai/zen/v1",
    "openai": "https://api.openai.com/v1",
    "groq": "https://api.groq.com/openai/v1",
    "nvidia": DEFAULT_NVIDIA_BASE_URL,
    "omniroute": DEFAULT_OMNIROUTE_BASE_URL,
    "ollama": DEFAULT_OLLAMA_BASE_URL,
}

DEFAULT_MAX_CONTEXT_TOKENS = 60_000
MIN_MAX_CONTEXT_TOKENS = 4_000
CONTEXT_WINDOW_RESERVE_TOKENS = 12_000
OLLAMA_FALLBACK_NUM_CTX = 16_384
OLLAMA_DEFAULT_MAX_NUM_CTX = 32_768
OLLAMA_MIN_NUM_CTX = 4_096
OLLAMA_MAX_NUM_CTX = 262_144


def configured_ollama_num_ctx(settings: object | None = None) -> int | None:
    """Read the user-configured ``context.ollamaNumCtx`` setting, or None for automatic sizing."""
    try:
        from agentos.settings.loader import load_effective_settings
        from agentos.settings.registry import resolve

        effective = settings if settings is not None else load_effective_settings(None, trusted=False)
        raw = resolve(effective, "context.ollamaNumCtx").value  # type: ignore[arg-type]
    except Exception:  # noqa: BLE001 - settings errors fall back to automatic sizing
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    value = int(raw)
    if value < OLLAMA_MIN_NUM_CTX:
        return None
    return min(OLLAMA_MAX_NUM_CTX, value)


def resolve_ollama_num_ctx(
    context_window: int | None,
    *,
    configured_num_ctx: int | None = None,
) -> int:
    """Resolve the KV-cache ``num_ctx`` Ollama should allocate for a model window.

    An explicit user setting (``context.ollamaNumCtx``) wins, clamped to the
    valid range and (when known) to the model's catalog context window.
    Otherwise automatic sizing caps local KV allocation at
    ``OLLAMA_DEFAULT_MAX_NUM_CTX`` (32k) so consumer GPUs (e.g. 8 GB VRAM) do
    not spill layers to CPU and time out on large-window models.
    """
    if configured_num_ctx is not None and configured_num_ctx > 0:
        clamped = max(OLLAMA_MIN_NUM_CTX, min(OLLAMA_MAX_NUM_CTX, int(configured_num_ctx)))
        if context_window is not None and context_window > 0:
            return min(context_window, clamped)
        return clamped
    if context_window is None or context_window <= 0:
        return OLLAMA_FALLBACK_NUM_CTX
    return min(context_window, OLLAMA_DEFAULT_MAX_NUM_CTX)


def resolve_provider_base_url(provider: str, credential: Mapping[str, object]) -> str:
    """Resolve the normalized endpoint base URL for a configured provider."""
    configured = str(credential.get("base_url") or "")
    if is_custom_provider(provider):
        # Never the OpenRouter default below: that would send this provider's key to someone else.
        return normalize_custom_base_url(configured)
    if provider == "anthropic":
        if configured and is_claude_cli_bridge_url(configured):
            return normalize_anthropic_base_url(configured)
        return PROVIDER_BASE_URLS["anthropic"]
    if provider == "omniroute":
        return normalize_omniroute_base_url(configured or DEFAULT_OMNIROUTE_BASE_URL)
    if provider == "ollama":
        return normalize_ollama_base_url(configured or DEFAULT_OLLAMA_BASE_URL)
    if provider == "opencode":
        has_key = bool(str(credential.get("api_key") or "").strip())
        return normalize_opencode_base_url(
            configured or (OPENCODE_CLOUD_BASE_URL if has_key else DEFAULT_OPENCODE_LOCAL_BASE_URL)
        )
    if provider == "nvidia":
        return normalize_nvidia_base_url(configured or DEFAULT_NVIDIA_BASE_URL)
    return PROVIDER_BASE_URLS.get(provider, PROVIDER_BASE_URLS["openrouter"])


def _build_shared_pool_transport(
    engine: Engine,
    *,
    user_id: str,
    provider: str,
    model_id: str,
    num_ctx: int | None,
    cipher: ProviderSecretCipher,
    transport_factory_cls: type[HTTPProviderStreamTransport],
) -> object | None:
    from agentos.shared_pool.budget import SharedPoolBudgetService, SharedPoolMeteredTransport
    from agentos.shared_pool.store import SharedPoolStore

    store = SharedPoolStore(engine, cipher=cipher)
    resolved = store.resolve_secret(provider, require_enabled=True)
    if resolved is None:
        return None
    api_key, record = resolved

    budget = SharedPoolBudgetService(engine, store=store)
    budget.check_allowance(user_id, provider=provider)

    effective_model = (
        model_id
        if (model_id and model_id.strip().lower() != "auto")
        else (record.default_smart_model or record.default_fast_model or "")
    )
    base_url = resolve_provider_base_url(
        provider,
        {"base_url": record.base_url, "api_key": api_key},
    )
    effective_num_ctx = num_ctx if provider == "ollama" else None
    inner = transport_factory_cls(
        provider=provider,
        base_url=base_url,
        api_key=api_key,
        model=effective_model,
        num_ctx=effective_num_ctx,
    )
    return SharedPoolMeteredTransport(
        inner=inner,
        budget_service=budget,
        user_id=user_id,
        provider=provider,
        model=effective_model,
        base_url=base_url,
    )


def build_provider_transport(
    engine: Engine,
    *,
    user_id: str,
    provider: str,
    model_id: str,
    num_ctx: int | None = None,
    task_tier: str = "smart",
    cipher_required: bool = True,
    require_existing_key: bool = True,
    require_model_id: bool = True,
    force_shared_pool: bool = False,
    key_adapter_cls: type[PostgresProviderApiKeyAdapter] | None = None,
    http_transport_cls: type[HTTPProviderStreamTransport] | None = None,
) -> object:
    """Build a streaming transport (HTTP multi-key, Shared Pool metered, or subscription CLI)."""
    from agentos.shared_pool.auto_router import is_auto_selection, resolve_orin_auto

    resolved_provider = str(provider or "").strip().lower()
    resolved_model_id = str(model_id or "").strip()
    if not resolved_provider or (require_model_id and not resolved_model_id):
        raise ValueError("provider and model_id are required")

    transport_factory_cls = http_transport_cls or HTTPProviderStreamTransport
    cipher = ProviderSecretCipher.from_environment(
        required=True if cipher_required is None else bool(cipher_required)
    )

    auto_source: str | None = None
    if is_auto_selection(resolved_provider, resolved_model_id):
        route = resolve_orin_auto(
            engine,
            user_id=user_id,
            task_tier=task_tier,  # type: ignore[arg-type]
            preferred_provider=None if resolved_provider == "auto" else resolved_provider,
            cipher=cipher,
            cipher_required=True if cipher_required is None else bool(cipher_required),
        )
        resolved_provider = route.provider
        resolved_model_id = route.model_id
        auto_source = route.source

    if force_shared_pool or auto_source == "shared_pool":
        shared_transport = _build_shared_pool_transport(
            engine,
            user_id=user_id,
            provider=resolved_provider,
            model_id=resolved_model_id,
            num_ctx=num_ctx,
            cipher=cipher,
            transport_factory_cls=transport_factory_cls,
        )
        if shared_transport is None:
            raise ValueError("provider unavailable")
        return shared_transport

    with engine.connect() as conn:
        credential = conn.execute(
            select(
                provider_configurations.c.base_url,
                provider_configurations.c.enabled,
                provider_configurations.c.key_cooldown_seconds,
                provider_configurations.c.risk_acknowledged_at,
            ).where(
                provider_configurations.c.user_id == user_id,
                provider_configurations.c.provider == resolved_provider,
            )
        ).mappings().first()

    if credential is None or not credential["enabled"]:
        shared_fallback = _build_shared_pool_transport(
            engine,
            user_id=user_id,
            provider=resolved_provider,
            model_id=resolved_model_id,
            num_ctx=num_ctx,
            cipher=cipher,
            transport_factory_cls=transport_factory_cls,
        )
        if shared_fallback is not None:
            return shared_fallback
        raise ValueError("provider unavailable")
    if resolved_provider == "google-antigravity" and not credential.get("risk_acknowledged_at"):
        raise ValueError("provider unavailable")

    if resolved_provider in {"openai-codex", "google-antigravity"}:
        from agentos.providers.claude_cli.provider import ClaudeCliProvider
        from agentos.providers.cli_registry import cli_adapter_for

        cli_adapter = cli_adapter_for(
            resolved_provider,
            str(credential.get("base_url") or "") or None,
            risk_acknowledged_at=credential.get("risk_acknowledged_at")
            if resolved_provider == "google-antigravity"
            else None,
        )
        if cli_adapter is None:
            raise ValueError("provider unavailable")
        cli_account_service = None
        if resolved_provider == "google-antigravity":
            from agentos.cli_accounts.service import CliAccountService

            cli_account_service = CliAccountService(engine, cipher=cipher)
        return ClaudeCliProvider(
            base_url=DEFAULT_CLAUDE_CLI_BRIDGE_URL,
            model=resolved_model_id,
            adapter=cli_adapter,
            cli_account_service=cli_account_service,
            account_user_id=user_id,
            account_provider_id=resolved_provider,
        )

    adapter_factory = key_adapter_cls or PostgresProviderApiKeyAdapter
    keys = adapter_factory(engine, cipher=cipher)
    first_key = keys.next_available_key(user_id, resolved_provider)
    base_url = resolve_provider_base_url(
        resolved_provider,
        {
            "base_url": credential["base_url"],
            "api_key": first_key.plaintext if first_key is not None else "",
        },
    )

    if resolved_provider == "anthropic" and is_claude_cli_bridge_url(base_url):
        from agentos.providers.claude_cli.provider import ClaudeCliProvider

        return ClaudeCliProvider(base_url=base_url, model=resolved_model_id)

    effective_num_ctx = (
        num_ctx if resolved_provider == "ollama" else None
    )

    def build(api_key: str) -> HTTPProviderStreamTransport:
        return transport_factory_cls(
            provider=resolved_provider,
            base_url=base_url,
            api_key=api_key,
            model=resolved_model_id,
            num_ctx=effective_num_ctx,
        )

    key_is_required = not accepts_base_url(resolved_provider) or (
        resolved_provider == "anthropic" and not is_claude_cli_bridge_url(base_url)
    ) or resolved_provider == "nvidia"
    if first_key is None:
        if key_is_required:
            shared_fallback = _build_shared_pool_transport(
                engine,
                user_id=user_id,
                provider=resolved_provider,
                model_id=resolved_model_id,
                num_ctx=num_ctx,
                cipher=cipher,
                transport_factory_cls=transport_factory_cls,
            )
            if shared_fallback is not None:
                return shared_fallback
            if require_existing_key:
                raise ValueError("provider credential is missing")
            return MultiKeyProviderStreamTransport(
                key_pool=keys,
                user_id=user_id,
                provider=resolved_provider,
                cooldown_seconds=int(credential.get("key_cooldown_seconds") or 60),
                transport_factory=build,
                model=resolved_model_id,
                base_url=base_url,
            )
        return build("")

    return MultiKeyProviderStreamTransport(
        key_pool=keys,
        user_id=user_id,
        provider=resolved_provider,
        cooldown_seconds=int(credential.get("key_cooldown_seconds") or 60),
        transport_factory=build,
        model=resolved_model_id,
        base_url=base_url,
    )


__all__ = [
    "CONTEXT_WINDOW_RESERVE_TOKENS",
    "DEFAULT_MAX_CONTEXT_TOKENS",
    "MIN_MAX_CONTEXT_TOKENS",
    "OLLAMA_DEFAULT_MAX_NUM_CTX",
    "OLLAMA_FALLBACK_NUM_CTX",
    "OLLAMA_MAX_NUM_CTX",
    "OLLAMA_MIN_NUM_CTX",
    "PROVIDER_BASE_URLS",
    "build_provider_transport",
    "configured_ollama_num_ctx",
    "resolve_ollama_num_ctx",
    "resolve_provider_base_url",
]
