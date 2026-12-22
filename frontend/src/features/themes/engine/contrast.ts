/**
 * Verificação e correção de contraste WCAG 2.1 para tokens e peças do tema.
 * - Texto sobre superfície: mínimo 4,5:1.
 * - Ícones, anel de foco e bordas de campo: mínimo 3:1.
 * - Gradientes são avaliados em todas as paradas; texturas são ignoradas e reportadas.
 * - `fixContrast` ajusta somente a luminosidade L em OKLCH com o mínimo deslocamento necessário.
 */
import {
  adjustLightnessForContrast,
  adjustLightnessForContrastMulti,
  blendOver,
  contrastRatio,
  formatHex,
  parseCssColor,
  relativeLuminance,
  type Rgb,
  type Rgba,
} from './color'
import { ALLOWED_COLOR_TOKENS, deriveTokens, recomputeRgbTriplets } from './deriveTokens'
import type {
  ThemeAssets,
  ThemeColor,
  ThemeFill,
  ThemePart,
  ThemePartName,
  ThemePartState,
  ThemePartStateStyle,
  ThemeVariant,
  ThemeVariantName,
} from './types'

export type ContrastCheckStatus = 'pass' | 'fail' | 'skipped'

export interface ContrastPair {
  readonly foreground: string
  readonly background: string
  readonly label: string
}

export interface ContrastIssue {
  readonly id: string
  readonly pair: ContrastPair
  readonly ratio: number
  readonly minimum: number
  readonly status: ContrastCheckStatus
  readonly suggestion?: string
  readonly reason?: string
}

export interface ContrastReport {
  readonly ok: boolean
  readonly issues: ContrastIssue[]
  readonly checks: ContrastIssue[]
}

export interface ContrastFix {
  readonly id: string
  readonly target: string
  readonly before: string
  readonly after: string
  readonly ratioBefore: number
  readonly ratioAfter: number
}

export interface FixContrastContext {
  readonly variantName: ThemeVariantName
  readonly variant: ThemeVariant
}

export interface FixContrastResult {
  readonly tokens: Record<string, string>
  readonly parts?: Partial<Record<ThemePartName, ThemePart>>
  readonly fixes: ContrastFix[]
  readonly report: ContrastReport
}

const TEXT_MIN_RATIO = 4.5
const UI_MIN_RATIO = 3
const EVALUATED_STATES: readonly ThemePartState[] = ['hover', 'active', 'focus']

function tokenToRgb(tokens: Record<string, string>, name: string, fallback: Rgb): Rgb {
  const raw = tokens[name]
  if (!raw) return fallback
  const parsed = parseCssColor(raw)
  if (!parsed) return fallback
  return parsed.a < 1 ? blendOver(parsed, fallback) : parsed
}

function resolveThemeColorRgba(
  color: ThemeColor,
  tokens: Record<string, string>,
): Rgba | null {
  if (typeof color !== 'string') return null
  if (color.startsWith('token:')) {
    const tokenName = color.slice('token:'.length)
    if (!ALLOWED_COLOR_TOKENS.has(tokenName)) return null
    const val = tokens[tokenName]
    return val ? parseCssColor(val) : null
  }
  return parseCssColor(color)
}

function resolveFillForContrast(
  fill: ThemeFill | undefined,
  tokens: Record<string, string>,
  backdrop: Rgb,
  defaultBg: Rgb,
): { kind: 'solid'; colors: Rgb[]; label: string } | { kind: 'gradient'; colors: Rgb[]; label: string } | { kind: 'texture'; label: string } {
  if (fill === undefined) {
    return { kind: 'solid', colors: [defaultBg], label: formatHex(defaultBg) }
  }
  if (typeof fill === 'string') {
    const parsed = resolveThemeColorRgba(fill, tokens)
    const resolved = parsed ? (parsed.a < 1 ? blendOver(parsed, backdrop) : parsed) : defaultBg
    return { kind: 'solid', colors: [resolved], label: formatHex(resolved) }
  }
  if (fill.type === 'texture') {
    return { kind: 'texture', label: `texture:${fill.image}` }
  }
  const stopColors: Rgb[] = []
  for (const stop of fill.stops) {
    const parsed = resolveThemeColorRgba(stop.color, tokens)
    if (parsed) {
      stopColors.push(parsed.a < 1 ? blendOver(parsed, backdrop) : parsed)
    }
  }
  if (stopColors.length === 0) {
    return { kind: 'solid', colors: [defaultBg], label: formatHex(defaultBg) }
  }
  return {
    kind: 'gradient',
    colors: stopColors,
    label: `gradient(${stopColors.map((c) => formatHex(c)).join(', ')})`,
  }
}

function roundRatio(ratio: number): number {
  return Math.round(ratio * 100) / 100
}

function evaluatePair(
  id: string,
  label: string,
  fg: Rgba,
  bgs: readonly Rgb[],
  minimum: number,
  bgLabel?: string,
): ContrastIssue {
  let worstRatio = Infinity
  let worstBg = bgs[0]
  for (const bg of bgs) {
    const r = contrastRatio(fg, bg)
    if (r < worstRatio) {
      worstRatio = r
      worstBg = bg
    }
  }
  const passed = worstRatio >= minimum
  const fgOpaque = fg.a < 1 ? blendOver(fg, worstBg) : fg
  const suggestion = passed
    ? undefined
    : formatHex(adjustLightnessForContrastMulti(fgOpaque, bgs, minimum))
  return {
    id,
    pair: {
      foreground: formatHex(fgOpaque),
      background: bgLabel ?? formatHex(worstBg),
      label,
    },
    ratio: roundRatio(worstRatio),
    minimum,
    status: passed ? 'pass' : 'fail',
    suggestion,
  }
}

export function checkContrast(
  tokens: Record<string, string>,
  parts?: Partial<Record<ThemePartName, ThemePart>>,
  _assets?: ThemeAssets,
): ContrastReport {
  const checks: ContrastIssue[] = []

  const pageBg = tokenToRgb(tokens, '--orin-page-bg', { r: 16, g: 16, b: 20 })
  const surface1 = tokenToRgb(tokens, '--orin-surface-1', pageBg)
  const surface2 = tokenToRgb(tokens, '--orin-surface-2', surface1)
  const surface3 = tokenToRgb(tokens, '--orin-surface-3', surface2)

  const textPrimary = tokenToRgb(tokens, '--orin-text-primary', { r: 244, g: 243, b: 248 })
  const textSecondary = tokenToRgb(tokens, '--orin-text-secondary', textPrimary)
  const textMuted = tokenToRgb(tokens, '--orin-text-muted', textSecondary)
  const accent = tokenToRgb(tokens, '--orin-accent', { r: 180, g: 164, b: 239 })
  const accentInk = tokenToRgb(tokens, '--orin-accent-ink', { r: 24, g: 21, b: 35 })
  const borderFocus = tokenToRgb(tokens, '--orin-border-focus', accent)
  const danger = tokenToRgb(tokens, '--orin-danger', { r: 248, g: 113, b: 113 })
  const success = tokenToRgb(tokens, '--orin-success', { r: 74, g: 222, b: 128 })
  const warn = tokenToRgb(tokens, '--orin-warn', { r: 245, g: 201, b: 123 })
  const info = tokenToRgb(tokens, '--orin-info', { r: 96, g: 165, b: 250 })

  const toRgba = (rgb: Rgb): Rgba => ({ ...rgb, a: 1 })

  // Texto / superfície (4,5:1)
  checks.push(evaluatePair('text-primary-on-page', 'Texto principal sobre fundo', toRgba(textPrimary), [pageBg], TEXT_MIN_RATIO))
  checks.push(evaluatePair('text-primary-on-surface-1', 'Texto principal sobre superfície 1', toRgba(textPrimary), [surface1], TEXT_MIN_RATIO))
  checks.push(evaluatePair('text-primary-on-surface-2', 'Texto principal sobre superfície 2', toRgba(textPrimary), [surface2], TEXT_MIN_RATIO))
  checks.push(evaluatePair('text-primary-on-surface-3', 'Texto principal sobre superfície 3', toRgba(textPrimary), [surface3], TEXT_MIN_RATIO))
  checks.push(evaluatePair('text-secondary-on-surface-1', 'Texto secundário sobre superfície 1', toRgba(textSecondary), [surface1], TEXT_MIN_RATIO))
  checks.push(evaluatePair('text-muted-on-surface-1', 'Texto suave sobre superfície 1', toRgba(textMuted), [surface1], TEXT_MIN_RATIO))
  checks.push(evaluatePair('accent-ink-on-accent', 'Texto do acento sobre acento', toRgba(accentInk), [accent], TEXT_MIN_RATIO))
  checks.push(evaluatePair('danger-on-surface-1', 'Perigo sobre superfície 1', toRgba(danger), [surface1], TEXT_MIN_RATIO))
  checks.push(evaluatePair('success-on-surface-1', 'Sucesso sobre superfície 1', toRgba(success), [surface1], TEXT_MIN_RATIO))
  checks.push(evaluatePair('warn-on-surface-1', 'Aviso sobre superfície 1', toRgba(warn), [surface1], TEXT_MIN_RATIO))
  checks.push(evaluatePair('info-on-surface-1', 'Informação sobre superfície 1', toRgba(info), [surface1], TEXT_MIN_RATIO))

  // Anel de foco e acento gráfico (3:1 sobre fundo e superfície)
  checks.push(evaluatePair('focus-ring-on-page', 'Anel de foco sobre fundo', toRgba(borderFocus), [pageBg], UI_MIN_RATIO))
  checks.push(evaluatePair('focus-ring-on-surface-1', 'Anel de foco sobre superfície 1', toRgba(borderFocus), [surface1], UI_MIN_RATIO))
  checks.push(evaluatePair('accent-on-page', 'Acento sobre fundo', toRgba(accent), [pageBg], UI_MIN_RATIO))
  checks.push(evaluatePair('accent-on-surface-1', 'Acento sobre superfície 1', toRgba(accent), [surface1], UI_MIN_RATIO))

  // Peças
  if (parts) {
    const entries = Object.entries(parts) as Array<[ThemePartName, ThemePart | undefined]>
    for (const [partName, part] of entries) {
      if (!part) continue
      const isPrimary = partName === 'button-primary'
      const defaultBg = isPrimary ? accent : partName === 'app' ? pageBg : surface1
      const defaultFg = isPrimary ? accentInk : textPrimary

      const baseFill = resolveFillForContrast(part.background, tokens, surface1, defaultBg)
      const baseFgRgba = part.color
        ? (resolveThemeColorRgba(part.color, tokens) ?? toRgba(defaultFg))
        : toRgba(defaultFg)

      if (part.background !== undefined || part.color !== undefined) {
        if (baseFill.kind === 'texture') {
          checks.push({
            id: `part.${partName}.color`,
            pair: {
              foreground: formatHex(baseFgRgba),
              background: baseFill.label,
              label: `Texto de ${partName} sobre textura`,
            },
            ratio: 0,
            minimum: TEXT_MIN_RATIO,
            status: 'skipped',
            reason: 'Fundo com textura ignorado na verificação automática de contraste',
          })
        } else {
          checks.push(
            evaluatePair(
              `part.${partName}.color`,
              `Texto de ${partName} sobre fundo`,
              baseFgRgba,
              baseFill.colors,
              TEXT_MIN_RATIO,
              baseFill.label,
            ),
          )
        }
      }

      // Borda de campo (3:1 sobre superfície)
      if (
        partName === 'field' &&
        part.border?.color &&
        part.border.width !== 0 &&
        part.border.style !== 'none'
      ) {
        const borderRgba = resolveThemeColorRgba(part.border.color, tokens)
        if (borderRgba) {
          checks.push(
            evaluatePair(
              'part.field.border',
              'Borda de campo sobre superfície 1',
              borderRgba,
              [surface1],
              UI_MIN_RATIO,
            ),
          )
        }
      }

      // Estados explícitos da peça
      if (part.states) {
        for (const state of EVALUATED_STATES) {
          const st = part.states[state]
          if (!st) continue
          if (st.background === undefined && st.color === undefined) continue
          const stFill = st.background !== undefined
            ? resolveFillForContrast(st.background, tokens, surface1, defaultBg)
            : baseFill
          const stFg = st.color !== undefined
            ? (resolveThemeColorRgba(st.color, tokens) ?? baseFgRgba)
            : baseFgRgba

          if (stFill.kind === 'texture') {
            checks.push({
              id: `part.${partName}.${state}.color`,
              pair: {
                foreground: formatHex(stFg),
                background: stFill.label,
                label: `Texto de ${partName}:${state} sobre textura`,
              },
              ratio: 0,
              minimum: TEXT_MIN_RATIO,
              status: 'skipped',
              reason: 'Fundo com textura ignorado na verificação automática de contraste',
            })
          } else {
            checks.push(
              evaluatePair(
                `part.${partName}.${state}.color`,
                `Texto de ${partName}:${state} sobre fundo`,
                stFg,
                stFill.colors,
                TEXT_MIN_RATIO,
                stFill.label,
              ),
            )
          }
        }
      }
    }
  }

  const issues = checks.filter((c) => c.status !== 'pass')
  const ok = !issues.some((c) => c.status === 'fail')
  return { ok, issues, checks }
}

function cloneParts(
  parts?: Partial<Record<ThemePartName, ThemePart>>,
): Partial<Record<ThemePartName, ThemePart>> | undefined {
  if (!parts) return undefined
  const out: Partial<Record<ThemePartName, ThemePart>> = {}
  for (const [k, part] of Object.entries(parts) as Array<[ThemePartName, ThemePart | undefined]>) {
    if (!part) continue
    const next: ThemePart = { ...part }
    if (part.border !== undefined) {
      next.border = { ...part.border }
    }
    if (part.states !== undefined) {
      const clonedStates: Partial<Record<ThemePartState, ThemePartStateStyle>> = {}
      for (const [st, style] of Object.entries(part.states) as Array<[ThemePartState, ThemePartStateStyle | undefined]>) {
        if (style !== undefined) {
          clonedStates[st] = { ...style }
        }
      }
      next.states = clonedStates
    }
    out[k] = next
  }
  return out
}

function hasOwnKey(obj: Record<string, string> | undefined, key: string): boolean {
  return Boolean(obj && Object.prototype.hasOwnProperty.call(obj, key))
}

/**
 * Corrige falhas de contraste ajustando somente a luminosidade em OKLCH com deslocamento mínimo.
 * Quando sementes ou tokens-base são corrigidos, re-deriva os tokens dependentes via `deriveTokens`
 * preservando `variant.tokens` da pessoa (sobrescrevendo apenas overrides que reprovaram no contraste).
 * Não muta os objetos de entrada.
 */
export function fixContrast(
  tokens: Record<string, string>,
  parts?: Partial<Record<ThemePartName, ThemePart>>,
  assets?: ThemeAssets,
  context?: FixContrastContext,
): FixContrastResult {
  let nextTokens: Record<string, string> = { ...tokens }
  const nextParts = cloneParts(parts)
  const fixes: ContrastFix[] = []
  const fixedTokenValues: Record<string, string> = Object.create(null) as Record<string, string>

  const pageBg = tokenToRgb(nextTokens, '--orin-page-bg', { r: 16, g: 16, b: 20 })
  const surface1 = tokenToRgb(nextTokens, '--orin-surface-1', pageBg)
  const surface2 = tokenToRgb(nextTokens, '--orin-surface-2', surface1)
  const surface3 = tokenToRgb(nextTokens, '--orin-surface-3', surface2)

  const fixTokenAgainst = (
    id: string,
    tokenName: string,
    backgrounds: readonly Rgb[],
    minimum: number,
  ): Rgb | null => {
    const current = tokenToRgb(nextTokens, tokenName, { r: 244, g: 243, b: 248 })
    let worstBefore = Infinity
    for (const bg of backgrounds) {
      const r = contrastRatio(current, bg)
      if (r < worstBefore) worstBefore = r
    }
    if (worstBefore >= minimum) return null

    const fixed = adjustLightnessForContrastMulti(current, backgrounds, minimum)
    let worstAfter = Infinity
    for (const bg of backgrounds) {
      const r = contrastRatio(fixed, bg)
      if (r < worstAfter) worstAfter = r
    }
    const beforeHex = formatHex(current)
    const afterHex = formatHex(fixed)
    if (beforeHex !== afterHex) {
      nextTokens[tokenName] = afterHex
      fixedTokenValues[tokenName] = afterHex
      fixes.push({
        id,
        target: tokenName,
        before: beforeHex,
        after: afterHex,
        ratioBefore: roundRatio(worstBefore),
        ratioAfter: roundRatio(worstAfter),
      })
      return fixed
    }
    return null
  }

  // 1. Corrige sementes/tokens-base que reprovaram no contraste
  const origTextPrimary = tokenToRgb(nextTokens, '--orin-text-primary', { r: 244, g: 243, b: 248 })
  const origAccent = tokenToRgb(nextTokens, '--orin-accent', { r: 180, g: 164, b: 239 })

  const fixedPrimaryText = fixTokenAgainst(
    'text-primary-on-surfaces',
    '--orin-text-primary',
    [pageBg, surface1, surface2, surface3],
    TEXT_MIN_RATIO,
  )
  const fixedSecondaryText = fixTokenAgainst(
    'text-secondary-on-surface-1',
    '--orin-text-secondary',
    [surface1],
    TEXT_MIN_RATIO,
  )
  const fixedMutedText = fixTokenAgainst(
    'text-muted-on-surface-1',
    '--orin-text-muted',
    [surface1],
    TEXT_MIN_RATIO,
  )
  const fixedAccent = fixTokenAgainst(
    'accent-on-surfaces',
    '--orin-accent',
    [pageBg, surface1],
    UI_MIN_RATIO,
  )
  const fixedBorderFocus = fixTokenAgainst(
    'focus-ring-on-surfaces',
    '--orin-border-focus',
    [pageBg, surface1],
    UI_MIN_RATIO,
  )
  const provisionalAccent = tokenToRgb(nextTokens, '--orin-accent', origAccent)
  const fixedAccentInk = fixTokenAgainst(
    'accent-ink-on-accent',
    '--orin-accent-ink',
    [provisionalAccent],
    TEXT_MIN_RATIO,
  )
  const fixedDanger = fixTokenAgainst('danger-on-surface-1', '--orin-danger', [surface1], TEXT_MIN_RATIO)
  const fixedSuccess = fixTokenAgainst('success-on-surface-1', '--orin-success', [surface1], TEXT_MIN_RATIO)
  const fixedWarn = fixTokenAgainst('warn-on-surface-1', '--orin-warn', [surface1], TEXT_MIN_RATIO)
  const fixedInfo = fixTokenAgainst('info-on-surface-1', '--orin-info', [surface1], TEXT_MIN_RATIO)

  const needsRederive = Boolean(
    fixedPrimaryText ||
    fixedSecondaryText ||
    fixedMutedText ||
    fixedAccent ||
    fixedBorderFocus ||
    fixedAccentInk ||
    fixedDanger ||
    fixedSuccess ||
    fixedWarn ||
    fixedInfo,
  )

  // 2. Re-deriva todos os tokens dependentes via `deriveTokens` (sem duplicar fórmulas),
  //    preservando `variant.tokens` da pessoa que não reprovaram no contraste.
  if (needsRederive) {
    const variantName: ThemeVariantName =
      context?.variantName ?? (relativeLuminance(pageBg) < 0.25 ? 'dark' : 'light')

    let basePalette: ThemeVariant['palette']
    let userOverrides: Record<string, string>
    const nonHexPreserved: Record<string, string> = Object.create(null) as Record<string, string>

    if (context?.variant) {
      basePalette = { ...context.variant.palette }
      userOverrides = context.variant.tokens ? { ...context.variant.tokens } : {}
    } else {
      basePalette = {
        background: formatHex(pageBg),
        surface: formatHex(surface1),
        text: formatHex(origTextPrimary),
        accent: formatHex(origAccent),
      }
      const baseline = deriveTokens(variantName, { palette: basePalette })
      userOverrides = {}
      for (const [k, v] of Object.entries(tokens)) {
        if (!ALLOWED_COLOR_TOKENS.has(k)) continue
        if (baseline[k] !== v) {
          if (/^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/.test(v)) {
            userOverrides[k] = v
          } else {
            nonHexPreserved[k] = v
          }
        }
      }
    }

    const nextPalette: ThemeVariant['palette'] = {
      ...basePalette,
      text:
        fixedPrimaryText && !hasOwnKey(userOverrides, '--orin-text-primary')
          ? formatHex(fixedPrimaryText)
          : basePalette.text,
      accent:
        fixedAccent && !hasOwnKey(userOverrides, '--orin-accent')
          ? formatHex(fixedAccent)
          : basePalette.accent,
    }

    const nextOverrides: Record<string, string> = { ...userOverrides }
    // Tokens corrigidos que vieram de overrides do usuário (ou semânticas/raízes fora da paleta)
    // são fixados como overrides; tokens derivados de semente (como text-secondary/muted/border-focus/accent-ink)
    // que NÃO eram overrides do usuário deixam `deriveTokens` re-derivá-los das novas sementes.
    const rootTokens = new Set([
      '--orin-text-primary',
      '--orin-accent',
      '--orin-danger',
      '--orin-success',
      '--orin-warn',
      '--orin-info',
    ])
    for (const [tok, hex] of Object.entries(fixedTokenValues)) {
      if (hasOwnKey(userOverrides, tok)) {
        nextOverrides[tok] = hex
      } else if (rootTokens.has(tok)) {
        if (tok === '--orin-text-primary' || tok === '--orin-accent') {
          // Já atualizado na semente da paleta acima
          continue
        }
        nextOverrides[tok] = hex
      }
    }

    const rederived = deriveTokens(variantName, {
      palette: nextPalette,
      tokens: Object.keys(nextOverrides).length > 0 ? nextOverrides : undefined,
    })
    for (const [k, v] of Object.entries(nonHexPreserved)) {
      if (!hasOwnKey(fixedTokenValues, k)) {
        rederived[k] = v
      }
    }
    nextTokens = rederived

    // Passe de segurança pós-rederivação: garante que nenhum token verificado por `checkContrast`
    // (ex: accent-ink sobre o novo accent, ou text-secondary/muted se o usuário fixou surface) fique abaixo do mínimo.
    const p2 = tokenToRgb(nextTokens, '--orin-page-bg', pageBg)
    const s1 = tokenToRgb(nextTokens, '--orin-surface-1', surface1)
    const s2 = tokenToRgb(nextTokens, '--orin-surface-2', surface2)
    const s3 = tokenToRgb(nextTokens, '--orin-surface-3', surface3)

    const p2Text = fixTokenAgainst('text-primary-on-surfaces', '--orin-text-primary', [p2, s1, s2, s3], TEXT_MIN_RATIO)
    if (p2Text && !hasOwnKey(userOverrides, '--orin-ui-ink')) {
      nextTokens['--orin-ui-ink'] = formatHex(p2Text)
      if (!hasOwnKey(userOverrides, '--orin-light-ink')) {
        nextTokens['--orin-light-ink'] = formatHex(p2Text)
      }
      if (!hasOwnKey(userOverrides, '--orin-light-ink-hover')) {
        nextTokens['--orin-light-ink-hover'] = formatHex(p2Text)
      }
    }
    const p2Sec = fixTokenAgainst('text-secondary-on-surface-1', '--orin-text-secondary', [s1], TEXT_MIN_RATIO)
    if (p2Sec && !hasOwnKey(userOverrides, '--orin-ui-muted')) {
      nextTokens['--orin-ui-muted'] = formatHex(p2Sec)
      if (!hasOwnKey(userOverrides, '--orin-light-muted')) {
        nextTokens['--orin-light-muted'] = formatHex(p2Sec)
      }
    }
    fixTokenAgainst('text-muted-on-surface-1', '--orin-text-muted', [s1], TEXT_MIN_RATIO)
    fixTokenAgainst('accent-on-surfaces', '--orin-accent', [p2, s1], UI_MIN_RATIO)
    fixTokenAgainst('focus-ring-on-surfaces', '--orin-border-focus', [p2, s1], UI_MIN_RATIO)
    const finalAccent2 = tokenToRgb(nextTokens, '--orin-accent', provisionalAccent)
    const p2Ink = fixTokenAgainst('accent-ink-on-accent', '--orin-accent-ink', [finalAccent2], TEXT_MIN_RATIO)
    if (p2Ink && !hasOwnKey(userOverrides, '--orin-ui-accent-ink')) {
      nextTokens['--orin-ui-accent-ink'] = formatHex(p2Ink)
    }
    const p2Danger = fixTokenAgainst('danger-on-surface-1', '--orin-danger', [s1], TEXT_MIN_RATIO)
    if (p2Danger && !hasOwnKey(userOverrides, '--orin-status-danger-fg')) {
      nextTokens['--orin-status-danger-fg'] = formatHex(p2Danger)
    }
    fixTokenAgainst('success-on-surface-1', '--orin-success', [s1], TEXT_MIN_RATIO)
    fixTokenAgainst('warn-on-surface-1', '--orin-warn', [s1], TEXT_MIN_RATIO)
    fixTokenAgainst('info-on-surface-1', '--orin-info', [s1], TEXT_MIN_RATIO)
  }

  // 3. Atualiza triplas -rgb com os valores finais
  const finalPageBg = tokenToRgb(nextTokens, '--orin-page-bg', pageBg)
  const finalSurface1 = tokenToRgb(nextTokens, '--orin-surface-1', surface1)
  recomputeRgbTriplets(nextTokens, finalPageBg)

  // 4. Corrige peças (texto e borda de campo)
  if (nextParts) {
    const finalText = tokenToRgb(nextTokens, '--orin-text-primary', { r: 244, g: 243, b: 248 })
    const finalAccent = tokenToRgb(nextTokens, '--orin-accent', { r: 180, g: 164, b: 239 })
    const finalAccentInk = tokenToRgb(nextTokens, '--orin-accent-ink', { r: 24, g: 21, b: 35 })

    for (const [partName, part] of Object.entries(nextParts) as Array<[ThemePartName, ThemePart | undefined]>) {
      if (!part) continue
      const isPrimary = partName === 'button-primary'
      const defaultBg = isPrimary ? finalAccent : partName === 'app' ? finalPageBg : finalSurface1
      const defaultFg = isPrimary ? finalAccentInk : finalText

      const baseFill = resolveFillForContrast(part.background, nextTokens, finalSurface1, defaultBg)
      const baseFgRgba: Rgba = part.color
        ? (resolveThemeColorRgba(part.color, nextTokens) ?? { ...defaultFg, a: 1 })
        : { ...defaultFg, a: 1 }

      if ((part.background !== undefined || part.color !== undefined) && baseFill.kind !== 'texture') {
        const check = evaluatePair(`part.${partName}.color`, '', baseFgRgba, baseFill.colors, TEXT_MIN_RATIO)
        if (check.status === 'fail' && check.suggestion) {
          part.color = check.suggestion
          const afterRgb = parseCssColor(check.suggestion)!
          let worstAfter = Infinity
          for (const bg of baseFill.colors) {
            const r = contrastRatio(afterRgb, bg)
            if (r < worstAfter) worstAfter = r
          }
          fixes.push({
            id: `part.${partName}.color`,
            target: `parts.${partName}.color`,
            before: check.pair.foreground,
            after: check.suggestion,
            ratioBefore: check.ratio,
            ratioAfter: roundRatio(worstAfter),
          })
        }
      }

      if (
        partName === 'field' &&
        part.border?.color &&
        part.border.width !== 0 &&
        part.border.style !== 'none'
      ) {
        const borderRgba = resolveThemeColorRgba(part.border.color, nextTokens)
        if (borderRgba) {
          const ratioBefore = contrastRatio(borderRgba, finalSurface1)
          if (ratioBefore < UI_MIN_RATIO) {
            const opaque = borderRgba.a < 1 ? blendOver(borderRgba, finalSurface1) : borderRgba
            const fixedBorder = adjustLightnessForContrast(opaque, finalSurface1, UI_MIN_RATIO)
            const afterHex = formatHex(fixedBorder)
            part.border.color = afterHex
            fixes.push({
              id: 'part.field.border',
              target: 'parts.field.border.color',
              before: formatHex(opaque),
              after: afterHex,
              ratioBefore: roundRatio(ratioBefore),
              ratioAfter: roundRatio(contrastRatio(fixedBorder, finalSurface1)),
            })
          }
        }
      }

      if (part.states) {
        const updatedBaseFg: Rgba = part.color
          ? (resolveThemeColorRgba(part.color, nextTokens) ?? { ...defaultFg, a: 1 })
          : { ...defaultFg, a: 1 }
        for (const state of EVALUATED_STATES) {
          const st = part.states[state]
          if (!st || (st.background === undefined && st.color === undefined)) continue
          const stFill = st.background !== undefined
            ? resolveFillForContrast(st.background, nextTokens, finalSurface1, defaultBg)
            : baseFill
          if (stFill.kind === 'texture') continue
          const stFg = st.color !== undefined
            ? (resolveThemeColorRgba(st.color, nextTokens) ?? updatedBaseFg)
            : updatedBaseFg
          const check = evaluatePair(`part.${partName}.${state}.color`, '', stFg, stFill.colors, TEXT_MIN_RATIO)
          if (check.status === 'fail' && check.suggestion) {
            st.color = check.suggestion
            const afterRgb = parseCssColor(check.suggestion)!
            let worstAfter = Infinity
            for (const bg of stFill.colors) {
              const r = contrastRatio(afterRgb, bg)
              if (r < worstAfter) worstAfter = r
            }
            fixes.push({
              id: `part.${partName}.${state}.color`,
              target: `parts.${partName}.states.${state}.color`,
              before: check.pair.foreground,
              after: check.suggestion,
              ratioBefore: check.ratio,
              ratioAfter: roundRatio(worstAfter),
            })
          }
        }
      }
    }
  }

  const report = checkContrast(nextTokens, nextParts, assets)
  return { tokens: nextTokens, parts: nextParts, fixes, report }
}
