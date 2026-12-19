import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Conversation } from '../../../api/conversations'
import type { ConversationActivityEvent } from '../activityTypes'
import { ChatLiveStatusBar, formatLiveDuration } from '../ChatLiveStatusBar'
import liveStatusCss from '../ChatLiveStatusBar.css?raw'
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

  it('renders discrete idle state when completed and waiting for the user', () => {
    render(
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

    expect(screen.getByTestId('chat-live-status-bar')).toHaveAttribute('data-status-tone', 'idle')
    expect(screen.getByTestId('chat-live-status-title')).toHaveTextContent('Pronto')
    expect(screen.getByTestId('chat-live-status-detail')).toHaveTextContent('Concluído · aguardando você')
    expect(screen.queryByTestId('chat-live-status-clock')).not.toBeInTheDocument()
  })

  it('highlights waiting_user and pending tool approval clearly', () => {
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
    expect(screen.getByTestId('chat-live-status-title')).toHaveTextContent('Aguardando sua resposta')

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
    expect(screen.getByTestId('chat-live-status-title')).toHaveTextContent('Aguardando sua aprovação')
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

  it('shows running subagents status even after main turn finishes when background subagents remain active', () => {
    setRunningSubagentIds('conv-status-1', ['agent:conv-status-1:sub-bg'])

    render(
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

    expect(screen.getByTestId('chat-live-status-bar')).toHaveAttribute('data-status-tone', 'running')
    expect(screen.getByTestId('chat-live-status-title')).toHaveTextContent('Subagentes trabalhando')
    expect(screen.getByTestId('chat-live-status-subagents')).toHaveTextContent('1 subagente')
  })
})
