"""Custom OpenAI-compatible providers: addresses, catalog, credentials and the chat request itself."""
from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from sqlalchemy import create_engine, inspect, select, text

from agentos.agentic.effort import apply_effort
from agentos.agentic.effort_levels import levels_for
from agentos.agentic.provider_stream import (
    DEFAULT_HTTP_TIMEOUT_SECONDS,
    OLLAMA_LOCAL_READ_TIMEOUT_SECONDS,
    StreamKind,
    _default_client_timeout,
)
from agentos.agentic.transport_factory import build_provider_transport, resolve_provider_base_url
from agentos.api.contracts import ApplicationNotFoundError, ApplicationValidationError
from agentos.persistence.postgres.migrate import downgrade, upgrade
from agentos.persistence.postgres.provider_api_keys import PostgresProviderApiKeyAdapter
from agentos.persistence.postgres.provider_configuration import PostgresProviderConfigurationAdapter
from agentos.persistence.postgres.provider_models import PostgresProviderCatalogRepository
from agentos.persistence.postgres.schema import metadata, provider_api_keys, provider_configurations, provider_model_catalog
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.provider_catalog.custom import (
    CustomModelCatalogClient,
    custom_provider_id,
    is_private_endpoint,
    normalize_custom_base_url,
)
from agentos.provider_catalog.models import ProviderCatalogContext, is_custom_provider
from agentos.provider_catalog.service import ProviderCatalogUnavailable, ProviderModelCatalogService

KEY = "sk-custom-secret"
CONTEXT = ProviderCatalogContext("u1", "test")


# --- address ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("http://localhost:1234", "http://localhost:1234/v1"),
        ("https://api.exemplo.com", "https://api.exemplo.com/v1"),
        ("http://192.168.0.10:8000/v1/", "http://192.168.0.10:8000/v1"),
        ("HTTPS://API.Exemplo.com/openai/v1/chat/completions", "https://api.exemplo.com/openai/v1"),
        ("https://api.exemplo.com/v1/models", "https://api.exemplo.com/v1"),
        ("https://host/v1beta/openai/", "https://host/v1beta/openai"),
        ("http://[::1]:8080/v1", "http://[::1]:8080/v1"),
    ],
)
def test_http_and_https_addresses_become_the_api_root(typed: str, expected: str) -> None:
    assert normalize_custom_base_url(typed) == expected
    assert normalize_custom_base_url(expected) == expected


@pytest.mark.parametrize(
    "typed",
    [
        "", "localhost:1234", "ftp://host/v1", "https://user:pw@host/v1", "https://host/v1?api-version=1", "https://host/v1#x",
        "http://host:99999/v1", "http://ho st/v1", "http://169.254.169.254/latest", "http://[::ffff:169.254.169.254]/v1", "http://0.0.0.0/v1",
    ],
)
def test_unusable_addresses_are_refused(typed: str) -> None:
    with pytest.raises(ValueError):
        normalize_custom_base_url(typed)


def test_private_addresses_are_told_from_public_ones() -> None:
    assert all(is_private_endpoint(url) for url in ("http://localhost:1/v1", "http://10.0.0.2/v1", "http://100.100.1.1/v1", "http://pc.lan/v1", "http://nas/v1"))
    assert not any(is_private_endpoint(url) for url in ("https://api.exemplo.com/v1", "http://8.8.8.8/v1"))


def test_ids_come_from_the_name_and_always_fit_the_columns() -> None:
    assert custom_provider_id("LM Studio", ()) == "custom-lm-studio"
    assert custom_provider_id("Ação & Cia", ()) == "custom-acao-cia"
    assert custom_provider_id("日本", ()) == "custom-api"
    assert custom_provider_id("LM Studio", {"custom-lm-studio"}) == "custom-lm-studio-2"
    longest = custom_provider_id("x" * 80, {f"custom-{'x' * 20}"})
    assert is_custom_provider(longest) and len(longest) <= 32
    assert not any(is_custom_provider(name) for name in ("custom-", "custom-A", "custom-a:b", "openai", None))


# --- a real server ----------------------------------------------------------


class _Server:
    """A small OpenAI-compatible server on plain HTTP that remembers what it was asked."""

    def __init__(self) -> None:
        self.models: object = {"object": "list", "data": [{"id": "qwen3-8b", "max_model_len": 32768}, {"id": "text-embedding-nomic"}]}
        self.models_status = 200
        self.required_key: str | None = None
        self.requests: list[tuple[str, str | None, dict[str, object]]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                pass

            def _reply(self, status: int, body: bytes, kind: str) -> None:
                self.send_response(status)
                self.send_header("content-type", kind)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _handle(self, payload: dict[str, object]) -> None:
                authorization = self.headers.get("authorization")
                outer.requests.append((self.path, authorization, payload))
                if outer.required_key and authorization != f"Bearer {outer.required_key}":
                    return self._reply(401, b'{"error":"bad key"}', "application/json")
                if self.path == "/v1/models":
                    return self._reply(outer.models_status, json.dumps(outer.models).encode(), "application/json")
                if self.path == "/v1/chat/completions":
                    chunks = [
                        {"choices": [{"delta": {"content": "Olá"}, "index": 0}]},
                        {"choices": [{"delta": {}, "finish_reason": "stop", "index": 0}], "usage": {"prompt_tokens": 3, "completion_tokens": 1}},
                    ]
                    body = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
                    return self._reply(200, body.encode(), "text/event-stream")
                return self._reply(404, b"{}", "application/json")

            def do_GET(self) -> None:  # noqa: N802
                self._handle({})

            def do_POST(self) -> None:  # noqa: N802
                self._handle(json.loads(self.rfile.read(int(self.headers["content-length"]))))

        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._http.server_port}"
        threading.Thread(target=self._http.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._http.shutdown()
        self._http.server_close()


@pytest.fixture
def server() -> Iterator[_Server]:
    running = _Server()
    yield running
    running.close()


@pytest.fixture
def stack(monkeypatch: pytest.MonkeyPatch):
    engine = create_engine("sqlite://")
    metadata.create_all(engine)
    cipher = ProviderSecretCipher(b"0" * 32)
    monkeypatch.setattr(ProviderSecretCipher, "from_environment", classmethod(lambda cls, **_: cipher))
    keys = PostgresProviderApiKeyAdapter(engine, cipher=cipher)
    config = PostgresProviderConfigurationAdapter(engine, cipher=cipher, key_pool=keys)
    catalog = ProviderModelCatalogService(PostgresProviderCatalogRepository(engine, cipher=cipher, key_pool=keys))
    yield engine, config, catalog, keys
    engine.dispose()


def _create(config: PostgresProviderConfigurationAdapter, **values: object) -> dict[str, object]:
    return config.create_custom({"user_id": "u1", "display_name": "Meu servidor", **values})


def test_registering_refreshing_and_chatting_over_plain_http(stack, server: _Server) -> None:
    engine, config, catalog, _ = stack
    server.required_key = KEY
    saved = _create(config, base_url=server.url, api_key=KEY)
    provider = str(saved["provider"])
    assert (provider, saved["display_name"], saved["base_url"], saved["has_secret"]) == (
        "custom-meu-servidor", "Meu servidor", f"{server.url}/v1", True,
    )

    assert catalog.refresh(CONTEXT, provider).count == 1  # the embedding model cannot chat
    (model,) = catalog.list(CONTEXT, provider)
    assert (model.provider, model.model_id, model.context_window, model.supports_tools) == (provider, "qwen3-8b", 32768, True)

    transport = build_provider_transport(engine, user_id="u1", provider=provider, model_id="qwen3-8b")
    items = list(transport.stream({"messages": [{"role": "user", "content": "oi"}]}))
    assert "".join(item.text or "" for item in items if item.kind == StreamKind.TEXT) == "Olá"
    path, authorization, payload = server.requests[-1]
    assert (path, authorization, payload["model"]) == ("/v1/chat/completions", f"Bearer {KEY}", "qwen3-8b")


def test_a_server_without_a_key_gets_no_authorization_header(stack, server: _Server) -> None:
    engine, config, catalog, _ = stack
    provider = str(_create(config, base_url=server.url)["provider"])
    catalog.refresh(CONTEXT, provider)
    list(build_provider_transport(engine, user_id="u1", provider=provider, model_id="qwen3-8b").stream({"messages": [{"role": "user", "content": "oi"}]}))
    assert [authorization for _, authorization, _ in server.requests] == [None, None]


def test_refresh_replaces_discovered_models_and_keeps_typed_ones(stack, server: _Server) -> None:
    _, config, catalog, _ = stack
    provider = str(_create(config, base_url=server.url)["provider"])
    catalog.refresh(CONTEXT, provider)
    catalog.add_custom(CONTEXT, provider, "manual-model")
    server.models = {"models": [{"name": "new-model"}]}
    catalog.refresh(CONTEXT, provider)
    assert {item.model_id for item in catalog.list(CONTEXT, provider)} == {"new-model", "manual-model"}

    # Moving the server hides what the old address listed, never what the person typed.
    moved = config.configure({"user_id": "u1", "provider": provider, "enabled": True, "base_url": "http://127.0.0.1:9/v1"})
    assert moved["base_url"] == "http://127.0.0.1:9/v1"
    assert [item.model_id for item in catalog.list(CONTEXT, provider)] == ["manual-model"]


def test_renaming_or_toggling_keeps_address_key_and_catalog(stack, server: _Server) -> None:
    _, config, catalog, _ = stack
    provider = str(_create(config, base_url=server.url, api_key=KEY)["provider"])
    catalog.refresh(CONTEXT, provider)
    renamed = config.configure({"user_id": "u1", "provider": provider, "enabled": True, "display_name": " Outro  nome ", "api_key": ""})
    assert (renamed["provider"], renamed["display_name"], renamed["base_url"], renamed["has_secret"]) == (
        provider, "Outro nome", f"{server.url}/v1", True,
    )
    assert [item.model_id for item in catalog.list(CONTEXT, provider)] == ["qwen3-8b"]


def test_a_failed_refresh_keeps_the_models_already_known(stack, server: _Server) -> None:
    _, config, catalog, _ = stack
    provider = str(_create(config, base_url=server.url)["provider"])
    catalog.refresh(CONTEXT, provider)
    server.models_status = 500
    with pytest.raises(ProviderCatalogUnavailable):
        catalog.refresh(CONTEXT, provider)
    assert [item.model_id for item in catalog.list(CONTEXT, provider)] == ["qwen3-8b"]


def test_several_providers_live_side_by_side_and_deleting_one_forgets_it(stack, server: _Server) -> None:
    engine, config, catalog, _ = stack
    first = str(_create(config, base_url=server.url, api_key=KEY)["provider"])
    second = str(_create(config, base_url="https://api.exemplo.com/v1")["provider"])
    assert (first, second) == ("custom-meu-servidor", "custom-meu-servidor-2")
    catalog.refresh(CONTEXT, first)
    assert config.list_custom({"user_id": "u2"}) == []
    with pytest.raises(ApplicationNotFoundError):
        config.delete_custom({"user_id": "u2", "provider": first})

    config.delete_custom({"user_id": "u1", "provider": first})
    assert [item["provider"] for item in config.list_custom({"user_id": "u1"})] == [second]
    with engine.connect() as connection:
        for table in (provider_configurations, provider_api_keys, provider_model_catalog):
            assert first not in connection.execute(select(table.c.provider)).scalars().all()


def test_built_in_providers_cannot_be_deleted(stack) -> None:
    _, config, _, _ = stack
    config.configure({"user_id": "u1", "provider": "openai", "enabled": True, "api_key": KEY})
    with pytest.raises(ApplicationValidationError):
        config.delete_custom({"user_id": "u1", "provider": "openai"})


def test_saving_an_unknown_custom_id_does_not_create_it(stack) -> None:
    _, config, _, keys = stack
    with pytest.raises(ApplicationNotFoundError):
        config.configure({"user_id": "u1", "provider": "custom-nada", "enabled": True, "base_url": "http://localhost:1/v1"})
    with pytest.raises(ApplicationNotFoundError):
        keys.add_key({"user_id": "u1", "provider": "custom-nada", "api_key": KEY})


# --- connection test --------------------------------------------------------


def test_the_connection_test_says_what_is_wrong(stack, server: _Server) -> None:
    _, config, _, _ = stack

    def status(**command: object) -> object:
        return config.test_custom({"user_id": "u1", "base_url": server.url, **command})["status"]

    assert config.test_custom({"user_id": "u1", "base_url": server.url})["model_count"] == 2
    server.required_key = KEY
    assert status() == "unauthorized"
    assert status(api_key=KEY) == "ok"
    server.models_status = 404
    assert status(api_key=KEY) == "no_catalog"
    server.models_status, server.models = 200, {"hello": 1}
    assert status(api_key=KEY) == "invalid_catalog"
    assert status(base_url="http://127.0.0.1:9") == "unreachable"
    with pytest.raises(ApplicationValidationError):
        status(base_url="localhost:1234")


def test_the_saved_key_is_only_tested_against_its_own_address(stack, server: _Server) -> None:
    _, config, _, _ = stack
    provider = _create(config, base_url="https://api.exemplo.com/v1", api_key=KEY)["provider"]
    config.test_custom({"user_id": "u1", "base_url": server.url, "provider": provider})
    assert server.requests[-1][1] is None
    config.configure({"user_id": "u1", "provider": provider, "enabled": True, "base_url": server.url})
    config.test_custom({"user_id": "u1", "base_url": server.url, "provider": provider})
    assert server.requests[-1][1] == f"Bearer {KEY}"


def test_https_is_used_as_typed_and_redirects_never_carry_the_key() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.host == "moved.exemplo.com":
            return httpx.Response(301, headers={"location": "https://outro.exemplo.com/v1/models"})
        return httpx.Response(200, json=["a", {"id": "b"}, {"other": 1}, 7])

    client = CustomModelCatalogClient(transport=httpx.MockTransport(handler))
    assert [item["id"] for item in client.fetch(KEY, base_url="https://api.exemplo.com")] == ["a", "b"]
    assert client.diagnose(KEY, base_url="https://moved.exemplo.com")["status"] == "redirected"
    assert seen == ["https://api.exemplo.com/v1/models", "https://moved.exemplo.com/v1/models"]


# --- how requests are shaped ------------------------------------------------


def test_a_custom_provider_never_falls_back_to_someone_elses_address() -> None:
    with pytest.raises(ValueError):
        resolve_provider_base_url("custom-x", {"base_url": None})


def test_reasoning_effort_is_only_offered_where_the_parameter_exists() -> None:
    assert levels_for("custom-x", "openai/gpt-5.4").levels
    assert levels_for("custom-x", "gpt-oss-20b").levels == ("low", "medium", "high")
    assert levels_for("custom-x", "m", ("reasoning_effort",)).levels
    assert levels_for("custom-x", "deepseek-r1", ("reasoning",)).levels == ()
    assert apply_effort("custom-x", {"model": "gpt-oss-20b"}, "high")["reasoning_effort"] == "high"


def test_local_servers_get_the_long_read_timeout() -> None:
    assert _default_client_timeout("custom-x", "http://192.168.0.5:1234/v1").read == OLLAMA_LOCAL_READ_TIMEOUT_SECONDS
    assert _default_client_timeout("custom-x", "https://api.exemplo.com/v1").read == DEFAULT_HTTP_TIMEOUT_SECONDS


def test_only_public_servers_borrow_the_reference_context_window(stack) -> None:
    class Reference:
        def load(self):
            return lambda _model_id: 262_144

    class Client:
        def fetch(self, _key: str, *, base_url: str = "") -> list[dict[str, object]]:
            return [{"id": "qwen3-vl"}]

    _, config, _, keys = stack
    repository = PostgresProviderCatalogRepository(stack[0], key_pool=keys)
    catalog = ProviderModelCatalogService(repository, custom_client=Client(), context_reference=Reference())  # type: ignore[arg-type]
    windows = []
    for url in ("https://api.exemplo.com", "http://localhost:1234"):
        provider = str(_create(config, base_url=url)["provider"])
        catalog.refresh(CONTEXT, provider)
        (model,) = catalog.list(CONTEXT, provider)
        assert model.supports_vision
        windows.append(model.context_window)
    assert windows == [262_144, None]


def test_orin_auto_can_use_a_keyless_custom_provider(stack, server: _Server) -> None:
    from agentos.shared_pool.auto_router import resolve_orin_auto

    engine, config, catalog, _ = stack
    provider = str(_create(config, base_url=server.url)["provider"])
    catalog.refresh(CONTEXT, provider)
    route = resolve_orin_auto(engine, user_id="u1", task_tier="smart")
    assert (route.provider, route.model_id) == (provider, "qwen3-8b")


# --- migration --------------------------------------------------------------


def test_migration_0094_keeps_rows_and_can_be_undone_and_repeated() -> None:
    engine = create_engine("sqlite://")
    previous, revision = "0093_pulse_session_permission_mode", "0094_custom_provider_display_name"
    try:
        upgrade(engine, previous)
        with engine.begin() as connection:
            connection.execute(text(
                "INSERT INTO provider_configurations (user_id, provider, enabled, secret_ref, key_cooldown_seconds, created_at, updated_at) "
                "VALUES ('u', 'openai', 1, 's', 60, '2026-12-30', '2026-12-30')"
            ))
        for _ in range(2):
            upgrade(engine, revision)
            with engine.connect() as connection:
                assert connection.execute(text("SELECT provider, display_name FROM provider_configurations")).all() == [("openai", None)]
            downgrade(engine, previous)
            assert "display_name" not in {column["name"] for column in inspect(engine).get_columns("provider_configurations")}
    finally:
        engine.dispose()
