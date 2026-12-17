import type { ApiClient } from './client'

export const LIVE_VOICE_PREVIEW_CONVERSATION_ID = 'voice-preview'

export type EngineDeviceMode = 'auto' | 'cpu'
export type LiveSttEngineId = 'cohere_local' | 'local_sidecar' | 'openai' | 'openrouter' | 'groq'
export type LiveTtsEngineId = 'libra_local' | 'openai' | 'openrouter' | 'kokoro' | 'chatterbox'
export type LocalEngineId = 'cohere_stt' | 'libra_tts' | 'whisper' | 'kokoro' | 'chatterbox'

export type LiveVoiceModel = {
  id: string
  name: string
  vendor: string
  /** Voices this model accepts; empty when the model has no fixed list. */
  voices: string[]
  supportsInstructions: boolean
}

export type EngineInstallStatus = {
  engine: LocalEngineId
  label: string
  installed: boolean
  state: 'idle' | 'running' | 'installed' | 'failed'
  step: string
  message: string
  percent: number
  device: string | null
  deviceMode: EngineDeviceMode
  backendKind: string | null
  sizeHint: string
  sizeHintCpu: string
  sizeHintGpu: string
  gpu: boolean
}

export type DefaultStackInstallStatus = {
  installed: boolean
  state: 'idle' | 'running' | 'installed' | 'failed'
  percent: number
  deviceMode: EngineDeviceMode
  engineDeviceModes?: Partial<Record<LocalEngineId, EngineDeviceMode>>
  sizeHintCpu: string
  sizeHintGpu: string
  sizeHintHybrid?: string
  engines: Partial<Record<LocalEngineId, EngineInstallStatus>>
}

export type DefaultStackStatus = DefaultStackInstallStatus

export type LiveEngineStatus = {
  available: boolean
  reason: string
  modelId: string | null
  device?: string | null
  backendKind?: string | null
  models: LiveVoiceModel[]
  voices: string[]
  defaultVoice?: string | null
  styles?: string[]
  paces?: string[]
  tags?: string[]
  supportsInlineTags?: boolean
  supportsStreaming?: boolean
  normalizationProfile?: string | null
  install?: EngineInstallStatus
  voiceClips?: Array<{ id: string; name: string }>
}

export type LiveVoiceCapabilities = {
  stt: Record<LiveSttEngineId, LiveEngineStatus>
  tts: Record<LiveTtsEngineId, LiveEngineStatus>
  recommendedStt: LiveSttEngineId | 'browser'
  recommendedTts: LiveTtsEngineId | 'browser'
  defaultStack?: DefaultStackInstallStatus
  hardware: { hasCuda: boolean; deviceName: string | null; freeVramGb: number; totalVramGb: number }
}

function record(value: unknown): Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : {}
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []
}

const LOCAL_ENGINE_IDS: readonly LocalEngineId[] = ['cohere_stt', 'libra_tts', 'whisper', 'kokoro', 'chatterbox']

function parseDeviceMode(value: unknown): EngineDeviceMode {
  return typeof value === 'string' && value.trim().toLowerCase() === 'cpu' ? 'cpu' : 'auto'
}

export function parseEngineInstall(value: unknown): EngineInstallStatus {
  const data = record(value)
  const state = data.state === 'running' || data.state === 'installed' || data.state === 'failed' ? data.state : 'idle'
  const engine = LOCAL_ENGINE_IDS.find((id) => id === data.engine) ?? 'whisper'
  const rawPercent = typeof data.percent === 'number' && Number.isFinite(data.percent) ? Math.max(0, Math.min(100, Math.round(data.percent))) : (data.installed === true ? 100 : 0)
  return {
    engine,
    label: typeof data.label === 'string' ? data.label : engine,
    installed: data.installed === true,
    state,
    step: typeof data.step === 'string' ? data.step : '',
    message: typeof data.message === 'string' ? data.message : '',
    percent: rawPercent,
    device: typeof data.device === 'string' ? data.device : null,
    deviceMode: parseDeviceMode(data.device_mode),
    backendKind: typeof data.backend_kind === 'string' ? data.backend_kind : null,
    sizeHint: typeof data.size_hint === 'string' ? data.size_hint : '',
    sizeHintCpu: typeof data.size_hint_cpu === 'string' ? data.size_hint_cpu : '',
    sizeHintGpu: typeof data.size_hint_gpu === 'string' ? data.size_hint_gpu : '',
    gpu: data.gpu === true,
  }
}

export function parseDefaultStackInstall(value: unknown): DefaultStackInstallStatus {
  const data = record(value)
  const state = data.state === 'running' || data.state === 'installed' || data.state === 'failed' ? data.state : 'idle'
  const rawEngines = record(data.engines)
  const engines: Partial<Record<LocalEngineId, EngineInstallStatus>> = {}
  for (const [key, item] of Object.entries(rawEngines)) {
    const id = LOCAL_ENGINE_IDS.find((candidate) => candidate === key)
    if (id) engines[id] = parseEngineInstall(item)
  }
  const rawEngineModes = record(data.engine_device_modes)
  const engineDeviceModes: Partial<Record<LocalEngineId, EngineDeviceMode>> = {}
  for (const [key, item] of Object.entries(rawEngineModes)) {
    const id = LOCAL_ENGINE_IDS.find((candidate) => candidate === key)
    if (id) engineDeviceModes[id] = parseDeviceMode(item)
  }
  const percent =
    typeof data.percent === 'number' && Number.isFinite(data.percent)
      ? Math.max(0, Math.min(100, Math.round(data.percent)))
      : data.installed === true
        ? 100
        : 0
  return {
    installed: data.installed === true,
    state,
    percent,
    deviceMode: parseDeviceMode(data.device_mode),
    engineDeviceModes: Object.keys(engineDeviceModes).length > 0 ? engineDeviceModes : undefined,
    sizeHintCpu: typeof data.size_hint_cpu === 'string' ? data.size_hint_cpu : '',
    sizeHintGpu: typeof data.size_hint_gpu === 'string' ? data.size_hint_gpu : '',
    sizeHintHybrid: typeof data.size_hint_hybrid === 'string' ? data.size_hint_hybrid : undefined,
    engines,
  }
}

function model(value: unknown): LiveVoiceModel | null {
  const data = record(value)
  if (typeof data.id !== 'string' || !data.id) return null
  return {
    id: data.id,
    name: typeof data.name === 'string' && data.name ? data.name : data.id,
    vendor: typeof data.vendor === 'string' ? data.vendor : data.id.split('/')[0] ?? '',
    voices: strings(data.voices),
    supportsInstructions: data.supports_instructions === true,
  }
}

function engine(value: unknown): LiveEngineStatus {
  const data = record(value)
  const clips = Array.isArray(data.voice_clips)
    ? data.voice_clips
        .map(record)
        .filter((clip) => typeof clip.id === 'string')
        .map((clip) => ({ id: String(clip.id), name: typeof clip.name === 'string' ? clip.name : String(clip.id) }))
    : undefined
  return {
    available: data.available === true,
    reason: typeof data.reason === 'string' ? data.reason : '',
    modelId: typeof data.model_id === 'string' ? data.model_id : null,
    device: typeof data.device === 'string' ? data.device : null,
    backendKind: typeof data.backend_kind === 'string' ? data.backend_kind : null,
    models: Array.isArray(data.models) ? data.models.map(model).filter((item): item is LiveVoiceModel => item !== null) : [],
    voices: strings(data.voices),
    defaultVoice: typeof data.default_voice === 'string' ? data.default_voice : null,
    styles: Array.isArray(data.styles) ? strings(data.styles) : undefined,
    paces: Array.isArray(data.paces) ? strings(data.paces) : undefined,
    tags: Array.isArray(data.tags) ? strings(data.tags) : undefined,
    supportsInlineTags: typeof data.supports_inline_tags === 'boolean' ? data.supports_inline_tags : undefined,
    supportsStreaming: typeof data.supports_streaming === 'boolean' ? data.supports_streaming : undefined,
    normalizationProfile: typeof data.normalization_profile === 'string' ? data.normalization_profile : null,
    install: data.install ? parseEngineInstall(data.install) : undefined,
    voiceClips: clips,
  }
}

const EMPTY: LiveEngineStatus = { available: false, reason: '', modelId: null, models: [], voices: [] }

export const UNAVAILABLE_CAPABILITIES: LiveVoiceCapabilities = {
  stt: { cohere_local: EMPTY, local_sidecar: EMPTY, openai: EMPTY, openrouter: EMPTY, groq: EMPTY },
  tts: { libra_local: EMPTY, openai: EMPTY, openrouter: EMPTY, kokoro: EMPTY, chatterbox: EMPTY },
  recommendedStt: 'browser',
  recommendedTts: 'browser',
  defaultStack: {
    installed: false,
    state: 'idle',
    percent: 0,
    deviceMode: 'auto',
    sizeHintCpu: '',
    sizeHintGpu: '',
    engines: {},
  },
  hardware: { hasCuda: false, deviceName: null, freeVramGb: 0, totalVramGb: 0 },
}

const STT_IDS: LiveSttEngineId[] = ['cohere_local', 'local_sidecar', 'openai', 'openrouter', 'groq']
const TTS_IDS: LiveTtsEngineId[] = ['libra_local', 'openai', 'openrouter', 'kokoro', 'chatterbox']

export function parseLiveVoiceCapabilities(value: unknown): LiveVoiceCapabilities {
  const data = record(value)
  const stt = record(data.stt)
  const tts = record(data.tts)
  const hardware = record(data.hardware)
  const recommendedStt = STT_IDS.find((id) => id === data.recommended_stt) ?? 'browser'
  const recommendedTts = TTS_IDS.find((id) => id === data.recommended_tts) ?? 'browser'
  return {
    stt: Object.fromEntries(STT_IDS.map((id) => [id, engine(stt[id])])) as Record<LiveSttEngineId, LiveEngineStatus>,
    tts: Object.fromEntries(TTS_IDS.map((id) => [id, engine(tts[id])])) as Record<LiveTtsEngineId, LiveEngineStatus>,
    recommendedStt,
    recommendedTts,
    defaultStack: data.default_stack
      ? parseDefaultStackInstall(data.default_stack)
      : {
          installed: false,
          state: 'idle',
          percent: 0,
          deviceMode: 'auto',
          sizeHintCpu: '',
          sizeHintGpu: '',
          engines: {},
        },
    hardware: {
      hasCuda: hardware.has_cuda === true,
      deviceName: typeof hardware.device_name === 'string' ? hardware.device_name : null,
      freeVramGb: typeof hardware.free_vram_gb === 'number' ? hardware.free_vram_gb : 0,
      totalVramGb: typeof hardware.total_vram_gb === 'number' ? hardware.total_vram_gb : 0,
    },
  }
}

export function getLiveVoiceCapabilities(client: ApiClient, signal?: AbortSignal): Promise<LiveVoiceCapabilities> {
  return client.request({ path: '/v1/live-voice/capabilities', signal, parse: parseLiveVoiceCapabilities })
}

export function startDefaultStackInstall(
  client: ApiClient,
  deviceMode: EngineDeviceMode = 'auto',
  engineDeviceModes?: Partial<Record<LocalEngineId, EngineDeviceMode>>,
): Promise<DefaultStackInstallStatus> {
  const body: Record<string, unknown> = { device_mode: deviceMode }
  if (engineDeviceModes && Object.keys(engineDeviceModes).length > 0) {
    body.engine_device_modes = engineDeviceModes
  }
  return client.request({
    path: '/v1/live-voice/engines/default-stack/install',
    method: 'POST',
    body,
    expectedStatus: 202,
    intent: client.createMutationIntent(),
    parse: parseDefaultStackInstall,
  })
}

export function getDefaultStackInstall(client: ApiClient, signal?: AbortSignal): Promise<DefaultStackInstallStatus> {
  return client.request({
    path: '/v1/live-voice/engines/default-stack/install',
    signal,
    parse: parseDefaultStackInstall,
  })
}

export function startEngineInstall(
  client: ApiClient,
  engineId: LocalEngineId,
  deviceMode: EngineDeviceMode = 'auto',
): Promise<EngineInstallStatus> {
  return client.request({
    path: `/v1/live-voice/engines/${engineId}/install`,
    method: 'POST',
    body: { device_mode: deviceMode },
    expectedStatus: 202,
    intent: client.createMutationIntent(),
    parse: parseEngineInstall,
  })
}

export function uninstallEngine(client: ApiClient, engineId: LocalEngineId): Promise<EngineInstallStatus & { deleted: boolean }> {
  return client.request({
    path: `/v1/live-voice/engines/${encodeURIComponent(engineId)}`,
    method: 'DELETE',
    expectedStatus: 200,
    intent: client.createMutationIntent(),
    parse: (value) => {
      const data = record(value)
      return {
        ...parseEngineInstall(data),
        deleted: data.deleted === true,
      }
    },
  })
}

export function uploadChatterboxVoice(
  client: ApiClient,
  input: { name: string; filename: string; dataBase64: string },
): Promise<{ id: string; name: string }> {
  return client.request({
    path: '/v1/live-voice/engines/chatterbox/voices',
    method: 'POST',
    body: { name: input.name, filename: input.filename, data_base64: input.dataBase64 },
    expectedStatus: 201,
    intent: client.createMutationIntent(),
    parse: (value) => {
      const data = record(value)
      return { id: String(data.id ?? ''), name: String(data.name ?? '') }
    },
  })
}

export function deleteChatterboxVoice(client: ApiClient, clipId: string): Promise<void> {
  return client.request({
    path: `/v1/live-voice/engines/chatterbox/voices/${encodeURIComponent(clipId)}`,
    method: 'DELETE',
    intent: client.createMutationIntent(),
    parse: () => undefined,
  })
}

export type WakeCheckResponse = {
  matched: boolean
  wake_variant: string
  command_remainder: string
  confidence: number
  transcript: string
}

export function checkWakeWord(
  client: ApiClient,
  input: {
    pcmBase64: string
    sampleRate?: number
    sttProvider?: string
    sttModel?: string | null
    customNames?: string[]
  },
  signal?: AbortSignal,
): Promise<WakeCheckResponse> {
  return client.request({
    path: '/v1/live-voice/wake-check',
    method: 'POST',
    signal,
    intent: client.createMutationIntent(),
    body: {
      pcm_base64: input.pcmBase64,
      sample_rate: input.sampleRate ?? 16000,
      stt_provider: input.sttProvider ?? 'auto',
      stt_model: input.sttModel ?? null,
      custom_wake_words: input.customNames ?? [],
    },
    parse: (value) => {
      const data = record(value)
      const matched = data.matched === true || data.detected === true
      const wakeVariant =
        typeof data.wake_variant === 'string' && data.wake_variant
          ? data.wake_variant
          : typeof data.matched_variant === 'string'
            ? data.matched_variant
            : ''
      return {
        matched,
        wake_variant: wakeVariant,
        command_remainder: typeof data.command_remainder === 'string' ? data.command_remainder : '',
        confidence: typeof data.confidence === 'number' ? data.confidence : 0,
        transcript: typeof data.transcript === 'string' ? data.transcript : '',
      }
    },
  })
}

