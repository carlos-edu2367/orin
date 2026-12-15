export type ApiErrorDetails = {
  status: number
  code: string
  category: string
  messageKey: string
  correlationId: string | null
  retryable: boolean
  retryAfter: number | null
}

type ApiErrorInput = Partial<Omit<ApiErrorDetails, 'status'>> & Pick<ApiErrorDetails, 'status'> & {
  problems?: unknown
  files?: unknown
  details?: unknown
  serverMessage?: unknown
}

/** 0.13 WS-C11: the server's `details` object is kept (bounded) for the few answers the interface acts on. */
const MAX_DETAILS_BYTES = 131_072
const MAX_DETAIL_FIELD_CHARS = 16_384
const MAX_SERVER_MESSAGE_CHARS = 500

/** W7: a file a 409 `rewind_blocked` names (`details.files`), and why it blocked the rewind. */
export type BlockedFile = { path: string; reason: string }

/** W7: what a 422 names as wrong (`details.problems`), bounded so a hostile server cannot flood the interface. */
const MAX_PROBLEMS = 50
const MAX_PROBLEM_CHARS = 500

const RESYNC_CODES = new Set([
  'cursor_invalid',
  'invalid_cursor',
  'cursor_expired',
  'retention_expired',
  'retention_insufficient',
  'stream_revoked',
  'sequence_gap',
  'version_gap',
  'version_conflict',
  'indeterminate',
])

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly category: string
  readonly messageKey: string
  readonly correlationId: string | null
  readonly retryable: boolean
  readonly retryAfter: number | null
  readonly problems: readonly string[]
  readonly blockedFiles: readonly BlockedFile[]
  /** The answer's `details` object (pipeline refusals carry options, a review or the current hash). Empty when absent. */
  readonly details: Readonly<Record<string, unknown>>
  /** The server's own pt-BR sentence for the refusal, when it sent one. Show it as text only. */
  readonly serverMessage: string | null

  constructor(input: ApiErrorInput) {
    const code = safeString(input.code) ?? 'request_failed'
    const messageKey = safeString(input.messageKey) ?? code
    super(`Orin request failed: ${messageKey}`)
    this.name = 'ApiError'
    this.status = Number.isInteger(input.status) ? input.status : 0
    this.code = code
    this.category = safeString(input.category) ?? 'INTERNAL'
    this.messageKey = messageKey
    this.correlationId = safeString(input.correlationId) ?? null
    this.retryable = input.retryable === true
    this.retryAfter = safeRetryAfter(input.retryAfter)
    this.problems = Object.freeze(safeProblems(input.problems))
    this.blockedFiles = Object.freeze(safeFiles(input.files))
    this.details = safeDetails(input.details)
    this.serverMessage = typeof input.serverMessage === 'string' && input.serverMessage.trim()
      ? input.serverMessage.trim().slice(0, MAX_SERVER_MESSAGE_CHARS)
      : null
  }

  toPublicDetails(): ApiErrorDetails {
    return {
      status: this.status,
      code: this.code,
      category: this.category,
      messageKey: this.messageKey,
      correlationId: this.correlationId,
      retryable: this.retryable,
      retryAfter: this.retryAfter,
    }
  }
}

export function parseApiError(status: number, value: unknown): ApiError {
  const envelope = isRecord(value) && isRecord(value.error) ? value.error : null
  if (!envelope) return fallbackError(status)

  const rawDetails: Record<string, unknown> = isRecord(envelope.details)
    ? { ...envelope.details }
    : {}
  const resolvedOptionId =
    safeString(envelope.resolved_option_id) ??
    (isRecord(value) ? safeString(value.resolved_option_id) : null)
  if (resolvedOptionId && !('resolved_option_id' in rawDetails)) {
    rawDetails.resolved_option_id = resolvedOptionId
  }

  return new ApiError({
    status,
    code: safeString(envelope.code) ?? 'request_failed',
    category: safeString(envelope.category) ?? categoryForStatus(status),
    messageKey: safeString(envelope.message_key) ?? safeString(envelope.code) ?? 'request_failed',
    correlationId: safeString(envelope.correlation_id),
    retryable: envelope.retryable === true,
    retryAfter: safeRetryAfter(envelope.retry_after),
    problems: isRecord(envelope.details) ? envelope.details.problems : undefined,
    files: isRecord(envelope.details) ? envelope.details.files : undefined,
    details: Object.keys(rawDetails).length > 0 ? rawDetails : envelope.details,
    serverMessage: envelope.message,
  })
}

function truncateDetailValue(val: unknown): unknown {
  if (typeof val === 'string') {
    return val.length <= MAX_DETAIL_FIELD_CHARS ? val : `${val.slice(0, MAX_DETAIL_FIELD_CHARS)} (truncado)`
  }
  if (Array.isArray(val)) {
    return val.slice(0, 64).map((item) =>
      typeof item === 'string' && item.length > MAX_DETAIL_FIELD_CHARS
        ? `${item.slice(0, MAX_DETAIL_FIELD_CHARS)} (truncado)`
        : item,
    )
  }
  if (isRecord(val)) {
    const out: Record<string, unknown> = {}
    for (const [k, v] of Object.entries(val)) {
      out[k] = typeof v === 'string' && v.length > MAX_DETAIL_FIELD_CHARS
        ? `${v.slice(0, MAX_DETAIL_FIELD_CHARS)} (truncado)`
        : v
    }
    return out
  }
  return val
}

function safeDetails(value: unknown): Readonly<Record<string, unknown>> {
  if (!isRecord(value)) return Object.freeze({})
  try {
    if (JSON.stringify(value).length <= MAX_DETAILS_BYTES) {
      return Object.freeze({ ...value })
    }
    const bounded: Record<string, unknown> = {}
    for (const [key, item] of Object.entries(value)) {
      bounded[key] = truncateDetailValue(item)
    }
    if (JSON.stringify(bounded).length <= MAX_DETAILS_BYTES) {
      return Object.freeze(bounded)
    }
    return Object.freeze({})
  } catch {
    return Object.freeze({})
  }
}

function safeFiles(value: unknown): BlockedFile[] {
  if (!Array.isArray(value)) return []
  return value
    .filter((item): item is Record<string, unknown> => isRecord(item) && typeof item.path === 'string' && item.path.length > 0 && item.path.length <= 4096)
    .slice(0, MAX_PROBLEMS)
    .map((item) => ({ path: String(item.path), reason: typeof item.reason === 'string' ? item.reason.slice(0, 300) : '' }))
}

function safeProblems(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value
    .filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
    .slice(0, MAX_PROBLEMS)
    .map((item) => item.trim().slice(0, MAX_PROBLEM_CHARS))
}

export async function parseApiErrorResponse(response: Response): Promise<ApiError> {
  let body: unknown = null
  try {
    body = await response.json()
  } catch {
    // A malformed body is intentionally discarded rather than retained on the error.
  }
  return parseApiError(response.status, body)
}

export function shouldResync(error: ApiError): boolean {
  const normalizedCode = error.code.trim().toLowerCase().replaceAll('-', '_')
  const category = error.category.trim().toUpperCase()
  return error.status === 401
    || error.status === 403
    || category === 'AUTHENTICATION'
    || category === 'AUTHORIZATION'
    || category === 'CONFLICT'
    || category === 'INDETERMINATE'
    || RESYNC_CODES.has(normalizedCode)
}

export function isAuthenticationError(error: unknown): error is ApiError {
  if (!(error instanceof ApiError)) return false
  const category = normalizedCategory(error.category)
  const code = normalizedCode(error.code)
  return error.status === 401
    || category === 'AUTHENTICATION'
    || code === 'authentication_required'
}

export function isCsrfAuthorizationError(error: unknown): error is ApiError {
  if (!(error instanceof ApiError)) return false
  return error.status === 403
    && normalizedCategory(error.category) === 'AUTHORIZATION'
    && normalizedCode(error.code) === 'access_denied'
}

export function invalidResponseError(): ApiError {
  return new ApiError({
    status: 0,
    code: 'invalid_response',
    category: 'INTERNAL',
    messageKey: 'invalid_response',
    retryable: false,
  })
}

function normalizedCode(code: string): string {
  return code.trim().toLowerCase().replaceAll('-', '_')
}

function normalizedCategory(category: string): string {
  return category.trim().toUpperCase()
}

function fallbackError(status: number): ApiError {
  return new ApiError({
    status,
    code: 'request_failed',
    category: categoryForStatus(status),
    messageKey: 'request_failed',
    retryable: status >= 500,
  })
}

function categoryForStatus(status: number): string {
  if (status === 401) return 'AUTHENTICATION'
  if (status === 403) return 'AUTHORIZATION'
  if (status === 409) return 'CONFLICT'
  if (status === 429) return 'RATE_LIMITED'
  if (status >= 500) return 'INTERNAL'
  return 'VALIDATION'
}

function safeString(value: unknown): string | null {
  return typeof value === 'string' && value.length > 0 && value.length <= 255 ? value : null
}

function safeRetryAfter(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}
