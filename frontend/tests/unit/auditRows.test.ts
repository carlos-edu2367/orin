import { describe, expect, it } from 'vitest'
import { oneRowPerAttempt, type AuditAttemptRow } from '../../src/lib/auditRows'

describe('oneRowPerAttempt (R-21)', () => {
  it('keeps a preliminary decision row when no terminal outcome exists yet', () => {
    const rows: AuditAttemptRow[] = [
      {
        id: 'ev-1',
        attemptId: 'att_open_1',
        phase: 'decision',
        status: 'allowed',
        toolName: 'run_command',
        initiatorKind: 'person',
        channel: 'web',
        decision: 'allow_once',
        layer: 'human_approval',
      },
    ]

    const result = oneRowPerAttempt(rows)
    expect(result).toHaveLength(1)
    expect(result[0]?.id).toBe('ev-1')
    expect(result[0]?.status).toBe('allowed')
  })

  it.each(['succeeded', 'failed', 'stopped', 'refused'] as const)(
    'collapses the preliminary decision row when a %s outcome exists for the same attemptId',
    (terminalStatus) => {
      const rows: AuditAttemptRow[] = [
        {
          id: 'ev-dec',
          attemptId: 'att_123',
          phase: 'decision',
          status: 'allowed',
          toolName: 'write_file',
          initiatorKind: 'schedule',
          channel: 'policy',
          decision: 'allow',
          layer: 'allow',
        },
        {
          id: 'ev-out',
          attemptId: 'att_123',
          phase: 'outcome',
          status: terminalStatus,
          toolName: 'write_file',
        },
      ]

      const result = oneRowPerAttempt(rows)
      expect(result).toHaveLength(1)
      expect(result[0]?.id).toBe('ev-out')
      expect(result[0]?.status).toBe(terminalStatus)
      // Origin and resolution metadata from the decision row are preserved on the collapsed row
      expect(result[0]?.initiatorKind).toBe('schedule')
      expect(result[0]?.channel).toBe('policy')
      expect(result[0]?.decision).toBe('allow')
      expect(result[0]?.layer).toBe('allow')
    },
  )

  it('preserves rows without attemptId and keeps separate attempts independent', () => {
    const rows: AuditAttemptRow[] = [
      { id: 'legacy-1', status: 'succeeded', toolName: 'read_file' },
      { id: 'a1-dec', attemptId: 'att_1', phase: 'decision', status: 'decided', toolName: 'edit_file' },
      { id: 'a2-dec', attemptId: 'att_2', phase: 'decision', status: 'allowed', toolName: 'run_command' },
      { id: 'a1-out', attemptId: 'att_1', phase: 'outcome', status: 'succeeded', toolName: 'edit_file' },
    ]

    const result = oneRowPerAttempt(rows)
    expect(result.map((r) => r.id)).toEqual(['legacy-1', 'a2-dec', 'a1-out'])
  })
})
