"""Data models for zero-knowledge mobile push notifications."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

PushMode = Literal["relay", "unified_push", "direct_sse", "disabled"]
PushUrgency = Literal["immediate", "normal", "digest"]
WakeKind = Literal["wake", "dismiss"]
PushDeliveryStatus = Literal["sent", "queued_sse", "unconfigured", "suppressed", "failed"]

VALID_PUSH_MODES: frozenset[str] = frozenset({"relay", "unified_push", "direct_sse", "disabled"})
VALID_PUSH_URGENCIES: frozenset[str] = frozenset({"immediate", "normal", "digest"})
VALID_WAKE_KINDS: frozenset[str] = frozenset({"wake", "dismiss"})
VALID_DELIVERY_STATUSES: frozenset[str] = frozenset(
    {"sent", "queued_sse", "unconfigured", "suppressed", "failed"}
)
WAKE_PAYLOAD_KEYS: frozenset[str] = frozenset(
    {"protocol_version", "server_id_hash", "event_id", "urgency", "kind", "sent_at"}
)


@dataclass(frozen=True, slots=True)
class WakePayload:
    """Zero-knowledge wake payload sent to external push relays or UnifiedPush distributors.

    Strictly restricted to 6 opaque fields. NEVER include title, summary, body,
    content, user_id, project_name, or any PII.
    """

    server_id_hash: str
    event_id: str
    urgency: PushUrgency
    sent_at: str
    kind: WakeKind = "wake"
    protocol_version: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.protocol_version, int) or self.protocol_version < 1:
            raise ValueError("protocol_version must be a positive integer")
        if not str(self.server_id_hash or "").strip():
            raise ValueError("server_id_hash must be non-empty")
        if not str(self.event_id or "").strip():
            raise ValueError("event_id must be non-empty")
        if self.urgency not in VALID_PUSH_URGENCIES:
            raise ValueError(f"invalid urgency: {self.urgency!r}")
        if self.kind not in VALID_WAKE_KINDS:
            raise ValueError(f"invalid wake kind: {self.kind!r}")
        if not str(self.sent_at or "").strip():
            raise ValueError("sent_at must be non-empty")

    def to_dict(self) -> dict[str, object]:
        return {
            "protocol_version": self.protocol_version,
            "server_id_hash": self.server_id_hash,
            "event_id": self.event_id,
            "urgency": self.urgency,
            "kind": self.kind,
            "sent_at": self.sent_at,
        }


@dataclass(frozen=True, slots=True)
class RelayEnvelope:
    """Envelope posted exclusively in ``relay`` push mode."""

    push_token: str
    payload: WakePayload

    def __post_init__(self) -> None:
        if not str(self.push_token or "").strip():
            raise ValueError("push_token must be non-empty")

    def to_dict(self) -> dict[str, object]:
        return {
            "push_token": self.push_token,
            "payload": self.payload.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class PushDeliveryResult:
    """Outcome of a single device wake delivery attempt."""

    device_id: str
    mode: PushMode
    status: PushDeliveryStatus
    event_id: str
    http_status: int | None = None
    error: str | None = None

    def __post_init__(self) -> None:
        if self.status not in VALID_DELIVERY_STATUSES:
            raise ValueError(f"invalid delivery status: {self.status!r}")

    def to_dict(self) -> dict[str, object]:
        return {
            "device_id": self.device_id,
            "mode": self.mode,
            "status": self.status,
            "event_id": self.event_id,
            "http_status": self.http_status,
            "error": self.error,
        }


@dataclass(frozen=True, slots=True)
class MobileNotificationPayload:
    """Full local notification details served by ``GET /v1/mobile/notifications/{event_id}``."""

    event_id: str
    delivery_id: str
    pulse_id: str
    pulse_name: str | None
    initiative_id: str | None
    title: str
    summary: str
    urgency: PushUrgency
    tainted: bool
    actions: tuple[str, ...]
    status: str
    resolved_via: str | None
    created_at: str

    def to_dict(self) -> dict[str, object]:
        return {
            "event_id": self.event_id,
            "delivery_id": self.delivery_id,
            "pulse_id": self.pulse_id,
            "pulse_name": self.pulse_name,
            "initiative_id": self.initiative_id,
            "title": self.title,
            "summary": self.summary,
            "urgency": self.urgency,
            "tainted": self.tainted,
            "actions": list(self.actions),
            "status": self.status,
            "resolved_via": self.resolved_via,
            "created_at": self.created_at,
        }


__all__ = [
    "MobileNotificationPayload",
    "PushDeliveryResult",
    "PushDeliveryStatus",
    "PushMode",
    "PushUrgency",
    "RelayEnvelope",
    "VALID_DELIVERY_STATUSES",
    "VALID_PUSH_MODES",
    "VALID_PUSH_URGENCIES",
    "VALID_WAKE_KINDS",
    "WAKE_PAYLOAD_KEYS",
    "WakeKind",
    "WakePayload",
]
