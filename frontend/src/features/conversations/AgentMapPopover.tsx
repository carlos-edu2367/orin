import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { parseServerTime } from '../../lib/serverTime'
import type { ApiClient } from '../../api/client'
import {
  checkConversationSubagentHealth,
  getConversationOverview,
  listAgentRuns,
  listConversationAgentMessages,
  listConversationBackgroundTasks,
  stopConversationBackgroundTask,
  type AgentRunItem,
  type BackgroundProcessItem,
  type ConversationAgentMessage,
  type ConversationOverview,
  type SubagentDisplayMode,
  type SubagentHealthStatus,
} from '../../api/conversations'
import { isKeyboardCaptureEvent } from '../keybindings/keyboardCapture'
import type { ContextUsage, ConversationActivityEvent, TodoItem } from './activityTypes'
import {
  isAgentStateRunning,
  isMainAgentId,
  publishRunningSubagents,
  RUNNING_AGENT_STATES,
} from './liveSubagentsStore'
import { SubagentInspectorModal } from './SubagentInspectorModal'
import './AgentMapPopover.css'

export type AgentMapControlProps = {
  client: ApiClient
  conversationId: string
  conversationTitle?: string
  mainModelId?: string | null
  mainProvider?: string | null
  contextUsage?: ContextUsage | null
  running?: boolean
  todos?: readonly TodoItem[]
  liveEvents?: readonly ConversationActivityEvent[]
  /** Increment to open the popover declaratively (e.g. from ChatLiveStatusBar). */
  openSignal?: number
  /** Open the popover directly inspecting a specific subagent. */
  externalOpenAgentId?: string | null
  /** Called after externalOpenAgentId has been handled. */
  onExternalOpenHandled?: () => void
  /** Current subagent display mode ('background' | 'inline'). */
  subagentDisplayMode?: SubagentDisplayMode
  /** Quick toggle between background and inline display mode. */
  onToggleSubagentDisplayMode?: () => void
}

type AgentMapTab = 'agents' | 'tasks'
type AgentFilterMode = 'recent' | 'active' | 'all'
type TaskFilterMode = 'all' | 'in_progress' | 'pending' | 'completed'

type UnifiedSubagentNode = {
  agentId: string
  name: string
  subagentType: string
  parentAgentId: string | null
  turnId: string | null
  provider: string | null
  modelId: string | null
  state: string
  health: SubagentHealthStatus
  stalled: boolean
  idleSeconds: number | null
  isRunning: boolean
  taskDigest: string
  currentTool: string | null
  toolCalls: number
  elapsedSeconds: number | null
  inputTokens: number | null
  outputTokens: number | null
  resultRef: string | null
  createdAt: string | null
  lastActivityAt: string | null
  lastWatchdogAlertAt: string | null
  depth: number
}

const HEX_HASH_RE = /^(?:sha256:)?[0-9a-f]{32,64}$/i
const GENERIC_REPLY_SUMMARY_RE = /^recebeu a resposta de\b/i
const GENERIC_SENT_SUMMARY_RE = /^enviou uma tarefa\b/i
const RECENT_INACTIVE_CAP = 6

function cleanReadableDescription(value: string | null | undefined): string {
  const trimmed = typeof value === 'string' ? value.trim() : ''
  if (!trimmed || HEX_HASH_RE.test(trimmed)) return ''
  return trimmed
}

function extractFirstLineSnippet(value: string | null | undefined, maxLen = 160): string {
  const clean = cleanReadableDescription(value)
  if (!clean) return ''
  const collapsed = clean.replace(/\s+/g, ' ').trim()
  if (collapsed.length <= maxLen) return collapsed
  return `${collapsed.slice(0, maxLen - 1).trimEnd()}…`
}

function extractMessageSentTargetId(
  ev: ConversationActivityEvent,
  mainAgentIds: ReadonlySet<string>,
): string | null {
  const rawTo =
    ev.payload?.to_agent_id ??
    ev.payload?.toAgentId ??
    (ev as { to_agent_id?: unknown; toAgentId?: unknown }).to_agent_id ??
    (ev as { to_agent_id?: unknown; toAgentId?: unknown }).toAgentId
  if (typeof rawTo === 'string' && rawTo.trim()) {
    return rawTo.trim()
  }
  if (ev.agentId && !mainAgentIds.has(ev.agentId) && !isMainAgentId(ev.agentId)) {
    return ev.agentId
  }
  return null
}

function isRedundantTypeBadge(name: string, subagentType: string): boolean {
  const normType = subagentType.trim().toLowerCase()
  if (!normType) return true
  const normName = name.trim().toLowerCase()
  if (!normName) return false
  if (normName === normType) return true
  if (normName.startsWith(`${normType}-`)) {
    const suffix = normName.slice(normType.length + 1)
    if (/^\d+$/.test(suffix)) return true
  }
  return false
}

function hasMeasuredRect(rect: DOMRect | null | undefined): rect is DOMRect {
  if (!rect) return false
  return rect.width > 0 || rect.height > 0 || rect.top > 0 || rect.bottom > 0
}

function formatMessageClock(iso: string | null | undefined): string {
  if (!iso) return ''
  try {
    const dt = new Date(parseServerTime(iso))
    if (Number.isNaN(dt.getTime())) return ''
    return ` · ${dt.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' })}`
  } catch {
    return ''
  }
}

function formatAgentPromptHistory(messages: readonly ConversationAgentMessage[]): string {
  const ordered = [...messages].reverse()
  if (ordered.length === 0) return ''
  if (ordered.length === 1) {
    return (ordered[0].message || ordered[0].preview || '').trim()
  }
  return ordered
    .map((msg, idx) => {
      const who = msg.sender_kind === 'user' ? 'Você' : 'Orin'
      const clock = formatMessageClock(msg.delivered_at || msg.created_at)
      const body = (msg.message || msg.preview || '').trim()
      const ordinal = ordered.length - idx
      return `[${ordinal}/${ordered.length} · ${who}${clock}]\n${body}`
    })
    .join('\n\n---\n\n')
}

function extractLiveReplyForAgent(
  liveEvents: readonly ConversationActivityEvent[],
  agentId: string,
): string {
  for (let idx = liveEvents.length - 1; idx >= 0; idx -= 1) {
    const ev = liveEvents[idx]
    if (ev.agentId !== agentId) continue
    const isReplyCandidate =
      ev.type === 'agent.message_received' ||
      ev.type === 'subagent.completed' ||
      ev.kind === 'message'
    if (!isReplyCandidate) continue
    const payload = ev.payload ?? {}
    const candidates = [
      typeof payload.report === 'string' ? payload.report : '',
      typeof payload.response === 'string' ? payload.response : '',
      typeof payload.result === 'string' ? payload.result : '',
      typeof payload.message === 'string' ? payload.message : '',
      typeof payload.preview === 'string' ? payload.preview : '',
      typeof ev.content === 'string' ? ev.content : '',
      typeof ev.summary === 'string' && !GENERIC_REPLY_SUMMARY_RE.test(ev.summary.trim()) ? ev.summary : '',
    ]
    for (const candidate of candidates) {
      const clean = cleanReadableDescription(candidate)
      if (clean) return clean
    }
  }
  return ''
}

function isStateRunning(state: string | null | undefined): boolean {
  return isAgentStateRunning(state)
}

const TERMINAL_STATES = new Set([
  'completed',
  'completed_with_caveats',
  'succeeded',
  'success',
  'done',
  'finished',
  'failed',
  'error',
  'blocked',
  'cancelled',
  'canceled',
  'stopped',
])

function isTerminalState(state: string | null | undefined): boolean {
  return TERMINAL_STATES.has(String(state ?? '').trim().toLowerCase())
}

function deriveHealth(
  explicit: SubagentHealthStatus | undefined,
  state: string | null | undefined,
  stalledFlag: boolean | undefined,
): SubagentHealthStatus {
  const s = String(state ?? '').trim().toLowerCase()
  const terminal = isTerminalState(s)
  if (explicit) {
    if (terminal && (explicit === 'stalled' || explicit === 'healthy' || explicit === 'slow')) {
      if (s === 'failed' || s === 'error' || s === 'blocked') return 'failed'
      if (s === 'cancelled' || s === 'canceled' || s === 'stopped') return 'stopped'
      return 'completed'
    }
    return explicit
  }
  if (!terminal && (stalledFlag || s === 'stalled')) return 'stalled'
  if (RUNNING_AGENT_STATES.has(s)) return 'healthy'
  if (s === 'failed' || s === 'error' || s === 'blocked') return 'failed'
  if (s === 'completed' || s === 'completed_with_caveats' || s === 'succeeded' || s === 'done' || s === 'finished') {
    return 'completed'
  }
  if (s === 'cancelled' || s === 'canceled' || s === 'stopped') return 'stopped'
  return 'idle'
}

function nodeTone(
  state: string | null | undefined,
  health?: SubagentHealthStatus,
): 'running' | 'slow' | 'stalled' | 'failed' | 'completed' | 'stopped' | 'idle' {
  const s = String(state ?? '').trim().toLowerCase()
  if (health === 'stalled' || s === 'stalled') return 'stalled'
  if (health === 'failed' || s === 'failed' || s === 'error') return 'failed'
  if (health === 'slow') return 'slow'
  if (RUNNING_AGENT_STATES.has(s) || health === 'healthy') return 'running'
  if (
    health === 'completed' ||
    s === 'completed' ||
    s === 'completed_with_caveats' ||
    s === 'succeeded' ||
    s === 'done' ||
    s === 'finished'
  ) {
    return 'completed'
  }
  if (health === 'stopped' || s === 'cancelled' || s === 'canceled' || s === 'stopped') {
    return 'stopped'
  }
  return 'idle'
}

function stateLabel(state: string | null | undefined): string {
  const s = String(state ?? '').trim().toLowerCase()
  switch (s) {
    case 'running':
    case 'working':
    case 'streaming':
    case 'starting':
      return 'Em execução'
    case 'thinking':
      return 'Pensando'
    case 'queued':
      return 'Na fila'
    case 'waiting_tool':
      return 'Executando ferramenta'
    case 'waiting_user':
      return 'Aguardando resposta'
    case 'waiting_agent':
      return 'Aguardando subagente'
    case 'stalled':
      return 'Sem atividade'
    case 'completed':
    case 'completed_with_caveats':
    case 'succeeded':
    case 'finished':
      return 'Concluído'
    case 'failed':
    case 'error':
      return 'Falhou'
    case 'cancelled':
    case 'canceled':
    case 'stopped':
      return 'Parado'
    default:
      return s || 'Ocioso'
  }
}

function formatDuration(seconds: number | null | undefined): string {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0) return '—'
  if (seconds < 60) return `${Math.round(seconds)}s`
  const mins = Math.floor(seconds / 60)
  const secs = Math.round(seconds % 60)
  return `${mins}m ${secs}s`
}

function formatIdleShort(seconds: number | null | undefined): string {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds <= 0) return '0s'
  if (seconds < 60) return `${Math.round(seconds)}s`
  if (seconds < 3600) return `${Math.max(1, Math.round(seconds / 60))}m`
  const hours = Math.floor(seconds / 3600)
  const mins = Math.floor((seconds % 3600) / 60)
  return mins > 0 ? `${hours}h ${mins}m` : `${hours}h`
}

function formatCompactTokens(tokens: number | null | undefined): string {
  if (typeof tokens !== 'number' || !Number.isFinite(tokens) || tokens < 0) return '—'
  if (tokens >= 1_000_000) return `${(tokens / 1_000_000).toFixed(1)}M`
  if (tokens >= 1_000) return `${Math.round(tokens / 1_000)}k`
  return String(tokens)
}

function shortModelName(modelId: string | null | undefined): string {
  if (!modelId) return ''
  const parts = modelId.split('/')
  return parts[parts.length - 1] || modelId
}

function orderTreePreOrder(items: readonly UnifiedSubagentNode[]): UnifiedSubagentNode[] {
  if (items.length <= 1) return [...items]
  const byId = new Map<string, UnifiedSubagentNode>()
  for (const item of items) {
    byId.set(item.agentId, item)
  }

  const childrenMap = new Map<string | null, UnifiedSubagentNode[]>()
  for (const item of items) {
    const parentKey =
      item.parentAgentId && item.parentAgentId !== item.agentId && byId.has(item.parentAgentId)
        ? item.parentAgentId
        : null
    const list = childrenMap.get(parentKey)
    if (list) list.push(item)
    else childrenMap.set(parentKey, [item])
  }

  const sortSiblings = (a: UnifiedSubagentNode, b: UnifiedSubagentNode) => {
    const aActive = a.isRunning || a.health === 'stalled'
    const bActive = b.isRunning || b.health === 'stalled'
    if (aActive !== bActive) return aActive ? -1 : 1
    if (a.health === 'stalled' && b.health !== 'stalled') return -1
    if (b.health === 'stalled' && a.health !== 'stalled') return 1
    const ta = a.createdAt ? parseServerTime(a.createdAt) : 0
    const tb = b.createdAt ? parseServerTime(b.createdAt) : 0
    return tb - ta
  }

  for (const list of childrenMap.values()) {
    list.sort(sortSiblings)
  }

  const ordered: UnifiedSubagentNode[] = []
  const visited = new Set<string>()

  const visit = (node: UnifiedSubagentNode, depth: number) => {
    if (visited.has(node.agentId)) return
    visited.add(node.agentId)
    ordered.push({ ...node, depth: Math.min(depth, 3) })
    const kids = childrenMap.get(node.agentId) ?? []
    for (const child of kids) {
      visit(child, depth + 1)
    }
  }

  for (const root of childrenMap.get(null) ?? []) {
    visit(root, 0)
  }

  // Fallback for any disconnected cycle
  for (const item of items) {
    if (!visited.has(item.agentId)) {
      visit(item, 0)
    }
  }

  return ordered
}

function TreeIcon() {
  return (
    <svg
      width="13"
      height="13"
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.45"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <circle cx="3.5" cy="8" r="1.75" />
      <circle cx="12.5" cy="4" r="1.75" />
      <circle cx="12.5" cy="12" r="1.75" />
      <path d="M5.3 8H8.2V4h2.5" />
      <path d="M8.2 8v4h2.5" />
    </svg>
  )
}

/** Width of the panel while it inspects a subagent (`.agent-map-popover.is-inspecting`). */
const WIDEST_PANEL = 820
/** Gap between trigger top and popover bottom (`bottom: calc(100% + 10px)` in AgentMapPopover.css). */
const POPOVER_GAP_Y = 10
/** Breathing room below the top clip boundary of the conversation area. */
const POPOVER_TOP_CLEARANCE = 8
/** Usable minimum height and upper ceiling for the popover (and nested inspector). */
const MIN_PANEL_HEIGHT = 160
const MAX_PANEL_HEIGHT = 680

export function AgentMapPopover({
  client,
  conversationId,
  conversationTitle,
  mainModelId,
  mainProvider,
  contextUsage,
  running = false,
  todos = [],
  liveEvents = [],
  openSignal = 0,
  externalOpenAgentId = null,
  onExternalOpenHandled,
  subagentDisplayMode,
  onToggleSubagentDisplayMode,
}: AgentMapControlProps) {
  const [open, setOpen] = useState(false)
  const [activeTab, setActiveTab] = useState<AgentMapTab>('agents')
  const [agentFilter, setAgentFilter] = useState<AgentFilterMode>('recent')
  const [taskFilter, setTaskFilter] = useState<TaskFilterMode>('all')
  const [search, setSearch] = useState('')
  const [selectedAgentId, setSelectedAgentId] = useState<string | null>(null)
  const [overview, setOverview] = useState<ConversationOverview | null>(null)
  const [runs, setRuns] = useState<AgentRunItem[]>([])
  const [backgroundProcesses, setBackgroundProcesses] = useState<BackgroundProcessItem[]>([])
  const [expandedLogPids, setExpandedLogPids] = useState<ReadonlySet<number>>(() => new Set())
  const [stoppingPids, setStoppingPids] = useState<ReadonlySet<number>>(() => new Set())
  const [agentMessagesState, setAgentMessagesState] = useState<{ agentId: string | null; prompt: string }>({
    agentId: null,
    prompt: '',
  })
  const [messagesReloadTick, setMessagesReloadTick] = useState(0)
  const [loading, setLoading] = useState(false)
  const [checkingHealth, setCheckingHealth] = useState(false)
  const [healthFeedback, setHealthFeedback] = useState<{ text: string; tone: 'ok' | 'warn' | 'error' } | null>(null)
  const [bgFeedback, setBgFeedback] = useState<{ text: string; isError?: boolean } | null>(null)
  const [copiedNotice, setCopiedNotice] = useState<string | null>(null)

  const [prevConversationId, setPrevConversationId] = useState(conversationId)
  if (conversationId !== prevConversationId) {
    setPrevConversationId(conversationId)
    setSelectedAgentId(null)
    setHealthFeedback(null)
    setBgFeedback(null)
    setOverview(null)
    setRuns([])
    setBackgroundProcesses([])
    setExpandedLogPids(new Set())
    setAgentFilter('recent')
    setSearch('')
  }

  const [prevOpenSignal, setPrevOpenSignal] = useState(openSignal)
  if (openSignal !== prevOpenSignal) {
    setPrevOpenSignal(openSignal)
    if (openSignal > 0) {
      setOpen(true)
    }
  }

  const [prevExternalAgentId, setPrevExternalAgentId] = useState<string | null>(null)
  const normalizedExternalId = typeof externalOpenAgentId === 'string' && externalOpenAgentId.trim()
    ? externalOpenAgentId.trim()
    : null
  if (normalizedExternalId !== prevExternalAgentId) {
    setPrevExternalAgentId(normalizedExternalId)
    if (normalizedExternalId) {
      setOpen(true)
      setActiveTab('agents')
      setSelectedAgentId(normalizedExternalId)
    }
  }

  useEffect(() => {
    if (normalizedExternalId) {
      onExternalOpenHandled?.()
    }
  }, [normalizedExternalId, onExternalOpenHandled])

  const agentPromptText = agentMessagesState.agentId === selectedAgentId
    ? agentMessagesState.prompt
    : ''

  const anchorRef = useRef<HTMLDivElement>(null)
  const panelRef = useRef<HTMLDivElement>(null)
  const mountedRef = useRef(true)
  const activeConversationRef = useRef(conversationId)
  const runsInFlightRef = useRef(false)
  const overviewInFlightRef = useRef(false)
  const bgTasksInFlightRef = useRef(false)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  useEffect(() => {
    activeConversationRef.current = conversationId
    runsInFlightRef.current = false
    overviewInFlightRef.current = false
    bgTasksInFlightRef.current = false
  }, [conversationId])

  const hasRunningRuns = useMemo(
    () =>
      runs.some(
        (run) =>
          !isMainAgentId(run.agent_id) &&
          (isStateRunning(run.state) || run.stalled || run.health === 'stalled'),
      ),
    [runs],
  )

  const loadSnapshot = useCallback(
    (includeDetails: boolean) => {
      if (!conversationId) return
      const targetConversationId = conversationId
      const shouldFetchOverview = includeDetails && !overviewInFlightRef.current
      const shouldFetchRuns = !runsInFlightRef.current
      const shouldFetchBg = includeDetails && !bgTasksInFlightRef.current
      if (!shouldFetchOverview && !shouldFetchRuns && !shouldFetchBg) return

      if (shouldFetchOverview) {
        overviewInFlightRef.current = true
        getConversationOverview(client, targetConversationId)
          .then((ov) => {
            if (!mountedRef.current || activeConversationRef.current !== targetConversationId) return
            setOverview(ov)
          })
          .catch(() => {
            // Silent fallback when polling or loading overview.
          })
          .finally(() => {
            if (activeConversationRef.current === targetConversationId) {
              overviewInFlightRef.current = false
            }
          })
      }

      if (shouldFetchRuns) {
        runsInFlightRef.current = true
        listAgentRuns(client, targetConversationId)
          .then((runsRes) => {
            if (!mountedRef.current || activeConversationRef.current !== targetConversationId) return
            setRuns(runsRes.runs)
            publishRunningSubagents(targetConversationId, runsRes.runs)
          })
          .catch(() => {
            // Silent fallback when polling in the background.
          })
          .finally(() => {
            if (activeConversationRef.current === targetConversationId) {
              runsInFlightRef.current = false
            }
          })
      }

      if (shouldFetchBg) {
        bgTasksInFlightRef.current = true
        listConversationBackgroundTasks(client, targetConversationId)
          .then((bgRes) => {
            if (!mountedRef.current || activeConversationRef.current !== targetConversationId) return
            setBackgroundProcesses(bgRes.processes)
          })
          .catch(() => {
            // Graceful fallback if endpoint returns 404 or is unavailable.
          })
          .finally(() => {
            if (activeConversationRef.current === targetConversationId) {
              bgTasksInFlightRef.current = false
            }
          })
      }
    },
    [client, conversationId],
  )

  const refreshData = useCallback(async () => {
    if (!conversationId) return
    const targetConversationId = conversationId
    setLoading(true)
    runsInFlightRef.current = true
    overviewInFlightRef.current = true
    bgTasksInFlightRef.current = true
    try {
      const [ovRes, runsRes, bgRes] = await Promise.allSettled([
        getConversationOverview(client, targetConversationId),
        listAgentRuns(client, targetConversationId),
        listConversationBackgroundTasks(client, targetConversationId),
      ])
      if (!mountedRef.current || activeConversationRef.current !== targetConversationId) return
      if (ovRes.status === 'fulfilled') {
        setOverview(ovRes.value)
      }
      if (runsRes.status === 'fulfilled') {
        setRuns(runsRes.value.runs)
        publishRunningSubagents(targetConversationId, runsRes.value.runs)
      }
      if (bgRes.status === 'fulfilled') {
        setBackgroundProcesses(bgRes.value.processes)
      }
    } finally {
      if (activeConversationRef.current === targetConversationId) {
        runsInFlightRef.current = false
        overviewInFlightRef.current = false
        bgTasksInFlightRef.current = false
        if (mountedRef.current) setLoading(false)
      }
    }
  }, [client, conversationId])

  // Initial / transition load: closed popover fetches only lightweight /agent-runs (never /overview or /background-tasks);
  // does NOT re-trigger just because hasRunningRuns flipped after a fetch.
  useEffect(() => {
    if (!conversationId) return
    loadSnapshot(open)
  }, [conversationId, loadSnapshot, open, running])

  // Lightweight polling while open, turn running, or background subagents remain active.
  useEffect(() => {
    if (!conversationId) return
    const shouldPoll = open || running || hasRunningRuns
    if (!shouldPoll) return
    const timer = window.setInterval(() => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
      loadSnapshot(open)
    }, open ? 2500 : 3500)
    return () => {
      window.clearInterval(timer)
    }
  }, [conversationId, hasRunningRuns, loadSnapshot, open, running])

  // Load full inbound prompt history when inspecting a subagent (also powers safe fallback for older endpoints)
  useEffect(() => {
    if (!open || !selectedAgentId || selectedAgentId === '__main__') {
      return
    }
    let cancelled = false
    listConversationAgentMessages(client, conversationId, selectedAgentId)
      .then((res) => {
        if (cancelled) return
        const msgs = res.messages ?? []
        setAgentMessagesState({
          agentId: selectedAgentId,
          prompt: formatAgentPromptHistory(msgs),
        })
      })
      .catch(() => {
        if (!cancelled) setAgentMessagesState({ agentId: selectedAgentId, prompt: '' })
      })
    return () => {
      cancelled = true
    }
  }, [client, conversationId, messagesReloadTick, open, selectedAgentId])

  // Keyboard shortcuts: Alt+Shift+A toggles popover; Escape navigates back or closes (never leaks to chat)
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (isKeyboardCaptureEvent(event)) return
      if (event.altKey && event.shiftKey && !event.ctrlKey && !event.metaKey && event.key.toLowerCase() === 'a') {
        event.preventDefault()
        setOpen((prev) => !prev)
        return
      }
      if (event.key === 'Escape' && open) {
        event.preventDefault()
        event.stopPropagation()
        if (selectedAgentId) {
          setSelectedAgentId(null)
        } else {
          setOpen(false)
        }
      }
    }
    const onPointerDown = (event: PointerEvent) => {
      if (!open) return
      if (!anchorRef.current?.contains(event.target as Node)) {
        setOpen(false)
      }
    }
    document.addEventListener('keydown', onKeyDown, true)
    document.addEventListener('pointerdown', onPointerDown)
    return () => {
      document.removeEventListener('keydown', onKeyDown, true)
      document.removeEventListener('pointerdown', onPointerDown)
    }
  }, [open, selectedAgentId])

  // Merge overview agents + agent runs + live subagent events into a unified tree
  const subagents = useMemo<UnifiedSubagentNode[]>(() => {
    const byId = new Map<string, UnifiedSubagentNode>()
    const overviewAgents = overview?.agents ?? []

    const mainAgentIds = new Set<string>(
      overviewAgents
        .filter(
          (a) =>
            isMainAgentId(a.agent_id) ||
            (!a.parent_agent_id &&
              (a.role === 'main' ||
                a.role === 'primary' ||
                /agente principal|main agent/i.test(a.role || ''))),
        )
        .map((a) => a.agent_id),
    )

    // Track task text candidates separately so role copy from overview never overrides the actual task.
    // Precedence: run.description -> latest agent.message_sent label -> start of latest inbound message
    // (or non-hash run.task_digest / non-generic live summary) -> overview role only as last resort.
    const runDescriptionByAgent = new Map<string, string>()
    const runTaskDigestByAgent = new Map<string, string>()
    const latestSentLabelByAgent = new Map<string, string>()
    const latestSentMessageByAgent = new Map<string, { text: string; ts: number }>()
    const latestInboundPreviewByAgent = new Map<string, { text: string; ts: number }>()
    const latestLiveSummaryByAgent = new Map<string, string>()
    const roleDescByAgent = new Map<string, string>()

    for (const msg of overview?.messages ?? []) {
      if (!msg?.to_agent_id) continue
      const cleanPreview = extractFirstLineSnippet(msg.preview)
      if (!cleanPreview) continue
      const ts = msg.occurred_at ? parseServerTime(msg.occurred_at) : 0
      const prev = latestInboundPreviewByAgent.get(msg.to_agent_id)
      if (!prev || ts >= prev.ts) {
        latestInboundPreviewByAgent.set(msg.to_agent_id, { text: cleanPreview, ts })
      }
    }

    for (const ev of liveEvents) {
      const isMessageSent = ev.type === 'agent.message_sent' || ev.type === 'AGENT_MESSAGE_SENT'
      if (isMessageSent) {
        const targetId = extractMessageSentTargetId(ev, mainAgentIds)
        if (targetId && !mainAgentIds.has(targetId) && !isMainAgentId(targetId)) {
          const sentLabel =
            cleanReadableDescription(typeof ev.payload?.label === 'string' ? ev.payload.label : '') ||
            cleanReadableDescription(ev.label)
          if (sentLabel) {
            latestSentLabelByAgent.set(targetId, sentLabel)
          }
          const sentMessage =
            extractFirstLineSnippet(typeof ev.payload?.preview === 'string' ? ev.payload.preview : '') ||
            extractFirstLineSnippet(typeof ev.payload?.message === 'string' ? ev.payload.message : '') ||
            extractFirstLineSnippet(ev.content)
          if (sentMessage) {
            const ts = ev.occurredAt ? parseServerTime(ev.occurredAt) : 0
            const prev = latestSentMessageByAgent.get(targetId)
            if (!prev || ts >= prev.ts) {
              latestSentMessageByAgent.set(targetId, { text: sentMessage, ts })
            }
          }
        }
      }

      const aid = ev.agentId
      if (aid && !mainAgentIds.has(aid) && !isMainAgentId(aid)) {
        const summaryClean = cleanReadableDescription(ev.summary)
        if (
          summaryClean &&
          !GENERIC_SENT_SUMMARY_RE.test(summaryClean) &&
          !GENERIC_REPLY_SUMMARY_RE.test(summaryClean)
        ) {
          latestLiveSummaryByAgent.set(aid, summaryClean)
        }
      }
    }

    for (const agent of overviewAgents) {
      if (mainAgentIds.has(agent.agent_id) || isMainAgentId(agent.agent_id)) continue
      const toolCount = (overview?.tools ?? [])
        .filter((t) => t.agent_id === agent.agent_id)
        .reduce((sum, t) => sum + (t.count || 0), 0)
      const roleDesc =
        agent.role && agent.role !== 'general' && agent.role !== 'subagent'
          ? cleanReadableDescription(agent.role)
          : ''
      if (roleDesc) {
        roleDescByAgent.set(agent.agent_id, roleDesc)
      }
      const derivedHealth = deriveHealth(undefined, agent.state, false)
      byId.set(agent.agent_id, {
        agentId: agent.agent_id,
        name: cleanReadableDescription(agent.name) || agent.agent_id,
        subagentType: agent.role && agent.role.length <= 24 ? agent.role : 'subagent',
        parentAgentId:
          agent.parent_agent_id &&
          !mainAgentIds.has(agent.parent_agent_id) &&
          !isMainAgentId(agent.parent_agent_id)
            ? agent.parent_agent_id
            : null,
        turnId: null,
        provider: agent.provider || null,
        modelId: agent.model_id || null,
        state: agent.state || 'idle',
        health: derivedHealth,
        stalled: derivedHealth === 'stalled',
        idleSeconds: null,
        isRunning: isStateRunning(agent.state) || derivedHealth === 'stalled',
        taskDigest: '',
        currentTool: null,
        toolCalls: toolCount,
        elapsedSeconds: null,
        inputTokens: agent.token_usage?.input_tokens ?? null,
        outputTokens: agent.token_usage?.output_tokens ?? null,
        resultRef: null,
        createdAt: null,
        lastActivityAt: null,
        lastWatchdogAlertAt: null,
        depth: 0,
      })
    }

    for (const run of runs) {
      if (mainAgentIds.has(run.agent_id) || isMainAgentId(run.agent_id)) continue
      const existing = byId.get(run.agent_id)
      const normalizedParent =
        run.parent_agent_id &&
        !mainAgentIds.has(run.parent_agent_id) &&
        !isMainAgentId(run.parent_agent_id)
          ? run.parent_agent_id
          : null
      const runDescription = cleanReadableDescription(run.description)
      if (runDescription) {
        runDescriptionByAgent.set(run.agent_id, runDescription)
      }
      const runDigest = cleanReadableDescription(run.task_digest)
      if (runDigest) {
        runTaskDigestByAgent.set(run.agent_id, runDigest)
      }
      const resolvedState = run.state || existing?.state || 'idle'
      const resolvedHealth = deriveHealth(run.health, resolvedState, run.stalled)
      const resolvedStalled = !isTerminalState(resolvedState) && (resolvedHealth === 'stalled' || run.stalled === true)
      const resolvedName =
        cleanReadableDescription(run.name) ||
        cleanReadableDescription(existing?.name) ||
        cleanReadableDescription(run.subagent_type) ||
        run.agent_id
      byId.set(run.agent_id, {
        agentId: run.agent_id,
        name: resolvedName,
        subagentType: run.subagent_type || existing?.subagentType || 'subagent',
        parentAgentId: normalizedParent ?? existing?.parentAgentId ?? null,
        turnId: run.turn_id ?? existing?.turnId ?? null,
        provider: run.provider ?? existing?.provider ?? null,
        modelId: run.model_id ?? existing?.modelId ?? null,
        state: resolvedState,
        health: resolvedHealth,
        stalled: resolvedStalled,
        idleSeconds: run.idle_seconds ?? existing?.idleSeconds ?? null,
        isRunning: isStateRunning(resolvedState) || resolvedStalled,
        taskDigest: '',
        currentTool: run.current_tool ?? existing?.currentTool ?? null,
        toolCalls: Math.max(run.tool_calls || 0, existing?.toolCalls || 0),
        elapsedSeconds: run.elapsed_seconds ?? existing?.elapsedSeconds ?? null,
        inputTokens: run.input_tokens || existing?.inputTokens || null,
        outputTokens: run.output_tokens || existing?.outputTokens || null,
        resultRef: run.result_ref ?? existing?.resultRef ?? null,
        createdAt: run.created_at ?? existing?.createdAt ?? null,
        lastActivityAt: run.last_activity_at ?? existing?.lastActivityAt ?? null,
        lastWatchdogAlertAt: run.last_watchdog_alert_at ?? existing?.lastWatchdogAlertAt ?? null,
        depth: 0,
      })
    }

    // Supplement from liveEvents if subagents exist before overview/runs resolve
    for (const ev of liveEvents) {
      const aid = ev.agentId
      if (!aid || mainAgentIds.has(aid) || isMainAgentId(aid)) continue
      if (!ev.parentAgentId && !byId.has(aid)) continue
      const existing = byId.get(aid)
      const nextState = ev.state || existing?.state || 'idle'
      const nextHealth = existing ? existing.health : deriveHealth(undefined, nextState, false)
      byId.set(aid, {
        agentId: aid,
        name: existing?.name || cleanReadableDescription(ev.agentName) || aid,
        subagentType: existing?.subagentType || 'subagent',
        parentAgentId:
          ev.parentAgentId &&
          !mainAgentIds.has(ev.parentAgentId) &&
          !isMainAgentId(ev.parentAgentId)
            ? ev.parentAgentId
            : (existing?.parentAgentId ?? null),
        turnId: existing?.turnId ?? null,
        provider: existing?.provider ?? null,
        modelId: existing?.modelId ?? null,
        state: existing?.state || nextState,
        health: nextHealth,
        stalled: existing?.stalled ?? nextHealth === 'stalled',
        idleSeconds: existing?.idleSeconds ?? null,
        isRunning: existing ? existing.isRunning : isStateRunning(nextState),
        taskDigest: '',
        currentTool: existing?.currentTool ?? (isStateRunning(nextState) ? (ev.toolName ?? null) : null),
        toolCalls: existing?.toolCalls ?? 0,
        elapsedSeconds: existing?.elapsedSeconds ?? null,
        inputTokens: existing?.inputTokens ?? null,
        outputTokens: existing?.outputTokens ?? null,
        resultRef: existing?.resultRef ?? null,
        createdAt: existing?.createdAt ?? ev.occurredAt ?? null,
        lastActivityAt: existing?.lastActivityAt ?? ev.occurredAt ?? null,
        lastWatchdogAlertAt: existing?.lastWatchdogAlertAt ?? null,
        depth: 0,
      })
    }

    for (const [aid, node] of byId.entries()) {
      const sentMsg = latestSentMessageByAgent.get(aid)
      const ovMsg = latestInboundPreviewByAgent.get(aid)
      const latestMessageStart =
        sentMsg && ovMsg
          ? (sentMsg.ts >= ovMsg.ts ? sentMsg.text : ovMsg.text)
          : (sentMsg?.text || ovMsg?.text || '')
      node.taskDigest =
        runDescriptionByAgent.get(aid) ||
        latestSentLabelByAgent.get(aid) ||
        latestMessageStart ||
        runTaskDigestByAgent.get(aid) ||
        latestLiveSummaryByAgent.get(aid) ||
        roleDescByAgent.get(aid) ||
        ''
    }

    return orderTreePreOrder(Array.from(byId.values()))
  }, [liveEvents, overview, runs])

  // Determine the "current round + active" subset so long sessions stay clean by default.
  const recentRoundIds = useMemo<ReadonlySet<string>>(() => {
    const keep = new Set<string>()
    if (subagents.length === 0) return keep

    const byTimeDesc = [...subagents].sort((a, b) => {
      const ta = a.createdAt ? parseServerTime(a.createdAt) : 0
      const tb = b.createdAt ? parseServerTime(b.createdAt) : 0
      return tb - ta
    })

    // Always include active or stalled subagents
    for (const item of subagents) {
      if (item.isRunning || item.health === 'stalled') {
        keep.add(item.agentId)
      }
    }

    // Determine latest turn_id (from the most recent subagent run or overview turns)
    let latestTurnId: string | null = null
    for (const item of byTimeDesc) {
      if (item.turnId) {
        latestTurnId = item.turnId
        break
      }
    }
    const overviewTurns = overview?.turns
    if (!latestTurnId && overviewTurns && overviewTurns.length > 0) {
      latestTurnId = overviewTurns[overviewTurns.length - 1].turn_id || null
    }

    let inactiveAdded = 0
    if (latestTurnId) {
      for (const item of byTimeDesc) {
        if (keep.has(item.agentId)) continue
        if (item.turnId === latestTurnId) {
          keep.add(item.agentId)
          inactiveAdded += 1
          if (inactiveAdded >= RECENT_INACTIVE_CAP) break
        }
      }
    }

    // If no turn_id matched any inactive run (e.g. runs without turn_id), include up to 6 most recent
    if (inactiveAdded === 0 && keep.size < RECENT_INACTIVE_CAP) {
      for (const item of byTimeDesc) {
        if (keep.has(item.agentId)) continue
        keep.add(item.agentId)
        inactiveAdded += 1
        if (inactiveAdded >= RECENT_INACTIVE_CAP) break
      }
    }

    // Keep parent nodes of any included child so tree branches remain connected
    const byId = new Map(subagents.map((s) => [s.agentId, s]))
    for (const id of Array.from(keep)) {
      let cur = byId.get(id)?.parentAgentId ?? null
      let guard = 0
      while (cur && byId.has(cur) && guard < 4) {
        keep.add(cur)
        cur = byId.get(cur)?.parentAgentId ?? null
        guard += 1
      }
    }

    return keep
  }, [overview, subagents])

  const hiddenOldCount = useMemo(
    () => Math.max(0, subagents.length - recentRoundIds.size),
    [recentRoundIds.size, subagents.length],
  )

  const runningSubagentsCount = useMemo(
    () => subagents.filter((a) => a.isRunning).length,
    [subagents],
  )

  const stalledSubagentsCount = useMemo(
    () => subagents.filter((a) => a.health === 'stalled' || a.stalled).length,
    [subagents],
  )

  const recentFailedCount = useMemo(
    () =>
      subagents.filter(
        (a) =>
          (a.health === 'failed' || a.state === 'failed' || a.state === 'error') &&
          recentRoundIds.has(a.agentId),
      ).length,
    [recentRoundIds, subagents],
  )

  const alertSubagentsCount = stalledSubagentsCount + recentFailedCount

  const filteredSubagents = useMemo(() => {
    const q = search.trim().toLowerCase()
    const visible = subagents.filter((item) => {
      if (agentFilter === 'active' && !item.isRunning) return false
      if (agentFilter === 'recent' && !q && !recentRoundIds.has(item.agentId)) return false
      if (!q) return true
      return (
        item.name.toLowerCase().includes(q)
        || item.subagentType.toLowerCase().includes(q)
        || item.taskDigest.toLowerCase().includes(q)
        || (item.modelId ?? '').toLowerCase().includes(q)
        || item.agentId.toLowerCase().includes(q)
      )
    })
    return orderTreePreOrder(visible)
  }, [agentFilter, recentRoundIds, search, subagents])

  const sortedProcesses = useMemo(() => {
    return [...backgroundProcesses].sort((a, b) => {
      if (a.status === 'running' && b.status !== 'running') return -1
      if (b.status === 'running' && a.status !== 'running') return 1
      const ta = a.started_at ? parseServerTime(a.started_at) : 0
      const tb = b.started_at ? parseServerTime(b.started_at) : 0
      return tb - ta
    })
  }, [backgroundProcesses])

  const runningProcessesCount = useMemo(
    () => sortedProcesses.filter((p) => p.status === 'running').length,
    [sortedProcesses],
  )

  const taskStats = useMemo(() => {
    const total = todos.length
    const completed = todos.filter((item) => item.status === 'completed').length
    const inProgressItem = todos.find((item) => item.status === 'in_progress') ?? null
    const inProgress = todos.filter((item) => item.status === 'in_progress').length
    const pending = todos.filter((item) => item.status === 'pending').length
    const pct = total > 0 ? Math.round((completed / total) * 100) : 0
    return { total, completed, inProgress, pending, inProgressItem, pct }
  }, [todos])

  const distinctTaskStates =
    (taskStats.inProgress > 0 ? 1 : 0)
    + (taskStats.pending > 0 ? 1 : 0)
    + (taskStats.completed > 0 ? 1 : 0)

  const filteredTasks = useMemo(() => {
    if (taskFilter === 'all') return todos
    return todos.filter((item) => item.status === taskFilter)
  }, [taskFilter, todos])

  const selectedNode = useMemo(() => {
    if (!selectedAgentId || selectedAgentId === '__main__') return null
    return subagents.find((item) => item.agentId === selectedAgentId) ?? null
  }, [selectedAgentId, subagents])

  const selectedActivities = useMemo(() => {
    if (!selectedAgentId) return []
    if (selectedAgentId === '__main__') {
      return liveEvents.filter((ev) => !ev.parentAgentId).slice(-50).reverse()
    }
    return liveEvents.filter((ev) => ev.agentId === selectedAgentId).slice(-50).reverse()
  }, [liveEvents, selectedAgentId])

  const selectedPromptText = useMemo(() => {
    if (selectedAgentId === '__main__') {
      return conversationTitle || overview?.title || 'Sessão principal do Orin'
    }
    if (agentPromptText) return agentPromptText
    const inboundMessages = (overview?.messages ?? []).filter(
      (m) => m.to_agent_id === selectedAgentId && cleanReadableDescription(m.preview),
    )
    if (inboundMessages.length > 0) {
      return inboundMessages[inboundMessages.length - 1].preview
    }
    return cleanReadableDescription(selectedNode?.taskDigest) || ''
  }, [agentPromptText, conversationTitle, overview?.messages, overview?.title, selectedAgentId, selectedNode?.taskDigest])

  const selectedReplyText = useMemo(() => {
    if (selectedAgentId === '__main__') {
      return `Total de atividades: ${overview?.activity_count ?? liveEvents.length}`
    }
    const ovReplies = (overview?.messages ?? []).filter(
      (m) => m.from_agent_id === selectedAgentId && cleanReadableDescription(m.preview),
    )
    const latestOvReply = ovReplies.length > 0 ? cleanReadableDescription(ovReplies[ovReplies.length - 1].preview) : ''
    const liveReply = selectedAgentId ? extractLiveReplyForAgent(liveEvents, selectedAgentId) : ''
    if (liveReply && (!latestOvReply || liveReply.length > latestOvReply.length)) {
      return liveReply
    }
    return latestOvReply
  }, [liveEvents, overview?.activity_count, overview?.messages, selectedAgentId])

  const copyText = useCallback(async (text: string, tag: string) => {
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(text)
      }
      setCopiedNotice(tag)
      window.setTimeout(() => setCopiedNotice((cur) => (cur === tag ? null : cur)), 1800)
    } catch {
      // Ignore clipboard failures in restricted contexts.
    }
  }, [])

  const handleCheckHealth = useCallback(async () => {
    if (checkingHealth || !conversationId) return
    setCheckingHealth(true)
    setHealthFeedback(null)
    try {
      const res = await checkConversationSubagentHealth(client, conversationId)
      if (!mountedRef.current) return
      const stalledCount = res.stalled.length
      const deadCount = res.dead.length
      if (stalledCount > 0 || deadCount > 0) {
        const parts: string[] = []
        if (stalledCount > 0) {
          parts.push(`${stalledCount} sem atividade`)
        }
        if (deadCount > 0) {
          parts.push(`${deadCount} encerrado(s) inesperadamente`)
        }
        setHealthFeedback({
          text: `Alerta de saúde: ${parts.join(' e ')}.`,
          tone: 'warn',
        })
      } else if (res.checked === 0) {
        setHealthFeedback({
          text: 'Nenhum subagente ativo para verificar no momento.',
          tone: 'ok',
        })
      } else {
        setHealthFeedback({
          text: `Tudo saudável (${res.checked} ${res.checked === 1 ? 'subagente verificado' : 'subagentes verificados'}).`,
          tone: 'ok',
        })
      }
      void refreshData()
    } catch {
      if (mountedRef.current) {
        setHealthFeedback({
          text: 'Não foi possível verificar a saúde dos subagentes agora.',
          tone: 'error',
        })
      }
    } finally {
      if (mountedRef.current) setCheckingHealth(false)
    }
  }, [checkingHealth, client, conversationId, refreshData])

  const handleStopBackgroundProcess = useCallback(
    async (pid: number) => {
      setBgFeedback(null)
      setStoppingPids((prev) => {
        const next = new Set(prev)
        next.add(pid)
        return next
      })
      try {
        await stopConversationBackgroundTask(client, conversationId, pid)
        if (!mountedRef.current) return
        setBgFeedback({ text: `Sinal de parada enviado ao processo PID ${pid}.` })
        void refreshData()
      } catch {
        if (mountedRef.current) {
          setBgFeedback({ text: `Não foi possível parar o processo PID ${pid}.`, isError: true })
        }
      } finally {
        if (mountedRef.current) {
          setStoppingPids((prev) => {
            const next = new Set(prev)
            next.delete(pid)
            return next
          })
        }
      }
    },
    [client, conversationId, refreshData],
  )

  const toggleProcessLog = useCallback((pid: number) => {
    setExpandedLogPids((prev) => {
      const next = new Set(prev)
      if (next.has(pid)) next.delete(pid)
      else next.add(pid)
      return next
    })
  }, [])

  const activeTaskSummary = taskStats.inProgressItem
    ? (taskStats.inProgressItem.activeForm || taskStats.inProgressItem.active_form || taskStats.inProgressItem.content)
    : null

  const triggerTooltip = useMemo(() => {
    const parts = ['Mapa de agentes e tarefas (Alt+Shift+A)']
    if (runningSubagentsCount > 0) {
      parts.push(`${runningSubagentsCount} ativo(s)`)
    } else if (subagents.length > 0) {
      parts.push(`${subagents.length} subagente(s)`)
    }
    if (stalledSubagentsCount > 0) {
      parts.push(`${stalledSubagentsCount} sem atividade`)
    }
    if (recentFailedCount > 0) {
      parts.push(`${recentFailedCount} com falha`)
    }
    if (taskStats.total > 0) {
      const suffix = activeTaskSummary ? ` (${activeTaskSummary.slice(0, 60)})` : ''
      parts.push(`Tarefas: ${taskStats.completed}/${taskStats.total}${suffix}`)
    }
    return parts.join(' · ')
  }, [
    activeTaskSummary,
    recentFailedCount,
    runningSubagentsCount,
    stalledSubagentsCount,
    subagents.length,
    taskStats.completed,
    taskStats.total,
  ])

  const triggerBadge = useMemo(() => {
    if (runningSubagentsCount > 0) return { label: String(runningSubagentsCount), cls: '' }
    if (subagents.length > 0) return { label: String(subagents.length), cls: '' }
    if (taskStats.total > 0) {
      const cls = taskStats.inProgress > 0
        ? ' is-task-running'
        : taskStats.completed === taskStats.total
          ? ' is-task-done'
          : ''
      return { label: `${taskStats.completed}/${taskStats.total}`, cls }
    }
    return null
  }, [runningSubagentsCount, subagents.length, taskStats.completed, taskStats.inProgress, taskStats.total])

  const mainModelDisplay = mainModelId || overview?.model_id || mainProvider || overview?.provider || 'modelo padrão'
  const contextText = contextUsage && contextUsage.limit_tokens > 0
    ? `${formatCompactTokens(contextUsage.used_tokens)} / ${formatCompactTokens(contextUsage.limit_tokens)} (${Math.round(contextUsage.percentage)}%)`
    : null

  const tasksMarkdown = useMemo(
    () => todos.map((item) => `- [${item.status === 'completed' ? 'x' : ' '}] ${item.content}`).join('\n'),
    [todos],
  )

  const triggerAlertClass = recentFailedCount > 0
    ? ' has-failed'
    : stalledSubagentsCount > 0
      ? ' has-stalled'
      : ''

  const isInspectingSubagent = Boolean(selectedAgentId && selectedAgentId !== '__main__')

  // The panel opens from a button in the middle of the composer: keep it inside the composer's width (or its right
  // side is cut and the chat scrolls sideways) and cap its height to the real free space below the conversation's
  // top clip boundary (`.canvas-stage` / `.chat` / `.chat > .chat__body`) so it never goes under the pinned tabs bar.
  useLayoutEffect(() => {
    if (!open) return
    const place = () => {
      const panel = panelRef.current
      const anchor = anchorRef.current
      if (!panel || !anchor) return
      const composerEl = anchor.closest('.composer')
      const room = (composerEl ?? document.documentElement).getBoundingClientRect()
      const button = anchor.getBoundingClientRect()
      // Decided by the widest state, never by the current width: it may still be growing into the inspector.
      const opensToTheRight = room.width === 0 || room.right - button.left >= WIDEST_PANEL
      panel.style.maxWidth = room.width > 0 ? `${room.width}px` : ''
      panel.style.left = opensToTheRight ? '0px' : 'auto'
      panel.style.right = opensToTheRight ? 'auto' : `${button.right - room.right}px`

      if (hasMeasuredRect(button)) {
        const clipHost = anchor.closest('.canvas-stage, .home__stage, .chat')
        const chatRoot = anchor.closest('.chat')
        let chatBody: Element | null = null
        if (chatRoot) {
          for (const child of Array.from(chatRoot.children)) {
            if (child.classList.contains('chat__body')) {
              chatBody = child
              break
            }
          }
        }

        let topBoundary = 0
        const clipRect = clipHost?.getBoundingClientRect()
        if (hasMeasuredRect(clipRect)) {
          topBoundary = Math.max(topBoundary, clipRect.top)
        }
        const bodyRect = chatBody?.getBoundingClientRect()
        if (hasMeasuredRect(bodyRect)) {
          topBoundary = Math.max(topBoundary, bodyRect.top)
        }

        const availableHeight = Math.floor(
          button.top - POPOVER_GAP_Y - topBoundary - POPOVER_TOP_CLEARANCE,
        )
        const clampedHeight = Math.min(
          MAX_PANEL_HEIGHT,
          Math.max(MIN_PANEL_HEIGHT, availableHeight),
        )
        panel.style.maxHeight = `${clampedHeight}px`
      } else {
        panel.style.maxHeight = ''
      }
    }
    place()
    window.addEventListener('resize', place)
    let observer: ResizeObserver | null = null
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(place)
      const anchor = anchorRef.current
      const composerEl = anchor?.closest('.composer')
      const chatFootEl = anchor?.closest('.chat__foot')
      const clipHost = anchor?.closest('.canvas-stage, .home__stage, .chat')
      const targets = new Set<Element>()
      if (composerEl) targets.add(composerEl)
      if (chatFootEl) targets.add(chatFootEl)
      if (clipHost) targets.add(clipHost)
      for (const target of targets) {
        observer.observe(target)
      }
    }
    return () => {
      window.removeEventListener('resize', place)
      observer?.disconnect()
    }
  }, [open])

  return (
    <div className="agent-map-anchor" ref={anchorRef}>
      <button
        type="button"
        className={`agent-map-trigger${open ? ' is-open' : ''}${runningSubagentsCount > 0 ? ' has-running' : ''}${triggerAlertClass}`}
        data-testid="agent-map-trigger"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={triggerTooltip}
        title={triggerTooltip}
        onClick={() => setOpen((prev) => !prev)}
      >
        {alertSubagentsCount > 0 ? (
          <span
            className={`agent-map-trigger__dot${recentFailedCount > 0 ? ' is-failed' : ' is-stalled'}`}
            data-testid="agent-map-alert-dot"
            aria-hidden="true"
          />
        ) : runningSubagentsCount > 0 ? (
          <span className="agent-map-trigger__dot" aria-hidden="true" />
        ) : null}
        <TreeIcon />
        <span>Agentes</span>
        {triggerBadge && (
          <span className={`agent-map-trigger__badge${triggerBadge.cls}`} data-testid="agent-map-badge">
            {triggerBadge.label}
          </span>
        )}
        {alertSubagentsCount > 0 && (
          <span
            className={`agent-map-trigger__alert-pill${recentFailedCount > 0 ? ' is-failed' : ' is-stalled'}`}
            data-testid="agent-map-alert-badge"
            title={
              recentFailedCount > 0
                ? `${recentFailedCount} subagente(s) com falha`
                : `${stalledSubagentsCount} subagente(s) sem atividade`
            }
          >
            !
          </span>
        )}
      </button>

      {open && (
        <div
          ref={panelRef}
          className={`agent-map-popover${isInspectingSubagent ? ' is-inspecting' : ''}`}
          role="dialog"
          aria-label="Mapa de agentes e tarefas da sessão"
          data-testid="agent-map-popover"
        >
          {isInspectingSubagent && selectedAgentId ? (
            <SubagentInspectorModal
              key={`${conversationId}:${selectedAgentId}`}
              client={client}
              conversationId={conversationId}
              agentId={selectedAgentId}
              node={selectedNode}
              fallbackPrompt={selectedPromptText}
              fallbackResult={selectedReplyText}
              fallbackActivities={selectedActivities}
              onBack={() => setSelectedAgentId(null)}
              onClose={() => {
                setSelectedAgentId(null)
                setOpen(false)
              }}
              onDataChanged={() => void refreshData()}
              onMessagesChanged={() => setMessagesReloadTick((tick) => tick + 1)}
            />
          ) : selectedAgentId === '__main__' ? (
            <>
              <div className="agent-map-popover__head">
                <div className="agent-map-popover__head-left">
                  <button
                    type="button"
                    className="agent-map-icon-btn"
                    data-testid="agent-map-back"
                    onClick={() => setSelectedAgentId(null)}
                  >
                    ← Voltar para a árvore
                  </button>
                  <span className="agent-map-detail-title">
                    <span
                      className={`agent-map-dot agent-map-dot--${running ? 'running' : 'completed'}`}
                      aria-hidden="true"
                    />
                    <span>{conversationTitle || overview?.title || 'Main'}</span>
                  </span>
                </div>
                <div className="agent-map-popover__head-actions">
                  <button
                    type="button"
                    className="agent-map-icon-btn"
                    aria-label="Atualizar mapa de agentes"
                    title="Atualizar"
                    onClick={() => void refreshData()}
                  >
                    {loading ? '…' : '↻'}
                  </button>
                  <button
                    type="button"
                    className="agent-map-icon-btn"
                    aria-label="Fechar mapa de agentes"
                    title="Fechar (Esc)"
                    onClick={() => {
                      setSelectedAgentId(null)
                      setOpen(false)
                    }}
                  >
                    ×
                  </button>
                </div>
              </div>

              <div className="agent-map-popover__body">
                <div className="agent-map-facts">
                  <div className="agent-map-fact">
                    <span className="agent-map-fact__label">Status</span>
                    <span className="agent-map-fact__value">
                      {running ? 'Em execução' : 'Aguardando você'}
                    </span>
                  </div>
                  <div className="agent-map-fact">
                    <span className="agent-map-fact__label">Modelo</span>
                    <span className="agent-map-fact__value">{shortModelName(mainModelDisplay)}</span>
                  </div>
                  <div className="agent-map-fact">
                    <span className="agent-map-fact__label">Ações</span>
                    <span className="agent-map-fact__value">
                      {String(overview?.activity_count ?? liveEvents.length)}
                    </span>
                  </div>
                  <div className="agent-map-fact">
                    <span className="agent-map-fact__label">Duração</span>
                    <span className="agent-map-fact__value">
                      {formatDuration(overview?.duration_seconds)}
                    </span>
                  </div>
                </div>

                <div className="agent-map-box">
                  <div className="agent-map-box__head">
                    <span>Atividades recentes do Main</span>
                  </div>
                  {selectedActivities.length === 0 ? (
                    <p className="agent-map-empty">Nenhuma atividade detalhada registrada para o Main.</p>
                  ) : (
                    <ul className="agent-map-activity-list">
                      {selectedActivities.map((act, idx) => (
                        <li key={act.eventId || `${act.cursor}-${idx}`} className="agent-map-activity-item">
                          <span className="agent-map-activity-item__summary">
                            {act.toolName ? `${act.toolName}: ` : ''}{act.summary}
                          </span>
                          <span className="agent-map-activity-item__state">{stateLabel(act.state)}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </div>
            </>
          ) : (
            <>
              <div className="agent-map-popover__head">
                <div className="agent-map-popover__head-left">
                  <span className="agent-map-popover__title">
                    <TreeIcon />
                    <span>Mapa de agentes</span>
                  </span>

                  {subagentDisplayMode && (
                    onToggleSubagentDisplayMode ? (
                      <button
                        type="button"
                        className="agent-map-mode-pill is-interactive"
                        data-testid="agent-map-mode-toggle"
                        title="Alternar modo de execução dos subagentes (2º plano / No chat)"
                        onClick={onToggleSubagentDisplayMode}
                      >
                        {subagentDisplayMode === 'inline' ? 'No chat' : '2º plano'}
                      </button>
                    ) : (
                      <span className="agent-map-mode-pill" data-testid="agent-map-mode-pill">
                        {subagentDisplayMode === 'inline' ? 'No chat' : '2º plano'}
                      </span>
                    )
                  )}

                  <div className="agent-map-popover__tabs" role="tablist" aria-label="Visão do mapa de agentes">
                    <button
                      type="button"
                      role="tab"
                      aria-selected={activeTab === 'agents'}
                      data-testid="agent-map-tab-agents"
                      className={`agent-map-popover__tab${activeTab === 'agents' ? ' is-active' : ''}`}
                      onClick={() => setActiveTab('agents')}
                    >
                      <span>Agentes</span>
                      <span className={`agent-map-popover__tab-pill${runningSubagentsCount > 0 ? ' is-running' : ''}`}>
                        {subagents.length}
                      </span>
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={activeTab === 'tasks'}
                      data-testid="agent-map-tab-tasks"
                      className={`agent-map-popover__tab${activeTab === 'tasks' ? ' is-active' : ''}`}
                      onClick={() => setActiveTab('tasks')}
                    >
                      <span>Tarefas</span>
                      <span
                        className={`agent-map-popover__tab-pill${
                          taskStats.inProgress > 0
                            ? ' is-running'
                            : taskStats.total > 0 && taskStats.completed === taskStats.total
                              ? ' is-done'
                              : ''
                        }`}
                        data-testid="agent-map-tasks-pill"
                      >
                        {taskStats.completed}/{taskStats.total}
                      </span>
                    </button>
                  </div>
                </div>

                <div className="agent-map-popover__head-actions">
                  <button
                    type="button"
                    className="agent-map-health-btn"
                    data-testid="agent-map-check-health"
                    disabled={checkingHealth}
                    onClick={() => void handleCheckHealth()}
                  >
                    {checkingHealth ? 'Verificando…' : 'Verificar saúde'}
                  </button>
                  <button
                    type="button"
                    className="agent-map-icon-btn"
                    aria-label="Atualizar mapa de agentes"
                    title="Atualizar"
                    onClick={() => void refreshData()}
                  >
                    {loading ? '…' : '↻'}
                  </button>
                  <button
                    type="button"
                    className="agent-map-icon-btn"
                    aria-label="Fechar mapa de agentes"
                    title="Fechar (Esc)"
                    onClick={() => setOpen(false)}
                  >
                    ×
                  </button>
                </div>
              </div>

              {healthFeedback && (
                <div
                  className={`agent-map-health-banner is-${healthFeedback.tone}`}
                  role="status"
                  data-testid="agent-map-health-feedback"
                >
                  <span>{healthFeedback.text}</span>
                  <button
                    type="button"
                    className="agent-map-banner-close"
                    aria-label="Dispensar aviso"
                    onClick={() => setHealthFeedback(null)}
                  >
                    ×
                  </button>
                </div>
              )}

              <div className="agent-map-popover__body">
                {activeTab === 'agents' ? (
                  <>
                    {/* Horizontal Tree: Main (left) -> connectors -> Subagents (right) */}
                    <div className="agent-map-htree" data-testid="agent-map-horizontal-tree">
                      <div className="agent-map-htree__root">
                        <button
                          type="button"
                          className={`agent-map-main-card${running ? ' is-running' : ''}`}
                          data-testid="agent-map-main-row"
                          onClick={() => setSelectedAgentId('__main__')}
                        >
                          <div className="agent-map-main-card__head">
                            <span
                              className={`agent-map-dot agent-map-dot--${running ? 'running' : 'completed'}`}
                              aria-hidden="true"
                            />
                            <span className="agent-map-badge agent-map-badge--main">Main</span>
                            <span className="agent-map-main-card__state">
                              {running ? 'Rodando' : 'Livre'}
                            </span>
                          </div>
                          <div className="agent-map-main-card__title">
                            {conversationTitle || overview?.title || 'Sessão atual'}
                          </div>
                          <div className="agent-map-main-card__meta">
                            <span className="agent-map-main-card__model" title={mainModelDisplay}>
                              {shortModelName(mainModelDisplay)}
                            </span>
                            {contextText && (
                              <span className="agent-map-main-card__context">{contextText}</span>
                            )}
                          </div>
                          {contextUsage && contextUsage.limit_tokens > 0 && (
                            <div className="agent-map-mini-bar" aria-hidden="true">
                              <div
                                className="agent-map-mini-bar__fill"
                                style={{ width: `${Math.min(100, Math.max(0, Math.round(contextUsage.percentage)))}%` }}
                              />
                            </div>
                          )}
                          <div className="agent-map-main-card__counts">
                            {subagents.length === 0
                              ? 'Sem subagentes'
                              : `${runningSubagentsCount} ativo${runningSubagentsCount === 1 ? '' : 's'} · ${subagents.length} total`}
                          </div>
                        </button>
                      </div>

                      {filteredSubagents.length > 0 && (
                        <div className="agent-map-htree__stem" aria-hidden="true" />
                      )}

                      <div className="agent-map-htree__branches">
                        <div className="agent-map-controls">
                          <div className="agent-map-filter-group" role="group" aria-label="Filtrar subagentes">
                            <button
                              type="button"
                              className={`agent-map-filter-btn${agentFilter === 'active' ? ' is-active' : ''}`}
                              onClick={() => setAgentFilter('active')}
                            >
                              Ativos ({runningSubagentsCount})
                            </button>
                            <button
                              type="button"
                              className={`agent-map-filter-btn${agentFilter === 'all' ? ' is-active' : ''}`}
                              onClick={() => setAgentFilter('all')}
                            >
                              Todos ({subagents.length})
                            </button>
                            {hiddenOldCount > 0 && agentFilter === 'recent' && (
                              <button
                                type="button"
                                className="agent-map-filter-btn is-highlight"
                                data-testid="agent-map-show-all-btn"
                                onClick={() => setAgentFilter('all')}
                              >
                                Mostrar todos ({subagents.length})
                              </button>
                            )}
                            {hiddenOldCount > 0 && agentFilter === 'all' && (
                              <button
                                type="button"
                                className="agent-map-filter-btn"
                                data-testid="agent-map-show-recent-btn"
                                onClick={() => setAgentFilter('recent')}
                              >
                                Só rodada atual
                              </button>
                            )}
                          </div>
                          {(subagents.length > 4 || search.length > 0) && (
                            <input
                              type="search"
                              className="agent-map-search"
                              placeholder="Filtrar subagentes…"
                              aria-label="Filtrar subagentes"
                              value={search}
                              onChange={(e) => setSearch(e.target.value)}
                            />
                          )}
                        </div>

                        {filteredSubagents.length === 0 ? (
                          <div className="agent-map-branches-empty">
                            <p className="agent-map-empty">
                              {subagents.length === 0
                                ? 'Nenhum subagente criado nesta conversa ainda.'
                                : 'Nenhum subagente corresponde ao filtro atual.'}
                            </p>
                          </div>
                        ) : (
                          <ul
                            className={`agent-map-tree-list${filteredSubagents.length === 1 ? ' is-single' : ''}`}
                            data-testid="agent-map-tree-list"
                          >
                            {filteredSubagents.map((node) => {
                              const tone = nodeTone(node.state, node.health)
                              const statusBadgeLabel =
                                tone === 'stalled'
                                  ? `Sem atividade${node.idleSeconds && node.idleSeconds > 0 ? ` há ${formatIdleShort(node.idleSeconds)}` : ''}`
                                  : tone === 'failed'
                                    ? 'Falhou'
                                    : tone === 'slow'
                                      ? `Lento${node.idleSeconds && node.idleSeconds > 0 ? ` (${formatIdleShort(node.idleSeconds)})` : ''}`
                                      : tone === 'completed'
                                        ? 'Concluído'
                                        : tone === 'stopped'
                                          ? 'Parado'
                                          : null
                              return (
                                <li
                                  key={node.agentId}
                                  className={`agent-map-tree-item${node.depth > 0 ? ' is-nested' : ''}`}
                                  data-depth={node.depth}
                                  style={
                                    node.depth > 0
                                      ? ({ '--node-depth': node.depth } as CSSProperties)
                                      : undefined
                                  }
                                >
                                  <button
                                    type="button"
                                    className={`agent-map-node-btn is-tone-${tone}${node.isRunning ? ' is-running' : ''}`}
                                    data-testid={`agent-map-node-${node.agentId}`}
                                    data-health={node.health}
                                    onClick={() => setSelectedAgentId(node.agentId)}
                                  >
                                    <div className="agent-map-node-btn__body">
                                      <div className="agent-map-node-btn__head">
                                        <span className={`agent-map-dot agent-map-dot--${tone}`} aria-hidden="true" />
                                        <span className="agent-map-node-btn__name">{node.name}</span>
                                        {!isRedundantTypeBadge(node.name, node.subagentType) && (
                                          <span className="agent-map-badge">{node.subagentType}</span>
                                        )}
                                        {statusBadgeLabel && (
                                          <span className={`agent-map-status-pill is-${tone}`}>
                                            {statusBadgeLabel}
                                          </span>
                                        )}
                                      </div>

                                      {node.taskDigest && (
                                        <span className="agent-map-node-btn__task">{node.taskDigest}</span>
                                      )}

                                      <div className="agent-map-node-btn__foot">
                                        <span className="agent-map-meta">
                                          {node.toolCalls > 0 ? `${node.toolCalls} ${node.toolCalls === 1 ? 'ação' : 'ações'}` : stateLabel(node.state)}
                                          {node.elapsedSeconds !== null ? ` · ${formatDuration(node.elapsedSeconds)}` : ''}
                                          {node.modelId ? ` · ${shortModelName(node.modelId)}` : ''}
                                          {(tone === 'stalled' || tone === 'slow') && node.idleSeconds && node.idleSeconds > 0
                                            ? ` · ocioso ${formatIdleShort(node.idleSeconds)}`
                                            : ''}
                                        </span>
                                        <span className="agent-map-node-btn__hint" aria-hidden="true">
                                          Clique para acompanhar →
                                        </span>
                                      </div>

                                      {node.isRunning && node.currentTool && (
                                        <span className="agent-map-node-btn__tool">
                                          Rodando: {node.currentTool}
                                        </span>
                                      )}
                                    </div>
                                  </button>
                                </li>
                              )
                            })}
                          </ul>
                        )}
                      </div>
                    </div>

                    {/* SEPARATE section below Main (NO connector line to the agent tree!) */}
                    <section
                      className="agent-map-bg-section"
                      data-testid="agent-map-background-section"
                      aria-label="Tarefas e processos em segundo plano"
                    >
                      <div className="agent-map-bg-section__head">
                        <span className="agent-map-bg-section__title">
                          Tarefas e processos em segundo plano
                        </span>
                        <span className="agent-map-bg-section__summary">
                          {runningProcessesCount > 0
                            ? `${runningProcessesCount} processo${runningProcessesCount === 1 ? '' : 's'} rodando`
                            : `${sortedProcesses.length} processo${sortedProcesses.length === 1 ? '' : 's'}`}
                          {' · '}
                          {taskStats.completed}/{taskStats.total} tarefas
                        </span>
                      </div>

                      {bgFeedback && (
                        <p
                          className={`agent-map-feedback${bgFeedback.isError ? ' is-error' : ''}`}
                          role="status"
                        >
                          {bgFeedback.text}
                        </p>
                      )}

                      <div className="agent-map-bg-grid">
                        {/* Background processes */}
                        <div className="agent-map-bg-block" data-testid="agent-map-bg-processes">
                          <div className="agent-map-bg-block__label">Processos em segundo plano</div>
                          {sortedProcesses.length === 0 ? (
                            <p className="agent-map-bg-empty">Nenhum processo em segundo plano ativo.</p>
                          ) : (
                            <ul className="agent-map-proc-list">
                              {sortedProcesses.map((proc) => {
                                const procTone =
                                  proc.status === 'running'
                                    ? 'running'
                                    : proc.status === 'stopped'
                                      ? 'stopped'
                                      : proc.exit_code === 0
                                        ? 'completed'
                                        : 'failed'
                                const logOpen = expandedLogPids.has(proc.pid)
                                const isStopping = stoppingPids.has(proc.pid)
                                return (
                                  <li
                                    key={proc.pid}
                                    className="agent-map-proc-item"
                                    data-testid={`agent-map-bg-process-${proc.pid}`}
                                  >
                                    <div className="agent-map-proc-item__row">
                                      <span className={`agent-map-dot agent-map-dot--${procTone}`} aria-hidden="true" />
                                      <div className="agent-map-proc-item__info">
                                        <span className="agent-map-proc-item__label">
                                          {proc.label || proc.command || `Processo ${proc.pid}`}
                                        </span>
                                        <span className="agent-map-proc-item__meta">
                                          PID {proc.pid}
                                          {proc.status === 'running'
                                            ? ' · Rodando'
                                            : proc.status === 'stopped'
                                              ? ' · Parado'
                                              : ` · Saiu (${proc.exit_code ?? '?'})`}
                                          {proc.label && proc.command && proc.command !== proc.label
                                            ? ` · ${proc.command}`
                                            : ''}
                                        </span>
                                      </div>
                                      <div className="agent-map-proc-item__actions">
                                        {proc.tail && (
                                          <button
                                            type="button"
                                            className="agent-map-mini-btn"
                                            data-testid={`agent-map-bg-log-toggle-${proc.pid}`}
                                            onClick={() => toggleProcessLog(proc.pid)}
                                          >
                                            {logOpen ? 'Ocultar log' : 'Ver log'}
                                          </button>
                                        )}
                                        {proc.status === 'running' && (
                                          <button
                                            type="button"
                                            className="agent-map-mini-btn is-danger"
                                            data-testid={`agent-map-bg-stop-${proc.pid}`}
                                            disabled={isStopping}
                                            onClick={() => void handleStopBackgroundProcess(proc.pid)}
                                          >
                                            {isStopping ? 'Parando…' : 'Parar'}
                                          </button>
                                        )}
                                      </div>
                                    </div>
                                    {logOpen && proc.tail && (
                                      <pre
                                        className="agent-map-proc-log"
                                        data-testid={`agent-map-bg-log-${proc.pid}`}
                                      >
                                        {proc.tail}
                                      </pre>
                                    )}
                                  </li>
                                )
                              })}
                            </ul>
                          )}
                        </div>

                        {/* Session todos checklist */}
                        <div className="agent-map-bg-block" data-testid="agent-map-bg-todos">
                          <div className="agent-map-bg-block__head">
                            <span className="agent-map-bg-block__label">Tarefas da sessão</span>
                            {taskStats.total > 0 && (
                              <span className="agent-map-bg-block__pct">
                                {taskStats.completed}/{taskStats.total} ({taskStats.pct}%)
                              </span>
                            )}
                          </div>
                          {todos.length === 0 ? (
                            <p className="agent-map-bg-empty">Nenhuma tarefa registrada nesta conversa.</p>
                          ) : (
                            <>
                              <div
                                className="agent-map-progress"
                                role="progressbar"
                                aria-valuenow={taskStats.pct}
                                aria-valuemin={0}
                                aria-valuemax={100}
                              >
                                <div
                                  className={`agent-map-progress__fill${taskStats.completed === taskStats.total ? ' is-done' : ''}`}
                                  style={{ width: `${taskStats.pct}%` }}
                                />
                              </div>
                              <ul className="agent-map-bg-todo-list">
                                {todos.slice(0, 6).map((todo, idx) => {
                                  const key = todo.id || `${idx}-${todo.content}`
                                  const mark = todo.status === 'completed' ? '[✓]' : todo.status === 'in_progress' ? '[•]' : '[ ]'
                                  return (
                                    <li
                                      key={key}
                                      className="agent-map-bg-todo-item"
                                      data-todo-status={todo.status}
                                    >
                                      <span className="agent-map-task-item__mark" aria-hidden="true">{mark}</span>
                                      <span className="agent-map-bg-todo-item__text">{todo.content}</span>
                                    </li>
                                  )
                                })}
                              </ul>
                              {todos.length > 6 && (
                                <button
                                  type="button"
                                  className="agent-map-mini-btn"
                                  onClick={() => setActiveTab('tasks')}
                                >
                                  Ver todas ({todos.length})
                                </button>
                              )}
                            </>
                          )}
                        </div>
                      </div>
                    </section>
                  </>
                ) : (
                  <>
                    {todos.length === 0 ? (
                      <p className="agent-map-empty" data-testid="agent-map-tasks-empty">
                        Nenhuma tarefa registrada nesta conversa.
                      </p>
                    ) : (
                      <>
                        <div className="agent-map-tasks-summary">
                          <div className="agent-map-tasks-summary__head">
                            <span>
                              Tarefas ({taskStats.completed}/{taskStats.total} concluídas · {taskStats.pct}%)
                            </span>
                            <button
                              type="button"
                              className="agent-map-icon-btn"
                              onClick={() => void copyText(tasksMarkdown, 'tasks')}
                            >
                              {copiedNotice === 'tasks' ? 'Copiado' : 'Copiar'}
                            </button>
                          </div>
                          <div className="agent-map-progress" role="progressbar" aria-valuenow={taskStats.pct} aria-valuemin={0} aria-valuemax={100}>
                            <div
                              className={`agent-map-progress__fill${taskStats.completed === taskStats.total ? ' is-done' : ''}`}
                              style={{ width: `${taskStats.pct}%` }}
                            />
                          </div>
                        </div>

                        {activeTaskSummary && (
                          <div className="agent-map-tasks-live" data-testid="agent-map-tasks-live">
                            <span className="agent-map-dot agent-map-dot--running" aria-hidden="true" />
                            <span className="agent-map-tasks-live__text">
                              <strong>Em andamento:</strong> {activeTaskSummary}
                            </span>
                          </div>
                        )}

                        {distinctTaskStates > 1 && (
                          <div className="agent-map-filter-group" role="group" aria-label="Filtrar tarefas por status">
                            <button
                              type="button"
                              className={`agent-map-filter-btn${taskFilter === 'all' ? ' is-active' : ''}`}
                              onClick={() => setTaskFilter('all')}
                            >
                              Todas ({taskStats.total})
                            </button>
                            {taskStats.inProgress > 0 && (
                              <button
                                type="button"
                                className={`agent-map-filter-btn${taskFilter === 'in_progress' ? ' is-active' : ''}`}
                                onClick={() => setTaskFilter('in_progress')}
                              >
                                Em andamento ({taskStats.inProgress})
                              </button>
                            )}
                            {taskStats.pending > 0 && (
                              <button
                                type="button"
                                className={`agent-map-filter-btn${taskFilter === 'pending' ? ' is-active' : ''}`}
                                onClick={() => setTaskFilter('pending')}
                              >
                                Pendentes ({taskStats.pending})
                              </button>
                            )}
                            {taskStats.completed > 0 && (
                              <button
                                type="button"
                                className={`agent-map-filter-btn${taskFilter === 'completed' ? ' is-active' : ''}`}
                                onClick={() => setTaskFilter('completed')}
                              >
                                Concluídas ({taskStats.completed})
                              </button>
                            )}
                          </div>
                        )}

                        <ul className="agent-map-tasks-list" data-testid="agent-map-tasks-list">
                          {filteredTasks.map((todo, idx) => {
                            const key = todo.id || `${idx}-${todo.content}`
                            const activeLabel = todo.activeForm || todo.active_form
                            const mark = todo.status === 'completed' ? '[✓]' : todo.status === 'in_progress' ? '[•]' : '[ ]'
                            return (
                              <li
                                key={key}
                                className="agent-map-task-item"
                                data-testid="agent-map-task-item"
                                data-todo-status={todo.status}
                              >
                                <span className="agent-map-task-item__mark" aria-hidden="true">{mark}</span>
                                <div className="agent-map-task-item__copy">
                                  <span className="agent-map-task-item__text">{todo.content}</span>
                                  {todo.status === 'in_progress' && activeLabel && activeLabel !== todo.content && (
                                    <span className="agent-map-task-item__active">{activeLabel}</span>
                                  )}
                                </div>
                              </li>
                            )
                          })}
                        </ul>
                      </>
                    )}
                  </>
                )}
              </div>
            </>
          )}
        </div>
      )}
    </div>
  )
}
