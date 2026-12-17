import { createBrowserApiClient, type ApiClient, type MutationIntent } from './client'
import { invalidResponseError } from './errors'

export const PROVIDER_NAMES = ['openai', 'openai-codex', 'anthropic', 'google-antigravity', 'openrouter', 'nvidia', 'opencode', 'omniroute', 'ollama'] as const
export type ProviderName = (typeof PROVIDER_NAMES)[number]
export const AUTO_PROVIDER = 'auto' as const
export const AUTO_MODEL_ID = 'auto' as const
export type SelectionProvider = ProviderName | typeof AUTO_PROVIDER

export const EFFORT_LEVELS = ['low', 'medium', 'high', 'xhigh', 'max', 'ultra'] as const
export type EffortLevel = (typeof EFFORT_LEVELS)[number]

/**
 * The gateway (`src/agentos/api/gateway.py` `_provider_public`) strips any field
 * whose name contains api_key/secret/token/password/credential (case-insensitive)
 * from every provider response, but the remaining shape is otherwise whatever the
 * concrete `ProviderConfigurationApplication` adapter returns. The current
 * Provider Settings UI uses the production-composed adapter, but only
 * `provider`/`enabled` are documented as safe to assume (BACKEND_CAPABILITY_MATRIX.md);
 * every other field is kept as opaque, unlabeled technical detail, never as a
 * trusted UI label — and is deliberately never rendered by `ProviderSettingsPage`.
 */
export type ProviderPublicState = {
  provider: ProviderName | null
  enabled: boolean | null
  extra: Record<string, unknown>
}

export type ConfigureProviderInput = {
  apiKey: string
  enabled?: boolean
  baseUrl?: string
  riskAcknowledged?: boolean
}

export type ProviderApiKeyState = {
  id: number
  label: string | null
  position: number
  status: 'active' | 'cooldown' | 'exhausted'
  cooldownUntil: string | null
}

export type ProviderApiKey = ProviderApiKeyState

export type NvidiaTestResult = {
  reachable: boolean
  authenticated: boolean
  model_count: number
  connected?: boolean
  models_available?: number | null
  base_url?: string | null
}

export type ProviderModel = {
  provider: ProviderName
  model_id: string
  display_name: string
  context_window: number | null
  capabilities: string[]
  input_modalities: string[]
  output_modalities: string[]
  pricing: { input_per_million: string | null; output_per_million: string | null } | null
  is_favorite: boolean
  is_custom: boolean
  refreshed_at: string | null
  route_kind: 'model' | 'auto'
  supported_efforts?: EffortLevel[]
  default_effort?: EffortLevel | null
}

function providerPath(provider: ProviderName | string): string {
  return `/v1/providers/${encodeURIComponent(provider)}`
}

function providerKeysPath(provider: ProviderName | string): string {
  return `${providerPath(provider)}/keys`
}

function isApiClient(value: unknown): value is ApiClient {
  return typeof value === 'object' && value !== null && 'request' in value && typeof (value as ApiClient).request === 'function'
}

export function listProviderKeys(client: ApiClient, provider: ProviderName, signal?: AbortSignal): Promise<ProviderApiKeyState[]> {
  return client.request({
    path: providerKeysPath(provider), signal,
    parse: (value) => {
      if (!Array.isArray(value)) throw invalidResponseError()
      return value.map(parseProviderApiKeyState)
    },
  })
}

export function addProviderKey(client: ApiClient, provider: ProviderName, input: { apiKey: string; label?: string }, intent = client.createMutationIntent()): Promise<ProviderApiKeyState> {
  return client.request({
    path: providerKeysPath(provider), method: 'POST', intent,
    body: { api_key: input.apiKey, ...(input.label ? { label: input.label } : {}) },
    parse: parseProviderApiKeyState,
  })
}

export function renameProviderKey(client: ApiClient, provider: ProviderName, keyId: number, label: string | null, intent = client.createMutationIntent()): Promise<ProviderApiKeyState> {
  return client.request({
    path: `${providerKeysPath(provider)}/${keyId}`, method: 'PATCH', intent,
    body: { label },
    parse: parseProviderApiKeyState,
  })
}

export function removeProviderKey(client: ApiClient, provider: ProviderName, keyId: number, intent = client.createMutationIntent()): Promise<void> {
  return client.request({
    path: `${providerKeysPath(provider)}/${keyId}`, method: 'DELETE', intent,
    parse: () => undefined,
  })
}

export function activateProviderApiKey(
  clientOrProvider: ApiClient | ProviderName | string,
  providerOrKeyId: ProviderName | string | number,
  keyIdOrIntent?: number | MutationIntent,
  maybeIntent?: MutationIntent,
): Promise<ProviderApiKeyState> {
  const hasClient = isApiClient(clientOrProvider)
  const client = hasClient ? clientOrProvider : createBrowserApiClient()
  const provider = String(hasClient ? providerOrKeyId : clientOrProvider)
  const keyId = Number(hasClient ? keyIdOrIntent : providerOrKeyId)
  const intent = (hasClient ? maybeIntent : (keyIdOrIntent as MutationIntent | undefined)) ?? client.createMutationIntent()
  return client.request({
    path: `${providerKeysPath(provider)}/${keyId}:activate`,
    method: 'POST',
    intent,
    parse: parseProviderApiKeyState,
  })
}

export const activateProviderKey = activateProviderApiKey

export function reorderProviderKeys(client: ApiClient, provider: ProviderName, orderedIds: number[], intent = client.createMutationIntent()): Promise<ProviderApiKeyState[]> {
  return client.request({
    path: `${providerKeysPath(provider)}:reorder`, method: 'PUT', intent,
    body: { ordered_ids: orderedIds },
    parse: (value) => {
      if (!Array.isArray(value)) throw invalidResponseError()
      return value.map(parseProviderApiKeyState)
    },
  })
}

export function setProviderKeyCooldownSeconds(client: ApiClient, provider: ProviderName, seconds: number, intent = client.createMutationIntent()): Promise<ProviderPublicState> {
  return client.request({
    path: `${providerKeysPath(provider)}:cooldown`, method: 'PUT', intent,
    body: { seconds },
    parse: parseProviderPublicState,
  })
}

function parseProviderApiKeyState(value: unknown): ProviderApiKeyState {
  const data = record(value)
  if (!Number.isInteger(data.id)) throw invalidResponseError()
  if (data.status !== 'active' && data.status !== 'cooldown' && data.status !== 'exhausted') throw invalidResponseError()
  if (!Number.isInteger(data.position) || (data.position as number) < 0) throw invalidResponseError()
  return {
    id: data.id as number,
    label: nullableString(data.label),
    position: data.position as number,
    status: data.status,
    cooldownUntil: nullableString(data.cooldown_until),
  }
}

export function configureProvider(
  client: ApiClient,
  provider: ProviderName,
  input: ConfigureProviderInput,
  intent = client.createMutationIntent(),
): Promise<ProviderPublicState> {
  return client.request({
    path: providerPath(provider),
    method: 'PUT',
    body: {
      api_key: input.apiKey,
      ...(input.enabled === undefined ? {} : { enabled: input.enabled }),
      ...(input.baseUrl === undefined ? {} : { base_url: input.baseUrl }),
      ...(input.riskAcknowledged === undefined ? {} : { risk_acknowledged: input.riskAcknowledged }),
    },
    intent,
    parse: parseProviderPublicState,
  })
}

export type OmniRouteConnection = { connected: true; models_available: number | null; base_url: string | null }
export type OmniRouteRuntime = { state: 'stopped' | 'starting' | 'ready' | 'failed' | 'external'; ownership: 'agentos' | 'external' | null; auto_start: boolean; failure: string | null }

function parseOmniRouteRuntime(value: unknown): OmniRouteRuntime {
  const data = record(value)
  if (!['stopped', 'starting', 'ready', 'failed', 'external'].includes(String(data.state))) throw invalidResponseError()
  if (data.ownership !== 'agentos' && data.ownership !== 'external' && data.ownership !== null) throw invalidResponseError()
  if (typeof data.auto_start !== 'boolean') throw invalidResponseError()
  return { state: data.state as OmniRouteRuntime['state'], ownership: data.ownership, auto_start: data.auto_start, failure: typeof data.failure === 'string' ? data.failure : null }
}

export function getOmniRouteRuntime(client: ApiClient, signal?: AbortSignal): Promise<OmniRouteRuntime> {
  return client.request({ path: `${providerPath('omniroute')}/runtime`, signal, parse: parseOmniRouteRuntime })
}

export function setOmniRouteAutoStart(client: ApiClient, autoStart: boolean, intent = client.createMutationIntent()): Promise<OmniRouteRuntime> {
  return client.request({ path: `${providerPath('omniroute')}/runtime`, method: 'PUT', body: { auto_start: autoStart }, intent, parse: parseOmniRouteRuntime })
}

export function controlOmniRoute(client: ApiClient, action: 'start' | 'stop' | 'restart', intent = client.createMutationIntent()): Promise<OmniRouteRuntime> {
  return client.request({ path: `${providerPath('omniroute')}/runtime/actions`, method: 'POST', body: { action }, intent, parse: parseOmniRouteRuntime })
}

export function installOmniRoute(client: ApiClient, intent = client.createMutationIntent()): Promise<{ installed: true; next_step: 'omniroute' }> {
  return client.request({
    path: `${providerPath('omniroute')}/install`, method: 'POST', intent,
    parse: (value) => {
      const data = record(value)
      if (data.installed !== true || data.next_step !== 'omniroute') throw invalidResponseError()
      return { installed: true, next_step: 'omniroute' }
    },
  })
}

export function getOmniRouteInstallationStatus(client: ApiClient, signal?: AbortSignal): Promise<{ installed: boolean }> {
  return client.request({
    path: `${providerPath('omniroute')}/install`, signal,
    parse: (value) => {
      const data = record(value)
      if (typeof data.installed !== 'boolean') throw invalidResponseError()
      return { installed: data.installed }
    },
  })
}

export function testOmniRouteConnection(
  client: ApiClient,
  input: { apiKey: string; baseUrl: string },
  intent = client.createMutationIntent(),
): Promise<OmniRouteConnection> {
  return client.request({
    path: `${providerPath('omniroute')}/test`, method: 'POST', intent,
    body: { api_key: input.apiKey, base_url: input.baseUrl },
    parse: (value) => {
      const data = record(value)
      if (data.connected !== true) throw invalidResponseError()
      return { connected: true, models_available: data.models_available === null ? null : nonNegativeInteger(data.models_available), base_url: nullableString(data.base_url) }
    },
  })
}

export function testOllamaConnection(
  client: ApiClient,
  input: { apiKey: string; baseUrl: string },
  intent = client.createMutationIntent(),
): Promise<OmniRouteConnection> {
  return client.request({
    path: `${providerPath('ollama')}/test`, method: 'POST', intent,
    body: { api_key: input.apiKey, base_url: input.baseUrl },
    parse: (value) => {
      const data = record(value)
      if (data.connected !== true) throw invalidResponseError()
      return { connected: true, models_available: data.models_available === null ? null : nonNegativeInteger(data.models_available), base_url: nullableString(data.base_url) }
    },
  })
}

export function testOpenCodeConnection(
  client: ApiClient,
  input: { apiKey: string; baseUrl: string },
  intent = client.createMutationIntent(),
): Promise<OmniRouteConnection> {
  return client.request({
    path: `${providerPath('opencode')}/test`, method: 'POST', intent,
    body: { api_key: input.apiKey, base_url: input.baseUrl },
    parse: (value) => {
      const data = record(value)
      if (data.connected !== true) throw invalidResponseError()
      return { connected: true, models_available: data.models_available === null ? null : nonNegativeInteger(data.models_available), base_url: nullableString(data.base_url) }
    },
  })
}

export function testAnthropicConnection(
  client: ApiClient,
  input: { apiKey: string; baseUrl: string },
  intent = client.createMutationIntent(),
): Promise<OmniRouteConnection> {
  return client.request({
    path: `${providerPath('anthropic')}/test`, method: 'POST', intent,
    body: { api_key: input.apiKey, base_url: input.baseUrl },
    parse: (value) => {
      const data = record(value)
      if (data.connected !== true) throw invalidResponseError()
      return { connected: true, models_available: data.models_available === null ? null : nonNegativeInteger(data.models_available), base_url: nullableString(data.base_url) }
    },
  })
}

function parseNvidiaTestResult(value: unknown): NvidiaTestResult {
  const data = record(value)
  if (typeof data.reachable === 'boolean') {
    const reachable = data.reachable
    const authenticated = typeof data.authenticated === 'boolean' ? data.authenticated : true
    const modelCount =
      typeof data.model_count === 'number' && Number.isInteger(data.model_count) && data.model_count >= 0
        ? data.model_count
        : typeof data.models_available === 'number' && Number.isInteger(data.models_available) && data.models_available >= 0
          ? data.models_available
          : 0
    return {
      reachable,
      authenticated,
      model_count: modelCount,
      connected: typeof data.connected === 'boolean' ? data.connected : reachable && authenticated,
      models_available: data.models_available === null ? null : modelCount,
      base_url: nullableString(data.base_url),
    }
  }
  if (data.connected === true) {
    const modelsAvailable = data.models_available === null ? null : nonNegativeInteger(data.models_available)
    const modelCount = typeof data.model_count === 'number' ? nonNegativeInteger(data.model_count) : (modelsAvailable ?? 0)
    return {
      reachable: true,
      authenticated: typeof data.authenticated === 'boolean' ? data.authenticated : true,
      model_count: modelCount,
      connected: true,
      models_available: modelsAvailable,
      base_url: nullableString(data.base_url),
    }
  }
  throw invalidResponseError()
}

export function testNvidiaConnection(
  clientOrInput: ApiClient | { apiKey?: string; baseUrl?: string },
  inputOrIntent?: { apiKey?: string; baseUrl?: string } | MutationIntent,
  maybeIntent?: MutationIntent,
): Promise<NvidiaTestResult> {
  const hasClient = isApiClient(clientOrInput)
  const client = hasClient ? clientOrInput : createBrowserApiClient()
  const input = (hasClient ? inputOrIntent : clientOrInput) as { apiKey?: string; baseUrl?: string }
  const intent = (hasClient ? maybeIntent : (inputOrIntent as MutationIntent | undefined)) ?? client.createMutationIntent()
  return client.request({
    path: `${providerPath('nvidia')}/test`,
    method: 'POST',
    intent,
    body: {
      ...(input.apiKey !== undefined ? { api_key: input.apiKey } : {}),
      ...(input.baseUrl !== undefined && input.baseUrl !== '' ? { base_url: input.baseUrl } : {}),
    },
    parse: parseNvidiaTestResult,
  })
}

export type CodexCliStatus = {
  installed: boolean
  version: string | null
  supported: boolean
  authenticated: boolean
  login_command: string
}

function parseCodexCliStatus(value: unknown): CodexCliStatus {
  const data = record(value)
  if (typeof data.installed !== 'boolean') throw invalidResponseError()
  if (typeof data.supported !== 'boolean') throw invalidResponseError()
  if (typeof data.authenticated !== 'boolean') throw invalidResponseError()
  return {
    installed: data.installed,
    version: nullableString(data.version),
    supported: data.supported,
    authenticated: data.authenticated,
    login_command: typeof data.login_command === 'string' && data.login_command.length > 0 ? data.login_command : 'codex login',
  }
}

export function getCodexCliStatus(client: ApiClient, signal?: AbortSignal): Promise<CodexCliStatus> {
  return client.request({
    path: `${providerPath('openai-codex')}/status`,
    signal,
    parse: parseCodexCliStatus,
  })
}

export type AntigravityCliStatus = {
  installed: boolean
  version: string | null
  supported: boolean
  authenticated: boolean
  login_command: string
}

function parseAntigravityCliStatus(value: unknown): AntigravityCliStatus {
  const data = record(value)
  if (typeof data.installed !== 'boolean') throw invalidResponseError()
  if (typeof data.supported !== 'boolean') throw invalidResponseError()
  if (typeof data.authenticated !== 'boolean') throw invalidResponseError()
  return {
    installed: data.installed,
    version: nullableString(data.version),
    supported: data.supported,
    authenticated: data.authenticated,
    login_command: typeof data.login_command === 'string' && data.login_command.length > 0 ? data.login_command : 'agy',
  }
}

export function getAntigravityCliStatus(client: ApiClient, signal?: AbortSignal): Promise<AntigravityCliStatus> {
  return client.request({
    path: `${providerPath('google-antigravity')}/status`,
    signal,
    parse: parseAntigravityCliStatus,
  })
}

export type ClaudeCliStatus = {
  installed: boolean
  version: string | null
  supported: boolean
  authenticated: boolean
  login_command: string
  update_command: string
  validated_range: string | null
}

function parseClaudeCliStatus(value: unknown): ClaudeCliStatus {
  const data = record(value)
  if (typeof data.installed !== 'boolean') throw invalidResponseError()
  if (typeof data.supported !== 'boolean') throw invalidResponseError()
  if (typeof data.authenticated !== 'boolean') throw invalidResponseError()
  return {
    installed: data.installed,
    version: nullableString(data.version),
    supported: data.supported,
    authenticated: data.authenticated,
    login_command:
      typeof data.login_command === 'string' && data.login_command.length > 0
        ? data.login_command
        : 'claude login',
    update_command:
      typeof data.update_command === 'string' && data.update_command.length > 0
        ? data.update_command
        : 'claude update',
    validated_range: nullableString(data.validated_range),
  }
}

export function getClaudeCliStatus(client: ApiClient, signal?: AbortSignal): Promise<ClaudeCliStatus> {
  return client.request({
    path: '/v1/providers/claude-cli/status',
    signal,
    parse: parseClaudeCliStatus,
  })
}

export type ClaudeCliUpdateResult = {
  exitCode: number | null
  previousVersion: string | null
  version: string | null
  updated: boolean
  supported: boolean
  outputTail: string
  status: ClaudeCliStatus
}

function parseClaudeCliUpdateResult(value: unknown): ClaudeCliUpdateResult {
  const data = record(value)
  if (typeof data.supported !== 'boolean') throw invalidResponseError()
  return {
    exitCode: typeof data.exit_code === 'number' ? data.exit_code : null,
    previousVersion: nullableString(data.previous_version),
    version: nullableString(data.version),
    updated: data.updated === true,
    supported: data.supported,
    outputTail: typeof data.output_tail === 'string' ? data.output_tail : '',
    status: parseClaudeCliStatus(data.status),
  }
}

/** Runs `claude update` on this machine; an outdated CLI makes Orin fall back to the text protocol. */
export function updateClaudeCli(client: ApiClient, intent = client.createMutationIntent()): Promise<ClaudeCliUpdateResult> {
  return client.request({
    path: '/v1/providers/claude-cli/update',
    method: 'POST',
    intent,
    timeoutMs: 330_000,
    parse: parseClaudeCliUpdateResult,
  })
}

export type OnboardingStatus = {
  has_configured_provider: boolean
  configured_providers: string[]
  available_clis: string[]
  shared_pool_available?: boolean
}

export function getOnboardingStatus(client: ApiClient, signal?: AbortSignal): Promise<OnboardingStatus> {
  return client.request({
    path: '/v1/onboarding/status',
    signal,
    parse: (value) => {
      const data = record(value)
      if (typeof data.has_configured_provider !== 'boolean') throw invalidResponseError()
      return {
        has_configured_provider: data.has_configured_provider,
        configured_providers: Array.isArray(data.configured_providers)
          ? data.configured_providers.filter((item): item is string => typeof item === 'string')
          : [],
        available_clis: Array.isArray(data.available_clis)
          ? data.available_clis.filter((item): item is string => typeof item === 'string')
          : [],
        shared_pool_available: data.shared_pool_available === true,
      }
    },
  })
}

export function inspectProvider(client: ApiClient, provider: ProviderName, signal?: AbortSignal): Promise<ProviderPublicState> {
  return client.request({
    path: providerPath(provider),
    signal,
    parse: parseProviderPublicState,
  })
}

export function revokeProvider(
  client: ApiClient,
  provider: ProviderName,
  intent = client.createMutationIntent(),
): Promise<ProviderPublicState> {
  return client.request({
    path: providerPath(provider),
    method: 'DELETE',
    intent,
    parse: parseProviderPublicState,
  })
}

export function listProviderModels(client: ApiClient, provider: ProviderName, signal?: AbortSignal): Promise<ProviderModel[]> {
  return client.request({
    path: `${providerPath(provider)}/models`,
    signal,
    parse: (value) => {
      const data = record(value)
      if (!Array.isArray(data.items)) throw invalidResponseError()
      return data.items.map(parseProviderModel)
    },
  })
}

export function refreshProviderModels(client: ApiClient, provider: ProviderName, intent = client.createMutationIntent()): Promise<{ count: number; refreshed_at: string | null }> {
  return client.request({
    path: `${providerPath(provider)}/models:refresh`, method: 'POST', intent,
    parse: (value) => {
      const data = record(value)
      if (!Number.isInteger(data.count) || (data.count as number) < 0) throw invalidResponseError()
      return { count: data.count as number, refreshed_at: nullableString(data.refreshed_at) }
    },
  })
}

export function setProviderModelFavorite(client: ApiClient, provider: ProviderName, modelId: string, favorite: boolean, intent = client.createMutationIntent()): Promise<ProviderModel> {
  return client.request({
    path: `${providerPath(provider)}/favorites/${encodeURIComponent(modelId)}`,
    method: favorite ? 'PUT' : 'DELETE', intent, parse: parseProviderModel,
  })
}

export type ModelOutputModality = 'text' | 'image' | 'audio' | 'video'

export function addProviderCustomModel(
  client: ApiClient,
  provider: ProviderName,
  modelId: string,
  displayName?: string,
  intent = client.createMutationIntent(),
  outputModalities?: ModelOutputModality[],
): Promise<ProviderModel> {
  return client.request({
    path: `${providerPath(provider)}/models`, method: 'POST', intent,
    body: {
      model_id: modelId,
      ...(displayName ? { display_name: displayName } : {}),
      ...(outputModalities && outputModalities.length > 0 ? { output_modalities: outputModalities } : {}),
    },
    parse: parseProviderModel,
  })
}

export function removeProviderCustomModel(client: ApiClient, provider: ProviderName, modelId: string, intent = client.createMutationIntent()): Promise<void> {
  return client.request({
    path: `${providerPath(provider)}/custom-models/${encodeURIComponent(modelId)}`,
    method: 'DELETE', intent, parse: () => undefined,
  })
}

/**
 * The model chosen to perform visual reading (`src/agentos/reading/selection.py`)
 * when the turn's own model cannot see an attachment. `mode: 'automatic'` means
 * nothing is stored and the worker picks at turn time (own provider, then a
 * local Ollama, then anything else); `'manual'` means `provider`/`modelId` are
 * both present and override that choice.
 */
export const MEDIA_PROVIDER_NAMES = [
  ...PROVIDER_NAMES,
  'local_sidecar',
  'groq',
  'elevenlabs',
  'deepgram',
  'cartesia',
] as const
export type MediaProviderName = (typeof MEDIA_PROVIDER_NAMES)[number]
export type VisionModelSetting = { provider: MediaProviderName | null; modelId: string | null; mode: 'automatic' | 'manual' }
export type MediaModality = 'image' | 'audio' | 'stt' | 'video'

export type VoiceHardwareDiagnostic = {
  gpu_available: boolean
  gpu_name: string | null
  free_vram_gb: number
  free_ram_gb: number
  cpu_idle_percent: number
  recommended_tts_provider: string
  recommended_tts_model: string
  recommended_stt_provider: string
  recommended_stt_model: string
  reason: string
}

export function getVoiceHardwareDiagnostic(
  client: ApiClient,
  signal?: AbortSignal,
): Promise<VoiceHardwareDiagnostic> {
  return client.request({
    path: '/v1/live-voice/hardware',
    signal,
    parse: (value) => {
      const data = record(value)
      return {
        gpu_available: Boolean(data.gpu_available),
        gpu_name: typeof data.gpu_name === 'string' ? data.gpu_name : null,
        free_vram_gb: typeof data.free_vram_gb === 'number' ? data.free_vram_gb : 0,
        free_ram_gb: typeof data.free_ram_gb === 'number' ? data.free_ram_gb : 0,
        cpu_idle_percent:
          typeof data.cpu_idle_percent === 'number'
            ? data.cpu_idle_percent
            : typeof data.cpu_Idle_percent === 'number'
              ? data.cpu_Idle_percent
              : 0,
        recommended_tts_provider: typeof data.recommended_tts_provider === 'string' ? data.recommended_tts_provider : 'openai',
        recommended_tts_model: typeof data.recommended_tts_model === 'string' ? data.recommended_tts_model : 'gpt-4o-mini-tts',
        recommended_stt_provider: typeof data.recommended_stt_provider === 'string' ? data.recommended_stt_provider : 'groq',
        recommended_stt_model: typeof data.recommended_stt_model === 'string' ? data.recommended_stt_model : 'whisper-large-v3-turbo',
        reason: typeof data.reason === 'string' ? data.reason : '',
      }
    },
  })
}
export type MediaModelSettings = Record<MediaModality, VisionModelSetting>

export function getVisionModelSetting(client: ApiClient, signal?: AbortSignal): Promise<VisionModelSetting> {
  return client.request({ path: '/v1/settings/vision-model', signal, parse: parseVisionModelSetting })
}

export function setVisionModelSetting(
  client: ApiClient,
  input: { provider: MediaProviderName; modelId: string } | { provider: null; modelId: null },
  intent = client.createMutationIntent(),
): Promise<VisionModelSetting> {
  return client.request({
    path: '/v1/settings/vision-model',
    method: 'PUT',
    body: { provider: input.provider, model_id: input.modelId },
    intent,
    parse: parseVisionModelSetting,
  })
}

export function getMediaModelSettings(client: ApiClient, signal?: AbortSignal): Promise<MediaModelSettings> {
  return client.request({
    path: '/v1/settings/media-models',
    signal,
    parse: (value) => {
      const data = record(value)
      return {
        image: parseVisionModelSetting(data.image),
        audio: parseVisionModelSetting(data.audio),
        stt: data.stt ? parseVisionModelSetting(data.stt) : { provider: null, modelId: null, mode: 'automatic' },
        video: parseVisionModelSetting(data.video),
      }
    },
  })
}

export function setMediaModelSetting(
  client: ApiClient,
  modality: MediaModality,
  input: { provider: MediaProviderName; modelId: string } | { provider: null; modelId: null },
  intent = client.createMutationIntent(),
): Promise<VisionModelSetting> {
  return client.request({
    path: `/v1/settings/media-models/${modality}`,
    method: 'PUT',
    body: { provider: input.provider, model_id: input.modelId },
    intent,
    parse: parseVisionModelSetting,
  })
}

function parseVisionModelSetting(value: unknown): VisionModelSetting {
  const data = record(value)
  if (data.mode !== 'automatic' && data.mode !== 'manual') throw invalidResponseError()
  const provider = MEDIA_PROVIDER_NAMES.includes(data.provider as MediaProviderName) ? (data.provider as MediaProviderName) : null
  return { provider, modelId: nullableString(data.model_id), mode: data.mode }
}

const SENSITIVE_FIELD_TERMS = ['api_key', 'secret', 'token', 'password', 'credential']

function isSensitiveFieldName(name: string): boolean {
  const lowered = name.toLowerCase()
  return SENSITIVE_FIELD_TERMS.some((term) => lowered.includes(term))
}

function parseProviderPublicState(value: unknown): ProviderPublicState {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) throw invalidResponseError()
  const record = value as Record<string, unknown>
  const provider = PROVIDER_NAMES.includes(record.provider as ProviderName) ? record.provider as ProviderName : null
  const enabled = typeof record.enabled === 'boolean' ? record.enabled : null
  const extra: Record<string, unknown> = {}
  for (const [key, item] of Object.entries(record)) {
    if (key === 'provider' || key === 'enabled' || isSensitiveFieldName(key)) continue
    extra[key] = item
  }
  return { provider, enabled, extra }
}

function parseProviderModel(value: unknown): ProviderModel {
  const data = record(value)
  const provider = data.provider
  if (!PROVIDER_NAMES.includes(provider as ProviderName)) throw invalidResponseError()
  return {
    provider: provider as ProviderName,
    model_id: string(data.model_id),
    display_name: string(data.display_name),
    context_window: data.context_window === null ? null : positiveInteger(data.context_window),
    capabilities: stringArray(data.capabilities),
    input_modalities: stringArray(data.input_modalities),
    output_modalities: stringArray(data.output_modalities),
    pricing: parsePricing(data.pricing), is_favorite: data.is_favorite === true,
    is_custom: data.is_custom === true,
    refreshed_at: nullableString(data.refreshed_at),
    route_kind: data.route_kind === 'auto' ? 'auto' : 'model',
    supported_efforts: parseEffortLevels(data.supported_efforts),
    default_effort: parseEffortLevel(data.default_effort),
  }
}

function parseEffortLevel(value: unknown): EffortLevel | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim().toLowerCase()
  return (EFFORT_LEVELS as readonly string[]).includes(normalized) ? (normalized as EffortLevel) : null
}

function parseEffortLevels(value: unknown): EffortLevel[] {
  if (!Array.isArray(value)) return []
  const seen = new Set<EffortLevel>()
  const result: EffortLevel[] = []
  for (const item of value) {
    const level = parseEffortLevel(item)
    if (level && !seen.has(level)) {
      seen.add(level)
      result.push(level)
    }
  }
  return result
}

function parsePricing(value: unknown): ProviderModel['pricing'] {
  if (value === null) return null
  const data = record(value)
  return { input_per_million: nullableString(data.input_per_million), output_per_million: nullableString(data.output_per_million) }
}

function record(value: unknown): Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) throw invalidResponseError()
  return value as Record<string, unknown>
}

function string(value: unknown): string {
  if (typeof value !== 'string' || value.length === 0) throw invalidResponseError()
  return value
}

function nullableString(value: unknown): string | null {
  return value === null || value === undefined ? null : string(value)
}

function positiveInteger(value: unknown): number {
  if (!Number.isInteger(value) || (value as number) < 1) throw invalidResponseError()
  return value as number
}

function nonNegativeInteger(value: unknown): number {
  if (!Number.isInteger(value) || (value as number) < 0) throw invalidResponseError()
  return value as number
}

function stringArray(value: unknown): string[] {
  if (!Array.isArray(value) || value.some((item) => typeof item !== 'string')) throw invalidResponseError()
  return value as string[]
}
