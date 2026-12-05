import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import { AboutSection } from '../../src/features/settings/AboutSection'

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function status(overrides: Partial<Record<string, unknown>> = {}) {
  return {
    installation_kind: 'installed', current_version: '0.2.4',
    installed_versions: [{ version: '0.2.4', is_current: true, removable: false }],
    latest_release: { version: '0.2.5', url: 'https://example.test/releases/v0.2.5' },
    latest_release_error: null, update_available: true, checked_at: '2026-08-18T00:00:00Z',
    ...overrides,
  }
}

describe('AboutSection', () => {
  it('shows an install button when a newer release is available', async () => {
    const fetchImpl = vi.fn<typeof fetch>(() => Promise.resolve(json(status())))
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    render(<MemoryRouter><AboutSection client={client} /></MemoryRouter>)

    expect(await screen.findByRole('button', { name: 'Baixar v0.2.5' })).toBeInTheDocument()
  })

  it('hides the install button when already on the latest version', async () => {
    const fetchImpl = vi.fn<typeof fetch>(() => Promise.resolve(json(status({ update_available: false, current_version: '0.2.5' }))))
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    render(<MemoryRouter><AboutSection client={client} /></MemoryRouter>)

    await screen.findByText('Versões instaladas')
    expect(screen.queryByRole('button', { name: /Instalar/ })).not.toBeInTheDocument()
  })

  it('hides the install button on a development checkout even if the version string compares lower', async () => {
    const fetchImpl = vi.fn<typeof fetch>(() => Promise.resolve(json(status({ installation_kind: 'development' }))))
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    render(<MemoryRouter><AboutSection client={client} /></MemoryRouter>)

    await screen.findByText('Versões instaladas')
    expect(screen.queryByRole('button', { name: /Instalar/ })).not.toBeInTheDocument()
  })

  it('downloads in the background and offers the restart-to-update button once ready on local web', async () => {
    let prepared = false
    let applied = false
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = String(input)
      if (init?.method === 'POST' && url.endsWith('/v1/installation/update/prepare')) { prepared = true; return Promise.resolve(json({ state: 'ready', current_version: '0.2.4', version: '0.2.5' }, 202)) }
      if (init?.method === 'POST' && url.endsWith('/v1/installation/update/apply')) { applied = true; return Promise.resolve(json({ status: 'scheduled', target_version: '0.2.5', restart_required: true }, 202)) }
      if (url.endsWith('/v1/installation/update/status')) return Promise.resolve(json({ state: prepared ? 'ready' : 'idle', current_version: '0.2.4', version: prepared ? '0.2.5' : null }))
      return Promise.resolve(json(status()))
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1, createIdempotencyKey: () => 'intent-test' })
    const user = userEvent.setup()

    render(<MemoryRouter><AboutSection client={client} /></MemoryRouter>)
    await user.click(await screen.findByRole('button', { name: 'Baixar v0.2.5' }))

    expect(await screen.findByText(/baixada e verificada/)).toBeInTheDocument()
    const restartButton = screen.getByRole('button', { name: 'Reiniciar para atualizar' })
    expect(restartButton).toBeInTheDocument()
    await user.click(restartButton)
    expect(applied).toBe(true)
  })

  it('shows the reason and a retry when the download fails', async () => {
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = String(input)
      if (init?.method === 'POST') return Promise.resolve(json({ state: 'failed', current_version: '0.2.4', error: { message: 'Sem conexão com o servidor de releases.', hint: 'Verifique sua internet.' } }, 202))
      if (url.endsWith('/v1/installation/update/status')) return Promise.resolve(json({ state: 'idle', current_version: '0.2.4' }))
      return Promise.resolve(json(status()))
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1, createIdempotencyKey: () => 'intent-test' })
    const user = userEvent.setup()

    render(<MemoryRouter><AboutSection client={client} /></MemoryRouter>)
    await user.click(await screen.findByRole('button', { name: 'Baixar v0.2.5' }))

    expect(await screen.findByText(/Sem conexão com o servidor de releases/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Tentar novamente' })).toBeInTheDocument()
  })

  it('requires explicit data-loss confirmation when restoring DB during rollback and passes refresh=true on manual check', async () => {
    const rollbackPayloads: unknown[] = []
    const requestedUrls: string[] = []
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = String(input)
      requestedUrls.push(url)
      if (url.endsWith('/v1/installation/update/status')) return Promise.resolve(json({ state: 'idle', current_version: '0.2.5' }))
      if (url.endsWith('/v1/installation/db/status')) {
        return Promise.resolve(json({
          path: 'C:/data/orin.db', exists: true, db_bytes: 550 * 1024 * 1024, wal_bytes: 0, shm_bytes: 0,
          total_bytes: 550 * 1024 * 1024, free_bytes: 5 * 1024 * 1024 * 1024, alert_threshold_bytes: 500 * 1024 * 1024, alert: true,
        }))
      }
      if (init?.method === 'POST' && url.endsWith('/v1/installation/rollback')) {
        rollbackPayloads.push(JSON.parse(String(init.body)))
        return Promise.resolve(json({ status: 'scheduled', target_version: '0.2.4', restore_db: true, restart_required: true }, 202))
      }
      if (init?.method === 'POST' && url.endsWith('/v1/installation/db/compact')) {
        return Promise.resolve(json({ error: { code: 'database_busy', category: 'CONFLICT', message_key: 'database_busy', hint: 'Execute orin db compact' } }, 409))
      }
      return Promise.resolve(json(status({ current_version: '0.2.5', previous_version: '0.2.4', update_available: false })))
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1, createIdempotencyKey: () => 'intent-rb' })
    const user = userEvent.setup()

    render(<MemoryRouter><AboutSection client={client} /></MemoryRouter>)

    // Manual release refresh uses ?refresh=true
    await user.click(await screen.findByRole('button', { name: 'Verificar release' }))
    expect(requestedUrls.some((u) => u.includes('/v1/installation/status?refresh=true'))).toBe(true)

    // Rollback with DB restore blocks until explicit confirmation checkbox is checked
    await user.click(await screen.findByRole('button', { name: 'Reverter para v0.2.4' }))
    const restoreCheckbox = screen.getByRole('checkbox', { name: /Restaurar também o snapshot do banco/ })
    await user.click(restoreCheckbox)
    const confirmBtn = screen.getByRole('button', { name: 'Confirmar reversão para v0.2.4' })
    expect(confirmBtn).toBeDisabled()

    await user.click(screen.getByRole('checkbox', { name: /Confirmo que aceito a perda de dados/ }))
    expect(confirmBtn).toBeEnabled()
    await user.click(confirmBtn)
    expect(await screen.findByText(/Reversão para v0\.2\.4 agendada/)).toBeInTheDocument()
    expect(rollbackPayloads).toEqual([{ restore_db: true, confirm_data_loss: true }])

    // DB size alert >= 500 MB + HTTP 409 busy instructs `orin db compact`
    expect(screen.getByText(/O banco ultrapassou 500 MB/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Compactar banco' }))
    expect(await screen.findByText(/orin db compact/)).toBeInTheDocument()
  })
})
