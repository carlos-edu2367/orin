import type { CliAccount, CliAccountsOverview, CliAccountQuotaGroup } from '../../api/cliAccounts'
import {
  normalizeSubscriptionProvider,
  type ProviderQuota,
  type QuotaWindow,
  type QuotaWindowStatus,
} from '../../api/quota'

const DEFAULT_GROUP_LABELS: Record<string, string> = {
  gemini: 'Gemini',
  claude_gpt: 'Claude e GPT',
}

function clampPercent(value: number): number {
  return Math.max(0, Math.min(100, value))
}

function windowStatusForPercent(usedPercent: number): QuotaWindowStatus {
  if (usedPercent >= 100) return 'rejected'
  if (usedPercent >= 80) return 'allowed_warning'
  return 'allowed'
}

export function shortCliAccountLabel(label: string | null | undefined): string {
  const raw = (label ?? '').trim()
  if (!raw) return 'Conta'
  return raw.replace(/\s*\([^)]*\)\s*$/, '').trim() || raw
}

/**
 * Resolves the active enabled CLI account from a multi-account overview.
 * Returns `null` when fewer than 2 enabled accounts exist so single-account setups
 * keep the default `/v1/quota` telemetry untouched.
 */
export function resolveActiveCliAccount(
  overview: CliAccountsOverview | null | undefined,
): CliAccount | null {
  if (!overview || !Array.isArray(overview.accounts)) return null
  const enabled = overview.accounts.filter((account) => account.enabled)
  if (enabled.length < 2) return null
  const decidedId = overview.decision?.account_id ?? null
  if (decidedId) {
    const decided = enabled.find((account) => account.id === decidedId)
    if (decided) return decided
  }
  return enabled[0] ?? null
}

function buildWindowsFromGroup(groupKey: string, group: CliAccountQuotaGroup): QuotaWindow[] {
  const windows: QuotaWindow[] = []
  const scopeModel =
    (group.name && group.name.trim()) || DEFAULT_GROUP_LABELS[groupKey] || groupKey

  if (typeof group.five_hour_used_pct === 'number' && Number.isFinite(group.five_hour_used_pct)) {
    const used = clampPercent(group.five_hour_used_pct)
    windows.push({
      kind: 'five_hour',
      used_percent: used,
      resets_at: group.five_hour_reset_at ?? null,
      status: windowStatusForPercent(used),
      scope_model: scopeModel,
      scope_models: [],
    })
  }

  if (typeof group.weekly_used_pct === 'number' && Number.isFinite(group.weekly_used_pct)) {
    const used = clampPercent(group.weekly_used_pct)
    windows.push({
      kind: 'seven_day',
      used_percent: used,
      resets_at: group.weekly_reset_at ?? null,
      status: windowStatusForPercent(used),
      scope_model: scopeModel,
      scope_models: [],
    })
  }

  return windows
}

/**
 * Converts an active multi-account `CliAccount` quota snapshot into a `ProviderQuota`
 * compatible with `QuotaRing` and `SubscriptionQuotaCards`.
 */
export function providerQuotaFromCliAccount(
  account: CliAccount | null | undefined,
  base: ProviderQuota | null | undefined,
  provider = 'google-antigravity',
): ProviderQuota | null {
  if (!account) return null
  const normalizedProvider = normalizeSubscriptionProvider(provider) ?? 'google-antigravity'
  const orinUsage = base?.orin_usage ?? {
    five_hour: { tokens: 0, calls: 0 },
    seven_day: { tokens: 0, calls: 0 },
  }

  const windows: QuotaWindow[] = []
  if (account.last_quota && account.last_quota.groups) {
    for (const [groupKey, group] of Object.entries(account.last_quota.groups)) {
      if (!group) continue
      windows.push(...buildWindowsFromGroup(groupKey, group))
    }
  }

  if (windows.length > 0) {
    const observedAt = account.last_quota?.observed_at ?? base?.observed_at ?? null
    return {
      provider: normalizedProvider,
      windows,
      confidence: 'measured',
      observed_at: observedAt,
      age_seconds: observedAt ? null : (base?.age_seconds ?? null),
      source: 'agy_usage_command',
      orin_usage: orinUsage,
      account_label: account.label,
      account_kind: account.account_kind,
    }
  }

  // If the local default account has not been probed through the multi-account table yet,
  // reuse `/v1/quota` (which probes the local default binary) unless `base` already belongs
  // to a different CLI account.
  if (
    account.account_kind === 'local_default' &&
    base &&
    (!base.account_label || base.account_label === account.label)
  ) {
    return {
      ...base,
      provider: normalizedProvider,
      account_label: account.label,
      account_kind: account.account_kind,
    }
  }

  // Never misattribute another account's quota (such as local_default `/v1/quota`) to an
  // isolated or remote account that has not reported its own reading yet.
  return {
    provider: normalizedProvider,
    windows: [],
    confidence: 'unknown',
    observed_at: null,
    age_seconds: null,
    source: null,
    orin_usage: orinUsage,
    account_label: account.label,
    account_kind: account.account_kind,
  }
}

/**
 * Replaces the matching subscription entry with telemetry from the active CLI account
 * whenever 2+ enabled accounts exist.
 */
export function mergeSubscriptionsWithCliAccount(
  subscriptions: readonly ProviderQuota[],
  overview: CliAccountsOverview | null | undefined,
): ProviderQuota[] {
  const activeAccount = resolveActiveCliAccount(overview)
  if (!activeAccount) return [...subscriptions]

  const targetProvider =
    normalizeSubscriptionProvider(overview?.provider ?? activeAccount.provider) ??
    'google-antigravity'

  let replaced = false
  const merged = subscriptions.map((entry) => {
    if (normalizeSubscriptionProvider(entry.provider) !== targetProvider) {
      return entry
    }
    replaced = true
    return providerQuotaFromCliAccount(activeAccount, entry, targetProvider) ?? entry
  })

  if (!replaced) {
    const synthesized = providerQuotaFromCliAccount(activeAccount, null, targetProvider)
    if (synthesized) {
      merged.push(synthesized)
    }
  }

  return merged
}
