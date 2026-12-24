/**
 * Compilação das variáveis CSS de imagens do tema (ponto de extensão para a Onda 3D).
 *
 * Contrato de variáveis CSS consumidas pela Onda 3 (`features/themes/images/*`):
 *
 * 1. Posições de fundo (`app-background`, `chat-background`, `sidebar-background`, `home-hero`):
 *    - `--orin-image-<posição>`:          `url("<url>")` (quando `blur > 0`, usa `<sha256>.blur<n>.webp`; nunca `filter`)
 *    - `--orin-image-<posição>-size`:     `cover` | `contain` | `100% 100%` (`stretch`) | `auto` (`original`)
 *    - `--orin-image-<posição>-position`: `<x>% <y>%`
 *    - `--orin-image-<posição>-repeat`:   `repeat` | `repeat-x` | `repeat-y` | `no-repeat`
 *    - `--orin-image-<posição>-opacity`:  número em `[0, 1]`
 *    - `--orin-image-<posição>-veil`:     cor com alfa (`rgba(r, g, b, strength)`) ou `transparent`
 *
 * 2. Figuras (`mascot`, `assistant-avatar`, `empty-state`):
 *    - `--orin-image-<posição>`:          `url("<url>")`
 *    - `--orin-image-<posição>-opacity`:  número em `[0, 1]`
 *
 * 3. Adesivos (`sticker-top-right`, `sticker-bottom-right`):
 *    - `--orin-image-<posição>`:          `url("<url>")`
 *    - `--orin-image-<posição>-opacity`:  número em `[0, 1]`
 *    - `--orin-image-<posição>-max`:      `<maxSize>px` (faixa `[40, 480]`)
 *    - `--orin-image-<posição>-motion`:   valor de `animation` (ver `motion.ts`), só com movimento
 *    - `--orin-image-<posição>-origin`:   `transform-origin`, só com movimento
 */
import { blendOver, formatRgba, parseCssColor, type Rgb } from './color'
import { assertSafeObject, clampFiniteNumber, formatNumber, ThemeCompileError } from './errors'
import { compileStickerMotion } from './motion'
import type {
  ThemeAssets,
  ThemeBackgroundSlot,
  ThemeBlur,
  ThemeColor,
  ThemeFigureSlot,
  ThemeImages,
  ThemeStickerSlot,
} from './types'

export const BACKGROUND_SLOTS: ReadonlySet<ThemeBackgroundSlot> = new Set([
  'app-background',
  'chat-background',
  'sidebar-background',
  'home-hero',
])

export const STICKER_SLOTS: ReadonlySet<ThemeFigureSlot> = new Set([
  'sticker-top-right',
  'sticker-bottom-right',
])

export const FIGURE_SLOTS: ReadonlySet<ThemeFigureSlot> = new Set([
  'mascot',
  'assistant-avatar',
  'empty-state',
])

const ALLOWED_BLUR_VALUES: ReadonlySet<number> = new Set<ThemeBlur>([0, 4, 8, 12, 16, 24, 32, 40])
const FIT_TO_CSS_SIZE: Readonly<Record<string, string>> = {
  cover: 'cover',
  contain: 'contain',
  stretch: '100% 100%',
  original: 'auto',
}
const ALLOWED_REPEATS: ReadonlySet<string> = new Set(['repeat', 'repeat-x', 'repeat-y', 'no-repeat'])
const ALLOWED_BG_KEYS: ReadonlySet<string> = new Set([
  'image',
  'fit',
  'position',
  'repeat',
  'opacity',
  'blur',
  'veil',
])
const ALLOWED_FIGURE_KEYS: ReadonlySet<string> = new Set(['image', 'opacity'])
const ALLOWED_STICKER_KEYS: ReadonlySet<string> = new Set(['image', 'opacity', 'maxSize', 'motion'])

export interface ImageCompileContext {
  readonly assets: ThemeAssets
  readonly resolveAssetUrl: (assetRef: string, expectedKind: 'image' | 'font', path: string, blur?: ThemeBlur) => string
  readonly resolveColor: (color: ThemeColor, path: string) => string
  readonly backdrop: Rgb
  /** Recebe os `@keyframes` dos adesivos com movimento. */
  readonly keyframes: string[]
}

export function compileImages(
  images: ThemeImages | undefined,
  ctx: ImageCompileContext,
): Record<string, string> {
  if (images === undefined) return {}
  const obj = assertSafeObject(images, 'images')
  const vars: Record<string, string> = {}

  for (const [slot, rawConfig] of Object.entries(obj)) {
    if (rawConfig === undefined) continue
    const slotPath = `images.${slot}`

    if (BACKGROUND_SLOTS.has(slot as ThemeBackgroundSlot)) {
      const cfg = assertSafeObject(rawConfig, slotPath)
      for (const key of Object.keys(cfg)) {
        if (!ALLOWED_BG_KEYS.has(key)) {
          throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `${slotPath}.${key}`)
        }
      }

      let blur: ThemeBlur = 0
      if (cfg.blur !== undefined) {
        if (typeof cfg.blur !== 'number' || !ALLOWED_BLUR_VALUES.has(cfg.blur)) {
          throw new ThemeCompileError('invalid_blur', `Desfoque inválido: "${String(cfg.blur)}"`, `${slotPath}.blur`)
        }
        blur = cfg.blur as ThemeBlur
      }

      if (typeof cfg.image !== 'string') {
        throw new ThemeCompileError('missing_asset', 'Imagem obrigatória', `${slotPath}.image`)
      }
      const url = ctx.resolveAssetUrl(cfg.image, 'image', `${slotPath}.image`, blur)

      const fitKey = cfg.fit ?? 'cover'
      if (typeof fitKey !== 'string' || !Object.prototype.hasOwnProperty.call(FIT_TO_CSS_SIZE, fitKey)) {
        throw new ThemeCompileError('invalid_fit', `Encaixe inválido: "${String(fitKey)}"`, `${slotPath}.fit`)
      }

      let posX = 50
      let posY = 50
      if (cfg.position !== undefined) {
        const pos = assertSafeObject(cfg.position, `${slotPath}.position`)
        for (const key of Object.keys(pos)) {
          if (key !== 'x' && key !== 'y') {
            throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `${slotPath}.position.${key}`)
          }
        }
        posX = clampFiniteNumber(pos.x, 0, 100, `${slotPath}.position.x`)
        posY = clampFiniteNumber(pos.y, 0, 100, `${slotPath}.position.y`)
      }

      const repeat = cfg.repeat ?? 'no-repeat'
      if (typeof repeat !== 'string' || !ALLOWED_REPEATS.has(repeat)) {
        throw new ThemeCompileError('invalid_repeat', `Repetição inválida: "${String(repeat)}"`, `${slotPath}.repeat`)
      }

      const opacity = cfg.opacity !== undefined
        ? clampFiniteNumber(cfg.opacity, 0, 1, `${slotPath}.opacity`)
        : 1

      let veilCss = 'transparent'
      if (cfg.veil !== undefined) {
        const veil = assertSafeObject(cfg.veil, `${slotPath}.veil`)
        for (const key of Object.keys(veil)) {
          if (key !== 'color' && key !== 'strength') {
            throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `${slotPath}.veil.${key}`)
          }
        }
        if (typeof veil.color !== 'string') {
          throw new ThemeCompileError('invalid_color', 'Cor do véu obrigatória', `${slotPath}.veil.color`)
        }
        const resolvedColorStr = ctx.resolveColor(veil.color, `${slotPath}.veil.color`)
        const strength = clampFiniteNumber(veil.strength, 0, 1, `${slotPath}.veil.strength`)
        const parsed = parseCssColor(resolvedColorStr)
        if (!parsed) {
          throw new ThemeCompileError('invalid_color', 'Cor do véu inválida', `${slotPath}.veil.color`)
        }
        const opaque = parsed.a < 1 ? blendOver(parsed, ctx.backdrop) : parsed
        veilCss = strength <= 0 ? 'transparent' : formatRgba(opaque, strength)
      }

      vars[`--orin-image-${slot}`] = `url("${url}")`
      vars[`--orin-image-${slot}-size`] = FIT_TO_CSS_SIZE[fitKey]
      vars[`--orin-image-${slot}-position`] = `${formatNumber(posX, 2)}% ${formatNumber(posY, 2)}%`
      vars[`--orin-image-${slot}-repeat`] = repeat
      vars[`--orin-image-${slot}-opacity`] = formatNumber(opacity, 3)
      vars[`--orin-image-${slot}-veil`] = veilCss
      continue
    }

    const isSticker = STICKER_SLOTS.has(slot as ThemeFigureSlot)
    const isFigure = FIGURE_SLOTS.has(slot as ThemeFigureSlot)
    if (!isSticker && !isFigure) {
      throw new ThemeCompileError('unknown_image_slot', `Posição de imagem desconhecida: "${slot}"`, slotPath)
    }

    const cfg = assertSafeObject(rawConfig, slotPath)
    const allowedKeys = isSticker ? ALLOWED_STICKER_KEYS : ALLOWED_FIGURE_KEYS
    for (const key of Object.keys(cfg)) {
      if (!allowedKeys.has(key)) {
        throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `${slotPath}.${key}`)
      }
    }
    if (typeof cfg.image !== 'string') {
      throw new ThemeCompileError('missing_asset', 'Imagem obrigatória', `${slotPath}.image`)
    }
    const url = ctx.resolveAssetUrl(cfg.image, 'image', `${slotPath}.image`)
    const opacity = cfg.opacity !== undefined
      ? clampFiniteNumber(cfg.opacity, 0, 1, `${slotPath}.opacity`)
      : 1

    vars[`--orin-image-${slot}`] = `url("${url}")`
    vars[`--orin-image-${slot}-opacity`] = formatNumber(opacity, 3)
    if (isSticker && cfg.maxSize !== undefined) {
      const maxSize = clampFiniteNumber(cfg.maxSize, 40, 480, `${slotPath}.maxSize`, true)
      vars[`--orin-image-${slot}-max`] = `${maxSize}px`
    }
    if (isSticker && cfg.motion !== undefined) {
      const motion = compileStickerMotion(
        cfg.motion,
        slot as ThemeStickerSlot,
        ctx.assets[cfg.image.slice('asset:'.length)],
        `${slotPath}.motion`,
      )
      vars[`--orin-image-${slot}-motion`] = motion.animation
      vars[`--orin-image-${slot}-origin`] = motion.origin
      ctx.keyframes.push(motion.keyframes)
    }
  }

  return vars
}
