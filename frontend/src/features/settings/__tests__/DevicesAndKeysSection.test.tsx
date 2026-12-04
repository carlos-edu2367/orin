import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { LOCAL_CAPABILITIES } from '../../../api/session'
import { SessionContext, type SessionContextValue } from '../../../app/useSession'
import { I18nProvider, type UiLocale } from '../../../i18n'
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
  push_mode: 'relay',
  has_push_endpoint: false,
  push_endpoint_host: null,
  push_urgency_policy: 'approvals_only',
  push_locale: 'en',
  push_updated_at: '2026-12-03T18:00:00+00:00',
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

const COMPATIBILITY_INFO = {
  min_apk_version: '1.0.0',
  latest_apk_version: '1.0.2',
  apk_download_url: 'https://releases.orin.example.com/orin-pulse-1.0.2.apk',
  sha256: 'abc123def456',
  supported_push_modes: ['relay', 'direct_sse', 'unified_push'],
  server_version: '1.0.0',
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function renderSection(fetchImpl: typeof fetch, isAdmin = true, locale: UiLocale = 'en') {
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
      <I18nProvider initialLocale={locale}>
        <SessionContext.Provider value={session}>
          <DevicesAndKeysSection client={client} />
        </SessionContext.Provider>
      </I18nProvider>
    </MemoryRouter>,
  )
}

describe('DevicesAndKeysSection', () => {
  afterEach(() => {
    window.localStorage.clear()
    vi.useRealTimers()
  })

  it('generates a pairing QR SVG with countdown, displays push badge and APK card, tests push, revokes devices, and manages PATs in English', async () => {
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
    const testPushPayloads: Array<Record<string, unknown>> = []
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url === '/v1/mobile/compatibility' && method === 'GET') {
        return json(COMPATIBILITY_INFO)
      }
      if (url === '/v1/auth/devices' && method === 'GET') return json({ items: [DEVICE_ANDROID] })
      if (url === '/v1/mobile/push/test' && method === 'POST') {
        testPushPayloads.push(JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>)
        return json({
          result: {
            device_id: 'dev_pixel',
            mode: 'relay',
            status: 'sent',
            event_id: 'ev_test_1',
            http_status: 202,
            error: null,
          },
        })
      }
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

    renderSection(fetchImpl, true, 'en')
    const user = userEvent.setup()

    // 1. Existing device, push badge, APK card, & PAT rendered
    expect(await screen.findByText('Pixel 9 Pro')).toBeInTheDocument()
    expect(screen.getByTestId('device-push-mode-dev_pixel')).toHaveTextContent(
      'Zero-Knowledge Relay',
    )
    expect(screen.getByTestId('device-push-policy-dev_pixel')).toHaveTextContent('Approvals only')
    expect(screen.getByText('Laptop CLI')).toBeInTheDocument()
    expect(screen.getByLabelText(/admin/i)).toBeInTheDocument()

    const apkCard = await screen.findByTestId('mobile-apk-compatibility-card')
    expect(within(apkCard).getByTestId('mobile-apk-latest-version')).toHaveTextContent('v1.0.2')
    expect(within(apkCard).getByTestId('mobile-apk-download-link')).toHaveAttribute(
      'href',
      COMPATIBILITY_INFO.apk_download_url,
    )
    expect(
      within(apkCard).getByRole('img', { name: /Android APK download QR code/i }),
    ).toBeInTheDocument()

    // 2. Send test push and verify inline feedback
    await user.click(screen.getByTestId('device-test-push-dev_pixel'))
    expect(testPushPayloads).toEqual([{ device_id: 'dev_pixel', urgency: 'immediate' }])
    expect(await screen.findByTestId('device-test-push-feedback-dev_pixel')).toHaveTextContent(
      'Test push sent (Zero-Knowledge Relay).',
    )

    // 3. Generate QR code & verify SVG + countdown + payload
    await user.click(screen.getByRole('button', { name: 'Generate QR Code' }))
    const qrPanel = await screen.findByTestId('pairing-qr-panel')
    expect(within(qrPanel).getByRole('img', { name: /Mobile pairing QR code/i })).toBeInTheDocument()
    expect(
      within(qrPanel).getByText(
        /orin:\/\/pair\?server=https:\/\/orin\.example\.com&code=code_secret_123/,
      ),
    ).toBeInTheDocument()
    expect(within(qrPanel).getByTestId('pairing-countdown')).toHaveTextContent(
      /Expires in 0[12]:\d{2}/,
    )

    // 4. Revoke connected device
    const deviceRow = screen.getByText('Pixel 9 Pro').closest('tr') as HTMLElement
    await user.click(within(deviceRow).getByRole('button', { name: 'Revoke' }))
    expect(screen.queryByText('Pixel 9 Pro')).not.toBeInTheDocument()

    // 5. Create PAT with scopes and verify one-time secret reveal
    await user.type(screen.getByLabelText('Key name'), 'CI Deploy')
    await user.type(screen.getByLabelText('Expires in days (optional)'), '30')
    await user.click(screen.getByLabelText(/code:full/i))
    await user.click(screen.getByRole('button', { name: 'Create API Key' }))

    const banner = await screen.findByTestId('pat-reveal-banner')
    expect(banner).toHaveTextContent('orin_pat_xyz99_full_secret_token_once')
    expect(banner).toHaveTextContent(/will not be shown again/i)

    // 6. Revoke existing PAT
    const patRow = screen.getByText('Laptop CLI').closest('tr') as HTMLElement
    await user.click(within(patRow).getByRole('button', { name: 'Revoke' }))
    expect(screen.queryByText('Laptop CLI')).not.toBeInTheDocument()
  })

  it('renders pt-BR copy, hides admin scope for non-admin members, and ticks countdown timer', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-03T18:00:00.000Z'))

    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url === '/v1/auth/devices' && method === 'GET') return json({ items: [DEVICE_ANDROID] })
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

    renderSection(fetchImpl, false, 'pt-BR')
    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(screen.getByTestId('device-push-mode-dev_pixel')).toHaveTextContent(
      'Relay Zero-Knowledge',
    )
    expect(screen.getByTestId('device-test-push-dev_pixel')).toHaveTextContent(
      'Enviar push de teste',
    )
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

  it('shows localized queued success feedback when testMobilePush returns queued_sse for a direct_sse device', async () => {
    const user = userEvent.setup()
    const directSseDevice = {
      ...DEVICE_ANDROID,
      device_id: 'dev_direct_sse',
      device_name: 'Pixel Direct',
      push_mode: 'direct_sse',
    }

    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url === '/v1/mobile/compatibility' && method === 'GET') return json(COMPATIBILITY_INFO)
      if (url === '/v1/auth/devices' && method === 'GET') return json({ items: [directSseDevice] })
      if (url === '/v1/auth/pats' && method === 'GET') return json({ items: [] })
      if (url === '/v1/mobile/push/test' && method === 'POST') {
        return json({
          result: {
            device_id: 'dev_direct_sse',
            mode: 'direct_sse',
            status: 'queued_sse',
            event_id: 'evt_sse_1',
            http_status: null,
            error: null,
          },
        })
      }
      return json({ items: [] })
    })

    renderSection(fetchImpl, true, 'en')

    const testBtn = await screen.findByTestId('device-test-push-dev_direct_sse')
    await user.click(testBtn)

    const feedback = await screen.findByTestId('device-test-push-feedback-dev_direct_sse')
    expect(feedback).toHaveClass('is-success')
    expect(feedback).toHaveAttribute('role', 'status')
    expect(feedback).toHaveTextContent('Test notification queued via Direct Stream.')
    expect(feedback).not.toHaveTextContent('queued_sse')
  })

  it('shows localized unconfigured warning without leaking raw relay_unconfigured when testMobilePush returns unconfigured', async () => {
    const user = userEvent.setup()

    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url === '/v1/mobile/compatibility' && method === 'GET') return json(COMPATIBILITY_INFO)
      if (url === '/v1/auth/devices' && method === 'GET') return json({ items: [DEVICE_ANDROID] })
      if (url === '/v1/auth/pats' && method === 'GET') return json({ items: [] })
      if (url === '/v1/mobile/push/test' && method === 'POST') {
        return json({
          result: {
            device_id: 'dev_pixel',
            mode: 'relay',
            status: 'unconfigured',
            event_id: null,
            http_status: null,
            error: 'relay_unconfigured',
          },
        })
      }
      return json({ items: [] })
    })

    renderSection(fetchImpl, true, 'en')

    const testBtn = await screen.findByTestId('device-test-push-dev_pixel')
    await user.click(testBtn)

    const feedback = await screen.findByTestId('device-test-push-feedback-dev_pixel')
    expect(feedback).toHaveClass('is-warning')
    expect(feedback).toHaveAttribute('role', 'status')
    expect(feedback).toHaveTextContent(
      'The server push relay is not configured. Switch this device to Direct Stream or UnifiedPush to receive notifications.',
    )
    expect(feedback).not.toHaveTextContent('relay_unconfigured')
  })
})
