/**
 * Onda 2 (R-21): pure collapse helper for two-line tool attempt audit rows.
 *
 * Each tool attempt emits a decision row before running (`decision` / `allowed`)
 * and a terminal outcome row after running (`succeeded` / `failed` / `stopped` / `refused`).
 * Summary views collapse the preliminary decision row once a terminal row with the same
 * `attemptId` is present, while preserving the raw trail for full audit inspection.
 */

export type AuditAttemptPhase = 'decision' | 'outcome'

export type AuditTerminalStatus = 'succeeded' | 'failed' | 'stopped' | 'refused'

export interface AuditAttemptRow {
  id: string
  attemptId?: string | null
  phase?: AuditAttemptPhase
  status: string
  toolName?: string
  initiatorKind?: string | null
  channel?: string | null
  decision?: string | null
  layer?: string | null
  summary?: string
  timestamp?: string | null
}

const TERMINAL_STATUSES = new Set<string>(['succeeded', 'failed', 'stopped', 'refused'])
const PRELIMINARY_STATUSES = new Set<string>(['allowed', 'allow', 'allow_once', 'allow_always', 'decided', 'pending', 'started'])

export function isTerminalAuditRow(row: AuditAttemptRow): boolean {
  if (row.phase === 'outcome') return true
  return TERMINAL_STATUSES.has(String(row.status || '').toLowerCase())
}

export function isPreliminaryAuditRow(row: AuditAttemptRow): boolean {
  if (row.phase === 'decision') return true
  return PRELIMINARY_STATUSES.has(String(row.status || '').toLowerCase())
}

/**
 * Collapse preliminary decision rows when a terminal outcome row exists for the
 * same `attemptId`. Rows without an `attemptId` are kept untouched.
 * When a terminal row supersedes a decision row, metadata from the decision row
 * (`decision`, `layer`, `channel`, `initiatorKind`) is carried over if missing on
 * the terminal row so the summary retains origin and resolution labels.
 */
export function oneRowPerAttempt<T extends AuditAttemptRow>(rows: readonly T[]): T[] {
  const terminalAttemptIds = new Set<string>()
  const decisionMetaByAttempt = new Map<string, T>()

  for (const row of rows) {
    const attemptId = typeof row.attemptId === 'string' && row.attemptId.trim() ? row.attemptId.trim() : null
    if (!attemptId) continue
    if (isTerminalAuditRow(row)) {
      terminalAttemptIds.add(attemptId)
    } else if (isPreliminaryAuditRow(row) && !decisionMetaByAttempt.has(attemptId)) {
      decisionMetaByAttempt.set(attemptId, row)
    }
  }

  const collapsed: T[] = []
  for (const row of rows) {
    const attemptId = typeof row.attemptId === 'string' && row.attemptId.trim() ? row.attemptId.trim() : null
    if (attemptId && isPreliminaryAuditRow(row) && !isTerminalAuditRow(row) && terminalAttemptIds.has(attemptId)) {
      continue
    }
    if (attemptId && isTerminalAuditRow(row)) {
      const prelim = decisionMetaByAttempt.get(attemptId)
      if (prelim) {
        collapsed.push({
          ...row,
          initiatorKind: row.initiatorKind ?? prelim.initiatorKind ?? null,
          channel: row.channel ?? prelim.channel ?? null,
          decision: row.decision ?? prelim.decision ?? null,
          layer: row.layer ?? prelim.layer ?? null,
        })
        continue
      }
    }
    collapsed.push(row)
  }
  return collapsed
}
