import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { ApiClient } from '../../../api/client'
import {
  connectLiveVoiceSession,
  type LiveSessionServerState,
  type LiveVoiceServerEvent,
  type LiveVoiceSocketHandle,
  type WordTiming,
} from '../../../api/conversations'
import { UNAVAILABLE_CAPABILITIES, type LiveVoiceCapabilities } from '../../../api/liveVoice'
import { translate, useI18n, type UiLocale } from '../../../i18n'
import type { LiveVoicePhase } from '../activityTypes'
import { BrowserRecognition, browserRecognitionSupported } from './browserRecognition'
import { isEchoOfRecentTts } from './echo'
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
  muted: boolean
  setMuted: (muted: boolean) => void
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
const MAX_TTS_META_ENTRIES = 64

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

  const serverStateRef = useRef<LiveSessionServerState | null>(null)
  const awaitingReplyRef = useRef(false)
  const speakingRef = useRef(false)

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
  const ttsMetaMapRef = useRef<Map<number, TtsMetaEntry>>(new Map())
  const lastProgressSentAtRef = useRef(0)
  const epochRef = useRef(1)
  const spokenIdsRef = useRef<Set<string> | null>(null)
  const spokenTurnIdsRef = useRef<Set<string>>(new Set())
  const spokenMessageIdsRef = useRef<Set<string>>(new Set())
  const remSpokenTurnIdsRef = useRef<Set<string>>(new Set())
  const seededFromEmptyRef = useRef(false)
  const hasUserSpokenOrBusyRef = useRef(Boolean(assistantBusy))
  const recentSpokenRef = useRef<string[]>([])
  const manualInterruptRef = useRef(false)
  const vadCandidateSuppressRef = useRef(false)
  const pendingTtsCountRef = useRef(0)
  const hasSpokenInTurnRef = useRef(false)
  const [unsuppressSeq, setUnsuppressSeq] = useState(0)
  const eouTimerRef = useRef<number | null>(null)
  const interruptTimerRef = useRef<number | null>(null)
  const mutedRef = useRef(false)
  const pttHeldRef = useRef(false)

  // Latest values for callbacks living inside long-lived audio handlers.
  const latest = useRef({ options, sttEngine, ttsEngine, prefs, uiLocale, resolvedBrowserLocale })
  useLayoutEffect(() => {
    latest.current = { options, sttEngine, ttsEngine, prefs, uiLocale, resolvedBrowserLocale }
  })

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
    const speechActive = speechRef.current?.speaking ?? false
    if (speechActive && isEchoOfRecentTts(text, recentSpokenRef.current)) {
      releaseSuppress()
      return
    }
    if (!speechActive && isEchoOfRecentTts(text, recentSpokenRef.current.slice(-2), 0.85)) {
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
    playback?.clearWithFade()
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
    if (!playbackRef.current?.playing && !speechRef.current?.speaking) {
      vadRef.current?.setDucking(false)
      if (!mutedRef.current) {
        recognitionRef.current?.setPaused(false)
      }
    }
    if (position || serverOrchestratedRef.current) {
      socketRef.current?.sendBargeIn(
        epochRef.current,
        position?.chunkSeq ?? 0,
        position?.playedMs ?? 0,
      )
    }
    setSpeaking(false)
    setAwaitingReply(false)
    setWorkingLabel(null)
    setInterrupted(true)
    if (interruptTimerRef.current !== null) window.clearTimeout(interruptTimerRef.current)
    interruptTimerRef.current = window.setTimeout(() => setInterrupted(false), INTERRUPTED_FLASH_MS)
  }, [recordItemSeen, setAwaitingReply, setSpeaking])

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
      case 'session.state':
        if (typeof event.epoch === 'number' && event.epoch >= epochRef.current) {
          epochRef.current = event.epoch
        }
        setServerState(event.state)
        if (event.state === 'listening') {
          setUserSpeaking(false)
          setTranscribing(false)
          setAwaitingReply(false)
          setWorkingLabel(null)
          if (!playbackRef.current?.playing && !speechRef.current?.speaking) {
            setSpeaking(false)
            vadRef.current?.setDucking(false)
            if (!mutedRef.current) {
              recognitionRef.current?.setPaused(false)
            }
          }
        } else if (event.state === 'user_speaking') {
          setUserSpeaking(true)
          setTranscribing(false)
          setWorkingLabel(null)
        } else if (event.state === 'processing_stt') {
          setUserSpeaking(false)
          setTranscribing(true)
          setWorkingLabel(null)
        } else if (event.state === 'thinking') {
          setUserSpeaking(false)
          setTranscribing(false)
          setAwaitingReply(true)
        } else if (event.state === 'speaking') {
          setUserSpeaking(false)
          setTranscribing(false)
          setAwaitingReply(false)
          setWorkingLabel(null)
          setSpeaking(true)
          playbackRef.current?.setDucked(false)
        } else if (event.state === 'interrupted') {
          setSpeaking(false)
          setAwaitingReply(false)
          setWorkingLabel(null)
          if (!playbackRef.current?.playing && !speechRef.current?.speaking) {
            vadRef.current?.setDucking(false)
            if (!mutedRef.current) {
              recognitionRef.current?.setPaused(false)
            }
          }
          setInterrupted(true)
          if (interruptTimerRef.current !== null) window.clearTimeout(interruptTimerRef.current)
          interruptTimerRef.current = window.setTimeout(() => setInterrupted(false), INTERRUPTED_FLASH_MS)
        } else if (event.state === 'error') {
          setWorkingLabel(null)
        }
        break
      case 'turn.started':
        if (typeof event.epoch === 'number' && event.epoch >= epochRef.current) {
          epochRef.current = event.epoch
        }
        manualInterruptRef.current = false
        vadCandidateSuppressRef.current = false
        hasSpokenInTurnRef.current = false
        setAwaitingReply(true)
        setWorkingLabel(null)
        break
      case 'turn.completed':
        setAwaitingReply(false)
        setWorkingLabel(null)
        break
      case 'turn.failed':
        setAwaitingReply(false)
        setWorkingLabel(null)
        if (event.code === 'TURN_CANCELLED' || event.code === 'cancelled') {
          break
        }
        setIssue({ code: event.code ?? 'turn_failed', message: event.message })
        break
      case 'assistant.status':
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
        pendingTtsCountRef.current = 0
        ttsMetaMapRef.current.clear()
        playbackRef.current?.clearWithFade()
        if (serverOrchestratedRef.current) {
          speechRef.current?.stop()
          setSpeaking(false)
          setWorkingLabel(null)
        }
        if (!playbackRef.current?.playing && !speechRef.current?.speaking) {
          vadRef.current?.setDucking(false)
          if (!mutedRef.current) {
            recognitionRef.current?.setPaused(false)
          }
        }
        break
      case 'stt.processing':
        setTranscribing(true)
        break
      case 'stt.transcript':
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
            setAwaitingReply(true)
          }
          break
        }
        deliverTranscript(event.text)
        break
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
        }
        const metaMap = ttsMetaMapRef.current
        if (metaMap.has(event.chunk_seq)) {
          metaMap.delete(event.chunk_seq)
        }
        metaMap.set(event.chunk_seq, {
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
        if (event.epoch !== epochRef.current) {
          break
        }
        const meta = ttsMetaMapRef.current.get(event.chunk_seq)
        playbackRef.current?.setDucked(false)
        playbackRef.current?.enqueuePcm16(event.pcm, event.sample_rate, event.chunk_seq, meta?.cleanText)
        break
      }
      case 'tts.system_speak': {
        const evEpoch = event.epoch ?? event.audio_epoch ?? epochRef.current
        if (evEpoch !== epochRef.current) break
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
            recognitionRef.current?.setPaused(false)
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
          recognitionRef.current?.setPaused(false)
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
          recognitionRef.current?.setPaused(false)
        }
        break
      default:
        break
    }
  }, [deliverTranscript, releaseSuppress, setAwaitingReply, setServerState, setSpeaking])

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

    const resolvedBaseUrl = (() => {
      if (typeof client.resolveUrl === 'function') {
        const resolved = client.resolveUrl(`/v1/conversations/${encodeURIComponent(conversationId)}/live`)
        if (/^https?:\/\//i.test(resolved)) {
          return resolved.replace(/\/v1\/conversations\/[^/]+\/live$/, '')
        }
      }
      return undefined
    })()

    const socket = connectLiveVoiceSession(conversationId, (event) => handleServerEvent(event), {
      baseUrl: resolvedBaseUrl,
      csrfToken: client.socketCsrfToken(),
      onStatus: (status) => {
        if (status === 'unauthorized') {
          setIssue({
            code: 'unauthorized',
            message: translate(latest.current.uiLocale, 'pulse.liveVoice.issues.unauthorized'),
          })
        }
        if (status === 'closed' || status === 'unauthorized') {
          pendingTtsCountRef.current = 0
          if (!playbackRef.current?.playing && !speechRef.current?.speaking) {
            vadRef.current?.setDucking(false)
            recognitionRef.current?.setPaused(false)
          }
        }
      },
    })
    socketRef.current = socket

    const playback = new AudioPlaybackWorklet({
      onStart: (chunkSeq, text) => {
        hasSpokenInTurnRef.current = true
        speechRef.current?.stopThinking()
        setSpeaking(true)
        setAwaitingReply(false)
        setWorkingLabel(null)
        const meta = ttsMetaMapRef.current.get(chunkSeq)
        const caption = text ?? meta?.cleanText ?? ''
        if (caption) {
          setAssistantText(caption)
          setAssistantCharIndex(0)
          recentSpokenRef.current = [...recentSpokenRef.current.slice(-7), caption]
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
        const meta = ttsMetaMapRef.current.get(chunkSeq)
        const caption = text ?? meta?.cleanText ?? ''
        if (caption) {
          setAssistantCharIndex(resolveCharIndexForPlayback(caption, playedMs, meta))
        }
      },
      onIdle: () => {
        ttsMetaMapRef.current.clear()
        if (!playbackRef.current?.playing && !speechRef.current?.speaking) {
          setSpeaking(false)
          if (serverOrchestratedRef.current) {
            socketRef.current?.sendPlaybackIdle?.(epochRef.current)
          }
        }
        window.setTimeout(() => {
          if (!playbackRef.current?.playing && !speechRef.current?.speaking && pendingTtsCountRef.current === 0) {
            vadRef.current?.setDucking(false)
            if (!mutedRef.current) {
              recognitionRef.current?.setPaused(false)
            }
          }
        }, 250)
      },
    })
    playbackRef.current = playback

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
        recentSpokenRef.current = [...recentSpokenRef.current.slice(-7), text]
      },
      onProgress: (_text, charIndex) => setAssistantCharIndex(charIndex),
      onIdle: () => {
        if (!speechRef.current?.speaking && !playbackRef.current?.playing) {
          setSpeaking(false)
          ttsMetaMapRef.current.clear()
          if (serverOrchestratedRef.current) {
            socketRef.current?.sendPlaybackIdle?.(epochRef.current)
          }
        }
        // The room still rings for a moment after the last word; keep ducking if more TTS chunks are still in flight.
        window.setTimeout(() => {
          if (!playbackRef.current?.playing && !speechRef.current?.speaking && pendingTtsCountRef.current === 0) {
            vadRef.current?.setDucking(false)
            if (!mutedRef.current) {
              recognitionRef.current?.setPaused(false)
            }
          }
        }, 250)
      },
    }, { voiceUri: prefs.systemVoiceUri, rate: prefs.rate, pitch: prefs.pitch })
    speechRef.current = speech

    const vad = new EnergyVad({ sensitivity: prefs.sensitivity, endSilenceMs: prefs.endSilenceMs })
    vadRef.current = vad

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
            if (assistantActive && latest.current.prefs.bargeIn) {
              for (const vadEvent of vad.process(frame, rms)) {
                if (vadEvent.type === 'speech_start') {
                  vad.reset()
                  stopSpeechPlayback(false)
                  if (!mutedRef.current) {
                    recognitionRef.current?.setPaused(false)
                  }
                  break
                }
              }
            } else if (vad.speaking) {
              vad.reset()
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
      socket?.close()
      socketRef.current = null
      vadRef.current = null
      serverOrchestratedRef.current = false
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
      setUserText('')
      setAssistantText('')
    }
    // The audio graph is rebuilt only for a new conversation or microphone.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, conversationId, prefs.micDeviceId, client, handleServerEvent, handleVad])

  const customPronunciationsKey = useMemo(
    () => JSON.stringify(prefs.customPronunciations),
    [prefs.customPronunciations],
  )

  // Tuning changes apply live, without reopening the microphone.
  useEffect(() => {
    vadRef.current?.setSensitivity(prefs.sensitivity)
    speechRef.current?.setSystemVoice({ voiceUri: prefs.systemVoiceUri, rate: prefs.rate, pitch: prefs.pitch })
  }, [prefs.sensitivity, prefs.systemVoiceUri, prefs.rate, prefs.pitch])

  // Tell the server which engines, models, voice, style and orchestration mode to use (live, without reconnecting).
  useEffect(() => {
    if (!active) return
    const socket = socketRef.current
    if (!socket) return
    const serverStt = sttEngine && sttEngine !== 'browser' ? sttEngine : null
    socket.sendConfig({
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
    })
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
            recognitionRef.current?.setPaused(false)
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
  }, [active, assistantBusy, assistantSpeech, orchestrationMode, recordItemSeen, unsuppressSeq, userSpeaking, transcribing, setAwaitingReply])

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
    }
    recognitionRef.current?.setPaused(next)
  }, [])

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
    else if (serverState === 'thinking') phase = workingLabel ? 'working' : 'thinking'
    else if (serverState === 'connecting') phase = 'connecting'
    else phase = 'listening'
  } else if (speaking) phase = 'speaking'
  else if (userSpeaking) phase = 'hearing'
  else if (transcribing) phase = 'transcribing'
  else if (awaitingReply || assistantBusy) phase = assistantBusy && !awaitingReply ? 'working' : 'thinking'
  else phase = 'listening'

  return {
    phase,
    sttEngine,
    ttsEngine,
    ttsModelId,
    ttsVoice,
    ttsStyle: effectiveTtsStyle,
    ttsPace: prefs.ttsPace,
    orchestrationMode,
    workingLabel,
    userText,
    assistantText,
    assistantCharIndex,
    issue: issue ?? missingStt,
    muted,
    setMuted,
    interrupt,
    setPushToTalkHeld,
    micLevel: () => (mutedRef.current ? 0 : micRef.current?.level ?? 0),
    outputLevel: () => Math.max(playbackRef.current?.outputLevel() ?? 0, speechRef.current?.level ?? 0),
    thinkingAudio: () => Boolean(speechRef.current?.thinking),
    dismissIssue: () => setIssue(null),
  }
}
