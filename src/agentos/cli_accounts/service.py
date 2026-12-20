"""High-level orchestration service for multi-account CLI providers."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
import logging
import threading
from typing import Any, Callable, Collection, Sequence

from sqlalchemy.engine import Engine

from agentos.api.contracts import ApplicationNotFoundError
from agentos.persistence.provider_secrets import ProviderSecretCipher

from .auth_and_probe import (
    AccountProbeResult,
    CliAccountLoginManager,
    has_local_antigravity_login,
    probe_account_status_and_quota,
)
from .models import (
    AccountSelectionDecision,
    CliAccountRecord,
    CliAccountUnavailableError,
    ConversationAccountBinding,
    ProxyDecryptionError,
    RoutingPreferences,
    SshRouteSpec,
)
from .remote_ssh import probe_ssh_routes
from .routing import resolve_account_decision
from .security import (
    normalize_cli_account_provider,
    redact_proxy_urls_in_data,
    validate_isolated_profile_dir,
)


_LOGGER = logging.getLogger("agentos.cli_accounts.service")

DEFAULT_QUOTA_REFRESH_INTERVAL_SECONDS: float = 240.0
_PROXY_DECRYPT_ERROR_MESSAGE = (
    "Proxy configurado não pôde ser decifrado; reconfigure o proxy da conta antes de continuar."
)


def _provider_display_name(provider: str) -> str:
    if provider == "google-antigravity":
        return "Antigravity"
    return provider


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
        local_login_check_fn: Callable[[], bool] = has_local_antigravity_login,
    ) -> None:
        from agentos.persistence.postgres.cli_provider_accounts import (
            PostgresCliProviderAccountStore,
        )

        self._store = PostgresCliProviderAccountStore(engine, cipher=cipher)
        self._login_manager = login_manager or CliAccountLoginManager()
        self._probe_fn = probe_fn
        self._ssh_probe_fn = ssh_probe_fn
        self._local_login_check_fn = local_login_check_fn
        self._enabled_accounts_cache_lock = threading.Lock()
        self._enabled_accounts_cache: dict[tuple[str, str], bool] = {}
        self._quota_refresh_guard = threading.Lock()
        self._quota_refresh_lifecycle_lock = threading.Lock()
        self._quota_refresh_stop = threading.Event()
        self._quota_refresh_thread: threading.Thread | None = None

    def _cache_key(self, user_id: str, provider: str) -> tuple[str, str]:
        try:
            norm_provider = normalize_cli_account_provider(provider)
        except ValueError:
            norm_provider = str(provider or "").strip().lower()
        return (str(user_id or "").strip(), norm_provider)

    def _record_enabled_accounts_state(
        self,
        user_id: str,
        provider: str,
        accounts: Sequence[CliAccountRecord],
    ) -> None:
        key = self._cache_key(user_id, provider)
        has_enabled = any(acc.enabled for acc in accounts)
        with self._enabled_accounts_cache_lock:
            self._enabled_accounts_cache[key] = has_enabled

    def _refresh_enabled_accounts_cache(self, user_id: str, provider: str) -> None:
        try:
            norm_provider = normalize_cli_account_provider(provider)
            accounts = self._store.list_accounts(user_id, norm_provider)
        except Exception:  # noqa: BLE001 - cache refresh is best-effort
            return
        self._record_enabled_accounts_state(user_id, norm_provider, accounts)

    def has_cached_enabled_accounts(self, user_id: str, provider: str) -> bool:
        key = self._cache_key(user_id, provider)
        with self._enabled_accounts_cache_lock:
            return bool(self._enabled_accounts_cache.get(key, False))

    def _decrypt_account_proxy_strict(
        self,
        *,
        user_id: str,
        provider: str,
        account: CliAccountRecord,
    ) -> str | None:
        if account.account_kind != "local_isolated" and not account.has_proxy:
            return None
        try:
            proxy_url = self._store.decrypt_proxy_url(user_id, provider, account.id)
        except ProxyDecryptionError as exc:
            self._mark_proxy_error(user_id=user_id, provider=provider, account_id=account.id)
            raise ProxyDecryptionError(_PROXY_DECRYPT_ERROR_MESSAGE) from exc
        if account.has_proxy and not (proxy_url and proxy_url.strip()):
            self._mark_proxy_error(user_id=user_id, provider=provider, account_id=account.id)
            raise ProxyDecryptionError(_PROXY_DECRYPT_ERROR_MESSAGE)
        return proxy_url

    def _mark_proxy_error(
        self,
        *,
        user_id: str,
        provider: str,
        account_id: str,
    ) -> CliAccountRecord | None:
        now_iso = datetime.now(UTC).isoformat()
        return self._store.update_runtime_state(
            user_id=user_id,
            provider=provider,
            account_id=account_id,
            status="error",
            last_health={
                "ok": False,
                "error": _PROXY_DECRYPT_ERROR_MESSAGE,
                "checked_at": now_iso,
            },
            last_error=_PROXY_DECRYPT_ERROR_MESSAGE,
        )

    @property
    def store(self) -> Any:
        return self._store

    def has_local_login(self) -> bool:
        return bool(self._local_login_check_fn())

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
        self._record_enabled_accounts_state(user_id, norm_provider, accounts)
        prefs = self._store.get_routing_prefs(user_id, norm_provider)
        binding = self._store.get_conversation_binding(user_id, norm_provider, conversation_id)
        recent_bindings = self._store.list_recent_bindings(user_id, norm_provider, limit=6)
        decision = resolve_account_decision(accounts, prefs, binding, model=model)
        return {
            "provider": norm_provider,
            "accounts": [acc.to_public_dict() for acc in accounts],
            "routing": prefs.to_dict(),
            "conversation_binding": binding.to_dict() if binding is not None else None,
            "recent_bindings": recent_bindings,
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
        self._refresh_enabled_accounts_cache(user_id, record.provider)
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
        updated = self._store.update_account(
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
        self._refresh_enabled_accounts_cache(user_id, updated.provider)
        return updated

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
        self._refresh_enabled_accounts_cache(user_id, provider)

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
        try:
            proxy_url = self._decrypt_account_proxy_strict(
                user_id=user_id,
                provider=norm_provider,
                account=account,
            )
        except ProxyDecryptionError as exc:
            updated = self._store.get_account(user_id, norm_provider, account_id) or account
            result = AccountProbeResult(
                ok=False,
                authenticated=False,
                email=updated.email,
                status="error",
                quota=updated.last_quota,
                health=updated.last_health or {"ok": False, "error": str(exc)},
                error=str(exc),
            )
            return redact_proxy_urls_in_data(
                {
                    "result": result.to_dict(),
                    "account": updated.to_public_dict(),
                }
            )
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
        return redact_proxy_urls_in_data(
            {
                "result": result.to_dict(),
                "account": (updated or account).to_public_dict(),
            }
        )

    def refresh_all_quotas(
        self,
        *,
        user_id: str,
        provider: str,
        conversation_id: str | None = None,
    ) -> dict[str, Any]:
        norm_provider = normalize_cli_account_provider(provider)
        all_accounts = self._store.list_accounts(user_id, norm_provider)
        self._record_enabled_accounts_state(user_id, norm_provider, all_accounts)
        accounts = [acc for acc in all_accounts if acc.enabled]
        if accounts:
            def _probe_one(acc: CliAccountRecord) -> None:
                try:
                    proxy_url = self._decrypt_account_proxy_strict(
                        user_id=user_id,
                        provider=norm_provider,
                        account=acc,
                    )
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
                except ProxyDecryptionError:
                    # Already marked as status="error" without leaking secrets; never probe without proxy.
                    return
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
        try:
            proxy_url = self._decrypt_account_proxy_strict(
                user_id=user_id,
                provider=norm_provider,
                account=account,
            )
        except ProxyDecryptionError as exc:
            raise RuntimeError(str(exc)) from exc
        return redact_proxy_urls_in_data(
            self._login_manager.start_login(account, proxy_url=proxy_url)
        )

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
        try:
            proxy_url = self._decrypt_account_proxy_strict(
                user_id=user_id,
                provider=norm_provider,
                account=account,
            )
        except ProxyDecryptionError as exc:
            raise RuntimeError(str(exc)) from exc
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

    def refresh_multi_account_quotas_once(self) -> int:
        """Refresh quotas silently for every `(user_id, provider)` with >= 2 enabled accounts.

        Uses a non-blocking lock so overlapping ticks are safely skipped without piling up probes.
        Returns the number of scopes refreshed during this pass.
        """
        if not self._quota_refresh_guard.acquire(blocking=False):
            return 0
        refreshed = 0
        try:
            try:
                scopes = self._store.list_multi_account_scopes(min_enabled_accounts=2)
            except Exception as exc:  # noqa: BLE001 - silent background resilience
                _LOGGER.debug("Skipping CLI quota refresh pass (store lookup failed): %s", exc)
                return 0

            for uid, prov in scopes:
                if self._quota_refresh_stop.is_set():
                    break
                try:
                    self.refresh_all_quotas(user_id=uid, provider=prov)
                    refreshed += 1
                except Exception as exc:  # noqa: BLE001 - per-scope silent resilience
                    _LOGGER.debug(
                        "Background CLI quota refresh failed for provider=%s user=%s: %s",
                        prov,
                        uid,
                        exc,
                    )
            return refreshed
        finally:
            self._quota_refresh_guard.release()

    def start_background_quota_refresh(
        self,
        *,
        interval_seconds: float = DEFAULT_QUOTA_REFRESH_INTERVAL_SECONDS,
        initial_delay_seconds: float = 15.0,
    ) -> None:
        """Start a lightweight daemon loop refreshing quotas when >= 2 CLI accounts are enabled."""
        interval = max(30.0, float(interval_seconds))
        initial_delay = max(0.0, float(initial_delay_seconds))
        with self._quota_refresh_lifecycle_lock:
            if self._quota_refresh_thread is not None and self._quota_refresh_thread.is_alive():
                return
            self._quota_refresh_stop.clear()

            def _loop() -> None:
                if initial_delay > 0 and self._quota_refresh_stop.wait(initial_delay):
                    return
                while not self._quota_refresh_stop.is_set():
                    self.refresh_multi_account_quotas_once()
                    if self._quota_refresh_stop.wait(interval):
                        break

            thread = threading.Thread(
                target=_loop,
                name="orin-cli-quota-refresher",
                daemon=True,
            )
            self._quota_refresh_thread = thread
            thread.start()

    def stop_background_quota_refresh(self) -> None:
        with self._quota_refresh_lifecycle_lock:
            self._quota_refresh_stop.set()
            thread = self._quota_refresh_thread
            self._quota_refresh_thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def resolve_turn_execution(
        self,
        *,
        user_id: str,
        provider: str,
        conversation_id: str | None = None,
        model: str | None = None,
        excluded_account_ids: Collection[str] | None = None,
    ) -> ResolvedTurnAccount | None:
        """Select the runtime account + reachable route for a CLI turn, with cascade failover.

        Returns ``None`` when the user has not configured any CLI accounts so callers keep
        their exact single-account host default behavior with zero overhead.
        Raises ``CliAccountUnavailableError`` when accounts are configured for this provider
        but none can safely execute the turn (never silently falling back to the host login
        unless ``fallback_to_local=True`` and a local host login is available for remote failover).
        """
        if not self._store.has_tables():
            self._record_enabled_accounts_state(user_id, provider, ())
            return None
        try:
            norm_provider = normalize_cli_account_provider(provider)
        except ValueError:
            return None
        accounts = self._store.list_accounts(user_id, norm_provider)
        self._record_enabled_accounts_state(user_id, norm_provider, accounts)
        if not accounts:
            return None

        display = _provider_display_name(norm_provider)
        prefs: RoutingPreferences = self._store.get_routing_prefs(user_id, norm_provider)
        binding: ConversationAccountBinding | None = self._store.get_conversation_binding(
            user_id, norm_provider, conversation_id
        )
        enabled_accounts = [acc for acc in accounts if acc.enabled]
        if not enabled_accounts:
            if (
                binding is not None
                and binding.mode == "fixed"
                and binding.fixed_account_id
            ):
                by_id = {acc.id: acc for acc in accounts}
                pinned = by_id.get(binding.fixed_account_id)
                pinned_label = pinned.label if pinned is not None else binding.fixed_account_id
                raise CliAccountUnavailableError(
                    f"Nenhuma conta do {display} disponível: a conta fixada para esta conversa ({pinned_label}) está desabilitada ou indisponível."
                )
            return None

        decision = resolve_account_decision(accounts, prefs, binding, model=model)
        if not decision.ordered_candidates:
            raise CliAccountUnavailableError(
                f"Nenhuma conta do {display} disponível: nenhuma conta elegível encontrada."
            )

        primary_choice = decision.ordered_candidates[0]
        failure_reasons: list[str] = []
        attempted_remote = False
        attempted_local_default = False

        excluded_set = {str(item) for item in (excluded_account_ids or ()) if item}
        for idx, candidate in enumerate(decision.ordered_candidates):
            fallback_from = primary_choice.id if idx > 0 else None
            if candidate.id in excluded_set:
                if candidate.is_remote:
                    attempted_remote = True
                elif candidate.account_kind == "local_default":
                    attempted_local_default = True
                failure_reasons.append(
                    f"{candidate.label}: modo nativo temporariamente pausado (circuit breaker)"
                )
                continue
            if candidate.is_local:
                if candidate.account_kind == "local_default":
                    attempted_local_default = True
                proxy_url: str | None = None
                if candidate.account_kind == "local_isolated":
                    raw_profile_dir = str(candidate.config.get("profile_dir") or "").strip()
                    try:
                        validate_isolated_profile_dir(
                            raw_profile_dir,
                            provider=norm_provider,
                            account_id=candidate.id,
                            allow_legacy=True,
                        )
                    except ValueError as exc:
                        self._store.update_runtime_state(
                            user_id=user_id,
                            provider=norm_provider,
                            account_id=candidate.id,
                            status="error",
                            last_error=f"Diretório de perfil inválido: {exc}",
                        )
                        failure_reasons.append(f"{candidate.label}: diretório de perfil inválido")
                        continue
                    try:
                        proxy_url = self._decrypt_account_proxy_strict(
                            user_id=user_id,
                            provider=norm_provider,
                            account=candidate,
                        )
                    except ProxyDecryptionError as exc:
                        failure_reasons.append(f"{candidate.label}: {exc}")
                        continue
                if candidate.status == "error" and not candidate.has_proxy:
                    failure_reasons.append(
                        f"{candidate.label}: {candidate.last_error or 'conta em estado de erro'}"
                    )
                    continue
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

            if candidate.status == "error":
                failure_reasons.append(
                    f"{candidate.label}: {candidate.last_error or 'conta em estado de erro'}"
                )
                continue

            # SSH remote candidate: probe configured routes in order (primary -> fallback_routes)
            attempted_remote = True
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

            err_msg = probe.error or "rota SSH inacessível"
            self._store.update_runtime_state(
                user_id=user_id,
                provider=norm_provider,
                account_id=candidate.id,
                status="unreachable",
                last_health={**probe.to_dict(), "checked_at": now_iso},
                last_error=err_msg,
            )
            failure_reasons.append(f"{candidate.label}: {err_msg}")

        # Only allow host-local fallback when remote accounts failed, fallback_to_local is enabled,
        # no configured local_default already failed, and a local host login is actually present.
        if (
            prefs.fallback_to_local
            and attempted_remote
            and not attempted_local_default
            and self._local_login_check_fn()
        ):
            return None

        reason_summary = "; ".join(failure_reasons) or "nenhuma conta acessível"
        raise CliAccountUnavailableError(
            f"Nenhuma conta do {display} disponível: {reason_summary}"
        )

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
        self.stop_background_quota_refresh()
        self._login_manager.shutdown()


__all__ = [
    "CliAccountService",
    "DEFAULT_QUOTA_REFRESH_INTERVAL_SECONDS",
    "ResolvedTurnAccount",
]
