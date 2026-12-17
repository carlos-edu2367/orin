/**
 * Gapless 24 kHz PCM16 playback engine for full-duplex Live Voice.
 *
 * Uses a dedicated `AudioWorkletProcessor` (loaded via Blob URL, matching
 * `liveAudio.ts`) backed by a continuous sample queue so consecutive TTS
 * clauses stitch with zero clicks. Falls back cleanly to chained
 * `AudioBufferSourceNode`s when `AudioWorklet` is unavailable, and to a
 * clock-driven fallback in headless test environments (jsdom/Vitest).
 */

import { isKeyboardCaptureEvent } from '../../keybindings/keyboardCapture'
import { levelFromRms, StreamingResampler } from './liveAudio'

export const PLAYBACK_SAMPLE_RATE = 24000
export const BINARY_TTS_MAGIC = 'ORIN'
export const BINARY_TTS_HEADER_SIZE = 16

const FADE_OUT_MS = 20
const DUCK_GAIN = 0.18
const DUCK_RAMP_MS = 25
const PROGRESS_INTERVAL_MS = 60
const MAX_CHUNK_TEXT_ENTRIES = 64
const WORKLET_PREBUFFER_MS = 24
const WORKLET_IDLE_HANGOVER_MS = 160

export type DecodedBinaryTtsFrame = {
  epoch: number
  chunkSeq: number
  sampleRate: number
  pcm: Int16Array
}

export type PlaybackPosition = {
  chunkSeq: number
  playedMs: number
}

export type AudioPlaybackEvents = {
  onStart?: (chunkSeq: number, text?: string) => void
  onProgress?: (chunkSeq: number, playedMs: number, text?: string) => void
  onIdle?: () => void
}

const HOST_LITTLE_ENDIAN = (() => {
  const buf = new ArrayBuffer(2)
  new DataView(buf).setInt16(0, 1, true)
  return new Int16Array(buf)[0] === 1
})()

/**
 * Decode a 16-byte little-endian ORIN binary TTS frame:
 *   bytes 0..3   : ASCII "ORIN"
 *   bytes 4..7   : epoch (uint32 LE)
 *   bytes 8..11  : chunk_seq (uint32 LE)
 *   bytes 12..15 : sample_rate (uint32 LE)
 *   bytes 16..N  : raw PCM16 mono little-endian samples
 *
 * Returns `null` if the buffer is truncated, has an invalid magic header, or
 * has an invalid sample rate.
 */
export function decodeBinaryTtsFrame(buffer: ArrayBuffer): DecodedBinaryTtsFrame | null {
  if (!(buffer instanceof ArrayBuffer) || buffer.byteLength < BINARY_TTS_HEADER_SIZE) {
    return null
  }
  const view = new DataView(buffer)
  if (
    view.getUint8(0) !== 0x4f || // 'O'
    view.getUint8(1) !== 0x52 || // 'R'
    view.getUint8(2) !== 0x49 || // 'I'
    view.getUint8(3) !== 0x4e // 'N'
  ) {
    return null
  }
  const epoch = view.getUint32(4, true)
  const chunkSeq = view.getUint32(8, true)
  const sampleRate = view.getUint32(12, true)
  if (sampleRate === 0) {
    return null
  }

  const rawPcmBytes = buffer.byteLength - BINARY_TTS_HEADER_SIZE
  const alignedBytes = rawPcmBytes - (rawPcmBytes % 2)
  const sampleCount = alignedBytes / 2

  let pcm: Int16Array
  if (sampleCount === 0) {
    pcm = new Int16Array(0)
  } else if (HOST_LITTLE_ENDIAN) {
    pcm = new Int16Array(buffer.slice(BINARY_TTS_HEADER_SIZE, BINARY_TTS_HEADER_SIZE + alignedBytes))
  } else {
    pcm = new Int16Array(sampleCount)
    for (let i = 0; i < sampleCount; i += 1) {
      pcm[i] = view.getInt16(BINARY_TTS_HEADER_SIZE + i * 2, true)
    }
  }

  return { epoch, chunkSeq, sampleRate, pcm }
}

/**
 * AudioWorkletProcessor code registered via Blob URL.
 *
 * Keeps a continuous queue of resampled Float32 chunks and renders them
 * sample-by-sample with:
 *   - seamless cross-chunk transitions (zero pops/gaps),
 *   - 20 ms linear fade-out on `clear-fade` (barge-in / stop),
 *   - 25 ms smooth ducking ramp to 0.18 / back to 1.0,
 *   - sample-accurate `chunkSeq` + `playedMs` tracking and RMS level telemetry.
 */
export const PLAYBACK_WORKLET_SOURCE = `
class OrinPcmPlayer extends AudioWorkletProcessor {
  constructor() {
    super()
    this.queue = []
    this.queuedSamples = 0
    this.active = null
    this.gain = 1.0
    this.targetGain = 1.0
    this.duckStep = 1.0 / Math.max(1, Math.round(sampleRate * ${DUCK_RAMP_MS / 1000}))
    this.fadeTotal = 0
    this.fadeRemaining = 0
    this.fadingOut = false
    this.silentClear = false
    this.fadeStartGain = 1.0
    this.wasPlaying = false
    this.primed = false
    this.prebufferSamples = Math.max(128, Math.round(sampleRate * ${WORKLET_PREBUFFER_MS / 1000}))
    this.prebufferWaitSamples = 0
    this.idleHangoverSamples = Math.max(128, Math.round(sampleRate * ${WORKLET_IDLE_HANGOVER_MS / 1000}))
    this.emptySamples = 0
    this.telemetryCounter = 0
    this.telemetryInterval = Math.max(1, Math.round((sampleRate * 0.04) / 128))
    this.level = 0
    this.lastChunkSeq = -1
    this.lastPlayedMs = 0

    this.port.onmessage = (event) => {
      const msg = event.data
      if (!msg || typeof msg !== 'object') return
      if (msg.type === 'push' && msg.samples instanceof Float32Array && msg.samples.length > 0) {
        if (this.fadingOut || this.fadeRemaining > 0) {
          this.active = null
          this.fadingOut = false
          this.silentClear = false
          this.fadeRemaining = 0
          this.gain = this.targetGain
        }
        this.queue.push({
          samples: msg.samples,
          offset: 0,
          chunkSeq: msg.chunkSeq >>> 0,
          playedSamples: 0,
        })
        this.queuedSamples += msg.samples.length
        this.emptySamples = 0
      } else if (msg.type === 'duck') {
        this.targetGain = msg.ducked ? ${DUCK_GAIN} : 1.0
      } else if (msg.type === 'clear-fade') {
        const silent = msg.silent !== false
        this.queue.length = 0
        this.queuedSamples = 0
        this.prebufferWaitSamples = 0
        this.emptySamples = 0
        this.primed = false
        if (this.active && !this.fadingOut) {
          this.fadingOut = true
          this.silentClear = silent
          this.fadeTotal = Math.max(1, Math.round(sampleRate * ${FADE_OUT_MS / 1000}))
          this.fadeRemaining = this.fadeTotal
          this.fadeStartGain = this.gain
        } else if (!this.active) {
          this.fadingOut = false
          this.silentClear = false
          this.fadeRemaining = 0
          this.targetGain = 1.0
          this.gain = 1.0
          if (this.wasPlaying) {
            this.wasPlaying = false
            this.level = 0
            if (!silent) {
              this.port.postMessage({ type: 'idle' })
            }
          }
        }
      } else if (msg.type === 'reset') {
        this.queue.length = 0
        this.queuedSamples = 0
        this.active = null
        this.fadingOut = false
        this.silentClear = false
        this.fadeRemaining = 0
        this.primed = false
        this.prebufferWaitSamples = 0
        this.emptySamples = 0
        this.targetGain = 1.0
        this.gain = 1.0
        this.level = 0
        this.lastChunkSeq = -1
        this.lastPlayedMs = 0
        this.wasPlaying = false
      }
    }
  }

  _advanceChunk() {
    if (this.queue.length === 0) {
      this.active = null
      return null
    }
    this.active = this.queue.shift()
    this.queuedSamples = Math.max(0, this.queuedSamples - this.active.samples.length)
    this.lastChunkSeq = this.active.chunkSeq
    this.lastPlayedMs = 0
    this.port.postMessage({ type: 'chunk-start', chunkSeq: this.active.chunkSeq })
    return this.active
  }

  process(_inputs, outputs) {
    const output = outputs[0]?.[0]
    if (!output) return true
    const frames = output.length

    // Initial 24 ms jitter pre-buffer only when transitioning out of idle.
    if (!this.primed && !this.active) {
      if (this.queue.length === 0) {
        for (let i = 0; i < frames; i += 1) output[i] = 0
        return true
      }
      if (this.queuedSamples >= this.prebufferSamples || this.prebufferWaitSamples >= this.prebufferSamples) {
        this.primed = true
        this.prebufferWaitSamples = 0
      } else {
        this.prebufferWaitSamples += frames
        for (let i = 0; i < frames; i += 1) output[i] = 0
        return true
      }
    }

    let sumSq = 0
    let silentInBlock = 0

    for (let i = 0; i < frames; i += 1) {
      if (!this.active) {
        this._advanceChunk()
      }

      if (!this.active) {
        output[i] = 0
        silentInBlock += 1
        continue
      }

      this.wasPlaying = true
      this.emptySamples = 0
      const raw = this.active.samples[this.active.offset]
      this.active.offset += 1
      this.active.playedSamples += 1
      this.lastChunkSeq = this.active.chunkSeq
      this.lastPlayedMs = Math.round((this.active.playedSamples / sampleRate) * 1000)

      let sampleGain = this.gain
      if (this.fadingOut) {
        if (this.fadeRemaining > 0) {
          sampleGain = this.fadeStartGain * (this.fadeRemaining / this.fadeTotal)
          this.fadeRemaining -= 1
        } else {
          sampleGain = 0
        }
      } else if (this.gain !== this.targetGain) {
        if (this.gain < this.targetGain) {
          this.gain = Math.min(this.targetGain, this.gain + this.duckStep)
        } else {
          this.gain = Math.max(this.targetGain, this.gain - this.duckStep)
        }
        sampleGain = this.gain
      }

      const outSample = raw * sampleGain
      output[i] = outSample
      sumSq += outSample * outSample

      if (this.fadingOut && this.fadeRemaining <= 0) {
        const wasSilent = this.silentClear
        this.active = null
        this.queue.length = 0
        this.queuedSamples = 0
        this.fadingOut = false
        this.silentClear = false
        this.primed = false
        this.prebufferWaitSamples = 0
        this.emptySamples = 0
        this.targetGain = 1.0
        this.gain = 1.0
        this.wasPlaying = false
        this.level = 0
        for (let j = i + 1; j < frames; j += 1) output[j] = 0
        if (!wasSilent) {
          this.port.postMessage({
            type: 'telemetry',
            level: 0,
            chunkSeq: this.lastChunkSeq,
            playedMs: this.lastPlayedMs,
          })
          this.port.postMessage({ type: 'idle' })
        }
        return true
      }

      if (this.active.offset >= this.active.samples.length) {
        this.active = null
      }
    }

    const rms = Math.sqrt(sumSq / frames)
    let perceptual = 0
    if (rms > 0) {
      const db = 20 * Math.log10(rms)
      perceptual = Math.max(0, Math.min(1, (db + 60) / 48))
    }
    this.level = this.level * 0.55 + perceptual * 0.45

    // Emit idle only after ${WORKLET_IDLE_HANGOVER_MS} ms consecutive empty queue to prevent false idle between chunks.
    if (!this.active && this.queue.length === 0 && this.wasPlaying) {
      this.emptySamples += silentInBlock > 0 ? silentInBlock : frames
      if (this.emptySamples >= this.idleHangoverSamples) {
        this.wasPlaying = false
        this.primed = false
        this.prebufferWaitSamples = 0
        this.emptySamples = 0
        this.level = 0
        this.port.postMessage({
          type: 'telemetry',
          level: 0,
          chunkSeq: this.lastChunkSeq,
          playedMs: this.lastPlayedMs,
        })
        this.port.postMessage({ type: 'idle' })
        return true
      }
    } else if (this.active || this.queue.length > 0) {
      this.emptySamples = 0
    }

    this.telemetryCounter += 1
    if (this.telemetryCounter >= this.telemetryInterval) {
      this.telemetryCounter = 0
      if (this.wasPlaying) {
        this.port.postMessage({
          type: 'telemetry',
          level: this.level,
          chunkSeq: this.lastChunkSeq,
          playedMs: this.lastPlayedMs,
        })
      }
    }
    return true
  }
}
registerProcessor('orin-pcm-player', OrinPcmPlayer)
`

type QueuedChunk = {
  pcm: Int16Array
  sampleRate: number
  chunkSeq: number
  text?: string
}

type FallbackActiveEntry = {
  chunkSeq: number
  text?: string
  durationMs: number
  startTimeSec: number
  endTimeSec: number
  startedWallMs: number
  rmsLevel: number
  source?: AudioBufferSourceNode
  startedNotified: boolean
}

type AudioContextCtor = typeof AudioContext

function pcm16ToFloat32(pcm: Int16Array): Float32Array {
  const out = new Float32Array(pcm.length)
  for (let i = 0; i < pcm.length; i += 1) {
    out[i] = pcm[i] / 0x8000
  }
  return out
}

function perceptualLevelOfPcm16(pcm: Int16Array): number {
  if (pcm.length === 0) return 0
  let sum = 0
  for (let i = 0; i < pcm.length; i += 1) {
    const v = pcm[i] / 0x8000
    sum += v * v
  }
  return levelFromRms(Math.sqrt(sum / pcm.length))
}

function resolveAudioContextCtor(): AudioContextCtor | null {
  if (typeof window === 'undefined') return null
  const w = window as unknown as { AudioContext?: AudioContextCtor; webkitAudioContext?: AudioContextCtor }
  return w.AudioContext ?? w.webkitAudioContext ?? null
}

/**
 * Continuous 24 kHz PCM playback engine for Live Voice full-duplex sessions.
 */
export class AudioPlaybackWorklet {
  private readonly events: AudioPlaybackEvents
  private context: AudioContext | null = null
  private workletNode: AudioWorkletNode | null = null
  private gainNode: GainNode | null = null
  private analyser: AnalyserNode | null = null
  private analyserData: Uint8Array<ArrayBuffer> | null = null

  private mode: 'uninitialized' | 'initializing' | 'worklet' | 'buffer' | 'virtual' = 'uninitialized'
  private initPromise: Promise<void> | null = null
  private pendingInitChunks: QueuedChunk[] = []
  private chunkTexts = new Map<number, string>()
  private sinkId = ''
  private removeInteractionResume: (() => void) | null = null

  private resampler: StreamingResampler | null = null
  private resamplerInputRate = 0
  private resamplerOutputRate = 0

  private isPlaying = false
  private isDucked = false
  private disposed = false
  private generation = 0
  private level = 0
  private currentChunkSeq = -1
  private currentPlayedMs = 0

  // Fallback scheduling state (AudioBufferSourceNode & virtual jsdom timer)
  private nextStartTimeSec = 0
  private fallbackEntries: FallbackActiveEntry[] = []
  private fadingOutEntries: FallbackActiveEntry[] = []
  private fallbackTimer: number | null = null
  private fadeTimer: number | null = null

  constructor(events: AudioPlaybackEvents = {}) {
    this.events = events
  }

  async prewarm(sinkId?: string): Promise<void> {
    if (this.disposed) return
    if (sinkId !== undefined) {
      this.sinkId = !sinkId || sinkId === 'default' ? '' : sinkId
    }
    if (this.mode === 'uninitialized') {
      this.initialize(true)
    }
    if (this.initPromise) {
      await this.initPromise
    }
    if (this.disposed) return
    const context = this.context
    if (!context) return
    if (sinkId !== undefined || this.sinkId) {
      await this.applySinkId(context, this.sinkId)
    }
    if (context.state === 'suspended') {
      await context.resume?.().catch?.(() => {})
    }
    if (!this.disposed && context.state === 'suspended') {
      this.attachInteractionResume(context)
    }
  }

  async setSinkId(deviceId: string): Promise<void> {
    if (this.disposed) return
    const normalized = !deviceId || deviceId === 'default' ? '' : deviceId
    this.sinkId = normalized
    await this.applySinkId(this.context, normalized)
  }

  private async applySinkId(context: AudioContext | null, sinkId: string): Promise<void> {
    if (!context || this.disposed) return
    const sinkCapable = context as AudioContext & { setSinkId?: (id: string) => Promise<void> }
    if (typeof sinkCapable.setSinkId !== 'function') return
    try {
      await sinkCapable.setSinkId(sinkId)
    } catch {
      // Ignore unsupported or unavailable audio output devices gracefully.
    }
  }

  private attachInteractionResume(context: AudioContext): void {
    if (this.removeInteractionResume || this.disposed || typeof window === 'undefined') return
    const resumeOnGesture = (event: Event) => {
      if (event.type === 'keydown' && isKeyboardCaptureEvent(event)) return
      if (!this.disposed && context.state === 'suspended') {
        void context.resume?.().catch?.(() => {})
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

  private stopEntries(entries: FallbackActiveEntry[]): void {
    for (const entry of entries) {
      try {
        entry.source?.stop()
        entry.source?.disconnect()
      } catch {
        // Already ended
      }
    }
  }

  private cancelPendingFadeAndRestoreGain(): void {
    if (this.fadeTimer !== null) {
      window.clearTimeout(this.fadeTimer)
      this.fadeTimer = null
    }
    if (this.fadingOutEntries.length > 0) {
      this.stopEntries(this.fadingOutEntries.splice(0))
      if (this.gainNode && this.context) {
        const now = this.context.currentTime
        const target = this.isDucked ? DUCK_GAIN : 1.0
        try {
          this.gainNode.gain.cancelScheduledValues?.(now)
          this.gainNode.gain.setValueAtTime?.(target, now)
        } catch {
          this.gainNode.gain.value = target
        }
      }
    }
  }

  get playing(): boolean {
    return this.isPlaying
  }

  get ducked(): boolean {
    return this.isDucked
  }

  get suspended(): boolean {
    return Boolean(this.context && this.context.state === 'suspended')
  }

  isSuspended(): boolean {
    return this.suspended
  }

  outputLevel(): number {
    return this.isPlaying ? this.level : 0
  }

  playbackPosition(): PlaybackPosition {
    if (this.mode === 'buffer' || this.mode === 'virtual') {
      this.updateFallbackPosition()
    }
    return {
      chunkSeq: this.currentChunkSeq >= 0 ? this.currentChunkSeq : 0,
      playedMs: this.currentChunkSeq >= 0 ? this.currentPlayedMs : 0,
    }
  }

  enqueuePcm16(pcm: Int16Array, sampleRate: number, chunkSeq: number, text?: string): void {
    if (this.disposed || pcm.length === 0) return
    const safeRate = sampleRate > 0 ? sampleRate : PLAYBACK_SAMPLE_RATE
    if (text !== undefined) {
      if (this.chunkTexts.has(chunkSeq)) {
        this.chunkTexts.delete(chunkSeq)
      }
      this.chunkTexts.set(chunkSeq, text)
      while (this.chunkTexts.size > MAX_CHUNK_TEXT_ENTRIES) {
        const oldestKey = this.chunkTexts.keys().next().value
        if (oldestKey === undefined) break
        this.chunkTexts.delete(oldestKey)
      }
    }

    this.cancelPendingFadeAndRestoreGain()

    this.isPlaying = true
    if (this.currentChunkSeq < 0) {
      this.currentChunkSeq = chunkSeq
      this.currentPlayedMs = 0
    }

    const chunk: QueuedChunk = { pcm, sampleRate: safeRate, chunkSeq, text }

    if (this.mode === 'uninitialized') {
      this.pendingInitChunks.push(chunk)
      this.initialize()
      return
    }
    if (this.mode === 'initializing') {
      this.pendingInitChunks.push(chunk)
      return
    }
    if (this.mode === 'worklet') {
      this.postChunkToWorklet(chunk)
      return
    }
    if (this.mode === 'buffer') {
      this.scheduleBufferChunk(chunk)
      return
    }
    this.scheduleVirtualChunk(chunk)
  }

  setDucked(ducked: boolean): void {
    if (this.disposed) return
    this.isDucked = ducked
    const target = ducked ? DUCK_GAIN : 1.0

    if (this.mode === 'worklet' && this.workletNode) {
      this.workletNode.port.postMessage({ type: 'duck', ducked })
      return
    }

    if (this.gainNode && this.context) {
      const now = this.context.currentTime
      const param = this.gainNode.gain
      try {
        param.cancelScheduledValues?.(now)
        param.setValueAtTime?.(param.value, now)
        param.linearRampToValueAtTime?.(target, now + DUCK_RAMP_MS / 1000)
      } catch {
        param.value = target
      }
    }
  }

  clearWithFade(options?: { silent?: boolean }): void {
    if (this.disposed) return
    const silent = options?.silent !== false
    this.generation += 1
    this.pendingInitChunks.length = 0
    this.chunkTexts.clear()
    this.resampler = null
    this.isDucked = false

    if (this.fadeTimer !== null) {
      window.clearTimeout(this.fadeTimer)
      this.fadeTimer = null
    }
    if (this.fadingOutEntries.length > 0) {
      this.stopEntries(this.fadingOutEntries.splice(0))
    }

    if (this.mode === 'worklet' && this.workletNode) {
      const wasPlaying = this.isPlaying
      this.isPlaying = false
      this.level = 0
      this.currentChunkSeq = -1
      this.currentPlayedMs = 0
      this.workletNode.port.postMessage({ type: 'clear-fade', silent })
      if (!silent && wasPlaying) {
        this.events.onIdle?.()
      }
      return
    }

    const wasPlaying = this.isPlaying
    this.isPlaying = false
    this.level = 0
    this.currentChunkSeq = -1
    this.currentPlayedMs = 0
    this.stopFallbackTimer()

    if (this.mode === 'buffer' && this.context && this.gainNode && this.fallbackEntries.length > 0) {
      const entriesToStop = this.fallbackEntries.splice(0)
      this.fadingOutEntries.push(...entriesToStop)
      const now = this.context.currentTime
      const fadeSec = FADE_OUT_MS / 1000
      const param = this.gainNode.gain
      try {
        param.cancelScheduledValues?.(now)
        param.setValueAtTime?.(param.value, now)
        param.linearRampToValueAtTime?.(0.0001, now + fadeSec)
      } catch {
        param.value = 0
      }
      const gen = this.generation
      const finishStop = () => {
        this.stopEntries(entriesToStop)
        for (const entry of entriesToStop) {
          const idx = this.fadingOutEntries.indexOf(entry)
          if (idx >= 0) this.fadingOutEntries.splice(idx, 1)
        }
        if (this.gainNode && this.context && this.generation === gen) {
          try {
            this.gainNode.gain.cancelScheduledValues?.(this.context.currentTime)
            this.gainNode.gain.setValueAtTime?.(1.0, this.context.currentTime)
          } catch {
            this.gainNode.gain.value = 1.0
          }
        }
      }
      if (typeof window !== 'undefined') {
        this.fadeTimer = window.setTimeout(() => {
          this.fadeTimer = null
          finishStop()
        }, FADE_OUT_MS + 4)
      } else {
        finishStop()
      }
      this.nextStartTimeSec = this.context.currentTime
    } else {
      this.stopEntries(this.fallbackEntries.splice(0))
      this.nextStartTimeSec = this.context?.currentTime ?? 0
    }

    if (!silent && wasPlaying) {
      this.events.onIdle?.()
    }
  }

  stop(): void {
    this.clearWithFade({ silent: true })
  }

  dispose(): void {
    if (this.disposed) return
    this.disposed = true
    this.generation += 1
    this.isPlaying = false
    this.isDucked = false
    this.level = 0
    this.currentChunkSeq = -1
    this.currentPlayedMs = 0
    this.pendingInitChunks.length = 0
    this.chunkTexts.clear()
    this.removeInteractionResume?.()
    this.stopFallbackTimer()
    if (this.fadeTimer !== null) {
      window.clearTimeout(this.fadeTimer)
      this.fadeTimer = null
    }
    this.stopEntries(this.fadingOutEntries.splice(0))
    this.stopEntries(this.fallbackEntries.splice(0))
    try {
      if (this.workletNode) {
        this.workletNode.port.onmessage = null
        this.workletNode.port.postMessage({ type: 'reset' })
        this.workletNode.disconnect()
      }
      this.gainNode?.disconnect()
      this.analyser?.disconnect()
    } catch {
      // Already torn down
    }
    this.workletNode = null
    this.gainNode = null
    this.analyser = null
    this.analyserData = null
    this.initPromise = null
    if (this.context) {
      void this.context.close?.().catch?.(() => {})
      this.context = null
    }
  }

  private initialize(fromPrewarm = false): void {
    const Ctor = resolveAudioContextCtor()
    if (!Ctor) {
      this.mode = 'virtual'
      this.initPromise = Promise.resolve()
      this.flushPending()
      return
    }

    let context: AudioContext
    try {
      try {
        context = new Ctor({ sampleRate: PLAYBACK_SAMPLE_RATE })
      } catch {
        context = new Ctor()
      }
    } catch {
      this.mode = 'virtual'
      this.initPromise = Promise.resolve()
      this.flushPending()
      return
    }

    this.context = context
    if (!fromPrewarm) {
      if (this.sinkId) {
        void this.applySinkId(context, this.sinkId)
      }
      if (context.state === 'suspended') {
        void context.resume?.().catch?.(() => {})
        this.attachInteractionResume(context)
      }
    }

    const canUseWorklet =
      Boolean(context.audioWorklet && typeof context.audioWorklet.addModule === 'function') &&
      typeof AudioWorkletNode !== 'undefined' &&
      typeof URL !== 'undefined' &&
      typeof URL.createObjectURL === 'function'

    if (canUseWorklet) {
      this.mode = 'initializing'
      const blobUrl = URL.createObjectURL(new Blob([PLAYBACK_WORKLET_SOURCE], { type: 'application/javascript' }))
      this.initPromise = context.audioWorklet
        .addModule(blobUrl)
        .then(() => {
          URL.revokeObjectURL(blobUrl)
          if (this.disposed || this.context !== context) return
          const node = new AudioWorkletNode(context, 'orin-pcm-player', {
            numberOfInputs: 0,
            numberOfOutputs: 1,
            outputChannelCount: [1],
          })
          node.port.onmessage = (event: MessageEvent) => this.handleWorkletMessage(event.data)
          node.connect(context.destination)
          this.workletNode = node
          this.mode = 'worklet'
          if (this.isDucked) {
            node.port.postMessage({ type: 'duck', ducked: true })
          }
          // Always flush chunks queued after any clearWithFade() that happened during addModule().
          this.flushPending()
        })
        .catch(() => {
          URL.revokeObjectURL(blobUrl)
          if (this.disposed || this.context !== context) return
          this.setupBufferFallback(context)
          this.flushPending()
        })
      return
    }

    this.setupBufferFallback(context)
    this.initPromise = Promise.resolve()
    this.flushPending()
  }

  private setupBufferFallback(context: AudioContext): void {
    if (typeof context.createBuffer !== 'function' || typeof context.createBufferSource !== 'function') {
      this.mode = 'virtual'
      return
    }
    this.mode = 'buffer'
    try {
      const gain = context.createGain()
      gain.gain.value = this.isDucked ? DUCK_GAIN : 1.0
      if (typeof context.createAnalyser === 'function') {
        const analyser = context.createAnalyser()
        analyser.fftSize = 512
        gain.connect(analyser)
        analyser.connect(context.destination)
        this.analyser = analyser
        this.analyserData = new Uint8Array(new ArrayBuffer(analyser.fftSize))
      } else {
        gain.connect(context.destination)
      }
      this.gainNode = gain
    } catch {
      this.mode = 'virtual'
    }
  }

  private flushPending(): void {
    const queued = this.pendingInitChunks.splice(0)
    for (const chunk of queued) {
      if (this.mode === 'worklet') {
        this.postChunkToWorklet(chunk)
      } else if (this.mode === 'buffer') {
        this.scheduleBufferChunk(chunk)
      } else {
        this.scheduleVirtualChunk(chunk)
      }
    }
  }

  private resampleForContext(pcm: Int16Array, inputRate: number, outputRate: number): Float32Array {
    const floats = pcm16ToFloat32(pcm)
    if (inputRate === outputRate) return floats
    if (!this.resampler || this.resamplerInputRate !== inputRate || this.resamplerOutputRate !== outputRate) {
      this.resampler = new StreamingResampler(inputRate, outputRate)
      this.resamplerInputRate = inputRate
      this.resamplerOutputRate = outputRate
    }
    return this.resampler.process(floats)
  }

  private postChunkToWorklet(chunk: QueuedChunk): void {
    const context = this.context
    const node = this.workletNode
    if (!context || !node) return
    void context.resume?.().catch?.(() => {})
    const outputRate = context.sampleRate || PLAYBACK_SAMPLE_RATE
    const samples = this.resampleForContext(chunk.pcm, chunk.sampleRate, outputRate)
    if (samples.length === 0) return
    node.port.postMessage(
      {
        type: 'push',
        samples,
        chunkSeq: chunk.chunkSeq,
      },
      [samples.buffer],
    )
  }

  private pruneChunkTextsBefore(activeSeq: number): void {
    for (const key of this.chunkTexts.keys()) {
      if (key < activeSeq) {
        this.chunkTexts.delete(key)
      }
    }
  }

  private handleWorkletMessage(data: unknown): void {
    if (this.disposed || !data || typeof data !== 'object') return
    const msg = data as Record<string, unknown>
    if (msg.type === 'chunk-start') {
      const seq = typeof msg.chunkSeq === 'number' ? msg.chunkSeq : -1
      if (seq >= 0) {
        this.pruneChunkTextsBefore(seq)
        this.currentChunkSeq = seq
        this.currentPlayedMs = 0
      }
      this.isPlaying = true
      this.events.onStart?.(seq >= 0 ? seq : 0, seq >= 0 ? this.chunkTexts.get(seq) : undefined)
    } else if (msg.type === 'telemetry') {
      const seq = typeof msg.chunkSeq === 'number' && msg.chunkSeq >= 0 ? msg.chunkSeq : this.currentChunkSeq
      const playedMs = typeof msg.playedMs === 'number' ? msg.playedMs : this.currentPlayedMs
      const level = typeof msg.level === 'number' ? msg.level : 0
      if (seq >= 0) {
        this.currentChunkSeq = seq
        this.currentPlayedMs = playedMs
      }
      this.level = level
      if (this.isPlaying && seq >= 0) {
        this.events.onProgress?.(seq, playedMs, this.chunkTexts.get(seq))
      }
    } else if (msg.type === 'idle') {
      const wasPlaying = this.isPlaying
      this.isPlaying = false
      this.level = 0
      this.currentChunkSeq = -1
      this.currentPlayedMs = 0
      this.chunkTexts.clear()
      if (wasPlaying) {
        this.events.onIdle?.()
      }
    }
  }

  private scheduleBufferChunk(chunk: QueuedChunk): void {
    const context = this.context
    const gain = this.gainNode
    if (!context || !gain) {
      this.scheduleVirtualChunk(chunk)
      return
    }
    void context.resume?.().catch?.(() => {})
    const outputRate = context.sampleRate || chunk.sampleRate
    const samples = this.resampleForContext(chunk.pcm, chunk.sampleRate, outputRate)
    if (samples.length === 0) return

    const buffer = context.createBuffer(1, samples.length, outputRate)
    buffer.getChannelData(0).set(samples)

    const source = context.createBufferSource()
    source.buffer = buffer
    source.connect(gain)

    const now = context.currentTime
    const startAt = Math.max(now, this.nextStartTimeSec)
    const durationSec = samples.length / outputRate
    const endAt = startAt + durationSec
    this.nextStartTimeSec = endAt

    const entry: FallbackActiveEntry = {
      chunkSeq: chunk.chunkSeq,
      text: chunk.text,
      durationMs: Math.round(durationSec * 1000),
      startTimeSec: startAt,
      endTimeSec: endAt,
      startedWallMs: Date.now() + Math.max(0, (startAt - now) * 1000),
      rmsLevel: perceptualLevelOfPcm16(chunk.pcm),
      source,
      startedNotified: false,
    }
    this.fallbackEntries.push(entry)

    const gen = this.generation
    source.onended = () => {
      if (this.disposed || this.generation !== gen) return
      const idx = this.fallbackEntries.indexOf(entry)
      if (idx >= 0) this.fallbackEntries.splice(idx, 1)
      this.chunkTexts.delete(entry.chunkSeq)
      this.currentChunkSeq = entry.chunkSeq
      this.currentPlayedMs = entry.durationMs
      if (this.fallbackEntries.length === 0) {
        this.finishFallbackPlayback()
      }
    }

    if (this.fallbackEntries.length === 1) {
      entry.startedNotified = true
      this.currentChunkSeq = entry.chunkSeq
      this.currentPlayedMs = 0
      this.level = entry.rmsLevel * (this.isDucked ? DUCK_GAIN : 1)
      this.events.onStart?.(entry.chunkSeq, entry.text)
    }

    source.start(startAt)
    this.ensureFallbackTimer()
  }

  private scheduleVirtualChunk(chunk: QueuedChunk): void {
    const durationMs = Math.max(10, Math.round((chunk.pcm.length / chunk.sampleRate) * 1000))
    const nowMs = Date.now()
    const lastEndMs =
      this.fallbackEntries.length > 0
        ? this.fallbackEntries[this.fallbackEntries.length - 1].startedWallMs +
          this.fallbackEntries[this.fallbackEntries.length - 1].durationMs
        : nowMs
    const startWallMs = Math.max(nowMs, lastEndMs)

    const entry: FallbackActiveEntry = {
      chunkSeq: chunk.chunkSeq,
      text: chunk.text,
      durationMs,
      startTimeSec: startWallMs / 1000,
      endTimeSec: (startWallMs + durationMs) / 1000,
      startedWallMs: startWallMs,
      rmsLevel: perceptualLevelOfPcm16(chunk.pcm),
      startedNotified: false,
    }
    this.fallbackEntries.push(entry)

    if (this.fallbackEntries.length === 1) {
      entry.startedNotified = true
      this.currentChunkSeq = entry.chunkSeq
      this.currentPlayedMs = 0
      this.level = entry.rmsLevel * (this.isDucked ? DUCK_GAIN : 1)
      this.events.onStart?.(entry.chunkSeq, entry.text)
    }

    this.ensureFallbackTimer()
  }

  private ensureFallbackTimer(): void {
    if (this.fallbackTimer !== null || typeof window === 'undefined') return
    this.fallbackTimer = window.setInterval(() => {
      if (this.disposed) {
        this.stopFallbackTimer()
        return
      }
      this.updateFallbackPosition()
    }, PROGRESS_INTERVAL_MS)
  }

  private stopFallbackTimer(): void {
    if (this.fallbackTimer !== null && typeof window !== 'undefined') {
      window.clearInterval(this.fallbackTimer)
    }
    this.fallbackTimer = null
  }

  private finishFallbackPlayback(): void {
    this.stopFallbackTimer()
    const wasPlaying = this.isPlaying
    this.isPlaying = false
    this.level = 0
    this.currentChunkSeq = -1
    this.currentPlayedMs = 0
    this.chunkTexts.clear()
    if (wasPlaying) {
      this.events.onIdle?.()
    }
  }

  private updateFallbackPosition(): void {
    if (this.fallbackEntries.length === 0) {
      if (this.isPlaying) {
        this.finishFallbackPlayback()
      }
      return
    }

    const nowSec = this.mode === 'buffer' && this.context ? this.context.currentTime : Date.now() / 1000

    while (this.fallbackEntries.length > 0 && nowSec >= this.fallbackEntries[0].endTimeSec) {
      const done = this.fallbackEntries.shift()!
      this.chunkTexts.delete(done.chunkSeq)
      this.currentChunkSeq = done.chunkSeq
      this.currentPlayedMs = done.durationMs
    }

    if (this.fallbackEntries.length === 0) {
      this.finishFallbackPlayback()
      return
    }

    const active = this.fallbackEntries[0]
    if (!active.startedNotified && nowSec >= active.startTimeSec) {
      active.startedNotified = true
      this.currentChunkSeq = active.chunkSeq
      this.currentPlayedMs = 0
      this.events.onStart?.(active.chunkSeq, active.text)
    }

    const elapsedMs = Math.max(0, Math.min(active.durationMs, Math.round((nowSec - active.startTimeSec) * 1000)))
    this.currentChunkSeq = active.chunkSeq
    this.currentPlayedMs = elapsedMs

    let targetLevel = active.rmsLevel * (this.isDucked ? DUCK_GAIN : 1)
    if (this.mode === 'buffer' && this.analyser && this.analyserData) {
      try {
        this.analyser.getByteTimeDomainData(this.analyserData)
        let sum = 0
        for (let i = 0; i < this.analyserData.length; i += 1) {
          const v = (this.analyserData[i] - 128) / 128
          sum += v * v
        }
        const measured = levelFromRms(Math.sqrt(sum / this.analyserData.length))
        if (measured > 0) targetLevel = measured
      } catch {
        // Keep RMS fallback
      }
    }
    this.level = this.level * 0.55 + targetLevel * 0.45

    this.events.onProgress?.(active.chunkSeq, elapsedMs, active.text)
  }
}
