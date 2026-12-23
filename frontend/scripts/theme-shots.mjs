/**
 * Fotografa as telas do app com um tema aplicado, usando os mocks da prova de equivalência.
 *
 * Uso (cwd = frontend):
 *   node scripts/theme-shots.mjs --theme tema.json --out pasta [--screens home,chat-activity] [--mode dark|light] [--assets pasta]
 *
 * `tema.json` é um `theme.json`. Os arquivos citados por `asset:<sha256>` são lidos de `--assets` como `<sha256>.<ext>`.
 */
/* global localStorage */
import console from 'node:console'
import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { URL } from 'node:url'
import { chromium } from 'playwright'
import { installEquivalenceMocks } from './css-equivalence/mocks.mjs'
import { resolveScreens } from './css-equivalence/screens.mjs'
import { startViteServer } from './css-equivalence/server.mjs'

const arg = (name, fallback) => {
  const at = process.argv.indexOf(`--${name}`)
  return at > 0 ? process.argv[at + 1] : fallback
}
const theme = JSON.parse(fs.readFileSync(arg('theme'), 'utf8'))
const out = arg('out')
const mode = arg('mode', 'dark')
const assetsDir = arg('assets', null)
fs.mkdirSync(out, { recursive: true })

const TYPES = { webp: 'image/webp', png: 'image/png', woff2: 'font/woff2' }
const files = assetsDir ? fs.readdirSync(assetsDir).filter((f) => /^[0-9a-f]{64}\.(webp|png|woff2)$/.test(f)) : []
const assets = Object.fromEntries(
  files.map((name) => [
    name.slice(0, 64),
    { name, kind: name.endsWith('.woff2') ? 'font' : 'image', bytes: 1, width: 512, height: 512, luma: { p5: 0.05, p95: 0.6 } },
  ]),
)
const active = {
  revision: 1,
  use_theme_layout: true,
  refs: { general: 'custom:thm_fotos0000000000000', chat: null, code: null, pulse: null },
  themes: {
    'custom:thm_fotos0000000000000': {
      id: 'thm_fotos0000000000000', ref: 'custom:thm_fotos0000000000000', name: theme.name, author: '', description: '',
      variants: Object.keys(theme.variants), preview: {}, etag: 'f'.repeat(64), updated_at: '2026-12-22T00:00:00Z',
      has_draft: false, css: 'none', css_sha256: null, draft: null, theme, assets,
    },
  },
  missing: [],
}

const server = await startViteServer({ root: process.cwd() })
const browser = await chromium.launch({ channel: 'msedge' }).catch(() => chromium.launch())
try {
  for (const screen of resolveScreens(arg('screens', 'home,chat-activity,chat-approvals,code-workbench,pulse,settings-general').split(','))) {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
    page.on('pageerror', (error) => console.log(`[${screen.id}] erro na página: ${error.message}`))
    await installEquivalenceMocks(page)
    await page.route('**/v1/themes/active', (route) => route.fulfill({ json: active }))
    await page.route('**/v1/themes/*/assets/*', (route) => {
      const name = new URL(route.request().url()).pathname.split('/').pop().replace(/\.blur\d+\.webp$/, '')
      const file = files.find((f) => f === name || f.startsWith(name))
      return file
        ? route.fulfill({ body: fs.readFileSync(path.join(assetsDir, file)), contentType: TYPES[file.split('.').pop()] })
        : route.fulfill({ status: 404 })
    })
    await page.addInitScript((value) => localStorage.setItem('orin.theme.mode', value), mode)
    await screen.open(page, server.url)
    await page.waitForSelector('html[data-custom-theme]', { timeout: 20_000 }).catch(() => console.log(`[${screen.id}] tema não aplicado`))
    await page.waitForTimeout(1200)
    await page.screenshot({ path: path.join(out, `${screen.id}-${mode}.png`) })
    console.log(`${screen.id} ok`)
    await page.close()
  }
} finally {
  await browser.close()
  await server.stop()
}
