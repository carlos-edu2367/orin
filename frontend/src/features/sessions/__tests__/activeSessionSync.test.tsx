import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { createMemoryRouter, MemoryRouter, Outlet, RouterProvider } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { Home } from '../../../app/Home'
import { ThemeProvider } from '../../../app/ThemeContext'
import { OrinActivityCenter } from '../../../components/OrinActivityCenter'
import { ConversationPane } from '../../conversations/ConversationPane'
import { WorkspaceNavigation } from '../../projects/WorkspaceNavigation'
import { PinnedSessionTabs } from '../PinnedSessionTabs'
import {
  getSessionStore,
  getSyncedSessionState,
  pinSession,
  resetSessionStore,
  syncSessions,
  updateSessionState,
} from '../sessionStore'

const READY_SESSION = { status: 'ready', csrfToken: 'csrf-active-sync' } as const

const MODEL = {
  provider: 'openrouter',
  model_id: 'anthropic/model-a',
  display_name: 'Model A',
  context_window: 128000,
  capabilities: ['tools'],
  input_modalities: ['text'],
  output_modalities: ['text'],
  pricing: null,
  is_favorite: false,
  refreshed_at: null,
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('active session indicator synchronization', () => {
  beforeEach(() => {
    window.localStorage.clear()
    resetSessionStore()
  })

  afterEach(() => {
    resetSessionStore()
    window.localStorage.clear()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('tracks live session state separately from server-synced state and shows active dot immediately on pinned tabs', () => {
    pinSession({ id: 'chat-live', title: 'Produção Kinoby', mode: 'code', projectId: 'proj-kinoby', state: 'running' })
    expect(getSessionStore().states['chat-live']).toBe('running')
    expect(getSyncedSessionState('chat-live')).toBeUndefined()

    const client = new ApiClient({ fetchImpl: vi.fn<typeof fetch>(), maxAttempts: 1 })
    render(
      <MemoryRouter initialEntries={['/projects/proj-kinoby/chats/chat-live']}>
        <PinnedSessionTabs
          client={client}
          current={{ id: 'chat-live', title: 'Produção Kinoby', mode: 'code', projectId: 'proj-kinoby', state: 'running' }}
        />
      </MemoryRouter>,
    )

    const tab = screen.getByTestId('session-tab-chat-live')
    const dot = tab.querySelector('.session-tab__state')
    expect(dot?.getAttribute('data-state')).toBe('running')

    act(() => {
      updateSessionState('chat-live', 'waiting_user')
    })
    expect(dot?.getAttribute('data-state')).toBe('waiting_user')

    act(() => {
      syncSessions([{ id: 'chat-live', title: 'Produção Kinoby', mode: 'code', projectId: 'proj-kinoby', state: 'running' }], { complete: true })
    })
    expect(getSyncedSessionState('chat-live')).toBe('running')
    expect(dot?.getAttribute('data-state')).toBe('running')
  })

  it('updates persistent sidebar active badge and project chat count immediately when creating a project conversation from Home', async () => {
    const projectChats = [
      {
        conversation_id: 'chat-old',
        title: 'Chat anterior',
        state: 'completed',
        mode: 'code',
        updated_at: '2026-12-15T12:00:00Z',
      },
    ]

    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : (input as Request).url ?? String(input)
      const method = (init?.method ?? 'GET').toUpperCase()

      if (url.includes('/models')) return json({ items: [MODEL] })
      if (url.includes('/v1/settings/code-mode')) {
        return json({ autonomy: 'balanced', system_notifications: false, monitoring_enabled: true })
      }
      if (url.endsWith('/v1/projects/sidebar')) {
        return json({
          items: [
            {
              project_id: 'proj-kinoby',
              name: 'kinoby',
              description: '',
              chats: [...projectChats],
            },
          ],
        })
      }
      if (url.includes('/v1/conversations') && method === 'POST') {
        projectChats.unshift({
          conversation_id: 'chat-new-kinoby',
          title: 'essa produção só deu erro',
          state: 'running',
          mode: 'code',
          updated_at: '2026-12-16T12:15:04Z',
        })
        return json(
          {
            conversation_id: 'chat-new-kinoby',
            title: 'essa produção só deu erro',
            turn_id: 'turn-1',
            message_id: 'msg-1',
            state: 'queued',
            mode: 'code',
            permission_mode: 'full_autonomy',
          },
          201,
        )
      }
      if (url.includes('/v1/conversations') && method === 'GET' && !url.match(/conversations\/[^/?]+/)) {
        return json({ items: [] })
      }
      return json({ items: [] })
    })

    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    function PersistentShell() {
      return (
        <div>
          <WorkspaceNavigation client={client} initialView="projects" />
          <PinnedSessionTabs client={client} />
          <Outlet />
        </div>
      )
    }

    const router = createMemoryRouter(
      [
        {
          element: <PersistentShell />,
          children: [
            { path: '/projects/:projectId/new', element: <Home client={client} bootstrap={READY_SESSION} /> },
            {
              path: '/projects/:projectId/chats/:conversationId',
              element: <div data-testid="opened-project-chat">Chat aberto</div>,
            },
          ],
        },
      ],
      { initialEntries: ['/projects/proj-kinoby/new'] },
    )

    render(
      <ThemeProvider>
        <RouterProvider router={router} />
      </ThemeProvider>,
    )

    await waitFor(() => {
      expect(screen.getByTestId('project-count-proj-kinoby').textContent).toContain('1')
    })
    expect(screen.queryByTestId('sidebar-active-sessions-badge')).toBeNull()

    const input = await screen.findByRole('textbox', { name: 'Mensagem' })
    fireEvent.change(input, { target: { value: 'essa produção só deu erro' } })
    const submitBtn = screen.getByRole('button', { name: 'Enviar mensagem' })
    await waitFor(() => expect(submitBtn).not.toBeDisabled())
    fireEvent.click(submitBtn)

    await screen.findByTestId('opened-project-chat')

    await waitFor(() => {
      expect(screen.getByTestId('project-count-proj-kinoby').textContent).toContain('2')
      expect(screen.getByTestId('sidebar-active-sessions-badge')).toHaveAttribute('data-active-count', '1')
    })

    act(() => {
      pinSession({
        id: 'chat-new-kinoby',
        title: 'essa produção só deu erro',
        mode: 'code',
        projectId: 'proj-kinoby',
      })
    })

    const tab = await screen.findByTestId('session-tab-chat-new-kinoby')
    expect(tab.querySelector('.session-tab__state')?.getAttribute('data-state')).toBe('running')
  })

  it('syncs open running conversation snapshot in ConversationPane to pinned tab dot and sidebar badge', async () => {
    let sidebarCalls = 0
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : (input as Request).url ?? String(input)
      if (url.endsWith('/v1/projects/sidebar')) {
        sidebarCalls += 1
        // First sidebar load did not know about chat-live-2 yet (e.g. created before reload)
        if (sidebarCalls === 1) {
          return json({
            items: [
              {
                project_id: 'proj-kinoby',
                name: 'kinoby',
                description: '',
                chats: [
                  {
                    conversation_id: 'chat-old',
                    title: 'Antigo',
                    state: 'completed',
                    mode: 'code',
                    updated_at: '2026-12-15T12:00:00Z',
                  },
                ],
              },
            ],
          })
        }
        return json({
          items: [
            {
              project_id: 'proj-kinoby',
              name: 'kinoby',
              description: '',
              chats: [
                {
                  conversation_id: 'chat-live-2',
                  title: 'Sessão ativa',
                  state: 'running',
                  mode: 'code',
                  updated_at: '2026-12-16T12:15:04Z',
                },
                {
                  conversation_id: 'chat-old',
                  title: 'Antigo',
                  state: 'completed',
                  mode: 'code',
                  updated_at: '2026-12-15T12:00:00Z',
                },
              ],
            },
          ],
        })
      }
      if (url.includes('/v1/conversations/chat-live-2/events')) {
        return new Response('', { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
      }
      if (url.includes('/v1/conversations/chat-live-2/permissions')) {
        return json({ items: [] })
      }
      if (url.includes('/v1/conversations/chat-live-2/queued-inputs')) {
        return json({ items: [] })
      }
      if (url.includes('/v1/conversations/chat-live-2/goal')) {
        return json(null)
      }
      if (url.includes('/v1/conversations/chat-live-2')) {
        return json({
          conversation_id: 'chat-live-2',
          title: 'Sessão ativa',
          state: 'running',
          mode: 'code',
          permission_mode: 'full_autonomy',
          project_id: 'proj-kinoby',
          project_name: 'kinoby',
          provider: 'openrouter',
          model_id: 'anthropic/model-a',
          messages: [
            {
              message_id: 'm1',
              sequence: 1,
              role: 'user',
              content: 'rodar ajuste',
              status: 'completed',
              retryable: false,
              attachments: [],
              command: null,
              turn_id: 't1',
            },
          ],
          turns: [
            {
              turn_id: 't1',
              state: 'running',
              created_at: '2026-12-16T12:15:04Z',
              started_at: '2026-12-16T12:15:04Z',
              finished_at: null,
              scheduled_by_schedule_id: null,
              code_mode: 'code',
            },
          ],
          activities: [],
          activity_cursor: '0',
          workspace: { kind: 'managed', path: null, folder_name: null, scope: 'project', project_name: 'kinoby' },
          context_usage: null,
        })
      }
      if (url.includes('/models')) return json({ items: [MODEL] })
      if (url.includes('/v1/settings/code-mode')) {
        return json({ autonomy: 'balanced', system_notifications: false, monitoring_enabled: true })
      }
      if (url.includes('/v1/conversations') && !url.match(/conversations\/[^/?]+/)) {
        return json({ items: [] })
      }
      return json({ items: [] })
    })

    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    const view = render(
      <ThemeProvider>
        <MemoryRouter initialEntries={['/projects/proj-kinoby/chats/chat-live-2']}>
          <WorkspaceNavigation client={client} initialView="projects" />
          <PinnedSessionTabs client={client} />
        </MemoryRouter>
      </ThemeProvider>,
    )

    // Initial sidebar load only knows about chat-old (0 active).
    await waitFor(() => {
      expect(screen.getByTestId('project-count-proj-kinoby').textContent).toContain('1')
    })
    expect(screen.queryByTestId('sidebar-active-sessions-badge')).toBeNull()

    // User pins and opens chat-live-2 which is already running on the backend.
    act(() => {
      pinSession({
        id: 'chat-live-2',
        title: 'Sessão ativa',
        mode: 'code',
        projectId: 'proj-kinoby',
      })
    })

    view.rerender(
      <ThemeProvider>
        <MemoryRouter initialEntries={['/projects/proj-kinoby/chats/chat-live-2']}>
          <WorkspaceNavigation client={client} initialView="projects" />
          <PinnedSessionTabs client={client} />
          <ConversationPane
            client={client}
            conversationId="chat-live-2"
            projectId="proj-kinoby"
            variant="panel"
          />
        </MemoryRouter>
      </ThemeProvider>,
    )

    await waitFor(() => {
      expect(screen.getByTestId('sidebar-active-sessions-badge')).toHaveAttribute('data-active-count', '1')
    })

    const tab = screen.getByTestId('session-tab-chat-live-2')
    expect(tab.querySelector('.session-tab__state')?.getAttribute('data-state')).toBe('running')
  })

  it('propagates background session start from OrinActivityCenter global SSE to idle WorkspaceNavigation', async () => {
    const listeners = new Map<string, Array<(event: Event) => void>>()
    class FakeEventSource {
      onerror: ((event: Event) => void) | null = null
      addEventListener(type: string, cb: (event: Event) => void) {
        const list = listeners.get(type) ?? []
        list.push(cb)
        listeners.set(type, list)
      }
      removeEventListener() {}
      close() {}
    }
    vi.stubGlobal('EventSource', FakeEventSource)

    let bgRunning = false
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : (input as Request).url ?? String(input)
      if (url.endsWith('/v1/projects/sidebar')) {
        return json({
          items: [
            {
              project_id: 'proj-kinoby',
              name: 'kinoby',
              description: '',
              chats: [
                {
                  conversation_id: 'chat-bg',
                  title: 'Rodando em segundo plano',
                  state: bgRunning ? 'running' : 'completed',
                  mode: 'code',
                  updated_at: bgRunning ? '2026-12-16T12:25:00Z' : '2026-12-16T12:00:00Z',
                },
              ],
            },
          ],
        })
      }
      if (url.includes('/v1/conversations/chat-bg')) {
        return json({
          conversation_id: 'chat-bg',
          title: 'Rodando em segundo plano',
          state: bgRunning ? 'running' : 'completed',
          mode: 'code',
          permission_mode: 'full_autonomy',
          messages: [],
          turns: [],
          activities: [],
          activity_cursor: '0',
          workspace: { kind: 'managed', path: null, folder_name: null, scope: 'project', project_name: 'kinoby' },
          context_usage: null,
        })
      }
      if (url.includes('/v1/conversations') && !url.match(/conversations\/[^/?]+/)) {
        return json({ items: [] })
      }
      return json({ items: [] })
    })

    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })
    pinSession({ id: 'chat-bg', title: 'Rodando em segundo plano', mode: 'code', projectId: 'proj-kinoby' })

    render(
      <MemoryRouter initialEntries={['/']}>
        <WorkspaceNavigation client={client} initialView="projects" />
        <PinnedSessionTabs client={client} />
        <OrinActivityCenter client={client} />
      </MemoryRouter>,
    )

    await waitFor(() => {
      expect(screen.getByTestId('project-count-proj-kinoby')).toBeInTheDocument()
    })
    expect(screen.queryByTestId('sidebar-active-sessions-badge')).toBeNull()

    // Background chat starts and global SSE notifies OrinActivityCenter
    bgRunning = true
    act(() => {
      for (const cb of listeners.get('activity.updated') ?? []) {
        cb(new MessageEvent('activity.updated', { data: JSON.stringify({ event_type: 'turn.started' }) }))
      }
    })

    await waitFor(
      () => {
        expect(screen.getByTestId('sidebar-active-sessions-badge')).toHaveAttribute('data-active-count', '1')
      },
      { timeout: 4000 },
    )
    expect(
      screen.getByTestId('session-tab-chat-bg').querySelector('.session-tab__state')?.getAttribute('data-state'),
    ).toBe('running')
  })
})
