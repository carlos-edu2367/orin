import { resetCustomThemeState, setCustomThemeState } from '../customThemeStore'
import type { CompiledChrome, CompiledTheme, ThemeScope, ThemeVariantName } from '../engine'
import { LAYOUT_ATTR_NAMES, type ComposedThemeLayout } from '../engine/layout'
import { getBuiltinWindowChrome, type BuiltinResolvedTheme } from './builtinChrome'
import type { ThemeBootEntry } from './cache'
import { setActiveThemeTerminal } from './terminal'

export const CUSTOM_THEME_STYLE_ID = 'orin-custom-theme'

export const MANAGED_CUSTOM_ATTRS = [
  'data-custom-theme',
  'data-theme-scope',
  'data-bubble-shape',
  'data-bubble-tail',
] as const

export const MANAGED_LAYOUT_ATTRS = LAYOUT_ATTR_NAMES

export type BuiltinThemePrefs = {
  readonly mode: 'dark' | 'carbon' | 'midnight' | 'forest' | 'light' | 'system'
  readonly accent: 'violet' | 'sapphire' | 'emerald' | 'amber' | 'rose' | 'mono'
  readonly glassIntensity: 'subtle' | 'standard' | 'vivid'
}

export type ThemeErrorCode = 'missing' | 'invalid' | 'compile_failed'

export type ThemeErrorNotice = {
  readonly key: string
  readonly code: ThemeErrorCode
  readonly ref: string
  readonly scope: ThemeScope
  readonly etag?: string
  readonly themeName?: string
  readonly detail?: string
}

export type ResolvedDisplayTheme =
  | {
      readonly kind: 'pending'
      readonly scope: ThemeScope
      readonly hasAnyCustomTheme: false
      readonly bootVariant: ThemeVariantName
      readonly bootBg: string
    }
  | {
      readonly kind: 'custom'
      readonly scope: ThemeScope
      readonly hasAnyCustomTheme: true
      readonly ref: string
      readonly themeId: string
      readonly etag: string
      readonly colorScheme: ThemeVariantName
      readonly css: string
      readonly attributes: Readonly<Record<string, string>>
      readonly layout: ComposedThemeLayout
      readonly chrome: CompiledChrome
      readonly hasDualVariants: boolean
      readonly compiled: CompiledTheme | null
      readonly isPreview?: boolean
    }
  | {
      readonly kind: 'builtin'
      readonly scope: ThemeScope
      readonly hasAnyCustomTheme: boolean
      readonly builtinMode: BuiltinResolvedTheme
      readonly layout: ComposedThemeLayout
      readonly chrome: CompiledChrome
      readonly errorNotice?: ThemeErrorNotice | null
      readonly isPreview?: boolean
    }

let lastSentChromeKey: string | null = null
let headObserver: MutationObserver | null = null
let observedHead: HTMLHeadElement | null = null

function updateThemeColorMeta(doc: Document, color: string): void {
  const head = doc.head
  if (!head) return
  let meta = head.querySelector<HTMLMetaElement>('meta[name="theme-color"]')
  if (!meta) {
    meta = doc.createElement('meta')
    meta.name = 'theme-color'
    head.appendChild(meta)
  }
  if (meta.getAttribute('content') !== color) {
    meta.setAttribute('content', color)
  }
}

function sendWindowThemeChrome(win: Window | undefined, chrome: CompiledChrome): void {
  if (!win?.orinDesktop?.setWindowTheme) return
  const key = `${chrome.background}|${chrome.symbol}`
  if (lastSentChromeKey === key) return
  lastSentChromeKey = key
  try {
    void win.orinDesktop.setWindowTheme({
      background: chrome.background,
      symbol: chrome.symbol,
    })
  } catch {
    // Ignore IPC errors when preload is unavailable
  }
}

function ensureHeadObserver(doc: Document): void {
  if (typeof MutationObserver !== 'function' || !doc.head) return
  if (headObserver && observedHead === doc.head) return
  headObserver?.disconnect()
  observedHead = doc.head
  headObserver = new MutationObserver(() => {
    const head = observedHead
    if (!head) return
    const styleEl = doc.getElementById(CUSTOM_THEME_STYLE_ID)
    if (styleEl && styleEl.parentNode === head && head.lastElementChild !== styleEl) {
      head.appendChild(styleEl)
    }
  })
  headObserver.observe(doc.head, { childList: true })
}

function syncLayoutAttributes(root: HTMLElement, layout: ComposedThemeLayout): void {
  for (const attr of MANAGED_LAYOUT_ATTRS) {
    const value = layout.attributes[attr]
    if (typeof value === 'string' && value.length > 0) {
      if (root.getAttribute(attr) !== value) {
        root.setAttribute(attr, value)
      }
    } else if (root.hasAttribute(attr)) {
      root.removeAttribute(attr)
    }
  }
}

export function applyBootInlineStyles(
  entry: ThemeBootEntry,
  doc: Document | undefined = typeof document === 'undefined' ? undefined : document,
): void {
  if (!doc || !doc.documentElement) return
  const root = doc.documentElement
  root.setAttribute('data-theme', entry.variant)
  root.style.setProperty('--orin-bg-primary', entry.bg)
  root.style.setProperty('--orin-page-bg', entry.bg)
  root.style.backgroundColor = entry.bg
  updateThemeColorMeta(doc, entry.bg)
}

export function clearBootInlineStyles(root: HTMLElement): void {
  if (root.style.backgroundColor) {
    root.style.removeProperty('background-color')
  }
  if (root.style.getPropertyValue('--orin-bg-primary')) {
    root.style.removeProperty('--orin-bg-primary')
  }
  if (root.style.getPropertyValue('--orin-page-bg')) {
    root.style.removeProperty('--orin-page-bg')
  }
}

export function disconnectThemeDomObserver(): void {
  headObserver?.disconnect()
  headObserver = null
  observedHead = null
  lastSentChromeKey = null
}

/**
 * Applies a resolved custom or built-in theme to the DOM in a single synchronous pass.
 * When `resolved.kind === 'pending'`, leaves the Stage 1 boot state completely untouched
 * (no flash of built-in data-theme, background, theme-color, or Desktop window chrome).
 */
export function applyThemeToDom(
  resolved: ResolvedDisplayTheme,
  prefs: BuiltinThemePrefs,
  doc: Document | undefined = typeof document === 'undefined' ? undefined : document,
  win: Window | undefined = typeof window === 'undefined' ? undefined : window,
): void {
  if (!doc || !doc.documentElement) return
  if (resolved.kind === 'pending') {
    return
  }

  const root = doc.documentElement
  clearBootInlineStyles(root)

  // Layout attributes depend on the composed layout (not on data-custom-theme of the current scope).
  syncLayoutAttributes(root, resolved.layout)

  if (resolved.kind === 'custom') {
    const head = doc.head
    if (head) {
      let styleEl = doc.getElementById(CUSTOM_THEME_STYLE_ID) as HTMLStyleElement | null
      if (!styleEl) {
        styleEl = doc.createElement('style')
        styleEl.id = CUSTOM_THEME_STYLE_ID
        head.appendChild(styleEl)
      } else if (head.lastElementChild !== styleEl) {
        head.appendChild(styleEl)
      }
      if (styleEl.textContent !== resolved.css) {
        styleEl.textContent = resolved.css
      }
      ensureHeadObserver(doc)
    }

    root.setAttribute('data-theme', resolved.colorScheme)

    const nextAttrs = resolved.attributes
    for (const attr of MANAGED_CUSTOM_ATTRS) {
      const value = nextAttrs[attr]
      if (typeof value === 'string' && value.length > 0) {
        root.setAttribute(attr, value)
      } else {
        root.removeAttribute(attr)
      }
    }
    root.setAttribute('data-theme-scope', resolved.scope)

    setCustomThemeState({
      active: true,
      variant: resolved.colorScheme,
      accent: prefs.accent,
      glass: prefs.glassIntensity,
    })
    setActiveThemeTerminal(resolved.compiled?.terminal ?? null)

    updateThemeColorMeta(doc, resolved.chrome.background)
    sendWindowThemeChrome(win, resolved.chrome)
    return
  }

  // Built-in theme (either no custom theme at all, `builtin:<mode>` in this scope, or safe mode)
  const existingStyle = doc.getElementById(CUSTOM_THEME_STYLE_ID)
  if (existingStyle) {
    existingStyle.remove()
  }

  root.removeAttribute('data-custom-theme')
  root.removeAttribute('data-bubble-shape')
  root.removeAttribute('data-bubble-tail')

  // Invariant: `data-theme-scope` exists ONLY when a custom theme is active in at least one scope.
  // Without any custom theme, zero new attributes are added to <html>.
  if (resolved.hasAnyCustomTheme) {
    root.setAttribute('data-theme-scope', resolved.scope)
  } else {
    root.removeAttribute('data-theme-scope')
  }

  root.setAttribute('data-theme', resolved.builtinMode)
  resetCustomThemeState()
  setActiveThemeTerminal(null)

  updateThemeColorMeta(doc, resolved.chrome.background)
  sendWindowThemeChrome(win, resolved.chrome)
}

/**
 * Strips all custom theme artifacts (including `data-layout-*`) immediately without depending on React.
 * Used by safe mode (`Ctrl+Alt+Shift+0` / `?theme=safe`) even if React has crashed.
 */
export function stripCustomThemeFromDom(
  fallbackBuiltin: BuiltinResolvedTheme = 'dark',
  doc: Document | undefined = typeof document === 'undefined' ? undefined : document,
  win: Window | undefined = typeof window === 'undefined' ? undefined : window,
): void {
  if (!doc || !doc.documentElement) return
  const root = doc.documentElement
  clearBootInlineStyles(root)
  const styleEl = doc.getElementById(CUSTOM_THEME_STYLE_ID)
  if (styleEl) styleEl.remove()
  for (const attr of MANAGED_CUSTOM_ATTRS) {
    root.removeAttribute(attr)
  }
  for (const attr of MANAGED_LAYOUT_ATTRS) {
    root.removeAttribute(attr)
  }
  root.setAttribute('data-theme', fallbackBuiltin)
  resetCustomThemeState()
  setActiveThemeTerminal(null)
  const chrome = getBuiltinWindowChrome(fallbackBuiltin)
  updateThemeColorMeta(doc, chrome.background)
  sendWindowThemeChrome(win, chrome)
}
