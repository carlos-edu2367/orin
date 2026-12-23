import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import {
  checkContrast,
  compileTheme,
  deriveTokens,
  fixContrast,
} from '../../src/features/themes/engine'
import { composeLayout } from '../../src/features/themes/engine/layout'
import type {
  ThemeAssets,
  ThemeDocument,
  ThemeScope,
  ThemeVariantName,
} from '../../src/features/themes/engine/types'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = path.resolve(__dirname, '..', '..', '..')
const PRESETS_ROOT = path.join(REPO_ROOT, 'src', 'agentos', 'themes', 'presets')

const EXPECTED_SLUGS = ['aconchegante', 'manga', 'neon', 'pixel'] as const
const ALL_SCOPES: readonly ThemeScope[] = ['general', 'chat', 'code', 'pulse']
const MAX_TOTAL_BYTES = 4 * 1024 * 1024

interface LoadedPreset {
  slug: string
  doc: ThemeDocument
  assets: ThemeAssets
  dir: string
}

function loadPreset(slug: string): LoadedPreset {
  const dir = path.join(PRESETS_ROOT, slug)
  const themePath = path.join(dir, 'theme.json')
  const doc = JSON.parse(fs.readFileSync(themePath, 'utf8')) as ThemeDocument
  const assetsDir = path.join(dir, 'assets')
  const assets: ThemeAssets = {}
  if (fs.existsSync(assetsDir)) {
    for (const entry of fs.readdirSync(assetsDir, { withFileTypes: true })) {
      if (!entry.isFile()) continue
      const match = /^([0-9a-f]{64})\.(png|webp|woff2)$/.exec(entry.name)
      if (!match) continue
      const [, sha, ext] = match
      const stat = fs.statSync(path.join(assetsDir, entry.name))
      assets[sha] = {
        name: entry.name,
        kind: ext === 'woff2' ? 'font' : 'image',
        bytes: stat.size,
      }
    }
  }
  return { slug, doc, assets, dir }
}

function directoryByteSize(dir: string): number {
  let total = 0
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) {
      total += directoryByteSize(full)
    } else if (entry.isFile()) {
      total += fs.statSync(full).size
    }
  }
  return total
}

describe('bundled theme presets (Pacote 5A)', () => {
  it('bundles the exact 4 preset directories under 4 MB total with no __init__.py', () => {
    expect(fs.existsSync(PRESETS_ROOT)).toBe(true)
    expect(fs.existsSync(path.join(PRESETS_ROOT, '__init__.py'))).toBe(false)

    const slugs = fs
      .readdirSync(PRESETS_ROOT, { withFileTypes: true })
      .filter((d) => d.isDirectory())
      .map((d) => d.name)
      .sort()
    expect(slugs).toEqual([...EXPECTED_SLUGS])
    expect(directoryByteSize(PRESETS_ROOT)).toBeLessThan(MAX_TOTAL_BYTES)
  })

  for (const slug of EXPECTED_SLUGS) {
    describe(`preset:${slug}`, () => {
      it('compiles cleanly across every variant and all 4 scopes with zero warnings', () => {
        const { doc, assets } = loadPreset(slug)
        const variantNames = Object.keys(doc.variants) as ThemeVariantName[]
        expect(variantNames.length).toBeGreaterThanOrEqual(1)

        for (const variant of variantNames) {
          for (const scope of ALL_SCOPES) {
            const compiled = compileTheme(doc, variant, scope, {
              id: `preset:${slug}`,
              assets,
              assetUrl: (name) => `/v1/theme-presets/${slug}/assets/${name}`,
              fixContrast: false,
            })
            expect(compiled.warnings, `${slug}/${variant}/${scope} warnings`).toEqual([])
            expect(compiled.colorScheme).toBe(variant)
            expect(compiled.attributes['data-custom-theme']).toBe(`preset:${slug}`)
            expect(compiled.attributes['data-theme-scope']).toBe(scope)
            expect(compiled.css).not.toMatch(/https?:\/\//i)
            expect(compiled.css).not.toMatch(/data:/i)
            expect(compiled.css).toContain('--orin-image-app-background:')
            expect(compiled.css).toContain('--orin-image-chat-background:')
            expect(compiled.css).toContain('--orin-image-home-hero:')
            expect(compiled.css).toContain('--orin-image-mascot:')
            expect(compiled.css).toContain('--orin-image-empty-state:')

            // Also prove fixContrast: true produces identical zero warnings (no auto-fix needed).
            const compiledFixed = compileTheme(doc, variant, scope, {
              id: `preset:${slug}`,
              assets,
              assetUrl: (name) => `/v1/theme-presets/${slug}/assets/${name}`,
              fixContrast: true,
            })
            expect(compiledFixed.warnings, `${slug}/${variant}/${scope} fixed warnings`).toEqual([])
            expect(compiledFixed.css).toBe(compiled.css)
          }
        }
      })

      it('passes checkContrast with zero failed or skipped pairs and zero automatic fixes', () => {
        const { doc, assets } = loadPreset(slug)
        const variantNames = Object.keys(doc.variants) as ThemeVariantName[]

        for (const variant of variantNames) {
          const variantDef = doc.variants[variant]!
          const tokens = deriveTokens(variant, variantDef)
          const report = checkContrast(tokens, doc.parts, assets)
          expect(report.ok, `${slug}/${variant} contrast ok`).toBe(true)
          expect(report.issues, `${slug}/${variant} contrast issues`).toEqual([])

          const fixed = fixContrast(tokens, doc.parts, assets, {
            variantName: variant,
            variant: variantDef,
          })
          expect(fixed.fixes, `${slug}/${variant} needed auto-fixes`).toEqual([])
          expect(fixed.report.ok).toBe(true)
          expect(fixed.report.issues).toEqual([])
        }
      })

      it('never moves the sidebar to the right in composed layout', () => {
        const { doc } = loadPreset(slug)
        const composed = composeLayout({
          general: doc.layout,
          currentScope: doc.layout,
          codeScope: doc.layout,
          enabled: true,
        })
        expect(composed.attributes['data-layout-sidebar-side']).toBeUndefined()
      })
    })
  }

  it('compiles 9-slice frames and readable UI typography for pixel preset', () => {
    const { doc, assets } = loadPreset('pixel')
    const compiled = compileTheme(doc, 'dark', 'general', {
      id: 'preset:pixel',
      assets,
      assetUrl: (name) => `/v1/theme-presets/pixel/assets/${name}`,
      fixContrast: false,
    })
    expect(compiled.attributes['data-bubble-shape']).toBe('pixel')
    expect(compiled.css).toContain('--orin-part-card-frame:')
    expect(compiled.css).toContain('--orin-part-composer-frame:')
    expect(compiled.css).not.toContain("'Press Start 2P'")
  })
})
