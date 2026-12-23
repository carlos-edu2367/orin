import type { BuiltinResolvedTheme } from './builtinChrome'
import { stripCustomThemeFromDom } from './dom'

const VALID_BUILTIN_MODES = new Set(['dark', 'carbon', 'midnight', 'forest', 'light'])

let safeModeActive = false
let safeModeBannerHidden = false
let initializedWindow: Window | null = null
let keydownHandler: ((event: KeyboardEvent) => void) | null = null
const listeners = new Set<() => void>()

function emitSafeModeChange(): void {
  for (const listener of Array.from(listeners)) {
    listener()
  }
}

function readLocalFallbackBuiltin(win: Window | undefined): BuiltinResolvedTheme {
  try {
    const raw = win?.localStorage?.getItem('orin.theme.mode')
    if (raw && VALID_BUILTIN_MODES.has(raw)) {
      return raw as BuiltinResolvedTheme
    }
    if (raw === 'system' && typeof win?.matchMedia === 'function') {
      return win.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'
    }
  } catch {
    // Ignore storage/matchMedia errors
  }
  return 'dark'
}

function hasSafeQueryParam(win: Window | undefined): boolean {
  try {
    if (!win?.location?.search) return false
    return new URLSearchParams(win.location.search).get('theme') === 'safe'
  } catch {
    return false
  }
}

export function isSafeModeShortcutEvent(event: Pick<KeyboardEvent, 'ctrlKey' | 'altKey' | 'shiftKey' | 'metaKey' | 'code'>): boolean {
  return Boolean(
    event.ctrlKey &&
      event.altKey &&
      event.shiftKey &&
      !event.metaKey &&
      event.code === 'Digit0',
  )
}

export function isSafeModeActive(): boolean {
  return safeModeActive
}

export function isSafeModeBannerHidden(): boolean {
  return safeModeBannerHidden
}

export function hideSafeModeBanner(): void {
  if (!safeModeActive || safeModeBannerHidden) return
  safeModeBannerHidden = true
  emitSafeModeChange()
}

export function activateSafeMode(
  win: Window | undefined = typeof window === 'undefined' ? undefined : window,
  doc: Document | undefined = typeof document === 'undefined' ? undefined : document,
): void {
  const fallback = readLocalFallbackBuiltin(win)
  stripCustomThemeFromDom(fallback, doc, win)
  const changed = !safeModeActive || safeModeBannerHidden
  safeModeActive = true
  safeModeBannerHidden = false
  if (changed) {
    emitSafeModeChange()
  }
}

export function deactivateSafeMode(): void {
  if (!safeModeActive && !safeModeBannerHidden) return
  safeModeActive = false
  safeModeBannerHidden = false
  emitSafeModeChange()
}

export function subscribeSafeMode(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

/**
 * Registers the safe-mode shortcut (`Ctrl+Alt+Shift+0` via `event.code === 'Digit0'`) and checks
 * `?theme=safe` BEFORE React mounts, so recovery works even if a broken theme crashes React.
 */
export function initSafeMode(
  win: Window | undefined = typeof window === 'undefined' ? undefined : window,
  doc: Document | undefined = typeof document === 'undefined' ? undefined : document,
): boolean {
  if (!win) return safeModeActive

  if (hasSafeQueryParam(win)) {
    activateSafeMode(win, doc)
  }

  if (initializedWindow === win && keydownHandler) {
    return safeModeActive
  }

  if (initializedWindow && keydownHandler) {
    initializedWindow.removeEventListener('keydown', keydownHandler, true)
  }

  keydownHandler = (event: KeyboardEvent) => {
    if (!isSafeModeShortcutEvent(event)) return
    event.preventDefault()
    event.stopPropagation()
    activateSafeMode(win, doc)
  }
  initializedWindow = win
  win.addEventListener('keydown', keydownHandler, true)

  return safeModeActive
}

export function resetSafeModeForTests(): void {
  if (initializedWindow && keydownHandler) {
    initializedWindow.removeEventListener('keydown', keydownHandler, true)
  }
  initializedWindow = null
  keydownHandler = null
  const wasActive = safeModeActive || safeModeBannerHidden
  safeModeActive = false
  safeModeBannerHidden = false
  if (wasActive) {
    emitSafeModeChange()
  }
}
