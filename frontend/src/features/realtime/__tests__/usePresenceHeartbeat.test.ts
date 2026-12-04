import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import {
  PRESENCE_CLIENT_ID_STORAGE_KEY,
  PRESENCE_HEARTBEAT_INTERVAL_MS,
  usePresenceHeartbeat,
} from '../usePresenceHeartbeat'

function setDocumentVisibility(state: 'visible' | 'hidden') {
  Object.defineProperty(document, 'visibilityState', {
    configurable: true,
    value: state,
  })
}

describe('usePresenceHeartbeat', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    window.sessionStorage.clear()
    setDocumentVisibility('visible')
    vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    delete (window as { orinDesktop?: unknown }).orinDesktop
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
    window.sessionStorage.clear()
    delete (window as { orinDesktop?: unknown }).orinDesktop
  })

  it('sends focused heartbeat immediately and every 30s with stable client_id while visible and focused', async () => {
    const payloads: Array<Record<string, unknown>> = []
    const fetchImpl = vi.fn<typeof fetch>(async (_input, init) => {
      payloads.push(JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>)
      return new Response(JSON.stringify({ presence: { ok: true } }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    const { unmount } = renderHook(() =>
      usePresenceHeartbeat({
        client,
        activeConversationId: 'conv-42',
      }),
    )

    expect(payloads).toHaveLength(1)
    expect(payloads[0]).toMatchObject({
      surface: 'web',
      window_focused: true,
      active_conversation_id: 'conv-42',
    })
    const storedClientId = window.sessionStorage.getItem(PRESENCE_CLIENT_ID_STORAGE_KEY)
    expect(storedClientId).toBeTruthy()
    expect(payloads[0].client_id).toBe(storedClientId)

    await act(async () => {
      vi.advanceTimersByTime(PRESENCE_HEARTBEAT_INTERVAL_MS)
    })
    expect(payloads).toHaveLength(2)
    expect(payloads[1]).toMatchObject({
      surface: 'web',
      client_id: storedClientId,
      window_focused: true,
      active_conversation_id: 'conv-42',
    })

    await act(async () => {
      vi.advanceTimersByTime(PRESENCE_HEARTBEAT_INTERVAL_MS)
    })
    expect(payloads).toHaveLength(3)

    unmount()
  })

  it('sends a single window_focused=false pulse on blur/hidden, stops polling, and resumes on focus/visible', async () => {
    const payloads: Array<Record<string, unknown>> = []
    const fetchImpl = vi.fn<typeof fetch>(async (_input, init) => {
      payloads.push(JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>)
      return new Response(JSON.stringify({ presence: { ok: true } }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    const { unmount } = renderHook(() => usePresenceHeartbeat({ client }))
    expect(payloads).toHaveLength(1)
    expect(payloads[0].window_focused).toBe(true)

    // Blur -> sends single window_focused=false pulse and stops polling
    act(() => {
      window.dispatchEvent(new Event('blur'))
    })
    expect(payloads).toHaveLength(2)
    expect(payloads[1].window_focused).toBe(false)

    // Becoming hidden immediately after blur does not spam a duplicate false pulse
    act(() => {
      setDocumentVisibility('hidden')
      document.dispatchEvent(new Event('visibilitychange'))
    })
    expect(payloads).toHaveLength(2)

    // Advance 90s while hidden/blurred -> zero polling heartbeats sent
    await act(async () => {
      vi.advanceTimersByTime(PRESENCE_HEARTBEAT_INTERVAL_MS * 3)
    })
    expect(payloads).toHaveLength(2)

    // Return to visible + focused -> immediately sends true and resumes 30s polling
    act(() => {
      setDocumentVisibility('visible')
      document.dispatchEvent(new Event('visibilitychange'))
      window.dispatchEvent(new Event('focus'))
    })
    expect(payloads).toHaveLength(3)
    expect(payloads[2].window_focused).toBe(true)

    await act(async () => {
      vi.advanceTimersByTime(PRESENCE_HEARTBEAT_INTERVAL_MS)
    })
    expect(payloads).toHaveLength(4)
    expect(payloads[3].window_focused).toBe(true)

    unmount()
  })

  it('detects desktop surface and silently ignores network/401/404 errors', async () => {
    ;(window as { orinDesktop?: { isDesktop?: boolean } }).orinDesktop = { isDesktop: true }
    const consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    const consoleWarnSpy = vi.spyOn(console, 'warn').mockImplementation(() => undefined)

    const payloads: Array<Record<string, unknown>> = []
    const fetchImpl = vi.fn<typeof fetch>(async (_input, init) => {
      payloads.push(JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>)
      return new Response(JSON.stringify({ detail: 'Unauthorized' }), {
        status: 401,
        headers: { 'Content-Type': 'application/json' },
      })
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    const { unmount } = renderHook(() => usePresenceHeartbeat({ client }))

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(payloads).toHaveLength(1)
    expect(payloads[0].surface).toBe('desktop')
    expect(consoleErrorSpy).not.toHaveBeenCalled()
    expect(consoleWarnSpy).not.toHaveBeenCalled()

    unmount()
  })
})
