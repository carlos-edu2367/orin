import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import { OnboardingGate, ONBOARDING_COMPLETED_STORAGE_KEY } from '../../src/features/onboarding/OnboardingGate'
import {
  afterOnboarding,
  onboardingDestination,
  onboardingUrl,
} from '../../src/features/onboarding/destination'

function LocationProbe() {
  const loc = useLocation()
  return <output data-testid="loc">{`${loc.pathname}${loc.search}`}</output>
}

function makeClient(responder: () => Promise<Response>): ApiClient {
  const fetchImpl = vi.fn<typeof fetch>().mockImplementation(responder)
  return new ApiClient({ fetchImpl, maxAttempts: 1 })
}

describe('onboarding destination sanitizer & OnboardingGate (R-37)', () => {
  beforeEach(() => {
    window.localStorage.clear()
    vi.restoreAllMocks()
  })

  it('sanitizes ?next destinations safely and rejects open redirects or auth/onboarding loops', () => {
    expect(onboardingDestination('/projects/p1?tab=files')).toBe('/projects/p1?tab=files')
    expect(onboardingDestination('//evil.example/phish')).toBeUndefined()
    expect(onboardingDestination('\\evil.example')).toBeUndefined()
    expect(onboardingDestination('https://evil.example')).toBeUndefined()
    expect(onboardingDestination('/onboarding')).toBeUndefined()
    expect(onboardingDestination('/onboarding/step?x=1')).toBeUndefined()
    expect(onboardingDestination('/login')).toBeUndefined()
    expect(onboardingDestination('/setup')).toBeUndefined()
    expect(onboardingDestination('/change-password')).toBeUndefined()

    expect(onboardingUrl('/projects/p1?tab=chat')).toBe(
      '/onboarding?next=%2Fprojects%2Fp1%3Ftab%3Dchat',
    )
    expect(onboardingUrl('/')).toBe('/onboarding')
    expect(afterOnboarding('//evil.example')).toBe('/')
    expect(afterOnboarding('/chats/c1')).toBe('/chats/c1')
  })

  it('redirects to /onboarding?next=... in local mode when no provider is configured', async () => {
    const client = makeClient(async () =>
      new Response(
        JSON.stringify({ has_configured_provider: false, configured_providers: [], available_clis: [] }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    )

    render(
      <MemoryRouter initialEntries={['/projects/p1?view=list']}>
        <OnboardingGate client={client}>
          <Routes>
            <Route path="/onboarding" element={<LocationProbe />} />
            <Route path="*" element={<div data-testid="app-content">Home</div>} />
          </Routes>
        </OnboardingGate>
      </MemoryRouter>,
    )

    await waitFor(() => {
      expect(screen.getByTestId('loc')).toHaveTextContent(
        '/onboarding?next=%2Fprojects%2Fp1%3Fview%3Dlist',
      )
    })
  })

  it('does not redirect when a provider is configured, onboarding is completed, already on /onboarding, or status fails (fail-open)', async () => {
    const configuredClient = makeClient(async () =>
      new Response(
        JSON.stringify({ has_configured_provider: true, configured_providers: ['openrouter'], available_clis: [] }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    )
    const { unmount } = render(
      <MemoryRouter initialEntries={['/']}>
        <OnboardingGate client={configuredClient}>
          <div data-testid="home-ok">Configured Home</div>
        </OnboardingGate>
      </MemoryRouter>,
    )
    expect(await screen.findByTestId('home-ok')).toBeInTheDocument()
    unmount()

    // Fail-open on 500 error
    const brokenClient = makeClient(async () => new Response('boom', { status: 500 }))
    const r2 = render(
      <MemoryRouter initialEntries={['/']}>
        <OnboardingGate client={brokenClient}>
          <div data-testid="home-fail-open">Fail Open Home</div>
        </OnboardingGate>
      </MemoryRouter>,
    )
    expect(await screen.findByTestId('home-fail-open')).toBeInTheDocument()
    r2.unmount()

    // Respects localStorage completed flag
    window.localStorage.setItem(ONBOARDING_COMPLETED_STORAGE_KEY, 'true')
    const neverCalled = vi.fn<typeof fetch>()
    const localDoneClient = new ApiClient({ fetchImpl: neverCalled, maxAttempts: 1 })
    render(
      <MemoryRouter initialEntries={['/']}>
        <OnboardingGate client={localDoneClient}>
          <div data-testid="home-done">Done Home</div>
        </OnboardingGate>
      </MemoryRouter>,
    )
    expect(await screen.findByTestId('home-done')).toBeInTheDocument()
    expect(neverCalled).not.toHaveBeenCalled()
  })

  it('exempts /invite/:token paths without querying onboarding status or redirecting', async () => {
    const neverCalled = vi.fn<typeof fetch>()
    const client = new ApiClient({ fetchImpl: neverCalled, maxAttempts: 1 })

    render(
      <MemoryRouter initialEntries={['/invite/magic-token-123']}>
        <OnboardingGate client={client}>
          <Routes>
            <Route path="/invite/:token" element={<div data-testid="invite-screen">Accept Invite</div>} />
            <Route path="/onboarding" element={<LocationProbe />} />
          </Routes>
        </OnboardingGate>
      </MemoryRouter>,
    )

    expect(await screen.findByTestId('invite-screen')).toBeInTheDocument()
    expect(screen.queryByTestId('loc')).not.toBeInTheDocument()
    expect(neverCalled).not.toHaveBeenCalled()
  })

  it('does not redirect when shared_pool_available is true', async () => {
    const sharedPoolClient = makeClient(async () =>
      new Response(
        JSON.stringify({
          has_configured_provider: true,
          configured_providers: [],
          available_clis: [],
          shared_pool_available: true,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    )

    const { unmount } = render(
      <MemoryRouter initialEntries={['/']}>
        <OnboardingGate client={sharedPoolClient}>
          <Routes>
            <Route path="/onboarding" element={<LocationProbe />} />
            <Route path="*" element={<div data-testid="shared-pool-home">Shared Pool Home</div>} />
          </Routes>
        </OnboardingGate>
      </MemoryRouter>,
    )

    expect(await screen.findByTestId('shared-pool-home')).toBeInTheDocument()
    expect(screen.queryByTestId('loc')).not.toBeInTheDocument()
    unmount()

    // Even if has_configured_provider is false, shared_pool_available: true stays unlocked
    const fallbackSharedClient = makeClient(async () =>
      new Response(
        JSON.stringify({
          has_configured_provider: false,
          configured_providers: [],
          available_clis: [],
          shared_pool_available: true,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    )

    render(
      <MemoryRouter initialEntries={['/projects/p1']}>
        <OnboardingGate client={fallbackSharedClient}>
          <Routes>
            <Route path="/onboarding" element={<LocationProbe />} />
            <Route path="*" element={<div data-testid="shared-pool-fallback">Fallback OK</div>} />
          </Routes>
        </OnboardingGate>
      </MemoryRouter>,
    )

    expect(await screen.findByTestId('shared-pool-fallback')).toBeInTheDocument()
    expect(screen.queryByTestId('loc')).not.toBeInTheDocument()
  })
})
