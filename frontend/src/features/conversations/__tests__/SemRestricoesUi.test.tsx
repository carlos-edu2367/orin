import { fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createBrowserApiClient } from '../../../api/client'
import { CODE_PERMISSION_MODES, FULL_AUTONOMY_LABEL } from '../../../api/codeMode'
import { createScheduledChat, listScheduledChats, updateScheduledChat } from '../../../api/schedules'
import { SchedulesPage } from '../../schedules/SchedulesPage'
import { AuthorityActionCard, isAuthorityActionEvent } from '../AuthorityActionCard'
import { stateFor } from '../activityTypes'
import type { ConversationActivityEvent } from '../activityTypes'

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function event(overrides: Partial<ConversationActivityEvent>): ConversationActivityEvent {
  return {
    eventId: 'e1',
    type: 'permission.production_action',
    summary: 'Ação de produção executada sem confirmação (Sem restrições): deploy',
    payload: {},
    ...overrides,
  } as ConversationActivityEvent
}

const userSchedule = {
  schedule_id: 'sch-user',
  state: 'ACTIVE',
  message: 'Rodar deploy diário',
  provider: 'anthropic',
  model_id: 'claude',
  source: 'user',
  full_autonomy: true,
  recurrence: 'daily',
  time_of_day: '09:00',
}
const agentSchedule = { ...userSchedule, schedule_id: 'sch-agent', message: 'Agenda do modelo', source: 'cron' }

describe('Fase 2: "Sem restrições" honesto na UI', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('uses one label for the full_autonomy mode', () => {
    expect(FULL_AUTONOMY_LABEL).toBe('Sem restrições')
    const mode = CODE_PERMISSION_MODES.find((item) => item.mode === 'full_autonomy')
    expect(mode?.label).toBe(FULL_AUTONOMY_LABEL)
    expect(mode?.shortLabel).toBe(FULL_AUTONOMY_LABEL)
  })

  it('shows a production action in the activity with its labels only', () => {
    const production = event({ payload: { labels: ['Deploy de Edge Function do Supabase', 'git push'] } })
    expect(isAuthorityActionEvent(production)).toBe(true)
    expect(stateFor(production.type)).toBe('completed')
    expect(stateFor('permission.authority_action')).toBe('completed')
    render(<AuthorityActionCard event={production} />)
    const card = screen.getByTestId('production-action-card')
    expect(card).toHaveTextContent('Ação de produção executada')
    expect(card).toHaveTextContent('Sem restrições')
    expect(card).toHaveTextContent('Deploy de Edge Function do Supabase; git push')
  })

  it('shows other authority actions with the event summary when there are no labels', () => {
    const lifted = event({ type: 'permission.authority_action', summary: 'Ferramenta MCP destrutiva executada sem confirmação (Sem restrições): drop_table' })
    expect(isAuthorityActionEvent(lifted)).toBe(true)
    expect(isAuthorityActionEvent(event({ type: 'tool.finished' }))).toBe(false)
    render(<AuthorityActionCard event={lifted} />)
    expect(screen.getByTestId('authority-action-card')).toHaveTextContent('drop_table')
  })

  it('reads full_autonomy only as true and sends it only when set', async () => {
    const calls: Array<{ url: string; method: string; body: Record<string, unknown> }> = []
    vi.stubGlobal(
      'fetch',
      vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
        const url = String(input)
        const method = init?.method ?? 'GET'
        const body = typeof init?.body === 'string' ? (JSON.parse(init.body) as Record<string, unknown>) : {}
        calls.push({ url, method, body })
        if (method === 'GET') return json({ items: [userSchedule, { ...agentSchedule, full_autonomy: 'yes' }] })
        return json({ ...userSchedule, next_fire_at: null }, method === 'POST' ? 201 : 200)
      }),
    )
    const client = createBrowserApiClient()
    const listed = await listScheduledChats(client)
    expect(listed.items.map((item) => item.full_autonomy)).toEqual([true, false])

    const base: Parameters<typeof createScheduledChat>[1] = {
      message: 'oi',
      provider: 'anthropic',
      model_id: 'claude',
      timezone: 'America/Sao_Paulo',
      recurrence: { kind: 'once', fire_at: '2027-01-01T09:00:00Z' },
      project_id: null,
    }
    await createScheduledChat(client, base)
    await createScheduledChat(client, { ...base, full_autonomy: true })
    await updateScheduledChat(client, 'sch-user', { full_autonomy: false })
    const writes = calls.filter((call) => call.method !== 'GET')
    expect(writes[0].body).not.toHaveProperty('full_autonomy')
    expect(writes[1].body.full_autonomy).toBe(true)
    expect(writes[2].body.full_autonomy).toBe(false)
  })

  it('offers "Rodar com autonomia total" for the person and marks only their schedules', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn<typeof fetch>().mockImplementation(async (input) => {
        if (String(input).includes('/v1/schedules') && !String(input).includes('health')) {
          return json({ items: [userSchedule, { ...agentSchedule, full_autonomy: true }] })
        }
        return json({ items: [] })
      }),
    )
    render(
      <MemoryRouter initialEntries={['/schedules']}>
        <SchedulesPage embedded />
      </MemoryRouter>,
    )
    const badges = await screen.findAllByTestId('schedule-full-autonomy-badge')
    expect(badges).toHaveLength(1)

    fireEvent.click(screen.getByRole('button', { name: /Nova ação/ }))
    const section = await screen.findByTestId('schedule-full-autonomy-section')
    expect(within(section).getByText('Rodar com autonomia total')).toBeInTheDocument()
    expect(screen.getByTestId('schedule-full-autonomy-hint')).toHaveTextContent(/as que o agente cria nunca recebem/)
    const checkbox = screen.getByTestId('schedule-full-autonomy-checkbox') as HTMLInputElement
    expect(checkbox.checked).toBe(false)
    fireEvent.click(checkbox)
    expect(checkbox.checked).toBe(true)
  })
})
