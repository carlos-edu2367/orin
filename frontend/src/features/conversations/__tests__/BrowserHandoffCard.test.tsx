import { describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import {
  BrowserHandoffCard,
  extractBrowserHandoffInfo,
  getPendingBrowserHandoffKey,
} from '../BrowserHandoffCard'
import { TurnTimeline } from '../TurnTimeline'
import type { ConversationActivityEvent } from '../activityTypes'
import type { ApiClient } from '../../../api/client'

describe('BrowserHandoffCard', () => {
  it('opens the Bancada browser tab when kind is help', () => {
    const onOpen = vi.fn()
    render(
      <BrowserHandoffCard
        conversationId="conv-1"
        info={{ requestId: 'bhr_help', kind: 'help', reason: 'Resolva o CAPTCHA' }}
        onOpenBrowserTab={onOpen}
      />,
    )
    fireEvent.click(screen.getByTestId('browser-handoff-open-tab'))
    expect(onOpen).toHaveBeenCalledTimes(1)
  })

  it('submits password input directly to /browser/control/secret with autoComplete=off and clears input immediately', async () => {
    const requestMock = vi.fn(async ({ parse }: { parse: (v: unknown) => unknown }) =>
      parse({ ok: true, status: 'secret_submitted', secret_ending: null }),
    )
    const client = { request: requestMock } as unknown as ApiClient

    render(
      <BrowserHandoffCard
        conversationId="conv-1"
        client={client}
        info={{
          requestId: 'bhr_sec',
          kind: 'secret',
          reason: 'Autenticação necessária',
          fieldLabel: 'Senha da conta',
          fieldRef: 'e12',
          snapshotId: 'snap_3',
        }}
      />,
    )

    const input = screen.getByTestId('browser-handoff-secret-input') as HTMLInputElement
    expect(input.type).toBe('password')
    expect(input.getAttribute('autocomplete')).toBe('off')

    fireEvent.change(input, { target: { value: 'MyBlindSecret!123' } })
    await act(async () => {
      fireEvent.click(screen.getByTestId('browser-handoff-secret-submit'))
    })

    expect(requestMock).toHaveBeenCalledWith(
      expect.objectContaining({
        path: '/v1/conversations/conv-1/browser/control/secret',
        method: 'POST',
        body: {
          request_id: 'bhr_sec',
          field_ref: 'e12',
          snapshot_id: 'snap_3',
          secret_value: 'MyBlindSecret!123',
        },
      }),
    )
    expect(screen.getByTestId('browser-handoff-resolved').textContent).toContain('não gravado no chat')
    expect(document.body.textContent ?? '').not.toContain('MyBlindSecret!123')
  })

  it('B-10: extracts real backend event.payload.tool_payload format and wires onOpenBrowserTab through TurnTimeline', () => {
    const realBackendEvent: ConversationActivityEvent = {
      eventId: 'evt-handoff-1',
      cursor: '1',
      type: 'waiting_browser_handoff' as ConversationActivityEvent['type'],
      kind: 'tool',
      state: 'waiting_user',
      turnId: 'turn-1',
      agentId: 'main',
      title: 'Aguardando ajuda humana no navegador',
      summary: 'Aguardando ajuda humana no navegador',
      toolName: 'browser_request_help',
      payload: {
        tool_name: 'browser_request_help',
        invocation_id: 'call_1',
        tool_payload: {
          waiting_human_handoff: true,
          handoff_request_id: 'bhr_real_123',
          handoff_kind: 'help',
          reason: 'Resolva o desafio 2FA no navegador',
        },
      },
    }

    const extracted = extractBrowserHandoffInfo(realBackendEvent)
    expect(extracted).not.toBeNull()
    expect(extracted?.requestId).toBe('bhr_real_123')
    expect(extracted?.kind).toBe('help')
    expect(extracted?.reason).toContain('2FA')

    const onOpenBrowserTab = vi.fn()
    render(
      <TurnTimeline
        events={[realBackendEvent]}
        conversationId="conv-1"
        mode="code"
        onOpenBrowserTab={onOpenBrowserTab}
      />,
    )
    const btn = screen.getByTestId('browser-handoff-open-tab')
    fireEvent.click(btn)
    expect(onOpenBrowserTab).toHaveBeenCalledTimes(1)
  })

  it('R3-B02: prefers top-level handoff_status over stale nested status and updates live without frozen useState', () => {
    const staleNestedEvent: ConversationActivityEvent = {
      eventId: 'evt-tf-real-1',
      cursor: '2',
      type: 'tool.finished',
      kind: 'tool',
      state: 'completed',
      turnId: 'turn-1',
      agentId: 'main',
      title: 'Pessoa devolveu o controle',
      summary: 'Pessoa devolveu o controle',
      toolName: 'browser_request_help',
      payload: {
        tool_name: 'browser_request_help',
        waiting_human_handoff: false,
        handoff_request_id: 'bhr_real_999',
        handoff_kind: 'help',
        handoff_status: 'released',
        reason: 'CAPTCHA',
        browser_handoff: {
          handoff_request_id: 'bhr_real_999',
          kind: 'help',
          status: 'pending',
          reason: 'CAPTCHA',
        },
      },
    }
    const info = extractBrowserHandoffInfo(staleNestedEvent)
    expect(info?.status).toBe('released')

    const { rerender } = render(
      <BrowserHandoffCard
        conversationId="conv-1"
        info={{ requestId: 'bhr_live_1', kind: 'help', reason: 'CAPTCHA', status: 'pending' }}
      />,
    )
    expect(screen.getByTestId('browser-handoff-open-tab')).toBeInTheDocument()
    expect(screen.queryByTestId('browser-handoff-resolved')).toBeNull()

    // Live SSE update transitions prop status from pending -> released
    rerender(
      <BrowserHandoffCard
        conversationId="conv-1"
        info={{ requestId: 'bhr_live_1', kind: 'help', reason: 'CAPTCHA', status: 'released' }}
      />,
    )
    expect(screen.queryByTestId('browser-handoff-open-tab')).toBeNull()
    expect(screen.getByTestId('browser-handoff-resolved').textContent).toContain('Controle devolvido ao Orin')
  })

  it('R3-B02: getPendingBrowserHandoffKey clears pending handoff when turn.cancelled, turn.failed or turn.completed arrives for that turn', () => {
    for (const terminalType of ['turn.cancelled', 'turn.failed', 'turn.completed'] as const) {
      const reqEv: ConversationActivityEvent = {
        eventId: 'evt-req',
        cursor: '1',
        type: 'browser.handoff.requested' as ConversationActivityEvent['type'],
        kind: 'tool',
        state: 'waiting_user',
        turnId: 'turn-alpha',
        agentId: 'main',
        title: 'Ajuda',
        summary: 'Ajuda',
        payload: {
          waiting_human_handoff: true,
          handoff_request_id: 'bhr_alpha',
          handoff_kind: 'help',
          reason: '2FA',
        },
      }
      const otherTurnReqEv: ConversationActivityEvent = {
        ...reqEv,
        eventId: 'evt-req-beta',
        cursor: '2',
        turnId: 'turn-beta',
        payload: {
          waiting_human_handoff: true,
          handoff_request_id: 'bhr_beta',
          handoff_kind: 'help',
          reason: 'Outro turno',
        },
      }
      const termEv: ConversationActivityEvent = {
        eventId: 'evt-term',
        cursor: '3',
        type: terminalType,
        kind: 'lifecycle',
        state: terminalType === 'turn.completed' ? 'completed' : 'failed',
        turnId: 'turn-alpha',
        agentId: 'main',
        title: 'Encerrado',
        summary: 'Encerrado',
      }

      expect(getPendingBrowserHandoffKey([reqEv, termEv])).toBeNull()
      // Terminating turn-alpha must NOT accidentally clear turn-beta
      expect(getPendingBrowserHandoffKey([reqEv, otherTurnReqEv, termEv])).toBe('bhr_beta')
    }
  })
})
