import type { ConversationActivityEvent } from '../conversations/activityTypes'
import { isFreshNotice } from '../conversations/PushNotificationToast'
import type { NotifySoundKind } from './notifySound'

export type AgentNoticeKind = NotifySoundKind

export type AgentNotice = {
  kind: AgentNoticeKind
  title: string
  body: string
  conversationId?: string
  projectId?: string | null
  eventType?: string
  turnId?: string
  requestId?: string
  dedupId?: string
}

export type AgentNoticeOptions = {
  system_notifications?: boolean
  notify_permissions?: boolean
  notify_completion?: boolean
  notification_sound?: boolean
}

export type AgentNoticeContext = {
  mode?: 'chat' | 'code' | 'friend' | 'cowork' | string
  away?: boolean
  now?: number
  maxAgeMs?: number
  shownIds?: Set<string>
  seenEventIds?: Set<string>
  notifiedCodeTurns?: Set<string>
  options?: AgentNoticeOptions
  settings?: AgentNoticeOptions
  system_notifications?: boolean
  notify_permissions?: boolean
  notify_completion?: boolean
  conversationId?: string
  projectId?: string | null
  hasPendingAttention?: boolean
}

export type NoticeEventInput = Partial<ConversationActivityEvent> & {
  type: string
  eventId?: string
}

function nonEmptyString(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim() ? value.trim() : undefined
}

function asRecord(value: unknown): Record<string, unknown> | undefined {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : undefined
}

export function resolvePermissionRequestId(event: NoticeEventInput): string | undefined {
  const permPayload = asRecord(event.payload?.permission_request)
  return (
    nonEmptyString(event.toolPermission?.requestId) ??
    nonEmptyString(event.payload?.permission_request_id) ??
    nonEmptyString(event.payload?.request_id) ??
    nonEmptyString(permPayload?.request_id)
  )
}

function isResolvedPermissionEvent(event: NoticeEventInput): boolean {
  if (event.toolPermission?.state === 'allowed' || event.toolPermission?.state === 'denied') {
    return true
  }
  const permPayload = asRecord(event.payload?.permission_request)
  const rawState = nonEmptyString(permPayload?.state) ?? nonEmptyString(permPayload?.status)
  return rawState === 'allowed' || rawState === 'denied' || rawState === 'resolved'
}

function resolveQuestionId(event: NoticeEventInput): string | undefined {
  const fromPayload =
    nonEmptyString(event.payload?.question_id) ??
    nonEmptyString(event.payload?.question_batch_id) ??
    nonEmptyString(event.payload?.prompt_id) ??
    nonEmptyString(event.payload?.request_id)
  if (fromPayload) return fromPayload
  if (Array.isArray(event.questions) && event.questions.length > 0) {
    const ids = event.questions
      .map((item) => nonEmptyString(item?.id))
      .filter((item): item is string => Boolean(item))
    if (ids.length > 0) return ids.join(',')
  }
  if (Array.isArray(event.payload?.questions) && event.payload.questions.length > 0) {
    const ids = (event.payload.questions as unknown[])
      .map((item) => nonEmptyString(asRecord(item)?.id))
      .filter((item): item is string => Boolean(item))
    if (ids.length > 0) return ids.join(',')
  }
  return undefined
}

function resolveSubagentId(event: NoticeEventInput): string | undefined {
  return (
    nonEmptyString(event.agentId) ??
    nonEmptyString(event.payload?.subagent_id) ??
    nonEmptyString(event.payload?.agent_id)
  )
}

function resolveStableDedupId(event: NoticeEventInput, kind: AgentNoticeKind): string | undefined {
  const turnId = nonEmptyString(event.turnId)
  if (event.type === 'tool.permission_required') {
    const reqId = resolvePermissionRequestId(event)
    return reqId ? `perm:${reqId}` : undefined
  }
  if (event.type === 'code_mode.decision_required') {
    const reqId = resolvePermissionRequestId(event)
    return reqId ? `decision:${reqId}` : undefined
  }
  if (event.type === 'turn.waiting_user') {
    if (event.parentAgentId) {
      const subId = resolveSubagentId(event)
      if (!subId || !turnId) return undefined
      const qId = resolveQuestionId(event)
      return qId ? `subagent_wait:${subId}:${turnId}:${qId}` : `subagent_wait:${subId}:${turnId}`
    }
    const qId = resolveQuestionId(event)
    return qId ? `question:${qId}` : undefined
  }
  if (event.type === 'host.request') {
    const id = resolvePermissionRequestId(event) ?? resolveQuestionId(event)
    return id ? `host:${id}` : undefined
  }
  if (event.type === 'workspace.trust_required') {
    const trustPayload = asRecord(event.payload?.workspace_trust)
    const path =
      nonEmptyString(event.workspaceTrust?.path) ??
      nonEmptyString(trustPayload?.path) ??
      nonEmptyString(event.payload?.path)
    return path ? `trust:${path}` : undefined
  }
  if (kind === 'done') {
    return turnId ? `done:${turnId}` : undefined
  }
  if (kind === 'failed') {
    return turnId ? `failed:${turnId}` : undefined
  }
  return undefined
}

function resolveActorName(event: NoticeEventInput): string {
  const rawAgentName =
    event.agentName ??
    (typeof event.payload?.agent_name === 'string' ? event.payload.agent_name : undefined)
  if (typeof rawAgentName === 'string' && rawAgentName.trim()) {
    const clean = rawAgentName.trim()
    if (clean.toLowerCase() !== 'main' && clean.toLowerCase() !== 'agent:main') {
      return clean
    }
  }
  if (event.parentAgentId && typeof event.agentId === 'string' && event.agentId.trim()) {
    const cleanId = event.agentId.trim().replace(/^agent:/i, '')
    if (cleanId && cleanId.toLowerCase() !== 'main') {
      return cleanId
    }
  }
  return 'Orin'
}

function resolveToolName(event: NoticeEventInput): string | null {
  const candidate =
    event.toolPermission?.toolName ??
    event.toolName ??
    event.tool ??
    (typeof event.payload?.tool_name === 'string' ? event.payload.tool_name : undefined)
  if (typeof candidate === 'string' && candidate.trim()) {
    return candidate.trim()
  }
  return null
}

export function isUserFacingHostRequest(event: NoticeEventInput): boolean {
  if (event.toolPermission) return true
  if (Array.isArray(event.questions) && event.questions.length > 0) return true
  const payload = event.payload
  if (!payload || typeof payload !== 'object') return false
  if (payload.user_facing === true || payload.requires_user === true) return true
  const kind = typeof payload.kind === 'string' ? payload.kind : ''
  // Standard W6 host.request events ('hook_callback', 'mcp_message') target the SDK host process, not the person.
  if (kind === 'user_question' || kind === 'permission' || kind === 'user_decision') {
    return true
  }
  return false
}

function candidateNotice(event: NoticeEventInput): AgentNotice | null {
  const { type } = event
  const isSubagent = Boolean(event.parentAgentId)

  // 1. Attention events
  if (type === 'tool.permission_required') {
    if (isResolvedPermissionEvent(event)) {
      return null
    }
    const actor = resolveActorName(event)
    const tool = resolveToolName(event)
    return {
      kind: 'attention',
      title: `${actor} precisa da sua permissão`,
      body: tool
        ? `Autorize o uso da ferramenta ${tool} para continuar.`
        : 'Há uma ação aguardando sua aprovação.',
    }
  }

  if (type === 'workspace.trust_required') {
    const folder = event.workspaceTrust?.path
    return {
      kind: 'attention',
      title: 'Confiança na pasta necessária',
      body: folder
        ? `Confirme se confia na pasta ${folder} para continuar.`
        : 'Confirme se confia na pasta do projeto para continuar.',
    }
  }

  if (type === 'turn.waiting_user') {
    if (isSubagent) {
      const actor = resolveActorName(event)
      return {
        kind: 'attention',
        title: `${actor} está esperando você`,
        body: 'Há uma pergunta para você responder na conversa.',
      }
    }
    return {
      kind: 'attention',
      title: 'O Orin está esperando você',
      body: 'Há uma pergunta para você responder na conversa.',
    }
  }

  if (type === 'code_mode.decision_required') {
    if (isResolvedPermissionEvent(event)) {
      return null
    }
    return {
      kind: 'attention',
      title: 'Decisão necessária no Modo Code',
      body: 'O Orin precisa da sua confirmação para continuar.',
    }
  }

  if (type === 'host.request') {
    if (!isUserFacingHostRequest(event)) return null
    const tool = resolveToolName(event)
    return {
      kind: 'attention',
      title: 'O Orin precisa da sua confirmação',
      body: tool
        ? `Confirme a solicitação para ${tool}.`
        : event.summary?.trim() || 'Há uma decisão aguardando sua resposta.',
    }
  }

  // Subagents finishing or failing do not trigger completion/failure notifications (noise).
  if (isSubagent) {
    return null
  }

  // 2. Completion ('done') events for main agent
  if (type === 'code_mode.completed') {
    return {
      kind: 'done',
      title: 'Modo Code concluído',
      body: 'A entrega está pronta para sua revisão.',
    }
  }

  if (type === 'code_mode.completed_with_caveats') {
    return {
      kind: 'done',
      title: 'Modo Code concluído com ressalvas',
      body: 'A entrega está pronta, mas há uma limitação documentada.',
    }
  }

  if (type === 'turn.completed') {
    return {
      kind: 'done',
      title: 'Orin respondeu',
      body: 'A resposta está pronta.',
    }
  }

  // 3. Failure ('failed') events for main agent
  if (type === 'code_mode.blocked') {
    return {
      kind: 'failed',
      title: 'Modo Code bloqueado',
      body: 'O Orin encontrou um bloqueio que precisa da sua decisão.',
    }
  }

  if (type === 'turn.failed') {
    if (
      event.errorCode === 'TURN_CANCELLED' ||
      event.status === 'cancelled' ||
      event.state === 'cancelled'
    ) {
      return null
    }
    return {
      kind: 'failed',
      title: 'O turno falhou',
      body: 'O Orin encontrou um erro ao concluir a resposta.',
    }
  }

  return null
}

/**
 * Pure decision function for system notifications on conversation activity events.
 * Respects user preferences, freshness window, eventId deduplication, and avoids duplicate
 * completion notifications in Code mode when `code_mode.completed*` precedes `turn.completed`.
 */
export function noticeForEvent(
  event: NoticeEventInput,
  ctx: AgentNoticeContext = {},
): AgentNotice | null {
  if (ctx.away === false) return null

  const opts = ctx.options ?? ctx.settings
  const systemNotifications = ctx.system_notifications ?? opts?.system_notifications ?? true
  if (!systemNotifications) return null

  const notifyPermissions = ctx.notify_permissions ?? opts?.notify_permissions ?? true
  const notifyCompletion = ctx.notify_completion ?? opts?.notify_completion ?? true

  const now = ctx.now ?? Date.now()
  const maxAgeMs = ctx.maxAgeMs ?? 120_000
  if (!isFreshNotice(event.occurredAt, now, maxAgeMs)) {
    return null
  }

  const shownIds = ctx.shownIds ?? ctx.seenEventIds
  const eventId = nonEmptyString(event.eventId) ?? null
  if (eventId && shownIds?.has(eventId)) {
    return null
  }

  const notice = candidateNotice(event)
  if (!notice) return null

  if (notice.kind === 'attention' && !notifyPermissions) {
    return null
  }
  if ((notice.kind === 'done' || notice.kind === 'failed') && !notifyCompletion) {
    return null
  }
  if (notice.kind === 'done' && ctx.hasPendingAttention === true) {
    return null
  }

  const turnId = nonEmptyString(event.turnId) ?? '__turn__'
  const codeDoneKey = `code_done:${turnId}`

  if (
    event.type === 'turn.completed' &&
    (ctx.notifiedCodeTurns?.has(turnId) || shownIds?.has(codeDoneKey))
  ) {
    return null
  }

  if (
    event.type === 'code_mode.completed' ||
    event.type === 'code_mode.completed_with_caveats'
  ) {
    ctx.notifiedCodeTurns?.add(turnId)
    shownIds?.add(codeDoneKey)
  }

  if (eventId && shownIds) {
    shownIds.add(eventId)
  }

  const scopedTurnId = nonEmptyString(event.turnId)
  const scopedRequestId = resolvePermissionRequestId(event)
  const scopedDedupId = resolveStableDedupId(event, notice.kind)

  return {
    ...notice,
    ...(ctx.conversationId ? { conversationId: ctx.conversationId, eventType: event.type } : {}),
    ...(ctx.projectId !== undefined ? { projectId: ctx.projectId } : {}),
    ...(ctx.conversationId && scopedTurnId ? { turnId: scopedTurnId } : {}),
    ...(ctx.conversationId && scopedRequestId ? { requestId: scopedRequestId } : {}),
    ...(ctx.conversationId && scopedDedupId ? { dedupId: scopedDedupId } : {}),
  }
}
