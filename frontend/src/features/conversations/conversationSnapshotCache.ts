import type { ApiClient } from '../../api/client'
import type { Conversation } from '../../api/conversations'
import { listCustomAgents, type CustomAgent } from '../../api/customAgents'
import { listPluginCommands, type PluginCommand } from '../../api/plugins'
import { listSkills, type SkillList } from '../../api/skills'
import type { ConversationActivityEvent } from './activityTypes'

export const MAX_CACHED_CONVERSATIONS = 12
export const MAX_CACHED_EVENTS = 400
export const COMPOSER_CATALOG_CACHE_TTL_MS = 60_000

export type CachedConversationEntry = {
  conversation: Conversation
  events: ConversationActivityEvent[]
  cursor: string
  hasOlderActivities: boolean
  oldestActivityId: number | null
  hasOlderMessages: boolean
  oldestMessageSequence: number | null
  hasMoreTurns: boolean
  oldestTurnCursor: string | null
  cachedAt: number
}

export type CachedConversationInput = Omit<CachedConversationEntry, 'cachedAt'> & {
  cachedAt?: number
}

type TimedCacheValue<T> = {
  value: T
  expiresAt: number
}

type ComposerCatalogCache = {
  customAgents?: TimedCacheValue<CustomAgent[]>
  pluginCommands?: TimedCacheValue<PluginCommand[]>
  skills?: Map<number, TimedCacheValue<SkillList>>
}

let snapshotCaches = new WeakMap<object, Map<string, CachedConversationEntry>>()
let composerCatalogCaches = new WeakMap<object, ComposerCatalogCache>()

function scopeOf(client: ApiClient): object {
  return typeof client.cacheScope === 'function' ? client.cacheScope() : client
}

function getClientSnapshotMap(
  client: ApiClient,
  create: boolean,
): Map<string, CachedConversationEntry> | undefined {
  const scope = scopeOf(client)
  let cache = snapshotCaches.get(scope)
  if (!cache && create) {
    cache = new Map<string, CachedConversationEntry>()
    snapshotCaches.set(scope, cache)
  }
  return cache
}

function getClientCatalogCache(client: ApiClient, create: boolean): ComposerCatalogCache | undefined {
  const scope = scopeOf(client)
  let cache = composerCatalogCaches.get(scope)
  if (!cache && create) {
    cache = {}
    composerCatalogCaches.set(scope, cache)
  }
  return cache
}

export function getCachedConversationSnapshot(
  client: ApiClient,
  conversationId: string,
): CachedConversationEntry | null {
  if (!conversationId) return null
  const cache = getClientSnapshotMap(client, false)
  if (!cache) return null
  const entry = cache.get(conversationId)
  if (!entry) return null
  // Refresh LRU recency on read.
  cache.delete(conversationId)
  cache.set(conversationId, entry)
  return entry
}

export function setCachedConversationSnapshot(
  client: ApiClient,
  conversationId: string,
  entry: CachedConversationInput,
): CachedConversationEntry {
  const trimmedEvents =
    entry.events.length > MAX_CACHED_EVENTS
      ? entry.events.slice(-MAX_CACHED_EVENTS)
      : entry.events.slice()
  const normalized: CachedConversationEntry = {
    conversation: entry.conversation,
    events: trimmedEvents,
    cursor: entry.cursor,
    hasOlderActivities: entry.hasOlderActivities,
    oldestActivityId: entry.oldestActivityId,
    hasOlderMessages: entry.hasOlderMessages,
    oldestMessageSequence: entry.oldestMessageSequence,
    hasMoreTurns: entry.hasMoreTurns,
    oldestTurnCursor: entry.oldestTurnCursor,
    cachedAt: entry.cachedAt ?? Date.now(),
  }
  if (!conversationId || entry.conversation.conversation_id !== conversationId) {
    return normalized
  }
  const cache = getClientSnapshotMap(client, true)!
  cache.delete(conversationId)
  cache.set(conversationId, normalized)
  while (cache.size > MAX_CACHED_CONVERSATIONS) {
    const oldestKey = cache.keys().next().value
    if (oldestKey === undefined) break
    cache.delete(oldestKey)
  }
  return normalized
}

export function invalidateConversationSnapshot(client: ApiClient, conversationId: string): void {
  if (!conversationId) return
  const cache = getClientSnapshotMap(client, false)
  cache?.delete(conversationId)
}

export function clearConversationSnapshotCache(client?: ApiClient): void {
  if (client) {
    snapshotCaches.delete(scopeOf(client))
    return
  }
  snapshotCaches = new WeakMap<object, Map<string, CachedConversationEntry>>()
}

export function clearComposerCatalogCache(client?: ApiClient): void {
  if (client) {
    composerCatalogCaches.delete(scopeOf(client))
    return
  }
  composerCatalogCaches = new WeakMap<object, ComposerCatalogCache>()
}

export function getCachedCustomAgents(
  client: ApiClient,
  signal?: AbortSignal,
): Promise<CustomAgent[]> {
  const cache = getClientCatalogCache(client, true)!
  const now = Date.now()
  if (cache.customAgents && now < cache.customAgents.expiresAt) {
    return Promise.resolve(cache.customAgents.value)
  }
  return listCustomAgents(client, signal).then((agents) => {
    cache.customAgents = {
      value: agents,
      expiresAt: Date.now() + COMPOSER_CATALOG_CACHE_TTL_MS,
    }
    return agents
  })
}

export function getCachedPluginCommands(
  client: ApiClient,
  signal?: AbortSignal,
): Promise<PluginCommand[]> {
  const cache = getClientCatalogCache(client, true)!
  const now = Date.now()
  if (cache.pluginCommands && now < cache.pluginCommands.expiresAt) {
    return Promise.resolve(cache.pluginCommands.value)
  }
  return listPluginCommands(client, signal).then((commands) => {
    cache.pluginCommands = {
      value: commands,
      expiresAt: Date.now() + COMPOSER_CATALOG_CACHE_TTL_MS,
    }
    return commands
  })
}

export function getCachedSkills(
  client: ApiClient,
  limit = 100,
  signal?: AbortSignal,
): Promise<SkillList> {
  const cache = getClientCatalogCache(client, true)!
  const now = Date.now()
  const cached = cache.skills?.get(limit)
  if (cached && now < cached.expiresAt) {
    return Promise.resolve(cached.value)
  }
  return listSkills(client, { limit }, signal).then((list) => {
    if (!cache.skills) {
      cache.skills = new Map<number, TimedCacheValue<SkillList>>()
    }
    cache.skills.set(limit, {
      value: list,
      expiresAt: Date.now() + COMPOSER_CATALOG_CACHE_TTL_MS,
    })
    return list
  })
}
