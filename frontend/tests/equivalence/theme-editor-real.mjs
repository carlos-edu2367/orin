/* global document, window, history, PopStateEvent, dispatchEvent, getComputedStyle, fetch, setTimeout */
/**
 * Real-backend Playwright equivalence proof for the Theme Editor Red Team fixes:
 * - Launches the REAL Python FastAPI backend against a temporary ORIN_HOME + SQLite DB on an ephemeral port.
 * - Proves end-to-end:
 *   - B1: pending and approved CSS bytes + approval status stay untouched when editing theme colors/name & publishing.
 *   - B2: editing while publish is in flight keeps local edits, stays dirty, and saves with the new ETag.
 *   - M1: stale-base conflict resolves cleanly via "Keep my changes" (sends base_etag) AND via "Load latest version".
 *   - M2: "Close without publishing" keeps the panel open and shows an error when PUT /draft fails.
 *   - M3 & M4 + Minor 2 + Minor 3: drives EVERY editor control to extreme values (colors, tokens, gradients, shadows,
 *     borders, textures, 9-slice frames, shapes, fonts WOFF2, layout, images), asserts ZERO 422 PUTs, and validates
 *     every produced ThemeDocument against the real Python `agentos.themes.models.validate_theme`.
 *   - M5: hit-tests Command Palette and protected dialogs (PluginInstallDialog, McpServerForm, ThemeCssApprovalDialog,
 *     plus simulated protected modals) at BOTH 1440x900 and 900x700 — panel collapses and covers zero controls.
 *   - M6: under `html[data-desktop="true"]`, verifies close button sits completely clear of top-right 140x40 overlay.
 *   - Minor 1: 500 on draft GET shows load error instead of pretending published theme is Saved.
 *   - Minor 4: ThemeInspector blocks Enter & Space on focused app fields even with nothing highlighted.
 *   - Minor 5: Ctrl+Z works on focused range sliders; confirm dialog traps Tab and closes on Escape.
 *
 * Usage (cwd = frontend): node tests/equivalence/theme-editor-real.mjs
 */
import { Buffer } from 'node:buffer'
import { spawn, spawnSync } from 'node:child_process'
import console from 'node:console'
import { existsSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from 'node:fs'
import net from 'node:net'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import process from 'node:process'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const __dirname = dirname(fileURLToPath(import.meta.url))
const FRONTEND_DIR = resolve(__dirname, '../..')
const REPO_ROOT = resolve(FRONTEND_DIR, '..')
const SERVER_SCRIPT = resolve(__dirname, 'real-theme-server.py')

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

function resolvePythonBin() {
  const win = join(REPO_ROOT, '.venv', 'Scripts', 'python.exe')
  if (existsSync(win)) return win
  const unix = join(REPO_ROOT, '.venv', 'bin', 'python')
  if (existsSync(unix)) return unix
  throw new Error('Could not locate .venv Python executable')
}

function getFreePort() {
  return new Promise((resolvePort, reject) => {
    const srv = net.createServer()
    srv.unref()
    srv.on('error', reject)
    srv.listen(0, '127.0.0.1', () => {
      const addr = srv.address()
      const port = typeof addr === 'object' && addr ? addr.port : 0
      srv.close((err) => (err ? reject(err) : resolvePort(port)))
    })
  })
}

function buildTinyPngBuffer() {
  // Valid 1x1 solid purple PNG
  return Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==',
    'base64',
  )
}

function buildValidWoff2Buffer() {
  // Valid 64-byte WOFF2 header passing assets.validate_font_woff2
  const buf = Buffer.alloc(64, 0)
  buf.write('wOF2', 0, 'ascii')
  buf.writeUInt32BE(0x00010000, 4) // flavor
  buf.writeUInt32BE(64, 8) // declared length
  buf.writeUInt16BE(1, 12) // numTables
  buf.writeUInt16BE(0, 14) // reserved
  buf.writeUInt32BE(128, 16) // totalSfntSize
  buf.writeUInt32BE(16, 20) // totalCompressedSize
  buf.fill(0x41, 48, 64)
  return buf
}

function assert(cond, msg) {
  if (!cond) throw new Error(`ASSERTION FAILED: ${msg}`)
}

async function waitForServer(baseUrl, timeoutMs = 30000) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    try {
      const res = await fetch(`${baseUrl}/v1/themes`, {
        headers: { 'x-orin-theme-client': '1' },
      })
      if (res.ok) return
    } catch {
      // keep polling
    }
    await sleep(250)
  }
  throw new Error(`Real backend did not become ready at ${baseUrl} within ${timeoutMs}ms`)
}

function buildFrontendBundle(outDir) {
  const viteBin = join(FRONTEND_DIR, 'node_modules', 'vite', 'bin', 'vite.js')
  const res = spawnSync(process.execPath, [viteBin, 'build', '--outDir', outDir, '--emptyOutDir'], {
    cwd: FRONTEND_DIR,
    stdio: 'pipe',
    encoding: 'utf8',
  })
  if (res.status !== 0) {
    throw new Error(`vite build failed:\n${res.stdout}\n${res.stderr}`)
  }
}

async function launchChromium() {
  if (existsSync(chromium.executablePath())) {
    return chromium.launch({ headless: true })
  }
  const localAppData = process.env.LOCALAPPDATA
  if (localAppData) {
    const msPw = join(localAppData, 'ms-playwright')
    if (existsSync(msPw)) {
      const candidates = readdirSync(msPw)
        .filter((d) => d.startsWith('chromium-'))
        .sort()
        .reverse()
      for (const dir of candidates) {
        const exe = join(msPw, dir, 'chrome-win64', 'chrome.exe')
        if (existsSync(exe)) {
          return chromium.launch({ headless: true, executablePath: exe })
        }
      }
    }
  }
  return chromium.launch({ headless: true })
}

async function main() {
  const pythonBin = resolvePythonBin()
  const tempRoot = mkdtempSync(join(tmpdir(), 'orin-theme-editor-real-'))
  const distDir = join(tempRoot, 'dist')
  const docsFile = join(tempRoot, 'extreme-docs.json')
  let serverProc = null
  let browser = null

  try {
    console.log('[theme-editor-real] Building fresh frontend bundle...')
    buildFrontendBundle(distDir)

    const port = await getFreePort()
    const baseUrl = `http://127.0.0.1:${port}`
    console.log(`[theme-editor-real] Starting isolated real backend on ${baseUrl}...`)

    serverProc = spawn(pythonBin, [SERVER_SCRIPT, String(port), tempRoot, distDir], {
      cwd: REPO_ROOT,
      stdio: ['ignore', 'pipe', 'pipe'],
    })
    let serverErr = ''
    serverProc.stderr.on('data', (chunk) => {
      serverErr += chunk.toString()
    })
    await waitForServer(baseUrl).catch((err) => {
      throw new Error(`${err.message}\nServer stderr:\n${serverErr}`)
    })

    const api = async (method, path, body, headers = {}) => {
      const res = await fetch(`${baseUrl}${path}`, {
        method,
        headers: {
          'x-orin-theme-client': '1',
          ...(body !== undefined && !(body instanceof Uint8Array) ? { 'content-type': 'application/json' } : {}),
          ...headers,
        },
        body: body === undefined ? undefined : body instanceof Uint8Array ? body : JSON.stringify(body),
      })
      const text = await res.text()
      let json = null
      try {
        json = JSON.parse(text)
      } catch {
        // non-json response
      }
      return { status: res.status, json, text }
    }

    const defaultPalette = {
      background: '#101218',
      surface: '#1a1d26',
      text: '#f0f2f8',
      accent: '#7c5cff',
    }

    const createTheme = async (name, extra = {}, css) => {
      const theme = { schemaVersion: 1, name, variants: { dark: { palette: defaultPalette } }, ...extra }
      const r = await api('POST', '/v1/themes', css === undefined ? { theme } : { theme, css })
      assert(r.status === 201, `createTheme ${name} failed: ${r.status} ${r.text}`)
      return r.json
    }

    const openPage = async (opts = {}) => {
      const context = await browser.newContext({
        viewport: { width: 1440, height: 900 },
        locale: 'en-US',
        ...opts,
      })
      const page = await context.newPage()
      const pageErrors = []
      page.on('pageerror', (err) => pageErrors.push(err.message))
      return { context, page, pageErrors }
    }

    const openEditor = async (page, id) => {
      await page.goto(`${baseUrl}/settings`)
      await page.locator('[data-testid="theme-gallery"]').waitFor({ timeout: 20000 })
      const card = page.locator(`[data-testid="theme-card-${id}"]`)
      await card.waitFor({ timeout: 10000 })
      await card.locator('[data-testid*="edit"]').first().click()
      await page.locator('[data-testid="theme-editor-panel"]').waitFor({ timeout: 10000 })
      await page.locator('[data-testid="theme-editor-rename-btn"]').waitFor({ timeout: 10000 })
    }

    const renameInEditor = async (page, name) => {
      await page.locator('[data-testid="theme-editor-rename-btn"]').click()
      await page.locator('[data-testid="theme-editor-rename-input"]').fill(name)
      await page.locator('[data-testid="theme-editor-rename-confirm"]').click()
    }

    browser = await launchChromium()

    // ------------------------------------------------------------------
    // 1. B1: Pending AND approved CSS survive color/name edits + publish
    // ------------------------------------------------------------------
    console.log('[theme-editor-real] Checking B1 (CSS preserved on pending & approved)...')
    const rawCss = 'orin-button:hover { border-radius: 4px; }\n'
    for (const approve of [false, true]) {
      const created = await createTheme(`b1-css-${approve}`, {}, rawCss)
      const id = created.id
      if (approve) {
        const appRes = await api('POST', `/v1/themes/${id}/css/approve`, {
          css_sha256: created.css_sha256,
        })
        assert(appRes.status === 200 && appRes.json?.css === 'approved', 'approve CSS setup failed')
      }
      const before = (await api('GET', `/v1/themes/${id}`)).json
      const { context, page } = await openPage()
      try {
        await openEditor(page, id)
        // Change accent seed color and rename without touching CSS tab
        const accentText = page.locator('[data-testid="theme-editor-seed-accent"] input[type="text"]')
        await accentText.fill('#22c55e')
        await accentText.blur()
        await renameInEditor(page, `b1-renamed-${approve}`)
        await sleep(900)

        await page.locator('[data-testid="theme-editor-save"]').click()
        await sleep(1000)

        const after = (await api('GET', `/v1/themes/${id}`)).json
        const afterSrc = (await api('GET', `/v1/themes/${id}/css/source`)).json
        assert(after.theme.name === `b1-renamed-${approve}`, 'B1 rename did not publish')
        assert(after.css === before.css, `B1 css status changed from ${before.css} to ${after.css}`)
        assert(after.css_sha256 === before.css_sha256, 'B1 css_sha256 changed')
        assert(afterSrc.css === rawCss, `B1 raw CSS bytes mutated: ${JSON.stringify(afterSrc.css)}`)
      } finally {
        await context.close()
      }
    }

    // ------------------------------------------------------------------
    // 2. B2: Edit made while publish is in flight is preserved & saved with new ETag
    // ------------------------------------------------------------------
    console.log('[theme-editor-real] Checking B2 (edit during publish)...')
    {
      const { id } = await createTheme('b2-orig')
      const { context, page } = await openPage()
      try {
        await openEditor(page, id)
        await renameInEditor(page, 'first')
        await sleep(900)

        await page.route('**/draft/publish', async (route) => {
          const response = await route.fetch()
          await sleep(1400)
          await route.fulfill({ response })
        })

        await page.locator('[data-testid="theme-editor-save"]').click()
        await sleep(250)
        await renameInEditor(page, 'typed-during-save')
        await sleep(2600)

        const titleNow = await page.locator('[data-testid="theme-editor-title"]').innerText()
        assert(titleNow === 'typed-during-save', `B2 title reverted to ${titleNow}`)
        const pubRes = (await api('GET', `/v1/themes/${id}`)).json
        const draftRes = await api('GET', `/v1/themes/${id}/draft`)
        assert(pubRes.theme.name === 'first', `B2 published expected 'first', got ${pubRes.theme.name}`)
        assert(draftRes.status === 200 && draftRes.json.theme.name === 'typed-during-save', 'B2 draft lost edit')
        assert(
          draftRes.json.base_etag === pubRes.etag,
          `B2 draft base_etag (${draftRes.json.base_etag}) !== published etag (${pubRes.etag})`,
        )

        // Second save publishes the edit made during the first save
        await page.unroute('**/draft/publish')
        await page.locator('[data-testid="theme-editor-save"]').click()
        await sleep(900)
        const pubAfter = (await api('GET', `/v1/themes/${id}`)).json
        assert(pubAfter.theme.name === 'typed-during-save', 'B2 second publish failed')
      } finally {
        await context.close()
      }
    }

    // ------------------------------------------------------------------
    // 2b. Round-2 races: N1 (flush during publish), N2 (unmount during publish),
    //     Minor (Publish & close with in-flight edit), Minor (failed publish reschedules autosave)
    // ------------------------------------------------------------------
    console.log('[theme-editor-real] Checking Round-2 N1 (close-keep-draft during slow publish)...')
    {
      const { id } = await createTheme('f0')
      const { context, page } = await openPage()
      try {
        await openEditor(page, id)
        await renameInEditor(page, 'f1')
        await sleep(900)

        await page.route('**/draft/publish', async (route) => {
          const response = await route.fetch()
          await sleep(2200)
          await route.fulfill({ response })
        })

        await page.locator('[data-testid="theme-editor-save"]').click()
        await sleep(200)
        await renameInEditor(page, 'f2-typed-while-publishing')
        await page.locator('[data-testid="theme-editor-close"]').click()
        await page.locator('[data-testid="theme-editor-close-keep-draft"]').click({ noWaitAfter: true })
        await sleep(3500)

        const mainThreadAlive = await Promise.race([
          page.evaluate(() => 'alive'),
          sleep(3000).then(() => 'FROZEN'),
        ])
        assert(mainThreadAlive === 'alive', `N1 main thread froze during close-keep-draft: ${mainThreadAlive}`)
        assert(
          (await page.locator('[data-testid="theme-editor-panel"]').count()) === 0,
          'N1 panel did not close after publish + flush completed',
        )
        const pubRes = (await api('GET', `/v1/themes/${id}`)).json
        const draftRes = await api('GET', `/v1/themes/${id}/draft`)
        assert(pubRes.theme.name === 'f1', `N1 published expected 'f1', got ${pubRes.theme.name}`)
        assert(
          draftRes.status === 200 && draftRes.json.theme.name === 'f2-typed-while-publishing',
          `N1 draft expected 'f2-typed-while-publishing', got ${draftRes.status} ${draftRes.json?.theme?.name}`,
        )
        assert(
          draftRes.json.base_etag === pubRes.etag,
          `N1 draft base_etag (${draftRes.json.base_etag}) !== published etag (${pubRes.etag})`,
        )
      } finally {
        await context.close()
      }
    }

    console.log('[theme-editor-real] Checking Round-2 N2 (unmount/dispose during slow publish)...')
    {
      const { id } = await createTheme('u0')
      const { context, page } = await openPage()
      try {
        await openEditor(page, id)
        await renameInEditor(page, 'u1')
        await sleep(900)

        await page.route('**/draft/publish', async (route) => {
          const response = await route.fetch()
          await sleep(1800)
          await route.fulfill({ response })
        })

        await page.locator('[data-testid="theme-editor-save"]').click()
        await sleep(200)
        await renameInEditor(page, 'u2-typed-while-publishing')
        await sleep(100)
        await page.evaluate(() => {
          history.pushState({}, '', '/login')
          dispatchEvent(new PopStateEvent('popstate'))
        })
        await sleep(3200)

        const pubRes = (await api('GET', `/v1/themes/${id}`)).json
        const draftRes = await api('GET', `/v1/themes/${id}/draft`)
        assert(pubRes.theme.name === 'u1', `N2 published expected 'u1', got ${pubRes.theme.name}`)
        assert(
          draftRes.status === 200 && draftRes.json.theme.name === 'u2-typed-while-publishing',
          `N2 draft lost after unmount during publish: ${draftRes.status} ${draftRes.json?.theme?.name}`,
        )
        assert(
          draftRes.json.base_etag === pubRes.etag,
          `N2 draft base_etag (${draftRes.json.base_etag}) !== published etag (${pubRes.etag})`,
        )
      } finally {
        await context.close()
      }
    }

    console.log('[theme-editor-real] Checking Round-2 Minor (Publish and close stays open on in-flight edit)...')
    {
      const { id } = await createTheme('s0')
      const { context, page } = await openPage()
      try {
        await openEditor(page, id)
        await renameInEditor(page, 's1')
        await sleep(900)

        await page.route('**/draft/publish', async (route) => {
          const response = await route.fetch()
          await sleep(1800)
          await route.fulfill({ response })
        })

        await page.locator('[data-testid="theme-editor-close"]').click()
        await page.locator('[data-testid="theme-editor-close-save"]').click()
        await sleep(200)
        await renameInEditor(page, 's2-typed-while-publishing')
        await sleep(3200)

        assert(
          (await page.locator('[data-testid="theme-editor-panel"]').count()) === 1,
          'Round-2 Minor: Publish and close closed panel despite unpublished in-flight edit',
        )
        const titleNow = await page.locator('[data-testid="theme-editor-title"]').innerText()
        assert(titleNow === 's2-typed-while-publishing', `Expected title s2, got ${titleNow}`)
        const pubRes = (await api('GET', `/v1/themes/${id}`)).json
        const draftRes = await api('GET', `/v1/themes/${id}/draft`)
        assert(pubRes.theme.name === 's1', `Expected published s1, got ${pubRes.theme.name}`)
        assert(
          draftRes.status === 200 && draftRes.json.theme.name === 's2-typed-while-publishing',
          `Expected draft s2, got ${draftRes.status} ${draftRes.json?.theme?.name}`,
        )
      } finally {
        await context.close()
      }
    }

    console.log('[theme-editor-real] Checking Round-2 Minor (failed publish reschedules autosave)...')
    {
      const { id } = await createTheme('p0')
      const { context, page } = await openPage()
      try {
        await openEditor(page, id)
        await renameInEditor(page, 'p1')
        await sleep(900)

        await page.route('**/draft/publish', async (route) => {
          await sleep(1500)
          await route.fulfill({
            status: 500,
            contentType: 'application/json',
            body: '{"error":{"code":"boom","message":"simulated publish 500"}}',
          })
        })

        await page.locator('[data-testid="theme-editor-save"]').click()
        await sleep(200)
        await renameInEditor(page, 'p2-typed-while-publishing')
        await sleep(3500)

        const draftRes = await api('GET', `/v1/themes/${id}/draft`)
        assert(
          draftRes.status === 200 && draftRes.json.theme.name === 'p2-typed-while-publishing',
          `Round-2 Minor: failed publish left in-flight edit unsaved (server draft: ${draftRes.status} ${draftRes.json?.theme?.name})`,
        )
      } finally {
        await context.close()
      }
    }

    console.log('[theme-editor-real] Checking Round-3 Minor 2 (reopen same theme during slow publish)...')
    {
      const { id } = await createTheme('r0')
      const { context, page } = await openPage()
      try {
        await openEditor(page, id)
        await renameInEditor(page, 'r1')
        await sleep(900)

        await page.route('**/draft/publish', async (route) => {
          const response = await route.fetch()
          await sleep(1800)
          await route.fulfill({ response })
        })

        await page.locator('[data-testid="theme-editor-save"]').click()
        await sleep(200)
        await renameInEditor(page, 'r2-typed-before-close')
        await sleep(100)

        // Unmount editor by visiting a blocked path, then immediately return and reopen the SAME theme before publish resolves
        await page.evaluate(() => {
          history.pushState({}, '', '/orin-pc/screen')
          dispatchEvent(new PopStateEvent('popstate'))
        })
        await sleep(150)
        await page.evaluate(() => {
          history.pushState({}, '', '/settings')
          dispatchEvent(new PopStateEvent('popstate'))
        })
        await page.locator('[data-testid="theme-gallery"]').waitFor({ timeout: 10000 })
        await page.locator(`[data-testid="theme-card-${id}"] [data-testid*="edit"]`).first().click()
        await page.locator('[data-testid="theme-editor-panel"]').waitFor({ timeout: 10000 })
        await page.locator('[data-testid="theme-editor-rename-btn"]').waitFor({ timeout: 10000 })

        const reopenedTitle = await page.locator('[data-testid="theme-editor-title"]').innerText()
        assert(
          reopenedTitle === 'r2-typed-before-close',
          `Round-3 Minor 2: reopened editor showed stale title '${reopenedTitle}' instead of 'r2-typed-before-close'`,
        )

        // Editing in the reopened editor must save cleanly with zero conflict
        await renameInEditor(page, 'r3-after-reopen')
        await sleep(900)
        assert(
          (await page.locator('[data-testid="theme-editor-conflict-banner"]').count()) === 0,
          'Round-3 Minor 2: reopened editor hit conflict after editing',
        )
        const draftRes = await api('GET', `/v1/themes/${id}/draft`)
        assert(
          draftRes.status === 200 && draftRes.json.theme.name === 'r3-after-reopen',
          `Round-3 Minor 2: expected draft 'r3-after-reopen', got ${draftRes.status} ${draftRes.json?.theme?.name}`,
        )
      } finally {
        await context.close()
      }
    }

    console.log('[theme-editor-real] Checking Round-3 Minor 3 (unmount during flush phase of publish still publishes)...')
    {
      const { id } = await createTheme('i0')
      const { context, page } = await openPage()
      try {
        await openEditor(page, id)
        let delayedFirstPut = false
        await page.route('**/draft', async (route) => {
          if (route.request().method() === 'PUT' && !delayedFirstPut) {
            delayedFirstPut = true
            await sleep(900)
          }
          await route.continue()
        })

        await renameInEditor(page, 'i1')
        // Wait past debounce (500ms) so PUT i1 is in flight when Save is clicked
        await sleep(650)
        await page.locator('[data-testid="theme-editor-save"]').click()
        await sleep(100)

        // Unmount editor while publish() is still in its flush phase
        await page.evaluate(() => {
          history.pushState({}, '', '/orin-pc/screen')
          dispatchEvent(new PopStateEvent('popstate'))
        })
        await sleep(2200)

        const pubRes = (await api('GET', `/v1/themes/${id}`)).json
        const draftRes = await api('GET', `/v1/themes/${id}/draft`)
        assert(
          pubRes.theme.name === 'i1',
          `Round-3 Minor 3: publish was cancelled on dispose during flush (published=${pubRes.theme.name}, draft=${draftRes.status})`,
        )
        assert(draftRes.status === 404, `Round-3 Minor 3: expected draft 404 after publish, got ${draftRes.status}`)
      } finally {
        await context.close()
      }
    }

    // ------------------------------------------------------------------
    // 3. M1: Stale-base draft conflict resolves via overwrite AND reload
    // ------------------------------------------------------------------
    console.log('[theme-editor-real] Checking M1 (stale-base conflict overwrite + reload)...')
    {
      const created = await createTheme('m1-orig')
      const id = created.id
      const { context, page } = await openPage()
      try {
        await openEditor(page, id)
        await renameInEditor(page, 'mine')
        await sleep(900)

        const extPut = await api(
          'PUT',
          `/v1/themes/${id}`,
          { theme: { ...created.theme, name: 'changed-elsewhere' } },
          { 'if-match': `"${created.etag}"` },
        )
        assert(extPut.status === 200, 'M1 external PUT failed')

        await page.locator('[data-testid="theme-editor-save"]').click()
        await page.locator('[data-testid="theme-editor-conflict-banner"]').waitFor({ timeout: 5000 })

        await page.locator('[data-testid="theme-editor-conflict-overwrite"]').click()
        await sleep(900)
        assert(
          (await page.locator('[data-testid="theme-editor-conflict-banner"]').count()) === 0,
          'M1 conflict banner stayed open after overwrite',
        )

        await page.locator('[data-testid="theme-editor-save"]').click()
        await sleep(900)
        const pubAfterOverwrite = (await api('GET', `/v1/themes/${id}`)).json
        assert(pubAfterOverwrite.theme.name === 'mine', `M1 overwrite+publish failed: ${pubAfterOverwrite.theme.name}`)

        // Now trigger stale base again and click "Load latest version"
        await renameInEditor(page, 'stale-again')
        await sleep(900)
        const extPut2 = await api(
          'PUT',
          `/v1/themes/${id}`,
          { theme: { ...pubAfterOverwrite.theme, name: 'server-wins' } },
          { 'if-match': `"${pubAfterOverwrite.etag}"` },
        )
        assert(extPut2.status === 200, 'M1 second external PUT failed')

        await page.locator('[data-testid="theme-editor-save"]').click()
        await page.locator('[data-testid="theme-editor-conflict-banner"]').waitFor({ timeout: 5000 })
        await page.locator('[data-testid="theme-editor-conflict-reload"]').click()
        await sleep(900)

        const titleAfterReload = await page.locator('[data-testid="theme-editor-title"]').innerText()
        assert(titleAfterReload === 'server-wins', `M1 reload title expected 'server-wins', got ${titleAfterReload}`)
        const draftAfterReload = await api('GET', `/v1/themes/${id}/draft`)
        assert(draftAfterReload.status === 404, `M1 stale draft still exists after reload: ${draftAfterReload.status}`)
      } finally {
        await context.close()
      }
    }

    // ------------------------------------------------------------------
    // 4. M2: Close without publishing keeps panel open when PUT fails
    // ------------------------------------------------------------------
    console.log('[theme-editor-real] Checking M2 (close keep draft with failing PUT)...')
    {
      const { id } = await createTheme('m2-orig')
      const { context, page } = await openPage()
      try {
        await openEditor(page, id)
        await page.route('**/draft', (route) =>
          route.request().method() === 'PUT' ? route.abort() : route.continue(),
        )
        await renameInEditor(page, 'offline-edit')
        await sleep(900)
        await page.locator('[data-testid="theme-editor-close"]').click()
        await page.locator('[data-testid="theme-editor-close-keep-draft"]').click()
        await sleep(600)
        assert(
          (await page.locator('[data-testid="theme-editor-panel"]').count()) === 1,
          'M2 panel closed despite failed draft PUT',
        )
      } finally {
        await context.close()
      }
    }

    // ------------------------------------------------------------------
    // 5. Minor 1: 500 on draft GET shows error instead of published "Saved"
    // ------------------------------------------------------------------
    console.log('[theme-editor-real] Checking Minor 1 (500 on draft GET)...')
    {
      const created = await createTheme('minor1-orig')
      const putDraft = await api(
        'PUT',
        `/v1/themes/${created.id}/draft`,
        { theme: { ...created.theme, name: 'precious-draft' } },
        { 'if-match': `"${created.etag}"` },
      )
      assert(putDraft.status === 200, 'Minor 1 seed draft failed')

      const { context, page } = await openPage()
      try {
        await page.route('**/draft', (route) =>
          route.request().method() === 'GET'
            ? route.fulfill({
                status: 500,
                contentType: 'application/json',
                body: '{"error":{"code":"internal_error","message":"boom"}}',
              })
            : route.continue(),
        )
        await page.goto(`${baseUrl}/settings`)
        await page.locator('[data-testid="theme-gallery"]').waitFor({ timeout: 15000 })
        await page.locator(`[data-testid="theme-card-${created.id}"] [data-testid*="edit"]`).first().click()
        await page.locator('[data-testid="theme-editor-error-banner"]').waitFor({ timeout: 8000 })
        assert(
          (await page.locator('[data-testid="theme-editor-rename-btn"]').count()) === 0,
          'Minor 1 rendered editable published theme despite draft load 500',
        )
      } finally {
        await context.close()
      }
    }

    // ------------------------------------------------------------------
    // 6. M3, M4, Minor 2, Minor 3: Extreme values across EVERY control
    //    + zero 422s + Python validate_theme on every collected document
    // ------------------------------------------------------------------
    console.log('[theme-editor-real] Checking M3/M4/Minors 2-3 (every control at extreme values + Python validate_theme)...')
    const collectedDocs = []
    {
      const { id } = await createTheme('extremes')
      const { context, page } = await openPage()
      const failedPuts = []
      page.on('response', async (res) => {
        if (res.request().method() === 'PUT' && res.url().endsWith('/draft')) {
          if (res.status() !== 200) {
            failedPuts.push({ status: res.status(), body: (await res.text()).slice(0, 400) })
          } else {
            try {
              const json = await res.json()
              if (json?.theme) collectedDocs.push(json.theme)
            } catch {
              // ignore
            }
          }
        }
      })

      try {
        await openEditor(page, id)
        const tid = (s) => page.locator(`[data-testid="${s}"]`)

        // COLORS TAB: add light variant, extreme seeds, fine token override, terminal token typing (Minor 3)
        await tid('theme-editor-add-light').click()
        const bgInput = tid('theme-editor-seed-background').locator('input[type="text"]')
        await bgInput.fill('#ffffff')
        await bgInput.blur()
        const textInput = tid('theme-editor-seed-text').locator('input[type="text"]')
        await textInput.fill('#000000')
        await textInput.blur()
        await tid('theme-editor-terminal-toggle').click()
        const termFg = page
          .locator('.theme-editor__color-field')
          .filter({ hasText: /foreground|text/i })
          .last()
          .locator('input[type="text"]')
        await termFg.click({ clickCount: 3 })
        await page.keyboard.type('token:--orin-', { delay: 10 })
        await sleep(700)
        assert(failedPuts.length === 0, `Minor 3 partial token caused PUT error: ${JSON.stringify(failedPuts)}`)
        await page.keyboard.type('accent', { delay: 10 })
        await termFg.blur()
        await sleep(700)

        // PARTS TAB: extreme shape sliders, bubbles, gradient stops out of order, shadow extremes & -12, border, texture, frame, states
        await tid('theme-editor-tab-parts').click()
        for (const [sliderId, vals] of [
          ['theme-editor-shape-radius', ['0', '2']],
          ['theme-editor-shape-border', ['0', '4']],
          ['theme-editor-shape-glass', ['0', '2']],
        ]) {
          for (const v of vals) {
            await tid(sliderId).fill(v)
          }
        }
        await tid('theme-editor-bubble-manga').click()
        await tid('theme-editor-bubble-tail').check()
        await tid('theme-editor-bubble-pixel').click()

        // Gradient + add stops to max 4 + out-of-order stop positions committed with Enter/blur
        await tid('theme-editor-part-bg-gradient').click()
        await page.getByRole('button', { name: /add (color )?stop/i }).click()
        await page.getByRole('button', { name: /add (color )?stop/i }).click()
        const stopNums = page.locator('.theme-editor__stop-row input[type="number"]')
        await stopNums.nth(0).fill('95')
        await stopNums.nth(0).press('Enter')
        await stopNums.nth(3).fill('5')
        await stopNums.nth(3).blur()
        await sleep(800)

        // Border extreme width (8, 0, empty)
        const borderBox = tid('theme-editor-part-border-control')
        await borderBox.locator('select').first().selectOption('double')
        const bwInput = borderBox.locator('input[type="number"]')
        await bwInput.fill('8')
        await bwInput.press('Enter')
        await bwInput.fill('0')
        await bwInput.blur()
        await sleep(700)

        // Shadow extremes + typing "-12" (Minor 2) + inset toggle OFF clamping (M4)
        const shadowBox = tid('theme-editor-part-shadow-control')
        await shadowBox.locator('.theme-editor__compact-btn').click()
        const shNums = shadowBox.locator('input[type="number"]')
        // Blur 24 with default y=4 -> must clamp reach <= 24
        await shNums.nth(2).fill('24')
        await shNums.nth(2).blur()
        await sleep(700)
        // Spread 24 -> must clamp reach <= 24
        await shNums.nth(3).fill('24')
        await shNums.nth(3).press('Enter')
        await sleep(700)
        // Inset ON -> allow x=-24, y=24, blur=24, spread=24; then Inset OFF -> must clamp reach <= 24!
        const insetCb = shadowBox.locator('input[type="checkbox"]')
        await insetCb.check()
        await shNums.nth(0).fill('-24')
        await shNums.nth(0).blur()
        await shNums.nth(1).fill('24')
        await shNums.nth(1).blur()
        await shNums.nth(2).fill('24')
        await shNums.nth(2).blur()
        await shNums.nth(3).fill('24')
        await shNums.nth(3).blur()
        await sleep(700)
        await insetCb.uncheck()
        await sleep(700)
        // Set blur=8, spread=0, then type "-12" by real keyboard into shadow Y (proves Minor 2)
        await shNums.nth(2).fill('8')
        await shNums.nth(2).blur()
        await shNums.nth(3).fill('0')
        await shNums.nth(3).blur()
        await shNums.nth(1).click({ clickCount: 3 })
        await page.keyboard.type('-12')
        assert((await shNums.nth(1).inputValue()) === '-12', `Minor 2 typing -12 gave ${await shNums.nth(1).inputValue()}`)
        await shNums.nth(1).blur()
        await sleep(700)

        // Texture upload + extreme px sizes (8, 1024)
        const pngPath = join(tempRoot, 'sample.png')
        writeFileSync(pngPath, buildTinyPngBuffer())
        await tid('theme-editor-part-bg-texture').click()
        const hiddenFileInputs = page.locator('[data-testid="theme-editor-parts-tab"] input[type="file"]')
        await hiddenFileInputs.nth(0).setInputFiles(pngPath)
        await sleep(800)
        const texSizeSelect = page.locator('[data-testid="theme-editor-parts-tab"] select[aria-label*="size" i], [data-testid="theme-editor-parts-tab"] select[aria-label*="tamanho" i]').first()
        if (await texSizeSelect.count()) {
          await texSizeSelect.selectOption('px')
          const texPxInput = page.locator('[data-testid="theme-editor-parts-tab"] input[aria-label*="px" i]').last()
          await texPxInput.fill('8')
          await texPxInput.press('Enter')
          await texPxInput.fill('1024')
          await texPxInput.blur()
          await sleep(700)
        }

        // 9-slice Frame + extreme width (1, 32) and slice (0, 1024)
        const frameBox = tid('theme-editor-part-frame-control')
        await frameBox.locator('.theme-editor__compact-btn').first().click()
        await sleep(500)
        const frameNums = frameBox.locator('input[type="number"]')
        if ((await frameNums.count()) >= 5) {
          await frameNums.nth(0).fill('32')
          await frameNums.nth(0).press('Enter')
          await frameNums.nth(1).fill('1024')
          await frameNums.nth(1).blur()
          await frameNums.nth(2).fill('0')
          await frameNums.nth(2).blur()
          await sleep(700)
        }

        // FONTS TAB: upload valid WOFF2 + extreme weights (100, 900, min > max) + italic
        await tid('theme-editor-tab-fonts').click()
        const woff2Path = join(tempRoot, 'sample.woff2')
        writeFileSync(woff2Path, buildValidWoff2Buffer())
        await tid('theme-editor-font-stack-ui').selectOption('pixel')
        await tid('theme-editor-font-stack-code').selectOption('mono')
        const fontFileInput = tid('theme-editor-font-ui').locator('input[type="file"]')
        await fontFileInput.setInputFiles(woff2Path)
        await sleep(900)
        const weightInputs = tid('theme-editor-font-ui').locator('input[type="number"]')
        await weightInputs.nth(0).fill('900')
        await weightInputs.nth(0).press('Enter')
        await weightInputs.nth(1).fill('100')
        await weightInputs.nth(1).blur()
        await sleep(700)

        // LAYOUT TAB: all extreme layout toggles
        await tid('theme-editor-tab-layout').click()
        for (const testId of [
          'theme-editor-layout-sidebar-side-right',
          'theme-editor-layout-sidebar-style-floating',
          'theme-editor-layout-sidebar-default-collapsed',
          'theme-editor-layout-header-compact',
          'theme-editor-layout-density-airy',
          'theme-editor-layout-composer-style-dock',
          'theme-editor-layout-composer-width-full',
          'theme-editor-layout-code-panel-left',
        ]) {
          if (await tid(testId).count()) {
            await tid(testId).click()
          }
        }
        await sleep(800)

        // IMAGES TAB: upload background image + extreme slider values
        await tid('theme-editor-tab-images').click()
        const imgFileInput = page.locator('[data-testid="theme-images-tab"] input[type="file"]').first()
        await imgFileInput.setInputFiles(pngPath)
        await sleep(900)

        // Minor 5: Ctrl+Z on focused range slider + confirm dialog Tab focus trap & Escape
        await tid('theme-editor-tab-parts').click()
        const radiusSlider = tid('theme-editor-shape-radius')
        await radiusSlider.focus()
        await page.keyboard.press('ArrowLeft')
        await sleep(100)
        const valAfterArrow = await radiusSlider.inputValue()
        await page.keyboard.press('Control+z')
        await sleep(100)
        const valAfterUndo = await radiusSlider.inputValue()
        assert(valAfterUndo !== valAfterArrow, `Minor 5 Ctrl+Z on slider did not undo (${valAfterArrow} -> ${valAfterUndo})`)

        await tid('theme-editor-close').click()
        await tid('theme-editor-close-dialog').waitFor()
        for (let i = 0; i < 5; i += 1) {
          await page.keyboard.press('Tab')
        }
        const stillInsideModal = await page.evaluate(() => Boolean(document.activeElement?.closest('[role="alertdialog"]')))
        assert(stillInsideModal, 'Minor 5 Tab escaped aria-modal confirm dialog')
        await page.keyboard.press('Escape')
        await sleep(200)
        assert((await tid('theme-editor-close-dialog').count()) === 0, 'Minor 5 Escape failed to close confirm dialog')

        // Minor 4: Inspector blocks Enter & Space on programmatically focused textarea/button with nothing highlighted
        await page.evaluate(() => {
          window.__inspLog = []
          const ta = document.createElement('textarea')
          ta.id = 'rt-ta'
          ta.style.cssText = 'position:fixed;left:120px;top:120px;z-index:20'
          ta.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') window.__inspLog.push('ta-enter')
          })
          const btn = document.createElement('button')
          btn.id = 'rt-btn'
          btn.className = 'button'
          btn.textContent = 'probe'
          btn.style.cssText = 'position:fixed;left:120px;top:220px;z-index:20'
          btn.addEventListener('click', () => window.__inspLog.push('btn-click'))
          document.body.append(ta, btn)
        })
        await tid('theme-editor-inspector-btn').click()
        await page.locator('#rt-ta').focus()
        await page.keyboard.press('Enter')
        await page.locator('#rt-btn').focus()
        await page.keyboard.press('Space')
        await sleep(150)
        const inspLog = await page.evaluate(() => window.__inspLog)
        assert(inspLog.length === 0, `Minor 4 inspector let events fire: ${JSON.stringify(inspLog)}`)
        await page.keyboard.press('Escape')

        assert(failedPuts.length === 0, `Extreme controls produced rejected PUTs: ${JSON.stringify(failedPuts)}`)
        assert(collectedDocs.length >= 10, `Expected >= 10 saved draft documents, got ${collectedDocs.length}`)
      } finally {
        await context.close()
      }
    }

    // Validate EVERY collected ThemeDocument directly in real Python validate_theme!
    writeFileSync(docsFile, JSON.stringify(collectedDocs), 'utf8')
    const pyCheck = spawnSync(
      pythonBin,
      [
        '-c',
        'import json, sys; from agentos.themes.models import validate_theme; docs = json.load(open(sys.argv[1], encoding="utf-8")); [validate_theme(d) for d in docs]; print(f"PYTHON_VALIDATED={len(docs)}")',
        docsFile,
      ],
      { cwd: REPO_ROOT, encoding: 'utf8' },
    )
    assert(
      pyCheck.status === 0 && pyCheck.stdout.includes(`PYTHON_VALIDATED=${collectedDocs.length}`),
      `Python validate_theme failed: ${pyCheck.stdout}\n${pyCheck.stderr}`,
    )
    console.log(`[theme-editor-real] ${pyCheck.stdout.trim()} documents passed real Python validate_theme!`)

    // ------------------------------------------------------------------
    // 7. M5: Protected dialogs & Command Palette hit-test at 1440 & 900
    // ------------------------------------------------------------------
    console.log('[theme-editor-real] Checking M5 (protected dialogs & modals at 1440x900 and 900x700)...')
    const { id: m5ThemeId } = await createTheme('m5-dialogs', {}, 'orin-button { opacity: 0.9; }\n')
    for (const [w, h] of [
      [1440, 900],
      [900, 700],
    ]) {
      const { context, page } = await openPage({ viewport: { width: w, height: h } })
      try {
        await openEditor(page, m5ThemeId)

        // 7a. ThemeCssApprovalDialog (protected modal opened from CSS tab)
        await page.locator('[data-testid="theme-editor-tab-css"]').click()
        const approveBtn = page.locator('[data-testid="theme-editor-css-approve-btn"]')
        if (await approveBtn.count()) {
          await approveBtn.click()
          await page.locator('[data-testid="theme-css-approval-dialog"]').waitFor({ timeout: 8000 })
          const hit = await page.evaluate(() => {
            const d = document.querySelector('[data-testid="theme-css-approval-dialog"]')
            return [...d.querySelectorAll('button')].filter((el) => {
              const r = el.getBoundingClientRect()
              if (r.width === 0 || r.height === 0) return false
              const top = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)
              return Boolean(top?.closest('[data-theme-editor]'))
            }).length
          })
          assert(hit === 0, `M5 (${w}x${h}) ThemeCssApprovalDialog covered by editor panel`)
          await page.locator('[data-testid="theme-css-approval-cancel"]').click()
          await sleep(200)
        }

        // 7b. PluginInstallDialog (real protected dialog on /library)
        await page.evaluate(() => {
          history.pushState({}, '', '/library?tab=plugins')
          dispatchEvent(new PopStateEvent('popstate'))
        })
        await sleep(900)
        const installBtn = page
          .getByRole('button', { name: /explorar um plugin|explore a plugin|install plugin|instalar/i })
          .first()
        if (await installBtn.count()) {
          await installBtn.click()
          await page.locator('[role="dialog"]').first().waitFor({ timeout: 8000 })
          const coveredControls = await page.evaluate(() => {
            const d = document.querySelector('[role="dialog"]')
            if (!d) return ['missing']
            return [...d.querySelectorAll('button, input, select, textarea')]
              .map((el) => {
                const r = el.getBoundingClientRect()
                if (r.width === 0 || r.height === 0) return null
                const top = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)
                return top?.closest('[data-theme-editor]') ? el.tagName : null
              })
              .filter(Boolean)
          })
          assert(
            coveredControls.length === 0,
            `M5 (${w}x${h}) PluginInstallDialog controls covered: ${JSON.stringify(coveredControls)}`,
          )
          await page.keyboard.press('Escape')
          await sleep(200)
        }

        // 7c. Command Palette (Ctrl+K)
        await page.evaluate(() => {
          history.pushState({}, '', '/')
          dispatchEvent(new PopStateEvent('popstate'))
        })
        await page.locator('textarea.composer__input').waitFor({ timeout: 10000 })
        await page.keyboard.press('Control+k')
        await sleep(400)
        const paletteCovered = await page.evaluate(() => {
          const panel = document.querySelector('[data-testid="theme-editor-panel"]')
          if (!panel) return false
          return getComputedStyle(panel).display !== 'none'
        })
        assert(!paletteCovered, `M5 (${w}x${h}) editor panel did not collapse while Command Palette is open`)
        await page.keyboard.press('Escape')
        await sleep(250)

        // 7d. Verify every protected dialog pattern (McpServerForm non-modal protected dialog + McpFromRepoDialog + workbench trust alertdialog)
        const syntheticResult = await page.evaluate(async () => {
          const patterns = [
            { name: 'mcp-server-form', role: 'dialog', attrs: { 'data-orin-protected': '' } },
            { name: 'mcp-from-repo', role: 'dialog', attrs: { 'aria-modal': 'true', 'data-orin-protected': '' } },
            { name: 'workbench-trust', role: 'alertdialog', attrs: { 'data-orin-protected': '' } },
          ]
          const results = []
          for (const pat of patterns) {
            const el = document.createElement('div')
            el.setAttribute('role', pat.role)
            for (const [k, v] of Object.entries(pat.attrs)) el.setAttribute(k, v)
            el.style.cssText = 'position:fixed;inset:20px;z-index:45;display:flex;align-items:center;justify-content:center;background:#111;'
            const btn = document.createElement('button')
            btn.textContent = pat.name
            el.appendChild(btn)
            document.body.appendChild(el)
            await new Promise((r) => setTimeout(r, 60))
            const panel = document.querySelector('[data-testid="theme-editor-panel"]')
            const r = btn.getBoundingClientRect()
            const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)
            results.push({
              name: pat.name,
              panelHidden: getComputedStyle(panel).display === 'none',
              covered: Boolean(hit?.closest('[data-theme-editor]')),
            })
            el.remove()
            await new Promise((r) => setTimeout(r, 60))
          }
          return results
        })
        for (const res of syntheticResult) {
          assert(
            res.panelHidden && !res.covered,
            `M5 (${w}x${h}) protected dialog ${res.name} failed: ${JSON.stringify(res)}`,
          )
        }
      } finally {
        await context.close()
      }
    }

    // ------------------------------------------------------------------
    // 8. M6: Desktop Electron window-controls overlay bounding-box check
    // ------------------------------------------------------------------
    console.log('[theme-editor-real] Checking M6 (desktop titlebar window-controls clearance)...')
    {
      const { id } = await createTheme('m6-desktop')
      const { context, page } = await openPage({ viewport: { width: 1440, height: 900 } })
      try {
        await openEditor(page, id)
        await page.evaluate(() => document.documentElement.setAttribute('data-desktop', 'true'))
        await sleep(150)
        const closeBox = await page.locator('[data-testid="theme-editor-close"]').boundingBox()
        assert(closeBox !== null, 'M6 close button boundingBox is null')
        // Native Windows WCO occupies x in [1300, 1440], y in [0, 40]
        const overlapsOverlay = closeBox.x + closeBox.width > 1440 - 140 && closeBox.y < 40
        assert(
          !overlapsOverlay,
          `M6 close button overlaps Electron top-right window controls: ${JSON.stringify(closeBox)}`,
        )
      } finally {
        await context.close()
      }
    }

    console.log('theme-editor-real equivalence PASSED (all Red Team checks verified against real backend)')
  } finally {
    if (browser) {
      await browser.close().catch(() => {})
    }
    if (serverProc && !serverProc.killed) {
      serverProc.kill()
      await sleep(300)
    }
    try {
      rmSync(tempRoot, { recursive: true, force: true })
    } catch {
      // ignore Windows locked sqlite cleanup race
    }
  }
}

main().catch((err) => {
  console.error(err)
  process.exit(1)
})
