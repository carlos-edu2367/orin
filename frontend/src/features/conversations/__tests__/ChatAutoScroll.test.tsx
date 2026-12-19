import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { I18nProvider } from '../../../i18n'
import { ConversationPane } from '../ConversationPane'
import {
  attachUserScrollIntentListeners,
  createScrollGuardState,
  evaluateScrollEvent,
} from '../chatAutoScroll'

function makeConversationFetch() {
  return vi.fn<typeof fetch>(async (input) => {
    const url = typeof input === 'string' ? input : String(input)
    if (url.includes('/events?')) {
      const body = new ReadableStream<Uint8Array>({ start() {} })
      return new Response(body, { headers: { 'Content-Type': 'text/event-stream' } })
    }
    if (url.includes('/v1/conversations/conv-scroll')) {
      if (url.endsWith('/agent-runs')) {
        return new Response(JSON.stringify({ conversation_id: 'conv-scroll', runs: [] }), {
          headers: { 'Content-Type': 'application/json' },
        })
      }
      if (url.endsWith('/overview')) {
        return new Response(
          JSON.stringify({
            conversation_id: 'conv-scroll',
            title: 'Teste auto-scroll',
            state: 'running',
            provider: 'openai',
            model_id: 'gpt-test',
            agents: [],
            tools: [],
            messages: [],
            errors: [],
            turns: [],
            activity_count: 0,
            duration_seconds: null,
          }),
          { headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (url.endsWith('/queue')) {
        return new Response(JSON.stringify({ items: [] }), {
          headers: { 'Content-Type': 'application/json' },
        })
      }
      if (url.endsWith('/permissions')) {
        return new Response(JSON.stringify({ grants: [] }), {
          headers: { 'Content-Type': 'application/json' },
        })
      }
      return new Response(
        JSON.stringify({
          conversation_id: 'conv-scroll',
          title: 'Teste auto-scroll',
          mode: 'code',
          state: 'running',
          provider: 'openai',
          model_id: 'gpt-test',
          project_id: null,
          messages: [
            {
              message_id: 'm-1',
              role: 'assistant',
              content: 'Transmitindo resposta longa…',
              status: 'streaming',
              retryable: false,
            },
          ],
          activities: [],
          turns: [
            {
              turn_id: 't-1',
              state: 'running',
              created_at: '2026-12-19T10:00:00Z',
              started_at: '2026-12-19T10:00:00Z',
              finished_at: null,
              scheduled_by_schedule_id: null,
              code_mode: 'code',
            },
          ],
        }),
        { headers: { 'Content-Type': 'application/json' } },
      )
    }
    if (url.endsWith('/v1/conversations')) {
      return new Response(JSON.stringify({ items: [] }), {
        headers: { 'Content-Type': 'application/json' },
      })
    }
    if (url.endsWith('/v1/projects/sidebar')) {
      return new Response(JSON.stringify({ items: [] }), {
        headers: { 'Content-Type': 'application/json' },
      })
    }
    return new Response(JSON.stringify({}), {
      headers: { 'Content-Type': 'application/json' },
    })
  })
}

describe('chatAutoScroll guard & ConversationPane integration', () => {
  afterEach(() => {
    cleanup()
  })

  it('never unpins on content growth or content-visibility layout shift without upward user intent', () => {
    const guard = createScrollGuardState(600, 1000)

    // Streaming grows scrollHeight from 1000 -> 1500 while scrollTop stays at 600
    const afterGrowth = evaluateScrollEvent(
      guard,
      true,
      { scrollTop: 600, scrollHeight: 1500, clientHeight: 400 },
      1000,
    )
    expect(afterGrowth.nextPinned).toBe(true)
    expect(afterGrowth.shouldReanchorToBottom).toBe(true)

    // Browser adjusts scrollTop slightly upward (1100 -> 1040) when an earlier block changes height
    guard.lastScrollTop = 1100
    guard.lastScrollHeight = 1500
    const afterLayoutShift = evaluateScrollEvent(
      guard,
      true,
      { scrollTop: 1040, scrollHeight: 1720, clientHeight: 400 },
      1100,
    )
    expect(afterLayoutShift.nextPinned).toBe(true)
    expect(afterLayoutShift.shouldReanchorToBottom).toBe(true)
  })

  it('unpins immediately when user scrolls up via wheel/PageUp/scrollbar even while content grows, and repins at bottom', () => {
    const el = document.createElement('div')
    Object.defineProperties(el, {
      scrollTop: { configurable: true, writable: true, value: 600 },
      scrollHeight: { configurable: true, writable: true, value: 1000 },
      clientHeight: { configurable: true, value: 400 },
    })
    const guard = createScrollGuardState(600, 1000)
    let now = 1000
    const detach = attachUserScrollIntentListeners(el, guard, () => now)

    try {
      // User rolls wheel upward while content also grows
      fireEvent.wheel(el, { deltaY: -120 })
      const upResult = evaluateScrollEvent(
        guard,
        true,
        { scrollTop: 480, scrollHeight: 1200, clientHeight: 400 },
        now + 50,
      )
      expect(upResult.nextPinned).toBe(false)
      expect(upResult.shouldReanchorToBottom).toBe(false)

      // User scrolls back down near bottom -> repins smoothly
      now += 200
      fireEvent.wheel(el, { deltaY: 200 })
      const downResult = evaluateScrollEvent(
        guard,
        false,
        { scrollTop: 780, scrollHeight: 1200, clientHeight: 400 },
        now + 20,
      )
      expect(downResult.nextPinned).toBe(true)

      // Keyboard PageUp outside inputs also signals upward user intent
      now += 1000
      fireEvent.keyDown(window, { key: 'PageUp' })
      const keyUpResult = evaluateScrollEvent(
        guard,
        true,
        { scrollTop: 300, scrollHeight: 1400, clientHeight: 400 },
        now + 30,
      )
      expect(keyUpResult.nextPinned).toBe(false)
    } finally {
      detach()
    }
  })

  it('keeps ConversationPane pinned on content growth and unpins when user wheels up', async () => {
    const fetchImpl = makeConversationFetch()
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:49200', fetchImpl })

    const { container } = render(
      <I18nProvider initialLocale="pt-BR">
        <MemoryRouter>
          <ConversationPane conversationId="conv-scroll" client={client} variant="page" />
        </MemoryRouter>
      </I18nProvider>,
    )

    await screen.findByText('Transmitindo resposta longa…')
    const scrollEl = container.querySelector('.chat__scroll') as HTMLDivElement
    expect(scrollEl).toBeTruthy()

    let currentScrollHeight = 1000
    let currentScrollTop = 600
    Object.defineProperties(scrollEl, {
      clientHeight: { configurable: true, value: 400 },
      scrollHeight: {
        configurable: true,
        get: () => currentScrollHeight,
        set: (v: number) => {
          currentScrollHeight = v
        },
      },
      scrollTop: {
        configurable: true,
        get: () => currentScrollTop,
        set: (v: number) => {
          currentScrollTop = v
        },
      },
    })

    // Sync baseline at bottom
    fireEvent.scroll(scrollEl)
    expect(currentScrollTop).toBe(600)

    // Content grows from 1000 to 1800 without user scrolling up -> stays pinned and re-anchors
    currentScrollHeight = 1800
    fireEvent.scroll(scrollEl)
    expect(currentScrollTop).toBe(1800)

    // Now user actively scrolls upward via wheel -> unpins and preserves reading offset
    fireEvent.wheel(scrollEl, { deltaY: -100 })
    currentScrollTop = 900
    fireEvent.scroll(scrollEl)
    expect(currentScrollTop).toBe(900)
  })
})
