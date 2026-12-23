/* global document, window, localStorage, getComputedStyle, Node, history, PopStateEvent, dispatchEvent, URL */
/**
 * Browser proof (Wave 3A) verifying theme layout options in Chromium at 900, 1120, and 1440px:
 * 1. Isolated options: sidebar side/style, header compact, density compact/comfortable,
 *    composer floating/width, codePanel left.
 * 2. Matrix: sidebar side x code panel side x rail open/collapsed, with data-desktop="true".
 * 3. Zero clickable controls overlapping the Windows titlebar control zone (148x40px top-right).
 * 4. Zero horizontal overflow in every combination and viewport.
 * 5. PaneSplitter pointer drag and ArrowLeft/ArrowRight work in both right and left code-panel modes.
 * 6. Switching scope (general -> chat -> code -> pulse) never moves or resizes sidebar or header.
 * 7. Footer surfaces (CodePermissionDock / composer) stay visible, unclipped, and hit by elementFromPoint.
 *
 * Usage (cwd = frontend): node tests/equivalence/theme-layout.mjs
 */
import console from 'node:console'
import crypto from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { chromium } from 'playwright'
import {
  CHAT_CONV_ID,
  CODE_CONV_ID,
  installEquivalenceMocks,
} from '../../scripts/css-equivalence/mocks.mjs'
import { startViteServer } from '../../scripts/css-equivalence/server.mjs'

const DESKTOP_WINDOW_CONTROLS_W = 148
const DESKTOP_WINDOW_CONTROLS_H = 40

function makeThemeDoc(name, layout, accent = '#ec4899') {
  return {
    schemaVersion: 1,
    name,
    variants: {
      dark: {
        palette: {
          background: '#161124',
          surface: '#211936',
          text: '#f5effc',
          accent,
        },
      },
      light: {
        palette: {
          background: '#faf6ff',
          surface: '#ffffff',
          text: '#1f1630',
          accent,
        },
      },
    },
    ...(layout ? { layout } : {}),
  }
}

function makeActivePayload({ generalLayout, chatLayout, codeLayout, revision = 1, useThemeLayout = true }) {
  const themes = {}
  const refs = { general: null, chat: null, code: null, pulse: null }

  if (generalLayout !== undefined) {
    const id = `thm_gen_${revision}`
    refs.general = `custom:${id}`
    themes[refs.general] = {
      id,
      ref: refs.general,
      name: 'General Layout Theme',
      author: '',
      description: '',
      variants: ['dark', 'light'],
      preview: {},
      etag: `${revision}`.padStart(64, 'a'),
      updated_at: '2026-12-22T00:00:00Z',
      has_draft: false,
      css: 'none',
      css_sha256: null,
      draft: null,
      theme: makeThemeDoc('General Layout Theme', generalLayout, '#ec4899'),
      assets: {},
    }
  }
  if (chatLayout !== undefined) {
    const id = `thm_chat_${revision}`
    refs.chat = `custom:${id}`
    themes[refs.chat] = {
      id,
      ref: refs.chat,
      name: 'Chat Layout Theme',
      author: '',
      description: '',
      variants: ['dark', 'light'],
      preview: {},
      etag: `${revision}`.padStart(64, 'b'),
      updated_at: '2026-12-22T00:00:00Z',
      has_draft: false,
      css: 'none',
      css_sha256: null,
      draft: null,
      theme: makeThemeDoc('Chat Layout Theme', chatLayout, '#22c55e'),
      assets: {},
    }
  }
  if (codeLayout !== undefined) {
    const id = `thm_code_${revision}`
    refs.code = `custom:${id}`
    themes[refs.code] = {
      id,
      ref: refs.code,
      name: 'Code Layout Theme',
      author: '',
      description: '',
      variants: ['dark', 'light'],
      preview: {},
      etag: `${revision}`.padStart(64, 'c'),
      updated_at: '2026-12-22T00:00:00Z',
      has_draft: false,
      css: 'none',
      css_sha256: null,
      draft: null,
      theme: makeThemeDoc('Code Layout Theme', codeLayout, '#38bdf8'),
      assets: {},
    }
  }

  return {
    revision,
    use_theme_layout: useThemeLayout,
    refs,
    themes,
    missing: [],
  }
}

async function settle(page) {
  await page.evaluate(async () => {
    await document.fonts?.ready
    await new Promise((r) => window.requestAnimationFrame(() => window.requestAnimationFrame(r)))
  })
}

async function setRailCollapsed(page, collapsed) {
  const current = await page.locator('.workspace-shell').first().getAttribute('data-rail-collapsed')
  if ((current === 'true') === collapsed) return
  await page.locator('[data-testid="sidebar-rail-toggle"]').first().click()
  await page.waitForFunction(
    (expected) =>
      document.querySelector('.workspace-shell')?.getAttribute('data-rail-collapsed') === expected,
    collapsed ? 'true' : 'false',
    { timeout: 5_000 },
  )
  await page.waitForTimeout(260)
  await settle(page)
}

async function openCodeWorkbench(page, baseUrl) {
  await page.goto(`${baseUrl}/chats/${CODE_CONV_ID}`, { waitUntil: 'domcontentloaded', timeout: 60_000 })
  await page.locator('[data-testid="code-workbench-toggle"]').first().waitFor({ state: 'visible', timeout: 45_000 })
  const toggle = page.locator('[data-testid="code-workbench-toggle"]').first()
  if ((await toggle.getAttribute('aria-pressed')) !== 'true') {
    await toggle.click()
  }
  await page.locator('.code-workbench').first().waitFor({ state: 'visible', timeout: 15_000 })
  await page.locator('[data-testid="chat-composer"]').first().waitFor({ state: 'visible', timeout: 15_000 })
  await settle(page)
}

/**
 * `baseline` lists the controls that already reach the window buttons without any theme (testId -> covered area). A theme
 * may not add one nor cover more, but it is not blamed for what the built-in layout does.
 */
async function inspectPageInvariants(page, label, failures, baseline = null) {
  const report = await page.evaluate(
    ({ winW, winH }) => {
      const vw = window.innerWidth
      const vh = window.innerHeight
      const scrollW = document.documentElement.scrollWidth

      // 1. Check Windows titlebar control zone overlap (top-right winW x winH)
      const zone = { left: vw - winW, top: 0, right: vw, bottom: winH }
      const overlaps = []
      const interactive = document.querySelectorAll(
        'button, a[href], input, select, textarea, [role="button"], [tabindex]:not([tabindex="-1"])',
      )
      for (const el of interactive) {
        const cs = getComputedStyle(el)
        if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0 || cs.pointerEvents === 'none') {
          continue
        }
        const rect = el.getBoundingClientRect()
        if (rect.width <= 1 || rect.height <= 1) continue
        // Skip elements clipped off-screen (e.g. sr-only)
        if (rect.right <= 0 || rect.left >= vw || rect.bottom <= 0 || rect.top >= vh) continue
        const hitsX = rect.right > zone.left + 1 && rect.left < zone.right - 1
        const hitsY = rect.bottom > zone.top + 1 && rect.top < zone.bottom - 1
        if (hitsX && hitsY) {
          // Scrolled under the header: it has a box there, but it cannot be seen nor clicked
          const px = (Math.max(rect.left, zone.left) + Math.min(rect.right, zone.right)) / 2
          const py = (Math.max(rect.top, zone.top) + Math.min(rect.bottom, zone.bottom)) / 2
          const top = document.elementFromPoint(px, py)
          if (!top || !(el === top || el.contains(top))) continue
          overlaps.push({
            tag: el.tagName.toLowerCase(),
            cls: (el.className && typeof el.className === 'string' ? el.className : '').slice(0, 60),
            testId: el.getAttribute('data-testid') || '',
            area: Math.round(
              (Math.min(rect.right, zone.right) - Math.max(rect.left, zone.left)) *
                (Math.min(rect.bottom, zone.bottom) - Math.max(rect.top, zone.top)),
            ),
            rect: {
              l: Math.round(rect.left),
              t: Math.round(rect.top),
              r: Math.round(rect.right),
              b: Math.round(rect.bottom),
            },
          })
        }
      }

      // 2. Footer & protected surface hit-testing
      const footerChecks = []
      const footerTargets = [
        { name: 'composer-input', sel: '#composer-message, .composer__input' },
        { name: 'code-permission-dock', sel: '[data-testid="code-permission-dock"] button, .code-permission-dock button' },
        { name: 'composer-send', sel: '.composer__action--send, [data-testid="composer-send"]' },
      ]
      for (const t of footerTargets) {
        const el = document.querySelector(t.sel)
        if (!el) continue
        const rect = el.getBoundingClientRect()
        if (rect.width <= 0 || rect.height <= 0) {
          footerChecks.push({ name: t.name, ok: false, reason: 'zero-size' })
          continue
        }
        const cx = rect.left + rect.width / 2
        const cy = rect.top + rect.height / 2
        const inViewport = rect.left >= -1 && rect.right <= vw + 1 && rect.top >= -1 && rect.bottom <= vh + 1
        const hit = document.elementFromPoint(cx, cy)
        const hitOk = Boolean(hit && (el === hit || el.contains(hit) || hit.contains(el)))
        footerChecks.push({
          name: t.name,
          ok: inViewport && hitOk,
          inViewport,
          hitOk,
          hitDesc: hit ? `${hit.tagName.toLowerCase()}.${String(hit.className).slice(0, 40)}` : 'null',
        })
      }

      const sidebarEl = document.querySelector('.workspace-shell > .workspace-navigation')
      const canvasEl = document.querySelector('.workspace-shell > .workspace-shell__canvas')
      const headerEl = document.querySelector('.canvas-header')
      const bodyEl = document.querySelector('.chat__body')
      const wbEl = document.querySelector('.code-workbench')

      const toBox = (el) => {
        if (!el) return null
        const r = el.getBoundingClientRect()
        return { l: Math.round(r.left), t: Math.round(r.top), r: Math.round(r.right), b: Math.round(r.bottom), w: Math.round(r.width), h: Math.round(r.height) }
      }

      return {
        vw,
        scrollW,
        overlaps,
        footerChecks,
        boxes: {
          sidebar: toBox(sidebarEl),
          canvas: toBox(canvasEl),
          header: toBox(headerEl),
          chatBody: toBox(bodyEl),
          workbench: toBox(wbEl),
        },
        domOrderChatBeforeWb:
          bodyEl && wbEl
            ? Boolean(bodyEl.compareDocumentPosition(wbEl) & Node.DOCUMENT_POSITION_FOLLOWING)
            : null,
      }
    },
    { winW: DESKTOP_WINDOW_CONTROLS_W, winH: DESKTOP_WINDOW_CONTROLS_H },
  )

  if (report.scrollW > report.vw + 1) {
    failures.push(`[${label}] horizontal overflow: scrollWidth=${report.scrollW} > innerWidth=${report.vw}`)
  }
  const added = report.overlaps.filter((o) => !(baseline?.[o.testId] >= o.area))
  if (added.length > 0) {
    failures.push(`[${label}] clickable controls overlap Windows titlebar zone: ${JSON.stringify(added)}`)
  }
  for (const fc of report.footerChecks) {
    if (!fc.ok) {
      failures.push(`[${label}] footer surface "${fc.name}" not visible/clickable: ${JSON.stringify(fc)}`)
    }
  }
  return report
}

const server = await startViteServer({ root: process.cwd() })
const browser = await chromium.launch({ channel: 'msedge' }).catch(() => chromium.launch())
const failures = []

try {
  // ---------------------------------------------------------------------------
  // 1. Matrix: sidebar side x code panel side x open/collapsed at 1440 & 1120px
  //    plus 900px drawer side check, all with data-desktop="true"
  // ---------------------------------------------------------------------------
  let activePayload = makeActivePayload({ generalLayout: {}, revision: 1 })
  let revCounter = 1

  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
  page.on('pageerror', (err) => {
    console.error('[pageerror]', err.message)
    failures.push(`pageerror: ${err.message}`)
  })
  await installEquivalenceMocks(page)
  await page.route('**/v1/themes/active', async (route) => {
    await route.fulfill({ json: activePayload })
  })
  await page.addInitScript(() => {
    window.orinDesktop = {
      isDesktop: true,
      setWindowTheme: () => Promise.resolve(),
      onUpdateAvailable: () => () => {},
    }
  })

  await openCodeWorkbench(page, server.url)

  const setActiveAndWait = async (spec, expectedAttrs) => {
    revCounter += 1
    activePayload = makeActivePayload({ ...spec, revision: revCounter })
    // Trigger focus revalidation cleanly by reloading the current URL with mocked /active
    await page.reload({ waitUntil: 'domcontentloaded', timeout: 60_000 })
    await page.locator('[data-testid="workspace-shell"]').first().waitFor({ state: 'visible', timeout: 20_000 })
    await page.waitForFunction(
      (attrs) => {
        for (const [k, v] of Object.entries(attrs)) {
          const got = document.documentElement.getAttribute(k)
          if (v === null ? got !== null : got !== v) return false
        }
        return true
      },
      expectedAttrs,
      { timeout: 15_000 },
    )
    const toggle = page.locator('[data-testid="code-workbench-toggle"]').first()
    if ((await toggle.count()) > 0) {
      await toggle.waitFor({ state: 'visible', timeout: 15_000 })
      if ((await toggle.getAttribute('aria-pressed')) !== 'true') {
        await toggle.click()
      }
      if (page.viewportSize().width >= 1024) {
        await page.locator('.code-workbench').first().waitFor({ state: 'visible', timeout: 15_000 })
      }
    }
    await settle(page)
  }

  for (const vp of [
    { width: 1440, height: 900 },
    { width: 1120, height: 820 },
  ]) {
    await page.setViewportSize(vp)
    const baseline = {}
    await setActiveAndWait({}, { 'data-custom-theme': null, 'data-layout-header': null })
    for (const collapsed of [false, true]) {
      await setRailCollapsed(page, collapsed)
      const { overlaps } = await inspectPageInvariants(page, `${vp.width}px no theme`, [])
      for (const o of overlaps) if (o.testId) baseline[o.testId] = Math.max(baseline[o.testId] ?? 0, o.area)
    }
    if (Object.keys(baseline).length > 0) {
      console.log(`${vp.width}px, without a theme, already under the window buttons (px²): ${JSON.stringify(baseline)}`)
    }
    for (const sidebarSide of ['left', 'right']) {
      for (const codePanel of ['right', 'left']) {
        await setActiveAndWait(
          {
            generalLayout: {
              sidebar: { side: sidebarSide, style: sidebarSide === 'right' ? 'floating' : 'docked' },
              header: 'compact',
              composer: { style: 'floating', width: 'wide' },
            },
            codeLayout: { codePanel },
          },
          {
            'data-layout-sidebar-side': sidebarSide === 'right' ? 'right' : null,
            'data-layout-code-panel': codePanel === 'left' ? 'left' : null,
            'data-layout-header': 'compact',
          },
        )

        for (const collapsed of [false, true]) {
          await setRailCollapsed(page, collapsed)
          const label = `${vp.width}px sb=${sidebarSide} code=${codePanel} collapsed=${collapsed}`
          const report = await inspectPageInvariants(page, label, failures, baseline)

          // Verify relative geometry
          if (sidebarSide === 'right') {
            if (!(report.boxes.sidebar.l >= report.boxes.canvas.r - 2)) {
              failures.push(`[${label}] sidebar not on right: ${JSON.stringify(report.boxes)}`)
            }
          } else {
            if (!(report.boxes.canvas.l >= report.boxes.sidebar.r - 2)) {
              failures.push(`[${label}] sidebar not on left: ${JSON.stringify(report.boxes)}`)
            }
          }

          if (codePanel === 'left') {
            if (!(report.boxes.workbench.r <= report.boxes.chatBody.l + 4)) {
              failures.push(`[${label}] code workbench not on left: ${JSON.stringify(report.boxes)}`)
            }
            if (report.domOrderChatBeforeWb !== true) {
              failures.push(`[${label}] DOM order changed when codePanel=left`)
            }
          } else {
            if (!(report.boxes.chatBody.r <= report.boxes.workbench.l + 4)) {
              failures.push(`[${label}] code workbench not on right: ${JSON.stringify(report.boxes)}`)
            }
          }

          // Verify compact header height = 40px and buttons fit
          if (Math.abs(report.boxes.header.h - 40) > 2) {
            failures.push(`[${label}] compact header height expected ~40px, got ${report.boxes.header.h}`)
          }
        }
      }
    }
  }

  // ---------------------------------------------------------------------------
  // 2. Isolated options: density compact vs comfortable, composer widths, 900px drawer
  // ---------------------------------------------------------------------------
  await page.setViewportSize({ width: 1440, height: 900 })
  await setRailCollapsed(page, false)

  const measureDensity = async (density) => {
    await setActiveAndWait(
      { generalLayout: { density } },
      { 'data-layout-density': density === 'normal' ? null : density },
    )
    return page.evaluate(() => {
      const link = document.querySelector('.project-navigation__hub-link')
      const cs = link ? getComputedStyle(link) : null
      const rect = link ? link.getBoundingClientRect() : null
      return {
        height: rect ? Math.round(rect.height) : 0,
        fontSize: cs ? cs.fontSize : null,
      }
    })
  }
  const compactMetrics = await measureDensity('compact')
  const normalMetrics = await measureDensity('normal')
  const comfortMetrics = await measureDensity('comfortable')
  if (compactMetrics.height < 28) {
    failures.push(`[density=compact] nav click target fell below 28px: ${compactMetrics.height}px`)
  }
  if (!(compactMetrics.height < normalMetrics.height && normalMetrics.height < comfortMetrics.height)) {
    failures.push(
      `[density] expected compact(${compactMetrics.height}) < normal(${normalMetrics.height}) < comfortable(${comfortMetrics.height})`,
    )
  }
  if (compactMetrics.fontSize !== normalMetrics.fontSize || comfortMetrics.fontSize !== normalMetrics.fontSize) {
    failures.push(
      `[density] fontSize changed unexpectedly: compact=${compactMetrics.fontSize} normal=${normalMetrics.fontSize} comfortable=${comfortMetrics.fontSize}`,
    )
  }

  // 900px drawer: sidebar side right vs left, ignores compact header & floating sidebar
  await page.setViewportSize({ width: 900, height: 800 })
  for (const sidebarSide of ['left', 'right']) {
    await setActiveAndWait(
      {
        generalLayout: {
          sidebar: { side: sidebarSide, style: 'floating' },
          header: 'compact',
          composer: { style: 'floating' },
        },
      },
      {
        'data-layout-sidebar-side': sidebarSide === 'right' ? 'right' : null,
        'data-layout-header': 'compact',
      },
    )
    const label = `900px drawer sb=${sidebarSide}`
    await inspectPageInvariants(page, label, failures)
    const mobileMetrics = await page.evaluate(() => {
      const trigger = document.querySelector('.workspace-navigation__mobile-trigger')
      const header = document.querySelector('.canvas-header')
      return {
        triggerLeft: trigger ? Math.round(trigger.getBoundingClientRect().left) : -1,
        triggerRight: trigger ? Math.round(trigger.getBoundingClientRect().right) : -1,
        headerH: header ? Math.round(header.getBoundingClientRect().height) : 0,
      }
    })
    if (sidebarSide === 'right' && mobileMetrics.triggerLeft < 450) {
      failures.push(`[${label}] mobile trigger did not move to right side: ${JSON.stringify(mobileMetrics)}`)
    }
    if (sidebarSide === 'left' && mobileMetrics.triggerLeft > 60) {
      failures.push(`[${label}] mobile trigger expected on left: ${JSON.stringify(mobileMetrics)}`)
    }
    if (mobileMetrics.headerH < 46) {
      failures.push(`[${label}] compact header should be ignored at <=900px, got ${mobileMetrics.headerH}px`)
    }
  }

  // Floating composer: "go to latest" stays above it, reachable by a click
  await page.setViewportSize({ width: 1440, height: 900 })
  for (const width of ['narrow', 'wide', 'full']) {
    await setActiveAndWait(
      { generalLayout: { composer: { style: 'floating', width } } },
      { 'data-layout-composer': 'floating' },
    )
    await page.waitForTimeout(200)
    const jump = await page.evaluate(() => {
      const button = document.createElement('button')
      button.className = 'chat__new-activity'
      button.textContent = 'Ir para o fim'
      document.querySelector('.canvas-stage > .chat > .chat__body').appendChild(button)
      const r = button.getBoundingClientRect()
      const composer = document.querySelector('.composer__surface').getBoundingClientRect()
      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)
      const out = { ok: hit === button, bottom: Math.round(r.bottom), composerTop: Math.round(composer.top) }
      button.remove()
      return out
    })
    if (!jump.ok || jump.bottom > jump.composerTop) {
      failures.push(`[composer floating ${width}] "go to latest" is under the composer: ${JSON.stringify(jump)}`)
    }
  }

  // Floating composer: the side panels of the conversation end above it
  const panelAboveComposer = (sel) =>
    page.evaluate((s) => {
      const panel = document.querySelector(s)
      if (!panel) return { ok: false, why: 'missing' }
      const r = panel.getBoundingClientRect()
      const composer = document.querySelector('.composer__surface').getBoundingClientRect()
      const hit = document.elementFromPoint(r.left + r.width / 2, r.bottom - 4)
      return { ok: panel.contains(hit) && r.bottom <= composer.top + 1, bottom: Math.round(r.bottom), composerTop: Math.round(composer.top) }
    }, sel)
  await setActiveAndWait(
    { generalLayout: { composer: { style: 'floating', width: 'full' } } },
    { 'data-layout-composer': 'floating' },
  )
  await page.locator('.chat-header-more-btn').first().click()
  await page.locator('[data-testid="workspace-files-drawer-toggle"]').click()
  await page.locator('[data-testid="workspace-files-drawer"]').waitFor({ state: 'visible', timeout: 10_000 })
  await page.waitForTimeout(300)
  const drawer = await panelAboveComposer('[data-testid="workspace-files-drawer"]')
  if (!drawer.ok) failures.push(`[composer floating] workspace files are under the composer: ${JSON.stringify(drawer)}`)
  await page.goto(`${server.url}/chats/${CODE_CONV_ID}/overview`, { waitUntil: 'domcontentloaded', timeout: 60_000 })
  await page.locator('.overview').waitFor({ state: 'visible', timeout: 20_000 })
  await page.waitForTimeout(700)
  const overview = await panelAboveComposer('.overview')
  if (!overview.ok) failures.push(`[composer floating] overview is under the composer: ${JSON.stringify(overview)}`)
  // Whatever the scroller shows (messages or the Scene) ends above the composer when scrolled to the end
  const endAboveComposer = async (what, sel) => {
    const end = await page.evaluate(async (s) => {
      const scroller = document.querySelector('.chat__body > .chat__scroll')
      const content = document.querySelector(s)
      if (!content) return { ok: false, why: 'missing' }
      scroller.scrollTop = scroller.scrollHeight
      await new Promise((r) => window.requestAnimationFrame(() => window.requestAnimationFrame(r)))
      // The whole footer counts: the status line, the queue or a permission request may sit above the composer
      const composerTop = Math.min(
        ...[...document.querySelector('.chat__foot').children].map((c) => c.getBoundingClientRect()).filter((r) => r.height > 0).map((r) => r.top),
      )
      const bottom = Math.max(...[...content.children].map((c) => c.getBoundingClientRect().bottom))
      return { ok: bottom <= composerTop + 1, bottom: Math.round(bottom), composerTop: Math.round(composerTop) }
    }, sel)
    if (!end.ok) failures.push(`[composer floating] the end of ${what} is under the composer: ${JSON.stringify(end)}`)
  }
  await page.setViewportSize({ width: 1440, height: 560 })
  await page.goto(`${server.url}/chats/${CHAT_CONV_ID}`, { waitUntil: 'domcontentloaded', timeout: 60_000 })
  await page.locator('.bubble--assistant').first().waitFor({ state: 'visible', timeout: 20_000 })
  await page.waitForTimeout(500)
  await endAboveComposer('the messages', '.chat__thread')
  await page.locator('.chat-header-more-btn').first().click()
  await page.locator('[data-testid="chat-view-scene"]').click()
  await page.locator('.scene-view').waitFor({ state: 'visible', timeout: 20_000 })
  await page.waitForTimeout(500)
  await endAboveComposer('the Scene', '.scene-view')
  await page.setViewportSize({ width: 1440, height: 900 })
  await openCodeWorkbench(page, server.url)

  // ---------------------------------------------------------------------------
  // 3. PaneSplitter pointer drag + ArrowLeft/ArrowRight on BOTH sides at 1440px
  // ---------------------------------------------------------------------------
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.evaluate(() => localStorage.removeItem('orin.layout.chatPaneWidth'))

  for (const codePanel of ['right', 'left']) {
    await setActiveAndWait(
      {
        generalLayout: { sidebar: { side: 'left', style: 'docked' } },
        codeLayout: { codePanel },
      },
      { 'data-layout-code-panel': codePanel === 'left' ? 'left' : null },
    )
    await setRailCollapsed(page, false)

    const readPaneWidth = () =>
      page.evaluate(() => {
        const main = document.querySelector('main.chat')
        return Number.parseInt(main?.style.getPropertyValue('--chat-pane-width') || '0', 10)
      })

    const splitter = page.locator('[data-testid="chat-workbench-splitter"]').first()
    await splitter.waitFor({ state: 'visible', timeout: 10_000 })

    // Keyboard arrows
    await splitter.focus()
    const w0 = await readPaneWidth()
    await page.keyboard.press('ArrowRight')
    const wAfterRight = await readPaneWidth()
    await page.keyboard.press('ArrowLeft')
    const wAfterLeft = await readPaneWidth()

    if (codePanel === 'right') {
      if (!(wAfterRight > w0 && wAfterLeft === w0)) {
        failures.push(`[splitter code=right keys] expected right>start and left==start: start=${w0} right=${wAfterRight} left=${wAfterLeft}`)
      }
    } else {
      if (!(wAfterRight < w0 && wAfterLeft === w0)) {
        failures.push(`[splitter code=left keys] expected right<start and left==start: start=${w0} right=${wAfterRight} left=${wAfterLeft}`)
      }
    }

    // Pointer drag (+60px to the right)
    const box = await splitter.boundingBox()
    if (!box) {
      failures.push(`[splitter code=${codePanel}] missing bounding box`)
    } else {
      const startW = await readPaneWidth()
      const cx = box.x + box.width / 2
      const cy = box.y + box.height / 2
      await page.mouse.move(cx, cy)
      await page.mouse.down()
      await page.mouse.move(cx + 60, cy, { steps: 4 })
      await page.mouse.up()
      await settle(page)
      const draggedW = await readPaneWidth()
      if (codePanel === 'right' && !(draggedW > startW + 30)) {
        failures.push(`[splitter code=right drag+60] expected width increase: start=${startW} dragged=${draggedW}`)
      }
      if (codePanel === 'left' && !(draggedW < startW - 30)) {
        failures.push(`[splitter code=left drag+60] expected width decrease: start=${startW} dragged=${draggedW}`)
      }
    }
    await page.evaluate(() => localStorage.removeItem('orin.layout.chatPaneWidth'))
  }

  // ---------------------------------------------------------------------------
  // 4. Switching scope never moves or resizes sidebar or header
  // ---------------------------------------------------------------------------
  revCounter += 1
  activePayload = makeActivePayload({
    generalLayout: {
      sidebar: { side: 'right', style: 'floating' },
      header: 'compact',
      density: 'compact',
    },
    chatLayout: {
      sidebar: { side: 'left', style: 'docked' },
      header: 'normal',
      composer: { style: 'floating', width: 'wide' },
    },
    codeLayout: {
      sidebar: { side: 'left', style: 'docked' },
      header: 'normal',
      codePanel: 'left',
    },
    revision: revCounter,
  })

  const measureShellRects = async (targetPath) => {
    await page.goto(`${server.url}${targetPath}`, { waitUntil: 'domcontentloaded', timeout: 60_000 })
    await page.locator('[data-testid="workspace-shell"]').first().waitFor({ state: 'visible', timeout: 20_000 })
    await page.waitForSelector('html[data-layout-sidebar-side="right"][data-layout-header="compact"]', { timeout: 15_000 })
    await settle(page)
    return page.evaluate(() => {
      const sb = document.querySelector('.workspace-shell > .workspace-navigation')?.getBoundingClientRect()
      const hd = document.querySelector('.canvas-header')?.getBoundingClientRect()
      return {
        scope: document.documentElement.getAttribute('data-theme-scope'),
        sb: sb ? [Math.round(sb.left), Math.round(sb.top), Math.round(sb.width), Math.round(sb.height)] : null,
        hd: hd ? [Math.round(hd.left), Math.round(hd.top), Math.round(hd.width), Math.round(hd.height)] : null,
      }
    })
  }

  const rHome = await measureShellRects('/')
  const rChat = await measureShellRects(`/chats/${CHAT_CONV_ID}`)
  const rCode = await measureShellRects(`/chats/${CODE_CONV_ID}`)
  const rPulse = await measureShellRects('/pulse')

  for (const [name, sample] of [
    ['chat', rChat],
    ['code', rCode],
    ['pulse', rPulse],
  ]) {
    for (let i = 0; i < 4; i += 1) {
      if (Math.abs((sample.sb?.[i] ?? -999) - (rHome.sb?.[i] ?? 0)) > 1) {
        failures.push(`[scope-stability ${name}] sidebar rect shifted: home=${JSON.stringify(rHome.sb)} ${name}=${JSON.stringify(sample.sb)}`)
      }
      if (Math.abs((sample.hd?.[i] ?? -999) - (rHome.hd?.[i] ?? 0)) > 1) {
        failures.push(`[scope-stability ${name}] header rect shifted: home=${JSON.stringify(rHome.hd)} ${name}=${JSON.stringify(sample.hd)}`)
      }
    }
  }

  await page.close()

  // ---------------------------------------------------------------------------
  // 5. Criterion 4: Per-item sidebar & header 0px geometry stability across
  //    modes with all 4 real presets and built-in as general and mode themes
  // ---------------------------------------------------------------------------
  const PRESET_SLUGS = ['manga', 'neon', 'pixel', 'aconchegante']
  const MIME_BY_EXT = { png: 'image/png', webp: 'image/webp', woff2: 'font/woff2' }
  const presetDetails = {}
  const presetFiles = {}
  for (const slug of PRESET_SLUGS) {
    const dir = path.resolve(process.cwd(), '../src/agentos/themes/presets', slug)
    const raw = fs.readFileSync(path.join(dir, 'theme.json'), 'utf8')
    const theme = JSON.parse(raw)
    const variants = ['dark', 'light'].filter((v) => theme.variants?.[v])
    const assets = {}
    const files = new Map()
    for (const name of fs.readdirSync(path.join(dir, 'assets'))) {
      const [sha, ext] = name.split('.')
      const data = fs.readFileSync(path.join(dir, 'assets', name))
      files.set(name, { data, contentType: MIME_BY_EXT[ext] ?? 'application/octet-stream' })
      assets[sha] = { kind: ext === 'woff2' ? 'font' : 'image', ext, mime: MIME_BY_EXT[ext] ?? 'application/octet-stream', name, bytes: data.length }
    }
    presetDetails[`preset:${slug}`] = {
      id: slug,
      ref: `preset:${slug}`,
      name: theme.name,
      author: theme.author ?? '',
      description: theme.description ?? '',
      variants,
      preview: {},
      etag: crypto.createHash('sha256').update(raw).digest('hex'),
      updated_at: '2026-12-23T00:00:00Z',
      has_draft: false,
      css: 'none',
      css_sha256: null,
      draft: null,
      theme,
      assets,
    }
    presetFiles[slug] = files
  }

  const scopeCombinations = [
    ['general=none', { general: null, chat: 'preset:manga', code: 'preset:neon', pulse: 'preset:pixel' }],
    ['general=aconchegante', { general: 'preset:aconchegante', chat: 'preset:manga', code: 'preset:neon', pulse: 'preset:pixel' }],
    ['general=manga', { general: 'preset:manga', chat: 'preset:aconchegante', code: 'builtin:dark', pulse: 'preset:pixel' }],
    ['general=pixel', { general: 'preset:pixel', chat: 'preset:neon', code: 'preset:aconchegante', pulse: 'builtin:dark' }],
    ['general=neon', { general: 'preset:neon', chat: 'builtin:dark', code: 'preset:pixel', pulse: 'preset:manga' }],
  ]

  let comboRefs = scopeCombinations[0][1]
  let comboRev = 1
  const comboPage = await browser.newPage({ viewport: { width: 1440, height: 900 }, colorScheme: 'dark' })
  await installEquivalenceMocks(comboPage)
  await comboPage.route('**/v1/themes/active', (route) => {
    const themes = {}
    for (const ref of Object.values(comboRefs)) {
      if (ref && presetDetails[ref]) themes[ref] = presetDetails[ref]
    }
    return route.fulfill({
      json: { revision: comboRev, use_theme_layout: true, refs: comboRefs, themes, missing: [] },
    })
  })
  await comboPage.route('**/v1/theme-presets/*/assets/*', (route) => {
    const parts = new URL(route.request().url()).pathname.split('/')
    const f = presetFiles[parts.at(-3)]?.get(parts.at(-1))
    return f ? route.fulfill({ status: 200, contentType: f.contentType, body: f.data }) : route.fulfill({ status: 404, body: '' })
  })

  // Warm up Code route once so `isDeveloperMode` sidebar CTA state is identical across all measured routes
  await comboPage.goto(`${server.url}/chats/${CODE_CONV_ID}`, { waitUntil: 'domcontentloaded', timeout: 60_000 })
  await comboPage.locator('[data-testid="workspace-shell"]').first().waitFor({ state: 'visible', timeout: 20_000 })
  await settle(comboPage)

  for (const [comboLabel, refs] of scopeCombinations) {
    comboRefs = refs
    comboRev += 1
    // Reload / once per combo to apply the new active payload cleanly
    await comboPage.goto(`${server.url}/chats/${CODE_CONV_ID}`, { waitUntil: 'domcontentloaded', timeout: 60_000 })
    await comboPage.locator('[data-testid="workspace-shell"]').first().waitFor({ state: 'visible', timeout: 20_000 })
    await settle(comboPage)

    for (const width of [1440, 1120]) {
      await comboPage.setViewportSize({ width, height: 900 })
      let baseline = null
      for (const [scopeName, targetUrl] of [
        ['general', '/'],
        ['chat', `/chats/${CHAT_CONV_ID}`],
        ['code', `/chats/${CODE_CONV_ID}`],
        ['pulse', '/pulse'],
        ['general-return', '/'],
      ]) {
        await comboPage.evaluate((u) => {
          history.pushState({}, '', u)
          dispatchEvent(new PopStateEvent('popstate'))
        }, targetUrl)
        const expectedScope = scopeName === 'general-return' ? 'general' : scopeName
        await comboPage.waitForFunction(
          (sc) => document.documentElement.getAttribute('data-theme-scope') === sc,
          expectedScope,
          { timeout: 15_000 },
        )
        await settle(comboPage)

        const geom = await comboPage.evaluate(() => {
          const box = (el) => {
            const r = el.getBoundingClientRect()
            return [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)].join(',')
          }
          const out = {}
          const sidebar = document.querySelector('.workspace-shell > .workspace-navigation')
          if (sidebar) out.sidebar = box(sidebar)
          const sideHeader = document.querySelector('header.project-navigation__header')
          if (sideHeader) out.sideHeader = box(sideHeader)
          const header = document.querySelector('header.canvas-header')
          if (header) out.header = box(header)
          // Boxes hide a font change, which moves the text inside them and resizes the header buttons
          if (sidebar) out.sidebarFont = getComputedStyle(sidebar).fontFamily
          if (header) out.headerFont = getComputedStyle(header).fontFamily
          for (const el of document.querySelectorAll('.workspace-navigation a, .workspace-navigation button')) {
            const text = (el.textContent ?? '').trim()
            if (['Nova conversa', 'Início', 'Pipelines', 'Biblioteca', 'Configurações'].includes(text) && el.getBoundingClientRect().width > 0) {
              out[text] ??= box(el)
              const range = document.createRange()
              range.selectNodeContents(el)
              const rect = range.getBoundingClientRect()
              out[`${text} (texto)`] ??= [rect.x, rect.width].map((n) => n.toFixed(1)).join(',')
            }
          }
          return out
        })

        if (!baseline) {
          baseline = geom
        } else {
          for (const [key, val] of Object.entries(baseline)) {
            if (geom[key] !== val) {
              failures.push(`[c4-mode-measures ${comboLabel} ${width}px ${scopeName}] ${key} shifted: general=${val} ${scopeName}=${geom[key]}`)
            }
          }
        }
      }
    }
  }
  await comboPage.close()

  if (failures.length > 0) {
    console.error(`theme-layout.mjs FAILED (${failures.length} issues):`)
    for (const f of failures) console.error(`  - ${f}`)
    process.exitCode = 1
  } else {
    console.log(
      'theme-layout.mjs OK: 1440/1120/900px matrix (sidebar side x code panel x rail open/collapsed), desktop titlebar clearance, density, splitter drag+arrows both sides, scope stability, 0px per-item mode measures across all presets/built-in, and footer hit-tests passed.',
    )
  }
} finally {
  await browser.close()
  await server.stop()
}
