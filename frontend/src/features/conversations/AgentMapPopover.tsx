import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import type { ApiClient } from '../../api/client'
import {
  getConversationOverview,
  listAgentRuns,
  listConversationAgentMessages,
  resumeSubagent,
  sendConversationAgentMessage,
  stopConversationAgent,
  type AgentRunItem,
  type ConversationAgentMessage,
  type ConversationOverview,
} from '../../api/conversations'
import { isKeyboardCaptureEvent } from '../keybindings/keyboardCapture'
import type { ContextUsage, ConversationActivityEvent, TodoItem } from './activityTypes'
import {
  isAgentStateRunning,
  isMainAgentId,
  publishRunningSubagents,
  RUNNING_AGENT_STATES,
} from './liveSubagentsStore'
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
}

type AgentMapTab = 'agents' | 'tasks'
type AgentFilterMode = 'all' | 'active'
type TaskFilterMode = 'all' | 'in_progress' | 'pending' | 'completed'
type DetailSubTab = 'prompt' | 'execution' | 'result'

type UnifiedSubagentNode = {
  agentId: string
  name: string
  subagentType: string
  parentAgentId: string | null
  provider: string | null
  modelId: string | null
  state: string
  isRunning: boolean
  taskDigest: string
  currentTool: string | null
  toolCalls: number
  elapsedSeconds: number | null
  inputTokens: number | null
  outputTokens: number | null
  resultRef: string | null
  createdAt: string | null
  depth: number
}

const HEX_HASH_RE = /^(?:sha256:)?[0-9a-f]{32,64}$/i
const GENERIC_REPLY_SUMMARY_RE = /^recebeu a resposta de\b/i

function cleanReadableDescription(value: string | null | undefined): string {
  const trimmed = typeof value === 'string' ? value.trim() : ''
  if (!trimmed || HEX_HASH_RE.test(trimmed)) return ''
  return trimmed
}

function formatMessageClock(iso: string | null | undefined): string {
  if (!iso) return ''
  try {
    const dt = new Date(iso)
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

function statusCategory(state: string | null | undefined): 'running' | 'completed' | 'failed' | 'idle' {
  const s = String(state ?? '').trim().toLowerCase()
  if (RUNNING_AGENT_STATES.has(s)) return 'running'
  if (s === 'completed' || s === 'completed_with_caveats' || s === 'succeeded' || s === 'done' || s === 'finished') {
    return 'completed'
  }
  if (s === 'failed' || s === 'error' || s === 'cancelled' || s === 'canceled' || s === 'blocked' || s === 'stopped') {
    return 'failed'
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
      return 'Interrompido'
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

function formatCompactTokens(tokens: number | null | undefined): string {
  if (typeof tokens !== 'number' || !Number.isFinite(tokens) || tokens < 0) return '—'
  if (tokens >= 1_000_000) return `${(tokens / 1_000_000).toFixed(1)}M`
  if (tokens >= 1_000) return `${Math.round(tokens / 1_000)}k`
  return String(tokens)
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
      <circle cx="4" cy="3.5" r="1.75" />
      <circle cx="12" cy="8" r="1.75" />
      <circle cx="12" cy="13" r="1.75" />
      <path d="M4 5.3V13h6.2" />
      <path d="M4 8h6.2" />
    </svg>
  )
}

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
}: AgentMapControlProps) {
  const [open, setOpen] = useState(false)
  const [activeTab, setActiveTab] = useState<AgentMapTab>('agents')
  const [agentFilter, setAgentFilter] = useState<AgentFilterMode>('all')
  const [taskFilter, setTaskFilter] = useState<TaskFilterMode>('all')
  const [search, setSearch] = useState('')
  const [selectedAgentId, setSelectedAgentId] = useState<string | null>(null)
  const [detailSubTab, setDetailSubTab] = useState<DetailSubTab>('prompt')
  const [overview, setOverview] = useState<ConversationOverview | null>(null)
  const [runs, setRuns] = useState<AgentRunItem[]>([])
  const [agentMessagesState, setAgentMessagesState] = useState<{ agentId: string | null; prompt: string }>({
    agentId: null,
    prompt: '',
  })
  const [messagesReloadTick, setMessagesReloadTick] = useState(0)
  const [loading, setLoading] = useState(false)
  const [actionBusy, setActionBusy] = useState(false)
  const [feedback, setFeedback] = useState<{ text: string; isError?: boolean } | null>(null)
  const [messageInput, setMessageInput] = useState('')
  const [copiedNotice, setCopiedNotice] = useState<string | null>(null)
  const [prevConversationId, setPrevConversationId] = useState(conversationId)
  if (conversationId !== prevConversationId) {
    setPrevConversationId(conversationId)
    setSelectedAgentId(null)
    setFeedback(null)
    setOverview(null)
    setRuns([])
  }
  const [prevOpenSignal, setPrevOpenSignal] = useState(openSignal)
  if (openSignal !== prevOpenSignal) {
    setPrevOpenSignal(openSignal)
    if (openSignal > 0) {
      setOpen(true)
    }
  }
  const agentPromptText = agentMessagesState.agentId === selectedAgentId
    ? agentMessagesState.prompt
    : ''

  const anchorRef = useRef<HTMLDivElement>(null)
  const mountedRef = useRef(true)
  const activeConversationRef = useRef(conversationId)
  const runsInFlightRef = useRef(false)
  const overviewInFlightRef = useRef(false)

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
  }, [conversationId])

  const hasRunningRuns = useMemo(
    () => runs.some((run) => !isMainAgentId(run.agent_id) && isStateRunning(run.state)),
    [runs],
  )

  const loadSnapshot = useCallback(
    (includeOverview: boolean) => {
      if (!conversationId) return
      const targetConversationId = conversationId
      const shouldFetchOverview = includeOverview && !overviewInFlightRef.current
      const shouldFetchRuns = !runsInFlightRef.current
      if (!shouldFetchOverview && !shouldFetchRuns) return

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
    },
    [client, conversationId],
  )

  const refreshData = useCallback(async () => {
    if (!conversationId) return
    const targetConversationId = conversationId
    setLoading(true)
    runsInFlightRef.current = true
    overviewInFlightRef.current = true
    try {
      const [ovRes, runsRes] = await Promise.allSettled([
        getConversationOverview(client, targetConversationId),
        listAgentRuns(client, targetConversationId),
      ])
      if (!mountedRef.current || activeConversationRef.current !== targetConversationId) return
      if (ovRes.status === 'fulfilled') {
        setOverview(ovRes.value)
      }
      if (runsRes.status === 'fulfilled') {
        setRuns(runsRes.value.runs)
        publishRunningSubagents(targetConversationId, runsRes.value.runs)
      }
    } finally {
      if (activeConversationRef.current === targetConversationId) {
        runsInFlightRef.current = false
        overviewInFlightRef.current = false
        if (mountedRef.current) setLoading(false)
      }
    }
  }, [client, conversationId])

  // Initial / transition load: closed popover fetches only lightweight /agent-runs (never /overview);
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

  // Load full inbound prompt history when inspecting a subagent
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

  // Keyboard shortcuts: Alt+Shift+A toggles popover; Escape navigates back or closes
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
          setFeedback(null)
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
    document.addEventListener('keydown', onKeyDown)
    document.addEventListener('pointerdown', onPointerDown)
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      document.removeEventListener('pointerdown', onPointerDown)
    }
  }, [open, selectedAgentId])

  // Merge overview agents + agent runs + live subagent events into a unified tree
  const subagents = useMemo<UnifiedSubagentNode[]>(() => {
    const byId = new Map<string, UnifiedSubagentNode>()
    const overviewAgents = overview?.agents ?? []
    const latestInboundPreview = new Map<string, string>()
    for (const msg of overview?.messages ?? []) {
      if (!msg?.to_agent_id) continue
      const cleanPreview = cleanReadableDescription(msg.preview)
      if (cleanPreview) latestInboundPreview.set(msg.to_agent_id, cleanPreview)
    }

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

    for (const agent of overviewAgents) {
      if (mainAgentIds.has(agent.agent_id) || isMainAgentId(agent.agent_id)) continue
      const toolCount = (overview?.tools ?? [])
        .filter((t) => t.agent_id === agent.agent_id)
        .reduce((sum, t) => sum + (t.count || 0), 0)
      const roleDesc =
        agent.role && agent.role !== 'general' && agent.role !== 'subagent'
          ? cleanReadableDescription(agent.role)
          : ''
      byId.set(agent.agent_id, {
        agentId: agent.agent_id,
        name: agent.name || agent.agent_id,
        subagentType: agent.role && agent.role.length <= 24 ? agent.role : 'subagent',
        parentAgentId:
          agent.parent_agent_id &&
          !mainAgentIds.has(agent.parent_agent_id) &&
          !isMainAgentId(agent.parent_agent_id)
            ? agent.parent_agent_id
            : null,
        provider: agent.provider || null,
        modelId: agent.model_id || null,
        state: agent.state || 'idle',
        isRunning: isStateRunning(agent.state),
        taskDigest: latestInboundPreview.get(agent.agent_id) || roleDesc,
        currentTool: null,
        toolCalls: toolCount,
        elapsedSeconds: null,
        inputTokens: agent.token_usage?.input_tokens ?? null,
        outputTokens: agent.token_usage?.output_tokens ?? null,
        resultRef: null,
        createdAt: null,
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
      const readableDigest =
        cleanReadableDescription(run.task_digest) ||
        latestInboundPreview.get(run.agent_id) ||
        cleanReadableDescription(existing?.taskDigest) ||
        ''
      byId.set(run.agent_id, {
        agentId: run.agent_id,
        name: existing?.name || run.subagent_type || run.agent_id,
        subagentType: run.subagent_type || existing?.subagentType || 'subagent',
        parentAgentId: normalizedParent ?? existing?.parentAgentId ?? null,
        provider: run.provider ?? existing?.provider ?? null,
        modelId: run.model_id ?? existing?.modelId ?? null,
        state: run.state || existing?.state || 'idle',
        isRunning: isStateRunning(run.state || existing?.state),
        taskDigest: readableDigest,
        currentTool: run.current_tool ?? existing?.currentTool ?? null,
        toolCalls: Math.max(run.tool_calls || 0, existing?.toolCalls || 0),
        elapsedSeconds: run.elapsed_seconds ?? existing?.elapsedSeconds ?? null,
        inputTokens: run.input_tokens || existing?.inputTokens || null,
        outputTokens: run.output_tokens || existing?.outputTokens || null,
        resultRef: run.result_ref ?? existing?.resultRef ?? null,
        createdAt: run.created_at ?? existing?.createdAt ?? null,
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
      byId.set(aid, {
        agentId: aid,
        name: existing?.name || ev.agentName || aid,
        subagentType: existing?.subagentType || 'subagent',
        parentAgentId:
          ev.parentAgentId &&
          !mainAgentIds.has(ev.parentAgentId) &&
          !isMainAgentId(ev.parentAgentId)
            ? ev.parentAgentId
            : (existing?.parentAgentId ?? null),
        provider: existing?.provider ?? null,
        modelId: existing?.modelId ?? null,
        state: existing?.state || nextState,
        isRunning: existing ? existing.isRunning : isStateRunning(nextState),
        taskDigest:
          cleanReadableDescription(existing?.taskDigest) ||
          cleanReadableDescription(ev.summary) ||
          '',
        currentTool: existing?.currentTool ?? (isStateRunning(nextState) ? (ev.toolName ?? null) : null),
        toolCalls: existing?.toolCalls ?? 0,
        elapsedSeconds: existing?.elapsedSeconds ?? null,
        inputTokens: existing?.inputTokens ?? null,
        outputTokens: existing?.outputTokens ?? null,
        resultRef: existing?.resultRef ?? null,
        createdAt: existing?.createdAt ?? ev.occurredAt ?? null,
        depth: 0,
      })
    }

    // Compute tree depth safely (cycle-guarded) and sort running-first, then newest
    const all = Array.from(byId.values())
    for (const item of all) {
      let d = 0
      let cur = item.parentAgentId
      const seen = new Set<string>([item.agentId])
      while (cur && byId.has(cur) && !seen.has(cur) && d < 3) {
        seen.add(cur)
        d += 1
        cur = byId.get(cur)?.parentAgentId ?? null
      }
      item.depth = d
    }

    all.sort((a, b) => {
      if (a.isRunning !== b.isRunning) return a.isRunning ? -1 : 1
      const ta = a.createdAt ? Date.parse(a.createdAt) : 0
      const tb = b.createdAt ? Date.parse(b.createdAt) : 0
      return tb - ta
    })

    return all
  }, [liveEvents, overview, runs])

  const runningSubagentsCount = useMemo(
    () => subagents.filter((a) => a.isRunning).length,
    [subagents],
  )

  const filteredSubagents = useMemo(() => {
    const q = search.trim().toLowerCase()
    return subagents.filter((item) => {
      if (agentFilter === 'active' && !item.isRunning) return false
      if (!q) return true
      return (
        item.name.toLowerCase().includes(q)
        || item.subagentType.toLowerCase().includes(q)
        || item.taskDigest.toLowerCase().includes(q)
        || (item.modelId ?? '').toLowerCase().includes(q)
        || item.agentId.toLowerCase().includes(q)
      )
    })
  }, [agentFilter, search, subagents])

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
    return cleanReadableDescription(selectedNode?.taskDigest) || 'Prompt de delegação indisponível.'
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
    if (latestOvReply) return latestOvReply
    return selectedNode?.isRunning
      ? 'Subagente ainda em execução — a resposta aparecerá aqui ao concluir.'
      : 'Nenhuma resposta final registrada.'
  }, [liveEvents, overview?.activity_count, overview?.messages, selectedAgentId, selectedNode?.isRunning])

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

  const handleStopAgent = useCallback(async (agentId: string) => {
    setActionBusy(true)
    setFeedback(null)
    try {
      await stopConversationAgent(client, conversationId, agentId)
      setFeedback({ text: 'Sinal de parada enviado ao subagente.' })
      void refreshData()
    } catch {
      setFeedback({ text: 'Não foi possível parar o subagente.', isError: true })
    } finally {
      setActionBusy(false)
    }
  }, [client, conversationId, refreshData])

  const handleResumeAgent = useCallback(async (agentId: string) => {
    setActionBusy(true)
    setFeedback(null)
    try {
      await resumeSubagent(client, conversationId, agentId)
      setFeedback({ text: 'Subagente retomado.' })
      void refreshData()
    } catch {
      setFeedback({ text: 'Não foi possível retomar o subagente.', isError: true })
    } finally {
      setActionBusy(false)
    }
  }, [client, conversationId, refreshData])

  const handleSendAgentMessage = useCallback(async (event: FormEvent) => {
    event.preventDefault()
    const clean = messageInput.trim()
    if (!clean || !selectedAgentId || selectedAgentId === '__main__') return
    setActionBusy(true)
    setFeedback(null)
    try {
      await sendConversationAgentMessage(client, conversationId, selectedAgentId, clean)
      setMessageInput('')
      setFeedback({ text: 'Instrução entregue ao subagente.' })
      setMessagesReloadTick((tick) => tick + 1)
      void refreshData()
    } catch {
      setFeedback({ text: 'Não foi possível enviar mensagem ao subagente.', isError: true })
    } finally {
      setActionBusy(false)
    }
  }, [client, conversationId, messageInput, refreshData, selectedAgentId])

  const activeTaskSummary = taskStats.inProgressItem
    ? (taskStats.inProgressItem.activeForm || taskStats.inProgressItem.active_form || taskStats.inProgressItem.content)
    : null

  const triggerTooltip = useMemo(() => {
    const parts = ['Mapa de agentes e tarefas (Alt+Shift+A)']
    if (runningSubagentsCount > 0) {
      parts.push(`${runningSubagentsCount} agente(s) em execução`)
    } else if (subagents.length > 0) {
      parts.push(`${subagents.length} subagente(s)`)
    }
    if (taskStats.total > 0) {
      const suffix = activeTaskSummary ? ` (${activeTaskSummary.slice(0, 60)})` : ''
      parts.push(`Tarefas: ${taskStats.completed}/${taskStats.total}${suffix}`)
    }
    return parts.join(' · ')
  }, [activeTaskSummary, runningSubagentsCount, subagents.length, taskStats.completed, taskStats.total])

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

  return (
    <div className="agent-map-anchor" ref={anchorRef}>
      <button
        type="button"
        className={`agent-map-trigger${open ? ' is-open' : ''}${runningSubagentsCount > 0 ? ' has-running' : ''}`}
        data-testid="agent-map-trigger"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={triggerTooltip}
        title={triggerTooltip}
        onClick={() => setOpen((prev) => !prev)}
      >
        {runningSubagentsCount > 0 && <span className="agent-map-trigger__dot" aria-hidden="true" />}
        <TreeIcon />
        <span>Agentes</span>
        {triggerBadge && (
          <span className={`agent-map-trigger__badge${triggerBadge.cls}`} data-testid="agent-map-badge">
            {triggerBadge.label}
          </span>
        )}
      </button>

      {open && (
        <div
          className="agent-map-popover"
          role="dialog"
          aria-label="Mapa de agentes e tarefas da sessão"
          data-testid="agent-map-popover"
        >
          <div className="agent-map-popover__head">
            <div className="agent-map-popover__head-left">
              {selectedAgentId ? (
                <>
                  <button
                    type="button"
                    className="agent-map-icon-btn"
                    data-testid="agent-map-back"
                    onClick={() => {
                      setSelectedAgentId(null)
                      setFeedback(null)
                    }}
                  >
                    ← Voltar
                  </button>
                  <span className="agent-map-detail-title">
                    <span
                      className={`agent-map-dot agent-map-dot--${
                        selectedAgentId === '__main__'
                          ? (running ? 'running' : 'completed')
                          : statusCategory(selectedNode?.state)
                      }`}
                      aria-hidden="true"
                    />
                    <span>
                      {selectedAgentId === '__main__'
                        ? (conversationTitle || overview?.title || 'Main')
                        : (selectedNode?.name || selectedAgentId)}
                    </span>
                  </span>
                </>
              ) : (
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
              )}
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
                onClick={() => setOpen(false)}
              >
                ×
              </button>
            </div>
          </div>

          <div className="agent-map-popover__body">
            {selectedAgentId ? (
              <>
                <div className="agent-map-facts">
                  <div className="agent-map-fact">
                    <span className="agent-map-fact__label">Status</span>
                    <span className="agent-map-fact__value">
                      {selectedAgentId === '__main__'
                        ? (running ? 'Em execução' : stateLabel(overview?.state || 'idle'))
                        : stateLabel(selectedNode?.state)}
                    </span>
                  </div>
                  <div className="agent-map-fact">
                    <span className="agent-map-fact__label">Modelo</span>
                    <span className="agent-map-fact__value">
                      {selectedAgentId === '__main__' ? mainModelDisplay : (selectedNode?.modelId || 'herdado')}
                    </span>
                  </div>
                  <div className="agent-map-fact">
                    <span className="agent-map-fact__label">Ações</span>
                    <span className="agent-map-fact__value">
                      {selectedAgentId === '__main__'
                        ? String(overview?.activity_count ?? liveEvents.length)
                        : String(selectedNode?.toolCalls ?? selectedActivities.length)}
                    </span>
                  </div>
                  <div className="agent-map-fact">
                    <span className="agent-map-fact__label">Duração</span>
                    <span className="agent-map-fact__value">
                      {selectedAgentId === '__main__'
                        ? formatDuration(overview?.duration_seconds)
                        : formatDuration(selectedNode?.elapsedSeconds)}
                    </span>
                  </div>
                </div>

                <div className="agent-map-subtabs" role="tablist" aria-label="Detalhes do agente">
                  {(['prompt', 'execution', 'result'] as const).map((sub) => (
                    <button
                      key={sub}
                      type="button"
                      role="tab"
                      aria-selected={detailSubTab === sub}
                      data-testid={`agent-map-detail-${sub}`}
                      className={`agent-map-filter-btn${detailSubTab === sub ? ' is-active' : ''}`}
                      onClick={() => setDetailSubTab(sub)}
                    >
                      {sub === 'prompt' ? 'Prompt' : sub === 'execution' ? `Execução (${selectedActivities.length})` : 'Resposta'}
                    </button>
                  ))}
                </div>

                {detailSubTab === 'prompt' && (
                  <div className="agent-map-box">
                    <div className="agent-map-box__head">
                      <span>Tarefa / prompt enviado</span>
                      <button
                        type="button"
                        className="agent-map-icon-btn"
                        onClick={() => void copyText(selectedPromptText, 'prompt')}
                      >
                        {copiedNotice === 'prompt' ? 'Copiado' : 'Copiar'}
                      </button>
                    </div>
                    <pre className="agent-map-pre" data-testid="agent-map-prompt-body">{selectedPromptText}</pre>
                  </div>
                )}

                {detailSubTab === 'execution' && (
                  <div className="agent-map-box">
                    <div className="agent-map-box__head">
                      <span>
                        {selectedNode?.currentTool
                          ? `Executando agora: ${selectedNode.currentTool}`
                          : 'Atividades recentes'}
                      </span>
                    </div>
                    {selectedActivities.length === 0 ? (
                      <p className="agent-map-empty">Nenhuma atividade detalhada registrada para este agente.</p>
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
                )}

                {detailSubTab === 'result' && (
                  <div className="agent-map-box">
                    <div className="agent-map-box__head">
                      <span title={selectedNode?.resultRef || undefined}>
                        {selectedNode?.resultRef
                          ? `Relatório (${selectedNode.resultRef.split('/').pop()})`
                          : 'Última resposta ao Main'}
                      </span>
                      <button
                        type="button"
                        className="agent-map-icon-btn"
                        onClick={() => void copyText(selectedReplyText, 'reply')}
                      >
                        {copiedNotice === 'reply' ? 'Copiado' : 'Copiar'}
                      </button>
                    </div>
                    <pre className="agent-map-pre" data-testid="agent-map-result-body">{selectedReplyText}</pre>
                  </div>
                )}

                {selectedNode && (
                  <div className="agent-map-actions-bar">
                    <div className="agent-map-actions-row">
                      {selectedNode.isRunning ? (
                        <button
                          type="button"
                          className="agent-map-btn agent-map-btn--danger"
                          disabled={actionBusy}
                          onClick={() => void handleStopAgent(selectedNode.agentId)}
                        >
                          Parar agente
                        </button>
                      ) : (
                        <button
                          type="button"
                          className="agent-map-btn agent-map-btn--primary"
                          disabled={actionBusy}
                          onClick={() => void handleResumeAgent(selectedNode.agentId)}
                        >
                          Retomar agente
                        </button>
                      )}
                    </div>
                    {selectedNode.isRunning && (
                      <form className="agent-map-msg-form" onSubmit={(e) => void handleSendAgentMessage(e)}>
                        <input
                          type="text"
                          className="agent-map-msg-input"
                          placeholder="Enviar instrução ao subagente em andamento…"
                          value={messageInput}
                          onChange={(e) => setMessageInput(e.target.value)}
                          disabled={actionBusy}
                        />
                        <button
                          type="submit"
                          className="agent-map-btn agent-map-btn--primary"
                          disabled={actionBusy || !messageInput.trim()}
                        >
                          Enviar
                        </button>
                      </form>
                    )}
                    {feedback && (
                      <p className={`agent-map-feedback${feedback.isError ? ' is-error' : ''}`} role="status">
                        {feedback.text}
                      </p>
                    )}
                  </div>
                )}
              </>
            ) : activeTab === 'agents' ? (
              <>
                <button
                  type="button"
                  className="agent-map-main-row"
                  data-testid="agent-map-main-row"
                  onClick={() => {
                    setSelectedAgentId('__main__')
                    setDetailSubTab('execution')
                  }}
                >
                  <span className={`agent-map-dot agent-map-dot--${running ? 'running' : 'completed'}`} aria-hidden="true" />
                  <div className="agent-map-main-row__info">
                    <div className="agent-map-main-row__title-line">
                      <span className="agent-map-main-row__title">
                        {conversationTitle || overview?.title || 'Sessão atual'}
                      </span>
                      <span className="agent-map-badge agent-map-badge--main">Main</span>
                    </div>
                    <span className="agent-map-meta">
                      {mainModelDisplay}{contextText ? ` · ${contextText}` : ''}
                    </span>
                  </div>
                  <span className="agent-map-chevron" aria-hidden="true">›</span>
                </button>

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
                  </div>
                  <input
                    type="search"
                    className="agent-map-search"
                    placeholder="Filtrar subagentes…"
                    aria-label="Filtrar subagentes"
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                  />
                </div>

                {filteredSubagents.length === 0 ? (
                  <p className="agent-map-empty">
                    {subagents.length === 0
                      ? 'Nenhum subagente criado nesta conversa ainda.'
                      : 'Nenhum subagente corresponde ao filtro atual.'}
                  </p>
                ) : (
                  <ul className="agent-map-tree-list" data-testid="agent-map-tree-list">
                    {filteredSubagents.map((node) => (
                      <li key={node.agentId} style={node.depth > 0 ? { marginLeft: `${node.depth * 14}px` } : undefined}>
                        <button
                          type="button"
                          className={`agent-map-node-btn${node.isRunning ? ' is-running' : ''}`}
                          data-testid={`agent-map-node-${node.agentId}`}
                          onClick={() => {
                            setSelectedAgentId(node.agentId)
                            setDetailSubTab('prompt')
                            setFeedback(null)
                          }}
                        >
                          <div className="agent-map-node-btn__body">
                            <div className="agent-map-node-btn__head">
                              <span className={`agent-map-dot agent-map-dot--${statusCategory(node.state)}`} aria-hidden="true" />
                              <span className="agent-map-node-btn__name">{node.name}</span>
                              <span className="agent-map-badge">{node.subagentType}</span>
                            </div>
                            {node.taskDigest && (
                              <span className="agent-map-node-btn__task">{node.taskDigest}</span>
                            )}
                            <span className="agent-map-meta">
                              {stateLabel(node.state)}
                              {node.modelId ? ` · ${node.modelId}` : ''}
                              {node.toolCalls > 0 ? ` · ${node.toolCalls} ações` : ''}
                              {node.elapsedSeconds !== null ? ` · ${formatDuration(node.elapsedSeconds)}` : ''}
                            </span>
                            {node.isRunning && node.currentTool && (
                              <span className="agent-map-node-btn__tool">
                                Rodando: {node.currentTool}
                              </span>
                            )}
                          </div>
                          <span className="agent-map-chevron" aria-hidden="true">›</span>
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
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
        </div>
      )}
    </div>
  )
}
