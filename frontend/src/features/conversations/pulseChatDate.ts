import { translate, type UiLocale } from '../../i18n'

const DEFAULT_GAP_MINUTES = 30
const MS_PER_MINUTE = 60_000

const HAS_TZ_SUFFIX_RE = /(?:[zZ]|[+-]\d{2}:?\d{2})$/
const NAIVE_ISO_DT_RE = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/

function parseValidDate(iso: string | null | undefined): Date | null {
  if (!iso || typeof iso !== 'string') return null
  const trimmed = iso.trim()
  if (!trimmed) return null
  const normalized =
    NAIVE_ISO_DT_RE.test(trimmed) && !HAS_TZ_SUFFIX_RE.test(trimmed)
      ? `${trimmed.replace(' ', 'T')}Z`
      : trimmed
  const parsed = new Date(normalized)
  if (Number.isNaN(parsed.getTime())) return null
  return parsed
}

function isSameCalendarDay(a: Date, b: Date): boolean {
  return (
    a.getFullYear() === b.getFullYear()
    && a.getMonth() === b.getMonth()
    && a.getDate() === b.getDate()
  )
}

function normalizeIntlSpaces(value: string): string {
  return value.replace(/[\u202f\u00a0]/g, ' ').trim()
}

/**
 * Decides whether a subtle centered timestamp divider should precede the
 * current message in a Pulse conversation.
 *
 * Shows a divider on:
 * - the first message that carries a valid timestamp;
 * - a calendar day change compared to the previous timestamp;
 * - a gap of at least `gapMinutes` (default 30) since the previous timestamp.
 */
export function shouldShowPulseTimestampDivider(
  prevIso: string | null,
  currentIso: string | null,
  gapMinutes: number = DEFAULT_GAP_MINUTES,
): boolean {
  const current = parseValidDate(currentIso)
  if (!current) return false

  const prev = parseValidDate(prevIso)
  if (!prev) return true

  if (!isSameCalendarDay(prev, current)) return true

  const thresholdMs = Math.max(0, gapMinutes) * MS_PER_MINUTE
  return Math.abs(current.getTime() - prev.getTime()) >= thresholdMs
}

/**
 * Formats an ISO timestamp into a friendly, localized divider label such as
 * "Today 9:18 PM", "Yesterday 9:18 PM", "Ontem 21:18", or "Oct 14 9:18 PM".
 * Returns `null` if `isoTimestamp` is invalid.
 */
export function formatPulseTimestampDivider(
  isoTimestamp: string,
  locale: UiLocale,
  now: Date = new Date(),
): string | null {
  const date = parseValidDate(isoTimestamp)
  if (!date) return null

  const timePart = normalizeIntlSpaces(
    new Intl.DateTimeFormat(locale, {
      hour: 'numeric',
      minute: '2-digit',
    }).format(date),
  )

  if (isSameCalendarDay(date, now)) {
    return `${translate(locale, 'pulse.chat.today')} ${timePart}`
  }

  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1)
  if (isSameCalendarDay(date, yesterday)) {
    return `${translate(locale, 'pulse.chat.yesterday')} ${timePart}`
  }

  const sameYear = date.getFullYear() === now.getFullYear()
  const datePart = normalizeIntlSpaces(
    new Intl.DateTimeFormat(locale, {
      month: 'short',
      day: 'numeric',
      ...(sameYear ? {} : { year: 'numeric' }),
    }).format(date),
  )

  return `${datePart} ${timePart}`
}
