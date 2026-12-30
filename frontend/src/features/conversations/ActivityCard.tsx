import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { parseServerTime } from '../../lib/serverTime'
import { useEffect, useId, useState } from 'react'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import { resumeConversationTurn } from '../../api/conversations'
import { notifyConversationsUpdated, updateSessionState } from '../sessions/sessionStore'
import { humanizeToolName } from '../../lib/toolHumanizer'
import type { ActivityGroup, ConversationActivityEvent } from './activityTypes'
import { activityStateLabel, formatActivityCount, formatElapsed, isFriendQueuedInputEvent, isWaitingModelEvent, splitActionSummary, toolBatchOverview, toolCalls } from './activitySummary'
import { AgentMessageBox } from './AgentMessageBox'
import { AgentProgressRow } from './AgentProgressRow'
import type { AgentMessagesState } from './agentMessages'
import type { AgentProgressData } from './agentTree'
import { classifyToolAnimationGroup } from './toolAnimationGroup'
import { StructuredDiffView, type WorkspaceFilePreviewHandler } from './WorkspaceFileCard'

type ActivityCardProps = {
  group: ActivityGroup
  conversationId?: string
  onPreview?: WorkspaceFilePreviewHandler
  client?: ApiClient
  onResumeTurn?: (conversationId: string, turnId: string) => Promise<unknown>
  agentMessages?: AgentMessagesState
  onAgentMessageSent?: (item: { controlId: string; agentId: string; message: string }) => void
  agentProgress?: AgentProgressData | null
  /** Inline subagent message boxes are hidden by default to keep chat clean (history lives in AgentMapPopover). */
  showInlineAgentMessages?: boolean
}

const GLYPHS: Record<string, string> = {
  filesystem: '◫',
  terminal: '›_',
  web: '◍',
  browser: '◉',
  memory: '◈',
  agent: '◇',
  artifact: '▣',
  media: '◈',
  lifecycle: '◦',
}

/**
 * One collapsed line of agent activity.
 *
 * Closed, it is a sentence a person can read at a glance. Open, it is the
 * technical record: every underlying event, its status and its identifiers. The
 * chat never shows the second form unless it is asked for.
 */
export function ActivityCard({ group, conversationId, onPreview, client, onResumeTurn, agentMessages, onAgentMessageSent, agentProgress, showInlineAgentMessages = false }: ActivityCardProps) {
  const [open, setOpen] = useState(false)
  const [resumeState, setResumeState] = useState<'idle' | 'working' | 'resumed' | 'failed'>('idle')
  const panelId = useId()
  const reduced = useReducedMotion()
  const firstTool = group.events.find((event) => event.kind === 'tool') ?? group.events[0]
  const latestEvent = group.events[group.events.length - 1] ?? group.events[0]
  const glyphKey =
    group.kind === 'tool'
      ? (firstTool.toolKind ?? 'lifecycle')
      : latestEvent?.type === 'process.exited'
        ? 'terminal'
        : group.kind
  const glyph = GLYPHS[glyphKey] ?? '◦'
  const running = group.state === 'waiting_tool' || group.state === 'working' || group.state === 'waiting_agent'
  const toolGroup = classifyToolAnimationGroup(firstTool?.toolName, glyphKey, latestEvent?.type)
  const failedCalls = group.events.filter(
    (event) => event.state === 'failed' && !isWaitingModelEvent(event),
  ).length
  const liveStreamEvent = running
    ? [...group.events].reverse().find((event) => Boolean(event.outputTail))
    : undefined

  const isTool = group.kind === 'tool'
  const elapsed = useElapsedSeconds(isTool && running, group.events[0]?.occurredAt)
  const payloadMessage = typeof latestEvent?.payload?.message === 'string' ? latestEvent.payload.message.trim() : ''
  const rawTitle = isTool && !running ? toolBatchOverview(group) : group.label
  const humanizedRawTitle =
    rawTitle && (/^mcp__[a-z0-9_-]+__[a-z0-9_-]+$/i.test(rawTitle.trim()) || /^[a-z]+_[a-z0-9_]+$/.test(rawTitle.trim()))
      ? humanizeToolName(rawTitle)
      : rawTitle
  const title =
    payloadMessage && (!humanizedRawTitle || humanizedRawTitle === 'Aguardando reconciliação de efeito externo')
      ? payloadMessage
      : payloadMessage && humanizedRawTitle === 'Falhou' && (latestEvent?.type === 'turn.failed' || latestEvent?.type === 'TURN_FAILED')
        ? `Falhou — ${payloadMessage}`
        : humanizedRawTitle
  const resumableTurnId = latestEvent?.turnId
  const isResumablePause = Boolean(
    !isTool &&
      conversationId &&
      resumableTurnId &&
      (latestEvent?.payload?.state === 'paused' ||
        latestEvent?.payload?.resumable === true ||
        latestEvent?.summary === 'Aguardando reconciliação de efeito externo' ||
        latestEvent?.errorCode === 'PROVIDER_STREAM_INTERRUPTED' ||
        latestEvent?.errorCode === 'EFFECT_RECONCILIATION_REQUIRED' ||
        latestEvent?.errorCode === 'CHECKPOINT_RESUME_REQUIRED'),
  )
  const handleResume = () => {
    if (!conversationId || !resumableTurnId || resumeState === 'working' || resumeState === 'resumed') return
    setResumeState('working')
    const runResume =
      onResumeTurn ??
      ((cid: string, tid: string) => resumeConversationTurn(client ?? createBrowserApiClient(), cid, tid))
    runResume(conversationId, resumableTurnId)
      .then(() => {
        setResumeState('resumed')
        updateSessionState(conversationId, 'queued')
        notifyConversationsUpdated()
      })
      .catch(() => setResumeState('failed'))
  }
  const isSubagentGroup = Boolean(
    group.agentId && group.events.some((event) => Boolean(event.parentAgentId)),
  )
  const subagentLiveMessages = isSubagentGroup ? agentMessages?.[group.agentId] : undefined
  const showSubagentMessageBox = Boolean(
    showInlineAgentMessages &&
      isSubagentGroup &&
      conversationId &&
      (running || (subagentLiveMessages && subagentLiveMessages.length > 0)),
  )
  const isFriendInjected = Boolean(latestEvent && isFriendQueuedInputEvent(latestEvent))
  const accessModeRaw = group.events
    .map((ev) => (typeof ev.payload?.access_mode === 'string' ? ev.payload.access_mode.trim().toLowerCase() : ''))
    .find((val) => val === 'prompt_only' || val === 'read_only')
  const accessModeBadge =
    accessModeRaw === 'prompt_only'
      ? 'Somente pergunta'
      : accessModeRaw === 'read_only'
        ? 'Somente leitura'
        : null
  const attachmentCount = group.events.reduce((acc, ev) => {
    const raw = ev.payload?.attachment_count
    return typeof raw === 'number' && Number.isFinite(raw) && raw > acc ? raw : acc
  }, 0)

  return (
    <motion.article
      className={`activity-card${isTool ? ' activity-card--tool' : ''}`}
      data-state={group.state}
      data-kind={group.kind}
      data-tool-group={toolGroup}
      data-event-type={latestEvent?.type}
      data-running={running ? 'true' : 'false'}
      // No layout animation: a stream of dozens of rows would re-measure and
      // tween every sibling on each new event, which both costs frames and lets
      // a screenshot or a fast reader catch two rows mid-flight on top of each
      // other. The entrance animation alone carries the arrival.
      initial={reduced ? false : { opacity: 0, y: 6 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.22, ease: [0.22, 0.61, 0.36, 1] }}
    >
      <button
        type="button"
        className="activity-card__trigger"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOpen((value) => !value)}
      >
        {isTool && running ? <ActivityDots /> : <span className={`activity-card__glyph${running ? ' is-running' : ''}`} aria-hidden="true">{glyph}</span>}
        <span className="activity-card__label">{title}</span>
        {/* A tool batch's title already states its own count ("executou 4
            comandos"); the artifact records folded into `group.count` would
            otherwise make a badge repeat, or overstate, that same number. */}
        {!isTool && group.count > 1 && <span className="activity-card__count">{formatActivityCount(group.count)}</span>}
        {failedCalls > 0 && <span className="activity-card__failure">{formatFailureCount(failedCalls)}</span>}
        {isFriendInjected && <span className="via-friend-badge" data-testid="via-friend-badge">via Friend</span>}
        {accessModeBadge && (
          <span className="activity-card__count" data-testid="activity-card-access-mode-badge">
            {accessModeBadge}
          </span>
        )}
        {attachmentCount > 0 && (
          <span className="activity-card__count" data-testid="activity-card-attachments-badge">
            {attachmentCount} {attachmentCount === 1 ? 'anexo' : 'anexos'}
          </span>
        )}
        {agentProgress?.stalled && <span className="agent-progress-row__badge agent-progress-row__badge--stalled" data-testid="activity-card-stalled-badge">travado</span>}
        {group.agentName && <span className="activity-card__agent">{group.agentName}</span>}
        {isTool && running && elapsed !== null && <span className="activity-card__elapsed">{formatElapsed(elapsed)}</span>}
        {!isTool && <span className="activity-card__state">{activityStateLabel(group.state)}</span>}
        <span className={`activity-card__chevron${open ? ' is-open' : ''}`} aria-hidden="true">{isTool ? '⌄' : '›'}</span>
      </button>
      {!open && liveStreamEvent?.outputTail && (
        <pre className="activity-detail__terminal-stream" aria-live="polite">{liveStreamEvent.outputTail}</pre>
      )}
      {isResumablePause && (
        <div className="activity-card__actions">
          <button
            type="button"
            className="activity-card__resume-button workspace-trust__action"
            onClick={handleResume}
            disabled={resumeState === 'working' || resumeState === 'resumed'}
          >
            {resumeState === 'working' ? 'Retomando...' : resumeState === 'resumed' ? 'Retomado' : 'Retomar'}
          </button>
          {resumeState === 'failed' && (
            <span role="alert" className="activity-card__resume-error workspace-trust__error">
              Não foi possível retomar o turno.
            </span>
          )}
        </div>
      )}
      {agentProgress && (
        <AgentProgressRow
          progress={agentProgress}
          conversationId={conversationId}
          client={client}
          compact
        />
      )}
      {showSubagentMessageBox && conversationId && (
        <AgentMessageBox
          conversationId={conversationId}
          agentId={group.agentId}
          agentName={group.agentName}
          running={running}
          client={client}
          liveMessages={subagentLiveMessages}
          onMessageSent={onAgentMessageSent}
          compact
        />
      )}
      <AnimatePresence initial={false}>
        {open && (
          <motion.div
            id={panelId}
            className="activity-card__details"
            role="region"
            aria-label={`Detalhes: ${group.label}`}
            initial={reduced ? false : { height: 0, opacity: 0 }}
            animate={{ height: 'auto', opacity: 1 }}
            exit={reduced ? { opacity: 0 } : { height: 0, opacity: 0 }}
            transition={{ duration: 0.2, ease: 'easeOut' }}
          >
            <ul className="activity-card__events">
              {(isTool ? toolCalls(group) : group.events).map((event) => (
                <ActivityDetailRow key={event.originEventId ?? event.eventId} event={event} conversationId={conversationId} onPreview={onPreview} folded={isTool ? artifactsFor(group, event) : []} />
              ))}
            </ul>
          </motion.div>
        )}
      </AnimatePresence>
    </motion.article>
  )
}

/** The `artifact.created` records that directly follow a call: files that call produced. */
function artifactsFor(group: ActivityGroup, call: ConversationActivityEvent): ConversationActivityEvent[] {
  const at = group.events.indexOf(call)
  const produced: ConversationActivityEvent[] = []
  for (let index = at + 1; index < group.events.length && group.events[index].kind === 'artifact'; index += 1) produced.push(group.events[index])
  return produced
}

/** Whole seconds since `startIso`, ticking once a second only while `active`. */
function useElapsedSeconds(active: boolean, startIso?: string): number | null {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!active) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [active])
  if (!startIso) return null
  const start = new Date(startIso).getTime()
  if (Number.isNaN(start)) return null
  return (now - start) / 1000
}

/** The four-dot mark that stands in for a spinner while a batch is running. */
function ActivityDots() {
  return (
    <span className="activity-dots" aria-hidden="true">
      <i /><i /><i /><i />
    </span>
  )
}

function formatFailureCount(count: number): string {
  return `${count} ${count === 1 ? 'falha' : 'falhas'}`
}

function ActivityDetailRow({ event, conversationId, onPreview, folded = [] }: { event: ConversationActivityEvent; conversationId?: string; onPreview?: WorkspaceFilePreviewHandler; folded?: ConversationActivityEvent[] }) {
  // A file this batch produced is still a file: previewing it from the
  // collapsed detail list is more useful than a plain, inert line of text.
  const previewable = event.kind === 'artifact' && event.path && conversationId && onPreview
  const { verb, target } = event.kind === 'tool' ? splitActionSummary(event.summary || event.type) : { verb: '', target: event.summary || event.type }
  const failed = event.state === 'failed'
  const summary = (
    <>
      {verb && <span className="activity-detail__verb">{verb} </span>}
      <span className="activity-detail__target">{target}</span>
    </>
  )
  const hasStats = event.addedLines !== undefined || event.removedLines !== undefined
  const hasPatch = Boolean(event.structuredPatch && event.structuredPatch.length > 0)
  const outputTail =
    event.outputTail ??
    (typeof event.payload?.output_tail === 'string' && event.payload.output_tail.trim()
      ? event.payload.output_tail
      : undefined)
  const logPath =
    event.type === 'process.exited'
      ? (event.path ?? (typeof event.payload?.log_path === 'string' ? event.payload.log_path : undefined))
      : undefined
  return (
    <>
      <li className="activity-detail" data-state={event.state}>
        <div className="activity-detail__line">
          {previewable ? (
            <button
              type="button"
              className="activity-detail__summary activity-detail__link"
              onClick={() => onPreview({ conversationId, path: event.path as string })}
            >
              {event.summary || event.type}
            </button>
          ) : (
            <span className="activity-detail__summary">{summary}</span>
          )}
          {failed && <span className="activity-detail__badge">Falhou</span>}
          {event.state === 'waiting_tool' && <span className="activity-detail__badge is-running">Em execução</span>}
        </div>
        <span className="activity-detail__meta">
          {event.toolName && <code>{event.toolName}</code>}
          {logPath && <code>{logPath}</code>}
          {event.label && event.label !== event.summary && <span className="activity-detail__label">{event.label}</span>}
          {hasStats && (
            <span className="activity-detail__diff-stats" aria-label={`Diff +${event.addedLines ?? 0} -${event.removedLines ?? 0}`}>
              <span className="workspace-diff__stat-add">+{event.addedLines ?? 0}</span>
              {' '}
              <span className="workspace-diff__stat-del">-{event.removedLines ?? 0}</span>
            </span>
          )}
          {event.errorCode && <span className="activity-detail__error">{event.errorCode}</span>}
          {event.occurredAt && <time dateTime={event.occurredAt}>{formatTime(event.occurredAt)}</time>}
        </span>
        {event.content && <p className="activity-detail__content">{event.content}</p>}
        {outputTail && (
          <pre className="activity-detail__terminal-stream" aria-live="polite">{outputTail}</pre>
        )}
        {hasPatch && event.structuredPatch && (
          <div className="activity-detail__diff">
            <StructuredDiffView hunks={event.structuredPatch} mode="unified" />
          </div>
        )}
      </li>
      {folded.map((file) => (
        <ActivityDetailRow key={file.eventId} event={file} conversationId={conversationId} onPreview={onPreview} />
      ))}
    </>
  )
}

export function formatTime(value: string): string {
  const parsed = new Date(parseServerTime(value))
  if (Number.isNaN(parsed.getTime())) return ''
  return parsed.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}
