import { useEffect, useMemo, type ReactNode } from 'react'
import { BrowserRouter, Navigate, Route, Routes, useNavigate } from 'react-router-dom'
import { createBrowserApiClient } from '../api/client'
import { RouteErrorBoundary } from '../components/AppErrorBoundary'
import { GlobalWakeWordListener } from '../features/conversations/live/GlobalWakeWordListener'
import { KeybindingsProvider } from '../features/keybindings/engine'
import { OnboardingGate } from '../features/onboarding/OnboardingGate'
import { routes, type RouteDefinition } from './routes'
import { SessionGate } from './SessionGate'
import { UpdateBanner } from '../components/UpdateBanner'
import { I18nProvider } from '../i18n'
import { UserPreferencesProvider } from './UserPreferencesContext'
import { PulseLiveProvider } from '../features/pulse/PulseLiveContext'
import { ThemeScopeBridge, ThemeSessionGuard } from '../features/themes/ThemeScopeBridge'
import { ThemeSafeModeBanner } from '../features/themes/ThemeSafeModeBanner'
import { ThemeEditorHost } from '../features/themes/editor/ThemeEditorHost'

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

export function renderRouteTree(list: readonly RouteDefinition[], prefix = 'r'): ReactNode[] {
  return list.map((route, idx) => {
    const key = `${prefix}-${route.path ?? (route.index ? 'index' : 'layout')}-${idx}`
    const wrappedElement = (
      <RouteErrorBoundary fallback={route.errorElement}>{route.element}</RouteErrorBoundary>
    )
    if (route.index) {
      return <Route key={key} index element={wrappedElement} />
    }
    if (route.children && route.children.length > 0) {
      return (
        <Route key={key} path={route.path} element={wrappedElement}>
          {renderRouteTree(route.children, key)}
        </Route>
      )
    }
    return <Route key={key} path={route.path} element={wrappedElement} />
  })
}

export function App() {
  // W7: one keybinding engine for the whole interface (defaults, then the person's keybindings.json files).
  const client = useMemo(() => createBrowserApiClient(), [])
  return (
    <I18nProvider>
      <KeybindingsProvider client={client}>
        <BrowserRouter>
          <ThemeSessionGuard />
          <SessionGate>
            <ThemeScopeBridge client={client} renderBanner={false} />
            <div className="app-banner-stack">
              <ThemeSafeModeBanner client={client} />
              <UpdateBanner />
            </div>
            <UserPreferencesProvider client={client}>
              <PulseLiveProvider client={client}>
                <OnboardingGate client={client}>
                  <DesktopDeepLinkListener />
                  <GlobalWakeWordListener client={client} />
                  <Routes>
                    {renderRouteTree(routes)}
                    <Route path="*" element={<Navigate to="/" replace />} />
                  </Routes>
                  <ThemeEditorHost client={client} />
                </OnboardingGate>
              </PulseLiveProvider>
            </UserPreferencesProvider>
          </SessionGate>
        </BrowserRouter>
      </KeybindingsProvider>
    </I18nProvider>
  )
}
