/**
 * Utilitários puros de cor: hex estrito, sRGB <-> OKLab <-> OKLCH com redução de croma
 * no gamut sRGB, composição alfa e contraste WCAG 2.1. Sem DOM, sem aleatoriedade.
 */
import { ThemeCompileError, formatNumber } from './errors'

export interface Rgb {
  readonly r: number
  readonly g: number
  readonly b: number
}

export interface Rgba extends Rgb {
  readonly a: number
}

export interface Oklab {
  readonly L: number
  readonly a: number
  readonly b: number
}

export interface Oklch {
  readonly L: number
  readonly C: number
  /** Matiz em graus [0, 360). */
  readonly h: number
}

export const HEX_COLOR_RE = /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/
export const OPAQUE_HEX_RE = /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/

const RGBA_COMMA_RE =
  /^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*(0|1|0?\.\d+|1\.0+))?\s*\)$/
const RGB_SLASH_RE =
  /^rgb\(\s*(\d{1,3})\s+(\d{1,3})\s+(\d{1,3})(?:\s*\/\s*(0|1|0?\.\d+|1\.0+))?\s*\)$/

const DEG_TO_RAD = Math.PI / 180
const RAD_TO_DEG = 180 / Math.PI
const GAMUT_EPSILON = 1e-6

function clamp01(value: number): number {
  return value < 0 ? 0 : value > 1 ? 1 : value
}

function clampByte(value: number): number {
  const rounded = Math.round(value)
  return rounded < 0 ? 0 : rounded > 255 ? 255 : rounded
}

export function isValidHex(input: unknown): input is string {
  return typeof input === 'string' && HEX_COLOR_RE.test(input)
}

export function isValidOpaqueHex(input: unknown): input is string {
  return typeof input === 'string' && OPAQUE_HEX_RE.test(input)
}

export function parseHex(input: string, path?: string): Rgba {
  if (typeof input !== 'string' || !HEX_COLOR_RE.test(input)) {
    throw new ThemeCompileError('invalid_hex', `Cor hexadecimal inválida: "${String(input)}"`, path)
  }
  const body = input.slice(1)
  if (body.length === 3) {
    const r = Number.parseInt(body[0] + body[0], 16)
    const g = Number.parseInt(body[1] + body[1], 16)
    const b = Number.parseInt(body[2] + body[2], 16)
    return { r, g, b, a: 1 }
  }
  const r = Number.parseInt(body.slice(0, 2), 16)
  const g = Number.parseInt(body.slice(2, 4), 16)
  const b = Number.parseInt(body.slice(4, 6), 16)
  const a = body.length === 8 ? Number.parseInt(body.slice(6, 8), 16) / 255 : 1
  return { r, g, b, a }
}

export function parseOpaqueHex(input: string, path?: string): Rgb {
  if (typeof input !== 'string' || !OPAQUE_HEX_RE.test(input)) {
    throw new ThemeCompileError(
      'invalid_opaque_hex',
      `Cor hexadecimal opaca inválida: "${String(input)}"`,
      path,
    )
  }
  const { r, g, b } = parseHex(input, path)
  return { r, g, b }
}

export function parseCssColor(input: string): Rgba | null {
  if (typeof input !== 'string') return null
  const trimmed = input.trim()
  if (trimmed === 'transparent') {
    return { r: 0, g: 0, b: 0, a: 0 }
  }
  if (HEX_COLOR_RE.test(trimmed)) {
    return parseHex(trimmed)
  }
  const match = RGBA_COMMA_RE.exec(trimmed) ?? RGB_SLASH_RE.exec(trimmed)
  if (!match) return null
  const r = Number.parseInt(match[1], 10)
  const g = Number.parseInt(match[2], 10)
  const b = Number.parseInt(match[3], 10)
  if (r > 255 || g > 255 || b > 255) return null
  const a = match[4] !== undefined ? Number.parseFloat(match[4]) : 1
  if (!Number.isFinite(a) || a < 0 || a > 1) return null
  return { r, g, b, a }
}

function byteHex(n: number): string {
  return clampByte(n).toString(16).padStart(2, '0')
}

export function formatHex(color: Rgb | Rgba, includeAlpha = false): string {
  const base = `#${byteHex(color.r)}${byteHex(color.g)}${byteHex(color.b)}`
  if (!includeAlpha) return base
  const alpha = 'a' in color ? clamp01(color.a) : 1
  return `${base}${byteHex(alpha * 255)}`
}

export function formatRgbTriplet(color: Rgb | Rgba): string {
  return `${clampByte(color.r)} ${clampByte(color.g)} ${clampByte(color.b)}`
}

export function formatRgba(color: Rgb | Rgba, alpha?: number): string {
  const a = clamp01(alpha ?? ('a' in color ? color.a : 1))
  return `rgba(${clampByte(color.r)}, ${clampByte(color.g)}, ${clampByte(color.b)}, ${formatNumber(a, 3)})`
}

export function formatRgbSlash(color: Rgb | Rgba, alpha?: number): string {
  const a = clamp01(alpha ?? ('a' in color ? color.a : 1))
  return `rgb(${clampByte(color.r)} ${clampByte(color.g)} ${clampByte(color.b)} / ${formatNumber(a, 3)})`
}

export function formatCssColor(color: Rgba): string {
  if (color.a >= 1 - 1e-4) {
    return formatHex(color, false)
  }
  return formatRgba(color, color.a)
}

export function srgbToLinear(channel01: number): number {
  const c = clamp01(channel01)
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
}

export function linearToSrgb(linear: number): number {
  const c = clamp01(linear)
  return c <= 0.0031308 ? 12.92 * c : 1.055 * c ** (1 / 2.4) - 0.055
}

/** Conversão exata sRGB -> OKLab (Björn Ottosson). */
export function rgbToOklab(rgb: Rgb): Oklab {
  const r = srgbToLinear(rgb.r / 255)
  const g = srgbToLinear(rgb.g / 255)
  const b = srgbToLinear(rgb.b / 255)

  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)

  return {
    L: 0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
    a: 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
    b: 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
  }
}

function oklabToLinearRgb(lab: Oklab): [number, number, number] {
  const l_ = lab.L + 0.3963377774 * lab.a + 0.2158037573 * lab.b
  const m_ = lab.L - 0.1055613458 * lab.a - 0.0638541728 * lab.b
  const s_ = lab.L - 0.0894841775 * lab.a - 1.291485548 * lab.b

  const l = l_ * l_ * l_
  const m = m_ * m_ * m_
  const s = s_ * s_ * s_

  const r = +4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
  const g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
  const b = -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s
  return [r, g, b]
}

function isInLinearSrgbGamut(r: number, g: number, b: number): boolean {
  return (
    r >= -GAMUT_EPSILON &&
    r <= 1 + GAMUT_EPSILON &&
    g >= -GAMUT_EPSILON &&
    g <= 1 + GAMUT_EPSILON &&
    b >= -GAMUT_EPSILON &&
    b <= 1 + GAMUT_EPSILON
  )
}

function linearToByteRgb(r: number, g: number, b: number): Rgb {
  return {
    r: clampByte(linearToSrgb(r) * 255),
    g: clampByte(linearToSrgb(g) * 255),
    b: clampByte(linearToSrgb(b) * 255),
  }
}

export function oklabToOklch(lab: Oklab): Oklch {
  const C = Math.hypot(lab.a, lab.b)
  let h = Math.atan2(lab.b, lab.a) * RAD_TO_DEG
  if (h < 0) h += 360
  return { L: lab.L, C, h: C < 1e-7 ? 0 : h }
}

export function oklchToOklab(lch: Oklch): Oklab {
  const C = lch.C < 0 ? 0 : lch.C
  const rad = lch.h * DEG_TO_RAD
  return {
    L: clamp01(lch.L),
    a: C * Math.cos(rad),
    b: C * Math.sin(rad),
  }
}

export function rgbToOklch(rgb: Rgb): Oklch {
  return oklabToOklch(rgbToOklab(rgb))
}

/**
 * Converte OKLCH -> sRGB reduzindo apenas o croma por busca binária até caber no gamut sRGB,
 * preservando luminosidade e matiz.
 */
export function oklchToRgb(lch: Oklch): Rgb {
  const L = clamp01(lch.L)
  if (L <= 0) return { r: 0, g: 0, b: 0 }
  if (L >= 1) return { r: 255, g: 255, b: 255 }

  const C = Math.max(0, lch.C)
  const rad = lch.h * DEG_TO_RAD
  const cosH = Math.cos(rad)
  const sinH = Math.sin(rad)

  const [r0, g0, b0] = oklabToLinearRgb({ L, a: C * cosH, b: C * sinH })
  if (isInLinearSrgbGamut(r0, g0, b0)) {
    return linearToByteRgb(r0, g0, b0)
  }

  let lo = 0
  let hi = C
  for (let i = 0; i < 20; i += 1) {
    const mid = (lo + hi) * 0.5
    const [r, g, b] = oklabToLinearRgb({ L, a: mid * cosH, b: mid * sinH })
    if (isInLinearSrgbGamut(r, g, b)) {
      lo = mid
    } else {
      hi = mid
    }
  }
  const [rf, gf, bf] = oklabToLinearRgb({ L, a: lo * cosH, b: lo * sinH })
  return linearToByteRgb(rf, gf, bf)
}

export function oklabToRgb(lab: Oklab): Rgb {
  const [r, g, b] = oklabToLinearRgb(lab)
  if (isInLinearSrgbGamut(r, g, b)) {
    return linearToByteRgb(r, g, b)
  }
  return oklchToRgb(oklabToOklch(lab))
}

export function oklabDistance(a: Rgb | Oklab, b: Rgb | Oklab): number {
  const labA = 'L' in a ? a : rgbToOklab(a)
  const labB = 'L' in b ? b : rgbToOklab(b)
  return Math.hypot(labA.L - labB.L, labA.a - labB.a, labA.b - labB.b)
}

export function mixOklab(a: Rgb, b: Rgb, t: number): Rgb {
  const k = clamp01(t)
  const labA = rgbToOklab(a)
  const labB = rgbToOklab(b)
  return oklabToRgb({
    L: labA.L + (labB.L - labA.L) * k,
    a: labA.a + (labB.a - labA.a) * k,
    b: labA.b + (labB.b - labA.b) * k,
  })
}

/** Composição Porter-Duff src-over em sRGB. */
export function blendOver(fg: Rgba, bg: Rgb): Rgb {
  const alpha = clamp01(fg.a)
  if (alpha >= 1) return { r: clampByte(fg.r), g: clampByte(fg.g), b: clampByte(fg.b) }
  if (alpha <= 0) return { r: clampByte(bg.r), g: clampByte(bg.g), b: clampByte(bg.b) }
  return {
    r: clampByte(fg.r * alpha + bg.r * (1 - alpha)),
    g: clampByte(fg.g * alpha + bg.g * (1 - alpha)),
    b: clampByte(fg.b * alpha + bg.b * (1 - alpha)),
  }
}

export function relativeLuminance(rgb: Rgb): number {
  const r = srgbToLinear(rgb.r / 255)
  const g = srgbToLinear(rgb.g / 255)
  const b = srgbToLinear(rgb.b / 255)
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

function toRgbaInput(color: Rgb | Rgba | string): Rgba {
  if (typeof color === 'string') {
    const parsed = parseCssColor(color)
    if (!parsed) {
      throw new ThemeCompileError('invalid_color', `Cor inválida para contraste: "${color}"`)
    }
    return parsed
  }
  return 'a' in color ? color : { ...color, a: 1 }
}

/** Contraste WCAG 2.1 com composição de alfa sobre o fundo. */
export function contrastRatio(
  fg: Rgb | Rgba | string,
  bg: Rgb | Rgba | string,
  backdrop: Rgb = { r: 0, g: 0, b: 0 },
): number {
  const fgRgba = toRgbaInput(fg)
  const bgRgba = toRgbaInput(bg)
  const resolvedBg = bgRgba.a < 1 ? blendOver(bgRgba, backdrop) : bgRgba
  const resolvedFg = fgRgba.a < 1 ? blendOver(fgRgba, resolvedBg) : fgRgba
  const l1 = relativeLuminance(resolvedFg)
  const l2 = relativeLuminance(resolvedBg)
  const lighter = Math.max(l1, l2)
  const darker = Math.min(l1, l2)
  return (lighter + 0.05) / (darker + 0.05)
}

/**
 * Ajusta somente a luminosidade L em OKLCH com o menor deslocamento possível
 * para atingir `minRatio` contra todos os fundos fornecidos.
 */
export function adjustLightnessForContrastMulti(
  fg: Rgb,
  backgrounds: readonly Rgb[],
  minRatio: number,
  preferDirection?: 'lighter' | 'darker',
): Rgb {
  if (backgrounds.length === 0) return fg
  const minContrast = (candidate: Rgb): number => {
    let worst = Infinity
    for (const bg of backgrounds) {
      const ratio = contrastRatio(candidate, bg)
      if (ratio < worst) worst = ratio
    }
    return worst
  }

  if (minContrast(fg) >= minRatio) {
    return fg
  }

  const base = rgbToOklch(fg)
  const searchDirection = (dir: 'lighter' | 'darker'): { rgb: Rgb; delta: number; ratio: number } | null => {
    const endpointL = dir === 'lighter' ? 1 : 0
    const endpointRgb = oklchToRgb({ L: endpointL, C: base.C, h: base.h })
    const endpointRatio = minContrast(endpointRgb)
    if (endpointRatio < minRatio) {
      return null
    }
    let lo = base.L
    let hi = endpointL
    let best = endpointRgb
    for (let i = 0; i < 18; i += 1) {
      const mid = (lo + hi) * 0.5
      const candidate = oklchToRgb({ L: mid, C: base.C, h: base.h })
      if (minContrast(candidate) >= minRatio) {
        best = candidate
        hi = mid
      } else {
        lo = mid
      }
    }
    return {
      rgb: best,
      delta: Math.abs(rgbToOklch(best).L - base.L),
      ratio: minContrast(best),
    }
  }

  const lighter = searchDirection('lighter')
  const darker = searchDirection('darker')

  if (lighter && darker) {
    if (preferDirection === 'lighter' && lighter.delta <= darker.delta + 0.08) return lighter.rgb
    if (preferDirection === 'darker' && darker.delta <= lighter.delta + 0.08) return darker.rgb
    return lighter.delta <= darker.delta ? lighter.rgb : darker.rgb
  }
  if (lighter) return lighter.rgb
  if (darker) return darker.rgb

  // Se nenhum extremo alcança minRatio simultaneamente (ex: gradiente de preto a branco),
  // escolhe o L em [0, 1] que maximiza o pior contraste entre todos os fundos.
  let bestRgb = fg
  let bestRatio = minContrast(fg)
  for (let step = 0; step <= 40; step += 1) {
    const candidate = oklchToRgb({ L: step / 40, C: base.C, h: base.h })
    const ratio = minContrast(candidate)
    if (ratio > bestRatio) {
      bestRatio = ratio
      bestRgb = candidate
    }
  }
  return bestRgb
}

export function adjustLightnessForContrast(
  fg: Rgb,
  bg: Rgb,
  minRatio: number,
  preferDirection?: 'lighter' | 'darker',
): Rgb {
  return adjustLightnessForContrastMulti(fg, [bg], minRatio, preferDirection)
}

export function shiftOklchLightness(rgb: Rgb, deltaL: number, chromaScale = 1): Rgb {
  const lch = rgbToOklch(rgb)
  return oklchToRgb({
    L: clamp01(lch.L + deltaL),
    C: Math.max(0, lch.C * chromaScale),
    h: lch.h,
  })
}
