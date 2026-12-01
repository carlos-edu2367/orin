import type { NotifySoundKind } from './notifySound'
import type { SystemNotice } from './systemNotify'

export const REPLY_SETTLE_MS = 1500
export const NOTICE_DEDUP_WINDOW_MS = 30_000

export type ScheduledNotice = SystemNotice & {
  kind?: NotifySoundKind
  eventType?: string | null
  turnId?: string | null
  requestId?: string | null
  dedupId?: string | null
}

export type TimerHandle = ReturnType<typeof setTimeout>

export type ConversationNoticeSchedulerOptions = {
  dispatch: (notice: ScheduledNotice) => boolean | void
  isAway: () => boolean
  hasPendingAttention: (conversationId: string) => boolean
  settleMs?: number
  dedupWindowMs?: number
  now?: () => number
  setTimer?: (callback: () => void, ms: number) => TimerHandle
  clearTimer?: (handle: TimerHandle) => void
}

export type ConversationNoticeScheduler = {
  scheduleCompletion: (conversationId: string, notice: ScheduledNotice) => void
  notifyAttention: (conversationId: string, notice: ScheduledNotice) => boolean
  cancelConversation: (conversationId: string) => void
  dispose: () => void
}

export function normalizeNoticeBody(body: string): string {
  return body.replace(/\s+/g, ' ').trim().toLowerCase()
}

function cleanId(value: string | null | undefined): string {
  return typeof value === 'string' ? value.trim() : ''
}

/**
 * Builds a deduplication key strictly from conversation + type + stable identifier.
 * Returns null when no stable identifier is available so distinct notifications are
 * never silently merged (notifying twice is acceptable; losing a prompt is not).
 */
function dedupKey(conversationId: string, notice: ScheduledNotice): string | null {
  const typePart = cleanId(notice.eventType) || notice.kind || 'notice'
  const explicitDedupId = cleanId(notice.dedupId)
  if (explicitDedupId) {
    return `${conversationId}::${typePart}::${explicitDedupId}`
  }
  if (notice.kind === 'done') {
    const turnPart = cleanId(notice.turnId)
    return turnPart ? `${conversationId}::done::${turnPart}` : null
  }
  const requestPart = cleanId(notice.requestId)
  if (requestPart) {
    return `${conversationId}::${typePart}::${requestPart}`
  }
  return null
}

export function createConversationNoticeScheduler(
  options: ConversationNoticeSchedulerOptions,
): ConversationNoticeScheduler {
  const {
    dispatch,
    isAway,
    hasPendingAttention,
    settleMs = REPLY_SETTLE_MS,
    dedupWindowMs = NOTICE_DEDUP_WINDOW_MS,
    now = () => Date.now(),
    setTimer = (callback, ms) => setTimeout(callback, ms),
    clearTimer = (handle) => clearTimeout(handle),
  } = options

  const pendingTimers = new Map<string, TimerHandle>()
  const recentDispatches = new Map<string, number>()
  let disposed = false

  function pruneRecent(currentTime: number): void {
    for (const [key, dispatchedAt] of recentDispatches) {
      if (currentTime - dispatchedAt >= dedupWindowMs) {
        recentDispatches.delete(key)
      }
    }
  }

  function isRecentDuplicate(key: string, currentTime: number): boolean {
    pruneRecent(currentTime)
    const previous = recentDispatches.get(key)
    return previous !== undefined && currentTime - previous < dedupWindowMs
  }

  function cancelConversation(conversationId: string): void {
    const handle = pendingTimers.get(conversationId)
    if (handle !== undefined) {
      clearTimer(handle)
      pendingTimers.delete(conversationId)
    }
  }

  function scheduleCompletion(conversationId: string, notice: ScheduledNotice): void {
    if (disposed || !conversationId) return
    const key = dedupKey(conversationId, notice)
    if (key && isRecentDuplicate(key, now())) {
      return
    }

    cancelConversation(conversationId)
    const handle = setTimer(() => {
      pendingTimers.delete(conversationId)
      if (disposed) return
      if (!isAway()) return
      if (hasPendingAttention(conversationId)) return
      const currentTime = now()
      if (key && isRecentDuplicate(key, currentTime)) return
      const result = dispatch(notice)
      if (result !== false && key) {
        recentDispatches.set(key, currentTime)
      }
    }, settleMs)

    pendingTimers.set(conversationId, handle)
  }

  function notifyAttention(conversationId: string, notice: ScheduledNotice): boolean {
    if (disposed || !conversationId) return false
    cancelConversation(conversationId)
    const currentTime = now()
    const key = dedupKey(conversationId, notice)
    if (key && isRecentDuplicate(key, currentTime)) {
      return false
    }
    const result = dispatch(notice)
    if (result === false) {
      return false
    }
    if (key) {
      recentDispatches.set(key, currentTime)
    }
    return true
  }

  function dispose(): void {
    disposed = true
    for (const handle of pendingTimers.values()) {
      clearTimer(handle)
    }
    pendingTimers.clear()
    recentDispatches.clear()
  }

  return {
    scheduleCompletion,
    notifyAttention,
    cancelConversation,
    dispose,
  }
}
