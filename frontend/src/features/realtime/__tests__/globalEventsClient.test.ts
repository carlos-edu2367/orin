import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { ApiClient } from '../../../api/client'
import { createGlobalEventsClient } from '../globalEventsClient'

type Visibility = 'visible' | 'hidden'

let visibility: Visibility = 'visible'

function setVisibility(next: Visibility) {
  visibility = next
  document.dispatchEvent(new Event('visibilitychange'))
}

// Token Bearer: sem EventSource, o cliente vai direto para o fallback de polling.
const bearerClient = {
  hasCustomAuthHeader: () => true,
  resolveUrl: (path: string) => path,
} as unknown as ApiClient

describe('createGlobalEventsClient — fallback de polling', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    visibility = 'visible'
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => visibility })
  })

  afterEach(() => {
    vi.useRealTimers()
    Reflect.deleteProperty(document, 'visibilityState')
  })

  it('continua o polling com a janela oculta (aprovação pendente com o app na bandeja)', () => {
    const onPollTick = vi.fn()
    const handle = createGlobalEventsClient({ client: bearerClient, onEvent: vi.fn(), onPollTick, pollIntervalMs: 1_000 })
    expect(handle.transport).toBe('polling')

    setVisibility('hidden')
    vi.advanceTimersByTime(3_000)
    expect(onPollTick).toHaveBeenCalledTimes(3)
    handle.stop()
  })

  it('roda um tick na hora ao voltar a ficar visível', () => {
    const onPollTick = vi.fn()
    const handle = createGlobalEventsClient({ client: bearerClient, onEvent: vi.fn(), onPollTick, pollIntervalMs: 12_000 })

    setVisibility('hidden')
    vi.advanceTimersByTime(5_000)
    expect(onPollTick).not.toHaveBeenCalled()
    setVisibility('visible')
    expect(onPollTick).toHaveBeenCalledTimes(1)
    handle.stop()
  })

  it('stop remove o intervalo e o listener de visibilidade', () => {
    const onPollTick = vi.fn()
    const handle = createGlobalEventsClient({ client: bearerClient, onEvent: vi.fn(), onPollTick, pollIntervalMs: 1_000 })
    handle.stop()
    setVisibility('hidden')
    setVisibility('visible')
    vi.advanceTimersByTime(5_000)
    expect(onPollTick).not.toHaveBeenCalled()
  })

  it('com SSE ativo, voltar a ficar visível não dispara polling', () => {
    const onPollTick = vi.fn()
    const fakeSource = { addEventListener: vi.fn(), close: vi.fn(), onerror: null } as unknown as EventSource
    const handle = createGlobalEventsClient({
      client: { hasCustomAuthHeader: () => false, resolveUrl: (path: string) => path } as unknown as ApiClient,
      onEvent: vi.fn(),
      onPollTick,
      pollIntervalMs: 1_000,
      eventSourceFactory: () => fakeSource,
    })
    expect(handle.transport).toBe('sse')
    setVisibility('hidden')
    setVisibility('visible')
    vi.advanceTimersByTime(5_000)
    expect(onPollTick).not.toHaveBeenCalled()
    handle.stop()
  })
})
