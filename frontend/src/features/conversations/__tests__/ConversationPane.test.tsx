import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useEffect, useRef, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import {
  WorkspaceShellProvider,
  useWorkspaceShellContext,
} from '../../../app/WorkspaceShellContext'
import { ConversationPane } from '../ConversationPane'

const CONVERSATION_ID = 'conv_orin_pc_1'

type MockConversationOptions = {
  conversationId?: string
  title?: string
  mode?: 'chat' | 'code'
  state?: string
  provider?: string
  modelId?: string
  messages?: Array<Record<string, unknown>>
  activities?: Array<Record<string, unknown>>
  onSend?: (url: string, body: Record<string, unknown>) => void
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function createPanelTestClient(options: MockConversationOptions = {}) {
  const conversationId = options.conversationId ?? CONVERSATION_ID
  const title = options.title ?? 'Sessão Orin PC'
  const mode = options.mode ?? 'chat'
  const state = options.state ?? 'completed'
  const provider = options.provider ?? 'openrouter'
  const modelId = options.modelId ?? 'anthropic/claude-sonnet'
  const messages = options.messages ?? [
    {
      message_id: 'msg-1',
      role: 'user',
      content: 'Abra o navegador na área de trabalho',
      status: 'completed',
      retryable: false,
    },
    {
      message_id: 'msg-2',
      role: 'assistant',
      content: 'Navegador aberto com sucesso.',
      status: 'completed',
      retryable: false,
    },
  ]
  const activities = options.activities ?? [
    {
      event_id: 'activity:turn-1:1',
      event_type: 'tool.finished',
      sequence: 1,
      summary: 'Executou comando no desktop',
      payload: {
        tool_name: 'run_command',
        tool_kind: 'terminal',
        status: 'succeeded',
        invocation_id: 'call-1',
        label: 'open-browser',
      },
      occurred_at: '2026-08-10T20:00:00+00:00',
      turn_id: 'turn-1',
      execution_id: 'exe-1',
      agent_id: `agent:${conversationId}:main`,
      parent_agent_id: null,
      cursor: 'a.1',
    },
    {
      event_id: 'activity:turn-1:2',
      event_type: 'turn.completed',
      sequence: 2,
      summary: 'Resposta concluída',
      payload: { state: 'completed' },
      occurred_at: '2026-08-10T20:00:01+00:00',
      turn_id: 'turn-1',
      execution_id: 'exe-1',
      agent_id: `agent:${conversationId}:main`,
      parent_agent_id: null,
      cursor: 'a.2',
    },
  ]

  const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
    const url = typeof input === 'string' ? input : (input as Request).url ?? String(input)
    const method = (init?.method ?? 'GET').toUpperCase()

    if (url.includes('/events?')) {
      return new Response('event: heartbeat\ndata: {"cursor":"a.2"}\n\n', {
        headers: { 'Content-Type': 'text/event-stream' },
      })
    }

    if (url.includes(`/v1/conversations/${conversationId}/messages`) && method === 'POST') {
      const parsed = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>
      options.onSend?.(url, parsed)
      return jsonResponse(
        {
          conversation_id: conversationId,
          title,
          turn_id: 'turn-2',
          message_id: 'msg-3',
          state: 'queued',
        },
        201,
      )
    }

    if (url.includes('/v1/providers/') && url.includes('/models')) {
      return jsonResponse({
        items: [
          {
            provider,
            model_id: modelId,
            display_name: 'Claude Sonnet',
            context_window: 200000,
            capabilities: ['tools'],
            input_modalities: ['text'],
            output_modalities: ['text'],
            pricing: null,
            is_favorite: false,
            refreshed_at: null,
          },
          {
            provider,
            model_id: 'openai/gpt-5',
            display_name: 'GPT-5',
            context_window: 200000,
            capabilities: ['tools'],
            input_modalities: ['text'],
            output_modalities: ['text'],
            pricing: null,
            is_favorite: false,
            refreshed_at: null,
          },
        ],
      })
    }

    if (url.includes('/v1/shared-pool/status')) {
      return jsonResponse({ ready: true, providers: [] })
    }

    if (url.includes(`/v1/conversations/${conversationId}/queue`)) {
      return jsonResponse({ items: [] })
    }

    if (url.includes(`/v1/conversations/${conversationId}/commands`)) {
      return jsonResponse({ commands: [] })
    }

    if (url.includes(`/v1/conversations/${conversationId}`)) {
      return jsonResponse({
        conversation_id: conversationId,
        title,
        mode,
        state,
        provider,
        model_id: modelId,
        messages,
        turns: [
          {
            turn_id: 'turn-1',
            state,
            created_at: '2026-08-10T20:00:00+00:00',
            started_at: null,
            finished_at: null,
          },
        ],
        activities,
        activity_cursor: 'a.2',
        workspace: {
          kind: 'managed',
          path: null,
          folder_name: null,
          scope: 'chat',
          project_name: null,
        },
      })
    }

    return jsonResponse({ items: [] })
  })

  return {
    client: new ApiClient({ fetchImpl, maxAttempts: 1 }),
    fetchImpl,
  }
}

function ShellHostProbe({ children }: { children: ReactNode }) {
  const { setPortalHost, slots } = useWorkspaceShellContext()
  const leftRef = useRef<HTMLDivElement>(null)
  const centerRef = useRef<HTMLDivElement>(null)
  const rightRef = useRef<HTMLDivElement>(null)
  const pinnedRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    setPortalHost('headerLeftEl', leftRef.current)
    setPortalHost('headerCenterEl', centerRef.current)
    setPortalHost('headerRightEl', rightRef.current)
    setPortalHost('pinnedBarEl', pinnedRef.current)
  }, [setPortalHost])

  return (
    <div>
      <div data-testid="shell-slot-keys">{Object.keys(slots).join(',')}</div>
      <div data-testid="shell-portal-left" ref={leftRef} />
      <div data-testid="shell-portal-center" ref={centerRef} />
      <div data-testid="shell-portal-right" ref={rightRef} />
      <div data-testid="shell-portal-pinned" ref={pinnedRef} />
      {children}
    </div>
  )
}

describe('ConversationPane (variant="panel")', () => {
  beforeEach(() => {
    window.localStorage.clear()
    document.head.innerHTML = '<meta name="agentos-auth-mode" content="loopback">'
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('renders transcript, compact header, panelHeader and composer without WorkspaceShell or sidebar', async () => {
    const { client } = createPanelTestClient()
    const onTitleChange = vi.fn()

    const { container } = render(
      <ConversationPane
        conversationId={CONVERSATION_ID}
        client={client}
        variant="panel"
        className="orin-pc-sidebar-pane"
        panelHeader={<button type="button">Fechar painel</button>}
        onTitleChange={onTitleChange}
      />,
    )

    expect(await screen.findByText('Abra o navegador na área de trabalho')).toBeInTheDocument()
    expect(await screen.findByText('Navegador aberto com sucesso.')).toBeInTheDocument()
    expect(await screen.findByText('Executou comando no desktop')).toBeInTheDocument()

    const pane = screen.getByTestId('conversation-pane')
    expect(pane).toHaveAttribute('data-variant', 'panel')
    expect(pane).toHaveClass('conversation-pane--panel', 'orin-pc-sidebar-pane')

    const header = screen.getByTestId('conversation-pane-header')
    expect(within(header).getByText('Sessão Orin PC')).toBeInTheDocument()
    expect(within(header).getByRole('button', { name: 'Fechar painel' })).toBeInTheDocument()

    await waitFor(() => {
      expect(onTitleChange).toHaveBeenCalledWith('Sessão Orin PC')
    })

    // No standalone shell header, no sidebar navigation, no workbench split.
    expect(screen.queryByTestId('canvas-header')).not.toBeInTheDocument()
    expect(container.querySelector('.workspace-navigation')).toBeNull()
    expect(container.querySelector('.code-workbench')).toBeNull()

    // Model selector lives inside the composer settings slot, not in a header pill.
    const composer = screen.getByTestId('chat-composer')
    expect(within(composer).getByRole('textbox', { name: 'Mensagem' })).toBeInTheDocument()
    await waitFor(() => {
      expect(composer.querySelector('.model-picker')).not.toBeNull()
    })
    expect(screen.queryByTestId('chat-header-center-pill')).not.toBeInTheDocument()
  })

  it('does not register WorkspaceShell slots or portal into shell headers when mounted inside WorkspaceShellProvider', async () => {
    const { client } = createPanelTestClient({ mode: 'code' })

    render(
      <WorkspaceShellProvider>
        <ShellHostProbe>
          <ConversationPane
            conversationId={CONVERSATION_ID}
            client={client}
            variant="panel"
          />
        </ShellHostProbe>
      </WorkspaceShellProvider>,
    )

    expect(await screen.findByText('Navegador aberto com sucesso.')).toBeInTheDocument()

    expect(screen.getByTestId('shell-slot-keys')).toHaveTextContent('')
    expect(screen.getByTestId('shell-portal-left')).toBeEmptyDOMElement()
    expect(screen.getByTestId('shell-portal-center')).toBeEmptyDOMElement()
    expect(screen.getByTestId('shell-portal-right')).toBeEmptyDOMElement()
    expect(screen.getByTestId('shell-portal-pinned')).toBeEmptyDOMElement()
  })

  it('sends a message to the conversationId API via the provided client and allows selecting a model inside the composer', async () => {
    const user = userEvent.setup()
    const sentRequests: Array<{ url: string; body: Record<string, unknown> }> = []
    const { client } = createPanelTestClient({
      conversationId: 'conv_custom_42',
      onSend: (url, body) => sentRequests.push({ url, body }),
    })

    render(
      <ConversationPane
        conversationId="conv_custom_42"
        client={client}
        variant="panel"
      />,
    )

    expect(await screen.findByText('Navegador aberto com sucesso.')).toBeInTheDocument()

    const composer = screen.getByTestId('chat-composer')
    await waitFor(() => {
      expect(composer.querySelector('.model-picker')).not.toBeNull()
    })

    // Select another model from the picker inside the composer.
    const modelButton = within(composer).getByTestId('model-picker-model-trigger')
    await user.click(modelButton)
    const gptOption = await within(composer).findByRole('option', { name: /GPT-5/i })
    await user.click(gptOption)

    const textbox = within(composer).getByRole('textbox', { name: 'Mensagem' })
    await user.type(textbox, 'Clique no menu iniciar')
    await user.click(within(composer).getByRole('button', { name: 'Enviar mensagem' }))

    await waitFor(() => {
      expect(sentRequests).toHaveLength(1)
    })

    expect(sentRequests[0].url).toContain('/v1/conversations/conv_custom_42/messages')
    expect(sentRequests[0].body.message).toBe('Clique no menu iniciar')
    expect(sentRequests[0].body.selection).toEqual({
      provider: 'openrouter',
      model_id: 'openai/gpt-5',
    })
  })

  it('reopens a cached conversation immediately without a loading flash and reuses cached composer catalogs', async () => {
    let blockSecondSnapshot = false
    const deferred: { release?: () => void } = {}
    let customAgentCalls = 0
    let pluginCommandCalls = 0
    let skillCalls = 0
    let snapshotCalls = 0

    const base = createPanelTestClient({ conversationId: 'conv_cached_pane' })
    const wrappedFetch = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : (input as Request).url ?? String(input)
      if (url.includes('/v1/custom-agents')) {
        customAgentCalls += 1
        return jsonResponse({ agents: [] })
      }
      if (url.includes('/v1/plugins/commands')) {
        pluginCommandCalls += 1
        return jsonResponse([])
      }
      if (url.includes('/v1/skills')) {
        skillCalls += 1
        return jsonResponse({ items: [], next_cursor: null })
      }
      if (
        url.includes('/v1/conversations/conv_cached_pane') &&
        !url.includes('/events') &&
        !url.includes('/queue') &&
        !url.includes('/permissions') &&
        !url.includes('/agent-runs') &&
        !url.includes('/commands') &&
        !url.includes('/goals') &&
        !url.includes('/workspace') &&
        !url.includes('/worktree')
      ) {
        snapshotCalls += 1
        if (blockSecondSnapshot && snapshotCalls >= 2) {
          await new Promise<void>((resolve) => {
            deferred.release = resolve
          })
        }
      }
      return base.fetchImpl(input, init)
    })
    const client = new ApiClient({ fetchImpl: wrappedFetch, maxAttempts: 1 })

    const first = render(
      <ConversationPane
        conversationId="conv_cached_pane"
        client={client}
        variant="panel"
      />,
    )

    expect(await screen.findByText('Navegador aberto com sucesso.')).toBeInTheDocument()
    await waitFor(() => {
      expect(customAgentCalls).toBe(1)
      expect(pluginCommandCalls).toBe(1)
      expect(skillCalls).toBe(1)
    })

    // Simulate switching tabs (unmount + remount with the same ApiClient) while the
    // background revalidation snapshot is still in flight.
    first.unmount()
    blockSecondSnapshot = true

    render(
      <ConversationPane
        conversationId="conv_cached_pane"
        client={client}
        variant="panel"
      />,
    )

    // Messages and activities render synchronously from cache without blocking placeholder.
    expect(screen.queryByText('Carregando conversa…')).not.toBeInTheDocument()
    expect(screen.getByText('Abra o navegador na área de trabalho')).toBeInTheDocument()
    expect(screen.getByText('Navegador aberto com sucesso.')).toBeInTheDocument()
    expect(screen.getByText('Executou comando no desktop')).toBeInTheDocument()

    // Composer global catalogs were served from the 60s TTL cache without redundant requests.
    await waitFor(() => {
      expect(snapshotCalls).toBeGreaterThanOrEqual(2)
    })
    expect(customAgentCalls).toBe(1)
    expect(pluginCommandCalls).toBe(1)
    expect(skillCalls).toBe(1)

    deferred.release?.()
  })
})
