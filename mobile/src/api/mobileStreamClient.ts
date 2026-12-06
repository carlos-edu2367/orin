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

export interface XhrSseOptions {
  readonly url: string;
  readonly headers?: Readonly<Record<string, string>>;
  readonly signal?: AbortSignal;
  readonly onOpen?: () => void;
  /** Return `true` to close the stream early (e.g. turn finished). */
  readonly onFrame: (frame: SseFrame) => boolean | void;
}

export class XhrHttpError extends Error {
  readonly status: number;
  readonly responseText: string;

  constructor(status: number, responseText: string) {
    super(`SSE stream failed with HTTP ${status}`);
    this.name = 'XhrHttpError';
    this.status = status;
    this.responseText = responseText;
  }
}

/**
 * Progressive SSE client built on `XMLHttpRequest` for React Native (Android/iOS/Hermes),
 * where `fetch()` does not expose `response.body.getReader()` and `response.text()` would
 * block until the server's 15-minute SSE timeout closes the socket.
 */
export function streamSseOverXhr(options: XhrSseOptions): Promise<void> {
  const XhrCtor = (
    globalThis as unknown as { XMLHttpRequest?: new () => XMLHttpRequest }
  ).XMLHttpRequest;
  if (typeof XhrCtor !== 'function') {
    return Promise.reject(new Error('XMLHttpRequest is unavailable'));
  }

  return new Promise<void>((resolve, reject) => {
    if (options.signal?.aborted) {
      resolve();
      return;
    }

    const xhr = new XhrCtor();
    const parser = new SseFrameParser();
    let lastOffset = 0;
    let opened = false;
    let settled = false;
    let stoppedByCaller = false;

    const cleanup = () => {
      if (options.signal) {
        options.signal.removeEventListener('abort', handleAbort);
      }
      xhr.onreadystatechange = null;
      xhr.onprogress = null;
      xhr.onload = null;
      xhr.onerror = null;
      xhr.onabort = null;
    };

    const finishResolve = () => {
      if (settled) return;
      settled = true;
      cleanup();
      resolve();
    };

    const finishReject = (err: unknown) => {
      if (settled) return;
      settled = true;
      cleanup();
      reject(err);
    };

    const handleAbort = () => {
      stoppedByCaller = true;
      try {
        xhr.abort();
      } catch {
        // Ignore abort errors on already-closed XHR.
      }
      finishResolve();
    };

    const processDelta = () => {
      if (settled || stoppedByCaller) return;
      if (xhr.status >= 400) return;
      const text = typeof xhr.responseText === 'string' ? xhr.responseText : '';
      if (text.length <= lastOffset) return;
      const chunk = text.slice(lastOffset);
      lastOffset = text.length;
      const frames = parser.feed(chunk);
      for (const frame of frames) {
        const shouldStop = options.onFrame(frame);
        if (shouldStop === true) {
          stoppedByCaller = true;
          try {
            xhr.abort();
          } catch {
            // Ignore abort errors.
          }
          finishResolve();
          return;
        }
      }
    };

    if (options.signal) {
      options.signal.addEventListener('abort', handleAbort);
    }

    xhr.open('GET', options.url, true);
    try {
      xhr.responseType = 'text';
    } catch {
      // Some minimal test XHR mocks do not allow setting responseType.
    }
    if (options.headers) {
      for (const [key, value] of Object.entries(options.headers)) {
        xhr.setRequestHeader(key, value);
      }
    }

    xhr.onreadystatechange = () => {
      if (settled || stoppedByCaller) return;
      if (xhr.readyState >= 2 && !opened) {
        if (xhr.status >= 200 && xhr.status < 300) {
          opened = true;
          options.onOpen?.();
        } else if (xhr.readyState === 4 && xhr.status >= 400) {
          finishReject(new XhrHttpError(xhr.status, xhr.responseText || ''));
          return;
        }
      }
      if (xhr.readyState === 3 || xhr.readyState === 4) {
        processDelta();
      }
    };

    xhr.onprogress = () => {
      processDelta();
    };

    xhr.onload = () => {
      if (settled) return;
      if (xhr.status >= 400) {
        finishReject(new XhrHttpError(xhr.status, xhr.responseText || ''));
        return;
      }
      processDelta();
      finishResolve();
    };

    xhr.onerror = () => {
      if (settled || stoppedByCaller || options.signal?.aborted) {
        finishResolve();
        return;
      }
      finishReject(new Error(`SSE stream network error (status ${xhr.status || 0})`));
    };

    xhr.onabort = () => {
      finishResolve();
    };

    try {
      xhr.send();
    } catch (err) {
      finishReject(err);
    }
  });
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
  private readonly hasCustomFetch: boolean;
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
    this.hasCustomFetch = typeof options.fetchImpl === 'function';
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
        'Cache-Control': 'no-cache',
        'Accept-Encoding': 'identity',
      };
      if (this.lastEventId) {
        headers['Last-Event-ID'] = this.lastEventId;
      }

      const canUseXhr =
        !this.hasCustomFetch &&
        typeof (globalThis as unknown as { XMLHttpRequest?: unknown }).XMLHttpRequest === 'function';

      if (canUseXhr) {
        await streamSseOverXhr({
          url: streamUrl,
          headers,
          signal: controller.signal,
          onOpen: () => {
            this.attempt = 0;
            this.onStatusChange?.('connected');
          },
          onFrame: (frame) => {
            this.dispatchFrames([frame]);
            return !this.running;
          },
        });
      } else {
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
