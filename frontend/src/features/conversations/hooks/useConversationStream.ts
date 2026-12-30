import { useCallback, useEffect, useRef, useState, type Dispatch, type MutableRefObject, type SetStateAction } from 'react'
import type { ApiClient } from '../../../api/client'
import { ApiError } from '../../../api/errors'
import {
  getConversation,
  getConversationTurnsPage,
  listConversations,
  listOlderConversationActivities,
  listOlderConversationMessages,
  streamConversationEvents,
  type Conversation,
  type ConversationMode,
  type ConversationTurn,
} from '../../../api/conversations'
import { normalizeCodePermissionMode, type CodePermissionMode } from '../../../api/codeMode'
import { isCursorRegression, type ActivityAction } from '../activityReducer'
import type { ConversationActivityEvent } from '../activityTypes'
import {
  getCachedConversationSnapshot,
  invalidateConversationSnapshot,
  MAX_CACHED_EVENTS,
  setCachedConversationSnapshot,
  type CachedConversationEntry,
} from '../conversationSnapshotCache'
import { noticeForEvent, resolvePermissionRequestId } from '../../notifications/agentNotices'
import type { ConversationNoticeScheduler } from '../../notifications/replyNotice'
import { notifySystem, windowIsAway } from '../../notifications/systemNotify'
import { PULSE_UPDATED_EVENT } from '../../pulse/pulseNavigation'

function isFreshNotice(occurredAt?: string | null): boolean {
  if (!occurredAt) return true
  const parsed = Date.parse(occurredAt)
  return Number.isNaN(parsed) || Math.abs(Date.now() - parsed) <= 120_000
}

export const SNAPSHOT_MESSAGE_LIMIT = 50
export const SNAPSHOT_LOAD_TIMEOUT_MS = 20_000
export const INITIAL_MESSAGE_WINDOW = 40
export const MESSAGE_WINDOW_STEP = 40

export function conversationLoadHeadline(error: unknown): string {
  if (error instanceof ApiError && error.status === 404) return 'Esta conversa não está disponível neste workspace.'
  if (error instanceof ApiError && error.code === 'request_timeout') {
    return 'O carregamento da conversa demorou mais que o esperado. Tente novamente.'
  }
  if (error instanceof ApiError && (error.status === 0 || error.code === 'network_error')) {
    return 'Não foi possível alcançar o backend local. Confirme se o Orin está em execução.'
  }
  return 'A conversa não pôde ser carregada agora. Tente novamente.'
}

export function isResyncError(value: unknown): boolean {
  if (!(value instanceof ApiError)) return false
  const code = value.code.toLowerCase().replaceAll('-', '_')
  return (
    value.status === 409 ||
    code === 'cursor_invalid' ||
    code === 'invalid_cursor' ||
    code === 'cursor_expired' ||
    code === 'retention_expired' ||
    code === 'sequence_gap'
  )
}

export type CodeNoticePrefs = {
  notify_permissions: boolean
  notify_completion: boolean
  notification_sound: boolean
}

export type PendingPrependScroll = {
  scrollHeight: number
  scrollTop: number
  activityId?: number | null
}

export type UseConversationStreamOptions = {
  client: ApiClient
  conversationId: string
  loadAttempt: number
  codeSystemNotifications: boolean
  conversation?: Conversation | null
  activity?: { events: ConversationActivityEvent[]; cursor: string }
  dispatch: Dispatch<ActivityAction>
  setConversation: Dispatch<SetStateAction<Conversation | null>>
  setChats: Dispatch<SetStateAction<Array<{ conversation_id: string; title: string; state: string }>>>
  setError: Dispatch<SetStateAction<string | null>>
  setCodePermissionMode: Dispatch<SetStateAction<CodePermissionMode>>
  setPushNotice: Dispatch<SetStateAction<{ id: string; message: string } | null>>
  terminalConversationState: (event: ConversationActivityEvent) => Conversation['state'] | null
  scrollRef: MutableRefObject<HTMLDivElement | null>
  pinnedRef: MutableRefObject<boolean>
  pendingPrependScrollRef: MutableRefObject<PendingPrependScroll | null>
  autoActivityBlockedIdRef: MutableRefObject<number | null>
  observedContentRef: MutableRefObject<Set<string>>
  userChangedPermissionRef: MutableRefObject<boolean>
  conversationModeRef: MutableRefObject<ConversationMode>
  projectIdRef: MutableRefObject<string | null>
  pendingAttentionStateRef: MutableRefObject<{ conversationId: string; pending: boolean }>
  noticeSchedulerRef: MutableRefObject<ConversationNoticeScheduler | null>
  shownNoticesRef: MutableRefObject<Set<string>>
  codeNoticePrefsRef: MutableRefObject<CodeNoticePrefs>
}

function mergeReconciledConversation(
  current: Conversation | null,
  next: Conversation,
): { conversation: Conversation; adoptNextPagination: boolean } {
  if (!current || current.conversation_id !== next.conversation_id) {
    return { conversation: next, adoptNextPagination: true }
  }
  if (!next.has_older_messages) {
    return { conversation: next, adoptNextPagination: true }
  }
  const nextMsgIds = new Set(next.messages.map((m) => m.message_id))
  const firstNextSeq = next.messages[0]?.sequence
  const olderKept = current.messages.filter(
    (m) =>
      !nextMsgIds.has(m.message_id) &&
      (firstNextSeq === undefined || m.sequence === undefined || m.sequence < firstNextSeq),
  )
  if (olderKept.length === 0) {
    return { conversation: next, adoptNextPagination: true }
  }
  const nextTurnMap = new Map<string, ConversationTurn>(next.turns.map((t) => [t.turn_id, t]))
  const mergedTurns: ConversationTurn[] = []
  const seenTurnIds = new Set<string>()
  for (const t of current.turns) {
    const updated = nextTurnMap.get(t.turn_id) ?? t
    mergedTurns.push(updated)
    seenTurnIds.add(t.turn_id)
  }
  for (const t of next.turns) {
    if (!seenTurnIds.has(t.turn_id)) {
      mergedTurns.push(t)
    }
  }
  return {
    conversation: {
      ...next,
      messages: [...olderKept, ...next.messages],
      turns: mergedTurns,
    },
    adoptNextPagination: false,
  }
}

function mergeCachedEvents(
  current: ConversationActivityEvent[],
  incoming: ConversationActivityEvent[],
): ConversationActivityEvent[] {
  if (incoming.length === 0) return current
  if (current.length === 0) {
    return incoming.length > MAX_CACHED_EVENTS ? incoming.slice(-MAX_CACHED_EVENTS) : incoming.slice()
  }
  const incomingById = new Map<string, ConversationActivityEvent>()
  for (const item of incoming) incomingById.set(item.eventId, item)
  const merged: ConversationActivityEvent[] = []
  const seen = new Set<string>()
  for (const item of current) {
    const replacement = incomingById.get(item.eventId)
    merged.push(replacement ?? item)
    seen.add(item.eventId)
  }
  for (const item of incoming) {
    if (!seen.has(item.eventId)) {
      merged.push(item)
      seen.add(item.eventId)
    }
  }
  return merged.length > MAX_CACHED_EVENTS ? merged.slice(-MAX_CACHED_EVENTS) : merged
}

export function useConversationStream({
  client,
  conversationId,
  loadAttempt,
  codeSystemNotifications,
  conversation,
  activity,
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
}: UseConversationStreamOptions) {
  const [initialCached] = useState<CachedConversationEntry | null>(() =>
    loadAttempt === 0 ? getCachedConversationSnapshot(client, conversationId) : null,
  )
  const [loading, setLoading] = useState(() => initialCached === null)
  const [loadFailure, setLoadFailure] = useState<string | null>(null)
  const [hasOlderActivities, setHasOlderActivities] = useState(() => initialCached?.hasOlderActivities ?? false)
  const [oldestActivityId, setOldestActivityId] = useState<number | null>(() => initialCached?.oldestActivityId ?? null)
  const [loadingOlderActivities, setLoadingOlderActivities] = useState(false)
  const [hasOlderMessages, setHasOlderMessages] = useState(() => initialCached?.hasOlderMessages ?? false)
  const [oldestMessageSequence, setOldestMessageSequence] = useState<number | null>(
    () => initialCached?.oldestMessageSequence ?? null,
  )
  const [loadingOlderMessages, setLoadingOlderMessages] = useState(false)
  const [hasMoreTurns, setHasMoreTurns] = useState(() => initialCached?.hasMoreTurns ?? false)
  const [oldestTurnCursor, setOldestTurnCursor] = useState<string | null>(() => initialCached?.oldestTurnCursor ?? null)
  const [loadingOlderTurns, setLoadingOlderTurns] = useState(false)
  const [visibleMessageCount, setVisibleMessageCount] = useState(INITIAL_MESSAGE_WINDOW)
  const [historicalMessageIds, setHistoricalMessageIds] = useState<ReadonlySet<string>>(() =>
    initialCached ? new Set(initialCached.conversation.messages.map((m) => m.message_id)) : new Set(),
  )

  const [prevStreamKey, setPrevStreamKey] = useState(() => ({ client, conversationId, loadAttempt }))
  if (
    prevStreamKey.client !== client ||
    prevStreamKey.conversationId !== conversationId ||
    prevStreamKey.loadAttempt !== loadAttempt
  ) {
    setPrevStreamKey({ client, conversationId, loadAttempt })
    const nextCached = loadAttempt === 0 ? getCachedConversationSnapshot(client, conversationId) : null
    if (nextCached) {
      setLoading(false)
      setLoadFailure(null)
      setHasOlderActivities(nextCached.hasOlderActivities)
      setOldestActivityId(nextCached.oldestActivityId)
      setLoadingOlderActivities(false)
      setHasOlderMessages(nextCached.hasOlderMessages)
      setOldestMessageSequence(nextCached.oldestMessageSequence)
      setLoadingOlderMessages(false)
      setHasMoreTurns(nextCached.hasMoreTurns)
      setOldestTurnCursor(nextCached.oldestTurnCursor)
      setLoadingOlderTurns(false)
      setVisibleMessageCount(INITIAL_MESSAGE_WINDOW)
      setHistoricalMessageIds(new Set(nextCached.conversation.messages.map((m) => m.message_id)))
    } else {
      setLoading(true)
      setLoadFailure(null)
      setHasOlderActivities(false)
      setOldestActivityId(null)
      setLoadingOlderActivities(false)
      setHasOlderMessages(false)
      setOldestMessageSequence(null)
      setLoadingOlderMessages(false)
      setHasMoreTurns(false)
      setOldestTurnCursor(null)
      setLoadingOlderTurns(false)
      setVisibleMessageCount(INITIAL_MESSAGE_WINDOW)
      setHistoricalMessageIds(new Set())
    }
  }

  const cursorRef = useRef(initialCached?.cursor ?? '0')
  const loadingOlderRef = useRef(false)
  const loadingOlderMessagesRef = useRef(false)
  const invalidatedConversationRef = useRef(false)
  const cachedConversationRef = useRef<Conversation | null>(initialCached?.conversation ?? null)
  const cachedEventsRef = useRef<{ conversationId: string; events: ConversationActivityEvent[]; cursor: string }>({
    conversationId,
    events: initialCached?.events ?? [],
    cursor: initialCached?.cursor ?? '0',
  })
  const externalActivityRef = useRef<{
    provided: boolean
    conversationId: string
    events: ConversationActivityEvent[]
    cursor: string
  }>({
    provided: activity !== undefined,
    conversationId,
    events: activity?.events ?? [],
    cursor: activity?.cursor ?? '0',
  })
  const paginationRef = useRef({
    hasOlderActivities: initialCached?.hasOlderActivities ?? false,
    oldestActivityId: initialCached?.oldestActivityId ?? null,
    hasOlderMessages: initialCached?.hasOlderMessages ?? false,
    oldestMessageSequence: initialCached?.oldestMessageSequence ?? null,
    hasMoreTurns: initialCached?.hasMoreTurns ?? false,
    oldestTurnCursor: initialCached?.oldestTurnCursor ?? null,
  })
  const codeSystemNotificationsRef = useRef(codeSystemNotifications)
  useEffect(() => {
    codeSystemNotificationsRef.current = codeSystemNotifications
  }, [codeSystemNotifications])
  const terminalStateFnRef = useRef(terminalConversationState)
  useEffect(() => {
    terminalStateFnRef.current = terminalConversationState
  }, [terminalConversationState])

  useEffect(() => {
    loadingOlderMessagesRef.current = false
  }, [conversationId])

  const persistCacheSnapshot = useCallback(
    (
      targetConversation: Conversation | null,
      targetEvents: ConversationActivityEvent[],
      targetCursor: string,
      pagination: {
        hasOlderActivities: boolean
        oldestActivityId: number | null
        hasOlderMessages: boolean
        oldestMessageSequence: number | null
        hasMoreTurns: boolean
        oldestTurnCursor: string | null
      },
    ) => {
      if (invalidatedConversationRef.current) return
      if (!conversationId || !targetConversation || targetConversation.conversation_id !== conversationId) return
      setCachedConversationSnapshot(client, conversationId, {
        conversation: targetConversation,
        events: targetEvents,
        cursor: targetCursor,
        hasOlderActivities: pagination.hasOlderActivities,
        oldestActivityId: pagination.oldestActivityId,
        hasOlderMessages: pagination.hasOlderMessages,
        oldestMessageSequence: pagination.oldestMessageSequence,
        hasMoreTurns: pagination.hasMoreTurns,
        oldestTurnCursor: pagination.oldestTurnCursor,
      })
    },
    [client, conversationId],
  )

  useEffect(() => {
    paginationRef.current = {
      hasOlderActivities,
      oldestActivityId,
      hasOlderMessages,
      oldestMessageSequence,
      hasMoreTurns,
      oldestTurnCursor,
    }
    const matchingConversation =
      conversation && conversation.conversation_id === conversationId ? conversation : null
    if (matchingConversation) {
      cachedConversationRef.current = matchingConversation
    }
    if (activity !== undefined) {
      externalActivityRef.current = {
        provided: true,
        conversationId,
        events: activity.events,
        cursor: activity.cursor,
      }
      if (matchingConversation) {
        cachedEventsRef.current = {
          conversationId,
          events: activity.events,
          cursor: activity.cursor,
        }
      }
    } else {
      externalActivityRef.current = {
        provided: false,
        conversationId,
        events: [],
        cursor: '0',
      }
    }
    const activeConv =
      matchingConversation ??
      (cachedConversationRef.current?.conversation_id === conversationId ? cachedConversationRef.current : null)
    if (!activeConv) return
    const activeEvents =
      activity !== undefined
        ? activity.events
        : cachedEventsRef.current.conversationId === conversationId
          ? cachedEventsRef.current.events
          : []
    const activeCursor =
      activity !== undefined
        ? activity.cursor
        : cachedEventsRef.current.conversationId === conversationId
          ? cachedEventsRef.current.cursor
          : cursorRef.current
    persistCacheSnapshot(activeConv, activeEvents, activeCursor, paginationRef.current)
  }, [
    activity,
    conversation,
    conversationId,
    hasMoreTurns,
    hasOlderActivities,
    hasOlderMessages,
    oldestActivityId,
    oldestMessageSequence,
    oldestTurnCursor,
    persistCacheSnapshot,
  ])

  const loadSnapshot = useCallback(async (
    resetActivity: boolean,
    signal?: AbortSignal,
    options?: { timeoutMs?: number },
  ) => {
    const next = await getConversation(client, conversationId, {
      messageLimit: SNAPSHOT_MESSAGE_LIMIT,
      ...(signal ? { signal } : {}),
      ...(options?.timeoutMs !== undefined ? { timeoutMs: options.timeoutMs } : {}),
    })
    if (signal?.aborted) return next
    if (resetActivity) {
      setHistoricalMessageIds(new Set(next.messages.map((m) => m.message_id)))
      setConversation(next)
      const nextHasOlderMessages = Boolean(next.has_older_messages)
      const nextOldestMessageSequence = next.oldest_message_sequence ?? null
      const nextHasMoreTurns = Boolean(next.has_more_turns)
      const nextOldestTurnCursor = next.oldest_turn_cursor ?? null
      const nextHasOlderActivities = Boolean(next.has_older_activities)
      const nextOldestActivityId = next.oldest_activity_id ?? null
      setHasOlderMessages(nextHasOlderMessages)
      setOldestMessageSequence(nextOldestMessageSequence)
      setHasMoreTurns(nextHasMoreTurns)
      setOldestTurnCursor(nextOldestTurnCursor)
      setLoadingOlderTurns(false)
      setLoadingOlderMessages(false)
      loadingOlderMessagesRef.current = false
      setVisibleMessageCount(INITIAL_MESSAGE_WINDOW)
      cachedConversationRef.current = next
      paginationRef.current = {
        hasOlderActivities: nextHasOlderActivities,
        oldestActivityId: nextOldestActivityId,
        hasOlderMessages: nextHasOlderMessages,
        oldestMessageSequence: nextOldestMessageSequence,
        hasMoreTurns: nextHasMoreTurns,
        oldestTurnCursor: nextOldestTurnCursor,
      }
    } else {
      const mergedFromCache = mergeReconciledConversation(cachedConversationRef.current, next)
      cachedConversationRef.current = mergedFromCache.conversation
      if (mergedFromCache.adoptNextPagination) {
        paginationRef.current = {
          ...paginationRef.current,
          hasOlderMessages: Boolean(next.has_older_messages),
          oldestMessageSequence: next.has_older_messages ? (next.oldest_message_sequence ?? null) : null,
          hasMoreTurns: Boolean(next.has_more_turns),
          oldestTurnCursor: next.has_more_turns ? (next.oldest_turn_cursor ?? null) : null,
        }
      }
      setConversation((current) => {
        const merged = mergeReconciledConversation(current, next)
        if (merged.adoptNextPagination) {
          setHasOlderMessages(Boolean(next.has_older_messages))
          setOldestMessageSequence(next.has_older_messages ? (next.oldest_message_sequence ?? null) : null)
          setHasMoreTurns(Boolean(next.has_more_turns))
          setOldestTurnCursor(next.has_more_turns ? (next.oldest_turn_cursor ?? null) : null)
        }
        return merged.conversation
      })
    }
    if (!userChangedPermissionRef.current) {
      const resolvedPerm = next.permission_mode ?? (next.mode === 'code' ? 'accept_edits' : 'ask_permissions')
      setCodePermissionMode(normalizeCodePermissionMode(resolvedPerm))
    }
    if (resetActivity) {
      cursorRef.current = next.activity_cursor
      setHasOlderActivities(Boolean(next.has_older_activities))
      setOldestActivityId(next.oldest_activity_id ?? null)
      setLoadingOlderActivities(false)
      loadingOlderRef.current = false
      autoActivityBlockedIdRef.current = null
      cachedEventsRef.current = {
        conversationId,
        events: next.activities,
        cursor: next.activity_cursor,
      }
      dispatch({ type: 'snapshot', events: next.activities, cursor: next.activity_cursor })
      persistCacheSnapshot(next, next.activities, next.activity_cursor, paginationRef.current)
    } else {
      // R-34: reconcile snapshot activities both when settled and during RUNNING_STATES without rewinding cursor
      if (
        next.activity_cursor &&
        (cursorRef.current === '0' || next.activity_cursor !== '0') &&
        !isCursorRegression(cursorRef.current, next.activity_cursor)
      ) {
        cursorRef.current = next.activity_cursor
      }
      const nextEvents = mergeCachedEvents(
        cachedEventsRef.current.conversationId === conversationId ? cachedEventsRef.current.events : [],
        next.activities,
      )
      cachedEventsRef.current = {
        conversationId,
        events: nextEvents,
        cursor: cursorRef.current,
      }
      dispatch({
        type: 'reconcile_snapshot',
        events: next.activities,
        cursor: next.activity_cursor,
        conversationState: next.state,
      })
      persistCacheSnapshot(
        cachedConversationRef.current,
        externalActivityRef.current.provided && externalActivityRef.current.conversationId === conversationId
          ? mergeCachedEvents(externalActivityRef.current.events, next.activities)
          : nextEvents,
        cursorRef.current,
        paginationRef.current,
      )
    }
    return next
  }, [
    autoActivityBlockedIdRef,
    client,
    conversationId,
    dispatch,
    persistCacheSnapshot,
    setCodePermissionMode,
    setConversation,
    userChangedPermissionRef,
  ])

  const loadOlderMessages = useCallback(async (inMemoryHiddenCount = 0) => {
    if (inMemoryHiddenCount > 0) {
      const el = scrollRef.current
      if (el) {
        pendingPrependScrollRef.current = { scrollHeight: el.scrollHeight, scrollTop: el.scrollTop }
      }
      pinnedRef.current = false
      setVisibleMessageCount((prev) => prev + MESSAGE_WINDOW_STEP)
      return
    }
    if (!hasOlderMessages || oldestMessageSequence === null || loadingOlderMessagesRef.current) return
    loadingOlderMessagesRef.current = true
    setLoadingOlderMessages(true)
    try {
      const page = await listOlderConversationMessages(client, conversationId, oldestMessageSequence, MESSAGE_WINDOW_STEP)
      const el = scrollRef.current
      if (el) {
        pendingPrependScrollRef.current = { scrollHeight: el.scrollHeight, scrollTop: el.scrollTop }
      }
      pinnedRef.current = false
      for (const m of page.messages) {
        observedContentRef.current.add(`message:${m.message_id}:${m.status}:${m.content.length}`)
      }
      if (page.messages.length > 0) {
        setHistoricalMessageIds((prev) => {
          const nextIds = new Set(prev)
          for (const m of page.messages) nextIds.add(m.message_id)
          return nextIds
        })
        setConversation((current) => {
          if (!current || current.conversation_id !== conversationId) return current
          const existingIds = new Set(current.messages.map((m) => m.message_id))
          const prepended = page.messages.filter((m) => !existingIds.has(m.message_id))
          if (prepended.length === 0) return current
          const existingTurnIds = new Set(current.turns.map((t) => t.turn_id))
          const prependedTurns = page.turns.filter((t) => !existingTurnIds.has(t.turn_id))
          setVisibleMessageCount((prev) => prev + prepended.length)
          const mergedMessages = [...prepended, ...current.messages].sort(
            (a, b) => (a.sequence ?? 0) - (b.sequence ?? 0),
          )
          const mergedConversation: Conversation = {
            ...current,
            messages: mergedMessages,
            turns: [...prependedTurns, ...current.turns],
          }
          cachedConversationRef.current = mergedConversation
          return mergedConversation
        })
      }
      if (
        page.messages.length === 0 ||
        !page.has_older_messages ||
        page.oldest_message_sequence === null ||
        page.oldest_message_sequence === oldestMessageSequence
      ) {
        setHasOlderMessages(false)
        setOldestMessageSequence(null)
        if (page.has_more_turns === false || !page.has_older_messages) {
          setHasMoreTurns(false)
          setOldestTurnCursor(null)
        }
      } else {
        setHasOlderMessages(true)
        setOldestMessageSequence(page.oldest_message_sequence)
        if (typeof page.has_more_turns === 'boolean') {
          setHasMoreTurns(page.has_more_turns)
          setOldestTurnCursor(page.has_more_turns ? (page.oldest_turn_cursor ?? null) : null)
        }
      }
    } catch {
      // Ignore transient pagination errors so the user can retry by scrolling/clicking
    } finally {
      loadingOlderMessagesRef.current = false
      setLoadingOlderMessages(false)
    }
  }, [client, conversationId, hasOlderMessages, observedContentRef, oldestMessageSequence, pendingPrependScrollRef, pinnedRef, scrollRef, setConversation])

  const loadOlderTurns = useCallback(async () => {
    if (!conversationId || loadingOlderTurns || !oldestTurnCursor) return
    setLoadingOlderTurns(true)
    try {
      const page = await getConversationTurnsPage(client, conversationId, {
        limit: 15,
        beforeTurnId: oldestTurnCursor,
      })
      let minLoadedSeq: number | null = null
      if (page.messages.length > 0 || page.turns.length > 0) {
        setConversation((prev) => {
          if (!prev) return prev
          const existingMsgIds = new Set(prev.messages.map((m) => m.message_id))
          const freshMsgs = page.messages.filter((m) => !existingMsgIds.has(m.message_id))
          const existingTurnIds = new Set((prev.turns ?? []).map((t) => t.turn_id))
          const freshTurns = page.turns.filter((t) => !existingTurnIds.has(t.turn_id))
          const mergedMessages = [...freshMsgs, ...prev.messages].sort(
            (a, b) => (a.sequence ?? 0) - (b.sequence ?? 0),
          )
          if (mergedMessages.length > 0) {
            minLoadedSeq = mergedMessages[0].sequence ?? null
          }
          if (freshMsgs.length > 0) {
            setVisibleMessageCount((v) => v + freshMsgs.length)
          }
          const mergedConversation: Conversation = {
            ...prev,
            messages: mergedMessages,
            turns: [...freshTurns, ...(prev.turns ?? [])],
          }
          cachedConversationRef.current = mergedConversation
          return mergedConversation
        })
      }
      if (page.activities.length > 0) {
        if (!externalActivityRef.current.provided && cachedEventsRef.current.conversationId === conversationId) {
          cachedEventsRef.current = {
            ...cachedEventsRef.current,
            events: mergeCachedEvents(page.activities, cachedEventsRef.current.events),
          }
        }
        dispatch({ type: 'prepend_older', events: page.activities })
      }
      if (page.unclaimedEvents.length > 0) {
        dispatch({ type: 'set_unclaimed_events', events: page.unclaimedEvents })
      }
      setHasMoreTurns(page.has_more)
      setOldestTurnCursor(page.oldest_turn_cursor)
      if (!page.has_more) {
        setHasOlderMessages(false)
        setOldestMessageSequence(null)
      } else if (minLoadedSeq !== null) {
        setOldestMessageSequence(minLoadedSeq)
      }
    } catch {
      // Preserve current turns if pagination fails transiently.
    } finally {
      setLoadingOlderTurns(false)
    }
  }, [client, conversationId, dispatch, loadingOlderTurns, oldestTurnCursor, setConversation])

  const loadOlderActivities = useCallback(async () => {
    if (!hasOlderActivities || oldestActivityId === null || loadingOlderRef.current) return
    loadingOlderRef.current = true
    setLoadingOlderActivities(true)
    const requestOldestId = oldestActivityId
    try {
      const page = await listOlderConversationActivities(client, conversationId, requestOldestId, 150)
      const scrollEl = scrollRef.current
      const nextOldest = page.has_older_activities ? page.oldest_activity_id : null
      if (scrollEl && page.activities.length > 0) {
        pendingPrependScrollRef.current = {
          scrollHeight: scrollEl.scrollHeight,
          scrollTop: scrollEl.scrollTop,
          activityId: nextOldest,
        }
      }
      if (page.activities.length === 0 || !page.has_older_activities || page.oldest_activity_id === requestOldestId) {
        if (page.activities.length > 0) {
          for (const item of page.activities) {
            observedContentRef.current.add(`activity:${item.eventId}`)
          }
          pinnedRef.current = false
          if (!externalActivityRef.current.provided && cachedEventsRef.current.conversationId === conversationId) {
            cachedEventsRef.current = {
              ...cachedEventsRef.current,
              events: mergeCachedEvents(page.activities, cachedEventsRef.current.events),
            }
          }
          dispatch({ type: 'prepend_older', events: page.activities })
        }
        setHasOlderActivities(false)
        setOldestActivityId(null)
      } else {
        for (const item of page.activities) {
          observedContentRef.current.add(`activity:${item.eventId}`)
        }
        pinnedRef.current = false
        if (!externalActivityRef.current.provided && cachedEventsRef.current.conversationId === conversationId) {
          cachedEventsRef.current = {
            ...cachedEventsRef.current,
            events: mergeCachedEvents(page.activities, cachedEventsRef.current.events),
          }
        }
        dispatch({ type: 'prepend_older', events: page.activities })
        setHasOlderActivities(true)
        setOldestActivityId(page.oldest_activity_id)
      }
    } catch {
      // Ignore transient pagination errors so the user can retry by scrolling/clicking
    } finally {
      loadingOlderRef.current = false
      setLoadingOlderActivities(false)
    }
  }, [client, conversationId, dispatch, hasOlderActivities, observedContentRef, oldestActivityId, pendingPrependScrollRef, pinnedRef, scrollRef])

  useEffect(() => {
    let cancelled = false
    let timer: number | undefined
    let attempts = 0
    const controller = new AbortController()
    invalidatedConversationRef.current = false

    const reconnect = async (): Promise<void> => {
      if (cancelled) return
      dispatch({ type: 'connection', connection: 'connecting' })
      try {
        await streamConversationEvents(client, conversationId, cursorRef.current, {
          onEvent: (event) => {
            cursorRef.current = event.cursor
            if (!externalActivityRef.current.provided) {
              const baseEvents =
                cachedEventsRef.current.conversationId === conversationId
                  ? cachedEventsRef.current.events
                  : []
              cachedEventsRef.current = {
                conversationId,
                events: mergeCachedEvents(baseEvents, [event]),
                cursor: event.cursor,
              }
            }
            dispatch({ type: 'event', event })
            if ((event.type === 'turn.started' || event.type === 'TURN_STARTED') && !event.parentAgentId) {
              noticeSchedulerRef.current?.cancelConversation(conversationId)
            }
            const notice = noticeForEvent(event, {
              mode: conversationModeRef.current,
              away: windowIsAway(),
              shownIds: shownNoticesRef.current,
              system_notifications: codeSystemNotificationsRef.current,
              notify_permissions: codeNoticePrefsRef.current.notify_permissions,
              notify_completion: codeNoticePrefsRef.current.notify_completion,
              conversationId,
              projectId: projectIdRef.current ?? null,
            })
            if (notice) {
              const requestId = notice.requestId ?? resolvePermissionRequestId(event)
              const enrichedNotice = {
                ...notice,
                sound: codeNoticePrefsRef.current.notification_sound,
                conversationId,
                projectId: projectIdRef.current ?? null,
                eventType: notice.eventType ?? event.type,
                turnId: notice.turnId ?? event.turnId ?? null,
                requestId: requestId ?? null,
                dedupId: notice.dedupId ?? null,
              }
              if (notice.kind === 'done') {
                noticeSchedulerRef.current?.scheduleCompletion(conversationId, enrichedNotice)
              } else {
                noticeSchedulerRef.current?.notifyAttention(conversationId, enrichedNotice)
              }
            }
            if (
              event.type === 'notification.pushed' &&
              event.notificationMessage &&
              isFreshNotice(event.occurredAt) &&
              !shownNoticesRef.current.has(event.eventId)
            ) {
              shownNoticesRef.current.add(event.eventId)
              const body = event.notificationMessage
              const hasPendingApproval = pendingAttentionStateRef.current.pending
              if (
                !(
                  !hasPendingApproval &&
                  codeSystemNotificationsRef.current &&
                  windowIsAway() &&
                  notifySystem({
                    title: 'Orin',
                    body,
                    conversationId,
                    projectId: projectIdRef.current ?? null,
                  })
                )
              ) {
                setPushNotice({ id: event.eventId, message: body })
              }
            }
            const terminalState = !event.parentAgentId ? terminalStateFnRef.current(event) : null
            if (terminalState) {
              setConversation((current) =>
                current === null
                  ? current
                  : {
                      ...current,
                      state: terminalState,
                      turns: current.turns.map((turn) =>
                        turn.turn_id === event.turnId
                          ? { ...turn, state: terminalState, finished_at: turn.finished_at ?? event.occurredAt ?? null }
                          : turn,
                      ),
                    },
              )
              void loadSnapshot(false, controller.signal).catch(() => undefined)
              window.dispatchEvent(new Event('orin:conversations-updated'))
            }
          },
          onCursor: (cursor) => {
            cursorRef.current = cursor
            if (cachedEventsRef.current.conversationId === conversationId) {
              cachedEventsRef.current = { ...cachedEventsRef.current, cursor }
            }
            dispatch({ type: 'cursor', cursor })
          },
        }, controller.signal)
        if (cancelled || controller.signal.aborted) return
        attempts = 0
        dispatch({ type: 'connection', connection: 'live' })
        await loadSnapshot(false, controller.signal)
        if (cancelled || controller.signal.aborted) return
        timer = window.setTimeout(() => { void reconnect() }, 250)
      } catch (caught) {
        if (cancelled || controller.signal.aborted) return
        if (isResyncError(caught)) {
          // R-34: non-destructive resync preserves visible events/cursor and reconciles via snapshot merge
          dispatch({ type: 'resync' })
          try { await loadSnapshot(false, controller.signal) } catch { if (!cancelled && !controller.signal.aborted) setError('Não foi possível ressincronizar esta conversa.') }
          if (cancelled || controller.signal.aborted) return
          timer = window.setTimeout(() => { void reconnect() }, 250)
          return
        }
        attempts = Math.min(attempts + 1, 5)
        dispatch({ type: 'connection', connection: 'degraded' })
        try { await loadSnapshot(false, controller.signal) } catch { /* the retry below is the recovery */ }
        if (cancelled || controller.signal.aborted) return
        timer = window.setTimeout(() => { void reconnect() }, Math.min(5000, 400 * 2 ** attempts))
      }
    }

    const start = async () => {
      setLoadFailure(null)
      const cached = loadAttempt === 0 ? getCachedConversationSnapshot(client, conversationId) : null
      if (cached) {
        cursorRef.current = cached.cursor
        cachedConversationRef.current = cached.conversation
        cachedEventsRef.current = {
          conversationId,
          events: cached.events,
          cursor: cached.cursor,
        }
        paginationRef.current = {
          hasOlderActivities: cached.hasOlderActivities,
          oldestActivityId: cached.oldestActivityId,
          hasOlderMessages: cached.hasOlderMessages,
          oldestMessageSequence: cached.oldestMessageSequence,
          hasMoreTurns: cached.hasMoreTurns,
          oldestTurnCursor: cached.oldestTurnCursor,
        }
        setLoading(false)
        setConversation((current) =>
          current && current.conversation_id === conversationId ? current : cached.conversation,
        )
        if (!userChangedPermissionRef.current) {
          const resolvedPerm =
            cached.conversation.permission_mode ??
            (cached.conversation.mode === 'code' ? 'accept_edits' : 'ask_permissions')
          setCodePermissionMode(normalizeCodePermissionMode(resolvedPerm))
        }
        setHasOlderActivities(cached.hasOlderActivities)
        setOldestActivityId(cached.oldestActivityId)
        setHasOlderMessages(cached.hasOlderMessages)
        setOldestMessageSequence(cached.oldestMessageSequence)
        setHasMoreTurns(cached.hasMoreTurns)
        setOldestTurnCursor(cached.oldestTurnCursor)
        setLoadingOlderTurns(false)
        setLoadingOlderMessages(false)
        setLoadingOlderActivities(false)
        loadingOlderRef.current = false
        loadingOlderMessagesRef.current = false
        autoActivityBlockedIdRef.current = null
        setHistoricalMessageIds(new Set(cached.conversation.messages.map((m) => m.message_id)))
        const ext = externalActivityRef.current
        const alreadyHydratedExternally =
          ext.provided &&
          ext.conversationId === conversationId &&
          ext.cursor === cached.cursor &&
          (cached.events.length === 0 || ext.events.length > 0)
        if (!alreadyHydratedExternally) {
          dispatch({ type: 'snapshot', events: cached.events, cursor: cached.cursor })
        }

        void reconnect()
        void listConversations(client, controller.signal)
          .then((list) => {
            if (!cancelled && !controller.signal.aborted) setChats(list.items)
          })
          .catch(() => undefined)
        try {
          await loadSnapshot(false, controller.signal, { timeoutMs: SNAPSHOT_LOAD_TIMEOUT_MS })
        } catch (caught) {
          if (cancelled || controller.signal.aborted) return
          if (caught instanceof ApiError && caught.status === 404) {
            invalidatedConversationRef.current = true
            cachedConversationRef.current = null
            cachedEventsRef.current = { conversationId, events: [], cursor: '0' }
            invalidateConversationSnapshot(client, conversationId)
            cancelled = true
            controller.abort()
            if (timer !== undefined) window.clearTimeout(timer)
            setConversation(null)
            setLoadFailure(conversationLoadHeadline(caught))
            setError('Não foi possível carregar esta conversa.')
          }
        }
        return
      }

      try {
        await loadSnapshot(true, controller.signal, { timeoutMs: SNAPSHOT_LOAD_TIMEOUT_MS })
        if (cancelled || controller.signal.aborted) return
        void listConversations(client, controller.signal).then((list) => { if (!cancelled && !controller.signal.aborted) setChats(list.items) }).catch(() => undefined)
        void reconnect()
      } catch (caught) {
        if (cancelled || controller.signal.aborted) return
        if (caught instanceof ApiError && caught.status === 404) {
          invalidatedConversationRef.current = true
          cachedConversationRef.current = null
          invalidateConversationSnapshot(client, conversationId)
        }
        setLoadFailure(conversationLoadHeadline(caught))
        setError('Não foi possível carregar esta conversa.')
      } finally {
        if (!cancelled) setLoading(false)
      }
    }
    void start()

    return () => {
      if (!invalidatedConversationRef.current) {
        const ext = externalActivityRef.current
        const eventsToSave =
          ext.provided && ext.conversationId === conversationId
            ? ext.events
            : cachedEventsRef.current.conversationId === conversationId
              ? cachedEventsRef.current.events
              : []
        const cursorToSave =
          ext.provided && ext.conversationId === conversationId
            ? ext.cursor
            : cachedEventsRef.current.conversationId === conversationId
              ? cachedEventsRef.current.cursor
              : cursorRef.current
        persistCacheSnapshot(
          cachedConversationRef.current,
          eventsToSave,
          cursorToSave,
          paginationRef.current,
        )
      }
      cancelled = true
      controller.abort()
      if (timer !== undefined) window.clearTimeout(timer)
    }
  }, [
    autoActivityBlockedIdRef,
    client,
    codeNoticePrefsRef,
    conversationId,
    conversationModeRef,
    dispatch,
    loadAttempt,
    loadSnapshot,
    noticeSchedulerRef,
    pendingAttentionStateRef,
    persistCacheSnapshot,
    projectIdRef,
    setChats,
    setCodePermissionMode,
    setConversation,
    setError,
    setPushNotice,
    shownNoticesRef,
    userChangedPermissionRef,
  ])

  useEffect(() => {
    if (!conversationId || typeof window === 'undefined') return
    const handlePulseUpdated = (ev: Event) => {
      const detail = (ev as CustomEvent<Record<string, unknown> | undefined>).detail
      if (!detail || typeof detail !== 'object') return
      const payload =
        detail.payload && typeof detail.payload === 'object' && !Array.isArray(detail.payload)
          ? (detail.payload as Record<string, unknown>)
          : detail
      const nested =
        payload.payload && typeof payload.payload === 'object' && !Array.isArray(payload.payload)
          ? (payload.payload as Record<string, unknown>)
          : payload
      const targetConversationId =
        typeof nested.conversation_id === 'string' ? nested.conversation_id.trim() : ''
      if (targetConversationId && targetConversationId === conversationId) {
        void loadSnapshot(false).catch(() => undefined)
      }
    }
    window.addEventListener(PULSE_UPDATED_EVENT, handlePulseUpdated)
    return () => {
      window.removeEventListener(PULSE_UPDATED_EVENT, handlePulseUpdated)
    }
  }, [conversationId, loadSnapshot])

  return {
    loading,
    setLoading,
    loadFailure,
    setLoadFailure,
    hasOlderActivities,
    setHasOlderActivities,
    oldestActivityId,
    setOldestActivityId,
    loadingOlderActivities,
    hasOlderMessages,
    setHasOlderMessages,
    oldestMessageSequence,
    setOldestMessageSequence,
    loadingOlderMessages,
    setLoadingOlderMessages,
    hasMoreTurns,
    setHasMoreTurns,
    oldestTurnCursor,
    setOldestTurnCursor,
    loadingOlderTurns,
    visibleMessageCount,
    setVisibleMessageCount,
    historicalMessageIds,
    setHistoricalMessageIds,
    cursorRef,
    loadingOlderRef,
    loadingOlderMessagesRef,
    loadSnapshot,
    loadOlderMessages,
    loadOlderTurns,
    loadOlderActivities,
  }
}
