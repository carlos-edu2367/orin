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
const GENERAL_ACCENT = '#c2185b'
const GENERAL_ACCENT_RGB = 'rgb(194, 24, 91)'
const PULSE_BG = '#220826'
const PULSE_RGB = 'rgb(34, 8, 38)'
const PULSE_ACCENT = '#e879f9'
const PULSE_ACCENT_RGB = 'rgb(232, 121, 249)'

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

const DEFAULT_VIOLET_ACCENTS = new Set([
  'rgb(109, 40, 217)',  // light default violet (#6D28D9)
  'rgb(180, 164, 239)', // dark default lavender (#B4A4EF)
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
        accent: GENERAL_ACCENT,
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
        accent: PULSE_ACCENT,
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
        const shell = root ? document.querySelector('[data-testid="workspace-shell"]') : null
        const btn = shell
          ? shell.querySelector('[data-testid="sidebar-new-chat"]') ??
            [...shell.querySelectorAll('button')].find((b) => /nova conversa|new chat/i.test(b.textContent ?? ''))
          : null
        const btnStyle = btn ? getComputedStyle(btn) : null
        window.__bootFrames.push({
          t: Math.round(window.performance.now()),
          dataTheme: root ? root.getAttribute('data-theme') : null,
          htmlBg: htmlStyle ? htmlStyle.backgroundColor : null,
          bodyBg: bodyStyle ? bodyStyle.backgroundColor : null,
          bgPrimaryVar: htmlStyle ? htmlStyle.getPropertyValue('--orin-bg-primary').trim() : null,
          hasCustom,
          hasShell: Boolean(shell),
          btnBg: btnStyle ? btnStyle.backgroundColor : null,
        })
        if (hasCustom) {
          postCustomCount += 1
          if (postCustomCount >= 12) return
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

  const expectedAccentRgb = routePath === '/pulse' ? PULSE_ACCENT_RGB : GENERAL_ACCENT_RGB
  const themedBtnFrames = frames.filter((f) => f.hasCustom && f.btnBg)
  for (let i = 0; i < themedBtnFrames.length; i += 1) {
    const f = themedBtnFrames[i]
    if (DEFAULT_VIOLET_ACCENTS.has(f.btnBg)) {
      failures.push(`[${label}] quadro pós-tema #${i} (t=${f.t}ms) pintou botão Nova conversa com violeta padrão ${f.btnBg}`)
      break
    }
    if (f.btnBg !== expectedAccentRgb) {
      failures.push(`[${label}] quadro pós-tema #${i} (t=${f.t}ms) pintou botão Nova conversa com "${f.btnBg}" (esperado "${expectedAccentRgb}", possível transição do violeta)`)
      break
    }
  }

  return { framesCount: frames.length, preCustomCount: preCustomFrames.length, authMeCalls, activeCalls, failures }
}

/**
 * Prova o reload com cache da Etapa 2 já gravado (modo local e modo servidor):
 * - Nenhum quadro com o shell montado pode pintar o botão "Nova conversa" com o violeta padrão
 *   ou desbotar entre cores (0 quadros errados desde o primeiro quadro do shell).
 * - Em modo servidor, a Etapa 2 só aplica depois de `/v1/auth/me` confirmar o usuário.
 */
async function runCachedReloadScenario(
  browser,
  serverUrl,
  { routePath, expectedThemeId, expectedAccentRgb, localMode, authMode },
) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } })
  const pageErrors = []
  page.on('pageerror', (err) => pageErrors.push(err.message))
  let authMeResolved
  let delayRequests = false

  await installEquivalenceMocks(page)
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

  await page.route('**/v1/auth/me', async (route) => {
    if (delayRequests) {
      await delay(250)
    }
    authMeResolved = true
    await route.fallback()
  })
  await page.route('**/v1/themes/active', async (route) => {
    if (delayRequests) {
      await delay(350)
    }
    await route.fulfill({ json: ACTIVE_PAYLOAD })
  })

  // Primeira visita para gravar os caches reais das Etapas 1 e 2 no localStorage
  await page.addInitScript((m) => {
    if (!localStorage.getItem('orin.theme.mode')) localStorage.setItem('orin.theme.mode', m)
  }, localMode)
  await page.goto(`${serverUrl}${routePath}`, { waitUntil: 'domcontentloaded' })
  await page.waitForSelector(`html[data-custom-theme="${expectedThemeId}"]`, { timeout: 25_000 })
  await page.waitForFunction(() => Boolean(localStorage.getItem('orin.theme.compiled.v1')), { timeout: 10_000 })

  // Segundo carregamento (reload) com rede atrasada e amostragem quadro a quadro do botão "Nova conversa"
  delayRequests = true
  authMeResolved = false
  await page.addInitScript(() => {
    window.__reloadFrames = []
    window.__preAuthCustom = false
    const tick = () => {
      const root = document.documentElement
      const custom = root ? root.getAttribute('data-custom-theme') : null
      const shell = root ? document.querySelector('[data-testid="workspace-shell"]') : null
      if (shell) {
        const btn =
          shell.querySelector('[data-testid="sidebar-new-chat"]') ??
          [...shell.querySelectorAll('button')].find((b) => /nova conversa|new chat/i.test(b.textContent ?? ''))
        const cs = btn ? getComputedStyle(btn) : null
        window.__reloadFrames.push({
          t: Math.round(window.performance.now()),
          custom,
          btnBg: cs ? cs.backgroundColor : null,
          btnBgImg: cs ? cs.backgroundImage : null,
        })
      } else if (custom) {
        window.__preShellCustom = custom
      }
      if (window.__reloadFrames.length < 40) {
        requestAnimationFrame(tick)
      }
    }
    requestAnimationFrame(tick)
  })

  const reloadPromise = page.reload({ waitUntil: 'domcontentloaded' })
  if (authMode === 'session') {
    await delay(100)
    const customBeforeAuth = await page.evaluate(() => document.documentElement.getAttribute('data-custom-theme'))
    if (!authMeResolved && customBeforeAuth !== null) {
      await reloadPromise
      await page.close()
      return {
        shellFrames: 0,
        wrongBtnFrames: 1,
        failures: [`[reload:${authMode}:${routePath}] Etapa 2 vazou antes de /v1/auth/me (data-custom-theme="${customBeforeAuth}")`],
      }
    }
  }
  await reloadPromise
  await page.locator('[data-testid="workspace-shell"]').first().waitFor({ state: 'visible', timeout: 25_000 })
  await page.waitForFunction(() => (window.__reloadFrames?.length ?? 0) >= 20, { timeout: 15_000 })

  const frames = await page.evaluate(() => window.__reloadFrames ?? [])
  await page.close()

  const label = `reload:${authMode}:${routePath}`
  const failures = []
  if (pageErrors.length > 0) {
    failures.push(`[${label}] pageerror no reload: ${pageErrors.join(' | ')}`)
  }
  if (frames.length === 0) {
    failures.push(`[${label}] nenhum quadro amostrado com workspace-shell`)
  }
  const shellWithoutCustom = frames.filter((f) => f.custom !== expectedThemeId)
  if (shellWithoutCustom.length > 0) {
    failures.push(
      `[${label}] ${shellWithoutCustom.length}/${frames.length} quadros do shell apareceram sem data-custom-theme="${expectedThemeId}" (primeiro: "${shellWithoutCustom[0].custom}" em t=${shellWithoutCustom[0].t}ms)`,
    )
  }
  const wrongBtn = frames.filter((f) => f.btnBg !== expectedAccentRgb)
  if (wrongBtn.length > 0) {
    failures.push(
      `[${label}] ${wrongBtn.length}/${frames.length} quadros pintaram botão Nova conversa com "${wrongBtn[0].btnBg}" em vez de "${expectedAccentRgb}" (t=${wrongBtn[0].t}ms)`,
    )
  }
  return { shellFrames: frames.length, wrongBtnFrames: wrongBtn.length, failures }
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

  const reloadLocalRes = await runCachedReloadScenario(browser, server.url, {
    routePath: '/',
    expectedThemeId: 'thm_boot_general',
    expectedAccentRgb: GENERAL_ACCENT_RGB,
    localMode: 'dark',
    authMode: 'local',
  })
  allFailures.push(...reloadLocalRes.failures)

  const reloadSessionRes = await runCachedReloadScenario(browser, server.url, {
    routePath: '/',
    expectedThemeId: 'thm_boot_general',
    expectedAccentRgb: GENERAL_ACCENT_RGB,
    localMode: 'dark',
    authMode: 'session',
  })
  allFailures.push(...reloadSessionRes.failures)

  if (allFailures.length === 0) {
    console.log(
      `theme-boot OK: local '/' (${generalRes.preCustomCount}/${generalRes.framesCount}), local '/pulse' (${pulseRes.preCustomCount}/${pulseRes.framesCount}), session '/' (${serverGeneralRes.preCustomCount}/${serverGeneralRes.framesCount}, /v1/auth/me=${serverGeneralRes.authMeCalls}), session '/pulse' (${serverPulseRes.preCustomCount}/${serverPulseRes.framesCount}, /v1/auth/me=${serverPulseRes.authMeCalls}), cached reload local (0/${reloadLocalRes.shellFrames} wrongBtn), cached reload session (0/${reloadSessionRes.shellFrames} wrongBtn) sem nenhum clarão de fundo ou botão.`,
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
