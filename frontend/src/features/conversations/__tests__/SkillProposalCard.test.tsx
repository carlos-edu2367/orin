import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { SkillProposalCard } from '../SkillProposalCard'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('SkillProposalCard (R-53)', () => {
  it('renders operation, citable evidence, and approves a pending skill proposal via API', async () => {
    const user = userEvent.setup()
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      jsonResponse({ proposal: { proposal_id: 'sprop_123', status: 'approved' } }),
    )
    const client = new ApiClient({ maxAttempts: 1, fetchImpl: fetchMock })

    render(
      <SkillProposalCard
        client={client}
        info={{
          proposalId: 'sprop_123',
          operation: 'remove',
          targetSkillId: 'old-skill',
          name: 'old-skill',
          description: 'Remover skill desatualizada.',
          evidence: ['Turno anterior mostrou que a skill usa comando obsoleto'],
          status: 'pending',
        }}
      />,
    )

    expect(screen.getByTestId('skill-proposal-card')).toHaveTextContent('Remover skill')
    expect(screen.getByTestId('skill-proposal-evidence')).toHaveTextContent(
      'Turno anterior mostrou que a skill usa comando obsoleto',
    )

    await user.click(screen.getByTestId('skill-proposal-approve'))

    await waitFor(() => {
      expect(screen.getByTestId('skill-proposal-status')).toHaveTextContent('Aprovada')
    })
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/v1/skill-proposals/sprop_123/approve'),
      expect.objectContaining({ method: 'POST' }),
    )
  })
})
