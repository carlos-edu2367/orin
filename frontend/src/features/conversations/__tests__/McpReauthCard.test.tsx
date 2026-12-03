import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { ApiClient } from '../../../api/client'
import { McpReauthCard } from '../McpReauthCard'

vi.mock('../../../api/mcp', () => ({
  startMcpOAuth: vi.fn(),
  getMcpServer: vi.fn(),
}))

import { getMcpServer, startMcpOAuth } from '../../../api/mcp'

describe('McpReauthCard (R-61)', () => {
  it('starts OAuth, polls status until active, enables retry and invokes onRetryMcpTool', async () => {
    const startMock = vi.mocked(startMcpOAuth)
    const getMock = vi.mocked(getMcpServer)
    startMock.mockResolvedValueOnce({
      authorization_url: 'https://auth.example.com/oauth',
      expires_at: '2026-12-01T20:00:00Z',
    })
    getMock.mockResolvedValueOnce({
      server_id: 'srv-notion',
      slug: 'notion',
      display_name: 'Notion',
      transport: 'http',
      command: null,
      args: [],
      url: 'https://mcp.notion.so',
      secret_names: [],
      catalog_id: 'notion',
      tool_allowlist: null,
      state: 'active',
      state_reason: '',
      protocol_version: '2025-03-26',
      tool_count: 4,
      auth_kind: 'oauth',
      tools: [],
    })
    const openSpy = vi.spyOn(window, 'open').mockImplementation(() => null)
    const onRetry = vi.fn().mockResolvedValue(undefined)
    const fakeClient = {} as ApiClient

    render(
      <McpReauthCard
        info={{
          serverId: 'srv-notion',
          displayName: 'Notion',
          state: 'reauth_required',
          oauthStartUrl: '/v1/mcp/servers/srv-notion/oauth/start',
          reason: 'Token expirado',
        }}
        turnId="turn-9"
        client={fakeClient}
        pollIntervalMs={50}
        onRetryMcpTool={onRetry}
      />,
    )

    const retryBtn = screen.getByRole('button', { name: 'Tentar novamente' })
    expect(retryBtn).toBeDisabled()

    fireEvent.click(screen.getByRole('button', { name: 'Conectar Notion' }))

    await waitFor(() => {
      expect(startMock).toHaveBeenCalledWith(fakeClient, 'srv-notion')
      expect(retryBtn).toBeEnabled()
    })

    fireEvent.click(retryBtn)
    await waitFor(() => {
      expect(onRetry).toHaveBeenCalledWith({
        turnId: 'turn-9',
        serverId: 'srv-notion',
        displayName: 'Notion',
      })
    })
    openSpy.mockRestore()
  })
})
