import { expect, test } from '@playwright/test'
import { CONVERSATION_ID, expectNoSeriousA11yViolations, mockChat, setTheme } from '../support/w7Chat'
import { mockSettings } from '../support/w7Settings'

test.describe('W7 settings editors (Batch E)', () => {
  test('the permissions editor shows provenance and adds a rule to the folder’s local layer', async ({ page }) => {
    const sent = await mockSettings(page)
    await page.goto('/settings/permissions?conversation=conv-w7')
    const permissions = page.locator('#section-permissions')
    await expect(permissions.getByRole('heading', { level: 2, name: 'Permissões' })).toBeVisible()
    await expect(permissions.getByText('C:/ProgramData/Orin/managed-settings.json')).toBeVisible()
    await expect(permissions.getByRole('button', { name: /Remover Read\(\.\/\.env\)/ })).toHaveCount(0)
    await expectNoSeriousA11yViolations(page)
    await permissions.getByRole('textbox', { name: 'Regra' }).fill('WebFetch(domain:docs.python.org)')
    await permissions.getByRole('combobox', { name: 'Onde salvar' }).selectOption('local')
    await permissions.getByRole('button', { name: 'Adicionar' }).click()
    await expect.poll(() => sent.find((item) => item.method === 'PUT')?.body).toEqual({
      layer: 'local', kind: 'allow', rule: 'WebFetch(domain:docs.python.org)', op: 'add', conversation_id: 'conv-w7',
    })
  })

  test('a shared server says the editors are local-only', async ({ page }) => {
    await mockSettings(page, ({ path }) => (path.startsWith('/v1/settings/') ? { status: 404, body: { error: { code: 'not_found', category: 'NOT_FOUND' } } } : undefined))
    await page.goto('/settings/hooks')
    await expect(page.locator('#section-hooks').getByRole('alert')).toContainText('Este editor existe só no Orin local')
  })

  test('hooks, agents, output styles, keybindings and trusted folders have no serious accessibility problem in the light theme', async ({ page }) => {
    await setTheme(page, 'light')
    await mockSettings(page)
    for (const [path, sectionSelector, heading] of [
      ['/settings/hooks?conversation=conv-w7', '#section-hooks', 'Hooks'],
      ['/settings/agents?conversation=conv-w7', '#section-agents', 'Agentes'],
      ['/settings/output-styles?conversation=conv-w7', '#section-output-styles', 'Estilo de resposta'],
      ['/settings/keybindings', '#section-keybindings', 'Atalhos'],
      ['/settings/trusted-folders', '#section-trusted-folders', 'Pastas confiáveis'],
    ] as const) {
      await page.goto(path)
      await expect(page.locator(`${sectionSelector} .settings-section__head`).getByRole('heading', { level: 2, name: heading })).toBeVisible()
      await expect(page.locator(sectionSelector).getByText('Carregando…')).toHaveCount(0)
      await expectNoSeriousA11yViolations(page)
    }
  })

  test('a keybindings file with an error cannot be saved', async ({ page }) => {
    const sent = await mockSettings(page)
    await page.goto('/settings/keybindings')
    const section = page.locator('#section-keybindings')
    const editor = section.getByRole('textbox', { name: 'keybindings.json' })
    await editor.fill('{ "bindings": [ { "context": "Nada", "bindings": { "ctrl+k": "chat:submit" } } ] }')
    await expect(section.getByRole('status', { name: 'Erros' })).toBeVisible()
    await expect(section.getByRole('button', { name: 'Salvar' })).toBeDisabled()
    expect(sent.some((item) => item.method === 'PUT')).toBe(false)
  })

  test('/permissions in a chat opens the editor on that conversation’s folder', async ({ page }) => {
    await mockChat(page, ({ path }) => (path === '/v1/settings/effective' ? { body: { project_root: 'C:/Projetos/pagamentos', trusted: true, writable: {}, permissions: {} } } : undefined))
    await page.goto(`/chats/${CONVERSATION_ID}`)
    const input = page.getByRole('textbox', { name: 'Mensagem' })
    await input.fill('/permissions')
    await input.press('Enter')
    await expect(page).toHaveURL(new RegExp(`/settings/privacy-server\\?conversation=${CONVERSATION_ID}#permissions$`))
    await expect(page.locator('#section-permissions').getByText('Pasta:')).toContainText('C:/Projetos/pagamentos')
  })
})
