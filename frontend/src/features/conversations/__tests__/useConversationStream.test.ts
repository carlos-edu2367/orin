import { describe, expect, it, vi } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { useRef, useState } from 'react'
import type { ApiClient } from '../../../api/client'
import type { Conversation, ConversationMode } from '../../../api/conversations'
import type { CodePermissionMode } from '../../../api/codeMode'
import { useConversationStream, isResyncError, conversationLoadHeadline } from '../hooks/useConversationStream'
import {
  clearConversationSnapshotCache,
  getCachedConversationSnapshot,
  setCachedConversationSnapshot,
} from '../conversationSnapshotCache'
import { ApiError } from '../../../api/errors'

const NOOP_TERMINAL = () => null

describe('useConversationStream (Etapa 3.16)', () => {
  it('detects resync errors and formats load headlines accurately', () => {
    expect(isResyncError(new ApiError({ status: 409, code: 'cursor_expired' }))).toBe(true)
    expect(isResyncError(new ApiError({ status: 400, code: 'sequence_gap' }))).toBe(true)
    expect(isResyncError(new ApiError({ status: 500, code: 'internal' }))).toBe(false)
    expect(conversationLoadHeadline(new ApiError({ status: 404, code: 'not_found' }))).toContain('não está disponível')
  })

  it('loads initial snapshot, reconciles without rewinding cursor, and paginates turns idempotently', async () => {
    const dispatch = vi.fn()
    const requestMock = vi.fn(async ({ path, parse }: { path: string; parse: (v: unknown) => unknown }) => {
      if (path.endsWith('/turns')) {
        return parse({
          turns: [{ id: 1, turn_id: 't1', state: 'completed', created_at: '2026-12-01T09:00:00Z' }],
          messages: [{ message_id: 'm0', sequence: 1, role: 'user', content: 'Old', status: 'completed', retryable: false, turn_id: 't1' }],
          activities: [],
          unclaimedEvents: [],
          has_more: false,
          oldest_turn_cursor: null,
        })
      }
      if (path === '/v1/conversations') {
        return parse({ items: [] })
      }
      return parse({
        conversation_id: 'conv-1',
        title: 'Test',
        state: 'completed',
        mode: 'chat',
        permission_mode: 'ask_permissions',
        provider: 'anthropic',
        model_id: 'claude-sonnet-4-5',
        messages: [{ message_id: 'm1', sequence: 2, role: 'user', content: 'Hi', status: 'completed', retryable: false, turn_id: 't2' }],
        turns: [{ turn_id: 't2', state: 'completed', created_at: '2026-12-01T10:00:00Z' }],
        activities: [],
        activity_cursor: '42',
      })
    })
    const streamMock = vi.fn(async (_opts: unknown) => new Promise<Response>(() => {}))
    const client = { request: requestMock, stream: streamMock } as unknown as ApiClient

    const { result } = renderHook(() => {
      const [conversation, setConversation] = useState<Conversation | null>(null)
      const [, setChats] = useState<Array<{ conversation_id: string; title: string; state: string }>>([])
      const [, setError] = useState<string | null>(null)
      const [, setCodePerm] = useState<CodePermissionMode>('ask_permissions')
      const [, setPush] = useState<{ id: string; message: string } | null>(null)
      const scrollRef = useRef<HTMLDivElement | null>(null)
      const pinnedRef = useRef(true)
      const pendingPrependScrollRef = useRef(null)
      const autoActivityBlockedIdRef = useRef<number | null>(null)
      const observedContentRef = useRef(new Set<string>())
      const userChangedPermissionRef = useRef(false)
      const conversationModeRef = useRef<ConversationMode>('chat')
      const projectIdRef = useRef<string | null>(null)
      const pendingAttentionStateRef = useRef({ conversationId: 'conv-1', pending: false })
      const noticeSchedulerRef = useRef(null)
      const shownNoticesRef = useRef(new Set<string>())
      const codeNoticePrefsRef = useRef({ notify_permissions: true, notify_completion: true, notification_sound: false })

      const stream = useConversationStream({
        client,
        conversationId: 'conv-1',
        loadAttempt: 0,
        codeSystemNotifications: false,
        dispatch,
        setConversation,
        setChats,
        setError,
        setCodePermissionMode: setCodePerm,
        setPushNotice: setPush,
        terminalConversationState: NOOP_TERMINAL,
        scrollRef,
        pinnedRef,
        pendingPrependScrollRef,
        autoActivityBlockedIdRef,
        observedContentRef,
        userChangedPermissionRef,
        conversationModeRef,
        projectIdRef,
        pendingAttentionStateRef,
        noticeSchedulerRef,
        shownNoticesRef,
        codeNoticePrefsRef,
      })
      return { stream, conversation }
    })

    await waitFor(() => expect(result.current.stream.loading).toBe(false))
    expect(result.current.conversation?.conversation_id).toBe('conv-1')
    expect(result.current.stream.cursorRef.current).toBe('42')

    act(() => {
      result.current.stream.setHasMoreTurns(true)
      result.current.stream.setOldestTurnCursor('2')
    })
    await act(async () => {
      await result.current.stream.loadOlderTurns()
    })
    expect(result.current.conversation?.messages.map((m) => m.message_id)).toEqual(['m0', 'm1'])
    expect(result.current.stream.hasMoreTurns).toBe(false)
  })

  it('B-11: initializes hasMoreTurns and oldestTurnCursor directly from initial snapshot without manual setters', async () => {
    const dispatch = vi.fn()
    const requestMock = vi.fn(async ({ path, parse }: { path: string; parse: (v: unknown) => unknown }) => {
      if (path.endsWith('/turns')) {
        return parse({
          turns: [{ id: 1, turn_id: 't1', state: 'completed', created_at: '2026-12-01T09:00:00Z' }],
          messages: [{ message_id: 'm0', sequence: 1, role: 'user', content: 'Pre-turn', status: 'completed', retryable: false, turn_id: null }],
          activities: [],
          unclaimedEvents: [],
          has_more: false,
          oldest_turn_cursor: null,
        })
      }
      if (path === '/v1/conversations') {
        return parse({ items: [] })
      }
      return parse({
        conversation_id: 'conv-snap-pag',
        title: 'Paginated',
        state: 'completed',
        mode: 'chat',
        permission_mode: 'ask_permissions',
        provider: 'anthropic',
        model_id: 'claude-sonnet-4-5',
        messages: [{ message_id: 'm2', sequence: 3, role: 'user', content: 'Latest', status: 'completed', retryable: false, turn_id: 't2' }],
        turns: [{ turn_id: 't2', state: 'completed', created_at: '2026-12-01T10:00:00Z' }],
        has_more_turns: true,
        oldest_turn_cursor: '2',
        activities: [],
        activity_cursor: '10',
      })
    })
    const streamMock = vi.fn(async () => new Promise<Response>(() => {}))
    const client = { request: requestMock, stream: streamMock } as unknown as ApiClient

    const { result } = renderHook(() => {
      const [conversation, setConversation] = useState<Conversation | null>(null)
      const [, setChats] = useState<Array<{ conversation_id: string; title: string; state: string }>>([])
      const [, setError] = useState<string | null>(null)
      const [, setCodePerm] = useState<CodePermissionMode>('ask_permissions')
      const [, setPush] = useState<{ id: string; message: string } | null>(null)
      const scrollRef = useRef<HTMLDivElement | null>(null)
      const pinnedRef = useRef(true)
      const pendingPrependScrollRef = useRef(null)
      const autoActivityBlockedIdRef = useRef<number | null>(null)
      const observedContentRef = useRef(new Set<string>())
      const userChangedPermissionRef = useRef(false)
      const conversationModeRef = useRef<ConversationMode>('chat')
      const projectIdRef = useRef<string | null>(null)
      const pendingAttentionStateRef = useRef({ conversationId: 'conv-snap-pag', pending: false })
      const noticeSchedulerRef = useRef(null)
      const shownNoticesRef = useRef(new Set<string>())
      const codeNoticePrefsRef = useRef({ notify_permissions: true, notify_completion: true, notification_sound: false })

      const stream = useConversationStream({
        client,
        conversationId: 'conv-snap-pag',
        loadAttempt: 0,
        codeSystemNotifications: false,
        dispatch,
        setConversation,
        setChats,
        setError,
        setCodePermissionMode: setCodePerm,
        setPushNotice: setPush,
        terminalConversationState: NOOP_TERMINAL,
        scrollRef,
        pinnedRef,
        pendingPrependScrollRef,
        autoActivityBlockedIdRef,
        observedContentRef,
        userChangedPermissionRef,
        conversationModeRef,
        projectIdRef,
        pendingAttentionStateRef,
        noticeSchedulerRef,
        shownNoticesRef,
        codeNoticePrefsRef,
      })
      return { stream, conversation }
    })

    await waitFor(() => expect(result.current.stream.loading).toBe(false))
    expect(result.current.stream.hasMoreTurns).toBe(true)
    expect(result.current.stream.oldestTurnCursor).toBe('2')

    await act(async () => {
      await result.current.stream.loadOlderTurns()
    })
    expect(result.current.conversation?.messages.map((m) => m.message_id)).toEqual(['m0', 'm2'])
    expect(result.current.stream.hasMoreTurns).toBe(false)
  })

  it('passes AbortSignal and timeoutMs to initial snapshot and does NOT refetch when codeSystemNotifications toggles', async () => {
    const dispatch = vi.fn()
    const snapshotCalls: Array<{ signal?: AbortSignal; timeoutMs?: number }> = []
    const requestMock = vi.fn(
      async ({
        path,
        signal,
        timeoutMs,
        parse,
      }: {
        path: string
        signal?: AbortSignal
        timeoutMs?: number
        parse: (v: unknown) => unknown
      }) => {
        if (path === '/v1/conversations') {
          return parse({ items: [] })
        }
        snapshotCalls.push({ signal, timeoutMs })
        return parse({
          conversation_id: 'conv-stable',
          title: 'Stable',
          state: 'completed',
          mode: 'code',
          permission_mode: 'ask_permissions',
          provider: 'google-antigravity',
          model_id: 'gemini-4-neon-high',
          messages: [{ message_id: 'm1', sequence: 1, role: 'user', content: 'Oi', status: 'completed', retryable: false, turn_id: 't1' }],
          turns: [{ turn_id: 't1', state: 'completed', created_at: '2026-12-04T10:00:00Z' }],
          activities: [],
          activity_cursor: '1',
        })
      },
    )
    const streamMock = vi.fn(async () => new Promise<Response>(() => {}))
    const client = { request: requestMock, stream: streamMock } as unknown as ApiClient

    const { result, rerender } = renderHook(
      ({ notify }: { notify: boolean }) => {
        const [, setConversation] = useState<Conversation | null>(null)
        const [, setChats] = useState<Array<{ conversation_id: string; title: string; state: string }>>([])
        const [, setError] = useState<string | null>(null)
        const [, setCodePerm] = useState<CodePermissionMode>('ask_permissions')
        const [, setPush] = useState<{ id: string; message: string } | null>(null)
        const scrollRef = useRef<HTMLDivElement | null>(null)
        const pinnedRef = useRef(true)
        const pendingPrependScrollRef = useRef(null)
        const autoActivityBlockedIdRef = useRef<number | null>(null)
        const observedContentRef = useRef(new Set<string>())
        const userChangedPermissionRef = useRef(false)
        const conversationModeRef = useRef<ConversationMode>('code')
        const projectIdRef = useRef<string | null>(null)
        const pendingAttentionStateRef = useRef({ conversationId: 'conv-stable', pending: false })
        const noticeSchedulerRef = useRef(null)
        const shownNoticesRef = useRef(new Set<string>())
        const codeNoticePrefsRef = useRef({ notify_permissions: true, notify_completion: true, notification_sound: false })

        return useConversationStream({
          client,
          conversationId: 'conv-stable',
          loadAttempt: 0,
          codeSystemNotifications: notify,
          dispatch,
          setConversation,
          setChats,
          setError,
          setCodePermissionMode: setCodePerm,
          setPushNotice: setPush,
          terminalConversationState: NOOP_TERMINAL,
          scrollRef,
          pinnedRef,
          pendingPrependScrollRef,
          autoActivityBlockedIdRef,
          observedContentRef,
          userChangedPermissionRef,
          conversationModeRef,
          projectIdRef,
          pendingAttentionStateRef,
          noticeSchedulerRef,
          shownNoticesRef,
          codeNoticePrefsRef,
        })
      },
      { initialProps: { notify: false } },
    )

    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(snapshotCalls).toHaveLength(1)
    expect(snapshotCalls[0]?.signal).toBeInstanceOf(AbortSignal)
    expect(snapshotCalls[0]?.timeoutMs).toBeGreaterThan(0)

    // Toggling codeSystemNotifications (as getCodeModeSettings resolves after mount) must NOT refetch!
    rerender({ notify: true })
    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(snapshotCalls).toHaveLength(1)
    expect(conversationLoadHeadline(new ApiError({ status: 0, code: 'request_timeout' }))).toContain('demorou mais')
  })

  it('hydrates immediately from snapshot cache with loading=false, opens SSE from cached cursor, and reconciles silently', async () => {
    const dispatch = vi.fn()
    let resolveRevalidate!: (value: unknown) => void
    const revalidatePromise = new Promise<unknown>((resolve) => {
      resolveRevalidate = resolve
    })

    const requestMock = vi.fn(async ({ path, parse }: { path: string; parse: (v: unknown) => unknown }) => {
      if (path === '/v1/conversations') {
        return parse({ items: [] })
      }
      const raw = await revalidatePromise
      return parse(raw)
    })
    const streamMock = vi.fn(async () => new Promise<Response>(() => {}))
    const client = { request: requestMock, stream: streamMock } as unknown as ApiClient

    const cachedConversation: Conversation = {
      conversation_id: 'conv-cached',
      title: 'Cached Chat',
      state: 'completed',
      mode: 'code',
      permission_mode: 'accept_edits',
      provider: 'anthropic',
      model_id: 'claude-sonnet-4-5',
      workspace: {
        kind: 'managed',
        path: null,
        folderName: null,
        scope: 'chat',
        projectName: null,
      },
      context_usage: null,
      messages: [
        {
          message_id: 'm1',
          sequence: 1,
          role: 'user',
          content: 'Cached message',
          status: 'completed',
          retryable: false,
          turn_id: 't1',
          attachments: [],
          command: null,
        },
      ],
      turns: [
        {
          turn_id: 't1',
          state: 'completed',
          created_at: '2026-12-01T10:00:00Z',
          started_at: '2026-12-01T10:00:00Z',
          finished_at: '2026-12-01T10:00:01Z',
          scheduled_by_schedule_id: null,
          code_mode: 'code',
        },
      ],
      activities: [],
      activity_cursor: '25',
    }

    setCachedConversationSnapshot(client, 'conv-cached', {
      conversation: cachedConversation,
      events: [
        {
          eventId: 'evt-25',
          cursor: '25',
          type: 'turn.completed',
          kind: 'lifecycle',
          state: 'completed',
          agentId: 'agent:conv-cached:main',
          summary: 'Done',
          occurredAt: '2026-12-01T10:00:01Z',
        },
      ],
      cursor: '25',
      hasOlderActivities: true,
      oldestActivityId: 12,
      hasOlderMessages: true,
      oldestMessageSequence: 1,
      hasMoreTurns: true,
      oldestTurnCursor: '1',
    })

    const { result } = renderHook(() => {
      const [conversation, setConversation] = useState<Conversation | null>(null)
      const [, setChats] = useState<Array<{ conversation_id: string; title: string; state: string }>>([])
      const [error, setError] = useState<string | null>(null)
      const [codePerm, setCodePerm] = useState<CodePermissionMode>('ask_permissions')
      const [, setPush] = useState<{ id: string; message: string } | null>(null)
      const scrollRef = useRef<HTMLDivElement | null>(null)
      const pinnedRef = useRef(true)
      const pendingPrependScrollRef = useRef(null)
      const autoActivityBlockedIdRef = useRef<number | null>(null)
      const observedContentRef = useRef(new Set<string>())
      const userChangedPermissionRef = useRef(false)
      const conversationModeRef = useRef<ConversationMode>('code')
      const projectIdRef = useRef<string | null>(null)
      const pendingAttentionStateRef = useRef({ conversationId: 'conv-cached', pending: false })
      const noticeSchedulerRef = useRef(null)
      const shownNoticesRef = useRef(new Set<string>())
      const codeNoticePrefsRef = useRef({ notify_permissions: true, notify_completion: true, notification_sound: false })

      const stream = useConversationStream({
        client,
        conversationId: 'conv-cached',
        loadAttempt: 0,
        codeSystemNotifications: false,
        dispatch,
        setConversation,
        setChats,
        setError,
        setCodePermissionMode: setCodePerm,
        setPushNotice: setPush,
        terminalConversationState: NOOP_TERMINAL,
        scrollRef,
        pinnedRef,
        pendingPrependScrollRef,
        autoActivityBlockedIdRef,
        observedContentRef,
        userChangedPermissionRef,
        conversationModeRef,
        projectIdRef,
        pendingAttentionStateRef,
        noticeSchedulerRef,
        shownNoticesRef,
        codeNoticePrefsRef,
      })
      return { stream, conversation, error, codePerm }
    })

    // Immediately hydrated before getConversation resolves: zero blocking loading state.
    expect(result.current.stream.loading).toBe(false)
    expect(result.current.stream.loadFailure).toBeNull()
    expect(result.current.stream.cursorRef.current).toBe('25')
    expect(result.current.stream.hasOlderActivities).toBe(true)
    expect(result.current.stream.oldestActivityId).toBe(12)
    expect(result.current.stream.hasOlderMessages).toBe(true)
    expect(result.current.stream.oldestMessageSequence).toBe(1)
    expect(result.current.stream.hasMoreTurns).toBe(true)
    expect(result.current.stream.oldestTurnCursor).toBe('1')
    expect(result.current.stream.historicalMessageIds.has('m1')).toBe(true)

    await waitFor(() => {
      expect(result.current.conversation?.conversation_id).toBe('conv-cached')
      expect(streamMock).toHaveBeenCalledTimes(1)
    })
    expect(result.current.codePerm).toBe('accept_edits')
    expect(dispatch).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'snapshot', cursor: '25' }),
    )
    expect((streamMock.mock.calls[0] as unknown as [{ path?: string }])[0]?.path).toContain('?after=25')

    // Silent background revalidation reconciles new messages without resetting loading.
    await act(async () => {
      resolveRevalidate({
        conversation_id: 'conv-cached',
        title: 'Cached Chat',
        state: 'completed',
        mode: 'code',
        permission_mode: 'accept_edits',
        provider: 'anthropic',
        model_id: 'claude-sonnet-4-5',
        messages: [
          { message_id: 'm1', sequence: 1, role: 'user', content: 'Cached message', status: 'completed', retryable: false, turn_id: 't1' },
          { message_id: 'm2', sequence: 2, role: 'assistant', content: 'Fresh reply', status: 'completed', retryable: false, turn_id: 't1' },
        ],
        turns: [{ turn_id: 't1', state: 'completed', created_at: '2026-12-01T10:00:00Z' }],
        activities: [],
        activity_cursor: '26',
      })
      await Promise.resolve()
    })

    await waitFor(() => {
      expect(result.current.conversation?.messages.map((m) => m.message_id)).toEqual(['m1', 'm2'])
    })
    expect(result.current.stream.cursorRef.current).toBe('26')
    expect(result.current.stream.loadFailure).toBeNull()
    expect(result.current.error).toBeNull()
    expect(getCachedConversationSnapshot(client, 'conv-cached')?.conversation.messages.map((m) => m.message_id)).toEqual([
      'm1',
      'm2',
    ])
    clearConversationSnapshotCache(client)
  })

  it('keeps cached conversation visible without loadFailure when background revalidation times out or hits transient network error', async () => {
    const dispatch = vi.fn()
    const requestMock = vi.fn(async ({ path, parse }: { path: string; parse: (v: unknown) => unknown }) => {
      if (path === '/v1/conversations') {
        return parse({ items: [] })
      }
      throw new ApiError({ status: 0, code: 'request_timeout' })
    })
    const streamMock = vi.fn(async () => new Promise<Response>(() => {}))
    const client = { request: requestMock, stream: streamMock } as unknown as ApiClient

    setCachedConversationSnapshot(client, 'conv-timeout', {
      conversation: {
        conversation_id: 'conv-timeout',
        title: 'Still Visible',
        state: 'completed',
        mode: 'chat',
        permission_mode: 'ask_permissions',
        provider: 'openai',
        model_id: 'gpt-5',
        workspace: {
          kind: 'managed',
          path: null,
          folderName: null,
          scope: 'chat',
          projectName: null,
        },
        context_usage: null,
        messages: [
          {
            message_id: 'm1',
            sequence: 1,
            role: 'user',
            content: 'Keep me visible',
            status: 'completed',
            retryable: false,
            turn_id: 't1',
            attachments: [],
            command: null,
          },
        ],
        turns: [
          {
            turn_id: 't1',
            state: 'completed',
            created_at: '2026-12-01T10:00:00Z',
            started_at: '2026-12-01T10:00:00Z',
            finished_at: '2026-12-01T10:00:01Z',
            scheduled_by_schedule_id: null,
            code_mode: null,
          },
        ],
        activities: [],
        activity_cursor: '9',
      },
      events: [],
      cursor: '9',
      hasOlderActivities: false,
      oldestActivityId: null,
      hasOlderMessages: false,
      oldestMessageSequence: null,
      hasMoreTurns: false,
      oldestTurnCursor: null,
    })

    const { result } = renderHook(() => {
      const [conversation, setConversation] = useState<Conversation | null>(null)
      const [, setChats] = useState<Array<{ conversation_id: string; title: string; state: string }>>([])
      const [error, setError] = useState<string | null>(null)
      const [, setCodePerm] = useState<CodePermissionMode>('ask_permissions')
      const [, setPush] = useState<{ id: string; message: string } | null>(null)
      const scrollRef = useRef<HTMLDivElement | null>(null)
      const pinnedRef = useRef(true)
      const pendingPrependScrollRef = useRef(null)
      const autoActivityBlockedIdRef = useRef<number | null>(null)
      const observedContentRef = useRef(new Set<string>())
      const userChangedPermissionRef = useRef(false)
      const conversationModeRef = useRef<ConversationMode>('chat')
      const projectIdRef = useRef<string | null>(null)
      const pendingAttentionStateRef = useRef({ conversationId: 'conv-timeout', pending: false })
      const noticeSchedulerRef = useRef(null)
      const shownNoticesRef = useRef(new Set<string>())
      const codeNoticePrefsRef = useRef({ notify_permissions: true, notify_completion: true, notification_sound: false })

      const stream = useConversationStream({
        client,
        conversationId: 'conv-timeout',
        loadAttempt: 0,
        codeSystemNotifications: false,
        dispatch,
        setConversation,
        setChats,
        setError,
        setCodePermissionMode: setCodePerm,
        setPushNotice: setPush,
        terminalConversationState: NOOP_TERMINAL,
        scrollRef,
        pinnedRef,
        pendingPrependScrollRef,
        autoActivityBlockedIdRef,
        observedContentRef,
        userChangedPermissionRef,
        conversationModeRef,
        projectIdRef,
        pendingAttentionStateRef,
        noticeSchedulerRef,
        shownNoticesRef,
        codeNoticePrefsRef,
      })
      return { stream, conversation, error }
    })

    expect(result.current.stream.loading).toBe(false)
    await waitFor(() => expect(requestMock).toHaveBeenCalled())
    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(result.current.conversation?.title).toBe('Still Visible')
    expect(result.current.stream.loadFailure).toBeNull()
    expect(result.current.error).toBeNull()
    expect(getCachedConversationSnapshot(client, 'conv-timeout')).not.toBeNull()
    clearConversationSnapshotCache(client)
  })

  it('invalidates cache and shows unavailable error when background revalidation returns 404', async () => {
    const dispatch = vi.fn()
    const requestMock = vi.fn(async ({ path, parse }: { path: string; parse: (v: unknown) => unknown }) => {
      if (path === '/v1/conversations') {
        return parse({ items: [] })
      }
      throw new ApiError({ status: 404, code: 'not_found' })
    })
    let sseAborted = false
    const streamMock = vi.fn(async ({ signal }: { signal?: AbortSignal }) => {
      signal?.addEventListener('abort', () => {
        sseAborted = true
      })
      return new Promise<Response>(() => {})
    })
    const client = { request: requestMock, stream: streamMock } as unknown as ApiClient

    setCachedConversationSnapshot(client, 'conv-deleted', {
      conversation: {
        conversation_id: 'conv-deleted',
        title: 'Deleted',
        state: 'completed',
        mode: 'chat',
        permission_mode: 'ask_permissions',
        provider: 'openai',
        model_id: 'gpt-5',
        workspace: {
          kind: 'managed',
          path: null,
          folderName: null,
          scope: 'chat',
          projectName: null,
        },
        context_usage: null,
        messages: [],
        turns: [],
        activities: [],
        activity_cursor: '3',
      },
      events: [],
      cursor: '3',
      hasOlderActivities: false,
      oldestActivityId: null,
      hasOlderMessages: false,
      oldestMessageSequence: null,
      hasMoreTurns: false,
      oldestTurnCursor: null,
    })

    const { result, unmount } = renderHook(() => {
      const [conversation, setConversation] = useState<Conversation | null>(null)
      const [, setChats] = useState<Array<{ conversation_id: string; title: string; state: string }>>([])
      const [error, setError] = useState<string | null>(null)
      const [, setCodePerm] = useState<CodePermissionMode>('ask_permissions')
      const [, setPush] = useState<{ id: string; message: string } | null>(null)
      const scrollRef = useRef<HTMLDivElement | null>(null)
      const pinnedRef = useRef(true)
      const pendingPrependScrollRef = useRef(null)
      const autoActivityBlockedIdRef = useRef<number | null>(null)
      const observedContentRef = useRef(new Set<string>())
      const userChangedPermissionRef = useRef(false)
      const conversationModeRef = useRef<ConversationMode>('chat')
      const projectIdRef = useRef<string | null>(null)
      const pendingAttentionStateRef = useRef({ conversationId: 'conv-deleted', pending: false })
      const noticeSchedulerRef = useRef(null)
      const shownNoticesRef = useRef(new Set<string>())
      const codeNoticePrefsRef = useRef({ notify_permissions: true, notify_completion: true, notification_sound: false })

      const stream = useConversationStream({
        client,
        conversationId: 'conv-deleted',
        loadAttempt: 0,
        codeSystemNotifications: false,
        conversation,
        dispatch,
        setConversation,
        setChats,
        setError,
        setCodePermissionMode: setCodePerm,
        setPushNotice: setPush,
        terminalConversationState: NOOP_TERMINAL,
        scrollRef,
        pinnedRef,
        pendingPrependScrollRef,
        autoActivityBlockedIdRef,
        observedContentRef,
        userChangedPermissionRef,
        conversationModeRef,
        projectIdRef,
        pendingAttentionStateRef,
        noticeSchedulerRef,
        shownNoticesRef,
        codeNoticePrefsRef,
      })
      return { stream, conversation, error }
    })

    await waitFor(() => {
      expect(result.current.stream.loadFailure).toContain('não está disponível')
    })
    expect(getCachedConversationSnapshot(client, 'conv-deleted')).toBeNull()
    expect(sseAborted).toBe(true)

    // Unmounting after 404 must not re-populate the invalidated cache entry.
    unmount()
    expect(getCachedConversationSnapshot(client, 'conv-deleted')).toBeNull()
  })

  it('bypasses cache on manual retry (loadAttempt > 0) and hydrates when switching back to a cached conversationId', async () => {
    const dispatch = vi.fn()
    const fetchedIds: string[] = []
    const requestMock = vi.fn(async ({ path, parse }: { path: string; parse: (v: unknown) => unknown }) => {
      if (path === '/v1/conversations') {
        return parse({ items: [] })
      }
      const id = path.split('/').pop() ?? 'conv-a'
      fetchedIds.push(id)
      return parse({
        conversation_id: id,
        title: `Title ${id}`,
        state: 'completed',
        mode: 'chat',
        permission_mode: 'ask_permissions',
        provider: 'openai',
        model_id: 'gpt-5',
        messages: [
          { message_id: `m-${id}`, sequence: 1, role: 'user', content: `Hi ${id}`, status: 'completed', retryable: false, turn_id: `t-${id}` },
        ],
        turns: [{ turn_id: `t-${id}`, state: 'completed', created_at: '2026-12-01T10:00:00Z' }],
        activities: [],
        activity_cursor: id === 'conv-a' ? '11' : '22',
      })
    })
    const streamMock = vi.fn(async () => new Promise<Response>(() => {}))
    const client = { request: requestMock, stream: streamMock } as unknown as ApiClient

    const { result, rerender } = renderHook(
      ({ convId, attempt }: { convId: string; attempt: number }) => {
        const [conversation, setConversation] = useState<Conversation | null>(null)
        const [, setChats] = useState<Array<{ conversation_id: string; title: string; state: string }>>([])
        const [, setError] = useState<string | null>(null)
        const [, setCodePerm] = useState<CodePermissionMode>('ask_permissions')
        const [, setPush] = useState<{ id: string; message: string } | null>(null)
        const scrollRef = useRef<HTMLDivElement | null>(null)
        const pinnedRef = useRef(true)
        const pendingPrependScrollRef = useRef(null)
        const autoActivityBlockedIdRef = useRef<number | null>(null)
        const observedContentRef = useRef(new Set<string>())
        const userChangedPermissionRef = useRef(false)
        const conversationModeRef = useRef<ConversationMode>('chat')
        const projectIdRef = useRef<string | null>(null)
        const pendingAttentionStateRef = useRef({ conversationId: convId, pending: false })
        const noticeSchedulerRef = useRef(null)
        const shownNoticesRef = useRef(new Set<string>())
        const codeNoticePrefsRef = useRef({ notify_permissions: true, notify_completion: true, notification_sound: false })

        const stream = useConversationStream({
          client,
          conversationId: convId,
          loadAttempt: attempt,
          codeSystemNotifications: false,
          conversation,
          dispatch,
          setConversation,
          setChats,
          setError,
          setCodePermissionMode: setCodePerm,
          setPushNotice: setPush,
          terminalConversationState: NOOP_TERMINAL,
          scrollRef,
          pinnedRef,
          pendingPrependScrollRef,
          autoActivityBlockedIdRef,
          observedContentRef,
          userChangedPermissionRef,
          conversationModeRef,
          projectIdRef,
          pendingAttentionStateRef,
          noticeSchedulerRef,
          shownNoticesRef,
          codeNoticePrefsRef,
        })
        return { stream, conversation }
      },
      { initialProps: { convId: 'conv-a', attempt: 0 } },
    )

    await waitFor(() => expect(result.current.stream.loading).toBe(false))
    expect(result.current.conversation?.conversation_id).toBe('conv-a')

    // Switch to conv-b (cache miss -> loading=true then loads).
    rerender({ convId: 'conv-b', attempt: 0 })
    expect(result.current.stream.loading).toBe(true)
    await waitFor(() => expect(result.current.stream.loading).toBe(false))
    expect(result.current.conversation?.conversation_id).toBe('conv-b')

    // Switch back to conv-a (cache hit -> immediate loading=false).
    rerender({ convId: 'conv-a', attempt: 0 })
    expect(result.current.stream.loading).toBe(false)
    await waitFor(() => expect(result.current.conversation?.conversation_id).toBe('conv-a'))

    // Manual retry (loadAttempt > 0) bypasses cache and shows loading until fresh snapshot arrives.
    rerender({ convId: 'conv-a', attempt: 1 })
    expect(result.current.stream.loading).toBe(true)
    await waitFor(() => expect(result.current.stream.loading).toBe(false))
    expect(fetchedIds.filter((id) => id === 'conv-a').length).toBeGreaterThanOrEqual(3)
    clearConversationSnapshotCache(client)
  })
})
