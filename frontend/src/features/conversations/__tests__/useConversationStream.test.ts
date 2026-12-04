import { describe, expect, it, vi } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { useRef, useState } from 'react'
import type { ApiClient } from '../../../api/client'
import type { Conversation, ConversationMode } from '../../../api/conversations'
import type { CodePermissionMode } from '../../../api/codeMode'
import { useConversationStream, isResyncError, conversationLoadHeadline } from '../hooks/useConversationStream'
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
})
