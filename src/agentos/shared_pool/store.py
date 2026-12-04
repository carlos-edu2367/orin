"""Persistent store for Instance Shared AI Pool providers and daily usage summaries."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
import re
from typing import Any

from sqlalchemy import delete, desc, insert, select, update
from sqlalchemy.engine import Engine

from agentos.persistence.postgres.schema import (
    instance_shared_providers,
    instance_shared_usage_daily,
)
from agentos.persistence.provider_secrets import ProviderSecretCipher

DEFAULT_MEMBER_DAILY_TOKEN_LIMIT = 500_000
DEFAULT_MEMBER_DAILY_COST_LIMIT_USD = 2.0

SUPPORTED_SHARED_POOL_PROVIDERS: frozenset[str] = frozenset(
    {
        "openrouter",
        "openai",
        "anthropic",
        "nvidia",
        "opencode",
        "ollama",
        "omniroute",
        "groq",
        "elevenlabs",
        "cartesia",
        "brave_search",
        "brave",
    }
)
SHARED_CHAT_PROVIDERS: frozenset[str] = frozenset(
    {"openrouter", "openai", "anthropic", "nvidia", "opencode", "ollama", "omniroute"}
)
SHARED_VOICE_PROVIDERS: frozenset[str] = frozenset({"openai", "openrouter", "groq", "elevenlabs", "cartesia"})
SHARED_SEARCH_PROVIDERS: frozenset[str] = frozenset({"brave_search", "brave"})
KEYLESS_SHARED_PROVIDERS: frozenset[str] = frozenset({"ollama", "omniroute", "opencode"})

_PROVIDER_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_UNSET: Any = object()


def _utc(dt: datetime | str | None) -> datetime:
    if dt is None:
        return datetime.now(UTC)
    if isinstance(dt, str):
        parsed = datetime.fromisoformat(dt.replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def normalize_shared_provider(provider: str) -> str:
    clean = str(provider or "").strip().lower()
    if not clean or not _PROVIDER_SLUG_RE.match(clean) or clean not in SUPPORTED_SHARED_POOL_PROVIDERS:
        raise ValueError(f"unsupported shared pool provider: {provider!r}")
    return clean


def _clean_optional_str(value: str | None, *, max_len: int) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    if not cleaned:
        return None
    if len(cleaned) > max_len:
        raise ValueError(f"value exceeds maximum length of {max_len}")
    return cleaned


def _invalidate_voice_cache() -> None:
    try:
        from agentos.live_voice.credentials import clear_credential_cache

        clear_credential_cache()
    except Exception:
        pass


@dataclass(frozen=True, slots=True)
class SharedProviderRecord:
    """Safe metadata projection of an ``instance_shared_providers`` row (never holds keys)."""

    provider: str
    enabled: bool
    has_key: bool
    base_url: str | None
    default_fast_model: str | None
    default_smart_model: str | None
    default_vision_model: str | None
    default_stt_model: str | None
    default_tts_model: str | None
    member_daily_token_limit: int
    member_daily_cost_limit_usd: float
    updated_by_user_id: str
    updated_at: datetime

    def is_usable(self) -> bool:
        if not self.enabled:
            return False
        if self.provider in KEYLESS_SHARED_PROVIDERS:
            return self.has_key or bool(self.base_url) or self.provider in {"ollama", "omniroute"}
        return self.has_key

    def public(self) -> dict[str, object]:
        return {
            "provider": self.provider,
            "enabled": self.enabled,
            "has_key": self.has_key,
            "base_url": self.base_url,
            "default_fast_model": self.default_fast_model,
            "default_smart_model": self.default_smart_model,
            "default_vision_model": self.default_vision_model,
            "default_stt_model": self.default_stt_model,
            "default_tts_model": self.default_tts_model,
            "member_daily_token_limit": self.member_daily_token_limit,
            "member_daily_cost_limit_usd": round(float(self.member_daily_cost_limit_usd), 4),
            "updated_by_user_id": self.updated_by_user_id,
            "updated_at": self.updated_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class SharedUsageSummary:
    """Aggregated daily usage record for one user on ``instance_shared_usage_daily``."""

    user_id: str
    usage_date: str
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: float
    request_count: int
    updated_at: datetime

    @property
    def tokens_used(self) -> int:
        return self.input_tokens + self.output_tokens

    def public(self) -> dict[str, object]:
        return {
            "user_id": self.user_id,
            "usage_date": self.usage_date,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "tokens_used": self.tokens_used,
            "estimated_cost_usd": round(float(self.estimated_cost_usd), 6),
            "request_count": self.request_count,
            "updated_at": self.updated_at.isoformat(),
        }


def _record_from_row(row: Any) -> SharedProviderRecord:
    raw_ct = row.get("api_key_ciphertext")
    return SharedProviderRecord(
        provider=str(row["provider"]),
        enabled=bool(row["enabled"]),
        has_key=bool(isinstance(raw_ct, str) and raw_ct.strip()),
        base_url=str(row["base_url"]) if row.get("base_url") else None,
        default_fast_model=str(row["default_fast_model"]) if row.get("default_fast_model") else None,
        default_smart_model=str(row["default_smart_model"]) if row.get("default_smart_model") else None,
        default_vision_model=str(row["default_vision_model"]) if row.get("default_vision_model") else None,
        default_stt_model=str(row["default_stt_model"]) if row.get("default_stt_model") else None,
        default_tts_model=str(row["default_tts_model"]) if row.get("default_tts_model") else None,
        member_daily_token_limit=int(row["member_daily_token_limit"]),
        member_daily_cost_limit_usd=float(row["member_daily_cost_limit_usd"]),
        updated_by_user_id=str(row["updated_by_user_id"]),
        updated_at=_utc(row["updated_at"]),
    )


def _usage_from_row(row: Any) -> SharedUsageSummary:
    return SharedUsageSummary(
        user_id=str(row["user_id"]),
        usage_date=str(row["usage_date"]),
        input_tokens=int(row["input_tokens"]),
        output_tokens=int(row["output_tokens"]),
        estimated_cost_usd=float(row["estimated_cost_usd"]),
        request_count=int(row["request_count"]),
        updated_at=_utc(row["updated_at"]),
    )


class SharedPoolStore:
    """Manages ``instance_shared_providers`` using HKDF ``instance:shared`` encryption."""

    def __init__(
        self,
        engine: Engine,
        *,
        cipher: ProviderSecretCipher | None = None,
        cipher_required: bool = True,
    ) -> None:
        self._engine = engine
        self._cipher = cipher
        self._cipher_required = cipher_required

    def _get_cipher(self) -> ProviderSecretCipher:
        if self._cipher is None:
            self._cipher = ProviderSecretCipher.from_environment(required=self._cipher_required)
        return self._cipher

    def upsert_provider(
        self,
        provider: str,
        *,
        updated_by_user_id: str,
        enabled: bool | None = None,
        api_key: str | None = None,
        clear_api_key: bool = False,
        base_url: str | None = _UNSET,
        default_fast_model: str | None = _UNSET,
        default_smart_model: str | None = _UNSET,
        default_vision_model: str | None = _UNSET,
        default_stt_model: str | None = _UNSET,
        default_tts_model: str | None = _UNSET,
        member_daily_token_limit: int | None = None,
        member_daily_cost_limit_usd: float | Decimal | None = None,
    ) -> SharedProviderRecord:
        clean_provider = normalize_shared_provider(provider)
        clean_actor = str(updated_by_user_id or "").strip()
        if not clean_actor:
            raise ValueError("updated_by_user_id is required")

        if member_daily_token_limit is not None and int(member_daily_token_limit) < 0:
            raise ValueError("member_daily_token_limit must be >= 0")
        if member_daily_cost_limit_usd is not None and float(member_daily_cost_limit_usd) < 0:
            raise ValueError("member_daily_cost_limit_usd must be >= 0")

        now = datetime.now(UTC)
        with self._engine.begin() as conn:
            existing = conn.execute(
                select(instance_shared_providers).where(
                    instance_shared_providers.c.provider == clean_provider
                )
            ).mappings().first()

            ciphertext: str | None = (
                str(existing["api_key_ciphertext"])
                if existing is not None and existing.get("api_key_ciphertext")
                else None
            )
            if clear_api_key:
                ciphertext = None
            elif api_key is not None:
                stripped_key = str(api_key).strip()
                if not stripped_key:
                    raise ValueError("api_key must not be blank")
                ciphertext = self._get_cipher().for_instance().encrypt(stripped_key)

            def _pick_str(incoming: Any, field_name: str, max_len: int) -> str | None:
                if incoming is _UNSET:
                    return str(existing[field_name]) if existing is not None and existing.get(field_name) else None
                return _clean_optional_str(incoming, max_len=max_len)

            resolved_enabled = (
                bool(enabled)
                if enabled is not None
                else (bool(existing["enabled"]) if existing is not None else False)
            )
            resolved_base_url = _pick_str(base_url, "base_url", 512)
            resolved_fast = _pick_str(default_fast_model, "default_fast_model", 128)
            resolved_smart = _pick_str(default_smart_model, "default_smart_model", 128)
            resolved_vision = _pick_str(default_vision_model, "default_vision_model", 128)
            resolved_stt = _pick_str(default_stt_model, "default_stt_model", 128)
            resolved_tts = _pick_str(default_tts_model, "default_tts_model", 128)
            resolved_token_limit = (
                int(member_daily_token_limit)
                if member_daily_token_limit is not None
                else (
                    int(existing["member_daily_token_limit"])
                    if existing is not None
                    else DEFAULT_MEMBER_DAILY_TOKEN_LIMIT
                )
            )
            resolved_cost_limit = (
                Decimal(str(round(float(member_daily_cost_limit_usd), 4)))
                if member_daily_cost_limit_usd is not None
                else (
                    Decimal(str(existing["member_daily_cost_limit_usd"]))
                    if existing is not None
                    else Decimal(f"{DEFAULT_MEMBER_DAILY_COST_LIMIT_USD:.4f}")
                )
            )

            values = {
                "enabled": resolved_enabled,
                "api_key_ciphertext": ciphertext,
                "base_url": resolved_base_url,
                "default_fast_model": resolved_fast,
                "default_smart_model": resolved_smart,
                "default_vision_model": resolved_vision,
                "default_stt_model": resolved_stt,
                "default_tts_model": resolved_tts,
                "member_daily_token_limit": resolved_token_limit,
                "member_daily_cost_limit_usd": resolved_cost_limit,
                "updated_by_user_id": clean_actor,
                "updated_at": now,
            }
            if existing is None:
                conn.execute(
                    insert(instance_shared_providers).values(
                        provider=clean_provider,
                        **values,
                    )
                )
            else:
                conn.execute(
                    update(instance_shared_providers)
                    .where(instance_shared_providers.c.provider == clean_provider)
                    .values(**values)
                )

            saved = conn.execute(
                select(instance_shared_providers).where(
                    instance_shared_providers.c.provider == clean_provider
                )
            ).mappings().one()

        _invalidate_voice_cache()
        return _record_from_row(saved)

    def delete_provider(self, provider: str) -> bool:
        clean_provider = normalize_shared_provider(provider)
        with self._engine.begin() as conn:
            result = conn.execute(
                delete(instance_shared_providers).where(
                    instance_shared_providers.c.provider == clean_provider
                )
            )
            deleted = (result.rowcount or 0) > 0
        if deleted:
            _invalidate_voice_cache()
        return deleted

    def get_provider(self, provider: str) -> SharedProviderRecord | None:
        clean = str(provider or "").strip().lower()
        if not clean:
            return None
        with self._engine.connect() as conn:
            row = conn.execute(
                select(instance_shared_providers).where(
                    instance_shared_providers.c.provider == clean
                )
            ).mappings().first()
        if row is None:
            return None
        return _record_from_row(row)

    def list_providers(self, *, enabled_only: bool = False) -> list[SharedProviderRecord]:
        stmt = select(instance_shared_providers)
        if enabled_only:
            stmt = stmt.where(instance_shared_providers.c.enabled.is_(True))
        stmt = stmt.order_by(instance_shared_providers.c.provider.asc())
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).mappings().all()
        return [_record_from_row(row) for row in rows]

    def resolve_secret(
        self,
        provider: str,
        *,
        require_enabled: bool = True,
    ) -> tuple[str, SharedProviderRecord] | None:
        """Internal runtime-only lookup returning ``(plaintext_api_key, record)``."""
        clean = str(provider or "").strip().lower()
        if not clean:
            return None
        with self._engine.connect() as conn:
            row = conn.execute(
                select(instance_shared_providers).where(
                    instance_shared_providers.c.provider == clean
                )
            ).mappings().first()
        if row is None:
            return None
        record = _record_from_row(row)
        if require_enabled and not record.enabled:
            return None

        raw_ct = row.get("api_key_ciphertext")
        if not raw_ct:
            if clean in KEYLESS_SHARED_PROVIDERS:
                return ("", record)
            return None
        try:
            plaintext = self._get_cipher().for_instance().decrypt(str(raw_ct))
        except ValueError:
            return None
        if not plaintext.strip():
            return None
        return (plaintext.strip(), record)

    def list_usage_summary(self, usage_date: str | None = None) -> list[SharedUsageSummary]:
        target_date = (
            str(usage_date).strip()
            if usage_date and str(usage_date).strip()
            else datetime.now(UTC).strftime("%Y-%m-%d")
        )
        with self._engine.connect() as conn:
            rows = conn.execute(
                select(instance_shared_usage_daily)
                .where(instance_shared_usage_daily.c.usage_date == target_date)
                .order_by(
                    desc(instance_shared_usage_daily.c.estimated_cost_usd),
                    instance_shared_usage_daily.c.user_id.asc(),
                )
            ).mappings().all()
        return [_usage_from_row(row) for row in rows]


__all__ = [
    "DEFAULT_MEMBER_DAILY_COST_LIMIT_USD",
    "DEFAULT_MEMBER_DAILY_TOKEN_LIMIT",
    "KEYLESS_SHARED_PROVIDERS",
    "SHARED_CHAT_PROVIDERS",
    "SHARED_SEARCH_PROVIDERS",
    "SHARED_VOICE_PROVIDERS",
    "SUPPORTED_SHARED_POOL_PROVIDERS",
    "SharedPoolStore",
    "SharedProviderRecord",
    "SharedUsageSummary",
    "normalize_shared_provider",
]
