import {
  detectBrowserUiLocale,
  readStoredUiLocale,
  translate,
  type UiLocale,
} from '../../i18n'
import { notifySystem, windowIsAway, type SystemNotice } from '../notifications/systemNotify'

export const PULSE_MESSAGE_EVENT = 'orin:pulse-message'
export const PULSE_SEEN_STORAGE_KEY = 'orin.pulse.seenMessageIds'
export const PULSE_NOTICE_MAX_SEEN = 120
export const PULSE_NOTICE_FRESH_WINDOW_MS = 120_000
export const PULSE_TOAST_COALESCE_WINDOW_MS = 10_000
export const PULSE_TOAST_MAX_VISIBLE = 3
export const PULSE_TOAST_AUTO_DISMISS_MS = 8_000

export type PulseDeliveredMessageKind =
  | 'proactive'
  | 'task_report'
  | 'goal_confirmation'
  | 'system_alert'
  | (string & {})

export type ParsedPulseMessageNotice = {
  readonly dedupKey: string
  readonly messageId: string
  readonly pulseId: string | null
  readonly pulseName: string
  readonly conversationId: string | null
  readonly preview: string
  readonly nativeTitle: string
  readonly kind: PulseDeliveredMessageKind
  readonly anchorLabel: string | null
  readonly occurredAt: string | null
}

export type ParsePulseMessageNoticeOptions = {
  readonly locale?: UiLocale
  readonly defaultPulseName?: string
}

export type PulseToastItem = ParsedPulseMessageNotice & {
  readonly toastId: string
  readonly count: number
  readonly createdAtMs: number
  readonly lastUpdatedAtMs: number
}

export type PulseNoticeChannel = 'native' | 'toast' | 'none'

export type PulseNoticeDecisionContext = {
  readonly activeConversationId?: string | null
  readonly isWindowAway?: boolean
  readonly liveVoiceOpen?: boolean
  readonly systemNotificationsEnabled?: boolean | null
}

export function stripMarkdownPreview(raw: string, maxChars = 280): string {
  if (!raw) return ''
  const cleaned = raw
    // Markdown links [text](url) -> text
    .replace(/\[([^\]]+)\]\((?:https?:\/\/|\/)[^)]+\)/gi, '$1')
    // Bare image syntax ![alt](url) -> alt
    .replace(/!\[([^\]]*)\]\([^)]+\)/g, '$1')
    // Heading markers at line start
    .replace(/^\s*#{1,6}\s+/gm, '')
    // Bold/italic/strikethrough/code delimiters
    .replace(/(\*\*|__|~~|`)/g, '')
    .replace(/\s+/g, ' ')
    .trim()

  if (cleaned.length <= maxChars) {
    return cleaned
  }
  return `${cleaned.slice(0, Math.max(1, maxChars - 1)).trimEnd()}…`
}

function unwrapPayloadRecord(raw: Record<string, unknown>): Record<string, unknown> {
  if (raw.payload && typeof raw.payload === 'object' && !Array.isArray(raw.payload)) {
    return raw.payload as Record<string, unknown>
  }
  return raw
}

function cleanString(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function resolveDefaultPulseName(options?: ParsePulseMessageNoticeOptions): string {
  const explicit = cleanString(options?.defaultPulseName)
  if (explicit) return explicit
  const locale = options?.locale ?? readStoredUiLocale() ?? detectBrowserUiLocale()
  return translate(locale, 'pulse.aria.defaultName')
}

function resolveEventTimestamp(
  data: Record<string, unknown>,
  rawPayload: Record<string, unknown>,
): string | null {
  return (
    cleanString(data.occurred_at) ||
    cleanString(rawPayload.occurred_at) ||
    cleanString(data.created_at) ||
    cleanString(rawPayload.created_at) ||
    null
  )
}

export function sanitizePulseTagId(rawId: string): string {
  return rawId.replace(/[^A-Za-z0-9._:-]/g, '').slice(0, 64) || 'msg'
}

export function isFreshPulseNotice(
  occurredAt: string | null | undefined,
  nowMs: number = Date.now(),
  maxAgeMs: number = PULSE_NOTICE_FRESH_WINDOW_MS,
): boolean {
  if (!occurredAt) return true
  const parsed = Date.parse(occurredAt)
  if (Number.isNaN(parsed)) return true
  return nowMs - parsed <= maxAgeMs
}

/**
 * Parses either the contract 3.2 `pulse.message.delivered` global event or the
 * backwards-compatible `pulse.initiative.created` fallback payload.
 */
export function parsePulseMessageNotice(
  eventKind: string,
  rawPayload: Record<string, unknown> | null | undefined,
  options?: ParsePulseMessageNoticeOptions,
): ParsedPulseMessageNotice | null {
  if (!rawPayload || typeof rawPayload !== 'object') return null
  const data = unwrapPayloadRecord(rawPayload)

  if (eventKind === 'pulse.message.delivered') {
    const conversationId = cleanString(data.conversation_id) || null
    const messageId = cleanString(data.message_id)
    const rawPreview = cleanString(data.preview)
    if (!messageId || !conversationId || !rawPreview) {
      return null
    }
    const pulseId = cleanString(data.pulse_id) || cleanString(rawPayload.pulse_id) || null
    const pulseName = cleanString(data.pulse_name) || resolveDefaultPulseName(options)
    const kind = (cleanString(data.kind) || 'proactive') as PulseDeliveredMessageKind
    const anchorLabel = cleanString(data.anchor_label) || null
    const occurredAt = resolveEventTimestamp(data, rawPayload)
    const preview = stripMarkdownPreview(rawPreview, 280)
    if (!preview) return null

    return {
      dedupKey: messageId,
      messageId,
      pulseId,
      pulseName,
      conversationId,
      preview,
      nativeTitle: pulseName,
      kind,
      anchorLabel,
      occurredAt,
    }
  }

  if (eventKind === 'pulse.initiative.created') {
    const rawKind = cleanString(data.kind).toLowerCase()
    const rawUrgency = (cleanString(data.urgency) || 'normal').toLowerCase()
    const isQueuedQuietDigest = rawUrgency === 'digest' && rawKind !== 'daily_digest'
    if (isQueuedQuietDigest) {
      return null
    }

    const initiativeId = cleanString(data.initiative_id)
    const explicitMessageId = cleanString(data.message_id)
    const messageId = explicitMessageId || initiativeId
    const conversationId = cleanString(data.conversation_id) || null
    const rawTitle = cleanString(data.title)
    const rawProactiveMessage = cleanString(data.proactive_message)
    const rawSummary = cleanString(data.summary)
    const rawBody = rawProactiveMessage || rawSummary || rawTitle
    if (!messageId || !rawBody) {
      return null
    }

    const pulseId = cleanString(data.pulse_id) || cleanString(rawPayload.pulse_id) || null
    const pulseName = cleanString(data.pulse_name) || resolveDefaultPulseName(options)
    const anchorLabel = cleanString(data.anchor_label) || null
    const occurredAt = resolveEventTimestamp(data, rawPayload)
    const preview = stripMarkdownPreview(rawBody, 280)
    if (!preview) return null

    return {
      dedupKey: messageId,
      messageId,
      pulseId,
      pulseName,
      conversationId,
      preview,
      nativeTitle: rawTitle ? `${pulseName}: ${rawTitle}` : pulseName,
      kind: (rawKind || 'proactive') as PulseDeliveredMessageKind,
      anchorLabel,
      occurredAt,
    }
  }

  return null
}

export type PulseNoticeDeduplicator = {
  hasSeen: (key: string) => boolean
  markSeen: (key: string) => boolean
  clear: () => void
  size: () => number
}

export function createPulseNoticeDeduplicator(options?: {
  maxEntries?: number
  storage?: Storage | null
  storageKey?: string
}): PulseNoticeDeduplicator {
  const maxEntries = Math.max(8, options?.maxEntries ?? PULSE_NOTICE_MAX_SEEN)
  const storageKey = options?.storageKey ?? PULSE_SEEN_STORAGE_KEY
  const getStorage = (): Storage | null => {
    if (options && 'storage' in options) {
      return options.storage ?? null
    }
    try {
      return typeof window !== 'undefined' ? window.sessionStorage : null
    } catch {
      return null
    }
  }

  const seen = new Set<string>()

  const hydrate = () => {
    const store = getStorage()
    if (!store) return
    try {
      const raw = store.getItem(storageKey)
      if (!raw) return
      const parsed = JSON.parse(raw) as unknown
      if (!Array.isArray(parsed)) return
      for (const item of parsed.slice(-maxEntries)) {
        if (typeof item === 'string' && item) {
          seen.add(item)
        }
      }
    } catch {
      // Ignore malformed or restricted sessionStorage state
    }
  }

  const persist = () => {
    const store = getStorage()
    if (!store) return
    try {
      store.setItem(storageKey, JSON.stringify(Array.from(seen)))
    } catch {
      // Ignore quota / security errors
    }
  }

  hydrate()

  return {
    hasSeen(key: string): boolean {
      const cleaned = key.trim()
      return cleaned.length > 0 && seen.has(cleaned)
    },
    markSeen(key: string): boolean {
      const cleaned = key.trim()
      if (!cleaned) return false
      if (seen.has(cleaned)) return false
      seen.add(cleaned)
      while (seen.size > maxEntries) {
        const oldest = seen.values().next().value
        if (oldest === undefined) break
        seen.delete(oldest)
      }
      persist()
      return true
    },
    clear(): void {
      seen.clear()
      const store = getStorage()
      if (store) {
        try {
          store.removeItem(storageKey)
        } catch {
          // Ignore storage errors
        }
      }
    },
    size(): number {
      return seen.size
    },
  }
}

let sharedDeduplicator: PulseNoticeDeduplicator | null = null

export function getSharedPulseNoticeDeduplicator(): PulseNoticeDeduplicator {
  if (!sharedDeduplicator) {
    sharedDeduplicator = createPulseNoticeDeduplicator()
  }
  return sharedDeduplicator
}

export function resetSharedPulseNoticeDeduplicatorForTests(): void {
  sharedDeduplicator?.clear()
  sharedDeduplicator = null
}

/**
 * Single decision point:
 * - Pulse chat currently open and visible (and not covered by live voice) -> 'none'
 * - Window hidden / minimized / unfocused -> 'native' (when `system_notifications` is enabled; else 'none')
 * - Window visible and Pulse chat not open -> 'toast'
 * Never both.
 */
export function decidePulseNoticeChannel(
  notice: Pick<ParsedPulseMessageNotice, 'conversationId'>,
  context?: PulseNoticeDecisionContext,
): PulseNoticeChannel {
  const away = context?.isWindowAway ?? windowIsAway()
  const systemEnabled = context?.systemNotificationsEnabled === true
  const activeConvId = context?.activeConversationId?.trim() || null
  const noticeConvId = notice.conversationId?.trim() || null
  const liveVoiceOpen = Boolean(context?.liveVoiceOpen)

  if (!away && !liveVoiceOpen && noticeConvId && activeConvId === noticeConvId) {
    return 'none'
  }

  if (away) {
    return systemEnabled ? 'native' : 'none'
  }

  if (!noticeConvId) {
    // Legacy initiative without a chat message/conversation falls back to native only if enabled and away
    return 'none'
  }

  return 'toast'
}

export type DispatchPulseNoticeOptions = PulseNoticeDecisionContext & {
  readonly deduplicator?: PulseNoticeDeduplicator
  readonly nowMs?: number
  readonly notifyNative?: (notice: SystemNotice) => boolean
  readonly emitToastEvent?: (notice: ParsedPulseMessageNotice) => void
}

export type DispatchPulseNoticeResult = PulseNoticeChannel | 'duplicate' | 'stale'

export function emitPulseMessageDomEvent(notice: ParsedPulseMessageNotice): void {
  if (typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return
  window.dispatchEvent(new CustomEvent<ParsedPulseMessageNotice>(PULSE_MESSAGE_EVENT, { detail: notice }))
}

export function dispatchPulseMessageNotice(
  notice: ParsedPulseMessageNotice,
  options?: DispatchPulseNoticeOptions,
): DispatchPulseNoticeResult {
  const nowMs = options?.nowMs ?? Date.now()
  if (!isFreshPulseNotice(notice.occurredAt, nowMs)) {
    return 'stale'
  }

  const dedup = options?.deduplicator ?? getSharedPulseNoticeDeduplicator()
  if (dedup.hasSeen(notice.dedupKey)) {
    return 'duplicate'
  }

  const channel = decidePulseNoticeChannel(notice, options)
  dedup.markSeen(notice.dedupKey)

  if (channel === 'native') {
    const safeTag = sanitizePulseTagId(notice.messageId)
    const sendNative = options?.notifyNative ?? notifySystem
    sendNative({
      title: notice.nativeTitle,
      body: notice.preview,
      kind: 'attention',
      tag: `orin:pulse:msg:${safeTag}`,
      ...(notice.conversationId ? { conversationId: notice.conversationId } : {}),
    })
    return 'native'
  }

  if (channel === 'toast') {
    const sendToast = options?.emitToastEvent ?? emitPulseMessageDomEvent
    sendToast(notice)
    return 'toast'
  }

  return 'none'
}

/**
 * Pure stack reducer for in-app Pulse toasts:
 * - Two messages from the same Pulse within 10s coalesce into one toast with incremented `count`
 *   and moved to the top (index 0 = newest).
 * - Maximum of 3 stacked toasts (newest on top).
 */
export function upsertPulseToastStack(
  currentStack: ReadonlyArray<PulseToastItem>,
  incoming: ParsedPulseMessageNotice,
  nowMs: number = Date.now(),
): PulseToastItem[] {
  const existingSameMessageIdx = currentStack.findIndex(
    (item) => item.messageId === incoming.messageId,
  )
  if (existingSameMessageIdx >= 0) {
    const existing = currentStack[existingSameMessageIdx]
    const updated: PulseToastItem = {
      ...existing,
      ...incoming,
      toastId: existing.toastId,
      count: existing.count,
      lastUpdatedAtMs: nowMs,
    }
    const rest = currentStack.filter((_, idx) => idx !== existingSameMessageIdx)
    return [updated, ...rest].slice(0, PULSE_TOAST_MAX_VISIBLE)
  }

  const coalesceIdx = currentStack.findIndex((item) => {
    const samePulse =
      incoming.pulseId && item.pulseId
        ? item.pulseId === incoming.pulseId
        : Boolean(incoming.conversationId && item.conversationId === incoming.conversationId)
    if (!samePulse) return false
    return nowMs - item.lastUpdatedAtMs <= PULSE_TOAST_COALESCE_WINDOW_MS
  })

  if (coalesceIdx >= 0) {
    const target = currentStack[coalesceIdx]
    const coalesced: PulseToastItem = {
      ...incoming,
      toastId: target.toastId,
      count: target.count + 1,
      createdAtMs: target.createdAtMs,
      lastUpdatedAtMs: nowMs,
    }
    const rest = currentStack.filter((_, idx) => idx !== coalesceIdx)
    return [coalesced, ...rest].slice(0, PULSE_TOAST_MAX_VISIBLE)
  }

  const freshItem: PulseToastItem = {
    ...incoming,
    toastId: `pulse-toast:${incoming.messageId}`,
    count: 1,
    createdAtMs: nowMs,
    lastUpdatedAtMs: nowMs,
  }

  return [freshItem, ...currentStack].slice(0, PULSE_TOAST_MAX_VISIBLE)
}
