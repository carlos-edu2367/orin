import { useCallback, useEffect, useLayoutEffect, useMemo, useRef } from 'react'
import { useLocation } from 'react-router-dom'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import { ApiError } from '../../api/errors'
import { onUnauthenticated } from '../../api/session'
import { getActiveThemes } from '../../api/themes'
import { useSession } from '../../app/useSession'
import {
  configureGlobalEventsSession,
  subscribeGlobalEvents,
} from '../realtime/globalEventsClient'
import { ThemeSafeModeBanner } from './ThemeSafeModeBanner'
import {
  clearConversationScopeCache,
  extractConversationIdFromPathname,
  resolveScopeForPathname,
  setActiveRouteConversationId,
  subscribeRouteConversationScope,
} from './runtime/scopeCache'
import { themeRuntimeStore } from './runtime/store'

export const DEFAULT_FOCUS_REVALIDATE_MIN_MS = 5_000
export const DEFAULT_FETCH_RETRY_DELAYS_MS: readonly number[] = [500, 1_500, 4_000]
export const MAX_FETCH_RETRY_TOTAL_DELAY_MS = 6_000
/** Ends the boot pending state even if `/v1/themes/active` never answers. */
export const BOOT_PENDING_MAX_MS = 8_000

function isTerminalActiveFetchError(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 401 || error.status === 403 || error.status === 404)
}

export type ThemeScopeBridgeProps = {
  client?: ApiClient
  /** Minimum interval between focus-triggered `/v1/themes/active` reloads. */
  focusMinIntervalMs?: number
  /** Increasing backoff delays (ms) for retrying failed `/v1/themes/active` fetches (3 attempts by default, capped at ~6s total). */
  retryDelaysMs?: readonly number[]
  /** Custom EventSource factory for tests. */
  eventSourceFactory?: (url: string) => EventSource
  /** Render the recovery banner inline (default `true` for standalone tests; `App.tsx` renders it inside `.app-banner-stack`). */
  renderBanner?: boolean
}

/**
 * Mounted INSIDE `<BrowserRouter>` and `<SessionGate>`.
 *
 * Responsibilities:
 * - Maps the current route pathname (and cached conversation modes) to the active ThemeScope.
 * - Binds the confirmed session user to `themeRuntimeStore` (Stage 2 cache hydration + user switch cleanup).
 * - Fetches `GET /v1/themes/active` on mount/user change, `theme.changed` SSE events, SSE reconnects,
 *   polling ticks, and window focus (throttled by `focusMinIntervalMs`), with exponential backoff retries.
 * - Shares the single page-level global events connection with `OrinActivityCenter`.
 * - Renders the protected safe-mode / theme-error recovery banner.
 */
export function ThemeScopeBridge({
  client: providedClient,
  focusMinIntervalMs = DEFAULT_FOCUS_REVALIDATE_MIN_MS,
  retryDelaysMs = DEFAULT_FETCH_RETRY_DELAYS_MS,
  eventSourceFactory,
  renderBanner = true,
}: ThemeScopeBridgeProps) {
  const location = useLocation()
  const session = useSession()
  const client = useMemo(() => providedClient ?? createBrowserApiClient(), [providedClient])
  const userId = session.mode === 'local' ? 'local-user' : (session.user?.userId ?? null)

  const lastFetchAtRef = useRef<number>(0)
  const inFlightControllerRef = useRef<AbortController | null>(null)
  const retryTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const mountedRef = useRef(true)

  const clearRetryTimer = useCallback(() => {
    if (retryTimerRef.current !== null) {
      clearTimeout(retryTimerRef.current)
      retryTimerRef.current = null
    }
  }, [])

  const fetchActive = useCallback(
    async (
      options: { force?: boolean; minRevision?: number; retryAttempt?: number; elapsedDelayMs?: number } = {},
    ) => {
      const execute = async (opts: {
        force?: boolean
        minRevision?: number
        retryAttempt?: number
        elapsedDelayMs?: number
      }) => {
        if (!userId || !mountedRef.current) return
        const attempt = opts.retryAttempt ?? 0
        const elapsedDelayMs = opts.elapsedDelayMs ?? 0
        const now = Date.now()
        if (!opts.force && attempt === 0 && now - lastFetchAtRef.current < focusMinIntervalMs) {
          return
        }
        if (
          typeof opts.minRevision === 'number' &&
          opts.minRevision <= themeRuntimeStore.getSnapshot().revision
        ) {
          return
        }
        clearRetryTimer()
        lastFetchAtRef.current = now
        inFlightControllerRef.current?.abort()
        const controller = new AbortController()
        inFlightControllerRef.current = controller
        try {
          const active = await getActiveThemes(client, controller.signal)
          if (!mountedRef.current || controller.signal.aborted) return
          themeRuntimeStore.syncFromServer(active)
        } catch (error) {
          if (!mountedRef.current || controller.signal.aborted) return
          if (isTerminalActiveFetchError(error)) {
            themeRuntimeStore.markBootSettled()
            return
          }
          const remainingBudgetMs = MAX_FETCH_RETRY_TOTAL_DELAY_MS - elapsedDelayMs
          if (attempt < retryDelaysMs.length && remainingBudgetMs > 0) {
            const rawDelayMs = Math.max(0, retryDelaysMs[attempt])
            const delayMs = Math.min(rawDelayMs, remainingBudgetMs)
            retryTimerRef.current = setTimeout(() => {
              retryTimerRef.current = null
              if (!mountedRef.current) return
              void execute({
                force: true,
                minRevision: opts.minRevision,
                retryAttempt: attempt + 1,
                elapsedDelayMs: elapsedDelayMs + delayMs,
              })
            }, delayMs)
          } else {
            // Only end Stage 1 pending after retries are exhausted (or total wait cap is reached)
            themeRuntimeStore.markBootSettled()
          }
        } finally {
          if (inFlightControllerRef.current === controller) {
            inFlightControllerRef.current = null
          }
        }
      }
      await execute(options)
    },
    [clearRetryTimer, client, focusMinIntervalMs, retryDelaysMs, userId],
  )

  // 1. Sync route pathname -> active scope & active route conversationId BEFORE paint
  useLayoutEffect(() => {
    const convId = extractConversationIdFromPathname(location.pathname)
    setActiveRouteConversationId(convId)
    const currentScope = themeRuntimeStore.getSnapshot().scope
    const nextScope = resolveScopeForPathname(location.pathname, currentScope)
    themeRuntimeStore.setScope(nextScope)
  }, [location.pathname])

  // 1b. Hydrate Stage 2 cache for the confirmed session user BEFORE paint
  useLayoutEffect(() => {
    if (!userId) return
    const previousUser = themeRuntimeStore.getSnapshot().userId
    if (previousUser !== null && previousUser !== userId) {
      clearConversationScopeCache()
    }
    themeRuntimeStore.setAuthenticatedUser(userId)
  }, [userId])

  // 2. Listen for ConversationPane publishing the loaded mode for the active conversation route
  useEffect(() => {
    return subscribeRouteConversationScope((nextScope) => {
      themeRuntimeStore.setScope(nextScope)
    })
  }, [])

  // 3. Bind confirmed session user, load /active, subscribe to shared global events hub, and revalidate on focus
  useEffect(() => {
    mountedRef.current = true
    if (!userId) {
      clearRetryTimer()
      configureGlobalEventsSession(null)
      themeRuntimeStore.resetSession()
      clearConversationScopeCache()
      return () => {
        mountedRef.current = false
        clearRetryTimer()
      }
    }

    const previousUser = themeRuntimeStore.getSnapshot().userId
    if (previousUser !== null && previousUser !== userId) {
      clearConversationScopeCache()
    }
    themeRuntimeStore.setAuthenticatedUser(userId)
    configureGlobalEventsSession(userId)

    void fetchActive({ force: true })
    const bootPendingTimer = setTimeout(() => themeRuntimeStore.markBootSettled(), BOOT_PENDING_MAX_MS)

    const unsubscribeEvents = subscribeGlobalEvents({
      client,
      sessionUserKey: userId,
      eventSourceFactory,
      onEvent: (event) => {
        if (event.kind !== 'theme.changed') return
        const rawRev = event.payload.revision
        const minRevision = typeof rawRev === 'number' && Number.isFinite(rawRev) ? rawRev : undefined
        void fetchActive({ force: true, minRevision })
      },
      onPollTick: () => {
        void fetchActive({ force: true })
      },
      onReconnect: () => {
        void fetchActive({ force: true })
      },
    })

    const handleFocusOrVisible = () => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
      void fetchActive({ force: false })
    }

    if (typeof window !== 'undefined') {
      window.addEventListener('focus', handleFocusOrVisible)
    }
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', handleFocusOrVisible)
    }

    return () => {
      mountedRef.current = false
      clearRetryTimer()
      clearTimeout(bootPendingTimer)
      inFlightControllerRef.current?.abort()
      inFlightControllerRef.current = null
      unsubscribeEvents()
      if (typeof window !== 'undefined') {
        window.removeEventListener('focus', handleFocusOrVisible)
      }
      if (typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', handleFocusOrVisible)
      }
    }
  }, [clearRetryTimer, client, eventSourceFactory, fetchActive, userId])

  return renderBanner ? <ThemeSafeModeBanner client={client} canResetOnServer={Boolean(userId)} /> : null
}

/**
 * Mounted INSIDE `<BrowserRouter>` and OUTSIDE `<SessionGate>`.
 *
 * Ensures that logout / session invalidation (`orin:unauthenticated` or navigating to auth/invite
 * screens in server mode) immediately clears Stage 1 + Stage 2 theme caches, ends boot pending
 * state, and pauses the global events hub.
 */
export function ThemeSessionGuard() {
  const location = useLocation()

  useEffect(() => {
    const clearAll = () => {
      configureGlobalEventsSession(null)
      themeRuntimeStore.resetSession()
      clearConversationScopeCache()
    }
    return onUnauthenticated(clearAll)
  }, [])

  useEffect(() => {
    if (location.pathname === '/login' || location.pathname === '/setup') {
      configureGlobalEventsSession(null)
      if (themeRuntimeStore.getSnapshot().userId !== null) {
        themeRuntimeStore.resetSession()
        clearConversationScopeCache()
      } else {
        themeRuntimeStore.markBootSettled()
      }
      return
    }
    if (location.pathname === '/change-password' || location.pathname.startsWith('/invite/')) {
      themeRuntimeStore.markBootSettled()
    }
  }, [location.pathname])

  return null
}
