import type { ApiClient } from '../../api/client'

export type GlobalEventKind =
  | 'activity.updated'
  | 'approval.pending'
  | 'notification.pushed'
  | 'schedule.alert'
  | 'execution.event'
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
  ...PULSE_GLOBAL_EVENT_TYPES,
]

/**
 * Dedicated client for GET /v1/events/global (Etapa 3.20 / R-72).
 *
 * - Uses native EventSource when cookie auth is active (no custom Authorization header)
 *   and EventSource exists in the runtime.
 * - Automatically falls back to periodic polling when PAT/Authorization header is present,
 *   EventSource is unavailable, or after `maxSseErrors` consecutive stream failures.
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
  const doc: Document | undefined = typeof document === 'undefined' ? undefined : document
  let visibilityListener: (() => void) | null = null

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

    const handleEvent = (kind: GlobalEventKind) => (raw: Event) => {
      const msg = raw as MessageEvent
      if (stopped) return
      consecutiveErrors = 0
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
    })

    es.onerror = () => {
      if (stopped) return
      es.close()
      if (source === es) source = null
      consecutiveErrors += 1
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
