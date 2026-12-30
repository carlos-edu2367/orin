import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { memo, type ReactNode } from 'react'
import { ORIN_EASE_SNAPPY } from '../../styles/motion'
import type { ApiClient } from '../../api/client'
import type { CodePermissionMode } from '../../api/codeMode'
import type { ConversationMessage, ConversationMode, SubagentDisplayMode } from '../../api/conversations'
import type { ProviderModel, ProviderName } from '../../api/providers'
import type { PulseMascotFamily } from '../../api/pulses'
import { OrinMascot } from '../../components/OrinMascot'
import type { PulseAvatarPreset } from '../../components/PulseAvatar'
import { useI18n } from '../../i18n'
import type { ConversationActivityEvent, ToolPermissionDecision } from './activityTypes'
import type { AgentMessagesState } from './agentMessages'
import type { AgentProgressMap } from './agentTree'
import type { CodeSessionProposalDecision } from './CodeSessionProposalCard'
import type { FriendDeliveryItem } from './FriendDeliveryCard'
import type { MergeResolveDetails } from './MergeConflictCard'
import { MarkdownMessage } from './MarkdownMessage'
import { MessageAttachments } from './MessageAttachments'
import { MessageCommandChip } from './MessageCommandChip'
import { PulseProactiveMessageExtras } from './PulseProactiveMessageExtras'
import {
  isInternalSystemMessage,
  parseSubagentSystemNotification,
  type SubagentNotificationItem,
} from './internalMessages'
import { TurnTimeline } from './TurnTimeline'
import type { TurnTimelineItem } from './turnTimelineFold'
import type { UserQuestionAnswer } from './UserQuestionCard'
import type { WorkspaceFilePreviewHandler } from './WorkspaceFileCard'

export function placeholderForMessage(message: ConversationMessage): string {
  if (message.role === 'user') return 'Mensagem enviada.'
  switch (message.status) {
    case 'queued':
      return 'Na fila…'
    case 'streaming':
      return 'Trabalhando…'
    case 'failed':
      return 'Não foi possível concluir esta resposta.'
    case 'cancelled':
      return 'Execução cancelada por você.'
    default:
      return 'Sem texto nesta resposta.'
  }
}

export type ChatMessageRowProps = {
  item: ConversationMessage
  timeline?: TurnTimelineItem[]
  conversationId: string
  client: ApiClient
  userInitial: string
  animateEntrance: boolean
  isEarliestPartialTurn: boolean
  loadingOlderActivities: boolean
  onLoadOlderActivities: () => void
  conversationMode: ConversationMode
  codePermissionMode: CodePermissionMode
  defaultProvider?: ProviderName
  defaultModelId?: string
  models?: Partial<Record<ProviderName, ProviderModel[]>>
  isTurnFinished: boolean
  /** A queued turn behind a live turn that still waits for the answer to its question. */
  queuedBehindQuestion?: boolean
  turnStartedAt: string | null
  turnFinishedAt: string | null
  turnWorkDurationLabel: string | null
  openQuestionTurnIds: ReadonlySet<string>
  isCopied: boolean
  retryContent?: string
  retryDisabled: boolean
  onCopy: (messageId: string, content: string) => void
  onRetry: (content: string) => void
  onPreview: WorkspaceFilePreviewHandler
  onOpenRewindTurn: (turnId: string) => void
  onAnswer: (event: ConversationActivityEvent, answers: UserQuestionAnswer[]) => Promise<void>
  onMcpApprove: (event: ConversationActivityEvent, secrets: Record<string, string>) => Promise<void>
  onMcpDecline: (event: ConversationActivityEvent) => Promise<void>
  onPluginApprove: (event: ConversationActivityEvent) => Promise<void>
  onPluginDecline: (event: ConversationActivityEvent) => Promise<void>
  onToolPermission: (event: ConversationActivityEvent, decision: ToolPermissionDecision) => Promise<void>
  onCodeSessionAccept: (event: ConversationActivityEvent, decision: CodeSessionProposalDecision) => Promise<void>
  onCodeSessionDecline: (event: ConversationActivityEvent) => Promise<void>
  onApprovePlanAcceptEdits?: (event: ConversationActivityEvent) => void | Promise<void>
  onApprovePlanAskPermissions?: (event: ConversationActivityEvent) => void | Promise<void>
  onRequestPlanChanges?: (feedback: string, event: ConversationActivityEvent) => void | Promise<void>
  agentMessages?: AgentMessagesState
  onAgentMessageSent?: (item: { controlId: string; agentId: string; message: string }) => void
  agentProgress?: AgentProgressMap
  onOpenWorktree?: (worktreePath: string, agentId: string) => void
  onAskAgentToResolveMerge?: (prompt: string, details: MergeResolveDetails) => void | Promise<void>
  friendDeliveries?: Record<string, FriendDeliveryItem>
  onOpenTargetConversation?: (conversationId: string) => void
  onRetryMcpTool?: (payload: { turnId: string; serverId: string; displayName: string }) => void | Promise<void>
  onOpenBrowserTab?: () => void
  browserHumanHandoffEnabled?: boolean
  isScheduled?: boolean
  isPulseMode?: boolean
  pulseId?: string | null
  onProactiveActionResolved?: () => void
  hideWorkDuration?: boolean
  subagentDisplayMode?: SubagentDisplayMode
  onInspectSubagent?: (agentId: string) => void
  pulseAvatar?: {
    family: PulseMascotFamily
    preset: PulseAvatarPreset
    mascotConfig?: Record<string, unknown> | null
    displayName: string
  }
}

export const ChatMessageRow = memo(function ChatMessageRow({
  item,
  timeline,
  conversationId,
  client,
  userInitial,
  animateEntrance,
  isEarliestPartialTurn,
  loadingOlderActivities,
  onLoadOlderActivities,
  conversationMode,
  codePermissionMode,
  defaultProvider,
  defaultModelId,
  models,
  isTurnFinished,
  queuedBehindQuestion = false,
  turnStartedAt,
  turnFinishedAt,
  turnWorkDurationLabel,
  openQuestionTurnIds,
  isCopied,
  retryContent,
  retryDisabled,
  onCopy,
  onRetry,
  onPreview,
  onOpenRewindTurn,
  onAnswer,
  onMcpApprove,
  onMcpDecline,
  onPluginApprove,
  onPluginDecline,
  onToolPermission,
  onCodeSessionAccept,
  onCodeSessionDecline,
  onApprovePlanAcceptEdits,
  onApprovePlanAskPermissions,
  onRequestPlanChanges,
  agentMessages,
  onAgentMessageSent,
  agentProgress,
  onOpenWorktree,
  onAskAgentToResolveMerge,
  friendDeliveries,
  onOpenTargetConversation,
  onRetryMcpTool,
  onOpenBrowserTab,
  browserHumanHandoffEnabled = false,
  isScheduled = false,
  isPulseMode = false,
  pulseId = null,
  onProactiveActionResolved,
  hideWorkDuration = false,
  subagentDisplayMode,
  onInspectSubagent,
}: ChatMessageRowProps) {
  const { t } = useI18n()
  const reduceMotion = useReducedMotion()
  const subagentNotices = parseSubagentSystemNotification(item)
  if (subagentNotices && subagentNotices.length > 0) {
    return (
      <SubagentSystemNoticeRow
        notices={subagentNotices}
        onInspectSubagent={onInspectSubagent}
      />
    )
  }
  if (isInternalSystemMessage(item)) {
    return null
  }
  let bodyContent: ReactNode
  if (timeline) {
    const timelineTextSegments = timeline.filter(
      (seg): seg is { id: string; kind: 'text'; content: string } => seg.kind === 'text',
    )
    const hasSegmentedTimeline = timelineTextSegments.some((seg) => seg.id.startsWith('text:text:'))
    const combinedTimelineText = timelineTextSegments.map((seg) => seg.content).join('')
    const trimmedContent = item.content?.trim() ?? ''
    const trimmedTimelineText = combinedTimelineText.trim()
    // R-34: for segmented timelines (stable segment_id), never run substring reconciliation.
    // For legacy timelines without segment_id, preserve fallback when final text rolled out.
    const missingFinalContent =
      item.role === 'assistant' &&
      (item.status === 'completed' || isTurnFinished) &&
      trimmedContent.length > 0 &&
      (timelineTextSegments.length === 0 ||
        (!hasSegmentedTimeline &&
          trimmedTimelineText !== trimmedContent &&
          !combinedTimelineText.includes(trimmedContent)))
        ? combinedTimelineText.length > 0 && item.content.startsWith(combinedTimelineText)
          ? item.content.slice(combinedTimelineText.length).trim()
          : trimmedContent
        : ''

    bodyContent = (
      <>
        <TurnTimeline
          items={timeline}
          conversationId={conversationId}
          client={client}
          userInitial={userInitial}
          defaultProvider={defaultProvider}
          defaultModelId={defaultModelId}
          models={models}
          mode={conversationMode}
          permissionMode={codePermissionMode}
          turnCompleted={isTurnFinished}
          turnStartedAt={hideWorkDuration ? null : turnStartedAt}
          turnFinishedAt={hideWorkDuration ? null : turnFinishedAt}
          dockActive={true}
          onPreview={onPreview}
          openQuestionTurnIds={openQuestionTurnIds}
          onAnswer={onAnswer}
          onMcpApprove={onMcpApprove}
          onMcpDecline={onMcpDecline}
          onPluginApprove={onPluginApprove}
          onPluginDecline={onPluginDecline}
          onToolPermission={onToolPermission}
          onCodeSessionAccept={onCodeSessionAccept}
          onCodeSessionDecline={onCodeSessionDecline}
          onOpenRewindTurn={onOpenRewindTurn}
          onApprovePlanAcceptEdits={isTurnFinished ? undefined : onApprovePlanAcceptEdits}
          onApprovePlanAskPermissions={isTurnFinished ? undefined : onApprovePlanAskPermissions}
          onRequestPlanChanges={isTurnFinished ? undefined : onRequestPlanChanges}
          agentMessages={agentMessages}
          onAgentMessageSent={onAgentMessageSent}
          agentProgress={agentProgress}
          onOpenWorktree={onOpenWorktree}
          onAskAgentToResolveMerge={onAskAgentToResolveMerge}
          friendDeliveries={friendDeliveries}
          onOpenTargetConversation={onOpenTargetConversation}
          onRetryMcpTool={onRetryMcpTool}
          onOpenBrowserTab={onOpenBrowserTab}
          browserHumanHandoffEnabled={browserHumanHandoffEnabled}
          subagentDisplayMode={subagentDisplayMode}
        />
        {missingFinalContent.length > 0 && (
          <MarkdownMessage
            content={missingFinalContent}
            conversationId={conversationId}
            client={client}
            onPreview={onPreview}
          />
        )}
      </>
    )
  } else if (item.role === 'assistant' && item.content) {
    bodyContent = (
      <div className="chat-message__text-enter">
        <MarkdownMessage
          content={item.content}
          conversationId={conversationId}
          client={client}
          onPreview={onPreview}
        />
        {!hideWorkDuration && turnWorkDurationLabel && (
          <div
            className="turn-timeline__work-duration font-mono text-[11px] text-[var(--text-secondary)] pt-1"
            data-testid="turn-work-duration"
          >
            {turnWorkDurationLabel}
          </div>
        )}
      </div>
    )
  } else if (item.command) {
    bodyContent = <MessageCommandChip command={item.command} />
  } else if (item.role === 'assistant' && !item.content && (item.status === 'streaming' || item.status === 'queued')) {
    bodyContent = (
      <AnimatePresence mode="wait">
        <motion.div
          key={`live-${item.status}`}
          className="assistant-live-placeholder"
          data-testid="assistant-live-placeholder"
          initial={reduceMotion ? false : { opacity: 0, y: 4 }}
          animate={{ opacity: 1, y: 0 }}
          exit={reduceMotion ? { opacity: 0 } : { opacity: 0, y: -4 }}
          transition={{ duration: 0.2, ease: ORIN_EASE_SNAPPY }}
        >
          <span className="agent-pulse__dot" aria-hidden="true" />
          <span className="agent-pulse__label--shimmer">
            {item.status === 'queued'
              ? (queuedBehindQuestion ? t('common.chat.queuedBehindQuestion') : t('common.chat.queued'))
              : t('common.chat.thinking')}
          </span>
        </motion.div>
      </AnimatePresence>
    )
  } else {
    bodyContent = <p className="chat-message__text-enter">{item.content || placeholderForMessage(item)}</p>
  }

  const inner = (
    <>
      {item.role === 'assistant' && !isPulseMode && (
        <div className="chat__assistant-mascot" data-testid="assistant-turn-mascot">
          <OrinMascot size={28} variant="flat" ariaHidden />
        </div>
      )}
      {item.role === 'user' && (
        <span className="chat__user-avatar" data-testid="user-message-avatar" aria-hidden="true">
          {userInitial}
        </span>
      )}
      {isScheduled && item.role === 'user' && (
        <span
          className="chat-message-row__scheduled-badge inline-flex items-center rounded-full border border-[var(--border-subtle)] bg-[var(--surface-raised)] px-2 py-0.5 text-[11px] font-medium text-[var(--text-secondary)] mb-1"
          data-testid="scheduled-turn-badge"
        >
          Execução agendada
        </span>
      )}
      {isEarliestPartialTurn && (
        <div className="flex justify-start pb-2">
          <button
            type="button"
            data-testid="load-older-activities"
            disabled={loadingOlderActivities}
            onClick={onLoadOlderActivities}
            className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border-subtle)] bg-[var(--surface-raised)] px-3 py-1 text-[12px] text-[var(--text-secondary)] hover:border-[var(--accent-primary)] hover:text-[var(--text-primary)] disabled:opacity-60 transition-colors"
          >
            {loadingOlderActivities ? 'Carregando atividades anteriores…' : '↑ Carregar atividades anteriores deste turno'}
          </button>
        </div>
      )}
      {bodyContent}
      {isPulseMode && item.role === 'assistant' && item.metadata ? (
        <PulseProactiveMessageExtras
          message={item}
          pulseId={pulseId}
          client={client}
          onActionResolved={() => onProactiveActionResolved?.()}
          onConflictReload={() => onProactiveActionResolved?.()}
        />
      ) : null}
      {item.role === 'assistant' && item.content.trim().length > 0 && item.status === 'completed' && (
        <div className="bubble__actions" style={{ display: 'flex', justifyContent: 'flex-end', marginTop: '6px' }}>
          <button
            type="button"
            className="ghost-button"
            aria-label={t('common.chat.copyReply')}
            data-testid={`copy-message-${item.message_id}`}
            onClick={() => onCopy(item.message_id, item.content)}
            style={{ fontSize: '11px', padding: '2px 8px' }}
          >
            {isCopied ? t('common.chat.copied') : t('common.chat.copyReply')}
          </button>
        </div>
      )}
      {item.role === 'user' && item.attachments.length > 0 && (
        <MessageAttachments conversationId={conversationId} items={item.attachments} client={client} onPreview={onPreview} />
      )}
      {item.retryable && (
        <div className="bubble__retry">
          <span role="status">Você pode tentar novamente sem perder a solicitação.</span>
          {retryContent !== undefined && (
            <button
              type="button"
              className="ghost-button"
              disabled={retryDisabled}
              onClick={() => onRetry(retryContent)}
            >
              Usar solicitação novamente
            </button>
          )}
        </div>
      )}
    </>
  )

  const isSettled = isTurnFinished && item.status !== 'streaming'
  const rowClassName = `bubble bubble--${item.role}${isSettled ? ' bubble--settled' : ''}`

  if (!animateEntrance) {
    return (
      <article
        className={rowClassName}
        data-sticky-user-id={item.role === 'user' ? item.message_id : undefined}
      >
        {inner}
      </article>
    )
  }

  return (
    <motion.article
      className={rowClassName}
      data-sticky-user-id={item.role === 'user' ? item.message_id : undefined}
      initial={reduceMotion ? false : { opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      exit={reduceMotion ? { opacity: 0 } : { opacity: 0, y: -4 }}
      transition={{ duration: 0.26, ease: ORIN_EASE_SNAPPY }}
    >
      {inner}
    </motion.article>
  )
})

function formatSubagentIdleDuration(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds) || seconds < 0) return 'algum tempo'
  const rounded = Math.round(seconds)
  if (rounded < 60) return `${rounded}s`
  const mins = Math.floor(rounded / 60)
  const rem = rounded % 60
  return rem > 0 ? `${mins}m ${rem}s` : `${mins} min`
}

function isAlertSubagentNotice(notice: SubagentNotificationItem): boolean {
  return (
    notice.kind === 'health_alert' ||
    notice.status === 'failed' ||
    notice.status === 'stalled' ||
    notice.status === 'stalled_critical' ||
    notice.status === 'dead_worker'
  )
}

function SubagentSystemNoticeRow({
  notices,
  onInspectSubagent,
}: {
  notices: readonly SubagentNotificationItem[]
  onInspectSubagent?: (agentId: string) => void
}) {
  const hasAlert = notices.some(isAlertSubagentNotice)
  const hasDanger = notices.some(
    (notice) =>
      notice.status === 'failed' ||
      notice.status === 'dead_worker' ||
      notice.status === 'stalled_critical',
  )
  const tone: 'normal' | 'warn' | 'danger' = hasAlert ? (hasDanger ? 'danger' : 'warn') : 'normal'

  if (!hasAlert) {
    if (notices.length === 1) {
      const only = notices[0]
      return (
        <div
          className="subagent-system-notice subagent-system-notice--normal"
          data-testid="subagent-system-notice"
          data-notice-tone={tone}
          role="status"
        >
          <button
            type="button"
            className="subagent-system-notice__trigger"
            data-testid={`subagent-notice-item-${only.agentId}`}
            title={only.summary || `Inspecionar subagente ${only.name}`}
            onClick={() => onInspectSubagent?.(only.agentId)}
          >
            <span className="subagent-system-notice__glyph" aria-hidden="true">
              ◦
            </span>
            <span className="subagent-system-notice__label">
              Subagente <strong>{only.name}</strong> terminou
            </span>
          </button>
        </div>
      )
    }

    return (
      <div
        className="subagent-system-notice subagent-system-notice--normal"
        data-testid="subagent-system-notice"
        data-notice-tone={tone}
        role="status"
      >
        <span className="subagent-system-notice__glyph" aria-hidden="true">
          ◦
        </span>
        <span className="subagent-system-notice__label">
          {notices.length} subagentes terminaram:
        </span>
        <span className="subagent-system-notice__links">
          {notices.map((notice, idx) => (
            <span key={`${notice.agentId}-${idx}`} className="subagent-system-notice__link-wrap">
              {idx > 0 && <span className="subagent-system-notice__comma" aria-hidden="true">, </span>}
              <button
                type="button"
                className="subagent-system-notice__name-btn"
                data-testid={`subagent-notice-item-${notice.agentId}`}
                title={notice.summary || `Inspecionar subagente ${notice.name}`}
                onClick={() => onInspectSubagent?.(notice.agentId)}
              >
                {notice.name}
              </button>
            </span>
          ))}
        </span>
      </div>
    )
  }

  return (
    <div
      className={`subagent-system-notice subagent-system-notice--${tone}`}
      data-testid="subagent-system-notice"
      data-notice-tone={tone}
      role="status"
    >
      <div className="subagent-system-notice__list">
        {notices.map((notice, idx) => {
          const isStalled =
            notice.status === 'stalled' || notice.status === 'stalled_critical'
          const isFailed =
            notice.status === 'failed' || notice.status === 'dead_worker'
          const itemTone = isFailed || notice.status === 'stalled_critical'
            ? 'danger'
            : isStalled
              ? 'warn'
              : 'normal'
          let messageText: ReactNode
          if (isStalled) {
            const idleLabel = formatSubagentIdleDuration(notice.idleSeconds)
            const toolSuffix = notice.currentTool ? ` (${notice.currentTool})` : ''
            messageText = (
              <>
                Subagente <strong>{notice.name}</strong> sem atividade há {idleLabel}
                {toolSuffix} — Main acionado
              </>
            )
          } else if (isFailed) {
            messageText = (
              <>
                Subagente <strong>{notice.name}</strong> falhou — Main acionado
              </>
            )
          } else {
            messageText = (
              <>
                Subagente <strong>{notice.name}</strong> terminou
              </>
            )
          }

          return (
            <button
              key={`${notice.agentId}-${idx}`}
              type="button"
              className={`subagent-system-notice__trigger is-${itemTone}`}
              data-testid={`subagent-notice-item-${notice.agentId}`}
              title={notice.summary || `Inspecionar subagente ${notice.name}`}
              onClick={() => onInspectSubagent?.(notice.agentId)}
            >
              <span className="subagent-system-notice__glyph" aria-hidden="true">
                {isStalled || isFailed ? '⚠' : '◦'}
              </span>
              <span className="subagent-system-notice__label">{messageText}</span>
            </button>
          )
        })}
      </div>
    </div>
  )
}
