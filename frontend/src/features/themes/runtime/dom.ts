import { resetCustomThemeState, setCustomThemeState } from '../customThemeStore'
import type { CompiledChrome, CompiledTheme, ThemeScope, ThemeVariantName } from '../engine'
import { LAYOUT_ATTR_NAMES, type ComposedThemeLayout, type ShellLockMode } from '../engine/layout'
import { getBuiltinWindowChrome, type BuiltinResolvedTheme } from './builtinChrome'
import type { ThemeBootEntry } from './cache'
import { setActiveThemeTerminal } from './terminal'

export const CUSTOM_THEME_STYLE_ID = 'orin-custom-theme'
export const SHELL_THEME_STYLE_ID = 'orin-theme-shell'
export const SHELL_LOCK_ATTR = 'data-shell-lock'
export const THEME_SWITCHING_ATTR = 'data-theme-switching'
export const CUSTOM_THEME_CSS_LINK_ATTR = 'data-orin-theme-css'
const CUSTOM_THEME_CSS_LINK_SELECTOR = `link[${CUSTOM_THEME_CSS_LINK_ATTR}]`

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
      readonly approvedCssHref?: string | null
      readonly shellLock?: ShellLockMode | null
      readonly shellCss?: string | null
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
      readonly shellLock?: ShellLockMode | null
      readonly shellCss?: string | null
      readonly isPreview?: boolean
    }

let lastSentChromeKey: string | null = null
let headObserver: MutationObserver | null = null
let observedHead: HTMLHeadElement | null = null
let cssLinkGeneration = 0
let desiredCssHref: string | null = null
let transitionSuppressGeneration = 0
let transitionSuppressRaf: number | null = null
let transitionSuppressRaf2: number | null = null

function setAttrIfChanged(el: Element, name: string, value: string): void {
  if (el.getAttribute(name) !== value) {
    el.setAttribute(name, value)
  }
}

function removeAttrIfPresent(el: Element, name: string): void {
  if (el.hasAttribute(name)) {
    el.removeAttribute(name)
  }
}

function cancelTransitionSuppression(root?: HTMLElement | null, win?: Window): void {
  transitionSuppressGeneration += 1
  if (transitionSuppressRaf !== null && typeof win?.cancelAnimationFrame === 'function') {
    win.cancelAnimationFrame(transitionSuppressRaf)
  }
  transitionSuppressRaf = null
  if (transitionSuppressRaf2 !== null && typeof win?.cancelAnimationFrame === 'function') {
    win.cancelAnimationFrame(transitionSuppressRaf2)
  }
  transitionSuppressRaf2 = null
  if (root) {
    removeAttrIfPresent(root, THEME_SWITCHING_ATTR)
  }
}

function suppressTransitionsForNextPaint(root: HTMLElement, win: Window | undefined): void {
  if (!win || typeof win.requestAnimationFrame !== 'function') return
  cancelTransitionSuppression(undefined, win)
  const myGen = transitionSuppressGeneration
  setAttrIfChanged(root, THEME_SWITCHING_ATTR, '')
  transitionSuppressRaf = win.requestAnimationFrame(() => {
    transitionSuppressRaf = null
    if (myGen !== transitionSuppressGeneration) return
    // Wait for the painted frame to complete before restoring transitions on the next frame,
    // avoiding a second style recalc inside the switch frame itself.
    transitionSuppressRaf2 = win.requestAnimationFrame(() => {
      transitionSuppressRaf2 = null
      if (myGen !== transitionSuppressGeneration) return
      removeAttrIfPresent(root, THEME_SWITCHING_ATTR)
    })
  })
}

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

function getManagedCssLinks(head: HTMLHeadElement): HTMLLinkElement[] {
  return Array.from(head.querySelectorAll<HTMLLinkElement>(CUSTOM_THEME_CSS_LINK_SELECTOR))
}

function keepThemeNodesAtEndOfHead(doc: Document): void {
  const head = doc.head
  if (!head) return
  const shellStyleEl = doc.getElementById(SHELL_THEME_STYLE_ID)
  const styleEl = doc.getElementById(CUSTOM_THEME_STYLE_ID)
  const links = getManagedCssLinks(head)
  const desiredTail: Element[] = []
  if (shellStyleEl && shellStyleEl.parentNode === head) {
    desiredTail.push(shellStyleEl)
  }
  if (styleEl && styleEl.parentNode === head) {
    desiredTail.push(styleEl)
  }
  for (const link of links) {
    if (link.parentNode === head) {
      desiredTail.push(link)
    }
  }
  if (desiredTail.length === 0) return

  const children = Array.from(head.children)
  const startIndex = children.length - desiredTail.length
  let alreadyOrdered = startIndex >= 0
  if (alreadyOrdered) {
    for (let i = 0; i < desiredTail.length; i += 1) {
      if (children[startIndex + i] !== desiredTail[i]) {
        alreadyOrdered = false
        break
      }
    }
  }
  if (alreadyOrdered) return

  for (const node of desiredTail) {
    head.appendChild(node)
  }
}

function removeAllThemeCssLinks(doc: Document): void {
  cssLinkGeneration += 1
  desiredCssHref = null
  const head = doc.head
  if (!head) return
  for (const link of getManagedCssLinks(head)) {
    link.remove()
  }
}

function syncApprovedThemeCssLink(doc: Document, nextHref: string | null): void {
  const head = doc.head
  if (!head) return
  if (!nextHref) {
    removeAllThemeCssLinks(doc)
    return
  }

  desiredCssHref = nextHref
  const existingLinks = getManagedCssLinks(head)

  const alreadyActive = existingLinks.find(
    (link) =>
      link.getAttribute('href') === nextHref &&
      link.getAttribute(CUSTOM_THEME_CSS_LINK_ATTR) !== 'loading' &&
      link.getAttribute(CUSTOM_THEME_CSS_LINK_ATTR) !== 'stale',
  )
  if (alreadyActive) {
    for (const link of existingLinks) {
      if (link !== alreadyActive) link.remove()
    }
    keepThemeNodesAtEndOfHead(doc)
    return
  }

  const alreadyLoading = existingLinks.find(
    (link) =>
      link.getAttribute('href') === nextHref &&
      link.getAttribute(CUSTOM_THEME_CSS_LINK_ATTR) === 'loading',
  )
  if (alreadyLoading) {
    keepThemeNodesAtEndOfHead(doc)
    return
  }

  const myGen = ++cssLinkGeneration

  if (existingLinks.length === 0) {
    const link = doc.createElement('link')
    link.rel = 'stylesheet'
    link.setAttribute(CUSTOM_THEME_CSS_LINK_ATTR, '')
    link.href = nextHref
    head.appendChild(link)
    keepThemeNodesAtEndOfHead(doc)
    return
  }

  // Flicker-free swap: keep the previous active stylesheet(s) as `stale` until the new one finishes loading.
  const staleLinks: HTMLLinkElement[] = []
  for (const link of existingLinks) {
    if (link.getAttribute(CUSTOM_THEME_CSS_LINK_ATTR) === 'loading') {
      link.remove()
    } else {
      link.setAttribute(CUSTOM_THEME_CSS_LINK_ATTR, 'stale')
      staleLinks.push(link)
    }
  }

  const nextLink = doc.createElement('link')
  nextLink.rel = 'stylesheet'
  nextLink.setAttribute(CUSTOM_THEME_CSS_LINK_ATTR, 'loading')
  nextLink.href = nextHref

  const cleanupStale = () => {
    for (const stale of staleLinks) {
      if (stale.isConnected) stale.remove()
    }
  }

  const handleLoad = () => {
    nextLink.removeEventListener('load', handleLoad)
    nextLink.removeEventListener('error', handleError)
    if (myGen !== cssLinkGeneration || desiredCssHref !== nextHref || !nextLink.isConnected) {
      if (nextLink.isConnected && desiredCssHref !== nextHref) {
        nextLink.remove()
      }
      return
    }
    nextLink.setAttribute(CUSTOM_THEME_CSS_LINK_ATTR, '')
    cleanupStale()
    keepThemeNodesAtEndOfHead(doc)
  }

  const handleError = () => {
    nextLink.removeEventListener('load', handleLoad)
    nextLink.removeEventListener('error', handleError)
    if (nextLink.isConnected) {
      nextLink.remove()
    }
    if (myGen === cssLinkGeneration) {
      cleanupStale()
    }
  }

  nextLink.addEventListener('load', handleLoad)
  nextLink.addEventListener('error', handleError)
  head.appendChild(nextLink)
  keepThemeNodesAtEndOfHead(doc)
}

function ensureHeadObserver(doc: Document): void {
  if (typeof MutationObserver !== 'function' || !doc.head) return
  if (headObserver && observedHead === doc.head) return
  headObserver?.disconnect()
  observedHead = doc.head
  headObserver = new MutationObserver(() => {
    const head = observedHead
    if (!head) return
    keepThemeNodesAtEndOfHead(doc)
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
  cssLinkGeneration += 1
  desiredCssHref = null
  cancelTransitionSuppression(
    typeof document !== 'undefined' ? document.documentElement : null,
    typeof window !== 'undefined' ? window : undefined,
  )
}

function syncShellGeometryDom(
  doc: Document,
  root: HTMLElement,
  shellLock: ShellLockMode | null | undefined,
  shellCss: string | null | undefined,
): void {
  if (shellLock === 'builtin' || shellLock === 'custom') {
    setAttrIfChanged(root, SHELL_LOCK_ATTR, shellLock)
  } else {
    removeAttrIfPresent(root, SHELL_LOCK_ATTR)
  }

  const head = doc.head
  if (!head) return
  const existingShell = doc.getElementById(SHELL_THEME_STYLE_ID) as HTMLStyleElement | null
  if (shellLock === 'custom' && typeof shellCss === 'string' && shellCss.length > 0) {
    let shellEl = existingShell
    if (!shellEl) {
      shellEl = doc.createElement('style')
      shellEl.id = SHELL_THEME_STYLE_ID
      head.appendChild(shellEl)
    }
    if (shellEl.textContent !== shellCss) {
      shellEl.textContent = shellCss
    }
  } else if (existingShell) {
    existingShell.remove()
  }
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
  const existingStyleEl = doc.getElementById(CUSTOM_THEME_STYLE_ID) as HTMLStyleElement | null
  const existingShellEl = doc.getElementById(SHELL_THEME_STYLE_ID) as HTMLStyleElement | null
  const wasCustom = root.hasAttribute('data-custom-theme') || existingStyleEl !== null
  const nextIsCustom = resolved.kind === 'custom'

  const nextCustomId = nextIsCustom ? (resolved.attributes['data-custom-theme'] ?? null) : null
  const nextDataTheme = nextIsCustom ? resolved.colorScheme : resolved.builtinMode
  const nextCss = nextIsCustom ? resolved.css : null
  const nextShellLock = resolved.shellLock ?? null
  const nextShellCss = nextShellLock === 'custom' ? (resolved.shellCss ?? null) : null
  const nextApprovedHref =
    nextIsCustom && !resolved.isPreview && typeof resolved.approvedCssHref === 'string' && resolved.approvedCssHref.length > 0
      ? resolved.approvedCssHref
      : null

  const themeVisualChanged =
    (wasCustom || nextIsCustom) &&
    (root.getAttribute('data-custom-theme') !== nextCustomId ||
      root.getAttribute('data-theme') !== nextDataTheme ||
      (existingStyleEl?.textContent ?? null) !== nextCss ||
      root.getAttribute(SHELL_LOCK_ATTR) !== nextShellLock ||
      (existingShellEl?.textContent ?? null) !== nextShellCss ||
      desiredCssHref !== nextApprovedHref)

  const hasRenderedUi = Boolean(doc.body && doc.body.firstElementChild)
  if (themeVisualChanged && hasRenderedUi) {
    suppressTransitionsForNextPaint(root, win)
  }

  clearBootInlineStyles(root)

  // Layout attributes depend on the composed layout (not on data-custom-theme of the current scope).
  syncLayoutAttributes(root, resolved.layout)
  syncShellGeometryDom(doc, root, nextShellLock, nextShellCss)

  if (resolved.kind === 'custom') {
    const head = doc.head
    if (head) {
      let styleEl = existingStyleEl
      if (!styleEl) {
        styleEl = doc.createElement('style')
        styleEl.id = CUSTOM_THEME_STYLE_ID
        head.appendChild(styleEl)
      }
      if (styleEl.textContent !== resolved.css) {
        styleEl.textContent = resolved.css
      }
      syncApprovedThemeCssLink(doc, nextApprovedHref)
      keepThemeNodesAtEndOfHead(doc)
      ensureHeadObserver(doc)
    }

    setAttrIfChanged(root, 'data-theme', resolved.colorScheme)

    const nextAttrs = resolved.attributes
    for (const attr of MANAGED_CUSTOM_ATTRS) {
      const value = nextAttrs[attr]
      if (typeof value === 'string' && value.length > 0) {
        setAttrIfChanged(root, attr, value)
      } else {
        removeAttrIfPresent(root, attr)
      }
    }
    setAttrIfChanged(root, 'data-theme-scope', resolved.scope)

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
  removeAllThemeCssLinks(doc)
  if (existingStyleEl) {
    existingStyleEl.remove()
  }

  removeAttrIfPresent(root, 'data-custom-theme')
  removeAttrIfPresent(root, 'data-bubble-shape')
  removeAttrIfPresent(root, 'data-bubble-tail')

  // Invariant: `data-theme-scope` exists ONLY when a custom theme is active in at least one scope.
  // Without any custom theme, zero new attributes are added to <html>.
  if (resolved.hasAnyCustomTheme) {
    setAttrIfChanged(root, 'data-theme-scope', resolved.scope)
    if (nextShellLock === 'custom') {
      keepThemeNodesAtEndOfHead(doc)
      ensureHeadObserver(doc)
    }
  } else {
    removeAttrIfPresent(root, 'data-theme-scope')
  }

  setAttrIfChanged(root, 'data-theme', resolved.builtinMode)
  resetCustomThemeState()
  setActiveThemeTerminal(null)

  updateThemeColorMeta(doc, resolved.chrome.background)
  sendWindowThemeChrome(win, resolved.chrome)
}

/**
 * Strips all custom theme artifacts (including `data-layout-*`, `data-shell-lock`, and
 * `data-theme-switching`) immediately without depending on React.
 * Used by safe mode (`Ctrl+Alt+Shift+0` / `?theme=safe`) even if React has crashed.
 */
export function stripCustomThemeFromDom(
  fallbackBuiltin: BuiltinResolvedTheme = 'dark',
  doc: Document | undefined = typeof document === 'undefined' ? undefined : document,
  win: Window | undefined = typeof window === 'undefined' ? undefined : window,
): void {
  if (!doc || !doc.documentElement) return
  const root = doc.documentElement
  cancelTransitionSuppression(root, win)
  clearBootInlineStyles(root)
  removeAllThemeCssLinks(doc)
  const styleEl = doc.getElementById(CUSTOM_THEME_STYLE_ID)
  if (styleEl) styleEl.remove()
  const shellStyleEl = doc.getElementById(SHELL_THEME_STYLE_ID)
  if (shellStyleEl) shellStyleEl.remove()
  removeAttrIfPresent(root, SHELL_LOCK_ATTR)
  for (const attr of MANAGED_CUSTOM_ATTRS) {
    removeAttrIfPresent(root, attr)
  }
  for (const attr of MANAGED_LAYOUT_ATTRS) {
    removeAttrIfPresent(root, attr)
  }
  setAttrIfChanged(root, 'data-theme', fallbackBuiltin)
  resetCustomThemeState()
  setActiveThemeTerminal(null)
  const chrome = getBuiltinWindowChrome(fallbackBuiltin)
  updateThemeColorMeta(doc, chrome.background)
  sendWindowThemeChrome(win, chrome)
}
