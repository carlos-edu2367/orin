import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, MemoryRouter, Route, RouterProvider, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import * as providersApi from '../../../api/providers'
import { appRoutes } from '../../../app/routes'
import {
  DEVELOPER_SIGNAL_STORAGE_KEY,
  UserPreferencesProvider,
} from '../../../app/UserPreferencesContext'
import {
  PULSE_MASCOT_PRESETS,
  PULSE_ORB_PRESETS,
} from '../../../components/PulseAvatar'
import { I18nProvider } from '../../../i18n'
import {
  ONBOARDING_COMPLETED_KEY,
  ONBOARDING_DISPLAY_NAME_KEY,
  ONBOARDING_FRIEND_NAME_KEY,
  OnboardingWizard,
  sanitizeOnboardingDisplayName,
} from '../OnboardingWizard'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function makePulseItem(overrides?: Partial<Record<string, unknown>>) {
  return {
    pulse_id: 'pulse-primary-1',
    user_id: 'local-user',
    slug: 'primary',
    is_primary: true,
    display_name: 'Pulse',
    user_nickname: null,
    response_language: null,
    template_id: null,
    role_summary: null,
    status: 'active',
    autonomy_level: 1,
    mascot_family: 'orb',
    mascot_preset: 'aura',
    mascot_config: {},
    traits: {},
    bond_stage: 'nascent',
    affinity_score: 0.5,
    current_mood: 'calm',
    style_notes: [],
    interaction_count: 0,
    scoped_project_ids: [],
    reflection_provider: null,
    reflection_model_id: null,
    daily_token_budget: 100000,
    tokens_used_today: 0,
    check_interval_minutes: 60,
    deep_reflect_hours: 24,
    quiet_hours: null,
    primary_conversation_id: null,
    pending_initiatives_count: 0,
    active_objectives_count: 0,
    suggested_objectives_count: 0,
    created_at: null,
    updated_at: null,
    ...overrides,
  }
}

type StubOptions = {
  sharedPoolAvailable?: boolean
  configuredProviders?: string[]
  availableClis?: string[]
  claudeAuthenticated?: boolean
  codexAuthenticated?: boolean
  agyAuthenticated?: boolean
  failConfigure?: boolean
  configureStatus?: number
  failPulses?: boolean
}

function createWizardClientStub(options: StubOptions = {}) {
  const prefPatchBodies: Array<Record<string, unknown>> = []
  const pulsePatchBodies: Array<Record<string, unknown>> = []
  const objectivePostBodies: Array<Record<string, unknown>> = []
  const friendPersonaPutBodies: Array<Record<string, unknown>> = []

  const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
    const url = typeof input === 'string' ? input : (input as Request).url ?? String(input)
    const method = (init?.method ?? 'GET').toUpperCase()
    const parsedBody =
      typeof init?.body === 'string' && init.body
        ? (JSON.parse(init.body) as Record<string, unknown>)
        : null

    if (url.includes('/v1/session')) {
      return jsonResponse({ status: 'ready', csrf_token: 'csrf-onboarding-test' })
    }
    if (url.includes('/v1/onboarding/status')) {
      const configured = options.configuredProviders ?? []
      const available = options.availableClis ?? []
      const shared = options.sharedPoolAvailable === true
      return jsonResponse({
        has_configured_provider: shared || configured.length > 0 || available.length > 0,
        configured_providers: configured,
        available_clis: available,
        shared_pool_available: shared,
      })
    }
    if (url.includes('/v1/providers/claude-cli/status')) {
      return jsonResponse({
        installed: options.claudeAuthenticated === true,
        version: options.claudeAuthenticated ? '1.0.0' : null,
        supported: true,
        authenticated: options.claudeAuthenticated === true,
        login_command: 'claude login',
      })
    }
    if (url.includes('/v1/providers/openai-codex/status')) {
      return jsonResponse({
        installed: options.codexAuthenticated === true,
        version: options.codexAuthenticated ? '1.0.0' : null,
        supported: true,
        authenticated: options.codexAuthenticated === true,
        login_command: 'codex login',
      })
    }
    if (url.includes('/v1/providers/google-antigravity/status')) {
      return jsonResponse({
        installed: options.agyAuthenticated === true,
        version: options.agyAuthenticated ? '0.9.0' : null,
        supported: true,
        authenticated: options.agyAuthenticated === true,
        login_command: 'agy',
      })
    }
    if (url.includes('/v1/providers/ollama/test') && method === 'POST') {
      return jsonResponse({
        connected: true,
        models_available: 3,
        base_url: 'http://localhost:11434',
      })
    }
    if (url.includes('/v1/providers/')) {
      if (options.failConfigure) {
        return jsonResponse(
          { error: { code: 'invalid_credentials', message: 'Invalid API key provided' } },
          options.configureStatus ?? 401,
        )
      }
      return jsonResponse({ provider: 'openrouter', enabled: true })
    }
    if (url.includes('/v1/auth/preferences')) {
      if (method === 'PATCH' && parsedBody) {
        prefPatchBodies.push(parsedBody)
        return jsonResponse({
          preferences: {
            display_name: parsedBody.display_name ?? null,
            ui_locale: parsedBody.ui_locale ?? 'en',
            preferred_language: parsedBody.preferred_language ?? 'auto',
            experience_mode: parsedBody.experience_mode ?? 'auto',
          },
          user: null,
        })
      }
      return jsonResponse({
        preferences: {
          display_name: null,
          ui_locale: null,
          preferred_language: null,
          experience_mode: null,
        },
        user: null,
      })
    }
    if (url.includes('/v1/pulses/objectives') && method === 'POST') {
      if (parsedBody) objectivePostBodies.push(parsedBody)
      return jsonResponse(
        {
          objective: {
            objective_id: `obj-${objectivePostBodies.length}`,
            user_id: 'local-user',
            pulse_id: parsedBody?.pulse_id ?? 'pulse-primary-1',
            project_id: null,
            title: parsedBody?.title ?? 'Goal',
            description: '',
            source_kind: 'declared',
            status: 'active',
            priority: parsedBody?.priority ?? 'high',
            horizon: 'mid_term',
            autonomy_override: null,
            freshness_score: 1,
            target_date: null,
            created_at: null,
            updated_at: null,
          },
        },
        201,
      )
    }
    if (url.includes('/v1/pulses/pulse-primary-1') && method === 'PATCH') {
      if (parsedBody) pulsePatchBodies.push(parsedBody)
      return jsonResponse({
        pulse: makePulseItem(parsedBody ?? {}),
      })
    }
    if (url.includes('/v1/pulses') && method === 'GET') {
      if (options.failPulses) {
        return jsonResponse({ ok: true })
      }
      return jsonResponse({
        items: [makePulseItem()],
        user_preferred_language: 'auto',
        ui_locale: 'en',
      })
    }
    if (url.includes('/v1/friend/persona') && method === 'PUT') {
      if (parsedBody) friendPersonaPutBodies.push(parsedBody)
      return jsonResponse({
        user_id: 'local-user',
        display_name: parsedBody?.display_name ?? 'Pulse',
        user_nickname: parsedBody?.user_nickname ?? null,
        traits: { warmth: 0.7, candor: 0.7, humor: 0.5, energy: 0.6, curiosity: 0.7 },
        style_notes: [],
        current_mood: 'calm',
        orb_theme: 'aurora',
      })
    }
    return jsonResponse({ ok: true })
  })

  return {
    client: new ApiClient({ fetchImpl, maxAttempts: 1 }),
    fetchImpl,
    prefPatchBodies,
    pulsePatchBodies,
    objectivePostBodies,
    friendPersonaPutBodies,
  }
}

describe('OnboardingWizard (WS3.5 — 3-step Zero-Config Liquid Glass)', () => {
  beforeEach(() => {
    window.localStorage.clear()
    vi.restoreAllMocks()
  })

  it('sanitizes onboarding display names safely against control chars and excessive length', () => {
    expect(sanitizeOnboardingDisplayName('   ')).toBe('')
    expect(sanitizeOnboardingDisplayName(null)).toBe('')
    expect(sanitizeOnboardingDisplayName('  Car\x00los\x1f  ')).toBe('Carlos')
    expect(sanitizeOnboardingDisplayName('A'.repeat(120)).length).toBe(60)
  })

  it('switches UI locale instantly EN <-> PT-BR and supports universal + custom response languages', async () => {
    const user = userEvent.setup()
    const { client, prefPatchBodies } = createWizardClientStub({ sharedPoolAvailable: true })

    render(
      <I18nProvider initialLocale="en">
        <UserPreferencesProvider>
          <MemoryRouter initialEntries={['/onboarding']}>
            <Routes>
              <Route path="/onboarding" element={<OnboardingWizard client={client} />} />
              <Route path="/" element={<div data-testid="home-dest">Home</div>} />
            </Routes>
          </MemoryRouter>
        </UserPreferencesProvider>
      </I18nProvider>,
    )

    // Step 1 renders in native English by default with accessible 3-step progress
    expect(
      screen.getByRole('heading', { level: 1, name: /Welcome and your language/i }),
    ).toBeInTheDocument()
    const stepper = screen.getByTestId('onboarding-stepper')
    expect(within(stepper).getByTestId('onboarding-step-nav-1')).toHaveAttribute('aria-current', 'step')
    expect(within(stepper).getByTestId('onboarding-step-nav-3')).toBeInTheDocument()

    // Instant toggle to PT-BR
    const localeToggle = screen.getByTestId('onboarding-locale-toggle')
    await user.click(within(localeToggle).getByTestId('onboarding-locale-pt-BR'))
    expect(
      screen.getByRole('heading', { level: 1, name: /Boas-vindas e seu idioma/i }),
    ).toBeInTheDocument()

    // Switch back to English
    await user.click(within(localeToggle).getByTestId('onboarding-locale-en'))
    expect(
      screen.getByRole('heading', { level: 1, name: /Welcome and your language/i }),
    ).toBeInTheDocument()

    // Fill name and select Japanese first, then switch to Custom language ("Catala")
    await user.type(screen.getByTestId('onboarding-display-name'), 'Carlos')
    const langSelect = screen.getByTestId('onboarding-response-language')
    await user.selectOptions(langSelect, 'ja')
    expect(langSelect).toHaveValue('ja')

    await user.selectOptions(langSelect, '__custom__')
    const customInput = screen.getByTestId('onboarding-custom-language')
    await user.type(customInput, 'Catala')

    // Step 1 -> Step 2 (shared pool auto-ready) -> Step 3 -> Finish
    await user.click(screen.getByTestId('onboarding-next'))
    expect(await screen.findByTestId('onboarding-auto-ready-card')).toBeInTheDocument()
    await user.click(screen.getByTestId('onboarding-next'))
    await user.click(screen.getByTestId('onboarding-finish'))

    expect(await screen.findByTestId('home-dest')).toBeInTheDocument()
    expect(prefPatchBodies[0]).toMatchObject({
      display_name: 'Carlos',
      ui_locale: 'en',
      preferred_language: 'Catala',
    })
  })

  it('shows 0s Auto-Ready card for Shared Pool and authenticated CLIs, and reveals manual options on Change connection', async () => {
    const user = userEvent.setup()

    // Case A: Shared Pool available
    const sharedStub = createWizardClientStub({ sharedPoolAvailable: true })
    const { unmount } = render(
      <I18nProvider initialLocale="en">
        <MemoryRouter initialEntries={['/onboarding?step=2']}>
          <OnboardingWizard client={sharedStub.client} />
        </MemoryRouter>
      </I18nProvider>,
    )

    const readyCard = await screen.findByTestId('onboarding-auto-ready-card')
    expect(within(readyCard).getByText(/AI is already ready for you/i)).toBeInTheDocument()
    expect(within(readyCard).getByText(/Orin Auto/i)).toBeInTheDocument()

    await user.click(screen.getByTestId('onboarding-change-connection'))
    expect(screen.getByTestId('setup-intent-tabs')).toBeInTheDocument()
    expect(screen.getByTestId('setup-intent-subscription')).toBeInTheDocument()
    expect(screen.getByTestId('setup-intent-api')).toBeInTheDocument()
    expect(screen.getByTestId('setup-intent-local')).toBeInTheDocument()
    expect(screen.getByTestId('subscription-cli-cards')).toBeInTheDocument()

    await user.click(screen.getByTestId('setup-intent-api'))
    expect(screen.getByTestId('onboarding-api-key-card')).toBeInTheDocument()

    await user.click(screen.getByTestId('setup-intent-local'))
    expect(screen.getByTestId('onboarding-advanced-providers')).toBeInTheDocument()
    unmount()

    // Case B: Authenticated local CLI
    const cliStub = createWizardClientStub({ claudeAuthenticated: true })
    render(
      <I18nProvider initialLocale="en">
        <MemoryRouter initialEntries={['/onboarding?step=2']}>
          <OnboardingWizard client={cliStub.client} />
        </MemoryRouter>
      </I18nProvider>,
    )

    const cliReadyCard = await screen.findByTestId('onboarding-auto-ready-card')
    expect(within(cliReadyCard).getByText(/Local AI assistant detected/i)).toBeInTheDocument()
    expect(screen.getByTestId('onboarding-cli-summary')).toHaveTextContent(/Claude CLI/i)
  })

  it('connects cloud API keys (openrouter/openai/anthropic/nvidia), guards against key leakage, and tests Ollama in local path', async () => {
    const user = userEvent.setup()
    const { client } = createWizardClientStub()
    const configureSpy = vi.spyOn(providersApi, 'configureProvider')
    const ollamaSpy = vi.spyOn(providersApi, 'testOllamaConnection')

    render(
      <I18nProvider initialLocale="en">
        <MemoryRouter initialEntries={['/onboarding?step=2']}>
          <OnboardingWizard client={client} />
        </MemoryRouter>
      </I18nProvider>,
    )

    // Default intent tab is subscription showing the 3 CLI cards
    expect(await screen.findByTestId('setup-intent-tabs')).toBeInTheDocument()
    expect(screen.getByTestId('onboarding-cli-claude-cli')).toBeInTheDocument()
    expect(screen.getByTestId('onboarding-cli-openai-codex')).toBeInTheDocument()
    expect(screen.getByTestId('onboarding-cli-google-antigravity')).toBeInTheDocument()

    // Switch to API key path and verify all 4 real cloud providers and no invalid "gemini" provider
    await user.click(screen.getByTestId('setup-intent-api'))
    expect(screen.getByTestId('onboarding-provider-openrouter')).toBeInTheDocument()
    expect(screen.getByTestId('onboarding-provider-openai')).toBeInTheDocument()
    expect(screen.getByTestId('onboarding-provider-anthropic')).toBeInTheDocument()
    expect(screen.getByTestId('onboarding-provider-nvidia')).toBeInTheDocument()
    expect(screen.queryByTestId('onboarding-provider-gemini')).not.toBeInTheDocument()

    // External key link uses rel="noopener noreferrer"
    const keyLink = screen.getByTestId('onboarding-provider-key-link')
    expect(keyLink).toHaveAttribute('rel', 'noopener noreferrer')
    expect(keyLink).toHaveAttribute('target', '_blank')

    // Masked input toggles visibility with accessible Show/Hide labels and connects OpenAI
    await user.click(screen.getByTestId('onboarding-provider-openai'))
    const keyInput = screen.getByTestId('onboarding-api-key-input')
    const toggleKeyBtn = screen.getByTestId('onboarding-toggle-key-visibility')
    expect(keyInput).toHaveAttribute('type', 'password')
    expect(toggleKeyBtn).toHaveAttribute('aria-label', 'Show API key')
    await user.click(toggleKeyBtn)
    expect(keyInput).toHaveAttribute('type', 'text')
    expect(toggleKeyBtn).toHaveAttribute('aria-label', 'Hide API key')

    await user.type(keyInput, 'sk-valid-test-key')
    await user.click(screen.getByTestId('onboarding-connect-provider'))

    expect(configureSpy).toHaveBeenCalledWith(client, 'openai', {
      apiKey: 'sk-valid-test-key',
      enabled: true,
    })
    expect(await screen.findByTestId('onboarding-connection-verified')).toBeInTheDocument()

    // Switch to Free on PC (local) path and test + persist Ollama in 1 click, plus collapsible OmniRoute/OpenCode
    await user.click(screen.getByTestId('setup-intent-local'))
    await user.click(screen.getByTestId('quick-setup-test-ollama'))
    expect(ollamaSpy).toHaveBeenCalledWith(client, {
      apiKey: '',
      baseUrl: 'http://localhost:11434',
    })
    expect(configureSpy).toHaveBeenCalledWith(client, 'ollama', {
      apiKey: '',
      baseUrl: 'http://localhost:11434',
      enabled: true,
    })
    expect(await screen.findByTestId('onboarding-connection-verified')).toBeInTheDocument()

    await user.click(screen.getByTestId('onboarding-advanced-toggle'))
    expect(screen.getByTestId('onboarding-provider-omniroute')).toBeInTheDocument()
    expect(screen.getByTestId('onboarding-provider-opencode')).toBeInTheDocument()

    // Failure path never leaks the secret key into alert text or localStorage
    const secretKey = 'sk-or-super-secret-never-leak-999'
    const failingStub = createWizardClientStub({ failConfigure: true, configureStatus: 401 })
    render(
      <I18nProvider initialLocale="en">
        <MemoryRouter initialEntries={['/onboarding?step=2']}>
          <OnboardingWizard client={failingStub.client} />
        </MemoryRouter>
      </I18nProvider>,
    )
    const apiTabs = screen.getAllByTestId('setup-intent-api')
    await user.click(apiTabs[apiTabs.length - 1])
    const allKeyInputs = screen.getAllByTestId('onboarding-api-key-input')
    const failInput = allKeyInputs[allKeyInputs.length - 1]
    const allConnectBtns = screen.getAllByTestId('onboarding-connect-provider')
    const failConnectBtn = allConnectBtns[allConnectBtns.length - 1]

    await user.type(failInput, secretKey)
    await user.click(failConnectBtn)

    const errorAlert = await screen.findByRole('alert')
    expect(errorAlert.textContent).not.toContain(secretKey)
    expect(window.localStorage.getItem('orin.provider.apiKey')).toBeNull()
  })

  it('renders Step 3 with 5 Orbs + 4 Mascots, previews voice cleanly, creates objectives, and sets developer signal for code goal', async () => {
    const user = userEvent.setup()
    const {
      client,
      prefPatchBodies,
      pulsePatchBodies,
      objectivePostBodies,
    } = createWizardClientStub()

    render(
      <I18nProvider initialLocale="en">
        <UserPreferencesProvider client={client}>
          <MemoryRouter initialEntries={['/onboarding?step=4&next=%2Fprojects%2Fp1']}>
            <Routes>
              <Route path="/onboarding" element={<OnboardingWizard client={client} />} />
              <Route path="/projects/p1" element={<div data-testid="project-dest">Project 1</div>} />
            </Routes>
          </MemoryRouter>
        </UserPreferencesProvider>
      </I18nProvider>,
    )

    // Legacy ?step=4 normalizes to Step 3
    expect(
      screen.getByRole('heading', { level: 1, name: /Meet your Pulse/i }),
    ).toBeInTheDocument()

    // All 5 Orbs visible in Orbs tab
    for (const orb of PULSE_ORB_PRESETS) {
      expect(screen.getByTestId(`onboarding-avatar-${orb}`)).toBeInTheDocument()
    }

    // Switch to Mascots tab -> all 4 Mascots visible
    await user.click(screen.getByTestId('onboarding-family-mascot'))
    for (const mascot of PULSE_MASCOT_PRESETS) {
      expect(screen.getByTestId(`onboarding-avatar-${mascot}`)).toBeInTheDocument()
    }
    await user.click(screen.getByTestId('onboarding-avatar-spark_spirit'))

    // Preview voice switches live avatar to speaking state
    const previewBtn = screen.getByTestId('onboarding-preview-voice')
    await user.click(previewBtn)
    expect(screen.getByTestId('onboarding-pulse-preview')).toHaveAttribute(
      'data-pulse-state',
      'speaking',
    )

    // Rename Pulse and select goals including "code"
    const pulseNameInput = screen.getByTestId('onboarding-pulse-name')
    await user.clear(pulseNameInput)
    await user.type(pulseNameInput, 'Nova')

    expect(screen.getByTestId('onboarding-goal-organize')).toBeInTheDocument()
    expect(screen.getByTestId('onboarding-goal-research')).toBeInTheDocument()
    expect(screen.getByTestId('onboarding-goal-business')).toBeInTheDocument()
    expect(screen.getByTestId('onboarding-goal-create')).toBeInTheDocument()
    await user.click(screen.getByTestId('onboarding-goal-code'))
    expect(window.localStorage.getItem(DEVELOPER_SIGNAL_STORAGE_KEY)).toBe('true')

    await user.click(screen.getByTestId('onboarding-finish'))

    expect(await screen.findByTestId('project-dest')).toBeInTheDocument()
    expect(window.localStorage.getItem(ONBOARDING_COMPLETED_KEY)).toBe('true')
    expect(window.localStorage.getItem(ONBOARDING_FRIEND_NAME_KEY)).toBe('Nova')

    expect(prefPatchBodies).toHaveLength(1)
    expect(prefPatchBodies[0]).toMatchObject({
      ui_locale: 'en',
      experience_mode: 'developer',
    })
    expect(pulsePatchBodies[0]).toMatchObject({
      display_name: 'Nova',
      mascot_family: 'mascot',
      mascot_preset: 'spark_spirit',
    })
    expect(objectivePostBodies[0]).toMatchObject({
      pulse_id: 'pulse-primary-1',
      title: 'Build software',
    })
  })

  it('falls back gracefully to updateFriendPersona when /v1/pulses returns an invalid/legacy payload and registers /onboarding route', async () => {
    const user = userEvent.setup()
    const { client, friendPersonaPutBodies } = createWizardClientStub({ failPulses: true })

    window.localStorage.setItem(ONBOARDING_DISPLAY_NAME_KEY, 'Maria')

    const { unmount } = render(
      <I18nProvider initialLocale="en">
        <MemoryRouter initialEntries={['/onboarding?step=3&next=%2Fchats%2Fc1']}>
          <Routes>
            <Route path="/onboarding" element={<OnboardingWizard client={client} />} />
            <Route path="/chats/c1" element={<div data-testid="chat-dest">Chat 1</div>} />
          </Routes>
        </MemoryRouter>
      </I18nProvider>,
    )

    const pulseNameInput = screen.getByTestId('onboarding-pulse-name')
    await user.clear(pulseNameInput)
    await user.type(pulseNameInput, 'Atlas')
    await user.click(screen.getByTestId('onboarding-finish'))

    expect(await screen.findByTestId('chat-dest')).toBeInTheDocument()
    expect(friendPersonaPutBodies.length).toBe(1)
    expect(friendPersonaPutBodies[0]).toMatchObject({
      display_name: 'Atlas',
      user_nickname: 'Maria',
    })
    expect(window.localStorage.getItem(ONBOARDING_COMPLETED_KEY)).toBe('true')
    unmount()

    // Verify /onboarding route registration in appRoutes
    const router = createMemoryRouter(appRoutes, {
      initialEntries: ['/onboarding'],
    })
    await act(async () => {
      render(
        <I18nProvider initialLocale="en">
          <RouterProvider router={router} />
        </I18nProvider>,
      )
    })
    await waitFor(() => {
      expect(
        screen.getByRole('heading', { level: 1, name: /Welcome and your language/i }),
      ).toBeInTheDocument()
    })
  })
})
