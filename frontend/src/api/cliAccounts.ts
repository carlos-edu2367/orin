import type { ApiClient } from './client'
import { invalidResponseError } from './errors'

export type CliAccountKind = 'local_default' | 'local_isolated' | 'ssh_remote'
export type CliAccountStatus =
  | 'active'
  | 'cooldown'
  | 'exhausted'
  | 'auth_required'
  | 'unreachable'
  | 'error'
export type CliRoutingMode = 'auto' | 'fixed'
export type CliConversationMode = 'inherit' | 'auto' | 'fixed'

export type SshFallbackRoute = {
  name?: string
  label?: string
  ssh_host: string
  ssh_port?: number | null
  ssh_user?: string | null
  connect_timeout_s?: number | null
}

export type CliAccountQuotaGroup = {
  name: string
  weekly_used_pct: number | null
  weekly_remaining_pct: number | null
  weekly_reset_at: string | null
  five_hour_used_pct: number | null
  five_hour_remaining_pct: number | null
  five_hour_reset_at: string | null
}

export type CliAccountQuota = {
  observed_at: string | null
  groups: Record<string, CliAccountQuotaGroup>
}

export type CliAccountHealth = {
  ok: boolean | null
  route: string | null
  route_label: string | null
  ssh_host: string | null
  latency_ms: number | null
  error: string | null
  checked_at: string | null
}

export type CliAccount = {
  id: string
  provider: string
  label: string
  email: string | null
  account_kind: CliAccountKind
  position: number
  enabled: boolean
  status: CliAccountStatus
  cooldown_until: string | null
  config: Record<string, unknown>
  has_proxy: boolean
  proxy_url_masked: string | null
  last_quota: CliAccountQuota | null
  last_health: CliAccountHealth | null
  last_error: string | null
  created_at: string
  updated_at: string
}

export type CliRoutingPreferences = {
  mode: CliRoutingMode
  primary_account_id: string | null
  fixed_account_id: string | null
  weekly_switch_pct: number
  five_hour_switch_pct: number
  sticky_by_conversation: boolean
  fallback_to_local: boolean
  stage_media_to_remote: boolean
  updated_at: string | null
}

export type CliConversationBinding = {
  conversation_id: string
  mode: CliConversationMode
  fixed_account_id: string | null
  sticky_account_id: string | null
  last_used_account_id: string | null
  last_route: string | null
  updated_at: string | null
}

export type CliAccountDecision = {
  account_id: string | null
  account_label: string | null
  account_kind: CliAccountKind | null
  effective_mode: string
  scope: 'global' | 'conversation'
  quota_group: string
  reason: string
  switched_by_quota: boolean
  candidate_ids: string[]
}

export type CliRecentBinding = {
  conversation_id: string
  title: string | null
  account_id: string | null
  account_label: string | null
  account_kind: CliAccountKind | null
  mode: CliConversationMode
  route: string | null
  updated_at: string | null
}

export type CliAccountsOverview = {
  provider: string
  accounts: CliAccount[]
  routing: CliRoutingPreferences
  conversation_binding: CliConversationBinding | null
  recent_bindings?: CliRecentBinding[]
  decision: CliAccountDecision
}

export type CreateCliAccountInput = {
  label: string
  account_kind: CliAccountKind
  enabled?: boolean
  email?: string | null
  proxy_url?: string | null
  config?: Record<string, unknown>
}

export type UpdateCliAccountInput = {
  label?: string
  enabled?: boolean
  position?: number
  proxy_url?: string | null
  clear_proxy?: boolean
  config?: Record<string, unknown>
}

export type UpdateCliRoutingInput = {
  scope?: 'global' | 'conversation'
  conversation_id?: string | null
  mode?: CliConversationMode | CliRoutingMode
  account_id?: string | null
  primary_account_id?: string | null
  clear_primary?: boolean
  weekly_switch_pct?: number
  five_hour_switch_pct?: number
  sticky_by_conversation?: boolean
  fallback_to_local?: boolean
  stage_media_to_remote?: boolean
}

export type CliAccountLoginStart = {
  session_id: string
  auth_url: string
  expires_at: string
  expires_in_seconds: number
}

export type CliAccountTestResponse = {
  result: {
    ok: boolean
    authenticated: boolean
    email: string | null
    status: CliAccountStatus
    error: string | null
  }
  account: CliAccount
}

function asRecord(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw invalidResponseError()
  }
  return value as Record<string, unknown>
}

function asNullableString(value: unknown): string | null {
  return typeof value === 'string' && value.length > 0 ? value : null
}

function asNullableNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function parseQuota(value: unknown): CliAccountQuota | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const raw = value as Record<string, unknown>
  const groupsRaw = raw.groups
  const groups: Record<string, CliAccountQuotaGroup> = {}
  if (groupsRaw && typeof groupsRaw === 'object' && !Array.isArray(groupsRaw)) {
    for (const [key, item] of Object.entries(groupsRaw as Record<string, unknown>)) {
      if (!item || typeof item !== 'object' || Array.isArray(item)) continue
      const g = item as Record<string, unknown>
      groups[key] = {
        name: typeof g.name === 'string' ? g.name : key,
        weekly_used_pct: asNullableNumber(g.weekly_used_pct),
        weekly_remaining_pct: asNullableNumber(g.weekly_remaining_pct),
        weekly_reset_at: asNullableString(g.weekly_reset_at),
        five_hour_used_pct: asNullableNumber(g.five_hour_used_pct),
        five_hour_remaining_pct: asNullableNumber(g.five_hour_remaining_pct),
        five_hour_reset_at: asNullableString(g.five_hour_reset_at),
      }
    }
  }
  return {
    observed_at: asNullableString(raw.observed_at),
    groups,
  }
}

function parseHealth(value: unknown): CliAccountHealth | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const raw = value as Record<string, unknown>
  return {
    ok: typeof raw.ok === 'boolean' ? raw.ok : null,
    route: asNullableString(raw.route),
    route_label: asNullableString(raw.route_label),
    ssh_host: asNullableString(raw.ssh_host),
    latency_ms: asNullableNumber(raw.latency_ms),
    error: asNullableString(raw.error),
    checked_at: asNullableString(raw.checked_at),
  }
}

function parseAccount(value: unknown): CliAccount {
  const data = asRecord(value)
  if (typeof data.id !== 'string' || typeof data.label !== 'string') {
    throw invalidResponseError()
  }
  const kind = String(data.account_kind)
  if (kind !== 'local_default' && kind !== 'local_isolated' && kind !== 'ssh_remote') {
    throw invalidResponseError()
  }
  return {
    id: data.id,
    provider: typeof data.provider === 'string' ? data.provider : 'google-antigravity',
    label: data.label,
    email: asNullableString(data.email),
    account_kind: kind,
    position: typeof data.position === 'number' ? data.position : 0,
    enabled: Boolean(data.enabled),
    status: (typeof data.status === 'string' ? data.status : 'active') as CliAccountStatus,
    cooldown_until: asNullableString(data.cooldown_until),
    config: data.config && typeof data.config === 'object' && !Array.isArray(data.config)
      ? (data.config as Record<string, unknown>)
      : {},
    has_proxy: Boolean(data.has_proxy),
    proxy_url_masked: asNullableString(data.proxy_url_masked),
    last_quota: parseQuota(data.last_quota),
    last_health: parseHealth(data.last_health),
    last_error: asNullableString(data.last_error),
    created_at: typeof data.created_at === 'string' ? data.created_at : '',
    updated_at: typeof data.updated_at === 'string' ? data.updated_at : '',
  }
}

function parseRecentBinding(value: unknown): CliRecentBinding | null {
  const row = asRecord(value)
  const conversationId = typeof row.conversation_id === 'string' ? row.conversation_id.trim() : ''
  if (!conversationId) return null
  return {
    conversation_id: conversationId,
    title: asNullableString(row.title),
    account_id: asNullableString(row.account_id),
    account_label: asNullableString(row.account_label),
    account_kind: asNullableString(row.account_kind) as CliAccountKind | null,
    mode: (typeof row.mode === 'string' ? row.mode : 'inherit') as CliConversationMode,
    route: asNullableString(row.route),
    updated_at: asNullableString(row.updated_at),
  }
}

function parseOverview(value: unknown): CliAccountsOverview {
  const data = asRecord(value)
  const rawAccounts = Array.isArray(data.accounts) ? data.accounts : []
  const rawRecent = Array.isArray(data.recent_bindings) ? data.recent_bindings : []
  const routingRaw = asRecord(data.routing)
  const decisionRaw = asRecord(data.decision)
  const bindingRaw =
    data.conversation_binding && typeof data.conversation_binding === 'object' && !Array.isArray(data.conversation_binding)
      ? (data.conversation_binding as Record<string, unknown>)
      : null

  return {
    provider: typeof data.provider === 'string' ? data.provider : 'google-antigravity',
    accounts: rawAccounts.map(parseAccount),
    routing: {
      mode: routingRaw.mode === 'fixed' ? 'fixed' : 'auto',
      primary_account_id: asNullableString(routingRaw.primary_account_id),
      fixed_account_id: asNullableString(routingRaw.fixed_account_id),
      weekly_switch_pct: typeof routingRaw.weekly_switch_pct === 'number' ? routingRaw.weekly_switch_pct : 85,
      five_hour_switch_pct: typeof routingRaw.five_hour_switch_pct === 'number' ? routingRaw.five_hour_switch_pct : 80,
      sticky_by_conversation: routingRaw.sticky_by_conversation !== false,
      fallback_to_local: routingRaw.fallback_to_local !== false,
      stage_media_to_remote: routingRaw.stage_media_to_remote !== false,
      updated_at: asNullableString(routingRaw.updated_at),
    },
    conversation_binding: bindingRaw
      ? {
          conversation_id: typeof bindingRaw.conversation_id === 'string' ? bindingRaw.conversation_id : '',
          mode: (typeof bindingRaw.mode === 'string' ? bindingRaw.mode : 'inherit') as CliConversationMode,
          fixed_account_id: asNullableString(bindingRaw.fixed_account_id),
          sticky_account_id: asNullableString(bindingRaw.sticky_account_id),
          last_used_account_id: asNullableString(bindingRaw.last_used_account_id),
          last_route: asNullableString(bindingRaw.last_route),
          updated_at: asNullableString(bindingRaw.updated_at),
        }
      : null,
    recent_bindings: rawRecent
      .map(parseRecentBinding)
      .filter((item): item is CliRecentBinding => item !== null),
    decision: {
      account_id: asNullableString(decisionRaw.account_id),
      account_label: asNullableString(decisionRaw.account_label),
      account_kind: asNullableString(decisionRaw.account_kind) as CliAccountKind | null,
      effective_mode: typeof decisionRaw.effective_mode === 'string' ? decisionRaw.effective_mode : 'default',
      scope: decisionRaw.scope === 'conversation' ? 'conversation' : 'global',
      quota_group: typeof decisionRaw.quota_group === 'string' ? decisionRaw.quota_group : 'gemini',
      reason: typeof decisionRaw.reason === 'string' ? decisionRaw.reason : '',
      switched_by_quota: Boolean(decisionRaw.switched_by_quota),
      candidate_ids: Array.isArray(decisionRaw.candidate_ids)
        ? decisionRaw.candidate_ids.filter((item): item is string => typeof item === 'string')
        : [],
    },
  }
}

function accountsBasePath(provider: string): string {
  return `/v1/providers/${encodeURIComponent(provider)}/accounts`
}

export function getCliAccountsOverview(
  client: ApiClient,
  provider: string,
  options?: { conversationId?: string | null; model?: string | null; signal?: AbortSignal },
): Promise<CliAccountsOverview> {
  const query: Record<string, string> = {}
  if (options?.conversationId) query.conversation_id = options.conversationId
  if (options?.model) query.model = options.model
  return client.request({
    path: accountsBasePath(provider),
    ...(Object.keys(query).length > 0 ? { query } : {}),
    signal: options?.signal,
    parse: parseOverview,
  })
}

export function createCliAccount(
  client: ApiClient,
  provider: string,
  input: CreateCliAccountInput,
  intent = client.createMutationIntent(),
): Promise<CliAccount> {
  return client.request({
    path: accountsBasePath(provider),
    method: 'POST',
    body: input,
    intent,
    parse: (value) => parseAccount(asRecord(value).account),
  })
}

export function updateCliAccount(
  client: ApiClient,
  provider: string,
  accountId: string,
  input: UpdateCliAccountInput,
  intent = client.createMutationIntent(),
): Promise<CliAccount> {
  return client.request({
    path: `${accountsBasePath(provider)}/${encodeURIComponent(accountId)}`,
    method: 'PATCH',
    body: input,
    intent,
    parse: (value) => parseAccount(asRecord(value).account),
  })
}

export function deleteCliAccount(
  client: ApiClient,
  provider: string,
  accountId: string,
  options?: { purgeProfileDir?: boolean },
  intent = client.createMutationIntent(),
): Promise<void> {
  return client.request({
    path: `${accountsBasePath(provider)}/${encodeURIComponent(accountId)}`,
    ...(options?.purgeProfileDir ? { query: { purge_profile_dir: true } } : {}),
    method: 'DELETE',
    intent,
    parse: () => undefined,
  })
}

export function testCliAccount(
  client: ApiClient,
  provider: string,
  accountId: string,
  intent = client.createMutationIntent(),
): Promise<CliAccountTestResponse> {
  return client.request({
    path: `${accountsBasePath(provider)}/${encodeURIComponent(accountId)}/test`,
    method: 'POST',
    intent,
    parse: (value) => {
      const data = asRecord(value)
      const res = asRecord(data.result)
      return {
        result: {
          ok: Boolean(res.ok),
          authenticated: Boolean(res.authenticated),
          email: asNullableString(res.email),
          status: (typeof res.status === 'string' ? res.status : 'active') as CliAccountStatus,
          error: asNullableString(res.error),
        },
        account: parseAccount(data.account),
      }
    },
  })
}

export function startCliAccountLogin(
  client: ApiClient,
  provider: string,
  accountId: string,
  intent = client.createMutationIntent(),
): Promise<CliAccountLoginStart> {
  return client.request({
    path: `${accountsBasePath(provider)}/${encodeURIComponent(accountId)}/login/start`,
    method: 'POST',
    intent,
    parse: (value) => {
      const data = asRecord(value)
      if (typeof data.session_id !== 'string' || typeof data.auth_url !== 'string') {
        throw invalidResponseError()
      }
      return {
        session_id: data.session_id,
        auth_url: data.auth_url,
        expires_at: typeof data.expires_at === 'string' ? data.expires_at : '',
        expires_in_seconds: typeof data.expires_in_seconds === 'number' ? data.expires_in_seconds : 300,
      }
    },
  })
}

export function completeCliAccountLogin(
  client: ApiClient,
  provider: string,
  accountId: string,
  input: { session_id: string; code_or_url: string },
  intent = client.createMutationIntent(),
): Promise<{ ok: boolean; email: string | null; account: CliAccount }> {
  return client.request({
    path: `${accountsBasePath(provider)}/${encodeURIComponent(accountId)}/login/complete`,
    method: 'POST',
    body: input,
    intent,
    parse: (value) => {
      const data = asRecord(value)
      return {
        ok: Boolean(data.ok),
        email: asNullableString(data.email),
        account: parseAccount(data.account),
      }
    },
  })
}

export function updateCliAccountRouting(
  client: ApiClient,
  provider: string,
  input: UpdateCliRoutingInput,
  intent = client.createMutationIntent(),
): Promise<CliAccountsOverview> {
  return client.request({
    path: `${accountsBasePath(provider)}/routing`,
    method: 'PUT',
    body: input,
    intent,
    parse: parseOverview,
  })
}

export function refreshCliAccountQuotas(
  client: ApiClient,
  provider: string,
  options?: { conversationId?: string | null },
  intent = client.createMutationIntent(),
): Promise<CliAccountsOverview> {
  return client.request({
    path: `${accountsBasePath(provider)}/refresh-quotas`,
    ...(options?.conversationId ? { query: { conversation_id: options.conversationId } } : {}),
    method: 'POST',
    intent,
    parse: parseOverview,
  })
}

export function getQuotaGroup(
  account: CliAccount,
  group: string,
): CliAccountQuotaGroup | null {
  const groups = account.last_quota?.groups
  if (!groups) return null
  return groups[group] ?? null
}

export function getPrimaryQuotaGroup(
  account: CliAccount,
  preferredGroup = 'gemini',
): CliAccountQuotaGroup | null {
  const groups = account.last_quota?.groups
  if (!groups) return null
  if (groups[preferredGroup]) return groups[preferredGroup]
  const first = Object.values(groups)[0]
  return first ?? null
}

export function accountKindLabel(kind: CliAccountKind): string {
  if (kind === 'local_default') return 'Local padrão'
  if (kind === 'local_isolated') return 'Local isolada'
  return 'SSH remota'
}

export function accountStatusLabel(status: CliAccountStatus): string {
  if (status === 'active') return 'Ativa'
  if (status === 'cooldown') return 'Em espera'
  if (status === 'exhausted') return 'Esgotada'
  if (status === 'auth_required') return 'Login pendente'
  if (status === 'error') return 'Erro'
  return 'Inacessível'
}
