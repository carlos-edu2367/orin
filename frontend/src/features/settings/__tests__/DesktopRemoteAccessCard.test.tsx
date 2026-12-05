import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { I18nProvider } from '../../../i18n'
import { DesktopRemoteAccessCard } from '../DesktopRemoteAccessCard'

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const BASE_STATUS = {
  supported: true,
  state: 'stopped',
  running: false,
  mode: 'cloudflare',
  public_url: null,
  local_bind_url: null,
  lan_ip: '192.168.1.44',
  lan_port: 49210,
  custom_url: null,
  username: 'local',
  password_configured: false,
  cloudflared_installed: true,
  download_progress: null,
  error: null,
  started_at: null,
}

const PAIRED_DEVICE = {
  device_id: 'dev_1',
  device_name: 'Pixel do Carlos',
  platform: 'android',
  scopes: ['api', 'pulse:read', 'pulse:interact', 'pulse:approve'],
  has_public_key: false,
  has_push_token: false,
  push_mode: 'direct_sse',
  has_push_endpoint: false,
  push_endpoint_host: null,
  push_urgency_policy: 'all',
  push_locale: 'pt-BR',
  push_updated_at: null,
  last_ip: '192.168.1.12',
  last_seen_at: '2026-12-05T12:00:00+00:00',
  revoked: false,
  created_at: '2026-12-05T11:00:00+00:00',
  access_expires_at: '2026-12-05T12:15:00+00:00',
  refresh_expires_at: '2027-03-05T12:00:00+00:00',
}

describe('DesktopRemoteAccessCard', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('activates 1-click Cloudflare remote access, auto-generates QR code, revokes devices, and supports advanced LAN/Custom modes', async () => {
    const startBodies: Array<Record<string, unknown>> = []
    let devices = [PAIRED_DEVICE]
    let currentStatus: Record<string, unknown> = { ...BASE_STATUS }

    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url === '/v1/remote-access/status' && method === 'GET') {
        return json(currentStatus)
      }
      if (url === '/v1/remote-access/devices' && method === 'GET') {
        return json({ items: devices })
      }
      if (url === '/v1/remote-access/start' && method === 'POST') {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>
        startBodies.push(body)
        const mode = (body.mode as string) || 'cloudflare'
        const publicUrl =
          mode === 'lan'
            ? `http://192.168.1.44:${body.lan_port ?? 49210}`
            : mode === 'custom'
              ? String(body.custom_url)
              : 'https://orin-easy-demo.trycloudflare.com'
        currentStatus = {
          ...currentStatus,
          state: 'running',
          running: true,
          mode,
          password_configured: true,
          public_url: publicUrl,
          local_bind_url: mode === 'custom' ? 'http://127.0.0.1:49210' : null,
        }
        return json(currentStatus)
      }
      if (url === '/v1/remote-access/pairing-code' && method === 'POST') {
        return json(
          {
            pairing_id: 'pair_local_1',
            pairing_code: 'code_abc123',
            expires_at: new Date(Date.now() + 120_000).toISOString(),
            scopes: ['api', 'pulse:read', 'pulse:interact', 'pulse:approve'],
            qr_payload: `orin://pair?server=${currentStatus.public_url}&code=code_abc123`,
          },
          201,
        )
      }
      if (url === '/v1/remote-access/devices/dev_1' && method === 'DELETE') {
        devices = []
        return new Response(null, { status: 204 })
      }
      if (url === '/v1/remote-access/stop' && method === 'POST') {
        currentStatus = { ...currentStatus, state: 'stopped', running: false, public_url: null }
        return json(currentStatus)
      }
      return json({})
    })

    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })
    const user = userEvent.setup()

    render(
      <I18nProvider initialLocale="pt-BR">
        <DesktopRemoteAccessCard client={client} />
      </I18nProvider>,
    )

    // 1. Initial password prompt + 1-click Cloudflare button
    const passwordInput = await screen.findByTestId('remote-access-password-input')
    await user.type(passwordInput, 'senha-muito-segura-123')
    await user.click(screen.getByTestId('remote-access-start-button'))

    // 2. Tunnel runs and auto-generates QR code
    await waitFor(() => {
      expect(screen.getByTestId('remote-access-public-url')).toHaveTextContent(
        'https://orin-easy-demo.trycloudflare.com',
      )
    })
    expect(await screen.findByTestId('remote-access-pairing-qr')).toBeInTheDocument()
    expect(startBodies[0]).toMatchObject({ mode: 'cloudflare', password: 'senha-muito-segura-123' })

    // 3. Revoke paired device
    expect(screen.getByText('Pixel do Carlos')).toBeInTheDocument()
    await user.click(screen.getByTestId('remote-device-revoke-dev_1'))
    await waitFor(() => {
      expect(screen.queryByText('Pixel do Carlos')).not.toBeInTheDocument()
    })

    // 4. Open Advanced Options and switch to LAN/Wi-Fi
    await user.click(screen.getByTestId('remote-access-advanced-toggle'))
    expect(screen.getByTestId('remote-access-advanced-panel')).toBeInTheDocument()
    await user.click(screen.getByTestId('remote-mode-lan'))
    expect(screen.getByText(/192\.168\.1\.44/)).toBeInTheDocument()
    await user.click(screen.getByTestId('remote-access-apply-mode-button'))

    await waitFor(() => {
      expect(screen.getByTestId('remote-access-public-url')).toHaveTextContent('http://192.168.1.44:49210')
    })

    // 5. Switch to Custom HTTPS URL
    await user.click(screen.getByTestId('remote-mode-custom'))
    await user.type(screen.getByTestId('remote-access-custom-url-input'), 'https://orin.meudominio.com')
    await user.click(screen.getByTestId('remote-access-apply-mode-button'))
    await waitFor(() => {
      expect(screen.getByTestId('remote-access-public-url')).toHaveTextContent('https://orin.meudominio.com')
    })

    // 6. Stop remote access
    await user.click(screen.getByTestId('remote-access-stop-button'))
    await waitFor(() => {
      expect(screen.queryByTestId('remote-access-live')).not.toBeInTheDocument()
    })
  })
})
