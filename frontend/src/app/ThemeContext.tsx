import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from 'react'
import { isKeyboardCaptureEvent } from '../features/keybindings/keyboardCapture'
import type { ThemeScope } from '../features/themes/engine'
import { getBuiltinWindowChrome } from '../features/themes/runtime/builtinChrome'
import { readBootCacheEntry } from '../features/themes/runtime/cache'
import { applyBootInlineStyles, applyThemeToDom } from '../features/themes/runtime/dom'
import { deactivateSafeMode, initSafeMode, isSafeModeActive } from '../features/themes/runtime/safeMode'
import { themeRuntimeStore } from '../features/themes/runtime/store'

export type ThemeMode = 'dark' | 'carbon' | 'midnight' | 'forest' | 'light' | 'system'
export type ResolvedTheme = 'dark' | 'carbon' | 'midnight' | 'forest' | 'light'
export type ThemeAccent = 'violet' | 'sapphire' | 'emerald' | 'amber' | 'rose' | 'mono'
export type ThemeAmbient = 'on' | 'off'
export type ThemeGlassIntensity = 'subtle' | 'standard' | 'vivid'
export type ChatWidth = 'compact' | 'wide' | 'full'
export type ChatFontSize = 'default' | 'comfort' | 'large'
export type ChatToolContrast = 'standard' | 'enhanced'
export type UserMessageStyle = 'bubble' | 'bar'
export type TodoBarPlacement = 'agent-map' | 'composer'

const MODE_KEY = 'orin.theme.mode'
const ACCENT_KEY = 'orin.theme.accent'
const AMBIENT_KEY = 'orin.theme.ambient'
const REDUCE_MOTION_KEY = 'orin.theme.reduceMotion'
export const GLASS_KEY = 'orin.theme.glassIntensity'
export const CHAT_WIDTH_KEY = 'orin.theme.chatWidth'
export const CHAT_FONT_KEY = 'orin.theme.chatFontSize'
export const CHAT_CONTRAST_KEY = 'orin.theme.chatToolContrast'
export const USER_MESSAGE_STYLE_KEY = 'orin.theme.userMessageStyle'
export const TODO_BAR_PLACEMENT_KEY = 'orin.theme.todoBarPlacement'
export const SHOW_EFFORT_BOOST_KEY = 'orin.theme.showEffortBoost'

const VALID_MODES: readonly ThemeMode[] = ['dark', 'carbon', 'midnight', 'forest', 'light', 'system']
const VALID_ACCENTS: readonly ThemeAccent[] = ['violet', 'sapphire', 'emerald', 'amber', 'rose', 'mono']
const VALID_AMBIENTS: readonly ThemeAmbient[] = ['on', 'off']
const VALID_REDUCE_MOTION = ['true', 'false'] as const
export const VALID_GLASS_INTENSITIES = ['subtle', 'standard', 'vivid'] as const
export const VALID_CHAT_WIDTHS: readonly ChatWidth[] = ['compact', 'wide', 'full']
/** The centered 760px column is the default; `full` (stretched) is opt-in. */
export const DEFAULT_CHAT_WIDTH: ChatWidth = 'compact'
export const VALID_CHAT_FONT_SIZES: readonly ChatFontSize[] = ['default', 'comfort', 'large']
// Defaults keep the classic chat look (15px text, plain tool rows, bubble user messages);
// the comfort styles from 1.4.5 (cards, full-width user strip, larger text) are opt-in.
export const DEFAULT_CHAT_FONT_SIZE: ChatFontSize = 'default'
export const DEFAULT_CHAT_TOOL_CONTRAST: ChatToolContrast = 'standard'
export const DEFAULT_USER_MESSAGE_STYLE: UserMessageStyle = 'bubble'
export const VALID_CHAT_TOOL_CONTRASTS: readonly ChatToolContrast[] = ['standard', 'enhanced']
export const VALID_USER_MESSAGE_STYLES: readonly UserMessageStyle[] = ['bubble', 'bar']
export const VALID_TODO_BAR_PLACEMENTS: readonly TodoBarPlacement[] = ['agent-map', 'composer']
const VALID_BOOL_STR = ['true', 'false'] as const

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

export type ChatComfortAttributes = {
  chatWidth?: ChatWidth
  chatFontSize?: ChatFontSize
  chatToolContrast?: ChatToolContrast
  userMessageStyle?: UserMessageStyle
  todoBarPlacement?: TodoBarPlacement
}

export function applyChatComfortAttributes(attrs?: ChatComfortAttributes): void {
  if (typeof document === 'undefined' || !document.documentElement) return
  const root = document.documentElement
  const chatWidth = attrs?.chatWidth ?? readValid(CHAT_WIDTH_KEY, VALID_CHAT_WIDTHS, DEFAULT_CHAT_WIDTH)
  const chatFontSize = attrs?.chatFontSize ?? readValid(CHAT_FONT_KEY, VALID_CHAT_FONT_SIZES, DEFAULT_CHAT_FONT_SIZE)
  const chatToolContrast = attrs?.chatToolContrast ?? readValid(CHAT_CONTRAST_KEY, VALID_CHAT_TOOL_CONTRASTS, DEFAULT_CHAT_TOOL_CONTRAST)
  const userMessageStyle = attrs?.userMessageStyle ?? readValid(USER_MESSAGE_STYLE_KEY, VALID_USER_MESSAGE_STYLES, DEFAULT_USER_MESSAGE_STYLE)
  const todoBarPlacement = attrs?.todoBarPlacement ?? readValid(TODO_BAR_PLACEMENT_KEY, VALID_TODO_BAR_PLACEMENTS, 'agent-map')

  root.setAttribute('data-chat-width', chatWidth)
  root.setAttribute('data-chat-font', chatFontSize)
  root.setAttribute('data-chat-contrast', chatToolContrast)
  root.setAttribute('data-user-message-style', userMessageStyle)
  root.setAttribute('data-todo-bar-placement', todoBarPlacement)
}

function applyBasePreferenceAttributes(
  mode: ThemeMode,
  accent: ThemeAccent,
  ambient: ThemeAmbient,
  reduceMotion: boolean,
  glassIntensity: ThemeGlassIntensity,
): void {
  if (typeof document !== 'undefined' && document.documentElement) {
    const root = document.documentElement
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
}

function mapComposerWidthToChatWidth(
  composerWidth: 'narrow' | 'wide' | 'full' | null | undefined,
): ChatWidth | null {
  if (composerWidth === 'narrow') return 'compact'
  if (composerWidth === 'wide') return 'wide'
  if (composerWidth === 'full') return 'full'
  return null
}

export function applyThemeAttributes(
  mode: ThemeMode,
  accent: ThemeAccent,
  ambient: ThemeAmbient,
  reduceMotion: boolean = readValid(REDUCE_MOTION_KEY, VALID_REDUCE_MOTION, 'false') === 'true',
  glassIntensity: ThemeGlassIntensity = readValid(GLASS_KEY, VALID_GLASS_INTENSITIES, 'standard'),
): ResolvedTheme {
  applyBasePreferenceAttributes(mode, accent, ambient, reduceMotion, glassIntensity)
  const systemDark = resolveSystemTheme() === 'dark'
  const prefs = { mode, accent, glassIntensity }
  const display = themeRuntimeStore.resolveForDisplay(prefs, systemDark)
  applyThemeToDom(display, prefs)
  themeRuntimeStore.commitResolvedDisplay(display, prefs, systemDark)
  const themeChatWidth =
    display.kind !== 'pending' ? mapComposerWidthToChatWidth(display.layout.composerWidth) : null
  applyChatComfortAttributes(themeChatWidth ? { chatWidth: themeChatWidth } : undefined)
  if (display.kind === 'custom') return display.colorScheme
  if (display.kind === 'pending') return display.bootVariant
  return display.builtinMode
}

export function initThemeDom(): void {
  if (typeof window === 'undefined') return
  // Register safe mode shortcut (Ctrl+Alt+Shift+0 via event.code === 'Digit0') and ?theme=safe
  // BEFORE React mounts so recovery works even if a theme breaks React.
  const safeActive = initSafeMode(window, typeof document === 'undefined' ? undefined : document)

  const mode = readValid(MODE_KEY, VALID_MODES, 'dark')
  const accent = readValid(ACCENT_KEY, VALID_ACCENTS, 'violet')
  const ambient = readValid(AMBIENT_KEY, VALID_AMBIENTS, 'on')
  const reduceMotion = readValid(REDUCE_MOTION_KEY, VALID_REDUCE_MOTION, 'false') === 'true'
  const glassIntensity = readValid(GLASS_KEY, VALID_GLASS_INTENSITIES, 'standard')

  applyBasePreferenceAttributes(mode, accent, ambient, reduceMotion, glassIntensity)
  applyChatComfortAttributes()

  // Preserve Stage 1 boot background/variant until the session confirms the user and Stage 2 / /active loads.
  const boot = !safeActive ? readBootCacheEntry(window.location?.pathname) : null
  if (boot && typeof document !== 'undefined' && document.documentElement) {
    applyBootInlineStyles(boot, document)
    return
  }

  const resolved = resolveThemeMode(mode)
  if (typeof document !== 'undefined' && document.documentElement) {
    document.documentElement.setAttribute('data-theme', resolved)
    const meta = document.head?.querySelector<HTMLMetaElement>('meta[name="theme-color"]')
    const chrome = getBuiltinWindowChrome(resolved)
    if (meta) meta.setAttribute('content', chrome.background)
    try {
      void window.orinDesktop?.setWindowTheme?.({ background: chrome.background, symbol: chrome.symbol })
    } catch {
      // Ignore preload errors
    }
  }
}

export type ThemeContextValue = {
  mode: ThemeMode
  resolvedTheme: ResolvedTheme
  accent: ThemeAccent
  ambient: ThemeAmbient
  reduceMotion: boolean
  glassIntensity: ThemeGlassIntensity
  chatWidth: ChatWidth
  chatFontSize: ChatFontSize
  chatToolContrast: ChatToolContrast
  userMessageStyle: UserMessageStyle
  todoBarPlacement: TodoBarPlacement
  showEffortBoost: boolean
  activeScope: ThemeScope
  customThemeActive: boolean
  safeMode: boolean
  themeSidebarInitial: 'open' | 'collapsed' | null
  /** The theme in use sets the conversation width, so the saved choice waits. */
  themeSetsChatWidth: boolean
  setMode: (next: ThemeMode) => void
  setAccent: (next: ThemeAccent) => void
  setAmbient: (next: ThemeAmbient) => void
  setReduceMotion: (next: boolean) => void
  setGlassIntensity: (next: ThemeGlassIntensity) => void
  setChatWidth: (next: ChatWidth) => void
  setChatFontSize: (next: ChatFontSize) => void
  setChatToolContrast: (next: ChatToolContrast) => void
  setUserMessageStyle: (next: UserMessageStyle) => void
  setTodoBarPlacement: (next: TodoBarPlacement) => void
  setShowEffortBoost: (next: boolean) => void
  cycleMode: () => void
  cycleChatWidth: () => void
  exitSafeMode: () => void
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
  const [chatWidth, setChatWidthState] = useState<ChatWidth>(
    () => readValid(CHAT_WIDTH_KEY, VALID_CHAT_WIDTHS, DEFAULT_CHAT_WIDTH),
  )
  const [chatFontSize, setChatFontSizeState] = useState<ChatFontSize>(
    () => readValid(CHAT_FONT_KEY, VALID_CHAT_FONT_SIZES, DEFAULT_CHAT_FONT_SIZE),
  )
  const [chatToolContrast, setChatToolContrastState] = useState<ChatToolContrast>(
    () => readValid(CHAT_CONTRAST_KEY, VALID_CHAT_TOOL_CONTRASTS, DEFAULT_CHAT_TOOL_CONTRAST),
  )
  const [userMessageStyle, setUserMessageStyleState] = useState<UserMessageStyle>(
    () => readValid(USER_MESSAGE_STYLE_KEY, VALID_USER_MESSAGE_STYLES, DEFAULT_USER_MESSAGE_STYLE),
  )
  const [todoBarPlacement, setTodoBarPlacementState] = useState<TodoBarPlacement>(
    () => readValid(TODO_BAR_PLACEMENT_KEY, VALID_TODO_BAR_PLACEMENTS, 'agent-map'),
  )
  const [showEffortBoost, setShowEffortBoostState] = useState<boolean>(
    () => readValid(SHOW_EFFORT_BOOST_KEY, VALID_BOOL_STR, 'false') === 'true',
  )
  const [systemTheme, setSystemTheme] = useState<'dark' | 'light'>(() => resolveSystemTheme())

  const runtimeSnapshot = useSyncExternalStore(
    themeRuntimeStore.subscribe,
    themeRuntimeStore.getSnapshot,
    themeRuntimeStore.getSnapshot,
  )

  const builtinPrefs = useMemo(
    () => ({ mode, accent, glassIntensity }),
    [mode, accent, glassIntensity],
  )

  const resolvedDisplay = useMemo(
    () => themeRuntimeStore.resolveForDisplay(builtinPrefs, systemTheme === 'dark'),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- runtimeSnapshot triggers recomputation on active/scope/safeMode/cache changes
    [builtinPrefs, systemTheme, runtimeSnapshot],
  )

  const resolvedTheme: ResolvedTheme =
    resolvedDisplay.kind === 'custom'
      ? resolvedDisplay.colorScheme
      : resolvedDisplay.kind === 'pending'
        ? resolvedDisplay.bootVariant
        : resolvedDisplay.builtinMode

  const themeSidebarInitial =
    resolvedDisplay.kind === 'pending' ? null : resolvedDisplay.layout.sidebarInitial
  const themeChatWidthOverride =
    resolvedDisplay.kind === 'pending'
      ? null
      : mapComposerWidthToChatWidth(resolvedDisplay.layout.composerWidth)
  const effectiveChatWidth: ChatWidth = themeChatWidthOverride ?? chatWidth

  // Apply all theme attributes, custom stylesheet, protected store state, theme-color meta, and
  // Desktop window chrome in a single synchronous layout pass (Spec Section 4 / Wave 2D).
  // Commit error notices and Stage 1/2 cache writes outside render.
  useLayoutEffect(() => {
    applyBasePreferenceAttributes(mode, accent, ambient, reduceMotion, glassIntensity)
    applyThemeToDom(resolvedDisplay, builtinPrefs)
    themeRuntimeStore.commitResolvedDisplay(resolvedDisplay, builtinPrefs, systemTheme === 'dark')
    applyChatComfortAttributes({
      chatWidth: effectiveChatWidth,
      chatFontSize,
      chatToolContrast,
      userMessageStyle,
      todoBarPlacement,
    })
  }, [
    mode,
    accent,
    ambient,
    reduceMotion,
    glassIntensity,
    builtinPrefs,
    systemTheme,
    resolvedDisplay,
    effectiveChatWidth,
    chatFontSize,
    chatToolContrast,
    userMessageStyle,
    todoBarPlacement,
  ])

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

  const setMode = useCallback((next: ThemeMode) => {
    const validNext = VALID_MODES.includes(next) ? next : 'dark'
    setModeState(validNext)
    if (validNext === 'system') {
      setSystemTheme(resolveSystemTheme())
    }
    writeStorage(MODE_KEY, validNext)
  }, [])

  const setAccent = useCallback((next: ThemeAccent) => {
    const validNext = VALID_ACCENTS.includes(next) ? next : 'violet'
    setAccentState(validNext)
    writeStorage(ACCENT_KEY, validNext)
  }, [])

  const setAmbient = useCallback((next: ThemeAmbient) => {
    const validNext = VALID_AMBIENTS.includes(next) ? next : 'on'
    setAmbientState(validNext)
    writeStorage(AMBIENT_KEY, validNext)
  }, [])

  const setReduceMotion = useCallback((next: boolean) => {
    const validNext = Boolean(next)
    setReduceMotionState(validNext)
    writeStorage(REDUCE_MOTION_KEY, validNext ? 'true' : 'false')
  }, [])

  const setGlassIntensity = useCallback((next: ThemeGlassIntensity) => {
    const validNext = (VALID_GLASS_INTENSITIES as readonly string[]).includes(next) ? next : 'standard'
    setGlassIntensityState(validNext)
    writeStorage(GLASS_KEY, validNext)
  }, [])

  const setChatWidth = useCallback(
    (next: ChatWidth) => {
      const validNext = VALID_CHAT_WIDTHS.includes(next) ? next : DEFAULT_CHAT_WIDTH
      setChatWidthState(validNext)
      writeStorage(CHAT_WIDTH_KEY, validNext)
    },
    [],
  )

  const setChatFontSize = useCallback((next: ChatFontSize) => {
    const validNext = VALID_CHAT_FONT_SIZES.includes(next) ? next : DEFAULT_CHAT_FONT_SIZE
    setChatFontSizeState(validNext)
    writeStorage(CHAT_FONT_KEY, validNext)
  }, [])

  const setChatToolContrast = useCallback((next: ChatToolContrast) => {
    const validNext = VALID_CHAT_TOOL_CONTRASTS.includes(next) ? next : DEFAULT_CHAT_TOOL_CONTRAST
    setChatToolContrastState(validNext)
    writeStorage(CHAT_CONTRAST_KEY, validNext)
  }, [])

  const setUserMessageStyle = useCallback((next: UserMessageStyle) => {
    const validNext = VALID_USER_MESSAGE_STYLES.includes(next) ? next : DEFAULT_USER_MESSAGE_STYLE
    setUserMessageStyleState(validNext)
    writeStorage(USER_MESSAGE_STYLE_KEY, validNext)
  }, [])

  const setTodoBarPlacement = useCallback((next: TodoBarPlacement) => {
    const validNext = VALID_TODO_BAR_PLACEMENTS.includes(next) ? next : 'agent-map'
    setTodoBarPlacementState(validNext)
    writeStorage(TODO_BAR_PLACEMENT_KEY, validNext)
  }, [])

  const setShowEffortBoost = useCallback((next: boolean) => {
    const validNext = Boolean(next)
    setShowEffortBoostState(validNext)
    writeStorage(SHOW_EFFORT_BOOST_KEY, validNext ? 'true' : 'false')
  }, [])

  const cycleMode = useCallback(() => {
    if (resolvedDisplay.kind === 'custom') {
      if (!resolvedDisplay.hasDualVariants) {
        return
      }
      setMode(resolvedDisplay.colorScheme === 'dark' ? 'light' : 'dark')
      return
    }
    const order: readonly ResolvedTheme[] = ['dark', 'light', 'carbon']
    const currentIdx = order.indexOf(resolvedTheme)
    const next = order[(currentIdx + 1) % order.length]
    setMode(next)
  }, [resolvedDisplay, resolvedTheme, setMode])

  const cycleChatWidth = useCallback(() => {
    const currentIdx = VALID_CHAT_WIDTHS.indexOf(chatWidth)
    const next = VALID_CHAT_WIDTHS[(currentIdx + 1) % VALID_CHAT_WIDTHS.length]
    setChatWidth(next)
  }, [chatWidth, setChatWidth])

  const exitSafeMode = useCallback(() => {
    deactivateSafeMode()
  }, [])

  useEffect(() => {
    if (typeof window === 'undefined') return
    const onKeyDown = (event: KeyboardEvent) => {
      if (isKeyboardCaptureEvent(event)) return
      if (event.altKey && event.shiftKey && !event.ctrlKey && !event.metaKey && event.key.toLowerCase() === 'w') {
        event.preventDefault()
        cycleChatWidth()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [cycleChatWidth])

  const value = useMemo<ThemeContextValue>(
    () => ({
      mode,
      resolvedTheme,
      accent,
      ambient,
      reduceMotion,
      glassIntensity,
      chatWidth,
      chatFontSize,
      chatToolContrast,
      userMessageStyle,
      todoBarPlacement,
      showEffortBoost,
      activeScope: runtimeSnapshot.scope,
      customThemeActive: resolvedDisplay.kind === 'custom',
      safeMode: runtimeSnapshot.safeMode,
      themeSidebarInitial,
      themeSetsChatWidth: themeChatWidthOverride !== null,
      setMode,
      setAccent,
      setAmbient,
      setReduceMotion,
      setGlassIntensity,
      setChatWidth,
      setChatFontSize,
      setChatToolContrast,
      setUserMessageStyle,
      setTodoBarPlacement,
      setShowEffortBoost,
      cycleMode,
      cycleChatWidth,
      exitSafeMode,
    }),
    [
      mode,
      resolvedTheme,
      accent,
      ambient,
      reduceMotion,
      glassIntensity,
      chatWidth,
      chatFontSize,
      chatToolContrast,
      userMessageStyle,
      todoBarPlacement,
      showEffortBoost,
      runtimeSnapshot.scope,
      runtimeSnapshot.safeMode,
      resolvedDisplay.kind,
      themeSidebarInitial,
      themeChatWidthOverride,
      setMode,
      setAccent,
      setAmbient,
      setReduceMotion,
      setGlassIntensity,
      setChatWidth,
      setChatFontSize,
      setChatToolContrast,
      setUserMessageStyle,
      setTodoBarPlacement,
      setShowEffortBoost,
      cycleMode,
      cycleChatWidth,
      exitSafeMode,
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
      chatWidth: DEFAULT_CHAT_WIDTH,
      chatFontSize: DEFAULT_CHAT_FONT_SIZE,
      chatToolContrast: DEFAULT_CHAT_TOOL_CONTRAST,
      userMessageStyle: DEFAULT_USER_MESSAGE_STYLE,
      todoBarPlacement: 'agent-map',
      showEffortBoost: false,
      activeScope: 'general',
      customThemeActive: false,
      safeMode: isSafeModeActive(),
      themeSidebarInitial: null,
      themeSetsChatWidth: false,
      setMode: () => {},
      setAccent: () => {},
      setAmbient: () => {},
      setReduceMotion: () => {},
      setGlassIntensity: () => {},
      setChatWidth: () => {},
      setChatFontSize: () => {},
      setChatToolContrast: () => {},
      setUserMessageStyle: () => {},
      setTodoBarPlacement: () => {},
      setShowEffortBoost: () => {},
      cycleMode: () => {},
      cycleChatWidth: () => {},
      exitSafeMode: () => {},
    }
  }
  return ctx
}
