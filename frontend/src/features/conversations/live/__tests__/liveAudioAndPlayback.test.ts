import { afterEach, describe, expect, it, vi } from 'vitest'
import { resetVoiceKeepAwakeForTests, setVoiceKeepAwake } from '../../../../lib/voiceKeepAwake'
import {
  isEchoOfRecentTts,
  LIVE_VOICE_ECHO_TTL_MS,
  LIVE_VOICE_SHORT_REPLY_QUIET_MS,
} from '../echo'
import {
  DUCKING_MIN_SPEECH_MS,
  DUCKING_MULTIPLIER,
  EnergyVad,
  LIVE_FRAME_SAMPLES,
  LIVE_SAMPLE_RATE,
  MIC_WORKLET_SOURCE,
  MicCapture,
  rmsOf,
  StreamingResampler,
} from '../liveAudio'
import {
  AudioPlaybackWorklet,
  PLAYBACK_SAMPLE_RATE,
  PLAYBACK_WORKLET_SOURCE,
} from '../livePlayback'
import { SpeechOutput } from '../liveSpeech'

function makeSine(freqHz: number, sampleRate: number, numSamples: number, amplitude = 0.8): Float32Array {
  const out = new Float32Array(numSamples)
  for (let i = 0; i < numSamples; i += 1) {
    out[i] = amplitude * Math.sin((2 * Math.PI * freqHz * i) / sampleRate)
  }
  return out
}

type WorkletInstance = {
  port: {
    onmessage: ((event: { data: unknown }) => void) | null
    postMessage: ReturnType<typeof vi.fn>
  }
  process: (inputs: Float32Array[][], outputs: Float32Array[][]) => boolean
}

function instantiateWorkletProcessor(source: string, sampleRate: number): WorkletInstance {
  let RegisteredCtor: (new () => WorkletInstance) | null = null
  const port = {
    onmessage: null as ((event: { data: unknown }) => void) | null,
    postMessage: vi.fn(),
  }
  class FakeAudioWorkletProcessor {
    port = port
  }
  const registerProcessor = (_name: string, ctor: new () => WorkletInstance) => {
    RegisteredCtor = ctor
  }
  const runner = new Function('AudioWorkletProcessor', 'registerProcessor', 'sampleRate', source)
  runner(FakeAudioWorkletProcessor, registerProcessor, sampleRate)
  if (!RegisteredCtor) {
    throw new Error('Worklet failed to register processor')
  }
  return new (RegisteredCtor as new () => WorkletInstance)()
}

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  resetVoiceKeepAwakeForTests()
  delete (window as { orinDesktop?: unknown }).orinDesktop
})

describe('WS-4 — StreamingResampler FIR anti-aliasing & MicCapture defaults', () => {
  it('attenuates high-frequency aliasing tones when downsampling 48 kHz -> 16 kHz while preserving 1 kHz voice and DC', () => {
    const resamplerVoice = new StreamingResampler(48000, LIVE_SAMPLE_RATE)
    const voice48 = makeSine(1000, 48000, 4800, 0.8)
    const voice16 = resamplerVoice.process(voice48)
    expect(voice16.length).toBeGreaterThanOrEqual(1590)
    // Skip initial FIR startup transient (16 samples)
    const voiceRms = rmsOf(voice16.subarray(20))
    const expectedRms = 0.8 / Math.SQRT2
    expect(voiceRms).toBeGreaterThan(expectedRms * 0.85)
    expect(voiceRms).toBeLessThan(expectedRms * 1.1)

    // 15 kHz sine at 48 kHz would alias to 1 kHz at 16 kHz with full amplitude under pure linear decimation.
    // With 15-tap windowed-sinc FIR (7.2 kHz cutoff), it must be heavily attenuated.
    const resamplerAlias = new StreamingResampler(48000, LIVE_SAMPLE_RATE)
    const alias48 = makeSine(15000, 48000, 4800, 0.8)
    const alias16 = resamplerAlias.process(alias48)
    const aliasRms = rmsOf(alias16.subarray(20))
    expect(aliasRms).toBeLessThan(0.05)

    // Exact 32 ms framing: 1536 samples @ 48 kHz -> 512 samples @ 16 kHz
    const frameResampler = new StreamingResampler(48000, LIVE_SAMPLE_RATE)
    const block = new Float32Array(1536).fill(0.5)
    const outBlock1 = frameResampler.process(block)
    const outBlock2 = frameResampler.process(block)
    expect(outBlock1.length).toBe(LIVE_FRAME_SAMPLES)
    expect(outBlock2.length).toBe(LIVE_FRAME_SAMPLES)
    // Unit DC gain in steady state
    expect(outBlock2[100]).toBeCloseTo(0.5, 4)
  })

  it('downsamples 44.1 kHz -> 16 kHz continuously across block boundaries without aliasing', () => {
    const resampler = new StreamingResampler(44100, LIVE_SAMPLE_RATE)
    const tone = makeSine(14000, 44100, 4410, 0.8)
    const part1 = resampler.process(tone.subarray(0, 1411))
    const part2 = resampler.process(tone.subarray(1411, 2822))
    const part3 = resampler.process(tone.subarray(2822))
    const combined = new Float32Array(part1.length + part2.length + part3.length)
    combined.set(part1, 0)
    combined.set(part2, part1.length)
    combined.set(part3, part1.length + part2.length)
    expect(combined.length).toBeGreaterThanOrEqual(1590)
    expect(combined.length).toBeLessThanOrEqual(1610)
    expect(rmsOf(combined.subarray(20))).toBeLessThan(0.08)
  })

  it('OrinMicTap worklet emits exact 32 ms frames (1536 @ 48 kHz) using transferable buffers', () => {
    const tap = instantiateWorkletProcessor(MIC_WORKLET_SOURCE, 48000)
    const quantum = new Float32Array(128).fill(0.25)
    // 12 quanta * 128 = 1536 samples = exact 32 ms at 48 kHz
    for (let i = 0; i < 11; i += 1) {
      tap.process([[quantum]], [])
    }
    expect(tap.port.postMessage).not.toHaveBeenCalled()
    tap.process([[quantum]], [])
    expect(tap.port.postMessage).toHaveBeenCalledTimes(1)
    const [payload, transfer] = tap.port.postMessage.mock.calls[0] as [Float32Array, ArrayBuffer[]]
    expect(payload).toBeInstanceOf(Float32Array)
    expect(payload.length).toBe(1536)
    expect(transfer).toEqual([payload.buffer])
  })

  it('MicCapture.open enables autoGainControl by default and respects explicit override', async () => {
    const getUserMedia = vi.fn().mockResolvedValue({
      getTracks: () => [{ stop: vi.fn(), label: 'Test Mic' }],
      getAudioTracks: () => [{ stop: vi.fn(), label: 'Test Mic' }],
    })
    const origMediaDevices = navigator.mediaDevices
    const origAudioContext = (window as unknown as Record<string, unknown>).AudioContext

    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia },
    })
    ;(window as unknown as Record<string, unknown>).AudioContext = class FakeMicAudioContext {
      sampleRate = 48000
      state = 'running'
      destination = {}
      resume = vi.fn().mockResolvedValue(undefined)
      close = vi.fn().mockResolvedValue(undefined)
      createMediaStreamSource = vi.fn(() => ({ connect: vi.fn(), disconnect: vi.fn() }))
      createGain = vi.fn(() => ({ gain: { value: 0 }, connect: vi.fn(), disconnect: vi.fn() }))
      createScriptProcessor = vi.fn(() => ({ connect: vi.fn(), disconnect: vi.fn(), onaudioprocess: null }))
    }

    try {
      const cap1 = await MicCapture.open({})
      expect(getUserMedia).toHaveBeenLastCalledWith({
        audio: expect.objectContaining({
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
          channelCount: 1,
        }),
      })
      cap1.close()

      const cap2 = await MicCapture.open({ autoGainControl: false })
      expect(getUserMedia).toHaveBeenLastCalledWith({
        audio: expect.objectContaining({
          autoGainControl: false,
        }),
      })
      cap2.close()
    } finally {
      Object.defineProperty(navigator, 'mediaDevices', {
        configurable: true,
        value: origMediaDevices,
      })
      if (origAudioContext === undefined) {
        delete (window as unknown as Record<string, unknown>).AudioContext
      } else {
        ;(window as unknown as Record<string, unknown>).AudioContext = origAudioContext
      }
    }
  })
})

describe('WS-4 — EnergyVad frozen floor, sliding window onset, and live tuning', () => {
  it('uses updated ducking constants and freezes noise floor while ducking is active', () => {
    expect(DUCKING_MULTIPLIER).toBe(2.4)
    expect(DUCKING_MIN_SPEECH_MS).toBe(220)

    const vad = new EnergyVad({ sensitivity: 0.8 })
    const frame = new Int16Array(LIVE_FRAME_SAMPLES)
    const thresholdBefore = vad.threshold()

    vad.setDucking(true)
    const duckedThresholdBefore = vad.threshold()
    expect(duckedThresholdBefore).toBeCloseTo(thresholdBefore * DUCKING_MULTIPLIER, 6)

    // Feed loud TTS echo below ducked barge-in threshold for 2 seconds; floor must remain frozen!
    for (let i = 0; i < 60; i += 1) {
      vad.process(frame, duckedThresholdBefore * 0.85)
    }

    vad.setDucking(false)
    expect(vad.threshold()).toBeCloseTo(thresholdBefore, 6)
  })

  it('survives a brief 1-frame plosive consonant dip without resetting onset, while rejecting isolated clicks', () => {
    const vad = new EnergyVad({ sensitivity: 0.8, startSpeechMs: 96 })
    const frame = new Int16Array(LIVE_FRAME_SAMPLES)

    // Isolated clicks separated by 2 unvoiced frames must NOT trigger speech_start
    const clickPattern = [0.2, 0.001, 0.001, 0.2, 0.001, 0.001, 0.2]
    for (const rms of clickPattern) {
      const evs = vad.process(frame, rms)
      expect(evs.some((e) => e.type === 'speech_start')).toBe(false)
    }

    // Speech with a 1-frame plosive dip [V, U, V, V] triggers speech_start
    const plosivePattern = [0.2, 0.001, 0.2, 0.2]
    let started = false
    for (const rms of plosivePattern) {
      const evs = vad.process(frame, rms)
      if (evs.some((e) => e.type === 'speech_start')) started = true
    }
    expect(started).toBe(true)
  })

  it('applies setEndSilenceMs and setSensitivity live', () => {
    const vad = new EnergyVad({ sensitivity: 0.6, endSilenceMs: 900, startSpeechMs: 64 })
    const frame = new Int16Array(LIVE_FRAME_SAMPLES)

    // Open speech
    vad.process(frame, 0.2)
    vad.process(frame, 0.2)
    expect(vad.speaking).toBe(true)

    // Lower endSilenceMs live to 160 ms (5 frames * 32 ms = 160 ms)
    vad.setEndSilenceMs(160)
    let ended = false
    for (let i = 0; i < 5; i += 1) {
      const evs = vad.process(frame, 0.0005)
      if (evs.some((e) => e.type === 'speech_end')) ended = true
    }
    expect(ended).toBe(true)

    const threshLowSens = (() => {
      vad.setSensitivity(0.1)
      return vad.threshold()
    })()
    const threshHighSens = (() => {
      vad.setSensitivity(0.95)
      return vad.threshold()
    })()
    expect(threshHighSens).toBeLessThan(threshLowSens)
  })
})

describe('WS-4 — OrinPcmPlayer worklet jitter pre-buffer, 160 ms idle hangover & AudioPlaybackWorklet fixes', () => {
  it('OrinPcmPlayer pre-buffers 24 ms on idle exit, holds 160 ms hangover before idle, and suppresses idle on silent clear-fade', () => {
    const player = instantiateWorkletProcessor(PLAYBACK_WORKLET_SOURCE, PLAYBACK_SAMPLE_RATE)
    const out = new Float32Array(128)

    // Push 256 samples (< 576 prebuffer @ 24 kHz) -> waits for jitter cushion
    player.port.onmessage?.({
      data: { type: 'push', samples: new Float32Array(256).fill(0.4), chunkSeq: 1 },
    })
    player.process([], [[out]])
    expect(out[0]).toBe(0)

    // Push another 384 samples (total 640 >= 576) -> starts playing immediately
    player.port.onmessage?.({
      data: { type: 'push', samples: new Float32Array(384).fill(0.4), chunkSeq: 2 },
    })
    player.process([], [[out]])
    expect(out[0]).toBeCloseTo(0.4, 5)

    // Drain remaining 512 samples (4 blocks of 128)
    for (let i = 0; i < 4; i += 1) {
      player.process([], [[out]])
    }

    // Now queue is empty! For 144 ms (27 blocks * 128 = 3456 samples < 3840 = 160 ms), NO idle should be emitted!
    for (let i = 0; i < 27; i += 1) {
      player.process([], [[out]])
    }
    expect(player.port.postMessage).not.toHaveBeenCalledWith({ type: 'idle' })

    // If a new chunk arrives at 144 ms gap, idle is cancelled and playback resumes seamlessly!
    player.port.onmessage?.({
      data: { type: 'push', samples: new Float32Array(256).fill(0.5), chunkSeq: 3 },
    })
    player.process([], [[out]])
    expect(out[0]).toBeCloseTo(0.5, 5)
    player.process([], [[out]])

    // Now let it sit empty for >= 160 ms (30 blocks * 128 = 3840 samples) -> idle fires!
    for (let i = 0; i < 30; i += 1) {
      player.process([], [[out]])
    }
    expect(player.port.postMessage).toHaveBeenCalledWith({ type: 'idle' })

    // Silent clear-fade while playing MUST NOT emit idle
    player.port.postMessage.mockClear()
    player.port.onmessage?.({
      data: { type: 'push', samples: new Float32Array(2400).fill(0.5), chunkSeq: 4 },
    })
    player.process([], [[out]])
    player.port.onmessage?.({ data: { type: 'clear-fade', silent: true } })
    for (let i = 0; i < 20; i += 1) {
      player.process([], [[out]])
    }
    expect(player.port.postMessage).not.toHaveBeenCalledWith({ type: 'idle' })
  })

  it('prewarm(sinkId) resumes AudioContext, applies setSinkId, and attaches one-shot gesture resume when suspended', async () => {
    const resumeMock = vi.fn().mockResolvedValue(undefined)
    const setSinkIdMock = vi.fn().mockResolvedValue(undefined)
    const addModuleMock = vi.fn().mockResolvedValue(undefined)

    const origAudioContext = (window as unknown as Record<string, unknown>).AudioContext
    const origWorkletNode = (window as unknown as Record<string, unknown>).AudioWorkletNode
    const origCreateObjectURL = URL.createObjectURL
    const origRevokeObjectURL = URL.revokeObjectURL

    const createdContexts: Array<{ state: 'suspended' | 'running' | 'closed' }> = []
    ;(window as unknown as Record<string, unknown>).AudioContext = class SuspendedAudioContext {
      sampleRate = 24000
      state: 'suspended' | 'running' | 'closed' = 'suspended'
      destination = {}
      audioWorklet = { addModule: addModuleMock }
      resume = resumeMock
      setSinkId = setSinkIdMock
      close = vi.fn().mockResolvedValue(undefined)
      constructor() {
        createdContexts.push(this)
      }
    }
    ;(window as unknown as Record<string, unknown>).AudioWorkletNode = class FakeWorkletNode {
      port = { onmessage: null, postMessage: vi.fn() }
      connect = vi.fn()
      disconnect = vi.fn()
    }
    URL.createObjectURL = vi.fn(() => 'blob:test-worklet')
    URL.revokeObjectURL = vi.fn()

    try {
      const player = new AudioPlaybackWorklet()
      await player.prewarm('speaker-usb')
      expect(addModuleMock).toHaveBeenCalledTimes(1)
      expect(setSinkIdMock).toHaveBeenCalledWith('speaker-usb')
      expect(resumeMock).toHaveBeenCalledTimes(1)
      expect(player.suspended).toBe(true)
      expect(player.isSuspended()).toBe(true)

      // Because context stayed suspended, pointerdown triggers one-shot resume
      window.dispatchEvent(new Event('pointerdown'))
      expect(resumeMock).toHaveBeenCalledTimes(2)

      // Once running, suspended flips to false
      expect(createdContexts).toHaveLength(1)
      createdContexts[0].state = 'running'
      expect(player.suspended).toBe(false)
      expect(player.isSuspended()).toBe(false)

      // 'default' normalizes to ''
      await player.setSinkId('default')
      expect(setSinkIdMock).toHaveBeenLastCalledWith('')

      player.dispose()
    } finally {
      if (origAudioContext === undefined) delete (window as unknown as Record<string, unknown>).AudioContext
      else (window as unknown as Record<string, unknown>).AudioContext = origAudioContext
      if (origWorkletNode === undefined) delete (window as unknown as Record<string, unknown>).AudioWorkletNode
      else (window as unknown as Record<string, unknown>).AudioWorkletNode = origWorkletNode
      URL.createObjectURL = origCreateObjectURL
      URL.revokeObjectURL = origRevokeObjectURL
    }
  })

  it('flushes new chunks enqueued after clearWithFade() during worklet initializing race', async () => {
    let resolveAddModule!: () => void
    const postMessageMock = vi.fn()

    const origAudioContext = (window as unknown as Record<string, unknown>).AudioContext
    const origWorkletNode = (window as unknown as Record<string, unknown>).AudioWorkletNode
    const origCreateObjectURL = URL.createObjectURL
    const origRevokeObjectURL = URL.revokeObjectURL

    ;(window as unknown as Record<string, unknown>).AudioContext = class PendingWorkletContext {
      sampleRate = 24000
      state: 'suspended' | 'running' | 'closed' = 'running'
      destination = {}
      audioWorklet = {
        addModule: vi.fn(
          () =>
            new Promise<void>((resolve) => {
              resolveAddModule = resolve
            }),
        ),
      }
      resume = vi.fn().mockResolvedValue(undefined)
      close = vi.fn().mockResolvedValue(undefined)
    }
    ;(window as unknown as Record<string, unknown>).AudioWorkletNode = class FakeWorkletNode {
      port = { onmessage: null, postMessage: postMessageMock }
      connect = vi.fn()
      disconnect = vi.fn()
    }
    URL.createObjectURL = vi.fn(() => 'blob:race-worklet')
    URL.revokeObjectURL = vi.fn()

    try {
      const onIdle = vi.fn()
      const player = new AudioPlaybackWorklet({ onIdle })
      const chunkOld = Int16Array.from([1000, 2000, 3000])
      const chunkNew = Int16Array.from([4000, 5000, 6000])

      // Enqueue while initializing
      player.enqueuePcm16(chunkOld, 24000, 1, 'Velho')
      // Barge-in / clearWithFade during addModule() drops chunkOld without firing onIdle
      player.clearWithFade()
      expect(onIdle).not.toHaveBeenCalled()
      // Enqueue new epoch chunk BEFORE addModule resolves
      player.enqueuePcm16(chunkNew, 24000, 2, 'Novo')

      resolveAddModule()
      await Promise.resolve()
      await Promise.resolve()

      // Only chunkNew must be posted to the worklet!
      const pushCalls = postMessageMock.mock.calls.filter(([msg]) => (msg as { type?: string })?.type === 'push')
      expect(pushCalls).toHaveLength(1)
      expect((pushCalls[0][0] as { chunkSeq: number }).chunkSeq).toBe(2)

      player.dispose()
    } finally {
      if (origAudioContext === undefined) delete (window as unknown as Record<string, unknown>).AudioContext
      else (window as unknown as Record<string, unknown>).AudioContext = origAudioContext
      if (origWorkletNode === undefined) delete (window as unknown as Record<string, unknown>).AudioWorkletNode
      else (window as unknown as Record<string, unknown>).AudioWorkletNode = origWorkletNode
      URL.createObjectURL = origCreateObjectURL
      URL.revokeObjectURL = origRevokeObjectURL
    }
  })

  it('buffer mode restores gain to 1.0 and stops old sources immediately when enqueuePcm16 cancels fadeTimer', () => {
    vi.useFakeTimers()
    const stopMock = vi.fn()
    const setValueAtTimeMock = vi.fn()
    const cancelScheduledValuesMock = vi.fn()
    const linearRampMock = vi.fn()

    const origAudioContext = (window as unknown as Record<string, unknown>).AudioContext
    ;(window as unknown as Record<string, unknown>).AudioContext = class BufferOnlyAudioContext {
      sampleRate = 24000
      currentTime = 1.0
      state: 'suspended' | 'running' | 'closed' = 'running'
      destination = {}
      resume = vi.fn().mockResolvedValue(undefined)
      close = vi.fn().mockResolvedValue(undefined)
      createGain = vi.fn(() => ({
        gain: {
          value: 1.0,
          cancelScheduledValues: cancelScheduledValuesMock,
          setValueAtTime: setValueAtTimeMock,
          linearRampToValueAtTime: linearRampMock,
        },
        connect: vi.fn(),
        disconnect: vi.fn(),
      }))
      createBuffer = vi.fn((_c: number, length: number) => ({
        getChannelData: () => new Float32Array(length),
      }))
      createBufferSource = vi.fn(() => ({
        buffer: null,
        onended: null,
        connect: vi.fn(),
        disconnect: vi.fn(),
        start: vi.fn(),
        stop: stopMock,
      }))
    }

    try {
      const player = new AudioPlaybackWorklet()
      const pcm = new Int16Array(2400).fill(5000)

      player.enqueuePcm16(pcm, 24000, 1, 'Primeiro')
      // Start fade out (schedules fadeTimer for 24 ms, ramps gain to 0.0001)
      player.clearWithFade()
      expect(linearRampMock).toHaveBeenCalledWith(0.0001, expect.any(Number))

      // Immediately enqueue next chunk BEFORE fadeTimer fires -> must stop old source AND restore gain to 1.0!
      setValueAtTimeMock.mockClear()
      player.enqueuePcm16(pcm, 24000, 2, 'Segundo')
      expect(stopMock).toHaveBeenCalledTimes(1)
      expect(setValueAtTimeMock).toHaveBeenCalledWith(1.0, 1.0)

      player.dispose()
    } finally {
      if (origAudioContext === undefined) delete (window as unknown as Record<string, unknown>).AudioContext
      else (window as unknown as Record<string, unknown>).AudioContext = origAudioContext
    }
  })

  it('SpeechOutput.setSinkId forwards normalized deviceId to AudioContext and ignores unsupported browsers', async () => {
    const setSinkIdMock = vi.fn().mockResolvedValue(undefined)
    const origAudioContext = (window as unknown as Record<string, unknown>).AudioContext
    ;(window as unknown as Record<string, unknown>).AudioContext = class SinkSpeechContext {
      currentTime = 0
      destination = {}
      setSinkId = setSinkIdMock
      resume = vi.fn().mockResolvedValue(undefined)
      close = vi.fn().mockResolvedValue(undefined)
      createAnalyser = vi.fn(() => ({ fftSize: 512, connect: vi.fn() }))
      createBuffer = vi.fn((_c: number, len: number) => ({ duration: 0.1, getChannelData: () => new Float32Array(len) }))
      createBufferSource = vi.fn(() => ({ buffer: null, connect: vi.fn(), start: vi.fn(), stop: vi.fn(), onended: null }))
    }

    try {
      const speech = new SpeechOutput()
      await speech.setSinkId('headset-1')
      // Trigger AudioContext creation -> saved sinkId is applied
      speech.playPcm('Oi', btoa('\x00\x00\x01\x00'), 24000, 1)
      expect(setSinkIdMock).toHaveBeenCalledWith('headset-1')

      await speech.setSinkId('default')
      expect(setSinkIdMock).toHaveBeenLastCalledWith('')
      speech.dispose()
    } finally {
      if (origAudioContext === undefined) delete (window as unknown as Record<string, unknown>).AudioContext
      else (window as unknown as Record<string, unknown>).AudioContext = origAudioContext
    }
  })
})

describe('WS-4 — echo.ts TTL + short reply guard & voiceKeepAwake.ts owner key', () => {
  it('supports legacy string[] and timestamped entries with 8000 ms TTL and 1500 ms short-reply quiet guard', () => {
    // Legacy string[] retrocompatibility
    expect(isEchoOfRecentTts('Olá, posso ajudar hoje?', ['Olá, posso ajudar hoje?'])).toBe(true)

    const now = 20_000
    // Expired entry (> 8000 ms) is ignored
    expect(
      isEchoOfRecentTts(
        'Posso cancelar isso agora',
        [{ text: 'Posso cancelar isso agora', timestampMs: now - LIVE_VOICE_ECHO_TTL_MS - 1 }],
        { nowMs: now },
      ),
    ).toBe(false)

    // Short 1–2 word user replies are NOT discarded when assistant has been quiet > 1500 ms
    const recentEntries = [{ text: 'Sim, tudo bem, posso cancelar agora ou não.', timestampMs: now - LIVE_VOICE_SHORT_REPLY_QUIET_MS - 200 }]
    expect(isEchoOfRecentTts('sim', recentEntries, { nowMs: now })).toBe(false)
    expect(isEchoOfRecentTts('não', recentEntries, { nowMs: now })).toBe(false)
    expect(isEchoOfRecentTts('cancelar', recentEntries, { nowMs: now })).toBe(false)
    expect(isEchoOfRecentTts('tudo bem', recentEntries, { nowMs: now })).toBe(false)

    // Within <= 1500 ms quiet window, short echo IS still caught
    const freshEntries = [{ text: 'Sim, tudo bem, posso cancelar agora.', timestampMs: now - 300 }]
    expect(isEchoOfRecentTts('tudo bem', freshEntries, { nowMs: now })).toBe(true)
  })

  it('setVoiceKeepAwake passes owner key as 2nd argument to desktop bridge', () => {
    const setVoiceActive = vi.fn()
    ;(window as { orinDesktop?: { setVoiceActive?: (active: boolean, sourceId?: string) => void } }).orinDesktop = {
      setVoiceActive,
    }

    setVoiceKeepAwake('live-stage', true)
    expect(setVoiceActive).toHaveBeenLastCalledWith(true, 'live-stage')

    setVoiceKeepAwake('wake-word', true)
    expect(setVoiceActive).toHaveBeenLastCalledWith(true, 'wake-word')

    // Releasing one owner while another stays active keeps voice active
    setVoiceActive.mockClear()
    setVoiceKeepAwake('live-stage', false)
    expect(setVoiceActive).not.toHaveBeenCalledWith(false, expect.anything())

    // Releasing last owner sends false with its key
    setVoiceKeepAwake('wake-word', false)
    expect(setVoiceActive).toHaveBeenLastCalledWith(false, 'wake-word')
  })
})
