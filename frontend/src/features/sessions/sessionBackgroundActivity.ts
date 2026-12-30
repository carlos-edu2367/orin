import { useEffect, useState } from 'react'
import type { ApiClient } from '../../api/client'
import {
  getRunningSubagents,
  getSubagentHealth,
  subscribeRunningSubagents,
} from '../conversations/liveSubagentsStore'
import type { SessionStoreSnapshot } from './sessionStore'

export const ACTIVE_SESSION_STATES: ReadonlySet<string> = new Set([
  'queued',
  'starting',
  'running',
  'streaming',
  'cancelling',
])

export type ConversationBackgroundActivity = {
  runningSubagents: number
  stalledSubagents: number
  runningProcesses: number
  updatedAt: number
}

export type EffectiveSessionActivity = {
  state: string
  reason: string | null
  hasActivity: boolean
  hasBackgroundWork: boolean
  runningSubagents: number
  stalledSubagents: number
  runningProcesses: number
}

type SessionActivitySnapshot = Pick<SessionStoreSnapshot, 'states' | 'backgroundActivity'>

const MAX_WATCHED_CONVERSATIONS = 24
const MAX_TASKS_WATCHED_CONVERSATIONS = 8
const MAX_CONCURRENT_REQUESTS = 1
const SUBAGENT_POLL_INTERVAL_MS = 10_000
const SUBAGENT_INITIAL_STAGGER_MS = 150
const TASKS_POLL_ACTIVE_INTERVAL_MS = 25_000
const TASKS_POLL_IDLE_INTERVAL_MS = 60_000
const TASKS_INITIAL_DELAY_MS = 1_500
const TASKS_INITIAL_STAGGER_MS = 500
const FOCUS_REFRESH_THROTTLE_MS = 8_000
const FOCUS_REFRESH_STAGGER_MS = 250
const NOT_FOUND_BACKOFF_MS = 120_000
const CONVERSATION_LOAD_RESUME_DELAY_MS = 350
const TRANSIENT_FAILURE_RESET_THRESHOLD = 2

const ACTIVE_PROCESS_STATUSES: ReadonlySet<string> = new Set([
  'running',
  'starting',
  'queued',
])

function sanitizeCount(value: number | null | undefined): number {
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) return 0
  return Math.floor(value)
}

function normalizeConversationIds(ids: readonly string[]): string[] {
  const out: string[] = []
  const seen = new Set<string>()
  for (const raw of ids) {
    if (typeof raw !== 'string') continue
    const id = raw.trim()
    if (!id || seen.has(id)) continue
    seen.add(id)
    out.push(id)
  }
  return out
}

// ---------- Activity formatting & resolution ----------

function formatBackgroundPart(subCount: number, procCount: number): string | null {
  if (subCount > 0 && procCount > 0) {
    const subLabel = subCount === 1 ? '1 subagente' : `${subCount} subagentes`
    const procLabel =
      procCount === 1 ? '1 processo em segundo plano' : `${procCount} processos em segundo plano`
    return `${subLabel} e ${procLabel}`
  }
  if (subCount > 0) {
    return subCount === 1 ? '1 subagente trabalhando' : `${subCount} subagentes trabalhando`
  }
  if (procCount > 0) {
    return procCount === 1 ? '1 processo em segundo plano' : `${procCount} processos em segundo plano`
  }
  return null
}

/**
 * Formats a human-readable pt-BR description for the active session dot/tooltip.
 *
 * In Orin's backend (`background_watchdog.py` / `background_agents.py`),
 * `running_subagents` (running/queued healthy or slow) and `stalled_subagents`
 * are disjoint counts, so total active subagents is their sum without double-counting.
 */
export function formatSessionActivityReason(input: {
  mainActive: boolean
  waitingUser?: boolean
  runningSubagents: number
  stalledSubagents?: number
  runningProcesses: number
}): string | null {
  const mainActive = Boolean(input.mainActive)
  const waitingUser = Boolean(input.waitingUser)
  const subCount = sanitizeCount(input.runningSubagents) + sanitizeCount(input.stalledSubagents)
  const procCount = sanitizeCount(input.runningProcesses)

  if (waitingUser) {
    const bgPart = formatBackgroundPart(subCount, procCount)
    return bgPart ? `Aguardando sua resposta · ${bgPart}` : 'Aguardando sua resposta'
  }

  if (!mainActive && subCount === 0 && procCount === 0) {
    return null
  }

  if (mainActive) {
    if (subCount === 0 && procCount === 0) {
      return 'Agente principal trabalhando'
    }
    if (subCount > 0 && procCount === 0) {
      const subPart =
        subCount === 1 ? '1 subagente trabalhando' : `${subCount} subagentes trabalhando`
      return `Agente principal e ${subPart}`
    }
    if (subCount === 0 && procCount > 0) {
      const procPart =
        procCount === 1 ? '1 processo em segundo plano' : `${procCount} processos em segundo plano`
      return `Agente principal e ${procPart}`
    }
    const subLabel = subCount === 1 ? '1 subagente' : `${subCount} subagentes`
    const procLabel =
      procCount === 1 ? '1 processo em segundo plano' : `${procCount} processos em segundo plano`
    return `Agente principal, ${subLabel} e ${procLabel}`
  }

  return formatBackgroundPart(subCount, procCount)
}

// ---------- Store bridge (acyclic: sessionStore subscribes to this module) ----------

type BackgroundActivityListener = (
  next: Readonly<Record<string, ConversationBackgroundActivity>>,
) => void

let backgroundActivityMap: Readonly<Record<string, ConversationBackgroundActivity>> = {}
const backgroundActivityListeners = new Set<BackgroundActivityListener>()
let sessionSnapshotReader: (() => SessionActivitySnapshot) | null = null

export function getBackgroundActivityMap(): Readonly<Record<string, ConversationBackgroundActivity>> {
  return backgroundActivityMap
}

export function subscribeBackgroundActivity(listener: BackgroundActivityListener): () => void {
  backgroundActivityListeners.add(listener)
  return () => {
    backgroundActivityListeners.delete(listener)
  }
}

export function registerSessionSnapshotReader(reader: () => SessionActivitySnapshot): void {
  sessionSnapshotReader = reader
}

function emitBackgroundActivity(
  next: Readonly<Record<string, ConversationBackgroundActivity>>,
): void {
  backgroundActivityMap = next
  for (const listener of backgroundActivityListeners) {
    listener(backgroundActivityMap)
  }
}

function readDefaultSessionSnapshot(): SessionActivitySnapshot {
  if (sessionSnapshotReader) return sessionSnapshotReader()
  return { states: {}, backgroundActivity: backgroundActivityMap }
}

export function resolveSessionActivity(
  sessionId: string,
  rawState: string | undefined,
  snapshot?: SessionStoreSnapshot | SessionActivitySnapshot,
): EffectiveSessionActivity {
  const snap = snapshot ?? readDefaultSessionSnapshot()
  const normalizedRaw = typeof rawState === 'string' && rawState.length > 0 ? rawState : undefined
  const baseState = normalizedRaw ?? snap.states[sessionId] ?? 'idle'
  const bg = snap.backgroundActivity[sessionId]

  const runningSubagents = sanitizeCount(bg?.runningSubagents)
  const stalledSubagents = sanitizeCount(bg?.stalledSubagents)
  const runningProcesses = sanitizeCount(bg?.runningProcesses)
  const activeSubagents = runningSubagents + stalledSubagents

  const mainActive = ACTIVE_SESSION_STATES.has(baseState)
  const waitingUser = baseState === 'waiting_user'
  const hasBackgroundWork = activeSubagents > 0 || runningProcesses > 0
  const hasActivity = mainActive || hasBackgroundWork
  const state = waitingUser ? 'waiting_user' : hasActivity ? 'running' : baseState
  const reason = formatSessionActivityReason({
    mainActive,
    waitingUser,
    runningSubagents,
    stalledSubagents,
    runningProcesses,
  })

  return {
    state,
    reason,
    hasActivity,
    hasBackgroundWork,
    runningSubagents,
    stalledSubagents,
    runningProcesses,
  }
}

export function reportConversationBackgroundActivity(
  conversationId: string,
  partial: Partial<
    Pick<
      ConversationBackgroundActivity,
      'runningSubagents' | 'stalledSubagents' | 'runningProcesses'
    >
  >,
): void {
  const id = typeof conversationId === 'string' ? conversationId.trim() : ''
  if (!id) return

  const prev = backgroundActivityMap[id]
  const nextRunningSubagents =
    partial.runningSubagents !== undefined
      ? sanitizeCount(partial.runningSubagents)
      : (prev?.runningSubagents ?? 0)
  const nextStalledSubagents =
    partial.stalledSubagents !== undefined
      ? sanitizeCount(partial.stalledSubagents)
      : (prev?.stalledSubagents ?? 0)
  const nextRunningProcesses =
    partial.runningProcesses !== undefined
      ? sanitizeCount(partial.runningProcesses)
      : (prev?.runningProcesses ?? 0)

  if (
    prev &&
    prev.runningSubagents === nextRunningSubagents &&
    prev.stalledSubagents === nextStalledSubagents &&
    prev.runningProcesses === nextRunningProcesses
  ) {
    return
  }

  if (
    !prev &&
    nextRunningSubagents === 0 &&
    nextStalledSubagents === 0 &&
    nextRunningProcesses === 0
  ) {
    return
  }

  const prevRunningProcesses = prev?.runningProcesses ?? 0

  emitBackgroundActivity({
    ...backgroundActivityMap,
    [id]: {
      runningSubagents: nextRunningSubagents,
      stalledSubagents: nextStalledSubagents,
      runningProcesses: nextRunningProcesses,
      updatedAt: Date.now(),
    },
  })

  if (
    prevRunningProcesses === 0 &&
    nextRunningProcesses > 0 &&
    pollEntries.has(id) &&
    !isDocumentHidden() &&
    !isPausedForConversationLoad()
  ) {
    scheduleNextTick()
  }
}

function removeConversationBackgroundActivity(conversationId: string): void {
  if (!(conversationId in backgroundActivityMap)) return
  const next = { ...backgroundActivityMap }
  delete next[conversationId]
  emitBackgroundActivity(next)
}

export function clearConversationBackgroundActivity(conversationId?: string): void {
  if (conversationId !== undefined) {
    const id = conversationId.trim()
    if (!id) return
    const entry = pollEntries.get(id)
    if (entry) {
      entry.subagentsFailures = 0
      entry.tasksFailures = 0
    }
    removeConversationBackgroundActivity(id)
    return
  }

  for (const entry of pollEntries.values()) {
    entry.subagentsFailures = 0
    entry.tasksFailures = 0
    entry.subagentsNotFoundUntil = 0
  }
  conversationLoadPriorityCount = 0
  clearLoadPriorityResumeTimer()
  lastResumeRefreshAt = Number.NEGATIVE_INFINITY
  if (Object.keys(backgroundActivityMap).length > 0) {
    emitBackgroundActivity({})
  }
}

// ---------- Endpoint parsers ----------

function parseSubagentModeCounts(value: unknown): {
  runningSubagents: number
  stalledSubagents: number
} {
  if (!value || typeof value !== 'object') {
    return { runningSubagents: 0, stalledSubagents: 0 }
  }
  const data = value as Record<string, unknown>
  const rawRunning =
    typeof data.running_subagents === 'number'
      ? data.running_subagents
      : typeof data.runningSubagents === 'number'
        ? data.runningSubagents
        : 0
  const rawStalled =
    typeof data.stalled_subagents === 'number'
      ? data.stalled_subagents
      : typeof data.stalledSubagents === 'number'
        ? data.stalledSubagents
        : 0
  return {
    runningSubagents: sanitizeCount(rawRunning),
    stalledSubagents: sanitizeCount(rawStalled),
  }
}

function parseRunningProcessCount(value: unknown): number {
  if (!value || typeof value !== 'object') return 0
  const data = value as Record<string, unknown>
  if (!Array.isArray(data.processes)) return 0
  let count = 0
  for (const item of data.processes) {
    if (!item || typeof item !== 'object') continue
    const raw = item as Record<string, unknown>
    const status = typeof raw.status === 'string' ? raw.status.trim().toLowerCase() : ''
    if (ACTIVE_PROCESS_STATUSES.has(status)) {
      count += 1
    }
  }
  return count
}

function extractErrorStatus(error: unknown): number | null {
  if (!error || typeof error !== 'object') return null
  const raw = (error as { status?: unknown }).status
  return typeof raw === 'number' && Number.isFinite(raw) ? raw : null
}

function isAbortError(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false
  return (error as { name?: unknown }).name === 'AbortError'
}

// ---------- Global ref-counted polling coordinator ----------

type PollKind = 'subagents' | 'tasks'

type WatcherRegistration = {
  client: ApiClient
  ids: readonly string[]
  activeConversationId: string | null
}

type PollEntry = {
  conversationId: string
  client: ApiClient
  subagentsNextAt: number
  tasksNextAt: number
  subagentsNotFoundUntil: number
  subagentsInFlight: boolean
  tasksInFlight: boolean
  subagentsFailures: number
  tasksFailures: number
  subagentsController: AbortController | null
  tasksController: AbortController | null
  unsubscribeLiveSubagents: (() => void) | null
}

const watchers = new Map<symbol, WatcherRegistration>()
const pollEntries = new Map<string, PollEntry>()
const loadPriorityAbortedControllers = new WeakSet<AbortController>()
let watchedOrder: string[] = []
let inFlightCount = 0
let scheduleTimer: ReturnType<typeof setTimeout> | null = null
let loadPriorityResumeTimer: ReturnType<typeof setTimeout> | null = null
let conversationLoadPriorityCount = 0
let listenersAttached = false
let lastResumeRefreshAt = Number.NEGATIVE_INFINITY

function isDocumentHidden(): boolean {
  return typeof document !== 'undefined' && document.hidden === true
}

function clearScheduleTimer(): void {
  if (scheduleTimer !== null) {
    clearTimeout(scheduleTimer)
    scheduleTimer = null
  }
}

function clearLoadPriorityResumeTimer(): void {
  if (loadPriorityResumeTimer !== null) {
    clearTimeout(loadPriorityResumeTimer)
    loadPriorityResumeTimer = null
  }
}

function isPausedForConversationLoad(): boolean {
  return conversationLoadPriorityCount > 0 || loadPriorityResumeTimer !== null
}

function isTasksPollingEligible(conversationId: string, orderIndex: number): boolean {
  if (orderIndex < MAX_TASKS_WATCHED_CONVERSATIONS) return true
  return (backgroundActivityMap[conversationId]?.runningProcesses ?? 0) > 0
}

/**
 * Temporarily pauses background activity polling while a conversation snapshot
 * is loading so critical requests never contend for HTTP/1.1 connection slots.
 * Aborts any in-flight `/background-tasks` poll without counting failures or
 * resetting activity counts, and resumes polling 350ms after the last holder
 * releases.
 */
export function beginConversationLoadPriority(): () => void {
  let released = false
  const wasZero = conversationLoadPriorityCount === 0
  conversationLoadPriorityCount += 1
  clearLoadPriorityResumeTimer()

  if (wasZero) {
    clearScheduleTimer()
    for (const entry of pollEntries.values()) {
      if (entry.tasksInFlight && entry.tasksController) {
        loadPriorityAbortedControllers.add(entry.tasksController)
        entry.tasksController.abort()
      }
    }
  }

  return () => {
    if (released) return
    released = true
    conversationLoadPriorityCount = Math.max(0, conversationLoadPriorityCount - 1)
    if (conversationLoadPriorityCount === 0) {
      clearLoadPriorityResumeTimer()
      if (pollEntries.size > 0 && !isDocumentHidden()) {
        loadPriorityResumeTimer = setTimeout(() => {
          loadPriorityResumeTimer = null
          if (conversationLoadPriorityCount === 0 && pollEntries.size > 0 && !isDocumentHidden()) {
            pumpQueue()
          }
        }, CONVERSATION_LOAD_RESUME_DELAY_MS)
      }
    }
  }
}

function syncFromLiveSubagentsStore(conversationId: string): void {
  const runningSet = getRunningSubagents(conversationId)
  const health = getSubagentHealth(conversationId)
  const stalledCount = health.stalledIds.size
  let runningOnlyCount = 0
  for (const agentId of runningSet) {
    if (!health.stalledIds.has(agentId)) {
      runningOnlyCount += 1
    }
  }
  reportConversationBackgroundActivity(conversationId, {
    runningSubagents: runningOnlyCount,
    stalledSubagents: stalledCount,
  })
}

function disposePollEntry(entry: PollEntry): void {
  entry.subagentsController?.abort()
  entry.tasksController?.abort()
  entry.subagentsController = null
  entry.tasksController = null
  entry.unsubscribeLiveSubagents?.()
  entry.unsubscribeLiveSubagents = null
}

function handleVisibilityChange(): void {
  if (isDocumentHidden()) {
    clearScheduleTimer()
    clearLoadPriorityResumeTimer()
    return
  }
  triggerResumeRefresh()
}

function handleWindowFocus(): void {
  if (isDocumentHidden()) return
  triggerResumeRefresh()
}

function attachGlobalListeners(): void {
  if (listenersAttached) return
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', handleVisibilityChange)
  }
  if (typeof window !== 'undefined') {
    window.addEventListener('focus', handleWindowFocus)
  }
  listenersAttached = true
}

function detachGlobalListeners(): void {
  if (!listenersAttached) return
  if (typeof document !== 'undefined') {
    document.removeEventListener('visibilitychange', handleVisibilityChange)
  }
  if (typeof window !== 'undefined') {
    window.removeEventListener('focus', handleWindowFocus)
  }
  listenersAttached = false
}

function triggerResumeRefresh(): void {
  if (pollEntries.size === 0 || isDocumentHidden()) return
  const now = Date.now()
  if (now - lastResumeRefreshAt < FOCUS_REFRESH_THROTTLE_MS) {
    scheduleNextTick()
    return
  }
  lastResumeRefreshAt = now
  watchedOrder.forEach((id, idx) => {
    const entry = pollEntries.get(id)
    if (!entry) return
    if (entry.subagentsNotFoundUntil > now) return
    const targetAt = now + idx * FOCUS_REFRESH_STAGGER_MS
    if (!entry.subagentsInFlight && entry.subagentsNextAt > targetAt) {
      entry.subagentsNextAt = targetAt
    }
  })
  pumpQueue()
}

function scheduleNextTick(): void {
  clearScheduleTimer()
  if (pollEntries.size === 0 || isDocumentHidden() || isPausedForConversationLoad()) return

  let earliest = Number.POSITIVE_INFINITY
  for (let idx = 0; idx < watchedOrder.length; idx += 1) {
    const id = watchedOrder[idx]
    const entry = pollEntries.get(id)
    if (!entry) continue
    if (!entry.subagentsInFlight && entry.subagentsNextAt < earliest) {
      earliest = entry.subagentsNextAt
    }
    if (
      isTasksPollingEligible(id, idx) &&
      !entry.tasksInFlight &&
      entry.tasksNextAt < earliest
    ) {
      earliest = entry.tasksNextAt
    }
  }

  if (!Number.isFinite(earliest)) return
  const delayMs = Math.max(0, earliest - Date.now())
  scheduleTimer = setTimeout(() => {
    scheduleTimer = null
    pumpQueue()
  }, delayMs)
}

function findNextDueTask(now: number): { entry: PollEntry; kind: PollKind } | null {
  for (const id of watchedOrder) {
    const entry = pollEntries.get(id)
    if (!entry) continue
    if (!entry.subagentsInFlight && entry.subagentsNextAt <= now) {
      return { entry, kind: 'subagents' }
    }
  }
  for (let idx = 0; idx < watchedOrder.length; idx += 1) {
    const id = watchedOrder[idx]
    if (!isTasksPollingEligible(id, idx)) continue
    const entry = pollEntries.get(id)
    if (!entry) continue
    if (!entry.tasksInFlight && entry.tasksNextAt <= now) {
      return { entry, kind: 'tasks' }
    }
  }
  return null
}

function clearPartOrRemove(conversationId: string, kind: PollKind): void {
  const prev = backgroundActivityMap[conversationId]
  if (!prev) return
  const remainingRunningSub = kind === 'subagents' ? 0 : prev.runningSubagents
  const remainingStalledSub = kind === 'subagents' ? 0 : prev.stalledSubagents
  const remainingProcesses = kind === 'tasks' ? 0 : prev.runningProcesses
  if (remainingRunningSub === 0 && remainingStalledSub === 0 && remainingProcesses === 0) {
    removeConversationBackgroundActivity(conversationId)
    return
  }
  reportConversationBackgroundActivity(conversationId, {
    runningSubagents: remainingRunningSub,
    stalledSubagents: remainingStalledSub,
    runningProcesses: remainingProcesses,
  })
}

async function runPollTask(entry: PollEntry, kind: PollKind): Promise<void> {
  const { conversationId, client } = entry
  if (!client || typeof client.request !== 'function') return

  const controller = new AbortController()
  let slotReleased = false
  const releaseSlot = () => {
    if (slotReleased) return
    slotReleased = true
    inFlightCount = Math.max(0, inFlightCount - 1)
  }
  controller.signal.addEventListener('abort', releaseSlot, { once: true })

  if (kind === 'subagents') {
    entry.subagentsInFlight = true
    entry.subagentsController = controller
  } else {
    entry.tasksInFlight = true
    entry.tasksController = controller
  }
  inFlightCount += 1

  let notFound = false
  let abortedForPriority = false

  try {
    if (kind === 'subagents') {
      const counts = await client.request({
        path: `/v1/conversations/${encodeURIComponent(conversationId)}/subagents/mode`,
        method: 'GET',
        signal: controller.signal,
        parse: parseSubagentModeCounts,
      })
      if (controller.signal.aborted || pollEntries.get(conversationId) !== entry) return
      entry.subagentsFailures = 0
      entry.subagentsNotFoundUntil = 0
      reportConversationBackgroundActivity(conversationId, {
        runningSubagents: counts.runningSubagents,
        stalledSubagents: counts.stalledSubagents,
      })
    } else {
      const runningProcesses = await client.request({
        path: `/v1/conversations/${encodeURIComponent(conversationId)}/background-tasks`,
        query: { include_tails: 'false' },
        method: 'GET',
        signal: controller.signal,
        parse: parseRunningProcessCount,
      })
      if (controller.signal.aborted || pollEntries.get(conversationId) !== entry) return
      entry.tasksFailures = 0
      reportConversationBackgroundActivity(conversationId, {
        runningProcesses,
      })
    }
  } catch (error) {
    if (loadPriorityAbortedControllers.has(controller)) {
      abortedForPriority = true
      return
    }
    if (controller.signal.aborted || isAbortError(error)) return
    if (pollEntries.get(conversationId) !== entry) return

    const status = extractErrorStatus(error)
    if (status === 404 || status === 410) {
      notFound = true
      if (kind === 'subagents') entry.subagentsFailures = 0
      else entry.tasksFailures = 0
      clearPartOrRemove(conversationId, kind)
    } else if (kind === 'subagents') {
      entry.subagentsFailures += 1
      if (entry.subagentsFailures >= TRANSIENT_FAILURE_RESET_THRESHOLD) {
        reportConversationBackgroundActivity(conversationId, {
          runningSubagents: 0,
          stalledSubagents: 0,
        })
      }
    } else {
      entry.tasksFailures += 1
      if (entry.tasksFailures >= TRANSIENT_FAILURE_RESET_THRESHOLD) {
        reportConversationBackgroundActivity(conversationId, {
          runningProcesses: 0,
        })
      }
    }
  } finally {
    if (loadPriorityAbortedControllers.delete(controller)) {
      abortedForPriority = true
    }
    releaseSlot()
    if (kind === 'subagents') {
      if (entry.subagentsController === controller) entry.subagentsController = null
      entry.subagentsInFlight = false
      const nextAt = Date.now() + (notFound ? NOT_FOUND_BACKOFF_MS : SUBAGENT_POLL_INTERVAL_MS)
      entry.subagentsNextAt = nextAt
      if (notFound) {
        entry.subagentsNotFoundUntil = nextAt
      }
    } else {
      if (entry.tasksController === controller) entry.tasksController = null
      entry.tasksInFlight = false
      if (abortedForPriority) {
        entry.tasksNextAt = Date.now()
      } else if (notFound) {
        entry.tasksNextAt = Date.now() + NOT_FOUND_BACKOFF_MS
      } else {
        const hasRunningProcesses = (backgroundActivityMap[conversationId]?.runningProcesses ?? 0) > 0
        const interval = hasRunningProcesses
          ? TASKS_POLL_ACTIVE_INTERVAL_MS
          : TASKS_POLL_IDLE_INTERVAL_MS
        entry.tasksNextAt = Date.now() + interval
      }
    }
    if (pollEntries.size > 0 && !isDocumentHidden() && !isPausedForConversationLoad()) {
      pumpQueue()
    } else {
      scheduleNextTick()
    }
  }
}

function pumpQueue(): void {
  if (pollEntries.size === 0 || isDocumentHidden() || isPausedForConversationLoad()) {
    clearScheduleTimer()
    return
  }
  const now = Date.now()
  while (inFlightCount < MAX_CONCURRENT_REQUESTS) {
    const task = findNextDueTask(now)
    if (!task) break
    void runPollTask(task.entry, task.kind)
  }
  scheduleNextTick()
}

function reconcileWatchers(): void {
  if (watchers.size === 0) {
    clearScheduleTimer()
    clearLoadPriorityResumeTimer()
    detachGlobalListeners()
    for (const entry of pollEntries.values()) {
      disposePollEntry(entry)
    }
    pollEntries.clear()
    watchedOrder = []
    lastResumeRefreshAt = Number.NEGATIVE_INFINITY
    return
  }

  const targetClients = new Map<string, ApiClient>()
  const nextOrder: string[] = []

  const pushTarget = (id: string | null, client: ApiClient) => {
    if (!id || targetClients.has(id) || nextOrder.length >= MAX_WATCHED_CONVERSATIONS) return
    targetClients.set(id, client)
    nextOrder.push(id)
  }

  for (const reg of watchers.values()) {
    pushTarget(reg.activeConversationId, reg.client)
  }
  for (const reg of watchers.values()) {
    for (const id of reg.ids) {
      pushTarget(id, reg.client)
      if (nextOrder.length >= MAX_WATCHED_CONVERSATIONS) break
    }
    if (nextOrder.length >= MAX_WATCHED_CONVERSATIONS) break
  }

  watchedOrder = nextOrder

  for (const [id, entry] of pollEntries.entries()) {
    if (!targetClients.has(id)) {
      disposePollEntry(entry)
      pollEntries.delete(id)
    }
  }

  const now = Date.now()
  for (let idx = 0; idx < nextOrder.length; idx += 1) {
    const id = nextOrder[idx]
    const client = targetClients.get(id)!
    const existing = pollEntries.get(id)
    if (existing) {
      existing.client = client
      continue
    }
    const entry: PollEntry = {
      conversationId: id,
      client,
      subagentsNextAt: now + idx * SUBAGENT_INITIAL_STAGGER_MS,
      tasksNextAt: now + TASKS_INITIAL_DELAY_MS + idx * TASKS_INITIAL_STAGGER_MS,
      subagentsNotFoundUntil: 0,
      subagentsInFlight: false,
      tasksInFlight: false,
      subagentsFailures: 0,
      tasksFailures: 0,
      subagentsController: null,
      tasksController: null,
      unsubscribeLiveSubagents: subscribeRunningSubagents(id, () => {
        syncFromLiveSubagentsStore(id)
      }),
    }
    pollEntries.set(id, entry)
  }

  if (pollEntries.size === 0) {
    clearScheduleTimer()
    detachGlobalListeners()
    return
  }

  attachGlobalListeners()
  pumpQueue()
}

function upsertWatcher(
  token: symbol,
  client: ApiClient,
  ids: readonly string[],
  activeConversationId: string | null,
): void {
  watchers.set(token, { client, ids, activeConversationId })
  reconcileWatchers()
}

function unregisterWatcher(token: symbol): void {
  if (!watchers.delete(token)) return
  reconcileWatchers()
}

/**
 * Registers visible conversation IDs in the global ref-counted background
 * activity poller (subagents + background shell tasks). Multiple mounted
 * components watching the same conversations share a single polling schedule.
 */
export function useWatchSessionsBackgroundActivity(
  client: ApiClient | null | undefined,
  conversationIds: readonly string[],
  options?: { activeConversationId?: string | null; enabled?: boolean },
): void {
  const [watcherToken] = useState(() => Symbol('session-bg-watcher'))
  const idsKey = normalizeConversationIds(conversationIds).join('\n')
  const activeId =
    typeof options?.activeConversationId === 'string' && options.activeConversationId.trim()
      ? options.activeConversationId.trim()
      : null
  const enabled = options?.enabled !== false && Boolean(client)

  useEffect(() => {
    if (!enabled || !client || (!idsKey && !activeId)) {
      unregisterWatcher(watcherToken)
      return
    }
    const ids = idsKey ? idsKey.split('\n') : []
    upsertWatcher(watcherToken, client, ids, activeId)
  }, [watcherToken, client, idsKey, activeId, enabled])

  useEffect(() => {
    return () => {
      unregisterWatcher(watcherToken)
    }
  }, [watcherToken])
}
