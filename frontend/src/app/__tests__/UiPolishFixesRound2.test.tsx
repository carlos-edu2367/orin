import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ThemeProvider } from '../ThemeContext'
import { RuntimeSettingsPage } from '../../features/settings/RuntimeSettingsPage'
import { AboutSection } from '../../features/settings/AboutSection'
import { WorkspaceNavigation } from '../../features/projects/WorkspaceNavigation'
import { ContextIndicator } from '../../features/conversations/ContextIndicator'
import type { ApiClient } from '../../api/client'
import stylesheet from '../../styles/agentos.css?raw'

vi.mock('../useSession', () => ({
  useSession: () => ({
    status: 'ready',
    user: { id: 'u-1', name: 'Carlos', role: 'admin' },
    capabilities: {
      ui_updater: true,
      local_workspaces: true,
      profile_files: false,
      multi_user: false,
    },
    refresh: vi.fn(),
  }),
}))

afterEach(() => {
  cleanup()
})

function createMockClient(overrides?: Partial<Record<string, unknown>>): ApiClient {
  return {
    createMutationIntent: () => ({ id: 'intent-1' }),
    request: vi.fn(
      async ({
        path: reqPath,
        method,
        body,
        parse,
      }: {
        path: string
        method?: string
        body?: unknown
        parse?: (raw: unknown) => unknown
      }) => {
        const respond = (raw: unknown) => (typeof parse === 'function' ? parse(raw) : raw)
        if (overrides && reqPath in overrides) {
          const custom = overrides[reqPath]
          const raw = typeof custom === 'function' ? custom({ path: reqPath, method, body }) : custom
          return respond(raw)
        }
        if (reqPath === '/v1/settings/runtime') {
          return respond({ max_iterations: 24, subagent_max_iterations: 48 })
        }
        if (reqPath === '/v1/code-mode/settings' || reqPath === '/v1/settings/code-mode') {
          if (method === 'PUT') return respond(body)
          return respond({
            autonomy: 'approval_required',
            monitoring_enabled: true,
            system_notifications: true,
          })
        }
        if (reqPath === '/v1/installation/status') {
          return respond({
            installation_kind: 'installed',
            current_version: '0.4.0',
            latest_release: { version: '0.5.0', url: 'https://example.com/v0.5.0' },
            latest_release_error: null,
            update_available: true,
            installed_versions: [{ version: '0.4.0', is_current: true, removable: false }],
            checked_at: '2026-10-17T00:00:00Z',
          })
        }
        if (reqPath === '/v1/installation/update/status') {
          return respond({
            state: 'downloading',
            current_version: '0.4.0',
            version: '0.5.0',
            label: 'Baixando a versão 0.5.0',
            progress: 0.42,
            bytes_done: 42 * 1048576,
            bytes_total: 100 * 1048576,
            speed: 5 * 1048576,
            notes: null,
            error: null,
            last_attempt: null,
          })
        }
        if (reqPath === '/v1/workspaces/inspect') {
          return respond({
            path: 'C:\\Users\\carlos\\Documents\\meu-projeto',
            exists: true,
            is_directory: true,
            writable: true,
            entry_count: 12,
            entries_truncated: false,
            risk: 'none',
          })
        }
        if (reqPath === '/v1/conversations') {
          return respond({ items: [] })
        }
        if (reqPath === '/v1/projects/sidebar') {
          return respond({ items: [] })
        }
        return respond({})
      },
    ),
  } as unknown as ApiClient
}

describe('UI Polish Fixes Round 2 (Dropdowns, Update Progress, Project Folder Picker, Sidebar Tabs)', () => {
  it('renders a custom styled dropdown in RuntimeSettingsPage for Autonomia padrão with option descriptions and keyboard navigation', async () => {
    const client = createMockClient()
    render(
      <ThemeProvider>
        <MemoryRouter>
          <RuntimeSettingsPage client={client} embedded />
        </MemoryRouter>
      </ThemeProvider>,
    )

    const trigger = await screen.findByTestId('custom-select-trigger')
    expect(trigger).toBeInTheDocument()
    expect(trigger).toHaveTextContent('Sempre pedir aprovação')

    // Disabled until the saved settings arrive: an earlier click is ignored.
    await waitFor(() => expect(trigger).toBeEnabled())
    fireEvent.click(trigger)
    const listbox = await screen.findByRole('listbox')
    expect(listbox).toBeInTheDocument()

    const fullAutonomyOption = screen.getByRole('option', { name: /Sem restrições/i })
    expect(fullAutonomyOption).toHaveTextContent(/Nada pede confirmação/)
    expect(fullAutonomyOption).toHaveTextContent(/Continuam valendo/)
    fireEvent.click(fullAutonomyOption)

    expect(trigger).toHaveTextContent('Sem restrições')
  })

  it('renders styled progress card and progressbar in AboutSection during update download', async () => {
    const client = createMockClient()
    render(
      <ThemeProvider>
        <MemoryRouter>
          <AboutSection client={client} />
        </MemoryRouter>
      </ThemeProvider>,
    )

    const progress = await screen.findByRole('progressbar', { name: 'Progresso do download da atualização' })
    expect(progress).toHaveClass('orin-progress')

    expect(stylesheet).toContain('.orin-progress')
    expect(stylesheet).toContain('::-webkit-progress-value')
  })

  it('provides a native folder picker button inside the Criar projeto dialog that populates the workspace path input', async () => {
    const client = createMockClient()
    render(
      <ThemeProvider>
        <MemoryRouter>
          <WorkspaceNavigation client={client} initialView="projects" />
        </MemoryRouter>
      </ThemeProvider>,
    )

    const newProjectBtn = await screen.findByRole('button', { name: /Create project/i })
    fireEvent.click(newProjectBtn)

    const pickFolderBtn = await screen.findByTestId('new-project-pick-folder')
    expect(pickFolderBtn).toBeInTheDocument()

    fireEvent.click(pickFolderBtn)

    const pathInput = screen.getByTestId('new-project-workspace-path') as HTMLInputElement
    await waitFor(() => {
      expect(pathInput.value).toBe('C:\\Users\\carlos\\Documents\\meu-projeto')
    })
  })

  it('renders sidebar Chats and Projetos selector as an underline tab bar with icons and empty state icon', async () => {
    const client = createMockClient()
    render(
      <ThemeProvider>
        <MemoryRouter>
          <WorkspaceNavigation client={client} />
        </MemoryRouter>
      </ThemeProvider>,
    )

    expect(await screen.findByTestId('sidebar-tab-icon-chats')).toBeInTheDocument()
    expect(screen.getByTestId('sidebar-tab-icon-projects')).toBeInTheDocument()
    expect(screen.getByTestId('sidebar-empty-chats-icon')).toBeInTheDocument()
  })

  it('stops Escape propagation when closing CustomSelect menu so parent modal does not close (adversarial)', async () => {
    const client = createMockClient()
    const parentEscapeSpy = vi.fn()
    window.addEventListener('keydown', parentEscapeSpy)

    try {
      render(
        <ThemeProvider>
          <MemoryRouter>
            <RuntimeSettingsPage client={client} embedded />
          </MemoryRouter>
        </ThemeProvider>,
      )

      const trigger = await screen.findByTestId('custom-select-trigger')
      fireEvent.click(trigger)
      expect(await screen.findByRole('listbox')).toBeInTheDocument()

      fireEvent.keyDown(window, { key: 'Escape' })
      expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
      expect(parentEscapeSpy).not.toHaveBeenCalled()
    } finally {
      window.removeEventListener('keydown', parentEscapeSpy)
    }
  })

  it('preserves existing workspace path if user cancels the native folder picker dialog (adversarial)', async () => {
    const client = createMockClient({
      '/v1/workspaces/inspect': { cancelled: true },
    })
    render(
      <ThemeProvider>
        <MemoryRouter>
          <WorkspaceNavigation client={client} initialView="projects" />
        </MemoryRouter>
      </ThemeProvider>,
    )

    fireEvent.click(await screen.findByRole('button', { name: /Create project/i }))
    const pathInput = screen.getByTestId('new-project-workspace-path') as HTMLInputElement
    fireEvent.change(pathInput, { target: { value: 'D:\\manter-caminho' } })

    const pickFolderBtn = screen.getByTestId('new-project-pick-folder')
    fireEvent.click(pickFolderBtn)

    await waitFor(() => {
      expect(pickFolderBtn).not.toBeDisabled()
    })
    expect(pathInput.value).toBe('D:\\manter-caminho')
  })

  it('collapses parent .home and .chat grid column when inner project-navigation has data-rail-collapsed="true" and renders compact rail icons', async () => {
    const client = createMockClient()
    render(
      <ThemeProvider>
        <MemoryRouter>
          <main className="home">
            <aside className="workspace-navigation">
              <WorkspaceNavigation client={client} initialView="projects" />
            </aside>
          </main>
        </MemoryRouter>
      </ThemeProvider>,
    )

    const toggleBtn = await screen.findByTestId('sidebar-rail-toggle')
    fireEvent.click(toggleBtn)

    const nav = screen.getByRole('navigation', { name: /Conversations and projects/i })
    expect(nav).toHaveAttribute('data-rail-collapsed', 'true')
    expect(screen.getByTestId('sidebar-search-icon')).toBeInTheDocument()

    expect(stylesheet).toContain('.home:has([data-rail-collapsed="true"])')
    expect(stylesheet).toContain('.chat:has([data-rail-collapsed="true"])')
    expect(stylesheet).toContain('.project-navigation.is-rail-collapsed .project-navigation__action')
  })

  it('renders a compact symbol/percentage ContextIndicator with full details inside its expandable popover and hides verbose header text', () => {
    render(
      <ContextIndicator
        usage={{
          used_tokens: 36698,
          limit_tokens: 262144,
          percentage: 14,
          system_prompt_tokens: 1200,
          history_tokens: 30000,
          input_tokens: 498,
          tools_tokens: 3000,
          skills_tokens: 1000,
          mcps_tokens: 1000,
          omitted_messages: 0,
          compaction_count: 0,
          compaction_enabled: true,
        }}
      />,
    )

    const shortBadge = screen.getByTestId('context-indicator-short')
    expect(shortBadge).toHaveTextContent('14%')
    expect(screen.getByText(/Contexto 36\.698 \/ 262\.144/)).toHaveClass('visually-hidden')
    expect(stylesheet).toContain('.canvas-header .palette-trigger')
  })
})



