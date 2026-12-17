import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import { connectLiveVoiceSession, type LiveVoiceSocketHandle } from '../../api/conversations'
import { ApiError } from '../../api/errors'
import {
  deleteChatterboxVoice,
  getLiveVoiceCapabilities,
  LIVE_VOICE_PREVIEW_CONVERSATION_ID,
  startDefaultStackInstall,
  startEngineInstall,
  UNAVAILABLE_CAPABILITIES,
  uninstallEngine,
  uploadChatterboxVoice,
  type DefaultStackInstallStatus,
  type EngineDeviceMode,
  type EngineInstallStatus,
  type LiveTtsEngineId,
  type LiveVoiceCapabilities,
  type LiveVoiceModel,
  type LocalEngineId,
} from '../../api/liveVoice'
import { browserRecognitionSupported, isElectron } from '../conversations/live/browserRecognition'
import { LevelMeter } from '../conversations/live/LevelMeter'
import { listMicrophones, MicAccessError, MicCapture } from '../conversations/live/liveAudio'
import { listSystemVoices, onSystemVoicesChanged, SpeechOutput, type SystemVoice } from '../conversations/live/liveSpeech'
import {
  loadLiveVoicePrefs,
  onLiveVoicePrefsChange,
  resolveStt,
  resolveTts,
  saveLiveVoicePrefs,
  sortVoicesForPortuguese,
  STT_LABELS,
  sttModelFor,
  TTS_LABELS,
  ttsSelection,
  voiceLabel,
  type DictationMode,
  type LiveVoicePrefs,
  type SttChoice,
  type TtsChoice,
  type TtsEngine,
  type TtsPace,
} from '../conversations/live/liveVoicePrefs'

export type VoiceConfigPanelProps = {
  mode?: 'settings' | 'drawer'
  client?: ApiClient
  companionName?: string
  onClose?: () => void
}

type StatusTone = 'ok' | 'warn' | 'danger' | 'muted'
type StatusBadge = { text: string; tone: StatusTone }

const SAMPLE_TEXT_PT_BR =
  'Oi! Hoje é 16/12/2026, o total ficou em R$ 1.250,50 com 30% de desconto.'

const MAX_PRONUNCIATION_TERM_LEN = 48
const MAX_PRONUNCIATION_SPOKEN_LEN = 96
const MAX_PRONUNCIATIONS = 50
const SAMPLE_IDLE_CLOSE_MS = 1200
const SAMPLE_FIRST_CHUNK_TIMEOUT_MS = 15_000
const SAMPLE_HARD_TIMEOUT_MS = 25_000
const MIC_TEST_AUTO_STOP_MS = 60_000
const DEFAULT_STACK_GPU_SIZE_FALLBACK = '~3,4 GB + ~3,5 GB'
const DEFAULT_STACK_CPU_SIZE_FALLBACK = '~350 MB + ~1,7 GB'
const DEFAULT_STACK_HYBRID_SIZE_FALLBACK = '~3,9 GB (STT CPU · TTS GPU)'

const STT_OPTIONS: ReadonlyArray<{ value: SttChoice; label: string }> = [
  { value: 'auto', label: 'Automático (Cohere local)' },
  { value: 'cohere_local', label: 'Cohere Transcribe 2 Nano (local)' },
  { value: 'local_sidecar', label: 'Whisper local' },
  { value: 'openrouter', label: 'OpenRouter' },
  { value: 'openai', label: 'OpenAI' },
  { value: 'groq', label: 'Groq' },
  { value: 'browser', label: 'Navegador' },
]

const TTS_OPTIONS: ReadonlyArray<{ value: TtsChoice; label: string }> = [
  { value: 'auto', label: 'Automático (Libra-TTS local)' },
  { value: 'libra_local', label: 'Libra-TTS (local)' },
  { value: 'kokoro', label: 'Kokoro (local)' },
  { value: 'chatterbox', label: 'Chatterbox (local)' },
  { value: 'openrouter', label: 'OpenRouter' },
  { value: 'openai', label: 'OpenAI' },
  { value: 'system', label: 'Voz do sistema' },
]

const LIBRA_VOICES: ReadonlyArray<{ id: string; label: string; gender: 'F' | 'M' }> = [
  { id: 'sofia', label: 'Sofia (F)', gender: 'F' },
  { id: 'nina', label: 'Nina (F)', gender: 'F' },
  { id: 'aliya', label: 'Aliya (F)', gender: 'F' },
  { id: 'maya', label: 'Maya (F)', gender: 'F' },
  { id: 'omar', label: 'Omar (M)', gender: 'M' },
  { id: 'jon', label: 'Jon (M)', gender: 'M' },
  { id: 'bob', label: 'Bob (M)', gender: 'M' },
  { id: 'sam', label: 'Sam (M)', gender: 'M' },
]

const LIBRA_STYLES: ReadonlyArray<{ value: string; label: string }> = [
  { value: '', label: 'Natural' },
  { value: 'warm', label: 'Caloroso (warm)' },
  { value: 'calm', label: 'Calmo (calm)' },
  { value: 'cheerful', label: 'Alegre (cheerful)' },
  { value: 'excited', label: 'Empolgado (excited)' },
  { value: 'serious', label: 'Sério (serious)' },
  { value: 'documentary', label: 'Documentário (documentary)' },
  { value: 'tender', label: 'Suave (tender)' },
  { value: 'wry', label: 'Irônico (wry)' },
  { value: 'whispering', label: 'Sussurrado (whispering)' },
  { value: 'dramatic', label: 'Dramático (dramatic)' },
  { value: 'sad', label: 'Triste (sad)' },
  { value: 'frightened', label: 'Assustado (frightened)' },
]

const TTS_PACE_OPTIONS: ReadonlyArray<{ value: TtsPace; label: string }> = [
  { value: 'slow', label: 'Lento' },
  { value: 'normal', label: 'Normal' },
  { value: 'fast', label: 'Rápido' },
]

const DICTATION_MODE_OPTIONS: ReadonlyArray<{ value: DictationMode; label: string }> = [
  { value: 'clean', label: 'Limpo' },
  { value: 'verbatim', label: 'Literal' },
]

const INSTALL_STEP_LABELS: Record<string, string> = {
  uv: 'Preparando gerenciador uv',
  python: 'Configurando ambiente Python isolado',
  packages: 'Instalando dependências do motor',
  download: 'Baixando pesos do modelo',
  warmup: 'Aquecendo e validando o motor',
}

const VENDOR_LABELS: Record<string, string> = {
  elevenlabs: 'ElevenLabs',
  google: 'Google',
  openai: 'OpenAI',
  mistralai: 'Mistral',
  minimax: 'MiniMax',
  microsoft: 'Microsoft',
  deepgram: 'Deepgram',
  'fish-audio': 'Fish Audio',
  'x-ai': 'xAI',
  qwen: 'Qwen',
  heygen: 'HeyGen',
  hexgrad: 'Kokoro (nuvem)',
  'bytedance-seed': 'ByteDance',
  canopylabs: 'Canopy Labs',
  sesame: 'Sesame',
}

function ModelSelect({
  id,
  models,
  value,
  onChange,
  testId,
}: {
  id: string
  models: LiveVoiceModel[]
  value: string
  onChange: (id: string) => void
  testId: string
}) {
  const groups = useMemo(() => {
    const byVendor = new Map<string, LiveVoiceModel[]>()
    for (const item of models) {
      byVendor.set(item.vendor, [...(byVendor.get(item.vendor) ?? []), item])
    }
    return [...byVendor.entries()]
  }, [models])

  return (
    <select
      id={id}
      className="vcp-select"
      data-testid={testId}
      value={value}
      onChange={(event) => onChange(event.target.value)}
    >
      {groups.length > 1
        ? groups.map(([vendor, items]) => (
            <optgroup key={vendor} label={VENDOR_LABELS[vendor] ?? vendor}>
              {items.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}
                </option>
              ))}
            </optgroup>
          ))
        : models.map((item) => (
            <option key={item.id} value={item.id}>
              {item.name}
            </option>
          ))}
    </select>
  )
}

function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result).replace(/^data:[^,]*,/, ''))
    reader.onerror = () => reject(reader.error)
    reader.readAsDataURL(file)
  })
}

function int16ToBase64(pcm: Int16Array): string {
  const bytes = new Uint8Array(pcm.buffer, pcm.byteOffset, pcm.byteLength)
  let binary = ''
  const chunkSize = 0x8000
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize))
  }
  return window.btoa(binary)
}

function engineBadge(status: EngineInstallStatus | undefined, available = false): StatusBadge {
  if (status?.state === 'running') {
    return { text: 'Instalando…', tone: 'warn' }
  }
  if (status?.installed || available) {
    const isCpuForced =
      status?.deviceMode === 'cpu' ||
      status?.device === 'cpu' ||
      status?.backendKind === 'onnx'
    const isGpu =
      !isCpuForced &&
      (status?.device === 'cuda' ||
        status?.device === 'mps' ||
        status?.backendKind === 'cuda' ||
        status?.backendKind === 'mlx' ||
        status?.backendKind === 'mps' ||
        status?.gpu === true)
    return { text: isGpu ? 'Pronto · GPU' : 'Pronto · CPU', tone: 'ok' }
  }
  if (status?.state === 'failed') {
    return { text: 'Falhou', tone: 'danger' }
  }
  return { text: 'Não instalado', tone: 'muted' }
}

function hardwareBadgeInfo(
  caps: LiveVoiceCapabilities,
  cohereStatus?: EngineInstallStatus,
  libraStatus?: EngineInstallStatus,
): { label: string; detail: string; kind: 'cuda' | 'mlx' | 'onnx' } {
  const hw = caps.hardware
  const backendKinds = [
    cohereStatus?.backendKind,
    libraStatus?.backendKind,
    caps.stt.cohere_local.backendKind,
    caps.tts.libra_local.backendKind,
  ].filter(Boolean)
  const devices = [
    cohereStatus?.device,
    libraStatus?.device,
    caps.stt.cohere_local.device,
    caps.tts.libra_local.device,
  ].filter(Boolean)

  if (hw.hasCuda || devices.includes('cuda') || backendKinds.includes('cuda')) {
    const vram = hw.totalVramGb > 0 ? ` (${hw.totalVramGb.toFixed(0)} GB VRAM)` : ''
    const detail = hw.deviceName ? `${hw.deviceName}${vram}` : `CUDA${vram}`
    return { label: 'GPU NVIDIA CUDA', detail, kind: 'cuda' }
  }
  if (devices.includes('mps') || backendKinds.includes('mlx') || backendKinds.includes('mps')) {
    return { label: 'Apple Silicon MLX', detail: 'Aceleração neural nativa', kind: 'mlx' }
  }
  return { label: 'CPU ONNX', detail: 'Execução leve sem GPU dedicada', kind: 'onnx' }
}

function formatStepMessage(status: EngineInstallStatus | undefined): string {
  if (!status) return ''
  const stepLabel = status.step ? INSTALL_STEP_LABELS[status.step] ?? status.step : ''
  if (stepLabel && status.message) {
    if (status.message.toLowerCase().includes(stepLabel.toLowerCase())) return status.message
    return `${stepLabel}: ${status.message}`
  }
  return status.message || stepLabel
}

function fallbackSizeHint(engine: 'cohere_stt' | 'libra_tts', hwKind: 'cuda' | 'mlx' | 'onnx'): string {
  if (engine === 'cohere_stt') {
    return hwKind === 'cuda' ? '~1.2 GB' : '~284 MB'
  }
  if (hwKind === 'cuda') return '~2.4 GB'
  if (hwKind === 'mlx') return '~1.6 GB'
  return '~1.4 GB'
}

export function VoiceConfigPanel({
  mode = 'settings',
  client: providedClient,
  companionName = 'Orin',
}: VoiceConfigPanelProps) {
  const client = useMemo(() => providedClient ?? createBrowserApiClient(), [providedClient])
  const [prefs, setPrefs] = useState<LiveVoicePrefs>(() => loadLiveVoicePrefs())
  const [caps, setCaps] = useState<LiveVoiceCapabilities | null>(null)
  const [mics, setMics] = useState<Array<{ deviceId: string; label: string }>>([])
  const [micActive, setMicActive] = useState(false)
  const [micError, setMicError] = useState<string | null>(null)
  const [systemVoices, setSystemVoices] = useState<SystemVoice[]>(() => listSystemVoices())
  const [sampleState, setSampleState] = useState<string | null>(null)
  const [clipState, setClipState] = useState<string | null>(null)
  const [stackActionError, setStackActionError] = useState<string | null>(null)
  const [uninstallingEngine, setUninstallingEngine] = useState<LocalEngineId | null>(null)
  const [confirmUninstallEngine, setConfirmUninstallEngine] = useState<LocalEngineId | null>(null)
  const [cohereDeviceMode, setCohereDeviceMode] = useState<EngineDeviceMode>('auto')
  const [libraDeviceMode, setLibraDeviceMode] = useState<EngineDeviceMode>('auto')
  const [savedNotice, setSavedNotice] = useState(false)
  const [newTerm, setNewTerm] = useState('')
  const [newSpoken, setNewSpoken] = useState('')
  const [pronError, setPronError] = useState<string | null>(null)

  const micRef = useRef<MicCapture | null>(null)
  const sampleRef = useRef<SpeechOutput | null>(null)
  const sampleSocketRef = useRef<LiveVoiceSocketHandle | null>(null)
  const sampleRunRef = useRef(0)
  const sampleIdleCloseTimerRef = useRef<number | null>(null)
  const sampleFirstChunkTimerRef = useRef<number | null>(null)
  const sampleHardTimeoutRef = useRef<number | null>(null)
  const clipInputRef = useRef<HTMLInputElement | null>(null)
  const spokenInputRef = useRef<HTMLInputElement | null>(null)
  const awaitingDefaultStackActivationRef = useRef(false)
  const deviceModeUserTouchedRef = useRef(false)
  const pollInFlightRef = useRef(false)
  const browserSupported = useMemo(() => browserRecognitionSupported(), [])

  const clearSampleTimers = useCallback(() => {
    if (sampleIdleCloseTimerRef.current !== null) {
      window.clearTimeout(sampleIdleCloseTimerRef.current)
      sampleIdleCloseTimerRef.current = null
    }
    if (sampleFirstChunkTimerRef.current !== null) {
      window.clearTimeout(sampleFirstChunkTimerRef.current)
      sampleFirstChunkTimerRef.current = null
    }
    if (sampleHardTimeoutRef.current !== null) {
      window.clearTimeout(sampleHardTimeoutRef.current)
      sampleHardTimeoutRef.current = null
    }
  }, [])

  const prefsRef = useRef<LiveVoicePrefs>(prefs)
  useEffect(() => {
    prefsRef.current = prefs
  }, [prefs])

  const applyPrefsPatch = useCallback((patch: Partial<LiveVoicePrefs>, markSaved = true) => {
    const next: LiveVoicePrefs = { ...prefsRef.current, ...patch }
    prefsRef.current = next
    setPrefs(next)
    saveLiveVoicePrefs(next)
    if (markSaved) setSavedNotice(true)
  }, [])

  useEffect(
    () =>
      onLiveVoicePrefsChange((next) => {
        prefsRef.current = next
        setPrefs(next)
      }),
    [],
  )

  const loadCaps = useCallback(
    (signal?: AbortSignal) => {
      return getLiveVoiceCapabilities(client, signal)
        .then((nextCaps) => {
          if (signal?.aborted) return nextCaps
          setCaps(nextCaps)
          const nextCohere =
            nextCaps.defaultStack?.engines.cohere_stt ?? nextCaps.stt.cohere_local.install
          const nextLibra =
            nextCaps.defaultStack?.engines.libra_tts ?? nextCaps.tts.libra_local.install
          if (!deviceModeUserTouchedRef.current) {
            const defaultMode = nextCaps.defaultStack?.deviceMode ?? 'auto'
            const resolvedCohereMode =
              nextCohere?.installed || nextCohere?.state === 'running'
                ? nextCohere.deviceMode
                : (nextCaps.defaultStack?.engineDeviceModes?.cohere_stt ?? defaultMode)
            const resolvedLibraMode =
              nextLibra?.installed || nextLibra?.state === 'running'
                ? nextLibra.deviceMode
                : (nextCaps.defaultStack?.engineDeviceModes?.libra_tts ?? defaultMode)
            setCohereDeviceMode(resolvedCohereMode)
            setLibraDeviceMode(resolvedLibraMode)
          }
          const cohereDone =
            nextCohere?.installed === true || nextCaps.stt.cohere_local.available
          const libraDone =
            nextLibra?.installed === true || nextCaps.tts.libra_local.available
          const nextRunning =
            nextCaps.defaultStack?.state === 'running' ||
            nextCohere?.state === 'running' ||
            nextLibra?.state === 'running'
          const nextFailed =
            !nextRunning &&
            !(cohereDone && libraDone) &&
            (nextCaps.defaultStack?.state === 'failed' ||
              nextCohere?.state === 'failed' ||
              nextLibra?.state === 'failed')

          if (nextFailed) {
            awaitingDefaultStackActivationRef.current = false
          }

          if (awaitingDefaultStackActivationRef.current && cohereDone && libraDone) {
            awaitingDefaultStackActivationRef.current = false
            const current = prefsRef.current
            const sttNeedsLocal =
              current.stt === 'auto' ||
              (current.stt !== 'browser' && !nextCaps.stt[current.stt]?.available)
            const ttsNeedsLocal =
              current.tts === 'auto' ||
              (current.tts !== 'system' && !nextCaps.tts[current.tts]?.available)
            if (sttNeedsLocal || ttsNeedsLocal) {
              const updated: LiveVoicePrefs = {
                ...current,
                ...(sttNeedsLocal ? { stt: 'cohere_local' } : {}),
                ...(ttsNeedsLocal ? { tts: 'libra_local' } : {}),
              }
              prefsRef.current = updated
              setPrefs(updated)
              saveLiveVoicePrefs(updated)
              setSavedNotice(true)
            }
          }
          return nextCaps
        })
        .catch(() => {
          if (signal?.aborted) return UNAVAILABLE_CAPABILITIES
          setCaps((current) => current ?? UNAVAILABLE_CAPABILITIES)
          return UNAVAILABLE_CAPABILITIES
        })
    },
    [client],
  )

  useEffect(() => {
    const controller = new AbortController()
    void loadCaps(controller.signal)
    void listMicrophones().then(setMics).catch(() => {})
    const offVoices = onSystemVoicesChanged(() => setSystemVoices(listSystemVoices()))
    return () => {
      controller.abort()
      offVoices()
    }
  }, [loadCaps])

  useEffect(() => {
    if (!micActive) {
      micRef.current?.close()
      micRef.current = null
      return
    }
    let cancelled = false
    const autoStopTimer = window.setTimeout(() => {
      if (!cancelled) setMicActive(false)
    }, MIC_TEST_AUTO_STOP_MS)
    const onVisibilityChange = () => {
      if (document.hidden && !cancelled) {
        setMicActive(false)
      }
    }
    document.addEventListener('visibilitychange', onVisibilityChange)

    MicCapture.open({ deviceId: prefs.micDeviceId })
      .then(async (mic) => {
        if (cancelled) {
          mic.close()
          return
        }
        micRef.current = mic
        setMicError(null)
        setMics(await listMicrophones().catch(() => []))
      })
      .catch((error: unknown) => {
        if (cancelled) return
        setMicActive(false)
        setMicError(
          error instanceof MicAccessError || error instanceof Error
            ? error.message
            : 'Não foi possível abrir o microfone.',
        )
        void listMicrophones().then(setMics).catch(() => {})
      })
    return () => {
      cancelled = true
      window.clearTimeout(autoStopTimer)
      document.removeEventListener('visibilitychange', onVisibilityChange)
      micRef.current?.close()
      micRef.current = null
    }
  }, [micActive, prefs.micDeviceId])

  useEffect(
    () => () => {
      sampleRunRef.current += 1
      clearSampleTimers()
      sampleSocketRef.current?.close()
      sampleSocketRef.current = null
      sampleRef.current?.dispose()
    },
    [clearSampleTimers],
  )

  const capabilities = caps ?? UNAVAILABLE_CAPABILITIES
  const cohereInstall =
    capabilities.defaultStack?.engines.cohere_stt ?? capabilities.stt.cohere_local.install
  const libraInstall =
    capabilities.defaultStack?.engines.libra_tts ?? capabilities.tts.libra_local.install
  const whisperInstall = capabilities.stt.local_sidecar.install
  const kokoroInstall = capabilities.tts.kokoro.install
  const chatterboxInstall = capabilities.tts.chatterbox.install

  const anyEngineRunning =
    capabilities.defaultStack?.state === 'running' ||
    [cohereInstall, libraInstall, whisperInstall, kokoroInstall, chatterboxInstall].some(
      (item) => item?.state === 'running',
    )

  const activeConfirmUninstall = anyEngineRunning ? null : confirmUninstallEngine

  useEffect(() => {
    if (!anyEngineRunning) return
    const controller = new AbortController()
    const timer = window.setInterval(() => {
      if (pollInFlightRef.current || controller.signal.aborted) return
      pollInFlightRef.current = true
      void loadCaps(controller.signal).finally(() => {
        pollInFlightRef.current = false
      })
    }, 1500)
    return () => {
      controller.abort()
      pollInFlightRef.current = false
      window.clearInterval(timer)
    }
  }, [anyEngineRunning, loadCaps])

  const meterLevel = useCallback(() => micRef.current?.level ?? 0, [])

  const hwInfo = hardwareBadgeInfo(capabilities, cohereInstall, libraInstall)
  const cohereInstalled =
    cohereInstall?.installed === true || capabilities.stt.cohere_local.available
  const libraInstalled =
    libraInstall?.installed === true || capabilities.tts.libra_local.available
  const bothDefaultInstalled = cohereInstalled && libraInstalled
  const defaultStackRunning =
    capabilities.defaultStack?.state === 'running' ||
    cohereInstall?.state === 'running' ||
    libraInstall?.state === 'running'
  const defaultStackFailed =
    !defaultStackRunning &&
    !bothDefaultInstalled &&
    (capabilities.defaultStack?.state === 'failed' ||
      cohereInstall?.state === 'failed' ||
      libraInstall?.state === 'failed')

  const installedCohereMode: EngineDeviceMode =
    cohereInstall?.deviceMode ??
    capabilities.defaultStack?.engineDeviceModes?.cohere_stt ??
    capabilities.defaultStack?.deviceMode ??
    'auto'
  const installedLibraMode: EngineDeviceMode =
    libraInstall?.deviceMode ??
    capabilities.defaultStack?.engineDeviceModes?.libra_tts ??
    capabilities.defaultStack?.deviceMode ??
    'auto'
  const selectedStackPreset: 'auto' | 'hybrid' | 'cpu' | 'custom' =
    cohereDeviceMode === 'auto' && libraDeviceMode === 'auto'
      ? 'auto'
      : cohereDeviceMode === 'cpu' && libraDeviceMode === 'cpu'
        ? 'cpu'
        : cohereDeviceMode === 'cpu' && libraDeviceMode === 'auto'
          ? 'hybrid'
          : 'custom'
  const installedStackPreset: 'auto' | 'hybrid' | 'cpu' | 'custom' =
    installedCohereMode === 'auto' && installedLibraMode === 'auto'
      ? 'auto'
      : installedCohereMode === 'cpu' && installedLibraMode === 'cpu'
        ? 'cpu'
        : installedCohereMode === 'cpu' && installedLibraMode === 'auto'
          ? 'hybrid'
          : 'custom'
  const cohereNeedsSwitch =
    cohereInstalled && capabilities.hardware.hasCuda && cohereDeviceMode !== installedCohereMode
  const libraNeedsSwitch =
    libraInstalled && capabilities.hardware.hasCuda && libraDeviceMode !== installedLibraMode
  const isSwitchingDeviceMode =
    bothDefaultInstalled &&
    capabilities.hardware.hasCuda &&
    (cohereNeedsSwitch || libraNeedsSwitch)
  const localStackActiveInPrefs =
    (prefs.stt === 'auto' || prefs.stt === 'cohere_local') &&
    (prefs.tts === 'auto' || prefs.tts === 'libra_local')
  const stackSizeHintGpu =
    capabilities.defaultStack?.sizeHintGpu || DEFAULT_STACK_GPU_SIZE_FALLBACK
  const stackSizeHintCpu =
    capabilities.defaultStack?.sizeHintCpu || DEFAULT_STACK_CPU_SIZE_FALLBACK
  const stackSizeHintHybrid =
    capabilities.defaultStack?.sizeHintHybrid || DEFAULT_STACK_HYBRID_SIZE_FALLBACK

  const cohereDisplayedSizeHint =
    cohereInstalled && !cohereNeedsSwitch
      ? cohereInstall?.sizeHint || fallbackSizeHint('cohere_stt', hwInfo.kind)
      : cohereDeviceMode === 'cpu'
        ? cohereInstall?.sizeHintCpu || fallbackSizeHint('cohere_stt', 'onnx')
        : cohereInstall?.sizeHintGpu || cohereInstall?.sizeHint || fallbackSizeHint('cohere_stt', hwInfo.kind)

  const libraDisplayedSizeHint =
    libraInstalled && !libraNeedsSwitch
      ? libraInstall?.sizeHint || fallbackSizeHint('libra_tts', hwInfo.kind)
      : libraDeviceMode === 'cpu'
        ? libraInstall?.sizeHintCpu || fallbackSizeHint('libra_tts', 'onnx')
        : libraInstall?.sizeHintGpu || libraInstall?.sizeHint || fallbackSizeHint('libra_tts', hwInfo.kind)

  const cohereBadge = engineBadge(cohereInstall, capabilities.stt.cohere_local.available)
  const libraBadge = engineBadge(libraInstall, capabilities.tts.libra_local.available)

  const autoStt = resolveStt('auto', capabilities, browserSupported)
  const effectiveTts = resolveTts(prefs.tts, capabilities)
  const displayTts: TtsEngine = prefs.tts === 'auto' ? effectiveTts : prefs.tts
  const effectiveSelection =
    effectiveTts === 'system' ? null : ttsSelection(prefs, capabilities, effectiveTts)
  const displaySelection =
    displayTts === 'system' ? null : ttsSelection(prefs, capabilities, displayTts)

  const stt = capabilities.stt
  const tts = capabilities.tts

  function chooseTtsModel(engine: LiveTtsEngineId, modelId: string) {
    applyPrefsPatch({ ttsModels: { ...prefs.ttsModels, [engine]: modelId } })
  }

  function chooseTtsVoice(engine: LiveTtsEngineId, modelId: string, voice: string) {
    applyPrefsPatch({ ttsVoices: { ...prefs.ttsVoices, [`${engine}:${modelId}`]: voice } })
  }

  function mergeDefaultStackStatus(status: DefaultStackInstallStatus) {
    setCaps((current) => {
      const base = current ?? UNAVAILABLE_CAPABILITIES
      const nextCohere = status.engines.cohere_stt ?? base.stt.cohere_local.install
      const nextLibra = status.engines.libra_tts ?? base.tts.libra_local.install
      return {
        ...base,
        defaultStack: status,
        stt: {
          ...base.stt,
          cohere_local: {
            ...base.stt.cohere_local,
            available: base.stt.cohere_local.available || nextCohere?.installed === true,
            install: nextCohere,
          },
        },
        tts: {
          ...base.tts,
          libra_local: {
            ...base.tts.libra_local,
            available: base.tts.libra_local.available || nextLibra?.installed === true,
            install: nextLibra,
          },
        },
      }
    })
  }

  function mergeSingleEngineStatus(engine: LocalEngineId, status: EngineInstallStatus) {
    setCaps((current) => {
      const base = current ?? UNAVAILABLE_CAPABILITIES
      if (engine === 'cohere_stt') {
        return {
          ...base,
          defaultStack: base.defaultStack
            ? {
                ...base.defaultStack,
                engines: { ...base.defaultStack.engines, cohere_stt: status },
              }
            : undefined,
          stt: {
            ...base.stt,
            cohere_local: {
              ...base.stt.cohere_local,
              available: status.installed,
              install: status,
            },
          },
        }
      }
      if (engine === 'whisper') {
        return {
          ...base,
          stt: {
            ...base.stt,
            local_sidecar: {
              ...base.stt.local_sidecar,
              available: status.installed,
              install: status,
            },
          },
        }
      }
      const ttsKey: LiveTtsEngineId = engine === 'libra_tts' ? 'libra_local' : engine
      return {
        ...base,
        defaultStack:
          engine === 'libra_tts' && base.defaultStack
            ? {
                ...base.defaultStack,
                engines: { ...base.defaultStack.engines, libra_tts: status },
              }
            : base.defaultStack,
        tts: {
          ...base.tts,
          [ttsKey]: {
            ...base.tts[ttsKey],
            available: status.installed,
            install: status,
          },
        },
      }
    })
  }

  async function handleInstallDefaultStack() {
    const uniformMode: EngineDeviceMode | null =
      cohereDeviceMode === libraDeviceMode ? cohereDeviceMode : null
    setStackActionError(null)
    setConfirmUninstallEngine(null)
    awaitingDefaultStackActivationRef.current = true
    try {
      const status =
        uniformMode !== null
          ? await startDefaultStackInstall(client, uniformMode)
          : await startDefaultStackInstall(client, 'auto', {
              cohere_stt: cohereDeviceMode,
              libra_tts: libraDeviceMode,
            })
      deviceModeUserTouchedRef.current = false
      mergeDefaultStackStatus(status)
      if (status.installed) {
        await loadCaps()
      }
    } catch (error) {
      awaitingDefaultStackActivationRef.current = false
      if (error instanceof ApiError && error.serverMessage) {
        setStackActionError(error.serverMessage)
      } else {
        setStackActionError('Não foi possível iniciar a instalação da voz local. Tente novamente.')
      }
    }
  }

  async function handleInstallEngine(
    engine: LocalEngineId,
    deviceModeOverride?: EngineDeviceMode,
  ) {
    const modeToUse: EngineDeviceMode =
      deviceModeOverride ??
      (engine === 'cohere_stt'
        ? cohereDeviceMode
        : engine === 'libra_tts'
          ? libraDeviceMode
          : selectedStackPreset === 'cpu'
            ? 'cpu'
            : 'auto')
    setStackActionError(null)
    setConfirmUninstallEngine(null)
    try {
      const status = await startEngineInstall(client, engine, modeToUse)
      deviceModeUserTouchedRef.current = false
      mergeSingleEngineStatus(engine, status)
    } catch (error) {
      if (error instanceof ApiError && error.serverMessage) {
        setStackActionError(error.serverMessage)
      } else {
        setStackActionError('Não foi possível iniciar a instalação deste motor. Tente novamente.')
      }
    }
  }

  async function handleUninstallEngine(engine: LocalEngineId) {
    if (anyEngineRunning) return
    setStackActionError(null)
    setUninstallingEngine(engine)
    try {
      const result = await uninstallEngine(client, engine)
      setConfirmUninstallEngine(null)
      mergeSingleEngineStatus(engine, result)
      const current = prefsRef.current
      let nextStt = current.stt
      let nextTts = current.tts
      if (engine === 'cohere_stt' && current.stt === 'cohere_local') {
        nextStt = 'auto'
      } else if (engine === 'whisper' && current.stt === 'local_sidecar') {
        nextStt = 'auto'
      } else if (engine === 'libra_tts' && current.tts === 'libra_local') {
        nextTts = 'auto'
      } else if (engine === 'kokoro' && current.tts === 'kokoro') {
        nextTts = 'auto'
      } else if (engine === 'chatterbox' && current.tts === 'chatterbox') {
        nextTts = 'auto'
      }
      if (nextStt !== current.stt || nextTts !== current.tts) {
        const updated: LiveVoicePrefs = { ...current, stt: nextStt, tts: nextTts }
        prefsRef.current = updated
        setPrefs(updated)
        saveLiveVoicePrefs(updated)
      }
      await loadCaps()
    } catch (error) {
      if (error instanceof ApiError) {
        if (error.serverMessage) {
          setStackActionError(error.serverMessage)
        } else if (error.status === 409) {
          setStackActionError('Aguarde a instalação terminar antes de remover este motor.')
        } else {
          setStackActionError('Não foi possível remover o motor selecionado.')
        }
      } else {
        setStackActionError('Não foi possível remover o motor selecionado.')
      }
    } finally {
      setUninstallingEngine(null)
    }
  }

  async function handleClipUpload(file: File) {
    setClipState('Enviando o clipe…')
    try {
      const clip = await uploadChatterboxVoice(client, {
        name: file.name.replace(/\.[^.]+$/, ''),
        filename: file.name,
        dataBase64: await fileToBase64(file),
      })
      chooseTtsVoice('chatterbox', displaySelection?.modelId || 'chatterbox-multilingual', clip.id)
      setClipState(`Voz "${clip.name}" adicionada.`)
      void loadCaps()
    } catch {
      setClipState('Não foi possível usar este arquivo. Envie um WAV/MP3 de até 12 MB.')
    }
  }

  async function handleClipDelete(clipId: string) {
    try {
      await deleteChatterboxVoice(client, clipId)
      chooseTtsVoice('chatterbox', displaySelection?.modelId || 'chatterbox-multilingual', 'default')
      setClipState('Voz removida.')
      void loadCaps()
    } catch {
      setClipState('Não foi possível remover esta voz.')
    }
  }

  function handlePlaySample() {
    sampleRunRef.current += 1
    const runId = sampleRunRef.current
    clearSampleTimers()
    sampleSocketRef.current?.close()
    sampleSocketRef.current = null
    sampleRef.current?.stop()

    const output = sampleRef.current ?? new SpeechOutput()
    sampleRef.current = output
    output.setSystemVoice({ voiceUri: prefs.systemVoiceUri, rate: prefs.rate, pitch: prefs.pitch })

    let receivedAnyChunk = false

    const closeActiveSampleSocket = () => {
      if (sampleSocketRef.current) {
        sampleSocketRef.current.close()
        sampleSocketRef.current = null
      }
    }

    const scheduleIdleClose = () => {
      if (sampleIdleCloseTimerRef.current !== null) {
        window.clearTimeout(sampleIdleCloseTimerRef.current)
      }
      sampleIdleCloseTimerRef.current = window.setTimeout(() => {
        sampleIdleCloseTimerRef.current = null
        if (sampleRunRef.current !== runId) return
        clearSampleTimers()
        closeActiveSampleSocket()
      }, SAMPLE_IDLE_CLOSE_MS)
    }

    output.setEvents({
      onIdle: () => {
        if (sampleRunRef.current !== runId) return
        setSampleState(null)
        if (receivedAnyChunk) {
          scheduleIdleClose()
        }
      },
    })

    if (effectiveTts === 'system' || !effectiveSelection) {
      setSampleState('Tocando a voz do sistema…')
      output.speakSystem(SAMPLE_TEXT_PT_BR, 'pt-BR')
      return
    }

    const engineLabel = TTS_LABELS[effectiveTts]
    setSampleState(`Gerando amostra (${engineLabel})…`)

    const resolvedBaseUrl = (() => {
      if (typeof client.resolveUrl === 'function') {
        const resolved = client.resolveUrl(
          `/v1/conversations/${encodeURIComponent(LIVE_VOICE_PREVIEW_CONVERSATION_ID)}/live`,
        )
        if (/^https?:\/\//i.test(resolved)) {
          return resolved.replace(/\/v1\/conversations\/[^/]+\/live$/, '')
        }
      }
      return undefined
    })()

    const socket = connectLiveVoiceSession(
      LIVE_VOICE_PREVIEW_CONVERSATION_ID,
      (event) => {
        if (sampleRunRef.current !== runId) return
        if (event.type === 'session.ready') {
          socket?.sendSpeakText(
            SAMPLE_TEXT_PT_BR,
            `Você é ${companionName}. Fale naturalmente em português do Brasil (pt-BR), com pronúncia brasileira autêntica. Nunca use sotaque de Portugal (pt-PT), espanhol nem italiano.`,
          )
        } else if (event.type === 'tts.chunk') {
          receivedAnyChunk = true
          if (sampleFirstChunkTimerRef.current !== null) {
            window.clearTimeout(sampleFirstChunkTimerRef.current)
            sampleFirstChunkTimerRef.current = null
          }
          if (sampleIdleCloseTimerRef.current !== null) {
            window.clearTimeout(sampleIdleCloseTimerRef.current)
            sampleIdleCloseTimerRef.current = null
          }
          setSampleState(`Tocando ${engineLabel}…`)
          if (event.encoding && event.encoding !== 'pcm16' && event.audio_base64) {
            output.playEncoded(event.clean_text, event.audio_base64, event.chunk_seq)
          } else if (event.pcm_base64) {
            output.playPcm(event.clean_text, event.pcm_base64, event.sample_rate, event.chunk_seq)
          }
          if (!output.speaking) {
            scheduleIdleClose()
          }
        } else if (event.type === 'tts.binary') {
          receivedAnyChunk = true
          if (sampleFirstChunkTimerRef.current !== null) {
            window.clearTimeout(sampleFirstChunkTimerRef.current)
            sampleFirstChunkTimerRef.current = null
          }
          if (sampleIdleCloseTimerRef.current !== null) {
            window.clearTimeout(sampleIdleCloseTimerRef.current)
            sampleIdleCloseTimerRef.current = null
          }
          setSampleState(`Tocando ${engineLabel}…`)
          output.playPcm(SAMPLE_TEXT_PT_BR, int16ToBase64(event.pcm), event.sample_rate, event.chunk_seq)
          if (!output.speaking) {
            scheduleIdleClose()
          }
        } else if (event.type === 'tts.error') {
          clearSampleTimers()
          setSampleState(event.message)
          closeActiveSampleSocket()
        }
      },
      {
        baseUrl: resolvedBaseUrl,
        csrfToken: client.socketCsrfToken(),
        onStatus: (status) => {
          if (sampleRunRef.current !== runId) return
          if ((status === 'closed' || status === 'unauthorized') && !receivedAnyChunk) {
            clearSampleTimers()
            sampleSocketRef.current = null
            setSampleState('Não foi possível gerar a amostra (conexão encerrada).')
          }
        },
      },
    )
    if (!socket) {
      setSampleState('Conexão de áudio indisponível neste ambiente.')
      return
    }
    sampleSocketRef.current = socket

    sampleFirstChunkTimerRef.current = window.setTimeout(() => {
      sampleFirstChunkTimerRef.current = null
      if (sampleRunRef.current !== runId || receivedAnyChunk) return
      clearSampleTimers()
      closeActiveSampleSocket()
      setSampleState('Tempo esgotado ao gerar a amostra de voz.')
    }, SAMPLE_FIRST_CHUNK_TIMEOUT_MS)

    sampleHardTimeoutRef.current = window.setTimeout(() => {
      sampleHardTimeoutRef.current = null
      if (sampleRunRef.current !== runId) return
      clearSampleTimers()
      closeActiveSampleSocket()
      if (!receivedAnyChunk) {
        setSampleState('Tempo esgotado ao gerar a amostra de voz.')
      }
    }, SAMPLE_HARD_TIMEOUT_MS)

    socket.sendConfig({
      tts_provider: effectiveTts,
      tts_model: effectiveSelection.modelId,
      voice_id: effectiveSelection.voice,
      speed: prefs.rate,
      language: 'pt-BR',
      tts_style: prefs.ttsStyle,
      tts_pace: prefs.ttsPace,
      expressive_tags: prefs.expressiveTagsEnabled,
      normalization_profile: prefs.normalizationEnabled ? null : 'off',
      custom_pronunciations: prefs.customPronunciations,
    })
  }

  function handleAddPronunciation() {
    const term = newTerm.trim()
    const spoken = newSpoken.trim()
    if (!term || !spoken) return
    if (term.toLowerCase() === spoken.toLowerCase()) {
      setPronError('O termo e a pronúncia não podem ser iguais.')
      return
    }
    const existingKey = Object.keys(prefs.customPronunciations).find(
      (key) => key.toLowerCase() === term.toLowerCase(),
    )
    if (!existingKey && Object.keys(prefs.customPronunciations).length >= MAX_PRONUNCIATIONS) {
      setPronError(`Limite máximo de ${MAX_PRONUNCIATIONS} pronúncias atingido.`)
      return
    }
    const next = { ...prefs.customPronunciations }
    if (existingKey && existingKey !== term) {
      delete next[existingKey]
    }
    next[term] = spoken
    applyPrefsPatch({ customPronunciations: next })
    setPronError(null)
    setNewTerm('')
    setNewSpoken('')
  }

  function handleRemovePronunciation(term: string) {
    const next = { ...prefs.customPronunciations }
    delete next[term]
    setPronError(null)
    applyPrefsPatch({ customPronunciations: next })
  }

  function renderUninstallAction(engine: LocalEngineId, label: string) {
    if (activeConfirmUninstall === engine) {
      return (
        <div className="vcp-confirm-group" data-testid={`voice-confirm-group-${engine}`}>
          <button
            type="button"
            className="vcp-btn vcp-btn--danger vcp-btn--sm"
            data-testid={`voice-confirm-uninstall-${engine}-button`}
            disabled={anyEngineRunning || uninstallingEngine === engine}
            onClick={() => void handleUninstallEngine(engine)}
          >
            {uninstallingEngine === engine ? 'Removendo…' : 'Confirmar remoção'}
          </button>
          <button
            type="button"
            className="vcp-btn vcp-btn--ghost vcp-btn--sm"
            data-testid={`voice-cancel-uninstall-${engine}-button`}
            disabled={uninstallingEngine === engine}
            onClick={() => setConfirmUninstallEngine(null)}
          >
            Cancelar
          </button>
        </div>
      )
    }
    return (
      <button
        type="button"
        className="vcp-btn vcp-btn--danger-ghost vcp-btn--sm"
        data-testid={`voice-uninstall-${engine}-button`}
        disabled={anyEngineRunning || uninstallingEngine === engine}
        onClick={() => {
          setStackActionError(null)
          setConfirmUninstallEngine(engine)
        }}
      >
        {uninstallingEngine === engine ? 'Removendo…' : label}
      </button>
    )
  }

  const inlineSttLocalEngine: { engine: LocalEngineId; status?: EngineInstallStatus; label: string } | null =
    prefs.stt === 'cohere_local' && !cohereInstalled
      ? { engine: 'cohere_stt', status: cohereInstall, label: 'Cohere Transcribe 2 Nano' }
      : prefs.stt === 'local_sidecar' && !stt.local_sidecar.available && !whisperInstall?.installed
        ? { engine: 'whisper', status: whisperInstall, label: 'Whisper local' }
        : null

  const inlineTtsLocalEngine: { engine: LocalEngineId; status?: EngineInstallStatus; label: string } | null =
    prefs.tts === 'libra_local' && !libraInstalled
      ? { engine: 'libra_tts', status: libraInstall, label: 'Libra-TTS' }
      : prefs.tts === 'kokoro' && !tts.kokoro.available && !kokoroInstall?.installed
        ? { engine: 'kokoro', status: kokoroInstall, label: 'Kokoro' }
        : prefs.tts === 'chatterbox' && !tts.chatterbox.available && !chatterboxInstall?.installed
          ? { engine: 'chatterbox', status: chatterboxInstall, label: 'Chatterbox' }
          : null

  const libraSelection = ttsSelection(prefs, capabilities, 'libra_local')
  const libraVoicesList = useMemo(() => {
    const backendVoices = tts.libra_local.voices
    if (!backendVoices.length) return LIBRA_VOICES
    const known = new Map(LIBRA_VOICES.map((item) => [item.id, item]))
    return backendVoices.map((id) => {
      const match = known.get(id)
      if (match) return match
      return { id, label: voiceLabel('libra_local', id), gender: 'F' as const }
    })
  }, [tts.libra_local.voices])

  const libraStylesList = useMemo(() => {
    const backendStyles = tts.libra_local.styles
    if (!backendStyles || !backendStyles.length) return LIBRA_STYLES
    const known = new Map(LIBRA_STYLES.map((item) => [item.value, item]))
    return [
      { value: '', label: 'Natural' },
      ...backendStyles.map((styleId) => {
        const match = known.get(styleId)
        if (match) return match
        return {
          value: styleId,
          label: styleId.charAt(0).toUpperCase() + styleId.slice(1).replace(/_/g, ' '),
        }
      }),
    ]
  }, [tts.libra_local.styles])

  const otherTtsVoices =
    displaySelection && displayTts !== 'system'
      ? sortVoicesForPortuguese(
          displaySelection.model?.voices.length
            ? displaySelection.model.voices
            : tts[displayTts].voices,
        )
      : []

  const chatterboxClips = tts.chatterbox.voiceClips ?? [
    { id: 'default', name: 'Voz padrão do Chatterbox' },
  ]
  const pronunciationEntries = Object.entries(prefs.customPronunciations)

  return (
    <div
      className={`vcp-root vcp-root--${mode}`}
      data-testid="voice-config-panel"
      data-mode={mode}
    >
      {/* Bloco 1 — Card Principal: Voz Local Padrão do Orin */}
      <section className="vcp-card vcp-card--hero" data-testid="voice-default-stack-card">
        <header className="vcp-hero__head">
          <div className="vcp-hero__title-group">
            <span className="vcp-eyebrow">Stack Local Recomendada</span>
            <h3 className="vcp-card__title">
              Voz Local Padrão do Orin (Cohere 2 Nano + Libra-TTS)
            </h3>
            <p className="vcp-card__subtitle">
              Transcrição e síntese de voz 100% locais, privadas e gratuitas, otimizadas para português do Brasil.
            </p>
          </div>
          <div className="vcp-hw-pill" data-testid="voice-hardware-badge" data-hw={hwInfo.kind}>
            <span className="vcp-hw-pill__dot" aria-hidden="true" />
            <span className="vcp-hw-pill__text">
              <strong>{hwInfo.label}</strong>
              <small>{hwInfo.detail}</small>
            </span>
          </div>
        </header>

        {capabilities.hardware.hasCuda && (
          <div className="vcp-device-section">
            <div className="vcp-device-section__head">
              <span className="vcp-label">Onde rodar a voz local</span>
              <span className="vcp-hint">
                GPU NVIDIA detectada — rode tudo na GPU, combine STT na CPU com TTS na GPU ou deixe tudo na CPU (0 VRAM).
              </span>
            </div>
            <div
              className="vcp-device-picker"
              role="radiogroup"
              aria-label="Onde rodar a voz local"
              data-testid="voice-device-mode-selector"
            >
              <button
                type="button"
                role="radio"
                aria-checked={selectedStackPreset === 'auto'}
                disabled={defaultStackRunning}
                data-testid="voice-device-mode-auto"
                className={`vcp-device-option${selectedStackPreset === 'auto' ? ' is-selected' : ''}`}
                onClick={() => {
                  deviceModeUserTouchedRef.current = true
                  setCohereDeviceMode('auto')
                  setLibraDeviceMode('auto')
                }}
              >
                <span className="vcp-device-option__top">
                  <span className="vcp-device-option__title-row">
                    <span className="vcp-device-option__dot" aria-hidden="true" />
                    <strong className="vcp-device-option__title">GPU (CUDA)</strong>
                    {bothDefaultInstalled && installedStackPreset === 'auto' && (
                      <span className="vcp-badge is-ok">Ativo</span>
                    )}
                  </span>
                  <span className="vcp-device-option__size">{stackSizeHintGpu}</span>
                </span>
                <span className="vcp-device-option__note">
                  STT e TTS na GPU NVIDIA para máxima velocidade
                </span>
              </button>

              <button
                type="button"
                role="radio"
                aria-checked={selectedStackPreset === 'hybrid'}
                disabled={defaultStackRunning}
                data-testid="voice-device-mode-hybrid"
                className={`vcp-device-option${selectedStackPreset === 'hybrid' ? ' is-selected' : ''}`}
                onClick={() => {
                  deviceModeUserTouchedRef.current = true
                  setCohereDeviceMode('cpu')
                  setLibraDeviceMode('auto')
                }}
              >
                <span className="vcp-device-option__top">
                  <span className="vcp-device-option__title-row">
                    <span className="vcp-device-option__dot" aria-hidden="true" />
                    <strong className="vcp-device-option__title">STT CPU + TTS GPU</strong>
                    {bothDefaultInstalled && installedStackPreset === 'hybrid' && (
                      <span className="vcp-badge is-ok">Ativo</span>
                    )}
                  </span>
                  <span className="vcp-device-option__size">{stackSizeHintHybrid}</span>
                </span>
                <span className="vcp-device-option__note">
                  Cohere STT leve na CPU (0 VRAM) e Libra-TTS rápido na GPU
                </span>
              </button>

              <button
                type="button"
                role="radio"
                aria-checked={selectedStackPreset === 'cpu'}
                disabled={defaultStackRunning}
                data-testid="voice-device-mode-cpu"
                className={`vcp-device-option${selectedStackPreset === 'cpu' ? ' is-selected' : ''}`}
                onClick={() => {
                  deviceModeUserTouchedRef.current = true
                  setCohereDeviceMode('cpu')
                  setLibraDeviceMode('cpu')
                }}
              >
                <span className="vcp-device-option__top">
                  <span className="vcp-device-option__title-row">
                    <span className="vcp-device-option__dot" aria-hidden="true" />
                    <strong className="vcp-device-option__title">CPU (ONNX · 0 VRAM)</strong>
                    {bothDefaultInstalled && installedStackPreset === 'cpu' && (
                      <span className="vcp-badge is-ok">Ativo</span>
                    )}
                  </span>
                  <span className="vcp-device-option__size">{stackSizeHintCpu}</span>
                </span>
                <span className="vcp-device-option__note">
                  Mais leve, não ocupa memória da placa de vídeo
                </span>
              </button>
            </div>
          </div>
        )}

        <div className="vcp-engine-grid">
          {/* Cohere 2 Nano STT */}
          <article className="vcp-engine-tile" data-testid="voice-stack-engine-cohere_stt">
            <div className="vcp-engine-tile__top">
              <div className="vcp-engine-tile__info">
                <h4 className="vcp-engine-tile__name">Cohere Transcribe 2 Nano</h4>
                <span className="vcp-engine-tile__meta">
                  Reconhecimento de fala (STT) · {cohereDisplayedSizeHint}
                </span>
              </div>
              <span
                className={`vcp-badge is-${cohereBadge.tone}`}
                data-testid="voice-stack-status-cohere_stt"
              >
                {cohereBadge.text}
              </span>
            </div>

            {capabilities.hardware.hasCuda && (
              <div className="vcp-engine-device-row">
                <span className="vcp-engine-device-row__label">Execução do STT</span>
                <div
                  className="vcp-engine-device-toggle"
                  role="radiogroup"
                  aria-label="Onde rodar o Cohere Transcribe 2 Nano (STT)"
                >
                  <button
                    type="button"
                    role="radio"
                    aria-checked={cohereDeviceMode === 'auto'}
                    disabled={defaultStackRunning || cohereInstall?.state === 'running'}
                    data-testid="voice-engine-device-cohere_stt-auto"
                    className={`vcp-engine-device-btn${cohereDeviceMode === 'auto' ? ' is-selected' : ''}`}
                    onClick={() => {
                      deviceModeUserTouchedRef.current = true
                      setCohereDeviceMode('auto')
                    }}
                  >
                    GPU
                  </button>
                  <button
                    type="button"
                    role="radio"
                    aria-checked={cohereDeviceMode === 'cpu'}
                    disabled={defaultStackRunning || cohereInstall?.state === 'running'}
                    data-testid="voice-engine-device-cohere_stt-cpu"
                    className={`vcp-engine-device-btn${cohereDeviceMode === 'cpu' ? ' is-selected' : ''}`}
                    onClick={() => {
                      deviceModeUserTouchedRef.current = true
                      setCohereDeviceMode('cpu')
                    }}
                  >
                    CPU (0 VRAM)
                  </button>
                </div>
              </div>
            )}

            {(cohereInstall?.state === 'running' ||
              (cohereInstall && cohereInstall.percent > 0 && !cohereInstalled)) && (
              <div className="vcp-progress" data-testid="voice-progress-cohere_stt">
                <div
                  className="vcp-progress__track"
                  role="progressbar"
                  aria-label="Progresso de instalação do Cohere Transcribe 2 Nano"
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={cohereInstall.percent}
                >
                  <span
                    className="vcp-progress__fill"
                    style={{ width: `${cohereInstall.percent}%` }}
                  />
                </div>
                <div className="vcp-progress__meta">
                  <span
                    className="vcp-progress__step"
                    title={formatStepMessage(cohereInstall)}
                  >
                    {formatStepMessage(cohereInstall)}
                  </span>
                  <span className="vcp-progress__pct">{cohereInstall.percent}%</span>
                </div>
              </div>
            )}

            {cohereInstall?.state === 'failed' && cohereInstall.message && (
              <p className="vcp-inline-error" role="alert">
                {cohereInstall.message}
              </p>
            )}

            <div className="vcp-engine-tile__actions">
              {!cohereInstalled ? (
                <button
                  type="button"
                  className="vcp-btn vcp-btn--ghost vcp-btn--sm"
                  data-testid="voice-stack-install-cohere_stt-button"
                  disabled={defaultStackRunning || cohereInstall?.state === 'running'}
                  onClick={() => void handleInstallEngine('cohere_stt', cohereDeviceMode)}
                >
                  {cohereInstall?.state === 'running' ? 'Instalando…' : 'Instalar apenas STT'}
                </button>
              ) : (
                <>
                  {cohereNeedsSwitch && (
                    <button
                      type="button"
                      className="vcp-btn vcp-btn--ghost vcp-btn--sm"
                      data-testid="voice-stack-switch-cohere_stt-button"
                      disabled={defaultStackRunning || cohereInstall?.state === 'running'}
                      onClick={() => void handleInstallEngine('cohere_stt', cohereDeviceMode)}
                    >
                      {cohereDeviceMode === 'cpu' ? 'Trocar STT para CPU' : 'Trocar STT para GPU'}
                    </button>
                  )}
                  {renderUninstallAction('cohere_stt', 'Remover STT')}
                </>
              )}
            </div>
          </article>

          {/* Libra-TTS */}
          <article className="vcp-engine-tile" data-testid="voice-stack-engine-libra_tts">
            <div className="vcp-engine-tile__top">
              <div className="vcp-engine-tile__info">
                <h4 className="vcp-engine-tile__name">Libra-TTS</h4>
                <span className="vcp-engine-tile__meta">
                  Síntese de voz (TTS) · {libraDisplayedSizeHint}
                </span>
              </div>
              <span
                className={`vcp-badge is-${libraBadge.tone}`}
                data-testid="voice-stack-status-libra_tts"
              >
                {libraBadge.text}
              </span>
            </div>

            {capabilities.hardware.hasCuda && (
              <div className="vcp-engine-device-row">
                <span className="vcp-engine-device-row__label">Execução do TTS</span>
                <div
                  className="vcp-engine-device-toggle"
                  role="radiogroup"
                  aria-label="Onde rodar o Libra-TTS (TTS)"
                >
                  <button
                    type="button"
                    role="radio"
                    aria-checked={libraDeviceMode === 'auto'}
                    disabled={defaultStackRunning || libraInstall?.state === 'running'}
                    data-testid="voice-engine-device-libra_tts-auto"
                    className={`vcp-engine-device-btn${libraDeviceMode === 'auto' ? ' is-selected' : ''}`}
                    onClick={() => {
                      deviceModeUserTouchedRef.current = true
                      setLibraDeviceMode('auto')
                    }}
                  >
                    GPU
                  </button>
                  <button
                    type="button"
                    role="radio"
                    aria-checked={libraDeviceMode === 'cpu'}
                    disabled={defaultStackRunning || libraInstall?.state === 'running'}
                    data-testid="voice-engine-device-libra_tts-cpu"
                    className={`vcp-engine-device-btn${libraDeviceMode === 'cpu' ? ' is-selected' : ''}`}
                    onClick={() => {
                      deviceModeUserTouchedRef.current = true
                      setLibraDeviceMode('cpu')
                    }}
                  >
                    CPU (0 VRAM)
                  </button>
                </div>
              </div>
            )}

            {(libraInstall?.state === 'running' ||
              (libraInstall && libraInstall.percent > 0 && !libraInstalled)) && (
              <div className="vcp-progress" data-testid="voice-progress-libra_tts">
                <div
                  className="vcp-progress__track"
                  role="progressbar"
                  aria-label="Progresso de instalação do Libra-TTS"
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={libraInstall.percent}
                >
                  <span
                    className="vcp-progress__fill"
                    style={{ width: `${libraInstall.percent}%` }}
                  />
                </div>
                <div className="vcp-progress__meta">
                  <span
                    className="vcp-progress__step"
                    title={formatStepMessage(libraInstall)}
                  >
                    {formatStepMessage(libraInstall)}
                  </span>
                  <span className="vcp-progress__pct">{libraInstall.percent}%</span>
                </div>
              </div>
            )}

            {libraInstall?.state === 'failed' && libraInstall.message && (
              <p className="vcp-inline-error" role="alert">
                {libraInstall.message}
              </p>
            )}

            <div className="vcp-engine-tile__actions">
              {!libraInstalled ? (
                <button
                  type="button"
                  className="vcp-btn vcp-btn--ghost vcp-btn--sm"
                  data-testid="voice-stack-install-libra_tts-button"
                  disabled={defaultStackRunning || libraInstall?.state === 'running'}
                  onClick={() => void handleInstallEngine('libra_tts', libraDeviceMode)}
                >
                  {libraInstall?.state === 'running' ? 'Instalando…' : 'Instalar apenas TTS'}
                </button>
              ) : (
                <>
                  {libraNeedsSwitch && (
                    <button
                      type="button"
                      className="vcp-btn vcp-btn--ghost vcp-btn--sm"
                      data-testid="voice-stack-switch-libra_tts-button"
                      disabled={defaultStackRunning || libraInstall?.state === 'running'}
                      onClick={() => void handleInstallEngine('libra_tts', libraDeviceMode)}
                    >
                      {libraDeviceMode === 'cpu' ? 'Trocar TTS para CPU' : 'Trocar TTS para GPU'}
                    </button>
                  )}
                  {renderUninstallAction('libra_tts', 'Remover TTS')}
                </>
              )}
            </div>
          </article>
        </div>

        <footer className="vcp-hero__footer">
          {isSwitchingDeviceMode && !defaultStackRunning ? (
            <button
              type="button"
              className="vcp-btn vcp-btn--primary"
              data-testid="voice-switch-device-mode-button"
              onClick={() => void handleInstallDefaultStack()}
            >
              {selectedStackPreset === 'cpu'
                ? 'Trocar para CPU (0 VRAM)'
                : selectedStackPreset === 'auto'
                  ? 'Trocar para GPU (CUDA)'
                  : selectedStackPreset === 'hybrid'
                    ? 'Trocar para STT CPU + TTS GPU'
                    : 'Aplicar configuração de GPU/CPU'}
            </button>
          ) : (
            <button
              type="button"
              className="vcp-btn vcp-btn--primary"
              data-testid="voice-install-default-stack-button"
              disabled={defaultStackRunning || bothDefaultInstalled}
              onClick={() => void handleInstallDefaultStack()}
            >
              {defaultStackRunning
                ? `Instalando voz local (${capabilities.defaultStack?.percent ?? 0}%)…`
                : bothDefaultInstalled
                  ? localStackActiveInPrefs
                    ? 'Voz local pronta e ativa'
                    : 'Voz local pronta'
                  : defaultStackFailed
                    ? selectedStackPreset === 'cpu'
                      ? 'Tentar baixar na CPU (0 VRAM) novamente'
                      : selectedStackPreset === 'hybrid'
                        ? 'Tentar baixar (STT CPU + TTS GPU) novamente'
                        : 'Tentar baixar e configurar novamente'
                    : selectedStackPreset === 'cpu'
                      ? 'Baixar e configurar na CPU (0 VRAM)'
                      : selectedStackPreset === 'hybrid'
                        ? 'Baixar (STT CPU + TTS GPU)'
                        : 'Baixar e configurar voz local'}
            </button>
          )}
          <span className="vcp-hint">
            Instala em ambiente isolado via uv. O áudio nunca sai do seu computador.
          </span>
        </footer>

        {stackActionError && (
          <p className="vcp-inline-error" role="alert">
            {stackActionError}
          </p>
        )}
      </section>

      {/* Bloco 2 — Reconhecimento de Fala (STT) e Ditado */}
      <section className="vcp-card" data-testid="voice-stt-dictation-card">
        <header className="vcp-card__head">
          <h3 className="vcp-card__title">Reconhecimento de fala (STT) e ditado</h3>
          <p className="vcp-card__subtitle">
            Escolha como o Orin transcreve sua voz no modo Live e no ditado inline do Composer.
          </p>
        </header>

        <div className="vcp-field-grid">
          <div className="vcp-field">
            <label className="vcp-label" htmlFor="vcp-stt-select">
              Reconhecimento de fala
            </label>
            <select
              id="vcp-stt-select"
              className="vcp-select"
              aria-label="Reconhecimento de fala"
              data-testid="voice-stt-select"
              value={prefs.stt}
              onChange={(event) => applyPrefsPatch({ stt: event.target.value as SttChoice })}
            >
              {STT_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
            <span className="vcp-hint">
              {prefs.stt === 'auto'
                ? autoStt
                  ? `Ativo automaticamente: ${STT_LABELS[autoStt]}.`
                  : 'Nenhum motor disponível ainda — baixe o Cohere 2 Nano acima.'
                : prefs.stt === 'browser' && !browserSupported
                  ? isElectron()
                    ? 'O reconhecimento nativo do navegador não funciona no app desktop.'
                    : 'Este navegador não oferece reconhecimento de fala.'
                  : stt[prefs.stt as keyof typeof stt]?.reason || ''}
            </span>
          </div>

          <div className="vcp-field">
            <label className="vcp-label" htmlFor="vcp-mic-select">
              Microfone
            </label>
            <select
              id="vcp-mic-select"
              className="vcp-select"
              data-testid="live-quick-mic-select"
              value={prefs.micDeviceId}
              onChange={(event) => {
                setMicError(null)
                applyPrefsPatch({ micDeviceId: event.target.value })
              }}
            >
              <option value="default">Padrão do sistema</option>
              {mics
                .filter((mic) => mic.deviceId !== 'default')
                .map((mic) => (
                  <option key={mic.deviceId} value={mic.deviceId}>
                    {mic.label}
                  </option>
                ))}
            </select>
          </div>
        </div>

        {inlineSttLocalEngine && (
          <div className="vcp-install-banner">
            <div className="vcp-install-banner__copy">
              <strong>{inlineSttLocalEngine.label} ainda não está instalado</strong>
              <span>
                {inlineSttLocalEngine.status?.message ||
                  'Instale localmente em ambiente isolado para usar este motor.'}
              </span>
            </div>
            <button
              type="button"
              className="vcp-btn vcp-btn--primary vcp-btn--sm"
              data-testid={`live-install-${inlineSttLocalEngine.engine}-button`}
              disabled={inlineSttLocalEngine.status?.state === 'running'}
              onClick={() => void handleInstallEngine(inlineSttLocalEngine.engine)}
            >
              {inlineSttLocalEngine.status?.state === 'running'
                ? 'Instalando…'
                : `Instalar agora${inlineSttLocalEngine.status?.sizeHint ? ` (${inlineSttLocalEngine.status.sizeHint})` : ''}`}
            </button>
          </div>
        )}

        {prefs.stt === 'local_sidecar' && whisperInstall?.installed && (
          <div className="vcp-inline-row">
            <span className="vcp-hint">Whisper local instalado neste dispositivo.</span>
            {renderUninstallAction('whisper', 'Remover Whisper')}
          </div>
        )}

        {prefs.stt === 'openrouter' && stt.openrouter.available && stt.openrouter.models.length > 0 && (
          <div className="vcp-field">
            <label className="vcp-label" htmlFor="vcp-stt-model-select">
              Modelo de transcrição (OpenRouter)
            </label>
            <ModelSelect
              id="vcp-stt-model-select"
              testId="live-quick-stt-model-select"
              models={stt.openrouter.models}
              value={sttModelFor(prefs, capabilities, 'openrouter') ?? ''}
              onChange={(modelId) =>
                applyPrefsPatch({ sttModels: { ...prefs.sttModels, openrouter: modelId } })
              }
            />
          </div>
        )}

        <div className="vcp-mic-test">
          <div className="vcp-mic-test__head">
            <span className="vcp-label">Teste de microfone ao vivo</span>
            <button
              type="button"
              className="vcp-btn vcp-btn--ghost vcp-btn--sm"
              data-testid="voice-test-mic-button"
              onClick={() => {
                setMicError(null)
                setMicActive((active) => !active)
              }}
            >
              {micActive ? 'Parar teste' : 'Testar microfone'}
            </button>
          </div>
          {micError ? (
            <p className="vcp-inline-error" role="alert">
              {micError}
            </p>
          ) : (
            <LevelMeter
              level={meterLevel}
              label="Nível do microfone (teste)"
              disabled={!micActive}
            />
          )}
        </div>

        <div className="vcp-subpanel">
          <div className="vcp-subpanel__head">
            <h4 className="vcp-subpanel__title">Modo Ditado</h4>
            <span className="vcp-kbd-note">
              Segure <kbd className="vcp-kbd">Alt+D</kbd> para push-to-talk ou clique com o botão
              direito no microfone do Composer.
            </span>
          </div>

          <label className="vcp-toggle">
            <input
              type="checkbox"
              data-testid="voice-dictation-auto-send-toggle"
              checked={prefs.dictationAutoSend}
              onChange={(event) => applyPrefsPatch({ dictationAutoSend: event.target.checked })}
            />
            <span className="vcp-toggle__copy">
              <strong>Enviar automaticamente ao concluir ditado</strong>
              <small>Dispara a mensagem assim que a transcrição final é inserida no Composer.</small>
            </span>
          </label>

          <label className="vcp-toggle">
            <input
              type="checkbox"
              data-testid="voice-dictation-live-preview-toggle"
              checked={prefs.dictationLivePreview}
              onChange={(event) => applyPrefsPatch({ dictationLivePreview: event.target.checked })}
            />
            <span className="vcp-toggle__copy">
              <strong>Preview parcial ao vivo enquanto falo</strong>
              <small>Mostra o rascunho da fala em tempo real antes da versão final pontuada.</small>
            </span>
          </label>

          <div className="vcp-field vcp-field--compact">
            <label className="vcp-label" htmlFor="vcp-dictation-mode-select">
              Modo de transcrição
            </label>
            <select
              id="vcp-dictation-mode-select"
              className="vcp-select"
              data-testid="voice-dictation-mode-select"
              value={prefs.dictationMode}
              onChange={(event) =>
                applyPrefsPatch({ dictationMode: event.target.value as DictationMode })
              }
            >
              {DICTATION_MODE_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </div>
        </div>
      </section>

      {/* Bloco 3 — Síntese de Voz (TTS) e Expressividade */}
      <section className="vcp-card" data-testid="voice-tts-expressivity-card">
        <header className="vcp-card__head">
          <h3 className="vcp-card__title">Síntese de voz (TTS) e expressividade</h3>
          <p className="vcp-card__subtitle">
            Personalize o motor de fala, a voz, o estilo expressivo e a velocidade de resposta de {companionName}.
          </p>
        </header>

        <div className="vcp-field">
          <label className="vcp-label" htmlFor="vcp-tts-select">
            Síntese de voz
          </label>
          <select
            id="vcp-tts-select"
            className="vcp-select"
            aria-label="Síntese de voz"
            data-testid="voice-tts-select"
            value={prefs.tts}
            onChange={(event) => applyPrefsPatch({ tts: event.target.value as TtsChoice })}
          >
            {TTS_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
          {prefs.tts === 'auto' && (
            <span className="vcp-hint">
              Ativo automaticamente: {TTS_LABELS[effectiveTts]}.
            </span>
          )}
        </div>

        {inlineTtsLocalEngine && (
          <div className="vcp-install-banner">
            <div className="vcp-install-banner__copy">
              <strong>{inlineTtsLocalEngine.label} ainda não está instalado</strong>
              <span>
                {inlineTtsLocalEngine.status?.message ||
                  'Instale localmente em ambiente isolado para ativar este motor.'}
              </span>
            </div>
            <button
              type="button"
              className="vcp-btn vcp-btn--primary vcp-btn--sm"
              data-testid={`live-install-${inlineTtsLocalEngine.engine}-button`}
              disabled={inlineTtsLocalEngine.status?.state === 'running'}
              onClick={() => void handleInstallEngine(inlineTtsLocalEngine.engine)}
            >
              {inlineTtsLocalEngine.status?.state === 'running'
                ? 'Instalando…'
                : `Instalar agora${inlineTtsLocalEngine.status?.sizeHint ? ` (${inlineTtsLocalEngine.status.sizeHint})` : ''}`}
            </button>
          </div>
        )}

        {/* Controles adaptativos: Libra-TTS */}
        {(displayTts === 'libra_local' || (prefs.tts === 'auto' && effectiveTts === 'libra_local')) && (
          <div className="vcp-subpanel" data-testid="voice-libra-controls">
            <div className="vcp-field">
              <span className="vcp-label">Voz nativa do Libra-TTS (8 vozes)</span>
              <div
                className="vcp-voice-grid"
                role="radiogroup"
                aria-label="Voz nativa do Libra-TTS"
              >
                {libraVoicesList.map((voice) => {
                  const selected = libraSelection.voice === voice.id
                  return (
                    <button
                      key={voice.id}
                      type="button"
                      role="radio"
                      aria-checked={selected}
                      data-testid={`voice-libra-voice-${voice.id}`}
                      className={`vcp-voice-chip${selected ? ' is-selected' : ''}`}
                      onClick={() =>
                        chooseTtsVoice('libra_local', libraSelection.modelId, voice.id)
                      }
                    >
                      <span className="vcp-voice-chip__name">{voice.label}</span>
                    </button>
                  )
                })}
              </div>
            </div>

            <div className="vcp-field-grid">
              <div className="vcp-field">
                <label className="vcp-label" htmlFor="vcp-tts-style-select">
                  Estilo de fala
                </label>
                <select
                  id="vcp-tts-style-select"
                  className="vcp-select"
                  data-testid="voice-tts-style-select"
                  value={prefs.ttsStyle ?? ''}
                  onChange={(event) =>
                    applyPrefsPatch({ ttsStyle: event.target.value || null })
                  }
                >
                  {libraStylesList.map((style) => (
                    <option key={style.value || 'natural'} value={style.value}>
                      {style.label}
                    </option>
                  ))}
                </select>
              </div>

              <div className="vcp-field">
                <label className="vcp-label" htmlFor="vcp-tts-pace-select">
                  Ritmo (pace)
                </label>
                <select
                  id="vcp-tts-pace-select"
                  className="vcp-select"
                  data-testid="voice-tts-pace-select"
                  value={prefs.ttsPace}
                  onChange={(event) =>
                    applyPrefsPatch({ ttsPace: event.target.value as TtsPace })
                  }
                >
                  {TTS_PACE_OPTIONS.map((pace) => (
                    <option key={pace.value} value={pace.value}>
                      {pace.label}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <label className="vcp-toggle">
              <input
                type="checkbox"
                data-testid="voice-expressive-tags-toggle"
                checked={prefs.expressiveTagsEnabled}
                onChange={(event) =>
                  applyPrefsPatch({ expressiveTagsEnabled: event.target.checked })
                }
              />
              <span className="vcp-toggle__copy">
                <strong>
                  Tags expressivas automáticas (&lt;laugh&gt;, &lt;sigh&gt;, &lt;short pause&gt;)
                </strong>
                <small>
                  Permite entonações naturais, pausas curtas e expressões vocais durante o modo Live.
                </small>
              </span>
            </label>
          </div>
        )}

        {/* Controles adaptativos: Chatterbox */}
        {displayTts === 'chatterbox' && displaySelection && (
          <div className="vcp-subpanel" data-testid="voice-chatterbox-controls">
            <div className="vcp-field">
              <label className="vcp-label" htmlFor="vcp-chatterbox-clip-select">
                Clipe de voz (Chatterbox)
              </label>
              <div className="vcp-inline-row">
                <select
                  id="vcp-chatterbox-clip-select"
                  className="vcp-select"
                  data-testid="live-quick-tts-select"
                  value={displaySelection.voice}
                  onChange={(event) =>
                    chooseTtsVoice('chatterbox', displaySelection.modelId, event.target.value)
                  }
                >
                  {chatterboxClips.map((clip) => (
                    <option key={clip.id} value={clip.id}>
                      {clip.name}
                    </option>
                  ))}
                </select>
                {displaySelection.voice !== 'default' && (
                  <button
                    type="button"
                    className="vcp-btn vcp-btn--danger-ghost vcp-btn--sm"
                    onClick={() => void handleClipDelete(displaySelection.voice)}
                  >
                    Remover
                  </button>
                )}
              </div>
            </div>

            <div className="vcp-inline-row">
              <button
                type="button"
                className="vcp-btn vcp-btn--ghost vcp-btn--sm"
                data-testid="live-chatterbox-upload-button"
                onClick={() => clipInputRef.current?.click()}
              >
                Clonar uma voz (enviar áudio)
              </button>
              <input
                ref={clipInputRef}
                type="file"
                accept=".wav,.mp3,.flac,.ogg,.m4a,audio/*"
                hidden
                data-testid="live-chatterbox-upload-input"
                onChange={(event) => {
                  const file = event.target.files?.[0]
                  if (file) void handleClipUpload(file)
                  event.target.value = ''
                }}
              />
              {chatterboxInstall?.installed &&
                renderUninstallAction('chatterbox', 'Remover Chatterbox')}
            </div>
            <p className="vcp-hint" role="status">
              {clipState ?? 'Um clipe de 5 a 15 segundos de fala limpa, sem música, já basta.'}
            </p>
          </div>
        )}

        {/* Controles adaptativos: Kokoro, OpenAI, OpenRouter */}
        {(displayTts === 'kokoro' || displayTts === 'openai' || displayTts === 'openrouter') &&
          displaySelection && (
            <div className="vcp-subpanel" data-testid={`voice-${displayTts}-controls`}>
              {tts[displayTts].models.length > 1 && (
                <div className="vcp-field">
                  <label className="vcp-label" htmlFor="vcp-tts-model-select">
                    Modelo
                  </label>
                  <ModelSelect
                    id="vcp-tts-model-select"
                    testId="live-quick-tts-model-select"
                    models={tts[displayTts].models}
                    value={displaySelection.modelId}
                    onChange={(modelId) => chooseTtsModel(displayTts, modelId)}
                  />
                </div>
              )}

              <div className="vcp-field">
                <label className="vcp-label" htmlFor="vcp-tts-voice-select">
                  Voz{otherTtsVoices.length ? ` (${otherTtsVoices.length} disponíveis)` : ''}
                </label>
                {otherTtsVoices.length > 0 ? (
                  <select
                    id="vcp-tts-voice-select"
                    className="vcp-select"
                    data-testid="live-quick-tts-select"
                    value={displaySelection.voice}
                    onChange={(event) =>
                      chooseTtsVoice(displayTts, displaySelection.modelId, event.target.value)
                    }
                  >
                    {otherTtsVoices.map((voice) => (
                      <option key={voice} value={voice}>
                        {voiceLabel(displayTts, voice)}
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    id="vcp-tts-voice-select"
                    className="vcp-input"
                    data-testid="live-quick-tts-select"
                    value={displaySelection.voice}
                    placeholder="Deixe vazio para usar a voz padrão do modelo"
                    onChange={(event) =>
                      chooseTtsVoice(
                        displayTts,
                        displaySelection.modelId,
                        event.target.value.trim(),
                      )
                    }
                  />
                )}
              </div>

              {displayTts === 'kokoro' && kokoroInstall?.installed && (
                <div className="vcp-inline-row">
                  <span className="vcp-hint">Kokoro instalado localmente.</span>
                  {renderUninstallAction('kokoro', 'Remover Kokoro')}
                </div>
              )}
            </div>
          )}

        {/* Controles adaptativos: Voz do sistema */}
        {displayTts === 'system' && (
          <div className="vcp-subpanel" data-testid="voice-system-controls">
            <div className="vcp-field">
              <label className="vcp-label" htmlFor="vcp-system-voice-select">
                Voz instalada no sistema
              </label>
              <select
                id="vcp-system-voice-select"
                className="vcp-select"
                data-testid="live-quick-tts-select"
                value={prefs.systemVoiceUri ?? ''}
                onChange={(event) =>
                  applyPrefsPatch({ systemVoiceUri: event.target.value || null })
                }
              >
                <option value="">Padrão em português</option>
                {systemVoices.map((voice) => (
                  <option key={voice.uri} value={voice.uri}>
                    {voice.name} ({voice.lang})
                  </option>
                ))}
              </select>
            </div>
            <div className="vcp-slider-row">
              <label className="vcp-label" htmlFor="vcp-pitch-slider">
                Tom da voz
              </label>
              <input
                id="vcp-pitch-slider"
                type="range"
                min={0.6}
                max={1.5}
                step={0.05}
                value={prefs.pitch}
                onChange={(event) => applyPrefsPatch({ pitch: Number(event.target.value) })}
              />
              <span className="vcp-mono-value">{prefs.pitch.toFixed(2)}</span>
            </div>
          </div>
        )}

        {/* Velocidade da fala */}
        <div className="vcp-slider-row">
          <label className="vcp-label" htmlFor="vcp-rate-slider">
            Velocidade da fala ({prefs.rate.toFixed(2)}×)
          </label>
          <input
            id="vcp-rate-slider"
            aria-label="Velocidade da fala"
            data-testid="voice-rate-slider"
            type="range"
            min={0.7}
            max={1.5}
            step={0.05}
            value={prefs.rate}
            onChange={(event) => applyPrefsPatch({ rate: Number(event.target.value) })}
          />
          <span className="vcp-mono-value">{prefs.rate.toFixed(2)}×</span>
        </div>

        {/* Teste de voz com frase PT-BR para validar Normalization Gate */}
        <div className="vcp-sample-box">
          <div className="vcp-sample-box__copy">
            <span className="vcp-sample-box__label">Amostra de validação PT-BR</span>
            <p className="vcp-sample-box__quote">{SAMPLE_TEXT_PT_BR}</p>
          </div>
          <div className="vcp-sample-box__actions">
            <button
              type="button"
              className="vcp-btn vcp-btn--ghost"
              data-testid="voice-test-sample-button"
              onClick={handlePlaySample}
            >
              Testar voz
            </button>
            {sampleState && (
              <span
                className="vcp-hint"
                role="status"
                data-testid="voice-test-sample-status"
              >
                {sampleState}
              </span>
            )}
          </div>
        </div>
      </section>

      {/* Bloco 4 — Conversa Live & Gate de Normalização */}
      <section className="vcp-card" data-testid="voice-live-normalization-card">
        <header className="vcp-card__head">
          <h3 className="vcp-card__title">Conversa Live e gate de normalização</h3>
          <p className="vcp-card__subtitle">
            Ajuste interrupções, ativação por voz e como datas, moedas e siglas são pronunciadas.
          </p>
        </header>

        <label className="vcp-toggle">
          <input
            type="checkbox"
            data-testid="voice-barge-in-toggle"
            checked={prefs.bargeIn}
            onChange={(event) => applyPrefsPatch({ bargeIn: event.target.checked })}
          />
          <span className="vcp-toggle__copy">
            <strong>Interromper ao falar (Barge-in)</strong>
            <small>Interrompe a fala de {companionName} assim que você começar a falar por cima.</small>
          </span>
        </label>

        <label className="vcp-toggle">
          <input
            type="checkbox"
            data-testid="voice-wake-word-toggle"
            checked={prefs.wakeWordEnabled}
            onChange={(event) => applyPrefsPatch({ wakeWordEnabled: event.target.checked })}
          />
          <span className="vcp-toggle__copy">
            <strong>Ativar dizendo &quot;{companionName}&quot;</strong>
            <small>Escuta em segundo plano para abrir o modo Live diretamente pela voz.</small>
          </span>
        </label>

        {mode === 'drawer' ? (
          <div className="vcp-subpanel">
            <div className="vcp-slider-row">
              <label className="vcp-label" htmlFor="vcp-sensitivity-slider">
                Sensibilidade do microfone
              </label>
              <input
                id="vcp-sensitivity-slider"
                type="range"
                min={0}
                max={1}
                step={0.05}
                value={prefs.sensitivity}
                onChange={(event) =>
                  applyPrefsPatch({ sensitivity: Number(event.target.value) })
                }
              />
              <span className="vcp-mono-value">{Math.round(prefs.sensitivity * 100)}%</span>
            </div>
            <div className="vcp-slider-row">
              <label className="vcp-label" htmlFor="vcp-silence-slider">
                Silêncio de fim de frase
              </label>
              <input
                id="vcp-silence-slider"
                type="range"
                min={400}
                max={2000}
                step={100}
                value={prefs.endSilenceMs}
                onChange={(event) =>
                  applyPrefsPatch({ endSilenceMs: Number(event.target.value) })
                }
              />
              <span className="vcp-mono-value">{(prefs.endSilenceMs / 1000).toFixed(1)}s</span>
            </div>
          </div>
        ) : (
          <details className="vcp-details">
            <summary className="vcp-details__summary">Ajustes avançados de captura e silêncio</summary>
            <div className="vcp-details__body">
              <div className="vcp-slider-row">
                <label className="vcp-label" htmlFor="vcp-sensitivity-slider">
                  Sensibilidade do microfone
                </label>
                <input
                  id="vcp-sensitivity-slider"
                  type="range"
                  min={0}
                  max={1}
                  step={0.05}
                  value={prefs.sensitivity}
                  onChange={(event) =>
                    applyPrefsPatch({ sensitivity: Number(event.target.value) })
                  }
                />
                <span className="vcp-mono-value">{Math.round(prefs.sensitivity * 100)}%</span>
              </div>
              <div className="vcp-slider-row">
                <label className="vcp-label" htmlFor="vcp-silence-slider">
                  Silêncio de fim de frase
                </label>
                <input
                  id="vcp-silence-slider"
                  type="range"
                  min={400}
                  max={2000}
                  step={100}
                  value={prefs.endSilenceMs}
                  onChange={(event) =>
                    applyPrefsPatch({ endSilenceMs: Number(event.target.value) })
                  }
                />
                <span className="vcp-mono-value">{(prefs.endSilenceMs / 1000).toFixed(1)}s</span>
              </div>
            </div>
          </details>
        )}

        <div className="vcp-divider" />

        <label className="vcp-toggle">
          <input
            type="checkbox"
            data-testid="voice-normalization-toggle"
            checked={prefs.normalizationEnabled}
            onChange={(event) => applyPrefsPatch({ normalizationEnabled: event.target.checked })}
          />
          <span className="vcp-toggle__copy">
            <strong>Gate de normalização para TTS (datas, números, moedas e siglas)</strong>
            <small>
              Converte valores como R$ 1.250,50, 16/12/2026 e 30% em fala natural antes da síntese.
            </small>
          </span>
        </label>

        <div className="vcp-subpanel" data-testid="voice-pronunciations-editor">
          <div className="vcp-subpanel__head">
            <h4 className="vcp-subpanel__title">Pronúncias customizadas</h4>
            <span className="vcp-hint">Ex.: Orin → Órin, Educly → Educli</span>
          </div>

          {pronunciationEntries.length > 0 ? (
            <ul className="vcp-pron-list" data-testid="voice-pronunciations-list">
              {pronunciationEntries.map(([term, spoken]) => (
                <li key={term} className="vcp-pron-item">
                  <span className="vcp-pron-item__pair">
                    <code className="vcp-pron-item__term">{term}</code>
                    <span className="vcp-pron-item__arrow" aria-hidden="true">
                      →
                    </span>
                    <span className="vcp-pron-item__spoken">{spoken}</span>
                  </span>
                  <button
                    type="button"
                    className="vcp-btn vcp-btn--danger-ghost vcp-btn--xs"
                    data-testid={`voice-pronunciation-remove-${term}`}
                    aria-label={`Remover pronúncia de ${term}`}
                    onClick={() => handleRemovePronunciation(term)}
                  >
                    Remover
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="vcp-hint">Nenhuma pronúncia customizada cadastrada.</p>
          )}

          <div className="vcp-pron-form">
            <input
              type="text"
              className="vcp-input"
              aria-label="Termo original"
              placeholder="Termo (ex.: Orin)"
              data-testid="voice-pronunciation-term-input"
              maxLength={MAX_PRONUNCIATION_TERM_LEN}
              value={newTerm}
              onChange={(event) => {
                setNewTerm(event.target.value)
                if (pronError) setPronError(null)
              }}
              onKeyDown={(event) => {
                if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
                  event.preventDefault()
                  if (!newSpoken.trim()) {
                    spokenInputRef.current?.focus()
                  } else {
                    handleAddPronunciation()
                  }
                }
              }}
            />
            <input
              ref={spokenInputRef}
              type="text"
              className="vcp-input"
              aria-label="Como falar"
              placeholder="Como falar (ex.: Órin)"
              data-testid="voice-pronunciation-spoken-input"
              maxLength={MAX_PRONUNCIATION_SPOKEN_LEN}
              value={newSpoken}
              onChange={(event) => {
                setNewSpoken(event.target.value)
                if (pronError) setPronError(null)
              }}
              onKeyDown={(event) => {
                if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
                  event.preventDefault()
                  handleAddPronunciation()
                }
              }}
            />
            <button
              type="button"
              className="vcp-btn vcp-btn--ghost vcp-btn--sm"
              data-testid="voice-pronunciation-add-button"
              disabled={!newTerm.trim() || !newSpoken.trim()}
              onClick={handleAddPronunciation}
            >
              Adicionar
            </button>
          </div>
          {pronError && (
            <p className="vcp-inline-error" role="alert" data-testid="voice-pronunciation-error">
              {pronError}
            </p>
          )}
        </div>
      </section>

      {savedNotice && (
        <p role="status" className="vcp-saved-notice" data-testid="voice-saved-notice">
          <svg
            className="vcp-saved-notice__icon"
            width="14"
            height="14"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2.2"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <polyline points="20 6 9 17 4 12" />
          </svg>
          <span>✓ Preferências de voz salvas</span>
        </p>
      )}
    </div>
  )
}
