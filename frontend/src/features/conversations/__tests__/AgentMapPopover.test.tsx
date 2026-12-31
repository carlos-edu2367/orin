import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { ThemeProvider, useTheme } from '../../../app/ThemeContext'
import { AgentMapPopover } from '../AgentMapPopover'
import { Composer } from '../Composer'
import type { TodoItem } from '../activityTypes'
import { clearRunningSubagents, getRunningSubagents } from '../liveSubagentsStore'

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
    clearRunningSubagents()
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

  it('polls while closed, filters :main agents out of subagents count, hides raw SHA-256 digests, and separates full Prompt history from real Resposta', async () => {
    const user = userEvent.setup()
    const rawSha256 = 'a'.repeat(64)
    const fetchImpl = vi.fn<typeof fetch>((input) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
      if (url.endsWith('/overview')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: 'conv_pr3',
              title: 'Auditoria PR3',
              state: 'running',
              provider: 'google-antigravity',
              model_id: 'gemini-4-neon-xhigh',
              token_usage: { input_tokens: 1000, output_tokens: 400, total_tokens: 1400, usage_reported: true },
              agents: [
                {
                  agent_id: 'agent:conv_pr3:main',
                  name: 'Orin',
                  role: 'Agente principal',
                  parent_agent_id: null,
                  provider: 'google-antigravity',
                  model_id: 'gemini-4-neon-xhigh',
                  state: 'running',
                  token_usage: { input_tokens: 800, output_tokens: 300, total_tokens: 1100, usage_reported: true },
                },
                {
                  agent_id: 'agent:conv_pr3:sub-1',
                  name: 'Executor-PR3',
                  role: 'general',
                  parent_agent_id: 'agent:conv_pr3:main',
                  provider: 'google-antigravity',
                  model_id: 'gemini-4-neon-xhigh',
                  state: 'running',
                  token_usage: { input_tokens: 200, output_tokens: 100, total_tokens: 300, usage_reported: true },
                },
              ],
              tools: [],
              messages: [
                {
                  event_id: 'ev-in-1',
                  from_agent_id: 'agent:conv_pr3:main',
                  to_agent_id: 'agent:conv_pr3:sub-1',
                  preview: 'Implementar barra de status viva acima do composer',
                  occurred_at: '2026-12-19T10:00:00Z',
                },
                {
                  event_id: 'ev-out-1',
                  from_agent_id: 'agent:conv_pr3:sub-1',
                  to_agent_id: 'agent:conv_pr3:main',
                  preview: 'Relatório final: barra implementada e 100% testada.',
                  occurred_at: '2026-12-19T10:02:00Z',
                },
              ],
              errors: [],
              turns: [],
              activity_count: 8,
              duration_seconds: 120,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      if (url.endsWith('/agent-runs')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: 'conv_pr3',
              runs: [
                {
                  agent_id: 'agent:conv_pr3:main',
                  parent_agent_id: null,
                  subagent_type: 'main',
                  state: 'running',
                  task_digest: rawSha256,
                  tool_calls: 2,
                  input_tokens: 800,
                  output_tokens: 300,
                },
                {
                  agent_id: 'agent:conv_pr3:sub-1',
                  parent_agent_id: 'agent:conv_pr3:main',
                  subagent_type: 'general',
                  state: 'running',
                  task_digest: rawSha256,
                  current_tool: 'edit_file',
                  tool_calls: 4,
                  elapsed_seconds: 35,
                  input_tokens: 200,
                  output_tokens: 100,
                },
              ],
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      if (url.includes('/agents/agent%3Aconv_pr3%3Asub-1/messages')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: 'conv_pr3',
              agent_id: 'agent:conv_pr3:sub-1',
              messages: [
                {
                  control_id: 'c1',
                  agent_id: 'agent:conv_pr3:sub-1',
                  sender_kind: 'parent',
                  sender_agent_id: 'agent:conv_pr3:main',
                  message: 'Primeira instrução de implementação',
                  preview: 'Primeira instrução de implementação',
                  state: 'delivered',
                  created_at: '2026-12-19T10:00:00Z',
                  delivered_at: '2026-12-19T10:00:01Z',
                },
                {
                  control_id: 'c2',
                  agent_id: 'agent:conv_pr3:sub-1',
                  sender_kind: 'user',
                  sender_agent_id: null,
                  message: 'Segunda instrução de ajuste',
                  preview: 'Segunda instrução de ajuste',
                  state: 'delivered',
                  created_at: '2026-12-19T10:01:00Z',
                  delivered_at: '2026-12-19T10:01:01Z',
                },
              ],
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }))
    })
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:49200', fetchImpl })

    const { rerender } = render(
      <AgentMapPopover
        client={client}
        conversationId="conv_pr3"
        conversationTitle="Auditoria PR3"
        running={true}
        openSignal={0}
      />,
    )

    // Even while closed, AgentMapPopover loads only lightweight /agent-runs (never /overview),
    // updates trigger badge, publishes to liveSubagentsStore, and does NOT re-fetch just because hasRunningRuns flipped.
    await waitFor(() => {
      expect(getRunningSubagents('conv_pr3').has('agent:conv_pr3:sub-1')).toBe(true)
      expect(getRunningSubagents('conv_pr3').has('agent:conv_pr3:main')).toBe(false)
      expect(screen.getByTestId('agent-map-trigger')).toHaveClass('has-running')
      expect(screen.getByTestId('agent-map-trigger')).toHaveTextContent('1')
    })

    const urlsBeforeOpen = fetchImpl.mock.calls.map(([input]) =>
      typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url,
    )
    expect(urlsBeforeOpen.filter((u) => u.endsWith('/overview'))).toHaveLength(0)
    expect(urlsBeforeOpen.filter((u) => u.endsWith('/agent-runs'))).toHaveLength(1)

    // Declarative open via openSignal (used by ChatLiveStatusBar chip)
    rerender(
      <AgentMapPopover
        client={client}
        conversationId="conv_pr3"
        conversationTitle="Auditoria PR3"
        running={true}
        openSignal={1}
      />,
    )

    expect(await screen.findByTestId('agent-map-popover')).toBeInTheDocument()
    // Main (:main) did NOT leak into subagents list; counts stay 1 / 1
    expect(screen.queryByTestId('agent-map-node-agent:conv_pr3:main')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Ativos \(1\)/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Todos \(1\)/ })).toBeInTheDocument()

    // Raw SHA-256 digest is never shown; readable preview appears instead
    const subNode = screen.getByTestId('agent-map-node-agent:conv_pr3:sub-1')
    expect(subNode.textContent).not.toContain(rawSha256)
    expect(subNode.textContent).toContain('Implementar barra de status viva acima do composer')

    // Inspect detail: Prompt tab consolidates full inbound history (newest first)
    await user.click(subNode)
    await waitFor(() => {
      const promptBody = screen.getByTestId('agent-map-prompt-body').textContent ?? ''
      expect(promptBody).toContain('Segunda instrução de ajuste')
      expect(promptBody).toContain('Primeira instrução de implementação')
      expect(promptBody.indexOf('Segunda instrução de ajuste')).toBeLessThan(
        promptBody.indexOf('Primeira instrução de implementação'),
      )
    })

    // Resposta tab shows the real reply from the subagent (never echoing the 2nd inbound prompt)
    await user.click(screen.getByTestId('agent-map-detail-result'))
    const replyBody = screen.getByTestId('agent-map-result-body').textContent ?? ''
    expect(replyBody).toContain('Relatório final: barra implementada e 100% testada.')
    expect(replyBody).not.toContain('Segunda instrução de ajuste')
  })

  it('guards closed polling with inFlight so slow /agent-runs responses never stack overlapping requests', async () => {
    vi.useFakeTimers()
    try {
      let runsCalls = 0
      let overviewCalls = 0
      const deferred: { resolve: ((value: Response) => void) | null } = { resolve: null }

      const fetchImpl = vi.fn<typeof fetch>((input) => {
        const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
        if (url.endsWith('/overview')) {
          overviewCalls += 1
          return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }))
        }
        if (url.endsWith('/agent-runs')) {
          runsCalls += 1
          if (runsCalls === 1) {
            return new Promise<Response>((resolve) => {
              deferred.resolve = resolve
            })
          }
          return Promise.resolve(
            new Response(
              JSON.stringify({
                conversation_id: 'conv_slow',
                runs: [
                  {
                    agent_id: 'agent:conv_slow:sub-1',
                    parent_agent_id: 'agent:conv_slow:main',
                    subagent_type: 'general',
                    state: 'running',
                    task_digest: 'Ainda executando',
                    tool_calls: 2,
                  },
                ],
              }),
              { status: 200, headers: { 'Content-Type': 'application/json' } },
            ),
          )
        }
        return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }))
      })

      const client = new ApiClient({ baseUrl: 'http://127.0.0.1:49200', fetchImpl })
      render(<AgentMapPopover client={client} conversationId="conv_slow" running={true} />)

      expect(runsCalls).toBe(1)
      expect(overviewCalls).toBe(0)

      // Advance across 3 polling ticks while the 1st request is still pending -> no stacking
      await vi.advanceTimersByTimeAsync(10_500)
      expect(runsCalls).toBe(1)
      expect(overviewCalls).toBe(0)

      // Complete the 1st request with a running subagent -> still does NOT trigger an immediate duplicate fetch
      deferred.resolve?.(
        new Response(
          JSON.stringify({
            conversation_id: 'conv_slow',
            runs: [
              {
                agent_id: 'agent:conv_slow:sub-1',
                parent_agent_id: 'agent:conv_slow:main',
                subagent_type: 'general',
                state: 'running',
                task_digest: 'Executando',
                tool_calls: 1,
              },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      )
      await Promise.resolve()
      await Promise.resolve()
      expect(runsCalls).toBe(1)
      expect(overviewCalls).toBe(0)

      // After the next 3.5s interval tick, polling resumes cleanly
      await vi.advanceTimersByTimeAsync(3_500)
      expect(runsCalls).toBe(2)
      expect(overviewCalls).toBe(0)
    } finally {
      vi.useRealTimers()
    }
  })

  it('renders horizontal tree with clean default round filter, Show All toggle, nested sub-branch, stalled alert badge, and mode pill', async () => {
    const user = userEvent.setup()
    const onToggleMode = vi.fn()

    const fetchImpl = vi.fn<typeof fetch>((input) => {
      const url = String(input)
      if (url.endsWith('/agent-runs')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: 'conv_htree',
              runs: [
                {
                  agent_id: 'sub_stalled',
                  parent_agent_id: 'main',
                  turn_id: 't2',
                  name: 'Worker-Travado',
                  subagent_type: 'executor-antigravity',
                  model_id: 'google-antigravity/gemini-4-neon-xhigh',
                  state: 'running',
                  health: 'stalled',
                  stalled: true,
                  idle_seconds: 240,
                  description: 'Aguardando resposta de rede',
                  current_tool: 'run_command',
                  tool_calls: 7,
                  elapsed_seconds: 310,
                  created_at: '2026-12-30T10:10:00Z',
                },
                {
                  agent_id: 'sub_nested',
                  parent_agent_id: 'sub_stalled',
                  turn_id: 't2',
                  name: 'Sub-Filho',
                  subagent_type: 'explore',
                  model_id: 'gemini-4-neon-xhigh',
                  state: 'running',
                  health: 'healthy',
                  idle_seconds: 3,
                  description: 'Busca auxiliar',
                  current_tool: 'search_files',
                  tool_calls: 2,
                  elapsed_seconds: 20,
                  created_at: '2026-12-30T10:11:00Z',
                },
                {
                  agent_id: 'sub_recent_done',
                  parent_agent_id: 'main',
                  turn_id: 't2',
                  name: 'Revisor-Atual',
                  subagent_type: 'revisor',
                  state: 'completed',
                  health: 'completed',
                  description: 'Revisão concluída na rodada atual',
                  tool_calls: 3,
                  elapsed_seconds: 45,
                  created_at: '2026-12-30T10:09:00Z',
                },
                {
                  agent_id: 'sub_old_1',
                  parent_agent_id: 'main',
                  turn_id: 't1',
                  name: 'Antigo-1',
                  subagent_type: 'general',
                  state: 'completed',
                  health: 'completed',
                  description: 'Rodada antiga 1',
                  tool_calls: 1,
                  created_at: '2026-12-30T08:00:00Z',
                },
                {
                  agent_id: 'sub_old_2',
                  parent_agent_id: 'main',
                  turn_id: 't1',
                  name: 'Antigo-2',
                  subagent_type: 'general',
                  state: 'completed',
                  health: 'completed',
                  description: 'Rodada antiga 2',
                  tool_calls: 1,
                  created_at: '2026-12-30T07:50:00Z',
                },
                {
                  agent_id: 'sub_old_3',
                  parent_agent_id: 'main',
                  turn_id: 't1',
                  name: 'Antigo-3',
                  subagent_type: 'general',
                  state: 'stopped',
                  health: 'stopped',
                  description: 'Rodada antiga 3',
                  tool_calls: 1,
                  created_at: '2026-12-30T07:40:00Z',
                },
              ],
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      if (url.endsWith('/overview')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: 'conv_htree',
              title: 'Sprint Orin',
              state: 'running',
              provider: 'google-antigravity',
              model_id: 'gemini-4-neon-xhigh',
              agents: [],
              tools: [],
              messages: [],
              errors: [],
              turns: [{ turn_id: 't1', state: 'completed', created_at: '2026-12-30T07:30:00Z' }, { turn_id: 't2', state: 'running', created_at: '2026-12-30T10:00:00Z' }],
              activity_count: 15,
              duration_seconds: 400,
              token_usage: { input_tokens: 100, output_tokens: 50, total_tokens: 150, usage_reported: true },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      if (url.endsWith('/background-tasks')) {
        return Promise.resolve(
          new Response(JSON.stringify({ conversation_id: 'conv_htree', processes: [] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }))
    })

    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:49200', fetchImpl })
    render(
      <AgentMapPopover
        client={client}
        conversationId="conv_htree"
        conversationTitle="Sprint Orin"
        mainModelId="gemini-4-neon-xhigh"
        contextUsage={{
          used_tokens: 42000,
          limit_tokens: 200000,
          percentage: 21,
          system_prompt_tokens: 4000,
          history_tokens: 30000,
          input_tokens: 4000,
          tools_tokens: 2000,
          skills_tokens: 1000,
          mcps_tokens: 1000,
          omitted_messages: 0,
          compaction_count: 0,
          compaction_enabled: true,
        }}
        running={true}
        subagentDisplayMode="background"
        onToggleSubagentDisplayMode={onToggleMode}
      />,
    )

    // Trigger highlights stalled alert even before opening
    const trigger = screen.getByTestId('agent-map-trigger')
    await waitFor(() => {
      expect(trigger).toHaveClass('has-stalled')
      expect(screen.getByTestId('agent-map-alert-dot')).toBeInTheDocument()
      expect(screen.getByTestId('agent-map-alert-badge')).toBeInTheDocument()
      expect(trigger.getAttribute('title')).toContain('1 sem atividade')
    })

    await user.click(trigger)
    expect(await screen.findByTestId('agent-map-horizontal-tree')).toBeInTheDocument()

    // Mode pill toggles display mode
    const modeToggle = screen.getByTestId('agent-map-mode-toggle')
    expect(modeToggle).toHaveTextContent('2º plano')
    await user.click(modeToggle)
    expect(onToggleMode).toHaveBeenCalledTimes(1)

    // Clean default tree shows only current round + active (3 nodes), hiding older turn t1 nodes
    const stalledNode = await screen.findByTestId('agent-map-node-sub_stalled')
    expect(stalledNode).toHaveAttribute('data-health', 'stalled')
    expect(stalledNode).toHaveTextContent('Sem atividade há 4m')
    const nestedNode = screen.getByTestId('agent-map-node-sub_nested')
    expect(nestedNode.closest('li')).toHaveAttribute('data-depth', '1')
    expect(screen.getByTestId('agent-map-node-sub_recent_done')).toBeInTheDocument()
    expect(screen.queryByTestId('agent-map-node-sub_old_1')).not.toBeInTheDocument()

    // Search input appears because there are >4 subagents total
    expect(screen.getByPlaceholderText('Filtrar subagentes…')).toBeInTheDocument()

    // Clicking "Mostrar todos (6)" reveals older subagents
    await user.click(screen.getByTestId('agent-map-show-all-btn'))
    expect(screen.getByTestId('agent-map-node-sub_old_1')).toBeInTheDocument()
    expect(screen.getByTestId('agent-map-node-sub_old_3')).toBeInTheDocument()
  })

  it('renders separate background tasks and todos section below Main, expands process log, and stops a running process', async () => {
    const user = userEvent.setup()
    const stopCalls: string[] = []
    let procRunning = true

    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = String(input)
      const method = init?.method ?? 'GET'
      if (url.endsWith('/agent-runs')) {
        return Promise.resolve(
          new Response(JSON.stringify({ conversation_id: 'conv_bg', runs: [] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      if (url.endsWith('/overview')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: 'conv_bg',
              title: 'Build Server',
              state: 'idle',
              provider: 'google-antigravity',
              model_id: 'gemini-4-neon-xhigh',
              agents: [],
              tools: [],
              messages: [],
              errors: [],
              turns: [],
              activity_count: 1,
              duration_seconds: 10,
              token_usage: { input_tokens: 0, output_tokens: 0, total_tokens: 0, usage_reported: false },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      if (url.endsWith('/background-tasks')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: 'conv_bg',
              processes: [
                {
                  pid: 4321,
                  command: 'npm run dev',
                  label: 'Vite Dev Server',
                  status: procRunning ? 'running' : 'stopped',
                  exit_code: procRunning ? null : 0,
                  started_at: '2026-12-30T10:00:00Z',
                  finished_at: procRunning ? null : '2026-12-30T10:02:00Z',
                  log_path: '/tmp/vite.log',
                  tail: 'VITE v6 ready on http://localhost:5173',
                },
                {
                  pid: 4320,
                  command: 'pytest -q',
                  label: 'Testes unitários',
                  status: 'exited',
                  exit_code: 0,
                  started_at: '2026-12-30T09:50:00Z',
                  finished_at: '2026-12-30T09:51:00Z',
                  log_path: null,
                  tail: null,
                },
              ],
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      if (url.endsWith('/background-tasks/4321/stop') && method === 'POST') {
        stopCalls.push(url)
        procRunning = false
        return Promise.resolve(
          new Response(JSON.stringify({ pid: 4321, stopped: true, status: 'stopped' }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }))
    })

    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:49200', fetchImpl })
    render(
      <AgentMapPopover
        client={client}
        conversationId="conv_bg"
        conversationTitle="Build Server"
        todos={SAMPLE_TODOS}
      />,
    )

    // Closed popover must NOT call /background-tasks
    await waitFor(() => {
      expect(fetchImpl.mock.calls.some(([u]) => String(u).endsWith('/agent-runs'))).toBe(true)
    })
    expect(fetchImpl.mock.calls.some(([u]) => String(u).endsWith('/background-tasks'))).toBe(false)

    await user.click(screen.getByTestId('agent-map-trigger'))
    const bgSection = await screen.findByTestId('agent-map-background-section')
    const htree = screen.getByTestId('agent-map-horizontal-tree')
    // Background section is strictly separate (NOT nested inside horizontal tree)
    expect(htree.contains(bgSection)).toBe(false)

    // Lists running and exited processes + session todos
    expect(await screen.findByTestId('agent-map-bg-process-4321')).toHaveTextContent('Vite Dev Server')
    expect(screen.getByTestId('agent-map-bg-process-4320')).toHaveTextContent('Testes unitários')
    expect(screen.getByTestId('agent-map-bg-todos')).toHaveTextContent('1/3 (33%)')

    // Expand log tail
    await user.click(screen.getByTestId('agent-map-bg-log-toggle-4321'))
    expect(screen.getByTestId('agent-map-bg-log-4321')).toHaveTextContent('VITE v6 ready')

    // Stop running background process
    await user.click(screen.getByTestId('agent-map-bg-stop-4321'))
    await waitFor(() => {
      expect(stopCalls).toHaveLength(1)
    })
  })

  it('opens paginated SubagentInspectorModal on click, loads older steps, fetches full truncated output, polls incrementally, and handles Escape without leaking', async () => {
    const user = userEvent.setup()
    const transcriptRequests: string[] = []
    let incrementalTick = 0

    const fetchImpl = vi.fn<typeof fetch>((input) => {
      const url = String(input)
      if (url.endsWith('/agent-runs')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: 'conv_insp',
              runs: [
                {
                  agent_id: 'sub_live',
                  parent_agent_id: 'main',
                  turn_id: 't1',
                  name: 'Executor-Live',
                  subagent_type: 'executor-antigravity',
                  model_id: 'gemini-4-neon-xhigh',
                  state: 'running',
                  health: 'healthy',
                  idle_seconds: 2,
                  description: 'Rodando suíte de testes',
                  current_tool: 'run_command',
                  tool_calls: 3,
                  elapsed_seconds: 25,
                  input_tokens: 1200,
                  output_tokens: 450,
                },
              ],
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      if (url.endsWith('/overview')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: 'conv_insp',
              title: 'Inspeção Live',
              state: 'running',
              provider: 'google-antigravity',
              model_id: 'gemini-4-neon-xhigh',
              agents: [],
              tools: [],
              messages: [],
              errors: [],
              turns: [],
              activity_count: 5,
              duration_seconds: 30,
              token_usage: { input_tokens: 0, output_tokens: 0, total_tokens: 0, usage_reported: false },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      if (url.endsWith('/background-tasks')) {
        return Promise.resolve(
          new Response(JSON.stringify({ conversation_id: 'conv_insp', processes: [] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      if (url.includes('/agents/sub_live/transcript')) {
        transcriptRequests.push(url)
        const parsed = new URL(url)
        const beforeId = parsed.searchParams.get('before_id')
        const afterId = parsed.searchParams.get('after_id')
        const eventId = parsed.searchParams.get('event_id')

        if (eventId === '11') {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                conversation_id: 'conv_insp',
                agent_id: 'sub_live',
                name: 'Executor-Live',
                state: 'running',
                health: 'healthy',
                entries: [
                  {
                    id: 11,
                    event_type: 'tool.completed',
                    kind: 'tool',
                    created_at: '2026-12-30T10:01:00Z',
                    title: 'npm test',
                    tool_name: 'run_command',
                    status: 'ok',
                    duration_ms: 1450,
                    input_preview: 'npm test',
                    output_preview: 'SAIDA COMPLETA SEM TRUNCAMENTO: 42 passed',
                    output_truncated: false,
                    error: null,
                  },
                ],
                has_more: false,
                oldest_id: 11,
                newest_id: 11,
              }),
              { status: 200, headers: { 'Content-Type': 'application/json' } },
            ),
          )
        }

        if (beforeId === '10') {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                conversation_id: 'conv_insp',
                agent_id: 'sub_live',
                name: 'Executor-Live',
                state: 'running',
                health: 'healthy',
                entries: [
                  {
                    id: 5,
                    event_type: 'tool.completed',
                    kind: 'tool',
                    created_at: '2026-12-30T10:00:05Z',
                    title: 'read_file',
                    tool_name: 'read_file',
                    status: 'ok',
                    duration_ms: 40,
                    input_preview: 'AgentMapPopover.tsx',
                    output_preview: 'Lido com sucesso',
                    output_truncated: false,
                    error: null,
                  },
                ],
                has_more: false,
                oldest_id: 5,
                newest_id: 5,
              }),
              { status: 200, headers: { 'Content-Type': 'application/json' } },
            ),
          )
        }

        if (afterId === '12') {
          incrementalTick += 1
          return Promise.resolve(
            new Response(
              JSON.stringify({
                conversation_id: 'conv_insp',
                agent_id: 'sub_live',
                name: 'Executor-Live',
                state: 'completed',
                health: 'completed',
                idle_seconds: 0,
                current_tool: null,
                tool_calls: 4,
                input_tokens: 1500,
                output_tokens: 600,
                model_id: 'gemini-4-neon-xhigh',
                result_text: 'Entrega validada com sucesso.',
                entries: [
                  {
                    id: 13,
                    event_type: 'agent.message',
                    kind: 'text',
                    created_at: '2026-12-30T10:02:00Z',
                    title: 'Mensagem',
                    tool_name: null,
                    status: 'ok',
                    duration_ms: null,
                    input_preview: null,
                    output_preview: 'Passo incremental final concluído.',
                    output_truncated: false,
                    error: null,
                  },
                ],
                has_more: false,
                oldest_id: 13,
                newest_id: 13,
              }),
              { status: 200, headers: { 'Content-Type': 'application/json' } },
            ),
          )
        }

        // Initial page (limit=60)
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: 'conv_insp',
              agent_id: 'sub_live',
              name: 'Executor-Live',
              subagent_type: 'executor-antigravity',
              state: 'running',
              health: 'healthy',
              idle_seconds: 2,
              current_tool: 'run_command',
              tool_calls: 3,
              input_tokens: 1200,
              output_tokens: 450,
              model_id: 'gemini-4-neon-xhigh',
              prompt: 'Validar testes do mapa horizontal',
              result_text: '',
              entries: [
                {
                  id: 10,
                  event_type: 'agent.thought',
                  kind: 'thought',
                  created_at: '2026-12-30T10:00:50Z',
                  title: 'Pensamento',
                  tool_name: null,
                  status: null,
                  duration_ms: null,
                  input_preview: null,
                  output_preview: 'Analisando cobertura de testes',
                  output_truncated: false,
                  error: null,
                },
                {
                  id: 11,
                  event_type: 'tool.completed',
                  kind: 'tool',
                  created_at: '2026-12-30T10:01:00Z',
                  title: 'npm test',
                  tool_name: 'run_command',
                  status: 'ok',
                  duration_ms: 1450,
                  input_preview: 'npm test',
                  output_preview: 'Resumo truncado...',
                  output_truncated: true,
                  error: null,
                },
                {
                  id: 12,
                  event_type: 'watchdog.alert',
                  kind: 'alert',
                  created_at: '2026-12-30T10:01:30Z',
                  title: 'Alerta',
                  tool_name: null,
                  status: 'warn',
                  duration_ms: null,
                  input_preview: null,
                  output_preview: 'Watchdog acompanhou execução longa.',
                  output_truncated: false,
                  error: null,
                },
              ],
              has_more: true,
              oldest_id: 10,
              newest_id: 12,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }))
    })

    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:49200', fetchImpl })
    render(
      <AgentMapPopover
        client={client}
        conversationId="conv_insp"
        conversationTitle="Inspeção Live"
      />,
    )

    await user.click(screen.getByTestId('agent-map-trigger'))
    // Transcript is NOT fetched before clicking a subagent
    expect(transcriptRequests).toHaveLength(0)

    await user.click(await screen.findByTestId('agent-map-node-sub_live'))
    expect(await screen.findByTestId('subagent-inspector-modal')).toBeInTheDocument()

    // Initial paginated load with limit=60
    await waitFor(() => {
      expect(transcriptRequests.some((u) => u.includes('limit=60') && !u.includes('before_id') && !u.includes('after_id'))).toBe(true)
    })
    expect(screen.getByTestId('inspector-entry-10')).toBeInTheDocument()
    expect(screen.getByTestId('inspector-entry-11')).toBeInTheDocument()
    expect(screen.getByTestId('inspector-entry-12')).toHaveTextContent('Watchdog acompanhou execução longa.')

    // Thought starts collapsed and expands on click
    expect(screen.queryByText('Analisando cobertura de testes')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /Pensamento/i }))
    expect(screen.getByText('Analisando cobertura de testes')).toBeInTheDocument()

    // Load older steps via before_id=10
    await user.click(screen.getByTestId('inspector-load-older'))
    expect(await screen.findByTestId('inspector-entry-5')).toBeInTheDocument()
    expect(transcriptRequests.some((u) => u.includes('before_id=10'))).toBe(true)

    // Fetch full output for truncated tool entry via event_id=11
    await user.click(screen.getByTestId('inspector-full-output-11'))
    await waitFor(() => {
      expect(screen.getByTestId('inspector-tool-output-11')).toHaveTextContent(
        'SAIDA COMPLETA SEM TRUNCAMENTO: 42 passed',
      )
    })
    expect(transcriptRequests.some((u) => u.includes('event_id=11'))).toBe(true)

    // Trigger manual refresh / incremental pull with after_id=12 -> transitions to completed & shows final result
    await user.click(screen.getByTestId('inspector-refresh'))
    expect(await screen.findByTestId('inspector-entry-13')).toHaveTextContent(
      'Passo incremental final concluído.',
    )
    expect(transcriptRequests.some((u) => u.includes('after_id=12'))).toBe(true)
    expect(incrementalTick).toBe(1)
    expect(await screen.findByTestId('agent-map-result-body')).toHaveTextContent(
      'Entrega validada com sucesso.',
    )

    // Escape returns to tree with defaultPrevented=true (never leaks to chat)
    const escBack = new KeyboardEvent('keydown', { key: 'Escape', cancelable: true, bubbles: true })
    fireEvent(document, escBack)
    expect(escBack.defaultPrevented).toBe(true)
    expect(await screen.findByTestId('agent-map-horizontal-tree')).toBeInTheDocument()

    // Second Escape closes popover with defaultPrevented=true
    const escClose = new KeyboardEvent('keydown', { key: 'Escape', cancelable: true, bubbles: true })
    fireEvent(document, escClose)
    expect(escClose.defaultPrevented).toBe(true)
    expect(screen.queryByTestId('agent-map-popover')).not.toBeInTheDocument()
  })

  it('polls SubagentInspectorModal incrementally every 2.5s while active and stops when closed', async () => {
    vi.useFakeTimers()
    try {
      const afterIds: string[] = []
      const fetchImpl = vi.fn<typeof fetch>((input) => {
        const url = String(input)
        if (url.includes('/agents/sub_poll/transcript')) {
          const parsed = new URL(url)
          const afterId = parsed.searchParams.get('after_id')
          if (afterId) {
            afterIds.push(afterId)
            return Promise.resolve(
              new Response(
                JSON.stringify({
                  conversation_id: 'conv_poll',
                  agent_id: 'sub_poll',
                  name: 'Poll-Agent',
                  state: 'running',
                  health: 'healthy',
                  entries: [
                    {
                      id: Number(afterId) + 1,
                      event_type: 'agent.message',
                      kind: 'text',
                      created_at: '2026-12-30T10:05:00Z',
                      title: 'Update',
                      tool_name: null,
                      status: 'ok',
                      duration_ms: null,
                      input_preview: null,
                      output_preview: `Novo evento ${Number(afterId) + 1}`,
                      output_truncated: false,
                      error: null,
                    },
                  ],
                  has_more: false,
                  oldest_id: Number(afterId) + 1,
                  newest_id: Number(afterId) + 1,
                }),
                { status: 200, headers: { 'Content-Type': 'application/json' } },
              ),
            )
          }
          return Promise.resolve(
            new Response(
              JSON.stringify({
                conversation_id: 'conv_poll',
                agent_id: 'sub_poll',
                name: 'Poll-Agent',
                state: 'running',
                health: 'healthy',
                entries: [
                  {
                    id: 20,
                    event_type: 'agent.message',
                    kind: 'text',
                    created_at: '2026-12-30T10:04:00Z',
                    title: 'Init',
                    tool_name: null,
                    status: 'ok',
                    duration_ms: null,
                    input_preview: null,
                    output_preview: 'Evento inicial 20',
                    output_truncated: false,
                    error: null,
                  },
                ],
                has_more: false,
                oldest_id: 20,
                newest_id: 20,
              }),
              { status: 200, headers: { 'Content-Type': 'application/json' } },
            ),
          )
        }
        return Promise.resolve(
          new Response(JSON.stringify({ conversation_id: 'conv_poll', runs: [], processes: [] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      })

      const client = new ApiClient({ baseUrl: 'http://127.0.0.1:49200', fetchImpl })
      render(
        <AgentMapPopover
          client={client}
          conversationId="conv_poll"
          externalOpenAgentId="sub_poll"
        />,
      )

      // Flush initial transcript fetch
      await vi.advanceTimersByTimeAsync(50)
      expect(screen.getByTestId('inspector-entry-20')).toBeInTheDocument()

      // 1st incremental poll at 2.5s passes after_id=20 -> gets id 21
      await vi.advanceTimersByTimeAsync(2500)
      expect(afterIds).toEqual(['20'])
      expect(screen.getByTestId('inspector-entry-21')).toBeInTheDocument()

      // 2nd incremental poll at +2.5s passes after_id=21 -> gets id 22
      await vi.advanceTimersByTimeAsync(2500)
      expect(afterIds).toEqual(['20', '21'])
      expect(screen.getByTestId('inspector-entry-22')).toBeInTheDocument()

      // Close inspector directly via × button -> stops polling immediately
      fireEvent.click(screen.getByTestId('inspector-close'))
      expect(screen.queryByTestId('agent-map-popover')).not.toBeInTheDocument()

      await vi.advanceTimersByTimeAsync(7500)
      expect(afterIds).toEqual(['20', '21'])
    } finally {
      vi.useRealTimers()
    }
  })

  it('opens directly into inspector via externalOpenAgentId and invokes check-health action', async () => {
    const user = userEvent.setup()
    const onExternalOpenHandled = vi.fn()
    let healthCheckCalls = 0

    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = String(input)
      const method = init?.method ?? 'GET'
      if (url.endsWith('/subagents/check-health') && method === 'POST') {
        healthCheckCalls += 1
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: 'conv_ext',
              checked: 2,
              stalled: ['sub_ext'],
              dead: [],
              alerts_triggered: 1,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      if (url.includes('/agents/sub_ext/transcript')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: 'conv_ext',
              agent_id: 'sub_ext',
              name: 'Agente-Externo',
              state: 'running',
              health: 'stalled',
              idle_seconds: 180,
              prompt: 'Tarefa aberta externamente',
              entries: [],
              has_more: false,
              oldest_id: null,
              newest_id: null,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      return Promise.resolve(
        new Response(JSON.stringify({ conversation_id: 'conv_ext', runs: [], processes: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    })

    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:49200', fetchImpl })
    render(
      <AgentMapPopover
        client={client}
        conversationId="conv_ext"
        externalOpenAgentId="sub_ext"
        onExternalOpenHandled={onExternalOpenHandled}
      />,
    )

    expect(await screen.findByTestId('subagent-inspector-modal')).toBeInTheDocument()
    await waitFor(() => {
      expect(onExternalOpenHandled).toHaveBeenCalledTimes(1)
      expect(screen.getByTestId('inspector-agent-name')).toHaveTextContent('Agente-Externo')
      expect(screen.getByTestId('inspector-health-badge')).toHaveTextContent('Sem atividade há 3m')
    })

    // Return to tree and click "Verificar saúde"
    await user.click(screen.getByTestId('agent-map-back'))
    await user.click(await screen.findByTestId('agent-map-check-health'))
    await waitFor(() => {
      expect(healthCheckCalls).toBe(1)
      expect(screen.getByTestId('agent-map-health-feedback')).toHaveTextContent('1 sem atividade')
    })
  })

  it('coalesces adjacent text and thought streaming chunks across incremental polls without regressing newest_id', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      const afterIds: string[] = []
      const fetchImpl = vi.fn<typeof fetch>((input) => {
        const url = String(input)
        if (url.includes('/agents/sub_stream/transcript')) {
          const parsed = new URL(url)
          const afterId = parsed.searchParams.get('after_id')

          if (afterId === '31') {
            afterIds.push(afterId)
            return Promise.resolve(
              new Response(
                JSON.stringify({
                  conversation_id: 'conv_stream',
                  agent_id: 'sub_stream',
                  name: 'Stream-Agent',
                  state: 'running',
                  health: 'healthy',
                  entries: [
                    {
                      id: 32,
                      event_type: 'assistant.delta',
                      kind: 'text',
                      created_at: '2026-12-30T10:10:02Z',
                      title: 'Resposta',
                      tool_name: null,
                      status: 'ok',
                      duration_ms: null,
                      input_preview: null,
                      output_preview: 'mundo ',
                      output_truncated: false,
                      error: null,
                    },
                    {
                      id: 33,
                      event_type: 'assistant.delta',
                      kind: 'text',
                      created_at: '2026-12-30T10:10:03Z',
                      title: 'Resposta',
                      tool_name: null,
                      status: 'ok',
                      duration_ms: null,
                      input_preview: null,
                      output_preview: 'em streaming!',
                      output_truncated: false,
                      error: null,
                    },
                  ],
                  has_more: false,
                  oldest_id: 32,
                  newest_id: 33,
                }),
                { status: 200, headers: { 'Content-Type': 'application/json' } },
              ),
            )
          }

          if (afterId === '33') {
            afterIds.push(afterId)
            return Promise.resolve(
              new Response(
                JSON.stringify({
                  conversation_id: 'conv_stream',
                  agent_id: 'sub_stream',
                  name: 'Stream-Agent',
                  state: 'running',
                  health: 'healthy',
                  entries: [
                    {
                      id: 34,
                      event_type: 'tool.finished',
                      kind: 'tool',
                      created_at: '2026-12-30T10:10:05Z',
                      title: 'npm test',
                      tool_name: 'run_command',
                      status: 'ok',
                      duration_ms: 120,
                      input_preview: 'npm test',
                      output_preview: 'ok',
                      output_truncated: false,
                      error: null,
                    },
                    {
                      id: 35,
                      event_type: 'assistant.delta',
                      kind: 'text',
                      created_at: '2026-12-30T10:10:06Z',
                      title: 'Resposta',
                      tool_name: null,
                      status: 'ok',
                      duration_ms: null,
                      input_preview: null,
                      output_preview: 'Depois da ferramenta.',
                      output_truncated: false,
                      error: null,
                    },
                    {
                      id: 36,
                      event_type: 'agent.thought_delta',
                      kind: 'thought',
                      created_at: '2026-12-30T10:10:07Z',
                      title: 'Pensamento',
                      tool_name: null,
                      status: null,
                      duration_ms: null,
                      input_preview: null,
                      output_preview: 'Checando ',
                      output_truncated: false,
                      error: null,
                    },
                    {
                      id: 37,
                      event_type: 'agent.thought_delta',
                      kind: 'thought',
                      created_at: '2026-12-30T10:10:08Z',
                      title: 'Pensamento',
                      tool_name: null,
                      status: null,
                      duration_ms: null,
                      input_preview: null,
                      output_preview: 'resultado final.',
                      output_truncated: false,
                      error: null,
                    },
                  ],
                  has_more: false,
                  oldest_id: 34,
                  newest_id: 37,
                }),
                { status: 200, headers: { 'Content-Type': 'application/json' } },
              ),
            )
          }

          if (afterId === '37') {
            afterIds.push(afterId)
            return Promise.resolve(
              new Response(
                JSON.stringify({
                  conversation_id: 'conv_stream',
                  agent_id: 'sub_stream',
                  name: 'Stream-Agent',
                  state: 'running',
                  health: 'healthy',
                  entries: [
                    {
                      id: 38,
                      event_type: 'agent.thought_delta',
                      kind: 'thought',
                      created_at: '2026-12-30T10:10:10Z',
                      title: 'Pensamento',
                      tool_name: null,
                      status: null,
                      duration_ms: null,
                      input_preview: null,
                      output_preview: ' Tudo certo.',
                      output_truncated: false,
                      error: null,
                    },
                  ],
                  has_more: false,
                  oldest_id: 38,
                  newest_id: 38,
                }),
                { status: 200, headers: { 'Content-Type': 'application/json' } },
              ),
            )
          }

          // Initial transcript page
          return Promise.resolve(
            new Response(
              JSON.stringify({
                conversation_id: 'conv_stream',
                agent_id: 'sub_stream',
                name: 'Stream-Agent',
                state: 'running',
                health: 'healthy',
                entries: [
                  {
                    id: 30,
                    event_type: 'agent.thought_delta',
                    kind: 'thought',
                    created_at: '2026-12-30T10:10:00Z',
                    title: 'Pensamento',
                    tool_name: null,
                    status: null,
                    duration_ms: null,
                    input_preview: null,
                    output_preview: 'Pensamento inicial.',
                    output_truncated: false,
                    error: null,
                  },
                  {
                    id: 31,
                    event_type: 'assistant.delta',
                    kind: 'text',
                    created_at: '2026-12-30T10:10:01Z',
                    title: 'Resposta',
                    tool_name: null,
                    status: 'ok',
                    duration_ms: null,
                    input_preview: null,
                    output_preview: 'Olá ',
                    output_truncated: false,
                    error: null,
                  },
                ],
                has_more: false,
                oldest_id: 30,
                newest_id: 31,
              }),
              { status: 200, headers: { 'Content-Type': 'application/json' } },
            ),
          )
        }
        return Promise.resolve(
          new Response(JSON.stringify({ conversation_id: 'conv_stream', runs: [], processes: [] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      })

      const client = new ApiClient({ baseUrl: 'http://127.0.0.1:49200', fetchImpl })
      render(
        <AgentMapPopover
          client={client}
          conversationId="conv_stream"
          externalOpenAgentId="sub_stream"
        />,
      )

      // Initial load: 1 thought (30) + 1 text (31)
      expect(await screen.findByTestId('inspector-entry-30')).toBeInTheDocument()
      expect(screen.getByTestId('inspector-entry-31')).toHaveTextContent('Olá')

      // 1st incremental poll (after_id=31): chunks 32 + 33 coalesce into card 31 -> single card with id 33
      await vi.advanceTimersByTimeAsync(2500)
      await waitFor(() => {
        expect(afterIds).toEqual(['31'])
        expect(screen.getByTestId('inspector-entry-33')).toHaveTextContent('Olá mundo em streaming!')
      })
      expect(screen.queryByTestId('inspector-entry-31')).not.toBeInTheDocument()
      expect(screen.queryByTestId('inspector-entry-32')).not.toBeInTheDocument()
      expect(document.querySelectorAll('.subagent-inspector__text-card')).toHaveLength(1)

      // 2nd incremental poll (after_id=33 confirms newest_id did not regress):
      // tool 34 separates text 33 from text 35; adjacent thoughts 36 + 37 coalesce into single card 37
      await vi.advanceTimersByTimeAsync(2500)
      await waitFor(() => {
        expect(afterIds).toEqual(['31', '33'])
        expect(screen.getByTestId('inspector-entry-35')).toHaveTextContent('Depois da ferramenta.')
      })
      expect(screen.getByTestId('inspector-entry-33')).toHaveTextContent('Olá mundo em streaming!')
      expect(screen.getByTestId('inspector-entry-34')).toBeInTheDocument()
      expect(document.querySelectorAll('.subagent-inspector__text-card')).toHaveLength(2)
      expect(screen.queryByTestId('inspector-entry-36')).not.toBeInTheDocument()
      const mergedThought37 = screen.getByTestId('inspector-entry-37')
      const thoughtToggle37 = mergedThought37.querySelector('button')
      expect(thoughtToggle37).not.toBeNull()
      fireEvent.click(thoughtToggle37!)
      expect(mergedThought37).toHaveTextContent('Checando resultado final.')

      // 3rd incremental poll (after_id=37): chunk 38 coalesces into thought 37 -> id 38, stays expanded
      await vi.advanceTimersByTimeAsync(2500)
      await waitFor(() => {
        expect(afterIds).toEqual(['31', '33', '37'])
        expect(screen.getByTestId('inspector-entry-38')).toHaveTextContent(
          'Checando resultado final. Tudo certo.',
        )
      })
      expect(screen.queryByTestId('inspector-entry-37')).not.toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('caps popover maxHeight to the free space below .canvas-stage/.chat__body when the button is near the top and updates via ResizeObserver', async () => {
    const user = userEvent.setup()
    const { fetchImpl } = makeAgentMapFetch()
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:49200', fetchImpl })

    const makeRect = (top: number, height: number, left = 100, width = 760): DOMRect =>
      ({
        top,
        bottom: top + height,
        left,
        right: left + width,
        width,
        height,
        x: left,
        y: top,
        toJSON: () => ({}),
      }) as DOMRect

    type RoCallback = ConstructorParameters<typeof ResizeObserver>[0]
    const resizeCallbacks: RoCallback[] = []
    const observedTargets: Element[] = []
    const disconnectSpy = vi.fn()
    const originalResizeObserver = globalThis.ResizeObserver

    class MockResizeObserver implements ResizeObserver {
      constructor(cb: RoCallback) {
        resizeCallbacks.push(cb)
      }
      observe(target: Element) {
        observedTargets.push(target)
      }
      unobserve() {}
      disconnect() {
        disconnectSpy()
      }
    }

    globalThis.ResizeObserver = MockResizeObserver

    try {
      const { container } = render(
        <div className="workspace-shell__canvas">
          <header className="canvas-header" />
          <div className="canvas-pinned-bar" />
          <div className="canvas-stage" data-testid="test-canvas-stage">
            <main className="chat">
              <div className="chat__body" data-testid="test-chat-body" />
              <footer className="chat__foot">
                <form className="composer" data-testid="test-composer">
                  <AgentMapPopover
                    client={client}
                    conversationId="conv_1"
                    conversationTitle="Freela Editora"
                    mainModelId="gemini-4-neon-xhigh"
                  />
                </form>
              </footer>
            </main>
          </div>
        </div>,
      )

      const stageEl = screen.getByTestId('test-canvas-stage')
      const bodyEl = screen.getByTestId('test-chat-body')
      const composerEl = screen.getByTestId('test-composer')
      const anchorEl = container.querySelector('.agent-map-anchor') as HTMLElement

      // Top boundary at 90px (header 52px + pinned tabs 38px); button pushed up to 320px.
      // Free space = 320 - 10 (gap) - 90 (top boundary) - 8 (clearance) = 212px.
      let buttonTop = 320
      vi.spyOn(stageEl, 'getBoundingClientRect').mockImplementation(() => makeRect(90, 610, 0, 1200))
      vi.spyOn(bodyEl, 'getBoundingClientRect').mockImplementation(() => makeRect(90, 210, 0, 1200))
      vi.spyOn(composerEl, 'getBoundingClientRect').mockImplementation(() => makeRect(300, 400, 100, 760))
      vi.spyOn(anchorEl, 'getBoundingClientRect').mockImplementation(() => makeRect(buttonTop, 28, 220, 96))

      await user.click(screen.getByTestId('agent-map-trigger'))
      const popover = await screen.findByTestId('agent-map-popover')
      expect(popover.style.maxHeight).toBe('212px')
      expect(observedTargets).toContain(composerEl)

      // Composer grows further (e.g. pasted screenshot) -> button moves up to 240px:
      // available = 240 - 10 - 90 - 8 = 132px -> clamped to usable minimum 160px.
      buttonTop = 240
      for (const cb of resizeCallbacks) cb([], {} as ResizeObserver)
      expect(popover.style.maxHeight).toBe('160px')

      // Tall viewport with plenty of room -> capped at 680px ceiling.
      buttonTop = 920
      for (const cb of resizeCallbacks) cb([], {} as ResizeObserver)
      expect(popover.style.maxHeight).toBe('680px')

      // Closing the popover disconnects the ResizeObserver.
      await user.click(screen.getByRole('button', { name: 'Fechar mapa de agentes' }))
      expect(disconnectSpy).toHaveBeenCalledTimes(1)
    } finally {
      globalThis.ResizeObserver = originalResizeObserver
    }
  })

  it('prefers task title over agent role (run.description -> latest agent.message_sent label -> latest message -> role) and hides redundant type badges', async () => {
    const user = userEvent.setup()
    const rawSha256 = 'a1b2c3d4e5f60718293a4b5c6d7e8f90123456789abcdef0123456789abcdef0'
    const roleCopy = 'Executor de trabalho pesado no Antigravity (Gemini 4 Neon XHigh)'
    const auditorRoleCopy = 'Revisor somente leitura focado em regressões e segurança'

    const fetchImpl = vi.fn<typeof fetch>((input) => {
      const url = String(input)
      if (url.endsWith('/overview')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: 'conv_task_title',
              title: 'Auditoria do Mapa',
              state: 'running',
              provider: 'google-antigravity',
              model_id: 'gemini-4-neon-xhigh',
              token_usage: { input_tokens: 500, output_tokens: 200, total_tokens: 700 },
              agents: [
                {
                  agent_id: 'main',
                  name: 'Main',
                  role: 'main',
                  parent_agent_id: null,
                  provider: 'google-antigravity',
                  model_id: 'gemini-4-neon-xhigh',
                  state: 'running',
                  token_usage: { input_tokens: 500, output_tokens: 200, total_tokens: 700 },
                },
                {
                  agent_id: 'sub_desc',
                  name: 'executor-antigravity',
                  role: roleCopy,
                  parent_agent_id: 'main',
                  provider: 'google-antigravity',
                  model_id: 'gemini-4-neon-xhigh',
                  state: 'running',
                  token_usage: { input_tokens: 100, output_tokens: 50, total_tokens: 150 },
                },
                {
                  agent_id: 'sub_label',
                  name: 'executor-antigravity-2',
                  role: roleCopy,
                  parent_agent_id: 'main',
                  provider: 'google-antigravity',
                  model_id: 'gemini-4-neon-xhigh',
                  state: 'running',
                  token_usage: { input_tokens: 100, output_tokens: 50, total_tokens: 150 },
                },
                {
                  agent_id: 'sub_msg',
                  name: 'executor-antigravity-3',
                  role: roleCopy,
                  parent_agent_id: 'main',
                  provider: 'google-antigravity',
                  model_id: 'gemini-4-neon-xhigh',
                  state: 'running',
                  token_usage: { input_tokens: 100, output_tokens: 50, total_tokens: 150 },
                },
                {
                  agent_id: 'sub_role_only',
                  name: 'Auditor',
                  role: auditorRoleCopy,
                  parent_agent_id: 'main',
                  provider: 'google-antigravity',
                  model_id: 'gemini-4-neon-xhigh',
                  state: 'running',
                  token_usage: { input_tokens: 100, output_tokens: 50, total_tokens: 150 },
                },
              ],
              tools: [],
              messages: [
                {
                  event_id: 'm_label',
                  from_agent_id: 'main',
                  to_agent_id: 'sub_label',
                  preview: 'REGRAS: PROIBIDO chamar subagentes — mensagem longa crua',
                  occurred_at: '2026-12-30T10:00:00Z',
                },
                {
                  event_id: 'm_msg',
                  from_agent_id: 'main',
                  to_agent_id: 'sub_msg',
                  preview: 'Validar contratos de tema na pasta frontend',
                  occurred_at: '2026-12-30T10:00:05Z',
                },
              ],
              errors: [],
              turns: [{ turn_id: 't_now', state: 'running', created_at: '2026-12-30T10:00:00Z' }],
              activity_count: 6,
              duration_seconds: 30,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }

      if (url.endsWith('/agent-runs')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: 'conv_task_title',
              runs: [
                {
                  agent_id: 'sub_desc',
                  turn_id: 't_now',
                  parent_agent_id: 'main',
                  name: 'executor-antigravity',
                  subagent_type: 'executor-antigravity',
                  state: 'running',
                  health: 'healthy',
                  description: 'Corrigir os 7 bloqueadores da auditoria no backend',
                  task_digest: rawSha256,
                  tool_calls: 3,
                  created_at: '2026-12-30T10:00:00Z',
                },
                {
                  agent_id: 'sub_label',
                  turn_id: 't_now',
                  parent_agent_id: 'main',
                  name: 'executor-antigravity-2',
                  subagent_type: 'executor-antigravity',
                  state: 'running',
                  health: 'healthy',
                  description: null,
                  task_digest: rawSha256,
                  tool_calls: 2,
                  created_at: '2026-12-30T10:00:01Z',
                },
                {
                  agent_id: 'sub_msg',
                  turn_id: 't_now',
                  parent_agent_id: 'main',
                  name: 'executor-antigravity-3',
                  subagent_type: 'executor-antigravity',
                  state: 'running',
                  health: 'healthy',
                  description: null,
                  task_digest: rawSha256,
                  tool_calls: 1,
                  created_at: '2026-12-30T10:00:02Z',
                },
                {
                  agent_id: 'sub_role_only',
                  turn_id: 't_now',
                  parent_agent_id: 'main',
                  name: 'Auditor',
                  subagent_type: 'revisor-antigravity',
                  state: 'running',
                  health: 'healthy',
                  description: null,
                  task_digest: rawSha256,
                  tool_calls: 1,
                  created_at: '2026-12-30T10:00:03Z',
                },
              ],
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }

      if (url.endsWith('/background-tasks')) {
        return Promise.resolve(
          new Response(JSON.stringify({ conversation_id: 'conv_task_title', processes: [] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }

      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }))
    })

    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:49200', fetchImpl })
    render(
      <AgentMapPopover
        client={client}
        conversationId="conv_task_title"
        conversationTitle="Auditoria do Mapa"
        running
        liveEvents={[
          {
            eventId: 'ev_sent_old',
            cursor: '1',
            type: 'agent.message_sent',
            kind: 'agent',
            state: 'waiting_agent',
            agentId: 'main',
            summary: 'Enviou uma tarefa para executor-antigravity-2',
            payload: {
              to_agent_id: 'sub_label',
              label: 'Tarefa anterior substituída',
              preview: 'Instrução antiga',
            },
            occurredAt: '2026-12-30T10:00:01Z',
          },
          {
            eventId: 'ev_sent_latest',
            cursor: '2',
            type: 'agent.message_sent',
            kind: 'agent',
            state: 'waiting_agent',
            agentId: 'main',
            summary: 'Enviou uma tarefa para executor-antigravity-2',
            payload: {
              to_agent_id: 'sub_label',
              label: 'Ajustar altura do mapa de agentes',
              preview: 'REGRAS: PROIBIDO chamar subagentes — instrução atual',
            },
            occurredAt: '2026-12-30T10:00:04Z',
          },
        ]}
      />,
    )

    await user.click(screen.getByTestId('agent-map-trigger'))

    // Wait until both /agent-runs and /overview have settled into the cards
    const descCard = await screen.findByTestId('agent-map-node-sub_desc')
    const labelCard = await screen.findByTestId('agent-map-node-sub_label')
    const msgCard = await screen.findByTestId('agent-map-node-sub_msg')
    const roleOnlyCard = await screen.findByTestId('agent-map-node-sub_role_only')

    await waitFor(() => {
      expect(msgCard).toHaveTextContent('Validar contratos de tema na pasta frontend')
      expect(roleOnlyCard).toHaveTextContent(auditorRoleCopy)
    })

    // 1. run.description beats overview role; identical name/type hides the type pill
    expect(descCard).toHaveTextContent('Corrigir os 7 bloqueadores da auditoria no backend')
    expect(descCard).not.toHaveTextContent(roleCopy)
    expect(descCard.querySelector('.agent-map-badge')).toBeNull()

    // 2. latest agent.message_sent payload.label beats message preview, older label, and role; "<type>-2" hides pill
    expect(labelCard).toHaveTextContent('Ajustar altura do mapa de agentes')
    expect(labelCard).not.toHaveTextContent('Tarefa anterior substituída')
    expect(labelCard).not.toHaveTextContent('REGRAS: PROIBIDO')
    expect(labelCard).not.toHaveTextContent(roleCopy)
    expect(labelCard.querySelector('.agent-map-badge')).toBeNull()

    // 3. start of latest inbound message beats role when neither description nor label exists; "<type>-3" hides pill
    expect(msgCard).toHaveTextContent('Validar contratos de tema na pasta frontend')
    expect(msgCard).not.toHaveTextContent(roleCopy)
    expect(msgCard.querySelector('.agent-map-badge')).toBeNull()

    // 4. role is shown only when nothing else exists; distinct name keeps the type pill visible
    expect(roleOnlyCard).toHaveTextContent(auditorRoleCopy)
    expect(roleOnlyCard.querySelector('.agent-map-badge')).toHaveTextContent('revisor-antigravity')
  })
})
