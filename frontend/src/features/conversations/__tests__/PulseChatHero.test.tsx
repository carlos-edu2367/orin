import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { I18nProvider } from '../../../i18n'
import { PulseChatHero } from '../PulseChatHero'
import {
  PulseProactiveMessageExtras,
  extractPulseAnchor,
} from '../PulseProactiveMessageExtras'
import pulseChatCss from '../pulseChat.css?raw'

describe('PulseChatHero & proactive anchor attribution', () => {
  it('renders centered 72px plush avatar, clickable name chevron opening studio, and keeps fixed-height empty status element when last_cycle is absent', () => {
    const onOpenStudio = vi.fn()
    render(
      <I18nProvider initialLocale="pt-BR">
        <PulseChatHero
          displayName="Ameixa"
          family="plush"
          preset="cloud"
          state="idle"
          lastCycle={null}
          onOpenStudio={onOpenStudio}
        />
      </I18nProvider>,
    )

    const avatar = screen.getByTestId('pulse-chat-hero-avatar')
    expect(avatar).toHaveAttribute('data-pulse-family', 'plush')
    expect(avatar).toHaveAttribute('data-pulse-preset', 'cloud')
    expect(avatar).toHaveStyle({ width: '72px', height: '72px' })

    const statusEl = screen.getByTestId('pulse-chat-hero-status')
    expect(statusEl).toBeInTheDocument()
    expect(statusEl).toHaveTextContent('')
    expect(statusEl).toHaveAttribute('data-empty', 'true')
    expect(statusEl).toHaveAttribute('aria-hidden', 'true')

    expect(pulseChatCss).toMatch(/\.pulse-chat-hero__status\s*\{[^}]*min-height:\s*1\.4em/)
    expect(pulseChatCss).toMatch(/\.pulse-chat-hero__status\s*\{[^}]*white-space:\s*nowrap/)
    expect(pulseChatCss).toMatch(/\.pulse-chat-hero__status\s*\{[^}]*text-overflow:\s*ellipsis/)

    const trigger = screen.getByTestId('pulse-chat-hero-trigger')
    expect(trigger).toHaveTextContent('Ameixa')
    expect(trigger).toHaveTextContent('›')
    fireEvent.click(trigger)
    expect(onOpenStudio).toHaveBeenCalledTimes(1)
  })

  it('shows discreet last_cycle status when present and live turn status when running', () => {
    const cycleDate = new Date(2026, 11, 18, 14, 30, 0).toISOString()
    const { rerender } = render(
      <I18nProvider initialLocale="pt-BR">
        <PulseChatHero
          displayName="Pulse"
          family="plush"
          preset="cloud"
          state="idle"
          lastCycle={{ at: cycleDate, outcome: 'silent', note: null }}
        />
      </I18nProvider>,
    )

    const statusEl = screen.getByTestId('pulse-chat-hero-status')
    expect(statusEl).toHaveTextContent('olhei às 14:30, nada a dizer')
    expect(statusEl).toHaveAttribute('aria-hidden', 'true')

    rerender(
      <I18nProvider initialLocale="pt-BR">
        <PulseChatHero
          displayName="Pulse"
          family="plush"
          preset="cloud"
          state="thinking"
          running
          lastCycle={{ at: cycleDate, outcome: 'silent', note: null }}
        />
      </I18nProvider>,
    )
    expect(screen.getByTestId('pulse-chat-hero-status')).toHaveTextContent('pensando…')

    rerender(
      <I18nProvider initialLocale="pt-BR">
        <PulseChatHero
          displayName="Pulse"
          family="plush"
          preset="cloud"
          state="working"
          running
          workingDetail="metas Q4"
        />
      </I18nProvider>,
    )
    expect(screen.getByTestId('pulse-chat-hero-status')).toHaveTextContent(
      'trabalhando em metas Q4',
    )
  })

  it('renders subtle "por causa de {label}" attribution for messages carrying metadata.pulse_anchor', () => {
    const anchor = extractPulseAnchor({
      pulse_anchor: {
        kind: 'objective',
        id: 'obj_q4_access',
        label: 'meta Reclamação de acesso',
      },
    })
    expect(anchor).toEqual({
      kind: 'objective',
      id: 'obj_q4_access',
      label: 'meta Reclamação de acesso',
    })

    render(
      <I18nProvider initialLocale="pt-BR">
        <PulseProactiveMessageExtras
          message={{
            message_id: 'msg-anchor-1',
            metadata: {
              pulse_anchor: {
                kind: 'objective',
                id: 'obj_q4_access',
                label: 'meta Reclamação de acesso',
              },
            },
          }}
        />
      </I18nProvider>,
    )

    const anchorEl = screen.getByTestId('pulse-proactive-anchor')
    expect(anchorEl).toHaveAttribute('data-anchor-kind', 'objective')
    expect(anchorEl).toHaveTextContent('por causa de meta Reclamação de acesso')
  })

  it('keeps the hero pinned above the Pulse chat: sticky at the top, shrinking on scroll without fading out', () => {
    const block = pulseChatCss.match(/\n\.pulse-chat-hero \{([^}]*)\}/)?.[1] ?? ''
    expect(block).toContain('position: sticky')
    expect(block).toMatch(/top: 0;/)
    expect(block).toMatch(/width: 100%;/)
    expect(block).not.toMatch(/(^|\n)\s*opacity:/)
    expect(block).not.toMatch(/scale\(/i)

    const backdrop = pulseChatCss.match(/\n\.pulse-chat-hero::before \{([^}]*)\}/)?.[1] ?? ''
    expect(backdrop).toContain('inset: 0;')
    expect(backdrop).toMatch(/scaleY\(calc\(1 - var\(--pulse-hero-progress/)
    expect(backdrop).not.toMatch(/\bscale\(|\bscaleX\(/i)

    const inner = pulseChatCss.match(/\n\.pulse-chat-hero__inner \{([^}]*)\}/)?.[1] ?? ''
    expect(inner).toMatch(/scale\(calc\(1 - var\(--pulse-hero-progress/)

    expect(pulseChatCss).toMatch(/\.pulse-chat-hero__status \{\s*opacity: calc\(1 - var\(--pulse-hero-progress/)
  })

  it('says how many things wait for the person in the chat instead of only bouncing', () => {
    const { rerender } = render(
      <I18nProvider initialLocale="pt-BR">
        <PulseChatHero displayName="Pulse" family="plush" preset="cloud" state="alert" pendingCount={1} />
      </I18nProvider>,
    )
    expect(screen.getByTestId('pulse-chat-hero-status')).toHaveTextContent(
      '1 coisa esperando você aqui no chat',
    )
    rerender(
      <I18nProvider initialLocale="pt-BR">
        <PulseChatHero displayName="Pulse" family="plush" preset="cloud" state="alert" pendingCount={3} />
      </I18nProvider>,
    )
    expect(screen.getByTestId('pulse-chat-hero-status')).toHaveTextContent(
      '3 coisas esperando você aqui no chat',
    )
    // A live turn still wins over the pending line.
    rerender(
      <I18nProvider initialLocale="pt-BR">
        <PulseChatHero displayName="Pulse" family="plush" preset="cloud" state="thinking" running pendingCount={3} />
      </I18nProvider>,
    )
    expect(screen.getByTestId('pulse-chat-hero-status')).toHaveTextContent('pensando')
  })
})
