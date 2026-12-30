import { ApiError, invalidResponseError, parseApiErrorResponse } from './errors'
import { readBrowserSessionBootstrap } from './browserSession'
import { getSessionCsrf, notifyUnauthenticated } from './session'

export type MutationIntent = Readonly<{ idempotencyKey: string }>

type ApiClientOptions = {
  baseUrl?: string
  bearerToken?: string
  csrfToken?: string | (() => string | undefined)
  onUnauthenticated?: () => void
  fetchImpl?: typeof fetch
  maxAttempts?: number
  retryDelayMs?: number
  createIdempotencyKey?: () => string
}

type BrowserApiClientOptions = Pick<ApiClientOptions, 'baseUrl' | 'fetchImpl'>

type RequestOptions<T> = {
  path: string
  query?: Record<string, string | number | boolean | null | undefined>
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
  headers?: Record<string, string>
  expectedStatus?: number
  body?: unknown
  intent?: MutationIntent
  signal?: AbortSignal
  timeoutMs?: number
  parse: (value: unknown) => T
}

export type StreamRequestOptions = {
  path: string
  method?: 'GET' | 'POST'
  body?: unknown
  signal?: AbortSignal
}

const BROWSER_DEFAULT_CACHE_SCOPE_BY_FETCH = new WeakMap<typeof fetch, object>()

export class ApiClient {
  private readonly baseUrl: string
  private readonly bearerToken?: string
  private readonly csrfSource?: string | (() => string | undefined)
  private readonly onUnauthenticated?: () => void
  private readonly fetchImpl: typeof fetch
  private readonly maxAttempts: number
  private readonly retryDelayMs: number
  private readonly createKey: () => string
  private readonly cacheScopeObj: object

  constructor(options: ApiClientOptions = {}, cacheScope?: object) {
    this.baseUrl = options.baseUrl?.replace(/\/$/, '') ?? ''
    this.bearerToken = options.bearerToken
    this.csrfSource = options.csrfToken
    this.onUnauthenticated = options.onUnauthenticated
    this.fetchImpl = options.fetchImpl ?? fetch
    this.maxAttempts = Math.max(1, Math.min(options.maxAttempts ?? 2, 3))
    this.retryDelayMs = Math.max(0, options.retryDelayMs ?? 250)
    this.createKey = options.createIdempotencyKey ?? defaultIdempotencyKey
    this.cacheScopeObj = cacheScope ?? this
  }

  /**
   * Stable object key identifying the in-memory cache scope for this client.
   * Clients created via `createBrowserApiClient()` without custom `baseUrl` or
   * `fetchImpl` share a scope bound to the active `globalThis.fetch` so
   * remounted views reuse cached snapshots while custom/test clients stay isolated.
   */
  cacheScope(): object {
    return this.cacheScopeObj
  }

  private csrf(): string | undefined {
    return typeof this.csrfSource === 'function' ? this.csrfSource() : this.csrfSource
  }

  /** A WebSocket cannot carry the CSRF header, so the live voice socket sends it in the query string. */
  socketCsrfToken(): string | undefined {
    return this.csrf()
  }

  /** True when the client authenticates via an explicit Authorization Bearer header (PAT). */
  hasCustomAuthHeader(): boolean {
    return Boolean(this.bearerToken)
  }

  /** Build a validated same-origin or configured-base API URL for EventSource/downloads. */
  resolveUrl(path: string, query?: Record<string, string | number | boolean | null | undefined>): string {
    return this.safeUrl(path, query)
  }

  createMutationIntent(): MutationIntent {
    return Object.freeze({ idempotencyKey: this.createKey() })
  }

  async request<T>(options: RequestOptions<T>): Promise<T> {
    const method = options.method ?? 'GET'
    const url = this.safeUrl(options.path, options.query)
    const headers = new Headers({ Accept: 'application/json' })
    if (options.body !== undefined) headers.set('Content-Type', 'application/json')
    if (options.headers) {
      for (const [key, value] of Object.entries(options.headers)) {
        headers.set(key, value)
      }
    }
    if (this.bearerToken) headers.set('Authorization', `Bearer ${this.bearerToken}`)
    const csrfToken = this.csrf()
    if (csrfToken && method !== 'GET') headers.set('X-CSRF-Token', csrfToken)
    if (options.intent) headers.set('Idempotency-Key', options.intent.idempotencyKey)

    for (let attempt = 1; attempt <= this.maxAttempts; attempt += 1) {
      if (options.signal?.aborted) throw abortError()
      const useTimeout = typeof options.timeoutMs === 'number' && Number.isFinite(options.timeoutMs) && options.timeoutMs > 0
      let timeoutController: AbortController | null = null
      let timeoutHandle: ReturnType<typeof globalThis.setTimeout> | null = null
      let timedOut = false
      let onCallerAbort: (() => void) | null = null
      let effectiveSignal = options.signal
      if (useTimeout) {
        timeoutController = new AbortController()
        effectiveSignal = timeoutController.signal
        if (options.signal) {
          onCallerAbort = () => timeoutController?.abort()
          options.signal.addEventListener('abort', onCallerAbort, { once: true })
        }
        timeoutHandle = globalThis.setTimeout(() => {
          timedOut = true
          timeoutController?.abort()
        }, options.timeoutMs)
      }
      const clearTimeoutResources = () => {
        if (timeoutHandle !== null) {
          globalThis.clearTimeout(timeoutHandle)
          timeoutHandle = null
        }
        if (options.signal && onCallerAbort) {
          options.signal.removeEventListener('abort', onCallerAbort)
          onCallerAbort = null
        }
      }
      try {
        const response = await this.fetchImpl.call(globalThis, url, {
          method,
          headers,
          credentials: 'same-origin',
          body: options.body === undefined ? undefined : JSON.stringify(options.body),
          signal: effectiveSignal,
        })
        if (!response.ok || (options.expectedStatus !== undefined && response.status !== options.expectedStatus)) {
          if (response.status === 401) this.onUnauthenticated?.()
          const error = await parseApiErrorResponse(response)
          clearTimeoutResources()
          if (error.retryable && attempt < this.maxAttempts) {
            await delay(this.retryDelayMs, options.signal)
            continue
          }
          throw error
        }

        let body: unknown
        try {
          // A 204 has no body by definition; parsing one would only fail.
          body = response.status === 204 ? undefined : await response.json()
          clearTimeoutResources()
          return options.parse(body)
        } catch (error) {
          clearTimeoutResources()
          if (error instanceof ApiError) throw error
          if (timedOut && !options.signal?.aborted) {
            throw new ApiError({
              status: 0,
              code: 'request_timeout',
              category: 'INDETERMINATE',
              messageKey: 'request_timeout',
              retryable: true,
            })
          }
          if (options.signal?.aborted) throw abortError()
          throw invalidResponseError()
        }
      } catch (error) {
        clearTimeoutResources()
        if (error instanceof ApiError) throw error
        if (options.signal?.aborted) throw abortError()
        if (timedOut) {
          if (attempt < this.maxAttempts) {
            await delay(this.retryDelayMs, options.signal)
            continue
          }
          throw new ApiError({
            status: 0,
            code: 'request_timeout',
            category: 'INDETERMINATE',
            messageKey: 'request_timeout',
            retryable: true,
          })
        }
        if (attempt < this.maxAttempts) {
          await delay(this.retryDelayMs, options.signal)
          continue
        }
        throw new ApiError({
          status: 0,
          code: 'network_error',
          category: 'INDETERMINATE',
          messageKey: 'network_error',
          retryable: true,
        })
      }
    }
    throw invalidResponseError()
  }

  async upload<T>(options: { path: string; method?: 'POST' | 'PATCH' | 'PUT'; body: FormData; expectedStatus?: number; parse: (value: unknown) => T }): Promise<T> {
    // No Content-Type header is set here: the browser must generate the
    // multipart boundary itself from the FormData body.
    const url = this.safeUrl(options.path)
    const headers = new Headers({ Accept: 'application/json' })
    if (this.bearerToken) headers.set('Authorization', `Bearer ${this.bearerToken}`)
    const csrfToken = this.csrf()
    if (csrfToken) headers.set('X-CSRF-Token', csrfToken)
    const response = await this.fetchImpl.call(globalThis, url, {
      method: options.method ?? 'POST',
      headers,
      credentials: 'same-origin',
      body: options.body,
    })
    if (!response.ok || (options.expectedStatus !== undefined && response.status !== options.expectedStatus)) {
      if (response.status === 401) this.onUnauthenticated?.()
      throw await parseApiErrorResponse(response)
    }
    try {
      return options.parse(await response.json())
    } catch (error) {
      if (error instanceof ApiError) throw error
      throw invalidResponseError()
    }
  }

  async stream(options: StreamRequestOptions): Promise<Response> {
    const method = options.method ?? 'GET'
    const url = this.safeStreamUrl(options.path)
    const headers = new Headers({ Accept: 'text/event-stream' })
    if (options.body !== undefined) headers.set('Content-Type', 'application/json')
    if (this.bearerToken) headers.set('Authorization', `Bearer ${this.bearerToken}`)
    const csrfToken = this.csrf()
    if (csrfToken && method !== 'GET') headers.set('X-CSRF-Token', csrfToken)
    const response = await this.fetchImpl.call(globalThis, url, {
      method,
      headers,
      credentials: 'same-origin',
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      signal: options.signal,
    })
    if (response.status === 401) this.onUnauthenticated?.()
    return response
  }

  private safeUrl(path: string, query?: Record<string, string | number | boolean | null | undefined>): string {
    if (!path.startsWith('/') || path.includes('?') || path.includes('#')) {
      throw new TypeError('API paths must be absolute and must not contain query data')
    }
    const parameters = new URLSearchParams()
    for (const [key, value] of Object.entries(query ?? {})) {
      if (value !== undefined && value !== null) parameters.set(key, String(value))
    }
    const encoded = parameters.toString()
    return `${this.baseUrl}${path}${encoded ? `?${encoded}` : ''}`
  }

  private safeStreamUrl(path: string): string {
    if (!path.startsWith('/') || path.includes('#')) throw new TypeError('API stream paths must be absolute and must not contain fragments')
    const [pathname, query = ''] = path.split('?', 2)
    if (!pathname || pathname.includes('?') || query.includes('#')) throw new TypeError('API stream path is invalid')
    return `${this.baseUrl}${pathname}${query ? `?${query}` : ''}`
  }
}

export function createBrowserApiClient(options: BrowserApiClientOptions = {}): ApiClient {
  const bootstrap = typeof document === 'undefined'
    ? { status: 'missing_csrf' as const }
    : readBrowserSessionBootstrap(document)
  const useSharedBrowserScope = !options.baseUrl && !options.fetchImpl
  let sharedScope: object | undefined
  if (useSharedBrowserScope && typeof fetch === 'function') {
    sharedScope = BROWSER_DEFAULT_CACHE_SCOPE_BY_FETCH.get(fetch)
    if (!sharedScope) {
      sharedScope = {}
      BROWSER_DEFAULT_CACHE_SCOPE_BY_FETCH.set(fetch, sharedScope)
    }
  }
  if (bootstrap.status === 'session') {
    return new ApiClient({ ...options, csrfToken: getSessionCsrf, onUnauthenticated: notifyUnauthenticated, maxAttempts: 1 }, sharedScope)
  }
  const csrfToken = bootstrap.status === 'ready' ? bootstrap.csrfToken : undefined
  return new ApiClient({ ...options, csrfToken, maxAttempts: 1 }, sharedScope)
}

function defaultIdempotencyKey(): string {
  if (typeof globalThis.crypto?.randomUUID !== 'function') {
    throw new Error('Secure idempotency key generation is unavailable')
  }
  return globalThis.crypto.randomUUID()
}

function delay(milliseconds: number, signal?: AbortSignal): Promise<void> {
  if (milliseconds === 0) return Promise.resolve()
  return new Promise((resolve, reject) => {
    const timeout = globalThis.setTimeout(resolve, milliseconds)
    signal?.addEventListener('abort', () => {
      globalThis.clearTimeout(timeout)
      reject(abortError())
    }, { once: true })
  })
}

function abortError(): DOMException {
  return new DOMException('The request was aborted', 'AbortError')
}
