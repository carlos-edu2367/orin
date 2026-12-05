"""Dual-mode Zero-Knowledge mobile push dispatcher (relay, UnifiedPush, direct SSE)."""
from __future__ import annotations

import inspect
import os
import socket
import threading
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any

import httpx
from sqlalchemy.engine import Engine

from agentos.accounts.clock import utcnow
from agentos.accounts.devices import DeviceRecord, DeviceSessionStore
from agentos.persistence.provider_secrets import ProviderSecretCipher

from .models import (
    PushDeliveryResult,
    PushMode,
    PushUrgency,
    RelayEnvelope,
    WakeKind,
    WakePayload,
)
from .ssrf import (
    PushUrlValidationError,
    ValidatedPushTarget,
    build_pinned_push_client,
    validate_push_url,
)

PUSH_RELAY_ENV_VAR = "ORIN_PUSH_RELAY_URL"
_RELAY_URL_CACHE_TTL_SECONDS = 60.0
_RELAY_URL_CACHE_LOCK = threading.Lock()
_RELAY_URL_CACHE: dict[str, tuple[float, str | None]] = {}


def clear_relay_url_cache() -> None:
    """Clear the 60s TTL in-memory cache used by ``resolve_relay_url(validate=True)``."""
    with _RELAY_URL_CACHE_LOCK:
        _RELAY_URL_CACHE.clear()


def resolve_relay_url(
    env: Mapping[str, str] | None = None,
    *,
    resolver: Callable[..., list[Any]] | None = None,
    validate: bool = True,
) -> str | None:
    """Return the validated ``ORIN_PUSH_RELAY_URL`` or ``None`` if unset/blank/invalid."""
    source = env if env is not None else os.environ
    raw = str(source.get(PUSH_RELAY_ENV_VAR) or "").strip()
    if not raw:
        return None
    if not validate:
        return raw

    use_cache = resolver is None
    now = time.monotonic()
    if use_cache:
        with _RELAY_URL_CACHE_LOCK:
            cached = _RELAY_URL_CACHE.get(raw)
            if cached is not None:
                expires_at, cached_url = cached
                if now < expires_at:
                    return cached_url
                _RELAY_URL_CACHE.pop(raw, None)

    try:
        validated = validate_push_url(raw, resolver=resolver)
        resolved: str | None = validated.url
    except PushUrlValidationError:
        resolved = None

    if use_cache:
        with _RELAY_URL_CACHE_LOCK:
            _RELAY_URL_CACHE[raw] = (now + _RELAY_URL_CACHE_TTL_SECONDS, resolved)

    return resolved


def supported_push_modes(
    env: Mapping[str, str] | None = None,
    *,
    resolver: Callable[..., list[Any]] | None = None,
) -> list[str]:
    """Return push modes currently supported by this Orin server instance."""
    modes = ["direct_sse", "unified_push"]
    if resolve_relay_url(env, resolver=resolver, validate=True) is not None:
        return ["relay", *modes]
    return modes


def compute_server_id_hash(instance_id: str) -> str:
    """Compute a stable non-reversible 32-hex identifier for the Orin server."""
    clean = str(instance_id or "").strip() or "orin-instance"
    return sha256(f"orin-push-server:{clean}".encode("utf-8")).hexdigest()[:32]


def resolve_instance_server_id_hash(
    instance_id: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve the active Orin instance identifier and return its 32-hex server_id_hash."""
    resolved = str(instance_id or "").strip()
    if not resolved:
        source = env if env is not None else os.environ
        resolved = str(source.get("ORIN_INSTANCE_ID") or "").strip()
    if not resolved:
        resolved = str(socket.gethostname() or "").strip() or "orin-instance"
    return compute_server_id_hash(resolved)


def should_deliver_for_policy(
    policy: str,
    urgency: str,
    *,
    requires_approval: bool = False,
) -> bool:
    """Decide whether a wake push should be emitted under a device's urgency policy."""
    clean_policy = str(policy or "all").strip().lower()
    clean_urgency = str(urgency or "normal").strip().lower()
    if clean_policy == "muted":
        return False
    if clean_policy == "all":
        return True
    if clean_policy == "approvals_only":
        return bool(requires_approval or clean_urgency == "immediate")
    if clean_policy == "urgent_only":
        return clean_urgency == "immediate"
    return False


def _invoke_event_id_factory(
    factory: Callable[..., str],
    device: DeviceRecord,
) -> str:
    sig = inspect.signature(factory)
    positional_params = [
        p
        for p in sig.parameters.values()
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
    if positional_params or has_varargs:
        return str(factory(device))
    return str(factory())


class MobilePushDispatcher:
    """Dispatches Zero-Knowledge wake signals to a user's paired mobile devices."""

    def __init__(
        self,
        engine: Engine | None = None,
        *,
        device_store: DeviceSessionStore | None = None,
        cipher: ProviderSecretCipher | None = None,
        relay_url: str | None = None,
        instance_id: str | None = None,
        transport_factory: Callable[[ValidatedPushTarget], httpx.BaseTransport] | None = None,
        resolver: Callable[..., list[Any]] | None = None,
        timeout: float = 5.0,
        env: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._engine = engine
        if device_store is not None:
            self._device_store: DeviceSessionStore | None = device_store
        elif engine is not None:
            self._device_store = DeviceSessionStore(engine, cipher=cipher)
        else:
            self._device_store = None
        self._relay_url_override = relay_url
        self._env = env
        self._resolver = resolver
        self._transport_factory = transport_factory
        self._timeout = max(0.5, float(timeout))
        self._clock = clock

        resolved_instance = str(instance_id or "").strip()
        if not resolved_instance:
            source = env if env is not None else os.environ
            resolved_instance = str(source.get("ORIN_INSTANCE_ID") or "").strip()
        if not resolved_instance:
            resolved_instance = socket.gethostname() or "orin-instance"
        self._instance_id = resolved_instance

    @property
    def server_id_hash(self) -> str:
        return resolve_instance_server_id_hash(self._instance_id, env=self._env)

    def _raw_relay_url(self) -> str | None:
        if self._relay_url_override is not None:
            clean = str(self._relay_url_override).strip()
            return clean or None
        source = self._env if self._env is not None else os.environ
        clean = str(source.get(PUSH_RELAY_ENV_VAR) or "").strip()
        return clean or None

    def _post_json(
        self,
        target: ValidatedPushTarget,
        body: dict[str, object],
        *,
        device_id: str,
        mode: PushMode,
        event_id: str,
    ) -> PushDeliveryResult:
        transport = self._transport_factory(target) if self._transport_factory is not None else None
        try:
            with build_pinned_push_client(
                target,
                timeout=self._timeout,
                transport=transport,
            ) as client:
                response = client.post(
                    target.url,
                    json=body,
                    headers={"Content-Type": "application/json", "Accept": "application/json"},
                )
        except PushUrlValidationError as exc:
            return PushDeliveryResult(
                device_id=device_id,
                mode=mode,
                status="failed",
                event_id=event_id,
                http_status=None,
                error=str(exc),
            )
        except (httpx.HTTPError, OSError) as exc:
            return PushDeliveryResult(
                device_id=device_id,
                mode=mode,
                status="failed",
                event_id=event_id,
                http_status=None,
                error=f"{type(exc).__name__}: {exc}",
            )

        status_code = int(response.status_code)
        if 300 <= status_code < 400:
            return PushDeliveryResult(
                device_id=device_id,
                mode=mode,
                status="failed",
                event_id=event_id,
                http_status=status_code,
                error="redirect_rejected",
            )
        if 200 <= status_code < 300:
            return PushDeliveryResult(
                device_id=device_id,
                mode=mode,
                status="sent",
                event_id=event_id,
                http_status=status_code,
                error=None,
            )
        return PushDeliveryResult(
            device_id=device_id,
            mode=mode,
            status="failed",
            event_id=event_id,
            http_status=status_code,
            error=f"http_{status_code}",
        )

    def send_wake_to_device(
        self,
        user_id: str,
        device: DeviceRecord,
        *,
        event_id: str,
        urgency: PushUrgency = "normal",
        kind: WakeKind = "wake",
        requires_approval: bool = False,
        sent_at: str | None = None,
    ) -> PushDeliveryResult:
        raw_mode = str(device.push_mode or "disabled").strip().lower()
        mode: PushMode = (
            raw_mode
            if raw_mode in ("relay", "unified_push", "direct_sse", "disabled")
            else "disabled"
        )  # type: ignore[assignment]

        if device.revoked or mode == "disabled":
            return PushDeliveryResult(
                device_id=device.device_id,
                mode=mode,
                status="suppressed",
                event_id=event_id,
            )

        if kind == "dismiss":
            if str(device.push_urgency_policy or "").strip().lower() == "muted":
                return PushDeliveryResult(
                    device_id=device.device_id,
                    mode=mode,
                    status="suppressed",
                    event_id=event_id,
                )
        elif not should_deliver_for_policy(
            device.push_urgency_policy,
            urgency,
            requires_approval=requires_approval,
        ):
            return PushDeliveryResult(
                device_id=device.device_id,
                mode=mode,
                status="suppressed",
                event_id=event_id,
            )

        if mode == "direct_sse":
            return PushDeliveryResult(
                device_id=device.device_id,
                mode="direct_sse",
                status="queued_sse",
                event_id=event_id,
            )

        timestamp = sent_at or self._clock().astimezone(UTC).isoformat()
        payload = WakePayload(
            protocol_version=1,
            server_id_hash=self.server_id_hash,
            event_id=event_id,
            urgency=urgency,
            kind=kind,
            sent_at=timestamp,
        )

        if mode == "relay":
            raw_relay = self._raw_relay_url()
            if raw_relay is None:
                return PushDeliveryResult(
                    device_id=device.device_id,
                    mode="relay",
                    status="unconfigured",
                    event_id=event_id,
                    error="relay_unconfigured",
                )
            try:
                target = validate_push_url(raw_relay, resolver=self._resolver)
            except PushUrlValidationError as exc:
                return PushDeliveryResult(
                    device_id=device.device_id,
                    mode="relay",
                    status="failed",
                    event_id=event_id,
                    error=str(exc),
                )
            if self._device_store is None:
                return PushDeliveryResult(
                    device_id=device.device_id,
                    mode="relay",
                    status="failed",
                    event_id=event_id,
                    error="device_store_unavailable",
                )
            push_token = self._device_store.get_decrypted_push_token(user_id, device.device_id)
            if not push_token:
                return PushDeliveryResult(
                    device_id=device.device_id,
                    mode="relay",
                    status="failed",
                    event_id=event_id,
                    error="missing_push_token",
                )
            envelope = RelayEnvelope(push_token=push_token, payload=payload)
            return self._post_json(
                target,
                envelope.to_dict(),
                device_id=device.device_id,
                mode="relay",
                event_id=event_id,
            )

        # mode == "unified_push"
        if self._device_store is None:
            return PushDeliveryResult(
                device_id=device.device_id,
                mode="unified_push",
                status="failed",
                event_id=event_id,
                error="device_store_unavailable",
            )
        endpoint_url = self._device_store.get_push_endpoint_url(user_id, device.device_id)
        if not endpoint_url:
            return PushDeliveryResult(
                device_id=device.device_id,
                mode="unified_push",
                status="failed",
                event_id=event_id,
                error="missing_push_endpoint_url",
            )
        try:
            target = validate_push_url(endpoint_url, resolver=self._resolver)
        except PushUrlValidationError as exc:
            return PushDeliveryResult(
                device_id=device.device_id,
                mode="unified_push",
                status="failed",
                event_id=event_id,
                error=str(exc),
            )
        return self._post_json(
            target,
            payload.to_dict(),
            device_id=device.device_id,
            mode="unified_push",
            event_id=event_id,
        )

    def dispatch_wake_for_user(
        self,
        user_id: str,
        *,
        event_id_factory: Callable[..., str],
        urgency: PushUrgency = "normal",
        kind: WakeKind = "wake",
        requires_approval: bool = False,
        sent_at: str | None = None,
    ) -> list[PushDeliveryResult]:
        if self._device_store is None:
            return []
        devices = self._device_store.list_push_eligible_devices(user_id)
        results: list[PushDeliveryResult] = []
        for device in devices:
            event_id = _invoke_event_id_factory(event_id_factory, device)
            results.append(
                self.send_wake_to_device(
                    user_id,
                    device,
                    event_id=event_id,
                    urgency=urgency,
                    kind=kind,
                    requires_approval=requires_approval,
                    sent_at=sent_at,
                )
            )
        return results


__all__ = [
    "MobilePushDispatcher",
    "PUSH_RELAY_ENV_VAR",
    "clear_relay_url_cache",
    "compute_server_id_hash",
    "resolve_instance_server_id_hash",
    "resolve_relay_url",
    "should_deliver_for_policy",
    "supported_push_modes",
]
