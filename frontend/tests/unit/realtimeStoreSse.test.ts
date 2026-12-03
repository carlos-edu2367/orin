import { waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import { ExecutionRealtimeStore } from '../../src/features/realtime/realtimeStore'
import { createGlobalEventsClient } from '../../src/features/realtime/globalEventsClient'

class FakeEventSource {
  readonly url: string
  readonly listeners = new Map<string, Set<(ev: MessageEvent) => void>>()
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  closed = false

  constructor(url: string) {
    this.url = url
  }

  open(): void {
    this.onopen?.(new Event('open'))
  }

  addEventListener(type: string, listener: (ev: Event) => void): void {
    const bucket = this.listeners.get(type) ?? new Set()
    bucket.add(listener as (ev: MessageEvent) => void)
    this.listeners.set(type, bucket)
  }

  removeEventListener(type: string, listener: (ev: Event) => void): void {
    this.listeners.get(type)?.delete(listener as (ev: MessageEvent) => void)
  }

  emit(type: string, data: unknown, lastEventId = ''): void {
    const msg = new MessageEvent(type, {
      data: typeof data === 'string' ? data : JSON.stringify(data),
      lastEventId,
    })
    if (type === 'message' && this.onmessage) {
      this.onmessage(msg)
    }
    this.listeners.get(type)?.forEach((fn) => fn(msg))
  }

  fail(): void {
    this.onerror?.(new Event('error'))
  }

  close(): void {
    this.closed = true
  }
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

describe('ExecutionRealtimeStore SSE + PAT fallback (R-72)', () => {
  it('uses EventSource on cookie-authenticated sessions without hitting /read polling', async () => {
    const createdSources: FakeEventSource[] = []
    let readCalls = 0
    const fetchImpl = vi.fn<typeof fetch>(async (input) => {
      const path = String(input)
      if (path === '/v1/executions/exec-sse') {
        return json({
          execution_id: 'exec-sse',
          agent_id: 'agent-1',
          state: 'RUNNING',
          state_version: 1,
          parent_execution_id: null,
          created_at: '2026-12-01T10:00:00.000Z',
          updated_at: '2026-12-01T10:00:00.000Z',
          finished_at: null,
          result: null,
          failure: null,
        })
      }
      if (path === '/v1/events/streams') {
        return json({ stream_id: 'stream-sse', cursor: 'cur-1', stream_binding_digest: 'd', revocation_epoch: 1 }, 201)
      }
      if (path.endsWith('/read')) {
        readCalls += 1
        return json({ events: [], cursor: 'cur-1' })
      }
      throw new Error(`unexpected path: ${path}`)
    })

    const store = new ExecutionRealtimeStore({
      client: new ApiClient({ fetchImpl, maxAttempts: 1 }),
      executionId: 'exec-sse',
      pollDelayMs: 20,
      eventSourceFactory: (url) => {
        const es = new FakeEventSource(url)
        createdSources.push(es)
        return es as unknown as EventSource
      },
    })

    store.start()
    await waitFor(() => expect(createdSources.length).toBe(1))
    expect(createdSources[0].url).toContain('/v1/events/streams/stream-sse?cursor=cur-1')
    expect(readCalls).toBe(0)

    createdSources[0].emit('ExecutionFinished', {
      event_id: 'evt-sse-1',
      event_type: 'ExecutionFinished',
      execution_id: 'exec-sse',
      sequence: 1,
      occurred_at: '2026-12-01T10:00:05.000Z',
      payload: { from_state: 'RUNNING', to_state: 'COMPLETED', state_version: 2 },
    })

    await waitFor(() => expect(store.getSnapshot().executions['exec-sse']?.state).toBe('COMPLETED'))
    expect(readCalls).toBe(0)
    store.stop()
    expect(createdSources[0].closed).toBe(true)
  })

  it('automatically falls back to polling when client carries a custom Authorization Bearer token (PAT)', async () => {
    const createdSources: FakeEventSource[] = []
    let readCalls = 0
    const fetchImpl = vi.fn<typeof fetch>(async (input) => {
      const path = String(input)
      if (path === '/v1/executions/exec-pat') {
        return json({
          execution_id: 'exec-pat',
          agent_id: 'agent-1',
          state: 'RUNNING',
          state_version: 1,
          parent_execution_id: null,
          created_at: '2026-12-01T10:00:00.000Z',
          updated_at: '2026-12-01T10:00:00.000Z',
          finished_at: null,
          result: null,
          failure: null,
        })
      }
      if (path === '/v1/events/streams') {
        return json({ stream_id: 'stream-pat', cursor: 'cur-pat', stream_binding_digest: 'd', revocation_epoch: 1 }, 201)
      }
      if (path === '/v1/events/streams/stream-pat/read') {
        readCalls += 1
        return json({ events: [], cursor: 'cur-pat' })
      }
      throw new Error(`unexpected path: ${path}`)
    })

    const store = new ExecutionRealtimeStore({
      client: new ApiClient({ fetchImpl, bearerToken: 'orin_pat_secret', maxAttempts: 1 }),
      executionId: 'exec-pat',
      pollDelayMs: 20,
      eventSourceFactory: (url) => {
        const es = new FakeEventSource(url)
        createdSources.push(es)
        return es as unknown as EventSource
      },
    })

    store.start()
    await waitFor(() => expect(readCalls).toBeGreaterThanOrEqual(1))
    expect(createdSources.length).toBe(0)
    store.stop()
  })

  it('falls back immediately to polling when the initial SSE connection fails before opening', async () => {
    const createdSources: FakeEventSource[] = []
    let streamOpens = 0
    let readCalls = 0
    const fetchImpl = vi.fn<typeof fetch>(async (input) => {
      const path = String(input)
      if (path === '/v1/executions/exec-nosse') {
        return json({
          execution_id: 'exec-nosse',
          agent_id: 'agent-1',
          state: 'RUNNING',
          state_version: 1,
          parent_execution_id: null,
          created_at: '2026-12-01T10:00:00.000Z',
          updated_at: '2026-12-01T10:00:00.000Z',
          finished_at: null,
          result: null,
          failure: null,
        })
      }
      if (path === '/v1/events/streams') {
        streamOpens += 1
        return json({ stream_id: `stream-${streamOpens}`, cursor: 'cur-1', stream_binding_digest: 'd', revocation_epoch: 1 }, 201)
      }
      if (path.endsWith('/read')) {
        readCalls += 1
        return json({ events: [], cursor: 'cur-1' })
      }
      throw new Error(`unexpected path: ${path}`)
    })

    const store = new ExecutionRealtimeStore({
      client: new ApiClient({ fetchImpl, maxAttempts: 1 }),
      executionId: 'exec-nosse',
      pollDelayMs: 20,
      recoveryDelayMs: 20,
      eventSourceFactory: (url) => {
        const es = new FakeEventSource(url)
        createdSources.push(es)
        return es as unknown as EventSource
      },
    })

    store.start()
    await waitFor(() => expect(createdSources.length).toBe(1))
    createdSources[0].fail()

    await waitFor(() => expect(readCalls).toBeGreaterThanOrEqual(1))
    expect(streamOpens).toBe(1)
    expect(createdSources.length).toBe(1)
    expect(store.getSnapshot().connection).toBe('live')
    store.stop()
  })

  it('recovers via SSE when an already-opened EventSource drops transiently', async () => {
    const createdSources: FakeEventSource[] = []
    let streamOpens = 0
    let readCalls = 0
    const fetchImpl = vi.fn<typeof fetch>(async (input) => {
      const path = String(input)
      if (path === '/v1/executions/exec-drop') {
        return json({
          execution_id: 'exec-drop',
          agent_id: 'agent-1',
          state: 'RUNNING',
          state_version: 1,
          parent_execution_id: null,
          created_at: '2026-12-01T10:00:00.000Z',
          updated_at: '2026-12-01T10:00:00.000Z',
          finished_at: null,
          result: null,
          failure: null,
        })
      }
      if (path === '/v1/events/streams') {
        streamOpens += 1
        return json({ stream_id: `stream-${streamOpens}`, cursor: 'cur-1', stream_binding_digest: 'd', revocation_epoch: 1 }, 201)
      }
      if (path.endsWith('/read')) {
        readCalls += 1
        return json({ events: [], cursor: 'cur-1' })
      }
      throw new Error(`unexpected path: ${path}`)
    })

    const store = new ExecutionRealtimeStore({
      client: new ApiClient({ fetchImpl, maxAttempts: 1 }),
      executionId: 'exec-drop',
      pollDelayMs: 20,
      recoveryDelayMs: 20,
      eventSourceFactory: (url) => {
        const es = new FakeEventSource(url)
        createdSources.push(es)
        return es as unknown as EventSource
      },
    })

    store.start()
    await waitFor(() => expect(createdSources.length).toBe(1))
    createdSources[0].open()
    createdSources[0].fail()

    await waitFor(() => expect(createdSources.length).toBe(2))
    expect(readCalls).toBe(0)
    store.stop()
  })
})

describe('createGlobalEventsClient (R-72)', () => {
  it('connects to /v1/events/global via EventSource in cookie mode and delivers typed events', () => {
    const created: FakeEventSource[] = []
    const received: string[] = []
    const onPollTick = vi.fn()
    const handle = createGlobalEventsClient({
      client: new ApiClient({ maxAttempts: 1 }),
      onEvent: (ev) => received.push(ev.kind),
      onPollTick,
      eventSourceFactory: (url) => {
        const es = new FakeEventSource(url)
        created.push(es)
        return es as unknown as EventSource
      },
    })

    expect(handle.transport).toBe('sse')
    expect(created).toHaveLength(1)
    expect(created[0].url).toBe('/v1/events/global')

    created[0].emit('activity.updated', { activity_id: 42 }, 'act:42')
    created[0].emit('approval.pending', { activity_id: 43 }, 'act:43')
    expect(received).toEqual(['activity.updated', 'approval.pending'])

    handle.stop()
    expect(created[0].closed).toBe(true)
  })

  it('uses polling transport directly when client has bearerToken (PAT)', () => {
    const created: FakeEventSource[] = []
    const handle = createGlobalEventsClient({
      client: new ApiClient({ bearerToken: 'pat-token', maxAttempts: 1 }),
      onEvent: vi.fn(),
      onPollTick: vi.fn(),
      pollIntervalMs: 100,
      eventSourceFactory: (url) => {
        const es = new FakeEventSource(url)
        created.push(es)
        return es as unknown as EventSource
      },
    })

    expect(handle.transport).toBe('polling')
    expect(created).toHaveLength(0)
    handle.stop()
  })
})
