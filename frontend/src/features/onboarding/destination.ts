/**
 * Safe destination sanitization for onboarding and auth redirects (Onda 2 / R-37).
 */

const BLOCKED_PREFIXES = ['/onboarding', '/login', '/setup', '/change-password'] as const

export function onboardingDestination(next?: string | null): string | undefined {
  if (typeof next !== 'string') return undefined
  const trimmed = next.trim()
  if (!trimmed) return undefined
  if (!trimmed.startsWith('/')) return undefined
  if (trimmed.startsWith('//') || trimmed.includes('\\')) return undefined
  // Reject protocol-like or control characters
  if (/^\/[a-zA-Z][a-zA-Z0-9+.-]*:/.test(trimmed) || /[\r\n]/.test(trimmed)) return undefined

  const pathOnly = trimmed.split(/[?#]/, 1)[0] ?? ''
  for (const blocked of BLOCKED_PREFIXES) {
    if (pathOnly === blocked || pathOnly.startsWith(`${blocked}/`)) {
      return undefined
    }
  }
  return trimmed
}

export function onboardingUrl(next?: string | null): string {
  const dest = onboardingDestination(next)
  if (!dest || dest === '/') return '/onboarding'
  return `/onboarding?next=${encodeURIComponent(dest)}`
}

export function afterOnboarding(next?: string | null): string {
  return onboardingDestination(next) ?? '/'
}
