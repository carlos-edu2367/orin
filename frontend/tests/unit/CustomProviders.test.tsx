import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import {
  customBaseUrlProblem,
  customProviderLabel,
  getCustomProviders,
  listProviderNames,
  loadCustomProviders,
  type CustomProvider,
} from '../../src/api/customProviders'
import { isCustomProvider, isProviderName, PROVIDER_NAMES, type ProviderModel } from '../../src/api/providers'
import { ModelPicker } from '../../src/components/ModelPicker'
import { NewCustomProvider } from '../../src/features/providers/NewCustomProvider'
import { ProviderDetail } from '../../src/features/providers/ProviderDetail'
import { ProviderGrid } from '../../src/features/providers/ProviderGrid'

const LM_STUDIO: CustomProvider = {
  provider: 'custom-lm-studio',
  display_name: 'LM Studio',
  base_url: 'http://192.168.0.10:1234/v1',
  enabled: true,
}
const SESSION = { status: 'ready', csrfToken: 'csrf' } as const

/** A server that keeps what it is told, so each test sees the effect of its own actions. */
function server(initial: CustomProvider[] = [], options: { refresh?: () => Response; test?: () => Response } = {}) {
  const store = { providers: [...initial], models: ['phi-5'], bodies: [] as { path: string; method: string; body: unknown }[] }
  const fetchImpl = vi.fn<typeof fetch>((input, init) => {
    const path = new URL(String(input), 'http://orin.test').pathname
    const method = init?.method ?? 'GET'
    const body: unknown = init?.body ? JSON.parse(String(init.body)) : undefined
    if (method !== 'GET') store.bodies.push({ path, method, body })
    if (path === '/v1/custom-providers' && method === 'GET') return reply({ items: store.providers })
    if (path === '/v1/custom-providers/test') return Promise.resolve(options.test?.() ?? json({ status: 'ok', model_count: 3, http_status: 200, base_url: LM_STUDIO.base_url }))
    if (path === '/v1/custom-providers' && method === 'POST') {
      const created = { ...LM_STUDIO, display_name: (body as { display_name: string }).display_name }
      store.providers = [...store.providers, created]
      return reply(created)
    }
    if (path.startsWith('/v1/custom-providers/') && method === 'DELETE') {
      store.providers = store.providers.filter((item) => !path.endsWith(item.provider))
      return reply({ deleted: true })
    }
    if (path.endsWith('/models:refresh')) return Promise.resolve(options.refresh?.() ?? json({ count: store.models.length, refreshed_at: '2026-12-30T00:00:00Z' }))
    if (path.endsWith('/models')) return reply({ items: store.models.map(model) })
    if (path.endsWith('/keys')) return reply([])
    if (method === 'PUT') {
      const saved = body as { display_name: string; base_url: string; enabled: boolean }
      store.providers = store.providers.map((item) => ({ ...item, ...saved }))
      return reply({ provider: LM_STUDIO.provider, enabled: saved.enabled, base_url: saved.base_url })
    }
    const found = store.providers.find((item) => path.endsWith(item.provider))
    return reply({ provider: LM_STUDIO.provider, enabled: found?.enabled ?? null, base_url: found?.base_url ?? null })
  })
  const client = new ApiClient({ fetchImpl, csrfToken: 'csrf', maxAttempts: 1, createIdempotencyKey: () => 'intent-custom' })
  return { client, store, fetchImpl }
}

function detail(client: ApiClient, onClose = () => {}, catalogUnavailable = false) {
  return render(
    <MemoryRouter>
      <ProviderDetail provider="custom-lm-studio" client={client} bootstrap={SESSION} onClose={onClose} catalogUnavailable={catalogUnavailable} />
    </MemoryRouter>,
  )
}

beforeEach(async () => {
  await loadCustomProviders(server().client)
})
afterEach(() => vi.restoreAllMocks())

describe('custom provider ids and addresses', () => {
  it('accepts only the ids the server creates', () => {
    for (const id of ['custom-lm-studio', 'custom-a', 'custom-vllm-2']) expect(isCustomProvider(id)).toBe(true)
    for (const id of ['custom', 'custom-', 'custom--a', 'custom-a-', 'custom-A', 'custom-a/b', `custom-${'a'.repeat(26)}`, null]) {
      expect(isCustomProvider(id)).toBe(false)
    }
    expect(isProviderName('ollama')).toBe(true)
    expect(isProviderName('nowhere')).toBe(false)
  })

  it('takes http and https, and explains every other address', () => {
    for (const url of ['http://localhost:1234', 'https://api.example.com/v1', ' HTTP://10.0.0.2:8000/v1 ']) {
      expect(customBaseUrlProblem(url)).toBeNull()
    }
    expect(customBaseUrlProblem('')).toMatch(/Informe a URL/)
    expect(customBaseUrlProblem('localhost:1234')).toMatch(/http:\/\/ ou https:\/\//)
    expect(customBaseUrlProblem('ftp://host')).toMatch(/http:\/\/ ou https:\/\//)
    expect(customBaseUrlProblem('https://me:pw@host/v1')).toMatch(/usuário e senha/)
    expect(customBaseUrlProblem('https://host/v1?key=1')).toMatch(/parâmetros/)
  })
})

describe('the shared list', () => {
  it('adds the enabled providers to every picker and names them', async () => {
    const { client } = server([LM_STUDIO, { ...LM_STUDIO, provider: 'custom-off', display_name: 'Desligado', enabled: false }])
    expect(await listProviderNames(client)).toEqual([...PROVIDER_NAMES, 'custom-lm-studio'])
    expect(customProviderLabel('custom-lm-studio')).toBe('LM Studio')
    expect(customProviderLabel('ollama')).toBe('ollama')
  })

  it('still offers the built-in providers when the list cannot be read', async () => {
    const failing = new ApiClient({ fetchImpl: () => Promise.resolve(json({ error: { code: 'x', message: 'x' } }, 500)), maxAttempts: 1 })
    expect(await listProviderNames(failing)).toEqual([...PROVIDER_NAMES])
  })

  it('shows the given name in the model picker, never the id', async () => {
    await loadCustomProviders(server([LM_STUDIO]).client)
    render(
      <MemoryRouter>
        <ModelPicker variant="unified" providers={['ollama', 'custom-lm-studio']} provider="custom-lm-studio" onProviderChange={() => {}} models={[model('phi-5')]} modelId="phi-5" onModelChange={() => {}} loading={false} failed={false} />
      </MemoryRouter>,
    )
    expect(screen.getAllByText('LM Studio').length).toBeGreaterThan(0)
    expect(screen.queryByText('custom-lm-studio')).not.toBeInTheDocument()
  })
})

describe('registering a provider', () => {
  it('saves name, address and key, then reads the catalog', async () => {
    const { client, store } = server()
    const onSaved = vi.fn()
    const user = userEvent.setup()
    render(<MemoryRouter><NewCustomProvider client={client} bootstrap={SESSION} onSaved={onSaved} onClose={() => {}} /></MemoryRouter>)

    await user.type(screen.getByLabelText('Nome'), 'LM Studio')
    await user.type(screen.getByLabelText('URL da API'), 'http://192.168.0.10:1234')
    await user.type(screen.getByLabelText(/Chave de API/), 'local-key')
    await user.click(screen.getByRole('button', { name: 'Salvar' }))

    await waitFor(() => expect(onSaved).toHaveBeenCalledWith('custom-lm-studio', true))
    expect(store.bodies).toEqual([
      { path: '/v1/custom-providers', method: 'POST', body: { display_name: 'LM Studio', base_url: 'http://192.168.0.10:1234', api_key: 'local-key' } },
      expect.objectContaining({ path: '/v1/providers/custom-lm-studio/models:refresh', method: 'POST' }),
    ])
    expect(getCustomProviders().map((item) => item.provider)).toEqual(['custom-lm-studio'])
  })

  it('keeps the provider when its server is off, and says so', async () => {
    const { client } = server([], { refresh: () => json({ error: { code: 'PROVIDER_UNAVAILABLE', message: 'x' } }, 503) })
    const onSaved = vi.fn()
    const user = userEvent.setup()
    render(<MemoryRouter><NewCustomProvider client={client} bootstrap={SESSION} onSaved={onSaved} onClose={() => {}} /></MemoryRouter>)

    await user.type(screen.getByLabelText('Nome'), 'LM Studio')
    await user.type(screen.getByLabelText('URL da API'), 'https://api.example.com/v1')
    await user.click(screen.getByRole('button', { name: 'Salvar' }))

    await waitFor(() => expect(onSaved).toHaveBeenCalledWith('custom-lm-studio', false))
    expect(await screen.findByRole('alert')).toHaveTextContent('Provedor salvo, mas não foi possível ler os modelos')
  })

  it('does not send an incomplete form', async () => {
    const { client, store } = server()
    const user = userEvent.setup()
    render(<MemoryRouter><NewCustomProvider client={client} bootstrap={SESSION} onSaved={() => {}} onClose={() => {}} /></MemoryRouter>)

    await user.type(screen.getByLabelText('URL da API'), 'localhost:1234')
    await user.click(screen.getByRole('button', { name: 'Salvar' }))

    expect(screen.getByText('A URL precisa começar com http:// ou https://.')).toBeInTheDocument()
    expect(screen.getByText('Dê um nome para reconhecer este provedor.')).toBeInTheDocument()
    expect(store.bodies).toEqual([])
  })

  it.each([
    ['ok', 200, /3 modelos encontrados/],
    ['unauthorized', 401, /recusou a chave de API \(HTTP 401\)/],
    ['redirected', 301, /trocar http por https/],
    ['unreachable', null, /Nada respondeu/],
  ])('explains the connection test result %s', async (status, http, text) => {
    const { client } = server([], { test: () => json({ status, model_count: status === 'ok' ? 3 : 0, http_status: http, base_url: 'http://host/v1' }) })
    const user = userEvent.setup()
    render(<MemoryRouter><NewCustomProvider client={client} bootstrap={SESSION} onSaved={() => {}} onClose={() => {}} /></MemoryRouter>)
    await user.type(screen.getByLabelText('URL da API'), 'http://host')
    await user.click(screen.getByRole('button', { name: 'Testar conexão' }))
    expect(await screen.findByText(text)).toBeInTheDocument()
  })
})

describe('a saved provider', () => {
  it('opens with its data, updates the catalog and accepts a new address', async () => {
    const { client, store } = server([LM_STUDIO])
    const user = userEvent.setup()
    detail(client)

    const region = await screen.findByRole('region', { name: 'LM Studio' })
    expect(await within(region).findByLabelText('URL da API')).toHaveValue('http://192.168.0.10:1234/v1')
    // The saved models are there without any click.
    expect((await within(region).findAllByText('phi-5')).length).toBeGreaterThan(0)
    store.models = ['phi-5', 'phi-5-vision']
    await user.click(within(region).getByRole('button', { name: 'Atualizar catálogo' }))
    expect((await within(region).findAllByText('phi-5-vision')).length).toBeGreaterThan(0)

    const url = within(region).getByLabelText('URL da API')
    await user.clear(url)
    await user.type(url, 'https://llm.example.com/v1')
    await user.click(within(region).getByRole('button', { name: 'Salvar' }))
    expect(await within(region).findByText('Provedor salvo e catálogo atualizado.')).toBeInTheDocument()
    expect(store.bodies.find((item) => item.method === 'PUT')?.body).toEqual({
      api_key: '', enabled: true, base_url: 'https://llm.example.com/v1', display_name: 'LM Studio',
    })
    expect(getCustomProviders()[0].base_url).toBe('https://llm.example.com/v1')
  })

  it('tells what to do when the catalog refresh fails', async () => {
    const { client } = server([LM_STUDIO], { refresh: () => json({ error: { code: 'PROVIDER_UNAVAILABLE', message: 'x' } }, 503) })
    const user = userEvent.setup()
    detail(client)
    await user.click(await screen.findByRole('button', { name: 'Atualizar catálogo' }))
    expect(await screen.findByText(/não respondeu com a lista de modelos/)).toBeInTheDocument()
  })

  it('warns when it was just created without a catalog', async () => {
    detail(server([LM_STUDIO]).client, () => {}, true)
    expect(await screen.findByText(/Provedor salvo, mas não foi possível ler os modelos/)).toBeInTheDocument()
  })

  it('is deleted only after the confirmation', async () => {
    const { client, store } = server([LM_STUDIO])
    const onClose = vi.fn()
    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
    const user = userEvent.setup()
    detail(client, onClose)

    const remove = await screen.findByRole('button', { name: 'Excluir provedor' })
    await user.click(remove)
    expect(store.bodies).toEqual([])
    await user.click(remove)
    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(confirm).toHaveBeenCalledTimes(2)
    expect(getCustomProviders()).toEqual([])
  })
})

describe('the provider cards', () => {
  it('lists the person\'s providers and the card that adds one', async () => {
    await act(async () => { await loadCustomProviders(server([LM_STUDIO]).client) })
    render(<MemoryRouter><ProviderGrid states={{ 'custom-lm-studio': { status: 'configured', detail: '2 modelos' } }} custom={getCustomProviders()} /></MemoryRouter>)
    const card = screen.getByRole('link', { name: /LM Studio/ })
    expect(card).toHaveAttribute('href', '/settings/providers/custom-lm-studio')
    expect(within(card).getByText('2 modelos')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Provedor personalizado/ })).toHaveAttribute('href', '/settings/providers/custom')
  })
})

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function reply(body: unknown): Promise<Response> {
  return Promise.resolve(json(body))
}

function model(id: string): ProviderModel {
  return {
    provider: LM_STUDIO.provider, model_id: id, display_name: id, context_window: null, capabilities: ['text_streaming'],
    input_modalities: ['text'], output_modalities: ['text'], pricing: null, is_favorite: false, is_custom: false, refreshed_at: null, route_kind: 'model',
  }
}
