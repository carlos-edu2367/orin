/* global document, window */
/**
 * Playwright verification for Theme Gallery (Pacote 3B):
 * 1. Opens Settings > General > Appearance using css-equivalence mocks/screens/server.
 * 2. Verifies keyboard navigation (menu open/arrows/Escape focus return, delete dialog Escape focus return).
 * 3. Runs @axe-core/playwright against #section-appearance with zero serious/critical violations.
 * 4. Checks zero horizontal overflow at 1440px and 900px, and captures screenshots for visual review.
 *
 * Usage (cwd = frontend): node tests/equivalence/theme-gallery.mjs [--shots folder]
 */
import console from 'node:console'
import { mkdirSync } from 'node:fs'
import { join, resolve } from 'node:path'
import process from 'node:process'
import AxeBuilder from '@axe-core/playwright'
import { chromium } from 'playwright'
import { installEquivalenceMocks } from '../../scripts/css-equivalence/mocks.mjs'
import { resolveScreens } from '../../scripts/css-equivalence/screens.mjs'
import { startViteServer } from '../../scripts/css-equivalence/server.mjs'

const shotsAt = process.argv.indexOf('--shots')
const ARTIFACTS_DIR = shotsAt > 0 ? resolve(process.argv[shotsAt + 1]) : null
if (ARTIFACTS_DIR) mkdirSync(ARTIFACTS_DIR, { recursive: true })

const SAMPLE_THEMES = [
  {
    id: 'thm_studio_dual',
    ref: 'custom:thm_studio_dual',
    name: 'Noite Estúdio Dual',
    author: 'Carlos',
    description: 'Variante escura e clara com alto contraste.',
    variants: ['dark', 'light'],
    preview: {
      dark: { background: '#111119', surface: '#1d1c29', text: '#f4f3fa', accent: '#a78bfa' },
      light: { background: '#f6f4ef', surface: '#ffffff', text: '#181622', accent: '#6d28d9' },
    },
    etag: 'a'.repeat(64),
    updated_at: '2026-12-22T12:00:00Z',
    has_draft: true,
    css: 'none',
  },
  {
    id: 'thm_css_pending',
    ref: 'custom:thm_css_pending',
    name: 'Verde Terminal Importado',
    author: 'Comunidade',
    description: 'Pacote com CSS personalizado aguardando aprovação.',
    variants: ['dark'],
    preview: {
      dark: { background: '#0b1410', surface: '#13221b', text: '#e7f8ef', accent: '#34d399' },
    },
    etag: 'b'.repeat(64),
    updated_at: '2026-12-22T12:05:00Z',
    has_draft: false,
    css: 'pending',
  },
  {
    id: 'thm_long_title',
    ref: 'custom:thm_long_title',
    name: 'TemaComNomeMuitoExtensoParaValidarQuebraDeLinhaECorteSeguroSemQuebrarGrade',
    author: 'AutorDeTerceiroComNomeGrandeParaTesteDeTruncamento',
    description: 'Descrição de texto simples sem HTML.',
    variants: ['light'],
    preview: {
      light: { background: '#f5f2eb', surface: '#fffdf8', text: '#1f1c18', accent: '#b45309' },
    },
    etag: 'c'.repeat(64),
    updated_at: '2026-12-22T12:10:00Z',
    has_draft: false,
    css: 'none',
  },
]

const SAMPLE_PRESETS = [
  {
    id: 'cyberpunk-neon',
    ref: 'preset:cyberpunk-neon',
    name: 'Cyberpunk Neon',
    author: 'Orin',
    description: 'Exemplo oficial pronto para aplicar ou duplicar.',
    variants: ['dark'],
    preview: {
      dark: { background: '#0c0a18', surface: '#17122b', text: '#f5f0ff', accent: '#f472b6' },
    },
    etag: 'd'.repeat(64),
    updated_at: '2026-12-22T12:00:00Z',
    has_draft: false,
    css: 'none',
  },
]

function makeThemeDetail(summary) {
  return {
    ...summary,
    theme: {
      schemaVersion: 1,
      name: summary.name,
      author: summary.author,
      description: summary.description,
      variants: {
        ...(summary.preview.dark ? { dark: { palette: summary.preview.dark } } : {}),
        ...(summary.preview.light ? { light: { palette: summary.preview.light } } : {}),
      },
    },
    assets: {},
    css_sha256: null,
    draft: null,
  }
}

const server = await startViteServer({ root: process.cwd() })
const browser = await chromium.launch({ channel: 'msedge' }).catch(() => chromium.launch())
const failures = []
const screenshots = []

const [settingsGeneralScreen] = resolveScreens('settings-general')
const [preferencesModalScreen] = resolveScreens('modal-preferences')

try {
  for (const vp of [
    { width: 1440, height: 900, tag: '1440' },
    { width: 900, height: 900, tag: '900' },
  ]) {
    let activeState = {
      revision: 3,
      use_theme_layout: true,
      refs: {
        general: 'custom:thm_studio_dual',
        chat: 'custom:thm_studio_dual',
        code: null,
        pulse: null,
      },
      themes: {
        'custom:thm_studio_dual': makeThemeDetail(SAMPLE_THEMES[0]),
      },
      missing: [],
    }

    const context = await browser.newContext({ viewport: { width: vp.width, height: vp.height } })
    const page = await context.newPage()
    const pageErrors = []
    page.on('pageerror', (err) => pageErrors.push(err.message))

    await installEquivalenceMocks(page)
    await page.route('**/v1/themes', async (route) => {
      if (route.request().method() === 'GET') {
        await route.fulfill({
          json: {
            themes: SAMPLE_THEMES,
            presets: SAMPLE_PRESETS,
            limits: { themes: 100 },
          },
        })
        return
      }
      await route.continue()
    })

    await page.route('**/v1/themes/active', async (route) => {
      if (route.request().method() === 'PUT') {
        const body = route.request().postDataJSON() ?? {}
        activeState = {
          ...activeState,
          revision: activeState.revision + 1,
          use_theme_layout:
            typeof body.use_theme_layout === 'boolean' ? body.use_theme_layout : activeState.use_theme_layout,
          refs: { ...activeState.refs, ...(body.refs ?? {}) },
        }
        await route.fulfill({ json: activeState })
        return
      }
      await route.fulfill({ json: activeState })
    })

    await settingsGeneralScreen.open(page, server.url)
    await page.locator('[data-testid="theme-card-thm_studio_dual"]').waitFor({ state: 'visible', timeout: 25_000 })
    await page.waitForTimeout(200)

    // Capture full viewport at top of appearance section AND scrolled to gallery cards
    const appearanceSection = page.locator('#section-appearance')
    await appearanceSection.scrollIntoViewIfNeeded()
    await page.waitForTimeout(100)
    if (ARTIFACTS_DIR) {
      const topShotPath = join(ARTIFACTS_DIR, `theme-gallery-${vp.tag}-top.png`)
      await page.screenshot({ path: topShotPath })
      screenshots.push(topShotPath)

      const mineGroup = page.locator('[data-testid="theme-gallery-group-mine"]')
      await mineGroup.scrollIntoViewIfNeeded()
      await page.waitForTimeout(100)
      const cardsShotPath = join(ARTIFACTS_DIR, `theme-gallery-${vp.tag}-cards.png`)
      await page.screenshot({ path: cardsShotPath })
      screenshots.push(cardsShotPath)
    }

    // Check horizontal overflow inside the gallery and viewport
    const overflow = await page.evaluate(() => {
      const gallery = document.querySelector('[data-testid="theme-gallery"]')
      const docOverflow = document.documentElement.scrollWidth - window.innerWidth
      const galleryOverflow = gallery ? gallery.scrollWidth - gallery.clientWidth : 0
      return { docOverflow, galleryOverflow }
    })
    if (overflow.docOverflow > 2 || overflow.galleryOverflow > 2) {
      failures.push(`[${vp.tag}] horizontal overflow detected: ${JSON.stringify(overflow)}`)
    }

    // Run axe-core against #section-appearance
    const axeResults = await new AxeBuilder({ page })
      .include('#section-appearance')
      .analyze()
    const seriousViolations = axeResults.violations.filter(
      (v) => v.impact === 'serious' || v.impact === 'critical',
    )
    if (seriousViolations.length > 0) {
      failures.push(
        `[${vp.tag}] axe serious/critical violations: ${JSON.stringify(
          seriousViolations.map((v) => ({ id: v.id, impact: v.impact, help: v.help, nodes: v.nodes.length })),
        )}`,
      )
    }

    // Keyboard navigation checks on 1440px viewport
    if (vp.tag === '1440') {
      const moreBtn = page
        .locator('[data-testid="theme-card-thm_studio_dual"] [data-testid="theme-card-more"]')
      await moreBtn.focus()
      await page.keyboard.press('Enter')
      await page.locator('[role="menu"]').waitFor({ state: 'visible', timeout: 5000 })
      await page.keyboard.press('ArrowDown')
      await page.keyboard.press('Escape')
      await page.locator('[role="menu"]').waitFor({ state: 'detached', timeout: 5000 })

      const focusedAfterMenuEsc = await page.evaluate(
        () => document.activeElement?.getAttribute('data-testid') ?? null,
      )
      if (focusedAfterMenuEsc !== 'theme-card-more') {
        failures.push(`[1440] focus did not return to theme-card-more after menu Escape (got ${focusedAfterMenuEsc})`)
      }

      // Open delete dialog via keyboard and verify Escape returns focus
      await page.keyboard.press('Enter')
      await page.locator('[data-testid="theme-menu-delete"]').click()
      await page.locator('[role="alertdialog"]').waitFor({ state: 'visible', timeout: 5000 })
      const hasInUseWarn = await page.locator('[data-testid="theme-delete-in-use-warning"]').isVisible()
      if (!hasInUseWarn) {
        failures.push('[1440] delete dialog missing in-use warning for active theme')
      }
      await page.keyboard.press('Escape')
      await page.locator('[role="alertdialog"]').waitFor({ state: 'detached', timeout: 5000 })
      const focusedAfterDialogEsc = await page.evaluate(
        () => document.activeElement?.getAttribute('data-testid') ?? null,
      )
      if (focusedAfterDialogEsc !== 'theme-card-more') {
        failures.push(`[1440] focus did not return to theme-card-more after dialog Escape (got ${focusedAfterDialogEsc})`)
      }

      // Change Chat mode selector to inherit general and toggle layout switch
      await page.locator('[data-testid="theme-mode-select-chat"]').selectOption('')
      await page.locator('[data-testid="theme-use-layout-toggle"]').click()
      await page.waitForTimeout(150)
      const checkedAfter = await page
        .locator('[data-testid="theme-use-layout-toggle"]')
        .getAttribute('aria-checked')
      if (checkedAfter !== 'false') {
        failures.push(`[1440] expected use-layout-toggle aria-checked="false", got ${checkedAfter}`)
      }
    }

    // The same gallery inside the preferences modal: Escape closes only the innermost layer
    await preferencesModalScreen.open(page, server.url)
    const modal = page.locator('[data-testid="preferences-modal"]')
    const more = modal.locator('[data-testid="theme-card-thm_studio_dual"] [data-testid="theme-card-more"]')
    await more.waitFor({ state: 'visible', timeout: 25_000 })
    const escapeKeepsModal = async (what, layer) => {
      await page.keyboard.press('Escape')
      await page.waitForTimeout(150)
      if ((await modal.count()) === 0) {
        failures.push(`[${vp.tag}] Escape in ${what} closed the whole preferences modal`)
        await preferencesModalScreen.open(page, server.url)
        await more.waitFor({ state: 'visible', timeout: 25_000 })
      } else if ((await page.locator(layer).count()) > 0) {
        failures.push(`[${vp.tag}] Escape did not close ${what}`)
      }
    }
    await more.click()
    await page.locator('[role="menu"]').waitFor({ state: 'visible', timeout: 5000 })
    await escapeKeepsModal('the card menu', '[role="menu"]')
    await more.click()
    await page.locator('[data-testid="theme-menu-delete"]').click()
    await page.locator('[role="alertdialog"]').waitFor({ state: 'visible', timeout: 5000 })
    await escapeKeepsModal('the delete dialog', '[role="alertdialog"]')
    // A click on plain text inside the dialog must not send the focus, and the next Escape, to the modal
    await more.click()
    await page.locator('[data-testid="theme-menu-delete"]').click()
    await page.locator('#theme-delete-dialog-title').click()
    await escapeKeepsModal('the delete dialog after a click on its title', '[role="alertdialog"]')
    await page.keyboard.press('Escape')
    await page.waitForTimeout(150)
    if ((await modal.count()) > 0) failures.push(`[${vp.tag}] Escape no longer closes the preferences modal itself`)

    if (pageErrors.length > 0) {
      failures.push(`[${vp.tag}] pageerror: ${pageErrors.join(' | ')}`)
    }

    await context.close()
  }
} finally {
  await browser.close()
  await server.stop()
}

if (failures.length > 0) {
  console.error('theme-gallery equivalence FAILED:\n' + failures.map((f) => `  - ${f}`).join('\n'))
  process.exit(1)
}

console.log('theme-gallery equivalence PASSED')
for (const p of screenshots) {
  console.log(`  - ${p}`)
}
