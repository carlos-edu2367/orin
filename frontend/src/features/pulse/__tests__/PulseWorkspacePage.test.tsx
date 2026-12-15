import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes, matchRoutes, useLocation, useNavigate } from 'react-router-dom'
import { ApiClient } from '../../../api/client'
import type {
  PulseInitiative,
  PulseInstance,
  PulseObjective,
  PulseTemplate,
} from '../../../api/pulses'
import { routes } from '../../../app/routes'
import { ThemeProvider } from '../../../app/ThemeContext'
import {
  UserPreferencesContext,
  type ResolvedExperienceMode,
  type UserPreferencesContextValue,
} from '../../../app/UserPreferencesContext'
import { WorkspaceShell } from '../../../app/WorkspaceShell'
import { I18nProvider, type UiLocale } from '../../../i18n'
import { PulseLiveProvider, usePulseLive } from '../PulseLiveContext'
import { PulseManagePage } from '../PulseManagePage'
import { PulseWorkspacePage } from '../PulseWorkspacePage'
import { emitPulseUpdatedEvent } from '../pulseNavigation'

function makePulse(overrides: Partial<PulseInstance> = {}): PulseInstance {
  return {
    pulse_id: 'pulse-primary',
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
    scoped_project_ids: ['proj-1'],
    reflection_provider: null,
    reflection_model_id: null,
    daily_token_budget: 250000,
    tokens_used_today: 12400,
    check_interval_minutes: 30,
    deep_reflect_hours: 6,
    quiet_hours: null,
    primary_conversation_id: 'conv-pulse-primary',
    pending_initiatives_count: 2,
    active_objectives_count: 1,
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
    pulse_id: 'pulse-primary',
    objective_id: 'obj-1',
    project_id: 'proj-1',
    kind: 'code_preparation',
    state: 'awaiting_approval',
    urgency: 'immediate',
    title: 'Fix login retry race condition',
    summary_markdown: 'Found a **flaky retry** in auth handler.',
    why_now: 'Three failed checkouts happened in the last hour.',
    dedupe_key: 'k-1',
    scores: { value: 0.9 },
    composite_score: 0.9,
    orchestrated_conversation_id: 'conv-code-42',
    worktree_branch: 'pulse/fix-login-retry',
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
    pulse_id: 'pulse-primary',
    project_id: null,
    title: 'Keep access complaints under 2.5%',
    description: 'Monitor login failures every morning.',
    source_kind: 'user',
    status: 'active',
    priority: 'high',
    horizon: 'short_term',
    autonomy_override: null,
    freshness_score: 0.9,
    target_date: null,
    created_at: '2026-10-01T10:00:00Z',
    updated_at: '2026-10-01T10:00:00Z',
    ...overrides,
  }
}

function makeTemplate(overrides: Partial<PulseTemplate> = {}): PulseTemplate {
  return {
    template_id: 'research_partner',
    display_name_default: 'Research Partner',
    role_summary: 'Tracks papers, benchmarks, and competitor notes.',
    mascot_family: 'orb',
    mascot_preset: 'nebula',
    mascot_config: {},
    daily_token_budget: 40000,
    autonomy_level: 2,
    traits: {
      warmth: 0.65,
      humor: 0.4,
      sarcasm: 0.15,
      formality: 0.5,
      verbosity: 0.6,
      candor: 0.85,
      energy: 0.55,
    },
    default_collectors: [],
    check_interval_minutes: 60,
    deep_reflect_hours: 12,
    ...overrides,
  }
}

function LocationProbe() {
  const location = useLocation()
  return (
    <div data-testid="location-probe">
      <span data-testid="location-pathname">{location.pathname}</span>
      <span data-testid="location-state">{JSON.stringify(location.state ?? null)}</span>
    </div>
  )
}

type MockBackendState = {
  pulses: PulseInstance[]
  initiativesByPulse: Record<string, PulseInitiative[]>
  objectivesByPulse: Record<string, PulseObjective[]>
  templates: PulseTemplate[]
  taintBlockedIds?: Set<string>
  reflectResult?: {
    delta_count: number
    initiatives_created: string[]
    objectives_suggested: string[]
    skipped_reason: string | null
  }
  feedCallCounts: Record<string, number>
  pulsesGetCount?: number
  objectivesGetCount?: number
  ensureConvCallCount?: number
  ensureConvCalls?: string[]
  ensureConvHandler?: (pulseId: string) => Promise<Response | null> | Response | null
  ensureFriendCallCount?: number
  conversationGetCounts?: Record<string, number>
  conversationsById?: Record<string, Record<string, unknown>>
  actionResolvePayloads?: Array<{ pulseId: string; body: Record<string, unknown> }>
  onActionResolve?: (pulseId: string, body: Record<string, unknown>) => Response
  deletedPulseIds?: string[]
  lastDecisionPayloads: Array<{ id: string; body: Record<string, unknown> }>
  lastCreatePulsePayloads: Array<Record<string, unknown>>
}

function createWorkspaceApiClient(state: MockBackendState): ApiClient {
  const jsonResponse = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    })

  const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
    const rawUrl = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
    const url = new URL(rawUrl, 'http://localhost')
    const path = url.pathname
    const method = (init?.method ?? 'GET').toUpperCase()
    const body =
      typeof init?.body === 'string' && init.body.length > 0
        ? (JSON.parse(init.body) as Record<string, unknown>)
        : {}

    if (path === '/v1/pulses' && method === 'GET') {
      state.pulsesGetCount = (state.pulsesGetCount ?? 0) + 1
      return jsonResponse({ items: state.pulses, user_preferred_language: 'en' })
    }

    if (path === '/v1/pulses' && method === 'POST') {
      state.lastCreatePulsePayloads.push(body)
      const created = makePulse({
        pulse_id: `pulse-created-${state.pulses.length + 1}`,
        slug: `extra-${state.pulses.length + 1}`,
        is_primary: false,
        display_name:
          (typeof body.display_name === 'string' && body.display_name.trim()) ||
          (typeof body.from_prompt === 'string' ? 'Budget Sentinel' : 'Research Partner'),
        role_summary:
          typeof body.from_prompt === 'string'
            ? body.from_prompt
            : 'Tracks papers, benchmarks, and competitor notes.',
        mascot_family: 'orb',
        mascot_preset: 'nebula',
        pending_initiatives_count: 0,
        active_objectives_count: 0,
      })
      state.pulses = [...state.pulses, created]
      state.initiativesByPulse[created.pulse_id] = []
      state.objectivesByPulse[created.pulse_id] = []
      return jsonResponse({ pulse: created }, 201)
    }

    if (path === '/v1/pulses/templates' && method === 'GET') {
      return jsonResponse({ items: state.templates })
    }

    if (path === '/v1/pulses/feed' && method === 'GET') {
      const pulseId = url.searchParams.get('pulse_id') ?? state.pulses[0]?.pulse_id ?? ''
      state.feedCallCounts[pulseId] = (state.feedCallCounts[pulseId] ?? 0) + 1
      return jsonResponse({
        items: state.initiativesByPulse[pulseId] ?? [],
        next_cursor: null,
      })
    }

    if (path === '/v1/pulses/objectives' && method === 'GET') {
      state.objectivesGetCount = (state.objectivesGetCount ?? 0) + 1
      const pulseId = url.searchParams.get('pulse_id') ?? state.pulses[0]?.pulse_id ?? ''
      return jsonResponse({
        items: state.objectivesByPulse[pulseId] ?? [],
      })
    }

    if (path === '/v1/pulses/objectives' && method === 'POST') {
      const pulseId = String(body.pulse_id ?? 'pulse-primary')
      const created = makeObjective({
        objective_id: `obj-new-${Date.now()}`,
        pulse_id: pulseId,
        title: String(body.title ?? ''),
        status: 'active',
      })
      state.objectivesByPulse[pulseId] = [created, ...(state.objectivesByPulse[pulseId] ?? [])]
      return jsonResponse({ objective: created }, 201)
    }

    const objectivePatchMatch = path.match(/^\/v1\/pulses\/objectives\/([^/]+)$/)
    if (objectivePatchMatch && method === 'PATCH') {
      const objectiveId = decodeURIComponent(objectivePatchMatch[1])
      for (const pulseId of Object.keys(state.objectivesByPulse)) {
        const idx = state.objectivesByPulse[pulseId].findIndex(
          (item) => item.objective_id === objectiveId,
        )
        if (idx >= 0) {
          const current = state.objectivesByPulse[pulseId][idx]
          const updated: PulseObjective = {
            ...current,
            status: body.confirm ? 'active' : ((body.status as PulseObjective['status']) ?? current.status),
            priority: (body.priority as PulseObjective['priority']) ?? current.priority,
            autonomy_override:
              'autonomy_override' in body
                ? (body.autonomy_override as number | null)
                : current.autonomy_override,
          }
          state.objectivesByPulse[pulseId][idx] = updated
          return jsonResponse({ objective: updated })
        }
      }
      return jsonResponse({ error: 'not_found' }, 404)
    }

    const decisionMatch = path.match(/^\/v1\/pulses\/initiatives\/([^/]+)\/decision$/)
    if (decisionMatch && method === 'POST') {
      const initId = decodeURIComponent(decisionMatch[1])
      state.lastDecisionPayloads.push({ id: initId, body })
      if (state.taintBlockedIds?.has(initId) && body.decision === 'approve') {
        return jsonResponse(
          {
            error: {
              code: 'pulse_taint_blocked',
              message: 'Blocked due to untrusted external input.',
            },
          },
          403,
        )
      }
      for (const pulseId of Object.keys(state.initiativesByPulse)) {
        const idx = state.initiativesByPulse[pulseId].findIndex(
          (item) => item.initiative_id === initId,
        )
        if (idx >= 0) {
          const current = state.initiativesByPulse[pulseId][idx]
          const nextState: PulseInitiative['state'] =
            body.decision === 'approve'
              ? 'approved'
              : body.decision === 'reject'
                ? 'rejected'
                : body.decision === 'snooze'
                  ? 'snoozed'
                  : current.state
          const updated: PulseInitiative = { ...current, state: nextState }
          state.initiativesByPulse[pulseId][idx] = updated
          return jsonResponse({
            initiative: updated,
            decision: body.decision,
            dispatched: body.decision === 'approve',
          })
        }
      }
      return jsonResponse({ error: 'not_found' }, 404)
    }

    const reflectMatch = path.match(/^\/v1\/pulses\/([^/]+)\/reflect-now$/)
    if (reflectMatch && method === 'POST') {
      const pulseId = decodeURIComponent(reflectMatch[1])
      const res = state.reflectResult ?? {
        delta_count: 0,
        initiatives_created: [],
        objectives_suggested: [],
        skipped_reason: 'no_deltas',
      }
      return jsonResponse({
        cycle: {
          pulse_id: pulseId,
          status: 'completed',
          delta_count: res.delta_count,
          llm_called: res.delta_count > 0,
          initiatives_created: res.initiatives_created,
          objectives_suggested: res.objectives_suggested,
          tokens_spent: 0,
          skipped_reason: res.skipped_reason,
          tainted: false,
        },
      })
    }

    const ensureConvMatch = path.match(/^\/v1\/pulses\/([^/]+)\/conversation\/ensure$/)
    if (ensureConvMatch && method === 'POST') {
      state.ensureConvCallCount = (state.ensureConvCallCount ?? 0) + 1
      const pulseId = decodeURIComponent(ensureConvMatch[1])
      state.ensureConvCalls = [...(state.ensureConvCalls ?? []), pulseId]
      if (state.ensureConvHandler) {
        const handled = await state.ensureConvHandler(pulseId)
        if (handled) return handled
      }
      const pulse = state.pulses.find((item) => item.pulse_id === pulseId)
      if (!pulse) {
        return jsonResponse(
          {
            error: {
              code: 'resource_not_found',
              category: 'NOT_FOUND',
              message: `Pulse ${pulseId} not found`,
              message_key: 'resource_not_found',
            },
          },
          404,
        )
      }
      const convId = pulse.primary_conversation_id ?? `conv-${pulseId}`
      const updatedPulse = { ...pulse, primary_conversation_id: convId }
      state.pulses = state.pulses.map((item) =>
        item.pulse_id === updatedPulse.pulse_id ? updatedPulse : item,
      )
      return jsonResponse({
        conversation_id: convId,
        title: updatedPulse.display_name,
        mode: 'pulse',
        pulse: updatedPulse,
        conversation: { conversation_id: convId, title: updatedPulse.display_name, mode: 'pulse' },
      })
    }

    if (path === '/v1/conversations/friend/ensure' && method === 'POST') {
      state.ensureFriendCallCount = (state.ensureFriendCallCount ?? 0) + 1
      return jsonResponse({
        conversation_id: 'conv-friend-fallback',
        title: 'Orin Friend',
        mode: 'friend',
      })
    }

    const actionResolveMatch = path.match(/^\/v1\/pulses\/([^/]+)\/actions\/resolve$/)
    if (actionResolveMatch && method === 'POST') {
      const pulseId = decodeURIComponent(actionResolveMatch[1])
      state.actionResolvePayloads = [...(state.actionResolvePayloads ?? []), { pulseId, body }]
      if (state.onActionResolve) {
        return state.onActionResolve(pulseId, body)
      }
      return jsonResponse({
        resolution_id: 'res-default',
        status: 'completed',
        execution_status: 'queued',
        dispatched: true,
      })
    }

    if (path.includes('/events')) {
      return new Response('event: heartbeat\ndata: {"cursor":"a.1"}\n\n', {
        headers: { 'Content-Type': 'text/event-stream' },
      })
    }

    const convGetMatch = path.match(/^\/v1\/conversations\/([^/]+)$/)
    if (convGetMatch && method === 'GET') {
      const convId = decodeURIComponent(convGetMatch[1])
      state.conversationGetCounts = {
        ...(state.conversationGetCounts ?? {}),
        [convId]: (state.conversationGetCounts?.[convId] ?? 0) + 1,
      }
      const matchedPulse = state.pulses.find((item) => item.primary_conversation_id === convId)
      const custom = state.conversationsById?.[convId]
      return jsonResponse(
        custom ?? {
          conversation_id: convId,
          title: matchedPulse?.display_name ?? 'Orin Pulse',
          state: 'completed',
          mode: 'pulse',
          permission_mode: 'ask_permissions',
          provider: 'anthropic',
          model_id: 'claude-sonnet-4-6',
          messages: [
            {
              message_id: `msg-welcome-${convId}`,
              sequence: 1,
              role: 'assistant',
              content: 'Good morning! Everything is calm and ready.',
              status: 'completed',
              retryable: false,
              attachments: [],
              command: null,
              turn_id: null,
            },
          ],
          turns: [],
          activities: [],
          activity_cursor: '0',
          workspace: {},
        },
      )
    }

    const soulMatch = path.match(/^\/v1\/pulses\/([^/]+)\/soul$/)
    if (soulMatch && method === 'GET') {
      const pulseId = decodeURIComponent(soulMatch[1])
      return jsonResponse({
        pulse_id: pulseId,
        path: 'data/pulse/SOUL.md',
        sha256: 'abc123',
        content: '---\ndisplay_name: Orin Pulse\ncandor: 0.75\n---\n\n# Notes\n',
      })
    }

    const memoriesMatch = path.match(/^\/v1\/pulses\/([^/]+)\/memories$/)
    if (memoriesMatch && method === 'GET') {
      const pulseId = decodeURIComponent(memoriesMatch[1])
      return jsonResponse({ pulse_id: pulseId, items: [], memories: [] })
    }

    const pulseItemMatch = path.match(/^\/v1\/pulses\/([^/]+)$/)
    if (pulseItemMatch) {
      const pulseId = decodeURIComponent(pulseItemMatch[1])
      const idx = state.pulses.findIndex((item) => item.pulse_id === pulseId)
      if (idx < 0) {
        return jsonResponse(
          {
            error: {
              code: 'resource_not_found',
              category: 'NOT_FOUND',
              message: `Pulse ${pulseId} not found`,
              message_key: 'resource_not_found',
            },
          },
          404,
        )
      }
      if (method === 'GET') {
        return jsonResponse({
          pulse: state.pulses[idx],
          objectives: state.objectivesByPulse[pulseId] ?? [],
          audit_events: [],
        })
      }
      if (method === 'PATCH') {
        const updated: PulseInstance = {
          ...state.pulses[idx],
          ...(typeof body.display_name === 'string' ? { display_name: body.display_name } : {}),
          ...(typeof body.autonomy_level === 'number' ? { autonomy_level: body.autonomy_level } : {}),
          ...(typeof body.status === 'string' ? { status: body.status as PulseInstance['status'] } : {}),
        }
        state.pulses[idx] = updated
        return jsonResponse({ pulse: updated })
      }
      if (method === 'DELETE') {
        state.deletedPulseIds = [...(state.deletedPulseIds ?? []), pulseId]
        state.pulses = state.pulses.filter((item) => item.pulse_id !== pulseId)
        return jsonResponse({ pulse_id: pulseId, deleted: true })
      }
    }

    if (path === '/v1/projects' || path === '/v1/projects/sidebar') {
      return jsonResponse({
        items: [
          {
            project_id: 'proj-1',
            name: 'Orin Core',
            description: null,
            archived_at: null,
            chats: [],
          },
        ],
      })
    }

    return jsonResponse({ items: [] })
  })

  return new ApiClient({ fetchImpl, maxAttempts: 1 })
}

function renderPulseWorkspace({
  client,
  initialEntry = '/pulse/manage',
  locale = 'en',
  experienceMode = 'standard',
  markDeveloperSignal = vi.fn(),
}: {
  client: ApiClient
  initialEntry?: string
  locale?: UiLocale
  experienceMode?: ResolvedExperienceMode
  markDeveloperSignal?: () => void
}) {
  const prefsValue: UserPreferencesContextValue = {
    uiLocale: locale,
    preferredLanguage: 'auto',
    experienceMode,
    resolvedExperienceMode: experienceMode,
    hasDeveloperSignal: experienceMode === 'developer',
    displayName: 'Carlos',
    loading: false,
    updateUserPreferences: async () => undefined,
    markDeveloperSignal,
  }

  return render(
    <I18nProvider initialLocale={locale}>
      <ThemeProvider>
        <UserPreferencesContext.Provider value={prefsValue}>
          <PulseLiveProvider client={client}>
            <MemoryRouter initialEntries={[initialEntry]}>
              <Routes>
                <Route element={<WorkspaceShell client={client} />}>
                  <Route path="/pulse" element={<PulseWorkspacePage client={client} />} />
                  <Route path="/pulse/manage" element={<PulseManagePage client={client} />} />
                  <Route path="/pulse/:pulseId" element={<PulseWorkspacePage client={client} />} />
                  <Route path="/pulse/:pulseId/manage" element={<PulseManagePage client={client} />} />
                  <Route path="/chats/:conversationId" element={<LocationProbe />} />
                  <Route path="/projects/:projectId/chats/:conversationId" element={<LocationProbe />} />
                </Route>
              </Routes>
            </MemoryRouter>
          </PulseLiveProvider>
        </UserPreferencesContext.Provider>
      </ThemeProvider>
    </I18nProvider>,
  )
}

describe('PulseWorkspacePage inside WorkspaceShell + PulseLiveProvider', () => {
  beforeEach(() => {
    window.localStorage.clear()
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('mounts a single OrinActivityCenter, hides duplicate topbar voice button, displays Primary + Extra Pulses, and switches between them', async () => {
    const primary = makePulse({
      pulse_id: 'pulse-primary',
      display_name: 'Orin Pulse',
      pending_initiatives_count: 2,
    })
    const specialist = makePulse({
      pulse_id: 'pulse-research',
      slug: 'research',
      is_primary: false,
      display_name: 'Research Watch',
      mascot_family: 'mascot',
      mascot_preset: 'orin_glass',
      pending_initiatives_count: 1,
    })

    const state: MockBackendState = {
      pulses: [primary, specialist],
      initiativesByPulse: {
        'pulse-primary': [makeInitiative({ initiative_id: 'init-p1', title: 'Primary task' })],
        'pulse-research': [
          makeInitiative({
            initiative_id: 'init-r1',
            pulse_id: 'pulse-research',
            title: 'New paper benchmark',
          }),
        ],
      },
      objectivesByPulse: {
        'pulse-primary': [makeObjective()],
        'pulse-research': [],
      },
      templates: [makeTemplate()],
      feedCallCounts: {},
      lastDecisionPayloads: [],
      lastCreatePulsePayloads: [],
    }
    const client = createWorkspaceApiClient(state)

    renderPulseWorkspace({ client })

    await waitFor(() => {
      expect(screen.getByTestId('pulse-hero-banner')).toHaveTextContent('Orin Pulse')
    })

    // Single OrinActivityCenter and no duplicate topbar-voice-button
    expect(screen.getAllByTestId('orin-activity-center-trigger')).toHaveLength(1)
    expect(screen.queryByTestId('topbar-voice-button')).toBeNull()
    expect(screen.getByTestId('pulse-header-voice-button')).toBeInTheDocument()
    expect(screen.getByTestId('pulse-header-customize-button')).toBeInTheDocument()
    expect(screen.getByTestId('pulse-header-autonomy-pill')).toHaveTextContent('2 · Prepared helper')

    // Sidebar live Pulse link with aggregated badge (2 + 1 = 3)
    expect(screen.getByTestId('sidebar-pulse-link')).toHaveAttribute('href', '/pulse')
    expect(screen.getByTestId('sidebar-pulse-badge')).toHaveTextContent('3')

    // Switch to Extra Pulse
    fireEvent.click(screen.getByTestId('pulse-selector-pill-pulse-research'))

    await waitFor(() => {
      expect(screen.getByTestId('pulse-hero-banner')).toHaveTextContent('Research Watch')
      expect(screen.getByText('New paper benchmark')).toBeInTheDocument()
    })
  })

  it('creates a new Pulse via template and via from_prompt and navigates to it', async () => {
    const state: MockBackendState = {
      pulses: [makePulse()],
      initiativesByPulse: { 'pulse-primary': [] },
      objectivesByPulse: { 'pulse-primary': [] },
      templates: [makeTemplate()],
      feedCallCounts: {},
      lastDecisionPayloads: [],
      lastCreatePulsePayloads: [],
    }
    const client = createWorkspaceApiClient(state)

    renderPulseWorkspace({ client })
    await waitFor(() => {
      expect(screen.getByTestId('pulse-new-button')).toBeInTheDocument()
    })

    // Create via template
    fireEvent.click(screen.getByTestId('pulse-new-button'))
    await waitFor(() => {
      expect(screen.getByTestId('create-pulse-template-research_partner')).toBeInTheDocument()
    })
    fireEvent.change(screen.getByTestId('create-pulse-name-input'), {
      target: { value: 'Lab Scout' },
    })
    fireEvent.click(screen.getByTestId('create-pulse-submit'))

    await waitFor(() => {
      expect(screen.getByTestId('pulse-hero-banner')).toHaveTextContent('Lab Scout')
    })
    expect(state.lastCreatePulsePayloads[0]).toMatchObject({
      template_id: 'research_partner',
      display_name: 'Lab Scout',
    })

    // Create via from_prompt
    fireEvent.click(screen.getByTestId('pulse-new-button'))
    fireEvent.click(screen.getByTestId('create-pulse-tab-prompt'))
    fireEvent.change(screen.getByTestId('create-pulse-prompt-input'), {
      target: { value: 'Watch my monthly SaaS expenses' },
    })
    fireEvent.click(screen.getByTestId('create-pulse-submit'))

    await waitFor(() => {
      expect(screen.getByTestId('pulse-hero-banner')).toHaveTextContent('Budget Sentinel')
    })
    expect(state.lastCreatePulsePayloads[1]).toMatchObject({
      from_prompt: 'Watch my monthly SaaS expenses',
    })
  })

  it('approves initiatives, displays taint blocked error, opens worktree in Orin Code with markDeveloperSignal, and opens Talk about this with prefill', async () => {
    const markDeveloperSignal = vi.fn()
    const initSafe = makeInitiative({
      initiative_id: 'init-safe',
      title: 'Prepare auth fix',
      orchestrated_conversation_id: 'conv-code-99',
      project_id: 'proj-1',
    })
    const initTainted = makeInitiative({
      initiative_id: 'init-tainted',
      title: 'External webhook action',
      tainted: true,
      orchestrated_conversation_id: null,
    })

    const state: MockBackendState = {
      pulses: [makePulse()],
      initiativesByPulse: { 'pulse-primary': [initSafe, initTainted] },
      objectivesByPulse: { 'pulse-primary': [makeObjective()] },
      templates: [],
      taintBlockedIds: new Set(['init-tainted']),
      feedCallCounts: {},
      lastDecisionPayloads: [],
      lastCreatePulsePayloads: [],
    }
    const client = createWorkspaceApiClient(state)

    renderPulseWorkspace({ client, markDeveloperSignal })
    await waitFor(() => {
      expect(screen.getByTestId('pulse-initiative-card-init-safe')).toBeInTheDocument()
      expect(screen.getByTestId('pulse-initiative-card-init-tainted')).toBeInTheDocument()
    })

    // Tainted warning banner is visible and 403 taint block surfaces error on card
    expect(screen.getByTestId('initiative-taint-warning')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('initiative-approve-init-tainted'))
    await waitFor(() => {
      expect(screen.getByTestId('initiative-error-init-tainted')).toBeInTheDocument()
    })

    // Approve safe initiative
    fireEvent.click(screen.getByTestId('initiative-approve-init-safe'))
    await waitFor(() => {
      expect(state.lastDecisionPayloads).toContainEqual({
        id: 'init-safe',
        body: expect.objectContaining({ decision: 'approve' }),
      })
    })

    // Switch to "All" filter so the approved card with orchestrated_conversation_id is visible
    fireEvent.click(screen.getByTestId('pulse-feed-filter-all'))
    await waitFor(() => {
      expect(screen.getByTestId('initiative-open-code-init-safe')).toBeInTheDocument()
    })

    // Open in Orin Code triggers markDeveloperSignal and navigates to project code chat
    fireEvent.click(screen.getByTestId('initiative-open-code-init-safe'))
    await waitFor(() => {
      expect(markDeveloperSignal).toHaveBeenCalledTimes(1)
      expect(screen.getByTestId('location-pathname')).toHaveTextContent(
        '/projects/proj-1/chats/conv-code-99',
      )
    })
  })

  it('navigates with localized location.state.prefill when clicking Talk about this', async () => {
    const state: MockBackendState = {
      pulses: [makePulse()],
      initiativesByPulse: {
        'pulse-primary': [makeInitiative({ initiative_id: 'init-talk', title: 'Review Q4 checkout metrics' })],
      },
      objectivesByPulse: { 'pulse-primary': [] },
      templates: [],
      feedCallCounts: {},
      lastDecisionPayloads: [],
      lastCreatePulsePayloads: [],
    }
    const client = createWorkspaceApiClient(state)

    renderPulseWorkspace({ client, locale: 'en' })
    await waitFor(() => {
      expect(screen.getByTestId('initiative-talk-init-talk')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByTestId('initiative-talk-init-talk'))
    await waitFor(() => {
      expect(screen.getByTestId('location-pathname')).toHaveTextContent('/chats/conv-pulse-primary')
      const locState = JSON.parse(screen.getByTestId('location-state').textContent || '{}') as {
        openLiveVoice?: boolean
        prefill?: string
      }
      expect(locState.openLiveVoice).toBe(false)
      expect(locState.prefill).toContain('Review Q4 checkout metrics')
    })
  })

  it('confirms suggested objectives in 1 click, adds new objectives, triggers reflect-now, reacts to SSE orin:pulse-updated, and opens PulseStudioDrawer', async () => {
    const suggested = makeObjective({
      objective_id: 'obj-suggested',
      title: 'Audit onboarding drop-off',
      status: 'suggested',
    })
    const activeObj = makeObjective({
      objective_id: 'obj-active',
      title: 'Keep access complaints under 2.5%',
      status: 'active',
    })

    const state: MockBackendState = {
      pulses: [makePulse()],
      initiativesByPulse: { 'pulse-primary': [] },
      objectivesByPulse: { 'pulse-primary': [suggested, activeObj] },
      templates: [],
      feedCallCounts: {},
      lastDecisionPayloads: [],
      lastCreatePulsePayloads: [],
    }
    const client = createWorkspaceApiClient(state)

    renderPulseWorkspace({ client })
    await waitFor(() => {
      expect(screen.getByTestId('objective-confirm-obj-suggested')).toBeInTheDocument()
    })

    // Confirm suggested objective in 1 click
    fireEvent.click(screen.getByTestId('objective-confirm-obj-suggested'))
    await waitFor(() => {
      expect(screen.queryByTestId('objective-confirm-obj-suggested')).toBeNull()
    })

    // Add new objective
    fireEvent.change(screen.getByTestId('pulse-add-objective-input'), {
      target: { value: 'Ship Onda 4 cleanly' },
    })
    fireEvent.click(screen.getByTestId('pulse-add-objective-submit'))
    await waitFor(() => {
      expect(screen.getByText('Ship Onda 4 cleanly')).toBeInTheDocument()
    })

    // Trigger reflect-now (no deltas notice)
    fireEvent.click(screen.getByTestId('pulse-reflect-now-button'))
    await waitFor(() => {
      expect(screen.getByTestId('pulse-workspace-notice')).toHaveTextContent(
        'Nothing new needed attention since the last check-in.',
      )
    })

    // React to SSE orin:pulse-updated event
    const beforeCount = state.feedCallCounts['pulse-primary'] ?? 0
    await act(async () => {
      emitPulseUpdatedEvent({ kind: 'pulse.initiative.created' })
      await new Promise((resolve) => setTimeout(resolve, 350))
    })
    await waitFor(() => {
      expect(state.feedCallCounts['pulse-primary']).toBeGreaterThan(beforeCount)
    })

    // Open PulseStudioDrawer from header Customize button
    fireEvent.click(screen.getByTestId('pulse-header-customize-button'))
    await waitFor(() => {
      expect(screen.getByTestId('pulse-studio-drawer')).toBeInTheDocument()
    })
  })

  it('adapts between Standard vs Developer Mode and switches en <-> pt-BR copy cleanly', async () => {
    const state: MockBackendState = {
      pulses: [makePulse()],
      initiativesByPulse: { 'pulse-primary': [makeInitiative()] },
      objectivesByPulse: { 'pulse-primary': [makeObjective()] },
      templates: [],
      feedCallCounts: {},
      lastDecisionPayloads: [],
      lastCreatePulsePayloads: [],
    }
    const client = createWorkspaceApiClient(state)

    // Standard mode (en): hides dev-only budget & token metrics in hero and card
    const first = renderPulseWorkspace({ client, locale: 'en', experienceMode: 'standard' })
    await waitFor(() => {
      expect(screen.getByTestId('pulse-hero-banner')).toBeInTheDocument()
      expect(screen.getByTestId('pulse-initiative-card-init-1')).toBeInTheDocument()
    })
    expect(screen.queryByTestId('pulse-hero-dev-metrics')).toBeNull()
    expect(screen.queryByTestId('initiative-tokens-init-1')).toBeNull()
    expect(screen.getByTestId('pulse-reflect-now-button')).toHaveTextContent('Check in now')
    first.unmount()

    // Developer mode (pt-BR): exposes dev metrics and renders pt-BR copy
    renderPulseWorkspace({ client, locale: 'pt-BR', experienceMode: 'developer' })
    await waitFor(() => {
      expect(screen.getByTestId('pulse-hero-dev-metrics')).toBeInTheDocument()
      expect(screen.getByTestId('initiative-tokens-init-1')).toBeInTheDocument()
    })
    expect(screen.getByTestId('pulse-reflect-now-button')).toHaveTextContent('Verificar agora')
  })

  it('does not trigger redundant duplicate fetches when confirming or creating objectives', async () => {
    const suggested = makeObjective({
      objective_id: 'obj-suggested-dedup',
      title: 'Verify deduped fetches',
      status: 'suggested',
    })
    const state: MockBackendState = {
      pulses: [makePulse()],
      initiativesByPulse: { 'pulse-primary': [] },
      objectivesByPulse: { 'pulse-primary': [suggested] },
      templates: [],
      feedCallCounts: {},
      pulsesGetCount: 0,
      objectivesGetCount: 0,
      lastDecisionPayloads: [],
      lastCreatePulsePayloads: [],
    }
    const client = createWorkspaceApiClient(state)

    renderPulseWorkspace({ client })
    await waitFor(() => {
      expect(screen.getByTestId('objective-confirm-obj-suggested-dedup')).toBeInTheDocument()
    })

    const initialPulsesGets = state.pulsesGetCount ?? 0
    const initialFeedGets = state.feedCallCounts['pulse-primary'] ?? 0
    const initialObjectivesGets = state.objectivesGetCount ?? 0

    // 1. Confirm suggested objective
    fireEvent.click(screen.getByTestId('objective-confirm-obj-suggested-dedup'))
    await waitFor(() => {
      expect(screen.queryByTestId('objective-confirm-obj-suggested-dedup')).toBeNull()
    })

    // Wait past debounce window (250ms)
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 350))
    })

    // PulseLiveContext runs at most 1 debounced refreshPulses (not 2!), and workspace skips redundant feed/objectives refetch
    expect((state.pulsesGetCount ?? 0) - initialPulsesGets).toBe(1)
    expect((state.feedCallCounts['pulse-primary'] ?? 0) - initialFeedGets).toBe(0)
    expect((state.objectivesGetCount ?? 0) - initialObjectivesGets).toBe(0)

    // 2. Create a new objective
    const beforeCreatePulsesGets = state.pulsesGetCount ?? 0
    fireEvent.change(screen.getByTestId('pulse-add-objective-input'), {
      target: { value: 'Zero redundant fetches' },
    })
    fireEvent.click(screen.getByTestId('pulse-add-objective-submit'))
    await waitFor(() => {
      expect(screen.getByText('Zero redundant fetches')).toBeInTheDocument()
    })

    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 350))
    })

    expect((state.pulsesGetCount ?? 0) - beforeCreatePulsesGets).toBe(1)
    expect((state.feedCallCounts['pulse-primary'] ?? 0) - initialFeedGets).toBe(0)
    expect((state.objectivesGetCount ?? 0) - initialObjectivesGets).toBe(0)
  })

  it('excludes feed_item and daily_digest from urgent pendingCount in PulseManagePage', async () => {
    const state: MockBackendState = {
      pulses: [makePulse({ pending_initiatives_count: 0 })],
      initiativesByPulse: {
        'pulse-primary': [
          makeInitiative({
            initiative_id: 'init-feed',
            kind: 'feed_item',
            state: 'ready',
            title: 'Feed highlight',
          }),
          makeInitiative({
            initiative_id: 'init-digest',
            kind: 'daily_digest',
            state: 'ready',
            title: 'Morning digest',
          }),
        ],
      },
      objectivesByPulse: { 'pulse-primary': [] },
      templates: [],
      feedCallCounts: {},
      lastDecisionPayloads: [],
      lastCreatePulsePayloads: [],
    }
    const client = createWorkspaceApiClient(state)

    renderPulseWorkspace({ client, initialEntry: '/pulse/manage' })

    await waitFor(() => {
      expect(screen.getByTestId('pulse-hero-banner')).toHaveTextContent(
        'Everything is calm and up to date.',
      )
    })
  })
})

describe('PulseWorkspacePage Chat-First Dot UX (/pulse)', () => {
  beforeEach(() => {
    window.localStorage.clear()
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('opens the primary Pulse conversation directly at /pulse and opens PulseStudioDrawer with Objectives tab and manage link', async () => {
    const state: MockBackendState = {
      pulses: [makePulse({ display_name: 'Nova', primary_conversation_id: 'conv-pulse-nova' })],
      initiativesByPulse: { 'pulse-primary': [] },
      objectivesByPulse: {
        'pulse-primary': [
          makeObjective({
            objective_id: 'obj-drawer-1',
            title: 'Ship Chat-First Pulse',
          }),
        ],
      },
      templates: [],
      feedCallCounts: {},
      lastDecisionPayloads: [],
      lastCreatePulsePayloads: [],
    }
    const client = createWorkspaceApiClient(state)

    renderPulseWorkspace({ client, initialEntry: '/pulse', locale: 'en' })

    // Lands straight in the Pulse chat without the heavy dashboard hero/selector
    expect(
      await screen.findByText('Good morning! Everything is calm and ready.'),
    ).toBeInTheDocument()
    expect(screen.queryByTestId('pulse-hero-banner')).toBeNull()
    expect(screen.queryByTestId('pulse-selector-bar')).toBeNull()
    expect(await screen.findByPlaceholderText('Message Nova')).toBeInTheDocument()
    expect(screen.getByTestId('sidebar-pulse-link')).toHaveClass('is-active')

    // Direct settings icon button in chat header opens PulseStudioDrawer
    fireEvent.click(screen.getByTestId('chat-pulse-settings-button'))
    await waitFor(() => {
      expect(screen.getByTestId('pulse-studio-drawer')).toBeInTheDocument()
    })

    // Objectives tab inside PulseStudioDrawer renders PulseObjectivesPanel
    fireEvent.click(screen.getByTestId('pulse-studio-tab-objectives'))
    expect(await screen.findByText('Ship Chat-First Pulse')).toBeInTheDocument()

    // Discreet Initiative history link navigates to /pulse/manage
    fireEvent.click(screen.getByTestId('pulse-studio-manage-link'))
    await waitFor(() => {
      expect(screen.getByTestId('pulse-hero-banner')).toBeInTheDocument()
    })
  })

  it('calls ensurePulseConversation when primary_conversation_id is null on /pulse', async () => {
    const state: MockBackendState = {
      pulses: [makePulse({ display_name: 'Aura', primary_conversation_id: null })],
      initiativesByPulse: { 'pulse-primary': [] },
      objectivesByPulse: { 'pulse-primary': [] },
      templates: [],
      feedCallCounts: {},
      ensureConvCallCount: 0,
      lastDecisionPayloads: [],
      lastCreatePulsePayloads: [],
    }
    const client = createWorkspaceApiClient(state)

    renderPulseWorkspace({ client, initialEntry: '/pulse', locale: 'en' })

    expect(
      await screen.findByText('Good morning! Everything is calm and ready.'),
    ).toBeInTheDocument()
    expect(state.ensureConvCallCount).toBe(1)
  })

  it('opens a non-primary specialist Pulse at /pulse/:pulseId without ever falling back to primary', async () => {
    const primary = makePulse({
      pulse_id: 'pulse-primary',
      is_primary: true,
      display_name: 'Primary Aura',
      primary_conversation_id: 'conv-primary',
    })
    const specialist = makePulse({
      pulse_id: 'pulse-specialist',
      slug: 'research',
      is_primary: false,
      display_name: 'Research Sentinel',
      primary_conversation_id: 'conv-specialist',
    })

    const state: MockBackendState = {
      pulses: [primary, specialist],
      initiativesByPulse: { 'pulse-primary': [], 'pulse-specialist': [] },
      objectivesByPulse: { 'pulse-primary': [], 'pulse-specialist': [] },
      templates: [],
      feedCallCounts: {},
      conversationsById: {
        'conv-primary': {
          conversation_id: 'conv-primary',
          title: 'Primary Aura',
          state: 'completed',
          mode: 'pulse',
          permission_mode: 'ask_permissions',
          provider: 'anthropic',
          model_id: 'claude-sonnet-4-6',
          messages: [
            {
              message_id: 'msg-primary-1',
              sequence: 1,
              role: 'assistant',
              content: 'Primary greeting should not appear.',
              status: 'completed',
              retryable: false,
              attachments: [],
              command: null,
              turn_id: null,
            },
          ],
          turns: [],
          activities: [],
          activity_cursor: '0',
          workspace: {},
        },
        'conv-specialist': {
          conversation_id: 'conv-specialist',
          title: 'Research Sentinel',
          state: 'completed',
          mode: 'pulse',
          permission_mode: 'ask_permissions',
          provider: 'anthropic',
          model_id: 'claude-sonnet-4-6',
          messages: [
            {
              message_id: 'msg-spec-1',
              sequence: 1,
              role: 'assistant',
              content: 'Specialist research brief ready.',
              status: 'completed',
              retryable: false,
              attachments: [],
              command: null,
              turn_id: null,
            },
          ],
          turns: [],
          activities: [],
          activity_cursor: '0',
          workspace: {},
        },
      },
      lastDecisionPayloads: [],
      lastCreatePulsePayloads: [],
    }
    const client = createWorkspaceApiClient(state)

    renderPulseWorkspace({ client, initialEntry: '/pulse/pulse-specialist', locale: 'en' })

    expect(await screen.findByText('Specialist research brief ready.')).toBeInTheDocument()
    expect(await screen.findByPlaceholderText('Message Research Sentinel')).toBeInTheDocument()
    expect(screen.queryByText('Primary greeting should not appear.')).not.toBeInTheDocument()
    expect(state.conversationGetCounts?.['conv-primary'] ?? 0).toBe(0)
  })

  it('prevents race conditions on rapid A -> B Pulse switch so delayed response from A never overwrites B', async () => {
    const primary = makePulse({
      pulse_id: 'pulse-primary',
      is_primary: true,
      display_name: 'Primary',
      primary_conversation_id: 'conv-primary',
    })
    const pulseA = makePulse({
      pulse_id: 'pulse-a',
      slug: 'pulse-a',
      is_primary: false,
      display_name: 'Pulse A',
      primary_conversation_id: null,
    })
    const pulseB = makePulse({
      pulse_id: 'pulse-b',
      slug: 'pulse-b',
      is_primary: false,
      display_name: 'Pulse B',
      primary_conversation_id: null,
    })

    let resolveEnsureA: ((value: Response) => void) | null = null
    const ensureAPromise = new Promise<Response>((resolve) => {
      resolveEnsureA = resolve
    })

    const state: MockBackendState = {
      pulses: [primary, pulseA, pulseB],
      initiativesByPulse: { 'pulse-primary': [], 'pulse-a': [], 'pulse-b': [] },
      objectivesByPulse: { 'pulse-primary': [], 'pulse-a': [], 'pulse-b': [] },
      templates: [],
      feedCallCounts: {},
      ensureConvHandler: async (pulseId) => {
        if (pulseId === 'pulse-a') {
          return ensureAPromise
        }
        return null
      },
      conversationsById: {
        'conv-pulse-a': {
          conversation_id: 'conv-pulse-a',
          title: 'Pulse A',
          state: 'completed',
          mode: 'pulse',
          permission_mode: 'ask_permissions',
          provider: 'anthropic',
          model_id: 'claude-sonnet-4-6',
          messages: [
            {
              message_id: 'msg-a',
              sequence: 1,
              role: 'assistant',
              content: 'Delayed message from Pulse A.',
              status: 'completed',
              retryable: false,
              attachments: [],
              command: null,
              turn_id: null,
            },
          ],
          turns: [],
          activities: [],
          activity_cursor: '0',
          workspace: {},
        },
        'conv-pulse-b': {
          conversation_id: 'conv-pulse-b',
          title: 'Pulse B',
          state: 'completed',
          mode: 'pulse',
          permission_mode: 'ask_permissions',
          provider: 'anthropic',
          model_id: 'claude-sonnet-4-6',
          messages: [
            {
              message_id: 'msg-b',
              sequence: 1,
              role: 'assistant',
              content: 'Fresh message from Pulse B.',
              status: 'completed',
              retryable: false,
              attachments: [],
              command: null,
              turn_id: null,
            },
          ],
          turns: [],
          activities: [],
          activity_cursor: '0',
          workspace: {},
        },
      },
      lastDecisionPayloads: [],
      lastCreatePulsePayloads: [],
    }
    const client = createWorkspaceApiClient(state)

    function NavControls() {
      const navigate = useNavigate()
      return (
        <button
          type="button"
          data-testid="switch-to-pulse-b"
          onClick={() => navigate('/pulse/pulse-b')}
        >
          Switch B
        </button>
      )
    }

    const prefsValue: UserPreferencesContextValue = {
      uiLocale: 'en',
      preferredLanguage: 'auto',
      experienceMode: 'standard',
      resolvedExperienceMode: 'standard',
      hasDeveloperSignal: false,
      displayName: 'Carlos',
      loading: false,
      updateUserPreferences: async () => undefined,
      markDeveloperSignal: vi.fn(),
    }

    render(
      <I18nProvider initialLocale="en">
        <ThemeProvider>
          <UserPreferencesContext.Provider value={prefsValue}>
            <PulseLiveProvider client={client}>
              <MemoryRouter initialEntries={['/pulse/pulse-a']}>
                <NavControls />
                <Routes>
                  <Route path="/pulse/:pulseId" element={<PulseWorkspacePage client={client} />} />
                </Routes>
              </MemoryRouter>
            </PulseLiveProvider>
          </UserPreferencesContext.Provider>
        </ThemeProvider>
      </I18nProvider>,
    )

    // Wait until Pulse A's ensure request is in flight
    await waitFor(() => {
      expect(state.ensureConvCalls).toContain('pulse-a')
    })

    // Rapidly switch to Pulse B before A resolves
    fireEvent.click(screen.getByTestId('switch-to-pulse-b'))

    expect(await screen.findByText('Fresh message from Pulse B.')).toBeInTheDocument()

    // Now resolve A's delayed response
    await act(async () => {
      resolveEnsureA?.(
        new Response(
          JSON.stringify({
            conversation_id: 'conv-pulse-a',
            title: 'Pulse A',
            mode: 'pulse',
            pulse: { ...pulseA, primary_conversation_id: 'conv-pulse-a' },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      )
      await Promise.resolve()
    })

    // Pulse B MUST remain active and uncorrupted
    expect(screen.getByText('Fresh message from Pulse B.')).toBeInTheDocument()
    expect(screen.queryByText('Delayed message from Pulse A.')).not.toBeInTheDocument()
  })

  it('calls ensurePulseConversation for unknown routePulseId and redirects to /pulse on 404 (and /pulse/manage on 404 in PulseManagePage)', async () => {
    const primary = makePulse({
      pulse_id: 'pulse-primary',
      is_primary: true,
      display_name: 'Primary Aura',
      primary_conversation_id: 'conv-primary',
    })
    const state: MockBackendState = {
      pulses: [primary],
      initiativesByPulse: { 'pulse-primary': [] },
      objectivesByPulse: { 'pulse-primary': [] },
      templates: [],
      feedCallCounts: {},
      conversationsById: {
        'conv-primary': {
          conversation_id: 'conv-primary',
          title: 'Primary Aura',
          state: 'completed',
          mode: 'pulse',
          permission_mode: 'ask_permissions',
          provider: 'anthropic',
          model_id: 'claude-sonnet-4-6',
          messages: [
            {
              message_id: 'msg-primary-redirect',
              sequence: 1,
              role: 'assistant',
              content: 'Primary Aura after 404 redirect.',
              status: 'completed',
              retryable: false,
              attachments: [],
              command: null,
              turn_id: null,
            },
          ],
          turns: [],
          activities: [],
          activity_cursor: '0',
          workspace: {},
        },
      },
      lastDecisionPayloads: [],
      lastCreatePulsePayloads: [],
    }
    const client = createWorkspaceApiClient(state)

    function PathProbe() {
      const location = useLocation()
      return <span data-testid="current-path">{location.pathname}</span>
    }

    const prefsValue: UserPreferencesContextValue = {
      uiLocale: 'en',
      preferredLanguage: 'auto',
      experienceMode: 'standard',
      resolvedExperienceMode: 'standard',
      hasDeveloperSignal: false,
      displayName: 'Carlos',
      loading: false,
      updateUserPreferences: async () => undefined,
      markDeveloperSignal: vi.fn(),
    }

    const first = render(
      <I18nProvider initialLocale="en">
        <ThemeProvider>
          <UserPreferencesContext.Provider value={prefsValue}>
            <PulseLiveProvider client={client}>
              <MemoryRouter initialEntries={['/pulse/pulse-ghost']}>
                <PathProbe />
                <Routes>
                  <Route path="/pulse" element={<PulseWorkspacePage client={client} />} />
                  <Route path="/pulse/:pulseId" element={<PulseWorkspacePage client={client} />} />
                </Routes>
              </MemoryRouter>
            </PulseLiveProvider>
          </UserPreferencesContext.Provider>
        </ThemeProvider>
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(state.ensureConvCalls).toContain('pulse-ghost')
      expect(screen.getByTestId('current-path')).toHaveTextContent('/pulse')
    })
    expect(await screen.findByText('Primary Aura after 404 redirect.')).toBeInTheDocument()
    expect(state.ensureFriendCallCount ?? 0).toBe(0)
    first.unmount()

    // Also verify PulseManagePage redirects unknown /pulse/:pulseId/manage on 404
    render(
      <I18nProvider initialLocale="en">
        <ThemeProvider>
          <UserPreferencesContext.Provider value={prefsValue}>
            <PulseLiveProvider client={client}>
              <MemoryRouter initialEntries={['/pulse/pulse-ghost/manage']}>
                <PathProbe />
                <Routes>
                  <Route path="/pulse/manage" element={<PulseManagePage client={client} />} />
                  <Route path="/pulse/:pulseId/manage" element={<PulseManagePage client={client} />} />
                </Routes>
              </MemoryRouter>
            </PulseLiveProvider>
          </UserPreferencesContext.Provider>
        </ThemeProvider>
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(screen.getByTestId('current-path')).toHaveTextContent('/pulse/manage')
    })
  })

  it('does NOT open ensureFriendConversation on ensure failure for non-primary Pulse, shows error + retry, and never leaks primary fallback', async () => {
    const primary = makePulse({
      pulse_id: 'pulse-primary',
      is_primary: true,
      display_name: 'Primary Aura',
      primary_conversation_id: null,
    })
    const specialist = makePulse({
      pulse_id: 'pulse-specialist',
      slug: 'specialist',
      is_primary: false,
      display_name: 'Finance Bot',
      primary_conversation_id: null,
    })

    let specialistAttempts = 0
    const state: MockBackendState = {
      pulses: [primary, specialist],
      initiativesByPulse: { 'pulse-primary': [], 'pulse-specialist': [] },
      objectivesByPulse: { 'pulse-primary': [], 'pulse-specialist': [] },
      templates: [],
      feedCallCounts: {},
      ensureConvHandler: (pulseId) => {
        if (pulseId === 'pulse-primary') {
          return new Response(JSON.stringify({ detail: 'primary ensure unavailable' }), {
            status: 500,
            headers: { 'Content-Type': 'application/json' },
          })
        }
        if (pulseId === 'pulse-specialist') {
          specialistAttempts += 1
          if (specialistAttempts === 1) {
            return new Response(JSON.stringify({ detail: 'specialist ensure failed' }), {
              status: 500,
              headers: { 'Content-Type': 'application/json' },
            })
          }
        }
        return null
      },
      conversationsById: {
        'conv-friend-fallback': {
          conversation_id: 'conv-friend-fallback',
          title: 'Orin Friend',
          state: 'completed',
          mode: 'friend',
          permission_mode: 'ask_permissions',
          provider: 'anthropic',
          model_id: 'claude-sonnet-4-6',
          messages: [
            {
              message_id: 'msg-friend-fallback',
              sequence: 1,
              role: 'assistant',
              content: 'Primary friend fallback conversation.',
              status: 'completed',
              retryable: false,
              attachments: [],
              command: null,
              turn_id: null,
            },
          ],
          turns: [],
          activities: [],
          activity_cursor: '0',
          workspace: {},
        },
        'conv-pulse-specialist': {
          conversation_id: 'conv-pulse-specialist',
          title: 'Finance Bot',
          state: 'completed',
          mode: 'pulse',
          permission_mode: 'ask_permissions',
          provider: 'anthropic',
          model_id: 'claude-sonnet-4-6',
          messages: [
            {
              message_id: 'msg-spec-retry-ok',
              sequence: 1,
              role: 'assistant',
              content: 'Finance Bot recovered after retry.',
              status: 'completed',
              retryable: false,
              attachments: [],
              command: null,
              turn_id: null,
            },
          ],
          turns: [],
          activities: [],
          activity_cursor: '0',
          workspace: {},
        },
      },
      lastDecisionPayloads: [],
      lastCreatePulsePayloads: [],
    }
    const client = createWorkspaceApiClient(state)

    function NavControls() {
      const navigate = useNavigate()
      return (
        <button
          type="button"
          data-testid="goto-specialist"
          onClick={() => navigate('/pulse/pulse-specialist')}
        >
          Go Specialist
        </button>
      )
    }

    const prefsValue: UserPreferencesContextValue = {
      uiLocale: 'en',
      preferredLanguage: 'auto',
      experienceMode: 'standard',
      resolvedExperienceMode: 'standard',
      hasDeveloperSignal: false,
      displayName: 'Carlos',
      loading: false,
      updateUserPreferences: async () => undefined,
      markDeveloperSignal: vi.fn(),
    }

    render(
      <I18nProvider initialLocale="en">
        <ThemeProvider>
          <UserPreferencesContext.Provider value={prefsValue}>
            <PulseLiveProvider client={client}>
              <MemoryRouter initialEntries={['/pulse']}>
                <NavControls />
                <Routes>
                  <Route path="/pulse" element={<PulseWorkspacePage client={client} />} />
                  <Route path="/pulse/:pulseId" element={<PulseWorkspacePage client={client} />} />
                </Routes>
              </MemoryRouter>
            </PulseLiveProvider>
          </UserPreferencesContext.Provider>
        </ThemeProvider>
      </I18nProvider>,
    )

    // Primary falls back to friend conversation when ensurePulseConversation fails
    expect(await screen.findByText('Primary friend fallback conversation.')).toBeInTheDocument()
    expect(state.ensureFriendCallCount).toBe(1)

    // Switch to non-primary specialist: must NOT leak friend fallback or call ensureFriendConversation again
    fireEvent.click(screen.getByTestId('goto-specialist'))

    expect(await screen.findByTestId('pulse-chat-retry-button')).toBeInTheDocument()
    expect(screen.getByRole('alert')).toBeInTheDocument()
    expect(screen.queryByText('Primary friend fallback conversation.')).not.toBeInTheDocument()
    expect(state.ensureFriendCallCount).toBe(1)

    // Retry succeeds and opens specialist conversation
    fireEvent.click(screen.getByTestId('pulse-chat-retry-button'))
    expect(await screen.findByText('Finance Bot recovered after retry.')).toBeInTheDocument()
    expect(state.ensureFriendCallCount).toBe(1)
  })

  it('deletes a non-primary Pulse from PulseStudioDrawer inside chat, removes it locally via removePulseLocal, and redirects to /pulse', async () => {
    const primary = makePulse({
      pulse_id: 'pulse-primary',
      is_primary: true,
      display_name: 'Primary Aura',
      primary_conversation_id: 'conv-primary',
    })
    const specialist = makePulse({
      pulse_id: 'pulse-specialist',
      slug: 'specialist',
      is_primary: false,
      display_name: 'Temp Specialist',
      primary_conversation_id: 'conv-specialist',
    })

    const state: MockBackendState = {
      pulses: [primary, specialist],
      initiativesByPulse: { 'pulse-primary': [], 'pulse-specialist': [] },
      objectivesByPulse: { 'pulse-primary': [], 'pulse-specialist': [] },
      templates: [],
      feedCallCounts: {},
      conversationsById: {
        'conv-primary': {
          conversation_id: 'conv-primary',
          title: 'Primary Aura',
          state: 'completed',
          mode: 'pulse',
          permission_mode: 'ask_permissions',
          provider: 'anthropic',
          model_id: 'claude-sonnet-4-6',
          messages: [
            {
              message_id: 'msg-p-1',
              sequence: 1,
              role: 'assistant',
              content: 'Back to Primary Aura.',
              status: 'completed',
              retryable: false,
              attachments: [],
              command: null,
              turn_id: null,
            },
          ],
          turns: [],
          activities: [],
          activity_cursor: '0',
          workspace: {},
        },
        'conv-specialist': {
          conversation_id: 'conv-specialist',
          title: 'Temp Specialist',
          state: 'completed',
          mode: 'pulse',
          permission_mode: 'ask_permissions',
          provider: 'anthropic',
          model_id: 'claude-sonnet-4-6',
          messages: [
            {
              message_id: 'msg-s-1',
              sequence: 1,
              role: 'assistant',
              content: 'Temp Specialist ready.',
              status: 'completed',
              retryable: false,
              attachments: [],
              command: null,
              turn_id: null,
            },
          ],
          turns: [],
          activities: [],
          activity_cursor: '0',
          workspace: {},
        },
      },
      lastDecisionPayloads: [],
      lastCreatePulsePayloads: [],
    }
    const client = createWorkspaceApiClient(state)

    function LivePulseIdsProbe() {
      const { pulses } = usePulseLive()
      const location = useLocation()
      return (
        <div>
          <span data-testid="live-pulse-ids">{pulses.map((p) => p.pulse_id).join(',')}</span>
          <span data-testid="live-pathname">{location.pathname}</span>
        </div>
      )
    }

    const prefsValue: UserPreferencesContextValue = {
      uiLocale: 'en',
      preferredLanguage: 'auto',
      experienceMode: 'standard',
      resolvedExperienceMode: 'standard',
      hasDeveloperSignal: false,
      displayName: 'Carlos',
      loading: false,
      updateUserPreferences: async () => undefined,
      markDeveloperSignal: vi.fn(),
    }

    render(
      <I18nProvider initialLocale="en">
        <ThemeProvider>
          <UserPreferencesContext.Provider value={prefsValue}>
            <PulseLiveProvider client={client}>
              <MemoryRouter initialEntries={['/pulse/pulse-specialist']}>
                <LivePulseIdsProbe />
                <Routes>
                  <Route element={<WorkspaceShell client={client} />}>
                    <Route path="/pulse" element={<PulseWorkspacePage client={client} />} />
                    <Route path="/pulse/:pulseId" element={<PulseWorkspacePage client={client} />} />
                  </Route>
                </Routes>
              </MemoryRouter>
            </PulseLiveProvider>
          </UserPreferencesContext.Provider>
        </ThemeProvider>
      </I18nProvider>,
    )

    expect(await screen.findByText('Temp Specialist ready.')).toBeInTheDocument()
    expect(screen.getByTestId('live-pulse-ids')).toHaveTextContent('pulse-primary,pulse-specialist')

    // Open PulseStudioDrawer from header and delete the specialist Pulse
    fireEvent.click(screen.getByTestId('chat-pulse-settings-button'))
    expect(await screen.findByTestId('pulse-studio-drawer')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('pulse-studio-delete-button'))
    fireEvent.click(screen.getByTestId('pulse-studio-delete-confirm'))

    await waitFor(() => {
      expect(state.deletedPulseIds).toContain('pulse-specialist')
      expect(screen.getByTestId('live-pathname')).toHaveTextContent('/pulse')
      expect(screen.getByTestId('live-pulse-ids')).toHaveTextContent('pulse-primary')
      expect(screen.getByTestId('live-pulse-ids')).not.toHaveTextContent('pulse-specialist')
    })
    expect(await screen.findByText('Back to Primary Aura.')).toBeInTheDocument()
  })

  it('executes proactive quick action end-to-end inside ConversationPane/ChatMessageRow and reloads snapshot', async () => {
    const primary = makePulse({
      pulse_id: 'pulse-primary',
      is_primary: true,
      display_name: 'Nova',
      primary_conversation_id: 'conv-proactive-e2e',
    })

    const state: MockBackendState = {
      pulses: [primary],
      initiativesByPulse: { 'pulse-primary': [] },
      objectivesByPulse: { 'pulse-primary': [] },
      templates: [],
      feedCallCounts: {},
      conversationsById: {
        'conv-proactive-e2e': {
          conversation_id: 'conv-proactive-e2e',
          title: 'Nova',
          state: 'completed',
          mode: 'pulse',
          permission_mode: 'ask_permissions',
          provider: 'anthropic',
          model_id: 'claude-sonnet-4-6',
          messages: [
            {
              message_id: 'msg-proactive-e2e',
              sequence: 1,
              role: 'assistant',
              content: 'I spotted a login regression. Should I prepare a fix?',
              status: 'completed',
              retryable: false,
              attachments: [],
              command: null,
              turn_id: null,
              metadata: {
                proactive_actions: {
                  action_group_id: 'grp_e2e_1',
                  prompt: 'Choose next step',
                  options: [
                    { id: 'opt_approve', label: 'Yes, prepare fix', decision: 'approve', style: 'primary' },
                    { id: 'opt_skip', label: 'Not now', decision: 'reject', style: 'secondary' },
                  ],
                },
              },
            },
          ],
          turns: [],
          activities: [],
          activity_cursor: '0',
          workspace: {},
        },
      },
      onActionResolve: (_pulseId, body) => {
        // Mutate the conversation snapshot so reload reflects resolved state + follow-up message
        state.conversationsById!['conv-proactive-e2e'] = {
          ...state.conversationsById!['conv-proactive-e2e'],
          messages: [
            {
              message_id: 'msg-proactive-e2e',
              sequence: 1,
              role: 'assistant',
              content: 'I spotted a login regression. Should I prepare a fix?',
              status: 'completed',
              retryable: false,
              attachments: [],
              command: null,
              turn_id: null,
              metadata: {
                proactive_actions: {
                  action_group_id: 'grp_e2e_1',
                  prompt: 'Choose next step',
                  resolved_option_id: body.option_id,
                  execution_status: 'queued',
                  options: [
                    { id: 'opt_approve', label: 'Yes, prepare fix', decision: 'approve', style: 'primary' },
                    { id: 'opt_skip', label: 'Not now', decision: 'reject', style: 'secondary' },
                  ],
                },
              },
            },
            {
              message_id: 'msg-proactive-ack',
              sequence: 2,
              role: 'assistant',
              content: 'Queued the login regression fix.',
              status: 'completed',
              retryable: false,
              attachments: [],
              command: null,
              turn_id: null,
            },
          ],
        }
        return new Response(
          JSON.stringify({
            resolution_id: 'res_e2e_1',
            status: 'completed',
            execution_status: 'queued',
            dispatched: true,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      },
      lastDecisionPayloads: [],
      lastCreatePulsePayloads: [],
    }
    const client = createWorkspaceApiClient(state)

    renderPulseWorkspace({ client, initialEntry: '/pulse', locale: 'en' })

    const chip = await screen.findByTestId('proactive-action-chip-opt_approve')
    const getsBeforeClick = state.conversationGetCounts?.['conv-proactive-e2e'] ?? 0

    fireEvent.click(chip)

    await waitFor(() => {
      expect(state.actionResolvePayloads).toEqual([
        {
          pulseId: 'pulse-primary',
          body: {
            message_id: 'msg-proactive-e2e',
            group_id: 'grp_e2e_1',
            option_id: 'opt_approve',
            resolved_via: 'web',
          },
        },
      ])
    })

    // Snapshot reload occurred and updated thread is visible
    await waitFor(() => {
      expect(state.conversationGetCounts?.['conv-proactive-e2e'] ?? 0).toBeGreaterThan(
        getsBeforeClick,
      )
      expect(screen.getByText('Queued the login regression fix.')).toBeInTheDocument()
      expect(screen.getByTestId('proactive-action-resolved-pill')).toHaveTextContent(
        'Chosen: Yes, prepare fix',
      )
    })
  })

  it('preserves real route precedence in frontend/src/app/routes.tsx (/pulse/manage -> PulseManagePage, /pulse/:pulseId -> PulseWorkspacePage)', () => {
    const manageMatch = matchRoutes(routes, '/pulse/manage')
    expect(manageMatch).not.toBeNull()
    const manageLeaf = manageMatch![manageMatch!.length - 1]
    expect(manageLeaf.route.path).toBe('/pulse/manage')
    expect((manageLeaf.route.element as { type?: unknown })?.type).toBe(PulseManagePage)

    const specialistMatch = matchRoutes(routes, '/pulse/pulse-specialist')
    expect(specialistMatch).not.toBeNull()
    const specialistLeaf = specialistMatch![specialistMatch!.length - 1]
    expect(specialistLeaf.route.path).toBe('/pulse/:pulseId')
    expect(specialistLeaf.params.pulseId).toBe('pulse-specialist')
    expect((specialistLeaf.route.element as { type?: unknown })?.type).toBe(PulseWorkspacePage)

    const specialistManageMatch = matchRoutes(routes, '/pulse/pulse-specialist/manage')
    expect(specialistManageMatch).not.toBeNull()
    const specialistManageLeaf = specialistManageMatch![specialistManageMatch!.length - 1]
    expect(specialistManageLeaf.route.path).toBe('/pulse/:pulseId/manage')
    expect(specialistManageLeaf.params.pulseId).toBe('pulse-specialist')
    expect((specialistManageLeaf.route.element as { type?: unknown })?.type).toBe(PulseManagePage)

    const rootMatch = matchRoutes(routes, '/pulse')
    expect(rootMatch).not.toBeNull()
    const rootLeaf = rootMatch![rootMatch!.length - 1]
    expect(rootLeaf.route.path).toBe('/pulse')
    expect((rootLeaf.route.element as { type?: unknown })?.type).toBe(PulseWorkspacePage)
  })
})
