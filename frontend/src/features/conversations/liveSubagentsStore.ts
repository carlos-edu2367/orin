import { useSyncExternalStore } from 'react'
import type { AgentRunItem } from '../../api/conversations'

const EMPTY_AGENT_IDS: ReadonlySet<string> = Object.freeze(new Set<string>())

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
    if (isAgentStateRunning(run.state)) {
      next.add(run.agent_id)
    }
  }
  return next.size > 0 ? next : EMPTY_AGENT_IDS
}

type Listener = () => void

const runningByConversation = new Map<string, ReadonlySet<string>>()
const listenersByConversation = new Map<string, Set<Listener>>()

function setsEqual(a: ReadonlySet<string>, b: ReadonlySet<string>): boolean {
  if (a === b) return true
  if (a.size !== b.size) return false
  for (const item of a) {
    if (!b.has(item)) return false
  }
  return true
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
  const next = extractRunningSubagentIds(runs)
  const prev = runningByConversation.get(conversationId) ?? EMPTY_AGENT_IDS
  if (setsEqual(prev, next)) return
  if (next.size === 0) {
    runningByConversation.delete(conversationId)
  } else {
    runningByConversation.set(conversationId, next)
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
    const had = runningByConversation.delete(conversationId)
    if (had) notifyConversation(conversationId)
    return
  }
  const ids = Array.from(runningByConversation.keys())
  runningByConversation.clear()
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
