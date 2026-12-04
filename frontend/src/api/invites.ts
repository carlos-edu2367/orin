import { parseSessionState, type ExperienceMode, type SessionState } from './auth'
import type { ApiClient } from './client'
import { invalidResponseError } from './errors'

export type InvitePreview = {
  inviteId: string
  suggestedDisplayName: string | null
  role: 'admin' | 'member'
  defaultUiLocale: string
  defaultPreferredLanguage: string
  useSharedAiPool: boolean
  remainingUses: number
  expiresAt: string
  serverUrl: string | null
}

export type AdminInvite = {
  inviteId: string
  createdByUserId: string
  suggestedDisplayName: string | null
  role: 'admin' | 'member'
  defaultUiLocale: string
  defaultPreferredLanguage: string
  useSharedAiPool: boolean
  dailyBudgetUsd: number | null
  maxUses: number
  usesCount: number
  remainingUses: number
  expiresAt: string
  revoked: boolean
  acceptedUserId: string | null
  createdAt: string
}

export type CreatedInvite = {
  invite: AdminInvite
  token: string
  inviteUrl: string | null
  qrPayload: string | null
}

export type AcceptInvitePayload = {
  username: string
  password: string
  displayName?: string
  uiLocale?: string
  preferredLanguage?: string
  experienceMode?: ExperienceMode
}

export type CreateAdminInviteInput = {
  suggestedDisplayName?: string
  role?: 'admin' | 'member'
  defaultUiLocale?: string
  defaultPreferredLanguage?: string
  useSharedAiPool?: boolean
  dailyBudgetUsd?: number | null
  maxUses?: number
  expiresInHours?: number | null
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

function nonNegativeNumber(value: unknown): number {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) throw invalidResponseError()
  return value
}

function optionalNumber(value: unknown): number | null {
  if (value === null || value === undefined) return null
  return nonNegativeNumber(value)
}

function roleValue(value: unknown): 'admin' | 'member' {
  if (value !== 'admin' && value !== 'member') throw invalidResponseError()
  return value
}

export function parseInvitePreview(value: unknown): InvitePreview {
  const data = record(value)
  return {
    inviteId: requiredString(data.invite_id),
    suggestedDisplayName: optionalString(data.suggested_display_name),
    role: roleValue(data.role),
    defaultUiLocale: typeof data.default_ui_locale === 'string' && data.default_ui_locale ? data.default_ui_locale : 'en',
    defaultPreferredLanguage:
      typeof data.default_preferred_language === 'string' && data.default_preferred_language
        ? data.default_preferred_language
        : 'auto',
    useSharedAiPool: data.use_shared_ai_pool !== false,
    remainingUses: nonNegativeNumber(data.remaining_uses),
    expiresAt: requiredString(data.expires_at),
    serverUrl: optionalString(data.server_url),
  }
}

export function parseAdminInvite(value: unknown): AdminInvite {
  const data = record(value)
  return {
    inviteId: requiredString(data.invite_id),
    createdByUserId: requiredString(data.created_by_user_id),
    suggestedDisplayName: optionalString(data.suggested_display_name),
    role: roleValue(data.role),
    defaultUiLocale: typeof data.default_ui_locale === 'string' && data.default_ui_locale ? data.default_ui_locale : 'en',
    defaultPreferredLanguage:
      typeof data.default_preferred_language === 'string' && data.default_preferred_language
        ? data.default_preferred_language
        : 'auto',
    useSharedAiPool: data.use_shared_ai_pool !== false,
    dailyBudgetUsd: optionalNumber(data.daily_budget_usd),
    maxUses: nonNegativeNumber(data.max_uses),
    usesCount: nonNegativeNumber(data.uses_count),
    remainingUses: nonNegativeNumber(data.remaining_uses),
    expiresAt: requiredString(data.expires_at),
    revoked: data.revoked === true,
    acceptedUserId: optionalString(data.accepted_user_id),
    createdAt: requiredString(data.created_at),
  }
}

export function parseCreatedInvite(value: unknown): CreatedInvite {
  const data = record(value)
  return {
    invite: parseAdminInvite(data.invite),
    token: requiredString(data.token),
    inviteUrl: optionalString(data.invite_url),
    qrPayload: optionalString(data.qr_payload),
  }
}

export function inspectInvite(
  client: ApiClient,
  token: string,
  signal?: AbortSignal,
): Promise<InvitePreview> {
  return client.request({
    path: `/v1/auth/invites/${encodeURIComponent(token)}`,
    signal,
    parse: parseInvitePreview,
  })
}

export function acceptInvite(
  client: ApiClient,
  token: string,
  payload: AcceptInvitePayload,
): Promise<SessionState> {
  const body: Record<string, unknown> = {
    username: payload.username,
    password: payload.password,
  }
  if (payload.displayName !== undefined) body.display_name = payload.displayName || null
  if (payload.uiLocale !== undefined) body.ui_locale = payload.uiLocale
  if (payload.preferredLanguage !== undefined) body.preferred_language = payload.preferredLanguage
  if (payload.experienceMode !== undefined) body.experience_mode = payload.experienceMode
  return client.request({
    path: `/v1/auth/invites/${encodeURIComponent(token)}/accept`,
    method: 'POST',
    expectedStatus: 201,
    body,
    parse: parseSessionState,
  })
}

export function listAdminInvites(client: ApiClient, signal?: AbortSignal): Promise<AdminInvite[]> {
  return client.request({
    path: '/v1/admin/invites',
    signal,
    parse: (value) => {
      const items = record(value).items
      if (!Array.isArray(items)) throw invalidResponseError()
      return items.map(parseAdminInvite)
    },
  })
}

export function createAdminInvite(
  client: ApiClient,
  input: CreateAdminInviteInput = {},
): Promise<CreatedInvite> {
  const body: Record<string, unknown> = {}
  if (input.suggestedDisplayName !== undefined) body.suggested_display_name = input.suggestedDisplayName || null
  if (input.role !== undefined) body.role = input.role
  if (input.defaultUiLocale !== undefined) body.default_ui_locale = input.defaultUiLocale
  if (input.defaultPreferredLanguage !== undefined) {
    body.default_preferred_language = input.defaultPreferredLanguage
  }
  if (input.useSharedAiPool !== undefined) body.use_shared_ai_pool = input.useSharedAiPool
  if (input.dailyBudgetUsd !== undefined) body.daily_budget_usd = input.dailyBudgetUsd
  if (input.maxUses !== undefined) body.max_uses = input.maxUses
  if (input.expiresInHours !== undefined && input.expiresInHours !== null) {
    body.expires_in_hours = input.expiresInHours
  }
  return client.request({
    path: '/v1/admin/invites',
    method: 'POST',
    expectedStatus: 201,
    body,
    parse: parseCreatedInvite,
  })
}

export function revokeAdminInvite(client: ApiClient, inviteId: string): Promise<void> {
  return client.request({
    path: `/v1/admin/invites/${encodeURIComponent(inviteId)}`,
    method: 'DELETE',
    expectedStatus: 204,
    parse: () => undefined,
  })
}
