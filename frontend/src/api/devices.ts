import type { ApiClient } from './client'
import { invalidResponseError } from './errors'

export type DevicePlatform = 'android' | 'ios' | 'desktop' | 'cli'

export type DevicePushMode = 'relay' | 'unified_push' | 'direct_sse' | 'disabled'

export type DevicePushUrgencyPolicy = 'all' | 'approvals_only' | 'urgent_only' | 'muted'

export const PAT_SCOPE_OPTIONS = [
  'pulse:read',
  'pulse:interact',
  'pulse:approve',
  'code:full',
  'admin',
] as const

export type PatScopeOption = (typeof PAT_SCOPE_OPTIONS)[number]

export type PairingCode = {
  pairingId: string
  pairingCode: string
  expiresAt: string
  scopes: string[]
  qrPayload: string
}

export type DeviceItem = {
  deviceId: string
  deviceName: string
  platform: DevicePlatform | string
  scopes: string[]
  hasPublicKey: boolean
  hasPushToken: boolean
  pushMode: DevicePushMode
  hasPushEndpoint: boolean
  pushEndpointHost: string | null
  pushUrgencyPolicy: DevicePushUrgencyPolicy
  pushLocale: string | null
  pushUpdatedAt: string | null
  lastIp: string | null
  lastSeenAt: string
  revoked: boolean
  createdAt: string
  accessExpiresAt: string
  refreshExpiresAt: string
}

export type PatItem = {
  credentialRef: string
  name: string
  tokenPrefix: string
  scopes: string[]
  revoked: boolean
  createdAt: string
  lastUsedAt: string | null
  expiresAt: string | null
}

export type CreatedPat = PatItem & {
  token: string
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

function stringList(value: unknown): string[] {
  if (!Array.isArray(value) || value.some((item) => typeof item !== 'string')) throw invalidResponseError()
  return value as string[]
}

export function parsePairingCode(value: unknown): PairingCode {
  const data = record(value)
  return {
    pairingId: requiredString(data.pairing_id),
    pairingCode: requiredString(data.pairing_code),
    expiresAt: requiredString(data.expires_at),
    scopes: stringList(data.scopes),
    qrPayload: requiredString(data.qr_payload),
  }
}

function parsePushMode(value: unknown, hasPushToken: boolean): DevicePushMode {
  if (value === 'relay' || value === 'unified_push' || value === 'direct_sse' || value === 'disabled') {
    return value
  }
  return hasPushToken ? 'relay' : 'disabled'
}

function parsePushUrgencyPolicy(value: unknown): DevicePushUrgencyPolicy {
  if (value === 'all' || value === 'approvals_only' || value === 'urgent_only' || value === 'muted') {
    return value
  }
  return 'all'
}

export function parseDeviceItem(value: unknown): DeviceItem {
  const data = record(value)
  const hasPushToken = data.has_push_token === true
  return {
    deviceId: requiredString(data.device_id),
    deviceName: requiredString(data.device_name),
    platform: requiredString(data.platform),
    scopes: stringList(data.scopes),
    hasPublicKey: data.has_public_key === true,
    hasPushToken,
    pushMode: parsePushMode(data.push_mode, hasPushToken),
    hasPushEndpoint: data.has_push_endpoint === true,
    pushEndpointHost: optionalString(data.push_endpoint_host),
    pushUrgencyPolicy: parsePushUrgencyPolicy(data.push_urgency_policy),
    pushLocale: optionalString(data.push_locale),
    pushUpdatedAt: optionalString(data.push_updated_at),
    lastIp: optionalString(data.last_ip),
    lastSeenAt: requiredString(data.last_seen_at),
    revoked: data.revoked === true,
    createdAt: requiredString(data.created_at),
    accessExpiresAt: requiredString(data.access_expires_at),
    refreshExpiresAt: requiredString(data.refresh_expires_at),
  }
}

export function parsePatItem(value: unknown): PatItem {
  const data = record(value)
  return {
    credentialRef: requiredString(data.credential_ref),
    name: requiredString(data.name),
    tokenPrefix: requiredString(data.token_prefix),
    scopes: stringList(data.scopes),
    revoked: data.revoked === true,
    createdAt: requiredString(data.created_at),
    lastUsedAt: optionalString(data.last_used_at),
    expiresAt: optionalString(data.expires_at),
  }
}

export function parseCreatedPat(value: unknown): CreatedPat {
  const data = record(value)
  return {
    ...parsePatItem(data),
    token: requiredString(data.token),
  }
}

export function createPairingCode(
  client: ApiClient,
  input?: { scopes?: string[] },
): Promise<PairingCode> {
  const body = input?.scopes ? { scopes: input.scopes } : undefined
  return client.request({
    path: '/v1/auth/devices/pairing-code',
    method: 'POST',
    expectedStatus: 201,
    ...(body ? { body } : {}),
    parse: parsePairingCode,
  })
}

export function listDevices(client: ApiClient, signal?: AbortSignal): Promise<DeviceItem[]> {
  return client.request({
    path: '/v1/auth/devices',
    signal,
    parse: (value) => {
      const items = record(value).items
      if (!Array.isArray(items)) throw invalidResponseError()
      return items.map(parseDeviceItem)
    },
  })
}

export function revokeDevice(client: ApiClient, deviceId: string): Promise<void> {
  return client.request({
    path: `/v1/auth/devices/${encodeURIComponent(deviceId)}`,
    method: 'DELETE',
    expectedStatus: 204,
    parse: () => undefined,
  })
}

export function listPats(client: ApiClient, signal?: AbortSignal): Promise<PatItem[]> {
  return client.request({
    path: '/v1/auth/pats',
    signal,
    parse: (value) => {
      const items = record(value).items
      if (!Array.isArray(items)) throw invalidResponseError()
      return items.map(parsePatItem)
    },
  })
}

export function createPat(
  client: ApiClient,
  input: { name: string; scopes: string[]; expiresInDays?: number | null },
): Promise<CreatedPat> {
  const body: Record<string, unknown> = {
    name: input.name,
    scopes: input.scopes,
  }
  if (input.expiresInDays !== undefined && input.expiresInDays !== null) {
    body.expires_in_days = input.expiresInDays
  }
  return client.request({
    path: '/v1/auth/pats',
    method: 'POST',
    expectedStatus: 201,
    body,
    parse: parseCreatedPat,
  })
}

export function revokePat(client: ApiClient, credentialRef: string): Promise<void> {
  return client.request({
    path: `/v1/auth/pats/${encodeURIComponent(credentialRef)}`,
    method: 'DELETE',
    expectedStatus: 204,
    parse: () => undefined,
  })
}
