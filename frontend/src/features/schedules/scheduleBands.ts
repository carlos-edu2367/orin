import type { ScheduledChat } from '../../api/schedules'

/**
 * Operational sort bands for the schedules list (Onda 2 / R-25):
 * 0 = currently running
 * 1 = warning (recent failure, consecutive failures > 0, or auto-paused by failures)
 * 2 = active with next_fire_at (sorted ascending by next_fire_at)
 * 3 = active without next_fire_at
 * 4 = paused / completed / expired / cancelled
 */
export type ScheduleOperationalBand = 0 | 1 | 2 | 3 | 4

export function scheduleBandFor(item: ScheduledChat): ScheduleOperationalBand {
  if (item.is_running) return 0
  const hasFailureWarning =
    item.auto_paused_reason === 'auto_paused_failures' ||
    item.last_status === 'failed' ||
    (typeof item.consecutive_failures === 'number' && item.consecutive_failures > 0)
  if (hasFailureWarning) return 1
  if (item.state === 'ACTIVE') {
    return item.next_fire_at ? 2 : 3
  }
  return 4
}

function timestampOrInfinity(iso: string | null | undefined): number {
  if (!iso) return Number.POSITIVE_INFINITY
  const parsed = Date.parse(iso)
  return Number.isNaN(parsed) ? Number.POSITIVE_INFINITY : parsed
}

export function sortSchedulesByBand(items: readonly ScheduledChat[]): ScheduledChat[] {
  return [...items].sort((a, b) => {
    const bandA = scheduleBandFor(a)
    const bandB = scheduleBandFor(b)
    if (bandA !== bandB) return bandA - bandB
    if (bandA === 2) {
      const diff = timestampOrInfinity(a.next_fire_at) - timestampOrInfinity(b.next_fire_at)
      if (diff !== 0) return diff
    }
    const createdDiff = timestampOrInfinity(b.created_at) - timestampOrInfinity(a.created_at)
    if (createdDiff !== 0) return createdDiff
    return a.schedule_id.localeCompare(b.schedule_id)
  })
}
