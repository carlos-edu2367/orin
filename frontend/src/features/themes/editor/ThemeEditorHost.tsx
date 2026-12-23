import { useEffect, useSyncExternalStore } from 'react'
import { useLocation } from 'react-router-dom'
import type { ApiClient } from '../../../api/client'
import { themeRuntimeStore } from '../runtime/store'
import { closeThemeEditor, themeEditorOpenStore } from './contract'
import { ThemeEditorPanel } from './ThemeEditorPanel'

const BLOCKED_PATH_PREFIXES = ['/login', '/setup', '/change-password', '/invite/', '/orin-pc/screen'] as const

export function isThemeEditorBlockedPath(pathname: string): boolean {
  return BLOCKED_PATH_PREFIXES.some((prefix) =>
    prefix.endsWith('/') ? pathname.startsWith(prefix) : pathname === prefix || pathname.startsWith(`${prefix}/`),
  )
}

export interface ThemeEditorHostProps {
  client: ApiClient
}

/**
 * Mounted once at app level (inside SessionGate and BrowserRouter) so the docked editor stays open
 * while navigating between work pages and Settings, while never appearing on auth or `/orin-pc/screen`.
 */
export function ThemeEditorHost({ client }: ThemeEditorHostProps) {
  const location = useLocation()
  const openState = useSyncExternalStore(
    themeEditorOpenStore.subscribe,
    themeEditorOpenStore.getSnapshot,
    themeEditorOpenStore.getSnapshot,
  )

  const blocked = isThemeEditorBlockedPath(location.pathname)

  useEffect(() => {
    if (blocked && openState) {
      themeRuntimeStore.setPreview(null)
      closeThemeEditor()
    }
  }, [blocked, openState])

  if (!openState || blocked) {
    return null
  }

  return (
    <ThemeEditorPanel
      key={openState.themeId}
      client={client}
      themeId={openState.themeId}
      target={openState.target}
    />
  )
}
