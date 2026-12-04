import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import type { DiscordIntegrationState } from '../../../api/discord'
import { I18nProvider } from '../../../i18n'
import { DiscordConnectionPanel } from '../DiscordConnectionPanel'
import { McpSection } from '../McpSection'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('Discord (Orin Friend) connection in McpSection', () => {
  afterEach(() => {
    window.localStorage.clear()
    vi.restoreAllMocks()
  })

  it('displays Discord (Orin Friend) card, validates Snowflakes/fail-closed rules, saves config, tests DM, and disconnects in English', async () => {
    const user = userEvent.setup()

    let currentDiscordState: DiscordIntegrationState = {
      enabled: false,
      has_bot_token: false,
      masked_token_hint: null,
      allowed_discord_user_ids: [],
      allowed_channel_ids: [],
      default_notify_channel_id: null,
      bot_application_id: null,
      bot_user_id: null,
      bot_username: null,
      invite_url: null,
      message_content_intent: 'unknown',
      runtime: {
        status: 'disconnected',
        last_connected_at: null,
        last_error: null,
        bot_user_id: null,
        bot_username: null,
        latency_ms: null,
      },
    }

    const putPayloads: Array<Record<string, unknown>> = []
    const testPayloads: Array<Record<string, unknown>> = []
    let deleteCalled = false

    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()

      if (method === 'GET' && /\/v1\/mcp\/servers$/.test(url)) {
        return jsonResponse([])
      }
      if (method === 'GET' && /\/v1\/integrations\/discord$/.test(url)) {
        return jsonResponse(currentDiscordState)
      }
      if (method === 'PUT' && /\/v1\/integrations\/discord$/.test(url)) {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>
        putPayloads.push(body)
        currentDiscordState = {
          enabled: Boolean(body.enabled),
          has_bot_token: true,
          masked_token_hint: '...a9Xz',
          allowed_discord_user_ids: (body.allowed_discord_user_ids as string[]) ?? [],
          allowed_channel_ids: (body.allowed_channel_ids as string[]) ?? [],
          default_notify_channel_id: null,
          bot_application_id: '111222333444555666',
          bot_user_id: '999888777666555444',
          bot_username: 'OrinFriendBot',
          invite_url: null,
          message_content_intent: 'unknown',
          runtime: {
            status: body.enabled ? 'connected' : 'disconnected',
            last_connected_at: '2026-11-13T10:00:00Z',
            last_error: null,
            bot_user_id: '999888777666555444',
            bot_username: 'OrinFriendBot',
            latency_ms: 38,
          },
        }
        return jsonResponse(currentDiscordState)
      }
      if (method === 'POST' && /\/v1\/integrations\/discord\/test$/.test(url)) {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>
        testPayloads.push(body)
        return jsonResponse({
          ...currentDiscordState,
          ok: true,
          connected: true,
          dm_sent: true,
          dm_channel_id: '777666555444333222',
          recipient_discord_user_id: '123456789012345678',
          message: 'Discord bot token verified successfully.',
          warning: null,
        })
      }
      if (method === 'DELETE' && /\/v1\/integrations\/discord$/.test(url)) {
        deleteCalled = true
        currentDiscordState = {
          enabled: false,
          has_bot_token: false,
          masked_token_hint: null,
          allowed_discord_user_ids: [],
          allowed_channel_ids: [],
          default_notify_channel_id: null,
          bot_application_id: null,
          bot_user_id: null,
          bot_username: null,
          invite_url: null,
          message_content_intent: 'unknown',
          runtime: {
            status: 'disconnected',
            last_connected_at: null,
            last_error: null,
            bot_user_id: null,
            bot_username: null,
            latency_ms: null,
          },
        }
        return jsonResponse({ deleted: true, ...currentDiscordState })
      }
      throw new Error(`Unhandled request: ${method} ${url}`)
    })

    const client = new ApiClient({
      fetchImpl,
      csrfToken: 'csrf-test',
      maxAttempts: 1,
      createIdempotencyKey: () => 'intent-discord-test',
    })

    render(
      <MemoryRouter initialEntries={['/connections']}>
        <I18nProvider initialLocale="en">
          <McpSection client={client} />
        </I18nProvider>
      </MemoryRouter>,
    )

    const discordCard = await screen.findByTestId('connection-card-conn-discord')
    expect(within(discordCard).getByText('Discord (Orin Friend)')).toBeInTheDocument()
    expect(within(discordCard).getByTestId('discord-card-status')).toHaveTextContent('Disconnected')

    // Click Discord card to open the Discord inspector
    await user.click(discordCard)

    const inspector = screen.getByTestId('connections-inspector-panel')
    const scope = within(inspector)

    expect(scope.getByRole('heading', { name: 'Discord bot' })).toBeInTheDocument()
    expect(scope.getByTestId('discord-setup-guide')).toHaveTextContent('Setup guide')

    // Try saving with enabled=true but no token -> fail-closed error
    const enableToggle = scope.getByTestId('discord-enabled-toggle')
    await user.click(enableToggle)
    await user.click(scope.getByTestId('discord-save-button'))
    expect(await scope.findByTestId('discord-feedback')).toHaveTextContent(
      'Could not save Discord settings. Check your inputs and try again.',
    )
    expect(putPayloads).toHaveLength(0)

    // Enter token and invalid Snowflake -> validation error
    const tokenInput = scope.getByTestId('discord-bot-token-input')
    const usersInput = scope.getByTestId('discord-allowed-users-input')
    await user.type(tokenInput, 'MTIzNDU2Nzg5MDEyMzQ1Njc4.fake.a9Xz')
    await user.type(usersInput, 'abc-invalid-id')
    await user.click(scope.getByTestId('discord-save-button'))
    expect(await scope.findByTestId('discord-feedback')).toHaveTextContent(
      /17 to 20 digits/i,
    )
    expect(putPayloads).toHaveLength(0)

    // Enter valid Snowflake ID and save
    await user.clear(usersInput)
    await user.type(usersInput, '123456789012345678')
    await user.click(scope.getByTestId('discord-save-button'))

    expect(putPayloads).toHaveLength(1)
    expect(putPayloads[0]).toEqual({
      enabled: true,
      bot_token: 'MTIzNDU2Nzg5MDEyMzQ1Njc4.fake.a9Xz',
      allowed_discord_user_ids: ['123456789012345678'],
      allowed_channel_ids: [],
    })

    // Status badge updates to Connected · @OrinFriendBot and placeholder shows masked token hint
    expect(await scope.findByTestId('discord-inspector-status')).toHaveTextContent(
      'Connected · @OrinFriendBot',
    )
    expect(within(discordCard).getByTestId('discord-card-status')).toHaveTextContent(
      'Connected · @OrinFriendBot',
    )
    expect(tokenInput).toHaveValue('')
    expect(tokenInput).toHaveAttribute(
      'placeholder',
      expect.stringContaining('...a9Xz'),
    )

    // Test DM send
    await user.click(scope.getByTestId('discord-test-button'))
    expect(testPayloads).toHaveLength(1)
    expect(await scope.findByTestId('discord-feedback')).toHaveTextContent(
      'Discord bot token verified successfully.',
    )

    // Disconnect / remove token
    await user.click(scope.getByTestId('discord-delete-button'))
    expect(deleteCalled).toBe(true)
    expect(await scope.findByTestId('discord-inspector-status')).toHaveTextContent('Disconnected')
    expect(await scope.findByTestId('discord-feedback')).toHaveTextContent(
      'Discord integration disconnected and removed.',
    )
    expect(discordCard).toHaveAttribute('role', 'button')
    expect(discordCard).toHaveAttribute('aria-selected', 'true')
  })

  it('switches all visible DiscordConnectionPanel copy to pt-BR when locale is pt-BR', async () => {
    const user = userEvent.setup()

    const fetchImpl = vi.fn<typeof fetch>(async () =>
      jsonResponse({
        enabled: false,
        has_bot_token: false,
        masked_token_hint: null,
        allowed_discord_user_ids: [],
        allowed_channel_ids: [],
        default_notify_channel_id: null,
        bot_application_id: null,
        bot_user_id: null,
        bot_username: null,
        runtime: {
          status: 'disconnected',
          last_connected_at: null,
          last_error: null,
          bot_user_id: null,
          bot_username: null,
          latency_ms: null,
        },
      }),
    )

    const client = new ApiClient({
      fetchImpl,
      csrfToken: 'csrf-test',
      maxAttempts: 1,
      createIdempotencyKey: () => 'intent-discord-ptbr',
    })

    render(
      <I18nProvider initialLocale="pt-BR">
        <DiscordConnectionPanel client={client} />
      </I18nProvider>,
    )

    expect(screen.getByRole('heading', { name: 'Bot do Discord' })).toBeInTheDocument()
    expect(screen.getByTestId('discord-inspector-status')).toHaveTextContent('Desconectado')
    expect(screen.getByLabelText('Token do bot')).toBeInTheDocument()
    expect(screen.getByLabelText('IDs de usuários do Discord autorizados')).toBeInTheDocument()
    expect(screen.getByLabelText('IDs de canais permitidos')).toBeInTheDocument()
    expect(screen.getByTestId('discord-setup-guide')).toHaveTextContent('Guia de configuração')
    expect(screen.getByTestId('discord-save-button')).toHaveTextContent(
      'Salvar configurações do Discord',
    )
    expect(screen.getByTestId('discord-test-button')).toHaveTextContent('Testar conexão')
    expect(screen.getByTestId('discord-delete-button')).toHaveTextContent('Desconectar')

    // Invalid snowflake validation also appears in pt-BR
    await user.type(screen.getByTestId('discord-allowed-users-input'), 'invalido')
    await user.click(screen.getByTestId('discord-save-button'))
    expect(await screen.findByTestId('discord-feedback')).toHaveTextContent(
      'ID do Discord inválido. Informe apenas IDs numéricos Snowflake de 17 a 20 dígitos.',
    )
  })

  it('renders 3-card Discord 2.0 layout with invite link, Message Content Intent warning, visual guild/channel/member picker, and Multi-Pulse route CRUD', async () => {
    const user = userEvent.setup()

    const putConfigPayloads: Array<Record<string, unknown>> = []
    const putRoutePayloads: Array<{ url: string; body: Record<string, unknown> }> = []
    const deletedRouteUrls: string[] = []

    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()

      if (method === 'GET' && /\/v1\/integrations\/discord$/.test(url)) {
        return jsonResponse({
          enabled: true,
          has_bot_token: true,
          masked_token_hint: '...99Zz',
          allowed_discord_user_ids: ['123456789012345678'],
          allowed_channel_ids: ['222333444555666777'],
          default_notify_channel_id: null,
          bot_application_id: '111222333444555666',
          bot_user_id: '999888777666555444',
          bot_username: 'OrinPulseBot',
          invite_url: 'https://discord.com/oauth2/authorize?client_id=111222333444555666&scope=bot',
          message_content_intent: 'disabled',
          runtime: {
            status: 'connected',
            last_connected_at: '2026-12-04T12:00:00Z',
            last_error: null,
            bot_user_id: '999888777666555444',
            bot_username: 'OrinPulseBot',
            latency_ms: 42,
          },
        })
      }

      if (method === 'PUT' && /\/v1\/integrations\/discord$/.test(url)) {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>
        putConfigPayloads.push(body)
        return jsonResponse({
          enabled: Boolean(body.enabled),
          has_bot_token: true,
          masked_token_hint: '...99Zz',
          allowed_discord_user_ids: body.allowed_discord_user_ids ?? [],
          allowed_channel_ids: body.allowed_channel_ids ?? [],
          default_notify_channel_id: null,
          bot_application_id: '111222333444555666',
          bot_user_id: '999888777666555444',
          bot_username: 'OrinPulseBot',
          invite_url: 'https://discord.com/oauth2/authorize?client_id=111222333444555666&scope=bot',
          message_content_intent: 'disabled',
          runtime: {
            status: 'connected',
            last_connected_at: '2026-12-04T12:00:00Z',
            last_error: null,
            bot_user_id: '999888777666555444',
            bot_username: 'OrinPulseBot',
            latency_ms: 42,
          },
        })
      }

      if (method === 'GET' && /\/v1\/discord\/guilds$/.test(url)) {
        return jsonResponse({
          guilds: [
            { id: '333444555666777888', name: 'Orin Lab HQ', icon: null, owner: true, permissions: '8' },
          ],
          invite_url: 'https://discord.com/oauth2/authorize?client_id=111222333444555666&scope=bot',
          message_content_intent: 'disabled',
          bot_application_id: '111222333444555666',
          bot_username: 'OrinPulseBot',
        })
      }

      if (method === 'GET' && /\/v1\/discord\/guilds\/333444555666777888\/channels$/.test(url)) {
        return jsonResponse({
          guild_id: '333444555666777888',
          channels: [
            { id: '222333444555666777', name: 'general', type: 0, parent_id: null },
            { id: '444555666777888999', name: 'pulse-alerts', type: 0, parent_id: null },
          ],
          members: [
            { id: '123456789012345678', username: 'carlos', display_name: 'Carlos', bot: false },
            { id: '555666777888999000', username: 'ana', display_name: 'Ana', bot: false },
          ],
          members_intent_missing: true,
        })
      }

      if (method === 'GET' && /\/v1\/pulses$/.test(url)) {
        return jsonResponse({
          items: [
            {
              pulse_id: 'pulse-primary',
              user_id: 'local-user',
              slug: 'primary',
              is_primary: true,
              display_name: 'Orin Pulse',
              user_nickname: 'Carlos',
              response_language: null,
              template_id: null,
              role_summary: null,
              status: 'active',
              autonomy_level: 2,
              mascot_family: 'orb',
              mascot_preset: 'aura',
              mascot_config: {},
              traits: {},
              bond_stage: 'familiar',
              affinity_score: 0.6,
              current_mood: 'calm',
              style_notes: [],
              interaction_count: 5,
              scoped_project_ids: [],
              reflection_provider: null,
              reflection_model_id: null,
              daily_token_budget: 250000,
              tokens_used_today: 0,
              check_interval_minutes: 30,
              deep_reflect_hours: 24,
              quiet_hours: null,
              primary_conversation_id: null,
              pending_initiatives_count: 0,
              active_objectives_count: 0,
              suggested_objectives_count: 0,
              created_at: null,
              updated_at: null,
            },
          ],
          user_preferred_language: 'auto',
          ui_locale: 'en',
        })
      }

      if (method === 'GET' && /\/v1\/discord\/pulse-routes$/.test(url)) {
        return jsonResponse({ items: [] })
      }

      if (method === 'PUT' && /\/v1\/discord\/pulse-routes\/pulse-primary$/.test(url)) {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>
        putRoutePayloads.push({ url, body })
        return jsonResponse({
          route_id: 'dpr_1',
          pulse_id: 'pulse-primary',
          delivery_mode: body.delivery_mode,
          guild_id: body.guild_id ?? null,
          channel_id: body.channel_id ?? null,
          thread_id: body.thread_id ?? null,
          has_dedicated_bot_token: Boolean(body.dedicated_bot_token),
          dedicated_bot_token_hint: body.dedicated_bot_token ? '...ded1' : null,
          dedicated_bot_application_id: null,
          dedicated_bot_user_id: null,
          dedicated_bot_username: null,
          voice_reply_enabled: Boolean(body.voice_reply_enabled),
          enabled: true,
        })
      }

      if (method === 'DELETE' && /\/v1\/discord\/pulse-routes\/pulse-primary$/.test(url)) {
        deletedRouteUrls.push(url)
        return jsonResponse({ deleted: true, pulse_id: 'pulse-primary' })
      }

      return jsonResponse({ detail: `Unexpected ${method} ${url}` }, 404)
    })

    const client = new ApiClient({
      fetchImpl,
      csrfToken: 'csrf-v2',
      maxAttempts: 1,
      createIdempotencyKey: () => 'intent-discord-v2',
    })

    render(
      <I18nProvider initialLocale="en">
        <DiscordConnectionPanel client={client} />
      </I18nProvider>,
    )

    // 3 cards are present
    expect(screen.getByTestId('discord-card-setup')).toBeInTheDocument()
    expect(screen.getByTestId('discord-card-picker')).toBeInTheDocument()
    expect(screen.getByTestId('discord-card-pulse-routes')).toBeInTheDocument()

    // Invite button and Message Content Intent disabled callout appear
    const inviteLink = await screen.findByTestId('discord-invite-bot-link')
    expect(inviteLink).toHaveAttribute(
      'href',
      'https://discord.com/oauth2/authorize?client_id=111222333444555666&scope=bot',
    )
    expect(inviteLink).toHaveAttribute('target', '_blank')
    expect(screen.getByTestId('discord-intent-status')).toHaveTextContent(
      /Enable Message Content Intent/i,
    )

    // Visual picker loads guild, channels, members, and members_intent_missing banner
    expect(await screen.findByTestId('discord-guild-select')).toHaveValue('333444555666777888')
    expect(await screen.findByTestId('discord-members-intent-notice')).toBeInTheDocument()
    expect(screen.getByTestId('discord-advanced-manual-ids')).toBeInTheDocument()

    // Click visual channel and member chips to add their Snowflakes
    await user.click(await screen.findByTestId('discord-channel-chip-444555666777888999'))
    await user.click(await screen.findByTestId('discord-member-chip-555666777888999000'))
    await user.click(screen.getByTestId('discord-save-button'))

    expect(putConfigPayloads).toHaveLength(1)
    expect(putConfigPayloads[0]).toEqual({
      enabled: true,
      bot_token: null,
      allowed_discord_user_ids: ['123456789012345678', '555666777888999000'],
      allowed_channel_ids: ['222333444555666777', '444555666777888999'],
    })

    // Card 3: Configure Multi-Pulse route (channel + voice reply + save + reset)
    const routeCard = await screen.findByTestId('discord-pulse-route-pulse-primary')
    expect(routeCard).toHaveTextContent('Orin Pulse')

    await user.selectOptions(screen.getByTestId('discord-route-mode-pulse-primary'), 'channel')
    await user.selectOptions(
      screen.getByTestId('discord-route-channel-pulse-primary'),
      '444555666777888999',
    )
    await user.click(screen.getByTestId('discord-route-voice-pulse-primary'))
    await user.click(screen.getByTestId('discord-route-save-pulse-primary'))

    expect(putRoutePayloads).toHaveLength(1)
    expect(putRoutePayloads[0].body).toMatchObject({
      delivery_mode: 'channel',
      guild_id: '333444555666777888',
      channel_id: '444555666777888999',
      voice_reply_enabled: true,
      enabled: true,
    })
    expect(await screen.findByTestId('discord-route-feedback-pulse-primary')).toHaveTextContent(
      'Route saved for Orin Pulse.',
    )

    // Reset route via DELETE
    await user.click(screen.getByTestId('discord-route-reset-pulse-primary'))
    expect(deletedRouteUrls).toHaveLength(1)
    expect(await screen.findByTestId('discord-route-feedback-pulse-primary')).toHaveTextContent(
      'Route reset for Orin Pulse.',
    )
  })

  it('validates thread_id in thread mode without requiring channel_id and saves valid thread routes', async () => {
    const user = userEvent.setup()
    const putRoutePayloads: Array<{ url: string; body: Record<string, unknown> }> = []

    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()

      if (method === 'GET' && /\/v1\/integrations\/discord$/.test(url)) {
        return jsonResponse({
          enabled: true,
          has_bot_token: true,
          masked_token_hint: '...99Zz',
          allowed_discord_user_ids: ['123456789012345678'],
          allowed_channel_ids: ['222333444555666777'],
          default_notify_channel_id: null,
          bot_application_id: '111222333444555666',
          bot_user_id: '999888777666555444',
          bot_username: 'OrinPulseBot',
          invite_url: 'https://discord.com/oauth2/authorize?client_id=111222333444555666&scope=bot',
          message_content_intent: 'enabled',
          runtime: {
            status: 'connected',
            last_connected_at: '2026-12-04T12:00:00Z',
            last_error: null,
            bot_user_id: '999888777666555444',
            bot_username: 'OrinPulseBot',
            latency_ms: 42,
          },
        })
      }

      if (method === 'GET' && /\/v1\/discord\/guilds$/.test(url)) {
        return jsonResponse({
          guilds: [
            { id: '333444555666777888', name: 'Orin Lab HQ', icon: null, owner: true, permissions: '8' },
          ],
          invite_url: 'https://discord.com/oauth2/authorize?client_id=111222333444555666&scope=bot',
          message_content_intent: 'enabled',
          bot_application_id: '111222333444555666',
          bot_username: 'OrinPulseBot',
        })
      }

      if (method === 'GET' && /\/v1\/discord\/guilds\/333444555666777888\/channels$/.test(url)) {
        return jsonResponse({
          guild_id: '333444555666777888',
          channels: [
            { id: '222333444555666777', name: 'general', type: 0, parent_id: null },
          ],
          members: [],
          members_intent_missing: false,
        })
      }

      if (method === 'GET' && /\/v1\/pulses$/.test(url)) {
        return jsonResponse({
          items: [
            {
              pulse_id: 'pulse-primary',
              user_id: 'local-user',
              slug: 'primary',
              is_primary: true,
              display_name: 'Orin Pulse',
              user_nickname: 'Carlos',
              response_language: null,
              template_id: null,
              role_summary: null,
              status: 'active',
              autonomy_level: 2,
              mascot_family: 'orb',
              mascot_preset: 'aura',
              mascot_config: {},
              traits: {},
              bond_stage: 'familiar',
              affinity_score: 0.6,
              current_mood: 'calm',
              style_notes: [],
              interaction_count: 5,
              scoped_project_ids: [],
              reflection_provider: null,
              reflection_model_id: null,
              daily_token_budget: 250000,
              tokens_used_today: 0,
              check_interval_minutes: 30,
              deep_reflect_hours: 24,
              quiet_hours: null,
              primary_conversation_id: null,
              pending_initiatives_count: 0,
              active_objectives_count: 0,
              suggested_objectives_count: 0,
              created_at: null,
              updated_at: null,
            },
          ],
          user_preferred_language: 'auto',
          ui_locale: 'en',
        })
      }

      if (method === 'GET' && /\/v1\/discord\/pulse-routes$/.test(url)) {
        return jsonResponse({ items: [] })
      }

      if (method === 'PUT' && /\/v1\/discord\/pulse-routes\/pulse-primary$/.test(url)) {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>
        putRoutePayloads.push({ url, body })
        return jsonResponse({
          route_id: 'dpr_thread_1',
          pulse_id: 'pulse-primary',
          delivery_mode: body.delivery_mode,
          guild_id: body.guild_id ?? null,
          channel_id: body.channel_id ?? null,
          thread_id: body.thread_id ?? null,
          has_dedicated_bot_token: false,
          dedicated_bot_token_hint: null,
          dedicated_bot_application_id: null,
          dedicated_bot_user_id: null,
          dedicated_bot_username: null,
          voice_reply_enabled: Boolean(body.voice_reply_enabled),
          enabled: true,
        })
      }

      return jsonResponse({ detail: `Unexpected ${method} ${url}` }, 404)
    })

    const client = new ApiClient({
      fetchImpl,
      csrfToken: 'csrf-thread',
      maxAttempts: 1,
      createIdempotencyKey: () => 'intent-discord-thread',
    })

    render(
      <I18nProvider initialLocale="en">
        <DiscordConnectionPanel client={client} />
      </I18nProvider>,
    )

    const routeCard = await screen.findByTestId('discord-pulse-route-pulse-primary')
    await user.selectOptions(screen.getByTestId('discord-route-mode-pulse-primary'), 'thread')

    // Thread ID label is clear and NOT misleadingly marked (optional)
    const threadInput = within(routeCard).getByLabelText('Thread ID')
    expect(threadInput).toBe(screen.getByTestId('discord-route-thread-pulse-primary'))
    expect(within(routeCard).queryByText(/Thread ID \(optional\)/i)).not.toBeInTheDocument()

    // Blank thread_id blocks save with localized validation error and does NOT send PUT
    await user.click(screen.getByTestId('discord-route-save-pulse-primary'))
    expect(putRoutePayloads).toHaveLength(0)
    expect(screen.getByTestId('discord-route-feedback-pulse-primary')).toHaveTextContent(
      'Enter a valid Discord thread ID for thread delivery.',
    )

    // Invalid Snowflake thread_id also blocks save
    await user.type(threadInput, 'not-a-snowflake')
    await user.click(screen.getByTestId('discord-route-save-pulse-primary'))
    expect(putRoutePayloads).toHaveLength(0)
    expect(screen.getByTestId('discord-route-feedback-pulse-primary')).toHaveTextContent(
      'Enter a valid Discord thread ID for thread delivery.',
    )

    // Valid Snowflake thread_id WITHOUT channel_id succeeds and sends PUT
    await user.clear(threadInput)
    await user.type(threadInput, '888999000111222333')
    await user.click(screen.getByTestId('discord-route-save-pulse-primary'))

    expect(putRoutePayloads).toHaveLength(1)
    expect(putRoutePayloads[0].url).toMatch(/\/v1\/discord\/pulse-routes\/pulse-primary$/)
    expect(putRoutePayloads[0].body).toMatchObject({
      delivery_mode: 'thread',
      thread_id: '888999000111222333',
      channel_id: null,
    })
    expect(await screen.findByTestId('discord-route-feedback-pulse-primary')).toHaveTextContent(
      'Route saved for Orin Pulse.',
    )
  })
})
