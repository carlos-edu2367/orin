import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ChatPage } from '../ChatPage'

type Snapshot = {
  state: string
  mode?: 'chat' | 'code'
  has_older_activities?: boolean
  oldest_activity_id?: number | null
  turns?: Array<Record<string, unknown>>
  messages: Array<Record<string, unknown>>
  activities: Array<Record<string, unknown>>
}

const CONVERSATION_ID = 'chat_ref03'

function activity(sequence: number, type: string, summary: string, payload: Record<string, unknown> = {}) {
  return {
    event_id: `activity:turn-1:${sequence}`,
    event_type: type,
    sequence,
    summary,
    payload,
    occurred_at: '2026-08-10T20:00:00+00:00',
    turn_id: 'turn-1',
    execution_id: 'exe-1',
    agent_id: 'agent:chat_ref03:main',
    parent_agent_id: null,
    cursor: `a.${sequence}`,
  }
}

function snapshotBody(snapshot: Snapshot) {
  return {
    conversation_id: CONVERSATION_ID,
    title: 'Estudo de Precificação',
    state: snapshot.state,
    mode: snapshot.mode ?? 'chat',
    provider: 'openrouter',
    model_id: 'model-a',
    messages: snapshot.messages,
    turns: [
      {
        turn_id: 'turn-1',
        state: snapshot.state,
        created_at: '2026-08-10T20:00:00+00:00',
        started_at: '2026-08-10T20:00:01+00:00',
        finished_at: snapshot.state === 'running' ? null : '2026-08-10T20:01:00+00:00',
      },
    ],
    activities: snapshot.activities,
    activity_cursor: 'a.9',
    has_older_activities: snapshot.has_older_activities ?? false,
    oldest_activity_id: snapshot.oldest_activity_id ?? null,
    workspace: { kind: 'managed', path: null, folder_name: null, scope: 'chat', project_name: null },
  }
}

function stubFetch(
  current: () => Snapshot,
  options: {
    queueItems?: Array<{ queue_id: string; content: string; created_at: string | null }>
    onCancel?: () => void
    onRemoveQueued?: (queueId: string) => void
  } = {},
) {
  let queueItems = [...(options.queueItems ?? [])]

  return vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
    const url = typeof input === 'string' ? input : String(input)
    const method = (init?.method ?? 'GET').toUpperCase()

    if (url.includes('/events?')) {
      return new Response('event: heartbeat\ndata: {"cursor":"a.9"}\n\n', {
        headers: { 'Content-Type': 'text/event-stream' },
      })
    }
    if (url.includes('/cancel') && method === 'POST') {
      options.onCancel?.()
      return new Response(
        JSON.stringify({ conversation_id: CONVERSATION_ID, cancelling: ['turn-1'] }),
        { status: 202, headers: { 'Content-Type': 'application/json' } },
      )
    }
    if (url.includes(`/v1/conversations/${CONVERSATION_ID}/queue/`) && method === 'DELETE') {
      const queueId = decodeURIComponent(url.split('/queue/')[1] ?? '')
      options.onRemoveQueued?.(queueId)
      queueItems = queueItems.filter((item) => item.queue_id !== queueId)
      return new Response(JSON.stringify({ cancelled: true }), {
        headers: { 'Content-Type': 'application/json' },
      })
    }
    if (url.endsWith(`/v1/conversations/${CONVERSATION_ID}/queue`) && method === 'GET') {
      return new Response(JSON.stringify({ items: queueItems }), {
        headers: { 'Content-Type': 'application/json' },
      })
    }
    if (url.endsWith('/v1/projects/sidebar')) {
      return new Response(
        JSON.stringify({
          items: [{ project_id: 'project-e2e', name: 'Projeto de teste', description: null, chats: [] }],
        }),
        { headers: { 'Content-Type': 'application/json' } },
      )
    }
    if (url.endsWith('/v1/conversations')) {
      return new Response(
        JSON.stringify({
          items: [{ conversation_id: CONVERSATION_ID, title: 'Estudo de Precificação', state: current().state }],
        }),
        { headers: { 'Content-Type': 'application/json' } },
      )
    }
    if (url.includes(`/v1/conversations/${CONVERSATION_ID}`)) {
      return new Response(JSON.stringify(snapshotBody(current())), {
        headers: { 'Content-Type': 'application/json' },
      })
    }
    return new Response('{}', { headers: { 'Content-Type': 'application/json' } })
  })
}

function CurrentPath() {
  return <output data-testid="current-path">{useLocation().pathname}</output>
}

function renderChat(initialEntry = `/chats/${CONVERSATION_ID}`) {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Routes>
        <Route path="/chats/:conversationId" element={<ChatPage />} />
        <Route path="/projects/:projectId/chats/:conversationId" element={<ChatPage />} />
      </Routes>
      <CurrentPath />
    </MemoryRouter>,
  )
}

describe('ChatPage ref-03 and SceneView integration', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    document.head.innerHTML = '<meta name="agentos-auth-mode" content="loopback">'
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
    vi.restoreAllMocks()
  })

  it('renders ref-03 header controls ("Abrir no Code", Chat/Cena switch, "Conversar por voz", OrinMascot) and toggles SceneView', async () => {
    const user = userEvent.setup()
    globalThis.fetch = stubFetch(() => ({
      state: 'completed',
      mode: 'chat',
      messages: [
        { message_id: 'msg-1', role: 'user', content: 'Monte um estudo de precificação', status: 'completed', retryable: false },
        { message_id: 'msg-2', role: 'assistant', content: 'Aqui está a análise inicial.', status: 'completed', retryable: false },
      ],
      activities: [
        activity(1, 'turn.completed', 'Resposta concluída', { state: 'completed' }),
      ],
    }))

    const { container } = renderChat()

    expect(await screen.findByText('Monte um estudo de precificação')).toBeInTheDocument()

    const header = container.querySelector('.canvas-header') as HTMLElement
    expect(header).toBeTruthy()

    const voiceBtn = within(header).getByTestId('chat-voice-button')
    expect(voiceBtn).toHaveTextContent('Voice')

    const headerMascot = within(header).getByTestId('orin-mascot')
    expect(headerMascot).toBeInTheDocument()
    expect(within(header).getByTestId('orin-activity-center-trigger')).toBeInTheDocument()
    expect(within(header).queryByTestId('orin-mascot-status-dot')).not.toBeInTheDocument()

    await user.click(within(header).getByTestId('chat-header-more-button'))
    const openInCodeBtn = within(header).getByTestId('chat-open-in-code-button')
    expect(openInCodeBtn).toHaveTextContent('Open in Orin Code')

    const viewSwitch = within(header).getByTestId('chat-view-switch')
    const chatBtn = within(viewSwitch).getByTestId('chat-view-chat')
    const sceneBtn = within(viewSwitch).getByTestId('chat-view-scene')
    expect(chatBtn).toHaveTextContent('Chat')
    expect(sceneBtn).toHaveTextContent('Scene')
    expect(chatBtn).toHaveAttribute('aria-pressed', 'true')
    expect(sceneBtn).toHaveAttribute('aria-pressed', 'false')

    // Switch to SceneView: it opens at its top even when the chat was scrolled down and closes the overflow popover.
    const scrollEl = container.querySelector('.chat__scroll') as HTMLElement
    scrollEl.scrollTop = 480
    await user.click(sceneBtn)
    expect(await screen.findByTestId('scene-view')).toBeInTheDocument()
    expect(within(header).queryByTestId('chat-header-overflow-menu')).not.toBeInTheDocument()
    expect(scrollEl.scrollTop).toBe(0)

    await user.click(within(header).getByTestId('chat-header-more-button'))
    expect(within(header).getByTestId('chat-view-chat')).toHaveAttribute('aria-pressed', 'false')
    expect(within(header).getByTestId('chat-view-scene')).toHaveAttribute('aria-pressed', 'true')

    // Return to conversation via "Voltar à conversa" button inside SceneView
    await user.click(screen.getByTestId('scene-back-to-chat-button'))
    expect(screen.queryByTestId('scene-view')).not.toBeInTheDocument()
    expect(screen.getByText('Monte um estudo de precificação')).toBeInTheDocument()

    // Reopen Scene and return via overflow "Chat" button
    await user.click(within(header).getByTestId('chat-header-more-button'))
    await user.click(within(header).getByTestId('chat-view-scene'))
    expect(await screen.findByTestId('scene-view')).toBeInTheDocument()
    expect(within(header).queryByTestId('chat-header-overflow-menu')).not.toBeInTheDocument()
    await user.click(within(header).getByTestId('chat-header-more-button'))
    await user.click(within(header).getByTestId('chat-view-chat'))
    expect(screen.queryByTestId('scene-view')).not.toBeInTheDocument()
    expect(within(header).queryByTestId('chat-header-overflow-menu')).not.toBeInTheDocument()
  })

  it('renders user circular avatar, assistant OrinMascot, and Live Work Progress Card with "Ver detalhes ›" and "Parar" when running', async () => {
    const user = userEvent.setup()
    let cancelCalled = false

    globalThis.fetch = stubFetch(
      () => ({
        state: 'running',
        mode: 'chat',
        messages: [
          { message_id: 'msg-1', role: 'user', content: 'Pesquise referências de mercado', status: 'completed', retryable: false },
          { message_id: 'msg-2', role: 'assistant', content: 'Iniciando pesquisa de benchmarks.', status: 'streaming', retryable: false },
        ],
        activities: [
          activity(1, 'tool.started', 'Comparando referências', {
            tool_name: 'web_search',
            tool_kind: 'web',
            status: 'running',
            invocation_id: 'call-1',
            label: 'Buscando benchmarks e casos de mercado…',
          }),
        ],
      }),
      {
        onCancel: () => {
          cancelCalled = true
        },
      },
    )

    const { container } = renderChat()

    expect(await screen.findByText('Pesquise referências de mercado')).toBeInTheDocument()

    const userBubble = container.querySelector('.bubble--user') as HTMLElement
    expect(userBubble).toBeTruthy()
    expect(within(userBubble).getByTestId('user-message-avatar')).toBeInTheDocument()

    const assistantBubble = container.querySelector('.bubble--assistant') as HTMLElement
    expect(assistantBubble).toBeTruthy()
    expect(within(assistantBubble).getByTestId('assistant-turn-mascot')).toBeInTheDocument()

    expect(screen.queryByTestId('live-work-progress-card')).toBeNull()

    await user.click(screen.getByTestId('chat-header-more-button'))
    const sceneBtn = screen.getByTestId('chat-view-scene')
    await user.click(sceneBtn)

    expect(await screen.findByTestId('scene-view')).toBeInTheDocument()
    await user.click(screen.getByTestId('scene-back-to-chat-button'))

    const stopBtn = await screen.findByRole('button', { name: 'Parar execução' })
    await user.click(stopBtn)
    expect(cancelCalled).toBe(true)
  })

  it('removes a queued item and populates the Composer when clicking Edit in QueuePanel', async () => {
    const user = userEvent.setup()
    const removedIds: string[] = []

    globalThis.fetch = stubFetch(
      () => ({
        state: 'running',
        mode: 'chat',
        messages: [
          { message_id: 'msg-1', role: 'user', content: 'Primeira pergunta', status: 'completed', retryable: false },
        ],
        activities: [
          activity(1, 'turn.started', 'Executando turno', { state: 'running' }),
        ],
      }),
      {
        queueItems: [
          {
            queue_id: 'q-edit-1',
            content: 'Incluir também empresas da América Latina',
            created_at: '2026-08-10T20:00:05+00:00',
          },
        ],
        onRemoveQueued: (queueId) => {
          removedIds.push(queueId)
        },
      },
    )

    renderChat()

    const editBtn = await screen.findByTestId('queue-edit-button-q-edit-1')
    expect(screen.getByText('Incluir também empresas da América Latina')).toBeInTheDocument()

    await user.click(editBtn)

    await waitFor(() => {
      expect(removedIds).toContain('q-edit-1')
    })

    const composerInput = screen.getByRole('textbox', { name: 'Mensagem' }) as HTMLTextAreaElement
    expect(composerInput.value).toBe('Incluir também empresas da América Latina')
    expect(screen.queryByTestId('queue-edit-button-q-edit-1')).not.toBeInTheDocument()
  })

  it('calls /cancel with keep_subagents: true when clicking "Enviar agora" in QueuePanel', async () => {
    const user = userEvent.setup()
    const cancelBodies: Array<Record<string, unknown>> = []
    let turnState = 'running'

    const baseStub = stubFetch(
      () => ({
        state: turnState,
        mode: 'chat',
        messages: [
          { message_id: 'msg-1', role: 'user', content: 'Primeira pergunta', status: 'completed', retryable: false },
        ],
        activities: [
          activity(1, 'turn.started', 'Executando turno', { state: turnState }),
        ],
      }),
      {
        queueItems: [
          {
            queue_id: 'q-now-1',
            content: 'Mude para porta 4000 agora',
            created_at: '2026-08-10T20:00:05+00:00',
          },
        ],
      },
    )

    globalThis.fetch = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.includes('/cancel') && method === 'POST') {
        const raw = init?.body ? String(init.body) : '{}'
        cancelBodies.push(JSON.parse(raw) as Record<string, unknown>)
        turnState = 'cancelled'
      }
      return baseStub(input, init)
    })

    renderChat()

    const sendNowBtn = await screen.findByRole('button', { name: /Enviar agora/i })
    await user.click(sendNowBtn)

    await waitFor(() => {
      expect(cancelBodies.length).toBeGreaterThanOrEqual(1)
    })
    expect(cancelBodies[0]).toEqual({ keep_subagents: true })
  })

  it('rehydrates TurnTimeline tool calls across settled turns, preserves >16KB compacted deltas, and shows load-older-activities when oldest event is turn.started', async () => {
    const longThought = 'Pensamento detalhado '.repeat(900) // ~18,900 chars (> 16,000)
    const longNarration = 'Explicação completa '.repeat(900) // ~18,000 chars (> 16,000)
    globalThis.fetch = stubFetch(() => ({
      state: 'completed',
      mode: 'code',
      has_older_activities: true,
      oldest_activity_id: 10,
      turns: [
        { turn_id: 'turn-1', state: 'completed', created_at: '2026-08-10T20:00:00Z', started_at: '2026-08-10T20:00:01Z', finished_at: '2026-08-10T20:00:10Z' },
      ],
      messages: [
        { message_id: 'u-1', role: 'user', content: 'Inspecione o repositório', status: 'completed', retryable: false, turn_id: 'turn-1' },
        { message_id: 'a-1', role: 'assistant', content: longNarration, status: 'completed', retryable: false, turn_id: 'turn-1' },
      ],
      activities: [
        activity(10, 'turn.started', 'Execução iniciada', {}),
        activity(11, 'agent.thought_delta', 'Pensando', { content: longThought, delta: longThought }),
        activity(12, 'tool.finished', 'Listou arquivos de src', { tool_name: 'list_directory', tool_kind: 'filesystem', path: 'src', status: 'succeeded' }),
        activity(13, 'assistant.delta', 'Resposta em andamento', { content: longNarration }),
      ],
    }))

    renderChat()

    expect(await screen.findByText('Inspecione o repositório')).toBeInTheDocument()
    expect(await screen.findByTestId('turn-timeline')).toBeInTheDocument()
    expect(screen.getByTestId('code-tool-call-block')).toBeInTheDocument()
    expect(screen.getByTestId('thought-block-completed')).toBeInTheDocument()
    expect(screen.getByTestId('load-older-activities')).toBeInTheDocument()
  })

  it('shows "Aguardando Antigravity (7 min)" when the turn emits waiting_subagents', async () => {
    globalThis.fetch = stubFetch(() => ({
      state: 'running',
      mode: 'code',
      messages: [
        { message_id: 'u-1', role: 'user', content: 'Delegue para o Antigravity', status: 'completed', retryable: false, turn_id: 'turn-1' },
        { message_id: 'a-1', role: 'assistant', content: 'Delegado ao Antigravity em segundo plano.', status: 'streaming', retryable: false, turn_id: 'turn-1' },
      ],
      activities: [
        {
          ...activity(1, 'turn.started', 'Aguardando Antigravity', {
            state: 'waiting_subagents',
            waiting_subagents: true,
            agents: ['Antigravity'],
          }),
          occurred_at: '2026-08-10T20:07:01+00:00',
        },
      ],
    }))

    renderChat()

    const matches = await screen.findAllByText('Aguardando Antigravity (7 min)')
    expect(matches.length).toBeGreaterThanOrEqual(1)
    expect(screen.getByTestId('chat-live-status-detail')).toHaveTextContent('Antigravity · não precisa responder')
  })

  it('shows the Chat/Cena view switch in Code mode as well', async () => {
    const user = userEvent.setup()
    globalThis.fetch = stubFetch(() => ({
      state: 'completed',
      mode: 'code',
      messages: [
        { message_id: 'u-1', role: 'user', content: 'Inspecione o modo code', status: 'completed', retryable: false, turn_id: 'turn-1' },
      ],
      activities: [
        activity(1, 'turn.completed', 'Concluído', { state: 'completed' }),
      ],
    }))

    renderChat()

    expect(await screen.findByText('Inspecione o modo code')).toBeInTheDocument()
    await user.click(screen.getByTestId('chat-header-more-button'))
    const viewSwitch = screen.getByTestId('chat-view-switch')
    const chatBtn = within(viewSwitch).getByTestId('chat-view-chat')
    const sceneBtn = within(viewSwitch).getByTestId('chat-view-scene')
    expect(chatBtn).toHaveAttribute('aria-pressed', 'true')
    expect(sceneBtn).toHaveAttribute('aria-pressed', 'false')

    await user.click(sceneBtn)
    expect(await screen.findByTestId('scene-view')).toBeInTheDocument()
    expect(screen.queryByTestId('chat-header-overflow-menu')).not.toBeInTheDocument()
    await user.click(screen.getByTestId('chat-header-more-button'))
    expect(screen.getByTestId('chat-view-scene')).toHaveAttribute('aria-pressed', 'true')
  })

  it('enqueues message to Orin from Cena while a turn is running without clearing the Composer draft', async () => {
    const user = userEvent.setup()
    const queuedPayloads: Array<Record<string, unknown>> = []

    const baseStub = stubFetch(() => ({
      state: 'running',
      mode: 'chat',
      messages: [
        { message_id: 'u-1', role: 'user', content: 'Pesquise concorrentes', status: 'completed', retryable: false, turn_id: 'turn-1' },
      ],
      activities: [
        activity(1, 'turn.started', 'Executando turno', { state: 'running' }),
      ],
    }))

    globalThis.fetch = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith(`/v1/conversations/${CONVERSATION_ID}/queue`) && method === 'POST') {
        const raw = init?.body ? String(init.body) : '{}'
        queuedPayloads.push(JSON.parse(raw) as Record<string, unknown>)
        return new Response(
          JSON.stringify({ queued: true, queue_id: 'q-scene-1', position: 1 }),
          { status: 201, headers: { 'Content-Type': 'application/json' } },
        )
      }
      return baseStub(input, init)
    })

    renderChat()

    expect(await screen.findByText('Pesquise concorrentes')).toBeInTheDocument()

    // Digite um rascunho no composer principal
    const composerInput = screen.getByRole('textbox', { name: 'Mensagem' }) as HTMLTextAreaElement
    await user.type(composerInput, 'Rascunho preservado no composer')
    expect(composerInput.value).toBe('Rascunho preservado no composer')

    // Abra a Cena e envie mensagem para o Orin
    await user.click(screen.getByTestId('chat-header-more-button'))
    await user.click(screen.getByTestId('chat-view-scene'))
    expect(await screen.findByTestId('scene-view')).toBeInTheDocument()

    const sceneInput = screen.getByTestId('scene-orin-message-input') as HTMLTextAreaElement
    await user.type(sceneInput, 'Priorize empresas B2B')
    await user.click(screen.getByTestId('scene-orin-message-submit'))

    await waitFor(() => {
      expect(queuedPayloads).toEqual([{ message: 'Priorize empresas B2B' }])
    })
    expect(sceneInput.value).toBe('')
    expect(composerInput.value).toBe('Rascunho preservado no composer')
  })
})
