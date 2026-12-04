import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'

export type ThemeMode = 'dark' | 'carbon' | 'midnight' | 'forest' | 'light' | 'system'
export type ResolvedTheme = 'dark' | 'carbon' | 'midnight' | 'forest' | 'light'
export type ThemeAccent = 'violet' | 'sapphire' | 'emerald' | 'amber' | 'rose' | 'mono'
export type ThemeAmbient = 'on' | 'off'
export type ThemeGlassIntensity = 'subtle' | 'standard' | 'vivid'

const MODE_KEY = 'orin.theme.mode'
const ACCENT_KEY = 'orin.theme.accent'
const AMBIENT_KEY = 'orin.theme.ambient'
const REDUCE_MOTION_KEY = 'orin.theme.reduceMotion'
export const GLASS_KEY = 'orin.theme.glassIntensity'

const VALID_MODES: readonly ThemeMode[] = ['dark', 'carbon', 'midnight', 'forest', 'light', 'system']
const VALID_ACCENTS: readonly ThemeAccent[] = ['violet', 'sapphire', 'emerald', 'amber', 'rose', 'mono']
const VALID_AMBIENTS: readonly ThemeAmbient[] = ['on', 'off']
const VALID_REDUCE_MOTION = ['true', 'false'] as const
export const VALID_GLASS_INTENSITIES = ['subtle', 'standard', 'vivid'] as const

function readValid<T extends string>(key: string, valid: readonly T[], fallback: T): T {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return fallback
    const raw = window.localStorage.getItem(key)
    return raw && (valid as readonly string[]).includes(raw) ? (raw as T) : fallback
  } catch {
    return fallback
  }
}

function writeStorage(key: string, value: string): void {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(key, value)
    }
  } catch {
    // Ignore storage errors in restricted modes or when quota is exceeded
  }
}

function resolveSystemTheme(): 'dark' | 'light' {
  try {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return 'dark'
    return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'
  } catch {
    return 'dark'
  }
}

export function resolveThemeMode(mode: ThemeMode): ResolvedTheme {
  return mode === 'system' ? resolveSystemTheme() : mode
}

export function applyThemeAttributes(
  mode: ThemeMode,
  accent: ThemeAccent,
  ambient: ThemeAmbient,
  reduceMotion: boolean = readValid(REDUCE_MOTION_KEY, VALID_REDUCE_MOTION, 'false') === 'true',
  glassIntensity: ThemeGlassIntensity = readValid(GLASS_KEY, VALID_GLASS_INTENSITIES, 'standard'),
): ResolvedTheme {
  const resolved = resolveThemeMode(mode)
  if (typeof document !== 'undefined' && document.documentElement) {
    const root = document.documentElement
    root.setAttribute('data-theme', resolved)
    root.setAttribute('data-theme-preference', mode)
    root.setAttribute('data-accent', accent)
    root.setAttribute('data-ambient', ambient)
    root.setAttribute('data-reduce-motion', reduceMotion ? 'true' : 'false')
    root.setAttribute('data-glass', glassIntensity)
    if (!root.hasAttribute('data-window-active')) {
      root.setAttribute('data-window-active', 'true')
    }
    const hasDesktopBridge =
      typeof window !== 'undefined' && Boolean((window as { orinDesktop?: { isDesktop?: boolean } }).orinDesktop)
    if (hasDesktopBridge) {
      root.setAttribute('data-desktop', 'true')
    } else if (!root.hasAttribute('data-desktop')) {
      root.setAttribute('data-desktop', 'false')
    }
  }
  if (typeof document !== 'undefined' && document.body) {
    document.body.classList.toggle('reduce-motion', Boolean(reduceMotion))
  }
  return resolved
}

export function initThemeDom(): void {
  if (typeof window === 'undefined') return
  const mode = readValid(MODE_KEY, VALID_MODES, 'dark')
  const accent = readValid(ACCENT_KEY, VALID_ACCENTS, 'violet')
  const ambient = readValid(AMBIENT_KEY, VALID_AMBIENTS, 'on')
  const reduceMotion = readValid(REDUCE_MOTION_KEY, VALID_REDUCE_MOTION, 'false') === 'true'
  const glassIntensity = readValid(GLASS_KEY, VALID_GLASS_INTENSITIES, 'standard')
  applyThemeAttributes(mode, accent, ambient, reduceMotion, glassIntensity)
}

export type ThemeContextValue = {
  mode: ThemeMode
  resolvedTheme: ResolvedTheme
  accent: ThemeAccent
  ambient: ThemeAmbient
  reduceMotion: boolean
  glassIntensity: ThemeGlassIntensity
  setMode: (next: ThemeMode) => void
  setAccent: (next: ThemeAccent) => void
  setAmbient: (next: ThemeAmbient) => void
  setReduceMotion: (next: boolean) => void
  setGlassIntensity: (next: ThemeGlassIntensity) => void
  cycleMode: () => void
}

const ThemeContext = createContext<ThemeContextValue | null>(null)

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [mode, setModeState] = useState<ThemeMode>(() => readValid(MODE_KEY, VALID_MODES, 'dark'))
  const [accent, setAccentState] = useState<ThemeAccent>(() => readValid(ACCENT_KEY, VALID_ACCENTS, 'violet'))
  const [ambient, setAmbientState] = useState<ThemeAmbient>(() => readValid(AMBIENT_KEY, VALID_AMBIENTS, 'on'))
  const [reduceMotion, setReduceMotionState] = useState<boolean>(
    () => readValid(REDUCE_MOTION_KEY, VALID_REDUCE_MOTION, 'false') === 'true',
  )
  const [glassIntensity, setGlassIntensityState] = useState<ThemeGlassIntensity>(
    () => readValid(GLASS_KEY, VALID_GLASS_INTENSITIES, 'standard'),
  )
  const [systemTheme, setSystemTheme] = useState<'dark' | 'light'>(() => resolveSystemTheme())

  const resolvedTheme: ResolvedTheme = mode === 'system' ? systemTheme : mode

  useEffect(() => {
    if (typeof document !== 'undefined' && document.documentElement) {
      const root = document.documentElement
      root.setAttribute('data-theme', resolvedTheme)
      root.setAttribute('data-theme-preference', mode)
      root.setAttribute('data-accent', accent)
      root.setAttribute('data-ambient', ambient)
      root.setAttribute('data-reduce-motion', reduceMotion ? 'true' : 'false')
      root.setAttribute('data-glass', glassIntensity)
      if (!root.hasAttribute('data-window-active')) {
        root.setAttribute('data-window-active', 'true')
      }
      const hasDesktopBridge =
        typeof window !== 'undefined' && Boolean((window as { orinDesktop?: { isDesktop?: boolean } }).orinDesktop)
      if (hasDesktopBridge) {
        root.setAttribute('data-desktop', 'true')
      } else if (!root.hasAttribute('data-desktop')) {
        root.setAttribute('data-desktop', 'false')
      }
    }
    if (typeof document !== 'undefined' && document.body) {
      document.body.classList.toggle('reduce-motion', reduceMotion)
    }
  }, [mode, resolvedTheme, accent, ambient, reduceMotion, glassIntensity])

  useEffect(() => {
    if (typeof window === 'undefined' || typeof document === 'undefined' || !document.documentElement) {
      return
    }
    const root = document.documentElement
    root.setAttribute('data-window-active', document.visibilityState === 'hidden' ? 'false' : 'true')

    const onVisibilityChange = () => {
      if (document.visibilityState === 'hidden') {
        root.setAttribute('data-window-active', 'false')
      } else if (document.visibilityState === 'visible') {
        root.setAttribute('data-window-active', 'true')
      }
    }

    const onBlur = () => {
      if (document.activeElement?.tagName !== 'IFRAME') {
        root.setAttribute('data-window-active', 'false')
      }
    }

    const onFocus = () => {
      root.setAttribute('data-window-active', 'true')
    }

    document.addEventListener('visibilitychange', onVisibilityChange)
    window.addEventListener('blur', onBlur)
    window.addEventListener('focus', onFocus)

    return () => {
      document.removeEventListener('visibilitychange', onVisibilityChange)
      window.removeEventListener('blur', onBlur)
      window.removeEventListener('focus', onFocus)
    }
  }, [])

  useEffect(() => {
    if (mode !== 'system' || typeof window === 'undefined' || typeof window.matchMedia !== 'function') return
    const media = window.matchMedia('(prefers-color-scheme: light)')
    const onChange = () => {
      const nextSys = media.matches ? 'light' : 'dark'
      setSystemTheme(nextSys)
      if (typeof document !== 'undefined' && document.documentElement) {
        document.documentElement.setAttribute('data-theme', nextSys)
      }
    }
    if (typeof media.addEventListener === 'function') {
      media.addEventListener('change', onChange)
      return () => media.removeEventListener('change', onChange)
    }
    if (typeof media.addListener === 'function') {
      media.addListener(onChange)
      return () => media.removeListener(onChange)
    }
    return undefined
  }, [mode])

  const setMode = useCallback(
    (next: ThemeMode) => {
      const validNext = VALID_MODES.includes(next) ? next : 'dark'
      setModeState(validNext)
      if (validNext === 'system') {
        setSystemTheme(resolveSystemTheme())
      }
      writeStorage(MODE_KEY, validNext)
      applyThemeAttributes(validNext, accent, ambient, reduceMotion, glassIntensity)
    },
    [accent, ambient, reduceMotion, glassIntensity],
  )

  const setAccent = useCallback(
    (next: ThemeAccent) => {
      const validNext = VALID_ACCENTS.includes(next) ? next : 'violet'
      setAccentState(validNext)
      writeStorage(ACCENT_KEY, validNext)
      applyThemeAttributes(mode, validNext, ambient, reduceMotion, glassIntensity)
    },
    [mode, ambient, reduceMotion, glassIntensity],
  )

  const setAmbient = useCallback(
    (next: ThemeAmbient) => {
      const validNext = VALID_AMBIENTS.includes(next) ? next : 'on'
      setAmbientState(validNext)
      writeStorage(AMBIENT_KEY, validNext)
      applyThemeAttributes(mode, accent, validNext, reduceMotion, glassIntensity)
    },
    [mode, accent, reduceMotion, glassIntensity],
  )

  const setReduceMotion = useCallback(
    (next: boolean) => {
      const validNext = Boolean(next)
      setReduceMotionState(validNext)
      writeStorage(REDUCE_MOTION_KEY, validNext ? 'true' : 'false')
      applyThemeAttributes(mode, accent, ambient, validNext, glassIntensity)
    },
    [mode, accent, ambient, glassIntensity],
  )

  const setGlassIntensity = useCallback(
    (next: ThemeGlassIntensity) => {
      const validNext = (VALID_GLASS_INTENSITIES as readonly string[]).includes(next) ? next : 'standard'
      setGlassIntensityState(validNext)
      writeStorage(GLASS_KEY, validNext)
      applyThemeAttributes(mode, accent, ambient, reduceMotion, validNext)
    },
    [mode, accent, ambient, reduceMotion],
  )

  const cycleMode = useCallback(() => {
    const order: readonly ResolvedTheme[] = ['dark', 'light', 'carbon']
    const currentIdx = order.indexOf(resolvedTheme)
    const next = order[(currentIdx + 1) % order.length]
    setMode(next)
  }, [resolvedTheme, setMode])

  const value = useMemo<ThemeContextValue>(
    () => ({
      mode,
      resolvedTheme,
      accent,
      ambient,
      reduceMotion,
      glassIntensity,
      setMode,
      setAccent,
      setAmbient,
      setReduceMotion,
      setGlassIntensity,
      cycleMode,
    }),
    [
      mode,
      resolvedTheme,
      accent,
      ambient,
      reduceMotion,
      glassIntensity,
      setMode,
      setAccent,
      setAmbient,
      setReduceMotion,
      setGlassIntensity,
      cycleMode,
    ],
  )

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>
}

export function useTheme(): ThemeContextValue {
  const ctx = useContext(ThemeContext)
  if (!ctx) {
    return {
      mode: 'dark',
      resolvedTheme: 'dark',
      accent: 'violet',
      ambient: 'on',
      reduceMotion: false,
      glassIntensity: 'standard',
      setMode: () => {},
      setAccent: () => {},
      setAmbient: () => {},
      setReduceMotion: () => {},
      setGlassIntensity: () => {},
      cycleMode: () => {},
    }
  }
  return ctx
}
