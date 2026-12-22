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
  formatRgba,
  formatRgbSlash,
  parseCssColor,
  shiftOklchLightness,
  type Rgb,
  type Rgba,
} from './color'
import { ALLOWED_COLOR_TOKENS, recomputeRgbTriplets } from './deriveTokens'
import type {
  ThemeAssets,
  ThemeColor,
  ThemeFill,
  ThemePart,
  ThemePartName,
  ThemePartState,
  ThemePartStateStyle,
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

function updateAccentDependents(tokens: Record<string, string>, newAccent: Rgb): void {
  const hex = formatHex(newAccent)
  for (const pct of [12, 14, 18, 20, 22, 28, 30, 35, 45] as const) {
    tokens[`--orin-tint-accent-${pct}`] = formatRgba(newAccent, pct / 100)
  }
  tokens['--orin-accent-bg'] = formatRgba(newAccent, 0.12)
  tokens['--orin-accent-border'] = formatRgba(newAccent, 0.4)
  tokens['--orin-accent-dim'] = formatRgba(newAccent, 0.86)
  tokens['--orin-surface-selected'] = formatRgba(newAccent, 0.14)
  tokens['--orin-orb-core'] = hex
}

function updateDangerDependents(tokens: Record<string, string>, newDanger: Rgb): void {
  const hex = formatHex(newDanger)
  const soft = shiftOklchLightness(newDanger, 0.06, 0.85)
  const coral = shiftOklchLightness(newDanger, 0.07, 0.9)
  const peach = shiftOklchLightness(newDanger, 0.12, 0.72)
  tokens['--orin-danger-bg'] = formatRgba(newDanger, 0.14)
  tokens['--orin-danger-border'] = formatRgba(newDanger, 0.38)
  tokens['--orin-status-danger-fg'] = hex
  tokens['--orin-status-danger-fg-soft'] = formatHex(soft)
  tokens['--orin-status-danger-fg-coral'] = formatHex(coral)
  tokens['--orin-status-danger-fg-peach'] = formatHex(peach)
  tokens['--orin-status-danger-bg'] = formatRgba(newDanger, 0.14)
  tokens['--orin-status-danger-bg-soft'] = formatRgba(newDanger, 0.12)
  tokens['--orin-status-danger-bg-rgb'] = formatRgbSlash(newDanger, 0.12)
  tokens['--orin-status-danger-border'] = formatRgba(newDanger, 0.35)
  tokens['--orin-status-danger-border-rgb'] = formatRgbSlash(newDanger, 0.5)
  tokens['--orin-status-danger-border-coral'] = formatRgba(coral, 0.5)
  tokens['--orin-status-danger-border-coral-soft'] = formatRgba(coral, 0.3)
  tokens['--orin-status-danger-border-coral-mid'] = formatRgba(coral, 0.23)
  tokens['--orin-status-danger-bg-coral'] = formatRgba(coral, 0.045)
}

/**
 * Corrige falhas de contraste ajustando somente a luminosidade em OKLCH com deslocamento mínimo.
 * Não muta os objetos de entrada.
 */
export function fixContrast(
  tokens: Record<string, string>,
  parts?: Partial<Record<ThemePartName, ThemePart>>,
  assets?: ThemeAssets,
): FixContrastResult {
  const nextTokens: Record<string, string> = { ...tokens }
  const nextParts = cloneParts(parts)
  const fixes: ContrastFix[] = []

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

  // 1. Texto sobre todas as superfícies
  const fixedPrimaryText = fixTokenAgainst(
    'text-primary-on-surfaces',
    '--orin-text-primary',
    [pageBg, surface1, surface2, surface3],
    TEXT_MIN_RATIO,
  )
  if (fixedPrimaryText) {
    nextTokens['--orin-ui-ink'] = formatHex(fixedPrimaryText)
  }
  const fixedSecondaryText = fixTokenAgainst(
    'text-secondary-on-surface-1',
    '--orin-text-secondary',
    [surface1],
    TEXT_MIN_RATIO,
  )
  if (fixedSecondaryText) {
    nextTokens['--orin-ui-muted'] = formatHex(fixedSecondaryText)
  }
  fixTokenAgainst('text-muted-on-surface-1', '--orin-text-muted', [surface1], TEXT_MIN_RATIO)

  // 2. Acento e anel de foco (3:1 sobre fundo e superfície 1)
  const oldAccent = nextTokens['--orin-accent']
  const fixedAccent = fixTokenAgainst('accent-on-surfaces', '--orin-accent', [pageBg, surface1], UI_MIN_RATIO)
  if (fixedAccent) {
    updateAccentDependents(nextTokens, fixedAccent)
    if (nextTokens['--orin-border-focus'] === oldAccent) {
      nextTokens['--orin-border-focus'] = formatHex(fixedAccent)
    }
  }
  fixTokenAgainst('focus-ring-on-surfaces', '--orin-border-focus', [pageBg, surface1], UI_MIN_RATIO)

  // 3. Texto do acento sobre acento final (4,5:1)
  const finalAccent = tokenToRgb(nextTokens, '--orin-accent', { r: 180, g: 164, b: 239 })
  const fixedAccentInk = fixTokenAgainst('accent-ink-on-accent', '--orin-accent-ink', [finalAccent], TEXT_MIN_RATIO)
  if (fixedAccentInk) {
    nextTokens['--orin-ui-accent-ink'] = formatHex(fixedAccentInk)
  }

  // 4. Semânticas sobre superfície 1 (4,5:1)
  const fixedDanger = fixTokenAgainst('danger-on-surface-1', '--orin-danger', [surface1], TEXT_MIN_RATIO)
  if (fixedDanger) {
    updateDangerDependents(nextTokens, fixedDanger)
  }
  fixTokenAgainst('success-on-surface-1', '--orin-success', [surface1], TEXT_MIN_RATIO)
  fixTokenAgainst('warn-on-surface-1', '--orin-warn', [surface1], TEXT_MIN_RATIO)
  fixTokenAgainst('info-on-surface-1', '--orin-info', [surface1], TEXT_MIN_RATIO)

  // 5. Atualiza triplas -rgb com os valores finais
  recomputeRgbTriplets(nextTokens, pageBg)

  // 6. Corrige peças (texto e borda de campo)
  if (nextParts) {
    const finalText = tokenToRgb(nextTokens, '--orin-text-primary', { r: 244, g: 243, b: 248 })
    const finalAccentInk = tokenToRgb(nextTokens, '--orin-accent-ink', { r: 24, g: 21, b: 35 })

    for (const [partName, part] of Object.entries(nextParts) as Array<[ThemePartName, ThemePart | undefined]>) {
      if (!part) continue
      const isPrimary = partName === 'button-primary'
      const defaultBg = isPrimary ? finalAccent : partName === 'app' ? pageBg : surface1
      const defaultFg = isPrimary ? finalAccentInk : finalText

      const baseFill = resolveFillForContrast(part.background, nextTokens, surface1, defaultBg)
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
          const ratioBefore = contrastRatio(borderRgba, surface1)
          if (ratioBefore < UI_MIN_RATIO) {
            const opaque = borderRgba.a < 1 ? blendOver(borderRgba, surface1) : borderRgba
            const fixedBorder = adjustLightnessForContrast(opaque, surface1, UI_MIN_RATIO)
            const afterHex = formatHex(fixedBorder)
            part.border.color = afterHex
            fixes.push({
              id: 'part.field.border',
              target: 'parts.field.border.color',
              before: formatHex(opaque),
              after: afterHex,
              ratioBefore: roundRatio(ratioBefore),
              ratioAfter: roundRatio(contrastRatio(fixedBorder, surface1)),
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
            ? resolveFillForContrast(st.background, nextTokens, surface1, defaultBg)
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
