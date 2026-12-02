import { describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { BrowserHandoffCard, extractBrowserHandoffInfo } from '../BrowserHandoffCard'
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
})
