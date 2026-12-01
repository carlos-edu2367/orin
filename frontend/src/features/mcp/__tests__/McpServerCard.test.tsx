import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { ApiClient } from '../../../api/client'
import { parseServer, type McpServerSummary } from '../../../api/mcp'
import { McpServerCard } from '../McpServerCard'

const mockClient = {
  request: vi.fn(),
  createMutationIntent: vi.fn(() => ({ idempotencyKey: 'test-key' })),
} as unknown as ApiClient

function makeServer(overrides: Partial<McpServerSummary> = {}): McpServerSummary {
  return {
    server_id: 'srv_1',
    slug: 'demo',
    display_name: 'Demo MCP',
    transport: 'http',
    command: null,
    args: [],
    url: 'https://demo.example.com/mcp',
    secret_names: [],
    catalog_id: null,
    tool_allowlist: null,
    state: 'active',
    state_reason: '',
    protocol_version: '2025-06-18',
    tool_count: 5,
    auth_kind: 'none',
    ...overrides,
  }
}

describe('parseServer & McpServerCard tool_allowlist (R-03)', () => {
  it('parseServer preserves tool_allowlist array and normalizes missing/null to null', () => {
    const baseRaw = {
      server_id: 'srv_1',
      slug: 'demo',
      display_name: 'Demo MCP',
      transport: 'http',
      command: null,
      args: [],
      url: 'https://demo.example.com/mcp',
      secret_names: [],
      catalog_id: null,
      state: 'active',
      state_reason: '',
      protocol_version: '2025-06-18',
      tool_count: 2,
      auth_kind: 'none',
    }

    const withAllowlist = parseServer({ ...baseRaw, tool_allowlist: ['read_only', 'search'] })
    expect(withAllowlist.tool_allowlist).toEqual(['read_only', 'search'])

    const withEmpty = parseServer({ ...baseRaw, tool_allowlist: [] })
    expect(withEmpty.tool_allowlist).toEqual([])

    const withoutField = parseServer(baseRaw)
    expect(withoutField.tool_allowlist).toBeNull()

    const withNull = parseServer({ ...baseRaw, tool_allowlist: null })
    expect(withNull.tool_allowlist).toBeNull()
  })

  it('shows mcp-allowlist-badge with count when tool_allowlist is non-null and omits it when null', () => {
    const { rerender } = render(
      <McpServerCard
        server={makeServer({ tool_allowlist: ['read_only', 'search'] })}
        client={mockClient}
        onChanged={vi.fn()}
      />,
    )
    const badge = screen.getByTestId('mcp-allowlist-badge')
    expect(badge.textContent).toBe('Restrito por allowlist (2 ferramentas)')

    rerender(
      <McpServerCard
        server={makeServer({ tool_allowlist: ['read_only'] })}
        client={mockClient}
        onChanged={vi.fn()}
      />,
    )
    expect(screen.getByTestId('mcp-allowlist-badge').textContent).toBe('Restrito por allowlist (1 ferramenta)')

    rerender(
      <McpServerCard
        server={makeServer({ tool_allowlist: null })}
        client={mockClient}
        onChanged={vi.fn()}
      />,
    )
    expect(screen.queryByTestId('mcp-allowlist-badge')).toBeNull()
  })

  it('disables checkboxes for tools outside tool_allowlist when tools list is expanded', async () => {
    const requestMock = vi.fn().mockResolvedValue({
      ...makeServer({ tool_allowlist: ['read_only'] }),
      tools: [
        { name: 'read_only', description: 'Read', enabled: true },
        { name: 'delete_all', description: 'Delete', enabled: true },
      ],
    })
    const client = {
      request: requestMock,
      createMutationIntent: vi.fn(() => ({ idempotencyKey: 'test-key' })),
    } as unknown as ApiClient

    render(
      <McpServerCard
        server={makeServer({ tool_allowlist: ['read_only'] })}
        client={client}
        onChanged={vi.fn()}
      />,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Ver tools' }))
    await waitFor(() => {
      expect(screen.getByText('delete_all')).toBeTruthy()
    })
    const checkboxes = screen.getAllByRole('checkbox') as HTMLInputElement[]
    expect(checkboxes).toHaveLength(2)
    expect(checkboxes[0].disabled).toBe(false)
    expect(checkboxes[0].checked).toBe(true)
    expect(checkboxes[1].disabled).toBe(true)
    expect(checkboxes[1].checked).toBe(false)
  })
})
