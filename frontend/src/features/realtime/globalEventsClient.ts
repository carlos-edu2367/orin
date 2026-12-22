import type { ApiClient } from '../../api/client'

export type GlobalEventKind =
  | 'activity.updated'
  | 'approval.pending'
  | 'notification.pushed'
  | 'schedule.alert'
  | 'execution.event'
  | 'theme.changed'
  | 'pulse.status.changed'
  | 'pulse.message.delivered'
  | 'pulse.initiative.created'
  | 'pulse.initiative.updated'
  | 'pulse.initiative.resolved'
  | 'pulse.objective.suggested'
  | 'pulse.objective.updated'

export type GlobalEventMessage = {
  kind: GlobalEventKind
  id: string | null
  payload: Record<string, unknown>
}

export type GlobalEventsTransport = 'sse' | 'polling'

export type GlobalEventsClientOptions = {
  client: ApiClient
  onEvent: (event: GlobalEventMessage) => void
  onPollTick: () => void | Promise<void>
  onReconnect?: () => void
  pollIntervalMs?: number
  maxSseErrors?: number
  baseReconnectMs?: number
  maxReconnectMs?: number
  eventSourceFactory?: (url: string) => EventSource
}

export type GlobalEventsHandle = {
  stop: () => void
  readonly transport: GlobalEventsTransport
}

export const PULSE_GLOBAL_EVENT_TYPES: readonly GlobalEventKind[] = [
  'pulse.status.changed',
  'pulse.message.delivered',
  'pulse.initiative.created',
  'pulse.initiative.updated',
  'pulse.initiative.resolved',
  'pulse.objective.suggested',
  'pulse.objective.updated',
]

const PULSE_GLOBAL_EVENT_SET = new Set<string>(PULSE_GLOBAL_EVENT_TYPES)

export function isPulseGlobalEventKind(kind: string): boolean {
  return PULSE_GLOBAL_EVENT_SET.has(kind)
}

export const GLOBAL_EVENT_TYPES: readonly GlobalEventKind[] = [
  'activity.updated',
  'approval.pending',
  'notification.pushed',
  'schedule.alert',
  'execution.event',
  'theme.changed',
  ...PULSE_GLOBAL_EVENT_TYPES,
]

/**
 * Dedicated client for GET /v1/events/global (Etapa 3.20 / R-72).
 *
 * - Uses native EventSource when cookie auth is active (no custom Authorization header)
 *   and EventSource exists in the runtime.
 * - Automatically falls back to periodic polling when PAT/Authorization header is present,
 *   EventSource is unavailable, or after `maxSseErrors` consecutive stream failures.
 * - Notifies `onReconnect` when SSE recovers after an error so subscribers can re-read state
 *   that may have changed while disconnected (e.g. `GET /v1/themes/active`).
 */
export function createGlobalEventsClient(options: GlobalEventsClientOptions): GlobalEventsHandle {
  const pollIntervalMs = Math.max(50, options.pollIntervalMs ?? 12_000)
  const maxSseErrors = Math.max(1, options.maxSseErrors ?? 3)
  const baseReconnectMs = Math.max(50, options.baseReconnectMs ?? 1_000)
  const maxReconnectMs = Math.max(baseReconnectMs, options.maxReconnectMs ?? 15_000)

  let stopped = false
  let mode: GlobalEventsTransport = 'polling'
  let source: EventSource | null = null
  let pollTimer: ReturnType<typeof globalThis.setInterval> | null = null
  let reconnectTimer: ReturnType<typeof globalThis.setTimeout> | null = null
  let consecutiveErrors = 0
  let needsReconnectSync = false
  const doc: Document | undefined = typeof document === 'undefined' ? undefined : document
  let visibilityListener: (() => void) | null = null

  const notifyReconnectIfNeeded = () => {
    if (!needsReconnectSync || stopped) return
    needsReconnectSync = false
    options.onReconnect?.()
  }

  const startPolling = () => {
    if (stopped) return
    mode = 'polling'
    if (source) {
      source.close()
      source = null
    }
    if (reconnectTimer !== null) {
      globalThis.clearTimeout(reconnectTimer)
      reconnectTimer = null
    }
    if (pollTimer !== null) return
    // Fallback sem SSE: continua com a janela oculta. O desktop esconde a janela na bandeja e a
    // notificação nativa de aprovação pendente depende deste tick; pausá-lo atrasaria o aviso até a
    // janela voltar. Ao ficar visível roda um tick na hora, sem esperar o próximo intervalo.
    pollTimer = globalThis.setInterval(() => {
      if (!stopped) void options.onPollTick()
    }, pollIntervalMs)
    if (doc && visibilityListener === null) {
      visibilityListener = () => {
        if (!stopped && mode === 'polling' && doc.visibilityState === 'visible') void options.onPollTick()
      }
      doc.addEventListener('visibilitychange', visibilityListener)
    }
  }

  const canUseSse =
    !options.client.hasCustomAuthHeader() &&
    (typeof options.eventSourceFactory === 'function' || typeof EventSource === 'function')

  const openSse = () => {
    if (stopped || !canUseSse) {
      startPolling()
      return
    }
    mode = 'sse'
    const url = options.client.resolveUrl('/v1/events/global')
    let es: EventSource
    try {
      es = options.eventSourceFactory ? options.eventSourceFactory(url) : new EventSource(url, { withCredentials: true })
    } catch {
      startPolling()
      return
    }
    source = es

    es.onopen = () => {
      if (stopped || source !== es) return
      consecutiveErrors = 0
      notifyReconnectIfNeeded()
    }

    const handleEvent = (kind: GlobalEventKind) => (raw: Event) => {
      const msg = raw as MessageEvent
      if (stopped) return
      consecutiveErrors = 0
      notifyReconnectIfNeeded()
      let payload: Record<string, unknown> = {}
      if (typeof msg.data === 'string' && msg.data.length > 0) {
        try {
          const parsed = JSON.parse(msg.data) as unknown
          if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
            payload = parsed as Record<string, unknown>
          }
        } catch {
          payload = {}
        }
      }
      options.onEvent({ kind, id: msg.lastEventId || null, payload })
    }

    for (const kind of GLOBAL_EVENT_TYPES) {
      es.addEventListener(kind, handleEvent(kind))
    }
    es.addEventListener('heartbeat', () => {
      consecutiveErrors = 0
      notifyReconnectIfNeeded()
    })

    es.onerror = () => {
      if (stopped) return
      es.close()
      if (source === es) source = null
      consecutiveErrors += 1
      needsReconnectSync = true
      if (consecutiveErrors >= maxSseErrors) {
        startPolling()
        return
      }
      const delay = Math.min(maxReconnectMs, baseReconnectMs * 2 ** (consecutiveErrors - 1))
      reconnectTimer = globalThis.setTimeout(() => {
        reconnectTimer = null
        openSse()
      }, delay)
    }
  }

  if (canUseSse) {
    openSse()
  } else {
    startPolling()
  }

  return {
    get transport(): GlobalEventsTransport {
      return mode
    },
    stop: () => {
      stopped = true
      if (source) {
        source.close()
        source = null
      }
      if (pollTimer !== null) {
        globalThis.clearInterval(pollTimer)
        pollTimer = null
      }
      if (doc && visibilityListener !== null) {
        doc.removeEventListener('visibilitychange', visibilityListener)
        visibilityListener = null
      }
      if (reconnectTimer !== null) {
        globalThis.clearTimeout(reconnectTimer)
        reconnectTimer = null
      }
    },
  }
}

export type GlobalEventsSubscriberOptions = {
  client: ApiClient
  onEvent: (event: GlobalEventMessage) => void
  onPollTick: () => void | Promise<void>
  onReconnect?: () => void
  pollIntervalMs?: number
  eventSourceFactory?: (url: string) => EventSource
  /**
   * Confirmed session identifier when the caller knows it (`'local-user'` or `session.user.userId`).
   * Used when `configureGlobalEventsSession` has not been set explicitly (e.g. isolated component tests).
   */
  sessionUserKey?: string | null
}

type SubscriberEntry = {
  client: ApiClient
  onEvent: (event: GlobalEventMessage) => void
  onPollTick: () => void | Promise<void>
  onReconnect?: () => void
  pollIntervalMs?: number
  eventSourceFactory?: (url: string) => EventSource
  sessionUserKey?: string | null
}

const subscribers = new Set<SubscriberEntry>()
let activeHandle: GlobalEventsHandle | null = null
let activeSessionKey: string | null = null
let explicitSessionConfigured = false
let explicitSessionKey: string | null = null

function resolveHubSessionKey(): string | null {
  if (explicitSessionConfigured) {
    return explicitSessionKey
  }
  for (const sub of subscribers) {
    if (typeof sub.sessionUserKey === 'string' && sub.sessionUserKey.length > 0) {
      return sub.sessionUserKey
    }
  }
  return null
}

function stopHubConnection(): void {
  if (activeHandle) {
    activeHandle.stop()
    activeHandle = null
  }
  activeSessionKey = null
}

function syncHubConnection(): void {
  if (subscribers.size === 0) {
    stopHubConnection()
    return
  }

  const desiredSessionKey = resolveHubSessionKey()
  if (desiredSessionKey === null) {
    stopHubConnection()
    return
  }

  if (activeHandle && activeSessionKey === desiredSessionKey) {
    return
  }

  // Recreate connection cleanly on user change (also resets consecutive SSE errors / polling fallback).
  stopHubConnection()

  let leadClient: ApiClient | null = null
  let minPollIntervalMs = 12_000
  let eventSourceFactory: ((url: string) => EventSource) | undefined
  for (const sub of subscribers) {
    if (!leadClient) leadClient = sub.client
    if (typeof sub.pollIntervalMs === 'number' && sub.pollIntervalMs > 0) {
      minPollIntervalMs = Math.min(minPollIntervalMs, sub.pollIntervalMs)
    }
    if (!eventSourceFactory && sub.eventSourceFactory) {
      eventSourceFactory = sub.eventSourceFactory
    }
  }
  if (!leadClient) return

  activeSessionKey = desiredSessionKey
  activeHandle = createGlobalEventsClient({
    client: leadClient,
    pollIntervalMs: minPollIntervalMs,
    eventSourceFactory,
    onEvent: (event) => {
      for (const sub of Array.from(subscribers)) {
        sub.onEvent(event)
      }
    },
    onPollTick: () => {
      for (const sub of Array.from(subscribers)) {
        void sub.onPollTick()
      }
    },
    onReconnect: () => {
      for (const sub of Array.from(subscribers)) {
        sub.onReconnect?.()
      }
    },
  })
}

/**
 * Sets the confirmed session user for the page-level global events hub.
 * Passing `null` pauses/closes the shared connection until a session is confirmed.
 * Passing a different user id tears down the previous connection and opens a fresh one.
 */
export function configureGlobalEventsSession(userId: string | null): void {
  explicitSessionConfigured = true
  const normalized = typeof userId === 'string' && userId.length > 0 ? userId : null
  if (explicitSessionKey === normalized && (normalized === null ? activeHandle === null : activeSessionKey === normalized)) {
    return
  }
  explicitSessionKey = normalized
  syncHubConnection()
}

/**
 * Subscribes to the shared page-level `/v1/events/global` connection.
 * Returns an unsubscribe function; when the last subscriber leaves, the connection closes.
 */
export function subscribeGlobalEvents(options: GlobalEventsSubscriberOptions): () => void {
  const entry: SubscriberEntry = {
    client: options.client,
    onEvent: options.onEvent,
    onPollTick: options.onPollTick,
    onReconnect: options.onReconnect,
    pollIntervalMs: options.pollIntervalMs,
    eventSourceFactory: options.eventSourceFactory,
    sessionUserKey: options.sessionUserKey,
  }
  subscribers.add(entry)
  syncHubConnection()
  return () => {
    subscribers.delete(entry)
    syncHubConnection()
  }
}

export function getGlobalEventsSubscriberCount(): number {
  return subscribers.size
}

export function resetGlobalEventsHub(): void {
  subscribers.clear()
  stopHubConnection()
  explicitSessionConfigured = false
  explicitSessionKey = null
}
