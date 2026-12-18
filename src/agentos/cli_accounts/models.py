"""Data models for multi-account CLI provider routing and orchestration."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

SUPPORTED_CLI_ACCOUNT_PROVIDERS: frozenset[str] = frozenset({"google-antigravity"})
ACCOUNT_KINDS: frozenset[str] = frozenset({"local_default", "local_isolated", "ssh_remote"})
ROUTING_MODES: frozenset[str] = frozenset({"auto", "fixed"})
CONVERSATION_MODES: frozenset[str] = frozenset({"inherit", "auto", "fixed"})
ACCOUNT_STATUSES: frozenset[str] = frozenset(
    {"active", "cooldown", "exhausted", "auth_required", "unreachable", "error"}
)


class ProxyDecryptionError(RuntimeError):
    """Raised when an account has a configured proxy whose ciphertext cannot be decrypted."""


class CliAccountUnavailableError(RuntimeError):
    """Raised when configured CLI accounts exist for a provider but none can execute the turn."""

DEFAULT_WEEKLY_SWITCH_PCT: int = 85
DEFAULT_FIVE_HOUR_SWITCH_PCT: int = 80
DEFAULT_CONNECT_TIMEOUT_S: int = 5
DEFAULT_MAX_STAGE_MEDIA_BYTES: int = 25 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class SshRouteSpec:
    """Single SSH target route (primary or fallback) for an `ssh_remote` CLI account."""

    name: str
    label: str
    ssh_host: str
    ssh_port: int | None = None
    ssh_user: str | None = None
    connect_timeout_s: int = DEFAULT_CONNECT_TIMEOUT_S

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "ssh_host": self.ssh_host,
            "ssh_port": self.ssh_port,
            "ssh_user": self.ssh_user,
            "connect_timeout_s": self.connect_timeout_s,
        }


@dataclass(frozen=True, slots=True)
class CliAccountRecord:
    """Persistent account record for a CLI provider.

    ``proxy_url_masked`` is safe for API responses; decrypted proxy credentials are
    resolved only at execution time via ``PostgresCliProviderAccountStore.decrypt_proxy_url``.
    """

    id: str
    user_id: str
    provider: str
    label: str
    email: str | None
    account_kind: str
    position: int
    enabled: bool
    status: str
    cooldown_until: datetime | None
    config: dict[str, Any]
    has_proxy: bool
    proxy_url_masked: str | None
    last_quota: dict[str, Any] | None
    last_health: dict[str, Any] | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime

    @property
    def is_local(self) -> bool:
        return self.account_kind in {"local_default", "local_isolated"}

    @property
    def is_remote(self) -> bool:
        return self.account_kind == "ssh_remote"

    def ssh_routes(self) -> tuple[SshRouteSpec, ...]:
        """Return ordered SSH routes (primary followed by configured fallbacks)."""
        if not self.is_remote:
            return ()
        routes: list[SshRouteSpec] = []
        primary_host = str(self.config.get("ssh_host") or "").strip()
        if primary_host:
            routes.append(
                SshRouteSpec(
                    name="primary",
                    label=str(self.config.get("route_label") or primary_host),
                    ssh_host=primary_host,
                    ssh_port=_optional_int(self.config.get("ssh_port")),
                    ssh_user=_optional_str(self.config.get("ssh_user")),
                    connect_timeout_s=max(
                        2,
                        min(
                            30,
                            _optional_int(self.config.get("connect_timeout_s"))
                            or DEFAULT_CONNECT_TIMEOUT_S,
                        ),
                    ),
                )
            )
        raw_fallbacks = self.config.get("fallback_routes")
        if isinstance(raw_fallbacks, list):
            for idx, item in enumerate(raw_fallbacks):
                if not isinstance(item, dict):
                    continue
                host = str(item.get("ssh_host") or "").strip()
                if not host:
                    continue
                routes.append(
                    SshRouteSpec(
                        name=str(item.get("name") or f"fallback-{idx + 1}").strip()
                        or f"fallback-{idx + 1}",
                        label=str(item.get("label") or host).strip() or host,
                        ssh_host=host,
                        ssh_port=_optional_int(item.get("ssh_port")),
                        ssh_user=_optional_str(item.get("ssh_user")),
                        connect_timeout_s=max(
                            2,
                            min(
                                30,
                                _optional_int(item.get("connect_timeout_s")) or 8,
                            ),
                        ),
                    )
                )
        return tuple(routes)

    def to_public_dict(self) -> dict[str, Any]:
        """Return ciphertext-free representation safe for REST responses."""
        return {
            "id": self.id,
            "provider": self.provider,
            "label": self.label,
            "email": self.email,
            "account_kind": self.account_kind,
            "position": self.position,
            "enabled": self.enabled,
            "status": self.status,
            "cooldown_until": (
                self.cooldown_until.isoformat() if self.cooldown_until is not None else None
            ),
            "config": dict(self.config),
            "has_proxy": self.has_proxy,
            "proxy_url_masked": self.proxy_url_masked,
            "last_quota": self.last_quota,
            "last_health": self.last_health,
            "last_error": self.last_error,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class RoutingPreferences:
    """User-level routing and auto-failover preferences for a CLI provider."""

    user_id: str
    provider: str
    mode: str = "auto"
    primary_account_id: str | None = None
    fixed_account_id: str | None = None
    weekly_switch_pct: int = DEFAULT_WEEKLY_SWITCH_PCT
    five_hour_switch_pct: int = DEFAULT_FIVE_HOUR_SWITCH_PCT
    sticky_by_conversation: bool = True
    fallback_to_local: bool = True
    stage_media_to_remote: bool = True
    updated_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "primary_account_id": self.primary_account_id,
            "fixed_account_id": self.fixed_account_id,
            "weekly_switch_pct": self.weekly_switch_pct,
            "five_hour_switch_pct": self.five_hour_switch_pct,
            "sticky_by_conversation": self.sticky_by_conversation,
            "fallback_to_local": self.fallback_to_local,
            "stage_media_to_remote": self.stage_media_to_remote,
            "updated_at": self.updated_at.isoformat() if self.updated_at is not None else None,
        }


@dataclass(frozen=True, slots=True)
class ConversationAccountBinding:
    """Per-conversation account override and sticky cache binding."""

    user_id: str
    conversation_id: str
    provider: str
    mode: str = "inherit"
    fixed_account_id: str | None = None
    sticky_account_id: str | None = None
    last_used_account_id: str | None = None
    last_route: str | None = None
    updated_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "conversation_id": self.conversation_id,
            "mode": self.mode,
            "fixed_account_id": self.fixed_account_id,
            "sticky_account_id": self.sticky_account_id,
            "last_used_account_id": self.last_used_account_id,
            "last_route": self.last_route,
            "updated_at": self.updated_at.isoformat() if self.updated_at is not None else None,
        }


@dataclass(frozen=True, slots=True)
class AccountSelectionDecision:
    """Result of evaluating multi-account routing for a turn or UI display."""

    account: CliAccountRecord | None
    ordered_candidates: tuple[CliAccountRecord, ...] = field(default_factory=tuple)
    effective_mode: str = "default"
    scope: str = "global"
    quota_group: str = "gemini"
    reason: str = "default"
    switched_by_quota: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account.id if self.account is not None else None,
            "account_label": self.account.label if self.account is not None else None,
            "account_kind": self.account.account_kind if self.account is not None else None,
            "effective_mode": self.effective_mode,
            "scope": self.scope,
            "quota_group": self.quota_group,
            "reason": self.reason,
            "switched_by_quota": self.switched_by_quota,
            "candidate_ids": [item.id for item in self.ordered_candidates],
        }


def _optional_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None
