import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { ThemeProvider } from '../../../app/ThemeContext'
import { ChatPage } from '../../conversations/ChatPage'

const CONV_ID = 'conv_r13_test'

function makeEvent(
  seq: number,
  type: string,
  summary: string,
  payload: Record<string, unknown> = {},
  turnId = 'turn-1',
  overrides: { agentId?: string; parentAgentId?: string | null; agentName?: string } = {},
) {
  return {
    event_id: `ev:${seq}`,
    event_type: type,
    sequence: seq,
    summary,
    payload: overrides.agentName ? { agent_name: overrides.agentName, ...payload } : payload,
    occurred_at: new Date().toISOString(),
    turn_id: turnId,
    execution_id: 'exe-1',
    agent_id: overrides.agentId ?? 'agent:main',
    parent_agent_id: overrides.parentAgentId ?? null,
    cursor: `a.${seq}`,
  }
}

/**
 * Real permission event payload matching `src/agentos/code_mode/permissions.py:598-638`
 * and accepted by `parseToolPermissionRequest` in `frontend/src/api/conversations.ts:1488`.
 */
function makeRealPermissionPayload(
  requestId: string,
  toolName: string,
  state: 'pending' | 'allowed' | 'denied',
  turnId = 'turn-1',
) {
  return {
    permission_request_id: requestId,
    tool_name: toolName,
    permission_mode: 'ask_permissions',
    command: 'npm test',
    permission_request: {
      request_id: requestId,
      status: state === 'pending' ? 'pending' : 'resolved',
      state,
      tool_name: toolName,
      command: 'npm test',
      suggested_rule: `${toolName}(npm test)`,
      rule_suggestion: `${toolName}(npm test)`,
      permission_mode: 'ask_permissions',
      turn_id: turnId,
    },
  }
}

function mountChatWithEvents(
  initialActivities: ReturnType<typeof makeEvent>[],
  liveBatches: Array<ReturnType<typeof makeEvent>[] | 'resync_409'>,
  turnState = 'running',
  extra?: {
    turns?: Array<{ turn_id: string; state: string }>
    conversationState?: string
  },
) {
  const notifyCodeMode = vi.fn<(payload: { title: string; body: string }) => Promise<boolean>>(async () => true)
  ;(window as { orinDesktop?: unknown }).orinDesktop = { notifyCodeMode }

  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' })
  vi.spyOn(document, 'hasFocus').mockReturnValue(false)

  let streamCalls = 0
  const allActivities = [...initialActivities]
  const resolvedTurns = (extra?.turns ?? [{ turn_id: 'turn-1', state: turnState }]).map((t) => ({
    turn_id: t.turn_id,
    state: t.state,
    code_mode: 'code',
    created_at: new Date().toISOString(),
    started_at: new Date().toISOString(),
    finished_at: t.state === 'completed' || t.state === 'failed' ? new Date().toISOString() : null,
  }))
  const convState = extra?.conversationState ?? turnState

  globalThis.fetch = vi.fn<typeof fetch>().mockImplementation(async (input) => {
    const url = typeof input === 'string' ? input : String(input)
    if (url.includes('/v1/code-mode/settings')) {
      return new Response(
        JSON.stringify({
          autonomy: 'ask_permissions',
          system_notifications: true,
          monitoring_enabled: false,
          notify_permissions: true,
          notify_completion: true,
          notification_sound: false,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      )
    }
    if (url.includes('/events?')) {
      const next = liveBatches[streamCalls] ?? []
      streamCalls += 1
      if (next === 'resync_409') {
        return new Response(
          JSON.stringify({ error: { code: 'cursor_expired', message: 'cursor expired' } }),
          { status: 409, headers: { 'Content-Type': 'application/json' } },
        )
      }
      allActivities.push(...next)
      const records = next.map((ev) => `id: ${ev.cursor}\ndata: ${JSON.stringify(ev)}\n\n`).join('')
      const cursor = allActivities.at(-1)?.cursor ?? 'a.0'
      return new Response(`${records}event: heartbeat\ndata: {"cursor":"${cursor}"}\n\n`, {
        headers: { 'Content-Type': 'text/event-stream' },
      })
    }
    if (url.includes(`/v1/conversations/${CONV_ID}`) && !url.includes('/events') && !url.includes('/permissions/')) {
      return new Response(
        JSON.stringify({
          conversation_id: CONV_ID,
          title: 'Teste R-13',
          state: convState,
          mode: 'code',
          permission_mode: 'ask_permissions',
          provider: 'anthropic',
          model_id: 'claude-sonnet-5-5',
          messages: [
            {
              message_id: 'm1',
              role: 'user',
              content: 'Execute tarefa',
              status: 'completed',
              retryable: false,
              turn_id: 'turn-1',
            },
          ],
          turns: resolvedTurns,
          activities: allActivities,
          activity_cursor: allActivities.at(-1)?.cursor ?? 'a.0',
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      )
    }
    if (url.includes('/v1/conversations')) {
      return new Response(JSON.stringify({ items: [] }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    }
    return new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    })
  })

  render(
    <ThemeProvider>
      <MemoryRouter initialEntries={[`/chats/${CONV_ID}`]}>
        <Routes>
          <Route path="/chats/:conversationId" element={<ChatPage />} />
        </Routes>
      </MemoryRouter>
    </ThemeProvider>,
  )

  return { notifyCodeMode }
}

describe('ChatPage — supressão de notificação alinhada à UI (R-13)', () => {
  beforeEach(() => {
    delete (window as { orinDesktop?: unknown }).orinDesktop
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
    delete (window as { orinDesktop?: unknown }).orinDesktop
  })

  it('dock ausente: dispara Orin respondeu após workspace.trust_required não-bloqueante', async () => {
    const batch = [
      makeEvent(1, 'turn.started', 'Turno iniciado'),
      makeEvent(2, 'workspace.trust_required', 'Pasta não confiável', {
        workspace_trust: { path: 'C:/repo/demo', items: ['hooks'] },
      }),
      makeEvent(3, 'turn.completed', 'Turno concluído'),
    ]
    const { notifyCodeMode } = mountChatWithEvents([], [[], batch])

    await waitFor(
      () => {
        const titles = notifyCodeMode.mock.calls.map((c) => (c[0] as { title: string }).title)
        expect(titles).toContain('Confiança na pasta necessária')
        expect(titles).toContain('Orin respondeu')
      },
      { timeout: 3500 },
    )
    expect(screen.queryByTestId('code-permission-dock')).toBeNull()
  })

  it('dock ausente: dispara Orin respondeu após resposta in-turn (turn.waiting_user + turn.queued_input)', async () => {
    const batch = [
      makeEvent(1, 'turn.started', 'Turno iniciado'),
      makeEvent(2, 'turn.waiting_user', 'Aguardando sua resposta', { in_turn: true }),
      makeEvent(3, 'turn.queued_input', 'Mensagem da fila entregue', {
        queue_id: 'q-1',
        queued_text: 'Resposta do usuário',
      }),
      makeEvent(4, 'turn.completed', 'Turno concluído'),
    ]
    const { notifyCodeMode } = mountChatWithEvents([], [[], batch])

    await waitFor(
      () => {
        const titles = notifyCodeMode.mock.calls.map((c) => (c[0] as { title: string }).title)
        expect(titles).toContain('O Orin está esperando você')
        expect(titles).toContain('Orin respondeu')
      },
      { timeout: 3500 },
    )
    expect(screen.queryByTestId('code-permission-dock')).toBeNull()
  })

  it('dock ausente: dispara Orin respondeu após code_mode.decision_required resolvido (pending -> allowed)', async () => {
    const batch = [
      makeEvent(1, 'turn.started', 'Turno iniciado'),
      makeEvent(
        2,
        'code_mode.decision_required',
        'Permissão bash',
        makeRealPermissionPayload('perm_1', 'bash', 'pending', 'turn-1'),
      ),
      makeEvent(
        3,
        'code_mode.decision_required',
        'Permissão bash resolvida',
        makeRealPermissionPayload('perm_1', 'bash', 'allowed', 'turn-1'),
      ),
      makeEvent(4, 'turn.completed', 'Turno concluído'),
    ]
    const { notifyCodeMode } = mountChatWithEvents([], [[], batch])

    await waitFor(
      () => {
        const titles = notifyCodeMode.mock.calls.map((c) => (c[0] as { title: string }).title)
        expect(titles.filter((t) => t === 'Decisão necessária no Modo Code')).toHaveLength(1)
        expect(titles).toContain('Orin respondeu')
      },
      { timeout: 3500 },
    )
    expect(screen.queryByTestId('code-permission-dock')).toBeNull()
  })

  it('dock ausente: dispara Orin respondeu quando permissão é resolvida externamente e turn.completed chega depois', async () => {
    const batch1 = [
      makeEvent(1, 'turn.started', 'Turno iniciado'),
      makeEvent(
        2,
        'code_mode.decision_required',
        'Permissão bash',
        makeRealPermissionPayload('perm_ext', 'bash', 'pending', 'turn-1'),
      ),
    ]
    const batch2 = [makeEvent(3, 'turn.completed', 'Turno concluído')]
    const { notifyCodeMode } = mountChatWithEvents([], [[], batch1, batch2])

    await waitFor(
      () => {
        const titles = notifyCodeMode.mock.calls.map((c) => (c[0] as { title: string }).title)
        expect(titles).toContain('Decisão necessária no Modo Code')
        expect(titles).toContain('Orin respondeu')
      },
      { timeout: 4000 },
    )
    expect(screen.queryByTestId('code-permission-dock')).toBeNull()
  })

  it('dock visível: suprime Orin respondeu enquanto há permissão real pendente na tela', async () => {
    const batch = [
      makeEvent(1, 'turn.started', 'Turno 1', {}, 'turn-1'),
      makeEvent(2, 'turn.started', 'Turno 2', {}, 'turn-2'),
      makeEvent(
        3,
        'tool.permission_required',
        'Permissão pendente no turno 2',
        makeRealPermissionPayload('perm_open', 'bash', 'pending', 'turn-2'),
        'turn-2',
      ),
      makeEvent(4, 'turn.completed', 'Turno 1 concluído', {}, 'turn-1'),
    ]
    const { notifyCodeMode } = mountChatWithEvents([], [[], batch], 'running', {
      turns: [
        { turn_id: 'turn-1', state: 'running' },
        { turn_id: 'turn-2', state: 'running' },
      ],
    })

    await waitFor(() => {
      expect(screen.getByTestId('code-permission-dock')).toBeTruthy()
    })

    await new Promise((r) => setTimeout(r, 2100))

    const titles = notifyCodeMode.mock.calls.map((c) => (c[0] as { title: string }).title)
    expect(titles).toContain('Orin precisa da sua permissão')
    expect(titles).not.toContain('Orin respondeu')
  })

  it('pedido de subagente visível no dock: suprime Orin respondeu enquanto permissão do subagente está visível', async () => {
    const batch = [
      makeEvent(1, 'turn.started', 'Turno 1 iniciado', {}, 'turn-1'),
      makeEvent(2, 'turn.started', 'Turno 2 iniciado', {}, 'turn-2'),
      makeEvent(
        3,
        'tool.permission_required',
        'Subagente A precisa de bash',
        makeRealPermissionPayload('req-sub-a', 'bash', 'pending', 'turn-1'),
        'turn-1',
        { agentId: 'agent:sub-a', parentAgentId: 'agent:main', agentName: 'sub-a' },
      ),
      makeEvent(4, 'turn.completed', 'Turno 2 concluído', {}, 'turn-2'),
    ]

    const { notifyCodeMode } = mountChatWithEvents([], [[], batch], 'running', {
      turns: [
        { turn_id: 'turn-1', state: 'running' },
        { turn_id: 'turn-2', state: 'running' },
      ],
    })

    await waitFor(() => {
      expect(screen.getByTestId('code-permission-dock')).toBeTruthy()
    })

    await new Promise((r) => setTimeout(r, 2100))

    const titles = notifyCodeMode.mock.calls.map((c) => (c[0] as { title: string }).title)
    expect(titles).toContain('sub-a precisa da sua permissão')
    expect(titles).not.toContain('Orin respondeu')
  })

  it('cartão de aprovação MCP/pergunta visível: suprime Orin respondeu enquanto turno aberto aguarda usuário', async () => {
    const batch = [
      makeEvent(1, 'turn.started', 'Turno 1 iniciado', {}, 'turn-1'),
      makeEvent(2, 'turn.started', 'Turno 2 iniciado', {}, 'turn-2'),
      makeEvent(
        3,
        'turn.waiting_user',
        'Conectar servidor MCP?',
        {
          mcp_approval: {
            server_id: 'mcp-1',
            display_name: 'GitHub MCP',
          },
        },
        'turn-1',
      ),
      makeEvent(4, 'turn.completed', 'Turno 2 concluído', {}, 'turn-2'),
    ]

    const { notifyCodeMode } = mountChatWithEvents([], [[], batch], 'running', {
      turns: [
        { turn_id: 'turn-1', state: 'waiting_user' },
        { turn_id: 'turn-2', state: 'running' },
      ],
    })

    await new Promise((r) => setTimeout(r, 2100))

    const titles = notifyCodeMode.mock.calls.map((c) => (c[0] as { title: string }).title)
    expect(titles).not.toContain('Orin respondeu')
  })

  it('notifica duas perguntas in_turn distintas no mesmo turno dentro de 30 s (B-02 R2)', async () => {
    const batch1 = [
      makeEvent(1, 'turn.started', 'Turno iniciado'),
      makeEvent(2, 'turn.waiting_user', 'Pergunta 1', { in_turn: true }),
    ]
    const batch2 = [
      makeEvent(3, 'turn.queued_input', 'Resposta 1', { queue_id: 'q-1', queued_text: 'Sim' }),
      makeEvent(4, 'turn.waiting_user', 'Pergunta 2', { in_turn: true }),
    ]

    const { notifyCodeMode } = mountChatWithEvents([], [[], batch1, batch2])

    await waitFor(
      () => {
        const waitingCalls = notifyCodeMode.mock.calls
          .map((c) => (c[0] as { title: string }).title)
          .filter((title) => title === 'O Orin está esperando você')
        expect(waitingCalls).toHaveLength(2)
      },
      { timeout: 3500 },
    )
  })

  it('resync SSE (409 cursor_expired) após aprovação local no dock não ressuscita o dock (B-01 R4)', async () => {
    const initial = [
      makeEvent(1, 'turn.started', 'Turno 1 iniciado', {}, 'turn-1'),
      makeEvent(
        2,
        'tool.permission_required',
        'Permissão necessária para executar `npm test`',
        makeRealPermissionPayload('req-approve-resync', 'run_command', 'pending', 'turn-1'),
        'turn-1',
      ),
    ]

    mountChatWithEvents(initial, [[], 'resync_409'], 'running')

    const allowBtn = await waitFor(() => screen.getByTestId('code-perm-allow-once'))
    fireEvent.click(allowBtn)

    await waitFor(() => {
      expect(screen.queryByTestId('code-permission-dock')).toBeNull()
    })

    await new Promise((r) => setTimeout(r, 800))
    expect(screen.queryByTestId('code-permission-dock')).toBeNull()
  })
})
