import { describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { useRef, useState } from 'react'
import type { ApiClient } from '../../../api/client'
import { ApiError } from '../../../api/errors'
import { parseConversationActivityEvent } from '../../../api/conversations'
import type { ActivityStoreState } from '../activityReducer'
import type { ConversationActivityEvent } from '../activityTypes'
import { collectDurableSettledPermissions } from '../permissionState'
import { useChatApprovals } from '../hooks/useChatApprovals'
import { useTurnProjection } from '../hooks/useTurnProjection'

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

  it('evicts stale/expired permission cards settled by tool.permission_resolved or tool.finished (including reload without local state)', () => {
    const decisionRequired = parseConversationActivityEvent(
      {
        event_id: 'ev-req-prod',
        event_type: 'code_mode.decision_required',
        turn_id: 'turn-live',
        agent_id: 'agent:conv-1:main',
        summary: 'Aprovação necessária: Leitura de credenciais de produção',
        payload: {
          invocation_id: 'mcp_d97dd8653ca1',
          permission_request_id: 'perm_4da40d4635fa',
          tool_name: 'run_command',
          permission_request: {
            request_id: 'perm_4da40d4635fa',
            status: 'pending',
            tool_name: 'run_command',
            command: 'npx supabase projects api-keys --project-ref rqdvikmniagzppoeyscj',
            turn_id: 'turn-live',
            invocation_id: 'mcp_d97dd8653ca1',
            offers_standing_rule: false,
            sensitive: { kinds: ['credentials'], labels: ['Leitura de credenciais de produção'] },
          },
        },
      },
      'a.174',
    )

    // Case A: older DB record where timeout only emitted tool.finished (permission_request_id + invocation_id)
    const timedOutFinished = parseConversationActivityEvent(
      {
        event_id: 'ev-fin-prod',
        event_type: 'tool.finished',
        turn_id: 'turn-live',
        agent_id: 'agent:conv-1:main',
        summary: 'Confirmação necessária para produção/publicação',
        payload: {
          state: 'tool_finished',
          status: 'failed',
          tool_name: 'run_command',
          invocation_id: 'mcp_d97dd8653ca1',
          permission_request_id: 'perm_4da40d4635fa',
          error_code: 'PERMISSION_PRODUCTION_CONFIRMATION_REQUIRED',
        },
      },
      'a.175',
    )

    expect(timedOutFinished.payload?.permission_request_id).toBe('perm_4da40d4635fa')
    const settledFromFinish = collectDurableSettledPermissions([decisionRequired, timedOutFinished])
    expect(settledFromFinish.get('perm_4da40d4635fa')).toBe('denied')

    // Case B: explicit tool.permission_resolved (timeout / web / Discord)
    const resolvedByEvent = parseConversationActivityEvent(
      {
        event_id: 'ev-perm-res',
        event_type: 'tool.permission_resolved',
        turn_id: 'turn-live',
        agent_id: 'agent:conv-1:main',
        summary: 'Permissão resolvida (allow_once) para run_command',
        payload: {
          request_id: 'perm_4da40d4635fa',
          tool_name: 'run_command',
          decision: 'allow_once',
          channel: 'discord',
          status: 'resolved',
        },
      },
      'a.176',
    )
    expect(resolvedByEvent.payload?.request_id).toBe('perm_4da40d4635fa')
    expect(resolvedByEvent.payload?.decision).toBe('allow_once')
    expect(collectDurableSettledPermissions([decisionRequired, resolvedByEvent]).get('perm_4da40d4635fa')).toBe('allowed')

    const client = {
      request: vi.fn(async ({ parse }: { parse: (v: unknown) => unknown }) => parse({ grants: [] })),
      createMutationIntent: () => ({ idempotencyKey: 'k2' }),
    } as unknown as ApiClient

    const activity: ActivityStoreState = {
      events: [decisionRequired, timedOutFinished],
      cursor: 'a.175',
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

      const projection = useTurnProjection({
        conversation: {
          conversation_id: 'conv-1',
          title: 'Clickup',
          state: 'running',
          mode: 'code',
          permission_mode: 'full_autonomy',
          provider: 'google-antigravity',
          model_id: 'gemini-4-neon-xhigh',
          messages: [],
          turns: [
            {
              turn_id: 'turn-live',
              state: 'running',
              created_at: '2026-12-04T18:12:53Z',
              started_at: '2026-12-04T18:12:53Z',
              finished_at: null,
              scheduled_by_schedule_id: null,
              code_mode: 'code',
            },
          ],
          activities: activity.events,
          activity_cursor: 'a.175',
          workspace: { kind: 'local', path: '/repo', folderName: 'repo', scope: 'project', projectName: 'Clickup' },
          context_usage: null,
        },
        events: activity.events,
        pendingUserMessage: null,
        visibleMessageCount: 100,
        cancelledTurnIds: new Set(),
        decidedPlanKeys: decidedPlans,
        answeredQuestionEventIds: answered,
        answerQueueIds: new Set(),
        resolvedPermissionDecisions: resolved,
        terminalConversationState: () => null,
      })

      const approvals = useChatApprovals({
        client,
        conversationId: 'conv-1',
        conversation: null,
        activity,
        activeTurn: null,
        running: true,
        codePermissionMode: 'full_autonomy',
        changeCodePermissionMode: vi.fn(),
        openQuestionTurnIds: projection.openQuestionTurnIds,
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
        isLiveTurn: () => true,
        sendChatMessage: vi.fn(async () => ({})),
        loadSnapshot: vi.fn(async () => ({}) as never),
        navigate: vi.fn(),
      })
      return { projection, approvals }
    })

    expect(result.current.projection.openQuestionTurnIds.size).toBe(0)
    expect(result.current.approvals.pendingToolPermissions).toHaveLength(0)
    expect(result.current.approvals.hasPendingApproval).toBe(false)
    expect(result.current.projection.consolidatedEvents[0].toolPermission?.state).toBe('denied')
  })

  it('dismisses stale permission card and reconciles snapshot on 404/409, while allowing retry on transient 500', async () => {
    let failWith: ApiError = new ApiError({
      status: 409,
      code: 'permission_request_expired',
      category: 'CONFLICT',
      retryable: false,
    })
    const loadSnapshotMock = vi.fn(async () => ({}) as never)
    const client = {
      request: vi.fn(async ({ path, parse }: { path: string; parse: (v: unknown) => unknown }) => {
        if (path.endsWith('/permission-grants')) return parse({ grants: [] })
        throw failWith
      }),
      createMutationIntent: () => ({ idempotencyKey: 'k3' }),
    } as unknown as ApiClient

    const permEvent: ConversationActivityEvent = {
      eventId: 'ev-perm-stale',
      cursor: '1',
      type: 'code_mode.decision_required',
      kind: 'tool',
      state: 'waiting_user',
      agentId: 'main',
      turnId: 'turn-1',
      summary: 'Aprovar comando',
      occurredAt: '2026-12-04T18:16:49Z',
      toolPermission: {
        requestId: 'perm_stale_1',
        toolName: 'run_command',
        command: 'npx supabase projects api-keys',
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
      const [error, setError] = useState<string | null>(null)
      const pendingRef = useRef({ conversationId: 'conv-1', pending: false })

      const approvals = useChatApprovals({
        client,
        conversationId: 'conv-1',
        conversation: null,
        activity,
        activeTurn: null,
        running: true,
        codePermissionMode: 'full_autonomy',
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
        isLiveTurn: () => true,
        sendChatMessage: vi.fn(async () => ({})),
        loadSnapshot: loadSnapshotMock,
        navigate: vi.fn(),
      })
      return { approvals, error }
    })

    // 1. Transient 500 keeps card visible so the user can retry.
    failWith = new ApiError({ status: 500, code: 'internal_error', category: 'INTERNAL', retryable: true })
    await act(async () => {
      await result.current.approvals.handleResolveDockPermission('perm_stale_1', { behavior: 'allow', scope: 'once' })
    })
    expect(result.current.approvals.pendingToolPermissions).toHaveLength(1)
    expect(result.current.error).toBe('Não foi possível enviar a decisão de permissão. Tente novamente.')

    // 2. Non-retryable 409 expired dismisses the dead card and triggers snapshot reconciliation.
    failWith = new ApiError({ status: 409, code: 'permission_request_expired', category: 'CONFLICT', retryable: false })
    await act(async () => {
      await result.current.approvals.handleResolveDockPermission('perm_stale_1', { behavior: 'deny', scope: 'once' })
    })
    expect(result.current.approvals.pendingToolPermissions).toHaveLength(0)
    expect(loadSnapshotMock).toHaveBeenCalledWith(false)
    expect(result.current.error).toBe('Esta solicitação de permissão expirou ou já foi respondida.')
  })
})
