import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { createBrowserApiClient, type ApiClient } from '../../../api/client'
import { ApiError } from '../../../api/errors'
import {
  getLiveVoiceCapabilities,
  UNAVAILABLE_CAPABILITIES,
  type LiveSttEngineId,
  type LiveVoiceCapabilities,
} from '../../../api/liveVoice'
import {
  connectVoiceDictationSession,
  transcribeAudio,
  type DictationServerEvent,
  type VoiceDictationSocketHandle,
} from '../../../api/voiceDictation'
import { BrowserRecognition, browserRecognitionSupported } from './browserRecognition'
import { LIVE_SAMPLE_RATE, MicAccessError, MicCapture } from './liveAudio'
import {
  loadLiveVoicePrefs,
  onLiveVoicePrefsChange,
  resolveStt,
  saveLiveVoicePrefs,
  sttModelFor,
  type LiveVoicePrefs,
} from './liveVoicePrefs'
import { pcm16ToBase64 } from './wakeWord'

export type VoiceDictationStatus = 'idle' | 'connecting' | 'recording' | 'finalizing' | 'error'

export type DictationAnchor = {
  selectionStart?: number | null
  selectionEnd?: number | null
  valueAtStart?: string | null
}

export type DictationCommitMeta = {
  selectionStart: number | null
  selectionEnd: number | null
  valueAtStart: string | null
  autoSend: boolean
  provider: LiveSttEngineId | 'browser' | null
}

export type UseVoiceDictationOptions = {
  client?: ApiClient
  language?: string
  disabled?: boolean
  onCommit: (text: string, meta: DictationCommitMeta) => void
}

export type UseVoiceDictationResult = {
  status: VoiceDictationStatus
  isActive: boolean
  elapsedMs: number
  committedText: string
  interimText: string
  previewText: string
  error: string | null
  errorHint: string | null
  notice: string | null
  micLevel: () => number
  effectiveLivePreview: boolean
  activeProvider: LiveSttEngineId | 'browser' | null
  prefs: LiveVoicePrefs
  capabilities: LiveVoiceCapabilities | null
  updatePrefs: (patch: Partial<LiveVoicePrefs>) => void
  start: (anchor?: DictationAnchor) => Promise<void>
  stop: () => Promise<void>
  cancel: () => void
  dismissError: () => void
  dismissNotice: () => void
}

const CAPABILITIES_TTL_MS = 15_000
const FINALIZE_TIMEOUT_MS = 30_000
const HTTP_FALLBACK_TIMEOUT_MS = 35_000
const MAX_FALLBACK_PCM_SAMPLES = LIVE_SAMPLE_RATE * 120 // 120s HTTP fallback cap
const MAX_QUEUED_PREOPEN_FRAMES = 90 // ~2.9s @ 32ms frames while WS handshake finishes

const capabilitiesCache = new WeakMap<ApiClient, { caps: LiveVoiceCapabilities; fetchedAt: number }>()

export function clearDictationCapabilitiesCache(client?: ApiClient): void {
  if (client) {
    capabilitiesCache.delete(client)
  }
}

function combinePreview(committed: string, interim: string): string {
  const left = committed.trim()
  const right = interim.trim()
  if (left && right) return `${left} ${right}`
  return left || right
}

function normalizeDictationLanguage(language?: string): string {
  const raw = (language ?? '').trim()
  if (!raw || raw.toLowerCase() === 'auto') {
    if (typeof navigator !== 'undefined' && typeof navigator.language === 'string' && navigator.language.trim()) {
      return navigator.language.trim()
    }
    return 'pt-BR'
  }
  return raw
}

function serverLanguageTag(language?: string): string {
  const raw = (language ?? '').trim()
  if (!raw || raw.toLowerCase() === 'auto') return 'auto'
  return raw
}

const SERVER_STT_IDS: readonly LiveSttEngineId[] = ['cohere_local', 'local_sidecar', 'openai', 'openrouter', 'groq']

function asActiveProvider(raw?: string | null): LiveSttEngineId | 'browser' | null {
  if (!raw) return null
  if (raw === 'browser') return 'browser'
  return SERVER_STT_IDS.find((id) => id === raw) ?? null
}

export function useVoiceDictation({
  client: providedClient,
  language,
  disabled = false,
  onCommit,
}: UseVoiceDictationOptions): UseVoiceDictationResult {
  const client = useMemo(() => providedClient ?? createBrowserApiClient(), [providedClient])
  const [prefs, setPrefs] = useState<LiveVoicePrefs>(() => loadLiveVoicePrefs())
  const [capabilities, setCapabilities] = useState<LiveVoiceCapabilities | null>(null)
  const [status, setStatus] = useState<VoiceDictationStatus>('idle')
  const [elapsedMs, setElapsedMs] = useState(0)
  const [committedText, setCommittedText] = useState('')
  const [interimText, setInterimText] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [errorHint, setErrorHint] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [effectiveLivePreview, setEffectiveLivePreview] = useState(() => prefs.dictationLivePreview)
  const [activeProvider, setActiveProvider] = useState<LiveSttEngineId | 'browser' | null>(null)

  const prefsRef = useRef(prefs)
  const statusRef = useRef<VoiceDictationStatus>(status)
  const onCommitRef = useRef(onCommit)
  const languageRef = useRef(language)
  const disabledRef = useRef(disabled)

  useEffect(() => {
    prefsRef.current = prefs
    statusRef.current = status
    onCommitRef.current = onCommit
    languageRef.current = language
    disabledRef.current = disabled
  }, [prefs, status, onCommit, language, disabled])

  const runIdRef = useRef(0)
  const micRef = useRef<MicCapture | null>(null)
  const browserRecRef = useRef<BrowserRecognition | null>(null)
  const socketRef = useRef<VoiceDictationSocketHandle | null>(null)
  const timerRef = useRef<number | null>(null)
  const finalizeTimerRef = useRef<number | null>(null)
  const abortRef = useRef<AbortController | null>(null)
  const startedAtRef = useRef(0)
  const anchorRef = useRef<{
    selectionStart: number | null
    selectionEnd: number | null
    valueAtStart: string | null
  }>({
    selectionStart: null,
    selectionEnd: null,
    valueAtStart: null,
  })
  const activeModeRef = useRef<'none' | 'browser' | 'server'>('none')
  const resolvedProviderRef = useRef<LiveSttEngineId | 'browser' | null>(null)
  const resolvedModelRef = useRef<string | null>(null)
  const browserFinalPartsRef = useRef<string[]>([])
  const browserInterimRef = useRef('')
  const pcmFramesRef = useRef<Int16Array[]>([])
  const pcmSamplesRef = useRef(0)
  const preOpenFramesRef = useRef<ArrayBuffer[]>([])
  const fallbackStartedRef = useRef(false)
  const fallbackTruncatedRef = useRef(false)
  const finishRetriedRef = useRef(false)
  const httpOnlyModeRef = useRef(false)
  const maxDurationSecondsRef = useRef<number | null>(null)
  const autoStopTriggeredRef = useRef(false)
  const stopRef = useRef<() => Promise<void>>(async () => {})

  useEffect(() => {
    return onLiveVoicePrefsChange((next) => {
      setPrefs(next)
      prefsRef.current = next
      if (statusRef.current === 'idle') {
        setEffectiveLivePreview(next.dictationLivePreview)
      }
    })
  }, [])

  const updatePrefs = useCallback((patch: Partial<LiveVoicePrefs>) => {
    const next = { ...prefsRef.current, ...patch }
    prefsRef.current = next
    setPrefs(next)
    saveLiveVoicePrefs(next)
  }, [])

  const stopTimers = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current)
      timerRef.current = null
    }
    if (finalizeTimerRef.current !== null) {
      window.clearTimeout(finalizeTimerRef.current)
      finalizeTimerRef.current = null
    }
  }, [])

  const stopMic = useCallback(() => {
    if (micRef.current) {
      micRef.current.close()
      micRef.current = null
    }
  }, [])

  const teardownAll = useCallback(
    (sendCancelToSocket = false) => {
      runIdRef.current += 1
      stopTimers()
      stopMic()
      if (browserRecRef.current) {
        browserRecRef.current.stop()
        browserRecRef.current = null
      }
      if (socketRef.current) {
        if (sendCancelToSocket) {
          socketRef.current.cancel()
        }
        socketRef.current.close()
        socketRef.current = null
      }
      if (abortRef.current) {
        abortRef.current.abort()
        abortRef.current = null
      }
      activeModeRef.current = 'none'
      preOpenFramesRef.current = []
      pcmFramesRef.current = []
      pcmSamplesRef.current = 0
      browserFinalPartsRef.current = []
      browserInterimRef.current = ''
      fallbackStartedRef.current = false
      fallbackTruncatedRef.current = false
      finishRetriedRef.current = false
      httpOnlyModeRef.current = false
      maxDurationSecondsRef.current = null
      autoStopTriggeredRef.current = false
    },
    [stopMic, stopTimers],
  )

  useEffect(() => {
    return () => {
      teardownAll(false)
    }
  }, [teardownAll])

  const loadCapabilities = useCallback(
    async (signal: AbortSignal): Promise<LiveVoiceCapabilities> => {
      const cached = capabilitiesCache.get(client)
      if (cached && Date.now() - cached.fetchedAt < CAPABILITIES_TTL_MS) {
        setCapabilities(cached.caps)
        return cached.caps
      }
      try {
        const fetched = await getLiveVoiceCapabilities(client, signal)
        if (signal.aborted) {
          return cached?.caps ?? fetched
        }
        capabilitiesCache.set(client, { caps: fetched, fetchedAt: Date.now() })
        setCapabilities(fetched)
        return fetched
      } catch {
        if (signal.aborted) {
          return cached?.caps ?? UNAVAILABLE_CAPABILITIES
        }
        setCapabilities((prev) => prev ?? UNAVAILABLE_CAPABILITIES)
        return cached?.caps ?? UNAVAILABLE_CAPABILITIES
      }
    },
    [client],
  )

  const finishWithText = useCallback(
    (
      rawText: string,
      providerOverride?: LiveSttEngineId | 'browser' | null,
      options?: { notice?: string | null },
    ) => {
      runIdRef.current += 1
      const cleaned = rawText.trim()
      const anchor = anchorRef.current
      const provider = providerOverride ?? resolvedProviderRef.current
      teardownAll(false)
      setStatus('idle')
      statusRef.current = 'idle'
      setElapsedMs(0)
      setCommittedText('')
      setInterimText('')
      setError(null)
      setErrorHint(null)
      setNotice(options?.notice ?? null)
      if (cleaned) {
        onCommitRef.current(cleaned, {
          selectionStart: anchor.selectionStart,
          selectionEnd: anchor.selectionEnd,
          valueAtStart: anchor.valueAtStart,
          autoSend: prefsRef.current.dictationAutoSend,
          provider,
        })
      }
    },
    [teardownAll],
  )

  const failDictation = useCallback(
    (message: string, hint: string | null = null) => {
      runIdRef.current += 1
      teardownAll(false)
      setStatus('error')
      statusRef.current = 'error'
      setError(message)
      setErrorHint(hint)
      setNotice(null)
      setElapsedMs(0)
    },
    [teardownAll],
  )

  const runHttpFallback = useCallback(
    async (runId: number) => {
      if (fallbackStartedRef.current) return
      fallbackStartedRef.current = true
      stopTimers()
      stopMic()
      if (socketRef.current) {
        socketRef.current.close()
        socketRef.current = null
      }
      const frames = pcmFramesRef.current
      const wasTruncated = fallbackTruncatedRef.current
      if (frames.length === 0) {
        finishWithText('')
        return
      }
      const pcmBase64 = pcm16ToBase64(frames)
      const controller = new AbortController()
      abortRef.current = controller
      let timedOut = false
      const timeoutId = window.setTimeout(() => {
        timedOut = true
        controller.abort()
      }, HTTP_FALLBACK_TIMEOUT_MS)
      const provider = resolvedProviderRef.current
      try {
        const response = await transcribeAudio(
          client,
          {
            pcmBase64,
            sampleRate: LIVE_SAMPLE_RATE,
            sttProvider: provider && provider !== 'browser' ? provider : 'auto',
            sttModel: resolvedModelRef.current,
            language: serverLanguageTag(languageRef.current),
            mode: prefsRef.current.dictationMode,
          },
          controller.signal,
        )
        if (controller.signal.aborted || runIdRef.current !== runId) return
        finishWithText(
          response.text,
          asActiveProvider(response.provider) ?? provider,
          wasTruncated
            ? {
                notice:
                  'A gravação excedeu o limite do fallback HTTP; apenas os primeiros 2 minutos foram transcritos.',
              }
            : undefined,
        )
      } catch (caught) {
        if (runIdRef.current !== runId) return
        if (timedOut) {
          failDictation(
            'A transcrição do ditado excedeu o tempo limite.',
            'Verifique o motor STT em Configurações → Voz.',
          )
          return
        }
        if (controller.signal.aborted) return
        const serverMsg =
          caught instanceof ApiError && caught.serverMessage
            ? caught.serverMessage
            : caught instanceof Error && caught.message
              ? caught.message
              : null
        failDictation(
          serverMsg || 'Não foi possível concluir a transcrição do ditado.',
          'Verifique o motor STT em Configurações → Voz.',
        )
      } finally {
        window.clearTimeout(timeoutId)
      }
    },
    [client, failDictation, finishWithText, stopMic, stopTimers],
  )

  const startElapsedClock = useCallback(() => {
    startedAtRef.current = Date.now()
    setElapsedMs(0)
    if (timerRef.current !== null) window.clearInterval(timerRef.current)
    timerRef.current = window.setInterval(() => {
      const nextElapsed = Date.now() - startedAtRef.current
      setElapsedMs(nextElapsed)
      const limitSeconds = maxDurationSecondsRef.current
      if (
        limitSeconds !== null &&
        limitSeconds > 1 &&
        !autoStopTriggeredRef.current &&
        statusRef.current === 'recording' &&
        nextElapsed >= (limitSeconds - 1) * 1000
      ) {
        autoStopTriggeredRef.current = true
        setNotice('Limite de gravação atingido, finalizando…')
        void stopRef.current()
      }
    }, 250)
  }, [])

  const start = useCallback(
    async (anchor: DictationAnchor = {}) => {
      if (disabledRef.current) return
      if (statusRef.current === 'connecting' || statusRef.current === 'recording' || statusRef.current === 'finalizing') {
        return
      }
      teardownAll(false)
      const runId = runIdRef.current + 1
      runIdRef.current = runId

      anchorRef.current = {
        selectionStart: typeof anchor.selectionStart === 'number' ? anchor.selectionStart : null,
        selectionEnd: typeof anchor.selectionEnd === 'number' ? anchor.selectionEnd : null,
        valueAtStart: typeof anchor.valueAtStart === 'string' ? anchor.valueAtStart : null,
      }
      setError(null)
      setErrorHint(null)
      setNotice(null)
      setCommittedText('')
      setInterimText('')
      setElapsedMs(0)
      setStatus('connecting')
      statusRef.current = 'connecting'

      const currentPrefs = prefsRef.current
      setEffectiveLivePreview(currentPrefs.dictationLivePreview)

      const controller = new AbortController()
      abortRef.current = controller
      const caps = await loadCapabilities(controller.signal)
      if (runIdRef.current !== runId) return

      const browserOk = browserRecognitionSupported()
      let resolved = resolveStt(currentPrefs.stt, caps, browserOk)
      if (!resolved && currentPrefs.stt !== 'browser' && browserOk) {
        resolved = 'browser'
      }

      if (!resolved) {
        failDictation(
          'Nenhum motor de transcrição disponível para ditado.',
          'Instale o Cohere Transcribe 2 Nano em Configurações → Voz.',
        )
        return
      }

      resolvedProviderRef.current = resolved
      setActiveProvider(resolved)

      const startBrowserMode = () => {
        activeModeRef.current = 'browser'
        resolvedProviderRef.current = 'browser'
        setActiveProvider('browser')
        resolvedModelRef.current = null
        setEffectiveLivePreview(true)
        browserFinalPartsRef.current = []
        browserInterimRef.current = ''
        let browserStartFailed = false
        const recognition = new BrowserRecognition(
          {
            onInterim: (text) => {
              if (runIdRef.current !== runId) return
              browserInterimRef.current = text
              setInterimText(text)
            },
            onFinal: (text) => {
              if (runIdRef.current !== runId) return
              if (text) {
                browserFinalPartsRef.current.push(text)
                setCommittedText(browserFinalPartsRef.current.join(' '))
              }
              browserInterimRef.current = ''
              setInterimText('')
            },
            onError: (_code, message) => {
              if (runIdRef.current !== runId) return
              const partialText = combinePreview(
                browserFinalPartsRef.current.join(' '),
                browserInterimRef.current,
              )
              if (partialText) {
                finishWithText(partialText, 'browser', { notice: message })
                return
              }
              browserStartFailed = true
              failDictation(message, 'Configure um motor local em Configurações → Voz.')
            },
          },
          normalizeDictationLanguage(languageRef.current),
        )
        browserRecRef.current = recognition
        recognition.start()
        if (runIdRef.current !== runId || browserStartFailed) return
        setStatus('recording')
        statusRef.current = 'recording'
        startElapsedClock()
      }

      if (resolved === 'browser') {
        startBrowserMode()
        return
      }

      activeModeRef.current = 'server'
      const sttModel = sttModelFor(currentPrefs, caps, resolved)
      resolvedModelRef.current = sttModel
      pcmFramesRef.current = []
      pcmSamplesRef.current = 0
      preOpenFramesRef.current = []
      fallbackStartedRef.current = false
      fallbackTruncatedRef.current = false
      finishRetriedRef.current = false
      httpOnlyModeRef.current = false
      maxDurationSecondsRef.current = null
      autoStopTriggeredRef.current = false

      const scheduleFinalizeSafetyTimeout = (fallbackCommittedText?: string) => {
        if (finalizeTimerRef.current !== null) {
          window.clearTimeout(finalizeTimerRef.current)
        }
        finalizeTimerRef.current = window.setTimeout(() => {
          if (runIdRef.current !== runId || statusRef.current !== 'finalizing') return
          const preserved = fallbackCommittedText?.trim() ?? ''
          if (preserved) {
            finishWithText(preserved, resolvedProviderRef.current, {
              notice: 'Tempo limite de finalização atingido; o texto já transcrito foi preservado.',
            })
          } else if (pcmFramesRef.current.length > 0) {
            void runHttpFallback(runId)
          } else {
            failDictation('A transcrição do ditado excedeu o tempo limite.')
          }
        }, FINALIZE_TIMEOUT_MS)
      }

      const handleServerEvent = (event: DictationServerEvent) => {
        if (runIdRef.current !== runId) return
        if (event.type === 'dictation.ready' || event.type === 'config.updated') {
          const nextProvider = asActiveProvider(event.stt_provider)
          if (nextProvider) {
            resolvedProviderRef.current = nextProvider
            setActiveProvider(nextProvider)
          }
          if (typeof event.effective_live_preview === 'boolean') {
            setEffectiveLivePreview(event.effective_live_preview)
          }
          if (
            event.type === 'dictation.ready' &&
            typeof event.max_duration_seconds === 'number' &&
            Number.isFinite(event.max_duration_seconds) &&
            event.max_duration_seconds > 1
          ) {
            maxDurationSecondsRef.current = event.max_duration_seconds
            if (
              statusRef.current === 'recording' &&
              !autoStopTriggeredRef.current &&
              startedAtRef.current > 0 &&
              Date.now() - startedAtRef.current >= (event.max_duration_seconds - 1) * 1000
            ) {
              autoStopTriggeredRef.current = true
              setNotice('Limite de gravação atingido, finalizando…')
              void stopRef.current()
            }
          }
          return
        }
        if (event.type === 'dictation.partial') {
          if (typeof event.committed_text === 'string') setCommittedText(event.committed_text)
          if (typeof event.interim_text === 'string') setInterimText(event.interim_text)
          else if (typeof event.text === 'string' && typeof event.committed_text !== 'string') {
            setInterimText(event.text)
          }
          return
        }
        if (event.type === 'dictation.final') {
          finishWithText(
            event.text,
            asActiveProvider(event.provider) ?? resolvedProviderRef.current,
            event.truncated
              ? { notice: 'Limite de gravação atingido; o ditado foi finalizado automaticamente.' }
              : undefined,
          )
          return
        }
        if (event.type === 'dictation.cancelled') {
          teardownAll(false)
          setStatus('idle')
          statusRef.current = 'idle'
          setElapsedMs(0)
          setCommittedText('')
          setInterimText('')
          setNotice(null)
          return
        }
        if (event.type === 'dictation.error') {
          if (event.code === 'dictation_limit_exceeded') {
            stopTimers()
            stopMic()
            setStatus('finalizing')
            statusRef.current = 'finalizing'
            setNotice('Limite de gravação atingido, finalizando…')
            scheduleFinalizeSafetyTimeout(event.committed_text)
            return
          }
          if (event.retryable) {
            if (statusRef.current === 'recording') {
              setNotice(event.message || 'Instabilidade momentânea no ditado; gravação mantida.')
              return
            }
            if (statusRef.current === 'finalizing') {
              if (!finishRetriedRef.current && socketRef.current?.isOpen()) {
                finishRetriedRef.current = true
                setNotice(event.message || 'Tentando concluir a transcrição novamente…')
                socketRef.current.finish()
                scheduleFinalizeSafetyTimeout(event.committed_text)
                return
              }
              if (pcmFramesRef.current.length > 0) {
                void runHttpFallback(runId)
                return
              }
            }
          }
          if (typeof event.committed_text === 'string' && event.committed_text.trim()) {
            finishWithText(event.committed_text, resolvedProviderRef.current, {
              notice: event.message || 'Ocorreu um erro ao finalizar; o texto já transcrito foi preservado.',
            })
            return
          }
          failDictation(
            event.message || 'Erro ao transcrever o áudio do ditado.',
            event.hint ?? 'Verifique o motor de voz em Configurações → Voz.',
          )
        }
      }

      const resolvedBaseUrl = (() => {
        if (typeof client.resolveUrl === 'function') {
          const resolvedUrl = client.resolveUrl('/v1/voice/dictate')
          if (/^https?:\/\//i.test(resolvedUrl)) {
            return resolvedUrl.replace(/\/v1\/voice\/dictate$/, '')
          }
        }
        return undefined
      })()

      const socket = connectVoiceDictationSession(handleServerEvent, {
        baseUrl: resolvedBaseUrl,
        csrfToken: client.socketCsrfToken(),
        onStatus: (socketStatus) => {
          if (runIdRef.current !== runId) return
          if (socketStatus === 'open') {
            const queued = preOpenFramesRef.current
            preOpenFramesRef.current = []
            for (const buf of queued) {
              socket?.sendPcmFrame(buf)
            }
          } else if (socketStatus === 'unauthorized') {
            failDictation('Sessão não autorizada para ditado por voz.')
          } else if (socketStatus === 'closed') {
            if (statusRef.current === 'finalizing') {
              void runHttpFallback(runId)
            } else if (statusRef.current === 'recording' && pcmFramesRef.current.length > 0) {
              setStatus('finalizing')
              statusRef.current = 'finalizing'
              void runHttpFallback(runId)
            } else if (statusRef.current === 'connecting' || statusRef.current === 'recording') {
              httpOnlyModeRef.current = true
              socketRef.current = null
              preOpenFramesRef.current = []
              setEffectiveLivePreview(false)
              if (micRef.current && statusRef.current === 'connecting') {
                setStatus('recording')
                statusRef.current = 'recording'
                startElapsedClock()
              }
            }
          }
        },
      })

      if (!socket) {
        if (browserOk) {
          startBrowserMode()
          return
        }
        failDictation('Conexão WebSocket indisponível para ditado por voz.')
        return
      }

      if (!httpOnlyModeRef.current) {
        socketRef.current = socket
        socket.sendConfig({
          stt_provider: resolved,
          stt_model: sttModel,
          language: serverLanguageTag(languageRef.current),
          mode: currentPrefs.dictationMode,
          live_preview: currentPrefs.dictationLivePreview,
          sample_rate: LIVE_SAMPLE_RATE,
        })
      }

      try {
        const mic = await MicCapture.open({
          deviceId: currentPrefs.micDeviceId,
          onFrame: (frame) => {
            if (
              runIdRef.current !== runId ||
              (statusRef.current !== 'recording' && statusRef.current !== 'connecting')
            ) {
              return
            }
            if (pcmSamplesRef.current + frame.length <= MAX_FALLBACK_PCM_SAMPLES) {
              pcmFramesRef.current.push(frame)
              pcmSamplesRef.current += frame.length
            } else {
              fallbackTruncatedRef.current = true
            }
            if (!httpOnlyModeRef.current) {
              const copy = new ArrayBuffer(frame.byteLength)
              new Uint8Array(copy).set(new Uint8Array(frame.buffer, frame.byteOffset, frame.byteLength))
              if (socket.isOpen()) {
                socket.sendPcmFrame(copy)
              } else if (preOpenFramesRef.current.length < MAX_QUEUED_PREOPEN_FRAMES) {
                preOpenFramesRef.current.push(copy)
              }
            }
          },
        })
        if (runIdRef.current !== runId || statusRef.current !== 'connecting') {
          mic.close()
          return
        }
        micRef.current = mic
        setStatus('recording')
        statusRef.current = 'recording'
        startElapsedClock()
      } catch (caught) {
        if (runIdRef.current !== runId) return
        const message =
          caught instanceof MicAccessError
            ? caught.message
            : 'Não foi possível acessar o microfone para ditado.'
        failDictation(message)
      }
    },
    [client, failDictation, finishWithText, loadCapabilities, runHttpFallback, startElapsedClock, stopMic, stopTimers, teardownAll],
  )

  const cancel = useCallback(() => {
    teardownAll(true)
    setStatus('idle')
    statusRef.current = 'idle'
    setElapsedMs(0)
    setCommittedText('')
    setInterimText('')
    setError(null)
    setErrorHint(null)
    setNotice(null)
  }, [teardownAll])

  const stop = useCallback(async () => {
    const current = statusRef.current
    if (current === 'connecting') {
      cancel()
      return
    }
    if (current !== 'recording') return
    const runId = runIdRef.current

    if (activeModeRef.current === 'browser') {
      const text = combinePreview(browserFinalPartsRef.current.join(' '), browserInterimRef.current)
      finishWithText(text, 'browser')
      return
    }

    stopTimers()
    stopMic()
    setStatus('finalizing')
    statusRef.current = 'finalizing'

    const socket = socketRef.current
    if (socket && socket.isOpen()) {
      socket.finish()
      finalizeTimerRef.current = window.setTimeout(() => {
        if (runIdRef.current !== runId || statusRef.current !== 'finalizing') return
        if (pcmFramesRef.current.length > 0) {
          void runHttpFallback(runId)
        } else {
          failDictation('A transcrição do ditado excedeu o tempo limite.')
        }
      }, FINALIZE_TIMEOUT_MS)
      return
    }

    if (socket) {
      socket.close()
      socketRef.current = null
    }
    if (pcmFramesRef.current.length > 0) {
      await runHttpFallback(runId)
    } else {
      finishWithText('')
    }
  }, [cancel, failDictation, finishWithText, runHttpFallback, stopMic, stopTimers])

  useEffect(() => {
    stopRef.current = stop
  }, [stop])

  const dismissError = useCallback(() => {
    setError(null)
    setErrorHint(null)
    if (statusRef.current === 'error') {
      setStatus('idle')
      statusRef.current = 'idle'
    }
  }, [])

  const dismissNotice = useCallback(() => {
    setNotice(null)
  }, [])

  const micLevel = useCallback(() => {
    if (micRef.current) return micRef.current.level
    return statusRef.current === 'recording' ? 0.22 : 0
  }, [])

  const previewText = useMemo(() => combinePreview(committedText, interimText), [committedText, interimText])
  const isActive = status === 'connecting' || status === 'recording' || status === 'finalizing'

  return {
    status,
    isActive,
    elapsedMs,
    committedText,
    interimText,
    previewText,
    error,
    errorHint,
    notice,
    micLevel,
    effectiveLivePreview,
    activeProvider,
    prefs,
    capabilities,
    updatePrefs,
    start,
    stop,
    cancel,
    dismissError,
    dismissNotice,
  }
}
