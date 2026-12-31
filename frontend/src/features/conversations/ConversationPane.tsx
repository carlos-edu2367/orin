import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { Fragment, useCallback, useEffect, useLayoutEffect, useMemo, useReducer, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { Link, MemoryRouter, useInRouterContext, useLocation, useNavigate } from 'react-router-dom'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import {
  cancelConversation, deferConversationQueuedInput, getConversationSubagentMode, isPulseOrFriendMode, listConversations, moveConversationToProject, sendConversationAgentMessage, sendConversationMessage, setConversationSubagentMode, startConversationPreview, stopConversationAgent, updateConversationPermissionMode,
  type Conversation, type ConversationMessage, type ConversationMode, type MessageAttachment, type SubagentDisplayMode,
  } from '../../api/conversations'
import type { PulseInstance } from '../../api/pulses'
import { ApiError } from '../../api/errors'
import { copyTextToClipboard } from '../../utils/clipboard'
import { useProviderNames } from '../providers/useProviderNames'
import { isKeyboardCaptureEvent } from '../keybindings/keyboardCapture'
import { useCustomThemeState } from '../themes/customThemeStore'
import { publishConversationScope } from '../themes/runtime/scopeCache'
import { listCustomAgents } from '../../api/customAgents'
import { createProject, listProjects, type Project } from '../../api/projects'
import { listPluginCommands, type PluginCommand } from '../../api/plugins'
import { listSkills, type SkillSummary } from '../../api/skills'
import {
  AUTO_MODEL_ID,
  AUTO_PROVIDER,
  isProviderName,
  getVisionModelSetting,
  listProviderModels,
  type ProviderModel,
  type SelectionProvider,
  type VisionModelSetting,
} from '../../api/providers'
import { getSharedPoolStatus } from '../../api/sharedPool'
import { deleteUpload, uploadFile } from '../../api/uploads'
import {
  getCodeModeSettings, listWorkspaceFiles, manageConversationWorktree,
  type CodePermissionMode,
} from '../../api/codeMode'
import { getEffectiveSettings, readBrowserHumanHandoffEnabled } from '../../api/settings'
import { attachWorkspaceFolder, detachWorkspaceFolder, inspectWorkspaceFolder, type WorkspaceState } from '../../api/workspace'
import { CommandPalette } from '../../components/CommandPalette'
import { ModelPicker } from '../../components/ModelPicker'
import { OrinActivityCenter } from '../../components/OrinActivityCenter'
import {
  enqueueMessage, forkConversation, getFileHistory, listCommandCatalog, listQueue, removeQueued, renameConversation, rewindCode,
  rewindMessage, runShell, TOO_LARGE_TO_BACK_UP, type CatalogCommand, type FileHistoryItem, type QueuedInput,
} from '../../api/sessionTools'
import { listProviderNames } from '../../api/customProviders'
import { QueuePanel } from './QueuePanel'
import { ConversationGrantsBar } from './ConversationGrantsBar'
import { RewindPicker, type RewindMode } from './RewindPicker'
import {
  CodeWorkbenchPanel,
  type CodeWorkbenchFileItem,
  type CodeWorkbenchTerminalEntry,
  type CodeWorkbenchTab,
} from './CodeWorkbenchPanel'
import { PaneSplitter } from './PaneSplitter'
import { useChatPaneWidth } from './useChatPaneWidth'
import { normalizeWorkbenchPath } from './workbenchTreeModel'
import { deriveFileChangeToken, derivePreviewFromEvents } from './workbenchPreview'
import { CommandInfoDialog } from '../commands/CommandInfoDialog'
import { useChatCommands, type InfoPanel } from '../commands/useChatCommands'
import { extractTrailingGoal } from '../pipelines/pipelineCommands'
import { OverviewPanel } from '../overview/OverviewPanel'
import { WorkspaceNavigation } from '../projects/WorkspaceNavigation'
import { PreferencesModal } from '../settings/PreferencesModal'
import { ActivityStream } from './ActivityStream'
import { AgentPulse, modeFromEvents, pulseDetailFromEvents } from './AgentPulse'
import { ChatLiveStatusBar } from './ChatLiveStatusBar'
import { isMainAgentId, useRunningSubagents, useSubagentHealth } from './liveSubagentsStore'
import {
  attachUserScrollIntentListeners,
  clearUserScrollUpIntent,
  createScrollGuardState,
  evaluateScrollEvent,
  hasActiveUserScrollUpIntent,
  isSmoothScrollingToBottom,
  markSmoothScrollToBottom,
  syncScrollGuardMetrics,
} from './chatAutoScroll'
import { attachmentNotice } from './attachmentNotice'
import { pendingMessageId } from './pendingMessageId'
import {
  CodePermissionDock,
} from './CodePermissionDock'
import { Composer } from './Composer'
import type { MentionAgent } from './FileMentionPicker'
import { usePulseLive } from '../pulse/PulseLiveContext'
import { PulseStudioDrawer } from '../pulse/PulseStudioDrawer'
import {
  awaitingUserCount,
  derivePulseSemanticState,
  emitPulseUpdatedEvent,
  pulseAvatarLayoutId,
} from '../pulse/pulseNavigation'
import {
  extractLiveWorkingDetail,
  findExecutingTurnId,
  useLivePulseAvatarState,
} from '../pulse/pulseAvatarState'
import { PulseChatHero } from './PulseChatHero'
import { LiveVoiceQuickSettings } from './LiveVoiceQuickSettings'
import { LiveVoiceStage } from './LiveVoiceStage'
import { CodeSessionLiveCard } from './CodeSessionLiveCard'
import { ChatHeaderCenterPill, ChatHeaderLeft, ChatHeaderRight } from './header'
import { getPendingBrowserHandoffKey } from './BrowserHandoffCard'
import { ChatMessageRow } from './ChatMessageRow'
import { PushNotificationToast, type PushNotice } from './PushNotificationToast'
import { StatusLineBar } from './StatusLineBar'
import { TasksPanel } from './TasksPanel'
import { SceneView, type SceneAgentControlResult } from './scene/SceneView'
import { TranscriptView } from './TranscriptView'
import { useKeybindingHandlers } from '../keybindings/engine'
import { createPortal } from 'react-dom'
import { useTheme } from '../../app/ThemeContext'
import { useUserPreferences } from '../../app/UserPreferencesContext'
import { useWorkspaceShellContext, useWorkspaceShellSlots } from '../../app/WorkspaceShellContext'
import { useI18n } from '../../i18n'
import { formatPulseTimestampDivider, shouldShowPulseTimestampDivider } from './pulseChatDate'
import './pulseChat.css'
import '../../styles/conversationPane.css'
import { createConversationNoticeScheduler, type ConversationNoticeScheduler } from '../notifications/replyNotice'
import { notifySystem, windowIsAway } from '../notifications/systemNotify'
import { TurnTimeline } from './TurnTimeline'
import { WorkspaceFilePreview, type WorkspaceFileReference } from './WorkspaceFileCard'
import { activityReducer, createActivityState } from './activityReducer'
import { GoalBanner } from '../pipelines/GoalBanner'
import { ClaudeCliOutdatedBanner } from './ClaudeCliOutdatedBanner'
import { PipelineProjectionContext } from '../pipelines/PipelineRunCard'
import { isGoalEvent } from '../pipelines/pipelineProjection'
import { applyAgentMessageEvent, recordOptimisticAgentMessage, type AgentMessagesState } from './agentMessages'
import { reduceAgentProgressEvents } from './agentTree'
import { applyFriendDeliveryStatusEvent, type FriendDeliveryItem } from './FriendDeliveryCard'
import { formatTurnWorkDuration } from './activitySummary'
import type { ConversationActivityEvent, StructuredPatchHunk } from './activityTypes'
import { resolveTurnId } from './turnTimelineFold'
import { INITIAL_MESSAGE_WINDOW, useConversationStream } from './hooks/useConversationStream'
import { useChatApprovals } from './hooks/useChatApprovals'
import { useChatVoiceAndScene } from './hooks/useChatVoiceAndScene'
import {
  isQueuedAnswerMessage,
  isQueuedInputEvent,
  queuedInputId,
  useTurnProjection,
} from './hooks/useTurnProjection'
import { rootTerminalTurns as computeRootTerminalTurns, terminalConversationState } from './turnLiveness'
import { BtwCard } from './BtwCard'
import { useBtwChatControls, useBtwSession } from './useBtwSession'
import { useComposerAttachments } from './useComposerAttachments'
import { conversationDraftKey, useComposerDraft } from './useComposerDraft'
import { useEffortSelection } from './useEffortSelection'
import { useCliAccounts } from './useCliAccounts'
import { useSubscriptionQuota } from './useSubscriptionQuota'
import { StickyUserMessage } from './StickyUserMessage'
import { PinnedSessionTabs } from '../sessions/PinnedSessionTabs'
import {
  ACTIVE_SESSION_STATES,
  getSyncedSessionState,
  notifyConversationsUpdated,
  plainTitle,
  updateSessionState,
  useSessionStore,
} from '../sessions/sessionStore'
import {
  beginConversationLoadPriority,
  reportConversationBackgroundActivity,
} from '../sessions/sessionBackgroundActivity'

const TOOL_CAPABILITY_NAMES = new Set(['tools', 'tool_use', 'function_calling'])
const MAX_MESSAGE_CHARACTERS = 16000

function buildOversizedPromptMessage(rawText: string): string {
  const firstLine = rawText
    .split(/\r?\n/)
    .filter((line) => !line.trim().startsWith('```'))
    .map((line) => line.replace(/^[#*>\-\s`]+/, '').trim())
    .find((line) => line.length > 0)
  const prefix = firstLine ? `${firstLine.slice(0, 72)} — ` : ''
  return `${prefix}Enviei o prompt completo no arquivo prompt.txt anexado. Siga as instruções contidas nele.`
}
const EMPTY_TURN_IDS: ReadonlySet<string> = new Set()

/** Mirrors the worker's own `_model_calls_tools`: an unrefreshed catalog must not silently disable tools. */
function modelCallsTools(capabilities: string[]): boolean {
  return capabilities.length === 0 || capabilities.some((item) => TOOL_CAPABILITY_NAMES.has(item.toLowerCase()))
}

/**
 * Mirrors `choose_vision_model` (`src/agentos/reading/selection.py`): what the
 * person chose, then the conversation's own provider, then a local Ollama,
 * then anything else. Only used to name the model in the composer's notice.
 */
function chooseVisionModel(candidates: ProviderModel[], turnProvider: string, override: VisionModelSetting | null): ProviderModel | null {
  if (candidates.length === 0) return null
  if (override?.provider && override.modelId) {
    const chosen = candidates.find((item) => item.provider === override.provider && item.model_id === override.modelId)
    if (chosen) return chosen
  }
  const sameProvider = candidates.find((item) => item.provider === turnProvider)
  if (sameProvider) return sameProvider
  const local = candidates.find((item) => item.provider === 'ollama')
  if (local) return local
  return candidates[0]
}

const MANAGED_WORKSPACE: WorkspaceState = { kind: 'managed', path: null, folderName: null, scope: 'chat', projectName: null }

const RUNNING_STATES = new Set(['queued', 'starting', 'running', 'streaming', 'cancelling'])


function asProviderName(value: string): SelectionProvider | null {
  if (value === AUTO_PROVIDER) return AUTO_PROVIDER
  return isProviderName(value) ? value : null
}

/**
 * The conversation itself.
 *
 * Messages and the agent's activity share one column and one scroll, because
 * what the agent did is part of the answer, not a side panel. The live text is
 * assembled from the stream so a long reply appears as it is written, and the
 * durable snapshot reconciles it whenever the turn settles.
 */
export type ConversationPaneProps = {
  conversationId: string
  projectId?: string | null
  client?: ApiClient
  variant: 'page' | 'panel'
  className?: string
  panelHeader?: ReactNode
  onTitleChange?: (title: string) => void
  onRunningChange?: (running: boolean) => void
  placeholder?: string
  conversationPathOverride?: string
  pulseIdOverride?: string | null
}

const SUBAGENT_MODE_STORAGE_PREFIX = 'orin.subagentDisplayMode.'

function readCachedSubagentDisplayMode(conversationId: string): SubagentDisplayMode {
  if (!conversationId || typeof window === 'undefined') return 'background'
  try {
    const stored = window.localStorage.getItem(`${SUBAGENT_MODE_STORAGE_PREFIX}${conversationId}`)
    return stored === 'inline' ? 'inline' : 'background'
  } catch {
    return 'background'
  }
}

function writeCachedSubagentDisplayMode(conversationId: string, mode: SubagentDisplayMode): void {
  if (!conversationId || typeof window === 'undefined') return
  try {
    window.localStorage.setItem(`${SUBAGENT_MODE_STORAGE_PREFIX}${conversationId}`, mode)
  } catch {
    // Ignore storage quota or SecurityError in restricted environments.
  }
}

function isMainConversationEvent(ev: ConversationActivityEvent): boolean {
  if (ev.parentAgentId) return false
  if (typeof ev.payload?.parent_agent_id === 'string' && ev.payload.parent_agent_id.trim()) {
    return false
  }
  if (ev.type === 'agent.progress' || ev.type === 'agent.stalled') return false
  return isMainAgentId(ev.agentId)
}

export function ConversationPane(props: ConversationPaneProps) {
  const inRouter = useInRouterContext()
  if (!inRouter) {
    return (
      <MemoryRouter>
        <ConversationPaneInner {...props} />
      </MemoryRouter>
    )
  }
  return <ConversationPaneInner {...props} />
}

function ConversationPaneInner({
  conversationId,
  projectId: projectIdProp,
  client: clientProp,
  variant,
  className,
  panelHeader,
  onTitleChange,
  onRunningChange,
  placeholder: placeholderProp,
  conversationPathOverride,
  pulseIdOverride,
}: ConversationPaneProps) {
  const projectId = projectIdProp ?? undefined
  const isPanel = variant === 'panel'
  const location = useLocation()
  const navigate = useNavigate()
  const client = useMemo(() => clientProp ?? createBrowserApiClient(), [clientProp])
  const sessionStore = useSessionStore()
  const sessionTitles = sessionStore.titles
  const hasPinnedSessions = sessionStore.pinned.some((item) => !sessionStore.hidden.includes(item.id))
  const reduced = useReducedMotion()
  const customTheme = useCustomThemeState()

  const [conversation, setConversation] = useState<Conversation | null>(null)
  const [chats, setChats] = useState<Array<{ conversation_id: string; title: string; state: string }>>([])
  const [message, setMessage] = useState('')
  const submitInFlight = useRef(false) // W7-R13
  const composerTextRef = useRef('') // W7-R9: what the composer holds when an async send fails
  useEffect(() => { composerTextRef.current = message }, [message])
  const [codePermissionMode, setCodePermissionMode] = useState<CodePermissionMode>('ask_permissions')
  const [codeSystemNotifications, setCodeSystemNotifications] = useState(false)
  const [browserHumanHandoffEnabled, setBrowserHumanHandoffEnabled] = useState(false)
  const codeNoticePrefsRef = useRef({ notify_permissions: true, notify_completion: true, notification_sound: true })
  const [pushNotice, setPushNotice] = useState<PushNotice | null>(null)
  const shownNoticesRef = useRef(new Set<string>())
  const dismissPushNotice = useCallback(() => setPushNotice(null), [])
  const [workspaceDrawerOpen, setWorkspaceDrawerOpen] = useState(false)
  const [drawerFiles, setDrawerFiles] = useState<string[]>([])
  const [drawerSearchQuery, setDrawerSearchQuery] = useState('')
  const [decidedPlanKeys, setDecidedPlanKeys] = useState<Set<string>>(() => new Set())
  const [copiedMessageId, setCopiedMessageId] = useState<string | null>(null)
  const { attachments, onAttach, onRemoveAttachment, canSend: attachmentsReady, readyUploadIds, reset: resetAttachments } = useComposerAttachments(
    client,
    conversationId ? conversationDraftKey(conversationId) : null,
  )
  const [pendingUserMessage, setPendingUserMessage] = useState<ConversationMessage | null>(null)
  // ask_user batches answered inside a live (native) turn, by event id: the turn keeps running, so the turn
  // alone cannot say which of its questions is still open.
  const [answeredQuestionEventIds, setAnsweredQuestionEventIds] = useState<ReadonlySet<string>>(() => new Set())
  // Queue ids of texts sent here as an answer to an open in-turn question (from its card or the composer).
  const [answerQueueIds, setAnswerQueueIds] = useState<ReadonlySet<string>>(() => new Set())
  const [error, setError] = useState<string | null>(null)
  const [loadAttempt, setLoadAttempt] = useState(0)
  const [stopping, setStopping] = useState(false)
  // A successful cancel receipt is authoritative even while a stale snapshot
  // is in flight. Without this small local overlay, the server's short
  // cancelling window could put the pulse back into “Pensando” indefinitely.
  const [cancelledTurnIds, setCancelledTurnIds] = useState<Set<string>>(() => new Set())
  const [atBottom, setAtBottom] = useState(true)
  const [newActivityCount, setNewActivityCount] = useState(0)
  const [activity, dispatch] = useReducer(activityReducer, undefined, createActivityState)
  const [optimisticAgentMsgs, setOptimisticAgentMsgs] = useState<AgentMessagesState>({})
  const agentMessages = useMemo(() => activity.events.reduce(applyAgentMessageEvent, optimisticAgentMsgs), [activity.events, optimisticAgentMsgs])
  const agentProgress = useMemo(() => reduceAgentProgressEvents(activity.events), [activity.events])
  // The /goal strip reads again when a goal.* event arrives, when a turn starts or ends, and when the turn count changes.
  const lastGoalEventId = useMemo(() => [...activity.events].reverse().find(isGoalEvent)?.eventId ?? '', [activity.events])
  const goalRefreshKey = `${lastGoalEventId}:${activity.status}:${conversation?.turns.length ?? 0}`
  const friendDeliveries = useMemo(() => activity.events.reduce(applyFriendDeliveryStatusEvent, {} as Record<string, FriendDeliveryItem>), [activity.events])
  const handleAgentMessageSent = useCallback((item: { controlId: string; agentId: string; message: string }) => {
    setOptimisticAgentMsgs((prev) => recordOptimisticAgentMessage(prev, item))
  }, [])
  const openTargetConversation = useCallback((targetId: string) => { navigate(`/chats/${encodeURIComponent(targetId)}`) }, [navigate])
  const [previewReference, setPreviewReference] = useState<WorkspaceFileReference | null>(null)
  const closePreview = useCallback(() => setPreviewReference(null), [])
  // What the composer's attachment notice needs to know: the turn's own model
  // capabilities, and — only to name it in the notice — every vision-capable
  // model this user has plus the explicit override, the same inputs
  // `VisionModelSetting` already reads.
  const [turnModelCatalog, setTurnModelCatalog] = useState<ProviderModel | null>(null)
  const [visionCandidates, setVisionCandidates] = useState<ProviderModel[]>([])
  const [pluginCommands, setPluginCommands] = useState<PluginCommand[]>([])
  const [skills, setSkills] = useState<SkillSummary[]>([])
  // W7: the folder's own skills and commands, the answer panel of /help and /status, and command notices.
  const [catalogCommands, setCatalogCommands] = useState<CatalogCommand[]>([])
  const [infoPanel, setInfoPanel] = useState<InfoPanel | null>(null)
  const [commandNotice, setCommandNotice] = useState<string | null>(null)
  const [modelPickerSignal, setModelPickerSignal] = useState(0)
  const [agentMapOpenSignal, setAgentMapOpenSignal] = useState(0)
  const [inspectTarget, setInspectTarget] = useState<{
    conversationId: string
    agentId: string | null
  }>({ conversationId, agentId: null })
  const [subagentDisplayModeState, setSubagentDisplayModeState] = useState<{
    conversationId: string
    mode: SubagentDisplayMode
  }>(() => ({
    conversationId,
    mode: readCachedSubagentDisplayMode(conversationId),
  }))
  const [subagentModeLoading, setSubagentModeLoading] = useState(false)
  const [subagentModeStatus, setSubagentModeStatus] = useState<{
    conversationId: string
    loaded: boolean
    hasActiveWait: boolean
    runningSubagents: number
    stalledSubagents: number
    failedSubagents: number
  }>(() => ({
    conversationId,
    loaded: false,
    hasActiveWait: false,
    runningSubagents: 0,
    stalledSubagents: 0,
    failedSubagents: 0,
  }))
  const inspectAgentId =
    inspectTarget.conversationId === conversationId ? inspectTarget.agentId : null
  const subagentDisplayMode: SubagentDisplayMode =
    subagentDisplayModeState.conversationId === conversationId
      ? subagentDisplayModeState.mode
      : readCachedSubagentDisplayMode(conversationId)
  const activeSubagentModeStatus =
    subagentModeStatus.conversationId === conversationId
      ? subagentModeStatus
      : {
          conversationId,
          loaded: false,
          hasActiveWait: false,
          runningSubagents: 0,
          stalledSubagents: 0,
          failedSubagents: 0,
        }
  const [composerFocusSignal, setComposerFocusSignal] = useState(0)
  const btw = useBtwSession(client, conversationId)
  // W7 Batch D: the message queue, and the rewind picker with the file history it shows.
  const [queue, setQueue] = useState<QueuedInput[]>([])
  const [queueBusy, setQueueBusy] = useState(false)
  const [rewindState, setRewindState] = useState<{
    history: FileHistoryItem[]; busy: boolean; error: string | null
    initialMessageId?: string | null; unbackable?: string[]; unbackableFor?: string | null
  } | null>(null)
  const theme = useTheme()
  const { locale, t } = useI18n()
  const { resolvedExperienceMode, markDeveloperSignal } = useUserPreferences()
  const { insideShell: inWorkspaceShell, portalHosts, railCollapsed, toggleRail } = useWorkspaceShellContext()
  // W7 Batch D2: the background tasks panel and the detailed transcript (ctrl+o).
  const [tasksOpen, setTasksOpen] = useState(false)
  const [transcriptOpen, setTranscriptOpen] = useState(false)
  // W7: ctrl+t (desktop) hides or shows the agent's task list above the composer.
  const [todosHidden, setTodosHidden] = useState(false)
  useKeybindingHandlers('Global', {
    'app:toggleTranscript': () => setTranscriptOpen((open) => !open),
    'app:toggleTodos': () => setTodosHidden((hidden) => !hidden),
  })
  const [preferencesOpen, setPreferencesOpen] = useState(false)
  const liveVoiceOpenRef = useRef(false)
  const [visionSetting, setVisionSetting] = useState<VisionModelSetting | null>(null)
  const [chatProvider, setChatProvider] = useState<SelectionProvider | null>(null)
  const [sharedPoolReady, setSharedPoolReady] = useState(false)
  const [chatModelId, setChatModelId] = useState('')
  const [chatModels, setChatModels] = useState<ProviderModel[]>([])
  const [chatModelsLoading, setChatModelsLoading] = useState(false)
  const [chatModelsFailed, setChatModelsFailed] = useState(false)
  const [oversizedInput, setOversizedInput] = useState<{ text: string; attachments: string[] } | null>(null)
  const [sendingOversizedInput, setSendingOversizedInput] = useState(false)
  const scrollRef = useRef<HTMLDivElement>(null)
  const threadRef = useRef<HTMLDivElement>(null)
  const pinnedRef = useRef(true)
  const scrollGuardRef = useRef(createScrollGuardState())
  // Chat offset when the Cena opened, restored when the reader comes back.
  const chatScrollRestoreRef = useRef<{ conversationId: string; top: number } | null>(null)
  const pendingPrependScrollRef = useRef<{ scrollHeight: number; scrollTop: number; activityId?: number | null } | null>(null)
  const autoActivityBlockedIdRef = useRef<number | null>(null)
  const observedContentRef = useRef(new Set<string>())
  const observedConversationRef = useRef(conversationId)
  const userChangedPermissionRef = useRef(false)
  useEffect(() => {
    userChangedPermissionRef.current = false
    pendingPrependScrollRef.current = null
    autoActivityBlockedIdRef.current = null
  }, [conversationId])

  const conversationMode: ConversationMode = useMemo(() => {
    if (conversation?.mode === 'code') return 'code'
    if (conversation?.mode === 'pulse') return 'pulse'
    if (conversation?.mode === 'friend') return 'friend'
    if (conversation?.mode === 'chat') return 'chat'
    return conversation?.turns.some((turn) => turn.code_mode === 'code') ? 'code' : 'chat'
  }, [conversation?.mode, conversation?.turns])
  const isPulseConversation = isPulseOrFriendMode(conversationMode)
  // The event stream reads the mode through a ref, so a mode change does not reconnect it.
  const conversationModeRef = useRef(conversationMode)
  useEffect(() => { conversationModeRef.current = conversationMode }, [conversationMode])
  useEffect(() => {
    if (conversationMode === 'code') {
      markDeveloperSignal()
    }
  }, [conversationMode, markDeveloperSignal])
  useEffect(() => {
    if (isPanel || !conversation || conversation.conversation_id !== conversationId) return
    publishConversationScope(conversationId, conversationMode, { isPanel: false })
  }, [conversation, conversationId, conversationMode, isPanel])
  const projectIdRef = useRef<string | null>(projectId ?? null)
  useEffect(() => { projectIdRef.current = conversation?.project_id ?? projectId ?? null }, [conversation?.project_id, projectId])
  const pendingAttentionStateRef = useRef<{ conversationId: string; pending: boolean }>({
    conversationId,
    pending: false,
  })
  const noticeSchedulerRef = useRef<ConversationNoticeScheduler | null>(null)

  useEffect(() => {
    const scheduler = createConversationNoticeScheduler({
      dispatch: (notice) => notifySystem(notice),
      isAway: () => windowIsAway(),
      hasPendingAttention: (id) =>
        pendingAttentionStateRef.current.conversationId === id
        && pendingAttentionStateRef.current.pending,
    })
    noticeSchedulerRef.current = scheduler
    return () => {
      scheduler.dispose()
      if (noticeSchedulerRef.current === scheduler) {
        noticeSchedulerRef.current = null
      }
    }
  }, [])

  useEffect(() => {
    pendingAttentionStateRef.current = { conversationId, pending: false }
    if (!conversationId) return
    const handleReturn = () => {
      if (typeof document === 'undefined' || document.visibilityState === 'visible') {
        noticeSchedulerRef.current?.cancelConversation(conversationId)
      }
    }
    window.addEventListener('focus', handleReturn)
    document.addEventListener('visibilitychange', handleReturn)
    return () => {
      window.removeEventListener('focus', handleReturn)
      document.removeEventListener('visibilitychange', handleReturn)
      noticeSchedulerRef.current?.cancelConversation(conversationId)
    }
  }, [conversationId])

  const showOverview = !isPanel && location.pathname.endsWith('/overview')
  const defaultConversationPath = projectId === undefined
    ? `/chats/${encodeURIComponent(conversationId)}`
    : `/projects/${encodeURIComponent(projectId)}/chats/${encodeURIComponent(conversationId)}`
  const conversationPath = conversationPathOverride ?? defaultConversationPath

  const {
    loading,
    setLoading,
    loadFailure,
    hasOlderActivities,
    setHasOlderActivities,
    oldestActivityId,
    setOldestActivityId,
    loadingOlderActivities,
    hasOlderMessages,
    setHasOlderMessages,
    setOldestMessageSequence,
    loadingOlderMessages,
    setLoadingOlderMessages,
    hasMoreTurns,
    oldestTurnCursor,
    loadingOlderTurns,
    visibleMessageCount,
    setVisibleMessageCount,
    historicalMessageIds,
    setHistoricalMessageIds,
    loadingOlderRef,
    loadingOlderMessagesRef,
    loadSnapshot,
    loadOlderMessages,
    loadOlderTurns,
    loadOlderActivities,
  } = useConversationStream({
    client,
    conversationId,
    loadAttempt,
    codeSystemNotifications,
    dispatch,
    setConversation,
    setChats,
    setError,
    setCodePermissionMode,
    setPushNotice,
    terminalConversationState,
    scrollRef,
    pinnedRef,
    pendingPrependScrollRef,
    autoActivityBlockedIdRef,
    observedContentRef,
    userChangedPermissionRef,
    conversationModeRef,
    projectIdRef,
    pendingAttentionStateRef,
    noticeSchedulerRef,
    shownNoticesRef,
    codeNoticePrefsRef,
  })

  useEffect(() => {
    if (!loading) return
    return beginConversationLoadPriority()
  }, [loading])

  useEffect(() => {
    const controller = new AbortController()
    void getCodeModeSettings(client, controller.signal).then((settings) => {
      if (!controller.signal.aborted) {
        setCodeSystemNotifications(settings.system_notifications)
        codeNoticePrefsRef.current = {
          notify_permissions: settings.notify_permissions !== false,
          notify_completion: settings.notify_completion !== false,
          notification_sound: settings.notification_sound !== false,
        }
      }
    }).catch(() => undefined)
    void getEffectiveSettings(client, null, controller.signal).then((effective) => {
      if (!controller.signal.aborted) {
        setBrowserHumanHandoffEnabled(readBrowserHumanHandoffEnabled(effective))
      }
    }).catch(() => undefined)
    return () => controller.abort()
  }, [client])

  const changeCodePermissionMode = useCallback((next: CodePermissionMode) => {
    const previous = codePermissionMode
    userChangedPermissionRef.current = true
    setCodePermissionMode(next)
    setConversation((current) => (current ? { ...current, permission_mode: next } : current))
    const targetId = conversation?.conversation_id ?? conversationId
    if (targetId) {
      void updateConversationPermissionMode(client, targetId, next).catch(() => {
        setCodePermissionMode(previous)
        setConversation((current) => (current ? { ...current, permission_mode: previous } : current))
        setError('Não foi possível alterar o modo de permissão desta conversa.')
      })
    }
  }, [client, codePermissionMode, conversation?.conversation_id, conversationId])

  const fetchWorkspaceFiles = useCallback(async (query = '', limit = 100): Promise<string[]> => {
    if (!conversationId) return []
    try {
      return await listWorkspaceFiles(client, conversationId, query, limit)
    } catch (caught) {
      if (!(caught instanceof TypeError)) throw caught
      return await client.request({
        path: `/v1/conversations/${encodeURIComponent(conversationId)}/workspace-files`,
        query: { ...(query ? { query } : {}), limit },
        parse: (value) => {
          if (!value || typeof value !== 'object' || Array.isArray(value)) return []
          const data = value as Record<string, unknown>
          const raw = Array.isArray(data.items) ? data.items : Array.isArray(data.files) ? data.files : []
          return raw.filter((item): item is string => typeof item === 'string')
        },
      })
    }
  }, [client, conversationId])

  const toggleWorkspaceDrawer = useCallback(() => {
    setWorkspaceDrawerOpen((prev) => {
      const next = !prev
      if (next && conversationId) {
        void fetchWorkspaceFiles(drawerSearchQuery, 100)
          .then((files) => setDrawerFiles(files))
          .catch(() => setDrawerFiles([]))
      }
      return next
    })
  }, [conversationId, drawerSearchQuery, fetchWorkspaceFiles])

  const handleDrawerSearchChange = useCallback(async (query: string) => {
    setDrawerSearchQuery(query)
    if (!conversationId) return
    try {
      const files = await fetchWorkspaceFiles(query, 100)
      setDrawerFiles(files)
    } catch {
      setDrawerFiles([])
    }
  }, [conversationId, fetchWorkspaceFiles])

  const [worktreeIsolated, setWorktreeIsolated] = useState(false)
  const [worktreeBranch, setWorktreeBranch] = useState<string | null>(null)

  const searchWorkspaceFiles = useCallback(
    (query: string) => fetchWorkspaceFiles(query, 20),
    [fetchWorkspaceFiles],
  )

  // The person's own agents (Biblioteca › Agentes), offered by the `@` picker: `@name` asks for that agent.
  // Deferred until the initial conversation snapshot has loaded so picker metadata never competes
  // with GET /v1/conversations/{id} for the browser's HTTP/1.1 connection pool.
  const conversationLoaded = conversation !== null
  const visionCatalogLoadedRef = useRef(false)
  const [mentionAgents, setMentionAgents] = useState<MentionAgent[]>([])
  useEffect(() => {
    if (!conversationLoaded) return
    const controller = new AbortController()
    listCustomAgents(client, controller.signal)
      .then((agents) => {
        if (!controller.signal.aborted) {
          setMentionAgents(agents.filter((agent) => agent.enabled).map((agent) => ({ name: agent.name, description: agent.description })))
        }
      })
      .catch(() => { /* no agents to offer; the picker still lists files */ })
    return () => controller.abort()
  }, [client, conversationLoaded])

  const toggleWorktreeIsolation = useCallback((nextIsolated: boolean) => {
    setWorktreeIsolated(nextIsolated)
    void manageConversationWorktree(client, conversationId, {
      action: nextIsolated ? 'enter' : 'exit',
      enabled: nextIsolated,
    }).then((response) => {
      setWorktreeIsolated(response.active)
      setWorktreeBranch(response.worktree?.branch ?? null)
    }).catch(() => {
      setWorktreeIsolated(!nextIsolated)
    })
  }, [client, conversationId])


  // Fetched once after snapshot load, best-effort: slash invocations are a convenience only.
  // A failure here must never block an ordinary conversation.
  useEffect(() => {
    if (!conversationLoaded) return
    const controller = new AbortController()
    Promise.allSettled([
      listPluginCommands(client, controller.signal),
      listSkills(client, { limit: 100 }, controller.signal),
    ]).then(([commands, availableSkills]) => {
      if (controller.signal.aborted) return
      setPluginCommands(commands.status === 'fulfilled' ? commands.value : [])
      setSkills(availableSkills.status === 'fulfilled' ? availableSkills.value.items : [])
    })
    return () => controller.abort()
  }, [client, conversationLoaded])

  // W7: the skills and commands of this conversation's folder, for the `/` picker. Best-effort, like the above.
  useEffect(() => {
    if (!conversationId || !conversationLoaded) return
    let alive = true
    listCommandCatalog(client, conversationId)
      .then((value) => { if (alive) setCatalogCommands(value.commands) })
      .catch(() => { if (alive) setCatalogCommands([]) })
    return () => { alive = false }
  }, [client, conversationId, conversationLoaded])

  // A conversation opened by a rewind or /branch starts with the chosen message in the composer.
  const [prefillApplied, setPrefillApplied] = useState<string | null>(null)
  const prefill = (location.state as { prefill?: unknown } | null)?.prefill
  if (typeof prefill === 'string' && prefill && prefillApplied !== conversationId) {
    setPrefillApplied(conversationId)
    setMessage(prefill)
  }
  // Per-conversation draft: what was typed here survives a visit to another session. A send that
  // empties the composer forgets it; a failed send puts the text back and keeps it.
  useComposerDraft(conversationId ? conversationDraftKey(conversationId) : null, message, setMessage, {
    skipRestore: typeof prefill === 'string' && prefill.length > 0,
  })

  const refreshQueue = useCallback(async () => {
    if (!conversationId) return
    try {
      setQueue(await listQueue(client, conversationId))
    } catch {
      // The queue is a convenience: a failed refresh keeps the last list.
    }
  }, [client, conversationId])

  useEffect(() => {
    if (!commandNotice) return
    const timer = setTimeout(() => setCommandNotice(null), 5000)
    return () => clearTimeout(timer)
  }, [commandNotice])

  // The turn's own model capabilities, refetched whenever the conversation's
  // model changes. Best-effort: an unrefreshed or unreachable catalog leaves
  // this null, and the notice logic below treats that as "unknown" the same
  // way the worker's own capability check does.
  const provider = conversation?.provider
  const modelId = conversation?.model_id
  const effectiveChatProvider = chatProvider ?? asProviderName(provider ?? '')
  const effectiveChatModelId = chatProvider ? chatModelId : modelId ?? ''

  // Opening another conversation resets the picker, and the conversation's own
  // selection is adopted as soon as it loads. Both are derivations of props,
  // so they happen during render: an effect would paint one frame of the
  // previous conversation's model before correcting itself, and that flicker
  // sits in the most-used screen in the product.
  const [sceneOpen, setSceneOpen] = useState(false)
  const [teamPaused, setTeamPaused] = useState(false)
  const [workbenchOpen, setWorkbenchOpen] = useState(false)
  const [workbenchTab, setWorkbenchTab] = useState<CodeWorkbenchTab>('preview')
  const [browserHandoffOpenedForKey, setBrowserHandoffOpenedForKey] = useState<string | null>(null)
  const pendingBrowserHandoffKey = useMemo(
    () => (browserHumanHandoffEnabled ? getPendingBrowserHandoffKey(activity.events) : null),
    [activity.events, browserHumanHandoffEnabled],
  )
  const handleOpenBrowserTab = useCallback(() => {
    if (!browserHumanHandoffEnabled) return
    if (conversationMode === 'code') {
      setWorkbenchOpen(true)
      setWorkbenchTab('browser')
      return
    }
    if (pendingBrowserHandoffKey !== null) {
      setBrowserHandoffOpenedForKey(pendingBrowserHandoffKey)
      setWorkbenchTab('browser')
    }
  }, [browserHumanHandoffEnabled, conversationMode, pendingBrowserHandoffKey])
  const [selectedWorkbenchFile, setSelectedWorkbenchFile] = useState<string | null>(null)
  const [changedFilesExpanded, setChangedFilesExpanded] = useState(false)
  const [selectionFor, setSelectionFor] = useState('')
  const [renderedConversationId, setRenderedConversationId] = useState(conversationId)
  if (conversationId !== renderedConversationId) {
    setRenderedConversationId(conversationId)
    setSelectionFor('')
    setChatProvider(null)
    setChatModelId('')
    setChatModels([])
    setPendingUserMessage(null)
    setAnsweredQuestionEventIds(new Set())
    setAnswerQueueIds(new Set())
    setStopping(false)
    setError(null)
    setOversizedInput(null)
    setSceneOpen(false)
    setTeamPaused(false)
    setWorkbenchOpen(false)
    setWorkbenchTab('preview')
    setBrowserHandoffOpenedForKey(null)
    setSelectedWorkbenchFile(null)
    setChangedFilesExpanded(false)
    setHasOlderActivities(false)
    setOldestActivityId(null)
    setHasOlderMessages(false)
    setOldestMessageSequence(null)
    setLoadingOlderMessages(false)
    setVisibleMessageCount(INITIAL_MESSAGE_WINDOW)
    setHistoricalMessageIds(new Set())
    dispatch({ type: 'snapshot', events: [], cursor: '0' })
  } else if (conversation && conversation.conversation_id === conversationId && selectionFor !== conversationId) {
    const initialProvider = asProviderName(conversation.provider)
    if (initialProvider) {
      setSelectionFor(conversationId)
      setChatProvider(initialProvider)
      setChatModelId(conversation.model_id)
    }
  }

  // The catalog fetch is a subscription: the busy flags are raised during
  // render alongside the provider change that causes them, and every later
  // update happens in a promise callback.
  const [modelsFor, setModelsFor] = useState<string | null>(null)
  if (effectiveChatProvider && modelsFor !== effectiveChatProvider) {
    setModelsFor(effectiveChatProvider)
    setChatModelsLoading(effectiveChatProvider !== AUTO_PROVIDER)
    setChatModelsFailed(false)
  }

  useEffect(() => {
    const controller = new AbortController()
    getSharedPoolStatus(client, controller.signal)
      .then((status) => { if (!controller.signal.aborted) setSharedPoolReady(status.ready) })
      .catch(() => undefined)
    return () => controller.abort()
  }, [client])

  useEffect(() => {
    if (!effectiveChatProvider || effectiveChatProvider === AUTO_PROVIDER) return
    const controller = new AbortController()
    listProviderModels(client, effectiveChatProvider, controller.signal)
      .then((items) => {
        if (controller.signal.aborted) return
        const textItems = items.filter((item) => item.output_modalities.length === 0 || item.output_modalities.includes('text'))
        setChatModels(textItems)
        setChatModelId((current) => textItems.some((item) => item.model_id === current)
          ? current
          : textItems.find((item) => item.is_favorite)?.model_id ?? textItems[0]?.model_id ?? '')
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setChatModels([])
          setChatModelsFailed(true)
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setChatModelsLoading(false)
      })
    return () => controller.abort()
  }, [client, effectiveChatProvider])

  const selectChatAuto = useCallback(() => {
    setChatProvider(AUTO_PROVIDER)
    setChatModelId(AUTO_MODEL_ID)
    setChatModels([])
    setChatModelsLoading(false)
    setChatModelsFailed(false)
  }, [])

  const changeChatProvider = useCallback((next: SelectionProvider) => {
    if (next === AUTO_PROVIDER) {
      selectChatAuto()
      return
    }
    setChatProvider(next)
    setChatModelId('')
    setChatModels([])
  }, [selectChatAuto])

  const providerNames = useProviderNames(client)
  const chatSelection = useMemo(
    () => effectiveChatProvider && effectiveChatModelId ? { provider: effectiveChatProvider, model_id: effectiveChatModelId } : undefined,
    [effectiveChatModelId, effectiveChatProvider],
  )

  useEffect(() => {
    if (!modelId || !isProviderName(provider)) return
    // Avoid a duplicate GET /v1/providers/{provider}/models when chatModels already loads this provider.
    if (provider === effectiveChatProvider) return
    const controller = new AbortController()
    listProviderModels(client, provider, controller.signal)
      .then((items) => {
        if (controller.signal.aborted) return
        setTurnModelCatalog(items.find((item) => item.model_id === modelId) ?? null)
      })
      .catch(() => { if (!controller.signal.aborted) setTurnModelCatalog(null) })
    return () => controller.abort()
  }, [client, effectiveChatProvider, modelId, provider])
  // A stale entry from the previous model must never be read as this one's
  // capabilities while the new model's own fetch is still in flight.
  const turnModel = provider === effectiveChatProvider
    ? (chatModels.find((item) => item.model_id === modelId) ?? null)
    : (turnModelCatalog?.model_id === modelId ? turnModelCatalog : null)

  const hasVisualAttachment = attachments.some((item) => item.kind === 'image' || item.kind === 'pdf')
  const selectedChatModel = chatModels.find((item) => item.model_id === effectiveChatModelId)
  const composerModel = selectedChatModel?.provider === effectiveChatProvider ? selectedChatModel : turnModel

  // Lazy-fetch vision-capable models across all providers only when a visual attachment is
  // actually present on a model that does not natively see images (saves 10 HTTP requests per tab switch).
  const needsVisionFallback =
    hasVisualAttachment && !(composerModel?.input_modalities.includes('image') ?? false)
  useEffect(() => {
    if (!needsVisionFallback || visionCatalogLoadedRef.current) return
    const controller = new AbortController()
    listProviderNames(client)
      .then((names) => Promise.allSettled(names.map((prov) => listProviderModels(client, prov, controller.signal))))
      .then((results) => {
        if (controller.signal.aborted) return
        visionCatalogLoadedRef.current = true
        const items = results.flatMap((result) => (result.status === 'fulfilled' ? result.value : []))
        setVisionCandidates(items.filter((item) => item.input_modalities.includes('image')))
      })
    getVisionModelSetting(client, controller.signal)
      .then((value) => { if (!controller.signal.aborted) setVisionSetting(value) })
      .catch(() => { if (!controller.signal.aborted) setVisionSetting({ provider: null, modelId: null, mode: 'automatic' }) })
    return () => controller.abort()
  }, [client, needsVisionFallback])
  const effortSelection = useEffortSelection({
    client,
    provider: effectiveChatProvider ?? provider ?? null,
    modelId: effectiveChatModelId || modelId || null,
    supportedEfforts: composerModel?.supported_efforts ?? [],
    defaultEffort: composerModel?.default_effort ?? null,
  })
  const subscriptionQuota = useSubscriptionQuota({
    client,
    provider: effectiveChatProvider ?? provider ?? null,
  })
  const sendChatMessage = useCallback(
    async (text: string, attachments: string[] = [], liveModeOverride?: boolean) => {
      const effortPayload = effortSelection.payloadFields()
      const receipt = await sendConversationMessage(
        client, conversationId, text, attachments, chatSelection,
        conversationMode === 'code' ? 'code' : 'auto', undefined, undefined,
        Boolean(liveModeOverride ?? liveVoiceOpenRef.current), effortPayload,
      )
      if (effortPayload.boost) effortSelection.consumeBoost()
      updateSessionState(conversationId, receipt.state || 'queued')
      notifyConversationsUpdated()
      return receipt
    },
    [chatSelection, client, conversationId, conversationMode, effortSelection],
  )
  const handleOpenWorktree = useCallback((worktreePath: string) => {
    setCommandNotice(`Worktree: ${worktreePath}`)
    void copyTextToClipboard(worktreePath)
  }, [])
  const handleAskAgentToResolveMerge = useCallback((prompt: string) => {
    return sendChatMessage(prompt).then(() => undefined)
  }, [sendChatMessage])
  const handleRetryMcpTool = useCallback(
    ({ displayName }: { turnId: string; serverId: string; displayName: string }) => {
      return sendChatMessage(
        `Servidor MCP ${displayName} reconectado. Pode tentar novamente a ação anterior.`,
      ).then(() => undefined)
    },
    [sendChatMessage],
  )
  const visionModel = chooseVisionModel(visionCandidates, effectiveChatProvider ?? provider ?? '', visionSetting)
  const notice = attachmentNotice({
    hasVisualAttachment,
    modelSeesImages: composerModel?.input_modalities.includes('image') ?? false,
    modelCallsTools: composerModel ? modelCallsTools(composerModel.capabilities) : true,
    visionModelName: visionModel?.model_id ?? null,
  })

  const [resolvedPermissionDecisions, setResolvedPermissionDecisions] = useState<Map<string, 'allowed' | 'denied'>>(() => new Map())

  const {
    closedQuestionEventIds,
    waitingTurnIds,
    messages,
    consolidatedEvents,
    sceneEvents,
    hiddenMessageCount,
    visibleMessages,
    turnById,
    scheduledTurnIds,
    visibleStickyItems,
    timelinesByMessage,
    unclaimedEvents,
    contextUsage,
    openQuestionTurnIds,
  } = useTurnProjection({
    conversation,
    events: activity.events,
    answerQueueIds,
    answeredQuestionEventIds,
    cancelledTurnIds,
    resolvedPermissionDecisions,
    decidedPlanKeys,
    pendingUserMessage,
    visibleMessageCount,
    terminalConversationState,
  })

  if (
    pendingUserMessage !== null &&
    (conversation?.messages ?? []).some(
      (item) => item.role === 'user' && item.content.trim() === pendingUserMessage.content.trim(),
    )
  ) {
    setPendingUserMessage(null)
  }

  const chatModelsByProvider = useMemo(
    () => (effectiveChatProvider ? { [effectiveChatProvider]: chatModels } : undefined),
    [chatModels, effectiveChatProvider],
  )


  const activeTurn = useMemo(
    () =>
      [...(conversation?.turns ?? [])]
        .reverse()
        .find((turn) => !cancelledTurnIds.has(turn.turn_id)) ?? null,
    [cancelledTurnIds, conversation?.turns],
  )

  const activeTurnEvents = useMemo(() => {
    const turnId = activeTurn?.turn_id
    if (!turnId) return activity.events
    const startedMs = activeTurn?.started_at ? Date.parse(activeTurn.started_at) : Number.NaN
    return activity.events.filter((ev) => {
      if (ev.turnId) return ev.turnId === turnId
      if (Number.isFinite(startedMs) && ev.occurredAt) {
        const evMs = Date.parse(ev.occurredAt)
        if (Number.isFinite(evMs) && evMs < startedMs) return false
      }
      return true
    })
  }, [activeTurn, activity.events])

  const mainActiveTurnEvents = useMemo(
    () => activeTurnEvents.filter(isMainConversationEvent),
    [activeTurnEvents],
  )
  const storeRunningSubagents = useRunningSubagents(conversationId, Boolean(conversationId))
  const storeSubagentHealth = useSubagentHealth(conversationId, Boolean(conversationId))

  const subagentSyncSignal = useMemo(() => {
    let stalledCount = 0
    let waitCount = 0
    for (const ev of activeTurnEvents) {
      if (ev.type === 'agent.stalled' || ev.payload?.stalled === true) stalledCount += 1
      if (
        ev.waitingSubagents === true ||
        ev.payload?.waiting_subagents === true ||
        ev.payload?.state === 'waiting_subagents'
      ) {
        waitCount += 1
      }
    }
    return `${storeRunningSubagents.size}:${stalledCount}:${waitCount}`
  }, [activeTurnEvents, storeRunningSubagents.size])

  useEffect(() => {
    if (!conversationId) return
    let cancelled = false
    void getConversationSubagentMode(client, conversationId)
      .then((res) => {
        if (cancelled) return
        writeCachedSubagentDisplayMode(conversationId, res.mode)
        setSubagentDisplayModeState({ conversationId, mode: res.mode })
        setSubagentModeStatus({
          conversationId,
          loaded: true,
          hasActiveWait: res.has_active_wait,
          runningSubagents: res.running_subagents,
          stalledSubagents: res.stalled_subagents,
          failedSubagents: res.failed_subagents,
        })
      })
      .catch(() => {
        // Keep cached/default 'background' mode if backend endpoint is unavailable.
      })
    return () => {
      cancelled = true
    }
  }, [client, conversationId, subagentSyncSignal])

  const handleSetSubagentDisplayMode = useCallback(
    async (nextMode: SubagentDisplayMode, options?: { releaseWaiting?: boolean }) => {
      if (!conversationId) return
      const prevMode = subagentDisplayMode
      const releaseWaiting = options?.releaseWaiting ?? nextMode === 'background'
      writeCachedSubagentDisplayMode(conversationId, nextMode)
      setSubagentDisplayModeState({ conversationId, mode: nextMode })
      if (releaseWaiting) {
        setSubagentModeStatus((prev) =>
          prev.conversationId === conversationId ? { ...prev, hasActiveWait: false } : prev,
        )
      }
      setSubagentModeLoading(true)
      try {
        const res = await setConversationSubagentMode(client, conversationId, nextMode, {
          releaseWaiting,
        })
        writeCachedSubagentDisplayMode(conversationId, res.mode)
        setSubagentDisplayModeState({ conversationId, mode: res.mode })
        setSubagentModeStatus({
          conversationId,
          loaded: true,
          hasActiveWait: res.has_active_wait,
          runningSubagents: res.running_subagents,
          stalledSubagents: res.stalled_subagents,
          failedSubagents: res.failed_subagents,
        })
      } catch {
        writeCachedSubagentDisplayMode(conversationId, prevMode)
        setSubagentDisplayModeState({ conversationId, mode: prevMode })
      } finally {
        setSubagentModeLoading(false)
      }
    },
    [client, conversationId, subagentDisplayMode],
  )

  const handleToggleSubagentDisplayMode = useCallback(() => {
    const nextMode: SubagentDisplayMode = subagentDisplayMode === 'background' ? 'inline' : 'background'
    void handleSetSubagentDisplayMode(nextMode, { releaseWaiting: nextMode === 'background' })
  }, [handleSetSubagentDisplayMode, subagentDisplayMode])

  const handleReleaseToBackground = useCallback(() => {
    void handleSetSubagentDisplayMode('background', { releaseWaiting: true })
  }, [handleSetSubagentDisplayMode])

  const handleInspectSubagent = useCallback(
    (agentId: string) => {
      setInspectTarget({ conversationId, agentId })
    },
    [conversationId],
  )

  const handleExternalOpenHandled = useCallback(() => {
    setInspectTarget((prev) =>
      prev.conversationId === conversationId ? { conversationId, agentId: null } : prev,
    )
  }, [conversationId])

  const effectiveRunningSubagents =
    storeRunningSubagents.size > 0
      ? storeRunningSubagents.size
      : activeSubagentModeStatus.runningSubagents
  const effectiveStalledSubagents = Math.max(
    storeSubagentHealth.stalledIds.size,
    activeSubagentModeStatus.stalledSubagents,
  )
  const effectiveFailedSubagents = Math.max(
    storeSubagentHealth.failedIds.size,
    activeSubagentModeStatus.failedSubagents,
  )

  const hasLoadedSubagentStatus = activeSubagentModeStatus.loaded
  useEffect(() => {
    if (!conversationId) return
    if (!hasLoadedSubagentStatus && storeRunningSubagents.size === 0 && storeSubagentHealth.stalledIds.size === 0) {
      return
    }
    let reportedRunningSubagents = activeSubagentModeStatus.runningSubagents
    let reportedStalledSubagents = Math.max(
      storeSubagentHealth.stalledIds.size,
      activeSubagentModeStatus.stalledSubagents,
    )
    if (storeRunningSubagents.size > 0) {
      let runningOnly = 0
      for (const agentId of storeRunningSubagents) {
        if (!storeSubagentHealth.stalledIds.has(agentId)) {
          runningOnly += 1
        }
      }
      reportedRunningSubagents = runningOnly
      reportedStalledSubagents = storeSubagentHealth.stalledIds.size
    }
    reportConversationBackgroundActivity(conversationId, {
      runningSubagents: reportedRunningSubagents,
      stalledSubagents: reportedStalledSubagents,
    })
  }, [
    conversationId,
    hasLoadedSubagentStatus,
    storeRunningSubagents,
    storeSubagentHealth.stalledIds,
    activeSubagentModeStatus.runningSubagents,
    activeSubagentModeStatus.stalledSubagents,
  ])

  // Turns a root (non-subagent) terminal event already ended; `anyTurn` when such an event names no turn. A plan or
  // permission event the turn moved past (exit_plan_mode then ask_user in the same native turn) does not end it.
  const rootTerminalTurns = useMemo(() => computeRootTerminalTurns(activity.events), [activity.events])
  const hasTerminalEventForActiveTurn = Boolean(
    activeTurn && (rootTerminalTurns.anyTurn || rootTerminalTurns.ids.has(activeTurn.turn_id)),
  )

  const lastRootEvent = useMemo(
    () => [...activity.events].reverse().find((event) => !event.parentAgentId) ?? null,
    [activity.events],
  )
  // A turn that is live now (running, not cancelled, no terminal event). It need not be the last turn: a message
  // queued as a new turn behind it must not hide that the turn asking a question is still waiting for the answer.
  const isLiveTurn = useCallback((turnId: string | undefined | null) => {
    if (!turnId || cancelledTurnIds.has(turnId) || rootTerminalTurns.anyTurn || rootTerminalTurns.ids.has(turnId)) return false
    const turn = (conversation?.turns ?? []).find((item) => item.turn_id === turnId)
    return Boolean(turn && RUNNING_STATES.has(turn.state))
  }, [cancelledTurnIds, conversation?.turns, rootTerminalTurns])
  const lastActivityTurnId = lastRootEvent?.turnId
  const isActivityTerminal =
    (activity.status === 'completed'
      || activity.status === 'failed'
      || activity.status === 'cancelled')
    && (lastRootEvent ? terminalConversationState(lastRootEvent) !== null : !activeTurn)
    && (!lastActivityTurnId || !activeTurn || lastActivityTurnId === activeTurn.turn_id)

  // A waiting or terminal turn must keep the question/plan card and normal
  // composer usable and immediately hide AgentPulse even if the conversation
  // snapshot briefly still reports the preceding running state.
  const running =
    !stopping
    && RUNNING_STATES.has(conversation?.state ?? '')
    && activeTurn !== null
    && RUNNING_STATES.has(activeTurn.state)
    && openQuestionTurnIds.size === 0
    && !hasTerminalEventForActiveTurn
    && !isActivityTerminal

  const cliAccounts = useCliAccounts({
    client,
    provider: effectiveChatProvider ?? provider ?? null,
    conversationId,
    model: composerModel?.model_id ?? conversation?.model_id ?? null,
    refreshSignal: `${running ? 'running' : 'idle'}:${conversation?.turns.length ?? 0}`,
  })

  const lastReportedRunningRef = useRef<boolean | null>(null)
  const onRunningChangeRef = useRef(onRunningChange)
  useEffect(() => {
    onRunningChangeRef.current = onRunningChange
  }, [onRunningChange])
  useEffect(() => {
    if (lastReportedRunningRef.current === running) return
    lastReportedRunningRef.current = running
    onRunningChangeRef.current?.(running)
  }, [running])
  // A live (native) turn waiting inside the turn for an ask_user answer: it reads only the queue, so the composer
  // sends there and the turn takes that text as the answer. A classic waiting_user turn has ended and is not this.
  // The turn asking may not be the last one (a message sent earlier can sit queued behind it as its own turn).
  const liveQuestionTurnId = useMemo(() => {
    if (stopping) return null
    for (const event of [...activity.events].reverse()) {
      if (!event.questions || event.parentAgentId || !event.turnId || closedQuestionEventIds.has(event.eventId)) continue
      if (openQuestionTurnIds.has(event.turnId) && isLiveTurn(event.turnId)) return event.turnId
    }
    return null
  }, [activity.events, closedQuestionEventIds, isLiveTurn, openQuestionTurnIds, stopping])
  const liveTurnAwaitingAnswer = liveQuestionTurnId !== null

  const conversationState = conversation?.state ?? null
  const effectiveSessionState = stopping
    ? 'cancelling'
    : liveTurnAwaitingAnswer
      ? 'waiting_user'
      : running
        ? (conversationState && ACTIVE_SESSION_STATES.has(conversationState) ? conversationState : 'running')
        : conversationState

  const lastSyncedSidebarSignalRef = useRef<string | null>(null)
  useEffect(() => {
    if (!conversationId || !effectiveSessionState) return
    updateSessionState(conversationId, effectiveSessionState)
    const serverKnownState = getSyncedSessionState(conversationId)
    const needsSidebarSync =
      serverKnownState === undefined
        ? ACTIVE_SESSION_STATES.has(effectiveSessionState)
        : serverKnownState !== effectiveSessionState
    if (needsSidebarSync) {
      const signalKey = `${conversationId}:${effectiveSessionState}`
      if (lastSyncedSidebarSignalRef.current !== signalKey) {
        lastSyncedSidebarSignalRef.current = signalKey
        notifyConversationsUpdated()
      }
    } else {
      lastSyncedSidebarSignalRef.current = null
    }
  }, [conversationId, effectiveSessionState])

  const {
    activePulse,
    setActivePulse,
    pulseStudioOpen,
    setPulseStudioOpen,
    pulseDisplayName,
    pulseUserNickname,
    pulseMascotFamily,
    pulseMascotPreset,
    pulseResponseLanguage,
    friendPersona,
    liveVoiceOpen,
    setLiveVoiceOpen,
    liveVoiceSettingsOpen,
    setLiveVoiceSettingsOpen,
    pendingWakeUtteranceRef,
    liveVoiceTranscriptItems,
    latestDelegatedCodeSession,
    liveWorkingStatus,
  } = useChatVoiceAndScene({
    client,
    conversationId,
    conversationPath,
    conversationMode,
    conversation,
    messages,
    events: activity.events,
    running,
    location,
    navigate,
    pulseIdOverride,
  })
  const resolvedStudioPulse = useMemo<PulseInstance | null>(() => {
    if (activePulse) return activePulse
    if (!friendPersona && !pulseStudioOpen) return null
    return {
      pulse_id: 'primary',
      user_id: 'local-user',
      slug: 'primary',
      is_primary: true,
      display_name: friendPersona?.display_name || pulseDisplayName || 'Orin',
      user_nickname: friendPersona?.user_nickname || null,
      response_language: pulseResponseLanguage,
      template_id: null,
      role_summary: null,
      status: 'active',
      autonomy_level: 2,
      mascot_family: pulseMascotFamily,
      mascot_preset: pulseMascotPreset,
      mascot_config: {},
      traits: {
        warmth: friendPersona?.traits.warmth ?? 0.72,
        humor: friendPersona?.traits.humor ?? 0.55,
        sarcasm: friendPersona?.traits.sarcasm ?? 0.3,
        formality: friendPersona?.traits.formality ?? 0.25,
        verbosity: friendPersona?.traits.verbosity ?? 0.45,
        candor: friendPersona?.traits.candor ?? 0.75,
        energy: friendPersona?.traits.energy ?? 0.6,
      },
      bond_stage: friendPersona?.bond_stage ?? 'buddy',
      affinity_score: friendPersona?.affinity_score ?? 0.5,
      current_mood: friendPersona?.current_mood ?? 'calm',
      style_notes: friendPersona?.style_notes ?? [],
      interaction_count: 0,
      scoped_project_ids: [],
      reflection_provider: null,
      reflection_model_id: null,
      daily_token_budget: 250_000,
      tokens_used_today: 0,
      check_interval_minutes: 30,
      deep_reflect_hours: 6,
      quiet_hours: null,
      primary_conversation_id: conversationId || null,
      pending_initiatives_count: 0,
      active_objectives_count: 0,
      suggested_objectives_count: 0,
      created_at: null,
      updated_at: null,
    }
  }, [
    activePulse,
    conversationId,
    friendPersona,
    pulseDisplayName,
    pulseMascotFamily,
    pulseMascotPreset,
    pulseResponseLanguage,
    pulseStudioOpen,
  ])
  const executingTurnId = useMemo(
    () =>
      isPulseConversation
        ? findExecutingTurnId(conversation?.turns, {
            cancelledTurnIds,
            terminalTurnIds: rootTerminalTurns.ids,
            anyRootTerminal: rootTerminalTurns.anyTurn,
          })
        : null,
    [
      cancelledTurnIds,
      conversation?.turns,
      isPulseConversation,
      rootTerminalTurns.anyTurn,
      rootTerminalTurns.ids,
    ],
  )
  const livePulseState = useLivePulseAvatarState({
    events: isPulseConversation ? activity.events : undefined,
    executingTurnId,
    running: isPulseConversation && running,
    awaitingTurnApproval:
      isPulseConversation && (liveTurnAwaitingAnswer || openQuestionTurnIds.size > 0),
    pulseStatus: isPulseConversation ? activePulse?.status : undefined,
    pendingInitiativesCount: isPulseConversation ? awaitingUserCount(activePulse) : undefined,
    turnFailedOrCancelled:
      isPulseConversation &&
      (stopping || activity.status === 'failed' || activity.status === 'cancelled'),
  })
  const livePulseWorkingDetail = useMemo(
    () =>
      isPulseConversation && running
        ? extractLiveWorkingDetail(activity.events, executingTurnId)
        : null,
    [activity.events, executingTurnId, isPulseConversation, running],
  )
  const headerPulseState = isPulseConversation
    ? livePulseState
    : running
      ? 'orchestrating'
      : derivePulseSemanticState(activePulse)
  const showPulseChatHero = !isPanel && isPulseConversation && !sceneOpen
  // The hero is sticky at the top of the Pulse chat (it shrinks on scroll but never leaves),
  // so the header pill keeps the Pulse identity hidden whenever the hero is shown.
  const isPulseHeroVisible = showPulseChatHero
  const showNewActivityButton = newActivityCount > 0 && !atBottom && !sceneOpen
  const composerFootRef = useRef<HTMLElement | null>(null)
  const newActivityButtonRef = useRef<HTMLButtonElement | null>(null)
  useEffect(() => {
    if (isPanel || typeof document === 'undefined') return
    const rootStyle = document.documentElement.style
    const footEl = composerFootRef.current
    if (!footEl || loadFailure || liveVoiceOpen) {
      rootStyle.removeProperty('--orin-composer-offset')
      return
    }

    const syncComposerOffset = () => {
      const rectHeight = footEl.getBoundingClientRect().height
      const measured = Math.ceil(rectHeight || footEl.offsetHeight || 0)
      if (measured > 0) {
        rootStyle.setProperty('--orin-composer-offset', `${measured + 16}px`)
      }
    }

    syncComposerOffset()
    let observer: ResizeObserver | null = null
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(() => {
        syncComposerOffset()
      })
      observer.observe(footEl)
    }

    return () => {
      observer?.disconnect()
      rootStyle.removeProperty('--orin-composer-offset')
    }
  }, [isPanel, liveVoiceOpen, loadFailure])

  useEffect(() => {
    if (isPanel || typeof document === 'undefined') return
    const rootStyle = document.documentElement.style
    if (!showNewActivityButton || loadFailure || liveVoiceOpen) {
      rootStyle.removeProperty('--orin-new-activity-offset')
      return
    }

    const btnEl = newActivityButtonRef.current
    const syncNewActivityOffset = () => {
      const rectHeight = btnEl?.getBoundingClientRect().height ?? 0
      const measuredBtn = Math.ceil(rectHeight || btnEl?.offsetHeight || 36)
      rootStyle.setProperty('--orin-new-activity-offset', `${measuredBtn + 16}px`)
    }

    syncNewActivityOffset()
    let observer: ResizeObserver | null = null
    if (btnEl && typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(() => {
        syncNewActivityOffset()
      })
      observer.observe(btnEl)
    }

    return () => {
      observer?.disconnect()
      rootStyle.removeProperty('--orin-new-activity-offset')
    }
  }, [isPanel, liveVoiceOpen, loadFailure, showNewActivityButton])
  const isPulseStandardMode = isPulseConversation && resolvedExperienceMode !== 'developer'
  const pulseRowAvatar = useMemo(
    () =>
      isPulseConversation
        ? {
            family: pulseMascotFamily,
            preset: pulseMascotPreset,
            mascotConfig: activePulse?.mascot_config ?? null,
            displayName: pulseDisplayName || t('pulse.aria.defaultName'),
          }
        : undefined,
    [activePulse?.mascot_config, isPulseConversation, pulseDisplayName, pulseMascotFamily, pulseMascotPreset, t],
  )
  const turnCreatedAtById = useMemo(() => {
    const map = new Map<string, string>()
    for (const turn of conversation?.turns ?? []) {
      if (turn.turn_id && turn.created_at) {
        map.set(turn.turn_id, turn.created_at)
      }
    }
    return map
  }, [conversation?.turns])
  useEffect(() => {
    liveVoiceOpenRef.current = liveVoiceOpen
  }, [liveVoiceOpen])

  const assistantSpeech = useMemo(
    () => buildAssistantSpeech(activity.events, messages),
    [activity.events, messages],
  )


  const userInitial = useMemo(() => {
    try {
      const stored = localStorage.getItem('orin.user.displayName') ?? localStorage.getItem('agentos.user.name') ?? ''
      const trimmed = stored.trim()
      if (trimmed) return trimmed.charAt(0).toUpperCase()
    } catch {
      // Ignore storage access issues
    }
    return 'V'
  }, [])

  const deliveredQueueIds = useMemo(() => {
    const delivered = new Set<string>()
    for (const ev of activity.events) {
      if (!isQueuedInputEvent(ev)) continue
      const qid = queuedInputId(ev)
      if (qid) delivered.add(qid)
    }
    return delivered
  }, [activity.events])

  const visibleQueue = useMemo(
    () => queue.filter((item) => !deliveredQueueIds.has(item.queueId)),
    [deliveredQueueIds, queue],
  )

  const latestTurnId = conversation?.turns[conversation.turns.length - 1]?.turn_id ?? ''

  // The queue lives on the server: read it when the chat opens (a reload keeps it visible) and whenever the turn
  // starts, changes (promoted next turn), or ends (a turn that ends has read what was queued for it).
  useEffect(() => {
    if (!conversationId) return
    let cancelled = false
    listQueue(client, conversationId)
      .then((items) => { if (!cancelled) setQueue(items) })
      .catch(() => undefined) // the queue is a convenience: a failed read keeps the last list
    return () => { cancelled = true }
  }, [client, conversationId, running, latestTurnId])

  const hasDeliveredInQueue = useMemo(
    () => queue.some((item) => deliveredQueueIds.has(item.queueId)),
    [deliveredQueueIds, queue],
  )
  const lastMainProgressEventId = useMemo(() => {
    for (let idx = activity.events.length - 1; idx >= 0; idx -= 1) {
      const ev = activity.events[idx]
      if (ev.parentAgentId) continue
      if (
        ev.kind === 'message' ||
        ev.type === 'tool.finished' ||
        ev.type === 'turn.waiting_user' ||
        isQueuedInputEvent(ev)
      ) {
        return ev.eventId
      }
    }
    return ''
  }, [activity.events])

  // Reconcile local queue state with the server once SSE confirms delivery so delivered items do not linger.
  useEffect(() => {
    if (!conversationId || !hasDeliveredInQueue) return
    let cancelled = false
    listQueue(client, conversationId)
      .then((items) => { if (!cancelled) setQueue(items) })
      .catch(() => undefined)
    return () => { cancelled = true }
  }, [client, conversationId, hasDeliveredInQueue, deliveredQueueIds.size])

  // Safety net: while items remain queued in a running turn, reconcile with the server after main-agent progress
  // so hook-blocked or externally consumed items never stay stuck in QueuePanel.
  useEffect(() => {
    if (!conversationId || !running || visibleQueue.length === 0 || !lastMainProgressEventId) return
    let cancelled = false
    const timer = window.setTimeout(() => {
      listQueue(client, conversationId)
        .then((items) => { if (!cancelled) setQueue(items) })
        .catch(() => undefined)
    }, 800)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [client, conversationId, running, visibleQueue.length, lastMainProgressEventId])

  // W7: the person's messages in this conversation, oldest first, for up/down and ctrl+r in the composer.
  const sentHistory = useMemo(
    () => messages.filter((item) => item.role === 'user' && item.content.trim() && !item.message_id.startsWith('pending-') && !isQueuedAnswerMessage(item)).map((item) => item.content),
    [messages],
  )

  const chatCommands = useChatCommands({
    client, conversationId, navigate, messages,
    title: conversation?.title ?? '', modelId: effectiveChatModelId, provider: effectiveChatProvider ?? '',
    permissionMode: codePermissionMode, mode: conversationMode, workspacePath: conversation?.workspace?.path ?? null,
    turnBusy: running || stopping || liveTurnAwaitingAnswer,
    send: async (text) => {
      if (running || stopping || liveTurnAwaitingAnswer) { setCommandNotice('Espere o turno atual terminar para enviar.'); return false }
      setPendingUserMessage({ message_id: pendingMessageId(), role: 'user', content: text, status: 'completed', retryable: false, attachments: [], command: null })
      try {
        await sendChatMessage(text, [])
        await loadSnapshot(false)
      } catch {
        setPendingUserMessage(null)
        setError('Não foi possível enviar. Tente novamente.')
      }
    },
    reload: async () => { await loadSnapshot(false) },
    openRewind: () => { void openRewind() },
    openTasks: () => setTasksOpen(true),
    setAccent: theme.setAccent,
    rename: async (title) => {
      const result = await renameConversation(client, conversationId, title)
      setConversation((current) => (current ? { ...current, title: result.title } : current))
      window.dispatchEvent(new Event('orin:conversations-updated'))
      setCommandNotice(`Conversa renomeada: ${result.title}`)
    },
    branch: async (title) => {
      const fork = await forkConversation(client, conversationId, title ? { title } : {})
      window.dispatchEvent(new Event('orin:conversations-updated'))
      navigate(`/chats/${fork.conversationId}`)
    },
    fork: async (prompt) => {
      const fork = await forkConversation(client, conversationId)
      window.dispatchEvent(new Event('orin:conversations-updated'))
      if (prompt) {
        const receipt = await sendConversationMessage(client, fork.conversationId, prompt, [], chatSelection, 'code')
        updateSessionState(fork.conversationId, receipt.state || 'queued')
        notifyConversationsUpdated()
      }
      setCommandNotice(`Cópia criada: ${fork.title}${prompt ? ' (o pedido roda lá)' : ''}`)
    },
    askBtw: async (question) => {
      if (!question) return
      setCommandNotice(null)
      void btw.ask(question, {
        provider: effectiveChatProvider ?? provider ?? null,
        modelId: effectiveChatModelId || modelId || null,
      })
    },
    notify: setCommandNotice,
    openInfo: setInfoPanel,
    openPreferences: () => setPreferencesOpen(true),
    openModelPicker: () => setModelPickerSignal((value) => value + 1),
    setPermissionMode: (mode) => changeCodePermissionMode(mode),
    effort: {
      current: effortSelection.selectedEffort,
      defaultEffort: composerModel?.default_effort ?? null,
      supportedEfforts: composerModel?.supported_efforts ?? [],
      modelLabel: composerModel?.display_name ?? effectiveChatModelId,
      modelLoaded: Boolean(composerModel),
      setEffort: effortSelection.selectEffort,
    },
  })

  const showAgentPulse =
    running
    && activeTurn !== null
    && RUNNING_STATES.has(activeTurn.state)
    && !isActivityTerminal

  const mainStatusMode = useMemo(
    () => modeFromEvents(mainActiveTurnEvents, conversation?.state ?? 'queued'),
    [conversation?.state, mainActiveTurnEvents],
  )
  const mainStatusDetail = useMemo(
    () => pulseDetailFromEvents(mainActiveTurnEvents, activeTurn?.started_at),
    [activeTurn?.started_at, mainActiveTurnEvents],
  )

  // Track identities rather than render passes. Snapshot reconciliation can
  // repeat the same items after an SSE event, but it must not inflate the
  // return-to-latest action. A changed message body is new visible content even
  // when its durable message id already existed as an empty placeholder.
  useEffect(() => {
    const content = new Set([
      ...messages.map((item) => `message:${item.message_id}:${item.status}:${item.content.length}`),
      // A delta's visible representation is the assistant message above; it
      // must not increment the return action twice just because the same
      // update also exists in the append-only event log.
      ...activity.events.filter((event) => event.kind !== 'message').map((event) => `activity:${event.eventId}`),
    ])
    if (observedConversationRef.current !== conversationId) {
      observedConversationRef.current = conversationId
      observedContentRef.current = content
      pinnedRef.current = true
      setAtBottom(true)
      setNewActivityCount(0)
      return
    }

    let additions = 0
    for (const key of content) {
      if (!observedContentRef.current.has(key)) additions += 1
    }
    for (const key of content) observedContentRef.current.add(key)
    if (additions > 0 && !pinnedRef.current) {
      setNewActivityCount((current) => current + additions)
    }
  }, [activity.events, conversationId, messages])

  useLayoutEffect(() => {
    const pendingPrepend = pendingPrependScrollRef.current
    if (pendingPrepend && !sceneOpen) {
      pendingPrependScrollRef.current = null
      const el = scrollRef.current
      if (el && pendingPrepend.scrollHeight > 0) {
        const delta = el.scrollHeight - pendingPrepend.scrollHeight
        if (delta > 0) {
          el.scrollTop = pendingPrepend.scrollTop + delta
          autoActivityBlockedIdRef.current = null
        } else if (pendingPrepend.activityId !== undefined) {
          // Prepending older activities did not grow scrollHeight; suppress further automatic
          // scroll-triggered activity fetches for this cursor so we never enter a runaway loop.
          autoActivityBlockedIdRef.current = pendingPrepend.activityId
        }
      }
      return
    }
    // The Cena shares this scroll container: live events must not drag it to the bottom.
    if (!pinnedRef.current || sceneOpen) return
    const nowMs = performance.now()
    if (
      hasActiveUserScrollUpIntent(scrollGuardRef.current, nowMs) ||
      isSmoothScrollingToBottom(scrollGuardRef.current, nowMs)
    ) {
      return
    }
    const element = scrollRef.current
    if (!element) return
    // Run before paint. A passive effect leaves one frame with the previous
    // offset after each streamed delta/tool event, which is visible as a jump
    // and can race the browser's scroll anchoring. Pinned streaming updates
    // are intentionally immediate; smooth scrolling is reserved for the
    // explicit "Ir para o fim" action below.
    element.scrollTop = element.scrollHeight
    syncScrollGuardMetrics(scrollGuardRef.current, element)
  }, [visibleMessages, activity.events, activity.cursor, showAgentPulse, sceneOpen])

  useLayoutEffect(() => {
    const element = scrollRef.current
    // Opening the Cena starts at its top (its controls live there), not at the chat's scroll offset.
    if (sceneOpen) {
      if (element) element.scrollTop = 0
      return
    }
    // Back to the chat: a pinned reader stays at the end, anyone else returns where they were.
    const saved = chatScrollRestoreRef.current
    chatScrollRestoreRef.current = null
    if (!element || !saved || saved.conversationId !== conversationId) return
    element.scrollTop = pinnedRef.current ? element.scrollHeight : saved.top
    syncScrollGuardMetrics(scrollGuardRef.current, element)
  }, [sceneOpen, conversationId])

  useLayoutEffect(() => {
    document
      .querySelectorAll('.workspace-navigation .project-navigation__chat-time')
      .forEach((el) => el.setAttribute('aria-hidden', 'true'))
  }, [chats])

  useEffect(() => {
    const scrollEl = scrollRef.current
    const threadEl = threadRef.current
    if (!scrollEl) return
    const detachIntentListeners = attachUserScrollIntentListeners(scrollEl, scrollGuardRef.current)
    let observer: ResizeObserver | null = null
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(() => {
        if (!pinnedRef.current || sceneOpen) return
        const nowMs = performance.now()
        if (
          hasActiveUserScrollUpIntent(scrollGuardRef.current, nowMs) ||
          isSmoothScrollingToBottom(scrollGuardRef.current, nowMs)
        ) {
          return
        }
        const el = scrollRef.current
        if (!el) return
        el.scrollTop = el.scrollHeight
        syncScrollGuardMetrics(scrollGuardRef.current, el)
      })
      if (threadEl) observer.observe(threadEl)
      observer.observe(scrollEl)
    }
    return () => {
      detachIntentListeners()
      observer?.disconnect()
    }
    // The thread unmounts while the Cena is open, so watch the new one when the chat comes back.
  }, [conversationId, sceneOpen])

  const scrollToLatest = useCallback(() => {
    const element = scrollRef.current
    if (!element) return
    pinnedRef.current = true
    clearUserScrollUpIntent(scrollGuardRef.current)
    setAtBottom(true)
    setNewActivityCount(0)
    if (typeof element.scrollTo === 'function' && !reduced) {
      markSmoothScrollToBottom(scrollGuardRef.current, performance.now())
      element.scrollTo({ top: element.scrollHeight, behavior: 'smooth' })
    } else {
      element.scrollTop = element.scrollHeight
    }
    syncScrollGuardMetrics(scrollGuardRef.current, element)
  }, [reduced])

  const {
    pendingToolPermissions,
    conversationGrants,
    handleRevokeConversationGrant,
    submitQuestionAnswers,
    submitMcpApproval,
    declineMcpApproval,
    submitPluginApproval,
    declinePluginApproval,
    submitCodeSessionProposal,
    declineCodeSessionProposal,
    submitToolPermissionDecision,
    handleResolveDockPermission,
    handleApprovePlanAcceptEdits,
    handleApprovePlanAskPermissions,
    handleRequestPlanChanges,
  } = useChatApprovals({
    client,
    conversationId,
    projectId,
    conversation,
    activity,
    activeTurn,
    running,
    codePermissionMode,
    changeCodePermissionMode,
    openQuestionTurnIds,
    closedQuestionEventIds,
    cancelledTurnIds,
    decidedPlanKeys,
    resolvedPermissionDecisions,
    setResolvedPermissionDecisions,
    setDecidedPlanKeys,
    setAnsweredQuestionEventIds,
    setAnswerQueueIds,
    setPendingUserMessage,
    setChats,
    setError,
    pendingAttentionStateRef,
    isLiveTurn,
    sendChatMessage,
    loadSnapshot,
    navigate,
  })

  const copyAssistantMessage = useCallback(async (messageId: string, content: string) => {
    if (!content.trim()) return
    const ok = await copyTextToClipboard(content)
    if (!ok) return
    setCopiedMessageId(messageId)
    window.setTimeout(() => {
      setCopiedMessageId((current) => (current === messageId ? null : current))
    }, 1800)
  }, [])

  const handleCopyAssistantMessage = useCallback(
    (messageId: string, content: string) => {
      void copyAssistantMessage(messageId, content)
    },
    [copyAssistantMessage],
  )

  const handleRetryMessage = useCallback((content: string) => {
    setMessage(content)
    setError(null)
  }, [])

  const handleLoadOlderActivities = useCallback(() => {
    void loadOlderActivities()
  }, [loadOlderActivities])

  /** W7-R13: one submit at a time, so a second Enter while a command (`/fork`, `/compact`…) runs does not run it again. */
  /**
   * `afterStop` (W7-R14): send-now has just stopped the turn, but this closure still sees it running; the
   * stop-related checks are then skipped, because the turn is known to have stopped.
   */
  async function submit(
    override?: string,
    afterStop = false,
    liveModeOverride?: boolean,
    options?: { fromScene?: boolean },
  ) {
    if (submitInFlight.current) return
    submitInFlight.current = true
    try {
      await runSubmit(override, afterStop, liveModeOverride, options)
    } finally {
      submitInFlight.current = false
    }
  }

  useEffect(() => {
    if (!liveVoiceOpen || loading || !conversation) return
    const pendingUtterance = pendingWakeUtteranceRef.current
    if (!pendingUtterance) return
    pendingWakeUtteranceRef.current = null
    void submit(pendingUtterance, false, true)
  })

  async function runSubmit(
    override: string | undefined,
    afterStop: boolean,
    liveModeOverride?: boolean,
    options?: { fromScene?: boolean },
  ) {
    const preserveComposer = Boolean(options?.fromScene)
    const text = (override ?? message).trim()
    const readyUploads = preserveComposer ? [] : readyUploadIds()
    const turnBusy = !afterStop && (running || stopping)
    // W7 `!command`: a shell turn in the session's folder (Code conversations only).
    if (!preserveComposer && conversationMode === 'code' && text.startsWith('!') && text.length > 1 && readyUploads.length === 0) {
      // A live turn waiting for an ask_user answer would hold the shell turn behind it.
      if (turnBusy || liveTurnAwaitingAnswer) { setCommandNotice('Espere o turno atual terminar para rodar um comando.'); return }
      setMessage('')
      setError(null)
      try {
        await runShell(client, conversationId, text.slice(1).trim())
        await loadSnapshot(false)
      } catch (caught) {
        setMessage(text)
        setError(caught instanceof ApiError && caught.status === 404 ? 'O modo shell não está disponível neste Orin.' : 'Não foi possível rodar o comando.')
      }
      return
    }
    // W7: a built-in slash command runs here (even while a turn runs); a skill or plugin command is sent as before.
    // A multi-line prompt ending with `/goal <objetivo>` also starts the goal when the chat is idle.
    const hasTrailingGoal = !preserveComposer && !text.startsWith('/') && !turnBusy && readyUploads.length === 0 && !(stopping && !afterStop) && extractTrailingGoal(text) !== null
    if ((!preserveComposer && text.startsWith('/') && readyUploads.length === 0 && !(stopping && !afterStop)) || hasTrailingGoal) {
      if (/^\/btw\s*$/i.test(text)) {
        if (btw.state?.minimized) {
          btw.setMinimized(false)
          setMessage('')
        } else {
          setMessage('/btw ')
          setComposerFocusSignal((n) => n + 1)
          setCommandNotice('Digite a pergunta após /btw (ex.: /btw qual arquivo define essa rota?).')
        }
        setError(null)
        return
      }
      let outcome: Awaited<ReturnType<typeof chatCommands.run>> | { kind: 'failed' }
      try {
        outcome = await chatCommands.run(text)
      } catch {
        outcome = { kind: 'failed' }
      }
      if (outcome.kind === 'handled') { setMessage(''); setError(null); return }
      if (outcome.kind === 'blocked') { setError(null); return }
      if (outcome.kind === 'excluded') { setError(`/${outcome.name} não existe no Orin.`); return }
      if (outcome.kind === 'failed') { setError('O comando não pôde ser concluído. Tente novamente.'); return }
    }
    if (turnBusy) {
      if (!preserveComposer && text.startsWith('/')) {
        setCommandNotice('Espere o turno atual terminar para executar este comando/skill.')
      }
      return
    }
    if (!text && readyUploads.length === 0) return
    if (liveTurnAwaitingAnswer && !afterStop) {
      // The live turn reads the queue (text and optional attachments): never start a new turn behind it.
      if (text.length > MAX_MESSAGE_CHARACTERS || (!text && readyUploads.length === 0)) {
        setCommandNotice('Espere o turno atual terminar para enviar.')
        return
      }
      // Once the turn waits in the turn, the text it reads is the answer, and it shows then (no optimistic bubble).
      // Before that wait it reads the text as a normal message, so the question stays open.
      const asAnswer = Boolean(liveQuestionTurnId && waitingTurnIds.has(liveQuestionTurnId))
      if (!preserveComposer) setMessage('')
      setError(null)
      try {
        const receipt = await enqueueMessage(client, conversationId, text, readyUploads)
        if (!preserveComposer && readyUploads.length > 0) resetAttachments()
        const queueId = receipt.queueId
        if (asAnswer && queueId) setAnswerQueueIds((current) => new Set(current).add(queueId))
        if (receipt.queued && queueId) {
          setQueue((current) => (
            current.some((item) => item.queueId === queueId)
              ? current
              : [
                  ...current,
                  {
                    queueId,
                    content: text,
                    createdAt: new Date().toISOString(),
                    ...(receipt.attachments.length > 0 ? { attachments: receipt.attachments } : {}),
                  },
                ]
          ))
        }
        if (!receipt.queued) await loadSnapshot(false) // the turn had already ended: the text was sent as a new turn
        await refreshQueue()
      } catch (caught) {
        if (!preserveComposer) setMessage(text)
        setError('Não foi possível pôr a mensagem na fila.')
        if (preserveComposer) throw caught
      }
      return
    }
    if (text.length > MAX_MESSAGE_CHARACTERS) {
      await sendOversizedTextAutomatically(text, readyUploads, liveModeOverride, preserveComposer)
      return
    }
    if (!preserveComposer) setMessage('')
    setError(null)
    setPendingUserMessage({ message_id: pendingMessageId(), role: 'user', content: text, status: 'completed', retryable: false, attachments: [], command: null })
    try {
      await sendChatMessage(text, readyUploads, liveModeOverride)
      if (!preserveComposer) resetAttachments()
      await loadSnapshot(false)
      void listConversations(client).then((value) => setChats(value.items)).catch(() => undefined)
      window.dispatchEvent(new Event('orin:conversations-updated'))
    } catch (caught) {
      if (!preserveComposer) setMessage(text)
      setPendingUserMessage(null)
      setError('Não foi possível enviar. Tente novamente.')
      if (preserveComposer) throw caught
    }
  }

  async function sendOversizedTextAutomatically(
    rawText: string,
    baseAttachments: string[],
    liveModeOverride?: boolean,
    preserveComposer = false,
  ) {
    if (sendingOversizedInput) return
    setSendingOversizedInput(true)
    setError(null)
    const prompt = buildOversizedPromptMessage(rawText)
    let uploadedId: string | null = null
    let sent = false
    if (!preserveComposer) {
      setOversizedInput(null)
      setMessage('')
    }
    setPendingUserMessage({ message_id: pendingMessageId(), role: 'user', content: prompt, status: 'completed', retryable: false, attachments: [], command: null })
    try {
      const uploaded = await uploadFile(client, new File([rawText], 'prompt.txt', { type: 'text/plain;charset=utf-8' }))
      uploadedId = uploaded.upload_id
      await sendChatMessage(prompt, [...baseAttachments, uploaded.upload_id], liveModeOverride)
      sent = true
      if (!preserveComposer) resetAttachments()
      await loadSnapshot(false)
      void listConversations(client).then((value) => setChats(value.items)).catch(() => undefined)
      window.dispatchEvent(new Event('orin:conversations-updated'))
    } catch (caught) {
      if (uploadedId && !sent) void deleteUpload(client, uploadedId).catch(() => undefined)
      if (!sent) {
        if (!preserveComposer) setMessage(rawText)
        setPendingUserMessage(null)
      }
      setError('Não foi possível enviar. Tente novamente.')
      if (preserveComposer) throw caught
    } finally {
      setSendingOversizedInput(false)
    }
  }

  async function sendOversizedInputAsFile() {
    if (!oversizedInput) return
    await sendOversizedTextAutomatically(oversizedInput.text, oversizedInput.attachments)
  }

  const stop = useCallback(async (options?: { keepSubagents?: boolean } | unknown) => {
    if (stopping) return
    const keepSubagents = Boolean(
      options && typeof options === 'object' && 'keepSubagents' in options && (options as { keepSubagents?: boolean }).keepSubagents,
    )
    setStopping(true)
    const runningIds = (conversation?.turns ?? [])
      .filter((turn) => RUNNING_STATES.has(turn.state))
      .map((turn) => turn.turn_id)
    if (runningIds.length > 0) {
      setCancelledTurnIds((current) => new Set([...current, ...runningIds]))
      setConversation((current) => current === null ? current : {
        ...current,
        state: 'cancelled',
        turns: current.turns.map((turn) => runningIds.includes(turn.turn_id)
          ? { ...turn, state: 'cancelled', finished_at: turn.finished_at ?? new Date().toISOString() }
          : turn),
      })
    }
    try {
      const receipt = keepSubagents
        ? await cancelConversation(client, conversationId, { keepSubagents: true })
        : await cancelConversation(client, conversationId)
      if (receipt.cancelling.length > 0) {
        const cancelled = new Set(receipt.cancelling)
        setCancelledTurnIds((current) => new Set([...current, ...cancelled]))
        setConversation((current) => current === null ? current : {
          ...current,
          state: 'cancelled',
          turns: current.turns.map((turn) => cancelled.has(turn.turn_id)
            ? { ...turn, state: 'cancelled', finished_at: turn.finished_at ?? new Date().toISOString() }
            : turn),
        })
      }
      await loadSnapshot(false)
      window.dispatchEvent(new Event('orin:conversations-updated'))
    } catch {
      setError('Não foi possível parar a execução.')
    } finally {
      setStopping(false)
    }
  }, [client, conversation?.turns, conversationId, loadSnapshot, stopping])

  /** W7: Enter (or queue button) while a turn runs queues text and/or attachments for it. */
  async function queueMessage() {
    const text = message.trim()
    const readyUploads = readyUploadIds()
    if (!attachmentsReady) return
    if ((!text && readyUploads.length === 0) || text.startsWith('/')) return
    setMessage('')
    setError(null)
    let oversizedUploadId: string | null = null
    try {
      let effectiveText = text
      let uploadIds = readyUploads
      if (text.length > MAX_MESSAGE_CHARACTERS) {
        const uploaded = await uploadFile(client, new File([text], 'prompt.txt', { type: 'text/plain;charset=utf-8' }))
        oversizedUploadId = uploaded.upload_id
        effectiveText = buildOversizedPromptMessage(text)
        uploadIds = [...readyUploads, uploaded.upload_id]
      }
      const receipt = await enqueueMessage(client, conversationId, effectiveText, uploadIds)
      if (readyUploads.length > 0) resetAttachments()
      if (receipt.queued && receipt.queueId) {
        const qid = receipt.queueId
        setQueue((current) => (
          current.some((item) => item.queueId === qid)
            ? current
            : [
                ...current,
                {
                  queueId: qid,
                  content: effectiveText,
                  createdAt: new Date().toISOString(),
                  ...(receipt.attachments.length > 0 ? { attachments: receipt.attachments } : {}),
                },
              ]
        ))
      }
      if (!receipt.queued) await loadSnapshot(false) // the turn had already ended: the text was sent as a new turn
      await refreshQueue()
    } catch {
      if (oversizedUploadId) void deleteUpload(client, oversizedUploadId).catch(() => undefined)
      setMessage(text)
      setError('Não foi possível pôr a mensagem na fila.')
    }
  }

  async function sendFromScene(rawText: string) {
    const text = rawText.trim()
    if (!text) return
    if (running || stopping) {
      setError(null)
      try {
        const receipt = await enqueueMessage(client, conversationId, text)
        if (!receipt.queued) await loadSnapshot(false)
        await refreshQueue()
      } catch (caught) {
        setError('Não foi possível pôr a mensagem na fila.')
        throw caught
      }
      return
    }
    await submit(text, false, undefined, { fromScene: true })
  }

  async function stopAgentFromScene(agentId: string): Promise<SceneAgentControlResult> {
    if (!conversationId || !agentId) {
      return { ok: false, reason: 'error', message: 'Subagente inválido.' }
    }
    try {
      await stopConversationAgent(client, conversationId, agentId)
      return { ok: true }
    } catch (caught) {
      if (
        caught instanceof ApiError &&
        caught.status === 409 &&
        caught.code.toUpperCase() === 'AGENT_NOT_RUNNING'
      ) {
        return { ok: false, reason: 'not_running' }
      }
      return {
        ok: false,
        reason: 'error',
        message: 'Não foi possível parar o subagente.',
      }
    }
  }

  async function messageAgentFromScene(
    agentId: string,
    rawText: string,
  ): Promise<SceneAgentControlResult> {
    const text = rawText.trim()
    if (!conversationId || !agentId || !text) {
      return { ok: false, reason: 'error', message: 'Mensagem inválida.' }
    }
    try {
      const receipt = await sendConversationAgentMessage(client, conversationId, agentId, text)
      if (receipt.control_id) handleAgentMessageSent({ controlId: receipt.control_id, agentId, message: text })
      return { ok: true }
    } catch (caught) {
      if (
        caught instanceof ApiError &&
        caught.status === 409 &&
        caught.code.toUpperCase() === 'AGENT_NOT_RUNNING'
      ) {
        return { ok: false, reason: 'not_running' }
      }
      return {
        ok: false,
        reason: 'error',
        message: 'Não foi possível enviar a mensagem ao subagente.',
      }
    }
  }

  /** W7 "send now": stop the running turn, wait until it has stopped, then send the text. */
  /** W7-R9: waits until the stopped turn is no longer running; false when it still runs after the wait. */
  async function waitUntilStopped(): Promise<boolean> {
    for (let attempt = 0; attempt < 20; attempt += 1) {
      const snapshot = await loadSnapshot(false).catch(() => null)
      if (snapshot && !snapshot.turns.some((turn) => RUNNING_STATES.has(turn.state))) return true
      await new Promise((resolve) => setTimeout(resolve, 500))
    }
    return false
  }

  async function sendNow(text: string, queueId?: string, queuedAttachments?: MessageAttachment[]) {
    const clean = text.trim()
    const hasQueuedAttachments = Boolean(queueId && queuedAttachments && queuedAttachments.length > 0)
    if ((!clean && !hasQueuedAttachments) || queueBusy) return
    if (!running && !queueId) {
      setMessage('')
      await submit(clean, true)
      return
    }
    setQueueBusy(true)
    try {
      await stop({ keepSubagents: true })
      if (!(await waitUntilStopped())) {
        setError('O turno ainda está rodando; a mensagem não foi enviada. Tente de novo quando ele parar.')
        return
      }
      if (queueId && hasQueuedAttachments) {
        // Preserve already-promoted workspace attachments atomically via /queue/{id}/defer.
        try {
          await deferConversationQueuedInput(client, conversationId, queueId)
        } catch (caught) {
          if (caught instanceof ApiError && (caught.status === 404 || caught.status === 409)) {
            setError('O agente já leu esta mensagem.')
            return
          }
          throw caught
        }
        await loadSnapshot(false)
        window.dispatchEvent(new Event('orin:conversations-updated'))
        return
      }
      if (queueId) {
        // The turn may have read the item already: then the server answers 404 and the text is not sent again.
        const cancelled = await removeQueued(client, conversationId, queueId).catch((caught: unknown) => {
          if (caught instanceof ApiError && caught.status === 404) return false
          throw caught
        })
        if (!cancelled) {
          setError('O agente já leu esta mensagem.')
          return
        }
      }
      // W7-R14: a built-in command or a `!` shell turn is not a prompt: it runs as Enter would run it.
      if (clean.startsWith('/') || (conversationMode === 'code' && clean.startsWith('!'))) {
        await submit(clean, true)
        return
      }
      if (!queueId) setMessage('')
      if (clean.length > MAX_MESSAGE_CHARACTERS) {
        await sendOversizedTextAutomatically(clean, [])
        return
      }
      setPendingUserMessage({ message_id: pendingMessageId(), role: 'user', content: clean, status: 'completed', retryable: false, attachments: [], command: null })
      await sendChatMessage(clean, [])
      await loadSnapshot(false)
    } catch {
      setPendingUserMessage(null)
      setError('Não foi possível enviar agora. A mensagem continua com você.')
      // The text is not lost: back in an empty composer, or else queued again behind what the person is typing.
      if (!hasQueuedAttachments && clean) {
        if (composerTextRef.current.trim()) {
          await enqueueMessage(client, conversationId, clean).catch(() => setError('Não foi possível guardar a mensagem. Ela não foi enviada.'))
        } else {
          setMessage(clean)
        }
      }
    } finally {
      setQueueBusy(false)
      await refreshQueue()
    }
  }

  /** W7: the rewind picker; from a turn's "voltar a este ponto", it starts on that turn's message. */
  async function openRewind(turnId?: string) {
    const initialMessageId = turnId
      ? messages.find((item) => item.role === 'user' && item.turn_id === turnId)?.message_id ?? null
      : null
    setRewindState({ history: [], busy: true, error: null, initialMessageId })
    try {
      setRewindState({ history: await getFileHistory(client, conversationId), busy: false, error: null, initialMessageId })
    } catch {
      setRewindState({ history: [], busy: false, error: null, initialMessageId })
    }
  }
  const openRewindRef = useRef(openRewind)
  useEffect(() => {
    openRewindRef.current = openRewind
  })
  const handleOpenRewindTurn = useCallback((turnId: string) => {
    void openRewindRef.current(turnId)
  }, [])

  async function rewindTo(messageId: string, mode: RewindMode, forceUnbacked: readonly string[] = []) {
    setRewindState((current) => (current ? { ...current, busy: true, error: null } : current))
    try {
      if (mode === 'code') {
        const result = await rewindCode(client, conversationId, messageId, forceUnbacked)
        setRewindState(null)
        setCommandNotice(`Código restaurado: ${result.restored.length + result.deleted.length} arquivo(s)${result.unbacked.length > 0 ? `, ${result.unbacked.length} sem cópia para desfazer` : ''}.`)
        await loadSnapshot(false)
        return
      }
      const result = await rewindMessage(client, conversationId, messageId, mode, forceUnbacked)
      setRewindState(null)
      window.dispatchEvent(new Event('orin:conversations-updated'))
      navigate(`/chats/${result.fork.conversationId}`, { state: { prefill: result.fork.prompt ?? '' } })
    } catch (caught) {
      const blocked = caught instanceof ApiError && caught.code === 'rewind_blocked'
      // W7: when only the size of some files blocks the rewind, the picker offers to restore them anyway.
      const files = blocked ? caught.blockedFiles : []
      const onlySize = files.length > 0 && files.every((file) => file.reason === TOO_LARGE_TO_BACK_UP)
      setRewindState((current) => (current ? {
        ...current, busy: false,
        error: blocked
          ? (onlySize ? 'Nada foi mudado ainda.' : 'Alguns arquivos não puderam ser restaurados (grandes demais ou fora da pasta); nada foi mudado.')
          : 'Não foi possível voltar a esta mensagem.',
        unbackable: onlySize ? files.map((file) => file.path) : [],
        unbackableFor: onlySize ? messageId : null,
      } : current))
    }
  }

  const [projectMenuConversationId, setProjectMenuConversationId] = useState<string | null>(null)
  const projectMenuOpen = projectMenuConversationId === conversationId

  const focusComposer = useCallback(() => setComposerFocusSignal((n) => n + 1), [])
  const { triggerBtwComposer, insertBtwIntoComposer, continueBtwInFork } = useBtwChatControls({
    btw,
    client,
    conversationId,
    conversationTitle: conversation?.title ?? '',
    projectId: conversation?.project_id ?? projectId ?? null,
    escapeBlocked: Boolean(
      oversizedInput ||
      previewReference ||
      pendingToolPermissions.length > 0 ||
      liveVoiceOpen ||
      pulseStudioOpen ||
      tasksOpen ||
      projectMenuOpen,
    ),
    setMessage,
    focusComposer,
    notify: setCommandNotice,
    navigate,
  })

  useEffect(() => {
    if (!running || stopping) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (isKeyboardCaptureEvent(event)) return
      if (event.key !== 'Escape' || event.defaultPrevented) return
      if (btw.isOpen) return
      if (pendingToolPermissions.length > 0) return
      if (oversizedInput || previewReference) return
      if (liveVoiceOpen || pulseStudioOpen || tasksOpen || projectMenuOpen) return
      if (document.querySelector('[role="dialog"], [role="listbox"], [role="search"]')) return
      event.preventDefault()
      void stop()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [
    btw.isOpen,
    pulseStudioOpen,
    liveVoiceOpen,
    oversizedInput,
    pendingToolPermissions.length,
    previewReference,
    projectMenuOpen,
    running,
    stop,
    stopping,
    tasksOpen,
  ])

  const [availableProjects, setAvailableProjects] = useState<Project[]>([])
  const [newProjectName, setNewProjectName] = useState('')
  const [newProjectDescription, setNewProjectDescription] = useState('')
  const [projectBusy, setProjectBusy] = useState(false)

  const toggleProjectMenu = useCallback(() => {
    setProjectMenuConversationId((openConvId) => {
      const nextOpen = openConvId !== conversationId
      if (nextOpen) {
        setNewProjectName(conversation?.title || 'Novo projeto')
        setNewProjectDescription('')
        void listProjects(client)
          .then((res) => setAvailableProjects(res.items))
          .catch(() => undefined)
      }
      return nextOpen ? conversationId : null
    })
  }, [client, conversation, conversationId])

  const handleMoveToProject = useCallback(async (targetProjectId: string | null) => {
    if (projectBusy) return
    setProjectBusy(true)
    setError(null)
    try {
      const updated = await moveConversationToProject(client, conversationId, targetProjectId)
      setConversation((prev) =>
        prev
          ? {
              ...prev,
              project_id: updated.project_id,
              project_name: updated.project_name,
              workspace: updated.workspace ?? prev.workspace,
            }
          : prev,
      )
      setProjectMenuConversationId(null)
      window.dispatchEvent(new CustomEvent('orin:projects-updated'))
      const nextUrl = targetProjectId
        ? `/projects/${encodeURIComponent(targetProjectId)}/chats/${encodeURIComponent(conversationId)}`
        : `/chats/${encodeURIComponent(conversationId)}`
      navigate(nextUrl)
    } catch {
      setError('Não foi possível mover a sessão para o projeto.')
    } finally {
      setProjectBusy(false)
    }
  }, [client, conversationId, navigate, projectBusy])

  const handleCreateProjectFromSession = useCallback(async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!newProjectName.trim() || projectBusy) return
    setProjectBusy(true)
    setError(null)
    try {
      const created = await createProject(client, {
        name: newProjectName.trim(),
        description: newProjectDescription.trim(),
        workspace_path: conversation?.workspace?.kind === 'local' ? conversation.workspace.path : null,
        workspace_acknowledged_risk: true,
        source_conversation_id: conversationId,
      })
      setConversation((prev) =>
        prev
          ? {
              ...prev,
              project_id: created.project_id,
              project_name: created.name,
            }
          : prev,
      )
      setProjectMenuConversationId(null)
      window.dispatchEvent(new CustomEvent('orin:projects-updated'))
      await loadSnapshot(false).catch(() => undefined)
      navigate(`/projects/${encodeURIComponent(created.project_id)}/chats/${encodeURIComponent(conversationId)}`)
    } catch {
      setError('Não foi possível criar o projeto a partir desta sessão.')
    } finally {
      setProjectBusy(false)
    }
  }, [client, conversation, conversationId, loadSnapshot, navigate, newProjectDescription, newProjectName, projectBusy])


  const activeConvProjectId = conversation?.project_id ?? projectId ?? null
  // A rename from the sidebar or a tab shows up here before the conversation reloads.
  const headerTitle = plainTitle((conversationId ? sessionTitles[conversationId] : undefined) ?? conversation?.title ?? 'Conversa')
  const onTitleChangeRef = useRef(onTitleChange)
  useEffect(() => {
    onTitleChangeRef.current = onTitleChange
  }, [onTitleChange])
  useEffect(() => {
    onTitleChangeRef.current?.(headerTitle)
  }, [headerTitle])
  const activeConvProjectName =
    conversation?.project_name
    ?? conversation?.workspace?.projectName
    ?? (activeConvProjectId ? availableProjects.find((p) => p.project_id === activeConvProjectId)?.name ?? null : null)

  const { codeWorkbenchFiles, changedWorkbenchFiles, codeWorkbenchTerminalEntries, detectedPreviewUrl, latestFilePatchesByPath } = useMemo(() => {
    const fileMap = new Map<string, CodeWorkbenchFileItem>()
    const terminalList: CodeWorkbenchTerminalEntry[] = []
    const patchesByPath: Record<string, StructuredPatchHunk[]> = {}
    let previewUrl: string | undefined
    const ignoredWorkbenchTools = new Set([
      'search_files',
      'search_code',
      'grep',
      'glob',
      'glob_files',
      'list_files',
      'list_directory',
      'project_map',
      'todo_write',
    ])

    for (const event of activity.events) {
      const candidateUrl = event.detectedUrl ?? event.bashOutput?.detected_url
      if (candidateUrl) {
        previewUrl = candidateUrl
      }

      const toolName = (event.toolName ?? '').toLowerCase()
      const toolKind = (event.toolKind ?? '').toLowerCase()
      const rawPath = ignoredWorkbenchTools.has(toolName)
        ? undefined
        : event.path
          ?? event.filePath
          ?? event.diff?.path
          ?? (typeof event.payload?.file_path === 'string'
            ? event.payload.file_path
            : typeof event.payload?.path === 'string'
              ? event.payload.path
              : undefined)

      const isWriteOrEdit =
        toolName === 'write_file'
        || toolName === 'edit_file'
        || toolName === 'create_file'
        || toolName === 'notebook_edit'
        || event.type === 'code_mode.file_edited'
        || Boolean(event.structuredPatch?.length)
        || Boolean(event.diff)
      const isRead =
        !ignoredWorkbenchTools.has(toolName)
        && (
          toolName === 'read_file'
          || toolName === 'view_file'
          || (toolKind === 'filesystem' && !isWriteOrEdit)
        )

      if (rawPath && (isWriteOrEdit || isRead)) {
        const cleanPath = normalizeWorkbenchPath(rawPath, conversation?.workspace?.path)
        const isInternalArtifactPath =
          cleanPath === '.orin'
          || cleanPath.startsWith('.orin/')
          || cleanPath.includes('/.orin/')
          || cleanPath === 'uploads'
          || cleanPath.startsWith('uploads/')
          || cleanPath.includes('/uploads/')
        if (cleanPath && !isInternalArtifactPath) {
          const patch = event.structuredPatch ?? event.diff?.structured_patch
          if (patch && patch.length > 0) {
            patchesByPath[cleanPath] = patch
          }
          const existing = fileMap.get(cleanPath)
          const nextStatus: 'modified' | 'inspected' =
            isWriteOrEdit || existing?.status === 'modified' ? 'modified' : 'inspected'
          fileMap.set(cleanPath, {
            path: cleanPath,
            status: nextStatus,
            addedLines: event.addedLines ?? event.diff?.added_lines ?? existing?.addedLines,
            removedLines: event.removedLines ?? event.diff?.removed_lines ?? existing?.removedLines,
            structuredPatch: patch && patch.length > 0 ? patch : existing?.structuredPatch,
          })
        }
      }

      const isTerminal =
        toolKind === 'terminal'
        || toolName === 'run_command'
        || toolName === 'bash'
        || toolName === 'powershell'
        || Boolean(event.command)
        || Boolean(event.bashOutput?.command)

      if (isTerminal) {
        const command = event.command ?? event.bashOutput?.command ?? event.label ?? 'command'
        const stdout = event.bashOutput?.stdout
        const stderr = event.bashOutput?.stderr
        const rawChunk = typeof event.payload?.output_chunk === 'string' ? event.payload.output_chunk : ''
        const output = [stdout, stderr, event.outputTail].filter(Boolean).join('\n') || undefined
        const status: CodeWorkbenchTerminalEntry['status'] =
          event.state === 'failed'
            ? 'failed'
            : event.state === 'working' || event.state === 'queued'
              ? 'running'
              : 'completed'
        const invKey = typeof event.payload?.invocation_id === 'string' && event.payload.invocation_id
          ? event.payload.invocation_id
          : null
        const existingIdx = invKey ? terminalList.findIndex((item) => item.id === invKey) : -1
        if (existingIdx >= 0) {
          const prev = terminalList[existingIdx]
          const nextChunks = rawChunk ? [...(prev.chunks ?? []), rawChunk] : prev.chunks
          terminalList[existingIdx] = {
            ...prev,
            output: output ?? prev.output,
            chunks: nextChunks,
            status,
          }
        } else {
          terminalList.push({
            id: invKey || event.eventId || `term-${terminalList.length}`,
            command,
            output,
            ...(rawChunk ? { chunks: [rawChunk] } : {}),
            status,
          })
        }
      }
    }

    const allWorkbenchFiles = Array.from(fileMap.values())
    return {
      codeWorkbenchFiles: allWorkbenchFiles,
      changedWorkbenchFiles: allWorkbenchFiles.filter((file) => file.status === 'modified' || file.status === 'added'),
      codeWorkbenchTerminalEntries: terminalList,
      detectedPreviewUrl: previewUrl,
      latestFilePatchesByPath: patchesByPath,
    }
  }, [activity.events, conversation?.workspace?.path])

  // PreviewStart / PreviewOpen results open the Bancada on the Preview tab while the agent works.
  const workbenchPreview = useMemo(() => derivePreviewFromEvents(activity.events), [activity.events])
  const workbenchFileChangeToken = useMemo(() => deriveFileChangeToken(activity.events), [activity.events])
  const handledPreviewTokenRef = useRef<string | null | undefined>(undefined)
  useEffect(() => {
    const token = workbenchPreview?.token ?? null
    const firstObservation = handledPreviewTokenRef.current === undefined
    if (token === handledPreviewTokenRef.current) return
    handledPreviewTokenRef.current = token
    // History (an idle conversation, or the first snapshot) never pops the panel open.
    if (isPanel || firstObservation || !running || !token || conversationMode !== 'code') return
    setWorkbenchOpen(true)
    setWorkbenchTab('preview')
  }, [conversationMode, isPanel, running, workbenchPreview?.token])

  const showBrowserOnlyWorkbench =
    !isPanel &&
    browserHumanHandoffEnabled &&
    conversationMode !== 'code' &&
    pendingBrowserHandoffKey !== null &&
    browserHandoffOpenedForKey === pendingBrowserHandoffKey
  const showWorkbench = !isPanel && ((conversationMode === 'code' && workbenchOpen) || showBrowserOnlyWorkbench)
  const isCodeSplit = showWorkbench
  const chatMainRef = useRef<HTMLElement | null>(null)
  const {
    width: chatPaneWidth,
    minWidth: chatPaneMinWidth,
    maxWidth: chatPaneMaxWidth,
    isResizing: chatPaneResizing,
    setIsResizing: setChatPaneResizing,
    previewWidth: previewChatPaneWidth,
    commitWidth: commitChatPaneWidth,
    resetWidth: resetChatPaneWidth,
    style: chatPaneStyle,
  } = useChatPaneWidth({
    enabled: isCodeSplit,
    containerRef: chatMainRef,
    railWidth: inWorkspaceShell ? 0 : undefined,
  })

  const toggleLiveVoiceFromShell = useCallback(() => {
    setLiveVoiceOpen((prev) => !prev)
  }, [setLiveVoiceOpen])
  const selectChatModeFromHeader = useCallback(() => {
    setLiveVoiceOpen(false)
  }, [setLiveVoiceOpen])
  const openSceneFromHeader = useCallback(() => {
    // Read before the Cena replaces the thread: a shorter page would clamp the offset.
    if (!sceneOpen && scrollRef.current) {
      chatScrollRestoreRef.current = { conversationId, top: scrollRef.current.scrollTop }
    }
    setSceneOpen(true)
  }, [conversationId, sceneOpen])

  const chatHeaderLeft = (
    <ChatHeaderLeft
      headerTitle={headerTitle}
      conversationMode={conversationMode}
      activeConvProjectId={activeConvProjectId}
      activeConvProjectName={activeConvProjectName}
      workspaceFolderName={conversation?.workspace?.folderName ?? null}
      workspacePath={conversation?.workspace?.path ?? null}
      railCollapsed={inWorkspaceShell ? railCollapsed : false}
      onExpandRail={inWorkspaceShell ? toggleRail : undefined}
    />
  )

  const { removePulseLocal } = usePulseLive()
  const resolvedPulseId = pulseIdOverride ?? activePulse?.pulse_id ?? null
  const handleProactiveActionResolved = useCallback(() => {
    void loadSnapshot(false)
    emitPulseUpdatedEvent({
      reason: 'proactive_action_resolved',
      pulseId: resolvedPulseId,
    })
  }, [loadSnapshot, resolvedPulseId])

  const chatHeaderCenter = (
    <ChatHeaderCenterPill
      conversationMode={conversationMode}
      pulseName={pulseDisplayName}
      pulseMascotFamily={pulseMascotFamily}
      pulseMascotPreset={pulseMascotPreset}
      pulseMascotConfig={activePulse?.mascot_config}
      pulseAvatarState={headerPulseState}
      pulseAvatarLayoutId={
        !liveVoiceOpen && !isPulseHeroVisible
          ? pulseAvatarLayoutId(activePulse?.pulse_id)
          : undefined
      }
      hidePulseIdentity={isPulseHeroVisible}
      provider={effectiveChatProvider}
      providers={providerNames}
      onProviderChange={changeChatProvider}
      models={chatModels}
      modelId={effectiveChatModelId}
      onModelChange={setChatModelId}
      onSelectAuto={selectChatAuto}
      sharedPoolReady={sharedPoolReady}
      loading={chatModelsLoading}
      failed={chatModelsFailed}
      disabled={running || stopping}
      openSignal={modelPickerSignal}
      contextUsage={contextUsage}
      conversationMetaLabel={conversation ? `${conversation.provider} · ${conversation.model_id}` : null}
    />
  )

  const chatHeaderRight = (
    <ChatHeaderRight
      conversationMode={conversationMode}
      liveVoiceOpen={liveVoiceOpen}
      onToggleLiveVoice={toggleLiveVoiceFromShell}
      onSelectChatMode={selectChatModeFromHeader}
      workbenchOpen={workbenchOpen}
      workbenchFileCount={codeWorkbenchFiles.length}
      onToggleWorkbench={() => setWorkbenchOpen((prev) => !prev)}
      contextUsage={contextUsage}
      sceneOpen={sceneOpen}
      onSelectChatView={() => setSceneOpen(false)}
      onSelectSceneView={openSceneFromHeader}
      showOverview={showOverview}
      onToggleOverview={() => navigate(showOverview ? conversationPath : `${defaultConversationPath}/overview`)}
      onOpenInCode={() => navigate(activeConvProjectId ? `/projects/${encodeURIComponent(activeConvProjectId)}/new?mode=code` : '/?mode=code')}
      onOpenHistory={() => { void openRewind() }}
      workspaceDrawerOpen={workspaceDrawerOpen}
      onToggleWorkspaceDrawer={toggleWorkspaceDrawer}
      friendSoulOpen={pulseStudioOpen}
      onToggleFriendSoul={() => setPulseStudioOpen((prev) => !prev)}
      liveVoiceSettingsOpen={liveVoiceSettingsOpen}
      onToggleLiveVoiceSettings={() => setLiveVoiceSettingsOpen((prev) => !prev)}
      projectMenuOpen={projectMenuOpen}
      onToggleProjectMenu={toggleProjectMenu}
      activeConvProjectId={activeConvProjectId}
      activeConvProjectName={activeConvProjectName}
      availableProjects={availableProjects}
      projectBusy={projectBusy}
      onMoveToProject={(targetProjectId) => { void handleMoveToProject(targetProjectId) }}
      newProjectName={newProjectName}
      onNewProjectNameChange={setNewProjectName}
      newProjectDescription={newProjectDescription}
      onNewProjectDescriptionChange={setNewProjectDescription}
      onCreateProjectFromSession={(event) => { void handleCreateProjectFromSession(event) }}
      workspacePath={conversation?.workspace?.path ?? null}
      workspaceFolderName={conversation?.workspace?.folderName ?? null}
      hasScheduledOrigin={Boolean(conversation?.turns.some((turn) => turn.scheduled_by_schedule_id))}
    />
  )

  const chatPinnedBar = hasPinnedSessions ? (
    <PinnedSessionTabs
      client={client}
      current={conversation && conversationId ? {
        id: conversationId,
        title: conversation.title,
        mode: conversationMode,
        projectId: activeConvProjectId,
        state: effectiveSessionState ?? undefined,
      } : null}
      fallback={null}
    />
  ) : null

  const chatShellSlots = useMemo(
    () =>
      !isPanel && inWorkspaceShell
        ? {
            hasPortalHeaderCenter: true,
            hasPortalPinnedBar: true,
            hideVoiceButton: true,
            onStartVoice: toggleLiveVoiceFromShell,
            voiceButtonTestId: 'chat-voice-button',
            activeConversationId: conversationId,
            liveVoiceOpen,
          }
        : null,
    [conversationId, inWorkspaceShell, isPanel, liveVoiceOpen, toggleLiveVoiceFromShell],
  )
  useWorkspaceShellSlots(chatShellSlots)

  const panelModelPicker = isPanel && effectiveChatProvider ? (
    <ModelPicker
      variant="unified"
      compactAutoLabel
      providers={providerNames}
      provider={effectiveChatProvider}
      onProviderChange={changeChatProvider}
      models={chatModels}
      modelId={effectiveChatModelId}
      onModelChange={setChatModelId}
      onSelectAuto={selectChatAuto}
      sharedPoolReady={sharedPoolReady}
      loading={chatModelsLoading}
      failed={chatModelsFailed}
      disabled={running || stopping}
      openSignal={modelPickerSignal}
    />
  ) : undefined

  const ContainerTag = isPanel ? 'section' : 'main'

  return (
    <PipelineProjectionContext.Provider value={activity.pipelines}>
    <ContainerTag
      ref={chatMainRef}
      className={[
        'chat',
        isPanel ? 'conversation-pane conversation-pane--panel' : '',
        !isPanel && isCodeSplit ? 'chat--code-split' : '',
        !isPanel && isCodeSplit && chatPaneResizing ? 'chat--resizing' : '',
        isPulseConversation ? 'chat--pulse-friendly' : '',
        liveVoiceOpen ? 'chat--live-open' : '',
        className ?? '',
      ]
        .filter(Boolean)
        .join(' ')}
      style={isPanel ? undefined : chatPaneStyle}
      aria-label={isPanel ? headerTitle : undefined}
      data-testid={isPanel ? 'conversation-pane' : undefined}
      data-variant={isPanel ? 'panel' : undefined}
    >
      <PushNotificationToast notice={pushNotice} onDismiss={dismissPushNotice} />
      {infoPanel && <CommandInfoDialog panel={infoPanel} commands={chatCommands.offered} onClose={() => setInfoPanel(null)} />}
      {tasksOpen && <TasksPanel client={client} conversationId={conversationId} agentMessages={agentMessages} agentProgress={agentProgress} onAgentMessageSent={handleAgentMessageSent} onClose={() => setTasksOpen(false)} />}
      {transcriptOpen && <TranscriptView messages={messages} events={activity.events} onClose={() => setTranscriptOpen(false)} />}
      {rewindState && (
        <RewindPicker
          messages={messages.filter((item) => item.role === 'user' && !item.message_id.startsWith('pending-') && !isQueuedAnswerMessage(item)).map((item) => ({ messageId: item.message_id, content: item.content }))}
          history={rewindState.history}
          busy={rewindState.busy}
          error={rewindState.error}
          initialMessageId={rewindState.initialMessageId ?? null}
          unbackable={rewindState.unbackable ?? []}
          unbackableFor={rewindState.unbackableFor ?? null}
          projectName={activeConvProjectName}
          filePatches={latestFilePatchesByPath}
          onRewind={(messageId, mode, force) => { void rewindTo(messageId, mode, force) }}
          onClose={() => setRewindState(null)}
        />
      )}
      {!isPanel && inWorkspaceShell && portalHosts.headerLeftEl && createPortal(chatHeaderLeft, portalHosts.headerLeftEl)}
      {!isPanel && inWorkspaceShell && portalHosts.headerCenterEl && createPortal(chatHeaderCenter, portalHosts.headerCenterEl)}
      {!isPanel && inWorkspaceShell && portalHosts.headerRightEl && createPortal(chatHeaderRight, portalHosts.headerRightEl)}
      {!isPanel && inWorkspaceShell && portalHosts.pinnedBarEl && chatPinnedBar && createPortal(chatPinnedBar, portalHosts.pinnedBarEl)}
      {!isPanel && !inWorkspaceShell && (
        <>
          <header className="chat__bar canvas-header canvas-header--glass" data-testid="canvas-header" aria-hidden={liveVoiceOpen || undefined}>
            <div className="chat__bar-left canvas-header__left">{chatHeaderLeft}</div>
            <div className="chat__title canvas-header__center">{chatHeaderCenter}</div>
            <div className="chat__bar-actions canvas-header__right">
              {chatHeaderRight}
              <CommandPalette conversations={chats} />
              <OrinActivityCenter
                client={client}
                activeConversationId={conversationId}
                liveVoiceOpen={liveVoiceOpen}
              />
            </div>
          </header>
          {chatPinnedBar && (
            <div className="canvas-pinned-bar" data-testid="canvas-pinned-bar">
              {chatPinnedBar}
            </div>
          )}
        </>
      )}

      {!isPanel && !inWorkspaceShell && preferencesOpen && (
        <PreferencesModal
          open={preferencesOpen}
          onClose={() => setPreferencesOpen(false)}
          client={client}
        />
      )}

      {!isPanel && !inWorkspaceShell && (
        <aside className="workspace-navigation">
          <WorkspaceNavigation
            client={client}
            onChatsChange={setChats}
            onOpenPreferences={() => setPreferencesOpen(true)}
            initialView={projectId ? 'projects' : undefined}
          />
        </aside>
      )}

      {isPanel && (
        <header className="conversation-pane__header" data-testid="conversation-pane-header" aria-hidden={liveVoiceOpen || undefined}>
          <h2 className="conversation-pane__title" title={headerTitle}>
            {headerTitle}
          </h2>
          {panelHeader && (
            <div className="conversation-pane__header-extra">
              {panelHeader}
            </div>
          )}
        </header>
      )}

      <div className="chat__body" aria-hidden={liveVoiceOpen || undefined} style={!isPanel && conversationMode === 'code' && workspaceDrawerOpen ? { position: 'relative' } : undefined}>
        {!isPanel && customTheme.active && (
          <>
            <div
              className="orin-theme-sticker orin-theme-sticker--chat-top-right"
              data-testid="theme-chat-sticker-top-right"
              aria-hidden="true"
            />
            <div
              className="orin-theme-sticker orin-theme-sticker--chat-bottom-right"
              data-testid="theme-chat-sticker-bottom-right"
              aria-hidden="true"
            />
          </>
        )}
        <div className="chat__scroll" ref={scrollRef} onScroll={(event) => {
          if (sceneOpen) return
          const element = event.currentTarget
          const { nextPinned, shouldReanchorToBottom } = evaluateScrollEvent(
            scrollGuardRef.current,
            pinnedRef.current,
            {
              scrollTop: element.scrollTop,
              scrollHeight: element.scrollHeight,
              clientHeight: element.clientHeight,
            },
            performance.now(),
          )
          if (shouldReanchorToBottom) {
            element.scrollTop = element.scrollHeight
            syncScrollGuardMetrics(scrollGuardRef.current, element)
            return
          }
          pinnedRef.current = nextPinned
          setAtBottom((current) => current === nextPinned ? current : nextPinned)
          if (nextPinned) setNewActivityCount(0)
          const isScrollable = element.scrollHeight > element.clientHeight + 40
          if (isScrollable && !nextPinned && element.scrollTop < 220) {
            if ((hiddenMessageCount > 0 || hasOlderMessages) && !loadingOlderMessagesRef.current) {
              void loadOlderMessages(hiddenMessageCount)
            } else if (
              hasOlderActivities &&
              !loadingOlderRef.current &&
              oldestActivityId !== null &&
              autoActivityBlockedIdRef.current !== oldestActivityId
            ) {
              void loadOlderActivities()
            }
          }
        }}>
          {/* The Pulse chat keeps its character pinned at the top instead; the sticky prompt
              would sit on top of it (and Pulse exchanges are short enough not to need it). */}
          {!sceneOpen && !loadFailure && !showPulseChatHero && (
            <StickyUserMessage
              scrollRef={scrollRef}
              reducedMotion={Boolean(reduced)}
              items={visibleStickyItems}
            />
          )}
          {sceneOpen ? (
            <SceneView
              events={sceneEvents}
              todos={activity.todos}
              running={running}
              paused={teamPaused}
              openQuestionTurnIds={openQuestionTurnIds}
              actions={{
                onToolPermission: submitToolPermissionDecision,
                onAnswer: submitQuestionAnswers,
                onMcpApprove: submitMcpApproval,
                onMcpDecline: declineMcpApproval,
                onPluginApprove: submitPluginApproval,
                onPluginDecline: declinePluginApproval,
                onApprovePlanAcceptEdits: handleApprovePlanAcceptEdits,
                onApprovePlanAskPermissions: handleApprovePlanAskPermissions,
                onRequestPlanChanges: handleRequestPlanChanges,
              }}
              onSendToOrin={sendFromScene}
              onStopAgent={stopAgentFromScene}
              onMessageAgent={messageAgentFromScene}
              onPauseTeam={() => setTeamPaused((prev) => !prev)}
              onBackToChat={() => setSceneOpen(false)}
              onResolveDecision={(optionValue) => {
                setSceneOpen(false)
                void submit(optionValue)
              }}
              onOpenDeliverable={(deliverable) => {
                if (deliverable.path) {
                  setPreviewReference({ conversationId, path: deliverable.path, name: deliverable.fileName })
                }
              }}
            />
          ) : (
          <>
          {showPulseChatHero && (
            <PulseChatHero
              displayName={pulseDisplayName || t('pulse.aria.defaultName')}
              family={pulseMascotFamily}
              preset={pulseMascotPreset}
              mascotConfig={activePulse?.mascot_config ?? null}
              state={livePulseState}
              lastCycle={activePulse?.last_cycle ?? null}
              workingDetail={livePulseWorkingDetail}
              running={running}
              pendingCount={awaitingUserCount(activePulse)}
              layoutId={!liveVoiceOpen ? pulseAvatarLayoutId(activePulse?.pulse_id) : undefined}
              scrollContainerRef={scrollRef}
              onOpenStudio={() => setPulseStudioOpen(true)}
            />
          )}
          <div className="chat__thread" ref={threadRef} role="log" aria-live="polite" aria-relevant="additions text">
            {!loading && loadFailure && (
              <section className="chat__load-error" role="alert">
                <h2>Não foi possível abrir esta conversa</h2>
                <p>{loadFailure}</p>
                <div>
                  <button type="button" className="ghost-button" onClick={() => { setLoading(true); setLoadAttempt((value) => value + 1) }}>Tentar novamente</button>
                  <Link className="ghost-button" to="/">Nova conversa</Link>
                </div>
              </section>
            )}
            {loading && <p className="chat__placeholder" role="status">Carregando conversa…</p>}
            {!loading && messages.length === 0 && <p className="chat__placeholder" data-theme-empty-state="chat">Esta conversa ainda não tem mensagens.</p>}

            {!loading && !loadFailure && hasMoreTurns && oldestTurnCursor && (
              <div className="flex justify-center py-2">
                <button
                  type="button"
                  data-testid="load-older-turns"
                  disabled={loadingOlderTurns}
                  onClick={() => { void loadOlderTurns() }}
                  className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border-subtle)] bg-[var(--surface-raised)] px-3.5 py-1 text-xs text-[var(--text-secondary)] hover:border-[var(--accent-primary)] hover:text-[var(--text-primary)] disabled:opacity-60 transition-colors"
                >
                  {loadingOlderTurns ? 'Carregando turnos anteriores…' : 'Carregar turnos anteriores'}
                </button>
              </div>
            )}

            {!loading && !loadFailure && (hiddenMessageCount > 0 || hasOlderMessages) && (
              <div className="flex justify-center py-2">
                <button
                  type="button"
                  data-testid="load-older-messages"
                  disabled={loadingOlderMessages}
                  onClick={() => { void loadOlderMessages(hiddenMessageCount) }}
                  className="chat__load-older-btn"
                >
                  {loadingOlderMessages
                    ? 'Carregando mensagens anteriores…'
                    : hiddenMessageCount > 0
                      ? `↑ Mostrar mensagens anteriores (${hiddenMessageCount}${hasOlderMessages ? '+' : ''})`
                      : '↑ Carregar mensagens anteriores'}
                </button>
              </div>
            )}

            {!loading && !loadFailure && hasOlderActivities && oldestActivityId !== null && (
              <div className="flex justify-center py-2">
                <button
                  type="button"
                  data-testid="load-older-activities-top"
                  disabled={loadingOlderActivities}
                  onClick={() => { void loadOlderActivities() }}
                  className="chat__load-older-btn"
                >
                  {loadingOlderActivities
                    ? 'Carregando ações anteriores…'
                    : '↑ Carregar ações anteriores'}
                </button>
              </div>
            )}

            {!loadFailure && (() => {
              const oldestTurnIdWithActivity = consolidatedEvents.find((ev) => Boolean(ev.turnId))?.turnId
              const matchingOldestIdx = oldestTurnIdWithActivity
                ? visibleMessages.findIndex((m) => m.role === 'assistant' && m.turn_id === oldestTurnIdWithActivity)
                : -1
              const firstAssistantWithTimelineIdx = visibleMessages.findIndex(
                (m) => m.role === 'assistant' && (timelinesByMessage.get(m.message_id)?.length ?? 0) > 0,
              )
              const firstAssistantIdx = visibleMessages.findIndex((m) => m.role === 'assistant')
              const targetOlderIdx =
                matchingOldestIdx !== -1
                  ? matchingOldestIdx
                  : firstAssistantWithTimelineIdx !== -1
                    ? firstAssistantWithTimelineIdx
                    : firstAssistantIdx

              let lastNonAnswerUserIdx = -1
              for (let i = visibleMessages.length - 1; i >= 0; i -= 1) {
                const candidate = visibleMessages[i]
                if (candidate.role === 'user' && !isQueuedAnswerMessage(candidate)) {
                  lastNonAnswerUserIdx = i
                  break
                }
              }

              const resolveMessageTimestamp = (idx: number): string | null => {
                const msg = visibleMessages[idx]
                if (!msg) return null
                if (msg.turn_id) {
                  const fromTurn = turnCreatedAtById.get(msg.turn_id) ?? turnById.get(msg.turn_id)?.created_at
                  if (fromTurn) return fromTurn
                }
                if (msg.role === 'assistant') {
                  const tl = timelinesByMessage.get(msg.message_id)
                  const tlTurnId = tl
                    ? tl.flatMap((seg) =>
                        seg.kind === 'activity'
                          ? seg.group.events.map((ev) => ev.turnId).filter((id): id is string => Boolean(id))
                          : seg.kind === 'thought' && seg.thought.turnId
                            ? [seg.thought.turnId]
                            : [],
                      )[0]
                    : undefined
                  const resolvedId = tlTurnId ?? resolveTurnId(consolidatedEvents, msg.message_id)
                  if (resolvedId) {
                    const fromTurn = turnCreatedAtById.get(resolvedId) ?? turnById.get(resolvedId)?.created_at
                    if (fromTurn) return fromTurn
                  }
                }
                if (msg.role === 'user') {
                  const next = visibleMessages[idx + 1]
                  if (next && next.role === 'assistant') {
                    const nextTurnId = next.turn_id ?? resolveTurnId(consolidatedEvents, next.message_id)
                    if (nextTurnId) {
                      const fromNext = turnCreatedAtById.get(nextTurnId) ?? turnById.get(nextTurnId)?.created_at
                      if (fromNext) return fromNext
                    }
                  }
                }
                return null
              }

              let prevMessageTimestampIso: string | null = null

              return visibleMessages.map((item, itemIndex) => {
                const currentTimestampIso = isPulseConversation ? resolveMessageTimestamp(itemIndex) : null
                const timestampDividerLabel =
                  isPulseConversation
                  && currentTimestampIso
                  && shouldShowPulseTimestampDivider(prevMessageTimestampIso, currentTimestampIso)
                    ? formatPulseTimestampDivider(currentTimestampIso, locale)
                    : null
                if (currentTimestampIso) {
                  prevMessageTimestampIso = currentTimestampIso
                }

                const timeline = item.role === 'assistant' ? timelinesByMessage.get(item.message_id) : undefined
                const isEarliestPartialTurn = Boolean(
                  hasOlderActivities
                  && !hasOlderMessages
                  && hiddenMessageCount === 0
                  && item.role === 'assistant'
                  && itemIndex === targetOlderIdx,
                )
                const itemTurnStillLive = item.role === 'assistant' && isLiveTurn(item.turn_id)
                const hasSubsequentUserMessage = !itemTurnStillLive && lastNonAnswerUserIdx > itemIndex
                const timelineTurnIds = timeline
                  ? Array.from(
                      new Set(
                        timeline.flatMap((seg) =>
                          seg.kind === 'activity'
                            ? seg.group.events.map((ev) => ev.turnId).filter((id): id is string => Boolean(id))
                            : seg.kind === 'thought' && seg.thought.turnId
                              ? [seg.thought.turnId]
                              : [],
                        ),
                      ),
                    )
                  : []
                const isTurnWaitingOnUser = timelineTurnIds.some((tid) => openQuestionTurnIds.has(tid))
                const isTurnFinished =
                  hasSubsequentUserMessage
                  || (!isTurnWaitingOnUser && (
                    item.status === 'completed'
                    || item.status === 'failed'
                    || item.status === 'cancelled'
                  ))
                  || timelineTurnIds.some((tid) => {
                    if (cancelledTurnIds.has(tid) || decidedPlanKeys.has(tid)) return true
                    const turnRecord = turnById.get(tid)
                    return turnRecord ? (turnRecord.state === 'completed' || turnRecord.state === 'failed' || turnRecord.state === 'cancelled') : false
                  })
                const effectiveOpenQuestionTurnIds = isTurnFinished ? EMPTY_TURN_IDS : openQuestionTurnIds
                const messageTurnId = item.role === 'assistant'
                  ? (item.turn_id ?? timelineTurnIds[0] ?? resolveTurnId(consolidatedEvents, item.message_id))
                  : null
                const matchedTurn = messageTurnId ? turnById.get(messageTurnId) : undefined
                const isCompletedSuccessTurn = Boolean(
                  matchedTurn
                  && (matchedTurn.state === 'completed' || matchedTurn.state === 'completed_with_caveats')
                  && !cancelledTurnIds.has(matchedTurn.turn_id),
                )
                const turnWorkDurationLabel = isCompletedSuccessTurn
                  ? formatTurnWorkDuration(matchedTurn?.started_at, matchedTurn?.finished_at)
                  : null
                let retryContent: string | undefined
                if (item.role === 'assistant' && item.retryable) {
                  const globalIdx = hiddenMessageCount + itemIndex
                  for (let r = globalIdx - 1; r >= 0; r -= 1) {
                    const candidate = messages[r]
                    if (candidate.role === 'user' && candidate.content.trim()) {
                      retryContent = candidate.content
                      break
                    }
                  }
                }
                const animateEntrance = !reduced && !historicalMessageIds.has(item.message_id)

                return (
                  <Fragment key={item.message_id}>
                    {timestampDividerLabel && (
                      <div className="pulse-chat__timestamp" data-testid="pulse-chat-timestamp">
                        {timestampDividerLabel}
                      </div>
                    )}
                    <ChatMessageRow
                      item={item}
                      timeline={timeline}
                      conversationId={conversationId}
                      client={client}
                      userInitial={userInitial}
                      animateEntrance={animateEntrance}
                      isEarliestPartialTurn={isEarliestPartialTurn}
                      loadingOlderActivities={loadingOlderActivities}
                      onLoadOlderActivities={handleLoadOlderActivities}
                      conversationMode={conversationMode}
                      codePermissionMode={codePermissionMode}
                      defaultProvider={effectiveChatProvider && effectiveChatProvider !== AUTO_PROVIDER ? effectiveChatProvider : undefined}
                      defaultModelId={effectiveChatModelId || undefined}
                      models={chatModelsByProvider}
                      isTurnFinished={isTurnFinished}
                      queuedBehindQuestion={Boolean(liveQuestionTurnId && item.role === 'assistant' && item.status === 'queued' && item.turn_id !== liveQuestionTurnId)}
                      turnStartedAt={isCompletedSuccessTurn ? (matchedTurn?.started_at ?? null) : null}
                      turnFinishedAt={isCompletedSuccessTurn ? (matchedTurn?.finished_at ?? null) : null}
                      turnWorkDurationLabel={turnWorkDurationLabel}
                      openQuestionTurnIds={effectiveOpenQuestionTurnIds}
                      isCopied={copiedMessageId === item.message_id}
                      retryContent={retryContent}
                      retryDisabled={item.retryable ? running : false}
                      onCopy={handleCopyAssistantMessage}
                      onRetry={handleRetryMessage}
                      onPreview={setPreviewReference}
                      onOpenRewindTurn={handleOpenRewindTurn}
                      onAnswer={submitQuestionAnswers}
                      onMcpApprove={submitMcpApproval}
                      onMcpDecline={declineMcpApproval}
                      onPluginApprove={submitPluginApproval}
                      onPluginDecline={declinePluginApproval}
                      onToolPermission={submitToolPermissionDecision}
                      onCodeSessionAccept={submitCodeSessionProposal}
                      onCodeSessionDecline={declineCodeSessionProposal}
                      onApprovePlanAcceptEdits={isTurnFinished ? undefined : handleApprovePlanAcceptEdits}
                      onApprovePlanAskPermissions={isTurnFinished ? undefined : handleApprovePlanAskPermissions}
                      onRequestPlanChanges={isTurnFinished ? undefined : handleRequestPlanChanges}
                      agentMessages={agentMessages}
                      onAgentMessageSent={handleAgentMessageSent}
                      agentProgress={agentProgress}
                      onOpenWorktree={handleOpenWorktree}
                      onAskAgentToResolveMerge={handleAskAgentToResolveMerge}
                      friendDeliveries={friendDeliveries}
                      onOpenTargetConversation={openTargetConversation}
                      onRetryMcpTool={handleRetryMcpTool}
                      onOpenBrowserTab={handleOpenBrowserTab}
                      browserHumanHandoffEnabled={browserHumanHandoffEnabled}
                      isScheduled={Boolean(item.turn_id && scheduledTurnIds.has(item.turn_id))}
                      isPulseMode={isPulseConversation}
                      pulseId={resolvedPulseId}
                      onProactiveActionResolved={isPulseConversation ? handleProactiveActionResolved : undefined}
                      hideWorkDuration={isPulseStandardMode}
                      subagentDisplayMode={subagentDisplayMode}
                      onInspectSubagent={handleInspectSubagent}
                      pulseAvatar={pulseRowAvatar}
                    />
                  </Fragment>
                )
              })
            })()}

            {!loadFailure && unclaimedEvents.length > 0 && (() => {
              const isUnclaimedTurnActive = openQuestionTurnIds.size > 0 && unclaimedEvents.some((ev) => ev.turnId && openQuestionTurnIds.has(ev.turnId))
              return conversationMode === 'code'
                ? (
                  <TurnTimeline
                    events={unclaimedEvents}
                    conversationId={conversationId}
                    client={client}
                    userInitial={userInitial}
                    defaultProvider={effectiveChatProvider && effectiveChatProvider !== AUTO_PROVIDER ? effectiveChatProvider : undefined}
                    defaultModelId={effectiveChatModelId || undefined}
                    models={chatModelsByProvider}
                    mode="code"
                    permissionMode={codePermissionMode}
                    dockActive={true}
                    onPreview={setPreviewReference}
                    openQuestionTurnIds={openQuestionTurnIds}
                    onAnswer={submitQuestionAnswers}
                    onMcpApprove={submitMcpApproval}
                    onMcpDecline={declineMcpApproval}
                    onPluginApprove={submitPluginApproval}
                    onPluginDecline={declinePluginApproval}
                    onToolPermission={submitToolPermissionDecision}
                    onCodeSessionAccept={submitCodeSessionProposal}
                    onCodeSessionDecline={declineCodeSessionProposal}
                    onOpenRewindTurn={handleOpenRewindTurn}
                    onApprovePlanAcceptEdits={isUnclaimedTurnActive ? handleApprovePlanAcceptEdits : undefined}
                    onApprovePlanAskPermissions={isUnclaimedTurnActive ? handleApprovePlanAskPermissions : undefined}
                    onRequestPlanChanges={isUnclaimedTurnActive ? handleRequestPlanChanges : undefined}
                    agentMessages={agentMessages}
                    onAgentMessageSent={handleAgentMessageSent}
                    agentProgress={agentProgress}
                    onOpenWorktree={handleOpenWorktree}
                    onAskAgentToResolveMerge={handleAskAgentToResolveMerge}
                    friendDeliveries={friendDeliveries}
                    onOpenTargetConversation={openTargetConversation}
                    onRetryMcpTool={handleRetryMcpTool}
                    onOpenBrowserTab={handleOpenBrowserTab}
                    browserHumanHandoffEnabled={browserHumanHandoffEnabled}
                    subagentDisplayMode={subagentDisplayMode}
                  />
                )
                : (
                  <ActivityStream
                    events={unclaimedEvents}
                    conversationId={conversationId}
                    client={client}
                    defaultProvider={effectiveChatProvider && effectiveChatProvider !== AUTO_PROVIDER ? effectiveChatProvider : undefined}
                    defaultModelId={effectiveChatModelId || undefined}
                    models={chatModelsByProvider}
                    onPreview={setPreviewReference}
                    openQuestionTurnIds={openQuestionTurnIds}
                    onAnswer={submitQuestionAnswers}
                    onMcpApprove={submitMcpApproval}
                    onMcpDecline={declineMcpApproval}
                    onPluginApprove={submitPluginApproval}
                    onPluginDecline={declinePluginApproval}
                    onToolPermission={submitToolPermissionDecision}
                    onCodeSessionAccept={submitCodeSessionProposal}
                    onCodeSessionDecline={declineCodeSessionProposal}
                    agentMessages={agentMessages}
                    onAgentMessageSent={handleAgentMessageSent}
                    agentProgress={agentProgress}
                    onOpenWorktree={handleOpenWorktree}
                    onAskAgentToResolveMerge={handleAskAgentToResolveMerge}
                    friendDeliveries={friendDeliveries}
                    onOpenTargetConversation={openTargetConversation}
                    onOpenBrowserTab={handleOpenBrowserTab}
                    browserHumanHandoffEnabled={browserHumanHandoffEnabled}
                  />
                )
            })()}

            {!loadFailure && activity.events.some((ev) => Boolean(ev.delegatedCodeSession)) && (() => {
              const latestDelegated = [...activity.events].reverse().find((ev) => Boolean(ev.delegatedCodeSession))?.delegatedCodeSession
              if (!latestDelegated) return null
              return (
                <CodeSessionLiveCard
                  codeConversationId={latestDelegated.code_conversation_id}
                  goal={latestDelegated.goal}
                  status={latestDelegated.status}
                  completedTodoCount={latestDelegated.completed_todo_count}
                  totalTodoCount={latestDelegated.total_todo_count}
                  activeTaskTitle={latestDelegated.active_task_title}
                  modifiedFilesCount={latestDelegated.modified_files_count}
                  examinedFilesCount={latestDelegated.examined_files_count}
                  friendlyMilestone={latestDelegated.friendly_milestone}
                  onOpenCodeSession={(codeConvId) => navigate(`/chats/${encodeURIComponent(codeConvId)}`)}
                />
              )
            })()}
            {!loadFailure && conversationMode === 'code' && changedWorkbenchFiles.length > 0 && (
              <div
                className={`code-changed-files-card${changedFilesExpanded ? ' is-expanded' : ''}`}
                data-testid="code-changed-files-card"
              >
                <div className="code-changed-files-card__header">
                  <div className="code-changed-files-card__summary">
                    <span className="code-changed-files-card__icon" aria-hidden="true">
                      <svg width="13" height="13" viewBox="0 0 16 16" fill="none">
                        <path
                          d="M4 2.5h5.5L13 6v7.5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-10a1 1 0 0 1 1-1Z"
                          stroke="currentColor"
                          strokeWidth="1.35"
                          strokeLinejoin="round"
                        />
                        <path d="M9 2.5V6h3.5" stroke="currentColor" strokeWidth="1.35" strokeLinejoin="round" />
                      </svg>
                    </span>
                    <span className="code-changed-files-card__count">
                      {changedWorkbenchFiles.length} {changedWorkbenchFiles.length === 1 ? 'arquivo alterado' : 'arquivos alterados'}
                    </span>
                    <span className="code-changed-files-card__dot" aria-hidden="true">·</span>
                    <button
                      type="button"
                      className="code-changed-files-card__btn"
                      data-testid="code-view-changes-button"
                      aria-expanded={changedFilesExpanded}
                      onClick={() => {
                        setWorkbenchOpen(true)
                        setWorkbenchTab('files')
                        setChangedFilesExpanded((prev) => !prev)
                      }}
                    >
                      Ver alterações
                    </button>
                  </div>
                  <button
                    type="button"
                    className="code-changed-files-card__chevron"
                    aria-expanded={changedFilesExpanded}
                    aria-label={changedFilesExpanded ? 'Recolher arquivos alterados' : 'Expandir arquivos alterados'}
                    onClick={() => setChangedFilesExpanded((prev) => !prev)}
                  >
                    <svg
                      width="12"
                      height="12"
                      viewBox="0 0 12 12"
                      fill="none"
                      style={{ transform: changedFilesExpanded ? 'rotate(180deg)' : 'none', transition: 'transform 150ms ease' }}
                    >
                      <path d="M3 4.5L6 7.5L9 4.5" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
                    </svg>
                  </button>
                </div>
                {changedFilesExpanded && (
                  <ul className="code-changed-files-card__list">
                    {changedWorkbenchFiles.map((file) => (
                      <li key={file.path} className="code-changed-files-card__item">
                        <button
                          type="button"
                          className="code-changed-files-card__file-btn"
                          onClick={() => {
                            setWorkbenchOpen(true)
                            setSelectedWorkbenchFile(file.path)
                            setWorkbenchTab('files')
                          }}
                        >
                          <span className="code-changed-files-card__file-path">{file.path}</span>
                          <span className={`code-changed-files-card__file-badge is-${file.status}`}>
                            {file.status === 'modified' ? 'Editado' : 'Lido'}
                          </span>
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
            <AnimatePresence>
              {!loadFailure && showAgentPulse && (
                <motion.div
                  key="pulse"
                  initial={reduced ? false : { opacity: 0, y: 6 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0 }}
                  transition={{ duration: 0.2 }}
                >
                  <AgentPulse
                    mode={mainStatusMode}
                    state={mainActiveTurnEvents.at(-1)?.state ?? 'working'}
                    detail={mainStatusDetail}
                    activeTurnId={activeTurn?.turn_id ?? null}
                  />
                </motion.div>
              )}
            </AnimatePresence>
          </div>
          </>
          )}
        </div>

        {showNewActivityButton && (
          <button
            ref={newActivityButtonRef}
            type="button"
            className="chat__new-activity"
            onClick={scrollToLatest}
          >
            Ir para o fim · {newActivityCount} novas atividades
          </button>
        )}

        {!isPanel && conversationMode === 'code' && workspaceDrawerOpen && (
          <aside
            className="chat__files-drawer chat__workspace-drawer"
            data-testid="workspace-files-drawer"
            aria-label="Arquivos do workspace"
            style={{
              position: 'absolute',
              top: 0,
              right: 0,
              bottom: 'var(--orin-chat-panel-bottom, 0)',
              width: '340px',
              maxWidth: '100%',
              background: 'var(--orin-surface-2, var(--surface-raised))',
              borderLeft: '1px solid var(--orin-border-subtle, var(--border-subtle))',
              display: 'flex',
              flexDirection: 'column',
              zIndex: 24,
              boxShadow: '-8px 0 24px rgba(0, 0, 0, 0.24)',
            }}
          >
            <div
              className="chat__workspace-drawer-header"
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                padding: '12px 16px',
                borderBottom: '1px solid var(--orin-border-subtle, var(--border-subtle))',
              }}
            >
              <h2 style={{ margin: 0, fontSize: '13px', fontWeight: 600 }}>Arquivos do workspace</h2>
              <button
                type="button"
                className="ghost-button"
                aria-label="Fechar arquivos do workspace"
                onClick={() => setWorkspaceDrawerOpen(false)}
              >
                ×
              </button>
            </div>
            <div style={{ padding: '10px 16px', borderBottom: '1px solid var(--orin-border-subtle, var(--border-subtle))' }}>
              <input
                type="search"
                value={drawerSearchQuery}
                onChange={(event) => { void handleDrawerSearchChange(event.target.value) }}
                placeholder="Filtrar arquivos…"
                aria-label="Filtrar arquivos do workspace"
                data-testid="workspace-files-search"
                style={{
                  width: '100%',
                  padding: '6px 10px',
                  borderRadius: '8px',
                  border: '1px solid var(--orin-border-subtle, var(--border-subtle))',
                  background: 'var(--surface-base, transparent)',
                  color: 'inherit',
                  fontSize: '12px',
                }}
              />
            </div>
            <ul
              className="chat__workspace-drawer-list"
              style={{
                listStyle: 'none',
                margin: 0,
                padding: '8px 12px',
                overflowY: 'auto',
                flex: 1,
              }}
            >
              {drawerFiles.length === 0 ? (
                <li className="chat__workspace-drawer-empty" style={{ padding: '8px 4px', fontSize: '12px', opacity: 0.72 }}>
                  Nenhum arquivo listado.
                </li>
              ) : (
                drawerFiles.map((filePath) => (
                  <li key={filePath} style={{ marginBottom: '2px' }}>
                    <button
                      type="button"
                      className="ghost-button"
                      style={{ width: '100%', justifyContent: 'flex-start', textAlign: 'left', fontSize: '12px' }}
                      onClick={() => setPreviewReference({ conversationId, path: filePath, name: filePath.split('/').at(-1) })}
                    >
                      {filePath}
                    </button>
                  </li>
                ))
              )}
            </ul>
          </aside>
        )}

        <AnimatePresence>
          {showOverview && conversation && (
            <OverviewPanel
              conversationId={conversationId}
              client={client}
              liveEvents={activity.events}
              onClose={() => navigate(conversationPath)}
            />
          )}
        </AnimatePresence>
      </div>

      {previewReference && (() => {
        const latestPatchEvent = [...activity.events]
          .reverse()
          .find((event) => event.path === previewReference.path && event.structuredPatch && event.structuredPatch.length > 0)
        return (
          <WorkspaceFilePreview
            reference={previewReference}
            client={client}
            onClose={closePreview}
            structuredPatch={latestPatchEvent?.structuredPatch}
            addedLines={latestPatchEvent?.addedLines}
            removedLines={latestPatchEvent?.removedLines}
          />
        )
      })()}

      {!loadFailure && <footer ref={composerFootRef} className="chat__foot" data-testid="chat-composer" data-at-bottom={atBottom || running || stopping} aria-hidden={liveVoiceOpen || undefined}>
        {activity.connection === 'degraded' && (
          <p className="chat__connection" role="status">Atualizações em tempo real indisponíveis; tentando reconectar.</p>
        )}
        <CodePermissionDock
          requests={pendingToolPermissions}
          onResolve={(requestId, decision) => { void handleResolveDockPermission(requestId, decision) }}
        />
        <ConversationGrantsBar
          grants={conversationGrants}
          onRevoke={handleRevokeConversationGrant}
        />
        {commandNotice && <p className="chat__command-notice" role="status">{commandNotice}</p>}
        <GoalBanner client={client} conversationId={conversationId} refreshKey={goalRefreshKey} />
        <ClaudeCliOutdatedBanner client={client} provider={effectiveChatProvider} />
        <BtwCard
          state={btw.state}
          conversationId={conversationId}
          client={client}
          onStop={btw.stop}
          onRetry={btw.retry}
          onDismiss={btw.dismiss}
          onToggleMinimized={btw.toggleMinimized}
          onToggleExpanded={btw.toggleExpanded}
          onInsertIntoComposer={insertBtwIntoComposer}
          onContinueInFork={continueBtwInFork}
          onPreview={setPreviewReference}
        />
        <QueuePanel
          items={visibleQueue}
          busy={queueBusy}
          onRemove={(queueId) => { void removeQueued(client, conversationId, queueId).then(refreshQueue).catch(() => setError('Não foi possível tirar da fila.')) }}
          onSendNow={(item) => { void sendNow(item.content, item.queueId, item.attachments) }}
          onEdit={(item) => {
            setQueue((current) => current.filter((q) => q.queueId !== item.queueId))
            setMessage(item.content)
            void removeQueued(client, conversationId, item.queueId).then(refreshQueue).catch(() => {
              void refreshQueue()
              setError('Não foi possível editar item da fila.')
            })
          }}
        />
        {conversation && !liveVoiceOpen && (
          <ChatLiveStatusBar
            conversationId={conversationId}
            conversation={conversation}
            activeTurn={activeTurn}
            running={running}
            stopping={stopping}
            waitingUser={openQuestionTurnIds.size > 0 || liveTurnAwaitingAnswer}
            pendingApprovalCount={pendingToolPermissions.length}
            mode={mainStatusMode}
            events={activity.events}
            connection={activity.connection}
            detail={mainStatusDetail}
            subagentDisplayMode={subagentDisplayMode}
            stalledSubagentCount={effectiveStalledSubagents}
            failedSubagentCount={effectiveFailedSubagents}
            hasActiveBackgroundWait={activeSubagentModeStatus.hasActiveWait}
            onReleaseToBackground={handleReleaseToBackground}
            releasingToBackground={subagentModeLoading}
            onOpenAgentMap={() => setAgentMapOpenSignal((value) => value + 1)}
          />
        )}
        <Composer
          client={client}
          value={message}
          onChange={setMessage}
          onSubmit={() => void submit()}
          onSend={(nextText) => void submit(nextText)}
          onOpenVoiceSettings={() => setLiveVoiceSettingsOpen(true)}
          onStop={() => void stop()}
          running={running}
          disabled={stopping}
          settings={panelModelPicker}
          error={error}
          hint={stopping ? 'parando…' : undefined}
          pulseFriendly={isPulseConversation}
          placeholder={
            placeholderProp
              ?? (isPulseConversation
                ? t('pulse.chat.inputPlaceholder', { name: pulseDisplayName || t('pulse.aria.defaultName') })
                : conversationMode === 'code' && messages.length > 0
                  ? 'Peça um ajuste...'
                  : 'Continue a conversa…')
          }
          attachments={attachments}
          onAttach={onAttach}
          onRemoveAttachment={onRemoveAttachment}
          focusSignal={composerFocusSignal}
          btwOpen={btw.isOpen}
          onDismissBtw={btw.dismiss}
          onTriggerBtw={triggerBtwComposer}
          canSend={attachmentsReady && !stopping}
          notice={notice}
          commands={pluginCommands}
          skills={skills}
          builtinCommands={chatCommands.offered}
          catalogCommands={catalogCommands}
          onOpenModelPicker={() => setModelPickerSignal((value) => value + 1)}
          onRunCommand={(text) => void submit(text)}
          onQueue={() => void queueMessage()}
          onSendNow={() => void sendNow(message)}
          onOpenRewind={() => void openRewind()}
          codeMode={conversationMode}
          conversationMode={conversationMode}
          isLiveVoiceActive={liveVoiceOpen}
          onToggleLiveVoice={() => setLiveVoiceOpen((v) => !v)}
          hideCodeModeToggle={true}
          codePermissionMode={codePermissionMode}
          onCodePermissionModeChange={changeCodePermissionMode}
          todos={todosHidden ? [] : activity.todos}
          history={sentHistory}
          onSearchWorkspaceFiles={searchWorkspaceFiles}
          mentionAgents={mentionAgents}
          worktreeIsolated={worktreeIsolated}
          onWorktreeIsolatedChange={toggleWorktreeIsolation}
          worktreeBranch={worktreeBranch}
          effortControl={
            isPulseStandardMode
              ? undefined
              : {
                  supportedEfforts: composerModel?.supported_efforts ?? [],
                  defaultEffort: composerModel?.default_effort ?? null,
                  value: effortSelection.selectedEffort,
                  onChange: (next) => { void effortSelection.selectEffort(next) },
                  boost: effortSelection.boostNextTurn,
                  onToggleBoost: theme.showEffortBoost ? effortSelection.toggleBoost : undefined,
                  disabled: stopping,
                  running,
                }
          }
          agentMapControl={
            isPulseStandardMode || !conversationId
              ? undefined
              : {
                  client,
                  conversationId,
                  conversationTitle: conversation?.title,
                  mainModelId: composerModel?.model_id ?? conversation?.model_id ?? null,
                  mainProvider: composerModel?.provider ?? conversation?.provider ?? null,
                  contextUsage: conversation?.context_usage ?? null,
                  running,
                  todos: todosHidden ? [] : activity.todos,
                  liveEvents: activity.events,
                  openSignal: agentMapOpenSignal,
                  externalOpenAgentId: inspectAgentId,
                  onExternalOpenHandled: handleExternalOpenHandled,
                  subagentDisplayMode,
                  onToggleSubagentDisplayMode: handleToggleSubagentDisplayMode,
                }
          }
          subagentModeControl={
            isPulseStandardMode || !conversationId
              ? undefined
              : {
                  mode: subagentDisplayMode,
                  loading: subagentModeLoading,
                  runningSubagents: effectiveRunningSubagents,
                  stalledSubagents: effectiveStalledSubagents,
                  onToggle: handleToggleSubagentDisplayMode,
                }
          }
          cliAccountControl={
            isPulseStandardMode || !cliAccounts.visible
              ? undefined
              : {
                  overview: cliAccounts.overview,
                  conversationId,
                  busy: cliAccounts.busy,
                  error: cliAccounts.error,
                  onSelectMode: cliAccounts.selectMode,
                  onSetPrimary: cliAccounts.setPrimary,
                  onTestAccount: cliAccounts.testAccount,
                  onRefreshQuotas: cliAccounts.refreshQuotas,
                  onOpenSettings: () =>
                    navigate('/settings/ai-models#providers', {
                      state: { focusProvider: 'google-antigravity' },
                    }),
                }
          }
          quotaControl={
            isPulseStandardMode
              ? undefined
              : {
                  provider: subscriptionQuota.provider,
                  subscriptions: subscriptionQuota.subscriptions,
                  displayEnabled: subscriptionQuota.displayEnabled,
                  loading: subscriptionQuota.loading,
                  onRefresh: subscriptionQuota.refresh,
                }
          }
          sessionContext={
            isPulseStandardMode
              ? undefined
              : {
                  mode: conversationMode,
                  permissionMode: codePermissionMode,
                  onPermissionModeChange: changeCodePermissionMode,
                  worktreeIsolated,
                  onWorktreeIsolatedChange: toggleWorktreeIsolation,
                  worktreeBranch,
                  workspaceState: conversation?.workspace ?? MANAGED_WORKSPACE,
                  onInspectWorkspace: (path) => inspectWorkspaceFolder(client, conversationId, path),
                  onAttachWorkspace: (path, acknowledged) => attachWorkspaceFolder(client, conversationId, path, acknowledged),
                  onDetachWorkspace: () => detachWorkspaceFolder(client, conversationId),
                  onWorkspaceChange: (next) => setConversation((current) => (current ? { ...current, workspace: next } : current)),
                  client,
                  activeProjectId: activeConvProjectId,
                  activeProjectName: activeConvProjectName,
                }
          }
        />
        <StatusLineBar client={client} conversationId={conversationId} refreshKey={`${running ? 'running' : 'idle'}:${conversation?.turns.length ?? 0}`} />
      </footer>}
      {!loadFailure && showWorkbench && (
        <>
          <PaneSplitter
            value={chatPaneWidth}
            min={chatPaneMinWidth}
            max={chatPaneMaxWidth}
            onChange={previewChatPaneWidth}
            onCommit={commitChatPaneWidth}
            onReset={resetChatPaneWidth}
            onResizingChange={setChatPaneResizing}
          />
          <CodeWorkbenchPanel
            files={codeWorkbenchFiles}
            terminalEntries={codeWorkbenchTerminalEntries}
            activeTab={showBrowserOnlyWorkbench ? 'browser' : workbenchTab}
            onTabChange={setWorkbenchTab}
            allowedTabs={showBrowserOnlyWorkbench ? ['browser'] : undefined}
            browserHumanHandoffEnabled={browserHumanHandoffEnabled}
            initialPreviewUrl={detectedPreviewUrl}
            preview={workbenchPreview ?? null}
            conversationId={conversationId}
            onStartPreview={(options) => startConversationPreview(client, conversationId, options)}
            fileChangeToken={workbenchFileChangeToken}
            rootName={conversation?.workspace?.folderName ?? conversation?.workspace?.path?.split(/[\\/]/).filter(Boolean).pop() ?? null}
            running={running}
            selectedFilePath={selectedWorkbenchFile}
            onSelectFile={setSelectedWorkbenchFile}
            onClose={() => {
              if (showBrowserOnlyWorkbench) {
                setBrowserHandoffOpenedForKey(null)
              } else {
                setWorkbenchOpen(false)
              }
            }}
          />
        </>
      )}
      {oversizedInput && (
        <div className="input-limit-dialog__backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget && !sendingOversizedInput) setOversizedInput(null) }}>
          <section className="input-limit-dialog" role="dialog" aria-modal="true" aria-labelledby="input-limit-title">
            <span className="eyebrow">INPUT LIMIT</span>
            <h2 id="input-limit-title">Seu input é muito extenso</h2>
            <p>Reduza a mensagem para até {MAX_MESSAGE_CHARACTERS.toLocaleString('pt-BR')} caracteres ou envie o conteúdo completo como um arquivo .txt.</p>
            <div className="input-limit-dialog__actions">
              <button type="button" className="ghost-button" disabled={sendingOversizedInput} onClick={() => setOversizedInput(null)}>Voltar e reduzir</button>
              <button type="button" className="button button--primary" disabled={sendingOversizedInput} onClick={() => void sendOversizedInputAsFile()}>{sendingOversizedInput ? 'Enviando arquivo…' : 'Enviar mesmo assim como arquivo .txt'}</button>
            </div>
          </section>
        </div>
      )}
      <PulseStudioDrawer
        isOpen={pulseStudioOpen}
        client={client}
        pulse={resolvedStudioPulse}
        onClose={() => setPulseStudioOpen(false)}
        onPulseUpdated={(updated) => {
          setActivePulse(updated)
          if (updated.display_name) {
            setConversation((current) =>
              current && isPulseOrFriendMode(current.mode)
                ? { ...current, title: updated.display_name }
                : current,
            )
          }
        }}
        onPulseDeleted={(deletedId) => {
          removePulseLocal(deletedId)
          setPulseStudioOpen(false)
          navigate('/pulse')
        }}
        onSelectPulse={(nextPulseId) => {
          setPulseStudioOpen(false)
          navigate(`/pulse/${encodeURIComponent(nextPulseId)}`)
        }}
        onStartVoice={() => {
          setPulseStudioOpen(false)
          setLiveVoiceOpen(true)
        }}
      />
      <LiveVoiceStage
        isOpen={liveVoiceOpen}
        conversationId={conversationId}
        client={client}
        companionName={isPulseConversation ? pulseDisplayName : 'Orin'}
        userNickname={pulseUserNickname}
        orbThemeId={isPulseConversation ? friendPersona?.orb_theme ?? 'aurora' : 'aurora'}
        mascotFamily={pulseMascotFamily}
        mascotPreset={pulseMascotPreset}
        mascotConfig={activePulse?.mascot_config}
        avatarLayoutId={liveVoiceOpen ? pulseAvatarLayoutId(activePulse?.pulse_id) : undefined}
        responseLanguage={pulseResponseLanguage}
        assistantSpeech={assistantSpeech}
        assistantBusy={running}
        workingStatusText={liveWorkingStatus}
        transcriptItems={liveVoiceTranscriptItems}
        todos={(running || Boolean(latestDelegatedCodeSession)) && !todosHidden ? activity.todos : []}
        delegatedCodeSession={latestDelegatedCodeSession}
        onOpenCodeSession={(codeConvId) => {
          setLiveVoiceOpen(false)
          if (codeConvId) navigate(`/chats/${encodeURIComponent(codeConvId)}`)
          else if (activeConvProjectId) navigate(`/projects/${encodeURIComponent(activeConvProjectId)}/new?mode=code`)
          else navigate('/?mode=code')
        }}
        onUserSpeechUtterance={(spokenPrompt) => {
          if (running || stopping) {
            void stop().finally(() => {
              void submit(spokenPrompt, true, true)
            })
            return
          }
          void submit(spokenPrompt, false, true)
        }}
        onOpenPersonalize={isPulseConversation ? () => setPulseStudioOpen(true) : undefined}
        onClose={() => setLiveVoiceOpen(false)}
      />
      <LiveVoiceQuickSettings
        isOpen={liveVoiceSettingsOpen}
        client={client}
        companionName={isPulseConversation ? pulseDisplayName : 'Orin'}
        onClose={() => setLiveVoiceSettingsOpen(false)}
      />
    </ContainerTag>
    </PipelineProjectionContext.Provider>
  )
}

const MAX_SPOKEN_SUMMARY_CHARS = 2400

/** Clean speakable text without markdown/code blocks, up to a generous safety ceiling. */
export function spokenSummaryOf(content: string): string {
  const plain = content
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/^\s*\|.*\|\s*$/gm, ' ')
    .replace(/<\/?speak>/gi, ' ')
    .replace(/\[(?:hmm|pausa|riso[^\]]*|suspiro|risos?)\]/gi, ' ')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/https?:\/\/\S+/g, ' ')
    .replace(/`([^`]+)`/g, '$1')
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/^\s*[-*•+]\s+/gm, '')
    .replace(/[*_~>|#]+/g, '')
    .replace(/\s+/g, ' ')
    .trim()
  if (plain.length <= MAX_SPOKEN_SUMMARY_CHARS) return plain
  const cut = plain.slice(0, MAX_SPOKEN_SUMMARY_CHARS)
  const lastStop = Math.max(cut.lastIndexOf('. '), cut.lastIndexOf('! '), cut.lastIndexOf('? '))
  return lastStop > 240 ? cut.slice(0, lastStop + 1) : `${cut.trimEnd()}…`
}

function foldPtBrTtsNormalizations(raw: string): string {
  return raw
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/\b(\d+)\s+horas?\s+e\s+(\d+)\s+minutos?\b/g, '$1h$2')
    .replace(/\b(\d+)\s+horas?\b/g, '$1h')
    .replace(/r\$\s*(\d+(?:[.,]\d+)?)/g, '$1')
    .replace(/\b(\d+(?:[.,]\d+)?)\s+reais\b/g, '$1')
    .replace(/(\d+)\s*%/g, '$1')
    .replace(/\b(\d+)\s+por\s+cento\b/g, '$1')
    .replace(/\ba\s+p\s+i\b/g, 'api')
    .replace(/\bu\s+r\s+l\b/g, 'url')
    .replace(/\bs\s+q\s+l\b/g, 'sql')
    .replace(/\bc\s+p\s+u\b/g, 'cpu')
    .replace(/\bg\s+p\s+u\b/g, 'gpu')
    .replace(/\bt\s+t\s+s\b/g, 'tts')
    .replace(/\bs\s+t\s+t\b/g, 'stt')
    .replace(/\bl\s+l\s+m\b/g, 'llm')
    .replace(/[^\p{L}\p{N}\s]/gu, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

function extractUnspokenRemainder(fullSummary: string, spokenSoFar: string): string {
  if (!fullSummary || !spokenSoFar) return ''
  const trimmedSpoken = spokenSoFar.trim()
  const trimmedFull = fullSummary.trim()
  if (!trimmedSpoken) return ''

  const normFull = foldPtBrTtsNormalizations(trimmedFull)
  const normSpoken = foldPtBrTtsNormalizations(trimmedSpoken)
  if (!normFull || !normSpoken || normSpoken === normFull || normFull.endsWith(normSpoken)) return ''

  const spokenWords = normSpoken.split(/\s+/).filter(Boolean)
  const fullWords = normFull.split(/\s+/).filter(Boolean)
  if (spokenWords.length >= fullWords.length) return ''

  // If the last 3+ words of spokenSoFar already appear near the end (within the last 15% or 40 chars) of fullSummary,
  // spokenSoFar already reached the end of the message — zero remainder.
  if (spokenWords.length >= 3) {
    const lastThree = spokenWords.slice(-3).join(' ')
    const lastIdx = normFull.lastIndexOf(lastThree)
    if (lastIdx !== -1) {
      const matchEnd = lastIdx + lastThree.length
      const remainingChars = normFull.length - matchEnd
      const nearEndLimit = Math.min(40, Math.ceil(normFull.length * 0.15))
      if (remainingChars <= nearEndLimit) return ''
    }
  }

  const endsWithColon = trimmedSpoken.endsWith(':')
  const coversLessThan55Pct = normSpoken.length < normFull.length * 0.55 || trimmedSpoken.length < trimmedFull.length * 0.55
  if (!endsWithColon && !coversLessThan55Pct) return ''

  const cleanSlice = (rawRemainder: string) => {
    const cleaned = rawRemainder.replace(/^[\s:;,.–—-]+/, '').trim()
    return cleaned.length >= 8 ? cleaned : ''
  }

  const lowerFull = trimmedFull.toLowerCase()
  const lowerSpoken = trimmedSpoken.toLowerCase()
  const directIdx = lowerFull.indexOf(lowerSpoken)
  if (directIdx !== -1 && directIdx + trimmedSpoken.length < trimmedFull.length) {
    return cleanSlice(trimmedFull.slice(directIdx + trimmedSpoken.length))
  }

  // Fallback 1: match the tail of spokenSoFar in case minor punctuation differed earlier in the intro.
  const tailProbe = lowerSpoken.slice(-Math.min(36, lowerSpoken.length))
  if (tailProbe.length >= 12) {
    const tailIdx = lowerFull.indexOf(tailProbe)
    if (tailIdx !== -1 && tailIdx + tailProbe.length < trimmedFull.length) {
      return cleanSlice(trimmedFull.slice(tailIdx + tailProbe.length))
    }
  }

  // Fallback 2: word-by-word prefix alignment across punctuation/formatting/TTS-normalization differences.
  const normWord = (w: string) => {
    if (/^r\$$/i.test(w.replace(/[^\p{L}\p{N}$]/gu, ''))) return ''
    return w.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/[^\p{L}\p{N}]/gu, '')
  }
  const fullTokens = [...trimmedFull.matchAll(/\S+/g)]
  if (spokenWords.length >= 3 && fullTokens.length > spokenWords.length) {
    let sIdx = 0
    let lastMatchedEndOffset = -1
    for (const token of fullTokens) {
      const nw = normWord(token[0])
      if (!nw) continue
      if (nw === spokenWords[sIdx]) {
        sIdx += 1
        lastMatchedEndOffset = (token.index ?? 0) + token[0].length
        if (sIdx === spokenWords.length) break
      } else if (sIdx + 1 < spokenWords.length && nw === spokenWords[sIdx + 1]) {
        sIdx += 2
        lastMatchedEndOffset = (token.index ?? 0) + token[0].length
        if (sIdx >= spokenWords.length) break
      }
    }
    if (sIdx >= Math.ceil(spokenWords.length * 0.75) && lastMatchedEndOffset > 0 && lastMatchedEndOffset < trimmedFull.length) {
      return cleanSlice(trimmedFull.slice(lastMatchedEndOffset))
    }
  }
  return ''
}

export function buildAssistantSpeech(
  events: ReadonlyArray<Pick<ConversationActivityEvent, 'eventId' | 'type' | 'speakText' | 'turnId' | 'parentAgentId'> & { cleanText?: string; messageId?: string }>,
  messages: ReadonlyArray<Pick<ConversationMessage, 'message_id' | 'role' | 'content' | 'status' | 'turn_id'>>,
): Array<{ id: string; text: string; turnId?: string; messageId?: string }> {
  const items: Array<{ id: string; text: string; turnId?: string; messageId?: string }> = []
  const turnsWithSpeech = new Set<string>()
  const spokenTextByTurn = new Map<string, string>()
  const cleanTextByTurn = new Map<string, string>()
  const turnToMessageId = new Map<string, string>()
  for (const msg of messages) {
    if (msg.role === 'assistant' && msg.turn_id && msg.message_id) {
      turnToMessageId.set(msg.turn_id, msg.message_id)
    }
  }
  for (const event of events) {
    if (event.type !== 'speak.chunk_ready' || !event.speakText || event.parentAgentId) continue
    const cleanChunk = (event.cleanText ?? event.speakText).trim()
    const spokenChunk = event.speakText.trim()
    if (event.turnId) {
      turnsWithSpeech.add(event.turnId)
      const prevSpoken = spokenTextByTurn.get(event.turnId) ?? ''
      spokenTextByTurn.set(event.turnId, prevSpoken ? `${prevSpoken} ${spokenChunk}` : spokenChunk)
      const prevClean = cleanTextByTurn.get(event.turnId) ?? ''
      cleanTextByTurn.set(event.turnId, prevClean ? `${prevClean} ${cleanChunk}` : cleanChunk)
    }
    const resolvedMsgId = event.messageId ?? (event.turnId ? turnToMessageId.get(event.turnId) : undefined)
    items.push({
      id: `speak:${event.eventId}`,
      text: event.speakText,
      ...(event.turnId ? { turnId: event.turnId } : {}),
      ...(resolvedMsgId ? { messageId: resolvedMsgId } : {}),
    })
  }
  const lastCompletedAssistant = [...messages]
    .reverse()
    .find((item) => item.role === 'assistant' && item.status === 'completed' && Boolean(item.content.trim()))
  if (lastCompletedAssistant) {
    const fullSummary = spokenSummaryOf(lastCompletedAssistant.content)
    if (fullSummary) {
      const turnId = lastCompletedAssistant.turn_id ?? undefined
      const messageId = lastCompletedAssistant.message_id
      if (turnId && turnsWithSpeech.has(turnId)) {
        const cleanSpokenSoFar = spokenSummaryOf(cleanTextByTurn.get(turnId) ?? '')
        const ttsSpokenSoFar = spokenSummaryOf(spokenTextByTurn.get(turnId) ?? '')
        const remainderFromClean = extractUnspokenRemainder(fullSummary, cleanSpokenSoFar)
        const remainderFromTts = cleanSpokenSoFar === ttsSpokenSoFar
          ? remainderFromClean
          : extractUnspokenRemainder(fullSummary, ttsSpokenSoFar)
        const remainder = remainderFromClean && remainderFromTts ? remainderFromClean : ''
        if (remainder) {
          items.push({
            id: `message-rem:${messageId}`,
            text: remainder,
            turnId,
            messageId,
          })
        }
      } else {
        items.push({
          id: `message:${messageId}`,
          text: fullSummary,
          ...(turnId ? { turnId } : {}),
          messageId,
        })
      }
    }
  }
  return items
}


export type { ConversationActivityEvent }
