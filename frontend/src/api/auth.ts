import type { ApiClient } from './client'
import { invalidResponseError } from './errors'
import { CAPABILITY_NAMES, type Capabilities } from './session'

export type ExperienceMode = 'auto' | 'standard' | 'developer'

export type SessionUser = {
  userId: string
  username: string
  displayName: string
  role: 'admin' | 'member'
  active: boolean
  mustChangePassword: boolean
  uiLocale?: string
  preferredLanguage?: string
  experienceMode?: ExperienceMode
}

export type SessionState = { user: SessionUser; csrfToken: string | null; capabilities: Capabilities }
export type CreatedUser = { user: SessionUser; temporaryPassword: string }
export type StreamTicketPurpose = 'sse.global' | 'sse.stream' | 'ws.live_voice' | 'ws.browser' | 'ws.orin_pc'
export type StreamTicket = { ticket: string; purpose: StreamTicketPurpose; expiresAt: string }

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw invalidResponseError()
  return value as Record<string, unknown>
}

export function parseUser(value: unknown): SessionUser {
  const data = record(value)
  if (typeof data.user_id !== 'string' || typeof data.username !== 'string') throw invalidResponseError()
  if (data.role !== 'admin' && data.role !== 'member') throw invalidResponseError()
  const user: SessionUser = {
    userId: data.user_id,
    username: data.username,
    displayName: typeof data.display_name === 'string' && data.display_name ? data.display_name : data.username,
    role: data.role,
    active: data.active === true,
    mustChangePassword: data.must_change_password === true,
  }
  if (typeof data.ui_locale === 'string' && data.ui_locale) user.uiLocale = data.ui_locale
  if (typeof data.preferred_language === 'string' && data.preferred_language) {
    user.preferredLanguage = data.preferred_language
  }
  if (
    data.experience_mode === 'auto'
    || data.experience_mode === 'standard'
    || data.experience_mode === 'developer'
  ) {
    user.experienceMode = data.experience_mode
  }
  return user
}

function parseCapabilities(value: unknown): Capabilities {
  const data = record(value)
  const result = {} as Capabilities
  for (const name of CAPABILITY_NAMES) {
    if (typeof data[name] !== 'boolean') throw invalidResponseError()
    result[name] = data[name] as boolean
  }
  return result
}

export function parseSessionState(value: unknown): SessionState {
  const data = record(value)
  return {
    user: parseUser(data.user),
    csrfToken: typeof data.csrf_token === 'string' ? data.csrf_token : null,
    capabilities: parseCapabilities(data.capabilities),
  }
}

function parseCreated(value: unknown): CreatedUser {
  const data = record(value)
  if (typeof data.temporary_password !== 'string') throw invalidResponseError()
  return { user: parseUser(data.user), temporaryPassword: data.temporary_password }
}

export function getMe(client: ApiClient, signal?: AbortSignal): Promise<SessionState> {
  return client.request({ path: '/v1/auth/me', signal, parse: parseSessionState })
}

export function setupInstance(client: ApiClient, input: { token: string; username: string; password: string }): Promise<SessionState> {
  return client.request({ path: '/v1/auth/setup', method: 'POST', body: input, expectedStatus: 201, parse: parseSessionState })
}

export function login(client: ApiClient, input: { username: string; password: string }): Promise<SessionState> {
  return client.request({ path: '/v1/auth/login', method: 'POST', body: input, parse: parseSessionState })
}

export function logout(client: ApiClient): Promise<void> {
  return client.request({ path: '/v1/auth/logout', method: 'POST', expectedStatus: 204, parse: () => undefined })
}

export function changePassword(client: ApiClient, input: { currentPassword: string; newPassword: string }): Promise<SessionState> {
  return client.request({
    path: '/v1/auth/password', method: 'POST',
    body: { current_password: input.currentPassword, new_password: input.newPassword },
    parse: parseSessionState,
  })
}

export function listUsers(client: ApiClient): Promise<SessionUser[]> {
  return client.request({
    path: '/v1/admin/users',
    parse: (value) => {
      const items = record(value).items
      if (!Array.isArray(items)) throw invalidResponseError()
      return items.map(parseUser)
    },
  })
}

export function createUser(client: ApiClient, input: { username: string; displayName: string; role: 'admin' | 'member' }): Promise<CreatedUser> {
  return client.request({
    path: '/v1/admin/users', method: 'POST', expectedStatus: 201,
    body: { username: input.username, display_name: input.displayName || null, role: input.role },
    parse: parseCreated,
  })
}

export function updateUser(client: ApiClient, userId: string, patch: { displayName?: string; role?: 'admin' | 'member'; active?: boolean }): Promise<SessionUser> {
  return client.request({
    path: `/v1/admin/users/${encodeURIComponent(userId)}`, method: 'PATCH',
    body: { display_name: patch.displayName, role: patch.role, active: patch.active },
    parse: (value) => parseUser(record(value).user),
  })
}

export function resetUserPassword(client: ApiClient, userId: string): Promise<CreatedUser> {
  return client.request({ path: `/v1/admin/users/${encodeURIComponent(userId)}/reset-password`, method: 'POST', parse: parseCreated })
}

export type UpdatePreferencesInput = {
  displayName?: string
  uiLocale?: string
  preferredLanguage?: string
  experienceMode?: ExperienceMode
}

export type UserPreferencesRecord = {
  displayName: string | null
  uiLocale: string | null
  preferredLanguage: string | null
  experienceMode: ExperienceMode | null
}

export type UserPreferencesResponse = {
  preferences: UserPreferencesRecord
  user: SessionUser | null
}

function parseExperienceMode(value: unknown): ExperienceMode | null {
  if (value === 'auto' || value === 'standard' || value === 'developer') return value
  return null
}

function parsePreferencesRecord(value: unknown): UserPreferencesRecord {
  const data = record(value)
  return {
    displayName: typeof data.display_name === 'string' && data.display_name.trim() ? data.display_name : null,
    uiLocale: typeof data.ui_locale === 'string' && data.ui_locale.trim() ? data.ui_locale : null,
    preferredLanguage:
      typeof data.preferred_language === 'string' && data.preferred_language.trim()
        ? data.preferred_language
        : null,
    experienceMode: parseExperienceMode(data.experience_mode),
  }
}

export function parseUserPreferencesResponse(value: unknown): UserPreferencesResponse {
  const data = record(value)
  const user = data.user === null || data.user === undefined ? null : parseUser(data.user)
  if (data.preferences !== undefined && data.preferences !== null) {
    return {
      preferences: parsePreferencesRecord(data.preferences),
      user,
    }
  }
  if (user !== null) {
    return {
      preferences: {
        displayName: user.displayName || null,
        uiLocale: user.uiLocale ?? null,
        preferredLanguage: user.preferredLanguage ?? null,
        experienceMode: user.experienceMode ?? null,
      },
      user,
    }
  }
  throw invalidResponseError()
}

export function getUserPreferences(client: ApiClient, signal?: AbortSignal): Promise<UserPreferencesResponse> {
  return client.request({
    path: '/v1/auth/preferences',
    signal,
    parse: parseUserPreferencesResponse,
  })
}

export function saveUserPreferences(
  client: ApiClient,
  input: UpdatePreferencesInput,
): Promise<UserPreferencesResponse> {
  const body: Record<string, unknown> = {}
  if (input.displayName !== undefined) body.display_name = input.displayName
  if (input.uiLocale !== undefined) body.ui_locale = input.uiLocale
  if (input.preferredLanguage !== undefined) body.preferred_language = input.preferredLanguage
  if (input.experienceMode !== undefined) body.experience_mode = input.experienceMode
  return client.request({
    path: '/v1/auth/preferences',
    method: 'PATCH',
    body,
    parse: parseUserPreferencesResponse,
  })
}

export function updatePreferences(client: ApiClient, input: UpdatePreferencesInput): Promise<SessionUser> {
  const body: Record<string, unknown> = {}
  if (input.displayName !== undefined) body.display_name = input.displayName
  if (input.uiLocale !== undefined) body.ui_locale = input.uiLocale
  if (input.preferredLanguage !== undefined) body.preferred_language = input.preferredLanguage
  if (input.experienceMode !== undefined) body.experience_mode = input.experienceMode
  return client.request({
    path: '/v1/auth/preferences',
    method: 'PATCH',
    body,
    parse: (value) => parseUser(record(value).user),
  })
}

const STREAM_PURPOSES = new Set<StreamTicketPurpose>(['sse.global', 'sse.stream', 'ws.live_voice', 'ws.browser', 'ws.orin_pc'])

export function parseStreamTicket(value: unknown): StreamTicket {
  const data = record(value)
  if (typeof data.ticket !== 'string' || !data.ticket) throw invalidResponseError()
  if (typeof data.purpose !== 'string' || !STREAM_PURPOSES.has(data.purpose as StreamTicketPurpose)) {
    throw invalidResponseError()
  }
  if (typeof data.expires_at !== 'string' || !data.expires_at) throw invalidResponseError()
  return {
    ticket: data.ticket,
    purpose: data.purpose as StreamTicketPurpose,
    expiresAt: data.expires_at,
  }
}

export function createStreamTicket(client: ApiClient, purpose: StreamTicketPurpose): Promise<StreamTicket> {
  return client.request({
    path: '/v1/auth/stream-ticket',
    method: 'POST',
    expectedStatus: 201,
    body: { purpose },
    parse: parseStreamTicket,
  })
}
