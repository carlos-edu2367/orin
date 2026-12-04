import { useEffect, useRef } from 'react'
import type { ApiClient } from '../../api/client'
import { sendPresenceHeartbeat } from '../../api/mobilePush'

export const PRESENCE_CLIENT_ID_STORAGE_KEY = 'orin.presence.client_id'
export const PRESENCE_HEARTBEAT_INTERVAL_MS = 30_000

function generatePresenceClientId(): string {
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return `tab_${crypto.randomUUID().replace(/-/g, '').slice(0, 20)}`
    }
  } catch {
    // Fallback below
  }
  return `tab_${Math.random().toString(36).slice(2, 12)}${Date.now().toString(36)}`
}

export function getOrCreatePresenceClientId(): string {
  try {
    if (typeof window !== 'undefined' && window.sessionStorage) {
      const existing = window.sessionStorage.getItem(PRESENCE_CLIENT_ID_STORAGE_KEY)
      if (existing && existing.trim()) {
        return existing.trim()
      }
      const created = generatePresenceClientId()
      window.sessionStorage.setItem(PRESENCE_CLIENT_ID_STORAGE_KEY, created)
      return created
    }
  } catch {
    // Ignore storage access errors in restricted/private environments
  }
  return generatePresenceClientId()
}

function detectPresenceSurface(): 'web' | 'desktop' {
  if (typeof window !== 'undefined' && Boolean(window.orinDesktop)) {
    return 'desktop'
  }
  return 'web'
}

export type UsePresenceHeartbeatOptions = {
  client?: ApiClient | null
  activeConversationId?: string | null
  enabled?: boolean
  intervalMs?: number
}

export function usePresenceHeartbeat({
  client,
  activeConversationId = null,
  enabled = true,
  intervalMs = PRESENCE_HEARTBEAT_INTERVAL_MS,
}: UsePresenceHeartbeatOptions): void {
  const activeConversationIdRef = useRef<string | null>(activeConversationId)
  useEffect(() => {
    activeConversationIdRef.current = activeConversationId
  }, [activeConversationId])

  useEffect(() => {
    if (!enabled || !client || typeof window === 'undefined' || typeof document === 'undefined') {
      return
    }

    const clientId = getOrCreatePresenceClientId()
    const surface = detectPresenceSurface()
    let windowFocused = typeof document.hasFocus === 'function' ? document.hasFocus() : true
    let sentUnfocused = false
    let intervalId: number | null = null
    let disposed = false

    const isActivelyFocused = () => document.visibilityState === 'visible' && windowFocused

    const stopPolling = () => {
      if (intervalId !== null) {
        window.clearInterval(intervalId)
        intervalId = null
      }
    }

    const sendPulse = (focused: boolean) => {
      if (disposed) return
      try {
        void sendPresenceHeartbeat(client, {
          surface,
          client_id: clientId,
          window_focused: focused,
          active_conversation_id: activeConversationIdRef.current ?? null,
        }).catch(() => {
          // Silently ignore network/401/403/404 errors in local/unauthenticated modes
        })
      } catch {
        // Guard against synchronous errors in custom/minimal test stubs
      }
    }

    const startPolling = () => {
      stopPolling()
      if (disposed || !isActivelyFocused()) return
      intervalId = window.setInterval(() => {
        if (isActivelyFocused()) {
          sendPulse(true)
        } else {
          stopPolling()
        }
      }, intervalMs)
    }

    const handleBecameInactive = () => {
      stopPolling()
      if (!sentUnfocused) {
        sentUnfocused = true
        sendPulse(false)
      }
    }

    const handleBecameActive = () => {
      if (!isActivelyFocused()) return
      sentUnfocused = false
      sendPulse(true)
      startPolling()
    }

    const onFocus = () => {
      windowFocused = true
      handleBecameActive()
    }

    const onBlur = () => {
      windowFocused = false
      handleBecameInactive()
    }

    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        handleBecameActive()
      } else {
        handleBecameInactive()
      }
    }

    window.addEventListener('focus', onFocus)
    window.addEventListener('blur', onBlur)
    document.addEventListener('visibilitychange', onVisibilityChange)

    if (isActivelyFocused()) {
      sendPulse(true)
      startPolling()
    }

    return () => {
      disposed = true
      stopPolling()
      window.removeEventListener('focus', onFocus)
      window.removeEventListener('blur', onBlur)
      document.removeEventListener('visibilitychange', onVisibilityChange)
    }
  }, [client, enabled, intervalMs])
}
