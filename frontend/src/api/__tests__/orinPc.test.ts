import { describe, expect, it, vi } from 'vitest'
import { createStreamTicket, parseStreamTicket } from '../auth'
import { ApiClient } from '../client'
import {
  ORIN_PC_UNAVAILABLE_REASONS,
  cancelOrinPcInstall,
  createOrinPcConversation,
  getOrinPcContext,
  getOrinPcStatus,
  installOrinPc,
  listOrinPcConversations,
  orinPcScreenUrl,
  parseOrinPcContext,
  parseOrinPcConversationList,
  parseOrinPcCreateConversation,
  parseOrinPcStatus,
  restartOrinPc,
  setOrinPcPassword,
  startOrinPc,
  stopOrinPc,
  uninstallOrinPc,
  updateOrinPcSettings,
} from '../orinPc'

function jsonResponse(body: unknown, status = 200): Response {
  if (status === 204) return new Response(null, { status: 204 })
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const SAMPLE_STATUS = {
  available: true,
  unavailable_reason: null,
  state: 'running',
  install: null,
  error: null,
  provision_version: 1,
  expected_provision_version: 1,
  needs_reprovision: false,
  settings: {
    resolution: '1600x900',
    context_sharing: true,
    keep_running_on_exit: false,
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
}

describe('api/orinPc parsers and requests', () => {
  it('parses valid OrinPcStatus payloads and rejects malformed ones', () => {
    const parsed = parseOrinPcStatus(SAMPLE_STATUS)
    expect(parsed.available).toBe(true)
    expect(parsed.state).toBe('running')
    expect(parsed.needs_restart).toBe(false)
    expect(parsed.settings).toEqual({
      resolution: '1600x900',
      context_sharing: true,
      keep_running_on_exit: false,
      allow_mirrored_networking: false,
    })

    const withNeedsRestart = parseOrinPcStatus({
      ...SAMPLE_STATUS,
      needs_restart: true,
    })
    expect(withNeedsRestart.needs_restart).toBe(true)
    expect(parseOrinPcStatus({ ...SAMPLE_STATUS, needs_restart: 'yes' }).needs_restart).toBe(false)

    const withMirroredAllowed = parseOrinPcStatus({
      ...SAMPLE_STATUS,
      state: 'uninstalling',
      settings: {
        ...SAMPLE_STATUS.settings,
        allow_mirrored_networking: true,
      },
    })
    expect(withMirroredAllowed.state).toBe('uninstalling')
    expect(withMirroredAllowed.settings.allow_mirrored_networking).toBe(true)
    expect(parsed.session?.geometry).toBe('1600x900')
    expect(parsed.wsl?.version).toBe('2.6.3.0')

    const installing = parseOrinPcStatus({
      ...SAMPLE_STATUS,
      state: 'installing',
      install: { progress: 1.5, phase: 'packages', message: 'Instalando pacotes' },
    })
    expect(installing.install).toEqual({
      progress: 1,
      phase: 'packages',
      message: 'Instalando pacotes',
    })

    for (const reason of ORIN_PC_UNAVAILABLE_REASONS) {
      const unavailable = parseOrinPcStatus({
        ...SAMPLE_STATUS,
        available: false,
        unavailable_reason: reason,
        state: 'not_installed',
      })
      expect(unavailable.available).toBe(false)
      expect(unavailable.unavailable_reason).toBe(reason)
    }

    // Unknown or non-string unavailable_reason falls back to wsl_unavailable instead of throwing (N2)
    expect(
      parseOrinPcStatus({ ...SAMPLE_STATUS, available: false, unavailable_reason: 'macos' }).unavailable_reason,
    ).toBe('wsl_unavailable')
    expect(
      parseOrinPcStatus({ ...SAMPLE_STATUS, available: false, unavailable_reason: '' }).unavailable_reason,
    ).toBe('wsl_unavailable')
    expect(
      parseOrinPcStatus({ ...SAMPLE_STATUS, available: false, unavailable_reason: 42 }).unavailable_reason,
    ).toBe('wsl_unavailable')

    expect(() => parseOrinPcStatus(null)).toThrow()
    expect(() => parseOrinPcStatus({ ...SAMPLE_STATUS, available: 'yes' })).toThrow()
    expect(() => parseOrinPcStatus({ ...SAMPLE_STATUS, state: 'booting' })).toThrow()
  })

  it('parses OrinPcContextSnapshot safely with optional sections', () => {
    const snapshot = parseOrinPcContext({
      captured_at: '2026-12-10T16:00:00Z',
      screen: { width: 1600, height: 900 },
      active_window: { id: '0x1', title: 'app.py - VS Code', app: 'code', pid: 42, active: true },
      windows: [{ id: '0x1', title: 'app.py - VS Code', app: 'code', active: true }],
      cursor: { x: 100, y: 200 },
      selection: 'const x = 1',
      editor: {
        file: '/home/orin/app.py',
        language: 'python',
        dirty: true,
        cursor: { line: 4, column: 9 },
        selection: '',
        visible_text: 'print(1)',
        diagnostics: [{ severity: 'error', line: 4, message: 'NameError', source: 'Pylance' }],
      },
      terminal: { log: '/home/orin/.orin-pc/term/1.log', tail: '$ pytest\n1 passed' },
      browser: { url: 'https://example.com', title: 'Example', selection: '', text: 'Hello' },
    })

    expect(snapshot.active_window?.title).toBe('app.py - VS Code')
    expect(snapshot.editor?.file).toBe('/home/orin/app.py')
    expect(snapshot.editor?.diagnostics).toHaveLength(1)
    expect(snapshot.terminal?.tail).toContain('pytest')
    expect(snapshot.browser?.url).toBe('https://example.com')

    const sparse = parseOrinPcContext({})
    expect(sparse.active_window).toBeNull()
    expect(sparse.editor).toBeNull()
    expect(sparse.terminal).toBeNull()
    expect(sparse.browser).toBeNull()
    expect(() => parseOrinPcContext('invalid')).toThrow()
  })

  it('parses conversation list/create payloads and builds WebSocket screen URLs', () => {
    const list = parseOrinPcConversationList({
      conversations: [
        { id: 'c1', title: 'Sessão 1', updated_at: '2026-12-10T16:00:00Z' },
        { conversation_id: 'c2', title: 'Sessão 2', updated_at: null },
      ],
    })
    expect(list).toHaveLength(2)
    expect(list[0].id).toBe('c1')
    expect(list[1].id).toBe('c2')

    expect(parseOrinPcCreateConversation({ conversation_id: 'c3' })).toEqual({ conversation_id: 'c3' })
    expect(() => parseOrinPcCreateConversation({})).toThrow()
    expect(() => parseOrinPcConversationList({})).toThrow()

    expect(orinPcScreenUrl('abc+123', { protocol: 'http:', host: '127.0.0.1:4173' }))
      .toBe('ws://127.0.0.1:4173/v1/orin-pc/screen?ticket=abc%2B123')
    expect(orinPcScreenUrl('tok', { protocol: 'https:', host: 'orin.local' }))
      .toBe('wss://orin.local/v1/orin-pc/screen?ticket=tok')
  })

  it('supports ws.orin_pc stream ticket purpose and calls all Orin PC HTTP endpoints', async () => {
    const parsedTicket = parseStreamTicket({
      ticket: 'st_1',
      purpose: 'ws.orin_pc',
      expires_at: '2026-12-10T17:00:00Z',
    })
    expect(parsedTicket.purpose).toBe('ws.orin_pc')

    const calls: Array<{ url: string; method: string; body: unknown; headers: Headers }> = []
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : (input as Request).url
      const method = (init?.method ?? 'GET').toUpperCase()
      const body = init?.body ? JSON.parse(String(init.body)) : undefined
      const headers = new Headers(init?.headers)
      calls.push({ url, method, body, headers })

      if (url.endsWith('/v1/auth/stream-ticket')) {
        return jsonResponse({ ticket: 'tk_99', purpose: 'ws.orin_pc', expires_at: '2026-12-10T17:00:00Z' }, 201)
      }
      if (url.endsWith('/v1/orin-pc/install')) return jsonResponse({ ...SAMPLE_STATUS, state: 'installing' }, 202)
      if (url.endsWith('/v1/orin-pc/install/cancel')) {
        return jsonResponse({
          ...SAMPLE_STATUS,
          state: 'error',
          error: { code: 'install_cancelled', message: 'Cancelada' },
        }, 200)
      }
      if (url.endsWith('/v1/orin-pc/password')) return jsonResponse(null, 204)
      if (url.endsWith('/v1/orin-pc/context')) return jsonResponse({ selection: 'ok' }, 200)
      if (url.endsWith('/v1/orin-pc/conversations') && method === 'POST') {
        return jsonResponse({ conversation_id: 'conv_pc_1' }, 201)
      }
      if (url.endsWith('/v1/orin-pc/conversations') && method === 'GET') {
        return jsonResponse({ conversations: [{ id: 'conv_pc_1', title: 'PC', updated_at: null }] }, 200)
      }
      return jsonResponse(SAMPLE_STATUS, 200)
    })

    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl })

    await createStreamTicket(client, 'ws.orin_pc')
    await getOrinPcStatus(client)
    await installOrinPc(client, 'senha-segura-123')
    await cancelOrinPcInstall(client)
    await startOrinPc(client)
    await stopOrinPc(client)
    await restartOrinPc(client)
    await updateOrinPcSettings(client, {
      resolution: '1920x1080',
      context_sharing: false,
      allow_mirrored_networking: true,
    })
    await setOrinPcPassword(client, 'nova-senha-123')
    await uninstallOrinPc(client, 'orin-pc')
    await uninstallOrinPc(client, 'orin-pc', { removeUnrecognized: true })
    await getOrinPcContext(client)
    await createOrinPcConversation(client, { title: 'Debug' })
    await listOrinPcConversations(client)

    expect(calls.map((c) => `${c.method} ${new URL(c.url).pathname}`)).toEqual([
      'POST /v1/auth/stream-ticket',
      'GET /v1/orin-pc',
      'POST /v1/orin-pc/install',
      'POST /v1/orin-pc/install/cancel',
      'POST /v1/orin-pc/start',
      'POST /v1/orin-pc/stop',
      'POST /v1/orin-pc/restart',
      'PATCH /v1/orin-pc/settings',
      'POST /v1/orin-pc/password',
      'POST /v1/orin-pc/uninstall',
      'POST /v1/orin-pc/uninstall',
      'GET /v1/orin-pc/context',
      'POST /v1/orin-pc/conversations',
      'GET /v1/orin-pc/conversations',
    ])
    expect(calls[7].body).toEqual({
      resolution: '1920x1080',
      context_sharing: false,
      allow_mirrored_networking: true,
    })
    expect(calls[9].body).toEqual({ confirm: 'orin-pc' })
    expect(calls[10].body).toEqual({ confirm: 'orin-pc', remove_unrecognized: true })

    // Every POST/PATCH on /v1/orin-pc/* must include X-Orin-Request: 1 (M9)
    const orinPcMutations = calls.filter((c) => {
      const pathname = new URL(c.url).pathname
      return pathname.startsWith('/v1/orin-pc') && (c.method === 'POST' || c.method === 'PATCH')
    })
    expect(orinPcMutations).toHaveLength(10)
    for (const call of orinPcMutations) {
      expect(call.headers.get('X-Orin-Request')).toBe('1')
    }
  })
})
