import {
  APPROVALS_CONV_ID,
  CHAT_CONV_ID,
  CODE_CONV_ID,
  PROJECT_ID,
} from './mocks.mjs'

async function gotoScreen(page, url) {
  if (page.url() === url) {
    await page.reload({ waitUntil: 'domcontentloaded', timeout: 90_000 })
    return
  }
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 90_000 })
}

/**
 * Waits for a selector to appear without throwing fatally if a secondary widget is absent,
 * while throwing if a required primary marker never renders.
 * @param {import('@playwright/test').Page} page
 * @param {string} selector
 * @param {number} [timeout]
 */
async function waitVisible(page, selector, timeout = 45_000) {
  await page.locator(selector).first().waitFor({ state: 'visible', timeout })
}

/**
 * Declarative catalog of screens covered by `capture` and `coverage`.
 */
export const SCREENS = [
  {
    id: 'home',
    label: 'Home',
    path: '/',
    coverageGroup: 'core',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/`)
      await waitVisible(page, '[data-testid="workspace-shell"]')
      await waitVisible(page, 'textarea, [contenteditable="true"], .composer')
    },
  },
  {
    id: 'chat-activity',
    label: 'Chat (atividade + propostas Code/MCP/Plugin/Skill)',
    path: `/chats/${CHAT_CONV_ID}`,
    coverageGroup: 'core',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/chats/${CHAT_CONV_ID}`)
      await waitVisible(page, '[data-testid="workspace-shell"]')
      await waitVisible(page, '.chat, [data-testid="chat-header-left"]')
      await page.getByText('Preparei as propostas e verificações abaixo').first().waitFor({ state: 'visible', timeout: 12_000 })
    },
  },
  {
    id: 'chat-approvals',
    label: 'Chat (cartões de plano, pergunta e reauth MCP)',
    path: `/chats/${APPROVALS_CONV_ID}`,
    coverageGroup: 'core',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/chats/${APPROVALS_CONV_ID}`)
      await waitVisible(page, '[data-testid="workspace-shell"]')
      await page.getByText('Antes de executar, preciso da sua resposta').first().waitFor({ state: 'visible', timeout: 12_000 })
    },
  },
  {
    id: 'code-workbench',
    label: 'Code (painel lateral aberto + permissão pendente)',
    path: `/chats/${CODE_CONV_ID}`,
    coverageGroup: 'core',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/chats/${CODE_CONV_ID}`)
      await waitVisible(page, '[data-testid="code-workbench-toggle"]')
      const toggle = page.locator('[data-testid="code-workbench-toggle"]').first()
      const pressed = await toggle.getAttribute('aria-pressed')
      if (pressed !== 'true') {
        await toggle.click()
      }
      await waitVisible(page, '.code-workbench, [data-testid="code-workbench-panel"]')
    },
  },
  {
    id: 'pulse',
    label: 'Pulse',
    path: '/pulse',
    coverageGroup: 'core',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/pulse`)
      await waitVisible(page, '[data-testid="workspace-shell"]')
      await page.getByText('Temos 2 entregas em revisão').first().waitFor({ state: 'visible', timeout: 12_000 })
    },
  },
  {
    id: 'projects',
    label: 'Projetos (galeria)',
    path: '/projects',
    coverageGroup: 'core',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/projects`)
      await waitVisible(page, '[data-testid="workspace-shell"]')
      await page.getByText('Pagamentos Core').first().waitFor({ state: 'visible', timeout: 12_000 })
    },
  },
  {
    id: 'project-detail',
    label: 'Projeto (detalhe)',
    path: `/projects/${PROJECT_ID}`,
    coverageGroup: 'core',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/projects/${PROJECT_ID}`)
      await waitVisible(page, '[data-testid="workspace-shell"]')
      await page.getByText('Pagamentos Core').first().waitFor({ state: 'visible', timeout: 12_000 })
    },
  },
  {
    id: 'settings-general',
    label: 'Configurações — Geral',
    path: '/settings/general',
    coverageGroup: 'settings',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/settings/general`)
      await waitVisible(page, 'h1')
    },
  },
  {
    id: 'settings-pulse-voice',
    label: 'Configurações — Pulse & Voz',
    path: '/settings/pulse-voice',
    coverageGroup: 'settings',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/settings/pulse-voice`)
      await waitVisible(page, 'h1')
    },
  },
  {
    id: 'settings-ai-models',
    label: 'Configurações — IA & Modelos',
    path: '/settings/ai-models',
    coverageGroup: 'settings',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/settings/ai-models`)
      await waitVisible(page, 'h1')
    },
  },
  {
    id: 'settings-channels-mobile',
    label: 'Configurações — Canais & Mobile',
    path: '/settings/channels-mobile',
    coverageGroup: 'settings',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/settings/channels-mobile`)
      await waitVisible(page, 'h1')
    },
  },
  {
    id: 'settings-capabilities',
    label: 'Configurações — Capacidades',
    path: '/settings/capabilities',
    coverageGroup: 'settings',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/settings/capabilities`)
      await waitVisible(page, 'h1')
    },
  },
  {
    id: 'settings-privacy-server',
    label: 'Configurações — Privacidade & Servidor',
    path: '/settings/privacy-server',
    coverageGroup: 'settings',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/settings/privacy-server`)
      await waitVisible(page, 'h1')
    },
  },
  {
    id: 'library',
    label: 'Biblioteca',
    path: '/library/skills',
    coverageGroup: 'core',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/library/skills`)
      await waitVisible(page, '[data-testid="library-hub-page"]')
    },
  },
  {
    id: 'modal-preferences',
    label: 'Modal — Preferências',
    path: '/',
    coverageGroup: 'overlays',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/`)
      await waitVisible(page, '[data-testid="workspace-shell"]')
      await page.evaluate(() => {
        globalThis.window.dispatchEvent(new globalThis.CustomEvent('orin:open-preferences', { detail: { tab: 'appearance' } }))
      })
      await waitVisible(page, '[role="dialog"]')
    },
  },
  {
    id: 'modal-plugin-install',
    label: 'Modal — Instalação de Plugin',
    path: '/settings/capabilities#plugins',
    coverageGroup: 'overlays',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/settings/capabilities#plugins`)
      await waitVisible(page, 'button.plugins-section__install')
      await page.locator('button.plugins-section__install').first().click()
      await waitVisible(page, '[role="dialog"]')
    },
  },
  {
    id: 'modal-session-delete',
    label: 'Modal — Diálogo de Sessão (Apagar)',
    path: '/',
    coverageGroup: 'overlays',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/`)
      await waitVisible(page, '[data-testid="workspace-shell"]')
      const sessionLink = page.getByText('Arquitetura Auth JWT').first()
      await sessionLink.waitFor({ state: 'visible', timeout: 12_000 })
      await sessionLink.click({ button: 'right' })
      await waitVisible(page, '[data-testid="session-context-menu"]')
      await page.locator('[data-testid="session-context-menu"]').getByText('Apagar').first().click()
      await waitVisible(page, '[data-testid="session-delete-dialog"]')
    },
  },
  {
    id: 'popover-quota',
    label: 'Popover — Cota de Uso',
    path: `/chats/${CHAT_CONV_ID}`,
    coverageGroup: 'overlays',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/chats/${CHAT_CONV_ID}`)
      await waitVisible(page, '[data-testid="quota-ring-trigger"]')
      await page.locator('[data-testid="quota-ring-trigger"]').first().click()
      await waitVisible(page, '[data-testid="quota-popover-panel"]')
      await waitVisible(page, 'button.quota-popover__refresh:not(:disabled)')
    },
  },
  {
    id: 'popover-chat-overflow',
    label: 'Popover — Menu do Cabeçalho da Conversa',
    path: `/chats/${CHAT_CONV_ID}`,
    coverageGroup: 'overlays',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/chats/${CHAT_CONV_ID}`)
      await waitVisible(page, '[data-testid="chat-header-more-button"]')
      await page.locator('[data-testid="chat-header-more-button"]').first().click()
      await waitVisible(page, '[data-testid="chat-header-overflow-menu"]')
    },
  },
  {
    id: 'onboarding',
    label: 'Onboarding',
    path: '/onboarding',
    coverageGroup: 'standalone',
    async open(page, baseUrl) {
      await gotoScreen(page, `${baseUrl}/onboarding`)
      await waitVisible(page, 'h1, h2, .onboarding')
      // O avatar troca o desenho provisório pelo canvas quando termina de carregar
      await page.locator('.pulse-clay__fallback').first().waitFor({ state: 'detached', timeout: 15_000 })
    },
  },
]

/**
 * Resolves a comma-separated list of screen IDs (or all screens if omitted).
 * @param {string | string[] | null | undefined} filter
 */
export function resolveScreens(filter) {
  if (!filter) return SCREENS
  const requested = Array.isArray(filter)
    ? filter.flatMap((part) => String(part).split(','))
    : String(filter).split(',')
  const clean = requested.map((s) => s.trim()).filter(Boolean)
  if (clean.length === 0) return SCREENS

  const byId = new Map(SCREENS.map((s) => [s.id, s]))
  const resolved = []
  for (const id of clean) {
    const found = byId.get(id)
    if (!found) {
      const available = SCREENS.map((s) => s.id).join(', ')
      throw new Error(`Unknown screen "${id}". Available screens: ${available}`)
    }
    resolved.push(found)
  }
  return resolved
}
