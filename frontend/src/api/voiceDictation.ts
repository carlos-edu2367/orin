import type { ApiClient } from './client'

export type DictationTranscriptMode = 'clean' | 'verbatim'

export type TranscribeAudioInput = {
  pcmBase64: string
  sampleRate?: number
  sttProvider?: string
  sttModel?: string | null
  language?: string
  mode?: DictationTranscriptMode
}

export type TranscribeAudioResponse = {
  text: string
  durationMs: number
  provider: string
  modelId: string
  mode: DictationTranscriptMode
}

export type DictationSocketStatus = 'connecting' | 'open' | 'closed' | 'unauthorized'

export type DictationSocketConfig = {
  stt_provider?: string
  stt_model?: string | null
  language?: string
  mode?: DictationTranscriptMode
  live_preview?: boolean
  sample_rate?: number
}

export type DictationServerEvent =
  | {
      type: 'dictation.ready'
      session_key?: string
      stt_provider?: string
      stt_model?: string
      live_preview?: boolean
      effective_live_preview?: boolean
      max_duration_seconds?: number
    }
  | {
      type: 'config.updated'
      stt_provider?: string
      stt_model?: string
      language?: string
      mode?: DictationTranscriptMode
      live_preview?: boolean
      effective_live_preview?: boolean
      sample_rate?: number
    }
  | {
      type: 'dictation.partial'
      committed_text?: string
      interim_text?: string
      text?: string
      audio_ms?: number
    }
  | {
      type: 'dictation.final'
      text: string
      committed_text?: string
      duration_ms?: number
      provider?: string
      model_id?: string
      mode?: DictationTranscriptMode
      truncated?: boolean
    }
  | {
      type: 'dictation.cancelled'
    }
  | {
      type: 'dictation.error'
      code?: string
      message: string
      hint?: string
      retryable?: boolean
      committed_text?: string
      max_duration_seconds?: number
    }
  | {
      type: 'pong'
    }

export type VoiceDictationSocketHandle = {
  sendConfig: (config: DictationSocketConfig) => boolean
  sendPcmFrame: (buffer: ArrayBuffer) => boolean
  finish: () => boolean
  cancel: () => boolean
  ping: () => boolean
  close: () => void
  isOpen: () => boolean
}

export type VoiceDictationSocketOptions = {
  baseUrl?: string
  csrfToken?: string
  onStatus?: (status: DictationSocketStatus) => void
}

function record(value: unknown): Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

export function transcribeAudio(
  client: ApiClient,
  input: TranscribeAudioInput,
  signal?: AbortSignal,
): Promise<TranscribeAudioResponse> {
  return client.request({
    path: '/v1/live-voice/transcribe',
    method: 'POST',
    signal,
    intent: client.createMutationIntent(),
    body: {
      pcm_base64: input.pcmBase64,
      sample_rate: input.sampleRate ?? 16000,
      stt_provider: input.sttProvider ?? 'auto',
      stt_model: input.sttModel ?? null,
      language: input.language ?? 'auto',
      mode: input.mode ?? 'clean',
    },
    parse: (value) => {
      const data = record(value)
      return {
        text: typeof data.text === 'string' ? data.text : '',
        durationMs: typeof data.duration_ms === 'number' && Number.isFinite(data.duration_ms) ? data.duration_ms : 0,
        provider: typeof data.provider === 'string' ? data.provider : '',
        modelId: typeof data.model_id === 'string' ? data.model_id : '',
        mode: data.mode === 'verbatim' ? 'verbatim' : 'clean',
      }
    },
  })
}

function buildDictationSocketUrl(baseUrl?: string, csrfToken?: string): string {
  const query = csrfToken ? `?csrf=${encodeURIComponent(csrfToken)}` : ''
  const path = `/v1/voice/dictate${query}`
  const trimmed = baseUrl?.trim()
  if (trimmed) {
    try {
      const parsed = new URL(trimmed, window.location.href)
      const proto = parsed.protocol === 'https:' || parsed.protocol === 'wss:' ? 'wss:' : 'ws:'
      const basePath = parsed.pathname.replace(/\/$/, '')
      return `${proto}//${parsed.host}${basePath}${path}`
    } catch {
      // Fall back to current window origin
    }
  }
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${proto}//${window.location.host}${path}`
}

export function connectVoiceDictationSession(
  onEvent: (event: DictationServerEvent) => void,
  options: VoiceDictationSocketOptions = {},
): VoiceDictationSocketHandle | null {
  if (typeof window === 'undefined' || typeof window.WebSocket === 'undefined') {
    return null
  }
  const url = buildDictationSocketUrl(options.baseUrl, options.csrfToken)
  let ws: WebSocket | null = null
  let pendingConfig: DictationSocketConfig | null = null

  try {
    ws = new window.WebSocket(url)
    ws.binaryType = 'arraybuffer'
    options.onStatus?.('connecting')
    ws.onopen = () => {
      if (pendingConfig && ws && ws.readyState === window.WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: 'config', ...pendingConfig }))
        pendingConfig = null
      }
      options.onStatus?.('open')
    }
    ws.onclose = (event) => {
      options.onStatus?.(event.code === 4401 ? 'unauthorized' : 'closed')
    }
    ws.onmessage = (msg) => {
      if (typeof msg.data !== 'string') return
      try {
        const parsed = JSON.parse(msg.data) as DictationServerEvent
        if (parsed && typeof parsed.type === 'string') {
          onEvent(parsed)
        }
      } catch {
        // Ignore malformed frames
      }
    }
  } catch {
    return null
  }

  const isOpen = () => Boolean(ws && ws.readyState === window.WebSocket.OPEN)
  const sendJson = (payload: Record<string, unknown>): boolean => {
    if (ws && isOpen()) {
      ws.send(JSON.stringify(payload))
      return true
    }
    return false
  }

  return {
    sendConfig: (config) => {
      pendingConfig = { ...(pendingConfig ?? {}), ...config }
      return sendJson({ type: 'config', ...config })
    },
    sendPcmFrame: (buffer) => {
      if (ws && isOpen()) {
        ws.send(buffer)
        return true
      }
      return false
    },
    finish: () => sendJson({ type: 'dictation.finish' }),
    cancel: () => sendJson({ type: 'dictation.cancel' }),
    ping: () => sendJson({ type: 'ping' }),
    isOpen,
    close: () => {
      try {
        ws?.close()
      } catch {
        // Ignore close errors
      }
    },
  }
}
