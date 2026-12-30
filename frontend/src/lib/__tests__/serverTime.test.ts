import { afterEach, describe, expect, it, vi } from 'vitest'
import { formatRelativeShort } from '../../features/projects/WorkspaceNavigation'
import { normalizeServerTime, parseServerTime } from '../serverTime'

describe('server timestamps', () => {
  afterEach(() => vi.useRealTimers())

  it('reads a timestamp without offset as UTC, whatever the time zone of the person', () => {
    const utc = Date.UTC(2026, 11, 23, 14, 41, 25, 41)
    expect(parseServerTime('2026-12-23T14:41:25.041111')).toBe(utc)
    expect(parseServerTime('2026-12-23 14:41:25.041111')).toBe(utc)
    expect(parseServerTime('2026-12-23T14:41')).toBe(Date.UTC(2026, 11, 23, 14, 41))
  })

  it('keeps an offset that is already there, and a date alone', () => {
    expect(normalizeServerTime('2026-12-23T14:41:25Z')).toBe('2026-12-23T14:41:25Z')
    expect(parseServerTime('2026-12-23T11:41:25-03:00')).toBe(Date.UTC(2026, 11, 23, 14, 41, 25))
    expect(normalizeServerTime('2026-12-31')).toBe('2026-12-31')
  })

  it('is NaN for text that is not a date, like Date.parse', () => {
    expect(parseServerTime('')).toBeNaN()
    expect(parseServerTime('ontem')).toBeNaN()
  })

  it('the sidebar shows the real age of a conversation', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-23T17:47:00Z'))
    const label = (iso: string) => formatRelativeShort(iso, (key, params) => `${key}:${String(params?.count ?? '')}`)
    expect(label('2026-12-23T14:41:25.041111')).toBe('common.time.hoursAgo:3')
    expect(label('2026-12-23T14:41:25.041111+00:00')).toBe('common.time.hoursAgo:3')
  })
})
