import type { OrinMobileClient } from './OrinMobileClient';

export interface WebSocketLike {
  readyState: number;
  binaryType?: string;
  onopen: ((event: unknown) => void) | null;
  onmessage: ((event: { data: unknown }) => void) | null;
  onerror: ((event: unknown) => void) | null;
  onclose: ((event: { code?: number; reason?: string }) => void) | null;
  send(data: string | ArrayBuffer | Uint8Array): void;
  close(code?: number, reason?: string): void;
}

export type WebSocketFactory = (url: string) => WebSocketLike;

export interface SessionReadyEvent {
  readonly type: 'session.ready';
  readonly audio_epoch: number;
  readonly conversation_id?: string;
  readonly [key: string]: unknown;
}

export interface AudioClearEvent {
  readonly type: 'audio.clear';
  readonly previous_epoch: number;
  readonly new_epoch: number;
  readonly interrupted_chunk_seq: number;
  readonly played_ms: number;
  readonly truncated_text: string;
  readonly unspoken_text: string;
  readonly system_receipt: string;
  readonly ignored_stale_epoch?: boolean;
}

export interface TtsChunkEvent {
  readonly type: 'tts.chunk';
  readonly audio_epoch: number;
  readonly chunk_seq: number;
  readonly audio_base64?: string;
  readonly text?: string;
  readonly is_final?: boolean;
  readonly [key: string]: unknown;
}

export interface SttProcessingEvent {
  readonly type: 'stt.processing';
  readonly provider?: string;
  readonly audio_ms?: number;
}

export interface SttTranscriptEvent {
  readonly type: 'stt.transcript';
  readonly text: string;
  readonly audio_epoch: number;
  readonly is_end_of_utterance?: boolean;
  readonly provider?: string;
  readonly model_id?: string;
}

export interface SttEmptyEvent {
  readonly type: 'stt.empty';
  readonly audio_epoch: number;
}

export interface SttErrorEvent {
  readonly type: 'stt.error';
  readonly code?: string;
  readonly message?: string;
  readonly retryable?: boolean;
}

export interface VadEchoDiscardedEvent {
  readonly type: 'vad.echo_discarded';
  readonly text: string;
  readonly audio_epoch: number;
}

export interface VadEouWaitEvent {
  readonly type: 'vad.eou_wait';
  readonly is_end_of_utterance: false;
  readonly required_silence_ms: number;
  readonly silence_ms: number;
  readonly detected_hold_marker?: string | null;
  readonly partial_text?: string;
  readonly audio_epoch: number;
}

export interface PlaybackAckEvent {
  readonly type: 'playback.ack';
  readonly chunk_seq: number;
  readonly played_ms: number;
}

export type LiveVoiceServerEvent =
  | SessionReadyEvent
  | AudioClearEvent
  | TtsChunkEvent
  | SttProcessingEvent
  | SttTranscriptEvent
  | SttEmptyEvent
  | SttErrorEvent
  | VadEchoDiscardedEvent
  | VadEouWaitEvent
  | PlaybackAckEvent
  | { readonly type: string; readonly [key: string]: unknown };

export interface LiveVoiceSocketHandlers {
  readonly onOpen?: () => void;
  readonly onClose?: (info: { code?: number; reason?: string }) => void;
  readonly onError?: (error: unknown) => void;
  readonly onEvent?: (event: LiveVoiceServerEvent) => void;
  readonly onSessionReady?: (event: SessionReadyEvent) => void;
  readonly onAudioClear?: (event: AudioClearEvent) => void;
  readonly onTtsChunk?: (event: TtsChunkEvent) => void;
  readonly onSttProcessing?: (event: SttProcessingEvent) => void;
  readonly onSttTranscript?: (event: SttTranscriptEvent) => void;
  readonly onSttEmpty?: (event: SttEmptyEvent) => void;
  readonly onSttError?: (event: SttErrorEvent) => void;
  readonly onVadEchoDiscarded?: (event: VadEchoDiscardedEvent) => void;
  readonly onVadEouWait?: (event: VadEouWaitEvent) => void;
}

export interface LiveVoiceSocketOptions {
  readonly client: OrinMobileClient;
  readonly conversationId: string;
  readonly handlers?: LiveVoiceSocketHandlers;
  readonly webSocketFactory?: WebSocketFactory;
}

const WS_OPEN = 1;

function toWebSocketBaseUrl(httpUrl: string): string {
  if (httpUrl.startsWith('https://')) {
    return `wss://${httpUrl.slice('https://'.length)}`;
  }
  if (httpUrl.startsWith('http://')) {
    return `ws://${httpUrl.slice('http://'.length)}`;
  }
  return httpUrl;
}

const defaultWebSocketFactory: WebSocketFactory = (url: string) =>
  new WebSocket(url) as unknown as WebSocketLike;

/**
 * Native Live Voice WebSocket client (`WS /v1/conversations/{id}/live?ticket=...`).
 * Obtains a `ws.live_voice` stream ticket, tracks `audio_epoch`, streams binary PCM frames,
 * and sends `barge_in` with the exact backend `"epoch"` field.
 */
export class LiveVoiceSocket {
  private readonly client: OrinMobileClient;
  private readonly conversationId: string;
  private readonly handlers: LiveVoiceSocketHandlers;
  private readonly wsFactory: WebSocketFactory;

  private ws: WebSocketLike | null = null;
  private audioEpoch = 0;
  private lastChunkSeq = 0;
  private lastPlayedMs = 0;

  constructor(options: LiveVoiceSocketOptions) {
    this.client = options.client;
    this.conversationId = options.conversationId;
    this.handlers = options.handlers ?? {};
    this.wsFactory = options.webSocketFactory ?? defaultWebSocketFactory;
  }

  getAudioEpoch(): number {
    return this.audioEpoch;
  }

  isOpen(): boolean {
    return this.ws !== null && this.ws.readyState === WS_OPEN;
  }

  async connect(): Promise<void> {
    const { ticket } = await this.client.issueStreamTicket('ws.live_voice');
    const wsBase = toWebSocketBaseUrl(this.client.serverUrl);
    const url = `${wsBase}/v1/conversations/${encodeURIComponent(this.conversationId)}/live?ticket=${encodeURIComponent(ticket)}`;

    const socket = this.wsFactory(url);
    socket.binaryType = 'arraybuffer';
    this.ws = socket;

    socket.onopen = () => {
      this.handlers.onOpen?.();
    };

    socket.onmessage = (event) => {
      this.handleRawMessage(event.data);
    };

    socket.onerror = (error) => {
      this.handlers.onError?.(error);
    };

    socket.onclose = (info) => {
      this.handlers.onClose?.(info);
    };
  }

  disconnect(code = 1000, reason = 'client_closed'): void {
    if (this.ws) {
      this.ws.close(code, reason);
      this.ws = null;
    }
  }

  sendPcmFrame(pcmBytes: Uint8Array | ArrayBuffer): void {
    const socket = this.requireOpenSocket();
    socket.send(pcmBytes);
  }

  sendSpeechEnd(options?: {
    sampleRate?: number;
    silenceMs?: number;
    transcriptHint?: string;
    pcmBase64?: string;
    strongBargeInEnergy?: boolean;
  }): void {
    const payload: Record<string, unknown> = {
      type: 'audio_speech_end',
      sample_rate: options?.sampleRate ?? 16000,
    };
    if (typeof options?.silenceMs === 'number') payload.silence_ms = options.silenceMs;
    if (options?.transcriptHint) payload.transcript_hint = options.transcriptHint;
    if (options?.pcmBase64) payload.pcm_base64 = options.pcmBase64;
    if (typeof options?.strongBargeInEnergy === 'boolean') {
      payload.strong_barge_in_energy = options.strongBargeInEnergy;
    }
    this.sendJson(payload);
  }

  sendSpeakText(text: string, options?: { voice?: string; language?: string }): void {
    this.sendJson({
      type: 'speak_text',
      text,
      ...(options?.voice ? { voice: options.voice } : {}),
      ...(options?.language ? { language: options.language } : {}),
    });
  }

  sendPlaybackProgress(chunkSeq: number, playedMs: number): void {
    this.lastChunkSeq = chunkSeq;
    this.lastPlayedMs = playedMs;
    this.sendJson({
      type: 'playback_progress',
      chunk_seq: chunkSeq,
      played_ms: playedMs,
    });
  }

  /**
   * Sends `barge_in` using the exact backend contract field `"epoch"` (`m2`).
   */
  sendBargeIn(options?: { chunkSeq?: number; playedMs?: number; epoch?: number }): void {
    this.sendJson({
      type: 'barge_in',
      epoch: options?.epoch ?? this.audioEpoch,
      chunk_seq: options?.chunkSeq ?? this.lastChunkSeq,
      played_ms: options?.playedMs ?? this.lastPlayedMs,
    });
  }

  private requireOpenSocket(): WebSocketLike {
    if (!this.ws || this.ws.readyState !== WS_OPEN) {
      throw new Error('LiveVoiceSocket is not connected');
    }
    return this.ws;
  }

  private sendJson(payload: Record<string, unknown>): void {
    const socket = this.requireOpenSocket();
    socket.send(JSON.stringify(payload));
  }

  private handleRawMessage(raw: unknown): void {
    if (typeof raw !== 'string') {
      return;
    }
    let parsed: LiveVoiceServerEvent;
    try {
      parsed = JSON.parse(raw) as LiveVoiceServerEvent;
    } catch {
      return;
    }
    if (!parsed || typeof parsed.type !== 'string') {
      return;
    }

    switch (parsed.type) {
      case 'session.ready': {
        const ev = parsed as SessionReadyEvent;
        if (typeof ev.audio_epoch === 'number') {
          this.audioEpoch = ev.audio_epoch;
        }
        this.handlers.onSessionReady?.(ev);
        break;
      }
      case 'audio.clear': {
        const ev = parsed as AudioClearEvent;
        if (typeof ev.new_epoch === 'number') {
          this.audioEpoch = ev.new_epoch;
        }
        this.lastChunkSeq = 0;
        this.lastPlayedMs = 0;
        this.handlers.onAudioClear?.(ev);
        break;
      }
      case 'tts.chunk': {
        const ev = parsed as TtsChunkEvent;
        if (typeof ev.audio_epoch === 'number') {
          this.audioEpoch = ev.audio_epoch;
        }
        if (typeof ev.chunk_seq === 'number') {
          this.lastChunkSeq = ev.chunk_seq;
        }
        this.handlers.onTtsChunk?.(ev);
        break;
      }
      case 'stt.processing':
        this.handlers.onSttProcessing?.(parsed as SttProcessingEvent);
        break;
      case 'stt.transcript': {
        const ev = parsed as SttTranscriptEvent;
        if (typeof ev.audio_epoch === 'number') {
          this.audioEpoch = ev.audio_epoch;
        }
        this.handlers.onSttTranscript?.(ev);
        break;
      }
      case 'stt.empty': {
        const ev = parsed as SttEmptyEvent;
        if (typeof ev.audio_epoch === 'number') {
          this.audioEpoch = ev.audio_epoch;
        }
        this.handlers.onSttEmpty?.(ev);
        break;
      }
      case 'stt.error':
        this.handlers.onSttError?.(parsed as SttErrorEvent);
        break;
      case 'vad.echo_discarded': {
        const ev = parsed as VadEchoDiscardedEvent;
        if (typeof ev.audio_epoch === 'number') {
          this.audioEpoch = ev.audio_epoch;
        }
        this.handlers.onVadEchoDiscarded?.(ev);
        break;
      }
      case 'vad.eou_wait': {
        const ev = parsed as VadEouWaitEvent;
        if (typeof ev.audio_epoch === 'number') {
          this.audioEpoch = ev.audio_epoch;
        }
        this.handlers.onVadEouWait?.(ev);
        break;
      }
      default:
        break;
    }

    this.handlers.onEvent?.(parsed);
  }
}
