import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { I18nProvider } from '../../../i18n'
import { PulseVoiceHub } from '../hubs/PulseVoiceHub'

function setup(initialMode: string | null, failPatch = false) {
  const patches: unknown[] = []
  let mode = initialMode
  const pulse = () => ({
    pulse_id: 'pulse-1',
    user_id: 'local-user',
    slug: 'main',
    is_primary: true,
    display_name: 'Orin',
    session_permission_mode: mode,
  })
  const respond = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
  const fetchImpl = vi.fn(async (input: unknown, init?: { method?: string; body?: unknown }) => {
    const url = String(input)
    if (init?.method === 'PATCH') {
      const patch = JSON.parse(String(init.body)) as { session_permission_mode: string | null }
      patches.push(patch)
      if (failPatch) return respond({ detail: 'no' }, 500)
      mode = patch.session_permission_mode
      return respond({ pulse: pulse() })
    }
    return respond(url.includes('/v1/pulses') ? { items: [pulse()] } : { items: [] })
  })
  const client = new ApiClient({
    fetchImpl: fetchImpl as unknown as typeof fetch,
    csrfToken: 'test-csrf',
    maxAttempts: 1,
    createIdempotencyKey: () => 'test-key',
  })
  render(
    <MemoryRouter>
      <I18nProvider initialLocale="pt-BR">
        <PulseVoiceHub client={client} />
      </I18nProvider>
    </MemoryRouter>,
  )
  return patches
}

describe('Pulse session mode setting', () => {
  it('saves the default mode and goes back to automatic', async () => {
    const user = userEvent.setup()
    const patches = setup(null)
    const select = await screen.findByLabelText('Modo das sessões que você manda o Pulse rodar')
    await waitFor(() => expect(select).toBeEnabled())
    expect(select).toHaveValue('')

    await user.selectOptions(select, 'Sem restrições')
    await waitFor(() => expect(patches).toEqual([{ session_permission_mode: 'full_autonomy' }]))
    await waitFor(() => expect(select).toBeEnabled())
    expect(select).toHaveValue('full_autonomy')

    await user.selectOptions(select, '')
    await waitFor(() => expect(patches).toHaveLength(2))
    expect(patches[1]).toEqual({ session_permission_mode: null })
  })

  it('shows the stored mode again when saving fails', async () => {
    const user = userEvent.setup()
    setup('ask_permissions', true)
    const select = await screen.findByTestId('pulse-session-mode')
    await waitFor(() => expect(select).toHaveValue('ask_permissions'))
    await user.selectOptions(select, 'full_autonomy')
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(select).toHaveValue('ask_permissions')
  })
})
