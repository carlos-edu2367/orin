from __future__ import annotations

import httpx
import pytest

from agentos.agentic.provider_errors import describe_provider_failure, is_tools_unsupported_error
from agentos.agentic.provider_stream import (
    DEFAULT_HTTP_TIMEOUT_SECONDS,
    HTTPProviderStreamTransport,
    NormalizedStreamItem,
    OLLAMA_LOCAL_READ_TIMEOUT_SECONDS,
    ProviderKeyRejected,
    StreamKind,
)
from agentos.agentic.runtime import AgenticLimits, AgenticTurnRuntime
from agentos.agentic.transport_factory import (
    OLLAMA_DEFAULT_MAX_NUM_CTX,
    OLLAMA_FALLBACK_NUM_CTX,
    resolve_ollama_num_ctx,
)
from agentos.providers.models import FinishReason
from agentos.settings.registry import validate_change


def test_resolve_ollama_num_ctx_defaults_and_user_override() -> None:
    assert resolve_ollama_num_ctx(262_144) == OLLAMA_DEFAULT_MAX_NUM_CTX == 32_768
    assert resolve_ollama_num_ctx(8_192) == 8_192
    assert resolve_ollama_num_ctx(None) == OLLAMA_FALLBACK_NUM_CTX == 16_384

    assert resolve_ollama_num_ctx(262_144, configured_num_ctx=16_384) == 16_384
    assert resolve_ollama_num_ctx(262_144, configured_num_ctx=65_536) == 65_536
    # Never exceeds the model's catalogued window even if user sets higher
    assert resolve_ollama_num_ctx(8_192, configured_num_ctx=65_536) == 8_192
    assert resolve_ollama_num_ctx(None, configured_num_ctx=24_576) == 24_576


def test_ollama_num_ctx_setting_validation() -> None:
    assert validate_change("context.ollamaNumCtx", None) is None
    assert validate_change("context.ollamaNumCtx", 16_384) == 16_384
    assert validate_change("context.ollamaNumCtx", 131_072) == 131_072
    with pytest.raises(ValueError):
        validate_change("context.ollamaNumCtx", 2_048)
    with pytest.raises(ValueError):
        validate_change("context.ollamaNumCtx", 300_000)


def test_http_transport_uses_extended_read_timeout_only_for_local_ollama() -> None:
    local = HTTPProviderStreamTransport(
        provider="ollama",
        base_url="http://localhost:11434",
        model="qwen3.5:9b",
    )
    cloud = HTTPProviderStreamTransport(
        provider="ollama",
        base_url="https://ollama.com",
        api_key="cloud-key",
        model="qwen3.5:9b",
    )
    openai = HTTPProviderStreamTransport(
        provider="openai",
        base_url="https://api.openai.com/v1",
        api_key="sk-test",
        model="gpt-5",
    )
    try:
        assert local._client.timeout.read == OLLAMA_LOCAL_READ_TIMEOUT_SECONDS == 300.0
        assert cloud._client.timeout.read == DEFAULT_HTTP_TIMEOUT_SECONDS == 60.0
        assert openai._client.timeout.read == DEFAULT_HTTP_TIMEOUT_SECONDS == 60.0
    finally:
        local.close()
        cloud.close()
        openai.close()


class _MemoryStore:
    def __init__(self, turn: dict[str, object]) -> None:
        self.turn = turn
        self.deltas: list[str] = []
        self.lifecycle_events: list[tuple[str, dict[str, object]]] = []
        self.finished: list[dict[str, object]] = []

    def load(self, turn_id: str) -> dict[str, object]:
        return self.turn

    def history_for_turn(self, turn: dict[str, object]) -> list[dict[str, object]]:
        return [{"role": "user", "content": "opa"}]

    def delta(self, turn: dict[str, object], text: str) -> None:
        self.deltas.append(text)

    def append_delta(self, turn: dict[str, object], text: str) -> None:
        self.deltas.append(text)

    def finish(self, turn: dict[str, object], **kwargs: object) -> None:
        self.finished.append(dict(kwargs))

    def lifecycle(self, turn: dict[str, object], state: str, **payload: object) -> None:
        self.lifecycle_events.append((state, dict(payload)))


class _FakeToolset:
    _code_mode_active = True

    def schemas(self, allowed: set[str] | None = None) -> list[dict[str, object]]:
        return [
            {
                "type": "function",
                "function": {"name": "read_file", "description": "Read a file", "parameters": {"type": "object"}},
            }
        ]

    def execute(self, *args: object, **kwargs: object) -> dict[str, object]:
        return {"status": "ok"}


def test_code_mode_respects_model_calls_tools_false() -> None:
    captured: list[dict[str, object]] = []

    class FakeProvider:
        def stream(self, request: dict[str, object]):
            captured.append(dict(request))
            yield NormalizedStreamItem(StreamKind.TEXT, 1, text="oi")
            yield NormalizedStreamItem(StreamKind.FINISH, 2, finish_reason=FinishReason.STOP)

    turn: dict[str, object] = {
        "turn_id": "t-code-notools",
        "conversation_id": "c1",
        "user_id": "u1",
        "assistant_message_id": "msg-a1",
        "provider": "ollama",
        "model_id": "qwen3.5:9b-uncensored",
        "code_mode": "code",
    }
    store = _MemoryStore(turn)
    runtime = AgenticTurnRuntime(
        store=store,
        provider=FakeProvider(),
        toolset=_FakeToolset(),
        phase_controller=None,
        model_calls_tools=False,
        limits=AgenticLimits(max_iterations=3, max_actions=3, max_provider_retries=0),
    )

    result = runtime.run("t-code-notools")
    assert result.state == "completed"
    assert len(captured) == 1
    assert captured[0]["tools"] == []


def test_runtime_falls_back_without_tools_on_ollama_400_tools_unsupported() -> None:
    captured: list[dict[str, object]] = []

    class ToolsRejectingOllamaProvider:
        def stream(self, request: dict[str, object]):
            captured.append(dict(request))
            if request.get("tools"):
                req = httpx.Request("POST", "http://localhost:11434/api/chat")
                resp = httpx.Response(
                    400,
                    json={"error": "registry.ollama.ai/library/qwen3.5:9b-uncensored does not support tools"},
                    request=req,
                )
                raise httpx.HTTPStatusError("400 Bad Request", request=req, response=resp)
            yield NormalizedStreamItem(StreamKind.TEXT, 1, text="Resposta sem tools")
            yield NormalizedStreamItem(StreamKind.FINISH, 2, finish_reason=FinishReason.STOP)

    turn: dict[str, object] = {
        "turn_id": "t-400-fallback",
        "conversation_id": "c1",
        "user_id": "u1",
        "assistant_message_id": "msg-a2",
        "provider": "ollama",
        "model_id": "qwen3.5:9b-uncensored",
        "code_mode": "code",
    }
    store = _MemoryStore(turn)
    runtime = AgenticTurnRuntime(
        store=store,
        provider=ToolsRejectingOllamaProvider(),
        toolset=_FakeToolset(),
        phase_controller=None,
        model_calls_tools=True,
        limits=AgenticLimits(max_iterations=3, max_actions=3, max_provider_retries=0),
    )

    result = runtime.run("t-400-fallback")
    assert result.state == "completed"
    assert len(captured) == 2
    assert len(captured[0]["tools"]) == 1  # type: ignore[arg-type]
    assert captured[1]["tools"] == []
    assert "".join(store.deltas) == "Resposta sem tools"


def test_provider_stream_failed_exposes_sanitized_reason_on_turn_failed() -> None:
    class TimingOutProvider:
        def stream(self, request: dict[str, object]):
            if False:
                yield
            cause = httpx.ReadTimeout("timed out")
            err = ProviderKeyRejected("timed out")
            err.__cause__ = cause
            raise err

    turn: dict[str, object] = {
        "turn_id": "t-timeout",
        "conversation_id": "c1",
        "user_id": "u1",
        "provider": "ollama",
        "model_id": "qwen3.5:9b",
        "code_mode": "chat",
    }
    store = _MemoryStore(turn)
    runtime = AgenticTurnRuntime(
        store=store,
        provider=TimingOutProvider(),
        toolset=None,
        limits=AgenticLimits(max_iterations=2, max_actions=0, max_provider_retries=0),
    )

    result = runtime.run("t-timeout")
    assert result.state == "failed"
    assert result.error_code == "PROVIDER_STREAM_FAILED"
    assert result.message is not None and "num_ctx" in result.message
    failed_events = [payload for state, payload in store.lifecycle_events if state == "failed"]
    assert failed_events
    assert "num_ctx" in str(failed_events[-1].get("message", ""))
    # Assistant text stream must stay clean (no polluted delta)
    assert store.deltas == []


def test_provider_error_helpers_redact_secrets_and_detect_tools_error() -> None:
    req = httpx.Request("POST", "http://localhost:11434/api/chat")
    resp400 = httpx.Response(
        400,
        json={"error": "model does not support tools"},
        request=req,
    )
    err400 = httpx.HTTPStatusError("400", request=req, response=resp400)
    assert is_tools_unsupported_error(err400) is True

    resp500 = httpx.Response(
        500,
        json={"error": "failed with key sk-1234567890abcdef1234567890"},
        request=req,
    )
    err500 = httpx.HTTPStatusError("500", request=req, response=resp500)
    assert is_tools_unsupported_error(err500) is False
    desc = describe_provider_failure(err500, provider="ollama", model="qwen3.5:9b")
    assert desc is not None
    assert "500" in desc
    assert "sk-1234567890abcdef1234567890" not in desc
    assert "[REDACTED]" in desc
