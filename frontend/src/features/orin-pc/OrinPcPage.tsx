import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type FormEvent,
} from 'react'
import { useSearchParams } from 'react-router-dom'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import { ApiError } from '../../api/errors'
import {
  ORIN_PC_MAX_PASSWORD_LENGTH,
  ORIN_PC_MIN_PASSWORD_LENGTH,
  ORIN_PC_RESOLUTIONS,
  cancelOrinPcInstall,
  createOrinPcConversation,
  getOrinPcStatus,
  installOrinPc,
  listOrinPcConversations,
  restartOrinPc,
  startOrinPc,
  stopOrinPc,
  uninstallOrinPc,
  updateOrinPcSettings,
  type OrinPcConversationItem,
  type OrinPcResolution,
  type OrinPcState,
  type OrinPcStatus,
  type OrinPcUnavailableReason,
} from '../../api/orinPc'
import { useInsideWorkspaceShell, useWorkspaceShellSlots } from '../../app/WorkspaceShellContext'
import { useI18n } from '../../i18n'
import { copyTextToClipboard } from '../../utils/clipboard'
import { ConversationPane } from '../conversations/ConversationPane'
import { PaneSplitter } from '../conversations/PaneSplitter'
import { useResizableSplit } from '../conversations/useChatPaneWidth'
import { OrinPcContextDrawer } from './OrinPcContextDrawer'
import { OrinPcSettingsModal, validateLinuxPassword } from './OrinPcSettingsModal'
import { formatOrinPcApiError, formatOrinPcErrorInfo } from './orinPcErrors'
import { PcScreen, type PcScreenRfbFactory } from './PcScreen'

export const ORIN_PC_CHAT_WIDTH_STORAGE_KEY = 'orin.layout.orinPcChatWidth'
export const ORIN_PC_FAST_POLL_MS = 1000
export const ORIN_PC_IDLE_POLL_MS = 10000

const FAST_POLL_STATES = new Set<OrinPcState>(['installing', 'starting', 'stopping', 'uninstalling'])
const INSTALL_RECOVERY_ERROR_CODES = new Set<string>([
  'install_incomplete',
  'install_timeout',
  'install_cancelled',
  'install_cancelling',
  'provision_failed',
  'provision_version_failed',
  'owner_marker_failed',
  'wsl_install_failed',
  'staging_failed',
  'install_failed',
  'assets_missing',
  'distro_unrecognized',
])

export type OrinPcPageProps = {
  client?: ApiClient
  rfbFactory?: PcScreenRfbFactory
}

function pollIntervalForStatus(status: OrinPcStatus | null): number {
  if (!status || !status.available) return ORIN_PC_IDLE_POLL_MS
  return FAST_POLL_STATES.has(status.state) ? ORIN_PC_FAST_POLL_MS : ORIN_PC_IDLE_POLL_MS
}

function stateLabelKey(state: OrinPcState) {
  switch (state) {
    case 'not_installed':
      return 'orinPc.state.not_installed' as const
    case 'installing':
      return 'orinPc.state.installing' as const
    case 'stopped':
      return 'orinPc.state.stopped' as const
    case 'starting':
      return 'orinPc.state.starting' as const
    case 'running':
      return 'orinPc.state.running' as const
    case 'stopping':
      return 'orinPc.state.stopping' as const
    case 'uninstalling':
      return 'orinPc.state.uninstalling' as const
    case 'error':
    default:
      return 'orinPc.state.error' as const
  }
}

export function OrinPcPage({ client, rfbFactory }: OrinPcPageProps) {
  const protectedForm = useProtectedSurface()
  const { t } = useI18n()
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const inWorkspaceShell = useInsideWorkspaceShell()
  const [searchParams, setSearchParams] = useSearchParams()
  const requestedConversationId = searchParams.get('conversation')?.trim() || null

  const layoutRef = useRef<HTMLDivElement | null>(null)
  const stageContainerRef = useRef<HTMLDivElement | null>(null)
  const mountedRef = useRef(true)
  const pollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const pollAbortRef = useRef<AbortController | null>(null)

  const [status, setStatus] = useState<OrinPcStatus | null>(null)
  const [loadingStatus, setLoadingStatus] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [actionBusy, setActionBusy] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  const [mirroredConflictAction, setMirroredConflictAction] = useState<'start' | 'restart' | null>(null)
  const [cancellingInstall, setCancellingInstall] = useState(false)

  const [installPassword, setInstallPassword] = useState('')
  const [installConfirm, setInstallConfirm] = useState('')
  const [installError, setInstallError] = useState<string | null>(null)
  const [installingSubmit, setInstallingSubmit] = useState(false)
  const [unrecognizedDistroOpen, setUnrecognizedDistroOpen] = useState(false)
  const [unrecognizedConfirm, setUnrecognizedConfirm] = useState('')
  const [unrecognizedBusy, setUnrecognizedBusy] = useState(false)
  const [unrecognizedError, setUnrecognizedError] = useState<string | null>(null)

  const [copiedCommand, setCopiedCommand] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [contextDrawerOpen, setContextDrawerOpen] = useState(false)
  const [isFullscreen, setIsFullscreen] = useState(false)
  const [agentRunning, setAgentRunning] = useState(false)

  const [conversations, setConversations] = useState<OrinPcConversationItem[]>([])
  const [fallbackConversationId, setFallbackConversationId] = useState<string | null>(null)
  const activeConversationId = requestedConversationId ?? fallbackConversationId
  const [conversationsLoading, setConversationsLoading] = useState(true)
  const [conversationsError, setConversationsError] = useState<string | null>(null)
  const [creatingConversation, setCreatingConversation] = useState(false)

  const chatSplit = useResizableSplit({
    containerRef: layoutRef,
    storageKey: ORIN_PC_CHAT_WIDTH_STORAGE_KEY,
    defaultWidth: 380,
    minWidth: 320,
    workbenchMinWidth: 420,
  })

  const selectConversation = useCallback(
    (conversationId: string, replace = false) => {
      setFallbackConversationId(conversationId)
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          next.set('conversation', conversationId)
          return next
        },
        { replace },
      )
    },
    [setSearchParams],
  )

  // Initial status fetch + adaptive polling (1s installing/starting/stopping, 10s otherwise)
  const fetchStatusOnce = useCallback(async (): Promise<OrinPcStatus | null> => {
    pollAbortRef.current?.abort()
    const controller = new AbortController()
    pollAbortRef.current = controller
    try {
      const next = await getOrinPcStatus(apiClient, controller.signal)
      if (!mountedRef.current || controller.signal.aborted) return null
      setStatus(next)
      setLoadError(null)
      setLoadingStatus(false)
      return next
    } catch (caught) {
      if (!mountedRef.current || controller.signal.aborted) return null
      setLoadError(formatOrinPcApiError(caught, t, 'common.errors.loadFailed'))
      setLoadingStatus(false)
      return null
    }
  }, [apiClient, t])

  useEffect(() => {
    mountedRef.current = true
    let disposed = false

    const clearTimer = () => {
      if (pollTimerRef.current !== null) {
        clearTimeout(pollTimerRef.current)
        pollTimerRef.current = null
      }
    }

    const loop = async () => {
      const latest = await fetchStatusOnce()
      if (disposed) return
      const delay = pollIntervalForStatus(latest)
      clearTimer()
      pollTimerRef.current = setTimeout(() => {
        if (!disposed) {
          void loop()
        }
      }, delay)
    }

    void loop()

    return () => {
      disposed = true
      mountedRef.current = false
      clearTimer()
      pollAbortRef.current?.abort()
    }
  }, [fetchStatusOnce])

  // Load Orin PC linked conversations on mount (select ?conversation=, most recent, or create)
  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    const initConversations = async () => {
      setConversationsLoading(true)
      setConversationsError(null)
      try {
        const items = await listOrinPcConversations(apiClient, controller.signal)
        if (cancelled || controller.signal.aborted) return
        setConversations(items)

        if (requestedConversationId) {
          setFallbackConversationId(requestedConversationId)
          setConversationsLoading(false)
          return
        }

        if (items.length > 0) {
          selectConversation(items[0].id, true)
          setConversationsLoading(false)
          return
        }

        const created = await createOrinPcConversation(apiClient)
        if (cancelled) return
        const freshItem: OrinPcConversationItem = {
          id: created.conversation_id,
          title: t('common.nav.untitledConversation'),
          updated_at: new Date().toISOString(),
        }
        setConversations([freshItem])
        selectConversation(created.conversation_id, true)
        window.dispatchEvent(new CustomEvent('orin:conversations-updated'))
      } catch (caught) {
        if (cancelled || controller.signal.aborted) return
        if (caught instanceof ApiError && caught.status === 404) {
          setConversationsError(t('orinPc.chat.unavailableConversations'))
        } else {
          setConversationsError(formatOrinPcApiError(caught, t, 'common.errors.loadFailed'))
        }
      } finally {
        if (!cancelled && !controller.signal.aborted) {
          setConversationsLoading(false)
        }
      }
    }

    void initConversations()

    return () => {
      cancelled = true
      controller.abort()
    }
    // Intentionally run once per client mount; query param updates are handled by the sync effect.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [apiClient])

  useEffect(() => {
    const onFullscreenChange = () => {
      setIsFullscreen(Boolean(document.fullscreenElement))
    }
    document.addEventListener('fullscreenchange', onFullscreenChange)
    return () => document.removeEventListener('fullscreenchange', onFullscreenChange)
  }, [])

  const runLifecycleAction = useCallback(
    async (
      action: () => Promise<OrinPcStatus>,
      options?: { mirroredAction?: 'start' | 'restart' },
    ) => {
      if (actionBusy) return
      setActionBusy(true)
      setActionError(null)
      try {
        const next = await action()
        if (mountedRef.current) {
          setStatus(next)
          setMirroredConflictAction(null)
        }
      } catch (caught) {
        if (mountedRef.current) {
          if (
            options?.mirroredAction
            && caught instanceof ApiError
            && caught.code === 'networking_mirrored'
          ) {
            setMirroredConflictAction(options.mirroredAction)
          } else {
            setActionError(formatOrinPcApiError(caught, t, 'common.errors.generic'))
          }
        }
      } finally {
        if (mountedRef.current) {
          setActionBusy(false)
        }
      }
    },
    [actionBusy, t],
  )

  const handleStart = useCallback(() => {
    void runLifecycleAction(() => startOrinPc(apiClient), { mirroredAction: 'start' })
  }, [apiClient, runLifecycleAction])

  const handleStop = useCallback(() => {
    void runLifecycleAction(() => stopOrinPc(apiClient))
  }, [apiClient, runLifecycleAction])

  const handleRestart = useCallback(() => {
    void runLifecycleAction(() => restartOrinPc(apiClient), { mirroredAction: 'restart' })
  }, [apiClient, runLifecycleAction])

  const handleAllowMirroredAndStart = useCallback(() => {
    const pendingAction = mirroredConflictAction ?? 'start'
    void runLifecycleAction(async () => {
      await updateOrinPcSettings(apiClient, { allow_mirrored_networking: true })
      return pendingAction === 'restart'
        ? restartOrinPc(apiClient)
        : startOrinPc(apiClient)
    })
  }, [apiClient, mirroredConflictAction, runLifecycleAction])

  const handleCancelInstall = useCallback(async () => {
    if (cancellingInstall) return
    setCancellingInstall(true)
    setActionError(null)
    try {
      const next = await cancelOrinPcInstall(apiClient)
      if (mountedRef.current) {
        setStatus(next)
      }
    } catch (caught) {
      if (mountedRef.current) {
        setActionError(formatOrinPcApiError(caught, t, 'common.errors.generic'))
      }
    } finally {
      if (mountedRef.current) {
        setCancellingInstall(false)
      }
    }
  }, [apiClient, cancellingInstall, t])

  const handleResolutionChange = useCallback(
    (nextResolution: OrinPcResolution) => {
      void runLifecycleAction(() => updateOrinPcSettings(apiClient, { resolution: nextResolution }))
    },
    [apiClient, runLifecycleAction],
  )

  const handleToggleContextSharing = useCallback(() => {
    if (!status) return
    void runLifecycleAction(() =>
      updateOrinPcSettings(apiClient, { context_sharing: !status.settings.context_sharing }),
    )
  }, [apiClient, runLifecycleAction, status])

  const handleToggleFullscreen = useCallback(async () => {
    try {
      if (document.fullscreenElement) {
        await document.exitFullscreen()
      } else if (stageContainerRef.current?.requestFullscreen) {
        await stageContainerRef.current.requestFullscreen()
      }
    } catch {
      // Ignore fullscreen rejection if browser policy blocks it.
    }
  }, [])

  const handleOpenInWindow = useCallback(() => {
    if (typeof window !== 'undefined' && typeof window.orinDesktop?.openOrinPcWindow === 'function') {
      void window.orinDesktop.openOrinPcWindow()
      return
    }
    if (typeof window !== 'undefined' && typeof window.open === 'function') {
      window.open('/orin-pc/screen', 'orin-pc-screen')
    }
  }, [])

  const handleInstallSubmit = async (event: FormEvent) => {
    event.preventDefault()
    if (installingSubmit) return
    const validation = validateLinuxPassword(installPassword, installConfirm)
    if (validation === 'too_short') {
      setInstallError(t('orinPc.install.passwordTooShort'))
      return
    }
    if (validation === 'invalid_chars') {
      setInstallError(t('orinPc.install.passwordInvalidChars'))
      return
    }
    if (validation === 'mismatch') {
      setInstallError(t('orinPc.install.passwordMismatch'))
      return
    }

    setInstallingSubmit(true)
    setInstallError(null)
    setUnrecognizedError(null)
    try {
      const next = await installOrinPc(apiClient, installPassword)
      setInstallPassword('')
      setInstallConfirm('')
      if (mountedRef.current) {
        setUnrecognizedDistroOpen(false)
        setUnrecognizedConfirm('')
        setStatus(next)
      }
    } catch (caught) {
      if (mountedRef.current) {
        if (caught instanceof ApiError && caught.code === 'distro_unrecognized') {
          setUnrecognizedDistroOpen(true)
          setUnrecognizedConfirm('')
          setUnrecognizedError(null)
        } else {
          setUnrecognizedDistroOpen(false)
        }
        setInstallError(formatOrinPcApiError(caught, t, 'common.errors.generic'))
      }
    } finally {
      if (mountedRef.current) {
        setInstallingSubmit(false)
      }
    }
  }

  const handleRemoveUnrecognizedDistro = async (event: FormEvent) => {
    event.preventDefault()
    if (unrecognizedBusy || unrecognizedConfirm.trim() !== 'orin-pc') return
    setUnrecognizedBusy(true)
    setUnrecognizedError(null)
    try {
      const next = await uninstallOrinPc(apiClient, unrecognizedConfirm.trim(), {
        removeUnrecognized: true,
      })
      if (mountedRef.current) {
        setStatus(next)
        setUnrecognizedDistroOpen(false)
        setUnrecognizedConfirm('')
        setInstallError(null)
      }
    } catch (caught) {
      if (mountedRef.current) {
        setUnrecognizedError(formatOrinPcApiError(caught, t, 'common.errors.generic'))
      }
    } finally {
      if (mountedRef.current) {
        setUnrecognizedBusy(false)
      }
    }
  }

  const handleCreateConversation = useCallback(async () => {
    if (creatingConversation) return
    setCreatingConversation(true)
    setConversationsError(null)
    try {
      const created = await createOrinPcConversation(apiClient)
      if (!mountedRef.current) return
      const item: OrinPcConversationItem = {
        id: created.conversation_id,
        title: t('common.nav.untitledConversation'),
        updated_at: new Date().toISOString(),
      }
      setConversations((prev) => [item, ...prev.filter((c) => c.id !== item.id)])
      selectConversation(created.conversation_id)
      window.dispatchEvent(new CustomEvent('orin:conversations-updated'))
    } catch (caught) {
      if (mountedRef.current) {
        setConversationsError(formatOrinPcApiError(caught, t, 'common.errors.generic'))
      }
    } finally {
      if (mountedRef.current) {
        setCreatingConversation(false)
      }
    }
  }, [apiClient, creatingConversation, selectConversation, t])

  const handleConversationTitleChange = useCallback((nextTitle: string) => {
    if (!activeConversationId || !nextTitle.trim()) return
    setConversations((prev) => {
      const exists = prev.some((item) => item.id === activeConversationId)
      if (!exists) {
        return [{ id: activeConversationId, title: nextTitle, updated_at: new Date().toISOString() }, ...prev]
      }
      return prev.map((item) =>
        item.id === activeConversationId ? { ...item, title: nextTitle } : item,
      )
    })
  }, [activeConversationId])

  const handleCopyCommand = useCallback(async (command: string) => {
    const ok = await copyTextToClipboard(command)
    if (ok) {
      setCopiedCommand(true)
      setTimeout(() => setCopiedCommand(false), 2000)
    }
  }, [])

  const isAvailable = Boolean(status?.available)
  const pcState: OrinPcState = status?.state ?? 'not_installed'
  const isInstallRecoveryError =
    pcState === 'error'
    && Boolean(status?.error?.code && INSTALL_RECOVERY_ERROR_CODES.has(status.error.code))
  const isInstalled =
    isAvailable
    && pcState !== 'not_installed'
    && pcState !== 'installing'
    && pcState !== 'uninstalling'
    && !isInstallRecoveryError
  const isRunning = isAvailable && pcState === 'running'
  const isTransitioning =
    pcState === 'starting'
    || pcState === 'stopping'
    || pcState === 'installing'
    || pcState === 'uninstalling'
  const contextSharingOn = status?.settings.context_sharing ?? true

  const headerLeft = useMemo(
    () => (
      <div className="orin-pc-header__left">
        <span className="orin-pc-header__title">{t('orinPc.title')}</span>
        {status && isAvailable && (
          <span
            className={`orin-pc-state-pill orin-pc-state-pill--${pcState}`}
            data-testid="orin-pc-state-pill"
          >
            <span className="orin-pc-state-pill__dot" aria-hidden="true" />
            <span>{t(stateLabelKey(pcState))}</span>
          </span>
        )}
        <span
          className="orin-pc-mode-badge"
          data-testid="orin-pc-observer-badge"
          title={t('orinPc.mode.observerTooltip')}
        >
          {t('orinPc.mode.observer')}
        </span>
        {agentRunning && (
          <span
            className="orin-pc-agent-pill"
            data-testid="orin-pc-agent-activity"
            role="status"
            aria-live="polite"
          >
            <span className="orin-pc-agent-pill__pulse" aria-hidden="true" />
            <span>{t('orinPc.agentActivity.working')}</span>
          </span>
        )}
      </div>
    ),
    [agentRunning, isAvailable, pcState, status, t],
  )

  const headerCenter = useMemo(() => {
    if (!status || !isInstalled) return null
    return (
      <div className="orin-pc-header__controls" role="toolbar" aria-label={t('orinPc.title')}>
        {(pcState === 'stopped' || pcState === 'error') && (
          <button
            type="button"
            className="orin-pc-btn orin-pc-btn--primary orin-pc-btn--sm"
            disabled={actionBusy}
            data-testid="orin-pc-start-btn"
            onClick={handleStart}
          >
            {t('orinPc.controls.start')}
          </button>
        )}

        {isRunning && (
          <>
            <button
              type="button"
              className="orin-pc-btn orin-pc-btn--ghost orin-pc-btn--sm"
              disabled={actionBusy}
              data-testid="orin-pc-restart-btn"
              onClick={handleRestart}
            >
              {t('orinPc.controls.restart')}
            </button>
            <button
              type="button"
              className="orin-pc-btn orin-pc-btn--ghost orin-pc-btn--sm"
              disabled={actionBusy}
              data-testid="orin-pc-stop-btn"
              onClick={handleStop}
            >
              {t('orinPc.controls.stop')}
            </button>
          </>
        )}

        <select
          aria-label={t('orinPc.controls.resolution')}
          className="orin-pc-select"
          data-testid="orin-pc-resolution-select"
          value={status.settings.resolution}
          disabled={actionBusy || isTransitioning}
          onChange={(event) => handleResolutionChange(event.target.value as OrinPcResolution)}
        >
          {ORIN_PC_RESOLUTIONS.map((res) => (
            <option key={res} value={res}>
              {res === 'fit' ? t('orinPc.controls.resolutionFit') : res}
            </option>
          ))}
        </select>

        <button
          type="button"
          className={`orin-pc-context-toggle orin-glass-pill${contextSharingOn ? ' is-on' : ' is-paused'}`}
          aria-pressed={contextSharingOn}
          aria-label={t('orinPc.contextSharing.toggleAria')}
          title={contextSharingOn ? t('orinPc.contextSharing.onHint') : t('orinPc.contextSharing.offHint')}
          disabled={actionBusy}
          data-testid="orin-pc-context-toggle"
          onClick={handleToggleContextSharing}
        >
          <span className="orin-pc-context-toggle__dot" aria-hidden="true" />
          <span>
            {contextSharingOn ? t('orinPc.contextSharing.on') : t('orinPc.contextSharing.off')}
          </span>
        </button>
      </div>
    )
  }, [
    actionBusy,
    contextSharingOn,
    handleResolutionChange,
    handleRestart,
    handleStart,
    handleStop,
    handleToggleContextSharing,
    isInstalled,
    isRunning,
    isTransitioning,
    pcState,
    status,
    t,
  ])

  const headerRight = useMemo(() => {
    if (!status || !isInstalled) return null
    return (
      <div className="orin-pc-header__actions">
        {isRunning && (
          <button
            type="button"
            className={`orin-pc-btn orin-pc-btn--ghost orin-pc-btn--sm${contextDrawerOpen ? ' is-active' : ''}`}
            aria-expanded={contextDrawerOpen}
            data-testid="orin-pc-inspect-context-btn"
            onClick={() => setContextDrawerOpen((open) => !open)}
          >
            {t('orinPc.controls.inspectContext')}
          </button>
        )}

        {isRunning && (
          <button
            type="button"
            className="orin-pc-icon-btn"
            aria-label={isFullscreen ? t('orinPc.controls.exitFullscreen') : t('orinPc.controls.fullscreen')}
            title={isFullscreen ? t('orinPc.controls.exitFullscreen') : t('orinPc.controls.fullscreen')}
            data-testid="orin-pc-fullscreen-btn"
            onClick={() => void handleToggleFullscreen()}
          >
            <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
              <path d="M2.5 6V3.5a1 1 0 0 1 1-1H6M10 2.5h2.5a1 1 0 0 1 1 1V6M13.5 10v2.5a1 1 0 0 1-1 1H10M6 13.5H3.5a1 1 0 0 1-1-1V10" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </button>
        )}

        {isRunning && (
          <button
            type="button"
            className="orin-pc-icon-btn"
            aria-label={t('orinPc.controls.openWindow')}
            title={t('orinPc.controls.openWindow')}
            data-testid="orin-pc-open-window-btn"
            onClick={handleOpenInWindow}
          >
            <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
              <path d="M9.5 2.5h4v4M13.5 2.5 8 8M12 9.5v3a1 1 0 0 1-1 1H3.5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h3" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </button>
        )}

        <button
          type="button"
          className="orin-pc-icon-btn"
          aria-label={t('orinPc.controls.settings')}
          title={t('orinPc.controls.settings')}
          data-testid="orin-pc-settings-btn"
          onClick={() => setSettingsOpen(true)}
        >
          <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
            <circle cx="8" cy="8" r="2.25" />
            <path d="M8 2.25v1.3M8 12.45v1.3M2.25 8h1.3M12.45 8h1.3M3.9 3.9l.95.95M11.15 11.15l.95.95M12.1 3.9l-.95.95M4.85 11.15l-.95.95" strokeLinecap="round" />
          </svg>
        </button>
      </div>
    )
  }, [
    contextDrawerOpen,
    handleOpenInWindow,
    handleToggleFullscreen,
    isFullscreen,
    isInstalled,
    isRunning,
    status,
    t,
  ])

  const shellSlots = useMemo(
    () => ({
      headerLeft,
      headerCenter,
      headerRight,
      hideVoiceButton: true,
      activeConversationId: activeConversationId ?? undefined,
      shellClassName: 'workspace-shell--orin-pc',
    }),
    [activeConversationId, headerCenter, headerLeft, headerRight],
  )

  useWorkspaceShellSlots(inWorkspaceShell ? shellSlots : null)

  const splitterMin = chatSplit.minWidth
  const splitterMax = chatSplit.maxWidth
  const invertedSplitterValue = splitterMax + splitterMin - chatSplit.width

  const conversationOptions = useMemo(() => {
    if (!activeConversationId) return conversations
    if (conversations.some((item) => item.id === activeConversationId)) return conversations
    return [
      { id: activeConversationId, title: t('common.nav.untitledConversation'), updated_at: null },
      ...conversations,
    ]
  }, [activeConversationId, conversations, t])

  const chatPanelHeader = useMemo(
    () => (
      <div className="orin-pc-chat-header" data-testid="orin-pc-chat-header">
        <select
          aria-label={t('orinPc.chat.conversationSelectAria')}
          className="orin-pc-chat-select"
          data-testid="orin-pc-conversation-select"
          value={activeConversationId ?? ''}
          disabled={conversationsLoading || conversationOptions.length === 0}
          onChange={(event) => {
            if (event.target.value) {
              selectConversation(event.target.value)
            }
          }}
        >
          {conversationOptions.map((item) => (
            <option key={item.id} value={item.id}>
              {item.title || t('common.nav.untitledConversation')}
            </option>
          ))}
        </select>
        <button
          type="button"
          className="orin-pc-btn orin-pc-btn--secondary orin-pc-btn--sm"
          disabled={creatingConversation}
          data-testid="orin-pc-new-conversation-btn"
          onClick={() => void handleCreateConversation()}
        >
          {t('orinPc.chat.newConversation')}
        </button>
      </div>
    ),
    [
      activeConversationId,
      conversationOptions,
      conversationsLoading,
      creatingConversation,
      handleCreateConversation,
      selectConversation,
      t,
    ],
  )

  const renderUnavailableCard = (reason: OrinPcUnavailableReason | null) => {
    const effectiveReason: OrinPcUnavailableReason = reason ?? 'not_windows'
    const showWslSteps = effectiveReason === 'wsl_missing' || effectiveReason === 'wsl_outdated'
    const showRetry =
      showWslSteps || effectiveReason === 'wsl_timeout' || effectiveReason === 'wsl_unavailable'
    const command =
      effectiveReason === 'wsl_missing'
        ? t('orinPc.unavailable.wsl_missing.command')
        : effectiveReason === 'wsl_outdated'
          ? t('orinPc.unavailable.wsl_outdated.command')
          : null

    return (
      <div className="orin-pc-state-card" data-testid={`orin-pc-unavailable-${effectiveReason}`}>
        <div className="orin-pc-state-card__icon" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
            <rect x="3" y="4" width="18" height="12.5" rx="2" />
            <path d="M8.5 20h7M12 16.5V20" strokeLinecap="round" />
          </svg>
        </div>
        <h2 className="orin-pc-state-card__title">
          {effectiveReason === 'not_windows' && t('orinPc.unavailable.not_windows.title')}
          {effectiveReason === 'server_mode' && t('orinPc.unavailable.server_mode.title')}
          {effectiveReason === 'wsl_missing' && t('orinPc.unavailable.wsl_missing.title')}
          {effectiveReason === 'wsl_outdated' && t('orinPc.unavailable.wsl_outdated.title')}
          {effectiveReason === 'wsl_timeout' && t('orinPc.unavailable.wsl_timeout.title')}
          {effectiveReason === 'wsl_unavailable' && t('orinPc.unavailable.wsl_unavailable.title')}
        </h2>
        <p className="orin-pc-state-card__desc">
          {effectiveReason === 'not_windows' && t('orinPc.unavailable.not_windows.description')}
          {effectiveReason === 'server_mode' && t('orinPc.unavailable.server_mode.description')}
          {effectiveReason === 'wsl_missing' && t('orinPc.unavailable.wsl_missing.description')}
          {effectiveReason === 'wsl_outdated' && t('orinPc.unavailable.wsl_outdated.description')}
          {effectiveReason === 'wsl_timeout' && t('orinPc.unavailable.wsl_timeout.description')}
          {effectiveReason === 'wsl_unavailable' && t('orinPc.unavailable.wsl_unavailable.description')}
        </p>

        {showWslSteps && command && (
          <ol className="orin-pc-steps">
            <li>
              {effectiveReason === 'wsl_missing'
                ? t('orinPc.unavailable.wsl_missing.step1')
                : t('orinPc.unavailable.wsl_outdated.step1')}
            </li>
            <li>
              <span>
                {effectiveReason === 'wsl_missing'
                  ? t('orinPc.unavailable.wsl_missing.step2')
                  : t('orinPc.unavailable.wsl_outdated.step2')}
              </span>
              <div className="orin-pc-command-box">
                <code>{command}</code>
                <button
                  type="button"
                  className="orin-pc-btn orin-pc-btn--ghost orin-pc-btn--sm"
                  onClick={() => void handleCopyCommand(command)}
                >
                  {copiedCommand ? t('common.actions.copied') : t('common.actions.copy')}
                </button>
              </div>
            </li>
            <li>
              {effectiveReason === 'wsl_missing'
                ? t('orinPc.unavailable.wsl_missing.step3')
                : t('orinPc.unavailable.wsl_outdated.step3')}
            </li>
          </ol>
        )}

        {showRetry && (
          <div className="orin-pc-state-card__actions">
            <button
              type="button"
              className="orin-pc-btn orin-pc-btn--secondary"
              data-testid="orin-pc-unavailable-retry"
              onClick={() => void fetchStatusOnce()}
            >
              {t('orinPc.controls.retry')}
            </button>
          </div>
        )}
      </div>
    )
  }

  const renderInstallCard = (previousError?: { code: string; message: string } | null) => (
    <div className="orin-pc-install-card" data-testid="orin-pc-install-card">
      {previousError && (
        <div className="orin-pc-install-error-banner" data-testid="orin-pc-install-recovery-error" role="alert">
          <strong className="orin-pc-error-code" data-testid="orin-pc-error-code">
            {t('orinPc.errorState.codeLabel', { code: previousError.code })}
          </strong>
          <p className="orin-pc-field-error">
            {formatOrinPcErrorInfo(previousError, t)}
          </p>
        </div>
      )}
      <div className="orin-pc-install-card__head">
        <div className="orin-pc-state-card__icon" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
            <rect x="3" y="4" width="18" height="12.5" rx="2" />
            <path d="M8.5 20h7M12 16.5V20" strokeLinecap="round" />
          </svg>
        </div>
        <div>
          <h2 className="orin-pc-state-card__title">{t('orinPc.install.title')}</h2>
          <p className="orin-pc-state-card__desc">{t('orinPc.install.lead')}</p>
        </div>
      </div>

      <div className="orin-pc-install-summary">
        <h3 className="orin-pc-install-summary__title">{t('orinPc.install.summaryTitle')}</h3>
        <ul className="orin-pc-install-list">
          <li>{t('orinPc.install.summaryItems.distro')}</li>
          <li>{t('orinPc.install.summaryItems.disk')}</li>
          <li>{t('orinPc.install.summaryItems.isolation')}</li>
          <li>{t('orinPc.install.summaryItems.observer')}</li>
        </ul>
      </div>

      <form className="orin-pc-form" onSubmit={(event) => void handleInstallSubmit(event)} {...protectedForm}>
        <label className="orin-pc-field">
          <span>{t('orinPc.install.passwordLabel')}</span>
          <input
            type="password"
            autoComplete="new-password"
            value={installPassword}
            onChange={(event) => setInstallPassword(event.target.value)}
            minLength={ORIN_PC_MIN_PASSWORD_LENGTH}
            maxLength={ORIN_PC_MAX_PASSWORD_LENGTH}
            required
            data-testid="orin-pc-install-password"
            className="orin-pc-input"
          />
          <small className="orin-pc-field__hint">{t('orinPc.install.passwordHint')}</small>
        </label>

        <label className="orin-pc-field">
          <span>{t('orinPc.install.confirmPasswordLabel')}</span>
          <input
            type="password"
            autoComplete="new-password"
            value={installConfirm}
            onChange={(event) => setInstallConfirm(event.target.value)}
            minLength={ORIN_PC_MIN_PASSWORD_LENGTH}
            maxLength={ORIN_PC_MAX_PASSWORD_LENGTH}
            required
            data-testid="orin-pc-install-confirm"
            className="orin-pc-input"
          />
        </label>

        {installError && (
          <p className="orin-pc-field-error" role="alert" data-testid="orin-pc-install-error">
            {installError}
          </p>
        )}

        <div className="orin-pc-form__actions">
          <button
            type="submit"
            disabled={installingSubmit || !installPassword || !installConfirm}
            data-testid="orin-pc-install-submit"
            className="orin-pc-btn orin-pc-btn--primary"
          >
            {installingSubmit ? t('orinPc.install.submitting') : t('orinPc.install.submit')}
          </button>
        </div>
      </form>

      {(unrecognizedDistroOpen || previousError?.code === 'distro_unrecognized') && (
        <section
          className="orin-pc-unrecognized-box"
          data-testid="orin-pc-unrecognized-distro"
          role="alert"
        >
          <div className="orin-pc-unrecognized-box__copy">
            <h3 className="orin-pc-unrecognized-box__title">{t('orinPc.unrecognizedDistro.title')}</h3>
            <p className="orin-pc-unrecognized-box__desc">{t('orinPc.unrecognizedDistro.description')}</p>
          </div>
          <form
            className="orin-pc-form"
            onSubmit={(event) => void handleRemoveUnrecognizedDistro(event)}
          >
            <label className="orin-pc-field">
              <span>{t('orinPc.unrecognizedDistro.confirmLabel')}</span>
              <input
                type="text"
                value={unrecognizedConfirm}
                onChange={(event) => setUnrecognizedConfirm(event.target.value)}
                placeholder={t('orinPc.unrecognizedDistro.confirmPlaceholder')}
                autoComplete="off"
                data-testid="orin-pc-unrecognized-confirm-input"
                className="orin-pc-input"
              />
            </label>
            {unrecognizedError && (
              <p className="orin-pc-field-error" role="alert" data-testid="orin-pc-unrecognized-error">
                {unrecognizedError}
              </p>
            )}
            <div className="orin-pc-form__actions">
              {unrecognizedDistroOpen && (
                <button
                  type="button"
                  className="orin-pc-btn orin-pc-btn--ghost orin-pc-btn--sm"
                  disabled={unrecognizedBusy}
                  data-testid="orin-pc-unrecognized-cancel-btn"
                  onClick={() => {
                    setUnrecognizedDistroOpen(false)
                    setUnrecognizedConfirm('')
                    setUnrecognizedError(null)
                  }}
                >
                  {t('orinPc.unrecognizedDistro.cancel')}
                </button>
              )}
              <button
                type="submit"
                className="orin-pc-btn orin-pc-btn--danger orin-pc-btn--sm"
                disabled={unrecognizedBusy || unrecognizedConfirm.trim() !== 'orin-pc'}
                data-testid="orin-pc-unrecognized-remove-btn"
              >
                {unrecognizedBusy
                  ? t('orinPc.unrecognizedDistro.removing')
                  : t('orinPc.unrecognizedDistro.action')}
              </button>
            </div>
          </form>
        </section>
      )}
    </div>
  )

  const renderStageContent = () => {
    if (loadingStatus && !status) {
      return (
        <div className="orin-pc-state-card" data-testid="orin-pc-loading" role="status">
          <span className="orin-pc-screen__spinner" aria-hidden="true" />
          <p className="orin-pc-state-card__desc">{t('common.status.loading')}</p>
        </div>
      )
    }

    if (loadError && !status) {
      return (
        <div className="orin-pc-state-card" data-testid="orin-pc-load-error" role="alert">
          <h2 className="orin-pc-state-card__title">{t('orinPc.errorState.title')}</h2>
          <p className="orin-pc-state-card__desc">{loadError}</p>
          <div className="orin-pc-state-card__actions">
            <button
              type="button"
              className="orin-pc-btn orin-pc-btn--primary"
              onClick={() => void fetchStatusOnce()}
            >
              {t('orinPc.controls.retry')}
            </button>
          </div>
        </div>
      )
    }

    if (!status) return null

    if (!status.available) {
      return renderUnavailableCard(status.unavailable_reason)
    }

    if (status.state === 'not_installed') {
      return renderInstallCard()
    }

    if (status.state === 'installing') {
      const percent = Math.round((status.install?.progress ?? 0) * 100)
      return (
        <div className="orin-pc-state-card" data-testid="orin-pc-installing" role="status" aria-live="polite">
          <span className="orin-pc-screen__spinner" aria-hidden="true" />
          <h2 className="orin-pc-state-card__title">{t('orinPc.installing.title')}</h2>
          <p className="orin-pc-state-card__desc">
            {status.install?.message || t('orinPc.installing.defaultMessage')}
          </p>
          <div
            className="orin-pc-progress"
            role="progressbar"
            aria-valuenow={percent}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-label={t('orinPc.installing.title')}
          >
            <div className="orin-pc-progress__bar" style={{ width: `${percent}%` }} />
          </div>
          <div className="orin-pc-progress__meta">
            <span>
              {status.install?.phase
                ? t('orinPc.installing.phaseLabel', { phase: status.install.phase })
                : ''}
            </span>
            <span>{t('orinPc.installing.progressLabel', { percent })}</span>
          </div>
          <div className="orin-pc-state-card__actions">
            <button
              type="button"
              className="orin-pc-btn orin-pc-btn--secondary"
              disabled={cancellingInstall}
              data-testid="orin-pc-cancel-install-btn"
              onClick={() => void handleCancelInstall()}
            >
              {cancellingInstall ? t('orinPc.installing.cancelling') : t('orinPc.installing.cancel')}
            </button>
          </div>
        </div>
      )
    }

    if (status.state === 'uninstalling') {
      return (
        <div
          className="orin-pc-state-card"
          data-testid="orin-pc-uninstalling-state"
          role="status"
          aria-live="polite"
        >
          <span className="orin-pc-screen__spinner" aria-hidden="true" />
          <h2 className="orin-pc-state-card__title">{t('orinPc.transition.uninstallingTitle')}</h2>
          <p className="orin-pc-state-card__desc">{t('orinPc.transition.uninstallingDescription')}</p>
        </div>
      )
    }

    if (status.state === 'error') {
      if (isInstallRecoveryError) {
        return renderInstallCard(status.error)
      }
      return (
        <div className="orin-pc-state-card orin-pc-state-card--error" data-testid="orin-pc-error-state" role="alert">
          <h2 className="orin-pc-state-card__title">{t('orinPc.errorState.title')}</h2>
          {status.error?.code && (
            <p className="orin-pc-error-code" data-testid="orin-pc-error-code">
              {t('orinPc.errorState.codeLabel', { code: status.error.code })}
            </p>
          )}
          <p className="orin-pc-state-card__desc">
            {formatOrinPcErrorInfo(status.error, t)}
          </p>
          <div className="orin-pc-state-card__actions">
            <button
              type="button"
              className="orin-pc-btn orin-pc-btn--primary"
              disabled={actionBusy}
              data-testid="orin-pc-error-retry-btn"
              onClick={handleStart}
            >
              {t('orinPc.controls.retry')}
            </button>
          </div>
        </div>
      )
    }

    if (status.state === 'stopped') {
      return (
        <div className="orin-pc-state-card" data-testid="orin-pc-stopped-state">
          <div className="orin-pc-state-card__icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
              <rect x="3" y="4" width="18" height="12.5" rx="2" />
              <path d="M8.5 20h7M12 16.5V20" strokeLinecap="round" />
            </svg>
          </div>
          <h2 className="orin-pc-state-card__title">{t('orinPc.stopped.title')}</h2>
          <p className="orin-pc-state-card__desc">{t('orinPc.stopped.description')}</p>
          <div className="orin-pc-state-card__actions">
            <button
              type="button"
              className="orin-pc-btn orin-pc-btn--primary"
              disabled={actionBusy}
              data-testid="orin-pc-stopped-start-btn"
              onClick={handleStart}
            >
              {t('orinPc.stopped.action')}
            </button>
          </div>
        </div>
      )
    }

    if (status.state === 'starting' || status.state === 'stopping') {
      const starting = status.state === 'starting'
      return (
        <div
          className="orin-pc-state-card"
          data-testid={starting ? 'orin-pc-starting-state' : 'orin-pc-stopping-state'}
          role="status"
          aria-live="polite"
        >
          <span className="orin-pc-screen__spinner" aria-hidden="true" />
          <h2 className="orin-pc-state-card__title">
            {starting ? t('orinPc.transition.startingTitle') : t('orinPc.transition.stoppingTitle')}
          </h2>
          <p className="orin-pc-state-card__desc">
            {starting
              ? t('orinPc.transition.startingDescription')
              : t('orinPc.transition.stoppingDescription')}
          </p>
        </div>
      )
    }

    return (
      <div className="orin-pc-live-stage" data-testid="orin-pc-live-stage">
        <PcScreen
          client={apiClient}
          active
          resolution={status.settings.resolution}
          rfbFactory={rfbFactory}
        />
        <OrinPcContextDrawer
          open={isRunning && contextDrawerOpen}
          client={apiClient}
          contextSharing={status.settings.context_sharing}
          onClose={() => setContextDrawerOpen(false)}
        />
      </div>
    )
  }

  const pageStyle = {
    '--orin-pc-chat-width': `${chatSplit.width}px`,
  } as CSSProperties

  return (
    <div
      ref={layoutRef}
      className={`orin-pc-page${chatSplit.isResizing ? ' is-resizing' : ''}`}
      data-testid="orin-pc-page"
      style={pageStyle}
    >
      {!inWorkspaceShell && (
        <header className="orin-pc-fallback-header" data-testid="orin-pc-fallback-header">
          {headerLeft}
          {headerCenter}
          {headerRight}
        </header>
      )}

      <div className="orin-pc-workspace">
        <section
          ref={stageContainerRef}
          className="orin-pc-stage"
          data-testid="orin-pc-stage"
          aria-label={t('orinPc.title')}
        >
          {status?.needs_reprovision && (
            <div className="orin-pc-banner orin-pc-banner--warn" data-testid="orin-pc-reprovision-banner" role="status">
              <strong>{t('orinPc.reprovision.title')}</strong>
              <span>
                {t('orinPc.reprovision.description', {
                  current: status.provision_version ?? 0,
                  expected: status.expected_provision_version,
                })}
              </span>
            </div>
          )}

          {status?.available && status.needs_restart && (
            <div
              className="orin-pc-banner orin-pc-banner--warn orin-pc-banner--actionable"
              data-testid="orin-pc-needs-restart-banner"
              role="status"
            >
              <div className="orin-pc-banner__copy">
                <strong>{t('orinPc.needsRestart.title')}</strong>
                <span>{t('orinPc.needsRestart.description')}</span>
              </div>
              <div className="orin-pc-banner__actions">
                <button
                  type="button"
                  className="orin-pc-btn orin-pc-btn--primary orin-pc-btn--sm"
                  disabled={actionBusy || isTransitioning}
                  data-testid="orin-pc-needs-restart-btn"
                  onClick={handleRestart}
                >
                  {t('orinPc.needsRestart.action')}
                </button>
              </div>
            </div>
          )}

          {mirroredConflictAction && (
            <div
              className="orin-pc-banner orin-pc-banner--warn orin-pc-banner--mirrored-conflict"
              data-testid="orin-pc-mirrored-conflict"
              role="alert"
            >
              <div className="orin-pc-banner__copy">
                <strong>{t('orinPc.wslWarning.mirroredBlockedTitle')}</strong>
                <span>{t('orinPc.wslWarning.mirroredBlockedDescription')}</span>
              </div>
              <div className="orin-pc-banner__actions">
                <button
                  type="button"
                  className="orin-pc-btn orin-pc-btn--primary orin-pc-btn--sm"
                  disabled={actionBusy}
                  data-testid="orin-pc-mirrored-allow-btn"
                  onClick={handleAllowMirroredAndStart}
                >
                  {t('orinPc.wslWarning.mirroredStartAnyway')}
                </button>
                <button
                  type="button"
                  className="orin-pc-btn orin-pc-btn--ghost orin-pc-btn--sm"
                  disabled={actionBusy}
                  data-testid="orin-pc-mirrored-dismiss-btn"
                  onClick={() => setMirroredConflictAction(null)}
                >
                  {t('orinPc.wslWarning.mirroredCancel')}
                </button>
              </div>
            </div>
          )}

          {status?.wsl?.networking_mode === 'mirrored' && !mirroredConflictAction && (
            <div className="orin-pc-banner orin-pc-banner--info" data-testid="orin-pc-mirrored-warning" role="status">
              <span>{t('orinPc.wslWarning.mirrored')}</span>
            </div>
          )}

          {actionError && (
            <div className="orin-pc-banner orin-pc-banner--error" data-testid="orin-pc-action-error" role="alert">
              <span>{actionError}</span>
              <button
                type="button"
                className="orin-pc-icon-btn"
                aria-label={t('common.actions.close')}
                onClick={() => setActionError(null)}
              >
                <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
                  <path d="M4 4l8 8M12 4l-8 8" strokeLinecap="round" />
                </svg>
              </button>
            </div>
          )}

          <div className="orin-pc-stage__body">{renderStageContent()}</div>
        </section>

        <PaneSplitter
          value={invertedSplitterValue}
          min={splitterMin}
          max={splitterMax}
          ariaLabel={t('orinPc.chat.splitterAria')}
          data-testid="orin-pc-splitter"
          onChange={(nextInverted) => chatSplit.previewWidth(splitterMax + splitterMin - nextInverted)}
          onCommit={(finalInverted) => chatSplit.commitWidth(splitterMax + splitterMin - finalInverted)}
          onReset={chatSplit.resetWidth}
          onResizingChange={chatSplit.setIsResizing}
        />

        <aside
          className="orin-pc-chat-pane"
          data-testid="orin-pc-chat-pane"
          aria-label={t('orinPc.chat.panelTitle')}
        >
          {activeConversationId ? (
            <ConversationPane
              key={activeConversationId}
              conversationId={activeConversationId}
              client={apiClient}
              variant="panel"
              className="orin-pc-conversation-pane"
              panelHeader={chatPanelHeader}
              placeholder={t('orinPc.chat.placeholder')}
              onRunningChange={setAgentRunning}
              onTitleChange={handleConversationTitleChange}
            />
          ) : (
            <div className="orin-pc-chat-placeholder" data-testid="orin-pc-chat-placeholder">
              <div className="conversation-pane__header">
                <h2 className="conversation-pane__title">{t('orinPc.chat.panelTitle')}</h2>
                <div className="conversation-pane__header-extra">{chatPanelHeader}</div>
              </div>
              <div className="orin-pc-chat-placeholder__body">
                {conversationsLoading ? (
                  <p>{t('orinPc.chat.loadingConversation')}</p>
                ) : (
                  <>
                    <p>{conversationsError ?? t('orinPc.chat.unavailableConversations')}</p>
                    <button
                      type="button"
                      className="orin-pc-btn orin-pc-btn--secondary orin-pc-btn--sm"
                      disabled={creatingConversation}
                      onClick={() => void handleCreateConversation()}
                    >
                      {t('orinPc.chat.newConversation')}
                    </button>
                  </>
                )}
              </div>
            </div>
          )}
        </aside>
      </div>

      {status && (
        <OrinPcSettingsModal
          open={settingsOpen}
          status={status}
          client={apiClient}
          onClose={() => setSettingsOpen(false)}
          onStatusChange={(next) => setStatus(next)}
        />
      )}
    </div>
  )
}
