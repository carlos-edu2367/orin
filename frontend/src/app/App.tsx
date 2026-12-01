import { useEffect, useMemo } from 'react'
import { BrowserRouter, Route, Routes, useNavigate } from 'react-router-dom'
import { createBrowserApiClient } from '../api/client'
import { RouteErrorBoundary } from '../components/AppErrorBoundary'
import { GlobalWakeWordListener } from '../features/conversations/live/GlobalWakeWordListener'
import { KeybindingsProvider } from '../features/keybindings/engine'
import { OnboardingGate } from '../features/onboarding/OnboardingGate'
import { routes } from './routes'
import { SessionGate } from './SessionGate'
import { UpdateBanner } from '../components/UpdateBanner'

const SAFE_DEEP_LINK_ID = /^[a-zA-Z0-9_-]{1,128}$/

export function buildConversationDeepLinkPath(target: unknown): string | null {
  if (!target || typeof target !== 'object') return null
  const candidate = target as { conversationId?: unknown; projectId?: unknown }
  if (typeof candidate.conversationId !== 'string' || !SAFE_DEEP_LINK_ID.test(candidate.conversationId)) {
    return null
  }
  if (candidate.projectId !== undefined && candidate.projectId !== null && candidate.projectId !== '') {
    if (typeof candidate.projectId !== 'string' || !SAFE_DEEP_LINK_ID.test(candidate.projectId)) {
      return null
    }
    return `/projects/${encodeURIComponent(candidate.projectId)}/chats/${encodeURIComponent(candidate.conversationId)}`
  }
  return `/chats/${encodeURIComponent(candidate.conversationId)}`
}

export function DesktopDeepLinkListener() {
  const navigate = useNavigate()
  useEffect(() => {
    const off = window.orinDesktop?.onOpenConversation?.((target) => {
      const path = buildConversationDeepLinkPath(target)
      if (path) {
        navigate(path)
      }
    })
    return () => { off?.() }
  }, [navigate])
  return null
}

export function App() {
  // W7: one keybinding engine for the whole interface (defaults, then the person's keybindings.json files).
  const client = useMemo(() => createBrowserApiClient(), [])
  return (
    <KeybindingsProvider client={client}>
      <UpdateBanner />
      <BrowserRouter>
        <SessionGate>
          <OnboardingGate client={client}>
            <DesktopDeepLinkListener />
            <GlobalWakeWordListener client={client} />
            <Routes>
              {routes.map((route) => (
                <Route
                  key={route.path}
                  path={route.path}
                  element={<RouteErrorBoundary fallback={route.errorElement}>{route.element}</RouteErrorBoundary>}
                />
              ))}
              <Route
                path="*"
                element={<RouteErrorBoundary fallback={routes[0].errorElement}>{routes[0].element}</RouteErrorBoundary>}
              />
            </Routes>
          </OnboardingGate>
        </SessionGate>
      </BrowserRouter>
    </KeybindingsProvider>
  )
}
