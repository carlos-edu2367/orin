/**
 * Derivação determinística de todos os tokens de cor e triplas `-rgb` de `contract/tokens.json`
 * a partir das 4 sementes da variante (`background`, `surface`, `text`, `accent`) e sobrescritas `tokens`.
 *
 * Regras:
 * - Emite todos os tokens `color` e `rgb` de `tokens.json`, nunca `--orin-qr-*`.
 * - Sobrescritas em `variant.tokens` vencem; `--orin-tint-accent-*` segue o `--orin-accent` final;
 *   `--orin-status-danger-*` segue o `--orin-danger` final; triplas `-rgb` seguem a cor final.
 * - Escalas alfa, bordas e overlays saem do texto sobre o fundo (claro no escuro, escuro no claro).
 * - Semânticas (success, warn, danger, info, diff, project) preservam os matizes do Orin e ajustam
 *   luminosidade para contraste WCAG AA no fundo do tema.
 */
import tokensContract from '../contract/tokens.json'
import {
  adjustLightnessForContrastMulti,
  blendOver,
  contrastRatio,
  formatCssColor,
  formatHex,
  formatRgba,
  formatRgbSlash,
  formatRgbTriplet,
  mixOklab,
  oklchToRgb,
  parseCssColor,
  parseHex,
  parseOpaqueHex,
  rgbToOklch,
  shiftOklchLightness,
  type Rgb,
} from './color'
import { assertNoForbiddenKeys, assertSafeObject, ThemeCompileError } from './errors'
import type { ThemeVariant, ThemeVariantName } from './types'

export const ALLOWED_COLOR_TOKENS: ReadonlySet<string> = new Set(tokensContract.color)
export const RGB_TOKEN_MAP: Readonly<Record<string, string>> = tokensContract.rgb

const VALID_VARIANTS: ReadonlySet<string> = new Set(['dark', 'light'])

/** Matizes canônicos OKLCH das cores semânticas do Orin. */
const SEMANTIC_BASE = {
  success: { darkL: 0.80, darkC: 0.175, lightL: 0.51, lightC: 0.135, h: 149 },
  warn: { darkL: 0.84, darkC: 0.11, lightL: 0.52, lightC: 0.135, h: 78 },
  danger: { darkL: 0.71, darkC: 0.17, lightL: 0.49, lightC: 0.19, h: 20 },
  info: { darkL: 0.71, darkC: 0.15, lightL: 0.47, lightC: 0.19, h: 256 },
  violet: { darkL: 0.65, darkC: 0.19, lightL: 0.49, lightC: 0.21, h: 289 },
} as const

function pickContrastingInk(bg: Rgb, preferDark: Rgb, preferLight: Rgb): Rgb {
  const cDark = contrastRatio(preferDark, bg)
  const cLight = contrastRatio(preferLight, bg)
  return cDark >= cLight ? preferDark : preferLight
}

function deriveSemantic(
  spec: { darkL: number; darkC: number; lightL: number; lightC: number; h: number },
  isDark: boolean,
  surfaces: readonly Rgb[],
  minRatio = 4.5,
): Rgb {
  const seed = oklchToRgb({
    L: isDark ? spec.darkL : spec.lightL,
    C: isDark ? spec.darkC : spec.lightC,
    h: spec.h,
  })
  return adjustLightnessForContrastMulti(seed, surfaces, minRatio, isDark ? 'lighter' : 'darker')
}

function resolveColorFromTokenValue(value: string, fallbackBg: Rgb): Rgb {
  const parsed = parseCssColor(value)
  if (!parsed) return fallbackBg
  return parsed.a < 1 ? blendOver(parsed, fallbackBg) : parsed
}

export function recomputeRgbTriplets(
  tokens: Record<string, string>,
  fallbackBg: Rgb,
): void {
  for (const [rgbName, sourceName] of Object.entries(RGB_TOKEN_MAP)) {
    const sourceVal = tokens[sourceName]
    const rgb = sourceVal ? resolveColorFromTokenValue(sourceVal, fallbackBg) : fallbackBg
    tokens[rgbName] = formatRgbTriplet(rgb)
  }
}

export function deriveTokens(
  variantName: ThemeVariantName,
  variant: ThemeVariant,
): Record<string, string> {
  if (!VALID_VARIANTS.has(variantName)) {
    throw new ThemeCompileError('invalid_variant', `Variante inválida: "${String(variantName)}"`, 'variant')
  }
  const variantObj = assertSafeObject(variant, `variants.${variantName}`)
  const paletteObj = assertSafeObject(variantObj.palette, `variants.${variantName}.palette`)

  const bgRgb = parseOpaqueHex(String(paletteObj.background ?? ''), `variants.${variantName}.palette.background`)
  const surfaceRgb = parseOpaqueHex(String(paletteObj.surface ?? ''), `variants.${variantName}.palette.surface`)
  const textRgb = parseOpaqueHex(String(paletteObj.text ?? ''), `variants.${variantName}.palette.text`)
  const accentRgb = parseOpaqueHex(String(paletteObj.accent ?? ''), `variants.${variantName}.palette.accent`)

  // Valida overrides de variant.tokens antes de qualquer derivação
  const rawOverrides = variantObj.tokens
  const overrides: Record<string, string> = Object.create(null) as Record<string, string>
  if (rawOverrides !== undefined) {
    assertNoForbiddenKeys(rawOverrides, `variants.${variantName}.tokens`)
    const overridesObj = assertSafeObject(rawOverrides, `variants.${variantName}.tokens`)
    for (const [key, val] of Object.entries(overridesObj)) {
      if (key.startsWith('--orin-qr-')) {
        throw new ThemeCompileError(
          'forbidden_qr_token',
          `Token de QR Code não pode ser alterado: "${key}"`,
          `variants.${variantName}.tokens.${key}`,
        )
      }
      if (!ALLOWED_COLOR_TOKENS.has(key)) {
        throw new ThemeCompileError(
          'unknown_token',
          `Token desconhecido: "${key}"`,
          `variants.${variantName}.tokens.${key}`,
        )
      }
      if (typeof val !== 'string') {
        throw new ThemeCompileError(
          'invalid_token_value',
          `Valor inválido para "${key}"`,
          `variants.${variantName}.tokens.${key}`,
        )
      }
      const parsed = parseHex(val, `variants.${variantName}.tokens.${key}`)
      overrides[key] = formatCssColor(parsed)
    }
  }

  const hasOverride = (name: string): boolean => Object.prototype.hasOwnProperty.call(overrides, name)

  const isDark = variantName === 'dark'
  const surfaceLch = rgbToOklch(surfaceRgb)
  const bgLch = rgbToOklch(bgRgb)

  // 1. Superfícies (calibradas nos temas dark e light embutidos)
  const pageBg = bgRgb
  const surface0 = bgRgb
  const surface1 = surfaceRgb
  const surface2 = isDark
    ? oklchToRgb({ L: Math.min(1, surfaceLch.L + 0.027), C: surfaceLch.C * 1.05, h: surfaceLch.h })
    : oklchToRgb({ L: Math.min(1, surfaceLch.L + 0.025), C: surfaceLch.C * 0.2, h: surfaceLch.h })
  const surface3 = isDark
    ? oklchToRgb({ L: Math.min(1, surfaceLch.L + 0.045), C: surfaceLch.C * 1.1, h: surfaceLch.h })
    : oklchToRgb({ L: Math.min(1, surfaceLch.L + 0.03), C: surfaceLch.C * 0.1, h: surfaceLch.h })

  const bgPrimary = isDark ? surface1 : mixOklab(bgRgb, surface1, 0.5)
  const bgSecondary = isDark ? pageBg : surface2
  const bgElevated = isDark
    ? surface2
    : oklchToRgb({ L: Math.max(0, bgLch.L - 0.012), C: bgLch.C, h: bgLch.h })

  // 2. Texto
  const textPrimary = textRgb
  const textSecondarySeed = isDark
    ? mixOklab(textPrimary, surface1, 0.36)
    : mixOklab(textPrimary, surface1, 0.25)
  const textSecondary = adjustLightnessForContrastMulti(
    textSecondarySeed,
    [surface1],
    4.5,
    isDark ? 'lighter' : 'darker',
  )
  const textMutedSeed = isDark
    ? mixOklab(textPrimary, surface1, 0.345)
    : mixOklab(textPrimary, surface1, 0.42)
  const textMuted = adjustLightnessForContrastMulti(
    textMutedSeed,
    [surface1],
    4.5,
    isDark ? 'lighter' : 'darker',
  )

  // 3. Escalas alfa, bordas e overlays a partir do texto sobre o fundo
  const alphaBase = textPrimary
  const darkScrimBase: Rgb = isDark
    ? { r: 0, g: 0, b: 0 }
    : mixOklab({ r: 0, g: 0, b: 0 }, textPrimary, 0.25)

  const contrastSurfaces: readonly Rgb[] = [surface1, pageBg]

  // 4. Semânticas preservando matizes do Orin
  const successRgb = deriveSemantic(SEMANTIC_BASE.success, isDark, contrastSurfaces, 4.5)
  const warnRgb = deriveSemantic(SEMANTIC_BASE.warn, isDark, contrastSurfaces, 4.5)
  const dangerRgb = deriveSemantic(SEMANTIC_BASE.danger, isDark, contrastSurfaces, 4.5)
  const infoRgb = deriveSemantic(SEMANTIC_BASE.info, isDark, contrastSurfaces, 4.5)
  const violetBrightRgb = deriveSemantic(SEMANTIC_BASE.violet, isDark, [surface1], 3.5)

  const out: Record<string, string> = {}

  // Superfícies
  out['--orin-bg-primary'] = formatHex(bgPrimary)
  out['--orin-bg-secondary'] = formatHex(bgSecondary)
  out['--orin-bg-elevated'] = formatHex(bgElevated)
  out['--orin-page-bg'] = formatHex(pageBg)
  out['--orin-ink'] = formatHex(pageBg)
  out['--orin-surface-0'] = formatHex(surface0)
  out['--orin-surface-1'] = formatHex(surface1)
  out['--orin-surface'] = formatHex(surface1)
  out['--orin-surface-2'] = formatHex(surface2)
  out['--orin-surface-3'] = formatHex(surface3)
  out['--orin-surface-translucent'] = formatRgba(alphaBase, isDark ? 0.04 : 0.035)
  out['--orin-surface-translucent-strong'] = formatRgba(alphaBase, isDark ? 0.075 : 0.065)
  out['--orin-surface-hover'] = formatRgba(alphaBase, isDark ? 0.06 : 0.05)

  // Escala alfa e bordas
  out['--orin-alpha-1'] = formatRgba(alphaBase, isDark ? 0.04 : 0.05)
  out['--orin-alpha-2'] = formatRgba(alphaBase, isDark ? 0.09 : 0.1)
  out['--orin-alpha-3'] = formatRgba(alphaBase, isDark ? 0.15 : 0.18)
  out['--orin-alpha-4'] = formatRgba(alphaBase, isDark ? 0.28 : 0.35)
  out['--orin-border-subtle'] = formatRgba(alphaBase, isDark ? 0.06 : 0.08)

  // Texto
  out['--orin-text-primary'] = formatHex(textPrimary)
  out['--orin-text-secondary'] = formatHex(textSecondary)
  out['--orin-text-muted'] = formatHex(textMuted)
  out['--orin-text-disabled'] = formatRgba(textPrimary, isDark ? 0.34 : 0.38)
  out['--orin-mono-readable'] = isDark
    ? formatRgba(textPrimary, 0.9)
    : formatHex(mixOklab(textPrimary, surface1, 0.12))

  // Semânticos base
  out['--orin-accent'] = formatHex(accentRgb)
  out['--orin-success'] = formatHex(successRgb)
  out['--orin-warn'] = formatHex(warnRgb)
  out['--orin-danger'] = formatHex(dangerRgb)
  out['--orin-info'] = formatHex(infoRgb)
  out['--orin-violet-bright'] = formatHex(violetBrightRgb)

  // Overlays (1..11) e scrims
  const overlayAlphas = [0.02, 0.03, 0.04, 0.05, 0.06, 0.07, 0.08, 0.1, 0.12, 0.14, 0.18]
  for (let i = 0; i < overlayAlphas.length; i += 1) {
    out[`--orin-overlay-${i + 1}`] = formatRgba(alphaBase, overlayAlphas[i])
  }
  out['--orin-pure-white'] = '#ffffff'
  out['--orin-modal-backdrop'] = formatRgbSlash(
    mixOklab({ r: 4, g: 5, b: 7 }, pageBg, isDark ? 0.2 : 0.05),
    0.7,
  )
  out['--orin-dialog-backdrop'] = formatRgbSlash(
    mixOklab({ r: 5, g: 5, b: 8 }, pageBg, isDark ? 0.2 : 0.05),
    0.6,
  )
  out['--orin-scrim-soft'] = formatRgba(darkScrimBase, 0.22)
  out['--orin-scrim-mid'] = formatRgba(darkScrimBase, 0.3)
  out['--orin-scrim-strong'] = formatRgba(darkScrimBase, 0.32)
  out['--orin-scrim-modal'] = formatRgba(
    mixOklab({ r: 5, g: 4, b: 12 }, pageBg, isDark ? 0.2 : 0.05),
    0.6,
  )

  // Mascot
  out['--orin-mascot-feature'] = isDark
    ? formatHex(shiftOklchLightness(pageBg, 0.08))
    : formatHex(shiftOklchLightness(textPrimary, 0.08))
  out['--orin-mascot-shadow'] = formatRgba(
    isDark ? darkScrimBase : mixOklab(textPrimary, accentRgb, 0.15),
    isDark ? 0.28 : 0.12,
  )

  // UI auxiliares
  out['--orin-ui-ink'] = formatHex(textPrimary)
  out['--orin-ui-muted'] = formatHex(textSecondary)
  out['--orin-ui-card-bg'] = formatHex(isDark ? mixOklab(surface1, surface2, 0.65) : surface2)
  out['--orin-ui-control-bg'] = formatHex(
    isDark ? shiftOklchLightness(surface3, 0.015) : bgElevated,
  )
  out['--orin-ui-field-bg'] = formatHex(isDark ? surface1 : surface2)

  // Aplica overrides de tokens-chave antes de derivar dependentes diretos
  for (const [key, val] of Object.entries(overrides)) {
    out[key] = val
  }

  // Lê os valores FINAIS das cores-base para derivar famílias dependentes
  const finalSurface1 = resolveColorFromTokenValue(out['--orin-surface-1'], surface1)
  const finalPageBg = resolveColorFromTokenValue(out['--orin-page-bg'], pageBg)
  const finalText = resolveColorFromTokenValue(out['--orin-text-primary'], textPrimary)
  const finalAccent = resolveColorFromTokenValue(out['--orin-accent'], accentRgb)
  const finalDanger = resolveColorFromTokenValue(out['--orin-danger'], dangerRgb)
  const finalSuccess = resolveColorFromTokenValue(out['--orin-success'], successRgb)
  const finalWarn = resolveColorFromTokenValue(out['--orin-warn'], warnRgb)
  const finalInfo = resolveColorFromTokenValue(out['--orin-info'], infoRgb)
  const finalViolet = resolveColorFromTokenValue(out['--orin-violet-bright'], violetBrightRgb)

  const setIfNotOverridden = (name: string, value: string): void => {
    if (!hasOverride(name)) {
      out[name] = value
    }
  }

  // 5. Família do acento (sempre a partir do --orin-accent final)
  const accentLch = rgbToOklch(finalAccent)
  const accentStrong = oklchToRgb({
    L: Math.max(0.08, accentLch.L - (isDark ? 0.055 : 0.065)),
    C: accentLch.C * 1.04,
    h: accentLch.h,
  })
  const accentHover = isDark
    ? oklchToRgb({ L: Math.min(0.96, accentLch.L + 0.05), C: accentLch.C * 0.96, h: accentLch.h })
    : accentStrong
  const accentSoft = isDark
    ? oklchToRgb({ L: Math.min(0.96, accentLch.L + 0.12), C: accentLch.C * 0.65, h: accentLch.h })
    : oklchToRgb({ L: Math.max(0.12, accentLch.L - 0.11), C: accentLch.C * 0.9, h: accentLch.h })
  const darkInkForAccent = oklchToRgb({
    L: 0.20,
    C: Math.min(0.032, accentLch.C * 0.3),
    h: accentLch.h,
  })
  const accentInk = pickContrastingInk(finalAccent, darkInkForAccent, { r: 255, g: 255, b: 255 })

  setIfNotOverridden('--orin-accent-strong', formatHex(accentStrong))
  setIfNotOverridden('--orin-accent-hover', formatHex(accentHover))
  setIfNotOverridden('--orin-accent-soft', formatHex(accentSoft))
  setIfNotOverridden('--orin-accent-ink', formatHex(accentInk))
  setIfNotOverridden('--orin-accent-dim', formatRgba(finalAccent, isDark ? 0.86 : 0.78))
  setIfNotOverridden('--orin-accent-bg', formatRgba(finalAccent, isDark ? 0.12 : 0.09))
  setIfNotOverridden('--orin-accent-border', formatRgba(finalAccent, isDark ? 0.4 : 0.3))
  setIfNotOverridden('--orin-surface-selected', formatRgba(finalAccent, isDark ? 0.14 : 0.1))
  setIfNotOverridden('--orin-border-focus', formatHex(finalAccent))
  setIfNotOverridden('--orin-orb-core', formatHex(finalAccent))
  setIfNotOverridden('--orin-ui-accent-ink', formatHex(accentInk))
  setIfNotOverridden('--orin-ui-friend-accent', formatHex(finalAccent))
  setIfNotOverridden('--orin-ui-slider-border', formatHex(accentHover))

  // --orin-tint-accent-* derivados do --orin-accent final
  const accentTints = [12, 14, 18, 20, 22, 28, 30, 35, 45] as const
  for (const pct of accentTints) {
    setIfNotOverridden(`--orin-tint-accent-${pct}`, formatRgba(finalAccent, pct / 100))
  }

  // --orin-tint-violet-*
  for (const pct of [14, 16, 25, 28] as const) {
    setIfNotOverridden(`--orin-tint-violet-${pct}`, formatRgba(finalViolet, pct / 100))
  }

  // 6. Semânticos dependentes (success, warn, danger, info, diff, project, status-*)
  setIfNotOverridden('--orin-success-bg', formatRgba(finalSuccess, isDark ? 0.12 : 0.1))
  setIfNotOverridden('--orin-success-border', formatRgba(finalSuccess, isDark ? 0.34 : 0.3))
  setIfNotOverridden('--orin-warn-bg', formatRgba(finalWarn, isDark ? 0.14 : 0.1))
  setIfNotOverridden('--orin-warn-border', formatRgba(finalWarn, isDark ? 0.35 : 0.3))
  setIfNotOverridden('--orin-danger-bg', formatRgba(finalDanger, isDark ? 0.14 : 0.09))
  setIfNotOverridden('--orin-danger-border', formatRgba(finalDanger, isDark ? 0.38 : 0.3))
  setIfNotOverridden('--orin-info-bg', formatRgba(finalInfo, isDark ? 0.14 : 0.09))

  const dangerDarkInk = oklchToRgb({ L: 0.19, C: 0.03, h: rgbToOklch(finalDanger).h })
  const dangerInk = pickContrastingInk(finalDanger, dangerDarkInk, { r: 255, g: 255, b: 255 })
  setIfNotOverridden('--orin-ui-danger-ink', formatHex(dangerInk))

  // Pastas de projetos
  setIfNotOverridden('--orin-project-violet-fg', formatHex(finalAccent))
  setIfNotOverridden('--orin-project-violet-bg', formatRgba(finalAccent, 0.16))
  setIfNotOverridden('--orin-project-blue-fg', formatHex(finalInfo))
  setIfNotOverridden('--orin-project-blue-bg', formatRgba(finalInfo, 0.16))
  setIfNotOverridden('--orin-project-green-fg', formatHex(finalSuccess))
  setIfNotOverridden('--orin-project-green-bg', formatRgba(finalSuccess, 0.16))

  // Diffs
  const diffAddText = adjustLightnessForContrastMulti(
    shiftOklchLightness(finalSuccess, isDark ? 0.07 : -0.05),
    [finalSurface1],
    4.5,
    isDark ? 'lighter' : 'darker',
  )
  const diffDelText = adjustLightnessForContrastMulti(
    shiftOklchLightness(finalDanger, isDark ? 0.08 : -0.04),
    [finalSurface1],
    4.5,
    isDark ? 'lighter' : 'darker',
  )
  setIfNotOverridden('--orin-diff-add-text', formatHex(diffAddText))
  setIfNotOverridden('--orin-diff-add-bg', formatRgba(finalSuccess, isDark ? 0.14 : 0.1))
  setIfNotOverridden('--orin-diff-add-line-bg', formatRgba(finalSuccess, isDark ? 0.22 : 0.18))
  setIfNotOverridden('--orin-diff-del-text', formatHex(diffDelText))
  setIfNotOverridden('--orin-diff-del-bg', formatRgba(finalDanger, isDark ? 0.14 : 0.1))
  setIfNotOverridden('--orin-diff-del-line-bg', formatRgba(finalDanger, isDark ? 0.22 : 0.18))

  // Status OK / Warn / Info
  const okSoft = shiftOklchLightness(finalSuccess, isDark ? 0.06 : -0.04)
  const okMint = shiftOklchLightness(finalSuccess, isDark ? 0.05 : -0.02, 0.8)
  setIfNotOverridden('--orin-status-ok-fg', formatHex(finalSuccess))
  setIfNotOverridden('--orin-status-ok-fg-soft', formatHex(okSoft))
  setIfNotOverridden('--orin-status-ok-fg-mint', formatHex(okMint))
  setIfNotOverridden('--orin-status-ok-bg', formatRgba(finalSuccess, 0.14))
  setIfNotOverridden('--orin-status-ok-border', formatRgba(finalSuccess, 0.35))
  setIfNotOverridden('--orin-status-ok-bg-emerald', formatRgba(finalSuccess, 0.16))
  setIfNotOverridden('--orin-status-ok-border-emerald', formatRgba(finalSuccess, 0.34))

  const warnDot = shiftOklchLightness(finalWarn, isDark ? 0.04 : 0.06)
  setIfNotOverridden('--orin-status-warn-fg', formatHex(finalWarn))
  setIfNotOverridden('--orin-status-warn-dot', formatHex(warnDot))
  setIfNotOverridden('--orin-status-warn-glow', formatRgba(warnDot, 0.55))
  setIfNotOverridden('--orin-status-warn-bg-soft', formatRgba(finalWarn, 0.1))
  setIfNotOverridden('--orin-status-warn-bg', formatRgba(finalWarn, 0.14))
  setIfNotOverridden('--orin-status-warn-border', formatRgba(finalWarn, 0.35))
  setIfNotOverridden('--orin-status-warn-border-strong', formatRgba(finalWarn, 0.45))

  setIfNotOverridden('--orin-status-info-fg', formatHex(finalInfo))
  setIfNotOverridden('--orin-status-info-bg', formatRgba(finalInfo, 0.14))
  setIfNotOverridden('--orin-status-info-bg-strong', formatRgba(finalInfo, 0.16))
  setIfNotOverridden('--orin-status-info-border', formatRgba(finalInfo, 0.35))

  // --orin-status-danger-* sempre derivados a partir do --orin-danger final
  const dangerSoft = shiftOklchLightness(finalDanger, isDark ? 0.07 : -0.05, 0.85)
  const dangerCoral = shiftOklchLightness(finalDanger, isDark ? 0.08 : -0.02, 0.9)
  const dangerPeach = shiftOklchLightness(finalDanger, isDark ? 0.13 : 0.04, 0.72)
  setIfNotOverridden('--orin-status-danger-fg', formatHex(finalDanger))
  setIfNotOverridden('--orin-status-danger-fg-soft', formatHex(dangerSoft))
  setIfNotOverridden('--orin-status-danger-fg-coral', formatHex(dangerCoral))
  setIfNotOverridden('--orin-status-danger-fg-peach', formatHex(dangerPeach))
  setIfNotOverridden('--orin-status-danger-bg', formatRgba(finalDanger, 0.14))
  setIfNotOverridden('--orin-status-danger-bg-soft', formatRgba(finalDanger, 0.12))
  setIfNotOverridden('--orin-status-danger-bg-rgb', formatRgbSlash(finalDanger, 0.12))
  setIfNotOverridden('--orin-status-danger-border', formatRgba(finalDanger, 0.35))
  setIfNotOverridden('--orin-status-danger-border-rgb', formatRgbSlash(finalDanger, 0.5))
  setIfNotOverridden('--orin-status-danger-border-coral', formatRgba(dangerCoral, 0.5))
  setIfNotOverridden('--orin-status-danger-border-coral-soft', formatRgba(dangerCoral, 0.3))
  setIfNotOverridden('--orin-status-danger-border-coral-mid', formatRgba(dangerCoral, 0.23))
  setIfNotOverridden('--orin-status-danger-bg-coral', formatRgba(dangerCoral, 0.045))

  // 7. Tokens --orin-light-* coerentes com a paleta ativa
  const lightInk = isDark ? finalText : finalText
  const lightInkSoft = shiftOklchLightness(lightInk, isDark ? -0.03 : 0.03)
  const lightMuted = resolveColorFromTokenValue(out['--orin-text-secondary'], textSecondary)
  const lightSurfaceSubtle = isDark ? surface2 : mixOklab(finalPageBg, finalSurface1, 0.6)
  const lightSurfacePill = isDark ? surface3 : mixOklab(finalPageBg, finalSurface1, 0.35)
  const lightBorderPill = isDark
    ? shiftOklchLightness(surface3, 0.12)
    : shiftOklchLightness(finalPageBg, -0.1)

  const lightAccentDeep = oklchToRgb({
    L: isDark ? Math.min(0.95, accentLch.L + 0.15) : Math.max(0.16, accentLch.L - 0.18),
    C: accentLch.C * 0.9,
    h: accentLch.h,
  })
  const lightAccentSurface = isDark
    ? mixOklab(finalSurface1, finalAccent, 0.14)
    : mixOklab(finalSurface1, finalAccent, 0.08)

  const lightOkInk = shiftOklchLightness(finalSuccess, isDark ? 0.1 : -0.1)
  const lightWarnInk = shiftOklchLightness(finalWarn, isDark ? 0.1 : -0.12)
  const lightWarnBg = isDark
    ? mixOklab(finalSurface1, finalWarn, 0.16)
    : mixOklab(finalSurface1, finalWarn, 0.18)
  const lightWarnBorder = shiftOklchLightness(finalWarn, isDark ? -0.05 : 0.22)
  const lightDangerInk = shiftOklchLightness(finalDanger, isDark ? 0.08 : -0.08)

  setIfNotOverridden('--orin-light-ink', formatHex(lightInk))
  setIfNotOverridden('--orin-light-ink-soft', formatHex(lightInkSoft))
  setIfNotOverridden('--orin-light-ink-hover', formatHex(lightInk))
  setIfNotOverridden('--orin-light-muted', formatHex(lightMuted))
  setIfNotOverridden('--orin-light-surface-subtle', formatHex(lightSurfaceSubtle))
  setIfNotOverridden('--orin-light-surface-pill', formatHex(lightSurfacePill))
  setIfNotOverridden('--orin-light-border-pill', formatHex(lightBorderPill))
  setIfNotOverridden('--orin-light-border-hairline', formatRgba(lightInk, 0.12))
  setIfNotOverridden('--orin-light-border-subtle', formatRgba(lightInk, 0.14))
  setIfNotOverridden('--orin-light-border-field', formatRgba(lightInk, 0.22))
  setIfNotOverridden('--orin-light-border-strong', formatRgba(lightInk, 0.28))
  setIfNotOverridden('--orin-light-hover-tint', formatRgba(lightInk, 0.05))
  setIfNotOverridden('--orin-light-accent-bg', formatHex(accentStrong))
  setIfNotOverridden('--orin-light-accent-border', formatHex(accentSoft))
  setIfNotOverridden('--orin-light-accent-ink-deep', formatHex(lightAccentDeep))
  setIfNotOverridden('--orin-light-accent-surface', formatHex(lightAccentSurface))
  setIfNotOverridden('--orin-light-accent-tint', formatRgba(finalAccent, 0.12))
  setIfNotOverridden('--orin-light-accent-tint-soft', formatRgba(finalAccent, 0.1))
  setIfNotOverridden('--orin-light-accent-tint-border', formatRgba(finalAccent, 0.34))
  setIfNotOverridden('--orin-light-accent-tint-border-soft', formatRgba(finalAccent, 0.25))
  setIfNotOverridden('--orin-light-ok-ink', formatHex(lightOkInk))
  setIfNotOverridden('--orin-light-ok-fg', formatHex(finalSuccess))
  setIfNotOverridden('--orin-light-ok-bg', formatRgba(finalSuccess, 0.12))
  setIfNotOverridden('--orin-light-ok-border', formatRgba(finalSuccess, 0.28))
  setIfNotOverridden('--orin-light-ok-border-strong', formatRgba(finalSuccess, 0.3))
  setIfNotOverridden('--orin-light-warn-ink', formatHex(lightWarnInk))
  setIfNotOverridden('--orin-light-warn-fg', formatHex(finalWarn))
  setIfNotOverridden('--orin-light-warn-folder', formatHex(shiftOklchLightness(finalWarn, 0.04)))
  setIfNotOverridden('--orin-light-warn-bg', formatHex(lightWarnBg))
  setIfNotOverridden('--orin-light-warn-bg-soft', formatRgba(finalWarn, 0.14))
  setIfNotOverridden('--orin-light-warn-border', formatHex(lightWarnBorder))
  setIfNotOverridden('--orin-light-warn-border-soft', formatRgba(finalWarn, 0.3))
  setIfNotOverridden('--orin-light-danger-ink', formatHex(lightDangerInk))
  setIfNotOverridden('--orin-light-danger-bg', formatRgba(finalDanger, 0.1))
  setIfNotOverridden('--orin-light-danger-border', formatRgba(finalDanger, 0.28))
  setIfNotOverridden('--orin-light-shadow-soft', formatRgba(darkScrimBase, 0.06))
  setIfNotOverridden('--orin-light-shadow-mid', formatRgba(darkScrimBase, 0.08))

  // 8. Triplas -rgb sempre calculadas a partir dos valores finais
  recomputeRgbTriplets(out, finalPageBg)

  return out
}
