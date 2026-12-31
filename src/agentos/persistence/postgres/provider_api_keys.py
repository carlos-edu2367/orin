"""Production adapter for per-provider API key storage and fallback pooling.

Sibling of ``provider_configuration.py``: that module owns one row of
provider-level settings (enabled/base_url/model/key_cooldown_seconds) per
``(user_id, provider)``; this module owns N credential rows per
``(user_id, provider)``, ordered by ``position`` (0 = principal, tried first
on every new request). See docs/superpowers/specs/
2026-08-18-multi-api-key-provider-fallback-design.md.

A key is never included in any returned dict beyond its ciphertext-free
public shape (``id``/``label``/``position``/``status``/``cooldown_until``);
``agentos.api.gateway._provider_key_public`` additionally allowlists exactly
those fields server-side, so this is defense in depth, not the only guard.
"""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import delete, func, inspect as sa_inspect, insert, select, update
from sqlalchemy.engine import Connection, Engine

from agentos.api.contracts import ApplicationNotFoundError

from .schema import provider_api_keys, provider_configurations
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.provider_catalog.models import is_custom_provider


_ALLOWED_PROVIDERS = frozenset({
    "openai",
    "anthropic",
    "google",
    "groq",
    "openrouter",
    "opencode",
    "omniroute",
    "ollama",
    "nvidia",
    "openai-codex",
    "google-antigravity",
})


def _provider(value: object) -> str:
    normalized = str(value or "").strip().lower()
    if normalized not in _ALLOWED_PROVIDERS and not is_custom_provider(normalized):
        raise ValueError("unsupported provider")
    return normalized


@dataclass(frozen=True, slots=True)
class ProviderApiKeyCredential:
    """A decrypted key ready to build a transport with; never logged or returned to a client."""

    id: int
    plaintext: str


def _as_aware(value: datetime) -> datetime:
    """SQLite drops tzinfo on read even for a DateTime(timezone=True) column;
    Postgres does not. Normalize either back to aware UTC before comparing."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _public(row) -> dict[str, object]:
    return {
        "id": int(row["id"]),
        "label": row["label"],
        "position": int(row["position"]),
        "status": str(row["status"]),
        "cooldown_until": row["cooldown_until"],
    }


class PostgresProviderApiKeyAdapter:
    """Production adapter for the ``ProviderApiKeyApplication`` port."""

    def __init__(self, engine: Engine, *, cipher: ProviderSecretCipher | None = None) -> None:
        self._engine = engine
        self._cipher = cipher or ProviderSecretCipher.from_environment()

    def _scope(self, connection: Connection | None):
        """A transaction of our own, unless the caller already opened one."""
        return nullcontext(connection) if connection is not None else self._engine.begin()

    @staticmethod
    def _provider(value: object) -> str:
        return _provider(value)

    @staticmethod
    def _user_id(command: dict[str, object]) -> str:
        user_id = str(command.get("user_id") or "").strip()
        if not user_id:
            raise ValueError("user_id is required")
        return user_id

    @staticmethod
    def _key_id(value: object) -> int:
        if value is None or isinstance(value, bool):
            raise ValueError("key_id is required")
        return int(value)

    @staticmethod
    def _serialize(row) -> dict[str, object]:
        return _public(row)

    def list_keys(self, query: dict[str, object]) -> list[dict[str, object]]:
        provider, user_id = self._provider(query.get("provider")), self._user_id(query)
        with self._engine.connect() as connection:
            if not sa_inspect(connection).has_table("provider_api_keys"):
                return []
            rows = connection.execute(
                select(provider_api_keys).where(
                    provider_api_keys.c.user_id == user_id, provider_api_keys.c.provider == provider,
                ).order_by(provider_api_keys.c.position)
            ).mappings().all()
        return [_public(row) for row in rows]

    def add_key(self, command: dict[str, object]) -> dict[str, object]:
        provider, user_id = self._provider(command.get("provider")), self._user_id(command)
        api_key = str(command.get("api_key") or "").strip()
        if len(api_key) < 4:
            raise ValueError("provider API key is required")
        label = command.get("label")
        now = datetime.now(UTC)
        with self._engine.begin() as connection:
            if sa_inspect(connection).has_table("provider_configurations"):
                existing_config = connection.execute(
                    select(provider_configurations.c.id).where(
                        provider_configurations.c.user_id == user_id,
                        provider_configurations.c.provider == provider,
                    )
                ).first()
                if existing_config is None and is_custom_provider(provider):
                    # A built-in has a known address; a custom one only exists once it was registered with its own.
                    raise ApplicationNotFoundError(provider)
                if existing_config is None:
                    connection.execute(
                        insert(provider_configurations).values(
                            user_id=user_id, provider=provider, enabled=True,
                            base_url=None, secret_ref=f"provider-secret:{uuid4().hex}",
                            key_cooldown_seconds=60, catalog_refreshed_at=None,
                            created_at=now, updated_at=now,
                        )
                    )
            next_position = connection.execute(
                select(func.coalesce(func.max(provider_api_keys.c.position), -1) + 1).where(
                    provider_api_keys.c.user_id == user_id, provider_api_keys.c.provider == provider,
                )
            ).scalar_one()
            secret_ref = f"provider-key-secret:{uuid4().hex}"
            result = connection.execute(
                insert(provider_api_keys).values(
                    user_id=user_id, provider=provider, label=str(label) if label else None,
                    api_key_ciphertext=self._cipher.for_user(user_id).encrypt(api_key), secret_ref=secret_ref,
                    position=next_position, status="active", cooldown_until=None,
                    created_at=now, updated_at=now,
                )
            )
            row_id = result.inserted_primary_key[0]
        return _public({"id": row_id, "label": str(label) if label else None, "position": next_position, "status": "active", "cooldown_until": None})

    def rename_key(self, command: dict[str, object]) -> dict[str, object]:
        provider, user_id, key_id = self._provider(command.get("provider")), self._user_id(command), self._key_id(command.get("key_id"))
        label = command.get("label")
        with self._engine.begin() as connection:
            existing = connection.execute(
                select(provider_api_keys).where(
                    provider_api_keys.c.id == key_id, provider_api_keys.c.user_id == user_id, provider_api_keys.c.provider == provider,
                )
            ).mappings().first()
            if existing is None:
                raise ApplicationNotFoundError(str(key_id))
            connection.execute(
                update(provider_api_keys).where(provider_api_keys.c.id == key_id).values(
                    label=str(label) if label else None, updated_at=datetime.now(UTC),
                )
            )
        return _public({**existing, "label": str(label) if label else None})

    def remove_key(self, command: dict[str, object]) -> None:
        provider, user_id, key_id = self._provider(command.get("provider")), self._user_id(command), self._key_id(command.get("key_id"))
        with self._engine.begin() as connection:
            existing = connection.execute(
                select(provider_api_keys).where(
                    provider_api_keys.c.id == key_id, provider_api_keys.c.user_id == user_id, provider_api_keys.c.provider == provider,
                )
            ).mappings().first()
            if existing is None:
                raise ApplicationNotFoundError(str(key_id))
            connection.execute(delete(provider_api_keys).where(provider_api_keys.c.id == key_id))
            self._renumber(connection, user_id, provider)

    @staticmethod
    def _renumber(connection, user_id: str, provider: str) -> None:
        remaining = connection.execute(
            select(provider_api_keys).where(
                provider_api_keys.c.user_id == user_id, provider_api_keys.c.provider == provider,
            ).order_by(provider_api_keys.c.position)
        ).mappings().all()
        for new_position, row in enumerate(remaining):
            if row["position"] != new_position:
                connection.execute(
                    update(provider_api_keys).where(provider_api_keys.c.id == row["id"]).values(position=new_position)
                )

    def reorder_keys(self, command: dict[str, object]) -> list[dict[str, object]]:
        provider, user_id = self._provider(command.get("provider")), self._user_id(command)
        ordered_ids = [int(item) for item in command["ordered_ids"]]
        with self._engine.begin() as connection:
            existing_ids = connection.execute(
                select(provider_api_keys.c.id).where(
                    provider_api_keys.c.user_id == user_id, provider_api_keys.c.provider == provider,
                )
            ).scalars().all()
            if set(existing_ids) != set(ordered_ids) or len(ordered_ids) != len(set(ordered_ids)):
                raise ValueError("ordered_ids must list every key for this provider exactly once")
            # Two passes avoid colliding with the (user_id, provider, position)
            # unique constraint while positions are still in flight.
            for offset, key_id in enumerate(ordered_ids):
                connection.execute(
                    update(provider_api_keys).where(provider_api_keys.c.id == key_id).values(position=1_000 + offset, updated_at=datetime.now(UTC))
                )
            for position, key_id in enumerate(ordered_ids):
                connection.execute(
                    update(provider_api_keys).where(provider_api_keys.c.id == key_id).values(position=position)
                )
        return self.list_keys({"provider": provider, "user_id": user_id})

    def next_available_key(self, user_id: str, provider: str, *, exclude: frozenset[int] = frozenset()) -> ProviderApiKeyCredential | None:
        """Select the best candidate key across 3 priority tiers:
        1. Tier 1: status != 'exhausted' and (cooldown_until is None or cooldown_until <= now)
        2. Tier 2: status != 'exhausted' and cooldown_until > now
        3. Tier 3: status == 'exhausted' (last-resort fallback when all active/cooldown keys are excluded)
        """
        provider_name = self._provider(provider)
        with self._engine.connect() as connection:
            if not sa_inspect(connection).has_table("provider_api_keys"):
                return None
            rows = connection.execute(
                select(provider_api_keys).where(
                    provider_api_keys.c.user_id == user_id, provider_api_keys.c.provider == provider_name,
                ).order_by(provider_api_keys.c.position)
            ).mappings().all()
        candidates = [row for row in rows if row["id"] not in exclude]
        if not candidates:
            return None
        now = datetime.now(UTC)
        tier_1 = [
            row
            for row in candidates
            if str(row["status"]) != "exhausted"
            and (
                str(row["status"]) != "cooldown"
                or row["cooldown_until"] is None
                or _as_aware(row["cooldown_until"]) <= now
            )
        ]
        if tier_1:
            chosen = tier_1[0]
        else:
            tier_2 = [row for row in candidates if str(row["status"]) != "exhausted"]
            chosen = tier_2[0] if tier_2 else candidates[0]
        return ProviderApiKeyCredential(id=int(chosen["id"]), plaintext=self._cipher.for_user(user_id).decrypt(str(chosen["api_key_ciphertext"])))

    def mark_cooldown(self, key_id: int, cooldown_seconds: int) -> None:
        with self._engine.begin() as connection:
            connection.execute(
                update(provider_api_keys).where(provider_api_keys.c.id == int(key_id)).values(
                    status="cooldown", cooldown_until=datetime.now(UTC) + timedelta(seconds=cooldown_seconds), updated_at=datetime.now(UTC),
                )
            )

    def mark_exhausted(self, key_id: int) -> None:
        now = datetime.now(UTC)
        with self._engine.begin() as connection:
            connection.execute(
                update(provider_api_keys)
                .where(provider_api_keys.c.id == int(key_id))
                .values(status="exhausted", cooldown_until=None, updated_at=now)
            )

    def mark_active(self, key_id: int) -> None:
        with self._engine.begin() as connection:
            connection.execute(
                update(provider_api_keys).where(provider_api_keys.c.id == int(key_id)).values(
                    status="active", cooldown_until=None, updated_at=datetime.now(UTC),
                )
            )

    def activate_key(self, command: dict[str, object]) -> dict[str, object]:
        user_id = self._user_id(command)
        provider_name = self._provider(command.get("provider"))
        key_id = self._key_id(command.get("key_id"))
        now = datetime.now(UTC)
        with self._engine.begin() as connection:
            updated = connection.execute(
                update(provider_api_keys)
                .where(
                    provider_api_keys.c.id == key_id,
                    provider_api_keys.c.user_id == user_id,
                    provider_api_keys.c.provider == provider_name,
                )
                .values(status="active", cooldown_until=None, updated_at=now)
            )
            if not updated.rowcount:
                raise ApplicationNotFoundError("provider API key not found")
            row = connection.execute(select(provider_api_keys).where(provider_api_keys.c.id == key_id)).mappings().one()
        return self._serialize(row)

    def set_primary_key(self, command: dict[str, object], *, connection: Connection | None = None) -> dict[str, object]:
        """Upsert the position-0 key. The seam ``configure()``'s legacy single-key
        ``apiKey`` field targets, so ``PUT /v1/providers/{provider}`` keeps working
        exactly as it did before this feature existed.

        Pass an open ``connection`` (already inside the caller's own
        ``engine.begin()``) to make this write part of that same transaction
        -- ``configure()`` does, so the provider_configurations row and its
        principal key either both commit or neither does."""
        provider, user_id = self._provider(command.get("provider")), self._user_id(command)
        api_key = str(command["api_key"])
        now = datetime.now(UTC)
        with self._scope(connection) as connection:
            if not sa_inspect(connection).has_table("provider_api_keys"):
                return _public({"id": 0, "label": None, "position": 0, "status": "active", "cooldown_until": None})
            existing = connection.execute(
                select(provider_api_keys).where(
                    provider_api_keys.c.user_id == user_id, provider_api_keys.c.provider == provider, provider_api_keys.c.position == 0,
                )
            ).mappings().first()
            ciphertext = self._cipher.for_user(user_id).encrypt(api_key)
            if existing is None:
                secret_ref = f"provider-key-secret:{uuid4().hex}"
                result = connection.execute(
                    insert(provider_api_keys).values(
                        user_id=user_id, provider=provider, label=None, api_key_ciphertext=ciphertext,
                        secret_ref=secret_ref, position=0, status="active", cooldown_until=None,
                        created_at=now, updated_at=now,
                    )
                )
                row_id = result.inserted_primary_key[0]
            else:
                connection.execute(
                    update(provider_api_keys).where(provider_api_keys.c.id == existing["id"]).values(
                        api_key_ciphertext=ciphertext, status="active", cooldown_until=None, updated_at=now,
                    )
                )
                row_id = existing["id"]
        return _public({"id": row_id, "label": None, "position": 0, "status": "active", "cooldown_until": None})

    def clear_primary_key(self, command: dict[str, object], *, connection: Connection | None = None) -> None:
        """Delete the position-0 key, mirroring ``configure()`` being called with
        an empty key for a provider whose key is optional (local Ollama, OmniRoute).
        Renumbers what remains so position 0 is always the principal, the same
        way ``remove_key`` does -- otherwise a fallback key could be left
        occupying position 1 with nothing at 0.

        Pass an open ``connection`` to share the caller's transaction; see
        ``set_primary_key``."""
        provider, user_id = self._provider(command.get("provider")), self._user_id(command)
        with self._scope(connection) as connection:
            if not sa_inspect(connection).has_table("provider_api_keys"):
                return
            connection.execute(
                delete(provider_api_keys).where(
                    provider_api_keys.c.user_id == user_id, provider_api_keys.c.provider == provider, provider_api_keys.c.position == 0,
                )
            )
            self._renumber(connection, user_id, provider)


__all__ = ["PostgresProviderApiKeyAdapter", "ProviderApiKeyCredential"]
