import type { ApiClient } from '../../../api/client'
import { ApiError } from '../../../api/errors'
import {
  importTheme,
  type ThemeDetail,
  type ThemeRefs,
  type ThemeSummary,
} from '../../../api/themes'
import type { ResolvedTheme, ThemeAccent } from '../../../app/ThemeContext'
import type { TranslationKey } from '../../../i18n'
import type {
  ThemeDocument,
  ThemePalette,
  ThemeScope,
  ThemeVariantName,
} from '../engine/types'

export const THEME_SCOPES: readonly ThemeScope[] = ['general', 'chat', 'code', 'pulse'] as const
export const OVERRIDE_SCOPES: readonly Exclude<ThemeScope, 'general'>[] = ['chat', 'code', 'pulse'] as const
export const DEFAULT_THEME_LIMIT = 100
export const THEME_NAME_MAX_LENGTH = 60

// eslint-disable-next-line no-control-regex -- matches the control/bidi restriction in contract/theme.schema.json
const FORBIDDEN_THEME_TEXT_RE = /[\u0000-\u001f\u007f-\u009f\u200e\u200f\u202a-\u202e\u2066-\u2069]/
const OPAQUE_HEX6_RE = /^#[0-9a-fA-F]{6}$/
const OPAQUE_HEX3_RE = /^#[0-9a-fA-F]{3}$/
const RGB_FUNC_RE = /^rgba?\(\s*(\d{1,3})[\s,]+(\d{1,3})[\s,]+(\d{1,3})/i

export type ThemeProblemItem = {
  path: string
  message: string
}

export class ThemeImportFailure extends Error {
  readonly error: unknown
  readonly code: string
  readonly problems: readonly ThemeProblemItem[]

  constructor(error: unknown, problems: readonly ThemeProblemItem[]) {
    super(error instanceof Error ? error.message : 'Theme import failed')
    this.name = 'ThemeImportFailure'
    this.error = error
    this.code = error instanceof ApiError ? error.code : 'generic'
    this.problems = problems
  }
}

type RgbTuple = readonly [number, number, number]

const BUILTIN_MODE_RGB: Record<ResolvedTheme, { bg: RgbTuple; surface: RgbTuple; text: RgbTuple }> = {
  dark: { bg: [16, 16, 20], surface: [26, 26, 33], text: [244, 243, 248] },
  carbon: { bg: [5, 6, 8], surface: [17, 19, 24], text: [244, 244, 246] },
  midnight: { bg: [11, 15, 23], surface: [22, 30, 46], text: [240, 244, 252] },
  forest: { bg: [12, 18, 16], surface: [22, 33, 29], text: [241, 247, 244] },
  light: { bg: [242, 240, 236], surface: [255, 255, 255], text: [20, 18, 28] },
}

const BUILTIN_ACCENT_RGB: Record<'dark' | 'light', Record<ThemeAccent, RgbTuple>> = {
  dark: {
    violet: [180, 164, 239],
    sapphire: [122, 162, 247],
    emerald: [52, 211, 153],
    amber: [251, 191, 36],
    rose: [244, 162, 184],
    mono: [228, 228, 231],
  },
  light: {
    violet: [109, 40, 217],
    sapphire: [59, 76, 202],
    emerald: [4, 120, 87],
    amber: [180, 83, 9],
    rose: [190, 24, 93],
    mono: [24, 24, 27],
  },
}

function clampByte(n: number): number {
  return Math.max(0, Math.min(255, Math.round(n)))
}

function rgbToHex(rgb: RgbTuple): string {
  const [r, g, b] = rgb
  return `#${clampByte(r).toString(16).padStart(2, '0')}${clampByte(g).toString(16).padStart(2, '0')}${clampByte(b).toString(16).padStart(2, '0')}`
}

export function cssColorToOpaqueHex(raw: string | null | undefined): string | null {
  if (!raw) return null
  const value = raw.trim()
  if (OPAQUE_HEX6_RE.test(value)) {
    return value.toLowerCase()
  }
  if (OPAQUE_HEX3_RE.test(value)) {
    const [, r, g, b] = value
    return `#${r}${r}${g}${g}${b}${b}`.toLowerCase()
  }
  const rgbMatch = RGB_FUNC_RE.exec(value)
  if (rgbMatch) {
    return rgbToHex([Number(rgbMatch[1]), Number(rgbMatch[2]), Number(rgbMatch[3])])
  }
  return null
}

function readComputedPaletteFromDocument(): Partial<ThemePalette> {
  if (typeof window === 'undefined' || typeof document === 'undefined' || !document.documentElement) {
    return {}
  }
  try {
    const styles = window.getComputedStyle(document.documentElement)
    const background = cssColorToOpaqueHex(styles.getPropertyValue('--orin-page-bg'))
    const surface = cssColorToOpaqueHex(styles.getPropertyValue('--orin-surface-2'))
    const text = cssColorToOpaqueHex(styles.getPropertyValue('--orin-text-primary'))
    const accent = cssColorToOpaqueHex(styles.getPropertyValue('--orin-accent'))
    return {
      ...(background ? { background } : {}),
      ...(surface ? { surface } : {}),
      ...(text ? { text } : {}),
      ...(accent ? { accent } : {}),
    }
  } catch {
    return {}
  }
}

function fallbackPaletteForBuiltin(mode: ResolvedTheme, accent: ThemeAccent): ThemePalette {
  const base = BUILTIN_MODE_RGB[mode] ?? BUILTIN_MODE_RGB.dark
  const scheme: 'dark' | 'light' = mode === 'light' ? 'light' : 'dark'
  const accentRgb = BUILTIN_ACCENT_RGB[scheme][accent] ?? BUILTIN_ACCENT_RGB[scheme].violet
  return {
    background: rgbToHex(base.bg),
    surface: rgbToHex(base.surface),
    text: rgbToHex(base.text),
    accent: rgbToHex(accentRgb),
  }
}

export function sanitizeThemeName(raw: string, fallback: string): string {
  const stripped = raw.replace(new RegExp(FORBIDDEN_THEME_TEXT_RE.source, 'g'), ' ').replace(/\s+/g, ' ').trim()
  const safe = stripped.slice(0, THEME_NAME_MAX_LENGTH).trim()
  return safe || fallback.slice(0, THEME_NAME_MAX_LENGTH)
}

export function isValidThemeName(raw: string): boolean {
  const trimmed = raw.trim()
  if (trimmed.length === 0 || trimmed.length > THEME_NAME_MAX_LENGTH) return false
  return !FORBIDDEN_THEME_TEXT_RE.test(trimmed)
}

/**
 * Builds a minimal schema-v1 theme derived from the currently active theme (or built-in palette),
 * matching the current screen's dark or light variant.
 */
export function buildMinimalThemeDocument(options: {
  name: string
  variant: ThemeVariantName
  activeDetail: ThemeDetail | null
  builtinMode: ResolvedTheme
  builtinAccent: ThemeAccent
}): ThemeDocument {
  const { name, variant, activeDetail, builtinMode, builtinAccent } = options
  const activePalette =
    activeDetail?.theme?.variants?.[variant]?.palette ??
    activeDetail?.preview?.[variant] ??
    null

  const fallback = fallbackPaletteForBuiltin(builtinMode, builtinAccent)
  const computed = activePalette ? {} : readComputedPaletteFromDocument()

  const palette: ThemePalette = {
    background: cssColorToOpaqueHex(activePalette?.background) ?? computed.background ?? fallback.background,
    surface: cssColorToOpaqueHex(activePalette?.surface) ?? computed.surface ?? fallback.surface,
    text: cssColorToOpaqueHex(activePalette?.text) ?? computed.text ?? fallback.text,
    accent: cssColorToOpaqueHex(activePalette?.accent) ?? computed.accent ?? fallback.accent,
  }

  return {
    schemaVersion: 1,
    name: sanitizeThemeName(name, 'Theme'),
    variants: {
      [variant]: {
        palette,
      },
    },
  }
}

export function getScopesUsingRef(refs: ThemeRefs | null | undefined, ref: string): ThemeScope[] {
  if (!refs) return []
  return THEME_SCOPES.filter((scope) => refs[scope] === ref)
}

export function getBuiltinScopes(refs: ThemeRefs | null | undefined): ThemeScope[] {
  if (!refs || refs.general === null) {
    return THEME_SCOPES.filter((scope) => !refs || refs[scope] === null)
  }
  return []
}

export function isSelectableTheme(summary: ThemeSummary): boolean {
  return !summary.error
}

export function buildSafeExportFilename(name: string, fallbackId: string): string {
  const cleaned = name
    .normalize('NFKD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/[^a-zA-Z0-9._-]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 64)
  const stem = cleaned || fallbackId.replace(/[^a-zA-Z0-9._-]+/g, '-') || 'theme'
  return `${stem}.orintheme`
}

export function isConflictError(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 409 || error.code === 'theme_conflict')
}

export function isLockedError(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 503 || error.code === 'theme_locked')
}

export function getImportErrorTranslationKey(code: string): TranslationKey {
  switch (code) {
    case 'theme_payload_too_large':
      return 'themeGallery.import.errors.theme_payload_too_large'
    case 'theme_package_invalid':
      return 'themeGallery.import.errors.theme_package_invalid'
    case 'theme_invalid':
      return 'themeGallery.import.errors.theme_invalid'
    case 'theme_limit_exceeded':
      return 'themeGallery.import.errors.theme_limit_exceeded'
    case 'theme_locked':
      return 'themeGallery.import.errors.theme_locked'
    default:
      return 'themeGallery.import.errors.generic'
  }
}

function normalizeRawProblems(value: unknown): ThemeProblemItem[] {
  if (!Array.isArray(value)) return []
  const items: ThemeProblemItem[] = []
  for (const entry of value.slice(0, 50)) {
    if (typeof entry === 'string' && entry.trim()) {
      items.push({ path: '', message: entry.trim().slice(0, 300) })
    } else if (entry && typeof entry === 'object' && !Array.isArray(entry)) {
      const rec = entry as Record<string, unknown>
      const path = typeof rec.path === 'string' ? rec.path.trim().slice(0, 160) : ''
      const message = typeof rec.message === 'string' ? rec.message.trim().slice(0, 300) : ''
      if (path || message) {
        items.push({ path, message: message || path })
      }
    }
  }
  return items
}

export function extractProblemsFromError(
  error: unknown,
  captured: readonly ThemeProblemItem[] = [],
): ThemeProblemItem[] {
  if (captured.length > 0) return [...captured]
  if (error instanceof ThemeImportFailure && error.problems.length > 0) {
    return [...error.problems]
  }
  if (error instanceof ApiError) {
    const fromDetails = normalizeRawProblems(error.details.problems)
    if (fromDetails.length > 0) return fromDetails
    const fromProblems = normalizeRawProblems(error.problems)
    if (fromProblems.length > 0) return fromProblems
  }
  return []
}

/**
 * Calls `importTheme` while capturing structured `error.problems` from the response envelope
 * (the backend emits `error.problems` as `{ path, message }[]` outside `error.details`).
 */
export async function importThemeWithProblems(
  client: ApiClient,
  file: Blob | File,
  options: { signal?: AbortSignal; fetchImpl?: typeof fetch } = {},
): Promise<ThemeDetail> {
  const baseFetch = options.fetchImpl ?? globalThis.fetch
  let capturedProblems: ThemeProblemItem[] = []

  const sniffingFetch: typeof fetch = async (input, init) => {
    const response = await baseFetch.call(globalThis, input, init)
    if (!response.ok) {
      try {
        const body = (await response.clone().json()) as { error?: { problems?: unknown; details?: { problems?: unknown } } }
        capturedProblems = normalizeRawProblems(body?.error?.problems ?? body?.error?.details?.problems)
      } catch {
        // Non-JSON error bodies are handled by parseApiErrorResponse
      }
    }
    return response
  }

  try {
    return await importTheme(client, file, {
      signal: options.signal,
      fetchImpl: sniffingFetch,
    })
  } catch (error) {
    throw new ThemeImportFailure(error, extractProblemsFromError(error, capturedProblems))
  }
}

export function getScopeTranslationKey(scope: ThemeScope): TranslationKey {
  switch (scope) {
    case 'general':
      return 'themeGallery.scopes.general'
    case 'chat':
      return 'themeGallery.scopes.chat'
    case 'code':
      return 'themeGallery.scopes.code'
    case 'pulse':
      return 'themeGallery.scopes.pulse'
  }
}
