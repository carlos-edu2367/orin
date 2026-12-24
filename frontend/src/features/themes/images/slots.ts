import { ApiError } from '../../../api/errors'
import type {
  ThemeBackgroundSlot,
  ThemeBlur,
  ThemeFigureSlot,
  ThemeRepeat,
} from '../engine/types'
import type { ThemeImageSlot } from '../protectedSurfaces'

export type ImageSlotKind = 'background' | 'figure' | 'sticker'

export interface ImageSlotDefinition {
  readonly slot: ThemeImageSlot
  readonly kind: ImageSlotKind
}

export const IMAGE_SLOT_DEFINITIONS: readonly ImageSlotDefinition[] = [
  { slot: 'app-background', kind: 'background' },
  { slot: 'chat-background', kind: 'background' },
  { slot: 'sidebar-background', kind: 'background' },
  { slot: 'home-hero', kind: 'background' },
  { slot: 'mascot', kind: 'figure' },
  { slot: 'assistant-avatar', kind: 'figure' },
  { slot: 'empty-state', kind: 'figure' },
  { slot: 'sticker-top-right', kind: 'sticker' },
  { slot: 'sticker-bottom-right', kind: 'sticker' },
] as const

export const IMAGE_FIT_OPTIONS = ['cover', 'contain', 'stretch', 'original'] as const
export type ImageFitOption = (typeof IMAGE_FIT_OPTIONS)[number]

export const IMAGE_REPEAT_OPTIONS: readonly ThemeRepeat[] = [
  'no-repeat',
  'repeat',
  'repeat-x',
  'repeat-y',
] as const

export const IMAGE_BLUR_OPTIONS: readonly ThemeBlur[] = [0, 4, 8, 12, 16, 24, 32, 40] as const

export const MAX_IMAGE_BYTES = 10 * 1024 * 1024
export const STICKER_MIN_SIZE = 40
export const STICKER_MAX_SIZE = 480
export const STICKER_DEFAULT_SIZE = 180

const ALLOWED_MIME_TYPES = new Set(['image/png', 'image/webp', 'image/jpeg', 'image/jpg', 'image/gif'])
const ALLOWED_EXTENSIONS_RE = /\.(?:png|webp|jpe?g|gif)$/i
const SVG_RE = /\.svgz?$/i
const APNG_EXT_RE = /\.apng$/i

export type ImageUploadErrorCode =
  | 'empty'
  | 'tooLarge'
  | 'svgUnsupported'
  | 'animatedUnsupported'
  | 'animationTooLong'
  | 'invalidFormat'
  | 'dimensionsTooLarge'
  | 'limitReached'
  | 'uploadFailed'

export function isBackgroundSlot(slot: ThemeImageSlot): slot is ThemeBackgroundSlot {
  return (
    slot === 'app-background'
    || slot === 'chat-background'
    || slot === 'sidebar-background'
    || slot === 'home-hero'
  )
}

export function isStickerSlot(slot: ThemeImageSlot): slot is Extract<ThemeFigureSlot, 'sticker-top-right' | 'sticker-bottom-right'> {
  return slot === 'sticker-top-right' || slot === 'sticker-bottom-right'
}

export function extractAssetSha(ref: string | undefined): string | null {
  if (!ref || !ref.startsWith('asset:')) return null
  const sha = ref.slice('asset:'.length)
  return /^[0-9a-f]{64}$/.test(sha) ? sha : null
}

export function buildThemeAssetUrl(themeId: string, assetName: string, blur: ThemeBlur = 0): string {
  let effectiveName = assetName
  if (blur > 0) {
    const dotIdx = assetName.lastIndexOf('.')
    const base = dotIdx > 0 ? assetName.slice(0, dotIdx) : assetName
    effectiveName = `${base}.blur${blur}.webp`
  }
  return `/v1/themes/${encodeURIComponent(themeId)}/assets/${encodeURIComponent(effectiveName)}`
}

export function validateImageFile(file: File): ImageUploadErrorCode | null {
  if (file.size <= 0) return 'empty'
  if (file.size > MAX_IMAGE_BYTES) return 'tooLarge'

  const mime = (file.type || '').toLowerCase().trim()
  const name = (file.name || '').trim()

  if (mime === 'image/svg+xml' || SVG_RE.test(name)) {
    return 'svgUnsupported'
  }
  if (mime === 'image/apng' || APNG_EXT_RE.test(name)) {
    return 'animatedUnsupported'
  }
  if (mime && !ALLOWED_MIME_TYPES.has(mime)) {
    return 'invalidFormat'
  }
  if (!mime && name && !ALLOWED_EXTENSIONS_RE.test(name)) {
    return 'invalidFormat'
  }
  return null
}

export function classifyUploadError(err: unknown): ImageUploadErrorCode {
  if (err instanceof ApiError) {
    const code = (err.code || '').toLowerCase()
    const msg = (err.message || '').toLowerCase()

    if (err.status === 413 || code.includes('payload_too_large') || msg.includes('10 mb') || msg.includes('10485760')) {
      return 'tooLarge'
    }
    if (
      code.includes('limit')
      || msg.includes('48')
      || msg.includes('36 mb')
      || msg.includes('asset limit')
      || msg.includes('maximum')
    ) {
      return 'limitReached'
    }
    if (msg.includes('svg')) {
      return 'svgUnsupported'
    }
    if (msg.includes('across all frames') || msg.includes('too many frames')) {
      return 'animationTooLong'
    }
    if (msg.includes('animated')) {
      return 'animatedUnsupported'
    }
    if (msg.includes('dimension') || msg.includes('4096') || msg.includes('pixel')) {
      return 'dimensionsTooLarge'
    }
    if (err.status === 415 || code.includes('asset_invalid') || msg.includes('unsupported') || msg.includes('format')) {
      return 'invalidFormat'
    }
    return 'uploadFailed'
  }

  if (err instanceof Error) {
    const msg = err.message.toLowerCase()
    if (msg.includes('svg')) return 'svgUnsupported'
    if (msg.includes('animated')) return 'animatedUnsupported'
    if (msg.includes('limit') || msg.includes('48') || msg.includes('36')) return 'limitReached'
    if (msg.includes('10 mb') || msg.includes('too large')) return 'tooLarge'
    if (msg.includes('4096') || msg.includes('dimension')) return 'dimensionsTooLarge'
  }

  return 'uploadFailed'
}

export function formatAssetBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '0 B'
  if (bytes < 1024) return `${Math.round(bytes)} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}
