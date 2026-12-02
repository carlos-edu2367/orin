import type { ApiClient } from './client'
import { invalidResponseError } from './errors'

export type BrowserHandoffKind = 'help' | 'secret'

export type BrowserHandoffRequest = {
  requestId: string
  conversationId: string
  turnId: string
  kind: BrowserHandoffKind
  status: string
  source: string
  reason: string
  fieldLabel: string | null
  fieldRef: string | null
  snapshotId: string | null
  secretEnding: string | null
  heldBy: string | null
}

export type BrowserControlState = {
  conversationId: string
  holder: 'agent' | 'human'
  activeRequest: BrowserHandoffRequest | null
  session: {
    conversationId: string
    status: string
    latestSnapshotId: string | null
  } | null
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function parseHandoffRequest(raw: unknown): BrowserHandoffRequest | null {
  const rec = asRecord(raw)
  if (!rec || typeof rec.request_id !== 'string') return null
  return {
    requestId: rec.request_id,
    conversationId: String(rec.conversation_id ?? ''),
    turnId: String(rec.turn_id ?? ''),
    kind: rec.kind === 'secret' ? 'secret' : 'help',
    status: String(rec.status ?? 'pending'),
    source: String(rec.source ?? 'model'),
    reason: String(rec.reason ?? ''),
    fieldLabel: typeof rec.field_label === 'string' ? rec.field_label : null,
    fieldRef: typeof rec.field_ref === 'string' ? rec.field_ref : null,
    snapshotId: typeof rec.snapshot_id === 'string' ? rec.snapshot_id : null,
    secretEnding: typeof rec.secret_ending === 'string' ? rec.secret_ending : null,
    heldBy: typeof rec.held_by === 'string' ? rec.held_by : null,
  }
}

function parseControlState(raw: unknown): BrowserControlState {
  const rec = asRecord(raw)
  if (!rec) throw invalidResponseError()
  const sessRec = asRecord(rec.session)
  return {
    conversationId: String(rec.conversation_id ?? ''),
    holder: rec.holder === 'human' ? 'human' : 'agent',
    activeRequest: parseHandoffRequest(rec.active_request),
    session: sessRec
      ? {
          conversationId: String(sessRec.conversation_id ?? ''),
          status: String(sessRec.status ?? 'active'),
          latestSnapshotId: typeof sessRec.latest_snapshot_id === 'string' ? sessRec.latest_snapshot_id : null,
        }
      : null,
  }
}

export async function getBrowserControl(
  client: ApiClient,
  conversationId: string,
): Promise<BrowserControlState> {
  return client.request({
    path: `/v1/conversations/${encodeURIComponent(conversationId)}/browser/control`,
    method: 'GET',
    parse: parseControlState,
  })
}

export async function takeBrowserControl(
  client: ApiClient,
  conversationId: string,
  requestId?: string | null,
): Promise<{ holder: 'human'; request: BrowserHandoffRequest | null }> {
  return client.request({
    path: `/v1/conversations/${encodeURIComponent(conversationId)}/browser/control/take`,
    method: 'POST',
    body: requestId ? { request_id: requestId } : {},
    parse: (raw) => {
      const rec = asRecord(raw)
      if (!rec) throw invalidResponseError()
      return { holder: 'human', request: parseHandoffRequest(rec.request) }
    },
  })
}

export async function releaseBrowserControl(
  client: ApiClient,
  conversationId: string,
  requestId?: string | null,
): Promise<{ holder: 'agent'; request: BrowserHandoffRequest | null }> {
  return client.request({
    path: `/v1/conversations/${encodeURIComponent(conversationId)}/browser/control/release`,
    method: 'POST',
    body: requestId ? { request_id: requestId } : {},
    parse: (raw) => {
      const rec = asRecord(raw)
      if (!rec) throw invalidResponseError()
      return { holder: 'agent', request: parseHandoffRequest(rec.request) }
    },
  })
}

export async function cancelBrowserControl(
  client: ApiClient,
  conversationId: string,
  requestId?: string | null,
): Promise<{ holder: 'agent'; request: BrowserHandoffRequest | null }> {
  return client.request({
    path: `/v1/conversations/${encodeURIComponent(conversationId)}/browser/control/cancel`,
    method: 'POST',
    body: requestId ? { request_id: requestId } : {},
    parse: (raw) => {
      const rec = asRecord(raw)
      if (!rec) throw invalidResponseError()
      return { holder: 'agent', request: parseHandoffRequest(rec.request) }
    },
  })
}

export async function submitBrowserSecret(
  client: ApiClient,
  conversationId: string,
  payload: {
    requestId?: string | null
    fieldRef: string
    snapshotId: string
    secretValue: string
  },
): Promise<{ ok: boolean; status: string; secretEnding: string | null }> {
  return client.request({
    path: `/v1/conversations/${encodeURIComponent(conversationId)}/browser/control/secret`,
    method: 'POST',
    body: {
      request_id: payload.requestId ?? null,
      field_ref: payload.fieldRef,
      snapshot_id: payload.snapshotId,
      secret_value: payload.secretValue,
    },
    parse: (raw) => {
      const rec = asRecord(raw)
      if (!rec) throw invalidResponseError()
      return {
        ok: Boolean(rec.ok),
        status: String(rec.status ?? 'secret_submitted'),
        secretEnding: typeof rec.secret_ending === 'string' ? rec.secret_ending : null,
      }
    },
  })
}

export function browserScreenWebSocketUrl(conversationId: string): string {
  if (typeof window === 'undefined') {
    return `ws://127.0.0.1/v1/conversations/${encodeURIComponent(conversationId)}/browser/screen`
  }
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${proto}//${window.location.host}/v1/conversations/${encodeURIComponent(conversationId)}/browser/screen`
}
