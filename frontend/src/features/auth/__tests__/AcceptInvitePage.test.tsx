import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { setSessionCsrf } from '../../../api/session'
import { SessionGate } from '../../../app/SessionGate'
import { useSession } from '../../../app/useSession'
import { I18nProvider } from '../../../i18n'
import { AcceptInvitePage } from '../AcceptInvitePage'

const CAPS = {
  shell: false,
  mcp_stdio: false,
  plugin_hooks: false,
  omniroute: false,
  host_folders: false,
  profile_files: true,
  open_in_desktop_app: false,
  ui_updater: false,
  user_admin: true,
}

const INVITE_PREVIEW = {
  invite_id: 'inv_123',
  suggested_display_name: 'Maria Clara',
  role: 'member',
  default_ui_locale: 'pt-BR',
  default_preferred_language: 'pt-BR',
  use_shared_ai_pool: true,
  remaining_uses: 1,
  expires_at: '2027-01-01T00:00:00+00:00',
  server_url: 'https://orin.example.com',
}

const ACCEPTED_SESSION = {
  user: {
    user_id: 'usr_maria',
    username: 'maria.clara',
    display_name: 'Maria Clara',
    role: 'member',
    active: true,
    must_change_password: false,
    ui_locale: 'pt-BR',
    preferred_language: 'ja-JP',
    experience_mode: 'auto',
    created_at: '2026-12-03T12:00:00+00:00',
    updated_at: '2026-12-03T12:00:00+00:00',
    password_changed_at: '2026-12-03T12:00:00+00:00',
  },
  csrf_token: 'csrf_maria',
  capabilities: CAPS,
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function apiError(code: string, status: number): Response {
  return json(
    {
      error: {
        code,
        category: 'CONFLICT',
        message_key: code,
        correlation_id: 'corr-1',
        retryable: false,
        retry_after: null,
      },
    },
    status,
  )
}

describe('AcceptInvitePage', () => {
  beforeEach(() => {
    window.localStorage.clear()
    document.head.innerHTML = '<meta name="agentos-auth-mode" content="session">'
  })

  afterEach(() => {
    document.head.innerHTML = ''
    setSessionCsrf(undefined)
  })

  it('loads invite preview, validates password, accepts freeform language, and authenticates the user', async () => {
    const onAccepted = vi.fn()
    const fetchImpl = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(json(INVITE_PREVIEW))
      .mockResolvedValueOnce(json(ACCEPTED_SESSION, 201))
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })
    const user = userEvent.setup()

    render(
      <I18nProvider initialLocale="en">
        <MemoryRouter initialEntries={['/invite/orin_inv_abc']}>
          <AcceptInvitePage client={client} token="orin_inv_abc" onAccepted={onAccepted} />
        </MemoryRouter>
      </I18nProvider>,
    )

    const displayNameInput = await screen.findByLabelText('Display name')
    expect(displayNameInput).toHaveValue('Maria Clara')
    const usernameInput = screen.getByLabelText('Username')
    expect(usernameInput).toHaveValue('maria.clara')

    // Choose a custom freeform preferred language (BCP-47 or any human language)
    const langInput = screen.getByLabelText(/Supports any human language/i)
    await user.clear(langInput)
    await user.type(langInput, 'ja-JP')

    // Password mismatch validation prevents network submission
    await user.type(screen.getByLabelText('Password'), 'senha-muito-segura')
    await user.type(screen.getByLabelText('Confirm new password'), 'outra-senha-segura')
    await user.click(screen.getByRole('button', { name: 'Create account' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('The new passwords do not match.')
    expect(fetchImpl).toHaveBeenCalledTimes(1)

    // Fix confirmation and submit
    const confirmInput = screen.getByLabelText('Confirm new password')
    await user.clear(confirmInput)
    await user.type(confirmInput, 'senha-muito-segura')
    await user.click(screen.getByRole('button', { name: 'Create account' }))

    expect(fetchImpl).toHaveBeenCalledTimes(2)
    expect(fetchImpl.mock.calls[1][0]).toBe('/v1/auth/invites/orin_inv_abc/accept')
    expect(JSON.parse(String(fetchImpl.mock.calls[1][1]?.body))).toEqual({
      username: 'maria.clara',
      password: 'senha-muito-segura',
      display_name: 'Maria Clara',
      ui_locale: 'pt-BR',
      preferred_language: 'ja-JP',
      experience_mode: 'auto',
    })
    expect(onAccepted).toHaveBeenCalledTimes(1)
    expect(onAccepted.mock.calls[0][0].user.preferredLanguage).toBe('ja-JP')
    expect(window.localStorage.getItem('agentos.provider')).toBe('auto')
    expect(window.localStorage.getItem('agentos.model')).toBe('auto')
  })

  it('shows a clear error when the invite is expired or invalid', async () => {
    const fetchImpl = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(apiError('invite_unavailable', 410))
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    render(
      <I18nProvider initialLocale="en">
        <MemoryRouter initialEntries={['/invite/orin_inv_expired']}>
          <AcceptInvitePage client={client} token="orin_inv_expired" onAccepted={vi.fn()} />
        </MemoryRouter>
      </I18nProvider>,
    )

    expect(await screen.findByRole('alert')).toHaveTextContent('This invite link is invalid or has expired.')
    expect(screen.getByRole('link', { name: 'Sign in' })).toHaveAttribute('href', '/login')
  })

  it('allows anonymous visitors to open /invite/:token inside SessionGate without redirecting to /login', async () => {
    const fetchImpl = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(apiError('authentication_required', 401))
      .mockResolvedValueOnce(json(INVITE_PREVIEW))
      .mockResolvedValueOnce(json(ACCEPTED_SESSION, 201))
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })
    const user = userEvent.setup()

    function AppHome() {
      const session = useSession()
      return <p>Sessão pronta para {session.user?.displayName}</p>
    }

    render(
      <I18nProvider initialLocale="en">
        <MemoryRouter initialEntries={['/invite/orin_inv_gate']}>
          <SessionGate client={client}>
            <Routes>
              <Route path="*" element={<AppHome />} />
            </Routes>
          </SessionGate>
        </MemoryRouter>
      </I18nProvider>,
    )

    expect(await screen.findByRole('heading', { name: 'Accept your invitation' })).toBeInTheDocument()
    const passwordInput = await screen.findByLabelText('Password')
    await user.type(passwordInput, 'minha-senha-segura')
    await user.type(screen.getByLabelText('Confirm new password'), 'minha-senha-segura')
    await user.click(screen.getByRole('button', { name: 'Create account' }))

    expect(await screen.findByText('Sessão pronta para Maria Clara')).toBeInTheDocument()
  })

  it('defaults ui_locale to en when invite suggests en or omits it, while keeping pt-BR selectable', async () => {
    const fetchImpl = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(json({
        ...INVITE_PREVIEW,
        default_ui_locale: 'en',
        default_preferred_language: 'auto',
      }))
      .mockResolvedValueOnce(json({
        ...ACCEPTED_SESSION,
        user: { ...ACCEPTED_SESSION.user, ui_locale: 'en', preferred_language: 'auto' },
      }, 201))
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })
    const user = userEvent.setup()

    render(
      <I18nProvider initialLocale="en">
        <MemoryRouter initialEntries={['/invite/orin_inv_en']}>
          <AcceptInvitePage client={client} token="orin_inv_en" onAccepted={vi.fn()} />
        </MemoryRouter>
      </I18nProvider>,
    )

    const localeSelect = await screen.findByLabelText('Interface language')
    expect(localeSelect).toHaveValue('en')
    expect(within(localeSelect).getByRole('option', { name: 'Português (Brasil)' })).toHaveValue('pt-BR')

    await user.type(screen.getByLabelText('Password'), 'senha-muito-segura')
    await user.type(screen.getByLabelText('Confirm new password'), 'senha-muito-segura')
    await user.click(screen.getByRole('button', { name: 'Create account' }))

    expect(JSON.parse(String(fetchImpl.mock.calls[1][1]?.body))).toMatchObject({
      ui_locale: 'en',
    })
  })

  it('renders localized Portuguese copy when I18nProvider is set to pt-BR', async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValueOnce(json(INVITE_PREVIEW))
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    render(
      <I18nProvider initialLocale="pt-BR">
        <MemoryRouter initialEntries={['/invite/orin_inv_pt']}>
          <AcceptInvitePage client={client} token="orin_inv_pt" onAccepted={vi.fn()} />
        </MemoryRouter>
      </I18nProvider>,
    )

    expect(await screen.findByRole('heading', { name: 'Aceitar seu convite' })).toBeInTheDocument()
    expect(screen.getByLabelText('Nome de exibição')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Criar conta' })).toBeInTheDocument()
  })
})
