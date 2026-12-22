/* global window, document, getComputedStyle, localStorage, requestAnimationFrame */
/**
 * Prova no Chromium (C1) que o boot em duas etapas não pinta nenhum quadro com o fundo embutido
 * enquanto `/v1/auth/me` e `/v1/themes/active` ainda não responderam.
 *
 * Usa o app real servido pelo Vite com os mocks de `scripts/css-equivalence/`, grava o boot cache
 * por escopo (`general` e `pulse`), atrasa `/v1/auth/me` e `/v1/themes/active` e amostra cada
 * quadro via `requestAnimationFrame` até `html[data-custom-theme]` estar montado.
 *
 * Uso (cwd = frontend): node tests/equivalence/theme-boot.mjs
 * Sai com 1 se qualquer quadro pintar o fundo embutido ou divergir da variante/cor do boot.
 */
import console from 'node:console'
import process from 'node:process'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright'
import { installEquivalenceMocks } from '../../scripts/css-equivalence/mocks.mjs'
import { startViteServer } from '../../scripts/css-equivalence/server.mjs'

const GENERAL_BG = '#fff0f5'
const GENERAL_RGB = 'rgb(255, 240, 245)'
const PULSE_BG = '#220826'
const PULSE_RGB = 'rgb(34, 8, 38)'

// Cores dos fundos embutidos (dark, carbon, midnight, forest, light) que NÃO podem vazar durante o boot
const BUILTIN_BACKGROUNDS = new Set([
  'rgb(16, 16, 20)',   // dark --orin-page-bg (#101014)
  'rgb(20, 20, 25)',   // dark --orin-bg-primary (#141419)
  'rgb(10, 10, 12)',   // carbon
  'rgb(11, 16, 32)',   // midnight
  'rgb(11, 20, 16)',   // forest
  'rgb(242, 240, 236)', // light --orin-page-bg (#f2f0ec)
  'rgb(246, 245, 242)', // light --orin-bg-primary (#f6f5f2)
  'rgb(250, 249, 246)', // light --orin-surface-1 (#faf9f6)
])

const GENERAL_THEME = {
  schemaVersion: 1,
  name: 'Boot Rosa Claro',
  variants: {
    light: {
      palette: {
        background: GENERAL_BG,
        surface: '#ffffff',
        text: '#2b0d1f',
        accent: '#c2185b',
      },
    },
  },
}

const PULSE_THEME = {
  schemaVersion: 1,
  name: 'Boot Pulse Roxo',
  variants: {
    dark: {
      palette: {
        background: PULSE_BG,
        surface: '#2d0c33',
        text: '#faf0ff',
        accent: '#e879f9',
      },
    },
  },
}

const ACTIVE_PAYLOAD = {
  revision: 1,
  use_theme_layout: true,
  refs: {
    general: 'custom:thm_boot_general',
    chat: null,
    code: null,
    pulse: 'custom:thm_boot_pulse',
  },
  themes: {
    'custom:thm_boot_general': {
      id: 'thm_boot_general',
      ref: 'custom:thm_boot_general',
      name: GENERAL_THEME.name,
      author: '',
      description: '',
      variants: ['light'],
      preview: {},
      etag: 'a'.repeat(64),
      updated_at: '2026-12-22T00:00:00Z',
      has_draft: false,
      css: 'none',
      css_sha256: null,
      draft: null,
      theme: GENERAL_THEME,
      assets: {},
    },
    'custom:thm_boot_pulse': {
      id: 'thm_boot_pulse',
      ref: 'custom:thm_boot_pulse',
      name: PULSE_THEME.name,
      author: '',
      description: '',
      variants: ['dark'],
      preview: {},
      etag: 'b'.repeat(64),
      updated_at: '2026-12-22T00:00:00Z',
      has_draft: false,
      css: 'none',
      css_sha256: null,
      draft: null,
      theme: PULSE_THEME,
      assets: {},
    },
  },
  missing: [],
}

async function runBootScenario(
  browser,
  serverUrl,
  { routePath, expectedVariant, expectedBgRgb, expectedThemeId, localMode, authMode = 'local' },
) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } })
  const pageErrors = []
  page.on('pageerror', (err) => pageErrors.push(err.message))
  let authMeCalls = 0
  let activeCalls = 0

  await installEquivalenceMocks(page)
  // Em modo servidor, injeta o valor exato que SessionGate lê (`meta[name="agentos-auth-mode"][content="session"]`)
  if (authMode === 'session') {
    await page.route('**/*', async (route) => {
      const req = route.request()
      if (req.resourceType() === 'document' && /^http:\/\/127\.0\.0\.1:\d+\//.test(req.url())) {
        const response = await route.fetch()
        const rawHtml = await response.text()
        const html = rawHtml.includes('name="agentos-auth-mode"')
          ? rawHtml.replace(
              /<meta\s+name="agentos-auth-mode"\s+content="[^"]*"\s*\/?>/i,
              '<meta name="agentos-auth-mode" content="session">',
            )
          : rawHtml.replace('<head>', '<head><meta name="agentos-auth-mode" content="session">')
        await route.fulfill({ response, body: html })
        return
      }
      await route.fallback()
    })
  }
  // Atrasa getMe e /v1/themes/active para garantir muitos quadros rAF durante a janela de boot
  await page.route('**/v1/auth/me', async (route) => {
    authMeCalls += 1
    await delay(300)
    await route.fallback()
  })
  await page.route('**/v1/themes/active', async (route) => {
    activeCalls += 1
    await delay(350)
    await route.fulfill({ json: ACTIVE_PAYLOAD })
  })

  await page.addInitScript(
    ({ mode, generalBg, pulseBg }) => {
      localStorage.setItem('orin.theme.mode', mode)
      localStorage.setItem(
        'orin.theme.boot.v1',
        JSON.stringify({
          v: 2,
          scopes: {
            general: { variant: 'light', bg: generalBg },
            pulse: { variant: 'dark', bg: pulseBg },
          },
        }),
      )
      // Remove Stage 2 cache para provar explicitamente o comportamento do estado pendente (Etapa 1 -> /active)
      localStorage.removeItem('orin.theme.compiled.v1')

      window.__bootFrames = []
      let postCustomCount = 0
      const sample = () => {
        const root = document.documentElement
        const body = document.body
        const htmlStyle = root ? getComputedStyle(root) : null
        const bodyStyle = body ? getComputedStyle(body) : null
        const hasCustom = Boolean(root && root.hasAttribute('data-custom-theme'))
        window.__bootFrames.push({
          t: Math.round(window.performance.now()),
          dataTheme: root ? root.getAttribute('data-theme') : null,
          htmlBg: htmlStyle ? htmlStyle.backgroundColor : null,
          bodyBg: bodyStyle ? bodyStyle.backgroundColor : null,
          bgPrimaryVar: htmlStyle ? htmlStyle.getPropertyValue('--orin-bg-primary').trim() : null,
          hasCustom,
        })
        if (hasCustom) {
          postCustomCount += 1
          if (postCustomCount >= 4) return
        }
        if (window.__bootFrames.length < 2000) {
          requestAnimationFrame(sample)
        }
      }
      requestAnimationFrame(sample)
    },
    { mode: localMode, generalBg: GENERAL_BG, pulseBg: PULSE_BG },
  )

  await page.goto(`${serverUrl}${routePath}`, { waitUntil: 'domcontentloaded' })
  await page.waitForSelector(`html[data-custom-theme="${expectedThemeId}"]`, { timeout: 25_000 })
  await page.waitForTimeout(120)

  const frames = await page.evaluate(() => window.__bootFrames ?? [])
  await page.close()

  const label = `${authMode}:${routePath}`
  const failures = []
  if (pageErrors.length > 0) {
    failures.push(`[${label}] pageerror durante boot: ${pageErrors.join(' | ')}`)
  }
  if (authMode === 'session' && authMeCalls < 1) {
    failures.push(`[${label}] modo servidor exigia chamada a /v1/auth/me, mas authMeCalls=${authMeCalls}`)
  }
  if (activeCalls < 1) {
    failures.push(`[${label}] /v1/themes/active não foi chamado (activeCalls=${activeCalls})`)
  }
  const preCustomFrames = frames.filter((f) => !f.hasCustom)
  if (preCustomFrames.length === 0) {
    failures.push(`[${label}] nenhum quadro rAF amostrado antes de data-custom-theme`)
  }

  for (let i = 0; i < frames.length; i += 1) {
    const f = frames[i]
    if (f.htmlBg && BUILTIN_BACKGROUNDS.has(f.htmlBg)) {
      failures.push(`[${label}] quadro #${i} (t=${f.t}ms) pintou html com fundo embutido ${f.htmlBg}`)
      break
    }
    if (f.bodyBg && BUILTIN_BACKGROUNDS.has(f.bodyBg)) {
      failures.push(`[${label}] quadro #${i} (t=${f.t}ms) pintou body com fundo embutido ${f.bodyBg}`)
      break
    }
    if (!f.hasCustom && f.dataTheme !== expectedVariant) {
      failures.push(`[${label}] quadro #${i} (t=${f.t}ms) trocou data-theme para "${f.dataTheme}" (esperado "${expectedVariant}")`)
      break
    }
    if (!f.hasCustom && f.htmlBg && f.htmlBg !== expectedBgRgb && f.htmlBg !== 'rgba(0, 0, 0, 0)') {
      failures.push(`[${label}] quadro #${i} (t=${f.t}ms) htmlBg="${f.htmlBg}" divergiu do boot "${expectedBgRgb}"`)
      break
    }
    if (!f.hasCustom && f.bodyBg && f.bodyBg !== expectedBgRgb && f.bodyBg !== 'rgba(0, 0, 0, 0)') {
      failures.push(`[${label}] quadro #${i} (t=${f.t}ms) bodyBg="${f.bodyBg}" divergiu do boot "${expectedBgRgb}"`)
      break
    }
  }

  return { framesCount: frames.length, preCustomCount: preCustomFrames.length, authMeCalls, activeCalls, failures }
}

const server = await startViteServer({ root: process.cwd() })
const browser = await chromium.launch({ channel: 'msedge' }).catch(() => chromium.launch())
const allFailures = []
try {
  const generalRes = await runBootScenario(browser, server.url, {
    routePath: '/',
    expectedVariant: 'light',
    expectedBgRgb: GENERAL_RGB,
    expectedThemeId: 'thm_boot_general',
    localMode: 'dark', // oposto ao boot para tornar qualquer clarão imediatamente detectável
    authMode: 'local',
  })
  allFailures.push(...generalRes.failures)

  const pulseRes = await runBootScenario(browser, server.url, {
    routePath: '/pulse',
    expectedVariant: 'dark',
    expectedBgRgb: PULSE_RGB,
    expectedThemeId: 'thm_boot_pulse',
    localMode: 'light', // oposto ao boot para tornar qualquer clarão imediatamente detectável
    authMode: 'local',
  })
  allFailures.push(...pulseRes.failures)

  const serverGeneralRes = await runBootScenario(browser, server.url, {
    routePath: '/',
    expectedVariant: 'light',
    expectedBgRgb: GENERAL_RGB,
    expectedThemeId: 'thm_boot_general',
    localMode: 'dark',
    authMode: 'session',
  })
  allFailures.push(...serverGeneralRes.failures)

  const serverPulseRes = await runBootScenario(browser, server.url, {
    routePath: '/pulse',
    expectedVariant: 'dark',
    expectedBgRgb: PULSE_RGB,
    expectedThemeId: 'thm_boot_pulse',
    localMode: 'light',
    authMode: 'session',
  })
  allFailures.push(...serverPulseRes.failures)

  if (allFailures.length === 0) {
    console.log(
      `theme-boot OK: local '/' (${generalRes.preCustomCount}/${generalRes.framesCount}), local '/pulse' (${pulseRes.preCustomCount}/${pulseRes.framesCount}), session '/' (${serverGeneralRes.preCustomCount}/${serverGeneralRes.framesCount}, /v1/auth/me=${serverGeneralRes.authMeCalls}), session '/pulse' (${serverPulseRes.preCustomCount}/${serverPulseRes.framesCount}, /v1/auth/me=${serverPulseRes.authMeCalls}) sem nenhum clarão do tema embutido.`,
    )
  }
} finally {
  await browser.close()
  await server.stop()
}

if (allFailures.length > 0) {
  for (const f of allFailures) console.error('FAIL:', f)
  process.exitCode = 1
}
