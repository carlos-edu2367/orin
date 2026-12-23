/* global document, getComputedStyle, localStorage, window */
/**
 * Browser verification & 1440px visual capture for Orin's 4 bundled theme presets (Pacote 5A):
 *   - manga (light & dark)
 *   - neon (dark)
 *   - pixel (dark & light)
 *   - aconchegante (light & dark)
 *
 * Verifies on Home, Chat (code + tool + permission proposal), approvals, Code, Pulse, and Settings at 1440x900:
 * 1. Real preset theme.json + binary assets/WOFF2 fonts served with 200 OK and zero page errors.
 * 2. Custom theme attributes, bubble shapes, floating composer (neon only), 9-slice frames (pixel),
 *    bundled OFL @font-face loading (manga, neon, aconchegante), and sidebar never moved to the right.
 * 3. All 4 presets visible in Settings > General > Appearance gallery.
 * 4. Zero horizontal overflow and zero serious/critical axe color-contrast violations on themed UI.
 *
 * Usage (cwd = frontend):
 *   node tests/equivalence/theme-presets.mjs [--shots ../.orin/tmp/shots-presets]
 */
import console from 'node:console'
import crypto from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { URL, fileURLToPath } from 'node:url'
import AxeBuilder from '@axe-core/playwright'
import { chromium } from 'playwright'
import { installEquivalenceMocks } from '../../scripts/css-equivalence/mocks.mjs'
import { resolveScreens } from '../../scripts/css-equivalence/screens.mjs'
import { startViteServer } from '../../scripts/css-equivalence/server.mjs'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = path.resolve(__dirname, '..', '..', '..')
const PRESETS_ROOT = path.join(REPO_ROOT, 'src', 'agentos', 'themes', 'presets')

const PRESET_ORDER = ['manga', 'neon', 'pixel', 'aconchegante']
const SCREEN_IDS = ['home', 'chat-activity', 'chat-approvals', 'code-workbench', 'pulse', 'settings-general']
const VIEWPORT = { width: 1440, height: 900 }

const MIME_TYPES = {
  png: 'image/png',
  webp: 'image/webp',
  woff2: 'font/woff2',
}

const shotsIdx = process.argv.indexOf('--shots')
const SHOTS_DIR = shotsIdx > 0 ? path.resolve(process.argv[shotsIdx + 1]) : null
if (SHOTS_DIR) {
  fs.mkdirSync(SHOTS_DIR, { recursive: true })
}

function loadBundledPreset(slug) {
  const dir = path.join(PRESETS_ROOT, slug)
  const rawTheme = fs.readFileSync(path.join(dir, 'theme.json'), 'utf8')
  const theme = JSON.parse(rawTheme)
  const variants = ['dark', 'light'].filter((v) => Boolean(theme.variants?.[v]))
  const preview = Object.fromEntries(variants.map((v) => [v, { ...theme.variants[v].palette }]))
  const etag = crypto.createHash('sha256').update(rawTheme).digest('hex')

  const assetsDir = path.join(dir, 'assets')
  const assets = {}
  const assetFiles = new Map()
  if (fs.existsSync(assetsDir)) {
    for (const entry of fs.readdirSync(assetsDir, { withFileTypes: true })) {
      if (!entry.isFile()) continue
      const match = /^([0-9a-f]{64})\.(png|webp|woff2)$/.exec(entry.name)
      if (!match) continue
      const [, sha, ext] = match
      const data = fs.readFileSync(path.join(assetsDir, entry.name))
      assets[sha] = {
        name: entry.name,
        kind: ext === 'woff2' ? 'font' : 'image',
        bytes: data.byteLength,
      }
      assetFiles.set(entry.name, { data, contentType: MIME_TYPES[ext] })
    }
  }

  const summary = {
    id: slug,
    ref: `preset:${slug}`,
    name: theme.name,
    author: theme.author ?? '',
    description: theme.description ?? '',
    variants,
    preview,
    etag,
    updated_at: '2026-12-23T00:00:00Z',
    has_draft: false,
    css: 'none',
    css_sha256: null,
  }

  return {
    slug,
    summary,
    detail: {
      ...summary,
      theme,
      assets,
      draft: null,
    },
    assetFiles,
  }
}

const presets = Object.fromEntries(PRESET_ORDER.map((slug) => [slug, loadBundledPreset(slug)]))
const presetSummaries = PRESET_ORDER.slice().sort().map((slug) => presets[slug].summary)
const screens = resolveScreens(SCREEN_IDS)

const server = await startViteServer({ root: process.cwd() })
const browser = await chromium.launch({ channel: 'msedge' }).catch(() => chromium.launch())
const failures = []
const capturedShots = []

try {
  for (const slug of PRESET_ORDER) {
    const preset = presets[slug]
    const variantList = preset.summary.variants

    for (const variant of variantList) {
      const tag = `${slug}/${variant}`
      const context = await browser.newContext({ viewport: VIEWPORT })
      const page = await context.newPage()
      const pageErrors = []
      const failedAssets = []

      page.on('pageerror', (err) => pageErrors.push(err.message))
      page.on('response', (res) => {
        if (res.url().includes('/v1/theme-presets/') && res.status() >= 400) {
          failedAssets.push(`${res.status()} ${res.url()}`)
        }
      })

      await installEquivalenceMocks(page)

      await page.route('**/v1/themes', async (route) => {
        if (route.request().method() === 'GET') {
          await route.fulfill({
            json: { themes: [], presets: presetSummaries, limits: { themes: 100 } },
          })
          return
        }
        await route.continue()
      })

      await page.route('**/v1/theme-presets', async (route) => {
        await route.fulfill({ json: { presets: presetSummaries } })
      })

      await page.route('**/v1/theme-presets/*/assets/*', async (route) => {
        const url = new URL(route.request().url())
        const parts = url.pathname.split('/')
        const reqSlug = parts[parts.length - 3]
        const assetName = parts[parts.length - 1]
        const targetPreset = presets[reqSlug]
        const found = targetPreset?.assetFiles.get(assetName)
        if (!found) {
          await route.fulfill({ status: 404, body: 'Asset not found' })
          return
        }
        await route.fulfill({
          status: 200,
          contentType: found.contentType,
          body: found.data,
        })
      })

      await page.route('**/v1/theme-presets/*', async (route) => {
        const url = new URL(route.request().url())
        const reqSlug = url.pathname.split('/').pop()
        const target = presets[reqSlug]
        if (!target) {
          await route.fulfill({ status: 404, json: { error: { code: 'theme_not_found' } } })
          return
        }
        await route.fulfill({ json: target.detail })
      })

      await page.route('**/v1/themes/active', async (route) => {
        await route.fulfill({
          json: {
            revision: 1,
            use_theme_layout: true,
            refs: {
              general: `preset:${slug}`,
              chat: null,
              code: null,
              pulse: null,
            },
            themes: {
              [`preset:${slug}`]: preset.detail,
            },
            missing: [],
          },
        })
      })

      await page.addInitScript((mode) => {
        localStorage.setItem('orin.theme.mode', mode)
        localStorage.setItem('orin.theme.reduceMotion', 'true')
      }, variant)

      for (const screen of screens) {
        const screenTag = `${tag}:${screen.id}`
        await screen.open(page, server.url)
        await page.waitForSelector(`html[data-custom-theme="${slug}"]`, { timeout: 20_000 })
        await page.evaluate(async () => {
          await document.fonts.ready
        })
        await page.waitForTimeout(250)

        if (screen.id === 'settings-general') {
          await page.locator('[data-testid="theme-gallery"]').first().waitFor({ state: 'visible', timeout: 15_000 })
          // Scroll appearance gallery into view so presets are visible in screenshot
          const presetsGroup = page.locator('[data-testid="theme-gallery-group-presets"]')
          if ((await presetsGroup.count()) > 0) {
            await presetsGroup.scrollIntoViewIfNeeded()
            await page.waitForTimeout(150)
          }
          for (const checkSlug of PRESET_ORDER) {
            const visible = await page.locator(`[data-testid="theme-card-${checkSlug}"]`).isVisible()
            if (!visible) {
              failures.push(`[${screenTag}] gallery missing preset card "${checkSlug}"`)
            }
          }
        }

        const state = await page.evaluate(() => {
          const html = document.documentElement
          const composer = document.querySelector('.composer__surface')
          const card = document.querySelector('.theme-gallery__card, .home-card, .code-workbench')
          const loadedFonts = Array.from(document.fonts)
            .filter((f) => f.status === 'loaded')
            .map((f) => f.family.replace(/^["']|["']$/g, ''))
          return {
            customTheme: html.getAttribute('data-custom-theme'),
            themeMode: html.getAttribute('data-theme'),
            bubbleShape: html.getAttribute('data-bubble-shape'),
            bubbleTail: html.getAttribute('data-bubble-tail'),
            sidebarSide: html.getAttribute('data-layout-sidebar-side'),
            composerLayout: html.getAttribute('data-layout-composer'),
            docOverflow: html.scrollWidth - window.innerWidth,
            composerBorderImage: composer ? getComputedStyle(composer).borderImageSource : null,
            cardBorderImage: card ? getComputedStyle(card).borderImageSource : null,
            loadedFonts,
          }
        })

        if (state.customTheme !== slug) {
          failures.push(`[${screenTag}] expected data-custom-theme="${slug}", got ${state.customTheme}`)
        }
        if (state.themeMode !== variant) {
          failures.push(`[${screenTag}] expected data-theme="${variant}", got ${state.themeMode}`)
        }
        const expectedBubble = preset.detail.theme.shape?.bubble?.shape ?? null
        if (state.bubbleShape !== expectedBubble) {
          failures.push(`[${screenTag}] expected data-bubble-shape="${expectedBubble}", got ${state.bubbleShape}`)
        }
        if (state.sidebarSide === 'right') {
          failures.push(`[${screenTag}] sidebar must never move to the right`)
        }
        if (slug === 'neon' && state.composerLayout !== 'floating') {
          failures.push(`[${screenTag}] neon expected floating composer, got ${state.composerLayout}`)
        }
        if (slug !== 'neon' && state.composerLayout === 'floating') {
          failures.push(`[${screenTag}] ${slug} should not enable floating composer`)
        }
        if (slug === 'pixel' && screen.id === 'home') {
          if (!state.composerBorderImage || !state.composerBorderImage.includes('url(')) {
            failures.push(`[${screenTag}] pixel composer missing 9-slice border-image (got ${state.composerBorderImage})`)
          }
        }
        if (slug !== 'pixel' && screen.id === 'home') {
          const hasCustomFont = state.loadedFonts.some((f) => f.startsWith('orin-theme-'))
          if (!hasCustomFont) {
            failures.push(`[${screenTag}] expected bundled OFL font to load, loaded: ${JSON.stringify(state.loadedFonts)}`)
          }
        }
        if (state.docOverflow > 2) {
          failures.push(`[${screenTag}] horizontal overflow detected: ${state.docOverflow}px`)
        }

        // Axe WCAG color-contrast verification on themed screens
        const axeScope = screen.id === 'settings-general' ? '#section-appearance' : '[data-testid="workspace-shell"]'
        const axeResults = await new AxeBuilder({ page })
          .include(axeScope)
          .withRules(['color-contrast'])
          .analyze()
        const contrastViolations = axeResults.violations.filter(
          (v) => v.impact === 'serious' || v.impact === 'critical',
        )
        if (contrastViolations.length > 0) {
          const details = contrastViolations.flatMap((v) =>
            v.nodes.slice(0, 5).map((n) => `${n.target.join(' ')}: ${n.failureSummary?.replace(/\s+/g, ' ')}`),
          )
          failures.push(`[${screenTag}] axe color-contrast (${contrastViolations[0].nodes.length} nodes): ${details.join(' || ')}`)
        }

        if (SHOTS_DIR) {
          const fileName = `${slug}-${variant}-${screen.id}.png`
          const outPath = path.join(SHOTS_DIR, fileName)
          await page.screenshot({ path: outPath })
          capturedShots.push(outPath)

          if (screen.id === 'chat-activity') {
            await page.evaluate(() => {
              const scroller = document.querySelector('.chat__scroll')
              if (scroller) scroller.scrollTop = 0
            })
            await page.waitForTimeout(150)
            const topPath = path.join(SHOTS_DIR, `${slug}-${variant}-chat-code.png`)
            await page.screenshot({ path: topPath })
            capturedShots.push(topPath)
          }
        }
      }

      if (pageErrors.length > 0) {
        failures.push(`[${tag}] pageerror: ${pageErrors.join(' | ')}`)
      }
      if (failedAssets.length > 0) {
        failures.push(`[${tag}] failed preset asset responses: ${failedAssets.join(' | ')}`)
      }

      await context.close()
    }
  }
} finally {
  await browser.close()
  await server.stop()
}

if (capturedShots.length > 0) {
  console.log(`Captured ${capturedShots.length} preset screenshots in ${SHOTS_DIR}`)
}

if (failures.length > 0) {
  console.error(`theme-presets FAILED (${failures.length}):`)
  for (const item of failures) {
    console.error(`  - ${item}`)
  }
  process.exit(1)
}

console.log('theme-presets OK (4 presets x variants x 6 screens verified at 1440px)')
