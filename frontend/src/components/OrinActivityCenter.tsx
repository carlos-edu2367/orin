import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { OrinProtectedSeal, useProtectedSurface } from './ProtectedSurface'
import { createBrowserApiClient, type ApiClient } from '../api/client'
import { ApiError } from '../api/errors'
import { isKeyboardCaptureEvent } from '../features/keybindings/keyboardCapture'
import {
  getConversation,
  listConversations,
  sendConversationMessage,
  submitToolPermission,
  trustConversationWorkspace,
  updateConversationPermissionMode,
  type Conversation,
} from '../api/conversations'
import {
  buildActivityExportCsvUrl,
  explainActivityEvent,
  listGlobalActivity,
  type GlobalActivityItem,
  type PermissionExplanation,
} from '../api/activity'
import {
  getLatestInstructionLint,
  type LatestInstructionLintReport,
} from '../api/memory'
import { approveMcpServer } from '../api/mcp'
import { approvePlugin } from '../api/plugins'
import { listProjectSidebar, type ProjectSidebarItem } from '../api/projects'
import {
  OPAQUE_LAUNCH_WARNING,
  type LaunchSpecPreview,
} from '../features/conversations/activityTypes'
import { collectDurableSettledPermissions } from '../features/conversations/permissionState'
import { oneRowPerAttempt, type AuditAttemptRow } from '../lib/auditRows'
import { notifySystem, type SystemNotice } from '../features/notifications/systemNotify'
import { hasPendingApprovalOnActiveScreen } from '../features/notifications/pendingAttention'
import {
  isPulseGlobalEventKind,
  subscribeGlobalEvents,
} from '../features/realtime/globalEventsClient'
import { useSession } from '../app/useSession'
import { getCodeModeSettings } from '../api/codeMode'
import { emitPulseUpdatedEvent } from '../features/pulse/pulseNavigation'
import {
  dispatchPulseMessageNotice,
  parsePulseMessageNotice,
} from '../features/pulse/pulseMessageNotice'
import { usePulseLive } from '../features/pulse/PulseLiveContext'
import { PulseAvatar, resolvePulseAvatarIdentity, type PulseSemanticState } from './PulseAvatar'
import './orinActivityCenter.css'

const LAST_SEEN_STORAGE_KEY = 'orin.activityCenter.lastSeen'
const POLL_INTERVAL_MS = 12_000
const GLOBAL_EVENT_URGENT_DEBOUNCE_MS = 250
const GLOBAL_EVENT_NORMAL_DEBOUNCE_MS = 2_000

const NOISY_GLOBAL_ACTIVITY_TYPES = new Set([
  'assistant.delta',
  'agent.thought_delta',
  'agent.progress',
  'tool.requested',
  'tool.started',
  'tool.progressed',
  'tool.finished',
  'tool.completed',
  'tool.failed',
  'context.updated',
  'context.compacted',
  'artifact.created',
  'code_mode.stage_changed',
  'code_mode.validation_started',
  'code_mode.validation_finished',
  'speak.block_started',
  'speak.delta',
  'speak.chunk_ready',
  'speak.filler_triggered',
  'speak.interrupted',
  'speak.finished',
])

const ACTIVE_SESSION_STATES = new Set([
  'running',
  'streaming',
  'queued',
  'starting',
  'working',
  'in_progress',
  'cancelling',
])

const INSPECTABLE_SESSION_STATES = new Set([
  'waiting_user',
  'running',
  'streaming',
  'queued',
  'starting',
  'working',
  'in_progress',
  'cancelling',
])

export interface OrinActivityCenterProps {
  client?: ApiClient
  activeConversationId?: string
  liveVoiceOpen?: boolean
  celebrating?: boolean
  className?: string
  onApprovalResolved?: () => void
}

interface PendingToolPermissionApproval {
  kind: 'toolPermission'
  key: string
  conversationId: string
  conversationTitle: string
  projectId: string | null
  turnId: string
  requestId: string
  toolName: string
  command: string | null
  reason: string | null
  suggestedRule: string | null
  launchSpec?: LaunchSpecPreview
  summary: string
}

interface PendingPlanApproval {
  kind: 'planApproval'
  key: string
  conversationId: string
  conversationTitle: string
  projectId: string | null
  planPath: string | null
  summary: string
}

interface PendingWorkspaceTrustApproval {
  kind: 'workspaceTrust'
  key: string
  conversationId: string
  conversationTitle: string
  projectId: string | null
  path: string
  summary: string
}

interface PendingPluginApproval {
  kind: 'pluginApproval'
  key: string
  conversationId: string
  conversationTitle: string
  projectId: string | null
  pluginId: string
  displayName: string
  summary: string
}

interface PendingMcpApproval {
  kind: 'mcpApproval'
  key: string
  conversationId: string
  conversationTitle: string
  projectId: string | null
  serverId: string
  displayName: string
  requiresSecrets: boolean
  summary: string
}

interface PendingInteractionApproval {
  kind: 'interaction'
  key: string
  conversationId: string
  conversationTitle: string
  projectId: string | null
  summary: string
}

type PendingApprovalItem =
  | PendingToolPermissionApproval
  | PendingPlanApproval
  | PendingWorkspaceTrustApproval
  | PendingPluginApproval
  | PendingMcpApproval
  | PendingInteractionApproval

interface ScheduleAlertItem {
  id: string
  conversationId: string
  projectId: string | null
  scheduleId: string
  notifyKind: string
  title: string
  message: string
}

interface UnreadSessionUpdate {
  conversationId: string
  title: string
  state: string
  updatedAt: string
  projectId: string | null
  projectName: string | null
}

function readLastSeenMap(): Record<string, string> {
  if (typeof window === 'undefined') return {}
  try {
    const raw = window.localStorage.getItem(LAST_SEEN_STORAGE_KEY)
    if (!raw) return {}
    const parsed: unknown = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return {}
    }
    const result: Record<string, string> = {}
    for (const [k, v] of Object.entries(parsed as Record<string, unknown>)) {
      if (typeof k === 'string' && typeof v === 'string') {
        result[k] = v
      }
    }
    return result
  } catch {
    return {}
  }
}

function writeLastSeenMap(map: Record<string, string>): void {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.setItem(LAST_SEEN_STORAGE_KEY, JSON.stringify(map))
  } catch {
    // Ignore storage quota or private mode errors
  }
}

function sessionVersionStamp(item: { state: string; updatedAt?: string }): string {
  return `${item.state}:${item.updatedAt ?? ''}`
}

function isAbortError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false
  return (err as { name?: unknown }).name === 'AbortError'
}

function withAbortSignal(apiClient: ApiClient, signal?: AbortSignal): ApiClient {
  if (!signal) return apiClient
  const proxyClient = Object.create(apiClient) as ApiClient
  proxyClient.request = async <T,>(
    options: Parameters<ApiClient['request']>[0],
  ): Promise<T> => {
    return apiClient.request<T>({
      ...(options as Parameters<ApiClient['request']>[0] & { parse: (v: unknown) => T }),
      signal: signal ?? options.signal,
    })
  }
  return proxyClient
}

async function fetchConversationWithRawActivities(
  apiClient: ApiClient,
  conversationId: string,
  signal?: AbortSignal,
): Promise<{ snapshot: Conversation; rawActivities: Array<Record<string, unknown>> }> {
  let rawActivities: Array<Record<string, unknown>> = []
  const baseClient = withAbortSignal(apiClient, signal)
  const proxyClient = Object.create(baseClient) as ApiClient
  proxyClient.request = async <T,>(
    options: Parameters<ApiClient['request']>[0],
  ): Promise<T> => {
    return baseClient.request<T>({
      ...(options as Parameters<ApiClient['request']>[0] & { parse: (v: unknown) => T }),
      signal: signal ?? options.signal,
      parse: (value: unknown): T => {
        if (
          value &&
          typeof value === 'object' &&
          Array.isArray((value as Record<string, unknown>).activities)
        ) {
          rawActivities = (value as Record<string, unknown>).activities as Array<
            Record<string, unknown>
          >
        }
        return (options.parse as (v: unknown) => T)(value)
      },
    })
  }
  const snapshot = await getConversation(proxyClient, conversationId)
  return { snapshot, rawActivities }
}

interface ActivityCenterAuditRow extends AuditAttemptRow {
  conversationId: string
  conversationTitle: string
  projectId: string | null
}

function extractAuditRowsFromConversation(
  rawActivities: Array<Record<string, unknown>>,
  conversationId: string,
  conversationTitle: string,
  projectId: string | null,
): ActivityCenterAuditRow[] {
  const rows: ActivityCenterAuditRow[] = []
  for (let i = 0; i < rawActivities.length; i += 1) {
    const rawEvent = rawActivities[i]
    const eventType = typeof rawEvent.event_type === 'string' ? rawEvent.event_type : ''
    const payload =
      rawEvent.payload && typeof rawEvent.payload === 'object'
        ? (rawEvent.payload as Record<string, unknown>)
        : null
    if (!payload) continue

    const attemptId =
      typeof payload.attempt_id === 'string' && payload.attempt_id.trim()
        ? payload.attempt_id.trim()
        : null
    if (
      eventType !== 'tool.permission_resolved' &&
      eventType !== 'tool.attempt_decided' &&
      eventType !== 'tool.attempt_finished' &&
      !(attemptId && (eventType === 'tool.started' || eventType === 'tool.finished'))
    ) {
      continue
    }

    const eventId =
      typeof rawEvent.event_id === 'string' && rawEvent.event_id.trim()
        ? rawEvent.event_id.trim()
        : `${conversationId}:audit:${i}`
    const toolName =
      typeof payload.tool_name === 'string' && payload.tool_name.trim()
        ? payload.tool_name.trim()
        : typeof payload.tool === 'string'
          ? payload.tool
          : 'ferramenta'
    const decision = typeof payload.decision === 'string' ? payload.decision : null
    const channel = typeof payload.channel === 'string' ? payload.channel : null
    const layer = typeof payload.layer === 'string' ? payload.layer : null
    const initiatorKind = typeof payload.initiator_kind === 'string' ? payload.initiator_kind : null
    const summary =
      typeof rawEvent.summary === 'string' && rawEvent.summary.trim()
        ? rawEvent.summary.trim()
        : `${toolName} (${decision ?? eventType})`
    const timestamp = typeof rawEvent.created_at === 'string' ? rawEvent.created_at : null

    const isDecision =
      eventType === 'tool.permission_resolved' ||
      eventType === 'tool.attempt_decided' ||
      eventType === 'tool.started'
    const status =
      typeof payload.outcome === 'string' && payload.outcome.trim()
        ? payload.outcome.trim()
        : typeof payload.status === 'string' && payload.status.trim()
          ? payload.status.trim()
          : eventType === 'tool.finished'
            ? 'succeeded'
            : decision === 'deny'
              ? 'refused'
              : 'allowed'

    rows.push({
      id: eventId,
      attemptId,
      phase: isDecision ? 'decision' : 'outcome',
      status,
      toolName,
      initiatorKind,
      channel,
      decision,
      layer,
      summary,
      timestamp,
      conversationId,
      conversationTitle,
      projectId,
    })
  }
  return oneRowPerAttempt(rows)
}

function extractPendingApprovalsFromConversation(
  snapshot: Conversation,
  rawActivities: Array<Record<string, unknown>>,
  projectId: string | null,
  locallyResolved: ReadonlySet<string>,
): PendingApprovalItem[] {
  const items: PendingApprovalItem[] = []
  const resolvedRequestIds = new Set<string>()
  const nonPendingRequestIds = new Set<string>()

  for (const rawEvent of rawActivities) {
    const eventType = typeof rawEvent.event_type === 'string' ? rawEvent.event_type : ''
    const payload =
      rawEvent.payload && typeof rawEvent.payload === 'object'
        ? (rawEvent.payload as Record<string, unknown>)
        : null
    if (!payload) continue

    if (
      eventType === 'code_mode.permission_resolved' ||
      eventType === 'tool.permission_resolved'
    ) {
      const reqId =
        typeof payload.request_id === 'string'
          ? payload.request_id
          : payload.permission_request &&
              typeof payload.permission_request === 'object' &&
              typeof (payload.permission_request as Record<string, unknown>).request_id === 'string'
            ? ((payload.permission_request as Record<string, unknown>).request_id as string)
            : null
      if (reqId) {
        resolvedRequestIds.add(reqId)
      }
    }

    const permReq =
      payload.permission_request && typeof payload.permission_request === 'object'
        ? (payload.permission_request as Record<string, unknown>)
        : null
    if (permReq && typeof permReq.request_id === 'string') {
      const status = typeof permReq.status === 'string' ? permReq.status.toLowerCase() : 'pending'
      if (status !== 'pending' && status !== 'waiting_user' && status !== 'waiting_decision') {
        nonPendingRequestIds.add(permReq.request_id)
      }
    }
  }

  for (const event of snapshot.activities) {
    if (
      event.type === 'code_mode.permission_resolved' ||
      event.type === 'tool.permission_resolved'
    ) {
      const reqId = event.toolPermission?.requestId
      if (reqId) {
        resolvedRequestIds.add(reqId)
      }
    }
  }
  for (const reqId of collectDurableSettledPermissions(snapshot.activities).keys()) {
    resolvedRequestIds.add(reqId)
  }

  const fallbackTurnId =
    snapshot.turns[snapshot.turns.length - 1]?.turn_id ??
    snapshot.activities[snapshot.activities.length - 1]?.turnId ??
    'turn-1'
  const seenKeys = new Set<string>()
  const convId = snapshot.conversation_id
  const convTitle = snapshot.title || 'Conversa sem título'

  for (const event of snapshot.activities) {
    if (event.toolPermission) {
      const perm = event.toolPermission
      const key = `tool:${convId}:${perm.requestId}`
      if (
        !seenKeys.has(key) &&
        !locallyResolved.has(key) &&
        !resolvedRequestIds.has(perm.requestId) &&
        !nonPendingRequestIds.has(perm.requestId) &&
        perm.state !== 'allowed' &&
        perm.state !== 'denied' &&
        event.state !== 'completed'
      ) {
        seenKeys.add(key)
        items.push({
          kind: 'toolPermission',
          key,
          conversationId: convId,
          conversationTitle: convTitle,
          projectId,
          turnId: perm.turnId || event.turnId || fallbackTurnId,
          requestId: perm.requestId,
          toolName: perm.toolName,
          command: perm.command ?? perm.launchSpec?.command ?? null,
          reason: perm.reason ?? null,
          suggestedRule: perm.ruleSuggestion ?? null,
          launchSpec: perm.launchSpec,
          summary: event.summary || `Permissão para ${perm.toolName}`,
        })
      }
    }

    if (event.planApproval && event.state !== 'completed') {
      const key = `plan:${convId}:${event.eventId}`
      if (!seenKeys.has(key) && !locallyResolved.has(key)) {
        seenKeys.add(key)
        items.push({
          kind: 'planApproval',
          key,
          conversationId: convId,
          conversationTitle: convTitle,
          projectId,
          planPath: event.planApproval.plan_path ?? null,
          summary: event.summary || 'Plano pronto para aprovação',
        })
      }
    }

    if (event.workspaceTrust) {
      const key = `trust:${convId}:${event.workspaceTrust.path}`
      if (!seenKeys.has(key) && !locallyResolved.has(key)) {
        seenKeys.add(key)
        items.push({
          kind: 'workspaceTrust',
          key,
          conversationId: convId,
          conversationTitle: convTitle,
          projectId,
          path: event.workspaceTrust.path,
          summary: event.summary || `Confiar na pasta ${event.workspaceTrust.path}`,
        })
      }
    }

    if (event.pluginApproval) {
      const key = `plugin:${convId}:${event.pluginApproval.plugin_id}`
      if (!seenKeys.has(key) && !locallyResolved.has(key)) {
        seenKeys.add(key)
        items.push({
          kind: 'pluginApproval',
          key,
          conversationId: convId,
          conversationTitle: convTitle,
          projectId,
          pluginId: event.pluginApproval.plugin_id,
          displayName: event.pluginApproval.display_name,
          summary: event.summary || `Aprovar plugin ${event.pluginApproval.display_name}`,
        })
      }
    }

    if (event.mcpApproval) {
      const key = `mcp:${convId}:${event.mcpApproval.server_id}`
      if (!seenKeys.has(key) && !locallyResolved.has(key)) {
        seenKeys.add(key)
        items.push({
          kind: 'mcpApproval',
          key,
          conversationId: convId,
          conversationTitle: convTitle,
          projectId,
          serverId: event.mcpApproval.server_id,
          displayName: event.mcpApproval.display_name,
          requiresSecrets: (event.mcpApproval.secret_names?.length ?? 0) > 0,
          summary: event.summary || `Conectar servidor MCP ${event.mcpApproval.display_name}`,
        })
      }
    }

    if (
      snapshot.state === 'waiting_user' &&
      ((event.questions && event.questions.length > 0) || event.codeSessionProposal)
    ) {
      const key = `interaction:${convId}:${event.eventId}`
      if (!seenKeys.has(key) && !locallyResolved.has(key)) {
        seenKeys.add(key)
        items.push({
          kind: 'interaction',
          key,
          conversationId: convId,
          conversationTitle: convTitle,
          projectId,
          summary: event.summary || 'Aguardando resposta na conversa',
        })
      }
    }
  }

  return items
}

const PULSE_DISPATCH_TITLE_PREFIX = '[Pulse Initiative Dispatch'

/** Sessions the Pulse orchestrator opens for an initiative (see pulse/orchestrator.py). */
export function isPulseDispatchConversationTitle(title: string | null | undefined): boolean {
  return typeof title === 'string' && title.trimStart().startsWith(PULSE_DISPATCH_TITLE_PREFIX)
}

export function OrinActivityCenter({
  client,
  activeConversationId,
  liveVoiceOpen = false,
  celebrating = false,
  className,
  onApprovalResolved,
}: OrinActivityCenterProps) {
  const protectedPopover = useProtectedSurface({ position: 'preserve', zIndex: 'preserve' })
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const session = useSession()
  const sessionUserKey = session.mode === 'local' ? 'local-user' : (session.user?.userId ?? null)
  const navigate = useNavigate()
  const { primaryPulse } = usePulseLive()
  const primaryPulseIdentity = useMemo(
    () =>
      resolvePulseAvatarIdentity(
        primaryPulse?.mascot_family,
        primaryPulse?.mascot_preset,
        primaryPulse?.mascot_config,
      ),
    [primaryPulse?.mascot_config, primaryPulse?.mascot_family, primaryPulse?.mascot_preset],
  )

  // Initial state is unknown (`null`) until settings resolve so native OS notifications
  // never fire prematurely when `system_notifications` is disabled by the user.
  const systemNotificationsEnabledRef = useRef<boolean | null>(null)
  useEffect(() => {
    let active = true
    systemNotificationsEnabledRef.current = null
    getCodeModeSettings(apiClient)
      .then((settings) => {
        if (!active) return
        systemNotificationsEnabledRef.current = Boolean(settings.system_notifications)
      })
      .catch(() => {
        if (!active) return
        systemNotificationsEnabledRef.current = false
      })
    return () => {
      active = false
    }
  }, [apiClient])

  const [open, setOpen] = useState(false)
  const [approvals, setApprovals] = useState<PendingApprovalItem[]>([])
  const [rawUnreadUpdates, setUnreadUpdates] = useState<UnreadSessionUpdate[]>([])
  const unreadUpdates = useMemo(
    () =>
      activeConversationId
        ? rawUnreadUpdates.filter((item) => item.conversationId !== activeConversationId)
        : rawUnreadUpdates,
    [activeConversationId, rawUnreadUpdates],
  )
  const [runningCount, setRunningCount] = useState(0)
  const [auditRows, setAuditRows] = useState<ActivityCenterAuditRow[]>([])
  const [scheduleAlerts, setScheduleAlerts] = useState<ScheduleAlertItem[]>([])
  const seenScheduleAlertIdsRef = useRef<Set<string>>(new Set())
  const [inFlightKeys, setInFlightKeys] = useState<Record<string, boolean>>({})
  const [actionError, setActionError] = useState<string | null>(null)
  const [globalActivity, setGlobalActivity] = useState<GlobalActivityItem[]>([])
  const [globalFilterTool, setGlobalFilterTool] = useState('')
  const [globalFilterDecision, setGlobalFilterDecision] = useState('')
  const [globalFilterInitiator, setGlobalFilterInitiator] = useState('')
  const [globalLoading, setGlobalLoading] = useState(false)
  const [selectedExplanation, setSelectedExplanation] = useState<PermissionExplanation | null>(null)
  const [explanationLoading, setExplanationLoading] = useState(false)
  const [explanationError, setExplanationError] = useState<string | null>(null)
  const [latestLintReport, setLatestLintReport] = useState<LatestInstructionLintReport | null>(null)
  const seenLintReportIdRef = useRef<number | null>(null)
  const coalescedNoticesRef = useRef<SystemNotice[]>([])
  const coalesceTimerRef = useRef<number | null>(null)
  const approvalsCountRef = useRef<number>(0)

  const enqueueCoalescedSystemNotice = useCallback((notice: SystemNotice) => {
    if (approvalsCountRef.current > 0 || hasPendingApprovalOnActiveScreen()) {
      return
    }
    coalescedNoticesRef.current.push(notice)
    if (coalesceTimerRef.current !== null) return
    coalesceTimerRef.current = window.setTimeout(() => {
      coalesceTimerRef.current = null
      const batch = coalescedNoticesRef.current.splice(0, coalescedNoticesRef.current.length)
      if (batch.length === 0) return
      if (approvalsCountRef.current > 0 || hasPendingApprovalOnActiveScreen()) return
      if (batch.length === 1) {
        notifySystem(batch[0])
        return
      }
      const first = batch[0]
      notifySystem({
        ...first,
        title: `Orin · ${batch.length} alertas`,
        body: batch.map((n) => n.title).slice(0, 3).join(' • '),
        tag: 'orin:activity:coalesced',
      })
    }, 1500)
  }, [])

  const rootRef = useRef<HTMLDivElement | null>(null)
  const mountedRef = useRef<boolean>(true)
  const refreshSeqRef = useRef<number>(0)
  const abortControllerRef = useRef<AbortController | null>(null)
  const globalRefreshTimerRef = useRef<number | null>(null)
  const globalRefreshUrgentRef = useRef<boolean>(false)
  const activeConversationIdRef = useRef<string | undefined>(activeConversationId)
  const liveVoiceOpenRef = useRef<boolean>(Boolean(liveVoiceOpen))
  const suppressSelfRefreshEventRef = useRef<boolean>(false)
  const detailCacheRef = useRef<
    Map<
      string,
      {
        updatedAt: string
        state: string
        snapshot: Conversation
        rawActivities: Array<Record<string, unknown>>
      }
    >
  >(new Map())
  const inFlightRef = useRef<Set<string>>(new Set())
  const locallyResolvedRef = useRef<Set<string>>(new Set())
  const activeBackgroundIdsRef = useRef<Set<string>>(new Set())
  const hasSeededInitialRef = useRef<boolean>(false)
  const lastCatalogSignatureRef = useRef<string | null>(null)
  const lastApiClientRef = useRef<ApiClient>(apiClient)
  const latestCatalogRef = useRef<
    Array<{
      conversationId: string
      title: string
      state: string
      updatedAt: string
      projectId: string | null
      projectName: string | null
    }>
  >([])

  const refreshActivityCenter = useCallback(async (options?: { fromExternalRefreshEvent?: boolean }) => {
    if (lastApiClientRef.current !== apiClient) {
      lastApiClientRef.current = apiClient
      detailCacheRef.current.clear()
      lastCatalogSignatureRef.current = null
    }
    abortControllerRef.current?.abort()
    const controller = new AbortController()
    abortControllerRef.current = controller
    const { signal } = controller
    const signaledClient = withAbortSignal(apiClient, signal)
    const seq = ++refreshSeqRef.current
    let convListOk = true
    let projectListOk = true
    const [convResp, projectResp] = await Promise.all([
      listConversations(signaledClient).catch(() => {
        convListOk = false
        return { items: [] }
      }),
      listProjectSidebar(signaledClient).catch((err): { items: ProjectSidebarItem[] } => {
        if (!(err instanceof ApiError && err.code === 'invalid_response')) {
          projectListOk = false
        }
        return { items: [] }
      }),
    ])
    if (
      signal.aborted ||
      !mountedRef.current ||
      seq !== refreshSeqRef.current ||
      !convListOk ||
      !projectListOk
    ) {
      return
    }

    const convList = Array.isArray(convResp?.items) ? convResp.items : []
    const projectList = Array.isArray(projectResp?.items) ? projectResp.items : []

    const catalogMap = new Map<
      string,
      {
        conversationId: string
        title: string
        state: string
        updatedAt: string
        projectId: string | null
        projectName: string | null
      }
    >()

    for (const item of convList) {
      if (!item?.conversation_id) continue
      catalogMap.set(item.conversation_id, {
        conversationId: item.conversation_id,
        title: item.title || 'Conversa sem título',
        state: item.state || 'idle',
        updatedAt: item.updated_at ?? '',
        projectId: null,
        projectName: null,
      })
    }

    for (const project of projectList) {
      for (const conv of project.chats ?? []) {
        if (!conv?.conversation_id) continue
        const existing = catalogMap.get(conv.conversation_id)
        catalogMap.set(conv.conversation_id, {
          conversationId: conv.conversation_id,
          title: conv.title || existing?.title || 'Conversa sem título',
          state: conv.state || existing?.state || 'idle',
          updatedAt: conv.updated_at ?? existing?.updatedAt ?? '',
          projectId: project.project_id,
          projectName: project.name,
        })
      }
    }

    const currentActiveId = activeConversationIdRef.current
    const catalog = Array.from(catalogMap.values())
    latestCatalogRef.current = catalog

    const catalogSignature = `${catalog.length}|${catalog
      .filter((entry) => ACTIVE_SESSION_STATES.has(entry.state) || entry.state === 'waiting_user')
      .map((entry) => `${entry.conversationId}:${entry.state}`)
      .sort()
      .join(',')}`
    const prevCatalogSignature = lastCatalogSignatureRef.current
    lastCatalogSignatureRef.current = catalogSignature
    if (
      prevCatalogSignature !== null &&
      prevCatalogSignature !== catalogSignature &&
      !options?.fromExternalRefreshEvent
    ) {
      suppressSelfRefreshEventRef.current = true
      try {
        window.dispatchEvent(new Event('orin:conversations-updated'))
      } finally {
        suppressSelfRefreshEventRef.current = false
      }
    }

    for (const cachedId of detailCacheRef.current.keys()) {
      if (!catalogMap.has(cachedId) && cachedId !== currentActiveId) {
        detailCacheRef.current.delete(cachedId)
      }
    }
    for (const entry of catalog) {
      if (entry.state !== 'waiting_user' || !entry.updatedAt) {
        detailCacheRef.current.delete(entry.conversationId)
      }
    }

    const lastSeen = readLastSeenMap()
    const isFirstSeed = !hasSeededInitialRef.current && Object.keys(lastSeen).length === 0
    let lastSeenMutated = false

    if (isFirstSeed) {
      hasSeededInitialRef.current = true
      for (const entry of catalog) {
        if (ACTIVE_SESSION_STATES.has(entry.state)) {
          if (entry.conversationId !== currentActiveId) {
            activeBackgroundIdsRef.current.add(entry.conversationId)
          }
        } else if (entry.state === 'completed' || entry.state === 'failed') {
          lastSeen[entry.conversationId] = sessionVersionStamp(entry)
          lastSeenMutated = true
        }
      }
    } else {
      hasSeededInitialRef.current = true
    }

    if (currentActiveId) {
      const activeEntry = catalogMap.get(currentActiveId)
      if (activeEntry) {
        const stamp = sessionVersionStamp(activeEntry)
        if (lastSeen[currentActiveId] !== stamp) {
          lastSeen[currentActiveId] = stamp
          lastSeenMutated = true
        }
      }
      activeBackgroundIdsRef.current.delete(currentActiveId)
    }

    if (lastSeenMutated) {
      writeLastSeenMap(lastSeen)
    }

    const inspectCandidates = catalog.filter((entry) =>
      INSPECTABLE_SESSION_STATES.has(entry.state),
    )
    if (currentActiveId && !catalogMap.has(currentActiveId)) {
      inspectCandidates.push({
        conversationId: currentActiveId,
        title: 'Conversa atual',
        state: 'waiting_user',
        updatedAt: '',
        projectId: null,
        projectName: null,
      })
    }

    const detailResults: Array<{
      entry: (typeof inspectCandidates)[number]
      snapshot: Conversation
      rawActivities: Array<Record<string, unknown>>
    } | null> = new Array(inspectCandidates.length).fill(null)

    const uncachedQueue: Array<{
      index: number
      entry: (typeof inspectCandidates)[number]
    }> = []

    for (let i = 0; i < inspectCandidates.length; i += 1) {
      const entry = inspectCandidates[i]
      if (entry.state === 'waiting_user' && Boolean(entry.updatedAt)) {
        const cached = detailCacheRef.current.get(entry.conversationId)
        if (cached && cached.state === entry.state && cached.updatedAt === entry.updatedAt) {
          detailResults[i] = {
            entry,
            snapshot: cached.snapshot,
            rawActivities: cached.rawActivities,
          }
          continue
        }
      }
      uncachedQueue.push({ index: i, entry })
    }

    const maxConcurrency = 2
    let cursor = 0
    const workerCount = Math.min(maxConcurrency, uncachedQueue.length)
    const workers = Array.from({ length: workerCount }, async () => {
      while (!signal.aborted && mountedRef.current && seq === refreshSeqRef.current) {
        const nextIdx = cursor
        cursor += 1
        if (nextIdx >= uncachedQueue.length) break
        const { index, entry } = uncachedQueue[nextIdx]
        try {
          const { snapshot, rawActivities } = await fetchConversationWithRawActivities(
            apiClient,
            entry.conversationId,
            signal,
          )
          if (signal.aborted || !mountedRef.current || seq !== refreshSeqRef.current) {
            return
          }
          if (entry.state === 'waiting_user' && Boolean(entry.updatedAt)) {
            detailCacheRef.current.set(entry.conversationId, {
              updatedAt: entry.updatedAt,
              state: entry.state,
              snapshot,
              rawActivities,
            })
          } else {
            detailCacheRef.current.delete(entry.conversationId)
          }
          detailResults[index] = { entry, snapshot, rawActivities }
        } catch (err) {
          if (isAbortError(err) || signal.aborted) {
            return
          }
          detailResults[index] = null
        }
      }
    })

    await Promise.all(workers)
    if (signal.aborted || !mountedRef.current || seq !== refreshSeqRef.current) return

    const nextApprovals: PendingApprovalItem[] = []
    const nextAuditRows: ActivityCenterAuditRow[] = []
    const nextScheduleAlerts: ScheduleAlertItem[] = []
    const conversationsWithPendingApprovals = new Set<string>()

    for (const detail of detailResults) {
      if (!detail) continue
      const extracted = extractPendingApprovalsFromConversation(
        detail.snapshot,
        detail.rawActivities,
        detail.entry.projectId,
        locallyResolvedRef.current,
      )
      if (extracted.length > 0) {
        conversationsWithPendingApprovals.add(detail.entry.conversationId)
        nextApprovals.push(...extracted)
      }
      const extractedAudit = extractAuditRowsFromConversation(
        detail.rawActivities,
        detail.entry.conversationId,
        detail.snapshot.title || detail.entry.title || 'Conversa sem título',
        detail.entry.projectId,
      )
      if (extractedAudit.length > 0) {
        nextAuditRows.push(...extractedAudit)
      }
      for (const raw of detail.rawActivities) {
        if (raw.event_type !== 'notification.pushed') continue
        const payload =
          raw.payload && typeof raw.payload === 'object' && !Array.isArray(raw.payload)
            ? (raw.payload as Record<string, unknown>)
            : null
        const notifyKind = typeof payload?.notify_kind === 'string' ? payload.notify_kind : ''
        const scheduleId = typeof payload?.schedule_id === 'string' ? payload.schedule_id : ''
        if (!scheduleId || (notifyKind !== 'first_failure' && notifyKind !== 'auto_paused')) continue
        const alertId = typeof raw.event_id === 'string' && raw.event_id ? raw.event_id : `${scheduleId}:${notifyKind}`
        const title =
          typeof payload?.title === 'string' && payload.title
            ? payload.title
            : notifyKind === 'auto_paused'
              ? 'Agenda pausada automaticamente'
              : 'Falha na execução de agenda'
        const message =
          typeof payload?.message === 'string' && payload.message
            ? payload.message
            : typeof raw.summary === 'string'
              ? raw.summary
              : title
        nextScheduleAlerts.push({
          id: alertId,
          conversationId: detail.entry.conversationId,
          projectId: detail.entry.projectId,
          scheduleId,
          notifyKind,
          title,
          message,
        })
      }
    }

    const nextUnread: UnreadSessionUpdate[] = []
    const activeIdNow = activeConversationIdRef.current
    for (const entry of catalog) {
      if (entry.conversationId === activeIdNow) continue

      if (ACTIVE_SESSION_STATES.has(entry.state)) {
        activeBackgroundIdsRef.current.add(entry.conversationId)
        continue
      }

      if (conversationsWithPendingApprovals.has(entry.conversationId)) {
        continue
      }

      // Background work the Pulse dispatched for one of its initiatives: the Pulse reports the
      // outcome in its own chat, so the raw dispatch session is not a "Novidade" here.
      if (isPulseDispatchConversationTitle(entry.title)) {
        continue
      }

      const stamp = sessionVersionStamp(entry)
      const wasRunningInBackground = activeBackgroundIdsRef.current.has(entry.conversationId)
      const seenStamp = lastSeen[entry.conversationId]

      if (
        (entry.state === 'completed' || entry.state === 'failed' || entry.state === 'waiting_user') &&
        (wasRunningInBackground || (seenStamp !== undefined && seenStamp !== stamp))
      ) {
        nextUnread.push({
          conversationId: entry.conversationId,
          title: entry.title,
          state: entry.state,
          updatedAt: entry.updatedAt,
          projectId: entry.projectId,
          projectName: entry.projectName,
        })
      }
    }

    if (signal.aborted || !mountedRef.current || seq !== refreshSeqRef.current) return
    const nextRunningCount = catalog.filter((entry) => ACTIVE_SESSION_STATES.has(entry.state)).length
    setApprovals(nextApprovals)
    approvalsCountRef.current = nextApprovals.length
    setUnreadUpdates(nextUnread)
    setRunningCount(nextRunningCount)
    setAuditRows(oneRowPerAttempt(nextAuditRows).slice(-20))
    setScheduleAlerts(nextScheduleAlerts.slice(-10))
    const windowUnfocused =
      typeof document !== 'undefined' &&
      (document.hidden || (typeof document.hasFocus === 'function' && !document.hasFocus()))
    const hasPendingApproval = nextApprovals.length > 0 || hasPendingApprovalOnActiveScreen()
    for (const alert of nextScheduleAlerts) {
      if (seenScheduleAlertIdsRef.current.has(alert.id)) continue
      seenScheduleAlertIdsRef.current.add(alert.id)
      if (windowUnfocused && !hasPendingApproval) {
        enqueueCoalescedSystemNotice({
          title: alert.title,
          body: alert.message,
          conversationId: alert.conversationId,
          projectId: alert.projectId,
          tag: `orin:schedule:${alert.scheduleId}:${alert.notifyKind}`,
          kind: 'attention',
        })
      }
    }
  }, [apiClient, enqueueCoalescedSystemNotice])

  // Updating the viewed conversation must mark it seen locally without restarting the
  // global SSE stream or triggering a burst of conversation snapshot fetches on every tab switch.
  useEffect(() => {
    liveVoiceOpenRef.current = Boolean(liveVoiceOpen)
  }, [liveVoiceOpen])

  useEffect(() => {
    activeConversationIdRef.current = activeConversationId
    if (!activeConversationId) return
    activeBackgroundIdsRef.current.delete(activeConversationId)
    const entry = latestCatalogRef.current.find((item) => item.conversationId === activeConversationId)
    if (entry) {
      const lastSeen = readLastSeenMap()
      const stamp = sessionVersionStamp(entry)
      if (lastSeen[activeConversationId] !== stamp) {
        lastSeen[activeConversationId] = stamp
        writeLastSeenMap(lastSeen)
      }
    }
  }, [activeConversationId])

  useEffect(() => {
    mountedRef.current = true
    const clearScheduledRefresh = () => {
      if (globalRefreshTimerRef.current !== null) {
        window.clearTimeout(globalRefreshTimerRef.current)
        globalRefreshTimerRef.current = null
      }
      globalRefreshUrgentRef.current = false
    }
    const scheduleGlobalRefresh = (urgent: boolean) => {
      if (!mountedRef.current) return
      if (globalRefreshTimerRef.current !== null) {
        if (!urgent || globalRefreshUrgentRef.current) return
        window.clearTimeout(globalRefreshTimerRef.current)
      }
      globalRefreshUrgentRef.current = urgent
      const delayMs = urgent ? GLOBAL_EVENT_URGENT_DEBOUNCE_MS : GLOBAL_EVENT_NORMAL_DEBOUNCE_MS
      globalRefreshTimerRef.current = window.setTimeout(() => {
        globalRefreshTimerRef.current = null
        globalRefreshUrgentRef.current = false
        if (!mountedRef.current) return
        void refreshActivityCenter()
      }, delayMs)
    }

    void refreshActivityCenter()
    const unsubscribeGlobalEvents = subscribeGlobalEvents({
      client: apiClient,
      sessionUserKey,
      pollIntervalMs: POLL_INTERVAL_MS,
      onEvent: (event) => {
        if (!mountedRef.current) return
        if (event.kind === 'theme.changed') return
        if (isPulseGlobalEventKind(event.kind)) {
          emitPulseUpdatedEvent(event)
          if (
            event.kind === 'pulse.message.delivered' ||
            event.kind === 'pulse.initiative.created'
          ) {
            const parsedNotice = parsePulseMessageNotice(event.kind, event.payload)
            if (parsedNotice) {
              dispatchPulseMessageNotice(parsedNotice, {
                activeConversationId: activeConversationIdRef.current,
                liveVoiceOpen: liveVoiceOpenRef.current,
                systemNotificationsEnabled: systemNotificationsEnabledRef.current,
              })
            }
          }
          scheduleGlobalRefresh(true)
          return
        }
        const rawEventType = typeof event.payload.event_type === 'string' ? event.payload.event_type : ''
        if (event.kind === 'activity.updated' && rawEventType && NOISY_GLOBAL_ACTIVITY_TYPES.has(rawEventType)) {
          return
        }
        const urgent =
          event.kind === 'approval.pending' ||
          event.kind === 'schedule.alert' ||
          event.kind === 'notification.pushed' ||
          rawEventType === 'tool.permission_resolved' ||
          rawEventType === 'code_mode.permission_resolved'
        scheduleGlobalRefresh(urgent)
      },
      onPollTick: () => {
        if (!mountedRef.current) return
        clearScheduledRefresh()
        void refreshActivityCenter()
      },
    })

    const handleRefreshEvent = () => {
      if (suppressSelfRefreshEventRef.current) return
      clearScheduledRefresh()
      void refreshActivityCenter({ fromExternalRefreshEvent: true })
    }

    window.addEventListener('orin:conversations-updated', handleRefreshEvent)
    window.addEventListener('orin:projects-updated', handleRefreshEvent)
    window.addEventListener('orin:activity-center-refresh', handleRefreshEvent)

    return () => {
      mountedRef.current = false
      clearScheduledRefresh()
      unsubscribeGlobalEvents()
      if (coalesceTimerRef.current !== null) {
        window.clearTimeout(coalesceTimerRef.current)
        coalesceTimerRef.current = null
      }
      coalescedNoticesRef.current = []
      abortControllerRef.current?.abort()
      abortControllerRef.current = null
      window.removeEventListener('orin:conversations-updated', handleRefreshEvent)
      window.removeEventListener('orin:projects-updated', handleRefreshEvent)
      window.removeEventListener('orin:activity-center-refresh', handleRefreshEvent)
    }
  }, [apiClient, refreshActivityCenter, sessionUserKey])

  useEffect(() => {
    if (!open) return

    function handleKeyDown(event: KeyboardEvent) {
      if (isKeyboardCaptureEvent(event)) return
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        setOpen(false)
      }
    }

    function handlePointerDown(event: PointerEvent) {
      const target = event.target as Node | null
      if (rootRef.current && target && !rootRef.current.contains(target)) {
        setOpen(false)
      }
    }

    document.addEventListener('keydown', handleKeyDown)
    document.addEventListener('pointerdown', handlePointerDown)
    return () => {
      document.removeEventListener('keydown', handleKeyDown)
      document.removeEventListener('pointerdown', handlePointerDown)
    }
  }, [open])

  const pendingCount = approvals.length
  const totalCount = pendingCount + unreadUpdates.length
  const hasAttention = totalCount > 0
  const statusDot: 'online' | 'none' = hasAttention ? 'online' : 'none'
  // The mascot only asks for attention when something is actually blocked on the person
  // (a pending approval). Sessions that finished in the background show up in the badge and
  // the status dot; making the Pulse character bounce for them read as "the Pulse has
  // something pending" when it did not.
  const mappedPulseState: PulseSemanticState = celebrating
    ? 'celebrating'
    : pendingCount > 0
      ? 'needs_approval'
      : runningCount > 0
        ? 'orchestrating'
        : 'idle'

  const triggerLabel = useMemo(() => {
    if (totalCount === 0) return 'Central do Orin (sem pendências)'
    if (approvals.length > 0 && unreadUpdates.length > 0) {
      return `Central do Orin (${approvals.length} aprovações pendentes e ${unreadUpdates.length} novidades)`
    }
    if (approvals.length > 0) {
      return `Central do Orin (${approvals.length} aprovações pendentes)`
    }
    return `Central do Orin (${unreadUpdates.length} novidades)`
  }, [approvals.length, totalCount, unreadUpdates.length])

  function navigateToConversation(conversationId: string, projectId: string | null) {
    const lastSeen = readLastSeenMap()
    const entry = latestCatalogRef.current.find((c) => c.conversationId === conversationId)
    lastSeen[conversationId] = entry ? sessionVersionStamp(entry) : `seen:${conversationId}`
    activeBackgroundIdsRef.current.delete(conversationId)
    writeLastSeenMap(lastSeen)
    setUnreadUpdates((prev) => prev.filter((item) => item.conversationId !== conversationId))
    setOpen(false)
    navigate(
      projectId
        ? `/projects/${encodeURIComponent(projectId)}/chats/${encodeURIComponent(conversationId)}`
        : `/chats/${encodeURIComponent(conversationId)}`,
    )
  }

  function handleMarkAllRead() {
    const lastSeen = readLastSeenMap()
    for (const entry of latestCatalogRef.current) {
      lastSeen[entry.conversationId] = sessionVersionStamp(entry)
    }
    for (const item of unreadUpdates) {
      lastSeen[item.conversationId] = sessionVersionStamp({
        state: item.state,
        updatedAt: item.updatedAt,
      })
    }
    activeBackgroundIdsRef.current.clear()
    writeLastSeenMap(lastSeen)
    setUnreadUpdates([])
  }

  const refreshActivityCenterRef = useRef(refreshActivityCenter)
  useEffect(() => {
    refreshActivityCenterRef.current = refreshActivityCenter
  }, [refreshActivityCenter])

  async function runGuardedAction(actionKey: string, task: () => Promise<void>) {
    if (inFlightRef.current.has(actionKey)) return
    inFlightRef.current.add(actionKey)
    setInFlightKeys((prev) => ({ ...prev, [actionKey]: true }))
    setActionError(null)

    try {
      await task()
      locallyResolvedRef.current.add(actionKey)
      if (!mountedRef.current) return
      setApprovals((prev) => prev.filter((item) => item.key !== actionKey))
      suppressSelfRefreshEventRef.current = true
      try {
        window.dispatchEvent(new CustomEvent('orin:conversations-updated'))
        window.dispatchEvent(new CustomEvent('orin:activity-center-refresh'))
      } finally {
        suppressSelfRefreshEventRef.current = false
      }
      onApprovalResolved?.()
      if (mountedRef.current) {
        await refreshActivityCenterRef.current()
      }
    } catch (caught) {
      if (mountedRef.current) {
        setActionError(
          caught instanceof Error ? caught.message : 'Não foi possível concluir a ação agora.',
        )
      }
    } finally {
      inFlightRef.current.delete(actionKey)
      if (mountedRef.current) {
        setInFlightKeys((prev) => {
          const next = { ...prev }
          delete next[actionKey]
          return next
        })
      }
    }
  }

  function handleResolveToolPermission(
    item: PendingToolPermissionApproval,
    decision: 'allow_once' | 'allow_always' | 'deny',
  ) {
    detailCacheRef.current.delete(item.conversationId)
    void runGuardedAction(item.key, async () => {
      try {
        await submitToolPermission(
          apiClient,
          item.conversationId,
          item.turnId,
          item.requestId,
          decision,
        )
      } catch (caught) {
        if (caught instanceof ApiError && (caught.status === 404 || caught.status === 409)) {
          // Request already expired or was answered elsewhere; dismiss it cleanly on refresh.
          detailCacheRef.current.delete(item.conversationId)
          return
        }
        throw caught
      }
      detailCacheRef.current.delete(item.conversationId)
    })
  }

  function handleResolvePlan(item: PendingPlanApproval) {
    detailCacheRef.current.delete(item.conversationId)
    void runGuardedAction(item.key, async () => {
      await updateConversationPermissionMode(
        apiClient,
        item.conversationId,
        'accept_edits',
      ).catch(() => undefined)
      await sendConversationMessage(apiClient, item.conversationId, {
        message: 'Plano aprovado. Pode executar.',
        mode: 'code',
        permission_mode: 'accept_edits',
      })
      detailCacheRef.current.delete(item.conversationId)
    })
  }

  function handleTrustWorkspace(item: PendingWorkspaceTrustApproval) {
    detailCacheRef.current.delete(item.conversationId)
    void runGuardedAction(item.key, async () => {
      await trustConversationWorkspace(apiClient, item.conversationId)
      detailCacheRef.current.delete(item.conversationId)
    })
  }

  useEffect(() => {
    if (!open) return
    let active = true
    void getLatestInstructionLint(apiClient)
      .then((report) => {
        if (!active) return
        if (report && report.contradiction_count > 0) {
          setLatestLintReport(report)
          if (seenLintReportIdRef.current !== report.id) {
            seenLintReportIdRef.current = report.id
            enqueueCoalescedSystemNotice({
              title: 'Orin · Contradições de memória detectadas',
              body: `${report.contradiction_count} contradição(ões) encontrada(s) nas instruções do workspace.`,
            })
          }
        } else {
          setLatestLintReport(null)
        }
      })
      .catch(() => {
        // Optional endpoint in isolated unit tests
      })
    return () => {
      active = false
    }
  }, [apiClient, open, enqueueCoalescedSystemNotice])

  const loadGlobalActivity = useCallback(async () => {
    setGlobalLoading(true)
    try {
      const page = await listGlobalActivity(apiClient, {
        tool_name: globalFilterTool.trim() || undefined,
        decision: globalFilterDecision || undefined,
        initiator_kind: globalFilterInitiator || undefined,
        limit: 50,
      })
      if (mountedRef.current) {
        setGlobalActivity(page.items)
      }
    } catch {
      // Optional global endpoint may not be mocked in isolated unit tests
    } finally {
      if (mountedRef.current) {
        setGlobalLoading(false)
      }
    }
  }, [apiClient, globalFilterDecision, globalFilterInitiator, globalFilterTool])

  const handleExplainEvent = useCallback(
    async (eventId: string) => {
      setExplanationError(null)
      setExplanationLoading(true)
      try {
        const exp = await explainActivityEvent(apiClient, eventId)
        if (mountedRef.current) {
          setSelectedExplanation(exp)
        }
      } catch (caught) {
        if (mountedRef.current) {
          setExplanationError(
            caught instanceof Error ? caught.message : 'Não foi possível explicar esta decisão.',
          )
        }
      } finally {
        if (mountedRef.current) {
          setExplanationLoading(false)
        }
      }
    },
    [apiClient],
  )

  const handleExportCsv = useCallback(() => {
    const url = buildActivityExportCsvUrl({
      tool_name: globalFilterTool.trim() || undefined,
      decision: globalFilterDecision || undefined,
      initiator_kind: globalFilterInitiator || undefined,
    })
    if (typeof window !== 'undefined') {
      window.open(url, '_blank', 'noopener,noreferrer')
    }
  }, [globalFilterDecision, globalFilterInitiator, globalFilterTool])

  const classes = ['orin-activity-center', className].filter(Boolean).join(' ')

  return (
    <div ref={rootRef} className={classes} data-testid="orin-activity-center">
      <button
        type="button"
        className="orin-activity-center__trigger"
        data-testid="orin-activity-center-trigger"
        aria-label={triggerLabel}
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={() => setOpen((prev) => !prev)}
      >
        <span
          data-testid="orin-mascot"
          data-status-dot={statusDot}
          data-celebrating={celebrating ? 'true' : 'false'}
          className={`orin-mascot orin-mascot--pulse-host${celebrating ? ' is-celebrating' : ''}`}
          style={{ width: '30px', height: '30px' }}
        >
          <PulseAvatar
            family={primaryPulseIdentity.family}
            preset={primaryPulseIdentity.preset}
            config={primaryPulse?.mascot_config}
            size={30}
            state={mappedPulseState}
            decorative
          />
          {statusDot !== 'none' && (
            <span
              data-testid="orin-mascot-status-dot"
              className={`orin-mascot__status-dot orin-mascot__status-dot--${statusDot}`}
              aria-hidden="true"
            />
          )}
        </span>
        {totalCount > 0 && (
          <span
            className="orin-activity-center__badge"
            data-testid="orin-activity-center-badge"
          >
            {totalCount}
          </span>
        )}
      </button>

      {open && (
        <section
          className="orin-activity-center__popover"
          data-testid="orin-activity-center-popover"
          role="dialog"
          aria-label="Central de atividades e aprovações do Orin"
          {...protectedPopover}
        >
          <header className="orin-activity-center__header">
            <div className="orin-activity-center__header-titles">
              <strong className="orin-activity-center__title">Central do Orin</strong>
              <span className="orin-activity-center__subtitle">
                {totalCount > 0
                  ? `${totalCount} ${totalCount === 1 ? 'item requer atenção' : 'itens requerem atenção'}`
                  : 'Tudo em dia'}
              </span>
            </div>
            <OrinProtectedSeal />
            {unreadUpdates.length > 0 && (
              <button
                type="button"
                className="orin-activity-center__mark-read-btn"
                onClick={handleMarkAllRead}
              >
                Marcar tudo como lido
              </button>
            )}
          </header>

          {actionError && (
            <p className="orin-activity-center__error" role="alert">
              {actionError}
            </p>
          )}

          {latestLintReport && latestLintReport.contradiction_count > 0 && (
            <div
              className="orin-activity-center__card"
              data-testid="orin-activity-center-lint-alert"
              role="status"
            >
              <div className="orin-activity-center__card-head">
                <strong>Contradições detectadas ({latestLintReport.contradiction_count})</strong>
                <button
                  type="button"
                  className="orin-activity-center__btn orin-activity-center__btn--secondary"
                  onClick={() => {
                    setOpen(false)
                    navigate('/memory')
                  }}
                >
                  Revisar memórias
                </button>
              </div>
              <p className="orin-activity-center__summary">
                O linter periódico encontrou {latestLintReport.contradiction_count} contradição(ões)
                entre memórias e instruções do workspace.
              </p>
            </div>
          )}

          {totalCount === 0 && auditRows.length === 0 && scheduleAlerts.length === 0 ? (
            <div className="orin-activity-center__empty" data-testid="orin-activity-center-empty">
              <p className="orin-activity-center__empty-text">
                Nenhuma aprovação pendente ou novidade no momento.
              </p>
            </div>
          ) : (
            <div className="orin-activity-center__body">
              {approvals.length > 0 && (
                <div
                  className="orin-activity-center__section"
                  data-testid="orin-activity-center-approvals"
                >
                  <h3 className="orin-activity-center__section-title">
                    Aprovações pendentes ({approvals.length})
                  </h3>
                  <ul className="orin-activity-center__list">
                    {approvals.map((item) => {
                      const busy = Boolean(inFlightKeys[item.key])
                      return (
                        <li key={item.key} className="orin-activity-center__card">
                          <div className="orin-activity-center__card-head">
                            <button
                              type="button"
                              className="orin-activity-center__session-link"
                              onClick={() =>
                                navigateToConversation(item.conversationId, item.projectId)
                              }
                            >
                              {item.conversationTitle}
                            </button>
                            <span className="orin-activity-center__kind-pill">
                              {item.kind === 'toolPermission'
                                ? item.toolName
                                : item.kind === 'planApproval'
                                  ? 'Plano'
                                  : item.kind === 'workspaceTrust'
                                    ? 'Workspace'
                                    : item.kind === 'pluginApproval'
                                      ? 'Plugin'
                                      : item.kind === 'mcpApproval'
                                        ? 'MCP'
                                        : 'Ação'}
                            </span>
                          </div>

                          <p className="orin-activity-center__card-summary">{item.summary}</p>

                          {item.kind === 'toolPermission' && (
                            <>
                              {(item.command || item.launchSpec?.command) && (
                                <code className="orin-activity-center__code">
                                  {item.command || item.launchSpec?.command}
                                </code>
                              )}
                              {item.launchSpec && (
                                <div
                                  className="orin-activity-center__launch-spec"
                                  data-testid={`activity-center-launch-spec-${item.requestId}`}
                                >
                                  {item.launchSpec.source && (
                                    <div className="orin-activity-center__spec-row">
                                      <span>Origem:</span> <code>{item.launchSpec.source}</code>
                                    </div>
                                  )}
                                  {item.launchSpec.cwd && (
                                    <div className="orin-activity-center__spec-row">
                                      <span>Diretório:</span> <code>{item.launchSpec.cwd}</code>
                                    </div>
                                  )}
                                  {item.launchSpec.url && (
                                    <div className="orin-activity-center__spec-row">
                                      <span>URL:</span> <code>{item.launchSpec.url}</code>
                                    </div>
                                  )}
                                  {item.launchSpec.opaque && (
                                    <div
                                      className="orin-activity-center__opaque-warning"
                                      role="alert"
                                      data-testid={`activity-center-opaque-${item.requestId}`}
                                    >
                                      {item.launchSpec.opaqueWarning || OPAQUE_LAUNCH_WARNING}
                                    </div>
                                  )}
                                  {item.launchSpec.scripts && Object.keys(item.launchSpec.scripts).length > 0 ? (
                                    <div className="orin-activity-center__spec-block">
                                      <span>Scripts do repositório:</span>
                                      <code className="orin-activity-center__code">
                                        {Object.entries(item.launchSpec.scripts)
                                          .map(([name, body]) => `${name}: ${body}`)
                                          .join('\n')}
                                      </code>
                                    </div>
                                  ) : item.launchSpec.scriptBody ? (
                                    <div className="orin-activity-center__spec-block">
                                      <span>Script resolvido:</span>
                                      <code className="orin-activity-center__code">{item.launchSpec.scriptBody}</code>
                                    </div>
                                  ) : null}
                                  {item.launchSpec.env && Object.keys(item.launchSpec.env).length > 0 && (
                                    <div className="orin-activity-center__spec-block">
                                      <span>Variáveis de ambiente extras:</span>
                                      <code className="orin-activity-center__code">
                                        {Object.entries(item.launchSpec.env)
                                          .map(([k, v]) => `${k}=${v}`)
                                          .join('\n')}
                                      </code>
                                    </div>
                                  )}
                                </div>
                              )}
                              {item.reason && (
                                <p className="orin-activity-center__card-reason">{item.reason}</p>
                              )}
                              <div className="orin-activity-center__actions">
                                <button
                                  type="button"
                                  className="orin-activity-center__btn orin-activity-center__btn--primary"
                                  data-testid={`activity-center-allow-once-${item.requestId}`}
                                  disabled={busy}
                                  onClick={() => handleResolveToolPermission(item, 'allow_once')}
                                >
                                  Permitir
                                </button>
                                {!(
                                  (item.toolName.toLowerCase() === 'preview_start' || Boolean(item.launchSpec)) &&
                                  item.launchSpec?.workspaceTrusted === true &&
                                  !item.suggestedRule
                                ) && (
                                <button
                                  type="button"
                                  className="orin-activity-center__btn orin-activity-center__btn--secondary"
                                  data-testid={`activity-center-allow-always-${item.requestId}`}
                                  disabled={busy}
                                  onClick={() => handleResolveToolPermission(item, 'allow_always')}
                                >
                                  {item.toolName.toLowerCase() === 'preview_start' ||
                                  (Boolean(item.launchSpec) && !item.suggestedRule)
                                    ? 'Confiar neste workspace (permanente)'
                                    : 'Sempre permitir'}
                                </button>
                                )}
                                <button
                                  type="button"
                                  className="orin-activity-center__btn orin-activity-center__btn--danger"
                                  data-testid={`activity-center-deny-${item.requestId}`}
                                  disabled={busy}
                                  onClick={() => handleResolveToolPermission(item, 'deny')}
                                >
                                  Negar
                                </button>
                              </div>
                            </>
                          )}

                          {item.kind === 'planApproval' && (
                            <div className="orin-activity-center__actions">
                              <button
                                type="button"
                                className="orin-activity-center__btn orin-activity-center__btn--primary"
                                disabled={busy}
                                onClick={() => handleResolvePlan(item)}
                              >
                                Aprovar plano
                              </button>
                              <button
                                type="button"
                                className="orin-activity-center__btn orin-activity-center__btn--secondary"
                                onClick={() =>
                                  navigateToConversation(item.conversationId, item.projectId)
                                }
                              >
                                Abrir conversa
                              </button>
                            </div>
                          )}

                          {item.kind === 'workspaceTrust' && (
                            <div className="orin-activity-center__actions">
                              <button
                                type="button"
                                className="orin-activity-center__btn orin-activity-center__btn--primary"
                                disabled={busy}
                                onClick={() => handleTrustWorkspace(item)}
                              >
                                Confiar na pasta
                              </button>
                              <button
                                type="button"
                                className="orin-activity-center__btn orin-activity-center__btn--secondary"
                                onClick={() =>
                                  navigateToConversation(item.conversationId, item.projectId)
                                }
                              >
                                Abrir conversa
                              </button>
                            </div>
                          )}

                          {item.kind === 'pluginApproval' && (
                            <div className="orin-activity-center__actions">
                              <button
                                type="button"
                                className="orin-activity-center__btn orin-activity-center__btn--primary"
                                disabled={busy}
                                onClick={() => {
                                  detailCacheRef.current.delete(item.conversationId)
                                  void runGuardedAction(item.key, async () => {
                                    await approvePlugin(apiClient, item.pluginId)
                                    detailCacheRef.current.delete(item.conversationId)
                                  })
                                }}
                              >
                                Aprovar plugin
                              </button>
                              <button
                                type="button"
                                className="orin-activity-center__btn orin-activity-center__btn--secondary"
                                onClick={() =>
                                  navigateToConversation(item.conversationId, item.projectId)
                                }
                              >
                                Abrir conversa
                              </button>
                            </div>
                          )}

                          {item.kind === 'mcpApproval' && (
                            <div className="orin-activity-center__actions">
                              {!item.requiresSecrets && (
                                <button
                                  type="button"
                                  className="orin-activity-center__btn orin-activity-center__btn--primary"
                                  disabled={busy}
                                  onClick={() => {
                                    detailCacheRef.current.delete(item.conversationId)
                                    void runGuardedAction(item.key, async () => {
                                      await approveMcpServer(apiClient, item.serverId, {})
                                      detailCacheRef.current.delete(item.conversationId)
                                    })
                                  }}
                                >
                                  Aprovar MCP
                                </button>
                              )}
                              <button
                                type="button"
                                className="orin-activity-center__btn orin-activity-center__btn--secondary"
                                onClick={() =>
                                  navigateToConversation(item.conversationId, item.projectId)
                                }
                              >
                                {item.requiresSecrets ? 'Configurar segredos' : 'Abrir conversa'}
                              </button>
                            </div>
                          )}

                          {item.kind === 'interaction' && (
                            <div className="orin-activity-center__actions">
                              <button
                                type="button"
                                className="orin-activity-center__btn orin-activity-center__btn--primary"
                                onClick={() =>
                                  navigateToConversation(item.conversationId, item.projectId)
                                }
                              >
                                Responder na conversa
                              </button>
                            </div>
                          )}
                        </li>
                      )
                    })}
                  </ul>
                </div>
              )}

              {unreadUpdates.length > 0 && (
                <div
                  className="orin-activity-center__section"
                  data-testid="orin-activity-center-updates"
                >
                  <h3 className="orin-activity-center__section-title">
                    Novidades ({unreadUpdates.length})
                  </h3>
                  <ul className="orin-activity-center__list">
                    {unreadUpdates.map((item) => (
                      <li key={item.conversationId} className="orin-activity-center__card">
                        <button
                          type="button"
                          className="orin-activity-center__update-row"
                          data-testid={`activity-center-update-${item.conversationId}`}
                          onClick={() =>
                            navigateToConversation(item.conversationId, item.projectId)
                          }
                        >
                          <span className="orin-activity-center__update-title">{item.title}</span>
                          <span className="orin-activity-center__update-meta">
                            {item.state === 'completed'
                              ? 'Concluída em segundo plano'
                              : item.state === 'failed'
                                ? 'Falhou em segundo plano'
                                : 'Aguardando atenção'}
                          </span>
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {scheduleAlerts.length > 0 && (
                <div
                  className="orin-activity-center__section"
                  data-testid="orin-activity-center-schedule-alerts"
                >
                  <h3 className="orin-activity-center__section-title">
                    Alertas de agendas ({scheduleAlerts.length})
                  </h3>
                  <ul className="orin-activity-center__list">
                    {scheduleAlerts.map((alert) => (
                      <li key={alert.id} className="orin-activity-center__card">
                        <button
                          type="button"
                          className="orin-activity-center__update-row"
                          data-testid={`activity-center-schedule-alert-${alert.scheduleId}`}
                          onClick={() =>
                            navigateToConversation(alert.conversationId, alert.projectId)
                          }
                        >
                          <span className="orin-activity-center__update-title">{alert.title}</span>
                          <span className="orin-activity-center__update-meta">{alert.message}</span>
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {auditRows.length > 0 && (
                <div
                  className="orin-activity-center__section"
                  data-testid="orin-activity-center-audit"
                >
                  <div className="orin-activity-center__card-head">
                    <h3 className="orin-activity-center__section-title">
                      Decisões recentes ({auditRows.length})
                    </h3>
                    <button
                      type="button"
                      className="orin-activity-center__btn orin-activity-center__btn--secondary"
                      data-testid="activity-export-csv-btn"
                      onClick={handleExportCsv}
                    >
                      Exportar CSV
                    </button>
                  </div>
                  <div className="orin-activity-center__filters" data-testid="activity-global-filters">
                    <input
                      type="text"
                      className="orin-activity-center__field orin-activity-center__field--search"
                      aria-label="Filtrar ferramenta"
                      placeholder="Filtrar ferramenta"
                      value={globalFilterTool}
                      onChange={(e) => setGlobalFilterTool(e.target.value)}
                      data-testid="activity-filter-tool"
                    />
                    <select
                      className="orin-activity-center__field"
                      aria-label="Filtrar decisão"
                      value={globalFilterDecision}
                      onChange={(e) => setGlobalFilterDecision(e.target.value)}
                      data-testid="activity-filter-decision"
                    >
                      <option value="">Todas decisões</option>
                      <option value="allow">Permitidas</option>
                      <option value="ask">Perguntadas</option>
                      <option value="deny">Negadas</option>
                    </select>
                    <select
                      className="orin-activity-center__field"
                      aria-label="Filtrar origem"
                      value={globalFilterInitiator}
                      onChange={(e) => setGlobalFilterInitiator(e.target.value)}
                      data-testid="activity-filter-initiator"
                    >
                      <option value="">Todas origens</option>
                      <option value="person">Pessoa</option>
                      <option value="schedule">Agenda</option>
                      <option value="subagent">Subagente</option>
                      <option value="channel">Canal</option>
                    </select>
                    <button
                      type="button"
                      className="orin-activity-center__btn orin-activity-center__btn--secondary"
                      data-testid="activity-filter-apply"
                      disabled={globalLoading}
                      onClick={() => void loadGlobalActivity()}
                    >
                      {globalLoading ? 'Buscando...' : 'Filtrar'}
                    </button>
                  </div>
                  <ul className="orin-activity-center__list">
                    {(globalActivity.length > 0
                      ? globalActivity.map((item) => ({
                          id: item.event_id,
                          toolName: item.tool_name,
                          initiatorKind: item.initiator_kind,
                          channel: item.channel,
                          decision: item.decision,
                          status: item.outcome,
                          summary: item.summary,
                        }))
                      : auditRows
                    ).map((row) => (
                      <li key={row.id} className="orin-activity-center__card orin-activity-center__card--decision">
                        <div className="orin-activity-center__card-head">
                          <span className="orin-activity-center__kind-pill">
                            {row.toolName ?? 'ferramenta'}
                          </span>
                          <span className="orin-activity-center__update-meta">
                            {[row.initiatorKind, row.channel, row.decision ?? row.status]
                              .filter(Boolean)
                              .join(' · ')}
                          </span>
                          <button
                            type="button"
                            className="orin-activity-center__btn orin-activity-center__btn--secondary"
                            data-testid={`activity-why-${row.id}`}
                            onClick={() => void handleExplainEvent(row.id)}
                          >
                            Por quê?
                          </button>
                        </div>
                        {row.summary && (
                          <p className="orin-activity-center__summary">{row.summary}</p>
                        )}
                      </li>
                    ))}
                  </ul>
                  {explanationLoading && (
                    <p className="orin-activity-center__summary">Carregando explicação...</p>
                  )}
                  {explanationError && (
                    <p className="orin-activity-center__error" role="alert">
                      {explanationError}
                    </p>
                  )}
                  {selectedExplanation && (
                    <aside
                      className="orin-activity-center__card"
                      data-testid="activity-explanation-drawer"
                      aria-label="Explicação da decisão"
                    >
                      <div className="orin-activity-center__card-head">
                        <strong>{selectedExplanation.person_label}</strong>
                        <button
                          type="button"
                          className="orin-activity-center__btn orin-activity-center__btn--secondary"
                          onClick={() => setSelectedExplanation(null)}
                        >
                          Fechar
                        </button>
                      </div>
                      <p className="orin-activity-center__summary">
                        Camada: {selectedExplanation.layer || '—'}
                        {selectedExplanation.matched_rule
                          ? ` · Regra: ${selectedExplanation.matched_rule}`
                          : ''}
                        {selectedExplanation.initiator_kind
                          ? ` · Origem: ${selectedExplanation.initiator_kind}`
                          : ''}
                      </p>
                      {selectedExplanation.reason && (
                        <p className="orin-activity-center__summary">
                          {selectedExplanation.reason}
                        </p>
                      )}
                    </aside>
                  )}
                </div>
              )}
            </div>
          )}
        </section>
      )}
    </div>
  )
}
