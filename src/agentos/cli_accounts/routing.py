"""Pure deterministic multi-account routing, sticky binding and quota-threshold logic."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Sequence

from .models import (
    AccountSelectionDecision,
    CliAccountRecord,
    ConversationAccountBinding,
    RoutingPreferences,
)


def _as_aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def quota_group_for_model(model: str | None) -> str:
    """Map an Antigravity model slug to its quota bucket group (`gemini` or `claude_gpt`)."""
    lower = str(model or "").strip().lower()
    if "claude" in lower or "gpt" in lower:
        return "claude_gpt"
    return "gemini"


def extract_group_quota(
    last_quota: dict[str, Any] | None,
    group: str = "gemini",
) -> dict[str, Any] | None:
    """Extract normalized `weekly_used_pct` / `five_hour_used_pct` for a quota group."""
    if not isinstance(last_quota, dict):
        return None
    groups = last_quota.get("groups")
    if isinstance(groups, dict):
        bucket = groups.get(group)
        if isinstance(bucket, dict):
            return bucket
        # Fallback to first available group if requested bucket is not yet populated.
        for candidate in groups.values():
            if isinstance(candidate, dict):
                return candidate
    if "weekly_used_pct" in last_quota or "five_hour_used_pct" in last_quota:
        return last_quota
    return None


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def is_account_in_cooldown(account: CliAccountRecord, *, now: datetime) -> bool:
    if account.cooldown_until is None:
        return False
    return _as_aware(account.cooldown_until) > _as_aware(now)


def is_account_eligible(account: CliAccountRecord, *, now: datetime) -> bool:
    if not account.enabled:
        return False
    if account.status in {"auth_required", "exhausted", "error"}:
        return False
    if account.status == "cooldown" and is_account_in_cooldown(account, now=now):
        return False
    return True


def is_account_over_threshold(
    account: CliAccountRecord,
    *,
    group: str,
    weekly_switch_pct: int,
    five_hour_switch_pct: int,
) -> bool:
    bucket = extract_group_quota(account.last_quota, group)
    if bucket is None:
        return False
    weekly = _num(bucket.get("weekly_used_pct"))
    five_hour = _num(bucket.get("five_hour_used_pct"))
    if weekly is not None and weekly >= float(weekly_switch_pct):
        return True
    if five_hour is not None and five_hour >= float(five_hour_switch_pct):
        return True
    return False


def _quota_sort_key(account: CliAccountRecord, group: str) -> tuple[float, float, int]:
    bucket = extract_group_quota(account.last_quota, group) or {}
    weekly = _num(bucket.get("weekly_used_pct"))
    five_hour = _num(bucket.get("five_hour_used_pct"))
    return (
        weekly if weekly is not None else 0.0,
        five_hour if five_hour is not None else 0.0,
        account.position,
    )


def _order_failover_candidates(
    chosen: CliAccountRecord,
    accounts: Sequence[CliAccountRecord],
    *,
    fallback_to_local: bool,
    group: str,
    now: datetime,
) -> tuple[CliAccountRecord, ...]:
    ordered: list[CliAccountRecord] = [chosen]
    seen = {chosen.id}

    others = [
        acc
        for acc in accounts
        if acc.id not in seen and acc.enabled and acc.status not in {"auth_required", "error"}
    ]
    # Prefer eligible accounts ordered by lowest quota usage, then position.
    eligible_others = sorted(
        [acc for acc in others if is_account_eligible(acc, now=now)],
        key=lambda a: (0 if (fallback_to_local and chosen.is_remote and a.is_local) else 1, _quota_sort_key(a, group)),
    )
    for acc in eligible_others:
        if not fallback_to_local and chosen.is_remote and acc.is_local:
            continue
        ordered.append(acc)
        seen.add(acc.id)

    # Last-resort fallback: if fallback_to_local is enabled and we still don't have a local account,
    # include any enabled local account even if temporarily marked over-threshold.
    if fallback_to_local and chosen.is_remote:
        for acc in sorted(accounts, key=lambda a: a.position):
            if (
                acc.id not in seen
                and acc.enabled
                and acc.is_local
                and acc.status not in {"auth_required", "error"}
            ):
                ordered.append(acc)
                seen.add(acc.id)

    return tuple(ordered)


def resolve_account_decision(
    accounts: Sequence[CliAccountRecord],
    prefs: RoutingPreferences,
    binding: ConversationAccountBinding | None = None,
    *,
    model: str | None = None,
    now: datetime | None = None,
) -> AccountSelectionDecision:
    """Resolve which CLI account should execute a turn and its failover candidate chain.

    Preserves conversation cache by keeping an active sticky binding whenever the sticky
    account remains healthy and below configured quota thresholds, unless an explicit
    global or per-conversation fixed override is set.
    """
    current_time = now or datetime.now(UTC)
    group = quota_group_for_model(model)
    ordered_accounts = sorted(accounts, key=lambda a: (a.position, a.created_at))
    enabled_accounts = [acc for acc in ordered_accounts if acc.enabled]
    by_id = {acc.id: acc for acc in ordered_accounts}

    if not enabled_accounts:
        return AccountSelectionDecision(
            account=None,
            ordered_candidates=(),
            effective_mode="default",
            scope="global",
            quota_group=group,
            reason="no enabled CLI accounts configured; using host default",
        )

    # 1. Per-conversation explicit fixed override
    if binding is not None and binding.mode == "fixed" and binding.fixed_account_id:
        target = by_id.get(binding.fixed_account_id)
        if target is not None and target.enabled:
            candidates = _order_failover_candidates(
                target,
                enabled_accounts,
                fallback_to_local=prefs.fallback_to_local,
                group=group,
                now=current_time,
            )
            return AccountSelectionDecision(
                account=target,
                ordered_candidates=candidates,
                effective_mode="fixed_conversation",
                scope="conversation",
                quota_group=group,
                reason=f"fixed for this conversation ({target.label})",
            )

    # 2. Global explicit fixed override (unless this conversation explicitly opted into auto)
    conversation_forced_auto = binding is not None and binding.mode == "auto"
    if not conversation_forced_auto and prefs.mode == "fixed" and prefs.fixed_account_id:
        target = by_id.get(prefs.fixed_account_id)
        if target is not None and target.enabled:
            candidates = _order_failover_candidates(
                target,
                enabled_accounts,
                fallback_to_local=prefs.fallback_to_local,
                group=group,
                now=current_time,
            )
            return AccountSelectionDecision(
                account=target,
                ordered_candidates=candidates,
                effective_mode="fixed_global",
                scope="global",
                quota_group=group,
                reason=f"fixed globally ({target.label})",
            )

    # 3. Automatic mode (sticky conversation first to preserve ~98% prompt cache)
    scope = "conversation" if conversation_forced_auto else "global"
    eligible = [acc for acc in enabled_accounts if is_account_eligible(acc, now=current_time)]
    pool = eligible or enabled_accounts

    if prefs.sticky_by_conversation and binding is not None and binding.sticky_account_id:
        sticky = by_id.get(binding.sticky_account_id)
        if (
            sticky is not None
            and sticky in pool
            and not is_account_over_threshold(
                sticky,
                group=group,
                weekly_switch_pct=prefs.weekly_switch_pct,
                five_hour_switch_pct=prefs.five_hour_switch_pct,
            )
        ):
            candidates = _order_failover_candidates(
                sticky,
                enabled_accounts,
                fallback_to_local=prefs.fallback_to_local,
                group=group,
                now=current_time,
            )
            return AccountSelectionDecision(
                account=sticky,
                ordered_candidates=candidates,
                effective_mode="auto",
                scope=scope,
                quota_group=group,
                reason=f"auto sticky conversation cache ({sticky.label})",
                switched_by_quota=False,
            )

    # 4. Prefer configured primary account if eligible and under threshold
    primary: CliAccountRecord | None = None
    if prefs.primary_account_id:
        cand = by_id.get(prefs.primary_account_id)
        if cand is not None and cand in pool:
            primary = cand
    if primary is None:
        primary = pool[0]

    primary_over = is_account_over_threshold(
        primary,
        group=group,
        weekly_switch_pct=prefs.weekly_switch_pct,
        five_hour_switch_pct=prefs.five_hour_switch_pct,
    )
    if not primary_over:
        candidates = _order_failover_candidates(
            primary,
            enabled_accounts,
            fallback_to_local=prefs.fallback_to_local,
            group=group,
            now=current_time,
        )
        return AccountSelectionDecision(
            account=primary,
            ordered_candidates=candidates,
            effective_mode="auto",
            scope=scope,
            quota_group=group,
            reason=f"auto primary within quota threshold ({primary.label})",
            switched_by_quota=False,
        )

    # 5. Primary is over threshold: pick the first eligible account under threshold
    under_threshold = [
        acc
        for acc in pool
        if acc.id != primary.id
        and not is_account_over_threshold(
            acc,
            group=group,
            weekly_switch_pct=prefs.weekly_switch_pct,
            five_hour_switch_pct=prefs.five_hour_switch_pct,
        )
    ]
    if under_threshold:
        chosen = under_threshold[0]
        candidates = _order_failover_candidates(
            chosen,
            enabled_accounts,
            fallback_to_local=prefs.fallback_to_local,
            group=group,
            now=current_time,
        )
        return AccountSelectionDecision(
            account=chosen,
            ordered_candidates=candidates,
            effective_mode="auto",
            scope=scope,
            quota_group=group,
            reason=f"auto switched from {primary.label} due to quota threshold",
            switched_by_quota=True,
        )

    # 6. All accounts over threshold: pick the one with lowest usage
    chosen = min(pool, key=lambda acc: _quota_sort_key(acc, group))
    candidates = _order_failover_candidates(
        chosen,
        enabled_accounts,
        fallback_to_local=prefs.fallback_to_local,
        group=group,
        now=current_time,
    )
    return AccountSelectionDecision(
        account=chosen,
        ordered_candidates=candidates,
        effective_mode="auto",
        scope=scope,
        quota_group=group,
        reason=f"auto lowest usage fallback ({chosen.label})",
        switched_by_quota=chosen.id != primary.id,
    )
