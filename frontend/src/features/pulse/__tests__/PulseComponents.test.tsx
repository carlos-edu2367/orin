import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { ApiClient } from '../../../api/client'
import { ApiError } from '../../../api/errors'
import type {
  PulseInitiative,
  PulseInstance,
  PulseObjective,
  PulseTemplate,
} from '../../../api/pulses'
import {
  UserPreferencesContext,
  type ResolvedExperienceMode,
  type UserPreferencesContextValue,
} from '../../../app/UserPreferencesContext'
import { I18nProvider, type UiLocale } from '../../../i18n'
import { CreatePulseModal } from '../CreatePulseModal'
import { PulseHeroBanner } from '../PulseHeroBanner'
import { PulseInitiativeCard } from '../PulseInitiativeCard'
import { PulseInitiativeFeed, filterPulseInitiatives } from '../PulseInitiativeFeed'
import { PulseLiveProvider, usePulseLive } from '../PulseLiveContext'
import { PulseObjectivesPanel } from '../PulseObjectivesPanel'
import { PulseSelectorBar } from '../PulseSelectorBar'
import {
  derivePulseSemanticState,
  emitPulseUpdatedEvent,
  openPulseConversation,
  pulseAvatarLayoutId,
} from '../pulseNavigation'

function makePulse(overrides: Partial<PulseInstance> = {}): PulseInstance {
  return {
    pulse_id: 'pulse-1',
    user_id: 'user-1',
    slug: 'primary',
    is_primary: true,
    display_name: 'Orin Pulse',
    user_nickname: 'Carlos',
    response_language: null,
    template_id: null,
    role_summary: 'Watches over your goals and daily rhythm.',
    status: 'active',
    autonomy_level: 2,
    mascot_family: 'orb',
    mascot_preset: 'aura',
    mascot_config: {},
    traits: {
      warmth: 0.72,
      humor: 0.55,
      sarcasm: 0.3,
      formality: 0.25,
      verbosity: 0.45,
      candor: 0.75,
      energy: 0.6,
    },
    bond_stage: 'buddy',
    affinity_score: 0.6,
    current_mood: 'calm',
    style_notes: [],
    interaction_count: 10,
    scoped_project_ids: ['proj-1', 'proj-2'],
    reflection_provider: null,
    reflection_model_id: null,
    daily_token_budget: 50000,
    tokens_used_today: 12400,
    check_interval_minutes: 30,
    deep_reflect_hours: 6,
    quiet_hours: null,
    primary_conversation_id: 'conv-pulse-1',
    pending_initiatives_count: 2,
    active_objectives_count: 3,
    suggested_objectives_count: 1,
    created_at: '2026-10-01T10:00:00Z',
    updated_at: '2026-10-01T10:00:00Z',
    ...overrides,
  }
}

function makeInitiative(overrides: Partial<PulseInitiative> = {}): PulseInitiative {
  return {
    initiative_id: 'init-1',
    user_id: 'user-1',
    pulse_id: 'pulse-1',
    objective_id: 'obj-1',
    project_id: 'proj-1',
    kind: 'proposal',
    state: 'awaiting_approval',
    urgency: 'immediate',
    title: 'Fix login retry race condition',
    summary_markdown: 'Found a **flaky retry** in auth handler.',
    why_now: 'Three failed checkouts happened in the last hour.',
    dedupe_key: 'k-1',
    scores: { value: 0.9 },
    composite_score: 0.9,
    orchestrated_conversation_id: null,
    worktree_branch: null,
    agents_involved: ['reviewer', 'debugger'],
    topic_tags: ['auth'],
    tokens_spent: 840,
    tainted: false,
    actions_schema: [],
    resolved_via: null,
    resolved_at: null,
    snoozed_until: null,
    created_at: '2026-10-01T10:00:00Z',
    updated_at: '2026-10-01T10:00:00Z',
    ...overrides,
  }
}

function makeObjective(overrides: Partial<PulseObjective> = {}): PulseObjective {
  return {
    objective_id: 'obj-1',
    user_id: 'user-1',
    pulse_id: 'pulse-1',
    project_id: null,
    title: 'Keep access complaints under 2.5%',
    description: 'Monitor login failures every morning.',
    source_kind: 'user',
    status: 'active',
    priority: 'high',
    horizon: 'mid_term',
    autonomy_override: null,
    freshness_score: 0.9,
    target_date: '2026-12-31T00:00:00Z',
    created_at: '2026-10-01T10:00:00Z',
    updated_at: '2026-10-01T10:00:00Z',
    ...overrides,
  }
}

function makeTemplate(overrides: Partial<PulseTemplate> = {}): PulseTemplate {
  return {
    template_id: 'research_partner',
    display_name_default: 'Research Partner',
    role_summary: 'Tracks papers, competitors, and weekly insights.',
    mascot_family: 'orb',
    mascot_preset: 'nebula',
    mascot_config: {},
    daily_token_budget: 40000,
    autonomy_level: 2,
    traits: { candor: 0.8 },
    default_collectors: [],
    check_interval_minutes: 60,
    deep_reflect_hours: 12,
    ...overrides,
  }
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function renderWithProviders(
  ui: ReactNode,
  options?: { locale?: UiLocale; experienceMode?: ResolvedExperienceMode },
) {
  const locale = options?.locale ?? 'en'
  const resolvedExperienceMode = options?.experienceMode ?? 'standard'
  const prefsValue: UserPreferencesContextValue = {
    uiLocale: locale,
    preferredLanguage: 'auto',
    experienceMode: resolvedExperienceMode,
    resolvedExperienceMode,
    hasDeveloperSignal: resolvedExperienceMode === 'developer',
    displayName: 'Carlos',
    loading: false,
    markDeveloperSignal: vi.fn(),
    updateUserPreferences: vi.fn(async () => undefined),
  }

  return render(
    <I18nProvider initialLocale={locale}>
      <UserPreferencesContext.Provider value={prefsValue}>
        {ui}
      </UserPreferencesContext.Provider>
    </I18nProvider>,
  )
}

beforeEach(() => {
  window.localStorage.clear()
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

describe('pulseNavigation helpers', () => {
  it('derives layout ids and semantic states accurately', () => {
    expect(pulseAvatarLayoutId('pulse-42')).toBe('orin-pulse-avatar:pulse-42')
    expect(pulseAvatarLayoutId(null)).toBe('orin-pulse-avatar:primary')

    expect(derivePulseSemanticState(null)).toBe('idle')
    expect(derivePulseSemanticState(makePulse({ status: 'paused', pending_initiatives_count: 4 }))).toBe('paused')
    expect(derivePulseSemanticState(makePulse({ status: 'sleeping', pending_initiatives_count: 1 }))).toBe('paused')
    expect(derivePulseSemanticState(makePulse({ status: 'active', pending_initiatives_count: 2 }))).toBe('needs_approval')
    expect(derivePulseSemanticState(makePulse({ status: 'active', pending_initiatives_count: 0 }))).toBe('idle')
  })

  it('opens a Pulse conversation with prefill/liveVoice state and falls back to friend conversation when /v1/pulses fails', async () => {
    const navigate = vi.fn()
    const fetchMock = vi.fn(async (input: Parameters<typeof fetch>[0]) => {
      const url = String(input)
      if (url.endsWith('/v1/pulses')) {
        return jsonResponse({ items: [makePulse({ pulse_id: 'pulse-primary', is_primary: true })] })
      }
      if (url.endsWith('/v1/pulses/pulse-primary/conversation/ensure')) {
        return jsonResponse({
          conversation_id: 'conv-p-1',
          conversation: { conversation_id: 'conv-p-1', title: 'Orin Pulse', mode: 'pulse' },
          pulse: makePulse({ pulse_id: 'pulse-primary' }),
        })
      }
      return jsonResponse({}, 404)
    })

    const client = new ApiClient({ fetchImpl: fetchMock as typeof fetch })
    const cid = await openPulseConversation(client, navigate, {
      liveVoice: true,
      initialUtterance: 'Hey Pulse',
      prefill: 'Let us talk about this.',
    })

    expect(cid).toBe('conv-p-1')
    expect(navigate).toHaveBeenCalledWith('/chats/conv-p-1', {
      state: {
        openLiveVoice: true,
        initialLiveUtterance: 'Hey Pulse',
        prefill: 'Let us talk about this.',
      },
    })

    // Fallback path when /v1/pulses fails
    const navigateFallback = vi.fn()
    const failingFetch = vi.fn(async (input: Parameters<typeof fetch>[0]) => {
      const url = String(input)
      if (url.includes('/v1/pulses')) {
        return jsonResponse({ error: { code: 'not_found' } }, 404)
      }
      if (url.endsWith('/v1/conversations/friend/ensure')) {
        return jsonResponse({ conversation_id: 'conv-legacy-friend', title: 'Orin Friend', mode: 'friend' })
      }
      return jsonResponse({}, 404)
    })
    const fallbackClient = new ApiClient({ fetchImpl: failingFetch as typeof fetch })
    const fallbackCid = await openPulseConversation(fallbackClient, navigateFallback, {
      prefill: 'Hello',
    })
    expect(fallbackCid).toBe('conv-legacy-friend')
    expect(navigateFallback).toHaveBeenCalledWith('/chats/conv-legacy-friend', {
      state: {
        openLiveVoice: false,
        prefill: 'Hello',
      },
    })
  })
})

describe('PulseLiveProvider & usePulseLive', () => {
  function Probe() {
    const ctx = usePulseLive()
    return (
      <div>
        <span data-testid="probe-count">{ctx.pulses.length}</span>
        <span data-testid="probe-primary">{ctx.primaryPulse?.pulse_id ?? 'none'}</span>
        <span data-testid="probe-pending">{ctx.totalPendingCount}</span>
        <button
          type="button"
          data-testid="probe-upsert"
          onClick={() =>
            ctx.upsertPulseLocal(
              makePulse({ pulse_id: 'pulse-extra', is_primary: false, pending_initiatives_count: 4 }),
            )
          }
        >
          upsert
        </button>
        <button
          type="button"
          data-testid="probe-remove"
          onClick={() => ctx.removePulseLocal('pulse-extra')}
        >
          remove
        </button>
      </div>
    )
  }

  it('provides safe defaults outside provider and refreshes on orin:pulse-updated', async () => {
    const { unmount } = render(<Probe />)
    expect(screen.getByTestId('probe-count').textContent).toBe('0')
    expect(screen.getByTestId('probe-primary').textContent).toBe('none')
    expect(screen.getByTestId('probe-pending').textContent).toBe('0')
    unmount()

    let callCount = 0
    const fetchMock = vi.fn(async () => {
      callCount += 1
      if (callCount === 1) {
        return jsonResponse({
          items: [
            makePulse({ pulse_id: 'p-1', is_primary: true, pending_initiatives_count: 2 }),
            makePulse({ pulse_id: 'p-2', is_primary: false, pending_initiatives_count: 1 }),
          ],
        })
      }
      return jsonResponse({
        items: [
          makePulse({ pulse_id: 'p-1', is_primary: true, pending_initiatives_count: 5 }),
          makePulse({ pulse_id: 'p-2', is_primary: false, pending_initiatives_count: 2 }),
        ],
      })
    })
    const client = new ApiClient({ fetchImpl: fetchMock as typeof fetch })

    render(
      <PulseLiveProvider client={client}>
        <Probe />
      </PulseLiveProvider>,
    )

    await waitFor(() => {
      expect(screen.getByTestId('probe-count').textContent).toBe('2')
    })
    expect(screen.getByTestId('probe-primary').textContent).toBe('p-1')
    expect(screen.getByTestId('probe-pending').textContent).toBe('3')

    // Optimistic local upsert + remove
    fireEvent.click(screen.getByTestId('probe-upsert'))
    expect(screen.getByTestId('probe-count').textContent).toBe('3')
    expect(screen.getByTestId('probe-pending').textContent).toBe('7')

    fireEvent.click(screen.getByTestId('probe-remove'))
    expect(screen.getByTestId('probe-count').textContent).toBe('2')

    // Debounced refresh via orin:pulse-updated
    act(() => {
      emitPulseUpdatedEvent({ action: 'initiative_created' })
      emitPulseUpdatedEvent({ action: 'initiative_created' })
    })

    await waitFor(() => {
      expect(screen.getByTestId('probe-pending').textContent).toBe('7')
    })
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })
})

describe('PulseSelectorBar', () => {
  it('renders pills with pending badges, handles selection, new pulse, and autonomy changes', () => {
    const onSelectPulse = vi.fn()
    const onNewPulse = vi.fn()
    const onChangeAutonomy = vi.fn()

    const pulses = [
      makePulse({ pulse_id: 'p-1', display_name: 'Primary Pulse', pending_initiatives_count: 3, autonomy_level: 2 }),
      makePulse({ pulse_id: 'p-2', is_primary: false, display_name: 'Research Bot', pending_initiatives_count: 0, autonomy_level: 1 }),
    ]

    renderWithProviders(
      <PulseSelectorBar
        pulses={pulses}
        activePulseId="p-1"
        onSelectPulse={onSelectPulse}
        onNewPulse={onNewPulse}
        onChangeAutonomy={onChangeAutonomy}
      />,
    )

    const pill1 = screen.getByTestId('pulse-selector-pill-p-1')
    const pill2 = screen.getByTestId('pulse-selector-pill-p-2')
    expect(pill1).toHaveAttribute('aria-pressed', 'true')
    expect(pill2).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByTestId('pulse-selector-badge-p-1').textContent).toBe('3')
    expect(screen.queryByTestId('pulse-selector-badge-p-2')).toBeNull()

    fireEvent.click(pill2)
    expect(onSelectPulse).toHaveBeenCalledWith('p-2')

    fireEvent.click(screen.getByTestId('pulse-new-button'))
    expect(onNewPulse).toHaveBeenCalledTimes(1)

    fireEvent.change(screen.getByTestId('pulse-autonomy-select'), { target: { value: '4' } })
    expect(onChangeAutonomy).toHaveBeenCalledWith(4)
  })
})

describe('PulseHeroBanner', () => {
  it('hides token metrics in Standard Mode and reveals them in Developer Mode, with reflect-now state', () => {
    const handlers = {
      onTalkByVoice: vi.fn(),
      onOpenChat: vi.fn(),
      onCheckInNow: vi.fn(),
      onToggleStatus: vi.fn(),
      onCustomize: vi.fn(),
    }

    const pulse = makePulse({
      tokens_used_today: 1200,
      daily_token_budget: 25000,
      scoped_project_ids: ['proj-1'],
    })

    const { unmount } = renderWithProviders(
      <PulseHeroBanner pulse={pulse} {...handlers} />,
      { experienceMode: 'standard' },
    )

    expect(screen.queryByTestId('pulse-hero-dev-metrics')).toBeNull()
    expect(screen.getByTestId('pulse-reflect-now-button')).toHaveTextContent('Check in now')

    fireEvent.click(screen.getByTestId('pulse-hero-voice-button'))
    fireEvent.click(screen.getByTestId('pulse-hero-chat-button'))
    fireEvent.click(screen.getByTestId('pulse-reflect-now-button'))
    fireEvent.click(screen.getByTestId('pulse-toggle-status-button'))
    fireEvent.click(screen.getByTestId('pulse-hero-customize-button'))

    expect(handlers.onTalkByVoice).toHaveBeenCalledTimes(1)
    expect(handlers.onOpenChat).toHaveBeenCalledTimes(1)
    expect(handlers.onCheckInNow).toHaveBeenCalledTimes(1)
    expect(handlers.onToggleStatus).toHaveBeenCalledTimes(1)
    expect(handlers.onCustomize).toHaveBeenCalledTimes(1)

    unmount()

    renderWithProviders(
      <PulseHeroBanner pulse={pulse} isReflecting {...handlers} />,
      { experienceMode: 'developer', locale: 'pt-BR' },
    )

    const devBar = screen.getByTestId('pulse-hero-dev-metrics')
    expect(devBar).toHaveTextContent('1200')
    expect(devBar).toHaveTextContent('25000')
    expect(devBar).toHaveTextContent('1 projeto(s) vinculado(s)')
    expect(screen.getByTestId('pulse-reflect-now-button')).toBeDisabled()
    expect(screen.getByTestId('pulse-reflect-now-button')).toHaveTextContent('Verificando...')
  })
})

describe('PulseInitiativeFeed & PulseInitiativeCard', () => {
  it('filters initiatives, renders taint warning, handles approve/not_relevant/snooze/helpful/openInCode/talkAbout and load more', async () => {
    const onDecide = vi.fn(async () => undefined)
    const onTalkAbout = vi.fn()
    const onOpenInCode = vi.fn()
    const onLoadMore = vi.fn()

    const initiatives: PulseInitiative[] = [
      makeInitiative({
        initiative_id: 'init-pending',
        state: 'awaiting_approval',
        kind: 'code_preparation',
        tainted: true,
        worktree_branch: 'pulse/fix-login',
        orchestrated_conversation_id: 'conv-code-7',
      }),
      makeInitiative({
        initiative_id: 'init-running',
        state: 'running',
        kind: 'investigation',
      }),
      makeInitiative({
        initiative_id: 'init-discovery',
        state: 'approved',
        kind: 'discovery',
      }),
    ]

    renderWithProviders(
      <PulseInitiativeFeed
        initiatives={initiatives}
        nextCursor="cursor-2"
        onLoadMore={onLoadMore}
        onDecide={onDecide}
        onTalkAbout={onTalkAbout}
        onOpenInCode={onOpenInCode}
      />,
      { experienceMode: 'developer' },
    )

    // Default filter is needs_attention
    expect(screen.getByTestId('pulse-initiative-card-init-pending')).toBeInTheDocument()
    expect(screen.queryByTestId('pulse-initiative-card-init-running')).toBeNull()
    expect(screen.getByTestId('initiative-taint-warning')).toBeInTheDocument()
    expect(screen.getByTestId('initiative-worktree-init-pending')).toHaveTextContent('pulse/fix-login')
    expect(screen.getByTestId('initiative-tokens-init-pending')).toHaveTextContent('840 tokens')

    // Approve
    fireEvent.click(screen.getByTestId('initiative-approve-init-pending'))
    await waitFor(() => {
      expect(onDecide).toHaveBeenCalledWith(initiatives[0], {
        decision: 'approve',
        resolved_via: 'web',
      })
    })

    // Not relevant (NEVER not_helpful)
    fireEvent.click(screen.getByTestId('initiative-reject-init-pending'))
    await waitFor(() => {
      expect(onDecide).toHaveBeenCalledWith(initiatives[0], {
        decision: 'reject',
        signal_kind: 'not_relevant',
        resolved_via: 'web',
      })
    })

    // Snooze menu + Escape focus restore + Snooze 240
    const snoozeTrigger = screen.getByTestId('initiative-snooze-init-pending')
    fireEvent.click(snoozeTrigger)
    expect(screen.getByTestId('initiative-snooze-menu-init-pending')).toBeInTheDocument()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByTestId('initiative-snooze-menu-init-pending')).toBeNull()
    expect(document.activeElement).toBe(snoozeTrigger)

    fireEvent.click(snoozeTrigger)
    fireEvent.click(screen.getByTestId('initiative-snooze-240-init-pending'))
    await waitFor(() => {
      expect(onDecide).toHaveBeenCalledWith(initiatives[0], {
        decision: 'snooze',
        snooze_minutes: 240,
        resolved_via: 'web',
      })
    })

    // Helpful, Open in Code, Talk about this
    fireEvent.click(screen.getByTestId('initiative-helpful-init-pending'))
    await waitFor(() => {
      expect(onDecide).toHaveBeenCalledWith(initiatives[0], {
        decision: 'feedback',
        signal_kind: 'helpful',
        resolved_via: 'web',
      })
    })

    fireEvent.click(screen.getByTestId('initiative-open-code-init-pending'))
    expect(onOpenInCode).toHaveBeenCalledWith(initiatives[0])

    fireEvent.click(screen.getByTestId('initiative-talk-init-pending'))
    expect(onTalkAbout).toHaveBeenCalledWith(initiatives[0])

    // Switch filters
    fireEvent.click(screen.getByTestId('pulse-feed-filter-in_progress'))
    expect(screen.getByTestId('pulse-initiative-card-init-running')).toBeInTheDocument()
    await waitFor(() => {
      expect(screen.queryByTestId('pulse-initiative-card-init-pending')).toBeNull()
    })

    fireEvent.click(screen.getByTestId('pulse-feed-filter-discoveries'))
    expect(screen.getByTestId('pulse-initiative-card-init-discovery')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('pulse-feed-filter-completed'))
    expect(screen.getByTestId('pulse-initiative-card-init-discovery')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('pulse-feed-filter-all'))
    expect(screen.getByTestId('pulse-initiative-card-init-pending')).toBeInTheDocument()
    expect(screen.getByTestId('pulse-initiative-card-init-running')).toBeInTheDocument()

    // Load more
    fireEvent.click(screen.getByTestId('pulse-feed-load-more'))
    expect(onLoadMore).toHaveBeenCalledTimes(1)
  })

  it('displays friendly inline alert for 409 Conflict and 403 pulse_taint_blocked errors', async () => {
    const initiative = makeInitiative({ initiative_id: 'init-err' })
    const onDecide = vi
      .fn()
      .mockRejectedValueOnce(new ApiError({ status: 409, code: 'conflict' }))
      .mockRejectedValueOnce(
        new ApiError({ status: 403, code: 'pulse_taint_blocked', messageKey: 'pulse_taint_blocked' }),
      )

    renderWithProviders(
      <PulseInitiativeCard
        initiative={initiative}
        onDecide={onDecide}
        onTalkAbout={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByTestId('initiative-approve-init-err'))
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent(
        'This item was already updated elsewhere.',
      )
    })

    fireEvent.click(screen.getByTestId('initiative-approve-init-err'))
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent(
        'Approval was blocked for safety because the item came from untrusted external input.',
      )
    })
  })
})

describe('PulseObjectivesPanel', () => {
  it('supports 1-click confirm of suggested objectives, adding a goal, autonomy_override and lifecycle actions', async () => {
    const requests: Array<{ url: string; method: string; body: unknown }> = []
    const suggested = makeObjective({
      objective_id: 'obj-sug',
      status: 'suggested',
      title: 'Track weekly churn',
    })
    const active = makeObjective({
      objective_id: 'obj-act',
      status: 'active',
      title: 'Keep helpdesk bot error <= 5%',
      autonomy_override: null,
    })
    const completed = makeObjective({
      objective_id: 'obj-done',
      status: 'completed',
      title: 'Ship Onda 3',
    })

    const fetchMock = vi.fn(async (input: Parameters<typeof fetch>[0], init?: Parameters<typeof fetch>[1]) => {
      const url = String(input)
      const method = init?.method ?? 'GET'
      const body = init?.body ? JSON.parse(String(init.body)) : undefined
      requests.push({ url, method, body })

      if (url.endsWith('/v1/pulses/objectives/obj-sug') && method === 'PATCH') {
        return jsonResponse({ objective: { ...suggested, status: 'active' } })
      }
      if (url.endsWith('/v1/pulses/objectives/obj-act') && method === 'PATCH') {
        return jsonResponse({
          objective: {
            ...active,
            ...(body as Record<string, unknown>),
          },
        })
      }
      if (url.endsWith('/v1/pulses/objectives/obj-done') && method === 'PATCH') {
        return jsonResponse({ objective: { ...completed, status: 'active' } })
      }
      if (url.endsWith('/v1/pulses/objectives') && method === 'POST') {
        return jsonResponse(
          {
            objective: makeObjective({
              objective_id: 'obj-new',
              title: (body as { title: string }).title,
              status: 'active',
            }),
          },
          201,
        )
      }
      return jsonResponse({}, 404)
    })

    const client = new ApiClient({ fetchImpl: fetchMock as typeof fetch })
    const onObjectiveUpdated = vi.fn()
    const onObjectiveCreated = vi.fn()

    renderWithProviders(
      <PulseObjectivesPanel
        client={client}
        pulseId="pulse-1"
        objectives={[suggested, active, completed]}
        onObjectiveUpdated={onObjectiveUpdated}
        onObjectiveCreated={onObjectiveCreated}
      />,
    )

    // 1-click confirm suggested objective
    expect(screen.getByTestId('pulse-suggested-objectives')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('objective-confirm-obj-sug'))
    await waitFor(() => {
      expect(onObjectiveUpdated).toHaveBeenCalledWith(
        expect.objectContaining({ objective_id: 'obj-sug', status: 'active' }),
      )
    })
    expect(requests.find((r) => r.url.endsWith('/obj-sug'))?.body).toEqual({ confirm: true })

    // Autonomy override
    fireEvent.change(screen.getByTestId('objective-autonomy-obj-act'), {
      target: { value: '3' },
    })
    await waitFor(() => {
      expect(
        requests.some(
          (r) =>
            r.url.endsWith('/obj-act') &&
            JSON.stringify(r.body) === JSON.stringify({ autonomy_override: 3 }),
        ),
      ).toBe(true)
    })

    // Pause action
    fireEvent.click(screen.getByTestId('objective-pause-obj-act'))
    await waitFor(() => {
      expect(
        requests.some(
          (r) =>
            r.url.endsWith('/obj-act') &&
            JSON.stringify(r.body) === JSON.stringify({ status: 'paused' }),
        ),
      ).toBe(true)
    })

    // Add a goal
    fireEvent.change(screen.getByTestId('pulse-add-objective-input'), {
      target: { value: 'Audit chargeback alerts' },
    })
    fireEvent.submit(screen.getByTestId('pulse-add-objective-form'))
    await waitFor(() => {
      expect(onObjectiveCreated).toHaveBeenCalledWith(
        expect.objectContaining({ objective_id: 'obj-new', title: 'Audit chargeback alerts' }),
      )
    })

    // Show completed and resume
    fireEvent.click(screen.getByTestId('pulse-toggle-completed-objectives'))
    fireEvent.click(screen.getByTestId('objective-resume-obj-done'))
    await waitFor(() => {
      expect(
        requests.some(
          (r) =>
            r.url.endsWith('/obj-done') &&
            JSON.stringify(r.body) === JSON.stringify({ status: 'active' }),
        ),
      ).toBe(true)
    })
  })

  it('reconciles subsequent server/SSE objectives prop updates without staying frozen on stale local patches or localAdded', async () => {
    const initial = makeObjective({
      objective_id: 'obj-1',
      status: 'active',
      priority: 'normal',
      title: 'Monitor checkout errors',
    })

    const fetchMock = vi.fn(async (input: Parameters<typeof fetch>[0], init?: Parameters<typeof fetch>[1]) => {
      const url = String(input)
      const method = init?.method ?? 'GET'
      const body = init?.body ? JSON.parse(String(init.body)) : undefined
      if (url.endsWith('/v1/pulses/objectives/obj-1') && method === 'PATCH') {
        return jsonResponse({
          objective: { ...initial, ...(body as Record<string, unknown>) },
        })
      }
      if (url.endsWith('/v1/pulses/objectives') && method === 'POST') {
        return jsonResponse(
          {
            objective: makeObjective({
              objective_id: 'obj-created',
              title: (body as { title: string }).title,
              status: 'active',
              priority: 'normal',
            }),
          },
          201,
        )
      }
      return jsonResponse({}, 404)
    })

    const client = new ApiClient({ fetchImpl: fetchMock as typeof fetch })
    const { rerender } = render(
      <I18nProvider initialLocale="en">
        <PulseObjectivesPanel client={client} pulseId="pulse-1" objectives={[initial]} />
      </I18nProvider>,
    )

    // 1. User edits priority to 'high' locally (uncontrolled)
    fireEvent.change(screen.getByTestId('objective-priority-obj-1'), {
      target: { value: 'high' },
    })
    await waitFor(() => {
      expect((screen.getByTestId('objective-priority-obj-1') as HTMLSelectElement).value).toBe('high')
    })

    // 2. User creates a new objective locally
    fireEvent.change(screen.getByTestId('pulse-add-objective-input'), {
      target: { value: 'Reduce chargeback rate' },
    })
    fireEvent.submit(screen.getByTestId('pulse-add-objective-form'))
    await waitFor(() => {
      expect(screen.getByTestId('objective-item-obj-created')).toBeInTheDocument()
    })

    // 3. Server/SSE pushes updated objectives: obj-1 became 'completed' with 'critical' priority,
    //    and obj-created was updated to 'critical' priority on the server.
    const serverUpdatedObj1 = makeObjective({
      ...initial,
      status: 'completed',
      priority: 'critical',
    })
    const serverUpdatedCreated = makeObjective({
      objective_id: 'obj-created',
      title: 'Reduce chargeback rate (server synced)',
      status: 'active',
      priority: 'critical',
    })

    rerender(
      <I18nProvider initialLocale="en">
        <PulseObjectivesPanel
          client={client}
          pulseId="pulse-1"
          objectives={[serverUpdatedObj1, serverUpdatedCreated]}
        />
      </I18nProvider>,
    )

    // obj-1 must no longer appear in active list; it moved to completed/archived
    expect(screen.queryByTestId('objective-priority-obj-1')).toBeNull()
    expect(screen.getByTestId('pulse-toggle-completed-objectives')).toBeInTheDocument()
    // obj-created must show the server-updated title and priority instead of stale localAdded
    expect(screen.getByTestId('objective-item-obj-created')).toHaveTextContent(
      'Reduce chargeback rate (server synced)',
    )
    expect((screen.getByTestId('objective-priority-obj-created') as HTMLSelectElement).value).toBe(
      'critical',
    )
  })
})

describe('CreatePulseModal', () => {
  it('creates a Pulse from a template in 1 click and via from_prompt with locale pt-BR support', async () => {
    const postBodies: unknown[] = []
    const fetchMock = vi.fn(async (input: Parameters<typeof fetch>[0], init?: Parameters<typeof fetch>[1]) => {
      const url = String(input)
      const method = init?.method ?? 'GET'
      if (url.endsWith('/v1/pulses/templates')) {
        return jsonResponse({
          items: [
            makeTemplate({ template_id: 'research_partner', display_name_default: 'Research Partner' }),
            makeTemplate({ template_id: 'code_guardian', display_name_default: 'Code Guardian' }),
          ],
        })
      }
      if (url.endsWith('/v1/projects')) {
        return jsonResponse({
          items: [
            {
              project_id: 'proj-alpha',
              name: 'Educly App',
              description: null,
              workspace_id: 'ws-1',
              created_at: null,
              updated_at: null,
              archived_at: null,
            },
          ],
        })
      }
      if (url.endsWith('/v1/pulses') && method === 'POST') {
        const body = JSON.parse(String(init?.body))
        postBodies.push(body)
        return jsonResponse(
          {
            pulse: makePulse({
              pulse_id: `pulse-created-${postBodies.length}`,
              is_primary: false,
              display_name: body.display_name ?? 'New Specialist',
            }),
          },
          201,
        )
      }
      return jsonResponse({}, 404)
    })

    const client = new ApiClient({ fetchImpl: fetchMock as typeof fetch })
    const onCreated = vi.fn()
    const onClose = vi.fn()
    const updatedSpy = vi.fn()
    window.addEventListener('orin:pulse-updated', updatedSpy)

    const { unmount } = renderWithProviders(
      <CreatePulseModal isOpen client={client} onClose={onClose} onCreated={onCreated} />,
      { locale: 'en' },
    )

    await waitFor(() => {
      expect(screen.getByTestId('create-pulse-template-code_guardian')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByTestId('create-pulse-template-code_guardian'))
    fireEvent.click(screen.getByTestId('create-pulse-submit'))

    await waitFor(() => {
      expect(onCreated).toHaveBeenCalledWith(
        expect.objectContaining({ pulse_id: 'pulse-created-1' }),
      )
    })
    expect(postBodies[0]).toEqual({
      template_id: 'code_guardian',
      response_language: null,
      scoped_project_ids: [],
      mascot_family: 'plush',
      mascot_preset: 'cloud',
      mascot_config: {
        mascot_family: 'plush',
        plush_preset: 'cloud',
      },
    })
    expect(updatedSpy).toHaveBeenCalledTimes(1)
    unmount()

    // Prompt flow in pt-BR + Escape close check
    const onClosePt = vi.fn()
    const onCreatedPt = vi.fn()
    renderWithProviders(
      <CreatePulseModal isOpen client={client} onClose={onClosePt} onCreated={onCreatedPt} />,
      { locale: 'pt-BR' },
    )

    expect(screen.getByTestId('create-pulse-modal')).toHaveTextContent('Criar um novo Pulse')
    await waitFor(() => {
      expect(screen.getByTestId('create-pulse-project-proj-alpha')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByTestId('create-pulse-tab-prompt'))
    fireEvent.change(screen.getByTestId('create-pulse-prompt-input'), {
      target: { value: 'Acompanhe meus PRs de seguranca diariamente' },
    })
    fireEvent.change(screen.getByTestId('create-pulse-name-input'), {
      target: { value: 'Guardiao' },
    })
    fireEvent.change(screen.getByTestId('create-pulse-language-select'), {
      target: { value: 'pt-BR' },
    })
    fireEvent.click(screen.getByTestId('create-pulse-avatar-frog'))
    fireEvent.click(screen.getByTestId('create-pulse-project-proj-alpha'))
    fireEvent.click(screen.getByTestId('create-pulse-submit'))

    await waitFor(() => {
      expect(onCreatedPt).toHaveBeenCalledWith(
        expect.objectContaining({ pulse_id: 'pulse-created-2', display_name: 'Guardiao' }),
      )
    })
    expect(postBodies[1]).toEqual({
      from_prompt: 'Acompanhe meus PRs de seguranca diariamente',
      display_name: 'Guardiao',
      response_language: 'pt-BR',
      scoped_project_ids: ['proj-alpha'],
      mascot_family: 'plush',
      mascot_preset: 'frog',
      mascot_config: {
        mascot_family: 'plush',
        plush_preset: 'frog',
      },
    })

    fireEvent.keyDown(document, { key: 'Escape' })
    expect(onClosePt).toHaveBeenCalled()
    window.removeEventListener('orin:pulse-updated', updatedSpy)
  })

  it('filterPulseInitiatives separates feed_item and daily_digest from needs_attention and includes feed_item in discoveries', () => {
    const items: PulseInitiative[] = [
      makeInitiative({
        initiative_id: 'i-approval',
        kind: 'proposal',
        state: 'awaiting_approval',
      }),
      makeInitiative({
        initiative_id: 'i-ready-proposal',
        kind: 'code_preparation',
        state: 'ready',
      }),
      makeInitiative({
        initiative_id: 'i-feed-ready',
        kind: 'feed_item',
        state: 'ready',
      }),
      makeInitiative({
        initiative_id: 'i-digest-ready',
        kind: 'daily_digest',
        state: 'ready',
      }),
      makeInitiative({
        initiative_id: 'i-discovery',
        kind: 'discovery',
        state: 'approved',
      }),
    ]

    const needsAttention = filterPulseInitiatives(items, 'needs_attention')
    expect(needsAttention.map((item) => item.initiative_id)).toEqual([
      'i-approval',
      'i-ready-proposal',
    ])

    const discoveries = filterPulseInitiatives(items, 'discoveries')
    expect(discoveries.map((item) => item.initiative_id)).toEqual([
      'i-feed-ready',
      'i-digest-ready',
      'i-discovery',
    ])
  })

  it('keeps task reports already delivered in the chat out of every feed filter', () => {
    const items: PulseInitiative[] = [
      makeInitiative({ initiative_id: 'i-report', kind: 'discovery', state: 'ready', chat_only: true }),
      makeInitiative({ initiative_id: 'i-undelivered', kind: 'discovery', state: 'ready', chat_only: false }),
    ]
    for (const filter of ['needs_attention', 'discoveries', 'all'] as const) {
      expect(filterPulseInitiatives(items, filter).map((item) => item.initiative_id)).toEqual(['i-undelivered'])
    }
  })

  it('renders localized feed_item badge in PulseInitiativeCard for en and pt-BR', () => {
    const feedInitiative = makeInitiative({
      initiative_id: 'init-feed-badge',
      kind: 'feed_item',
      state: 'ready',
      title: 'Weekly industry highlight',
    })

    const { unmount } = renderWithProviders(
      <PulseInitiativeCard
        initiative={feedInitiative}
        onDecide={vi.fn()}
        onTalkAbout={vi.fn()}
      />,
      { locale: 'en' },
    )
    expect(screen.getByTestId('pulse-initiative-card-init-feed-badge')).toHaveTextContent(
      'Feed highlight',
    )
    unmount()

    renderWithProviders(
      <PulseInitiativeCard
        initiative={feedInitiative}
        onDecide={vi.fn()}
        onTalkAbout={vi.fn()}
      />,
      { locale: 'pt-BR' },
    )
    expect(screen.getByTestId('pulse-initiative-card-init-feed-badge')).toHaveTextContent(
      'Destaque do feed',
    )
  })

  it('blocks userinfo URLs while keeping safe HTTP(S) links in PulseInitiativeCard markdown', () => {
    const initiative = makeInitiative({
      initiative_id: 'init-link-guard',
      summary_markdown:
        "Safe [SQLite](https://sqlite.org) and smuggled https://sqlite.org'@evil.museum and [Creds](https://user:pass@evil.museum/login).",
    })

    renderWithProviders(
      <PulseInitiativeCard
        initiative={initiative}
        onDecide={vi.fn()}
        onTalkAbout={vi.fn()}
      />,
      { locale: 'en' },
    )

    const card = screen.getByTestId('pulse-initiative-card-init-link-guard')
    const anchors = Array.from(card.querySelectorAll('a'))
    expect(anchors).toHaveLength(1)
    expect(anchors[0]).toHaveAttribute('href', 'https://sqlite.org/')
    expect(anchors[0]).toHaveTextContent('SQLite')
  })
})
