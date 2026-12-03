import { useCallback, useEffect, useRef, useState, type KeyboardEvent, type MouseEvent } from 'react'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import {
  browserScreenWebSocketUrl,
  cancelBrowserControl,
  getBrowserControl,
  releaseBrowserControl,
  takeBrowserControl,
  type BrowserControlState,
} from '../../api/browserControl'

export type BrowserLiveViewProps = {
  conversationId?: string
  client?: ApiClient
  webSocketFactory?: (url: string) => WebSocket
}

type WsMessage = {
  type?: string
  data?: string
  holder?: 'agent' | 'human'
  secret_paused?: boolean
  reason?: string
}

export function BrowserLiveView({
  conversationId,
  client,
  webSocketFactory,
}: BrowserLiveViewProps) {
  const resolvedClient = client ?? createBrowserApiClient()
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const wsRef = useRef<WebSocket | null>(null)
  const [controlState, setControlState] = useState<BrowserControlState | null>(null)
  const [holder, setHolder] = useState<'agent' | 'human'>('agent')
  const [screencastPaused, setScreencastPaused] = useState(false)
  const [hasFrame, setHasFrame] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [wsConnected, setWsConnected] = useState(false)

  const activeRequestId = controlState?.activeRequest?.requestId ?? null

  useEffect(() => {
    if (!conversationId) return
    let cancelled = false

    void (async () => {
      try {
        const next = await getBrowserControl(resolvedClient, conversationId)
        if (cancelled) return
        setControlState(next)
        setHolder(next.holder)
        const secretActive =
          next.activeRequest?.kind === 'secret' &&
          (next.activeRequest.status === 'pending' ||
            next.activeRequest.status === 'taken' ||
            next.activeRequest.status === 'submitting' ||
            next.activeRequest.status === 'human')
        setScreencastPaused(Boolean(secretActive))
        setError(null)
      } catch {
        // Initial polling is best-effort when no browser session is open yet.
      }
    })()

    const url = browserScreenWebSocketUrl(conversationId)
    let ws: WebSocket | null = null
    try {
      ws = webSocketFactory ? webSocketFactory(url) : typeof WebSocket !== 'undefined' ? new WebSocket(url) : null
    } catch {
      ws = null
    }
    wsRef.current = ws
    if (!ws) return

    ws.onopen = () => {
      if (!cancelled) setWsConnected(true)
    }
    ws.onclose = () => {
      if (!cancelled) setWsConnected(false)
    }
    ws.onmessage = (event: MessageEvent) => {
      if (cancelled) return
      let msg: WsMessage
      try {
        msg = JSON.parse(String(event.data ?? '{}')) as WsMessage
      } catch {
        return
      }
      if (msg.type === 'screencast_paused') {
        setScreencastPaused(true)
      } else if (msg.type === 'screencast_resumed') {
        setScreencastPaused(false)
      } else if (msg.type === 'control_state') {
        if (msg.holder === 'human' || msg.holder === 'agent') {
          setHolder(msg.holder)
        }
        if (typeof msg.secret_paused === 'boolean') {
          setScreencastPaused(msg.secret_paused)
        }
      } else if (msg.type === 'frame' && typeof msg.data === 'string' && msg.data.length > 0) {
        setHasFrame(true)
        const canvas = canvasRef.current
        const ctx = canvas?.getContext?.('2d')
        if (canvas && ctx && typeof Image !== 'undefined') {
          const img = new Image()
          img.onload = () => {
            canvas.width = img.width || 1280
            canvas.height = img.height || 720
            ctx.drawImage(img, 0, 0, canvas.width, canvas.height)
          }
          img.src = `data:image/jpeg;base64,${msg.data}`
        }
      }
    }

    return () => {
      cancelled = true
      try {
        ws?.close()
      } catch {
        // Ignore close errors during unmount.
      }
      wsRef.current = null
    }
  }, [conversationId, resolvedClient, webSocketFactory])

  const sendInput = useCallback(
    (payload: Record<string, unknown>) => {
      if (holder !== 'human' || screencastPaused) return
      const ws = wsRef.current
      if (!ws || ws.readyState !== 1) return
      try {
        ws.send(JSON.stringify(payload))
      } catch {
        // Ignore transient WS send errors.
      }
    },
    [holder, screencastPaused],
  )

  const handleCanvasClick = (event: MouseEvent<HTMLCanvasElement>) => {
    if (holder !== 'human' || screencastPaused) return
    const rect = event.currentTarget.getBoundingClientRect()
    const scaleX = rect.width > 0 ? (event.currentTarget.width || rect.width) / rect.width : 1
    const scaleY = rect.height > 0 ? (event.currentTarget.height || rect.height) / rect.height : 1
    const x = Math.round((event.clientX - rect.left) * scaleX)
    const y = Math.round((event.clientY - rect.top) * scaleY)
    sendInput({ type: 'mouse', eventType: 'mousePressed', x, y, button: 'left', clickCount: 1 })
    sendInput({ type: 'mouse', eventType: 'mouseReleased', x, y, button: 'left', clickCount: 1 })
  }

  const handleCanvasKeyDown = (event: KeyboardEvent<HTMLCanvasElement>) => {
    if (holder !== 'human' || screencastPaused) return
    event.preventDefault()
    sendInput({
      type: 'key',
      eventType: 'keyDown',
      key: event.key,
      text: event.key.length === 1 ? event.key : '',
    })
  }

  const handleTakeControl = async () => {
    if (!conversationId || busy) return
    setBusy(true)
    setError(null)
    try {
      const res = await takeBrowserControl(resolvedClient, conversationId, activeRequestId)
      setHolder(res.holder)
      if (res.request) {
        setControlState((prev) => ({
          conversationId,
          holder: 'human',
          activeRequest: res.request,
          session: prev?.session ?? null,
        }))
      }
    } catch {
      setError('Não foi possível assumir o controle do navegador.')
    } finally {
      setBusy(false)
    }
  }

  const handleReleaseControl = async () => {
    if (!conversationId || busy) return
    setBusy(true)
    setError(null)
    try {
      await releaseBrowserControl(resolvedClient, conversationId, activeRequestId)
      setHolder('agent')
      setControlState((prev) => (prev ? { ...prev, holder: 'agent', activeRequest: null } : prev))
    } catch {
      setError('Não foi possível devolver o controle ao Orin.')
    } finally {
      setBusy(false)
    }
  }

  const handleCancelControl = async () => {
    if (!conversationId || busy) return
    setBusy(true)
    setError(null)
    try {
      await cancelBrowserControl(resolvedClient, conversationId, activeRequestId)
      setHolder('agent')
      setControlState((prev) => (prev ? { ...prev, holder: 'agent', activeRequest: null } : prev))
    } catch {
      setError('Não foi possível cancelar a solicitação do navegador.')
    } finally {
      setBusy(false)
    }
  }

  if (!conversationId) {
    return (
      <div data-testid="browser-live-view" className="p-4 text-sm text-[var(--text-secondary)]">
        Abra uma conversa para acompanhar o navegador na Bancada.
      </div>
    )
  }

  return (
    <div
      data-testid="browser-live-view"
      className="flex h-full flex-col gap-2 bg-[var(--surface-base)] p-3 text-sm text-[var(--text-primary)]"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-[var(--border-subtle)] bg-[var(--surface-raised)] px-3 py-2">
        <div className="flex items-center gap-2 text-xs">
          <span className="font-medium" data-testid="browser-live-holder">
            {holder === 'human' ? 'Controle: Você' : 'Controle: Orin'}
          </span>
          <span className="text-[var(--text-secondary)]">
            {wsConnected ? 'Conectado' : 'Aguardando sessão CDP'}
          </span>
        </div>
        <div className="flex items-center gap-2">
          {holder !== 'human' ? (
            <button
              type="button"
              data-testid="browser-take-control-btn"
              disabled={busy || screencastPaused}
              onClick={() => void handleTakeControl()}
              className="rounded border border-[var(--border-subtle)] bg-[var(--surface-base)] px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--surface-hover)] disabled:opacity-50"
            >
              Assumir controle
            </button>
          ) : (
            <button
              type="button"
              data-testid="browser-release-control-btn"
              disabled={busy}
              onClick={() => void handleReleaseControl()}
              className="rounded border border-[var(--border-subtle)] bg-[var(--surface-base)] px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--surface-hover)] disabled:opacity-50"
            >
              Devolver ao Orin
            </button>
          )}
          {controlState?.activeRequest && (
            <button
              type="button"
              data-testid="browser-cancel-control-btn"
              disabled={busy}
              onClick={() => void handleCancelControl()}
              className="rounded border border-[var(--border-subtle)] px-2.5 py-1 text-xs text-[var(--text-secondary)] hover:text-[var(--text-primary)] disabled:opacity-50"
            >
              Cancelar
            </button>
          )}
        </div>
      </div>

      {error && (
        <div role="alert" className="rounded border border-[var(--border-subtle)] bg-[var(--surface-raised)] px-3 py-2 text-xs text-[var(--status-error)]">
          {error}
        </div>
      )}

      {screencastPaused && (
        <div
          role="status"
          data-testid="browser-screencast-paused"
          className="rounded border border-[var(--border-subtle)] bg-[var(--surface-raised)] px-3 py-2 text-xs text-[var(--status-warning)]"
        >
          Transmissão de tela pausada automaticamente enquanto um segredo sensível é preenchido.
        </div>
      )}

      <div className="relative flex flex-1 items-center justify-center overflow-hidden rounded-md border border-[var(--border-subtle)] bg-[var(--surface-raised)]">
        <canvas
          ref={canvasRef}
          data-testid="browser-live-canvas"
          tabIndex={holder === 'human' && !screencastPaused ? 0 : -1}
          width={1280}
          height={720}
          onClick={handleCanvasClick}
          onKeyDown={handleCanvasKeyDown}
          aria-label="Visualização ao vivo do navegador"
          className="max-h-full max-w-full cursor-pointer object-contain outline-none"
        />
        {!hasFrame && !screencastPaused && (
          <div className="pointer-events-none absolute inset-0 flex items-center justify-center p-4 text-center text-xs text-[var(--text-secondary)]">
            Nenhum quadro ativo do navegador ainda. Quando o agente abrir uma página via Playwright, a visualização aparecerá aqui.
          </div>
        )}
      </div>
    </div>
  )
}
