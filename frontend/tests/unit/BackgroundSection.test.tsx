import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import { BackgroundSection } from '../../src/features/settings/BackgroundSection'

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

afterEach(() => { delete (window as { orinDesktop?: unknown }).orinDesktop })

describe('BackgroundSection', () => {
  it('turns on starting with the computer', async () => {
    const fetchImpl = vi.fn<typeof fetch>((_input, init) =>
      Promise.resolve(init?.method === 'PUT' ? json({ supported: true, enabled: true }) : json({ supported: true, enabled: false })))
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    render(<MemoryRouter><BackgroundSection client={client} /></MemoryRouter>)
    const box = await screen.findByRole('checkbox', { name: /Iniciar o Orin em segundo plano ao ligar o computador/ })
    expect(box).not.toBeChecked()
    await userEvent.click(box)

    expect(await screen.findByRole('checkbox', { name: /ao ligar o computador/ })).toBeChecked()
    expect(fetchImpl.mock.calls.some(([, init]) => init?.method === 'PUT')).toBe(true)
  })

  it('explains that autostart needs the installed Orin', async () => {
    const client = new ApiClient({ fetchImpl: vi.fn<typeof fetch>(() => Promise.resolve(json({ supported: false, enabled: false }))), maxAttempts: 1 })

    render(<MemoryRouter><BackgroundSection client={client} /></MemoryRouter>)

    expect(await screen.findByText(/disponível no Orin instalado/)).toBeInTheDocument()
    expect(screen.queryByRole('checkbox', { name: /ao ligar o computador/ })).not.toBeInTheDocument()
  })

  it('lets the desktop app choose what closing the window does', async () => {
    const setPreferences = vi.fn().mockResolvedValue({ closeBehavior: 'background' })
    ;(window as { orinDesktop?: unknown }).orinDesktop = { onUpdateAvailable: () => () => undefined, getPreferences: () => Promise.resolve({ closeBehavior: 'ask' }), setPreferences }
    const client = new ApiClient({ fetchImpl: vi.fn<typeof fetch>(() => Promise.resolve(json({ supported: false, enabled: false }))), maxAttempts: 1 })

    render(<MemoryRouter><BackgroundSection client={client} /></MemoryRouter>)
    expect(await screen.findByRole('radio', { name: /Perguntar/ })).toBeChecked()
    await userEvent.click(screen.getByRole('radio', { name: /Manter em segundo plano/ }))

    expect(setPreferences).toHaveBeenCalledWith({ closeBehavior: 'background' })
    expect(screen.getByRole('radio', { name: /Manter em segundo plano/ })).toBeChecked()
  })

  it('turns low priority on and off through the settings API', async () => {
    let enabled = false
    const item = () => ({
      path: 'performance.lowPriority.enabled', type: 'boolean', group: 'performance', label: 'Ativar baixa prioridade',
      description: 'd', scope: 'user_only', default: false, value: enabled, layer: enabled ? 'user' : 'default',
    })
    const bodies: unknown[] = []
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = input instanceof Request ? input.url : String(input)
      if (!url.includes('/v1/settings/orchestration')) return Promise.resolve(json({ supported: false, enabled: false }))
      if (init?.method === 'PUT') {
        const body = JSON.parse(String(init.body)) as { changes: Record<string, boolean> }
        bodies.push(body.changes)
        enabled = body.changes['performance.lowPriority.enabled']
      }
      return Promise.resolve(json({ project_root: null, trusted: false, items: [item()] }))
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    render(<MemoryRouter><BackgroundSection client={client} /></MemoryRouter>)
    const box = await screen.findByRole('checkbox', { name: /Ativar baixa prioridade/ })
    expect(box).not.toBeChecked()

    await userEvent.click(box)
    await waitFor(() => expect(screen.getByRole('checkbox', { name: /Ativar baixa prioridade/ })).toBeChecked())
    await userEvent.click(screen.getByRole('checkbox', { name: /Ativar baixa prioridade/ }))
    await waitFor(() => expect(screen.getByRole('checkbox', { name: /Ativar baixa prioridade/ })).not.toBeChecked())

    expect(bodies).toEqual([{ 'performance.lowPriority.enabled': true }, { 'performance.lowPriority.enabled': false }])
  })
})
