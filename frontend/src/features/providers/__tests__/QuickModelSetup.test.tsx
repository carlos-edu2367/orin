import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import * as providersApi from '../../../api/providers'
import { I18nProvider } from '../../../i18n'
import { QuickModelSetup } from '../QuickModelSetup'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function createStubClient(options: {
  failConfigure?: boolean
  failOllama?: boolean
} = {}) {
  const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
    const url = String(input)
    const method = (init?.method ?? 'GET').toUpperCase()

    if (url.includes('/v1/cli-setup/status')) {
      return jsonResponse({
        items: [
          {
            provider: 'claude-cli',
            orin_provider: 'anthropic',
            installed: false,
            version: null,
            supported: false,
            authenticated: false,
            email: null,
            can_auto_install: true,
            install_method: 'npm',
            requires_code_paste: false,
            requires_risk_ack: false,
            login_command: 'claude auth login',
            manual_install_command: 'npm install -g @anthropic-ai/claude-code',
            download_url: 'https://docs.anthropic.com/en/docs/claude-code',
            npm_available: true,
          },
        ],
      })
    }
    if (url.includes('/v1/providers/ollama/test') && method === 'POST') {
      if (options.failOllama) {
        return jsonResponse({ error: { code: 'unreachable', message: 'offline' } }, 503)
      }
      return jsonResponse({
        connected: true,
        models_available: 4,
        base_url: 'http://localhost:11434',
      })
    }
    if (url.includes('/v1/providers/')) {
      if (options.failConfigure) {
        return jsonResponse({ error: { code: 'unauthorized', message: 'Bad key' } }, 401)
      }
      return jsonResponse({ provider: 'openrouter', enabled: true })
    }
    return jsonResponse({})
  })

  return new ApiClient({ fetchImpl, csrfToken: 'csrf', maxAttempts: 1 })
}

describe('QuickModelSetup', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  it('renders the 3 intent paths with Subscription selected by default and switches cleanly', async () => {
    const user = userEvent.setup()
    const client = createStubClient()

    render(
      <I18nProvider initialLocale="pt-BR">
        <QuickModelSetup client={client} mode="settings" />
      </I18nProvider>,
    )

    const tabs = screen.getByTestId('setup-intent-tabs')
    expect(within(tabs).getByTestId('setup-intent-subscription')).toHaveAttribute(
      'aria-selected',
      'true',
    )
    expect(within(tabs).getByText('Já tenho uma assinatura')).toBeInTheDocument()
    expect(within(tabs).getByText('Tenho uma chave de API')).toBeInTheDocument()
    expect(within(tabs).getByText('Quero usar grátis no meu PC')).toBeInTheDocument()
    expect(screen.getByTestId('setup-panel-subscription')).toBeInTheDocument()

    await user.click(screen.getByTestId('setup-intent-api'))
    expect(screen.getByTestId('onboarding-api-key-card')).toBeInTheDocument()
    expect(screen.getByTestId('onboarding-provider-openrouter')).toHaveTextContent(/Recomendado/i)

    await user.click(screen.getByTestId('setup-intent-local'))
    expect(screen.getByTestId('setup-panel-local')).toBeInTheDocument()
    expect(screen.getByTestId('quick-setup-ollama-card')).toBeInTheDocument()
  })

  it('connects API key providers and shows human-friendly error without raw HTTP codes or key leaks', async () => {
    const user = userEvent.setup()
    const onProviderConnected = vi.fn()
    const client = createStubClient()
    const configureSpy = vi.spyOn(providersApi, 'configureProvider')

    const { unmount } = render(
      <I18nProvider initialLocale="en">
        <QuickModelSetup
          client={client}
          mode="onboarding"
          initialIntent="api"
          onProviderConnected={onProviderConnected}
        />
      </I18nProvider>,
    )

    const keyInput = screen.getByTestId('onboarding-api-key-input')
    expect(keyInput).toHaveAttribute('type', 'password')
    await user.click(screen.getByTestId('onboarding-toggle-key-visibility'))
    expect(keyInput).toHaveAttribute('type', 'text')

    await user.click(screen.getByTestId('onboarding-provider-openai'))
    await user.type(keyInput, 'sk-good-key-123')
    await user.click(screen.getByTestId('onboarding-connect-provider'))

    expect(configureSpy).toHaveBeenCalledWith(client, 'openai', {
      apiKey: 'sk-good-key-123',
      enabled: true,
    })
    expect(await screen.findByTestId('onboarding-connection-verified')).toBeInTheDocument()
    expect(onProviderConnected).toHaveBeenCalledWith('openai')
    unmount()

    // Error path: 401 maps to friendly message, never contains "401" or the secret
    const secret = 'sk-secret-do-not-leak-777'
    const failingClient = createStubClient({ failConfigure: true })
    render(
      <I18nProvider initialLocale="en">
        <QuickModelSetup client={failingClient} mode="onboarding" initialIntent="api" />
      </I18nProvider>,
    )
    await user.type(screen.getByTestId('onboarding-api-key-input'), secret)
    await user.click(screen.getByTestId('onboarding-connect-provider'))

    const alert = await screen.findByRole('alert')
    expect(alert.textContent).not.toContain(secret)
    expect(alert.textContent).not.toContain('401')
    expect(alert).toHaveTextContent(/not accepted/i)
  })

  it('tests and connects Ollama in 1 click, shows download link on failure, and collapses OmniRoute/OpenCode', async () => {
    const user = userEvent.setup()
    const onProviderConnected = vi.fn()
    const client = createStubClient()
    const ollamaSpy = vi.spyOn(providersApi, 'testOllamaConnection')

    const { unmount } = render(
      <I18nProvider initialLocale="pt-BR">
        <QuickModelSetup
          client={client}
          initialIntent="local"
          onProviderConnected={onProviderConnected}
        />
      </I18nProvider>,
    )

    expect(screen.getByTestId('onboarding-ollama-url')).toHaveValue('http://localhost:11434')
    await user.click(screen.getByTestId('quick-setup-test-ollama'))

    expect(ollamaSpy).toHaveBeenCalledWith(client, {
      apiKey: '',
      baseUrl: 'http://localhost:11434',
    })
    expect(await screen.findByTestId('onboarding-connection-verified')).toHaveTextContent(
      /4 modelos encontrados/i,
    )
    expect(onProviderConnected).toHaveBeenCalledWith('ollama')

    // Other local options are collapsed by default
    expect(screen.queryByTestId('onboarding-provider-omniroute')).not.toBeInTheDocument()
    await user.click(screen.getByTestId('onboarding-advanced-toggle'))
    expect(screen.getByTestId('onboarding-provider-omniroute')).toBeInTheDocument()
    expect(screen.getByTestId('onboarding-provider-opencode')).toBeInTheDocument()
    unmount()

    // Failure shows friendly Ollama download link
    const offlineClient = createStubClient({ failOllama: true })
    render(
      <I18nProvider initialLocale="pt-BR">
        <QuickModelSetup client={offlineClient} initialIntent="local" />
      </I18nProvider>,
    )
    await user.click(screen.getByTestId('quick-setup-test-ollama'))
    expect(await screen.findByTestId('quick-setup-ollama-error')).toHaveTextContent(
      /Não encontramos o Ollama/i,
    )
    expect(screen.getByTestId('quick-setup-ollama-download')).toHaveAttribute(
      'href',
      'https://ollama.com/download',
    )
  })
})
