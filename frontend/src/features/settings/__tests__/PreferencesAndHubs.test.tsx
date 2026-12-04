import { fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import type { ProviderName } from '../../../api/providers'
import { ThemeProvider } from '../../../app/ThemeContext'
import { AboutSection } from '../AboutSection'
import { BrowserSection } from '../BrowserSection'
import { IntegrationsHubPage, type IntegrationsTab } from '../IntegrationsHubPage'
import { LibraryHubPage, type LibraryTab } from '../LibraryHubPage'
import { PreferencesModal, type PreferencesTab } from '../PreferencesModal'
import { resetSettingsBadgeCache, useSettingsBadges } from '../useSettingsBadges'


function createMockClient() {
  const fetchImpl = vi.fn<typeof fetch>((input) => {
    const url = String(input)
    if (url.includes('/v1/runtime/settings')) {
      return Promise.resolve(
        new Response(JSON.stringify({ max_iterations: 24, subagent_max_iterations: 48 }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    }
    if (url.includes('/v1/code-mode/settings')) {
      return Promise.resolve(
        new Response(
          JSON.stringify({
            autonomy: 'approval_required',
            monitoring_enabled: true,
            system_notifications: false,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      )
    }
    if (url.includes('/v1/installation')) {
      return Promise.resolve(
        new Response(
          JSON.stringify({
            installation_kind: 'development',
            current_version: '0.1.12',
            installed_versions: [],
            latest_release: null,
            latest_release_error: null,
            update_available: false,
            checked_at: '2026-10-17T00:00:00Z',
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      )
    }
    if (url.includes('/v1/skills')) {
      return Promise.resolve(
        new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    }
    if (url.includes('/v1/plugins')) {
      return Promise.resolve(
        new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    }
    if (url.includes('/v1/mcp/servers')) {
      return Promise.resolve(
        new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    }
    if (url.includes('/v1/memory')) {
      return Promise.resolve(
        new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    }
    if (url.includes('/v1/schedules')) {
      return Promise.resolve(
        new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    }
    if (url.includes('/v1/vision-model')) {
      return Promise.resolve(
        new Response(JSON.stringify({ provider: null, model_id: null, mode: 'automatic' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    }
    if (url.endsWith('/keys')) {
      return Promise.resolve(
        new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    }
    if (url.endsWith('/models')) {
      return Promise.resolve(
        new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    }
    if (url.includes('/v1/providers/')) {
      return Promise.resolve(
        new Response(JSON.stringify({ provider: 'openai', enabled: true }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    }
    return Promise.resolve(
      new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
  })

  return {
    client: new ApiClient({
      fetchImpl,
      csrfToken: 'test-csrf',
      maxAttempts: 1,
      createIdempotencyKey: () => 'test-idempotency',
    }),
    fetchImpl,
  }
}

describe('PreferencesModal & Sidebar Hubs', () => {
  beforeEach(() => {
    window.localStorage.clear()
    document.documentElement.removeAttribute('data-theme')
    document.documentElement.removeAttribute('data-accent')
    document.documentElement.removeAttribute('data-ambient')
    resetSettingsBadgeCache()
  })

  it('returns null when open is false', () => {
    const { client } = createMockClient()
    render(
      <MemoryRouter>
        <ThemeProvider>
          <PreferencesModal open={false} onClose={vi.fn()} client={client} />
        </ThemeProvider>
      </MemoryRouter>,
    )
    expect(screen.queryByRole('dialog', { name: /Settings/i })).toBeNull()
  })

  it('switches theme mode, accent, glass intensity, and ambient in real time inside PreferencesModal and switches across the 6 hubs', async () => {
    const user = userEvent.setup()
    const onClose = vi.fn()
    const { client } = createMockClient()

    render(
      <MemoryRouter>
        <ThemeProvider>
          <PreferencesModal open={true} initialTab="appearance" onClose={onClose} client={client} />
        </ThemeProvider>
      </MemoryRouter>,
    )

    const dialog = screen.getByRole('dialog', { name: /Settings/i })
    expect(dialog).toBeInTheDocument()

    // Select Warm Frosted (Light) theme
    await user.click(screen.getByTestId('theme-mode-light'))
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')

    // Select Carbon theme
    await user.click(screen.getByTestId('theme-mode-carbon'))
    expect(document.documentElement.getAttribute('data-theme')).toBe('carbon')

    // Select Midnight theme
    await user.click(screen.getByTestId('theme-mode-midnight'))
    expect(document.documentElement.getAttribute('data-theme')).toBe('midnight')

    // Select Forest theme
    await user.click(screen.getByTestId('theme-mode-forest'))
    expect(document.documentElement.getAttribute('data-theme')).toBe('forest')

    // Select Obsidian Dark theme
    await user.click(screen.getByTestId('theme-mode-dark'))
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')

    // Select System theme
    await user.click(screen.getByTestId('theme-mode-system'))
    expect(document.documentElement.getAttribute('data-theme-preference')).toBe('system')

    // Select Emerald and Rose accents
    await user.click(screen.getByTestId('theme-accent-emerald'))
    expect(document.documentElement.getAttribute('data-accent')).toBe('emerald')
    await user.click(screen.getByTestId('theme-accent-rose'))
    expect(document.documentElement.getAttribute('data-accent')).toBe('rose')

    // Select Liquid Glass intensity
    await user.click(screen.getByTestId('theme-glass-vivid'))
    expect(document.documentElement.getAttribute('data-glass')).toBe('vivid')

    // Toggle ambient off
    await user.click(screen.getByTestId('theme-ambient-toggle'))
    expect(document.documentElement.getAttribute('data-ambient')).toBe('off')

    // Navigate across the 6 canonical hubs
    const pulseTab = screen.getByTestId('settings-hub-tab-pulse-voice')
    await user.click(pulseTab)
    expect(pulseTab).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByTestId('settings-hub-pulse-voice')).toBeInTheDocument()

    const aiTab = screen.getByTestId('settings-hub-tab-ai-models')
    await user.click(aiTab)
    expect(aiTab).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByTestId('settings-hub-ai-models')).toBeInTheDocument()

    const channelsTab = screen.getByTestId('settings-hub-tab-channels-mobile')
    await user.click(channelsTab)
    expect(channelsTab).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByTestId('settings-hub-channels-mobile')).toBeInTheDocument()

    const capabilitiesTab = screen.getByTestId('settings-hub-tab-capabilities')
    await user.click(capabilitiesTab)
    expect(capabilitiesTab).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByTestId('settings-hub-capabilities')).toBeInTheDocument()

    const privacyTab = screen.getByTestId('settings-hub-tab-privacy-server')
    await user.click(privacyTab)
    expect(privacyTab).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByTestId('settings-hub-privacy-server')).toBeInTheDocument()
  })

  it('closes PreferencesModal on Escape and stops propagation to parent listeners', () => {
    const onClose = vi.fn()
    const parentKeyDown = vi.fn()
    const { client } = createMockClient()

    render(
      <div onKeyDown={parentKeyDown}>
        <MemoryRouter>
          <ThemeProvider>
            <PreferencesModal open={true} initialTab="appearance" onClose={onClose} client={client} />
          </ThemeProvider>
        </MemoryRouter>
      </div>,
    )

    const dialog = screen.getByRole('dialog', { name: /Settings/i })
    fireEvent.keyDown(dialog, { key: 'Escape', bubbles: true })

    expect(onClose).toHaveBeenCalledTimes(1)
    expect(parentKeyDown).not.toHaveBeenCalled()
  })

  it('renders LibraryHubPage with Skills, Plugins, and Memória tabs and switches tabs', async () => {
    const user = userEvent.setup()
    const { client } = createMockClient()

    render(
      <MemoryRouter initialEntries={['/library/skills']}>
        <LibraryHubPage activeTab="skills" client={client} />
      </MemoryRouter>,
    )

    expect(screen.getByRole('heading', { name: /Biblioteca/i })).toBeInTheDocument()
    const skillsTab = screen.getByRole('tab', { name: /Skills/i })
    const pluginsTab = screen.getByRole('tab', { name: /Plugins/i })
    const memoryTab = screen.getByRole('tab', { name: /Memória/i })

    expect(skillsTab).toHaveAttribute('aria-selected', 'true')
    expect(pluginsTab).toHaveAttribute('aria-selected', 'false')
    expect(memoryTab).toHaveAttribute('aria-selected', 'false')

    await user.click(pluginsTab)
    expect(pluginsTab).toHaveAttribute('aria-selected', 'true')

    await user.click(memoryTab)
    expect(memoryTab).toHaveAttribute('aria-selected', 'true')
  })

  it('renders IntegrationsHubPage with tabs and opens ProviderDetail inside a right Slide-Over drawer that traps Escape', async () => {
    const user = userEvent.setup()
    const parentKeyDown = vi.fn()
    const { client } = createMockClient()

    render(
      <div onKeyDown={parentKeyDown}>
        <MemoryRouter initialEntries={['/integrations/providers/openai']}>
          <IntegrationsHubPage activeTab="providers" selectedProvider="openai" client={client} />
        </MemoryRouter>
      </div>,
    )

    expect(screen.getByRole('heading', { name: /Integrações/i })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: /Providers & Modelos/i })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('tab', { name: /Servidores MCP/i })).toHaveAttribute('aria-selected', 'false')

    // ProviderDetail is rendered inside the slide-over drawer slot
    const drawerSlot = screen.getByTestId('settings-drawer-slot')
    expect(drawerSlot).toBeInTheDocument()
    expect(drawerSlot).toHaveClass('slide-over-drawer')
    expect(within(drawerSlot).getByRole('region', { name: 'OpenAI' })).toBeInTheDocument()

    // Pressing Escape inside the drawer closes it and calls stopPropagation
    fireEvent.keyDown(drawerSlot, { key: 'Escape', bubbles: true })
    expect(parentKeyDown).not.toHaveBeenCalled()
    expect(screen.queryByTestId('settings-drawer-slot')).toBeNull()

    // Switching to MCP tab renders MCP section
    await user.click(screen.getByRole('tab', { name: /Servidores MCP/i }))
    expect(screen.getByRole('tab', { name: /Servidores MCP/i })).toHaveAttribute('aria-selected', 'true')
  })

  it('closes only PreferencesModal on Escape when stacked above IntegrationsHubPage slide-over drawer', () => {
    const onCloseModal = vi.fn()
    const { client } = createMockClient()

    render(
      <MemoryRouter initialEntries={['/integrations/providers/openai']}>
        <ThemeProvider>
          <IntegrationsHubPage activeTab="providers" selectedProvider="openai" client={client} />
          <PreferencesModal open={true} initialTab="appearance" onClose={onCloseModal} client={client} />
        </ThemeProvider>
      </MemoryRouter>,
    )

    // Both drawer and modal are mounted
    expect(screen.getByTestId('settings-drawer-slot')).toBeInTheDocument()
    const dialog = screen.getByRole('dialog', { name: /Settings/i })

    // Escape on document.body or inside dialog closes only PreferencesModal, leaving drawer open
    fireEvent.keyDown(document.body, { key: 'Escape', bubbles: true })
    expect(onCloseModal).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('settings-drawer-slot')).toBeInTheDocument()

    fireEvent.keyDown(dialog, { key: 'Escape', bubbles: true })
    expect(onCloseModal).toHaveBeenCalledTimes(2)
    expect(screen.getByTestId('settings-drawer-slot')).toBeInTheDocument()
  })

  it('falls back safely when invalid tab or provider props are supplied at runtime', () => {
    const { client } = createMockClient()

    render(
      <MemoryRouter initialEntries={['/integrations/providers/nonexistent']}>
        <ThemeProvider>
          <PreferencesModal
            open={true}
            initialTab={'invalid-tab' as PreferencesTab}
            onClose={vi.fn()}
            client={client}
          />
          <LibraryHubPage activeTab={'invalid-lib' as LibraryTab} client={client} />
          <IntegrationsHubPage
            activeTab={'invalid-int' as IntegrationsTab}
            selectedProvider={'invalid-provider' as ProviderName}
            client={client}
          />
        </ThemeProvider>
      </MemoryRouter>,
    )

    expect(screen.getByTestId('settings-hub-tab-general')).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByTestId('library-tab-skills')).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByTestId('integrations-tab-providers')).toHaveAttribute('aria-selected', 'true')
    expect(screen.queryByTestId('settings-drawer-slot')).toBeNull()
  })

  it('deduplicates concurrent useSettingsBadges calls across multiple mounted consumers', async () => {
    const { client, fetchImpl } = createMockClient()

    function BadgeConsumer() {
      const badges = useSettingsBadges(client)
      return <span data-testid="badge-consumer">{badges.version?.value ?? 'loading'}</span>
    }

    render(
      <div>
        <BadgeConsumer />
        <BadgeConsumer />
      </div>,
    )

    await screen.findAllByText('v0.1.12')
    const installationCalls = fetchImpl.mock.calls.filter(([input]) => String(input).includes('/v1/installation'))
    expect(installationCalls).toHaveLength(1)
  })

  it('shows a version-deletion specific alert in AboutSection when removing an old version fails', async () => {
    const user = userEvent.setup()
    vi.spyOn(window, 'confirm').mockReturnValue(true)

    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = String(input)
      if (url.includes('/v1/installation/versions/') && init?.method === 'DELETE') {
        return Promise.resolve(
          new Response(JSON.stringify({ detail: 'locked' }), {
            status: 500,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      if (url.includes('/v1/installation/status')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              installation_kind: 'installed',
              current_version: '0.8.0',
              installed_versions: [
                { version: '0.8.0', is_current: true, removable: false },
                { version: '0.7.8', is_current: false, removable: true },
              ],
              latest_release: { version: '0.8.0', url: 'https://github.com/carlos-edu2367/orin/releases/tag/v0.8.0' },
              latest_release_error: null,
              update_available: false,
              checked_at: '2026-10-17T00:00:00Z',
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      return Promise.resolve(
        new Response(JSON.stringify({ state: 'idle' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    })

    const client = new ApiClient({
      fetchImpl,
      csrfToken: 'test-csrf',
      maxAttempts: 1,
      createIdempotencyKey: () => 'test-idempotency',
    })

    render(
      <MemoryRouter>
        <AboutSection client={client} />
      </MemoryRouter>,
    )

    const deleteBtn = await screen.findByRole('button', { name: /Excluir versão antiga/i })
    await user.click(deleteBtn)

    expect(await screen.findByRole('alert')).toHaveTextContent('Não foi possível excluir essa versão.')
    expect(screen.queryByText('Não foi possível consultar a instalação.')).toBeNull()
  })

  it('installs, activates, tests, toggles, and removes Playwright MCP from BrowserSection in 1 click', async () => {
    const user = userEvent.setup()
    let servers: Array<Record<string, unknown>> = []

    const makeDetail = (state: string) => ({
      server_id: 'srv-pw',
      slug: 'playwright',
      display_name: 'Playwright',
      transport: 'stdio',
      command: 'npx',
      args: ['-y', '@playwright/mcp@0.0.28', '--isolated'],
      url: null,
      secret_names: [],
      catalog_id: 'playwright',
      state,
      state_reason: '',
      protocol_version: '2024-11-05',
      tool_count: 14,
      auth_kind: 'none',
      tools: [{ name: 'browser_navigate', description: 'Navigate to URL', enabled: true }],
    })

    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/v1/mcp/servers') && method === 'GET') {
        return Promise.resolve(
          new Response(JSON.stringify(servers), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      if (url.endsWith('/v1/mcp/servers') && method === 'POST') {
        const created = makeDetail('pending_approval')
        servers = [created]
        return Promise.resolve(
          new Response(JSON.stringify(created), {
            status: 201,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      if (url.endsWith('/v1/mcp/servers/srv-pw/approve') && method === 'POST') {
        const active = makeDetail('active')
        servers = [active]
        return Promise.resolve(
          new Response(JSON.stringify(active), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      if (url.endsWith('/v1/mcp/servers/srv-pw/test') && method === 'POST') {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              connected: true,
              protocol_version: '2024-11-05',
              tools: ['browser_navigate', 'browser_click'],
              error: null,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      if (url.endsWith('/v1/mcp/servers/srv-pw/enabled') && method === 'PUT') {
        const body = JSON.parse(String(init?.body ?? '{}')) as { enabled: boolean }
        const next = makeDetail(body.enabled ? 'active' : 'disabled')
        servers = [next]
        return Promise.resolve(
          new Response(JSON.stringify(next), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      if (url.endsWith('/v1/mcp/servers/srv-pw') && method === 'DELETE') {
        servers = []
        return Promise.resolve(new Response(null, { status: 204 }))
      }
      return Promise.resolve(
        new Response(JSON.stringify({}), { status: 200, headers: { 'Content-Type': 'application/json' } }),
      )
    })

    const client = new ApiClient({
      fetchImpl,
      csrfToken: 'test-csrf',
      maxAttempts: 1,
      createIdempotencyKey: () => 'test-idempotency',
    })

    render(
      <MemoryRouter>
        <BrowserSection client={client} />
      </MemoryRouter>,
    )

    expect(await screen.findByRole('heading', { name: /Playwright MCP/i })).toBeInTheDocument()
    expect(screen.getByText(/npx -y @playwright\/mcp@0\.0\.28/i)).toBeInTheDocument()

    const installBtn = await screen.findByRole('button', { name: /Instalar e ativar Playwright MCP/i })
    await user.click(installBtn)

    expect(await screen.findByTestId('playwright-mcp-status')).toHaveTextContent('Ativo')
    expect(screen.getByRole('button', { name: /Testar conexão/i })).toBeInTheDocument()

    const disableBtn = screen.getByRole('button', { name: /Desativar/i })
    await user.click(disableBtn)
    expect(await screen.findByTestId('playwright-mcp-status')).toHaveTextContent('Desativado')

    const enableBtn = screen.getByRole('button', { name: /^Ativar$/i })
    await user.click(enableBtn)
    expect(await screen.findByTestId('playwright-mcp-status')).toHaveTextContent('Ativo')

    const removeBtn = screen.getByRole('button', { name: /Remover/i })
    await user.click(removeBtn)
    expect(await screen.findByRole('button', { name: /Instalar e ativar Playwright MCP/i })).toBeInTheDocument()
  })

  it('recovers gracefully when Playwright MCP creation succeeds but approval fails on first try', async () => {
    const user = userEvent.setup()
    let approveAttempts = 0
    const pendingServer = {
      server_id: 'srv-pw',
      slug: 'playwright',
      display_name: 'Playwright',
      transport: 'stdio',
      command: 'npx',
      args: ['-y', '@playwright/mcp@0.0.28', '--isolated'],
      url: null,
      secret_names: [],
      catalog_id: 'playwright',
      state: 'pending_approval',
      state_reason: '',
      protocol_version: '2024-11-05',
      tool_count: 0,
      auth_kind: 'none',
      tools: [],
    }

    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/v1/mcp/servers') && method === 'GET') {
        return Promise.resolve(new Response(JSON.stringify([]), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      }
      if (url.endsWith('/v1/mcp/servers') && method === 'POST') {
        return Promise.resolve(new Response(JSON.stringify(pendingServer), { status: 201, headers: { 'Content-Type': 'application/json' } }))
      }
      if (url.endsWith('/v1/mcp/servers/srv-pw/approve') && method === 'POST') {
        approveAttempts += 1
        if (approveAttempts === 1) {
          return Promise.resolve(new Response(JSON.stringify({ detail: 'npx missing' }), { status: 500, headers: { 'Content-Type': 'application/json' } }))
        }
        return Promise.resolve(
          new Response(JSON.stringify({ ...pendingServer, state: 'active', tool_count: 14 }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      if (url.endsWith('/v1/mcp/servers/srv-pw/test') && method === 'POST') {
        return Promise.resolve(
          new Response(JSON.stringify({ connected: true, protocol_version: '2024-11-05', tools: ['browser_navigate'], error: null }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    })

    const client = new ApiClient({
      fetchImpl,
      csrfToken: 'test-csrf',
      maxAttempts: 1,
      createIdempotencyKey: () => 'test-idempotency',
    })

    render(
      <MemoryRouter>
        <BrowserSection client={client} />
      </MemoryRouter>,
    )

    const installBtn = await screen.findByRole('button', { name: /Instalar e ativar Playwright MCP/i })
    await user.click(installBtn)

    // Shows error alert and keeps pending_approval state so user can retry activation without re-creating
    expect(await screen.findByRole('alert')).toHaveTextContent(/Node\.js \(npx\)/i)
    expect(screen.getByTestId('playwright-mcp-status')).toHaveTextContent('Pendente de aprovação')

    const retryBtn = screen.getByRole('button', { name: /Ativar Playwright MCP/i })
    await user.click(retryBtn)

    expect(await screen.findByTestId('playwright-mcp-status')).toHaveTextContent('Ativo')
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('exports diagnostics from AboutSection via desktop bridge when available', async () => {
    const user = userEvent.setup()
    const exportDiagnostics = vi.fn().mockResolvedValue({ ok: true, path: 'C:/Downloads/orin-diagnostics.zip' })
    const prevDesktop = window.orinDesktop
    window.orinDesktop = {
      ...(prevDesktop ?? { onUpdateAvailable: () => () => {} }),
      exportDiagnostics,
    }
    try {
      const { client } = createMockClient()
      render(
        <MemoryRouter>
          <AboutSection client={client} />
        </MemoryRouter>,
      )
      const btn = await screen.findByRole('button', { name: 'Exportar diagnóstico' })
      await user.click(btn)
      expect(exportDiagnostics).toHaveBeenCalledTimes(1)
      expect(await screen.findByText(/orin-diagnostics\.zip/)).toBeInTheDocument()
    } finally {
      window.orinDesktop = prevDesktop
    }
  })
})


