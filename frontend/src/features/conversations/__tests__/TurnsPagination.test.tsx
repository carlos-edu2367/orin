import { describe, expect, it, vi } from 'vitest'
import type { ApiClient } from '../../../api/client'
import { getConversationTurnsPage } from '../../../api/conversations'
import { activityReducer, type ActivityStoreState } from '../activityReducer'
import type { ConversationActivityEvent } from '../activityTypes'

function baseState(): ActivityStoreState {
  return {
    events: [],
    cursor: '0',
    connection: 'snapshot',
    resyncRequired: false,
    todos: [],
    activePhase: null,
    status: 'idle',
    pipelines: {},
    unclaimedEvents: [],
  }
}

describe('TurnsPagination (R-44)', () => {
  it('fetches /turns with before_turn_id cursor and parses unclaimedEvents and oldest_turn_cursor', async () => {
    const requestMock = vi.fn(async ({ parse }: { parse: (v: unknown) => unknown }) =>
      parse({
        turns: [
          { id: 12, turn_id: 'turn-12', state: 'completed', created_at: '2026-12-01T10:00:00Z' },
          { id: 13, turn_id: 'turn-13', state: 'running', created_at: '2026-12-01T10:02:00Z' },
        ],
        messages: [
          { message_id: 'm12', sequence: 12, role: 'user', content: 'Oi', status: 'completed', retryable: false, turn_id: 'turn-12' },
        ],
        activities: [
          { event_id: 'ev-12', event_type: 'tool.finished', sequence: 12, cursor: '12', occurred_at: '2026-12-01T10:00:05Z', turn_id: 'turn-12', summary: 'Read file', payload: {} },
        ],
        unclaimedEvents: [
          { event_id: 'ev-live-13', event_type: 'tool.started', sequence: 13, cursor: '13', occurred_at: '2026-12-01T10:02:01Z', turn_id: 'turn-13', summary: 'Running live', payload: {} },
        ],
        has_more: true,
        oldest_turn_cursor: '12',
      }),
    )
    const client = { request: requestMock } as unknown as ApiClient

    const page = await getConversationTurnsPage(client, 'conv-9', { limit: 15, beforeTurnId: '20' })
    expect(requestMock).toHaveBeenCalledWith(
      expect.objectContaining({
        path: '/v1/conversations/conv-9/turns',
        query: { limit: 15, before_turn_id: '20' },
      }),
    )
    expect(page.has_more).toBe(true)
    expect(page.oldest_turn_cursor).toBe('12')
    expect(page.turns).toHaveLength(2)
    expect(page.unclaimedEvents).toHaveLength(1)
    expect(page.unclaimedEvents[0]?.eventId).toBe('ev-live-13')
  })

  it('prepends older turn events idempotently and tracks unclaimedEvents in activityReducer', () => {
    const olderEv: ConversationActivityEvent = {
      eventId: 'ev-older-1',
      cursor: '1',
      type: 'tool.finished',
      kind: 'tool',
      state: 'completed',
      agentId: 'main',
      turnId: 'turn-1',
      summary: 'Old step',
      occurredAt: '2026-12-01T09:00:00Z',
    }
    const liveEv: ConversationActivityEvent = {
      eventId: 'ev-live-9',
      cursor: '9',
      type: 'tool.started',
      kind: 'tool',
      state: 'working',
      agentId: 'main',
      turnId: 'turn-9',
      summary: 'Live step',
      occurredAt: '2026-12-01T10:00:00Z',
    }

    let state = activityReducer(baseState(), { type: 'set_unclaimed_events', events: [liveEv] })
    expect(state.unclaimedEvents).toHaveLength(1)
    expect(state.events.some((e) => e.eventId === 'ev-live-9')).toBe(true)

    state = activityReducer(state, { type: 'prepend_older', events: [olderEv] })
    state = activityReducer(state, { type: 'prepend_older', events: [olderEv] })
    const olderMatches = state.events.filter((e) => e.eventId === 'ev-older-1')
    expect(olderMatches).toHaveLength(1)
  })
})
