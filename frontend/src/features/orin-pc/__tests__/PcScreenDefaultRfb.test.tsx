import { act, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'

class StubWebSocket extends EventTarget {
  static instances: StubWebSocket[] = []
  readonly url: string
  constructor(url: string) {
    super()
    this.url = url
    StubWebSocket.instances.push(this)
  }
  close() {}
}

class MockNoVncRfb extends EventTarget {
  static instances: MockNoVncRfb[] = []
  scaleViewport = false
  resizeSession = false
  focusOnClick = false
  readonly ws: EventTarget

  constructor(_target: HTMLElement, ws: EventTarget) {
    super()
    this.ws = ws
    MockNoVncRfb.instances.push(this)
    ws.addEventListener('close', () => {
      this.dispatchEvent(new CustomEvent('disconnect', { detail: { clean: false } }))
    })
  }

  disconnect() {}
}

vi.mock('@novnc/novnc', () => ({
  default: MockNoVncRfb,
}))

import { PcScreen } from '../PcScreen'

async function flushMicrotasks() {
  await act(async () => {
    await Promise.resolve()
    await Promise.resolve()
    await Promise.resolve()
    await Promise.resolve()
  })
}

describe('PcScreen defaultRfbFactory WebSocket close propagation (A1)', () => {
  const originalWebSocket = globalThis.WebSocket

  beforeEach(() => {
    StubWebSocket.instances = []
    MockNoVncRfb.instances = []
    vi.useFakeTimers()
    Object.defineProperty(globalThis, 'WebSocket', {
      configurable: true,
      writable: true,
      value: StubWebSocket,
    })
  })

  afterEach(() => {
    vi.useRealTimers()
    Object.defineProperty(globalThis, 'WebSocket', {
      configurable: true,
      writable: true,
      value: originalWebSocket,
    })
  })

  it('captures close code 1006 from the real WebSocket wrapper and maps stopped status via GET /v1/orin-pc', async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : (input as Request).url
      if (url.includes('/v1/auth/stream-ticket')) {
        return new Response(
          JSON.stringify({ ticket: 'tk_default_1', purpose: 'ws.orin_pc', expires_at: '2026-12-10T17:00:00Z' }),
          { status: 201, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (url.endsWith('/v1/orin-pc')) {
        return new Response(
          JSON.stringify({
            available: true,
            unavailable_reason: null,
            state: 'stopped',
            install: null,
            error: null,
            provision_version: 1,
            expected_provision_version: 1,
            needs_reprovision: false,
            settings: { resolution: 'fit', context_sharing: true, keep_running_on_exit: true, allow_mirrored_networking: false },
            session: null,
            wsl: { version: '2.6.3.0', networking_mode: 'nat' },
            viewers: 0,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })

    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl })
    render(<PcScreen client={client} />)
    await flushMicrotasks()

    expect(StubWebSocket.instances).toHaveLength(1)
    expect(StubWebSocket.instances[0].url).toContain('/v1/orin-pc/screen?ticket=tk_default_1')

    act(() => {
      const closeEvent = new Event('close')
      Object.defineProperty(closeEvent, 'code', { value: 1006 })
      StubWebSocket.instances[0].dispatchEvent(closeEvent)
    })
    await flushMicrotasks()

    expect(screen.getByTestId('orin-pc-screen')).toHaveAttribute('data-connection-state', 'pc_stopped')
    expect(screen.getByTestId('orin-pc-screen-retry')).toBeInTheDocument()
  })
})
