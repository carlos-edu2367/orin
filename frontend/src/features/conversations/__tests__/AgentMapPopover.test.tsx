import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { ThemeProvider, useTheme } from '../../../app/ThemeContext'
import { AgentMapPopover } from '../AgentMapPopover'
import { Composer } from '../Composer'
import type { TodoItem } from '../activityTypes'

function makeAgentMapFetch() {
  const calls: Array<{ method: string; url: string; body: Record<string, unknown> | null }> = []
  const fetchImpl = vi.fn<typeof fetch>((input, init) => {
    const url = String(input)
    const method = init?.method ?? 'GET'
    const body = typeof init?.body === 'string' ? (JSON.parse(init.body) as Record<string, unknown>) : null
    calls.push({ method, url, body })

    if (url.endsWith('/overview')) {
      return Promise.resolve(
        new Response(
          JSON.stringify({
            conversation_id: 'conv_1',
            title: 'Freela Editora',
            state: 'running',
            provider: 'google-antigravity',
            model_id: 'gemini-4-neon-xhigh',
            token_usage: { input_tokens: 1000, output_tokens: 500, total_tokens: 1500 },
            agents: [
              {
                agent_id: 'main',
                name: 'Main',
                role: 'main',
                parent_agent_id: null,
                provider: 'google-antigravity',
                model_id: 'gemini-4-neon-xhigh',
                state: 'running',
                token_usage: { input_tokens: 1000, output_tokens: 500, total_tokens: 1500 },
              },
              {
                agent_id: 'sub_1',
                name: 'Exec-UI',
                role: 'executor-antigravity',
                parent_agent_id: 'main',
                provider: 'google-antigravity',
                model_id: 'gemini-4-neon-xhigh',
                state: 'running',
                token_usage: { input_tokens: 400, output_tokens: 200, total_tokens: 600 },
              },
              {
                agent_id: 'sub_2',
                name: 'Revisor',
                role: 'revisor-antigravity',
                parent_agent_id: 'main',
                provider: 'google-antigravity',
                model_id: 'gemini-4-neon-xhigh',
                state: 'completed',
                token_usage: { input_tokens: 200, output_tokens: 100, total_tokens: 300 },
              },
            ],
            tools: [{ tool_name: 'run_command', kind: 'terminal', count: 4, failures: 0, agent_id: 'sub_1' }],
            messages: [
              {
                event_id: 'ev_1',
                from_agent_id: 'main',
                to_agent_id: 'sub_1',
                preview: 'Implementar árvore de agentes no composer',
                occurred_at: '2026-12-17T18:00:00Z',
              },
              {
                event_id: 'ev_2',
                from_agent_id: 'sub_2',
                to_agent_id: 'main',
                preview: 'Auditoria concluída sem falhas.',
                occurred_at: '2026-12-17T18:01:00Z',
              },
            ],
            errors: [],
            turns: [],
            activity_count: 12,
            duration_seconds: 95,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      )
    }

    if (url.endsWith('/agent-runs')) {
      return Promise.resolve(
        new Response(
          JSON.stringify({
            conversation_id: 'conv_1',
            runs: [
              {
                agent_id: 'sub_1',
                user_id: 'u1',
                conversation_id: 'conv_1',
                turn_id: 't1',
                parent_agent_id: 'main',
                subagent_type: 'executor-antigravity',
                provider: 'google-antigravity',
                model_id: 'gemini-4-neon-xhigh',
                effort: 'xhigh',
                state: 'running',
                task_digest: 'Implementar árvore de agentes no composer',
                history_path: null,
                worktree_path: null,
                pipeline_run_id: null,
                last_activity_at: '2026-12-17T18:02:00Z',
                elapsed_seconds: 42,
                current_tool: 'edit_file',
                tool_calls: 4,
                input_tokens: 400,
                output_tokens: 200,
                cost_usd: null,
                result_ref: null,
                created_at: '2026-12-17T18:01:00Z',
                finished_at: null,
                stalled: false,
                merge_state: null,
              },
              {
                agent_id: 'sub_2',
                user_id: 'u1',
                conversation_id: 'conv_1',
                turn_id: 't1',
                parent_agent_id: 'main',
                subagent_type: 'revisor-antigravity',
                provider: 'google-antigravity',
                model_id: 'gemini-4-neon-xhigh',
                effort: 'high',
                state: 'completed',
                task_digest: 'Revisar layout e contraste do chat',
                history_path: null,
                worktree_path: null,
                pipeline_run_id: null,
                last_activity_at: '2026-12-17T18:01:30Z',
                elapsed_seconds: 18,
                current_tool: null,
                tool_calls: 2,
                input_tokens: 200,
                output_tokens: 100,
                cost_usd: null,
                result_ref: 'reports/revisor.md',
                created_at: '2026-12-17T18:00:00Z',
                finished_at: '2026-12-17T18:01:30Z',
                stalled: false,
                merge_state: null,
              },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      )
    }

    if (url.includes('/agents/') && url.endsWith('/messages') && method === 'GET') {
      return Promise.resolve(
        new Response(
          JSON.stringify({
            conversation_id: 'conv_1',
            agent_id: 'sub_1',
            messages: [
              {
                control_id: 'ctl_1',
                agent_id: 'sub_1',
                sender_kind: 'agent',
                sender_agent_id: 'main',
                message: 'Prompt completo enviado para Exec-UI',
                preview: 'Prompt completo enviado para Exec-UI',
                state: 'delivered',
                created_at: '2026-12-17T18:01:00Z',
                delivered_at: '2026-12-17T18:01:01Z',
              },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      )
    }

    if (url.includes('/agents/') && url.endsWith('/messages') && method === 'POST') {
      return Promise.resolve(
        new Response(
          JSON.stringify({
            control_id: 'ctl_2',
            conversation_id: 'conv_1',
            agent_id: 'sub_1',
            state: 'queued',
            message: body?.message ?? '',
            preview: body?.message ?? '',
          }),
          { status: 202, headers: { 'Content-Type': 'application/json' } },
        ),
      )
    }

    if (url.includes('/agents/') && url.endsWith('/stop')) {
      return Promise.resolve(
        new Response(
          JSON.stringify({ conversation_id: 'conv_1', agent_id: 'sub_1', stopped: true, state: 'cancelled' }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      )
    }

    if (url.includes('/agents/') && url.endsWith('/resume')) {
      return Promise.resolve(
        new Response(
          JSON.stringify({ conversation_id: 'conv_1', agent_id: 'sub_2', resumed: true, state: 'running', turn_id: 't2' }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      )
    }

    return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }))
  })
  return { fetchImpl, calls }
}

const SAMPLE_TODOS: TodoItem[] = [
  { id: 't1', content: 'Implementar cache de imagens', status: 'completed' },
  { id: 't2', content: 'Criar Mapa de Agentes em árvore', status: 'in_progress', activeForm: 'Montando popover em árvore' },
  { id: 't3', content: 'Subir branch pro GitHub', status: 'pending' },
]

describe('AgentMapPopover & Composer integration', () => {
  beforeEach(() => {
    window.localStorage.clear()
  })

  it('renders tree view with Main + subagents, supports detail inspection, stop/send actions, and Escape back-navigation', async () => {
    const user = userEvent.setup()
    const { fetchImpl, calls } = makeAgentMapFetch()
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:49200', fetchImpl })

    render(
      <AgentMapPopover
        client={client}
        conversationId="conv_1"
        conversationTitle="Freela Editora"
        mainModelId="gemini-4-neon-xhigh"
        running
        todos={SAMPLE_TODOS}
      />,
    )

    // Toggle open with Alt+Shift+A
    fireEvent.keyDown(document, { key: 'a', altKey: true, shiftKey: true })
    expect(await screen.findByTestId('agent-map-popover')).toBeInTheDocument()

    // Main + 2 subagents appear (running first)
    expect(screen.getByTestId('agent-map-main-row')).toHaveTextContent('Freela Editora')
    const sub1 = await screen.findByTestId('agent-map-node-sub_1')
    expect(sub1).toHaveTextContent('Exec-UI')
    expect(sub1).toHaveTextContent('Rodando: edit_file')

    // Click Active filter -> hides completed sub_2
    await user.click(screen.getByRole('button', { name: /Ativos \(1\)/ }))
    expect(screen.queryByTestId('agent-map-node-sub_2')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /Todos \(2\)/ }))
    expect(screen.getByTestId('agent-map-node-sub_2')).toBeInTheDocument()

    // Inspect sub_1 detail -> loads prompt, allows stopping and sending message
    await user.click(sub1)
    await waitFor(() => {
      expect(screen.getByTestId('agent-map-prompt-body')).toHaveTextContent('Prompt completo enviado para Exec-UI')
    })
    await user.type(screen.getByPlaceholderText(/Enviar instrução/), 'Foca na aba de tarefas')
    await user.click(screen.getByRole('button', { name: 'Enviar' }))
    await waitFor(() => {
      expect(calls.some((c) => c.method === 'POST' && c.url.endsWith('/agents/sub_1/messages'))).toBe(true)
    })

    await user.click(screen.getByRole('button', { name: 'Parar agente' }))
    await waitFor(() => {
      expect(calls.some((c) => c.method === 'POST' && c.url.endsWith('/agents/sub_1/stop'))).toBe(true)
    })

    // First Escape goes back to tree; second Escape closes popover
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.getByTestId('agent-map-tree-list')).toBeInTheDocument()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByTestId('agent-map-popover')).not.toBeInTheDocument()
  })

  it('displays session tasks in Tasks tab, hides floating TodoBar by default in Composer, and keeps effort unlocked while running', async () => {
    const user = userEvent.setup()
    const { fetchImpl } = makeAgentMapFetch()
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:49200', fetchImpl })
    const onEffortChange = vi.fn()

    function ComposerWithPlacementToggle() {
      const { setTodoBarPlacement } = useTheme()
      return (
        <div>
          <button type="button" onClick={() => setTodoBarPlacement('composer')}>
            show-floating-todo
          </button>
          <Composer
            value=""
            onChange={() => {}}
            onSubmit={() => {}}
            running={true}
            todos={SAMPLE_TODOS}
            effortControl={{
              supportedEfforts: ['low', 'medium', 'high', 'xhigh'],
              defaultEffort: 'medium',
              value: 'high',
              onChange: onEffortChange,
              disabled: false,
              running: true,
            }}
            agentMapControl={{
              client,
              conversationId: 'conv_1',
              conversationTitle: 'Freela Editora',
              running: true,
              todos: SAMPLE_TODOS,
            }}
          />
        </div>
      )
    }

    render(
      <ThemeProvider>
        <ComposerWithPlacementToggle />
      </ThemeProvider>,
    )

    // Floating TodoBar is hidden by default when tasks live in Agent Map
    expect(screen.queryByTestId('todo-bar')).not.toBeInTheDocument()

    // Effort picker remains enabled while running and changes persist for next turn
    const effortTrigger = screen.getByTestId('effort-picker-trigger')
    expect(effortTrigger).not.toBeDisabled()
    await user.click(effortTrigger)
    await user.click(screen.getByRole('option', { name: /Muito alto/i }))
    expect(onEffortChange).toHaveBeenCalledWith('xhigh')

    // Open Agent Map -> switch to Tarefas tab
    await user.click(screen.getByTestId('agent-map-trigger'))
    await user.click(screen.getByTestId('agent-map-tab-tasks'))
    expect(screen.getByTestId('agent-map-tasks-pill')).toHaveTextContent('1/3')
    expect(screen.getByTestId('agent-map-tasks-live')).toHaveTextContent('Montando popover em árvore')
    expect(screen.getAllByTestId('agent-map-task-item')).toHaveLength(3)

    // Filter tasks by status
    await user.click(screen.getByRole('button', { name: /Pendentes \(1\)/ }))
    expect(screen.getAllByTestId('agent-map-task-item')).toHaveLength(1)

    // Opting back into floating TodoBar via preference restores it immediately
    await user.click(screen.getByRole('button', { name: 'show-floating-todo' }))
    expect(screen.getByTestId('todo-bar')).toBeInTheDocument()
  })
})
