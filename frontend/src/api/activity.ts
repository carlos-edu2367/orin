import type { ApiClient } from './client'

export interface GlobalActivityItem {
  id: number
  event_id: string
  event_type: string
  attempt_id: string | null
  conversation_id: string | null
  turn_id: string | null
  initiator_kind: string
  tool_name: string | null
  decision: string | null
  outcome: string | null
  layer: string | null
  rule: string | null
  reason: string | null
  channel: string | null
  summary: string | null
  error_code: string | null
  duration_ms: number | null
  created_at: string | null
}

export interface GlobalActivityPage {
  items: GlobalActivityItem[]
  next_cursor: string | null
  has_more: boolean
}

export interface ActivityFilterParams {
  since?: string
  until?: string
  conversation_id?: string
  tool_name?: string
  outcome?: string
  decision?: string
  initiator_kind?: string
  include_resolutions?: boolean
  cursor?: string
  limit?: number
}

export interface PermissionExplanation {
  event_id: string
  attempt_id: string | null
  conversation_id: string | null
  turn_id: string | null
  tool_name: string | null
  decision: string | null
  outcome: string | null
  layer: string
  matched_rule: string | null
  rule_source: string | null
  reason: string | null
  initiator_kind: string
  channel: string | null
  person_label: string
  created_at: string | null
}

export interface CandidateRules {
  allow?: string[]
  ask?: string[]
  deny?: string[]
}

export interface WhatIfPayload {
  conversation_id?: string | null
  tool_name: string
  arguments?: Record<string, unknown>
  mode?: string
  initiator_kind?: 'person' | 'schedule' | 'subagent' | 'channel' | 'webhook' | 'mcp'
  turn_tainted?: boolean
  taint_policy?: 'audit' | 'enforce' | 'off'
  plan_mode_active?: boolean
  policy_tags?: string[]
  candidate_rules?: CandidateRules
}

export interface WhatIfResult {
  tool_name: string
  behavior: 'allow' | 'ask' | 'deny'
  layer: string
  matched_rule: string | null
  rule_source: string | null
  reason: string
  requires_human: boolean
  taint_hardened: boolean
  taint_audit_note: string | null
  person_label: string
}

export interface BacktestChange {
  event_id: string | null
  attempt_id: string | null
  conversation_id: string | null
  created_at: string | null
  tool_name: string
  initiator_kind: string
  before: string
  after: string
  layer: string
  matched_rule: string | null
  rule_source: string | null
  reason: string
  person_label: string
}

export interface BacktestResult {
  total_evaluated: number
  newly_allowed: number
  newly_asked: number
  newly_denied: number
  unchanged: number
  days?: number
  changes: BacktestChange[]
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

function asStrOrNull(value: unknown): string | null {
  return typeof value === 'string' && value.length > 0 ? value : null
}

function parseGlobalActivityItem(raw: unknown): GlobalActivityItem {
  const row = asRecord(raw)
  return {
    id: typeof row.id === 'number' ? row.id : 0,
    event_id: typeof row.event_id === 'string' ? row.event_id : '',
    event_type: typeof row.event_type === 'string' ? row.event_type : '',
    attempt_id: asStrOrNull(row.attempt_id),
    conversation_id: asStrOrNull(row.conversation_id),
    turn_id: asStrOrNull(row.turn_id),
    initiator_kind: typeof row.initiator_kind === 'string' ? row.initiator_kind : 'person',
    tool_name: asStrOrNull(row.tool_name),
    decision: asStrOrNull(row.decision),
    outcome: asStrOrNull(row.outcome),
    layer: asStrOrNull(row.layer),
    rule: asStrOrNull(row.rule),
    reason: asStrOrNull(row.reason),
    channel: asStrOrNull(row.channel),
    summary: asStrOrNull(row.summary),
    error_code: asStrOrNull(row.error_code),
    duration_ms: typeof row.duration_ms === 'number' ? row.duration_ms : null,
    created_at: asStrOrNull(row.created_at),
  }
}

export async function listGlobalActivity(
  client: ApiClient,
  filters: ActivityFilterParams = {},
  signal?: AbortSignal,
): Promise<GlobalActivityPage> {
  return client.request<GlobalActivityPage>({
    path: '/v1/activity',
    method: 'GET',
    query: {
      since: filters.since,
      until: filters.until,
      conversation_id: filters.conversation_id,
      tool_name: filters.tool_name,
      outcome: filters.outcome,
      decision: filters.decision,
      initiator_kind: filters.initiator_kind,
      include_resolutions: filters.include_resolutions,
      cursor: filters.cursor,
      limit: filters.limit,
    },
    signal,
    parse: (value) => {
      const rec = asRecord(value)
      const items = Array.isArray(rec.items) ? rec.items.map(parseGlobalActivityItem) : []
      return {
        items,
        next_cursor: asStrOrNull(rec.next_cursor),
        has_more: Boolean(rec.has_more),
      }
    },
  })
}

export function buildActivityExportCsvUrl(filters: ActivityFilterParams = {}): string {
  const params = new URLSearchParams()
  if (filters.since) params.set('since', filters.since)
  if (filters.until) params.set('until', filters.until)
  if (filters.conversation_id) params.set('conversation_id', filters.conversation_id)
  if (filters.tool_name) params.set('tool_name', filters.tool_name)
  if (filters.outcome) params.set('outcome', filters.outcome)
  if (filters.decision) params.set('decision', filters.decision)
  if (filters.initiator_kind) params.set('initiator_kind', filters.initiator_kind)
  if (filters.include_resolutions) params.set('include_resolutions', 'true')
  if (filters.limit) params.set('limit', String(filters.limit))
  const qs = params.toString()
  return qs ? `/v1/activity/export.csv?${qs}` : '/v1/activity/export.csv'
}

export async function explainActivityEvent(
  client: ApiClient,
  eventId: string,
  signal?: AbortSignal,
): Promise<PermissionExplanation> {
  return client.request<PermissionExplanation>({
    path: `/v1/settings/permissions/explanations/${encodeURIComponent(eventId)}`,
    method: 'GET',
    signal,
    parse: (value) => {
      const rec = asRecord(value)
      return {
        event_id: typeof rec.event_id === 'string' ? rec.event_id : eventId,
        attempt_id: asStrOrNull(rec.attempt_id),
        conversation_id: asStrOrNull(rec.conversation_id),
        turn_id: asStrOrNull(rec.turn_id),
        tool_name: asStrOrNull(rec.tool_name),
        decision: asStrOrNull(rec.decision),
        outcome: asStrOrNull(rec.outcome),
        layer: typeof rec.layer === 'string' ? rec.layer : '',
        matched_rule: asStrOrNull(rec.matched_rule),
        rule_source: asStrOrNull(rec.rule_source),
        reason: asStrOrNull(rec.reason),
        initiator_kind: typeof rec.initiator_kind === 'string' ? rec.initiator_kind : 'person',
        channel: asStrOrNull(rec.channel),
        person_label: typeof rec.person_label === 'string' ? rec.person_label : 'Decisão registrada',
        created_at: asStrOrNull(rec.created_at),
      }
    },
  })
}

export async function simulatePermissionWhatIf(
  client: ApiClient,
  payload: WhatIfPayload,
): Promise<WhatIfResult> {
  return client.request<WhatIfResult>({
    path: '/v1/settings/permissions/what-if',
    method: 'POST',
    body: payload,
    parse: (value) => {
      const rec = asRecord(value)
      const behavior =
        rec.behavior === 'allow' || rec.behavior === 'deny' || rec.behavior === 'ask'
          ? rec.behavior
          : 'ask'
      return {
        tool_name: typeof rec.tool_name === 'string' ? rec.tool_name : payload.tool_name,
        behavior,
        layer: typeof rec.layer === 'string' ? rec.layer : '',
        matched_rule: asStrOrNull(rec.matched_rule),
        rule_source: asStrOrNull(rec.rule_source),
        reason: typeof rec.reason === 'string' ? rec.reason : '',
        requires_human: Boolean(rec.requires_human),
        taint_hardened: Boolean(rec.taint_hardened),
        taint_audit_note: asStrOrNull(rec.taint_audit_note),
        person_label: typeof rec.person_label === 'string' ? rec.person_label : '',
      }
    },
  })
}

export async function runPermissionBacktest(
  client: ApiClient,
  payload: {
    conversation_id?: string | null
    candidate_rules: CandidateRules
    days?: number
    limit?: number
  },
): Promise<BacktestResult> {
  return client.request<BacktestResult>({
    path: '/v1/settings/permissions/backtest',
    method: 'POST',
    body: payload,
    parse: (value) => {
      const rec = asRecord(value)
      const rawChanges = Array.isArray(rec.changes) ? rec.changes : []
      return {
        total_evaluated: typeof rec.total_evaluated === 'number' ? rec.total_evaluated : 0,
        newly_allowed: typeof rec.newly_allowed === 'number' ? rec.newly_allowed : 0,
        newly_asked: typeof rec.newly_asked === 'number' ? rec.newly_asked : 0,
        newly_denied: typeof rec.newly_denied === 'number' ? rec.newly_denied : 0,
        unchanged: typeof rec.unchanged === 'number' ? rec.unchanged : 0,
        days: typeof rec.days === 'number' ? rec.days : payload.days,
        changes: rawChanges.map((entry) => {
          const item = asRecord(entry)
          return {
            event_id: asStrOrNull(item.event_id),
            attempt_id: asStrOrNull(item.attempt_id),
            conversation_id: asStrOrNull(item.conversation_id),
            created_at: asStrOrNull(item.created_at),
            tool_name: typeof item.tool_name === 'string' ? item.tool_name : '',
            initiator_kind: typeof item.initiator_kind === 'string' ? item.initiator_kind : 'person',
            before: typeof item.before === 'string' ? item.before : '',
            after: typeof item.after === 'string' ? item.after : '',
            layer: typeof item.layer === 'string' ? item.layer : '',
            matched_rule: asStrOrNull(item.matched_rule),
            rule_source: asStrOrNull(item.rule_source),
            reason: typeof item.reason === 'string' ? item.reason : '',
            person_label: typeof item.person_label === 'string' ? item.person_label : '',
          }
        }),
      }
    },
  })
}
