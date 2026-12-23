import { describe, expect, it } from 'vitest'
import { BUBBLE_SHAPES, compileBubbles } from '../../src/features/themes/engine/bubbles'
import { compileTheme } from '../../src/features/themes/engine/compileTheme'
import { ThemeCompileError } from '../../src/features/themes/engine/errors'
import type { ThemeBubbleShape, ThemeDocument } from '../../src/features/themes/engine/types'

const ALL_SHAPES: readonly ThemeBubbleShape[] = ['rounded', 'square', 'cut', 'manga', 'pixel']

function makeTheme(bubble?: ThemeDocument['shape']): ThemeDocument {
  return {
    schemaVersion: 1,
    name: 'Bubbles test',
    variants: {
      dark: {
        palette: {
          background: '#141419',
          surface: '#1d1d26',
          text: '#f4f3f8',
          accent: '#b4a4ef',
        },
      },
    },
    ...(bubble ? { shape: bubble } : {}),
  }
}

describe('compileBubbles', () => {
  it('exposes exactly the five supported bubble shapes', () => {
    expect([...BUBBLE_SHAPES].sort()).toEqual([...ALL_SHAPES].sort())
  })

  it('returns empty attributes when bubble config is omitted', () => {
    expect(compileBubbles(undefined)).toEqual({ attributes: {} })
  })

  it.each(ALL_SHAPES)('compiles shape "%s" without tail, with tail=true, and with tail=false', (shape) => {
    expect(compileBubbles({ shape })).toEqual({
      attributes: { 'data-bubble-shape': shape },
    })
    expect(compileBubbles({ shape, tail: true })).toEqual({
      attributes: { 'data-bubble-shape': shape, 'data-bubble-tail': 'true' },
    })
    expect(compileBubbles({ shape, tail: false })).toEqual({
      attributes: { 'data-bubble-shape': shape, 'data-bubble-tail': 'false' },
    })
  })

  it('rejects invalid shapes, unknown keys, non-boolean tails, and non-objects', () => {
    expect(() => compileBubbles({ shape: 'cloud' as ThemeBubbleShape })).toThrow(ThemeCompileError)
    expect(() => compileBubbles({} as { shape: ThemeBubbleShape })).toThrow(ThemeCompileError)
    expect(() =>
      compileBubbles({ shape: 'manga', tail: 'yes' as unknown as boolean }),
    ).toThrow(ThemeCompileError)
    expect(() =>
      compileBubbles({ shape: 'cut', extra: true } as unknown as { shape: ThemeBubbleShape }),
    ).toThrow(ThemeCompileError)
    expect(() => compileBubbles(null as unknown as { shape: ThemeBubbleShape })).toThrow(ThemeCompileError)
    expect(() => compileBubbles([] as unknown as { shape: ThemeBubbleShape })).toThrow(ThemeCompileError)

    const protoPayload = JSON.parse('{"shape":"cut","__proto__":{"polluted":true}}')
    expect(() => compileBubbles(protoPayload)).toThrow(ThemeCompileError)
  })

  it('integrates with compileTheme to emit bubble attributes only when configured', () => {
    const opts = { id: 'thm_b', assets: {}, assetUrl: (n: string) => n, fixContrast: true }

    const plain = compileTheme(makeTheme(), 'dark', 'chat', opts)
    expect(plain.attributes['data-bubble-shape']).toBeUndefined()
    expect(plain.attributes['data-bubble-tail']).toBeUndefined()

    const shaped = compileTheme(makeTheme({ bubble: { shape: 'pixel', tail: true } }), 'dark', 'chat', opts)
    expect(shaped.attributes['data-bubble-shape']).toBe('pixel')
    expect(shaped.attributes['data-bubble-tail']).toBe('true')
  })
})
