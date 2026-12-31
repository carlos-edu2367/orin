import { memo, useMemo, useState, type ReactNode } from 'react'
import { humanizeToolName } from '../../lib/toolHumanizer'
import { McpReauthCard, type McpReauthInfo } from './McpReauthCard'
import { SkillProposalCard, extractSkillProposalInfo } from './SkillProposalCard'
import { ThemeProposalCard, extractThemeProposalInfo } from './ThemeProposalCard'
import { BrowserHandoffCard, extractBrowserHandoffInfo } from './BrowserHandoffCard'
import { MarkdownMessage } from './MarkdownMessage'
import { MessageAttachments } from './MessageAttachments'
import { useTheme } from '../../app/ThemeContext'
import { ProtectedSurface } from '../../components/ProtectedSurface'
import { usePacedReveal } from './hooks/usePacedReveal'
import { renderActivityGroup } from './ActivityStream'
import { CodeToolCallBlock, formatToolSignature, resolveVisualStatus } from './CodeToolCallBlock'
import { classifyToolAnimationGroup } from './toolAnimationGroup'
import { CaveatsNotice, UnverifiedNotice } from './CodeModeCard'
import { VerificationCard } from './VerificationCard'
import { PipelineRunCard } from '../pipelines/PipelineRunCard'
import { MergeConflictCard, type MergeResolveDetails } from './MergeConflictCard'
import { PlanApprovalCard, extractPlanApprovalDetails } from './PlanApprovalCard'
import type { ApiClient } from '../../api/client'
import type { CodePermissionMode } from '../../api/codeMode'
import { rewindTurn, type ConversationMode, type SubagentDisplayMode } from '../../api/conversations'
import type { ProviderModel, ProviderName } from '../../api/providers'
import { WorkspaceFileCard, type WorkspaceFilePreviewHandler } from './WorkspaceFileCard'
import {
  extractQueuedInputAttachments,
  formatTurnWorkDuration,
  goalChipLabel,
  isFriendQueuedInputEvent,
  isGoalChipEvent,
  isMergeEvent,
  isSubagentCoordinationOrWaitEvent,
  isUserQueuedInputEvent,
  isWaitingModelEvent,
  summarizeActivities,
} from './activitySummary'
import { AgentMessageBox } from './AgentMessageBox'
import { AgentProgressRow } from './AgentProgressRow'
import type { AgentMessagesState } from './agentMessages'
import type { AgentProgressMap } from './agentTree'
import { isMainAgentId, useRunningSubagents } from './liveSubagentsStore'
import {
  extractFriendDeliveryFromEvent,
  FriendDeliveryCard,
  type FriendDeliveryItem,
} from './FriendDeliveryCard'
import { enrichEventsWithStartedMetadata, type TimelineItem } from './turnTimelineFold'
import type { ActivityGroup, ConversationActivityEvent, ToolPermissionDecision } from './activityTypes'
import type { CodeSessionProposalDecision } from './CodeSessionProposalCard'
import type { UserQuestionAnswer } from './UserQuestionCard'

export type TimelineThoughtData = {
  id: string
  turnId?: string
  content: string
  status: 'streaming' | 'completed'
  startedAt?: number | string
  endedAt?: number | string
  durationMs?: number
}

export type TimelineRenderItem =
  | TimelineItem
  | { id: string; kind: 'thought'; thought: TimelineThoughtData; group?: ActivityGroup }

export type TurnTimelineProps = {
  items?: TimelineRenderItem[]
  events?: ConversationActivityEvent[]
  conversationId?: string
  client?: ApiClient
  userInitial?: string
  defaultProvider?: ProviderName
  defaultModelId?: string
  models?: Partial<Record<ProviderName, ProviderModel[]>>
  mode?: ConversationMode
  permissionMode?: CodePermissionMode
  turnCompleted?: boolean
  turnStartedAt?: string | null
  turnFinishedAt?: string | null
  dockActive?: boolean
  onPreview?: WorkspaceFilePreviewHandler
  onOpenFile?: (path: string) => void
  openQuestionTurnIds?: ReadonlySet<string>
  onAnswer?: (event: ConversationActivityEvent, answers: UserQuestionAnswer[]) => Promise<void>
  onMcpApprove?: (event: ConversationActivityEvent, secrets: Record<string, string>) => Promise<void>
  onMcpDecline?: (event: ConversationActivityEvent) => Promise<void>
  onPluginApprove?: (event: ConversationActivityEvent) => Promise<void>
  onPluginDecline?: (event: ConversationActivityEvent) => Promise<void>
  onToolPermission?: (event: ConversationActivityEvent, decision: ToolPermissionDecision) => Promise<void>
  onCodeSessionAccept?: (event: ConversationActivityEvent, decision: CodeSessionProposalDecision) => Promise<void>
  onCodeSessionDecline?: (event: ConversationActivityEvent) => Promise<void>
  onRewindTurn?: (turnId: string) => Promise<void>
  /** W7: open the per-message rewind picker on this turn's message (it replaces the per-turn rewind in the chat). */
  onOpenRewindTurn?: (turnId: string) => void
  onApprovePlanAcceptEdits?: (event: ConversationActivityEvent) => void | Promise<void>
  onApprovePlanAskPermissions?: (event: ConversationActivityEvent) => void | Promise<void>
  onRequestPlanChanges?: (feedback: string, event: ConversationActivityEvent) => void | Promise<void>
  onApproveAcceptEdits?: (event: ConversationActivityEvent) => void | Promise<void>
  onApproveAskPermissions?: (event: ConversationActivityEvent) => void | Promise<void>
  onRequestChanges?: (feedback: string, event: ConversationActivityEvent) => void | Promise<void>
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
  /** Inline subagent message boxes are hidden by default (history lives in AgentMapPopover). */
  showInlineAgentMessages?: boolean
  /**
   * Controls whether subagent cards/thoughts appear inline in the chat ('inline')
   * or stay cleanly in the background / AgentMapPopover ('background').
   * Defaults to 'inline' when omitted so existing unit tests stay backwards-compatible;
   * ConversationPane passes the conversation's active mode (defaulting to 'background').
   */
  subagentDisplayMode?: SubagentDisplayMode
}

const CODE_TOOL_NAMES = new Set([
  'read_file',
  'edit_file',
  'write_file',
  'run_command',
  'bash',
  'powershell',
  'search_files',
  'glob_files',
  'list_files',
  'list_directory',
  'notebook_edit',
  'todo_write',
  'task_create',
  'task_update',
  'task_get',
  'task_list',
  'enter_plan_mode',
  'exit_plan_mode',
  'run_subagent',
  'check_subagent',
  'verify_project',
  'verify_frontend',
])

function resolveEventToolName(event: ConversationActivityEvent): string {
  const raw = event as ConversationActivityEvent & { tool?: string }
  if (event.toolName) return event.toolName
  if (typeof raw.tool === 'string' && raw.tool) return raw.tool
  if (event.type === 'code_mode.file_edited') return 'edit_file'
  if (event.type === 'code_mode.command_batch' || event.type === 'code_mode.command_Batch') return 'run_command'
  return ''
}

function isPlanApprovalEvent(
  event: ConversationActivityEvent,
  permissionMode?: CodePermissionMode,
): boolean {
  const toolName = resolveEventToolName(event)
  if (event.planApproval) return true
  if (toolName === 'exit_plan_mode') return true
  if (event.toolPermission?.toolName === 'exit_plan_mode' || event.toolPermission?.planApproval) return true
  if (
    event.type === 'code_mode.plan_ready' &&
    Boolean(event.planPath || event.planContent || permissionMode === 'plan_mode')
  ) {
    return true
  }
  return false
}

function isInteractiveUserPromptEvent(
  ev: ConversationActivityEvent,
  permissionMode?: CodePermissionMode,
): boolean {
  return Boolean(
    ev.questions ||
      ev.toolPermission ||
      ev.mcpApproval ||
      ev.pluginApproval ||
      ev.codeSessionProposal ||
      isPlanApprovalEvent(ev, permissionMode),
  )
}

const SUBAGENT_DELEGATION_TOOL_NAMES = new Set([
  'run_subagent',
  'runsubagent',
  'check_subagent',
  'checksubagent',
  'send_message',
  'sendmessage',
  'ask_agent',
  'askagent',
  'ask_agents',
  'askagents',
  'agent',
])

function isSubagentDelegationToolName(rawName: unknown): boolean {
  if (typeof rawName !== 'string') return false
  const trimmed = rawName.trim()
  if (!trimmed) return false
  const orinStripped = trimmed.replace(/^mcp__orin__|^mcp_orin_/i, '').toLowerCase()
  if (SUBAGENT_DELEGATION_TOOL_NAMES.has(orinStripped)) return true
  const anyMcpStripped = trimmed.replace(/^mcp__[^_]+__/i, '').toLowerCase()
  return (
    anyMcpStripped === 'run_subagent' ||
    anyMcpStripped === 'runsubagent' ||
    anyMcpStripped === 'check_subagent' ||
    anyMcpStripped === 'checksubagent' ||
    anyMcpStripped === 'ask_agent' ||
    anyMcpStripped === 'askagent' ||
    anyMcpStripped === 'ask_agents' ||
    anyMcpStripped === 'askagents'
  )
}

function isSubagentBackgroundNoiseEvent(
  ev: ConversationActivityEvent,
  primaryAgentId: string | null,
  permissionMode?: CodePermissionMode,
): boolean {
  if (isInteractiveUserPromptEvent(ev, permissionMode)) return false
  if (ev.parentAgentId) return true
  if (typeof ev.payload?.parent_agent_id === 'string' && ev.payload.parent_agent_id.trim()) {
    return true
  }
  if (ev.agentId && !isMainAgentId(ev.agentId)) return true
  if (primaryAgentId && ev.agentId && ev.agentId !== primaryAgentId) return true
  if (ev.kind === 'agent' || ev.toolKind === 'agent') return true
  const toolName =
    resolveEventToolName(ev) ||
    (typeof ev.payload?.tool_name === 'string' ? ev.payload.tool_name : '')
  if (isSubagentDelegationToolName(toolName)) return true
  const typeLower = (ev.type ?? '').toLowerCase()
  if (
    typeLower === 'agent.message_sent' ||
    typeLower === 'agent.message_delivered' ||
    typeLower === 'agent.message_received' ||
    typeLower === 'agent.message_queued' ||
    typeLower === 'agent.message_forwarded' ||
    typeLower === 'agent.message_expired' ||
    typeLower === 'agent.progress' ||
    typeLower === 'agent.stalled' ||
    typeLower === 'agent.created' ||
    typeLower === 'waiting_subagents' ||
    typeLower.startsWith('delegation.') ||
    typeLower.startsWith('subagent.')
  ) {
    return true
  }
  if (
    ev.waitingSubagents === true ||
    ev.payload?.waiting_subagents === true ||
    ev.payload?.state === 'waiting_subagents'
  ) {
    return true
  }
  return false
}

function isSubagentThoughtHidden(
  item: Extract<TimelineRenderItem, { kind: 'thought' }>,
  primaryAgentId: string | null,
): boolean {
  const groupAgentId = item.group?.agentId
  if (
    item.group?.events?.some(
      (ev) =>
        Boolean(ev.parentAgentId) ||
        (typeof ev.payload?.parent_agent_id === 'string' && ev.payload.parent_agent_id.trim().length > 0),
    )
  ) {
    return true
  }
  if (groupAgentId && !isMainAgentId(groupAgentId)) return true
  if (primaryAgentId && groupAgentId && groupAgentId !== primaryAgentId) return true
  return false
}

function isSubagentActivityGroupForPrimary(
  group: ActivityGroup,
  primaryAgentId: string | null,
): boolean {
  const first = group.events[0]
  if (!first) return false
  return (
    group.kind === 'tool' &&
    !group.id.startsWith('code-mode:') &&
    (group.events.some((ev) => Boolean(ev.parentAgentId)) ||
      Boolean(primaryAgentId && group.agentId && group.agentId !== primaryAgentId))
  )
}

function isSubagentGroupHiddenInBackground(
  group: ActivityGroup,
  primaryAgentId: string | null,
  permissionMode?: CodePermissionMode,
): boolean {
  if (group.events.some((ev) => isInteractiveUserPromptEvent(ev, permissionMode))) return false
  if (isSubagentActivityGroupForPrimary(group, primaryAgentId)) return true
  if (group.kind === 'agent') return true
  const hasNonMainIdentity =
    !group.id.startsWith('code-mode:') &&
    (group.events.some(
      (ev) =>
        Boolean(ev.parentAgentId) ||
        (typeof ev.payload?.parent_agent_id === 'string' && ev.payload.parent_agent_id.trim().length > 0),
    ) ||
      Boolean(group.agentId && !isMainAgentId(group.agentId)) ||
      Boolean(primaryAgentId && group.agentId && group.agentId !== primaryAgentId))
  if (hasNonMainIdentity) return true
  if (
    group.events.length > 0 &&
    group.events.every((ev) => isSubagentBackgroundNoiseEvent(ev, primaryAgentId, permissionMode))
  ) {
    return true
  }
  return false
}

function filterGroupForBackgroundMode(
  group: ActivityGroup,
  primaryAgentId: string | null,
  permissionMode?: CodePermissionMode,
): ActivityGroup | null {
  if (isSubagentGroupHiddenInBackground(group, primaryAgentId, permissionMode)) return null
  const filteredEvents = group.events.filter(
    (ev) => !isSubagentBackgroundNoiseEvent(ev, primaryAgentId, permissionMode),
  )
  if (filteredEvents.length === 0) return null
  if (filteredEvents.length === group.events.length) return group
  return { ...group, events: filteredEvents, count: filteredEvents.length }
}

function isCodeToolEvent(
  event: ConversationActivityEvent,
  mode?: ConversationMode,
  permissionMode?: CodePermissionMode,
): boolean {
  if (
    event.toolPermission ||
    event.questions ||
    event.mcpApproval ||
    event.pluginApproval ||
    event.codeSessionProposal ||
    isPlanApprovalEvent(event, permissionMode)
  ) {
    return false
  }
  if (event.kind === 'artifact' || event.toolKind === 'browser' || isWaitingModelEvent(event)) return false
  if (event.type === 'process.exited') return true
  const toolName = resolveEventToolName(event)
  if (
    event.type === 'code_mode.file_edited' ||
    event.type === 'code_mode.command_batch' ||
    event.type === 'code_mode.command_Batch'
  ) {
    return true
  }
  if (
    (event.structuredPatch && event.structuredPatch.length > 0) ||
    Boolean(event.diff) ||
    Boolean(event.bashOutput) ||
    event.unchanged !== undefined ||
    event.addedLines !== undefined ||
    event.removedLines !== undefined
  ) {
    return true
  }
  if (mode !== 'chat' && CODE_TOOL_NAMES.has(toolName)) return true
  if (
    mode !== 'chat' &&
    (event.kind === 'tool' ||
      event.type === 'tool.started' ||
      event.type === 'tool.progressed' ||
      event.type === 'tool.completed' ||
      event.type === 'tool.finished' ||
      event.type === 'tool.failed')
  ) {
    return true
  }
  return false
}

function normalizeCodeToolEvent(
  event: ConversationActivityEvent,
  turnCompleted = false,
): ConversationActivityEvent {
  const toolName = resolveEventToolName(event)
  let next = !toolName || event.toolName === toolName ? event : { ...event, toolName }
  if (
    turnCompleted &&
    (next.state === 'waiting_tool' ||
      next.state === 'working' ||
      next.state === 'waiting_agent' ||
      next.state === 'retrying' ||
      next.status === 'running' ||
      next.status === 'in_progress' ||
      next.status === 'started')
  ) {
    next = {
      ...next,
      state: 'completed',
      status: 'succeeded',
      ...(typeof next.summary === 'string'
        ? { summary: next.summary.replace(/^Executando:\s*/i, '') }
        : {}),
    }
  }
  return next
}

function turnModifiedTurnId(items: TimelineRenderItem[]): string | null {
  for (const item of items) {
    if (item.kind !== 'activity') continue
    for (const event of item.group.events) {
      const toolName = resolveEventToolName(event)
      const modified =
        toolName === 'write_file' ||
        toolName === 'edit_file' ||
        toolName === 'notebook_edit' ||
        event.kind === 'artifact' ||
        Boolean(event.structuredPatch && event.structuredPatch.length > 0) ||
        Boolean(event.diff && event.diff.structured_patch.length > 0)
      if (modified && event.turnId) return event.turnId
    }
  }
  return null
}

function extractMcpReauthInfo(event: ConversationActivityEvent): McpReauthInfo | null {
  const raw = event.payload?.mcp_reauth
  if (raw && typeof raw === 'object') {
    const rec = raw as Record<string, unknown>
    const serverId = typeof rec.server_id === 'string' ? rec.server_id.trim() : ''
    const displayName = typeof rec.display_name === 'string' ? rec.display_name.trim() : ''
    if (serverId && displayName) {
      return {
        serverId,
        displayName,
        state: typeof rec.state === 'string' ? rec.state : 'reauth_required',
        oauthStartUrl: typeof rec.oauth_start_url === 'string' ? rec.oauth_start_url : undefined,
        reason: typeof rec.reason === 'string' ? rec.reason : undefined,
      }
    }
  }
  if (event.errorCode === 'MCP_REAUTH_REQUIRED') {
    const slug = typeof event.payload?.mcp_server === 'string' ? event.payload.mcp_server.trim() : ''
    if (slug) {
      return {
        serverId: slug,
        displayName: humanizeToolName(`mcp__${slug}__`),
        state: 'reauth_required',
        reason: event.summary,
      }
    }
  }
  return null
}

function formatPermissionReceiptLabel(event: ConversationActivityEvent): string {
  const perm = event.toolPermission as
    | (NonNullable<ConversationActivityEvent['toolPermission']> & { target?: string })
    | undefined
  const toolName = perm?.toolName || resolveEventToolName(event) || 'tool'
  const rawTarget =
    perm?.command ||
    perm?.path ||
    perm?.target ||
    event.command ||
    event.filePath ||
    event.path ||
    ''
  const compactTarget = rawTarget.length > 72 ? `${rawTarget.slice(0, 69)}…` : rawTarget

  if (toolName === 'run_command' || toolName === 'bash' || toolName === 'powershell') {
    return compactTarget ? `Bash(${compactTarget})` : 'Bash'
  }
  if (toolName === 'edit_file' || toolName === 'notebook_edit') {
    return compactTarget ? `Update(${compactTarget})` : 'Update'
  }
  if (toolName === 'write_file') {
    return compactTarget ? `Write(${compactTarget})` : 'Write'
  }
  const friendly = toolName.startsWith('mcp__') ? humanizeToolName(toolName) : toolName
  return compactTarget ? `${friendly}(${compactTarget})` : friendly
}

function ThoughtBlock({
  thought,
  turnCompleted = false,
}: {
  thought: TimelineThoughtData
  turnCompleted?: boolean
}) {
  const isStreaming = thought.status === 'streaming' && !turnCompleted
  const [expanded, setExpanded] = useState(false)

  const durationSeconds =
    typeof thought.durationMs === 'number' && Number.isFinite(thought.durationMs) && thought.durationMs >= 500
      ? Math.max(1, Math.round(thought.durationMs / 1000))
      : null

  const summaryLabel = durationSeconds !== null ? `Pensou por ${durationSeconds}s` : 'Pensou'

  return (
    <div
      className={`thought-block ${isStreaming ? 'thought-block--streaming' : 'thought-block--completed'}`}
      data-testid={isStreaming ? 'thought-block-streaming' : 'thought-block-completed'}
    >
      <button
        type="button"
        onClick={() => setExpanded((prev) => !prev)}
        aria-expanded={expanded}
        data-testid="thought-block-toggle"
        className="thought-block__toggle"
      >
        <span aria-hidden="true">{expanded ? '▾' : '▸'}</span>
        {isStreaming ? (
          <>
            <span className="agent-pulse__dot" aria-hidden="true" />
            <span className="agent-pulse__label--shimmer">Pensando...</span>
          </>
        ) : (
          <span>{summaryLabel}</span>
        )}
      </button>
      {expanded && thought.content && (
        <div className="thought-block__body">
          {thought.content}
        </div>
      )}
    </div>
  )
}

function RepeatedToolFailureGroup({
  events,
  toolLabel,
  onOpenFile,
}: {
  events: ConversationActivityEvent[]
  toolLabel: string
  onOpenFile?: (path: string) => void
}) {
  const [expanded, setExpanded] = useState(false)
  const first = events[0]
  const firstSig = formatToolSignature(first)
  const errorPreview = first.errorCode || first.summary || ''
  const allProcessExited = events.every((ev) => ev.type === 'process.exited')

  return (
    <div
      className={`code-tool-failure-group my-1 rounded-lg border px-3 py-1.5 text-xs text-[var(--text-primary)] ${
        allProcessExited
          ? 'code-tool-failure-group--proc border-[var(--orin-border)] bg-[var(--orin-surface-translucent)]'
          : 'code-tool-failure-group--calm border-[var(--orin-warn-border)] bg-[var(--orin-warn-bg)]'
      }`}
      data-testid="code-tool-failure-group"
      data-tone={allProcessExited ? 'process' : 'calm'}
    >
      <button
        type="button"
        onClick={() => setExpanded((prev) => !prev)}
        aria-expanded={expanded}
        data-testid="code-tool-failure-group-toggle"
        className="flex w-full items-center justify-between gap-2 text-left"
      >
        <div className="flex min-w-0 flex-1 items-center gap-2 font-mono">
          <span
            className={`inline-block w-3.5 shrink-0 text-center ${
              allProcessExited ? 'text-[var(--text-muted)]' : 'text-[var(--orin-warn)]'
            }`}
            aria-hidden="true"
          >
            ◦
          </span>
          <span
            className={`font-medium ${
              allProcessExited ? 'text-[var(--text-secondary)]' : 'text-[var(--orin-warn)]'
            }`}
          >
            {allProcessExited
              ? `${events.length} processos em segundo plano encerrados`
              : `${events.length} tentativas de ${toolLabel} recolhidas`}
          </span>
          {firstSig.arg && (
            <span className="truncate text-xs text-[var(--text-muted)]">
              ({firstSig.arg})
            </span>
          )}
          {!allProcessExited && errorPreview && (
            <span className="truncate text-xs text-[var(--orin-warn)] opacity-80">
              · {errorPreview}
            </span>
          )}
        </div>
        <span
          className={`shrink-0 rounded px-1.5 py-0.5 font-mono text-xs ${
            allProcessExited ? 'text-[var(--text-muted)]' : 'text-[var(--orin-warn)]'
          }`}
        >
          {expanded ? 'Recolher ▴' : 'Detalhes ▾'}
        </span>
      </button>
      {expanded && (
        <div className="mt-2 space-y-1 border-t border-[var(--border-subtle)] pt-2">
          {events.map((event) => (
            <CodeToolCallBlock
              key={event.originEventId ?? event.eventId}
              event={event}
              onOpenFile={onOpenFile}
            />
          ))}
        </div>
      )}
    </div>
  )
}

export function summarizeCodeToolBatch(events: ConversationActivityEvent[]): string {
  const n = events.length
  if (n === 0) return 'Executou 0 ações'
  const toolNames = events.map((ev) => resolveEventToolName(ev))

  if (toolNames.every((t) => t === 'read_file')) {
    const uniqueFiles = new Set(
      events.map((ev) => ev.filePath || ev.path || ev.diff?.path || '').filter(Boolean),
    )
    if (uniqueFiles.size === 1 && n > 1) {
      const onlyFile = [...uniqueFiles][0]
      return `Leu ${onlyFile} (${n} trechos)`
    }
    return `Leu ${n} ${n === 1 ? 'arquivo' : 'arquivos'}`
  }

  if (toolNames.every((t) => t === 'write_file')) {
    return `Criou ${n} ${n === 1 ? 'arquivo' : 'arquivos'}`
  }

  if (toolNames.every((t) => t === 'edit_file' || t === 'notebook_edit')) {
    const uniqueFilesSet = new Set(
      events.map((ev) => ev.filePath || ev.path || ev.diff?.path || '').filter(Boolean),
    )
    const uniqueFiles = uniqueFilesSet.size > 0 ? uniqueFilesSet.size : n
    return `Editou ${uniqueFiles} ${uniqueFiles === 1 ? 'arquivo' : 'arquivos'}`
  }

  if (
    toolNames.every(
      (t) =>
        t === 'search_files' ||
        t === 'glob_files' ||
        t === 'list_files' ||
        t === 'list_directory',
    )
  ) {
    return `Buscou em ${n} ${n === 1 ? 'padrão' : 'padrões'}`
  }

  if (toolNames.every((t) => t === 'run_command' || t === 'bash' || t === 'powershell')) {
    return `Executou ${n} ${n === 1 ? 'comando' : 'comandos'}`
  }

  return `Executou ${n} ${n === 1 ? 'ação' : 'ações'}`
}

function CodeToolBatch({
  events,
  onOpenFile,
  defaultExpanded = false,
}: {
  events: ConversationActivityEvent[]
  onOpenFile?: (path: string) => void
  defaultExpanded?: boolean
}) {
  const [expanded, setExpanded] = useState(defaultExpanded)
  const summaryLabel = summarizeCodeToolBatch(events)

  let totalAdded = 0
  let totalRemoved = 0
  let hasDiffStats = false
  for (const ev of events) {
    const added = ev.addedLines ?? ev.diff?.added_lines
    const removed = ev.removedLines ?? ev.diff?.removed_lines
    if (added !== undefined || removed !== undefined) {
      hasDiffStats = true
      totalAdded += added ?? 0
      totalRemoved += removed ?? 0
    }
  }

  const runningEvent = [...events].reverse().find((ev) => resolveVisualStatus(ev) === 'running')
  const hasFailed = events.some((ev) => resolveVisualStatus(ev) === 'failed')
  const runningSig = runningEvent ? formatToolSignature(runningEvent) : null
  const primaryBatchEvent = runningEvent ?? events[events.length - 1] ?? events[0]
  const batchToolGroup = classifyToolAnimationGroup(
    primaryBatchEvent?.toolName,
    primaryBatchEvent?.toolKind,
    primaryBatchEvent?.type,
  )

  const dotClass = runningEvent
    ? 'text-[var(--orin-warn)] animate-pulse'
    : hasFailed
      ? 'text-[var(--orin-warn)]'
      : 'text-[var(--orin-success)]'

  return (
    <div
      className="code-tool-batch my-0.5 text-[13px] text-[var(--orin-text-secondary)]"
      data-testid="code-tool-batch"
      data-tool-group={batchToolGroup}
      data-running={runningEvent ? 'true' : 'false'}
    >
      <button
        type="button"
        onClick={() => setExpanded((prev) => !prev)}
        aria-expanded={expanded}
        data-testid="code-tool-batch-toggle"
        className="code-tool-batch__toggle flex w-full items-center justify-between gap-2 text-left text-[13px]"
      >
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <span className={`text-[11px] leading-none ${dotClass}`} aria-hidden="true">
            ●
          </span>
          <span className="font-semibold text-[var(--text-primary)]">{summaryLabel}</span>
          {hasDiffStats && (
            <span
              className="inline-flex items-center gap-1.5 rounded bg-white/[0.05] px-1.5 py-0.5 text-[11px] font-medium"
              aria-label={`Alterações +${totalAdded} -${totalRemoved}`}
            >
              <span className="text-emerald-400">+{totalAdded}</span>
              <span className="text-rose-400">-{totalRemoved}</span>
            </span>
          )}
          {runningSig && (
            <span className="truncate text-[11px] text-[var(--text-muted)]">
              · {runningSig.verb}({runningSig.arg})
            </span>
          )}
        </div>
        <span className="shrink-0 rounded px-1.5 py-0.5 font-mono text-[11px] text-[var(--text-muted)] hover:bg-white/5">
          {expanded ? 'Recolher ▴' : 'Expandir ▾'}
        </span>
      </button>
      {expanded && (
        <div className="code-tool-batch__items space-y-0.5">
          {events.map((event) => (
            <CodeToolCallBlock
              key={event.originEventId ?? event.eventId}
              event={event}
              onOpenFile={onOpenFile}
              defaultDiffOpen={defaultExpanded}
            />
          ))}
        </div>
      )}
    </div>
  )
}

function SubagentTaskContainer({
  agentId,
  agentName,
  count,
  failedCount = 0,
  failed = false,
  running = false,
  accessMode,
  attachmentCount = 0,
  children,
}: {
  agentId?: string
  agentName: string
  count: number
  failedCount?: number
  failed?: boolean
  running?: boolean
  accessMode?: 'prompt_only' | 'read_only' | null
  attachmentCount?: number
  children: ReactNode
}) {
  const [expanded, setExpanded] = useState(false)
  const accessModeLabel =
    accessMode === 'prompt_only'
      ? 'Somente pergunta'
      : accessMode === 'read_only'
        ? 'Somente leitura'
        : null
  const status = failed ? 'failed' : running ? 'running' : 'completed'
  const statusLabel = failed ? 'Falhou' : running ? 'Em execução' : 'Concluído'
  const statusBadgeClass = failed
    ? 'bg-[var(--orin-warn-bg)] text-[var(--orin-warn)] border-[var(--orin-warn-border)]'
    : running
      ? 'bg-amber-500/15 text-amber-300 border-amber-500/30'
      : 'bg-emerald-500/10 text-emerald-300 border-emerald-500/20'
  const dotClass = failed
    ? 'text-[var(--orin-warn)]'
    : running
      ? 'text-amber-400 animate-pulse'
      : 'text-emerald-400'

  return (
    <div
      className="subagent-task-group my-1 ml-2 pl-3 pr-2 py-1"
      data-testid="subagent-task-group"
      data-agent-id={agentId}
      data-agent-name={agentName}
      data-status={status}
    >
      <button
        type="button"
        onClick={() => setExpanded((prev) => !prev)}
        aria-expanded={expanded}
        data-testid="subagent-task-toggle"
        className="flex w-full items-center justify-between gap-2 text-left text-[12.5px]"
      >
        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
          <span
            className={`inline-block w-3.5 shrink-0 text-center ${dotClass}`}
            aria-hidden="true"
          >
            {failed ? '✕' : '●'}
          </span>
          <span className="font-semibold text-[var(--text-primary)]">Task</span>
          <span className="text-[var(--text-muted)]">(</span>
          <span className="truncate text-[var(--text-secondary)]">{agentName}</span>
          <span className="text-[var(--text-muted)]">)</span>
          <span className="ml-1 rounded bg-white/5 px-1.5 py-0.5 text-[10px] text-[var(--text-muted)]">
            {count} {count === 1 ? 'ação' : 'ações'}
          </span>
          {accessModeLabel && (
            <span
              className="rounded border border-white/10 bg-white/5 px-1.5 py-0.5 text-[10px] text-[var(--text-secondary)]"
              data-testid="subagent-access-mode-badge"
            >
              {accessModeLabel}
            </span>
          )}
          {attachmentCount > 0 && (
            <span
              className="rounded border border-white/10 bg-white/5 px-1.5 py-0.5 text-[10px] text-[var(--text-secondary)]"
              data-testid="subagent-attachments-badge"
            >
              {attachmentCount} {attachmentCount === 1 ? 'anexo' : 'anexos'}
            </span>
          )}
          {failedCount > 0 && (
            <span
              className="rounded bg-[var(--orin-warn-bg)] px-1.5 py-0.5 text-[10px] text-[var(--orin-warn)]"
              data-testid="subagent-task-failures"
            >
              {failedCount} {failedCount === 1 ? 'falha' : 'falhas'}
            </span>
          )}
          <span
            className={`rounded border px-1.5 py-0.5 text-[10px] font-medium ${statusBadgeClass}`}
            data-testid="subagent-task-status"
          >
            {statusLabel}
          </span>
        </div>
        <span className="shrink-0 text-[11px] text-[var(--text-muted)]">
          {expanded ? 'Recolher ▴' : 'Expandir ▾'}
        </span>
      </button>
      {expanded && <div className="mt-1.5 space-y-1">{children}</div>}
    </div>
  )
}

function ParallelSubagentsGroup({
  count,
  running = false,
  children,
}: {
  count: number
  running?: boolean
  children: ReactNode
}) {
  return (
    <div
      className="parallel-subagents-group my-1.5 pl-2.5 py-1"
      data-testid="parallel-subagents-group"
      data-count={count}
    >
      <div className="mb-1 flex items-center justify-between gap-2 px-1 text-[12px] text-[var(--orin-text-secondary)]">
        <div className="flex items-center gap-1.5">
          <span
            className={`inline-block text-[10px] ${running ? 'text-amber-400 animate-pulse' : 'text-emerald-400'}`}
            aria-hidden="true"
          >
            ●
          </span>
          <span className="font-semibold text-[var(--text-primary)]">
            {count} subagentes em paralelo
          </span>
        </div>
        <span className="rounded bg-white/5 px-1.5 py-0.5 text-[10px] text-[var(--text-muted)]">
          {running ? 'Em execução' : 'Concluídos'}
        </span>
      </div>
      <div className="space-y-1.5">{children}</div>
    </div>
  )
}

function PacedMarkdownBlock({
  content,
  streaming,
  conversationId,
  client,
  onPreview,
}: {
  content: string
  streaming: boolean
  conversationId?: string
  client?: ApiClient
  onPreview?: WorkspaceFilePreviewHandler
}) {
  const { reduceMotion } = useTheme()
  const paced = usePacedReveal(content, { streaming, reduceMotion })
  return (
    <MarkdownMessage
      content={paced}
      conversationId={conversationId}
      client={client}
      onPreview={onPreview}
    />
  )
}

/**
 * One assistant turn, told in order: narration and the action it triggered,
 * back to back, instead of the finished text followed by a replayed log.
 */
export const TurnTimeline = memo(function TurnTimeline({
  items,
  events,
  conversationId,
  client,
  userInitial = 'V',
  defaultProvider,
  defaultModelId,
  models,
  mode,
  permissionMode,
  turnCompleted = false,
  turnStartedAt = null,
  turnFinishedAt = null,
  dockActive = false,
  onPreview,
  onOpenFile,
  openQuestionTurnIds,
  onAnswer,
  onMcpApprove,
  onMcpDecline,
  onPluginApprove,
  onPluginDecline,
  onToolPermission,
  onCodeSessionAccept,
  onCodeSessionDecline,
  onRewindTurn,
  onOpenRewindTurn,
  onApprovePlanAcceptEdits,
  onApprovePlanAskPermissions,
  onRequestPlanChanges,
  onApproveAcceptEdits,
  onApproveAskPermissions,
  onRequestChanges,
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
  showInlineAgentMessages = false,
  subagentDisplayMode = 'inline',
}: TurnTimelineProps) {
  const hideSubagentsInChat = subagentDisplayMode === 'background'
  const [confirmingRewind, setConfirmingRewind] = useState(false)
  const [rewinding, setRewinding] = useState(false)
  const [rewound, setRewound] = useState(false)
  const [rewindError, setRewindError] = useState<string | null>(null)
  const codeSessionContext = useMemo(
    () => ({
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
    }),
    [
      agentMessages,
      agentProgress,
      client,
      defaultModelId,
      defaultProvider,
      friendDeliveries,
      models,
      onAgentMessageSent,
      onAskAgentToResolveMerge,
      onOpenTargetConversation,
      onOpenWorktree,
    ],
  )

  const hasLegacyCodeModeStarted = useMemo(
    () => Boolean(events?.some((ev) => ev.type === 'code_mode.started')),
    [events],
  )

  const resolvedItems: TimelineRenderItem[] = useMemo(() => {
    if (items) return items
    if (!events) return []
    const enriched = enrichEventsWithStartedMetadata(events)
    const groups = summarizeActivities(enriched)
    return groups.map((group, groupIdx) => {
      const firstEv = group.events[0]
      if (
        firstEv &&
        (firstEv.type === 'agent.thought_delta' || firstEv.type === 'AGENT_THOUGHT_DELTA')
      ) {
        const content = group.events
          .map((ev) => {
            const detail = ev.detail && ev.detail !== 'Pensando' ? ev.detail : undefined
            return String(
              ev.payload?.delta ?? ev.delta ?? ev.content ?? ev.payload?.content ?? detail ?? '',
            )
          })
          .join('')
        const lastEv = group.events[group.events.length - 1] ?? firstEv
        const thoughtId = `thought:${firstEv.originEventId ?? firstEv.eventId ?? group.id}`
        const isCompletedThought =
          turnCompleted || groupIdx < groups.length - 1 || group.state === 'completed'
        return {
          id: thoughtId,
          kind: 'thought' as const,
          thought: {
            id: thoughtId,
            turnId: firstEv.turnId,
            content,
            status: (isCompletedThought ? 'completed' : 'streaming') as 'streaming' | 'completed',
            startedAt: firstEv.occurredAt,
            endedAt: lastEv.endedAt ?? lastEv.occurredAt,
          },
          group,
        }
      }
      if (firstEv && isUserQueuedInputEvent(firstEv)) {
        const queueId = typeof firstEv.payload?.queue_id === 'string' ? firstEv.payload.queue_id : undefined
        const content = typeof firstEv.payload?.queued_text === 'string' ? firstEv.payload.queued_text.trim() : ''
        const attachments = extractQueuedInputAttachments(firstEv)
        return {
          id: `user-msg:${queueId ?? firstEv.eventId}`,
          kind: 'user_message' as const,
          content,
          attachments,
          ...(queueId ? { queueId } : {}),
          ...(firstEv.occurredAt ? { occurredAt: firstEv.occurredAt } : {}),
        }
      }
      return {
        id: `activity:${group.id}:${firstEv?.originEventId ?? firstEv?.eventId ?? '0'}`,
        kind: 'activity' as const,
        group,
      }
    })
  }, [items, events, turnCompleted])

  const primaryAgentId = useMemo(() => {
    // The main agent is the root of the delegation tree: some event names it
    // as parent and no event gives it a parent. A subagent event that arrives
    // without parent_agent_id (code-mode validation, for one) must not win just
    // because it came first, or every action of the main agent looks delegated.
    const parentIds = new Set<string>()
    const delegatedIds = new Set<string>()
    for (const item of resolvedItems) {
      if (item.kind !== 'activity') continue
      for (const ev of item.group.events) {
        if (ev.parentAgentId) {
          parentIds.add(ev.parentAgentId)
          if (ev.agentId) delegatedIds.add(ev.agentId)
        }
      }
    }
    for (const parentId of parentIds) {
      if (!delegatedIds.has(parentId)) return parentId
    }
    for (const item of resolvedItems) {
      if (item.kind !== 'activity') continue
      for (const ev of item.group.events) {
        if (!ev.parentAgentId && ev.type !== 'agent.created' && ev.agentId) {
          return ev.agentId
        }
      }
    }
    for (const item of resolvedItems) {
      if (item.kind !== 'activity') continue
      for (const ev of item.group.events) {
        if (ev.parentAgentId) {
          return ev.parentAgentId
        }
      }
    }
    return null
  }, [resolvedItems])

  const hasSubagentGroups = useMemo(
    () =>
      resolvedItems.some(
        (item) =>
          item.kind === 'activity' &&
          item.group.kind === 'tool' &&
          !item.group.id.startsWith('code-mode:') &&
          (item.group.events.some((ev) => Boolean(ev.parentAgentId)) ||
            Boolean(primaryAgentId && item.group.agentId && item.group.agentId !== primaryAgentId)),
      ),
    [primaryAgentId, resolvedItems],
  )

  const liveRunningSubagents = useRunningSubagents(conversationId, hasSubagentGroups)

  const lastSubagentGroupKeyByAgentId = useMemo(() => {
    const map = new Map<string, string>()
    for (const item of resolvedItems) {
      if (item.kind !== 'activity' || !item.group.agentId) continue
      const firstEv = item.group.events[0]
      if (!firstEv) continue
      const isSubGroup =
        item.group.kind === 'tool' &&
        !item.group.id.startsWith('code-mode:') &&
        (item.group.events.some((ev) => Boolean(ev.parentAgentId)) ||
          Boolean(primaryAgentId && item.group.agentId && item.group.agentId !== primaryAgentId))
      if (!isSubGroup) continue
      const key = firstEv.originEventId ?? firstEv.eventId ?? item.group.id
      map.set(item.group.agentId, key)
    }
    return map
  }, [primaryAgentId, resolvedItems])

  const isGroupLiveSubagentRunning = (group: ActivityGroup): boolean => {
    if (group.failed) return false
    if (!turnCompleted && group.events.some((ev) => resolveVisualStatus(ev) === 'running')) {
      return true
    }
    if (!group.agentId || !liveRunningSubagents.has(group.agentId)) return false
    const firstEv = group.events[0]
    const key = firstEv?.originEventId ?? firstEv?.eventId ?? group.id
    return lastSubagentGroupKeyByAgentId.get(group.agentId) === key
  }

  const modifiedTurnId = turnModifiedTurnId(resolvedItems)
  const canShowRewind = Boolean(modifiedTurnId && (onOpenRewindTurn || onRewindTurn || (client && conversationId)))

  const handleOpenFile = (path: string) => {
    onOpenFile?.(path)
    if (onPreview) {
      onPreview({
        conversationId: conversationId ?? '',
        path,
        name: path.split('/').at(-1),
      })
    }
  }

  async function handleRewind() {
    if (!modifiedTurnId || rewinding || rewound) return
    setRewinding(true)
    setRewindError(null)
    try {
      if (onRewindTurn) {
        await onRewindTurn(modifiedTurnId)
      } else if (client && conversationId) {
        await rewindTurn(client, conversationId, modifiedTurnId)
      }
      setRewound(true)
      setConfirmingRewind(false)
    } catch (error) {
      const message =
        error instanceof Error && error.message
          ? error.message
          : 'Não foi possível reverter as alterações deste turno.'
      setRewindError(message)
      setConfirmingRewind(false)
    } finally {
      setRewinding(false)
    }
  }

  function renderPlanApproval(event: ConversationActivityEvent, group?: ActivityGroup): ReactNode {
    const { planPath, planContent } = extractPlanApprovalDetails(event)

    const approveAcceptHandler = onApprovePlanAcceptEdits ?? onApproveAcceptEdits
    const approveAskHandler = onApprovePlanAskPermissions ?? onApproveAskPermissions
    const requestChangesHandler = onRequestPlanChanges ?? onRequestChanges

    const isEventSettled =
      turnCompleted ||
      event.state === 'completed' ||
      event.state === 'failed' ||
      event.state === 'cancelled' ||
      event.status === 'completed' ||
      event.status === 'succeeded' ||
      event.status === 'failed' ||
      event.status === 'cancelled' ||
      group?.state === 'completed' ||
      group?.state === 'failed' ||
      group?.state === 'cancelled' ||
      (openQuestionTurnIds !== undefined &&
        typeof event.turnId === 'string' &&
        event.turnId.length > 0 &&
        !openQuestionTurnIds.has(event.turnId))

    return (
      <PlanApprovalCard
        key={event.originEventId ?? event.eventId}
        planPath={planPath}
        planContent={planContent}
        disabled={isEventSettled}
        onApproveAcceptEdits={() => {
          void approveAcceptHandler?.(event)
        }}
        onApproveAskPermissions={() => {
          void approveAskHandler?.(event)
        }}
        onRequestChanges={
          requestChangesHandler
            ? (feedback) => {
                void requestChangesHandler(feedback, event)
              }
            : undefined
        }
      />
    )
  }

  function renderCodeToolSequence(toolEvents: ConversationActivityEvent[]): ReactNode[] {
    const nodes: ReactNode[] = []
    const openFileHandler = onOpenFile || onPreview ? handleOpenFile : undefined
    let normalBatch: ConversationActivityEvent[] = []
    let index = 0

    const flushNormalBatch = () => {
      if (normalBatch.length === 0) return
      if (normalBatch.length === 1) {
        const single = normalBatch[0]
        nodes.push(
          <CodeToolCallBlock
            key={single.originEventId ?? single.eventId}
            event={single}
            onOpenFile={openFileHandler}
            defaultDiffOpen={hasLegacyCodeModeStarted}
          />,
        )
      } else if (hasLegacyCodeModeStarted) {
        for (const item of normalBatch) {
          nodes.push(
            <CodeToolCallBlock
              key={item.originEventId ?? item.eventId}
              event={item}
              onOpenFile={openFileHandler}
              defaultDiffOpen={true}
            />,
          )
        }
      } else {
        const firstInBatch = normalBatch[0]
        nodes.push(
          <CodeToolBatch
            key={`tool-batch:${firstInBatch.originEventId ?? firstInBatch.eventId}`}
            events={normalBatch}
            onOpenFile={openFileHandler}
          />,
        )
      }
      normalBatch = []
    }

    while (index < toolEvents.length) {
      const current = normalizeCodeToolEvent(toolEvents[index], turnCompleted)

      if (current.type === 'process.exited') {
        const procRun: ConversationActivityEvent[] = [current]
        let lookahead = index + 1
        while (lookahead < toolEvents.length) {
          const candidate = normalizeCodeToolEvent(toolEvents[lookahead], turnCompleted)
          if (candidate.type === 'process.exited') {
            procRun.push(candidate)
            lookahead += 1
          } else {
            break
          }
        }
        flushNormalBatch()
        if (procRun.length > 2) {
          nodes.push(
            <RepeatedToolFailureGroup
              key={`proc-group:${procRun[0].originEventId ?? procRun[0].eventId}`}
              events={procRun}
              toolLabel="Processo"
              onOpenFile={openFileHandler}
            />,
          )
        } else {
          for (const procEv of procRun) {
            nodes.push(
              <CodeToolCallBlock
                key={procEv.originEventId ?? procEv.eventId}
                event={procEv}
                onOpenFile={openFileHandler}
                defaultDiffOpen={hasLegacyCodeModeStarted}
              />,
            )
          }
        }
        index = lookahead
        continue
      }

      const currentStatus = resolveVisualStatus(current)
      const currentSig = formatToolSignature(current)

      if (currentStatus === 'failed') {
        const failedRun: ConversationActivityEvent[] = [current]
        let lookahead = index + 1
        while (lookahead < toolEvents.length) {
          const candidate = normalizeCodeToolEvent(toolEvents[lookahead], turnCompleted)
          const candidateStatus = resolveVisualStatus(candidate)
          const candidateSig = formatToolSignature(candidate)
          if (candidateStatus === 'failed' && candidateSig.verb === currentSig.verb) {
            failedRun.push(candidate)
            lookahead += 1
          } else {
            break
          }
        }

        if (failedRun.length > 2) {
          flushNormalBatch()
          nodes.push(
            <RepeatedToolFailureGroup
              key={`fail-group:${failedRun[0].originEventId ?? failedRun[0].eventId}`}
              events={failedRun}
              toolLabel={currentSig.verb}
              onOpenFile={openFileHandler}
            />,
          )
          index = lookahead
          continue
        }
      }

      normalBatch.push(current)
      index += 1
    }

    flushNormalBatch()
    return nodes
  }

  function isSubagentActivityGroup(group: ActivityGroup): boolean {
    return isSubagentActivityGroupForPrimary(group, primaryAgentId)
  }

  function maybeWrapSubagentGroup(group: ActivityGroup, content: ReactNode): ReactNode {
    if (!content) return null
    const first = group.events[0]
    if (!first) return content
    if (!isSubagentActivityGroup(group)) return content

    const subagentLabel =
      group.agentName ||
      first.agentName ||
      group.events.find((ev) => ev.agentName)?.agentName ||
      group.agentId
    const realToolEvents = group.events.filter(
      (ev) => ev.kind === 'tool' && !isWaitingModelEvent(ev),
    )
    const nonWaitingEvents = group.events.filter((ev) => !isWaitingModelEvent(ev))
    const toolCount =
      realToolEvents.length > 0
        ? realToolEvents.length
        : nonWaitingEvents.length
    const failedToolCount = realToolEvents.filter(
      (ev) => ev.state === 'failed' || ev.status === 'failed' || ev.type === 'tool.failed',
    ).length
    const isSubagentRunning = isGroupLiveSubagentRunning(group)
    const relatedEvents = [
      ...group.events,
      ...(events ?? []).filter(
        (ev) =>
          ev.type === 'agent.message_sent' &&
          typeof ev.payload?.to_agent_id === 'string' &&
          ev.payload.to_agent_id === group.agentId,
      ),
    ]
    const rawAccessMode = relatedEvents
      .map((ev) => (typeof ev.payload?.access_mode === 'string' ? ev.payload.access_mode.trim().toLowerCase() : ''))
      .find((val) => val === 'prompt_only' || val === 'read_only')
    const subagentAccessMode: 'prompt_only' | 'read_only' | null =
      rawAccessMode === 'prompt_only' || rawAccessMode === 'read_only' ? rawAccessMode : null
    const subagentAttachmentCount = relatedEvents.reduce((acc, ev) => {
      const raw = ev.payload?.attachment_count
      return typeof raw === 'number' && Number.isFinite(raw) && raw > acc ? raw : acc
    }, 0)

    return (
      <SubagentTaskContainer
        agentId={group.agentId}
        agentName={subagentLabel}
        count={toolCount}
        failedCount={failedToolCount}
        failed={group.failed}
        running={isSubagentRunning}
        accessMode={subagentAccessMode}
        attachmentCount={subagentAttachmentCount}
      >
        {content}
        {group.agentId && agentProgress?.[group.agentId] && (
          <AgentProgressRow
            progress={agentProgress[group.agentId]}
            conversationId={conversationId}
            client={client}
            compact
          />
        )}
        {showInlineAgentMessages &&
          conversationId &&
          group.agentId &&
          (isSubagentRunning || (agentMessages?.[group.agentId]?.length ?? 0) > 0) && (
            <AgentMessageBox
              conversationId={conversationId}
              agentId={group.agentId}
              agentName={subagentLabel}
              running={isSubagentRunning}
              client={client}
              liveMessages={agentMessages?.[group.agentId]}
              onMessageSent={onAgentMessageSent}
              compact
            />
          )}
      </SubagentTaskContainer>
    )
  }

  function renderToolPermissionTimelineNode(
    event: ConversationActivityEvent,
    group: ActivityGroup,
  ): ReactNode {
    if (isPlanApprovalEvent(event, permissionMode)) {
      return renderPlanApproval(event, group)
    }

    const perm = event.toolPermission as
      | (NonNullable<ConversationActivityEvent['toolPermission']> & {
          state?: 'pending' | 'allowed' | 'denied'
        })
      | undefined
    const permState =
      perm?.state ??
      (event.state === 'completed'
        ? 'allowed'
        : event.state === 'failed' || event.state === 'cancelled'
          ? 'denied'
          : 'pending')
    const toolLabel = formatPermissionReceiptLabel(event)

    if (permState === 'allowed') {
      return (
        <div
          key={event.originEventId ?? event.eventId}
          className="perm-receipt perm-receipt--allowed"
          data-testid="perm-receipt-allowed"
        >
          ✓ Permissão concedida · {toolLabel}
        </div>
      )
    }

    if (permState === 'denied') {
      return (
        <div
          key={event.originEventId ?? event.eventId}
          className="perm-receipt perm-receipt--denied"
          data-testid="perm-receipt-denied"
        >
          ✕ Permissão negada · {toolLabel}
        </div>
      )
    }

    return (
      <div key={event.originEventId ?? event.eventId}>
        <div
          className="perm-receipt perm-receipt--pending"
          data-testid="perm-receipt-pending"
        >
          ⏳ Aguardando permissão: {toolLabel}
        </div>
        {!dockActive &&
          renderActivityGroup(
            { ...group, count: 1, events: [event] },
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
            codeSessionContext,
          )}
      </div>
    )
  }

  function renderTimelineGroup(rawGroup: ActivityGroup): ReactNode {
    const group = hideSubagentsInChat
      ? filterGroupForBackgroundMode(rawGroup, primaryAgentId, permissionMode)
      : rawGroup
    if (!group) return null
    const first = group.events[0]
    if (!first) return null

    if (group.kind === 'artifact' && first.path && conversationId) {
      return (
        <WorkspaceFileCard
          reference={{ conversationId, path: first.path }}
          client={client}
          onPreview={onPreview}
        />
      )
    }

    const deliveredEvent = group.events.find((ev) => {
      const wf = ev.payload?.workspace_file
      return wf && typeof wf === 'object' && typeof (wf as Record<string, unknown>).path === 'string'
    })
    if (deliveredEvent && conversationId) {
      const wf = deliveredEvent.payload!.workspace_file as Record<string, unknown>
      const wfPath = String(wf.path)
      return (
        <WorkspaceFileCard
          reference={{ conversationId, path: wfPath }}
          client={client}
          onPreview={onPreview}
        />
      )
    }

    if (first.toolPermission) {
      return renderToolPermissionTimelineNode(first, group)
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
            {userInitial}
          </span>
          {content && <p>{content}</p>}
          {attachments.length > 0 && conversationId && (
            <MessageAttachments
              conversationId={conversationId}
              items={attachments}
              client={client}
              onPreview={onPreview}
            />
          )}
        </article>
      )
    }

    if (isGoalChipEvent(first)) {
      return (
        <div className="goal-chip" data-testid="goal-chip" data-type={first.type} role="status">
          {goalChipLabel(first)}
        </div>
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

    const reauthEvent = group.events.find((ev) => extractMcpReauthInfo(ev) !== null)
    const reauthInfo = reauthEvent ? extractMcpReauthInfo(reauthEvent) : null
    if (reauthEvent && reauthInfo) {
      return (
        <McpReauthCard
          info={reauthInfo}
          turnId={reauthEvent.turnId ?? ''}
          client={client}
          onRetryMcpTool={onRetryMcpTool}
        />
      )
    }

    const skillProposalEvent = group.events.find((ev) => extractSkillProposalInfo(ev) !== null)
    const skillProposalInfo = skillProposalEvent ? extractSkillProposalInfo(skillProposalEvent) : null
    if (skillProposalEvent && skillProposalInfo) {
      return <SkillProposalCard info={skillProposalInfo} client={client} />
    }

    const themeProposalEvent = [...group.events].reverse().find((ev) => extractThemeProposalInfo(ev) !== null)
    const themeProposalInfo = themeProposalEvent ? extractThemeProposalInfo(themeProposalEvent) : null
    if (themeProposalEvent && themeProposalInfo) {
      return <ThemeProposalCard proposal={themeProposalInfo} client={client} />
    }

    if (browserHumanHandoffEnabled) {
      const browserHandoffEvent = [...group.events].reverse().find((ev) => extractBrowserHandoffInfo(ev) !== null)
      const browserHandoffInfo = browserHandoffEvent ? extractBrowserHandoffInfo(browserHandoffEvent) : null
      if (browserHandoffEvent && browserHandoffInfo) {
        return (
          <BrowserHandoffCard
            info={browserHandoffInfo}
            conversationId={conversationId ?? ''}
            client={client}
            onOpenBrowserTab={onOpenBrowserTab}
          />
        )
      }
    }

    const friendDelivery = extractFriendDeliveryFromEvent(first)
    if (friendDelivery) {
      const resolved = friendDeliveries?.[friendDelivery.id] ?? friendDelivery
      return (
        <FriendDeliveryCard
          delivery={resolved}
          client={client}
          onOpenTarget={onOpenTargetConversation}
        />
      )
    }

    if (group.id.startsWith('pipeline:')) {
      return <PipelineRunCard group={group} />
    }

    if (group.id.startsWith('verifier:') || first.type.startsWith('verifier.')) {
      return <VerificationCard group={group} />
    }

    if (group.id.startsWith('merge:') || isMergeEvent(first)) {
      return (
        <MergeConflictCard
          group={group}
          conversationId={conversationId}
          client={client}
          onOpenWorktree={onOpenWorktree}
          onAskAgentToResolve={onAskAgentToResolveMerge}
        />
      )
    }

    // Retire the 5-stage purple CodeModeCard stepper from normal Code Mode turns,
    // while keeping plan approval and concrete file/command events.
    if (group.id.startsWith('code-mode:') || first.type.startsWith('code_mode.')) {
      const renderedNodes: ReactNode[] = []
      const seenPlanTurn = new Set<string>()
      let pendingCodeToolBatch: ConversationActivityEvent[] = []

      const flushCodeToolBatch = () => {
        if (pendingCodeToolBatch.length === 0) return
        renderedNodes.push(...renderCodeToolSequence(pendingCodeToolBatch))
        pendingCodeToolBatch = []
      }

      for (const event of group.events) {
        if (isPlanApprovalEvent(event, permissionMode)) {
          flushCodeToolBatch()
          const planKey = event.turnId ?? event.eventId
          if (!seenPlanTurn.has(planKey)) {
            seenPlanTurn.add(planKey)
            renderedNodes.push(renderPlanApproval(event, group))
          }
        } else if (event.toolPermission) {
          flushCodeToolBatch()
          renderedNodes.push(renderToolPermissionTimelineNode(event, group))
        } else if (isCodeToolEvent(event, mode, permissionMode)) {
          pendingCodeToolBatch.push(event)
        } else if (event.type === 'code_mode.unverified') {
          flushCodeToolBatch()
          renderedNodes.push(<UnverifiedNotice key={event.eventId} />)
        } else if (
          event.type === 'code_mode.completed_with_caveats' ||
          event.verification === 'completed_with_caveats'
        ) {
          flushCodeToolBatch()
          renderedNodes.push(<CaveatsNotice key={event.eventId} summary={event.summary} />)
        } else if (
          event.mcpApproval ||
          event.pluginApproval ||
          event.questions ||
          Boolean(event.codeSessionProposal)
        ) {
          flushCodeToolBatch()
          renderedNodes.push(
            <div key={event.originEventId ?? event.eventId}>
              {renderActivityGroup(
                { ...group, count: 1, events: [event] },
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
                codeSessionContext,
              )}
            </div>,
          )
        }
      }
      flushCodeToolBatch()
      return renderedNodes.length > 0 ? <>{renderedNodes}</> : null
    }

    const hasCodeOrPlanEvents = group.events.some(
      (event) => isPlanApprovalEvent(event, permissionMode) || isCodeToolEvent(event, mode, permissionMode),
    )

    if (hasCodeOrPlanEvents) {
      const nodes: ReactNode[] = []
      let pendingCodeToolBatch: ConversationActivityEvent[] = []

      const flushCodeToolBatch = () => {
        if (pendingCodeToolBatch.length === 0) return
        nodes.push(...renderCodeToolSequence(pendingCodeToolBatch))
        pendingCodeToolBatch = []
      }

      for (const event of group.events) {
        if (event.kind === 'artifact') continue
        if (isPlanApprovalEvent(event, permissionMode)) {
          flushCodeToolBatch()
          nodes.push(renderPlanApproval(event, group))
        } else if (event.toolPermission) {
          flushCodeToolBatch()
          nodes.push(renderToolPermissionTimelineNode(event, group))
        } else if (isCodeToolEvent(event, mode, permissionMode)) {
          pendingCodeToolBatch.push(event)
        } else {
          flushCodeToolBatch()
          nodes.push(
            <div key={event.originEventId ?? event.eventId}>
              {renderActivityGroup(
                { ...group, count: 1, events: [event] },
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
                codeSessionContext,
              )}
            </div>,
          )
        }
      }
      flushCodeToolBatch()
      return nodes.length > 0 ? maybeWrapSubagentGroup(group, <>{nodes}</>) : null
    }

    return maybeWrapSubagentGroup(
      group,
      renderActivityGroup(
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
        codeSessionContext,
      ),
    )
  }

  const workDurationLabel = turnCompleted ? formatTurnWorkDuration(turnStartedAt, turnFinishedAt) : null

  function isInterstitialSubagentWaveItem(
    candidate: TimelineRenderItem,
    hasRunningSubagentInWave = true,
  ): boolean {
    if (candidate.kind === 'activity') {
      if (isSubagentActivityGroup(candidate.group)) return false
      const firstEv = candidate.group.events[0]
      const isThoughtActivity =
        firstEv?.type === 'agent.thought_delta' || firstEv?.type === 'AGENT_THOUGHT_DELTA'
      const isMainAgentGroup =
        !candidate.group.agentId ||
        !primaryAgentId ||
        candidate.group.agentId === primaryAgentId
      if (isThoughtActivity && isMainAgentGroup && !hasRunningSubagentInWave) {
        return false
      }
      if (candidate.group.kind === 'agent') return true
      if (
        candidate.group.events.length > 0 &&
        candidate.group.events.every((ev) => isSubagentCoordinationOrWaitEvent(ev))
      ) {
        return true
      }
      if (
        candidate.group.kind === 'lifecycle' &&
        (candidate.group.events.some((ev) => Boolean(ev.parentAgentId)) ||
          Boolean(primaryAgentId && candidate.group.agentId && candidate.group.agentId !== primaryAgentId))
      ) {
        return true
      }
    }
    if (candidate.kind === 'thought') {
      const isMainThought =
        !candidate.group?.agentId ||
        !primaryAgentId ||
        candidate.group.agentId === primaryAgentId
      if (isMainThought && !hasRunningSubagentInWave) {
        return false
      }
      return true
    }
    return false
  }

  return (
    <div className="turn-timeline" data-testid="turn-timeline">
      {canShowRewind && (
        <header
          className="turn-timeline__header turn-timeline__action-bar flex flex-wrap items-center justify-between gap-2 pb-1 text-[11px] text-[var(--text-muted)]"
          data-testid="turn-timeline-header"
        >
          <span className="font-mono text-[11px]">Checkpoint disponível</span>
          <div className="flex flex-wrap items-center gap-1.5">
            {confirmingRewind && !rewound ? (
              <ProtectedSurface className="flex items-center gap-1.5" data-testid="rewind-confirm-bar">
                <span className="font-mono text-[11px] text-amber-300">Confirmar reversão?</span>
                <button
                  type="button"
                  data-testid="rewind-confirm-button"
                  disabled={rewinding}
                  onClick={() => void handleRewind()}
                  className="inline-flex items-center gap-1 rounded-md border border-rose-500/40 bg-rose-500/20 px-2 py-0.5 font-mono text-[11px] font-medium text-rose-200 hover:bg-rose-500/30 disabled:opacity-40 transition-colors"
                >
                  {rewinding ? 'Revertendo…' : 'Sim, reverter'}
                </button>
                <button
                  type="button"
                  data-testid="rewind-cancel-button"
                  disabled={rewinding}
                  onClick={() => setConfirmingRewind(false)}
                  className="inline-flex items-center rounded-md border border-[var(--border-subtle)] bg-[var(--surface-raised)]/70 px-2 py-0.5 font-mono text-[11px] text-[var(--text-secondary)] hover:bg-[var(--surface-hover)] disabled:opacity-40 transition-colors"
                >
                  Cancelar
                </button>
              </ProtectedSurface>
            ) : (
              <button
                type="button"
                className="turn-timeline__rewind-button inline-flex items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--surface-raised)]/70 px-2 py-0.5 font-mono text-[11px] text-[var(--text-secondary)] hover:border-[var(--accent-primary)] hover:bg-[var(--surface-hover)] hover:text-[var(--text-primary)] disabled:opacity-40 transition-colors"
                data-testid="rewind-turn-button"
                disabled={rewinding || rewound}
                onClick={() => {
                  if (onOpenRewindTurn && modifiedTurnId) {
                    onOpenRewindTurn(modifiedTurnId) // the picker shows every file that changes and asks
                    return
                  }
                  setRewindError(null)
                  setConfirmingRewind(true)
                }}
              >
                <span aria-hidden="true">↺</span>
                <span>{onOpenRewindTurn ? 'Voltar a este ponto…' : rewound ? 'Alterações revertidas' : rewinding ? 'Revertendo…' : 'Reverter alterações'}</span>
              </button>
            )}
          </div>
          {rewindError && (
            <div
              role="alert"
              data-testid="rewind-turn-error"
              className="w-full rounded-md border border-[color:var(--danger)]/30 bg-[color:var(--danger)]/15 px-2.5 py-1 font-mono text-xs text-[var(--danger)]"
            >
              {rewindError}
            </div>
          )}
        </header>
      )}
      {(() => {
        const timelineNodes: ReactNode[] = []
        let lastTextIndex = -1
        for (let i = 0; i < resolvedItems.length; i += 1) {
          if (resolvedItems[i].kind === 'text') lastTextIndex = i
        }
        let idx = 0
        while (idx < resolvedItems.length) {
          const item = resolvedItems[idx]
          if (hideSubagentsInChat) {
            if (item.kind === 'thought' && isSubagentThoughtHidden(item, primaryAgentId)) {
              idx += 1
              continue
            }
            if (
              item.kind === 'activity' &&
              isSubagentGroupHiddenInBackground(item.group, primaryAgentId, permissionMode)
            ) {
              idx += 1
              continue
            }
          }
          if (item.kind === 'activity' && isSubagentActivityGroup(item.group)) {
            const subagentWave: Array<{ id: string; group: ActivityGroup; node: ReactNode }> = []
            const interstitialAgentNodes: ReactNode[] = []
            let lookahead = idx
            while (lookahead < resolvedItems.length) {
              const candidate = resolvedItems[lookahead]
              if (candidate.kind === 'activity' && isSubagentActivityGroup(candidate.group)) {
                const rendered = renderTimelineGroup(candidate.group)
                if (rendered !== null) {
                  subagentWave.push({ id: candidate.id, group: candidate.group, node: rendered })
                }
                lookahead += 1
                continue
              }
              const candidateStartMs =
                candidate.kind === 'thought' && candidate.thought.startedAt
                  ? typeof candidate.thought.startedAt === 'number'
                    ? candidate.thought.startedAt
                    : Date.parse(candidate.thought.startedAt)
                  : Number.NaN
              const hasRunningSubagentInWave =
                subagentWave.length === 0 ||
                subagentWave.some(
                  (entry) =>
                    (!entry.group.failed &&
                      entry.group.events.some((ev) => resolveVisualStatus(ev) === 'running')) ||
                    (Number.isFinite(candidateStartMs) &&
                      entry.group.events.some((ev) => {
                        const evMs = ev.occurredAt ? Date.parse(ev.occurredAt) : Number.NaN
                        return Number.isFinite(evMs) && evMs > candidateStartMs
                      })),
                )
              if (
                isInterstitialSubagentWaveItem(candidate, hasRunningSubagentInWave) &&
                lookahead + 1 < resolvedItems.length
              ) {
                const nextNonInterstitial = resolvedItems
                  .slice(lookahead + 1)
                  .find((nextItem) => !isInterstitialSubagentWaveItem(nextItem, hasRunningSubagentInWave))
                if (nextNonInterstitial && nextNonInterstitial.kind === 'activity' && isSubagentActivityGroup(nextNonInterstitial.group)) {
                  if (candidate.kind === 'thought') {
                    interstitialAgentNodes.push(
                      <div key={candidate.id} className="turn-timeline__thought">
                        <ThoughtBlock thought={candidate.thought} turnCompleted={turnCompleted} />
                      </div>,
                    )
                  } else if (candidate.kind === 'activity' && candidate.group.kind === 'agent') {
                    const renderedAgent = renderTimelineGroup(candidate.group)
                    if (renderedAgent !== null) {
                      interstitialAgentNodes.push(
                        <div key={candidate.id} className="turn-timeline__activity">
                          {renderedAgent}
                        </div>,
                      )
                    }
                  }
                  lookahead += 1
                  continue
                }
              }
              break
            }
            timelineNodes.push(...interstitialAgentNodes)
            // One subagent shows up as several stretches when its work interleaves
            // with narration; the header counts agents, not stretches.
            const waveAgentCount = new Set(
              subagentWave.map((entry) => entry.group.agentId || entry.id),
            ).size
            if (waveAgentCount >= 2) {
              const anyRunning = subagentWave.some((entry) => isGroupLiveSubagentRunning(entry.group))
              timelineNodes.push(
                <ParallelSubagentsGroup
                  key={`parallel-subagents:${subagentWave[0].id}`}
                  count={waveAgentCount}
                  running={anyRunning}
                >
                  {subagentWave.map((entry) => (
                    <div key={entry.id} className="turn-timeline__activity">
                      {entry.node}
                    </div>
                  ))}
                </ParallelSubagentsGroup>,
              )
            } else {
              for (const entry of subagentWave) {
                timelineNodes.push(
                  <div key={entry.id} className="turn-timeline__activity">
                    {entry.node}
                  </div>,
                )
              }
            }
            idx = lookahead
            continue
          }
          if (item.kind === 'user_message') {
            timelineNodes.push(
              <article
                key={item.id}
                className="bubble bubble--user bubble--queued-delivered"
                data-testid="queued-user-message"
                data-queue-id={item.queueId}
              >
                <span className="chat__user-avatar" data-testid="user-message-avatar" aria-hidden="true">
                  {userInitial}
                </span>
                {item.content && <p>{item.content}</p>}
                {item.attachments.length > 0 && conversationId && (
                  <MessageAttachments
                    conversationId={conversationId}
                    items={item.attachments}
                    client={client}
                    onPreview={onPreview}
                  />
                )}
              </article>,
            )
            idx += 1
            continue
          }
          if (item.kind === 'thought') {
            timelineNodes.push(
              <div key={item.id} className="turn-timeline__thought">
                <ThoughtBlock thought={item.thought} turnCompleted={turnCompleted} />
              </div>,
            )
            idx += 1
            continue
          }
          if (item.kind === 'text') {
            const isSegmentStreaming = !turnCompleted && idx === lastTextIndex
            timelineNodes.push(
              <div
                key={item.id}
                className="turn-timeline__text"
                data-streaming={isSegmentStreaming ? 'true' : 'false'}
              >
                <PacedMarkdownBlock
                  content={item.content}
                  streaming={isSegmentStreaming}
                  conversationId={conversationId}
                  client={client}
                  onPreview={onPreview}
                />
              </div>,
            )
            idx += 1
            continue
          }
          const isStandaloneProcessExitedGroup = (group: ActivityGroup): boolean =>
            group.events.length > 0 &&
            group.events.every((ev) => ev.type === 'process.exited') &&
            !isSubagentActivityGroup(group)

          if (isStandaloneProcessExitedGroup(item.group)) {
            const procEvents: ConversationActivityEvent[] = [...item.group.events]
            let lookahead = idx + 1
            while (lookahead < resolvedItems.length) {
              const candidate = resolvedItems[lookahead]
              if (candidate.kind === 'activity' && isStandaloneProcessExitedGroup(candidate.group)) {
                procEvents.push(...candidate.group.events)
                lookahead += 1
              } else {
                break
              }
            }
            const renderedProcNodes = renderCodeToolSequence(procEvents)
            if (renderedProcNodes.length > 0) {
              timelineNodes.push(
                <div key={item.id} className="turn-timeline__activity">
                  {renderedProcNodes}
                </div>,
              )
            }
            idx = lookahead
            continue
          }

          const rendered = renderTimelineGroup(item.group)
          if (rendered !== null) {
            timelineNodes.push(
              <div key={item.id} className="turn-timeline__activity">
                {rendered}
              </div>,
            )
          }
          idx += 1
        }
        return timelineNodes
      })()}
      {workDurationLabel && (
        <div
          className="turn-timeline__work-duration font-mono text-[11px] text-[var(--text-secondary)] pt-1"
          data-testid="turn-work-duration"
        >
          {workDurationLabel}
        </div>
      )}
    </div>
  )
})
