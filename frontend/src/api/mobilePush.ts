import type { ApiClient, MutationIntent } from './client'
import { parseDeviceItem, type DeviceItem } from './devices'
import { invalidResponseError } from './errors'

export type MobilePushUrgency = 'immediate' | 'normal' | 'digest'

export type MobileCompatibilityInfo = {
  min_apk_version: string
  latest_apk_version: string
  apk_download_url: string | null
  releases_page_url?: string | null
  sha256: string | null
  supported_push_modes: string[]
  server_version: string
}

export type MobilePushTestResult = {
  device_id: string
  mode: string
  status: string
  event_id: string | null
  http_status: number | null
  error: string | null
}

export type PresenceHeartbeatInput = {
  surface: 'web' | 'desktop'
  client_id: string
  window_focused: boolean
  active_conversation_id?: string | null
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function record(value: unknown): Record<string, unknown> {
  if (!isRecord(value)) throw invalidResponseError()
  return value
}

function text(value: unknown, fallback = ''): string {
  if (value === null || value === undefined) return fallback
  if (typeof value !== 'string') throw invalidResponseError()
  return value
}

function nullableText(value: unknown): string | null {
  if (value === null || value === undefined) return null
  if (typeof value !== 'string') throw invalidResponseError()
  return value
}

function nullableNumber(value: unknown): number | null {
  if (value === null || value === undefined) return null
  if (typeof value !== 'number' || Number.isNaN(value)) throw invalidResponseError()
  return value
}

function textArray(value: unknown): string[] {
  if (!Array.isArray(value) || value.some((item) => typeof item !== 'string')) {
    throw invalidResponseError()
  }
  return value
}

export function parseMobileCompatibilityInfo(value: unknown): MobileCompatibilityInfo {
  const data = record(value)
  if (typeof data.latest_apk_version !== 'string' && typeof data.min_apk_version !== 'string') {
    throw invalidResponseError()
  }
  return {
    min_apk_version: text(data.min_apk_version, '1.0.0'),
    latest_apk_version: text(data.latest_apk_version, '1.0.0'),
    apk_download_url: nullableText(data.apk_download_url),
    releases_page_url: nullableText(data.releases_page_url),
    sha256: nullableText(data.sha256),
    supported_push_modes: textArray(data.supported_push_modes ?? []),
    server_version: text(data.server_version, '1.0.0'),
  }
}

export function parseMobilePushTestResult(value: unknown): MobilePushTestResult {
  const outer = record(value)
  const data = isRecord(outer.result) ? outer.result : outer
  return {
    device_id: text(data.device_id, ''),
    mode: text(data.mode, 'disabled'),
    status: text(data.status, 'unknown'),
    event_id: nullableText(data.event_id),
    http_status: nullableNumber(data.http_status),
    error: nullableText(data.error),
  }
}

export function getMobileCompatibility(
  client: ApiClient,
  signal?: AbortSignal,
): Promise<MobileCompatibilityInfo> {
  return client.request({
    path: '/v1/mobile/compatibility',
    signal,
    parse: parseMobileCompatibilityInfo,
  })
}

export function testMobilePush(
  client: ApiClient,
  input: { device_id?: string; urgency?: MobilePushUrgency },
  intent = client.createMutationIntent(),
): Promise<MobilePushTestResult> {
  return client.request({
    path: '/v1/mobile/push/test',
    method: 'POST',
    body: {
      ...(input.device_id !== undefined ? { device_id: input.device_id } : {}),
      ...(input.urgency !== undefined ? { urgency: input.urgency } : {}),
    },
    intent,
    parse: parseMobilePushTestResult,
  })
}

export function unregisterMobilePush(
  client: ApiClient,
  deviceId: string,
  intent = client.createMutationIntent(),
): Promise<DeviceItem> {
  return client.request({
    path: `/v1/mobile/push/register/${encodeURIComponent(deviceId)}`,
    method: 'DELETE',
    intent,
    parse: (value) => {
      const outer = record(value)
      return parseDeviceItem(isRecord(outer.device) ? outer.device : outer)
    },
  })
}

export function sendPresenceHeartbeat(
  client: ApiClient,
  input: PresenceHeartbeatInput,
): Promise<void> {
  return client.request({
    path: '/v1/presence/heartbeat',
    method: 'POST',
    body: {
      surface: input.surface,
      client_id: input.client_id,
      window_focused: input.window_focused,
      active_conversation_id: input.active_conversation_id ?? null,
    },
    parse: () => undefined,
  })
}

export type { MutationIntent }
