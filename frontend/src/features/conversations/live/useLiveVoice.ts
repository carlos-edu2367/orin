import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { ApiClient } from '../../../api/client'
import {
  connectLiveVoiceSession,
  type LiveSessionServerState,
  type LiveVoiceServerEvent,
  type LiveVoiceSocketConfig,
  type LiveVoiceSocketHandle,
  type LiveVoiceTurnMetrics,
  type WordTiming,
} from '../../../api/conversations'
import { UNAVAILABLE_CAPABILITIES, type LiveVoiceCapabilities } from '../../../api/liveVoice'
import { translate, useI18n, type UiLocale } from '../../../i18n'
import type { LiveVoicePhase } from '../activityTypes'
import { BrowserRecognition, browserRecognitionSupported } from './browserRecognition'
import { isEchoOfRecentTts, type TimestampedTtsEntry } from './echo'
import { EnergyVad, LIVE_SAMPLE_RATE, MicAccessError, MicCapture, concatPcm, type VadEvent } from './liveAudio'
import { AudioPlaybackWorklet } from './livePlayback'
import { SpeechOutput, textForSpeech } from './liveSpeech'
import {
  resolveStt,
  resolveTts,
  sttModelFor,
  ttsSelection,
  type LiveVoicePrefs,
  type ResolvedStt,
  type TtsEngine,
  type TtsPace,
} from './liveVoicePrefs'

export type AssistantSpeechItem = {
  id: string
  text: string
  turnId?: string
  messageId?: string
}

export type LiveVoiceIssue = {
  code: string
  message: string
  hint?: string
}

export type UseLiveVoiceOptions = {
  active: boolean
  conversationId?: string
  client: ApiClient
  prefs: LiveVoicePrefs
  capabilities: LiveVoiceCapabilities | null
  /** Everything the assistant has asked to say in this conversation, oldest first. */
  assistantSpeech: ReadonlyArray<AssistantSpeechItem>
  /** A turn is running (the assistant is thinking or using tools). */
  assistantBusy: boolean
  onUtterance: (text: string) => void
  voiceInstructions?: string
  responseLanguage?: string | null
  uiLocale?: UiLocale
  pushToTalk?: boolean
  speakerDeviceId?: string
  workingStatusText?: string | null
}

export type LiveVoiceController = {
  phase: LiveVoicePhase
  sttEngine: ResolvedStt
  ttsEngine: TtsEngine
  /** Model and voice the chosen engine speaks with ('' for the system voice). */
  ttsModelId: string
  ttsVoice: string
  ttsStyle: string | null
  ttsPace: TtsPace
  orchestrationMode: 'server' | 'client'
  workingLabel: string | null
  userText: string
  assistantText: string
  assistantCharIndex: number
  issue: LiveVoiceIssue | null
  turnMetrics: LiveVoiceTurnMetrics | null
  muted: boolean
  setMuted: (muted: boolean) => void
  setSpeakerDeviceId: (deviceId: string) => Promise<void>
  interrupt: () => void
  setPushToTalkHeld: (held: boolean) => void
  /** 0..1, read every animation frame by the orb and the meter. */
  micLevel: () => number
  outputLevel: () => number
  thinkingAudio: () => boolean
  dismissIssue: () => void
}

type TtsMetaEntry = {
  cleanText: string
  wordTimings: WordTiming[]
  durationMs: number
}

const INTERRUPTED_FLASH_MS = 900
const AWAIT_REPLY_TIMEOUT_MS = 90_000
const TRANSCRIBE_TIMEOUT_MS = 25_000
const PLAYBACK_PROGRESS_THROTTLE_MS = 250
const PLAYBACK_STALE_BINARY_TIMEOUT_MS = 2500
const MAX_TTS_META_ENTRIES = 64
const MAX_WS_RECONNECT_ATTEMPTS = 3
const WS_RECONNECT_BACKOFF_MS = [400, 1200, 2500] as const

function ttsMetaKey(epoch: number, chunkSeq: number): string {
  return `${epoch}:${chunkSeq}`
}

function connectionLostMessage(locale: UiLocale): string {
  return locale === 'pt-BR'
    ? 'A conexão de voz caiu e não foi possível reconectar. Tente reabrir a chamada.'
    : 'Voice connection lost and could not reconnect. Please reopen the call.'
}

function resolveCharIndexForPlayback(text: string, playedMs: number, meta?: TtsMetaEntry): number {
  if (!text) return 0
  const timings = meta?.wordTimings
  if (timings && timings.length > 0) {
    let charIndex = 0
    for (const wt of timings) {
      if (playedMs >= wt.start_ms) {
        charIndex = wt.char_start
      } else {
        break
      }
    }
    return Math.max(0, Math.min(text.length, charIndex))
  }
  const durationMs = meta?.durationMs ?? 0
  if (durationMs <= 0) return 0
  const words = [...text.matchAll(/\S+/g)]
  if (words.length === 0) return 0
  const idx = Math.min(words.length - 1, Math.max(0, Math.floor((playedMs / durationMs) * words.length)))
  return words[idx]?.index ?? 0
}

const SHORT_LANG_TO_BCP47: Readonly<Record<string, string>> = {
  en: 'en-US',
  pt: 'pt-BR',
  es: 'es-ES',
  fr: 'fr-FR',
  de: 'de-DE',
  it: 'it-IT',
  ja: 'ja-JP',
  ko: 'ko-KR',
  zh: 'zh-CN',
  ar: 'ar-SA',
  hi: 'hi-IN',
  ru: 'ru-RU',
  nl: 'nl-NL',
  pl: 'pl-PL',
  tr: 'tr-TR',
  sv: 'sv-SE',
  uk: 'uk-UA',
  vi: 'vi-VN',
  id: 'id-ID',
}

export function resolveVoiceSocketLanguage(responseLanguage?: string | null): string {
  const cleaned = (responseLanguage ?? '').replace(/[\r\n\t<>`{}]/g, '').trim()
  if (!cleaned || cleaned.toLowerCase() === 'auto') return 'auto'
  return cleaned
}

export function resolveBrowserRecognitionLocale(responseLanguage?: string | null): string {
  const cleaned = (responseLanguage ?? '').replace(/[\r\n\t<>`{}]/g, '').trim()
  if (cleaned && cleaned.toLowerCase() !== 'auto') {
    const lower = cleaned.toLowerCase()
    if (SHORT_LANG_TO_BCP47[lower]) return SHORT_LANG_TO_BCP47[lower]
    if (/^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})+$/.test(cleaned)) return cleaned
  }
  if (typeof navigator !== 'undefined' && typeof navigator.language === 'string' && navigator.language.trim()) {
    return navigator.language.trim()
  }
  return 'en-US'
}

export function useLiveVoice(options: UseLiveVoiceOptions): LiveVoiceController {
  const { active, conversationId, client, prefs, capabilities, assistantSpeech, assistantBusy, responseLanguage } = options
  const { locale: contextLocale } = useI18n()
  const uiLocale: UiLocale = options.uiLocale ?? contextLocale
  const resolvedSocketLanguage = resolveVoiceSocketLanguage(responseLanguage)
  const resolvedBrowserLocale = resolveBrowserRecognitionLocale(responseLanguage)
  const caps = capabilities ?? UNAVAILABLE_CAPABILITIES
  const browserSupported = useMemo(() => browserRecognitionSupported(), [])
  // Until the server says what can run, nothing is started: a guess would open the wrong engine.
  const sttEngine = capabilities ? resolveStt(prefs.stt, caps, browserSupported) : null
  const ttsEngine = resolveTts(prefs.tts, caps)
  const ttsChoice = ttsEngine === 'system' ? { modelId: '', voice: '' } : ttsSelection(prefs, caps, ttsEngine)
  const ttsModelId = ttsChoice.modelId
  const ttsVoice = ttsChoice.voice
  const activeTtsStyles =
    ttsEngine !== 'system' && Array.isArray(caps.tts[ttsEngine]?.styles)
      ? caps.tts[ttsEngine].styles!
      : []
  const effectiveTtsStyle =
    prefs.ttsStyle && activeTtsStyles.includes(prefs.ttsStyle) ? prefs.ttsStyle : null
  const sttModel = sttEngine && sttEngine !== 'browser' ? sttModelFor(prefs, caps, sttEngine) : null

  const [micState, setMicState] = useState<'connecting' | 'ready' | 'error'>('connecting')
  const [orchestrationMode, setOrchestrationMode] = useState<'server' | 'client'>('client')
  const [serverState, setServerStateRaw] = useState<LiveSessionServerState | null>(null)
  const [workingLabel, setWorkingLabel] = useState<string | null>(null)
  const [userSpeaking, setUserSpeaking] = useState(false)
  const [transcribing, setTranscribing] = useState(false)
  const [awaitingReply, setAwaitingReplyRaw] = useState(false)
  const [speaking, setSpeakingRaw] = useState(false)
  const [interrupted, setInterrupted] = useState(false)
  const [muted, setMutedState] = useState(false)
  const [userText, setUserText] = useState('')
  const [assistantText, setAssistantText] = useState('')
  const [assistantCharIndex, setAssistantCharIndex] = useState(0)
  const [issue, setIssue] = useState<LiveVoiceIssue | null>(null)
  const [turnMetrics, setTurnMetrics] = useState<LiveVoiceTurnMetrics | null>(null)

  const serverStateRef = useRef<LiveSessionServerState | null>(null)
  const awaitingReplyRef = useRef(false)
  const speakingRef = useRef(false)
  const activeTurnIdRef = useRef<string | null>(null)
  const speakerDeviceIdRef = useRef<string>(options.speakerDeviceId ?? 'default')

  const setServerState = useCallback((next: LiveSessionServerState | null) => {
    serverStateRef.current = next
    setServerStateRaw(next)
  }, [])
  const setAwaitingReply = useCallback((next: boolean) => {
    awaitingReplyRef.current = next
    setAwaitingReplyRaw(next)
  }, [])
  const setSpeaking = useCallback((next: boolean) => {
    speakingRef.current = next
    setSpeakingRaw(next)
  }, [])

  const socketRef = useRef<LiveVoiceSocketHandle | null>(null)
  const micRef = useRef<MicCapture | null>(null)
  const vadRef = useRef<EnergyVad | null>(null)
  const speechRef = useRef<SpeechOutput | null>(null)
  const playbackRef = useRef<AudioPlaybackWorklet | null>(null)
  const recognitionRef = useRef<BrowserRecognition | null>(null)
  const serverOrchestratedRef = useRef(false)
  const ttsMetaMapRef = useRef<Map<string, TtsMetaEntry>>(new Map())
  const lastProgressSentAtRef = useRef(0)
  const lastBinaryChunkAtRef = useRef(0)
  const epochRef = useRef(1)
  const spokenIdsRef = useRef<Set<string> | null>(null)
  const spokenTurnIdsRef = useRef<Set<string>>(new Set())
  const spokenMessageIdsRef = useRef<Set<string>>(new Set())
  const remSpokenTurnIdsRef = useRef<Set<string>>(new Set())
  const seededFromEmptyRef = useRef(false)
  const hasUserSpokenOrBusyRef = useRef(Boolean(assistantBusy))
  const recentSpokenRef = useRef<TimestampedTtsEntry[]>([])
  const lastAssistantAudioEndedAtRef = useRef(0)
  const manualInterruptRef = useRef(false)
  const vadCandidateSuppressRef = useRef(false)
  const pendingTtsCountRef = useRef(0)
  const hasSpokenInTurnRef = useRef(false)
  const [unsuppressSeq, setUnsuppressSeq] = useState(0)
  const eouTimerRef = useRef<number | null>(null)
  const interruptTimerRef = useRef<number | null>(null)
  const mutedRef = useRef(false)
  const pttHeldRef = useRef(false)
  const latestSocketConfigRef = useRef<LiveVoiceSocketConfig | null>(null)

  // Latest values for callbacks living inside long-lived audio handlers.
  const latest = useRef({ options, sttEngine, ttsEngine, prefs, uiLocale, resolvedBrowserLocale })
  useLayoutEffect(() => {
    latest.current = { options, sttEngine, ttsEngine, prefs, uiLocale, resolvedBrowserLocale }
  })

  const maybeResumeRecognition = useCallback(() => {
    if (
      !mutedRef.current &&
      !speakingRef.current &&
      !playbackRef.current?.playing &&
      !speechRef.current?.speaking
    ) {
      recognitionRef.current?.setPaused(false)
    }
  }, [])

  const pruneTtsMetaUpToEpoch = useCallback((maxEpoch: number) => {
    const map = ttsMetaMapRef.current
    for (const key of map.keys()) {
      const sep = key.indexOf(':')
      if (sep <= 0) {
        map.delete(key)
        continue
      }
      const keyEpoch = Number(key.slice(0, sep))
      if (!Number.isFinite(keyEpoch) || keyEpoch <= maxEpoch) {
        map.delete(key)
      }
    }
  }, [])

  const clearEouTimer = () => {
    if (eouTimerRef.current !== null) window.clearTimeout(eouTimerRef.current)
    eouTimerRef.current = null
  }

  const recordItemSeen = useCallback((item: AssistantSpeechItem, markRemainderDone = false) => {
    spokenIdsRef.current?.add(item.id)
    if (item.turnId) {
      spokenTurnIdsRef.current.add(item.turnId)
      if (markRemainderDone || item.id.startsWith('message-rem:') || item.id.startsWith('message:')) {
        remSpokenTurnIdsRef.current.add(item.turnId)
      }
    }
    const rawMsgId = item.messageId
      ?? (item.id.startsWith('message-rem:') ? item.id.slice('message-rem:'.length) : undefined)
      ?? (item.id.startsWith('message:') ? item.id.slice('message:'.length) : undefined)
    if (rawMsgId) {
      spokenMessageIdsRef.current.add(rawMsgId)
      if (markRemainderDone || item.id.startsWith('message-rem:') || item.id.startsWith('message:')) {
        spokenIdsRef.current?.add(`message:${rawMsgId}`)
        spokenIdsRef.current?.add(`message-rem:${rawMsgId}`)
      }
    }
  }, [])

  const releaseSuppress = useCallback(() => {
    if (vadCandidateSuppressRef.current) {
      vadCandidateSuppressRef.current = false
      setUnsuppressSeq((n) => n + 1)
    }
  }, [])

  const deliverTranscript = useCallback((raw: string) => {
    const text = raw.trim()
    setTranscribing(false)
    if (!text) {
      releaseSuppress()
      return
    }
    const nowMs = Date.now()
    const speechActive = Boolean(playbackRef.current?.playing || speechRef.current?.speaking || speakingRef.current)
    const assistantQuietMs = speechActive
      ? 0
      : lastAssistantAudioEndedAtRef.current > 0
        ? Math.max(0, nowMs - lastAssistantAudioEndedAtRef.current)
        : undefined
    if (speechActive && isEchoOfRecentTts(text, recentSpokenRef.current, { nowMs, assistantQuietMs })) {
      releaseSuppress()
      return
    }
    if (!speechActive && isEchoOfRecentTts(text, recentSpokenRef.current.slice(-2), 0.85, { nowMs, assistantQuietMs })) {
      releaseSuppress()
      return
    }
    hasUserSpokenOrBusyRef.current = true
    seededFromEmptyRef.current = false
    if (spokenIdsRef.current) {
      for (const item of latest.current.options.assistantSpeech) {
        recordItemSeen(item, true)
      }
    }
    setUserText(text)
    setAssistantText('')
    setAssistantCharIndex(0)
    setAwaitingReply(true)
    hasSpokenInTurnRef.current = false
    manualInterruptRef.current = false
    vadCandidateSuppressRef.current = false
    latest.current.options.onUtterance(text)
  }, [recordItemSeen, releaseSuppress, setAwaitingReply])

  const stopSpeechPlayback = useCallback((isManual: boolean) => {
    const speech = speechRef.current
    const playback = playbackRef.current
    speech?.stopThinking()
    const isServerActive =
      serverOrchestratedRef.current &&
      (speakingRef.current ||
        awaitingReplyRef.current ||
        serverStateRef.current === 'speaking' ||
        serverStateRef.current === 'thinking')
    const isPlayingAnything = Boolean(playback?.playing || speech?.speaking || isServerActive)
    if (!isPlayingAnything && pendingTtsCountRef.current === 0 && !isManual) return
    const position = playback?.playing
      ? playback.playbackPosition()
      : (speech?.playbackPosition() ?? null)
    playback?.clearWithFade({ silent: true })
    speech?.stop()
    if (isManual) {
      manualInterruptRef.current = true
      vadCandidateSuppressRef.current = false
      if (spokenIdsRef.current) {
        for (const item of latest.current.options.assistantSpeech) {
          recordItemSeen(item, true)
        }
      }
    } else {
      vadCandidateSuppressRef.current = true
    }
    pendingTtsCountRef.current = 0
    setSpeaking(false)
    setAwaitingReply(false)
    setWorkingLabel(null)
    if (!playbackRef.current?.playing && !speechRef.current?.speaking) {
      vadRef.current?.setDucking(false)
      maybeResumeRecognition()
    }
    if (position || serverOrchestratedRef.current) {
      socketRef.current?.sendBargeIn(
        epochRef.current,
        position?.chunkSeq ?? 0,
        position?.playedMs ?? 0,
      )
    }
    setInterrupted(true)
    if (interruptTimerRef.current !== null) window.clearTimeout(interruptTimerRef.current)
    interruptTimerRef.current = window.setTimeout(() => setInterrupted(false), INTERRUPTED_FLASH_MS)
  }, [maybeResumeRecognition, recordItemSeen, setAwaitingReply, setSpeaking])

  const interrupt = useCallback(() => {
    if (serverOrchestratedRef.current) {
      const srvState = serverStateRef.current
      const assistantActive = Boolean(
        speakingRef.current ||
          awaitingReplyRef.current ||
          srvState === 'speaking' ||
          srvState === 'thinking' ||
          playbackRef.current?.playing ||
          speechRef.current?.speaking,
      )
      if (!assistantActive) {
        return
      }
    } else if (
      !playbackRef.current?.playing &&
      !speechRef.current?.speaking &&
      pendingTtsCountRef.current === 0
    ) {
      return
    }
    stopSpeechPlayback(true)
  }, [stopSpeechPlayback])

  const handleVad = useCallback((event: VadEvent) => {
    const socket = socketRef.current
    const engine = latest.current.sttEngine
    const serverStt = engine !== null && engine !== 'browser'
    if (event.type === 'speech_start') {
      clearEouTimer()
      speechRef.current?.stopThinking()
      hasSpokenInTurnRef.current = false
      if (speechRef.current?.speaking) {
        if (!latest.current.prefs.bargeIn) return
        stopSpeechPlayback(false)
      }
      setUserSpeaking(true)
      setUserText('')
      setAssistantText('')
      setAssistantCharIndex(0)
      if (serverStt) for (const frame of event.preRoll) socket?.sendPcmFrame(frame.slice().buffer)
    } else if (event.type === 'speech_frame') {
      if (serverStt) socket?.sendPcmFrame(event.frame.slice().buffer)
    } else {
      setUserSpeaking(false)
      if (!serverStt) {
        releaseSuppress()
        return
      }
      const audioMs = (concatPcm(event.frames).length / LIVE_SAMPLE_RATE) * 1000
      // A cough or a click is not a sentence: drop it before paying for a transcription.
      if (audioMs < 350) {
        releaseSuppress()
        socket?.sendAudioReset()
        return
      }
      setTranscribing(true)
      socket?.sendSpeechEnd('', event.silenceMs, { sample_rate: LIVE_SAMPLE_RATE })
    }
  }, [releaseSuppress, stopSpeechPlayback])

  const handleServerEvent = useCallback((event: LiveVoiceServerEvent) => {
    const isStaleTurnOrEpoch = (turnId?: string | null, epoch?: number | null): boolean => {
      if (typeof epoch === 'number' && epoch < epochRef.current) {
        return true
      }
      if (turnId && activeTurnIdRef.current && turnId !== activeTurnIdRef.current) {
        if (typeof epoch === 'number' && epoch > epochRef.current) {
          return false
        }
        return true
      }
      return false
    }

    switch (event.type) {
      case 'session.ready':
        epochRef.current = event.audio_epoch
        break
      case 'config.updated':
        if (typeof event.audio_epoch === 'number') {
          epochRef.current = event.audio_epoch
        }
        if (event.orchestration === 'server') {
          serverOrchestratedRef.current = true
          setOrchestrationMode('server')
          if (event.state) {
            setServerState(event.state)
          }
        } else if (event.orchestration === 'client') {
          serverOrchestratedRef.current = false
          setOrchestrationMode('client')
          setServerState(null)
        }
        break
      case 'session.state': {
        if (typeof event.epoch === 'number' && event.epoch < epochRef.current) {
          break
        }
        const advancedEpoch = typeof event.epoch === 'number' && event.epoch > epochRef.current
        if (advancedEpoch) {
          epochRef.current = event.epoch
          pruneTtsMetaUpToEpoch(event.epoch - 1)
          playbackRef.current?.setDucked(false)
        }
        if (event.turn_id && (event.state === 'thinking' || event.state === 'speaking')) {
          if (!activeTurnIdRef.current || advancedEpoch) {
            activeTurnIdRef.current = event.turn_id
          }
        }
        setServerState(event.state)
        if (event.state === 'listening') {
          setUserSpeaking(false)
          setTranscribing(false)
          setAwaitingReply(false)
          setWorkingLabel(null)
          const playback = playbackRef.current
          let forcedPlaybackReset = false
          if (playback?.playing) {
            const binaryStale =
              lastBinaryChunkAtRef.current === 0 ||
              Date.now() - lastBinaryChunkAtRef.current >= PLAYBACK_STALE_BINARY_TIMEOUT_MS
            if (playback.isSuspended?.() || binaryStale) {
              playback.clearWithFade({ silent: true })
              forcedPlaybackReset = true
            }
          }
          if ((forcedPlaybackReset || !playbackRef.current?.playing) && !speechRef.current?.speaking) {
            setSpeaking(false)
            vadRef.current?.setDucking(false)
            maybeResumeRecognition()
          }
        } else if (event.state === 'user_speaking') {
          setUserSpeaking(true)
          setTranscribing(false)
          setWorkingLabel(null)
          setUserText('')
          setAssistantText('')
          setAssistantCharIndex(0)
        } else if (event.state === 'processing_stt') {
          setUserSpeaking(false)
          setTranscribing(true)
          setWorkingLabel(null)
        } else if (event.state === 'thinking') {
          setUserSpeaking(false)
          setTranscribing(false)
          setAwaitingReply(true)
        } else if (event.state === 'speaking') {
          const wasSpeaking = speakingRef.current
          setUserSpeaking(false)
          setTranscribing(false)
          setAwaitingReply(false)
          setWorkingLabel(null)
          setSpeaking(true)
          if (!wasSpeaking || advancedEpoch) {
            playbackRef.current?.setDucked(false)
          }
        } else if (event.state === 'interrupted') {
          setSpeaking(false)
          setAwaitingReply(false)
          setWorkingLabel(null)
          if (!playbackRef.current?.playing && !speechRef.current?.speaking) {
            vadRef.current?.setDucking(false)
            maybeResumeRecognition()
          }
          setInterrupted(true)
          if (interruptTimerRef.current !== null) window.clearTimeout(interruptTimerRef.current)
          interruptTimerRef.current = window.setTimeout(() => setInterrupted(false), INTERRUPTED_FLASH_MS)
        } else if (event.state === 'error') {
          setWorkingLabel(null)
        }
        break
      }
      case 'turn.started':
        if (typeof event.epoch === 'number' && event.epoch < epochRef.current) {
          break
        }
        if (typeof event.epoch === 'number' && event.epoch > epochRef.current) {
          epochRef.current = event.epoch
          pruneTtsMetaUpToEpoch(event.epoch - 1)
          playbackRef.current?.setDucked(false)
        }
        activeTurnIdRef.current = event.turn_id
        lastBinaryChunkAtRef.current = 0
        manualInterruptRef.current = false
        vadCandidateSuppressRef.current = false
        hasSpokenInTurnRef.current = false
        setAssistantText('')
        setAssistantCharIndex(0)
        setAwaitingReply(true)
        setWorkingLabel(null)
        break
      case 'turn.completed':
        if (isStaleTurnOrEpoch(event.turn_id, event.epoch)) {
          break
        }
        if (event.turn_id && activeTurnIdRef.current === event.turn_id) {
          activeTurnIdRef.current = null
        }
        setAwaitingReply(false)
        setWorkingLabel(null)
        break
      case 'turn.failed':
        if (isStaleTurnOrEpoch(event.turn_id, event.epoch)) {
          break
        }
        if (!event.turn_id || activeTurnIdRef.current === event.turn_id) {
          activeTurnIdRef.current = null
        }
        setAwaitingReply(false)
        setWorkingLabel(null)
        if (event.code === 'TURN_CANCELLED' || event.code === 'cancelled') {
          break
        }
        setIssue({ code: event.code ?? 'turn_failed', message: event.message })
        break
      case 'turn.metrics': {
        const evEpoch = event.epoch ?? event.audio_epoch
        if (isStaleTurnOrEpoch(event.turn_id, evEpoch)) {
          break
        }
        setTurnMetrics({ ...event })
        break
      }
      case 'assistant.status':
        if (isStaleTurnOrEpoch(event.turn_id, event.epoch)) {
          break
        }
        if (event.status === 'working' && event.label) {
          setWorkingLabel(event.label)
        } else {
          setWorkingLabel(null)
        }
        break
      case 'audio.duck': {
        if (event.epoch === undefined || event.epoch === epochRef.current) {
          const isDucked = event.ducked !== false
          playbackRef.current?.setDucked(isDucked)
        }
        break
      }
      case 'audio.clear':
        if (event.ignored_stale_epoch === true) {
          break
        }
        epochRef.current = event.new_epoch
        activeTurnIdRef.current = null
        pendingTtsCountRef.current = 0
        lastBinaryChunkAtRef.current = 0
        ttsMetaMapRef.current.clear()
        playbackRef.current?.clearWithFade({ silent: true })
        speechRef.current?.stop()
        setSpeaking(false)
        setWorkingLabel(null)
        setAssistantText('')
        setAssistantCharIndex(0)
        if (!playbackRef.current?.playing && !speechRef.current?.speaking) {
          vadRef.current?.setDucking(false)
          maybeResumeRecognition()
        }
        break
      case 'stt.processing':
        setTranscribing(true)
        break
      case 'stt.transcript': {
        const evEpoch = event.epoch ?? event.audio_epoch
        if (typeof evEpoch === 'number' && evEpoch > 0 && evEpoch < epochRef.current) {
          break
        }
        if (isStaleTurnOrEpoch(event.turn_id, evEpoch > 0 ? evEpoch : undefined)) {
          break
        }
        setIssue(null)
        if (serverOrchestratedRef.current && event.orchestrated === true) {
          const text = event.text.trim()
          setTranscribing(false)
          if (text) {
            hasUserSpokenOrBusyRef.current = true
            seededFromEmptyRef.current = false
            manualInterruptRef.current = false
            vadCandidateSuppressRef.current = false
            hasSpokenInTurnRef.current = false
            setUserText(text)
            setAssistantText('')
            setAssistantCharIndex(0)
            setAwaitingReply(true)
          }
          break
        }
        deliverTranscript(event.text)
        break
      }
      case 'stt.empty':
      case 'vad.echo_discarded':
        setTranscribing(false)
        setUserSpeaking(false)
        vadRef.current?.reset()
        playbackRef.current?.setDucked(false)
        releaseSuppress()
        break
      case 'stt.error':
        setTranscribing(false)
        setUserSpeaking(false)
        vadRef.current?.reset()
        playbackRef.current?.setDucked(false)
        releaseSuppress()
        setIssue({ code: event.code, message: event.message, hint: event.hint })
        break
      case 'vad.eou_wait': {
        setTranscribing(false)
        setUserText(event.partial_text)
        clearEouTimer()
        if (!serverOrchestratedRef.current) {
          const waitMs = Math.max(200, event.required_silence_ms - (event.silence_ms ?? 0))
          const hintText = event.partial_text || ''
          eouTimerRef.current = window.setTimeout(() => {
            if (vadRef.current?.speaking) return
            setTranscribing(true)
            socketRef.current?.sendSpeechEnd(hintText, event.required_silence_ms, { sample_rate: LIVE_SAMPLE_RATE })
          }, waitMs)
        }
        break
      }
      case 'tts.meta': {
        const evEpoch = event.epoch ?? event.audio_epoch ?? epochRef.current
        if (evEpoch < epochRef.current) break
        if (evEpoch > epochRef.current) {
          epochRef.current = evEpoch
          pruneTtsMetaUpToEpoch(evEpoch - 1)
          playbackRef.current?.setDucked(false)
        }
        const metaMap = ttsMetaMapRef.current
        const key = ttsMetaKey(evEpoch, event.chunk_seq)
        if (metaMap.has(key)) {
          metaMap.delete(key)
        }
        metaMap.set(key, {
          cleanText: event.clean_text,
          wordTimings: event.word_timings ?? [],
          durationMs: event.duration_ms,
        })
        while (metaMap.size > MAX_TTS_META_ENTRIES) {
          const oldestKey = metaMap.keys().next().value
          if (oldestKey === undefined) break
          metaMap.delete(oldestKey)
        }
        break
      }
      case 'tts.binary': {
        if (event.epoch < epochRef.current) {
          break
        }
        if (event.epoch > epochRef.current) {
          epochRef.current = event.epoch
          pruneTtsMetaUpToEpoch(event.epoch - 1)
          playbackRef.current?.setDucked(false)
        }
        lastBinaryChunkAtRef.current = Date.now()
        const meta = ttsMetaMapRef.current.get(ttsMetaKey(event.epoch, event.chunk_seq))
        playbackRef.current?.enqueuePcm16(event.pcm, event.sample_rate, event.chunk_seq, meta?.cleanText)
        break
      }
      case 'tts.system_speak': {
        const evEpoch = event.epoch ?? event.audio_epoch ?? epochRef.current
        if (evEpoch < epochRef.current) break
        if (evEpoch > epochRef.current) {
          epochRef.current = evEpoch
          pruneTtsMetaUpToEpoch(evEpoch - 1)
          playbackRef.current?.setDucked(false)
        }
        speechRef.current?.speakSystem(event.text, latest.current.resolvedBrowserLocale)
        break
      }
      case 'tts.chunk':
        epochRef.current = event.epoch ?? event.audio_epoch ?? epochRef.current
        if (pendingTtsCountRef.current > 0) {
          pendingTtsCountRef.current = Math.max(0, pendingTtsCountRef.current - 1)
        }
        if (manualInterruptRef.current || vadCandidateSuppressRef.current) {
          if (!playbackRef.current?.playing && !speechRef.current?.speaking && pendingTtsCountRef.current === 0) {
            vadRef.current?.setDucking(false)
            maybeResumeRecognition()
          }
          break
        }
        if (event.encoding && event.encoding !== 'pcm16' && event.audio_base64) {
          speechRef.current?.playEncoded(event.clean_text, event.audio_base64, event.chunk_seq)
        } else if (event.pcm_base64) {
          speechRef.current?.playPcm(event.clean_text, event.pcm_base64, event.sample_rate, event.chunk_seq)
        }
        if (!playbackRef.current?.playing && !speechRef.current?.speaking && pendingTtsCountRef.current === 0) {
          vadRef.current?.setDucking(false)
          maybeResumeRecognition()
        }
        break
      case 'tts.error':
        pendingTtsCountRef.current = Math.max(0, pendingTtsCountRef.current - 1)
        setIssue({ code: event.code, message: event.message, hint: event.hint })
        if (event.text && !manualInterruptRef.current && !vadCandidateSuppressRef.current) {
          speechRef.current?.speakSystem(event.text, latest.current.resolvedBrowserLocale)
        }
        if (!playbackRef.current?.playing && !speechRef.current?.speaking && pendingTtsCountRef.current === 0) {
          vadRef.current?.setDucking(false)
          maybeResumeRecognition()
        }
        break
      default:
        break
    }
  }, [deliverTranscript, maybeResumeRecognition, pruneTtsMetaUpToEpoch, releaseSuppress, setAwaitingReply, setServerState, setSpeaking])

  // Socket, speaker and microphone live exactly as long as the Live mode is open.
  useEffect(() => {
    if (!active || !conversationId) return
    let disposed = false
    spokenIdsRef.current = null
    spokenTurnIdsRef.current = new Set()
    spokenMessageIdsRef.current = new Set()
    remSpokenTurnIdsRef.current = new Set()
    seededFromEmptyRef.current = false
    hasUserSpokenOrBusyRef.current = Boolean(latest.current.options.assistantBusy)
    manualInterruptRef.current = false
    vadCandidateSuppressRef.current = false
    pendingTtsCountRef.current = 0
    hasSpokenInTurnRef.current = false
    serverOrchestratedRef.current = false
    const ttsMetaMap = ttsMetaMapRef.current
    ttsMetaMap.clear()
    lastProgressSentAtRef.current = 0
    lastBinaryChunkAtRef.current = 0

    const resolvedBaseUrl = (() => {
      if (typeof client.resolveUrl === 'function') {
        const resolved = client.resolveUrl(`/v1/conversations/${encodeURIComponent(conversationId)}/live`)
        if (/^https?:\/\//i.test(resolved)) {
          return resolved.replace(/\/v1\/conversations\/[^/]+\/live$/, '')
        }
      }
      return undefined
    })()

    let reconnectAttempts = 0
    let reconnectTimer: number | null = null
    let isReconnectAttempt = false

    const clearReconnectTimer = () => {
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer)
        reconnectTimer = null
      }
    }

    const openSocket = () => {
      if (disposed) return
      const nextSocket = connectLiveVoiceSession(conversationId, (event) => handleServerEvent(event), {
        baseUrl: resolvedBaseUrl,
        csrfToken: client.socketCsrfToken(),
        onStatus: (status) => {
          if (disposed) return
          if (status === 'open') {
            reconnectAttempts = 0
            setIssue((prev) => (prev?.code === 'connection_lost' ? null : prev))
            return
          }
          if (status === 'unauthorized') {
            clearReconnectTimer()
            setIssue({
              code: 'unauthorized',
              message: translate(latest.current.uiLocale, 'pulse.liveVoice.issues.unauthorized'),
            })
          }
          if (status === 'closed' || status === 'unauthorized') {
            pendingTtsCountRef.current = 0
            if (!playbackRef.current?.playing && !speechRef.current?.speaking) {
              vadRef.current?.setDucking(false)
              maybeResumeRecognition()
            }
          }
          if (status === 'closed' && !disposed) {
            if (reconnectAttempts < MAX_WS_RECONNECT_ATTEMPTS) {
              const delayMs = WS_RECONNECT_BACKOFF_MS[reconnectAttempts] ?? WS_RECONNECT_BACKOFF_MS[WS_RECONNECT_BACKOFF_MS.length - 1]
              reconnectAttempts += 1
              isReconnectAttempt = true
              if (serverOrchestratedRef.current) {
                setServerState('connecting')
              }
              clearReconnectTimer()
              reconnectTimer = window.setTimeout(() => {
                reconnectTimer = null
                if (!disposed) {
                  openSocket()
                }
              }, delayMs)
            } else {
              if (serverOrchestratedRef.current) {
                setServerState('error')
              }
              setIssue({
                code: 'connection_lost',
                message: connectionLostMessage(latest.current.uiLocale),
              })
            }
          }
        },
      })
      socketRef.current = nextSocket
      if (isReconnectAttempt && latestSocketConfigRef.current) {
        nextSocket?.sendConfig(latestSocketConfigRef.current)
      }
    }

    openSocket()

    const playback = new AudioPlaybackWorklet({
      onStart: (chunkSeq, text) => {
        hasSpokenInTurnRef.current = true
        speechRef.current?.stopThinking()
        setSpeaking(true)
        setAwaitingReply(false)
        setWorkingLabel(null)
        const meta = ttsMetaMapRef.current.get(ttsMetaKey(epochRef.current, chunkSeq))
        const caption = text ?? meta?.cleanText ?? ''
        if (caption) {
          setAssistantText(caption)
          setAssistantCharIndex(0)
          recentSpokenRef.current = [...recentSpokenRef.current.slice(-7), { text: caption, timestampMs: Date.now() }]
        }
        vadRef.current?.setDucking(true)
        recognitionRef.current?.setPaused(true)
      },
      onProgress: (chunkSeq, playedMs, text) => {
        const now = Date.now()
        if (now - lastProgressSentAtRef.current >= PLAYBACK_PROGRESS_THROTTLE_MS) {
          lastProgressSentAtRef.current = now
          socketRef.current?.sendPlaybackProgress(chunkSeq, playedMs)
        }
        const meta = ttsMetaMapRef.current.get(ttsMetaKey(epochRef.current, chunkSeq))
        const caption = text ?? meta?.cleanText ?? ''
        if (caption) {
          setAssistantCharIndex(resolveCharIndexForPlayback(caption, playedMs, meta))
        }
      },
      onIdle: () => {
        lastAssistantAudioEndedAtRef.current = Date.now()
        pruneTtsMetaUpToEpoch(epochRef.current - 1)
        if (!playbackRef.current?.playing && !speechRef.current?.speaking) {
          setSpeaking(false)
          if (serverOrchestratedRef.current) {
            socketRef.current?.sendPlaybackIdle?.(epochRef.current)
          }
        }
        window.setTimeout(() => {
          if (!playbackRef.current?.playing && !speechRef.current?.speaking && pendingTtsCountRef.current === 0) {
            vadRef.current?.setDucking(false)
            maybeResumeRecognition()
          }
        }, 250)
      },
    })
    playbackRef.current = playback
    void playback.prewarm(speakerDeviceIdRef.current)

    const speech = new SpeechOutput({
      onStart: (text) => {
        hasSpokenInTurnRef.current = true
        speechRef.current?.stopThinking()
        setSpeaking(true)
        setAwaitingReply(false)
        setAssistantText(text)
        setAssistantCharIndex(0)
        vadRef.current?.setDucking(true)
        recognitionRef.current?.setPaused(true)
        recentSpokenRef.current = [...recentSpokenRef.current.slice(-7), { text, timestampMs: Date.now() }]
      },
      onProgress: (_text, charIndex) => setAssistantCharIndex(charIndex),
      onIdle: () => {
        lastAssistantAudioEndedAtRef.current = Date.now()
        if (!speechRef.current?.speaking && !playbackRef.current?.playing) {
          setSpeaking(false)
          pruneTtsMetaUpToEpoch(epochRef.current - 1)
          if (serverOrchestratedRef.current) {
            socketRef.current?.sendPlaybackIdle?.(epochRef.current)
          }
        }
        // The room still rings for a moment after the last word; keep ducking if more TTS chunks are still in flight.
        window.setTimeout(() => {
          if (!playbackRef.current?.playing && !speechRef.current?.speaking && pendingTtsCountRef.current === 0) {
            vadRef.current?.setDucking(false)
            maybeResumeRecognition()
          }
        }, 250)
      },
    }, { voiceUri: prefs.systemVoiceUri, rate: prefs.rate, pitch: prefs.pitch })
    speechRef.current = speech
    if (speakerDeviceIdRef.current && speakerDeviceIdRef.current !== 'default') {
      void speech.setSinkId(speakerDeviceIdRef.current)
    }

    const vad = new EnergyVad({ sensitivity: prefs.sensitivity, endSilenceMs: prefs.endSilenceMs })
    vadRef.current = vad
    // Browser-STT path: re-arm the VAD when Orin starts talking, so speech (or noise) that began
    // before never hides the user's next speech_start (the barge-in trigger).
    let browserAssistantWasActive = false

    void MicCapture.open({
      deviceId: prefs.micDeviceId,
      locale: latest.current.uiLocale,
      onFrame: (frame, rms) => {
        if (mutedRef.current) return
        if (latest.current.options.pushToTalk && !pttHeldRef.current) return
        if (serverOrchestratedRef.current) {
          const engine = latest.current.sttEngine
          const serverStt = engine !== null && engine !== 'browser'
          if (serverStt) {
            const assistantActive = Boolean(playbackRef.current?.playing || speechRef.current?.speaking)
            if (assistantActive && !latest.current.prefs.bargeIn) return
            socketRef.current?.sendPcmFrame(frame.slice().buffer)
          } else {
            const srvState = serverStateRef.current
            const assistantActive = Boolean(
              speakingRef.current ||
                playbackRef.current?.playing ||
                speechRef.current?.speaking ||
                srvState === 'speaking' ||
                srvState === 'thinking',
            )
            if (assistantActive && !browserAssistantWasActive && vad.speaking) {
              vad.reset()
              socketRef.current?.sendClientVad?.(false)
            }
            browserAssistantWasActive = assistantActive
            // Always run the VAD here: the server needs speech start/end (client_vad) so it never
            // resumes a cut answer while the person is still talking.
            for (const vadEvent of vad.process(frame, rms)) {
              if (vadEvent.type === 'speech_start') {
                socketRef.current?.sendClientVad?.(true)
                if (assistantActive && latest.current.prefs.bargeIn) {
                  stopSpeechPlayback(false)
                  maybeResumeRecognition()
                }
              } else if (vadEvent.type === 'speech_end') {
                socketRef.current?.sendClientVad?.(false)
              }
            }
          }
          return
        }
        for (const event of vad.process(frame, rms)) handleVad(event)
      },
    })
      .then((mic) => {
        if (disposed) {
          mic.close()
          return
        }
        micRef.current = mic
        setMicState('ready')
      })
      .catch((error: unknown) => {
        if (disposed) return
        setMicState('error')
        setIssue({
          code: error instanceof MicAccessError ? `mic_${error.state}` : 'mic_error',
          message:
            error instanceof Error
              ? error.message
              : translate(latest.current.uiLocale, 'pulse.liveVoice.issues.micOpenFailed'),
        })
      })

    return () => {
      disposed = true
      clearReconnectTimer()
      clearEouTimer()
      if (interruptTimerRef.current !== null) window.clearTimeout(interruptTimerRef.current)
      micRef.current?.close()
      micRef.current = null
      recognitionRef.current?.stop()
      recognitionRef.current = null
      playback.dispose()
      playbackRef.current = null
      speech.dispose()
      speechRef.current = null
      socketRef.current?.close()
      socketRef.current = null
      vadRef.current = null
      activeTurnIdRef.current = null
      serverOrchestratedRef.current = false
      lastBinaryChunkAtRef.current = 0
      ttsMetaMap.clear()
      setOrchestrationMode('client')
      setServerState(null)
      setWorkingLabel(null)
      setSpeaking(false)
      setUserSpeaking(false)
      setTranscribing(false)
      setAwaitingReply(false)
      setMicState('connecting')
      setIssue(null)
      setTurnMetrics(null)
      setUserText('')
      setAssistantText('')
      setAssistantCharIndex(0)
    }
    // The audio graph is rebuilt only for a new conversation or microphone.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, conversationId, prefs.micDeviceId, client, handleServerEvent, handleVad])

  const customPronunciationsKey = useMemo(
    () => JSON.stringify(prefs.customPronunciations),
    [prefs.customPronunciations],
  )

  const setSpeakerDeviceId = useCallback(async (deviceId: string) => {
    const normalized = deviceId || 'default'
    speakerDeviceIdRef.current = normalized
    await Promise.all([
      playbackRef.current?.setSinkId(normalized),
      speechRef.current?.setSinkId(normalized),
    ])
  }, [])

  useEffect(() => {
    if (options.speakerDeviceId === undefined) return
    void setSpeakerDeviceId(options.speakerDeviceId)
  }, [options.speakerDeviceId, setSpeakerDeviceId])

  // Tuning changes apply live, without reopening the microphone.
  useEffect(() => {
    vadRef.current?.setSensitivity(prefs.sensitivity)
    vadRef.current?.setEndSilenceMs(prefs.endSilenceMs)
    speechRef.current?.setSystemVoice({ voiceUri: prefs.systemVoiceUri, rate: prefs.rate, pitch: prefs.pitch })
  }, [prefs.sensitivity, prefs.endSilenceMs, prefs.systemVoiceUri, prefs.rate, prefs.pitch])

  // Tell the server which engines, models, voice, style and orchestration mode to use (live, without reconnecting).
  useEffect(() => {
    if (!active) return
    const socket = socketRef.current
    if (!socket) return
    const serverStt = sttEngine && sttEngine !== 'browser' ? sttEngine : null
    const nextConfig: LiveVoiceSocketConfig = {
      orchestration: 'server',
      binary_tts: true,
      ...(serverStt ? { stt_provider: serverStt, ...(sttModel ? { stt_model: sttModel } : {}) } : {}),
      tts_provider: ttsEngine === 'system' ? 'system' : ttsEngine,
      ...(ttsEngine !== 'system' ? { tts_model: ttsModelId, voice_id: ttsVoice } : {}),
      speed: prefs.rate,
      language: resolvedSocketLanguage,
      tts_style: effectiveTtsStyle,
      tts_pace: prefs.ttsPace,
      expressive_tags: prefs.expressiveTagsEnabled,
      normalization_profile: prefs.normalizationEnabled ? null : 'off',
      custom_pronunciations: latest.current.prefs.customPronunciations,
      sensitivity: prefs.sensitivity,
      end_silence_ms: prefs.endSilenceMs,
      barge_in: prefs.bargeIn,
    }
    latestSocketConfigRef.current = nextConfig
    socket.sendConfig(nextConfig)
  }, [
    active,
    conversationId,
    sttEngine,
    sttModel,
    ttsEngine,
    ttsModelId,
    ttsVoice,
    prefs.rate,
    effectiveTtsStyle,
    prefs.ttsPace,
    prefs.expressiveTagsEnabled,
    prefs.normalizationEnabled,
    prefs.sensitivity,
    prefs.endSilenceMs,
    prefs.bargeIn,
    customPronunciationsKey,
    resolvedSocketLanguage,
  ])

  // Browser recognition runs alongside the microphone (which still drives the meter and barge-in).
  useEffect(() => {
    if (!active || sttEngine !== 'browser') return
    const recognition = new BrowserRecognition(
      {
        onInterim: (text) => {
          setUserText(text)
          setUserSpeaking(true)
        },
        onFinal: (text) => {
          setUserSpeaking(false)
          if (serverOrchestratedRef.current) {
            const cleaned = text.trim()
            if (!cleaned) return
            hasUserSpokenOrBusyRef.current = true
            seededFromEmptyRef.current = false
            manualInterruptRef.current = false
            vadCandidateSuppressRef.current = false
            hasSpokenInTurnRef.current = false
            setUserText(cleaned)
            setAssistantText('')
            setAssistantCharIndex(0)
            setAwaitingReply(true)
            socketRef.current?.sendUserUtterance?.(cleaned)
            return
          }
          deliverTranscript(text)
        },
        onError: (code, message) => setIssue({ code: `browser_${code}`, message }),
      },
      resolvedBrowserLocale,
      uiLocale,
    )
    recognitionRef.current = recognition
    recognition.start()
    return () => {
      recognition.stop()
      if (recognitionRef.current === recognition) recognitionRef.current = null
    }
  }, [active, sttEngine, deliverTranscript, resolvedBrowserLocale, uiLocale, setAwaitingReply])

  // Capabilities arrive after the socket opens, so "nothing can hear you" is only claimed once they did.
  const missingStt: LiveVoiceIssue | null = micState === 'ready' && capabilities !== null && sttEngine === null
    ? {
        code: 'no_stt',
        message: translate(uiLocale, 'pulse.liveVoice.issues.noStt'),
      }
    : null

  // "Thinking" ends when the turn that answered ends, even if it chose not to speak.
  const wasBusyRef = useRef(assistantBusy)

  // Speak whatever the assistant adds after the Live mode opened (legacy client-orchestrated mode only).
  useEffect(() => {
    if (!active || serverOrchestratedRef.current || orchestrationMode === 'server') return
    if (!wasBusyRef.current && assistantBusy) {
      hasUserSpokenOrBusyRef.current = true
      seededFromEmptyRef.current = false
      manualInterruptRef.current = false
      vadCandidateSuppressRef.current = false
      hasSpokenInTurnRef.current = false
    } else if (assistantBusy) {
      hasUserSpokenOrBusyRef.current = true
      seededFromEmptyRef.current = false
    }
    if (spokenIdsRef.current === null) {
      spokenIdsRef.current = new Set()
      for (const item of assistantSpeech) {
        recordItemSeen(item, true)
      }
      seededFromEmptyRef.current = assistantSpeech.length === 0 && !assistantBusy && !hasUserSpokenOrBusyRef.current
      return
    }
    if (seededFromEmptyRef.current && assistantSpeech.length > 0 && !assistantBusy && !hasUserSpokenOrBusyRef.current) {
      for (const item of assistantSpeech) {
        recordItemSeen(item, true)
      }
      seededFromEmptyRef.current = false
      return
    }
    const spoken = spokenIdsRef.current
    for (const item of assistantSpeech) {
      if (spoken.has(item.id)) continue
      // Skip full-message fallback if we already spoke `speak:` chunks for this turn before an SSE resync/eviction.
      if (
        item.id.startsWith('message:') &&
        ((item.turnId && spokenTurnIdsRef.current.has(item.turnId)) ||
          (item.messageId && spokenMessageIdsRef.current.has(item.messageId)))
      ) {
        recordItemSeen(item, true)
        continue
      }
      // Skip late `speak:` chunks if `message-rem:` was already spoken for this turn.
      if (item.id.startsWith('speak:') && item.turnId && remSpokenTurnIdsRef.current.has(item.turnId)) {
        recordItemSeen(item, true)
        continue
      }
      if (mutedRef.current || manualInterruptRef.current) {
        recordItemSeen(item, true)
        continue
      }
      // If a false-alarm VAD barge-in candidate is currently active (user speaking / transcribing), hold off on marking
      // the item spoken until the VAD segment resolves; if no barge-in is in flight, clear stale candidate suppression.
      if (vadCandidateSuppressRef.current) {
        if (vadRef.current?.speaking || userSpeaking || transcribing) continue
        vadCandidateSuppressRef.current = false
      }
      const cleanToSpeak = textForSpeech(item.text)
      if (!cleanToSpeak) {
        recordItemSeen(item, false)
        continue
      }
      recordItemSeen(item, false)
      if (latest.current.ttsEngine !== 'system' && socketRef.current?.isOpen()) {
        const sent = socketRef.current.sendSpeakText(item.text, latest.current.options.voiceInstructions)
        if (sent === false) {
          if (!speechRef.current?.speaking && pendingTtsCountRef.current === 0) {
            vadRef.current?.setDucking(false)
            maybeResumeRecognition()
          }
        } else {
          setAwaitingReply(true)
          pendingTtsCountRef.current += 1
          vadRef.current?.setDucking(true)
        }
      } else {
        speechRef.current?.speakSystem(item.text, latest.current.resolvedBrowserLocale)
      }
    }
  }, [active, assistantBusy, assistantSpeech, orchestrationMode, maybeResumeRecognition, recordItemSeen, unsuppressSeq, userSpeaking, transcribing, setAwaitingReply])

  useEffect(() => {
    const justFinishedBusy = wasBusyRef.current && !assistantBusy
    if (!wasBusyRef.current && assistantBusy) {
      hasUserSpokenOrBusyRef.current = true
      seededFromEmptyRef.current = false
      manualInterruptRef.current = false
      vadCandidateSuppressRef.current = false
      hasSpokenInTurnRef.current = false
    }
    if (justFinishedBusy) {
      setAwaitingReply(false)
      hasSpokenInTurnRef.current = false
    }
    wasBusyRef.current = assistantBusy

    const effectiveAwaitingReply = awaitingReply && !justFinishedBusy
    const serverThinking =
      orchestrationMode === 'server' &&
      (serverState === 'thinking' || serverState === 'processing_stt')
    const shouldPlayThinkingCue =
      active &&
      !muted &&
      !speaking &&
      !playbackRef.current?.playing &&
      !speechRef.current?.speaking &&
      !userSpeaking &&
      !interrupted &&
      !manualInterruptRef.current &&
      (serverThinking || transcribing || effectiveAwaitingReply || assistantBusy)

    if (!shouldPlayThinkingCue) {
      speechRef.current?.stopThinking()
      return
    }
    if (!hasSpokenInTurnRef.current) {
      speechRef.current?.startThinking()
      return
    }
    if (pendingTtsCountRef.current > 0) {
      speechRef.current?.stopThinking()
      return
    }
    const timer = window.setTimeout(() => {
      if (pendingTtsCountRef.current === 0 && !playbackRef.current?.playing && !speechRef.current?.speaking) {
        speechRef.current?.startThinking()
      }
    }, 1000)
    return () => window.clearTimeout(timer)
  }, [
    active,
    muted,
    speaking,
    userSpeaking,
    interrupted,
    transcribing,
    awaitingReply,
    assistantBusy,
    assistantSpeech,
    orchestrationMode,
    serverState,
    unsuppressSeq,
    setAwaitingReply,
  ])

  // A transcription that never answers (server restarted, socket dropped) must not freeze the stage.
  useEffect(() => {
    if (!transcribing) return
    const timer = window.setTimeout(() => {
      setTranscribing(false)
      releaseSuppress()
    }, TRANSCRIBE_TIMEOUT_MS)
    return () => window.clearTimeout(timer)
  }, [transcribing, releaseSuppress])
  useEffect(() => {
    if (!awaitingReply) return
    const timer = window.setTimeout(() => setAwaitingReply(false), AWAIT_REPLY_TIMEOUT_MS)
    return () => window.clearTimeout(timer)
  }, [awaitingReply, setAwaitingReply])

  const setMuted = useCallback((next: boolean) => {
    mutedRef.current = next
    setMutedState(next)
    if (next) {
      speechRef.current?.stopThinking()
      vadRef.current?.reset()
      socketRef.current?.sendAudioReset()
      setUserSpeaking(false)
      recognitionRef.current?.setPaused(true)
    } else {
      maybeResumeRecognition()
    }
  }, [maybeResumeRecognition])

  const setPushToTalkHeld = useCallback((held: boolean) => {
    pttHeldRef.current = held
    if (!held) {
      const engine = latest.current.sttEngine
      const serverStt = engine !== null && engine !== 'browser'
      if (serverOrchestratedRef.current && serverStt) {
        socketRef.current?.sendSpeechEnd('', 0, { sample_rate: LIVE_SAMPLE_RATE })
        return
      }
      const event = vadRef.current?.flush()
      if (event) handleVad(event)
    }
  }, [handleVad])

  const effectiveWorkingLabel = workingLabel || options.workingStatusText?.trim() || null

  let phase: LiveVoicePhase
  if (micState === 'connecting') phase = 'connecting'
  else if (micState === 'error') phase = 'error'
  else if (muted) phase = 'muted'
  else if (interrupted || serverState === 'interrupted') phase = 'interrupted'
  else if (orchestrationMode === 'server' && serverState !== null) {
    if (serverState === 'error') phase = 'error'
    else if (serverState === 'speaking' || speaking) phase = 'speaking'
    else if (serverState === 'user_speaking') phase = 'hearing'
    else if (serverState === 'processing_stt') phase = 'transcribing'
    else if (serverState === 'thinking') phase = effectiveWorkingLabel ? 'working' : 'thinking'
    else if (serverState === 'connecting') phase = 'connecting'
    else if (assistantBusy) phase = effectiveWorkingLabel ? 'working' : 'thinking'
    else phase = 'listening'
  } else if (speaking) phase = 'speaking'
  else if (userSpeaking) phase = 'hearing'
  else if (transcribing) phase = 'transcribing'
  else if (awaitingReply || assistantBusy) {
    phase = effectiveWorkingLabel || (assistantBusy && !awaitingReply) ? 'working' : 'thinking'
  } else phase = 'listening'

  return {
    phase,
    sttEngine,
    ttsEngine,
    ttsModelId,
    ttsVoice,
    ttsStyle: effectiveTtsStyle,
    ttsPace: prefs.ttsPace,
    orchestrationMode,
    workingLabel: effectiveWorkingLabel,
    userText,
    assistantText,
    assistantCharIndex,
    issue: issue ?? missingStt,
    turnMetrics,
    muted,
    setMuted,
    setSpeakerDeviceId,
    interrupt,
    setPushToTalkHeld,
    micLevel: () => (mutedRef.current ? 0 : micRef.current?.level ?? 0),
    outputLevel: () => Math.max(playbackRef.current?.outputLevel() ?? 0, speechRef.current?.level ?? 0),
    thinkingAudio: () => Boolean(speechRef.current?.thinking),
    dismissIssue: () => setIssue(null),
  }
}
