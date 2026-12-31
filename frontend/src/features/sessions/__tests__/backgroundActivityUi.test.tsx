import { act, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { ThemeProvider } from '../../../app/ThemeContext'
import { ConversationPane } from '../../conversations/ConversationPane'
import { ProjectNavigation } from '../../projects/ProjectNavigation'
import { WorkspaceNavigation } from '../../projects/WorkspaceNavigation'
import { PinnedSessionTabs } from '../PinnedSessionTabs'
import { SessionNavRow } from '../SessionNavRow'
import {
  clearConversationBackgroundActivity,
  reportConversationBackgroundActivity,
} from '../sessionBackgroundActivity'
import { pinSession, resetSessionStore } from '../sessionStore'

function makeIdleClient(): ApiClient {
  const fetchImpl = vi.fn<typeof fetch>().mockImplementation(
    (_input, init) =>
      new Promise<Response>((_resolve, reject) => {
        const signal = init?.signal
        if (!signal) return
        if (signal.aborted) {
          reject(new DOMException('Aborted', 'AbortError'))
          return
        }
        signal.addEventListener(
          'abort',
          () => reject(new DOMException('Aborted', 'AbortError')),
          { once: true },
        )
      }),
  )
  return new ApiClient({ fetchImpl, maxAttempts: 1 })
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('background activity UI indicators', () => {
  beforeEach(() => {
    window.localStorage.clear()
    resetSessionStore()
    clearConversationBackgroundActivity()
  })

  afterEach(() => {
    clearConversationBackgroundActivity()
    resetSessionStore()
    window.localStorage.clear()
    vi.restoreAllMocks()
  })

  it('lights up pinned tab dot with subagent tooltip and clears it when background work finishes', () => {
    pinSession({
      id: 'conv-sub',
      title: 'Conversa Alpha',
      mode: 'code',
      projectId: 'proj-1',
      state: 'completed',
    })

    const client = makeIdleClient()
    render(
      <MemoryRouter initialEntries={['/']}>
        <PinnedSessionTabs client={client} />
      </MemoryRouter>,
    )

    const tab = screen.getByTestId('session-tab-conv-sub')
    const dot = tab.querySelector('.session-tab__state')
    expect(dot).not.toBeNull()
    expect(dot?.getAttribute('data-state')).toBe('completed')
    expect(dot?.getAttribute('title')).toBeNull()
    expect(dot?.getAttribute('aria-hidden')).toBe('true')
    expect(tab.getAttribute('title')).toBe('Conversa Alpha')

    act(() => {
      reportConversationBackgroundActivity('conv-sub', {
        runningSubagents: 3,
        runningProcesses: 0,
      })
    })

    expect(dot?.getAttribute('data-state')).toBe('running')
    expect(dot?.getAttribute('title')).toBe('3 subagentes trabalhando')
    expect(dot?.getAttribute('aria-label')).toBe('3 subagentes trabalhando')
    expect(dot?.getAttribute('role')).toBe('status')
    expect(dot?.getAttribute('aria-hidden')).toBeNull()
    expect(tab.getAttribute('title')).toBe('Conversa Alpha — 3 subagentes trabalhando')

    act(() => {
      reportConversationBackgroundActivity('conv-sub', {
        runningSubagents: 0,
        runningProcesses: 0,
      })
    })

    expect(dot?.getAttribute('data-state')).toBe('completed')
    expect(dot?.getAttribute('title')).toBeNull()
    expect(dot?.getAttribute('aria-label')).toBeNull()
    expect(dot?.getAttribute('role')).toBeNull()
    expect(dot?.getAttribute('aria-hidden')).toBe('true')
    expect(tab.getAttribute('title')).toBe('Conversa Alpha')
  })

  it('lights up pinned tab dot when a background process is running on a completed session', () => {
    pinSession({
      id: 'conv-proc',
      title: 'Build Servidor',
      mode: 'code',
      projectId: null,
      state: 'completed',
    })

    const client = makeIdleClient()
    render(
      <MemoryRouter initialEntries={['/']}>
        <PinnedSessionTabs client={client} />
      </MemoryRouter>,
    )

    act(() => {
      reportConversationBackgroundActivity('conv-proc', {
        runningSubagents: 0,
        runningProcesses: 1,
      })
    })

    const tab = screen.getByTestId('session-tab-conv-proc')
    const dot = tab.querySelector('.session-tab__state')
    expect(dot?.getAttribute('data-state')).toBe('running')
    expect(dot?.getAttribute('title')).toBe('1 processo em segundo plano')
    expect(dot?.getAttribute('aria-label')).toBe('1 processo em segundo plano')
    expect(tab.getAttribute('title')).toBe('Build Servidor — 1 processo em segundo plano')

    act(() => {
      reportConversationBackgroundActivity('conv-proc', {
        runningSubagents: 0,
        runningProcesses: 0,
      })
    })

    expect(dot?.getAttribute('data-state')).toBe('completed')
    expect(dot?.getAttribute('title')).toBeNull()
    expect(tab.getAttribute('title')).toBe('Build Servidor')
  })

  it('updates SessionNavRow dot, hides relative time and shows combined tooltip while background work runs', () => {
    const client = makeIdleClient()
    render(
      <MemoryRouter initialEntries={['/']}>
        <SessionNavRow
          client={client}
          session={{ id: 'conv-nav', title: 'Sessão Lateral', mode: 'code', projectId: null }}
          to="/chats/conv-nav"
          state="completed"
          time="5m"
          badge={<span data-testid="badge">code</span>}
          onOpenMenu={vi.fn()}
        />
      </MemoryRouter>,
    )

    const link = document.querySelector<HTMLElement>('[data-session-row="conv-nav"]')
    const dot = screen.getByTestId('conversation-state-conv-nav')
    expect(dot.getAttribute('data-state')).toBe('completed')
    expect(dot.getAttribute('title')).toBeNull()
    expect(dot.getAttribute('aria-hidden')).toBe('true')
    expect(screen.getByTestId('conversation-time-conv-nav')).toHaveTextContent('5m')
    expect(link?.getAttribute('title')).toBe('Sessão Lateral')

    act(() => {
      reportConversationBackgroundActivity('conv-nav', {
        runningSubagents: 2,
        runningProcesses: 1,
      })
    })

    expect(dot.getAttribute('data-state')).toBe('running')
    expect(dot.getAttribute('title')).toBe('2 subagentes e 1 processo em segundo plano')
    expect(dot.getAttribute('aria-label')).toBe('2 subagentes e 1 processo em segundo plano')
    expect(dot.getAttribute('aria-hidden')).toBeNull()
    expect(screen.queryByTestId('conversation-time-conv-nav')).toBeNull()
    expect(link?.getAttribute('title')).toBe('Sessão Lateral — 2 subagentes e 1 processo em segundo plano')

    act(() => {
      reportConversationBackgroundActivity('conv-nav', {
        runningSubagents: 0,
        runningProcesses: 0,
      })
    })

    expect(dot.getAttribute('data-state')).toBe('completed')
    expect(dot.getAttribute('title')).toBeNull()
    expect(dot.getAttribute('aria-hidden')).toBe('true')
    expect(screen.getByTestId('conversation-time-conv-nav')).toHaveTextContent('5m')
    expect(link?.getAttribute('title')).toBe('Sessão Lateral')
  })

  it('reflects background activity in WorkspaceNavigation active count and ProjectNavigation dots', async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : (input as Request).url ?? String(input)
      if (url.endsWith('/v1/projects/sidebar')) {
        return json({ items: [] })
      }
      if (url.includes('/v1/conversations') && !url.match(/conversations\/[^/?]+/)) {
        return json({
          items: [
            {
              conversation_id: 'conv-side',
              title: 'Conversa na lateral',
              state: 'completed',
              mode: 'code',
              updated_at: '2026-12-30T12:00:00Z',
            },
          ],
        })
      }
      return new Promise<Response>(() => {})
    })

    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })
    render(
      <MemoryRouter initialEntries={['/']}>
        <WorkspaceNavigation client={client} initialView="chats" />
        <ProjectNavigation
          standalone={[{ conversation_id: 'conv-proj-nav', title: 'Conversa Projeto', state: 'completed' }]}
          projects={[]}
        />
      </MemoryRouter>,
    )

    await waitFor(() => {
      expect(screen.getByTestId('conversation-state-conv-side')).toBeInTheDocument()
    })
    expect(screen.queryByTestId('sidebar-active-sessions-badge')).toBeNull()

    act(() => {
      reportConversationBackgroundActivity('conv-side', {
        runningSubagents: 1,
        runningProcesses: 0,
      })
      reportConversationBackgroundActivity('conv-proj-nav', {
        runningSubagents: 0,
        runningProcesses: 2,
      })
    })

    expect(screen.getByTestId('sidebar-active-sessions-badge')).toHaveAttribute('data-active-count', '1')
    expect(screen.getByTestId('conversation-state-conv-side')).toHaveAttribute('data-state', 'running')

    const projDot = document.querySelector<HTMLElement>('.project-navigation__chat[title*="Conversa Projeto"] .project-navigation__chat-state')
    expect(projDot?.getAttribute('data-state')).toBe('running')
    expect(projDot?.getAttribute('title')).toBe('2 processos em segundo plano')
  })

  it('preserves active streaming state on SessionNavRow while showing reason tooltip', () => {
    const client = makeIdleClient()
    render(
      <MemoryRouter initialEntries={['/']}>
        <SessionNavRow
          client={client}
          session={{ id: 'conv-stream', title: 'Streaming ativo', mode: 'code', projectId: null }}
          to="/chats/conv-stream"
          state="streaming"
          time="agora"
          badge={<span>code</span>}
          onOpenMenu={vi.fn()}
        />
      </MemoryRouter>,
    )

    const dot = screen.getByTestId('conversation-state-conv-stream')
    expect(dot.getAttribute('data-state')).toBe('streaming')
    expect(dot.getAttribute('title')).toBe('Agente principal trabalhando')
    expect(screen.queryByTestId('conversation-time-conv-stream')).toBeNull()
  })

  it('reports open ConversationPane subagent counts to the pinned tab dot immediately without overwriting before load', async () => {
    let resolveSubagentMode: ((response: Response) => void) | null = null
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : (input as Request).url ?? String(input)
      if (url.includes('/v1/conversations/conv-open/subagents/mode')) {
        return new Promise<Response>((resolve) => {
          resolveSubagentMode = resolve
        })
      }
      if (url.includes('/v1/conversations/conv-open/events')) {
        return new Response('', { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
      }
      if (url.includes('/v1/conversations/conv-open/permissions') || url.includes('/v1/conversations/conv-open/queued-inputs')) {
        return json({ items: [] })
      }
      if (url.includes('/v1/conversations/conv-open/goal')) {
        return json(null)
      }
      if (url.includes('/v1/conversations/conv-open/tasks') || url.includes('/v1/conversations/conv-open/agent-runs')) {
        return new Promise<Response>(() => {})
      }
      if (url.includes('/v1/conversations/conv-open')) {
        return json({
          conversation_id: 'conv-open',
          title: 'Sessão Aberta',
          state: 'completed',
          mode: 'code',
          permission_mode: 'full_autonomy',
          messages: [],
          turns: [],
          activities: [],
          activity_cursor: '0',
          workspace: { kind: 'managed', path: null, folder_name: null, scope: 'conversation', project_name: null },
          context_usage: null,
        })
      }
      if (url.includes('/models')) return json({ items: [] })
      if (url.includes('/v1/settings/code-mode')) {
        return json({ autonomy: 'balanced', system_notifications: false, monitoring_enabled: true })
      }
      return json({ items: [] })
    })

    pinSession({
      id: 'conv-open',
      title: 'Sessão Aberta',
      mode: 'code',
      projectId: null,
      state: 'completed',
    })
    // Pre-existing background activity must NOT be cleared to 0 before the first load completes.
    reportConversationBackgroundActivity('conv-open', {
      runningSubagents: 1,
      runningProcesses: 0,
    })

    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })
    render(
      <ThemeProvider>
        <MemoryRouter initialEntries={['/chats/conv-open']}>
          <PinnedSessionTabs client={client} />
          <ConversationPane client={client} conversationId="conv-open" variant="panel" />
        </MemoryRouter>
      </ThemeProvider>,
    )

    const tab = screen.getByTestId('session-tab-conv-open')
    const dot = tab.querySelector('.session-tab__state')
    await waitFor(() => {
      expect(resolveSubagentMode).not.toBeNull()
    })
    // Still lit before first load resolves
    expect(dot?.getAttribute('data-state')).toBe('running')
    expect(dot?.getAttribute('title')).toBe('1 subagente trabalhando')

    act(() => {
      resolveSubagentMode?.(
        json({
          mode: 'background',
          default_mode: 'background',
          has_active_wait: false,
          running_subagents: 2,
          stalled_subagents: 1,
          failed_subagents: 0,
          watchdog_active: true,
          last_watchdog_check_at: null,
          released_wait: false,
        }),
      )
    })

    await waitFor(() => {
      expect(dot?.getAttribute('title')).toBe('3 subagentes trabalhando')
    })
    expect(dot?.getAttribute('data-state')).toBe('running')
    expect(tab.getAttribute('title')).toBe('Sessão Aberta — 3 subagentes trabalhando')
  })

  it('pauses background activity polling while ConversationPane is loading a snapshot and resumes after load finishes', async () => {
    let resolveConversationSnapshot: ((response: Response) => void) | null = null
    let otherTabSubagentPolls = 0

    const fetchImpl = vi.fn<typeof fetch>().mockImplementation((input) => {
      const url = typeof input === 'string' ? input : (input as Request).url ?? String(input)
      if (url.includes('/v1/conversations/conv-other/subagents/mode')) {
        otherTabSubagentPolls += 1
        return Promise.resolve(json({ running_subagents: 1, stalled_subagents: 0 }))
      }
      if (url.includes('/v1/conversations/conv-other/background-tasks')) {
        return Promise.resolve(json({ processes: [] }))
      }
      if (url.includes('/v1/conversations/conv-loading/subagents/mode')) {
        return Promise.resolve(
          json({
            mode: 'background',
            default_mode: 'background',
            has_active_wait: false,
            running_subagents: 0,
            stalled_subagents: 0,
            failed_subagents: 0,
            watchdog_active: false,
            last_watchdog_check_at: null,
            released_wait: false,
          }),
        )
      }
      if (url.includes('/v1/conversations/conv-loading/background-tasks')) {
        return Promise.resolve(json({ processes: [] }))
      }
      if (url.includes('/v1/conversations/conv-loading/events')) {
        return Promise.resolve(
          new Response('', { status: 200, headers: { 'Content-Type': 'text/event-stream' } }),
        )
      }
      if (
        url.includes('/v1/conversations/conv-loading/permissions') ||
        url.includes('/v1/conversations/conv-loading/queued-inputs')
      ) {
        return Promise.resolve(json({ items: [] }))
      }
      if (url.includes('/v1/conversations/conv-loading/goal')) {
        return Promise.resolve(json(null))
      }
      if (
        url.includes('/v1/conversations/conv-loading/tasks') ||
        url.includes('/v1/conversations/conv-loading/agent-runs')
      ) {
        return new Promise<Response>(() => {})
      }
      if (/\/v1\/conversations\/conv-loading(?:\?|$)/.test(url)) {
        return new Promise<Response>((resolve) => {
          resolveConversationSnapshot = resolve
        })
      }
      if (url.includes('/v1/conversations/conv-loading/')) {
        return Promise.resolve(json({ items: [] }))
      }
      if (url.includes('/models')) return Promise.resolve(json({ items: [] }))
      if (url.includes('/v1/settings/code-mode')) {
        return Promise.resolve(
          json({ autonomy: 'balanced', system_notifications: false, monitoring_enabled: true }),
        )
      }
      return Promise.resolve(json({ items: [] }))
    })

    pinSession({
      id: 'conv-other',
      title: 'Outra Sessão',
      mode: 'code',
      projectId: null,
      state: 'completed',
    })

    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })
    render(
      <ThemeProvider>
        <MemoryRouter initialEntries={['/chats/conv-loading']}>
          <ConversationPane client={client} conversationId="conv-loading" variant="panel" />
          <PinnedSessionTabs client={client} />
        </MemoryRouter>
      </ThemeProvider>,
    )

    await waitFor(() => {
      expect(resolveConversationSnapshot).not.toBeNull()
    })
    // While ConversationPane snapshot is still loading, background poller for conv-other stays paused
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 120))
    })
    expect(otherTabSubagentPolls).toBe(0)

    // Once snapshot resolves (loading -> false), background poller resumes after the 350ms grace window
    act(() => {
      resolveConversationSnapshot?.(
        json({
          conversation_id: 'conv-loading',
          title: 'Sessão Carregando',
          state: 'completed',
          mode: 'code',
          permission_mode: 'full_autonomy',
          messages: [],
          turns: [],
          activities: [],
          activity_cursor: '0',
          workspace: {
            kind: 'managed',
            path: null,
            folder_name: null,
            scope: 'conversation',
            project_name: null,
          },
          context_usage: null,
        }),
      )
    })

    await waitFor(
      () => {
        expect(otherTabSubagentPolls).toBeGreaterThanOrEqual(1)
      },
      { timeout: 2_000 },
    )
  })
})
