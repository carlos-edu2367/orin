import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
} from 'react'
import type { ApiClient } from '../../api/client'
import {
  getSubagentTranscript,
  resumeSubagent,
  sendConversationAgentMessage,
  stopConversationAgent,
  type SubagentHealthStatus,
  type SubagentTranscriptEntry,
  type SubagentTranscriptResponse,
} from '../../api/conversations'
import { parseServerTime } from '../../lib/serverTime'
import type { ConversationActivityEvent } from './activityTypes'
import { isAgentStateRunning } from './liveSubagentsStore'
import './SubagentInspectorModal.css'

export type InspectorFallbackNode = {
  agentId: string
  name: string
  subagentType: string
  provider: string | null
  modelId: string | null
  state: string
  health: SubagentHealthStatus
  idleSeconds: number | null
  isRunning: boolean
  taskDigest: string
  currentTool: string | null
  toolCalls: number
  elapsedSeconds: number | null
  inputTokens: number | null
  outputTokens: number | null
  resultRef: string | null
}

export type SubagentInspectorModalProps = {
  client: ApiClient
  conversationId: string
  agentId: string
  node: InspectorFallbackNode | null
  fallbackPrompt: string
  fallbackResult: string
  fallbackActivities: readonly ConversationActivityEvent[]
  onBack: () => void
  onClose: () => void
  onDataChanged?: () => void
  onMessagesChanged?: () => void
}

const INITIAL_PAGE_LIMIT = 60
const INCREMENTAL_POLL_MS = 2500
const PROMPT_COLLAPSE_THRESHOLD = 280
const TOOL_OUTPUT_COLLAPSE_CHARS = 240
const TOOL_OUTPUT_COLLAPSE_LINES = 4

function formatCompactTokens(tokens: number | null | undefined): string {
  if (typeof tokens !== 'number' || !Number.isFinite(tokens) || tokens < 0) return '0'
  if (tokens >= 1_000_000) return `${(tokens / 1_000_000).toFixed(1)}M`
  if (tokens >= 1_000) return `${Math.round(tokens / 1_000)}k`
  return String(tokens)
}

function formatIdleShort(seconds: number | null | undefined): string {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds <= 0) return '0s'
  if (seconds < 60) return `${Math.round(seconds)}s`
  if (seconds < 3600) return `${Math.max(1, Math.round(seconds / 60))}m`
  const hours = Math.floor(seconds / 3600)
  const mins = Math.floor((seconds % 3600) / 60)
  return mins > 0 ? `${hours}h ${mins}m` : `${hours}h`
}

function formatDurationMs(ms: number | null | undefined): string | null {
  if (typeof ms !== 'number' || !Number.isFinite(ms) || ms < 0) return null
  if (ms < 1000) return `${Math.round(ms)}ms`
  if (ms < 60_000) return `${(ms / 1000).toFixed(ms < 10_000 ? 1 : 0)}s`
  const mins = Math.floor(ms / 60_000)
  const secs = Math.round((ms % 60_000) / 1000)
  return `${mins}m ${secs}s`
}

function formatEntryClock(iso: string | null | undefined): string {
  if (!iso) return ''
  try {
    const dt = new Date(parseServerTime(iso))
    if (Number.isNaN(dt.getTime())) return ''
    return dt.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit', second: '2-digit' })
  } catch {
    return ''
  }
}

function shortModelLabel(modelId: string | null | undefined): string {
  if (!modelId) return 'herdado'
  const parts = modelId.split('/')
  return parts[parts.length - 1] || modelId
}

function healthDisplay(
  health: SubagentHealthStatus,
  state: string,
  idleSeconds: number | null,
): { label: string; tone: 'running' | 'slow' | 'stalled' | 'failed' | 'completed' | 'stopped' | 'idle' } {
  const s = state.trim().toLowerCase()
  if (health === 'stalled' || s === 'stalled') {
    const idlePart = idleSeconds && idleSeconds > 0 ? ` há ${formatIdleShort(idleSeconds)}` : ''
    return { label: `Sem atividade${idlePart}`, tone: 'stalled' }
  }
  if (health === 'failed' || s === 'failed' || s === 'error') {
    return { label: 'Falhou', tone: 'failed' }
  }
  if (health === 'slow') {
    const idlePart = idleSeconds && idleSeconds > 0 ? ` (${formatIdleShort(idleSeconds)})` : ''
    return { label: `Lento${idlePart}`, tone: 'slow' }
  }
  if (health === 'healthy' || isAgentStateRunning(s)) {
    return { label: 'Saudável', tone: 'running' }
  }
  if (
    health === 'completed' ||
    s === 'completed' ||
    s === 'completed_with_caveats' ||
    s === 'succeeded' ||
    s === 'done' ||
    s === 'finished'
  ) {
    return { label: 'Concluído', tone: 'completed' }
  }
  if (health === 'stopped' || s === 'stopped' || s === 'cancelled' || s === 'canceled') {
    return { label: 'Parado', tone: 'stopped' }
  }
  return { label: 'Ocioso', tone: 'idle' }
}

function hasMeaningfulTranscriptData(res: SubagentTranscriptResponse): boolean {
  return (
    res.entries.length > 0 ||
    res.oldest_id !== null ||
    res.newest_id !== null ||
    res.prompt.trim().length > 0 ||
    res.result_text.trim().length > 0 ||
    res.state !== 'idle' ||
    res.health !== 'idle' ||
    res.tool_calls > 0 ||
    Boolean(res.current_tool) ||
    Boolean(res.model_id) ||
    Boolean(res.last_activity_at)
  )
}

type MergedTranscriptEntry = SubagentTranscriptEntry & {
  _firstId?: number
  _mergedIds?: readonly number[]
}

function isCoalesceableStreamKind(kind: SubagentTranscriptEntry['kind']): boolean {
  return kind === 'text' || kind === 'thought'
}

function concatStreamPreview(a: string | null, b: string | null): string | null {
  if (a === null) return b
  if (b === null) return a
  return `${a}${b}`
}

function mergeTranscriptEntries(
  existing: readonly MergedTranscriptEntry[],
  incoming: readonly SubagentTranscriptEntry[],
): MergedTranscriptEntry[] {
  if (incoming.length === 0) return [...existing]

  const byId = new Map<number, MergedTranscriptEntry>()
  const absorbedIds = new Set<number>()

  for (const item of existing) {
    byId.set(item.id, item)
    if (item._mergedIds && item._mergedIds.length > 1) {
      for (const id of item._mergedIds) {
        absorbedIds.add(id)
      }
    }
  }

  for (const item of incoming) {
    if (absorbedIds.has(item.id)) continue
    const prev = byId.get(item.id)
    if (prev && !prev.output_truncated && item.output_truncated) {
      // Preserve already-fetched full output if a later poll re-sends a truncated summary.
      byId.set(item.id, {
        ...item,
        output_preview: prev.output_preview,
        output_truncated: false,
      })
    } else {
      byId.set(item.id, item)
    }
  }

  const sorted = Array.from(byId.values()).sort((a, b) => a.id - b.id)
  const coalesced: MergedTranscriptEntry[] = []

  for (const item of sorted) {
    const prev = coalesced.length > 0 ? coalesced[coalesced.length - 1] : null
    if (prev && isCoalesceableStreamKind(prev.kind) && prev.kind === item.kind) {
      const prevIds = prev._mergedIds ?? [prev.id]
      const itemIds = item._mergedIds ?? [item.id]
      coalesced[coalesced.length - 1] = {
        ...item,
        id: Math.max(prev.id, item.id),
        created_at: prev.created_at ?? item.created_at,
        title: prev.title || item.title,
        output_preview: concatStreamPreview(prev.output_preview, item.output_preview),
        output_truncated: prev.output_truncated || item.output_truncated,
        _firstId: prev._firstId ?? prev.id,
        _mergedIds: [...prevIds, ...itemIds],
      }
    } else {
      coalesced.push(item)
    }
  }

  return coalesced
}

function isShellLikeTool(toolName: string | null, title: string): boolean {
  const probe = `${toolName ?? ''} ${title}`.toLowerCase()
  return (
    probe.includes('command') ||
    probe.includes('bash') ||
    probe.includes('shell') ||
    probe.includes('terminal') ||
    probe.includes('exec')
  )
}

function toolStatusBadge(status: string | null, error: string | null): { label: string; cls: string } {
  const s = (status ?? '').trim().toLowerCase()
  if (error || s === 'error' || s === 'failed') {
    return { label: 'erro', cls: 'is-error' }
  }
  if (s === 'running' || s === 'pending' || s === 'started' || s === 'in_progress') {
    return { label: 'rodando', cls: 'is-running' }
  }
  return { label: 'ok', cls: 'is-ok' }
}

function shouldCollapseOutputByDefault(text: string): boolean {
  if (text.length > TOOL_OUTPUT_COLLAPSE_CHARS) return true
  let lines = 1
  for (let i = 0; i < text.length; i += 1) {
    if (text.charCodeAt(i) === 10) {
      lines += 1
      if (lines > TOOL_OUTPUT_COLLAPSE_LINES) return true
    }
  }
  return false
}

export function SubagentInspectorModal({
  client,
  conversationId,
  agentId,
  node,
  fallbackPrompt,
  fallbackResult,
  fallbackActivities,
  onBack,
  onClose,
  onDataChanged,
  onMessagesChanged,
}: SubagentInspectorModalProps) {
  const [transcriptMeta, setTranscriptMeta] = useState<SubagentTranscriptResponse | null>(null)
  const [entries, setEntries] = useState<MergedTranscriptEntry[]>([])
  const [hasMore, setHasMore] = useState(false)
  const [oldestId, setOldestId] = useState<number | null>(null)
  const [newestId, setNewestId] = useState<number | null>(null)
  const [initialLoading, setInitialLoading] = useState(true)
  const [loadingOlder, setLoadingOlder] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [fullOutputLoadingIds, setFullOutputLoadingIds] = useState<ReadonlySet<number>>(() => new Set())
  const [expandedToolIds, setExpandedToolIds] = useState<ReadonlySet<number>>(() => new Set())
  const [collapsedToolIds, setCollapsedToolIds] = useState<ReadonlySet<number>>(() => new Set())
  const [expandedThoughtIds, setExpandedThoughtIds] = useState<ReadonlySet<number>>(() => new Set())
  const [promptExpandedOverride, setPromptExpandedOverride] = useState<boolean | null>(null)
  const [showResultPanel, setShowResultPanel] = useState(false)
  const [actionBusy, setActionBusy] = useState(false)
  const [messageInput, setMessageInput] = useState('')
  const [feedback, setFeedback] = useState<{ text: string; isError?: boolean } | null>(null)
  const [copiedKey, setCopiedKey] = useState<string | null>(null)
  const [hasUnseenNewEntries, setHasUnseenNewEntries] = useState(false)

  const streamRef = useRef<HTMLDivElement>(null)
  const stickToBottomRef = useRef(true)
  const pendingPrependScrollRef = useRef<{ scrollHeight: number; scrollTop: number } | null>(null)
  const newestIdRef = useRef<number | null>(null)
  const pollInFlightRef = useRef(false)
  const mountedRef = useRef(true)
  const activeKeyRef = useRef(`${conversationId}::${agentId}`)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  useEffect(() => {
    newestIdRef.current = newestId
  }, [newestId])

  const scrollToBottom = useCallback(() => {
    const el = streamRef.current
    if (!el) return
    el.scrollTop = el.scrollHeight
    stickToBottomRef.current = true
    setHasUnseenNewEntries(false)
  }, [])

  const applyTranscriptResponse = useCallback(
    (
      res: SubagentTranscriptResponse,
      mode: 'initial' | 'older' | 'newer',
    ) => {
      if (hasMeaningfulTranscriptData(res)) {
        setTranscriptMeta((prev) => ({
          ...res,
          name: res.name && res.name !== agentId ? res.name : (prev?.name || res.name),
          subagent_type: res.subagent_type ?? prev?.subagent_type ?? null,
          model_id: res.model_id ?? prev?.model_id ?? null,
          provider: res.provider ?? prev?.provider ?? null,
          prompt: res.prompt || prev?.prompt || '',
          result_text: res.result_text || prev?.result_text || '',
          output_file: res.output_file ?? prev?.output_file ?? null,
        }))
      }
      if (mode === 'initial') {
        const sorted = mergeTranscriptEntries([], res.entries)
        setEntries(sorted)
        setHasMore(res.has_more)
        const nextOldest =
          res.oldest_id ?? (sorted.length > 0 ? (sorted[0]._firstId ?? sorted[0].id) : null)
        const nextNewest = res.newest_id ?? (sorted.length > 0 ? sorted[sorted.length - 1].id : null)
        setOldestId(nextOldest)
        setNewestId(nextNewest)
        newestIdRef.current = nextNewest
        return
      }

      if (mode === 'older') {
        setEntries((prev) => mergeTranscriptEntries(prev, res.entries))
        setHasMore(res.has_more)
        if (res.oldest_id !== null) {
          setOldestId(res.oldest_id)
        } else if (res.entries.length > 0) {
          const minIncoming = Math.min(...res.entries.map((e) => e.id))
          setOldestId((prev) => (prev === null ? minIncoming : Math.min(prev, minIncoming)))
        }
        return
      }

      // mode === 'newer'
      if (res.entries.length > 0) {
        let addedAny = false
        setEntries((prev) => {
          const prevIds = new Set<number>()
          for (const item of prev) {
            if (item._mergedIds) {
              for (const id of item._mergedIds) prevIds.add(id)
            } else {
              prevIds.add(item.id)
            }
          }
          for (const item of res.entries) {
            if (!prevIds.has(item.id)) {
              addedAny = true
              break
            }
          }
          return mergeTranscriptEntries(prev, res.entries)
        })
        const maxIncoming = Math.max(...res.entries.map((e) => e.id))
        const nextNewest = res.newest_id !== null ? Math.max(res.newest_id, maxIncoming) : maxIncoming
        setNewestId((prev) => {
          const resolved = prev === null ? nextNewest : Math.max(prev, nextNewest)
          newestIdRef.current = resolved
          return resolved
        })
        const minIncoming = Math.min(...res.entries.map((e) => e.id))
        setOldestId((prev) => (prev === null ? (res.oldest_id ?? minIncoming) : prev))
        if (addedAny && !stickToBottomRef.current) {
          setHasUnseenNewEntries(true)
        }
      } else if (res.newest_id !== null) {
        setNewestId((prev) => {
          const resolved = prev === null ? res.newest_id : Math.max(prev, res.newest_id!)
          newestIdRef.current = resolved
          return resolved
        })
      }
    },
    [agentId],
  )

  // Initial on-demand load (component is keyed by conversationId:agentId in parent for clean state resets).
  useEffect(() => {
    const key = `${conversationId}::${agentId}`
    activeKeyRef.current = key
    pollInFlightRef.current = false
    stickToBottomRef.current = true
    pendingPrependScrollRef.current = null
    newestIdRef.current = null

    let cancelled = false
    getSubagentTranscript(client, conversationId, agentId, { limit: INITIAL_PAGE_LIMIT })
      .then((res) => {
        if (cancelled || !mountedRef.current || activeKeyRef.current !== key) return
        applyTranscriptResponse(res, 'initial')
      })
      .catch(() => {
        // Graceful fallback to overview + agent messages + live events.
      })
      .finally(() => {
        if (!cancelled && mountedRef.current && activeKeyRef.current === key) {
          setInitialLoading(false)
        }
      })

    return () => {
      cancelled = true
    }
  }, [agentId, applyTranscriptResponse, client, conversationId])

  const effectiveState = transcriptMeta?.state || node?.state || 'idle'
  const effectiveHealth: SubagentHealthStatus = transcriptMeta?.health ?? node?.health ?? 'idle'
  const effectiveIdleSeconds =
    transcriptMeta?.idle_seconds !== undefined ? transcriptMeta.idle_seconds : (node?.idleSeconds ?? null)
  const effectiveName = transcriptMeta?.name && transcriptMeta.name !== agentId
    ? transcriptMeta.name
    : (node?.name || transcriptMeta?.name || agentId)
  const effectiveSubagentType = transcriptMeta?.subagent_type || node?.subagentType || null
  const effectiveModelId = transcriptMeta?.model_id || node?.modelId || null
  const effectiveCurrentTool = transcriptMeta?.current_tool ?? node?.currentTool ?? null
  const effectiveToolCalls = Math.max(transcriptMeta?.tool_calls ?? 0, node?.toolCalls ?? 0)
  const effectiveInputTokens = transcriptMeta?.input_tokens || node?.inputTokens || 0
  const effectiveOutputTokens = transcriptMeta?.output_tokens || node?.outputTokens || 0
  const effectivePrompt = (transcriptMeta?.prompt || '').trim() || fallbackPrompt
  const effectiveResultText = (transcriptMeta?.result_text || '').trim() || fallbackResult
  const effectiveOutputFile = transcriptMeta?.output_file || node?.resultRef || null

  const isActive =
    isAgentStateRunning(effectiveState) ||
    effectiveHealth === 'stalled' ||
    effectiveHealth === 'slow' ||
    effectiveHealth === 'healthy' ||
    Boolean(node?.isRunning && !transcriptMeta)

  const healthInfo = useMemo(
    () => healthDisplay(effectiveHealth, effectiveState, effectiveIdleSeconds),
    [effectiveHealth, effectiveIdleSeconds, effectiveState],
  )

  const promptExpanded =
    promptExpandedOverride !== null
      ? promptExpandedOverride
      : effectivePrompt.length <= PROMPT_COLLAPSE_THRESHOLD

  const pullIncremental = useCallback(async () => {
    const key = activeKeyRef.current
    if (pollInFlightRef.current) return
    pollInFlightRef.current = true
    try {
      const afterId = newestIdRef.current
      const res = await getSubagentTranscript(
        client,
        conversationId,
        agentId,
        afterId !== null
          ? { afterId, limit: INITIAL_PAGE_LIMIT }
          : { limit: INITIAL_PAGE_LIMIT },
      )
      if (!mountedRef.current || activeKeyRef.current !== key) return
      applyTranscriptResponse(res, afterId !== null ? 'newer' : 'initial')
    } catch {
      // Ignore transient incremental polling failures.
    } finally {
      if (activeKeyRef.current === key) {
        pollInFlightRef.current = false
      }
    }
  }, [agentId, applyTranscriptResponse, client, conversationId])

  // Lightweight incremental polling while the subagent is active.
  useEffect(() => {
    if (!isActive || initialLoading) return
    const timer = window.setInterval(() => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
      void pullIncremental()
    }, INCREMENTAL_POLL_MS)
    return () => {
      window.clearInterval(timer)
    }
  }, [initialLoading, isActive, pullIncremental])

  // Auto-scroll smartly: keep position when prepending older steps, follow bottom only if user is already at bottom.
  useLayoutEffect(() => {
    const el = streamRef.current
    if (!el) return
    if (pendingPrependScrollRef.current) {
      const { scrollHeight: prevHeight, scrollTop: prevTop } = pendingPrependScrollRef.current
      pendingPrependScrollRef.current = null
      const delta = el.scrollHeight - prevHeight
      if (delta > 0) {
        el.scrollTop = prevTop + delta
      }
      return
    }
    if (stickToBottomRef.current) {
      el.scrollTop = el.scrollHeight
    }
  }, [entries])

  const handleStreamScroll = useCallback(() => {
    const el = streamRef.current
    if (!el) return
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight
    const nearBottom = distanceFromBottom <= 48
    stickToBottomRef.current = nearBottom
    if (nearBottom) {
      setHasUnseenNewEntries(false)
    }
  }, [])

  const handleLoadOlder = useCallback(async () => {
    if (loadingOlder || !hasMore || oldestId === null) return
    const key = activeKeyRef.current
    const el = streamRef.current
    if (el) {
      pendingPrependScrollRef.current = {
        scrollHeight: el.scrollHeight,
        scrollTop: el.scrollTop,
      }
    }
    setLoadingOlder(true)
    try {
      const res = await getSubagentTranscript(client, conversationId, agentId, {
        limit: INITIAL_PAGE_LIMIT,
        beforeId: oldestId,
      })
      if (!mountedRef.current || activeKeyRef.current !== key) return
      applyTranscriptResponse(res, 'older')
    } catch {
      pendingPrependScrollRef.current = null
      if (mountedRef.current && activeKeyRef.current === key) {
        setFeedback({ text: 'Não foi possível carregar passos anteriores.', isError: true })
      }
    } finally {
      if (mountedRef.current && activeKeyRef.current === key) {
        setLoadingOlder(false)
      }
    }
  }, [agentId, applyTranscriptResponse, client, conversationId, hasMore, loadingOlder, oldestId])

  const handleFetchFullOutput = useCallback(
    async (entryId: number) => {
      const key = activeKeyRef.current
      setFullOutputLoadingIds((prev) => {
        const next = new Set(prev)
        next.add(entryId)
        return next
      })
      try {
        const res = await getSubagentTranscript(client, conversationId, agentId, { eventId: entryId })
        if (!mountedRef.current || activeKeyRef.current !== key) return
        const fullEntry = res.entries.find((item) => item.id === entryId) ?? res.entries[0]
        if (fullEntry) {
          setEntries((prev) =>
            prev.map((item) =>
              item.id === entryId
                ? {
                    ...item,
                    output_preview: fullEntry.output_preview,
                    input_preview: fullEntry.input_preview ?? item.input_preview,
                    error: fullEntry.error ?? item.error,
                    output_truncated: false,
                  }
                : item,
            ),
          )
          setExpandedToolIds((prev) => {
            const next = new Set(prev)
            next.add(entryId)
            return next
          })
          setCollapsedToolIds((prev) => {
            const next = new Set(prev)
            next.delete(entryId)
            return next
          })
        }
      } catch {
        if (mountedRef.current && activeKeyRef.current === key) {
          setFeedback({ text: 'Não foi possível carregar a saída completa.', isError: true })
        }
      } finally {
        if (mountedRef.current && activeKeyRef.current === key) {
          setFullOutputLoadingIds((prev) => {
            const next = new Set(prev)
            next.delete(entryId)
            return next
          })
        }
      }
    },
    [agentId, client, conversationId],
  )

  const handleManualRefresh = useCallback(async () => {
    if (refreshing) return
    setRefreshing(true)
    try {
      await pullIncremental()
      onDataChanged?.()
    } finally {
      if (mountedRef.current) setRefreshing(false)
    }
  }, [onDataChanged, pullIncremental, refreshing])

  const handleStop = useCallback(async () => {
    setActionBusy(true)
    setFeedback(null)
    try {
      await stopConversationAgent(client, conversationId, agentId)
      setFeedback({ text: 'Sinal de parada enviado ao subagente.' })
      onDataChanged?.()
      void pullIncremental()
    } catch {
      setFeedback({ text: 'Não foi possível parar o subagente.', isError: true })
    } finally {
      if (mountedRef.current) setActionBusy(false)
    }
  }, [agentId, client, conversationId, onDataChanged, pullIncremental])

  const handleResume = useCallback(async () => {
    setActionBusy(true)
    setFeedback(null)
    try {
      await resumeSubagent(client, conversationId, agentId)
      setFeedback({ text: 'Subagente retomado.' })
      onDataChanged?.()
      void pullIncremental()
    } catch {
      setFeedback({ text: 'Não foi possível retomar o subagente.', isError: true })
    } finally {
      if (mountedRef.current) setActionBusy(false)
    }
  }, [agentId, client, conversationId, onDataChanged, pullIncremental])

  const handleSendMessage = useCallback(
    async (event: FormEvent) => {
      event.preventDefault()
      const clean = messageInput.trim()
      if (!clean) return
      setActionBusy(true)
      setFeedback(null)
      try {
        await sendConversationAgentMessage(client, conversationId, agentId, clean)
        setMessageInput('')
        setFeedback({ text: 'Orientação enviada ao subagente.' })
        onMessagesChanged?.()
        onDataChanged?.()
        void pullIncremental()
      } catch {
        setFeedback({ text: 'Não foi possível enviar orientação ao subagente.', isError: true })
      } finally {
        if (mountedRef.current) setActionBusy(false)
      }
    },
    [agentId, client, conversationId, messageInput, onDataChanged, onMessagesChanged, pullIncremental],
  )

  const copyText = useCallback(async (text: string, key: string) => {
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(text)
      }
      setCopiedKey(key)
      window.setTimeout(() => {
        setCopiedKey((cur) => (cur === key ? null : cur))
      }, 1800)
    } catch {
      // Ignore clipboard failures in restricted environments.
    }
  }, [])

  const toggleToolOutput = useCallback((entryId: number, currentlyExpanded: boolean) => {
    if (currentlyExpanded) {
      setExpandedToolIds((prev) => {
        const next = new Set(prev)
        next.delete(entryId)
        return next
      })
      setCollapsedToolIds((prev) => {
        const next = new Set(prev)
        next.add(entryId)
        return next
      })
    } else {
      setCollapsedToolIds((prev) => {
        const next = new Set(prev)
        next.delete(entryId)
        return next
      })
      setExpandedToolIds((prev) => {
        const next = new Set(prev)
        next.add(entryId)
        return next
      })
    }
  }, [])

  const toggleThought = useCallback((entry: MergedTranscriptEntry) => {
    const keyId = entry._firstId ?? entry.id
    const ids = entry._mergedIds ?? [entry.id]
    setExpandedThoughtIds((prev) => {
      const next = new Set(prev)
      const isCurrentlyOpen = ids.some((id) => next.has(id))
      if (isCurrentlyOpen) {
        for (const id of ids) next.delete(id)
      } else {
        next.add(keyId)
      }
      return next
    })
  }, [])

  const hasResultToShow = Boolean(effectiveResultText)
  const shouldDisplayResultCard = showResultPanel || (!isActive && hasResultToShow)

  return (
    <div className="subagent-inspector" data-testid="subagent-inspector-modal">
      <div className="subagent-inspector__header">
        <div className="subagent-inspector__nav-row">
          <div className="subagent-inspector__nav-left">
            <button
              type="button"
              className="subagent-inspector__icon-btn"
              data-testid="agent-map-back"
              onClick={onBack}
            >
              ← Voltar para a árvore
            </button>
            <div className="subagent-inspector__identity">
              <span
                className={`subagent-inspector__dot subagent-inspector__dot--${healthInfo.tone}`}
                aria-hidden="true"
              />
              <span className="subagent-inspector__name" data-testid="inspector-agent-name">
                {effectiveName}
              </span>
              {effectiveSubagentType && effectiveSubagentType !== effectiveName && (
                <span className="subagent-inspector__type-pill">{effectiveSubagentType}</span>
              )}
              <span
                className={`subagent-inspector__health-badge is-${healthInfo.tone}`}
                data-testid="inspector-health-badge"
              >
                {healthInfo.label}
              </span>
            </div>
          </div>

          <div className="subagent-inspector__nav-actions">
            <button
              type="button"
              className="subagent-inspector__icon-btn"
              data-testid="inspector-refresh"
              aria-label="Atualizar atividade do subagente"
              title="Atualizar"
              onClick={() => void handleManualRefresh()}
              disabled={refreshing}
            >
              {refreshing ? '…' : '↻'}
            </button>
            <button
              type="button"
              className="subagent-inspector__icon-btn"
              data-testid="inspector-close"
              aria-label="Fechar inspetor e voltar ao chat"
              title="Fechar (Esc)"
              onClick={onClose}
            >
              ×
            </button>
          </div>
        </div>

        <div className="subagent-inspector__meta-bar">
          <div className="subagent-inspector__meta-items">
            <span className="subagent-inspector__meta-chip" title={effectiveModelId ?? 'modelo herdado'}>
              {shortModelLabel(effectiveModelId)}
            </span>
            <span className="subagent-inspector__meta-chip">
              {effectiveToolCalls} {effectiveToolCalls === 1 ? 'ação' : 'ações'}
            </span>
            {(effectiveInputTokens > 0 || effectiveOutputTokens > 0) && (
              <span className="subagent-inspector__meta-chip">
                {formatCompactTokens(effectiveInputTokens)} in · {formatCompactTokens(effectiveOutputTokens)} out
              </span>
            )}
            {isActive && effectiveCurrentTool && (
              <span className="subagent-inspector__current-tool" data-testid="inspector-current-tool">
                Rodando: {effectiveCurrentTool}
              </span>
            )}
          </div>

          <div className="subagent-inspector__control-btns">
            <button
              type="button"
              className={`subagent-inspector__btn${shouldDisplayResultCard ? ' is-active' : ''}`}
              data-testid="agent-map-detail-result"
              onClick={() => setShowResultPanel((prev) => !prev)}
            >
              Resposta
            </button>
            {isActive ? (
              <button
                type="button"
                className="subagent-inspector__btn subagent-inspector__btn--danger"
                data-testid="inspector-stop-btn"
                aria-label="Parar agente"
                disabled={actionBusy}
                onClick={() => void handleStop()}
              >
                Parar
              </button>
            ) : (
              <button
                type="button"
                className="subagent-inspector__btn subagent-inspector__btn--primary"
                data-testid="inspector-resume-btn"
                aria-label="Retomar agente"
                disabled={actionBusy}
                onClick={() => void handleResume()}
              >
                Retomar
              </button>
            )}
          </div>
        </div>
      </div>

      <div className="subagent-inspector__body">
        {effectivePrompt && (
          <section className="subagent-inspector__mission" aria-label="Missão do subagente">
            <div className="subagent-inspector__mission-head">
              <button
                type="button"
                className="subagent-inspector__mission-toggle"
                data-testid="inspector-mission-toggle"
                aria-expanded={promptExpanded}
                onClick={() => setPromptExpandedOverride(!promptExpanded)}
              >
                <span className="subagent-inspector__mission-label">
                  Missão / Prompt {promptExpanded ? '▾' : '▸'}
                </span>
                {!promptExpanded && (
                  <span className="subagent-inspector__mission-preview">{effectivePrompt}</span>
                )}
              </button>
              <button
                type="button"
                className="subagent-inspector__mini-btn"
                onClick={() => void copyText(effectivePrompt, 'prompt')}
              >
                {copiedKey === 'prompt' ? 'Copiado' : 'Copiar'}
              </button>
            </div>
            {promptExpanded && (
              <pre className="subagent-inspector__pre" data-testid="agent-map-prompt-body">
                {effectivePrompt}
              </pre>
            )}
          </section>
        )}

        <div
          className="subagent-inspector__stream"
          ref={streamRef}
          onScroll={handleStreamScroll}
          data-testid="inspector-stream"
        >
          {hasMore && oldestId !== null && (
            <div className="subagent-inspector__load-older-wrap">
              <button
                type="button"
                className="subagent-inspector__btn"
                data-testid="inspector-load-older"
                disabled={loadingOlder}
                onClick={() => void handleLoadOlder()}
              >
                {loadingOlder ? 'Carregando passos anteriores…' : 'Carregar passos anteriores'}
              </button>
            </div>
          )}

          {initialLoading ? (
            <p className="subagent-inspector__empty" data-testid="inspector-loading">
              Carregando atividade do subagente…
            </p>
          ) : entries.length > 0 ? (
            <div className="subagent-inspector__entries">
              {entries.map((entry) => {
                const clock = formatEntryClock(entry.created_at)

                if (entry.kind === 'thought') {
                  const thoughtKey = entry._firstId ?? entry.id
                  const isOpen = entry._mergedIds
                    ? entry._mergedIds.some((id) => expandedThoughtIds.has(id))
                    : expandedThoughtIds.has(entry.id)
                  const thoughtText = entry.output_preview || entry.title
                  return (
                    <div
                      key={thoughtKey}
                      className="subagent-inspector__thought"
                      data-testid={`inspector-entry-${entry.id}`}
                    >
                      <button
                        type="button"
                        className="subagent-inspector__thought-toggle"
                        aria-expanded={isOpen}
                        onClick={() => toggleThought(entry)}
                      >
                        <span>Pensamento {isOpen ? '▴' : '▾'}</span>
                        {clock && <span className="subagent-inspector__clock">{clock}</span>}
                      </button>
                      {isOpen && thoughtText && (
                        <pre className="subagent-inspector__thought-body">{thoughtText}</pre>
                      )}
                    </div>
                  )
                }

                if (entry.kind === 'alert') {
                  return (
                    <div
                      key={entry.id}
                      className="subagent-inspector__alert"
                      data-testid={`inspector-entry-${entry.id}`}
                      role="status"
                    >
                      <div className="subagent-inspector__entry-head">
                        <span className="subagent-inspector__alert-tag">Alerta do watchdog</span>
                        {clock && <span className="subagent-inspector__clock">{clock}</span>}
                      </div>
                      <p className="subagent-inspector__alert-text">
                        {entry.output_preview || entry.error || entry.title}
                      </p>
                    </div>
                  )
                }

                if (entry.kind === 'prompt') {
                  return (
                    <div
                      key={entry.id}
                      className="subagent-inspector__prompt-card"
                      data-testid={`inspector-entry-${entry.id}`}
                    >
                      <div className="subagent-inspector__entry-head">
                        <span className="subagent-inspector__prompt-tag">{entry.title || 'Orientação'}</span>
                        {clock && <span className="subagent-inspector__clock">{clock}</span>}
                      </div>
                      <pre className="subagent-inspector__pre">{entry.input_preview || entry.output_preview || entry.title}</pre>
                    </div>
                  )
                }

                if (entry.kind === 'text' || entry.kind === 'result') {
                  const bodyText = entry.output_preview || entry.title
                  return (
                    <div
                      key={entry._firstId ?? entry.id}
                      className={`subagent-inspector__text-card${entry.kind === 'result' ? ' is-result' : ''}`}
                      data-testid={`inspector-entry-${entry.id}`}
                    >
                      <div className="subagent-inspector__entry-head">
                        <span className="subagent-inspector__text-tag">
                          {entry.kind === 'result' ? 'Resultado' : effectiveName}
                        </span>
                        {clock && <span className="subagent-inspector__clock">{clock}</span>}
                      </div>
                      <div className="subagent-inspector__text-body">{bodyText}</div>
                    </div>
                  )
                }

                if (entry.kind === 'status') {
                  return (
                    <div
                      key={entry.id}
                      className="subagent-inspector__status-line"
                      data-testid={`inspector-entry-${entry.id}`}
                    >
                      <span className="subagent-inspector__status-dot" aria-hidden="true" />
                      <span className="subagent-inspector__status-text">
                        {entry.title || entry.output_preview || entry.event_type}
                      </span>
                      {clock && <span className="subagent-inspector__clock">{clock}</span>}
                    </div>
                  )
                }

                // kind === 'tool'
                const shell = isShellLikeTool(entry.tool_name, entry.title)
                const badge = toolStatusBadge(entry.status, entry.error)
                const durationLabel = formatDurationMs(entry.duration_ms)
                const outputText = entry.error || entry.output_preview || ''
                const collapseDefault = outputText ? shouldCollapseOutputByDefault(outputText) && !entry.error : true
                const outputExpanded = expandedToolIds.has(entry.id)
                  ? true
                  : collapsedToolIds.has(entry.id)
                    ? false
                    : !collapseDefault
                const fetchingFull = fullOutputLoadingIds.has(entry.id)

                return (
                  <div
                    key={entry.id}
                    className={`subagent-inspector__tool-card ${badge.cls}`}
                    data-testid={`inspector-entry-${entry.id}`}
                  >
                    <div className="subagent-inspector__tool-head">
                      <div className="subagent-inspector__tool-title-wrap">
                        <span className="subagent-inspector__tool-prefix" aria-hidden="true">
                          {shell ? '$' : '›'}
                        </span>
                        <span className="subagent-inspector__tool-name">
                          {entry.title || entry.tool_name || 'ferramenta'}
                        </span>
                      </div>
                      <div className="subagent-inspector__tool-meta">
                        {durationLabel && (
                          <span className="subagent-inspector__clock">{durationLabel}</span>
                        )}
                        <span className={`subagent-inspector__tool-status ${badge.cls}`}>
                          {badge.label}
                        </span>
                        {clock && <span className="subagent-inspector__clock">{clock}</span>}
                      </div>
                    </div>

                    {entry.input_preview && (
                      <div className="subagent-inspector__tool-input">{entry.input_preview}</div>
                    )}

                    {(outputText || entry.output_truncated) && (
                      <div className="subagent-inspector__tool-output-wrap">
                        <div className="subagent-inspector__tool-output-bar">
                          <button
                            type="button"
                            className="subagent-inspector__mini-btn"
                            onClick={() => toggleToolOutput(entry.id, outputExpanded)}
                          >
                            {outputExpanded ? 'Ocultar saída ▴' : 'Mostrar saída ▾'}
                          </button>
                          <div className="subagent-inspector__tool-output-actions">
                            {entry.output_truncated && (
                              <button
                                type="button"
                                className="subagent-inspector__mini-btn is-accent"
                                data-testid={`inspector-full-output-${entry.id}`}
                                disabled={fetchingFull}
                                onClick={() => void handleFetchFullOutput(entry.id)}
                              >
                                {fetchingFull ? 'Carregando…' : 'Ver saída inteira'}
                              </button>
                            )}
                            {outputText && (
                              <button
                                type="button"
                                className="subagent-inspector__mini-btn"
                                onClick={() => void copyText(outputText, `out-${entry.id}`)}
                              >
                                {copiedKey === `out-${entry.id}` ? 'Copiado' : 'Copiar'}
                              </button>
                            )}
                          </div>
                        </div>
                        {outputExpanded && outputText && (
                          <pre
                            className={`subagent-inspector__tool-output${entry.error ? ' is-error' : ''}`}
                            data-testid={`inspector-tool-output-${entry.id}`}
                          >
                            {outputText}
                          </pre>
                        )}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          ) : fallbackActivities.length > 0 ? (
            <ul className="subagent-inspector__fallback-list">
              {fallbackActivities.map((act, idx) => (
                <li key={act.eventId || `${act.cursor}-${idx}`} className="subagent-inspector__status-line">
                  <span className="subagent-inspector__status-dot" aria-hidden="true" />
                  <span className="subagent-inspector__status-text">
                    {act.toolName ? `${act.toolName}: ` : ''}
                    {act.summary}
                  </span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="subagent-inspector__empty">
              {isActive
                ? 'Aguardando os próximos passos do subagente…'
                : 'Nenhum evento detalhado registrado para este subagente.'}
            </p>
          )}

          {shouldDisplayResultCard && (
            <section
              className="subagent-inspector__result-box"
              data-testid="inspector-result-section"
              aria-label="Resposta final do subagente"
            >
              <div className="subagent-inspector__result-head">
                <span>
                  {effectiveOutputFile ? `Resposta final · ${effectiveOutputFile}` : 'Resposta final'}
                </span>
                {effectiveResultText && (
                  <button
                    type="button"
                    className="subagent-inspector__mini-btn"
                    onClick={() => void copyText(effectiveResultText, 'result')}
                  >
                    {copiedKey === 'result' ? 'Copiado' : 'Copiar'}
                  </button>
                )}
              </div>
              <pre className="subagent-inspector__pre" data-testid="agent-map-result-body">
                {effectiveResultText ||
                  (isActive
                    ? 'Subagente ainda em execução — a resposta aparecerá aqui ao concluir.'
                    : 'Nenhuma resposta final registrada.')}
              </pre>
            </section>
          )}
        </div>

        {hasUnseenNewEntries && (
          <div className="subagent-inspector__jump-bar">
            <button
              type="button"
              className="subagent-inspector__mini-btn is-accent"
              onClick={scrollToBottom}
            >
              ↓ Novas atividades
            </button>
          </div>
        )}
      </div>

      <div className="subagent-inspector__footer">
        <form className="subagent-inspector__msg-form" onSubmit={(e) => void handleSendMessage(e)}>
          <input
            type="text"
            className="subagent-inspector__msg-input"
            data-testid="inspector-message-input"
            placeholder="Enviar instrução ou orientação ao subagente…"
            value={messageInput}
            onChange={(e) => setMessageInput(e.target.value)}
            disabled={actionBusy}
          />
          <button
            type="submit"
            className="subagent-inspector__btn subagent-inspector__btn--primary"
            data-testid="inspector-message-submit"
            disabled={actionBusy || !messageInput.trim()}
          >
            Enviar
          </button>
        </form>
        {feedback && (
          <p
            className={`subagent-inspector__feedback${feedback.isError ? ' is-error' : ''}`}
            role="status"
            data-testid="inspector-feedback"
          >
            {feedback.text}
          </p>
        )}
      </div>
    </div>
  )
}
