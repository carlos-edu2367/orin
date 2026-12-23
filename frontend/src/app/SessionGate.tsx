import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { getMe, logout, type SessionState } from '../api/auth'
import { readBrowserSessionBootstrap } from '../api/browserSession'
import { createBrowserApiClient, type ApiClient } from '../api/client'
import { ApiError } from '../api/errors'
import { onUnauthenticated, setSessionCsrf } from '../api/session'
import { AcceptInvitePage } from '../features/auth/AcceptInvitePage'
import { ChangePasswordPage } from '../features/auth/ChangePasswordPage'
import { LoginPage } from '../features/auth/LoginPage'
import { SetupPage } from '../features/auth/SetupPage'
import { afterOnboarding } from '../features/onboarding/destination'
import { resolveScopeForPathname } from '../features/themes/runtime/scopeCache'
import { themeRuntimeStore } from '../features/themes/runtime/store'
import { useI18n } from '../i18n'
import { SessionContext, type SessionContextValue } from './useSession'

type GateState =
  | { status: 'loading' }
  | { status: 'anonymous' }
  | { status: 'setup' }
  | { status: 'error' }
  | { status: 'ready'; session: SessionState }

const AUTH_PATHS = new Set(['/login', '/setup', '/change-password'])

function extractInviteToken(pathname: string): string | null {
  if (!pathname.startsWith('/invite/')) return null
  const raw = pathname.slice('/invite/'.length).split('/')[0] ?? ''
  if (!raw) return null
  try {
    return decodeURIComponent(raw)
  } catch {
    return raw
  }
}

export function SessionGate({ children, client: providedClient }: { children: ReactNode; client?: ApiClient }) {
  const sessionMode = typeof document !== 'undefined' && readBrowserSessionBootstrap(document).status === 'session'
  if (!sessionMode) return <>{children}</>
  return <ServerSessionGate client={providedClient}>{children}</ServerSessionGate>
}

function ServerSessionGate({ children, client: providedClient }: { children: ReactNode; client?: ApiClient }) {
  const { t } = useI18n()
  const client = useMemo(() => providedClient ?? createBrowserApiClient(), [providedClient])
  const navigate = useNavigate()
  const location = useLocation()
  const [state, setState] = useState<GateState>({ status: 'loading' })

  const apply = useCallback((next: GateState) => {
    setSessionCsrf(next.status === 'ready' ? next.session.csrfToken ?? undefined : undefined)
    if (next.status === 'ready' && !next.session.user.mustChangePassword) {
      // Hydrate Stage 2 compiled cache for the confirmed user before the shell mounts.
      const pathname = typeof window !== 'undefined' ? window.location.pathname : '/'
      const nextScope = resolveScopeForPathname(pathname, themeRuntimeStore.getSnapshot().scope)
      themeRuntimeStore.setScope(nextScope)
      themeRuntimeStore.setAuthenticatedUser(next.session.user.userId)
    }
    setState(next)
  }, [])
  const accept = useCallback((session: SessionState) => apply({ status: 'ready', session }), [apply])

  const resolve = useCallback(async (): Promise<GateState> => {
    try {
      return { status: 'ready', session: await getMe(client) }
    } catch (error) {
      if (error instanceof ApiError && error.code === 'setup_required') return { status: 'setup' }
      if (error instanceof ApiError && error.status === 401) return { status: 'anonymous' }
      return { status: 'error' }
    }
  }, [client])

  const load = useCallback(async () => apply(await resolve()), [apply, resolve])

  useEffect(() => {
    let active = true
    void resolve().then((next) => { if (active) apply(next) })
    return () => { active = false }
  }, [apply, resolve])
  useEffect(() => onUnauthenticated(() => { setSessionCsrf(undefined); setState({ status: 'anonymous' }) }), [])

  const nextPath = new URLSearchParams(location.search).get('next')
  const inviteToken = extractInviteToken(location.pathname)
  const isInviteRoute = location.pathname.startsWith('/invite/')

  useEffect(() => {
    const here = location.pathname
    if (state.status === 'anonymous' && here !== '/login' && !isInviteRoute) {
      navigate(`/login?next=${encodeURIComponent(here + location.search)}`, { replace: true })
    }
    if (state.status === 'setup' && here !== '/setup') navigate('/setup', { replace: true })
    if (state.status === 'ready' && state.session.user.mustChangePassword && here !== '/change-password') navigate('/change-password', { replace: true })
    if (state.status === 'ready' && !state.session.user.mustChangePassword && (here === '/login' || here === '/setup' || isInviteRoute)) {
      navigate(afterOnboarding(nextPath), { replace: true })
    }
  }, [state, location.pathname, location.search, navigate, nextPath, isInviteRoute])

  const blocksAppMount =
    state.status === 'error' ||
    state.status === 'setup' ||
    state.status === 'anonymous' ||
    (state.status === 'ready' && (state.session.user.mustChangePassword || location.pathname === '/change-password'))

  useEffect(() => {
    if (blocksAppMount) {
      themeRuntimeStore.markBootSettled()
    }
  }, [blocksAppMount])

  const signOut = useCallback(async () => {
    try { await logout(client) } catch { /* the session may already be gone */ }
    setSessionCsrf(undefined)
    // Before the login screen renders, so it never shows the theme of who left
    themeRuntimeStore.setAuthenticatedUser(null)
    setState({ status: 'anonymous' })
  }, [client])

  if (state.status === 'loading') return <main className="auth-page" aria-busy="true"><p className="auth-card__lede">{t('common.auth.loading')}</p></main>
  if (state.status === 'error') return <main className="auth-page"><p role="alert">{t('common.auth.serverUnreachable')}</p><button type="button" className="button button--quiet" onClick={() => void load()}>{t('common.auth.tryAgain')}</button></main>
  if (state.status === 'setup') return <SetupPage client={client} onReady={accept} />
  if (state.status === 'anonymous') {
    if (inviteToken) {
      return <AcceptInvitePage client={client} token={inviteToken} onAccepted={accept} />
    }
    return <LoginPage client={client} onSignedIn={accept} onSetupRequired={() => setState({ status: 'setup' })} />
  }

  const { session } = state
  if (session.user.mustChangePassword || location.pathname === '/change-password') {
    return <ChangePasswordPage
      client={client} user={session.user} required={session.user.mustChangePassword}
      onChanged={(updated) => { accept(updated); navigate('/', { replace: true }) }}
      onCancel={() => navigate(-1)} onSignOut={() => void signOut()}
    />
  }
  const value: SessionContextValue = {
    mode: 'session', user: session.user, capabilities: session.capabilities, isAdmin: session.user.role === 'admin',
    refresh: load, signOut,
  }
  return <SessionContext.Provider value={value}>{AUTH_PATHS.has(location.pathname) || isInviteRoute ? null : children}</SessionContext.Provider>
}
