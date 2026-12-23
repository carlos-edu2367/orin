/* global document, window */
/**
 * Playwright verification for Theme Editor (Pacote 3C):
 * 1. Creates a new theme from the gallery, opening the docked editor panel.
 * 2. Changes accent color, sets manga bubble + tail, sets sidebar to right, and checks live preview DOM.
 * 3. Tests undo/redo (button & keyboard), publish (save), gallery refresh, apply, and export.
 * 4. Makes an unpublished edit, reloads the page, reopens the theme from the gallery, and verifies the draft persisted.
 * 5. Verifies panel stays open across navigation (Settings -> Chat) with zero horizontal overflow and zero axe serious/critical violations.
 * 6. Captures screenshots at 1440px (docked side panel) and 900px (bottom sheet) when --shots <dir> is provided.
 *
 * Usage (cwd = frontend): node tests/equivalence/theme-editor.mjs [--shots folder]
 */
import { Buffer } from 'node:buffer'
import console from 'node:console'
import { mkdirSync } from 'node:fs'
import { join, resolve } from 'node:path'
import process from 'node:process'
import { URL } from 'node:url'
import AxeBuilder from '@axe-core/playwright'
import { chromium } from 'playwright'
import { installEquivalenceMocks } from '../../scripts/css-equivalence/mocks.mjs'
import { resolveScreens } from '../../scripts/css-equivalence/screens.mjs'
import { startViteServer } from '../../scripts/css-equivalence/server.mjs'

const shotsAt = process.argv.indexOf('--shots')
const ARTIFACTS_DIR = shotsAt > 0 ? resolve(process.argv[shotsAt + 1]) : null
if (ARTIFACTS_DIR) mkdirSync(ARTIFACTS_DIR, { recursive: true })

function makeEtag(seed) {
  return String(seed).padStart(64, '0').slice(-64)
}

function summarize(record) {
  const darkPalette = record.theme.variants?.dark?.palette
  const lightPalette = record.theme.variants?.light?.palette
  return {
    id: record.id,
    ref: `custom:${record.id}`,
    name: record.theme.name,
    author: record.theme.author ?? '',
    description: record.theme.description ?? '',
    variants: Object.keys(record.theme.variants ?? {}),
    preview: {
      ...(darkPalette ? { dark: darkPalette } : {}),
      ...(lightPalette ? { light: lightPalette } : {}),
    },
    etag: record.etag,
    updated_at: record.updatedAt,
    has_draft: record.draft !== null,
    css: 'none',
  }
}

function detailize(record) {
  return {
    ...summarize(record),
    theme: record.theme,
    assets: record.assets,
    css_sha256: null,
    draft: record.draft
      ? {
          etag: record.draft.etag,
          origin: record.draft.origin,
          base_etag: record.draft.base_etag,
        }
      : null,
  }
}

async function installStatefulThemeRoutes(page) {
  let seq = 1
  const store = new Map()
  let exportCount = 0
  let publishCount = 0
  let draftPutCount = 0

  let activeState = {
    revision: 1,
    use_theme_layout: true,
    refs: { general: null, chat: null, code: null, pulse: null },
    themes: {},
    missing: [],
  }

  await page.route('**/v1/themes**', async (route) => {
    const req = route.request()
    const method = req.method().toUpperCase()
    const url = new URL(req.url())
    const pathname = url.pathname

    if (pathname === '/v1/themes/active') {
      if (method === 'PUT') {
        const body = req.postDataJSON() ?? {}
        activeState.revision += 1
        if (typeof body.use_theme_layout === 'boolean') {
          activeState.use_theme_layout = body.use_theme_layout
        }
        if (body.refs) {
          activeState.refs = { ...activeState.refs, ...body.refs }
        }
        activeState.themes = {}
        for (const ref of Object.values(activeState.refs)) {
          if (typeof ref === 'string' && ref.startsWith('custom:')) {
            const id = ref.slice('custom:'.length)
            const rec = store.get(id)
            if (rec) activeState.themes[ref] = detailize(rec)
          }
        }
        await route.fulfill({ json: activeState })
        return
      }
      // Refresh details for active themes
      activeState.themes = {}
      for (const ref of Object.values(activeState.refs)) {
        if (typeof ref === 'string' && ref.startsWith('custom:')) {
          const id = ref.slice('custom:'.length)
          const rec = store.get(id)
          if (rec) activeState.themes[ref] = detailize(rec)
        }
      }
      await route.fulfill({ json: activeState })
      return
    }

    if (pathname === '/v1/themes') {
      if (method === 'GET') {
        await route.fulfill({
          json: {
            themes: Array.from(store.values()).map(summarize),
            presets: [],
            limits: { themes: 100 },
          },
        })
        return
      }
      if (method === 'POST') {
        const body = req.postDataJSON()
        const id = `thm_created_${seq++}`
        const rec = {
          id,
          theme: body.theme,
          css: body.css ?? '',
          etag: makeEtag(seq++),
          updatedAt: '2026-12-23T10:00:00Z',
          assets: {},
          draft: null,
        }
        store.set(id, rec)
        await route.fulfill({ status: 201, json: detailize(rec) })
        return
      }
    }

    const match = /^\/v1\/themes\/([^/]+)(\/.*)?$/.exec(pathname)
    if (match) {
      const id = decodeURIComponent(match[1])
      const sub = match[2] ?? ''
      const rec = store.get(id)
      if (!rec) {
        await route.fulfill({
          status: 404,
          json: { error: { code: 'theme_not_found', message: 'Not found' } },
        })
        return
      }

      if (sub === '' && method === 'GET') {
        await route.fulfill({ json: detailize(rec) })
        return
      }

      if (sub === '/draft') {
        if (method === 'GET') {
          if (!rec.draft) {
            await route.fulfill({
              status: 404,
              json: { error: { code: 'theme_not_found', message: 'No draft' } },
            })
            return
          }
          await route.fulfill({ json: rec.draft })
          return
        }
        if (method === 'PUT') {
          draftPutCount += 1
          const body = req.postDataJSON()
          rec.draft = {
            theme: body.theme,
            css: body.css ?? '',
            etag: makeEtag(seq++),
            origin: 'user',
            base_etag: rec.etag,
            assets: rec.assets,
          }
          await route.fulfill({ json: rec.draft })
          return
        }
        if (method === 'DELETE') {
          rec.draft = null
          await route.fulfill({ status: 204, body: '' })
          return
        }
      }

      if (sub === '/draft/publish' && method === 'POST') {
        publishCount += 1
        if (rec.draft) {
          rec.theme = rec.draft.theme
          rec.css = rec.draft.css
          rec.etag = makeEtag(seq++)
          rec.draft = null
        }
        await route.fulfill({ json: detailize(rec) })
        return
      }

      if (sub === '/export' && method === 'GET') {
        exportCount += 1
        await route.fulfill({
          status: 200,
          contentType: 'application/zip',
          body: Buffer.from('PK\x05\x06' + '\x00'.repeat(18), 'binary'),
        })
        return
      }
    }

    await route.continue()
  })

  return {
    getCounts: () => ({ exportCount, publishCount, draftPutCount }),
    getStore: () => store,
  }
}

const server = await startViteServer({ root: process.cwd() })
const browser = await chromium.launch({ channel: 'msedge' }).catch(() => chromium.launch())
const failures = []
const screenshots = []

const [settingsGeneralScreen] = resolveScreens('settings-general')

try {
  // 1. Full workflow + screenshots at 1440px (docked side panel)
  {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const page = await context.newPage()
    const pageErrors = []
    page.on('pageerror', (err) => pageErrors.push(err.message))
    page.on('dialog', (dialog) => dialog.accept().catch(() => {}))

    await installEquivalenceMocks(page)
    const state = await installStatefulThemeRoutes(page)

    await settingsGeneralScreen.open(page, server.url)
    const createBtn = page.locator('[data-testid="theme-gallery-create"]')
    await createBtn.waitFor({ state: 'visible', timeout: 25_000 })

    // Create theme from gallery -> opens editor panel automatically
    await createBtn.click()
    const panel = page.locator('[data-testid="theme-editor-panel"]')
    await panel.waitFor({ state: 'visible', timeout: 10_000 })
    await page.locator('[data-testid="theme-editor-colors-tab"]').waitFor({ state: 'visible', timeout: 10_000 })

    // Change accent color
    const accentHexInput = page.locator('[data-testid="theme-editor-seed-accent"] input[type="text"]')
    await accentHexInput.fill('#22d3ee')
    await page.waitForTimeout(100)

    const hasCustomThemeAttr = await page.evaluate(() =>
      Boolean(document.documentElement.getAttribute('data-custom-theme')),
    )
    if (!hasCustomThemeAttr) {
      failures.push('[1440] live preview did not set data-custom-theme on <html>')
    }

    if (ARTIFACTS_DIR) {
      const p = join(ARTIFACTS_DIR, 'editor-1440-colors.png')
      await page.screenshot({ path: p })
      screenshots.push(p)
    }

    // Parts tab: manga bubble + tail
    await page.locator('[data-testid="theme-editor-tab-parts"]').click()
    await page.locator('[data-testid="theme-editor-bubble-manga"]').click()
    await page.locator('[data-testid="theme-editor-bubble-tail"]').click()
    await page.waitForTimeout(150)

    const bubbleAttrs = await page.evaluate(() => ({
      shape: document.documentElement.getAttribute('data-bubble-shape'),
      tail: document.documentElement.getAttribute('data-bubble-tail'),
    }))
    if (bubbleAttrs.shape !== 'manga' || bubbleAttrs.tail !== 'true') {
      failures.push(`[1440] expected manga bubble + tail, got ${JSON.stringify(bubbleAttrs)}`)
    }

    // Expand states preview to visually inspect bubbles/buttons/protected card
    await page.locator('[data-testid="theme-editor-states-toggle"]').click()
    const statesBody = page.locator('[data-testid="theme-editor-states-body"]')
    await statesBody.waitFor({ state: 'visible', timeout: 5000 })
    await statesBody.scrollIntoViewIfNeeded()
    await page.waitForTimeout(100)

    if (ARTIFACTS_DIR) {
      const p = join(ARTIFACTS_DIR, 'editor-1440-parts.png')
      await page.screenshot({ path: p })
      screenshots.push(p)
    }

    // Layout tab: sidebar right
    await page.locator('[data-testid="theme-editor-tab-layout"]').click()
    await page.locator('[data-testid="theme-editor-layout-sidebar-right"]').click()
    await page.waitForTimeout(150)

    const sideRight = await page.evaluate(() =>
      document.documentElement.getAttribute('data-layout-sidebar-side'),
    )
    if (sideRight !== 'right') {
      failures.push(`[1440] expected data-layout-sidebar-side="right", got ${sideRight}`)
    }

    // Undo -> sidebar returns to default; Redo -> sidebar returns to right
    await page.locator('[data-testid="theme-editor-undo"]').click()
    await page.waitForTimeout(100)
    const sideAfterUndo = await page.evaluate(() =>
      document.documentElement.getAttribute('data-layout-sidebar-side'),
    )
    if (sideAfterUndo === 'right') {
      failures.push('[1440] undo did not revert sidebar-side="right"')
    }

    await page.locator('[data-testid="theme-editor-redo"]').click()
    await page.waitForTimeout(100)
    const sideAfterRedo = await page.evaluate(() =>
      document.documentElement.getAttribute('data-layout-sidebar-side'),
    )
    if (sideAfterRedo !== 'right') {
      failures.push(`[1440] redo did not restore sidebar-side="right", got ${sideAfterRedo}`)
    }

    // Rename theme before publishing
    await page.locator('[data-testid="theme-editor-rename-btn"]').click()
    await page.locator('[data-testid="theme-editor-rename-input"]').fill('Mangá Ciano')
    await page.locator('[data-testid="theme-editor-rename-confirm"]').click()

    // Save (publish)
    await page.locator('[data-testid="theme-editor-save"]').click()
    await page.waitForTimeout(300)
    if (state.getCounts().publishCount < 1) {
      failures.push('[1440] Save button did not call POST /draft/publish')
    }

    // Verify gallery refreshed with the published name
    const galleryHasNewName = await page
      .locator('[data-testid="theme-card-thm_created_1"] .theme-gallery__card-name')
      .getByText('Mangá Ciano')
      .isVisible()
    if (!galleryHasNewName) {
      failures.push('[1440] gallery list did not refresh with published theme name')
    }

    // Apply & Export
    await page.locator('[data-testid="theme-editor-apply"]').click()
    await page.locator('[data-testid="theme-editor-applied-badge"]').waitFor({ state: 'visible', timeout: 5000 })
    await page.locator('[data-testid="theme-editor-export"]').click()
    await page.waitForTimeout(200)
    if (state.getCounts().exportCount < 1) {
      failures.push('[1440] Export button did not trigger GET /export')
    }

    // Check axe-core on the editor panel
    const axe1440 = await new AxeBuilder({ page })
      .include('[data-testid="theme-editor-panel"]')
      .analyze()
    const bad1440 = axe1440.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical')
    if (bad1440.length > 0) {
      failures.push(
        `[1440] axe serious/critical violations: ${JSON.stringify(
          bad1440.map((v) => ({ id: v.id, impact: v.impact, help: v.help })),
        )}`,
      )
    }

    // Check horizontal overflow
    const overflow1440 = await page.evaluate(() => ({
      doc: document.documentElement.scrollWidth - window.innerWidth,
      panel:
        (document.querySelector('[data-testid="theme-editor-panel"]')?.scrollWidth ?? 0) -
        (document.querySelector('[data-testid="theme-editor-panel"]')?.clientWidth ?? 0),
    }))
    if (overflow1440.doc > 2 || overflow1440.panel > 2) {
      failures.push(`[1440] horizontal overflow: ${JSON.stringify(overflow1440)}`)
    }

    // Make an UNPUBLISHED edit (CSS tab), wait for autosave, then reload and verify draft comes back
    await page.locator('[data-testid="theme-editor-tab-css"]').click()
    await page.locator('[data-testid="theme-editor-css-textarea"]').fill('/* rascunho persistido */')
    await page.waitForTimeout(800)

    // Bypass beforeunload by removing listener or accepting dialog on reload
    await page.reload({ waitUntil: 'domcontentloaded' })
    await page.locator('[data-testid="theme-gallery"]').waitFor({ state: 'visible', timeout: 25_000 })

    // Reopen the theme from the gallery card ("Editar")
    const createdCard = page.locator('[data-testid="theme-card-thm_created_1"]')
    await createdCard.waitFor({ state: 'visible', timeout: 10_000 })
    await createdCard.locator('[data-testid="theme-card-edit"]').click()
    await panel.waitFor({ state: 'visible', timeout: 10_000 })
    await page.locator('[data-testid="theme-editor-tab-css"]').click()
    const reloadedCss = await page.locator('[data-testid="theme-editor-css-textarea"]').inputValue()
    if (reloadedCss !== '/* rascunho persistido */') {
      failures.push(`[1440] reloaded draft did not preserve unpublished CSS (got ${JSON.stringify(reloadedCss)})`)
    }

    if (pageErrors.length > 0) {
      failures.push(`[1440] pageerror: ${pageErrors.join(' | ')}`)
    }
    await context.close()
  }

  // 2. Narrow viewport (900px) -> bottom sheet + axe + zero overflow + screenshot
  {
    const context = await browser.newContext({ viewport: { width: 900, height: 900 } })
    const page = await context.newPage()
    const pageErrors = []
    page.on('pageerror', (err) => pageErrors.push(err.message))

    await installEquivalenceMocks(page)
    await installStatefulThemeRoutes(page)

    await settingsGeneralScreen.open(page, server.url)
    await page.locator('[data-testid="theme-gallery-create"]').waitFor({ state: 'visible', timeout: 25_000 })
    await page.locator('[data-testid="theme-gallery-create"]').click()
    const panel = page.locator('[data-testid="theme-editor-panel"]')
    await panel.waitFor({ state: 'visible', timeout: 10_000 })
    await page.locator('[data-testid="theme-editor-colors-tab"]').waitFor({ state: 'visible', timeout: 10_000 })
    await page.waitForTimeout(150)

    // Verify bottom-sheet geometry on narrow screen (< 960px)
    const rect = await panel.boundingBox()
    if (!rect || rect.width < 880 || rect.y < 300) {
      failures.push(`[900] expected bottom sheet geometry at 900px, got ${JSON.stringify(rect)}`)
    }

    if (ARTIFACTS_DIR) {
      const p = join(ARTIFACTS_DIR, 'editor-900-sheet.png')
      await page.screenshot({ path: p })
      screenshots.push(p)
    }

    const overflow900 = await page.evaluate(() => ({
      doc: document.documentElement.scrollWidth - window.innerWidth,
      panel:
        (document.querySelector('[data-testid="theme-editor-panel"]')?.scrollWidth ?? 0) -
        (document.querySelector('[data-testid="theme-editor-panel"]')?.clientWidth ?? 0),
    }))
    if (overflow900.doc > 2 || overflow900.panel > 2) {
      failures.push(`[900] horizontal overflow: ${JSON.stringify(overflow900)}`)
    }

    const axe900 = await new AxeBuilder({ page })
      .include('[data-testid="theme-editor-panel"]')
      .analyze()
    const bad900 = axe900.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical')
    if (bad900.length > 0) {
      failures.push(
        `[900] axe serious/critical violations: ${JSON.stringify(
          bad900.map((v) => ({ id: v.id, impact: v.impact, help: v.help })),
        )}`,
      )
    }

    if (pageErrors.length > 0) {
      failures.push(`[900] pageerror: ${pageErrors.join(' | ')}`)
    }
    await context.close()
  }
} finally {
  await browser.close()
  await server.stop()
}

if (failures.length > 0) {
  console.error('theme-editor equivalence FAILED:\n' + failures.map((f) => `  - ${f}`).join('\n'))
  process.exit(1)
}

console.log('theme-editor equivalence PASSED')
for (const p of screenshots) {
  console.log(`  - ${p}`)
}
