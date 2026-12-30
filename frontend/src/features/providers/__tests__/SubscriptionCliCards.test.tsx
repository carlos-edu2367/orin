import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import type { CliSetupProviderId, CliSetupStatus } from '../../../api/providers'
import { I18nProvider } from '../../../i18n'
import { SubscriptionCliCards } from '../SubscriptionCliCards'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function makeCliStatus(
  provider: CliSetupProviderId,
  overrides: Partial<CliSetupStatus> = {},
): CliSetupStatus {
  const isAgy = provider === 'google-antigravity'
  return {
    provider,
    orin_provider: provider === 'claude-cli' ? 'anthropic' : provider,
    installed: false,
    version: null,
    supported: false,
    authenticated: false,
    email: null,
    can_auto_install: !isAgy,
    install_method: isAgy ? 'manual_download' : 'npm',
    requires_code_paste: isAgy,
    requires_risk_ack: isAgy,
    login_command:
      provider === 'claude-cli'
        ? 'claude auth login'
        : provider === 'openai-codex'
          ? 'codex login'
          : 'agy auth login --no-browser',
    manual_install_command:
      provider === 'claude-cli'
        ? 'npm install -g @anthropic-ai/claude-code'
        : provider === 'openai-codex'
          ? 'npm install -g @openai/codex'
          : 'https://antigravity.google',
    download_url:
      provider === 'claude-cli'
        ? 'https://docs.anthropic.com/en/docs/claude-code'
        : provider === 'openai-codex'
          ? 'https://github.com/openai/codex'
          : 'https://antigravity.google',
    npm_available: true,
    ...overrides,
  }
}

describe('SubscriptionCliCards', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('detects all 3 providers passively on mount without starting login automatically', async () => {
    const fetchImpl = vi.fn<typeof fetch>(async (input) => {
      const url = String(input)
      if (url.includes('/v1/cli-setup/status')) {
        return jsonResponse({
          items: [
            makeCliStatus('claude-cli', {
              installed: true,
              version: '1.2.3',
              supported: true,
              authenticated: true,
              email: 'alice@example.com',
            }),
            makeCliStatus('openai-codex', {
              installed: true,
              version: '0.170.0',
              supported: true,
              authenticated: false,
            }),
            makeCliStatus('google-antigravity', {
              installed: false,
            }),
          ],
        })
      }
      return jsonResponse({})
    })
    const client = new ApiClient({ fetchImpl, csrfToken: 'csrf', maxAttempts: 1 })
    const onSelectDefault = vi.fn()

    render(
      <I18nProvider initialLocale="pt-BR">
        <SubscriptionCliCards client={client} onSelectDefault={onSelectDefault} />
      </I18nProvider>,
    )

    const claudeCard = await screen.findByTestId('onboarding-cli-claude-cli')
    expect(within(claudeCard).getByText('Pronto para usar')).toBeInTheDocument()
    expect(within(claudeCard).getByText(/alice@example\.com/)).toBeInTheDocument()

    const codexCard = screen.getByTestId('onboarding-cli-openai-codex')
    expect(within(codexCard).getByText('Falta entrar na conta')).toBeInTheDocument()
    expect(within(codexCard).getByTestId('cli-setup-action-openai-codex')).toHaveTextContent(
      'Entrar na minha conta',
    )

    const agyCard = screen.getByTestId('onboarding-cli-google-antigravity')
    expect(within(agyCard).getByText('Não instalado')).toBeInTheDocument()
    expect(within(agyCard).getByTestId('cli-setup-action-google-antigravity')).toHaveTextContent(
      'Baixar e conectar',
    )

    // Never auto-starts login on mount
    expect(fetchImpl.mock.calls.some(([u]) => String(u).includes('/login/start'))).toBe(false)

    // Clicking "Usar como padrão" invokes callback with orin_provider and recommended model
    const user = userEvent.setup()
    await user.click(screen.getByTestId('cli-setup-default-claude-cli'))
    expect(onSelectDefault).toHaveBeenCalledWith('anthropic', 'claude-sonnet-4-5')
  })

  it('runs 1-button install -> login start -> poll -> connected flow for Codex', async () => {
    const openSpy = vi.spyOn(window, 'open').mockImplementation(() => null)
    let pollCount = 0

    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()

      if (url.includes('/v1/cli-setup/status')) {
        return jsonResponse({
          items: [
            makeCliStatus('claude-cli'),
            makeCliStatus('openai-codex', { installed: false }),
            makeCliStatus('google-antigravity'),
          ],
        })
      }
      if (url.endsWith('/v1/cli-setup/openai-codex/install') && method === 'POST') {
        return jsonResponse({
          ok: true,
          provider: 'openai-codex',
          already_installed: false,
          detected_after: true,
          requires_manual_download: false,
          error_code: null,
          message: 'Installed',
          detail: null,
          fallback_url: null,
          manual_command: null,
          status: makeCliStatus('openai-codex', {
            installed: true,
            version: '0.171.0',
            supported: true,
            authenticated: false,
          }),
        })
      }
      if (url.endsWith('/v1/cli-setup/openai-codex/login/start') && method === 'POST') {
        return jsonResponse({
          session_id: 'sess-codex-1',
          provider: 'openai-codex',
          state: 'waiting_browser',
          auth_url: 'https://auth.openai.com/authorize?state=123',
          requires_code: false,
          expires_at: null,
          message: null,
          status: makeCliStatus('openai-codex', {
            installed: true,
            version: '0.171.0',
            supported: true,
            authenticated: false,
          }),
        })
      }
      if (url.endsWith('/v1/cli-setup/openai-codex/login/sess-codex-1') && method === 'GET') {
        pollCount += 1
        const done = pollCount >= 1
        return jsonResponse({
          session_id: 'sess-codex-1',
          provider: 'openai-codex',
          state: done ? 'completed' : 'waiting_browser',
          auth_url: 'https://auth.openai.com/authorize?state=123',
          requires_code: false,
          authenticated: done,
          error: null,
          status: makeCliStatus('openai-codex', {
            installed: true,
            version: '0.171.0',
            supported: true,
            authenticated: done,
            email: done ? 'codex-user@example.com' : null,
          }),
        })
      }
      if (url.endsWith('/v1/providers/openai-codex') && method === 'PUT') {
        return jsonResponse({ provider: 'openai-codex', enabled: true })
      }
      return jsonResponse({})
    })

    const client = new ApiClient({ fetchImpl, csrfToken: 'csrf', maxAttempts: 1 })
    const onConnected = vi.fn()
    const user = userEvent.setup()

    render(
      <I18nProvider initialLocale="pt-BR">
        <SubscriptionCliCards client={client} onConnected={onConnected} />
      </I18nProvider>,
    )

    const actionBtn = await screen.findByTestId('cli-setup-action-openai-codex')
    await user.click(actionBtn)

    // Opens auth URL and shows waiting-browser state
    expect(await screen.findByTestId('cli-setup-waiting-browser-openai-codex')).toBeInTheDocument()
    expect(openSpy).toHaveBeenCalledWith(
      'https://auth.openai.com/authorize?state=123',
      '_blank',
      'noopener,noreferrer',
    )

    // Polling completes and transitions card to ready
    await waitFor(
      () => {
        expect(onConnected).toHaveBeenCalledWith(
          'openai-codex',
          expect.objectContaining({ authenticated: true, email: 'codex-user@example.com' }),
        )
      },
      { timeout: 5000 },
    )
    const codexCard = screen.getByTestId('onboarding-cli-openai-codex')
    expect(within(codexCard).getByText('Pronto para usar')).toBeInTheDocument()
  })

  it('shows friendly Node.js guidance and manual command disclosure when npm_not_found occurs', async () => {
    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      if (url.includes('/v1/cli-setup/status')) {
        return jsonResponse({ items: [makeCliStatus('claude-cli', { installed: false })] })
      }
      if (url.endsWith('/v1/cli-setup/claude-cli/install') && init?.method === 'POST') {
        return jsonResponse({
          ok: false,
          provider: 'claude-cli',
          already_installed: false,
          detected_after: false,
          requires_manual_download: false,
          error_code: 'npm_not_found',
          message: 'npm missing',
          detail: null,
          fallback_url: 'https://nodejs.org/',
          manual_command: 'npm install -g @anthropic-ai/claude-code',
          status: makeCliStatus('claude-cli', { installed: false, npm_available: false }),
        })
      }
      return jsonResponse({})
    })

    const client = new ApiClient({ fetchImpl, csrfToken: 'csrf', maxAttempts: 1 })
    const user = userEvent.setup()

    render(
      <I18nProvider initialLocale="pt-BR">
        <SubscriptionCliCards client={client} singleProvider="claude-cli" />
      </I18nProvider>,
    )

    await user.click(await screen.findByTestId('cli-setup-action-claude-cli'))

    const alert = await screen.findByTestId('cli-setup-error-claude-cli')
    expect(alert).toHaveTextContent(/Node\.js/i)
    expect(within(alert).getByRole('link', { name: 'Baixar Node.js' })).toHaveAttribute(
      'href',
      'https://nodejs.org/',
    )
    expect(screen.getByText('npm install -g @anthropic-ai/claude-code')).toBeInTheDocument()
  })

  it('handles Antigravity manual download guide, code-paste login, terms activation, and test diagnosis', async () => {
    const openSpy = vi.spyOn(window, 'open').mockImplementation(() => null)
    const completeBodies: Array<Record<string, unknown>> = []
    const putBodies: Array<Record<string, unknown>> = []
    let installed = false

    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()

      if (url.includes('/v1/cli-setup/google-antigravity/status')) {
        return jsonResponse(
          makeCliStatus('google-antigravity', {
            installed,
            version: installed ? '1.5.0' : null,
            supported: installed,
            authenticated: false,
          }),
        )
      }
      if (url.endsWith('/v1/cli-setup/google-antigravity/login/start') && method === 'POST') {
        return jsonResponse({
          session_id: 'sess-agy-1',
          provider: 'google-antigravity',
          state: 'waiting_code',
          auth_url: 'https://accounts.google.com/o/oauth2/auth?client=agy',
          requires_code: true,
          expires_at: null,
          message: null,
          status: makeCliStatus('google-antigravity', {
            installed: true,
            version: '1.5.0',
            supported: true,
            authenticated: false,
          }),
        })
      }
      if (
        url.endsWith('/v1/cli-setup/google-antigravity/login/sess-agy-1/complete') &&
        method === 'POST'
      ) {
        completeBodies.push(JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>)
        return jsonResponse({
          session_id: 'sess-agy-1',
          provider: 'google-antigravity',
          state: 'completed',
          auth_url: null,
          requires_code: true,
          authenticated: true,
          error: null,
          status: makeCliStatus('google-antigravity', {
            installed: true,
            version: '1.5.0',
            supported: true,
            authenticated: true,
            email: 'agy@example.com',
          }),
        })
      }
      if (url.endsWith('/v1/cli-setup/google-antigravity/test') && method === 'POST') {
        return jsonResponse({
          ok: true,
          connected: true,
          provider: 'google-antigravity',
          diagnosis_code: 'ready',
          message: 'OK',
          detail: null,
          status: makeCliStatus('google-antigravity', {
            installed: true,
            version: '1.5.0',
            supported: true,
            authenticated: true,
            email: 'agy@example.com',
          }),
        })
      }
      if (url.endsWith('/v1/providers/google-antigravity') && method === 'PUT') {
        putBodies.push(JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>)
        return jsonResponse({ provider: 'google-antigravity', enabled: true })
      }
      return jsonResponse({})
    })

    const client = new ApiClient({ fetchImpl, csrfToken: 'csrf', maxAttempts: 1 })
    const user = userEvent.setup()

    render(
      <I18nProvider initialLocale="pt-BR">
        <SubscriptionCliCards client={client} singleProvider="google-antigravity" />
      </I18nProvider>,
    )

    // Step 1: Not installed -> opens antigravity.google and shows 2-step guide
    await user.click(await screen.findByTestId('cli-setup-action-google-antigravity'))
    expect(openSpy).toHaveBeenCalledWith(
      'https://antigravity.google',
      '_blank',
      'noopener,noreferrer',
    )
    expect(screen.getByTestId('cli-setup-manual-download-google-antigravity')).toBeInTheDocument()

    // User installs it and clicks "Já instalei, verificar agora"
    installed = true
    await user.click(screen.getByTestId('cli-setup-recheck-google-antigravity'))

    // Step 2: Now shows "Entrar na minha conta" -> starts code-paste OAuth
    const signInBtn = await screen.findByTestId('cli-setup-action-google-antigravity')
    expect(signInBtn).toHaveTextContent('Entrar na minha conta')
    await user.click(signInBtn)

    const codeInput = await screen.findByTestId('cli-login-code-input-google-antigravity')
    await user.type(codeInput, '4/0CODE_FROM_BROWSER')
    await user.click(screen.getByTestId('cli-login-complete-google-antigravity'))

    expect(completeBodies).toEqual([{ code_or_url: '4/0CODE_FROM_BROWSER' }])

    // Step 3: Connected -> shows terms checkbox gating "Ativar e usar"
    const activateBtn = await screen.findByTestId('cli-setup-activate-google-antigravity')
    expect(activateBtn).toBeDisabled()
    await user.click(screen.getByTestId('cli-setup-agy-terms'))
    expect(activateBtn).not.toBeDisabled()
    await user.click(activateBtn)

    expect(putBodies[0]).toMatchObject({ enabled: true, risk_acknowledged: true })

    // Step 4: Test connection shows human diagnosis
    await user.click(screen.getByTestId('cli-setup-test-google-antigravity'))
    expect(
      await screen.findByTestId('cli-setup-test-result-google-antigravity'),
    ).toHaveTextContent(/Conexão funcionando normalmente/i)
  })
})
