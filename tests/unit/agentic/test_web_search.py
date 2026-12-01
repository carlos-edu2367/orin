from __future__ import annotations

import httpx
import pytest

from agentos.agentic.agent_tools import AgentToolError
from agentos.agentic.web_search import BraveSearchClient, SearchResult, search_client_from_environment


def _client(payload: dict, captured: list[httpx.Request] | None = None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured.append(request)
        return httpx.Response(200, json=payload)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_search_maps_the_response_into_bounded_results() -> None:
    payload = {"web": {"results": [
        {"title": "Orin docs", "url": "https://example.test/a", "description": "how it works"},
        {"title": "Other", "url": "https://example.test/b", "description": "more"},
    ]}}

    results = BraveSearchClient("key", _client(payload)).search("orin", limit=1)

    assert results == [SearchResult("Orin docs", "https://example.test/a", "how it works")]


def test_the_api_key_travels_in_the_header_and_never_in_the_query() -> None:
    captured: list[httpx.Request] = []
    BraveSearchClient("secret-key", _client({"web": {"results": []}}, captured)).search("orin")

    assert captured[0].headers["x-subscription-token"] == "secret-key"
    assert "secret-key" not in str(captured[0].url)


def test_a_malformed_response_yields_no_results_instead_of_raising() -> None:
    assert BraveSearchClient("key", _client({"unexpected": True})).search("orin") == []


def test_no_client_is_built_without_a_configured_key(monkeypatch) -> None:
    monkeypatch.delenv("AGENTOS_SEARCH_API_KEY", raising=False)

    assert search_client_from_environment() is None


def test_a_client_is_built_when_the_key_is_present(monkeypatch) -> None:
    monkeypatch.setenv("AGENTOS_SEARCH_API_KEY", "abc")

    assert isinstance(search_client_from_environment(), BraveSearchClient)


@pytest.mark.parametrize("endpoint", [
    "http://127.0.0.1/search",
    "http://localhost/search",
    "http://10.0.0.1/search",
    "http://169.254.169.254/search",
    "http://search.local/search",
])
def test_private_search_endpoints_are_rejected_before_a_request(endpoint: str) -> None:
    with pytest.raises(AgentToolError):
        BraveSearchClient("key", endpoint=endpoint)


def test_non_public_result_urls_are_omitted() -> None:
    payload = {"web": {"results": [
        {"title": "loopback", "url": "http://127.0.0.1/a", "description": "no"},
        {"title": "private", "url": "https://10.0.0.1/a", "description": "no"},
        {"title": "link local", "url": "https://169.254.169.254/a", "description": "no"},
        {"title": "local", "url": "https://intranet.local/a", "description": "no"},
        {"title": "public", "url": "https://example.test/a", "description": "yes"},
    ]}}

    results = BraveSearchClient("key", _client(payload)).search("orin")

    assert results == [SearchResult("public", "https://example.test/a", "yes")]


def test_malformed_json_becomes_no_results() -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"not-json")))

    assert BraveSearchClient("key", client).search("orin") == []


def test_search_client_protocol_and_user_vault_resolution(tmp_path) -> None:
    import sqlalchemy as sa
    from agentos.agentic.web_search import (
        PostgresWebSearchSettingsStore,
        SEARCH_PROVIDERS,
        SearchClient,
        create_search_client_for_user,
    )
    from agentos.persistence.postgres.schema import metadata, web_search_settings
    from agentos.persistence.provider_secrets import ProviderSecretCipher

    engine = sa.create_engine(f"sqlite:///{(tmp_path / 'ws.db').as_posix()}", future=True)
    metadata.create_all(engine)
    cipher = ProviderSecretCipher("test-master-key-for-web-search")
    store = PostgresWebSearchSettingsStore(engine, cipher=cipher)

    # Disabled by default when no key and no env (D-08)
    assert create_search_client_for_user(engine, "u1", env={}, cipher=cipher) is None
    assert "brave" in SEARCH_PROVIDERS

    # Stored key is encrypted in DB, never plaintext
    saved = store.save("u1", provider="brave", enabled=True, api_key="bsa-super-secret", env={})
    assert saved["enabled"] is True
    assert saved["has_stored_key"] is True
    assert saved["effective_active"] is True
    assert "bsa-super-secret" not in str(saved)
    with engine.connect() as conn:
        raw = conn.execute(
            sa.select(web_search_settings.c.api_key_ciphertext).where(web_search_settings.c.user_id == "u1")
        ).scalar_one()
    assert raw.startswith("enc:v1:")
    assert "bsa-super-secret" not in raw

    client = create_search_client_for_user(engine, "u1", env={}, cipher=cipher)
    assert isinstance(client, BraveSearchClient)
    assert isinstance(client, SearchClient)

    # Deleting key falls back to env when env is set, else returns None
    store.delete_key("u1", env={})
    assert create_search_client_for_user(engine, "u1", env={}, cipher=cipher) is None
    fallback_client = create_search_client_for_user(engine, "u1", env={"AGENTOS_SEARCH_API_KEY": "env-key"}, cipher=cipher)
    assert isinstance(fallback_client, BraveSearchClient)

    # Explicitly saving enabled=False without a stored key disables even env fallback
    disabled = store.save("u1", provider="brave", enabled=False, api_key=None, env={"AGENTOS_SEARCH_API_KEY": "env-key"})
    assert disabled["enabled"] is False
    assert disabled["effective_active"] is False
    assert create_search_client_for_user(engine, "u1", env={"AGENTOS_SEARCH_API_KEY": "env-key"}, cipher=cipher) is None
    engine.dispose()

