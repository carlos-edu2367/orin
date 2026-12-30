import { useEffect, useMemo, useState } from 'react'
import type { Conversation, ConversationTurn, SubagentDisplayMode } from '../../api/conversations'
import type { AgentActivityMode } from './AgentPulse'
import type { ConversationActivityEvent } from './activityTypes'
import { isMainAgentId, useRunningSubagents, useSubagentHealth } from './liveSubagentsStore'
import './ChatLiveStatusBar.css'

export type ChatLiveStatusTone =
  | 'idle'
  | 'running'
  | 'waiting-background'
  | 'stopping'
  | 'waiting'
  | 'error'
  | 'cancelled'

export type ChatLiveStatusBarProps = {
  conversationId: string
  conversation: Conversation | null
  activeTurn: ConversationTurn | null
  running: boolean
  stopping: boolean
  waitingUser?: boolean
  pendingApprovalCount?: number
  mode: AgentActivityMode
  events: readonly ConversationActivityEvent[]
  connection?: 'live' | 'degraded' | 'offline' | string
  detail?: string | null
  /** Optional explicit override (primarily for tests or external orchestration). */
  runningSubagentCount?: number
  subagentDisplayMode?: SubagentDisplayMode
  stalledSubagentCount?: number
  failedSubagentCount?: number
  hasActiveBackgroundWait?: boolean
  onReleaseToBackground?: () => void | Promise<void>
  releasingToBackground?: boolean
  onOpenAgentMap?: () => void
}

export function formatLiveDuration(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  const rs = s % 60
  if (m < 60) return `${m}m ${String(rs).padStart(2, '0')}s`
  const h = Math.floor(m / 60)
  const rm = m % 60
  return `${h}h ${String(rm).padStart(2, '0')}m`
}

function phaseLabelForMode(mode: AgentActivityMode): string {
  switch (mode) {
    case 'thinking':
      return 'Pensando'
    case 'responding':
      return 'Respondendo'
    case 'planning':
      return 'Planejando'
    case 'reading':
      return 'Lendo arquivos'
    case 'writing':
      return 'Editando arquivos'
    case 'terminal':
      return 'Executando comando'
    case 'browsing':
      return 'Consultando a web'
    case 'remembering':
      return 'Atualizando memória'
    case 'compacting':
      return 'Compactando contexto'
    case 'waiting_agent':
      return 'Aguardando subagentes'
    default:
      return 'Trabalhando'
  }
}

function formatErrorCodeFallback(code: string): string {
  const normalized = code.trim().toUpperCase()
  if (normalized === 'EFFECT_RECONCILIATION_REQUIRED') {
    return 'Reconciliação de efeito externo necessária — revise e clique em Retomar'
  }
  if (normalized === 'CHECKPOINT_RESUME_REQUIRED') {
    return 'Checkpoint interrompido — clique em Retomar para continuar'
  }
  if (normalized === 'PROVIDER_STREAM_INTERRUPTED') {
    return 'Conexão com o modelo interrompida antes de concluir'
  }
  return code
}

function isMainAgentEvent(ev: ConversationActivityEvent): boolean {
  if (ev.parentAgentId) return false
  if (typeof ev.payload?.parent_agent_id === 'string' && ev.payload.parent_agent_id.trim()) {
    return false
  }
  if (ev.type === 'agent.progress' || ev.type === 'agent.stalled') return false
  return isMainAgentId(ev.agentId)
}

function resolveTerminalErrorReason(
  events: readonly ConversationActivityEvent[],
  targetTurnId: string | undefined,
): string {
  for (let idx = events.length - 1; idx >= 0; idx -= 1) {
    const ev = events[idx]
    if (targetTurnId && ev.turnId && ev.turnId !== targetTurnId) continue
    const isTerminalErrorEvent =
      ev.type === 'turn.failed' ||
      ev.type === 'TURN_FAILED' ||
      ev.type === 'turn.reconciliation_required' ||
      ev.type === 'turn.paused' ||
      ev.type === 'code_mode.blocked' ||
      ev.errorCode === 'EFFECT_RECONCILIATION_REQUIRED' ||
      ev.errorCode === 'CHECKPOINT_RESUME_REQUIRED' ||
      ev.errorCode === 'PROVIDER_STREAM_INTERRUPTED'

    if (!isTerminalErrorEvent) continue

    const payloadMsg = typeof ev.payload?.message === 'string' ? ev.payload.message.trim() : ''
    const summary = typeof ev.summary === 'string' ? ev.summary.trim() : ''
    const code =
      (typeof ev.errorCode === 'string' && ev.errorCode.trim()) ||
      (typeof ev.payload?.code === 'string' && ev.payload.code.trim()) ||
      (typeof ev.payload?.error_code === 'string' && ev.payload.error_code.trim()) ||
      ''
    const cleanSummary = summary && summary !== 'Falhou' ? summary : ''
    const reason = payloadMsg || cleanSummary || (code ? formatErrorCodeFallback(code) : '')
    if (reason) return reason
  }
  return ''
}

type BackgroundWaitInfo = {
  kind: 'process' | 'subagent'
  target: string
}

function stripWaitingPrefix(text: string): string {
  return text
    .trim()
    .replace(/^Aguardando\s+/i, '')
    .replace(/\s*\(\d+\s*min\)\s*$/i, '')
    .trim()
}

function isProcessTargetName(name: string): boolean {
  const normalized = name.trim().toLowerCase()
  return /^(?:o\s+)?processo\b/.test(normalized) || /\bpid\b/.test(normalized)
}

function detectBackgroundWait(
  events: readonly ConversationActivityEvent[],
  activeTurnId: string | undefined,
): BackgroundWaitInfo | null {
  for (let idx = events.length - 1; idx >= 0; idx -= 1) {
    const ev = events[idx]
    if (!isMainAgentEvent(ev)) continue
    if (activeTurnId && ev.turnId && ev.turnId !== activeTurnId) continue
    if (ev.type?.startsWith('context.') || ev.type?.startsWith('CONTEXT_')) continue
    if (ev.type === 'process.exited') continue
    if (ev.type === 'agent.progress') continue

    const isWaitingLifecycle =
      ev.waitingSubagents === true ||
      ev.payload?.waiting_subagents === true ||
      ev.payload?.state === 'waiting_subagents' ||
      ev.phase === 'waiting_subagents' ||
      ev.payload?.phase === 'waiting_subagents' ||
      ev.type === 'waiting_subagents'

    if (isWaitingLifecycle) {
      const rawAgents = (
        ev.waitingAgents ??
        (Array.isArray(ev.payload?.agents)
          ? ev.payload.agents.filter((a): a is string => typeof a === 'string' && a.trim().length > 0)
          : [])
      )
        .map((a) => a.trim())
        .filter(Boolean)

      const summaryRaw = typeof ev.summary === 'string' ? ev.summary.trim() : ''
      const fromSummary = /^Aguardando\s+/i.test(summaryRaw) ? stripWaitingPrefix(summaryRaw) : ''
      const target = rawAgents.length > 0 ? rawAgents.join(', ') : fromSummary

      const looksLikeProcess =
        rawAgents.length > 0
          ? rawAgents.every((a) => isProcessTargetName(a))
          : Boolean(target && isProcessTargetName(target))

      const kind: 'process' | 'subagent' = looksLikeProcess ? 'process' : 'subagent'
      const cleanTarget =
        (target ? target.replace(/^o\s+(processo\b)/i, '$1') : '') ||
        (kind === 'process' ? 'processo em segundo plano' : 'subagentes')
      return { kind, target: cleanTarget }
    }

    const toolName = String(ev.toolName ?? ev.tool ?? '').trim().toLowerCase()
    const isActiveToolEvent =
      ev.type === 'tool.started' ||
      ev.type === 'tool.progressed' ||
      (ev.kind === 'tool' &&
        (ev.state === 'working' || ev.state === 'waiting_tool' || ev.state === 'waiting_agent'))

    if (isActiveToolEvent && (toolName === 'read_process_output' || toolName === 'check_subagent')) {
      const summaryRaw = typeof ev.summary === 'string' ? ev.summary.trim() : ''
      const descRaw = typeof ev.description === 'string' ? ev.description.trim() : ''

      if (toolName === 'read_process_output') {
        const isWaitingProcess =
          ev.type === 'tool.progressed' ||
          /^Aguardando\b/i.test(summaryRaw) ||
          /^Aguardando\b/i.test(descRaw) ||
          ev.payload?.block === true ||
          ev.state === 'waiting_tool' ||
          ev.state === 'working'

        if (isWaitingProcess) {
          const fromSummary = /^Aguardando\s+/i.test(summaryRaw) ? stripWaitingPrefix(summaryRaw) : ''
          const fromDesc = /^Aguardando\s+/i.test(descRaw) ? stripWaitingPrefix(descRaw) : descRaw
          const pidVal =
            typeof ev.pid === 'number' && Number.isFinite(ev.pid)
              ? ev.pid
              : typeof ev.payload?.pid === 'number' && Number.isFinite(ev.payload.pid)
                ? ev.payload.pid
                : null
          const rawTarget =
            fromSummary ||
            fromDesc ||
            (pidVal !== null ? `processo ${pidVal}` : '') ||
            summaryRaw ||
            'processo em segundo plano'
          const cleanTarget = rawTarget.replace(/^o\s+(processo\b)/i, '$1')
          return { kind: 'process', target: cleanTarget }
        }
      }

      if (toolName === 'check_subagent') {
        const rawAgents = (
          ev.waitingAgents ??
          (Array.isArray(ev.payload?.agents)
            ? ev.payload.agents.filter((a): a is string => typeof a === 'string' && a.trim().length > 0)
            : Array.isArray(ev.payload?.agent_ids)
              ? ev.payload.agent_ids.filter((a): a is string => typeof a === 'string' && a.trim().length > 0)
              : typeof ev.payload?.agent_id === 'string' && ev.payload.agent_id.trim()
                ? [ev.payload.agent_id.trim()]
                : [])
        )
          .map((a) => a.trim())
          .filter(Boolean)

        const fromSummary = /^Aguardando\s+/i.test(summaryRaw) ? stripWaitingPrefix(summaryRaw) : ''
        const fromDesc = /^Aguardando\s+/i.test(descRaw) ? stripWaitingPrefix(descRaw) : descRaw
        const target =
          rawAgents.length > 0
            ? rawAgents.join(', ')
            : fromSummary || fromDesc || summaryRaw || 'subagentes'
        return { kind: 'subagent', target }
      }
    }

    // Any other root event means the main agent is actively working rather than passively waiting.
    break
  }
  return null
}

function userTurnSubtitle(subCount: number, pendingApprovalCount: number): string {
  if (pendingApprovalCount > 0) {
    return 'Aguardando sua aprovação · confirme a solicitação acima para continuar'
  }
  if (subCount > 0) {
    return `${subCount} ${subCount === 1 ? 'subagente trabalhando' : 'subagentes trabalhando'} por baixo, pode falar comigo`
  }
  return 'Aguardando sua resposta'
}

export function ChatLiveStatusBar({
  conversationId,
  conversation,
  activeTurn,
  running,
  stopping,
  waitingUser = false,
  pendingApprovalCount = 0,
  mode,
  events,
  connection,
  detail,
  runningSubagentCount,
  subagentDisplayMode = 'background',
  stalledSubagentCount,
  failedSubagentCount,
  hasActiveBackgroundWait = false,
  onReleaseToBackground,
  releasingToBackground = false,
  onOpenAgentMap,
}: ChatLiveStatusBarProps) {
  const storeRunningSubagents = useRunningSubagents(conversationId, runningSubagentCount === undefined)
  const storeSubagentHealth = useSubagentHealth(
    conversationId,
    stalledSubagentCount === undefined || failedSubagentCount === undefined,
  )
  const subCount = runningSubagentCount ?? storeRunningSubagents.size
  const effectiveStalled = stalledSubagentCount ?? storeSubagentHealth.stalledIds.size
  const effectiveFailed = failedSubagentCount ?? storeSubagentHealth.failedIds.size

  const mainEvents = useMemo(() => events.filter(isMainAgentEvent), [events])

  const currentTurnId = activeTurn?.turn_id ?? null
  const isActiveClock = running || stopping
  const [runSession, setRunSession] = useState<{
    active: boolean
    turnId: string | null
    seq: number
  }>(() => ({
    active: isActiveClock,
    turnId: currentTurnId,
    seq: isActiveClock ? 1 : 0,
  }))
  if (
    isActiveClock !== runSession.active ||
    (isActiveClock && currentTurnId !== runSession.turnId)
  ) {
    setRunSession({
      active: isActiveClock,
      turnId: currentTurnId,
      seq: isActiveClock ? runSession.seq + 1 : runSession.seq,
    })
  }
  const activeSessionKey = runSession.active
    ? `${runSession.seq}:${runSession.turnId ?? ''}`
    : null

  const [clock, setClock] = useState<{
    sessionKey: string | null
    startedAtMs: number
    nowMs: number
  }>(() => {
    const now = Date.now()
    return {
      sessionKey: activeSessionKey,
      startedAtMs: now,
      nowMs: now,
    }
  })

  useEffect(() => {
    if (!activeSessionKey) return
    const enteredAtMs = Date.now()
    let cancelled = false
    const syncNow = () => {
      if (cancelled) return
      const now = Date.now()
      setClock((prev) =>
        prev.sessionKey === activeSessionKey
          ? { ...prev, nowMs: now }
          : { sessionKey: activeSessionKey, startedAtMs: enteredAtMs, nowMs: now },
      )
    }
    const immediate = window.setTimeout(syncNow, 0)
    const timer = window.setInterval(syncNow, 1000)
    return () => {
      cancelled = true
      window.clearTimeout(immediate)
      window.clearInterval(timer)
    }
  }, [activeSessionKey])

  const isClockSynced = activeSessionKey !== null && clock.sessionKey === activeSessionKey
  const nowMs = clock.nowMs
  const fallbackStartMs = isClockSynced ? clock.startedAtMs : null

  const derived = useMemo(() => {
    if (!conversation) return null

    const turns = conversation.turns ?? []
    const latestTurn = turns.length > 0 ? turns[turns.length - 1] : null
    const convState = String(conversation.state ?? '').trim().toLowerCase()
    const latestState = String(latestTurn?.state ?? '').trim().toLowerCase()
    const isLatestCompleted =
      latestState === 'completed' || latestState === 'completed_with_caveats'
    const isConvCompleted =
      convState === 'completed' || convState === 'completed_with_caveats'

    let tone: ChatLiveStatusTone = 'idle'
    let title = 'Pronto'
    let subtitle = 'Aguardando sua mensagem'
    let elapsedText = ''

    const hasExplicitReconciliation = mainEvents.some(
      (ev) =>
        (!latestTurn?.turn_id || !ev.turnId || ev.turnId === latestTurn.turn_id) &&
        (ev.errorCode === 'EFFECT_RECONCILIATION_REQUIRED' ||
          ev.type === 'turn.reconciliation_required'),
    )

    let showReleaseToBackground = false

    if (stopping) {
      tone = 'stopping'
      title = 'Parando execução…'
      subtitle = 'Encerrando turno atual'
    } else if (running) {
      let startMs = activeTurn?.started_at ? Date.parse(activeTurn.started_at) : Number.NaN
      if (!Number.isFinite(startMs) && activeTurn?.turn_id) {
        const firstEv = mainEvents.find((ev) => ev.turnId === activeTurn.turn_id && Boolean(ev.occurredAt))
        if (firstEv?.occurredAt) startMs = Date.parse(firstEv.occurredAt)
      }
      if (!Number.isFinite(startMs)) startMs = fallbackStartMs ?? nowMs
      elapsedText = formatLiveDuration((nowMs - startMs) / 1000)

      const bgWait = detectBackgroundWait(mainEvents, activeTurn?.turn_id)
      const isWaitingForSubagents =
        bgWait?.kind === 'subagent' || mode === 'waiting_agent' || hasActiveBackgroundWait
      showReleaseToBackground = Boolean(isWaitingForSubagents && onReleaseToBackground)

      if (bgWait) {
        tone = 'waiting-background'
        title = bgWait.kind === 'process' ? 'Esperando um processo' : 'Esperando subagentes'
        subtitle = `${bgWait.target.slice(0, 88)} · não precisa responder`
      } else if (hasActiveBackgroundWait) {
        tone = 'waiting-background'
        title = 'Esperando subagentes'
        subtitle = 'subagentes · não precisa responder'
      } else {
        tone = 'running'
        title = phaseLabelForMode(mode)

        let lastEvMs = Number.NaN
        for (let idx = mainEvents.length - 1; idx >= 0; idx -= 1) {
          const ev = mainEvents[idx]
          if (activeTurn?.turn_id && ev?.turnId && ev.turnId !== activeTurn.turn_id) continue
          const occurredAt = ev?.occurredAt
          if (occurredAt) {
            const parsed = Date.parse(occurredAt)
            if (Number.isFinite(parsed)) {
              lastEvMs = parsed
              break
            }
          }
        }
        const silentSec =
          isClockSynced && Number.isFinite(lastEvMs)
            ? Math.max(0, Math.floor((nowMs - lastEvMs) / 1000))
            : 0

        if (detail && detail.trim()) {
          subtitle = detail.trim()
        } else {
          let latestTool: ConversationActivityEvent | null = null
          for (let idx = mainEvents.length - 1; idx >= 0; idx -= 1) {
            const ev = mainEvents[idx]
            if (activeTurn?.turn_id && ev.turnId && ev.turnId !== activeTurn.turn_id) continue
            if (
              ev.type?.startsWith('context.') ||
              ev.type?.startsWith('agent.') ||
              ev.kind === 'message' ||
              ev.kind === 'agent' ||
              ev.type === 'process.exited'
            ) {
              continue
            }
            if (ev.kind === 'tool' || ev.type === 'tool.started' || ev.type === 'tool.progressed') {
              latestTool = ev
              break
            }
          }
          if (
            latestTool &&
            (latestTool.state === 'working' ||
              latestTool.state === 'waiting_tool' ||
              latestTool.type === 'tool.started' ||
              latestTool.type === 'tool.progressed')
          ) {
            const raw = (
              latestTool.description ||
              latestTool.summary ||
              latestTool.label ||
              latestTool.toolName ||
              ''
            ).trim()
            subtitle = raw ? raw.slice(0, 88) : 'Executando ferramenta…'
          } else if (subCount > 0) {
            subtitle = `${subCount} ${subCount === 1 ? 'subagente trabalhando' : 'subagentes trabalhando'}`
          } else if (silentSec >= 20) {
            subtitle = `Aguardando resposta do modelo (${formatLiveDuration(silentSec)})`
          } else {
            subtitle = 'Em andamento'
          }
        }
      }
    } else if (
      waitingUser ||
      pendingApprovalCount > 0 ||
      latestState === 'waiting_user' ||
      convState === 'waiting_user'
    ) {
      tone = 'waiting'
      title = 'Sua vez'
      subtitle = userTurnSubtitle(subCount, pendingApprovalCount)
    } else if (
      latestState === 'failed' ||
      latestState === 'paused' ||
      convState === 'failed' ||
      convState === 'paused' ||
      (hasExplicitReconciliation && !isLatestCompleted)
    ) {
      tone = 'error'
      const isPaused = latestState === 'paused' || convState === 'paused' || hasExplicitReconciliation
      title = isPaused ? 'Execução pausada' : 'Parou com erro'
      const reason = resolveTerminalErrorReason(mainEvents, latestTurn?.turn_id)
      subtitle =
        reason ||
        (isPaused
          ? 'Interrompido antes de concluir — clique em Retomar para continuar'
          : 'O turno terminou com erro')
    } else if (
      latestState === 'cancelled' ||
      latestState === 'canceled' ||
      convState === 'cancelled' ||
      convState === 'canceled'
    ) {
      tone = 'cancelled'
      title = 'Execução interrompida'
      subtitle = 'Envie uma mensagem para continuar'
    } else if (isLatestCompleted || (latestTurn !== null && isConvCompleted)) {
      tone = 'waiting'
      title = 'Sua vez'
      subtitle = userTurnSubtitle(subCount, 0)
    }

    return { tone, title, subtitle, elapsedText, showReleaseToBackground }
  }, [activeTurn, conversation, detail, fallbackStartMs, hasActiveBackgroundWait, isClockSynced, mainEvents, mode, nowMs, onReleaseToBackground, pendingApprovalCount, running, stopping, subCount, waitingUser])

  if (!derived) return null

  const { tone, title, subtitle, elapsedText, showReleaseToBackground } = derived
  const isMainFinished = !running && !stopping
  const subagentChipLabel = isMainFinished
    ? subagentDisplayMode === 'inline'
      ? `${subCount} ${subCount === 1 ? 'subagente' : 'subagentes'}`
      : `${subCount} em 2º plano`
    : `${subCount} ${subCount === 1 ? 'subagente' : 'subagentes'}`

  return (
    <div
      className={`chat-live-status is-${tone}`}
      data-testid="chat-live-status-bar"
      data-status-tone={tone}
      role="status"
      aria-live="polite"
      aria-label="Status da execução"
    >
      <div className="chat-live-status__left">
        <span className="chat-live-status__dot" aria-hidden="true" />
        <span className="chat-live-status__title" data-testid="chat-live-status-title">
          {title}
        </span>
        {subtitle && (
          <>
            <span className="chat-live-status__sep" aria-hidden="true">
              ·
            </span>
            <span
              className="chat-live-status__detail"
              data-testid="chat-live-status-detail"
              title={subtitle}
            >
              {subtitle}
            </span>
          </>
        )}
      </div>
      <div className="chat-live-status__right">
        {showReleaseToBackground && (
          <button
            type="button"
            className="chat-live-status__action-btn"
            data-testid="release-to-background-btn"
            disabled={releasingToBackground}
            onClick={() => void onReleaseToBackground?.()}
            title="Liberar o chat agora e deixar os subagentes rodando em segundo plano"
          >
            {releasingToBackground ? 'Movendo…' : 'Jogar pro 2º plano'}
          </button>
        )}
        {connection === 'degraded' && (
          <span className="chat-live-status__chip is-warn" data-testid="chat-live-status-reconnecting">
            Reconectando…
          </span>
        )}
        {effectiveStalled > 0 && (
          <button
            type="button"
            className="chat-live-status__chip is-stalled"
            data-testid="chat-live-status-stalled"
            onClick={onOpenAgentMap}
            title="Subagente sem atividade — clique para abrir o Mapa de Agentes"
          >
            <span aria-hidden="true">⚠</span>
            <span>{effectiveStalled} sem atividade</span>
          </button>
        )}
        {effectiveFailed > 0 && (
          <button
            type="button"
            className="chat-live-status__chip is-failed"
            data-testid="chat-live-status-failed"
            onClick={onOpenAgentMap}
            title="Subagente com falha — clique para abrir o Mapa de Agentes"
          >
            <span aria-hidden="true">⚠</span>
            <span>
              {effectiveFailed} {effectiveFailed === 1 ? 'falhou' : 'falharam'}
            </span>
          </button>
        )}
        {subCount > 0 && (
          <button
            type="button"
            className="chat-live-status__chip is-subagents"
            data-testid="chat-live-status-subagents"
            onClick={onOpenAgentMap}
            title="Abrir Mapa de Agentes (Alt+Shift+A)"
          >
            <span className="chat-live-status__chip-dot" aria-hidden="true" />
            <span>{subagentChipLabel}</span>
          </button>
        )}
        {elapsedText && (
          <span className="chat-live-status__clock" data-testid="chat-live-status-clock">
            {elapsedText}
          </span>
        )}
      </div>
    </div>
  )
}
