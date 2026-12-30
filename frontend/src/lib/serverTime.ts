/**
 * The server stores every timestamp in UTC, but some routes send it without the offset
 * (`2026-12-23T14:41:25.041111`). JavaScript reads such text as local time, so every "3 hours ago" came out wrong by
 * the person's own offset. A timestamp that already carries an offset, or a date alone, is read as it is.
 */
const NAIVE_DATE_TIME_RE = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/

export function normalizeServerTime(value: string): string {
  const trimmed = value.trim()
  return NAIVE_DATE_TIME_RE.test(trimmed) ? `${trimmed.replace(' ', 'T')}Z` : trimmed
}

/** Milliseconds since the epoch, or `NaN` when the text is not a date (same contract as `Date.parse`). */
export function parseServerTime(value: string): number {
  return Date.parse(normalizeServerTime(value))
}
