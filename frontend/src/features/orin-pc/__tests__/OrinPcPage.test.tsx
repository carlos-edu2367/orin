import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { routes } from '../../../app/routes'
import { I18nProvider, translate, type TranslateFn } from '../../../i18n'
import { WorkspaceNavigation } from '../../projects/WorkspaceNavigation'
import { translateOrinPcErrorCode } from '../orinPcErrors'
import { OrinPcPage } from '../OrinPcPage'
import { OrinPcScreenPage } from '../OrinPcScreenPage'
import type { PcScreenRfbFactory, PcScreenRfbLike } from '../PcScreen'

function jsonResponse(body: unknown, status = 200): Response {
  if (status === 204) return new Response(null, { status: 204 })
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

class StubRfb extends EventTarget implements PcScreenRfbLike {
  scaleViewport = false
  resizeSession = false
  focusOnClick = false
  disconnect() {}
}

const stubRfbFactory: PcScreenRfbFactory = () => {
  const inst = new StubRfb()
  queueMicrotask(() => {
    inst.dispatchEvent(new CustomEvent('connect', { detail: {} }))
  })
  return inst
}

function makeStatus(overrides: Record<string, unknown> = {}) {
  return {
    available: true,
    unavailable_reason: null,
    state: 'running',
    install: null,
    error: null,
    provision_version: 1,
    expected_provision_version: 1,
    needs_reprovision: false,
    needs_restart: false,
    settings: {
      resolution: 'fit',
      context_sharing: true,
      keep_running_on_exit: true,
      allow_mirrored_networking: false,
    },
    session: {
      geometry: '1600x900',
      started_at: '2026-12-10T16:00:00Z',
    },
    wsl: {
      version: '2.6.3.0',
      networking_mode: 'nat',
    },
    viewers: 1,
    ...overrides,
  }
}

type MockServerOptions = {
  initialStatus?: Record<string, unknown>
  conversations?: Array<{ id: string; title: string; updated_at: string | null }>
  blockMirroredUntilAllowed?: boolean
  installConflictCode?: string
  uninstallConflictCode?: string
}

function createOrinPcMockServer(options: MockServerOptions = {}) {
  let currentStatus = makeStatus(options.initialStatus)
  const conversations = [...(options.conversations ?? [{ id: 'conv_pc_1', title: 'Conversa PC 1', updated_at: '2026-12-10T16:00:00Z' }])]
  const requests: Array<{ method: string; path: string; body: unknown; headers: Headers }> = []
  let createdCount = 0

  const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
    const rawUrl = typeof input === 'string' ? input : (input as Request).url
    const parsedUrl = new URL(rawUrl, 'http://127.0.0.1:8000')
    const pathname = parsedUrl.pathname
    const method = (init?.method ?? 'GET').toUpperCase()
    const body = init?.body ? JSON.parse(String(init.body)) : undefined
    const headers = new Headers(init?.headers)
    requests.push({ method, path: pathname, body, headers })

    if (pathname === '/v1/orin-pc' && method === 'GET') {
      return jsonResponse(currentStatus)
    }
    if (pathname === '/v1/orin-pc/install' && method === 'POST') {
      if (options.installConflictCode) {
        return jsonResponse(
          { error: { code: options.installConflictCode, message: `Conflict: ${options.installConflictCode}` } },
          409,
        )
      }
      currentStatus = makeStatus({
        state: 'installing',
        install: { progress: 0.1, phase: 'download', message: 'Baixando Debian 13' },
      })
      return jsonResponse(currentStatus, 202)
    }
    if (pathname === '/v1/orin-pc/install/cancel' && method === 'POST') {
      currentStatus = makeStatus({
        state: 'error',
        provision_version: null,
        error: { code: 'install_cancelled', message: 'Instalação cancelada pelo usuário.' },
      })
      return jsonResponse(currentStatus)
    }
    if (pathname === '/v1/orin-pc/start' && method === 'POST') {
      const settingsObj = currentStatus.settings as Record<string, unknown>
      if (options.blockMirroredUntilAllowed && !settingsObj.allow_mirrored_networking) {
        return jsonResponse(
          {
            error: {
              code: 'networking_mirrored',
              message: 'WSL em modo mirrored exige confirmação explícita.',
            },
          },
          409,
        )
      }
      currentStatus = makeStatus({ ...currentStatus, state: 'running' })
      return jsonResponse(currentStatus)
    }
    if (pathname === '/v1/orin-pc/stop' && method === 'POST') {
      currentStatus = makeStatus({ state: 'stopped' })
      return jsonResponse(currentStatus)
    }
    if (pathname === '/v1/orin-pc/restart' && method === 'POST') {
      currentStatus = makeStatus({ state: 'running', needs_restart: false })
      return jsonResponse(currentStatus)
    }
    if (pathname === '/v1/orin-pc/settings' && method === 'PATCH') {
      const patch = (body ?? {}) as Record<string, unknown>
      currentStatus = makeStatus({
        ...currentStatus,
        settings: {
          ...(currentStatus.settings as Record<string, unknown>),
          ...patch,
        },
      })
      return jsonResponse(currentStatus)
    }
    if (pathname === '/v1/orin-pc/password' && method === 'POST') {
      return jsonResponse(null, 204)
    }
    if (pathname === '/v1/orin-pc/uninstall' && method === 'POST') {
      const payload = (body ?? {}) as { confirm?: string; remove_unrecognized?: boolean }
      if (options.uninstallConflictCode) {
        if (options.uninstallConflictCode === 'distro_unrecognized' && payload.remove_unrecognized === true) {
          currentStatus = makeStatus({ state: 'not_installed', provision_version: null })
          return jsonResponse(currentStatus)
        }
        return jsonResponse(
          { error: { code: options.uninstallConflictCode, message: `Conflict: ${options.uninstallConflictCode}` } },
          409,
        )
      }
      currentStatus = makeStatus({ state: 'not_installed', provision_version: null })
      return jsonResponse(currentStatus)
    }
    if (pathname === '/v1/orin-pc/context' && method === 'GET') {
      return jsonResponse({
        captured_at: '2026-12-10T16:05:00Z',
        active_window: { id: '0x1', title: 'main.py - VS Code', app: 'code', active: true },
        selection: 'def hello():',
        editor: {
          file: '/home/orin/main.py',
          language: 'python',
          dirty: false,
          cursor: { line: 1, column: 1 },
          selection: '',
          visible_text: 'def hello(): pass',
          diagnostics: [],
        },
        terminal: { log: '/home/orin/.orin-pc/term/1.log', tail: '$ python3 main.py' },
        browser: { url: 'https://orin.dev', title: 'Orin Docs', selection: '', text: 'Docs' },
      })
    }
    if (pathname === '/v1/orin-pc/conversations' && method === 'GET') {
      return jsonResponse({ conversations })
    }
    if (pathname === '/v1/orin-pc/conversations' && method === 'POST') {
      createdCount += 1
      const id = `conv_pc_new_${createdCount}`
      conversations.unshift({ id, title: `Nova conversa ${createdCount}`, updated_at: '2026-12-10T16:10:00Z' })
      return jsonResponse({ conversation_id: id }, 201)
    }
    if (pathname === '/v1/auth/stream-ticket' && method === 'POST') {
      return jsonResponse({ ticket: 'tk_1', purpose: 'ws.orin_pc', expires_at: '2026-12-10T17:00:00Z' }, 201)
    }
    if (pathname.includes('/events')) {
      return new Response('event: heartbeat\ndata: {"cursor":"a.1"}\n\n', {
        headers: { 'Content-Type': 'text/event-stream' },
      })
    }
    if (/^\/v1\/conversations\/[^/]+$/.test(pathname) && method === 'GET') {
      const convId = pathname.split('/').pop() ?? 'conv_pc_1'
      return jsonResponse({
        conversation_id: convId,
        title: convId,
        state: 'completed',
        mode: 'chat',
        permission_mode: 'ask_permissions',
        orin_pc_linked: true,
        provider: 'openrouter',
        model_id: 'anthropic/claude-sonnet',
        messages: [],
        turns: [],
        activities: [],
        activity_cursor: 'a.1',
        workspace: { attached: false, path: null },
        context_usage: null,
      })
    }
    if (pathname === '/v1/conversations' && method === 'GET') {
      return jsonResponse({ items: [] })
    }
    if (pathname.includes('/models')) {
      return jsonResponse({ items: [] })
    }
    if (pathname.includes('/settings/effective')) {
      return jsonResponse({ effective: {} })
    }
    if (pathname.includes('/shared-pool/status')) {
      return jsonResponse({ enabled: false })
    }
    if (pathname.includes('/skills')) {
      return jsonResponse({ items: [] })
    }
    if (pathname.includes('/plugins/commands')) {
      return jsonResponse({ items: [] })
    }
    if (pathname.includes('/custom-agents')) {
      return jsonResponse({ items: [] })
    }
    if (pathname.includes('/queue')) {
      return jsonResponse({ items: [] })
    }
    if (pathname.includes('/commands/catalog')) {
      return jsonResponse({ items: [] })
    }
    if (pathname.includes('/vision-model')) {
      return jsonResponse({ provider: null, model_id: null })
    }
    return jsonResponse({})
  })

  return {
    client: new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl }),
    requests,
  }
}

function renderOrinPc(client: ApiClient, initialEntry = '/orin-pc', locale: 'pt-BR' | 'en' = 'pt-BR') {
  return render(
    <I18nProvider initialLocale={locale}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <Routes>
          <Route path="/orin-pc" element={<OrinPcPage client={client} rfbFactory={stubRfbFactory} />} />
        </Routes>
      </MemoryRouter>
    </I18nProvider>,
  )
}

describe('OrinPcPage', () => {
  it.each([
    ['not_windows', 'Disponível apenas no Windows'],
    ['server_mode', 'Indisponível em modo servidor'],
    ['wsl_missing', 'wsl --install --no-distribution'],
    ['wsl_outdated', 'wsl --update'],
    ['wsl_timeout', 'O WSL demorou para responder'],
    ['wsl_unavailable', 'WSL2 indisponível no momento'],
  ] as const)('renders unavailable guidance for %s', async (reason, expectedText) => {
    const { client } = createOrinPcMockServer({
      initialStatus: { available: false, unavailable_reason: reason, state: 'not_installed' },
    })
    renderOrinPc(client)
    expect(await screen.findByTestId(`orin-pc-unavailable-${reason}`)).toBeInTheDocument()
    expect(screen.getByText(expectedText)).toBeInTheDocument()
    if (reason === 'wsl_timeout' || reason === 'wsl_unavailable') {
      expect(screen.getByTestId('orin-pc-unavailable-retry')).toBeInTheDocument()
    }
  })

  it('validates password and triggers installation from not_installed state', async () => {
    const user = userEvent.setup()
    const { client, requests } = createOrinPcMockServer({
      initialStatus: { state: 'not_installed', provision_version: null },
    })
    renderOrinPc(client)

    expect(await screen.findByTestId('orin-pc-install-card')).toBeInTheDocument()
    expect(screen.getByText(/Debian 13 com desktop XFCE/i)).toBeInTheDocument()

    // Mismatched passwords show inline error and do not call install
    await user.type(screen.getByTestId('orin-pc-install-password'), 'senha-forte-1')
    await user.type(screen.getByTestId('orin-pc-install-confirm'), 'outra-senha-2')
    await user.click(screen.getByTestId('orin-pc-install-submit'))
    expect(await screen.findByTestId('orin-pc-install-error')).toHaveTextContent('As senhas não conferem.')
    expect(requests.some((r) => r.path === '/v1/orin-pc/install')).toBe(false)

    // Matching valid password calls POST /v1/orin-pc/install and transitions to installing
    await user.clear(screen.getByTestId('orin-pc-install-confirm'))
    await user.type(screen.getByTestId('orin-pc-install-confirm'), 'senha-forte-1')
    await user.click(screen.getByTestId('orin-pc-install-submit'))

    expect(await screen.findByTestId('orin-pc-installing')).toBeInTheDocument()
    const installReq = requests.find((r) => r.path === '/v1/orin-pc/install')
    expect(installReq?.body).toEqual({ password: 'senha-forte-1' })
  })

  it('renders installing, stopped, starting, stopping, and error states cleanly', async () => {
    // installing
    const installingServer = createOrinPcMockServer({
      initialStatus: {
        state: 'installing',
        install: { progress: 0.42, phase: 'packages', message: 'Instalando XFCE' },
      },
    })
    const view1 = renderOrinPc(installingServer.client)
    expect(await screen.findByTestId('orin-pc-installing')).toBeInTheDocument()
    expect(screen.getByText('Instalando XFCE')).toBeInTheDocument()
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '42')
    view1.unmount()

    // stopped -> clicking start calls POST /v1/orin-pc/start
    const user = userEvent.setup()
    const stoppedServer = createOrinPcMockServer({ initialStatus: { state: 'stopped' } })
    const view2 = renderOrinPc(stoppedServer.client)
    expect(await screen.findByTestId('orin-pc-stopped-state')).toBeInTheDocument()
    await user.click(screen.getByTestId('orin-pc-stopped-start-btn'))
    expect(await screen.findByTestId('orin-pc-live-stage')).toBeInTheDocument()
    expect(stoppedServer.requests.some((r) => r.method === 'POST' && r.path === '/v1/orin-pc/start')).toBe(true)
    view2.unmount()

    // starting
    const startingServer = createOrinPcMockServer({ initialStatus: { state: 'starting' } })
    const view3 = renderOrinPc(startingServer.client)
    expect(await screen.findByTestId('orin-pc-starting-state')).toBeInTheDocument()
    view3.unmount()

    // stopping
    const stoppingServer = createOrinPcMockServer({ initialStatus: { state: 'stopping' } })
    const view4 = renderOrinPc(stoppingServer.client)
    expect(await screen.findByTestId('orin-pc-stopping-state')).toBeInTheDocument()
    view4.unmount()

    // runtime error -> retry calls POST /v1/orin-pc/start
    const errorServer = createOrinPcMockServer({
      initialStatus: {
        state: 'error',
        error: { code: 'wsl_boot_failed', message: 'Falha ao iniciar distro' },
      },
    })
    const view5 = renderOrinPc(errorServer.client)
    expect(await screen.findByTestId('orin-pc-error-state')).toBeInTheDocument()
    expect(screen.getByTestId('orin-pc-error-code')).toHaveTextContent('wsl_boot_failed')
    expect(screen.getByText('Falha ao iniciar distro')).toBeInTheDocument()
    await user.click(screen.getByTestId('orin-pc-error-retry-btn'))
    expect(await screen.findByTestId('orin-pc-live-stage')).toBeInTheDocument()
    expect(errorServer.requests.some((r) => r.method === 'POST' && r.path === '/v1/orin-pc/start')).toBe(true)
    view5.unmount()

    // install recovery error -> shows install card with error above and submits POST /v1/orin-pc/install
    const installErrorServer = createOrinPcMockServer({
      initialStatus: {
        state: 'error',
        provision_version: null,
        error: { code: 'install_incomplete', message: 'Instalação interrompida antes do fim.' },
      },
    })
    const view6 = renderOrinPc(installErrorServer.client)
    expect(await screen.findByTestId('orin-pc-install-card')).toBeInTheDocument()
    expect(screen.getByTestId('orin-pc-install-recovery-error')).toHaveTextContent('install_incomplete')
    expect(screen.getByText('Instalação interrompida antes do fim.')).toBeInTheDocument()
    await user.type(screen.getByTestId('orin-pc-install-password'), 'senha-recupera-1')
    await user.type(screen.getByTestId('orin-pc-install-confirm'), 'senha-recupera-1')
    await user.click(screen.getByTestId('orin-pc-install-submit'))
    expect(await screen.findByTestId('orin-pc-installing')).toBeInTheDocument()
    expect(installErrorServer.requests.some((r) => r.method === 'POST' && r.path === '/v1/orin-pc/install')).toBe(true)
    view6.unmount()
  })

  it('operates running controls: visual context toggle, resolution, context drawer, settings modal, and conversations', async () => {
    const user = userEvent.setup()
    const { client, requests } = createOrinPcMockServer({
      initialStatus: { state: 'running', needs_reprovision: true, provision_version: 1, expected_provision_version: 2 },
      conversations: [],
    })

    renderOrinPc(client)

    // Running screen + reprovision banner + auto-created conversation when list is empty
    expect(await screen.findByTestId('orin-pc-live-stage')).toBeInTheDocument()
    expect(screen.getByTestId('orin-pc-reprovision-banner')).toBeInTheDocument()
    expect(screen.getByTestId('orin-pc-observer-badge')).toHaveTextContent('Observador')

    await waitFor(() => {
      expect(requests.some((r) => r.method === 'POST' && r.path === '/v1/orin-pc/conversations')).toBe(true)
    })

    // Toggle visual context ("O Orin vê a tela" -> "Tela pausada")
    const contextToggle = screen.getByTestId('orin-pc-context-toggle')
    expect(contextToggle).toHaveTextContent('O Orin vê a tela')
    await user.click(contextToggle)
    await waitFor(() => {
      expect(screen.getByTestId('orin-pc-context-toggle')).toHaveTextContent('Tela pausada')
    })
    expect(requests.some((r) => r.method === 'PATCH' && r.path === '/v1/orin-pc/settings' && (r.body as { context_sharing?: boolean }).context_sharing === false)).toBe(true)

    // Resolution selector
    await user.selectOptions(screen.getByTestId('orin-pc-resolution-select'), '1920x1080')
    await waitFor(() => {
      expect(requests.some((r) => r.method === 'PATCH' && r.path === '/v1/orin-pc/settings' && (r.body as { resolution?: string }).resolution === '1920x1080')).toBe(true)
    })

    // Inspect context drawer ("O que o Orin vê")
    await user.click(screen.getByTestId('orin-pc-inspect-context-btn'))
    const drawer = await screen.findByTestId('orin-pc-context-drawer')
    expect(await within(drawer).findByText(/main\.py - VS Code/)).toBeInTheDocument()
    expect(within(drawer).getByText('/home/orin/main.py:1:1')).toBeInTheDocument()

    // Create a second conversation via "Nova conversa"
    await user.click(screen.getByTestId('orin-pc-new-conversation-btn'))
    await waitFor(() => {
      const postConvs = requests.filter((r) => r.method === 'POST' && r.path === '/v1/orin-pc/conversations')
      expect(postConvs).toHaveLength(2)
    })

    // Open Settings modal -> reset password & uninstall confirmation
    await user.click(screen.getByTestId('orin-pc-settings-btn'))
    const modal = await screen.findByTestId('orin-pc-settings-modal')
    await user.type(within(modal).getByTestId('orin-pc-reset-password-input'), 'nova-senha-99')
    await user.type(within(modal).getByTestId('orin-pc-reset-password-confirm'), 'nova-senha-99')
    await user.click(within(modal).getByTestId('orin-pc-reset-password-submit'))
    expect(await within(modal).findByText('Senha do Linux atualizada.')).toBeInTheDocument()

    // Uninstall requires typing "orin-pc"
    const uninstallBtn = within(modal).getByTestId('orin-pc-uninstall-submit')
    expect(uninstallBtn).toBeDisabled()
    await user.type(within(modal).getByTestId('orin-pc-uninstall-confirm-input'), 'orin-pc')
    expect(uninstallBtn).toBeEnabled()
    await user.click(uninstallBtn)

    expect(await screen.findByTestId('orin-pc-install-card')).toBeInTheDocument()
    expect(requests.some((r) => r.method === 'POST' && r.path === '/v1/orin-pc/uninstall')).toBe(true)
  })

  it('handles 409 networking_mirrored on start with risk warning and Start anyway PATCH + start flow (M7)', async () => {
    const user = userEvent.setup()
    const { client, requests } = createOrinPcMockServer({
      initialStatus: {
        state: 'stopped',
        wsl: { version: '2.6.3.0', networking_mode: 'mirrored' },
        settings: {
          resolution: 'fit',
          context_sharing: true,
          keep_running_on_exit: true,
          allow_mirrored_networking: false,
        },
      },
      blockMirroredUntilAllowed: true,
    })

    renderOrinPc(client)
    expect(await screen.findByTestId('orin-pc-stopped-state')).toBeInTheDocument()

    // First start returns 409 networking_mirrored -> displays risk warning and "Ligar mesmo assim"
    await user.click(screen.getByTestId('orin-pc-stopped-start-btn'))
    const conflictBanner = await screen.findByTestId('orin-pc-mirrored-conflict')
    expect(conflictBanner).toHaveTextContent(/localhost|serviços locais do Windows/i)

    // Clicking "Ligar mesmo assim" PATCHes allow_mirrored_networking: true and calls start again
    await user.click(screen.getByTestId('orin-pc-mirrored-allow-btn'))
    expect(await screen.findByTestId('orin-pc-live-stage')).toBeInTheDocument()

    const patchReq = requests.find((r) => r.method === 'PATCH' && r.path === '/v1/orin-pc/settings')
    expect(patchReq?.body).toEqual({ allow_mirrored_networking: true })
    expect(patchReq?.headers.get('X-Orin-Request')).toBe('1')
    const startReqs = requests.filter((r) => r.method === 'POST' && r.path === '/v1/orin-pc/start')
    expect(startReqs).toHaveLength(2)
    expect(startReqs.every((r) => r.headers.get('X-Orin-Request') === '1')).toBe(true)
  })

  it('supports cancelling installation, uninstalling state label, recoverable timeout/cancel errors, and English error.code localization', async () => {
    const user = userEvent.setup()

    // Cancelling installation calls POST /v1/orin-pc/install/cancel and shows install card again
    const installingServer = createOrinPcMockServer({
      initialStatus: {
        state: 'installing',
        install: { progress: 0.35, phase: 'packages', message: 'Instalando pacotes' },
      },
    })
    const view1 = renderOrinPc(installingServer.client)
    expect(await screen.findByTestId('orin-pc-installing')).toBeInTheDocument()
    await user.click(screen.getByTestId('orin-pc-cancel-install-btn'))
    expect(await screen.findByTestId('orin-pc-install-card')).toBeInTheDocument()
    expect(screen.getByTestId('orin-pc-install-recovery-error')).toHaveTextContent('install_cancelled')
    const cancelReq = installingServer.requests.find((r) => r.method === 'POST' && r.path === '/v1/orin-pc/install/cancel')
    expect(cancelReq?.headers.get('X-Orin-Request')).toBe('1')
    view1.unmount()

    // uninstalling state renders its dedicated card and state pill label
    const uninstallingServer = createOrinPcMockServer({ initialStatus: { state: 'uninstalling' } })
    const view2 = renderOrinPc(uninstallingServer.client)
    expect(await screen.findByTestId('orin-pc-uninstalling-state')).toBeInTheDocument()
    expect(screen.getByTestId('orin-pc-state-pill')).toHaveTextContent('Desinstalando')
    view2.unmount()

    // install_timeout is recoverable and translates known error.code to English instead of showing raw pt-BR backend text
    const timeoutServer = createOrinPcMockServer({
      initialStatus: {
        state: 'error',
        provision_version: null,
        error: {
          code: 'install_timeout',
          message: 'Mensagem crua em portugues do backend que nao deve aparecer em ingles.',
        },
      },
    })
    const view3 = renderOrinPc(timeoutServer.client, '/orin-pc', 'en')
    expect(await screen.findByTestId('orin-pc-install-card')).toBeInTheDocument()
    const errorBanner = screen.getByTestId('orin-pc-install-recovery-error')
    expect(errorBanner).toHaveTextContent('Installation timed out. You can start the installation again.')
    expect(errorBanner).not.toHaveTextContent('Mensagem crua em portugues')
    view3.unmount()
  })

  it('handles 409 distro_unrecognized on install with typed confirmation and remove_unrecognized payload (N5)', async () => {
    const user = userEvent.setup()
    const { client, requests } = createOrinPcMockServer({
      initialStatus: { state: 'not_installed', provision_version: null },
      installConflictCode: 'distro_unrecognized',
    })
    renderOrinPc(client)

    expect(await screen.findByTestId('orin-pc-install-card')).toBeInTheDocument()
    await user.type(screen.getByTestId('orin-pc-install-password'), 'senha-forte-1')
    await user.type(screen.getByTestId('orin-pc-install-confirm'), 'senha-forte-1')
    await user.click(screen.getByTestId('orin-pc-install-submit'))

    const unrecognizedBox = await screen.findByTestId('orin-pc-unrecognized-distro')
    expect(unrecognizedBox).toHaveTextContent(/distro "orin-pc" no WSL que o Orin não reconhece/i)

    const removeBtn = within(unrecognizedBox).getByTestId('orin-pc-unrecognized-remove-btn')
    expect(removeBtn).toHaveTextContent('Remover distro não reconhecida')
    expect(removeBtn).toBeDisabled()

    await user.type(within(unrecognizedBox).getByTestId('orin-pc-unrecognized-confirm-input'), 'orin-pc')
    expect(removeBtn).toBeEnabled()
    await user.click(removeBtn)

    await waitFor(() => {
      expect(screen.queryByTestId('orin-pc-unrecognized-distro')).not.toBeInTheDocument()
    })

    const uninstallReq = requests.find((r) => r.method === 'POST' && r.path === '/v1/orin-pc/uninstall')
    expect(uninstallReq?.body).toEqual({ confirm: 'orin-pc', remove_unrecognized: true })
    expect(uninstallReq?.headers.get('X-Orin-Request')).toBe('1')
  })

  it('handles 409 distro_unrecognized on uninstall in Settings modal and shows only message for distro_not_owned (N5)', async () => {
    const user = userEvent.setup()

    // 1) 409 distro_unrecognized in uninstall modal -> requires typing orin-pc and calls uninstall with remove_unrecognized: true
    const unrecognizedServer = createOrinPcMockServer({
      initialStatus: { state: 'running' },
      uninstallConflictCode: 'distro_unrecognized',
    })
    const view1 = renderOrinPc(unrecognizedServer.client)
    expect(await screen.findByTestId('orin-pc-live-stage')).toBeInTheDocument()

    await user.click(screen.getByTestId('orin-pc-settings-btn'))
    const modal = await screen.findByTestId('orin-pc-settings-modal')
    await user.type(within(modal).getByTestId('orin-pc-uninstall-confirm-input'), 'orin-pc')
    await user.click(within(modal).getByTestId('orin-pc-uninstall-submit'))

    const modalUnrecognized = await within(modal).findByTestId('orin-pc-modal-unrecognized-distro')
    expect(modalUnrecognized).toHaveTextContent(/distro "orin-pc" no WSL que o Orin não reconhece/i)

    const modalRemoveBtn = within(modalUnrecognized).getByTestId('orin-pc-modal-unrecognized-remove-btn')
    expect(modalRemoveBtn).toBeDisabled()
    await user.type(
      within(modalUnrecognized).getByTestId('orin-pc-modal-unrecognized-confirm-input'),
      'orin-pc',
    )
    expect(modalRemoveBtn).toBeEnabled()
    await user.click(modalRemoveBtn)

    expect(await screen.findByTestId('orin-pc-install-card')).toBeInTheDocument()
    const uninstallReqs = unrecognizedServer.requests.filter(
      (r) => r.method === 'POST' && r.path === '/v1/orin-pc/uninstall',
    )
    expect(uninstallReqs).toHaveLength(2)
    expect(uninstallReqs[0].body).toEqual({ confirm: 'orin-pc' })
    expect(uninstallReqs[1].body).toEqual({ confirm: 'orin-pc', remove_unrecognized: true })
    expect(uninstallReqs[1].headers.get('X-Orin-Request')).toBe('1')
    view1.unmount()

    // 2) 409 distro_not_owned in install -> translated message only, no unrecognized removal action
    const notOwnedInstall = createOrinPcMockServer({
      initialStatus: { state: 'not_installed', provision_version: null },
      installConflictCode: 'distro_not_owned',
    })
    const view2 = renderOrinPc(notOwnedInstall.client)
    expect(await screen.findByTestId('orin-pc-install-card')).toBeInTheDocument()
    await user.type(screen.getByTestId('orin-pc-install-password'), 'senha-forte-1')
    await user.type(screen.getByTestId('orin-pc-install-confirm'), 'senha-forte-1')
    await user.click(screen.getByTestId('orin-pc-install-submit'))

    expect(await screen.findByTestId('orin-pc-install-error')).toHaveTextContent(
      'A distribuição WSL existente não pertence a esta instalação do Orin.',
    )
    expect(screen.queryByTestId('orin-pc-unrecognized-distro')).not.toBeInTheDocument()
    view2.unmount()

    // 3) 409 distro_not_owned in uninstall modal -> translated message only, no unrecognized removal action
    const notOwnedUninstall = createOrinPcMockServer({
      initialStatus: { state: 'running' },
      uninstallConflictCode: 'distro_not_owned',
    })
    const view3 = renderOrinPc(notOwnedUninstall.client)
    expect(await screen.findByTestId('orin-pc-live-stage')).toBeInTheDocument()
    await user.click(screen.getByTestId('orin-pc-settings-btn'))
    const modal3 = await screen.findByTestId('orin-pc-settings-modal')
    await user.type(within(modal3).getByTestId('orin-pc-uninstall-confirm-input'), 'orin-pc')
    await user.click(within(modal3).getByTestId('orin-pc-uninstall-submit'))

    expect(
      await within(modal3).findByText('A distribuição WSL existente não pertence a esta instalação do Orin.'),
    ).toBeInTheDocument()
    expect(within(modal3).queryByTestId('orin-pc-modal-unrecognized-distro')).not.toBeInTheDocument()
    view3.unmount()
  })

  it('handles 409 install_cancelling with translated message without breaking the install card (N4)', async () => {
    const user = userEvent.setup()
    const { client } = createOrinPcMockServer({
      initialStatus: { state: 'not_installed', provision_version: null },
      installConflictCode: 'install_cancelling',
    })
    renderOrinPc(client)

    expect(await screen.findByTestId('orin-pc-install-card')).toBeInTheDocument()
    await user.type(screen.getByTestId('orin-pc-install-password'), 'senha-forte-1')
    await user.type(screen.getByTestId('orin-pc-install-confirm'), 'senha-forte-1')
    await user.click(screen.getByTestId('orin-pc-install-submit'))

    expect(await screen.findByTestId('orin-pc-install-error')).toHaveTextContent(
      'A instalação anterior ainda está sendo encerrada, tente em instantes.',
    )
    expect(screen.getByTestId('orin-pc-install-card')).toBeInTheDocument()
    expect(screen.getByTestId('orin-pc-install-submit')).toBeEnabled()
  })

  it('displays needs_restart banner with Restart PC action and translates all r2 error codes in pt-BR and en (B6)', async () => {
    const user = userEvent.setup()
    const { client, requests } = createOrinPcMockServer({
      initialStatus: { state: 'running', needs_restart: true },
    })
    renderOrinPc(client)

    const restartBanner = await screen.findByTestId('orin-pc-needs-restart-banner')
    const restartBtn = within(restartBanner).getByTestId('orin-pc-needs-restart-btn')
    expect(restartBtn).toHaveTextContent('Reiniciar o PC')

    await user.click(restartBtn)
    await waitFor(() => {
      expect(screen.queryByTestId('orin-pc-needs-restart-banner')).not.toBeInTheDocument()
    })

    const restartReq = requests.find((r) => r.method === 'POST' && r.path === '/v1/orin-pc/restart')
    expect(restartReq).toBeDefined()
    expect(restartReq?.headers.get('X-Orin-Request')).toBe('1')

    const r2Codes = [
      'wsl_timeout',
      'wsl_unavailable',
      'wsl_exec_failed',
      'owner_marker_failed',
      'provision_version_failed',
      'x11_dir_failed',
      'wsl_conf_restore_failed',
      'install_cancelling',
      'distro_unrecognized',
      'distro_not_owned',
    ] as const
    const tPt: TranslateFn = (key, params) => translate('pt-BR', key, params)
    const tEn: TranslateFn = (key, params) => translate('en', key, params)
    for (const code of r2Codes) {
      const ptMsg = translateOrinPcErrorCode(code, tPt)
      const enMsg = translateOrinPcErrorCode(code, tEn)
      expect(ptMsg, `pt-BR missing for ${code}`).toBeTruthy()
      expect(enMsg, `en missing for ${code}`).toBeTruthy()
      expect(ptMsg).not.toBe(`orinPc.errors.${code}`)
      expect(enMsg).not.toBe(`orinPc.errors.${code}`)
    }
  })
})

describe('Orin PC standalone route and navigation integration', () => {
  it('registers /orin-pc/screen outside WorkspaceShell and renders only the screen', async () => {
    const standaloneRoute = routes.find((r) => r.path === '/orin-pc/screen')
    expect(standaloneRoute).toBeDefined()

    const { client } = createOrinPcMockServer({ initialStatus: { state: 'running' } })
    render(
      <I18nProvider initialLocale="pt-BR">
        <MemoryRouter initialEntries={['/orin-pc/screen']}>
          <Routes>
            <Route path="/orin-pc/screen" element={<OrinPcScreenPage client={client} rfbFactory={stubRfbFactory} />} />
          </Routes>
        </MemoryRouter>
      </I18nProvider>,
    )

    expect(await screen.findByTestId('orin-pc-standalone-page')).toBeInTheDocument()
    expect(screen.getByTestId('orin-pc-screen')).toBeInTheDocument()
    expect(screen.queryByTestId('workspace-shell')).not.toBeInTheDocument()
    expect(screen.queryByTestId('orin-pc-chat-pane')).not.toBeInTheDocument()
  })

  it('shows active Orin PC nav link and routes orin_pc_linked sidebar chats to /orin-pc?conversation=<id>', async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : (input as Request).url
      if (url.includes('/v1/conversations')) {
        return jsonResponse({
          items: [
            {
              conversation_id: 'conv_linked_1',
              title: 'Terminal no PC',
              state: 'completed',
              mode: 'chat',
              permission_mode: 'ask_permissions',
              updated_at: '2026-12-10T16:00:00Z',
              orin_pc_linked: true,
            },
            {
              conversation_id: 'conv_regular_2',
              title: 'Chat comum',
              state: 'completed',
              mode: 'chat',
              permission_mode: 'ask_permissions',
              updated_at: '2026-12-10T15:00:00Z',
              orin_pc_linked: false,
            },
          ],
        })
      }
      if (url.includes('/v1/projects/sidebar')) {
        return jsonResponse({ items: [] })
      }
      return jsonResponse({ items: [] })
    })

    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl })

    render(
      <I18nProvider initialLocale="pt-BR">
        <MemoryRouter initialEntries={['/orin-pc']}>
          <WorkspaceNavigation client={client} />
        </MemoryRouter>
      </I18nProvider>,
    )

    const orinPcLink = await screen.findByTestId('sidebar-orin-pc-link')
    expect(orinPcLink).toHaveAttribute('href', '/orin-pc')
    expect(orinPcLink).toHaveAttribute('aria-current', 'page')
    expect(orinPcLink).toHaveClass('is-active')

    const linkedChatLink = await screen.findByRole('link', { name: /Terminal no PC/i })
    expect(linkedChatLink).toHaveAttribute('href', '/orin-pc?conversation=conv_linked_1')

    const regularChatLink = screen.getByRole('link', { name: /Chat comum/i })
    expect(regularChatLink).toHaveAttribute('href', '/chats/conv_regular_2')
  })
})
