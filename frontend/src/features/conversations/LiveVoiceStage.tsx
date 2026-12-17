import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import { getLiveVoiceCapabilities, type LiveVoiceCapabilities } from '../../api/liveVoice'
import {
  PulseAvatar,
  resolveMascotFromLegacyOrbTheme,
  resolvePulseAvatarIdentity,
  type PulseAvatarFamily,
  type PulseSemanticState,
} from '../../components/PulseAvatar'
import { DEFAULT_UI_LOCALE, translate, useI18n, type UiLocale } from '../../i18n'
import { motionTransition, ORIN_SPRING_SNAPPY } from '../../styles/motion'
import type { DelegatedCodeSessionInfo, LiveVoicePhase, TodoItem } from './activityTypes'
import { isKeyboardCaptureEvent } from '../keybindings/keyboardCapture'
import { LiveVoiceQuickSettings } from './LiveVoiceQuickSettings'
import { LevelMeter } from './live/LevelMeter'
import {
  loadLiveVoicePrefs,
  onLiveVoicePrefsChange,
  saveLiveVoicePrefs,
  sortVoicesForPortuguese,
  STT_LABELS,
  TTS_LABELS,
  ttsSelection,
  voiceLabel,
  type LiveVoicePrefs,
} from './live/liveVoicePrefs'
import { orbTheme } from './live/orbThemes'
import { useLiveVoice, type AssistantSpeechItem } from './live/useLiveVoice'
import { setLiveVoiceStageOpen } from './live/wakeWord'

export {
  LIVE_VOICE_DUCKING_MIN_SPEECH_MS,
  LIVE_VOICE_DUCKING_MULTIPLIER,
  LIVE_VOICE_DUCKING_TAIL_MS,
  LIVE_VOICE_ECHO_SIMILARITY_THRESHOLD,
  LONG_FORM_MIC_CONSTRAINTS,
  computeEchoSimilarity,
  isEchoOfRecentTts,
  shouldTriggerDuckingBargeIn,
  type DuckingEvaluationInput,
  type LongFormMicConstraints,
} from './live/echo'

export type LiveVoiceTranscriptItem = {
  id: string
  role: 'user' | 'assistant'
  content: string
  timestamp?: string
}

export type LiveVoiceStageProps = {
  isOpen: boolean
  conversationId?: string
  client?: ApiClient
  companionName?: string
  userNickname?: string
  orbThemeId?: string
  mascotFamily?: PulseAvatarFamily
  mascotPreset?: string
  mascotConfig?: Record<string, unknown> | null
  avatarLayoutId?: string
  breadcrumbRoot?: string
  responseLanguage?: string | null
  assistantSpeech?: ReadonlyArray<AssistantSpeechItem>
  assistantBusy?: boolean
  workingStatusText?: string | null
  /** Pins the displayed phase (visual tests and previews). */
  phaseOverride?: LiveVoicePhase
  reducedMotion?: boolean
  onUserSpeechUtterance?: (text: string) => void
  onOpenPersonalize?: () => void
  onClose: () => void
  transcriptItems?: ReadonlyArray<LiveVoiceTranscriptItem>
  todos?: ReadonlyArray<TodoItem>
  delegatedCodeSession?: DelegatedCodeSessionInfo | null
  onOpenCodeSession?: (codeConversationId?: string) => void
}

function sanitizeNickname(userNickname?: string): string {
  return (userNickname ?? '')
    .replace(/[<>{}`]/g, '')
    .trim()
    .slice(0, 40)
    .replace(/[.!?]+$/, '')
    .trim()
}

export function mapVoicePhaseToPulseState(phase: LiveVoicePhase): PulseSemanticState {
  switch (phase) {
    case 'listening':
    case 'hearing':
      return 'listening'
    case 'speaking':
      return 'speaking'
    case 'thinking':
    case 'transcribing':
      return 'reflecting'
    case 'working':
      return 'orchestrating'
    case 'muted':
      return 'paused'
    case 'connecting':
    case 'interrupted':
    case 'error':
      return 'observing'
  }
}

export function buildVoiceInstructions(
  companionName: string,
  responseLanguage?: string | null,
): string {
  const cleanName = companionName.replace(/[\r\n\t<>`{}]/g, '').trim() || 'Orin'
  const cleanLang = (responseLanguage ?? '').replace(/[\r\n\t<>`{}]/g, '').trim()
  if (cleanLang && cleanLang.toLowerCase() !== 'auto') {
    return `You are ${cleanName}. Speak naturally in ${cleanLang}, with a warm, concise, conversational tone.`
  }
  return `You are ${cleanName}. Match the language the user speaks naturally, with a warm, concise, conversational tone.`
}

const LIVE_VOICE_STYLE_KEYS = {
  warm: 'pulse.liveVoice.styles.warm',
  calm: 'pulse.liveVoice.styles.calm',
  cheerful: 'pulse.liveVoice.styles.cheerful',
  excited: 'pulse.liveVoice.styles.excited',
  serious: 'pulse.liveVoice.styles.serious',
  documentary: 'pulse.liveVoice.styles.documentary',
  tender: 'pulse.liveVoice.styles.tender',
  wry: 'pulse.liveVoice.styles.wry',
  whispering: 'pulse.liveVoice.styles.whispering',
  dramatic: 'pulse.liveVoice.styles.dramatic',
  sad: 'pulse.liveVoice.styles.sad',
  frightened: 'pulse.liveVoice.styles.frightened',
} as const

function styleLabel(styleId: string, locale: UiLocale): string {
  const key = LIVE_VOICE_STYLE_KEYS[styleId as keyof typeof LIVE_VOICE_STYLE_KEYS]
  if (key) return translate(locale, key)
  return styleId ? styleId.charAt(0).toUpperCase() + styleId.slice(1).replace(/_/g, ' ') : ''
}

export function stateLabel(
  phase: LiveVoicePhase,
  name = 'Orin',
  working?: string | null,
  userNickname?: string,
  locale?: UiLocale,
): string {
  const resolvedLocale = locale ?? DEFAULT_UI_LOCALE
  switch (phase) {
    case 'connecting':
      return translate(resolvedLocale, 'pulse.liveVoice.states.connecting')
    case 'listening': {
      const cleanNick = sanitizeNickname(userNickname)
      return cleanNick
        ? translate(resolvedLocale, 'pulse.liveVoice.states.listeningNamed', { nickname: cleanNick })
        : translate(resolvedLocale, 'pulse.liveVoice.states.listening')
    }
    case 'hearing':
      return translate(resolvedLocale, 'pulse.liveVoice.states.hearing')
    case 'transcribing':
      return translate(resolvedLocale, 'pulse.liveVoice.states.transcribing')
    case 'thinking':
      return translate(resolvedLocale, 'pulse.liveVoice.states.thinking')
    case 'working':
      return working || translate(resolvedLocale, 'pulse.liveVoice.states.working')
    case 'speaking':
      return translate(resolvedLocale, 'pulse.liveVoice.states.speaking', { name })
    case 'interrupted':
      return translate(resolvedLocale, 'pulse.liveVoice.states.interrupted')
    case 'muted':
      return translate(resolvedLocale, 'pulse.liveVoice.states.muted')
    case 'error':
      return translate(resolvedLocale, 'pulse.liveVoice.states.error')
  }
}

const MAX_TRANSCRIPT_ITEM_CHARS = 480
const LIVE_USER_ACTIVE_PHASES = new Set<LiveVoicePhase>([
  'hearing',
  'transcribing',
  'thinking',
  'working',
])
const ACTIVE_TASK_SESSION_STATUSES = new Set([
  'running',
  'queued',
  'waiting',
  'in_progress',
])

type SpeakerRoutingController = {
  setSpeakerDeviceId?: (deviceId: string) => void | Promise<void>
}

function normalizeTranscriptForDedup(text: string): string {
  return text.trim().replace(/\s+/g, ' ').toLowerCase()
}

export function sanitizeTranscriptText(raw: string): string {
  if (!raw) return ''
  const cleaned = raw
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/<\/?speak\b[^>]*>/gi, ' ')
    .replace(/<\/?[a-z][^>]*>/gi, ' ')
    .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
    .replace(/`([^`]+)`/g, '$1')
    .replace(/(\*\*|__|\*|_|~~|^#{1,6}\s+)/gm, '')
    .replace(/\s+/g, ' ')
    .trim()
  if (cleaned.length <= MAX_TRANSCRIPT_ITEM_CHARS) return cleaned
  return `${cleaned.slice(0, MAX_TRANSCRIPT_ITEM_CHARS).trimEnd()}…`
}

function formatTranscriptTimestamp(
  ts: string | undefined,
  locale: UiLocale,
  nowLabel: string,
): string {
  if (!ts) return ''
  const trimmed = ts.trim()
  if (!trimmed) return ''
  if (/^\d{1,2}:\d{2}$/.test(trimmed)) return trimmed
  if (trimmed === nowLabel || trimmed === 'Now' || trimmed === 'Agora') return nowLabel
  const parsed = new Date(trimmed)
  if (!Number.isNaN(parsed.getTime())) {
    const timeLocale = locale === 'pt-BR' ? 'pt-BR' : 'en-US'
    return parsed.toLocaleTimeString(timeLocale, { hour: '2-digit', minute: '2-digit' })
  }
  return trimmed
}

const WAVEFORM_BAR_COUNT = 31
const WAVEFORM_CENTER_INDEX = 15
const WAVEFORM_BASE_HEIGHTS: readonly number[] = Array.from({ length: WAVEFORM_BAR_COUNT }, (_, i) => {
  const dist = Math.abs(i - WAVEFORM_CENTER_INDEX)
  const norm = dist / WAVEFORM_CENTER_INDEX
  const envelope = Math.exp(-(norm * norm) * 2.8)
  const harmonic = 0.58 + 0.42 * Math.cos(dist * 1.45)
  return Math.max(4, Math.round(4 + 34 * envelope * harmonic))
})

type AudioOutputOption = {
  deviceId: string
  label: string
}

function isWindowVisuallyActive(): boolean {
  if (typeof document === 'undefined') return true
  if (document.hidden) return false
  if (document.documentElement?.dataset?.windowActive === 'false') return false
  return true
}

function startVisibilityAwareRaf(onFrame: () => void): () => void {
  let rafId = 0
  let disposed = false

  const stop = () => {
    if (rafId !== 0) {
      window.cancelAnimationFrame(rafId)
      rafId = 0
    }
  }

  const tick = () => {
    rafId = 0
    if (disposed || !isWindowVisuallyActive()) return
    onFrame()
    if (!disposed && isWindowVisuallyActive()) {
      rafId = window.requestAnimationFrame(tick)
    }
  }

  const sync = () => {
    if (disposed) return
    if (isWindowVisuallyActive()) {
      if (rafId === 0) {
        rafId = window.requestAnimationFrame(tick)
      }
    } else {
      stop()
    }
  }

  sync()

  const handleVisibilityChange = () => sync()
  document.addEventListener('visibilitychange', handleVisibilityChange)

  let observer: MutationObserver | null = null
  if (typeof MutationObserver !== 'undefined' && document.documentElement) {
    observer = new MutationObserver(sync)
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-window-active'],
    })
  }

  return () => {
    disposed = true
    stop()
    document.removeEventListener('visibilitychange', handleVisibilityChange)
    observer?.disconnect()
    observer = null
  }
}

function LiveWaveform({
  level,
  staticMode,
}: {
  level: () => number
  staticMode: boolean
}) {
  const containerRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (staticMode) return
    return startVisibilityAwareRaf(() => {
      const current = Math.max(0, Math.min(1, level()))
      containerRef.current?.style.setProperty('--waveform-level', current.toFixed(3))
    })
  }, [level, staticMode])

  return (
    <div
      ref={containerRef}
      className="live-waveform"
      data-testid="live-voice-waveform"
      data-reduced-motion={staticMode ? 'true' : 'false'}
      aria-hidden="true"
    >
      {WAVEFORM_BASE_HEIGHTS.map((heightPx, index) => (
        <span
          key={index}
          className="live-waveform__bar"
          data-bar-index={index}
          style={
            {
              height: `${heightPx}px`,
              '--bar-base-height': `${heightPx}px`,
            } as CSSProperties
          }
        />
      ))}
    </div>
  )
}

function Caption({ text, charIndex }: { text: string; charIndex: number }) {
  const words = useMemo(
    () => [...text.matchAll(/\S+/g)].map((match) => ({ word: match[0], start: match.index ?? 0 })),
    [text],
  )
  let active = -1
  for (let i = 0; i < words.length; i += 1) if (words[i].start <= charIndex) active = i
  return (
    <p className="live-stage__caption-text" data-testid="live-voice-assistant-caption">
      {words.map((item, index) => (
        <span
          key={`${item.start}-${item.word}`}
          className={index === active ? 'is-active' : index < active ? 'is-said' : undefined}
          data-testid={index === active ? 'live-caption-active-word' : undefined}
        >
          {item.word}{' '}
        </span>
      ))}
    </p>
  )
}

type IconName =
  | 'mic'
  | 'mic-off'
  | 'gear'
  | 'close'
  | 'hand'
  | 'ptt'
  | 'user'
  | 'captions'
  | 'speaker'
  | 'phone-off'
  | 'external'
  | 'doc'
  | 'chevron-right'

function Icon({ name }: { name: IconName }) {
  const common = {
    width: 20,
    height: 20,
    viewBox: '0 0 24 24',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 1.8,
    strokeLinecap: 'round' as const,
    strokeLinejoin: 'round' as const,
    'aria-hidden': true,
  }
  switch (name) {
    case 'mic':
      return <svg {...common}><rect x="9" y="3" width="6" height="12" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3" /></svg>
    case 'mic-off':
      return <svg {...common}><path d="M15 9.5V6a3 3 0 0 0-5.7-1.3M9 9v2a3 3 0 0 0 4.6 2.5M5 11a7 7 0 0 0 11.2 5.6M19 11a7 7 0 0 1-.6 2.8M12 18v3M3 3l18 18" /></svg>
    case 'gear':
      return <svg {...common}><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z" /></svg>
    case 'close':
      return <svg {...common}><path d="M6 6l12 12M18 6L6 18" /></svg>
    case 'hand':
      return <svg {...common}><path d="M8 13V5.5a1.5 1.5 0 0 1 3 0V12M11 11.5v-7a1.5 1.5 0 0 1 3 0V12M14 11.5V6.5a1.5 1.5 0 0 1 3 0V15a6 6 0 0 1-6 6h-1a6 6 0 0 1-5-2.7L3.5 15a1.5 1.5 0 0 1 2.4-1.8L8 15" /></svg>
    case 'ptt':
      return <svg {...common}><rect x="4" y="9" width="16" height="10" rx="3" /><path d="M9 9V6a3 3 0 0 1 6 0v3" /></svg>
    case 'user':
      return <svg {...common}><circle cx="12" cy="8" r="4" /><path d="M4 21a8 8 0 0 1 16 0" /></svg>
    case 'captions':
      return <svg {...common}><rect x="3" y="5" width="18" height="14" rx="3" /><path d="M7 10h4M13 10h4M7 14h6M15 14h2" /></svg>
    case 'speaker':
      return <svg {...common}><path d="M11 5L6 9H3v6h3l5 4V5z" /><path d="M15.5 8.5a5 5 0 0 1 0 7M18.5 6a8.5 8.5 0 0 1 0 12" /></svg>
    case 'phone-off':
      return <svg {...common}><path d="M10.7 13.3a14 14 0 0 1 2.6 0l2 2a1.6 1.6 0 0 0 2 .2l2.4-1.4a1.6 1.6 0 0 0 .6-2.1C18.5 8.8 15.4 7 12 7s-6.5 1.8-8.3 5a1.6 1.6 0 0 0 .6 2.1l2.4 1.4a1.6 1.6 0 0 0 2-.2l2-2z" /></svg>
    case 'external':
      return <svg {...common}><path d="M14 4h6v6M20 4l-9 9M10 6H6a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-4" /></svg>
    case 'doc':
      return <svg {...common}><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z" /><path d="M14 3v5h5M9 13h6M9 17h4" /></svg>
    case 'chevron-right':
      return <svg {...common}><path d="M9 6l6 6-6 6" /></svg>
  }
}

export function LiveVoiceStage({
  isOpen,
  conversationId,
  client: providedClient,
  companionName = 'Orin',
  userNickname = '',
  orbThemeId = 'aurora',
  mascotFamily,
  mascotPreset,
  mascotConfig,
  avatarLayoutId,
  breadcrumbRoot,
  responseLanguage,
  assistantSpeech = [],
  assistantBusy = false,
  workingStatusText = null,
  phaseOverride,
  reducedMotion: forcedReducedMotion,
  onUserSpeechUtterance,
  onOpenPersonalize,
  onClose,
  transcriptItems,
  todos,
  delegatedCodeSession,
  onOpenCodeSession,
}: LiveVoiceStageProps) {
  const { locale, t } = useI18n()
  const systemReducedMotion = useReducedMotion()
  const isReducedMotion = Boolean(forcedReducedMotion ?? systemReducedMotion)
  const client = useMemo(() => providedClient ?? createBrowserApiClient(), [providedClient])
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [prefs, setPrefs] = useState<LiveVoicePrefs>(() => loadLiveVoicePrefs())
  const [capabilities, setCapabilities] = useState<LiveVoiceCapabilities | null>(null)
  const [pushToTalk, setPushToTalk] = useState(false)
  const [captionsEnabled, setCaptionsEnabled] = useState(true)
  const [taskCardExpanded, setTaskCardExpanded] = useState(true)
  const [detectedSpeakers, setDetectedSpeakers] = useState<AudioOutputOption[]>([])
  const [selectedSpeakerId, setSelectedSpeakerId] = useState<string>('default')
  const utteranceRef = useRef(onUserSpeechUtterance)
  const orbHostRef = useRef<HTMLDivElement | null>(null)
  const transcriptSectionRef = useRef<HTMLElement | null>(null)
  const lastAppliedSpeakerRef = useRef<string | null>(null)

  useEffect(() => {
    utteranceRef.current = onUserSpeechUtterance
  }, [onUserSpeechUtterance])

  useEffect(() => onLiveVoicePrefsChange(setPrefs), [])

  const defaultSpeakerOption = useMemo<AudioOutputOption>(
    () => ({ deviceId: 'default', label: t('pulse.liveVoice.speakersDefault') }),
    [t],
  )

  const speakerOptions = useMemo<AudioOutputOption[]>(() => {
    if (detectedSpeakers.length === 0) return [defaultSpeakerOption]
    const hasDefault = detectedSpeakers.some((opt) => opt.deviceId === 'default')
    return hasDefault ? detectedSpeakers : [defaultSpeakerOption, ...detectedSpeakers]
  }, [defaultSpeakerOption, detectedSpeakers])

  const refreshCapabilities = useCallback(() => {
    const controller = new AbortController()
    getLiveVoiceCapabilities(client, controller.signal).then(setCapabilities).catch(() => {})
    return () => controller.abort()
  }, [client])

  useLayoutEffect(() => {
    if (!isOpen) return
    setLiveVoiceStageOpen(true)
    return () => setLiveVoiceStageOpen(false)
  }, [isOpen])

  useEffect(() => {
    if (!isOpen) return
    return refreshCapabilities()
  }, [isOpen, refreshCapabilities])

  useEffect(() => {
    if (!isOpen) return
    const mediaDevices = typeof navigator !== 'undefined' ? navigator.mediaDevices : undefined
    if (!mediaDevices || typeof mediaDevices.enumerateDevices !== 'function') {
      return
    }

    let cancelled = false
    const syncDevices = () => {
      Promise.resolve(mediaDevices.enumerateDevices())
        .then((devices) => {
          if (cancelled || !Array.isArray(devices)) return
          const outputs: AudioOutputOption[] = []
          const seen = new Set<string>()
          for (const device of devices) {
            if (!device || device.kind !== 'audiooutput') continue
            const label = (device.label ?? '').trim()
            const id = (device.deviceId ?? '').trim()
            if (!label || !id || seen.has(id)) continue
            seen.add(id)
            outputs.push({ deviceId: id, label })
          }
          if (outputs.length === 0) {
            setDetectedSpeakers([])
            setSelectedSpeakerId('default')
            return
          }
          setDetectedSpeakers(outputs)
          setSelectedSpeakerId((prev) =>
            outputs.some((opt) => opt.deviceId === prev) || (!seen.has('default') && prev === 'default')
              ? prev
              : outputs[0].deviceId,
          )
        })
        .catch(() => {
          if (cancelled) return
          setDetectedSpeakers([])
          setSelectedSpeakerId('default')
        })
    }

    syncDevices()
    mediaDevices.addEventListener?.('devicechange', syncDevices)
    return () => {
      cancelled = true
      mediaDevices.removeEventListener?.('devicechange', syncDevices)
    }
  }, [isOpen])

  const voiceInstructions = useMemo(
    () => buildVoiceInstructions(companionName, responseLanguage),
    [companionName, responseLanguage],
  )

  const voice = useLiveVoice({
    active: isOpen && !phaseOverride,
    conversationId,
    client,
    prefs,
    capabilities,
    assistantSpeech,
    assistantBusy,
    workingStatusText,
    pushToTalk,
    responseLanguage,
    uiLocale: locale,
    onUtterance: (text) => utteranceRef.current?.(text),
    voiceInstructions,
  })
  const phase = phaseOverride ?? voice.phase
  const { setMuted, muted, interrupt, setPushToTalkHeld } = voice
  const setSpeakerDeviceId = (voice as typeof voice & SpeakerRoutingController).setSpeakerDeviceId

  const applySpeakerDeviceId = useCallback(
    (deviceId: string) => {
      if (lastAppliedSpeakerRef.current === deviceId) return
      lastAppliedSpeakerRef.current = deviceId
      void setSpeakerDeviceId?.(deviceId)
    },
    [setSpeakerDeviceId],
  )

  useEffect(() => {
    if (!isOpen) {
      lastAppliedSpeakerRef.current = null
      return
    }
    applySpeakerDeviceId(selectedSpeakerId)
  }, [isOpen, selectedSpeakerId, applySpeakerDeviceId])

  // The halo and waveform react to whoever is talking without 60fps React re-renders.
  const micLevel = voice.micLevel
  const outputLevel = voice.outputLevel
  const phaseRef = useRef(phase)
  useEffect(() => {
    phaseRef.current = phase
  }, [phase])
  const micLevelRef = useRef(micLevel)
  const outputLevelRef = useRef(outputLevel)
  useEffect(() => {
    micLevelRef.current = micLevel
    outputLevelRef.current = outputLevel
  })
  const orbLevel = useCallback(
    () =>
      phaseRef.current === 'speaking' ||
      phaseRef.current === 'thinking' ||
      phaseRef.current === 'working' ||
      phaseRef.current === 'transcribing'
        ? Math.max(outputLevelRef.current(), micLevelRef.current() * 0.4)
        : micLevelRef.current() * 0.9,
    [],
  )
  const meterLevel = useCallback(() => micLevelRef.current(), [])

  useEffect(() => {
    const host = orbHostRef.current
    if (!isOpen || isReducedMotion) {
      host?.style.setProperty('--live-audio-level', '0')
      return
    }
    const stopRaf = startVisibilityAwareRaf(() => {
      const current = Math.max(0, Math.min(1, orbLevel()))
      orbHostRef.current?.style.setProperty('--live-audio-level', current.toFixed(3))
    })
    return () => {
      stopRaf()
      host?.style.setProperty('--live-audio-level', '0')
    }
  }, [isOpen, isReducedMotion, orbLevel])

  const resolvedIdentity = useMemo(() => {
    if (mascotFamily || mascotPreset) {
      return resolvePulseAvatarIdentity(mascotFamily, mascotPreset)
    }
    return resolveMascotFromLegacyOrbTheme(orbThemeId)
  }, [mascotFamily, mascotPreset, orbThemeId])

  const nowLabel = t('pulse.liveVoice.now')

  const displayTranscriptItems = useMemo(() => {
    const provided = (transcriptItems ?? [])
      .map((item) => ({
        ...item,
        content: sanitizeTranscriptText(item.content),
        timestamp: formatTranscriptTimestamp(item.timestamp, locale, nowLabel),
      }))
      .filter((item) => item.content.length > 0)

    const base: LiveVoiceTranscriptItem[] = provided.slice(-12)

    const liveUser = sanitizeTranscriptText(voice.userText)
    if (liveUser && LIVE_USER_ACTIVE_PHASES.has(phase)) {
      const normLiveUser = normalizeTranscriptForDedup(liveUser)
      const recentUserItems = base.filter((item) => item.role === 'user').slice(-4)
      const alreadyPersisted = recentUserItems.some((item) => {
        const normExisting = normalizeTranscriptForDedup(item.content)
        return (
          normExisting === normLiveUser ||
          (normExisting.length >= 6 &&
            normLiveUser.length >= 6 &&
            (normExisting.includes(normLiveUser) || normLiveUser.includes(normExisting)))
        )
      })
      if (!alreadyPersisted) {
        base.push({
          id: 'live-user-turn',
          role: 'user',
          content: liveUser,
          timestamp: nowLabel,
        })
      }
    }

    const liveAssistant = sanitizeTranscriptText(voice.assistantText)
    if (liveAssistant && phase === 'speaking') {
      const normLiveAssistant = normalizeTranscriptForDedup(liveAssistant)
      const lastAssistant = [...base].reverse().find((item) => item.role === 'assistant')
      const normLastAssistant = lastAssistant ? normalizeTranscriptForDedup(lastAssistant.content) : ''
      const alreadyPersisted =
        Boolean(normLastAssistant) &&
        (normLastAssistant === normLiveAssistant ||
          normLastAssistant.includes(normLiveAssistant) ||
          normLiveAssistant.includes(normLastAssistant))
      if (!alreadyPersisted) {
        base.push({
          id: 'live-assistant-turn',
          role: 'assistant',
          content: liveAssistant,
          timestamp: nowLabel,
        })
      }
    }

    return base.slice(-12)
  }, [transcriptItems, voice.userText, voice.assistantText, phase, locale, nowLabel])

  useEffect(() => {
    if (!isOpen) return
    const container = transcriptSectionRef.current
    if (!container) return
    container.scrollTop = container.scrollHeight
  }, [isOpen, displayTranscriptItems])

  const effectiveTodos = useMemo<ReadonlyArray<TodoItem>>(() => todos ?? [], [todos])
  const hasActiveDelegatedSession = Boolean(
    delegatedCodeSession &&
      ACTIVE_TASK_SESSION_STATUSES.has(
        String(delegatedCodeSession.status ?? 'running').trim().toLowerCase(),
      ),
  )
  const showTaskCard =
    hasActiveDelegatedSession || (assistantBusy && effectiveTodos.length > 0)

  const taskTitle = useMemo(() => {
    const goal = delegatedCodeSession?.goal?.trim()
    if (goal) return goal
    const activeTitle = delegatedCodeSession?.active_task_title?.trim()
    if (activeTitle) return activeTitle
    return t('pulse.liveVoice.taskInProgress')
  }, [delegatedCodeSession, t])

  const { completedCount, totalCount, progressPercent } = useMemo(() => {
    const rawTotal =
      typeof delegatedCodeSession?.total_todo_count === 'number'
        ? Math.max(0, delegatedCodeSession.total_todo_count)
        : effectiveTodos.length
    const rawCompleted =
      typeof delegatedCodeSession?.completed_todo_count === 'number'
        ? Math.max(0, delegatedCodeSession.completed_todo_count)
        : effectiveTodos.filter((item) => item.status === 'completed').length
    const boundedCompleted = rawTotal > 0 ? Math.min(rawCompleted, rawTotal) : 0
    const percent =
      rawTotal > 0 ? Math.min(100, Math.max(0, Math.round((boundedCompleted / rawTotal) * 100))) : 0
    return {
      completedCount: boundedCompleted,
      totalCount: rawTotal,
      progressPercent: percent,
    }
  }, [delegatedCodeSession, effectiveTodos])

  useEffect(() => {
    if (!isOpen) return
    const typing = (target: EventTarget | null) =>
      target instanceof HTMLElement &&
      (target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName))
    function handleKeyDown(event: KeyboardEvent) {
      if (isKeyboardCaptureEvent(event)) return
      if (settingsOpen || typing(event.target)) return
      if (event.key === 'Escape') onClose()
      else if (event.code === 'Space' && pushToTalk) {
        event.preventDefault()
        if (!event.repeat) setPushToTalkHeld(true)
      } else if (event.key.toLowerCase() === 'm' && !event.ctrlKey && !event.metaKey && !event.altKey) {
        setMuted(!muted)
      }
    }
    function handleKeyUp(event: KeyboardEvent) {
      if (isKeyboardCaptureEvent(event)) return
      if (event.code === 'Space' && pushToTalk) setPushToTalkHeld(false)
    }
    window.addEventListener('keydown', handleKeyDown)
    window.addEventListener('keyup', handleKeyUp)
    return () => {
      window.removeEventListener('keydown', handleKeyDown)
      window.removeEventListener('keyup', handleKeyUp)
    }
  }, [isOpen, onClose, settingsOpen, pushToTalk, muted, setMuted, setPushToTalkHeld])

  const palette = orbTheme(orbThemeId)
  const stageStyle = {
    '--live-top': palette.stageTop,
    '--live-bottom': palette.stageBottom,
    '--live-glow': palette.glow,
    '--live-accent': palette.core[1],
  } as CSSProperties
  const cleanNick = sanitizeNickname(userNickname)
  const userInitial = (cleanNick[0] || t('pulse.liveVoice.youInitial')).toUpperCase()
  const greeting = cleanNick
    ? t('pulse.liveVoice.greetingNamed', { nickname: cleanNick })
    : t('pulse.liveVoice.greetingDefault')
  const speakingNow = phase === 'speaking'
  const isMicMuted = muted || phase === 'muted'
  const pulseState = mapVoicePhaseToPulseState(phase)
  const sttLabel = voice.sttEngine ? STT_LABELS[voice.sttEngine] : t('pulse.liveVoice.noTranscript')
  const ttsLabel =
    voice.ttsEngine === 'system' || !voice.ttsVoice
      ? TTS_LABELS[voice.ttsEngine]
      : `${TTS_LABELS[voice.ttsEngine]} · ${voiceLabel(voice.ttsEngine, voice.ttsVoice).split(' · ')[0]}`

  const activeTtsStatus =
    capabilities && voice.ttsEngine !== 'system' ? capabilities.tts[voice.ttsEngine] : null
  const activeTtsSelection =
    capabilities && voice.ttsEngine !== 'system'
      ? ttsSelection(prefs, capabilities, voice.ttsEngine)
      : null
  const availableVoices = useMemo(() => {
    if (!activeTtsStatus || voice.ttsEngine === 'system') return []
    const raw = activeTtsSelection?.model?.voices.length
      ? activeTtsSelection.model.voices
      : activeTtsStatus.voices
    return sortVoicesForPortuguese(raw)
  }, [activeTtsSelection, activeTtsStatus, voice.ttsEngine])
  const availableStyles = useMemo(() => {
    if (!activeTtsStatus || voice.ttsEngine === 'system') return []
    return Array.isArray(activeTtsStatus.styles) ? activeTtsStatus.styles : []
  }, [activeTtsStatus, voice.ttsEngine])
  const effectiveStyleValue =
    prefs.ttsStyle && availableStyles.includes(prefs.ttsStyle) ? prefs.ttsStyle : ''
  const showQuickVoiceSelect = voice.ttsEngine !== 'system' && availableVoices.length > 1
  const showQuickStyleSelect = voice.ttsEngine !== 'system' && availableStyles.length > 0

  const handleQuickVoiceChange = useCallback(
    (nextVoice: string) => {
      if (voice.ttsEngine === 'system') return
      const modelKey = `${voice.ttsEngine}:${voice.ttsModelId}`
      const next: LiveVoicePrefs = {
        ...prefs,
        ttsVoices: {
          ...prefs.ttsVoices,
          [modelKey]: nextVoice,
        },
      }
      setPrefs(next)
      saveLiveVoicePrefs(next)
    },
    [prefs, voice.ttsEngine, voice.ttsModelId],
  )

  const handleQuickStyleChange = useCallback(
    (nextStyle: string) => {
      const normalized = nextStyle.trim() ? nextStyle.trim() : null
      const next: LiveVoicePrefs = {
        ...prefs,
        ttsStyle: normalized,
      }
      setPrefs(next)
      saveLiveVoicePrefs(next)
    },
    [prefs],
  )

  const effectiveWorkingStatus = voice.workingLabel ?? workingStatusText
  const issueNeedsSetup =
    voice.issue &&
    [
      'no_stt',
      'local_stt_unavailable',
      'local_stt_failed',
      'local_tts_unavailable',
      'local_tts_failed',
      'cloud_stt_no_key',
      'browser_network',
      'cloud_tts_no_key',
    ].includes(voice.issue.code)
  const resolvedBreadcrumbRoot = breadcrumbRoot ?? t('common.nav.pulse')
  const taskStatusSummary =
    totalCount > 0 && completedCount === totalCount
      ? t('pulse.workspace.filters.completed')
      : t('pulse.liveVoice.taskInProgress')

  return (
    <AnimatePresence>
      {isOpen && (
        <motion.div
          key="live-voice-stage"
          className="live-stage live-stage--glass"
          data-testid="live-voice-stage"
          data-voice-state={phase}
          data-reduced-motion={isReducedMotion ? 'true' : 'false'}
          role="dialog"
          aria-modal="true"
          aria-label={t('pulse.liveVoice.dialogLabel', { name: companionName })}
          style={stageStyle}
          initial={isReducedMotion ? { opacity: 1 } : { opacity: 0, scale: 0.985 }}
          animate={{ opacity: 1, scale: 1 }}
          exit={isReducedMotion ? { opacity: 0 } : { opacity: 0, scale: 0.985 }}
          transition={motionTransition(ORIN_SPRING_SNAPPY, isReducedMotion)}
        >
          <div className="live-stage__backdrop" aria-hidden="true" />
          <header className="live-stage__top">
            <div className="live-stage__identity live-stage__breadcrumb" data-testid="live-voice-breadcrumb">
              <span className="live-stage__breadcrumb-root">{resolvedBreadcrumbRoot}</span>
              <span className="live-stage__breadcrumb-sep" aria-hidden="true">/</span>
              <strong className="live-stage__companion-name" data-testid="live-voice-companion-name">
                {companionName}
              </strong>
              <span className="live-stage__chip">{t('pulse.liveVoice.liveChip')}</span>
            </div>
            <button
              type="button"
              className="live-stage__engines"
              data-testid="live-voice-active-profile-pill"
              onClick={() => setSettingsOpen(true)}
              title={t('pulse.liveVoice.profileTooltip', { name: companionName })}
            >
              <span>{`${t('pulse.liveVoice.hearingLabel')}: ${sttLabel}`}</span>
              <span aria-hidden="true">·</span>
              <span>{`${t('pulse.liveVoice.speakingLabel')}: ${ttsLabel}`}</span>
            </button>
            <div className="live-stage__top-actions">
              <div
                className={`live-stage__mic-pill${isMicMuted ? ' is-muted' : ''}`}
                data-testid="live-voice-mic-status-pill"
              >
                <span className="live-stage__live-dot" aria-hidden="true" />
                <Icon name={isMicMuted ? 'mic-off' : 'mic'} />
                <span>{isMicMuted ? t('pulse.liveVoice.micMuted') : t('pulse.liveVoice.micActive')}</span>
              </div>
              {onOpenPersonalize && (
                <button
                  type="button"
                  className="live-icon-button"
                  onClick={onOpenPersonalize}
                  aria-label={t('pulse.liveVoice.personalizeTooltip', { name: companionName })}
                  title={t('pulse.liveVoice.personalizeTooltip', { name: companionName })}
                >
                  <Icon name="user" />
                </button>
              )}
              <button
                type="button"
                className="live-icon-button"
                data-testid="live-voice-open-settings-button"
                onClick={() => setSettingsOpen(true)}
                aria-label={t('pulse.liveVoice.settingsTooltip')}
                title={t('pulse.liveVoice.settingsTooltip')}
              >
                <Icon name="gear" />
              </button>
              <button
                type="button"
                className="live-icon-button"
                data-testid="live-voice-close-button"
                onClick={onClose}
                aria-label={t('pulse.liveVoice.closeTooltip')}
                title={t('pulse.liveVoice.closeTooltip')}
              >
                <Icon name="close" />
              </button>
            </div>
          </header>

          <div className="live-stage__body">
            <div className="live-stage__main-col">
              <section className="live-stage__center">
                <div ref={orbHostRef} className="live-stage__orb" data-testid="live-voice-orb">
                  <div className="live-stage__audio-halo" aria-hidden="true" />
                  <PulseAvatar
                    family={resolvedIdentity.family}
                    preset={resolvedIdentity.preset}
                    config={mascotConfig}
                    state={pulseState}
                    size={164}
                    layoutId={avatarLayoutId}
                    reducedMotion={isReducedMotion}
                    testId="live-voice-pulse-avatar"
                    decorative
                  />
                </div>

                <p className="live-stage__status" data-testid="live-voice-state-label" aria-live="polite">
                  {stateLabel(phase, companionName, effectiveWorkingStatus, userNickname, locale)}
                </p>

                <LiveWaveform level={orbLevel} staticMode={isReducedMotion} />

                <div
                  className={`live-stage__caption${captionsEnabled ? '' : ' live-stage__captions--hidden'}`}
                  data-testid="live-voice-captions"
                  data-captions-enabled={captionsEnabled ? 'true' : 'false'}
                  aria-hidden={!captionsEnabled || undefined}
                >
                  {captionsEnabled && speakingNow && voice.assistantText ? (
                    <Caption text={voice.assistantText} charIndex={voice.assistantCharIndex} />
                  ) : captionsEnabled && voice.userText && LIVE_USER_ACTIVE_PHASES.has(phase) ? (
                    <p className="live-stage__caption-text is-user" data-testid="live-voice-user-caption">
                      “{voice.userText}”
                    </p>
                  ) : (
                    <p className="live-stage__caption-text is-hint">
                      <span className="visually-hidden">{greeting} </span>
                      {t('pulse.liveVoice.hintSpeakNaturally')}
                    </p>
                  )}
                </div>

                {(showQuickVoiceSelect || showQuickStyleSelect) && (
                  <div
                    className="live-stage__quick-voice-bar"
                    data-testid="live-stage-voice-quickbar"
                    role="group"
                    aria-label={t('pulse.liveVoice.quickControlsLabel')}
                  >
                    {showQuickVoiceSelect && (
                      <label className="live-stage__quick-select-pill">
                        <span className="live-stage__quick-select-label">{t('pulse.liveVoice.quickVoiceLabel')}</span>
                        <select
                          className="live-stage__quick-select"
                          data-testid="live-stage-voice-select"
                          aria-label={t('pulse.liveVoice.quickVoiceLabel')}
                          value={voice.ttsVoice}
                          onChange={(event) => handleQuickVoiceChange(event.target.value)}
                        >
                          {availableVoices.map((v) => (
                            <option key={v} value={v}>
                              {voiceLabel(voice.ttsEngine, v)}
                            </option>
                          ))}
                        </select>
                      </label>
                    )}
                    {showQuickStyleSelect && (
                      <label className="live-stage__quick-select-pill">
                        <span className="live-stage__quick-select-label">{t('pulse.liveVoice.quickStyleLabel')}</span>
                        <select
                          className="live-stage__quick-select"
                          data-testid="live-stage-style-select"
                          aria-label={t('pulse.liveVoice.quickStyleLabel')}
                          value={effectiveStyleValue}
                          onChange={(event) => handleQuickStyleChange(event.target.value)}
                        >
                          <option value="">{t('pulse.liveVoice.styleNatural')}</option>
                          {availableStyles.map((styleId) => (
                            <option key={styleId} value={styleId}>
                              {styleLabel(styleId, locale)}
                            </option>
                          ))}
                        </select>
                      </label>
                    )}
                  </div>
                )}

                {voice.issue && (
                  <div className="live-stage__issue" role="alert" data-testid="live-voice-issue">
                    <span>{voice.issue.message}</span>
                    <div className="live-stage__issue-actions">
                      {issueNeedsSetup && (
                        <button type="button" className="live-pill-button" onClick={() => setSettingsOpen(true)}>
                          {t('pulse.liveVoice.resolveInSettings')}
                        </button>
                      )}
                      <button type="button" className="live-pill-button is-quiet" onClick={voice.dismissIssue}>
                        {t('pulse.initiatives.dismiss')}
                      </button>
                    </div>
                  </div>
                )}
              </section>

              <footer className="live-stage__dock">
                <div className="live-stage__meter visually-hidden">
                  <LevelMeter level={meterLevel} disabled={muted || phase === 'error'} />
                </div>
                <div className="live-stage__controls">
                  <button
                    type="button"
                    className={`live-round-button live-dock-control${muted ? ' is-off' : ''}`}
                    data-testid="live-voice-mute-button"
                    aria-pressed={muted}
                    onClick={() => setMuted(!muted)}
                    aria-label={muted ? t('pulse.liveVoice.unmuteMic') : t('pulse.liveVoice.muteMic')}
                    title={muted ? t('pulse.liveVoice.unmuteMic') : t('pulse.liveVoice.muteMic')}
                  >
                    <span className="live-dock-control__circle">
                      <Icon name={muted ? 'mic-off' : 'mic'} />
                    </span>
                    <span className="live-dock-control__label">
                      {muted ? t('pulse.liveVoice.unmuteMic') : t('pulse.liveVoice.muteMic')}
                    </span>
                  </button>

                  <button
                    type="button"
                    className={`live-round-button live-dock-control${captionsEnabled ? ' is-on' : ''}`}
                    data-testid="live-voice-captions-toggle"
                    aria-pressed={captionsEnabled}
                    onClick={() => setCaptionsEnabled((value) => !value)}
                    aria-label={
                      captionsEnabled ? t('pulse.liveVoice.captionsOn') : t('pulse.liveVoice.captionsOff')
                    }
                    title={
                      captionsEnabled ? t('pulse.liveVoice.captionsOn') : t('pulse.liveVoice.captionsOff')
                    }
                  >
                    <span className="live-dock-control__circle">
                      <Icon name="captions" />
                    </span>
                    <span className="live-dock-control__label">
                      {captionsEnabled ? t('pulse.liveVoice.captionsOn') : t('pulse.liveVoice.captionsOff')}
                    </span>
                  </button>

                  <div className="live-speaker-picker-wrap">
                    <Icon name="speaker" />
                    <select
                      className="live-speaker-picker"
                      data-testid="live-voice-speaker-picker"
                      aria-label={t('pulse.liveVoice.speakersLabel')}
                      value={selectedSpeakerId}
                      onChange={(event) => {
                        const nextId = event.target.value
                        setSelectedSpeakerId(nextId)
                        applySpeakerDeviceId(nextId)
                      }}
                    >
                      {speakerOptions.map((option) => (
                        <option key={option.deviceId} value={option.deviceId}>
                          {option.label}
                        </option>
                      ))}
                    </select>
                  </div>

                  <button
                    type="button"
                    className="live-round-button live-dock-control is-end"
                    data-testid="live-voice-end-call-button"
                    onClick={onClose}
                    aria-label={t('pulse.liveVoice.closeTooltip')}
                    title={t('pulse.liveVoice.endCall')}
                  >
                    <span className="live-dock-control__circle">
                      <Icon name="phone-off" />
                    </span>
                    <span className="live-dock-control__label">{t('pulse.liveVoice.endCall')}</span>
                  </button>

                  <button
                    type="button"
                    className="live-round-button is-wide live-dock-aux visually-hidden"
                    data-testid="live-voice-barge-in-button"
                    onClick={interrupt}
                    disabled={!speakingNow}
                    title={t('pulse.liveVoice.bargeIn')}
                  >
                    <Icon name="hand" />
                    <span>{t('pulse.liveVoice.bargeIn')}</span>
                  </button>

                  <button
                    type="button"
                    className={`live-round-button is-wide live-dock-aux visually-hidden${pushToTalk ? ' is-on' : ''}`}
                    data-testid="live-voice-ptt-button"
                    aria-pressed={pushToTalk}
                    onClick={() => setPushToTalk((value) => !value)}
                    onPointerDown={() => pushToTalk && setPushToTalkHeld(true)}
                    onPointerUp={() => pushToTalk && setPushToTalkHeld(false)}
                    onPointerLeave={() => pushToTalk && setPushToTalkHeld(false)}
                    title={t('pulse.liveVoice.pushToTalk')}
                  >
                    <Icon name="ptt" />
                    <span>
                      {pushToTalk ? t('pulse.liveVoice.pushToTalkRelease') : t('pulse.liveVoice.pushToTalk')}
                    </span>
                  </button>
                </div>
              </footer>
            </div>

            <aside
              className="live-stage__side-panel"
              data-testid="live-voice-side-panel"
              aria-label={t('pulse.liveVoice.transcriptTitle')}
            >
              <section
                ref={transcriptSectionRef}
                className="live-side-section live-transcript-card"
                data-testid="live-voice-transcript-list"
              >
                <h3 className="live-side-section__title">{t('pulse.liveVoice.transcriptTitle')}</h3>
                {displayTranscriptItems.length === 0 ? (
                  <p className="live-transcript-empty" data-testid="live-voice-transcript-empty">
                    {t('pulse.liveVoice.transcriptEmpty')}
                  </p>
                ) : (
                  <ul className="live-transcript-list">
                    {displayTranscriptItems.map((item) => {
                      const isUser = item.role === 'user'
                      return (
                        <li
                          key={item.id}
                          className={`live-transcript-item is-${item.role}`}
                        >
                          <div className="live-transcript-item__avatar" aria-hidden="true">
                            {isUser ? (
                              <span className="live-transcript-item__initial">{userInitial}</span>
                            ) : (
                              <PulseAvatar
                                family={resolvedIdentity.family}
                                preset={resolvedIdentity.preset}
                                config={mascotConfig}
                                state="idle"
                                size={24}
                                reducedMotion={isReducedMotion}
                                decorative
                              />
                            )}
                          </div>
                          <div className="live-transcript-item__body">
                            <div className="live-transcript-item__meta">
                              <strong>{isUser ? t('pulse.liveVoice.you') : companionName}</strong>
                              {item.timestamp && <span>{item.timestamp}</span>}
                            </div>
                            <p className="live-transcript-item__text">{item.content}</p>
                          </div>
                        </li>
                      )
                    })}
                  </ul>
                )}
              </section>

              {showTaskCard && (
                <section
                  className={`live-task-card${taskCardExpanded ? ' is-expanded' : ' is-collapsed'}`}
                  data-testid="live-voice-task-card"
                >
                  <button
                    type="button"
                    className={`live-task-card__header live-task-card__toggle${taskCardExpanded ? ' is-expanded' : ''}`}
                    data-testid="live-voice-task-card-toggle"
                    aria-expanded={taskCardExpanded}
                    onClick={() => setTaskCardExpanded((prev) => !prev)}
                  >
                    <span className="live-task-card__icon" aria-hidden="true">
                      <Icon name="doc" />
                    </span>
                    <span className="live-task-card__titles">
                      <strong className="live-task-card__title">{taskTitle}</strong>
                      <span className="live-task-card__subtitle">
                        {`${completedCount}/${totalCount} · ${taskStatusSummary}`}
                      </span>
                    </span>
                    <span className="live-task-card__chevron" aria-hidden="true">
                      <Icon name="chevron-right" />
                    </span>
                  </button>

                  <div
                    className="live-task-card__progress"
                    data-testid="live-voice-task-progress-bar"
                    role="progressbar"
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-valuenow={progressPercent}
                    aria-label={t('pulse.liveVoice.tasksTitle')}
                  >
                    <span style={{ width: `${progressPercent}%` }} />
                  </div>

                  {taskCardExpanded && effectiveTodos.length > 0 && (
                    <ul className="live-task-card__checklist">
                      {effectiveTodos.map((todo, idx) => {
                        const isDone = todo.status === 'completed'
                        return (
                          <li
                            key={todo.id ?? `${idx}-${todo.content}`}
                            className={`live-task-card__step${isDone ? ' is-completed' : ''}`}
                          >
                            <span className="live-task-card__check" aria-hidden="true">
                              {isDone ? '✓' : '○'}
                            </span>
                            <span className="live-task-card__step-text">{todo.content}</span>
                          </li>
                        )
                      })}
                    </ul>
                  )}

                  {taskCardExpanded && Boolean(delegatedCodeSession?.code_conversation_id) && (
                    <button
                      type="button"
                      className="live-task-card__action"
                      data-testid="live-voice-open-in-code"
                      onClick={() => onOpenCodeSession?.(delegatedCodeSession?.code_conversation_id)}
                    >
                      <Icon name="external" />
                      <span>{t('pulse.liveVoice.openInCode')}</span>
                    </button>
                  )}
                </section>
              )}
            </aside>
          </div>

          <LiveVoiceQuickSettings
            isOpen={settingsOpen}
            client={client}
            companionName={companionName}
            onClose={() => {
              setSettingsOpen(false)
              refreshCapabilities()
            }}
          />
        </motion.div>
      )}
    </AnimatePresence>
  )
}
