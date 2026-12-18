"""Unified model resolution, CLI-capable single-shot invocation, and circuit breaker for Orin Pulse.

Resolution order (strict):
1. ``(provider, model_id)`` of the Pulse's primary conversation (``pulse.primary_conversation_id``)
2. ``(pulse.reflection_provider, pulse.reflection_model_id)``
3. ``resolve_orin_auto(...)`` — always logged / signaled as fallback.

Providers that fail with connection/availability errors (e.g. local Ollama down with
WinError 10061, unreachable host, missing CLI binary) are excluded for 30 minutes via an
in-process circuit breaker so Pulse cycles stop burning retries and latency on dead endpoints.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
import errno
import logging
import re
import threading
import time
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.engine import Engine

from agentos.agentic.transport_factory import build_provider_transport
from agentos.persistence.postgres.schema import conversations
from agentos.provider_catalog.pricing import estimate_cost_usd
from agentos.shared_pool.auto_router import (
    AutoRouteResolution,
    RouteSource,
    TaskTier,
    is_auto_selection,
    resolve_orin_auto,
)
from agentos.shared_pool.budget import SharedPoolDailyLimitReached, SharedPoolMeteredTransport

from .models import PulseInstance

_LOGGER = logging.getLogger("agentos.pulse.model_route")

DEFAULT_CIRCUIT_BREAKER_TTL_SECONDS = 30.0 * 60.0  # 30 minutes
SHORT_BUSY_CIRCUIT_BREAKER_TTL_SECONDS = 5.0 * 60.0  # 5 minutes (after repeated busy/timeout deferrals)
_DEFAULT_SINGLE_SHOT_TIMEOUT_SECONDS = 90.0
_DEFAULT_CLI_SLOT_WAIT_SECONDS = 15.0

_CONNECTION_ERROR_MARKERS: tuple[str, ...] = (
    "10061",
    "winerror 10061",
    "connection refused",
    "connectionrefusederror",
    "failed to establish a new connection",
    "actively refused",
    "cannot connect",
    "could not connect",
    "name or service not known",
    "getaddrinfo failed",
    "network is unreachable",
    "host is unreachable",
    "no route to host",
    "was not found on this machine",
)

_TRANSIENT_BUSY_OR_TIMEOUT_MARKERS: tuple[str, ...] = (
    "btw_slot_timeout",
    "slot_timeout",
    "slot_wait_timeout",
    "slot timeout",
    "timed out",
    "timeouterror",
    "readtimeout",
    "connecttimeout",
    "read timed out",
    "rate limit",
    "too many requests",
    "overloaded",
    "temporarily unavailable",
    "server busy",
)

_HTTP_429_STATUS_RE = re.compile(
    r"(?i)(?:\bhttp(?:/\d(?:\.\d)?)?\s+(?:status\s+)?429\b|\bstatus(?:[\s_]+code)?\s*[:=]?\s*429\b|\berror(?:[\s_]+code)?\s*[:=]?\s*429\b|\b429\s+too\s+many\b|\bcode\s*[:=]?\s*429\b)"
)

_UNAVAILABLE_PROVIDER_MARKERS: tuple[str, ...] = (
    "provider credential is missing",
    "credential is missing",
    "missing credential",
    "api key is missing",
    "provider unavailable",
    "provider is disabled",
    "not configured",
    "risk_acknowledged",
    "was not found on this machine",
)


def is_transient_busy_or_timeout(exc_or_message: object) -> bool:
    """Return True when the provider is merely busy or slow (timeout / CLI slot wait / rate-limit).

    Busy/slow errors MUST NOT trip the circuit breaker and MUST defer the cycle instead of silently
    switching away from the user's chosen Pulse chat model.
    """
    if isinstance(exc_or_message, TimeoutError):
        return True
    if isinstance(exc_or_message, OSError):
        err_no = getattr(exc_or_message, "errno", None)
        win_err = getattr(exc_or_message, "winerror", None)
        if win_err == 10060 or err_no == errno.ETIMEDOUT:
            return True
    if isinstance(exc_or_message, BaseException):
        cause = getattr(exc_or_message, "__cause__", None)
        if cause is not None and cause is not exc_or_message and is_transient_busy_or_timeout(cause):
            return True
        context = getattr(exc_or_message, "__context__", None)
        if context is not None and context is not exc_or_message and is_transient_busy_or_timeout(context):
            return True
    text = f"{type(exc_or_message).__name__}: {exc_or_message}".lower()
    if any(marker in text for marker in _TRANSIENT_BUSY_OR_TIMEOUT_MARKERS):
        return True
    return bool(_HTTP_429_STATUS_RE.search(text))


def is_connection_failure(exc_or_message: object) -> bool:
    """Return True ONLY when an exception/error indicates a genuinely dead/unreachable provider endpoint.

    Never returns True for timeouts, CLI slot timeouts, or missing user credentials.
    """
    if is_transient_busy_or_timeout(exc_or_message):
        return False
    text = f"{type(exc_or_message).__name__}: {exc_or_message}".lower()
    if "credential" in text or "api key" in text or "provider unavailable" in text:
        return False
    if isinstance(exc_or_message, (ConnectionRefusedError, ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
        return True
    if isinstance(exc_or_message, ConnectionError):
        return True
    if isinstance(exc_or_message, OSError):
        err_no = getattr(exc_or_message, "errno", None)
        win_err = getattr(exc_or_message, "winerror", None)
        if win_err in (10061, 10064, 10065, 11001):
            return True
        if err_no in (
            errno.ECONNREFUSED,
            errno.ECONNRESET,
            errno.EHOSTUNREACH,
            errno.ENETUNREACH,
        ):
            return True
    if isinstance(exc_or_message, BaseException):
        cause = getattr(exc_or_message, "__cause__", None)
        if cause is not None and cause is not exc_or_message and is_connection_failure(cause):
            return True
        context = getattr(exc_or_message, "__context__", None)
        if context is not None and context is not exc_or_message and is_connection_failure(context):
            return True
    return any(marker in text for marker in _CONNECTION_ERROR_MARKERS)


def is_provider_unavailable_error(exc_or_message: object) -> bool:
    """Return True when the provider is genuinely unavailable (dead endpoint, missing credential, or disabled)."""
    if is_transient_busy_or_timeout(exc_or_message):
        return False
    if is_connection_failure(exc_or_message):
        return True
    text = f"{type(exc_or_message).__name__}: {exc_or_message}".lower()
    return any(marker in text for marker in _UNAVAILABLE_PROVIDER_MARKERS)


class ProviderCircuitBreaker:
    """Thread-safe in-memory circuit breaker keyed by ``(user_id, provider)`` for ``ttl_seconds``."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_CIRCUIT_BREAKER_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl_seconds = max(1.0, float(ttl_seconds))
        self._clock = clock
        self._lock = threading.Lock()
        self._tripped: dict[tuple[str, str], tuple[float, str]] = {}

    @property
    def ttl_seconds(self) -> float:
        return self._ttl_seconds

    @staticmethod
    def _key(provider: str, user_id: str | None) -> tuple[str, str] | None:
        clean_p = str(provider or "").strip().lower()
        if not clean_p or clean_p == "auto":
            return None
        clean_u = str(user_id or "*").strip() or "*"
        return (clean_u, clean_p)

    def trip(
        self,
        provider: str,
        reason: str = "connection_error",
        *,
        user_id: str | None = None,
        now: float | None = None,
        ttl_seconds: float | None = None,
    ) -> None:
        key = self._key(provider, user_id)
        if key is None:
            return
        ts = self._clock() if now is None else float(now)
        eff_ttl = self._ttl_seconds if ttl_seconds is None else max(1.0, float(ttl_seconds))
        until = ts + eff_ttl
        with self._lock:
            self._tripped[key] = (until, str(reason or "connection_error")[:200])
        _LOGGER.warning(
            "Pulse circuit breaker opened for user=%s provider=%s for %.0fs (reason=%s)",
            key[0],
            key[1],
            eff_ttl,
            str(reason or "connection_error")[:120],
        )

    def record_success(self, provider: str, *, user_id: str | None = None) -> None:
        key = self._key(provider, user_id)
        if key is None:
            return
        with self._lock:
            self._tripped.pop(key, None)

    def is_open(self, provider: str, *, user_id: str | None = None, now: float | None = None) -> bool:
        key = self._key(provider, user_id)
        if key is None:
            return False
        ts = self._clock() if now is None else float(now)
        with self._lock:
            entry = self._tripped.get(key)
            if entry is None:
                return False
            if ts >= entry[0]:
                self._tripped.pop(key, None)
                return False
            return True

    def excluded_providers(self, *, user_id: str | None = None, now: float | None = None) -> tuple[str, ...]:
        ts = self._clock() if now is None else float(now)
        clean_u = str(user_id or "*").strip() or "*"
        with self._lock:
            expired = [k for k, (until, _) in self._tripped.items() if ts >= until]
            for k in expired:
                self._tripped.pop(k, None)
            return tuple(sorted({p for (u, p) in self._tripped if u == clean_u}))

    def reset(self) -> None:
        with self._lock:
            self._tripped.clear()


PULSE_PROVIDER_CIRCUIT_BREAKER = ProviderCircuitBreaker()


@dataclass(frozen=True, slots=True)
class PulseModelRoute:
    """Resolved provider/model route for a Pulse background or reply operation."""

    provider: str
    model_id: str
    source: RouteSource
    task_tier: TaskTier
    origin: str  # "primary_conversation" | "reflection_config" | "auto_router"
    fallback_used: bool = False
    fallback_reason: str | None = None
    base_url: str | None = None

    def to_auto_route(self) -> AutoRouteResolution:
        return AutoRouteResolution(
            provider=self.provider,
            model_id=self.model_id,
            source=self.source,
            task_tier=self.task_tier,
            base_url=self.base_url,
        )


def _lookup_primary_conversation_model(
    engine: Engine,
    user_id: str,
    pulse: PulseInstance,
) -> tuple[str, str] | None:
    conv_id = str(pulse.primary_conversation_id or "").strip()
    if not conv_id:
        return None
    with engine.connect() as conn:
        row = (
            conn.execute(
                select(conversations.c.provider, conversations.c.model_id).where(
                    conversations.c.conversation_id == conv_id,
                    conversations.c.user_id == user_id,
                )
            )
            .mappings()
            .first()
        )
    if not row:
        return None
    provider = str(row.get("provider") or "").strip().lower()
    model_id = str(row.get("model_id") or "").strip()
    if not provider or not model_id or is_auto_selection(provider, model_id):
        return None
    return provider, model_id


def resolve_pulse_model_route(
    engine: Engine,
    user_id: str,
    pulse: PulseInstance,
    *,
    task_tier: TaskTier = "pulse_reflect",
    exclude_providers: Iterable[str] = (),
    circuit_breaker: ProviderCircuitBreaker | None = None,
    auto_resolver: Callable[..., AutoRouteResolution] | None = None,
    now: datetime | None = None,
) -> PulseModelRoute:
    """Resolve the single unified model route for Pulse operations.

    Order:
    1. Primary Pulse conversation's ``(provider, model_id)``
    2. ``(pulse.reflection_provider, pulse.reflection_model_id)``
    3. ``resolve_orin_auto(...)`` (logged with ``fallback_used=True``)
    """
    breaker = circuit_breaker if circuit_breaker is not None else PULSE_PROVIDER_CIRCUIT_BREAKER
    excluded: set[str] = {str(p or "").strip().lower() for p in exclude_providers if str(p or "").strip()}
    excluded.update(breaker.excluded_providers(user_id=user_id))

    skipped_primary_reason: str | None = None

    # 1) Primary Pulse conversation model
    conv_model = _lookup_primary_conversation_model(engine, user_id, pulse)
    if conv_model is not None:
        conv_provider, conv_model_id = conv_model
        if conv_provider not in excluded:
            return PulseModelRoute(
                provider=conv_provider,
                model_id=conv_model_id,
                source="user_provider",
                task_tier=task_tier,
                origin="primary_conversation",
                fallback_used=False,
            )
        skipped_primary_reason = f"primary_conversation_provider_excluded:{conv_provider}"

    # 2) Explicit reflection_provider / reflection_model_id on the Pulse instance
    refl_provider = str(pulse.reflection_provider or "").strip().lower()
    refl_model = str(pulse.reflection_model_id or "").strip()
    if refl_provider and refl_model and not is_auto_selection(refl_provider, refl_model):
        if refl_provider not in excluded:
            used_fallback = skipped_primary_reason is not None
            if used_fallback:
                _LOGGER.info(
                    "Pulse model route fell back to reflection_config (%s/%s) for pulse=%s (%s)",
                    refl_provider,
                    refl_model,
                    pulse.pulse_id,
                    skipped_primary_reason,
                )
            return PulseModelRoute(
                provider=refl_provider,
                model_id=refl_model,
                source="user_provider",
                task_tier=task_tier,
                origin="reflection_config",
                fallback_used=used_fallback,
                fallback_reason=skipped_primary_reason,
            )
        skipped_primary_reason = skipped_primary_reason or f"reflection_provider_excluded:{refl_provider}"

    # 3) Fallback to resolve_orin_auto
    resolver_fn = auto_resolver if callable(auto_resolver) else resolve_orin_auto
    auto_route = resolver_fn(
        engine,
        user_id=user_id,
        task_tier=task_tier,
        preferred_provider=None if (refl_provider in excluded or is_auto_selection(refl_provider)) else (refl_provider or None),
        preferred_model_id=None if (refl_provider in excluded or is_auto_selection(refl_provider, refl_model)) else (refl_model or None),
        exclude_providers=sorted(excluded),
        now=now,
    )
    fallback_reason = skipped_primary_reason or "no_pulse_chat_model_configured"
    _LOGGER.info(
        "Pulse model route fell back to resolve_orin_auto (%s/%s, source=%s) for user=%s pulse=%s reason=%s",
        auto_route.provider,
        auto_route.model_id,
        auto_route.source,
        user_id,
        pulse.pulse_id,
        fallback_reason,
    )
    return PulseModelRoute(
        provider=auto_route.provider,
        model_id=auto_route.model_id,
        source=auto_route.source,
        task_tier=auto_route.task_tier,
        origin="auto_router",
        fallback_used=True,
        fallback_reason=fallback_reason,
        base_url=auto_route.base_url,
    )


_LAST_RESORT_REPLY_MODEL = "gpt-4o-mini"


def resolve_pulse_reply_model(
    engine: Engine,
    user_id: str,
    pulse: PulseInstance,
    *,
    task_tier: TaskTier = "chat",
    circuit_breaker: ProviderCircuitBreaker | None = None,
) -> tuple[str, str]:
    """Resolve ``(provider, model_id)`` for Pulse replies and orchestration turns via unified route + auto-router."""
    try:
        route = resolve_pulse_model_route(
            engine,
            user_id,
            pulse,
            task_tier=task_tier,
            circuit_breaker=circuit_breaker,
        )
        return route.provider, route.model_id
    except Exception as exc:
        _LOGGER.warning(
            "resolve_pulse_reply_model route resolution failed for user=%s pulse=%s (%s); falling back to resolve_orin_auto",
            user_id,
            pulse.pulse_id,
            exc,
        )
        try:
            auto_route = resolve_orin_auto(
                engine,
                user_id=user_id,
                task_tier=task_tier,
            )
            return auto_route.provider, auto_route.model_id
        except Exception as auto_exc:
            # Same last resort as before the unified route: the reply turn is still created
            # (and fails visibly in the conversation) instead of the whole action raising.
            _LOGGER.warning(
                "resolve_pulse_reply_model auto-router failed for user=%s pulse=%s (%s); "
                "using last-resort openai/%s",
                user_id,
                pulse.pulse_id,
                auto_exc,
                _LAST_RESORT_REPLY_MODEL,
            )
            return "openai", _LAST_RESORT_REPLY_MODEL


@dataclass(frozen=True, slots=True)
class PulseSingleShotResult:
    text: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float | None = None
    metered_by_transport: bool = False
    route: PulseModelRoute | None = None
    skipped_reason: str | None = None
    error_detail: str | None = None
    connection_failed: bool = False
    transient_busy: bool = False
    provider_unavailable: bool = False


def invoke_pulse_single_shot(
    engine: Engine,
    *,
    user_id: str,
    pulse: PulseInstance,
    system_prompt: str,
    user_prompt: str,
    task_tier: TaskTier = "pulse_reflect",
    max_output_tokens: int = 1200,
    timeout_seconds: float = _DEFAULT_SINGLE_SHOT_TIMEOUT_SECONDS,
    turn_id_prefix: str = "pulse-shot",
    route: AutoRouteResolution | PulseModelRoute | None = None,
    circuit_breaker: ProviderCircuitBreaker | None = None,
    transport_builder: Callable[..., Any] | None = None,
) -> PulseSingleShotResult:
    """Execute a single text-only LLM call through the Pulse transport (supports HTTP and CLI providers).

    Works transparently with both HTTP transports (OpenAI/Anthropic/OpenRouter/Ollama/SharedPool)
    and subscription CLI providers (``google-antigravity``, ``openai-codex``, ``anthropic`` CLI bridge)
    because ``build_provider_transport`` returns ``ClaudeCliProvider`` which implements ``stream(request)``
    with ``tools=[]`` and ``tool_choice="none"``.
    """
    breaker = circuit_breaker if circuit_breaker is not None else PULSE_PROVIDER_CIRCUIT_BREAKER

    resolved_route: PulseModelRoute | None
    if isinstance(route, PulseModelRoute):
        resolved_route = route
    elif isinstance(route, AutoRouteResolution):
        resolved_route = PulseModelRoute(
            provider=route.provider,
            model_id=route.model_id,
            source=route.source,
            task_tier=route.task_tier,
            origin="auto_router",
            fallback_used=False,
            base_url=route.base_url,
        )
    else:
        resolved_route = None

    if resolved_route is None or not str(resolved_route.provider or "").strip() or not str(resolved_route.model_id or "").strip():
        return PulseSingleShotResult(skipped_reason="reflection_unavailable")

    transport: Any = None
    builder_fn = transport_builder if callable(transport_builder) else build_provider_transport
    try:
        transport = builder_fn(
            engine,
            user_id=user_id,
            provider=resolved_route.provider,
            model_id=resolved_route.model_id,
            task_tier=task_tier,
            force_shared_pool=(resolved_route.source == "shared_pool"),
        )
    except SharedPoolDailyLimitReached:
        return PulseSingleShotResult(route=resolved_route, skipped_reason="shared_pool_daily_limit_reached")
    except Exception as exc:
        busy = is_transient_busy_or_timeout(exc)
        conn_fail = (not busy) and is_connection_failure(exc)
        unavail = (not busy) and is_provider_unavailable_error(exc)
        if conn_fail:
            breaker.trip(resolved_route.provider, str(exc), user_id=user_id)
        _LOGGER.warning(
            "Pulse transport unavailable for user=%s pulse=%s provider=%s model=%s (busy=%s, conn_fail=%s): %s",
            user_id,
            pulse.pulse_id,
            resolved_route.provider,
            resolved_route.model_id,
            busy,
            conn_fail,
            exc,
        )
        return PulseSingleShotResult(
            route=resolved_route,
            skipped_reason="provider_busy_or_timeout" if busy else "reflection_unavailable",
            error_detail=str(exc)[:240],
            connection_failed=conn_fail,
            transient_busy=busy,
            provider_unavailable=unavail or (not busy),
        )

    if transport is None:
        return PulseSingleShotResult(route=resolved_route, skipped_reason="reflection_unavailable")

    request: dict[str, Any] = {
        "turn_id": f"{turn_id_prefix}-{pulse.pulse_id}-{uuid.uuid4().hex[:8]}",
        "provider": resolved_route.provider,
        "model": resolved_route.model_id,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "tools": [],
        "tool_choice": "none",
        "max_output_tokens": max(64, int(max_output_tokens)),
        "idle_timeout_seconds": float(timeout_seconds),
        "max_wall_clock_seconds": float(timeout_seconds),
        "slot_wait_timeout_seconds": _DEFAULT_CLI_SLOT_WAIT_SECONDS,
    }

    metered_by_transport = isinstance(transport, SharedPoolMeteredTransport)
    parts: list[str] = []
    input_tokens = 0
    output_tokens = 0
    total_tokens_reported = 0
    cost_usd: float | None = None
    deadline = time.monotonic() + float(timeout_seconds)

    try:
        stream_fn = getattr(transport, "stream", None)
        complete_fn = getattr(transport, "complete", None)
        if callable(stream_fn):
            from agentos.agentic.provider_stream import StreamKind
            from agentos.agentic.runtime import AgenticTurnRuntime

            stream = stream_fn(request)
            try:
                for raw in stream:
                    if time.monotonic() > deadline:
                        raise TimeoutError("Pulse single-shot invocation timed out")
                    event = AgenticTurnRuntime._coerce(raw)
                    if event.kind is StreamKind.ERROR:
                        err_code = (
                            event.error_code
                            or getattr(event.error, "code", None)
                            or "provider_error"
                        )
                        err_msg = getattr(event.error, "message", None) or str(err_code)
                        raise RuntimeError(f"provider error ({err_code}): {err_msg}")
                    if event.kind is StreamKind.TEXT and event.text:
                        parts.append(str(event.text))
                    if event.usage is not None:
                        if event.usage.input_tokens is not None:
                            input_tokens = max(input_tokens, int(event.usage.input_tokens))
                        if event.usage.output_tokens is not None:
                            output_tokens = max(output_tokens, int(event.usage.output_tokens))
                        raw_total = getattr(event.usage, "total_tokens", None)
                        if raw_total is not None:
                            total_tokens_reported = max(total_tokens_reported, int(raw_total))
                    if event.cost is not None:
                        raw_cost = getattr(event.cost, "total_usd", event.cost)
                        if raw_cost is not None:
                            cost_usd = max(cost_usd or 0.0, float(raw_cost))
            finally:
                stream_closer = getattr(stream, "close", None)
                if callable(stream_closer):
                    try:
                        stream_closer()
                    except Exception:
                        _LOGGER.debug("could not close pulse single-shot stream", exc_info=True)
        elif callable(complete_fn):
            reply = complete_fn(request)
            if isinstance(reply, Mapping):
                parts.append(str(reply.get("text") or reply.get("content") or ""))
                input_tokens = max(0, int(reply.get("input_tokens") or 0))
                output_tokens = max(0, int(reply.get("output_tokens") or 0))
                total_tokens_reported = max(0, int(reply.get("total_tokens") or 0))
                raw_cost = reply.get("cost_usd")
                cost_usd = float(raw_cost) if raw_cost is not None else None
            else:
                parts.append(str(getattr(reply, "text", "") or ""))
                input_tokens = max(0, int(getattr(reply, "input_tokens", 0) or 0))
                output_tokens = max(0, int(getattr(reply, "output_tokens", 0) or 0))
                total_tokens_reported = max(0, int(getattr(reply, "total_tokens", 0) or 0))
                raw_cost = getattr(reply, "cost_usd", None)
                cost_usd = float(raw_cost) if raw_cost is not None else None
        else:
            return PulseSingleShotResult(route=resolved_route, skipped_reason="reflection_unavailable")
    except SharedPoolDailyLimitReached:
        return PulseSingleShotResult(route=resolved_route, skipped_reason="shared_pool_daily_limit_reached")
    except Exception as exc:
        busy = is_transient_busy_or_timeout(exc)
        conn_fail = (not busy) and is_connection_failure(exc)
        unavail = (not busy) and is_provider_unavailable_error(exc)
        if conn_fail:
            breaker.trip(resolved_route.provider, str(exc), user_id=user_id)
        _LOGGER.warning(
            "Pulse single-shot invocation failed for user=%s pulse=%s provider=%s model=%s (busy=%s, connection_failed=%s): %s",
            user_id,
            pulse.pulse_id,
            resolved_route.provider,
            resolved_route.model_id,
            busy,
            conn_fail,
            exc,
        )
        return PulseSingleShotResult(
            route=resolved_route,
            skipped_reason=(
                "provider_busy_or_timeout"
                if busy
                else ("reflection_unavailable" if unavail and not conn_fail else "reflection_error")
            ),
            error_detail=str(exc)[:240],
            connection_failed=conn_fail,
            transient_busy=busy,
            provider_unavailable=unavail,
        )
    finally:
        transport_closer = getattr(transport, "close", None)
        if callable(transport_closer):
            try:
                transport_closer()
            except Exception:
                _LOGGER.debug("could not close pulse transport", exc_info=True)

    breaker.record_success(resolved_route.provider, user_id=user_id)
    total_tokens = max(total_tokens_reported, input_tokens + output_tokens)
    if cost_usd is None and total_tokens > 0:
        try:
            cost_usd = estimate_cost_usd(
                resolved_route.provider,
                resolved_route.model_id,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )
        except Exception:
            cost_usd = None

    return PulseSingleShotResult(
        text="".join(parts).strip(),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        cost_usd=cost_usd,
        metered_by_transport=metered_by_transport,
        route=resolved_route,
    )


def invoke_pulse_with_fallback(
    engine: Engine,
    *,
    user_id: str,
    pulse: PulseInstance,
    system_prompt: str,
    user_prompt: str,
    task_tier: TaskTier = "pulse_reflect",
    max_output_tokens: int = 1200,
    timeout_seconds: float = _DEFAULT_SINGLE_SHOT_TIMEOUT_SECONDS,
    turn_id_prefix: str = "pulse-shot",
    max_attempts: int = 3,
    circuit_breaker: ProviderCircuitBreaker | None = None,
    now: datetime | None = None,
) -> PulseSingleShotResult:
    """Resolve and invoke the unified Pulse model route with explicit fallback and circuit breaking."""
    failed_providers: list[str] = []
    last_result = PulseSingleShotResult(skipped_reason="no_provider_available")
    for _ in range(max(1, int(max_attempts))):
        try:
            route = resolve_pulse_model_route(
                engine,
                user_id,
                pulse,
                task_tier=task_tier,
                exclude_providers=failed_providers,
                circuit_breaker=circuit_breaker,
                now=now,
            )
        except SharedPoolDailyLimitReached:
            return PulseSingleShotResult(skipped_reason="shared_pool_daily_limit_reached")
        except ValueError as exc:
            reason = str(exc) or "no_provider_available"
            return PulseSingleShotResult(
                skipped_reason="quota_constrained" if reason == "pulse_quota_constrained" else reason
            )

        res = invoke_pulse_single_shot(
            engine,
            user_id=user_id,
            pulse=pulse,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            task_tier=task_tier,
            max_output_tokens=max_output_tokens,
            timeout_seconds=timeout_seconds,
            turn_id_prefix=turn_id_prefix,
            route=route,
            circuit_breaker=circuit_breaker,
        )
        last_result = res
        # M6: If the Pulse's chosen model is merely busy/slow (timeout or CLI slot timeout), DO NOT
        # silently switch to another provider — defer and retry on the next cycle.
        if res.transient_busy or res.skipped_reason == "provider_busy_or_timeout":
            _LOGGER.info(
                "Pulse model %s/%s (origin=%s) is busy/slow (%s); deferring without switching provider for pulse=%s",
                route.provider,
                route.model_id,
                route.origin,
                res.error_detail or res.skipped_reason,
                pulse.pulse_id,
            )
            return res
        # Fallback to another provider ONLY when the provider is genuinely unavailable (dead/missing cred/disabled).
        if res.skipped_reason == "reflection_unavailable" or res.connection_failed or res.provider_unavailable:
            failed_providers.append(route.provider)
            _LOGGER.warning(
                "Pulse model %s/%s (origin=%s) unavailable (%s); trying next fallback for pulse=%s",
                route.provider,
                route.model_id,
                route.origin,
                res.error_detail or res.skipped_reason,
                pulse.pulse_id,
            )
            continue
        return res
    return last_result


__all__ = [
    "DEFAULT_CIRCUIT_BREAKER_TTL_SECONDS",
    "PULSE_PROVIDER_CIRCUIT_BREAKER",
    "ProviderCircuitBreaker",
    "PulseModelRoute",
    "PulseSingleShotResult",
    "SHORT_BUSY_CIRCUIT_BREAKER_TTL_SECONDS",
    "invoke_pulse_single_shot",
    "invoke_pulse_with_fallback",
    "is_connection_failure",
    "is_provider_unavailable_error",
    "is_transient_busy_or_timeout",
    "resolve_pulse_model_route",
    "resolve_pulse_reply_model",
]
