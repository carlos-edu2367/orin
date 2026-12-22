import { describe, expect, it } from 'vitest'
import tokensContract from '../../src/features/themes/contract/tokens.json'
import { contrastRatio, oklabDistance, parseCssColor, parseHex } from '../../src/features/themes/engine/color'
import { deriveTokens } from '../../src/features/themes/engine/deriveTokens'

const DARK_SEEDS = {
  background: '#101014',
  surface: '#141419',
  text: '#f4f3f8',
  accent: '#b4a4ef',
}

const LIGHT_SEEDS = {
  background: '#f2f0ec',
  surface: '#faf9f6',
  text: '#14121c',
  accent: '#6d28d9',
}

describe('theme engine — deriveTokens', () => {
  it('emits every color and rgb token in tokens.json and never QR tokens', () => {
    const dark = deriveTokens('dark', { palette: DARK_SEEDS })
    const light = deriveTokens('light', { palette: LIGHT_SEEDS })

    const expectedKeys = [...tokensContract.color, ...Object.keys(tokensContract.rgb)].sort()
    expect(Object.keys(dark).sort()).toEqual(expectedKeys)
    expect(Object.keys(light).sort()).toEqual(expectedKeys)

    for (const key of Object.keys(dark)) {
      expect(key).not.toMatch(/^--orin-qr-/)
    }
    for (const rgbKey of Object.keys(tokensContract.rgb)) {
      expect(dark[rgbKey]).toMatch(/^\d{1,3} \d{1,3} \d{1,3}$/)
      expect(light[rgbKey]).toMatch(/^\d{1,3} \d{1,3} \d{1,3}$/)
    }
  })

  it('stays close in OKLab to built-in dark and light themes when given their seeds', () => {
    const dark = deriveTokens('dark', { palette: DARK_SEEDS })
    const darkRefs: Record<string, string> = {
      '--orin-page-bg': '#101014',
      '--orin-surface-0': '#101014',
      '--orin-surface-1': '#141419',
      '--orin-surface-2': '#1a1a21',
      '--orin-surface-3': '#1e1e26',
      '--orin-bg-primary': '#141419',
      '--orin-bg-secondary': '#101014',
      '--orin-bg-elevated': '#1a1a21',
      '--orin-text-primary': '#f4f3f8',
      '--orin-text-secondary': '#9a98a6',
      '--orin-text-muted': '#9d9baa',
      '--orin-accent': '#b4a4ef',
      '--orin-accent-strong': '#9f8ce8',
      '--orin-accent-hover': '#c4b7f7',
      '--orin-accent-soft': '#ddd5fa',
      '--orin-accent-ink': '#181523',
    }
    for (const [token, expectedHex] of Object.entries(darkRefs)) {
      const actual = parseCssColor(dark[token])
      expect(actual, `${token} should parse`).not.toBeNull()
      const dist = oklabDistance(actual!, parseHex(expectedHex))
      expect(dist, `${token}: got ${dark[token]} vs ${expectedHex} (dist=${dist.toFixed(4)})`).toBeLessThan(0.06)
    }

    const light = deriveTokens('light', { palette: LIGHT_SEEDS })
    const lightRefs: Record<string, string> = {
      '--orin-page-bg': '#f2f0ec',
      '--orin-surface-0': '#f2f0ec',
      '--orin-surface-1': '#faf9f6',
      '--orin-surface-2': '#ffffff',
      '--orin-surface-3': '#ffffff',
      '--orin-bg-primary': '#f6f5f2',
      '--orin-bg-secondary': '#ffffff',
      '--orin-bg-elevated': '#efede8',
      '--orin-text-primary': '#14121c',
      '--orin-text-secondary': '#4a4656',
      '--orin-text-muted': '#6e6a7c',
      '--orin-accent': '#6d28d9',
      '--orin-accent-strong': '#5b21b6',
      '--orin-accent-hover': '#5b21b6',
      '--orin-accent-ink': '#ffffff',
    }
    for (const [token, expectedHex] of Object.entries(lightRefs)) {
      const actual = parseCssColor(light[token])
      expect(actual, `${token} should parse`).not.toBeNull()
      const dist = oklabDistance(actual!, parseHex(expectedHex))
      expect(dist, `${token}: got ${light[token]} vs ${expectedHex} (dist=${dist.toFixed(4)})`).toBeLessThan(0.06)
    }
  })

  it('applies token overrides and derives -rgb, --orin-tint-accent-*, and --orin-status-danger-* from final values', () => {
    const derived = deriveTokens('dark', {
      palette: DARK_SEEDS,
      tokens: {
        '--orin-accent': '#00e5ff',
        '--orin-danger': '#ff3355',
        '--orin-text-primary': '#eefaff',
      },
    })

    expect(derived['--orin-accent']).toBe('#00e5ff')
    expect(derived['--orin-accent-rgb']).toBe('0 229 255')
    expect(derived['--orin-danger']).toBe('#ff3355')
    expect(derived['--orin-danger-rgb']).toBe('255 51 85')
    expect(derived['--orin-text-rgb']).toBe('238 250 255')

    // --orin-tint-accent-* follows final --orin-accent
    expect(derived['--orin-tint-accent-12']).toContain('0, 229, 255')
    expect(derived['--orin-tint-accent-45']).toContain('0, 229, 255')

    // --orin-status-danger-* follows final --orin-danger
    expect(derived['--orin-status-danger-bg-rgb']).toContain('255 51 85')
    expect(derived['--orin-status-danger-border-rgb']).toContain('255 51 85')
    expect(derived['--orin-status-danger-bg']).toContain('255, 51, 85')
  })

  it('keeps semantic colors readable across dark and light backgrounds', () => {
    const dark = deriveTokens('dark', {
      palette: { background: '#180c24', surface: '#221233', text: '#f6efff', accent: '#ff77cc' },
    })
    const light = deriveTokens('light', {
      palette: { background: '#f5eadb', surface: '#fcf6ec', text: '#241a10', accent: '#b84214' },
    })

    for (const tokens of [dark, light]) {
      const surface = tokens['--orin-surface-1']
      for (const semantic of ['--orin-success', '--orin-warn', '--orin-danger', '--orin-info']) {
        expect(contrastRatio(tokens[semantic], surface), `${semantic} on ${surface}`).toBeGreaterThanOrEqual(4.5)
      }
    }
  })

  it('derives --orin-light-* coherently with the theme palette', () => {
    const light = deriveTokens('light', {
      palette: { background: '#f7eee2', surface: '#fffaf2', text: '#2b1b12', accent: '#c2410c' },
    })
    expect(light['--orin-light-accent-tint']).toContain('194, 65, 12')
    const lightInk = parseCssColor(light['--orin-light-ink'])!
    expect(oklabDistance(lightInk, parseHex('#2b1b12'))).toBeLessThan(0.08)
  })
})
