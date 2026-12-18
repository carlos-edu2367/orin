import {
  createContext,
  useCallback,
  useContext,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'

const SIDEBAR_COLLAPSED_STORAGE_KEY = 'orin.sidebar.collapsed'

export function readStoredSidebarCollapsed(): boolean {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return false
    return window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY) === 'true'
  } catch {
    return false
  }
}

export function writeStoredSidebarCollapsed(collapsed: boolean): void {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(SIDEBAR_COLLAPSED_STORAGE_KEY, collapsed ? 'true' : 'false')
    }
  } catch {
    // Ignore storage errors in restricted environments or when quota is exceeded
  }
}

export type WorkspaceShellSlots = {
  headerLeft?: ReactNode
  headerCenter?: ReactNode
  headerRight?: ReactNode
  pinnedBar?: ReactNode
  backdrop?: ReactNode
  onNewConversation?: () => void
  onNewCodeConversation?: () => void
  onStartVoice?: () => void
  voiceButtonTestId?: string
  celebrating?: boolean
  activeConversationId?: string
  liveVoiceOpen?: boolean
  hideVoiceButton?: boolean
  shellClassName?: string
  hasPortalHeaderCenter?: boolean
  hasPortalPinnedBar?: boolean
}

export type WorkspaceShellPortalHosts = {
  headerLeftEl: HTMLDivElement | null
  headerCenterEl: HTMLDivElement | null
  headerRightEl: HTMLDivElement | null
  pinnedBarEl: HTMLDivElement | null
}

type WorkspaceShellContextValue = {
  insideShell: boolean
  slots: WorkspaceShellSlots
  portalHosts: WorkspaceShellPortalHosts
  railCollapsed: boolean
  toggleRail: () => void
  setPortalHost: (slot: keyof WorkspaceShellPortalHosts, el: HTMLDivElement | null) => void
  registerSlots: (ownerId: symbol, nextSlots: WorkspaceShellSlots) => void
  unregisterSlots: (ownerId: symbol) => void
}

const DEFAULT_VALUE: WorkspaceShellContextValue = {
  insideShell: false,
  slots: {},
  portalHosts: { headerLeftEl: null, headerCenterEl: null, headerRightEl: null, pinnedBarEl: null },
  railCollapsed: false,
  toggleRail: () => undefined,
  setPortalHost: () => undefined,
  registerSlots: () => undefined,
  unregisterSlots: () => undefined,
}

const WorkspaceShellContext = createContext<WorkspaceShellContextValue>(DEFAULT_VALUE)

export function WorkspaceShellProvider({ children }: { children: ReactNode }) {
  const [activeOwner, setActiveOwner] = useState<{ id: symbol; slots: WorkspaceShellSlots } | null>(null)
  const [railCollapsed, setRailCollapsed] = useState<boolean>(() => readStoredSidebarCollapsed())
  const [portalHosts, setPortalHosts] = useState<WorkspaceShellPortalHosts>({
    headerLeftEl: null,
    headerCenterEl: null,
    headerRightEl: null,
    pinnedBarEl: null,
  })

  const toggleRail = useCallback(() => {
    setRailCollapsed((current) => {
      const next = !current
      writeStoredSidebarCollapsed(next)
      return next
    })
  }, [])

  const setPortalHost = useCallback((slot: keyof WorkspaceShellPortalHosts, el: HTMLDivElement | null) => {
    setPortalHosts((current) => (current[slot] === el ? current : { ...current, [slot]: el }))
  }, [])

  const registerSlots = useCallback((ownerId: symbol, nextSlots: WorkspaceShellSlots) => {
    setActiveOwner({ id: ownerId, slots: nextSlots })
  }, [])

  const unregisterSlots = useCallback((ownerId: symbol) => {
    setActiveOwner((current) => (current && current.id === ownerId ? null : current))
  }, [])

  const value = useMemo<WorkspaceShellContextValue>(
    () => ({
      insideShell: true,
      slots: activeOwner?.slots ?? {},
      portalHosts,
      railCollapsed,
      toggleRail,
      setPortalHost,
      registerSlots,
      unregisterSlots,
    }),
    [activeOwner, portalHosts, railCollapsed, toggleRail, registerSlots, setPortalHost, unregisterSlots],
  )

  return <WorkspaceShellContext.Provider value={value}>{children}</WorkspaceShellContext.Provider>
}

export function useWorkspaceShellContext(): WorkspaceShellContextValue {
  return useContext(WorkspaceShellContext)
}

export function useInsideWorkspaceShell(): boolean {
  return useContext(WorkspaceShellContext).insideShell
}

/**
 * Registers dynamic header/backdrop/action slots on the persistent parent ``WorkspaceShell``
 * without remounting the shell across route transitions. Cleans up automatically on unmount.
 */
export function useWorkspaceShellSlots(slots: WorkspaceShellSlots | null): void {
  const { insideShell, registerSlots, unregisterSlots } = useContext(WorkspaceShellContext)
  const ownerIdRef = useRef<symbol | null>(null)
  if (ownerIdRef.current === null) {
    ownerIdRef.current = Symbol('workspace-shell-slot-owner')
  }

  useLayoutEffect(() => {
    if (!insideShell || slots === null) return
    const ownerId = ownerIdRef.current!
    registerSlots(ownerId, slots)
  }, [insideShell, registerSlots, slots])

  useLayoutEffect(() => {
    if (!insideShell) return
    const ownerId = ownerIdRef.current!
    return () => {
      unregisterSlots(ownerId)
    }
  }, [insideShell, unregisterSlots])
}
