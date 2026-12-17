import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import * as ConversationsApi from '../../../api/conversations'
import { LIVE_VOICE_PREVIEW_CONVERSATION_ID, type EngineDeviceMode } from '../../../api/liveVoice'
import { I18nProvider } from '../../../i18n'
import { LiveVoiceQuickSettings } from '../../conversations/LiveVoiceQuickSettings'
import { MicCapture } from '../../conversations/live/liveAudio'
import { SpeechOutput } from '../../conversations/live/liveSpeech'
import { loadLiveVoicePrefs, saveLiveVoicePrefs, DEFAULT_LIVE_VOICE_PREFS } from '../../conversations/live/liveVoicePrefs'
import { VoiceConfigPanel } from '../../voice/VoiceConfigPanel'
import { VoiceSettingsSection } from '../VoiceSettingsSection'

type MockCapabilitiesPayload = {
  stt: Record<string, unknown>
  tts: Record<string, unknown>
  recommended_stt: string
  recommended_tts: string
  default_stack: {
    installed: boolean
    state: 'idle' | 'running' | 'installed' | 'failed'
    percent: number
    device_mode: EngineDeviceMode
    size_hint_cpu: string
    size_hint_gpu: string
    engines: Record<string, unknown>
  }
  hardware: {
    has_cuda: boolean
    device_name: string | null
    free_vram_gb: number
    total_vram_gb: number
  }
}

function makeCapabilitiesPayload(overrides?: {
  hasCuda?: boolean
  deviceName?: string | null
  deviceMode?: EngineDeviceMode
  cohereState?: 'idle' | 'running' | 'installed' | 'failed'
  coherePercent?: number
  cohereStep?: string
  cohereMessage?: string
  libraState?: 'idle' | 'running' | 'installed' | 'failed'
  libraPercent?: number
  libraStep?: string
  libraMessage?: string
  kokoroInstalled?: boolean
}): MockCapabilitiesPayload {
  const hasCuda = overrides?.hasCuda ?? true
  const deviceMode: EngineDeviceMode = overrides?.deviceMode ?? (hasCuda ? 'auto' : 'cpu')
  const effectiveGpu = hasCuda && deviceMode !== 'cpu'
  const cohereState = overrides?.cohereState ?? 'idle'
  const libraState = overrides?.libraState ?? 'idle'
  const cohereInstalled = cohereState === 'installed'
  const libraInstalled = libraState === 'installed'
  const kokoroInstalled = overrides?.kokoroInstalled ?? false
  const bothInstalled = cohereInstalled && libraInstalled
  const anyRunning = cohereState === 'running' || libraState === 'running'
  const coherePercent = overrides?.coherePercent ?? (cohereInstalled ? 100 : 0)
  const libraPercent = overrides?.libraPercent ?? (libraInstalled ? 100 : 0)

  const cohereInstall = {
    engine: 'cohere_stt',
    label: 'Cohere Transcribe 2 Nano',
    installed: cohereInstalled,
    state: cohereState,
    step: overrides?.cohereStep ?? (cohereState === 'running' ? 'download' : ''),
    message: overrides?.cohereMessage ?? (cohereState === 'running' ? 'Baixando pesos ONNX' : ''),
    percent: coherePercent,
    device: effectiveGpu ? 'cuda' : 'cpu',
    device_mode: deviceMode,
    backend_kind: effectiveGpu ? 'cuda' : 'onnx',
    size_hint: effectiveGpu ? '~1.2 GB' : '~284 MB',
    size_hint_cpu: '~284 MB',
    size_hint_gpu: '~1.2 GB',
    gpu: hasCuda,
  }

  const libraInstall = {
    engine: 'libra_tts',
    label: 'Libra-TTS',
    installed: libraInstalled,
    state: libraState,
    step: overrides?.libraStep ?? (libraState === 'running' ? 'warmup' : ''),
    message: overrides?.libraMessage ?? (libraState === 'running' ? 'Aquecendo sintetizador' : ''),
    percent: libraPercent,
    device: effectiveGpu ? 'cuda' : 'cpu',
    device_mode: deviceMode,
    backend_kind: effectiveGpu ? 'cuda' : 'onnx',
    size_hint: effectiveGpu ? '~2.4 GB' : '~1.4 GB',
    size_hint_cpu: '~1.4 GB',
    size_hint_gpu: '~2.4 GB',
    gpu: hasCuda,
  }

  return {
    stt: {
      cohere_local: {
        available: cohereInstalled,
        reason: cohereInstalled ? '' : 'Não instalado',
        model_id: 'cohere-transcribe-2.0-nano',
        device: hasCuda ? 'cuda' : 'cpu',
        backend_kind: hasCuda ? 'cuda' : 'onnx',
        models: [],
        voices: [],
        install: cohereInstall,
      },
      local_sidecar: {
        available: false,
        reason: 'Não instalado',
        model_id: null,
        models: [],
        voices: [],
        install: {
          engine: 'whisper',
          label: 'Whisper local',
          installed: false,
          state: 'idle',
          step: '',
          message: '',
          percent: 0,
          device: null,
          backend_kind: null,
          size_hint: '~480 MB',
          gpu: false,
        },
      },
      openai: { available: false, reason: 'Sem chave', model_id: null, models: [], voices: [] },
      openrouter: { available: false, reason: 'Sem chave', model_id: null, models: [], voices: [] },
      groq: { available: false, reason: 'Sem chave', model_id: null, models: [], voices: [] },
    },
    tts: {
      libra_local: {
        available: libraInstalled,
        reason: libraInstalled ? '' : 'Não instalado',
        model_id: 'libra-tts',
        device: hasCuda ? 'cuda' : 'cpu',
        backend_kind: hasCuda ? 'cuda' : 'onnx',
        models: [],
        voices: ['sofia', 'nina', 'aliya', 'maya', 'omar', 'jon', 'bob', 'sam'],
        default_voice: 'sofia',
        styles: [
          'warm',
          'calm',
          'cheerful',
          'excited',
          'serious',
          'documentary',
          'tender',
          'wry',
          'whispering',
          'dramatic',
          'sad',
          'frightened',
        ],
        paces: ['slow', 'normal', 'fast'],
        supports_inline_tags: true,
        supports_streaming: true,
        normalization_profile: 'strict_spoken',
        install: libraInstall,
      },
      kokoro: {
        available: kokoroInstalled,
        reason: kokoroInstalled ? '' : 'Não instalado',
        model_id: 'kokoro',
        models: [],
        voices: ['pf_dora', 'pm_alex'],
        install: {
          engine: 'kokoro',
          label: 'Kokoro',
          installed: kokoroInstalled,
          state: kokoroInstalled ? 'installed' : 'idle',
          step: '',
          message: '',
          percent: kokoroInstalled ? 100 : 0,
          device: kokoroInstalled ? 'cpu' : null,
          device_mode: 'cpu',
          backend_kind: kokoroInstalled ? 'onnx' : null,
          size_hint: '~350 MB',
          size_hint_cpu: '~350 MB',
          size_hint_gpu: '~350 MB',
          gpu: false,
        },
      },
      chatterbox: {
        available: false,
        reason: 'Não instalado',
        model_id: 'chatterbox-multilingual',
        models: [],
        voices: ['default'],
        voice_clips: [{ id: 'default', name: 'Voz padrão do Chatterbox' }],
        install: {
          engine: 'chatterbox',
          label: 'Chatterbox',
          installed: false,
          state: 'idle',
          step: '',
          message: '',
          percent: 0,
          device: null,
          backend_kind: null,
          size_hint: '~1.8 GB',
          gpu: false,
        },
      },
      openai: { available: false, reason: 'Sem chave', model_id: null, models: [], voices: [] },
      openrouter: { available: false, reason: 'Sem chave', model_id: null, models: [], voices: [] },
    },
    recommended_stt: cohereInstalled ? 'cohere_local' : 'browser',
    recommended_tts: libraInstalled ? 'libra_local' : 'browser',
    default_stack: {
      installed: bothInstalled,
      state: bothInstalled ? 'installed' : anyRunning ? 'running' : 'idle',
      percent: Math.round((coherePercent + libraPercent) / 2),
      device_mode: deviceMode,
      size_hint_cpu: '~350 MB + ~1,7 GB',
      size_hint_gpu: '~3,4 GB + ~3,5 GB',
      engines: {
        cohere_stt: cohereInstall,
        libra_tts: libraInstall,
      },
    },
    hardware: {
      has_cuda: hasCuda,
      device_name: overrides?.deviceName ?? (hasCuda ? 'NVIDIA RTX 4070' : null),
      free_vram_gb: hasCuda ? 10 : 0,
      total_vram_gb: hasCuda ? 12 : 0,
    },
  }
}

function makeClient(fetchImpl: typeof fetch) {
  return new ApiClient({
    fetchImpl,
    csrfToken: 'test-csrf',
    maxAttempts: 1,
    createIdempotencyKey: () => 'test-key',
  })
}

describe('VoiceConfigPanel (Phase 6)', () => {
  beforeEach(() => {
    window.localStorage.clear()
    saveLiveVoicePrefs({ ...DEFAULT_LIVE_VOICE_PREFS })
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('renders default local stack card with detected hardware, triggers 1-click install, polls progress, and activates cohere_local + libra_local on completion', async () => {
    let capsStage: 'idle' | 'running' | 'installed' = 'idle'
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/v1/live-voice/engines/default-stack/install') && method === 'POST') {
        capsStage = 'running'
        const payload = makeCapabilitiesPayload({
          hasCuda: true,
          deviceName: 'NVIDIA RTX 4070',
          cohereState: 'running',
          coherePercent: 42,
          cohereStep: 'download',
          cohereMessage: 'Baixando Cohere 2 Nano',
          libraState: 'running',
          libraPercent: 18,
          libraStep: 'packages',
          libraMessage: 'Instalando libra-tts',
        })
        return Promise.resolve(
          new Response(JSON.stringify(payload.default_stack), {
            status: 202,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      if (url.includes('/v1/live-voice/capabilities')) {
        const payload =
          capsStage === 'idle'
            ? makeCapabilitiesPayload({ hasCuda: true, deviceName: 'NVIDIA RTX 4070' })
            : capsStage === 'running'
              ? makeCapabilitiesPayload({
                  hasCuda: true,
                  deviceName: 'NVIDIA RTX 4070',
                  cohereState: 'running',
                  coherePercent: 75,
                  cohereStep: 'warmup',
                  cohereMessage: 'Aquecendo modelo STT',
                  libraState: 'running',
                  libraPercent: 60,
                  libraStep: 'download',
                  libraMessage: 'Baixando vozes Libra-TTS',
                })
              : makeCapabilitiesPayload({
                  hasCuda: true,
                  deviceName: 'NVIDIA RTX 4070',
                  cohereState: 'installed',
                  libraState: 'installed',
                })
        return Promise.resolve(
          new Response(JSON.stringify(payload), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      return Promise.resolve(
        new Response(JSON.stringify({}), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    })

    const client = makeClient(fetchImpl)
    render(
      <I18nProvider initialLocale="pt-BR">
        <VoiceConfigPanel mode="settings" client={client} />
      </I18nProvider>,
    )

    expect(await screen.findByText(/Voz Local Padrão do Orin/i)).toBeInTheDocument()
    expect(screen.getByTestId('voice-hardware-badge')).toHaveTextContent('GPU NVIDIA CUDA')
    expect(screen.getByTestId('voice-hardware-badge')).toHaveTextContent('NVIDIA RTX 4070')
    expect(screen.getByTestId('voice-stack-status-cohere_stt')).toHaveTextContent('Não instalado')
    expect(screen.getByTestId('voice-stack-status-libra_tts')).toHaveTextContent('Não instalado')

    vi.useFakeTimers()
    const installBtn = screen.getByTestId('voice-install-default-stack-button')
    expect(installBtn).toHaveTextContent('Baixar e configurar voz local')

    await act(async () => {
      fireEvent.click(installBtn)
      await Promise.resolve()
    })

    expect(fetchImpl).toHaveBeenCalledWith(
      expect.stringContaining('/v1/live-voice/engines/default-stack/install'),
      expect.objectContaining({ method: 'POST' }),
    )
    expect(screen.getByTestId('voice-stack-status-cohere_stt')).toHaveTextContent('Instalando…')
    expect(screen.getByTestId('voice-progress-cohere_stt')).toHaveTextContent('42%')

    // Poll tick 1 (1500ms) -> still running at higher progress
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1550)
    })
    expect(screen.getByTestId('voice-progress-cohere_stt')).toHaveTextContent('75%')
    expect(screen.getByTestId('voice-progress-libra_tts')).toHaveTextContent('60%')

    // Poll tick 2 (1500ms) -> both installed -> auto-activates cohere_local + libra_local
    capsStage = 'installed'
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1550)
    })

    expect(screen.getByTestId('voice-stack-status-cohere_stt')).toHaveTextContent('Pronto · GPU')
    expect(screen.getByTestId('voice-stack-status-libra_tts')).toHaveTextContent('Pronto · GPU')

    const persisted = loadLiveVoicePrefs()
    expect(persisted.stt).toBe('cohere_local')
    expect(persisted.tts).toBe('libra_local')
  })

  it('persists Libra-TTS voice (sofia -> jon), style (warm), pace (fast), and expressive tags toggle', async () => {
    const user = userEvent.setup()
    const payload = makeCapabilitiesPayload({
      hasCuda: false,
      cohereState: 'installed',
      libraState: 'installed',
    })
    const client = makeClient(
      vi.fn<typeof fetch>(() =>
        Promise.resolve(
          new Response(JSON.stringify(payload), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        ),
      ),
    )

    render(
      <I18nProvider initialLocale="pt-BR">
        <VoiceConfigPanel mode="settings" client={client} />
      </I18nProvider>,
    )

    await screen.findByTestId('voice-libra-controls')
    expect(screen.getByTestId('voice-hardware-badge')).toHaveTextContent('CPU ONNX')
    expect(screen.getByTestId('voice-libra-voice-sofia')).toHaveAttribute('aria-checked', 'true')

    await user.click(screen.getByTestId('voice-libra-voice-jon'))
    expect(screen.getByTestId('voice-libra-voice-jon')).toHaveAttribute('aria-checked', 'true')

    await user.selectOptions(screen.getByTestId('voice-tts-style-select'), 'warm')
    await user.selectOptions(screen.getByTestId('voice-tts-pace-select'), 'fast')
    await user.click(screen.getByTestId('voice-expressive-tags-toggle'))

    const saved = loadLiveVoicePrefs()
    expect(saved.ttsVoices['libra_local:libra-tts']).toBe('jon')
    expect(saved.ttsStyle).toBe('warm')
    expect(saved.ttsPace).toBe('fast')
    expect(saved.expressiveTagsEnabled).toBe(false)

    const notice = screen.getByTestId('voice-saved-notice')
    expect(notice).toHaveTextContent('Preferências de voz salvas')
    expect(/\p{Extended_Pictographic}/u.test(notice.textContent ?? '')).toBe(false)
  })

  it('adds and removes custom pronunciations and toggles the TTS Normalization Gate', async () => {
    const user = userEvent.setup()
    const payload = makeCapabilitiesPayload({ cohereState: 'installed', libraState: 'installed' })
    const client = makeClient(
      vi.fn<typeof fetch>(() =>
        Promise.resolve(
          new Response(JSON.stringify(payload), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        ),
      ),
    )

    render(
      <I18nProvider initialLocale="pt-BR">
        <VoiceConfigPanel mode="settings" client={client} />
      </I18nProvider>,
    )

    await screen.findByTestId('voice-pronunciations-editor')

    await user.type(screen.getByTestId('voice-pronunciation-term-input'), 'Orin')
    await user.type(screen.getByTestId('voice-pronunciation-spoken-input'), 'Órin')
    await user.click(screen.getByTestId('voice-pronunciation-add-button'))

    await user.type(screen.getByTestId('voice-pronunciation-term-input'), 'Educly')
    await user.type(screen.getByTestId('voice-pronunciation-spoken-input'), 'Educli')
    await user.click(screen.getByTestId('voice-pronunciation-add-button'))

    expect(loadLiveVoicePrefs().customPronunciations).toEqual({
      Orin: 'Órin',
      Educly: 'Educli',
    })

    await user.click(screen.getByTestId('voice-pronunciation-remove-Orin'))
    expect(loadLiveVoicePrefs().customPronunciations).toEqual({
      Educly: 'Educli',
    })

    const normToggle = screen.getByTestId('voice-normalization-toggle')
    expect(normToggle).toBeChecked()
    await user.click(normToggle)
    expect(loadLiveVoicePrefs().normalizationEnabled).toBe(false)
  })

  it('persists dictation controls (auto-send, live preview, verbatim mode) and supports uninstallEngine while disabling uninstall during active install', async () => {
    const user = userEvent.setup()
    let cohereState: 'installed' | 'idle' = 'installed'
    let libraState: 'installed' | 'running' = 'installed'

    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/v1/live-voice/engines/cohere_stt') && method === 'DELETE') {
        cohereState = 'idle'
        return Promise.resolve(
          new Response(
            JSON.stringify({
              engine: 'cohere_stt',
              label: 'Cohere Transcribe 2 Nano',
              installed: false,
              state: 'idle',
              step: '',
              message: '',
              percent: 0,
              deleted: true,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      if (url.includes('/v1/live-voice/capabilities')) {
        return Promise.resolve(
          new Response(
            JSON.stringify(makeCapabilitiesPayload({ cohereState, libraState })),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      return Promise.resolve(
        new Response(JSON.stringify({}), { status: 200, headers: { 'Content-Type': 'application/json' } }),
      )
    })

    const client = makeClient(fetchImpl)
    const { unmount } = render(
      <I18nProvider initialLocale="pt-BR">
        <VoiceConfigPanel mode="settings" client={client} />
      </I18nProvider>,
    )

    await screen.findByTestId('voice-uninstall-cohere_stt-button')

    // Dictation controls
    await user.click(screen.getByTestId('voice-dictation-auto-send-toggle'))
    await user.click(screen.getByTestId('voice-dictation-live-preview-toggle'))
    await user.selectOptions(screen.getByTestId('voice-dictation-mode-select'), 'verbatim')

    const prefsAfterDictation = loadLiveVoicePrefs()
    expect(prefsAfterDictation.dictationAutoSend).toBe(true)
    expect(prefsAfterDictation.dictationLivePreview).toBe(false)
    expect(prefsAfterDictation.dictationMode).toBe('verbatim')

    // Uninstall cohere_stt with inline 2-step confirmation (cancel first, then confirm)
    await user.click(screen.getByTestId('voice-uninstall-cohere_stt-button'))
    expect(screen.getByTestId('voice-confirm-uninstall-cohere_stt-button')).toBeInTheDocument()
    expect(fetchImpl).not.toHaveBeenCalledWith(
      expect.stringContaining('/v1/live-voice/engines/cohere_stt'),
      expect.objectContaining({ method: 'DELETE' }),
    )
    await user.click(screen.getByTestId('voice-cancel-uninstall-cohere_stt-button'))
    expect(screen.queryByTestId('voice-confirm-uninstall-cohere_stt-button')).not.toBeInTheDocument()

    await user.click(screen.getByTestId('voice-uninstall-cohere_stt-button'))
    await user.click(screen.getByTestId('voice-confirm-uninstall-cohere_stt-button'))
    await waitFor(() => {
      expect(fetchImpl).toHaveBeenCalledWith(
        expect.stringContaining('/v1/live-voice/engines/cohere_stt'),
        expect.objectContaining({ method: 'DELETE' }),
      )
    })
    await waitFor(() => {
      expect(screen.getByTestId('voice-stack-status-cohere_stt')).toHaveTextContent('Não instalado')
    })
    unmount()

    // Verify uninstall button is disabled while another engine is installing
    cohereState = 'installed'
    libraState = 'running'
    render(
      <I18nProvider initialLocale="pt-BR">
        <VoiceConfigPanel mode="settings" client={client} />
      </I18nProvider>,
    )

    const uninstallDuringInstall = await screen.findByTestId('voice-uninstall-cohere_stt-button')
    expect(uninstallDuringInstall).toBeDisabled()
  })

  it('triggers voice sample test with PT-BR normalization sentence and preserves VoiceSettingsSection and LiveVoiceQuickSettings testids', async () => {
    const user = userEvent.setup()
    const payload = makeCapabilitiesPayload({ cohereState: 'installed', libraState: 'installed' })
    const client = makeClient(
      vi.fn<typeof fetch>(() =>
        Promise.resolve(
          new Response(JSON.stringify(payload), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        ),
      ),
    )

    const sendConfig = vi.fn()
    const sendSpeakText = vi.fn()
    const close = vi.fn()
    const playPcmSpy = vi.spyOn(SpeechOutput.prototype, 'playPcm').mockImplementation(() => {})
    const connectSpy = vi
      .spyOn(ConversationsApi, 'connectLiveVoiceSession')
      .mockImplementation((_id, onEvent) => {
        queueMicrotask(() => {
          onEvent({ type: 'session.ready', session_id: 'preview-1' } as never)
          onEvent({
            type: 'tts.chunk',
            clean_text: 'Oi! Hoje é 16/12/2026,',
            pcm_base64: 'AAAA',
            sample_rate: 24000,
            chunk_seq: 1,
          } as never)
          onEvent({
            type: 'tts.chunk',
            clean_text: 'o total ficou em R$ 1.250,50 com 30% de desconto.',
            pcm_base64: 'BBBB',
            sample_rate: 24000,
            chunk_seq: 2,
          } as never)
        })
        return {
          sendConfig,
          sendSpeakText,
          sendBargeIn: vi.fn(),
          sendPlaybackProgress: vi.fn(),
          sendSpeechEnd: vi.fn(),
          sendPcmFrame: vi.fn(),
          sendAudioReset: vi.fn(),
          isOpen: () => true,
          close,
        }
      })

    const { unmount } = render(
      <MemoryRouter initialEntries={['/settings/pulse-voice']}>
        <I18nProvider initialLocale="pt-BR">
          <VoiceSettingsSection client={client} />
        </I18nProvider>
      </MemoryRouter>,
    )

    expect(screen.getByTestId('settings-voice-section')).toBeInTheDocument()
    expect(screen.getByTestId('voice-stt-select')).toBeInTheDocument()
    expect(screen.getByTestId('voice-tts-select')).toBeInTheDocument()
    expect(screen.getByTestId('voice-rate-slider')).toBeInTheDocument()
    expect(screen.getByTestId('voice-barge-in-toggle')).toBeInTheDocument()
    expect(screen.getByTestId('voice-wake-word-toggle')).toBeInTheDocument()

    await screen.findByTestId('voice-libra-controls')
    await user.click(screen.getByTestId('voice-test-sample-button'))

    await waitFor(() => {
      expect(connectSpy).toHaveBeenCalledWith(
        LIVE_VOICE_PREVIEW_CONVERSATION_ID,
        expect.any(Function),
        expect.objectContaining({ onStatus: expect.any(Function) }),
      )
      expect(sendConfig).toHaveBeenCalledWith(
        expect.objectContaining({
          tts_provider: 'libra_local',
          language: 'pt-BR',
          normalization_profile: null,
        }),
      )
      expect(sendSpeakText).toHaveBeenCalledWith(
        'Oi! Hoje é 16/12/2026, o total ficou em R$ 1.250,50 com 30% de desconto.',
        expect.any(String),
      )
      // H1: does NOT close socket on 1st tts.chunk — receives and plays both streaming chunks
      expect(playPcmSpy).toHaveBeenCalledTimes(2)
      expect(close).not.toHaveBeenCalled()
    })

    // M1: toggling normalization off sends normalization_profile: 'off'
    await user.click(screen.getByTestId('voice-normalization-toggle'))
    await user.click(screen.getByTestId('voice-test-sample-button'))

    await waitFor(() => {
      expect(sendConfig).toHaveBeenLastCalledWith(
        expect.objectContaining({
          tts_provider: 'libra_local',
          normalization_profile: 'off',
        }),
      )
    })
    unmount()

    // LiveVoiceQuickSettings drawer mode: M6 mic must NOT auto-open + L3 backdrop click closes
    const micOpenSpy = vi.spyOn(MicCapture, 'open')
    const onClose = vi.fn()
    render(
      <I18nProvider initialLocale="pt-BR">
        <LiveVoiceQuickSettings isOpen client={client} companionName="Orin" onClose={onClose} />
      </I18nProvider>,
    )

    expect(screen.getByTestId('live-voice-quick-settings')).toBeInTheDocument()
    expect(screen.getByTestId('voice-config-panel')).toHaveAttribute('data-mode', 'drawer')
    expect(micOpenSpy).not.toHaveBeenCalled()

    // L3: backdrop mousedown closes drawer
    fireEvent.mouseDown(screen.getByTestId('live-voice-quick-settings'))
    expect(onClose).toHaveBeenCalledTimes(1)

    await user.click(screen.getByTestId('live-quick-close-button'))
    expect(onClose).toHaveBeenCalledTimes(2)
  })

  it('lets CUDA users choose CPU (ONNX · 0 VRAM) before install and switch mode when already installed', async () => {
    const user = userEvent.setup()
    let installedMode: EngineDeviceMode = 'auto'
    let stackInstalled = false

    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/v1/live-voice/engines/default-stack/install') && method === 'POST') {
        const body = init?.body ? (JSON.parse(String(init.body)) as { device_mode?: EngineDeviceMode }) : {}
        installedMode = body.device_mode === 'cpu' ? 'cpu' : 'auto'
        stackInstalled = true
        const payload = makeCapabilitiesPayload({
          hasCuda: true,
          deviceName: 'NVIDIA RTX 4070',
          deviceMode: installedMode,
          cohereState: 'installed',
          libraState: 'installed',
        })
        return Promise.resolve(
          new Response(JSON.stringify(payload.default_stack), {
            status: 202,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      if (url.includes('/v1/live-voice/capabilities')) {
        const payload = makeCapabilitiesPayload({
          hasCuda: true,
          deviceName: 'NVIDIA RTX 4070',
          deviceMode: installedMode,
          cohereState: stackInstalled ? 'installed' : 'idle',
          libraState: stackInstalled ? 'installed' : 'idle',
        })
        return Promise.resolve(
          new Response(JSON.stringify(payload), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      return Promise.resolve(
        new Response(JSON.stringify({}), { status: 200, headers: { 'Content-Type': 'application/json' } }),
      )
    })

    const client = makeClient(fetchImpl)
    const { unmount } = render(
      <I18nProvider initialLocale="pt-BR">
        <VoiceConfigPanel mode="settings" client={client} />
      </I18nProvider>,
    )

    // Selector visible when CUDA GPU is detected
    await screen.findByTestId('voice-device-mode-selector')
    expect(screen.getByTestId('voice-device-mode-auto')).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByTestId('voice-device-mode-cpu')).toHaveAttribute('aria-checked', 'false')

    // Click CPU (ONNX · 0 VRAM) -> primary CTA updates & POST sends { device_mode: 'cpu' }
    await user.click(screen.getByTestId('voice-device-mode-cpu'))
    expect(screen.getByTestId('voice-device-mode-cpu')).toHaveAttribute('aria-checked', 'true')
    const installBtn = screen.getByTestId('voice-install-default-stack-button')
    expect(installBtn).toHaveTextContent('Baixar e configurar na CPU (0 VRAM)')

    await user.click(installBtn)
    await waitFor(() => {
      expect(fetchImpl).toHaveBeenCalledWith(
        expect.stringContaining('/v1/live-voice/engines/default-stack/install'),
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({ device_mode: 'cpu' }),
        }),
      )
    })
    unmount()

    // Now simulate already installed on GPU ('auto') and switching to CPU ('cpu')
    installedMode = 'auto'
    stackInstalled = true
    fetchImpl.mockClear()

    render(
      <I18nProvider initialLocale="pt-BR">
        <VoiceConfigPanel mode="settings" client={client} />
      </I18nProvider>,
    )

    await screen.findByTestId('voice-device-mode-selector')
    expect(screen.getByTestId('voice-device-mode-auto')).toHaveAttribute('aria-checked', 'true')
    expect(screen.queryByTestId('voice-switch-device-mode-button')).not.toBeInTheDocument()

    await user.click(screen.getByTestId('voice-device-mode-cpu'))
    const switchBtn = screen.getByTestId('voice-switch-device-mode-button')
    expect(switchBtn).toHaveTextContent('Trocar para CPU (0 VRAM)')

    await user.click(switchBtn)
    await waitFor(() => {
      expect(fetchImpl).toHaveBeenCalledWith(
        expect.stringContaining('/v1/live-voice/engines/default-stack/install'),
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({ device_mode: 'cpu' }),
        }),
      )
    })
  })

  it('reverts prefs.tts to auto when uninstalling kokoro after inline confirmation and shows clear error on sample socket close', async () => {
    const user = userEvent.setup()
    saveLiveVoicePrefs({ ...DEFAULT_LIVE_VOICE_PREFS, tts: 'kokoro' })
    let kokoroInstalled = true

    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/v1/live-voice/engines/kokoro') && method === 'DELETE') {
        kokoroInstalled = false
        return Promise.resolve(
          new Response(
            JSON.stringify({
              engine: 'kokoro',
              label: 'Kokoro',
              installed: false,
              state: 'idle',
              step: '',
              message: '',
              percent: 0,
              deleted: true,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      if (url.includes('/v1/live-voice/capabilities')) {
        return Promise.resolve(
          new Response(
            JSON.stringify(
              makeCapabilitiesPayload({
                cohereState: 'installed',
                libraState: 'installed',
                kokoroInstalled,
              }),
            ),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      return Promise.resolve(
        new Response(JSON.stringify({}), { status: 200, headers: { 'Content-Type': 'application/json' } }),
      )
    })

    vi.spyOn(ConversationsApi, 'connectLiveVoiceSession').mockImplementation((_id, _onEvent, options) => {
      queueMicrotask(() => options?.onStatus?.('closed'))
      return {
        sendConfig: vi.fn(),
        sendSpeakText: vi.fn(),
        sendBargeIn: vi.fn(),
        sendPlaybackProgress: vi.fn(),
        sendSpeechEnd: vi.fn(),
        sendPcmFrame: vi.fn(),
        sendAudioReset: vi.fn(),
        isOpen: () => false,
        close: vi.fn(),
      }
    })

    const client = makeClient(fetchImpl)
    render(
      <I18nProvider initialLocale="pt-BR">
        <VoiceConfigPanel mode="settings" client={client} />
      </I18nProvider>,
    )

    // H2: sample socket closing before first chunk displays clear error
    await screen.findByTestId('voice-uninstall-kokoro-button')
    await user.click(screen.getByTestId('voice-test-sample-button'))
    await waitFor(() => {
      expect(screen.getByTestId('voice-test-sample-status')).toHaveTextContent(
        'Não foi possível gerar a amostra (conexão encerrada).',
      )
    })

    // M4: confirm uninstall of kokoro reverts prefs.tts from 'kokoro' -> 'auto'
    await user.click(screen.getByTestId('voice-uninstall-kokoro-button'))
    await user.click(screen.getByTestId('voice-confirm-uninstall-kokoro-button'))
    await waitFor(() => {
      expect(loadLiveVoicePrefs().tts).toBe('auto')
    })
  })

  it('supports hybrid STT CPU + TTS GPU mode and per-engine CPU/GPU toggle', async () => {
    const user = userEvent.setup()

    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/v1/live-voice/engines/default-stack/install') && method === 'POST') {
        const payload = makeCapabilitiesPayload({
          hasCuda: true,
          deviceName: 'NVIDIA RTX 4060',
          cohereState: 'installed',
          libraState: 'installed',
        })
        return Promise.resolve(
          new Response(JSON.stringify(payload.default_stack), {
            status: 202,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      if (url.endsWith('/v1/live-voice/engines/cohere_stt/install') && method === 'POST') {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              engine: 'cohere_stt',
              label: 'Cohere Transcribe 2 Nano',
              installed: false,
              state: 'running',
              step: 'packages',
              message: 'Instalando…',
              percent: 50,
              device_mode: 'cpu',
            }),
            { status: 202, headers: { 'Content-Type': 'application/json' } },
          ),
        )
      }
      if (url.includes('/v1/live-voice/capabilities')) {
        const payload = makeCapabilitiesPayload({
          hasCuda: true,
          deviceName: 'NVIDIA RTX 4060',
          cohereState: 'idle',
          libraState: 'idle',
        })
        return Promise.resolve(
          new Response(JSON.stringify(payload), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      return Promise.resolve(
        new Response(JSON.stringify({}), { status: 200, headers: { 'Content-Type': 'application/json' } }),
      )
    })

    const client = makeClient(fetchImpl)
    const { unmount } = render(
      <I18nProvider initialLocale="pt-BR">
        <VoiceConfigPanel mode="settings" client={client} />
      </I18nProvider>,
    )

    await screen.findByTestId('voice-device-mode-hybrid')
    await user.click(screen.getByTestId('voice-device-mode-hybrid'))
    expect(screen.getByTestId('voice-device-mode-hybrid')).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByTestId('voice-engine-device-cohere_stt-cpu')).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByTestId('voice-engine-device-libra_tts-auto')).toHaveAttribute('aria-checked', 'true')

    // Per-engine install button uses the selected per-engine device mode (CPU for Cohere STT)
    await user.click(screen.getByTestId('voice-stack-install-cohere_stt-button'))
    await waitFor(() => {
      expect(fetchImpl).toHaveBeenCalledWith(
        expect.stringContaining('/v1/live-voice/engines/cohere_stt/install'),
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({ device_mode: 'cpu' }),
        }),
      )
    })
    unmount()

    // Full hybrid stack install sends per-engine modes (STT CPU + TTS GPU)
    fetchImpl.mockClear()
    render(
      <I18nProvider initialLocale="pt-BR">
        <VoiceConfigPanel mode="settings" client={client} />
      </I18nProvider>,
    )
    await screen.findByTestId('voice-device-mode-hybrid')
    await user.click(screen.getByTestId('voice-device-mode-hybrid'))
    await user.click(screen.getByTestId('voice-install-default-stack-button'))
    await waitFor(() => {
      expect(fetchImpl).toHaveBeenCalledWith(
        expect.stringContaining('/v1/live-voice/engines/default-stack/install'),
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({
            device_mode: 'auto',
            engine_device_modes: { cohere_stt: 'cpu', libra_tts: 'auto' },
          }),
        }),
      )
    })
  })
})
