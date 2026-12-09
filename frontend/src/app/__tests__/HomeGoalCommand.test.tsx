import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../api/client'
import { Home } from '../Home'
import { ThemeProvider } from '../ThemeContext'

const READY_SESSION = { status: 'ready', csrfToken: 'csrf-home-goal' } as const

const MODEL = {
  provider: 'openrouter',
  model_id: 'anthropic/model-a',
  display_name: 'Model A',
  context_window: 128000,
  capabilities: [],
  input_modalities: ['text'],
  output_modalities: ['text'],
  pricing: null,
  is_favorite: false,
  refreshed_at: null,
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

type Created = Record<string, unknown>

function renderHome(createReply: () => Response | Promise<Response>) {
  const created: Created[] = []
  const other: string[] = []
  const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
    const url = typeof input === 'string' ? input : (input as Request).url ?? String(input)
    const method = (init?.method ?? 'GET').toUpperCase()
    if (url.includes('/models')) return json({ items: [MODEL] })
    if (url.endsWith('/v1/conversations') && method === 'POST') {
      created.push(typeof init?.body === 'string' ? JSON.parse(init.body) : {})
      return createReply()
    }
    if (method !== 'GET') other.push(`${method} ${url}`)
    if (url.includes('/v1/settings/code-mode')) return json({ autonomy: 'balanced', system_notifications: false, monitoring_enabled: true })
    return json({ items: [] })
  })
  const client = new ApiClient({ fetchImpl, maxAttempts: 1 })
  const router = createMemoryRouter(
    [
      { path: '/', element: <Home client={client} bootstrap={READY_SESSION} /> },
      { path: '/chats/:conversationId', element: <div data-testid="navigated-chat">Chat aberto</div> },
    ],
    { initialEntries: ['/'] },
  )
  render(
    <ThemeProvider>
      <RouterProvider router={router} />
    </ThemeProvider>,
  )
  return { created, other, router }
}

async function send(text: string) {
  const input = await screen.findByRole('textbox', { name: 'Mensagem' })
  fireEvent.change(input, { target: { value: text } })
  const button = screen.getByRole('button', { name: 'Enviar mensagem' })
  await waitFor(() => expect(button).not.toBeDisabled())
  fireEvent.click(button)
}

const RECEIPT = { conversation_id: 'chat_goal_1', title: 'Objetivo', turn_id: 't1', message_id: 'm1', state: 'queued', goal: { run_id: 'run-1', max_tokens: 500000 } }

describe('/goal on the home screen', () => {
  beforeEach(() => {
    window.localStorage.clear()
  })

  it('creates the conversation and the goal in one action, with the objective as the message, and opens the chat', async () => {
    const { created, other } = renderHome(() => json(RECEIPT, 201))
    await send('/goal migrar o módulo de pagamentos --budget 500k')
    await waitFor(() => expect(screen.getByTestId('navigated-chat')).toBeInTheDocument())
    expect(created).toHaveLength(1)
    expect(created[0].message).toBe('migrar o módulo de pagamentos')
    expect(created[0].goal).toEqual({ objective: 'migrar o módulo de pagamentos', max_tokens: 500000 })
    // the same selection a normal message would use
    expect(created[0].selection).toEqual({ provider: 'openrouter', model_id: 'anthropic/model-a' })
    expect(created[0].code_mode).toBe('chat')
    // no separate goal route is called: it is one POST
    expect(other.filter((entry) => entry.includes('/goal'))).toEqual([])
  })

  it('sends max_tokens null when no ceiling was typed (no ceiling by default)', async () => {
    const { created } = renderHome(() => json({ ...RECEIPT, goal: { run_id: 'run-1', max_tokens: null } }, 201))
    await send('/goal escrever a documentação')
    await waitFor(() => expect(screen.getByTestId('navigated-chat')).toBeInTheDocument())
    expect(created[0].goal).toEqual({ objective: 'escrever a documentação', max_tokens: null })
  })

  it('shows the error and stays on the home screen when the ceiling is invalid (nothing is created)', async () => {
    const { created } = renderHome(() => json(RECEIPT, 201))
    await send('/goal algo --max-tokens 10')
    expect(await screen.findByText(/pelo menos 1\.000/)).toBeInTheDocument()
    expect(created).toHaveLength(0)
    expect(screen.queryByTestId('navigated-chat')).not.toBeInTheDocument()
  })

  it('explains a server refusal in pt-BR and does not navigate', async () => {
    const { created } = renderHome(() => json({ error: { code: 'GOAL_MAX_TOKENS_INVALID', category: 'VALIDATION', message: 'x', retryable: false } }, 422))
    await send('/goal algo --max-tokens 2000')
    expect(await screen.findByText(/deve ser pelo menos 1\.000/)).toBeInTheDocument()
    expect(created).toHaveLength(1)
    expect(screen.queryByTestId('navigated-chat')).not.toBeInTheDocument()
  })

  it('/goal status on the home screen asks for a conversation and creates nothing', async () => {
    const { created } = renderHome(() => json(RECEIPT, 201))
    await send('/goal status')
    expect(await screen.findByText('Abra uma conversa para usar o /goal status.')).toBeInTheDocument()
    expect(created).toHaveLength(0)
  })

  it('a normal message still creates a conversation without any goal', async () => {
    const { created } = renderHome(() => json({ ...RECEIPT, goal: undefined }, 201))
    await send('Oi, tudo bem?')
    await waitFor(() => expect(screen.getByTestId('navigated-chat')).toBeInTheDocument())
    expect(created[0].message).toBe('Oi, tudo bem?')
    expect(created[0]).not.toHaveProperty('goal')
  })
})
