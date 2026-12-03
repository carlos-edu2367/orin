import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ChatPage } from '../ChatPage'

function makeActivity(
  convId: string,
  sequence: number,
  type: string,
  summary: string,
  payload: Record<string, unknown> = {},
) {
  return {
    event_id: `activity:turn-1:${sequence}`,
    event_type: type,
    sequence,
    summary,
    payload,
    occurred_at: '2026-12-02T17:00:00+00:00',
    turn_id: 'turn-1',
    execution_id: 'exe-1',
    agent_id: `agent:${convId}:main`,
    parent_agent_id: null,
    cursor: `a.${sequence}`,
  }
}

class FakeWebSocket {
  static OPEN = 1
  readyState = 1
  onopen: (() => void) | null = null
  onmessage: ((ev: { data: string }) => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null
  send = vi.fn()
  close = vi.fn()
}

describe('ChatPage — R2-B03 BrowserHandoffCard "Abrir navegador na Bancada" in Chat and Code modes', () => {
  const originalFetch = globalThis.fetch
  const originalWebSocket = globalThis.WebSocket

  beforeEach(() => {
    vi.restoreAllMocks()
    ;(globalThis as unknown as { WebSocket: unknown }).WebSocket = FakeWebSocket
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
    ;(globalThis as unknown as { WebSocket: unknown }).WebSocket = originalWebSocket
  })

  function setupHarness(mode: 'chat' | 'code', convId: string, handoffEnabled = true) {
    let pushSse: ((chunk: string) => void) | null = null
    const encoder = new TextEncoder()

    globalThis.fetch = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : String(input)
      if (url.endsWith('/v1/code-mode/settings')) {
        return new Response(
          JSON.stringify({
            autonomy: 'approval_required',
            system_notifications: false,
            monitoring_enabled: false,
          }),
          { headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (url.includes('/v1/settings/effective')) {
        return new Response(
          JSON.stringify({
            project_root: null,
            trusted: false,
            values: handoffEnabled ? { browser: { humanHandoff: { enabled: true } } } : {},
            provenance: {},
            layers: [],
            files: {},
            writable: { user: null, project: null, local: null },
            permissions: { allow: [], ask: [], deny: [], additionalDirectories: [] },
            errors: [],
            untrusted_ignored: [],
          }),
          { headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (url.includes('/events?')) {
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            pushSse = (chunk: string) => controller.enqueue(encoder.encode(chunk))
            controller.enqueue(encoder.encode('event: heartbeat\ndata: {"cursor":"a.2"}\n\n'))
          },
        })
        return new Response(stream, {
          headers: { 'Content-Type': 'text/event-stream' },
        })
      }
      if (url.endsWith(`/v1/conversations/${convId}/queue`)) {
        return new Response(JSON.stringify({ items: [] }), {
          headers: { 'Content-Type': 'application/json' },
        })
      }
      if (url.endsWith('/v1/projects/sidebar')) {
        return new Response(JSON.stringify({ items: [] }), {
          headers: { 'Content-Type': 'application/json' },
        })
      }
      if (url.endsWith('/v1/conversations')) {
        return new Response(
          JSON.stringify({
            items: [{ conversation_id: convId, title: `Conv ${mode}`, state: 'running' }],
          }),
          { headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (url.includes(`/v1/conversations/${convId}`)) {
        return new Response(
          JSON.stringify({
            conversation_id: convId,
            title: `Conv ${mode}`,
            state: 'running',
            mode,
            provider: 'openai',
            model_id: 'gpt-5',
            has_older_messages: false,
            oldest_message_sequence: null,
            has_older_activities: false,
            oldest_activity_id: null,
            turns: [
              {
                turn_id: 'turn-1',
                state: 'running',
                created_at: '2026-12-02T17:00:00+00:00',
                started_at: '2026-12-02T17:00:01+00:00',
                finished_at: null,
              },
            ],
            messages: [
              {
                message_id: 'm1',
                role: 'user',
                content: 'Entre no portal e faça login',
                sequence: 1,
                status: 'complete',
                turn_id: 'turn-1',
                created_at: '2026-12-02T17:00:00+00:00',
              },
              {
                message_id: 'm2',
                role: 'assistant',
                content: '',
                sequence: 2,
                status: 'streaming',
                turn_id: 'turn-1',
                created_at: '2026-12-02T17:00:01+00:00',
              },
            ],
            activities: [
              makeActivity(convId, 1, 'browser.handoff.requested', 'Resolva o CAPTCHA', {
                state: 'waiting_browser_handoff',
                tool_name: 'browser_request_help',
                invocation_id: 'inv-handoff-1',
                waiting_human_handoff: true,
                handoff_request_id: 'req-handoff-1',
                handoff_kind: 'help',
                reason: 'Resolva o CAPTCHA no portal',
                tool_payload: {
                  waiting_human_handoff: true,
                  handoff_request_id: 'req-handoff-1',
                  handoff_kind: 'help',
                  reason: 'Resolva o CAPTCHA no portal',
                },
              }),
            ],
            activity_cursor: 'a.1',
            workspace: {
              kind: 'managed',
              path: null,
              folder_name: null,
              scope: mode,
              project_name: null,
            },
          }),
          { headers: { 'Content-Type': 'application/json' } },
        )
      }
      return new Response(JSON.stringify({}), {
        headers: { 'Content-Type': 'application/json' },
      })
    })

    return {
      emitResolved() {
        // Real backend session.py:2259 tool.finished shape: browser_handoff at top, no synthetic tool_payload.
        const ev = makeActivity(convId, 2, 'tool.finished', 'Pessoa devolveu o controle do navegador', {
          tool_name: 'browser_request_help',
          invocation_id: 'inv-handoff-1',
          status: 'succeeded',
          waiting_human_handoff: false,
          handoff_request_id: 'req-handoff-1',
          handoff_kind: 'help',
          handoff_status: 'released',
          reason: 'Resolva o CAPTCHA no portal',
          browser_handoff: {
            handoff_request_id: 'req-handoff-1',
            kind: 'help',
            status: 'released',
            waiting_human_handoff: false,
            resolved: true,
            reason: 'Resolva o CAPTCHA no portal',
          },
        })
        pushSse?.(`event: activity\ndata: ${JSON.stringify(ev)}\n\n`)
      },
    }
  }

  it('in Chat mode, opens CodeWorkbenchPanel restricted to the Navegador tab while handoff is pending and closes it once resolved', async () => {
    const user = userEvent.setup()
    const convId = 'chat_r2_b03_chat'
    const harness = setupHarness('chat', convId)

    render(
      <MemoryRouter initialEntries={[`/chats/${convId}`]}>
        <Routes>
          <Route path="/chats/:conversationId" element={<ChatPage />} />
        </Routes>
      </MemoryRouter>,
    )

    const openBtn = await screen.findByRole('button', { name: /Abrir Navegador na Bancada/i })
    expect(screen.queryByTestId('code-workbench-panel')).toBeNull()

    await user.click(openBtn)

    await waitFor(() => {
      expect(screen.getByTestId('code-workbench-panel')).toBeInTheDocument()
    })
    expect(screen.getByTestId('workbench-tab-browser')).toHaveAttribute('aria-selected', 'true')
    expect(screen.queryByTestId('workbench-tab-preview')).toBeNull()
    expect(screen.queryByTestId('workbench-tab-files')).toBeNull()
    expect(screen.queryByTestId('workbench-tab-terminal')).toBeNull()

    harness.emitResolved()

    await waitFor(() => {
      expect(screen.queryByTestId('code-workbench-panel')).toBeNull()
    })
    await waitFor(() => {
      expect(screen.getByTestId('browser-handoff-resolved')).toBeInTheDocument()
    })
  })

  it('in Code mode, opens CodeWorkbenchPanel on Navegador keeping all workbench tabs and staying open after resolution', async () => {
    const user = userEvent.setup()
    const convId = 'chat_r2_b03_code'
    const harness = setupHarness('code', convId)

    render(
      <MemoryRouter initialEntries={[`/chats/${convId}`]}>
        <Routes>
          <Route path="/chats/:conversationId" element={<ChatPage />} />
        </Routes>
      </MemoryRouter>,
    )

    const openBtn = await screen.findByRole('button', { name: /Abrir Navegador na Bancada/i })
    await user.click(openBtn)

    await waitFor(() => {
      expect(screen.getByTestId('code-workbench-panel')).toBeInTheDocument()
    })
    expect(screen.getByTestId('workbench-tab-browser')).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByTestId('workbench-tab-preview')).toBeInTheDocument()
    expect(screen.getByTestId('workbench-tab-files')).toBeInTheDocument()
    expect(screen.getByTestId('workbench-tab-terminal')).toBeInTheDocument()

    harness.emitResolved()

    await waitFor(() => {
      expect(screen.getByTestId('code-workbench-panel')).toBeInTheDocument()
    })
    expect(screen.getByTestId('workbench-tab-browser')).toHaveAttribute('aria-selected', 'true')
  })

  it('hides BrowserHandoffCard and Navegador tab by default when browser.humanHandoff.enabled is false', async () => {
    const user = userEvent.setup()
    const convId = 'chat_r4_flag_off'
    setupHarness('code', convId, false)

    render(
      <MemoryRouter initialEntries={[`/chats/${convId}`]}>
        <Routes>
          <Route path="/chats/:conversationId" element={<ChatPage />} />
        </Routes>
      </MemoryRouter>,
    )

    await waitFor(() => {
      expect(screen.getByText('Entre no portal e faça login')).toBeInTheDocument()
    })
    expect(screen.queryByTestId('browser-handoff-card')).toBeNull()
    expect(screen.queryByRole('button', { name: /Abrir Navegador na Bancada/i })).toBeNull()

    // Open Bancada in Code mode: Preview, Files and Terminal are present, but Navegador is hidden!
    await user.click(screen.getByTestId('code-workbench-toggle'))
    await waitFor(() => {
      expect(screen.getByTestId('code-workbench-panel')).toBeInTheDocument()
    })
    expect(screen.getByTestId('workbench-tab-preview')).toBeInTheDocument()
    expect(screen.getByTestId('workbench-tab-files')).toBeInTheDocument()
    expect(screen.getByTestId('workbench-tab-terminal')).toBeInTheDocument()
    expect(screen.queryByTestId('workbench-tab-browser')).toBeNull()
  })
})
