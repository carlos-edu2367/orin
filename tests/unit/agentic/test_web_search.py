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
        NativeMetasearchClient,
        PostgresWebSearchSettingsStore,
        SEARCH_PROVIDERS,
        SearchClient,
        SearxngSearchClient,
        create_search_client_for_user,
    )
    from agentos.persistence.postgres.schema import metadata, web_search_settings
    from agentos.persistence.provider_secrets import ProviderSecretCipher

    engine = sa.create_engine(f"sqlite:///{(tmp_path / 'ws.db').as_posix()}", future=True)
    metadata.create_all(engine)
    cipher = ProviderSecretCipher("test-master-key-for-web-search")
    store = PostgresWebSearchSettingsStore(engine, cipher=cipher)

    # Defaults to open-source NativeMetasearchClient out of the box (no paid API key required)
    default_client = create_search_client_for_user(engine, "u1", env={}, cipher=cipher)
    assert isinstance(default_client, NativeMetasearchClient)
    assert isinstance(default_client, SearchClient)
    assert {"native", "searxng", "brave"}.issubset(SEARCH_PROVIDERS.keys())

    # Stored Brave key is encrypted in DB, never plaintext
    saved = store.save("u1", provider="brave", enabled=True, api_key="bsa-super-secret", env={})
    assert saved["enabled"] is True
    assert saved["has_stored_key"] is True
    assert saved["effective_active"] is True
    assert "bsa-super-secret" not in str(saved)
    with engine.connect() as conn:
        raw = conn.execute(
            sa.select(web_search_settings.c.api_key_ciphertext).where(web_search_settings.c.user_id == "u1")
        ).scalar_one()
    assert raw.startswith("enc:v2:")
    assert "bsa-super-secret" not in raw

    client = create_search_client_for_user(engine, "u1", env={}, cipher=cipher)
    assert isinstance(client, BraveSearchClient)
    assert isinstance(client, SearchClient)

    # Deleting key on explicit Brave config falls back to env when env is set, else returns None
    store.delete_key("u1", env={})
    assert create_search_client_for_user(engine, "u1", env={}, cipher=cipher) is None
    fallback_client = create_search_client_for_user(engine, "u1", env={"AGENTOS_SEARCH_API_KEY": "env-key"}, cipher=cipher)
    assert isinstance(fallback_client, BraveSearchClient)

    # Switching to SearXNG with stored local URL builds SearxngSearchClient
    sx_status = store.save("u1", provider="searxng", enabled=True, api_key="http://127.0.0.1:8080", env={})
    assert sx_status["effective_active"] is True
    assert isinstance(create_search_client_for_user(engine, "u1", env={}, cipher=cipher), SearxngSearchClient)

    # Switching back to native works without any key
    nat_status = store.save("u1", provider="native", enabled=True, api_key=None, env={})
    assert nat_status["effective_active"] is True
    assert isinstance(create_search_client_for_user(engine, "u1", env={}, cipher=cipher), NativeMetasearchClient)

    # Explicitly saving enabled=False disables even env fallback and native default
    disabled = store.save("u1", provider="brave", enabled=False, api_key=None, env={"AGENTOS_SEARCH_API_KEY": "env-key"})
    assert disabled["enabled"] is False
    assert disabled["effective_active"] is False
    assert create_search_client_for_user(engine, "u1", env={"AGENTOS_SEARCH_API_KEY": "env-key"}, cipher=cipher) is None
    engine.dispose()


def test_native_metasearch_fuses_engines_deduplicates_and_filters_private_urls() -> None:
    from agentos.agentic.metasearch import NativeMetasearchClient

    seznam_html = """<html><body>
      <div>
        <h3><a data-e-a="heading" href="https://fastapi.tiangolo.com/"><span>FastAPI Official Docs</span></a></h3>
        <a data-e-a="reference" href="https://fastapi.tiangolo.com/">fastapi.tiangolo.com</a>
        <div><span>Modern fast Python web framework for building APIs.</span></div>
      </div>
      <div>
        <h3><a data-e-a="heading" href="http://127.0.0.1:9000/secret"><span>Internal SSRF</span></a></h3>
        <a data-e-a="reference" href="http://127.0.0.1:9000/secret">127.0.0.1</a>
        <div><span>python fastapi must be dropped</span></div>
      </div>
      <div>
        <h3><a data-e-a="heading" href="https://docs.python.org/3/?utm_source=seznam"><span>Python Tutorial</span></a></h3>
        <a data-e-a="reference" href="https://docs.python.org/3/">docs.python.org</a>
        <div><span>Official Python documentation.</span></div>
      </div>
    </body></html>"""

    rightdao_html = """<html><body><div class="results">
      <div class="item">
        <div class="title"><a href="https://docs.python.org/3/"><div>Python 3 Docs</div></a></div>
        <div class="description">Official Python 3 documentation &amp; guides.</div>
      </div>
      <div class="item">
        <div class="title"><a href="https://github.com/fastapi/fastapi"><div>FastAPI GitHub</div></a></div>
        <div class="description">FastAPI repository on GitHub.</div>
      </div>
    </div></body></html>"""

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host or ""
        if "seznam.cz" in host:
            return httpx.Response(200, text=seznam_html)
        if "rightdao.com" in host:
            return httpx.Response(200, text=rightdao_html)
        if "wikipedia.org" in host:
            return httpx.Response(200, json={"query": {"search": []}})
        return httpx.Response(200, text="")

    client = NativeMetasearchClient(httpx.Client(transport=httpx.MockTransport(handler)))
    results = client.search("python fastapi", limit=5)

    urls = [r.url for r in results]
    # Private loopback URL filtered out
    assert all("127.0.0.1" not in u for u in urls)
    # docs.python.org/3/ appeared in BOTH Seznam (?utm_source=seznam) and RightDao -> deduplicated & boosted by RRF!
    assert sum("docs.python.org/3" in u for u in urls) == 1
    assert any("fastapi.tiangolo.com" in u for u in urls)
    assert any("github.com/fastapi/fastapi" in u for u in urls)
    assert len(results) == 3


def test_native_metasearch_survives_ddg_challenge_and_falls_back_to_wikipedia() -> None:
    from agentos.agentic.metasearch import NativeMetasearchClient

    wiki_json = {
        "query": {
            "search": [
                {
                    "title": "Inteligência artificial",
                    "snippet": "A <span class=\"searchmatch\">inteligência artificial</span> é um campo da ciência da computação.",
                }
            ]
        }
    }

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host or ""
        if "duckduckgo.com" in host:
            return httpx.Response(202, text="challenge")
        if "bing.com" in host:
            return httpx.Response(503, text="unavailable")
        if "wikipedia.org" in host:
            assert "OrinSearch" in request.headers.get("user-agent", "")
            return httpx.Response(200, json=wiki_json)
        if "news.google.com" in host:
            return httpx.Response(200, text="<rss><channel></channel></rss>")
        return httpx.Response(404)

    client = NativeMetasearchClient(httpx.Client(transport=httpx.MockTransport(handler)))
    results = client.search("o que é inteligência artificial no brasil", limit=3)

    assert len(results) == 1
    assert results[0].url == "https://pt.wikipedia.org/wiki/Intelig%C3%AAncia_artificial"
    assert "<span" not in results[0].snippet
    assert "inteligência artificial" in results[0].snippet.lower()


def test_searxng_search_client_allows_localhost_and_filters_private_result_urls() -> None:
    from agentos.agentic.metasearch import SearxngSearchClient

    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "results": [
                    {"title": "Local leak", "url": "http://127.0.0.1:8080/admin", "content": "drop"},
                    {"title": "Public hit", "url": "https://orin.example.org/docs", "content": "safe result"},
                    {"title": "Dup hit", "url": "https://www.orin.example.org/docs/", "content": "duplicate"},
                ]
            },
        )

    client = SearxngSearchClient("http://127.0.0.1:8080", httpx.Client(transport=httpx.MockTransport(handler)))
    results = client.search("orin docs", limit=5)

    assert captured[0].url.path == "/search"
    assert captured[0].url.params["format"] == "json"
    assert results == [SearchResult("Public hit", "https://orin.example.org/docs", "safe result")]

    with pytest.raises(AgentToolError):
        SearxngSearchClient("http://user:pass@localhost:8080")


def test_native_metasearch_works_via_agent_toolset_without_api_key(tmp_path) -> None:
    from agentos.agentic.agent_tools import AgentToolset
    from agentos.agentic.metasearch import NativeMetasearchClient
    from agentos.agentic.workspace import ConversationWorkspace

    seznam_html = """<html><body>
      <div>
        <h3><a data-e-a="heading" href="https://docs.python.org/3/library/asyncio.html"><span>asyncio — Asynchronous I/O</span></a></h3>
        <a data-e-a="reference" href="https://docs.python.org/3/library/asyncio.html">docs.python.org</a>
        <div><span>Asynchronous I/O in Python with asyncio event loop.</span></div>
      </div>
    </body></html>"""

    def handler(request: httpx.Request) -> httpx.Response:
        if "seznam.cz" in (request.url.host or ""):
            return httpx.Response(200, text=seznam_html)
        return httpx.Response(202, text="")

    client = NativeMetasearchClient(httpx.Client(transport=httpx.MockTransport(handler)))
    toolset = AgentToolset(ConversationWorkspace(tmp_path, "c-native-ws"), search_client=client)
    outcome = toolset.invoke("WebSearch", {"query": "python asyncio", "allowed_domains": ["python.org"]})
    assert outcome.status == "succeeded"
    assert "docs.python.org/3/library/asyncio.html" in outcome.content
    assert "Asynchronous I/O" in outcome.content

