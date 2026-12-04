import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import { getOnboardingStatus } from '../../api/providers'
import { onboardingUrl } from './destination'

export const ONBOARDING_COMPLETED_STORAGE_KEY = 'orin.onboarding.completed'

const EXEMPT_PREFIXES = ['/onboarding', '/login', '/setup', '/change-password', '/invite'] as const

function isExemptPath(pathname: string): boolean {
  return EXEMPT_PREFIXES.some((prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`))
}

function isCompletedLocally(): boolean {
  try {
    return typeof window !== 'undefined' && Boolean(window.localStorage?.getItem(ONBOARDING_COMPLETED_STORAGE_KEY))
  } catch {
    return false
  }
}

export interface OnboardingGateProps {
  children: ReactNode
  client?: ApiClient
}

/**
 * First-use onboarding gate (Onda 2 / R-37).
 * Runs in both local desktop mode and server mode. Fails open on HTTP/network
 * errors or unexpected payloads so existing app tests and offline usage never block.
 */
export function OnboardingGate({ children, client: providedClient }: OnboardingGateProps) {
  const client = useMemo(() => providedClient ?? createBrowserApiClient(), [providedClient])
  const location = useLocation()
  const navigate = useNavigate()
  const checkedRef = useRef(false)
  const [redirecting, setRedirecting] = useState(false)

  useEffect(() => {
    if (checkedRef.current) return
    if (isExemptPath(location.pathname) || isCompletedLocally()) {
      checkedRef.current = true
      return
    }
    let active = true
    const controller = new AbortController()
    checkedRef.current = true

    getOnboardingStatus(client, controller.signal)
      .then((status) => {
        if (!active) return
        if (typeof status?.has_configured_provider !== 'boolean') return
        const hasReadyAi = status.has_configured_provider || status.shared_pool_available === true
        if (!hasReadyAi && !isCompletedLocally()) {
          setRedirecting(true)
          const target = onboardingUrl(`${location.pathname}${location.search}`)
          navigate(target, { replace: true })
        }
      })
      .catch(() => {
        // Fail-open: never block rendering when the status endpoint is unavailable.
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [client, location.pathname, location.search, navigate])

  if (redirecting && !isExemptPath(location.pathname)) {
    return null
  }
  return <>{children}</>
}
