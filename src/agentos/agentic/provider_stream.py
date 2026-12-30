"""Provider-facing stream normalization for the agentic runtime.

Provider payloads stay at this boundary.  The runtime only sees bounded,
typed events and never receives credentials, response headers, or raw errors.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
import json
import re
import time
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, Iterator, Mapping

import httpx

from agentos.providers.models import FinishReason, ProviderError, ProviderErrorCategory, ProviderUsage, Retryability

from .provider_content import project_messages as _raw_project_messages
from .effort import apply_effort
from .retry import parse_retry_after


def project_messages(messages: Iterable[Mapping[str, Any]], provider: str) -> list[dict[str, Any]]:
    projected = _raw_project_messages(messages, provider)
    return [
        {k: v for k, v in item.items() if not str(k).startswith("_")}
        if isinstance(item, Mapping)
        else item
        for item in projected
    ]


# Anthropic rejects a request without max_tokens, so a turn that configures no
# output cap still needs a number for that provider alone. This is the largest
# value every current Anthropic model accepts; a model with a smaller ceiling
# needs an explicit AgenticLimits.max_output_tokens.
ANTHROPIC_REQUIRED_MAX_TOKENS = 8192
DEFAULT_HTTP_TIMEOUT_SECONDS = 60.0
# Local Ollama models can take >60s on cold load + large prompt prefill before
# emitting the first NDJSON token; a 60s read timeout cuts off healthy local runs.
OLLAMA_LOCAL_READ_TIMEOUT_SECONDS = 300.0


def _default_client_timeout(provider: str, base_url: str) -> httpx.Timeout:
    if str(provider or "").strip().lower() == "ollama":
        from agentos.provider_catalog.ollama import is_ollama_cloud

        if not is_ollama_cloud(base_url):
            return httpx.Timeout(
                connect=15.0,
                read=OLLAMA_LOCAL_READ_TIMEOUT_SECONDS,
                write=30.0,
                pool=15.0,
            )
    from agentos.provider_catalog.custom import is_custom_provider, is_private_endpoint

    if is_custom_provider(provider) and is_private_endpoint(base_url):
        # Same reason as local Ollama: loading the model and reading a long prompt can take minutes.
        return httpx.Timeout(connect=15.0, read=OLLAMA_LOCAL_READ_TIMEOUT_SECONDS, write=30.0, pool=15.0)
    return httpx.Timeout(DEFAULT_HTTP_TIMEOUT_SECONDS)


# FINISH error_code of a text-protocol step whose tool call block could not be read: the runtime tells the
# model what was wrong (FINISH.text) and lets it retry instead of ending the turn with nothing.
MALFORMED_TEXT_TOOL_CALL = "MALFORMED_TEXT_TOOL_CALL"


class StreamKind(StrEnum):
    TEXT = "text"
    TEXT_DELTA = "text"
    THINKING = "thinking"
    TOOL_CALL = "tool-call"
    USAGE = "usage"
    FINISH = "finish"
    RATE_LIMIT = "rate-limit"
    ERROR = "error"
    KEEPALIVE = "keepalive"
    WAITING = "waiting"


@dataclass(frozen=True, slots=True)
class RateLimitInfo:
    remaining: int | None = None
    reset_after_seconds: int | None = None
    limit: int | None = None


_QUOTA_EXHAUSTION_MARKERS = (
    "insufficient_quota",
    "quota exceeded",
    "exceeded your current quota",
    "out of credits",
    "out of usage",
    "credit balance",
    "billing_hard_limit_reached",
    "exhausted",
    "payment required",
    "not enough credits",
)

_AUTH_MARKERS = (
    "invalid_api_key",
    "invalid api key",
    "unauthorized",
    "authentication failed",
    "authentication_error",
    "forbidden",
    "permission denied",
    "permission_error",
)


def _has_quota_exhaustion_marker(text: str) -> bool:
    lowered = (text or "").lower()
    return any(marker in lowered for marker in _QUOTA_EXHAUSTION_MARKERS)


def _has_auth_marker(text: str) -> bool:
    lowered = (text or "").lower()
    return any(marker in lowered for marker in _AUTH_MARKERS)


_SECRET_TOKEN_RE = re.compile(r"(?:nvapi-[A-Za-z0-9_-]+|sk-[A-Za-z0-9_-]+|Bearer\s+\S+)", re.IGNORECASE)


def _redact_secrets(text: str) -> str:
    return _SECRET_TOKEN_RE.sub("[REDACTED]", text or "")


class ProviderKeyRejected(RuntimeError):
    """Raised when the provider rejects the API key before any stream output is produced."""

    def __init__(
        self,
        message: str = "",
        *,
        status_code: int | None = None,
        exhausted: bool = False,
        retry_after_seconds: int | float | None = None,
    ) -> None:
        super().__init__(_redact_secrets(str(message or "")))
        self.status_code = status_code
        self.exhausted = exhausted
        self.retry_after_seconds = retry_after_seconds


def _response_body_text(response: httpx.Response) -> str:
    try:
        response.read()
    except Exception:
        pass
    try:
        return response.text or ""
    except Exception:
        try:
            return (response.content or b"").decode("utf-8", "replace")
        except Exception:
            return ""


def _classify_http_rejection(response: httpx.Response) -> ProviderKeyRejected | None:
    status_code = response.status_code
    body_text = _response_body_text(response)
    quota_matched = _has_quota_exhaustion_marker(body_text)
    if status_code in (401, 402, 403):
        return ProviderKeyRejected(
            f"HTTP {status_code}: key rejected",
            status_code=status_code,
            exhausted=True,
        )
    if status_code == 429:
        if quota_matched:
            return ProviderKeyRejected(
                "HTTP 429: quota exhausted",
                status_code=429,
                exhausted=True,
            )
        raw_retry = parse_retry_after(response.headers)
        if raw_retry is None:
            raw_header = str(response.headers.get("retry-after") or "").strip()
            try:
                parsed_num = float(raw_header)
                if parsed_num < 0:
                    raw_retry = 1.0
            except ValueError:
                pass
        retry_after = max(1, min(int(raw_retry), 3600)) if raw_retry is not None else None
        return ProviderKeyRejected(
            "HTTP 429: rate limited",
            status_code=429,
            exhausted=False,
            retry_after_seconds=retry_after,
        )
    if status_code in (400, 422) and quota_matched:
        return ProviderKeyRejected(
            f"HTTP {status_code}: quota exhausted",
            status_code=status_code,
            exhausted=True,
        )
    return None


@dataclass(frozen=True, slots=True)
class NormalizedStreamItem:
    kind: StreamKind
    sequence: int = 1
    text: str | None = None
    thinking: str | None = None
    tool_call_id: str | None = None
    tool_name: str | None = None
    arguments_delta: str | None = None
    usage: ProviderUsage | None = None
    cost: Decimal | None = None
    finish_reason: FinishReason | None = None
    rate_limit: RateLimitInfo | None = None
    error: ProviderError | None = None
    error_code: str | None = None
    call_id: str | None = None
    # Anthropic extended thinking: the block's signature, and an encrypted (redacted) block.
    signature: str | None = None
    redacted_thinking: str | None = None
    queue_position: int | None = None
    queue_limit: int | None = None
    wait_reason: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", StreamKind(self.kind))
        if self.tool_call_id is None and self.call_id is not None:
            object.__setattr__(self, "tool_call_id", self.call_id)
        elif self.call_id is None and self.tool_call_id is not None:
            object.__setattr__(self, "call_id", self.tool_call_id)
        if self.finish_reason is not None and not isinstance(self.finish_reason, FinishReason):
            object.__setattr__(self, "finish_reason", _finish(self.finish_reason))
        if self.error_code is None and self.error is not None:
            cat = getattr(self.error, "category", None)
            if cat in (
                ProviderErrorCategory.RATE_LIMITED,
                ProviderErrorCategory.QUOTA_EXCEEDED,
                ProviderErrorCategory.AUTHENTICATION,
            ):
                object.__setattr__(self, "error_code", str(cat.value))
            elif getattr(self.error, "code", None):
                object.__setattr__(self, "error_code", str(self.error.code))

    def get(self, key: str, default: Any = None) -> Any:
        if key in ("type", "kind"):
            return str(self.kind)
        return getattr(self, key, default)

    def __getitem__(self, key: str) -> Any:
        if key in ("type", "kind"):
            return str(self.kind)
        if hasattr(self, key):
            return getattr(self, key)
        raise KeyError(key)


NormalizedStreamEvent = NormalizedStreamItem


def _classify_stream_error_item(item: NormalizedStreamItem) -> ProviderKeyRejected | None:
    if item.kind != StreamKind.ERROR:
        return None
    code = str(item.error_code or (item.error.code if item.error else "") or "").upper()
    cat = str(item.error.category.value if item.error and hasattr(item.error, "category") else "").upper()
    text = f"{item.text or ''} {item.error.code if item.error else ''} {item.error_code or ''}"
    quota_matched = (
        _has_quota_exhaustion_marker(text)
        or code == "QUOTA_EXCEEDED"
        or cat == "QUOTA_EXCEEDED"
        or "QUOTA" in code
    )
    auth_matched = (
        _has_auth_marker(text)
        or code == "AUTHENTICATION"
        or cat in ("AUTHENTICATION", "AUTHORIZATION")
    )
    rate_matched = (
        code == "RATE_LIMITED"
        or cat == "RATE_LIMITED"
        or "rate limit" in text.lower()
        or "rate_limit" in text.lower()
    )
    if quota_matched or auth_matched:
        return ProviderKeyRejected(item.text or "stream key rejected", exhausted=True)
    if rate_matched:
        return ProviderKeyRejected(item.text or "stream key rate limited", exhausted=False)
    return None


stream_claude_code_bridge: Any = None


def _anthropic_tool_choice(value: object) -> dict[str, str]:
    if isinstance(value, Mapping):
        choice_type = str(value.get("type") or "").lower()
        if choice_type == "function":
            choice_type = "tool"
        if choice_type == "required":
            choice_type = "any"
        if choice_type == "tool":
            name = value.get("name")
            function = value.get("function")
            if name is None and isinstance(function, Mapping):
                name = function.get("name")
            if name:
                return {"type": "tool", "name": str(name)}
        if choice_type in {"auto", "any", "none"}:
            return {"type": choice_type}
    choice_type = str(value).lower()
    if choice_type == "required":
        choice_type = "any"
    if choice_type not in {"auto", "any", "none"}:
        choice_type = "auto"
    return {"type": choice_type}

def _finish(value: object) -> FinishReason:
    mapping = {"stop": FinishReason.STOP, "length": FinishReason.LENGTH, "max_tokens": FinishReason.LENGTH, "tool_calls": FinishReason.TOOL_CALLS, "tool_use": FinishReason.TOOL_CALLS, "content_filter": FinishReason.CONTENT_FILTER, "refusal": FinishReason.REFUSAL, "error": FinishReason.ERROR}
    return mapping.get(str(value).lower(), FinishReason.UNKNOWN)


def _usage(value: object) -> ProviderUsage:
    if not isinstance(value, Mapping):
        return ProviderUsage()
    def integer(*names: str) -> int | None:
        for name in names:
            raw = value.get(name)
            if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
                return raw
        return None
    input_tokens = integer("prompt_tokens", "input_tokens")
    output_tokens = integer("completion_tokens", "output_tokens")
    total_tokens = integer("total_tokens")
    if total_tokens is None and input_tokens is not None and output_tokens is not None:
        total_tokens = input_tokens + output_tokens
    # How much of the prompt the provider served from its cache. Anthropic
    # reports it at the top level of usage; the OpenAI-compatible shape nests
    # it under prompt_tokens_details. A provider that reports neither leaves
    # this None, which means "not measured" -- never zero, which would claim
    # we measured and found no cache.
    cached_input_tokens = integer("cache_read_input_tokens")
    # The Anthropic shape (``input_tokens`` next to ``cache_read_input_tokens``) counts the cache reads apart from the input.
    cache_in_input = not (cached_input_tokens is not None and integer("prompt_tokens") is None)
    if cached_input_tokens is None:
        details = value.get("prompt_tokens_details")
        if isinstance(details, Mapping):
            raw = details.get("cached_tokens")
            if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
                cached_input_tokens = raw
    return ProviderUsage(input_tokens, output_tokens, total_tokens, cached_input_tokens, measurement="CONFIRMED", cache_in_input=cache_in_input)


def _cost(value: object) -> Decimal | None:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return amount if amount >= 0 else None


def _safe_error(payload: Mapping[str, Any]) -> ProviderError:
    error = payload.get("error") if isinstance(payload.get("error"), Mapping) else payload
    category = ProviderErrorCategory.UNKNOWN
    status = str(error.get("type") or error.get("error_type") or error.get("code") or "provider_error").lower()
    message_text = str(error.get("message") or payload.get("message") or "").lower()
    combined = f"{status} {message_text}"
    if _has_quota_exhaustion_marker(combined) or "quota" in status:
        category = ProviderErrorCategory.QUOTA_EXCEEDED
    elif "rate" in status or "rate limit" in message_text or "rate_limit" in message_text or "too many requests" in message_text:
        category = ProviderErrorCategory.RATE_LIMITED
    elif "timeout" in status:
        category = ProviderErrorCategory.TIMEOUT
    elif "auth" in status or "permission" in status or _has_auth_marker(combined):
        category = ProviderErrorCategory.AUTHENTICATION
    retryability = Retryability.SAFE if category in {ProviderErrorCategory.RATE_LIMITED, ProviderErrorCategory.QUOTA_EXCEEDED, ProviderErrorCategory.TIMEOUT, ProviderErrorCategory.CONNECTION, ProviderErrorCategory.PROVIDER_INTERNAL} else Retryability.NEVER
    candidate = str(error.get("code") or error.get("error_type") or "PROVIDER_ERROR").upper()
    safe_code = candidate if candidate.replace("_", "").isalnum() and len(candidate) <= 64 else "PROVIDER_ERROR"
    return ProviderError(category, safe_code, "provider stream failed", retryability)


def project_rate_limit_headers(headers: Mapping[str, str]) -> RateLimitInfo:
    def integer(*names: str) -> int | None:
        for name in names:
            raw = headers.get(name) or headers.get(name.lower())
            try:
                value = int(raw) if raw is not None else None
            except (TypeError, ValueError):
                value = None
            if value is not None and value >= 0:
                return value
        return None
    return RateLimitInfo(integer("x-ratelimit-remaining", "x-ratelimit-remaining-requests"), integer("x-ratelimit-reset", "retry-after"), integer("x-ratelimit-limit", "x-ratelimit-limit-requests"))


def _tag_prefix_len(text: str, tag: str) -> int:
    max_check = min(len(text), len(tag) - 1)
    for k in range(max_check, 0, -1):
        if text.endswith(tag[:k]):
            return k
    return 0


def normalize_sse(lines: Iterable[str | bytes], *, provider: str) -> Iterator[NormalizedStreamItem]:
    """Normalize OpenAI-compatible/OpenRouter and Anthropic SSE lines."""
    sequence = 0
    anthropic_tools: dict[int, tuple[str, str]] = {}
    openai_tools: dict[int, str] = {}
    in_think_tag = False
    think_tag_buffer = ""

    def flush_think_tag_buffer() -> Iterator[NormalizedStreamItem]:
        nonlocal sequence, think_tag_buffer
        if think_tag_buffer:
            pending = think_tag_buffer
            think_tag_buffer = ""
            sequence += 1
            if in_think_tag:
                yield NormalizedStreamItem(StreamKind.THINKING, sequence, thinking=pending)
            else:
                yield NormalizedStreamItem(StreamKind.TEXT, sequence, text=pending)

    for raw in lines:
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        if line.lstrip().startswith(":"):
            sequence += 1
            yield NormalizedStreamItem(StreamKind.KEEPALIVE, sequence)
            continue
        if not line.startswith("data:"):
            continue
        body = line[5:].strip()
        if not body or body == "[DONE]":
            if body == "[DONE]":
                yield from flush_think_tag_buffer()
            continue
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            sequence += 1
            yield NormalizedStreamItem(StreamKind.ERROR, sequence, error=ProviderError(ProviderErrorCategory.INVALID_RESPONSE, "INVALID_SSE_JSON", "provider stream failed"))
            continue
        if not isinstance(payload, Mapping):
            continue
        if payload.get("type") == "error" or "error" in payload:
            sequence += 1
            yield NormalizedStreamItem(StreamKind.ERROR, sequence, error=_safe_error(payload))
            continue
        if provider == "anthropic":
            event_type = payload.get("type")
            if event_type == "content_block_start":
                block = payload.get("content_block") or {}
                if isinstance(block, Mapping):
                    if block.get("type") == "tool_use":
                        index = int(payload.get("index", 0))
                        anthropic_tools[index] = (str(block.get("id") or f"tool-call:{index}"), str(block.get("name") or ""))
                    elif block.get("type") == "thinking" and isinstance(block.get("thinking"), str) and block["thinking"]:
                        sequence += 1
                        yield NormalizedStreamItem(StreamKind.THINKING, sequence, thinking=block["thinking"])
                    elif block.get("type") == "redacted_thinking" and isinstance(block.get("data"), str) and block["data"]:
                        sequence += 1
                        yield NormalizedStreamItem(StreamKind.THINKING, sequence, redacted_thinking=block["data"])
                continue
            if event_type == "content_block_delta":
                delta = payload.get("delta") or {}
                if not isinstance(delta, Mapping):
                    continue
                if delta.get("type") == "text_delta" and isinstance(delta.get("text"), str):
                    sequence += 1
                    yield NormalizedStreamItem(StreamKind.TEXT, sequence, text=delta["text"])
                elif delta.get("type") == "thinking_delta" and isinstance(delta.get("thinking"), str) and delta["thinking"]:
                    sequence += 1
                    yield NormalizedStreamItem(StreamKind.THINKING, sequence, thinking=delta["thinking"])
                elif delta.get("type") == "signature_delta" and isinstance(delta.get("signature"), str) and delta["signature"]:
                    sequence += 1
                    yield NormalizedStreamItem(StreamKind.THINKING, sequence, signature=delta["signature"])
                elif delta.get("type") == "input_json_delta":
                    index = int(payload.get("index", 0))
                    call_id, name = anthropic_tools.get(index, (f"tool-call:{index}", ""))
                    sequence += 1
                    yield NormalizedStreamItem(StreamKind.TOOL_CALL, sequence, tool_call_id=call_id, tool_name=name, arguments_delta=str(delta.get("partial_json") or ""))
                continue
            if event_type in {"message_start", "message_delta"} and payload.get("usage") is not None:
                sequence += 1
                yield NormalizedStreamItem(StreamKind.USAGE, sequence, usage=_usage(payload.get("usage")), cost=_cost(payload.get("cost")))
            if event_type == "message_delta" and isinstance(payload.get("delta"), Mapping) and payload["delta"].get("stop_reason"):
                sequence += 1
                yield NormalizedStreamItem(StreamKind.FINISH, sequence, finish_reason=_finish(payload["delta"]["stop_reason"]))
            continue
        choices = payload.get("choices") or []
        choice = choices[0] if choices and isinstance(choices[0], Mapping) else {}
        delta = choice.get("delta") if isinstance(choice, Mapping) else {}
        if isinstance(delta, Mapping):
            reasoning_piece = ""
            for key in ("reasoning_content", "reasoning", "thinking"):
                val = delta.get(key)
                if isinstance(val, str) and val:
                    reasoning_piece = val
                    break
            if not reasoning_piece and isinstance(delta.get("reasoning_details"), list):
                detail_texts = [
                    str(d.get("text") or "")
                    for d in delta["reasoning_details"]
                    if isinstance(d, Mapping) and isinstance(d.get("text"), str) and d.get("text")
                ]
                reasoning_piece = "".join(detail_texts)
            if reasoning_piece:
                sequence += 1
                yield NormalizedStreamItem(StreamKind.THINKING, sequence, thinking=reasoning_piece)

            if isinstance(delta.get("content"), str) and delta["content"]:
                buf = think_tag_buffer + delta["content"]
                think_tag_buffer = ""
                while buf:
                    if not in_think_tag:
                        if "<think>" in buf:
                            before, after = buf.split("<think>", 1)
                            if before:
                                sequence += 1
                                yield NormalizedStreamItem(StreamKind.TEXT, sequence, text=before)
                            in_think_tag = True
                            buf = after
                            continue
                        prefix_len = _tag_prefix_len(buf, "<think>")
                        if prefix_len > 0:
                            emit_part = buf[:-prefix_len]
                            think_tag_buffer = buf[-prefix_len:]
                        else:
                            emit_part = buf
                        if emit_part:
                            sequence += 1
                            yield NormalizedStreamItem(StreamKind.TEXT, sequence, text=emit_part)
                        break
                    else:
                        if "</think>" in buf:
                            thinking_part, after = buf.split("</think>", 1)
                            if thinking_part:
                                sequence += 1
                                yield NormalizedStreamItem(StreamKind.THINKING, sequence, thinking=thinking_part)
                            in_think_tag = False
                            buf = after
                            continue
                        prefix_len = _tag_prefix_len(buf, "</think>")
                        if prefix_len > 0:
                            emit_part = buf[:-prefix_len]
                            think_tag_buffer = buf[-prefix_len:]
                        else:
                            emit_part = buf
                        if emit_part:
                            sequence += 1
                            yield NormalizedStreamItem(StreamKind.THINKING, sequence, thinking=emit_part)
                        break

            for item in delta.get("tool_calls") or ():
                if not isinstance(item, Mapping):
                    continue
                yield from flush_think_tag_buffer()
                function = item.get("function") if isinstance(item.get("function"), Mapping) else {}
                sequence += 1
                index = int(item.get("index", 0))
                call_id = str(item.get("id") or openai_tools.get(index) or f"tool-call:{index}")
                openai_tools[index] = call_id
                yield NormalizedStreamItem(StreamKind.TOOL_CALL, sequence, tool_call_id=call_id, tool_name=str(function.get("name") or "") or None, arguments_delta=str(function.get("arguments") or ""))
        if payload.get("usage") is not None:
            sequence += 1
            yield NormalizedStreamItem(StreamKind.USAGE, sequence, usage=_usage(payload["usage"]), cost=_cost(payload.get("cost")))
        if isinstance(choice, Mapping) and choice.get("finish_reason") is not None:
            yield from flush_think_tag_buffer()
            sequence += 1
            yield NormalizedStreamItem(StreamKind.FINISH, sequence, finish_reason=_finish(choice["finish_reason"]))
    yield from flush_think_tag_buffer()


def normalize_ndjson(lines: Iterable[str | bytes]) -> Iterator[NormalizedStreamItem]:
    """Normalize Ollama's native ``/api/chat`` stream: one JSON object per line.

    The native API is used instead of Ollama's OpenAI-compatible endpoint
    because only it accepts ``options.num_ctx``; the compatible one leaves a
    local model pinned at Ollama's 4096-token default.  The cost is this
    second normalizer, since the native stream is NDJSON rather than SSE.
    Ollama streams partial assistant messages, so tool calls and thinking are
    accumulated before the runtime receives the assistant tool message.
    """
    sequence = 0
    tool_calls: dict[int, dict[str, object]] = {}
    tool_order: list[int] = []
    saw_tool_call = False
    thinking_parts: list[str] = []
    pending_flushed = False

    def flush_tool_calls() -> list[NormalizedStreamItem]:
        nonlocal sequence
        if not tool_calls:
            return []
        thinking = "".join(thinking_parts)
        result: list[NormalizedStreamItem] = []
        for position, index in enumerate(tool_order, 1):
            call = tool_calls[index]
            sequence += 1
            result.append(NormalizedStreamItem(
                StreamKind.TOOL_CALL, sequence,
                thinking=thinking if position == 1 else None,
                tool_call_id=f"tool-call:{position}",
                tool_name=str(call.get("name") or "") or None,
                arguments_delta=json.dumps(call.get("arguments") or {}, ensure_ascii=False),
            ))
        return result

    for raw in lines:
        line = (raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)).strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            sequence += 1
            yield NormalizedStreamItem(StreamKind.ERROR, sequence, error=ProviderError(ProviderErrorCategory.INVALID_RESPONSE, "INVALID_NDJSON", "provider stream failed"))
            continue
        if not isinstance(payload, Mapping):
            continue
        if payload.get("error") is not None:
            sequence += 1
            yield NormalizedStreamItem(StreamKind.ERROR, sequence, error=_safe_error(payload))
            continue
        message = payload.get("message")
        if isinstance(message, Mapping):
            thinking = message.get("thinking")
            if isinstance(thinking, str) and thinking:
                thinking_parts.append(thinking)
                if payload.get("done") is not True:
                    sequence += 1
                    yield NormalizedStreamItem(StreamKind.THINKING, sequence, thinking=thinking)
            content = message.get("content")
            if isinstance(content, str) and content:
                sequence += 1
                yield NormalizedStreamItem(StreamKind.TEXT, sequence, text=content)
            for item in message.get("tool_calls") or ():
                if not isinstance(item, Mapping):
                    continue
                function = item.get("function") if isinstance(item.get("function"), Mapping) else {}
                raw_index = function.get("index", item.get("index"))
                try:
                    index = int(raw_index) if raw_index is not None else len(tool_order)
                except (TypeError, ValueError):
                    index = len(tool_order)
                if index not in tool_calls:
                    tool_calls[index] = {"name": "", "arguments": {}}
                    tool_order.append(index)
                call = tool_calls[index]
                name = function.get("name")
                if name:
                    call["name"] = str(name)
                arguments = function.get("arguments")
                if isinstance(arguments, Mapping):
                    current = call.get("arguments")
                    if not isinstance(current, dict):
                        current = {}
                    current.update(arguments)
                    call["arguments"] = current
                elif isinstance(arguments, str):
                    try:
                        parsed = json.loads(arguments)
                    except json.JSONDecodeError:
                        parsed = None
                    if isinstance(parsed, Mapping):
                        current = call.get("arguments")
                        if not isinstance(current, dict):
                            current = {}
                        current.update(parsed)
                        call["arguments"] = current
                saw_tool_call = True
        if payload.get("done") is True:
            for item in flush_tool_calls():
                yield item
            pending_flushed = True
            if thinking_parts and not saw_tool_call and not (isinstance(message, Mapping) and message.get("content")):
                sequence += 1
                yield NormalizedStreamItem(StreamKind.TEXT, sequence, thinking="".join(thinking_parts))
            sequence += 1
            yield NormalizedStreamItem(StreamKind.USAGE, sequence, usage=_usage({
                "prompt_tokens": payload.get("prompt_eval_count"),
                "completion_tokens": payload.get("eval_count"),
            }))
            sequence += 1
            # Ollama reports "stop" even when the turn ends in a tool call, so
            # the observed calls decide the reason rather than done_reason,
            # unless generation was cut off by token length (done_reason="length").
            done_finish = _finish(payload.get("done_reason"))
            yield NormalizedStreamItem(
                StreamKind.FINISH,
                sequence,
                finish_reason=FinishReason.LENGTH if done_finish is FinishReason.LENGTH else (FinishReason.TOOL_CALLS if saw_tool_call else done_finish),
            )
    if not pending_flushed:
        yield from flush_tool_calls()


class HTTPProviderStreamTransport:
    """Small, injectable HTTP transport used only by the worker/runtime edge."""
    def __init__(self, base_url: str = "", api_key: str = "", model: str = "", *, provider: str = "openai", client: httpx.Client | None = None, num_ctx: int | None = None, risk_acknowledged_at: object = None) -> None:
        self.provider, self.base_url, self.model = provider, base_url.rstrip("/"), model
        self._api_key = api_key
        self._num_ctx = num_ctx
        self._risk_acknowledged_at = risk_acknowledged_at
        self._client = client or httpx.Client(timeout=_default_client_timeout(self.provider, self.base_url))
        self._owns_client = client is None
        self._closed = False
        self._active_response: httpx.Response | None = None
        self._claude_cli_provider: Any = None
        self.last_effort_adjustment: Any = None

    def __repr__(self) -> str:
        return f"HTTPProviderStreamTransport(provider={self.provider!r}, base_url={self.base_url!r}, model={self.model!r})"

    @staticmethod
    def _final_unit_start(messages: list[dict[str, object]]) -> int:
        """Index where the last tool-call unit begins.

        A tool-calling assistant message and the results answering it are one
        unit; a breakpoint inside it would be invalidated by the very next
        append. Everything before this index is settled.
        """
        def is_result(message: Mapping[str, object]) -> bool:
            if message.get("role") == "tool":
                return True
            content = message.get("content")
            return isinstance(content, list) and any(
                isinstance(block, Mapping) and block.get("type") == "tool_result" for block in content
            )

        index = len(messages) - 1
        while index > 0 and is_result(messages[index]):
            index -= 1
        return index

    @classmethod
    def _with_cache_breakpoints(cls, messages: list[dict[str, object]]) -> list[dict[str, object]]:
        """Mark the tail, and the most recent settled boundary before it.

        The tail alone is not enough: it stops matching as soon as the next
        message is appended, so a turn would write an entry per iteration and
        read none of them. The second mark sits on the last message of the
        previous unit, which the next request still shares, so there is always
        a live entry to hit.
        """
        marked = cls._with_cached_tail(messages)
        boundary = cls._final_unit_start(messages) - 1
        if boundary <= 0:
            return marked
        head = cls._with_cached_tail(marked[: boundary + 1])
        return [*head, *marked[boundary + 1 :]]

    @staticmethod
    def _with_cached_tail(messages: list[dict[str, object]]) -> list[dict[str, object]]:
        """Mark the last content block of the last message as a cache breakpoint.

        The conversation only ever grows by appending -- the same history
        (including every tool result) is resent on each loop iteration and on
        every later turn of the same conversation, and until now none of it
        was cached. Marking the tail lets Anthropic reuse the cached prefix
        for everything except what was just appended, instead of billing the
        whole growing transcript at full price on every call. Builds new
        list/dict objects rather than mutating in place: the runtime keeps and
        reuses these message dicts across iterations, and mutating one would
        leave a stray, stale cache_control marker on it once it is no longer
        the last message -- silently burning through the 4-breakpoint cap.
        """
        if not messages:
            return messages
        *head, last = messages
        content = last.get("content")
        if isinstance(content, str) and content:
            marked = {**last, "content": [{"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}]}
        elif isinstance(content, list) and content:
            new_content = [*content[:-1], {**content[-1], "cache_control": {"type": "ephemeral"}}]
            marked = {**last, "content": new_content}
        else:
            return messages
        return [*head, marked]

    @staticmethod
    def _normalize_anthropic_turn_roles(messages: list[dict[str, object]]) -> list[dict[str, object]]:
        """Ensure Anthropic messages start with a ``user`` message and merge consecutive plain-text ``assistant`` check-ins."""
        if not messages:
            return messages
        normalized: list[dict[str, object]] = []
        for item in messages:
            if (
                normalized
                and item.get("role") == "assistant"
                and normalized[-1].get("role") == "assistant"
                and isinstance(item.get("content"), str)
                and isinstance(normalized[-1].get("content"), str)
            ):
                prev_text = str(normalized[-1]["content"]).strip()
                curr_text = str(item["content"]).strip()
                merged = f"{prev_text}\n\n{curr_text}" if (prev_text and curr_text) else (prev_text or curr_text)
                normalized[-1] = {**normalized[-1], "content": merged}
            else:
                normalized.append(item)
        if normalized and normalized[0].get("role") == "assistant":
            normalized.insert(0, {"role": "user", "content": "[Proactive Pulse check-in]"})
        return normalized

    def _anthropic_request(self, messages: list, tools: list, tool_choice: object, requested: object) -> tuple[str, dict[str, str], dict[str, object]]:
        messages = project_messages(messages, "anthropic")
        system_items = [item for item in messages if item.get("role") == "system"]
        messages = [item for item in messages if item.get("role") != "system"]
        messages = self._normalize_anthropic_turn_roles(messages)
        messages = self._with_cache_breakpoints(messages)
        # Anthropic requires max_tokens, so an uncapped turn still has to
        # name a number here; every other provider simply omits the field.
        payload: dict[str, object] = {"model": self.model, "max_tokens": int(requested) if requested else ANTHROPIC_REQUIRED_MAX_TOKENS, "messages": messages, "stream": True}
        if system_items:
            # The first system item is the fixed agent prompt, byte-identical
            # across every iteration of a turn (and most turns of a
            # conversation) -- that is the part worth caching. Anything after
            # it (a context-budget trim marker, the final-iteration closing
            # instruction) is call-specific and would invalidate a cache
            # entry keyed on the whole joined string, so it stays out of the
            # cached prefix as separate, uncached blocks instead.
            payload["system"] = [
                {"type": "text", "text": str(item.get("content", "")), **({"cache_control": {"type": "ephemeral"}} if index == 0 else {})}
                for index, item in enumerate(system_items)
            ]
        if tools:
            projected = [
                {
                    "name": item.get("name") or item.get("function", {}).get("name"),
                    "description": item.get("description") or item.get("function", {}).get("description", ""),
                    "input_schema": item.get("input_schema") or item.get("function", {}).get("parameters", {}),
                }
                for item in tools
            ]
            projected[-1] = {**projected[-1], "cache_control": {"type": "ephemeral"}}
            payload["tools"] = projected
            if tool_choice is not None:
                payload["tool_choice"] = _anthropic_tool_choice(tool_choice)
        headers = {"x-api-key": self._api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
        return f"{self.base_url}/messages", headers, payload

    def _openai_request(self, messages: list, tools: list, tool_choice: object, requested: object) -> tuple[str, dict[str, str], dict[str, object]]:
        messages = project_messages(messages, "openai")
        payload: dict[str, object] = {
            "model": self.model, "messages": messages, "stream": True,
            # Without this an OpenAI-compatible stream omits usage entirely
            # and the turn records no tokens at all.
            "stream_options": {"include_usage": True},
        }
        # No cap configured means no cap sent: the provider then allows the
        # model its own maximum, instead of us cutting a long reply short.
        if requested:
            payload["max_tokens"] = int(requested)
        if tools:
            payload["tools"] = tools
            if tool_choice is not None:
                payload["tool_choice"] = dict(tool_choice) if isinstance(tool_choice, Mapping) else str(tool_choice)
        headers = {"content-type": "application/json"}
        if self._api_key:
            headers["authorization"] = f"Bearer {self._api_key}"
        return f"{self.base_url}/chat/completions", headers, payload

    @staticmethod
    def _ollama_messages(messages: list[dict[str, object]]) -> list[dict[str, object]]:
        """Adapt the internal tool history to Ollama's native chat shape."""
        tool_names: dict[str, str] = {}
        converted: list[dict[str, object]] = []
        for message in messages:
            role = message.get("role")
            if role == "assistant" and isinstance(message.get("tool_calls"), list):
                calls: list[dict[str, object]] = []
                for index, item in enumerate(message["tool_calls"]):
                    if not isinstance(item, Mapping):
                        continue
                    function = item.get("function") if isinstance(item.get("function"), Mapping) else {}
                    name = str(function.get("name") or "")
                    arguments = function.get("arguments")
                    if isinstance(arguments, str):
                        try:
                            arguments = json.loads(arguments)
                        except json.JSONDecodeError:
                            arguments = {}
                    if not isinstance(arguments, Mapping):
                        arguments = {}
                    call_id = item.get("id")
                    if call_id is not None and name:
                        tool_names[str(call_id)] = name
                    calls.append({
                        "type": "function",
                        "function": {"index": index, "name": name, "arguments": dict(arguments)},
                    })
                native_message: dict[str, object] = {"role": "assistant", "tool_calls": calls}
                content = message.get("content")
                if isinstance(content, str) and content:
                    native_message["content"] = content
                thinking = message.get("thinking")
                if isinstance(thinking, str) and thinking:
                    native_message["thinking"] = thinking
                converted.append(native_message)
                continue
            if role == "tool":
                call_id = str(message.get("tool_call_id") or "")
                converted.append({
                    "role": "tool",
                    "tool_name": tool_names.get(call_id) or str(message.get("tool_name") or call_id),
                    "content": str(message.get("content") or ""),
                })
                continue
            converted.append({k: v for k, v in message.items() if not str(k).startswith("_")})
        return converted

    def _ollama_request(self, messages: list, tools: list, tool_choice: object, requested: object) -> tuple[str, dict[str, str], dict[str, object]]:
        messages = project_messages(messages, "ollama")
        payload: dict[str, object] = {"model": self.model, "messages": self._ollama_messages(messages), "stream": True}
        options: dict[str, object] = {}
        # Ollama defaults to a 4096-token window regardless of what the model
        # can hold, which is well under this loop's system prompt plus tool
        # schemas. num_ctx is the whole reason the native API is used here.
        if self._num_ctx:
            options["num_ctx"] = int(self._num_ctx)
        if requested:
            options["num_predict"] = int(requested)
        if options:
            payload["options"] = options
        # The native API has no tool_choice. The runtime's closing "none"
        # iteration is honored by withholding the declarations entirely --
        # stricter than the hint every other provider gets.
        withheld = isinstance(tool_choice, str) and tool_choice.lower() == "none"
        if tools and not withheld:
            payload["tools"] = tools
        headers = {"content-type": "application/json"}
        if self._api_key:
            headers["authorization"] = f"Bearer {self._api_key}"
        return f"{self.base_url}/api/chat", headers, payload

    def _request_for(
        self,
        messages: list,
        tools: list,
        tool_choice: object,
        requested: object,
        effort: object = None,
        *,
        wire_map: Any = None,
        disable_thinking: bool = False,
    ) -> tuple[str, dict[str, str], dict[str, object]]:
        self.last_effort_adjustment = None
        if wire_map is None:
            from .tool_wire_names import WireToolNameMap

            wire_map = WireToolNameMap()
        wire_map.register_from_tools_and_messages(tools, messages)
        if isinstance(tool_choice, Mapping):
            tool_choice = wire_map.translate_tool_choice(tool_choice)
        messages = wire_map.translate_messages(messages)
        tools = wire_map.translate_tools(tools)
        if self.provider == "anthropic":
            endpoint, headers, payload = self._anthropic_request(messages, tools, tool_choice, requested)
        elif self.provider == "ollama":
            endpoint, headers, payload = self._ollama_request(messages, tools, tool_choice, requested)
        else:
            endpoint, headers, payload = self._openai_request(messages, tools, tool_choice, requested)
        if self.provider == "anthropic":
            tc = payload.get("tool_choice")
            if isinstance(tc, Mapping) and str(tc.get("type") or "").lower() in {"any", "tool"}:
                from .effort import normalize_effort
                from .effort_levels import EffortAdjustment

                req_level = normalize_effort(effort)
                if req_level is not None:
                    self.last_effort_adjustment = EffortAdjustment(
                        requested=req_level,
                        applied=None,
                        reason="forced_tool_choice",
                    )
                payload.pop("thinking", None)
                payload.pop("output_config", None)
                return endpoint, headers, payload
        apply_effort(
            self.provider,
            payload,
            effort,
            explicit_cap=requested,
            model_id=self.model,
            disable_thinking=bool(disable_thinking),
        )
        return endpoint, headers, payload

    def stream(self, request: Mapping[str, object], *, cancel_check: Any = None) -> Iterator[NormalizedStreamItem]:
        from agentos.providers.cli_registry import cli_adapter_for

        effective_cancel = cancel_check or (
            request.get("cancel_check")
            if isinstance(request, Mapping) and callable(request.get("cancel_check"))
            else None
        )
        if self._closed:
            return

        idle_raw = request.get("idle_timeout_seconds") if isinstance(request, Mapping) else None
        idle_timeout = (
            float(idle_raw)
            if isinstance(idle_raw, (int, float)) and not isinstance(idle_raw, bool) and float(idle_raw) > 0
            else None
        )
        wall_raw = request.get("max_wall_clock_seconds") if isinstance(request, Mapping) else None
        wall_timeout = (
            float(wall_raw)
            if isinstance(wall_raw, (int, float)) and not isinstance(wall_raw, bool) and float(wall_raw) > 0
            else None
        )

        request_ack = (
            request.get("risk_acknowledged_at")
            if isinstance(request, Mapping) and "risk_acknowledged_at" in request
            else self._risk_acknowledged_at
        )
        cli_adapter = cli_adapter_for(
            self.provider,
            self.base_url,
            risk_acknowledged_at=request_ack,
        )
        if self.provider in {"openai-codex", "google-antigravity"} and cli_adapter is None:
            raise ValueError(
                "É necessário aceitar o aviso de risco dos Termos de Uso para ativar o Antigravity."
                if self.provider == "google-antigravity"
                else f"Provider '{self.provider}' is not available."
            )
        if cli_adapter is not None:
            from agentos.provider_catalog.claude_code import (
                stream_claude_code_bridge as _facade_stream_claude_code_bridge,
            )
            import agentos.providers.claude_cli as _claude_cli_pkg
            import agentos.providers.claude_cli.provider as _claude_cli_provider_mod
            from agentos.providers.claude_cli import (
                is_claude_cli_bridge_url,
                stream_claude_code_bridge as _default_stream_claude_code_bridge,
            )

            if self.provider == "anthropic" and is_claude_cli_bridge_url(self.base_url):
                hook = stream_claude_code_bridge or (
                    _facade_stream_claude_code_bridge
                    if _facade_stream_claude_code_bridge is not _default_stream_claude_code_bridge
                    else None
                )
                if hook is not None:
                    yield from hook(
                        request=request,
                        base_url=self.base_url,
                        model=self.model,
                        messages=list(request.get("messages") or []),  # type: ignore[arg-type]
                        tools=list(request.get("tools") or []),  # type: ignore[arg-type]
                        tool_choice=request.get("tool_choice"),
                        effort=str(request.get("effort")) if request.get("effort") is not None else None,
                        cancel_check=effective_cancel,
                    )
                    return
            provider_cls = (
                _claude_cli_provider_mod.ClaudeCliProvider
                if _claude_cli_provider_mod.ClaudeCliProvider is not _claude_cli_pkg.ClaudeCliProvider
                else _claude_cli_pkg.ClaudeCliProvider
            )
            if (
                self._claude_cli_provider is None
                or getattr(self._claude_cli_provider, "base_url", None) != self.base_url
                or getattr(self._claude_cli_provider, "model", None) != self.model
                or getattr(getattr(self._claude_cli_provider, "_adapter", None), "name", None)
                != getattr(cli_adapter, "name", None)
            ):
                if self._claude_cli_provider is not None:
                    closer = getattr(self._claude_cli_provider, "close", None)
                    if callable(closer):
                        closer()
                self._claude_cli_provider = provider_cls(
                    base_url=self.base_url,
                    model=self.model,
                    adapter=cli_adapter,
                )
            yield from self._claude_cli_provider.stream(
                request,
                cancel_check=effective_cancel,
            )
            return
        if self.provider == "opencode":
            from agentos.provider_catalog.opencode import is_opencode_cloud, stream_opencode_bridge

            if not is_opencode_cloud(self.base_url):
                if effective_cancel is not None and effective_cancel():
                    return
                bridge_timeout = min(
                    val for val in (180.0, idle_timeout, wall_timeout) if val is not None
                )
                yield from stream_opencode_bridge(
                    base_url=self.base_url,
                    model=self.model,
                    messages=list(request.get("messages") or []),  # type: ignore[arg-type]
                    tools=list(request.get("tools") or []),  # type: ignore[arg-type]
                    tool_choice=request.get("tool_choice"),
                    client=self._client,
                    timeout=bridge_timeout,
                    cancel_check=effective_cancel,
                )
                return
        if effective_cancel is not None and effective_cancel():
            return
        from .tool_wire_names import WireToolNameMap

        wire_map = WireToolNameMap()
        endpoint, headers, payload = self._request_for(
            list(request.get("messages") or []),
            list(request.get("tools") or []),
            request.get("tool_choice"),
            request.get("max_output_tokens"),
            request.get("effort"),
            wire_map=wire_map,
            disable_thinking=bool(request.get("disable_thinking")),
        )
        if self.last_effort_adjustment is not None:
            notify_adj = request.get("on_effort_adjusted")
            if callable(notify_adj):
                try:
                    notify_adj(self.last_effort_adjustment, self.model)
                except Exception:  # noqa: BLE001 - adjustment notice never stops a stream
                    pass
        stream_kwargs: dict[str, Any] = {"headers": headers, "json": payload}
        if idle_timeout is not None:
            stream_kwargs["timeout"] = httpx.Timeout(
                connect=min(15.0, idle_timeout),
                read=idle_timeout,
                write=min(30.0, idle_timeout),
                pool=min(15.0, idle_timeout),
            )
        started = time.monotonic()
        last_activity = started

        def _is_cancelled() -> bool:
            return self._closed or (effective_cancel is not None and bool(effective_cancel()))

        def _cancellable_lines(raw_lines: Iterable[str]) -> Iterator[str]:
            nonlocal last_activity
            for line in raw_lines:
                if _is_cancelled():
                    return
                now = time.monotonic()
                if wall_timeout is not None and (now - started) > wall_timeout:
                    raise TimeoutError("provider stream exceeded wall timeout")
                if idle_timeout is not None and (now - last_activity) > idle_timeout:
                    raise TimeoutError("provider stream exceeded idle timeout")
                last_activity = now
                yield line

        try:
            with self._client.stream("POST", endpoint, **stream_kwargs) as response:
                self._active_response = response
                try:
                    if _is_cancelled():
                        return
                    if response.status_code >= 400:
                        response.read()
                    try:
                        response.raise_for_status()
                    except httpx.HTTPStatusError as error:
                        rejected = _classify_http_rejection(error.response)
                        if rejected is not None:
                            raise rejected from error
                        raise
                    limit = project_rate_limit_headers(response.headers)
                    has_limit = any(value is not None for value in (limit.remaining, limit.reset_after_seconds, limit.limit))
                    pending_limit = NormalizedStreamItem(StreamKind.RATE_LIMIT, 1, rate_limit=limit) if has_limit else None
                    bounded_lines = _cancellable_lines(response.iter_lines())
                    events = (
                        normalize_ndjson(bounded_lines) if self.provider == "ollama"
                        else normalize_sse(bounded_lines, provider=self.provider)
                    )
                    emitted_any = False
                    has_wire_translations = wire_map.has_translations()
                    pending_tool_names: dict[str, str] = {}
                    pending_tool_items: dict[str, list[NormalizedStreamItem]] = {}

                    def _flush_pending_tool(target_cid: str) -> list[NormalizedStreamItem]:
                        buffered = pending_tool_items.pop(target_cid, [])
                        acc = pending_tool_names.pop(target_cid, "")
                        if not buffered:
                            return []
                        resolved = wire_map.to_internal(acc) if acc else None
                        out: list[NormalizedStreamItem] = []
                        for idx, buf_item in enumerate(buffered):
                            out.append(replace(buf_item, tool_name=resolved if idx == 0 else None))
                        return out

                    def _flush_all_pending_tools() -> list[NormalizedStreamItem]:
                        out: list[NormalizedStreamItem] = []
                        for target_cid in list(pending_tool_items.keys()):
                            out.extend(_flush_pending_tool(target_cid))
                        return out

                    for item in events:
                        if _is_cancelled():
                            return
                        if wall_timeout is not None and (time.monotonic() - started) > wall_timeout:
                            raise TimeoutError("provider stream exceeded wall timeout")
                        if not emitted_any and item.sequence == 1 and item.kind is StreamKind.ERROR:
                            rejected = _classify_stream_error_item(item)
                            if rejected is not None:
                                raise rejected
                        if pending_limit is not None:
                            yield pending_limit
                            pending_limit = None
                        emitted_any = True
                        adjusted = replace(item, sequence=item.sequence + (1 if has_limit else 0))
                        if adjusted.kind is StreamKind.TOOL_CALL and has_wire_translations:
                            cid = adjusted.tool_call_id or ""
                            if adjusted.tool_name:
                                acc = pending_tool_names.get(cid, "") + adjusted.tool_name
                                if wire_map.is_translated_prefix(acc):
                                    pending_tool_names[cid] = acc
                                    pending_tool_items.setdefault(cid, []).append(adjusted)
                                    continue
                                buffered = pending_tool_items.pop(cid, [])
                                pending_tool_names.pop(cid, None)
                                resolved = wire_map.to_internal(acc)
                                if buffered:
                                    for idx, buf_item in enumerate(buffered):
                                        yield replace(buf_item, tool_name=resolved if idx == 0 else None)
                                    yield replace(adjusted, tool_name=None)
                                else:
                                    yield replace(adjusted, tool_name=resolved)
                                continue
                            if cid in pending_tool_items:
                                for flushed in _flush_pending_tool(cid):
                                    yield flushed
                            yield adjusted
                            continue
                        if pending_tool_items:
                            for flushed in _flush_all_pending_tools():
                                yield flushed
                        translated_name = (
                            wire_map.to_internal(adjusted.tool_name)
                            if adjusted.kind is StreamKind.TOOL_CALL and adjusted.tool_name
                            else adjusted.tool_name
                        )
                        yield replace(adjusted, tool_name=translated_name)
                    if pending_tool_items and not _is_cancelled():
                        for flushed in _flush_all_pending_tools():
                            yield flushed
                    if pending_limit is not None and not _is_cancelled():
                        yield pending_limit
                finally:
                    if self._active_response is response:
                        self._active_response = None
        except httpx.TimeoutException as error:
            if _is_cancelled():
                return
            if idle_timeout is not None or wall_timeout is not None:
                raise TimeoutError("provider stream timed out") from error
            raise ProviderKeyRejected(str(error)) from error
        except (httpx.TransportError, RuntimeError) as error:
            if _is_cancelled():
                return
            if isinstance(error, httpx.TransportError):
                raise ProviderKeyRejected(str(error)) from error
            raise

    def close(self) -> None:
        self._closed = True
        response = self._active_response
        self._active_response = None
        if response is not None:
            try:
                response.close()
            except Exception:
                pass
        if self._claude_cli_provider is not None:
            self._claude_cli_provider.close()
            self._claude_cli_provider = None
        if self._owns_client:
            self._client.close()


__all__ = [
    "MALFORMED_TEXT_TOOL_CALL",
    "ANTHROPIC_REQUIRED_MAX_TOKENS",
    "DEFAULT_HTTP_TIMEOUT_SECONDS",
    "HTTPProviderStreamTransport",
    "OLLAMA_LOCAL_READ_TIMEOUT_SECONDS",
    "NormalizedStreamEvent",
    "NormalizedStreamItem",
    "ProviderKeyRejected",
    "RateLimitInfo",
    "StreamKind",
    "_classify_http_rejection",
    "_classify_stream_error_item",
    "normalize_ndjson",
    "normalize_sse",
    "project_messages",
    "project_rate_limit_headers",
]
