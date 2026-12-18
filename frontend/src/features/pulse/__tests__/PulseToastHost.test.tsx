import { useEffect, useMemo } from 'react'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ThemeProvider } from '../../../app/ThemeContext'
import {
  WorkspaceShellProvider,
  useWorkspaceShellSlots,
} from '../../../app/WorkspaceShellContext'
import { I18nProvider } from '../../../i18n'
import { PulseToastHost } from '../PulseToastHost'
import {
  emitPulseMessageDomEvent,
  parsePulseMessageNotice,
} from '../pulseMessageNotice'
import pulseToastCss from '../pulseToast.css?raw'

function LocationProbe() {
  const location = useLocation()
  return <div data-testid="location-probe">{location.pathname}</div>
}

function ActiveConversationDriver({
  activeConversationId,
  liveVoiceOpen = false,
}: {
  activeConversationId: string | null
  liveVoiceOpen?: boolean
}) {
  const slotPayload = useMemo(
    () => ({
      activeConversationId: activeConversationId ?? undefined,
      liveVoiceOpen,
    }),
    [activeConversationId, liveVoiceOpen],
  )
  useWorkspaceShellSlots(slotPayload)
  return null
}

function renderToastHost(options?: {
  reduceMotion?: boolean
  autoDismissMs?: number
  activeConversationId?: string | null
}) {
  window.localStorage.setItem(
    'orin.theme.reduceMotion',
    options?.reduceMotion ? 'true' : 'false',
  )
  return render(
    <ThemeProvider>
      <I18nProvider initialLocale="pt-BR">
        <WorkspaceShellProvider>
          <ActiveConversationDriver activeConversationId={options?.activeConversationId ?? null} />
          <MemoryRouter initialEntries={['/']}>
            <PulseToastHost autoDismissMs={options?.autoDismissMs ?? 8_000} />
            <Routes>
              <Route path="*" element={<LocationProbe />} />
            </Routes>
          </MemoryRouter>
        </WorkspaceShellProvider>
      </I18nProvider>
    </ThemeProvider>,
  )
}

describe('PulseToastHost', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('renders polite status region with accessible content name (M3), coalesces rapid messages, and navigates to canonical /pulse/:pulseId route (MINOR 10)', async () => {
    renderToastHost()

    const focusInput = document.createElement('input')
    document.body.appendChild(focusInput)
    focusInput.focus()
    expect(document.activeElement).toBe(focusInput)

    const host = screen.getByTestId('pulse-toast-host')
    expect(host).toHaveAttribute('role', 'status')
    expect(host).toHaveAttribute('aria-live', 'polite')

    act(() => {
      emitPulseMessageDomEvent(
        parsePulseMessageNotice('pulse.message.delivered', {
          pulse_id: 'pulse_1',
          pulse_name: 'Ameixa',
          conversation_id: 'conv_42',
          message_id: 'msg_1',
          preview: 'Primeira mensagem proativa',
          kind: 'proactive',
          anchor_label: 'meta Reclamação de acesso',
        })!,
      )
    })

    // Composer/input focus is never stolen
    expect(document.activeElement).toBe(focusInput)

    expect(screen.getByTestId('pulse-proactive-toast')).toBeInTheDocument()
    const openBtn = screen.getByTestId('pulse-toast-open')
    // M3: button must NOT override content with aria-label; accessible name includes Pulse name + preview + action
    expect(openBtn).not.toHaveAttribute('aria-label')
    expect(openBtn).toHaveAccessibleName(
      /Ameixa.*Primeira mensagem proativa.*por causa de meta Reclamação de acesso.*Abrir conversa/i,
    )

    // Second message within 10s coalesces into same toast with counter
    act(() => {
      emitPulseMessageDomEvent(
        parsePulseMessageNotice('pulse.message.delivered', {
          pulse_id: 'pulse_1',
          pulse_name: 'Ameixa',
          conversation_id: 'conv_42',
          message_id: 'msg_2',
          preview: 'Segunda mensagem atualizada',
          kind: 'proactive',
        })!,
      )
    })

    expect(screen.getAllByTestId('pulse-proactive-toast')).toHaveLength(1)
    expect(screen.getByTestId('pulse-toast-count')).toHaveTextContent('+1 novas')
    expect(screen.getByTestId('pulse-toast-preview')).toHaveTextContent(
      'Segunda mensagem atualizada',
    )

    fireEvent.click(screen.getByTestId('pulse-toast-open'))
    expect(screen.getByTestId('location-probe')).toHaveTextContent('/pulse/pulse_1')
    await waitFor(() => {
      expect(screen.queryByTestId('pulse-proactive-toast')).not.toBeInTheDocument()
    })

    // Fallback without pulse_id navigates directly to /chats/:conversationId
    act(() => {
      emitPulseMessageDomEvent(
        parsePulseMessageNotice('pulse.message.delivered', {
          pulse_name: 'Ameixa',
          conversation_id: 'conv_direct',
          message_id: 'msg_3',
          preview: 'Mensagem sem pulse_id explícito',
          kind: 'proactive',
        })!,
      )
    })
    fireEvent.click(screen.getByTestId('pulse-toast-open'))
    expect(screen.getByTestId('location-probe')).toHaveTextContent('/chats/conv_direct')

    focusInput.remove()
  })

  it('permanently removes toasts from state when their conversation becomes active so they never return (M2)', async () => {
    function Harness({ activeConvId }: { activeConvId: string | null }) {
      useEffect(() => {}, [activeConvId])
      return (
        <ThemeProvider>
          <I18nProvider initialLocale="pt-BR">
            <WorkspaceShellProvider>
              <ActiveConversationDriver activeConversationId={activeConvId} />
              <MemoryRouter initialEntries={['/']}>
                <PulseToastHost autoDismissMs={60_000} />
              </MemoryRouter>
            </WorkspaceShellProvider>
          </I18nProvider>
        </ThemeProvider>
      )
    }

    const { rerender } = render(<Harness activeConvId={null} />)

    act(() => {
      emitPulseMessageDomEvent(
        parsePulseMessageNotice('pulse.message.delivered', {
          pulse_id: 'pulse_1',
          pulse_name: 'Ameixa',
          conversation_id: 'conv_active_target',
          message_id: 'msg_stale_guard',
          preview: 'Já foi lida na conversa.',
          kind: 'proactive',
        })!,
      )
    })
    expect(screen.getByTestId('pulse-proactive-toast')).toBeInTheDocument()

    // User opens conv_active_target -> toast is purged from state
    rerender(<Harness activeConvId="conv_active_target" />)
    await waitFor(() => {
      expect(screen.queryByTestId('pulse-proactive-toast')).not.toBeInTheDocument()
    })

    // User navigates away to another conversation -> old toast must NOT reappear
    rerender(<Harness activeConvId="conv_somewhere_else" />)
    expect(screen.queryByTestId('pulse-proactive-toast')).not.toBeInTheDocument()
  })

  it('auto-dismisses after 8s, pauses timer on hover, and only closes on Escape when unconsumed (MINOR 6)', async () => {
    vi.useFakeTimers()
    renderToastHost({ autoDismissMs: 8_000 })

    act(() => {
      emitPulseMessageDomEvent(
        parsePulseMessageNotice('pulse.message.delivered', {
          pulse_id: 'pulse_1',
          pulse_name: 'Sapinho',
          conversation_id: 'conv_99',
          message_id: 'msg_timer',
          preview: 'Chequei suas tarefas do dia.',
          kind: 'task_report',
        })!,
      )
    })

    const toast = screen.getByTestId('pulse-proactive-toast')
    expect(screen.getByTestId('pulse-toast-avatar')).toHaveAttribute('data-pulse-state', 'happy')
    act(() => {
      vi.advanceTimersByTime(1_000)
    })
    expect(screen.getByTestId('pulse-toast-avatar')).toHaveAttribute('data-pulse-state', 'speaking')

    // Hover pauses auto-dismiss past 8s
    fireEvent.mouseEnter(toast)
    act(() => {
      vi.advanceTimersByTime(12_000)
    })
    expect(screen.getByTestId('pulse-proactive-toast')).toBeInTheDocument()

    vi.useRealTimers()

    // 1. Escape already consumed via preventDefault() does NOT close the toast
    const consumedEsc = new KeyboardEvent('keydown', {
      key: 'Escape',
      bubbles: true,
      cancelable: true,
    })
    consumedEsc.preventDefault()
    window.dispatchEvent(consumedEsc)
    expect(screen.getByTestId('pulse-proactive-toast')).toBeInTheDocument()

    // 2. Escape while an external aria-modal dialog is open does NOT close the toast
    const modal = document.createElement('div')
    modal.setAttribute('role', 'dialog')
    modal.setAttribute('aria-modal', 'true')
    document.body.appendChild(modal)
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.getByTestId('pulse-proactive-toast')).toBeInTheDocument()
    modal.remove()

    // 3. Unconsumed Escape with no blocking modal dismisses the toast cleanly
    fireEvent.keyDown(window, { key: 'Escape' })
    await waitFor(() => {
      expect(screen.queryByTestId('pulse-proactive-toast')).not.toBeInTheDocument()
    })
  })

  it('respects reduced motion by keeping avatar static and skipping happy/speaking bounce', () => {
    renderToastHost({ reduceMotion: true })

    act(() => {
      emitPulseMessageDomEvent(
        parsePulseMessageNotice('pulse.message.delivered', {
          pulse_id: 'pulse_1',
          pulse_name: 'Nuvem',
          conversation_id: 'conv_rm',
          message_id: 'msg_rm',
          preview: 'Modo movimento reduzido ativo.',
          kind: 'proactive',
        })!,
      )
    })

    const avatar = screen.getByTestId('pulse-toast-avatar')
    expect(avatar).toHaveAttribute('data-pulse-reduced-motion', 'true')
    expect(avatar).toHaveAttribute('data-pulse-state', 'idle')
  })

  it('displays toast over active conversation when liveVoiceOpen covers the chat, purges when liveVoiceOpen closes, and offsets for .chat__new-activity (MINOR 5 & 9)', async () => {
    expect(pulseToastCss).toContain('--orin-new-activity-offset')

    function VoiceHarness({ liveVoiceOpen }: { liveVoiceOpen: boolean }) {
      return (
        <ThemeProvider>
          <I18nProvider initialLocale="pt-BR">
            <WorkspaceShellProvider>
              <ActiveConversationDriver
                activeConversationId="conv_voice_1"
                liveVoiceOpen={liveVoiceOpen}
              />
              <MemoryRouter initialEntries={['/pulse/pulse_1']}>
                <PulseToastHost autoDismissMs={60_000} />
              </MemoryRouter>
            </WorkspaceShellProvider>
          </I18nProvider>
        </ThemeProvider>
      )
    }

    const { rerender } = render(<VoiceHarness liveVoiceOpen={true} />)

    act(() => {
      emitPulseMessageDomEvent(
        parsePulseMessageNotice('pulse.message.delivered', {
          pulse_id: 'pulse_1',
          pulse_name: 'Ameixa',
          conversation_id: 'conv_voice_1',
          message_id: 'msg_during_voice',
          preview: 'Mensagem entregue durante voz ao vivo.',
          kind: 'proactive',
        })!,
      )
    })

    // Visible while live voice stage covers the text chat
    expect(screen.getByTestId('pulse-proactive-toast')).toBeInTheDocument()

    // Closing live voice reveals the chat and purges the toast immediately
    rerender(<VoiceHarness liveVoiceOpen={false} />)
    await waitFor(() => {
      expect(screen.queryByTestId('pulse-proactive-toast')).not.toBeInTheDocument()
    })
  })
})
