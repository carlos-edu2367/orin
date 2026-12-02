import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { SchedulesPage } from '../../src/features/schedules/SchedulesPage'

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

describe('SchedulesPage', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('creates, edits, pauses/resumes, and permanently deletes a task through the UI', async () => {
    let items: Array<Record<string, unknown>> = []
    const requests: Array<{ method: string; path: string; search: string; body?: Record<string, unknown> }> = []
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : String(input)
      const parsed = new URL(url, 'http://test.local')
      const path = parsed.pathname
      const method = String(init?.method ?? 'GET').toUpperCase()
      const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : undefined
      requests.push({ method, path, search: parsed.search, body })

      if (path === '/v1/providers/openrouter/models') {
        return json({
          items: [
            {
              provider: 'openrouter',
              model_id: 'model-1',
              display_name: 'Model 1',
              context_window: 128000,
              capabilities: ['tools'],
              input_modalities: ['text'],
              output_modalities: ['text'],
              pricing: null,
              is_favorite: true,
              refreshed_at: null,
              route_kind: 'model',
            },
          ],
        })
      }
      if (path === '/v1/providers/google-antigravity/models') {
        return json({
          items: [
            {
              provider: 'google-antigravity',
              model_id: 'gemini-4-neon-high',
              display_name: 'Gemini 4 Neon (High) (Assinatura Antigravity)',
              context_window: 1000000,
              capabilities: ['tools'],
              input_modalities: ['text'],
              output_modalities: ['text'],
              pricing: null,
              is_favorite: true,
              refreshed_at: null,
              route_kind: 'model',
            },
          ],
        })
      }
      if (path === '/v1/projects') return json({ items: [] })
      if (path === '/v1/schedules' && method === 'GET') {
        return json({ items })
      }
      if (path === '/v1/schedules' && method === 'POST') {
        const createdItem = {
          schedule_id: 'schedule-1',
          state: 'ACTIVE',
          next_fire_at: '2026-08-16T12:00:00Z',
          recurrence: (body?.recurrence as { kind?: string })?.kind ?? 'once',
          project_id: null,
          message: body?.message ?? '',
          provider: (body?.selection as { provider?: string })?.provider ?? 'openrouter',
          model_id: (body?.selection as { model_id?: string })?.model_id ?? 'model-1',
          model_display_name: 'Model 1',
          conversation_id: null,
          timezone: body?.timezone ?? 'UTC',
          cron: null,
          source: 'user',
        }
        items = [createdItem]
        return json(createdItem, 201)
      }
      if (path === '/v1/schedules/schedule-1' && method === 'PATCH') {
        const current = items[0]
        const sel = body?.selection as { provider?: string; model_id?: string } | undefined
        const rec = body?.recurrence as { kind?: string; expression?: string } | undefined
        const updated = {
          ...current,
          ...(body?.message ? { message: body.message } : {}),
          ...(sel ? { provider: sel.provider, model_id: sel.model_id, model_display_name: 'Gemini 4 Neon (High) (Assinatura Antigravity)' } : {}),
          ...(body?.timezone ? { timezone: body.timezone } : {}),
          ...(rec ? { recurrence: rec.kind, cron: rec.expression ?? null } : {}),
          ...(body?.state ? { state: body.state, next_fire_at: body.state === 'PAUSED' ? null : '2026-08-17T15:00:00Z' } : {}),
        }
        items = [updated]
        return json(updated, 200)
      }
      if (path === '/v1/schedules/schedule-1' && method === 'DELETE') {
        items = []
        return new Response(null, { status: 204 })
      }
      return json({ items: [] })
    })
    vi.stubGlobal('fetch', fetchImpl)

    render(
      <MemoryRouter initialEntries={['/settings/schedules']}>
        <SchedulesPage />
      </MemoryRouter>,
    )
    const user = userEvent.setup()

    await user.click(screen.getByTestId('schedule-mode-once'))
    await user.type(await screen.findByLabelText('Instrução'), 'Verifique o relatório')
    expect(screen.getByLabelText('Fuso horário')).toHaveValue('America/Sao_Paulo')
    await user.selectOptions(screen.getByLabelText('Fuso horário'), 'UTC')
    fireEvent.change(screen.getByLabelText('Data e hora'), { target: { value: '2026-08-16T12:00' } })
    await user.click(screen.getByRole('button', { name: 'Criar tarefa' }))

    await waitFor(() => expect(requests.some((request) => request.method === 'POST' && request.path === '/v1/schedules')).toBe(true))
    expect(requests.find((request) => request.method === 'POST')?.body).toMatchObject({
      timezone: 'UTC',
      recurrence: { kind: 'once', fire_at: '2026-08-16T12:00' },
    })
    expect(await screen.findByText('Verifique o relatório')).toBeInTheDocument()

    // Edit: switch to Neon model and update message & recurrence
    await user.click(screen.getByTestId('schedule-edit-schedule-1'))
    const promptInput = screen.getByLabelText('Instrução')
    await user.clear(promptInput)
    await user.type(promptInput, 'Relatório atualizado')
    await user.click(screen.getByTestId('schedule-mode-repeat'))
    await user.selectOptions(screen.getByLabelText('Modelo'), 'google-antigravity::gemini-4-neon-high')
    await user.click(screen.getByRole('button', { name: 'Salvar alterações' }))

    await waitFor(() => expect(requests.some((req) => req.method === 'PATCH' && req.path === '/v1/schedules/schedule-1')).toBe(true))
    expect(requests.find((req) => req.method === 'PATCH')?.body).toMatchObject({
      message: 'Relatório atualizado',
      selection: { provider: 'google-antigravity', model_id: 'gemini-4-neon-high' },
    })
    expect(await screen.findByText('Relatório atualizado')).toBeInTheDocument()
    expect(screen.getByTestId('schedule-model-schedule-1')).toHaveTextContent('Gemini 4 Neon (High)')

    // Pause then switch to Pausadas tab and resume
    await user.click(screen.getByTestId('schedule-toggle-schedule-1'))
    await waitFor(() => expect(screen.getByTestId('schedules-tab-paused')).toHaveTextContent('Pausadas 1'))
    await user.click(screen.getByTestId('schedules-tab-paused'))
    expect(await screen.findByText('Relatório atualizado')).toBeInTheDocument()

    // Permanent delete with inline confirmation
    await user.click(screen.getByTestId('schedule-delete-schedule-1'))
    await user.click(screen.getByRole('button', { name: 'Confirmar' }))
    await waitFor(() =>
      expect(
        requests.some(
          (request) =>
            request.method === 'DELETE' &&
            request.path === '/v1/schedules/schedule-1' &&
            request.search === '?permanent=true',
        ),
      ).toBe(true),
    )
    expect(await screen.findByTestId('schedules-empty-state')).toBeInTheDocument()
  })

  it('displays "Pulou por estar desligado" for missed_window schedules and sends misfire_grace_seconds', async () => {
    const requests: Array<{ method: string; path: string; body?: Record<string, unknown> }> = []
    let items: Array<Record<string, unknown>> = [
      {
        schedule_id: 'schedule-skipped-1',
        state: 'ACTIVE',
        next_fire_at: '2026-08-16T16:00:00Z',
        recurrence: 'hourly',
        project_id: null,
        message: 'Checagem horária',
        provider: 'openrouter',
        model_id: 'model-1',
        model_display_name: 'Model 1',
        conversation_id: null,
        timezone: 'UTC',
        cron: null,
        source: 'user',
        misfire_grace_seconds: 900,
        last_occurrence_state: 'SKIPPED',
        last_reason_code: 'missed_window',
      },
    ]

    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : String(input)
      const parsed = new URL(url, 'http://test.local')
      const path = parsed.pathname
      const method = String(init?.method ?? 'GET').toUpperCase()
      const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : undefined
      requests.push({ method, path, body })

      if (path === '/v1/providers/openrouter/models') {
        return json({
          items: [
            {
              provider: 'openrouter',
              model_id: 'model-1',
              display_name: 'Model 1',
              context_window: 128000,
              capabilities: ['tools'],
              input_modalities: ['text'],
              output_modalities: ['text'],
              pricing: null,
              is_favorite: true,
              refreshed_at: null,
              route_kind: 'model',
            },
          ],
        })
      }
      if (path === '/v1/projects') return json({ items: [] })
      if (path === '/v1/schedules' && method === 'GET') return json({ items })
      if (path === '/v1/schedules' && method === 'POST') {
        const created = {
          schedule_id: 'schedule-grace-new',
          state: 'ACTIVE',
          next_fire_at: '2026-08-17T09:00:00Z',
          recurrence: 'cron',
          project_id: null,
          message: body?.message ?? '',
          provider: 'openrouter',
          model_id: 'model-1',
          model_display_name: 'Model 1',
          conversation_id: null,
          timezone: body?.timezone ?? 'America/Sao_Paulo',
          cron: '0 9 * * 1-5',
          source: 'user',
          misfire_grace_seconds: body?.misfire_grace_seconds ?? null,
          last_occurrence_state: null,
          last_reason_code: null,
        }
        items = [...items, created]
        return json(created, 201)
      }
      return json({ items: [] })
    })
    vi.stubGlobal('fetch', fetchImpl)

    render(
      <MemoryRouter initialEntries={['/settings/schedules']}>
        <SchedulesPage />
      </MemoryRouter>,
    )

    expect(await screen.findByText('Pulou por estar desligado')).toBeInTheDocument()
    expect(screen.getByTestId('schedule-skipped-schedule-skipped-1')).toHaveTextContent(
      'Pulou por estar desligado',
    )

    const user = userEvent.setup()
    await user.type(screen.getByLabelText('Instrução'), 'Resumo matinal')
    await user.type(screen.getByTestId('schedule-misfire-grace-input'), '600')
    await user.click(screen.getByRole('button', { name: 'Criar tarefa' }))

    await waitFor(() =>
      expect(requests.some((req) => req.method === 'POST' && req.path === '/v1/schedules')).toBe(true),
    )
    expect(requests.find((req) => req.method === 'POST')?.body).toMatchObject({
      message: 'Resumo matinal',
      misfire_grace_seconds: 600,
    })
  })

  it('handles editing misfire grace across message-only edit, frequency change, explicit null reset, and explicit override', async () => {
    const patchBodies: Array<Record<string, unknown>> = []
    let items: Array<Record<string, unknown>> = [
      {
        schedule_id: 'schedule-daily-1',
        state: 'ACTIVE',
        next_fire_at: '2026-08-17T09:00:00Z',
        recurrence: 'daily',
        time_of_day: '09:00',
        project_id: null,
        message: 'Resumo diário',
        provider: 'openrouter',
        model_id: 'model-1',
        model_display_name: 'Model 1',
        conversation_id: null,
        timezone: 'UTC',
        cron: null,
        source: 'user',
        misfire_grace_seconds: 3600,
        last_occurrence_state: null,
        last_reason_code: null,
      },
    ]

    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : String(input)
      const parsed = new URL(url, 'http://test.local')
      const path = parsed.pathname
      const method = String(init?.method ?? 'GET').toUpperCase()
      const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : undefined

      if (path === '/v1/providers/openrouter/models') {
        return json({
          items: [
            {
              provider: 'openrouter',
              model_id: 'model-1',
              display_name: 'Model 1',
              context_window: 128000,
              capabilities: ['tools'],
              input_modalities: ['text'],
              output_modalities: ['text'],
              pricing: null,
              is_favorite: true,
              refreshed_at: null,
              route_kind: 'model',
            },
          ],
        })
      }
      if (path === '/v1/projects') return json({ items: [] })
      if (path === '/v1/schedules' && method === 'GET') return json({ items })
      if (path === '/v1/schedules/schedule-daily-1' && method === 'PATCH') {
        patchBodies.push(body ?? {})
        const current = items[0]
        const rec = body?.recurrence as { kind?: string; expression?: string } | undefined
        const hasGrace = body !== undefined && Object.prototype.hasOwnProperty.call(body, 'misfire_grace_seconds')
        let nextGrace = current.misfire_grace_seconds
        if (hasGrace) {
          nextGrace = body.misfire_grace_seconds === null ? 450 : body.misfire_grace_seconds
        } else if (rec?.expression === '*/30 * * * *') {
          nextGrace = 450
        } else if (rec?.expression === '0 * * * *') {
          nextGrace = 900
        }
        const updated = {
          ...current,
          ...(body?.message ? { message: body.message } : {}),
          ...(rec ? { recurrence: rec.kind, cron: rec.expression ?? null, time_of_day: null } : {}),
          misfire_grace_seconds: nextGrace,
        }
        items = [updated]
        return json(updated, 200)
      }
      return json({ items: [] })
    })
    vi.stubGlobal('fetch', fetchImpl)

    render(
      <MemoryRouter initialEntries={['/settings/schedules']}>
        <SchedulesPage />
      </MemoryRouter>,
    )

    const user = userEvent.setup()
    await screen.findByText('Resumo diário')

    // 1. Edit message only without touching frequency or tolerance -> omits recurrence and misfire_grace_seconds
    await user.click(screen.getByTestId('schedule-edit-schedule-daily-1'))
    expect(screen.getByTestId('schedule-misfire-grace-input')).toHaveValue(3600)
    const promptInput = screen.getByLabelText('Instrução')
    await user.clear(promptInput)
    await user.type(promptInput, 'Resumo diário ajustado')
    await user.click(screen.getByRole('button', { name: 'Salvar alterações' }))

    await waitFor(() => expect(patchBodies).toHaveLength(1))
    expect(patchBodies[0]).not.toHaveProperty('recurrence')
    expect(patchBodies[0]).not.toHaveProperty('misfire_grace_seconds')

    // 1b. Changing time without touching tolerance clears the displayed tolerance for visual consistency
    await user.click(screen.getByTestId('schedule-edit-schedule-daily-1'))
    expect(screen.getByTestId('schedule-misfire-grace-input')).toHaveValue(3600)
    const timeInput = screen.getByLabelText('Horário')
    await user.clear(timeInput)
    await user.type(timeInput, '10:00')
    expect(screen.getByTestId('schedule-misfire-grace-input')).toHaveValue(null)
    await user.click(screen.getByRole('button', { name: 'Cancelar' }))

    // 2. Change frequency from daily to every30m without touching tolerance -> clears input and omits old 3600
    await user.click(screen.getByTestId('schedule-edit-schedule-daily-1'))
    await user.selectOptions(screen.getByLabelText('Frequência'), 'every30m')
    expect(screen.getByTestId('schedule-misfire-grace-input')).toHaveValue(null)
    await user.click(screen.getByRole('button', { name: 'Salvar alterações' }))

    await waitFor(() => expect(patchBodies).toHaveLength(2))
    expect(patchBodies[1]).toMatchObject({
      recurrence: { kind: 'cron', expression: '*/30 * * * *' },
    })
    expect(patchBodies[1]).not.toHaveProperty('misfire_grace_seconds')

    // 3. Explicitly clear tolerance input -> sends misfire_grace_seconds: null
    await user.click(screen.getByTestId('schedule-edit-schedule-daily-1'))
    expect(screen.getByTestId('schedule-misfire-grace-input')).toHaveValue(450)
    await user.clear(screen.getByTestId('schedule-misfire-grace-input'))
    await user.click(screen.getByRole('button', { name: 'Salvar alterações' }))

    await waitFor(() => expect(patchBodies).toHaveLength(3))
    expect(patchBodies[2]).toHaveProperty('misfire_grace_seconds', null)

    // 4. Change frequency AND type an explicit tolerance -> sends both new recurrence and explicit value
    await user.click(screen.getByTestId('schedule-edit-schedule-daily-1'))
    await user.selectOptions(screen.getByLabelText('Frequência'), 'hourly')
    await user.type(screen.getByTestId('schedule-misfire-grace-input'), '180')
    await user.click(screen.getByRole('button', { name: 'Salvar alterações' }))

    await waitFor(() => expect(patchBodies).toHaveLength(4))
    expect(patchBodies[3]).toMatchObject({
      recurrence: { kind: 'cron', expression: '0 * * * *' },
      misfire_grace_seconds: 180,
    })
  })

  it('sorts schedules across 5 operational bands, triggers real run-now, handles 409 conflict and renders runs history', async () => {
    const { sortSchedulesByBand } = await import('../../src/features/schedules/scheduleBands')
    const ordered = sortSchedulesByBand([
      {
        schedule_id: 's-paused',
        state: 'PAUSED',
        next_fire_at: null,
        recurrence: 'hourly',
        project_id: null,
        message: 'Pausada',
        provider: 'openrouter',
        model_id: 'm1',
        conversation_id: null,
        cron: null,
        byAgent: false,
      },
      {
        schedule_id: 's-active-no-next',
        state: 'ACTIVE',
        next_fire_at: null,
        recurrence: 'once',
        project_id: null,
        message: 'Sem proximo',
        provider: 'openrouter',
        model_id: 'm1',
        conversation_id: null,
        cron: null,
        byAgent: false,
      },
      {
        schedule_id: 's-active-later',
        state: 'ACTIVE',
        next_fire_at: '2026-08-20T12:00:00Z',
        recurrence: 'hourly',
        project_id: null,
        message: 'Mais tarde',
        provider: 'openrouter',
        model_id: 'm1',
        conversation_id: null,
        cron: null,
        byAgent: false,
      },
      {
        schedule_id: 's-active-soon',
        state: 'ACTIVE',
        next_fire_at: '2026-08-20T09:00:00Z',
        recurrence: 'hourly',
        project_id: null,
        message: 'Mais cedo',
        provider: 'openrouter',
        model_id: 'm1',
        conversation_id: null,
        cron: null,
        byAgent: false,
      },
      {
        schedule_id: 's-warn',
        state: 'ACTIVE',
        next_fire_at: '2026-08-21T09:00:00Z',
        recurrence: 'hourly',
        project_id: null,
        message: 'Com falha',
        provider: 'openrouter',
        model_id: 'm1',
        conversation_id: null,
        cron: null,
        byAgent: false,
        last_status: 'failed',
        consecutive_failures: 2,
      },
      {
        schedule_id: 's-running',
        state: 'ACTIVE',
        next_fire_at: '2026-08-22T09:00:00Z',
        recurrence: 'hourly',
        project_id: null,
        message: 'Rodando',
        provider: 'openrouter',
        model_id: 'm1',
        conversation_id: null,
        cron: null,
        byAgent: false,
        is_running: true,
      },
    ])
    expect(ordered.map((s) => s.schedule_id)).toEqual([
      's-running',
      's-warn',
      's-active-soon',
      's-active-later',
      's-active-no-next',
      's-paused',
    ])

    let runNowCalls = 0
    vi.stubGlobal('fetch', vi.fn(async (input: string | URL | { url: string }, init?: { method?: string }) => {
      const rawUrl = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
      const url = new URL(rawUrl, 'http://localhost')
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.pathname === '/v1/projects') return json({ items: [] })
      if (url.pathname.startsWith('/v1/providers/') && url.pathname.endsWith('/models')) return json({ items: [] })
      if (url.pathname === '/v1/schedules' && method === 'GET') {
        return json({
          items: [
            {
              schedule_id: 'sched-run-1',
              state: 'ACTIVE',
              next_fire_at: '2026-08-20T09:00:00Z',
              recurrence: 'hourly',
              project_id: null,
              message: 'Checar fila diaria',
              provider: 'openrouter',
              model_id: 'm1',
              conversation_id: 'conv-1',
              cron: null,
              source: 'user',
              consecutive_failures: 0,
              is_running: false,
            },
          ],
        })
      }
      if (url.pathname === '/v1/schedules/sched-run-1/run-now' && method === 'POST') {
        runNowCalls += 1
        if (runNowCalls === 1) {
          return json(
            { accepted: true, deduplicated: false, occurrence_id: 'occ-1', turn_id: 't-1', conversation_id: 'conv-1' },
            202,
          )
        }
        return json(
          { error: { category: 'CONFLICT', code: 'schedule_already_running', retryable: false } },
          409,
        )
      }
      if (url.pathname === '/v1/schedules/sched-run-1/runs' && method === 'GET') {
        return json({
          runs: [
            {
              occurrence_id: 'occ-1',
              status: 'SUCCEEDED',
              trigger_source: 'run_now',
              scheduled_at: '2026-08-20T08:00:00Z',
              started_at: '2026-08-20T08:00:01Z',
              finished_at: '2026-08-20T08:00:05Z',
              duration_ms: 4000,
              turn_id: 't-1',
              conversation_id: 'conv-1',
              reason_code: null,
              error_message: null,
            },
          ],
          next_cursor: null,
        })
      }
      return json({ items: [] })
    }))

    render(
      <MemoryRouter initialEntries={['/schedules']}>
        <SchedulesPage />
      </MemoryRouter>,
    )

    const user = userEvent.setup()
    const runBtn = await screen.findByTestId('schedule-run-now-sched-run-1')
    await user.click(runBtn)
    await waitFor(() => expect(runNowCalls).toBe(1))
    expect(await screen.findByText(/Execução iniciada agora/i)).toBeInTheDocument()

    // Second click returns 409 schedule_already_running -> shows conflict error
    await user.click(screen.getByTestId('schedule-run-now-sched-run-1'))
    expect(await screen.findByRole('alert')).toHaveTextContent(/já possui uma execução em andamento/i)

    // Open runs history panel
    await user.click(screen.getByTestId('schedule-history-sched-run-1'))
    const runsList = await screen.findByTestId('schedule-runs-list')
    expect(runsList).toHaveTextContent('SUCCEEDED')
    expect(runsList).toHaveTextContent('Manual')
  })

  it('shows worker health warning banner when /v1/schedules/health is unhealthy and requires explicit consent to link a /goal (R-55, R-57)', async () => {
    const createdBodies: Array<Record<string, unknown>> = []
    vi.stubGlobal('fetch', vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = new URL(typeof input === 'string' ? input : String(input), 'http://test.local')
      const method = String(init?.method ?? 'GET').toUpperCase()
      if (url.pathname === '/v1/schedules/health' && method === 'GET') {
        return json({ healthy: false, detail: 'scheduler-worker heartbeat stale', components: ['scheduler-worker'], maximum_age_seconds: 30 })
      }
      if (url.pathname === '/v1/providers/openrouter/models') {
        return json({
          items: [
            {
              provider: 'openrouter',
              model_id: 'model-1',
              display_name: 'Model 1',
              context_window: 128000,
              capabilities: ['tools'],
              input_modalities: ['text'],
              output_modalities: ['text'],
              pricing: null,
              is_favorite: true,
              refreshed_at: null,
              route_kind: 'model',
            },
          ],
        })
      }
      if (url.pathname === '/v1/projects') return json({ items: [] })
      if (url.pathname === '/v1/schedules' && method === 'GET') return json({ items: [] })
      if (url.pathname === '/v1/schedules' && method === 'POST') {
        const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {}
        createdBodies.push(body)
        return json({
          schedule_id: 'sched-goal-1',
          state: 'ACTIVE',
          next_fire_at: '2026-08-20T09:00:00Z',
          recurrence: 'cron',
          project_id: null,
          message: body.message ?? '',
          provider: 'openrouter',
          model_id: 'model-1',
          conversation_id: null,
          timezone: 'America/Sao_Paulo',
          cron: '0 9 * * 1-5',
          source: 'user',
          goal_run_id: body.goal_run_id ?? null,
          auto_pause_on_goal_complete: true,
        }, 201)
      }
      return json({ items: [] })
    }))

    render(
      <MemoryRouter initialEntries={['/schedules']}>
        <SchedulesPage />
      </MemoryRouter>,
    )

    // Worker health banner is displayed
    const warning = await screen.findByTestId('schedules-health-warning')
    expect(warning).toHaveTextContent(/Worker de agendas indisponível/i)
    expect(warning).toHaveTextContent(/scheduler-worker heartbeat stale/i)

    // Fill message + goal_run_id without consent -> rejected client-side
    const user = userEvent.setup()
    await user.type(screen.getByPlaceholderText(/revise as tarefas abertas/i), 'Verificar progresso do goal')
    await user.type(screen.getByTestId('schedule-goal-run-id-input'), 'goal-xyz-1')
    await user.click(screen.getByTestId('schedules-submit-button'))
    expect(createdBodies).toHaveLength(0)

    // Check explicit consent -> POST includes goal_run_id + goal_link_consent: true
    await user.click(screen.getByTestId('schedule-goal-consent-checkbox'))
    await user.click(screen.getByTestId('schedules-submit-button'))
    await waitFor(() => expect(createdBodies).toHaveLength(1))
    expect(createdBodies[0].goal_run_id).toBe('goal-xyz-1')
    expect(createdBodies[0].goal_link_consent).toBe(true)
    expect(createdBodies[0].auto_pause_on_goal_complete).toBe(true)
  })
})
