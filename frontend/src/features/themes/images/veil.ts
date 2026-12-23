/**
 * Pure WCAG 2.1 automatic veil calculation for theme background images.
 *
 * Uses server-measured relative luminance percentiles (`luma.p5`, `luma.p95`) and each variant's
 * resolved text & page-background colors to compute the minimum veil strength `s in [0, 1]`
 * guaranteeing >= 4.5:1 contrast across the entire luminance interval `[p5, p95]`.
 */
import {
  blendOver,
  parseCssColor,
  relativeLuminance,
  type Rgb,
} from '../engine/color'
import { ALLOWED_COLOR_TOKENS, deriveTokens } from '../engine/deriveTokens'
import type {
  ThemeColor,
  ThemeVariant,
  ThemeVariantName,
} from '../engine/types'

export const AUTO_VEIL_MIN_RATIO = 4.5
export const DEFAULT_VEIL_COLOR: ThemeColor = 'token:--orin-page-bg'

export interface AutoVeilInput {
  readonly luma?: { readonly p5: number; readonly p95: number }
  readonly variants: Partial<Record<ThemeVariantName, ThemeVariant>>
  readonly veilColor?: ThemeColor
  readonly imageOpacity?: number
  readonly minRatio?: number
}

export interface VariantVeilEvaluation {
  readonly variant: ThemeVariantName
  readonly requiredStrength: number
  readonly contrastBefore: number
  readonly contrastAfter: number
  readonly achievable: boolean
}

export interface AutoVeilResult {
  readonly color: ThemeColor
  readonly strength: number
  readonly achievable: boolean
  readonly minContrastBefore: number
  readonly minContrastAfter: number
  readonly recommendedColor: ThemeColor
  readonly recommendedStrength: number
  readonly perVariant: Partial<Record<ThemeVariantName, VariantVeilEvaluation>>
}

export interface EvaluateVeilInput {
  readonly luma?: { readonly p5: number; readonly p95: number }
  readonly variants: Partial<Record<ThemeVariantName, ThemeVariant>>
  readonly veilColor: ThemeColor
  readonly strength: number
  readonly imageOpacity?: number
  readonly minRatio?: number
}

export interface EvaluateVeilResult {
  readonly ok: boolean
  readonly minContrast: number
  readonly perVariant: Partial<Record<ThemeVariantName, number>>
}

function clamp01(value: number): number {
  if (!Number.isFinite(value)) return 0
  return value < 0 ? 0 : value > 1 ? 1 : value
}

function linearToSrgbByte(linear: number): number {
  const clamped = clamp01(linear)
  const srgb = clamped <= 0.0031308
    ? 12.92 * clamped
    : 1.055 * Math.pow(clamped, 1 / 2.4) - 0.055
  return Math.round(clamp01(srgb) * 255)
}

function lumaToGrayRgb(luma: number): Rgb {
  const c = linearToSrgbByte(luma)
  return { r: c, g: c, b: c }
}

function contrastFromLuminances(l1: number, l2: number): number {
  const lighter = Math.max(l1, l2)
  const darker = Math.min(l1, l2)
  return (lighter + 0.05) / (darker + 0.05)
}

function roundRatio(value: number): number {
  return Math.round(value * 100) / 100
}

function roundStrengthUp(value: number): number {
  const clamped = clamp01(value)
  if (clamped <= 0) return 0
  if (clamped >= 1) return 1
  return Math.min(1, Math.ceil(clamped * 100 - 1e-9) / 100)
}

interface ResolvedVariantColors {
  readonly variant: ThemeVariantName
  readonly textLuma: number
  readonly pageBg: Rgb
  readonly veilRgb: Rgb
}

function resolveVariantTokens(variantName: ThemeVariantName, variant: ThemeVariant): Record<string, string> {
  return deriveTokens(variantName, variant)
}

function resolveTokenOrHexRgb(
  color: ThemeColor,
  tokens: Record<string, string>,
  fallback: Rgb,
): Rgb {
  if (typeof color === 'string' && color.startsWith('token:')) {
    const tokenName = color.slice('token:'.length)
    if (ALLOWED_COLOR_TOKENS.has(tokenName) && tokens[tokenName]) {
      const parsed = parseCssColor(tokens[tokenName])
      if (parsed) return parsed.a < 1 ? blendOver(parsed, fallback) : parsed
    }
    return fallback
  }
  const parsed = parseCssColor(color)
  if (!parsed) return fallback
  return parsed.a < 1 ? blendOver(parsed, fallback) : parsed
}

function collectVariantColors(
  variants: Partial<Record<ThemeVariantName, ThemeVariant>>,
  veilColor: ThemeColor,
): ResolvedVariantColors[] {
  const out: ResolvedVariantColors[] = []
  const order: readonly ThemeVariantName[] = ['dark', 'light']
  for (const name of order) {
    const variant = variants[name]
    if (!variant) continue
    const tokens = resolveVariantTokens(name, variant)
    const fallbackBg: Rgb = name === 'light' ? { r: 245, g: 245, b: 248 } : { r: 16, g: 16, b: 20 }
    const fallbackText: Rgb = name === 'light' ? { r: 24, g: 22, b: 34 } : { r: 244, g: 243, b: 248 }
    const pageBg = resolveTokenOrHexRgb('token:--orin-page-bg', tokens, fallbackBg)
    const textRgb = resolveTokenOrHexRgb('token:--orin-text-primary', tokens, fallbackText)
    const veilRgb = resolveTokenOrHexRgb(veilColor, tokens, pageBg)
    out.push({
      variant: name,
      textLuma: relativeLuminance(textRgb),
      pageBg,
      veilRgb,
    })
  }
  return out
}

function resolveLumaRange(luma: AutoVeilInput['luma']): readonly [number, number] {
  if (!luma) return [0, 1]
  const p5 = clamp01(luma.p5)
  const p95 = clamp01(luma.p95)
  return p5 <= p95 ? [p5, p95] : [p95, p5]
}

/**
 * Computes the worst-case WCAG 2.1 contrast ratio between `textLuma` and any image pixel
 * in `[lumaLo, lumaHi]` composited at `imageOpacity` over `pageBg` and then veiled by
 * `veilRgb` at `strength`.
 */
function worstContrastOnInterval(
  colors: ResolvedVariantColors,
  lumaLo: number,
  lumaHi: number,
  imageOpacity: number,
  strength: number,
): number {
  const op = clamp01(imageOpacity)
  const s = clamp01(strength)

  const imgLo = op <= 0
    ? colors.pageBg
    : blendOver({ ...lumaToGrayRgb(lumaLo), a: op }, colors.pageBg)
  const imgHi = op <= 0
    ? colors.pageBg
    : blendOver({ ...lumaToGrayRgb(lumaHi), a: op }, colors.pageBg)

  const veiledLo = s <= 0 ? imgLo : blendOver({ ...colors.veilRgb, a: s }, imgLo)
  const veiledHi = s <= 0 ? imgHi : blendOver({ ...colors.veilRgb, a: s }, imgHi)

  const outLo = relativeLuminance(veiledLo)
  const outHi = relativeLuminance(veiledHi)
  const minOut = Math.min(outLo, outHi)
  const maxOut = Math.max(outLo, outHi)

  // Contrast drops to 1:1 whenever the text luminance falls inside the resulting background range.
  if (colors.textLuma >= minOut && colors.textLuma <= maxOut) {
    return 1
  }

  return Math.min(
    contrastFromLuminances(colors.textLuma, minOut),
    contrastFromLuminances(colors.textLuma, maxOut),
  )
}

function solveVariantMinimumStrength(
  colors: ResolvedVariantColors,
  lumaLo: number,
  lumaHi: number,
  imageOpacity: number,
  minRatio: number,
): VariantVeilEvaluation {
  const contrastBefore = worstContrastOnInterval(colors, lumaLo, lumaHi, imageOpacity, 0)
  if (contrastBefore >= minRatio) {
    return {
      variant: colors.variant,
      requiredStrength: 0,
      contrastBefore: roundRatio(contrastBefore),
      contrastAfter: roundRatio(contrastBefore),
      achievable: true,
    }
  }

  const maxContrast = worstContrastOnInterval(colors, lumaLo, lumaHi, imageOpacity, 1)
  if (maxContrast < minRatio) {
    return {
      variant: colors.variant,
      requiredStrength: 1,
      contrastBefore: roundRatio(contrastBefore),
      contrastAfter: roundRatio(maxContrast),
      achievable: false,
    }
  }

  // Binary search for minimum continuous strength in [0, 1]
  let lo = 0
  let hi = 1
  for (let i = 0; i < 24; i += 1) {
    const mid = (lo + hi) * 0.5
    if (worstContrastOnInterval(colors, lumaLo, lumaHi, imageOpacity, mid) >= minRatio) {
      hi = mid
    } else {
      lo = mid
    }
  }

  // Round up to 0.01 step so the rounded value always satisfies >= minRatio.
  let stepped = roundStrengthUp(hi)
  while (
    stepped < 1
    && worstContrastOnInterval(colors, lumaLo, lumaHi, imageOpacity, stepped) < minRatio
  ) {
    stepped = Math.min(1, Math.round((stepped + 0.01) * 100) / 100)
  }

  const contrastAfter = worstContrastOnInterval(colors, lumaLo, lumaHi, imageOpacity, stepped)
  return {
    variant: colors.variant,
    requiredStrength: stepped,
    contrastBefore: roundRatio(contrastBefore),
    contrastAfter: roundRatio(contrastAfter),
    achievable: contrastAfter >= minRatio,
  }
}

export function evaluateVeilContrast(input: EvaluateVeilInput): EvaluateVeilResult {
  const minRatio = input.minRatio ?? AUTO_VEIL_MIN_RATIO
  const imageOpacity = input.imageOpacity ?? 1
  const [lumaLo, lumaHi] = resolveLumaRange(input.luma)
  const resolved = collectVariantColors(input.variants, input.veilColor)

  if (resolved.length === 0) {
    return { ok: true, minContrast: 21, perVariant: {} }
  }

  const perVariant: Partial<Record<ThemeVariantName, number>> = {}
  let worst = Infinity
  for (const item of resolved) {
    const ratio = worstContrastOnInterval(item, lumaLo, lumaHi, imageOpacity, input.strength)
    perVariant[item.variant] = roundRatio(ratio)
    if (ratio < worst) worst = ratio
  }

  return {
    ok: worst >= minRatio,
    minContrast: roundRatio(worst),
    perVariant,
  }
}

export function calculateAutoVeil(input: AutoVeilInput): AutoVeilResult {
  const veilColor = input.veilColor ?? DEFAULT_VEIL_COLOR
  const imageOpacity = input.imageOpacity ?? 1
  const minRatio = input.minRatio ?? AUTO_VEIL_MIN_RATIO
  const [lumaLo, lumaHi] = resolveLumaRange(input.luma)
  const resolved = collectVariantColors(input.variants, veilColor)

  if (resolved.length === 0) {
    return {
      color: veilColor,
      strength: 0,
      achievable: true,
      minContrastBefore: 21,
      minContrastAfter: 21,
      recommendedColor: DEFAULT_VEIL_COLOR,
      recommendedStrength: 0,
      perVariant: {},
    }
  }

  const perVariant: Partial<Record<ThemeVariantName, VariantVeilEvaluation>> = {}
  let requiredStrength = 0
  let achievable = true
  let minContrastBefore = Infinity

  for (const item of resolved) {
    const evaluation = solveVariantMinimumStrength(item, lumaLo, lumaHi, imageOpacity, minRatio)
    perVariant[item.variant] = evaluation
    if (evaluation.requiredStrength > requiredStrength) {
      requiredStrength = evaluation.requiredStrength
    }
    if (!evaluation.achievable) {
      achievable = false
    }
    if (evaluation.contrastBefore < minContrastBefore) {
      minContrastBefore = evaluation.contrastBefore
    }
  }

  // Evaluate final worst-case contrast across all variants at the shared strength
  let minContrastAfter = Infinity
  for (const item of resolved) {
    const ratio = worstContrastOnInterval(item, lumaLo, lumaHi, imageOpacity, requiredStrength)
    if (ratio < minContrastAfter) {
      minContrastAfter = ratio
    }
    const prev = perVariant[item.variant]
    if (prev) {
      perVariant[item.variant] = {
        ...prev,
        contrastAfter: roundRatio(ratio),
      }
    }
  }

  let recommendedColor: ThemeColor = veilColor
  let recommendedStrength = requiredStrength

  if (!achievable && veilColor !== DEFAULT_VEIL_COLOR) {
    const fallback = calculateAutoVeil({
      ...input,
      veilColor: DEFAULT_VEIL_COLOR,
    })
    recommendedColor = fallback.color
    recommendedStrength = fallback.strength
  }

  return {
    color: veilColor,
    strength: requiredStrength,
    achievable,
    minContrastBefore: roundRatio(minContrastBefore),
    minContrastAfter: roundRatio(minContrastAfter),
    recommendedColor,
    recommendedStrength,
    perVariant,
  }
}
