import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import {
  accountStatusLabel,
  deleteCliAccount,
  getCliAccountsOverview,
  refreshCliAccountQuotas,
  type CliAccount,
  type CliAccountsOverview,
} from '../../src/api/cliAccounts'
import { CliAccountSwitcher } from '../../src/features/conversations/CliAccountSwitcher'
import { useCliAccounts } from '../../src/features/conversations/useCliAccounts'
import { CliAccountsPanel } from '../../src/features/providers/CliAccountsPanel'

function makeAccount(overrides: Partial<CliAccount> = {}): CliAccount {
  return {
    id: 'cliacc_local',
    provider: 'google-antigravity',
    label: 'Conta 1 (PC)',
    email: 'primary@example.com',
    account_kind: 'local_default',
    position: 1,
    enabled: true,
    status: 'active',
    cooldown_until: null,
    config: {},
    has_proxy: false,
    proxy_url_masked: null,
    last_quota: {
      observed_at: '2026-12-18T12:00:00Z',
      groups: {
        gemini: {
          name: 'Gemini Models',
          weekly_used_pct: 42,
          weekly_remaining_pct: 58,
          weekly_reset_at: null,
          five_hour_used_pct: 15,
          five_hour_remaining_pct: 85,
          five_hour_reset_at: null,
        },
      },
    },
    last_health: {
      ok: true,
      route: 'local',
      route_label: 'Local',
      ssh_host: null,
      latency_ms: 4,
      error: null,
      checked_at: '2026-12-18T12:00:00Z',
    },
    last_error: null,
    created_at: '2026-12-18T10:00:00Z',
    updated_at: '2026-12-18T12:00:00Z',
    ...overrides,
  }
}

function makeOverview(overrides: Partial<CliAccountsOverview> = {}): CliAccountsOverview {
  const localAcc = makeAccount()
  const remoteAcc = makeAccount({
    id: 'cliacc_vps',
    label: 'Conta 2 (VPS)',
    account_kind: 'ssh_remote',
    position: 0,
    email: 'secondary@example.com',
    config: {
      ssh_host: 'vps-main',
      remote_home: '~/.orin-cli-accounts/antigravity',
      remote_binary: 'agy',
      fallback_routes: [{ label: 'Ponte reserva', ssh_host: 'vps-via-bridge' }],
    },
    last_quota: {
      observed_at: '2026-12-18T12:00:00Z',
      groups: {
        gemini: {
          name: 'Gemini Models',
          weekly_used_pct: 3,
          weekly_remaining_pct: 97,
          weekly_reset_at: null,
          five_hour_used_pct: 1,
          five_hour_remaining_pct: 99,
          five_hour_reset_at: null,
        },
      },
    },
    last_health: {
      ok: true,
      route: 'primary',
      route_label: 'VPS principal',
      ssh_host: 'vps-main',
      latency_ms: 19,
      error: null,
      checked_at: '2026-12-18T12:00:00Z',
    },
  })
  return {
    provider: 'google-antigravity',
    accounts: [remoteAcc, localAcc],
    routing: {
      mode: 'auto',
      primary_account_id: 'cliacc_vps',
      fixed_account_id: null,
      weekly_switch_pct: 85,
      five_hour_switch_pct: 80,
      sticky_by_conversation: true,
      fallback_to_local: true,
      stage_media_to_remote: true,
      updated_at: '2026-12-18T12:00:00Z',
    },
    conversation_binding: null,
    decision: {
      account_id: 'cliacc_vps',
      account_label: 'Conta 2 (VPS)',
      account_kind: 'ssh_remote',
      effective_mode: 'auto',
      scope: 'global',
      quota_group: 'gemini',
      reason: 'primary_auto',
      switched_by_quota: false,
      candidate_ids: ['cliacc_vps', 'cliacc_local'],
    },
    ...overrides,
  }
}

function createMockClient(
  handler: (req: { path: string; method?: string; body?: unknown }) => unknown,
): ApiClient {
  return {
    request: vi.fn(async (req: { path: string; method?: string; body?: unknown; parse?: (v: unknown) => unknown }) => {
      const raw = handler(req)
      return req.parse ? req.parse(raw) : raw
    }),
    createMutationIntent: vi.fn(() => ({ idempotencyKey: 'test-key' })),
  } as unknown as ApiClient
}

describe('CliAccountSwitcher', () => {
  it('stays hidden when fewer than two enabled accounts exist', () => {
    const singleOverview = makeOverview({
      accounts: [makeAccount()],
    })
    const { container } = render(
      <CliAccountSwitcher
        overview={singleOverview}
        conversationId="chat_1"
        onSelectMode={vi.fn()}
      />,
    )
    expect(container.firstChild).toBeNull()
  })

  it('shows active account pill, opens popover, and switches global or per-conversation account', async () => {
    const user = userEvent.setup()
    const onSelectMode = vi.fn().mockResolvedValue(undefined)
    const onRefreshQuotas = vi.fn().mockResolvedValue(undefined)

    render(
      <CliAccountSwitcher
        overview={makeOverview()}
        conversationId="chat_42"
        onSelectMode={onSelectMode}
        onRefreshQuotas={onRefreshQuotas}
      />,
    )

    const trigger = screen.getByTestId('cli-account-switcher-trigger')
    expect(trigger).toHaveTextContent('Conta 2 (VPS)')
    expect(trigger).toHaveTextContent('Auto')
    expect(trigger).toHaveTextContent('97%')

    await user.click(trigger)
    expect(screen.getByTestId('cli-account-switcher-panel')).toBeInTheDocument()
    expect(screen.getByText('secondary@example.com')).toBeInTheDocument()
    expect(screen.getByText('primary@example.com')).toBeInTheDocument()

    // Switch globally to Conta 1 (PC)
    await user.click(screen.getByTestId('cli-account-option-cliacc_local'))
    expect(onSelectMode).toHaveBeenCalledWith({
      scope: 'global',
      mode: 'fixed',
      accountId: 'cliacc_local',
    })

    // Switch scope tab to "Só esta aba" and select Auto (inherit)
    await user.click(screen.getByRole('tab', { name: 'Só esta aba' }))
    await user.click(screen.getByTestId('cli-account-option-auto'))
    expect(onSelectMode).toHaveBeenCalledWith({
      scope: 'conversation',
      mode: 'inherit',
      accountId: null,
    })

    await user.click(screen.getByRole('button', { name: 'Atualizar' }))
    expect(onRefreshQuotas).toHaveBeenCalledTimes(1)
  })

  it('shows Portuguese summary, Claude/GPT quota, primary selector, route test, recent bindings, and prevents Escape leak', async () => {
    const user = userEvent.setup()
    const onSelectMode = vi.fn().mockResolvedValue(undefined)
    const onSetPrimary = vi.fn().mockResolvedValue(undefined)
    const onTestAccount = vi.fn().mockResolvedValue({
      result: {
        ok: true,
        authenticated: true,
        email: 'secondary@example.com',
        status: 'active',
        error: null,
      },
      account: makeAccount({
        id: 'cliacc_vps',
        label: 'Conta 2 (VPS)',
        account_kind: 'ssh_remote',
        last_health: {
          ok: true,
          route: 'primary',
          route_label: 'VPS principal',
          ssh_host: 'vps-main',
          latency_ms: 19,
          error: null,
          checked_at: '2026-12-18T12:05:00Z',
        },
      }),
    })

    const richOverview = makeOverview({
      accounts: [
        makeAccount({
          id: 'cliacc_vps',
          label: 'Conta 2 (VPS)',
          account_kind: 'ssh_remote',
          position: 0,
          email: 'secondary@example.com',
          last_quota: {
            observed_at: '2026-12-18T12:00:00Z',
            groups: {
              gemini: {
                name: 'Gemini Models',
                weekly_used_pct: 12,
                weekly_remaining_pct: 88,
                weekly_reset_at: null,
                five_hour_used_pct: 5,
                five_hour_remaining_pct: 95,
                five_hour_reset_at: null,
              },
              claude_gpt: {
                name: 'Claude / GPT',
                weekly_used_pct: 18,
                weekly_remaining_pct: 82,
                weekly_reset_at: null,
                five_hour_used_pct: 10,
                five_hour_remaining_pct: 90,
                five_hour_reset_at: null,
              },
            },
          },
        }),
        makeAccount(),
      ],
      decision: {
        account_id: 'cliacc_vps',
        account_label: 'Conta 2 (VPS)',
        account_kind: 'ssh_remote',
        effective_mode: 'auto',
        scope: 'global',
        quota_group: 'gemini',
        reason: 'auto sticky conversation cache (Conta 2 (VPS))',
        switched_by_quota: false,
        candidate_ids: ['cliacc_vps', 'cliacc_local'],
      },
      recent_bindings: [
        {
          conversation_id: 'conv_recent_1',
          title: 'Deploy produção',
          account_id: 'cliacc_vps',
          account_label: 'Conta 2 (VPS)',
          account_kind: 'ssh_remote',
          mode: 'inherit',
          route: 'ssh:primary',
          updated_at: '2026-12-18T12:30:00Z',
        },
      ],
    })

    const leakedEscape = vi.fn()
    window.addEventListener('keydown', leakedEscape)

    try {
      render(
        <CliAccountSwitcher
          overview={richOverview}
          conversationId="chat_99"
          onSelectMode={onSelectMode}
          onSetPrimary={onSetPrimary}
          onTestAccount={onTestAccount}
        />,
      )

      await user.click(screen.getByTestId('cli-account-switcher-trigger'))
      const panel = screen.getByTestId('cli-account-switcher-panel')
      expect(panel).toBeInTheDocument()

      // Portuguese summary replaces raw technical English string.
      const summary = screen.getByTestId('cli-account-switcher-summary')
      expect(summary).toHaveTextContent('Próximo turno nesta aba: Conta 2 (VPS)')
      expect(summary).toHaveTextContent('preservar o cache')
      expect(panel).not.toHaveTextContent('auto sticky conversation cache')

      // Claude/GPT subquota is displayed when available.
      expect(screen.getByTestId('cli-account-subquota-cliacc_vps')).toHaveTextContent('82% livre')

      // Change primary account in Auto mode.
      await user.click(screen.getByTestId('cli-account-primary-cliacc_local'))
      expect(onSetPrimary).toHaveBeenCalledWith('cliacc_local')

      // Test routes displays latency feedback.
      await user.click(screen.getByTestId('cli-account-test-routes-btn'))
      expect(onTestAccount).toHaveBeenCalledWith('cliacc_vps')
      expect(await screen.findByTestId('cli-account-route-test-results')).toHaveTextContent('19 ms')

      // Expand collapsible recent bindings.
      await user.click(screen.getByTestId('cli-account-recent-bindings-toggle'))
      const recentList = screen.getByTestId('cli-account-recent-bindings-list')
      expect(recentList).toHaveTextContent('Deploy produção')
      expect(recentList).toHaveTextContent('SSH direta')

      // Pressing Escape closes the popover and stops propagation so it cannot cancel an active turn.
      const escEvent = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
      const dispatched = panel.dispatchEvent(escEvent)
      expect(dispatched).toBe(false)
      expect(escEvent.defaultPrevented).toBe(true)
      expect(leakedEscape).not.toHaveBeenCalled()
      await waitFor(() => {
        expect(screen.queryByTestId('cli-account-switcher-panel')).not.toBeInTheDocument()
      })
    } finally {
      window.removeEventListener('keydown', leakedEscape)
    }
  })

  it('maps error status to danger dot and label, and guards Alt+Shift+C shortcut against Ctrl/Meta and keyboard capture surfaces', async () => {
    expect(accountStatusLabel('error')).toBe('Erro')

    const base = makeOverview()
    const errorOverview = makeOverview({
      accounts: [
        { ...base.accounts[0], status: 'error', last_error: 'Erro de proxy' },
        base.accounts[1],
      ],
    })

    const { container } = render(
      <div>
        <div data-orin-pc-keyboard-capture="true">
          <input data-testid="captured-input" />
        </div>
        <CliAccountSwitcher
          overview={errorOverview}
          conversationId="conv_err"
          onSelectMode={vi.fn()}
        />
      </div>,
    )

    const trigger = screen.getByTestId('cli-account-switcher-trigger')
    expect(trigger.querySelector('.cli-account-switcher__dot--danger')).not.toBeNull()

    // Ctrl+Alt+Shift+C and Meta+Alt+Shift+C must NOT toggle the switcher.
    act(() => {
      window.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'C', altKey: true, shiftKey: true, ctrlKey: true, bubbles: true }),
      )
      window.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'C', altKey: true, shiftKey: true, metaKey: true, bubbles: true }),
      )
    })
    expect(screen.queryByTestId('cli-account-switcher-panel')).not.toBeInTheDocument()

    // Alt+Shift+C inside a keyboard-capture surface (e.g. embedded remote desktop) must NOT open.
    const capturedInput = screen.getByTestId('captured-input')
    capturedInput.focus()
    act(() => {
      capturedInput.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'C', altKey: true, shiftKey: true, bubbles: true }),
      )
    })
    expect(screen.queryByTestId('cli-account-switcher-panel')).not.toBeInTheDocument()
    capturedInput.blur()
    expect(container.querySelector('[data-testid="cli-account-switcher-panel"]')).toBeNull()

    // Plain Alt+Shift+C outside keyboard capture opens the switcher cleanly.
    act(() => {
      window.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'C', altKey: true, shiftKey: true, bubbles: true }),
      )
    })
    expect(await screen.findByTestId('cli-account-switcher-panel')).toBeInTheDocument()
    expect(screen.getByTestId('cli-account-switcher-panel')).toHaveTextContent('Erro')
  })
})

describe('useCliAccounts silentReload AbortController', () => {
  it('aborts an in-flight silentReload on conversation switch so stale responses never overwrite the new tab', async () => {
    const conv1Overview = makeOverview({
      decision: {
        ...makeOverview().decision,
        account_id: 'cliacc_vps',
        account_label: 'Conta 2 (VPS)',
      },
      conversation_binding: {
        conversation_id: 'conv-1',
        mode: 'auto',
        fixed_account_id: null,
        sticky_account_id: 'cliacc_vps',
        last_used_account_id: 'cliacc_vps',
        last_route: 'ssh:primary',
        updated_at: '2026-12-18T12:00:00Z',
      },
    })
    const conv2Overview = makeOverview({
      decision: {
        ...makeOverview().decision,
        account_id: 'cliacc_local',
        account_label: 'Conta 1 (PC)',
        account_kind: 'local_default',
      },
      conversation_binding: {
        conversation_id: 'conv-2',
        mode: 'fixed',
        fixed_account_id: 'cliacc_local',
        sticky_account_id: null,
        last_used_account_id: 'cliacc_local',
        last_route: 'local',
        updated_at: '2026-12-18T12:01:00Z',
      },
    })

    let resolveSilentConv1: ((value: CliAccountsOverview) => void) | null = null
    let silentConv1Signal: AbortSignal | undefined
    let conv1CallCount = 0

    const client = {
      request: vi.fn(
        (req: {
          path: string
          query?: Record<string, string>
          signal?: AbortSignal
          parse?: (v: unknown) => unknown
        }) => {
          const cid = req.query?.conversation_id
          if (cid === 'conv-1') {
            conv1CallCount += 1
            if (conv1CallCount === 1) {
              return Promise.resolve(req.parse ? req.parse(conv1Overview) : conv1Overview)
            }
            silentConv1Signal = req.signal
            return new Promise((resolve) => {
              resolveSilentConv1 = (raw) => resolve(req.parse ? req.parse(raw) : raw)
            })
          }
          if (cid === 'conv-2') {
            return Promise.resolve(req.parse ? req.parse(conv2Overview) : conv2Overview)
          }
          throw new Error(`Unexpected conversation_id: ${String(cid)}`)
        },
      ),
      createMutationIntent: vi.fn(() => ({ idempotencyKey: 'k-silent' })),
    } as unknown as ApiClient

    function Harness({ conversationId }: { conversationId: string }) {
      const state = useCliAccounts({
        client,
        provider: 'google-antigravity',
        conversationId,
      })
      return (
        <div data-testid="hook-state">
          {state.overview
            ? `${state.overview.conversation_binding?.conversation_id ?? 'none'}:${state.overview.decision.account_id}`
            : 'empty'}
        </div>
      )
    }

    const { rerender } = render(<Harness conversationId="conv-1" />)
    await waitFor(() => {
      expect(screen.getByTestId('hook-state')).toHaveTextContent('conv-1:cliacc_vps')
    })

    // Trigger background silentReload via window focus; keep its request in flight.
    act(() => {
      window.dispatchEvent(new Event('focus'))
    })
    await waitFor(() => {
      expect(resolveSilentConv1).not.toBeNull()
    })
    expect(silentConv1Signal).toBeDefined()
    expect(silentConv1Signal?.aborted).toBe(false)

    // Switch active tab to conv-2 while conv-1 silentReload is still in flight.
    rerender(<Harness conversationId="conv-2" />)
    await waitFor(() => {
      expect(screen.getByTestId('hook-state')).toHaveTextContent('conv-2:cliacc_local')
    })
    expect(silentConv1Signal?.aborted).toBe(true)

    // Late resolution of conv-1's silentReload must be ignored and must NOT overwrite conv-2 state.
    await act(async () => {
      resolveSilentConv1?.(conv1Overview)
      await Promise.resolve()
    })
    expect(screen.getByTestId('hook-state')).toHaveTextContent('conv-2:cliacc_local')
  })
})

describe('cliAccounts API client query handling', () => {
  it('passes query parameters separately from path so ApiClient.safeUrl accepts them', async () => {
    const requestedUrls: string[] = []
    const fetchImpl: typeof fetch = vi.fn(async (input) => {
      requestedUrls.push(String(input))
      return new Response(JSON.stringify(makeOverview()), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    })
    const realClient = new ApiClient({
      baseUrl: 'http://127.0.0.1:8000',
      fetchImpl,
      maxAttempts: 1,
    })

    const overview = await getCliAccountsOverview(realClient, 'google-antigravity', {
      conversationId: 'conv_abc',
      model: 'gemini-4-neon-xhigh',
    })
    expect(overview.provider).toBe('google-antigravity')
    expect(requestedUrls[0]).toBe(
      'http://127.0.0.1:8000/v1/providers/google-antigravity/accounts?conversation_id=conv_abc&model=gemini-4-neon-xhigh',
    )

    await refreshCliAccountQuotas(realClient, 'google-antigravity', { conversationId: 'conv_abc' })
    expect(requestedUrls[1]).toBe(
      'http://127.0.0.1:8000/v1/providers/google-antigravity/accounts/refresh-quotas?conversation_id=conv_abc',
    )

    await deleteCliAccount(realClient, 'google-antigravity', 'cliacc_local', { purgeProfileDir: true })
    expect(requestedUrls[2]).toBe(
      'http://127.0.0.1:8000/v1/providers/google-antigravity/accounts/cliacc_local?purge_profile_dir=true',
    )

    // Also ensure request options never embed '?' inside `path`.
    const spyRequest = vi.fn(async (req: { path: string; query?: Record<string, unknown>; parse?: (v: unknown) => unknown }) => {
      expect(req.path).not.toContain('?')
      return req.parse ? req.parse(makeOverview()) : undefined
    })
    const spyClient = {
      request: spyRequest,
      createMutationIntent: vi.fn(() => ({ idempotencyKey: 'k1' })),
    } as unknown as ApiClient
    await getCliAccountsOverview(spyClient, 'google-antigravity', { conversationId: 'c1', model: 'm1' })
    expect(spyRequest).toHaveBeenLastCalledWith(
      expect.objectContaining({
        path: '/v1/providers/google-antigravity/accounts',
        query: { conversation_id: 'c1', model: 'm1' },
      }),
    )
  })
})

describe('CliAccountsPanel', () => {
  it('renders accounts, creates a new SSH remote account, and completes OAuth login flow', async () => {
    const user = userEvent.setup()
    let currentOverview = makeOverview({
      accounts: [makeAccount()],
      routing: {
        mode: 'auto',
        primary_account_id: 'cliacc_local',
        fixed_account_id: null,
        weekly_switch_pct: 85,
        five_hour_switch_pct: 80,
        sticky_by_conversation: true,
        fallback_to_local: true,
        stage_media_to_remote: true,
        updated_at: '2026-12-18T12:00:00Z',
      },
      decision: {
        account_id: 'cliacc_local',
        account_label: 'Conta 1 (PC)',
        account_kind: 'local_default',
        effective_mode: 'auto',
        scope: 'global',
        quota_group: 'gemini',
        reason: 'primary_auto',
        switched_by_quota: false,
        candidate_ids: ['cliacc_local'],
      },
    })

    const createdRemote = makeAccount({
      id: 'cliacc_new_vps',
      label: 'VPS Produção',
      account_kind: 'ssh_remote',
      position: 1,
      email: null,
      status: 'auth_required',
      config: { ssh_host: 'vps-prod', remote_home: '~/.orin-cli-accounts/antigravity', remote_binary: 'agy' },
    })

    const client = createMockClient((req) => {
      if (req.path === '/v1/providers/google-antigravity/accounts' && (!req.method || req.method === 'GET')) {
        return currentOverview
      }
      if (req.path === '/v1/providers/google-antigravity/accounts' && req.method === 'POST') {
        currentOverview = {
          ...currentOverview,
          accounts: [...currentOverview.accounts, createdRemote],
        }
        return { account: createdRemote }
      }
      if (req.path === '/v1/providers/google-antigravity/accounts/cliacc_new_vps/login/start' && req.method === 'POST') {
        return {
          session_id: 'clilogin_abc',
          auth_url: 'https://accounts.google.com/o/oauth2/auth?client_id=test',
          expires_at: '2026-12-18T12:05:00Z',
          expires_in_seconds: 300,
        }
      }
      if (req.path === '/v1/providers/google-antigravity/accounts/cliacc_new_vps/login/complete' && req.method === 'POST') {
        const loggedIn = { ...createdRemote, email: 'vps-user@example.com', status: 'active' as const }
        currentOverview = {
          ...currentOverview,
          accounts: [currentOverview.accounts[0], loggedIn],
        }
        return {
          ok: true,
          email: 'vps-user@example.com',
          account: loggedIn,
        }
      }
      throw new Error(`Unexpected request: ${req.method ?? 'GET'} ${req.path}`)
    })

    render(<CliAccountsPanel client={client} provider="google-antigravity" />)

    expect(await screen.findByTestId('cli-accounts-panel')).toBeInTheDocument()
    expect(screen.getByText('Conta 1 (PC)')).toBeInTheDocument()

    // Open add form and create an SSH remote account
    await user.click(screen.getByTestId('cli-accounts-add-toggle'))
    await user.type(screen.getByTestId('cli-account-label-input'), 'VPS Produção')
    await user.selectOptions(screen.getByTestId('cli-account-kind-select'), 'ssh_remote')
    await user.type(screen.getByTestId('cli-account-ssh-host-input'), 'vps-prod')
    await user.click(screen.getByTestId('cli-accounts-create-submit'))

    expect(await screen.findByText('VPS Produção')).toBeInTheDocument()

    // Start OAuth --no-browser login and submit authorization code
    await user.click(screen.getByTestId('cli-account-login-btn-cliacc_new_vps'))
    expect(await screen.findByTestId('cli-account-login-form')).toBeInTheDocument()
    expect(
      screen.getByText('https://accounts.google.com/o/oauth2/auth?client_id=test'),
    ).toBeInTheDocument()

    await user.type(screen.getByTestId('cli-account-login-code-input'), '4/0TEST_OAUTH_CODE')
    await user.click(screen.getByTestId('cli-account-login-complete-btn'))

    await waitFor(() => {
      expect(screen.getByText('Login concluído para vps-user@example.com.')).toBeInTheDocument()
      expect(screen.getByTestId('cli-account-card-cliacc_new_vps')).toHaveTextContent('vps-user@example.com')
    })
  })
})
