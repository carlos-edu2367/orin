import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import { WebSearchSection } from '../../src/features/settings/WebSearchSection'

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('WebSearchSection', () => {
  it('stays disabled by default, saves opt-in Brave key without echoing it, and allows deleting the key', async () => {
    let state = {
      provider: 'brave',
      enabled: false,
      has_stored_key: false,
      has_env_fallback: false,
      effective_active: false,
      available_providers: ['brave'],
    }
    const receivedBodies: Array<Record<string, unknown>> = []

    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/v1/settings/web-search') && method === 'GET') {
        return Promise.resolve(json(state))
      }
      if (url.endsWith('/v1/settings/web-search') && method === 'PUT') {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>
        receivedBodies.push(body)
        state = {
          ...state,
          provider: String(body.provider ?? 'brave'),
          enabled: Boolean(body.enabled),
          has_stored_key: Boolean(body.api_key) || state.has_stored_key,
          effective_active: Boolean(body.enabled) && (Boolean(body.api_key) || state.has_stored_key),
        }
        return Promise.resolve(json(state))
      }
      if (url.endsWith('/v1/settings/web-search/key') && method === 'DELETE') {
        state = {
          ...state,
          has_stored_key: false,
          effective_active: false,
        }
        return Promise.resolve(json(state))
      }
      return Promise.resolve(json({}))
    })

    const client = new ApiClient({ fetchImpl, csrfToken: 'test-csrf', maxAttempts: 1 })
    render(
      <MemoryRouter>
        <WebSearchSection client={client} />
      </MemoryRouter>,
    )

    expect(await screen.findByTestId('web-search-effective-status')).toHaveTextContent('Desativada')
    expect(screen.getByTestId('web-search-key-status')).toHaveTextContent('Nenhuma chave configurada')

    const checkbox = screen.getByLabelText('Habilitar pesquisa web com chave do cofre')
    await userEvent.click(checkbox)
    const keyInput = screen.getByLabelText('Nova chave de API (nunca exibida após salva)') as HTMLInputElement
    await userEvent.type(keyInput, 'BSA-secret-token-123')
    await userEvent.click(screen.getByRole('button', { name: 'Salvar pesquisa web' }))

    await waitFor(() => {
      expect(screen.getByTestId('web-search-effective-status')).toHaveTextContent('Ativa')
    })
    expect(screen.getByTestId('web-search-key-status')).toHaveTextContent('Salva no cofre')
    expect(keyInput.value).toBe('')
    expect(receivedBodies[0]).toEqual({
      provider: 'brave',
      enabled: true,
      api_key: 'BSA-secret-token-123',
    })

    await userEvent.click(screen.getByRole('button', { name: 'Remover chave' }))
    await waitFor(() => {
      expect(screen.getByTestId('web-search-key-status')).toHaveTextContent('Nenhuma chave configurada')
    })
  })

  it('shows native open-source search active by default without requiring an API key', async () => {
    const state = {
      provider: 'native',
      enabled: true,
      has_stored_key: false,
      has_env_fallback: false,
      effective_active: true,
      available_providers: ['brave', 'native', 'searxng'],
    }
    const fetchImpl = vi.fn<typeof fetch>(() => Promise.resolve(json(state)))
    const client = new ApiClient({ fetchImpl, csrfToken: 'test-csrf', maxAttempts: 1 })
    render(
      <MemoryRouter>
        <WebSearchSection client={client} />
      </MemoryRouter>,
    )

    expect(await screen.findByTestId('web-search-effective-status')).toHaveTextContent('Ativa')
    expect(screen.getByTestId('web-search-key-status')).toHaveTextContent('Sem chave necessária (motor nativo)')
    expect(screen.queryByLabelText(/Nova chave de API/)).not.toBeInTheDocument()
  })
})
