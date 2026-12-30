from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
import re
import threading
import time
from typing import Callable, Mapping, Protocol, Sequence

import httpx

from .context_reference import ContextWindowLookup, context_window_from_id
from .custom import CustomModelCatalogClient, is_private_endpoint, normalize_custom_base_url
from .modalities import VALID_OUTPUT_MODALITIES, infer_output_modalities
from .models import (
    SUBSCRIPTION_CLI_PROVIDERS,
    PricingSummary,
    ProviderCatalogContext,
    ProviderModelRecord,
    RefreshReceipt,
    is_custom_provider,
    key_is_optional,
)
from .nvidia import (
    DEFAULT_NVIDIA_BASE_URL,
    NvidiaAuthenticationError,
    NvidiaModelCatalogClient,
    is_nvidia_cloud,
    normalize_nvidia_base_url,
)
from .opencode import DEFAULT_OPENCODE_LOCAL_BASE_URL, is_opencode_cloud
from .claude_code import DEFAULT_CLAUDE_CLI_BRIDGE_URL, is_claude_cli_bridge_url
from .ports import ProviderCatalogRepository, ProviderCatalogUpstream


_QUOTA_EXHAUSTION_MARKERS = (
    "insufficient_quota",
    "quota exceeded",
    "out of credits",
    "credit balance",
    "billing_hard_limit_reached",
    "exhausted",
    "payment required",
    "not enough credits",
)


def _classify_catalog_key_error(error: Exception) -> str | None:
    if isinstance(error, NvidiaAuthenticationError):
        return "exhausted"
    if type(error).__name__ in {"OpenCodeAuthenticationError", "OllamaCloudAuthenticationError"}:
        return "exhausted"
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        if status in (401, 402, 403):
            return "exhausted"
        if status == 429:
            body_text = ""
            try:
                body_text = error.response.text.lower()
            except Exception:
                body_text = ""
            if any(marker in body_text for marker in _QUOTA_EXHAUSTION_MARKERS):
                return "exhausted"
            return "cooldown"
        return None
    status_attr = getattr(error, "status_code", None)
    if getattr(error, "exhausted", False) is True or status_attr in (401, 402, 403):
        return "exhausted"
    if status_attr == 429:
        return "cooldown"
    return None


class ProviderCatalogUnavailable(RuntimeError):
    """A sanitized failure to refresh a credential-scoped model catalog."""


class ContextWindowReference(Protocol):
    def load(self) -> ContextWindowLookup: ...


AUTO_REFRESH_BACKOFF_SECONDS = 60.0


class ProviderModelCatalogService:
    def __init__(
        self,
        repository: ProviderCatalogRepository,
        upstreams: Mapping[str, ProviderCatalogUpstream] | None = None,
        *,
        clients: Mapping[str, ProviderCatalogUpstream] | None = None,
        nvidia_client: NvidiaModelCatalogClient | None = None,
        custom_client: CustomModelCatalogClient | None = None,
        context_reference: ContextWindowReference | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._repository = repository
        self._upstreams = dict(upstreams or clients or {})
        self._nvidia_client = nvidia_client or NvidiaModelCatalogClient()
        self._custom_client = custom_client or CustomModelCatalogClient()
        self._context_reference = context_reference
        self._now = now
        self._auto_refresh_backoff: dict[tuple[str, str], float] = {}
        self._auto_refresh_locks_guard = threading.Lock()
        self._auto_refresh_locks: dict[tuple[str, str], threading.Lock] = {}

    def _fill_context_windows(self, records: list[ProviderModelRecord]) -> list[ProviderModelRecord]:
        """Give models the upstream listed without a window a known one.

        Without it every such model ran on the chat worker's flat 60k
        fallback. A failing reference is not a failed refresh: the models
        stay usable, just without the better window.
        """
        if all(
            record.context_window is not None or "text" not in record.output_modalities
            for record in records
        ):
            return records
        lookup: ContextWindowLookup = context_window_from_id
        if self._context_reference is not None:
            try:
                lookup = self._context_reference.load()
            except Exception:
                lookup = context_window_from_id
        filled: list[ProviderModelRecord] = []
        for record in records:
            if record.context_window is not None or "text" not in record.output_modalities:
                filled.append(record)
                continue
            window = lookup(record.model_id)
            filled.append(record if window == record.context_window else replace(record, context_window=window))
        return filled

    def _fetch_provider_records(
        self,
        normalized_provider: str,
        api_key: str,
        base_url_raw: object,
        refreshed_at: datetime,
        *,
        risk_acknowledged_at: object = None,
    ) -> list[ProviderModelRecord]:
        if normalized_provider == "nvidia":
            base_url = normalize_nvidia_base_url(str(base_url_raw or DEFAULT_NVIDIA_BASE_URL))
            if is_nvidia_cloud(base_url) and not api_key.strip():
                raise ValueError("provider API key is required for NVIDIA NIM Cloud")
            upstream = self._upstreams.get("nvidia")
            if upstream is not None and hasattr(upstream, "fetch_models"):
                raw_payload = upstream.fetch_models(api_key, base_url=base_url)  # type: ignore[attr-defined]
            elif upstream is not None:
                raw_payload = {"data": upstream.fetch(api_key, base_url=base_url)}
            else:
                raw_payload = self._nvidia_client.fetch_models(api_key, base_url=base_url)
            return self._fill_context_windows(self._normalize("nvidia", raw_payload, refreshed_at))

        if is_custom_provider(normalized_provider):
            base_url = normalize_custom_base_url(base_url_raw)
            custom_records = [
                record
                for model in self._custom_client.fetch(api_key, base_url=base_url)
                if (record := _normalize_custom(normalized_provider, model, refreshed_at)) is not None
            ]
            # A server at home usually runs a model with far less context than the model
            # allows; guessing the full window there would overflow every long conversation.
            return custom_records if is_private_endpoint(base_url) else self._fill_context_windows(custom_records)

        if normalized_provider in {"openai-codex", "google-antigravity"} and normalized_provider not in self._upstreams:
            from agentos.providers.cli_registry import cli_adapter_for

            adapter = cli_adapter_for(
                normalized_provider,
                str(base_url_raw or "") or None,
                risk_acknowledged_at=risk_acknowledged_at if normalized_provider == "google-antigravity" else None,
            )
            if adapter is None:
                raise ProviderCatalogUnavailable("provider catalog is not supported")
            refresh_models_fn = getattr(adapter, "refresh_models", None)
            raw_adapter_models = list(
                refresh_models_fn() if callable(refresh_models_fn) else adapter.models()
            )
            virtual_fn = getattr(adapter, "virtual_media_models", None)
            extra_models = list(virtual_fn()) if callable(virtual_fn) else []
            for virtual_image_model in extra_models:
                if not any(
                    str(getattr(m, "id", None) or getattr(m, "model_id", "")).strip() == virtual_image_model.id
                    for m in raw_adapter_models
                ):
                    raw_adapter_models.append(virtual_image_model)
            records: list[ProviderModelRecord] = []
            for item in raw_adapter_models:
                model_id = str(getattr(item, "id", None) or getattr(item, "model_id", "")).strip()
                if not model_id:
                    continue
                display_name = str(getattr(item, "display_name", "") or model_id).strip()
                context_window = getattr(item, "context_window", None)
                out_mods = getattr(item, "output_modalities", None) or infer_output_modalities(model_id)
                caps = getattr(item, "capabilities", None)
                if not caps:
                    if "text" not in out_mods:
                        caps = ()
                    else:
                        efforts = getattr(item, "supported_efforts", ())
                        caps = ("tools", "reasoning") if efforts else ("tools",)
                in_mods = getattr(item, "input_modalities", None) or ("text",)
                raw_efforts = tuple(str(e) for e in (getattr(item, "supported_efforts", ()) or ())) if "text" in out_mods else ()
                raw_default_effort = getattr(item, "default_effort", None) if raw_efforts else None
                records.append(
                    ProviderModelRecord(
                        provider=normalized_provider,
                        model_id=model_id,
                        display_name=display_name,
                        context_window=int(context_window) if isinstance(context_window, int) and context_window > 0 else None,
                        capabilities=tuple(str(c) for c in caps),
                        input_modalities=tuple(str(m) for m in in_mods),
                        output_modalities=tuple(str(m) for m in out_mods),
                        pricing=None,
                        refreshed_at=refreshed_at,
                        supported_efforts=raw_efforts,
                        default_effort=str(raw_default_effort) if raw_default_effort else None,
                    )
                )
            return self._fill_context_windows(records)

        upstream = self._upstreams.get(normalized_provider)
        if upstream is None:
            raise ProviderCatalogUnavailable("provider catalog is not supported")
        raw_models = upstream.fetch(api_key, base_url=str(base_url_raw or ""))
        normalizer = _NORMALIZERS.get(normalized_provider, _normalize_openai)
        return [record for model in raw_models if (record := normalizer(model, refreshed_at)) is not None]

    def refresh(self, context: ProviderCatalogContext, provider: str) -> RefreshReceipt:
        normalized_provider = _provider(provider)
        credential = self._repository.credential(context, normalized_provider)
        if credential is None or credential.get("enabled") is not True:
            raise ProviderCatalogUnavailable("provider is not configured")
        if normalized_provider == "google-antigravity" and not credential.get("risk_acknowledged_at"):
            raise ProviderCatalogUnavailable(
                "É necessário aceitar o aviso de risco dos Termos de Uso para ativar o Antigravity."
            )
        api_key = credential.get("api_key")
        if not isinstance(api_key, str) or (
            not api_key
            and not key_is_optional(normalized_provider)
            and normalized_provider not in SUBSCRIPTION_CLI_PROVIDERS
        ):
            raise ProviderCatalogUnavailable("provider credential is unavailable")

        base_url_raw = credential.get("base_url")
        if normalized_provider == "anthropic" and not is_claude_cli_bridge_url(str(base_url_raw or "")) and not api_key.strip():
            raise ProviderCatalogUnavailable("provider credential is unavailable")
        if normalized_provider == "nvidia":
            normalized_base = normalize_nvidia_base_url(str(base_url_raw or DEFAULT_NVIDIA_BASE_URL))
            if is_nvidia_cloud(normalized_base) and not api_key.strip():
                raise ValueError("provider API key is required for NVIDIA NIM Cloud")
        elif (
            normalized_provider not in self._upstreams
            and normalized_provider not in {"openai-codex", "google-antigravity"}
            and not is_custom_provider(normalized_provider)
        ):
            raise ProviderCatalogUnavailable("provider catalog is not supported")

        refreshed_at = self._now()
        next_key_fn = getattr(self._repository, "next_available_key", None)
        first_pool_key = next_key_fn(context.user_id, normalized_provider) if callable(next_key_fn) else None

        if first_pool_key is not None and callable(next_key_fn):
            tried: set[int] = set()
            current_key = first_pool_key
            while True:
                tried.add(current_key.id)
                try:
                    records = self._fetch_provider_records(
                        normalized_provider,
                        current_key.plaintext,
                        base_url_raw,
                        refreshed_at,
                        risk_acknowledged_at=credential.get("risk_acknowledged_at"),
                    )
                    mark_active_fn = getattr(self._repository, "mark_active", None)
                    if callable(mark_active_fn):
                        mark_active_fn(current_key.id)
                    break
                except ProviderCatalogUnavailable:
                    raise
                except Exception as error:
                    classification = _classify_catalog_key_error(error)
                    if classification == "exhausted":
                        mark_exhausted_fn = getattr(self._repository, "mark_exhausted", None)
                        if callable(mark_exhausted_fn):
                            mark_exhausted_fn(current_key.id)
                    elif classification == "cooldown":
                        mark_cooldown_fn = getattr(self._repository, "mark_cooldown", None)
                        cooldown_fn = getattr(self._repository, "cooldown_seconds", None)
                        cooldown_secs = cooldown_fn(context, normalized_provider) if callable(cooldown_fn) else 60
                        if callable(mark_cooldown_fn):
                            mark_cooldown_fn(current_key.id, cooldown_secs)
                    else:
                        raise ProviderCatalogUnavailable("provider catalog refresh failed") from error

                    next_key = next_key_fn(context.user_id, normalized_provider, exclude=frozenset(tried))
                    if next_key is None:
                        raise ProviderCatalogUnavailable("provider catalog refresh failed") from error
                    current_key = next_key
        else:
            try:
                records = self._fetch_provider_records(
                    normalized_provider,
                    api_key,
                    base_url_raw,
                    refreshed_at,
                    risk_acknowledged_at=credential.get("risk_acknowledged_at"),
                )
            except ProviderCatalogUnavailable:
                raise
            except Exception as error:
                raise ProviderCatalogUnavailable("provider catalog refresh failed") from error

        # The repository stores one row per (user, provider, model_id); an upstream
        # catalog that lists the same id twice (OmniRoute is known to do this — see
        # tests/unit/provider_catalog/test_service.py) would otherwise violate that
        # constraint and fail the whole refresh instead of just dropping the repeat.
        deduplicated: dict[str, ProviderModelRecord] = {}
        for record in records:
            deduplicated[record.model_id] = record
        records = sorted(deduplicated.values(), key=lambda item: (item.display_name.casefold(), item.model_id))
        self._repository.replace(context, normalized_provider, records, refreshed_at)
        self._auto_refresh_backoff.pop((context.user_id, normalized_provider), None)
        return RefreshReceipt(refreshed_at, len(records))

    def _normalize(
        self,
        provider: str,
        raw_payload: object,
        refreshed_at: datetime | None = None,
    ) -> list[ProviderModelRecord]:
        ts = refreshed_at if refreshed_at is not None else getattr(self, "_now", lambda: datetime.now(UTC))()
        normalized_provider = _provider(provider)
        if normalized_provider == "nvidia":
            return self._normalize_nvidia(raw_payload, ts)
        normalizer = _NORMALIZERS.get(normalized_provider, _normalize_openai)
        if isinstance(raw_payload, Mapping):
            raw_data = raw_payload.get("data")
            items = raw_data if isinstance(raw_data, list) else []
        elif isinstance(raw_payload, list):
            items = raw_payload
        else:
            items = []
        normalized = (normalizer(dict(item), ts) for item in items if isinstance(item, Mapping))
        return [record for record in normalized if record is not None]

    def _normalize_nvidia(
        self,
        raw_payload: object,
        refreshed_at: datetime | None = None,
    ) -> list[ProviderModelRecord]:
        ts = refreshed_at if refreshed_at is not None else getattr(self, "_now", lambda: datetime.now(UTC))()
        if isinstance(raw_payload, Mapping):
            raw_data = raw_payload.get("data")
            items = raw_data if isinstance(raw_data, list) else []
        elif isinstance(raw_payload, list):
            items = raw_payload
        else:
            items = []
        records: list[ProviderModelRecord] = []
        for item in items:
            if not isinstance(item, Mapping):
                continue
            records.append(_normalize_nvidia(dict(item), ts))
        return records

    def _auto_refresh_lock(self, key: tuple[str, str]) -> threading.Lock:
        with self._auto_refresh_locks_guard:
            lock = self._auto_refresh_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._auto_refresh_locks[key] = lock
            return lock

    def _try_auto_refresh(self, context: ProviderCatalogContext, normalized_provider: str) -> bool:
        key = (context.user_id, normalized_provider)
        if time.monotonic() < self._auto_refresh_backoff.get(key, 0.0):
            return False
        with self._auto_refresh_lock(key):
            if time.monotonic() < self._auto_refresh_backoff.get(key, 0.0):
                return False
            current = self._repository.list(context, normalized_provider, False)
            if normalized_provider == "anthropic":
                if len(current) >= 5:
                    return True
            elif normalized_provider == "google-antigravity":
                if current and not _antigravity_catalog_is_stale(current):
                    return True
            elif normalized_provider == "openai-codex":
                if current and not _codex_modalities_are_stale(current):
                    return True
            elif current:
                return True
            try:
                self.refresh(context, normalized_provider)
                self._auto_refresh_backoff.pop(key, None)
                refreshed = self._repository.list(context, normalized_provider, False)
                if (
                    normalized_provider == "google-antigravity"
                    and (not refreshed or _antigravity_catalog_is_stale(refreshed))
                ) or (
                    normalized_provider == "openai-codex"
                    and (not refreshed or _codex_modalities_are_stale(refreshed))
                ):
                    self._auto_refresh_backoff[key] = time.monotonic() + AUTO_REFRESH_BACKOFF_SECONDS
                return True
            except Exception:
                self._auto_refresh_backoff[key] = time.monotonic() + AUTO_REFRESH_BACKOFF_SECONDS
                return False

    def list(self, context: ProviderCatalogContext, provider: str, favorites_only: bool = False) -> list[ProviderModelRecord]:
        normalized_provider = _provider(provider)
        if normalized_provider == "google-antigravity":
            credential = self._repository.credential(context, normalized_provider)
            if not isinstance(credential, Mapping) or credential.get("enabled") is not True or not credential.get("risk_acknowledged_at"):
                return []
        items = self._repository.list(context, normalized_provider, favorites_only)
        if normalized_provider == "anthropic" and (not items or (not favorites_only and len(items) < 5)):
            credential = self._repository.credential(context, normalized_provider)
            if isinstance(credential, Mapping) and credential.get("enabled") is True and is_claude_cli_bridge_url(str(credential.get("base_url") or "")):
                if self._try_auto_refresh(context, normalized_provider):
                    items = self._repository.list(context, normalized_provider, favorites_only)
        if normalized_provider == "google-antigravity" and items and _antigravity_catalog_is_stale(items):
            # A catalog stored before Orin knew these models' modalities or real
            # agy context windows (e.g. 1M -> 256k/128k) must be refreshed in place.
            if self._try_auto_refresh(context, normalized_provider):
                items = self._repository.list(context, normalized_provider, favorites_only)
                if items and _antigravity_catalog_is_stale(items):
                    self._auto_refresh_backoff[(context.user_id, normalized_provider)] = (
                        time.monotonic() + AUTO_REFRESH_BACKOFF_SECONDS
                    )
        if normalized_provider == "openai-codex" and items and _codex_modalities_are_stale(items):
            if self._try_auto_refresh(context, normalized_provider):
                items = self._repository.list(context, normalized_provider, favorites_only)
                if items and _codex_modalities_are_stale(items):
                    self._auto_refresh_backoff[(context.user_id, normalized_provider)] = (
                        time.monotonic() + AUTO_REFRESH_BACKOFF_SECONDS
                    )
        if normalized_provider in {"openai-codex", "google-antigravity"} and not items and not favorites_only:
            credential = self._repository.credential(context, normalized_provider)
            if isinstance(credential, Mapping) and credential.get("enabled") is True:
                if self._try_auto_refresh(context, normalized_provider):
                    items = self._repository.list(context, normalized_provider, favorites_only)
        if normalized_provider == "opencode" and not items and not favorites_only:
            credential = self._repository.credential(context, normalized_provider)
            if isinstance(credential, Mapping) and credential.get("enabled") is True:
                raw_base = str(credential.get("base_url") or "")
                has_key = bool(str(credential.get("api_key") or "").strip())
                if (not raw_base and not has_key) or not is_opencode_cloud(raw_base or DEFAULT_OPENCODE_LOCAL_BASE_URL):
                    if self._try_auto_refresh(context, normalized_provider):
                        items = self._repository.list(context, normalized_provider, favorites_only)
        return self._enrich_effort_levels(items)

    @staticmethod
    def _enrich_effort_levels(items: list[ProviderModelRecord]) -> list[ProviderModelRecord]:
        from agentos.agentic.effort_levels import levels_for

        enriched: list[ProviderModelRecord] = []
        for item in items:
            if "text" not in item.output_modalities:
                enriched.append(item)
                continue
            if item.supported_efforts:
                if item.default_effort is not None:
                    enriched.append(item)
                else:
                    default_eff = "medium" if "medium" in item.supported_efforts else item.supported_efforts[0]
                    enriched.append(replace(item, default_effort=default_eff))
                continue
            info = levels_for(item.provider, item.model_id, item.capabilities)
            if info.levels != item.supported_efforts or info.default != item.default_effort:
                enriched.append(replace(item, supported_efforts=info.levels, default_effort=info.default))
            else:
                enriched.append(item)
        return enriched

    def favorite(self, context: ProviderCatalogContext, provider: str, model_id: str, favorite: bool) -> ProviderModelRecord:
        if not isinstance(model_id, str) or not model_id.strip():
            raise LookupError("model_id is required")
        return self._repository.set_favorite(context, _provider(provider), model_id, favorite)

    def add_custom(
        self,
        context: ProviderCatalogContext,
        provider: str,
        model_id: str,
        display_name: str | None = None,
        output_modalities: Sequence[str] | None = None,
    ) -> ProviderModelRecord:
        normalized_provider = _provider(provider)
        normalized_id = _bounded_text(model_id, "model_id", 512)
        normalized_name = _bounded_text(display_name, "display_name", 512) if display_name is not None else normalized_id
        explicit: list[str] = []
        if output_modalities is not None:
            if isinstance(output_modalities, str) or not isinstance(output_modalities, Sequence):
                raise ValueError("output_modalities must be a sequence of valid modalities")
            for item in output_modalities:
                norm = str(item or "").strip().lower()
                if norm not in VALID_OUTPUT_MODALITIES:
                    raise ValueError(f"output_modalities contains unsupported modality: {item!r}")
                if norm not in explicit:
                    explicit.append(norm)
        resolved_output = tuple(explicit) if explicit else infer_output_modalities(normalized_id)
        resolved_input: tuple[str, ...] = ("text",)
        capabilities: tuple[str, ...] = ()
        context_window: int | None = None
        if is_custom_provider(normalized_provider):
            resolved_input, capabilities = _custom_traits(normalized_id, {})
            context_window = context_window_from_id(normalized_id)
        elif normalized_provider == "google-antigravity":
            from agentos.providers.antigravity_cli.catalog import antigravity_input_modalities

            resolved_input = antigravity_input_modalities(normalized_id)
        elif normalized_provider == "openai-codex":
            from agentos.providers.codex_cli.catalog import codex_input_modalities

            resolved_input = codex_input_modalities(normalized_id)
        return self._repository.add_custom(
            context,
            normalized_provider,
            ProviderModelRecord(
                provider=normalized_provider, model_id=normalized_id, display_name=normalized_name,
                context_window=context_window, capabilities=capabilities, input_modalities=resolved_input, output_modalities=resolved_output,
                pricing=None, refreshed_at=self._now(), is_custom=True,
            ),
        )

    def remove_custom(self, context: ProviderCatalogContext, provider: str, model_id: str) -> None:
        if not isinstance(model_id, str) or not model_id.strip():
            raise LookupError("model_id is required")
        self._repository.remove_custom(context, _provider(provider), model_id.strip())


def _antigravity_modalities_are_stale(items: Sequence[ProviderModelRecord]) -> bool:
    """True when a stored Antigravity row's input modalities lag the current catalog."""
    from agentos.providers.antigravity_cli.catalog import antigravity_input_modalities

    # A refresh never rewrites a custom row, so a custom row must not count:
    # it would ask for a refresh on every listing.
    return any(
        set(antigravity_input_modalities(item.model_id)) - set(item.input_modalities)
        for item in items
        if not item.is_custom and "text" in item.output_modalities
    )


def _antigravity_catalog_is_stale(items: Sequence[ProviderModelRecord]) -> bool:
    """True when stored Antigravity rows lag current modalities or measured context windows."""
    if _antigravity_modalities_are_stale(items):
        return True
    from agentos.providers.antigravity_cli.catalog import context_window_for

    return any(
        item.context_window != context_window_for(item.model_id)
        for item in items
        if not item.is_custom and "text" in item.output_modalities
    )


def _codex_modalities_are_stale(items: Sequence[ProviderModelRecord]) -> bool:
    """True when stored Codex rows have legacy text-only modalities instead of the current catalog."""
    from agentos.providers.codex_cli.catalog import CODEX_IMAGE_MODEL_ID, FALLBACK_CODEX_MODELS

    known_multimodal_slugs = frozenset(
        m.id for m in FALLBACK_CODEX_MODELS if "image" in (m.input_modalities or ())
    )
    # A refresh never rewrites a custom row, so a custom row must not count:
    # it would ask for a refresh on every listing.
    chat_items = [
        item
        for item in items
        if not item.is_custom
        and "text" in item.output_modalities
        and item.model_id != CODEX_IMAGE_MODEL_ID
    ]
    if not chat_items:
        return False
    if any(
        item.model_id in known_multimodal_slugs and "image" not in item.input_modalities
        for item in chat_items
    ):
        return True
    return not any("image" in item.input_modalities for item in chat_items)


def _provider(value: str) -> str:
    normalized = value.strip().lower()
    if normalized not in {
        "openai",
        "anthropic",
        "openrouter",
        "opencode",
        "omniroute",
        "ollama",
        "nvidia",
        "openai-codex",
        "google-antigravity",
    } and not is_custom_provider(normalized):
        raise ProviderCatalogUnavailable("unsupported provider")
    return normalized


# OpenRouter names its text-to-speech output "speech"; the rest of Orin calls it audio.
_OPENROUTER_OUTPUT_ALIASES = {"speech": "audio"}


def _normalize_openrouter(raw: dict[str, object], refreshed_at: datetime) -> ProviderModelRecord | None:
    model_id = _text(raw.get("id"))
    if model_id is None:
        raise ProviderCatalogUnavailable("provider returned an invalid model")
    display_name = _text(raw.get("name")) or model_id
    architecture = raw.get("architecture") if isinstance(raw.get("architecture"), dict) else {}
    raw_outputs = _modalities(architecture.get("output_modalities"))
    outputs = tuple(dict.fromkeys(_OPENROUTER_OUTPUT_ALIASES.get(item.lower(), item.lower()) for item in raw_outputs))
    # Embeddings, rerankers, classifiers and transcription models can neither
    # chat nor back a media tool, so they would only clutter the catalog.
    if outputs and not any(item in VALID_OUTPUT_MODALITIES for item in outputs):
        return None
    pricing = raw.get("pricing") if isinstance(raw.get("pricing"), dict) else {}
    context_window = raw.get("context_length")
    if isinstance(context_window, bool) or not isinstance(context_window, int) or context_window < 1:
        context_window = None
    return ProviderModelRecord(
        provider="openrouter",
        model_id=model_id,
        display_name=display_name,
        context_window=context_window,
        capabilities=tuple(sorted({_text(value) for value in _list(raw.get("supported_parameters")) if _text(value)})),
        input_modalities=_modalities(architecture.get("input_modalities")),
        output_modalities=infer_output_modalities(model_id, outputs),
        pricing=_pricing(pricing),
        refreshed_at=refreshed_at,
    )


def _normalize_opencode(raw: dict[str, object], refreshed_at: datetime) -> ProviderModelRecord:
    model_id = _text(raw.get("id"))
    if model_id is None:
        raise ProviderCatalogUnavailable("provider returned an invalid model")
    display_name = _text(raw.get("name")) or model_id
    architecture = raw.get("architecture") if isinstance(raw.get("architecture"), dict) else {}
    pricing = raw.get("pricing") if isinstance(raw.get("pricing"), dict) else {}
    context_window = raw.get("context_length")
    if isinstance(context_window, bool) or not isinstance(context_window, int) or context_window < 1:
        context_window = None
    input_modalities = _modalities(raw.get("input_modalities")) or _modalities(architecture.get("input_modalities")) or ("text",)
    output_modalities = _modalities(raw.get("output_modalities")) or _modalities(architecture.get("output_modalities"))
    return ProviderModelRecord(
        provider="opencode",
        model_id=model_id,
        display_name=display_name,
        context_window=context_window,
        capabilities=tuple(sorted({_text(value) for value in _list(raw.get("supported_parameters")) if _text(value)})),
        input_modalities=input_modalities,
        output_modalities=infer_output_modalities(model_id, output_modalities),
        pricing=_pricing(pricing),
        refreshed_at=refreshed_at,
    )


def _normalize_openai(raw: dict[str, object], refreshed_at: datetime) -> ProviderModelRecord:
    model_id = _text(raw.get("id"))
    if model_id is None:
        raise ProviderCatalogUnavailable("provider returned an invalid model")
    return ProviderModelRecord(
        provider="openai",
        model_id=model_id,
        display_name=_text(raw.get("name")) or model_id,
        context_window=None,
        capabilities=(),
        input_modalities=("text",),
        output_modalities=infer_output_modalities(model_id),
        pricing=None,
        refreshed_at=refreshed_at,
    )


def _normalize_anthropic(raw: dict[str, object], refreshed_at: datetime) -> ProviderModelRecord:
    model_id = _text(raw.get("id"))
    if model_id is None:
        raise ProviderCatalogUnavailable("provider returned an invalid model")
    capabilities = raw.get("capabilities") if isinstance(raw.get("capabilities"), Mapping) else {}
    capability_names = tuple(sorted(
        str(name) for name, value in capabilities.items()
        if isinstance(value, Mapping) and value.get("supported") is True
    ))
    max_input_tokens = raw.get("max_input_tokens")
    context_window = max_input_tokens if isinstance(max_input_tokens, int) and not isinstance(max_input_tokens, bool) and max_input_tokens > 0 else None
    input_modalities = ("text", "image") if "image_input" in capability_names else ("text",)
    pricing = raw.get("pricing") if isinstance(raw.get("pricing"), dict) else None
    return ProviderModelRecord(
        provider="anthropic",
        model_id=model_id,
        display_name=_text(raw.get("display_name")) or model_id,
        context_window=context_window,
        capabilities=capability_names,
        input_modalities=input_modalities,
        output_modalities=infer_output_modalities(model_id),
        pricing=_pricing(pricing) if pricing is not None else None,
        refreshed_at=refreshed_at,
    )


def _normalize_omniroute(raw: dict[str, object], refreshed_at: datetime) -> ProviderModelRecord:
    model_id = _text(raw.get("id"))
    if model_id is None:
        raise ProviderCatalogUnavailable("provider returned an invalid model")
    context_window = raw.get("context_length")
    if isinstance(context_window, bool) or not isinstance(context_window, int) or context_window < 1:
        context_window = None
    route_kind = raw.get("route_kind")
    return ProviderModelRecord(
        provider="omniroute",
        model_id=model_id,
        display_name=_text(raw.get("name")) or model_id,
        context_window=context_window,
        capabilities=tuple(sorted({_text(value) for value in _list(raw.get("supported_parameters")) if _text(value)})),
        input_modalities=_modalities(raw.get("input_modalities")),
        output_modalities=infer_output_modalities(model_id, _modalities(raw.get("output_modalities"))),
        pricing=None,
        refreshed_at=refreshed_at,
        route_kind="auto" if route_kind == "auto" else "model",
    )


def _normalize_ollama(raw: dict[str, object], refreshed_at: datetime) -> ProviderModelRecord:
    model_id = _text(raw.get("id"))
    if model_id is None:
        raise ProviderCatalogUnavailable("provider returned an invalid model")
    capabilities = tuple(sorted({_text(value) for value in _list(raw.get("capabilities")) if _text(value)}))
    context_window = raw.get("context_length")
    if isinstance(context_window, bool) or not isinstance(context_window, int) or context_window < 1:
        context_window = None
    return ProviderModelRecord(
        provider="ollama",
        model_id=model_id,
        display_name=_text(raw.get("name")) or model_id,
        context_window=context_window,
        capabilities=capabilities,
        # Ollama reports vision as a capability rather than as a modality list.
        input_modalities=("text", "image") if "vision" in capabilities else ("text",),
        output_modalities=infer_output_modalities(model_id),
        # Local inference is free, and the hosted API publishes no per-token price.
        pricing=None,
        refreshed_at=refreshed_at,
    )


_NVIDIA_THINKING_MARKERS = ("deepseek-r1", "qwq", "thinking", "nemotron-ultra", "reasoning")
_NVIDIA_VISION_MARKERS = ("vision", "vl", "vlm", "pixtral", "cosmos", "neva", "paligemma")


def _normalize_nvidia(raw: dict[str, object], refreshed_at: datetime) -> ProviderModelRecord:
    model_id = _text(raw.get("id"))
    if model_id is None:
        raise ProviderCatalogUnavailable("provider returned an invalid model")
    display_name = _text(raw.get("name")) or model_id
    context_window = raw.get("context_length") or raw.get("max_model_len") or raw.get("context_window")
    if isinstance(context_window, bool) or not isinstance(context_window, int) or context_window < 1:
        context_window = None
    lower_id = model_id.lower()
    raw_caps = {
        str(val).strip().lower()
        for val in (*_list(raw.get("supported_parameters")), *_list(raw.get("capabilities")))
        if _text(val)
    }
    caps: set[str] = {"tools"} | raw_caps
    if any(marker in lower_id for marker in _NVIDIA_THINKING_MARKERS):
        caps.add("reasoning")
    is_vision = any(marker in lower_id for marker in _NVIDIA_VISION_MARKERS) or "vision" in raw_caps
    if is_vision:
        caps.add("vision")
    explicit_inputs = _modalities(raw.get("input_modalities"))
    if explicit_inputs:
        input_modalities = explicit_inputs if not is_vision or "image" in explicit_inputs else (*explicit_inputs, "image")
    else:
        input_modalities = ("text", "image") if is_vision else ("text",)
    pricing = raw.get("pricing") if isinstance(raw.get("pricing"), dict) else {}
    return ProviderModelRecord(
        provider="nvidia",
        model_id=model_id,
        display_name=display_name,
        context_window=context_window,
        capabilities=tuple(sorted(caps)),
        input_modalities=input_modalities,
        output_modalities=infer_output_modalities(model_id, _modalities(raw.get("output_modalities"))),
        pricing=_pricing(pricing),
        refreshed_at=refreshed_at,
    )


# A bare ``/v1/models`` says nothing about what a model can do, so the well-known
# families are read from the id. A server that does declare it always wins.
_CUSTOM_VISION_RE = re.compile(
    r"(?:^|[/._:-])(?:vl|vlm|vision|llava|pixtral|internvl|minicpm-v|gpt-4o|gpt-4\.1|gpt-5|gpt-6|claude|gemini|gemma-?3|llama-?4)"
    r"|\dvl(?:$|[._:-])",
    re.IGNORECASE,
)
_CUSTOM_REASONING_RE = re.compile(
    r"deepseek-r1|deepseek-reasoner|qwq|thinking|reasoning|gpt-oss|magistral|(?:^|/)(?:o[1-9](?:$|-)|gpt-[5-9])",
    re.IGNORECASE,
)
# Neither can chat nor back a media tool, so they would only clutter the picker.
_CUSTOM_NON_CHAT_RE = re.compile(r"(?:^|[/._:-])(?:text-embedding|embed|embedding|embeddings|rerank|reranker)(?:$|[/._:-])", re.IGNORECASE)
_CUSTOM_WINDOW_KEYS = ("context_length", "max_model_len", "context_window", "max_context_length", "n_ctx")


def _custom_traits(model_id: str, raw: Mapping[str, object]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(input modalities, capabilities) of a custom provider's model."""
    declared_caps = raw.get("capabilities")
    names = (
        [name for name, value in declared_caps.items() if value is True or (isinstance(value, Mapping) and value.get("supported") is True)]
        if isinstance(declared_caps, Mapping)
        else _list(declared_caps)
    )
    caps = {str(name).strip().lower() for name in (*_list(raw.get("supported_parameters")), *names) if _text(name)} | {"tools"}
    architecture = raw.get("architecture") if isinstance(raw.get("architecture"), Mapping) else {}
    inputs = _modalities(raw.get("input_modalities")) or _modalities(architecture.get("input_modalities"))
    if _CUSTOM_REASONING_RE.search(model_id):
        caps.add("reasoning")
    if "image" in inputs or "vision" in caps or (not inputs and _CUSTOM_VISION_RE.search(model_id)):
        caps.add("vision")
        inputs = tuple(dict.fromkeys(("text", *inputs, "image")))
    return inputs or ("text",), tuple(sorted(caps))


def _normalize_custom(provider: str, raw: Mapping[str, object], refreshed_at: datetime) -> ProviderModelRecord | None:
    model_id = _text(raw.get("id"))
    if model_id is None or len(model_id) > 512 or _CUSTOM_NON_CHAT_RE.search(model_id):
        return None
    meta = raw.get("meta") if isinstance(raw.get("meta"), Mapping) else {}
    context_window = next(
        (
            value
            for source in (raw, meta)
            for key in _CUSTOM_WINDOW_KEYS
            if isinstance(value := source.get(key), int) and not isinstance(value, bool) and value > 0
        ),
        None,
    )
    inputs, capabilities = _custom_traits(model_id, raw)
    architecture = raw.get("architecture") if isinstance(raw.get("architecture"), Mapping) else {}
    outputs = _modalities(raw.get("output_modalities")) or _modalities(architecture.get("output_modalities"))
    pricing = raw.get("pricing") if isinstance(raw.get("pricing"), Mapping) else {}
    return ProviderModelRecord(
        provider=provider,
        model_id=model_id,
        display_name=(_text(raw.get("display_name")) or _text(raw.get("name")) or model_id)[:512],
        context_window=context_window,
        capabilities=capabilities,
        input_modalities=inputs,
        output_modalities=infer_output_modalities(model_id, outputs),
        pricing=_pricing(pricing),
        refreshed_at=refreshed_at,
    )


def _list(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _bounded_text(value: object, name: str, maximum: int) -> str:
    text = _text(value)
    if text is None or len(text) > maximum:
        raise ValueError(f"{name} must be a bounded non-blank string")
    return text


def _modalities(value: object) -> tuple[str, ...]:
    values: list[str] = []
    for item in _list(value):
        normalized = _text(item)
        if normalized is not None and normalized not in values:
            values.append(normalized)
    return tuple(values)


def _pricing(raw: Mapping[str, object]) -> PricingSummary | None:
    input_price = _per_million(raw.get("prompt"))
    output_price = _per_million(raw.get("completion"))
    return PricingSummary(input_price, output_price) if input_price is not None or output_price is not None else None


def _per_million(value: object) -> str | None:
    if not isinstance(value, (str, int, float, Decimal)) or isinstance(value, bool):
        return None
    try:
        converted = Decimal(str(value)) * Decimal(1_000_000)
    except (InvalidOperation, ValueError):
        return None
    if converted < 0:
        return None
    return format(converted.normalize(), "f").rstrip("0").rstrip(".") or "0"


_NORMALIZERS = {
    "anthropic": _normalize_anthropic,
    "openrouter": _normalize_openrouter,
    "opencode": _normalize_opencode,
    "openai": _normalize_openai,
    "omniroute": _normalize_omniroute,
    "ollama": _normalize_ollama,
    "nvidia": _normalize_nvidia,
}
