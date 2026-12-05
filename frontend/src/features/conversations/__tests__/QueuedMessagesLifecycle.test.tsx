import agentosCss from '../../../styles/agentos.css?raw'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ThemeProvider } from '../../../app/ThemeContext'
import { ChatPage } from '../ChatPage'

const CONVERSATION_ID = 'chat-queue-lifecycle'
const TURN_ID = 'turn-live-1'

type ActivityRecord = {
  id: number
  cursor: string
  event_id: string
  sequence: number
  turn_id: string
  agent_id: string
  agent_name: string
  parent_agent_id: null
  kind: string
  event_type: string
  state: string
  summary: string
  payload: Record<string, unknown>
  created_at: string
}

type QueueRecord = {
  queue_id: string
  content: string
  created_at: string
  attachments?: Array<{ path: string; original_name: string; media_type: string; kind: string; bytes: number }>
}

function makeActivity(
  sequence: number,
  eventType: string,
  summary: string,
  payload: Record<string, unknown> = {},
): ActivityRecord {
  return {
    id: sequence,
    cursor: `a.${sequence}`,
    event_id: `act-${sequence}`,
    sequence,
    turn_id: TURN_ID,
    agent_id: `agent:${CONVERSATION_ID}:main`,
    agent_name: 'Orin',
    parent_agent_id: null,
    kind: eventType.startsWith('tool.') ? 'tool' : 'lifecycle',
    event_type: eventType,
    state: 'running',
    summary,
    payload,
    created_at: `2026-12-04T15:00:0${Math.min(sequence, 9)}+00:00`,
  }
}

function renderChat() {
  return render(
    <ThemeProvider>
      <MemoryRouter initialEntries={[`/chats/${CONVERSATION_ID}`]}>
        <Routes>
          <Route path="/chats/:conversationId" element={<ChatPage />} />
        </Routes>
      </MemoryRouter>
    </ThemeProvider>,
  )
}

describe('Queued messages lifecycle: UI alignment, live eviction, normal user bubble, and attachments', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    localStorage.clear()
    document.head.innerHTML = '<meta name="agentos-auth-mode" content="loopback">'
    if (!('createObjectURL' in URL)) {
      Object.assign(URL, { createObjectURL: () => 'blob:mock', revokeObjectURL: () => undefined })
    }
  })

  afterEach(() => {
    cleanup()
    globalThis.fetch = originalFetch
    localStorage.clear()
    vi.restoreAllMocks()
  })

  it('queues text+attachment via queue-send button, renders no duplicate SteeringQueueBanner, evicts immediately when agent reads it mid-turn, and shows it as a normal user bubble with attachment', async () => {
    let turnState = 'running'
    const activities: ActivityRecord[] = [
      makeActivity(1, 'turn.started', 'Executando turno', { state: 'running' }),
      makeActivity(2, 'tool.finished', 'Leu arquivo', { tool_name: 'read_file', path: 'README.md' }),
    ]
    let queueItems: QueueRecord[] = []
    let pushSse: ((event: ActivityRecord) => void) | null = null
    const queuePostBodies: Array<Record<string, unknown>> = []

    globalThis.fetch = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : (input as Request).url
      const method = (init?.method ?? 'GET').toUpperCase()
      const pathname = new URL(url, 'http://localhost').pathname

      if (pathname === `/v1/conversations/${CONVERSATION_ID}` && method === 'GET') {
        return new Response(
          JSON.stringify({
            conversation_id: CONVERSATION_ID,
            title: 'Fila com anexos',
            state: turnState,
            mode: 'code',
            permission_mode: 'accept_edits',
            provider: 'openai',
            model_id: 'gpt-5',
            messages: [
              { message_id: 'msg-u1', turn_id: TURN_ID, role: 'user', content: 'Inicie a tarefa', status: 'completed', retryable: false, attachments: [] },
              { message_id: 'msg-a1', turn_id: TURN_ID, role: 'assistant', content: '', status: turnState === 'running' ? 'streaming' : 'completed', retryable: false, attachments: [] },
            ],
            turns: [
              { turn_id: TURN_ID, state: turnState, created_at: '2026-12-04T15:00:00+00:00', started_at: '2026-12-04T15:00:00+00:00', finished_at: null, scheduled_by_schedule_id: null, code_mode: 'code' },
            ],
            activities,
            activity_cursor: `a.${activities.length}`,
            workspace: { path: '/repo', managed: false, exists: true },
            context_usage: null,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }

      if (pathname === `/v1/conversations/${CONVERSATION_ID}/events` && method === 'GET') {
        const encoder = new TextEncoder()
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            pushSse = (ev: ActivityRecord) => {
              controller.enqueue(encoder.encode(`id: ${ev.cursor}\nevent: ${ev.event_type}\ndata: ${JSON.stringify(ev)}\n\n`))
            }
          },
        })
        return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
      }

      if (pathname === '/v1/uploads' && method === 'POST') {
        return new Response(
          JSON.stringify({ upload_id: 'up-img-1', filename: 'erro-fila.png', kind: 'image', media_type: 'image/png', bytes: 512 }),
          { status: 201, headers: { 'Content-Type': 'application/json' } },
        )
      }

      if (pathname === `/v1/conversations/${CONVERSATION_ID}/queue` && method === 'GET') {
        return new Response(JSON.stringify({ items: queueItems }), { status: 200, headers: { 'Content-Type': 'application/json' } })
      }

      if (pathname === `/v1/conversations/${CONVERSATION_ID}/queue` && method === 'POST') {
        const parsed = JSON.parse(String(init?.body ?? '{}')) as { message?: string; attachments?: string[] }
        queuePostBodies.push(parsed)
        const promotedAttachments = (parsed.attachments ?? []).map((id) => ({
          path: `.orin/uploads/erro-fila.png`,
          original_name: 'erro-fila.png',
          media_type: 'image/png',
          kind: 'image',
          bytes: 512,
          upload_id: id,
        }))
        const created: QueueRecord = {
          queue_id: 'q-live-1',
          content: parsed.message ?? '',
          created_at: '2026-12-04T15:00:03+00:00',
          attachments: promotedAttachments.map(({ path, original_name, media_type, kind, bytes }) => ({
            path, original_name, media_type, kind, bytes,
          })),
        }
        queueItems = [...queueItems, created]
        return new Response(
          JSON.stringify({ queued: true, queue_id: created.queue_id, state: 'pending', content: created.content, attachments: created.attachments }),
          { status: 201, headers: { 'Content-Type': 'application/json' } },
        )
      }

      if (pathname === '/v1/conversations' && method === 'GET') {
        return new Response(JSON.stringify({ items: [] }), { status: 200, headers: { 'Content-Type': 'application/json' } })
      }

      if (pathname.endsWith('/settings') || pathname.includes('/code-mode/settings')) {
        return new Response(JSON.stringify({ autonomy: 'code_autonomy', system_notifications: false }), { status: 200, headers: { 'Content-Type': 'application/json' } })
      }

      return new Response(JSON.stringify({ items: [] }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    })

    renderChat()

    // Wait for running chat composer
    const textarea = (await screen.findByRole('textbox', { name: 'Mensagem' })) as HTMLTextAreaElement
    await waitFor(() => expect(screen.getByRole('button', { name: 'Parar execução' })).toBeInTheDocument())

    // Attach an image while the turn is running
    const fileInput = document.body.querySelector('input[type="file"]') as HTMLInputElement
    fireEvent.change(fileInput, {
      target: { files: [new File(['pngdata'], 'erro-fila.png', { type: 'image/png' })] },
    })
    await waitFor(() => expect(screen.getByText('erro-fila.png')).toBeInTheDocument())

    // Type text and click the new queue-send button next to Stop
    fireEvent.change(textarea, { target: { value: 'Veja este print da fila quebrada' } })
    const queueSendBtn = await screen.findByTestId('composer-queue-send')
    fireEvent.click(queueSendBtn)

    await waitFor(() => expect(queuePostBodies).toHaveLength(1))
    expect(queuePostBodies[0]).toEqual({
      message: 'Veja este print da fila quebrada',
      attachments: ['up-img-1'],
    })

    // QueuePanel shows the item + attachment chip, and SteeringQueueBanner is NOT duplicated
    const queueBar = await screen.findByTestId('compact-queue-bar')
    expect(queueBar).toHaveTextContent('Veja este print da fila quebrada')
    expect(screen.getByTestId('queue-attachments-q-live-1')).toHaveTextContent('erro-fila.png')
    expect(screen.queryByTestId('steering-queue-banner')).toBeNull()

    // Now the running agent reads the queued message mid-turn (while turn stays running!)
    queueItems = []
    const deliveredEvent = makeActivity(3, 'turn.started', 'Mensagem da fila entregue ao agente', {
      state: 'queued_input',
      queue_id: 'q-live-1',
      queued_text: 'Veja este print da fila quebrada',
      attachments: [
        { path: '.orin/uploads/erro-fila.png', original_name: 'erro-fila.png', media_type: 'image/png', kind: 'image', bytes: 512 },
      ],
    })
    activities.push(deliveredEvent)
    await waitFor(() => expect(pushSse).not.toBeNull())
    pushSse!(deliveredEvent)

    // Instantly evicted from QueuePanel even though turnState is STILL running
    await waitFor(() => expect(screen.queryByTestId('compact-queue-bar')).toBeNull())
    expect(turnState).toBe('running')

    // Rendered as a normal user message bubble inline in the timeline WITH its attachment
    const deliveredBubble = await screen.findByTestId('queued-user-message')
    expect(deliveredBubble).toHaveClass('bubble', 'bubble--user')
    expect(deliveredBubble).toHaveTextContent('Veja este print da fila quebrada')
    expect(deliveredBubble).toHaveTextContent('erro-fila.png')
    expect(screen.getAllByTestId('user-message-avatar')).toHaveLength(2)
  })

  it('promotes a queued item with attachments via /defer when clicking Enviar agora', async () => {
    let turnState = 'running'
    let deferCalledWith: string | null = null
    let queueItems: QueueRecord[] = [
      {
        queue_id: 'q-att-now',
        content: '',
        created_at: '2026-12-04T15:00:05+00:00',
        attachments: [
          { path: '.orin/uploads/spec.pdf', original_name: 'spec.pdf', media_type: 'application/pdf', kind: 'pdf', bytes: 1024 },
        ],
      },
    ]

    globalThis.fetch = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : (input as Request).url
      const method = (init?.method ?? 'GET').toUpperCase()
      const pathname = new URL(url, 'http://localhost').pathname

      if (pathname === `/v1/conversations/${CONVERSATION_ID}` && method === 'GET') {
        return new Response(
          JSON.stringify({
            conversation_id: CONVERSATION_ID,
            title: 'Defer com anexo',
            state: turnState,
            mode: 'code',
            permission_mode: 'accept_edits',
            provider: 'openai',
            model_id: 'gpt-5',
            messages: [
              { message_id: 'msg-u1', turn_id: TURN_ID, role: 'user', content: 'Oi', status: 'completed', retryable: false, attachments: [] },
              { message_id: 'msg-a1', turn_id: TURN_ID, role: 'assistant', content: '', status: turnState === 'running' ? 'streaming' : 'cancelled', retryable: false, attachments: [] },
            ],
            turns: [
              { turn_id: TURN_ID, state: turnState, created_at: '2026-12-04T15:00:00+00:00', started_at: '2026-12-04T15:00:00+00:00', finished_at: null, scheduled_by_schedule_id: null, code_mode: 'code' },
            ],
            activities: [makeActivity(1, 'turn.started', 'Executando', { state: turnState })],
            activity_cursor: 'a.1',
            workspace: { path: '/repo', managed: false, exists: true },
            context_usage: null,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }

      if (pathname === `/v1/conversations/${CONVERSATION_ID}/queue` && method === 'GET') {
        return new Response(JSON.stringify({ items: queueItems }), { status: 200, headers: { 'Content-Type': 'application/json' } })
      }

      if (pathname === `/v1/conversations/${CONVERSATION_ID}/cancel` && method === 'POST') {
        turnState = 'cancelled'
        return new Response(JSON.stringify({ cancelling: [TURN_ID] }), { status: 202, headers: { 'Content-Type': 'application/json' } })
      }

      if (pathname === `/v1/conversations/${CONVERSATION_ID}/queue/q-att-now/defer` && method === 'POST') {
        deferCalledWith = 'q-att-now'
        queueItems = []
        return new Response(
          JSON.stringify({ queue_id: 'q-att-now', deferred: true, delivery: 'queued_next_turn', turn_id: 'turn-2', message_id: 'msg-a2', state: 'queued' }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }

      if (pathname === `/v1/conversations/${CONVERSATION_ID}/events` && method === 'GET') {
        const stream = new ReadableStream<Uint8Array>({ start() {} })
        return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
      }

      return new Response(JSON.stringify({ items: [] }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    })

    renderChat()

    const bar = await screen.findByTestId('compact-queue-bar')
    expect(bar).toHaveTextContent('1 anexo enviado')
    expect(screen.getByTestId('queue-attachments-q-att-now')).toHaveTextContent('spec.pdf')

    fireEvent.click(screen.getByRole('button', { name: 'Enviar agora' }))
    await waitFor(() => expect(deferCalledWith).toBe('q-att-now'))
  })

  it('reconciles QueuePanel against GET /queue when main agent advances after server consumed/blocked an item without a queued_input event', async () => {
    let pushSse: ((ev: ActivityRecord) => void) | null = null
    let queueItems: QueueRecord[] = [
      {
        queue_id: 'q-hook-blocked',
        content: 'Mensagem consumida sem evento queued_input',
        created_at: '2026-12-04T15:00:05+00:00',
      },
    ]

    globalThis.fetch = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : (input as Request).url
      const method = (init?.method ?? 'GET').toUpperCase()
      const pathname = new URL(url, 'http://localhost').pathname

      if (pathname === `/v1/conversations/${CONVERSATION_ID}` && method === 'GET') {
        return new Response(
          JSON.stringify({
            conversation_id: CONVERSATION_ID,
            title: 'Reconciliação da fila',
            state: 'running',
            mode: 'code',
            permission_mode: 'accept_edits',
            provider: 'openai',
            model_id: 'gpt-5',
            messages: [
              { message_id: 'msg-u1', turn_id: TURN_ID, role: 'user', content: 'Trabalha aí', status: 'completed', retryable: false, attachments: [] },
              { message_id: 'msg-a1', turn_id: TURN_ID, role: 'assistant', content: '', status: 'streaming', retryable: false, attachments: [] },
            ],
            turns: [
              { turn_id: TURN_ID, state: 'running', created_at: '2026-12-04T15:00:00+00:00', started_at: '2026-12-04T15:00:00+00:00', finished_at: null, scheduled_by_schedule_id: null, code_mode: 'code' },
            ],
            activities: [makeActivity(1, 'turn.started', 'Executando', { state: 'running' })],
            activity_cursor: 'a.1',
            workspace: { path: '/repo', managed: false, exists: true },
            context_usage: null,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }

      if (pathname === `/v1/conversations/${CONVERSATION_ID}/queue` && method === 'GET') {
        return new Response(JSON.stringify({ items: queueItems }), { status: 200, headers: { 'Content-Type': 'application/json' } })
      }

      if (pathname === `/v1/conversations/${CONVERSATION_ID}/events` && method === 'GET') {
        const encoder = new TextEncoder()
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            pushSse = (ev: ActivityRecord) => {
              controller.enqueue(encoder.encode(`id: ${ev.cursor}\nevent: ${ev.event_type}\ndata: ${JSON.stringify(ev)}\n\n`))
            }
          },
        })
        return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
      }

      return new Response(JSON.stringify({ items: [] }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    })

    renderChat()

    const bar = await screen.findByTestId('compact-queue-bar')
    expect(bar).toHaveTextContent('Mensagem consumida sem evento queued_input')
    await waitFor(() => expect(pushSse).not.toBeNull())

    // Simulate server clearing the queue (e.g. hook-blocked) and main agent emitting new assistant text.
    queueItems = []
    pushSse!(
      makeActivity(2, 'assistant.delta', 'Resposta em andamento', {
        content: 'Anotado, seguindo adiante.',
        message_id: 'msg-a1',
        segment_id: 'text:msg-a1:1',
      }),
    )

    await waitFor(
      () => {
        expect(screen.queryByTestId('compact-queue-bar')).not.toBeInTheDocument()
      },
      { timeout: 3000 },
    )
  })

  it('keeps .queue-panel horizontally centered via auto margins in agentos.css', () => {
    expect(agentosCss).toMatch(/\.queue-panel\s*\{[^}]*margin:\s*0 auto 8px;/)
  })
})
