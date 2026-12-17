/**
 * Microphone capture for the Live voice mode.
 *
 * Audio is taken from `getUserMedia` (with the browser's echo cancellation and
 * noise suppression), measured for the level meter, resampled to 16 kHz mono
 * PCM16 in 32 ms frames, and segmented into utterances by an adaptive energy
 * VAD. Nothing here knows about the server: callers decide where frames go.
 */

import { detectBrowserUiLocale, readStoredUiLocale, translate, type UiLocale } from '../../../i18n'
import { isKeyboardCaptureEvent } from '../../keybindings/keyboardCapture'

export const LIVE_SAMPLE_RATE = 16000
export const LIVE_FRAME_SAMPLES = 512
export const LIVE_FRAME_MS = (LIVE_FRAME_SAMPLES / LIVE_SAMPLE_RATE) * 1000

export type MicPermissionState = 'granted' | 'denied' | 'unavailable' | 'error'

export class MicAccessError extends Error {
  constructor(readonly state: MicPermissionState, message: string) {
    super(message)
    this.name = 'MicAccessError'
  }
}

/** RMS (0..1) mapped onto a perceptual 0..1 meter: -60 dBFS is silence, -12 dBFS is full. */
export function levelFromRms(rms: number): number {
  if (!Number.isFinite(rms) || rms <= 0) return 0
  const db = 20 * Math.log10(rms)
  return Math.max(0, Math.min(1, (db + 60) / 48))
}

export function rmsOf(samples: ArrayLike<number>): number {
  if (samples.length === 0) return 0
  let sum = 0
  for (let i = 0; i < samples.length; i += 1) sum += samples[i] * samples[i]
  return Math.sqrt(sum / samples.length)
}

const RESAMPLER_FIR_TAPS = 15
const RESAMPLER_CUTOFF_HZ = 7200

function buildWindowedSincKernel(fromRate: number, toRate: number, taps = RESAMPLER_FIR_TAPS): Float32Array {
  const kernel = new Float32Array(taps)
  const cutoffHz = Math.min(RESAMPLER_CUTOFF_HZ, toRate * 0.45)
  const fc = Math.max(0.01, Math.min(0.49, cutoffHz / fromRate))
  const half = (taps - 1) / 2
  let sum = 0
  for (let n = 0; n < taps; n += 1) {
    const m = n - half
    const sinc = m === 0 ? 2 * fc : Math.sin(2 * Math.PI * fc * m) / (Math.PI * m)
    // Hamming window for strong stopband attenuation above Nyquist without excessive rolloff.
    const window = 0.54 - 0.46 * Math.cos((2 * Math.PI * n) / (taps - 1))
    const coeff = sinc * window
    kernel[n] = coeff
    sum += coeff
  }
  if (sum !== 0) {
    for (let n = 0; n < taps; n += 1) {
      kernel[n] /= sum
    }
  }
  return kernel
}

/**
 * Anti-aliased streaming resampler that keeps filter history and fractional
 * phase continuous across block boundaries using pre-allocated Float32Arrays
 * (zero Array.push / splice allocations).
 */
export class StreamingResampler {
  private position = 0
  private last = 0
  private readonly firKernel: Float32Array | null
  private readonly history: Float32Array
  private filteredBuf = new Float32Array(2048)
  private outBuf = new Float32Array(1024)

  constructor(private readonly fromRate: number, private readonly toRate: number = LIVE_SAMPLE_RATE) {
    this.firKernel = fromRate > toRate ? buildWindowedSincKernel(fromRate, toRate, RESAMPLER_FIR_TAPS) : null
    this.history = new Float32Array(RESAMPLER_FIR_TAPS - 1)
  }

  private ensureFilteredCapacity(len: number): void {
    if (this.filteredBuf.length < len) {
      this.filteredBuf = new Float32Array(len)
    }
  }

  private ensureOutCapacity(len: number): void {
    if (this.outBuf.length < len) {
      this.outBuf = new Float32Array(len)
    }
  }

  process(input: Float32Array): Float32Array {
    if (this.fromRate === this.toRate) return input.slice()
    if (input.length === 0) return new Float32Array(0)

    let src: Float32Array = input
    if (this.firKernel) {
      const kernel = this.firKernel
      const taps = kernel.length
      const histLen = this.history.length
      const inLen = input.length
      this.ensureFilteredCapacity(inLen)
      const filtered = this.filteredBuf
      for (let i = 0; i < inLen; i += 1) {
        let acc = 0
        for (let k = 0; k < taps; k += 1) {
          const idx = i - k
          const sample = idx < 0 ? this.history[histLen + idx] : input[idx]
          acc += kernel[k] * sample
        }
        filtered[i] = acc
      }
      if (inLen >= histLen) {
        this.history.set(input.subarray(inLen - histLen))
      } else {
        this.history.copyWithin(0, inLen)
        this.history.set(input, histLen - inLen)
      }
      src = filtered
    }

    const inLen = input.length
    const step = this.fromRate / this.toRate
    const maxOut = Math.ceil((inLen - this.position) / step) + 2
    if (maxOut > 0) {
      this.ensureOutCapacity(maxOut)
    }
    const out = this.outBuf
    let outLen = 0
    let pos = this.position
    while (Math.floor(pos) + 1 < inLen) {
      const index = Math.floor(pos)
      const frac = pos - index
      const a = index < 0 ? this.last : src[index]
      const b = index + 1 < 0 ? this.last : src[index + 1]
      out[outLen] = a + (b - a) * frac
      outLen += 1
      pos += step
    }
    this.position = pos - inLen
    this.last = src[inLen - 1]
    return out.slice(0, outLen)
  }
}

export function floatToPcm16(samples: Float32Array): Int16Array {
  const out = new Int16Array(samples.length)
  for (let i = 0; i < samples.length; i += 1) {
    const s = Math.max(-1, Math.min(1, samples[i]))
    out[i] = s < 0 ? s * 0x8000 : s * 0x7fff
  }
  return out
}

export type VadOptions = {
  /** 0 (deaf) .. 1 (hears a whisper). */
  sensitivity?: number
  /** Silence that closes an utterance. */
  endSilenceMs?: number
  /** Voice needed before an utterance opens. */
  startSpeechMs?: number
  /** Audio kept from before the start, so first syllables are not clipped. */
  preRollMs?: number
  maxUtteranceMs?: number
}

export type VadEvent =
  | { type: 'speech_start'; preRoll: Int16Array[] }
  | { type: 'speech_frame'; frame: Int16Array }
  | { type: 'speech_end'; frames: Int16Array[]; durationMs: number; silenceMs: number }

export const DUCKING_MULTIPLIER = 2.4
export const DUCKING_MIN_SPEECH_MS = 220

const ONSET_WINDOW_FRAMES = 7
const ONSET_WINDOW_MIN_VOICED = 5

/**
 * Adaptive energy VAD. The noise floor follows the room quickly downwards and
 * slowly upwards; while the assistant speaks ("ducking") the floor is frozen
 * and the threshold is raised so TTS echo neither drifts the floor nor opens
 * false utterances. Onset uses a short sliding window / plosive grace so brief
 * consonant closures do not reset accumulated speech.
 */
export class EnergyVad {
  private floor = 0.004
  private voicedMs = 0
  private onsetSilentFrames = 0
  private recentVoiced: boolean[] = []
  private silentMs = 0
  private inSpeech = false
  private speechMs = 0
  private frames: Int16Array[] = []
  private preRoll: Int16Array[] = []
  private ducking = false
  private readonly opts: Required<VadOptions>

  constructor(options: VadOptions = {}) {
    this.opts = {
      sensitivity: options.sensitivity ?? 0.6,
      endSilenceMs: options.endSilenceMs ?? 600,
      startSpeechMs: options.startSpeechMs ?? 96,
      preRollMs: options.preRollMs ?? 320,
      maxUtteranceMs: options.maxUtteranceMs ?? 28000,
    }
  }

  setDucking(ducking: boolean): void {
    this.ducking = ducking
  }

  setSensitivity(sensitivity: number): void {
    this.opts.sensitivity = Math.max(0, Math.min(1, sensitivity))
  }

  setEndSilenceMs(ms: number): void {
    if (!Number.isFinite(ms)) return
    this.opts.endSilenceMs = Math.max(150, Math.min(5000, Math.round(ms)))
  }

  get speaking(): boolean {
    return this.inSpeech
  }

  threshold(): number {
    const minimum = 0.004 + (1 - this.opts.sensitivity) * 0.03
    const base = Math.max(this.floor * 3.2, minimum)
    return this.ducking ? base * DUCKING_MULTIPLIER : base
  }

  reset(): void {
    this.inSpeech = false
    this.voicedMs = 0
    this.onsetSilentFrames = 0
    this.recentVoiced = []
    this.silentMs = 0
    this.speechMs = 0
    this.frames = []
    this.preRoll = []
  }

  /** Close an open utterance now (push-to-talk released). */
  flush(): VadEvent | null {
    if (!this.inSpeech) {
      this.voicedMs = 0
      this.onsetSilentFrames = 0
      this.recentVoiced = []
      return null
    }
    const event: VadEvent = { type: 'speech_end', frames: this.frames, durationMs: this.speechMs, silenceMs: this.opts.endSilenceMs }
    this.inSpeech = false
    this.voicedMs = 0
    this.onsetSilentFrames = 0
    this.recentVoiced = []
    this.frames = []
    return event
  }

  process(frame: Int16Array, rms: number): VadEvent[] {
    const events: VadEvent[] = []
    const threshold = this.threshold()
    const voiced = rms >= threshold
    // Freeze adaptive noise floor during ducking so TTS speaker bleed never raises the floor.
    if (!this.inSpeech && !this.ducking) {
      if (rms < this.floor) this.floor = this.floor * 0.9 + rms * 0.1
      else this.floor = this.floor * 0.995 + rms * 0.005
      this.floor = Math.max(0.0008, Math.min(this.floor, 0.05))
    }

    if (!this.inSpeech) {
      this.preRoll.push(frame)
      const maxPreRoll = Math.ceil(this.opts.preRollMs / LIVE_FRAME_MS)
      if (this.preRoll.length > maxPreRoll) this.preRoll.shift()

      this.recentVoiced.push(voiced)
      if (this.recentVoiced.length > ONSET_WINDOW_FRAMES) {
        this.recentVoiced.shift()
      }

      if (voiced) {
        this.voicedMs += LIVE_FRAME_MS
        this.onsetSilentFrames = 0
      } else {
        this.onsetSilentFrames += 1
        let recentVoicedCount = 0
        for (let i = 0; i < this.recentVoiced.length; i += 1) {
          if (this.recentVoiced[i]) recentVoicedCount += 1
        }
        // Grace of 1 unvoiced frame (2 when >=5 of last 7 frames were voiced) so plosives don't reset onset.
        const maxGraceFrames = recentVoicedCount >= ONSET_WINDOW_MIN_VOICED ? 2 : 1
        if (this.onsetSilentFrames > maxGraceFrames) {
          this.voicedMs = 0
          this.recentVoiced = []
        }
      }

      const needed = this.ducking ? Math.max(this.opts.startSpeechMs, DUCKING_MIN_SPEECH_MS) : this.opts.startSpeechMs
      if (this.voicedMs >= needed) {
        this.inSpeech = true
        this.silentMs = 0
        this.onsetSilentFrames = 0
        this.recentVoiced = []
        this.frames = [...this.preRoll]
        this.speechMs = this.frames.length * LIVE_FRAME_MS
        events.push({ type: 'speech_start', preRoll: [...this.preRoll] })
        this.preRoll = []
      }
      return events
    }

    this.frames.push(frame)
    this.speechMs += LIVE_FRAME_MS
    events.push({ type: 'speech_frame', frame })
    // Trailing syllables are quieter than onsets, so the bar to stay "in speech" is lower.
    this.silentMs = rms >= threshold * 0.65 ? 0 : this.silentMs + LIVE_FRAME_MS
    if (this.silentMs >= this.opts.endSilenceMs || this.speechMs >= this.opts.maxUtteranceMs) {
      events.push({ type: 'speech_end', frames: this.frames, durationMs: this.speechMs, silenceMs: this.silentMs })
      this.inSpeech = false
      this.voicedMs = 0
      this.onsetSilentFrames = 0
      this.recentVoiced = []
      this.frames = []
    }
    return events
  }
}

export function concatPcm(frames: Int16Array[]): Int16Array {
  const total = frames.reduce((sum, frame) => sum + frame.length, 0)
  const out = new Int16Array(total)
  let offset = 0
  for (const frame of frames) {
    out.set(frame, offset)
    offset += frame.length
  }
  return out
}

export const MIC_WORKLET_SOURCE = `
class OrinMicTap extends AudioWorkletProcessor {
  constructor() {
    super()
    this.frameSize = Math.max(128, Math.round(sampleRate * 0.032))
    this.buffer = new Float32Array(this.frameSize)
    this.length = 0
  }
  process(inputs) {
    const channel = inputs[0] && inputs[0][0]
    if (!channel) return true
    for (let i = 0; i < channel.length; i += 1) {
      this.buffer[this.length++] = channel[i]
      if (this.length === this.frameSize) {
        const out = this.buffer
        this.port.postMessage(out, [out.buffer])
        this.buffer = new Float32Array(this.frameSize)
        this.length = 0
      }
    }
    return true
  }
}
registerProcessor('orin-mic-tap', OrinMicTap)
`

export type MicCaptureOptions = {
  deviceId?: string
  headphoneMode?: boolean
  autoGainControl?: boolean
  locale?: UiLocale
  /** 16 kHz PCM16 frames of `LIVE_FRAME_SAMPLES`, with their RMS. */
  onFrame?: (frame: Int16Array, rms: number) => void
}

function resolveMicLocale(explicit?: UiLocale): UiLocale {
  return explicit ?? readStoredUiLocale() ?? detectBrowserUiLocale()
}

type AudioContextCtor = typeof AudioContext

function audioContextCtor(): AudioContextCtor | null {
  if (typeof window === 'undefined') return null
  const w = window as unknown as { AudioContext?: AudioContextCtor; webkitAudioContext?: AudioContextCtor }
  return w.AudioContext ?? w.webkitAudioContext ?? null
}

export function microphoneSupported(): boolean {
  return typeof navigator !== 'undefined' && Boolean(navigator.mediaDevices?.getUserMedia) && audioContextCtor() !== null
}

export async function listMicrophones(locale?: UiLocale): Promise<Array<{ deviceId: string; label: string }>> {
  if (typeof navigator === 'undefined' || !navigator.mediaDevices?.enumerateDevices) return []
  const activeLocale = resolveMicLocale(locale)
  const devices = await navigator.mediaDevices.enumerateDevices()
  return devices
    .filter((device) => device.kind === 'audioinput')
    .map((device, index) => ({
      deviceId: device.deviceId || `mic-${index}`,
      label: device.label || translate(activeLocale, 'pulse.liveVoice.meter.deviceFallback', { index: index + 1 }),
    }))
}

export class MicCapture {
  /** Smoothed meter value, 0..1, safe to read every animation frame. */
  level = 0
  private closed = false
  private node: AudioWorkletNode | ScriptProcessorNode | null = null
  private source: MediaStreamAudioSourceNode | null = null
  private sink: GainNode | null = null
  private frameBuf = new Float32Array(LIVE_FRAME_SAMPLES)
  private frameOffset = 0
  private resampler: StreamingResampler
  private removeInteractionResume: (() => void) | null = null

  private constructor(
    private readonly context: AudioContext,
    private readonly stream: MediaStream,
    private readonly options: MicCaptureOptions,
  ) {
    this.resampler = new StreamingResampler(context.sampleRate)
  }

  static async open(options: MicCaptureOptions = {}): Promise<MicCapture> {
    const activeLocale = resolveMicLocale(options.locale)
    const Ctor = audioContextCtor()
    if (!microphoneSupported() || !Ctor) {
      throw new MicAccessError('unavailable', translate(activeLocale, 'pulse.liveVoice.issues.micInsecureContext'))
    }
    let stream: MediaStream
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          ...(options.deviceId && options.deviceId !== 'default' ? { deviceId: { exact: options.deviceId } } : {}),
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: options.autoGainControl ?? true,
          channelCount: 1,
        },
      })
    } catch (error) {
      const name = error instanceof DOMException ? error.name : ''
      if (name === 'NotAllowedError' || name === 'SecurityError') {
        throw new MicAccessError('denied', translate(activeLocale, 'pulse.liveVoice.issues.micPermissionDenied'))
      }
      if (name === 'NotFoundError' || name === 'OverconstrainedError') {
        throw new MicAccessError('unavailable', translate(activeLocale, 'pulse.liveVoice.issues.micNotFound'))
      }
      if (name === 'NotReadableError' || name === 'AbortError' || name === 'TrackStartError') {
        throw new MicAccessError('error', translate(activeLocale, 'pulse.liveVoice.issues.micBusy'))
      }
      throw new MicAccessError('error', translate(activeLocale, 'pulse.liveVoice.issues.micOpenFailed'))
    }
    let context: AudioContext
    try {
      context = new Ctor()
    } catch (error) {
      for (const track of stream.getTracks()) track.stop()
      throw error
    }
    const capture = new MicCapture(context, stream, options)
    try {
      await capture.wire()
    } catch (error) {
      capture.close()
      throw error
    }
    return capture
  }

  private async wire(): Promise<void> {
    if (this.context.state === 'suspended') {
      await this.context.resume().catch(() => {})
    }
    if (this.context.state === 'suspended' && typeof window !== 'undefined') {
      const resumeOnGesture = (event: Event) => {
        if (event.type === 'keydown' && isKeyboardCaptureEvent(event)) return
        if (!this.closed && this.context.state === 'suspended') {
          void this.context.resume().catch(() => {})
        }
        this.removeInteractionResume?.()
      }
      window.addEventListener('pointerdown', resumeOnGesture, { once: true, passive: true })
      window.addEventListener('keydown', resumeOnGesture, { passive: true })
      this.removeInteractionResume = () => {
        window.removeEventListener('pointerdown', resumeOnGesture)
        window.removeEventListener('keydown', resumeOnGesture)
        this.removeInteractionResume = null
      }
    }
    this.source = this.context.createMediaStreamSource(this.stream)
    // Processing nodes only run while connected to the destination; a muted
    // gain keeps the graph alive without playing the microphone back.
    this.sink = this.context.createGain()
    this.sink.gain.value = 0
    this.sink.connect(this.context.destination)
    const onSamples = (samples: Float32Array) => this.consume(samples)
    if (this.context.audioWorklet && typeof AudioWorkletNode !== 'undefined') {
      try {
        const url = URL.createObjectURL(new Blob([MIC_WORKLET_SOURCE], { type: 'application/javascript' }))
        await this.context.audioWorklet.addModule(url)
        URL.revokeObjectURL(url)
        const node = new AudioWorkletNode(this.context, 'orin-mic-tap')
        node.port.onmessage = (event: MessageEvent<Float32Array>) => onSamples(event.data)
        this.source.connect(node)
        node.connect(this.sink)
        this.node = node
        return
      } catch {
        // Fall through to the ScriptProcessor path (older Chromium, strict CSP).
      }
    }
    const processor = this.context.createScriptProcessor(2048, 1, 1)
    processor.onaudioprocess = (event) => onSamples(event.inputBuffer.getChannelData(0).slice())
    this.source.connect(processor)
    processor.connect(this.sink)
    this.node = processor
  }

  private consume(samples: Float32Array): void {
    if (this.closed) return
    const target = levelFromRms(rmsOf(samples))
    // Fast attack, slower release: the meter jumps with a syllable and settles smoothly.
    this.level = target > this.level ? this.level * 0.35 + target * 0.65 : this.level * 0.85 + target * 0.15
    const resampled = this.resampler.process(samples)
    let offset = 0
    while (offset < resampled.length) {
      const needed = LIVE_FRAME_SAMPLES - this.frameOffset
      const copyLen = Math.min(needed, resampled.length - offset)
      this.frameBuf.set(resampled.subarray(offset, offset + copyLen), this.frameOffset)
      this.frameOffset += copyLen
      offset += copyLen
      if (this.frameOffset === LIVE_FRAME_SAMPLES) {
        this.frameOffset = 0
        this.options.onFrame?.(floatToPcm16(this.frameBuf), rmsOf(this.frameBuf))
      }
    }
  }

  get deviceLabel(): string {
    return this.stream.getAudioTracks()[0]?.label ?? ''
  }

  close(): void {
    if (this.closed) return
    this.closed = true
    this.level = 0
    this.removeInteractionResume?.()
    try {
      if (this.node && 'port' in this.node) this.node.port.onmessage = null
      this.node?.disconnect()
      this.source?.disconnect()
      this.sink?.disconnect()
    } catch {
      // Already torn down.
    }
    for (const track of this.stream.getTracks()) track.stop()
    void this.context.close().catch(() => {})
  }
}
