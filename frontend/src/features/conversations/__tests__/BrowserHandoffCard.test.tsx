import { describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { BrowserHandoffCard } from '../BrowserHandoffCard'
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
})
