import { useCallback, useEffect, useMemo, useState, type JSX, type ReactNode } from 'react'
import { Outlet } from 'react-router-dom'
import { createBrowserApiClient, type ApiClient } from '../api/client'
import { CommandPalette } from '../components/CommandPalette'
import { OrinActivityCenter } from '../components/OrinActivityCenter'
import {
  WorkspaceNavigation,
  type WorkspaceNavigationConversationSummary,
} from '../features/projects/WorkspaceNavigation'
import { PreferencesModal, type PreferencesTab } from '../features/settings/PreferencesModal'
import { PinnedSessionTabs } from '../features/sessions/PinnedSessionTabs'
import { WorkspaceShellProvider, useWorkspaceShellContext } from './WorkspaceShellContext'

const SIDEBAR_COLLAPSED_STORAGE_KEY = 'orin.sidebar.collapsed'

export function readSidebarCollapsed(): boolean {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return false
    return window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY) === 'true'
  } catch {
    return false
  }
}

export function writeSidebarCollapsed(collapsed: boolean): void {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(SIDEBAR_COLLAPSED_STORAGE_KEY, collapsed ? 'true' : 'false')
    }
  } catch {
    // Ignore storage errors in restricted environments or when quota is exceeded
  }
}

export type WorkspaceShellProps = {
  headerLeft?: ReactNode
  headerCenter?: ReactNode
  headerRight?: ReactNode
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
  const { slots, setPortalHost } = useWorkspaceShellContext()
  const handleLeftHostRef = useCallback((el: HTMLDivElement | null) => setPortalHost('headerLeftEl', el), [setPortalHost])
  const handleCenterHostRef = useCallback((el: HTMLDivElement | null) => setPortalHost('headerCenterEl', el), [setPortalHost])
  const handleRightHostRef = useCallback((el: HTMLDivElement | null) => setPortalHost('headerRightEl', el), [setPortalHost])
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const [railCollapsed, setRailCollapsed] = useState<boolean>(() => readSidebarCollapsed())
  const [preferencesOpen, setPreferencesOpen] = useState<boolean>(defaultPreferencesOpen)
  const [preferencesTabOverride, setPreferencesTabOverride] = useState<PreferencesTab | null>(null)
  const preferencesTab: PreferencesTab = preferencesTabOverride ?? initialPreferencesTab
  const [internalChats, setInternalChats] = useState<WorkspaceNavigationConversationSummary[]>([])

  const toggleRail = useCallback(() => {
    setRailCollapsed((current) => {
      const next = !current
      writeSidebarCollapsed(next)
      return next
    })
  }, [])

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
      data-rail-collapsed={railCollapsed ? 'true' : 'false'}
    >
      {effectiveBackdrop}

      <aside
        className={`workspace-navigation${railCollapsed ? ' is-rail-collapsed' : ''}`}
        data-rail-collapsed={railCollapsed ? 'true' : 'false'}
      >
        <WorkspaceNavigation
          client={apiClient}
          onChatsChange={handleChatsChange}
          onNewConversation={effectiveOnNewConversation}
          onNewCodeConversation={effectiveOnNewCodeConversation}
          railCollapsed={railCollapsed}
          onToggleRail={toggleRail}
          onOpenPreferences={() => handleOpenPreferences()}
        />
      </aside>

      <div className="workspace-shell__canvas">
        <header className="canvas-header" data-testid="canvas-header">
          <div className="canvas-header__left" ref={handleLeftHostRef}>{effectiveHeaderLeft}</div>
          <div className="canvas-header__center" ref={handleCenterHostRef}>
            {slots.hasPortalHeaderCenter ? null : (effectiveHeaderCenter ?? <PinnedSessionTabs client={apiClient} />)}
          </div>
          <div className="canvas-header__right">
            <div className="contents" ref={handleRightHostRef}>{effectiveHeaderRight}</div>
            {!slots.hideVoiceButton && (
              <button
                type="button"
                className="canvas-header__voice-btn"
                data-testid={voiceTestId}
                onClick={() => {
                  if (effectiveOnStartVoice) {
                    effectiveOnStartVoice()
                    return
                  }
                  const friendBtn = document.querySelector<HTMLButtonElement>(
                    '[data-testid="sidebar-orin-friend-button"]',
                  )
                  friendBtn?.click()
                }}
                aria-label="Conversar por voz"
                title="Conversar por voz"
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
                <span>Conversar por voz</span>
              </button>
            )}
            <OrinActivityCenter
              client={apiClient}
              celebrating={slots.celebrating}
              activeConversationId={slots.activeConversationId}
              className="canvas-header__mascot"
            />
          </div>
        </header>
        <div className="canvas-stage">{children ?? <Outlet />}</div>
      </div>

      <div className="workspace-shell__palette-host">
        <CommandPalette conversations={effectiveChats} />
      </div>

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
    <WorkspaceShellProvider>
      <WorkspaceShellFrame {...props} />
    </WorkspaceShellProvider>
  )
}
