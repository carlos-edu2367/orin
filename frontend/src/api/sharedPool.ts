import type { ApiClient } from './client'
import { invalidResponseError } from './errors'

export const SHARED_POOL_PROVIDERS = [
  'openrouter',
  'openai',
  'anthropic',
  'nvidia',
  'brave_search',
] as const

export type SharedPoolProviderSlug = (typeof SHARED_POOL_PROVIDERS)[number] | string

export type SharedPoolStatus = {
  ready: boolean
  voiceReady: boolean
  searchReady: boolean
  remainingPercent: number
  providersCount: number
}

export type SharedPoolProvider = {
  provider: SharedPoolProviderSlug
  enabled: boolean
  hasKey: boolean
  baseUrl: string | null
  defaultFastModel: string | null
  defaultSmartModel: string | null
  defaultVisionModel: string | null
  defaultSttModel: string | null
  defaultTtsModel: string | null
  memberDailyTokenLimit: number
  memberDailyCostLimitUsd: number
  updatedByUserId: string
  updatedAt: string
}

export type SharedPoolUsageRow = {
  userId: string
  usageDate: string
  inputTokens: number
  outputTokens: number
  tokensUsed: number
  estimatedCostUsd: number
  requestCount: number
  updatedAt: string
}

export type AdminSharedPoolState = {
  providers: SharedPoolProvider[]
  usageSummary: SharedPoolUsageRow[]
  usageDate: string
}

export type UpsertSharedPoolProviderInput = {
  apiKey?: string
  clearApiKey?: boolean
  enabled?: boolean
  baseUrl?: string | null
  defaultFastModel?: string | null
  defaultSmartModel?: string | null
  defaultVisionModel?: string | null
  defaultSttModel?: string | null
  defaultTtsModel?: string | null
  memberDailyTokenLimit?: number
  memberDailyCostLimitUsd?: number
}

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw invalidResponseError()
  return value as Record<string, unknown>
}

function requiredString(value: unknown): string {
  if (typeof value !== 'string' || value.length === 0) throw invalidResponseError()
  return value
}

function optionalString(value: unknown): string | null {
  if (value === null || value === undefined) return null
  if (typeof value !== 'string') throw invalidResponseError()
  return value
}

function finiteNumber(value: unknown): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) throw invalidResponseError()
  return value
}

export function parseSharedPoolStatus(value: unknown): SharedPoolStatus {
  const data = record(value)
  return {
    ready: data.ready === true,
    voiceReady: data.voice_ready === true,
    searchReady: data.search_ready === true,
    remainingPercent: finiteNumber(data.remaining_percent),
    providersCount: finiteNumber(data.providers_count),
  }
}

export function parseSharedPoolProvider(value: unknown): SharedPoolProvider {
  const data = record(value)
  return {
    provider: requiredString(data.provider),
    enabled: data.enabled === true,
    hasKey: data.has_key === true,
    baseUrl: optionalString(data.base_url),
    defaultFastModel: optionalString(data.default_fast_model),
    defaultSmartModel: optionalString(data.default_smart_model),
    defaultVisionModel: optionalString(data.default_vision_model),
    defaultSttModel: optionalString(data.default_stt_model),
    defaultTtsModel: optionalString(data.default_tts_model),
    memberDailyTokenLimit: finiteNumber(data.member_daily_token_limit),
    memberDailyCostLimitUsd: finiteNumber(data.member_daily_cost_limit_usd),
    updatedByUserId: requiredString(data.updated_by_user_id),
    updatedAt: requiredString(data.updated_at),
  }
}

export function parseSharedPoolUsageRow(value: unknown): SharedPoolUsageRow {
  const data = record(value)
  const inputTokens = finiteNumber(data.input_tokens)
  const outputTokens = finiteNumber(data.output_tokens)
  return {
    userId: requiredString(data.user_id),
    usageDate: requiredString(data.usage_date),
    inputTokens,
    outputTokens,
    tokensUsed: typeof data.tokens_used === 'number' && Number.isFinite(data.tokens_used)
      ? data.tokens_used
      : inputTokens + outputTokens,
    estimatedCostUsd: finiteNumber(data.estimated_cost_usd),
    requestCount: finiteNumber(data.request_count),
    updatedAt: requiredString(data.updated_at),
  }
}

export function parseAdminSharedPoolState(value: unknown): AdminSharedPoolState {
  const data = record(value)
  const providers = data.providers
  const usageRaw = data.usage_summary ?? data.usage ?? []
  if (!Array.isArray(providers) || !Array.isArray(usageRaw)) throw invalidResponseError()
  return {
    providers: providers.map(parseSharedPoolProvider),
    usageSummary: usageRaw.map(parseSharedPoolUsageRow),
    usageDate: typeof data.usage_date === 'string' ? data.usage_date : '',
  }
}

export function getSharedPoolStatus(
  client: ApiClient,
  signal?: AbortSignal,
): Promise<SharedPoolStatus> {
  return client.request({
    path: '/v1/shared-pool/status',
    signal,
    parse: parseSharedPoolStatus,
  })
}

export function getAdminSharedPool(
  client: ApiClient,
  usageDate?: string,
  signal?: AbortSignal,
): Promise<AdminSharedPoolState> {
  const query = usageDate ? `?usage_date=${encodeURIComponent(usageDate)}` : ''
  return client.request({
    path: `/v1/admin/shared-pool${query}`,
    signal,
    parse: parseAdminSharedPoolState,
  })
}

export function upsertAdminSharedPoolProvider(
  client: ApiClient,
  provider: SharedPoolProviderSlug,
  input: UpsertSharedPoolProviderInput,
): Promise<SharedPoolProvider> {
  const body: Record<string, unknown> = {}
  if (input.apiKey !== undefined) body.api_key = input.apiKey
  if (input.clearApiKey !== undefined) body.clear_api_key = input.clearApiKey
  if (input.enabled !== undefined) body.enabled = input.enabled
  if (input.baseUrl !== undefined) body.base_url = input.baseUrl
  if (input.defaultFastModel !== undefined) body.default_fast_model = input.defaultFastModel
  if (input.defaultSmartModel !== undefined) body.default_smart_model = input.defaultSmartModel
  if (input.defaultVisionModel !== undefined) body.default_vision_model = input.defaultVisionModel
  if (input.defaultSttModel !== undefined) body.default_stt_model = input.defaultSttModel
  if (input.defaultTtsModel !== undefined) body.default_tts_model = input.defaultTtsModel
  if (input.memberDailyTokenLimit !== undefined) {
    body.member_daily_token_limit = input.memberDailyTokenLimit
  }
  if (input.memberDailyCostLimitUsd !== undefined) {
    body.member_daily_cost_limit_usd = input.memberDailyCostLimitUsd
  }
  return client.request({
    path: `/v1/admin/shared-pool/${encodeURIComponent(provider)}`,
    method: 'PUT',
    body,
    parse: parseSharedPoolProvider,
  })
}

export function deleteAdminSharedPoolProvider(
  client: ApiClient,
  provider: SharedPoolProviderSlug,
): Promise<void> {
  return client.request({
    path: `/v1/admin/shared-pool/${encodeURIComponent(provider)}`,
    method: 'DELETE',
    expectedStatus: 204,
    parse: () => undefined,
  })
}
