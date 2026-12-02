import { act, renderHook, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { useCallback, useRef, useState } from 'react'
import type { ApiClient } from '../../../api/client'
import type { CodePermissionMode } from '../../../api/codeMode'
import type { Conversation, ConversationMessage, ConversationMode, ConversationTurn } from '../../../api/conversations'
import { useConversationStream } from '../hooks/useConversationStream'

vi.mock('../../../api/conversations', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../api/conversations')>()
  return {
    ...actual,
    streamConversationEvents: vi.fn(async () => {}),
  }
})

function buildDataset(spec: Array<[number, number]>): {
  turns: Array<ConversationTurn & { id: number }>
  messages: ConversationMessage[]
} {
  const turns: Array<ConversationTurn & { id: number }> = []
  const messages: ConversationMessage[] = []
  let seq = 0
  for (const [ti, count] of spec) {
    const turnId = `t-${ti}`
    turns.push({
      id: ti,
      turn_id: turnId,
      state: 'completed',
      scheduled_by_schedule_id: null,
      code_mode: null,
      created_at: `2026-12-02T12:${String(ti).padStart(2, '0')}:00.000Z`,
      started_at: `2026-12-02T12:${String(ti).padStart(2, '0')}:00.000Z`,
      finished_at: `2026-12-02T12:${String(ti).padStart(2, '0')}:30.000Z`,
    })
    for (let mi = 0; mi < count; mi += 1) {
      seq += 1
      messages.push({
        message_id: `m-${ti}-${mi}`,
        sequence: seq,
        role: mi % 2 === 0 ? 'user' : 'assistant',
        content: `msg ${ti}.${mi}`,
        status: 'completed',
        retryable: false,
        attachments: [],
        command: null,
        turn_id: turnId,
      })
    }
  }
  return { turns, messages }
}

function makeMockClient(
  conversationId: string,
  allTurns: Array<ConversationTurn & { id: number }>,
  allMessages: ConversationMessage[],
  initialCount = 30,
): ApiClient {
  const turnPkById = new Map(allTurns.map((t) => [t.turn_id, t.id]))
  const initialSlice = allMessages.slice(-initialCount)
  const initialTurns = [allTurns[allTurns.length - 1]]
  return {
    request: vi.fn(async ({ path, query, parse }) => {
      if (path === `/v1/conversations/${conversationId}`) {
        return parse({
          conversation_id: conversationId,
          title: 'Giant',
          state: 'completed',
          mode: 'chat',
          provider: 'openai',
          model_id: 'gpt-5',
          messages: initialSlice,
          turns: initialTurns,
          activities: [],
          activity_cursor: '0',
          has_older_messages: allMessages.length > initialSlice.length,
          oldest_message_sequence: initialSlice[0]?.sequence ?? null,
          has_more_turns: false,
          oldest_turn_cursor: null,
          has_older_activities: false,
          oldest_activity_id: null,
        })
      }
      if (path === `/v1/conversations/${conversationId}/messages`) {
        const beforeSeq = Number(query?.before_sequence ?? 0)
        const limit = Number(query?.limit ?? 100)
        const older = allMessages.filter((m) => (m.sequence ?? 0) < beforeSeq)
        const pageMsgs = older.slice(Math.max(0, older.length - limit))
        const hasOlder = older.length > limit
        const prevExcluded = hasOlder ? older[older.length - limit - 1] : null
        const oldestSeq = hasOlder && pageMsgs.length > 0 ? (pageMsgs[0].sequence ?? null) : null
        const oldestTid = pageMsgs[0]?.turn_id ?? null
        const excludedTid = prevExcluded?.turn_id ?? null
        let hasMoreTurns = false
        let oldestTurnCursor: string | null = null
        if (hasOlder && oldestTid && oldestTid !== excludedTid) {
          const pk = turnPkById.get(oldestTid)
          if (pk !== undefined && allTurns.some((t) => t.id < pk)) {
            hasMoreTurns = true
            oldestTurnCursor = String(pk)
          }
        }
        const pageTurnIds = new Set(pageMsgs.map((m) => m.turn_id).filter(Boolean))
        return parse({
          messages: pageMsgs,
          turns: allTurns.filter((t) => pageTurnIds.has(t.turn_id)),
          has_older_messages: hasOlder,
          oldest_message_sequence: oldestSeq,
          has_more_turns: hasMoreTurns,
          oldest_turn_cursor: oldestTurnCursor,
        })
      }
      if (path === `/v1/conversations/${conversationId}/turns`) {
        const beforePk = Number(query?.before_turn_id ?? Number.MAX_SAFE_INTEGER)
        const limit = Number(query?.limit ?? 15)
        const olderTurns = allTurns.filter((t) => t.id < beforePk)
        const pageTurns = olderTurns.slice(Math.max(0, olderTurns.length - limit))
        const hasMore = olderTurns.length > limit
        const pageTurnIds = new Set(pageTurns.map((t) => t.turn_id))
        const pageMsgs = allMessages.filter((m) => m.turn_id && pageTurnIds.has(m.turn_id))
        return parse({
          turns: pageTurns,
          messages: pageMsgs,
          activities: [],
          unclaimed_events: [],
          has_more: hasMore,
          oldest_turn_cursor: pageTurns.length > 0 ? String(pageTurns[0].id) : null,
        })
      }
      if (path === '/v1/conversations') {
        return parse({ items: [] })
      }
      return parse({})
    }),
  } as unknown as ApiClient
}

function useTestStream(client: ApiClient, conversationId: string) {
  const [conversation, setConversation] = useState<Conversation | null>(null)
  const [, setChats] = useState<Array<{ conversation_id: string; title: string; state: string }>>([])
  const [, setError] = useState<string | null>(null)
  const [, setCodePermissionMode] = useState<CodePermissionMode>('ask_permissions')
  const [, setPushNotice] = useState<{ id: string; message: string } | null>(null)
  const dispatch = useCallback(() => {}, [])
  const terminalConversationState = useCallback(() => null, [])
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const pinnedRef = useRef(true)
  const pendingPrependScrollRef = useRef<{ scrollHeight: number; scrollTop: number; activityId?: number | null } | null>(null)
  const autoActivityBlockedIdRef = useRef<number | null>(null)
  const observedContentRef = useRef(new Set<string>())
  const userChangedPermissionRef = useRef(false)
  const conversationModeRef = useRef<ConversationMode>('chat')
  const projectIdRef = useRef<string | null>(null)
  const pendingAttentionStateRef = useRef({ conversationId, pending: false })
  const noticeSchedulerRef = useRef(null)
  const shownNoticesRef = useRef(new Set<string>())
  const codeNoticePrefsRef = useRef({
    notify_permissions: false,
    notify_completion: false,
    notification_sound: false,
  })

  const stream = useConversationStream({
    client,
    conversationId,
    loadAttempt: 0,
    codeSystemNotifications: false,
    dispatch,
    setConversation,
    setChats,
    setError,
    setCodePermissionMode,
    setPushNotice,
    terminalConversationState,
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
  return { conversation, stream }
}

describe('R4-B05 giant tail turn pagination via useConversationStream', () => {
  it('loads all 524 messages of [T1(2), T2(2), T3(520)] in strict chronological order without duplicates', async () => {
    const { turns, messages } = buildDataset([
      [1, 2],
      [2, 2],
      [3, 520],
    ])
    const client = makeMockClient('conv-520', turns, messages, 30)
    const { result } = renderHook(() => useTestStream(client, 'conv-520'))

    await waitFor(() => {
      expect(result.current.conversation?.messages).toHaveLength(30)
    })
    expect(result.current.stream.hasOlderMessages).toBe(true)
    expect(result.current.stream.hasMoreTurns).toBe(false)

    // Load older messages until start of T3 unlocks hasMoreTurns (or all messages loaded)
    let guard = 0
    while (result.current.stream.hasOlderMessages && !result.current.stream.hasMoreTurns && guard < 20) {
      guard += 1
      await act(async () => {
        await result.current.stream.loadOlderMessages()
      })
    }
    if (result.current.stream.hasMoreTurns) {
      await act(async () => {
        await result.current.stream.loadOlderTurns()
      })
    }
    while (result.current.stream.hasOlderMessages && guard < 30) {
      guard += 1
      await act(async () => {
        await result.current.stream.loadOlderMessages()
      })
    }

    const loaded = result.current.conversation?.messages ?? []
    expect(loaded).toHaveLength(524)
    expect(loaded.map((m) => m.sequence)).toEqual(Array.from({ length: 524 }, (_, idx) => idx + 1))
    expect(new Set(loaded.map((m) => m.message_id)).size).toBe(524)
    expect(result.current.stream.hasOlderMessages).toBe(false)
    expect(result.current.stream.hasMoreTurns).toBe(false)
  })

  it('loads all 600 messages of [T1(600)] in strict chronological order without duplicates', async () => {
    const { turns, messages } = buildDataset([[1, 600]])
    const client = makeMockClient('conv-600', turns, messages, 30)
    const { result } = renderHook(() => useTestStream(client, 'conv-600'))

    await waitFor(() => {
      expect(result.current.conversation?.messages).toHaveLength(30)
    })
    expect(result.current.stream.hasOlderMessages).toBe(true)
    expect(result.current.stream.hasMoreTurns).toBe(false)

    let guard = 0
    while (result.current.stream.hasOlderMessages && guard < 25) {
      guard += 1
      await act(async () => {
        await result.current.stream.loadOlderMessages()
      })
      expect(result.current.stream.hasMoreTurns).toBe(false)
    }

    const loaded = result.current.conversation?.messages ?? []
    expect(loaded).toHaveLength(600)
    expect(loaded.map((m) => m.sequence)).toEqual(Array.from({ length: 600 }, (_, idx) => idx + 1))
    expect(new Set(loaded.map((m) => m.message_id)).size).toBe(600)
    expect(result.current.stream.hasOlderMessages).toBe(false)
    expect(result.current.stream.hasMoreTurns).toBe(false)
  })
})
