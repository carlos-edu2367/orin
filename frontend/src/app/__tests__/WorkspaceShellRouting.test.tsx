import { describe, expect, it, vi } from 'vitest'
import { act, render, screen, waitFor } from '@testing-library/react'
import { createMemoryRouter, MemoryRouter, Navigate, Route, RouterProvider, Routes } from 'react-router-dom'
import { ThemeProvider } from '../ThemeContext'
import { appRoutes } from '../routes'
import { renderRouteTree } from '../App'

function makeOkJson(payload: unknown): Response {
  return new Response(JSON.stringify(payload), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })
}

function installDefaultFetchMock() {
  const original = globalThis.fetch
  globalThis.fetch = vi.fn(async (input: string | URL | Request) => {
    const url = typeof input === 'string' ? input : input instanceof Request ? input.url : String(input)
    if (url.includes('/v1/conversations')) return makeOkJson({ items: [] })
    if (url.includes('/v1/projects')) return makeOkJson({ items: [] })
    if (url.includes('/v1/models')) return makeOkJson({ items: [] })
    if (url.includes('/v1/schedules/health')) return makeOkJson({ healthy: true, workers: {} })
    if (url.includes('/v1/schedules')) return makeOkJson({ items: [] })
    if (url.includes('/v1/skills')) return makeOkJson({ items: [] })
    if (url.includes('/v1/mcp')) return makeOkJson({ items: [] })
    if (url.includes('/v1/plugins')) return makeOkJson({ items: [] })
    if (url.includes('/v1/memory')) return makeOkJson({ items: [] })
    if (url.includes('/v1/onboarding')) return makeOkJson({ needs_onboarding: false, completed: true })
    return makeOkJson({})
  }) as typeof fetch
  return () => {
    globalThis.fetch = original
  }
}

describe('WorkspaceShell persistent parent routing (Etapa 3.18 / R-45)', () => {
  it('keeps ONE mounted WorkspaceShell and ONE OrinActivityCenter across Home -> Projects -> Library -> Schedules without remounting', async () => {
    const restore = installDefaultFetchMock()
    try {
      const router = createMemoryRouter(appRoutes, { initialEntries: ['/'] })
      render(
        <ThemeProvider>
          <RouterProvider router={router} />
        </ThemeProvider>,
      )

      const initialShell = await screen.findByTestId('workspace-shell')
      expect(screen.getAllByTestId('workspace-shell')).toHaveLength(1)
      expect(screen.getAllByTestId('orin-activity-center-trigger')).toHaveLength(1)
      expect(screen.getByTestId('home-topbar-title')).toBeInTheDocument()

      await act(async () => {
        await router.navigate('/projects')
      })
      await waitFor(() => expect(screen.getByRole('heading', { name: 'Projetos' })).toBeInTheDocument())
      expect(screen.getByTestId('workspace-shell')).toBe(initialShell)
      expect(screen.getAllByTestId('orin-activity-center-trigger')).toHaveLength(1)

      await act(async () => {
        await router.navigate('/library/skills')
      })
      await waitFor(() => expect(screen.getByTestId('library-hub-page')).toBeInTheDocument())
      expect(screen.getByTestId('workspace-shell')).toBe(initialShell)
      expect(screen.getAllByTestId('orin-activity-center-trigger')).toHaveLength(1)

      await act(async () => {
        await router.navigate('/schedules')
      })
      await waitFor(() => expect(screen.getByTestId('workspace-shell')).toBe(initialShell))
      expect(screen.getAllByTestId('orin-activity-center-trigger')).toHaveLength(1)
    } finally {
      restore()
    }
  })

  it('redirects unknown paths to / via Navigate without rendering an empty shell, and keeps /onboarding outside WorkspaceShell', async () => {
    const restore = installDefaultFetchMock()
    try {
      render(
        <ThemeProvider>
          <MemoryRouter initialEntries={['/rota-inexistente-xyz']}>
            <Routes>
              {renderRouteTree(appRoutes)}
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </MemoryRouter>
        </ThemeProvider>,
      )
      expect(await screen.findByTestId('home-topbar-title')).toBeInTheDocument()
      expect(screen.getAllByTestId('workspace-shell')).toHaveLength(1)

      const onboardingRouter = createMemoryRouter(appRoutes, { initialEntries: ['/onboarding'] })
      const { container } = render(
        <ThemeProvider>
          <RouterProvider router={onboardingRouter} />
        </ThemeProvider>,
      )
      expect(container.querySelector('[data-testid="workspace-shell"]')).toBeNull()
    } finally {
      restore()
    }
  })
})
