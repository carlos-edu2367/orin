import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import {
  GLOBAL_EVENT_TYPES,
  configureGlobalEventsSession,
  createGlobalEventsClient,
  resetGlobalEventsHub,
  subscribeGlobalEvents,
  type GlobalEventMessage,
} from '../../src/features/realtime/globalEventsClient'

class FakeEventSource {
  readonly url: string
  readonly listeners = new Map<string, Set<(ev: MessageEvent) => void>>()
  onopen: ((ev: Event) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  closed = false

  constructor(url: string) {
    this.url = url
  }

  addEventListener(type: string, listener: (ev: Event) => void): void {
    const bucket = this.listeners.get(type) ?? new Set()
    bucket.add(listener as (ev: MessageEvent) => void)
    this.listeners.set(type, bucket)
  }

  removeEventListener(type: string, listener: (ev: Event) => void): void {
    this.listeners.get(type)?.delete(listener as (ev: MessageEvent) => void)
  }

  open(): void {
    this.onopen?.(new Event('open'))
  }

  emit(type: string, data: unknown, lastEventId = ''): void {
    const msg = new MessageEvent(type, {
      data: typeof data === 'string' ? data : JSON.stringify(data),
      lastEventId,
    })
    this.listeners.get(type)?.forEach((fn) => fn(msg))
  }

  fail(): void {
    this.onerror?.(new Event('error'))
  }

  close(): void {
    this.closed = true
  }
}

afterEach(() => {
  resetGlobalEventsHub()
  vi.useRealTimers()
})

describe('globalEventsClient — theme.changed e hub compartilhado', () => {
  it('inclui theme.changed em GLOBAL_EVENT_TYPES e dispara onReconnect após falha de SSE', () => {
    vi.useFakeTimers()
    const sources: FakeEventSource[] = []
    const events: GlobalEventMessage[] = []
    let reconnects = 0

    const client = new ApiClient({ fetchImpl: vi.fn<typeof fetch>(), maxAttempts: 1 })
    const handle = createGlobalEventsClient({
      client,
      baseReconnectMs: 100,
      maxReconnectMs: 200,
      onEvent: (ev) => events.push(ev),
      onPollTick: () => {},
      onReconnect: () => { reconnects += 1 },
      eventSourceFactory: (url) => {
        const es = new FakeEventSource(url)
        sources.push(es)
        return es as unknown as EventSource
      },
    })

    expect(GLOBAL_EVENT_TYPES).toContain('theme.changed')
    expect(sources).toHaveLength(1)

    sources[0].open()
    expect(reconnects).toBe(0)

    sources[0].emit('theme.changed', { revision: 5 }, 'theme:5')
    expect(events).toEqual([{ kind: 'theme.changed', id: 'theme:5', payload: { revision: 5 } }])

    // Simula queda e reconexão
    sources[0].fail()
    vi.advanceTimersByTime(150)
    expect(sources).toHaveLength(2)
    sources[1].open()
    expect(reconnects).toBe(1)

    handle.stop()
    expect(sources[1].closed).toBe(true)
  })

  it('compartilha uma única conexão entre vários assinantes e só abre após sessão confirmada', () => {
    const sources: FakeEventSource[] = []
    const client = new ApiClient({ fetchImpl: vi.fn<typeof fetch>(), maxAttempts: 1 })
    const factory = (url: string) => {
      const es = new FakeEventSource(url)
      sources.push(es)
      return es as unknown as EventSource
    }

    // Sessão ainda não confirmada (null): não abre conexão
    configureGlobalEventsSession(null)

    const receivedA: GlobalEventMessage[] = []
    const receivedB: GlobalEventMessage[] = []
    const unsubA = subscribeGlobalEvents({
      client,
      onEvent: (ev) => receivedA.push(ev),
      onPollTick: () => {},
      eventSourceFactory: factory,
    })
    const unsubB = subscribeGlobalEvents({
      client,
      onEvent: (ev) => receivedB.push(ev),
      onPollTick: () => {},
      eventSourceFactory: factory,
    })

    expect(sources).toHaveLength(0)

    // Confirma sessão do usuário A -> abre exatamente UMA conexão compartilhada
    configureGlobalEventsSession('user-a')
    expect(sources).toHaveLength(1)

    sources[0].emit('theme.changed', { revision: 2 }, 'theme:2')
    expect(receivedA).toHaveLength(1)
    expect(receivedB).toHaveLength(1)

    // Remove assinante A -> conexão continua aberta para B
    unsubA()
    expect(sources[0].closed).toBe(false)

    // Troca para usuário B -> fecha a antiga e abre nova conexão limpa
    configureGlobalEventsSession('user-b')
    expect(sources[0].closed).toBe(true)
    expect(sources).toHaveLength(2)
    expect(sources[1].closed).toBe(false)

    // Remove último assinante -> fecha conexão
    unsubB()
    expect(sources[1].closed).toBe(true)
  })
})
