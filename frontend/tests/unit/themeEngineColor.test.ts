import { describe, expect, it } from 'vitest'
import {
  adjustLightnessForContrast,
  blendOver,
  contrastRatio,
  formatHex,
  formatRgba,
  formatRgbTriplet,
  isValidHex,
  isValidOpaqueHex,
  mixOklab,
  oklabDistance,
  oklabToOklch,
  oklabToRgb,
  oklchToOklab,
  oklchToRgb,
  parseHex,
  relativeLuminance,
  rgbToOklab,
  rgbToOklch,
} from '../../src/features/themes/engine/color'

describe('theme engine — color', () => {
  it('parses and formats #rgb, #rrggbb and #rrggbbaa strictly', () => {
    expect(isValidHex('#abc')).toBe(true)
    expect(isValidHex('#a1b2c3')).toBe(true)
    expect(isValidHex('#a1b2c380')).toBe(true)
    expect(isValidHex('#a1b2c3\n')).toBe(false)
    expect(isValidHex(' #fff')).toBe(false)
    expect(isValidHex('red;}body{display:none')).toBe(false)
    expect(isValidOpaqueHex('#a1b2c3')).toBe(true)
    expect(isValidOpaqueHex('#a1b2c380')).toBe(false)

    expect(parseHex('#0f8')).toEqual({ r: 0, g: 255, b: 136, a: 1 })
    expect(parseHex('#101014')).toEqual({ r: 16, g: 16, b: 20, a: 1 })
    const semi = parseHex('#b4a4ef80')
    expect(semi.r).toBe(180)
    expect(semi.g).toBe(164)
    expect(semi.b).toBe(239)
    expect(semi.a).toBeCloseTo(128 / 255, 5)

    expect(formatHex({ r: 180, g: 164, b: 239, a: 1 })).toBe('#b4a4ef')
    expect(formatHex({ r: 180, g: 164, b: 239, a: 128 / 255 }, true)).toBe('#b4a4ef80')
    expect(formatRgbTriplet({ r: 180, g: 164, b: 239 })).toBe('180 164 239')
    expect(formatRgba({ r: 180, g: 164, b: 239 }, 0.14)).toBe('rgba(180, 164, 239, 0.14)')
    expect(() => parseHex('#12345')).toThrow()
    expect(() => parseHex('rgb(1,2,3)')).toThrow()
  })

  it('round-trips sRGB <-> OKLab <-> OKLCH accurately', () => {
    const samples = ['#000000', '#ffffff', '#101014', '#b4a4ef', '#6d28d9', '#4ade80', '#f87171', '#f5c97b', '#60a5fa']
    for (const hex of samples) {
      const rgb = parseHex(hex)
      const lab = rgbToOklab(rgb)
      const backFromLab = oklabToRgb(lab)
      expect(Math.abs(backFromLab.r - rgb.r)).toBeLessThanOrEqual(1)
      expect(Math.abs(backFromLab.g - rgb.g)).toBeLessThanOrEqual(1)
      expect(Math.abs(backFromLab.b - rgb.b)).toBeLessThanOrEqual(1)

      const lch = oklabToOklch(lab)
      const backLab = oklchToOklab(lch)
      expect(backLab.L).toBeCloseTo(lab.L, 6)
      expect(backLab.a).toBeCloseTo(lab.a, 6)
      expect(backLab.b).toBeCloseTo(lab.b, 6)

      const backFromLch = oklchToRgb(rgbToOklch(rgb))
      expect(Math.abs(backFromLch.r - rgb.r)).toBeLessThanOrEqual(1)
      expect(Math.abs(backFromLch.g - rgb.g)).toBeLessThanOrEqual(1)
      expect(Math.abs(backFromLch.b - rgb.b)).toBeLessThanOrEqual(1)
    }
  })

  it('reduces OKLCH chroma into sRGB gamut while preserving lightness and hue', () => {
    const outOfGamut = { L: 0.72, C: 0.45, h: 145 }
    const mapped = oklchToRgb(outOfGamut)
    expect(mapped.r).toBeGreaterThanOrEqual(0)
    expect(mapped.r).toBeLessThanOrEqual(255)
    expect(mapped.g).toBeGreaterThanOrEqual(0)
    expect(mapped.g).toBeLessThanOrEqual(255)
    expect(mapped.b).toBeGreaterThanOrEqual(0)
    expect(mapped.b).toBeLessThanOrEqual(255)

    const mappedLch = rgbToOklch(mapped)
    expect(Math.abs(mappedLch.L - outOfGamut.L)).toBeLessThan(0.02)
    expect(mappedLch.C).toBeLessThan(outOfGamut.C)
    expect(Math.abs(mappedLch.h - outOfGamut.h)).toBeLessThan(3)
  })

  it('computes WCAG relative luminance, alpha compositing and contrast ratio', () => {
    expect(relativeLuminance({ r: 0, g: 0, b: 0 })).toBeCloseTo(0, 6)
    expect(relativeLuminance({ r: 255, g: 255, b: 255 })).toBeCloseTo(1, 6)
    expect(contrastRatio('#ffffff', '#000000')).toBeCloseTo(21, 2)
    expect(contrastRatio('#101014', '#101014')).toBeCloseTo(1, 5)

    // Semi-transparent white over black composites to mid-gray
    const blended = blendOver({ r: 255, g: 255, b: 255, a: 0.5 }, { r: 0, g: 0, b: 0 })
    expect(blended.r).toBe(128)
    expect(blended.g).toBe(128)
    expect(blended.b).toBe(128)

    const semiRatio = contrastRatio('#ffffff80', '#000000')
    expect(semiRatio).toBeGreaterThan(4.5)
    expect(semiRatio).toBeLessThan(7)
  })

  it('adjusts only lightness with minimal shift to reach WCAG target', () => {
    const bg = parseHex('#141419')
    const lowContrast = parseHex('#4a4660')
    expect(contrastRatio(lowContrast, bg)).toBeLessThan(4.5)

    const fixed = adjustLightnessForContrast(lowContrast, bg, 4.5)
    expect(contrastRatio(fixed, bg)).toBeGreaterThanOrEqual(4.5)
    // Should not overshoot excessively (minimal shift)
    expect(contrastRatio(fixed, bg)).toBeLessThan(5.2)

    const beforeLch = rgbToOklch(lowContrast)
    const afterLch = rgbToOklch(fixed)
    expect(Math.abs(afterLch.h - beforeLch.h)).toBeLessThan(5)
    expect(oklabDistance(lowContrast, fixed)).toBeGreaterThan(0)

    // Mix stays between endpoints
    const mid = mixOklab(parseHex('#101014'), parseHex('#f4f3f8'), 0.5)
    expect(rgbToOklab(mid).L).toBeGreaterThan(0.45)
    expect(rgbToOklab(mid).L).toBeLessThan(0.65)
  })
})
