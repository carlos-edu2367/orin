"""Persistent store for multi-account CLI provider profiles, routing prefs and conversation bindings.

Every query is strictly scoped to ``(user_id, provider)``. Optional proxy URLs
(which may embed credentials) are encrypted at rest with ``ProviderSecretCipher``
under the user's HKDF scope and never returned in plaintext via public shapes.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import shutil
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import and_, delete, func, inspect as sa_inspect, insert, select, update
from sqlalchemy.engine import Engine

from agentos.api.contracts import ApplicationNotFoundError
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.cli_accounts.models import (
    ACCOUNT_STATUSES,
    CONVERSATION_MODES,
    DEFAULT_FIVE_HOUR_SWITCH_PCT,
    DEFAULT_WEEKLY_SWITCH_PCT,
    ROUTING_MODES,
    CliAccountRecord,
    ConversationAccountBinding,
    ProxyDecryptionError,
    RoutingPreferences,
)
from agentos.cli_accounts.security import (
    mask_proxy_url,
    normalize_cli_account_provider,
    redact_proxy_urls_in_data,
    redact_proxy_urls_in_text,
    validate_account_config,
    validate_account_kind,
    validate_isolated_profile_dir,
    validate_label,
    validate_proxy_url,
)

from .schema import (
    cli_account_routing_prefs,
    cli_conversation_account_bindings,
    cli_provider_accounts,
    conversations,
)


def _as_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _parse_json_dict(raw: object) -> dict[str, Any] | None:
    if raw is None:
        return None
    if isinstance(raw, dict):
        return raw
    text = str(raw).strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except Exception:  # noqa: BLE001
        return None
    return parsed if isinstance(parsed, dict) else None


class PostgresCliProviderAccountStore:
    """SQLite/Postgres store for CLI provider accounts and routing state."""

    def __init__(
        self,
        engine: Engine,
        *,
        cipher: ProviderSecretCipher | None = None,
    ) -> None:
        self._engine = engine
        self._cipher = cipher or ProviderSecretCipher.from_environment(required=False)

    def _encrypt_proxy(self, user_id: str, proxy_url: str | None) -> str | None:
        if not proxy_url:
            return None
        return self._cipher.encrypt(proxy_url, scope=user_id)

    def _decrypt_proxy_for_display(self, user_id: str, ciphertext: str | None) -> str | None:
        if not ciphertext:
            return None
        try:
            return self._cipher.decrypt(ciphertext, scope=user_id)
        except Exception:  # noqa: BLE001
            return None

    def _decrypt_proxy_strict(self, user_id: str, ciphertext: str | None) -> str | None:
        if not ciphertext:
            return None
        try:
            plaintext = self._cipher.decrypt(ciphertext, scope=user_id)
        except Exception as exc:  # noqa: BLE001
            raise ProxyDecryptionError(
                "Proxy credentials could not be decrypted; reconfigure the proxy for this account."
            ) from exc
        clean = str(plaintext or "").strip()
        if not clean:
            raise ProxyDecryptionError(
                "Proxy credentials decrypted to an empty value; reconfigure the proxy for this account."
            )
        return clean

    def _row_to_record(self, row: Any) -> CliAccountRecord:
        user_id = str(row["user_id"])
        raw_ct = row["proxy_url_ciphertext"]
        decrypted_proxy = self._decrypt_proxy_for_display(user_id, str(raw_ct) if raw_ct else None)
        return CliAccountRecord(
            id=str(row["id"]),
            user_id=user_id,
            provider=str(row["provider"]),
            label=str(row["label"]),
            email=str(row["email"]) if row["email"] else None,
            account_kind=str(row["account_kind"]),
            position=int(row["position"]),
            enabled=bool(row["enabled"]),
            status=str(row["status"]),
            cooldown_until=_as_aware(row["cooldown_until"]),
            config=_parse_json_dict(row["config_json"]) or {},
            has_proxy=bool(raw_ct),
            proxy_url_masked=(mask_proxy_url(decrypted_proxy) or "***") if raw_ct else None,
            last_quota=_parse_json_dict(row["last_quota_json"]),
            last_health=_parse_json_dict(row["last_health_json"]),
            last_error=str(row["last_error"]) if row["last_error"] else None,
            created_at=_as_aware(row["created_at"]) or datetime.now(UTC),
            updated_at=_as_aware(row["updated_at"]) or datetime.now(UTC),
        )

    def has_tables(self) -> bool:
        with self._engine.connect() as conn:
            return bool(sa_inspect(conn).has_table("cli_provider_accounts"))

    def list_accounts(self, user_id: str, provider: str) -> list[CliAccountRecord]:
        clean_user = str(user_id or "").strip()
        if not clean_user:
            raise ValueError("user_id is required")
        norm_provider = normalize_cli_account_provider(provider)
        with self._engine.connect() as conn:
            if not sa_inspect(conn).has_table("cli_provider_accounts"):
                return []
            rows = (
                conn.execute(
                    select(cli_provider_accounts)
                    .where(
                        cli_provider_accounts.c.user_id == clean_user,
                        cli_provider_accounts.c.provider == norm_provider,
                    )
                    .order_by(
                        cli_provider_accounts.c.position.asc(),
                        cli_provider_accounts.c.created_at.asc(),
                    )
                )
                .mappings()
                .all()
            )
        return [self._row_to_record(row) for row in rows]

    def get_account(
        self,
        user_id: str,
        provider: str,
        account_id: str,
    ) -> CliAccountRecord | None:
        clean_user = str(user_id or "").strip()
        clean_id = str(account_id or "").strip()
        if not clean_user or not clean_id:
            return None
        norm_provider = normalize_cli_account_provider(provider)
        with self._engine.connect() as conn:
            if not sa_inspect(conn).has_table("cli_provider_accounts"):
                return None
            row = (
                conn.execute(
                    select(cli_provider_accounts).where(
                        cli_provider_accounts.c.id == clean_id,
                        cli_provider_accounts.c.user_id == clean_user,
                        cli_provider_accounts.c.provider == norm_provider,
                    )
                )
                .mappings()
                .first()
            )
        return self._row_to_record(row) if row is not None else None

    def decrypt_proxy_url(
        self,
        user_id: str,
        provider: str,
        account_id: str,
    ) -> str | None:
        """Decrypt an account's proxy URL for runtime execution only."""
        clean_user = str(user_id or "").strip()
        clean_id = str(account_id or "").strip()
        if not clean_user or not clean_id:
            return None
        norm_provider = normalize_cli_account_provider(provider)
        with self._engine.connect() as conn:
            if not sa_inspect(conn).has_table("cli_provider_accounts"):
                return None
            ct = conn.execute(
                select(cli_provider_accounts.c.proxy_url_ciphertext).where(
                    cli_provider_accounts.c.id == clean_id,
                    cli_provider_accounts.c.user_id == clean_user,
                    cli_provider_accounts.c.provider == norm_provider,
                )
            ).scalar_one_or_none()
        return self._decrypt_proxy_strict(clean_user, str(ct) if ct else None)

    def create_account(
        self,
        *,
        user_id: str,
        provider: str,
        label: str,
        account_kind: str,
        config: dict[str, Any] | None = None,
        proxy_url: str | None = None,
        enabled: bool = True,
        email: str | None = None,
    ) -> CliAccountRecord:
        clean_user = str(user_id or "").strip()
        if not clean_user:
            raise ValueError("user_id is required")
        norm_provider = normalize_cli_account_provider(provider)
        norm_kind = validate_account_kind(account_kind)
        clean_label = validate_label(label)
        clean_proxy = validate_proxy_url(proxy_url)
        if clean_proxy and norm_kind != "local_isolated":
            raise ValueError("proxy_url is only supported on local_isolated accounts")

        account_id = f"clia_{uuid4().hex[:16]}"
        clean_config = validate_account_config(
            norm_kind,
            config,
            provider=norm_provider,
            account_id=account_id,
        )
        now = datetime.now(UTC)
        clean_email = str(email).strip()[:256] if email and str(email).strip() else None
        initial_status = "active" if norm_kind == "local_default" else "auth_required"
        if clean_email:
            initial_status = "active"

        with self._engine.begin() as conn:
            if norm_kind == "local_default":
                existing_default = conn.execute(
                    select(cli_provider_accounts.c.id).where(
                        cli_provider_accounts.c.user_id == clean_user,
                        cli_provider_accounts.c.provider == norm_provider,
                        cli_provider_accounts.c.account_kind == "local_default",
                    )
                ).first()
                if existing_default is not None:
                    raise ValueError("a local_default account already exists for this provider")

            next_pos = int(
                conn.execute(
                    select(
                        func.coalesce(func.max(cli_provider_accounts.c.position), -1) + 1
                    ).where(
                        cli_provider_accounts.c.user_id == clean_user,
                        cli_provider_accounts.c.provider == norm_provider,
                    )
                ).scalar_one()
            )
            conn.execute(
                insert(cli_provider_accounts).values(
                    id=account_id,
                    user_id=clean_user,
                    provider=norm_provider,
                    label=clean_label,
                    email=clean_email,
                    account_kind=norm_kind,
                    position=next_pos,
                    enabled=bool(enabled),
                    status=initial_status,
                    cooldown_until=None,
                    config_json=json.dumps(clean_config, ensure_ascii=False),
                    proxy_url_ciphertext=self._encrypt_proxy(clean_user, clean_proxy),
                    last_quota_json=None,
                    last_health_json=None,
                    last_error=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            row = (
                conn.execute(
                    select(cli_provider_accounts).where(
                        cli_provider_accounts.c.id == account_id
                    )
                )
                .mappings()
                .one()
            )
        return self._row_to_record(row)

    def update_account(
        self,
        *,
        user_id: str,
        provider: str,
        account_id: str,
        label: str | None = None,
        enabled: bool | None = None,
        position: int | None = None,
        config: dict[str, Any] | None = None,
        proxy_url: str | None = None,
        clear_proxy: bool = False,
    ) -> CliAccountRecord:
        clean_user = str(user_id or "").strip()
        clean_id = str(account_id or "").strip()
        norm_provider = normalize_cli_account_provider(provider)
        now = datetime.now(UTC)

        with self._engine.begin() as conn:
            row = (
                conn.execute(
                    select(cli_provider_accounts).where(
                        cli_provider_accounts.c.id == clean_id,
                        cli_provider_accounts.c.user_id == clean_user,
                        cli_provider_accounts.c.provider == norm_provider,
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise ApplicationNotFoundError("CLI account not found")

            values: dict[str, Any] = {"updated_at": now}
            kind = str(row["account_kind"])
            if label is not None:
                values["label"] = validate_label(label)
            if enabled is not None:
                values["enabled"] = bool(enabled)
            if position is not None:
                values["position"] = max(0, int(position))
            if config is not None:
                merged_cfg = dict(_parse_json_dict(row["config_json"]) or {})
                merged_cfg.update(config)
                clean_cfg = validate_account_config(
                    kind,
                    merged_cfg,
                    provider=norm_provider,
                    account_id=clean_id,
                )
                values["config_json"] = json.dumps(clean_cfg, ensure_ascii=False)
            if clear_proxy:
                values["proxy_url_ciphertext"] = None
                if str(row["status"]) == "error":
                    values["status"] = "active" if row["email"] else "auth_required"
                    values["last_error"] = None
            elif proxy_url is not None:
                clean_proxy = validate_proxy_url(proxy_url)
                if clean_proxy and kind != "local_isolated":
                    raise ValueError("proxy_url is only supported on local_isolated accounts")
                values["proxy_url_ciphertext"] = self._encrypt_proxy(clean_user, clean_proxy)
                if str(row["status"]) == "error":
                    values["status"] = "active" if row["email"] else "auth_required"
                    values["last_error"] = None

            conn.execute(
                update(cli_provider_accounts)
                .where(
                    cli_provider_accounts.c.id == clean_id,
                    cli_provider_accounts.c.user_id == clean_user,
                    cli_provider_accounts.c.provider == norm_provider,
                )
                .values(**values)
            )
            updated = (
                conn.execute(
                    select(cli_provider_accounts).where(
                        cli_provider_accounts.c.id == clean_id
                    )
                )
                .mappings()
                .one()
            )
        return self._row_to_record(updated)

    def delete_account(
        self,
        *,
        user_id: str,
        provider: str,
        account_id: str,
        purge_profile_dir: bool = False,
    ) -> None:
        clean_user = str(user_id or "").strip()
        clean_id = str(account_id or "").strip()
        norm_provider = normalize_cli_account_provider(provider)

        profile_to_purge: Path | None = None
        with self._engine.begin() as conn:
            row = (
                conn.execute(
                    select(cli_provider_accounts).where(
                        cli_provider_accounts.c.id == clean_id,
                        cli_provider_accounts.c.user_id == clean_user,
                        cli_provider_accounts.c.provider == norm_provider,
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise ApplicationNotFoundError("CLI account not found")

            if purge_profile_dir and str(row["account_kind"]) == "local_isolated":
                cfg = _parse_json_dict(row["config_json"]) or {}
                raw_dir = str(cfg.get("profile_dir") or "").strip()
                if raw_dir:
                    try:
                        validated_dir = validate_isolated_profile_dir(
                            raw_dir,
                            provider=norm_provider,
                            account_id=clean_id,
                            require_exact=True,
                            # Accounts created by the first version of PR #6 live in the legacy
                            # ~/.orin/cli-accounts/<provider>/<id>; purge that exact folder too so
                            # its OAuth tokens do not stay on disk. require_exact keeps it scoped.
                            allow_legacy=True,
                        )
                        candidate = Path(validated_dir)
                        if not candidate.is_symlink():
                            profile_to_purge = candidate
                    except ValueError:
                        # Safety: never purge anything that is not the exact derived profile dir.
                        profile_to_purge = None

            conn.execute(
                delete(cli_provider_accounts).where(
                    cli_provider_accounts.c.id == clean_id,
                    cli_provider_accounts.c.user_id == clean_user,
                    cli_provider_accounts.c.provider == norm_provider,
                )
            )

            # Clear stale references in routing prefs and conversation bindings.
            now = datetime.now(UTC)
            if sa_inspect(conn).has_table("cli_account_routing_prefs"):
                prefs_row = (
                    conn.execute(
                        select(cli_account_routing_prefs).where(
                            cli_account_routing_prefs.c.user_id == clean_user,
                            cli_account_routing_prefs.c.provider == norm_provider,
                        )
                    )
                    .mappings()
                    .first()
                )
                if prefs_row is not None:
                    patch: dict[str, Any] = {}
                    if prefs_row["primary_account_id"] == clean_id:
                        patch["primary_account_id"] = None
                    if prefs_row["fixed_account_id"] == clean_id:
                        patch["fixed_account_id"] = None
                        patch["mode"] = "auto"
                    if patch:
                        patch["updated_at"] = now
                        conn.execute(
                            update(cli_account_routing_prefs)
                            .where(
                                cli_account_routing_prefs.c.user_id == clean_user,
                                cli_account_routing_prefs.c.provider == norm_provider,
                            )
                            .values(**patch)
                        )

            if sa_inspect(conn).has_table("cli_conversation_account_bindings"):
                conn.execute(
                    update(cli_conversation_account_bindings)
                    .where(
                        cli_conversation_account_bindings.c.user_id == clean_user,
                        cli_conversation_account_bindings.c.provider == norm_provider,
                        cli_conversation_account_bindings.c.fixed_account_id == clean_id,
                    )
                    .values(mode="inherit", fixed_account_id=None, updated_at=now)
                )
                conn.execute(
                    update(cli_conversation_account_bindings)
                    .where(
                        cli_conversation_account_bindings.c.user_id == clean_user,
                        cli_conversation_account_bindings.c.provider == norm_provider,
                        cli_conversation_account_bindings.c.sticky_account_id == clean_id,
                    )
                    .values(sticky_account_id=None, updated_at=now)
                )

            # Compact remaining positions.
            remaining = (
                conn.execute(
                    select(cli_provider_accounts.c.id)
                    .where(
                        cli_provider_accounts.c.user_id == clean_user,
                        cli_provider_accounts.c.provider == norm_provider,
                    )
                    .order_by(cli_provider_accounts.c.position.asc())
                )
                .scalars()
                .all()
            )
            for idx, rem_id in enumerate(remaining):
                conn.execute(
                    update(cli_provider_accounts)
                    .where(cli_provider_accounts.c.id == rem_id)
                    .values(position=idx)
                )

        if profile_to_purge is not None and not profile_to_purge.is_symlink() and profile_to_purge.exists():
            shutil.rmtree(profile_to_purge, ignore_errors=True)

    def update_runtime_state(
        self,
        *,
        user_id: str,
        provider: str,
        account_id: str,
        email: str | None = None,
        status: str | None = None,
        cooldown_seconds: int | None = None,
        clear_cooldown: bool = False,
        last_quota: dict[str, Any] | None = None,
        last_health: dict[str, Any] | None = None,
        last_error: str | None = None,
        clear_error: bool = False,
    ) -> CliAccountRecord | None:
        clean_user = str(user_id or "").strip()
        clean_id = str(account_id or "").strip()
        norm_provider = normalize_cli_account_provider(provider)
        now = datetime.now(UTC)

        values: dict[str, Any] = {"updated_at": now}
        if email is not None:
            values["email"] = str(email).strip()[:256] or None
        if status is not None:
            if status not in ACCOUNT_STATUSES:
                raise ValueError(f"invalid status: {status}")
            values["status"] = status
        if clear_cooldown:
            values["cooldown_until"] = None
        elif cooldown_seconds is not None:
            values["cooldown_until"] = now + timedelta(seconds=max(1, int(cooldown_seconds)))
            if "status" not in values:
                values["status"] = "cooldown"
        if last_quota is not None:
            values["last_quota_json"] = json.dumps(last_quota, ensure_ascii=False)
        if last_health is not None:
            sanitized_health = redact_proxy_urls_in_data(last_health)
            values["last_health_json"] = json.dumps(sanitized_health, ensure_ascii=False)
        if clear_error:
            values["last_error"] = None
        elif last_error is not None:
            sanitized_error = redact_proxy_urls_in_text(str(last_error)) or ""
            values["last_error"] = sanitized_error[:500]

        with self._engine.begin() as conn:
            if not sa_inspect(conn).has_table("cli_provider_accounts"):
                return None
            result = conn.execute(
                update(cli_provider_accounts)
                .where(
                    cli_provider_accounts.c.id == clean_id,
                    cli_provider_accounts.c.user_id == clean_user,
                    cli_provider_accounts.c.provider == norm_provider,
                )
                .values(**values)
            )
            if result.rowcount == 0:
                return None
            row = (
                conn.execute(
                    select(cli_provider_accounts).where(
                        cli_provider_accounts.c.id == clean_id
                    )
                )
                .mappings()
                .first()
            )
        return self._row_to_record(row) if row is not None else None

    def get_routing_prefs(self, user_id: str, provider: str) -> RoutingPreferences:
        clean_user = str(user_id or "").strip()
        norm_provider = normalize_cli_account_provider(provider)
        with self._engine.connect() as conn:
            if not sa_inspect(conn).has_table("cli_account_routing_prefs"):
                return RoutingPreferences(user_id=clean_user, provider=norm_provider)
            row = (
                conn.execute(
                    select(cli_account_routing_prefs).where(
                        cli_account_routing_prefs.c.user_id == clean_user,
                        cli_account_routing_prefs.c.provider == norm_provider,
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            return RoutingPreferences(user_id=clean_user, provider=norm_provider)
        return RoutingPreferences(
            user_id=clean_user,
            provider=norm_provider,
            mode=str(row["mode"]),
            primary_account_id=str(row["primary_account_id"]) if row["primary_account_id"] else None,
            fixed_account_id=str(row["fixed_account_id"]) if row["fixed_account_id"] else None,
            weekly_switch_pct=int(row["weekly_switch_pct"]),
            five_hour_switch_pct=int(row["five_hour_switch_pct"]),
            sticky_by_conversation=bool(row["sticky_by_conversation"]),
            fallback_to_local=bool(row["fallback_to_local"]),
            stage_media_to_remote=bool(row["stage_media_to_remote"]),
            updated_at=_as_aware(row["updated_at"]),
        )

    def save_routing_prefs(
        self,
        *,
        user_id: str,
        provider: str,
        mode: str | None = None,
        primary_account_id: str | None = None,
        clear_primary: bool = False,
        fixed_account_id: str | None = None,
        clear_fixed: bool = False,
        weekly_switch_pct: int | None = None,
        five_hour_switch_pct: int | None = None,
        sticky_by_conversation: bool | None = None,
        fallback_to_local: bool | None = None,
        stage_media_to_remote: bool | None = None,
    ) -> RoutingPreferences:
        clean_user = str(user_id or "").strip()
        norm_provider = normalize_cli_account_provider(provider)
        current = self.get_routing_prefs(clean_user, norm_provider)

        next_mode = current.mode if mode is None else str(mode).strip().lower()
        if next_mode not in ROUTING_MODES:
            raise ValueError(f"invalid routing mode: {next_mode!r}")

        next_primary = None if clear_primary else (
            primary_account_id if primary_account_id is not None else current.primary_account_id
        )
        next_fixed = None if clear_fixed else (
            fixed_account_id if fixed_account_id is not None else current.fixed_account_id
        )
        if next_mode == "auto":
            next_fixed = None

        next_weekly = (
            current.weekly_switch_pct
            if weekly_switch_pct is None
            else max(10, min(99, int(weekly_switch_pct)))
        )
        next_5h = (
            current.five_hour_switch_pct
            if five_hour_switch_pct is None
            else max(10, min(99, int(five_hour_switch_pct)))
        )
        next_sticky = (
            current.sticky_by_conversation
            if sticky_by_conversation is None
            else bool(sticky_by_conversation)
        )
        next_fallback = (
            current.fallback_to_local
            if fallback_to_local is None
            else bool(fallback_to_local)
        )
        next_stage = (
            current.stage_media_to_remote
            if stage_media_to_remote is None
            else bool(stage_media_to_remote)
        )
        now = datetime.now(UTC)

        with self._engine.begin() as conn:
            # Verify referenced account IDs belong to this user+provider.
            for ref_name, ref_id in (("primary_account_id", next_primary), ("fixed_account_id", next_fixed)):
                if ref_id:
                    exists = conn.execute(
                        select(cli_provider_accounts.c.id).where(
                            cli_provider_accounts.c.id == ref_id,
                            cli_provider_accounts.c.user_id == clean_user,
                            cli_provider_accounts.c.provider == norm_provider,
                        )
                    ).first()
                    if exists is None:
                        raise ApplicationNotFoundError(f"{ref_name} not found")

            existing = conn.execute(
                select(cli_account_routing_prefs.c.user_id).where(
                    cli_account_routing_prefs.c.user_id == clean_user,
                    cli_account_routing_prefs.c.provider == norm_provider,
                )
            ).first()
            values = {
                "mode": next_mode,
                "primary_account_id": next_primary,
                "fixed_account_id": next_fixed,
                "weekly_switch_pct": next_weekly,
                "five_hour_switch_pct": next_5h,
                "sticky_by_conversation": next_sticky,
                "fallback_to_local": next_fallback,
                "stage_media_to_remote": next_stage,
                "updated_at": now,
            }
            if existing is None:
                conn.execute(
                    insert(cli_account_routing_prefs).values(
                        user_id=clean_user,
                        provider=norm_provider,
                        **values,
                    )
                )
            else:
                conn.execute(
                    update(cli_account_routing_prefs)
                    .where(
                        cli_account_routing_prefs.c.user_id == clean_user,
                        cli_account_routing_prefs.c.provider == norm_provider,
                    )
                    .values(**values)
                )

        return RoutingPreferences(
            user_id=clean_user,
            provider=norm_provider,
            mode=next_mode,
            primary_account_id=next_primary,
            fixed_account_id=next_fixed,
            weekly_switch_pct=next_weekly,
            five_hour_switch_pct=next_5h,
            sticky_by_conversation=next_sticky,
            fallback_to_local=next_fallback,
            stage_media_to_remote=next_stage,
            updated_at=now,
        )

    def get_conversation_binding(
        self,
        user_id: str,
        provider: str,
        conversation_id: str | None,
    ) -> ConversationAccountBinding | None:
        clean_user = str(user_id or "").strip()
        clean_cid = str(conversation_id or "").strip()
        if not clean_user or not clean_cid:
            return None
        norm_provider = normalize_cli_account_provider(provider)
        with self._engine.connect() as conn:
            if not sa_inspect(conn).has_table("cli_conversation_account_bindings"):
                return None
            row = (
                conn.execute(
                    select(cli_conversation_account_bindings).where(
                        cli_conversation_account_bindings.c.user_id == clean_user,
                        cli_conversation_account_bindings.c.conversation_id == clean_cid,
                        cli_conversation_account_bindings.c.provider == norm_provider,
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            return None
        return ConversationAccountBinding(
            user_id=clean_user,
            conversation_id=clean_cid,
            provider=norm_provider,
            mode=str(row["mode"]),
            fixed_account_id=str(row["fixed_account_id"]) if row["fixed_account_id"] else None,
            sticky_account_id=str(row["sticky_account_id"]) if row["sticky_account_id"] else None,
            last_used_account_id=str(row["last_used_account_id"]) if row["last_used_account_id"] else None,
            last_route=str(row["last_route"]) if row["last_route"] else None,
            updated_at=_as_aware(row["updated_at"]),
        )

    def save_conversation_override(
        self,
        *,
        user_id: str,
        provider: str,
        conversation_id: str,
        mode: str,
        fixed_account_id: str | None = None,
    ) -> ConversationAccountBinding:
        clean_user = str(user_id or "").strip()
        clean_cid = str(conversation_id or "").strip()
        if not clean_cid:
            raise ValueError("conversation_id is required")
        norm_provider = normalize_cli_account_provider(provider)
        norm_mode = str(mode or "").strip().lower()
        if norm_mode not in CONVERSATION_MODES:
            raise ValueError(f"invalid conversation routing mode: {norm_mode!r}")

        next_fixed = fixed_account_id if norm_mode == "fixed" else None
        if norm_mode == "fixed" and not next_fixed:
            raise ValueError("account_id is required when conversation mode is fixed")

        now = datetime.now(UTC)
        with self._engine.begin() as conn:
            if next_fixed:
                exists = conn.execute(
                    select(cli_provider_accounts.c.id).where(
                        cli_provider_accounts.c.id == next_fixed,
                        cli_provider_accounts.c.user_id == clean_user,
                        cli_provider_accounts.c.provider == norm_provider,
                    )
                ).first()
                if exists is None:
                    raise ApplicationNotFoundError("account_id not found")

            existing = (
                conn.execute(
                    select(cli_conversation_account_bindings).where(
                        cli_conversation_account_bindings.c.user_id == clean_user,
                        cli_conversation_account_bindings.c.conversation_id == clean_cid,
                        cli_conversation_account_bindings.c.provider == norm_provider,
                    )
                )
                .mappings()
                .first()
            )
            if existing is None:
                conn.execute(
                    insert(cli_conversation_account_bindings).values(
                        user_id=clean_user,
                        conversation_id=clean_cid,
                        provider=norm_provider,
                        mode=norm_mode,
                        fixed_account_id=next_fixed,
                        sticky_account_id=next_fixed if norm_mode == "fixed" else None,
                        last_used_account_id=None,
                        last_route=None,
                        updated_at=now,
                    )
                )
            else:
                update_values: dict[str, Any] = {
                    "mode": norm_mode,
                    "fixed_account_id": next_fixed,
                    "updated_at": now,
                }
                if norm_mode == "fixed" and next_fixed:
                    update_values["sticky_account_id"] = next_fixed
                conn.execute(
                    update(cli_conversation_account_bindings)
                    .where(
                        cli_conversation_account_bindings.c.user_id == clean_user,
                        cli_conversation_account_bindings.c.conversation_id == clean_cid,
                        cli_conversation_account_bindings.c.provider == norm_provider,
                    )
                    .values(**update_values)
                )
        binding = self.get_conversation_binding(clean_user, norm_provider, clean_cid)
        assert binding is not None
        return binding

    def record_turn_account(
        self,
        *,
        user_id: str,
        provider: str,
        conversation_id: str | None,
        account_id: str,
        route: str,
        update_sticky: bool = True,
    ) -> None:
        clean_user = str(user_id or "").strip()
        clean_cid = str(conversation_id or "").strip()
        if not clean_user or not clean_cid:
            return
        norm_provider = normalize_cli_account_provider(provider)
        now = datetime.now(UTC)
        with self._engine.begin() as conn:
            if not sa_inspect(conn).has_table("cli_conversation_account_bindings"):
                return
            existing = (
                conn.execute(
                    select(cli_conversation_account_bindings).where(
                        cli_conversation_account_bindings.c.user_id == clean_user,
                        cli_conversation_account_bindings.c.conversation_id == clean_cid,
                        cli_conversation_account_bindings.c.provider == norm_provider,
                    )
                )
                .mappings()
                .first()
            )
            if existing is None:
                conn.execute(
                    insert(cli_conversation_account_bindings).values(
                        user_id=clean_user,
                        conversation_id=clean_cid,
                        provider=norm_provider,
                        mode="inherit",
                        fixed_account_id=None,
                        sticky_account_id=account_id if update_sticky else None,
                        last_used_account_id=account_id,
                        last_route=route[:64],
                        updated_at=now,
                    )
                )
            else:
                values: dict[str, Any] = {
                    "last_used_account_id": account_id,
                    "last_route": route[:64],
                    "updated_at": now,
                }
                if update_sticky:
                    values["sticky_account_id"] = account_id
                conn.execute(
                    update(cli_conversation_account_bindings)
                    .where(
                        cli_conversation_account_bindings.c.user_id == clean_user,
                        cli_conversation_account_bindings.c.conversation_id == clean_cid,
                        cli_conversation_account_bindings.c.provider == norm_provider,
                    )
                    .values(**values)
                )

    def list_recent_bindings(
        self,
        user_id: str,
        provider: str,
        *,
        limit: int = 6,
    ) -> list[dict[str, Any]]:
        """List recent conversation account bindings strictly scoped to `(user_id, provider)`."""
        clean_user = str(user_id or "").strip()
        if not clean_user:
            return []
        norm_provider = normalize_cli_account_provider(provider)
        capped_limit = max(1, min(20, int(limit)))

        with self._engine.connect() as conn:
            inspector = sa_inspect(conn)
            if not inspector.has_table("cli_conversation_account_bindings"):
                return []

            accounts_by_id: dict[str, tuple[str, str]] = {}
            if inspector.has_table("cli_provider_accounts"):
                acc_rows = (
                    conn.execute(
                        select(
                            cli_provider_accounts.c.id,
                            cli_provider_accounts.c.label,
                            cli_provider_accounts.c.account_kind,
                        ).where(
                            cli_provider_accounts.c.user_id == clean_user,
                            cli_provider_accounts.c.provider == norm_provider,
                        )
                    )
                    .mappings()
                    .all()
                )
                for acc_row in acc_rows:
                    accounts_by_id[str(acc_row["id"])] = (
                        str(acc_row["label"]),
                        str(acc_row["account_kind"]),
                    )

            has_conversations = inspector.has_table("conversations")
            if has_conversations:
                stmt = (
                    select(
                        cli_conversation_account_bindings.c.conversation_id,
                        cli_conversation_account_bindings.c.mode,
                        cli_conversation_account_bindings.c.fixed_account_id,
                        cli_conversation_account_bindings.c.sticky_account_id,
                        cli_conversation_account_bindings.c.last_used_account_id,
                        cli_conversation_account_bindings.c.last_route,
                        cli_conversation_account_bindings.c.updated_at,
                        conversations.c.title.label("conversation_title"),
                    )
                    .select_from(
                        cli_conversation_account_bindings.outerjoin(
                            conversations,
                            and_(
                                conversations.c.conversation_id
                                == cli_conversation_account_bindings.c.conversation_id,
                                conversations.c.user_id == clean_user,
                            ),
                        )
                    )
                    .where(
                        cli_conversation_account_bindings.c.user_id == clean_user,
                        cli_conversation_account_bindings.c.provider == norm_provider,
                    )
                    .order_by(cli_conversation_account_bindings.c.updated_at.desc())
                    .limit(capped_limit)
                )
            else:
                stmt = (
                    select(
                        cli_conversation_account_bindings.c.conversation_id,
                        cli_conversation_account_bindings.c.mode,
                        cli_conversation_account_bindings.c.fixed_account_id,
                        cli_conversation_account_bindings.c.sticky_account_id,
                        cli_conversation_account_bindings.c.last_used_account_id,
                        cli_conversation_account_bindings.c.last_route,
                        cli_conversation_account_bindings.c.updated_at,
                    )
                    .where(
                        cli_conversation_account_bindings.c.user_id == clean_user,
                        cli_conversation_account_bindings.c.provider == norm_provider,
                    )
                    .order_by(cli_conversation_account_bindings.c.updated_at.desc())
                    .limit(capped_limit)
                )

            rows = conn.execute(stmt).mappings().all()

        items: list[dict[str, Any]] = []
        for row in rows:
            account_id = (
                str(row["last_used_account_id"])
                if row["last_used_account_id"]
                else (
                    str(row["fixed_account_id"])
                    if row["fixed_account_id"]
                    else (str(row["sticky_account_id"]) if row["sticky_account_id"] else None)
                )
            )
            acc_meta = accounts_by_id.get(account_id) if account_id else None
            raw_title = row.get("conversation_title") if has_conversations else None
            title = str(raw_title).strip() if raw_title else None
            updated = _as_aware(row["updated_at"])
            items.append(
                {
                    "conversation_id": str(row["conversation_id"]),
                    "title": title or None,
                    "account_id": account_id,
                    "account_label": acc_meta[0] if acc_meta is not None else None,
                    "account_kind": acc_meta[1] if acc_meta is not None else None,
                    "mode": str(row["mode"]),
                    "route": str(row["last_route"]) if row["last_route"] else None,
                    "updated_at": updated.isoformat() if updated is not None else None,
                }
            )
        return items

    def list_multi_account_scopes(
        self,
        *,
        min_enabled_accounts: int = 2,
    ) -> list[tuple[str, str]]:
        """Return `(user_id, provider)` scopes having at least `min_enabled_accounts` enabled accounts."""
        threshold = max(1, int(min_enabled_accounts))
        with self._engine.connect() as conn:
            if not sa_inspect(conn).has_table("cli_provider_accounts"):
                return []
            rows = (
                conn.execute(
                    select(
                        cli_provider_accounts.c.user_id,
                        cli_provider_accounts.c.provider,
                    )
                    .where(cli_provider_accounts.c.enabled.is_(True))
                    .group_by(
                        cli_provider_accounts.c.user_id,
                        cli_provider_accounts.c.provider,
                    )
                    .having(func.count(cli_provider_accounts.c.id) >= threshold)
                )
                .all()
            )
        return [(str(uid), str(prov)) for uid, prov in rows]


__all__ = [
    "DEFAULT_FIVE_HOUR_SWITCH_PCT",
    "DEFAULT_WEEKLY_SWITCH_PCT",
    "PostgresCliProviderAccountStore",
]
