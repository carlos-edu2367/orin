import { motion, useReducedMotion } from 'motion/react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { readBrowserSessionBootstrap, type BrowserSessionBootstrap } from '../api/browserSession'
import { ApiClient, createBrowserApiClient } from '../api/client'
import {
  getCodeModeSettings, normalizeCodePermissionMode, permissionModeToAutonomy, setCodeModeSettings,
  type CodePermissionMode,
} from '../api/codeMode'
import { createConversation, type ConversationMode } from '../api/conversations'
import { listProjectSidebar } from '../api/projects'
import { ApiError, isAuthenticationError, isCsrfAuthorizationError } from '../api/errors'
import { listPluginCommands, type PluginCommand } from '../api/plugins'
import {
  AUTO_MODEL_ID,
  AUTO_PROVIDER,
  listProviderModels,
  type ProviderModel,
  type SelectionProvider,
} from '../api/providers'
import { getSharedPoolStatus } from '../api/sharedPool'
import { useProviderNames } from '../features/providers/useProviderNames'
import { deleteUpload, uploadFile } from '../api/uploads'
import { listSkills, type SkillSummary } from '../api/skills'
import { AmbientField } from '../components/three/AmbientField'
import { CommandPalette } from '../components/CommandPalette'
import { ModelPicker } from '../components/ModelPicker'
import { OrinMascot } from '../components/OrinMascot'
import { OrinActivityCenter } from '../components/OrinActivityCenter'
import { useInsideWorkspaceShell, useWorkspaceShellSlots } from './WorkspaceShellContext'
import { parseSlash } from '../features/commands/builtins'
import { Composer } from '../features/conversations/Composer'
import { useComposerAttachments } from '../features/conversations/useComposerAttachments'
import { newSessionDraftKey, useComposerDraft } from '../features/conversations/useComposerDraft'
import { useEffortSelection } from '../features/conversations/useEffortSelection'
import { useCliAccounts } from '../features/conversations/useCliAccounts'
import { useSubscriptionQuota } from '../features/conversations/useSubscriptionQuota'
import { inspectNewWorkspaceFolder, type WorkspaceState } from '../api/workspace'
import { WorkspaceNavigation, type WorkspaceNavigationConversationSummary } from '../features/projects/WorkspaceNavigation'
import { usePulseLive } from '../features/pulse/PulseLiveContext'
import { openPulseConversation } from '../features/pulse/pulseNavigation'
import { composeGoalFirstMessage, extractTrailingGoal, goalErrorText, pipelineCommandHandlers } from '../features/pipelines/pipelineCommands'
import { PinnedSessionTabs } from '../features/sessions/PinnedSessionTabs'
import { notifyConversationsUpdated, updateSessionState } from '../features/sessions/sessionStore'
import { PreferencesModal } from '../features/settings/PreferencesModal'
import { useTheme } from './ThemeContext'

// Brand identity (<Brand />) is hosted inside WorkspaceNavigation header.

type HomeProps = {
  client?: ApiClient
  bootstrap?: BrowserSessionBootstrap
}

const PROVIDER_STORAGE_KEY = 'agentos.provider'
const MODEL_STORAGE_KEY = 'agentos.model'
const USER_NAME_STORAGE_KEY = 'orin.user.displayName'
const ACTIVE_CONVERSATION_STATES = new Set(['queued', 'starting', 'running', 'streaming', 'cancelling'])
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

export function formatHomeGreeting(hour?: number, rawName?: string | null): string {
  const resolvedHour = hour === undefined ? new Date().getHours() : hour
  let salutation = 'Boa noite'
  if (
    typeof resolvedHour === 'number' &&
    Number.isFinite(resolvedHour) &&
    resolvedHour >= 0 &&
    resolvedHour <= 23
  ) {
    const normalizedHour = Math.floor(resolvedHour)
    if (normalizedHour >= 5 && normalizedHour <= 11) {
      salutation = 'Bom dia'
    } else if (normalizedHour >= 12 && normalizedHour <= 17) {
      salutation = 'Boa tarde'
    }
  }

  const sourceName =
    rawName === undefined ? readStored(USER_NAME_STORAGE_KEY, '') : (rawName ?? '')
  const cleaned = String(sourceName)
    .replace(/[\r\n\t]+/g, ' ')
    .trim()
    .slice(0, 60)
    .trim()
  if (cleaned.length === 0) {
    return `${salutation}.`
  }
  return `${salutation}, ${cleaned}.`
}

/**
 * The opening screen: one input, contextual quick chips, and an optional ambient field behind it.
 */
export function Home({ client, bootstrap }: HomeProps) {
  const { projectId } = useParams()
  const [searchParams, setSearchParams] = useSearchParams()
  const navigate = useNavigate()
  const osReduced = useReducedMotion()
  const { ambient, reduceMotion, showEffortBoost } = useTheme()
  const reduced = Boolean(osReduced || reduceMotion)
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const session = bootstrap ?? (typeof document === 'undefined' ? { status: 'missing_csrf' as const } : readBrowserSessionBootstrap(document))

  const requestedModeParam = searchParams.get('mode')
  const requestedPromptParam = searchParams.get('prompt')
  const [message, setMessage] = useState(() => requestedPromptParam ?? '')
  // The half-written prompt survives a trip to another session and back (and an app restart).
  // One draft per project scope: switching Chat/Code keeps the text, as it always did.
  const { clearDraft } = useComposerDraft(newSessionDraftKey(projectId), message, setMessage, {
    skipRestore: requestedPromptParam !== null,
  })
  const [codeMode, setCodeMode] = useState<ConversationMode>(() => (requestedModeParam === 'code' ? 'code' : 'chat'))
  const [serverPermissionMode, setServerPermissionMode] = useState<CodePermissionMode>('ask_permissions')
  const [codePermissionMode, setCodePermissionMode] = useState<CodePermissionMode>('ask_permissions')
  const userChangedPermissionRef = useRef(false)
  const [codeSystemNotifications, setCodeSystemNotifications] = useState(false)
  const [codeMonitoringEnabled, setCodeMonitoringEnabled] = useState(true)
  const [codeNotifyPermissions, setCodeNotifyPermissions] = useState(true)
  const [codeNotifyCompletion, setCodeNotifyCompletion] = useState(true)
  const [codeNotificationSound, setCodeNotificationSound] = useState(true)
  const { attachments, onAttach, onRemoveAttachment, canSend: attachmentsReady, readyUploadIds, reset: resetAttachments } = useComposerAttachments(
    apiClient,
    newSessionDraftKey(projectId),
  )
  const [provider, setProvider] = useState<SelectionProvider>(() => readStored(PROVIDER_STORAGE_KEY, 'openrouter') as SelectionProvider)
  const [models, setModels] = useState<ProviderModel[]>([])
  const [modelId, setModelId] = useState(() => (readStored(PROVIDER_STORAGE_KEY, '') === AUTO_PROVIDER ? AUTO_MODEL_ID : ''))
  const [loadingModels, setLoadingModels] = useState(() => readStored(PROVIDER_STORAGE_KEY, '') !== AUTO_PROVIDER)
  const [catalogFailed, setCatalogFailed] = useState(false)
  const [sharedPoolReady, setSharedPoolReady] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [focusSignal, setFocusSignal] = useState(0)
  const [projectName, setProjectName] = useState<string | null>(null)
  const [workspacePath, setWorkspacePath] = useState<string | null>(null)
  const [workspaceAcknowledgedRisk, setWorkspaceAcknowledgedRisk] = useState(false)
  const [chats, setChats] = useState<WorkspaceNavigationConversationSummary[]>([])
  const [pluginCommands, setPluginCommands] = useState<PluginCommand[]>([])
  const [skills, setSkills] = useState<SkillSummary[]>([])
  const [preferencesOpen, setPreferencesOpen] = useState(false)
  const [celebrating, setCelebrating] = useState(false)
  const celebrationTimerRef = useRef<number | null>(null)
  const activeProjectName = projectId ? projectName : null
  const greeting = formatHomeGreeting()
  const activeTaskCount = useMemo(
    () => chats.filter((chat) => ACTIVE_CONVERSATION_STATES.has(chat.state)).length,
    [chats],
  )

  const triggerCelebration = useCallback(() => {
    setCelebrating(true)
    if (celebrationTimerRef.current !== null) {
      window.clearTimeout(celebrationTimerRef.current)
    }
    celebrationTimerRef.current = window.setTimeout(() => {
      celebrationTimerRef.current = null
      setCelebrating(false)
    }, 950)
  }, [])

  useEffect(() => {
    return () => {
      if (celebrationTimerRef.current !== null) {
        window.clearTimeout(celebrationTimerRef.current)
      }
    }
  }, [])

  const [previousRequestedModeParam, setPreviousRequestedModeParam] = useState(requestedModeParam)
  if (requestedModeParam !== previousRequestedModeParam) {
    setPreviousRequestedModeParam(requestedModeParam)
    if (requestedModeParam === 'code') {
      setCodeMode('code')
    } else if (requestedModeParam === 'chat') {
      setCodeMode('chat')
    }
  }

  const [previousRequestedPromptParam, setPreviousRequestedPromptParam] = useState(requestedPromptParam)
  if (requestedPromptParam !== previousRequestedPromptParam) {
    setPreviousRequestedPromptParam(requestedPromptParam)
    if (requestedPromptParam !== null) {
      setMessage(requestedPromptParam)
    }
  }

  const selectMode = useCallback((nextMode: ConversationMode) => {
    setCodeMode(nextMode)
    if (!userChangedPermissionRef.current) {
      setCodePermissionMode(nextMode === 'code' ? serverPermissionMode : 'ask_permissions')
    }
    setSearchParams({ mode: nextMode }, { replace: true })
  }, [serverPermissionMode, setSearchParams])

  useEffect(() => {
    if (!projectId) return
    let active = true
    void listProjectSidebar(apiClient).then((sidebar) => {
      if (active) setProjectName(sidebar.items.find((item) => item.project_id === projectId)?.name ?? null)
    }).catch(() => { if (active) setProjectName(null) })
    return () => { active = false }
  }, [apiClient, projectId])

  useEffect(() => {
    if (provider === AUTO_PROVIDER) return
    const controller = new AbortController()
    listProviderModels(apiClient, provider, controller.signal)
      .then((items) => {
        if (controller.signal.aborted) return
        const textItems = items.filter((item) => item.output_modalities.length === 0 || item.output_modalities.includes('text'))
        setModels(textItems)
        const remembered = readStored(MODEL_STORAGE_KEY, '')
        const preferred = textItems.find((item) => item.model_id === remembered)
          ?? textItems.find((item) => item.is_favorite)
          ?? textItems[0]
        setModelId(preferred?.model_id ?? '')
      })
      .catch(() => { if (!controller.signal.aborted) { setModels([]); setCatalogFailed(true) } })
      .finally(() => { if (!controller.signal.aborted) setLoadingModels(false) })
    return () => controller.abort()
  }, [apiClient, provider])

  useEffect(() => {
    const controller = new AbortController()
    Promise.allSettled([
      listPluginCommands(apiClient, controller.signal),
      listSkills(apiClient, { limit: 100 }, controller.signal),
      getCodeModeSettings(apiClient, controller.signal),
      getSharedPoolStatus(apiClient, controller.signal),
    ]).then(([commands, availableSkills, codeSettings, poolStatus]) => {
      if (controller.signal.aborted) return
      setPluginCommands(commands.status === 'fulfilled' ? commands.value : [])
      setSkills(availableSkills.status === 'fulfilled' ? availableSkills.value.items : [])
      if (poolStatus.status === 'fulfilled') {
        const isReady = poolStatus.value.ready
        setSharedPoolReady(isReady)
        if (isReady && !readStored(PROVIDER_STORAGE_KEY, '')) {
          setProvider(AUTO_PROVIDER)
          setModelId(AUTO_MODEL_ID)
          setModels([])
          setLoadingModels(false)
          setCatalogFailed(false)
        }
      }
      if (codeSettings.status === 'fulfilled') {
        const resolved = normalizeCodePermissionMode(codeSettings.value.autonomy)
        setServerPermissionMode(resolved)
        if (!userChangedPermissionRef.current) {
          setCodePermissionMode(resolved)
        }
        setCodeSystemNotifications(codeSettings.value.system_notifications)
        setCodeMonitoringEnabled(codeSettings.value.monitoring_enabled)
        setCodeNotifyPermissions(codeSettings.value.notify_permissions !== false)
        setCodeNotifyCompletion(codeSettings.value.notify_completion !== false)
        setCodeNotificationSound(codeSettings.value.notification_sound !== false)
      }
    })
    return () => controller.abort()
  }, [apiClient])

  const changeCodePermissionMode = useCallback((next: CodePermissionMode) => {
    userChangedPermissionRef.current = true
    setCodePermissionMode(next)
    void setCodeModeSettings(apiClient, {
      autonomy: permissionModeToAutonomy(next),
      system_notifications: codeSystemNotifications,
      monitoring_enabled: codeMonitoringEnabled,
      notify_permissions: codeNotifyPermissions,
      notify_completion: codeNotifyCompletion,
      notification_sound: codeNotificationSound,
    }).catch(() => undefined)
  }, [apiClient, codeMonitoringEnabled, codeNotificationSound, codeNotifyCompletion, codeNotifyPermissions, codeSystemNotifications])

  const selectAuto = useCallback(() => {
    setProvider(AUTO_PROVIDER)
    setModels([])
    setModelId(AUTO_MODEL_ID)
    setLoadingModels(false)
    setCatalogFailed(false)
  }, [])

  const changeProvider = useCallback((next: SelectionProvider) => {
    if (next === AUTO_PROVIDER) {
      selectAuto()
      return
    }
    if (next === provider) return
    setProvider(next)
    setModels([])
    setModelId('')
    setLoadingModels(true)
    setCatalogFailed(false)
  }, [provider, selectAuto])

  const sessionReady = session.status !== 'missing_csrf'
  const selectedModel = useMemo(() => models.find((item) => item.model_id === modelId) ?? null, [models, modelId])
  const effortSelection = useEffortSelection({
    client: apiClient,
    provider,
    modelId,
    supportedEfforts: selectedModel?.supported_efforts ?? [],
    defaultEffort: selectedModel?.default_effort ?? null,
  })
  const subscriptionQuota = useSubscriptionQuota({
    client: apiClient,
    provider,
  })
  const cliAccounts = useCliAccounts({
    client: apiClient,
    provider,
    model: modelId,
  })

  /**
   * What the composer sends from the home screen. A plain message creates a conversation; `/goal <objetivo>` creates the
   * conversation and its goal in one action (same model, mode, effort and folder), and the other `/goal` forms
   * (status, clear, resume) answer that they need an open conversation. Nothing else is interpreted here.
   */
  async function submit(override?: string) {
    const text = (override ?? message).trim()
    const readyUploads = readyUploadIds()
    if ((!text && readyUploads.length === 0) || !modelId || submitting || !sessionReady) return
    const slash = parseSlash(text)
    const trailingGoal = !slash ? extractTrailingGoal(text) : null
    if ((slash && slash.name.toLowerCase() === 'goal') || trailingGoal) {
      setError(null)
      await pipelineCommandHandlers({
        client: apiClient,
        navigate,
        notify: (notice) => { setError(notice); setFocusSignal((value) => value + 1) },
        openInfo: () => undefined,
        startGoalConversation: (goal) => createAndOpen(
          trailingGoal ? composeGoalFirstMessage(trailingGoal.promptPrefix, goal.objective) : goal.objective,
          readyUploads,
          goal,
        ),
      }).goal(trailingGoal ? trailingGoal.args : slash!.args)
      return
    }
    await createAndOpen(text, readyUploads, null)
  }

  async function createAndOpen(
    text: string,
    readyUploads: string[],
    goal: { objective: string; maxTokens: number | null } | null,
  ) {
    triggerCelebration()
    setSubmitting(true)
    setError(null)
    const resolvedMode: ConversationMode = codeMode === 'code' ? 'code' : 'chat'
    const resolvedPermissionMode: CodePermissionMode = codePermissionMode || (resolvedMode === 'code' ? serverPermissionMode : 'ask_permissions')
    let autoUploadedId: string | null = null
    try {
      if (resolvedMode === 'code') {
        await setCodeModeSettings(apiClient, {
          autonomy: permissionModeToAutonomy(resolvedPermissionMode),
          system_notifications: codeSystemNotifications,
          monitoring_enabled: codeMonitoringEnabled,
          notify_permissions: codeNotifyPermissions,
          notify_completion: codeNotifyCompletion,
          notification_sound: codeNotificationSound,
        }).catch(() => undefined)
      }
      // With `/goal <objetivo>` the caller passes the objective; with a trailing `/goal` line it passes the full prompt
      // (context + objective). Anything longer than one message goes whole as prompt.txt with a short pointer.
      const firstText = text
      let effectiveMessage = firstText
      let effectiveAttachments = readyUploads
      if (firstText.length > MAX_MESSAGE_CHARACTERS) {
        const uploaded = await uploadFile(
          apiClient,
          new File([firstText], 'prompt.txt', { type: 'text/plain;charset=utf-8' }),
        )
        autoUploadedId = uploaded.upload_id
        effectiveMessage = buildOversizedPromptMessage(firstText)
        effectiveAttachments = [...readyUploads, uploaded.upload_id]
      }
      const effortPayload = effortSelection.payloadFields()
      const receipt = await createConversation(apiClient, {
        message: effectiveMessage,
        provider,
        model_id: modelId,
        project_id: projectId,
        workspace_path: workspacePath,
        workspace_acknowledged_risk: workspaceAcknowledgedRisk,
        attachments: effectiveAttachments,
        code_mode: resolvedMode,
        mode: resolvedMode,
        permission_mode: resolvedPermissionMode,
        ...effortPayload,
        ...(goal ? { goal: { objective: goal.objective, maxTokens: goal.maxTokens } } : {}),
      })
      if (effortPayload.boost) effortSelection.consumeBoost()
      autoUploadedId = null
      writeStored(PROVIDER_STORAGE_KEY, provider)
      writeStored(MODEL_STORAGE_KEY, modelId)
      resetAttachments()
      clearDraft()
      updateSessionState(receipt.conversation_id, receipt.state || 'queued')
      notifyConversationsUpdated()
      navigate(projectId
        ? `/projects/${encodeURIComponent(projectId)}/chats/${encodeURIComponent(receipt.conversation_id)}`
        : `/chats/${encodeURIComponent(receipt.conversation_id)}`)
    } catch (caught) {
      if (autoUploadedId) void deleteUpload(apiClient, autoUploadedId).catch(() => undefined)
      // A refused /goal (its own codes, or a 422 on the request) says why instead of the generic headline.
      const goalRefused = goal !== null && caught instanceof ApiError && (caught.code.startsWith('GOAL_') || caught.status === 422)
      setError(goalRefused ? goalErrorText(caught) : errorHeadline(caught))
      setSubmitting(false)
      setFocusSignal((value) => value + 1)
    }
  }

  function resetDraftForMode(targetMode: ConversationMode) {
    if (projectId) {
      navigate(`/?mode=${targetMode}`)
      return
    }
    selectMode(targetMode)
    setMessage('')
    resetAttachments()
    setWorkspacePath(null)
    setWorkspaceAcknowledgedRisk(false)
    setError(null)
    setFocusSignal((value) => value + 1)
  }

  const inWorkspaceShell = useInsideWorkspaceShell()
  const { primaryPulse } = usePulseLive()
  const startVoiceFromHome = useCallback(() => {
    window.dispatchEvent(new CustomEvent('orin:open-friend-voice'))
    void openPulseConversation(apiClient, navigate, {
      primaryPulseId: primaryPulse?.pulse_id,
      liveVoice: true,
    })
  }, [apiClient, navigate, primaryPulse?.pulse_id])

  const homeBackdrop = useMemo(
    () => (
      <div className="home__backdrop" aria-hidden="true">
        {ambient === 'on' && (
          <>
            <div className="home__glow" />
            <AmbientField active={submitting} />
          </>
        )}
      </div>
    ),
    [ambient, submitting],
  )

  const providerNames = useProviderNames(apiClient)
  const homeHeaderLeft = useMemo(
    () => (
      <>
        <span className="home__topbar-title" data-testid="home-topbar-title">
          Início
        </span>
        <ModelPicker
          variant="unified"
          providers={providerNames}
          provider={provider}
          onProviderChange={changeProvider}
          models={models}
          modelId={modelId}
          onModelChange={setModelId}
          onSelectAuto={selectAuto}
          sharedPoolReady={sharedPoolReady}
          loading={loadingModels}
          failed={catalogFailed}
          disabled={submitting}
        />
      </>
    ),
    [catalogFailed, changeProvider, loadingModels, modelId, models, provider, providerNames, selectAuto, sharedPoolReady, submitting],
  )

  const homeShellSlots = useMemo(
    () =>
      inWorkspaceShell
        ? {
            headerLeft: homeHeaderLeft,
            backdrop: homeBackdrop,
            onNewConversation: () => resetDraftForMode('chat'),
            onNewCodeConversation: () => resetDraftForMode('code'),
            onStartVoice: startVoiceFromHome,
            voiceButtonTestId: 'home-voice-cta',
            celebrating,
          }
        : null,
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [celebrating, homeBackdrop, homeHeaderLeft, inWorkspaceShell, startVoiceFromHome],
  )
  useWorkspaceShellSlots(homeShellSlots)

  return (
    <main className="home">
      {!inWorkspaceShell && homeBackdrop}

      {!inWorkspaceShell && (
        <header className="home__bar canvas-header" data-testid="canvas-header">
          <div className="canvas-header__left">{homeHeaderLeft}</div>
          <div className="canvas-header__center"><PinnedSessionTabs client={apiClient} /></div>
          <div className="canvas-header__right">
            <button
              type="button"
              className="canvas-header__voice-btn"
              data-testid="home-voice-cta"
              onClick={startVoiceFromHome}
            >
              <svg
                className="canvas-header__voice-icon"
                viewBox="0 0 16 16"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.6"
                strokeLinecap="round"
                aria-hidden="true"
              >
                <path d="M3 6.5v3M6.3 4v8M9.7 5.2v5.6M13 6.8v2.4" />
              </svg>
              <span>Conversar por voz</span>
            </button>
            <CommandPalette conversations={chats} />
            <OrinActivityCenter client={apiClient} celebrating={celebrating} />
          </div>
        </header>
      )}

      {!inWorkspaceShell && preferencesOpen && (
        <PreferencesModal
          open={preferencesOpen}
          onClose={() => setPreferencesOpen(false)}
          client={apiClient}
        />
      )}

      {!inWorkspaceShell && (
        <aside className="workspace-navigation">
          <WorkspaceNavigation
            client={apiClient}
            onChatsChange={setChats}
            onNewConversation={() => resetDraftForMode('chat')}
            onNewCodeConversation={() => resetDraftForMode('code')}
            onOpenPreferences={() => setPreferencesOpen(true)}
          />
        </aside>
      )}

      <section className="home__stage" data-testid="home-submit-state" data-submitting={submitting}>
        <div className="home__hero" data-theme-slot="home-hero">
          <div
            className="home__hero-mascot"
            data-testid="home-hero-mascot"
            data-celebrating={celebrating ? 'true' : 'false'}
            onClick={triggerCelebration}
          >
            <OrinMascot
              size={88}
              variant="soft3d"
              animated={!reduced}
              celebrating={celebrating}
              showParticles={true}
              ariaLabel="Mascote Orin 3D"
            />
          </div>
          <motion.p
            className="home__greeting"
            data-testid="home-greeting"
            initial={reduced ? false : { opacity: 0, y: 8 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.4 }}
          >
            {greeting}
          </motion.p>
          <motion.h1
            className="home__subtitle-heading"
            initial={reduced ? false : { opacity: 0, y: 12 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.45, delay: 0.05 }}
          >
            {codeMode === 'code'
              ? (activeProjectName ? `Orin Code · ${activeProjectName}` : 'Qual repositório vamos construir ou evoluir?')
              : (activeProjectName ? 'O que vamos resolver neste projeto?' : 'O que vamos fazer hoje?')}
          </motion.h1>
        </div>

        <motion.div
          className="home__composer"
          initial={reduced ? false : { opacity: 0, y: 18 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.5, delay: 0.14 }}
        >
          <Composer
            client={apiClient}
            value={message}
            onChange={setMessage}
            onSubmit={() => void submit()}
            onSend={(nextText) => void submit(nextText)}
            onOpenVoiceSettings={() => navigate('/settings/voice')}
            disabled={submitting}
            canSend={Boolean(modelId) && sessionReady && attachmentsReady}
            autoFocus
            focusSignal={focusSignal}
            placeholder={
              codeMode === 'code'
                ? 'Descreva a tarefa de engenharia, bug ou feature para implementar no repositório…'
                : 'Peça algo ou continue uma ideia...'
            }
            hint={submitting ? 'Preparando sua execução…' : undefined}
            notice={sessionReady ? null : 'Não foi possível confirmar sua sessão local. Atualize a página antes de enviar.'}
            error={error}
            attachments={attachments}
            onAttach={onAttach}
            onRemoveAttachment={onRemoveAttachment}
            commands={pluginCommands}
            skills={skills}
            codeMode={codeMode}
            onCodeModeChange={(next) => selectMode(next === 'code' ? 'code' : 'chat')}
            codePermissionMode={codePermissionMode}
            onCodePermissionModeChange={changeCodePermissionMode}
            modeSwitch={{
              mode: codeMode === 'code' ? 'code' : 'chat',
              onModeChange: (next) => selectMode(next),
            }}
            effortControl={{
              supportedEfforts: selectedModel?.supported_efforts ?? [],
              defaultEffort: selectedModel?.default_effort ?? null,
              value: effortSelection.selectedEffort,
              onChange: (next) => { void effortSelection.selectEffort(next) },
              boost: effortSelection.boostNextTurn,
              onToggleBoost: showEffortBoost ? effortSelection.toggleBoost : undefined,
              disabled: submitting,
            }}
            cliAccountControl={
              cliAccounts.visible
                ? {
                    overview: cliAccounts.overview,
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
                : undefined
            }
            quotaControl={{
              provider: subscriptionQuota.provider,
              subscriptions: subscriptionQuota.subscriptions,
              displayEnabled: subscriptionQuota.displayEnabled,
              loading: subscriptionQuota.loading,
              onRefresh: subscriptionQuota.refresh,
            }}
            sessionContext={{
              mode: codeMode === 'code' ? 'code' : 'chat',
              permissionMode: codePermissionMode,
              onPermissionModeChange: changeCodePermissionMode,
              workspaceState: workspaceState(workspacePath, projectId, activeProjectName),
              onInspectWorkspace: (path) => inspectNewWorkspaceFolder(apiClient, path, projectId),
              onAttachWorkspace: async (path, acknowledgedRisk) => {
                setWorkspacePath(path)
                setWorkspaceAcknowledgedRisk(acknowledgedRisk)
                return workspaceState(path, projectId, activeProjectName)
              },
              onDetachWorkspace: async () => {
                setWorkspacePath(null)
                setWorkspaceAcknowledgedRisk(false)
                return workspaceState(null, projectId, activeProjectName)
              },
              onWorkspaceChange: () => {},
              client: apiClient,
              activeProjectId: projectId ?? null,
              activeProjectName,
            }}
          />

          <div className="home__quick-actions" data-testid="home-quick-actions">
            {codeMode === 'code' ? (
              <>
                <button
                  type="button"
                  className="home__quick-chip"
                  onClick={() => {
                    triggerCelebration()
                    const trigger = document.querySelector<HTMLButtonElement>('[data-testid="session-context-trigger"]')
                    trigger?.click()
                  }}
                >
                  <svg className="home__quick-chip-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <path d="M2.2 4.4A1.4 1.4 0 0 1 3.6 3h2.7l1.4 1.5h4.7a1.4 1.4 0 0 1 1.4 1.4v5.7A1.4 1.4 0 0 1 12.4 13H3.6a1.4 1.4 0 0 1-1.4-1.4V4.4Z" />
                  </svg>
                  <span>Selecionar repositório local</span>
                </button>
                <button
                  type="button"
                  className="home__quick-chip"
                  onClick={() => {
                    triggerCelebration()
                    changeCodePermissionMode('plan_mode')
                    setFocusSignal((n) => n + 1)
                  }}
                >
                  <svg className="home__quick-chip-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <rect x="2.5" y="2.5" width="11" height="11" rx="2" />
                    <path d="M5.5 6h5M5.5 10h3" />
                  </svg>
                  <span>Planejar arquitetura / spec</span>
                </button>
                <button
                  type="button"
                  className="home__quick-chip"
                  onClick={() => {
                    triggerCelebration()
                    setMessage('Execute a suíte de testes, identifique falhas e proponha a correção.')
                    setFocusSignal((n) => n + 1)
                  }}
                >
                  <svg className="home__quick-chip-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <path d="m4.5 8.5 2.2 2.2L11.5 6" />
                    <circle cx="8" cy="8" r="6" />
                  </svg>
                  <span>Revisar testes e corrigir bugs</span>
                </button>
              </>
            ) : (
              <>
                <button
                  type="button"
                  className="home__quick-chip"
                  aria-label="Pesquisar um assunto (Pesquisar e sintetizar)"
                  onClick={() => {
                    triggerCelebration()
                    setMessage('Pesquise e sintetize sobre: ')
                    setFocusSignal((n) => n + 1)
                  }}
                >
                  <svg className="home__quick-chip-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <circle cx="7.2" cy="7.2" r="4.5" />
                    <path d="m10.6 10.6 3 3" />
                  </svg>
                  <span>Pesquisar um assunto</span>
                </button>
                <button
                  type="button"
                  className="home__quick-chip"
                  aria-label="Analisar um arquivo (Analisar arquivos ou imagens)"
                  onClick={() => {
                    triggerCelebration()
                    setMessage('Analise os arquivos ou imagens anexados e destaque os pontos principais.')
                    setFocusSignal((n) => n + 1)
                  }}
                >
                  <svg className="home__quick-chip-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <path d="M9.5 2.2H4.6A1.4 1.4 0 0 0 3.2 3.6v8.8a1.4 1.4 0 0 0 1.4 1.4h6.8a1.4 1.4 0 0 0 1.4-1.4V5.5L9.5 2.2Z" />
                    <path d="M9.2 2.2v3.4h3.6M5.8 8.2h4.4M5.8 10.6h3" />
                  </svg>
                  <span>Analisar um arquivo</span>
                </button>
                <button
                  type="button"
                  className="home__quick-chip"
                  aria-label="Criar um projeto (Usar uma Skill da Biblioteca)"
                  onClick={() => {
                    triggerCelebration()
                    navigate('/library/skills')
                  }}
                >
                  <svg className="home__quick-chip-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <path d="M8 2.2 9.4 6l3.8 1.4-3.8 1.4L8 12.6 6.6 8.8 2.8 7.4 6.6 6 8 2.2Z" />
                    <path d="M12.6 2.2v2.2M11.5 3.3h2.2" />
                  </svg>
                  <span>Criar um projeto</span>
                </button>
              </>
            )}
          </div>
        </motion.div>

        {chats.length > 0 && (
          <section
            className="home__continue"
            data-testid="home-continue-section"
            aria-label="Continue de onde parou"
          >
            <div className="home__continue-header">
              <h2 className="home__continue-title">Continue de onde parou</h2>
              <div className="home__continue-meta">
                <span className="home__continue-status">
                  {activeTaskCount > 0
                    ? `${activeTaskCount} ${activeTaskCount === 1 ? 'tarefa em andamento' : 'tarefas em andamento'}`
                    : `${chats.length} ${chats.length === 1 ? 'conversa recente' : 'conversas recentes'}`}
                </span>
                <span className="home__continue-dot" aria-hidden="true">·</span>
                <Link to="/schedules" className="home__continue-link">
                  Ver atividade ›
                </Link>
              </div>
            </div>
            <div className="home__continue-list">
              {chats.slice(0, 3).map((chat) => (
                <button
                  key={chat.conversation_id}
                  type="button"
                  className="home__continue-card"
                  onClick={() =>
                    navigate(
                      chat.orin_pc_linked
                        ? `/orin-pc?conversation=${encodeURIComponent(chat.conversation_id)}`
                        : `/chats/${encodeURIComponent(chat.conversation_id)}`,
                    )
                  }
                >
                  <span className="home__continue-card-icon" aria-hidden="true">
                    {isSearchConversation(chat.title) ? (
                      <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
                        <circle cx="7.2" cy="7.2" r="4.5" />
                        <path d="m10.6 10.6 3 3" />
                      </svg>
                    ) : (
                      <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
                        <rect x="3" y="2.2" width="10" height="11.6" rx="1.8" />
                        <path d="M5.5 5.5h5M5.5 8h5M5.5 10.5h3" />
                      </svg>
                    )}
                  </span>
                  <span className="home__continue-card-body">
                    <span className="home__continue-card-title">{chat.title}</span>
                    <span className="home__continue-card-time">
                      {formatContinueSubtitle(chat)}
                    </span>
                  </span>
                  <span className="home__continue-card-arrow" aria-hidden="true">›</span>
                </button>
              ))}
            </div>
          </section>
        )}
      </section>
    </main>
  )
}

function isSearchConversation(title: string): boolean {
  return /pesquis|busca|oportunidade|estudo|análise/i.test(title)
}

function formatContinueSubtitle(chat: WorkspaceNavigationConversationSummary): string {
  if (ACTIVE_CONVERSATION_STATES.has(chat.state)) {
    return 'Em andamento agora'
  }
  if (chat.updated_at) {
    const ts = Date.parse(chat.updated_at)
    if (Number.isFinite(ts)) {
      const diffMs = Math.max(0, Date.now() - ts)
      const mins = Math.floor(diffMs / 60000)
      if (mins < 1) return 'Última conversa agora mesmo'
      if (mins < 60) return `Última conversa há ${mins} ${mins === 1 ? 'minuto' : 'minutos'}`
      const hours = Math.floor(mins / 60)
      if (hours < 24) return `Última conversa há ${hours} ${hours === 1 ? 'hora' : 'horas'}`
      const days = Math.floor(hours / 24)
      return `Última conversa há ${days} ${days === 1 ? 'dia' : 'dias'}`
    }
  }
  return 'Conversa recente'
}

function readStored(key: string, fallback: string): string {
  try { return window.localStorage.getItem(key) ?? fallback } catch { return fallback }
}

function writeStored(key: string, value: string): void {
  try { window.localStorage.setItem(key, value) } catch { /* private mode: the preference is not essential */ }
}

function workspaceState(path: string | null, projectId: string | undefined, projectName: string | null): WorkspaceState {
  return {
    kind: path ? 'local' : 'managed',
    path,
    folderName: path ? path.split(/[\\/]/).filter(Boolean).at(-1) ?? path : null,
    scope: projectId ? 'project' : 'chat',
    projectName: projectId ? projectName : null,
  }
}

function errorHeadline(error: unknown): string {
  if (isAuthenticationError(error)) return 'Sua sessão local expirou. Atualize a página.'
  if (isCsrfAuthorizationError(error)) return 'Atualize a página para renovar a sessão local.'
  if (error instanceof ApiError && error.status >= 500) return 'O backend não conseguiu iniciar a conversa. Verifique se o worker está rodando.'
  if (error instanceof ApiError && error.code === 'network_error') return 'Sem conexão com o backend local. Ele está rodando na porta 8000?'
  return 'Não foi possível iniciar a conversa. Tente novamente.'
}
