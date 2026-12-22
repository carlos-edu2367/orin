/* global document, window */
/**
 * Prova no Chromium (Red Team Rodada 2 - IMPORTANTE) que:
 * 1. O banner do modo seguro (`theme-safe-mode-banner`) e o `update-banner` ficam no topo,
 *    empilhados verticalmente SEM sobreposição em 1440px, 1280px e 640px.
 * 2. Nenhum banner cobre os controles da janela no desktop (`top >= 60`) nem o composer:
 *    `elementFromPoint` acerta o botão de enviar, o campo de mensagem e os dois banners.
 * 3. Clicar em ocultar no modo seguro esconde apenas o banner (modo seguro permanece ligado),
 *    e apertar `Ctrl+Alt+Shift+0` mostra o aviso novamente.
 *
 * Uso (cwd = frontend): node tests/equivalence/theme-banners.mjs
 */
import console from 'node:console'
import process from 'node:process'
import { chromium } from 'playwright'
import { CHAT_CONV_ID, installEquivalenceMocks } from '../../scripts/css-equivalence/mocks.mjs'
import { startViteServer } from '../../scripts/css-equivalence/server.mjs'

const VIEWPORTS = [
  { width: 1440, height: 900 },
  { width: 1280, height: 800 },
  { width: 640, height: 800 },
]

const SAMPLE_ACTIVE = {
  revision: 1,
  use_theme_layout: true,
  refs: {
    general: 'custom:thm_banner_test',
    chat: null,
    code: null,
    pulse: null,
  },
  themes: {
    'custom:thm_banner_test': {
      id: 'thm_banner_test',
      ref: 'custom:thm_banner_test',
      name: 'Tema Banner Teste',
      author: '',
      description: '',
      variants: ['dark'],
      preview: {},
      etag: 'c'.repeat(64),
      updated_at: '2026-12-22T00:00:00Z',
      has_draft: false,
      css: 'none',
      css_sha256: null,
      draft: null,
      theme: {
        schemaVersion: 1,
        name: 'Tema Banner Teste',
        variants: {
          dark: {
            palette: {
              background: '#1a0b24',
              surface: '#241133',
              text: '#faf0ff',
              accent: '#d946ef',
            },
          },
        },
      },
      assets: {},
    },
  },
  missing: [],
}

function rectsOverlap(a, b) {
  return !(a.right <= b.left || b.right <= a.left || a.bottom <= b.top || b.bottom <= a.top)
}

const server = await startViteServer({ root: process.cwd() })
const browser = await chromium.launch({ channel: 'msedge' }).catch(() => chromium.launch())
const failures = []

try {
  for (const vp of VIEWPORTS) {
    const label = `${vp.width}x${vp.height}`
    const page = await browser.newPage({ viewport: vp })
    const pageErrors = []
    page.on('pageerror', (err) => pageErrors.push(err.message))

    await installEquivalenceMocks(page)
    await page.route('**/v1/themes/active', async (route) => {
      await route.fulfill({ json: SAMPLE_ACTIVE })
    })
    await page.route('**/v1/installation/status*', async (route) => {
      await route.fulfill({
        json: {
          installation_kind: 'installed',
          current_version: '1.5.7',
          installed_versions: [{ version: '1.5.7', is_current: true, removable: false }],
          update_available: true,
          latest_release_error: null,
          checked_at: '2026-12-22T00:00:00Z',
          latest_release: {
            version: '1.6.0',
            url: 'https://example.invalid/releases/v1.6.0',
          },
        },
      })
    })
    await page.route('**/v1/installation/update/status', async (route) => {
      await route.fulfill({
        json: {
          state: 'idle',
          current_version: '1.5.7',
          version: '1.6.0',
          progress: null,
          bytes_done: null,
          bytes_total: null,
          speed: null,
          label: null,
          notes: null,
          error: null,
          last_attempt: null,
        },
      })
    })

    await page.goto(`${server.url}/chats/${CHAT_CONV_ID}?theme=safe`, { waitUntil: 'domcontentloaded' })
    await page.waitForSelector('[data-testid="theme-safe-mode-banner"]', { timeout: 25_000 })
    await page.waitForSelector('[data-testid="update-banner"]', { timeout: 25_000 })
    await page.waitForSelector('#composer-message', { timeout: 25_000 })
    // Digita uma mensagem para habilitar o botão de enviar
    await page.fill('#composer-message', 'Teste de envio com banners visíveis')
    await page.waitForTimeout(100)

    const report = await page.evaluate(() => {
      const safeBanner = document.querySelector('[data-testid="theme-safe-mode-banner"]')
      const updateBanner = document.querySelector('[data-testid="update-banner"]')
      const input = document.getElementById('composer-message')
      const sendBtn =
        document.querySelector('.composer__action--send') ||
        document.querySelector('.composer__action--stop')

      const describe = (el) => {
        if (!el) return null
        const r = el.getBoundingClientRect()
        const cx = r.left + r.width / 2
        const cy = r.top + r.height / 2
        const hit = document.elementFromPoint(cx, cy)
        return {
          rect: { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height },
          hitMatches: Boolean(hit && (hit === el || el.contains(hit))),
          hitTag: hit ? `${hit.tagName.toLowerCase()}.${String(hit.className || '').trim()}` : 'null',
        }
      }

      return {
        vw: window.innerWidth,
        vh: window.innerHeight,
        safeBanner: describe(safeBanner),
        updateBanner: describe(updateBanner),
        input: describe(input),
        sendBtn: describe(sendBtn),
        hasCustomTheme: document.documentElement.hasAttribute('data-custom-theme'),
      }
    })

    if (pageErrors.length > 0) {
      failures.push(`[${label}] pageerror: ${pageErrors.join(' | ')}`)
    }
    if (!report.safeBanner || !report.updateBanner || !report.input || !report.sendBtn) {
      failures.push(`[${label}] elementos obrigatórios ausentes: ${JSON.stringify(report)}`)
      await page.close()
      continue
    }

    if (report.hasCustomTheme) {
      failures.push(`[${label}] data-custom-theme deveria estar ausente no modo seguro`)
    }

    // 1. Ambos no topo (>= 58px para não cobrir controles da janela no desktop) e dentro da viewport
    for (const [name, info] of [
      ['theme-safe-mode-banner', report.safeBanner],
      ['update-banner', report.updateBanner],
    ]) {
      if (info.rect.top < 56) {
        failures.push(`[${label}] ${name} muito próximo do topo (top=${info.rect.top.toFixed(1)}px)`)
      }
      if (info.rect.left < 0 || info.rect.right > report.vw + 1) {
        failures.push(`[${label}] ${name} saiu da viewport horizontal (${info.rect.left.toFixed(1)}..${info.rect.right.toFixed(1)} em vw=${report.vw})`)
      }
      if (!info.hitMatches) {
        failures.push(`[${label}] elementFromPoint no centro de ${name} acertou ${info.hitTag}`)
      }
    }

    // 2. Os dois banners NÃO podem se sobrepor
    if (rectsOverlap(report.safeBanner.rect, report.updateBanner.rect)) {
      failures.push(
        `[${label}] theme-safe-mode-banner (${JSON.stringify(report.safeBanner.rect)}) sobrepõe update-banner (${JSON.stringify(report.updateBanner.rect)})`,
      )
    }

    // 3. Campo de mensagem e botão de enviar totalmente clicáveis (elementFromPoint acerta ambos)
    if (!report.input.hitMatches) {
      failures.push(`[${label}] elementFromPoint no campo de mensagem acertou ${report.input.hitTag}`)
    }
    if (!report.sendBtn.hitMatches) {
      failures.push(`[${label}] elementFromPoint no botão de enviar acertou ${report.sendBtn.hitTag}`)
    }

    // 4. Botão de ocultar no modo seguro esconde o banner, mantém modo seguro, e Ctrl+Alt+Shift+0 reexibe
    const hideBtn = page.locator('[data-testid="theme-safe-mode-hide"]')
    if ((await hideBtn.count()) === 0) {
      failures.push(`[${label}] botão [data-testid="theme-safe-mode-hide"] não encontrado no modo seguro`)
    } else {
      await hideBtn.click()
      await page.waitForTimeout(80)
      const afterHide = await page.evaluate(() => ({
        bannerVisible: Boolean(document.querySelector('[data-testid="theme-safe-mode-banner"]')),
        hasCustomTheme: document.documentElement.hasAttribute('data-custom-theme'),
      }))
      if (afterHide.bannerVisible) {
        failures.push(`[${label}] banner do modo seguro continuou visível após clicar em ocultar`)
      }
      if (afterHide.hasCustomTheme) {
        failures.push(`[${label}] ocultar o banner reativou o tema personalizado (modo seguro deveria continuar ligado)`)
      }

      // Ctrl+Alt+Shift+0 reexibe o aviso
      await page.evaluate(() => {
        window.dispatchEvent(
          new window.KeyboardEvent('keydown', {
            ctrlKey: true,
            altKey: true,
            shiftKey: true,
            code: 'Digit0',
            bubbles: true,
          }),
        )
      })
      await page.waitForSelector('[data-testid="theme-safe-mode-banner"]', { timeout: 5_000 })

      // Confere também com data-desktop="true" que nenhum banner sobe sobre os controles da janela (top >= 60px)
      const desktopTops = await page.evaluate(() => {
        document.documentElement.setAttribute('data-desktop', 'true')
        const banners = [...document.querySelectorAll('.update-banner')].map((el) => {
          const r = el.getBoundingClientRect()
          return { id: el.getAttribute('data-testid'), top: r.top, right: r.right, bottom: r.bottom }
        })
        document.documentElement.removeAttribute('data-desktop')
        return { banners, right: document.documentElement.clientWidth - 22 }
      })
      // O primeiro aviso fica exatamente onde o de atualização sempre ficou; o segundo, 10px abaixo.
      const near = (a, b) => Math.abs(a - b) <= 1
      const [first, second] = desktopTops.banners
      if (
        desktopTops.banners.length !== 2 ||
        !near(first.top, 60) ||
        !near(second.top, first.bottom + 10) ||
        !desktopTops.banners.every((b) => near(b.right, desktopTops.right))
      ) {
        failures.push(`[${label}] em data-desktop="true" os avisos saíram do lugar: ${JSON.stringify(desktopTops)}`)
      }

      // Recarregar a página com ?theme=safe também deve mostrar o aviso novamente após ocultar
      await page.locator('[data-testid="theme-safe-mode-hide"]').click()
      await page.waitForTimeout(50)
      await page.reload({ waitUntil: 'domcontentloaded' })
      await page.waitForSelector('[data-testid="theme-safe-mode-banner"]', { timeout: 25_000 })
    }

    await page.close()
  }
} finally {
  await browser.close()
  await server.stop()
}

if (failures.length > 0) {
  for (const f of failures) console.error('FAIL:', f)
  process.exitCode = 1
} else {
  console.log(
    `theme-banners OK: safe-mode + update-banner empilhados no topo sem sobreposição, campo de mensagem e botão de enviar clicáveis em ${VIEWPORTS.map((v) => `${v.width}px`).join(', ')}, ocultar e Ctrl+Alt+Shift+0 validados.`,
  )
}
