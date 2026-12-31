import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiClient, createBrowserApiClient, type MutationIntent } from '../../api/client'
import { readBrowserSessionBootstrap, type BrowserSessionBootstrap } from '../../api/browserSession'
import { ApiError } from '../../api/errors'
import {
  addProviderCustomModel, configureProvider, getOmniRouteInstallationStatus, inspectProvider, installOmniRoute, isCustomProvider, listProviderModels,
  refreshProviderModels, removeProviderCustomModel, revokeProvider, setProviderModelFavorite, testAnthropicConnection, testNvidiaConnection, testOllamaConnection, testOmniRouteConnection, testOpenCodeConnection,
  type ModelOutputModality, type NvidiaTestResult, type ProviderModel, type ProviderName, type ProviderPublicState,
} from '../../api/providers'

export type ProviderLoadState =
  | { status: 'loading' }
  | { status: 'loaded'; state: ProviderPublicState }
  | { status: 'unavailable'; error: ApiError }
export type ProviderAction = 'configure' | 'revoke' | 'refresh' | 'test' | 'install' | 'favorite' | 'custom-model' | null
export type ProviderActionState = { pending: boolean; error: ApiError | null; kind: ProviderAction }

export type ProviderState = {
  load: ProviderLoadState
  action: ProviderActionState
  apiKey: string
  setApiKey: (value: string) => void
  baseUrl: string
  setBaseUrl: (value: string) => void
  enabled: boolean
  setEnabled: (value: boolean) => void
  riskAcknowledged: boolean
  setRiskAcknowledged: (value: boolean) => void
  ollamaMode: 'local' | 'cloud'
  setOllamaMode: (value: 'local' | 'cloud') => void
  opencodeMode: 'local' | 'cloud'
  setOpencodeMode: (value: 'local' | 'cloud') => void
  anthropicMode: 'local' | 'cloud'
  setAnthropicMode: (value: 'local' | 'cloud') => void
  nvidiaMode: 'cloud' | 'self-hosted'
  setNvidiaMode: (value: 'cloud' | 'self-hosted') => void
  nvidiaTestResult: NvidiaTestResult | null
  connection: { connected: boolean; models: number | null } | null
  installed: boolean
  models: ProviderModel[]
  catalog: { loaded: boolean; error: ApiError | null }
  catalogLoading: boolean
  canRevoke: boolean
  requiresApiKey: boolean
  reload: () => Promise<void>
  configure: (event?: FormEvent<HTMLFormElement>) => Promise<void>
  revoke: () => Promise<void>
  refreshModels: () => Promise<void>
  loadModels: () => Promise<void>
  setFavorite: (model: ProviderModel) => Promise<void>
  addCustomModel: (modelId: string, outputModalities?: ModelOutputModality[]) => Promise<boolean>
  removeCustomModel: (modelId: string) => Promise<boolean>
  testConnection: () => Promise<void>
  install: () => Promise<void>
}

export function useProviderState(client: ApiClient = createBrowserApiClient(), provider: ProviderName, providedBootstrap?: BrowserSessionBootstrap): ProviderState {
  const bootstrap = providedBootstrap ?? (typeof document === 'undefined' ? { status: 'missing_csrf' as const } : readBrowserSessionBootstrap(document))
  const [load, setLoad] = useState<ProviderLoadState>({ status: 'loading' })
  const [action, setAction] = useState<ProviderActionState>({ pending: false, error: null, kind: null })
  const [apiKey, setApiKey] = useState('')
  const [baseUrl, setBaseUrl] = useState(() =>
    provider === 'ollama'
      ? 'http://localhost:11434'
      : provider === 'opencode'
        ? 'http://127.0.0.1:18446'
        : provider === 'anthropic'
          ? 'http://127.0.0.1:18447'
          : provider === 'nvidia'
            ? 'https://integrate.api.nvidia.com/v1'
            : 'http://localhost:20128/v1',
  )
  const [enabled, setEnabled] = useState(true)
  const [riskAcknowledged, setRiskAcknowledged] = useState(false)
  const [ollamaMode, setOllamaMode] = useState<'local' | 'cloud'>('local')
  const [opencodeMode, setOpencodeMode] = useState<'local' | 'cloud'>('local')
  const [anthropicMode, setAnthropicMode] = useState<'local' | 'cloud'>('local')
  const [nvidiaMode, setNvidiaModeState] = useState<'cloud' | 'self-hosted'>('cloud')
  const [nvidiaTestResult, setNvidiaTestResult] = useState<NvidiaTestResult | null>(null)
  const [connection, setConnection] = useState<{ connected: boolean; models: number | null } | null>(null)
  const setNvidiaMode = (value: 'cloud' | 'self-hosted') => {
    setNvidiaModeState(value)
    setNvidiaTestResult(null)
    setConnection(null)
  }
  const [installed, setInstalled] = useState(false)
  const [models, setModels] = useState<ProviderModel[]>([])
  const [catalogLoading, setCatalogLoading] = useState(false)
  const [catalog, setCatalog] = useState<{ loaded: boolean; error: ApiError | null }>({ loaded: false, error: null })
  const intents = useRef(new Map<string, MutationIntent>())
  const mutationRevision = useRef(0)

  async function reload(signal?: AbortSignal) {
    try {
      const state = await inspectProvider(client, provider, signal)
      if (signal?.aborted) return
      setLoad({ status: 'loaded', state })
      if (state.enabled !== null) setEnabled(state.enabled)
      if (provider === 'google-antigravity' && typeof state.extra.risk_acknowledged_at === 'string' && state.extra.risk_acknowledged_at.trim().length > 0) setRiskAcknowledged(true)
      if (provider === 'omniroute' && typeof state.extra.base_url === 'string') setBaseUrl(state.extra.base_url)
      if (provider === 'ollama' && typeof state.extra.base_url === 'string') {
        setBaseUrl(state.extra.base_url)
        try { setOllamaMode(new URL(state.extra.base_url).hostname.toLowerCase().endsWith('ollama.com') ? 'cloud' : 'local') } catch { setOllamaMode('local') }
      }
      if (provider === 'opencode' && typeof state.extra.base_url === 'string') {
        setBaseUrl(state.extra.base_url)
        try { setOpencodeMode(new URL(state.extra.base_url).hostname.toLowerCase().endsWith('opencode.ai') ? 'cloud' : 'local') } catch { setOpencodeMode('local') }
      }
      if (provider === 'anthropic') {
        if (typeof state.extra.base_url === 'string' && state.extra.base_url) {
          setBaseUrl(state.extra.base_url)
          try { setAnthropicMode(new URL(state.extra.base_url).hostname.toLowerCase().endsWith('anthropic.com') ? 'cloud' : 'local') } catch { setAnthropicMode('local') }
        } else if (state.enabled !== null && state.extra.has_secret === true) {
          setAnthropicMode('cloud')
          setBaseUrl('https://api.anthropic.com')
        }
      }
      if (provider === 'nvidia' && typeof state.extra.base_url === 'string') {
        setBaseUrl(state.extra.base_url)
        try { setNvidiaMode(new URL(state.extra.base_url).hostname.toLowerCase().endsWith('nvidia.com') ? 'cloud' : 'self-hosted') } catch { setNvidiaMode('self-hosted') }
      }
    } catch (error: unknown) {
      if (signal?.aborted || (error instanceof DOMException && error.name === 'AbortError')) return
      const apiError = toApiError(error)
      setLoad(apiError.status === 404 ? { status: 'loaded', state: { provider, enabled: null, extra: {} } } : { status: 'unavailable', error: apiError })
    }
  }

  useEffect(() => {
    const controller = new AbortController()
    inspectProvider(client, provider, controller.signal).then((state) => {
      if (controller.signal.aborted || mutationRevision.current > 0) return
      setLoad({ status: 'loaded', state })
      if (state.enabled !== null) setEnabled(state.enabled)
      if (provider === 'google-antigravity' && typeof state.extra.risk_acknowledged_at === 'string' && state.extra.risk_acknowledged_at.trim().length > 0) setRiskAcknowledged(true)
      if (provider === 'omniroute' && typeof state.extra.base_url === 'string') setBaseUrl(state.extra.base_url)
      if (provider === 'ollama' && typeof state.extra.base_url === 'string') {
        setBaseUrl(state.extra.base_url)
        try { setOllamaMode(new URL(state.extra.base_url).hostname.toLowerCase().endsWith('ollama.com') ? 'cloud' : 'local') } catch { setOllamaMode('local') }
      }
      if (provider === 'opencode' && typeof state.extra.base_url === 'string') {
        setBaseUrl(state.extra.base_url)
        try { setOpencodeMode(new URL(state.extra.base_url).hostname.toLowerCase().endsWith('opencode.ai') ? 'cloud' : 'local') } catch { setOpencodeMode('local') }
      }
      if (provider === 'anthropic') {
        if (typeof state.extra.base_url === 'string' && state.extra.base_url) {
          setBaseUrl(state.extra.base_url)
          try { setAnthropicMode(new URL(state.extra.base_url).hostname.toLowerCase().endsWith('anthropic.com') ? 'cloud' : 'local') } catch { setAnthropicMode('local') }
        } else if (state.enabled !== null && state.extra.has_secret === true) {
          setAnthropicMode('cloud')
          setBaseUrl('https://api.anthropic.com')
        }
      }
      if (provider === 'nvidia' && typeof state.extra.base_url === 'string') {
        setBaseUrl(state.extra.base_url)
        try { setNvidiaMode(new URL(state.extra.base_url).hostname.toLowerCase().endsWith('nvidia.com') ? 'cloud' : 'self-hosted') } catch { setNvidiaMode('self-hosted') }
      }
    }).catch((error: unknown) => {
      if (controller.signal.aborted || (error instanceof DOMException && error.name === 'AbortError')) return
      const apiError = toApiError(error)
      setLoad(apiError.status === 404 ? { status: 'loaded', state: { provider, enabled: null, extra: {} } } : { status: 'unavailable', error: apiError })
    })
    return () => controller.abort()
  }, [client, provider])

  useEffect(() => {
    if (provider !== 'omniroute') return
    const controller = new AbortController()
    getOmniRouteInstallationStatus(client, controller.signal).then((result) => { if (result.installed) setInstalled(true) }).catch(() => undefined)
    return () => controller.abort()
  }, [client, provider])

  const catalogRead = useRef(0)
  const intentFor = (key: string) => {
    const existing = intents.current.get(key)
    if (existing) return existing
    const intent = client.createMutationIntent()
    intents.current.set(key, intent)
    return intent
  }
  const canRevoke = load.status === 'loaded' && load.state.enabled === true

  // The models are the point of a custom provider: show what is saved without asking for a click.
  const showsCatalogOnOpen = isCustomProvider(provider) && canRevoke
  useEffect(() => {
    if (!showsCatalogOnOpen) return
    const controller = new AbortController()
    const read = catalogRead.current
    listProviderModels(client, provider, controller.signal)
      .then((items) => {
        // A refresh that started meanwhile knows better than this answer.
        if (controller.signal.aborted || read !== catalogRead.current) return
        setModels(items)
        setCatalog({ loaded: true, error: null })
      })
      .catch(() => undefined)
    return () => controller.abort()
  }, [client, provider, showsCatalogOnOpen])

  const requiresApiKey =
    !isCustomProvider(provider) &&
    provider !== 'omniroute' &&
    provider !== 'openai-codex' &&
    provider !== 'google-antigravity' &&
    !(provider === 'ollama' && ollamaMode === 'local') &&
    !(provider === 'opencode' && opencodeMode === 'local') &&
    !(provider === 'anthropic' && anthropicMode === 'local') &&
    !(provider === 'nvidia' && (nvidiaMode === 'self-hosted' || canRevoke))

  async function configure(event?: FormEvent<HTMLFormElement>) {
    event?.preventDefault()
    if (action.pending || (!apiKey && requiresApiKey) || bootstrap.status === 'missing_csrf') return
    mutationRevision.current += 1
    setAction({ pending: true, error: null, kind: 'configure' })
    try {
      const state = await configureProvider(
        client,
        provider,
        {
          apiKey,
          enabled,
          ...(provider === 'omniroute' || provider === 'ollama' || provider === 'opencode' || provider === 'nvidia' || provider === 'anthropic' ? { baseUrl } : {}),
          ...(provider === 'google-antigravity' ? { riskAcknowledged } : {}),
        },
        intentFor('configure'),
      )
      intents.current.delete('configure')
      setLoad({ status: 'loaded', state })
      setApiKey('')
      if ((provider === 'omniroute' || provider === 'ollama' || provider === 'opencode' || provider === 'anthropic' || provider === 'openai-codex' || provider === 'google-antigravity') && state.enabled === true) {
        try {
          await refreshProviderModels(client, provider, intentFor('refresh'))
          intents.current.delete('refresh')
          await loadModels()
        } catch (refreshError) {
          setModels([])
          setCatalog({ loaded: true, error: toApiError(refreshError) })
        }
      }
      setAction({ pending: false, error: null, kind: null })
    } catch (error) {
      setAction({ pending: false, error: toApiError(error), kind: 'configure' })
    }
  }

  async function revoke() {
    if (action.pending || !canRevoke || bootstrap.status === 'missing_csrf') return
    mutationRevision.current += 1
    setAction({ pending: true, error: null, kind: 'revoke' })
    try {
      const state = await revokeProvider(client, provider, intentFor('revoke'))
      intents.current.delete('revoke')
      setLoad({ status: 'loaded', state }); setApiKey('')
      setAction({ pending: false, error: null, kind: null })
    } catch (error) { setAction({ pending: false, error: toApiError(error), kind: 'revoke' }) }
  }

  async function loadModels() {
    catalogRead.current += 1
    setCatalogLoading(true)
    try { setModels(await listProviderModels(client, provider)); setCatalog({ loaded: true, error: null }) }
    catch (error) { setModels([]); setCatalog({ loaded: true, error: toApiError(error) }) }
    finally { setCatalogLoading(false) }
  }

  async function refreshModels() {
    if (action.pending || !canRevoke || bootstrap.status === 'missing_csrf') return
    setAction({ pending: true, error: null, kind: 'refresh' })
    try { await refreshProviderModels(client, provider, intentFor('refresh')); intents.current.delete('refresh'); await loadModels(); setAction({ pending: false, error: null, kind: null }) }
    catch (error) { setAction({ pending: false, error: toApiError(error), kind: 'refresh' }) }
  }

  async function setFavorite(model: ProviderModel) {
    if (action.pending || bootstrap.status === 'missing_csrf') return
    setAction({ pending: true, error: null, kind: 'favorite' })
    try {
      const key = `favorite:${model.model_id}`
      const updated = await setProviderModelFavorite(client, provider, model.model_id, !model.is_favorite, intentFor(key))
      intents.current.delete(key); setModels((current) => current.map((item) => item.model_id === updated.model_id ? updated : item)); setAction({ pending: false, error: null, kind: null })
    } catch (error) { setAction({ pending: false, error: toApiError(error), kind: 'favorite' }) }
  }

  async function addCustomModel(modelId: string, outputModalities?: ModelOutputModality[]): Promise<boolean> {
    if (action.pending || !canRevoke || bootstrap.status === 'missing_csrf') return false
    setAction({ pending: true, error: null, kind: 'custom-model' })
    try {
      const key = `custom-model:add:${modelId}`
      await addProviderCustomModel(client, provider, modelId, undefined, intentFor(key), outputModalities)
      intents.current.delete(key)
      await loadModels()
      setAction({ pending: false, error: null, kind: null })
      return true
    } catch (error) { setAction({ pending: false, error: toApiError(error), kind: 'custom-model' }); return false }
  }

  async function removeCustomModel(modelId: string): Promise<boolean> {
    if (action.pending || !canRevoke || bootstrap.status === 'missing_csrf') return false
    setAction({ pending: true, error: null, kind: 'custom-model' })
    try {
      const key = `custom-model:remove:${modelId}`
      await removeProviderCustomModel(client, provider, modelId, intentFor(key))
      intents.current.delete(key)
      await loadModels()
      setAction({ pending: false, error: null, kind: null })
      return true
    } catch (error) { setAction({ pending: false, error: toApiError(error), kind: 'custom-model' }); return false }
  }

  async function testConnection() {
    if (action.pending || bootstrap.status === 'missing_csrf') return
    setAction({ pending: true, error: null, kind: 'test' })
    try {
      if (provider === 'nvidia') {
        const result = await testNvidiaConnection(client, { apiKey, baseUrl }, intentFor('test'))
        intents.current.delete('test')
        setNvidiaTestResult(result)
        setConnection({ connected: result.reachable && result.authenticated, models: result.model_count })
      } else {
        const result = await (
          provider === 'ollama'
            ? testOllamaConnection(client, { apiKey, baseUrl }, intentFor('test'))
            : provider === 'opencode'
              ? testOpenCodeConnection(client, { apiKey, baseUrl }, intentFor('test'))
              : provider === 'anthropic'
                ? testAnthropicConnection(client, { apiKey, baseUrl }, intentFor('test'))
                : testOmniRouteConnection(client, { apiKey, baseUrl }, intentFor('test'))
        )
        intents.current.delete('test')
        setConnection({ connected: true, models: result.models_available })
      }
      setAction({ pending: false, error: null, kind: null })
    } catch (error) {
      setNvidiaTestResult(null)
      setConnection(null)
      setAction({ pending: false, error: toApiError(error), kind: 'test' })
    }
  }

  async function install() {
    if (action.pending || provider !== 'omniroute' || bootstrap.status === 'missing_csrf') return
    setAction({ pending: true, error: null, kind: 'install' })
    try { await installOmniRoute(client, intentFor('install')); intents.current.delete('install'); setInstalled(true); setAction({ pending: false, error: null, kind: null }) }
    catch (error) { setAction({ pending: false, error: toApiError(error), kind: 'install' }) }
  }

  return {
    load, action, apiKey, setApiKey, baseUrl, setBaseUrl, enabled, setEnabled, riskAcknowledged, setRiskAcknowledged,
    ollamaMode, setOllamaMode, opencodeMode, setOpencodeMode, anthropicMode, setAnthropicMode, nvidiaMode, setNvidiaMode, nvidiaTestResult,
    connection, installed, models, catalog, catalogLoading, canRevoke, requiresApiKey,
    reload: () => reload(), configure, revoke, refreshModels, loadModels, setFavorite, addCustomModel, removeCustomModel, testConnection, install,
  }
}

export function toApiError(error: unknown): ApiError {
  if (error instanceof ApiError) return error
  return new ApiError({ status: 0, code: 'request_failed', category: 'INTERNAL', messageKey: 'request_failed', retryable: false })
}
