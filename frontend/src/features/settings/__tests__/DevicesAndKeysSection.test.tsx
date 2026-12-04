import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { LOCAL_CAPABILITIES } from '../../../api/session'
import { SessionContext, type SessionContextValue } from '../../../app/useSession'
import { DevicesAndKeysSection } from '../DevicesAndKeysSection'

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

const DEVICE_ANDROID = {
  device_id: 'dev_pixel',
  device_name: 'Pixel 9 Pro',
  platform: 'android',
  scopes: ['api', 'pulse:read', 'pulse:interact'],
  has_public_key: true,
  has_push_token: true,
  last_ip: '198.51.100.10',
  last_seen_at: '2026-12-03T18:00:00+00:00',
  revoked: false,
  created_at: '2026-12-01T10:00:00+00:00',
  access_expires_at: '2026-12-03T18:15:00+00:00',
  refresh_expires_at: '2027-03-01T10:00:00+00:00',
}

const EXISTING_PAT = {
  credential_ref: 'pat_cli_1',
  name: 'Laptop CLI',
  token_prefix: 'orin_pat_abc12...',
  scopes: ['code:full', 'pulse:read'],
  revoked: false,
  created_at: '2026-12-02T10:00:00+00:00',
  last_used_at: '2026-12-03T15:00:00+00:00',
  expires_at: null,
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function renderSection(fetchImpl: typeof fetch, isAdmin = true) {
  const client = new ApiClient({ fetchImpl, maxAttempts: 1 })
  const session: SessionContextValue = {
    mode: 'session',
    user: {
      userId: isAdmin ? 'local-user' : 'usr_member',
      username: isAdmin ? 'carla' : 'bruno',
      displayName: isAdmin ? 'Carla' : 'Bruno',
      role: isAdmin ? 'admin' : 'member',
      active: true,
      mustChangePassword: false,
    },
    capabilities: SERVER_CAPS,
    isAdmin,
    refresh: async () => undefined,
    signOut: async () => undefined,
  }
  return render(
    <MemoryRouter initialEntries={['/settings/devices-access']}>
      <SessionContext.Provider value={session}>
        <DevicesAndKeysSection client={client} />
      </SessionContext.Provider>
    </MemoryRouter>,
  )
}

describe('DevicesAndKeysSection', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('generates a pairing QR SVG with countdown, lists and revokes devices, and manages PATs', async () => {
    const futureExpiry = new Date(Date.now() + 120_000).toISOString()
    const createdPat = {
      credential_ref: 'pat_ci_2',
      name: 'CI Deploy',
      token_prefix: 'orin_pat_xyz99...',
      scopes: ['pulse:read', 'pulse:interact', 'code:full'],
      revoked: false,
      created_at: '2026-12-03T19:00:00+00:00',
      last_used_at: null,
      expires_at: '2027-01-02T19:00:00+00:00',
      token: 'orin_pat_xyz99_full_secret_token_once',
    }

    let patsState: Array<Record<string, unknown>> = [EXISTING_PAT]
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url === '/v1/auth/devices' && method === 'GET') return json({ items: [DEVICE_ANDROID] })
      if (url === '/v1/auth/devices/pairing-code' && method === 'POST') {
        return json(
          {
            pairing_id: 'pair_1',
            pairing_code: 'code_secret_123',
            expires_at: futureExpiry,
            scopes: ['api', 'pulse:read', 'pulse:interact', 'pulse:approve'],
            qr_payload: 'orin://pair?server=https://orin.example.com&code=code_secret_123',
          },
          201,
        )
      }
      if (url === '/v1/auth/devices/dev_pixel' && method === 'DELETE') {
        return new Response(null, { status: 204 })
      }
      if (url === '/v1/auth/pats' && method === 'GET') return json({ items: patsState })
      if (url === '/v1/auth/pats' && method === 'POST') {
        patsState = [createdPat, ...patsState]
        return json(createdPat, 201)
      }
      if (url === '/v1/auth/pats/pat_cli_1' && method === 'DELETE') {
        patsState = patsState.filter((item) => item.credential_ref !== 'pat_cli_1')
        return new Response(null, { status: 204 })
      }
      return json({ items: [] })
    })

    renderSection(fetchImpl, true)
    const user = userEvent.setup()

    // 1. Existing device & PAT rendered
    expect(await screen.findByText('Pixel 9 Pro')).toBeInTheDocument()
    expect(screen.getByText('Laptop CLI')).toBeInTheDocument()
    expect(screen.getByLabelText(/admin/i)).toBeInTheDocument()

    // 2. Generate QR code & verify SVG + countdown + payload
    await user.click(screen.getByRole('button', { name: 'Gerar QR Code' }))
    const qrPanel = await screen.findByTestId('pairing-qr-panel')
    expect(within(qrPanel).getByRole('img', { name: /QR Code de pareamento mobile/i })).toBeInTheDocument()
    expect(within(qrPanel).getByText(/orin:\/\/pair\?server=https:\/\/orin\.example\.com&code=code_secret_123/)).toBeInTheDocument()
    expect(within(qrPanel).getByTestId('pairing-countdown')).toHaveTextContent(/Expira em 0[12]:\d{2}/)

    // 3. Revoke connected device
    const deviceRow = screen.getByText('Pixel 9 Pro').closest('tr') as HTMLElement
    await user.click(within(deviceRow).getByRole('button', { name: 'Revogar' }))
    expect(screen.queryByText('Pixel 9 Pro')).not.toBeInTheDocument()

    // 4. Create PAT with scopes and verify one-time secret reveal
    await user.type(screen.getByLabelText('Nome da chave'), 'CI Deploy')
    await user.type(screen.getByLabelText('Validade em dias (opcional)'), '30')
    await user.click(screen.getByLabelText(/code:full/i))
    await user.click(screen.getByRole('button', { name: 'Criar API Key' }))

    const banner = await screen.findByTestId('pat-reveal-banner')
    expect(banner).toHaveTextContent('orin_pat_xyz99_full_secret_token_once')
    expect(banner).toHaveTextContent(/não será exibido novamente/i)

    // 5. Revoke existing PAT
    const patRow = screen.getByText('Laptop CLI').closest('tr') as HTMLElement
    await user.click(within(patRow).getByRole('button', { name: 'Revogar' }))
    expect(screen.queryByText('Laptop CLI')).not.toBeInTheDocument()
  })

  it('hides the admin scope checkbox for non-admin members and ticks countdown timer', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-03T18:00:00.000Z'))

    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url === '/v1/auth/devices' && method === 'GET') return json({ items: [] })
      if (url === '/v1/auth/pats' && method === 'GET') return json({ items: [] })
      if (url === '/v1/auth/devices/pairing-code' && method === 'POST') {
        return json(
          {
            pairing_id: 'pair_2',
            pairing_code: 'short_code',
            expires_at: '2026-12-03T18:00:05.000Z',
            scopes: ['pulse:read'],
            qr_payload: 'orin://pair?server=https://orin.example.com&code=short_code',
          },
          201,
        )
      }
      return json({ items: [] })
    })

    renderSection(fetchImpl, false)
    await act(async () => {
      await Promise.resolve()
    })

    expect(screen.queryByLabelText(/Administrar perfis/i)).not.toBeInTheDocument()

    const genBtn = screen.getByRole('button', { name: 'Gerar QR Code' })
    await act(async () => {
      genBtn.click()
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(screen.getByTestId('pairing-countdown')).toHaveTextContent('Expira em 00:05 (5s)')
    await act(async () => {
      vi.advanceTimersByTime(6000)
    })
    expect(screen.getByTestId('pairing-countdown')).toHaveTextContent(/Código expirado/i)
  })
})
