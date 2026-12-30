import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, NavLink, useLocation, useNavigate } from 'react-router-dom'
import { ApiClient, createBrowserApiClient } from '../../api/client'
import { isPulseOrFriendMode, listConversations, type Conversation, type ConversationMode } from '../../api/conversations'
import { createProject, listProjectSidebar, type ProjectSidebarItem } from '../../api/projects'
import { inspectNewWorkspaceFolder } from '../../api/workspace'
import { useTheme } from '../../app/ThemeContext'
import { useUserPreferences } from '../../app/UserPreferencesContext'
import { Brand } from '../../components/Brand'
import { PulseAvatar, resolvePulseAvatarIdentity } from '../../components/PulseAvatar'
import { DEFAULT_UI_LOCALE, translate, useI18n, type TranslateFn, type TranslationKey } from '../../i18n'
import { ProfileMenu } from '../auth/ProfileMenu'
import { isKeyboardCaptureEvent } from '../keybindings/keyboardCapture'
import { usePulseLive } from '../pulse/PulseLiveContext'
import { derivePulseSemanticState } from '../pulse/pulseNavigation'
import { SessionActionsHost } from '../sessions/SessionActionsHost'
import { SessionContextMenu, useSessionMenu } from '../sessions/SessionContextMenu'
import { SessionNavRow } from '../sessions/SessionNavRow'
import { ACTIVE_SESSION_STATES, syncSessions, useSessionStore, type SessionLiveInfo } from '../sessions/sessionStore'
import { resolveSessionActivity, useWatchSessionsBackgroundActivity } from '../sessions/sessionBackgroundActivity'
import { setVisibleInterval } from '../../lib/visibleInterval'
import { parseServerTime } from '../../lib/serverTime'

export type WorkspaceNavigationConversationSummary = Pick<Conversation, 'conversation_id' | 'title' | 'state'> & {
  mode?: ConversationMode
  updated_at?: string | null
  orin_pc_linked?: boolean
}

export type WorkspaceNavigationProps = {
  client?: ApiClient
  onChatsChange?: (chats: WorkspaceNavigationConversationSummary[]) => void
  onNewConversation?: () => void
  onNewCodeConversation?: () => void
  onOpenOrinFriend?: () => void
  isOrinFriendActive?: boolean
  friendBondStage?: string
  railCollapsed?: boolean
  onToggleRail?: () => void
  onOpenPreferences?: () => void
  initialView?: 'chats' | 'projects'
  hideProjectChatSublist?: boolean
}

const SIDEBAR_COLLAPSED_STORAGE_KEY = 'orin.sidebar.collapsed'

function readStoredCollapsed(): boolean {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return false
    return window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY) === 'true'
  } catch {
    return false
  }
}

function writeStoredCollapsed(collapsed: boolean): void {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(SIDEBAR_COLLAPSED_STORAGE_KEY, collapsed ? 'true' : 'false')
    }
  } catch {
    // Ignore storage failures in restricted contexts
  }
}

function readStoredView(): 'chats' | 'projects' {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return 'chats'
    return window.localStorage.getItem('agentos.navigation-view') === 'projects' ? 'projects' : 'chats'
  } catch {
    return 'chats'
  }
}

function readStoredCollapsedProjects(): Set<string> {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return new Set()
    const raw = window.localStorage.getItem('agentos.collapsed-projects')
    if (!raw) return new Set()
    const parsed = JSON.parse(raw)
    return Array.isArray(parsed) ? new Set(parsed.filter((item): item is string => typeof item === 'string')) : new Set()
  } catch {
    return new Set()
  }
}

function detectApplePlatform(): boolean {
  if (typeof navigator === 'undefined') return false
  const nav = navigator as Navigator & { userAgentData?: { platform?: string } }
  const platform = nav.userAgentData?.platform ?? navigator.platform ?? navigator.userAgent ?? ''
  return /mac|iphone|ipad|ipod/i.test(platform)
}

export function formatRelativeShort(
  isoDate?: string | null,
  t: TranslateFn = (key, params) => translate(DEFAULT_UI_LOCALE, key, params),
): string {
  if (!isoDate) return t('common.time.justNow')
  const ts = parseServerTime(isoDate)
  if (!Number.isFinite(ts)) return t('common.time.justNow')
  const diffMs = Math.max(0, Date.now() - ts)
  const mins = Math.floor(diffMs / 60000)
  if (mins < 1) return t('common.time.justNow')
  if (mins < 60) return t('common.time.minutesAgo', { count: mins })
  const hours = Math.floor(mins / 60)
  if (hours < 24) return t('common.time.hoursAgo', { count: hours })
  const days = Math.floor(hours / 24)
  return t('common.time.daysAgo', { count: days })
}

function ModeBadge({
  mode,
  conversationId,
  t,
}: {
  mode?: ConversationMode
  conversationId: string
  t: TranslateFn
}) {
  if (isPulseOrFriendMode(mode)) {
    return (
      <span
        className="project-navigation__mode-icon project-navigation__mode-icon--friend project-navigation__mode-icon--xs"
        title={t('common.nav.pulse')}
        data-testid={`conversation-mode-icon-${conversationId}`}
        data-mode={mode}
        aria-hidden="true"
      >
        ◈
      </span>
    )
  }
  if (mode === 'code') {
    return (
      <span
        className="project-navigation__mode-icon project-navigation__mode-icon--code project-navigation__mode-icon--xs"
        title={t('common.nav.newCode')}
        data-testid={`conversation-mode-icon-${conversationId}`}
        data-mode="code"
        aria-hidden="true"
      >
        &gt;_
      </span>
    )
  }
  return (
    <span
      className="project-navigation__mode-icon project-navigation__mode-icon--chat inline-flex shrink-0 items-center justify-center text-[var(--orin-text-muted)]"
      title={t('header.modeSwitch.chat')}
      data-testid={`conversation-mode-icon-${conversationId}`}
      data-mode="chat"
      aria-hidden="true"
    >
      <svg className="h-3.5 w-3.5" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
        <path d="M2.5 3.5h11a1 1 0 0 1 1 1v6a1 1 0 0 1-1 1H6l-3.5 2.5v-2.5a1 1 0 0 1-1-1v-6a1 1 0 0 1 1-1Z" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    </span>
  )
}

export function WorkspaceNavigation({
  client,
  onChatsChange,
  onNewConversation,
  onNewCodeConversation,
  railCollapsed,
  onToggleRail,
  onOpenPreferences,
  initialView,
  hideProjectChatSublist = false,
}: WorkspaceNavigationProps) {
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const navigate = useNavigate()
  const location = useLocation()
  const reduced = useReducedMotion()
  const { resolvedTheme, cycleMode } = useTheme()
  const { t } = useI18n()
  const { resolvedExperienceMode, markDeveloperSignal } = useUserPreferences()
  const { primaryPulse, totalPendingCount } = usePulseLive()
  const primaryPulseIdentity = useMemo(
    () =>
      resolvePulseAvatarIdentity(
        primaryPulse?.mascot_family ?? 'orb',
        primaryPulse?.mascot_preset ?? 'aura',
      ),
    [primaryPulse?.mascot_family, primaryPulse?.mascot_preset],
  )
  const isDeveloperMode = resolvedExperienceMode === 'developer'
  const [internalCollapsed, setInternalCollapsed] = useState<boolean>(() => readStoredCollapsed())
  const isRailCollapsed = railCollapsed !== undefined ? railCollapsed : internalCollapsed

  const [chats, setChats] = useState<WorkspaceNavigationConversationSummary[]>([])
  const [projects, setProjects] = useState<ProjectSidebarItem[]>([])
  const [creatingProject, setCreatingProject] = useState(false)
  const [projectName, setProjectName] = useState('')
  const [projectDescription, setProjectDescription] = useState('')
  const [projectWorkspacePath, setProjectWorkspacePath] = useState('')
  const [pickingProjectFolder, setPickingProjectFolder] = useState(false)
  const [projectPickerNoticeKey, setProjectPickerNoticeKey] = useState<TranslationKey | null>(null)
  const [errorKey, setErrorKey] = useState<TranslationKey | null>(null)
  const [mobileOpen, setMobileOpen] = useState(false)
  const [view, setView] = useState<'chats' | 'projects'>(() => initialView ?? readStoredView())
  const [collapsed, setCollapsed] = useState<Set<string>>(() => readStoredCollapsedProjects())

  const paletteShortcut = useMemo(() => (detectApplePlatform() ? '⌘K' : 'Ctrl+K'), [])
  const sessionStore = useSessionStore()
  const { menu: sessionMenu, open: openSessionMenu, close: closeSessionMenu } = useSessionMenu('nav')
  // Sessions waiting out the "Desfazer" window are already gone from the person's point of view.
  const visibleChats = useMemo(() => chats.filter((chat) => !sessionStore.hidden.includes(chat.conversation_id)), [chats, sessionStore.hidden])
  const visibleProjects = useMemo(() => (
    sessionStore.hidden.length === 0
      ? projects
      : projects.map((project) => ({ ...project, chats: project.chats.filter((chat) => !sessionStore.hidden.includes(chat.conversation_id)) }))
  ), [projects, sessionStore.hidden])
  const activeConversationId = useMemo(() => {
    const chatMatch = location.pathname.match(/\/chats\/([^/]+)/)
    if (chatMatch?.[1]) {
      try {
        return decodeURIComponent(chatMatch[1])
      } catch {
        return chatMatch[1]
      }
    }
    if (location.pathname === '/orin-pc' || location.pathname.startsWith('/orin-pc/')) {
      return new URLSearchParams(location.search).get('conversation')
    }
    return null
  }, [location.pathname, location.search])
  const visibleConversationIds = useMemo(() => {
    const ids = new Set<string>()
    for (const chat of visibleChats) {
      ids.add(chat.conversation_id)
    }
    if (!hideProjectChatSublist) {
      for (const project of visibleProjects) {
        if (collapsed.has(project.project_id)) continue
        for (const chat of project.chats) {
          ids.add(chat.conversation_id)
        }
      }
    }
    return Array.from(ids)
  }, [visibleChats, visibleProjects, collapsed, hideProjectChatSublist])
  useWatchSessionsBackgroundActivity(apiClient, visibleConversationIds, { activeConversationId })

  const locationKey = `${location.pathname}${location.search}`
  const [previousLocationKey, setPreviousLocationKey] = useState(locationKey)
  if (locationKey !== previousLocationKey) {
    setPreviousLocationKey(locationKey)
    if (mobileOpen) {
      setMobileOpen(false)
    }
  }

  useEffect(() => {
    if (!mobileOpen) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (isKeyboardCaptureEvent(event)) return
      if (event.key === 'Escape') {
        event.preventDefault()
        setMobileOpen(false)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [mobileOpen])

  const handleToggleRail = useCallback(() => {
    if (onToggleRail) {
      onToggleRail()
      return
    }
    setInternalCollapsed((current) => {
      const next = !current
      writeStoredCollapsed(next)
      return next
    })
  }, [onToggleRail])

  function changeView(next: 'chats' | 'projects') {
    setView(next)
    try {
      localStorage.setItem('agentos.navigation-view', next)
    } catch {
      // Ignore storage errors
    }
  }

  function toggleProject(id: string) {
    setCollapsed((current) => {
      const next = new Set(current)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      try {
        localStorage.setItem('agentos.collapsed-projects', JSON.stringify([...next]))
      } catch {
        // Ignore storage errors
      }
      return next
    })
  }

  const activeProjectId = location.pathname.match(/^\/projects\/([^/]+)/)?.[1]
  const isHomeActive = location.pathname === '/'
  const isLibraryActive =
    location.pathname.startsWith('/library') ||
    location.pathname.startsWith('/memory') ||
    location.pathname.startsWith('/settings/skills') ||
    location.pathname.startsWith('/settings/plugins') ||
    location.pathname.startsWith('/settings/memory')
  const isIntegrationsActive =
    location.pathname.startsWith('/integrations') ||
    location.pathname.startsWith('/connections') ||
    location.pathname.startsWith('/settings/providers') ||
    location.pathname.startsWith('/settings/mcp') ||
    location.pathname.startsWith('/settings/vision')
  const isOrinPcActive = location.pathname === '/orin-pc' || location.pathname.startsWith('/orin-pc/')
  const isSchedulesActive = location.pathname.startsWith('/schedules')
  const isPipelinesActive = location.pathname.startsWith('/pipelines') || /^\/projects\/[^/]+\/pipelines/.test(location.pathname)
  const isSettingsActive =
    location.pathname === '/settings' ||
    location.pathname.startsWith('/settings/general') ||
    location.pathname.startsWith('/settings/permissions') ||
    location.pathname.startsWith('/settings/trusted-folders')

  const mountedRef = useRef(true)
  const inFlightRef = useRef(false)
  const pendingReloadRef = useRef(false)
  const reloadGenRef = useRef(0)
  const onChatsChangeRef = useRef(onChatsChange)
  const latestReloadRef = useRef<() => Promise<void>>(() => Promise.resolve())

  useEffect(() => {
    onChatsChangeRef.current = onChatsChange
  }, [onChatsChange])

  const reload = useCallback(async () => {
    if (inFlightRef.current) {
      pendingReloadRef.current = true
      return
    }
    const gen = reloadGenRef.current
    inFlightRef.current = true
    pendingReloadRef.current = false
    try {
      const [conversationList, sidebar] = await Promise.all([listConversations(apiClient), listProjectSidebar(apiClient)])
      if (!mountedRef.current || gen !== reloadGenRef.current) return
      const nextChats = Array.isArray(conversationList?.items) ? conversationList.items : []
      const nextProjects = Array.isArray(sidebar?.items) ? sidebar.items : []
      setChats(nextChats)
      onChatsChangeRef.current?.(nextChats)
      setProjects(nextProjects)
      const live: SessionLiveInfo[] = [
        ...nextChats.map((chat) => ({ id: chat.conversation_id, title: chat.title, mode: chat.mode, state: chat.state, projectId: null })),
        ...nextProjects.flatMap((project) => project.chats.map((chat) => ({
          id: chat.conversation_id, title: chat.title, mode: chat.mode, state: chat.state, projectId: project.project_id,
        }))),
      ]
      // Both lists are complete, so a pinned tab missing from them was deleted elsewhere.
      syncSessions(live, { complete: Array.isArray(conversationList?.items) && Array.isArray(sidebar?.items) })
    } finally {
      if (gen === reloadGenRef.current) {
        inFlightRef.current = false
        if (pendingReloadRef.current && mountedRef.current) {
          pendingReloadRef.current = false
          void latestReloadRef.current().catch(() => undefined)
        }
      }
    }
  }, [apiClient])

  const activeSessionCount = useMemo(() => {
    const activeIds = new Set<string>()
    for (const chat of chats) {
      const activity = resolveSessionActivity(chat.conversation_id, chat.state, sessionStore)
      if (ACTIVE_SESSION_STATES.has(activity.state) || activity.hasBackgroundWork) {
        activeIds.add(chat.conversation_id)
      }
    }
    for (const project of projects) {
      for (const chat of project.chats) {
        const activity = resolveSessionActivity(chat.conversation_id, chat.state, sessionStore)
        if (ACTIVE_SESSION_STATES.has(activity.state) || activity.hasBackgroundWork) {
          activeIds.add(chat.conversation_id)
        }
      }
    }
    return activeIds.size
  }, [chats, projects, sessionStore])

  useEffect(() => {
    latestReloadRef.current = reload
    mountedRef.current = true
    reloadGenRef.current += 1
    inFlightRef.current = false
    pendingReloadRef.current = false
    const gen = reloadGenRef.current
    let active = true
    queueMicrotask(() => {
      if (!mountedRef.current || gen !== reloadGenRef.current) return
      void reload().catch(() => {
        if (active && mountedRef.current && gen === reloadGenRef.current) {
          setErrorKey('common.errors.loadFailed')
        }
      })
    })
    const onUpdated = () => {
      void latestReloadRef.current().catch(() => undefined)
    }
    window.addEventListener('orin:projects-updated', onUpdated)
    window.addEventListener('orin:conversations-updated', onUpdated)
    return () => {
      active = false
      mountedRef.current = false
      reloadGenRef.current += 1
      inFlightRef.current = false
      pendingReloadRef.current = false
      window.removeEventListener('orin:projects-updated', onUpdated)
      window.removeEventListener('orin:conversations-updated', onUpdated)
    }
  }, [reload])

  useEffect(() => {
    if (activeSessionCount === 0) {
      if (typeof document === 'undefined') return
      const onVisibilityChange = () => {
        if (document.visibilityState === 'visible') {
          void reload().catch(() => undefined)
        }
      }
      document.addEventListener('visibilitychange', onVisibilityChange)
      return () => document.removeEventListener('visibilitychange', onVisibilityChange)
    }
    return setVisibleInterval(() => {
      void reload().catch(() => undefined)
    }, 3000)
  }, [activeSessionCount, reload])

  useEffect(() => {
    if (!creatingProject) return
    function handleKeyDown(event: KeyboardEvent) {
      if (isKeyboardCaptureEvent(event)) return
      if (event.key === 'Escape') {
        event.stopPropagation()
        setCreatingProject(false)
      }
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  }, [creatingProject])

  async function handlePickProjectFolder() {
    if (pickingProjectFolder) return
    setPickingProjectFolder(true)
    setProjectPickerNoticeKey(null)
    try {
      const outcome = await inspectNewWorkspaceFolder(apiClient, null)
      if (outcome.kind === 'cancelled') return
      if (outcome.kind === 'unavailable') {
        setProjectPickerNoticeKey('common.errors.generic')
        return
      }
      setProjectWorkspacePath(outcome.path)
    } catch {
      setProjectPickerNoticeKey('common.errors.loadFailed')
    } finally {
      setPickingProjectFolder(false)
    }
  }

  async function submitProject() {
    if (!projectName.trim()) return
    try {
      const trimmedWorkspace = projectWorkspacePath.trim()
      await createProject(apiClient, {
        name: projectName,
        description: projectDescription,
        ...(trimmedWorkspace
          ? { workspace_path: trimmedWorkspace, workspace_acknowledged_risk: true }
          : {}),
      })
      setProjectName('')
      setProjectDescription('')
      setProjectWorkspacePath('')
      setProjectPickerNoticeKey(null)
      setCreatingProject(false)
      setErrorKey(null)
      await reload()
    } catch {
      setErrorKey('common.nav.createProjectError')
    }
  }

  const handleNewChat = useCallback(() => {
    setMobileOpen(false)
    if (onNewConversation) {
      onNewConversation()
      return
    }
    navigate('/?mode=chat')
  }, [navigate, onNewConversation])

  const handleNewCode = useCallback(() => {
    setMobileOpen(false)
    markDeveloperSignal()
    if (onNewCodeConversation) {
      onNewCodeConversation()
      return
    }
    navigate('/?mode=code')
  }, [markDeveloperSignal, navigate, onNewCodeConversation])

  const openCommandPalette = useCallback(() => {
    setMobileOpen(false)
    document.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'k', ctrlKey: true, metaKey: true, bubbles: true }),
    )
  }, [])

  const handleOpenPreferences = useCallback(() => {
    setMobileOpen(false)
    if (onOpenPreferences) {
      onOpenPreferences()
      return
    }
    navigate('/settings')
  }, [navigate, onOpenPreferences])

  return (
    <>
      <button
        type="button"
        className="workspace-navigation__mobile-trigger"
        aria-label={mobileOpen ? t('common.nav.closeNavigation') : t('common.nav.openNavigation')}
        aria-expanded={mobileOpen}
        aria-controls="workspace-navigation-drawer"
        data-testid="mobile-navigation-trigger"
        onClick={() => setMobileOpen((current) => !current)}
      >
        <span aria-hidden="true">☰</span>
        <span className="workspace-navigation__mobile-trigger-label">{t('common.a11y.openMenu')}</span>
      </button>

      {mobileOpen && (
        <div
          className="workspace-navigation__backdrop"
          data-testid="mobile-navigation-backdrop"
          aria-hidden="true"
          onClick={() => setMobileOpen(false)}
        />
      )}

      <nav
        id="workspace-navigation-drawer"
        className={`${mobileOpen ? 'project-navigation is-mobile-open' : 'project-navigation'}${isRailCollapsed ? ' is-rail-collapsed' : ''}`}
        data-rail-collapsed={isRailCollapsed ? 'true' : 'false'}
        aria-label={t('common.nav.conversationsAndProjects')}
      >
        <header className="project-navigation__header">
          <div className="project-navigation__brand-row">
            <Brand to="/" />
          </div>
          <div className="project-navigation__header-controls">
            {activeSessionCount > 0 && (
              <span
                className="project-navigation__active-badge project-navigation__active-badge--compact"
                data-testid="sidebar-active-sessions-badge"
                data-active-count={activeSessionCount}
                aria-label={t('common.nav.activeSessions', { count: activeSessionCount })}
                title={t('common.nav.activeSessions', { count: activeSessionCount })}
              >
                <span className="inline-block h-1.5 w-1.5 rounded-full bg-[var(--orin-success)] animate-pulse" aria-hidden="true" />
                <span className="project-navigation__rail-hide" aria-hidden="true">{activeSessionCount}</span>
                <span className="visually-hidden">
                  {t('common.nav.activeSessions', { count: activeSessionCount })}
                </span>
              </span>
            )}
            <span className="project-navigation__count visually-hidden" aria-label={String(chats.length + projects.length)}>
              {chats.length + projects.length}
            </span>
            <button
              type="button"
              className="project-navigation__rail-toggle"
              onClick={openCommandPalette}
              title={`${t('common.nav.searchConversations')} (${paletteShortcut})`}
              aria-label={`${t('common.nav.searchConversations')} (${paletteShortcut})`}
            >
              <svg
                className="project-navigation__search-icon h-4 w-4"
                data-testid="sidebar-search-icon"
                viewBox="0 0 16 16"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.5"
                aria-hidden="true"
              >
                <circle cx="7" cy="7" r="4.25" />
                <path d="M10.25 10.25 13.5 13.5" strokeLinecap="round" />
              </svg>
            </button>
            <button
              type="button"
              className="project-navigation__rail-toggle"
              data-testid="sidebar-rail-toggle"
              aria-expanded={!isRailCollapsed}
              aria-label={isRailCollapsed ? t('common.nav.expandSidebar') : t('common.nav.collapseSidebar')}
              title={isRailCollapsed ? t('common.nav.expandSidebar') : t('common.nav.collapseSidebar')}
              onClick={handleToggleRail}
            >
              <svg className="h-4 w-4" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
                <rect x="2" y="2.5" width="12" height="11" rx="2" />
                <path d="M6 2.5v11" />
              </svg>
            </button>
            {mobileOpen && (
              <button
                type="button"
                className="project-navigation__close-mobile"
                aria-label={t('common.actions.close')}
                onClick={() => setMobileOpen(false)}
              >
                ✕
              </button>
            )}
          </div>
        </header>

        <div className="project-navigation__cta-primary mb-2.5" role="group" aria-label={t('common.nav.newChat')}>
          <button
            type="button"
            data-testid="sidebar-new-chat"
            onClick={handleNewChat}
            title={t('common.nav.newChat')}
            className="project-navigation__new-conversation-btn"
          >
            <span className="project-navigation__new-conversation-plus" aria-hidden="true">+</span>
            <span className="project-navigation__rail-hide">{t('common.nav.newChat')}</span>
          </button>
          <button
            type="button"
            data-testid="sidebar-new-code"
            onClick={handleNewCode}
            title={t('common.nav.newCode')}
            className={isDeveloperMode ? 'orin-glass-pill project-navigation__new-code-btn' : 'visually-hidden'}
          >
            <span className="project-navigation__new-code-icon" aria-hidden="true">&gt;_</span>
            <span className="project-navigation__rail-hide">{t('common.nav.newCode')}</span>
          </button>
        </div>

        <div className="project-navigation__primary-nav" role="group" aria-label={t('common.nav.home')}>
          <Link
            to="/"
            onClick={() => setMobileOpen(false)}
            aria-current={isHomeActive ? 'page' : undefined}
            className={`project-navigation__hub-link${isHomeActive ? ' is-active' : ''}`}
            title={t('common.nav.home')}
          >
            <span className="project-navigation__hub-icon" aria-hidden="true">
              <svg className="h-4 w-4" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
                <path d="M2.5 6.8 8 2.25l5.5 4.55v5.7a1 1 0 0 1-1 1h-3v-4h-3v4h-3a1 1 0 0 1-1-1v-5.7Z" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </span>
            <span className="project-navigation__hub-label">{t('common.nav.home')}</span>
          </Link>

          <NavLink
            to="/pulse"
            onClick={() => setMobileOpen(false)}
            data-testid="sidebar-pulse-link"
            title={t('common.nav.pulse')}
            className={({ isActive }) =>
              `project-navigation__hub-link project-navigation__hub-link--pulse${isActive ? ' is-active' : ''}`
            }
          >
            <span className="project-navigation__hub-icon" aria-hidden="true">
              <PulseAvatar
                family={primaryPulseIdentity.family}
                preset={primaryPulseIdentity.preset}
                config={primaryPulse?.mascot_config}
                state={derivePulseSemanticState(primaryPulse)}
                size={22}
                decorative
              />
            </span>
            <span className="project-navigation__hub-label">{t('common.nav.pulse')}</span>
            {totalPendingCount > 0 ? (
              <span
                className="project-navigation__pulse-badge"
                data-testid="sidebar-pulse-badge"
                aria-label={t('common.nav.pulsePendingBadge', { count: totalPendingCount })}
              >
                {totalPendingCount}
              </span>
            ) : null}
          </NavLink>

          <Link
            to="/orin-pc"
            onClick={() => setMobileOpen(false)}
            data-testid="sidebar-orin-pc-link"
            aria-current={isOrinPcActive ? 'page' : undefined}
            aria-label={t('common.nav.orinPc')}
            className={`project-navigation__hub-link${isOrinPcActive ? ' is-active' : ''}`}
            title={t('common.nav.orinPc')}
          >
            <span className="project-navigation__hub-icon" aria-hidden="true">
              <svg className="h-4 w-4" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
                <rect x="2" y="2.75" width="12" height="8.5" rx="1.5" />
                <path d="M5.75 13.25h4.5M8 11.25v2" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </span>
            <span className="project-navigation__hub-label">{t('common.nav.orinPc')}</span>
          </Link>

          <Link
            to="/schedules"
            onClick={() => setMobileOpen(false)}
            aria-current={isSchedulesActive ? 'page' : undefined}
            aria-label={t('common.nav.schedules')}
            className={`project-navigation__hub-link${isSchedulesActive ? ' is-active' : ''}`}
            title={t('common.nav.schedules')}
          >
            <span className="project-navigation__hub-icon" aria-hidden="true">
              <svg className="h-4 w-4" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
                <rect x="2.25" y="3.25" width="11.5" height="10.5" rx="1.75" />
                <path d="M5.25 2v2.25M10.75 2v2.25M2.25 6.25h11.5M6.25 9.75l1.35 1.35 2.4-2.4" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </span>
            <span className="project-navigation__hub-label">{t('common.nav.schedules')}</span>
          </Link>

          <Link
            to={activeProjectId ? `/projects/${encodeURIComponent(activeProjectId)}/pipelines` : '/pipelines'}
            onClick={() => setMobileOpen(false)}
            aria-current={isPipelinesActive ? 'page' : undefined}
            aria-label={t('common.nav.pipelines')}
            className={`project-navigation__hub-link${isPipelinesActive ? ' is-active' : ''}`}
            title={t('common.nav.pipelines')}
          >
            <span className="project-navigation__hub-icon" aria-hidden="true">
              <svg className="h-4 w-4" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
                <rect x="1.75" y="2.5" width="4" height="3.5" rx="1" />
                <rect x="10.25" y="2.5" width="4" height="3.5" rx="1" />
                <rect x="6" y="10" width="4" height="3.5" rx="1" />
                <path d="M5.75 4.25h4.5M3.75 6v2.25a1 1 0 0 0 1 1H8M12.25 6v2.25a1 1 0 0 1-1 1H8" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </span>
            <span className="project-navigation__hub-label">{t('common.nav.pipelines')}</span>
          </Link>
        </div>

        <div className="project-navigation__tabs project-navigation__rail-hide" role="tablist" aria-label={t('common.nav.chats')}>
          <button
            type="button"
            role="tab"
            aria-label={t('common.nav.chats')}
            aria-selected={view === 'chats'}
            aria-controls="navigation-chats"
            onClick={() => changeView('chats')}
          >
            <svg
              className="project-navigation__tab-icon"
              data-testid="sidebar-tab-icon-chats"
              viewBox="0 0 16 16"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.5"
              aria-hidden="true"
            >
              <path
                d="M2.5 3.5h11a1 1 0 0 1 1 1v6a1 1 0 0 1-1 1H6l-3.5 2.5v-2.5a1 1 0 0 1-1-1v-6a1 1 0 0 1 1-1Z"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
            <span>{t('common.nav.chats')}</span>
            <small>{visibleChats.length}</small>
          </button>
          <button
            type="button"
            role="tab"
            aria-label={t('common.nav.projects')}
            aria-selected={view === 'projects'}
            aria-controls="navigation-projects"
            onClick={() => changeView('projects')}
          >
            <svg
              className="project-navigation__tab-icon"
              data-testid="sidebar-tab-icon-projects"
              viewBox="0 0 16 16"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.5"
              aria-hidden="true"
            >
              <path
                d="M2 4.5A1.5 1.5 0 0 1 3.5 3h2.88a1.5 1.5 0 0 1 1.06.44l.87.87a.5.5 0 0 0 .35.15h3.84A1.5 1.5 0 0 1 14 5.96v5.54A1.5 1.5 0 0 1 12.5 13h-9A1.5 1.5 0 0 1 2 11.5v-7Z"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
            <span>{t('common.nav.projects')}</span>
            <small>{projects.length}</small>
          </button>
        </div>

        <div className="project-navigation__scroll project-navigation__rail-hide">
          <AnimatePresence mode="wait" initial={false}>
            {view === 'chats' ? (
              <motion.div
                id="navigation-chats"
                role="tabpanel"
                aria-label={t('common.nav.independentChats')}
                key="chats"
                initial={reduced ? false : { y: 4 }}
                animate={{ opacity: 1, y: 0 }}
                exit={reduced ? undefined : { y: -4 }}
              >
                <div className="project-navigation__section-heading">
                  <span>{t('common.nav.recentConversations')}</span>
                  {visibleChats.length > 0 && (
                    <small>
                      {visibleChats.length}{' '}
                      {visibleChats.length === 1
                        ? t('common.nav.conversationSingular')
                        : t('common.nav.conversationPlural')}
                    </small>
                  )}
                </div>
                {visibleChats.length > 0 ? (
                  visibleChats.map((chat) => (
                    <SessionNavRow
                      key={chat.conversation_id}
                      client={apiClient}
                      session={{
                        id: chat.conversation_id,
                        title: chat.title,
                        mode: chat.mode,
                        projectId: null,
                        ...(chat.orin_pc_linked ? { orinPcLinked: true } : {}),
                      }}
                      to={
                        chat.orin_pc_linked
                          ? `/orin-pc?conversation=${encodeURIComponent(chat.conversation_id)}`
                          : `/chats/${encodeURIComponent(chat.conversation_id)}`
                      }
                      state={chat.state}
                      time={formatRelativeShort(chat.updated_at, t)}
                      badge={<ModeBadge mode={chat.mode} conversationId={chat.conversation_id} t={t} />}
                      onNavigate={() => setMobileOpen(false)}
                      onOpenMenu={openSessionMenu}
                    />
                  ))
                ) : (
                  <p className="project-navigation__empty">
                    <svg
                      className="project-navigation__empty-icon"
                      data-testid="sidebar-empty-chats-icon"
                      viewBox="0 0 16 16"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="1.5"
                      aria-hidden="true"
                    >
                      <path
                        d="M8 2.25a5.75 5.75 0 0 0-4.96 8.66L2.25 13.75l2.84-.79A5.75 5.75 0 1 0 8 2.25Z"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      />
                    </svg>
                    <span>{t('common.nav.emptyConversationsHint')}</span>
                  </p>
                )}
              </motion.div>
            ) : (
              <motion.div
                id="navigation-projects"
                role="tabpanel"
                aria-label={t('common.nav.projects')}
                key="projects"
                initial={reduced ? false : { y: 4 }}
                animate={{ opacity: 1, y: 0 }}
                exit={reduced ? undefined : { y: -4 }}
              >
                <div className="project-navigation__section-heading">
                  <span>{t('common.nav.yourProjects')}</span>
                  {projects.length > 0 && <small>{projects.length}</small>}
                  <Link
                    to="/projects"
                    className="project-navigation__view-all-link"
                    data-testid="sidebar-view-all-projects"
                    onClick={() => setMobileOpen(false)}
                  >
                    {t('common.nav.viewAllProjects')}
                  </Link>
                </div>
                {visibleProjects.length > 0 ? (
                  visibleProjects.map((project, projectIdx) => (
                    <section key={project.project_id} className="project-navigation__project">
                      <div className={activeProjectId === project.project_id ? 'project-navigation__project-heading is-active' : 'project-navigation__project-heading'}>
                        {!hideProjectChatSublist && (
                          <button
                            type="button"
                            className="project-navigation__chevron"
                            onClick={() => toggleProject(project.project_id)}
                            aria-label={t('common.nav.toggleProject', { name: project.name })}
                            aria-expanded={!collapsed.has(project.project_id)}
                          >
                            {collapsed.has(project.project_id) ? '›' : '⌄'}
                          </button>
                        )}
                        <Link
                          to={`/projects/${encodeURIComponent(project.project_id)}`}
                          className="project-navigation__project-name"
                          title={project.name}
                          onClick={() => setMobileOpen(false)}
                        >
                          <span
                            className={`project-navigation__project-folder is-color-${projectIdx % 3}`}
                            data-testid={`project-folder-icon-${project.project_id}`}
                            aria-hidden="true"
                          >
                            <svg viewBox="0 0 16 16" fill="currentColor" className="h-3.5 w-3.5">
                              <path d="M2 4.5A1.5 1.5 0 0 1 3.5 3h2.88a1.5 1.5 0 0 1 1.06.44l.87.87a.5.5 0 0 0 .35.15h3.84A1.5 1.5 0 0 1 14 5.96v5.54A1.5 1.5 0 0 1 12.5 13h-9A1.5 1.5 0 0 1 2 11.5v-7Z" />
                            </svg>
                          </span>
                          <span className="project-navigation__project-name-text">{project.name}</span>
                        </Link>
                        <span
                          className="project-navigation__project-count"
                          data-testid={`project-count-${project.project_id}`}
                        >
                          {project.chats.length}{' '}
                          {project.chats.length === 1
                            ? t('common.nav.conversationSingular')
                            : t('common.nav.conversationPlural')}
                        </span>
                        <button
                          type="button"
                          className="project-navigation__add-chat"
                          aria-label={`${t('common.nav.newChat')} — ${project.name}`}
                          onClick={() => {
                            setMobileOpen(false)
                            navigate(`/projects/${encodeURIComponent(project.project_id)}/new`)
                          }}
                        >
                          +
                        </button>
                      </div>
                      {!hideProjectChatSublist && !collapsed.has(project.project_id) &&
                        project.chats.map((chat) => (
                          <SessionNavRow
                            key={chat.conversation_id}
                            client={apiClient}
                            session={{ id: chat.conversation_id, title: chat.title, mode: chat.mode, projectId: project.project_id }}
                            to={`/projects/${encodeURIComponent(project.project_id)}/chats/${encodeURIComponent(chat.conversation_id)}`}
                            state={chat.state}
                            extraClassName="project-navigation__chat--project"
                            badge={<ModeBadge mode={chat.mode} conversationId={chat.conversation_id} t={t} />}
                            onNavigate={() => setMobileOpen(false)}
                            onOpenMenu={openSessionMenu}
                          />
                        ))}
                      {!hideProjectChatSublist && !collapsed.has(project.project_id) && project.chats.length === 0 && (
                        <p className="project-navigation__empty project-navigation__empty--project">
                          {t('common.nav.emptyConversationsHint')}
                        </p>
                      )}
                    </section>
                  ))
                ) : (
                  <p className="project-navigation__empty">
                    <svg
                      className="project-navigation__empty-icon"
                      data-testid="sidebar-empty-projects-icon"
                      viewBox="0 0 16 16"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="1.5"
                      aria-hidden="true"
                    >
                      <path
                        d="M2 4.5A1.5 1.5 0 0 1 3.5 3h2.88a1.5 1.5 0 0 1 1.06.44l.87.87a.5.5 0 0 0 .35.15h3.84A1.5 1.5 0 0 1 14 5.96v5.54A1.5 1.5 0 0 1 12.5 13h-9A1.5 1.5 0 0 1 2 11.5v-7Z"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      />
                    </svg>
                    <span>{t('common.nav.createProject')}</span>
                  </p>
                )}
              </motion.div>
            )}
          </AnimatePresence>
        </div>

        <div className="project-navigation__actions">
          {view === 'projects' && (
            <button
              type="button"
              className="project-navigation__action project-navigation__action--primary"
              title={t('common.nav.createProject')}
              aria-label={t('common.nav.createProject')}
              onClick={() => setCreatingProject(true)}
            >
              <span className="project-navigation__action-icon" aria-hidden="true">+</span>
              <span className="project-navigation__rail-hide">{t('common.nav.createProject')}</span>
            </button>
          )}

          <div
            className="project-navigation__hubs project-navigation__footer-hubs"
            role="group"
            aria-label={t('header.overflow.sectionNavigation')}
          >
            <Link
              to="/library/skills"
              onClick={() => setMobileOpen(false)}
              aria-current={isLibraryActive ? 'page' : undefined}
              aria-label={t('common.nav.library')}
              className={`project-navigation__hub-link${isLibraryActive ? ' is-active' : ''}`}
              title={t('common.nav.library')}
            >
              <span className="project-navigation__hub-icon" aria-hidden="true">
                <svg className="h-3.5 w-3.5" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
                  <rect x="2.25" y="2.25" width="4.75" height="4.75" rx="1" />
                  <rect x="9" y="2.25" width="4.75" height="4.75" rx="1" />
                  <rect x="2.25" y="9" width="4.75" height="4.75" rx="1" />
                  <rect x="9" y="9" width="4.75" height="4.75" rx="1" />
                </svg>
              </span>
              <span className="project-navigation__hub-label">{t('common.nav.library')}</span>
            </Link>

            <Link
              to="/integrations/providers"
              onClick={() => setMobileOpen(false)}
              aria-current={isIntegrationsActive ? 'page' : undefined}
              aria-label={t('common.nav.connections')}
              className={`project-navigation__hub-link${isIntegrationsActive ? ' is-active' : ''}`}
              title={t('common.nav.connections')}
            >
              <span className="project-navigation__hub-icon" aria-hidden="true">
                <svg className="h-3.5 w-3.5" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
                  <path d="M6.5 9.5 9.5 6.5M5.25 11.25l-1 1a2.12 2.12 0 0 1-3-3l1.5-1.5a2.12 2.12 0 0 1 3 0M10.75 4.75l1-1a2.12 2.12 0 0 1 3 3l-1.5 1.5a2.12 2.12 0 0 1-3 0" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
              </span>
              <span className="project-navigation__hub-label">{t('common.nav.connections')}</span>
            </Link>

            <Link
              to="/settings/general"
              onClick={() => setMobileOpen(false)}
              aria-current={isSettingsActive ? 'page' : undefined}
              aria-label={t('common.nav.settings')}
              className={`project-navigation__hub-link${isSettingsActive ? ' is-active' : ''}`}
              title={t('common.nav.settings')}
            >
              <span className="project-navigation__hub-icon" aria-hidden="true">
                <svg className="h-3.5 w-3.5" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
                  <circle cx="8" cy="8" r="2.25" />
                  <path d="M8 2.25v1.5M8 12.25v1.5M2.25 8h1.5M12.25 8h1.5M3.93 3.93l1.06 1.06M11.01 11.01l1.06 1.06M12.07 3.93l-1.06 1.06M4.99 11.01l-1.06 1.06" strokeLinecap="round" />
                </svg>
              </span>
              <span className="project-navigation__hub-label">{t('common.nav.settings')}</span>
            </Link>
          </div>

          <div className="project-navigation__footer">
            <div className="project-navigation__footer-profile project-navigation__rail-hide">
              <ProfileMenu showLocalFallback onOpenPreferences={handleOpenPreferences} />
            </div>
            <div className="project-navigation__footer-controls">
              <button
                type="button"
                className="project-navigation__footer-btn"
                data-testid="theme-quick-toggle"
                onClick={cycleMode}
                aria-label={`${t('common.nav.toggleTheme')} (${resolvedTheme})`}
                title={`${t('common.nav.toggleTheme')} (${resolvedTheme})`}
              >
                <span aria-hidden="true">
                  {resolvedTheme === 'light' ? '☀' : resolvedTheme === 'carbon' ? '◐' : '☾'}
                </span>
              </button>
              <button
                type="button"
                className="project-navigation__footer-btn project-navigation__footer-btn--preferences"
                data-testid="open-preferences-modal"
                aria-label={t('common.nav.preferences')}
                title={`${t('common.nav.preferences')} (Ctrl+,)`}
                onClick={handleOpenPreferences}
              >
                <span aria-hidden="true">⚙</span>
                <span className="visually-hidden">{t('common.nav.preferences')}</span>
              </button>
            </div>
          </div>
          {errorKey && (
            <p className="workspace-navigation__error project-navigation__rail-hide" role="status">
              {t(errorKey)}
            </p>
          )}
        </div>
      </nav>
      {creatingProject && (
        <div
          className="project-dialog"
          role="dialog"
          aria-modal="true"
          aria-label={t('common.nav.createProject')}
        >
          <form className="project-dialog__sheet" onSubmit={(event) => { event.preventDefault(); void submitProject() }}>
            <div className="project-dialog__header">
              <h2>{t('common.nav.createProject')}</h2>
              <p className="project-dialog__subtitle">{t('header.overflow.createProjectTitle')}</p>
            </div>
            <label>
              {t('common.nav.projectName')}
              <input
                autoFocus
                value={projectName}
                onChange={(event) => setProjectName(event.target.value)}
                placeholder={t('header.overflow.projectNamePlaceholder')}
                maxLength={120}
              />
            </label>
            <label>
              {t('common.nav.projectDescriptionOptional')}
              <input
                value={projectDescription}
                onChange={(event) => setProjectDescription(event.target.value)}
                placeholder={t('header.overflow.projectDescriptionPlaceholder')}
                maxLength={2000}
              />
            </label>
            <label>
              {`${t('settings.capabilities.workspacesTitle')} (${t('common.status.optional')})`}
              <div className="project-dialog__path-row">
                <input
                  data-testid="new-project-workspace-path"
                  value={projectWorkspacePath}
                  onChange={(event) => setProjectWorkspacePath(event.target.value)}
                  placeholder={t('header.overflow.filesDrawer')}
                  maxLength={1024}
                />
                <button
                  type="button"
                  className="button button--quiet project-dialog__pick-btn"
                  data-testid="new-project-pick-folder"
                  disabled={pickingProjectFolder}
                  onClick={() => void handlePickProjectFolder()}
                >
                  {pickingProjectFolder ? t('common.status.loading') : t('common.actions.open')}
                </button>
              </div>
            </label>
            {pickingProjectFolder && (
              <p className="project-dialog__notice" role="status">
                {t('common.status.loading')}
              </p>
            )}
            {projectPickerNoticeKey && (
              <p className="project-dialog__notice" role="status">
                {t(projectPickerNoticeKey)}
              </p>
            )}
            <div className="project-dialog__actions">
              <button type="button" className="button button--quiet" onClick={() => setCreatingProject(false)}>
                {t('common.actions.cancel')}
              </button>
              <button type="submit" className="button button--primary">
                {t('common.actions.create')}
              </button>
            </div>
          </form>
        </div>
      )}
      <SessionContextMenu menu={sessionMenu} onClose={closeSessionMenu} />
      <SessionActionsHost client={apiClient} />
    </>
  )
}
