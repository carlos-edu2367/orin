import type { FetchLike, OrinMobileClient } from './OrinMobileClient';

export interface SseFrame {
  readonly id: string | null;
  readonly event: string;
  readonly data: string;
  readonly parsedData: unknown;
}

export class SseFrameParser {
  private buffer = '';
  private currentId: string | null = null;
  private currentEvent = 'message';
  private dataLines: string[] = [];

  feed(chunk: string): SseFrame[] {
    this.buffer += chunk.replace(/\r\n/g, '\n');
    const frames: SseFrame[] = [];

    let newlineIdx = this.buffer.indexOf('\n');
    while (newlineIdx !== -1) {
      const line = this.buffer.slice(0, newlineIdx);
      this.buffer = this.buffer.slice(newlineIdx + 1);

      if (line === '') {
        if (this.dataLines.length > 0 || this.currentId !== null) {
          const rawData = this.dataLines.join('\n');
          let parsedData: unknown = rawData;
          if (rawData) {
            try {
              parsedData = JSON.parse(rawData);
            } catch {
              parsedData = rawData;
            }
          }
          frames.push({
            id: this.currentId,
            event: this.currentEvent || 'message',
            data: rawData,
            parsedData,
          });
        }
        this.currentId = null;
        this.currentEvent = 'message';
        this.dataLines = [];
      } else if (!line.startsWith(':')) {
        const colonIdx = line.indexOf(':');
        const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
        let value = colonIdx === -1 ? '' : line.slice(colonIdx + 1);
        if (value.startsWith(' ')) {
          value = value.slice(1);
        }
        if (field === 'id') {
          this.currentId = value;
        } else if (field === 'event') {
          this.currentEvent = value;
        } else if (field === 'data') {
          this.dataLines.push(value);
        }
      }

      newlineIdx = this.buffer.indexOf('\n');
    }

    return frames;
  }

  reset(): void {
    this.buffer = '';
    this.currentId = null;
    this.currentEvent = 'message';
    this.dataLines = [];
  }
}

export function computeBackoffMs(
  attempt: number,
  options: { baseMs?: number; maxMs?: number; random?: () => number } = {},
): number {
  const baseMs = options.baseMs ?? 1000;
  const maxMs = options.maxMs ?? 30_000;
  const rand = options.random ?? Math.random;
  const exp = Math.min(maxMs, baseMs * Math.pow(2, Math.max(0, attempt)));
  const jitter = Math.floor(rand() * Math.min(1000, exp * 0.3));
  return Math.min(maxMs, exp + jitter);
}

export interface MobileStreamClientOptions {
  readonly client: OrinMobileClient;
  readonly onEvent: (frame: SseFrame) => void;
  readonly onStatusChange?: (status: 'connecting' | 'connected' | 'reconnecting' | 'stopped') => void;
  readonly onError?: (error: unknown) => void;
  readonly initialLastEventId?: string | null;
  readonly fetchImpl?: FetchLike;
  readonly baseBackoffMs?: number;
  readonly maxBackoffMs?: number;
  readonly random?: () => number;
}

/**
 * Connects to `GET /v1/events/mobile-stream` using a short-lived `sse.mobile` stream ticket,
 * sends `Last-Event-ID` on reconnect, parses SSE frames, and applies exponential backoff with jitter.
 */
export class MobileStreamClient {
  private readonly client: OrinMobileClient;
  private readonly onEvent: (frame: SseFrame) => void;
  private readonly onStatusChange?: (
    status: 'connecting' | 'connected' | 'reconnecting' | 'stopped',
  ) => void;
  private readonly onError?: (error: unknown) => void;
  private readonly fetchImpl: FetchLike;
  private readonly baseBackoffMs: number;
  private readonly maxBackoffMs: number;
  private readonly random: () => number;

  private lastEventId: string | null;
  private running = false;
  private attempt = 0;
  private abortController: AbortController | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;

  constructor(options: MobileStreamClientOptions) {
    this.client = options.client;
    this.onEvent = options.onEvent;
    this.onStatusChange = options.onStatusChange;
    this.onError = options.onError;
    this.lastEventId = options.initialLastEventId ?? null;
    this.fetchImpl = options.fetchImpl ?? ((input, init) => fetch(input, init));
    this.baseBackoffMs = options.baseBackoffMs ?? 1000;
    this.maxBackoffMs = options.maxBackoffMs ?? 30_000;
    this.random = options.random ?? Math.random;
  }

  getLastEventId(): string | null {
    return this.lastEventId;
  }

  start(): void {
    if (this.running) return;
    this.running = true;
    this.attempt = 0;
    void this.connectOnce();
  }

  stop(): void {
    this.running = false;
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.abortController) {
      this.abortController.abort();
      this.abortController = null;
    }
    this.onStatusChange?.('stopped');
  }

  private scheduleReconnect(): void {
    if (!this.running) return;
    const delayMs = computeBackoffMs(this.attempt, {
      baseMs: this.baseBackoffMs,
      maxMs: this.maxBackoffMs,
      random: this.random,
    });
    this.attempt += 1;
    this.onStatusChange?.('reconnecting');
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      if (this.running) {
        void this.connectOnce();
      }
    }, delayMs);
  }

  async connectOnce(): Promise<void> {
    if (!this.running) return;
    this.onStatusChange?.('connecting');
    const controller = new AbortController();
    this.abortController = controller;

    try {
      const { ticket } = await this.client.issueStreamTicket('sse.mobile');
      if (!this.running || controller.signal.aborted) return;

      const streamUrl = `${this.client.serverUrl}/v1/events/mobile-stream?ticket=${encodeURIComponent(ticket)}`;
      const headers: Record<string, string> = {
        Accept: 'text/event-stream',
      };
      if (this.lastEventId) {
        headers['Last-Event-ID'] = this.lastEventId;
      }

      const response = await this.fetchImpl(streamUrl, {
        method: 'GET',
        headers,
        signal: controller.signal,
      });

      if (!response.ok) {
        throw new Error(`Mobile stream failed with HTTP ${response.status}`);
      }

      this.attempt = 0;
      this.onStatusChange?.('connected');

      const parser = new SseFrameParser();
      const streamable = response as Response & {
        body?: { getReader?: () => { read(): Promise<{ value?: Uint8Array; done: boolean }> } } | null;
      };
      if (streamable.body && typeof streamable.body.getReader === 'function') {
        const reader = streamable.body.getReader();
        const DecoderCtor = (
          globalThis as unknown as {
            TextDecoder?: new () => { decode(input: Uint8Array, opts?: { stream?: boolean }): string };
          }
        ).TextDecoder;
        const decoder = DecoderCtor ? new DecoderCtor() : null;
        while (this.running && !controller.signal.aborted) {
          const { value, done } = await reader.read();
          if (done) break;
          if (value) {
            const text = decoder
              ? decoder.decode(value, { stream: true })
              : String.fromCharCode(...Array.from(value));
            this.dispatchFrames(parser.feed(text));
          }
        }
      } else if (typeof response.text === 'function') {
        const text = await response.text();
        this.dispatchFrames(parser.feed(text));
      }

      if (this.running && !controller.signal.aborted) {
        this.scheduleReconnect();
      }
    } catch (error) {
      if (!this.running || controller.signal.aborted) return;
      this.onError?.(error);
      this.scheduleReconnect();
    }
  }

  private dispatchFrames(frames: SseFrame[]): void {
    for (const frame of frames) {
      if (frame.id) {
        this.lastEventId = frame.id;
      }
      this.onEvent(frame);
    }
  }
}
