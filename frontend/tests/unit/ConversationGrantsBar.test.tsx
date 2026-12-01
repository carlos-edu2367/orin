import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { ConversationGrantsBar } from '../../src/features/conversations/ConversationGrantsBar'

describe('ConversationGrantsBar (R-22)', () => {
  it('renders nothing when there are no active grants', () => {
    const { container } = render(<ConversationGrantsBar grants={[]} onRevoke={vi.fn()} />)
    expect(container.firstChild).toBeNull()
  })

  it('lists active conversation grants and invokes onRevoke when Desativar is clicked', async () => {
    const onRevoke = vi.fn().mockResolvedValue(undefined)
    render(
      <ConversationGrantsBar
        grants={[
          {
            grant_id: 'cpg_1',
            tool_name: 'run_command',
            specifier: 'pytest:*',
            rule_text: 'Bash(pytest:*)',
            workspace_root: '/tmp/ws',
            mcp_server: '',
            created_at: '2026-12-01T10:00:00Z',
          },
          {
            grant_id: 'cpg_2',
            tool_name: 'mcp__crm__create_lead',
            specifier: 'mcp__crm__create_lead',
            rule_text: 'mcp__crm__create_lead',
            workspace_root: '/tmp/ws',
            mcp_server: 'crm',
            created_at: '2026-12-01T10:05:00Z',
          },
        ]}
        onRevoke={onRevoke}
      />,
    )

    expect(screen.getByTestId('conversation-grants-bar')).toBeInTheDocument()
    expect(screen.getByTestId('conversation-grant-cpg_1')).toHaveTextContent('Bash(pytest:*)')
    expect(screen.getByTestId('conversation-grant-cpg_2')).toHaveTextContent('mcp__crm__create_lead')

    const revokeButtons = screen.getAllByRole('button', { name: 'Desativar' })
    expect(revokeButtons).toHaveLength(2)
    fireEvent.click(revokeButtons[0])

    await waitFor(() => {
      expect(onRevoke).toHaveBeenCalledWith('cpg_1')
    })
  })
})
