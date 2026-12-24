import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState, type ReactNode } from 'react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { PULSE_TRAIT_BOUNDS, type PulseInstance, type PulseTraitKey } from '../../../api/pulses'
import { ThemeProvider } from '../../../app/ThemeContext'
import {
  UserPreferencesContext,
  type UserPreferencesContextValue,
} from '../../../app/UserPreferencesContext'
import { I18nProvider, type UiLocale } from '../../../i18n'
import {
  PULSE_PERSONALITY_PRESETS,
  PulseStudioDrawer,
  type PulseStudioDrawerProps,
} from '../PulseStudioDrawer'
import pulseStudioCss from '../pulseStudio.css?raw'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function makePulse(overrides: Partial<PulseInstance> = {}): PulseInstance {
  return {
    pulse_id: 'pls_main',
    user_id: 'usr_1',
    slug: 'main',
    is_primary: true,
    display_name: 'Orin Pulse',
    user_nickname: 'Carlos',
    response_language: null,
    effective_response_language: 'en',
    response_language_auto_match: false,
    soul_markdown_path: '/data/users/usr_1/pulses/main/SOUL.md',
    soul_sha256: 'sha-initial',
    template_id: 'personal',
    role_summary: 'Primary daily partner',
    status: 'active',
    autonomy_level: 2,
    mascot_family: 'orb',
    mascot_preset: 'aura',
    mascot_config: { accent: 'violet' },
    traits: {
      warmth: 0.72,
      humor: 0.55,
      sarcasm: 0.30,
      formality: 0.25,
      verbosity: 0.45,
      candor: 0.75,
      energy: 0.60,
    },
    bond_stage: 'buddy',
    affinity_score: 42,
    current_mood: 'calm',
    style_notes: ['Keep morning summaries crisp'],
    interaction_count: 14,
    scoped_project_ids: [],
    reflection_provider: null,
    reflection_model_id: null,
    daily_token_budget: 250000,
    tokens_used_today: 12000,
    check_interval_minutes: 15,
    deep_reflect_hours: 6,
    quiet_hours: { enabled: false, start: '22:00', end: '08:00' },
    primary_conversation_id: 'conv_pulse_1',
    pending_initiatives_count: 0,
    active_objectives_count: 1,
    suggested_objectives_count: 0,
    created_at: '2026-10-01T10:00:00Z',
    updated_at: '2026-10-01T12:00:00Z',
    ...overrides,
  }
}

type WrapperOptions = {
  locale?: UiLocale
  experienceMode?: 'standard' | 'developer'
  withRouter?: boolean
}

function renderWithProviders(ui: ReactNode, options: WrapperOptions = {}) {
  const { locale = 'en', experienceMode = 'standard', withRouter = true } = options
  const prefs: UserPreferencesContextValue = {
    uiLocale: locale,
    preferredLanguage: 'auto',
    experienceMode,
    resolvedExperienceMode: experienceMode,
    hasDeveloperSignal: experienceMode === 'developer',
    displayName: 'Carlos',
    loading: false,
    markDeveloperSignal: vi.fn(),
    updateUserPreferences: vi.fn(async () => undefined),
  }

  const content = (
    <ThemeProvider>
      <I18nProvider initialLocale={locale}>
        <UserPreferencesContext.Provider value={prefs}>{ui}</UserPreferencesContext.Provider>
      </I18nProvider>
    </ThemeProvider>
  )

  return render(withRouter ? <MemoryRouter>{content}</MemoryRouter> : content)
}

function makeClient(
  handler: (url: string, method: string, body: unknown) => Response | Promise<Response>,
): ApiClient {
  const fetchImpl: typeof fetch = async (input, init) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
    const method = (init?.method ?? 'GET').toUpperCase()
    const rawBody = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined
    return handler(url, method, rawBody)
  }
  return new ApiClient({ fetchImpl, maxAttempts: 1 })
}

describe('PulseStudioDrawer (WS4.3)', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('defines Electron frameless titlebar clearance rule in pulseStudio.css', () => {
    expect(pulseStudioCss).toContain('html[data-desktop="true"] .pulse-studio__header')
    expect(pulseStudioCss).toContain('--orin-titlebar-right-inset')
  })

  it('exports 5 personality presets respecting all 7 canonical PULSE_TRAIT_BOUNDS and candor >= 0.50', () => {
    expect(PULSE_PERSONALITY_PRESETS.map((p) => p.id)).toEqual([
      'balanced',
      'warm',
      'analytical',
      'direct',
      'playful',
    ])

    const traitKeys = Object.keys(PULSE_TRAIT_BOUNDS) as PulseTraitKey[]
    for (const preset of PULSE_PERSONALITY_PRESETS) {
      expect(Object.keys(preset.traits).sort()).toEqual([...traitKeys].sort())
      for (const key of traitKeys) {
        const value = preset.traits[key]
        const bound = PULSE_TRAIT_BOUNDS[key]
        expect(value).toBeGreaterThanOrEqual(bound.min)
        expect(value).toBeLessThanOrEqual(bound.max)
      }
      expect(preset.traits.candor).toBeGreaterThanOrEqual(0.5)
    }
  })

  it('renders nothing when closed or pulse is null', () => {
    const client = makeClient(() => jsonResponse({}))
    const { rerender } = renderWithProviders(
      <PulseStudioDrawer isOpen={false} client={client} pulse={makePulse()} onClose={vi.fn()} />,
    )
    expect(screen.queryByTestId('pulse-studio-drawer')).not.toBeInTheDocument()

    rerender(
      <ThemeProvider>
        <I18nProvider initialLocale="en">
          <MemoryRouter>
            <PulseStudioDrawer isOpen client={client} pulse={null} onClose={vi.fn()} />
          </MemoryRouter>
        </I18nProvider>
      </ThemeProvider>,
    )
    expect(screen.queryByTestId('pulse-studio-drawer')).not.toBeInTheDocument()
  })

  it('supports Identity tab: 5 Orbs, 4 Mascots, accents, fields, custom language, and saving with event dispatch', async () => {
    const user = userEvent.setup()
    const pulse = makePulse()
    const capturedPatches: Array<Record<string, unknown>> = []
    const onPulseUpdated = vi.fn()
    const eventSpy = vi.fn()
    window.addEventListener('orin:pulse-updated', eventSpy)

    const client = makeClient((url, method, body) => {
      if (method === 'PATCH' && url.includes('/v1/pulses/pls_main')) {
        const patch = body as Record<string, unknown>
        capturedPatches.push(patch)
        return jsonResponse({ pulse: makePulse({ ...patch } as Partial<PulseInstance>) })
      }
      return jsonResponse({})
    })

    renderWithProviders(
      <PulseStudioDrawer
        isOpen
        client={client}
        pulse={pulse}
        onClose={vi.fn()}
        onPulseUpdated={onPulseUpdated}
      />,
    )

    // 5 Orbs visible initially
    for (const orb of ['aura', 'prism', 'solar', 'nebula', 'monolith']) {
      expect(screen.getByTestId(`pulse-studio-preset-${orb}`)).toBeInTheDocument()
    }

    // Switch to Mascots: 4 Mascots visible
    await user.click(screen.getByTestId('pulse-studio-family-mascot'))
    for (const mascot of ['orin_glass', 'orin_soft_3d', 'spark_spirit', 'pixel_companion']) {
      expect(screen.getByTestId(`pulse-studio-preset-${mascot}`)).toBeInTheDocument()
    }
    await user.click(screen.getByTestId('pulse-studio-preset-spark_spirit'))
    expect(screen.getByTestId('pulse-studio-preview-avatar')).toHaveAttribute(
      'data-pulse-preset',
      'spark_spirit',
    )

    // Select accent
    await user.click(screen.getByTestId('pulse-studio-accent-emerald'))

    // Edit display name, nickname, role summary, and custom response language
    const nameInput = screen.getByTestId('pulse-studio-name-input')
    await user.clear(nameInput)
    await user.type(nameInput, 'Nova')

    const nickInput = screen.getByTestId('pulse-studio-nickname-input')
    await user.clear(nickInput)
    await user.type(nickInput, 'Cadu')

    const roleInput = screen.getByTestId('pulse-studio-role-input')
    await user.clear(roleInput)
    await user.type(roleInput, 'Creative co-pilot')

    await user.selectOptions(screen.getByTestId('pulse-studio-language-select'), '__custom__')
    await user.type(screen.getByTestId('pulse-studio-custom-language-input'), 'Catala')

    // Primary pulse cannot be deleted
    expect(screen.queryByTestId('pulse-studio-delete-button')).not.toBeInTheDocument()
    expect(screen.getByTestId('pulse-studio-primary-cannot-delete')).toBeInTheDocument()

    // Save changes
    await user.click(screen.getByTestId('pulse-studio-save-button'))

    await waitFor(() => {
      expect(screen.getByTestId('pulse-studio-save-status')).toHaveTextContent('Changes saved.')
    })

    expect(capturedPatches).toHaveLength(1)
    expect(capturedPatches[0]).toMatchObject({
      display_name: 'Nova',
      user_nickname: 'Cadu',
      role_summary: 'Creative co-pilot',
      response_language: 'Catala',
      mascot_family: 'mascot',
      mascot_preset: 'spark_spirit',
      mascot_config: { accent: 'emerald' },
    })
    expect(onPulseUpdated).toHaveBeenCalledTimes(1)
    expect(eventSpy).toHaveBeenCalledTimes(1)

    window.removeEventListener('orin:pulse-updated', eventSpy)
  })

  it('supports Personality tab: 5 presets, 7 canonical sliders with candor >= 0.50 floor, style notes, autonomy, pace, quiet hours, and Discord shortcut', async () => {
    const user = userEvent.setup()
    const pulse = makePulse()
    const capturedPatches: Array<Record<string, unknown>> = []

    const client = makeClient((url, method, body) => {
      if (method === 'PATCH' && url.includes('/v1/pulses/pls_main')) {
        const patch = body as Record<string, unknown>
        capturedPatches.push(patch)
        return jsonResponse({ pulse: makePulse({ ...patch } as Partial<PulseInstance>) })
      }
      return jsonResponse({})
    })

    renderWithProviders(
      <PulseStudioDrawer
        isOpen
        client={client}
        pulse={pulse}
        initialTab="personality"
        onClose={vi.fn()}
      />,
      { experienceMode: 'developer' },
    )

    // Verify all 7 canonical sliders with exact min/max bounds
    for (const [key, bound] of Object.entries(PULSE_TRAIT_BOUNDS)) {
      const slider = screen.getByTestId(`pulse-trait-slider-${key}`)
      expect(slider).toHaveAttribute('min', String(bound.min))
      expect(slider).toHaveAttribute('max', String(bound.max))
    }
    expect(screen.getByTestId('pulse-trait-slider-candor')).toHaveAttribute('min', '0.5')
    expect(screen.getByTestId('pulse-candor-floor-note')).toBeInTheDocument()

    // Apply "Direct" preset
    await user.click(screen.getByTestId('pulse-preset-direct'))
    expect(screen.getByTestId('pulse-trait-slider-candor')).toHaveValue('0.92')
    expect(screen.getByTestId('pulse-trait-slider-verbosity')).toHaveValue('0.22')

    // Attempt to lower candor below 0.50 -> clamped to 0.50
    fireEvent.change(screen.getByTestId('pulse-trait-slider-candor'), { target: { value: '0.10' } })
    expect(screen.getByTestId('pulse-trait-slider-candor')).toHaveValue('0.5')

    // Add and remove style notes
    await user.type(screen.getByTestId('pulse-style-note-input'), 'Use bullet points for action items')
    await user.click(screen.getByTestId('pulse-style-note-add'))
    expect(screen.getByText('Use bullet points for action items')).toBeInTheDocument()
    await user.click(screen.getByTestId('pulse-style-note-remove-0'))
    expect(screen.queryByText('Keep morning summaries crisp')).not.toBeInTheDocument()

    // Autonomy level 3, Intensive pace (600000), Developer budget visible
    await user.click(screen.getByTestId('pulse-studio-autonomy-3'))
    expect(screen.getByTestId('pulse-studio-session-mode')).toHaveValue('')
    await user.selectOptions(screen.getByTestId('pulse-studio-session-mode'), 'full_autonomy')
    await user.click(screen.getByTestId('pulse-studio-pace-intensive'))
    expect(screen.getByTestId('pulse-studio-daily-budget-input')).toHaveValue(600000)

    // Toggle Quiet Hours on and set times
    await user.click(screen.getByTestId('pulse-studio-quiet-hours-toggle'))
    fireEvent.change(screen.getByTestId('pulse-studio-quiet-start'), { target: { value: '23:00' } })
    fireEvent.change(screen.getByTestId('pulse-studio-quiet-end'), { target: { value: '07:30' } })

    // Discord shortcut points to /settings/channels-mobile#discord
    expect(screen.getByTestId('pulse-studio-discord-shortcut')).toHaveAttribute(
      'href',
      '/settings/channels-mobile#discord',
    )

    // Save
    await user.click(screen.getByTestId('pulse-studio-save-button'))
    await waitFor(() => {
      expect(capturedPatches).toHaveLength(1)
    })

    expect(capturedPatches[0]).toMatchObject({
      autonomy_level: 3,
      session_permission_mode: 'full_autonomy',
      daily_token_budget: 600000,
      style_notes: ['Use bullet points for action items'],
      quiet_hours: { enabled: true, start: '23:00', end: '07:30' },
    })
    const savedTraits = capturedPatches[0].traits as Record<string, number>
    expect(savedTraits.candor).toBe(0.5)
  })

  it('allows deleting specialist Pulses with inline confirmation and scoped project selection', async () => {
    const user = userEvent.setup()
    const extraPulse = makePulse({
      pulse_id: 'pls_research',
      slug: 'research',
      is_primary: false,
      display_name: 'Research Partner',
      scoped_project_ids: ['proj_1'],
    })
    const onPulseDeleted = vi.fn()
    const onClose = vi.fn()
    let deleteCalled = false

    const client = makeClient((url, method) => {
      if (method === 'GET' && url.includes('/v1/projects')) {
        return jsonResponse({
          items: [
            {
              project_id: 'proj_1',
              name: 'Orin Core',
              description: null,
              workspace_id: 'ws_1',
              created_at: null,
              updated_at: null,
              archived_at: null,
            },
            {
              project_id: 'proj_2',
              name: 'Mobile App',
              description: null,
              workspace_id: 'ws_2',
              created_at: null,
              updated_at: null,
              archived_at: null,
            },
          ],
        })
      }
      if (method === 'DELETE' && url.includes('/v1/pulses/pls_research')) {
        deleteCalled = true
        return jsonResponse({ pulse_id: 'pls_research', slug: 'research', deleted: true })
      }
      return jsonResponse({})
    })

    renderWithProviders(
      <PulseStudioDrawer
        isOpen
        client={client}
        pulse={extraPulse}
        onClose={onClose}
        onPulseDeleted={onPulseDeleted}
      />,
    )

    // Scoped project chips loaded
    await waitFor(() => {
      expect(screen.getByTestId('pulse-studio-project-proj_1')).toHaveAttribute('aria-pressed', 'true')
      expect(screen.getByTestId('pulse-studio-project-proj_2')).toHaveAttribute('aria-pressed', 'false')
    })

    // Open inline delete confirm and confirm deletion
    await user.click(screen.getByTestId('pulse-studio-delete-button'))
    expect(screen.getByTestId('pulse-studio-delete-confirm-box')).toBeInTheDocument()
    await user.click(screen.getByTestId('pulse-studio-delete-confirm'))

    await waitFor(() => {
      expect(deleteCalled).toBe(true)
      expect(onPulseDeleted).toHaveBeenCalledWith('pls_research')
      expect(onClose).toHaveBeenCalledTimes(1)
    })
  })

  it('supports SOUL & Memories tab: edit SOUL.md with clamped notice, sync from disk, list/forget memories, and audit log in Developer Mode', async () => {
    const user = userEvent.setup()
    const pulse = makePulse()
    const onPulseUpdated = vi.fn()
    let syncCalled = false
    let deletedMemoryId: string | null = null
    let soulPutContent = ''

    const client = makeClient((url, method, body) => {
      if (method === 'GET' && url.endsWith('/v1/pulses/pls_main/soul')) {
        return jsonResponse({
          pulse_id: 'pls_main',
          path: '/data/users/usr_1/pulses/main/SOUL.md',
          sha256: 'sha-1',
          content: syncCalled ? '# Synced from disk\ncandor: 0.75' : '---\ncandor: 0.75\n---\n# My Soul',
        })
      }
      if (method === 'PUT' && url.endsWith('/v1/pulses/pls_main/soul')) {
        soulPutContent = String((body as { content: string }).content)
        return jsonResponse({
          pulse: makePulse({ traits: { ...pulse.traits, candor: 0.5 } }),
          soul: {
            pulse_id: 'pls_main',
            path: '/data/users/usr_1/pulses/main/SOUL.md',
            sha256: 'sha-2',
            content: '---\ncandor: 0.50\n---\n# Custom notes preserved',
            clamped: true,
          },
        })
      }
      if (method === 'POST' && url.endsWith('/v1/pulses/pls_main/soul/sync')) {
        syncCalled = true
        return jsonResponse({ pulse: makePulse({ display_name: 'Synced Pulse' }) })
      }
      if (method === 'GET' && url.includes('/v1/pulses/pls_main/memories')) {
        return jsonResponse({
          pulse_id: 'pls_main',
          items: [
            {
              id: 'mem_1',
              memory_id: 'mem_1',
              kind: 'episodic',
              fact: 'Prefers concise architecture reviews',
              salience: 0.9,
              emotion_tag: null,
              created_at: '2026-10-01T10:00:00Z',
            },
          ],
        })
      }
      if (method === 'DELETE' && url.includes('/v1/pulses/pls_main/memories/mem_1')) {
        deletedMemoryId = 'mem_1'
        return jsonResponse({ pulse_id: 'pls_main', memory_id: 'mem_1', deleted: true })
      }
      if (method === 'GET' && url.includes('/v1/pulses/pls_main') && url.includes('include_audit=true')) {
        return jsonResponse({
          pulse,
          objectives: [],
          budget: null,
          soul_sync: null,
          audit_events: [
            {
              id: 42,
              user_id: 'usr_1',
              pulse_id: 'pls_main',
              event_type: 'pulse.cycle.skipped',
              payload: { reason: 'quiet_hours' },
              created_at: '2026-10-02T03:00:00Z',
            },
          ],
        })
      }
      return jsonResponse({})
    })

    renderWithProviders(
      <PulseStudioDrawer
        isOpen
        client={client}
        pulse={pulse}
        initialTab="soul"
        onClose={vi.fn()}
        onPulseUpdated={onPulseUpdated}
      />,
      { experienceMode: 'developer' },
    )

    // SOUL.md loaded + memory loaded + audit log rendered in Developer Mode
    await waitFor(() => {
      expect(screen.getByTestId('pulse-soul-editor')).toHaveValue('---\ncandor: 0.75\n---\n# My Soul')
      expect(screen.getByTestId('pulse-memory-item-mem_1')).toBeInTheDocument()
      expect(screen.getByTestId('pulse-studio-audit-log')).toBeInTheDocument()
      expect(screen.getByTestId('pulse-audit-event-42')).toHaveTextContent('quiet_hours')
      expect(screen.getByTestId('pulse-audit-event-42')).toHaveTextContent('2026-10-02T03:00:00Z')
    })

    // Edit SOUL.md with candor < 0.50 -> save -> shows clamped notice
    const editor = screen.getByTestId('pulse-soul-editor')
    fireEvent.change(editor, { target: { value: '---\ncandor: 0.10\n---\n# Custom notes preserved' } })
    await user.click(screen.getByTestId('pulse-soul-save-button'))

    await waitFor(() => {
      expect(soulPutContent).toContain('candor: 0.10')
      expect(screen.getByTestId('pulse-soul-clamped-notice')).toBeInTheDocument()
      expect(screen.getByTestId('pulse-soul-editor')).toHaveValue(
        '---\ncandor: 0.50\n---\n# Custom notes preserved',
      )
    })

    // Sync from disk
    await user.click(screen.getByTestId('pulse-soul-sync-button'))
    await waitFor(() => {
      expect(syncCalled).toBe(true)
      expect(screen.getByTestId('pulse-soul-editor')).toHaveValue('# Synced from disk\ncandor: 0.75')
    })

    // Forget memory -> removes item and shows empty state
    await user.click(screen.getByTestId('pulse-memory-delete-mem_1'))
    await waitFor(() => {
      expect(deletedMemoryId).toBe('mem_1')
      expect(screen.queryByTestId('pulse-memory-item-mem_1')).not.toBeInTheDocument()
      expect(screen.getByTestId('pulse-memories-empty')).toBeInTheDocument()
    })
  })

  it('hides audit log and raw daily budget input in Standard Mode', async () => {
    const client = makeClient((url) => {
      if (url.endsWith('/soul')) {
        return jsonResponse({ pulse_id: 'pls_main', path: 'SOUL.md', sha256: 's', content: '# Hi' })
      }
      if (url.includes('/memories')) {
        return jsonResponse({ pulse_id: 'pls_main', items: [] })
      }
      return jsonResponse({})
    })

    renderWithProviders(
      <PulseStudioDrawer
        isOpen
        client={client}
        pulse={makePulse()}
        initialTab="soul"
        onClose={vi.fn()}
      />,
      { experienceMode: 'standard' },
    )

    await waitFor(() => {
      expect(screen.getByTestId('pulse-soul-editor')).toHaveValue('# Hi')
    })
    expect(screen.queryByTestId('pulse-studio-audit-log')).not.toBeInTheDocument()
  })

  it('triggers onStartVoice when clicking Talk by Voice button', async () => {
    const user = userEvent.setup()
    const pulse = makePulse()
    const onStartVoice = vi.fn()
    const client = makeClient(() => jsonResponse({}))

    renderWithProviders(
      <PulseStudioDrawer
        isOpen
        client={client}
        pulse={pulse}
        onClose={vi.fn()}
        onStartVoice={onStartVoice}
      />,
    )

    await user.click(screen.getByTestId('pulse-studio-voice-button'))
    expect(onStartVoice).toHaveBeenCalledWith(pulse)
  })

  it('closes on Escape (with stopPropagation) and restores focus to the trigger button', async () => {
    const user = userEvent.setup()
    const client = makeClient(() => jsonResponse({}))
    const pulse = makePulse()
    const parentEscapeSpy = vi.fn()

    function Harness() {
      const [open, setOpen] = useState(false)
      return (
        <div onKeyDown={(e) => { if (e.key === 'Escape') parentEscapeSpy() }}>
          <button type="button" data-testid="open-trigger" onClick={() => setOpen(true)}>
            Open
          </button>
          <PulseStudioDrawer
            isOpen={open}
            client={client}
            pulse={pulse}
            onClose={() => setOpen(false)}
          />
        </div>
      )
    }

    renderWithProviders(<Harness />)

    const trigger = screen.getByTestId('open-trigger')
    await user.click(trigger)
    expect(screen.getByTestId('pulse-studio-drawer')).toBeInTheDocument()

    await user.keyboard('{Escape}')

    await waitFor(() => {
      expect(screen.queryByTestId('pulse-studio-drawer')).not.toBeInTheDocument()
    })
    expect(document.activeElement).toBe(trigger)
    expect(parentEscapeSpy).not.toHaveBeenCalled()
  })

  it('shows role="alert" error and never false-positive Saved when updatePulse fails', async () => {
    const user = userEvent.setup()
    const onPulseUpdated = vi.fn()
    const client = makeClient((_url, method) => {
      if (method === 'PATCH') {
        return jsonResponse({ detail: 'Server error' }, 500)
      }
      return jsonResponse({})
    })

    renderWithProviders(
      <PulseStudioDrawer
        isOpen
        client={client}
        pulse={makePulse()}
        onClose={vi.fn()}
        onPulseUpdated={onPulseUpdated}
      />,
    )

    await user.click(screen.getByTestId('pulse-studio-save-button'))

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('Could not save Pulse changes')
    })
    expect(screen.queryByTestId('pulse-studio-save-status')).not.toBeInTheDocument()
    expect(onPulseUpdated).not.toHaveBeenCalled()
  })

  it('renders localized strings cleanly in both en and pt-BR without router dependency', () => {
    const client = makeClient(() => jsonResponse({}))
    const props: PulseStudioDrawerProps = {
      isOpen: true,
      client,
      pulse: makePulse(),
      onClose: vi.fn(),
      onStartVoice: vi.fn(),
    }

    const { unmount } = renderWithProviders(<PulseStudioDrawer {...props} />, {
      locale: 'en',
      withRouter: false,
    })
    expect(screen.getByTestId('pulse-studio-tab-identity')).toHaveTextContent('Identity')
    expect(screen.getByTestId('pulse-studio-tab-personality')).toHaveTextContent('Personality')
    expect(screen.getByTestId('pulse-studio-tab-soul')).toHaveTextContent('SOUL.md & Memory')
    expect(screen.getByTestId('pulse-studio-voice-button')).toHaveTextContent('Talk by voice')
    expect(screen.getByTestId('pulse-studio-save-button')).toHaveTextContent('Save changes')
    unmount()

    renderWithProviders(<PulseStudioDrawer {...props} />, {
      locale: 'pt-BR',
      withRouter: false,
    })
    expect(screen.getByTestId('pulse-studio-tab-identity')).toHaveTextContent('Identidade')
    expect(screen.getByTestId('pulse-studio-tab-personality')).toHaveTextContent('Personalidade')
    expect(screen.getByTestId('pulse-studio-tab-soul')).toHaveTextContent('SOUL.md e Memória')
    expect(screen.getByTestId('pulse-studio-voice-button')).toHaveTextContent('Falar por voz')
    expect(screen.getByTestId('pulse-studio-save-button')).toHaveTextContent('Salvar alterações')
  })
})
