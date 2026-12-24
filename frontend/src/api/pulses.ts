import type { ApiClient } from './client'
import { invalidResponseError } from './errors'
import { DEFAULT_PLUSH_PRESET, isPlushPreset } from '../components/PulseAvatar/types'

export type PulseStatus = 'active' | 'paused' | 'sleeping' | 'quota_limited'
export type PulseMascotFamily = 'plush' | 'orb' | 'mascot'

export type PulseLastCycleOutcome = 'silent' | 'delivered' | 'skipped' | 'failed'

export type PulseLastCycle = {
  at: string
  outcome: PulseLastCycleOutcome
  note?: string | null
}

export type PulseTraitKey =
  | 'warmth'
  | 'humor'
  | 'sarcasm'
  | 'formality'
  | 'verbosity'
  | 'candor'
  | 'energy'

export type PulseTraitBound = {
  readonly min: number
  readonly max: number
  readonly defaultValue: number
}

export const PULSE_TRAIT_BOUNDS: Readonly<Record<PulseTraitKey, PulseTraitBound>> = {
  warmth: { min: 0.30, max: 0.95, defaultValue: 0.72 },
  humor: { min: 0.10, max: 0.90, defaultValue: 0.55 },
  sarcasm: { min: 0.00, max: 0.75, defaultValue: 0.30 },
  formality: { min: 0.05, max: 0.85, defaultValue: 0.25 },
  verbosity: { min: 0.15, max: 0.80, defaultValue: 0.45 },
  candor: { min: 0.50, max: 0.95, defaultValue: 0.75 },
  energy: { min: 0.20, max: 0.90, defaultValue: 0.60 },
}

export const VALID_FEEDBACK_SIGNALS = [
  'approve',
  'helpful',
  'not_relevant',
  'too_frequent',
  'snooze',
  'reject',
  'cancel',
  'conversational',
] as const

export type PulseFeedbackSignalKind = (typeof VALID_FEEDBACK_SIGNALS)[number]

export type PulseInitiativeKind =
  | 'discovery'
  | 'proposal'
  | 'investigation'
  | 'code_preparation'
  | 'blocked_followup'
  | 'objective_suggestion'
  | 'daily_digest'
  | 'feed_item'

export type PulseInitiativeState =
  | 'evaluating'
  | 'running'
  | 'awaiting_approval'
  | 'ready'
  | 'approved'
  | 'rejected'
  | 'snoozed'
  | 'cancelled'
  | 'failed'

export type PulseInitiativeUrgency = 'immediate' | 'normal' | 'digest'

export const PULSE_SESSION_PERMISSION_MODES = [
  'full_autonomy',
  'accept_edits',
  'ask_permissions',
  'plan_mode',
] as const

export type PulseSessionPermissionMode = (typeof PULSE_SESSION_PERMISSION_MODES)[number]

export function parseSessionPermissionMode(value: unknown): PulseSessionPermissionMode | null {
  return PULSE_SESSION_PERMISSION_MODES.find((mode) => mode === value) ?? null
}

export type PulseInstance = {
  pulse_id: string
  user_id: string
  slug: string
  is_primary: boolean
  display_name: string
  user_nickname: string | null
  response_language: string | null
  effective_response_language?: string
  response_language_auto_match?: boolean
  soul_markdown_path?: string | null
  soul_sha256?: string | null
  template_id: string | null
  role_summary: string | null
  status: PulseStatus
  autonomy_level: number
  /** Mode of the sessions the person tells this Pulse to run; null = automatic. Absent on older servers. */
  session_permission_mode?: PulseSessionPermissionMode | null
  mascot_family: PulseMascotFamily
  mascot_preset: string
  mascot_config: Record<string, unknown>
  traits: Record<string, number>
  bond_stage: string
  affinity_score: number
  current_mood: string
  style_notes: string[]
  interaction_count: number
  scoped_project_ids: string[]
  reflection_provider: string | null
  reflection_model_id: string | null
  daily_token_budget: number
  tokens_used_today: number
  check_interval_minutes: number
  deep_reflect_hours: number
  quiet_hours: Record<string, unknown> | null
  primary_conversation_id: string | null
  pending_initiatives_count: number
  /** Only what waits on the person (approval or a ready proposal); absent on older servers. */
  awaiting_user_initiatives_count?: number
  active_objectives_count: number
  suggested_objectives_count: number
  last_cycle?: PulseLastCycle | null
  created_at: string | null
  updated_at: string | null
}

export type PulseTemplate = {
  template_id: string
  display_name_default: string
  role_summary: string
  mascot_family: PulseMascotFamily
  mascot_preset: string
  mascot_config: Record<string, unknown>
  daily_token_budget: number
  autonomy_level: number
  traits: Record<string, number>
  default_collectors: string[]
  check_interval_minutes: number
  deep_reflect_hours: number
}

export type PulseObjective = {
  objective_id: string
  user_id: string
  pulse_id: string
  project_id: string | null
  title: string
  description: string
  source_kind: string
  status: string
  priority: string
  horizon: string
  autonomy_override: number | null
  freshness_score: number
  target_date: string | null
  created_at: string | null
  updated_at: string | null
}

export type PulseInitiative = {
  initiative_id: string
  user_id: string
  pulse_id: string
  objective_id: string | null
  project_id: string | null
  kind: PulseInitiativeKind
  state: PulseInitiativeState
  urgency: PulseInitiativeUrgency
  title: string
  summary_markdown: string
  why_now: string
  dedupe_key: string
  scores: Record<string, number>
  composite_score: number
  orchestrated_conversation_id: string | null
  worktree_branch: string | null
  agents_involved: string[]
  topic_tags: string[]
  tokens_spent: number
  tainted: boolean
  actions_schema: Array<Record<string, unknown>>
  resolved_via: string | null
  resolved_at: string | null
  snoozed_until: string | null
  created_at: string | null
  updated_at: string | null
  /** Informational report already delivered in the Pulse chat; it never enters the initiatives feed. */
  chat_only?: boolean
}

export type PulseAuditEvent = {
  id: number
  user_id: string
  pulse_id: string
  event_type: string
  payload: Record<string, unknown>
  created_at: string | null
}

export type PulseSoulSyncStatus = {
  path: string
  exists: boolean
  sha256: string | null
}

export type PulseSoulDocument = {
  pulse_id: string
  path: string
  sha256: string
  content: string
  clamped?: boolean
}

export type PulseSoulUpdateResponse = {
  pulse: PulseInstance
  soul: PulseSoulDocument & { clamped: boolean }
}

export type PulseMemoryEntry = {
  id: string
  memory_id: string
  kind: string
  fact: string
  content: string
  salience: number
  importance: number
  emotion_tag: string | null
  created_at: string
}

export type PulseCycleResult = {
  pulse_id: string
  status: string
  delta_count: number
  llm_called: boolean
  initiatives_created: string[]
  objectives_suggested: string[]
  tokens_spent: number
  skipped_reason: string | null
  tainted: boolean
}

export type PulseConversationResult = {
  conversation_id: string
  title: string
  mode: string
  pulse: PulseInstance
  conversation: Record<string, unknown>
}

export type ListPulsesResponse = {
  items: PulseInstance[]
  userPreferredLanguage: string | null
  uiLocale: string | null
  templates?: PulseTemplate[]
}

export type PulseDetailResponse = {
  pulse: PulseInstance
  objectives: PulseObjective[]
  budget: {
    daily_token_budget: number
    tokens_used_today: number
    tokens_remaining_today: number
    tokens_usage_date: string | null
  } | null
  soul_sync: PulseSoulSyncStatus | null
  audit_events: PulseAuditEvent[]
}

export type CreatePulseInput = {
  display_name?: string | null
  slug?: string | null
  template_id?: string | null
  from_prompt?: string | null
  role_summary?: string | null
  response_language?: string | null
  user_nickname?: string | null
  autonomy_level?: number
  mascot_family?: PulseMascotFamily
  mascot_preset?: string
  mascot_config?: Record<string, unknown>
  traits?: Record<string, number>
  scoped_project_ids?: string[]
  daily_token_budget?: number
  check_interval_minutes?: number
  deep_reflect_hours?: number
  quiet_hours?: Record<string, unknown> | null
  reflection_provider?: string | null
  reflection_model_id?: string | null
}

export type UpdatePulseInput = {
  display_name?: string
  user_nickname?: string | null
  response_language?: string | null
  role_summary?: string | null
  status?: PulseStatus
  autonomy_level?: number
  session_permission_mode?: PulseSessionPermissionMode | null
  mascot_family?: PulseMascotFamily
  mascot_preset?: string
  mascot_config?: Record<string, unknown>
  traits?: Record<string, number>
  bond_stage?: string
  affinity_score?: number
  current_mood?: string
  style_notes?: string[]
  scoped_project_ids?: string[]
  reflection_provider?: string | null
  reflection_model_id?: string | null
  daily_token_budget?: number
  check_interval_minutes?: number
  deep_reflect_hours?: number
  quiet_hours?: Record<string, unknown> | null
}

export type CreatePulseObjectiveInput = {
  pulse_id?: string | null
  title: string
  description?: string
  project_id?: string | null
  priority?: 'critical' | 'high' | 'normal' | 'low'
  horizon?: 'short_term' | 'mid_term' | 'long_term' | 'ongoing'
  autonomy_override?: number | null
  target_date?: string | null
}

export type UpdatePulseObjectiveInput = {
  title?: string
  description?: string
  project_id?: string | null
  status?: 'suggested' | 'active' | 'paused' | 'completed' | 'archived'
  priority?: 'critical' | 'high' | 'normal' | 'low'
  horizon?: 'short_term' | 'mid_term' | 'long_term' | 'ongoing'
  autonomy_override?: number | null
  target_date?: string | null
  confirm?: boolean
}

export type InitiativeDecisionInput = {
  decision: 'approve' | 'reject' | 'snooze' | 'cancel' | 'feedback'
  resolved_via?: string
  snooze_minutes?: number
  snoozed_until?: string
  signal_kind?: PulseFeedbackSignalKind
  note?: string
  dispatch?: boolean
}

export type InitiativeDecisionResponse = {
  initiative: PulseInitiative
  decision: InitiativeDecisionInput['decision']
  feedback: Record<string, unknown>
  dispatched: boolean
}

export type ListPulseFeedParams = {
  pulseId?: string | null
  state?: string | null
  projectId?: string | null
  cursor?: string | null
  limit?: number
  signal?: AbortSignal
}

export type ListPulseFeedResponse = {
  items: PulseInitiative[]
  next_cursor: string | null
}

export type ListPulseObjectivesParams = {
  pulseId?: string | null
  status?: string | null
  projectId?: string | null
  signal?: AbortSignal
}

export type ListPulseMemoriesResponse = {
  pulse_id: string
  items: PulseMemoryEntry[]
  memories: PulseMemoryEntry[]
}

export type DeletePulseResult = {
  pulse_id: string
  slug: string
  deleted: boolean
}

export type DeletePulseMemoryResult = {
  pulse_id: string
  memory_id: string
  deleted: boolean
}

export type ProactiveActionDecision = 'approve' | 'reject' | 'snooze'
export type ProactiveActionStyle = 'primary' | 'secondary'

export type ProactiveActionOption = {
  id: string
  label: string
  decision?: ProactiveActionDecision
  action_type?: string
  style?: ProactiveActionStyle
  payload?: Record<string, unknown>
}

export type ProactiveActionGroup = {
  action_group_id: string
  initiative_id?: string | null
  objective_id?: string | null
  prompt?: string | null
  options: ProactiveActionOption[]
  resolved_option_id?: string | null
  resolved_at?: string | null
  resolved_via?: string | null
  resolved_by_message_id?: string | null
  execution_status?: 'approved' | 'queued' | 'running' | 'failed' | null
}

export type PulseLinkPreviewItem = {
  url: string
  domain: string
  title: string
  description?: string | null
  thumbnail_library_item_id?: string | null
}

export type ResolveProactiveActionInput = {
  message_id: string
  group_id: string
  option_id: string
  resolved_via?: 'web' | 'desktop' | 'android' | 'mobile' | 'discord' | 'api'
}

export type ResolveProactiveActionResponse = {
  resolution_id: string
  status?: string
  execution_status?: 'approved' | 'queued' | 'running' | 'failed' | null
  dispatched?: boolean
  idempotent_replay?: boolean
  messages?: Array<Record<string, unknown>>
  initiative?: PulseInitiative | null
  objective?: PulseObjective | null
}

const VALID_INITIATIVE_KINDS = new Set<PulseInitiativeKind>([
  'discovery',
  'proposal',
  'investigation',
  'code_preparation',
  'blocked_followup',
  'objective_suggestion',
  'daily_digest',
  'feed_item',
])

const VALID_INITIATIVE_STATES = new Set<PulseInitiativeState>([
  'evaluating',
  'running',
  'awaiting_approval',
  'ready',
  'approved',
  'rejected',
  'snoozed',
  'cancelled',
  'failed',
])

const VALID_INITIATIVE_URGENCIES = new Set<PulseInitiativeUrgency>([
  'immediate',
  'normal',
  'digest',
])

function asRecord(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw invalidResponseError()
  }
  return value as Record<string, unknown>
}

function asOptionalRecord(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {}
  return value as Record<string, unknown>
}

function asNullableString(value: unknown): string | null {
  return typeof value === 'string' && value.length > 0 ? value : null
}

function asStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value.filter((item): item is string => typeof item === 'string')
}

function asRecordArray(value: unknown): Array<Record<string, unknown>> {
  if (!Array.isArray(value)) return []
  return value.filter(
    (item): item is Record<string, unknown> =>
      Boolean(item) && typeof item === 'object' && !Array.isArray(item),
  )
}

function asNumberRecord(value: unknown): Record<string, number> {
  const raw = asOptionalRecord(value)
  const out: Record<string, number> = {}
  for (const [k, v] of Object.entries(raw)) {
    if (typeof v === 'number' && Number.isFinite(v)) {
      out[k] = v
    }
  }
  return out
}

function asNumber(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback
}

function parseStatus(value: unknown): PulseStatus {
  if (value === 'active' || value === 'paused' || value === 'sleeping' || value === 'quota_limited') {
    return value
  }
  return 'active'
}

function parseMascotFamily(value: unknown): PulseMascotFamily {
  if (value === 'plush') return 'plush'
  return value === 'mascot' ? 'mascot' : 'orb'
}

function resolvePersistedMascot(
  rawFamily: unknown,
  rawPreset: unknown,
  rawConfig: Record<string, unknown>,
): { family: PulseMascotFamily; preset: string } {
  if (rawFamily === 'plush') {
    const preset = isPlushPreset(rawPreset)
      ? rawPreset
      : isPlushPreset(rawConfig.plush_preset)
        ? rawConfig.plush_preset
        : DEFAULT_PLUSH_PRESET
    return { family: 'plush', preset }
  }
  if (isPlushPreset(rawConfig.plush_preset)) {
    return { family: 'plush', preset: rawConfig.plush_preset }
  }
  if (rawConfig.mascot_family === 'plush') {
    return {
      family: 'plush',
      preset: isPlushPreset(rawPreset) ? rawPreset : DEFAULT_PLUSH_PRESET,
    }
  }
  if (isPlushPreset(rawPreset)) {
    return { family: 'plush', preset: rawPreset }
  }
  return {
    family: parseMascotFamily(rawFamily),
    preset: typeof rawPreset === 'string' && rawPreset ? rawPreset : 'aura',
  }
}

function parseLastCycle(value: unknown): PulseLastCycle | null | undefined {
  if (value === undefined) return undefined
  if (value === null) return null
  if (typeof value !== 'object' || Array.isArray(value)) return undefined
  const record = value as Record<string, unknown>
  if (typeof record.at !== 'string' || !record.at) return undefined
  const rawOutcome = record.outcome
  const outcome: PulseLastCycleOutcome =
    rawOutcome === 'silent' ||
    rawOutcome === 'delivered' ||
    rawOutcome === 'skipped' ||
    rawOutcome === 'failed'
      ? rawOutcome
      : 'silent'
  return {
    at: record.at,
    outcome,
    note: asNullableString(record.note),
  }
}

function parseInitiativeKind(value: unknown): PulseInitiativeKind {
  if (typeof value === 'string' && VALID_INITIATIVE_KINDS.has(value as PulseInitiativeKind)) {
    return value as PulseInitiativeKind
  }
  return 'proposal'
}

function parseInitiativeState(value: unknown): PulseInitiativeState {
  if (typeof value === 'string' && VALID_INITIATIVE_STATES.has(value as PulseInitiativeState)) {
    return value as PulseInitiativeState
  }
  return 'ready'
}

function parseInitiativeUrgency(value: unknown): PulseInitiativeUrgency {
  if (typeof value === 'string' && VALID_INITIATIVE_URGENCIES.has(value as PulseInitiativeUrgency)) {
    return value as PulseInitiativeUrgency
  }
  return 'normal'
}

export function parsePulseInstance(value: unknown): PulseInstance {
  const data = asRecord(value)
  if (typeof data.pulse_id !== 'string' || typeof data.slug !== 'string') {
    throw invalidResponseError()
  }
  const rawConfig = asOptionalRecord(data.mascot_config)
  const resolvedMascot = resolvePersistedMascot(
    data.mascot_family,
    data.mascot_preset,
    rawConfig,
  )
  const parsedLastCycle = parseLastCycle(data.last_cycle)
  const instance: PulseInstance = {
    pulse_id: data.pulse_id,
    user_id: typeof data.user_id === 'string' ? data.user_id : '',
    slug: data.slug,
    is_primary: data.is_primary === true,
    display_name: typeof data.display_name === 'string' && data.display_name ? data.display_name : 'Pulse',
    user_nickname: asNullableString(data.user_nickname),
    response_language: asNullableString(data.response_language),
    template_id: asNullableString(data.template_id),
    role_summary: asNullableString(data.role_summary),
    status: parseStatus(data.status),
    autonomy_level: asNumber(data.autonomy_level, 2),
    session_permission_mode: parseSessionPermissionMode(data.session_permission_mode),
    mascot_family: resolvedMascot.family,
    mascot_preset: resolvedMascot.preset,
    mascot_config: rawConfig,
    traits: asNumberRecord(data.traits),
    bond_stage: typeof data.bond_stage === 'string' ? data.bond_stage : 'buddy',
    affinity_score: asNumber(data.affinity_score, 25),
    current_mood: typeof data.current_mood === 'string' ? data.current_mood : 'calm',
    style_notes: asStringArray(data.style_notes),
    interaction_count: asNumber(data.interaction_count, 0),
    scoped_project_ids: asStringArray(data.scoped_project_ids),
    reflection_provider: asNullableString(data.reflection_provider),
    reflection_model_id: asNullableString(data.reflection_model_id),
    daily_token_budget: asNumber(data.daily_token_budget, 250000),
    tokens_used_today: asNumber(data.tokens_used_today, 0),
    check_interval_minutes: asNumber(data.check_interval_minutes, 15),
    deep_reflect_hours: asNumber(data.deep_reflect_hours, 6),
    quiet_hours:
      data.quiet_hours && typeof data.quiet_hours === 'object' && !Array.isArray(data.quiet_hours)
        ? (data.quiet_hours as Record<string, unknown>)
        : null,
    primary_conversation_id: asNullableString(data.primary_conversation_id),
    pending_initiatives_count: asNumber(data.pending_initiatives_count, 0),
    ...(typeof data.awaiting_user_initiatives_count === 'number'
      ? { awaiting_user_initiatives_count: asNumber(data.awaiting_user_initiatives_count, 0) }
      : {}),
    active_objectives_count: asNumber(data.active_objectives_count, 0),
    suggested_objectives_count: asNumber(data.suggested_objectives_count, 0),
    ...(parsedLastCycle !== undefined ? { last_cycle: parsedLastCycle } : {}),
    created_at: asNullableString(data.created_at),
    updated_at: asNullableString(data.updated_at),
  }
  if (typeof data.effective_response_language === 'string') {
    instance.effective_response_language = data.effective_response_language
  }
  if (typeof data.response_language_auto_match === 'boolean') {
    instance.response_language_auto_match = data.response_language_auto_match
  }
  if (typeof data.soul_markdown_path === 'string' || data.soul_markdown_path === null) {
    instance.soul_markdown_path = asNullableString(data.soul_markdown_path)
  }
  if (typeof data.soul_sha256 === 'string' || data.soul_sha256 === null) {
    instance.soul_sha256 = asNullableString(data.soul_sha256)
  }
  return instance
}

export function parsePulseTemplate(value: unknown): PulseTemplate {
  const data = asRecord(value)
  if (typeof data.template_id !== 'string') throw invalidResponseError()
  const rawConfig = asOptionalRecord(data.mascot_config)
  const resolvedMascot = resolvePersistedMascot(
    data.mascot_family,
    data.mascot_preset,
    rawConfig,
  )
  return {
    template_id: data.template_id,
    display_name_default:
      typeof data.display_name_default === 'string' && data.display_name_default
        ? data.display_name_default
        : data.template_id,
    role_summary: typeof data.role_summary === 'string' ? data.role_summary : '',
    mascot_family: resolvedMascot.family,
    mascot_preset: resolvedMascot.preset,
    mascot_config: rawConfig,
    daily_token_budget: asNumber(data.daily_token_budget, 250000),
    autonomy_level: asNumber(data.autonomy_level, 2),
    traits: asNumberRecord(data.traits),
    default_collectors: asStringArray(data.default_collectors),
    check_interval_minutes: asNumber(data.check_interval_minutes, 15),
    deep_reflect_hours: asNumber(data.deep_reflect_hours, 6),
  }
}

export function parsePulseObjective(value: unknown): PulseObjective {
  const data = asRecord(value)
  if (typeof data.objective_id !== 'string' || typeof data.title !== 'string') {
    throw invalidResponseError()
  }
  return {
    objective_id: data.objective_id,
    user_id: typeof data.user_id === 'string' ? data.user_id : '',
    pulse_id: typeof data.pulse_id === 'string' ? data.pulse_id : '',
    project_id: asNullableString(data.project_id),
    title: data.title,
    description: typeof data.description === 'string' ? data.description : '',
    source_kind: typeof data.source_kind === 'string' ? data.source_kind : 'declared',
    status: typeof data.status === 'string' ? data.status : 'active',
    priority: typeof data.priority === 'string' ? data.priority : 'normal',
    horizon: typeof data.horizon === 'string' ? data.horizon : 'mid_term',
    autonomy_override: typeof data.autonomy_override === 'number' ? data.autonomy_override : null,
    freshness_score: asNumber(data.freshness_score, 1),
    target_date: asNullableString(data.target_date),
    created_at: asNullableString(data.created_at),
    updated_at: asNullableString(data.updated_at),
  }
}

export function parsePulseInitiative(value: unknown): PulseInitiative {
  const data = asRecord(value)
  if (typeof data.initiative_id !== 'string' || typeof data.title !== 'string') {
    throw invalidResponseError()
  }
  return {
    initiative_id: data.initiative_id,
    user_id: typeof data.user_id === 'string' ? data.user_id : '',
    pulse_id: typeof data.pulse_id === 'string' ? data.pulse_id : '',
    objective_id: asNullableString(data.objective_id),
    project_id: asNullableString(data.project_id),
    kind: parseInitiativeKind(data.kind),
    state: parseInitiativeState(data.state),
    urgency: parseInitiativeUrgency(data.urgency),
    title: data.title,
    summary_markdown: typeof data.summary_markdown === 'string' ? data.summary_markdown : '',
    why_now: typeof data.why_now === 'string' ? data.why_now : '',
    dedupe_key: typeof data.dedupe_key === 'string' ? data.dedupe_key : '',
    scores: asNumberRecord(data.scores),
    composite_score: asNumber(data.composite_score, 0),
    orchestrated_conversation_id: asNullableString(data.orchestrated_conversation_id),
    worktree_branch: asNullableString(data.worktree_branch),
    agents_involved: asStringArray(data.agents_involved),
    topic_tags: asStringArray(data.topic_tags),
    tokens_spent: asNumber(data.tokens_spent, 0),
    tainted: data.tainted === true,
    actions_schema: asRecordArray(data.actions_schema),
    resolved_via: asNullableString(data.resolved_via),
    resolved_at: asNullableString(data.resolved_at),
    snoozed_until: asNullableString(data.snoozed_until),
    created_at: asNullableString(data.created_at),
    updated_at: asNullableString(data.updated_at),
    chat_only: data.chat_only === true,
  }
}

export function parsePulseAuditEvent(value: unknown): PulseAuditEvent {
  const data = asRecord(value)
  if (typeof data.event_type !== 'string') {
    throw invalidResponseError()
  }
  return {
    id: asNumber(data.id, 0),
    user_id: typeof data.user_id === 'string' ? data.user_id : '',
    pulse_id: typeof data.pulse_id === 'string' ? data.pulse_id : '',
    event_type: data.event_type,
    payload: asOptionalRecord(data.payload),
    created_at: asNullableString(data.created_at),
  }
}

export function parsePulseSoulDocument(value: unknown): PulseSoulDocument {
  const data = asRecord(value)
  if (typeof data.pulse_id !== 'string' || typeof data.content !== 'string') {
    throw invalidResponseError()
  }
  const doc: PulseSoulDocument = {
    pulse_id: data.pulse_id,
    path: typeof data.path === 'string' ? data.path : '',
    sha256: typeof data.sha256 === 'string' ? data.sha256 : '',
    content: data.content,
  }
  if (typeof data.clamped === 'boolean') {
    doc.clamped = data.clamped
  }
  return doc
}

export function parsePulseMemoryEntry(value: unknown): PulseMemoryEntry {
  const data = asRecord(value)
  const id = typeof data.memory_id === 'string' && data.memory_id
    ? data.memory_id
    : typeof data.id === 'string' && data.id
      ? data.id
      : ''
  if (!id) throw invalidResponseError()
  const fact = typeof data.fact === 'string'
    ? data.fact
    : typeof data.content === 'string'
      ? data.content
      : ''
  const salience = asNumber(data.salience ?? data.importance, 0.5)
  return {
    id,
    memory_id: id,
    kind: typeof data.kind === 'string' && data.kind ? data.kind : 'episodic',
    fact,
    content: fact,
    salience,
    importance: salience,
    emotion_tag: asNullableString(data.emotion_tag),
    created_at: typeof data.created_at === 'string' ? data.created_at : '',
  }
}

export function parsePulseCycleResult(value: unknown): PulseCycleResult {
  const data = asRecord(value)
  if (typeof data.pulse_id !== 'string' || typeof data.status !== 'string') {
    throw invalidResponseError()
  }
  return {
    pulse_id: data.pulse_id,
    status: data.status,
    delta_count: asNumber(data.delta_count, 0),
    llm_called: data.llm_called === true,
    initiatives_created: asStringArray(data.initiatives_created),
    objectives_suggested: asStringArray(data.objectives_suggested),
    tokens_spent: asNumber(data.tokens_spent, 0),
    skipped_reason: asNullableString(data.skipped_reason),
    tainted: data.tainted === true,
  }
}

export function listPulses(
  client: ApiClient,
  options?: { includeTemplates?: boolean; signal?: AbortSignal },
): Promise<ListPulsesResponse> {
  return client.request({
    path: '/v1/pulses',
    query: options?.includeTemplates ? { include_templates: true } : undefined,
    signal: options?.signal,
    parse: (value) => {
      const data = asRecord(value)
      const rawItems = Array.isArray(data.items) ? data.items : Array.isArray(data.pulses) ? data.pulses : null
      if (!rawItems) throw invalidResponseError()
      const response: ListPulsesResponse = {
        items: rawItems.map(parsePulseInstance),
        userPreferredLanguage: asNullableString(data.user_preferred_language),
        uiLocale: asNullableString(data.ui_locale),
      }
      if (Array.isArray(data.templates)) {
        response.templates = data.templates.map(parsePulseTemplate)
      }
      return response
    },
  })
}

function normalizeMascotWriteBody<T extends CreatePulseInput | UpdatePulseInput>(
  input: T,
): T {
  if (input.mascot_family === 'plush') {
    const plushPreset = isPlushPreset(input.mascot_preset)
      ? input.mascot_preset
      : DEFAULT_PLUSH_PRESET
    const mergedConfig: Record<string, unknown> = {
      ...(input.mascot_config ?? {}),
      mascot_family: 'plush',
      plush_preset: plushPreset,
    }
    return {
      ...input,
      mascot_family: 'plush',
      mascot_preset: plushPreset,
      mascot_config: mergedConfig,
    }
  }

  if (
    (input.mascot_family === 'orb' || input.mascot_family === 'mascot') &&
    input.mascot_config &&
    ('plush_preset' in input.mascot_config || input.mascot_config.mascot_family === 'plush')
  ) {
    const cleanedConfig = { ...input.mascot_config }
    delete cleanedConfig.plush_preset
    if (cleanedConfig.mascot_family === 'plush') {
      delete cleanedConfig.mascot_family
    }
    return {
      ...input,
      mascot_config: cleanedConfig,
    }
  }

  return input
}

export function createPulse(
  client: ApiClient,
  input: CreatePulseInput,
): Promise<PulseInstance> {
  const body = normalizeMascotWriteBody(input)
  return client.request({
    path: '/v1/pulses',
    method: 'POST',
    expectedStatus: 201,
    body,
    parse: (value) => {
      const data = asRecord(value)
      return parsePulseInstance(data.pulse ?? data)
    },
  })
}

export function getPulse(
  client: ApiClient,
  pulseId: string,
  options?: { includeAudit?: boolean; auditLimit?: number; signal?: AbortSignal },
): Promise<PulseDetailResponse> {
  const query: Record<string, string | number | boolean | undefined> = {}
  if (options?.includeAudit) query.include_audit = true
  if (typeof options?.auditLimit === 'number') query.audit_limit = options.auditLimit
  return client.request({
    path: `/v1/pulses/${encodeURIComponent(pulseId)}`,
    query: Object.keys(query).length > 0 ? query : undefined,
    signal: options?.signal,
    parse: (value) => {
      const data = asRecord(value)
      const pulse = parsePulseInstance(data.pulse ?? data)
      const objectives = Array.isArray(data.objectives) ? data.objectives.map(parsePulseObjective) : []
      const rawBudget = data.budget && typeof data.budget === 'object' && !Array.isArray(data.budget)
        ? (data.budget as Record<string, unknown>)
        : null
      const rawSoulSync = data.soul_sync && typeof data.soul_sync === 'object' && !Array.isArray(data.soul_sync)
        ? (data.soul_sync as Record<string, unknown>)
        : null
      const auditEvents = Array.isArray(data.audit_events)
        ? data.audit_events.map(parsePulseAuditEvent)
        : []
      return {
        pulse,
        objectives,
        budget: rawBudget
          ? {
              daily_token_budget: asNumber(rawBudget.daily_token_budget, pulse.daily_token_budget),
              tokens_used_today: asNumber(rawBudget.tokens_used_today, pulse.tokens_used_today),
              tokens_remaining_today: asNumber(rawBudget.tokens_remaining_today, 0),
              tokens_usage_date: asNullableString(rawBudget.tokens_usage_date),
            }
          : null,
        soul_sync: rawSoulSync
          ? {
              path: typeof rawSoulSync.path === 'string' ? rawSoulSync.path : '',
              exists: rawSoulSync.exists === true,
              sha256: asNullableString(rawSoulSync.sha256),
            }
          : null,
        audit_events: auditEvents,
      }
    },
  })
}

export function updatePulse(
  client: ApiClient,
  pulseId: string,
  patch: UpdatePulseInput,
): Promise<PulseInstance> {
  const body = normalizeMascotWriteBody(patch)
  return client.request({
    path: `/v1/pulses/${encodeURIComponent(pulseId)}`,
    method: 'PATCH',
    body,
    parse: (value) => {
      const data = asRecord(value)
      return parsePulseInstance(data.pulse ?? data)
    },
  })
}

export function deletePulse(
  client: ApiClient,
  pulseId: string,
): Promise<DeletePulseResult> {
  return client.request({
    path: `/v1/pulses/${encodeURIComponent(pulseId)}`,
    method: 'DELETE',
    parse: (value) => {
      const data = asRecord(value)
      return {
        pulse_id: typeof data.pulse_id === 'string' ? data.pulse_id : pulseId,
        slug: typeof data.slug === 'string' ? data.slug : '',
        deleted: data.deleted === true,
      }
    },
  })
}

export function listPulseTemplates(client: ApiClient, signal?: AbortSignal): Promise<PulseTemplate[]> {
  return client.request({
    path: '/v1/pulses/templates',
    signal,
    parse: (value) => {
      const data = asRecord(value)
      const raw = Array.isArray(data.items) ? data.items : Array.isArray(data.templates) ? data.templates : null
      if (!raw) throw invalidResponseError()
      return raw.map(parsePulseTemplate)
    },
  })
}

export function listPulseFeed(
  client: ApiClient,
  params?: ListPulseFeedParams,
): Promise<ListPulseFeedResponse> {
  const query: Record<string, string | number | undefined> = {}
  if (params?.pulseId) query.pulse_id = params.pulseId
  if (params?.state) query.state = params.state
  if (params?.projectId) query.project_id = params.projectId
  if (params?.cursor) query.cursor = params.cursor
  if (typeof params?.limit === 'number') query.limit = params.limit
  return client.request({
    path: '/v1/pulses/feed',
    query: Object.keys(query).length > 0 ? query : undefined,
    signal: params?.signal,
    parse: (value) => {
      const data = asRecord(value)
      if (!Array.isArray(data.items)) throw invalidResponseError()
      return {
        items: data.items.map(parsePulseInitiative),
        next_cursor: asNullableString(data.next_cursor),
      }
    },
  })
}

export function decidePulseInitiative(
  client: ApiClient,
  initiativeId: string,
  input: InitiativeDecisionInput,
): Promise<InitiativeDecisionResponse> {
  return client.request({
    path: `/v1/pulses/initiatives/${encodeURIComponent(initiativeId)}/decision`,
    method: 'POST',
    body: input,
    parse: (value) => {
      const data = asRecord(value)
      const decisionRaw = typeof data.decision === 'string' ? data.decision : input.decision
      const decision: InitiativeDecisionInput['decision'] =
        decisionRaw === 'approve' ||
        decisionRaw === 'reject' ||
        decisionRaw === 'snooze' ||
        decisionRaw === 'cancel' ||
        decisionRaw === 'feedback'
          ? decisionRaw
          : input.decision
      return {
        initiative: parsePulseInitiative(data.initiative),
        decision,
        feedback: asOptionalRecord(data.feedback),
        dispatched: data.dispatched === true,
      }
    },
  })
}

export function listPulseObjectives(
  client: ApiClient,
  params?: ListPulseObjectivesParams,
): Promise<PulseObjective[]> {
  const query: Record<string, string | undefined> = {}
  if (params?.pulseId) query.pulse_id = params.pulseId
  if (params?.status) query.status = params.status
  if (params?.projectId) query.project_id = params.projectId
  return client.request({
    path: '/v1/pulses/objectives',
    query: Object.keys(query).length > 0 ? query : undefined,
    signal: params?.signal,
    parse: (value) => {
      const data = asRecord(value)
      const raw = Array.isArray(data.items) ? data.items : Array.isArray(data.objectives) ? data.objectives : null
      if (!raw) throw invalidResponseError()
      return raw.map(parsePulseObjective)
    },
  })
}

export function createPulseObjective(
  client: ApiClient,
  input: CreatePulseObjectiveInput,
): Promise<PulseObjective> {
  return client.request({
    path: '/v1/pulses/objectives',
    method: 'POST',
    expectedStatus: 201,
    body: input,
    parse: (value) => {
      const data = asRecord(value)
      return parsePulseObjective(data.objective ?? data)
    },
  })
}

export function updatePulseObjective(
  client: ApiClient,
  objectiveId: string,
  patch: UpdatePulseObjectiveInput,
): Promise<PulseObjective> {
  return client.request({
    path: `/v1/pulses/objectives/${encodeURIComponent(objectiveId)}`,
    method: 'PATCH',
    body: patch,
    parse: (value) => {
      const data = asRecord(value)
      return parsePulseObjective(data.objective ?? data)
    },
  })
}

export function ensurePulseConversation(
  client: ApiClient,
  pulseId: string,
): Promise<PulseConversationResult> {
  return client.request({
    path: `/v1/pulses/${encodeURIComponent(pulseId)}/conversation/ensure`,
    method: 'POST',
    parse: (value) => {
      const data = asRecord(value)
      const conv = asOptionalRecord(data.conversation ?? data)
      const conversationId =
        typeof conv.conversation_id === 'string' && conv.conversation_id
          ? conv.conversation_id
          : typeof data.conversation_id === 'string' && data.conversation_id
            ? data.conversation_id
            : ''
      if (!conversationId) throw invalidResponseError()
      return {
        conversation_id: conversationId,
        title: typeof conv.title === 'string' ? conv.title : typeof data.title === 'string' ? data.title : 'Pulse',
        mode: typeof conv.mode === 'string' ? conv.mode : typeof data.mode === 'string' ? data.mode : 'pulse',
        pulse: parsePulseInstance(data.pulse),
        conversation: conv,
      }
    },
  })
}

export function reflectPulseNow(
  client: ApiClient,
  pulseId: string,
  options?: { deep?: boolean },
): Promise<PulseCycleResult> {
  return client.request({
    path: `/v1/pulses/${encodeURIComponent(pulseId)}/reflect-now`,
    method: 'POST',
    body: { deep: Boolean(options?.deep) },
    parse: (value) => {
      const data = asRecord(value)
      return parsePulseCycleResult(data.cycle ?? data)
    },
  })
}

export function syncPulseSoul(
  client: ApiClient,
  pulseId: string,
): Promise<PulseInstance> {
  return client.request({
    path: `/v1/pulses/${encodeURIComponent(pulseId)}/soul/sync`,
    method: 'POST',
    parse: (value) => {
      const data = asRecord(value)
      return parsePulseInstance(data.pulse ?? data)
    },
  })
}

export function getPulseSoul(
  client: ApiClient,
  pulseId: string,
  signal?: AbortSignal,
): Promise<PulseSoulDocument> {
  return client.request({
    path: `/v1/pulses/${encodeURIComponent(pulseId)}/soul`,
    signal,
    parse: parsePulseSoulDocument,
  })
}

export function updatePulseSoul(
  client: ApiClient,
  pulseId: string,
  content: string,
): Promise<PulseSoulUpdateResponse> {
  return client.request({
    path: `/v1/pulses/${encodeURIComponent(pulseId)}/soul`,
    method: 'PUT',
    body: { content },
    parse: (value) => {
      const data = asRecord(value)
      const pulse = parsePulseInstance(data.pulse)
      const soul = parsePulseSoulDocument(data.soul)
      return {
        pulse,
        soul: {
          ...soul,
          clamped: soul.clamped === true,
        },
      }
    },
  })
}

export function listPulseMemories(
  client: ApiClient,
  pulseId: string,
  options?: { limit?: number; signal?: AbortSignal },
): Promise<ListPulseMemoriesResponse> {
  return client.request({
    path: `/v1/pulses/${encodeURIComponent(pulseId)}/memories`,
    query: typeof options?.limit === 'number' ? { limit: options.limit } : undefined,
    signal: options?.signal,
    parse: (value) => {
      const data = asRecord(value)
      const raw = Array.isArray(data.items) ? data.items : Array.isArray(data.memories) ? data.memories : null
      if (!raw) throw invalidResponseError()
      const items = raw.map(parsePulseMemoryEntry)
      return {
        pulse_id: typeof data.pulse_id === 'string' ? data.pulse_id : pulseId,
        items,
        memories: items,
      }
    },
  })
}

export function deletePulseMemory(
  client: ApiClient,
  pulseId: string,
  memoryId: string,
): Promise<DeletePulseMemoryResult> {
  return client.request({
    path: `/v1/pulses/${encodeURIComponent(pulseId)}/memories/${encodeURIComponent(memoryId)}`,
    method: 'DELETE',
    parse: (value) => {
      const data = asRecord(value)
      return {
        pulse_id: typeof data.pulse_id === 'string' ? data.pulse_id : pulseId,
        memory_id: typeof data.memory_id === 'string' ? data.memory_id : memoryId,
        deleted: data.deleted === true,
      }
    },
  })
}

export function resolvePulseProactiveAction(
  client: ApiClient,
  pulseId: string,
  input: ResolveProactiveActionInput,
): Promise<ResolveProactiveActionResponse> {
  return client.request({
    path: `/v1/pulses/${encodeURIComponent(pulseId)}/actions/resolve`,
    method: 'POST',
    body: {
      message_id: input.message_id,
      group_id: input.group_id,
      option_id: input.option_id,
      resolved_via: input.resolved_via ?? 'web',
    },
    parse: (value) => {
      const data = asRecord(value)
      const rawExecStatus = data.execution_status
      const executionStatus =
        rawExecStatus === 'approved' ||
        rawExecStatus === 'queued' ||
        rawExecStatus === 'running' ||
        rawExecStatus === 'failed'
          ? rawExecStatus
          : null
      return {
        resolution_id: typeof data.resolution_id === 'string' ? data.resolution_id : '',
        status: typeof data.status === 'string' ? data.status : undefined,
        execution_status: executionStatus,
        dispatched: typeof data.dispatched === 'boolean' ? data.dispatched : undefined,
        idempotent_replay:
          typeof data.idempotent_replay === 'boolean' ? data.idempotent_replay : undefined,
        messages: Array.isArray(data.messages) ? asRecordArray(data.messages) : undefined,
        initiative: data.initiative ? parsePulseInitiative(data.initiative) : null,
        objective: data.objective ? parsePulseObjective(data.objective) : null,
      }
    },
  })
}
