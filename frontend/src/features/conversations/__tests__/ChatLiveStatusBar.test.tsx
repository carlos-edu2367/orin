import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import type { Conversation } from '../../../api/conversations'
import { I18nProvider } from '../../../i18n'
import type { ConversationActivityEvent } from '../activityTypes'
import { ChatLiveStatusBar, formatLiveDuration } from '../ChatLiveStatusBar'
import liveStatusCss from '../ChatLiveStatusBar.css?raw'
import { ConversationPane } from '../ConversationPane'
import { clearRunningSubagents, setRunningSubagentIds } from '../liveSubagentsStore'

function makeConversation(overrides: Partial<Conversation> = {}): Conversation {
  return {
    conversation_id: 'conv-status-1',
    title: 'Sessão de teste',
    mode: 'code',
    state: 'completed',
    provider: 'google-antigravity',
    model_id: 'gemini-4-neon-xhigh',
    project_id: null,
    workspace: { kind: 'managed', path: null, folderName: null },
    messages: [],
    turns: [
      {
        turn_id: 'turn-1',
        state: 'completed',
        created_at: '2026-12-19T10:00:00Z',
        started_at: '2026-12-19T10:00:00Z',
        finished_at: '2026-12-19T10:00:15Z',
        scheduled_by_schedule_id: null,
        code_mode: 'code',
      },
    ],
    context_usage: null,
    ...overrides,
  } as Conversation
}

describe('ChatLiveStatusBar', () => {
  beforeEach(() => {
    clearRunningSubagents()
  })

  afterEach(() => {
    vi.useRealTimers()
    clearRunningSubagents()
    cleanup()
  })

  it('formats live durations cleanly across seconds, minutes, and hours', () => {
    expect(formatLiveDuration(0)).toBe('0s')
    expect(formatLiveDuration(12.9)).toBe('12s')
    expect(formatLiveDuration(125)).toBe('2m 05s')
    expect(formatLiveDuration(3725)).toBe('1h 02m')
  })

  it('renders running state with phase label, live ticking clock, active tool detail, and clickable subagent chip', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-19T10:00:12Z'))

    const onOpenAgentMap = vi.fn()
    setRunningSubagentIds('conv-status-1', ['agent:conv-status-1:sub-1', 'agent:conv-status-1:sub-2'])

    const activeTurn = {
      turn_id: 'turn-live',
      state: 'running',
      created_at: '2026-12-19T10:00:00Z',
      started_at: '2026-12-19T10:00:00Z',
      finished_at: null,
      scheduled_by_schedule_id: null,
      code_mode: 'code' as const,
    }
    const events: ConversationActivityEvent[] = [
      {
        eventId: 'ev-1',
        cursor: '1',
        turnId: 'turn-live',
        type: 'tool.started',
        kind: 'tool',
        state: 'waiting_tool',
        agentId: 'agent:conv-status-1:main',
        toolName: 'run_command',
        description: 'Rodando vitest na suíte do chat',
        summary: 'Executando testes',
        occurredAt: '2026-12-19T10:00:10Z',
      },
    ]

    render(
      <ChatLiveStatusBar
        conversationId="conv-status-1"
        conversation={makeConversation({ state: 'running', turns: [activeTurn] })}
        activeTurn={activeTurn}
        running={true}
        stopping={false}
        mode="terminal"
        events={events}
        onOpenAgentMap={onOpenAgentMap}
      />,
    )

    const bar = screen.getByTestId('chat-live-status-bar')
    expect(bar).toHaveAttribute('data-status-tone', 'running')
    expect(screen.getByTestId('chat-live-status-title')).toHaveTextContent('Executando comando')
    expect(screen.getByTestId('chat-live-status-detail')).toHaveTextContent('Rodando vitest na suíte do chat')
    expect(screen.getByTestId('chat-live-status-clock')).toHaveTextContent('12s')

    const subChip = screen.getByTestId('chat-live-status-subagents')
    expect(subChip).toHaveTextContent('2 subagentes')
    fireEvent.click(subChip)
    expect(onOpenAgentMap).toHaveBeenCalledTimes(1)

    // Clock advances live every second
    act(() => {
      vi.advanceTimersByTime(113_000)
    })
    expect(screen.getByTestId('chat-live-status-clock')).toHaveTextContent('2m 05s')

    // Preserves subtle live dot pulse even under data-reduce-motion="true"
    expect(liveStatusCss).toContain('html[data-reduce-motion="true"] .chat-live-status.is-running .chat-live-status__dot')
    expect(liveStatusCss).toContain('animation-iteration-count: infinite !important')
  })

  it('renders "Sua vez" in calm green waiting tone when latest turn completed and "Pronto" when conversation has no turns', () => {
    const { rerender } = render(
      <ChatLiveStatusBar
        conversationId="conv-status-1"
        conversation={makeConversation({ state: 'completed' })}
        activeTurn={null}
        running={false}
        stopping={false}
        mode="idle"
        events={[]}
      />,
    )

    expect(screen.getByTestId('chat-live-status-bar')).toHaveAttribute('data-status-tone', 'waiting')
    expect(screen.getByTestId('chat-live-status-title')).toHaveTextContent('Sua vez')
    expect(screen.getByTestId('chat-live-status-detail')).toHaveTextContent('Aguardando sua resposta')
    expect(screen.queryByTestId('chat-live-status-clock')).not.toBeInTheDocument()
    expect(liveStatusCss).toMatch(/\.chat-live-status\.is-waiting\s*\{[\s\S]*--orin-success-border/)
    expect(liveStatusCss).toMatch(/\.chat-live-status\.is-waiting\s+\.chat-live-status__dot\s*\{[\s\S]*animation:\s*none/)

    // Conversation with no turns yet remains "Pronto"
    rerender(
      <ChatLiveStatusBar
        conversationId="conv-status-1"
        conversation={makeConversation({ state: 'idle', turns: [] })}
        activeTurn={null}
        running={false}
        stopping={false}
        mode="idle"
        events={[]}
      />,
    )

    expect(screen.getByTestId('chat-live-status-bar')).toHaveAttribute('data-status-tone', 'idle')
    expect(screen.getByTestId('chat-live-status-title')).toHaveTextContent('Pronto')
    expect(screen.getByTestId('chat-live-status-detail')).toHaveTextContent('Aguardando sua mensagem')
  })

  it('highlights waiting_user and pending tool approval with "Sua vez" title', () => {
    const { rerender } = render(
      <ChatLiveStatusBar
        conversationId="conv-status-1"
        conversation={makeConversation({ state: 'waiting_user' })}
        activeTurn={null}
        running={false}
        stopping={false}
        waitingUser={true}
        mode="idle"
        events={[]}
      />,
    )

    expect(screen.getByTestId('chat-live-status-bar')).toHaveAttribute('data-status-tone', 'waiting')
    expect(screen.getByTestId('chat-live-status-title')).toHaveTextContent('Sua vez')
    expect(screen.getByTestId('chat-live-status-detail')).toHaveTextContent('Aguardando sua resposta')

    rerender(
      <ChatLiveStatusBar
        conversationId="conv-status-1"
        conversation={makeConversation({ state: 'running' })}
        activeTurn={null}
        running={false}
        stopping={false}
        waitingUser={false}
        pendingApprovalCount={1}
        mode="idle"
        events={[]}
      />,
    )

    expect(screen.getByTestId('chat-live-status-bar')).toHaveAttribute('data-status-tone', 'waiting')
    expect(screen.getByTestId('chat-live-status-title')).toHaveTextContent('Sua vez')
    expect(screen.getByTestId('chat-live-status-detail')).toHaveTextContent(
      'Aguardando sua aprovação · confirme a solicitação acima para continuar',
    )
  })

  it('renders danger tone with explicit error reason on real turn failure or EFFECT_RECONCILIATION_REQUIRED pause', () => {
    const failedTurn = {
      turn_id: 'turn-fail',
      state: 'failed',
      created_at: '2026-12-19T10:00:00Z',
      started_at: '2026-12-19T10:00:00Z',
      finished_at: '2026-12-19T10:00:20Z',
      scheduled_by_schedule_id: null,
      code_mode: 'code' as const,
    }
    const failEvents: ConversationActivityEvent[] = [
      {
        eventId: 'ev-fail',
        cursor: '2',
        turnId: 'turn-fail',
        type: 'turn.failed',
        kind: 'lifecycle',
        state: 'failed',
        agentId: 'agent:conv-status-1:main',
        summary: 'Falhou',
        payload: { message: 'Limite de cota do provedor atingido' },
      },
    ]

    const { rerender } = render(
      <ChatLiveStatusBar
        conversationId="conv-status-1"
        conversation={makeConversation({ state: 'failed', turns: [failedTurn] })}
        activeTurn={null}
        running={false}
        stopping={false}
        mode="failed"
        events={failEvents}
      />,
    )

    expect(screen.getByTestId('chat-live-status-bar')).toHaveAttribute('data-status-tone', 'error')
    expect(screen.getByTestId('chat-live-status-title')).toHaveTextContent('Parou com erro')
    expect(screen.getByTestId('chat-live-status-detail')).toHaveTextContent('Limite de cota do provedor atingido')

    const pausedTurn = { ...failedTurn, turn_id: 'turn-paused', state: 'paused' }
    const reconcileEvents: ConversationActivityEvent[] = [
      {
        eventId: 'ev-rec',
        cursor: '3',
        turnId: 'turn-paused',
        type: 'turn.reconciliation_required',
        kind: 'lifecycle',
        state: 'failed',
        agentId: 'agent:conv-status-1:main',
        errorCode: 'EFFECT_RECONCILIATION_REQUIRED',
        summary: '',
      },
    ]

    rerender(
      <ChatLiveStatusBar
        conversationId="conv-status-1"
        conversation={makeConversation({ state: 'paused', turns: [pausedTurn] })}
        activeTurn={null}
        running={false}
        stopping={false}
        mode="idle"
        events={reconcileEvents}
        connection="degraded"
      />,
    )

    expect(screen.getByTestId('chat-live-status-bar')).toHaveAttribute('data-status-tone', 'error')
    expect(screen.getByTestId('chat-live-status-title')).toHaveTextContent('Execução pausada')
    expect(screen.getByTestId('chat-live-status-detail')).toHaveTextContent(/Reconciliação de efeito externo necessária/i)
    expect(screen.getByTestId('chat-live-status-reconnecting')).toHaveTextContent('Reconectando…')
  })

  it('keeps "Sua vez" in waiting tone with subagent chip when main turn finished while background subagents remain active', () => {
    setRunningSubagentIds('conv-status-1', ['agent:conv-status-1:sub-bg'])

    const { rerender } = render(
      <ChatLiveStatusBar
        conversationId="conv-status-1"
        conversation={makeConversation({ state: 'completed' })}
        activeTurn={null}
        running={false}
        stopping={false}
        mode="idle"
        events={[]}
      />,
    )

    expect(screen.getByTestId('chat-live-status-bar')).toHaveAttribute('data-status-tone', 'waiting')
    expect(screen.getByTestId('chat-live-status-title')).toHaveTextContent('Sua vez')
    expect(screen.getByTestId('chat-live-status-detail')).toHaveTextContent(
      '1 subagente trabalhando por baixo, pode falar comigo',
    )
    expect(screen.getByTestId('chat-live-status-subagents')).toHaveTextContent('1 em 2º plano')

    act(() => {
      setRunningSubagentIds('conv-status-1', ['agent:conv-status-1:sub-1', 'agent:conv-status-1:sub-2'])
    })
    rerender(
      <ChatLiveStatusBar
        conversationId="conv-status-1"
        conversation={makeConversation({ state: 'completed' })}
        activeTurn={null}
        running={false}
        stopping={false}
        mode="idle"
        events={[]}
      />,
    )

    expect(screen.getByTestId('chat-live-status-bar')).toHaveAttribute('data-status-tone', 'waiting')
    expect(screen.getByTestId('chat-live-status-title')).toHaveTextContent('Sua vez')
    expect(screen.getByTestId('chat-live-status-detail')).toHaveTextContent(
      '2 subagentes trabalhando por baixo, pode falar comigo',
    )
    expect(screen.getByTestId('chat-live-status-subagents')).toHaveTextContent('2 em 2º plano')

    rerender(
      <ChatLiveStatusBar
        conversationId="conv-status-1"
        conversation={makeConversation({ state: 'completed' })}
        activeTurn={null}
        running={false}
        stopping={false}
        mode="idle"
        events={[]}
        subagentDisplayMode="inline"
      />,
    )
    expect(screen.getByTestId('chat-live-status-subagents')).toHaveTextContent('2 subagentes')
  })

  it('renders calm waiting-background tone when running turn is only waiting on background subagents or processes', () => {
    const activeTurn = {
      turn_id: 'turn-bg-wait',
      state: 'running',
      created_at: '2026-12-19T10:00:00Z',
      started_at: '2026-12-19T10:00:00Z',
      finished_at: null,
      scheduled_by_schedule_id: null,
      code_mode: 'code' as const,
    }

    // 1. Lifecycle waiting_subagents (subagents), even while a child subagent emits tool events
    const waitingSubagentsEvents: ConversationActivityEvent[] = [
      {
        eventId: 'ev-wait-sub',
        cursor: '1',
        turnId: 'turn-bg-wait',
        type: 'turn.started',
        kind: 'lifecycle',
        state: 'waiting_agent',
        agentId: 'agent:conv-status-1:main',
        summary: 'Aguardando Antigravity',
        waitingSubagents: true,
        waitingAgents: ['Antigravity'],
        payload: { state: 'waiting_subagents', waiting_subagents: true, agents: ['Antigravity'] },
      },
      {
        eventId: 'ev-child-tool',
        cursor: '2',
        turnId: 'turn-bg-wait',
        type: 'tool.started',
        kind: 'tool',
        state: 'working',
        agentId: 'agent:conv-status-1:sub-1',
        parentAgentId: 'agent:conv-status-1:main',
        toolName: 'read_file',
        summary: 'Lendo arquivo no subagente',
      },
    ]

    const { rerender } = render(
      <ChatLiveStatusBar
        conversationId="conv-status-1"
        conversation={makeConversation({ state: 'running', turns: [activeTurn] })}
        activeTurn={activeTurn}
        running={true}
        stopping={false}
        mode="waiting_agent"
        events={waitingSubagentsEvents}
      />,
    )

    expect(screen.getByTestId('chat-live-status-bar')).toHaveAttribute('data-status-tone', 'waiting-background')
    expect(screen.getByTestId('chat-live-status-title')).toHaveTextContent('Esperando subagentes')
    expect(screen.getByTestId('chat-live-status-detail')).toHaveTextContent('Antigravity · não precisa responder')
    expect(liveStatusCss).toMatch(/\.chat-live-status\.is-waiting-background\s*\{[\s\S]*--orin-info-bg/)

    // 2. Lifecycle waiting_subagents carrying a background process label
    const waitingProcessLifecycleEvents: ConversationActivityEvent[] = [
      {
        eventId: 'ev-wait-proc-lc',
        cursor: '3',
        turnId: 'turn-bg-wait',
        type: 'turn.started',
        kind: 'lifecycle',
        state: 'waiting_agent',
        agentId: 'agent:conv-status-1:main',
        summary: 'Aguardando processo 4321 (render)',
        waitingSubagents: true,
        waitingAgents: ['processo 4321 (render)'],
        payload: { state: 'waiting_subagents', waiting_subagents: true, agents: ['processo 4321 (render)'] },
      },
    ]

    rerender(
      <ChatLiveStatusBar
        conversationId="conv-status-1"
        conversation={makeConversation({ state: 'running', turns: [activeTurn] })}
        activeTurn={activeTurn}
        running={true}
        stopping={false}
        mode="waiting_agent"
        events={waitingProcessLifecycleEvents}
      />,
    )

    expect(screen.getByTestId('chat-live-status-bar')).toHaveAttribute('data-status-tone', 'waiting-background')
    expect(screen.getByTestId('chat-live-status-title')).toHaveTextContent('Esperando um processo')
    expect(screen.getByTestId('chat-live-status-detail')).toHaveTextContent(
      'processo 4321 (render) · não precisa responder',
    )

    // 3. Active read_process_output waiting on a process
    const readProcessEvents: ConversationActivityEvent[] = [
      {
        eventId: 'ev-read-proc',
        cursor: '4',
        turnId: 'turn-bg-wait',
        type: 'tool.progressed',
        kind: 'tool',
        state: 'waiting_tool',
        agentId: 'agent:conv-status-1:main',
        toolName: 'read_process_output',
        summary: 'Aguardando o processo 9912',
        payload: { pid: 9912, block: true },
      },
    ]

    rerender(
      <ChatLiveStatusBar
        conversationId="conv-status-1"
        conversation={makeConversation({ state: 'running', turns: [activeTurn] })}
        activeTurn={activeTurn}
        running={true}
        stopping={false}
        mode="terminal"
        events={readProcessEvents}
      />,
    )

    expect(screen.getByTestId('chat-live-status-bar')).toHaveAttribute('data-status-tone', 'waiting-background')
    expect(screen.getByTestId('chat-live-status-title')).toHaveTextContent('Esperando um processo')
    expect(screen.getByTestId('chat-live-status-detail')).toHaveTextContent('processo 9912 · não precisa responder')

    // 4. Active check_subagent waiting on a subagent
    const checkSubagentEvents: ConversationActivityEvent[] = [
      {
        eventId: 'ev-check-sub',
        cursor: '5',
        turnId: 'turn-bg-wait',
        type: 'tool.started',
        kind: 'tool',
        state: 'waiting_tool',
        agentId: 'agent:conv-status-1:main',
        toolName: 'check_subagent',
        summary: 'Aguardando explore-2',
        payload: { agent_id: 'explore-2' },
      },
    ]

    rerender(
      <ChatLiveStatusBar
        conversationId="conv-status-1"
        conversation={makeConversation({ state: 'running', turns: [activeTurn] })}
        activeTurn={activeTurn}
        running={true}
        stopping={false}
        mode="waiting_agent"
        events={checkSubagentEvents}
      />,
    )

    expect(screen.getByTestId('chat-live-status-bar')).toHaveAttribute('data-status-tone', 'waiting-background')
    expect(screen.getByTestId('chat-live-status-title')).toHaveTextContent('Esperando subagentes')
    expect(screen.getByTestId('chat-live-status-detail')).toHaveTextContent('explore-2 · não precisa responder')

    // 5. Once the wait tool finishes and main agent resumes normal work, falls back to normal "running"
    rerender(
      <ChatLiveStatusBar
        conversationId="conv-status-1"
        conversation={makeConversation({ state: 'running', turns: [activeTurn] })}
        activeTurn={activeTurn}
        running={true}
        stopping={false}
        mode="idle"
        events={[
          ...checkSubagentEvents,
          {
            eventId: 'ev-check-done',
            cursor: '6',
            turnId: 'turn-bg-wait',
            type: 'tool.finished',
            kind: 'tool',
            state: 'completed',
            agentId: 'agent:conv-status-1:main',
            toolName: 'check_subagent',
            summary: 'Recebeu a resposta de explore-2',
          },
        ]}
      />,
    )

    expect(screen.getByTestId('chat-live-status-bar')).toHaveAttribute('data-status-tone', 'running')
    expect(screen.getByTestId('chat-live-status-title')).toHaveTextContent('Trabalhando')
  })

  it('keeps cancelled turn state unchanged', () => {
    const cancelledTurn = {
      turn_id: 'turn-cancel',
      state: 'cancelled',
      created_at: '2026-12-19T10:00:00Z',
      started_at: '2026-12-19T10:00:00Z',
      finished_at: '2026-12-19T10:00:08Z',
      scheduled_by_schedule_id: null,
      code_mode: 'code' as const,
    }
    render(
      <ChatLiveStatusBar
        conversationId="conv-status-1"
        conversation={makeConversation({ state: 'cancelled', turns: [cancelledTurn] })}
        activeTurn={null}
        running={false}
        stopping={false}
        mode="cancelled"
        events={[]}
      />,
    )

    expect(screen.getByTestId('chat-live-status-bar')).toHaveAttribute('data-status-tone', 'cancelled')
    expect(screen.getByTestId('chat-live-status-title')).toHaveTextContent('Execução interrompida')
    expect(screen.getByTestId('chat-live-status-detail')).toHaveTextContent('Envie uma mensagem para continuar')
  })

  it('starts fallback clock at 0s/1s after being idle for several minutes instead of jumping by idle duration', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-19T10:00:00Z'))

    const { rerender } = render(
      <ChatLiveStatusBar
        conversationId="conv-status-1"
        conversation={makeConversation({ state: 'completed' })}
        activeTurn={null}
        running={false}
        stopping={false}
        mode="idle"
        events={[]}
      />,
    )

    expect(screen.getByTestId('chat-live-status-bar')).toHaveAttribute('data-status-tone', 'waiting')

    // Conversation sits idle for 5 full minutes
    act(() => {
      vi.advanceTimersByTime(5 * 60 * 1000)
    })

    // New turn starts running before activeTurn.started_at arrives
    rerender(
      <ChatLiveStatusBar
        conversationId="conv-status-1"
        conversation={makeConversation({ state: 'running' })}
        activeTurn={null}
        running={true}
        stopping={false}
        mode="thinking"
        events={[]}
      />,
    )

    expect(screen.getByTestId('chat-live-status-clock')).toHaveTextContent('0s')

    act(() => {
      vi.advanceTimersByTime(1000)
    })

    expect(screen.getByTestId('chat-live-status-clock')).toHaveTextContent('1s')
  })

  it('filters ConversationPane pulseDetailFromEvents to activeTurn.turn_id so stale details from a previous turn never leak', async () => {
    const fetchImpl = vi.fn<typeof fetch>(async (input) => {
      const url = typeof input === 'string' ? input : String(input)
      if (url.includes('/events?')) {
        const body = new ReadableStream<Uint8Array>({ start() {} })
        return new Response(body, { headers: { 'Content-Type': 'text/event-stream' } })
      }
      if (url.includes('/v1/conversations/conv-stale')) {
        if (url.endsWith('/agent-runs')) {
          return new Response(JSON.stringify({ conversation_id: 'conv-stale', runs: [] }), {
            headers: { 'Content-Type': 'application/json' },
          })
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
            conversation_id: 'conv-stale',
            title: 'Filtro de turno ativo',
            mode: 'code',
            state: 'running',
            provider: 'openai',
            model_id: 'gpt-test',
            project_id: null,
            messages: [
              {
                message_id: 'm-1',
                turn_id: 'turn-1',
                role: 'assistant',
                content: 'Turno anterior concluído.',
                status: 'completed',
                retryable: false,
              },
              {
                message_id: 'm-2',
                turn_id: 'turn-2',
                role: 'assistant',
                content: '',
                status: 'streaming',
                retryable: false,
              },
            ],
            activities: [
              {
                event_id: 'ev-old-stalled',
                event_type: 'agent.stalled',
                sequence: 1,
                turn_id: 'turn-1',
                agent_id: 'agent:conv-stale:sub-old',
                agent_name: 'SubagenteAntigo',
                summary: 'SubagenteAntigo travado',
                occurred_at: '2026-12-19T10:00:10Z',
                payload: { stalled: true, agent_id: 'agent:conv-stale:sub-old' },
              },
              {
                event_id: 'ev-new-start',
                event_type: 'turn.started',
                sequence: 2,
                turn_id: 'turn-2',
                agent_id: 'agent:conv-stale:main',
                summary: 'Iniciado',
                occurred_at: '2026-12-19T10:05:00Z',
                payload: {},
              },
            ],
            turns: [
              {
                turn_id: 'turn-1',
                state: 'completed',
                created_at: '2026-12-19T10:00:00Z',
                started_at: '2026-12-19T10:00:00Z',
                finished_at: '2026-12-19T10:01:00Z',
                scheduled_by_schedule_id: null,
                code_mode: 'code',
              },
              {
                turn_id: 'turn-2',
                state: 'running',
                created_at: '2026-12-19T10:05:00Z',
                started_at: '2026-12-19T10:05:00Z',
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
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:49200', fetchImpl })

    render(
      <I18nProvider initialLocale="pt-BR">
        <MemoryRouter>
          <ConversationPane conversationId="conv-stale" client={client} variant="page" />
        </MemoryRouter>
      </I18nProvider>,
    )

    await screen.findByText('Turno anterior concluído.')
    const detailEl = screen.getByTestId('chat-live-status-detail')
    expect(detailEl.textContent).not.toContain('SubagenteAntigo travado')
  })
})
