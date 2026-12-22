import type { ActiveThemesResponse, ThemeDetail } from '../../../api/themes'
import {
  THEME_COMPILER_VERSION,
  compileTheme,
  resolveVariant,
  type CompiledTheme,
  type ThemeScope,
  type ThemeVariantName,
  type ThemeVariantPreference,
} from '../engine'
import { getBuiltinWindowChrome, type BuiltinResolvedTheme } from './builtinChrome'
import {
  clearAllThemeCaches,
  readBootCacheEntry,
  readCompiledCache,
  writeBootCache,
  writeCompiledCache,
  type BootScopeName,
  type CachedCompiledScope,
  type ThemeBootEntry,
  type ThemeCompiledCache,
} from './cache'
import type {
  BuiltinThemePrefs,
  ResolvedDisplayTheme,
  ThemeErrorCode,
  ThemeErrorNotice,
} from './dom'
import { isSafeModeActive, isSafeModeBannerHidden, subscribeSafeMode } from './safeMode'

export type { ThemeErrorCode, ThemeErrorNotice }

const MAX_COMPILED_MEMO = 32
const VALID_BUILTIN_REF_MODES = new Set(['dark', 'carbon', 'midnight', 'forest', 'light', 'system'])
const ALL_SCOPES: readonly ThemeScope[] = ['general', 'chat', 'code', 'pulse']
const BOOT_SCOPES: readonly BootScopeName[] = ['general', 'pulse']

export type ThemeRuntimeSnapshot = {
  readonly userId: string | null
  readonly scope: ThemeScope
  readonly active: ActiveThemesResponse | null
  readonly revision: number
  readonly safeMode: boolean
  readonly safeModeBannerHidden: boolean
  readonly bootSettled: boolean
  readonly errorNotice: ThemeErrorNotice | null
  readonly hasHydratedCache: boolean
}

export type ThemeAssetUrlResolver = (ref: string, id: string, assetName: string) => string

export type ThemeRuntimeStoreOptions = {
  assetUrlResolver?: ThemeAssetUrlResolver
  subscribeGlobalSafeMode?: boolean
}

function defaultAssetUrlResolver(ref: string, id: string, assetName: string): string {
  const encodedId = encodeURIComponent(id)
  const encodedName = encodeURIComponent(assetName)
  if (ref.startsWith('preset:')) {
    return `/v1/theme-presets/${encodedId}/assets/${encodedName}`
  }
  return `/v1/themes/${encodedId}/assets/${encodedName}`
}

function resolveBuiltinPrefMode(
  mode: BuiltinThemePrefs['mode'],
  systemDark: boolean,
): BuiltinResolvedTheme {
  if (mode === 'system') return systemDark ? 'dark' : 'light'
  return mode
}

function toVariantPreference(mode: BuiltinThemePrefs['mode']): ThemeVariantPreference {
  if (mode === 'light') return 'light'
  if (mode === 'system') return 'system'
  return 'dark'
}

function hasAnyCustomThemeRef(active: ActiveThemesResponse | null): boolean {
  if (!active) return false
  for (const scope of ALL_SCOPES) {
    const ref = active.refs[scope]
    if (typeof ref === 'string' && (ref.startsWith('custom:') || ref.startsWith('preset:'))) {
      return true
    }
  }
  return false
}

function hasDualVariantsInDetail(detail: ThemeDetail): boolean {
  const variants = detail.theme?.variants
  return Boolean(variants && variants.dark && variants.light)
}

function isRefStillReferenced(active: ActiveThemesResponse, ref: string): boolean {
  for (const scope of ALL_SCOPES) {
    if (active.refs[scope] === ref) return true
  }
  return false
}

export class ThemeRuntimeStore {
  private readonly assetUrlResolver: ThemeAssetUrlResolver
  private readonly listeners = new Set<() => void>()
  private readonly compiledMemo = new Map<string, CompiledTheme>()
  private readonly dismissedErrorKeys = new Set<string>()
  private userId: string | null = null
  private scope: ThemeScope = 'general'
  private active: ActiveThemesResponse | null = null
  private hydratedCache: ThemeCompiledCache | null = null
  private lastAppliedRevision = -1
  private bootSettled = false
  private errorNotice: ThemeErrorNotice | null = null
  private safeModeOverride: boolean | null = null
  private lastPersistedCacheKey: string | null = null
  private cachedSnapshot: ThemeRuntimeSnapshot | null = null
  private unsubSafeMode: (() => void) | null = null

  constructor(options: ThemeRuntimeStoreOptions = {}) {
    this.assetUrlResolver = options.assetUrlResolver ?? defaultAssetUrlResolver
    if (options.subscribeGlobalSafeMode !== false) {
      this.unsubSafeMode = subscribeSafeMode(() => {
        this.invalidateSnapshot()
        this.emit()
      })
    }
  }

  private getEffectiveSafeMode(): boolean {
    return this.safeModeOverride !== null ? this.safeModeOverride : isSafeModeActive()
  }

  private invalidateSnapshot(): void {
    this.cachedSnapshot = null
  }

  private emit(): void {
    for (const listener of Array.from(this.listeners)) {
      listener()
    }
  }

  getSnapshot = (): ThemeRuntimeSnapshot => {
    const safeMode = this.getEffectiveSafeMode()
    const safeModeBannerHidden = safeMode ? isSafeModeBannerHidden() : false
    if (
      this.cachedSnapshot &&
      this.cachedSnapshot.safeMode === safeMode &&
      this.cachedSnapshot.safeModeBannerHidden === safeModeBannerHidden
    ) {
      return this.cachedSnapshot
    }
    this.cachedSnapshot = Object.freeze({
      userId: this.userId,
      scope: this.scope,
      active: this.active,
      revision: this.lastAppliedRevision,
      safeMode,
      safeModeBannerHidden,
      bootSettled: this.bootSettled,
      errorNotice: this.errorNotice,
      hasHydratedCache: this.hydratedCache !== null,
    })
    return this.cachedSnapshot
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener)
    return () => {
      this.listeners.delete(listener)
    }
  }

  setSafeModeOverride(value: boolean | null): void {
    if (this.safeModeOverride === value) return
    this.safeModeOverride = value
    this.invalidateSnapshot()
    this.emit()
  }

  /**
   * Ends the initial Stage 1 boot pending state (e.g. on `/active` fetch failure or navigating to `/login`).
   */
  markBootSettled(): void {
    if (this.bootSettled) return
    this.bootSettled = true
    this.invalidateSnapshot()
    this.emit()
  }

  /**
   * Binds the confirmed user id. Switching to a different user discards any previous user's
   * in-memory state and Stage 1 + Stage 2 localStorage caches before hydrating the new user's cache.
   */
  setAuthenticatedUser(nextUserId: string | null): void {
    const normalized = typeof nextUserId === 'string' && nextUserId.length > 0 ? nextUserId : null
    if (normalized === null) {
      this.resetSession()
      return
    }
    if (this.userId === normalized) {
      return
    }
    const previousUserId = this.userId
    this.userId = normalized
    this.lastPersistedCacheKey = null
    if (previousUserId !== null && previousUserId !== normalized) {
      this.active = null
      this.lastAppliedRevision = -1
      this.errorNotice = null
      this.compiledMemo.clear()
      this.dismissedErrorKeys.clear()
    }
    // Stage 2 cache is read ONLY for the confirmed userId; mismatched userId clears both caches.
    this.hydratedCache = readCompiledCache(normalized)
    if (this.hydratedCache !== null) {
      this.bootSettled = true
    }
    this.invalidateSnapshot()
    this.emit()
  }

  setScope(nextScope: ThemeScope): void {
    if (this.scope === nextScope) return
    this.scope = nextScope
    this.invalidateSnapshot()
    this.emit()
  }

  dismissErrorNotice(): void {
    if (!this.errorNotice) return
    this.dismissedErrorKeys.add(this.errorNotice.key)
    this.errorNotice = null
    this.invalidateSnapshot()
    this.emit()
  }

  /**
   * Applies an `/active` server payload. Out-of-order responses with a smaller revision are ignored.
   * Clears stale error notices when the referenced theme changes ref/ETag or becomes valid again.
   * When `/active` returns without any custom/preset theme, both localStorage caches are discarded.
   */
  syncFromServer(response: ActiveThemesResponse): boolean {
    if (response.revision < this.lastAppliedRevision) {
      return false
    }
    this.lastAppliedRevision = response.revision
    this.active = response
    this.hydratedCache = null
    this.bootSettled = true
    this.lastPersistedCacheKey = null

    if (!hasAnyCustomThemeRef(response)) {
      clearAllThemeCaches()
      this.errorNotice = null
    } else if (this.errorNotice) {
      const ref = this.errorNotice.ref
      if (!isRefStillReferenced(response, ref)) {
        this.errorNotice = null
      } else {
        const nextDetail = response.themes[ref]
        if (this.errorNotice.code === 'missing') {
          if (nextDetail && !response.missing.includes(ref)) {
            this.errorNotice = null
          }
        } else if (this.errorNotice.code === 'compile_failed') {
          if (!nextDetail || nextDetail.etag !== this.errorNotice.etag) {
            this.errorNotice = null
          }
        } else {
          this.errorNotice = null
        }
      }
    }

    this.invalidateSnapshot()
    this.emit()
    return true
  }

  /**
   * Clears all theme state and Stage 1/2 caches on logout or session invalidation.
   */
  resetSession(): void {
    this.userId = null
    this.active = null
    this.hydratedCache = null
    this.lastAppliedRevision = -1
    this.bootSettled = true
    this.errorNotice = null
    this.lastPersistedCacheKey = null
    this.compiledMemo.clear()
    this.dismissedErrorKeys.clear()
    clearAllThemeCaches()
    this.invalidateSnapshot()
    this.emit()
  }

  /**
   * Resets internal state back to clean initial boot for tests (including `bootSettled = false`).
   */
  resetForTests(): void {
    this.userId = null
    this.scope = 'general'
    this.active = null
    this.hydratedCache = null
    this.lastAppliedRevision = -1
    this.bootSettled = false
    this.errorNotice = null
    this.safeModeOverride = null
    this.lastPersistedCacheKey = null
    this.compiledMemo.clear()
    this.dismissedErrorKeys.clear()
    this.invalidateSnapshot()
    this.emit()
  }

  private compileMemoized(
    ref: string,
    detail: ThemeDetail,
    variant: ThemeVariantName,
    scope: ThemeScope,
  ): CompiledTheme {
    const memoKey = `${ref}|${detail.etag}|${variant}|${scope}`
    const cached = this.compiledMemo.get(memoKey)
    if (cached) {
      this.compiledMemo.delete(memoKey)
      this.compiledMemo.set(memoKey, cached)
      return cached
    }

    const compiled = compileTheme(detail.theme, variant, scope, {
      id: detail.id,
      assets: detail.assets,
      assetUrl: (name: string) => this.assetUrlResolver(ref, detail.id, name),
      fixContrast: true,
    })

    this.compiledMemo.set(memoKey, compiled)
    while (this.compiledMemo.size > MAX_COMPILED_MEMO) {
      const oldest = this.compiledMemo.keys().next().value
      if (oldest === undefined) break
      this.compiledMemo.delete(oldest)
    }
    return compiled
  }

  private persistCompiledCaches(prefs: BuiltinThemePrefs, systemDark: boolean): void {
    if (!this.userId || !this.active) return

    const variantPref = toVariantPreference(prefs.mode)
    const persistKey = `${this.userId}|${this.active.revision}|${variantPref}|${systemDark ? '1' : '0'}|${JSON.stringify(this.active.refs)}`
    if (this.lastPersistedCacheKey === persistKey) return
    this.lastPersistedCacheKey = persistKey

    const anyCustom = hasAnyCustomThemeRef(this.active)
    if (!anyCustom) {
      clearAllThemeCaches()
      return
    }

    const scopes: Partial<Record<ThemeScope, CachedCompiledScope>> = {}
    const bootScopes: Partial<Record<BootScopeName, ThemeBootEntry>> = {}
    let hasAnyCompiledCustom = false

    for (const sc of ALL_SCOPES) {
      const ref = this.active.refs[sc] ?? this.active.refs.general ?? null
      if (!ref) {
        scopes[sc] = { kind: 'builtin', builtinRefMode: null }
        continue
      }
      if (ref.startsWith('builtin:')) {
        const rawMode = ref.slice('builtin:'.length)
        scopes[sc] = {
          kind: 'builtin',
          builtinRefMode: VALID_BUILTIN_REF_MODES.has(rawMode)
            ? (rawMode as BuiltinThemePrefs['mode'])
            : null,
        }
        continue
      }
      if (!ref.startsWith('custom:') && !ref.startsWith('preset:')) {
        scopes[sc] = { kind: 'builtin', builtinRefMode: null }
        continue
      }
      const detail = this.active.themes[ref]
      if (!detail || this.active.missing.includes(ref)) {
        scopes[sc] = { kind: 'builtin', builtinRefMode: null }
        continue
      }
      try {
        const variant = resolveVariant(detail.theme, variantPref, systemDark)
        const compiled = this.compileMemoized(ref, detail, variant, sc)
        hasAnyCompiledCustom = true
        scopes[sc] = {
          kind: 'custom',
          ref,
          themeId: detail.id,
          etag: detail.etag,
          variant,
          colorScheme: compiled.colorScheme,
          css: compiled.css,
          attributes: compiled.attributes,
          chrome: compiled.chrome,
          hasDualVariants: hasDualVariantsInDetail(detail),
        }
        if ((BOOT_SCOPES as readonly string[]).includes(sc)) {
          bootScopes[sc as BootScopeName] = {
            variant: compiled.colorScheme,
            bg: compiled.chrome.background,
          }
        }
      } catch {
        // Broken themes are never written as custom to Stage 1/2 cache; mark scope explicitly builtin
        scopes[sc] = { kind: 'builtin', builtinRefMode: null }
      }
    }

    // Stage 1 boot cache stores ONLY `general` and `pulse` custom scopes (missing entry = do nothing on boot)
    writeBootCache(bootScopes)

    // Stage 2 compiled cache persists all 4 scopes (including explicit `builtin` entries)
    if (hasAnyCompiledCustom) {
      writeCompiledCache({
        v: 2,
        compilerVersion: THEME_COMPILER_VERSION,
        userId: this.userId,
        revision: this.active.revision,
        hasAnyCustomTheme: true,
        scopes,
      })
    } else {
      clearAllThemeCaches()
    }
  }

  /**
   * Side-effect-free computation of the exact theme to apply to the DOM for the current scope,
   * active server state (or Stage 2 cache / Stage 1 boot pending state), preferences, and safe mode.
   *
   * Call `commitResolvedDisplay` outside render (e.g. in `useLayoutEffect`) to publish error notices
   * and persist Stage 1 + Stage 2 localStorage caches.
   */
  resolveForDisplay(
    prefs: BuiltinThemePrefs,
    systemDark: boolean,
    pathname: string | undefined = typeof window !== 'undefined' ? window.location?.pathname : '/',
  ): ResolvedDisplayTheme {
    const fallbackBuiltin = resolveBuiltinPrefMode(prefs.mode, systemDark)

    if (this.getEffectiveSafeMode()) {
      return {
        kind: 'builtin',
        scope: this.scope,
        hasAnyCustomTheme: false,
        builtinMode: fallbackBuiltin,
        chrome: getBuiltinWindowChrome(fallbackBuiltin),
        errorNotice: null,
      }
    }

    // Before `/active` returns, use Stage 2 cache for the confirmed user if available (no fallback to general!)
    if (!this.active && this.hydratedCache) {
      const cachedScope = this.hydratedCache.scopes[this.scope]
      if (cachedScope?.kind === 'custom') {
        return {
          kind: 'custom',
          scope: this.scope,
          hasAnyCustomTheme: true,
          ref: cachedScope.ref,
          themeId: cachedScope.themeId,
          etag: cachedScope.etag,
          colorScheme: cachedScope.colorScheme,
          css: cachedScope.css,
          attributes: { ...cachedScope.attributes, 'data-theme-scope': this.scope },
          chrome: cachedScope.chrome,
          hasDualVariants: cachedScope.hasDualVariants,
          compiled: null,
        }
      }
      if (cachedScope?.kind === 'builtin') {
        const mode = cachedScope.builtinRefMode
          ? resolveBuiltinPrefMode(cachedScope.builtinRefMode, systemDark)
          : fallbackBuiltin
        return {
          kind: 'builtin',
          scope: this.scope,
          hasAnyCustomTheme: this.hydratedCache.hasAnyCustomTheme,
          builtinMode: mode,
          chrome: getBuiltinWindowChrome(mode),
          errorNotice: null,
        }
      }
    }

    // Stage 1 boot pending state: valid boot cache exists for this route and neither `/active`
    // nor confirmed Stage 2 cache has settled yet — keep the boot screen painted with zero flash.
    if (!this.active && !this.bootSettled) {
      const bootEntry = readBootCacheEntry(pathname)
      if (bootEntry) {
        return {
          kind: 'pending',
          scope: this.scope,
          hasAnyCustomTheme: false,
          bootVariant: bootEntry.variant,
          bootBg: bootEntry.bg,
        }
      }
    }

    if (!this.active) {
      return {
        kind: 'builtin',
        scope: this.scope,
        hasAnyCustomTheme: false,
        builtinMode: fallbackBuiltin,
        chrome: getBuiltinWindowChrome(fallbackBuiltin),
        errorNotice: null,
      }
    }

    const anyCustom = hasAnyCustomThemeRef(this.active)
    const ref = this.active.refs[this.scope] ?? this.active.refs.general ?? null

    if (!ref) {
      return {
        kind: 'builtin',
        scope: this.scope,
        hasAnyCustomTheme: anyCustom,
        builtinMode: fallbackBuiltin,
        chrome: getBuiltinWindowChrome(fallbackBuiltin),
        errorNotice: null,
      }
    }

    if (ref.startsWith('builtin:')) {
      const rawMode = ref.slice('builtin:'.length)
      const builtinMode: BuiltinResolvedTheme = VALID_BUILTIN_REF_MODES.has(rawMode)
        ? resolveBuiltinPrefMode(rawMode as BuiltinThemePrefs['mode'], systemDark)
        : fallbackBuiltin
      return {
        kind: 'builtin',
        scope: this.scope,
        hasAnyCustomTheme: anyCustom,
        builtinMode,
        chrome: getBuiltinWindowChrome(builtinMode),
        errorNotice: null,
      }
    }

    if (!ref.startsWith('custom:') && !ref.startsWith('preset:')) {
      return {
        kind: 'builtin',
        scope: this.scope,
        hasAnyCustomTheme: anyCustom,
        builtinMode: fallbackBuiltin,
        chrome: getBuiltinWindowChrome(fallbackBuiltin),
        errorNotice: {
          key: `invalid:${ref}`,
          code: 'invalid',
          ref,
          scope: this.scope,
        },
      }
    }

    const detail = this.active.themes[ref]
    if (!detail || this.active.missing.includes(ref)) {
      return {
        kind: 'builtin',
        scope: this.scope,
        hasAnyCustomTheme: anyCustom,
        builtinMode: fallbackBuiltin,
        chrome: getBuiltinWindowChrome(fallbackBuiltin),
        errorNotice: {
          key: `missing:${ref}`,
          code: 'missing',
          ref,
          scope: this.scope,
        },
      }
    }

    try {
      const variant = resolveVariant(detail.theme, toVariantPreference(prefs.mode), systemDark)
      const compiled = this.compileMemoized(ref, detail, variant, this.scope)
      return {
        kind: 'custom',
        scope: this.scope,
        hasAnyCustomTheme: true,
        ref,
        themeId: detail.id,
        etag: detail.etag,
        colorScheme: compiled.colorScheme,
        css: compiled.css,
        attributes: compiled.attributes,
        chrome: compiled.chrome,
        hasDualVariants: hasDualVariantsInDetail(detail),
        compiled,
      }
    } catch (error) {
      return {
        kind: 'builtin',
        scope: this.scope,
        hasAnyCustomTheme: anyCustom,
        builtinMode: fallbackBuiltin,
        chrome: getBuiltinWindowChrome(fallbackBuiltin),
        errorNotice: {
          key: `compile:${ref}:${detail.etag}`,
          code: 'compile_failed',
          ref,
          scope: this.scope,
          etag: detail.etag,
          themeName: detail.name || detail.id,
          detail: error instanceof Error ? error.message : String(error),
        },
      }
    }
  }

  /**
   * Commits side effects of a resolved display state OUTSIDE render:
   * - Publishes or clears error notices and notifies subscribers.
   * - Persists Stage 1 + Stage 2 caches on every active server path (including builtin screens).
   */
  commitResolvedDisplay(
    resolved: ResolvedDisplayTheme,
    prefs: BuiltinThemePrefs,
    systemDark: boolean,
  ): void {
    if (resolved.kind === 'pending') return

    let noticeChanged = false
    const nextNotice = resolved.kind === 'builtin' ? (resolved.errorNotice ?? null) : null
    if (nextNotice) {
      if (!this.dismissedErrorKeys.has(nextNotice.key) && this.errorNotice?.key !== nextNotice.key) {
        this.errorNotice = nextNotice
        noticeChanged = true
      }
    } else if (this.errorNotice && this.errorNotice.scope === resolved.scope) {
      this.errorNotice = null
      noticeChanged = true
    }

    if (this.active && this.userId && !this.getEffectiveSafeMode()) {
      this.persistCompiledCaches(prefs, systemDark)
    }

    if (noticeChanged) {
      this.invalidateSnapshot()
      this.emit()
    }
  }

  dispose(): void {
    this.unsubSafeMode?.()
    this.unsubSafeMode = null
    this.listeners.clear()
  }
}

export function createThemeRuntimeStore(options: ThemeRuntimeStoreOptions = {}): ThemeRuntimeStore {
  return new ThemeRuntimeStore(options)
}

export const themeRuntimeStore = createThemeRuntimeStore()

export function resetThemeRuntimeForTests(): void {
  themeRuntimeStore.resetForTests()
}
