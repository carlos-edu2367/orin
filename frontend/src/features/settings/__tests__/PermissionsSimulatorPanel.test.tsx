import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { PermissionsSimulatorPanel } from '../PermissionsSimulatorPanel'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('PermissionsSimulatorPanel (R-65)', () => {
  it('simulates what-if and runs 30-day backtest before saving a candidate rule', async () => {
    const user = userEvent.setup()
    const onSave = vi.fn()
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : String(input)
      if (url.endsWith('/v1/settings/permissions/what-if')) {
        return jsonResponse({
          tool_name: 'run_command',
          behavior: 'allow',
          layer: 'allow',
          matched_rule: 'Bash(git status)',
          rule_source: 'candidate',
          reason: 'allowed by rule Bash(git status)',
          requires_human: false,
          taint_hardened: false,
          taint_audit_note: null,
          person_label: 'Permitido',
        })
      }
      if (url.endsWith('/v1/settings/permissions/backtest')) {
        return jsonResponse({
          total_evaluated: 12,
          newly_allowed: 4,
          newly_asked: 0,
          newly_denied: 0,
          unchanged: 8,
          days: 30,
          changes: [
            {
              event_id: 'tae_1',
              attempt_id: 'att_1',
              conversation_id: 'conv_1',
              created_at: '2026-12-01T12:00:00Z',
              tool_name: 'run_command',
              initiator_kind: 'person',
              before: 'ask',
              after: 'allow',
              layer: 'allow',
              matched_rule: 'Bash(git status)',
              rule_source: 'candidate',
              reason: 'allowed by rule',
              person_label: 'Permitido',
            },
          ],
        })
      }
      return jsonResponse({})
    })

    const client = new ApiClient({ maxAttempts: 1, fetchImpl: fetchMock })
    render(<PermissionsSimulatorPanel client={client} onSaveCandidateRule={onSave} />)

    await user.type(screen.getByTestId('simulator-candidate-rule'), 'Bash(git status)')
    await user.click(screen.getByTestId('simulator-run-whatif'))

    await waitFor(() => {
      expect(screen.getByTestId('simulator-whatif-behavior')).toHaveTextContent('allow')
    })

    await user.click(screen.getByTestId('simulator-run-backtest'))
    await waitFor(() => {
      expect(screen.getByTestId('backtest-newly-allowed')).toHaveTextContent('4')
    })
    expect(screen.getByTestId('backtest-unchanged')).toHaveTextContent('8')

    await user.click(screen.getByTestId('simulator-save-rule'))
    expect(onSave).toHaveBeenCalledWith('allow', 'Bash(git status)')
  })
})
