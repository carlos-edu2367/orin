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
})
