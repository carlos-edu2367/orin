import { AnimatePresence } from 'motion/react'
import { useMemo } from 'react'
import type { ApiClient } from '../../api/client'
import type { ProviderModel, ProviderName } from '../../api/providers'
import { ActivityCard } from './ActivityCard'
import { AgentBirth } from './AgentBirth'
import { AgentExchange } from './AgentExchange'
import type { AgentMessagesState } from './agentMessages'
import type { AgentProgressMap } from './agentTree'
import { CodeModeCard } from './CodeModeCard'
import { MergeConflictCard, type MergeResolveDetails } from './MergeConflictCard'
import { VerificationCard } from './VerificationCard'
import { PipelineRunCard } from '../pipelines/PipelineRunCard'
import { CodeSessionProposalCard, type CodeSessionProposalDecision } from './CodeSessionProposalCard'
import { extractThemeProposalInfo, ThemeProposalCard } from './ThemeProposalCard'
import {
  extractFriendDeliveryFromEvent,
  FriendDeliveryCard,
  type FriendDeliveryItem,
} from './FriendDeliveryCard'
import { McpApprovalCard } from './McpApprovalCard'
import { BrowserHandoffCard, extractBrowserHandoffInfo } from './BrowserHandoffCard'
import { MemoryLearnedCard } from './MemoryLearnedCard'
import { AuthorityActionCard, isAuthorityActionEvent } from './AuthorityActionCard'
import { MessageAttachments } from './MessageAttachments'
import { PluginApprovalCard } from './PluginApprovalCard'
import { ToolPermissionCard } from './ToolPermissionCard'
import { extractQueuedInputAttachments, isFriendQueuedInputEvent, isMergeEvent, isUserQueuedInputEvent, summarizeActivities } from './activitySummary'
import type { ActivityGroup, ConversationActivityEvent, ToolPermissionDecision } from './activityTypes'
import { UserQuestionCard, type UserQuestionAnswer } from './UserQuestionCard'
import { WorkspaceTrustCard } from './WorkspaceTrustCard'
import type { WorkspaceFilePreviewHandler } from './WorkspaceFileCard'

export type CodeSessionProposalContext = {
  client?: ApiClient
  defaultProvider?: ProviderName
  defaultModelId?: string
  models?: Partial<Record<ProviderName, ProviderModel[]>>
  agentMessages?: AgentMessagesState
  onAgentMessageSent?: (item: { controlId: string; agentId: string; message: string }) => void
  agentProgress?: AgentProgressMap
  onOpenWorktree?: (worktreePath: string, agentId: string) => void
  onAskAgentToResolveMerge?: (prompt: string, details: MergeResolveDetails) => void | Promise<void>
  friendDeliveries?: Record<string, FriendDeliveryItem>
  onOpenTargetConversation?: (conversationId: string) => void
  onOpenBrowserTab?: () => void
  browserHumanHandoffEnabled?: boolean
}

type ActivityStreamProps = {
  events: ConversationActivityEvent[]
  /** Cap the rendered rows so a very long run cannot stall the chat. */
  limit?: number
  openQuestionTurnIds?: ReadonlySet<string>
  onAnswer?: (event: ConversationActivityEvent, answers: UserQuestionAnswer[]) => Promise<void>
  onMcpApprove?: (event: ConversationActivityEvent, secrets: Record<string, string>) => Promise<void>
  onMcpDecline?: (event: ConversationActivityEvent) => Promise<void>
  onPluginApprove?: (event: ConversationActivityEvent) => Promise<void>
  onPluginDecline?: (event: ConversationActivityEvent) => Promise<void>
  onToolPermission?: (event: ConversationActivityEvent, decision: ToolPermissionDecision) => Promise<void>
  onCodeSessionAccept?: (event: ConversationActivityEvent, decision: CodeSessionProposalDecision) => Promise<void>
  onCodeSessionDecline?: (event: ConversationActivityEvent) => Promise<void>
  conversationId?: string
  onPreview?: WorkspaceFilePreviewHandler
  client?: ApiClient
  defaultProvider?: ProviderName
  defaultModelId?: string
  models?: Partial<Record<ProviderName, ProviderModel[]>>
  agentMessages?: AgentMessagesState
  onAgentMessageSent?: (item: { controlId: string; agentId: string; message: string }) => void
  agentProgress?: AgentProgressMap
  onOpenWorktree?: (worktreePath: string, agentId: string) => void
  onAskAgentToResolveMerge?: (prompt: string, details: MergeResolveDetails) => void | Promise<void>
  friendDeliveries?: Record<string, FriendDeliveryItem>
  onOpenTargetConversation?: (conversationId: string) => void
  onOpenBrowserTab?: () => void
  browserHumanHandoffEnabled?: boolean
}

const DEFAULT_LIMIT = 120

/**
 * The agent's visible work, in order.
 *
 * Most rows collapse into one summarizing card. Two moments get their own
 * treatment because they carry the product's identity: a subagent being born, and
 * a message crossing between agents.
 */
export function ActivityStream({
  events,
  limit = DEFAULT_LIMIT,
  openQuestionTurnIds,
  onAnswer,
  onMcpApprove,
  onMcpDecline,
  onPluginApprove,
  onPluginDecline,
  onToolPermission,
  onCodeSessionAccept,
  onCodeSessionDecline,
  conversationId,
  onPreview,
  client,
  defaultProvider,
  defaultModelId,
  models,
  agentMessages,
  onAgentMessageSent,
  agentProgress,
  onOpenWorktree,
  onAskAgentToResolveMerge,
  friendDeliveries,
  onOpenTargetConversation,
  onOpenBrowserTab,
  browserHumanHandoffEnabled = false,
}: ActivityStreamProps) {
  const groups = useMemo(() => {
    const summarized = summarizeActivities(events)
    return summarized.length > limit ? summarized.slice(summarized.length - limit) : summarized
  }, [events, limit])

  if (groups.length === 0) return null

  return (
    <ol className="activity-stream" aria-label="Atividade do agente">
      <AnimatePresence initial={false}>
        {groups.map((group) => (
          <li key={group.id + (group.events[0].originEventId ?? group.events[0].eventId)}>
            {renderActivityGroup(
              group,
              openQuestionTurnIds,
              onAnswer,
              conversationId,
              onPreview,
              onMcpApprove,
              onMcpDecline,
              onPluginApprove,
              onPluginDecline,
              onToolPermission,
              onCodeSessionAccept,
              onCodeSessionDecline,
              {
                client,
                defaultProvider,
                defaultModelId,
                models,
                agentMessages,
                onAgentMessageSent,
                agentProgress,
                onOpenWorktree,
                onAskAgentToResolveMerge,
                friendDeliveries,
                onOpenTargetConversation,
                onOpenBrowserTab,
                browserHumanHandoffEnabled,
              },
            )}
          </li>
        ))}
      </AnimatePresence>
    </ol>
  )
}

export function renderActivityGroup(
  group: ActivityGroup,
  openQuestionTurnIds?: ReadonlySet<string>,
  onAnswer?: (event: ConversationActivityEvent, answers: UserQuestionAnswer[]) => Promise<void>,
  conversationId?: string,
  onPreview?: WorkspaceFilePreviewHandler,
  onMcpApprove?: (event: ConversationActivityEvent, secrets: Record<string, string>) => Promise<void>,
  onMcpDecline?: (event: ConversationActivityEvent) => Promise<void>,
  onPluginApprove?: (event: ConversationActivityEvent) => Promise<void>,
  onPluginDecline?: (event: ConversationActivityEvent) => Promise<void>,
  onToolPermission?: (event: ConversationActivityEvent, decision: ToolPermissionDecision) => Promise<void>,
  onCodeSessionAccept?: (event: ConversationActivityEvent, decision: CodeSessionProposalDecision) => Promise<void>,
  onCodeSessionDecline?: (event: ConversationActivityEvent) => Promise<void>,
  codeSessionContext?: CodeSessionProposalContext,
) {
  const first = group.events[0]
  if (codeSessionContext?.browserHumanHandoffEnabled) {
    const browserHandoffEvent = [...group.events].reverse().find((ev) => extractBrowserHandoffInfo(ev) !== null)
    const browserHandoffInfo = browserHandoffEvent ? extractBrowserHandoffInfo(browserHandoffEvent) : null
    if (browserHandoffEvent && browserHandoffInfo) {
      return (
        <BrowserHandoffCard
          info={browserHandoffInfo}
          conversationId={conversationId ?? ''}
          client={codeSessionContext?.client}
          onOpenBrowserTab={codeSessionContext?.onOpenBrowserTab}
        />
      )
    }
  }
  if (first.toolPermission) {
    const latest = group.events[group.events.length - 1] ?? first
    const isResolved =
      group.state === 'completed' ||
      group.state === 'failed' ||
      group.state === 'cancelled' ||
      latest.state === 'completed' ||
      latest.state === 'failed' ||
      latest.state === 'cancelled' ||
      latest.status === 'completed' ||
      latest.status === 'succeeded' ||
      latest.status === 'failed' ||
      latest.status === 'cancelled'
    return (
      <ToolPermissionCard
        request={first.toolPermission}
        active={!isResolved}
        onDecision={onToolPermission ? (decision) => onToolPermission(first, decision) : undefined}
      />
    )
  }
  if ((first.toolName === 'ask_user' || first.codeApproval || first.questions) && first.questions && first.turnId && onAnswer) {
    return <UserQuestionCard questions={first.questions} active={(openQuestionTurnIds?.has(first.turnId) ?? false) && !first.questionsAnswered} onSubmit={(answers) => onAnswer(first, answers)} answeredText={first.questionsAnswerText} />
  }
  if (first.pluginApproval && first.turnId && onPluginApprove && onPluginDecline) {
    return <PluginApprovalCard plugin={first.pluginApproval} active={openQuestionTurnIds?.has(first.turnId) ?? false} onApprove={() => onPluginApprove(first)} onDecline={() => onPluginDecline(first)} />
  }
  if (first.mcpApproval && first.turnId && onMcpApprove && onMcpDecline) {
    return (
      <McpApprovalCard
        server={first.mcpApproval}
        active={openQuestionTurnIds?.has(first.turnId) ?? false}
        onApprove={(secrets) => onMcpApprove(first, secrets)}
        onDecline={() => onMcpDecline(first)}
      />
    )
  }
  const themeProposalEvent = [...group.events].reverse().find((ev) => extractThemeProposalInfo(ev) !== null)
  const themeProposalInfo = themeProposalEvent ? extractThemeProposalInfo(themeProposalEvent) : null
  if (themeProposalEvent && themeProposalInfo) {
    return <ThemeProposalCard proposal={themeProposalInfo} client={codeSessionContext?.client} />
  }
  if (first.codeSessionProposal && onCodeSessionAccept && onCodeSessionDecline) {
    return (
      <CodeSessionProposalCard
        proposal={first.codeSessionProposal}
        active={first.turnId ? (openQuestionTurnIds?.has(first.turnId) ?? false) : true}
        client={codeSessionContext?.client}
        defaultProvider={codeSessionContext?.defaultProvider}
        defaultModelId={codeSessionContext?.defaultModelId}
        models={codeSessionContext?.models}
        onAccept={(decision) => onCodeSessionAccept(first, decision)}
        onDecline={() => onCodeSessionDecline(first)}
      />
    )
  }
  if (group.id.startsWith('pipeline:')) return <PipelineRunCard group={group} />
  if (first.type.startsWith('verifier.')) return <VerificationCard group={group} />
  if (group.id.startsWith('merge:') || isMergeEvent(first)) {
    return (
      <MergeConflictCard
        group={group}
        conversationId={conversationId}
        client={codeSessionContext?.client}
        onOpenWorktree={codeSessionContext?.onOpenWorktree}
        onAskAgentToResolve={codeSessionContext?.onAskAgentToResolveMerge}
      />
    )
  }
  if (first.type.startsWith('code_mode.')) return <CodeModeCard group={group} />
  if (first.type === 'workspace.trust_required' && conversationId) {
    return <>{group.events.map((event) => <WorkspaceTrustCard key={event.eventId} event={event} conversationId={conversationId} />)}</>
  }
  if (first.type === 'memory.learned') {
    return <>{group.events.map((event) => <MemoryLearnedCard key={event.eventId} event={event} />)}</>
  }
  if (isAuthorityActionEvent(first)) {
    return <>{group.events.map((event) => <AuthorityActionCard key={event.eventId} event={event} />)}</>
  }
  if (isUserQueuedInputEvent(first)) {
    const content = typeof first.payload?.queued_text === 'string' ? first.payload.queued_text.trim() : ''
    const attachments = extractQueuedInputAttachments(first)
    const queueId = typeof first.payload?.queue_id === 'string' ? first.payload.queue_id : undefined
    return (
      <article
        className="bubble bubble--user bubble--queued-delivered"
        data-testid="queued-user-message"
        data-queue-id={queueId}
      >
        <span className="chat__user-avatar" data-testid="user-message-avatar" aria-hidden="true">
          V
        </span>
        {content && <p>{content}</p>}
        {attachments.length > 0 && conversationId && (
          <MessageAttachments
            conversationId={conversationId}
            items={attachments}
            client={codeSessionContext?.client}
            onPreview={onPreview}
          />
        )}
      </article>
    )
  }
  if (isFriendQueuedInputEvent(first)) {
    const rawText = typeof first.payload?.queued_text === 'string' ? first.payload.queued_text : ''
    const cleanText = rawText.replace(/^Mensagem enviada pelo Orin Friend em nome do usuário:\s*/i, '').trim()
    return (
      <div className="via-friend-row" data-testid="via-friend-row">
        <div className="via-friend-row__head">
          <span className="via-friend-badge" data-testid="via-friend-badge">via Friend</span>
          <span>{first.summary || 'Mensagem via Friend entregue ao agente'}</span>
        </div>
        {cleanText && <p className="via-friend-row__text">{cleanText}</p>}
      </div>
    )
  }
  const friendDelivery = extractFriendDeliveryFromEvent(first)
  if (friendDelivery) {
    const resolved = codeSessionContext?.friendDeliveries?.[friendDelivery.id] ?? friendDelivery
    return (
      <FriendDeliveryCard
        delivery={resolved}
        client={codeSessionContext?.client}
        onOpenTarget={codeSessionContext?.onOpenTargetConversation}
      />
    )
  }
  if (group.kind === 'agent' && first.type === 'agent.created') return <AgentBirth event={first} />
  if (group.kind === 'agent' && (first.type === 'agent.message_sent' || first.type === 'agent.message_received')) {
    return <>{group.events.map((event) => <AgentExchange key={event.eventId} event={event} />)}</>
  }
  return (
    <ActivityCard
      group={group}
      conversationId={conversationId}
      onPreview={onPreview}
      client={codeSessionContext?.client}
      agentMessages={codeSessionContext?.agentMessages}
      onAgentMessageSent={codeSessionContext?.onAgentMessageSent}
      agentProgress={codeSessionContext?.agentProgress?.[group.agentId]}
    />
  )
}
