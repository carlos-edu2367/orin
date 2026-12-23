import { describe, expect, it } from 'vitest'
import type { ThemeVariant } from '../../src/features/themes/engine/types'
import {
  AUTO_VEIL_MIN_RATIO,
  DEFAULT_VEIL_COLOR,
  calculateAutoVeil,
  evaluateVeilContrast,
} from '../../src/features/themes/images/veil'

const DARK_VARIANT: ThemeVariant = {
  palette: {
    background: '#101014',
    surface: '#1b1a24',
    text: '#f4f3f8',
    accent: '#a78bfa',
  },
}

const LIGHT_VARIANT: ThemeVariant = {
  palette: {
    background: '#f6f4ef',
    surface: '#ffffff',
    text: '#181622',
    accent: '#6d28d9',
  },
}

describe('calculateAutoVeil (pure WCAG 4.5:1 veil math)', () => {
  it('returns 0 veil for an all-dark image on a dark variant (already >= 4.5:1)', () => {
    const res = calculateAutoVeil({
      luma: { p5: 0.0, p95: 0.03 },
      variants: { dark: DARK_VARIANT },
    })
    expect(res.achievable).toBe(true)
    expect(res.color).toBe(DEFAULT_VEIL_COLOR)
    expect(res.strength).toBe(0)
    expect(res.minContrastAfter).toBeGreaterThanOrEqual(AUTO_VEIL_MIN_RATIO)
  })

  it('computes minimum veil for an all-light image on a dark variant and reaches >= 4.5:1', () => {
    const res = calculateAutoVeil({
      luma: { p5: 0.9, p95: 1.0 },
      variants: { dark: DARK_VARIANT },
    })
    expect(res.achievable).toBe(true)
    expect(res.strength).toBeGreaterThan(0.5)
    expect(res.strength).toBeLessThan(0.95)
    expect(res.minContrastAfter).toBeGreaterThanOrEqual(AUTO_VEIL_MIN_RATIO)

    // Minimality: 0.02 less strength must drop below 4.5:1
    const weaker = evaluateVeilContrast({
      luma: { p5: 0.9, p95: 1.0 },
      variants: { dark: DARK_VARIANT },
      veilColor: res.color,
      strength: Math.max(0, Number((res.strength - 0.02).toFixed(2))),
    })
    expect(weaker.minContrast).toBeLessThan(AUTO_VEIL_MIN_RATIO)
  })

  it('returns 0 veil for an all-light image on a light variant and computes veil for an all-dark image on a light variant', () => {
    const lightOnLight = calculateAutoVeil({
      luma: { p5: 0.88, p95: 0.99 },
      variants: { light: LIGHT_VARIANT },
    })
    expect(lightOnLight.strength).toBe(0)
    expect(lightOnLight.minContrastAfter).toBeGreaterThanOrEqual(AUTO_VEIL_MIN_RATIO)

    const darkOnLight = calculateAutoVeil({
      luma: { p5: 0.0, p95: 0.04 },
      variants: { light: LIGHT_VARIANT },
    })
    expect(darkOnLight.achievable).toBe(true)
    expect(darkOnLight.strength).toBeGreaterThan(0.45)
    expect(darkOnLight.strength).toBeLessThan(0.95)
    expect(darkOnLight.minContrastAfter).toBeGreaterThanOrEqual(AUTO_VEIL_MIN_RATIO)
  })

  it('handles high-contrast images (p5 near 0, p95 near 1) including interior text luminance', () => {
    const darkRes = calculateAutoVeil({
      luma: { p5: 0.01, p95: 0.99 },
      variants: { dark: DARK_VARIANT },
    })
    expect(darkRes.achievable).toBe(true)
    expect(darkRes.strength).toBeGreaterThan(0.5)
    expect(darkRes.minContrastAfter).toBeGreaterThanOrEqual(AUTO_VEIL_MIN_RATIO)

    const midTextVariant: ThemeVariant = {
      palette: {
        background: '#0d0d14',
        surface: '#191924',
        text: '#a6a6b8',
        accent: '#7c3aed',
      },
    }
    const midContrast = evaluateVeilContrast({
      luma: { p5: 0.01, p95: 0.99 },
      variants: { dark: midTextVariant },
      veilColor: DEFAULT_VEIL_COLOR,
      strength: 0,
    })
    expect(midContrast.minContrast).toBe(1)

    const fixedMid = calculateAutoVeil({
      luma: { p5: 0.01, p95: 0.99 },
      variants: { dark: midTextVariant },
    })
    expect(fixedMid.achievable).toBe(true)
    expect(fixedMid.minContrastAfter).toBeGreaterThanOrEqual(AUTO_VEIL_MIN_RATIO)
  })

  it('handles transparent images (opacity=0, zero-luma transparent PNG, missing luma)', () => {
    const zeroOpacity = calculateAutoVeil({
      luma: { p5: 0.95, p95: 1.0 },
      variants: { dark: DARK_VARIANT },
      imageOpacity: 0,
    })
    expect(zeroOpacity.strength).toBe(0)
    expect(zeroOpacity.minContrastAfter).toBeGreaterThanOrEqual(AUTO_VEIL_MIN_RATIO)

    const lowOpacity = calculateAutoVeil({
      luma: { p5: 0.95, p95: 1.0 },
      variants: { dark: DARK_VARIANT },
      imageOpacity: 0.2,
    })
    const fullOpacity = calculateAutoVeil({
      luma: { p5: 0.95, p95: 1.0 },
      variants: { dark: DARK_VARIANT },
      imageOpacity: 1,
    })
    expect(lowOpacity.strength).toBeLessThan(fullOpacity.strength)
    expect(lowOpacity.minContrastAfter).toBeGreaterThanOrEqual(AUTO_VEIL_MIN_RATIO)

    const transparentZeroLuma = calculateAutoVeil({
      luma: { p5: 0, p95: 0 },
      variants: { dark: DARK_VARIANT, light: LIGHT_VARIANT },
    })
    expect(transparentZeroLuma.achievable).toBe(true)
    expect(transparentZeroLuma.minContrastAfter).toBeGreaterThanOrEqual(AUTO_VEIL_MIN_RATIO)

    const missingLuma = calculateAutoVeil({
      luma: undefined,
      variants: { dark: DARK_VARIANT },
    })
    expect(missingLuma.achievable).toBe(true)
    expect(missingLuma.strength).toBeGreaterThan(0.5)
    expect(missingLuma.minContrastAfter).toBeGreaterThanOrEqual(AUTO_VEIL_MIN_RATIO)
  })

  it('satisfies BOTH dark and light variants in a dual-variant theme using token:--orin-page-bg', () => {
    const darkOnly = calculateAutoVeil({
      luma: { p5: 0.1, p95: 0.85 },
      variants: { dark: DARK_VARIANT },
    })
    const lightOnly = calculateAutoVeil({
      luma: { p5: 0.1, p95: 0.85 },
      variants: { light: LIGHT_VARIANT },
    })
    const dual = calculateAutoVeil({
      luma: { p5: 0.1, p95: 0.85 },
      variants: { dark: DARK_VARIANT, light: LIGHT_VARIANT },
    })

    expect(dual.achievable).toBe(true)
    expect(dual.color).toBe('token:--orin-page-bg')
    expect(dual.strength).toBe(Math.max(darkOnly.strength, lightOnly.strength))
    expect(dual.perVariant.dark?.contrastAfter).toBeGreaterThanOrEqual(AUTO_VEIL_MIN_RATIO)
    expect(dual.perVariant.light?.contrastAfter).toBeGreaterThanOrEqual(AUTO_VEIL_MIN_RATIO)
  })

  it('detects when a fixed hex veil cannot satisfy both variants and recommends token:--orin-page-bg', () => {
    const fixedHex = calculateAutoVeil({
      luma: { p5: 0.2, p95: 0.8 },
      variants: { dark: DARK_VARIANT, light: LIGHT_VARIANT },
      veilColor: '#000000',
    })
    expect(fixedHex.achievable).toBe(false)
    expect(fixedHex.recommendedColor).toBe('token:--orin-page-bg')
    expect(fixedHex.recommendedStrength).toBeGreaterThan(0)
    expect(fixedHex.recommendedStrength).toBeLessThanOrEqual(1)
  })
})
