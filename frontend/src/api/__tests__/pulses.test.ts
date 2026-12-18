import { describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../client'
import { isPulseOrFriendMode, parseConversationReceipt } from '../conversations'
import {
  PULSE_TRAIT_BOUNDS,
  VALID_FEEDBACK_SIGNALS,
  createPulse,
  createPulseObjective,
  decidePulseInitiative,
  deletePulse,
  deletePulseMemory,
  ensurePulseConversation,
  getPulse,
  getPulseSoul,
  listPulseFeed,
  listPulseMemories,
  listPulseObjectives,
  listPulses,
  listPulseTemplates,
  parsePulseInitiative,
  reflectPulseNow,
  resolvePulseProactiveAction,
  syncPulseSoul,
  updatePulse,
  updatePulseObjective,
  updatePulseSoul,
} from '../pulses'
import { isPulseGlobalEventKind } from '../../features/realtime/globalEventsClient'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function makeClient(fetchImpl: typeof fetch): ApiClient {
  return new ApiClient({ fetchImpl, maxAttempts: 1 })
}

const SAMPLE_PULSE = {
  pulse_id: 'pls_main',
  user_id: 'usr_1',
  slug: 'main',
  is_primary: true,
  display_name: 'Pulse',
  user_nickname: 'Carlos',
  response_language: 'pt-BR',
  effective_response_language: 'pt-BR',
  response_language_auto_match: false,
  soul_markdown_path: '/data/users/usr_1/pulses/main/SOUL.md',
  soul_sha256: 'abc123',
  template_id: 'personal',
  role_summary: 'Primary companion',
  status: 'active',
  autonomy_level: 2,
  mascot_family: 'orb',
  mascot_preset: 'aura',
  mascot_config: { palette: 'aurora' },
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
  affinity_score: 42.5,
  current_mood: 'calm',
  style_notes: ['Be concise'],
  interaction_count: 14,
  scoped_project_ids: ['proj_1'],
  reflection_provider: null,
  reflection_model_id: null,
  daily_token_budget: 250000,
  tokens_used_today: 12000,
  check_interval_minutes: 15,
  deep_reflect_hours: 6,
  quiet_hours: { start: '23:00', end: '07:00' },
  primary_conversation_id: 'conv_pulse_1',
  pending_initiatives_count: 2,
  active_objectives_count: 3,
  suggested_objectives_count: 1,
  created_at: '2026-10-01T10:00:00Z',
  updated_at: '2026-10-01T12:00:00Z',
}

const SAMPLE_INITIATIVE = {
  initiative_id: 'init_1',
  user_id: 'usr_1',
  pulse_id: 'pls_main',
  objective_id: 'obj_1',
  project_id: 'proj_1',
  kind: 'code_preparation',
  state: 'awaiting_approval',
  urgency: 'immediate',
  title: 'Fix login redirect loop',
  summary_markdown: 'Prepared a targeted fix in branch `pulse/fix-login`.',
  why_now: 'Error rate spiked in the last 30 minutes.',
  dedupe_key: 'fix-login-redirect',
  scores: { relevance: 0.92, urgency: 0.88, composite: 0.90 },
  composite_score: 0.90,
  orchestrated_conversation_id: 'conv_code_99',
  worktree_branch: 'pulse/fix-login',
  agents_involved: ['planner', 'coder'],
  topic_tags: ['auth', 'frontend'],
  tokens_spent: 4200,
  tainted: true,
  actions_schema: [{ kind: 'approve', label: 'Approve & run' }],
  resolved_via: null,
  resolved_at: null,
  snoozed_until: null,
  created_at: '2026-10-01T11:30:00Z',
  updated_at: '2026-10-01T11:35:00Z',
}

const SAMPLE_OBJECTIVE = {
  objective_id: 'obj_1',
  user_id: 'usr_1',
  pulse_id: 'pls_main',
  project_id: 'proj_1',
  title: 'Ship Orin 1.0',
  description: 'Deliver the unified Pulse workspace.',
  source_kind: 'declared',
  status: 'suggested',
  priority: 'high',
  horizon: 'short_term',
  autonomy_override: 2,
  freshness_score: 0.95,
  target_date: '2026-12-31T00:00:00Z',
  created_at: '2026-10-01T10:00:00Z',
  updated_at: '2026-10-01T10:00:00Z',
}

describe('pulses API contracts and constants', () => {
  it('exports the 7 canonical trait bounds with candor floor >= 0.50 and strict feedback signals', () => {
    expect(Object.keys(PULSE_TRAIT_BOUNDS)).toEqual([
      'warmth',
      'humor',
      'sarcasm',
      'formality',
      'verbosity',
      'candor',
      'energy',
    ])
    expect(PULSE_TRAIT_BOUNDS.candor.min).toBe(0.5)
    expect(PULSE_TRAIT_BOUNDS.warmth).toEqual({ min: 0.3, max: 0.95, defaultValue: 0.72 })
    expect(VALID_FEEDBACK_SIGNALS).toEqual([
      'approve',
      'helpful',
      'not_relevant',
      'too_frequent',
      'snooze',
      'reject',
      'cancel',
      'conversational',
    ])
  })

  it('parses pulse mode in conversations and recognizes pulse SSE events', () => {
    const receipt = parseConversationReceipt({
      conversation_id: 'conv_p1',
      title: 'Pulse',
      turn_id: 'turn_1',
      message_id: 'msg_1',
      state: 'running',
      mode: 'pulse',
    })
    expect(receipt.mode).toBe('pulse')
    expect(isPulseOrFriendMode('pulse')).toBe(true)
    expect(isPulseOrFriendMode('friend')).toBe(true)
    expect(isPulseOrFriendMode('chat')).toBe(false)
    expect(isPulseOrFriendMode('code')).toBe(false)
    expect(isPulseGlobalEventKind('pulse.initiative.created')).toBe(true)
    expect(isPulseGlobalEventKind('pulse.objective.suggested')).toBe(true)
    expect(isPulseGlobalEventKind('activity.updated')).toBe(false)
  })

  it('calls listPulses, getPulse (with soul_sync + audit_events), createPulse, updatePulse, deletePulse, and listPulseTemplates', async () => {
    const fetchImpl = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({ items: [SAMPLE_PULSE], user_preferred_language: 'pt-BR', ui_locale: 'pt-BR', templates: [{ template_id: 'engineering', display_name_default: 'Eng' }] }))
      .mockResolvedValueOnce(jsonResponse({
        pulse: SAMPLE_PULSE,
        objectives: [SAMPLE_OBJECTIVE],
        budget: { daily_token_budget: 250000, tokens_used_today: 12000, tokens_remaining_today: 238000, tokens_usage_date: '2026-10-01' },
        soul_sync: { path: '/tmp/SOUL.md', exists: true, sha256: 'abc123' },
        audit_events: [{ id: 7, user_id: 'usr_1', pulse_id: 'pls_main', event_type: 'pulse.cycle.skipped', payload: { reason: 'quiet_hours' }, created_at: '2026-10-01T02:00:00Z' }],
      }))
      .mockResolvedValueOnce(jsonResponse({ pulse: { ...SAMPLE_PULSE, pulse_id: 'pls_2', slug: 'ops', is_primary: false } }, 201))
      .mockResolvedValueOnce(jsonResponse({ pulse: { ...SAMPLE_PULSE, status: 'paused' } }))
      .mockResolvedValueOnce(jsonResponse({ pulse_id: 'pls_2', slug: 'ops', deleted: true }))
      .mockResolvedValueOnce(jsonResponse({ templates: [{ template_id: 'finance', display_name_default: 'Finance' }] }))

    const client = makeClient(fetchImpl)

    const listed = await listPulses(client, { includeTemplates: true })
    expect(listed.items).toHaveLength(1)
    expect(listed.templates?.[0].template_id).toBe('engineering')
    expect(String(fetchImpl.mock.calls[0][0])).toContain('/v1/pulses?include_templates=true')

    const detail = await getPulse(client, 'pls_main', { includeAudit: true, auditLimit: 10 })
    expect(detail.soul_sync).toEqual({ path: '/tmp/SOUL.md', exists: true, sha256: 'abc123' })
    expect(detail.audit_events).toHaveLength(1)
    expect(detail.audit_events[0].event_type).toBe('pulse.cycle.skipped')
    expect(detail.audit_events[0].payload).toEqual({ reason: 'quiet_hours' })
    expect(String(fetchImpl.mock.calls[1][0])).toContain('/v1/pulses/pls_main?include_audit=true&audit_limit=10')

    const created = await createPulse(client, { from_prompt: 'Watch my budget' })
    expect(created.pulse_id).toBe('pls_2')
    expect(fetchImpl.mock.calls[2][1]?.method).toBe('POST')

    const updated = await updatePulse(client, 'pls_main', { status: 'paused' })
    expect(updated.status).toBe('paused')
    expect(fetchImpl.mock.calls[3][1]?.method).toBe('PATCH')

    const deleted = await deletePulse(client, 'pls_2')
    expect(deleted).toEqual({ pulse_id: 'pls_2', slug: 'ops', deleted: true })
    expect(fetchImpl.mock.calls[4][1]?.method).toBe('DELETE')

    const templates = await listPulseTemplates(client)
    expect(templates[0].template_id).toBe('finance')
  })

  it('calls feed, initiative decision (with orchestrated_conversation_id & tainted), and objectives CRUD', async () => {
    const fetchImpl = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({ items: [SAMPLE_INITIATIVE], next_cursor: 'cur_2' }))
      .mockResolvedValueOnce(jsonResponse({
        initiative: { ...SAMPLE_INITIATIVE, state: 'approved' },
        decision: 'approve',
        feedback: { signal_kind: 'approve' },
        dispatched: true,
      }))
      .mockResolvedValueOnce(jsonResponse({ items: [SAMPLE_OBJECTIVE] }))
      .mockResolvedValueOnce(jsonResponse({ objective: SAMPLE_OBJECTIVE }, 201))
      .mockResolvedValueOnce(jsonResponse({ objective: { ...SAMPLE_OBJECTIVE, status: 'active' } }))

    const client = makeClient(fetchImpl)

    const feed = await listPulseFeed(client, { pulseId: 'pls_main', state: 'awaiting_approval', limit: 15, cursor: 'cur_1' })
    expect(feed.next_cursor).toBe('cur_2')
    expect(feed.items[0].orchestrated_conversation_id).toBe('conv_code_99')
    expect(feed.items[0].tainted).toBe(true)
    expect(feed.items[0].worktree_branch).toBe('pulse/fix-login')
    expect(String(fetchImpl.mock.calls[0][0])).toContain('/v1/pulses/feed?pulse_id=pls_main&state=awaiting_approval&cursor=cur_1&limit=15')

    const decision = await decidePulseInitiative(client, 'init_1', {
      decision: 'approve',
      signal_kind: 'approve',
      dispatch: true,
    })
    expect(decision.dispatched).toBe(true)
    expect(decision.initiative.state).toBe('approved')
    expect(String(fetchImpl.mock.calls[1][0])).toContain('/v1/pulses/initiatives/init_1/decision')

    const objectives = await listPulseObjectives(client, { pulseId: 'pls_main', status: 'suggested' })
    expect(objectives).toHaveLength(1)
    expect(String(fetchImpl.mock.calls[2][0])).toContain('/v1/pulses/objectives?pulse_id=pls_main&status=suggested')

    const createdObj = await createPulseObjective(client, { pulse_id: 'pls_main', title: 'Ship Orin 1.0' })
    expect(createdObj.objective_id).toBe('obj_1')

    const patchedObj = await updatePulseObjective(client, 'obj_1', { confirm: true, priority: 'critical' })
    expect(patchedObj.status).toBe('active')
    expect(fetchImpl.mock.calls[4][1]?.method).toBe('PATCH')
    expect(String(fetchImpl.mock.calls[4][0])).toContain('/v1/pulses/objectives/obj_1')
  })

  it('calls conversation/ensure, reflect-now, soul GET/PUT/sync (with clamped), and memories GET/DELETE', async () => {
    const fetchImpl = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({
        conversation_id: 'conv_pulse_1',
        title: 'Pulse',
        mode: 'pulse',
        conversation: { conversation_id: 'conv_pulse_1', title: 'Pulse', mode: 'pulse' },
        pulse: SAMPLE_PULSE,
      }))
      .mockResolvedValueOnce(jsonResponse({
        cycle: {
          pulse_id: 'pls_main',
          status: 'completed',
          delta_count: 3,
          llm_called: true,
          initiatives_created: ['init_1'],
          objectives_suggested: [],
          tokens_spent: 1500,
          skipped_reason: null,
          tainted: false,
        },
      }))
      .mockResolvedValueOnce(jsonResponse({ pulse: SAMPLE_PULSE }))
      .mockResolvedValueOnce(jsonResponse({
        pulse_id: 'pls_main',
        path: '/tmp/SOUL.md',
        sha256: 'sha_1',
        content: '---\ncandor: 0.75\n---\n# Pulse\n',
      }))
      .mockResolvedValueOnce(jsonResponse({
        pulse: { ...SAMPLE_PULSE, traits: { ...SAMPLE_PULSE.traits, candor: 0.5 } },
        soul: {
          pulse_id: 'pls_main',
          path: '/tmp/SOUL.md',
          sha256: 'sha_2',
          content: '---\ntraits:\n  candor: 0.50\n---\n# Pulse\n',
          clamped: true,
        },
      }))
      .mockResolvedValueOnce(jsonResponse({
        pulse_id: 'pls_main',
        items: [{ id: 'mem_1', memory_id: 'mem_1', kind: 'episodic', fact: 'Likes espresso', content: 'Likes espresso', salience: 0.8, importance: 0.8, emotion_tag: 'warm', created_at: '2026-10-01T10:00:00Z' }],
      }))
      .mockResolvedValueOnce(jsonResponse({ pulse_id: 'pls_main', memory_id: 'mem_1', deleted: true }))

    const client = makeClient(fetchImpl)

    const conv = await ensurePulseConversation(client, 'pls_main')
    expect(conv.conversation_id).toBe('conv_pulse_1')
    expect(conv.mode).toBe('pulse')
    expect(String(fetchImpl.mock.calls[0][0])).toContain('/v1/pulses/pls_main/conversation/ensure')

    const cycle = await reflectPulseNow(client, 'pls_main', { deep: true })
    expect(cycle.delta_count).toBe(3)
    expect(cycle.initiatives_created).toEqual(['init_1'])
    expect(JSON.parse(String(fetchImpl.mock.calls[1][1]?.body))).toEqual({ deep: true })
    expect(String(fetchImpl.mock.calls[1][0])).toContain('/v1/pulses/pls_main/reflect-now')

    const synced = await syncPulseSoul(client, 'pls_main')
    expect(synced.pulse_id).toBe('pls_main')
    expect(String(fetchImpl.mock.calls[2][0])).toContain('/v1/pulses/pls_main/soul/sync')

    const soulDoc = await getPulseSoul(client, 'pls_main')
    expect(soulDoc.sha256).toBe('sha_1')
    expect(String(fetchImpl.mock.calls[3][0])).toContain('/v1/pulses/pls_main/soul')

    const soulUpdated = await updatePulseSoul(client, 'pls_main', '---\ntraits:\n  candor: 0.1\n---\n# Pulse\n')
    expect(soulUpdated.soul.clamped).toBe(true)
    expect(soulUpdated.pulse.traits.candor).toBe(0.5)
    expect(fetchImpl.mock.calls[4][1]?.method).toBe('PUT')

    const memories = await listPulseMemories(client, 'pls_main', { limit: 25 })
    expect(memories.items).toHaveLength(1)
    expect(memories.items[0].fact).toBe('Likes espresso')
    expect(String(fetchImpl.mock.calls[5][0])).toContain('/v1/pulses/pls_main/memories?limit=25')

    const deletedMem = await deletePulseMemory(client, 'pls_main', 'mem_1')
    expect(deletedMem).toEqual({ pulse_id: 'pls_main', memory_id: 'mem_1', deleted: true })
    expect(fetchImpl.mock.calls[6][1]?.method).toBe('DELETE')
    expect(String(fetchImpl.mock.calls[6][0])).toContain('/v1/pulses/pls_main/memories/mem_1')
  })

  it('supports feed_item initiative kind and resolvePulseProactiveAction', async () => {
    const parsedFeedItem = parsePulseInitiative({
      ...SAMPLE_INITIATIVE,
      initiative_id: 'init_feed_1',
      kind: 'feed_item',
      state: 'ready',
    })
    expect(parsedFeedItem.kind).toBe('feed_item')

    const fetchImpl = vi.fn<typeof fetch>(async () =>
      jsonResponse({
        resolution_id: 'res_1',
        status: 'resolved',
        execution_status: 'queued',
        dispatched: true,
        idempotent_replay: false,
      }),
    )
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })
    const res = await resolvePulseProactiveAction(client, 'pls_main', {
      message_id: 'msg_1',
      group_id: 'grp_1',
      option_id: 'opt_1',
    })

    expect(res.resolution_id).toBe('res_1')
    expect(res.execution_status).toBe('queued')
    expect(res.dispatched).toBe(true)
    expect(String(fetchImpl.mock.calls[0][0])).toContain('/v1/pulses/pls_main/actions/resolve')
    expect(JSON.parse(String(fetchImpl.mock.calls[0][1]?.body))).toEqual({
      message_id: 'msg_1',
      group_id: 'grp_1',
      option_id: 'opt_1',
      resolved_via: 'web',
    })
  })

  it('sends mascot_family: plush directly on createPulse/updatePulse and never retries with mascot on 400/422 (M4)', async () => {
    const fetchOk = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse(
          {
            pulse: {
              ...SAMPLE_PULSE,
              mascot_family: 'plush',
              mascot_preset: 'cloud',
              mascot_config: { mascot_family: 'plush', plush_preset: 'cloud' },
            },
          },
          201,
        ),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          pulse: {
            ...SAMPLE_PULSE,
            mascot_family: 'plush',
            mascot_preset: 'frog',
            mascot_config: { mascot_family: 'plush', plush_preset: 'frog' },
          },
        }),
      )

    const okClient = makeClient(fetchOk)
    const created = await createPulse(okClient, {
      display_name: 'Ameixa',
      mascot_family: 'plush',
      mascot_preset: 'cloud',
    })
    expect(created.mascot_family).toBe('plush')
    expect(created.mascot_preset).toBe('cloud')
    expect(fetchOk).toHaveBeenCalledTimes(1)
    expect(JSON.parse(String(fetchOk.mock.calls[0][1]?.body))).toMatchObject({
      mascot_family: 'plush',
      mascot_preset: 'cloud',
      mascot_config: { mascot_family: 'plush', plush_preset: 'cloud' },
    })

    const updated = await updatePulse(okClient, 'pls_main', {
      mascot_family: 'plush',
      mascot_preset: 'frog',
    })
    expect(updated.mascot_family).toBe('plush')
    expect(updated.mascot_preset).toBe('frog')
    expect(fetchOk).toHaveBeenCalledTimes(2)

    const fetch422 = vi.fn<typeof fetch>(async () =>
      jsonResponse({ error: { code: 'validation_error', message: 'Invalid field' } }, 422),
    )
    const errClient = makeClient(fetch422)
    await expect(
      createPulse(errClient, {
        display_name: 'Bad',
        mascot_family: 'plush',
        mascot_preset: 'cloud',
      }),
    ).rejects.toThrow()
    expect(fetch422).toHaveBeenCalledTimes(1)

    await expect(
      updatePulse(errClient, 'pls_main', {
        mascot_family: 'plush',
        mascot_preset: 'sunny',
      }),
    ).rejects.toThrow()
    expect(fetch422).toHaveBeenCalledTimes(2)
  })
})
