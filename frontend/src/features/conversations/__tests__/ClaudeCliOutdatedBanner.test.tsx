import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { ClaudeCliOutdatedBanner } from '../ClaudeCliOutdatedBanner'

function status(over: Record<string, unknown> = {}) {
  return {
    installed: true,
    version: '2.1.280',
    supported: false,
    authenticated: true,
    login_command: 'claude auth login',
    update_command: 'claude update',
    validated_range: '>=2.1.309, <2.2',
    ...over,
  }
}

function harness(initial: Record<string, unknown>, update?: Record<string, unknown>) {
  const calls: string[] = []
  const fetchImpl = vi.fn(async (url: Parameters<typeof fetch>[0], init?: Parameters<typeof fetch>[1]) => {
    const method = init?.method ?? 'GET'
    const path = String(url).replace('http://localhost', '')
    calls.push(`${method} ${path}`)
    const body = method === 'POST' ? update : initial
    return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
  })
  const client = new ApiClient({ baseUrl: 'http://localhost', fetchImpl: fetchImpl as unknown as typeof fetch })
  return { client, calls }
}

describe('ClaudeCliOutdatedBanner', () => {
  beforeEach(() => window.localStorage.clear())

  it('warns about an outdated CLI on an Anthropic conversation', async () => {
    const { client, calls } = harness(status())
    render(<ClaudeCliOutdatedBanner client={client} provider="anthropic" />)
    const banner = await screen.findByTestId('claude-cli-outdated-banner')
    expect(banner).toHaveTextContent('Claude Code CLI 2.1.280 desatualizado')
    expect(banner).toHaveTextContent('>=2.1.309, <2.2')
    expect(banner).toHaveTextContent(/modo texto/)
    expect(calls).toEqual(['GET /v1/providers/claude-cli/status'])
  })

  it('stays hidden for another provider or a supported CLI', async () => {
    const other = harness(status())
    const { unmount } = render(<ClaudeCliOutdatedBanner client={other.client} provider="openai-codex" />)
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(screen.queryByTestId('claude-cli-outdated-banner')).not.toBeInTheDocument()
    expect(other.calls).toEqual([])
    unmount()

    const fine = harness(status({ version: '2.1.320', supported: true }))
    render(<ClaudeCliOutdatedBanner client={fine.client} provider="anthropic" />)
    await waitFor(() => expect(fine.calls).toHaveLength(1))
    expect(screen.queryByTestId('claude-cli-outdated-banner')).not.toBeInTheDocument()
  })

  it('updates the CLI and disappears once the new version is supported', async () => {
    const { client, calls } = harness(status(), {
      exit_code: 0,
      previous_version: '2.1.280',
      version: '2.1.320',
      updated: true,
      supported: true,
      output_tail: 'Successfully updated',
      status: status({ version: '2.1.320', supported: true }),
    })
    render(<ClaudeCliOutdatedBanner client={client} provider="anthropic" />)
    fireEvent.click(await screen.findByTestId('claude-cli-update'))
    await waitFor(() => expect(screen.queryByTestId('claude-cli-outdated-banner')).not.toBeInTheDocument())
    expect(calls).toContain('POST /v1/providers/claude-cli/update')
  })

  it('says so when the update did not reach a supported version', async () => {
    const { client } = harness(status(), {
      exit_code: 1,
      previous_version: '2.1.280',
      version: '2.1.280',
      updated: false,
      supported: false,
      output_tail: 'EBUSY',
      status: status(),
    })
    render(<ClaudeCliOutdatedBanner client={client} provider="anthropic" />)
    fireEvent.click(await screen.findByTestId('claude-cli-update'))
    expect(await screen.findByTestId('claude-cli-update-message')).toHaveTextContent('ainda é 2.1.280')
  })

  it('remembers a dismissal for that version', async () => {
    const { client } = harness(status())
    const { unmount } = render(<ClaudeCliOutdatedBanner client={client} provider="anthropic" />)
    fireEvent.click(await screen.findByTestId('claude-cli-outdated-dismiss'))
    expect(screen.queryByTestId('claude-cli-outdated-banner')).not.toBeInTheDocument()
    unmount()
    render(<ClaudeCliOutdatedBanner client={client} provider="anthropic" />)
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(screen.queryByTestId('claude-cli-outdated-banner')).not.toBeInTheDocument()
  })
})
