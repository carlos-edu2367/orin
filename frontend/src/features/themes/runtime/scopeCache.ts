import type { ThemeScope } from '../engine'

export const MAX_CONVERSATION_SCOPE_CACHE = 200

const conversationModeCache = new Map<string, ThemeScope>()
let activeRouteConversationId: string | null = null
const scopeChangeListeners = new Set<(scope: ThemeScope) => void>()

export type ConversationRouteMatch = {
  conversationId: string
}

const CHAT_ROUTE_RE = /^\/(?:projects\/[^/]+\/)?chats\/([^/]+)(?:\/overview)?\/?$/

export function extractConversationIdFromPathname(pathname: string): string | null {
  const match = CHAT_ROUTE_RE.exec(pathname)
  if (!match) return null
  try {
    return decodeURIComponent(match[1])
  } catch {
    return match[1]
  }
}

export function normalizeConversationModeToScope(mode: string | null | undefined): ThemeScope {
  if (mode === 'code') return 'code'
  if (mode === 'pulse' || mode === 'friend') return 'pulse'
  return 'chat'
}

export function getCachedConversationScope(conversationId: string): ThemeScope | null {
  const existing = conversationModeCache.get(conversationId)
  if (!existing) return null
  // Refresh LRU recency
  conversationModeCache.delete(conversationId)
  conversationModeCache.set(conversationId, existing)
  return existing
}

export function setCachedConversationScope(conversationId: string, scope: ThemeScope): void {
  if (!conversationId) return
  if (conversationModeCache.has(conversationId)) {
    conversationModeCache.delete(conversationId)
  }
  conversationModeCache.set(conversationId, scope)
  while (conversationModeCache.size > MAX_CONVERSATION_SCOPE_CACHE) {
    const oldestKey = conversationModeCache.keys().next().value
    if (oldestKey === undefined) break
    conversationModeCache.delete(oldestKey)
  }
}

export function getConversationScopeCacheSize(): number {
  return conversationModeCache.size
}

/**
 * Resolves the active ThemeScope from a pathname (Spec Section 8):
 * - `/pulse*` -> `'pulse'`
 * - `/chats/:id` and `/projects/:id/chats/:id` (with or without `/overview`):
 *   uses cached `conversationId -> scope`, or preserves `currentScope` until the conversation loads.
 * - Any other route (Home, Projects, Library, Memory, Integrations, Schedules, Pipelines, Settings,
 *   Login, Onboarding, Orin PC) -> `'general'`.
 */
export function resolveScopeForPathname(pathname: string, currentScope: ThemeScope): ThemeScope {
  if (pathname === '/pulse' || pathname.startsWith('/pulse/')) {
    return 'pulse'
  }
  const convId = extractConversationIdFromPathname(pathname)
  if (convId !== null) {
    return getCachedConversationScope(convId) ?? currentScope
  }
  return 'general'
}

export function setActiveRouteConversationId(conversationId: string | null): void {
  activeRouteConversationId = conversationId
}

export function subscribeRouteConversationScope(listener: (scope: ThemeScope) => void): () => void {
  scopeChangeListeners.add(listener)
  return () => {
    scopeChangeListeners.delete(listener)
  }
}

/**
 * Called by `ConversationPane` once the conversation snapshot's mode is known.
 * `variant="panel"` (including Orin PC) NEVER updates the cache or active theme scope.
 */
export function publishConversationScope(
  conversationId: string,
  mode: string | null | undefined,
  options: { isPanel?: boolean } = {},
): void {
  if (options.isPanel || !conversationId) return
  const scope = normalizeConversationModeToScope(mode)
  setCachedConversationScope(conversationId, scope)
  if (activeRouteConversationId === conversationId) {
    for (const listener of Array.from(scopeChangeListeners)) {
      listener(scope)
    }
  }
}

export function clearConversationScopeCache(): void {
  conversationModeCache.clear()
  activeRouteConversationId = null
}
