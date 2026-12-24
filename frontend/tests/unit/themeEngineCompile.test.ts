import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import tokensContract from '../../src/features/themes/contract/tokens.json'
import {
  checkContrast,
  compileTheme,
  contrastRatio,
  parseCssColor,
  resolveVariant,
  rgbToOklch,
  ThemeCompileError,
} from '../../src/features/themes/engine'
import { extractShellGeometryCss } from '../../src/features/themes/engine/layout'
import type { CompileThemeOptions } from '../../src/features/themes/engine'
import type { ThemeAssets, ThemeDocument } from '../../src/features/themes/engine/types'

const SHA_IMG = '1'.repeat(64)
const SHA_FRAME = '2'.repeat(64)
const SHA_FONT_UI = '3'.repeat(64)
const SHA_FONT_CODE = '4'.repeat(64)

const ASSETS: ThemeAssets = {
  [SHA_IMG]: { name: `${SHA_IMG}.webp`, kind: 'image', bytes: 2048, width: 1024, height: 1024 },
  [SHA_FRAME]: { name: `${SHA_FRAME}.png`, kind: 'image', bytes: 1024, width: 64, height: 64 },
  [SHA_FONT_UI]: { name: `${SHA_FONT_UI}.woff2`, kind: 'font', bytes: 12000 },
  [SHA_FONT_CODE]: { name: `${SHA_FONT_CODE}.woff2`, kind: 'font', bytes: 12000 },
}

const OPTIONS: CompileThemeOptions = {
  id: 'theme-test-01',
  assets: ASSETS,
  assetUrl: (name) => `/v1/themes/theme-test-01/assets/${name}`,
  fixContrast: false,
}

function makeBaseTheme(): ThemeDocument {
  return {
    schemaVersion: 1,
    name: 'Neon Test',
    variants: {
      dark: {
        palette: {
          background: '#0d0d14',
          surface: '#141420',
          text: '#f2f2fa',
          accent: '#8b5cf6',
        },
      },
      light: {
        palette: {
          background: '#f4f2ee',
          surface: '#ffffff',
          text: '#16141f',
          accent: '#6d28d9',
        },
      },
    },
  }
}

function collectCssVarReaders(srcRoot: string): Set<string> {
  const readers = new Set<string>()
  const walk = (dir: string) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name)
      if (entry.isDirectory()) {
        walk(full)
      } else if (entry.name.endsWith('.css')) {
        const text = fs.readFileSync(full, 'utf8')
        // Count every var(--name) read, including inside custom property declarations (--x: var(--y))
        for (const m of text.matchAll(/var\(\s*(--[a-z0-9-]+)/g)) {
          readers.add(m[1])
        }
      }
    }
  }
  walk(srcRoot)
  return readers
}

function extractEmittedVars(css: string): Map<string, string> {
  const vars = new Map<string, string>()
  const match = css.match(/html\[data-custom-theme\]\[data-custom-theme\]\[data-custom-theme\]\s*\{([\s\S]*)\}\s*$/)
  if (!match) return vars
  for (const line of match[1].split('\n')) {
    const trimmed = line.trim()
    if (!trimmed) continue
    const idx = trimmed.indexOf(':')
    if (idx <= 0) continue
    const name = trimmed.slice(0, idx).trim()
    const value = trimmed.slice(idx + 1).replace(/;\s*$/, '').trim()
    vars.set(name, value)
  }
  return vars
}

describe('theme engine — resolveVariant', () => {
  it('resolves dark, light, system, and single-variant themes', () => {
    const dual = makeBaseTheme()
    expect(resolveVariant(dual, 'dark', false)).toBe('dark')
    expect(resolveVariant(dual, 'light', true)).toBe('light')
    expect(resolveVariant(dual, 'system', true)).toBe('dark')
    expect(resolveVariant(dual, 'system', false)).toBe('light')

    const darkOnly: ThemeDocument = { ...dual, variants: { dark: dual.variants.dark } }
    expect(resolveVariant(darkOnly, 'light', false)).toBe('dark')
    expect(resolveVariant(darkOnly, 'system', false)).toBe('dark')

    const lightOnly: ThemeDocument = { ...dual, variants: { light: dual.variants.light } }
    expect(resolveVariant(lightOnly, 'dark', true)).toBe('light')
    expect(resolveVariant(lightOnly, 'system', true)).toBe('light')

    const empty: ThemeDocument = { ...dual, variants: {} }
    expect(() => resolveVariant(empty, 'dark', true)).toThrow(ThemeCompileError)
  })
})

describe('theme engine — compileTheme', () => {
  it('emits only @font-face plus a single triple-attribute html variable block and valid attributes', () => {
    const theme: ThemeDocument = {
      ...makeBaseTheme(),
      typography: {
        ui: {
          stack: 'rounded',
          faces: [{ asset: `asset:${SHA_FONT_UI}`, weight: [400, 700], style: 'normal' }],
        },
        code: {
          stack: 'mono',
          faces: [{ asset: `asset:${SHA_FONT_CODE}` }],
        },
      },
      shape: {
        radius: 1.5,
        borderWidth: 2,
        glass: 0,
        bubble: { shape: 'manga', tail: true },
      },
    }

    const compiled = compileTheme(theme, 'dark', 'chat', OPTIONS)
    expect(compiled.colorScheme).toBe('dark')
    expect(compiled.attributes).toEqual({
      'data-custom-theme': 'theme-test-01',
      'data-theme-scope': 'chat',
      'data-bubble-shape': 'manga',
      'data-bubble-tail': 'true',
    })
    expect('data-theme-states' in compiled.attributes).toBe(false)

    // Only @font-face blocks, the protected surfaces block and one triple-attribute html block
    const withoutFonts = compiled.css.replace(/@font-face\s*\{[^}]*\}\s*/g, '')
    expect(withoutFonts.trim()).toMatch(
      /^(?:\[data-custom-theme\] \[data-orin-protected\]\[data-orin-protected\]\[data-theme\] \{[^{}]*\}\s*)?html\[data-custom-theme\]\[data-custom-theme\]\[data-custom-theme\]\s*\{[^{}]*\}$/,
    )
    expect(compiled.css).toContain('font-display: swap;')
    expect(compiled.css).toMatch(/font-family:\s*'orin-theme-[0-9a-f]{8}'/)

    const vars = extractEmittedVars(compiled.css)
    // Every declaration inside both blocks is a CSS custom property
    const blockBodies = [...withoutFonts.matchAll(/\{([^{}]*)\}/g)].map((match) => match[1])
    expect(blockBodies).toHaveLength(2)
    for (const declaration of blockBodies.flatMap((body) => body.split(';'))) {
      const t = declaration.trim()
      if (!t) continue
      expect(t.startsWith('--')).toBe(true)
    }

    // Typography emitted with generated family + fallback stack
    expect(vars.get('--orin-font-sans')).toMatch(/^'orin-theme-[0-9a-f]{8}',/)
    expect(vars.get('--orin-font-mono')).toMatch(/^'orin-theme-[0-9a-f]{8}',/)
    expect(vars.get('--mono')).toBe(vars.get('--orin-font-mono'))

    // Radius scaling (pill intact when > 0)
    expect(vars.get('--orin-r-8')).toBe('12px')
    expect(vars.get('--radius')).toBe('24px')
    expect(vars.get('--radius-sm')).toBe('15px')
    expect(vars.get('--orin-r-pill')).toBe('999px')
    expect(vars.get('--orin-border-w')).toBe('2px')

    // Glass = 0 makes glass surfaces opaque
    expect(vars.get('--orin-glass-blur-sm')).toBe('0px')
    expect(vars.get('--orin-glass-blur-md')).toBe('0px')
    expect(vars.get('--orin-glass-blur-lg')).toBe('0px')
    expect(vars.get('--orin-glass-fill-elevated')).toContain('/ 1)')

    // Pill becomes 0 when radius multiplier is 0
    const zeroRadius = compileTheme({ ...makeBaseTheme(), shape: { radius: 0 } }, 'dark', 'general', OPTIONS)
    const zeroVars = extractEmittedVars(zeroRadius.css)
    expect(zeroVars.get('--orin-r-pill')).toBe('0px')
    expect(zeroVars.get('--orin-radius-pill')).toBe('0px')
    expect(zeroVars.get('--radius')).toBe('0px')
  })

  it('handles part inheritance, hover derivation, field focus rules, -rest, borders and frames', () => {
    const theme: ThemeDocument = {
      ...makeBaseTheme(),
      parts: {
        button: {
          background: '#222238',
          color: '#f2f2fa',
          radius: 8,
          border: { color: '#4c4c7a' },
          shadow: [{ x: 0, y: 2, blur: 6, color: '#00000080' }],
        },
        'button-primary': {
          // Does not define background/color/radius/border: inherits radius/border/shadow from button, NOT bg/color
        },
        card: {
          background: '#1c1c2c',
          border: { width: 0 },
        },
        'tool-card': {
          background: {
            type: 'gradient',
            kind: 'linear',
            angle: 135,
            stops: [
              { color: '#181828', at: 0 },
              { color: '#24243a', at: 100 },
            ],
          },
        },
        field: {
          background: '#12121e',
          color: '#f2f2fa',
          border: { style: 'none' },
          states: {
            focus: { background: '#18182a', color: '#ffffff' },
          },
        },
        modal: {
          frame: { image: `asset:${SHA_FRAME}`, slice: [8, 8, 8, 8], width: 6, repeat: 'round' },
        },
      },
    }

    const compiled = compileTheme(theme, 'dark', 'general', OPTIONS)
    const vars = extractEmittedVars(compiled.css)

    // Button solid background derives discrete hover (~0.04 L shift) and propagates to active/disabled
    expect(vars.get('--orin-part-button-bg')).toBe('#222238')
    expect(vars.get('--orin-part-button-bg-hover')).toBeDefined()
    expect(vars.get('--orin-part-button-bg-hover')).not.toBe('#222238')
    expect(vars.get('--orin-part-button-bg-active')).toBe(vars.get('--orin-part-button-bg-hover'))
    expect(vars.get('--orin-part-button-bg-disabled')).toBe('#222238')

    // Partial border completed with width & style
    expect(vars.get('--orin-part-button-border-color')).toBe('#4c4c7a')
    expect(vars.get('--orin-part-button-border-width')).toBe('1px')
    expect(vars.get('--orin-part-button-border-style')).toBe('solid')

    // button-primary inherits radius, border, shadow from button, but NOT bg/color
    expect(vars.get('--orin-part-button-primary-radius')).toBe('8px')
    expect(vars.get('--orin-part-button-primary-border-color')).toBe('#4c4c7a')
    expect(vars.has('--orin-part-button-primary-bg')).toBe(false)
    expect(vars.has('--orin-part-button-primary-color')).toBe(false)

    // card and tool-card emit -rest; gradient tool-card hover = base
    expect(vars.get('--orin-part-card-bg-rest')).toBe('#1c1c2c')
    expect(vars.get('--orin-part-tool-card-bg-rest')).toBe(vars.get('--orin-part-tool-card-bg'))
    expect(vars.get('--orin-part-tool-card-bg-hover')).toBe(vars.get('--orin-part-tool-card-bg'))

    // card and field with border 0 / none emit warnings and clamp to 1px solid transparent
    expect(vars.get('--orin-part-card-border-width')).toBe('1px')
    expect(vars.get('--orin-part-card-border-style')).toBe('solid')
    expect(vars.get('--orin-part-card-border-color')).toBe('transparent')
    expect(vars.get('--orin-part-field-border-width')).toBe('1px')
    expect(vars.get('--orin-part-field-border-style')).toBe('solid')
    expect(vars.get('--orin-part-field-border-color')).toBe('transparent')
    expect(compiled.warnings.some((w) => w.code === 'border_hidden')).toBe(true)

    // field focus emits ONLY bg and color (never border-color or shadow)
    expect(vars.get('--orin-part-field-bg-focus')).toBe('#18182a')
    expect(vars.get('--orin-part-field-color-focus')).toBe('#ffffff')
    expect(vars.has('--orin-part-field-border-color-focus')).toBe(false)
    expect(vars.has('--orin-part-field-shadow-focus')).toBe(false)

    // Frame emits full border-image shorthand and required border-width + border-style
    expect(vars.get('--orin-part-modal-frame')).toBe(
      `url("/v1/themes/theme-test-01/assets/${SHA_FRAME}.png") 8 8 8 8 / 6px round`,
    )
    expect(vars.get('--orin-part-modal-border-width')).toBe('6px')
    expect(vars.get('--orin-part-modal-border-style')).toBe('solid')

    // Unconfigured part is not emitted
    expect(vars.has('--orin-part-sidebar-bg')).toBe(false)
  })

  it('emits every tokens.json token and zero variables without a CSS reader (excluding wave 3 image vars)', () => {
    const theme: ThemeDocument = {
      ...makeBaseTheme(),
      typography: { ui: { stack: 'orin' }, code: { stack: 'mono' } },
      shape: { radius: 1, borderWidth: 1, glass: 1 },
      parts: {
        app: { background: '#0d0d14', color: '#f2f2fa' },
        sidebar: { background: '#10101a', color: '#f2f2fa', radius: 4, border: { color: '#2a2a40' }, shadow: [{ x: 0, y: 2, blur: 4, color: '#00000040' }], frame: { image: `asset:${SHA_FRAME}`, slice: [4, 4, 4, 4], width: 4 } },
        header: { background: '#10101a', color: '#f2f2fa', radius: 4, border: { color: '#2a2a40' }, shadow: [{ x: 0, y: 2, blur: 4, color: '#00000040' }], frame: { image: `asset:${SHA_FRAME}`, slice: [4, 4, 4, 4], width: 4 } },
        composer: { background: '#161624', color: '#f2f2fa', radius: 12, border: { color: '#2a2a40' }, shadow: [{ x: 0, y: 2, blur: 4, color: '#00000040' }], frame: { image: `asset:${SHA_FRAME}`, slice: [4, 4, 4, 4], width: 4 } },
        button: { background: '#1e1e30', color: '#f2f2fa', radius: 8, border: { color: '#333350' }, shadow: [{ x: 0, y: 2, blur: 4, color: '#00000040' }], frame: { image: `asset:${SHA_FRAME}`, slice: [4, 4, 4, 4], width: 4 } },
        'button-primary': { background: 'token:--orin-accent', color: 'token:--orin-accent-ink', radius: 8, border: { color: 'token:--orin-accent-border' }, shadow: [{ x: 0, y: 2, blur: 4, color: '#00000040' }], frame: { image: `asset:${SHA_FRAME}`, slice: [4, 4, 4, 4], width: 4 } },
        'icon-button': { background: '#1e1e30', color: '#f2f2fa', radius: 8, border: { color: '#333350' }, shadow: [{ x: 0, y: 2, blur: 4, color: '#00000040' }], frame: { image: `asset:${SHA_FRAME}`, slice: [4, 4, 4, 4], width: 4 } },
        tab: { background: '#1e1e30', color: '#f2f2fa', radius: 8, border: { color: '#333350' }, shadow: [{ x: 0, y: 2, blur: 4, color: '#00000040' }], frame: { image: `asset:${SHA_FRAME}`, slice: [4, 4, 4, 4], width: 4 } },
        chip: { background: '#1e1e30', color: '#f2f2fa', radius: 8, border: { color: '#333350' }, shadow: [{ x: 0, y: 2, blur: 4, color: '#00000040' }], frame: { image: `asset:${SHA_FRAME}`, slice: [4, 4, 4, 4], width: 4 } },
        badge: { background: '#1e1e30', color: '#f2f2fa', radius: 8, border: { color: '#333350' }, shadow: [{ x: 0, y: 2, blur: 4, color: '#00000040' }] },
        card: { background: '#181828', color: '#f2f2fa', radius: 12, border: { color: '#333350' }, shadow: [{ x: 0, y: 2, blur: 4, color: '#00000040' }], frame: { image: `asset:${SHA_FRAME}`, slice: [4, 4, 4, 4], width: 4 } },
        field: { background: '#12121e', color: '#f2f2fa', radius: 8, border: { color: '#333350' }, shadow: [{ x: 0, y: 2, blur: 4, color: '#00000040' }] },
        modal: { background: '#181828', color: '#f2f2fa', radius: 16, border: { color: '#333350' }, shadow: [{ x: 0, y: 2, blur: 4, color: '#00000040' }], frame: { image: `asset:${SHA_FRAME}`, slice: [4, 4, 4, 4], width: 4 } },
        popover: { background: '#181828', color: '#f2f2fa', radius: 12, border: { color: '#333350' }, shadow: [{ x: 0, y: 2, blur: 4, color: '#00000040' }], frame: { image: `asset:${SHA_FRAME}`, slice: [4, 4, 4, 4], width: 4 } },
        'bubble-user': { background: '#262040', color: '#f2f2fa', radius: 16, border: { color: '#333350' }, shadow: [{ x: 0, y: 2, blur: 4, color: '#00000040' }], frame: { image: `asset:${SHA_FRAME}`, slice: [4, 4, 4, 4], width: 4 } },
        'bubble-assistant': { background: '#181828', color: '#f2f2fa', radius: 16, border: { color: '#333350' }, shadow: [{ x: 0, y: 2, blur: 4, color: '#00000040' }], frame: { image: `asset:${SHA_FRAME}`, slice: [4, 4, 4, 4], width: 4 } },
        'code-block': { background: '#101018', color: '#f2f2fa', radius: 8, border: { color: '#333350' }, shadow: [{ x: 0, y: 2, blur: 4, color: '#00000040' }], frame: { image: `asset:${SHA_FRAME}`, slice: [4, 4, 4, 4], width: 4 } },
        'tool-card': { background: '#181828', color: '#f2f2fa', radius: 10, border: { color: '#333350' }, shadow: [{ x: 0, y: 2, blur: 4, color: '#00000040' }], frame: { image: `asset:${SHA_FRAME}`, slice: [4, 4, 4, 4], width: 4 } },
      },
    }

    const compiled = compileTheme(theme, 'dark', 'general', OPTIONS)
    const emitted = extractEmittedVars(compiled.css)
    const srcRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../src')
    const readers = collectCssVarReaders(srcRoot)
    const contractTokens = new Set([...tokensContract.color, ...Object.keys(tokensContract.rgb)])

    // Every token from tokens.json must be emitted
    for (const token of contractTokens) {
      expect(emitted.has(token), `missing tokens.json token ${token}`).toBe(true)
    }

    // No emitted variable outside tokens.json may lack a CSS reader
    const orphanVars: string[] = []
    for (const name of emitted.keys()) {
      if (contractTokens.has(name)) continue
      if (!readers.has(name)) orphanVars.push(name)
    }
    expect(orphanVars).toEqual([])
  })

  it('emits image variables using pre-blurred files and never CSS filter', () => {
    const theme: ThemeDocument = {
      ...makeBaseTheme(),
      images: {
        'app-background': {
          image: `asset:${SHA_IMG}`,
          fit: 'cover',
          position: { x: 25, y: 75 },
          repeat: 'no-repeat',
          opacity: 0.4,
          blur: 16,
          veil: { color: 'token:--orin-page-bg', strength: 0.65 },
        },
        'sticker-bottom-right': {
          image: `asset:${SHA_IMG}`,
          opacity: 0.9,
          maxSize: 220,
        },
      },
    }

    const compiled = compileTheme(theme, 'dark', 'general', OPTIONS)
    const vars = extractEmittedVars(compiled.css)
    expect(vars.get('--orin-image-app-background')).toBe(
      `url("/v1/themes/theme-test-01/assets/${SHA_IMG}.blur16.webp")`,
    )
    expect(vars.get('--orin-image-app-background-size')).toBe('cover')
    expect(vars.get('--orin-image-app-background-position')).toBe('25% 75%')
    expect(vars.get('--orin-image-app-background-repeat')).toBe('no-repeat')
    expect(vars.get('--orin-image-app-background-opacity')).toBe('0.4')
    expect(vars.get('--orin-image-app-background-veil')).toBe('rgba(13, 13, 20, 0.65)')
    expect(vars.get('--orin-image-sticker-bottom-right-max')).toBe('220px')
    expect(compiled.css).not.toContain('filter:')
  })

  it('resolves opaque chrome colors and 16-color terminal palette', () => {
    const compiled = compileTheme(makeBaseTheme(), 'dark', 'code', OPTIONS)
    expect(compiled.chrome.background).toMatch(/^#[0-9a-f]{6}$/)
    expect(compiled.chrome.symbol).toMatch(/^#[0-9a-f]{6}$/)
    expect(compiled.terminal.background).toMatch(/^#[0-9a-f]{6}$/)
    expect(compiled.terminal.foreground).toMatch(/^#[0-9a-f]{6}$/)
    expect(compiled.terminal.cursor).toMatch(/^#[0-9a-f]{6}$/)
    expect(compiled.terminal.ansi).toHaveLength(16)
    for (const c of compiled.terminal.ansi) {
      expect(c).toMatch(/^#[0-9a-f]{6}$/)
    }
  })

  it('rejects hostile inputs with ThemeCompileError', () => {
    const base = makeBaseTheme()
    const hostileCases: Array<() => unknown> = [
      () =>
        compileTheme(
          {
            ...base,
            variants: { dark: { palette: { ...base.variants.dark!.palette, accent: 'red;}body{display:none' } } },
          },
          'dark',
          'general',
          OPTIONS,
        ),
      () =>
        compileTheme(
          {
            ...base,
            parts: { button: { background: '</style><script>alert(1)</script>' } },
          },
          'dark',
          'general',
          OPTIONS,
        ),
      () =>
        compileTheme(
          {
            ...base,
            parts: { button: { background: 'url(https://evil.example/x.png)' } },
          },
          'dark',
          'general',
          OPTIONS,
        ),
      () =>
        compileTheme(
          {
            ...base,
            shape: { radius: Number.NaN },
          },
          'dark',
          'general',
          OPTIONS,
        ),
      () => {
        const tokensWithProto = JSON.parse('{"__proto__":"#ffffff"}') as Record<string, string>
        return compileTheme(
          {
            ...base,
            variants: { dark: { palette: base.variants.dark!.palette, tokens: tokensWithProto } },
          },
          'dark',
          'general',
          OPTIONS,
        )
      },
      () =>
        compileTheme(
          {
            ...base,
            variants: { dark: { palette: base.variants.dark!.palette, tokens: { '--orin-qr-bg': '#000000' } } },
          },
          'dark',
          'general',
          OPTIONS,
        ),
      () =>
        compileTheme(
          {
            ...base,
            images: { 'app-background': { image: `asset:${'f'.repeat(64)}` } },
          },
          'dark',
          'general',
          OPTIONS,
        ),
      () =>
        compileTheme(base, 'dark', 'general', {
          ...OPTIONS,
          id: 'bad"</style>',
        }),
    ]

    for (const run of hostileCases) {
      expect(run).toThrow(ThemeCompileError)
    }

    // field.states.focus forbids borderColor and shadow ($defs.focusState)
    expect(() =>
      compileTheme(
        {
          ...base,
          parts: { field: { states: { focus: { borderColor: '#ff0000' } } } },
        },
        'dark',
        'general',
        OPTIONS,
      ),
    ).toThrow(ThemeCompileError)

    // Unsafe URL returned by assetUrl is rejected
    expect(() =>
      compileTheme(
        {
          ...base,
          images: { 'app-background': { image: `asset:${SHA_IMG}` } },
        },
        'dark',
        'general',
        { ...OPTIONS, assetUrl: () => 'https://x.test/a");body{display:none}' },
      ),
    ).toThrow(ThemeCompileError)

    // Non-finite numbers (Infinity) throw; finite out-of-range numbers clamp
    expect(() =>
      compileTheme({ ...base, shape: { borderWidth: Number.POSITIVE_INFINITY } }, 'dark', 'general', OPTIONS),
    ).toThrow(ThemeCompileError)

    const clamped = compileTheme(
      {
        ...base,
        shape: { radius: 9, borderWidth: 12, glass: 5 },
        parts: {
          button: {
            radius: 200,
            shadow: [{ x: 24, y: 24, blur: 24, spread: 24, color: '#000000' }],
          },
        },
      },
      'dark',
      'general',
      OPTIONS,
    )
    const clampedVars = extractEmittedVars(clamped.css)
    expect(clampedVars.get('--orin-r-8')).toBe('16px')
    expect(clampedVars.get('--orin-border-w')).toBe('4px')
    expect(clampedVars.get('--orin-part-button-radius')).toBe('64px')
    expect(clamped.warnings.some((w) => w.code === 'shadow_clamped')).toBe(true)
  })

  it('supports button-primary state-only overrides, partial borders, light hover shift, and custom terminal', () => {
    const base = makeBaseTheme()
    const customAnsi = Array.from({ length: 16 }, (_, i) => `#${(i * 15).toString(16).padStart(2, '0')}88cc`)
    const compiled = compileTheme(
      {
        ...base,
        parts: {
          button: { background: '#e8e4dc', border: { width: 2 } },
          'button-primary': {
            states: { hover: { background: '#4c1d95' } },
          },
          tab: { border: { style: 'dashed' } },
          chip: { border: { width: 0 } },
        },
        layout: { sidebar: { side: 'right', style: 'floating', initial: 'open' }, density: 'compact' },
        terminal: {
          background: 'token:--orin-surface-0',
          foreground: '#14121c',
          cursor: 'token:--orin-accent',
          ansi: customAnsi,
        },
      },
      'light',
      'code',
      OPTIONS,
    )

    const vars = extractEmittedVars(compiled.css)
    // Light theme solid button derives darker hover away from light background
    expect(vars.get('--orin-part-button-bg')).toBe('#e8e4dc')
    expect(vars.get('--orin-part-button-bg-hover')).not.toBe('#e8e4dc')
    expect(vars.get('--orin-part-button-border-width')).toBe('2px')
    expect(vars.get('--orin-part-button-border-style')).toBe('solid')
    expect(vars.get('--orin-part-button-border-color')).toBeDefined()

    // button-primary with only hover background falls back to --orin-accent for base/disabled
    expect(vars.get('--orin-part-button-primary-bg')).toBe('#6d28d9')
    expect(vars.get('--orin-part-button-primary-bg-hover')).toBe('#4c1d95')
    expect(vars.get('--orin-part-button-primary-bg-active')).toBe('#4c1d95')
    expect(vars.get('--orin-part-button-primary-bg-disabled')).toBe('#6d28d9')

    // tab partial border completed; chip border 0 kept as 1px solid transparent
    expect(vars.get('--orin-part-tab-border-style')).toBe('dashed')
    expect(vars.get('--orin-part-tab-border-width')).toBe('1px')
    expect(vars.get('--orin-part-chip-border-width')).toBe('1px')
    expect(vars.get('--orin-part-chip-border-style')).toBe('solid')
    expect(vars.get('--orin-part-chip-border-color')).toBe('transparent')

    // Custom terminal resolved
    expect(compiled.terminal.background).toBe('#f4f2ee')
    expect(compiled.terminal.foreground).toBe('#14121c')
    expect(compiled.terminal.cursor).toBe('#6d28d9')
    expect(compiled.terminal.ansi).toEqual(customAnsi)
  })

  it('is deterministic, stays under 64 KB, and compiles a full theme in under 20 ms median', () => {
    const fullTheme: ThemeDocument = {
      ...makeBaseTheme(),
      typography: {
        ui: { stack: 'rounded', faces: [{ asset: `asset:${SHA_FONT_UI}`, weight: [400, 700] }] },
        code: { stack: 'mono', faces: [{ asset: `asset:${SHA_FONT_CODE}` }] },
      },
      shape: { radius: 1.2, borderWidth: 1.5, glass: 0.8, bubble: { shape: 'pixel', tail: false } },
      parts: {
        app: { background: '#0d0d14', color: '#f2f2fa' },
        sidebar: { background: '#11111d', color: '#f2f2fa', radius: 6, border: { color: '#2c2c44', width: 1, style: 'solid' } },
        header: { background: '#11111d', color: '#f2f2fa', border: { color: '#2c2c44', width: 1, style: 'solid' } },
        composer: { background: '#181828', color: '#f2f2fa', radius: 14, border: { color: '#383858', width: 1, style: 'solid' } },
        button: { background: '#202036', color: '#f2f2fa', radius: 8, border: { color: '#383858', width: 1, style: 'solid' }, shadow: [{ x: 0, y: 2, blur: 6, color: '#00000066' }] },
        'button-primary': { background: 'token:--orin-accent', color: 'token:--orin-accent-ink', radius: 8 },
        'icon-button': { background: '#202036', color: '#f2f2fa', radius: 8 },
        tab: { background: '#1c1c30', color: '#d0d0e8', radius: 8 },
        chip: { background: '#1c1c30', color: '#d0d0e8', radius: 16 },
        badge: { background: '#262640', color: '#f2f2fa', radius: 8 },
        card: { background: '#161626', color: '#f2f2fa', radius: 12, border: { color: '#30304d', width: 1, style: 'solid' } },
        field: { background: '#10101c', color: '#f2f2fa', radius: 8, border: { color: '#45456c', width: 1, style: 'solid' } },
        modal: { background: '#161626', color: '#f2f2fa', radius: 16, frame: { image: `asset:${SHA_FRAME}`, slice: [8, 8, 8, 8], width: 6 } },
        popover: { background: '#18182a', color: '#f2f2fa', radius: 12 },
        'bubble-user': { background: '#29204a', color: '#f4f3f8', radius: 16 },
        'bubble-assistant': { background: '#181828', color: '#f4f3f8', radius: 16 },
        'code-block': { background: '#0e0e18', color: '#e6e6f6', radius: 10 },
        'tool-card': { background: '#18182a', color: '#f2f2fa', radius: 10 },
      },
      images: {
        'app-background': { image: `asset:${SHA_IMG}`, fit: 'cover', blur: 12, veil: { color: '#0d0d14', strength: 0.7 } },
        'sticker-top-right': { image: `asset:${SHA_IMG}`, opacity: 0.85, maxSize: 180 },
      },
    }

    const a = compileTheme(fullTheme, 'dark', 'chat', { ...OPTIONS, fixContrast: true })
    const b = compileTheme(fullTheme, 'dark', 'chat', { ...OPTIONS, fixContrast: true })
    expect(a).toEqual(b)

    const bytes = new TextEncoder().encode(a.css).byteLength
    expect(bytes).toBeLessThanOrEqual(65536)

    // Warmup + measure 15 runs
    for (let i = 0; i < 3; i += 1) compileTheme(fullTheme, 'dark', 'chat', { ...OPTIONS, fixContrast: true })
    const times: number[] = []
    for (let i = 0; i < 15; i += 1) {
      const start = performance.now()
      compileTheme(fullTheme, 'dark', 'chat', { ...OPTIONS, fixContrast: true })
      times.push(performance.now() - start)
    }
    times.sort((x, y) => x - y)
    const median = times[Math.floor(times.length / 2)]
    expect(median).toBeLessThan(20)
  })

  it('preserves text contrast >= 4.5 on automatically derived part hover backgrounds', () => {
    const base = makeBaseTheme()
    // Dark theme where button bg is just barely at ~4.55:1 contrast with text:
    // standard lighter shift (+0.04 L) would push contrast below 4.5:1!
    const theme: ThemeDocument = {
      ...base,
      parts: {
        button: {
          background: '#6e6e78',
          color: '#ffffff',
        },
        card: {
          background: '#6e6e78',
          color: '#ffffff',
        },
      },
    }
    const compiled = compileTheme(theme, 'dark', 'general', { ...OPTIONS, fixContrast: true })
    const vars = extractEmittedVars(compiled.css)
    const btnBgHover = vars.get('--orin-part-button-bg-hover')!
    const btnColorHover = vars.get('--orin-part-button-color-hover')!
    expect(btnBgHover).toBeDefined()
    expect(btnBgHover).not.toBe('#6e6e78')
    expect(contrastRatio(btnColorHover, btnBgHover)).toBeGreaterThanOrEqual(4.5)
  })

  it('emits --orin-mascot-accent-{soft,default,strong} only on light variant with pastel accent hue', () => {
    const theme: ThemeDocument = {
      ...makeBaseTheme(),
      variants: {
        dark: {
          palette: { background: '#0d0d14', surface: '#141420', text: '#f2f2fa', accent: '#f472b6' },
        },
        light: {
          palette: { background: '#fdf5f8', surface: '#ffffff', text: '#24131c', accent: '#db2777' },
        },
      },
    }
    const darkCompiled = compileTheme(theme, 'dark', 'general', { ...OPTIONS, fixContrast: true })
    const darkVars = extractEmittedVars(darkCompiled.css)
    expect(darkVars.has('--orin-mascot-accent-soft')).toBe(false)
    expect(darkVars.has('--orin-mascot-accent')).toBe(false)
    expect(darkVars.has('--orin-mascot-accent-strong')).toBe(false)

    const lightCompiled = compileTheme(theme, 'light', 'general', { ...OPTIONS, fixContrast: true })
    const lightVars = extractEmittedVars(lightCompiled.css)
    const soft = lightVars.get('--orin-mascot-accent-soft')
    const mid = lightVars.get('--orin-mascot-accent')
    const strong = lightVars.get('--orin-mascot-accent-strong')
    expect(soft).toMatch(/^#[0-9a-f]{6}$/)
    expect(mid).toMatch(/^#[0-9a-f]{6}$/)
    expect(strong).toMatch(/^#[0-9a-f]{6}$/)
    // Pastel lightness ordering: soft > mid > strong
    const lSoft = rgbToOklch(parseCssColor(soft!)!).L
    const lMid = rgbToOklch(parseCssColor(mid!)!).L
    const lStrong = rgbToOklch(parseCssColor(strong!)!).L
    expect(lSoft).toBeGreaterThan(0.85)
    expect(lMid).toBeGreaterThan(0.68)
    expect(lMid).toBeLessThan(lSoft)
    expect(lStrong).toBeGreaterThan(0.52)
    expect(lStrong).toBeLessThan(lMid)
  })
})

describe('protected surface tokens', () => {
  const PROTECTED_RE = /\[data-custom-theme\] \[data-orin-protected\]\[data-orin-protected\]\[data-theme\] \{([^}]*)\}/
  const protectedVars = (css: string): Record<string, string> => {
    const body = PROTECTED_RE.exec(css)?.[1]
    if (!body) return {}
    return Object.fromEntries(
      body.split(';').filter(Boolean).map((decl) => [decl.slice(0, decl.indexOf(':')), decl.slice(decl.indexOf(':') + 1)]),
    )
  }

  it('follows the palette and ignores token overrides that would hide the text', () => {
    const base = makeBaseTheme()
    const palette = { background: '#1b1512', surface: '#261e1a', text: '#f4eadc', accent: '#e59a58' }
    const hostile = compileTheme(
      { ...base, variants: { dark: { palette, tokens: { '--orin-text-primary': '#261e1a00', '--orin-accent-ink': '#e59a58' } } } },
      'dark',
      'general',
      OPTIONS,
    )
    const vars = protectedVars(hostile.css)
    expect(vars['--orin-surface-1']).toBe('#261e1a')
    expect(vars['--orin-text-primary']).toBe('#f4eadc')
    expect(vars['--orin-accent']).toBe('#e59a58')
    expect(vars['--orin-accent-ink']).not.toBe('#e59a58')
  })

  it('keeps every checked pair readable, or emits nothing, for any palette', () => {
    const shades = ['#000000', '#ffffff', '#ff00ff', '#00ff00', '#7f7f7f', '#0000ff']
    for (const background of shades) {
      for (const surface of shades) {
        const compiled = compileTheme(
          { ...makeBaseTheme(), variants: { dark: { palette: { background, surface, text: surface, accent: surface } } } },
          'dark',
          'general',
          OPTIONS,
        )
        const vars = protectedVars(compiled.css)
        if (Object.keys(vars).length > 0) {
          expect(checkContrast(vars).ok, `${background} ${surface}`).toBe(true)
        }
      }
    }
  })
})

describe('animated theme images', () => {
  const theme = (blur?: 8): ThemeDocument => ({
    ...makeBaseTheme(),
    images: { 'app-background': { image: `asset:${SHA_IMG}`, ...(blur ? { blur } : {}) } },
  })
  const animated: CompileThemeOptions = {
    ...OPTIONS,
    assets: { ...ASSETS, [SHA_IMG]: { ...ASSETS[SHA_IMG], animated: true } },
  }

  it('swaps to the still frame when the person reduces motion', () => {
    const { css } = compileTheme(theme(), 'dark', 'general', animated)
    const [base, still] = css.split('[data-reduce-motion="true"]')
    expect(base).toContain(`assets/${SHA_IMG}.webp`)
    expect(base).not.toContain('.blur0.webp')
    expect(still).toContain(`--orin-image-app-background:url("/v1/themes/theme-test-01/assets/${SHA_IMG}.blur0.webp")`)
    expect(still).toContain('@media (prefers-reduced-motion: reduce)')
    expect(still).not.toContain(`${SHA_IMG}.webp`)
  })

  it('keeps the still frame when the shell is locked to the general theme', () => {
    const framed: ThemeDocument = {
      ...makeBaseTheme(),
      parts: { button: { frame: { image: `asset:${SHA_IMG}`, slice: [8, 8, 8, 8], width: 8, repeat: 'stretch' } } },
    }
    const shell = extractShellGeometryCss(compileTheme(framed, 'dark', 'general', animated).css) ?? ''
    const [base, still] = shell.split('[data-reduce-motion="true"]')
    expect(base).toContain(`${SHA_IMG}.webp`)
    expect(still).toContain(`--orin-shell-part-button-frame:`)
    expect(still).toContain(`${SHA_IMG}.blur0.webp`)
  })

  it('adds nothing for a static image nor for a blurred one, which is already still', () => {
    expect(compileTheme(theme(), 'dark', 'general', OPTIONS).css).not.toContain('data-reduce-motion')
    expect(compileTheme(theme(8), 'dark', 'general', animated).css).not.toContain('data-reduce-motion')
  })
})
