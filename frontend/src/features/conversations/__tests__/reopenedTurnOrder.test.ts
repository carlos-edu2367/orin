import { describe, expect, it } from 'vitest'
import { activityReducer, createActivityState } from '../activityReducer'
import type { ConversationActivityEvent } from '../activityTypes'
import { buildMessageTimelines } from '../turnTimelineFold'

const TURN = 'turn-long'
const MESSAGE = 'msg-long'
const FIRST = 'Vou olhar os arquivos.'
const FINAL = 'Pronto, terminei tudo.'

function event(position: number, patch: Partial<ConversationActivityEvent>): ConversationActivityEvent {
  return {
    eventId: `ev-${position}`,
    cursor: `a.${position}`,
    type: 'tool.finished',
    kind: 'tool',
    state: 'completed',
    summary: `Passo ${position}`,
    turnId: TURN,
    occurredAt: new Date(Date.UTC(2026, 0, 1, 0, 0, position)).toISOString(),
    ...patch,
  } as ConversationActivityEvent
}

const text = (position: number, content: string) =>
  event(position, { type: 'assistant.delta', kind: 'message', content, messageId: MESSAGE, segmentId: `text:${position}`, summary: 'Resposta' })

const TURN_EVENTS = [
  text(1, FIRST),
  event(2, { toolName: 'run_command', invocationId: 'call-2', label: 'passo dois' }),
  event(3, { toolName: 'run_command', invocationId: 'call-3', label: 'passo tres' }),
  text(4, 'Agora confiro.'),
  event(5, { toolName: 'run_command', invocationId: 'call-5', label: 'passo cinco' }),
  text(6, FINAL),
]

function reopen(cached: ConversationActivityEvent[], snapshot = TURN_EVENTS) {
  const hydrated = activityReducer(createActivityState(), { type: 'snapshot', events: cached, cursor: 'a.6' })
  return activityReducer(hydrated, { type: 'reconcile_snapshot', events: snapshot, cursor: 'a.6', conversationState: 'completed' })
}

function shownTexts(events: ConversationActivityEvent[]) {
  const { timelines } = buildMessageTimelines(
    [{ message_id: MESSAGE, role: 'assistant', content: `${FIRST}Agora confiro.${FINAL}`, turn_id: TURN, status: 'completed' }],
    events,
    new Map(),
  )
  return timelines.get(MESSAGE) ?? []
}

describe('reopening a tab whose cache lost the start of a long turn', () => {
  it.each([1, 2, 3, 4, 5])('keeps the final answer last when the cache starts after step %i', (cut) => {
    const state = reopen(TURN_EVENTS.slice(cut))
    expect(state.events.map((item) => item.eventId)).toEqual(TURN_EVENTS.map((item) => item.eventId))
    const last = shownTexts(state.events).at(-1)
    expect(last).toMatchObject({ kind: 'text', content: FINAL })
  })

  it('still adds what happened while the tab was closed after what it already had', () => {
    const state = reopen(TURN_EVENTS.slice(0, 3))
    expect(state.events.map((item) => item.eventId)).toEqual(TURN_EVENTS.map((item) => item.eventId))
  })

  it('puts an older turn before the one on screen', () => {
    const older = event(0, { eventId: 'older', cursor: 'a.0', turnId: 'turn-old' })
    const state = reopen(TURN_EVENTS, [older, ...TURN_EVENTS])
    expect(state.events[0]?.eventId).toBe('older')
  })

  it('keeps an event with an unreadable cursor at the end', () => {
    const odd = event(9, { eventId: 'odd', cursor: 'sem-ordem' })
    const state = reopen(TURN_EVENTS, [...TURN_EVENTS, odd])
    expect(state.events.at(-1)?.eventId).toBe('odd')
  })
})
