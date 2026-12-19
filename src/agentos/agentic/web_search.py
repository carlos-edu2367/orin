"""Web search for the conversational agent.

``fetch_url`` can only read an address the agent already knows. This module is
the discovery half: a small, injectable client whose response is projected into
bounded values before anything reaches the model. The API key travels in a
header and is never part of a URL, a result or an activity payload.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import os
from typing import Any, Callable, Mapping, Protocol, runtime_checkable

import httpx
import sqlalchemy as sa
from sqlalchemy.engine import Engine

from agentos.persistence.postgres.schema import web_search_settings
from agentos.persistence.provider_secrets import ProviderSecretCipher
from .agent_tools import AgentToolError, _public_url
from .metasearch import NativeMetasearchClient, SearxngSearchClient


SEARCH_TIMEOUT_SECONDS = 15
MAX_SEARCH_RESULTS = 10
MAX_TITLE_CHARS = 200
MAX_SNIPPET_CHARS = 400
API_KEY_VARIABLE = "AGENTOS_SEARCH_API_KEY"
ENDPOINT_VARIABLE = "AGENTOS_SEARCH_ENDPOINT"
SEARXNG_URL_VARIABLE = "AGENTOS_SEARXNG_URL"
DEFAULT_ENDPOINT = "https://api.search.brave.com/res/v1/web/search"
NATIVE_PROVIDER = "native"
SEARXNG_PROVIDER = "searxng"
BRAVE_PROVIDER = "brave"
DEFAULT_PROVIDER = NATIVE_PROVIDER


@dataclass(frozen=True, slots=True)
class SearchResult:
    title: str
    url: str
    snippet: str


@runtime_checkable
class SearchClient(Protocol):
    """Protocol satisfied by any web search provider adapter."""

    def search(self, query: str, *, limit: int = 5) -> list[SearchResult]:
        ...


class BraveSearchClient:
    """Brave Search API adapter; any provider with the same shape can replace it."""

    def __init__(self, api_key: str, client: httpx.Client | None = None, *, endpoint: str = DEFAULT_ENDPOINT) -> None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("api_key must be a non-blank string")
        self._api_key = api_key
        self._endpoint = _public_url(endpoint)
        self._client = client or httpx.Client(timeout=SEARCH_TIMEOUT_SECONDS)
        self._owns_client = client is None

    def search(self, query: str, *, limit: int = 5) -> list[SearchResult]:
        bounded = max(1, min(int(limit), MAX_SEARCH_RESULTS))
        response = self._client.get(
            self._endpoint,
            params={"q": str(query)[:400], "count": bounded},
            headers={"x-subscription-token": self._api_key, "accept": "application/json"},
        )
        response.raise_for_status()
        try:
            body = response.json()
        except (TypeError, ValueError):
            return []
        return [
            SearchResult(
                self.redact_text(result.title),
                self.redact_text(result.url),
                self.redact_text(result.snippet),
            )
            for result in self._project(body, bounded)
        ]

    @staticmethod
    def _project(body: Any, limit: int) -> list[SearchResult]:
        web = body.get("web") if isinstance(body, Mapping) else None
        entries = web.get("results") if isinstance(web, Mapping) else None
        if not isinstance(entries, list):
            return []
        results: list[SearchResult] = []
        for item in entries[:limit]:
            if not isinstance(item, Mapping):
                continue
            url = str(item.get("url") or "")
            try:
                url = _public_url(url)
            except AgentToolError:
                continue
            results.append(SearchResult(
                str(item.get("title") or url)[:MAX_TITLE_CHARS],
                url,
                str(item.get("description") or "")[:MAX_SNIPPET_CHARS],
            ))
        return results

    def redact_text(self, value: object) -> str:
        return str(value).replace(self._api_key, "[REDACTED]")

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


def _build_native_client(api_key: str = "", *, endpoint: str = "") -> NativeMetasearchClient:
    searxng_url = (api_key or "").strip() or (endpoint if endpoint and endpoint != DEFAULT_ENDPOINT else "")
    return NativeMetasearchClient(searxng_url=searxng_url or None)


def _build_searxng_client(base_url: str, *, endpoint: str = "") -> SearxngSearchClient:
    target = (base_url or "").strip() or (endpoint if endpoint and endpoint != DEFAULT_ENDPOINT else "")
    return SearxngSearchClient(target)


SEARCH_PROVIDERS: dict[str, Callable[..., SearchClient]] = {
    NATIVE_PROVIDER: _build_native_client,
    SEARXNG_PROVIDER: _build_searxng_client,
    BRAVE_PROVIDER: BraveSearchClient,
}


def _env_api_key(env: Mapping[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    return str(source.get(API_KEY_VARIABLE, "") or "").strip()


def _env_endpoint(env: Mapping[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    return str(source.get(ENDPOINT_VARIABLE, "") or "").strip() or DEFAULT_ENDPOINT


def _env_searxng_url(env: Mapping[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    return str(source.get(SEARXNG_URL_VARIABLE, "") or "").strip()


def _resolve_cipher(cipher: ProviderSecretCipher | None = None) -> ProviderSecretCipher:
    if cipher is not None:
        return cipher
    return ProviderSecretCipher.from_environment(required=True)


class PostgresWebSearchSettingsStore:
    """User-scoped web search configuration backed by encrypted vault storage."""

    def __init__(self, engine: Engine, *, cipher: ProviderSecretCipher | None = None) -> None:
        self._engine = engine
        self._cipher = cipher

    def _get_cipher(self) -> ProviderSecretCipher:
        return _resolve_cipher(self._cipher)

    def _read_row(self, user_id: str) -> Mapping[str, Any] | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                sa.select(web_search_settings).where(web_search_settings.c.user_id == str(user_id))
            ).mappings().first()
            return dict(row) if row is not None else None

    def get_status(self, user_id: str, *, env: Mapping[str, str] | None = None) -> dict[str, Any]:
        row = self._read_row(user_id)
        has_brave_env = bool(_env_api_key(env))
        has_searxng_env = bool(_env_searxng_url(env))
        available = sorted(SEARCH_PROVIDERS.keys())
        if row is None:
            if has_brave_env:
                default_prov = BRAVE_PROVIDER
                has_env = True
            elif has_searxng_env:
                default_prov = SEARXNG_PROVIDER
                has_env = True
            else:
                default_prov = NATIVE_PROVIDER
                has_env = False
            return {
                "provider": default_prov,
                "enabled": True,
                "has_stored_key": False,
                "has_env_fallback": has_env,
                "effective_active": True,
                "available_providers": available,
            }
        provider = str(row.get("provider") or DEFAULT_PROVIDER).strip().lower()
        enabled = bool(row.get("enabled", False))
        has_stored = bool(row.get("api_key_ciphertext"))
        if provider == NATIVE_PROVIDER:
            has_env = False
            effective_active = enabled
        elif provider == SEARXNG_PROVIDER:
            has_env = has_searxng_env
            effective_active = enabled and (has_stored or has_searxng_env)
        else:
            has_env = has_brave_env
            # Effective activation: honor explicit enabled=False persisted by user over env fallback.
            effective_active = enabled and (has_stored or has_brave_env)
        return {
            "provider": provider,
            "enabled": enabled,
            "has_stored_key": has_stored,
            "has_env_fallback": has_env,
            "effective_active": effective_active,
            "available_providers": available,
        }

    def save(
        self,
        user_id: str,
        *,
        provider: str = DEFAULT_PROVIDER,
        enabled: bool = False,
        api_key: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        clean_provider = str(provider or DEFAULT_PROVIDER).strip().lower()
        if clean_provider not in SEARCH_PROVIDERS:
            supported = ", ".join(sorted(SEARCH_PROVIDERS.keys()))
            raise ValueError(f"unsupported web search provider '{clean_provider}'; expected one of: {supported}")
        now = datetime.now(UTC)
        clean_user = str(user_id)
        existing = self._read_row(clean_user)
        ciphertext: str | None = existing.get("api_key_ciphertext") if existing is not None else None
        if api_key is not None:
            stripped = api_key.strip()
            if not stripped:
                raise ValueError("api_key must not be blank")
            ciphertext = self._get_cipher().for_user(clean_user).encrypt(stripped)
        with self._engine.begin() as conn:
            if existing is None:
                conn.execute(
                    sa.insert(web_search_settings).values(
                        user_id=clean_user,
                        provider=clean_provider,
                        enabled=bool(enabled),
                        api_key_ciphertext=ciphertext,
                        updated_at=now,
                    )
                )
            else:
                conn.execute(
                    sa.update(web_search_settings)
                    .where(web_search_settings.c.user_id == clean_user)
                    .values(
                        provider=clean_provider,
                        enabled=bool(enabled),
                        api_key_ciphertext=ciphertext,
                        updated_at=now,
                    )
                )
        return self.get_status(clean_user, env=env)

    def delete_key(self, user_id: str, *, env: Mapping[str, str] | None = None) -> dict[str, Any]:
        clean_user = str(user_id)
        now = datetime.now(UTC)
        existing = self._read_row(clean_user)
        if existing is not None:
            with self._engine.begin() as conn:
                conn.execute(
                    sa.update(web_search_settings)
                    .where(web_search_settings.c.user_id == clean_user)
                    .values(api_key_ciphertext=None, updated_at=now)
                )
        return self.get_status(clean_user, env=env)

    def resolve_credentials(self, user_id: str, *, env: Mapping[str, str] | None = None) -> tuple[str, str] | None:
        row = self._read_row(user_id)
        if row is not None:
            provider = str(row.get("provider") or DEFAULT_PROVIDER).strip().lower()
            enabled = bool(row.get("enabled", False))
            if not enabled:
                # User explicitly saved enabled=False; honor it even when env or native fallback is available.
                return None
            if provider == NATIVE_PROVIDER:
                return NATIVE_PROVIDER, _env_searxng_url(env)
            ciphertext = row.get("api_key_ciphertext")
            if ciphertext and provider in SEARCH_PROVIDERS:
                try:
                    secret = self._get_cipher().for_user(str(user_id)).decrypt(str(ciphertext))
                except ValueError:
                    secret = ""
                if secret.strip():
                    return provider, secret.strip()
            if provider == SEARXNG_PROVIDER:
                sx_url = _env_searxng_url(env)
                return (SEARXNG_PROVIDER, sx_url) if sx_url else None
            env_key = _env_api_key(env)
            if env_key:
                return BRAVE_PROVIDER, env_key
            return None
        env_key = _env_api_key(env)
        if env_key:
            return BRAVE_PROVIDER, env_key
        sx_url = _env_searxng_url(env)
        if sx_url:
            return SEARXNG_PROVIDER, sx_url
        return None


def search_client_from_environment(*, env: Mapping[str, str] | None = None) -> SearchClient | None:
    """Build a client when an external search environment variable is configured."""
    key = _env_api_key(env)
    if key:
        return BraveSearchClient(key, endpoint=_env_endpoint(env))
    sx_url = _env_searxng_url(env)
    if sx_url:
        return SearxngSearchClient(sx_url)
    return None


class _SharedPoolMeteredSearchClient:
    """Wraps a shared-pool SearchClient to enforce and meter fair_use_budget."""

    def __init__(
        self,
        inner: SearchClient,
        *,
        budget_service: Any,
        user_id: str,
        provider: str,
    ) -> None:
        self._inner = inner
        self._budget = budget_service
        self._user_id = str(user_id)
        self._provider = str(provider)

    def search(self, query: str, *, limit: int = 5) -> list[SearchResult]:
        self._budget.check_allowance(self._user_id, provider=self._provider)
        results = self._inner.search(query, limit=limit)
        try:
            self._budget.record_usage(self._user_id, requests=1)
        except Exception:
            pass
        return results

    def redact_text(self, value: object) -> str:
        redactor = getattr(self._inner, "redact_text", None)
        return redactor(value) if callable(redactor) else str(value)

    def close(self) -> None:
        closer = getattr(self._inner, "close", None)
        if callable(closer):
            closer()


def _resolve_shared_pool_search(
    engine: Engine,
    user_id: str,
    *,
    env: Mapping[str, str] | None = None,
    cipher: ProviderSecretCipher | None = None,
) -> tuple[SearchClient | None, bool]:
    """Return ``(client, budget_exhausted)`` for an Instance Shared Pool search key."""
    try:
        from agentos.shared_pool.budget import SharedPoolBudgetService
        from agentos.shared_pool.store import SharedPoolStore

        store = SharedPoolStore(engine, cipher=cipher, cipher_required=False)
        resolved = store.resolve_secret("brave_search", require_enabled=True) or store.resolve_secret(
            "brave", require_enabled=True
        )
        if resolved is None:
            return None, False
        api_key, record = resolved
        if not api_key.strip():
            return None, False
        budget = SharedPoolBudgetService(engine, store=store)
        allowance = budget.check_allowance(str(user_id), provider=record.provider, raise_on_exceeded=False)
        if not allowance.allowed:
            return None, True
        endpoint = (record.base_url or "").strip() or _env_endpoint(env)
        inner = BraveSearchClient(api_key, endpoint=endpoint)
        return (
            _SharedPoolMeteredSearchClient(
                inner,
                budget_service=budget,
                user_id=str(user_id),
                provider=record.provider,
            ),
            False,
        )
    except Exception:
        return None, False


def _shared_pool_search_client(
    engine: Engine,
    user_id: str,
    *,
    env: Mapping[str, str] | None = None,
    cipher: ProviderSecretCipher | None = None,
) -> SearchClient | None:
    client, _exhausted = _resolve_shared_pool_search(engine, user_id, env=env, cipher=cipher)
    return client


def create_search_client_for_user(
    engine: Engine | None,
    user_id: str | None,
    *,
    env: Mapping[str, str] | None = None,
    cipher: ProviderSecretCipher | None = None,
) -> SearchClient | None:
    """Build a web search client from user settings, env config, Shared Pool, or native metasearch.

    - Honors explicit ``enabled=False`` persisted by the user.
    - Uses user-configured Brave/SearXNG/Native settings when saved.
    - Falls back to ``AGENTOS_SEARCH_API_KEY`` / ``AGENTOS_SEARXNG_URL`` or active Instance Shared Pool.
    - Defaults to Orin's built-in open-source ``NativeMetasearchClient`` (no external paid API key
      required) unless the user opted out or exhausted a shared-pool fair-use cap.
    """
    creds: tuple[str, str] | None = None
    has_user_row = False
    explicitly_disabled = False
    if engine is not None and user_id:
        try:
            store = PostgresWebSearchSettingsStore(engine, cipher=cipher)
            row = store._read_row(str(user_id))
            if row is not None:
                has_user_row = True
                if not bool(row.get("enabled", False)):
                    explicitly_disabled = True
            creds = store.resolve_credentials(str(user_id), env=env)
        except sa.exc.SQLAlchemyError:
            creds = None
    if explicitly_disabled:
        return None
    if creds is None:
        if has_user_row:
            # User explicitly chose a keyed provider (e.g. brave/searxng) with no stored/env secret.
            return None
        if engine is None or not user_id:
            env_key = _env_api_key(env)
            if env_key:
                creds = (BRAVE_PROVIDER, env_key)
            else:
                sx_url = _env_searxng_url(env)
                creds = (SEARXNG_PROVIDER, sx_url) if sx_url else (NATIVE_PROVIDER, "")
        else:
            pool_client, budget_exhausted = _resolve_shared_pool_search(
                engine, str(user_id), env=env, cipher=cipher
            )
            if pool_client is not None:
                return pool_client
            if budget_exhausted:
                return None
            return NativeMetasearchClient(searxng_url=_env_searxng_url(env) or None)
    provider, secret_or_url = creds
    factory = SEARCH_PROVIDERS.get(provider)
    if factory is None:
        return None
    return factory(secret_or_url, endpoint=_env_endpoint(env))


__all__ = [
    "API_KEY_VARIABLE",
    "BRAVE_PROVIDER",
    "BraveSearchClient",
    "DEFAULT_ENDPOINT",
    "DEFAULT_PROVIDER",
    "ENDPOINT_VARIABLE",
    "MAX_SEARCH_RESULTS",
    "NATIVE_PROVIDER",
    "NativeMetasearchClient",
    "PostgresWebSearchSettingsStore",
    "SEARXNG_PROVIDER",
    "SEARXNG_URL_VARIABLE",
    "SEARCH_PROVIDERS",
    "SearchClient",
    "SearchResult",
    "SearxngSearchClient",
    "create_search_client_for_user",
    "search_client_from_environment",
]
