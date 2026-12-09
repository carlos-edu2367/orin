import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { parseConversationActivityEvent } from '../../../api/conversations'
import { goalChipLabel, isGoalChipEvent, isRenderable, isUserQueuedInputEvent } from '../activitySummary'
import { TurnTimeline } from '../TurnTimeline'
import { isInternalSystemMessage } from '../internalMessages'

function goalEvent(id: string, type: string, payload: Record<string, unknown>, summary = '') {
  return parseConversationActivityEvent(
    { event_id: id, event_type: type, agent_id: 'agent:main', turn_id: 'turn-1', summary, payload },
    id,
  )
}

describe('/goal system chips in the conversation timeline', () => {
  it('draws goal.continued as "Objetivo: continuação N", already completed', () => {
    const event = goalEvent('g1', 'goal.continued', { run_id: 'r1', turn_index: 3, used_tokens: 1000, note: null }, 'Objetivo: continuação 3')
    expect(isGoalChipEvent(event)).toBe(true)
    expect(event.state).toBe('completed')
    expect(isRenderable(event, new Set())).toBe(true)
    render(<TurnTimeline events={[event]} conversationId="conv-1" mode="chat" />)
    const chip = screen.getByTestId('goal-chip')
    expect(chip).toHaveTextContent('Objetivo: continuação 3')
    expect(chip).toHaveAttribute('data-type', 'goal.continued')
  })

  it('draws goal.idle_nudged as "Sem ação há N min; o agente foi cutucado"', () => {
    const event = goalEvent('g2', 'goal.idle_nudged', { run_id: 'r1', minutes: 12, nudges: 1 })
    render(<TurnTimeline events={[event]} conversationId="conv-1" mode="chat" />)
    expect(screen.getByTestId('goal-chip')).toHaveTextContent('Sem ação há 12 min; o agente foi cutucado')
  })

  it('draws goal.retry_scheduled with the clock time of the next attempt', () => {
    const backoff = goalEvent('g3', 'goal.retry_scheduled', { run_id: 'r1', kind: 'backoff', error_code: 'PROVIDER_UNAVAILABLE', attempt: 2, next_attempt_at: '2026-12-09T15:30:00Z' })
    const quota = goalEvent('g4', 'goal.retry_scheduled', { run_id: 'r1', kind: 'quota', error_code: 'QUOTA_EXCEEDED', attempt: 1, next_attempt_at: '2026-12-09T18:05:00Z' })
    expect(goalChipLabel(backoff)).toMatch(/^Nova tentativa às \d{2}:\d{2} · falha temporária \(PROVIDER_UNAVAILABLE\)$/)
    expect(goalChipLabel(quota)).toMatch(/^Limite de uso; nova tentativa às \d{2}:\d{2}$/)
  })

  it('falls back to the server summary when the payload is incomplete', () => {
    const event = goalEvent('g5', 'goal.retry_scheduled', { run_id: 'r1' }, 'Falha temporária (X); nova tentativa às 10:00.')
    expect(goalChipLabel(event)).toBe('Falha temporária (X); nova tentativa às 10:00.')
  })

  it('keeps each chip as its own row: two nudges in one turn are two chips', () => {
    const events = [
      goalEvent('g6', 'goal.idle_nudged', { run_id: 'r1', minutes: 10, nudges: 1 }),
      goalEvent('g7', 'goal.idle_nudged', { run_id: 'r1', minutes: 10, nudges: 2 }),
    ]
    render(<TurnTimeline events={events} conversationId="conv-1" mode="chat" />)
    expect(screen.getAllByTestId('goal-chip')).toHaveLength(2)
  })

  it('never draws a queued [System · Goal] message as a bubble of the person', () => {
    const text = '[Sistema · Goal] Sem ação há 10 min. Volte ao trabalho.'
    expect(isInternalSystemMessage({ role: 'user', content: text })).toBe(true)
    const queued = parseConversationActivityEvent(
      { event_id: 'q1', event_type: 'turn.queued_input', agent_id: 'agent:main', turn_id: 'turn-1', summary: 'Mensagem na fila', payload: { queue_id: 'q-1', queued_text: text } },
      'q1',
    )
    expect(isUserQueuedInputEvent(queued)).toBe(false)
    render(<TurnTimeline events={[queued]} conversationId="conv-1" mode="chat" />)
    expect(screen.queryByTestId('queued-user-message')).not.toBeInTheDocument()
    expect(screen.queryByText(/Volte ao trabalho/)).not.toBeInTheDocument()
  })

  it('still draws a real queued message of the person as a bubble', () => {
    const queued = parseConversationActivityEvent(
      { event_id: 'q2', event_type: 'turn.queued_input', agent_id: 'agent:main', turn_id: 'turn-1', summary: '', payload: { queue_id: 'q-2', queued_text: 'Rode os testes de novo' } },
      'q2',
    )
    expect(isUserQueuedInputEvent(queued)).toBe(true)
  })
})
