import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { ApiClient } from '../../../api/client'
import * as ConversationsApi from '../../../api/conversations'
import * as LiveVoiceApi from '../../../api/liveVoice'
import { I18nProvider } from '../../../i18n'
import { LiveVoiceStage } from '../LiveVoiceStage'
import { BrowserRecognition } from '../live/browserRecognition'
import { LIVE_SAMPLE_RATE, MicCapture } from '../live/liveAudio'
import {
  AudioPlaybackWorklet,
  BINARY_TTS_HEADER_SIZE,
  decodeBinaryTtsFrame,
  PLAYBACK_SAMPLE_RATE,
} from '../live/livePlayback'
import { SpeechOutput } from '../live/liveSpeech'
import {
  DEFAULT_LIVE_VOICE_PREFS,
  loadLiveVoicePrefs,
  saveLiveVoicePrefs,
  type LiveVoicePrefs,
} from '../live/liveVoicePrefs'
import { useLiveVoice } from '../live/useLiveVoice'

function buildBinaryFrame(
  magic: string,
  epoch: number,
  chunkSeq: number,
  sampleRate: number,
  samples: Int16Array,
): ArrayBuffer {
  const buf = new ArrayBuffer(BINARY_TTS_HEADER_SIZE + samples.byteLength)
  const bytes = new Uint8Array(buf)
  for (let i = 0; i < 4; i += 1) {
    bytes[i] = magic.charCodeAt(i) & 0xff
  }
  const view = new DataView(buf)
  view.setUint32(4, epoch, true)
  view.setUint32(8, chunkSeq, true)
  view.setUint32(12, sampleRate, true)
  for (let i = 0; i < samples.length; i += 1) {
    view.setInt16(BINARY_TTS_HEADER_SIZE + i * 2, samples[i], true)
  }
  return buf
}

function makeLibraCapabilities(): LiveVoiceApi.LiveVoiceCapabilities {
  const empty = {
    available: false,
    reason: 'not installed',
    modelId: null,
    models: [],
    voices: [],
  }
  return {
    stt: {
      cohere_local: {
        available: true,
        reason: 'ready',
        modelId: 'cohere-transcribe-2.0-nano',
        models: [],
        voices: [],
      },
      local_sidecar: empty,
      openai: empty,
      openrouter: empty,
      groq: empty,
    },
    tts: {
      libra_local: {
        available: true,
        reason: 'ready',
        modelId: 'libra-tts',
        models: [
          {
            id: 'libra-tts',
            name: 'Libra-TTS (24 kHz)',
            vendor: 'local',
            voices: ['nina', 'sofia', 'aliya', 'maya', 'omar', 'jon', 'bob', 'sam'],
            supportsInstructions: false,
          },
        ],
        voices: ['nina', 'sofia', 'aliya', 'maya', 'omar', 'jon', 'bob', 'sam'],
        defaultVoice: 'sofia',
        styles: ['warm', 'calm', 'cheerful', 'excited', 'serious', 'documentary'],
        paces: ['slow', 'normal', 'fast'],
        supportsInlineTags: true,
        supportsStreaming: true,
      },
      openai: empty,
      openrouter: empty,
      kokoro: empty,
      chatterbox: empty,
    },
    recommendedStt: 'cohere_local',
    recommendedTts: 'libra_local',
    hardware: { hasCuda: true, deviceName: 'RTX', freeVramGb: 6, totalVramGb: 8 },
  }
}

function makeFakeClient(): ApiClient {
  return {
    socketCsrfToken: () => 'csrf-test-token',
    resolveUrl: (path: string) => `http://127.0.0.1:8787${path}`,
    request: vi.fn(),
    createMutationIntent: () => ({ idempotencyKey: 'key-1' }),
    hasCustomAuthHeader: () => false,
  } as unknown as ApiClient
}

function makeWrapper(locale: 'pt-BR' | 'en' = 'pt-BR') {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <I18nProvider initialLocale={locale}>{children}</I18nProvider>
  }
}

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.restoreAllMocks()
  try {
    window.localStorage.clear()
  } catch {
    // Ignore storage errors
  }
})

describe('Phase 5B — Binary TTS decoder & connectLiveVoiceSession', () => {
  it('decodes a valid 16-byte ORIN little-endian frame and rejects invalid magic or truncated frames', () => {
    const pcm = Int16Array.from([0, 1200, -1200, 32767, -32768])
    const buf = buildBinaryFrame('ORIN', 7, 42, 24000, pcm)

    const decoded = decodeBinaryTtsFrame(buf)
    expect(decoded).not.toBeNull()
    expect(decoded?.epoch).toBe(7)
    expect(decoded?.chunkSeq).toBe(42)
    expect(decoded?.sampleRate).toBe(24000)
    expect(Array.from(decoded!.pcm)).toEqual([0, 1200, -1200, 32767, -32768])

    // Invalid magic
    const badMagic = buildBinaryFrame('NOPE', 1, 1, 24000, pcm)
    expect(decodeBinaryTtsFrame(badMagic)).toBeNull()

    // Truncated (< 16 bytes)
    expect(decodeBinaryTtsFrame(new ArrayBuffer(12))).toBeNull()
    expect(decodeBinaryTtsFrame(new ArrayBuffer(0))).toBeNull()

    // Zero sample rate
    const zeroRate = buildBinaryFrame('ORIN', 1, 1, 0, pcm)
    expect(decodeBinaryTtsFrame(zeroRate)).toBeNull()
  })

  it('connectLiveVoiceSession sets binaryType=arraybuffer, uses baseUrl, decodes binary frames as tts.binary, and sends full-duplex control frames', () => {
    const created: Array<{
      url: string
      binaryType: string
      readyState: number
      sent: unknown[]
      onopen: (() => void) | null
      onmessage: ((ev: { data: unknown }) => void) | null
      onclose: ((ev: { code: number }) => void) | null
      send: (data: unknown) => void
      close: () => void
    }> = []

    class FakeWebSocket {
      static OPEN = 1
      static CLOSED = 3
      url: string
      binaryType = 'blob'
      readyState = FakeWebSocket.OPEN
      sent: unknown[] = []
      onopen: (() => void) | null = null
      onmessage: ((ev: { data: unknown }) => void) | null = null
      onclose: ((ev: { code: number }) => void) | null = null
      constructor(url: string) {
        this.url = url
        created.push(this)
      }
      send(data: unknown) {
        this.sent.push(data)
      }
      close() {
        this.readyState = FakeWebSocket.CLOSED
      }
    }

    const originalWs = window.WebSocket
    Object.defineProperty(window, 'WebSocket', { value: FakeWebSocket, configurable: true, writable: true })

    try {
      const events: ConversationsApi.LiveVoiceServerEvent[] = []
      const handle = ConversationsApi.connectLiveVoiceSession('conv-5b', (ev) => events.push(ev), {
        baseUrl: 'https://voice.orin.local:9443/api',
        csrfToken: 'tok-123',
      })

      expect(handle).not.toBeNull()
      expect(created).toHaveLength(1)
      expect(created[0].url).toBe('wss://voice.orin.local:9443/api/v1/conversations/conv-5b/live?csrf=tok-123')
      expect(created[0].binaryType).toBe('arraybuffer')

      // Binary frame -> tts.binary event
      const samples = Int16Array.from([500, -500, 1000])
      created[0].onmessage?.({ data: buildBinaryFrame('ORIN', 3, 9, 24000, samples) })
      expect(events).toHaveLength(1)
      expect(events[0].type).toBe('tts.binary')
      if (events[0].type === 'tts.binary') {
        expect(events[0].epoch).toBe(3)
        expect(events[0].chunk_seq).toBe(9)
        expect(events[0].sample_rate).toBe(24000)
        expect(Array.from(events[0].pcm)).toEqual([500, -500, 1000])
      }

      // Control frame helpers
      handle?.sendUserUtterance?.('Olá Orin')
      handle?.sendPlaybackIdle?.(3)
      handle?.sendPlaybackProgress(9, 180)
      expect(created[0].sent.map((raw) => JSON.parse(String(raw)))).toEqual([
        { type: 'user_utterance', text: 'Olá Orin' },
        { type: 'playback_idle', epoch: 3 },
        { type: 'playback_progress', chunk_seq: 9, played_ms: 180 },
      ])

      handle?.close()
    } finally {
      Object.defineProperty(window, 'WebSocket', { value: originalWs, configurable: true, writable: true })
    }
  })
})

describe('Phase 5B — AudioPlaybackWorklet (fallback playback)', () => {
  it('enqueues PCM16, tracks playbackPosition & outputLevel, ducks/restores, clears with fade, and fires onIdle', () => {
    vi.useFakeTimers()
    const onStart = vi.fn()
    const onProgress = vi.fn()
    const onIdle = vi.fn()

    const player = new AudioPlaybackWorklet({ onStart, onProgress, onIdle })
    // 240 ms of a loud tone at 24 kHz
    const samples = new Int16Array(Math.round(PLAYBACK_SAMPLE_RATE * 0.24))
    for (let i = 0; i < samples.length; i += 1) {
      samples[i] = i % 2 === 0 ? 12000 : -12000
    }

    player.enqueuePcm16(samples, PLAYBACK_SAMPLE_RATE, 1, 'Olá mundo')
    expect(player.playing).toBe(true)
    expect(onStart).toHaveBeenCalledWith(1, 'Olá mundo')
    expect(player.outputLevel()).toBeGreaterThan(0)

    // Advance partway and inspect playbackPosition + ducking
    vi.advanceTimersByTime(120)
    const pos = player.playbackPosition()
    expect(pos.chunkSeq).toBe(1)
    expect(pos.playedMs).toBeGreaterThanOrEqual(60)
    expect(pos.playedMs).toBeLessThanOrEqual(240)
    expect(onProgress).toHaveBeenCalled()

    player.setDucked(true)
    expect(player.ducked).toBe(true)
    player.setDucked(false)
    expect(player.ducked).toBe(false)

    // Advance past completion -> onIdle fires
    vi.advanceTimersByTime(200)
    expect(player.playing).toBe(false)
    expect(onIdle).toHaveBeenCalledTimes(1)

    // Enqueue again and clearWithFade() (silent by default) -> immediately stops WITHOUT firing onIdle
    player.enqueuePcm16(samples, PLAYBACK_SAMPLE_RATE, 2, 'Segunda frase')
    expect(player.playing).toBe(true)
    player.clearWithFade()
    expect(player.playing).toBe(false)
    expect(player.outputLevel()).toBe(0)
    expect(onIdle).toHaveBeenCalledTimes(1)

    // Explicit clearWithFade({ silent: false }) stops AND invokes onIdle
    player.enqueuePcm16(samples, PLAYBACK_SAMPLE_RATE, 3, 'Terceira frase')
    expect(player.playing).toBe(true)
    player.clearWithFade({ silent: false })
    expect(player.playing).toBe(false)
    expect(onIdle).toHaveBeenCalledTimes(2)

    player.dispose()
  })
})

describe('Phase 5B — useLiveVoice server-orchestrated full-duplex mode', () => {
  it('negotiates server orchestration, plays binary TTS with epoch guard, suppresses duplicate utterance/speak_text, handles duck/clear, and sends dynamic config without reconnecting', async () => {
    let serverEventHandler: ((ev: ConversationsApi.LiveVoiceServerEvent) => void) | null = null
    const sendConfigMock = vi.fn()
    const sendSpeakTextMock = vi.fn(() => true)
    const sendPlaybackIdleMock = vi.fn(() => true)
    const sendPlaybackProgressMock = vi.fn()
    const sendUserUtteranceMock = vi.fn(() => true)
    const onUtteranceMock = vi.fn()

    const connectSpy = vi.spyOn(ConversationsApi, 'connectLiveVoiceSession').mockImplementation((_cid, onEvent) => {
      serverEventHandler = onEvent
      return {
        isOpen: () => true,
        sendConfig: sendConfigMock,
        sendPcmFrame: vi.fn(),
        sendSpeechEnd: vi.fn(),
        sendAudioReset: vi.fn(),
        sendSpeakText: sendSpeakTextMock,
        sendPlaybackProgress: sendPlaybackProgressMock,
        sendPlaybackIdle: sendPlaybackIdleMock,
        sendUserUtterance: sendUserUtteranceMock,
        sendBargeIn: vi.fn(),
        close: vi.fn(),
      }
    })

    vi.spyOn(MicCapture, 'open').mockResolvedValue({
      level: 0,
      deviceLabel: 'Mic 5B',
      close: vi.fn(),
    } as unknown as MicCapture)

    const enqueueSpy = vi.spyOn(AudioPlaybackWorklet.prototype, 'enqueuePcm16')
    const duckSpy = vi.spyOn(AudioPlaybackWorklet.prototype, 'setDucked')
    const clearFadeSpy = vi.spyOn(AudioPlaybackWorklet.prototype, 'clearWithFade')

    const caps = makeLibraCapabilities()
    const client = makeFakeClient()
    const initialPrefs: LiveVoicePrefs = {
      ...DEFAULT_LIVE_VOICE_PREFS,
      tts: 'libra_local',
      stt: 'cohere_local',
      ttsStyle: 'warm',
      ttsPace: 'normal',
      expressiveTagsEnabled: true,
    }

    const { result, rerender } = renderHook(
      ({ prefs, speech }: { prefs: LiveVoicePrefs; speech: Array<{ id: string; text: string }> }) =>
        useLiveVoice({
          active: true,
          conversationId: 'conv-full-duplex',
          client,
          prefs,
          capabilities: caps,
          assistantSpeech: speech,
          assistantBusy: false,
          onUtterance: onUtteranceMock,
        }),
      {
        initialProps: { prefs: initialPrefs, speech: [] as Array<{ id: string; text: string }> },
        wrapper: makeWrapper('pt-BR'),
      },
    )

    await waitFor(() => {
      expect(sendConfigMock).toHaveBeenCalled()
    })

    // 1. Initial config negotiates server orchestration + binary TTS + style/pace/tags
    expect(sendConfigMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        orchestration: 'server',
        binary_tts: true,
        tts_provider: 'libra_local',
        tts_style: 'warm',
        tts_pace: 'normal',
        expressive_tags: true,
      }),
    )

    // 2. Server confirms server orchestration via config.updated
    act(() => {
      serverEventHandler?.({
        type: 'config.updated',
        voice_config: {},
        audio_epoch: 5,
        orchestration: 'server',
        binary_tts: true,
        state: 'listening',
      })
    })
    expect(result.current.orchestrationMode).toBe('server')
    expect(result.current.phase).toBe('listening')

    // 3. Server orchestrated stt.transcript must NOT call onUtterance again
    act(() => {
      serverEventHandler?.({
        type: 'stt.transcript',
        is_end_of_utterance: true,
        text: 'Quanto custa o plano?',
        audio_epoch: 5,
        orchestrated: true,
      })
    })
    expect(result.current.userText).toBe('Quanto custa o plano?')
    expect(onUtteranceMock).not.toHaveBeenCalled()

    // 4. assistantSpeech changes in server mode must NOT call sendSpeakText
    rerender({
      prefs: initialPrefs,
      speech: [{ id: 'speak:1', text: 'Não deve duplicar fala via speak_text.' }],
    })
    expect(sendSpeakTextMock).not.toHaveBeenCalled()

    // 5. session.state + assistant.status drive phase & workingLabel
    act(() => {
      serverEventHandler?.({ type: 'session.state', state: 'thinking', epoch: 5, turn_id: 'turn-1' })
      serverEventHandler?.({ type: 'assistant.status', status: 'working', label: 'Consultando agenda' })
    })
    expect(result.current.phase).toBe('working')
    expect(result.current.workingLabel).toBe('Consultando agenda')

    // 6. tts.meta + tts.binary: valid epoch plays, obsolete epoch is discarded
    const pcm = Int16Array.from(new Array(480).fill(5000)) // 20 ms at 24 kHz
    act(() => {
      serverEventHandler?.({ type: 'session.state', state: 'speaking', epoch: 5, turn_id: 'turn-1' })
      serverEventHandler?.({
        type: 'tts.meta',
        epoch: 5,
        chunk_seq: 1,
        sample_rate: 24000,
        duration_ms: 20,
        clean_text: 'O plano custa cem reais.',
        word_timings: [],
        provider: 'libra_local',
      })
      // Stale epoch 4 -> ignored
      serverEventHandler?.({
        type: 'tts.binary',
        epoch: 4,
        chunk_seq: 99,
        sample_rate: 24000,
        pcm,
      })
      // Current epoch 5 -> enqueued
      serverEventHandler?.({
        type: 'tts.binary',
        epoch: 5,
        chunk_seq: 1,
        sample_rate: 24000,
        pcm,
      })
    })

    expect(enqueueSpy).toHaveBeenCalledTimes(1)
    expect(enqueueSpy).toHaveBeenCalledWith(pcm, 24000, 1, 'O plano custa cem reais.')
    expect(result.current.assistantText).toBe('O plano custa cem reais.')

    // 7. audio.duck -> setDucked(true), audio.clear -> clearWithFade({ silent: true }) + new epoch (MUST NOT send bogus playback_idle(6))
    act(() => {
      serverEventHandler?.({ type: 'audio.duck', epoch: 5 })
    })
    expect(duckSpy).toHaveBeenCalledWith(true)

    act(() => {
      serverEventHandler?.({
        type: 'audio.clear',
        previous_epoch: 5,
        new_epoch: 6,
        interrupted_chunk_seq: 1,
        played_ms: 10,
        truncated_text: 'O plano',
        unspoken_text: 'custa cem reais.',
        system_receipt: '[interrupted]',
      })
    })
    expect(clearFadeSpy).toHaveBeenCalledWith({ silent: true })
    expect(sendPlaybackIdleMock).not.toHaveBeenCalledWith(6)

    // Old epoch 5 binary frame arriving after clear to epoch 6 is dropped
    act(() => {
      serverEventHandler?.({
        type: 'tts.binary',
        epoch: 5,
        chunk_seq: 2,
        sample_rate: 24000,
        pcm,
      })
    })
    expect(enqueueSpy).toHaveBeenCalledTimes(1)

    // 8. Dynamic live voice & style change sends new config on the SAME socket without reconnecting
    const callsBeforeUpdate = sendConfigMock.mock.calls.length
    expect(connectSpy).toHaveBeenCalledTimes(1)
    rerender({
      prefs: {
        ...initialPrefs,
        ttsVoices: { 'libra_local:libra-tts': 'maya' },
        ttsStyle: 'cheerful',
      },
      speech: [],
    })
    await waitFor(() => {
      expect(sendConfigMock.mock.calls.length).toBeGreaterThan(callsBeforeUpdate)
    })
    expect(connectSpy).toHaveBeenCalledTimes(1)
    expect(sendConfigMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        voice_id: 'maya',
        tts_style: 'cheerful',
      }),
    )
  })
})

describe('Phase 5B — LiveVoiceStage quick voice/style selectors & workingLabel', () => {
  it('displays voice and style quick selectors for libra_local, updates prefs & sends live config without reconnecting, and renders server workingLabel', async () => {
    saveLiveVoicePrefs({
      ...DEFAULT_LIVE_VOICE_PREFS,
      stt: 'cohere_local',
      tts: 'libra_local',
      ttsStyle: null,
    })

    let serverEventHandler: ((ev: ConversationsApi.LiveVoiceServerEvent) => void) | null = null
    const sendConfigMock = vi.fn()
    const connectSpy = vi.spyOn(ConversationsApi, 'connectLiveVoiceSession').mockImplementation((_cid, onEvent) => {
      serverEventHandler = onEvent
      return {
        isOpen: () => true,
        sendConfig: sendConfigMock,
        sendPcmFrame: vi.fn(),
        sendSpeechEnd: vi.fn(),
        sendAudioReset: vi.fn(),
        sendSpeakText: vi.fn(() => true),
        sendPlaybackProgress: vi.fn(),
        sendPlaybackIdle: vi.fn(() => true),
        sendUserUtterance: vi.fn(() => true),
        sendBargeIn: vi.fn(),
        close: vi.fn(),
      }
    })

    vi.spyOn(MicCapture, 'open').mockResolvedValue({
      level: 0,
      deviceLabel: 'Mic Stage',
      close: vi.fn(),
    } as unknown as MicCapture)

    vi.spyOn(LiveVoiceApi, 'getLiveVoiceCapabilities').mockResolvedValue(makeLibraCapabilities())

    render(
      <I18nProvider initialLocale="pt-BR">
        <LiveVoiceStage
          isOpen
          conversationId="conv-stage-5b"
          client={makeFakeClient()}
          companionName="Orin"
          reducedMotion
          onClose={vi.fn()}
        />
      </I18nProvider>,
    )

    const voiceSelect = (await screen.findByTestId('live-stage-voice-select')) as HTMLSelectElement
    const styleSelect = (await screen.findByTestId('live-stage-style-select')) as HTMLSelectElement

    expect(voiceSelect.options.length).toBe(8)
    expect(styleSelect.options[0].value).toBe('')
    expect(styleSelect.options[0].textContent).toBe('Natural')
    expect(styleSelect.options.length).toBeGreaterThan(1)

    // Change voice live
    fireEvent.change(voiceSelect, { target: { value: 'maya' } })
    await waitFor(() => {
      expect(loadLiveVoicePrefs().ttsVoices['libra_local:libra-tts']).toBe('maya')
      expect(sendConfigMock).toHaveBeenLastCalledWith(
        expect.objectContaining({
          tts_provider: 'libra_local',
          voice_id: 'maya',
        }),
      )
    })

    // Change style live
    fireEvent.change(styleSelect, { target: { value: 'warm' } })
    await waitFor(() => {
      expect(loadLiveVoicePrefs().ttsStyle).toBe('warm')
      expect(sendConfigMock).toHaveBeenLastCalledWith(
        expect.objectContaining({
          tts_provider: 'libra_local',
          voice_id: 'maya',
          tts_style: 'warm',
        }),
      )
    })

    // Still the exact same WebSocket connection (no reconnect!)
    expect(connectSpy).toHaveBeenCalledTimes(1)

    // Server workingLabel renders in orb status label
    act(() => {
      serverEventHandler?.({
        type: 'config.updated',
        voice_config: {},
        audio_epoch: 2,
        orchestration: 'server',
        binary_tts: true,
        state: 'thinking',
      })
      serverEventHandler?.({
        type: 'assistant.status',
        status: 'working',
        label: 'Lendo arquivos do projeto',
      })
    })

    await waitFor(() => {
      expect(screen.getByTestId('live-voice-state-label')).toHaveTextContent('Lendo arquivos do projeto')
    })
  })
})

describe('Phase 5 Red Team — Full-Duplex Regressions (H1, H2, C1, H4, H5, M3, M4, L3, L6)', () => {
  it('L3: preserves playbackPosition().chunkSeq === 0 when chunkSeq 1 is queued while chunk 0 is still playing', () => {
    vi.useFakeTimers()
    const onStart = vi.fn()
    const player = new AudioPlaybackWorklet({ onStart })

    const samples = new Int16Array(Math.round(PLAYBACK_SAMPLE_RATE * 0.25))
    for (let i = 0; i < samples.length; i += 1) {
      samples[i] = i % 2 === 0 ? 9000 : -9000
    }

    player.enqueuePcm16(samples, PLAYBACK_SAMPLE_RATE, 0, 'Primeiro chunk')
    player.enqueuePcm16(samples, PLAYBACK_SAMPLE_RATE, 1, 'Segundo chunk')

    vi.advanceTimersByTime(100)
    const posDuringZero = player.playbackPosition()
    expect(posDuringZero.chunkSeq).toBe(0)
    expect(posDuringZero.playedMs).toBeGreaterThanOrEqual(60)
    expect(posDuringZero.playedMs).toBeLessThan(250)

    // After chunk 0 completes (250ms), playbackPosition advances to chunk 1
    vi.advanceTimersByTime(220)
    const posDuringOne = player.playbackPosition()
    expect(posDuringOne.chunkSeq).toBe(1)

    player.dispose()
  })

  it('H1, H2, H4, M3, M4: handles audio.duck toggle, ignores stale audio.clear, flushes PTT in server mode, suppresses TURN_CANCELLED, and avoids idle barge_in', async () => {
    let serverEventHandler: ((ev: ConversationsApi.LiveVoiceServerEvent) => void) | null = null
    const sendConfigMock = vi.fn()
    const sendSpeechEndMock = vi.fn()
    const sendBargeInMock = vi.fn()
    const sendPlaybackIdleMock = vi.fn(() => true)

    vi.spyOn(ConversationsApi, 'connectLiveVoiceSession').mockImplementation((_cid, onEvent) => {
      serverEventHandler = onEvent
      return {
        isOpen: () => true,
        sendConfig: sendConfigMock,
        sendPcmFrame: vi.fn(),
        sendSpeechEnd: sendSpeechEndMock,
        sendAudioReset: vi.fn(),
        sendSpeakText: vi.fn(() => true),
        sendPlaybackProgress: vi.fn(),
        sendPlaybackIdle: sendPlaybackIdleMock,
        sendUserUtterance: vi.fn(() => true),
        sendBargeIn: sendBargeInMock,
        close: vi.fn(),
      }
    })

    vi.spyOn(MicCapture, 'open').mockResolvedValue({
      level: 0,
      deviceLabel: 'Mic RedTeam',
      close: vi.fn(),
    } as unknown as MicCapture)

    const enqueueSpy = vi.spyOn(AudioPlaybackWorklet.prototype, 'enqueuePcm16')
    const duckSpy = vi.spyOn(AudioPlaybackWorklet.prototype, 'setDucked')
    const clearFadeSpy = vi.spyOn(AudioPlaybackWorklet.prototype, 'clearWithFade')

    const caps = makeLibraCapabilities()
    const client = makeFakeClient()
    const onUtterance = vi.fn()
    const prefs: LiveVoicePrefs = {
      ...DEFAULT_LIVE_VOICE_PREFS,
      stt: 'cohere_local',
      tts: 'libra_local',
      ttsStyle: 'warm',
    }

    const { result } = renderHook(
      () =>
        useLiveVoice({
          active: true,
          conversationId: 'conv-red-team',
          client,
          prefs,
          capabilities: caps,
          assistantSpeech: [],
          assistantBusy: false,
          onUtterance,
          pushToTalk: true,
        }),
      { wrapper: makeWrapper('pt-BR') },
    )

    await waitFor(() => {
      expect(sendConfigMock).toHaveBeenCalled()
    })

    // Enter server mode at epoch 7, listening (idle)
    act(() => {
      serverEventHandler?.({
        type: 'config.updated',
        voice_config: {},
        audio_epoch: 7,
        orchestration: 'server',
        binary_tts: true,
        state: 'listening',
      })
    })
    expect(result.current.orchestrationMode).toBe('server')
    expect(result.current.phase).toBe('listening')

    // M4: interrupt() while idle (listening) must NOT send barge_in
    act(() => {
      result.current.interrupt()
    })
    expect(sendBargeInMock).not.toHaveBeenCalled()

    // H4: setPushToTalkHeld(false) in server mode sends audio_speech_end immediately
    act(() => {
      result.current.setPushToTalkHeld(true)
      result.current.setPushToTalkHeld(false)
    })
    expect(sendSpeechEndMock).toHaveBeenCalledWith('', 0, { sample_rate: LIVE_SAMPLE_RATE })

    // M3: turn.failed with TURN_CANCELLED or cancelled does not set issue or error phase
    act(() => {
      serverEventHandler?.({
        type: 'turn.failed',
        epoch: 7,
        code: 'TURN_CANCELLED',
        message: 'Turn cancelled by barge-in',
      })
      serverEventHandler?.({
        type: 'turn.failed',
        epoch: 7,
        code: 'cancelled',
        message: 'Cancelled',
      })
    })
    expect(result.current.issue).toBeNull()
    expect(result.current.phase).not.toBe('error')

    // Start speaking at epoch 7
    const pcm = Int16Array.from(new Array(2400).fill(4000))
    act(() => {
      serverEventHandler?.({ type: 'session.state', state: 'speaking', epoch: 7, turn_id: 'turn-7' })
      serverEventHandler?.({
        type: 'tts.binary',
        epoch: 7,
        chunk_seq: 0,
        sample_rate: 24000,
        pcm,
      })
    })
    expect(enqueueSpy).toHaveBeenCalledTimes(1)

    // H1: audio.duck { ducked: true } -> setDucked(true), then { ducked: false } -> setDucked(false)
    duckSpy.mockClear()
    act(() => {
      serverEventHandler?.({ type: 'audio.duck', epoch: 7, ducked: true })
      serverEventHandler?.({ type: 'audio.duck', epoch: 7, ducked: false })
    })
    expect(duckSpy).toHaveBeenNthCalledWith(1, true)
    expect(duckSpy).toHaveBeenNthCalledWith(2, false)

    // H2: audio.clear with ignored_stale_epoch: true does NOT clear playback or advance epoch
    clearFadeSpy.mockClear()
    act(() => {
      serverEventHandler?.({
        type: 'audio.clear',
        previous_epoch: 6,
        new_epoch: 99,
        interrupted_chunk_seq: 0,
        played_ms: 0,
        truncated_text: '',
        unspoken_text: '',
        system_receipt: '',
        ignored_stale_epoch: true,
      })
    })
    expect(clearFadeSpy).not.toHaveBeenCalled()

    // Epoch is still 7, so another tts.binary with epoch 7 is accepted
    act(() => {
      serverEventHandler?.({
        type: 'tts.binary',
        epoch: 7,
        chunk_seq: 1,
        sample_rate: 24000,
        pcm,
      })
    })
    expect(enqueueSpy).toHaveBeenCalledTimes(2)

    // M4 positive check: interrupt() while assistant is active DOES send barge_in with epoch 7
    act(() => {
      result.current.interrupt()
    })
    expect(sendBargeInMock).toHaveBeenCalledTimes(1)
    expect(sendBargeInMock).toHaveBeenCalledWith(7, expect.any(Number), expect.any(Number))
  })

  it('C1 & H5: sends playback_idle when SpeechOutput finishes in server mode, and supports browser-STT barge-in without leaving recognition paused', async () => {
    let serverEventHandler: ((ev: ConversationsApi.LiveVoiceServerEvent) => void) | null = null
    let micOnFrame: ((frame: Int16Array, rms: number) => void) | null = null
    const sendPlaybackIdleMock = vi.fn(() => true)
    const sendBargeInMock = vi.fn()
    const sendConfigMock = vi.fn()

    vi.spyOn(ConversationsApi, 'connectLiveVoiceSession').mockImplementation((_cid, onEvent) => {
      serverEventHandler = onEvent
      return {
        isOpen: () => true,
        sendConfig: sendConfigMock,
        sendPcmFrame: vi.fn(),
        sendSpeechEnd: vi.fn(),
        sendAudioReset: vi.fn(),
        sendSpeakText: vi.fn(() => true),
        sendPlaybackProgress: vi.fn(),
        sendPlaybackIdle: sendPlaybackIdleMock,
        sendUserUtterance: vi.fn(() => true),
        sendBargeIn: sendBargeInMock,
        close: vi.fn(),
      }
    })

    vi.spyOn(MicCapture, 'open').mockImplementation(async (opts) => {
      micOnFrame = opts?.onFrame ?? null
      return {
        level: 0,
        deviceLabel: 'Mic BrowserSTT',
        close: vi.fn(),
      } as unknown as MicCapture
    })

    const setPausedSpy = vi.spyOn(BrowserRecognition.prototype, 'setPaused').mockImplementation(() => {})
    vi.spyOn(BrowserRecognition.prototype, 'start').mockImplementation(() => {})
    vi.spyOn(BrowserRecognition.prototype, 'stop').mockImplementation(() => {})

    // Force browser SpeechRecognition support so stt='browser' resolves to 'browser'
    const origSR = (window as unknown as Record<string, unknown>).SpeechRecognition
    ;(window as unknown as Record<string, unknown>).SpeechRecognition = class MockSR {}

    // Mock SpeechOutput.speakSystem to trigger onIdle cleanly on completion
    const origSpeakSystem = SpeechOutput.prototype.speakSystem
    vi.spyOn(SpeechOutput.prototype, 'speakSystem').mockImplementation(function (this: SpeechOutput, text: string, lang?: string) {
      return origSpeakSystem.call(this, text, lang)
    })

    try {
      const caps = makeLibraCapabilities()
      const client = makeFakeClient()
      const onUtterance = vi.fn()
      const prefs: LiveVoicePrefs = {
        ...DEFAULT_LIVE_VOICE_PREFS,
        stt: 'browser',
        tts: 'system',
        bargeIn: true,
        sensitivity: 1,
      }

      renderHook(
        () =>
          useLiveVoice({
            active: true,
            conversationId: 'conv-c1-h5',
            client,
            prefs,
            capabilities: caps,
            assistantSpeech: [],
            assistantBusy: false,
            onUtterance,
          }),
        { wrapper: makeWrapper('pt-BR') },
      )

      await waitFor(() => {
        expect(sendConfigMock).toHaveBeenCalled()
        expect(micOnFrame).not.toBeNull()
      })

      act(() => {
        serverEventHandler?.({
          type: 'config.updated',
          voice_config: {},
          audio_epoch: 3,
          orchestration: 'server',
          binary_tts: true,
          state: 'speaking',
        })
      })

      // C1: tts.system_speak runs through SpeechOutput; in jsdom without speechSynthesis it finishes immediately -> onIdle -> sendPlaybackIdle(3)
      act(() => {
        serverEventHandler?.({
          type: 'tts.system_speak',
          epoch: 3,
          text: 'Olá via voz do sistema.',
          turn_id: 'turn-sys',
        })
      })
      expect(sendPlaybackIdleMock).toHaveBeenCalledWith(3)

      // H5: Assistant is thinking/speaking with browser STT; loud user speech triggers VAD speech_start -> barge-in + unpauses recognition
      act(() => {
        serverEventHandler?.({
          type: 'session.state',
          state: 'thinking',
          epoch: 4,
          turn_id: 'turn-4',
        })
      })
      setPausedSpy.mockClear()
      sendBargeInMock.mockClear()

      const loudFrame = Int16Array.from(new Array(512).fill(18000))
      act(() => {
        for (let i = 0; i < 16; i += 1) {
          micOnFrame?.(loudFrame, 0.55)
        }
      })

      expect(sendBargeInMock).toHaveBeenCalledWith(4, 0, 0)
      expect(setPausedSpy).toHaveBeenLastCalledWith(false)
    } finally {
      if (origSR === undefined) {
        delete (window as unknown as Record<string, unknown>).SpeechRecognition
      } else {
        ;(window as unknown as Record<string, unknown>).SpeechRecognition = origSR
      }
    }
  })

  it('L6: treats unsupported ttsStyle as Natural ("") in LiveVoiceStage and sends tts_style: null in config', async () => {
    saveLiveVoicePrefs({
      ...DEFAULT_LIVE_VOICE_PREFS,
      stt: 'cohere_local',
      tts: 'libra_local',
      ttsStyle: 'unsupported_legacy_style',
    })

    const sendConfigMock = vi.fn()
    vi.spyOn(ConversationsApi, 'connectLiveVoiceSession').mockImplementation(() => ({
      isOpen: () => true,
      sendConfig: sendConfigMock,
      sendPcmFrame: vi.fn(),
      sendSpeechEnd: vi.fn(),
      sendAudioReset: vi.fn(),
      sendSpeakText: vi.fn(() => true),
      sendPlaybackProgress: vi.fn(),
      sendPlaybackIdle: vi.fn(() => true),
      sendUserUtterance: vi.fn(() => true),
      sendBargeIn: vi.fn(),
      close: vi.fn(),
    }))

    vi.spyOn(MicCapture, 'open').mockResolvedValue({
      level: 0,
      deviceLabel: 'Mic L6',
      close: vi.fn(),
    } as unknown as MicCapture)

    vi.spyOn(LiveVoiceApi, 'getLiveVoiceCapabilities').mockResolvedValue(makeLibraCapabilities())

    render(
      <I18nProvider initialLocale="pt-BR">
        <LiveVoiceStage
          isOpen
          conversationId="conv-stage-l6"
          client={makeFakeClient()}
          companionName="Orin"
          reducedMotion
          onClose={vi.fn()}
        />
      </I18nProvider>,
    )

    const styleSelect = (await screen.findByTestId('live-stage-style-select')) as HTMLSelectElement
    expect(styleSelect.value).toBe('')
    await waitFor(() => {
      expect(sendConfigMock).toHaveBeenLastCalledWith(
        expect.objectContaining({
          tts_provider: 'libra_local',
          tts_style: null,
        }),
      )
    })
  })

  it('WS-4: preserves ducking across tts.binary, indexes ttsMeta by epoch:seq, filters stale turn_id/epoch, sends VAD config, syncs server phase with assistantBusy, reconnects with backoff, and routes setSpeakerDeviceId', async () => {
    vi.useFakeTimers()
    let serverEventHandler: ((ev: ConversationsApi.LiveVoiceServerEvent) => void) | null = null
    let statusHandler: ((status: ConversationsApi.LiveVoiceSocketStatus) => void) | null = null
    const sendConfigMock = vi.fn()

    const connectSpy = vi.spyOn(ConversationsApi, 'connectLiveVoiceSession').mockImplementation((_cid, onEvent, opts) => {
      serverEventHandler = onEvent
      statusHandler = opts?.onStatus ?? null
      return {
        isOpen: () => true,
        sendConfig: sendConfigMock,
        sendPcmFrame: vi.fn(),
        sendSpeechEnd: vi.fn(),
        sendAudioReset: vi.fn(),
        sendSpeakText: vi.fn(() => true),
        sendPlaybackProgress: vi.fn(),
        sendPlaybackIdle: vi.fn(() => true),
        sendUserUtterance: vi.fn(() => true),
        sendBargeIn: vi.fn(),
        close: vi.fn(),
      }
    })

    vi.spyOn(MicCapture, 'open').mockResolvedValue({
      level: 0,
      deviceLabel: 'Mic WS4',
      close: vi.fn(),
    } as unknown as MicCapture)

    const prewarmSpy = vi.spyOn(AudioPlaybackWorklet.prototype, 'prewarm').mockResolvedValue(undefined)
    const playbackSetSinkSpy = vi.spyOn(AudioPlaybackWorklet.prototype, 'setSinkId').mockResolvedValue(undefined)
    const speechSetSinkSpy = vi.spyOn(SpeechOutput.prototype, 'setSinkId').mockResolvedValue(undefined)
    const duckSpy = vi.spyOn(AudioPlaybackWorklet.prototype, 'setDucked')
    const enqueueSpy = vi.spyOn(AudioPlaybackWorklet.prototype, 'enqueuePcm16')

    const caps = makeLibraCapabilities()
    const client = makeFakeClient()
    const basePrefs: LiveVoicePrefs = {
      ...DEFAULT_LIVE_VOICE_PREFS,
      stt: 'cohere_local',
      tts: 'libra_local',
      sensitivity: 0.72,
      endSilenceMs: 750,
      bargeIn: true,
    }

    const { result, rerender } = renderHook(
      ({ prefs, busy, workingStatusText }: { prefs: LiveVoicePrefs; busy: boolean; workingStatusText?: string | null }) =>
        useLiveVoice({
          active: true,
          conversationId: 'conv-ws4',
          client,
          prefs,
          capabilities: caps,
          assistantSpeech: [],
          assistantBusy: busy,
          workingStatusText,
          onUtterance: vi.fn(),
        }),
      {
        initialProps: { prefs: basePrefs, busy: false, workingStatusText: null as string | null },
        wrapper: makeWrapper('pt-BR'),
      },
    )

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(prewarmSpy).toHaveBeenCalledTimes(1)
    expect(sendConfigMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        sensitivity: 0.72,
        end_silence_ms: 750,
        barge_in: true,
      }),
    )

    // Live update of sensitivity / endSilenceMs / bargeIn sends updated config without reconnecting
    rerender({
      prefs: { ...basePrefs, sensitivity: 0.4, endSilenceMs: 900, bargeIn: false },
      busy: false,
      workingStatusText: null,
    })
    expect(connectSpy).toHaveBeenCalledTimes(1)
    expect(sendConfigMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        sensitivity: 0.4,
        end_silence_ms: 900,
        barge_in: false,
      }),
    )

    // Enter server mode at epoch 10
    act(() => {
      serverEventHandler?.({
        type: 'config.updated',
        voice_config: {},
        audio_epoch: 10,
        orchestration: 'server',
        binary_tts: true,
        state: 'listening',
      })
    })
    expect(result.current.phase).toBe('listening')

    // Server listening + external assistantBusy -> must NOT show listening
    rerender({ prefs: basePrefs, busy: true, workingStatusText: 'Executando tarefa' })
    expect(result.current.phase).toBe('working')
    expect(result.current.workingLabel).toBe('Executando tarefa')
    rerender({ prefs: basePrefs, busy: false, workingStatusText: null })
    expect(result.current.phase).toBe('listening')

    // Turn 1 starts at epoch 10; stale events from turn-0 or epoch 9 are ignored
    act(() => {
      serverEventHandler?.({ type: 'turn.started', turn_id: 'turn-1', epoch: 10 })
      serverEventHandler?.({ type: 'assistant.status', status: 'working', label: 'Status antigo', turn_id: 'turn-0', epoch: 10 })
      serverEventHandler?.({ type: 'turn.failed', turn_id: 'turn-0', epoch: 10, code: 'err', message: 'Erro antigo' })
      serverEventHandler?.({ type: 'stt.transcript', text: 'Fala velha', is_end_of_utterance: true, audio_epoch: 9, orchestrated: true })
    })
    expect(result.current.workingLabel).toBeNull()
    expect(result.current.issue).toBeNull()
    expect(result.current.userText).toBe('')

    // turn.metrics for active turn is exposed
    act(() => {
      serverEventHandler?.({
        type: 'turn.metrics',
        turn_id: 'turn-1',
        epoch: 10,
        stt_ms: 140,
        llm_ttft_ms: 210,
        tts_ttfa_ms: 110,
        total_ttfa_ms: 460,
        fast_path: true,
      })
    })
    expect(result.current.turnMetrics?.total_ttfa_ms).toBe(460)

    // Ducking via audio.duck MUST NOT be reset by subsequent tts.binary of the same epoch
    const pcm = Int16Array.from(new Array(480).fill(3000))
    act(() => {
      serverEventHandler?.({ type: 'session.state', state: 'speaking', epoch: 10, turn_id: 'turn-1' })
      serverEventHandler?.({
        type: 'tts.meta',
        epoch: 10,
        chunk_seq: 0,
        sample_rate: 24000,
        duration_ms: 20,
        clean_text: 'Epoch dez chunk zero.',
        word_timings: [],
      })
      serverEventHandler?.({ type: 'audio.duck', epoch: 10, ducked: true })
    })
    duckSpy.mockClear()
    act(() => {
      serverEventHandler?.({ type: 'tts.binary', epoch: 10, chunk_seq: 0, sample_rate: 24000, pcm })
    })
    expect(duckSpy).not.toHaveBeenCalledWith(false)
    expect(enqueueSpy).toHaveBeenLastCalledWith(pcm, 24000, 0, 'Epoch dez chunk zero.')

    // Future epoch tts.meta + tts.binary (epoch 11, chunk_seq 0) advances epoch and uses epoch 11's metadata (no collision with epoch 10:0!)
    act(() => {
      serverEventHandler?.({
        type: 'tts.meta',
        epoch: 11,
        chunk_seq: 0,
        sample_rate: 24000,
        duration_ms: 20,
        clean_text: 'Epoch onze chunk zero.',
        word_timings: [],
      })
      serverEventHandler?.({ type: 'tts.binary', epoch: 11, chunk_seq: 0, sample_rate: 24000, pcm })
    })
    expect(enqueueSpy).toHaveBeenLastCalledWith(pcm, 24000, 0, 'Epoch onze chunk zero.')

    // setSpeakerDeviceId routes to both playback and speech output
    await act(async () => {
      await result.current.setSpeakerDeviceId('hdmi-out-1')
    })
    expect(playbackSetSinkSpy).toHaveBeenCalledWith('hdmi-out-1')
    expect(speechSetSinkSpy).toHaveBeenCalledWith('hdmi-out-1')

    // Unexpected WS close triggers up to 3 reconnect retries with backoff, then surfaces clear connection_lost error
    expect(connectSpy).toHaveBeenCalledTimes(1)
    act(() => statusHandler?.('closed'))
    act(() => vi.advanceTimersByTime(400))
    expect(connectSpy).toHaveBeenCalledTimes(2)
    act(() => statusHandler?.('closed'))
    act(() => vi.advanceTimersByTime(1200))
    expect(connectSpy).toHaveBeenCalledTimes(3)
    act(() => statusHandler?.('closed'))
    act(() => vi.advanceTimersByTime(2500))
    expect(connectSpy).toHaveBeenCalledTimes(4)
    act(() => statusHandler?.('closed'))
    expect(result.current.issue?.code).toBe('connection_lost')
  })

  it('Red Team P0-3 & P0-4: preserves current-epoch tts.meta across clause onIdle and recovers from stuck/suspended playback on session.state listening', async () => {
    vi.useFakeTimers()

    let serverEventHandler: ((ev: ConversationsApi.LiveVoiceServerEvent) => void) | null = null
    vi.spyOn(ConversationsApi, 'connectLiveVoiceSession').mockImplementation((_cid, onEvent) => {
      serverEventHandler = onEvent
      return {
        isOpen: () => true,
        sendConfig: vi.fn(),
        sendPcmFrame: vi.fn(),
        sendSpeechEnd: vi.fn(),
        sendAudioReset: vi.fn(),
        sendSpeakText: vi.fn(() => true),
        sendPlaybackProgress: vi.fn(),
        sendPlaybackIdle: vi.fn(() => true),
        sendUserUtterance: vi.fn(() => true),
        sendBargeIn: vi.fn(),
        close: vi.fn(),
      }
    })

    vi.spyOn(MicCapture, 'open').mockResolvedValue({
      level: 0,
      deviceLabel: 'Mic RedTeam',
      close: vi.fn(),
    } as unknown as MicCapture)

    vi.spyOn(AudioPlaybackWorklet.prototype, 'prewarm').mockResolvedValue(undefined)
    const enqueueSpy = vi.spyOn(AudioPlaybackWorklet.prototype, 'enqueuePcm16')
    const clearWithFadeSpy = vi.spyOn(AudioPlaybackWorklet.prototype, 'clearWithFade')

    const caps = makeLibraCapabilities()
    const client = makeFakeClient()
    const prefs: LiveVoicePrefs = {
      ...DEFAULT_LIVE_VOICE_PREFS,
      stt: 'cohere_local',
      tts: 'libra_local',
    }

    const { result } = renderHook(
      () =>
        useLiveVoice({
          active: true,
          conversationId: 'conv-redteam',
          client,
          prefs,
          capabilities: caps,
          assistantSpeech: [],
          assistantBusy: false,
          onUtterance: vi.fn(),
        }),
      { wrapper: makeWrapper('pt-BR') },
    )

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })

    // Enter server mode at epoch 4
    act(() => {
      serverEventHandler?.({
        type: 'config.updated',
        voice_config: {},
        audio_epoch: 4,
        orchestration: 'server',
        state: 'listening',
      })
      serverEventHandler?.({
        type: 'turn.started',
        turn_id: 'turn-fast-1',
        epoch: 4,
        path: 'fast',
      })
      serverEventHandler?.({
        type: 'session.state',
        state: 'speaking',
        epoch: 4,
        turn_id: 'turn-fast-1',
      })
      // Both clause 0 and clause 1 metadata arrive before clause 1 binary
      serverEventHandler?.({
        type: 'tts.meta',
        epoch: 4,
        chunk_seq: 0,
        sample_rate: 24000,
        duration_ms: 40,
        clean_text: 'Primeira cláusula.',
        word_timings: [],
        is_continuation: false,
      })
      serverEventHandler?.({
        type: 'tts.meta',
        epoch: 4,
        chunk_seq: 1,
        sample_rate: 24000,
        duration_ms: 40,
        clean_text: 'Segunda cláusula.',
        word_timings: [],
        is_continuation: true,
      })
    })

    // Play clause 0 and let virtual fallback reach onIdle before clause 1 binary arrives
    const pcmClause0 = Int16Array.from(new Array(960).fill(2000))
    const pcmClause1 = Int16Array.from(new Array(960).fill(2500))
    act(() => {
      serverEventHandler?.({
        type: 'tts.binary',
        epoch: 4,
        chunk_seq: 0,
        sample_rate: 24000,
        pcm: pcmClause0,
      })
    })
    expect(enqueueSpy).toHaveBeenLastCalledWith(pcmClause0, 24000, 0, 'Primeira cláusula.')

    act(() => {
      vi.advanceTimersByTime(250)
    })

    // P0-3: Clause 1 binary arrives in the SAME epoch after clause 0 hit onIdle -> metadata MUST still be present!
    act(() => {
      serverEventHandler?.({
        type: 'tts.binary',
        epoch: 4,
        chunk_seq: 1,
        sample_rate: 24000,
        pcm: pcmClause1,
      })
    })
    expect(enqueueSpy).toHaveBeenLastCalledWith(pcmClause1, 24000, 1, 'Segunda cláusula.')
    expect(result.current.assistantText).toBe('Segunda cláusula.')

    // P0-4 (case A): AudioContext suspended while playback.playing is true -> session.state listening forces recovery
    const playingSpy = vi.spyOn(AudioPlaybackWorklet.prototype, 'playing', 'get').mockReturnValue(true)
    const suspendedSpy = vi.spyOn(AudioPlaybackWorklet.prototype, 'isSuspended').mockReturnValue(true)
    clearWithFadeSpy.mockClear()

    act(() => {
      serverEventHandler?.({
        type: 'session.state',
        state: 'listening',
        epoch: 4,
        turn_id: null,
      })
    })
    expect(clearWithFadeSpy).toHaveBeenCalledWith({ silent: true })
    expect(result.current.phase).toBe('listening')

    // P0-4 (case B): Not suspended, but no binary chunk arrived in >= 2500 ms -> session.state listening forces recovery
    suspendedSpy.mockReturnValue(false)
    clearWithFadeSpy.mockClear()
    act(() => {
      serverEventHandler?.({
        type: 'session.state',
        state: 'speaking',
        epoch: 4,
        turn_id: 'turn-fast-1',
      })
      serverEventHandler?.({
        type: 'tts.binary',
        epoch: 4,
        chunk_seq: 2,
        sample_rate: 24000,
        pcm: pcmClause1,
      })
    })
    expect(result.current.phase).toBe('speaking')

    // Immediately after a fresh binary chunk (< 2500ms) and not suspended: do NOT forcibly clear
    act(() => {
      vi.advanceTimersByTime(500)
      serverEventHandler?.({
        type: 'session.state',
        state: 'listening',
        epoch: 4,
        turn_id: null,
      })
    })
    expect(clearWithFadeSpy).not.toHaveBeenCalled()
    expect(result.current.phase).toBe('speaking')

    // After 2500ms without new binary chunks: session.state listening forces recovery
    act(() => {
      vi.advanceTimersByTime(2100)
      serverEventHandler?.({
        type: 'session.state',
        state: 'listening',
        epoch: 4,
        turn_id: null,
      })
    })
    expect(clearWithFadeSpy).toHaveBeenCalledWith({ silent: true })
    expect(result.current.phase).toBe('listening')

    playingSpy.mockRestore()
    suspendedSpy.mockRestore()
  })
})
