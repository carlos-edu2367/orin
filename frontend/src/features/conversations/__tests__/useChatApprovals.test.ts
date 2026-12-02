import { describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { useRef, useState } from 'react'
import type { ApiClient } from '../../../api/client'
import type { ActivityStoreState } from '../activityReducer'
import type { ConversationActivityEvent } from '../activityTypes'
import { useChatApprovals } from '../hooks/useChatApprovals'

describe('useChatApprovals (Etapa 3.17)', () => {
  it('tracks hasPendingApproval and resolves allow_conversation decision with grant refresh', async () => {
    const requestMock = vi.fn(async ({ path, parse }: { path: string; parse: (v: unknown) => unknown }) => {
      if (path.endsWith('/permission-grants')) {
        return parse({ grants: [{ grant_id: 'g1', tool_name: 'run_command', scope: 'conversation', created_at: '2026-12-01T10:00:00Z' }] })
      }
      return parse({ ok: true })
    })
    const client = {
      request: requestMock,
      createMutationIntent: () => ({ idempotencyKey: 'k1' }),
    } as unknown as ApiClient

    const permEvent: ConversationActivityEvent = {
      eventId: 'ev-perm',
      cursor: '1',
      type: 'tool.permission_required',
      kind: 'tool',
      state: 'waiting_user',
      agentId: 'main',
      turnId: 'turn-1',
      summary: 'Run command',
      occurredAt: '2026-12-01T10:00:00Z',
      toolPermission: {
        requestId: 'req-1',
        toolName: 'run_command',
        command: 'pytest',
        turnId: 'turn-1',
        state: 'pending',
      },
    }

    const activity: ActivityStoreState = {
      events: [permEvent],
      cursor: '1',
      connection: 'live',
      resyncRequired: false,
      todos: [],
      activePhase: null,
      status: 'running',
      pipelines: {},
    }

    const { result } = renderHook(() => {
      const [resolved, setResolved] = useState<Map<string, 'allowed' | 'denied'>>(() => new Map())
      const [decidedPlans, setDecidedPlans] = useState<Set<string>>(() => new Set())
      const [answered, setAnswered] = useState<ReadonlySet<string>>(() => new Set())
      const [, setQIds] = useState<ReadonlySet<string>>(() => new Set())
      const [, setPendingMsg] = useState<null>(null)
      const [, setChats] = useState<Array<{ conversation_id: string; title: string; state: string }>>([])
      const [, setError] = useState<string | null>(null)
      const pendingRef = useRef({ conversationId: 'conv-1', pending: false })

      return useChatApprovals({
        client,
        conversationId: 'conv-1',
        conversation: null,
        activity,
        activeTurn: null,
        running: false,
        codePermissionMode: 'ask_permissions',
        changeCodePermissionMode: vi.fn(),
        openQuestionTurnIds: new Set(['turn-1']),
        closedQuestionEventIds: answered,
        cancelledTurnIds: new Set(),
        decidedPlanKeys: decidedPlans,
        resolvedPermissionDecisions: resolved,
        setResolvedPermissionDecisions: setResolved,
        setDecidedPlanKeys: setDecidedPlans,
        setAnsweredQuestionEventIds: setAnswered,
        setAnswerQueueIds: setQIds,
        setPendingUserMessage: setPendingMsg as never,
        setChats,
        setError,
        pendingAttentionStateRef: pendingRef,
        isLiveTurn: () => false,
        sendChatMessage: vi.fn(async () => ({})),
        loadSnapshot: vi.fn(async () => ({}) as never),
        navigate: vi.fn(),
      })
    })

    expect(result.current.hasPendingApproval).toBe(true)
    expect(result.current.pendingToolPermissions).toHaveLength(1)

    await act(async () => {
      await result.current.submitToolPermissionDecision(permEvent, 'allow_conversation')
    })

    expect(result.current.pendingToolPermissions).toHaveLength(0)
    expect(requestMock).toHaveBeenCalledWith(
      expect.objectContaining({
        path: '/v1/conversations/conv-1/turns/turn-1/tool-permission',
        method: 'POST',
      }),
    )
  })
})
