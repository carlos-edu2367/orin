import type { ReactElement } from 'react'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { I18nProvider, type UiLocale } from '../../../i18n'
import {
  PulseProactiveMessageExtras,
  extractLinkPreviews,
  extractProactiveActionGroup,
  sanitizeExternalHttpUrl,
} from '../PulseProactiveMessageExtras'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function renderExtras(
  ui: ReactElement,
  locale: UiLocale = 'en',
) {
  return render(<I18nProvider initialLocale={locale}>{ui}</I18nProvider>)
}

describe('PulseProactiveMessageExtras', () => {
  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('sanitizes external URLs and renders up to 3 compact link preview cards', () => {
    expect(sanitizeExternalHttpUrl('https://example.com/a')).toBe('https://example.com/a')
    expect(sanitizeExternalHttpUrl('http://example.com/b')).toBe('http://example.com/b')
    expect(sanitizeExternalHttpUrl('javascript:alert(1)')).toBeNull()
    expect(sanitizeExternalHttpUrl('data:text/html,hi')).toBeNull()
    expect(sanitizeExternalHttpUrl('ftp://example.com/file')).toBeNull()
    expect(sanitizeExternalHttpUrl("https://sqlite.org'@evil.museum")).toBeNull()
    expect(sanitizeExternalHttpUrl('https://user:pass@evil.museum/x')).toBeNull()
    expect(sanitizeExternalHttpUrl('https://:secret@evil.museum/x')).toBeNull()

    const previews = extractLinkPreviews({
      link_previews: [
        {
          url: 'javascript:alert(1)',
          domain: 'evil.local',
          title: 'Should be dropped',
        },
        {
          url: 'https://www.docs.orin.dev/pulse',
          domain: 'spoofed.bank.example',
          title: 'Pulse architecture guide',
          description: 'How proactive messaging works.',
        },
        {
          url: 'https://github.com/orin/repo',
          domain: 'github.com',
          title: 'Orin repository',
        },
        {
          url: 'http://status.orin.dev/incidents',
          domain: 'status.orin.dev',
          title: 'Status page',
        },
        {
          url: 'https://extra.orin.dev/fourth',
          domain: 'extra.orin.dev',
          title: 'Fourth item capped out',
        },
      ],
    })
    expect(previews).toHaveLength(3)
    expect(previews[0].domain).toBe('docs.orin.dev')
    expect(previews.map((p) => p.title)).toEqual([
      'Pulse architecture guide',
      'Orin repository',
      'Status page',
    ])

    renderExtras(
      <PulseProactiveMessageExtras
        message={{
          message_id: 'msg-links',
          metadata: {
            link_previews: [
              {
                url: 'javascript:alert(1)',
                domain: 'bad.example',
                title: 'Blocked XSS',
              },
              {
                url: 'https://www.docs.orin.dev/pulse',
                domain: 'spoofed.bank.example',
                title: 'Pulse architecture guide',
                description: 'How proactive messaging works.',
              },
            ],
          },
        }}
      />,
    )

    const listItems = screen.getAllByRole('listitem')
    expect(listItems).toHaveLength(1)
    expect(listItems[0].tagName).toBe('DIV')

    const cards = screen.getAllByTestId('pulse-link-preview-card')
    expect(cards).toHaveLength(1)
    expect(cards[0].tagName).toBe('A')
    expect(cards[0]).not.toHaveAttribute('role')
    expect(listItems[0]).toContainElement(cards[0])
    expect(cards[0]).toHaveAttribute('href', 'https://www.docs.orin.dev/pulse')
    expect(cards[0]).toHaveAttribute('target', '_blank')
    expect(cards[0]).toHaveAttribute('rel', 'noopener noreferrer')
    expect(cards[0]).toHaveTextContent('docs.orin.dev')
    expect(cards[0]).not.toHaveTextContent('spoofed.bank.example')
    expect(cards[0]).toHaveTextContent('Pulse architecture guide')
    expect(cards[0]).toHaveTextContent('How proactive messaging works.')
    expect(screen.queryByText('Blocked XSS')).not.toBeInTheDocument()
  })

  it('resolves proactive_actions via POST /v1/pulses/{id}/actions/resolve and transitions to resolved pill', async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      jsonResponse({
        resolution_id: 'res_123',
        status: 'resolved',
        execution_status: 'queued',
        dispatched: true,
      }),
    )
    const client = new ApiClient({ fetchImpl: fetchMock, maxAttempts: 1 })
    const onActionResolved = vi.fn()

    renderExtras(
      <PulseProactiveMessageExtras
        pulseId="pulse-main"
        client={client}
        onActionResolved={onActionResolved}
        message={{
          message_id: 'msg-proactive-1',
          metadata: {
            proactive_actions: {
              action_group_id: 'grp_42',
              prompt: 'Want me to open a fix PR?',
              options: [
                { id: 'opt_yes', label: 'Yes, draft it', decision: 'approve', style: 'primary' },
                { id: 'opt_later', label: 'Remind me later', decision: 'snooze', style: 'secondary' },
                { id: 'opt_no', label: 'Skip', decision: 'reject', style: 'secondary' },
                { id: 'opt_fourth', label: 'Capped fourth', style: 'secondary' },
              ],
            },
          },
        }}
      />,
    )

    expect(screen.getByTestId('proactive-action-prompt')).toHaveTextContent(
      'Want me to open a fix PR?',
    )
    expect(screen.getByRole('region', { name: 'Quick actions' })).toBeInTheDocument()
    expect(screen.getByRole('group', { name: 'Want me to open a fix PR?' })).toBeInTheDocument()
    expect(screen.getByTestId('proactive-action-chip-opt_yes')).toHaveClass(
      'pulse-proactive-actions__chip--primary',
    )
    expect(screen.getByTestId('proactive-action-chip-opt_later')).toBeInTheDocument()
    expect(screen.getByTestId('proactive-action-chip-opt_no')).toBeInTheDocument()
    expect(screen.queryByTestId('proactive-action-chip-opt_fourth')).not.toBeInTheDocument()

    fireEvent.click(screen.getByTestId('proactive-action-chip-opt_yes'))

    await waitFor(() => {
      expect(screen.getByTestId('proactive-action-resolved-pill')).toBeInTheDocument()
    })

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [reqUrl, reqInit] = fetchMock.mock.calls[0]
    expect(String(reqUrl)).toContain('/v1/pulses/pulse-main/actions/resolve')
    expect(reqInit?.method).toBe('POST')
    expect(JSON.parse(String(reqInit?.body))).toEqual({
      message_id: 'msg-proactive-1',
      group_id: 'grp_42',
      option_id: 'opt_yes',
      resolved_via: 'web',
    })
    expect(screen.getByTestId('proactive-action-resolved-pill')).toHaveTextContent(
      'Chosen: Yes, draft it',
    )
    expect(onActionResolved).toHaveBeenCalledTimes(1)
  })

  it('handles real backend 409 conflict codes (action_in_progress, action_option_mismatch, pulse_conflict) and 500 failure cleanly', async () => {
    // 1. action_in_progress
    const onReloadInProgress = vi.fn()
    const fetchInProgress = vi.fn<typeof fetch>().mockResolvedValue(
      jsonResponse(
        {
          code: 'action_in_progress',
          error: {
            code: 'action_in_progress',
            category: 'CONFLICT',
            message: 'Action resolution is currently in progress.',
            message_key: 'action_in_progress',
            retryable: true,
          },
        },
        409,
      ),
    )
    const inProgressClient = new ApiClient({ fetchImpl: fetchInProgress, maxAttempts: 1 })

    const first = renderExtras(
      <PulseProactiveMessageExtras
        pulseId="pulse-main"
        client={inProgressClient}
        onConflictReload={onReloadInProgress}
        message={{
          message_id: 'msg-in-progress',
          metadata: {
            proactive_actions: {
              action_group_id: 'grp_in_progress',
              options: [
                { id: 'opt_a', label: 'Approve', style: 'primary' },
                { id: 'opt_b', label: 'Skip', style: 'secondary' },
              ],
            },
          },
        }}
      />,
    )

    fireEvent.click(screen.getByTestId('proactive-action-chip-opt_a'))
    await waitFor(() => {
      expect(screen.getByTestId('proactive-action-notice')).toHaveTextContent(
        'This action is already being processed.',
      )
    })
    expect(onReloadInProgress).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('proactive-action-resolved-pill')).not.toBeInTheDocument()
    first.unmount()

    // 2. action_option_mismatch with resolved_option_id from backend
    const onReloadMismatch = vi.fn()
    const fetchMismatch = vi.fn<typeof fetch>().mockResolvedValue(
      jsonResponse(
        {
          code: 'action_option_mismatch',
          resolved_option_id: 'opt_b',
          error: {
            code: 'action_option_mismatch',
            category: 'CONFLICT',
            message: 'Action group grp_mismatch is bound to option opt_b.',
            message_key: 'action_option_mismatch',
            resolved_option_id: 'opt_b',
            retryable: false,
          },
        },
        409,
      ),
    )
    const mismatchClient = new ApiClient({ fetchImpl: fetchMismatch, maxAttempts: 1 })

    const second = renderExtras(
      <PulseProactiveMessageExtras
        pulseId="pulse-main"
        client={mismatchClient}
        onConflictReload={onReloadMismatch}
        message={{
          message_id: 'msg-mismatch',
          metadata: {
            proactive_actions: {
              action_group_id: 'grp_mismatch',
              options: [
                { id: 'opt_a', label: 'Approve', style: 'primary' },
                { id: 'opt_b', label: 'Skip', style: 'secondary' },
              ],
            },
          },
        }}
      />,
    )

    fireEvent.click(screen.getByTestId('proactive-action-chip-opt_a'))
    await waitFor(() => {
      expect(screen.getByTestId('proactive-action-resolved-pill')).toHaveTextContent(
        'Chosen: Skip',
      )
    })
    expect(screen.getByTestId('proactive-action-notice')).toHaveTextContent(
      'This action was already handled.',
    )
    expect(onReloadMismatch).toHaveBeenCalledTimes(1)
    second.unmount()

    // 3. pulse_conflict (e.g. initiative cannot be approved from current state)
    const onReloadPulseConflict = vi.fn()
    const fetchPulseConflict = vi.fn<typeof fetch>().mockResolvedValue(
      jsonResponse(
        {
          error: {
            code: 'pulse_conflict',
            category: 'CONFLICT',
            message: 'Initiative cannot be approved from its current state.',
            message_key: 'pulse_conflict',
            retryable: false,
          },
        },
        409,
      ),
    )
    const pulseConflictClient = new ApiClient({ fetchImpl: fetchPulseConflict, maxAttempts: 1 })

    const third = renderExtras(
      <PulseProactiveMessageExtras
        pulseId="pulse-main"
        client={pulseConflictClient}
        onConflictReload={onReloadPulseConflict}
        message={{
          message_id: 'msg-pulse-conflict',
          metadata: {
            proactive_actions: {
              action_group_id: 'grp_conflict',
              options: [{ id: 'opt_a', label: 'Approve', style: 'primary' }],
            },
          },
        }}
      />,
    )

    fireEvent.click(screen.getByTestId('proactive-action-chip-opt_a'))
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent(
        'This action can no longer be completed in its current state.',
      )
    })
    expect(screen.getByTestId('proactive-action-notice')).not.toHaveTextContent(
      'This action was already handled.',
    )
    expect(screen.queryByTestId('proactive-action-resolved-pill')).not.toBeInTheDocument()
    expect(onReloadPulseConflict).toHaveBeenCalledTimes(1)
    third.unmount()

    // 4. 500 server failure
    const fetchError = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse({ detail: 'boom' }, 500))
    const errClient = new ApiClient({ fetchImpl: fetchError, maxAttempts: 1 })

    renderExtras(
      <PulseProactiveMessageExtras
        pulseId="pulse-main"
        client={errClient}
        message={{
          message_id: 'msg-err',
          metadata: {
            proactive_actions: {
              action_group_id: 'grp_100',
              options: [{ id: 'opt_a', label: 'Approve', style: 'primary' }],
            },
          },
        }}
      />,
    )

    fireEvent.click(screen.getByTestId('proactive-action-chip-opt_a'))
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent(
        'Could not complete this action. Please try again.',
      )
    })
    expect(screen.getByTestId('proactive-action-chip-opt_a')).not.toBeDisabled()
  })

  it('renders already-resolved proactive_actions as a discreet pill without interactive chips', () => {
    const group = extractProactiveActionGroup({
      proactive_actions: {
        action_group_id: 'grp_done',
        resolved_option_id: 'opt_yes',
        options: [
          { id: 'opt_yes', label: 'Aprovar agora', style: 'primary' },
          { id: 'opt_no', label: 'Agora não', style: 'secondary' },
        ],
      },
    })
    expect(group?.resolved_option_id).toBe('opt_yes')

    renderExtras(
      <PulseProactiveMessageExtras
        message={{
          message_id: 'msg-resolved',
          metadata: {
            proactive_actions: {
              action_group_id: 'grp_done',
              resolved_option_id: 'opt_yes',
              options: [
                { id: 'opt_yes', label: 'Aprovar agora', style: 'primary' },
                { id: 'opt_no', label: 'Agora não', style: 'secondary' },
              ],
            },
          },
        }}
      />,
      'pt-BR',
    )

    expect(screen.getByTestId('proactive-action-resolved-pill')).toHaveTextContent(
      'Escolhido: Aprovar agora',
    )
    expect(screen.queryByTestId('proactive-action-chip-opt_yes')).not.toBeInTheDocument()
  })

  it('submits helpful and not_relevant initiative feedback via decidePulseInitiative', async () => {
    const bodies: Array<{ url: string; body: unknown }> = []
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      bodies.push({
        url: String(input),
        body: init?.body ? JSON.parse(String(init.body)) : null,
      })
      return jsonResponse({
        initiative: {
          initiative_id: 'init_abc',
          user_id: 'user-1',
          pulse_id: 'pulse-main',
          objective_id: null,
          project_id: null,
          kind: 'discovery',
          state: 'approved',
          urgency: 'normal',
          title: 'Insight',
          summary_markdown: 'Summary',
          why_now: 'Relevant',
          dedupe_key: 'k',
          scores: {},
          composite_score: 0.7,
          orchestrated_conversation_id: null,
          worktree_branch: null,
          agents_involved: [],
          topic_tags: [],
          tokens_spent: 0,
          tainted: false,
          actions_schema: [],
          resolved_via: 'web',
          resolved_at: null,
          snoozed_until: null,
          created_at: null,
          updated_at: null,
        },
      })
    })
    const client = new ApiClient({ fetchImpl: fetchMock, maxAttempts: 1 })

    const { unmount } = renderExtras(
      <PulseProactiveMessageExtras
        client={client}
        pulseId="pulse-main"
        message={{
          message_id: 'msg-fb-1',
          metadata: { source_initiative_id: 'init_abc' },
        }}
      />,
      'pt-BR',
    )

    fireEvent.click(screen.getByTestId('proactive-feedback-helpful'))
    await waitFor(() => {
      expect(screen.getByTestId('proactive-feedback-ack')).toHaveTextContent('Obrigado')
    })
    expect(bodies[0].url).toContain('/v1/pulses/initiatives/init_abc/decision')
    expect(bodies[0].body).toEqual({
      decision: 'feedback',
      signal_kind: 'helpful',
      resolved_via: 'web',
    })
    unmount()

    renderExtras(
      <PulseProactiveMessageExtras
        client={client}
        pulseId="pulse-main"
        message={{
          message_id: 'msg-fb-2',
          metadata: { source_initiative_id: 'init_xyz' },
        }}
      />,
      'pt-BR',
    )

    fireEvent.click(screen.getByTestId('proactive-feedback-not-relevant'))
    await waitFor(() => {
      expect(screen.getByTestId('proactive-feedback-ack')).toHaveTextContent('Anotado')
    })
    expect(bodies[1].url).toContain('/v1/pulses/initiatives/init_xyz/decision')
    expect(bodies[1].body).toEqual({
      decision: 'feedback',
      signal_kind: 'not_relevant',
      resolved_via: 'web',
    })
  })
})
