import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { GoalBanner } from '../GoalBanner'

function goal(over: Record<string, unknown> = {}) {
  return {
    run_id: 'run-goal',
    state: 'running',
    stop_reason: null,
    objective: 'Migrar o módulo de pagamentos para o novo SDK',
    max_tokens: 300000,
    used_tokens: 112000,
    window_used_tokens: 112000,
    remaining_tokens: 188000,
    turns: 3,
    window_turns: 3,
    last_update: null,
    next_attempt: null,
    idle_nudges: 0,
    resumable: false,
    started_at: '2026-11-23T10:00:00Z',
    finished_at: null,
    ...over,
  }
}

function harness(initial: Record<string, unknown> | null, after: Record<string, unknown> | null = initial) {
  let current = initial
  const calls: string[] = []
  const bodies: unknown[] = []
  const fetchImpl = vi.fn(async (url: Parameters<typeof fetch>[0], init?: Parameters<typeof fetch>[1]) => {
    const method = init?.method ?? 'GET'
    const path = String(url).replace('http://localhost', '')
    calls.push(`${method} ${path}`)
    if (init?.body) bodies.push(JSON.parse(String(init.body)))
    if (method !== 'GET') current = after
    return new Response(JSON.stringify({ goal: current }), { status: 200, headers: { 'Content-Type': 'application/json' } })
  })
  const client = new ApiClient({ baseUrl: 'http://localhost', fetchImpl: fetchImpl as unknown as typeof fetch })
  return { client, calls, bodies, fetchImpl }
}

describe('GoalBanner', () => {
  beforeEach(() => window.localStorage.clear())

  it('shows the objective, the tokens used and left, and no evaluator block', async () => {
    const { client } = harness(goal())
    render(<GoalBanner client={client} conversationId="conv-1" refreshKey="a" />)
    expect(await screen.findByTestId('goal-banner')).toHaveAttribute('data-state', 'running')
    expect(screen.getByText(/Migrar o módulo de pagamentos/)).toBeInTheDocument()
    expect(screen.getByTestId('goal-tokens')).toHaveTextContent('112.000 de 300.000 · restam 188.000')
    expect(screen.queryByTestId('goal-evaluator')).not.toBeInTheDocument()
    expect(screen.queryByTestId('goal-reason')).not.toBeInTheDocument()
    expect(screen.getByTestId('goal-banner')).not.toHaveTextContent(/avaliador|avaliação/i)
    expect(screen.getByRole('button', { name: 'Limpar' })).toBeEnabled()
  })

  it('without a ceiling shows only the tokens used, "sem teto", and never "restam"', async () => {
    const { client } = harness(goal({ max_tokens: null, remaining_tokens: null }))
    render(<GoalBanner client={client} conversationId="conv-1" refreshKey="a" />)
    const tokens = await screen.findByTestId('goal-tokens')
    expect(tokens).toHaveTextContent('112.000 usados (sem teto)')
    expect(tokens).not.toHaveTextContent(/restam/)
    expect(screen.getByTestId('goal-banner')).not.toHaveTextContent(/Avaliador/)
  })

  it('shows when the goal tries again by itself (temporary failure and usage limit)', async () => {
    const { client } = harness(goal({ next_attempt: { kind: 'backoff', error_code: 'PROVIDER_UNAVAILABLE', attempt: 3, next_attempt_at: '2026-12-09T15:30:00Z' } }))
    const { unmount } = render(<GoalBanner client={client} conversationId="conv-1" refreshKey="a" />)
    const next = await screen.findByTestId('goal-next-attempt')
    expect(next).toHaveTextContent(/Nova tentativa às \d{2}:\d{2} \(falha temporária PROVIDER_UNAVAILABLE, tentativa 3\)/)
    unmount()

    const quota = harness(goal({ next_attempt: { kind: 'quota', error_code: 'QUOTA_EXCEEDED', attempt: 1, next_attempt_at: '2026-12-09T18:05:00Z' } }))
    render(<GoalBanner client={quota.client} conversationId="conv-1" refreshKey="a" />)
    expect(await screen.findByTestId('goal-next-attempt')).toHaveTextContent(/Limite de uso; nova tentativa às \d{2}:\d{2}/)
  })

  it('tolerates a malformed next_attempt and last_update', async () => {
    const { client } = harness(goal({ next_attempt: { kind: 'backoff' }, last_update: { status: 'maybe', checklist: 'x' } }))
    render(<GoalBanner client={client} conversationId="conv-1" refreshKey="a" />)
    await screen.findByTestId('goal-banner')
    expect(screen.queryByTestId('goal-next-attempt')).not.toBeInTheDocument()
    expect(screen.queryByTestId('goal-update')).not.toBeInTheDocument()
  })

  it('shows the last UpdateGoal, the blocker it reported and the idle nudges as facts', async () => {
    const { client } = harness(goal({
      state: 'interrupted', stop_reason: 'blocked', resumable: true,
      last_update: { status: 'blocked', summary: 'Falta a chave do provedor', blocker: 'OPENAI_API_KEY ausente', checklist: [], accepted: true },
      idle_nudges: 2,
    }))
    render(<GoalBanner client={client} conversationId="conv-1" refreshKey="a" />)
    const update = await screen.findByTestId('goal-update')
    expect(update).toHaveTextContent('Bloqueio informado pelo agente')
    expect(update).toHaveTextContent('OPENAI_API_KEY ausente')
    expect(screen.getByTestId('goal-nudges')).toHaveTextContent('2 cutucadas')
    expect(screen.getByText(/Parou porque: o agente informou um bloqueio/)).toBeInTheDocument()
    expect(screen.queryByTestId('goal-checklist')).not.toBeInTheDocument()
  })

  it('writes a pt-BR reason for the stop reasons that have no evaluator behind them', async () => {
    for (const [reason, text] of [
      ['unrecoverable', /erro sem solução automática/],
      ['retry_exhausted', /as 8 tentativas seguidas falharam/],
      ['waiting_user', /esperando a sua resposta/],
      ['turn_failed', /o turno falhou/],
    ] as const) {
      const { client } = harness(goal({ state: 'failed', stop_reason: reason, resumable: true }))
      const { unmount } = render(<GoalBanner client={client} conversationId="conv-1" refreshKey={reason} />)
      expect(await screen.findByText(text)).toBeInTheDocument()
      unmount()
    }
  })

  it('clears the objective and disappears', async () => {
    const user = userEvent.setup()
    const { client, calls, bodies } = harness(goal(), goal({ state: 'cancelled', stop_reason: 'cleared' }))
    render(<GoalBanner client={client} conversationId="conv-1" refreshKey="a" />)
    await user.click(await screen.findByRole('button', { name: 'Limpar' }))
    await waitFor(() => expect(screen.queryByTestId('goal-banner')).not.toBeInTheDocument())
    expect(calls).toContain('POST /v1/conversations/conv-1/goal/clear')
    expect(bodies[0]).toEqual({ cancel_turn: false })
  })

  it('"Limpar e parar o turno" also cancels the turn in progress', async () => {
    const user = userEvent.setup()
    const { client, bodies } = harness(goal(), null)
    render(<GoalBanner client={client} conversationId="conv-1" refreshKey="a" />)
    await user.click(await screen.findByRole('button', { name: 'Limpar e parar o turno' }))
    await waitFor(() => expect(screen.queryByTestId('goal-banner')).not.toBeInTheDocument())
    expect(bodies[0]).toEqual({ cancel_turn: true })
  })

  it('offers "Retomar" with a new cap when the objective stopped on its token ceiling', async () => {
    const user = userEvent.setup()
    const stopped = goal({ state: 'budget_exceeded', stop_reason: 'budget', resumable: true, remaining_tokens: 0, window_used_tokens: 300000 })
    const { client, calls, bodies } = harness(stopped, goal())
    render(<GoalBanner client={client} conversationId="conv-1" refreshKey="a" />)
    expect(await screen.findByTestId('goal-banner')).toHaveAttribute('data-state', 'budget_exceeded')
    expect(screen.getByText(/o orçamento acabou/)).toBeInTheDocument()
    const cap = screen.getByLabelText('Novo teto de tokens')
    // One change event, not key by key: under a loaded full suite the per-key typing raced the cap prefill.
    fireEvent.change(cap, { target: { value: '600000' } })
    expect(cap).toHaveValue(600000)
    await user.click(screen.getByRole('button', { name: 'Retomar' }))
    await waitFor(() => expect(calls).toContain('POST /v1/conversations/conv-1/goal/resume'), { timeout: 5000 })
    expect(bodies[0]).toEqual({ max_tokens: 600000 })
    await waitFor(() => expect(screen.getByTestId('goal-banner')).toHaveAttribute('data-state', 'running'), { timeout: 5000 })
  })

  it('does not offer "Retomar" for an objective that cannot be resumed', async () => {
    const { client } = harness(goal({ state: 'failed', stop_reason: 'max_turns', resumable: false }))
    render(<GoalBanner client={client} conversationId="conv-1" refreshKey="a" />)
    await screen.findByTestId('goal-banner')
    expect(screen.queryByRole('button', { name: 'Retomar' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Limpar' })).toBeInTheDocument()
  })

  const completed = {
    status: 'complete', summary: 'Todos os testes passam', blocker: null, accepted: true,
    checklist: [
      { requirement: 'Testes de reembolso passam', evidence: 'pytest tests/refund: 14 passed' },
      { requirement: 'SDK antigo removido', evidence: 'grep não encontra mais "legacy_sdk"' },
    ],
  }

  it('when the agent proved it is done, shows "Objetivo cumprido" with each requirement and its evidence', async () => {
    const user = userEvent.setup()
    const { client } = harness(goal({ state: 'succeeded', stop_reason: 'done', last_update: completed }))
    render(<GoalBanner client={client} conversationId="conv-1" refreshKey="a" />)
    const banner = await screen.findByTestId('goal-banner')
    expect(banner).toHaveAttribute('data-state', 'succeeded')
    expect(banner).toHaveTextContent('Objetivo cumprido')
    expect(banner).not.toHaveTextContent(/avaliador/i)
    await user.click(screen.getByRole('button', { name: 'Ver detalhes' }))
    expect(screen.getByTestId('goal-update')).toHaveTextContent('Todos os testes passam')
    const items = within(screen.getByTestId('goal-checklist')).getAllByRole('listitem')
    expect(items).toHaveLength(2)
    expect(items[0]).toHaveTextContent('Testes de reembolso passam')
    expect(items[0]).toHaveTextContent('pytest tests/refund: 14 passed')
    expect(items[1]).toHaveTextContent('SDK antigo removido')
  })

  it('"Continuar mesmo assim" starts the objective again with the same ceiling', async () => {
    const user = userEvent.setup()
    const { client, calls, bodies } = harness(goal({ state: 'succeeded', stop_reason: 'done', last_update: completed }), goal())
    render(<GoalBanner client={client} conversationId="conv-1" refreshKey="a" />)
    await user.click(await screen.findByRole('button', { name: 'Continuar mesmo assim' }))
    await waitFor(() => expect(calls).toContain('POST /v1/conversations/conv-1/goal'))
    expect(bodies[0]).toEqual({ objective: 'Migrar o módulo de pagamentos para o novo SDK', max_tokens: 300000 })
  })

  it('"Continuar mesmo assim" on a goal without a ceiling sends no ceiling', async () => {
    const user = userEvent.setup()
    const { client, calls, bodies } = harness(goal({ state: 'succeeded', stop_reason: 'done', max_tokens: null, remaining_tokens: null }), goal())
    render(<GoalBanner client={client} conversationId="conv-1" refreshKey="a" />)
    await user.click(await screen.findByRole('button', { name: 'Continuar mesmo assim' }))
    await waitFor(() => expect(calls).toContain('POST /v1/conversations/conv-1/goal'))
    expect(bodies[0]).toEqual({ objective: 'Migrar o módulo de pagamentos para o novo SDK' })
  })

  it('the new ceiling field has a minimum of 1.000 and no maximum', async () => {
    const stopped = goal({ state: 'budget_exceeded', stop_reason: 'budget', resumable: true, remaining_tokens: 0, window_used_tokens: 300000 })
    const { client } = harness(stopped)
    render(<GoalBanner client={client} conversationId="conv-1" refreshKey="a" />)
    const cap = await screen.findByLabelText('Novo teto de tokens')
    expect(cap).toHaveAttribute('min', '1000')
    expect(cap).not.toHaveAttribute('max')
    fireEvent.change(cap, { target: { value: '60000000' } })
    expect(screen.getByRole('button', { name: 'Retomar' })).toBeEnabled()
    fireEvent.change(cap, { target: { value: '999' } })
    expect(screen.getByRole('button', { name: 'Retomar' })).toBeDisabled()
  })

  it('disappears when the person dismisses a finished objective, and stays gone after a reload', async () => {
    const user = userEvent.setup()
    const { client, fetchImpl } = harness(goal({ state: 'succeeded', stop_reason: 'done' }))
    const { unmount } = render(<GoalBanner client={client} conversationId="conv-1" refreshKey="a" />)
    await user.click(await screen.findByRole('button', { name: 'Dispensar' }))
    expect(screen.queryByTestId('goal-banner')).not.toBeInTheDocument()
    unmount()

    render(<GoalBanner client={client} conversationId="conv-1" refreshKey="b" />)
    await waitFor(() => expect(fetchImpl).toHaveBeenCalledTimes(2))
    expect(screen.queryByTestId('goal-banner')).not.toBeInTheDocument()
  })

  it('a new objective in the same conversation shows up even after the previous one was dismissed', async () => {
    window.localStorage.setItem('orin.goalBanner.dismissed.conv-1', 'run-old')
    const { client } = harness(goal({ state: 'succeeded', stop_reason: 'done' }))
    render(<GoalBanner client={client} conversationId="conv-1" refreshKey="a" />)
    expect(await screen.findByTestId('goal-banner')).toBeInTheDocument()
  })

  it('a finished objective starts folded: one line and its actions, with the long checklist behind "Ver detalhes"', async () => {
    const user = userEvent.setup()
    const { client } = harness(goal({ state: 'succeeded', stop_reason: 'done', last_update: completed }))
    render(<GoalBanner client={client} conversationId="conv-1" refreshKey="a" />)
    const banner = await screen.findByTestId('goal-banner')
    expect(banner).toHaveAttribute('data-open', 'false')
    expect(screen.queryByTestId('goal-checklist')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Dispensar' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Continuar mesmo assim' })).toBeEnabled()
    const toggle = screen.getByRole('button', { name: 'Ver detalhes' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    await user.click(toggle)
    expect(screen.getByTestId('goal-checklist')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Recolher' }))
    expect(screen.queryByTestId('goal-checklist')).not.toBeInTheDocument()
  })

  it('a running objective starts open and can be folded', async () => {
    const user = userEvent.setup()
    const { client } = harness(goal())
    render(<GoalBanner client={client} conversationId="conv-1" refreshKey="a" />)
    expect(await screen.findByTestId('goal-banner')).toHaveAttribute('data-open', 'true')
    await user.click(screen.getByRole('button', { name: 'Recolher' }))
    expect(screen.queryByTestId('goal-tokens')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Limpar' })).toBeEnabled()
  })

  it('renders nothing when there is no objective, and reads again when the refresh key changes', async () => {
    const { client, fetchImpl } = harness(null)
    const { rerender } = render(<GoalBanner client={client} conversationId="conv-1" refreshKey="a" />)
    await waitFor(() => expect(fetchImpl).toHaveBeenCalledTimes(1))
    expect(screen.queryByTestId('goal-banner')).not.toBeInTheDocument()
    rerender(<GoalBanner client={client} conversationId="conv-1" refreshKey="b" />)
    await waitFor(() => expect(fetchImpl).toHaveBeenCalledTimes(2))
  })
})
