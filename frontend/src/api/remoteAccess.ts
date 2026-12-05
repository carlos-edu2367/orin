import type { ApiClient, MutationIntent } from './client'
import { parseDeviceItem, parsePairingCode, type DeviceItem, type PairingCode } from './devices'
import { invalidResponseError } from './errors'

export type RemoteAccessMode = 'cloudflare' | 'lan' | 'custom'
export type RemoteAccessState = 'stopped' | 'downloading' | 'starting' | 'running' | 'error'

export type RemoteAccessStatus = {
  supported: boolean
  state: RemoteAccessState
  running: boolean
  mode: RemoteAccessMode
  public_url: string | null
  local_bind_url: string | null
  lan_ip: string | null
  lan_port: number
  custom_url: string | null
  username: string
  password_configured: boolean
  cloudflared_installed: boolean
  download_progress: number | null
  error: string | null
  started_at: string | null
}

export type RemoteAccessStartInput = {
  mode?: RemoteAccessMode
  custom_url?: string | null
  lan_port?: number | null
  password?: string | null
  username?: string | null
}

const VALID_MODES: readonly string[] = ['cloudflare', 'lan', 'custom']
const VALID_STATES: readonly string[] = ['stopped', 'downloading', 'starting', 'running', 'error']

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function nullableString(value: unknown): string | null {
  if (value === null || value === undefined) return null
  if (typeof value !== 'string') throw invalidResponseError()
  return value
}

function nullableNumber(value: unknown): number | null {
  if (value === null || value === undefined) return null
  if (typeof value !== 'number' || !Number.isFinite(value)) throw invalidResponseError()
  return value
}

export function parseRemoteAccessStatus(value: unknown): RemoteAccessStatus {
  if (!isRecord(value)) throw invalidResponseError()
  const state = typeof value.state === 'string' && VALID_STATES.includes(value.state)
    ? (value.state as RemoteAccessState)
    : 'stopped'
  const mode = typeof value.mode === 'string' && VALID_MODES.includes(value.mode)
    ? (value.mode as RemoteAccessMode)
    : 'cloudflare'
  return {
    supported: Boolean(value.supported),
    state,
    running: Boolean(value.running),
    mode,
    public_url: nullableString(value.public_url),
    local_bind_url: nullableString(value.local_bind_url),
    lan_ip: nullableString(value.lan_ip),
    lan_port: typeof value.lan_port === 'number' && Number.isFinite(value.lan_port) ? value.lan_port : 49210,
    custom_url: nullableString(value.custom_url),
    username: typeof value.username === 'string' && value.username ? value.username : 'local',
    password_configured: Boolean(value.password_configured),
    cloudflared_installed: Boolean(value.cloudflared_installed),
    download_progress: nullableNumber(value.download_progress),
    error: nullableString(value.error),
    started_at: nullableString(value.started_at),
  }
}

export function getRemoteAccessStatus(client: ApiClient, signal?: AbortSignal): Promise<RemoteAccessStatus> {
  return client.request({
    path: '/v1/remote-access/status',
    signal,
    parse: parseRemoteAccessStatus,
  })
}

export function setRemoteAccessPassword(
  client: ApiClient,
  input: { password: string; username?: string | null },
  intent?: MutationIntent,
): Promise<RemoteAccessStatus> {
  return client.request({
    path: '/v1/remote-access/password',
    method: 'POST',
    intent: intent ?? client.createMutationIntent(),
    body: {
      password: input.password,
      ...(input.username ? { username: input.username } : {}),
    },
    parse: parseRemoteAccessStatus,
  })
}

export function startRemoteAccess(
  client: ApiClient,
  input: RemoteAccessStartInput = {},
  intent?: MutationIntent,
): Promise<RemoteAccessStatus> {
  const body: Record<string, unknown> = {}
  if (input.mode) body.mode = input.mode
  if (input.custom_url !== undefined && input.custom_url !== null && input.custom_url.trim()) {
    body.custom_url = input.custom_url.trim()
  }
  if (input.lan_port !== undefined && input.lan_port !== null) body.lan_port = input.lan_port
  if (input.password) body.password = input.password
  if (input.username) body.username = input.username
  return client.request({
    path: '/v1/remote-access/start',
    method: 'POST',
    intent: intent ?? client.createMutationIntent(),
    body,
    parse: parseRemoteAccessStatus,
  })
}

export function stopRemoteAccess(client: ApiClient, intent?: MutationIntent): Promise<RemoteAccessStatus> {
  return client.request({
    path: '/v1/remote-access/stop',
    method: 'POST',
    intent: intent ?? client.createMutationIntent(),
    parse: parseRemoteAccessStatus,
  })
}

export function createRemotePairingCode(
  client: ApiClient,
  scopes?: string[],
  intent?: MutationIntent,
): Promise<PairingCode> {
  return client.request({
    path: '/v1/remote-access/pairing-code',
    method: 'POST',
    intent: intent ?? client.createMutationIntent(),
    body: scopes ? { scopes } : {},
    parse: parsePairingCode,
  })
}

export function listRemoteDevices(client: ApiClient, signal?: AbortSignal): Promise<DeviceItem[]> {
  return client.request({
    path: '/v1/remote-access/devices',
    signal,
    parse: (raw) => {
      if (!isRecord(raw) || !Array.isArray(raw.items)) throw invalidResponseError()
      return raw.items.map(parseDeviceItem)
    },
  })
}

export function revokeRemoteDevice(
  client: ApiClient,
  deviceId: string,
  intent?: MutationIntent,
): Promise<void> {
  return client.request({
    path: `/v1/remote-access/devices/${encodeURIComponent(deviceId)}`,
    method: 'DELETE',
    intent: intent ?? client.createMutationIntent(),
    parse: () => undefined,
  })
}
