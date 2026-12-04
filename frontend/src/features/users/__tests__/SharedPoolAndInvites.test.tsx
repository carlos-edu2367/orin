import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { LOCAL_CAPABILITIES } from '../../../api/session'
import { SessionContext, type SessionContextValue } from '../../../app/useSession'
import { UsersSection } from '../UsersSection'

const SERVER_CAPS = {
  ...LOCAL_CAPABILITIES,
  shell: false,
  mcp_stdio: false,
  plugin_hooks: false,
  omniroute: false,
  host_folders: false,
  profile_files: true,
  open_in_desktop_app: false,
  ui_updater: false,
  user_admin: true,
}

const ADMIN_USER = {
  user_id: 'local-user',
  username: 'carla',
  display_name: 'Carla',
  role: 'admin',
  active: true,
  must_change_password: false,
  created_at: '2026-12-01T10:00:00+00:00',
  updated_at: '2026-12-01T10:00:00+00:00',
  password_changed_at: '2026-12-01T10:00:00+00:00',
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function renderUsers(fetchImpl: typeof fetch) {
  const client = new ApiClient({ fetchImpl, maxAttempts: 1 })
  const session: SessionContextValue = {
    mode: 'session',
    user: {
      userId: 'local-user',
      username: 'carla',
      displayName: 'Carla',
      role: 'admin',
      active: true,
      mustChangePassword: false,
    },
    capabilities: SERVER_CAPS,
    isAdmin: true,
    refresh: async () => undefined,
    signOut: async () => undefined,
  }
  return render(
    <MemoryRouter initialEntries={['/settings/users']}>
      <SessionContext.Provider value={session}>
        <UsersSection client={client} />
      </SessionContext.Provider>
    </MemoryRouter>,
  )
}

describe('UsersSection — Magic Invites & Shared AI Pool', () => {
  it('generates and revokes Magic Invites with link and QR SVG', async () => {
    let invites = [
      {
        invite_id: 'inv_existing',
        created_by_user_id: 'local-user',
        suggested_display_name: 'Ana Paula',
        role: 'member',
        default_ui_locale: 'pt-BR',
        default_preferred_language: 'pt-BR',
        use_shared_ai_pool: true,
        daily_budget_usd: 2.0,
        max_uses: 3,
        uses_count: 1,
        remaining_uses: 2,
        expires_at: '2027-01-01T00:00:00+00:00',
        revoked: false,
        accepted_user_id: null,
        created_at: '2026-12-03T10:00:00+00:00',
      },
    ]

    const createdBodies: Array<Record<string, unknown>> = []
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url === '/v1/admin/users' && method === 'GET') return json({ items: [ADMIN_USER] })
      if (url === '/v1/admin/invites' && method === 'GET') return json({ items: invites })
      if (url === '/v1/admin/invites' && method === 'POST') {
        const parsed = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>
        createdBodies.push(parsed)
        const createdInvite = {
          invite_id: 'inv_new_1',
          created_by_user_id: 'local-user',
          suggested_display_name: 'João Pedro',
          role: 'member',
          default_ui_locale: String(parsed.default_ui_locale ?? 'en'),
          default_preferred_language: 'auto',
          use_shared_ai_pool: true,
          daily_budget_usd: 3.5,
          max_uses: 2,
          uses_count: 0,
          remaining_uses: 2,
          expires_at: '2027-01-10T00:00:00+00:00',
          revoked: false,
          accepted_user_id: null,
          created_at: '2026-12-03T12:00:00+00:00',
        }
        invites = [createdInvite, ...invites]
        return json(
          {
            invite: createdInvite,
            token: 'orin_inv_magic_token_999',
            invite_url: 'https://orin.example.com/invite/orin_inv_magic_token_999',
            qr_payload: 'orin://invite?server=https://orin.example.com&token=orin_inv_magic_token_999',
          },
          201,
        )
      }
      if (url === '/v1/admin/invites/inv_existing' && method === 'DELETE') {
        invites = invites.map((item) => (
          item.invite_id === 'inv_existing' ? { ...item, revoked: true } : item
        ))
        return new Response(null, { status: 204 })
      }
      return json({ items: [] })
    })

    renderUsers(fetchImpl)
    const user = userEvent.setup()

    await user.click(screen.getByRole('tab', { name: 'Convites Mágicos' }))
    expect(await screen.findByText('Ana Paula')).toBeInTheDocument()
    expect(screen.getByText('1/3')).toBeInTheDocument()

    // Default UI locale aligns with backend ('en') while keeping 'pt-BR' selectable
    const localeSelect = screen.getByLabelText('Idioma da interface padrão')
    expect(localeSelect).toHaveValue('en')
    expect(within(localeSelect).getByRole('option', { name: 'Português (Brasil)' })).toHaveValue('pt-BR')

    // Create new Magic Invite
    await user.type(screen.getByLabelText('Nome sugerido (opcional)'), 'João Pedro')
    await user.type(screen.getByLabelText('Limite diário USD (opcional)'), '3.5')
    const maxUsesInput = screen.getByLabelText('Máximo de usos')
    await user.clear(maxUsesInput)
    await user.type(maxUsesInput, '2')
    await user.click(screen.getByRole('button', { name: 'Gerar Link Mágico' }))

    const banner = await screen.findByTestId('created-invite-banner')
    expect(createdBodies[0]).toMatchObject({ default_ui_locale: 'en' })
    expect(banner).toHaveTextContent('https://orin.example.com/invite/orin_inv_magic_token_999')
    expect(within(banner).getByRole('img', { name: /QR Code do Link Mágico/i })).toBeInTheDocument()

    // Revoke existing invite
    const anaRow = screen.getByText('Ana Paula').closest('tr') as HTMLElement
    await user.click(within(anaRow).getByRole('button', { name: 'Revogar' }))
    expect(await within(anaRow).findByText('Revogado')).toBeInTheDocument()
  })

  it('configures and removes Shared AI Pool providers and renders daily usage', async () => {
    let providers: Array<Record<string, unknown>> = [
      {
        provider: 'openrouter',
        enabled: true,
        has_key: true,
        base_url: null,
        default_fast_model: 'google/gemini-2.5-flash',
        default_smart_model: 'anthropic/claude-sonnet-4',
        default_vision_model: 'openai/gpt-4o',
        default_stt_model: null,
        default_tts_model: null,
        member_daily_token_limit: 500000,
        member_daily_cost_limit_usd: 2.0,
        updated_by_user_id: 'local-user',
        updated_at: '2026-12-03T11:00:00+00:00',
      },
    ]

    const usageSummary = [
      {
        user_id: 'usr_maria',
        usage_date: '2026-12-03',
        input_tokens: 12000,
        output_tokens: 4500,
        tokens_used: 16500,
        estimated_cost_usd: 0.1425,
        request_count: 9,
        updated_at: '2026-12-03T18:30:00+00:00',
      },
    ]

    const putBodies: Array<Record<string, unknown>> = []
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url === '/v1/admin/users' && method === 'GET') return json({ items: [ADMIN_USER] })
      if (url.startsWith('/v1/admin/shared-pool') && method === 'GET') {
        return json({
          providers,
          usage_summary: usageSummary,
          usage_date: '2026-12-03',
        })
      }
      if (url === '/v1/admin/shared-pool/openai' && method === 'PUT') {
        const parsed = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>
        putBodies.push(parsed)
        const saved = {
          provider: 'openai',
          enabled: parsed.enabled !== false,
          has_key: true,
          base_url: null,
          default_fast_model: (parsed.default_fast_model as string | null) ?? null,
          default_smart_model: (parsed.default_smart_model as string | null) ?? null,
          default_vision_model: (parsed.default_vision_model as string | null) ?? null,
          default_stt_model: null,
          default_tts_model: null,
          member_daily_token_limit: Number(parsed.member_daily_token_limit ?? 500000),
          member_daily_cost_limit_usd: Number(parsed.member_daily_cost_limit_usd ?? 2.0),
          updated_by_user_id: 'local-user',
          updated_at: '2026-12-03T19:00:00+00:00',
        }
        providers = [...providers, saved]
        return json(saved)
      }
      if (url === '/v1/admin/shared-pool/openrouter' && method === 'DELETE') {
        providers = providers.filter((item) => item.provider !== 'openrouter')
        return new Response(null, { status: 204 })
      }
      return json({ items: [] })
    })

    renderUsers(fetchImpl)
    const user = userEvent.setup()

    await user.click(screen.getByRole('tab', { name: 'Shared AI Pool' }))

    // Existing provider + daily usage summary visible
    expect(await screen.findByText('google/gemini-2.5-flash · anthropic/claude-sonnet-4 · openai/gpt-4o')).toBeInTheDocument()
    expect(screen.getByText('usr_maria')).toBeInTheDocument()
    expect(screen.getByText('$0.1425')).toBeInTheDocument()

    // Save OpenAI provider with key, models & fair_use_budget
    await user.selectOptions(screen.getByLabelText('Provedor compartilhado'), 'openai')
    await user.type(screen.getByLabelText('Chave API'), 'sk-shared-secret-key')
    await user.type(screen.getByLabelText(/Modelo rápido padrão/i), 'gpt-4o-mini')
    await user.type(screen.getByLabelText(/Modelo inteligente padrão/i), 'gpt-4o')
    const costInput = screen.getByLabelText('Limite diário USD por membro')
    await user.clear(costInput)
    await user.type(costInput, '5')
    await user.click(screen.getByRole('button', { name: 'Salvar provedor' }))

    expect(await screen.findByText(/OpenAI salvo no Shared AI Pool/i)).toBeInTheDocument()
    expect(putBodies[0]).toMatchObject({
      api_key: 'sk-shared-secret-key',
      enabled: true,
      default_fast_model: 'gpt-4o-mini',
      default_smart_model: 'gpt-4o',
      member_daily_cost_limit_usd: 5,
    })
    // Secret key input is cleared immediately after save
    expect(screen.getByLabelText('Chave API')).toHaveValue('')

    // Remove OpenRouter provider
    const openrouterRow = screen.getByText('google/gemini-2.5-flash · anthropic/claude-sonnet-4 · openai/gpt-4o').closest('tr') as HTMLElement
    await user.click(within(openrouterRow).getByRole('button', { name: 'Remover' }))
    expect(await screen.findByText(/OpenRouter removido do Shared AI Pool/i)).toBeInTheDocument()
  })
})
