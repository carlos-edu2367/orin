import { describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { BrowserLiveView } from '../BrowserLiveView'
import type { ApiClient } from '../../../api/client'

class MockWebSocket {
  readyState = 1
  sent: string[] = []
  onopen: (() => void) | null = null
  onclose: (() => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null

  send(data: string) {
    this.sent.push(data)
  }

  close() {
    this.readyState = 3
  }

  emit(payload: unknown) {
    this.onmessage?.({ data: JSON.stringify(payload) } as MessageEvent)
  }
}

function makeClient() {
  return {
    request: vi.fn(async ({ path, parse }: { path: string; parse: (v: unknown) => unknown }) => {
      if (path.endsWith('/browser/control')) {
        return parse({
          conversation_id: 'conv-1',
          holder: 'agent',
          active_request: null,
          session: { conversation_id: 'conv-1', status: 'active', latest_snapshot_id: 'snap_1' },
        })
      }
      if (path.endsWith('/take')) {
        return parse({ holder: 'human', request: { request_id: 'bhr_1', conversation_id: 'conv-1', kind: 'help', status: 'human', reason: 'Manual' } })
      }
      if (path.endsWith('/release')) {
        return parse({ holder: 'agent', request: null })
      }
      return parse({})
    }),
  } as unknown as ApiClient
}

describe('BrowserLiveView', () => {
  it('blocks canvas input until human takes control and shows pause banner during secret entry', async () => {
    const ws = new MockWebSocket()
    const client = makeClient()

    render(
      <BrowserLiveView
        conversationId="conv-1"
        client={client}
        webSocketFactory={() => ws as unknown as WebSocket}
      />,
    )

    const canvas = screen.getByTestId('browser-live-canvas')
    // Click while agent holds control -> nothing sent
    fireEvent.click(canvas, { clientX: 50, clientY: 60 })
    expect(ws.sent).toHaveLength(0)

    // Take control -> canvas clicks forward mouse events
    await act(async () => {
      fireEvent.click(screen.getByTestId('browser-take-control-btn'))
    })
    expect(screen.getByTestId('browser-live-holder').textContent).toContain('Você')

    fireEvent.click(canvas, { clientX: 40, clientY: 80 })
    expect(ws.sent.length).toBeGreaterThanOrEqual(2)
    expect(JSON.parse(ws.sent[0])).toMatchObject({ type: 'mouse', eventType: 'mousePressed' })

    // Secret pause event pauses screencast and suppresses further input
    const sentBeforePause = ws.sent.length
    act(() => {
      ws.emit({ type: 'screencast_paused', reason: 'secret_entry' })
    })
    expect(screen.getByTestId('browser-screencast-paused')).toBeTruthy()
    fireEvent.click(canvas, { clientX: 10, clientY: 10 })
    expect(ws.sent.length).toBe(sentBeforePause)
  })
})
