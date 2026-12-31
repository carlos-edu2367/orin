import { createBrowserApiClient, type ApiClient } from './client'
import { ApiError, invalidResponseError } from './errors'
import { isCustomProvider, PROVIDER_NAMES, type CustomProviderName, type ProviderName } from './providers'

/** An OpenAI-compatible API the person registered. It behaves like any provider, under a `custom-*` id. */
export type CustomProvider = {
  provider: CustomProviderName
  display_name: string
  base_url: string
  enabled: boolean
}

export type CustomProviderTestStatus =
  | 'ok' | 'unauthorized' | 'no_catalog' | 'invalid_catalog' | 'redirected' | 'http_error' | 'timeout' | 'tls_error' | 'unreachable'

export type CustomProviderTest = {
  status: CustomProviderTestStatus
  model_count: number
  http_status: number | null
  base_url: string
}

const TEST_STATUSES: readonly CustomProviderTestStatus[] = [
  'ok', 'unauthorized', 'no_catalog', 'invalid_catalog', 'redirected', 'http_error', 'timeout', 'tls_error', 'unreachable',
]
const COLLECTION = '/v1/custom-providers'

// The registered providers, shared by every picker and label on the page.
let current: readonly CustomProvider[] = []
const listeners = new Set<() => void>()
let request: { client: ApiClient; promise: Promise<readonly CustomProvider[]> } | null = null
let revision = 0

function publish(next: readonly CustomProvider[]): readonly CustomProvider[] {
  // Same content keeps the same reference, so a reload does not refetch every catalog.
  if (JSON.stringify(next) !== JSON.stringify(current)) {
    current = next
    listeners.forEach((listener) => listener())
  }
  return current
}

export function getCustomProviders(): readonly CustomProvider[] {
  return current
}

export function subscribeCustomProviders(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

/** Reads the list from the server. Calls made while one is in flight share it. */
export function loadCustomProviders(client: ApiClient = createBrowserApiClient()): Promise<readonly CustomProvider[]> {
  if (request?.client === client) return request.promise
  const startedAt = revision
  const promise = client
    .request({
      path: COLLECTION,
      parse: (value) => {
        const items = isRecord(value) ? value.items : null
        if (!Array.isArray(items)) throw invalidResponseError()
        return items.map(parseCustomProvider)
      },
    })
    // A create or delete that finished meanwhile knows better than this answer.
    .then((items) => (startedAt === revision ? publish(items) : current))
    .finally(() => {
      if (request?.promise === promise) request = null
    })
  request = { client, promise }
  return promise
}

/** Every provider the person can pick from: the built-in ones, then their own. */
export async function listProviderNames(client: ApiClient): Promise<ProviderName[]> {
  try {
    await loadCustomProviders(client)
  } catch {
    // The built-in providers do not depend on this list.
  }
  return providerNamesWith(current)
}

export function providerNamesWith(custom: readonly CustomProvider[]): ProviderName[] {
  return [...PROVIDER_NAMES, ...custom.filter((item) => item.enabled).map((item) => item.provider)]
}

/** The name the person gave, or the id while the list has not arrived. */
export function customProviderLabel(provider: string): string {
  return current.find((item) => item.provider === provider)?.display_name ?? provider
}

export async function createCustomProvider(
  client: ApiClient,
  input: { displayName: string; baseUrl: string; apiKey: string },
  intent = client.createMutationIntent(),
): Promise<CustomProvider> {
  const created = await client.request({
    path: COLLECTION,
    method: 'POST',
    body: { display_name: input.displayName, base_url: input.baseUrl, ...(input.apiKey ? { api_key: input.apiKey } : {}) },
    intent,
    parse: parseCustomProvider,
  })
  rememberCustomProvider(created)
  return created
}

/** Reflects a saved name, address or state without asking the server again. */
export function rememberCustomProvider(saved: CustomProvider): void {
  revision += 1
  publish(
    current.some((item) => item.provider === saved.provider)
      ? current.map((item) => (item.provider === saved.provider ? saved : item))
      : [...current, saved],
  )
}

export async function deleteCustomProvider(
  client: ApiClient,
  provider: CustomProviderName,
  intent = client.createMutationIntent(),
): Promise<void> {
  try {
    await client.request({ path: `${COLLECTION}/${encodeURIComponent(provider)}`, method: 'DELETE', intent, parse: () => undefined })
  } catch (error) {
    // Already gone, for instance deleted in another window.
    if (!(error instanceof ApiError) || error.status !== 404) throw error
  }
  revision += 1
  publish(current.filter((item) => item.provider !== provider))
}

/** `provider` lets the server use the saved key, which never comes back to the browser. */
export function testCustomProvider(
  client: ApiClient,
  input: { baseUrl: string; apiKey: string; provider?: CustomProviderName },
  intent = client.createMutationIntent(),
): Promise<CustomProviderTest> {
  return client.request({
    path: `${COLLECTION}/test`,
    method: 'POST',
    body: {
      base_url: input.baseUrl,
      ...(input.apiKey ? { api_key: input.apiKey } : {}),
      ...(input.provider ? { provider: input.provider } : {}),
    },
    intent,
    parse: (value) => {
      if (!isRecord(value) || !TEST_STATUSES.includes(value.status as CustomProviderTestStatus)) throw invalidResponseError()
      return {
        status: value.status as CustomProviderTestStatus,
        model_count: typeof value.model_count === 'number' ? value.model_count : 0,
        http_status: typeof value.http_status === 'number' ? value.http_status : null,
        base_url: typeof value.base_url === 'string' ? value.base_url : input.baseUrl,
      }
    },
  })
}

/** What is wrong with a typed address, before asking the server; `null` when it can be used. */
export function customBaseUrlProblem(value: string): string | null {
  const trimmed = value.trim()
  if (!trimmed) return 'Informe a URL da API.'
  if (!/^https?:\/\//i.test(trimmed)) return 'A URL precisa começar com http:// ou https://.'
  let url: URL
  try {
    url = new URL(trimmed)
  } catch {
    return 'Esta URL não é válida.'
  }
  if (url.username || url.password) return 'Não coloque usuário e senha na URL. Use o campo da chave de API.'
  if (url.search || url.hash) return 'A URL não pode ter parâmetros (?…) nem âncora (#…).'
  return null
}

function parseCustomProvider(value: unknown): CustomProvider {
  if (!isRecord(value) || !isCustomProvider(value.provider)) throw invalidResponseError()
  return {
    provider: value.provider,
    display_name: typeof value.display_name === 'string' && value.display_name ? value.display_name : value.provider,
    base_url: typeof value.base_url === 'string' ? value.base_url : '',
    enabled: value.enabled === true,
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}
