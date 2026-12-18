"""High-level orchestration service for multi-account CLI providers."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Callable

from sqlalchemy.engine import Engine

from agentos.api.contracts import ApplicationNotFoundError
from agentos.persistence.provider_secrets import ProviderSecretCipher

from .auth_and_probe import (
    AccountProbeResult,
    CliAccountLoginManager,
    probe_account_status_and_quota,
)
from .models import (
    AccountSelectionDecision,
    CliAccountRecord,
    ConversationAccountBinding,
    RoutingPreferences,
    SshRouteSpec,
)
from .remote_ssh import probe_ssh_routes
from .routing import resolve_account_decision
from .security import normalize_cli_account_provider


@dataclass(frozen=True, slots=True)
class ResolvedTurnAccount:
    """Resolved execution plan for a single CLI turn."""

    decision: AccountSelectionDecision
    account: CliAccountRecord
    route_name: str
    ssh_route: SshRouteSpec | None
    proxy_url: str | None
    stage_media_to_remote: bool
    sticky_by_conversation: bool
    fallback_from_account_id: str | None = None


class CliAccountService:
    """Coordinates persistence, quota probing, interactive login and turn routing."""

    def __init__(
        self,
        engine: Engine,
        *,
        cipher: ProviderSecretCipher | None = None,
        login_manager: CliAccountLoginManager | None = None,
        probe_fn: Callable[..., AccountProbeResult] = probe_account_status_and_quota,
        ssh_probe_fn: Callable[..., Any] = probe_ssh_routes,
    ) -> None:
        from agentos.persistence.postgres.cli_provider_accounts import (
            PostgresCliProviderAccountStore,
        )

        self._store = PostgresCliProviderAccountStore(engine, cipher=cipher)
        self._login_manager = login_manager or CliAccountLoginManager()
        self._probe_fn = probe_fn
        self._ssh_probe_fn = ssh_probe_fn

    @property
    def store(self) -> Any:
        return self._store

    def get_overview(
        self,
        *,
        user_id: str,
        provider: str,
        conversation_id: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        norm_provider = normalize_cli_account_provider(provider)
        accounts = self._store.list_accounts(user_id, norm_provider)
        prefs = self._store.get_routing_prefs(user_id, norm_provider)
        binding = self._store.get_conversation_binding(user_id, norm_provider, conversation_id)
        decision = resolve_account_decision(accounts, prefs, binding, model=model)
        return {
            "provider": norm_provider,
            "accounts": [acc.to_public_dict() for acc in accounts],
            "routing": prefs.to_dict(),
            "conversation_binding": binding.to_dict() if binding is not None else None,
            "decision": decision.to_dict(),
        }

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
        record = self._store.create_account(
            user_id=user_id,
            provider=provider,
            label=label,
            account_kind=account_kind,
            config=config,
            proxy_url=proxy_url,
            enabled=enabled,
            email=email,
        )
        # If this is the user's first account and no primary is set yet, mark it primary.
        prefs = self._store.get_routing_prefs(user_id, record.provider)
        if prefs.primary_account_id is None:
            self._store.save_routing_prefs(
                user_id=user_id,
                provider=record.provider,
                primary_account_id=record.id,
            )
        return record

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
        return self._store.update_account(
            user_id=user_id,
            provider=provider,
            account_id=account_id,
            label=label,
            enabled=enabled,
            position=position,
            config=config,
            proxy_url=proxy_url,
            clear_proxy=clear_proxy,
        )

    def delete_account(
        self,
        *,
        user_id: str,
        provider: str,
        account_id: str,
        purge_profile_dir: bool = False,
    ) -> None:
        self._store.delete_account(
            user_id=user_id,
            provider=provider,
            account_id=account_id,
            purge_profile_dir=purge_profile_dir,
        )

    def update_routing(
        self,
        *,
        user_id: str,
        provider: str,
        scope: str = "global",
        conversation_id: str | None = None,
        mode: str | None = None,
        account_id: str | None = None,
        primary_account_id: str | None = None,
        clear_primary: bool = False,
        weekly_switch_pct: int | None = None,
        five_hour_switch_pct: int | None = None,
        sticky_by_conversation: bool | None = None,
        fallback_to_local: bool | None = None,
        stage_media_to_remote: bool | None = None,
    ) -> dict[str, Any]:
        norm_provider = normalize_cli_account_provider(provider)
        clean_scope = str(scope or "global").strip().lower()
        if clean_scope not in {"global", "conversation"}:
            raise ValueError("scope must be 'global' or 'conversation'")

        if clean_scope == "conversation":
            if not conversation_id or not str(conversation_id).strip():
                raise ValueError("conversation_id is required when scope='conversation'")
            self._store.save_conversation_override(
                user_id=user_id,
                provider=norm_provider,
                conversation_id=str(conversation_id).strip(),
                mode=mode or "inherit",
                fixed_account_id=account_id,
            )
        else:
            clear_fixed = mode == "auto"
            fixed_id = account_id if mode == "fixed" else None
            if mode == "fixed" and not fixed_id:
                raise ValueError("account_id is required when mode='fixed'")
            self._store.save_routing_prefs(
                user_id=user_id,
                provider=norm_provider,
                mode=mode,
                primary_account_id=primary_account_id,
                clear_primary=clear_primary,
                fixed_account_id=fixed_id,
                clear_fixed=clear_fixed,
                weekly_switch_pct=weekly_switch_pct,
                five_hour_switch_pct=five_hour_switch_pct,
                sticky_by_conversation=sticky_by_conversation,
                fallback_to_local=fallback_to_local,
                stage_media_to_remote=stage_media_to_remote,
            )

        return self.get_overview(
            user_id=user_id,
            provider=norm_provider,
            conversation_id=conversation_id,
        )

    def test_account(
        self,
        *,
        user_id: str,
        provider: str,
        account_id: str,
    ) -> dict[str, Any]:
        norm_provider = normalize_cli_account_provider(provider)
        account = self._store.get_account(user_id, norm_provider, account_id)
        if account is None:
            raise ApplicationNotFoundError("CLI account not found")
        proxy_url = self._store.decrypt_proxy_url(user_id, norm_provider, account_id)
        result = self._probe_fn(account, proxy_url=proxy_url)
        updated = self._store.update_runtime_state(
            user_id=user_id,
            provider=norm_provider,
            account_id=account_id,
            email=result.email,
            status=result.status,
            clear_cooldown=(result.status == "active"),
            last_quota=result.quota,
            last_health=result.health,
            last_error=result.error,
            clear_error=(result.error is None),
        )
        return {
            "result": result.to_dict(),
            "account": (updated or account).to_public_dict(),
        }

    def refresh_all_quotas(
        self,
        *,
        user_id: str,
        provider: str,
        conversation_id: str | None = None,
    ) -> dict[str, Any]:
        norm_provider = normalize_cli_account_provider(provider)
        accounts = [acc for acc in self._store.list_accounts(user_id, norm_provider) if acc.enabled]
        if accounts:
            def _probe_one(acc: CliAccountRecord) -> None:
                try:
                    proxy_url = self._store.decrypt_proxy_url(user_id, norm_provider, acc.id)
                    res = self._probe_fn(acc, proxy_url=proxy_url)
                    self._store.update_runtime_state(
                        user_id=user_id,
                        provider=norm_provider,
                        account_id=acc.id,
                        email=res.email,
                        status=res.status,
                        clear_cooldown=(res.status == "active"),
                        last_quota=res.quota,
                        last_health=res.health,
                        last_error=res.error,
                        clear_error=(res.error is None),
                    )
                except Exception as exc:  # noqa: BLE001 - best-effort per-account refresh
                    self._store.update_runtime_state(
                        user_id=user_id,
                        provider=norm_provider,
                        account_id=acc.id,
                        last_error=str(exc),
                    )

            max_workers = min(4, len(accounts))
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                list(pool.map(_probe_one, accounts))

        return self.get_overview(
            user_id=user_id,
            provider=norm_provider,
            conversation_id=conversation_id,
        )

    def start_login(
        self,
        *,
        user_id: str,
        provider: str,
        account_id: str,
    ) -> dict[str, Any]:
        norm_provider = normalize_cli_account_provider(provider)
        account = self._store.get_account(user_id, norm_provider, account_id)
        if account is None:
            raise ApplicationNotFoundError("CLI account not found")
        proxy_url = self._store.decrypt_proxy_url(user_id, norm_provider, account_id)
        return self._login_manager.start_login(account, proxy_url=proxy_url)

    def complete_login(
        self,
        *,
        user_id: str,
        provider: str,
        account_id: str,
        session_id: str,
        code_or_url: str,
    ) -> dict[str, Any]:
        norm_provider = normalize_cli_account_provider(provider)
        account = self._store.get_account(user_id, norm_provider, account_id)
        if account is None:
            raise ApplicationNotFoundError("CLI account not found")
        login_res = self._login_manager.complete_login(
            user_id=user_id,
            account_id=account_id,
            session_id=session_id,
            code_or_url=code_or_url,
        )
        # Probe immediately after OAuth exchange to capture email + fresh quota.
        proxy_url = self._store.decrypt_proxy_url(user_id, norm_provider, account_id)
        probe_res = self._probe_fn(account, proxy_url=proxy_url)
        final_email = probe_res.email or login_res.get("email") or account.email
        final_status = "active" if (probe_res.authenticated or login_res.get("ok")) else "auth_required"
        updated = self._store.update_runtime_state(
            user_id=user_id,
            provider=norm_provider,
            account_id=account_id,
            email=final_email,
            status=final_status,
            clear_cooldown=True,
            last_quota=probe_res.quota,
            last_health=probe_res.health,
            clear_error=True,
        )
        return {
            "ok": True,
            "email": final_email,
            "account": (updated or account).to_public_dict(),
        }

    def resolve_turn_execution(
        self,
        *,
        user_id: str,
        provider: str,
        conversation_id: str | None = None,
        model: str | None = None,
    ) -> ResolvedTurnAccount | None:
        """Select the runtime account + reachable route for a CLI turn, with cascade failover.

        Returns ``None`` when the user has not configured any CLI accounts so callers keep
        their exact single-account host default behavior with zero overhead.
        """
        if not self._store.has_tables():
            return None
        try:
            norm_provider = normalize_cli_account_provider(provider)
        except ValueError:
            return None
        accounts = self._store.list_accounts(user_id, norm_provider)
        if not accounts:
            return None

        prefs: RoutingPreferences = self._store.get_routing_prefs(user_id, norm_provider)
        binding: ConversationAccountBinding | None = self._store.get_conversation_binding(
            user_id, norm_provider, conversation_id
        )
        decision = resolve_account_decision(accounts, prefs, binding, model=model)
        if not decision.ordered_candidates:
            return None

        primary_choice = decision.ordered_candidates[0]
        for idx, candidate in enumerate(decision.ordered_candidates):
            fallback_from = primary_choice.id if idx > 0 else None
            if candidate.is_local:
                proxy_url = (
                    self._store.decrypt_proxy_url(user_id, norm_provider, candidate.id)
                    if candidate.account_kind == "local_isolated"
                    else None
                )
                route_name = "local_fallback" if fallback_from else "local"
                return ResolvedTurnAccount(
                    decision=decision,
                    account=candidate,
                    route_name=route_name,
                    ssh_route=None,
                    proxy_url=proxy_url,
                    stage_media_to_remote=prefs.stage_media_to_remote,
                    sticky_by_conversation=prefs.sticky_by_conversation,
                    fallback_from_account_id=fallback_from,
                )

            # SSH remote candidate: probe configured routes in order (primary -> fallback_routes)
            probe = self._ssh_probe_fn(candidate.ssh_routes())
            now_iso = datetime.now(UTC).isoformat()
            if probe.ok and probe.route is not None:
                self._store.update_runtime_state(
                    user_id=user_id,
                    provider=norm_provider,
                    account_id=candidate.id,
                    last_health={**probe.to_dict(), "checked_at": now_iso},
                    clear_error=True,
                )
                return ResolvedTurnAccount(
                    decision=decision,
                    account=candidate,
                    route_name=f"ssh:{probe.route.name}",
                    ssh_route=probe.route,
                    proxy_url=None,
                    stage_media_to_remote=prefs.stage_media_to_remote,
                    sticky_by_conversation=prefs.sticky_by_conversation,
                    fallback_from_account_id=fallback_from,
                )

            self._store.update_runtime_state(
                user_id=user_id,
                provider=norm_provider,
                account_id=candidate.id,
                status="unreachable",
                last_health={**probe.to_dict(), "checked_at": now_iso},
                last_error=probe.error or "SSH route unreachable",
            )

        return None

    def record_turn_outcome(
        self,
        *,
        user_id: str,
        provider: str,
        conversation_id: str | None,
        account_id: str,
        route_name: str,
        ok: bool,
        sticky_by_conversation: bool = True,
        is_rate_limited: bool = False,
        is_auth_error: bool = False,
        error_text: str | None = None,
    ) -> None:
        try:
            norm_provider = normalize_cli_account_provider(provider)
        except ValueError:
            return
        if ok:
            self._store.record_turn_account(
                user_id=user_id,
                provider=norm_provider,
                conversation_id=conversation_id,
                account_id=account_id,
                route=route_name,
                update_sticky=sticky_by_conversation,
            )
            self._store.update_runtime_state(
                user_id=user_id,
                provider=norm_provider,
                account_id=account_id,
                status="active",
                clear_cooldown=True,
                clear_error=True,
            )
            return

        if is_auth_error:
            self._store.update_runtime_state(
                user_id=user_id,
                provider=norm_provider,
                account_id=account_id,
                status="auth_required",
                last_error=error_text or "Authentication required",
            )
        elif is_rate_limited:
            self._store.update_runtime_state(
                user_id=user_id,
                provider=norm_provider,
                account_id=account_id,
                status="cooldown",
                cooldown_seconds=300,
                last_error=error_text or "Rate limit / quota reached",
            )
        elif error_text:
            self._store.update_runtime_state(
                user_id=user_id,
                provider=norm_provider,
                account_id=account_id,
                last_error=error_text,
            )

    def shutdown(self) -> None:
        self._login_manager.shutdown()


__all__ = [
    "CliAccountService",
    "ResolvedTurnAccount",
]
