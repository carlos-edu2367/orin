import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import type { CliAccountsOverview } from '../../../api/cliAccounts'
import type { ProviderQuota } from '../../../api/quota'
import { QuotaPanel } from '../../settings/QuotaPanel'
import {
  mergeSubscriptionsWithCliAccount,
  resolveActiveCliAccount,
  shortCliAccountLabel,
} from '../activeCliAccountQuota'
import { Composer } from '../Composer'
import { QuotaPopover } from '../QuotaPopover'

const NOW_MS = Date.parse('2026-12-20T04:15:00Z')

function makeOverview(activeAccountId: 'acc-1' | 'acc-2', includeAcc2Quota = true): CliAccountsOverview {
  return {
    provider: 'google-antigravity',
    accounts: [
      {
        id: 'acc-1',
        provider: 'google-antigravity',
        label: 'Conta 1 (PC Local)',
        email: 'local@example.com',
        account_kind: 'local_default',
        position: 0,
        enabled: true,
        status: 'active',
        cooldown_until: null,
        config: {},
        has_proxy: false,
        proxy_url_masked: null,
        last_quota: {
          observed_at: '2026-12-20T04:12:00Z',
          groups: {
            gemini: {
              name: 'Gemini',
              weekly_used_pct: 76.4,
              weekly_remaining_pct: 23.6,
              weekly_reset_at: '2026-12-23T16:51:02Z',
              five_hour_used_pct: 2.3,
              five_hour_remaining_pct: 97.7,
              five_hour_reset_at: '2026-12-20T08:39:38Z',
            },
            claude_gpt: {
              name: 'Claude e GPT',
              weekly_used_pct: 0,
              weekly_remaining_pct: 100,
              weekly_reset_at: null,
              five_hour_used_pct: 0,
              five_hour_remaining_pct: 100,
              five_hour_reset_at: null,
            },
          },
        },
        last_health: null,
        last_error: null,
        created_at: '2026-12-19T00:00:00Z',
        updated_at: '2026-12-20T04:12:00Z',
      },
      {
        id: 'acc-2',
        provider: 'google-antigravity',
        label: 'Conta 2 (VPS Remota)',
        email: 'remote@example.com',
        account_kind: 'ssh_remote',
        position: 1,
        enabled: true,
        status: 'active',
        cooldown_until: null,
        config: { ssh_host: 'remote-host' },
        has_proxy: false,
        proxy_url_masked: null,
        last_quota: includeAcc2Quota
          ? {
              observed_at: '2026-12-20T04:13:00Z',
              groups: {
                gemini: {
                  name: 'Gemini',
                  weekly_used_pct: 2.8,
                  weekly_remaining_pct: 97.2,
                  weekly_reset_at: '2026-12-25T13:26:32Z',
                  five_hour_used_pct: 4.1,
                  five_hour_remaining_pct: 95.9,
                  five_hour_reset_at: '2026-12-20T05:30:13Z',
                },
                claude_gpt: {
                  name: 'Claude e GPT',
                  weekly_used_pct: 0,
                  weekly_remaining_pct: 100,
                  weekly_reset_at: null,
                  five_hour_used_pct: 0,
                  five_hour_remaining_pct: 100,
                  five_hour_reset_at: null,
                },
              },
            }
          : null,
        last_health: null,
        last_error: null,
        created_at: '2026-12-19T00:00:00Z',
        updated_at: '2026-12-20T04:13:00Z',
      },
    ],
    routing: {
      mode: 'fixed',
      primary_account_id: 'acc-2',
      fixed_account_id: activeAccountId,
      weekly_switch_pct: 85,
      five_hour_switch_pct: 80,
      sticky_by_conversation: true,
      fallback_to_local: true,
      stage_media_to_remote: true,
      updated_at: '2026-12-20T04:00:00Z',
    },
    conversation_binding: null,
    decision: {
      account_id: activeAccountId,
      account_label: activeAccountId === 'acc-2' ? 'Conta 2 (VPS Remota)' : 'Conta 1 (PC Local)',
      account_kind: activeAccountId === 'acc-2' ? 'ssh_remote' : 'local_default',
      effective_mode: 'fixed_global',
      scope: 'global',
      quota_group: 'gemini',
      reason: 'fixed account',
      switched_by_quota: false,
      candidate_ids: [activeAccountId],
    },
  }
}

const BASE_SUBSCRIPTIONS: ProviderQuota[] = [
  {
    provider: 'anthropic-cli',
    windows: [
      {
        kind: 'five_hour',
        used_percent: 30,
        resets_at: '2026-12-20T08:00:00Z',
        status: 'allowed',
        scope_model: null,
      },
    ],
    confidence: 'measured',
    observed_at: '2026-12-20T04:10:00Z',
    age_seconds: 300,
    source: 'claude_usage_cache',
    orin_usage: {
      five_hour: { tokens: 12000, calls: 2 },
      seven_day: { tokens: 80000, calls: 11 },
    },
  },
  {
    provider: 'google-antigravity',
    windows: [
      {
        kind: 'seven_day',
        used_percent: 76.4,
        resets_at: '2026-12-23T16:51:02Z',
        status: 'allowed',
        scope_model: 'Gemini',
      },
      {
        kind: 'five_hour',
        used_percent: 2.3,
        resets_at: '2026-12-20T08:39:38Z',
        status: 'allowed',
        scope_model: 'Gemini',
      },
    ],
    confidence: 'measured',
    observed_at: '2026-12-20T04:12:00Z',
    age_seconds: 180,
    source: 'agy_usage_command',
    orin_usage: {
      five_hour: { tokens: 50000, calls: 8 },
      seven_day: { tokens: 400000, calls: 60 },
    },
  },
]

describe('activeCliAccountQuota', () => {
  it('returns null and leaves subscriptions untouched when fewer than 2 enabled accounts exist', () => {
    const single = makeOverview('acc-1')
    single.accounts = [single.accounts[0]]
    expect(resolveActiveCliAccount(single)).toBeNull()
    expect(mergeSubscriptionsWithCliAccount(BASE_SUBSCRIPTIONS, single)).toEqual(BASE_SUBSCRIPTIONS)
  })

  it('replaces google-antigravity telemetry with active Account 2 while preserving other providers and Orin usage', () => {
    const merged = mergeSubscriptionsWithCliAccount(BASE_SUBSCRIPTIONS, makeOverview('acc-2'))
    const claude = merged.find((entry) => entry.provider === 'anthropic-cli')
    const agy = merged.find((entry) => entry.provider === 'google-antigravity')

    expect(claude).toEqual(BASE_SUBSCRIPTIONS[0])
    expect(agy).toBeDefined()
    expect(agy?.account_label).toBe('Conta 2 (VPS Remota)')
    expect(agy?.account_kind).toBe('ssh_remote')
    expect(agy?.orin_usage).toEqual(BASE_SUBSCRIPTIONS[1].orin_usage)
    expect(agy?.windows.find((w) => w.kind === 'five_hour' && w.scope_model === 'Gemini')?.used_percent).toBe(4.1)
    expect(agy?.windows.find((w) => w.kind === 'seven_day' && w.scope_model === 'Gemini')?.used_percent).toBe(2.8)
  })

  it('never leaks local_default /v1/quota numbers onto an unprobed remote account', () => {
    const merged = mergeSubscriptionsWithCliAccount(BASE_SUBSCRIPTIONS, makeOverview('acc-2', false))
    const agy = merged.find((entry) => entry.provider === 'google-antigravity')
    expect(agy?.account_label).toBe('Conta 2 (VPS Remota)')
    expect(agy?.confidence).toBe('unknown')
    expect(agy?.windows).toEqual([])
  })

  it('strips parenthesized suffixes for compact account pills', () => {
    expect(shortCliAccountLabel('Conta 2 (VPS Remota)')).toBe('Conta 2')
    expect(shortCliAccountLabel('Conta Principal')).toBe('Conta Principal')
  })
})

describe('QuotaPopover & Composer active CLI account sync', () => {
  it('renders active Account 2 quota in QuotaRing and QuotaPopover and triggers both refresh callbacks', async () => {
    const user = userEvent.setup()
    const onRefresh = vi.fn()
    const onRefreshCliQuotas = vi.fn()

    render(
      <Composer
        value=""
        onChange={vi.fn()}
        onSubmit={vi.fn()}
        cliAccountControl={{
          overview: makeOverview('acc-2'),
          onSelectMode: vi.fn(),
          onRefreshQuotas: onRefreshCliQuotas,
          onOpenSettings: vi.fn(),
        }}
        quotaControl={{
          provider: 'google-antigravity',
          subscriptions: BASE_SUBSCRIPTIONS,
          displayEnabled: true,
          onRefresh,
          nowMs: NOW_MS,
        }}
      />,
    )

    const ring = screen.getByTestId('quota-ring-trigger')
    expect(ring).toHaveTextContent('4%')
    expect(ring).toHaveAttribute('data-tone', 'ok')
    expect(ring).toHaveAttribute('aria-label', 'Cota Antigravity (Conta 2 (VPS Remota)): 4%')
    expect(ring.getAttribute('title')).toContain('Antigravity · Conta 2 (VPS Remota)')

    await user.click(ring)
    const dialog = screen.getByTestId('quota-popover-panel')
    const agyCard = within(dialog).getByTestId('quota-card-google-antigravity')
    const pill = within(agyCard).getByTestId('quota-card-account-google-antigravity')
    expect(pill).toHaveTextContent('Conta 2')
    expect(pill).toHaveClass('is-remote')
    expect(agyCard).toHaveTextContent('3%')
    expect(agyCard).not.toHaveTextContent('76%')

    await user.click(within(dialog).getByRole('button', { name: 'Atualizar' }))
    expect(onRefresh).toHaveBeenCalled()
    expect(onRefreshCliQuotas).toHaveBeenCalledTimes(1)
  })

  it('switches immediately from Account 2 back to Account 1 when cliAccountControl overview changes', () => {
    const { rerender } = render(
      <QuotaPopover
        provider="google-antigravity"
        subscriptions={mergeSubscriptionsWithCliAccount(BASE_SUBSCRIPTIONS, makeOverview('acc-2'))}
        nowMs={NOW_MS}
      />,
    )
    expect(screen.getByTestId('quota-ring-trigger')).toHaveTextContent('4%')

    rerender(
      <QuotaPopover
        provider="google-antigravity"
        subscriptions={mergeSubscriptionsWithCliAccount(BASE_SUBSCRIPTIONS, makeOverview('acc-1'))}
        nowMs={NOW_MS}
      />,
    )
    const ring = screen.getByTestId('quota-ring-trigger')
    expect(ring).toHaveTextContent('76%')
    expect(ring).toHaveAttribute('data-tone', 'warn')
    expect(ring).toHaveAttribute('aria-label', 'Cota Antigravity (Conta 1 (PC Local)): 76%')
  })

  it('syncs Settings QuotaPanel with active global Antigravity account and refreshes CLI quotas on Atualizar', async () => {
    const user = userEvent.setup()
    const overview = makeOverview('acc-2')
    const calls: string[] = []
    const fetchImpl = vi.fn<typeof fetch>((input, init) => {
      const url = String(input)
      calls.push(`${init?.method ?? 'GET'} ${url}`)
      if (url.includes('/v1/providers/google-antigravity/accounts/refresh-quotas')) {
        return Promise.resolve(
          new Response(JSON.stringify(overview), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      if (url.includes('/v1/providers/google-antigravity/accounts')) {
        return Promise.resolve(
          new Response(JSON.stringify(overview), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      if (url.includes('/v1/quota')) {
        return Promise.resolve(
          new Response(JSON.stringify({ subscriptions: BASE_SUBSCRIPTIONS }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }))
    })

    const client = new ApiClient({ baseUrl: 'http://localhost', fetchImpl, maxAttempts: 1 })
    render(<QuotaPanel client={client} items={[]} onSave={vi.fn()} nowMs={NOW_MS} />)

    const agyCard = await screen.findByTestId('quota-card-google-antigravity')
    await waitFor(() => {
      expect(within(agyCard).getByTestId('quota-card-account-google-antigravity')).toHaveTextContent('Conta 2')
    })
    expect(agyCard).toHaveTextContent('4%')
    expect(agyCard).toHaveTextContent('3%')
    expect(agyCard).not.toHaveTextContent('76%')

    await user.click(screen.getByRole('button', { name: 'Atualizar' }))
    await waitFor(() => {
      expect(calls.some((entry) => entry.includes('POST') && entry.includes('refresh-quotas'))).toBe(true)
    })
  })
})
