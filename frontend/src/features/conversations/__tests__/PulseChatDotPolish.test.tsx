import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ThemeProvider } from '../../../app/ThemeContext'
import {
  EXPERIENCE_MODE_STORAGE_KEY,
  UserPreferencesProvider,
} from '../../../app/UserPreferencesContext'
import { I18nProvider, type UiLocale } from '../../../i18n'
import { ChatPage } from '../ChatPage'
import {
  formatPulseTimestampDivider,
  shouldShowPulseTimestampDivider,
} from '../pulseChatDate'

const CONVERSATION_ID = 'pulse_conv_dot_polish'

const NOVA_PULSE = {
  pulse_id: 'pulse_nova',
  user_id: 'local-user',
  slug: 'nova',
  is_primary: true,
  display_name: 'Nova',
  user_nickname: 'Alex',
  response_language: 'en',
  template_id: null,
  role_summary: 'Everyday companion',
  status: 'active',
  autonomy_level: 2,
  mascot_family: 'orb',
  mascot_preset: 'nebula',
  mascot_config: {
    shape: 'bunny',
    eyes: 'happy',
    eyewear: 'round',
    accessory: 'headphones',
    color: 'blush',
  },
  traits: {
    warmth: 0.8,
    humor: 0.6,
    sarcasm: 0.2,
    formality: 0.2,
    verbosity: 0.4,
    candor: 0.75,
    energy: 0.65,
  },
  bond_stage: 'close_friend',
  affinity_score: 72,
  current_mood: 'calm',
  style_notes: [],
  interaction_count: 14,
  scoped_project_ids: [],
  reflection_provider: null,
  reflection_model_id: null,
  daily_token_budget: 250_000,
  tokens_used_today: 5_000,
  check_interval_minutes: 30,
  deep_reflect_hours: 6,
  quiet_hours: null,
  primary_conversation_id: CONVERSATION_ID,
  pending_initiatives_count: 0,
  active_objectives_count: 0,
  suggested_objectives_count: 0,
  created_at: '2026-10-20T12:00:00Z',
  updated_at: '2026-10-27T15:00:00Z',
}

function stubPulseChatFetch(mode: 'pulse' | 'code' = 'pulse') {
  const now = new Date()
  const turn1Created = new Date(now.getTime() - 90 * 60_000)
  const turn1Finished = new Date(turn1Created.getTime() + 18_000)
  const turn2Created = new Date(now.getTime() - 5 * 60_000)
  const turn2Finished = new Date(turn2Created.getTime() + 12_000)

  return vi.fn<typeof fetch>().mockImplementation(async (input) => {
    const url = typeof input === 'string' ? input : String(input)

    if (url.includes('/events?')) {
      return new Response('event: heartbeat\ndata: {"cursor":"a.2"}\n\n', {
        headers: { 'Content-Type': 'text/event-stream' },
      })
    }
    if (url.endsWith('/v1/pulses')) {
      return new Response(JSON.stringify({ items: [NOVA_PULSE] }), {
        headers: { 'Content-Type': 'application/json' },
      })
    }
    if (/\/v1\/providers\/[^/]+\/models/.test(url)) {
      return new Response(
        JSON.stringify({
          items: [
            {
              provider: 'anthropic',
              model_id: 'claude-sonnet-4-6',
              display_name: 'Claude Sonnet 4.6',
              context_window: 200_000,
              capabilities: ['tools'],
              input_modalities: ['text'],
              output_modalities: ['text'],
              pricing: null,
              is_favorite: false,
              is_custom: false,
              refreshed_at: null,
              route_kind: 'model',
              supported_efforts: ['low', 'medium', 'high'],
              default_effort: 'medium',
            },
          ],
        }),
        { headers: { 'Content-Type': 'application/json' } },
      )
    }
    if (url.endsWith('/v1/projects/sidebar') || url.endsWith('/v1/conversations')) {
      return new Response(JSON.stringify({ items: [] }), {
        headers: { 'Content-Type': 'application/json' },
      })
    }
    if (url.includes(`/v1/conversations/${CONVERSATION_ID}`)) {
      return new Response(
        JSON.stringify({
          conversation_id: CONVERSATION_ID,
          title: mode === 'pulse' ? 'Nova' : 'Fix build',
          state: 'completed',
          mode,
          permission_mode: mode === 'code' ? 'accept_edits' : 'ask_permissions',
          provider: 'anthropic',
          model_id: 'claude-sonnet-4-6',
          messages: [
            // User message intentionally omits turn_id to verify fallback to following assistant turn
            {
              message_id: 'msg-u1',
              role: 'user',
              content: 'Hey Nova, how is today looking?',
              status: 'completed',
              retryable: false,
            },
            {
              message_id: 'msg-a1',
              role: 'assistant',
              turn_id: 'turn-1',
              content: 'Everything looks calm and clear!',
              status: 'completed',
              retryable: false,
            },
            {
              message_id: 'msg-u2',
              role: 'user',
              turn_id: 'turn-2',
              content: 'Thanks! Let us plan the afternoon.',
              status: 'completed',
              retryable: false,
            },
            {
              message_id: 'msg-a2',
              role: 'assistant',
              turn_id: 'turn-2',
              content: 'Sounds great — where should we start?',
              status: 'completed',
              retryable: false,
            },
          ],
          turns: [
            {
              turn_id: 'turn-1',
              state: 'completed',
              created_at: turn1Created.toISOString(),
              started_at: turn1Created.toISOString(),
              finished_at: turn1Finished.toISOString(),
              code_mode: mode === 'code' ? 'code' : null,
            },
            {
              turn_id: 'turn-2',
              state: 'completed',
              created_at: turn2Created.toISOString(),
              started_at: turn2Created.toISOString(),
              finished_at: turn2Finished.toISOString(),
              code_mode: mode === 'code' ? 'code' : null,
            },
          ],
          activities: [],
          activity_cursor: 'a.2',
          workspace: {
            kind: 'managed',
            path: null,
            folder_name: null,
            scope: mode,
            project_name: null,
          },
        }),
        { headers: { 'Content-Type': 'application/json' } },
      )
    }

    return new Response('{}', { headers: { 'Content-Type': 'application/json' } })
  })
}

function renderChat(options: { locale?: UiLocale } = {}) {
  const { locale = 'en' } = options
  return render(
    <I18nProvider initialLocale={locale}>
      <ThemeProvider>
        <UserPreferencesProvider>
          <MemoryRouter initialEntries={[`/chats/${CONVERSATION_ID}`]}>
            <Routes>
              <Route path="/chats/:conversationId" element={<ChatPage />} />
            </Routes>
          </MemoryRouter>
        </UserPreferencesProvider>
      </ThemeProvider>
    </I18nProvider>,
  )
}

describe('pulseChatDate helpers', () => {
  it('formats Today, Yesterday, older dates, and rejects invalid dates in en and pt-BR', () => {
    const now = new Date(2026, 11, 4, 15, 0, 0) // Dec 4, 2026 15:00 local
    const yesterdayNight = new Date(2026, 11, 3, 21, 18, 0).toISOString()
    const todayMorning = new Date(2026, 11, 4, 9, 5, 0).toISOString()
    const earlierMonth = new Date(2026, 9, 14, 18, 30, 0).toISOString()

    expect(formatPulseTimestampDivider(yesterdayNight, 'en', now)).toBe('Yesterday 9:18 PM')
    expect(formatPulseTimestampDivider(todayMorning, 'en', now)).toBe('Today 9:05 AM')

    const ptYesterday = formatPulseTimestampDivider(yesterdayNight, 'pt-BR', now)
    expect(ptYesterday).toMatch(/^Ontem\s+21:18$/)

    const ptToday = formatPulseTimestampDivider(todayMorning, 'pt-BR', now)
    expect(ptToday).toMatch(/^Hoje\s+0?9:05$/)

    const enOlder = formatPulseTimestampDivider(earlierMonth, 'en', now)
    expect(enOlder).toContain('Oct')
    expect(enOlder).toContain('14')

    expect(formatPulseTimestampDivider('not-a-date', 'en', now)).toBeNull()
    expect(formatPulseTimestampDivider('', 'pt-BR', now)).toBeNull()
  })

  it('decides divider boundaries on first timestamp, day change, and >= 30 minute gaps', () => {
    const t1 = new Date(2026, 11, 4, 10, 0, 0).toISOString()
    const t2 = new Date(2026, 11, 4, 10, 20, 0).toISOString()
    const t3 = new Date(2026, 11, 4, 10, 30, 0).toISOString()
    const late = new Date(2026, 11, 4, 23, 55, 0).toISOString()
    const nextDay = new Date(2026, 11, 5, 0, 5, 0).toISOString()

    expect(shouldShowPulseTimestampDivider(null, t1)).toBe(true)
    expect(shouldShowPulseTimestampDivider(t1, t2)).toBe(false)
    expect(shouldShowPulseTimestampDivider(t1, t3)).toBe(true)
    expect(shouldShowPulseTimestampDivider(late, nextDay)).toBe(true)
    expect(shouldShowPulseTimestampDivider(t1, null)).toBe(false)
    expect(shouldShowPulseTimestampDivider(t1, 'invalid')).toBe(false)
  })
})

describe('PulseChat Dot Polish (WS6.2)', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    window.localStorage.clear()
  })

  afterEach(() => {
    cleanup()
    globalThis.fetch = originalFetch
    vi.restoreAllMocks()
  })

  it('renders friendly Pulse chat in Standard Mode with rounded styles, timestamps, custom PulseAvatar, and hidden engineering chrome', async () => {
    window.localStorage.setItem(EXPERIENCE_MODE_STORAGE_KEY, 'standard')
    globalThis.fetch = stubPulseChatFetch('pulse')

    const { container } = renderChat({ locale: 'en' })

    expect(await screen.findByText('Everything looks calm and clear!')).toBeInTheDocument()

    // Main container & composer receive Pulse-friendly classes
    const main = container.querySelector('main')
    expect(main).toHaveClass('chat--pulse-friendly')
    const composerForm = container.querySelector('form.composer')
    expect(composerForm).toHaveClass('composer--pulse-friendly')

    // Centered timestamp dividers resolved across user (with fallback) and assistant turns
    const timestamps = screen.getAllByTestId('pulse-chat-timestamp')
    expect(timestamps).toHaveLength(2)
    expect(timestamps[0].className).toContain('pulse-chat__timestamp')

    // Friendly placeholder uses Pulse's display name (also ensures /v1/pulses resolved)
    expect(await screen.findByPlaceholderText('Message Nova')).toBeInTheDocument()

    // Centered PulseChatHero displays the active Pulse's custom PulseAvatar + clickable name trigger,
    // while individual assistant replies omit the redundant 28px row avatar (Dot reference 59)
    const hero = screen.getByTestId('pulse-chat-hero')
    // M5: hero lives outside the `role="log"` live region so status mutations are never announced as log messages
    expect(hero.closest('[role="log"]')).toBeNull()
    const heroAvatar = within(hero).getByTestId('pulse-chat-hero-avatar')
    expect(heroAvatar).toHaveAttribute('data-pulse-family', 'orb')
    expect(heroAvatar).toHaveAttribute('data-pulse-preset', 'nebula')
    expect(heroAvatar.querySelector('[data-pulse-color="blush"]')).not.toBeNull()
    expect(within(hero).getByTestId('pulse-chat-hero-trigger')).toHaveTextContent('Nova')
    expect(screen.queryAllByTestId('assistant-turn-mascot')).toHaveLength(0)

    // Standard Mode hides engineering chrome & work-duration noise
    expect(screen.queryByTestId('effort-picker-trigger')).not.toBeInTheDocument()
    expect(screen.queryByTestId('session-context-trigger')).not.toBeInTheDocument()
    expect(screen.queryByTestId('code-permission-mode-pill')).not.toBeInTheDocument()
    expect(screen.queryByTestId('turn-work-duration')).not.toBeInTheDocument()

    // Voice & send controls remain intact
    expect(screen.getByTestId('composer-live-voice-toggle')).toBeInTheDocument()
    expect(screen.getByTestId('composer-voice-dictation-button')).toBeInTheDocument()
    expect(screen.getByTestId('composer-send-icon')).toBeInTheDocument()
  })

  it('localizes the friendly Pulse composer placeholder in pt-BR', async () => {
    window.localStorage.setItem(EXPERIENCE_MODE_STORAGE_KEY, 'standard')
    globalThis.fetch = stubPulseChatFetch('pulse')

    renderChat({ locale: 'pt-BR' })

    expect(await screen.findByPlaceholderText('Envie uma mensagem para Nova')).toBeInTheDocument()
  })

  it('keeps engineering controls visible in Developer Mode for Pulse chats', async () => {
    window.localStorage.setItem(EXPERIENCE_MODE_STORAGE_KEY, 'developer')
    globalThis.fetch = stubPulseChatFetch('pulse')

    renderChat({ locale: 'en' })

    expect(await screen.findByText('Everything looks calm and clear!')).toBeInTheDocument()
    await waitFor(() => {
      expect(screen.getByTestId('effort-picker-trigger')).toBeInTheDocument()
      expect(screen.getByTestId('session-context-trigger')).toBeInTheDocument()
    })
    expect(screen.getAllByTestId('turn-work-duration').length).toBeGreaterThan(0)
  })

  it('keeps Orin Code mode 100% intact without Pulse-friendly classes and with engineering controls visible', async () => {
    window.localStorage.setItem(EXPERIENCE_MODE_STORAGE_KEY, 'standard')
    globalThis.fetch = stubPulseChatFetch('code')

    const { container } = renderChat({ locale: 'en' })

    expect(await screen.findByText('Everything looks calm and clear!')).toBeInTheDocument()

    expect(container.querySelector('main')).not.toHaveClass('chat--pulse-friendly')
    expect(container.querySelector('form.composer')).not.toHaveClass('composer--pulse-friendly')
    expect(screen.queryByTestId('pulse-chat-timestamp')).not.toBeInTheDocument()

    await waitFor(() => {
      expect(screen.getByTestId('effort-picker-trigger')).toBeInTheDocument()
      expect(screen.getByTestId('session-context-trigger')).toBeInTheDocument()
      expect(screen.getByTestId('code-permission-mode-pill')).toBeInTheDocument()
    })
  })
})
