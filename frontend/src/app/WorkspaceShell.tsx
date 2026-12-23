import { useCallback, useEffect, useMemo, useRef, useState, type JSX, type ReactNode } from 'react'
import { LayoutGroup } from 'motion/react'
import { Outlet, useNavigate } from 'react-router-dom'
import { createBrowserApiClient, type ApiClient } from '../api/client'
import { CommandPalette } from '../components/CommandPalette'
import { OrinActivityCenter } from '../components/OrinActivityCenter'
import '../features/conversations/header/chatHeader.css'
import {
  WorkspaceNavigation,
  type WorkspaceNavigationConversationSummary,
} from '../features/projects/WorkspaceNavigation'
import { usePulseLive } from '../features/pulse/PulseLiveContext'
import { PulseToastHost } from '../features/pulse/PulseToastHost'
import { openPulseConversation } from '../features/pulse/pulseNavigation'
import { usePresenceHeartbeat } from '../features/realtime/usePresenceHeartbeat'
import { PreferencesModal, type PreferencesTab } from '../features/settings/PreferencesModal'
import { PinnedSessionTabs } from '../features/sessions/PinnedSessionTabs'
import { useSessionStore } from '../features/sessions/sessionStore'
import { useI18n } from '../i18n'
import { isKeyboardCaptureEvent } from '../features/keybindings/keyboardCapture'
import { useCustomThemeState } from '../features/themes/customThemeStore'
import { useTheme } from './ThemeContext'
import {
  WorkspaceShellProvider,
  readStoredSidebarCollapsed,
  useWorkspaceShellContext,
  writeStoredSidebarCollapsed,
} from './WorkspaceShellContext'

const SIDEBAR_COLLAPSED_STORAGE_KEY = 'orin.sidebar.collapsed'

function readExplicitSidebarChoice(): boolean | null {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return null
    const raw = window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY)
    if (raw === 'true') return true
    if (raw === 'false') return false
    return null
  } catch {
    return null
  }
}

export function readSidebarCollapsed(): boolean {
  return readStoredSidebarCollapsed()
}

export function writeSidebarCollapsed(collapsed: boolean): void {
  writeStoredSidebarCollapsed(collapsed)
}

export type WorkspaceShellProps = {
  headerLeft?: ReactNode
  headerCenter?: ReactNode
  headerRight?: ReactNode
  pinnedBar?: ReactNode
  children?: ReactNode
  client?: ApiClient
  chats?: WorkspaceNavigationConversationSummary[]
  onChatsChange?: (chats: WorkspaceNavigationConversationSummary[]) => void
  onNewConversation?: () => void
  onNewCodeConversation?: () => void
  onStartVoice?: () => void
  initialPreferencesTab?: PreferencesTab
  defaultPreferencesOpen?: boolean
  backdrop?: ReactNode
  className?: string
}

function WorkspaceShellFrame({
  headerLeft,
  headerCenter,
  headerRight,
  pinnedBar,
  children,
  client,
  chats,
  onChatsChange,
  onNewConversation,
  onNewCodeConversation,
  onStartVoice,
  initialPreferencesTab = 'appearance',
  defaultPreferencesOpen = false,
  backdrop,
  className,
}: WorkspaceShellProps): JSX.Element {
  const { t } = useI18n()
  const navigate = useNavigate()
  const { primaryPulse } = usePulseLive()
  const { themeSidebarInitial } = useTheme()
  const customTheme = useCustomThemeState()
  const { slots, setPortalHost, railCollapsed, toggleRail } = useWorkspaceShellContext()
  const [userSidebarChoice, setUserSidebarChoice] = useState<boolean | null>(() => readExplicitSidebarChoice())
  const prevContextRailRef = useRef(railCollapsed)

  useEffect(() => {
    if (prevContextRailRef.current !== railCollapsed) {
      prevContextRailRef.current = railCollapsed
      setUserSidebarChoice(readExplicitSidebarChoice())
    }
  }, [railCollapsed])

  const effectiveRailCollapsed =
    userSidebarChoice !== null
      ? userSidebarChoice
      : themeSidebarInitial === 'collapsed'
        ? true
        : railCollapsed

  const handleToggleRail = useCallback(() => {
    const next = !effectiveRailCollapsed
    setUserSidebarChoice(next)
    if (next !== railCollapsed) {
      toggleRail()
    } else {
      writeStoredSidebarCollapsed(next)
    }
  }, [effectiveRailCollapsed, railCollapsed, toggleRail])
  const handleLeftHostRef = useCallback((el: HTMLDivElement | null) => setPortalHost('headerLeftEl', el), [setPortalHost])
  const handleCenterHostRef = useCallback((el: HTMLDivElement | null) => setPortalHost('headerCenterEl', el), [setPortalHost])
  const handleRightHostRef = useCallback((el: HTMLDivElement | null) => setPortalHost('headerRightEl', el), [setPortalHost])
  const handlePinnedBarHostRef = useCallback((el: HTMLDivElement | null) => setPortalHost('pinnedBarEl', el), [setPortalHost])
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  usePresenceHeartbeat({
    client: apiClient,
    activeConversationId: slots.activeConversationId ?? null,
  })
  const [preferencesOpen, setPreferencesOpen] = useState<boolean>(defaultPreferencesOpen)
  const [preferencesTabOverride, setPreferencesTabOverride] = useState<PreferencesTab | null>(null)
  const preferencesTab: PreferencesTab = preferencesTabOverride ?? initialPreferencesTab
  const [internalChats, setInternalChats] = useState<WorkspaceNavigationConversationSummary[]>([])

  const handleChatsChange = useCallback(
    (nextChats: WorkspaceNavigationConversationSummary[]) => {
      setInternalChats(nextChats)
      onChatsChange?.(nextChats)
    },
    [onChatsChange],
  )

  const handleOpenPreferences = useCallback((tab?: PreferencesTab) => {
    setPreferencesTabOverride(tab ?? null)
    setPreferencesOpen(true)
  }, [])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (isKeyboardCaptureEvent(event)) return
      if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key === ',') {
        event.preventDefault()
        setPreferencesOpen((current) => !current)
      }
    }
    const onOpenPreferencesEvent = (event: Event) => {
      const custom = event as CustomEvent<{ tab?: PreferencesTab }>
      handleOpenPreferences(custom.detail?.tab)
    }
    window.addEventListener('keydown', onKeyDown)
    window.addEventListener('orin:open-preferences', onOpenPreferencesEvent)
    return () => {
      window.removeEventListener('keydown', onKeyDown)
      window.removeEventListener('orin:open-preferences', onOpenPreferencesEvent)
    }
  }, [handleOpenPreferences])

  const effectiveChats = chats ?? internalChats
  const effectiveHeaderLeft = slots.headerLeft ?? headerLeft
  const effectiveHeaderCenter = slots.headerCenter ?? headerCenter
  const effectiveHeaderRight = slots.headerRight ?? headerRight
  const effectivePinnedBar = slots.pinnedBar ?? pinnedBar
  const sessionStore = useSessionStore()
  const hasPinnedSessions = sessionStore.pinned.some((item) => !sessionStore.hidden.includes(item.id))
  const effectiveBackdrop = slots.backdrop ?? backdrop
  const effectiveOnNewConversation = slots.onNewConversation ?? onNewConversation
  const effectiveOnNewCodeConversation = slots.onNewCodeConversation ?? onNewCodeConversation
  const effectiveOnStartVoice = slots.onStartVoice ?? onStartVoice
  const effectiveClassName = [className, slots.shellClassName].filter(Boolean).join(' ')
  const voiceTestId = slots.voiceButtonTestId ?? 'topbar-voice-button'

  return (
    <div
      className={`workspace-shell${effectiveClassName ? ` ${effectiveClassName}` : ''}`}
      data-testid="workspace-shell"
      data-rail-collapsed={effectiveRailCollapsed ? 'true' : 'false'}
    >
      {effectiveBackdrop}

      <aside
        className={`workspace-navigation${effectiveRailCollapsed ? ' is-rail-collapsed' : ''}`}
        data-rail-collapsed={effectiveRailCollapsed ? 'true' : 'false'}
      >
        <WorkspaceNavigation
          client={apiClient}
          onChatsChange={handleChatsChange}
          onNewConversation={effectiveOnNewConversation}
          onNewCodeConversation={effectiveOnNewCodeConversation}
          railCollapsed={effectiveRailCollapsed}
          onToggleRail={handleToggleRail}
          onOpenPreferences={() => handleOpenPreferences()}
        />
      </aside>

      <div className="workspace-shell__canvas">
        {customTheme.active && (
          <>
            <div
              className="orin-theme-sticker orin-theme-sticker--top-right"
              data-testid="theme-sticker-top-right"
              aria-hidden="true"
            />
            <div
              className="orin-theme-sticker orin-theme-sticker--bottom-right"
              data-testid="theme-sticker-bottom-right"
              aria-hidden="true"
            />
          </>
        )}
        <header className="canvas-header canvas-header--glass" data-testid="canvas-header">
          <div className="canvas-header__left" ref={handleLeftHostRef}>{effectiveHeaderLeft}</div>
          <div className="canvas-header__center" ref={handleCenterHostRef}>
            {slots.hasPortalHeaderCenter ? null : effectiveHeaderCenter}
          </div>
          <div className="canvas-header__right">
            <div className="contents" ref={handleRightHostRef}>{effectiveHeaderRight}</div>
            {!slots.hideVoiceButton && (
              <button
                type="button"
                className="canvas-header__voice-btn orin-glass-pill"
                data-testid={voiceTestId}
                onClick={() => {
                  if (effectiveOnStartVoice) {
                    effectiveOnStartVoice()
                    return
                  }
                  void openPulseConversation(apiClient, navigate, {
                    primaryPulseId: primaryPulse?.pulse_id,
                    liveVoice: true,
                  })
                }}
                aria-label={t('header.modeSwitch.switchToVoice')}
                title={t('header.modeSwitch.switchToVoice')}
              >
                <svg
                  className="canvas-header__voice-icon"
                  viewBox="0 0 16 16"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.6"
                  aria-hidden="true"
                >
                  <path d="M3 6.5v3M5.5 4.5v7M8 3v10M10.5 5v6M13 6.5v3" strokeLinecap="round" />
                </svg>
                <span>{t('header.modeSwitch.voice')}</span>
              </button>
            )}
            <OrinActivityCenter
              client={apiClient}
              celebrating={slots.celebrating}
              activeConversationId={slots.activeConversationId}
              liveVoiceOpen={slots.liveVoiceOpen}
              className="canvas-header__mascot"
            />
          </div>
        </header>
        <div
          className="canvas-pinned-bar"
          data-testid="canvas-pinned-bar"
          ref={handlePinnedBarHostRef}
        >
          {slots.hasPortalPinnedBar
            ? null
            : (effectivePinnedBar ?? (hasPinnedSessions ? <PinnedSessionTabs client={apiClient} /> : null))}
        </div>
        <div className="canvas-stage">{children ?? <Outlet />}</div>
      </div>

      <div className="workspace-shell__palette-host">
        <CommandPalette conversations={effectiveChats} />
      </div>

      <PulseToastHost client={apiClient} />

      <PreferencesModal
        open={preferencesOpen}
        initialTab={preferencesTab}
        onClose={() => setPreferencesOpen(false)}
        client={apiClient}
      />
    </div>
  )
}

export function WorkspaceShell(props: WorkspaceShellProps): JSX.Element {
  return (
    <LayoutGroup id="orin-pulse-avatar">
      <WorkspaceShellProvider>
        <WorkspaceShellFrame {...props} />
      </WorkspaceShellProvider>
    </LayoutGroup>
  )
}
