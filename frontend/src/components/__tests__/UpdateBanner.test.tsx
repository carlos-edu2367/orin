import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../api/client'
import { LOCAL_CAPABILITIES } from '../../api/session'
import { SessionContext, type SessionContextValue } from '../../app/useSession'
import { I18nProvider } from '../../i18n'
import { UpdateBanner } from '../UpdateBanner'

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function renderBanner(fetchImpl: typeof fetch, overrides: Partial<SessionContextValue> = {}) {
  const client = new ApiClient({ fetchImpl, maxAttempts: 1 })
  const session: SessionContextValue = {
    mode: 'local',
    user: null,
    capabilities: LOCAL_CAPABILITIES,
    isAdmin: false,
    refresh: async () => undefined,
    signOut: async () => undefined,
    ...overrides,
  }
  return render(
    <I18nProvider initialLocale="pt-BR">
      <SessionContext.Provider value={session}>
        <UpdateBanner client={client} />
      </SessionContext.Provider>
    </I18nProvider>,
  )
}

describe('UpdateBanner (Web Local & Server Admin)', () => {
  afterEach(() => {
    window.localStorage.clear()
    vi.restoreAllMocks()
  })

  it('shows available update in local web app and triggers prepare + out-of-process apply', async () => {
    let jobState: Record<string, unknown> = { state: 'idle', current_version: '1.0.0' }
    let applied = false

    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url === '/v1/installation/status' && method === 'GET') {
        return json({
          installation_kind: 'installed',
          current_version: '1.0.0',
          installed_versions: [{ version: '1.0.0', is_current: true, removable: false }],
          latest_release: { version: '1.0.1', url: 'https://github.com/carlos-edu2367/orin/releases/tag/v1.0.1' },
          latest_release_error: null,
          update_available: true,
          checked_at: '2026-12-05T12:00:00Z',
        })
      }
      if (url === '/v1/installation/update/status' && method === 'GET') {
        return json(jobState)
      }
      if (url === '/v1/installation/update/prepare' && method === 'POST') {
        jobState = { state: 'ready', current_version: '1.0.0', version: '1.0.1', progress: 1 }
        return json(jobState, 202)
      }
      if (url === '/v1/installation/update/apply' && method === 'POST') {
        applied = true
        return json({ scheduled: true, target_version: '1.0.1' }, 202)
      }
      return json({})
    })

    const user = userEvent.setup()
    renderBanner(fetchImpl)

    expect(await screen.findByText('Orin 1.0.1 está disponível.')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Baixar atualização' }))

    expect(await screen.findByText('Orin 1.0.1 está pronto para instalar.')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Reiniciar e atualizar' }))

    await waitFor(() => {
      expect(applied).toBe(true)
    })
    expect(screen.getByText(/Aplicando atualização e reiniciando/i)).toBeInTheDocument()
  })

  it('shows server update notice for admins and allows dismissing it', async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : String(input)
      if (url === '/v1/installation/status') {
        return json({
          installation_kind: 'installed',
          current_version: '1.0.0',
          installed_versions: [],
          latest_release: { version: '1.1.0', url: 'https://github.com/carlos-edu2367/orin/releases/tag/v1.1.0' },
          latest_release_error: null,
          update_available: true,
          checked_at: '2026-12-05T12:00:00Z',
        })
      }
      return json({})
    })

    const user = userEvent.setup()
    renderBanner(fetchImpl, {
      mode: 'session',
      isAdmin: true,
      capabilities: { ...LOCAL_CAPABILITIES, ui_updater: false, user_admin: true },
    })

    expect(await screen.findByText('Orin 1.1.0 está disponível.')).toBeInTheDocument()
    const link = screen.getByRole('link', { name: 'Ver release' })
    expect(link).toHaveAttribute('href', 'https://github.com/carlos-edu2367/orin/releases/tag/v1.1.0')

    await user.click(screen.getByRole('button', { name: 'Dispensar aviso de atualização' }))
    expect(screen.queryByTestId('update-banner')).not.toBeInTheDocument()
  })
})
