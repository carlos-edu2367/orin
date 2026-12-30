import { useSyncExternalStore } from 'react'
import type { AgentRunItem } from '../../api/conversations'

const EMPTY_AGENT_IDS: ReadonlySet<string> = Object.freeze(new Set<string>())

export type SubagentHealthSummary = {
  stalledIds: ReadonlySet<string>
  failedIds: ReadonlySet<string>
}

const EMPTY_HEALTH_SUMMARY: SubagentHealthSummary = Object.freeze({
  stalledIds: EMPTY_AGENT_IDS,
  failedIds: EMPTY_AGENT_IDS,
})

const TERMINAL_AGENT_STATES: ReadonlySet<string> = new Set([
  'completed',
  'succeeded',
  'success',
  'failed',
  'error',
  'stopped',
  'cancelled',
  'canceled',
  'idle',
])

export const RUNNING_AGENT_STATES: ReadonlySet<string> = new Set([
  'running',
  'working',
  'thinking',
  'streaming',
  'starting',
  'queued',
  'waiting_tool',
  'waiting_user',
  'waiting_agent',
  'retrying',
  'stalled',
])

export function isAgentStateRunning(state: string | null | undefined): boolean {
  return RUNNING_AGENT_STATES.has(String(state ?? '').trim().toLowerCase())
}

/**
 * Returns true when an agent identifier represents the primary/main agent
 * rather than a delegated subagent (e.g. "main" or "agent:<convId>:main").
 */
export function isMainAgentId(agentId: string | null | undefined): boolean {
  if (!agentId) return true
  const trimmed = agentId.trim()
  return trimmed === '' || trimmed === 'main' || trimmed.endsWith(':main')
}

export function extractRunningSubagentIds(runs: readonly AgentRunItem[] | null | undefined): ReadonlySet<string> {
  if (!runs || runs.length === 0) return EMPTY_AGENT_IDS
  const next = new Set<string>()
  for (const run of runs) {
    if (!run?.agent_id) continue
    if (isMainAgentId(run.agent_id)) continue
    const stateLower = String(run.state ?? '').trim().toLowerCase()
    if (isAgentStateRunning(stateLower) || (run.stalled === true && !TERMINAL_AGENT_STATES.has(stateLower))) {
      next.add(run.agent_id)
    }
  }
  return next.size > 0 ? next : EMPTY_AGENT_IDS
}

export function extractSubagentHealth(runs: readonly AgentRunItem[] | null | undefined): SubagentHealthSummary {
  if (!runs || runs.length === 0) return EMPTY_HEALTH_SUMMARY
  const stalled = new Set<string>()
  const failed = new Set<string>()
  for (const run of runs) {
    if (!run?.agent_id) continue
    if (isMainAgentId(run.agent_id)) continue
    const stateLower = String(run.state ?? '').trim().toLowerCase()
    const healthLower = String(run.health ?? '').trim().toLowerCase()
    if (healthLower === 'failed' || stateLower === 'failed' || stateLower === 'error') {
      failed.add(run.agent_id)
    } else if (
      (run.stalled === true || healthLower === 'stalled' || stateLower === 'stalled') &&
      !TERMINAL_AGENT_STATES.has(stateLower)
    ) {
      stalled.add(run.agent_id)
    }
  }
  if (stalled.size === 0 && failed.size === 0) return EMPTY_HEALTH_SUMMARY
  return {
    stalledIds: stalled.size > 0 ? stalled : EMPTY_AGENT_IDS,
    failedIds: failed.size > 0 ? failed : EMPTY_AGENT_IDS,
  }
}

type Listener = () => void

const runningByConversation = new Map<string, ReadonlySet<string>>()
const healthByConversation = new Map<string, SubagentHealthSummary>()
const listenersByConversation = new Map<string, Set<Listener>>()

function setsEqual(a: ReadonlySet<string>, b: ReadonlySet<string>): boolean {
  if (a === b) return true
  if (a.size !== b.size) return false
  for (const item of a) {
    if (!b.has(item)) return false
  }
  return true
}

function healthEqual(a: SubagentHealthSummary, b: SubagentHealthSummary): boolean {
  return setsEqual(a.stalledIds, b.stalledIds) && setsEqual(a.failedIds, b.failedIds)
}

function notifyConversation(conversationId: string): void {
  const listeners = listenersByConversation.get(conversationId)
  if (!listeners || listeners.size === 0) return
  for (const listener of listeners) {
    listener()
  }
}

export function publishRunningSubagents(
  conversationId: string,
  runs: readonly AgentRunItem[] | null | undefined,
): void {
  if (!conversationId) return
  const nextRunning = extractRunningSubagentIds(runs)
  const prevRunning = runningByConversation.get(conversationId) ?? EMPTY_AGENT_IDS
  const nextHealth = extractSubagentHealth(runs)
  const prevHealth = healthByConversation.get(conversationId) ?? EMPTY_HEALTH_SUMMARY

  let changed = false
  if (!setsEqual(prevRunning, nextRunning)) {
    if (nextRunning.size === 0) {
      runningByConversation.delete(conversationId)
    } else {
      runningByConversation.set(conversationId, nextRunning)
    }
    changed = true
  }
  if (!healthEqual(prevHealth, nextHealth)) {
    if (nextHealth.stalledIds.size === 0 && nextHealth.failedIds.size === 0) {
      healthByConversation.delete(conversationId)
    } else {
      healthByConversation.set(conversationId, nextHealth)
    }
    changed = true
  }
  if (changed) notifyConversation(conversationId)
}

export function publishSubagentHealth(
  conversationId: string,
  summary: { stalledIds?: Iterable<string>; failedIds?: Iterable<string> },
): void {
  if (!conversationId) return
  const stalled = new Set<string>()
  for (const id of summary.stalledIds ?? []) {
    if (!isMainAgentId(id)) stalled.add(id)
  }
  const failed = new Set<string>()
  for (const id of summary.failedIds ?? []) {
    if (!isMainAgentId(id)) failed.add(id)
  }
  const nextHealth: SubagentHealthSummary =
    stalled.size === 0 && failed.size === 0
      ? EMPTY_HEALTH_SUMMARY
      : {
          stalledIds: stalled.size > 0 ? stalled : EMPTY_AGENT_IDS,
          failedIds: failed.size > 0 ? failed : EMPTY_AGENT_IDS,
        }
  const prevHealth = healthByConversation.get(conversationId) ?? EMPTY_HEALTH_SUMMARY
  if (healthEqual(prevHealth, nextHealth)) return
  if (nextHealth === EMPTY_HEALTH_SUMMARY) {
    healthByConversation.delete(conversationId)
  } else {
    healthByConversation.set(conversationId, nextHealth)
  }
  notifyConversation(conversationId)
}

export function setRunningSubagentIds(conversationId: string, agentIds: Iterable<string>): void {
  if (!conversationId) return
  const next = new Set<string>()
  for (const id of agentIds) {
    if (!isMainAgentId(id)) next.add(id)
  }
  const normalized: ReadonlySet<string> = next.size > 0 ? next : EMPTY_AGENT_IDS
  const prev = runningByConversation.get(conversationId) ?? EMPTY_AGENT_IDS
  if (setsEqual(prev, normalized)) return
  if (normalized.size === 0) {
    runningByConversation.delete(conversationId)
  } else {
    runningByConversation.set(conversationId, normalized)
  }
  notifyConversation(conversationId)
}

export function getRunningSubagents(conversationId: string | null | undefined): ReadonlySet<string> {
  if (!conversationId) return EMPTY_AGENT_IDS
  return runningByConversation.get(conversationId) ?? EMPTY_AGENT_IDS
}

export function getSubagentHealth(conversationId: string | null | undefined): SubagentHealthSummary {
  if (!conversationId) return EMPTY_HEALTH_SUMMARY
  return healthByConversation.get(conversationId) ?? EMPTY_HEALTH_SUMMARY
}

export function subscribeRunningSubagents(conversationId: string, listener: Listener): () => void {
  let set = listenersByConversation.get(conversationId)
  if (!set) {
    set = new Set()
    listenersByConversation.set(conversationId, set)
  }
  set.add(listener)
  return () => {
    const current = listenersByConversation.get(conversationId)
    if (!current) return
    current.delete(listener)
    if (current.size === 0) {
      listenersByConversation.delete(conversationId)
    }
  }
}

export function clearRunningSubagents(conversationId?: string): void {
  if (conversationId) {
    const hadRun = runningByConversation.delete(conversationId)
    const hadHealth = healthByConversation.delete(conversationId)
    if (hadRun || hadHealth) notifyConversation(conversationId)
    return
  }
  const ids = new Set<string>([...runningByConversation.keys(), ...healthByConversation.keys()])
  runningByConversation.clear()
  healthByConversation.clear()
  for (const id of ids) notifyConversation(id)
}

const noopSubscribe = () => () => {}

export function useRunningSubagents(
  conversationId: string | null | undefined,
  enabled = true,
): ReadonlySet<string> {
  const activeId = enabled && conversationId ? conversationId : null
  return useSyncExternalStore(
    activeId
      ? (listener) => subscribeRunningSubagents(activeId, listener)
      : noopSubscribe,
    () => (activeId ? getRunningSubagents(activeId) : EMPTY_AGENT_IDS),
    () => EMPTY_AGENT_IDS,
  )
}

export function useSubagentHealth(
  conversationId: string | null | undefined,
  enabled = true,
): SubagentHealthSummary {
  const activeId = enabled && conversationId ? conversationId : null
  return useSyncExternalStore(
    activeId
      ? (listener) => subscribeRunningSubagents(activeId, listener)
      : noopSubscribe,
    () => (activeId ? getSubagentHealth(activeId) : EMPTY_HEALTH_SUMMARY),
    () => EMPTY_HEALTH_SUMMARY,
  )
}
