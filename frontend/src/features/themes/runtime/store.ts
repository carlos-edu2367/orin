import type { ActiveThemesResponse, ThemeDetail } from '../../../api/themes'
import type { ThemePreview } from '../editor/contract'
import {
  THEME_COMPILER_VERSION,
  ThemeCompileError,
  compileTheme,
  resolveVariant,
  type CompiledTheme,
  type ThemeAssets,
  type ThemeDocument,
  type ThemeLayout,
  type ThemeScope,
  type ThemeVariantName,
  type ThemeVariantPreference,
} from '../engine'
import {
  EMPTY_COMPOSED_LAYOUT,
  EMPTY_SHELL_GEOMETRY,
  composeLayout,
  extractShellGeometryCss,
  type ComposedThemeLayout,
  type ShellGeometry,
} from '../engine/layout'
import { getBuiltinWindowChrome, type BuiltinResolvedTheme } from './builtinChrome'
import {
  COMPILED_CACHE_VERSION,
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

export type ThemePreviewError = {
  readonly path?: string
  readonly message: string
}

const MAX_COMPILED_MEMO = 32
const SHA256_HEX_RE = /^[0-9a-f]{64}$/i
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
  readonly previewActive: boolean
  readonly previewError: ThemePreviewError | null
}

export type ThemeAssetUrlResolver = (ref: string, id: string, assetName: string) => string
export type ThemeCssUrlResolver = (id: string, cssSha256: string) => string

export type ThemeRuntimeStoreOptions = {
  assetUrlResolver?: ThemeAssetUrlResolver
  cssUrlResolver?: ThemeCssUrlResolver
  subscribeGlobalSafeMode?: boolean
}

type PreviewCompiledEntry = {
  readonly themeId: string
  readonly theme: ThemeDocument
  readonly assets: ThemeAssets
  readonly variant: ThemeVariantName
  readonly scope: ThemeScope
  readonly compiled: CompiledTheme
}

function defaultAssetUrlResolver(ref: string, id: string, assetName: string): string {
  const encodedId = encodeURIComponent(id)
  const encodedName = encodeURIComponent(assetName)
  if (ref.startsWith('preset:')) {
    return `/v1/theme-presets/${encodedId}/assets/${encodedName}`
  }
  return `/v1/themes/${encodedId}/assets/${encodedName}`
}

function defaultCssUrlResolver(id: string, cssSha256: string): string {
  return `/v1/themes/${encodeURIComponent(id)}/css?v=${encodeURIComponent(cssSha256)}`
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

function hasDualVariantsInDocument(doc: ThemeDocument | undefined): boolean {
  const variants = doc?.variants
  return Boolean(variants && variants.dark && variants.light)
}

function hasDualVariantsInDetail(detail: ThemeDetail): boolean {
  return hasDualVariantsInDocument(detail.theme)
}

function isRefStillReferenced(active: ActiveThemesResponse, ref: string): boolean {
  for (const scope of ALL_SCOPES) {
    if (active.refs[scope] === ref) return true
  }
  return false
}

function isScopeInPreview(preview: ThemePreview | null, scope: ThemeScope): boolean {
  if (!preview) return false
  if (!preview.scopes) return true
  return preview.scopes.includes(scope)
}

function toPreviewError(error: unknown): ThemePreviewError {
  if (error instanceof ThemeCompileError) {
    return error.path ? { path: error.path, message: error.message } : { message: error.message }
  }
  return { message: error instanceof Error ? error.message : String(error) }
}

function previewErrorsEqual(a: ThemePreviewError | null, b: ThemePreviewError | null): boolean {
  if (a === b) return true
  if (!a || !b) return false
  return a.path === b.path && a.message === b.message
}

/** Everything in `/active` that can change what is applied. The ETag covers the theme document and its CSS. */
function activePayloadSignature(active: ActiveThemesResponse): string {
  return JSON.stringify([
    active.revision,
    active.use_theme_layout,
    ALL_SCOPES.map((scope) => active.refs[scope] ?? null),
    [...active.missing].sort(),
    Object.keys(active.themes)
      .sort()
      .map((ref) => {
        const { etag, css, css_sha256, has_draft, draft } = active.themes[ref]
        return [ref, etag, css, css_sha256, has_draft, draft]
      }),
  ])
}

export class ThemeRuntimeStore {
  private readonly assetUrlResolver: ThemeAssetUrlResolver
  private readonly cssUrlResolver: ThemeCssUrlResolver
  private readonly listeners = new Set<() => void>()
  private readonly compiledMemo = new Map<string, CompiledTheme>()
  private readonly shellCssMemo = new Map<string, string | null>()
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

  // Draft preview state (never persisted to localStorage caches)
  private preview: ThemePreview | null = null
  private lastValidPreview: ThemePreview | null = null
  private previewError: ThemePreviewError | null = null
  private previewCompiledCache: PreviewCompiledEntry | null = null
  private previewRevision = 0
  private lastVariantPref: ThemeVariantPreference = 'dark'
  private lastSystemDark = true

  constructor(options: ThemeRuntimeStoreOptions = {}) {
    this.assetUrlResolver = options.assetUrlResolver ?? defaultAssetUrlResolver
    this.cssUrlResolver = options.cssUrlResolver ?? defaultCssUrlResolver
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

  private resolveApprovedCssHref(ref: string, detail: ThemeDetail): string | null {
    if (!ref.startsWith('custom:')) return null
    if (detail.css !== 'approved') return null
    if (typeof detail.css_sha256 !== 'string' || !SHA256_HEX_RE.test(detail.css_sha256)) {
      return null
    }
    return this.cssUrlResolver(detail.id, detail.css_sha256.toLowerCase())
  }

  private invalidateSnapshot(): void {
    this.cachedSnapshot = null
  }

  private emit(): void {
    for (const listener of Array.from(this.listeners)) {
      listener()
    }
  }

  private clearPreviewState(): boolean {
    const hadAny =
      this.preview !== null ||
      this.lastValidPreview !== null ||
      this.previewError !== null ||
      this.previewCompiledCache !== null
    this.preview = null
    this.lastValidPreview = null
    this.previewError = null
    this.previewCompiledCache = null
    if (hadAny) {
      this.previewRevision += 1
    }
    return hadAny
  }

  getSnapshot = (): ThemeRuntimeSnapshot => {
    const safeMode = this.getEffectiveSafeMode()
    const safeModeBannerHidden = safeMode ? isSafeModeBannerHidden() : false
    const previewActive = this.lastValidPreview !== null
    if (
      this.cachedSnapshot &&
      this.cachedSnapshot.safeMode === safeMode &&
      this.cachedSnapshot.safeModeBannerHidden === safeModeBannerHidden &&
      this.cachedSnapshot.previewActive === previewActive &&
      this.cachedSnapshot.previewError === this.previewError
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
      previewActive,
      previewError: this.previewError,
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
   * Sets or clears a live draft preview for this window only (never written to caches).
   * If compilation fails, keeps the last valid preview on screen and exposes the error via `getPreviewError()`.
   * Compiles once and caches the result so the immediately following `resolveForDisplay` does not recompile.
   */
  setPreview(preview: ThemePreview | null): void {
    if (preview === null) {
      if (this.clearPreviewState()) {
        this.invalidateSnapshot()
        this.emit()
      }
      return
    }

    this.preview = preview
    try {
      const targetVariant =
        preview.variant ?? resolveVariant(preview.theme, this.lastVariantPref, this.lastSystemDark)
      const compiled = this.compilePreviewCached(preview, targetVariant, this.scope)
      void compiled
      this.lastValidPreview = preview
      this.previewError = null
      this.previewRevision += 1
      this.invalidateSnapshot()
      this.emit()
    } catch (error) {
      const nextError = toPreviewError(error)
      // The last good preview stays on screen while the same theme is being fixed, never the one of another theme
      const droppedOther = this.lastValidPreview !== null && this.lastValidPreview.themeId !== preview.themeId
      if (droppedOther) this.lastValidPreview = null
      const changed = droppedOther || !previewErrorsEqual(this.previewError, nextError)
      this.previewError = nextError
      if (changed) {
        this.previewRevision += 1
        this.invalidateSnapshot()
        this.emit()
      }
    }
  }

  /** The preview on screen now, so whoever set one can tell if it is still theirs before clearing it. */
  getPreview(): ThemePreview | null {
    return this.lastValidPreview
  }

  getPreviewError(): ThemePreviewError | null {
    return this.previewError
  }

  /**
   * Binds the confirmed user id. Switching to a different user discards any previous user's
   * in-memory state, draft preview, and Stage 1 + Stage 2 localStorage caches before hydrating the new user's cache.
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
      this.shellCssMemo.clear()
      this.dismissedErrorKeys.clear()
      this.clearPreviewState()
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
    // Polling, focus and reconnects re-read `/active`; the same content must not re-render the app.
    if (this.active && activePayloadSignature(this.active) === activePayloadSignature(response)) {
      return true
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
   * Clears all theme state, active preview, and Stage 1/2 caches on logout or session invalidation.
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
    this.shellCssMemo.clear()
    this.dismissedErrorKeys.clear()
    this.clearPreviewState()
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
    this.shellCssMemo.clear()
    this.dismissedErrorKeys.clear()
    this.clearPreviewState()
    this.lastVariantPref = 'dark'
    this.lastSystemDark = true
    this.invalidateSnapshot()
    this.emit()
  }

  private compileMemoized(
    ref: string,
    detail: ThemeDetail,
    variant: ThemeVariantName,
    scope: ThemeScope,
  ): CompiledTheme {
    // Compiled CSS, chrome, terminal, and warnings depend only on (ref, etag, variant);
    // `scope` affects only `attributes['data-theme-scope']`. Memoizing without `scope` avoids
    // compiling the same theme up to 4x during scope switches and cache persistence.
    const memoKey = `${ref}|${detail.etag}|${variant}`
    const cached = this.compiledMemo.get(memoKey)
    if (cached) {
      this.compiledMemo.delete(memoKey)
      this.compiledMemo.set(memoKey, cached)
      if (cached.attributes['data-theme-scope'] === scope) {
        return cached
      }
      return {
        ...cached,
        attributes: { ...cached.attributes, 'data-theme-scope': scope },
      }
    }

    const compiled = compileTheme(detail.theme, variant, scope, {
      id: detail.id,
      assets: detail.assets,
      assetUrl: (name: string) => this.assetUrlResolver(ref, detail.id, name),
      fixContrast: true,
      trustedFonts: ref.startsWith('preset:'),
    })

    this.compiledMemo.set(memoKey, compiled)
    while (this.compiledMemo.size > MAX_COMPILED_MEMO) {
      const oldest = this.compiledMemo.keys().next().value
      if (oldest === undefined) break
      this.compiledMemo.delete(oldest)
    }
    return compiled
  }

  private extractShellCssMemoized(memoKey: string, compiledCss: string): string | null {
    if (this.shellCssMemo.has(memoKey)) {
      return this.shellCssMemo.get(memoKey) ?? null
    }
    const extracted = extractShellGeometryCss(compiledCss)
    this.shellCssMemo.set(memoKey, extracted)
    while (this.shellCssMemo.size > MAX_COMPILED_MEMO) {
      const oldest = this.shellCssMemo.keys().next().value
      if (oldest === undefined) break
      this.shellCssMemo.delete(oldest)
    }
    return extracted
  }

  private resolveGeneralCompiledForShell(
    variantPref: ThemeVariantPreference,
    systemDark: boolean,
    activePreview: ThemePreview | null,
  ): { ref: string; memoKey: string; compiled: CompiledTheme } | null {
    if (activePreview && isScopeInPreview(activePreview, 'general')) {
      try {
        const variant =
          activePreview.variant ?? resolveVariant(activePreview.theme, variantPref, systemDark)
        const compiled = this.compilePreviewCached(activePreview, variant, 'general')
        return {
          ref: `preview:${activePreview.themeId}`,
          memoKey: `preview:${activePreview.themeId}|${this.previewRevision}|${variant}`,
          compiled,
        }
      } catch {
        return null
      }
    }
    if (!this.active) return null
    const generalRef = this.active.refs.general ?? null
    if (!generalRef || (!generalRef.startsWith('custom:') && !generalRef.startsWith('preset:'))) {
      return null
    }
    if (this.active.missing.includes(generalRef)) return null
    const detail = this.active.themes[generalRef]
    if (!detail) return null
    try {
      const variant = resolveVariant(detail.theme, variantPref, systemDark)
      const compiled = this.compileMemoized(generalRef, detail, variant, 'general')
      return {
        ref: generalRef,
        memoKey: `${generalRef}|${detail.etag}|${variant}`,
        compiled,
      }
    } catch {
      return null
    }
  }

  private resolveShellGeometry(
    currentKind: 'custom' | 'builtin',
    currentRef: string | null,
    variantPref: ThemeVariantPreference,
    systemDark: boolean,
    activePreview: ThemePreview | null,
  ): ShellGeometry {
    const general = this.resolveGeneralCompiledForShell(variantPref, systemDark, activePreview)
    if (general) {
      if (currentKind === 'custom' && currentRef === general.ref) {
        return EMPTY_SHELL_GEOMETRY
      }
      return {
        lock: 'custom',
        css: this.extractShellCssMemoized(general.memoKey, general.compiled.css),
      }
    }
    if (currentKind === 'custom') {
      return { lock: 'builtin', css: null }
    }
    return EMPTY_SHELL_GEOMETRY
  }

  private compilePreviewCached(
    preview: ThemePreview,
    variant: ThemeVariantName,
    scope: ThemeScope,
  ): CompiledTheme {
    const cached = this.previewCompiledCache
    if (
      cached &&
      cached.themeId === preview.themeId &&
      cached.theme === preview.theme &&
      cached.assets === preview.assets &&
      cached.variant === variant &&
      cached.scope === scope
    ) {
      return cached.compiled
    }

    const ref = `custom:${preview.themeId}`
    const compiled = compileTheme(preview.theme, variant, scope, {
      id: preview.themeId,
      assets: preview.assets,
      assetUrl: (name: string) => this.assetUrlResolver(ref, preview.themeId, name),
      fixContrast: true,
    })

    this.previewCompiledCache = {
      themeId: preview.themeId,
      theme: preview.theme,
      assets: preview.assets,
      variant,
      scope,
      compiled,
    }
    return compiled
  }

  private getValidActiveThemeLayoutForScope(
    active: ActiveThemesResponse,
    targetScope: ThemeScope,
    variantPref: ThemeVariantPreference,
    systemDark: boolean,
  ): ThemeLayout | undefined {
    const ref = active.refs[targetScope]
    if (!ref || (!ref.startsWith('custom:') && !ref.startsWith('preset:'))) {
      return undefined
    }
    if (active.missing.includes(ref)) {
      return undefined
    }
    const detail = active.themes[ref]
    if (!detail) {
      return undefined
    }
    try {
      const variant = resolveVariant(detail.theme, variantPref, systemDark)
      this.compileMemoized(ref, detail, variant, targetScope)
      return detail.theme.layout
    } catch {
      return undefined
    }
  }

  private resolveComposedLayout(
    targetScope: ThemeScope,
    variantPref: ThemeVariantPreference,
    systemDark: boolean,
    activePreview: ThemePreview | null,
  ): ComposedThemeLayout {
    const useThemeLayout = this.active ? this.active.use_theme_layout : true
    if (!useThemeLayout) {
      return EMPTY_COMPOSED_LAYOUT
    }

    const pickLayout = (sc: ThemeScope): ThemeLayout | undefined => {
      if (activePreview && isScopeInPreview(activePreview, sc)) {
        return activePreview.theme.layout
      }
      if (!this.active) {
        return undefined
      }
      return this.getValidActiveThemeLayoutForScope(this.active, sc, variantPref, systemDark)
    }

    const general = pickLayout('general')
    const currentScope = targetScope === 'general' ? undefined : pickLayout(targetScope)
    const codeScope = pickLayout('code')

    if (!general && !currentScope && !codeScope) {
      return EMPTY_COMPOSED_LAYOUT
    }

    try {
      return composeLayout({
        enabled: true,
        general,
        currentScope,
        codeScope,
      })
    } catch {
      return EMPTY_COMPOSED_LAYOUT
    }
  }

  private persistCompiledCaches(prefs: BuiltinThemePrefs, systemDark: boolean): void {
    if (!this.userId || !this.active) return

    const variantPref = toVariantPreference(prefs.mode)
    const persistKey = `${this.userId}|${this.active.revision}|${this.active.use_theme_layout ? '1' : '0'}|${variantPref}|${systemDark ? '1' : '0'}|${JSON.stringify(this.active.refs)}`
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
      const composedLayout = this.resolveComposedLayout(sc, variantPref, systemDark, null)
      if (!ref) {
        const shellGeom = this.resolveShellGeometry('builtin', null, variantPref, systemDark, null)
        scopes[sc] = {
          kind: 'builtin',
          builtinRefMode: null,
          layout: composedLayout,
          ...(shellGeom.lock ? { shellLock: shellGeom.lock } : {}),
          ...(shellGeom.css ? { shellCss: shellGeom.css } : {}),
        }
        continue
      }
      if (ref.startsWith('builtin:')) {
        const rawMode = ref.slice('builtin:'.length)
        const shellGeom = this.resolveShellGeometry('builtin', ref, variantPref, systemDark, null)
        scopes[sc] = {
          kind: 'builtin',
          builtinRefMode: VALID_BUILTIN_REF_MODES.has(rawMode)
            ? (rawMode as BuiltinThemePrefs['mode'])
            : null,
          layout: composedLayout,
          ...(shellGeom.lock ? { shellLock: shellGeom.lock } : {}),
          ...(shellGeom.css ? { shellCss: shellGeom.css } : {}),
        }
        continue
      }
      if (!ref.startsWith('custom:') && !ref.startsWith('preset:')) {
        const shellGeom = this.resolveShellGeometry('builtin', null, variantPref, systemDark, null)
        scopes[sc] = {
          kind: 'builtin',
          builtinRefMode: null,
          layout: composedLayout,
          ...(shellGeom.lock ? { shellLock: shellGeom.lock } : {}),
          ...(shellGeom.css ? { shellCss: shellGeom.css } : {}),
        }
        continue
      }
      const detail = this.active.themes[ref]
      if (!detail || this.active.missing.includes(ref)) {
        const shellGeom = this.resolveShellGeometry('builtin', null, variantPref, systemDark, null)
        scopes[sc] = {
          kind: 'builtin',
          builtinRefMode: null,
          layout: composedLayout,
          ...(shellGeom.lock ? { shellLock: shellGeom.lock } : {}),
          ...(shellGeom.css ? { shellCss: shellGeom.css } : {}),
        }
        continue
      }
      try {
        const variant = resolveVariant(detail.theme, variantPref, systemDark)
        const compiled = this.compileMemoized(ref, detail, variant, sc)
        hasAnyCompiledCustom = true
        const approvedCssHref = this.resolveApprovedCssHref(ref, detail)
        const shellGeom = this.resolveShellGeometry('custom', ref, variantPref, systemDark, null)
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
          layout: composedLayout,
          ...(approvedCssHref ? { approvedCssHref } : {}),
          ...(shellGeom.lock ? { shellLock: shellGeom.lock } : {}),
          ...(shellGeom.css ? { shellCss: shellGeom.css } : {}),
        }
        if ((BOOT_SCOPES as readonly string[]).includes(sc)) {
          bootScopes[sc as BootScopeName] = {
            variant: compiled.colorScheme,
            bg: compiled.chrome.background,
          }
        }
      } catch {
        // Broken themes are never written as custom to Stage 1/2 cache; mark scope explicitly builtin
        const shellGeom = this.resolveShellGeometry('builtin', null, variantPref, systemDark, null)
        scopes[sc] = {
          kind: 'builtin',
          builtinRefMode: null,
          layout: composedLayout,
          ...(shellGeom.lock ? { shellLock: shellGeom.lock } : {}),
          ...(shellGeom.css ? { shellCss: shellGeom.css } : {}),
        }
      }
    }

    // Stage 1 boot cache stores ONLY `general` and `pulse` custom scopes (missing entry = do nothing on boot)
    writeBootCache(bootScopes)

    // Stage 2 compiled cache persists all 4 scopes (including explicit `builtin` entries and composed layout)
    if (hasAnyCompiledCustom) {
      writeCompiledCache({
        v: COMPILED_CACHE_VERSION,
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
   * Side-effect-free computation of the exact theme and composed layout to apply to the DOM for the
   * current scope, active server state (or draft preview / Stage 2 cache / Stage 1 boot pending state),
   * preferences, and safe mode.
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
    const variantPref = toVariantPreference(prefs.mode)
    this.lastVariantPref = variantPref
    this.lastSystemDark = systemDark

    // Safe mode always wins over active theme, preview, and layout
    if (this.getEffectiveSafeMode()) {
      return {
        kind: 'builtin',
        scope: this.scope,
        hasAnyCustomTheme: false,
        builtinMode: fallbackBuiltin,
        layout: EMPTY_COMPOSED_LAYOUT,
        chrome: getBuiltinWindowChrome(fallbackBuiltin),
        errorNotice: null,
      }
    }

    // Active draft preview (uses lastValidPreview when the latest edit failed compilation)
    const activePreview = this.lastValidPreview
    if (activePreview && isScopeInPreview(activePreview, this.scope)) {
      try {
        const variant =
          activePreview.variant ?? resolveVariant(activePreview.theme, variantPref, systemDark)
        const compiled = this.compilePreviewCached(activePreview, variant, this.scope)
        const layout = this.resolveComposedLayout(this.scope, variantPref, systemDark, activePreview)
        const shellGeom = this.resolveShellGeometry(
          'custom',
          `preview:${activePreview.themeId}`,
          variantPref,
          systemDark,
          activePreview,
        )
        return {
          kind: 'custom',
          scope: this.scope,
          hasAnyCustomTheme: true,
          ref: `custom:${activePreview.themeId}`,
          themeId: activePreview.themeId,
          etag: `preview:${this.previewRevision}`,
          colorScheme: compiled.colorScheme,
          css: compiled.css,
          attributes: compiled.attributes,
          layout,
          chrome: compiled.chrome,
          hasDualVariants: hasDualVariantsInDocument(activePreview.theme),
          compiled,
          approvedCssHref: null,
          shellLock: shellGeom.lock,
          shellCss: shellGeom.css,
          isPreview: true,
        }
      } catch {
        // Fall through to normal active/builtin resolution if preview cannot compile for this variant
      }
    }

    // Before `/active` returns, use Stage 2 cache for the confirmed user if available (no fallback to general!)
    if (!this.active && !activePreview && this.hydratedCache) {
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
          layout: cachedScope.layout,
          chrome: cachedScope.chrome,
          hasDualVariants: cachedScope.hasDualVariants,
          compiled: null,
          approvedCssHref: cachedScope.approvedCssHref ?? null,
          shellLock: cachedScope.shellLock ?? null,
          shellCss: cachedScope.shellCss ?? null,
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
          layout: cachedScope.layout,
          chrome: getBuiltinWindowChrome(mode),
          errorNotice: null,
          shellLock: cachedScope.shellLock ?? null,
          shellCss: cachedScope.shellCss ?? null,
        }
      }
    }

    // Stage 1 boot pending state: valid boot cache exists for this route and neither `/active`
    // nor confirmed Stage 2 cache has settled yet — keep the boot screen painted with zero flash.
    if (!this.active && !activePreview && !this.bootSettled) {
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
      const previewLayout = activePreview
        ? this.resolveComposedLayout(this.scope, variantPref, systemDark, activePreview)
        : EMPTY_COMPOSED_LAYOUT
      return {
        kind: 'builtin',
        scope: this.scope,
        hasAnyCustomTheme: activePreview !== null,
        builtinMode: fallbackBuiltin,
        layout: previewLayout,
        chrome: getBuiltinWindowChrome(fallbackBuiltin),
        errorNotice: null,
        ...(activePreview ? { isPreview: true } : {}),
      }
    }

    const anyCustom = hasAnyCustomThemeRef(this.active) || activePreview !== null
    const ref = this.active.refs[this.scope] ?? this.active.refs.general ?? null
    const composedLayout = this.resolveComposedLayout(this.scope, variantPref, systemDark, activePreview)

    if (!ref) {
      const shellGeom = this.resolveShellGeometry('builtin', null, variantPref, systemDark, activePreview)
      return {
        kind: 'builtin',
        scope: this.scope,
        hasAnyCustomTheme: anyCustom,
        builtinMode: fallbackBuiltin,
        layout: composedLayout,
        chrome: getBuiltinWindowChrome(fallbackBuiltin),
        errorNotice: null,
        shellLock: shellGeom.lock,
        shellCss: shellGeom.css,
        ...(activePreview ? { isPreview: true } : {}),
      }
    }

    if (ref.startsWith('builtin:')) {
      const rawMode = ref.slice('builtin:'.length)
      const builtinMode: BuiltinResolvedTheme = VALID_BUILTIN_REF_MODES.has(rawMode)
        ? resolveBuiltinPrefMode(rawMode as BuiltinThemePrefs['mode'], systemDark)
        : fallbackBuiltin
      const shellGeom = this.resolveShellGeometry('builtin', ref, variantPref, systemDark, activePreview)
      return {
        kind: 'builtin',
        scope: this.scope,
        hasAnyCustomTheme: anyCustom,
        builtinMode,
        layout: composedLayout,
        chrome: getBuiltinWindowChrome(builtinMode),
        errorNotice: null,
        shellLock: shellGeom.lock,
        shellCss: shellGeom.css,
        ...(activePreview ? { isPreview: true } : {}),
      }
    }

    if (!ref.startsWith('custom:') && !ref.startsWith('preset:')) {
      const shellGeom = this.resolveShellGeometry('builtin', null, variantPref, systemDark, activePreview)
      return {
        kind: 'builtin',
        scope: this.scope,
        hasAnyCustomTheme: anyCustom,
        builtinMode: fallbackBuiltin,
        // A broken theme gives up only its own part: the sidebar and the header still follow the general theme
        layout: composedLayout,
        chrome: getBuiltinWindowChrome(fallbackBuiltin),
        shellLock: shellGeom.lock,
        shellCss: shellGeom.css,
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
      const shellGeom = this.resolveShellGeometry('builtin', null, variantPref, systemDark, activePreview)
      return {
        kind: 'builtin',
        scope: this.scope,
        hasAnyCustomTheme: anyCustom,
        builtinMode: fallbackBuiltin,
        // A broken theme gives up only its own part: the sidebar and the header still follow the general theme
        layout: composedLayout,
        chrome: getBuiltinWindowChrome(fallbackBuiltin),
        shellLock: shellGeom.lock,
        shellCss: shellGeom.css,
        errorNotice: {
          key: `missing:${ref}`,
          code: 'missing',
          ref,
          scope: this.scope,
        },
      }
    }

    try {
      const variant = resolveVariant(detail.theme, variantPref, systemDark)
      const compiled = this.compileMemoized(ref, detail, variant, this.scope)
      const shellGeom = this.resolveShellGeometry('custom', ref, variantPref, systemDark, activePreview)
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
        layout: composedLayout,
        chrome: compiled.chrome,
        hasDualVariants: hasDualVariantsInDetail(detail),
        compiled,
        approvedCssHref: activePreview ? null : this.resolveApprovedCssHref(ref, detail),
        shellLock: shellGeom.lock,
        shellCss: shellGeom.css,
        ...(activePreview ? { isPreview: true } : {}),
      }
    } catch (error) {
      const shellGeom = this.resolveShellGeometry('builtin', null, variantPref, systemDark, activePreview)
      return {
        kind: 'builtin',
        scope: this.scope,
        hasAnyCustomTheme: anyCustom,
        builtinMode: fallbackBuiltin,
        // A broken theme gives up only its own part: the sidebar and the header still follow the general theme
        layout: composedLayout,
        chrome: getBuiltinWindowChrome(fallbackBuiltin),
        shellLock: shellGeom.lock,
        shellCss: shellGeom.css,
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
   * - Persists Stage 1 + Stage 2 caches on every active server path (never while preview is active).
   */
  commitResolvedDisplay(
    resolved: ResolvedDisplayTheme,
    prefs: BuiltinThemePrefs,
    systemDark: boolean,
  ): void {
    if (resolved.kind === 'pending') return

    // Draft preview never mutates server error notices or localStorage caches
    if (this.lastValidPreview !== null || resolved.isPreview) {
      return
    }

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
