import { describe, expect, it } from 'vitest'
import { renderHook } from '@testing-library/react'
import type { Conversation } from '../../../api/conversations'
import type { ConversationActivityEvent } from '../activityTypes'
import { useTurnProjection } from '../hooks/useTurnProjection'

describe('useTurnProjection (Etapa 3.16)', () => {
  it('projects claimed message timelines, filters speak.* events, and preserves unclaimedEvents for active turns', () => {
    const conversation: Conversation = {
      conversation_id: 'conv-1',
      title: 'Test',
      state: 'running',
      mode: 'chat',
      permission_mode: 'ask_permissions',
      provider: 'anthropic',
      model_id: 'claude-sonnet-4-5',
      messages: [
        { message_id: 'm1', sequence: 1, role: 'user', content: 'Run tests', status: 'completed', retryable: false, attachments: [], command: null, turn_id: 't1' },
        { message_id: 'm2', sequence: 2, role: 'assistant', content: 'Done.', status: 'completed', retryable: false, attachments: [], command: null, turn_id: 't1' },
      ],
      turns: [
        { turn_id: 't1', state: 'completed', created_at: '2026-12-01T10:00:00Z', started_at: null, finished_at: null, scheduled_by_schedule_id: null, code_mode: null },
        { turn_id: 't2', state: 'running', created_at: '2026-12-01T10:05:00Z', started_at: null, finished_at: null, scheduled_by_schedule_id: null, code_mode: null },
      ],
      activities: [],
      activity_cursor: '3',
      workspace: { kind: 'managed', path: null, folderName: null, scope: 'chat', projectName: null },
      context_usage: null,
    }

    const events: ConversationActivityEvent[] = [
      {
        eventId: 'ev-speak',
        cursor: '1',
        type: 'speak.delta',
        kind: 'lifecycle',
        state: 'working',
        agentId: 'main',
        turnId: 't1',
        summary: 'voice',
        occurredAt: '2026-12-01T10:00:01Z',
      },
      {
        eventId: 'ev-claimed',
        cursor: '2',
        type: 'tool.finished',
        kind: 'tool',
        state: 'completed',
        agentId: 'main',
        turnId: 't1',
        toolName: 'run_command',
        summary: 'Ran pytest',
        occurredAt: '2026-12-01T10:00:02Z',
      },
      {
        eventId: 'ev-unclaimed',
        cursor: '3',
        type: 'tool.started',
        kind: 'tool',
        state: 'working',
        agentId: 'main',
        turnId: 't2',
        toolName: 'read_file',
        summary: 'Reading file',
        occurredAt: '2026-12-01T10:05:01Z',
      },
    ]

    const { result } = renderHook(() =>
      useTurnProjection({
        conversation,
        events,
        answerQueueIds: new Set(),
        answeredQuestionEventIds: new Set(),
        cancelledTurnIds: new Set(),
        resolvedPermissionDecisions: new Map(),
        decidedPlanKeys: new Set(),
        pendingUserMessage: null,
        visibleMessageCount: 40,
        terminalConversationState: () => null,
      }),
    )

    expect(result.current.consolidatedEvents.some((e) => e.eventId === 'ev-speak')).toBe(false)
    expect(result.current.claimedTurnIds.has('t1')).toBe(true)
    expect(result.current.timelinesByMessage.get('m2')?.length).toBeGreaterThan(0)
    expect(result.current.unclaimedEvents.map((e) => e.eventId)).toEqual(['ev-unclaimed'])
  })
})
