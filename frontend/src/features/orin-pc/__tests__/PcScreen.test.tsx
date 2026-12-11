import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { CodePermissionDock, type DockToolPermissionRequest } from '../../conversations/CodePermissionDock'
import { KeybindingsProvider, useKeybindingHandlers } from '../../keybindings/engine'
import {
  PcScreen,
  type PcScreenRfbFactory,
  type PcScreenRfbFactoryHelpers,
  type PcScreenRfbLike,
} from '../PcScreen'

class FakeRfb extends EventTarget implements PcScreenRfbLike {
  scaleViewport = false
  resizeSession = false
  focusOnClick = false
  disconnected = 0
  focused = 0
  readonly url: string
  readonly helpers: PcScreenRfbFactoryHelpers

  constructor(url: string, helpers: PcScreenRfbFactoryHelpers) {
    super()
    this.url = url
    this.helpers = helpers
  }

  disconnect() {
    this.disconnected += 1
  }

  focus() {
    this.focused += 1
  }

  emitConnect() {
    this.dispatchEvent(new CustomEvent('connect', { detail: {} }))
  }

  emitDisconnect(opts: { clean?: boolean; code?: number } = {}) {
    if (typeof opts.code === 'number') {
      this.helpers.onCloseCode(opts.code)
    }
    this.dispatchEvent(new CustomEvent('disconnect', { detail: { clean: opts.clean ?? false } }))
  }

  emitClipboard(text: string) {
    this.dispatchEvent(new CustomEvent('clipboard', { detail: { text } }))
  }
}

function createTicketClient(statusResponse?: Record<string, unknown>) {
  let ticketCounter = 0
  const ticketCalls: Array<{ purpose: string }> = []
  let statusCalls = 0
  const defaultStatus = {
    available: true,
    unavailable_reason: null,
    state: 'running',
    install: null,
    error: null,
    provision_version: 1,
    expected_provision_version: 1,
    needs_reprovision: false,
    settings: {
      resolution: 'fit',
      context_sharing: true,
      keep_running_on_exit: true,
      allow_mirrored_networking: false,
    },
    session: { geometry: '1600x900', started_at: '2026-12-10T16:00:00Z' },
    wsl: { version: '2.6.3.0', networking_mode: 'nat' },
    viewers: 1,
    ...(statusResponse ?? {}),
  }
  const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
    const url = typeof input === 'string' ? input : (input as Request).url
    if (url.includes('/v1/auth/stream-ticket')) {
      const body = JSON.parse(String(init?.body ?? '{}')) as { purpose: string }
      ticketCalls.push(body)
      ticketCounter += 1
      return new Response(
        JSON.stringify({
          ticket: `ticket_${ticketCounter}`,
          purpose: 'ws.orin_pc',
          expires_at: '2026-12-10T17:00:00Z',
        }),
        { status: 201, headers: { 'Content-Type': 'application/json' } },
      )
    }
    if (url.endsWith('/v1/orin-pc')) {
      statusCalls += 1
      return new Response(JSON.stringify(defaultStatus), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    }
    return new Response(JSON.stringify({}), { status: 200 })
  })
  return {
    client: new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl }),
    ticketCalls,
    getStatusCalls: () => statusCalls,
  }
}

async function flushMicrotasks() {
  await act(async () => {
    await Promise.resolve()
    await Promise.resolve()
    await Promise.resolve()
  })
}

describe('PcScreen', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('requests a fresh single-use ticket on every attempt, reconnects with backoff, and updates resizeSession', async () => {
    const { client, ticketCalls } = createTicketClient()
    const created: FakeRfb[] = []
    const rfbFactory: PcScreenRfbFactory = (_target, url, helpers) => {
      const inst = new FakeRfb(url, helpers)
      created.push(inst)
      return inst
    }

    const { rerender, unmount } = render(
      <PcScreen client={client} resolution="fit" rfbFactory={rfbFactory} />,
    )

    await flushMicrotasks()
    expect(ticketCalls).toEqual([{ purpose: 'ws.orin_pc' }])
    expect(created).toHaveLength(1)
    expect(created[0].url).toContain('/v1/orin-pc/screen?ticket=ticket_1')
    expect(created[0].scaleViewport).toBe(true)
    expect(created[0].resizeSession).toBe(true)
    expect(created[0].focusOnClick).toBe(true)

    // Connect succeeds
    act(() => {
      created[0].emitConnect()
    })
    expect(screen.getByTestId('orin-pc-screen')).toHaveAttribute('data-connection-state', 'connected')

    // Resolution changes from fit to fixed preset -> resizeSession flips to false without tearing down
    rerender(<PcScreen client={client} resolution="1920x1080" rfbFactory={rfbFactory} />)
    expect(created[0].resizeSession).toBe(false)

    // Server clipboard event is ignored (never touches host clipboard)
    const writeTextSpy = vi.fn()
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: writeTextSpy },
    })
    act(() => {
      created[0].emitClipboard('secret-from-linux')
    })
    expect(writeTextSpy).not.toHaveBeenCalled()

    // Unexpected disconnect -> reconnecting with 500 ms backoff and a BRAND-NEW ticket
    act(() => {
      created[0].emitDisconnect({ clean: false })
    })
    expect(screen.getByTestId('orin-pc-screen')).toHaveAttribute('data-connection-state', 'reconnecting')
    expect(created).toHaveLength(1)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(500)
    })
    await flushMicrotasks()
    expect(created).toHaveLength(2)
    expect(created[1].url).toContain('/v1/orin-pc/screen?ticket=ticket_2')
    expect(ticketCalls).toHaveLength(2)

    // Second unexpected disconnect -> backoff doubles to 1000 ms
    act(() => {
      created[1].emitDisconnect({ clean: false })
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500)
    })
    expect(created).toHaveLength(2)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500)
    })
    await flushMicrotasks()
    expect(created).toHaveLength(3)
    expect(created[2].url).toContain('/v1/orin-pc/screen?ticket=ticket_3')

    // Unmount disconnects active RFB
    unmount()
    expect(created[2].disconnected).toBeGreaterThanOrEqual(1)
  })

  it.each([
    [4409, 'pc_stopped'],
    [4401, 'unauthorized'],
    [4403, 'unauthorized'],
    [4429, 'too_many_viewers'],
    [4404, 'not_installed'],
  ] as const)('maps WebSocket close code %i to terminal state %s without auto-reconnecting', async (code, expectedState) => {
    const { client, ticketCalls } = createTicketClient()
    const created: FakeRfb[] = []
    const rfbFactory: PcScreenRfbFactory = (_target, url, helpers) => {
      const inst = new FakeRfb(url, helpers)
      created.push(inst)
      return inst
    }

    render(<PcScreen client={client} rfbFactory={rfbFactory} />)
    await flushMicrotasks()
    expect(created).toHaveLength(1)

    act(() => {
      created[0].emitDisconnect({ code })
    })
    expect(screen.getByTestId('orin-pc-screen')).toHaveAttribute('data-connection-state', expectedState)

    // No automatic reconnect loop for terminal close codes
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000)
    })
    expect(ticketCalls).toHaveLength(1)
    expect(screen.getByTestId('orin-pc-screen-retry')).toBeInTheDocument()
  })

  it('suppresses Orin global keybindings while focused and restores them after blur', async () => {
    const { client } = createTicketClient()
    const rfbFactory: PcScreenRfbFactory = (_target, url, helpers) => new FakeRfb(url, helpers)
    const onGlobalShortcut = vi.fn()

    function GlobalHarness() {
      useKeybindingHandlers('Global', { 'app:toggleTranscript': onGlobalShortcut })
      return (
        <div>
          <button type="button" data-testid="outside-btn">Outside</button>
          <PcScreen client={client} rfbFactory={rfbFactory} />
        </div>
      )
    }

    render(
      <KeybindingsProvider environment="browser">
        <GlobalHarness />
      </KeybindingsProvider>,
    )
    await flushMicrotasks()

    const screenEl = screen.getByTestId('orin-pc-screen')
    const outsideBtn = screen.getByTestId('outside-btn')

    // Focus PC screen -> Ctrl+O must NOT trigger Orin's global keybinding
    screenEl.focus()
    fireEvent.keyDown(screenEl, { key: 'o', ctrlKey: true, bubbles: true })
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'o', ctrlKey: true, bubbles: true }))
    expect(onGlobalShortcut).not.toHaveBeenCalled()

    // Move focus outside -> Ctrl+O works again
    outsideBtn.focus()
    fireEvent.keyDown(outsideBtn, { key: 'o', ctrlKey: true, bubbles: true })
    expect(onGlobalShortcut).toHaveBeenCalledTimes(1)
  })

  it('prevents CodePermissionDock capture shortcuts (1/Enter/Esc) from firing while focus is inside PcScreen, and restores them outside (A2)', async () => {
    const { client } = createTicketClient()
    const rfbFactory: PcScreenRfbFactory = (_target, url, helpers) => new FakeRfb(url, helpers)
    const onResolve = vi.fn()
    const pendingRequest: DockToolPermissionRequest = {
      requestId: 'perm_pc_1',
      toolName: 'bash',
      command: 'curl https://example.com',
      reason: 'Executar comando de rede',
    }

    render(
      <div>
        <button type="button" data-testid="outside-focus-target">Fora do PC</button>
        <PcScreen client={client} rfbFactory={rfbFactory} />
        <CodePermissionDock requests={[pendingRequest]} onResolve={onResolve} />
      </div>,
    )
    await flushMicrotasks()

    const screenEl = screen.getByTestId('orin-pc-screen')
    const outsideBtn = screen.getByTestId('outside-focus-target')

    // Focus inside PC screen -> typing 1, 2, 3, Enter, Escape, n must NOT decide the permission
    screenEl.focus()
    for (const key of ['1', '2', '3', 'Enter', 'Escape', 'n']) {
      fireEvent.keyDown(screenEl, { key, bubbles: true })
      window.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }))
    }
    expect(onResolve).not.toHaveBeenCalled()

    // Focus outside PC screen -> 1 / Enter / Escape continue deciding the permission normally
    outsideBtn.focus()
    fireEvent.keyDown(outsideBtn, { key: '1', bubbles: true })
    expect(onResolve).toHaveBeenCalledTimes(1)
    expect(onResolve).toHaveBeenLastCalledWith('perm_pc_1', { behavior: 'allow', scope: 'once' })

    fireEvent.keyDown(outsideBtn, { key: 'Enter', bubbles: true })
    expect(onResolve).toHaveBeenCalledTimes(2)
    expect(onResolve).toHaveBeenLastCalledWith('perm_pc_1', { behavior: 'allow', scope: 'once' })

    fireEvent.keyDown(outsideBtn, { key: 'Escape', bubbles: true })
    expect(onResolve).toHaveBeenCalledTimes(3)
    expect(onResolve).toHaveBeenLastCalledWith('perm_pc_1', { behavior: 'deny', scope: 'once' })
  })

  it.each([
    [{ state: 'stopped' }, 'pc_stopped'],
    [{ state: 'not_installed' }, 'not_installed'],
    [{ state: 'running', viewers: 4 }, 'too_many_viewers'],
  ] as const)('probes GET /v1/orin-pc on pre-connect 1006 close and maps status %o to %s (A1)', async (statusOverride, expectedState) => {
    const { client, ticketCalls, getStatusCalls } = createTicketClient(statusOverride)
    const created: FakeRfb[] = []
    const rfbFactory: PcScreenRfbFactory = (_target, url, helpers) => {
      const inst = new FakeRfb(url, helpers)
      created.push(inst)
      return inst
    }

    render(<PcScreen client={client} rfbFactory={rfbFactory} />)
    await flushMicrotasks()
    expect(created).toHaveLength(1)

    act(() => {
      created[0].emitDisconnect({ code: 1006 })
    })
    await flushMicrotasks()

    expect(getStatusCalls()).toBe(1)
    expect(screen.getByTestId('orin-pc-screen')).toHaveAttribute('data-connection-state', expectedState)
    expect(screen.getByTestId('orin-pc-screen-retry')).toBeInTheDocument()

    // Stops auto-reconnecting once mapped to a terminal state
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15000)
    })
    expect(ticketCalls).toHaveLength(1)
  })

  it('stops auto-reconnecting after 3 consecutive pre-connect 1006 failures when status is running and shows retry (A1)', async () => {
    const { client, ticketCalls, getStatusCalls } = createTicketClient({ state: 'running', viewers: 1 })
    const created: FakeRfb[] = []
    const rfbFactory: PcScreenRfbFactory = (_target, url, helpers) => {
      const inst = new FakeRfb(url, helpers)
      created.push(inst)
      return inst
    }

    render(<PcScreen client={client} rfbFactory={rfbFactory} />)
    await flushMicrotasks()
    expect(created).toHaveLength(1)

    // Failure 1 -> probes status (running), schedules reconnect (500ms)
    act(() => {
      created[0].emitDisconnect({ code: 1006 })
    })
    await flushMicrotasks()
    expect(getStatusCalls()).toBe(1)
    expect(screen.getByTestId('orin-pc-screen')).toHaveAttribute('data-connection-state', 'reconnecting')

    await act(async () => {
      await vi.advanceTimersByTimeAsync(500)
    })
    await flushMicrotasks()
    expect(created).toHaveLength(2)

    // Failure 2 -> probes status (running), schedules reconnect (1000ms)
    act(() => {
      created[1].emitDisconnect({ code: 1006 })
    })
    await flushMicrotasks()
    expect(getStatusCalls()).toBe(2)
    expect(screen.getByTestId('orin-pc-screen')).toHaveAttribute('data-connection-state', 'reconnecting')

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })
    await flushMicrotasks()
    expect(created).toHaveLength(3)

    // Failure 3 -> stops auto-reconnecting and transitions to unauthorized with manual retry button
    act(() => {
      created[2].emitDisconnect({ code: 1006 })
    })
    await flushMicrotasks()
    expect(getStatusCalls()).toBe(3)
    expect(screen.getByTestId('orin-pc-screen')).toHaveAttribute('data-connection-state', 'unauthorized')
    expect(screen.getByTestId('orin-pc-screen-retry')).toBeInTheDocument()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(20000)
    })
    expect(ticketCalls).toHaveLength(3)
    expect(created).toHaveLength(3)

    // Clicking manual retry resets counter and tries again
    fireEvent.click(screen.getByTestId('orin-pc-screen-retry'))
    await flushMicrotasks()
    expect(created).toHaveLength(4)
  })

  it('notifies Electron setPcKeyboardCapture on focus, blur, and unmount (M1)', async () => {
    const { client } = createTicketClient()
    const rfbFactory: PcScreenRfbFactory = (_target, url, helpers) => new FakeRfb(url, helpers)
    const setPcKeyboardCapture = vi.fn().mockResolvedValue(true)
    const previousBridge = window.orinDesktop
    window.orinDesktop = {
      onUpdateAvailable: () => () => {},
      setPcKeyboardCapture,
    }

    try {
      const { unmount } = render(
        <div>
          <button type="button" data-testid="outside-el">Fora</button>
          <PcScreen client={client} rfbFactory={rfbFactory} />
        </div>,
      )
      await flushMicrotasks()

      const screenEl = screen.getByTestId('orin-pc-screen')
      const outsideEl = screen.getByTestId('outside-el')

      screenEl.focus()
      expect(setPcKeyboardCapture).toHaveBeenCalledTimes(1)
      expect(setPcKeyboardCapture).toHaveBeenLastCalledWith(true)

      outsideEl.focus()
      expect(setPcKeyboardCapture).toHaveBeenCalledTimes(2)
      expect(setPcKeyboardCapture).toHaveBeenLastCalledWith(false)

      // Focusing again and unmounting must release capture
      screenEl.focus()
      expect(setPcKeyboardCapture).toHaveBeenCalledTimes(3)
      expect(setPcKeyboardCapture).toHaveBeenLastCalledWith(true)

      unmount()
      expect(setPcKeyboardCapture).toHaveBeenCalledTimes(4)
      expect(setPcKeyboardCapture).toHaveBeenLastCalledWith(false)
    } finally {
      window.orinDesktop = previousBridge
    }
  })
})
