import { THEME_COMPILER_VERSION, type CompiledChrome, type ThemeScope, type ThemeVariantName } from '../engine'
import {
  EMPTY_COMPOSED_LAYOUT,
  LAYOUT_ATTR_ALLOWED_VALUES,
  LAYOUT_ATTR_NAMES,
  type ComposedThemeLayout,
  type ShellLockMode,
} from '../engine/layout'

export const BOOT_CACHE_KEY = 'orin.theme.boot.v1'
export const COMPILED_CACHE_KEY = 'orin.theme.compiled.v1'
/** Increment when the Stage 2 compiled cache schema changes (v4 adds shell geometry lock per scope). */
export const COMPILED_CACHE_VERSION = 4
export const MAX_CACHED_SCOPE_CSS_BYTES = 65_536
const MAX_CACHED_SHELL_CSS_BYTES = 16_384

const HEX6_RE = /^#[0-9a-fA-F]{6}$/
const SAFE_THEME_ID_RE = /^[a-zA-Z0-9._:-]{1,128}$/
const SAFE_APPROVED_CSS_HREF_RE = /^\/v1\/themes\/[a-zA-Z0-9._:-]{1,128}\/css\?v=[0-9a-f]{64}$/i
const VALID_SCOPES: readonly ThemeScope[] = ['general', 'chat', 'code', 'pulse']
const VALID_BOOT_SCOPES: readonly BootScopeName[] = ['general', 'pulse']
const VALID_BUILTIN_MODES = new Set(['dark', 'carbon', 'midnight', 'forest', 'light', 'system'])
const VALID_COMPOSER_WIDTHS = new Set(['narrow', 'wide', 'full'])

export type BootScopeName = 'general' | 'pulse'

export type ThemeBootEntry = {
  readonly variant: ThemeVariantName
  readonly bg: string
}

export type ThemeBootCache = {
  readonly v: 2
  readonly scopes: Partial<Record<BootScopeName, ThemeBootEntry>>
}

export type CachedCompiledCustomScope = {
  readonly kind: 'custom'
  readonly ref: string
  readonly themeId: string
  readonly etag: string
  readonly variant: ThemeVariantName
  readonly colorScheme: ThemeVariantName
  readonly css: string
  readonly attributes: Readonly<Record<string, string>>
  readonly chrome: CompiledChrome
  readonly hasDualVariants: boolean
  readonly layout: ComposedThemeLayout
  readonly approvedCssHref?: string | null
  readonly shellLock?: ShellLockMode | null
  readonly shellCss?: string | null
}

export type CachedCompiledBuiltinScope = {
  readonly kind: 'builtin'
  readonly builtinRefMode?: 'dark' | 'carbon' | 'midnight' | 'forest' | 'light' | 'system' | null
  readonly layout: ComposedThemeLayout
  readonly shellLock?: ShellLockMode | null
  readonly shellCss?: string | null
}

export type CachedCompiledScope = CachedCompiledCustomScope | CachedCompiledBuiltinScope

export type CachedCompiledScopeInput =
  | (Omit<CachedCompiledCustomScope, 'layout'> & { readonly layout?: ComposedThemeLayout })
  | (Omit<CachedCompiledBuiltinScope, 'layout'> & { readonly layout?: ComposedThemeLayout })

export type ThemeCompiledCache = {
  readonly v: typeof COMPILED_CACHE_VERSION
  readonly compilerVersion: number
  readonly userId: string
  readonly revision: number
  readonly hasAnyCustomTheme: boolean
  readonly scopes: Partial<Record<ThemeScope, CachedCompiledScope>>
}

export type ThemeCompiledCacheInput = {
  readonly v?: number
  readonly compilerVersion?: number
  readonly userId: string
  readonly revision: number
  readonly hasAnyCustomTheme: boolean
  readonly scopes: Partial<Record<ThemeScope, CachedCompiledScopeInput>>
}

export function resolveBootScopeForPathname(pathname: string | undefined): BootScopeName {
  if (typeof pathname === 'string' && /^\/pulse(?:\/|$)/.test(pathname)) {
    return 'pulse'
  }
  return 'general'
}

function safeStorageGet(key: string): string | null {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return null
    return window.localStorage.getItem(key)
  } catch {
    return null
  }
}

function safeStorageSet(key: string, value: string): void {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(key, value)
    }
  } catch {
    // Ignore restricted storage or quota exceeded
  }
}

function safeStorageRemove(key: string): void {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.removeItem(key)
    }
  } catch {
    // Ignore restricted storage
  }
}

function byteLength(text: string): number {
  return new TextEncoder().encode(text).byteLength
}

function validateBootEntry(value: unknown): ThemeBootEntry | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const rec = value as Record<string, unknown>
  if (rec.variant !== 'dark' && rec.variant !== 'light') return null
  if (typeof rec.bg !== 'string' || !HEX6_RE.test(rec.bg)) return null
  return { variant: rec.variant, bg: rec.bg }
}

function validateCachedLayout(value: unknown): ComposedThemeLayout | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const rec = value as Record<string, unknown>
  if (!rec.attributes || typeof rec.attributes !== 'object' || Array.isArray(rec.attributes)) return null

  const attributes: Record<string, string> = {}
  const rawAttrs = rec.attributes as Record<string, unknown>
  for (const attr of LAYOUT_ATTR_NAMES) {
    const val = rawAttrs[attr]
    if (val === undefined) continue
    if (typeof val !== 'string' || !LAYOUT_ATTR_ALLOWED_VALUES[attr].has(val)) {
      return null
    }
    attributes[attr] = val
  }

  let sidebarInitial: 'open' | 'collapsed' | null = null
  if (rec.sidebarInitial === 'open' || rec.sidebarInitial === 'collapsed') {
    sidebarInitial = rec.sidebarInitial
  } else if (rec.sidebarInitial !== null && rec.sidebarInitial !== undefined) {
    return null
  }

  let composerWidth: 'narrow' | 'wide' | 'full' | null = null
  if (typeof rec.composerWidth === 'string' && VALID_COMPOSER_WIDTHS.has(rec.composerWidth)) {
    composerWidth = rec.composerWidth as 'narrow' | 'wide' | 'full'
  } else if (rec.composerWidth !== null && rec.composerWidth !== undefined) {
    return null
  }

  return { attributes, sidebarInitial, composerWidth }
}

export function readBootCache(): ThemeBootCache | null {
  const raw = safeStorageGet(BOOT_CACHE_KEY)
  if (!raw) return null
  try {
    const parsed = JSON.parse(raw) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null
    const rec = parsed as Record<string, unknown>
    if (rec.v !== 2 || !rec.scopes || typeof rec.scopes !== 'object' || Array.isArray(rec.scopes)) {
      return null
    }
    const rawScopes = rec.scopes as Record<string, unknown>
    const scopes: Partial<Record<BootScopeName, ThemeBootEntry>> = {}
    for (const sc of VALID_BOOT_SCOPES) {
      const entry = validateBootEntry(rawScopes[sc])
      if (entry) scopes[sc] = entry
    }
    if (Object.keys(scopes).length === 0) return null
    return { v: 2, scopes }
  } catch {
    return null
  }
}

export function readBootCacheEntry(
  pathname: string | undefined = typeof window !== 'undefined' ? window.location?.pathname : '/',
): ThemeBootEntry | null {
  const cache = readBootCache()
  if (!cache) return null
  const bootScope = resolveBootScopeForPathname(pathname)
  return cache.scopes[bootScope] ?? null
}

export function writeBootCache(scopes: Partial<Record<BootScopeName, ThemeBootEntry>>): void {
  const validated: Partial<Record<BootScopeName, ThemeBootEntry>> = {}
  for (const sc of VALID_BOOT_SCOPES) {
    const entry = validateBootEntry(scopes[sc])
    if (entry) validated[sc] = entry
  }
  if (Object.keys(validated).length === 0) {
    clearBootCache()
    return
  }
  const payload: ThemeBootCache = { v: 2, scopes: validated }
  safeStorageSet(BOOT_CACHE_KEY, JSON.stringify(payload))
}

export function clearBootCache(): void {
  safeStorageRemove(BOOT_CACHE_KEY)
}

function validateCachedShellFields(rec: Record<string, unknown>): {
  shellLock: ShellLockMode | null
  shellCss: string | null
} | null {
  let shellLock: ShellLockMode | null = null
  if (rec.shellLock === 'builtin' || rec.shellLock === 'custom') {
    shellLock = rec.shellLock
  } else if (rec.shellLock !== null && rec.shellLock !== undefined) {
    return null
  }
  let shellCss: string | null = null
  if (typeof rec.shellCss === 'string') {
    if (byteLength(rec.shellCss) > MAX_CACHED_SHELL_CSS_BYTES) return null
    shellCss = rec.shellCss
  } else if (rec.shellCss !== null && rec.shellCss !== undefined) {
    return null
  }
  return { shellLock, shellCss }
}

function validateCachedScope(value: unknown): CachedCompiledScope | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const rec = value as Record<string, unknown>
  const layout = validateCachedLayout(rec.layout)
  if (!layout) return null
  const shell = validateCachedShellFields(rec)
  if (!shell) return null

  if (rec.kind === 'builtin') {
    const rawMode = rec.builtinRefMode
    const builtinRefMode =
      typeof rawMode === 'string' && VALID_BUILTIN_MODES.has(rawMode)
        ? (rawMode as CachedCompiledBuiltinScope['builtinRefMode'])
        : null
    return {
      kind: 'builtin',
      builtinRefMode,
      layout,
      ...(shell.shellLock ? { shellLock: shell.shellLock } : {}),
      ...(shell.shellCss ? { shellCss: shell.shellCss } : {}),
    }
  }
  if (rec.kind !== 'custom') return null
  if (typeof rec.ref !== 'string' || !SAFE_THEME_ID_RE.test(rec.ref)) return null
  if (typeof rec.themeId !== 'string' || !SAFE_THEME_ID_RE.test(rec.themeId)) return null
  if (typeof rec.etag !== 'string') return null
  if (rec.variant !== 'dark' && rec.variant !== 'light') return null
  if (rec.colorScheme !== 'dark' && rec.colorScheme !== 'light') return null
  if (typeof rec.css !== 'string' || byteLength(rec.css) > MAX_CACHED_SCOPE_CSS_BYTES) return null
  if (!rec.attributes || typeof rec.attributes !== 'object' || Array.isArray(rec.attributes)) return null
  const attributes: Record<string, string> = {}
  for (const [k, v] of Object.entries(rec.attributes as Record<string, unknown>)) {
    if (k === '__proto__' || k === 'constructor' || k === 'prototype') continue
    if (typeof v !== 'string') return null
    attributes[k] = v
  }
  if (!rec.chrome || typeof rec.chrome !== 'object' || Array.isArray(rec.chrome)) return null
  const chrome = rec.chrome as Record<string, unknown>
  if (typeof chrome.background !== 'string' || !HEX6_RE.test(chrome.background)) return null
  if (typeof chrome.symbol !== 'string' || !HEX6_RE.test(chrome.symbol)) return null

  const approvedCssHref =
    typeof rec.approvedCssHref === 'string' && SAFE_APPROVED_CSS_HREF_RE.test(rec.approvedCssHref)
      ? rec.approvedCssHref
      : null

  return {
    kind: 'custom',
    ref: rec.ref,
    themeId: rec.themeId,
    etag: rec.etag,
    variant: rec.variant,
    colorScheme: rec.colorScheme,
    css: rec.css,
    attributes,
    chrome: { background: chrome.background, symbol: chrome.symbol },
    hasDualVariants: rec.hasDualVariants === true,
    layout,
    ...(approvedCssHref ? { approvedCssHref } : {}),
    ...(shell.shellLock ? { shellLock: shell.shellLock } : {}),
    ...(shell.shellCss ? { shellCss: shell.shellCss } : {}),
  }
}

/**
 * Reads Stage 2 compiled cache ONLY when the stored `userId` matches the confirmed user.
 * When a different user is stored, both Stage 1 and Stage 2 caches are immediately discarded.
 * When cache format version or compiler version differs, only Stage 2 is discarded so Stage 1 boot colors stay intact.
 */
export function readCompiledCache(expectedUserId: string): ThemeCompiledCache | null {
  if (!expectedUserId) return null
  const raw = safeStorageGet(COMPILED_CACHE_KEY)
  if (!raw) return null
  try {
    const parsed = JSON.parse(raw) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      clearAllThemeCaches()
      return null
    }
    const rec = parsed as Record<string, unknown>
    if (typeof rec.userId !== 'string' || rec.userId !== expectedUserId) {
      clearAllThemeCaches()
      return null
    }
    if (rec.v !== COMPILED_CACHE_VERSION || rec.compilerVersion !== THEME_COMPILER_VERSION) {
      clearCompiledCache()
      return null
    }
    const revision = typeof rec.revision === 'number' && Number.isFinite(rec.revision) ? rec.revision : 0
    const rawScopes = rec.scopes
    if (!rawScopes || typeof rawScopes !== 'object' || Array.isArray(rawScopes)) {
      clearAllThemeCaches()
      return null
    }
    const scopes: Partial<Record<ThemeScope, CachedCompiledScope>> = {}
    for (const scope of VALID_SCOPES) {
      const entry = (rawScopes as Record<string, unknown>)[scope]
      if (entry === undefined) continue
      const validated = validateCachedScope(entry)
      if (validated) scopes[scope] = validated
    }
    return {
      v: COMPILED_CACHE_VERSION,
      compilerVersion: THEME_COMPILER_VERSION,
      userId: rec.userId,
      revision,
      hasAnyCustomTheme: rec.hasAnyCustomTheme === true,
      scopes,
    }
  } catch {
    clearAllThemeCaches()
    return null
  }
}

export function writeCompiledCache(cache: ThemeCompiledCacheInput): void {
  if (!cache.userId) return
  const filteredScopes: Partial<Record<ThemeScope, CachedCompiledScope>> = {}
  for (const scope of VALID_SCOPES) {
    const entry = cache.scopes[scope]
    if (!entry) continue
    const layout = entry.layout ?? EMPTY_COMPOSED_LAYOUT
    const safeShellCss =
      typeof entry.shellCss === 'string' && byteLength(entry.shellCss) <= MAX_CACHED_SHELL_CSS_BYTES
        ? entry.shellCss
        : null
    if (entry.kind === 'custom' && byteLength(entry.css) > MAX_CACHED_SCOPE_CSS_BYTES) {
      filteredScopes[scope] = {
        kind: 'builtin',
        builtinRefMode: null,
        layout,
        ...(entry.shellLock ? { shellLock: entry.shellLock } : {}),
        ...(safeShellCss ? { shellCss: safeShellCss } : {}),
      }
      continue
    }
    filteredScopes[scope] = {
      ...entry,
      layout,
      ...(entry.shellLock ? { shellLock: entry.shellLock } : { shellLock: undefined }),
      ...(safeShellCss ? { shellCss: safeShellCss } : { shellCss: undefined }),
    }
  }
  const payload: ThemeCompiledCache = {
    v: COMPILED_CACHE_VERSION,
    compilerVersion: cache.compilerVersion ?? THEME_COMPILER_VERSION,
    userId: cache.userId,
    revision: cache.revision,
    hasAnyCustomTheme: cache.hasAnyCustomTheme,
    scopes: filteredScopes,
  }
  safeStorageSet(COMPILED_CACHE_KEY, JSON.stringify(payload))
}

export function clearCompiledCache(): void {
  safeStorageRemove(COMPILED_CACHE_KEY)
}

export function clearAllThemeCaches(): void {
  clearBootCache()
  clearCompiledCache()
}
