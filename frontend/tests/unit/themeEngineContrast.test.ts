import { describe, expect, it } from 'vitest'
import { contrastRatio, parseCssColor, rgbToOklch } from '../../src/features/themes/engine/color'
import { checkContrast, fixContrast } from '../../src/features/themes/engine/contrast'
import { deriveTokens } from '../../src/features/themes/engine/deriveTokens'
import type { ThemeAssets, ThemePart, ThemePartName } from '../../src/features/themes/engine/types'

const SHA_TEX = 'a'.repeat(64)
const ASSETS: ThemeAssets = {
  [SHA_TEX]: { name: `${SHA_TEX}.webp`, kind: 'image', bytes: 1024, width: 64, height: 64 },
}

describe('theme engine — contrast', () => {
  it('passes built-in dark and light palettes', () => {
    const dark = deriveTokens('dark', {
      palette: { background: '#101014', surface: '#141419', text: '#f4f3f8', accent: '#b4a4ef' },
    })
    const light = deriveTokens('light', {
      palette: { background: '#f2f0ec', surface: '#faf9f6', text: '#14121c', accent: '#6d28d9' },
    })

    const darkReport = checkContrast(dark)
    const lightReport = checkContrast(light)
    expect(darkReport.ok, JSON.stringify(darkReport.issues)).toBe(true)
    expect(lightReport.ok, JSON.stringify(lightReport.issues)).toBe(true)
  })

  it('detects low-contrast text, focus ring, and field border and fixes only lightness minimally', () => {
    const badTokens = deriveTokens('dark', {
      palette: { background: '#141419', surface: '#181820', text: '#343448', accent: '#2c2255' },
    })
    const parts: Partial<Record<ThemePartName, ThemePart>> = {
      field: {
        background: '#1a1a22',
        color: '#3a3a4a',
        border: { color: '#262632', width: 1, style: 'solid' },
      },
    }

    const report = checkContrast(badTokens, parts)
    expect(report.ok).toBe(false)
    expect(report.issues.some((i) => i.id === 'text-primary-on-surface-1' && i.minimum === 4.5)).toBe(true)
    expect(report.issues.some((i) => i.id === 'focus-ring-on-surface-1' && i.minimum === 3)).toBe(true)
    expect(report.issues.some((i) => i.id === 'part.field.color' && i.minimum === 4.5)).toBe(true)
    expect(report.issues.some((i) => i.id === 'part.field.border' && i.minimum === 3)).toBe(true)
    for (const issue of report.issues) {
      if (issue.status === 'fail') {
        expect(issue.suggestion).toMatch(/^#[0-9a-f]{6}$/)
      }
    }

    const originalAccentHue = rgbToOklch(parseCssColor(badTokens['--orin-accent'])!).h
    const fixed = fixContrast(badTokens, parts)

    expect(contrastRatio(fixed.tokens['--orin-text-primary'], fixed.tokens['--orin-surface-1'])).toBeGreaterThanOrEqual(4.5)
    expect(contrastRatio(fixed.tokens['--orin-border-focus'], fixed.tokens['--orin-surface-1'])).toBeGreaterThanOrEqual(3)
    expect(contrastRatio(fixed.tokens['--orin-border-focus'], fixed.tokens['--orin-page-bg'])).toBeGreaterThanOrEqual(3)
    expect(contrastRatio(fixed.tokens['--orin-accent'], fixed.tokens['--orin-surface-1'])).toBeGreaterThanOrEqual(3)
    expect(contrastRatio(fixed.tokens['--orin-accent'], fixed.tokens['--orin-page-bg'])).toBeGreaterThanOrEqual(3)

    // Hue preserved when adjusting lightness
    const fixedAccentHue = rgbToOklch(parseCssColor(fixed.tokens['--orin-accent'])!).h
    expect(Math.abs(fixedAccentHue - originalAccentHue)).toBeLessThan(5)

    // Re-checking fixed tokens + parts passes
    const after = checkContrast(fixed.tokens, fixed.parts)
    expect(after.ok, JSON.stringify(after.issues)).toBe(true)
    expect(fixed.fixes.length).toBeGreaterThan(0)
  })

  it('evaluates gradient parts across all stops and skips textures with a reported notice', () => {
    const tokens = deriveTokens('dark', {
      palette: { background: '#101014', surface: '#141419', text: '#f4f3f8', accent: '#b4a4ef' },
    })
    const parts: Partial<Record<ThemePartName, ThemePart>> = {
      button: {
        background: {
          type: 'gradient',
          kind: 'linear',
          angle: 90,
          stops: [
            { color: '#111118', at: 0 },
            { color: '#d8d8e8', at: 100 },
          ],
        },
        color: '#f4f3f8',
      },
      card: {
        background: {
          type: 'texture',
          image: `asset:${SHA_TEX}`,
          color: '#1a1a22',
        },
        color: '#f4f3f8',
      },
    }

    const report = checkContrast(tokens, parts, ASSETS)
    const gradIssue = report.issues.find((i) => i.id === 'part.button.color')
    expect(gradIssue).toBeDefined()
    expect(gradIssue?.status).toBe('fail')
    expect(gradIssue?.ratio).toBeLessThan(2)

    const texNotice = report.issues.find((i) => i.id === 'part.card.color')
    expect(texNotice).toBeDefined()
    expect(texNotice?.status).toBe('skipped')
    expect(texNotice?.reason).toBeTruthy()
  })

  it('I1: re-derives dependent tokens when contrast fixes text or accent, without overwriting passing user tokens', () => {
    const variant = {
      palette: {
        background: '#faf9f6',
        surface: '#ffffff',
        text: '#bbbbbb',
        accent: '#f0e6ff',
      },
      tokens: {
        // Passing user override must be preserved untouched
        '--orin-accent-soft': '#5b21b6',
        // Failing user override must be fixed
        '--orin-danger': '#ffd0d0',
      },
    }
    const rawTokens = deriveTokens('light', variant)
    const fixed = fixContrast(rawTokens, undefined, undefined, { variantName: 'light', variant })

    expect(fixed.report.ok, JSON.stringify(fixed.report.issues)).toBe(true)

    // Dependent tokens for primary text must reflect the fixed text, NOT the stale #bbbbbb
    const fixedText = fixed.tokens['--orin-text-primary']
    expect(fixedText).not.toBe('#bbbbbb')
    expect(fixed.tokens['--orin-light-ink']).toBe(fixedText)
    expect(fixed.tokens['--orin-light-ink-hover']).toBe(fixedText)
    expect(contrastRatio(fixed.tokens['--orin-light-ink'], '#ffffff')).toBeGreaterThanOrEqual(4.5)
    expect(fixed.tokens['--orin-mono-readable']).not.toBe(rawTokens['--orin-mono-readable'])
    expect(fixed.tokens['--orin-alpha-1']).not.toBe(rawTokens['--orin-alpha-1'])
    expect(fixed.tokens['--orin-text-disabled']).not.toBe(rawTokens['--orin-text-disabled'])

    // Dependent tokens for accent must reflect the fixed accent, NOT the pastel #f0e6ff
    const fixedAccent = fixed.tokens['--orin-accent']
    expect(fixedAccent).not.toBe('#f0e6ff')
    expect(contrastRatio(fixedAccent, '#ffffff')).toBeGreaterThanOrEqual(3)
    expect(fixed.tokens['--orin-accent-hover']).not.toBe(rawTokens['--orin-accent-hover'])
    expect(fixed.tokens['--orin-accent-strong']).not.toBe(rawTokens['--orin-accent-strong'])
    expect(fixed.tokens['--orin-ui-friend-accent']).toBe(fixedAccent)
    expect(fixed.tokens['--orin-light-accent-bg']).not.toBe(rawTokens['--orin-light-accent-bg'])
    expect(fixed.tokens['--orin-light-accent-tint']).not.toBe(rawTokens['--orin-light-accent-tint'])

    // Passing user override in variant.tokens is NEVER overwritten by re-derivation
    expect(fixed.tokens['--orin-accent-soft']).toBe('#5b21b6')

    // Failing user override in variant.tokens IS fixed and its dependents follow
    expect(fixed.tokens['--orin-danger']).not.toBe('#ffd0d0')
    expect(contrastRatio(fixed.tokens['--orin-danger'], '#ffffff')).toBeGreaterThanOrEqual(4.5)
    expect(fixed.tokens['--orin-status-danger-fg']).toBe(fixed.tokens['--orin-danger'])
  })

  it('I1 property test: 200 seeded palettes (100 dark + 100 light) always pass checkContrast after fixContrast', () => {
    // Deterministic Mulberry32 PRNG
    let seed = 0x517cc1b7
    const nextRand = () => {
      seed = (seed + 0x6d2b79f5) | 0
      let t = Math.imul(seed ^ (seed >>> 15), 1 | seed)
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296
    }
    const randHex = (minL: number, maxL: number): string => {
      // Pick random RGB biased into a realistic luminance band or arbitrary full gamut
      const base = minL + nextRand() * (maxL - minL)
      const jitter = () => Math.max(0, Math.min(255, Math.round((base + (nextRand() - 0.5) * 0.35) * 255)))
      const r = jitter()
      const g = jitter()
      const b = jitter()
      return `#${r.toString(16).padStart(2, '0')}${g.toString(16).padStart(2, '0')}${b.toString(16).padStart(2, '0')}`
    }

    const failures: string[] = []
    for (let i = 0; i < 200; i += 1) {
      const variantName = i < 100 ? 'dark' : 'light'
      // Mix normal, pastel, low-contrast, saturated, and mid-tone palettes
      const isDark = variantName === 'dark'
      const background = isDark ? randHex(0.02, 0.25) : randHex(0.75, 0.98)
      const surface = isDark ? randHex(0.04, 0.30) : randHex(0.78, 1.0)
      const text = randHex(0.0, 1.0)
      const accent = randHex(0.0, 1.0)
      const variant = { palette: { background, surface, text, accent } }

      const raw = deriveTokens(variantName, variant)
      const fixed = fixContrast(raw, undefined, undefined, { variantName, variant })
      const report = checkContrast(fixed.tokens)
      if (!report.ok) {
        failures.push(`#${i} (${variantName} ${JSON.stringify(variant.palette)}): ${report.issues.map((x) => `${x.id}=${x.ratio}`).join(', ')}`)
      }
    }
    expect(failures).toEqual([])
  })
})
