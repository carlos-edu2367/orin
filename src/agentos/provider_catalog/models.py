from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime


def _required(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-blank string")


@dataclass(frozen=True, slots=True)
class ProviderCatalogContext:
    user_id: str
    purpose: str

    def __post_init__(self) -> None:
        _required(self.user_id, "user_id")
        _required(self.purpose, "purpose")


@dataclass(frozen=True, slots=True)
class PricingSummary:
    input_per_million: str | None = None
    output_per_million: str | None = None


@dataclass(frozen=True, slots=True)
class ProviderModelRecord:
    provider: str
    model_id: str
    display_name: str
    context_window: int | None
    capabilities: tuple[str, ...]
    input_modalities: tuple[str, ...]
    output_modalities: tuple[str, ...]
    pricing: PricingSummary | None
    refreshed_at: datetime
    is_favorite: bool = False
    # ``/v1/models`` is intentionally OpenAI-compatible.  OmniRoute documents
    # its dynamic ``auto/*`` routes, but does not promise a combo discriminator
    # for arbitrary user-defined combo IDs, so unknown IDs remain ``model``.
    route_kind: str = "model"
    # Entered by the owner instead of discovered from the provider catalog.
    is_custom: bool = False
    supported_efforts: tuple[str, ...] = ()
    default_effort: str | None = None

    def __post_init__(self) -> None:
        for name, value in (("provider", self.provider), ("model_id", self.model_id), ("display_name", self.display_name)):
            _required(value, name)
        if self.context_window is not None and self.context_window < 1:
            raise ValueError("context_window must be positive when present")
        if self.refreshed_at.tzinfo is None or self.refreshed_at.utcoffset() is None:
            raise ValueError("refreshed_at must be timezone-aware")
        if self.route_kind not in {"model", "auto"}:
            raise ValueError("route_kind must be model or auto")

    @property
    def supports_thinking(self) -> bool:
        return "reasoning" in self.capabilities or "thinking" in self.capabilities

    @property
    def supports_vision(self) -> bool:
        return "image" in self.input_modalities or "vision" in self.capabilities

    @property
    def supports_tools(self) -> bool:
        return "tools" in self.capabilities or "tool_choice" in self.capabilities


@dataclass(frozen=True, slots=True)
class RefreshReceipt:
    refreshed_at: datetime
    count: int

    def __post_init__(self) -> None:
        if self.count < 0:
            raise ValueError("count cannot be negative")


# Providers whose endpoint the user configures rather than the code, and which
# are therefore reachable without a credential of their own. Defined once
# because the catalog service, the credential adapter, the chat worker and the
# gateway all branch on them; Ollama and OpenCode narrow the second set at
# runtime, since only their local mode is keyless.
PROVIDERS_WITH_BASE_URL = frozenset({"omniroute", "ollama", "opencode", "nvidia", "anthropic"})
PROVIDERS_WITH_OPTIONAL_KEY = frozenset({"omniroute", "ollama", "opencode", "nvidia", "anthropic"})
SUBSCRIPTION_CLI_PROVIDERS = frozenset({"openai-codex", "google-antigravity"})

# OpenAI-compatible APIs the person registers. The ids are open-ended, so they
# are recognized by shape; 32 characters is the size of every provider column.
CUSTOM_PROVIDER_PREFIX = "custom-"
_CUSTOM_PROVIDER_RE = re.compile(r"custom-[a-z0-9](?:[a-z0-9-]{0,23}[a-z0-9])?")


def is_custom_provider(provider: object) -> bool:
    return isinstance(provider, str) and _CUSTOM_PROVIDER_RE.fullmatch(provider) is not None


def accepts_base_url(provider: str) -> bool:
    return provider in PROVIDERS_WITH_BASE_URL or is_custom_provider(provider)


def key_is_optional(provider: str) -> bool:
    return provider in PROVIDERS_WITH_OPTIONAL_KEY or is_custom_provider(provider)
