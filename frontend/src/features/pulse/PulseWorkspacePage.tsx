import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import {
  decidePulseInitiative,
  listPulseFeed,
  listPulseObjectives,
  reflectPulseNow,
  updatePulse,
  type InitiativeDecisionInput,
  type PulseInitiative,
  type PulseInstance,
  type PulseObjective,
} from '../../api/pulses'
import { useUserPreferences } from '../../app/UserPreferencesContext'
import { useInsideWorkspaceShell, useWorkspaceShellSlots } from '../../app/WorkspaceShellContext'
import { useI18n, type TranslationKey } from '../../i18n'
import { CreatePulseModal } from './CreatePulseModal'
import { PulseHeroBanner } from './PulseHeroBanner'
import { PulseInitiativeFeed, type PulseFeedFilter } from './PulseInitiativeFeed'
import { usePulseLive } from './PulseLiveContext'
import { PulseObjectivesPanel } from './PulseObjectivesPanel'
import { PulseSelectorBar } from './PulseSelectorBar'
import { PulseStudioDrawer } from './PulseStudioDrawer'
import {
  PULSE_UPDATED_EVENT,
  openPulseConversation,
} from './pulseNavigation'
import './pulseWorkspace.css'

export type PulseWorkspacePageProps = {
  client?: ApiClient
}

const AUTONOMY_NAME_KEYS: Readonly<Record<number, TranslationKey>> = {
  0: 'pulse.autonomy.level0.name',
  1: 'pulse.autonomy.level1.name',
  2: 'pulse.autonomy.level2.name',
  3: 'pulse.autonomy.level3.name',
  4: 'pulse.autonomy.level4.name',
}

type WorkspaceNotice = {
  tone: 'info' | 'error'
  messageKey: TranslationKey
}

const WORKSPACE_SSE_DEBOUNCE_MS = 250

export function PulseWorkspacePage({ client }: PulseWorkspacePageProps) {
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const { pulseId: routePulseId } = useParams<{ pulseId?: string }>()
  const navigate = useNavigate()
  const { t } = useI18n()
  const { markDeveloperSignal } = useUserPreferences()
  const inWorkspaceShell = useInsideWorkspaceShell()
  const {
    pulses,
    primaryPulse,
    loading: pulsesLoading,
    refreshPulses,
    upsertPulseLocal,
    removePulseLocal,
  } = usePulseLive()

  const activePulse: PulseInstance | null = useMemo(() => {
    if (routePulseId) {
      const matched = pulses.find((item) => item.pulse_id === routePulseId)
      if (matched) return matched
    }
    return primaryPulse ?? pulses[0] ?? null
  }, [pulses, primaryPulse, routePulseId])

  const activePulseId = activePulse?.pulse_id ?? null

  const [initiatives, setInitiatives] = useState<PulseInitiative[]>([])
  const [feedNextCursor, setFeedNextCursor] = useState<string | null>(null)
  const [feedLoading, setFeedLoading] = useState<boolean>(false)
  const [loadingMore, setLoadingMore] = useState<boolean>(false)
  const [feedFilter, setFeedFilter] = useState<PulseFeedFilter>('needs_attention')

  const [objectives, setObjectives] = useState<PulseObjective[]>([])

  const [isReflecting, setIsReflecting] = useState<boolean>(false)
  const [statusUpdating, setStatusUpdating] = useState<boolean>(false)
  const [autonomyUpdating, setAutonomyUpdating] = useState<boolean>(false)
  const [notice, setNotice] = useState<WorkspaceNotice | null>(null)

  const [createModalOpen, setCreateModalOpen] = useState<boolean>(false)
  const [studioDrawerOpen, setStudioDrawerOpen] = useState<boolean>(false)

  const mountedRef = useRef<boolean>(true)
  const dataAbortRef = useRef<AbortController | null>(null)
  const sseTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  const loadPulseData = useCallback(
    async (targetPulseId: string) => {
      dataAbortRef.current?.abort()
      const controller = new AbortController()
      dataAbortRef.current = controller

      if (mountedRef.current) {
        setFeedLoading(true)
      }

      try {
        const [feedRes, objectivesRes] = await Promise.all([
          listPulseFeed(apiClient, {
            pulseId: targetPulseId,
            signal: controller.signal,
          }),
          listPulseObjectives(apiClient, {
            pulseId: targetPulseId,
            signal: controller.signal,
          }),
        ])
        if (!mountedRef.current || controller.signal.aborted) return
        setInitiatives(feedRes.items)
        setFeedNextCursor(feedRes.next_cursor)
        setObjectives(objectivesRes)
      } catch {
        if (!mountedRef.current || controller.signal.aborted) return
        setNotice({ tone: 'error', messageKey: 'common.errors.loadFailed' })
      } finally {
        if (mountedRef.current && dataAbortRef.current === controller) {
          setFeedLoading(false)
        }
      }
    },
    [apiClient],
  )

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      dataAbortRef.current?.abort()
      if (sseTimerRef.current !== null) {
        clearTimeout(sseTimerRef.current)
        sseTimerRef.current = null
      }
    }
  }, [])

  useEffect(() => {
    if (!activePulseId) return
    let cancelled = false
    void Promise.resolve().then(() => {
      if (!cancelled && mountedRef.current) {
        void loadPulseData(activePulseId)
      }
    })
    return () => {
      cancelled = true
    }
  }, [activePulseId, loadPulseData])

  useEffect(() => {
    if (!activePulseId || typeof window === 'undefined') return

    const handlePulseUpdated = (event: Event) => {
      const detail = (event as CustomEvent<{ action?: string; pulse_id?: string }> | null)?.detail
      if (
        detail &&
        (detail.action === 'objective_created' || detail.action === 'objective_updated') &&
        detail.pulse_id === activePulseId
      ) {
        return
      }
      if (sseTimerRef.current !== null) {
        clearTimeout(sseTimerRef.current)
      }
      sseTimerRef.current = setTimeout(() => {
        sseTimerRef.current = null
        void loadPulseData(activePulseId)
      }, WORKSPACE_SSE_DEBOUNCE_MS)
    }

    window.addEventListener(PULSE_UPDATED_EVENT, handlePulseUpdated)
    return () => {
      window.removeEventListener(PULSE_UPDATED_EVENT, handlePulseUpdated)
      if (sseTimerRef.current !== null) {
        clearTimeout(sseTimerRef.current)
        sseTimerRef.current = null
      }
    }
  }, [activePulseId, loadPulseData])

  const handleSelectPulse = useCallback(
    (selectedId: string) => {
      setNotice(null)
      const target = pulses.find((item) => item.pulse_id === selectedId)
      if (target?.is_primary) {
        navigate('/pulse')
      } else {
        navigate(`/pulse/${encodeURIComponent(selectedId)}`)
      }
    },
    [navigate, pulses],
  )

  const handleChangeAutonomy = useCallback(
    async (level: number) => {
      if (!activePulse || autonomyUpdating) return
      setAutonomyUpdating(true)
      setNotice(null)
      try {
        const updated = await updatePulse(apiClient, activePulse.pulse_id, {
          autonomy_level: level,
        })
        if (!mountedRef.current) return
        upsertPulseLocal(updated)
      } catch {
        if (!mountedRef.current) return
        setNotice({ tone: 'error', messageKey: 'common.errors.saveFailed' })
      } finally {
        if (mountedRef.current) {
          setAutonomyUpdating(false)
        }
      }
    },
    [activePulse, apiClient, autonomyUpdating, upsertPulseLocal],
  )

  const handleTalkByVoice = useCallback(() => {
    if (!activePulse) return
    void openPulseConversation(apiClient, navigate, {
      pulseId: activePulse.pulse_id,
      liveVoice: true,
    })
  }, [activePulse, apiClient, navigate])

  const handleOpenChat = useCallback(() => {
    if (!activePulse) return
    void openPulseConversation(apiClient, navigate, {
      pulseId: activePulse.pulse_id,
      liveVoice: false,
    })
  }, [activePulse, apiClient, navigate])

  const handleCheckInNow = useCallback(async () => {
    if (!activePulse || isReflecting) return
    setIsReflecting(true)
    setNotice(null)
    try {
      const cycle = await reflectPulseNow(apiClient, activePulse.pulse_id)
      if (!mountedRef.current) return
      const isNoDeltas =
        cycle.skipped_reason === 'no_deltas' ||
        (cycle.delta_count === 0 &&
          cycle.initiatives_created.length === 0 &&
          cycle.objectives_suggested.length === 0)
      setNotice({
        tone: 'info',
        messageKey: isNoDeltas
          ? 'pulse.workspace.noDeltasNotice'
          : 'pulse.workspace.cycleCompletedNotice',
      })
      await Promise.all([loadPulseData(activePulse.pulse_id), refreshPulses()])
    } catch {
      if (!mountedRef.current) return
      setNotice({ tone: 'error', messageKey: 'common.errors.generic' })
    } finally {
      if (mountedRef.current) {
        setIsReflecting(false)
      }
    }
  }, [activePulse, apiClient, isReflecting, loadPulseData, refreshPulses])

  const handleToggleStatus = useCallback(async () => {
    if (!activePulse || statusUpdating) return
    setStatusUpdating(true)
    setNotice(null)
    const nextStatus = activePulse.status === 'paused' ? 'active' : 'paused'
    try {
      const updated = await updatePulse(apiClient, activePulse.pulse_id, {
        status: nextStatus,
      })
      if (!mountedRef.current) return
      upsertPulseLocal(updated)
    } catch {
      if (!mountedRef.current) return
      setNotice({ tone: 'error', messageKey: 'common.errors.saveFailed' })
    } finally {
      if (mountedRef.current) {
        setStatusUpdating(false)
      }
    }
  }, [activePulse, apiClient, statusUpdating, upsertPulseLocal])

  const handleLoadMore = useCallback(async () => {
    if (!activePulseId || !feedNextCursor || loadingMore) return
    setLoadingMore(true)
    try {
      const page = await listPulseFeed(apiClient, {
        pulseId: activePulseId,
        cursor: feedNextCursor,
      })
      if (!mountedRef.current) return
      setInitiatives((prev) => {
        const seen = new Set(prev.map((item) => item.initiative_id))
        const appended = page.items.filter((item) => !seen.has(item.initiative_id))
        return [...prev, ...appended]
      })
      setFeedNextCursor(page.next_cursor)
    } catch {
      if (!mountedRef.current) return
      setNotice({ tone: 'error', messageKey: 'common.errors.loadFailed' })
    } finally {
      if (mountedRef.current) {
        setLoadingMore(false)
      }
    }
  }, [activePulseId, apiClient, feedNextCursor, loadingMore])

  const handleDecideInitiative = useCallback(
    async (initiative: PulseInitiative, input: InitiativeDecisionInput) => {
      const result = await decidePulseInitiative(apiClient, initiative.initiative_id, input)
      if (!mountedRef.current) return
      setInitiatives((prev) =>
        prev.map((item) =>
          item.initiative_id === result.initiative.initiative_id ? result.initiative : item,
        ),
      )
      setNotice({ tone: 'info', messageKey: 'pulse.initiatives.resolvedNotice' })
      void refreshPulses()
    },
    [apiClient, refreshPulses],
  )

  const handleTalkAboutInitiative = useCallback(
    (initiative: PulseInitiative) => {
      if (!activePulse) return
      void openPulseConversation(apiClient, navigate, {
        pulseId: activePulse.pulse_id,
        liveVoice: false,
        prefill: t('pulse.initiatives.talkPrefill', { title: initiative.title }),
      })
    },
    [activePulse, apiClient, navigate, t],
  )

  const handleOpenInitiativeInCode = useCallback(
    (initiative: PulseInitiative) => {
      markDeveloperSignal()
      if (initiative.orchestrated_conversation_id) {
        if (initiative.project_id) {
          navigate(
            `/projects/${encodeURIComponent(initiative.project_id)}/chats/${encodeURIComponent(
              initiative.orchestrated_conversation_id,
            )}`,
          )
          return
        }
        navigate(`/chats/${encodeURIComponent(initiative.orchestrated_conversation_id)}`)
        return
      }
      if (initiative.project_id) {
        navigate(`/projects/${encodeURIComponent(initiative.project_id)}/new?mode=code`)
        return
      }
      navigate('/?mode=code')
    },
    [markDeveloperSignal, navigate],
  )

  const handlePulseCreated = useCallback(
    (created: PulseInstance) => {
      upsertPulseLocal(created)
      setCreateModalOpen(false)
      navigate(`/pulse/${encodeURIComponent(created.pulse_id)}`)
    },
    [navigate, upsertPulseLocal],
  )

  const handlePulseUpdatedFromStudio = useCallback(
    (updated: PulseInstance) => {
      upsertPulseLocal(updated)
    },
    [upsertPulseLocal],
  )

  const handlePulseDeletedFromStudio = useCallback(
    (deletedId: string) => {
      removePulseLocal(deletedId)
      setStudioDrawerOpen(false)
      navigate('/pulse')
    },
    [navigate, removePulseLocal],
  )

  const handleStartVoiceFromStudio = useCallback(
    (pulse: PulseInstance) => {
      setStudioDrawerOpen(false)
      void openPulseConversation(apiClient, navigate, {
        pulseId: pulse.pulse_id,
        liveVoice: true,
      })
    },
    [apiClient, navigate],
  )

  const headerLeft = useMemo(() => {
    const workspaceTitle = t('pulse.workspace.title')
    const showPulseName =
      activePulse && activePulse.display_name.trim() && activePulse.display_name.trim() !== workspaceTitle
    return (
      <div className="pulse-hero__title-row" data-testid="pulse-header-breadcrumb">
        <span className="pulse-badge pulse-badge--accent">{workspaceTitle}</span>
        {showPulseName ? (
          <>
            <span className="pulse-hero__summary-sep" aria-hidden="true">/</span>
            <span>{activePulse.display_name}</span>
          </>
        ) : null}
      </div>
    )
  }, [activePulse, t])

  const headerCenter = useMemo(() => {
    if (!activePulse) return null
    const levelKey = AUTONOMY_NAME_KEYS[activePulse.autonomy_level] ?? 'pulse.autonomy.level2.name'
    return (
      <span
        className="orin-glass-pill pulse-badge"
        data-testid="pulse-header-autonomy-pill"
        title={t('pulse.autonomy.label')}
      >
        {`${activePulse.autonomy_level} · ${t(levelKey)}`}
      </span>
    )
  }, [activePulse, t])

  const headerRight = useMemo(
    () => (
      <div className="pulse-hero__actions">
        <button
          type="button"
          className="orin-glass-button orin-glass-button--primary pulse-hero__action-btn"
          data-testid="pulse-header-voice-button"
          disabled={!activePulse}
          onClick={handleTalkByVoice}
        >
          <svg
            width="14"
            height="14"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z" />
            <path d="M19 10v2a7 7 0 0 1-14 0v-2" />
            <line x1="12" y1="19" x2="12" y2="22" />
          </svg>
          <span>{t('pulse.workspace.talkByVoice')}</span>
        </button>
        <button
          type="button"
          className="orin-glass-button pulse-hero__action-btn"
          data-testid="pulse-header-customize-button"
          disabled={!activePulse}
          onClick={() => setStudioDrawerOpen(true)}
        >
          <span>{t('pulse.workspace.customize')}</span>
        </button>
      </div>
    ),
    [activePulse, handleTalkByVoice, t],
  )

  const shellSlots = useMemo(
    () =>
      inWorkspaceShell
        ? {
            hideVoiceButton: true,
            headerLeft,
            headerCenter,
            headerRight,
          }
        : null,
    [headerCenter, headerLeft, headerRight, inWorkspaceShell],
  )
  useWorkspaceShellSlots(shellSlots)

  return (
    <main
      className="pulse-workspace"
      data-testid="pulse-workspace-page"
      aria-label={t('pulse.workspace.title')}
    >
      <PulseSelectorBar
        pulses={pulses}
        activePulseId={activePulseId}
        onSelectPulse={handleSelectPulse}
        onNewPulse={() => setCreateModalOpen(true)}
        activeAutonomyLevel={activePulse?.autonomy_level}
        onChangeAutonomy={handleChangeAutonomy}
        autonomyDisabled={!activePulse || autonomyUpdating}
      />

      {notice ? (
        <div
          className={
            notice.tone === 'error'
              ? 'pulse-modal__error'
              : 'orin-glass-card pulse-feed__empty'
          }
          role={notice.tone === 'error' ? 'alert' : 'status'}
          data-testid="pulse-workspace-notice"
        >
          {t(notice.messageKey)}
        </div>
      ) : null}

      {activePulse ? (
        <>
          <PulseHeroBanner
            pulse={activePulse}
            pendingCount={
              initiatives.filter((item) =>
                item.state === 'awaiting_approval' || item.state === 'ready',
              ).length
            }
            activeObjectivesCount={objectives.filter((obj) => obj.status === 'active').length}
            isReflecting={isReflecting}
            statusUpdating={statusUpdating}
            onTalkByVoice={handleTalkByVoice}
            onOpenChat={handleOpenChat}
            onCheckInNow={() => void handleCheckInNow()}
            onToggleStatus={() => void handleToggleStatus()}
            onCustomize={() => setStudioDrawerOpen(true)}
          />

          <div className="pulse-workspace__grid">
            <PulseInitiativeFeed
              initiatives={initiatives}
              filter={feedFilter}
              onFilterChange={setFeedFilter}
              loading={feedLoading}
              loadingMore={loadingMore}
              nextCursor={feedNextCursor}
              onLoadMore={() => void handleLoadMore()}
              onDecide={handleDecideInitiative}
              onTalkAbout={handleTalkAboutInitiative}
              onOpenInCode={handleOpenInitiativeInCode}
            />

            <PulseObjectivesPanel
              key={activePulse.pulse_id}
              client={apiClient}
              pulseId={activePulse.pulse_id}
              objectives={objectives}
              onObjectivesChange={setObjectives}
            />
          </div>
        </>
      ) : (
        <div
          className="orin-glass-card pulse-feed__empty"
          role="status"
          data-testid="pulse-workspace-empty"
        >
          {pulsesLoading ? t('common.status.loading') : t('pulse.workspace.emptyStates.all')}
        </div>
      )}

      <CreatePulseModal
        isOpen={createModalOpen}
        client={apiClient}
        onClose={() => setCreateModalOpen(false)}
        onCreated={handlePulseCreated}
      />

      <PulseStudioDrawer
        isOpen={studioDrawerOpen}
        client={apiClient}
        pulse={activePulse}
        onClose={() => setStudioDrawerOpen(false)}
        onPulseUpdated={handlePulseUpdatedFromStudio}
        onPulseDeleted={handlePulseDeletedFromStudio}
        onStartVoice={handleStartVoiceFromStudio}
      />
    </main>
  )
}
