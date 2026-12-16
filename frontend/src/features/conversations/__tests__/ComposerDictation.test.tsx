import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import * as LiveVoiceApi from '../../../api/liveVoice'
import * as VoiceDictationApi from '../../../api/voiceDictation'
import type { DictationServerEvent, VoiceDictationSocketHandle } from '../../../api/voiceDictation'
import { Composer, insertDictatedText } from '../Composer'
import { MicCapture } from '../live/liveAudio'
import {
  DEFAULT_LIVE_VOICE_PREFS,
  loadLiveVoicePrefs,
  saveLiveVoicePrefs,
} from '../live/liveVoicePrefs'
import { clearDictationCapabilitiesCache } from '../live/useVoiceDictation'

type MockSocketController = {
  handle: VoiceDictationSocketHandle
  emit: (event: DictationServerEvent) => void
  setStatus: (status: 'connecting' | 'open' | 'closed' | 'unauthorized') => void
  sentConfigs: VoiceDictationApi.DictationSocketConfig[]
  sentFrames: ArrayBuffer[]
  finishCalls: number
  cancelCalls: number
  closeCalls: number
}

function makeReadyCapabilities(): LiveVoiceApi.LiveVoiceCapabilities {
  return {
    ...LiveVoiceApi.UNAVAILABLE_CAPABILITIES,
    stt: {
      ...LiveVoiceApi.UNAVAILABLE_CAPABILITIES.stt,
      cohere_local: {
        available: true,
        reason: 'Cohere Transcribe 2 Nano pronto (ONNX).',
        modelId: 'cohere-transcribe-2.0-nano',
        device: 'cpu',
        backendKind: 'onnx',
        models: [],
        voices: [],
        supportsStreaming: true,
      },
    },
    recommendedStt: 'cohere_local',
  }
}

function createMockSocket(): MockSocketController {
  let open = true
  let eventCb: ((event: DictationServerEvent) => void) | null = null
  let statusCb: ((status: 'connecting' | 'open' | 'closed' | 'unauthorized') => void) | undefined

  const controller: MockSocketController = {
    sentConfigs: [],
    sentFrames: [],
    finishCalls: 0,
    cancelCalls: 0,
    closeCalls: 0,
    emit: (event) => {
      eventCb?.(event)
    },
    setStatus: (status) => {
      open = status === 'open'
      statusCb?.(status)
    },
    handle: {
      sendConfig: (cfg) => {
        controller.sentConfigs.push(cfg)
        return open
      },
      sendPcmFrame: (buf) => {
        controller.sentFrames.push(buf)
        return open
      },
      finish: () => {
        controller.finishCalls += 1
        return open
      },
      cancel: () => {
        controller.cancelCalls += 1
        return open
      },
      ping: () => open,
      isOpen: () => open,
      close: () => {
        open = false
        controller.closeCalls += 1
      },
    },
  }

  vi.spyOn(VoiceDictationApi, 'connectVoiceDictationSession').mockImplementation((onEvent, opts) => {
    eventCb = onEvent
    statusCb = opts?.onStatus
    statusCb?.('open')
    return controller.handle
  })

  return controller
}

function stubMicCapture() {
  const closeSpy = vi.fn()
  let frameHandler: ((frame: Int16Array, rms: number) => void) | undefined
  const openSpy = vi.spyOn(MicCapture, 'open').mockImplementation(async (options) => {
    frameHandler = options?.onFrame
    return {
      level: 0.4,
      deviceLabel: 'Test Mic',
      close: closeSpy,
    } as unknown as MicCapture
  })
  return {
    openSpy,
    closeSpy,
    pushFrame: (frame: Int16Array) => frameHandler?.(frame, 0.2),
  }
}

function ControlledComposer({
  initialValue = '',
  client,
  onToggleLiveVoice,
  onSubmit,
  onSend,
  onStop,
  onOpenVoiceSettings,
  running = false,
}: {
  initialValue?: string
  client: ApiClient
  onToggleLiveVoice?: () => void
  onSubmit?: (current: string) => void
  onSend?: (next?: string) => void
  onStop?: () => void
  onOpenVoiceSettings?: () => void
  running?: boolean
}) {
  const [value, setValue] = useState(initialValue)
  return (
    <Composer
      client={client}
      value={value}
      onChange={setValue}
      onSubmit={() => onSubmit?.(value)}
      onSend={onSend}
      onStop={onStop}
      onToggleLiveVoice={onToggleLiveVoice}
      onOpenVoiceSettings={onOpenVoiceSettings}
      running={running}
    />
  )
}

describe('insertDictatedText', () => {
  it('inserts into an empty draft without extra spaces', () => {
    expect(insertDictatedText('', '  olá mundo  ', 0, 0)).toEqual({
      nextValue: 'olá mundo',
      nextCaret: 9,
    })
  })

  it('inserts at the start and adds a trailing space when needed', () => {
    expect(insertDictatedText('mundo', 'olá', 0, 0)).toEqual({
      nextValue: 'olá mundo',
      nextCaret: 3,
    })
  })

  it('inserts in the middle without creating double spaces', () => {
    expect(insertDictatedText('oi tudo bem', 'muito', 3, 3)).toEqual({
      nextValue: 'oi muito tudo bem',
      nextCaret: 8,
    })
    expect(insertDictatedText('olá ', 'mundo', 4, 4)).toEqual({
      nextValue: 'olá mundo',
      nextCaret: 9,
    })
  })

  it('inserts at the end with a leading space only when appropriate', () => {
    expect(insertDictatedText('olá', 'mundo', 3, 3)).toEqual({
      nextValue: 'olá mundo',
      nextCaret: 9,
    })
    expect(insertDictatedText('olá', '!', 3, 3)).toEqual({
      nextValue: 'olá!',
      nextCaret: 4,
    })
  })

  it('replaces selected text cleanly', () => {
    expect(insertDictatedText('bom dia equipe', 'tarde', 4, 7)).toEqual({
      nextValue: 'bom tarde equipe',
      nextCaret: 9,
    })
  })
})

describe('Composer inline voice dictation (Phase 4)', () => {
  let client: ApiClient

  beforeEach(() => {
    window.localStorage.clear()
    saveLiveVoicePrefs({ ...DEFAULT_LIVE_VOICE_PREFS })
    client = new ApiClient({ csrfToken: 'csrf-dictation-test' })
    clearDictationCapabilitiesCache(client)
    vi.spyOn(LiveVoiceApi, 'getLiveVoiceCapabilities').mockResolvedValue(makeReadyCapabilities())
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('left-click on mic starts inline dictation (not Live), shows partial preview, and inserts final text at caret', async () => {
    const user = userEvent.setup()
    const socket = createMockSocket()
    const mic = stubMicCapture()
    const onToggleLiveVoice = vi.fn()

    render(
      <ControlledComposer
        initialValue="Olá equipe"
        client={client}
        onToggleLiveVoice={onToggleLiveVoice}
      />,
    )

    const textarea = screen.getByRole('textbox') as HTMLTextAreaElement
    textarea.focus()
    textarea.setSelectionRange(3, 3)

    const micBtn = screen.getByTestId('composer-voice-dictation-button')
    await user.click(micBtn)

    expect(onToggleLiveVoice).not.toHaveBeenCalled()
    expect(await screen.findByTestId('composer-dictation-bar')).toBeInTheDocument()
    expect(mic.openSpy).toHaveBeenCalledTimes(1)
    expect(socket.sentConfigs[0]).toMatchObject({
      stt_provider: 'cohere_local',
      mode: 'clean',
      live_preview: true,
      sample_rate: 16000,
    })

    act(() => {
      socket.emit({
        type: 'dictation.partial',
        committed_text: 'pessoal',
        interim_text: 'querido',
        text: 'pessoal querido',
      })
    })
    expect(screen.getByTestId('composer-dictation-preview')).toHaveTextContent('pessoal querido')

    await user.click(micBtn)
    expect(socket.finishCalls).toBe(1)
    expect(mic.closeSpy).toHaveBeenCalledTimes(1)

    act(() => {
      socket.emit({
        type: 'dictation.final',
        text: 'pessoal querido',
        provider: 'cohere_local',
        model_id: 'cohere-transcribe-2.0-nano',
        mode: 'clean',
      })
    })

    await waitFor(() => {
      expect(screen.queryByTestId('composer-dictation-bar')).not.toBeInTheDocument()
    })
    expect(textarea.value).toBe('Olá pessoal querido equipe')
  })

  it('right-click on mic opens DictationQuickPopover, enables auto-send, and submits automatically on finish', async () => {
    const user = userEvent.setup()
    const socket = createMockSocket()
    stubMicCapture()
    const onSend = vi.fn()
    const onOpenVoiceSettings = vi.fn()

    render(
      <ControlledComposer
        initialValue=""
        client={client}
        onSend={onSend}
        onOpenVoiceSettings={onOpenVoiceSettings}
      />,
    )

    const micBtn = screen.getByTestId('composer-voice-dictation-button')
    fireEvent.contextMenu(micBtn)

    const popover = await screen.findByTestId('dictation-quick-popover')
    expect(popover).toBeInTheDocument()

    const autoSendToggle = screen.getByTestId('dictation-auto-send-toggle')
    expect(autoSendToggle).toHaveAttribute('aria-checked', 'false')
    await user.click(autoSendToggle)
    expect(autoSendToggle).toHaveAttribute('aria-checked', 'true')
    expect(loadLiveVoicePrefs().dictationAutoSend).toBe(true)

    // Switch mode to verbatim and back to verify persistence
    await user.click(screen.getByTestId('dictation-mode-verbatim'))
    expect(loadLiveVoicePrefs().dictationMode).toBe('verbatim')

    // Start dictation and finish -> should auto-send
    await user.click(micBtn)
    expect(screen.queryByTestId('dictation-quick-popover')).not.toBeInTheDocument()
    const confirmBtn = await screen.findByTestId('composer-dictation-confirm')
    expect(confirmBtn).toHaveTextContent('Enviar')

    await user.click(confirmBtn)
    act(() => {
      socket.emit({
        type: 'dictation.final',
        text: 'abrir relatório de vendas',
        provider: 'cohere_local',
        mode: 'verbatim',
      })
    })

    await waitFor(() => {
      expect(onSend).toHaveBeenCalledWith('abrir relatório de vendas')
    })

    // Reopen popover and verify voice settings action
    fireEvent.contextMenu(micBtn)
    await user.click(await screen.findByTestId('dictation-open-voice-settings'))
    expect(onOpenVoiceSettings).toHaveBeenCalledTimes(1)
  })

  it('supports Alt+D push-to-talk (ignores repeat, finishes on keyup and window blur) while Alt+L stays Live-only', async () => {
    const socket = createMockSocket()
    const mic = stubMicCapture()
    const onToggleLiveVoice = vi.fn()

    render(
      <ControlledComposer
        initialValue=""
        client={client}
        onToggleLiveVoice={onToggleLiveVoice}
      />,
    )

    // Alt+L triggers Live voice exclusively
    fireEvent.keyDown(window, { key: 'l', altKey: true })
    expect(onToggleLiveVoice).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('composer-dictation-bar')).not.toBeInTheDocument()

    // Alt+D starts dictation; repeated keydown events are ignored
    fireEvent.keyDown(window, { key: 'd', altKey: true, repeat: false })
    expect(await screen.findByTestId('composer-dictation-bar')).toBeInTheDocument()
    fireEvent.keyDown(window, { key: 'd', altKey: true, repeat: true })
    expect(mic.openSpy).toHaveBeenCalledTimes(1)

    // Releasing D finishes dictation
    fireEvent.keyUp(window, { key: 'd', altKey: true })
    expect(socket.finishCalls).toBe(1)

    act(() => {
      socket.emit({ type: 'dictation.final', text: 'primeira frase', provider: 'cohere_local' })
    })
    await waitFor(() => {
      expect(screen.queryByTestId('composer-dictation-bar')).not.toBeInTheDocument()
    })

    // Second PTT session cancelled cleanly via window.blur (e.g. Alt+Tab)
    const socket2 = createMockSocket()
    fireEvent.keyDown(window, { key: 'd', altKey: true, repeat: false })
    expect(await screen.findByTestId('composer-dictation-bar')).toBeInTheDocument()

    fireEvent.blur(window)
    expect(socket2.finishCalls).toBe(1)
    expect(onToggleLiveVoice).toHaveBeenCalledTimes(1)
  })

  it('cancels dictation on Escape without altering the existing draft or stopping a running turn', async () => {
    const user = userEvent.setup()
    const socket = createMockSocket()
    const mic = stubMicCapture()
    const onStop = vi.fn()

    render(
      <ControlledComposer
        initialValue="rascunho intacto"
        client={client}
        onStop={onStop}
        running={true}
      />,
    )

    const textarea = screen.getByRole('textbox') as HTMLTextAreaElement
    await user.click(screen.getByTestId('composer-voice-dictation-button'))
    expect(await screen.findByTestId('composer-dictation-bar')).toBeInTheDocument()

    act(() => {
      socket.emit({ type: 'dictation.partial', interim_text: 'texto descartado' })
    })
    expect(screen.getByTestId('composer-dictation-preview')).toHaveTextContent('texto descartado')

    fireEvent.keyDown(window, { key: 'Escape' })

    await waitFor(() => {
      expect(screen.queryByTestId('composer-dictation-bar')).not.toBeInTheDocument()
    })
    expect(socket.cancelCalls).toBe(1)
    expect(mic.closeSpy).toHaveBeenCalled()
    expect(onStop).not.toHaveBeenCalled()
    expect(textarea.value).toBe('rascunho intacto')
  })

  it('falls back to HTTP transcribeAudio if WebSocket drops while finalizing with buffered PCM', async () => {
    const user = userEvent.setup()
    const socket = createMockSocket()
    const mic = stubMicCapture()
    const httpSpy = vi.spyOn(VoiceDictationApi, 'transcribeAudio').mockResolvedValue({
      text: 'recuperado via http',
      durationMs: 1200,
      provider: 'cohere_local',
      modelId: 'cohere-transcribe-2.0-nano',
      mode: 'clean',
    })

    render(<ControlledComposer initialValue="" client={client} />)

    await user.click(screen.getByTestId('composer-voice-dictation-button'))
    expect(await screen.findByTestId('composer-dictation-bar')).toBeInTheDocument()

    act(() => {
      mic.pushFrame(new Int16Array(512).fill(1200))
      socket.setStatus('closed')
    })

    await waitFor(() => {
      expect(httpSpy).toHaveBeenCalledTimes(1)
    })
    const textarea = screen.getByRole('textbox') as HTMLTextAreaElement
    await waitFor(() => {
      expect(textarea.value).toBe('recuperado via http')
    })
  })

  it('C1: transitions to finalizing on dictation_limit_exceeded without closing WS and preserves final text', async () => {
    const user = userEvent.setup()
    const socket = createMockSocket()
    const mic = stubMicCapture()

    render(<ControlledComposer initialValue="" client={client} />)

    await user.click(screen.getByTestId('composer-voice-dictation-button'))
    expect(await screen.findByTestId('composer-dictation-bar')).toBeInTheDocument()

    act(() => {
      socket.emit({
        type: 'dictation.error',
        code: 'dictation_limit_exceeded',
        message: 'Limite de 5 minutos atingido.',
        committed_text: 'texto parcial',
      })
    })

    // Must remain active in finalizing state, NOT fail or close WS
    expect(screen.getByTestId('composer-dictation-bar')).toBeInTheDocument()
    expect(screen.queryByTestId('composer-dictation-error')).not.toBeInTheDocument()
    expect(screen.getByTestId('composer-dictation-notice')).toHaveTextContent(
      'Limite de gravação atingido, finalizando…',
    )
    expect(socket.closeCalls).toBe(0)
    expect(mic.closeSpy).toHaveBeenCalledTimes(1)

    act(() => {
      socket.emit({
        type: 'dictation.final',
        text: 'texto completo de cinco minutos',
        provider: 'cohere_local',
        truncated: true,
      })
    })

    const textarea = screen.getByRole('textbox') as HTMLTextAreaElement
    await waitFor(() => {
      expect(textarea.value).toBe('texto completo de cinco minutos')
    })
    expect(screen.queryByTestId('composer-dictation-bar')).not.toBeInTheDocument()
    expect(screen.queryByTestId('composer-dictation-error')).not.toBeInTheDocument()
  })

  it('C2: releasing Alt+D while still connecting cancels cleanly without ghost recording or error', async () => {
    const socket = createMockSocket()
    let resolveMic: ((capture: MicCapture) => void) | null = null
    const lateCloseSpy = vi.fn()
    vi.spyOn(MicCapture, 'open').mockImplementation(
      () =>
        new Promise<MicCapture>((resolve) => {
          resolveMic = resolve
        }),
    )

    render(<ControlledComposer initialValue="" client={client} />)

    // Quick PTT press while MicCapture.open is still pending
    fireEvent.keyDown(window, { code: 'KeyD', key: 'd', altKey: true, repeat: false })
    expect(await screen.findByTestId('composer-dictation-bar')).toBeInTheDocument()

    // Release immediately during 'connecting'
    fireEvent.keyUp(window, { code: 'KeyD', key: 'd', altKey: true })

    await waitFor(() => {
      expect(screen.queryByTestId('composer-dictation-bar')).not.toBeInTheDocument()
    })
    expect(socket.finishCalls).toBe(0)

    // Late resolution of MicCapture.open must immediately close mic and not restart recording
    await act(async () => {
      resolveMic?.({
        level: 0.3,
        deviceLabel: 'Late Mic',
        close: lateCloseSpy,
      } as unknown as MicCapture)
      await Promise.resolve()
    })

    expect(lateCloseSpy).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('composer-dictation-bar')).not.toBeInTheDocument()
    expect(screen.queryByTestId('composer-dictation-error')).not.toBeInTheDocument()
  })

  it('H5/H6: Alt+D works via code KeyD (macOS Option+D "∂") and is ignored in other inputs or open aria-modal', async () => {
    const socket = createMockSocket()
    const mic = stubMicCapture()

    const { rerender } = render(
      <div>
        <input data-testid="other-input" aria-label="Outro campo" />
        <ControlledComposer initialValue="" client={client} />
      </div>,
    )

    // Ignored when another input is focused
    const otherInput = screen.getByTestId('other-input')
    otherInput.focus()
    fireEvent.keyDown(otherInput, { code: 'KeyD', key: '∂', altKey: true, repeat: false })
    expect(screen.queryByTestId('composer-dictation-bar')).not.toBeInTheDocument()
    expect(mic.openSpy).not.toHaveBeenCalled()

    // Ignored when an aria-modal dialog is open in the DOM
    otherInput.blur()
    rerender(
      <div>
        <div role="dialog" aria-modal="true">
          Modal aberto
        </div>
        <input data-testid="other-input" aria-label="Outro campo" />
        <ControlledComposer initialValue="" client={client} />
      </div>,
    )
    fireEvent.keyDown(window, { code: 'KeyD', key: '∂', altKey: true, repeat: false })
    expect(screen.queryByTestId('composer-dictation-bar')).not.toBeInTheDocument()
    expect(mic.openSpy).not.toHaveBeenCalled()

    // Works when modal is gone using macOS Option+D (key: '∂', code: 'KeyD')
    rerender(
      <div>
        <input data-testid="other-input" aria-label="Outro campo" />
        <ControlledComposer initialValue="" client={client} />
      </div>,
    )
    fireEvent.keyDown(window, { code: 'KeyD', key: '∂', altKey: true, repeat: false })
    expect(await screen.findByTestId('composer-dictation-bar')).toBeInTheDocument()
    await waitFor(() => {
      expect(mic.openSpy).toHaveBeenCalledTimes(1)
    })

    fireEvent.keyUp(window, { code: 'KeyD', key: '∂', altKey: true })
    expect(socket.finishCalls).toBe(1)
  })

  it('M1: sends WS config frame strictly before any queued pre-open PCM frames', () => {
    const sentPayloads: Array<string | ArrayBuffer> = []
    const instances: FakeWebSocket[] = []

    class FakeWebSocket {
      static readonly CONNECTING = 0
      static readonly OPEN = 1
      static readonly CLOSED = 3
      readyState = FakeWebSocket.CONNECTING
      binaryType = 'blob'
      onopen: (() => void) | null = null
      onclose: ((event: { code: number }) => void) | null = null
      onmessage: ((event: { data: unknown }) => void) | null = null
      constructor(public url: string) {
        instances.push(this)
      }
      send(data: string | ArrayBuffer) {
        sentPayloads.push(data)
      }
      close() {
        this.readyState = FakeWebSocket.CLOSED
      }
    }

    const originalWebSocket = window.WebSocket
    window.WebSocket = FakeWebSocket as unknown as typeof WebSocket

    try {
      const queuedFrame = new Int16Array([100, 200, 300]).buffer
      const handle = VoiceDictationApi.connectVoiceDictationSession(() => {}, {
        baseUrl: 'https://voice.orin.local:8443',
        csrfToken: 'tok-1',
        onStatus: (status) => {
          if (status === 'open') {
            handle?.sendPcmFrame(queuedFrame)
          }
        },
      })

      expect(handle).not.toBeNull()
      const ws = instances[0]
      expect(ws).toBeDefined()
      expect(ws.url).toBe('wss://voice.orin.local:8443/v1/voice/dictate?csrf=tok-1')

      // Config queued before socket opens
      handle!.sendConfig({ stt_provider: 'cohere_local', sample_rate: 16000 })
      expect(sentPayloads).toHaveLength(0)

      // Open socket -> config must be sent BEFORE onStatus('open') flushes binary PCM
      ws.readyState = FakeWebSocket.OPEN
      ws.onopen?.()

      expect(sentPayloads).toHaveLength(2)
      expect(typeof sentPayloads[0]).toBe('string')
      expect(JSON.parse(sentPayloads[0] as string)).toMatchObject({
        type: 'config',
        stt_provider: 'cohere_local',
        sample_rate: 16000,
      })
      expect(sentPayloads[1]).toBeInstanceOf(ArrayBuffer)
    } finally {
      window.WebSocket = originalWebSocket
    }
  })

  it('M3: editing the textarea during recording uses current caret/end instead of stale offsets', async () => {
    const user = userEvent.setup()
    const socket = createMockSocket()
    stubMicCapture()

    render(<ControlledComposer initialValue="Olá equipe" client={client} />)

    const textarea = screen.getByRole('textbox') as HTMLTextAreaElement
    textarea.focus()
    textarea.setSelectionRange(3, 3)

    await user.click(screen.getByTestId('composer-voice-dictation-button'))
    expect(await screen.findByTestId('composer-dictation-bar')).toBeInTheDocument()

    // User manually edits the draft while dictation is still running
    fireEvent.change(textarea, { target: { value: 'Bom dia' } })
    textarea.focus()
    textarea.setSelectionRange(7, 7)

    await user.click(screen.getByTestId('composer-dictation-confirm'))
    act(() => {
      socket.emit({
        type: 'dictation.final',
        text: 'time',
        provider: 'cohere_local',
      })
    })

    await waitFor(() => {
      expect(textarea.value).toBe('Bom dia time')
    })
  })

  it('L8: never auto-sends dictated text starting with ! or / even when dictationAutoSend is enabled', async () => {
    const user = userEvent.setup()
    saveLiveVoicePrefs({ ...DEFAULT_LIVE_VOICE_PREFS, dictationAutoSend: true })
    const onSend = vi.fn()
    const onSubmit = vi.fn()

    const socket1 = createMockSocket()
    stubMicCapture()

    render(
      <ControlledComposer
        initialValue=""
        client={client}
        onSend={onSend}
        onSubmit={onSubmit}
      />,
    )

    const textarea = screen.getByRole('textbox') as HTMLTextAreaElement
    const micBtn = screen.getByTestId('composer-voice-dictation-button')

    // Case 1: Shell prefix `!rm -rf`
    await user.click(micBtn)
    expect(await screen.findByTestId('composer-dictation-bar')).toBeInTheDocument()
    await user.click(screen.getByTestId('composer-dictation-confirm'))
    act(() => {
      socket1.emit({ type: 'dictation.final', text: '!rm -rf /tmp/demo', provider: 'cohere_local' })
    })

    await waitFor(() => {
      expect(textarea.value).toBe('!rm -rf /tmp/demo')
    })
    expect(onSend).not.toHaveBeenCalled()
    expect(onSubmit).not.toHaveBeenCalled()

    // Clear draft and test Case 2: Slash command `/clear`
    fireEvent.change(textarea, { target: { value: '' } })
    const socket2 = createMockSocket()

    await user.click(micBtn)
    expect(await screen.findByTestId('composer-dictation-bar')).toBeInTheDocument()
    await user.click(screen.getByTestId('composer-dictation-confirm'))
    act(() => {
      socket2.emit({ type: 'dictation.final', text: '/clear', provider: 'cohere_local' })
    })

    await waitFor(() => {
      expect(textarea.value).toBe('/clear')
    })
    expect(onSend).not.toHaveBeenCalled()
    expect(onSubmit).not.toHaveBeenCalled()
  })
})
