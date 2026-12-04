import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import { getSessionCsrf, notifyUnauthenticated, setSessionCsrf } from '../../src/api/session'
import { SessionGate } from '../../src/app/SessionGate'
import { useSession } from '../../src/app/useSession'
import { I18nProvider, type UiLocale } from '../../src/i18n'

const USER = { user_id: 'local-user', username: 'carla', display_name: 'Carla', role: 'admin', active: true, must_change_password: false, created_at: 'x', updated_at: 'x', password_changed_at: 'x' }
const CAPS = { shell: false, mcp_stdio: false, plugin_hooks: false, omniroute: false, host_folders: false, profile_files: true, open_in_desktop_app: false, ui_updater: false, user_admin: true }

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}
function apiError(code: string, status: number, retryAfter: number | null = null): Response {
  return json({ error: { code, category: 'X', message_key: code, correlation_id: 'c', retryable: false, retry_after: retryAfter } }, status)
}

function Home() {
  const session = useSession()
  return <p>app de {session.user?.displayName}</p>
}

function renderGate(fetchImpl: typeof fetch, path = '/', initialLocale: UiLocale = 'en') {
  const client = new ApiClient({ fetchImpl, maxAttempts: 1, csrfToken: getSessionCsrf })
  return render(
    <I18nProvider initialLocale={initialLocale}>
      <MemoryRouter initialEntries={[path]}>
        <SessionGate client={client}>
          <Routes><Route path="*" element={<Home />} /></Routes>
        </SessionGate>
      </MemoryRouter>
    </I18nProvider>,
  )
}

beforeEach(() => {
  window.localStorage.clear()
  document.documentElement.lang = ''
  document.head.innerHTML = '<meta name="agentos-auth-mode" content="session">'
})
afterEach(() => {
  document.head.innerHTML = ''
  document.documentElement.lang = ''
  window.localStorage.clear()
  setSessionCsrf(undefined)
})

describe('SessionGate', () => {
  it('renders the app directly in local mode', async () => {
    document.head.innerHTML = '<meta name="agentos-auth-mode" content="loopback">'
    const fetchImpl = vi.fn<typeof fetch>()
    renderGate(fetchImpl)
    expect(await screen.findByText(/app de/)).toBeInTheDocument()
    expect(fetchImpl).not.toHaveBeenCalled()
  })

  it('enters the app with a valid session and keeps the csrf token', async () => {
    renderGate(vi.fn<typeof fetch>(() => Promise.resolve(json({ user: USER, csrf_token: 'tok', capabilities: CAPS }))))
    expect(await screen.findByText('app de Carla')).toBeInTheDocument()
    expect(getSessionCsrf()).toBe('tok')
  })

  it('signs in from the login screen', async () => {
    const fetchImpl = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(apiError('authentication_required', 401))
      .mockResolvedValueOnce(json({ user: USER, csrf_token: 'tok', capabilities: CAPS }))
    renderGate(fetchImpl)
    await userEvent.type(await screen.findByLabelText('Username'), 'carla')
    await userEvent.type(screen.getByLabelText('Password'), 'a long password')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByText('app de Carla')).toBeInTheDocument()
  })

  it('shows a generic error and the lock time', async () => {
    const fetchImpl = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(apiError('authentication_required', 401))
      .mockResolvedValueOnce(apiError('invalid_credentials', 401))
      .mockResolvedValueOnce(apiError('login_locked', 429, 600))
    renderGate(fetchImpl)
    await userEvent.type(await screen.findByLabelText('Username'), 'carla')
    await userEvent.type(screen.getByLabelText('Password'), 'wrong password')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid username or password. Please try again.')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Too many attempts. Try again in 10 min.')
  })

  it('asks for the setup token on a fresh instance', async () => {
    const fetchImpl = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(apiError('setup_required', 409))
      .mockResolvedValueOnce(json({ user: USER, csrf_token: 'tok', capabilities: CAPS }, 201))
    renderGate(fetchImpl)
    await userEvent.type(await screen.findByLabelText('Setup token'), 'the-token')
    await userEvent.type(screen.getByLabelText('Username'), 'carla')
    await userEvent.type(screen.getByLabelText('Password'), 'a long password')
    await userEvent.type(screen.getByLabelText('Confirm new password'), 'a long password')
    await userEvent.click(screen.getByRole('button', { name: 'Create administrator' }))
    expect(await screen.findByText('app de Carla')).toBeInTheDocument()
    expect(JSON.parse(String(fetchImpl.mock.calls[1][1]?.body))).toEqual({ token: 'the-token', username: 'carla', password: 'a long password' })
  })

  it('refuses mismatched setup passwords without calling the api', async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValueOnce(apiError('setup_required', 409))
    renderGate(fetchImpl)
    await userEvent.type(await screen.findByLabelText('Setup token'), 't')
    await userEvent.type(screen.getByLabelText('Username'), 'carla')
    await userEvent.type(screen.getByLabelText('Password'), 'a long password')
    await userEvent.type(screen.getByLabelText('Confirm new password'), 'another password')
    await userEvent.click(screen.getByRole('button', { name: 'Create administrator' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('The new passwords do not match.')
    expect(fetchImpl).toHaveBeenCalledTimes(1)
  })

  it('forces a temporary password to be changed first', async () => {
    const pending = { ...USER, must_change_password: true }
    const fetchImpl = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(json({ user: pending, csrf_token: 'tok', capabilities: CAPS }))
      .mockResolvedValueOnce(json({ user: USER, csrf_token: 'tok', capabilities: CAPS }))
    renderGate(fetchImpl)
    await userEvent.type(await screen.findByLabelText('Current password'), 'Tmp-123456789012')
    await userEvent.type(screen.getByLabelText('New password'), 'my own password')
    await userEvent.type(screen.getByLabelText('Confirm new password'), 'my own password')
    await userEvent.click(screen.getByRole('button', { name: 'Update password' }))
    expect(await screen.findByText('app de Carla')).toBeInTheDocument()
  })

  it('goes back to the login screen when a request reports 401', async () => {
    renderGate(vi.fn<typeof fetch>(() => Promise.resolve(json({ user: USER, csrf_token: 'tok', capabilities: CAPS }))))
    await screen.findByText('app de Carla')
    notifyUnauthenticated()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Sign in' })).toBeInTheDocument())
    expect(getSessionCsrf()).toBeUndefined()
  })

  it('renders localized Portuguese labels and auth lock errors when locale is pt-BR', async () => {
    const fetchImpl = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(apiError('authentication_required', 401))
      .mockResolvedValueOnce(apiError('login_locked', 429, 600))
    renderGate(fetchImpl, '/', 'pt-BR')
    expect(await screen.findByRole('heading', { name: 'Entrar no Orin' })).toBeInTheDocument()
    expect(screen.getByLabelText('Usuário')).toBeInTheDocument()
    expect(screen.getByLabelText('Senha')).toBeInTheDocument()
    await userEvent.type(screen.getByLabelText('Usuário'), 'carla')
    await userEvent.type(screen.getByLabelText('Senha'), 'senha incorreta')
    await userEvent.click(screen.getByRole('button', { name: 'Entrar' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Muitas tentativas. Tente de novo em 10 min.')
  })
})
