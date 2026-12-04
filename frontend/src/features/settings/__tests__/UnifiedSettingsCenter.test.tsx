import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { LOCAL_CAPABILITIES, type Capabilities } from '../../../api/session'
import { ThemeProvider } from '../../../app/ThemeContext'
import { UserPreferencesProvider } from '../../../app/UserPreferencesContext'
import { LegacySettingsRedirect } from '../../../app/routes'
import { SessionContext, type SessionContextValue } from '../../../app/useSession'
import { I18nProvider } from '../../../i18n'
import { SkillsPage } from '../../skills/SkillsPage'
import type { SkillsClient } from '../../../api/skills'
import { UnifiedSettingsCenter } from '../UnifiedSettingsCenter'
import { resetSettingsBadgeCache } from '../useSettingsBadges'

function createMockClient() {
  const fetchImpl = vi.fn<typeof fetch>((input) => {
    const url = String(input)
    if (url.includes('/v1/pulses')) {
      return Promise.resolve(
        new Response(
          JSON.stringify({
            items: [
              {
                pulse_id: 'pulse-1',
                user_id: 'local-user',
                slug: 'primary',
                is_primary: true,
                display_name: 'Pulse',
                user_nickname: 'Carlos',
                response_language: null,
                template_id: null,
                role_summary: null,
                status: 'active',
                autonomy_level: 2,
                mascot_family: 'orb',
                mascot_preset: 'aura',
                mascot_config: {},
                traits: {},
                bond_stage: 'familiar',
                affinity_score: 0.5,
                current_mood: 'calm',
                style_notes: [],
                interaction_count: 1,
                scoped_project_ids: [],
                reflection_provider: null,
                reflection_model_id: null,
                daily_token_budget: 250000,
                tokens_used_today: 0,
                check_interval_minutes: 30,
                deep_reflect_hours: 24,
                quiet_hours: null,
                primary_conversation_id: null,
                pending_initiatives_count: 0,
                active_objectives_count: 0,
                suggested_objectives_count: 0,
                created_at: null,
                updated_at: null,
              },
            ],
            user_preferred_language: 'auto',
            ui_locale: 'en',
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      )
    }
    if (url.includes('/v1/auth/preferences')) {
      return Promise.resolve(
        new Response(
          JSON.stringify({
            preferences: {
              display_name: null,
              ui_locale: 'en',
              preferred_language: 'auto',
              experience_mode: null,
            },
            user: null,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      )
    }
    if (url.includes('/v1/integrations/discord')) {
      return Promise.resolve(
        new Response(
          JSON.stringify({
            enabled: false,
            has_bot_token: false,
            masked_token_hint: null,
            allowed_discord_user_ids: [],
            allowed_channel_ids: [],
            default_notify_channel_id: null,
            bot_application_id: null,
            bot_user_id: null,
            bot_username: null,
            runtime: {
              status: 'disconnected',
              last_connected_at: null,
              last_error: null,
              bot_user_id: null,
              bot_username: null,
              latency_ms: null,
            },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      )
    }
    if (url.includes('/v1/users')) {
      return Promise.resolve(
        new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    }
    if (url.includes('/v1/mcp/servers') || url.includes('/v1/plugins')) {
      return Promise.resolve(
        new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    }
    if (url.includes('/v1/skills') || url.includes('/v1/memory') || url.includes('/v1/schedules')) {
      return Promise.resolve(
        new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    }
    return Promise.resolve(
      new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
  })

  return new ApiClient({
    fetchImpl,
    csrfToken: 'test-csrf',
    maxAttempts: 1,
    createIdempotencyKey: () => 'test-key',
  })
}

function makeSession(overrides?: Partial<{ isAdmin: boolean; capabilities: Partial<Capabilities> }>): SessionContextValue {
  const capabilities: Capabilities = {
    ...LOCAL_CAPABILITIES,
    ...overrides?.capabilities,
  }
  return {
    mode: capabilities.user_admin ? 'session' : 'local',
    user: null,
    capabilities,
    isAdmin: overrides?.isAdmin ?? false,
    refresh: vi.fn(async () => undefined),
    signOut: vi.fn(async () => undefined),
  }
}

function LocationProbe() {
  const loc = useLocation()
  return <div data-testid="location-probe">{`${loc.pathname}${loc.search}${loc.hash}`}</div>
}

describe('UnifiedSettingsCenter', () => {
  beforeEach(() => {
    window.localStorage.clear()
    document.documentElement.removeAttribute('data-theme')
    document.documentElement.removeAttribute('data-glass')
    resetSettingsBadgeCache()
  })

  it('supports bilingual instant search (en + pt-BR) and keyboard navigation (ArrowDown, Enter, Escape)', async () => {
    const user = userEvent.setup()
    const client = createMockClient()

    render(
      <MemoryRouter initialEntries={['/settings/general']}>
        <I18nProvider initialLocale="en">
          <ThemeProvider>
            <SessionContext.Provider value={makeSession()}>
              <UserPreferencesProvider client={client}>
                <UnifiedSettingsCenter mode="modal" client={client} />
              </UserPreferencesProvider>
            </SessionContext.Provider>
          </ThemeProvider>
        </I18nProvider>
      </MemoryRouter>,
    )

    const searchInput = screen.getByTestId('settings-search-input')

    // Search in Portuguese synonym ("microfone") while UI is in English
    await user.type(searchInput, 'microfone')
    const resultsBox = screen.getByTestId('settings-search-results')
    expect(within(resultsBox).getByTestId('settings-search-result-pulse-voice-audio')).toBeInTheDocument()

    // Escape clears search query cleanly
    await user.keyboard('{Escape}')
    expect(searchInput).toHaveValue('')
    expect(screen.queryByTestId('settings-search-results')).toBeNull()

    // Search for "discord" and jump via keyboard ArrowDown/Enter
    await user.type(searchInput, 'discord')
    expect(screen.getByTestId('settings-search-result-channels-discord')).toBeInTheDocument()
    await user.keyboard('{ArrowDown}{Enter}')

    // Switched to Channels & Mobile hub and rendered DiscordConnectionPanel
    expect(screen.getByTestId('settings-hub-channels-mobile')).toBeInTheDocument()
    expect(screen.getByTestId('discord-connection-panel')).toBeInTheDocument()
    expect(searchInput).toHaveValue('')
  })

  it('switches UI locale (EN <-> PT-BR), sets universal AI reply language, and adjusts Liquid Glass intensity', async () => {
    const user = userEvent.setup()
    const client = createMockClient()

    render(
      <MemoryRouter>
        <I18nProvider initialLocale="en">
          <ThemeProvider>
            <SessionContext.Provider value={makeSession()}>
              <UserPreferencesProvider client={client}>
                <UnifiedSettingsCenter mode="modal" client={client} />
              </UserPreferencesProvider>
            </SessionContext.Provider>
          </ThemeProvider>
        </I18nProvider>
      </MemoryRouter>,
    )

    expect(screen.getByTestId('unified-settings-title')).toHaveTextContent('Settings')

    // Switch interface language to Portuguese (Brazil)
    await user.click(screen.getByTestId('settings-ui-locale-pt-BR'))
    expect(screen.getByTestId('unified-settings-title')).toHaveTextContent('Configurações')

    // Switch back to English
    await user.click(screen.getByTestId('settings-ui-locale-en'))
    expect(screen.getByTestId('unified-settings-title')).toHaveTextContent('Settings')

    // Select a preset preferred AI reply language (Japanese)
    const langSelect = screen.getByTestId('settings-preferred-language')
    await user.selectOptions(langSelect, 'ja')
    expect(langSelect).toHaveValue('ja')

    // Switch to custom language and save arbitrary human language
    await user.selectOptions(langSelect, '__custom__')
    const customInput = screen.getByTestId('settings-preferred-language-custom')
    await user.type(customInput, 'Catala')
    await user.click(screen.getByTestId('settings-preferred-language-save'))
    expect(window.localStorage.getItem('orin.user.preferredLanguage')).toBe('Catala')

    // Adjust Liquid Glass intensity
    await user.click(screen.getByTestId('theme-glass-subtle'))
    expect(document.documentElement.getAttribute('data-glass')).toBe('subtle')
    await user.click(screen.getByTestId('theme-glass-vivid'))
    expect(document.documentElement.getAttribute('data-glass')).toBe('vivid')
  })

  it('collapses Developer Extensions in Standard Mode and expands them by default in Developer Mode', async () => {
    const user = userEvent.setup()
    const client = createMockClient()

    render(
      <MemoryRouter>
        <I18nProvider initialLocale="en">
          <ThemeProvider>
            <SessionContext.Provider value={makeSession()}>
              <UserPreferencesProvider client={client}>
                <UnifiedSettingsCenter mode="modal" client={client} />
              </UserPreferencesProvider>
            </SessionContext.Provider>
          </ThemeProvider>
        </I18nProvider>
      </MemoryRouter>,
    )

    // Standard mode by default -> switch to Capabilities hub -> accordion collapsed
    await user.click(screen.getByTestId('settings-hub-tab-capabilities'))
    const devTriggerStandard = screen.getByTestId('accordion-developer-extensions-trigger')
    expect(devTriggerStandard).toHaveAttribute('aria-expanded', 'false')
    // Discord card is hidden in CapabilitiesHub McpSection to prevent duplication with ChannelsMobileHub
    expect(screen.queryByTestId('connection-card-conn-discord')).toBeNull()

    // Switch back to General -> activate Developer Mode -> return to Capabilities -> expanded by default
    await user.click(screen.getByTestId('settings-hub-tab-general'))
    await user.click(screen.getByTestId('settings-experience-mode-developer'))
    await user.click(screen.getByTestId('settings-hub-tab-capabilities'))
    expect(screen.getByTestId('accordion-developer-extensions-trigger')).toHaveAttribute(
      'aria-expanded',
      'true',
    )
  })

  it('enforces strict admin guard for UsersSection in PrivacyServerHub', async () => {
    const client = createMockClient()

    // Non-admin user must NOT see UsersSection
    const { unmount } = render(
      <MemoryRouter>
        <I18nProvider initialLocale="en">
          <ThemeProvider>
            <SessionContext.Provider
              value={makeSession({ isAdmin: false, capabilities: { user_admin: true } })}
            >
              <UnifiedSettingsCenter
                mode="modal"
                initialHub="privacy-server"
                client={client}
              />
            </SessionContext.Provider>
          </ThemeProvider>
        </I18nProvider>
      </MemoryRouter>,
    )
    expect(screen.queryByTestId('privacy-server-people-pool')).toBeNull()
    unmount()

    // Admin with user_admin capability sees UsersSection
    render(
      <MemoryRouter>
        <I18nProvider initialLocale="en">
          <ThemeProvider>
            <SessionContext.Provider
              value={makeSession({ isAdmin: true, capabilities: { user_admin: true } })}
            >
              <UnifiedSettingsCenter
                mode="modal"
                initialHub="privacy-server"
                client={client}
              />
            </SessionContext.Provider>
          </ThemeProvider>
        </I18nProvider>
      </MemoryRouter>,
    )
    expect(screen.getByTestId('privacy-server-people-pool')).toBeInTheDocument()
  })

  it('preserves conversation query parameter across legacy redirects', () => {
    render(
      <MemoryRouter initialEntries={['/settings/providers?conversation=abc']}>
        <Routes>
          <Route
            path="/settings/providers"
            element={<LegacySettingsRedirect hub="ai-models" anchor="providers" />}
          />
          <Route path="/settings/ai-models" element={<LocationProbe />} />
        </Routes>
      </MemoryRouter>,
    )

    expect(screen.getByTestId('location-probe')).toHaveTextContent(
      '/settings/ai-models?conversation=abc#providers',
    )
  })

  it('reopens an accordion on a second search click even after the user manually closed it', async () => {
    const user = userEvent.setup()
    const client = createMockClient()

    render(
      <MemoryRouter initialEntries={['/settings/general']}>
        <I18nProvider initialLocale="en">
          <ThemeProvider>
            <SessionContext.Provider value={makeSession()}>
              <UserPreferencesProvider client={client}>
                <UnifiedSettingsCenter mode="modal" client={client} />
              </UserPreferencesProvider>
            </SessionContext.Provider>
          </ThemeProvider>
        </I18nProvider>
      </MemoryRouter>,
    )

    const searchInput = screen.getByTestId('settings-search-input')

    // 1st search -> clicks runtime result -> opens accordion-runtime
    await user.type(searchInput, 'runtime')
    await user.click(screen.getByTestId('settings-search-result-general-runtime'))
    const trigger = screen.getByTestId('accordion-runtime-trigger')
    expect(trigger).toHaveAttribute('aria-expanded', 'true')

    // User manually closes the accordion
    await user.click(trigger)
    expect(trigger).toHaveAttribute('aria-expanded', 'false')

    // 2nd search for the same item -> accordion MUST reopen unconditionally
    await user.type(searchInput, 'runtime')
    await user.click(screen.getByTestId('settings-search-result-general-runtime'))
    expect(screen.getByTestId('accordion-runtime-trigger')).toHaveAttribute(
      'aria-expanded',
      'true',
    )
  })

  it('renders dedicated Accent color swatch names and Ambient glow copy in GeneralHub', () => {
    const client = createMockClient()

    render(
      <MemoryRouter initialEntries={['/settings/general']}>
        <I18nProvider initialLocale="en">
          <ThemeProvider>
            <SessionContext.Provider value={makeSession()}>
              <UserPreferencesProvider client={client}>
                <UnifiedSettingsCenter mode="modal" initialHub="general" client={client} />
              </UserPreferencesProvider>
            </SessionContext.Provider>
          </ThemeProvider>
        </I18nProvider>
      </MemoryRouter>,
    )

    const generalHub = screen.getByTestId('settings-hub-general')
    expect(within(generalHub).getByText('Accent color')).toBeInTheDocument()

    const expectedAccents: ReadonlyArray<[string, string]> = [
      ['violet', 'Orin Lavender'],
      ['sapphire', 'Sapphire'],
      ['emerald', 'Emerald'],
      ['amber', 'Solar Amber'],
      ['rose', 'Rose Quartz'],
      ['mono', 'Monochrome'],
    ]
    for (const [id, label] of expectedAccents) {
      const swatch = within(generalHub).getByTestId(`theme-accent-${id}`)
      expect(swatch).toHaveAttribute('aria-label', label)
      expect(swatch).toHaveTextContent(label)
    }
    expect(within(generalHub).queryByLabelText(/Color theme \d/i)).toBeNull()

    const ambientToggle = within(generalHub).getByTestId('theme-ambient-toggle')
    expect(ambientToggle).toHaveTextContent('Ambient glow')
    expect(ambientToggle).toHaveTextContent(
      'Soft atmospheric halo behind the workspace inspired by your active theme.',
    )
  })

  it('renders Activity pace and Quiet hours labels and reports real save errors instead of false Saved in PulseVoiceHub', async () => {
    const user = userEvent.setup()

    // Case A: updatePulse returns 500 -> must show error alert and never Saved
    const failingPatchFetch = vi.fn<typeof fetch>((input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.includes('/v1/pulses/pulse-1') && method === 'PATCH') {
        return Promise.resolve(
          new Response(JSON.stringify({ detail: 'Internal error' }), {
            status: 500,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      if (url.includes('/v1/pulses')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              items: [
                {
                  pulse_id: 'pulse-1',
                  user_id: 'local-user',
                  slug: 'primary',
                  is_primary: true,
                  display_name: 'Pulse',
                  user_nickname: 'Carlos',
                  response_language: null,
                  template_id: null,
                  role_summary: null,
                  status: 'active',
                  autonomy_level: 2,
                  mascot_family: 'orb',
                  mascot_preset: 'aura',
                  mascot_config: {},
                  traits: {},
                  bond_stage: 'familiar',
                  affinity_score: 0.5,
                  current_mood: 'calm',
                  style_notes: [],
                  interaction_count: 1,
                  scoped_project_ids: [],
                  reflection_provider: null,
                  reflection_model_id: null,
                  daily_token_budget: 250000,
                  tokens_used_today: 0,
                  check_interval_minutes: 30,
                  deep_reflect_hours: 24,
                  quiet_hours: { enabled: true, start: '22:00', end: '08:00' },
                  primary_conversation_id: null,
                  pending_initiatives_count: 0,
                  active_objectives_count: 0,
                  suggested_objectives_count: 0,
                  created_at: null,
                  updated_at: null,
                },
              ],
              user_preferred_language: 'auto',
              ui_locale: 'en',
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    })

    const failingClient = new ApiClient({
      fetchImpl: failingPatchFetch,
      csrfToken: 'test-csrf',
      maxAttempts: 1,
      createIdempotencyKey: () => 'test-key',
    })

    const { unmount } = render(
      <MemoryRouter initialEntries={['/settings/pulse-voice']}>
        <I18nProvider initialLocale="en">
          <ThemeProvider>
            <SessionContext.Provider value={makeSession()}>
              <UserPreferencesProvider client={failingClient}>
                <UnifiedSettingsCenter mode="modal" initialHub="pulse-voice" client={failingClient} />
              </UserPreferencesProvider>
            </SessionContext.Provider>
          </ThemeProvider>
        </I18nProvider>
      </MemoryRouter>,
    )

    const hub = screen.getByTestId('settings-hub-pulse-voice')
    expect(within(hub).getByText('Activity pace')).toBeInTheDocument()
    expect(
      within(hub).getByText(
        'Controls how often your Pulse checks in and reflects in the background.',
      ),
    ).toBeInTheDocument()
    expect(within(hub).getByTestId('pulse-activity-pace-light')).toHaveTextContent('Light')
    expect(within(hub).getByTestId('pulse-activity-pace-balanced')).toHaveTextContent('Balanced')
    expect(within(hub).getByTestId('pulse-activity-pace-intensive')).toHaveTextContent('Intensive')

    // Wait for pulse load (quiet hours enabled in mock response)
    expect(await within(hub).findByLabelText('Quiet hours start')).toBeInTheDocument()
    expect(within(hub).getByLabelText('Quiet hours end')).toBeInTheDocument()

    // Save fails -> role="alert" error shown, NO false "Saved" pill
    const saveBtn = within(hub).getByTestId('pulse-save-identity-button')
    expect(saveBtn).not.toBeDisabled()
    await user.click(saveBtn)

    expect(await within(hub).findByRole('alert')).toHaveTextContent(
      'Could not save Pulse changes. Please try again.',
    )
    expect(within(hub).queryByTestId('pulse-saved-notice')).toBeNull()
    unmount()

    // Case B: /v1/pulses returns empty -> primaryPulse is null -> save disabled, unavailable notice shown, never false Saved
    const emptyPulseFetch = vi.fn<typeof fetch>(() =>
      Promise.resolve(
        new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    )
    const emptyClient = new ApiClient({
      fetchImpl: emptyPulseFetch,
      csrfToken: 'test-csrf',
      maxAttempts: 1,
      createIdempotencyKey: () => 'test-key',
    })

    render(
      <MemoryRouter initialEntries={['/settings/pulse-voice']}>
        <I18nProvider initialLocale="en">
          <ThemeProvider>
            <SessionContext.Provider value={makeSession()}>
              <UserPreferencesProvider client={emptyClient}>
                <UnifiedSettingsCenter mode="modal" initialHub="pulse-voice" client={emptyClient} />
              </UserPreferencesProvider>
            </SessionContext.Provider>
          </ThemeProvider>
        </I18nProvider>
      </MemoryRouter>,
    )

    const emptyHub = screen.getByTestId('settings-hub-pulse-voice')
    expect(await within(emptyHub).findByTestId('pulse-unavailable-notice')).toHaveTextContent(
      'Pulse profile is not loaded yet.',
    )
    expect(within(emptyHub).getByTestId('pulse-save-identity-button')).toBeDisabled()
    await user.click(within(emptyHub).getByTestId('pulse-activity-pace-intensive'))
    expect(within(emptyHub).getByRole('alert')).toHaveTextContent(
      'Pulse profile is not loaded yet.',
    )
    expect(within(emptyHub).queryByTestId('pulse-saved-notice')).toBeNull()
  })

  it('redirects legacy /settings/skills/:skillId to ?skill= and opens skill detail in SkillsPage', async () => {
    const getSkill = vi.fn(async (id: string) => ({
      id,
      name: 'My Deep-Linked Skill',
      description: 'Loaded from ?skill= query param',
      version: '1.0.0',
      source: 'user',
      tags: [],
      available: true,
      enabled: true,
      instructions: '# My Deep-Linked Skill',
      versions: ['1.0.0'],
      agents: [],
      created_at: null,
      updated_at: null,
    }))

    const skillsClient = {
      list: vi.fn(async () => ({ items: [], next_cursor: null })),
      get: getSkill,
      listSkillAgents: vi.fn(async () => []),
      create: vi.fn(),
      update: vi.fn(),
      removeVersion: vi.fn(),
      setAgentSkillMode: vi.fn(),
      listProposals: vi.fn(async () => ({ items: [] })),
    } as unknown as SkillsClient

    render(
      <MemoryRouter initialEntries={['/settings/skills/my-skill']}>
        <Routes>
          <Route
            path="/settings/skills/:skillId"
            element={<LegacySettingsRedirect hub="capabilities" anchor="skills" skillParam />}
          />
          <Route
            path="/settings/capabilities"
            element={
              <>
                <LocationProbe />
                <SkillsPage client={skillsClient} embedded />
              </>
            }
          />
        </Routes>
      </MemoryRouter>,
    )

    expect(screen.getByTestId('location-probe')).toHaveTextContent(
      '/settings/capabilities?skill=my-skill#skills',
    )
    expect(await screen.findByText('My Deep-Linked Skill')).toBeInTheDocument()
    expect(getSkill).toHaveBeenCalledWith('my-skill', expect.any(AbortSignal))
  })
})
